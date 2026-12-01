"""Real Fleet HTTP, private files and revocable sessions for multiple users."""
import json
import secrets

import pytest

from tests.test_agf_auth import auth_server, password_login, PASSWORD  # noqa: F401
from tools import agf, agf_auth
from tools.agf_auth_store import AuthStore
from tools.provider_accounts_cli import AccountCliError, ProviderAccountClient


@pytest.fixture(autouse=True)
def isolated_cli_inventory(monkeypatch):
    from tools import agf_status
    monkeypatch.setattr(agf_status, '_client_statuses', lambda *a: {
        family: {'name': agf_status._DISPLAY_NAMES[family], 'installed': None,
                 'login_state': 'unknown', 'scope': 'local_native'}
        for family in agf_status._STATUS_FAMILIES
    })


def other_user(app):
    from hub.accounts.store import password_hash
    with app.extensions['accounts'].connect() as db:
        db.execute('INSERT INTO users(id,email,name,password,role,active,created) VALUES(?,?,?,?,?,1,0)',
                   ('acct_other', 'other@example.test', '另一个用户', password_hash(PASSWORD), 'user'))


def test_two_logins_switch_and_logout_preserve_other_session(auth_server, monkeypatch, capsys):
    origin, app = auth_server
    password_login(origin, monkeypatch, capsys)
    with AuthStore(origin).reading() as cache:
        first = cache.read()['token']
    other_user(app)
    assert agf.main(['login', '--hub', origin, '--method', 'password', '--operator', 'other@example.test', '--json']) == 0
    capsys.readouterr()
    assert app.extensions['accounts'].identity(first), 'adding another identity revoked the first login'
    with AuthStore(origin).reading() as cache:
        second = cache.read()['token']
        assert len(cache.read()['accounts']) == 2
    monkeypatch.setattr(agf_auth.webbrowser, 'open', lambda *a, **kw: pytest.fail('switch opened browser'))
    assert agf.main(['login', '--hub', origin, '--user', 'cli@example.test', '--json']) == 0
    assert json.loads(capsys.readouterr().out)['user']['email'] == 'cli@example.test'
    assert agf.main(['status', '--hub', origin, '--json']) == 0
    status = json.loads(capsys.readouterr().out)
    assert {u['email'] for u in status['fleet']['users']} == {'cli@example.test', 'other@example.test'}
    assert all(u['state'] == 'authenticated' for u in status['fleet']['users'])
    assert first not in json.dumps(status) and second not in json.dumps(status)
    assert agf.main(['logout', '--hub', origin, '--json']) == 0
    capsys.readouterr()
    assert app.extensions['accounts'].identity(first) is None
    assert app.extensions['accounts'].identity(second)
    assert agf.main(['login', '--hub', origin, '--user', 'other@example.test', '--json']) == 0
    capsys.readouterr()
    assert agf.main(['logout', '--all', '--hub', origin, '--json']) == 0
    assert app.extensions['accounts'].identity(second) is None


def test_status_does_not_claim_node_liveness_from_account_list(auth_server, monkeypatch, capsys):
    origin, app = auth_server
    password_login(origin, monkeypatch, capsys)
    original = ProviderAccountClient.request
    def respond(self, path, body=None, **kwargs):
        assert body is None
        if path.endswith('/provider-accounts'):
            return {'ok': True, 'accounts': []}
        if path == '/api/machines/mac-local':
            return {'machine': 'mac-local', 'current': {'reachable': False}}
        return original(self, path, body, **kwargs)
    monkeypatch.setattr(ProviderAccountClient, 'request', respond)
    assert agf.main(['status', '--hub', origin, '--machine', 'mac-local', '--json']) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['machine']['reachable'] is False


def test_browser_add_resumes_pending_keeps_active_and_switches_without_prompt(auth_server, monkeypatch, capsys):
    origin, app = auth_server
    password_login(origin, monkeypatch, capsys)
    other_user(app)
    browser = ProviderAccountClient(origin, persistent=True)
    person = browser.request('/api/accounts/login', {'email': 'other@example.test', 'password': PASSWORD})['user']
    with AuthStore(origin).reading() as cache:
        first = cache.read()['token']
    def approve(url, **kw):
        from urllib.parse import urlsplit, parse_qs
        grant = parse_qs(urlsplit(url).query)['grant'][0]
        browser.request('/api/accounts/cli/approve', {'grant': grant, 'user_id': person['id']})
        raise KeyboardInterrupt()
    monkeypatch.setattr('webbrowser.open', approve)
    assert agf.main(['login', '--add', '--hub', origin, '--json']) == 130
    with AuthStore(origin).reading() as cache:
        before = cache.read()
        assert before['token'] == first and before['pending'] != first
    monkeypatch.setattr('webbrowser.open', lambda *a, **kw: pytest.fail('reopened approved browser'))
    assert agf.main(['login', '--add', '--hub', origin, '--json']) == 0
    assert json.loads(capsys.readouterr().out)['user']['id'] == person['id']
    assert app.extensions['accounts'].identity(first)
    with AuthStore(origin).reading() as cache:
        assert cache.read()['token'] == before['pending']
        assert len(cache.read()['accounts']) == 2


def test_schema1_read_only_status_then_atomic_migration(auth_server, monkeypatch, capsys):
    origin, app = auth_server
    token, user = app.extensions['accounts'].login('cli@example.test', PASSWORD)
    old = {'schema': 1, 'origin': origin, 'token': token}
    with AuthStore(origin).locked() as cache:
        cache.write(old)
    assert agf.main(['status', '--hub', origin, '--json']) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['fleet']['current_user']['id'] == user['id']
    with AuthStore(origin).reading() as cache:
        assert cache.read() == old
    import os
    original = os.replace
    monkeypatch.setattr(os, 'replace', lambda *a, **kw: (_ for _ in ()).throw(OSError('PRIVATE')))
    assert agf.main(['login', '--hub', origin, '--json']) == 1
    with AuthStore(origin).reading() as cache:
        assert cache.read() == old
    assert app.extensions['accounts'].identity(token)
    monkeypatch.setattr(os, 'replace', original)
    assert agf.main(['login', '--hub', origin, '--json']) == 0
    with AuthStore(origin).reading() as cache:
        upgraded = cache.read()
    assert upgraded['schema'] == 2 and upgraded['token'] == token
    assert upgraded['accounts'][0]['user']['id'] == user['id']
    assert 'PRIVATE' not in capsys.readouterr().err


def test_revoked_saved_account_does_not_change_active_login(auth_server, monkeypatch, capsys):
    origin, app = auth_server
    password_login(origin, monkeypatch, capsys)
    other_user(app)
    with AuthStore(origin).reading() as cache:
        first = cache.read()['token']
    assert agf.main(['login', '--hub', origin, '--method', 'password', '--operator', 'other@example.test', '--json']) == 0
    capsys.readouterr()
    app.extensions['accounts'].logout(first)
    with AuthStore(origin).reading() as cache:
        before = cache.read()
    assert agf.main(['login', '--hub', origin, '--user', 'cli@example.test']) == 1
    capsys.readouterr()
    assert agf.main(['status', '--hub', origin, '--json']) == 0
    value = json.loads(capsys.readouterr().out)
    assert value['fleet']['state'] == 'authenticated'
    assert next(row for row in value['fleet']['users'] if row['email'] == 'cli@example.test')['state'] == 'revoked'
    with AuthStore(origin).reading() as cache:
        assert cache.read() == before


@pytest.mark.parametrize('damage', ['future', 'duplicate', 'nested', 'unknown_active'])
def test_schema2_corruption_fails_without_overwriting(auth_server, monkeypatch, capsys, damage):
    origin, app = auth_server
    password_login(origin, monkeypatch, capsys)
    cache = AuthStore(origin)
    with cache.reading():
        value = cache.read()
    if damage == 'future': value['schema'] = 999
    if damage == 'duplicate': value['accounts'] *= 2
    if damage == 'nested': value['accounts'][0]['user']['name'] = {'secret': 'PRIVATE'}
    if damage == 'unknown_active': value['token'] = secrets.token_urlsafe(32)
    raw = json.dumps(value).encode()
    path = cache.root / cache.name
    path.write_bytes(raw)
    assert agf.main(['status', '--hub', origin, '--json']) == 69
    assert json.loads(capsys.readouterr().out)['error'] == 'fleet_auth_store_invalid'
    assert path.read_bytes() == raw


def test_status_filters_saved_user_without_switching_and_redacts_receipts(auth_server, monkeypatch, capsys):
    from tools.client_update import runtime
    origin, app = auth_server
    password_login(origin, monkeypatch, capsys)
    other_user(app)
    assert agf.main(['login', '--hub', origin, '--method', 'password', '--operator', 'other@example.test', '--json']) == 0
    capsys.readouterr()
    path = runtime.receipt_path('runner')
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({'version': 'v1', 'sequence': 1, 'managed': True,
                               'pid': 45, 'argv': 'PRIVATE', 'credential': 'PRIVATE'}), encoding='utf-8')
    before = path.read_bytes()
    assert agf.main(['status', '--hub', origin, '--user', 'cli@example.test', '--json']) == 0
    value = json.loads(capsys.readouterr().out)
    assert len(value['fleet']['users']) == 1
    assert value['fleet']['current_user']['id'] == 'acct_other'
    assert value['runtime']['runner']['state'] == 'recorded'
    assert 'PRIVATE' not in json.dumps(value) and 'pid' not in value['runtime']['runner']
    assert path.read_bytes() == before
    assert agf.main(['status', '--hub', origin]) == 0
    output = capsys.readouterr().out
    assert '另一个用户' in output and 'cli@example.test' in output


def test_status_without_credentials_does_not_create_auth_directory(auth_server, capsys):
    origin, _ = auth_server
    root = AuthStore(origin).root
    assert not root.exists()
    assert agf.main(['status', '--hub', origin, '--json']) == 0
    assert json.loads(capsys.readouterr().out)['fleet']['state'] == 'signed_out'
    assert not root.exists()


def test_status_invalid_identity_response_is_bounded(auth_server, monkeypatch, capsys):
    origin, _ = auth_server
    password_login(origin, monkeypatch, capsys)
    monkeypatch.setattr(ProviderAccountClient, 'request', lambda *a, **kw: {'ok': True, 'secret': 'PRIVATE'})
    assert agf.main(['status', '--hub', origin, '--json']) == 0
    value = json.loads(capsys.readouterr().out)
    assert value['fleet']['state'] == 'unavailable'
    assert 'PRIVATE' not in json.dumps(value)


def test_logout_all_recovers_lost_revocation_response(auth_server, monkeypatch, capsys):
    origin, app = auth_server
    password_login(origin, monkeypatch, capsys)
    other_user(app)
    assert agf.main(['login', '--hub', origin, '--method', 'password', '--operator', 'other@example.test', '--json']) == 0
    capsys.readouterr()
    with AuthStore(origin).reading() as cache:
        entries = cache.read()['accounts']
    original = ProviderAccountClient.request
    def lose_second_response(self, path, body=None, **kwargs):
        value = original(self, path, body, **kwargs)
        if path == '/api/accounts/logout' and entries[1]['token'] in self.cookie:
            raise AccountCliError('transport_unknown')
        return value
    monkeypatch.setattr(ProviderAccountClient, 'request', lose_second_response)
    assert agf.main(['logout', '--all', '--hub', origin, '--json']) == 1
    capsys.readouterr()
    with AuthStore(origin).reading() as cache:
        assert cache.read()['accounts'] == entries[1:]
    assert all(app.extensions['accounts'].identity(entry['token']) is None for entry in entries)
    monkeypatch.setattr(ProviderAccountClient, 'request', original)
    assert agf.main(['logout', '--all', '--hub', origin, '--json']) == 0
    with AuthStore(origin).reading() as cache:
        assert cache.read()['accounts'] == [] and 'token' not in cache.read()
