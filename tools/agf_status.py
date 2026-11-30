"""Read-only Fleet login and runtime evidence, composed from public HTTP DTOs."""
import json
import re
import sys
import time

from tools import agf_auth as auth
from tools.agf_auth_store import AuthStore, public_user
from tools.client_update import runtime
from tools.provider_accounts_cli import AccountCliError
from fleet_core.provider_accounts import ACCOUNT_STATES, account_id


def _json_file(path, limit=65536):
    with path.open('rb') as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError()
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError()
    return value


def _routing(ns):
    from tools.agf import DEFAULT_CONFIG_PATH
    import yaml
    data = {}
    if ns.config or ns.hub is None or ns.machine is None:
        try:
            with (ns.config or DEFAULT_CONFIG_PATH).expanduser().open('rb') as stream:
                raw = stream.read(65537)
            if len(raw) > 65536:
                raise ValueError()
            data = yaml.safe_load(raw.decode('utf-8')) or {}
            if not isinstance(data, dict):
                raise ValueError()
        except FileNotFoundError:
            if ns.config:
                raise AccountCliError('fleet_connection_required') from None
        except (OSError, ValueError, yaml.YAMLError):
            raise AccountCliError('fleet_connection_required') from None
    origin = ns.hub if ns.hub is not None else data.get('hub')
    machine = ns.machine if ns.machine is not None else data.get('machine')
    if machine is not None and (not isinstance(machine, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,63}', machine)):
        raise AccountCliError('invalid_arguments')
    return auth._client(origin).origin if origin is not None else None, machine


def _release(value):
    result = {}
    if isinstance(value.get('version'), str) and re.fullmatch(r'[A-Za-z0-9._-]{1,128}', value['version']):
        result['version'] = value['version']
    if type(value.get('sequence')) is int and 0 <= value['sequence'] <= 2**53:
        result['sequence'] = value['sequence']
    if type(value.get('managed')) is bool:
        result['managed'] = value['managed']
    return result


def _runtime():
    result = {}
    for role in runtime.ROLES:
        try:
            raw = _json_file(runtime.receipt_path(role), 4096)
            result[role] = {'state': 'recorded', **_release(raw)}
            started = raw.get('startedAt')
            if type(started) is int and 0 <= started <= 2**53:
                result[role]['started_at'] = started
        except FileNotFoundError:
            result[role] = {'state': 'missing'}
        except (OSError, ValueError, RecursionError):
            result[role] = {'state': 'unavailable'}
    return result


def _account(row, machine):
    if not isinstance(row, dict) or row.get('machine') != machine or row.get('provider') != 'agy':
        raise ValueError()
    account_id(row.get('account_id'))
    if (not isinstance(row.get('name'), str) or not 1 <= len(row['name']) <= 80
            or row.get('state') not in ACCOUNT_STATES or type(row.get('enabled')) is not bool):
        raise ValueError()
    return {key: row[key] for key in ('account_id', 'machine', 'name', 'provider', 'state', 'enabled')}


def collect(ns):
    origin, machine = _routing(ns)
    if ns.user is not None and (not 1 <= len(ns.user) <= 254 or any(ord(c) < 32 for c in ns.user)):
        raise AccountCliError('invalid_arguments')
    result = {'ok': True, 'command': 'status', 'hub': origin,
              'fleet': {'state': 'signed_out', 'users': []},
              'machine': {'name': machine, 'reachable': None, 'state': 'unknown'},
              'client': _release(runtime.client_info()), 'runtime': _runtime(),
              'provider_accounts': [], 'provider_accounts_state': 'unavailable'}
    if origin is None:
        result['fleet']['state'] = 'unconfigured'
        return result
    with AuthStore(origin).reading() as cache:
        record = cache.read()
    entries = list(record.get('accounts', []))
    active_token = record.get('token')
    if record['schema'] == 1 and active_token:
        entries = [{'token': active_token}]
    deadline = time.monotonic() + 15
    clients, users = {}, []
    current = None
    for entry in entries:
        token = entry['token']
        cached = entry.get('user')
        client = auth._client(origin, token)
        try:
            user = auth._user(client, deadline=deadline)
            if cached and user['id'] != cached['id']:
                raise AccountCliError('fleet_identity_mismatch')
            state = 'authenticated'
            clients[user['id']] = client
        except AccountCliError as exc:
            state = 'revoked' if str(exc) == 'fleet_login_required' else 'unavailable'
            user = public_user(cached) if cached else {}
        row = {**user, 'state': state, 'current': token == active_token}
        users.append(row)
        if token == active_token:
            result['fleet']['state'] = 'authenticated' if state == 'authenticated' else 'signed_out' if state == 'revoked' else state
            if user:
                result['fleet']['current_user'] = user
                current = user
    selected = current
    if ns.user:
        users = [row for row in users if ns.user.casefold() in
                 (row.get('id', '').casefold(), row.get('email', '').casefold())]
        if len(users) != 1:
            raise AccountCliError('fleet_account_not_saved')
        selected = users[0]
    result['fleet']['users'] = users
    selected_id = selected.get('id') if selected else None
    result['provider_accounts_user_id'] = selected_id
    client = clients.get(selected_id)
    if client and machine:
        # Directory availability does not establish node liveness.
        try:
            value = client.request('/api/machines/' + machine, deadline=deadline)
            snapshot = value.get('current')
            if isinstance(snapshot, dict) and value.get('machine') == machine:
                reachable = snapshot.get('reachable')
                if type(reachable) is bool:
                    result['machine'].update(reachable=reachable, state='reported')
        except AccountCliError:
            result['machine']['state'] = 'unavailable'
        try:
            value = client.request('/api/machines/' + machine + '/provider-accounts', deadline=deadline)
            rows = value.get('accounts')
            if not isinstance(rows, list) or len(rows) > 64:
                raise ValueError()
            result['provider_accounts'] = [_account(row, machine) for row in rows]
            result['provider_accounts_state'] = 'available'
        except (AccountCliError, ValueError, TypeError):
            result['provider_accounts_state'] = 'unavailable'
    return result


def _quoted(value):
    return json.dumps(value, ensure_ascii=False)


def display(value):
    print('Fleet: ' + value['fleet']['state'] + ' · ' + (value['hub'] or '未配置'))
    for user in value['fleet']['users']:
        print(('  * ' if user['current'] else '    ') + _quoted(user.get('name') or user.get('email') or '未知账号')
              + ' · ' + _quoted(user.get('email', '')) + ' · ' + user['state'])
    if value['fleet']['state'] == 'signed_out':
        print('使用 agf login 登录；agf login --user 邮箱 切换已保存账号。')
    machine = value['machine']
    print('节点: ' + (machine['name'] or '未配置') + ' · '
          + ('上报在线' if machine['reachable'] is True else '上报离线' if machine['reachable'] is False else '状态未知'))
    print('Agent 账号: ' + value['provider_accounts_state'])
    for account in value['provider_accounts']:
        print('    ' + _quoted(account['name']) + ' · ' + account['provider'] + ' · ' + account['state'])
    print('CLI 版本: ' + value['client'].get('version', 'unknown'))
    for role, receipt in value['runtime'].items():
        print('运行时记录 ' + role + ': ' + receipt['state'] + ' · ' + receipt.get('version', 'unknown'))
    print('运行时记录仅表示曾启动，不代表进程当前存活。')


def run(ns):
    try:
        value = collect(ns)
    except (AccountCliError, OSError, ValueError) as exc:
        value = {'ok': False, 'command': 'status', 'error': str(exc) if isinstance(exc, AccountCliError) else 'status_unavailable'}
    if ns.json:
        print(json.dumps(value, ensure_ascii=False), flush=True)
    elif value['ok']:
        display(value)
    else:
        print('agf status: ' + value['error'], file=sys.stderr, flush=True)
    return 0 if value['ok'] else 69
