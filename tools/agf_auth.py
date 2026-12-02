"""User-initiated Fleet login, browser approval and reusable session lifecycle."""
import json
import secrets
import sys
import time
import webbrowser

from tools.agf_auth_store import AuthStore, MAX_ACCOUNTS, public_user
from tools.provider_accounts_cli import AccountCliError, ProviderAccountClient, private_input
from tools import agf_ui as ui


def _origin(ns):
    if ns.hub:
        return ProviderAccountClient(ns.hub).origin
    from tools.agf import DEFAULT_CONFIG_PATH
    import yaml
    try:
        with (ns.config or DEFAULT_CONFIG_PATH).expanduser().open('rb') as stream:
            raw = stream.read(65537)
        if len(raw) > 65536:
            raise ValueError()
        data = yaml.safe_load(raw.decode('utf-8'))
        return ProviderAccountClient(data['hub']).origin
    except (OSError, ValueError, TypeError, KeyError, yaml.YAMLError):
        raise AccountCliError('fleet_connection_required') from None


def _client(origin, token=None):
    client = ProviderAccountClient(origin, persistent=True)
    if token:
        name = '__Host-fleet_session' if client.origin.startswith('https:') else 'fleet_session'
        client.cookie = name + '=' + token
    return client


def _user(client, *, deadline=None):
    try:
        value = client.request('/api/operator/session', deadline=deadline).get('user')
    except AccountCliError as exc:
        if str(exc) == 'http_401':
            raise AccountCliError('fleet_login_required') from None
        raise
    try:
        return public_user(value)
    except ValueError:
        raise AccountCliError('invalid_response') from None


def authenticated_client(origin, *, expected_operator=None):
    client = _client(origin)
    with AuthStore(client.origin).reading() as cache:
        token = cache.read().get('token')
    if not token:
        raise AccountCliError('fleet_login_required')
    client = _client(client.origin, token)
    user = _user(client)
    if expected_operator is not None and expected_operator.lower() not in {user['id'], user['email'].lower()}:
        raise AccountCliError('fleet_identity_mismatch')
    return client, user


def _revoke(origin, token):
    if not token:
        return
    try:
        _client(origin, token).request('/api/accounts/logout', {})
    except AccountCliError as exc:
        if str(exc) != 'http_401':
            raise


def _password(client, ns):
    from tools.agf_agy import _input
    identifier = ns.operator or _input('Fleet 用户名或邮箱: ')
    password = private_input('Fleet 密码（隐藏输入）: ')
    try:
        client.request('/api/accounts/login', {'email': identifier, 'password': password})
    finally:
        password = None
    return client.cookie.split('=', 1)[1], _user(client)


def _browser(client, cache, record, ns):
    if ns.operator:
        raise AccountCliError('operator_requires_password_method')
    # A valid cached Fleet session is authoritative.  A stale pending grant
    # can remain after a lost response or an interrupted older client; it must
    # never force a second browser flow or replace the working session.
    cached = record.get('token') if not getattr(ns, 'add', False) else None
    if cached:
        try:
            return cached, _user(_client(client.origin, cached))
        except AccountCliError as exc:
            if str(exc) != 'fleet_login_required':
                raise
            record.pop('token', None)
            cache.write(record)
    token = record.get('pending') or secrets.token_urlsafe(32)
    # Persist before the first request. Ctrl-C or response loss can be resumed.
    record['pending'] = token
    cache.write(record)
    # If approval completed before interruption, recover even after grant TTL.
    try:
        return token, _user(_client(client.origin, token))
    except AccountCliError as exc:
        if str(exc) != 'fleet_login_required':
            raise
    try:
        flow = client.request('/api/accounts/cli/start', {'device_secret': token})
    except AccountCliError as exc:
        if str(exc) == 'http_410':
            record.pop('pending', None)
            cache.write(record)
            raise AccountCliError('fleet_login_expired_run_again') from None
        raise
    expected = client.origin + '/api/accounts/cli/authorize'
    if (not isinstance(flow.get('verification_uri'), str)
            or not flow['verification_uri'].startswith(expected + '?grant=')
            or len(flow['verification_uri']) > len(expected) + 32
            or type(flow.get('expires_in')) is not int or not 0 < flow['expires_in'] <= 300
            or flow.get('interval') != 2):
        raise AccountCliError('invalid_response')
    print('Fleet 网页授权地址：' + flow['verification_uri'], file=sys.stderr, flush=True)
    if not ns.no_browser:
        try:
            # Open the opaque grant URL directly. The authorize page cannot
            # render account choices without its grant and must never fall
            # back to a second page or a confirmation-code prompt.
            webbrowser.open(flow['verification_uri'], new=2)
        except (OSError, webbrowser.Error):
            pass  # Printed URL remains usable on SSH/headless Windows.
    deadline = time.monotonic() + flow['expires_in']
    while time.monotonic() < deadline:
        try:
            result = client.request('/api/accounts/cli/poll', {'device_secret': token}, deadline=deadline)
        except AccountCliError as exc:
            if str(exc) not in {'transport_unknown', 'http_502', 'http_503', 'http_504'}:
                raise
        else:
            if result.get('state') == 'authorized':
                return token, _user(_client(client.origin, token))
            if result.get('state') in {'expired', 'revoked'}:
                record.pop('pending', None)
                cache.write(record)
                raise AccountCliError('fleet_login_expired_run_again')
            if result.get('state') != 'pending':
                raise AccountCliError('invalid_response')
        time.sleep(min(2, max(0, deadline - time.monotonic())))
    raise AccountCliError('fleet_login_wait_timeout')


def _upgrade(record, origin):
    """Only explicit auth mutations migrate legacy data, atomically on save."""
    if record['schema'] == 2:
        return record
    result = {'schema': 2, 'origin': origin, 'accounts': []}
    if record.get('pending'):
        result['pending'] = record['pending']
    token = record.get('token')
    if token:
        try:
            user = _user(_client(origin, token))
        except AccountCliError as exc:
            if str(exc) != 'fleet_login_required':
                raise
        else:
            result['token'] = token
            result['accounts'].append({'token': token, 'user': user})
    return result


def _select(record, selector, origin):
    matches = [entry for entry in record['accounts'] if selector.casefold() in
               (entry['user']['id'].casefold(), entry['user']['email'].casefold())]
    if len(matches) != 1:
        raise AccountCliError('fleet_account_not_saved')
    token = matches[0]['token']
    user = _user(_client(origin, token))
    if user['id'] != matches[0]['user']['id']:
        raise AccountCliError('fleet_identity_mismatch')
    matches[0]['user'] = user
    record['token'] = token
    return token, user


def _logout(cache, record, origin, all_accounts):
    if record.get('pending'):
        _client(origin).request('/api/accounts/cli/cancel', {'device_secret': record['pending']})
        record.pop('pending', None)
        cache.write(record)
    entries = record.get('accounts', [])
    tokens = [entry['token'] for entry in entries] if all_accounts else [record.get('token')]
    if record.get('token') and record['token'] not in tokens:
        tokens.append(record['token'])
    for token in tokens:
        if not token:
            continue
        _revoke(origin, token)
        if record.get('token') == token:
            record.pop('token', None)
        if 'accounts' in record:
            record['accounts'] = [entry for entry in record['accounts'] if entry['token'] != token]
        # Each acknowledged revocation is durable. On uncertain HTTP outcome
        # retain the unresolved token so repeating logout finishes the work.
        cache.write(record)


def run(ns):
    try:
        origin = _origin(ns)
        if ns.command == 'whoami':
            _, user = authenticated_client(origin)
            result = {'ok': True, 'hub': origin, 'user': user}
        else:
            with AuthStore(origin).locked() as cache:
                record = cache.read()
                if ns.command == 'logout':
                    _logout(cache, record, origin, getattr(ns, 'all', False))
                    result = {'ok': True, 'hub': origin, 'state': 'signed_out'}
                else:
                    select_menu = getattr(ns, 'select', False)
                    if ((ns.user or select_menu) and (ns.add or ns.method != 'browser' or ns.operator or ns.no_browser)
                            or ns.user and select_menu):
                        raise AccountCliError('invalid_arguments')
                    record = _upgrade(record, origin)
                    client = _client(origin)
                    pending = record.get('pending')
                    if select_menu:
                        entries = record['accounts']
                        if not entries:
                            raise AccountCliError('fleet_account_not_saved')
                        labels = [entry['user']['name'] + ' · ' + entry['user']['email'] +
                                  (' · 当前账号' if entry['token'] == record.get('token') else '') for entry in entries]
                        index = ui.choose(labels, title='已保存的 Fleet 账号', prompt='请选择账号编号')
                        token, user = _select(record, entries[index]['user']['id'], origin)
                    elif ns.user:
                        token, user = _select(record, ns.user, origin)
                    elif ns.method == 'password':
                        if ns.no_browser:
                            raise AccountCliError('invalid_arguments')
                        token, user = _password(client, ns)
                    else:
                        if ns.add and len(record['accounts']) >= MAX_ACCOUNTS:
                            raise AccountCliError('fleet_account_limit')
                        token, user = _browser(client, cache, record, ns)
                    entries = record['accounts']
                    replaced = [entry['token'] for entry in entries
                                if entry['user']['id'] == user['id'] and entry['token'] != token]
                    entries = [entry for entry in entries if entry['user']['id'] != user['id']]
                    entries.append({'token': token, 'user': user})
                    try:
                        if len(entries) > MAX_ACCOUNTS:
                            raise AccountCliError('fleet_account_limit')
                        cache.write({'schema': 2, 'origin': origin, 'token': token, 'accounts': entries})
                    except (AccountCliError, OSError, ValueError):
                        if ns.method == 'password':
                            try:
                                _revoke(origin, token)
                            except AccountCliError:
                                print('agf: 登录保存失败且撤销结果未知，请在网页账号设置中撤销该会话。', file=sys.stderr)
                        raise
                    try:
                        if pending and pending != token:
                            client.request('/api/accounts/cli/cancel', {'device_secret': pending})
                        for old in replaced:
                            _revoke(origin, old)
                    except AccountCliError:
                        print('agf: 登录已保存；旧 CLI 会话撤销结果未知，可在网页账号设置中撤销。', file=sys.stderr)
                    result = {'ok': True, 'hub': origin, 'user': user}
        if ns.json:
            print(json.dumps(result, ensure_ascii=False), flush=True)
        else:
            ui.display(result)
        return 0
    except ui.SelectionCancelled:
        ui.error('selection_cancelled')
        return 130
    except (KeyboardInterrupt, EOFError):
        print('agf: 登录等待已中断；用原命令恢复，agf logout 可撤销。', file=sys.stderr)
        return 130
    except (AccountCliError, OSError, ValueError) as exc:
        code = str(exc) if isinstance(exc, AccountCliError) else 'fleet_login_failed'
        if ns.json:
            print(json.dumps({'ok': False, 'error': code}), file=sys.stderr)
        else:
            ui.error(code)
        if code == 'fleet_login_required':
            print('agf: 请先执行 agf login，或 agf login --method password。', file=sys.stderr)
        return 1
