"""Local terminal conversation over the existing operator/task/session APIs."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
import hashlib
import json
from pathlib import Path
import re
import secrets
import shlex
import sys
import time
from typing import Callable

from session_schema import is_valid_session_id
from tools import agf_ui as ui
from tools.agf_chat_store import ChatRecord, ChatStore
from tools.agf_chat_terminal import ChatTerminal
from tools.provider_accounts_cli import AccountCliError, ProviderAccountClient

_COMMAND = re.compile(r'cmd_[a-f0-9]{32}\Z')
_TASK = re.compile(r't-[a-f0-9]{12,32}\Z')
_TERMINAL = frozenset({'succeeded', 'failed', 'cancelled', 'expired'})
_REJECTED = frozenset({'failed', 'rejected', 'expired'})
_CORRECTABLE = frozenset({'chat_input_too_long', 'chat_input_invalid', 'chat_invalid_answer',
                         'chat_turn_unconfirmed', 'chat_original_text_required', 'chat_cancel_unconfirmed'})


@dataclass(frozen=True)
class ChatBinding:
    hub: str
    operator_id: str
    machine: str
    project: str
    account_id: str | None
    task_id: str
    session_id: str
    cwd: str


@dataclass(frozen=True)
class ChatUpdate:
    events: tuple[dict, ...] = ()
    cursor: str = '0'
    more: bool = False
    question: dict | None = None
    status: str = '就绪'
    cwd: str | None = None
    session_id: str | None = None


def local_cwd(config_path: Path | None, origin: str, record: ChatRecord, session: dict) -> str | None:
    """Verify private capture routing without opening native credentials/env."""
    import yaml
    from tools.agf import DEFAULT_CONFIG_PATH
    from tools.agf_agy_identity import _read
    from tools.supervisor.model import ManagedSessionManifest
    if not record.session_id:
        return None
    try:
        raw, _ = _read((config_path or DEFAULT_CONFIG_PATH).expanduser(), 65536)
        cfg = yaml.safe_load(raw)
        if (not isinstance(cfg, dict) or cfg.get('machine') != record.machine
                or ProviderAccountClient(cfg.get('hub')).origin != origin):
            raise ValueError('routing_changed')
        project = Path(cfg['projects'][record.project]['path']).expanduser().resolve(strict=True)
        root = Path(cfg['supervisor']['manifest_dir']).expanduser()
        cache = Path(cfg.get('cache_dir') or Path.home() / '.cache/agent-fleet').expanduser()
        raw, _ = _read(root / (record.session_id + '.json'), 32768)
        manifest = ManagedSessionManifest.from_json(raw.decode('utf-8'))
        raw, _ = _read(cache / 'conversations' / (record.session_id + '.json'), 32768, private=True)
        capture = json.loads(raw)
        expected = project.parent / (project.name + '.fleet-worktrees') / record.task_id
        if (manifest.session_id != record.session_id or manifest.machine_id != record.machine
                or manifest.agent != 'agy' or manifest.attempt_id != session.get('attempt_id')
                or manifest.capability_manifest.get('provider_account_id') != record.account_id
                or capture.get('task_id') != record.task_id or capture.get('project') != record.project
                or capture.get('attempt_id') != session.get('attempt_id') or capture.get('pruned')
                or capture.get('execution_cwd') != str(expected) or expected.is_symlink()
                or expected.resolve(strict=True) != expected):
            raise ValueError('cwd_binding_changed')
        return str(expected)
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError) as exc:
        raise AccountCliError('chat_worktree_unverified') from exc


class ChatController:
    """One serialized conversation; the UI owns its single bounded I/O worker."""
    def __init__(self, client: ProviderAccountClient, store: ChatStore, record: ChatRecord,
                 *, cwd_resolver: Callable[[ChatRecord, dict], str | None]):
        self.client, self.store, self.record = client, store, record
        self.cwd_resolver = cwd_resolver
        self.binding: ChatBinding | None = None

    def _save(self, **changes) -> None:
        candidate = replace(self.record, **changes)
        if candidate != self.record:
            self.record = self.store.save(candidate, expected_revision=self.record.revision)

    def _task(self, value: dict) -> dict:
        task = value.get('task')
        row = self.record
        if (not isinstance(task, dict) or not isinstance(task.get('task_id'), str)
                or not _TASK.fullmatch(task['task_id'])
                or task.get('machine') != row.machine or task.get('project') != row.project
                or task.get('requested_by') != self.store.operator_id or task.get('agent_type') != 'agy'
                or task.get('provider_account_id') != row.account_id
                or row.task_id is not None and task['task_id'] != row.task_id
                or row.session_id is not None and task.get('session_id') != row.session_id):
            raise AccountCliError('chat_binding_changed')
        sid = task.get('session_id')
        if sid is not None and not is_valid_session_id(sid):
            raise AccountCliError('invalid_response')
        self._save(task_id=task['task_id'], session_id=sid)
        return task

    def _session(self, *, deadline: float) -> dict:
        sid = self.record.session_id
        value = self.client.request('/api/sessions/' + sid, deadline=deadline).get('session')
        prefix = 'runner_' + hashlib.sha256(self.record.machine.encode()).hexdigest()[:16] + '_'
        if (not isinstance(value, dict) or value.get('session_id') != sid or value.get('managed') is not True
                or value.get('machine_id') != self.record.machine or value.get('agent_family') != 'agy'
                or not isinstance(value.get('attempt_id'), str) or sid != prefix + value['attempt_id']):
            raise AccountCliError('chat_binding_changed')
        cwd = self.cwd_resolver(self.record, value)
        if cwd is None and self.binding is not None:
            raise AccountCliError('chat_worktree_unverified')
        if cwd is not None:
            binding = ChatBinding(self.client.origin, self.store.operator_id, self.record.machine,
                self.record.project, self.record.account_id, self.record.task_id, sid, cwd)
            if self.binding is not None and binding != self.binding:
                raise AccountCliError('chat_binding_changed')
            self.binding = binding
        return value

    def _account(self, *, deadline: float) -> None:
        identifier = self.record.account_id
        if identifier is None:
            return
        value = self.client.request('/api/provider-accounts/' + identifier, deadline=deadline).get('account')
        if not isinstance(value, dict) or value.get('account_id') != identifier or value.get('machine') != self.record.machine:
            raise AccountCliError('chat_binding_changed')
        if value.get('state') != 'ready' or value.get('enabled') is not True:
            raise AccountCliError('provider_account_not_ready')

    def _pending(self, kind: str, content: str, **fields) -> dict:
        digest = hashlib.sha256(content.encode('utf-8')).hexdigest()
        pending = self.record.pending
        if pending is not None:
            if pending['kind'] != kind or pending['digest'] != digest or any(pending.get(k) != v for k, v in fields.items()):
                raise AccountCliError('chat_original_text_required')
            return pending
        pending = {'kind': kind, 'token': 'chat-' + secrets.token_hex(16), 'digest': digest, **fields}
        self._save(pending=pending, phase='unknown')
        return pending

    def _command(self, value: dict) -> str:
        cid = value.get('command_id')
        if (value.get('session_id') != self.record.session_id or not isinstance(cid, str)
                or not _COMMAND.fullmatch(cid)):
            raise AccountCliError('invalid_response')
        return cid

    def send_text(self, text: str) -> None:
        if not text.strip():
            return
        if len(text) > 2000 or '\x00' in text:
            raise AccountCliError('chat_input_too_long')
        deadline = time.monotonic() + 15
        self._account(deadline=deadline)
        if self.record.task_id is None or (self.record.pending or {}).get('kind') == 'task':
            pending = self._pending('task', text)
            body = {'machine': self.record.machine, 'project': self.record.project,
                    'agent_type': 'agy', 'instruction': text, 'client_token': pending['token']}
            if self.record.account_id is not None:
                body['provider_account_id'] = self.record.account_id
            self._task(self.client.request('/api/tasks', body, deadline=deadline))
            self._save(pending=None, phase='active')
            return
        self._task(self.client.request('/api/tasks/' + self.record.task_id, deadline=deadline))
        if self.record.session_id is None:
            raise AccountCliError('chat_turn_unconfirmed')
        session = self._session(deadline=deadline)
        if self.record.pending is None and (self.record.phase != 'idle' or
                session.get('message_delivery', {}).get('available') is not True):
            raise AccountCliError('chat_turn_unconfirmed')
        if self.binding is None:
            raise AccountCliError('chat_worktree_unverified')
        pending = self._pending('message', text)
        response = self.client.request('/api/sessions/' + self.record.session_id + '/messages',
                                       {'text': text, 'client_token': pending['token']}, deadline=deadline)
        self._save(pending=None, turn_command=self._command(response), phase='active')

    def answer(self, question: dict, selected: str) -> None:
        if (question.get('delivery') != 'native_permission' or selected not in
                {option['id'] for option in question['options']}):
            raise AccountCliError('chat_invalid_answer')
        deadline = time.monotonic() + 15
        self._task(self.client.request('/api/tasks/' + self.record.task_id, deadline=deadline))
        self._account(deadline=deadline)
        self._session(deadline=deadline)
        request_id = question['request_id']
        pending = self._pending('answer', request_id + ':' + selected, request_id=request_id, selected=selected)
        response = self.client.request('/api/sessions/' + self.record.session_id + '/messages',
            {'request_id': request_id, 'selected': selected, 'client_token': pending['token']}, deadline=deadline)
        self._save(pending={**pending, 'command_id': self._command(response)}, phase='active')

    def cancel(self) -> None:
        if self.record.phase in {'new', 'idle', 'closed'}:
            return
        if not self.record.session_id or (self.record.pending is not None and self.record.pending['kind'] != 'cancel'):
            raise AccountCliError('chat_cancel_unconfirmed')
        deadline = time.monotonic() + 15
        self._task(self.client.request('/api/tasks/' + self.record.task_id, deadline=deadline))
        self._session(deadline=deadline)
        pending = self._pending('cancel', self.record.session_id)
        response = self.client.request('/api/sessions/' + self.record.session_id + '/control',
            {'action': 'cancel_attempt', 'reason_code': 'operator_requested', 'client_token': pending['token']}, deadline=deadline)
        self._save(pending={**pending, 'command_id': self._command(response)}, phase='active')

    def _receipt(self, cid: str, *, deadline: float) -> dict:
        value = self.client.request('/api/supervisor/receipts/' + cid, deadline=deadline).get('receipt')
        if (not isinstance(value, dict) or value.get('command_id') != cid
                or value.get('session_id') != self.record.session_id or value.get('machine_id') != self.record.machine):
            raise AccountCliError('chat_binding_changed')
        return value

    def _settle(self, task: dict, session: dict, *, deadline: float) -> str:
        pending = self.record.pending
        if pending is not None:
            if not pending.get('command_id'):
                return '提交结果未知；恢复原操作后再继续'
            receipt = self._receipt(pending['command_id'], deadline=deadline)
            if receipt['status'] in _REJECTED:
                self._save(phase='unknown')
                return '控制请求未完成：' + ui.state(receipt['status'])
            if receipt['status'] not in {'succeeded', 'already_finished'}:
                return '取消确认中' if pending['kind'] == 'cancel' else '审批答复确认中'
            if pending['kind'] == 'cancel':
                self._save(pending=None, phase='closed')
                return '取消已确认；请使用同账号新建会话'
            self._save(pending=None)
        if self.record.phase == 'closed':
            return '会话已结束'
        if self.record.turn_command:
            cid = self.record.turn_command
            receipt = self._receipt(cid, deadline=deadline)
            # A command can expire after dispatch while its result upload is
            # still in flight. Always consult the original turn's result.
            try:
                response = self.client.request('/api/sessions/' + self.record.session_id + '/results/' + cid + '?metadata=1',
                                               deadline=deadline)
            except AccountCliError as exc:
                if exc.status == 404:
                    if receipt['status'] in _REJECTED:
                        self._save(phase='unknown')
                        return ('等待已过期，执行结果需核验' if receipt['status'] == 'expired'
                                else '本轮投递未完成：' + ui.state(receipt['status']))
                    return '执行中，等待本轮结果'
                raise
            result = response.get('result')
            if (response.get('session_id') != self.record.session_id or not isinstance(result, dict)
                    or result.get('command_id') != cid or result.get('session_id') != self.record.session_id
                    or result.get('task_id') != self.record.task_id):
                raise AccountCliError('chat_binding_changed')
            outcome = result.get('execution_state')
            if outcome == 'unknown':
                self._save(phase='unknown')
                return '本轮结果未知；不会自动重发'
            if outcome not in {'succeeded', 'failed', 'cancelled'}:
                raise AccountCliError('invalid_response')
        else:
            outcome = task.get('state')
            if task.get('gate', {}).get('state') == 'pending':
                return '任务需人工放行，请在 Fleet 网页处理'
            if outcome not in _TERMINAL:
                self._save(phase='active')
                return ui.state(outcome) + '（同一账号或容量忙时等待）'
        if outcome == 'succeeded' and session.get('status') not in {'closed', 'failed'}:
            self._save(phase='active')
            return '本轮执行已结束，等待会话收尾'
        ready = outcome == 'succeeded' and session.get('message_delivery', {}).get('available') is True
        self._save(phase='idle' if ready else 'closed')
        return '本轮结束，可继续输入' if ready else '本轮结束；当前原生会话不可续聊'

    def refresh(self) -> ChatUpdate:
        if not self.record.task_id:
            return ChatUpdate(cursor=self.record.cursor,
                status='请输入原始任务恢复提交' if self.record.pending else '就绪；首次输入后创建独立 worktree')
        deadline = time.monotonic() + 15
        task = self._task(self.client.request('/api/tasks/' + self.record.task_id, deadline=deadline))
        if not self.record.session_id:
            if task.get('state') in _TERMINAL:
                self._save(phase='closed')
            return ChatUpdate(cursor=self.record.cursor, status=ui.state(task.get('state')))
        session = self._session(deadline=deadline)
        status = self._settle(task, session, deadline=deadline)
        page = self.client.request('/api/sessions/' + self.record.session_id +
            '/events?include_source=0&limit=4&after_cursor=' + self.record.cursor,
            deadline=deadline, projection=True)
        events, cursor = page.get('events'), int(self.record.cursor)
        if not isinstance(events, list) or len(events) > 4:
            raise AccountCliError('invalid_response')
        for event in events:
            current = event.get('cursor') if isinstance(event, dict) else None
            if (not isinstance(current, str) or len(current) > 19 or not current.isascii()
                    or not current.isdecimal() or str(int(current)) != current
                    or not cursor < int(current) <= 2**63 - 1 or event.get('session_id') != self.record.session_id):
                raise AccountCliError('invalid_response')
            cursor = int(current)
        if page.get('next_cursor') != str(cursor) or type(page.get('has_more')) is not bool:
            raise AccountCliError('invalid_response')
        if len(json.dumps(events, ensure_ascii=False).encode()) > 1024 * 1024:
            raise AccountCliError('response_too_large')
        question = None
        if self.record.phase == 'active' and self.record.pending is None:
            result = self.client.request('/api/sessions/' + self.record.session_id + '/interactions', deadline=deadline)
            rows = result.get('interactions')
            if result.get('session_id') != self.record.session_id or not isinstance(rows, list) or len(rows) > 32:
                raise AccountCliError('invalid_response')
            from session_schema import _interaction_request_payload
            questions = [_interaction_request_payload(row) for row in rows]
            question = next((row for row in questions if row.get('delivery') == 'native_permission'), None)
        return ChatUpdate(tuple(events), str(cursor), page['has_more'], question, status,
                          self.binding.cwd if self.binding else None, self.record.session_id)

    def ack_events(self, update: ChatUpdate) -> None:
        if int(update.cursor) < int(self.record.cursor):
            raise AccountCliError('invalid_response')
        self._save(cursor=update.cursor)

    def recover_answer(self) -> None:
        pending = self.record.pending
        if pending is not None and pending.get('command_id'):
            return  # Refresh the original receipt; never issue another action.
        if pending is not None and pending['kind'] == 'cancel':
            self.cancel()
            return
        if pending is None or pending['kind'] != 'answer' or pending.get('command_id'):
            raise AccountCliError('chat_original_text_required')
        self.answer({'request_id': pending['request_id'], 'delivery': 'native_permission',
                     'options': [{'id': pending['selected']}]}, pending['selected'])


def _show_update(update: ChatUpdate, previous: ChatUpdate | None) -> None:
    if update.session_id and (previous is None or update.session_id != previous.session_id):
        print('会话：' + ui.text(update.session_id), flush=True)
    if update.cwd and (previous is None or update.cwd != previous.cwd):
        print('工作目录（独立 worktree）：' + ui.text(update.cwd, limit=4096), flush=True)
    for event in update.events:
        ui.event(event, stream=sys.stdout)
    if previous is None or update.status != previous.status:
        print('状态：' + ui.text(update.status), flush=True)
    if update.question and (previous is None or update.question != previous.question):
        print('批准操作：' + ui.text(update.question['prompt'], limit=16000, multiline=True), flush=True)
        for index, option in enumerate(update.question['options'], 1):
            print(f'  [{index}] ' + ui.text(option['label']), flush=True)
        print('选择 > ', end='', flush=True)
    elif previous is None or update.status != previous.status:
        print('你 > ', end='', flush=True)


def _loop(controller: ChatController, terminal: ChatTerminal) -> int:
    previous = None
    next_poll, failures = 0.0, 0
    future, operation = None, 'read'
    cancelling = False
    recovering = False
    queued_text = None
    queued_question = None
    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='agf-chat-io')
    try:
        while True:
            try:
                if future is not None and future.done():
                    try:
                        update = future.result()
                    except AccountCliError as exc:
                        transient = str(exc) == 'transport_unknown' or exc.status in {404, 502, 503, 504}
                        if operation != 'read' or not transient or failures >= 4:
                            raise
                        failures += 1
                        ui.error(str(exc))
                        next_poll = time.monotonic() + 2 ** (failures - 1)
                    else:
                        failures = 0
                        if update is not None:
                            _show_update(update, previous)
                            controller.ack_events(update)
                            previous = update
                        next_poll = time.monotonic() + (0 if update is None or update.more else
                            .5 if controller.record.phase == 'active' else 5)
                    finally:
                        future = None
                if cancelling and future is None:
                    cancelling = False
                    operation, future = 'write', executor.submit(controller.cancel)
                if recovering and future is None:
                    recovering = False
                    operation, future = 'write', executor.submit(controller.recover_answer)
                if queued_text is not None and future is None:
                    current_question = previous.question['request_id'] if previous and previous.question else None
                    if queued_question != current_question:
                        print('当前审批已变化，本条尚未提交，请查看新状态后输入。', flush=True)
                    elif previous and previous.question:
                        options = previous.question['options']
                        if (queued_text.isascii() and queued_text.isdecimal()
                                and 1 <= int(queued_text) <= len(options)):
                            operation, future = 'write', executor.submit(controller.answer,
                                previous.question, options[int(queued_text) - 1]['id'])
                        else:
                            print('请输入审批列表中的编号。', flush=True)
                    else:
                        operation, future = 'write', executor.submit(controller.send_text, queued_text)
                    queued_text = None
                if future is None and time.monotonic() >= next_poll:
                    operation, future = 'read', executor.submit(controller.refresh)
                value = terminal.poll(.1)
                if value is None or not value.strip():
                    continue
                if value == '/exit':
                    return 0
                if value == '/help':
                    print('/status 查看状态；/exit 或 Ctrl-D 退出观察；Ctrl-C 取消当前轮次。\n'
                          '审批时输入选项编号；/recover 恢复未确认审批或取消；每条输入最多 2000 字。', flush=True)
                    continue
                if value == '/status':
                    print('状态：' + (previous.status if previous else '连接中'), flush=True)
                    continue
                if value == '/recover':
                    if queued_text is None and (future is None or operation == 'read'):
                        recovering = True
                    else:
                        print('已有输入正在处理，恢复操作尚未提交。', flush=True)
                    continue
                if value.startswith('/'):
                    print('未知操作；输入 /help 查看用法。', flush=True)
                    continue
                if future is not None:
                    if queued_text is None and operation == 'read':
                        queued_text = value
                        queued_question = previous.question['request_id'] if previous and previous.question else None
                        print('正在同步会话，已暂存本条输入。', flush=True)
                    else:
                        print('已有输入正在处理，本条尚未提交。', flush=True)
                    continue
                if previous and previous.question:
                    options = previous.question['options']
                    if not value.isascii() or not value.isdecimal() or not 1 <= int(value) <= len(options):
                        print('请输入审批列表中的编号。', flush=True)
                        continue
                    operation, future = 'write', executor.submit(controller.answer,
                        previous.question, options[int(value) - 1]['id'])
                else:
                    operation, future = 'write', executor.submit(controller.send_text, value)
            except KeyboardInterrupt:
                terminal.reset_input()
                if controller.record.phase in {'new', 'idle', 'closed'}:
                    return 130
                print('\n取消确认中；等待当前同步结束后提交本会话取消。', flush=True)
                queued_text = None
                recovering = False
                cancelling = True
            except EOFError:
                return 0
            except AccountCliError as exc:
                if str(exc) not in _CORRECTABLE and not (operation == 'write' and str(exc) == 'transport_unknown'):
                    raise
                ui.error(str(exc))
                next_poll = 0
    finally:
        # Only one request chain can be active; its total HTTP deadline is 15s.
        # Keep its result/reference durable before allowing the process to exit.
        executor.shutdown(wait=True, cancel_futures=True)
        if controller.record.phase == 'new':
            controller._save(phase='closed')


def run_chat(client: ProviderAccountClient, ns, machine: str, project: str | None, operator: str) -> int:
    from tools.agf_agy import _select, _ready
    cache = ChatStore(client.origin, operator)
    if ns.action == 'resume':
        records = [row for row in cache.list() if row.machine == machine and (not project or row.project == project)]
        if ns.session_id:
            selected = next((row for row in records if row.record_id == ns.session_id), None)
            if selected is None:
                raise AccountCliError('chat_record_missing')
        else:
            if not records:
                raise AccountCliError('chat_record_missing')
            index = ui.choose([row.project + ' · ' + (row.account_id or '本机原生默认') +
                ' · ' + ui.state(row.phase) + ' · ' + row.record_id[-8:] for row in records], title='恢复 AGY 对话')
            selected = records[index]
    else:
        account = _select(client, ns, machine, operator)
        if account is not None and not _ready(account):
            print('请先重登：agf agy login --account ' + account['account_id'], file=sys.stderr)
            raise AccountCliError('provider_account_not_ready')
        label = ui.google_account_label(account) if account is not None else '本机原生默认账号 · Google 身份未确认'
        print('AGY · ' + label + ' · ' + ui.text(machine))
        selected = cache.save(ChatRecord('chat_' + secrets.token_hex(16), machine, project,
            account['account_id'] if account is not None else None), expected_revision=None)
    controller = ChatController(client, cache, selected,
        cwd_resolver=lambda record, session: local_cwd(ns.config, client.origin, record, session))
    recovery = ['agf', 'agy', 'resume', '--session-id', selected.record_id]
    if ns.config:
        recovery.extend(['--config', str(ns.config)])
    recovery.extend(['--hub', client.origin, '--machine', machine, '--operator', operator])
    print('项目：' + ui.text(selected.project) + '；首次任务将在独立 worktree 执行。')
    print('恢复命令：' + shlex.join(recovery), flush=True)
    print('输入 /help 查看操作。', flush=True)
    try:
        with ChatTerminal() as terminal:
            return _loop(controller, terminal)
    finally:
        if controller.record.phase in {'active', 'unknown'}:
            print('\n已退出观察，后台可能仍在执行；状态尚待确认。', file=sys.stderr)
        print('恢复命令：' + shlex.join(recovery), file=sys.stderr, flush=True)
