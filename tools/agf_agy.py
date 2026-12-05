"""Human-facing AGY commands over the existing operator HTTP API.

Names select the same node-private accounts as the website. An explicit native
default choice omits the profile binding. This module never launches AGY, reads
native credentials, or maintains a parallel profile store.
"""
from __future__ import annotations

import hashlib
import json
import re
import secrets
import shlex
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

from fleet_core.provider_accounts import account_id, client_token
from tools import agf_ui as ui
from tools import provider_accounts_cli as accounts

_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z')
_COMMAND = re.compile(r'cmd_[a-f0-9]{32}\Z')
_TASK = re.compile(r't-[a-f0-9]{12,32}\Z')
_ACCOUNT_FIELDS = ('account_id', 'machine', 'name', 'state', 'enabled', 'login_command_id', 'error', 'google_identity', 'execution_state')
_TERMINAL = {'succeeded', 'failed', 'cancelled', 'expired'}


class _SelectionCancelled(Exception):
    pass


def _input(prompt):
    if not sys.stdin.isatty():
        raise accounts.AccountCliError('interactive_input_required')
    print(prompt, file=sys.stderr, end='', flush=True)
    return input()


def _emit(value, *, as_json=True):
    if as_json:
        print(json.dumps(value, ensure_ascii=False), flush=True)
    elif 'account' in value:
        row = value['account']
        _print_accounts([row], row.get('machine', ''), stream=sys.stdout)
        if not value.get('ok'):
            ui.error(value.get('error', 'provider_account_not_ready'))
    else:
        ui.display(value, stream=sys.stdout if value.get('ok') else sys.stderr)


def _public(row):
    return {key: row[key] for key in _ACCOUNT_FIELDS if key in row}


def _label(value):
    # Account labels are untrusted terminal text, including bidi/ANSI controls.
    return ui.text(value, limit=160)


def _account_state(row):
    return ui.agy_account_state(row)


def _print_accounts(rows, machine, *, stream, native=None):
    print(f'AGY 账号（{_label(machine)}）', file=stream)
    if native and native.get('discovered') is True:
        print('  [0] 本机原生默认账号 · ' + ui.google_identity_label(native.get('google_identity'))
              + ' · 登录态未核验', file=stream)
    print('  Fleet 独立账号：', file=stream)
    if not rows:
        print('  尚未添加独立账号。请运行 agf agy login --profile second 登录。', file=stream)
    for index, row in enumerate(rows, 1):
        usage = {'busy': ' · 占用中，新任务等待', 'idle': ' · 空闲'}.get(row.get('execution_state'), '')
        print(f'  [{index}] {ui.google_account_label(row)}  ·  {_account_state(row)}{usage}', file=stream)
    if any(_cancellable(row) for row in rows):
        print('  取消等待中的登录：agf agy cancel-login（按编号选择）', file=stream)


def _identities(client, ns, machine, operator, rows):
    from tools.agf_agy_identity import enrich
    return enrich(rows, config_path=ns.config, origin=client.origin, machine=machine, owner_id=operator)


def _ready(row):
    return row.get('state') == 'ready' and row.get('enabled') is True


def _local_target(config_path, origin, machine):
    """Whether local discovery belongs in the target's numbered menu."""
    if not isinstance(machine, str) or not _ID.fullmatch(machine):
        return False
    import yaml

    from tools.agf import DEFAULT_CONFIG_PATH
    from tools.agf_agy_identity import _read
    try:
        raw, _ = _read((config_path or DEFAULT_CONFIG_PATH).expanduser(), 65536)
        cfg = yaml.safe_load(raw.decode('utf-8'))
        if (not isinstance(cfg, dict) or cfg.get('machine') != machine
                or accounts.ProviderAccountClient(cfg.get('hub')).origin != origin):
            return False
    except (OSError, ValueError, TypeError, RecursionError, yaml.YAMLError, accounts.AccountCliError):
        return False
    return True


def _native_default(ns, origin, machine):
    """Discovery is local evidence, never a remote identity or login check."""
    if not _local_target(ns.config, origin, machine):
        return None
    from tools.agf_inventory import _native_agy
    return _native_agy()


def _pick_account(rows, machine, native=None):
    has_native = bool(native and native.get('discovered') is True)
    _print_accounts(rows, machine, stream=sys.stderr, native=native)
    if not rows and not has_native:
        raise accounts.AccountCliError('profile_not_found_run_login')
    if not has_native and not any(_ready(row) for row in rows):
        print('没有可用账号，请先登录：agf agy login --profile <账号名称>', file=sys.stderr)
        raise accounts.AccountCliError('provider_account_not_ready')
    while True:
        try:
            numbers = ('0' if not rows else f'0-{len(rows)}') if has_native else f'1-{len(rows)}'
            choice = _input(f'请选择账号编号（{numbers}，q 或回车取消）: ').strip()
        except (KeyboardInterrupt, EOFError):
            raise _SelectionCancelled() from None
        if choice.lower() == 'q' or not choice:
            raise _SelectionCancelled()
        if (len(choice) > 3 or not choice.isascii() or not choice.isdecimal()
                or not (0 if has_native else 1) <= int(choice) <= len(rows)):
            print('请输入列表中的编号，或输入 q 取消。', file=sys.stderr)
            continue
        if int(choice) == 0:
            print('已选择：本机原生默认账号（由节点使用默认登录，未核验登录态）。', file=sys.stderr)
            return None
        row = rows[int(choice) - 1]
        if not _ready(row):
            print('该账号不可用，请先登录；也可选择其他可用账号。', file=sys.stderr)
            continue
        print(f'已选择：{ui.google_account_label(row)}', file=sys.stderr)
        return row


def _configuration(ns):
    """Read only bounded routing metadata; never load any credential/env file."""
    data = {}
    need_file = ns.hub is None or ns.machine is None or (ns.action in (None, 'use', 'chat') and ns.project is None)
    if need_file:
        import yaml

        from tools.runner_config import DEFAULT_CONFIG_PATH
        path = (ns.config or DEFAULT_CONFIG_PATH).expanduser()
        try:
            with path.open('rb') as stream:
                raw = stream.read(65537)
            if len(raw) > 65536:
                raise ValueError()
            data = yaml.safe_load(raw.decode('utf-8')) or {}
            if not isinstance(data, dict):
                raise ValueError()
        except (OSError, ValueError, yaml.YAMLError):
            raise accounts.AccountCliError('fleet_connection_required') from None
    hub = ns.hub if ns.hub is not None else data.get('hub')
    machine = ns.machine if ns.machine is not None else data.get('machine')
    if not isinstance(hub, str) or not isinstance(machine, str) or not _ID.fullmatch(machine):
        raise accounts.AccountCliError('fleet_connection_required')
    project = ns.project
    if ns.action in (None, 'use', 'chat') and project is None:
        cwd = Path.cwd().resolve()
        projects = data.get('projects', {})
        if not isinstance(projects, dict):
            raise accounts.AccountCliError('project_unregistered')
        candidates = []
        for key, entry in projects.items():
            if isinstance(entry, dict) and isinstance(entry.get('path'), str):
                root = Path(entry['path']).expanduser().resolve()
                if root == cwd or root in cwd.parents:
                    candidates.append(key)
        if len(candidates) != 1:
            raise accounts.AccountCliError('project_unregistered_or_ambiguous')
        project = candidates[0]
    if project is not None and (not isinstance(project, str) or not _ID.fullmatch(project)):
        raise accounts.AccountCliError('invalid_project')
    return hub, machine, project


def chat_action(ns):
    if (ns.action is None and (getattr(ns, 'account_number', None) is not None or
            not (ns.json or ns.detach or ns.provider_args) and sys.stdin.isatty() and sys.stdout.isatty())):
        return 'chat'
    return ns.action


def _validate(ns):
    number = getattr(ns, 'account_number', None)
    if number is not None and (type(number) is not int or not -200 <= number <= -1
                              or ns.action not in (None, 'chat', 'login') or ns.profile is not None or ns.account is not None
                              or ns.client_token is not None or getattr(ns, 'native_default', False)):
        raise ValueError()
    if getattr(ns, 'native_default', False) and (ns.action not in (None, 'use', 'chat')
                                               or ns.profile is not None or ns.account is not None):
        raise ValueError()
    if any(getattr(ns, key) == '' for key in ('hub', 'machine', 'operator', 'project')):
        raise ValueError()
    if (ns.device_auth or ns.session_id and ns.action != 'resume' or ns.account and ns.profile
            or ns.action not in (None, 'use', 'chat', 'resume', 'login', 'status', 'accounts', 'cancel-login')
            or ns.detach and ns.action not in (None, 'use')
            or ns.project and ns.action not in (None, 'use', 'chat', 'resume')
            or ns.login_command_id and ns.action != 'cancel-login'):
        raise ValueError()
    if chat_action(ns) in {'chat', 'resume'}:
        if ns.json or ns.detach or ns.provider_args or ns.client_token:
            raise ValueError()
        if ns.action == 'resume' and (ns.account or ns.profile or number is not None):
            raise ValueError()
        if ns.session_id and not re.fullmatch(r'chat_[a-f0-9]{32}', ns.session_id):
            raise ValueError()
    if ns.profile is not None and (not 1 <= len(ns.profile) <= 80 or ns.profile != ns.profile.strip()
            or any(ord(c) < 32 or ord(c) == 127 for c in ns.profile)):
        raise ValueError()
    if ns.account is not None:
        account_id(ns.account)
    if ns.login_command_id is not None and not _COMMAND.fullmatch(ns.login_command_id):
        raise ValueError()
    if ns.action == 'cancel-login' and ns.client_token and not ns.login_command_id:
        raise accounts.AccountCliError('login_command_id_required')
    if ns.client_token is not None:
        client_token(ns.client_token)
    if ns.action not in (None, 'use') and ns.provider_args or len(ns.provider_args) > 1:
        raise ValueError()
    if ns.provider_args:
        text = ns.provider_args[0]
        if not 1 <= len(text) <= 2000 or '\x00' in text:
            raise ValueError()
    if ns.action in {'accounts', 'status'} and ns.client_token:
        raise ValueError()
    if ns.action == 'accounts' and (ns.profile or ns.account):
        raise ValueError()


def _list(client, machine):
    value = client.request('/api/machines/' + quote(machine, safe='') + '/provider-accounts')
    rows = value.get('accounts')
    if not isinstance(rows, list) or len(rows) > 200:
        raise accounts.AccountCliError('invalid_response')
    for row in rows:
        if not isinstance(row, dict) or row.get('machine') != machine:
            raise accounts.AccountCliError('invalid_response')
        account_id(row.get('account_id'))
    return rows


def _select(client, ns, machine, operator):
    account_number = getattr(ns, 'account_number', None)
    if account_number is not None:
        rows = _list(client, machine)
        index = -account_number - 1
        if not 0 <= index < len(rows):
            raise accounts.AccountCliError('account_number_not_found')
        row = _identities(client, ns, machine, operator, [rows[index]])[0]
        print(f'已选择 [{index + 1}]：{ui.google_account_label(row)}', file=sys.stderr)
        return row
    if getattr(ns, 'native_default', False):
        return None
    if ns.account:
        row = client.request('/api/provider-accounts/' + ns.account).get('account')
        if not isinstance(row, dict) or row.get('account_id') != ns.account or row.get('machine') != machine:
            raise accounts.AccountCliError('account_machine_mismatch')
        return _identities(client, ns, machine, operator, [row])[0]
    rows = _identities(client, ns, machine, operator, _list(client, machine))
    name = ns.profile
    if name is None:
        if ns.action in (None, 'use', 'chat'):
            native = _native_default(ns, client.origin, machine)
            if len(rows) == 1 and not (native and native.get('discovered') is True):
                return rows[0]
            return _pick_account(rows, machine, native)
        if rows:
            labels = [ui.google_account_label(row) + ' · ' + _account_state(row) for row in rows]
            if ns.action == 'login':
                labels.append('添加新的独立账号')
            try:
                index = ui.choose(labels, title=f'AGY 账号（{_label(machine)}）', prompt='请选择账号编号')
            except ui.SelectionCancelled:
                raise _SelectionCancelled() from None
            if index < len(rows):
                return rows[index]
        try:
            name = _input('独立账号名称（新账号请用新名称，如 second）: ')
        except (KeyboardInterrupt, EOFError):
            raise _SelectionCancelled() from None
        if not 1 <= len(name) <= 80 or name != name.strip() or any(ord(c) < 32 or ord(c) == 127 for c in name):
            raise ValueError()
    matches = [row for row in rows if row.get('name') == name]
    if len(matches) > 1:
        raise accounts.AccountCliError('profile_ambiguous_use_account_id')
    if matches:
        return matches[0]
    if ns.action != 'login':
        raise accounts.AccountCliError('profile_not_found_run_login')
    # Concurrent equal creations and response loss recover one Hub account.
    # This is a non-secret request identity, not a native credential directory.
    identity = json.dumps([client.origin, operator.lower(), machine, name], ensure_ascii=False).encode()
    token = 'agf-profile-' + hashlib.sha256(identity).hexdigest()
    print('create_client_token=' + token, file=sys.stderr, flush=True)
    value = client.request('/api/machines/' + machine + '/provider-accounts',
                           {'name': name, 'client_token': token})
    row = value.get('account')
    if not isinstance(row, dict) or row.get('machine') != machine or row.get('name') != name:
        raise accounts.AccountCliError('invalid_response')
    account_id(row.get('account_id'))
    return row


def _wait_created(client, row):
    # A login already in flight must be replayed by its original token, not
    # treated as an unfinished create. Starting without a flow is creation.
    deadline = time.monotonic() + 30
    while row.get('state') == 'starting' and not row.get('login_command_id'):
        if time.monotonic() >= deadline:
            raise accounts.AccountCliError('profile_creation_pending')
        time.sleep(.5)
        row = accounts.get_account(client, row['account_id'], deadline=deadline)
    return row


def _cancellable(row):
    flow = row.get('login_command_id')
    return (row.get('state') in ui.AGY_LOGIN_STATES and isinstance(flow, str)
            and bool(_COMMAND.fullmatch(flow)))


def _cancel_login(client, ns, machine, operator, token):
    if ns.login_command_id:
        # Explicit original parameters also recover a settled/lost receipt.
        if not (ns.profile or ns.account) and not sys.stdin.isatty():
            raise accounts.AccountCliError('login_command_id_required')
        row = _select(client, ns, machine, operator)
        flow = ns.login_command_id
    else:
        if ns.profile is not None or ns.account is not None:
            rows = [_select(client, ns, machine, operator)]
        else:
            rows = _identities(client, ns, machine, operator, _list(client, machine))
        rows = [row for row in rows if _cancellable(row)]
        if not rows:
            if ns.json:
                _emit({'ok': True, 'cancelled': False, 'reason': 'no_active_login'})
            else:
                print('AGY：没有正在进行的 Fleet 独立账号登录，无需取消。')
                print('  运行 agf agy login 选择账号并登录。')
            return 0
        if not sys.stdin.isatty():
            raise accounts.AccountCliError('login_command_id_required')
        try:
            index = ui.choose([ui.google_account_label(row) + ' · ' + _account_state(row) for row in rows],
                              title=f'取消 AGY 登录（{_label(machine)}，仅列出进行中的 Fleet 独立账号登录）',
                              prompt='请选择要取消登录的账号编号')
        except ui.SelectionCancelled:
            raise _SelectionCancelled() from None
        row = rows[index]
        flow = row['login_command_id']
        current = accounts.get_account(client, row['account_id'], deadline=time.monotonic() + 15)
        if current.get('machine') != machine:
            raise accounts.AccountCliError('account_machine_mismatch')
        if not _cancellable(current) or current.get('login_command_id') != flow:
            raise accounts.AccountCliError('provider_login_changed')
    print('client_token=' + token, file=sys.stderr, flush=True)
    recovery = ['agf', 'agy', 'cancel-login', '--hub', client.origin, '--machine', machine,
                '--operator', operator, '--account', row['account_id'], '--login-command-id', flow,
                '--client-token', token]
    print('恢复取消请求：' + shlex.join(recovery), file=sys.stderr, flush=True)
    value = client.request('/api/provider-accounts/' + row['account_id'] + '/operations',
        {'operation': 'cancel_login', 'client_token': token, 'login_command_id': flow})
    operation = value.get('operation', {})
    if (not isinstance(operation, dict) or operation.get('account_id') != row['account_id']
            or operation.get('operation') != 'cancel_login'
            or not isinstance(operation.get('command_id'), str) or not _COMMAND.fullmatch(operation['command_id'])):
        raise accounts.AccountCliError('invalid_response')
    if ns.json:
        accounts.emit_accounts(value)
    else:
        print('AGY：已提交取消登录请求。')
        print('  运行 agf agy status 查看账号状态。')
    return 0


def _task_view(task):
    return {key: task[key] for key in ('task_id', 'machine', 'project', 'agent_type',
            'provider_account_id', 'state', 'session_id') if key in task}


def _check_task(value, machine, identifier):
    task = value.get('task')
    if (not isinstance(task, dict) or not _TASK.fullmatch(str(task.get('task_id', '')))
            or task.get('machine') != machine or task.get('agent_type') != 'agy'
            or task.get('provider_account_id') != identifier):
        raise accounts.AccountCliError('invalid_response')
    return task


def _events(client, session_id, cursor, deadline, *, as_json=True):
    from session_schema import is_valid_session_id
    if not is_valid_session_id(session_id):
        raise accounts.AccountCliError('invalid_response')
    page = client.request('/api/sessions/' + quote(session_id, safe='') +
        '/events?include_source=0&limit=4&after_cursor=' + str(cursor), deadline=deadline, projection=True)
    rows = page.get('events')
    if not isinstance(rows, list) or len(rows) > 4:
        raise accounts.AccountCliError('invalid_response')
    for row in rows:
        if not isinstance(row, dict) or row.get('session_id') != session_id:
            raise accounts.AccountCliError('invalid_response')
        current = row.get('cursor')
        if (not isinstance(current, str) or not current.isascii() or not current.isdecimal()
                or len(current) > 19 or str(int(current)) != current or not cursor < int(current) <= 2**63-1):
            raise accounts.AccountCliError('invalid_response')
        # JSON quoting protects terminals against control sequences. Hub
        # ingestion cursor is the only event identity, including equal text.
        if as_json:
            print(json.dumps(row, ensure_ascii=False), file=sys.stderr, flush=True)
        else:
            ui.event(row)
        cursor = int(current)
    if page.get('next_cursor') != str(cursor):
        raise accounts.AccountCliError('invalid_response')
    return cursor, page.get('has_more') is True


def _use(client, ns, machine, project, row, token):
    as_json = getattr(ns, 'json', True)
    try:
        instruction = ns.provider_args[0] if ns.provider_args else _input('Agy 任务（最多 2000 字）: ')
    except (KeyboardInterrupt, EOFError):
        print('agf: 已取消任务输入，未提交任务。', file=sys.stderr)
        if as_json:
            _emit({'ok': False, 'error': 'task_input_cancelled'})
        return 130
    if not 1 <= len(instruction) <= 2000 or '\x00' in instruction:
        raise ValueError()
    identifier = row['account_id'] if row is not None else None
    body = {'machine': machine, 'agent_type': 'agy', 'project': project,
            'instruction': instruction, 'client_token': token}
    if identifier is not None:
        body['provider_account_id'] = identifier
    task = _check_task(client.request('/api/tasks', body), machine, identifier)
    print('task_id=' + task['task_id'], file=sys.stderr, flush=True)
    print('任务与审批可在 Fleet 网页查看；Ctrl-C 仅停止本地等待。', file=sys.stderr)
    if ns.detach:
        _emit({'ok': True, 'accepted': True, 'task': _task_view(task)}, as_json=as_json)
        return 0
    cursor, session = 0, None
    deadline = time.monotonic() + 1800
    while time.monotonic() < deadline:
        current = task.get('session_id')
        if current:
            if session is not None and current != session:
                raise accounts.AccountCliError('task_session_changed')
            session = current
            cursor, more = _events(client, session, cursor, deadline, as_json=as_json)
            if more:
                continue
        if task.get('state') in _TERMINAL or task.get('gate', {}).get('state') == 'pending':
            ok = task['state'] == 'succeeded'
            _emit({'ok': ok, 'task': _task_view(task), 'next_cursor': str(cursor),
                   'capture': 'retained_events_at_read_time',
                   **({'error': 'task_confirmation_required'} if task.get('gate', {}).get('state') == 'pending' else {})},
                  as_json=as_json)
            return 0 if ok else 1
        time.sleep(.5)
        task = _check_task(client.request('/api/tasks/' + task['task_id'], deadline=deadline),
                           machine, identifier)
    raise accounts.AccountCliError('task_wait_timeout')


def run(ns):
    client = None
    try:
        _validate(ns)
        ns.action = chat_action(ns)
        if ns.action in {'chat', 'resume'} and not (sys.stdin.isatty() and sys.stdout.isatty()):
            raise accounts.AccountCliError('interactive_input_required')
        hub, machine, project = _configuration(ns)
        from tools.agf_auth import authenticated_client
        client, user = authenticated_client(hub, expected_operator=ns.operator)
        if user['role'] != 'admin':
            raise accounts.AccountCliError('administrator_required')
        operator = user['id']
        if ns.action in {'chat', 'resume'}:
            if not _local_target(ns.config, client.origin, machine):
                raise accounts.AccountCliError('chat_local_machine_required')
            from tools.agf_agy_chat import run_chat
            return run_chat(client, ns, machine, project, operator)
        if ns.action == 'accounts' or ns.action == 'status' and not (ns.profile or ns.account):
            rows = _identities(client, ns, machine, operator, _list(client, machine))
            native = _native_default(ns, client.origin, machine)
            if ns.json:
                _emit({'ok': True, 'accounts': [_public(row) for row in rows],
                       **({'native_default': native} if native is not None else {})})
            else:
                _print_accounts(rows, machine, stream=sys.stdout, native=native)
                print('\n运行 agf agy 选择账号并持续对话；agf agy -1 / -2 直接选账号；加 --json 可输出 JSON。')
                print('账号选择绑定本次 Fleet ACP 会话；直接运行 agy 仍使用原生默认登录。')
            return 0
        token = ns.client_token or 'agf-' + secrets.token_hex(16)
        if ns.action == 'login':
            print('client_token=' + token, file=sys.stderr, flush=True)
            if not ns.json:
                print('此命令管理 Fleet 独立账号；原生默认账号请在原生 agy 中登录。', file=sys.stderr)
        if ns.action == 'cancel-login':
            return _cancel_login(client, ns, machine, operator, token)
        row = _select(client, ns, machine, operator)
        if ns.action == 'status':
            if ns.json:
                _emit({'ok': True, 'account': _public(row)})
            else:
                _print_accounts([row], machine, stream=sys.stdout)
                print('  账号 ID：' + row['account_id'])
            return 0
        if ns.action == 'login':
            row = _wait_created(client, row)
            if getattr(ns, 'account_number', None) is not None:
                recovery = ['agf', 'agy', 'login', '--hub', client.origin, '--machine', machine,
                            '--operator', operator, '--account', row['account_id'], '--client-token', token]
                print('恢复登录请求：' + shlex.join(recovery), file=sys.stderr, flush=True)
            if row.get('state') != 'ready' or ns.client_token or getattr(ns, 'account_number', None) is not None:
                row = accounts.login_account(client, SimpleNamespace(account=row['account_id']), token,
                                      emit=False, interactive_stream=sys.stderr)
            ready = row.get('state') == 'ready' and row.get('enabled') is True
            row = _identities(client, ns, machine, operator, [row])[0]
            _emit({'ok': ready, 'account': _public(row)}, as_json=ns.json)
            return 0 if ready else 1
        if row is not None and not _ready(row):
            print('该账号不可用，请先登录：agf agy login --account ' + row['account_id'], file=sys.stderr)
            raise accounts.AccountCliError('provider_account_not_ready')
        print('client_token=' + token, file=sys.stderr, flush=True)
        return _use(client, ns, machine, project, row, token)
    except _SelectionCancelled:
        message = ('已取消账号选择，未提交任务。' if ns.action in (None, 'use')
                   else '已取消账号选择，未发起新操作。')
        print('agf: ' + message, file=sys.stderr)
        if ns.json:
            _emit({'ok': False, 'error': 'account_selection_cancelled'})
        return 130
    except (KeyboardInterrupt, EOFError):
        print('agf: 本地等待已中断，远端操作不会自动取消；用原参数和 client_token 恢复。', file=sys.stderr)
        if ns.action == 'login':
            print('  也可运行 agf agy cancel-login 按编号取消等待中的登录。', file=sys.stderr)
        return 130
    except (accounts.AccountCliError, ValueError, OSError) as exc:
        code = str(exc) if isinstance(exc, accounts.AccountCliError) else 'invalid_arguments'
        _emit({'ok': False, 'error': code}, as_json=ns.json)
        if code == 'fleet_login_required':
            print('agf: 请先执行 agf login；账号密码登录可用 agf login --method password。', file=sys.stderr)
        elif code == 'interactive_input_required':
            print('agf: 请在终端选择账号，或使用 --profile <名称> / --account <ID> / --native-default 并在 -- 后传入任务。', file=sys.stderr)
        elif code == 'profile_not_found_run_login':
            print('agf: 请先执行 agf agy login --profile <账号名称>。', file=sys.stderr)
        elif code == 'provider_account_not_ready':
            print('agf: 账号未就绪，未提交任务。', file=sys.stderr)
        elif code in {'login_command_id_required', 'provider_login_changed'}:
            if ns.json:
                ui.error(code)
        else:
            print('agf: 用原参数和 client_token 恢复结果；不要因回执未知而重复发起。', file=sys.stderr)
        return 1
    finally:
        if client is not None:
            client.close()
