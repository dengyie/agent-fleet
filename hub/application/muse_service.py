"""Native Muse sessions and bounded, auditable permission decisions."""
import base64
import hashlib
import logging
import re
import threading
import time
import uuid
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from urllib.parse import unquote

from hub.diagnostics import log_failure
from hub.domain.workbench_muse import (
    MAX_SAFE_INTEGER,
    MuseWorkbenchError,
    display_title,
    validate_identifier,
    validate_timestamp,
)
from hub.integrations.muse.client import MuseClient, MuseError, normalize_login

logger = logging.getLogger(__name__)


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,180}', value):
        raise MuseError('invalid_muse_id', '会话或请求标识不合法。', 400)
    return value


class MuseService:
    DEFINITELY_NOT_DISPATCHED = frozenset({
        'muse_not_ready', 'muse_auth_unavailable', 'muse_dependency',
        'muse_protocol', 'muse_confidential_vm',
    })
    def __init__(self, repository, client_factory=MuseClient, owner_enabled=None, owner_operation=None):
        self.repository, self.client_factory = repository, client_factory
        self.owner_enabled = owner_enabled or (lambda owner: True)
        self.owner_operation = owner_operation or (lambda owner: nullcontext(True))
        self.clients = {}
        self.client_cache_lock = threading.Lock()
        self.locks = [threading.RLock() for _ in range(64)]
        self.stop_event = threading.Event()
        self.worker = None
        self.worker_lock = threading.Lock()
        # 2026-12-04 四十轮: 同账号自动审批失败退避(失效cookie曾以每5s一条
        # 刷爆错误日志5.2万条)。失败后 30min 内不再尝试该账号。
        self._approval_fail_until = {}
        self.APPROVAL_RETRY_BACKOFF_S = 30 * 60

    def _lock(self, owner, account_id=None):
        key = owner + ':' + (account_id or 'default')
        return self.locks[int(hashlib.sha256(key.encode()).hexdigest(), 16) % len(self.locks)]

    def _account(self, owner, account_id=None, expected_revision=None):
        account = self.repository.account(owner, account_id)
        if account is None:
            raise MuseError('muse_disconnected', '请先导入 Muse 登录态。', 409)
        if expected_revision is not None and str(account['revision']) != str(expected_revision):
            raise MuseError('muse_connection_changed', 'Muse 登录态已切换，请重新加载当前账号。', 409)
        return account

    def _client(self, owner, account_id=None, expected_revision=None):
        account = self._account(owner, account_id, expected_revision)
        key = (owner, account['account_id'])
        with self.client_cache_lock:
            current = self.clients.get(key)
            if current is None or current[0] != account['revision']:
                current = (account['revision'], self.client_factory(account['cookies']))
                self.clients[key] = current
        return current[1]

    @contextmanager
    def _lease(self, owner, account_id=None, expected_revision=None):
        with self.repository.account_lease(owner, account_id, expected_revision) as account:
            yield account, self._client(owner, account['account_id'], account['revision'])

    @contextmanager
    def _account_change(self, owner, account_id):
        with self.repository.account_change(owner, account_id):
            yield

    def status(self, owner, account_id=None):
        accounts = self.repository.list_accounts(owner)
        account = self.repository.account(owner, account_id)
        return {'connected': account is not None,
                'account_id': account['account_id'] if account else None,
                'label': account['label'] if account else None,
                'connection_revision': str(account['revision']) if account else None,
                'settings_revision': account['settings_revision'] if account else None,
                'settings': account['settings'] if account else {'auto_approve_sessions': [], 'auto_approve_all': False},
                'accounts': [{'account_id': value['account_id'], 'label': value['label'],
                              'connection_revision': str(value['revision']),
                              'settings_revision': value['settings_revision']}
                             for value in accounts],
                'transport': 'native', 'audit': self.repository.audit(owner, account['account_id']) if account else []}

    def import_login(self, owner, value, account_id=None, label=None):
        cookies = normalize_login(value)
        if account_id is None:
            account_id = 'default'
        identifier(account_id)
        with self._account_change(owner, account_id):
            client = self.client_factory(cookies)
            sessions = client.request('GET', '/api/session/list', {'include_peer_sidechats': True})
            if (not isinstance(sessions, dict) or not isinstance(sessions.get('sessions', []), list)):
                raise MuseError('muse_protocol', 'Muse 返回的会话列表格式不合法。')
            self.repository.import_login(owner, cookies, account_id, label or account_id)
            with self.client_cache_lock:
                self.clients.pop((owner, account_id), None)
        return {**self.status(owner, account_id), 'sessions': sessions.get('sessions', [])}

    def disconnect(self, owner, account_id=None, expected_revision=None):
        account = self._account(owner, account_id, expected_revision)
        with self._account_change(owner, account['account_id']):
            self.repository.disconnect(owner, account['account_id'], account['revision'])
            with self.client_cache_lock:
                self.clients.pop((owner, account['account_id']), None)
        return self.status(owner, account['account_id'])

    def sessions(self, owner, account_id=None, expected_revision=None):
        with self._lease(owner, account_id, expected_revision) as (_, client):
            return client.request('GET', '/api/session/list', {'include_peer_sidechats': True})

    @staticmethod
    def _workbench_warning(page, code):
        if code not in page['warning_codes']:
            page['warning_codes'].append(code)
            page['warning_codes'].sort()

    def _workbench_owner(self, owner):
        try:
            allowed = self.owner_enabled(owner)
        except Exception:  # noqa: BLE001 - injected authorization failures must fail closed
            raise MuseError('muse_authorization_unavailable', '当前账号授权暂时无法核实。', 503) from None
        if allowed is not True:
            raise MuseError('forbidden', '当前账号已无法访问 Muse 工作台。', 403)

    @staticmethod
    def _workbench_source_error(page, error):
        warning = ('upstream_response_bounded' if error.code == 'muse_response_bounded'
                   else 'upstream_item_invalid' if error.code == 'muse_protocol'
                   else 'upstream_unavailable')
        page['source_status'] = 'unavailable'
        MuseService._workbench_warning(page, warning)

    @staticmethod
    def _workbench_revision(account_id, expected_revision):
        try:
            account_id = validate_identifier(account_id)
        except MuseWorkbenchError:
            raise MuseError('invalid_muse_account', 'Muse 账号或连接版本不合法。', 400) from None
        if (not isinstance(expected_revision, str) or not expected_revision.isascii()
                or not expected_revision.isdigit() or expected_revision.startswith('0')
                or len(expected_revision) > 16 or int(expected_revision) > MAX_SAFE_INTEGER):
            raise MuseError('invalid_muse_account', 'Muse 账号或连接版本不合法。', 400)
        return account_id, expected_revision

    def _workbench_request(self, owner, account_id, expected_revision, path, *, params=None,
                           max_response_bytes, service=0):
        """Return a single live response or a fixed availability warning."""
        self._workbench_owner(owner)
        error = None
        result = None
        try:
            with self._lease(owner, account_id, expected_revision) as (_, client):
                options = {'max_response_bytes': max_response_bytes}
                if service:
                    options['service'] = service
                result = client.request('GET', path, params, **options)
                self._workbench_owner(owner)
        except MuseError as exc:
            if exc.code in ('muse_connection_changed', 'muse_disconnected', 'invalid_muse_id',
                            'invalid_muse_account', 'invalid_cursor', 'muse_account_busy', 'forbidden',
                            'muse_authorization_unavailable'):
                raise
            error = exc
        except Exception:  # noqa: BLE001 - source exceptions may contain credential URLs
            error = MuseError('muse_transport', 'Muse 来源暂时不可用。')
        self._workbench_owner(owner)
        return result, error

    def workbench_catalog_page(self, owner, account_id, expected_revision):
        """Read one metadata-only source page; upstream completeness is unknown."""
        account_id, expected_revision = self._workbench_revision(account_id, expected_revision)
        page = {'items': [], 'source_status': 'unavailable', 'warning_codes': [],
                'observed_at': None, 'complete': False}
        result, error = self._workbench_request(owner, account_id, expected_revision, '/api/session/list',
            params={'include_peer_sidechats': True}, max_response_bytes=256 * 1024)
        if error is not None:
            self._workbench_source_error(page, error)
            return page
        if not isinstance(result, dict) or not isinstance(result.get('sessions'), list):
            self._workbench_warning(page, 'upstream_item_invalid')
            return page
        rows = result['sessions']
        if len(rows) > 200:
            rows = rows[:200]
            self._workbench_warning(page, 'upstream_items_bounded')
        seen = set()
        for row in rows:
            if not isinstance(row, dict):
                self._workbench_warning(page, 'upstream_item_invalid')
                continue
            session_id = row.get('session_id')
            try:
                session_id = validate_identifier(session_id)
            except MuseWorkbenchError:
                self._workbench_warning(page, 'upstream_item_invalid')
                continue
            if session_id in seen:
                self._workbench_warning(page, 'upstream_item_invalid')
                continue
            seen.add(session_id)
            activity_at = None
            stamp = row.get('activity_at', row.get('updated_at'))
            if stamp is not None:
                try:
                    activity_at = validate_timestamp(stamp)
                except MuseWorkbenchError:
                    self._workbench_warning(page, 'upstream_item_invalid')
            activity_state = row.get('activity_state')
            if activity_state not in ('running', 'idle'):
                activity_state = 'unknown'
            page['items'].append({'upstream_session_id': session_id,
                'display_name': display_title(row.get('title')),
                'activity_at': activity_at, 'activity_state': activity_state})
        self._workbench_warning(page, 'upstream_pagination_unverified')
        page['source_status'] = 'partial'
        page['observed_at'] = datetime.now(timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')  # noqa: UP017 - Python 3.10
        self._workbench_owner(owner)
        return page

    @staticmethod
    def _workbench_sequence(value):
        if type(value) is int:
            return value if 0 <= value <= MAX_SAFE_INTEGER else None
        if (isinstance(value, str) and value.isascii() and value.isdigit()
                and len(value) <= 16 and (value == '0' or not value.startswith('0'))):
            sequence = int(value)
            return sequence if sequence <= MAX_SAFE_INTEGER else None
        return None

    @staticmethod
    def _workbench_scope(item):
        """Return only unambiguous explicit session/thread scope evidence."""
        found = []
        try:
            scopes = [item]
            if 'scope' in item:
                if not isinstance(item['scope'], dict):
                    return None
                scopes.append(item['scope'])
                if 'runtime_request_trace' in item['scope']:
                    if not isinstance(item['scope']['runtime_request_trace'], dict):
                        return None
                    scopes.append(item['scope']['runtime_request_trace'])
            if 'runtime_request_trace' in item:
                if not isinstance(item['runtime_request_trace'], dict):
                    return None
                scopes.append(item['runtime_request_trace'])
            for scope in scopes:
                for key in ('session_id', 'thread_id'):
                    if key in scope:
                        found.append(validate_identifier(scope[key]))
        except MuseWorkbenchError:
            return None
        if not found or any(value != found[0] for value in found):
            return None
        return found[0]

    def workbench_history_page(self, owner, session_id, before, account_id, expected_revision):
        account_id, expected_revision = self._workbench_revision(account_id, expected_revision)
        try:
            session_id = validate_identifier(session_id)
        except MuseWorkbenchError:
            raise MuseError('invalid_muse_id', 'Muse 会话标识不合法。', 400) from None
        if before is not None and (type(before) is not int or not 1 <= before <= MAX_SAFE_INTEGER):
            raise MuseError('invalid_cursor', '历史游标不合法。', 400)
        page = {'chat_events': [], 'has_more_before': False, 'before_seq': None,
                'source_status': 'unavailable', 'warning_codes': []}
        params = {'limit': 60, 'session_id': session_id, 'transcript_mode': 'messages'}
        if before is not None:
            params['before_seq'] = before
        result, error = self._workbench_request(owner, account_id, expected_revision, '/chat/history',
            params=params, max_response_bytes=512 * 1024)
        if error is not None:
            self._workbench_source_error(page, error)
            return page
        if not isinstance(result, dict) or not isinstance(result.get('chat_events'), list) or type(result.get('has_more', False)) is not bool:
            self._workbench_warning(page, 'upstream_item_invalid')
            return page
        events = result['chat_events']
        if len(events) > 60:
            events = events[:60]
            self._workbench_warning(page, 'upstream_items_bounded')
        seen = set()
        for event in events:
            if not isinstance(event, dict):
                self._workbench_warning(page, 'upstream_item_invalid')
                continue
            if (any(key in event for key in ('session_id', 'thread_id', 'scope', 'runtime_request_trace'))
                    and self._workbench_scope(event) != session_id):
                self._workbench_warning(page, 'upstream_item_invalid')
                continue
            sequence = self._workbench_sequence(event.get('seq'))
            if sequence is None or sequence in seen or before is not None and sequence >= before:
                self._workbench_warning(page, 'upstream_item_invalid')
                continue
            seen.add(sequence)
            page['chat_events'].append(event)
        page['has_more_before'] = result.get('has_more', False)
        if page['has_more_before'] and page['chat_events']:
            page['before_seq'] = min(seen)
            if page['before_seq'] == 0:
                page['has_more_before'] = False
        elif page['has_more_before']:
            page['has_more_before'] = False
            self._workbench_warning(page, 'upstream_item_invalid')
        if 'upstream_item_invalid' in page['warning_codes'] or 'upstream_items_bounded' in page['warning_codes']:
            page['source_status'] = 'partial'
        else:
            page['source_status'] = 'ok'
        self._workbench_owner(owner)
        return page

    def workbench_approvals_page(self, owner, session_id, account_id, expected_revision):
        account_id, expected_revision = self._workbench_revision(account_id, expected_revision)
        try:
            session_id = validate_identifier(session_id)
        except MuseWorkbenchError:
            raise MuseError('invalid_muse_id', 'Muse 会话标识不合法。', 400) from None
        page = {'pending_approvals': [], 'source_status': 'unavailable', 'warning_codes': []}
        result, error = self._workbench_request(owner, account_id, expected_revision, '/approvals',
            max_response_bytes=256 * 1024, service=1)
        if error is not None:
            self._workbench_source_error(page, error)
            return page
        page = self._workbench_parse_approvals(result, session_id)
        self._workbench_owner(owner)
        return page

    @staticmethod
    def _workbench_parse_approvals(result, session_id):
        """Normalize bounded evidence without acquiring a second account lease."""
        page = {'pending_approvals': [], 'source_status': 'unavailable', 'warning_codes': []}
        if not isinstance(result, dict):
            MuseService._workbench_warning(page, 'upstream_item_invalid')
            return page
        rows = result.get('pending_approvals', result.get('pending'))
        if not isinstance(rows, list):
            MuseService._workbench_warning(page, 'upstream_item_invalid')
            return page
        if len(rows) > 100:
            rows = rows[:100]
            MuseService._workbench_warning(page, 'upstream_items_bounded')
        candidates, counts = [], {}
        for row in rows:
            if not isinstance(row, dict):
                MuseService._workbench_warning(page, 'upstream_item_invalid')
                continue
            try:
                approval_id = validate_identifier(row.get('approval_id'))
            except MuseWorkbenchError:
                MuseService._workbench_warning(page, 'upstream_item_invalid')
                continue
            # Any duplicate native approval identity is ambiguous, even if
            # another copy claims a different session, status or revision.
            counts[approval_id] = counts.get(approval_id, 0) + 1
            if (row.get('status') != 'pending' or type(row.get('message_revision')) is not int
                    or not 0 <= row['message_revision'] <= MAX_SAFE_INTEGER):
                MuseService._workbench_warning(page, 'upstream_item_invalid')
                continue
            scope = MuseService._workbench_scope(row)
            if scope is None or scope != session_id:
                MuseService._workbench_warning(page, 'upstream_item_invalid')
                continue
            candidates.append({'approval_id': approval_id, 'message_revision': row['message_revision'],
                               'session_id': scope, 'status': 'pending'})
        for row in candidates:
            if counts[row['approval_id']] == 1:
                page['pending_approvals'].append(row)
            else:
                MuseService._workbench_warning(page, 'upstream_item_invalid')
        page['source_status'] = 'partial' if page['warning_codes'] else 'ok'
        return page

    def history(self, owner, session_id, before=None, account_id=None, expected_revision=None, after=None, continuation=None):
        params = {'limit': 60, 'session_id': identifier(session_id), 'transcript_mode': 'messages'}
        if before is not None:
            if not isinstance(before, int) or before < 1:
                raise MuseError('invalid_cursor', '历史游标不合法。', 400)
            params['before_seq'] = before
        if after is not None:
            if not isinstance(after, int) or after < 1:
                raise MuseError('invalid_cursor', '历史游标不合法。', 400)
            if continuation is not None:
                if not isinstance(continuation, int) or continuation < 1:
                    raise MuseError('invalid_cursor', '历史游标不合法。', 400)
                params['before_seq'] = continuation
        # Keep one account lease for all pages; account replacement waits for
        # the read, while other operations on the account remain concurrent.
        with self._lease(owner, account_id, expected_revision) as (_, client):
            result = client.request('GET', '/chat/history', params)
            if not isinstance(result, dict) or not isinstance(result.get('chat_events', []), list):
                raise MuseError('muse_protocol', 'Muse 返回的历史格式不合法。')
            events = result.get('chat_events', [])
            if after is None:
                result.setdefault('has_more_before', bool(result.get('has_more')))
                result.setdefault('has_more_after', False)
                return result
            collected = list(events)
            has_more = bool(result.get('has_more'))
            cursor = min((int(event['seq']) for event in collected if str(event.get('seq', '')).isdigit()), default=None)
            pages = 0
            while has_more and cursor is not None and cursor > after and pages < 10:
                page = client.request('GET', '/chat/history', {**params, 'before_seq': cursor})
                if not isinstance(page, dict) or not isinstance(page.get('chat_events', []), list):
                    raise MuseError('muse_protocol', 'Muse 返回的历史格式不合法。')
                older_events = page['chat_events']
                next_cursor = min((int(event['seq']) for event in older_events if str(event.get('seq', '')).isdigit()), default=None)
                if not older_events or next_cursor is None or next_cursor >= cursor:
                    has_more = False
                    break
                collected = older_events + collected
                cursor, has_more = next_cursor, bool(page.get('has_more'))
                pages += 1
            if cursor is not None and cursor > after and pages == 10 and has_more:
                result['chat_events'] = collected
                result['has_more_after'] = True
                result['continuation_before_seq'] = cursor
                result['has_more_before'] = bool(result.get('has_more'))
                return result
            result['chat_events'] = [event for event in collected
                                     if str(event.get('seq', '')).isdigit() and int(event['seq']) > after]
            result['has_more_after'] = bool(has_more and cursor is not None and cursor > after)
            result['continuation_before_seq'] = cursor if result['has_more_after'] else None
            result['has_more_before'] = bool(result.get('has_more'))
            return result

    def _mutate(self, owner, request_id, action, values, operation, account_id=None, expected_revision=None,
                required_auto_session=None, expected_settings_revision=None, required_auto_approve_all=False,
                *, workbench_receipt_binding=None):
        request_id = identifier(request_id)
        options = ({'workbench_receipt_binding': workbench_receipt_binding}
                   if workbench_receipt_binding is not None else {})
        previous = self.repository.claim(owner, request_id, action, values, account_id, expected_revision,
                                         required_auto_session, expected_settings_revision, required_auto_approve_all,
                                         **options)
        if previous is not None:
            return previous
        try:
            result = operation()
        except MuseError as exc:
            # Definitive server rejection is different from uncertain delivery.
            state = ('rejected' if exc.code in ('muse_rejected', 'muse_disconnected', 'muse_login_expired') else
                     'retryable' if exc.code in self.DEFINITELY_NOT_DISPATCHED else 'unknown')
            return self.repository.finish(owner, request_id, state, {'error': exc.code, 'detail': exc.detail},
                                          account_id, expected_revision)
        except Exception:
            # Never leave a durable claim in dispatching after an unexpected
            # application failure. Delivery remains indeterminate and must not
            # be replayed automatically.
            return self.repository.finish(owner, request_id, 'unknown', {'error': 'muse_internal'},
                                          account_id, expected_revision)
        return self.repository.finish(owner, request_id, 'confirmed', result or {}, account_id, expected_revision)

    @staticmethod
    def _send_values(session_id, text, reply_to=None):
        identifier(session_id)
        if not isinstance(text, str) or not text.strip() or len(text) > 30000:
            raise MuseError('invalid_message', '消息长度需在 1 到 30000 字符之间。', 400)
        values = {'message': text, 'session_id': session_id,
                  'capabilities': ['chat_cancel', 'delta_stream']}
        if reply_to:
            values['reply_to_message_id'] = identifier(reply_to)
        return values

    def _leased_send(self, owner, request_id, values, account, client, *, workbench_receipt_binding=None):
        account_id = account['account_id']
        values['node_id'] = str(uuid.uuid5(uuid.NAMESPACE_URL, 'agent-fleet:muse:' + owner + ':' + account_id))
        return self._mutate(owner, request_id, 'send', values,
            lambda: client.request('POST', '/chat/stream', values, subscription=True), account_id, account['revision'],
            workbench_receipt_binding=workbench_receipt_binding)

    def send(self, owner, session_id, text, request_id, reply_to=None, account_id=None, expected_revision=None,
             *, workbench_receipt_binding=None):
        values = self._send_values(session_id, text, reply_to)
        with self._lease(owner, account_id, expected_revision) as (account, client):
            return self._leased_send(owner, request_id, values, account, client,
                                     workbench_receipt_binding=workbench_receipt_binding)

    def _leased_cancel(self, owner, request_id, values, account, client, *, workbench_receipt_binding=None):
        return self._mutate(owner, request_id, 'cancel', values,
            lambda: client.request('POST', '/chat/cancel', values), account['account_id'], account['revision'],
            workbench_receipt_binding=workbench_receipt_binding)

    def cancel(self, owner, session_id, request_id, account_id=None, expected_revision=None,
               *, workbench_receipt_binding=None):
        values = {'session_id': identifier(session_id)}
        with self._lease(owner, account_id, expected_revision) as (account, client):
            return self._leased_cancel(owner, request_id, values, account, client,
                                       workbench_receipt_binding=workbench_receipt_binding)

    @contextmanager
    def _workbench_write_lease(self, owner, account_id, expected_revision, proof, recheck, protocol):
        from hub.infrastructure.muse_workbench_receipts import MuseReceiptBinding
        if type(proof) is not MuseReceiptBinding or proof.protocol != protocol or not callable(recheck):
            raise MuseError('invalid_muse_proof', 'Muse 操作凭证不合法。', 400)
        with self.owner_operation(owner) as allowed:
            if allowed is not True:
                raise MuseError('forbidden', '当前账号已无法访问 Muse 工作台。', 403)
            with self._lease(owner, account_id, expected_revision) as leased:
                self._workbench_owner(owner)
                recheck()
                yield leased

    def workbench_send(self, owner, session_id, text, request_id, account_id, expected_revision, proof, recheck):
        account_id, expected_revision = self._workbench_revision(account_id, expected_revision)
        values = self._send_values(session_id, text)
        with self._workbench_write_lease(owner, account_id, expected_revision, proof, recheck,
                                         'muse_send_v1') as (account, client):
            return self._leased_send(owner, request_id, values, account, client, workbench_receipt_binding=proof)

    def workbench_cancel(self, owner, session_id, request_id, account_id, expected_revision, proof, recheck):
        account_id, expected_revision = self._workbench_revision(account_id, expected_revision)
        values = {'session_id': identifier(session_id)}
        with self._workbench_write_lease(owner, account_id, expected_revision, proof, recheck,
                                         'muse_cancel_v1') as (account, client):
            return self._leased_cancel(owner, request_id, values, account, client, workbench_receipt_binding=proof)

    def approvals(self, owner, account_id=None, expected_revision=None):
        with self._lease(owner, account_id, expected_revision) as (_, client):
            return client.request('GET', '/approvals', service=1)

    def resource(self, owner, path, account_id=None, expected_revision=None):
        if not isinstance(path, str) or len(path) > 4096:
            raise MuseError('invalid_resource', '文件路径不合法。', 400)
        path = path.removeprefix('sandbox://').lstrip('/')
        parts = [unquote(part) for part in path.split('/')]
        if (len(parts) < 2 or parts[0] != 'workspace' or
                any(part in ('', '.', '..') or any(c in part for c in '/\\\0%?#') for part in parts)):
            raise MuseError('invalid_resource', '只能读取 Muse workspace 中的文件。', 400)
        path = '/'.join(parts)
        with self._lease(owner, account_id, expected_revision) as (_, leased_client):
            return self._read_resource(leased_client, path, parts)

    @staticmethod
    def _read_resource(client, path, parts):
        content = bytearray()
        while len(content) <= 8 * 1024 * 1024:
            chunk = client.request('POST', '/fs/read', {'path': path, 'offset': len(content), 'len': 1024 * 1024})
            if (not isinstance(chunk, dict) or type(chunk.get('len')) is not int or
                    type(chunk.get('eof')) is not bool):
                raise MuseError('muse_resource', 'Muse 文件数据不完整。')
            try:
                raw = base64.b64decode(chunk['data_base64'], validate=True)
            except (KeyError, ValueError, TypeError):
                raise MuseError('muse_resource', 'Muse 文件数据不完整。') from None
            if len(raw) != chunk.get('len') or len(raw) > 1024 * 1024:
                raise MuseError('muse_resource', 'Muse 文件长度不匹配。')
            content.extend(raw)
            if len(content) > 8 * 1024 * 1024:
                break
            if chunk.get('eof'):
                mime = 'application/octet-stream'
                if content.startswith(b'\x89PNG\r\n\x1a\n'): mime = 'image/png'
                elif content.startswith(b'\xff\xd8\xff'): mime = 'image/jpeg'
                elif content[:6] in (b'GIF87a', b'GIF89a'): mime = 'image/gif'
                elif content[:4] == b'RIFF' and content[8:12] == b'WEBP': mime = 'image/webp'
                return {'filename': parts[-1], 'mime': mime, 'data_base64': base64.b64encode(content).decode()}
            if not raw:
                raise MuseError('muse_resource', 'Muse 文件读取没有继续推进。')
        raise MuseError('muse_resource_large', '当前支持查看和下载 8 MB 以内的文件。', 413)

    @staticmethod
    def _decision_values(approval_id, decision, revision, automatic=False):
        identifier(approval_id)
        if decision not in ('allow_once', 'deny') or type(revision) is not int or revision < 0:
            raise MuseError('invalid_decision', '审批决定或版本不合法。', 400)
        # One decision per remote approval revision, including across processes.
        request_id = 'approval:' + approval_id + ':' + str(revision)
        values = {'decision': decision, 'expected_message_revision': revision,
                  'notification_channel': 'ui', 'reason': 'Agent Fleet 自动审批' if automatic else 'Agent Fleet 手动审批'}
        return request_id, values

    def _leased_decide(self, owner, approval_id, request_id, values, account, client, *, automatic=False,
                       required_auto_session=None, expected_settings_revision=None, required_auto_approve_all=False,
                       workbench_receipt_binding=None):
        return self._mutate(
            owner, request_id, 'auto_approve' if automatic else 'approval', values,
            lambda: client.request('POST', '/approvals/' + approval_id + '/decide', values, service=1),
            account['account_id'], account['revision'], required_auto_session, expected_settings_revision,
            required_auto_approve_all, workbench_receipt_binding=workbench_receipt_binding)

    def decide(self, owner, approval_id, decision, revision, *, automatic=False, account_id=None, expected_revision=None,
               required_auto_session=None, expected_settings_revision=None, required_auto_approve_all=False,
               workbench_receipt_binding=None):
        request_id, values = self._decision_values(approval_id, decision, revision, automatic)
        with self._lease(owner, account_id, expected_revision) as (account, client):
            def dispatch():
                return self._leased_decide(owner, approval_id, request_id, values, account, client,
                    automatic=automatic, required_auto_session=required_auto_session,
                    expected_settings_revision=expected_settings_revision,
                    required_auto_approve_all=required_auto_approve_all,
                    workbench_receipt_binding=workbench_receipt_binding)
            if automatic:
                with self.owner_operation(owner) as allowed:
                    if allowed:
                        return dispatch()
                return None
            return dispatch()

    def workbench_decide(self, owner, session_id, approval_id, decision, revision,
                         account_id, expected_revision, proof, recheck):
        account_id, expected_revision = self._workbench_revision(account_id, expected_revision)
        identifier(session_id)
        request_id, values = self._decision_values(approval_id, decision, revision)
        if revision > MAX_SAFE_INTEGER:
            raise MuseError('invalid_decision', '审批决定或版本不合法。', 400)
        with self._workbench_write_lease(owner, account_id, expected_revision, proof, recheck,
                                         'muse_decision_v1') as (account, client):
            try:
                result = client.request('GET', '/approvals', service=1, max_response_bytes=256 * 1024)
            except MuseError as exc:
                if exc.code in ('muse_connection_changed', 'muse_disconnected', 'invalid_muse_id',
                                'invalid_muse_account', 'muse_account_busy', 'forbidden',
                                'muse_authorization_unavailable'):
                    raise
                raise MuseError('muse_source_unavailable', '当前 Muse 审批来源暂时无法核实。', 503) from None
            except Exception:  # noqa: BLE001 - source exceptions may contain credential URLs
                raise MuseError('muse_source_unavailable', '当前 Muse 审批来源暂时无法核实。', 503) from None
            self._workbench_owner(owner)
            recheck()
            page = self._workbench_parse_approvals(result, session_id)
            if page['source_status'] == 'unavailable' or 'upstream_items_bounded' in page['warning_codes']:
                raise MuseError('muse_source_unavailable', '当前 Muse 审批来源暂时无法核实。', 503)
            if not any(item['approval_id'] == approval_id and item['message_revision'] == revision
                       for item in page['pending_approvals']):
                raise MuseError('muse_approval_changed', '当前 Muse 审批已变化，请重新加载。', 409)
            return self._leased_decide(owner, approval_id, request_id, values, account, client,
                                       workbench_receipt_binding=proof)

    def settings(self, owner, sessions=None, account_id=None, expected_revision=None, expected_connection_revision=None,
                session_id=None, enabled=None, auto_approve_all=None):
        if session_id is not None:
            if sessions is not None or auto_approve_all is not None:
                raise MuseError('invalid_settings', '每次只能更新一种自动审批设置。', 400)
            session_id = identifier(session_id)
            if type(enabled) is not bool:
                raise MuseError('invalid_settings', '自动审批开关不合法。', 400)
            with self._lock(owner, account_id), self._lease(owner, account_id, expected_connection_revision) as (account, _):
                available = {s['session_id'] for s in self.sessions(owner, account['account_id'], account['revision']).get('sessions', [])}
                if session_id not in available:
                    raise MuseError('invalid_settings', '只能为当前 Muse 账号已有的会话开启自动审批。', 400)
                self.repository.update_session_setting(owner, account['account_id'], session_id, enabled,
                                                       expected_revision, account['revision'])
            self.start()
            return self.status(owner, account['account_id'])
        if auto_approve_all is not None:
            if type(auto_approve_all) is not bool or sessions is not None:
                raise MuseError('invalid_settings', '账号级自动审批开关不合法。', 400)
            with self._lock(owner, account_id), self._lease(owner, account_id, expected_connection_revision) as (account, _):
                self.repository.settings(owner, {'auto_approve_all': auto_approve_all}, account['account_id'],
                                         expected_revision, account['revision'])
            self.start()
            return self.status(owner, account['account_id'])
        if not isinstance(sessions, list) or len(sessions) > 20:
            raise MuseError('invalid_settings', '最多为 20 个会话开启自动审批。', 400)
        sessions = list(dict.fromkeys(identifier(v) for v in sessions))
        with self._lock(owner, account_id), self._lease(owner, account_id, expected_connection_revision) as (account, _):
            account_id = account['account_id']
            available = {s['session_id'] for s in self.sessions(owner, account_id, account['revision']).get('sessions', [])}
            if not set(sessions) <= available:
                raise MuseError('invalid_settings', '只能为当前 Muse 账号已有的会话开启自动审批。', 400)
            self.repository.settings(owner, {'auto_approve_sessions': sessions}, account_id, expected_revision,
                                     account['revision'])
        self.start()
        return self.status(owner, account_id)

    def auto_approve_once(self, owner, account_id=None):
        if not self.owner_enabled(owner):
            return
        account = self.repository.account(owner, account_id)
        settings = account['settings'] if account else {}
        approve_all = settings.get('auto_approve_all') is True
        scopes = set(settings.get('auto_approve_sessions', []))
        if not approve_all and not scopes:
            return
        approvals = self.approvals(owner, account['account_id'], account['revision'])
        for item in approvals.get('pending_approvals', approvals.get('pending', [])):
            scope = item.get('scope') or {}
            trace = scope.get('runtime_request_trace') or item.get('runtime_request_trace') or {}
            session_id = (item.get('session_id') or scope.get('session_id') or
                          scope.get('thread_id') or item.get('thread_id') or trace.get('thread_id'))
            # Taskless/background requests and unscoped confirmations stay
            # manual. A selected chat cannot grant permissions to another.
            if item.get('status') not in (None, 'pending'):
                continue
            with self._lock(owner, account['account_id']):
                current = self.repository.account(owner, account['account_id'])
                if not current or current['revision'] != account['revision']:
                    return
                current_settings = current['settings']
                scopes = set(current_settings.get('auto_approve_sessions', []))
                approve_all = current_settings.get('auto_approve_all') is True
                if not approve_all and session_id not in scopes:
                    continue
                if not self.owner_enabled(owner):
                    return
                revision = item.get('message_revision', 0)
                try:
                    self.decide(owner, item.get('approval_id'), 'allow_once', revision, automatic=True,
                                account_id=account['account_id'], expected_revision=account['revision'],
                                required_auto_session=None if approve_all else session_id,
                                expected_settings_revision=current['settings_revision'],
                                required_auto_approve_all=approve_all)
                except MuseError as exc:
                    if exc.code != 'muse_approval_revoked':
                        raise

    @staticmethod
    def _identity_digest(value):
        return hashlib.sha256(str(value).encode('utf-8')).hexdigest()[:12]

    def _auto_approve_tick(self):
        try:
            accounts = self.repository.enabled_accounts()
        except Exception as exc:
            log_failure(logger, 'muse_auto_approval_repository_failed', exc)
            return
        # These entries live in process memory and the backing accounts table
        # allows disconnect/recreate cycles. Drop keys for accounts that no
        # longer request auto-approval before consulting the retry window, so
        # stale failures cannot accumulate for the lifetime of this worker.
        active_keys = {
            (entry.get('owner') if isinstance(entry, dict) else None,
             entry.get('account_id') if isinstance(entry, dict) else None)
            for entry in accounts
        }
        for key in self._approval_fail_until.keys() - active_keys:
            self._approval_fail_until.pop(key, None)
        now = time.monotonic()
        for entry in accounts:
            owner = entry.get('owner') if isinstance(entry, dict) else None
            account_id = entry.get('account_id') if isinstance(entry, dict) else None
            key = (owner, account_id)
            if now < self._approval_fail_until.get(key, 0):
                continue  # backoff window
            try:
                self.auto_approve_once(owner, account_id)
                self._approval_fail_until.pop(key, None)
            except Exception as exc:
                self._approval_fail_until[key] = time.monotonic() + self.APPROVAL_RETRY_BACKOFF_S
                log_failure(logger, 'muse_auto_approval_account_failed', exc,
                            owner_hash=self._identity_digest(owner),
                            account_hash=self._identity_digest(account_id))

    def start(self):
        with self.worker_lock:
            if self.worker is not None:
                return
            def run():
                while not self.stop_event.wait(5):
                    self._auto_approve_tick()
            self.worker = threading.Thread(target=run, name='muse-approvals', daemon=True)
            self.worker.start()

    def close(self):
        self.stop_event.set()
        with self.worker_lock:
            worker = self.worker
        if worker is not None and worker is not threading.current_thread():
            worker.join(timeout=6)
        with self.worker_lock:
            if self.worker is worker:
                self.worker = None
