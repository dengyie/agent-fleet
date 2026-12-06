"""Read-only Fleet login and runtime evidence, composed from public HTTP DTOs."""
import json
import platform
import re
import time

from tools import agf_auth as auth
from tools.agf_inventory import (
    collect as _client_statuses, DISPLAY_NAMES as _DISPLAY_NAMES, FAMILIES as _STATUS_FAMILIES,
)
from tools.agf_auth_store import AuthStore, public_user
from tools.client_update import runtime
from tools.provider_accounts_cli import AccountCliError
from fleet_core.provider_accounts import ACCOUNT_STATES, account_id
from tools import agf_ui as ui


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
    if isinstance(value.get('channel'), str) and re.fullmatch(r'[A-Za-z0-9._-]{1,64}', value['channel']):
        result['channel'] = value['channel']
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
    result = {key: row[key] for key in ('account_id', 'machine', 'name', 'provider', 'state', 'enabled')}
    for key in ('created_at', 'updated_at'):
        if isinstance(row.get(key), str) and re.fullmatch(r'[0-9T:Z.+-]{10,35}', row[key]):
            result[key] = row[key]
    if row.get('error') in {'login_expired', 'login_failed', 'login_interrupted',
                            'provider_authentication_failed', 'provider_account_failed'}:
        result['error'] = row['error']
    if isinstance(row.get('google_identity'), dict):
        result['google_identity'] = row['google_identity']
    if isinstance(row.get('native_google_identity'), dict):
        result['native_google_identity'] = row['native_google_identity']
    if row.get('native_profile_state') in {'uninitialized', 'identity_unconfirmed', 'last_authenticated'}:
        result['native_profile_state'] = row['native_profile_state']
    return result


def _decorate(result, origin, machine, config_path=None):
    """Add the five public status sections while retaining legacy DTO aliases."""
    clients = _client_statuses(config_path)
    from tools.agf_agy import _local_target
    native = dict(clients['agy'].get('native_default', {'state': 'unknown'}))
    native['matches_target'] = _local_target(config_path, origin, machine)
    result['login'] = result['fleet']
    result['agf'] = {
        'version': result['client'].get('version', 'unknown'),
        'sequence': result['client'].get('sequence', 0),
        'channel': result['client'].get('channel', 'unknown'),
        'managed': result['client'].get('managed') is True,
        'platform': platform.system(),
        'architecture': platform.machine(),
        'hub': origin,
        'machine': machine,
        'node': result['machine'],
        'runtime': result['runtime'],
    }
    result['agent_clients'] = clients
    result['agent_accounts'] = {
        'agy': {'state': result['provider_accounts_state'], 'accounts': result['provider_accounts'],
                'scope': 'target_node', 'machine': machine,
                'native_default': native},
        **{family: {'state': clients[family]['login_state'], 'login_state': clients[family]['login_state'],
                    'scope': 'local_native', **clients[family].get('account', {})}
           for family in _STATUS_FAMILIES if family != 'agy'},
    }
    return result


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
        return _decorate(result, origin, machine, ns.config)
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
            from tools.agf_agy_identity import enrich
            from tools.agf_agy_slots import AccountSlots
            for row in rows:
                _account(row, machine)
            rows = enrich(rows, config_path=ns.config, origin=origin, machine=machine, owner_id=selected_id)
            result['provider_accounts'] = AccountSlots(origin, selected_id, machine).bind_rows(
                [_account(row, machine) for row in rows])
            result['provider_accounts_state'] = 'available'
        except (AccountCliError, ValueError, TypeError):
            result['provider_accounts_state'] = 'unavailable'
    return _decorate(result, origin, machine, ns.config)


def _quoted(value):
    return ui.text(value)


_LABELS = {'authenticated': '已登录（CLI 确认）', 'signed_out': '未登录',
           'configured': 'API Key 已配置（未验证服务）',
           'revoked': '已撤销', 'unavailable': '暂不可用', 'unconfigured': '未配置',
           'unknown': '未能确认', 'unsupported': '暂不支持登录态检测',
           'not_installed': '未发现 CLI', 'available': '已读取节点账号',
           'ready': '已登录并通过验证', 'failed': '失败', 'disabled': '已停用',
           'starting': '启动中', 'waiting': '等待登录', 'verifying': '验证中'}


def display(value):
    login = value['login']
    agf = value['agf']
    print('1. 登录态')
    print('   Fleet: ' + {'authenticated': '已登录', 'signed_out': '未登录'}.get(
        login['state'], _LABELS.get(login['state'], '未能确认')))
    for index, user in enumerate(login['users'], 1):
        marker = f'[{index}] ' + ('当前 · ' if user.get('current') else '')
        label = user.get('name') or user.get('email') or user.get('id') or '未知账号'
        state = '已登录' if user['state'] == 'authenticated' else _LABELS.get(user['state'], '未能确认')
        print('   ' + marker + _quoted(label) + ' · ' + _quoted(user.get('email', ''))
              + ' · ' + state)
    if login['state'] == 'signed_out':
        print('   使用 agf login 登录；agf login --user 邮箱 切换已保存账号。')
    if login['users']:
        print('   运行 agf login --select 按编号切换账号。')

    print('2. AGF 版本')
    print('   ' + agf['version'])

    print('3. AGF 信息')
    print('   Hub: ' + (agf['hub'] or '未配置') + ' · 节点: ' + (agf['machine'] or '未配置'))
    node = agf['node']
    print('   节点上报: ' + ('在线' if node['reachable'] is True else '离线' if node['reachable'] is False else '未知'))
    print('   本机: ' + agf['platform'] + ' / ' + agf['architecture']
          + ' · 安装: ' + ('受管发布' if agf['managed'] else '开发或非受管安装'))

    print('4. AGF 管控的 Agent 客户端 / CLI（本机）')
    for family, client in value['agent_clients'].items():
        version = client.get('version') or '版本未能确认'
        installed = ('已安装' if client.get('installed') is True else
                     '未发现' if client.get('installation_state') == 'missing' else '未能确认')
        print('   ' + client['name'] + ': ' + installed + ' · ' + str(version))

    print('5. CLI 账号登录态')
    for family, account in value['agent_accounts'].items():
        name = value['agent_clients'].get(family, {}).get('name', _DISPLAY_NAMES.get(family, family))
        if family == 'agy':
            from tools.agf_agy import _native_label, _native_state

            print('   ' + name + ' 账号（' + (account.get('machine') or '节点未配置') + '）: '
                  + _LABELS.get(account['state'], '未能确认'))
            native = account.get('native_default', {})
            if native.get('discovered') is True and native.get('matches_target') is True:
                print('      [0] 本机原生默认账号 · ' + ui.google_identity_label(native.get('google_identity'))
                      + ' · 登录态未核验')
            print('      Fleet 独立账号：')
            for index, row in enumerate(account['accounts'], 1):
                number = row.get('account_number', index)
                identifier = ui.text(row.get('account_id', ''), limit=80)
                print(f'      [{number if number is not None else "未编号"}] '
                      + _native_label(row) + ' · Fleet ID：' + identifier + ' · ' + _native_state(row))
                print('          ACP 管理状态（与原生登录分开）：' + ui.agy_account_state(row))
            if account['state'] == 'available' and not account['accounts']:
                print('      尚未创建受管账号')
            if native.get('discovered') is True and native.get('matches_target') is not True:
                print('   AGY 本机默认账号: '
                      + ui.google_identity_label(native.get('google_identity'))
                      + ' · 登录态未核验（与受管账号独立）')
            if account['state'] == 'available':
                print('      运行 agf agy 按编号选择账号；agf agy login 管理独立账号登录。')
            if any(row.get('state') in ui.AGY_LOGIN_STATES for row in account['accounts']):
                print('      取消等待中的登录：agf agy cancel-login（按编号选择）')
        else:
            label = _LABELS.get(account['login_state'], '未能确认')
            identity = account.get('email') or account.get('authMethod')
            print('   ' + name + '（本机原生环境）: ' + label
                  + (' · ' + _quoted(identity) if identity else ''))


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
        ui.error(value['error'])
    return 0 if value['ok'] else 69
