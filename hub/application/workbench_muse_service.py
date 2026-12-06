"""Account/revision-bound W5 projection over the original Muse authority."""
from __future__ import annotations

import hashlib
import json
import re
from urllib.parse import urlsplit

from hub.domain.workbench_muse import (
    MAX_SAFE_INTEGER,
    MUSE_WARNING_CODES,
    MuseWorkbenchError,
    catalog_summary,
    operation_digest,
    serialize_catalog_page,
    validate_actor,
    validate_digest,
    validate_limit,
    validate_muse_request,
    validate_request_id,
    validate_text,
)
from hub.infrastructure.muse_workbench_receipts import MuseReceiptBinding


class WorkbenchMuseService:
    def __init__(self, *, codec, repository, muse, actor_authorized=None):
        self.codec, self.repository, self.muse = codec, repository, muse
        self.actor_authorized = actor_authorized or (lambda actor: False)

    def _actor(self, actor):
        validate_actor(actor)
        try:
            allowed = self.actor_authorized(actor)
        except Exception:
            raise MuseWorkbenchError('muse_authorization_unavailable', 503) from None
        if allowed is not True:
            raise MuseWorkbenchError('forbidden', 403)

    def _account(self, actor, account, revision):
        self._actor(actor)
        metadata = self.muse.repository.account_metadata_readonly(actor, account)
        if metadata is None or metadata['revision'] != revision:
            raise MuseWorkbenchError('muse_connection_changed', 409)
        return metadata

    def _account_ref(self, actor, account_ref):
        parsed = self.codec.decode_muse_account(account_ref, actor=actor)
        self._account(actor, parsed['account_id'], parsed['connection_revision'])
        return parsed['account_id'], parsed['connection_revision']

    def _binding(self, actor, ref):
        binding_id = self.codec.decode_ref(actor, 'muse', ref)
        self._actor(actor)
        binding = self.repository.get_binding(actor, binding_id)
        if binding is None:
            raise MuseWorkbenchError('muse_session_not_found', 404)
        self._account(actor, binding.account_id, binding.connection_revision)
        return binding

    def _live_ready(self):
        # Fail before the legacy lease's lazy RW/key initializer can recreate a
        # missing private store or replace missing credentials.
        return self.muse.repository.assert_workbench_live_ready()

    def _recheck(self, actor, ref, original):
        current = self._binding(actor, ref)
        if current != original:
            raise MuseWorkbenchError('muse_connection_changed', 409)

    @staticmethod
    def _ref(ref):
        return {'kind': 'muse', 'id': ref}

    @staticmethod
    def _capabilities():
        return {'read': True, 'message': True, 'control': True}

    def capabilities(self, actor):
        self._actor(actor)
        return {'schema_version': 1, 'enabled': True}

    def accounts(self, actor):
        self._actor(actor)
        page = self.muse.repository.list_account_metadata_readonly(actor, limit=100)
        accounts = [{'account_ref': self.codec.encode_muse_account(actor, row['account_id'], row['revision']),
                     'label': row['label']} for row in page['accounts']]
        self._actor(actor)
        return {'schema_version': 1, 'accounts': accounts,
                'source_status': 'partial' if page['has_more'] else 'ok',
                'warning_codes': ['account_inventory_bounded'] if page['has_more'] else []}

    def catalog(self, actor, account_ref, *, limit=50, cursor=None):
        validate_limit(limit)
        account, revision = self._account_ref(actor, account_ref)
        position = {} if cursor is None else self.codec.decode_muse_catalog_cursor(
            cursor, actor=actor, account_ref=account_ref, limit=limit)
        page = self.repository.page(actor, account, revision, limit=limit,
                                    **{key: position[key] for key in ('snapshot', 'before') if key in position})
        items = []
        for metadata in page['items']:
            binding = self.repository.get_binding(actor, metadata['binding_id'])
            if binding is None or (binding.account_id, binding.connection_revision) != (account, revision):
                raise MuseWorkbenchError('muse_record_invalid', 503)
            ref = self.codec.encode_ref(actor, 'muse', binding.binding_id)
            items.append(catalog_summary(binding, ref, metadata,
                                         capabilities=self._capabilities()))
        next_cursor = None
        if page['has_more']:
            next_cursor = self.codec.encode_muse_catalog_cursor(actor, account_ref, snapshot=page['snapshot'],
                                                               before=page['next_before'], limit=limit)
        self._account(actor, account, revision)
        return serialize_catalog_page({'items': items, 'next_cursor': next_cursor,
            **{key: page[key] for key in ('source_status', 'warning_codes', 'refreshed_at')}})

    def refresh(self, actor, raw):
        if (not isinstance(raw, dict) or set(raw) != {'schema_version', 'account_ref', 'request_id'}
                or type(raw['schema_version']) is not int or raw['schema_version'] != 1):
            raise MuseWorkbenchError('invalid_muse_request')
        request = validate_request_id(raw['request_id'])
        account, revision = self._account_ref(actor, raw['account_ref'])
        self._live_ready()
        digest = hashlib.sha256(json.dumps({'schema_version': 1, 'account_ref': raw['account_ref']},
            sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()
        claim = self.repository.claim_refresh(actor, account, revision, request, digest)
        if claim['claimed']:
            observation = self.muse.workbench_catalog_page(actor, account, revision)
            self._account(actor, account, revision)
            claim = self.repository.complete_refresh(actor, account, revision, request, digest,
                                                     claim['generation'], observation)
        self._account(actor, account, revision)
        return {'schema_version': 1, 'request_id_digest': hashlib.sha256(request.encode('ascii')).hexdigest(),
                'generation': claim['generation'], 'state': claim['state'],
                'catalog': self.catalog(actor, raw['account_ref'], limit=16)}

    def open(self, actor, ref):
        original = self._binding(actor, ref)
        self._recheck(actor, ref, original)
        return {'schema_version': 1, 'ref': self._ref(ref), 'capabilities': self._capabilities()}

    @staticmethod
    def _host(value):
        if not isinstance(value, str) or len(value) > 2048:
            return None
        try:
            url = urlsplit(value)
            host = url.hostname
            if url.scheme not in ('http', 'https') or url.username is not None or url.password is not None:
                return None
            if (host is None or len(host) > 253 or any(len(part) > 63 or not re.fullmatch(
                    r'[a-zA-Z0-9](?:[a-zA-Z0-9-]*[a-zA-Z0-9])?', part) for part in host.split('.'))):
                return None
            return host.lower()
        except ValueError:
            return None

    @classmethod
    def _event(cls, row, event_ref):
        if not isinstance(row, dict) or row.get('role') not in ('user', 'assistant', 'system'):
            return None
        sequence = row.get('seq')
        if type(sequence) is int:
            if not 0 <= sequence <= MAX_SAFE_INTEGER:
                return None
        elif (isinstance(sequence, str) and sequence.isascii() and sequence.isdigit()
              and len(sequence) <= 16 and (sequence == '0' or not sequence.startswith('0'))):
            try:
                sequence = int(sequence)
            except ValueError:
                return None
            if sequence > MAX_SAFE_INTEGER:
                return None
        else:
            return None
        payload = row.get('payload') if isinstance(row.get('payload'), dict) else {}
        if any('visibility' in value and value['visibility'] != 'public' for value in (row, payload)):
            return None
        text = row.get('display_text')
        if text is None and row.get('event_name') in ('message.user', 'message.assistant', 'message.system'):
            content = payload.get('content')
            if isinstance(content, list) and len(content) <= 32:
                if any(isinstance(part, dict) and 'visibility' in part
                       and part.get('visibility') != 'public' for part in content):
                    return None
                parts = [part.get('text') for part in content if isinstance(part, dict) and part.get('type') == 'text']
                if all(isinstance(part, str) for part in parts):
                    text = '\n'.join(parts)
        cards = []
        if row.get('event_name') == 'delta.presentation' and payload.get('kind') == 'browser_task':
            data = payload.get('data')
            if isinstance(data, dict):
                if 'visibility' in data and data.get('visibility') != 'public':
                    return None
                title = data.get('title', 'Browser activity')
                try:
                    validate_text(title, maximum=160, byte_limit=640)
                except MuseWorkbenchError:
                    return None
                site = data.get('current_site')
                steps = data.get('step_count')
                cards.append({'type': 'browser_activity', 'title': title,
                    'site_host': cls._host(site.get('url')) if isinstance(site, dict) else None,
                    'status': data.get('status') if data.get('status') in ('unknown', 'running', 'completed', 'failed') else 'unknown',
                    'step_count': steps if type(steps) is int and 0 <= steps <= 100000 else None})
        if text is None and cards:
            text = ''
        if not isinstance(text, str) or not text and not cards:
            return None
        if text:
            try:
                validate_text(text, maximum=16384, byte_limit=16384, whitespace=True)
            except MuseWorkbenchError:
                return None
        event = {'event_ref': event_ref, 'sequence': str(sequence), 'role': row['role'], 'text': text,
                 'status': row.get('status') if row.get('status') in ('unknown', 'running', 'completed') else 'unknown',
                 'cards': cards}
        if len(json.dumps(event, ensure_ascii=False, separators=(',', ':')).encode('utf-8')) > 16384:
            return None
        return event

    @staticmethod
    def _page_status(page):
        if (not isinstance(page, dict) or page.get('source_status') not in ('ok', 'partial', 'unavailable')
                or not isinstance(page.get('warning_codes'), list) or len(page['warning_codes']) > 10
                or any(not isinstance(code, str) or code not in MUSE_WARNING_CODES for code in page['warning_codes'])
                or len(set(page['warning_codes'])) != len(page['warning_codes'])):
            raise MuseWorkbenchError('muse_source_unavailable', 503)
        return page['source_status'], list(page['warning_codes'])

    def history(self, actor, ref, *, cursor=None):
        self._live_ready()
        binding = self._binding(actor, ref)
        before = None if cursor is None else int(self.codec.decode_muse_history_cursor(cursor, actor=actor,
                                                                                     binding_id=binding.binding_id))
        page = self.muse.workbench_history_page(actor, binding.upstream_session_id, before,
                                               binding.account_id, binding.connection_revision)
        status, warnings = self._page_status(page)
        events = []
        for row in page['chat_events'][:60]:
            event_ref = self.codec.opaque_reference(actor, 'muse-event-v1', binding.binding_id + ':' + str(row.get('seq')))
            event = self._event(row, event_ref)
            if event is not None:
                events.append(event)
            else:
                status = 'partial' if status != 'unavailable' else status
                if 'upstream_item_invalid' not in warnings:
                    warnings.append('upstream_item_invalid')
        older = None
        if page['has_more_before'] and type(page['before_seq']) is int and page['before_seq'] > 0:
            older = self.codec.encode_muse_history_cursor(actor, binding.binding_id, before_seq=str(page['before_seq']))
        self._recheck(actor, ref, binding)
        result = {'schema_version': 1, 'ref': self._ref(ref), 'events': events, 'older_cursor': older,
                  'source_status': status, 'warning_codes': sorted(warnings)}
        # The Flask JSON provider escapes non-ASCII characters by default;
        # budget the actual ASCII wire representation, including its newline.
        if len(json.dumps(result, ensure_ascii=True, separators=(',', ':')).encode('ascii')) + 1 > 512 * 1024:
            raise MuseWorkbenchError('muse_source_unavailable', 503)
        return result

    def approvals(self, actor, ref):
        self._live_ready()
        binding = self._binding(actor, ref)
        page = self.muse.workbench_approvals_page(actor, binding.upstream_session_id,
                                                 binding.account_id, binding.connection_revision)
        status, warnings = self._page_status(page)
        items = [{'approval_ref': self.codec.encode_muse_approval(actor, binding.binding_id, row['approval_id'],
                    message_revision=str(row['message_revision'])), 'summary_code': 'muse_permission_request',
                  'message_revision': str(row['message_revision']), 'allowed_decisions': ['allow_once', 'deny']}
                 for row in page['pending_approvals'][:100]]
        self._recheck(actor, ref, binding)
        return {'schema_version': 1, 'ref': self._ref(ref), 'items': items,
                'source_status': status, 'warning_codes': warnings}

    @staticmethod
    def _envelope(ref, protocol, token, payload_digest, result):
        state = result.get('state')
        if state not in ('confirmed', 'rejected', 'unknown', 'dispatching', 'retryable'):
            raise MuseWorkbenchError('muse_receipt_unavailable', 503)
        return {'schema_version': 1, 'ref': ref, 'protocol': protocol, 'token_digest': token, 'state': state,
                'proof': {'algorithm': 'sha256-workbench-muse-operation-v1', 'digest': payload_digest}}

    def mutate(self, actor, ref, protocol, raw):
        self._live_ready()
        parsed = validate_muse_request(protocol, raw)
        digest = operation_digest(ref, protocol, parsed['request_id'], parsed['payload'])
        binding = self._binding(actor, ref)
        token = hashlib.sha256(parsed['request_id'].encode('ascii')).hexdigest()
        proof = MuseReceiptBinding(binding.binding_id, protocol, token, digest)
        request = 'w5_' + hashlib.sha256(json.dumps([actor, binding.binding_id, protocol, token],
                    ensure_ascii=False, separators=(',', ':')).encode('utf-8')).hexdigest()
        recheck = lambda: self._recheck(actor, ref, binding)
        payload = parsed['payload']
        if protocol == 'muse_send_v1':
            result = self.muse.workbench_send(actor, binding.upstream_session_id, payload['text'], request,
                binding.account_id, binding.connection_revision, proof, recheck)
        elif protocol == 'muse_cancel_v1':
            result = self.muse.workbench_cancel(actor, binding.upstream_session_id, request,
                binding.account_id, binding.connection_revision, proof, recheck)
        else:
            approval = self.codec.decode_muse_approval(payload['approval_ref'], actor=actor, binding_id=binding.binding_id)
            result = self.muse.workbench_decide(actor, binding.upstream_session_id, approval['approval_id'],
                payload['decision'], int(approval['message_revision']), binding.account_id,
                binding.connection_revision, proof, recheck)
        self._recheck(actor, ref, binding)
        return self._envelope(ref, protocol, token, digest, result)

    def receipt(self, actor, ref, *, protocol, token_digest, payload_digest):
        validate_digest(token_digest)
        validate_digest(payload_digest)
        if protocol not in ('muse_send_v1', 'muse_cancel_v1', 'muse_decision_v1'):
            raise MuseWorkbenchError('invalid_muse_protocol')
        binding = self._binding(actor, ref)
        result = self.muse.repository.workbench_receipt_readonly(actor, binding.account_id,
            binding.connection_revision, binding.binding_id, protocol, token_digest, payload_digest)
        self._recheck(actor, ref, binding)
        return {**self._envelope(ref, protocol, token_digest, payload_digest, result),
                'recovery_state': result['recovery_state']}
