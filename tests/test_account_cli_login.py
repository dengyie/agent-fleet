"""Fleet browser device approval uses real account sessions and SQLite."""
import secrets

from tests.test_account_http import account_app, post, signup, ORIGIN  # noqa: F401


def test_browser_grant_creates_independent_revocable_session(account_app):
    app, mail = account_app
    browser, device = app.test_client(), app.test_client()
    user = signup(browser, mail, 'cli@example.test').json['user']
    secret = secrets.token_urlsafe(32)
    start = post(device, 'cli/start', {'device_secret': secret})
    assert start.status_code == 200
    code = start.json['user_code']
    assert post(device, 'cli/poll', {'device_secret': secret}).json['state'] == 'pending'
    options = browser.get('/api/accounts/cli/options?grant=' + code, base_url=ORIGIN)
    assert options.status_code == 200 and options.json['accounts'][0]['email'] == 'cli@example.test'
    assert 'password' not in options.text and secret not in options.text
    assert post(browser, 'cli/approve', {'user_code': code, 'user_id': user['id']}).status_code == 200
    assert post(device, 'cli/poll', {'device_secret': secret}).json['user'] == user
    assert app.extensions['accounts'].identity(secret) == user
    assert post(device, 'cli/cancel', {'device_secret': secret}).status_code == 200
    assert app.extensions['accounts'].identity(secret) is None
    assert browser.get('/api/operator/session', base_url=ORIGIN).status_code == 200
    assert post(browser, 'cli/approve', {'user_code': code, 'user_id': user['id']}).status_code == 409

from concurrent.futures import ThreadPoolExecutor
import sqlite3

import pytest

from hub.accounts.cli_grants import CliGrants
from hub.accounts.store import AccountStore, digest
from tests.test_account_http import PASSWORD


def grant(account_app):
    app, mail = account_app
    browser, device = app.test_client(), app.test_client()
    user = signup(browser, mail, 'cli@example.test').json['user']
    secret = secrets.token_urlsafe(32)
    code = post(device, 'cli/start', {'device_secret': secret}).json['user_code']
    return app, browser, device, user, secret, code


def test_pending_never_authenticates_and_approval_is_atomic_concurrent(account_app):
    app, browser, device, user, secret, code = grant(account_app)
    store = app.extensions['accounts']
    assert store.identity(secret) is None
    cookie = browser.get_cookie('__Host-fleet_session', domain='fleet.example.test').value
    def approve(_):
        return CliGrants(store).approve(code, cookie, user['id'])
    with ThreadPoolExecutor(max_workers=8) as pool:
        assert all(r['state'] == 'authorized' for r in pool.map(approve, range(8)))
    with store.connect(write=False) as db:
        assert db.execute('SELECT COUNT(*) FROM sessions WHERE token=?', (digest(secret),)).fetchone()[0] == 1
        row = dict(db.execute('SELECT * FROM cli_auth_grants').fetchone())
    assert secret not in str(row) and row['secret'] == digest(secret)
    # Discard a successful response, reopen the repository, and replay.
    recovered = CliGrants(AccountStore(store.path)).poll(secret)
    assert recovered['user'] == user
    assert post(device, 'cli/start', {'device_secret': secret}).json['user_code'] == code


@pytest.mark.parametrize('operation', ['revoke', 'password', 'disabled', 'logout'])
def test_finished_grant_never_revives_revoked_session(account_app, operation):
    app, browser, device, user, secret, code = grant(account_app)
    store = app.extensions['accounts']
    assert post(browser, 'cli/approve', {'user_code': code, 'user_id': user['id']}).status_code == 200
    if operation == 'revoke':
        store.revoke(user['id'], digest(secret))
    elif operation == 'password':
        store.change_password(user['id'], PASSWORD, 'new-password-safe-123!')
    elif operation == 'disabled':
        with store.connect() as db:
            db.execute('UPDATE users SET active=0 WHERE id=?', (user['id'],))
    else:
        store.logout(secret)
    assert post(device, 'cli/poll', {'device_secret': secret}).json['state'] == 'revoked'
    assert post(browser, 'cli/approve', {'user_code': code, 'user_id': user['id']}).status_code in (401, 409)
    assert store.identity(secret) is None


def test_expiry_unknown_and_no_identity_leak(account_app):
    app, browser, device, user, secret, code = grant(account_app)
    store = app.extensions['accounts']
    now = store.clock()
    store.clock = lambda: now + 301
    assert post(device, 'cli/poll', {'device_secret': secret}).json == {'ok': True, 'state': 'expired'}
    assert post(device, 'cli/poll', {'device_secret': secrets.token_urlsafe(32)}).json['state'] == 'expired'
    for path, data in [('cli/start', {'device_secret': secret}), ('cli/approve', {'user_code': code, 'user_id': user['id']})]:
        result = post(browser, path, data)
        assert result.status_code == 410
        assert secret not in result.text and user['email'] not in result.text


@pytest.mark.parametrize('path', ['start', 'poll', 'cancel', 'approve'])
def test_cli_origin_machine_auth_json_and_input_boundaries(account_app, path):
    app, _ = account_app
    client = app.test_client()
    url = '/api/accounts/cli/' + path
    data = {'user_code': 'ABCD-EFGH'} if path == 'approve' else {'device_secret': secrets.token_urlsafe(32)}
    assert post(client, 'cli/' + path, data, origin='https://evil.test').status_code == 403
    assert client.post(url, data='secret', headers={'Origin': ORIGIN}, base_url=ORIGIN).status_code == 415
    for header in ('X-Runner-Credential','X-Supervisor-Credential','X-Agent-Fleet-Token','X-Platform-Node-Credential'):
        result = client.post(url, json=data, headers={'Origin': ORIGIN, header: 'node-only'}, base_url=ORIGIN)
        assert result.status_code == 401
    invalid = post(client, 'cli/' + path, {**data, 'extra': 'private'})
    assert invalid.status_code in (400, 401)
    assert 'private' not in invalid.text


@pytest.mark.parametrize('secret', ['', 'x'*42, 'x'*44, 'x'*10000, '中文', None, {}, ['bad']])
def test_bad_secrets_fail_bounded(account_app, secret):
    app, _ = account_app
    result = post(app.test_client(), 'cli/start', {'device_secret': secret})
    assert result.status_code == 400 and len(result.data) < 2048


def test_page_is_public_no_store_csp_and_no_token_in_url(account_app):
    app, _ = account_app
    response = app.test_client().get('/api/accounts/cli/authorize', base_url=ORIGIN)
    assert response.status_code == 200 and 'text/html' in response.content_type
    assert response.headers['Cache-Control'] == 'no-store'
    assert "frame-ancestors 'none'" in response.headers['Content-Security-Policy']
    assert response.headers['Referrer-Policy'] == 'no-referrer'
    assert 'device_secret' not in response.text


def test_start_ip_limit_and_sqlite_failures_are_bounded(account_app, monkeypatch):
    app, _ = account_app
    client = app.test_client()
    for _ in range(10):
        assert post(client, 'cli/start', {'device_secret': secrets.token_urlsafe(32)}).status_code == 200
    assert post(client, 'cli/start', {'device_secret': secrets.token_urlsafe(32)}).status_code == 429
    def broken(*args, **kwargs):
        raise sqlite3.OperationalError('/private/secret.db sensitive-value')
    monkeypatch.setattr(app.extensions['accounts'], 'connect', broken)
    app.testing = False
    response = post(client, 'cli/start', {'device_secret': secrets.token_urlsafe(32)})
    assert response.status_code in (500, 503)
    assert 'sensitive-value' not in response.text and '/private/' not in response.text


def test_old_database_atomic_migration_and_future_or_corrupt_schema(tmp_path):
    path = tmp_path / 'accounts.db'
    old = AccountStore(path)
    old.bootstrap_admin('admin@example.test', PASSWORD)
    token, user = old.login('admin@example.test', PASSWORD)
    with old.connect() as db:
        db.execute('DROP TABLE cli_auth_grants')
        db.execute('DROP TABLE cli_auth_schema')
    upgraded = AccountStore(path)
    assert upgraded.identity(token) == user
    assert CliGrants(upgraded).start(secrets.token_urlsafe(32))['ok']
    with upgraded.connect() as db:
        db.execute('UPDATE cli_auth_schema SET version=99')
    with pytest.raises(ValueError, match='unsupported_cli_auth_schema'):
        AccountStore(path)
    with upgraded.connect() as db:
        db.execute('DROP TABLE cli_auth_grants')
        db.execute('DROP TABLE cli_auth_schema')
        db.execute('CREATE TABLE cli_auth_grants (secret TEXT PRIMARY KEY)')
    with pytest.raises(ValueError, match='invalid_cli_auth_schema'):
        AccountStore(path)
    with upgraded.connect(write=False) as db:
        assert db.execute("SELECT 1 FROM sqlite_master WHERE name='cli_auth_schema'").fetchone() is None
    assert upgraded.identity(token) == user


def test_browser_account_switch_between_display_and_approval_fails(account_app):
    app, browser, device, user, secret, code = grant(account_app)
    other = signup(browser, account_app[1], 'other@example.test').json['user']
    response = post(browser, 'cli/approve', {'user_code': code, 'user_id': user['id']})
    assert response.status_code == 409 and response.json['error'] == 'account_changed'
    assert app.extensions['accounts'].identity(secret) is None
    assert post(browser, 'cli/approve', {'user_code': code, 'user_id': other['id']}).status_code == 200


def test_admin_cannot_authorize_another_users_cli_session(account_app):
    app, mail = account_app
    app.extensions['accounts'].bootstrap_admin('admin@example.test', PASSWORD)
    browser, device = app.test_client(), app.test_client()
    assert post(browser, 'login', {'email': 'admin@example.test', 'password': PASSWORD}).status_code == 200
    person = signup(device, mail, 'person@example.test').json['user']
    secret = secrets.token_urlsafe(32)
    grant_response = post(app.test_client(), 'cli/start', {'device_secret': secret})
    code = grant_response.json['grant']
    options = browser.get('/api/accounts/cli/options?grant=' + code, base_url=ORIGIN)
    assert options.status_code == 200
    assert person['id'] not in {row['id'] for row in options.json['accounts']}
    assert all(set(row) <= {'id', 'email', 'name', 'role'} for row in options.json['accounts'])
    assert post(browser, 'cli/approve', {'grant': code, 'user_id': person['id']}).status_code == 409
    assert app.extensions['accounts'].identity(secret) is None


def test_expired_grant_gc_does_not_block_cancel_of_activated_session(account_app):
    app, browser, device, user, secret, code = grant(account_app)
    store = app.extensions['accounts']
    assert post(browser, 'cli/approve', {'user_code':code, 'user_id':user['id']}).status_code == 200
    now = store.clock()
    store.clock = lambda: now + 301
    assert post(device, 'cli/start', {'device_secret':secrets.token_urlsafe(32)}).status_code == 200
    assert store.identity(secret)
    assert post(device, 'cli/cancel', {'device_secret':secret}).status_code == 200
    assert store.identity(secret) is None
