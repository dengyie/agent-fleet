"""Persistent Fleet login is separate from provider/native authentication."""
from tools import agf


def test_login_has_dedicated_help(capsys):
    assert agf.main(['login', '--help']) == 0
    assert '--method' in capsys.readouterr().out

import getpass
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
from threading import Thread

import pytest
from werkzeug.serving import make_server

from hub.bootstrap import create_app
from hub.config import FleetConfig
from tools import agf_auth
from tools.agf_auth_store import AuthStore
from tools.provider_accounts_cli import AccountCliError, ProviderAccountClient

EMAIL, PASSWORD = 'cli@example.test', 'fixture-password-123!'
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def auth_server(tmp_path):
    app = create_app(FleetConfig.from_root(tmp_path, accounts={'enabled': True, 'origin': 'http://127.0.0.1'}))
    app.extensions['accounts'].bootstrap_admin(EMAIL, PASSWORD, login_name='mango')
    server = make_server('127.0.0.1', 0, app, threaded=True)
    origin = f'http://127.0.0.1:{server.server_port}'
    app.config['ACCOUNT_ORIGIN'] = origin
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield origin, app
    finally:
        server.shutdown(); server.server_close(); thread.join(5)


def password_login(origin, monkeypatch, capsys):
    monkeypatch.setattr(getpass, 'getpass', lambda _: PASSWORD)
    assert agf.main(['login', '--hub', origin, '--method', 'password', '--operator', 'mango', '--json']) == 0
    assert json.loads(capsys.readouterr().out)['user']['email'] == EMAIL


def test_password_persists_across_process_and_logout_only_cli(auth_server, monkeypatch, capsys):
    origin, app = auth_server
    browser = ProviderAccountClient(origin)
    browser.request('/api/accounts/login', {'email': EMAIL, 'password': PASSWORD})
    password_login(origin, monkeypatch, capsys)
    with AuthStore(origin).locked() as cache:
        state = cache.read()
    assert PASSWORD not in json.dumps(state)
    monkeypatch.setattr(getpass, 'getpass', lambda _: pytest.fail('must reuse login'))
    result = subprocess.run([sys.executable, str(ROOT/'tools/agf.py'), 'whoami', '--hub', origin, '--json'],
                            capture_output=True, encoding='utf-8', timeout=15)
    assert result.returncode == 0 and json.loads(result.stdout)['user']['email'] == EMAIL
    assert json.loads(result.stdout)['user']['name'] == state['accounts'][0]['user']['name']
    assert state['token'] not in result.stdout + result.stderr
    assert agf.main(['logout', '--hub', origin, '--json']) == 0
    assert app.extensions['accounts'].identity(state['token']) is None
    assert browser.request('/api/operator/session')['authenticated']
    assert agf.main(['whoami', '--hub', origin]) == 1
    assert 'agf login' in capsys.readouterr().err


def test_login_reuses_valid_token_even_with_stale_pending(auth_server, monkeypatch, capsys):
    origin, app = auth_server
    password_login(origin, monkeypatch, capsys)
    with AuthStore(origin).locked() as cache:
        record = cache.read()
        token = record['token']
        cache.write({**record, 'pending': secrets.token_urlsafe(32)})

    original = ProviderAccountClient.request
    def no_new_grant(self, path, body=None, **kwargs):
        if path == '/api/accounts/cli/start':
            pytest.fail('valid Fleet CLI token must not start a browser grant')
        return original(self, path, body, **kwargs)

    monkeypatch.setattr(ProviderAccountClient, 'request', no_new_grant)
    monkeypatch.setattr(agf_auth.webbrowser, 'open', lambda *args, **kwargs: pytest.fail('browser reopened'))
    assert agf.main(['login', '--hub', origin, '--json']) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['user']['email'] == EMAIL
    with AuthStore(origin).locked() as cache:
        assert cache.read()['token'] == token
        assert cache.read()['schema'] == 2 and 'pending' not in cache.read()
        assert len(cache.read()['accounts']) == 1


def test_unauthenticated_agy_never_prompts(monkeypatch, capsys):
    monkeypatch.setattr(getpass, 'getpass', lambda _: pytest.fail('password prompt'))
    monkeypatch.setattr('tools.agf_agy._input', lambda _: pytest.fail('email prompt'))
    assert agf.main(['agy', 'accounts', '--hub', 'https://fleet.example.test', '--machine', 'mac', '--json']) == 1
    output = capsys.readouterr()
    assert 'fleet_login_required' in output.out and 'agf login' in output.err


def test_browser_login_approval_response_loss_and_resume(auth_server, monkeypatch, capsys):
    origin, app = auth_server
    browser = ProviderAccountClient(origin)
    browser.request('/api/accounts/login', {'email': EMAIL, 'password': PASSWORD})
    opened = []
    def open_browser(url, **kw):
        opened.append(url)
        with app.extensions['accounts'].connect(write=False) as db:
            code = db.execute('SELECT code FROM cli_auth_grants').fetchone()[0]
        browser.request('/api/accounts/cli/approve', {'user_code': code, 'user_id': browser.request('/api/operator/session')['user']['id']})
        raise KeyboardInterrupt()
    monkeypatch.setattr(agf_auth.webbrowser, 'open', open_browser)
    assert agf.main(['login', '--hub', origin, '--json']) == 130
    with AuthStore(origin).locked() as cache:
        pending = cache.read()['pending']
    assert app.extensions['accounts'].identity(pending)
    monkeypatch.setattr(agf_auth.webbrowser, 'open', lambda *a, **kw: pytest.fail('already approved'))
    assert agf.main(['login', '--hub', origin, '--json']) == 0
    assert len(opened) == 1 and '?grant=' in opened[0]
    with AuthStore(origin).locked() as cache:
        assert cache.read()['token'] == pending and 'pending' not in cache.read()
    output = capsys.readouterr()
    assert pending not in output.out + output.err and PASSWORD not in output.out + output.err
    assert agf.main(['logout', '--hub', origin]) == 0


def test_interrupted_pending_logout_cancels_approval(auth_server, monkeypatch, capsys):
    origin, app = auth_server
    monkeypatch.setattr(agf_auth.webbrowser, 'open', lambda *a, **kw: (_ for _ in ()).throw(KeyboardInterrupt()))
    assert agf.main(['login', '--hub', origin]) == 130
    with AuthStore(origin).locked() as cache:
        pending = cache.read()['pending']
    assert agf.main(['logout', '--hub', origin]) == 0
    from hub.accounts.cli_grants import CliGrants
    assert CliGrants(app.extensions['accounts']).poll(pending)['state'] == 'revoked'


def test_revocation_and_unknown_logout_preserve_recovery(auth_server, monkeypatch, capsys):
    origin, app = auth_server
    password_login(origin, monkeypatch, capsys)
    with AuthStore(origin).locked() as cache:
        record = cache.read()
    original = ProviderAccountClient.request
    def lost(self, path, body=None, **kw):
        result = original(self, path, body, **kw)
        if path == '/api/accounts/logout':
            raise AccountCliError('transport_unknown')
        return result
    monkeypatch.setattr(ProviderAccountClient, 'request', lost)
    assert agf.main(['logout', '--hub', origin]) == 1
    with AuthStore(origin).locked() as cache:
        assert cache.read() == record
    assert agf.main(['whoami', '--hub', origin]) == 1
    monkeypatch.setattr(ProviderAccountClient, 'request', original)
    assert agf.main(['logout', '--hub', origin]) == 0


def test_cache_origin_isolation_corruption_lock_and_private_mode(tmp_path):
    root = tmp_path.resolve()/'private'
    a, b = AuthStore('https://one.test', root), AuthStore('https://two.test', root)
    token = secrets.token_urlsafe(32)
    with a.locked():
        a.write({'schema':1, 'origin':a.origin, 'token':token})
        with pytest.raises(AccountCliError, match='fleet_login_busy'):
            with AuthStore(a.origin, root).locked():
                pass
    with b.locked():
        assert 'token' not in b.read()
    path = root/a.name
    if os.name != 'nt':
        assert path.stat().st_mode & 0o777 == 0o600
    path.write_text('{"schema":999}', encoding='utf-8')
    with pytest.raises(AccountCliError, match='fleet_auth_store_invalid'):
        with a.locked():
            a.read()
    path.write_bytes(b'x'*4097)
    with pytest.raises(AccountCliError, match='fleet_auth_store_invalid'):
        with a.locked():
            a.read()


def test_cache_rejects_linked_credentials(tmp_path):
    if os.name == 'nt':
        # Windows hardlinks need no developer mode and exercise real NTFS checks.
        root = tmp_path.resolve()/'private'
        a = AuthStore('https://one.test', root)
        with a.locked():
            a.write({'schema':1,'origin':a.origin,'token':secrets.token_urlsafe(32)})
        os.link(root/a.name, tmp_path/'other')
    else:
        root = tmp_path.resolve()/'private'
        root.mkdir(mode=0o700)
        a = AuthStore('https://one.test', root)
        target = tmp_path/'other'
        target.write_text('private', encoding='utf-8')
        (root/a.name).symlink_to(target)
    with pytest.raises(AccountCliError):
        with a.locked():
            a.read()


def test_unsafe_origin_and_args_never_send_credentials(monkeypatch, capsys):
    monkeypatch.setattr(getpass,'getpass',lambda _: pytest.fail('password requested'))
    assert agf.main(['login','--hub','http://evil.test','--method','password']) == 1
    assert agf.main(['login','--password','private']) == 64
    assert 'private' not in capsys.readouterr().err


def test_fleet_cli_browser_approval(auth_server):
    if not os.environ.get('FLEET_PLAYWRIGHT_MODULE'):
        pytest.skip('Set FLEET_PLAYWRIGHT_MODULE for browser acceptance')
    origin, app = auth_server
    secret = secrets.token_urlsafe(32)
    client = ProviderAccountClient(origin)
    flow = client.request('/api/accounts/cli/start', {'device_secret': secret})
    result = subprocess.run(['node', str(ROOT/'tests/fixtures/frontend/cli_login_browser.cjs'), origin, flow['user_code']],
                            capture_output=True, encoding='utf-8', timeout=45)
    assert result.returncode == 0, result.stdout + result.stderr
    assert client.request('/api/accounts/cli/poll', {'device_secret': secret})['state'] == 'authorized'


def test_browser_poll_lost_response_returns_original_session(auth_server, monkeypatch, capsys):
    origin, app = auth_server
    browser = ProviderAccountClient(origin)
    user = browser.request('/api/accounts/login', {'email':EMAIL,'password':PASSWORD})['user']
    def approve(url, **kw):
        with app.extensions['accounts'].connect(write=False) as db:
            code = db.execute('SELECT code FROM cli_auth_grants').fetchone()[0]
        browser.request('/api/accounts/cli/approve', {'user_code':code,'user_id':user['id']})
    monkeypatch.setattr(agf_auth.webbrowser, 'open', approve)
    original, dropped = ProviderAccountClient.request, []
    def lose(self, path, body=None, **kw):
        value = original(self,path,body,**kw)
        if path == '/api/accounts/cli/poll' and not dropped:
            dropped.append(True)
            raise AccountCliError('transport_unknown')
        return value
    monkeypatch.setattr(ProviderAccountClient,'request',lose)
    assert agf.main(['login','--hub',origin,'--json']) == 0
    assert dropped == [True]
    assert len(app.extensions['accounts'].sessions(user['id'],'')) == 2


def test_local_write_failure_keeps_previous_login(tmp_path, monkeypatch):
    cache = AuthStore('https://one.test', tmp_path.resolve()/'private')
    before = {'schema':1,'origin':cache.origin,'token':secrets.token_urlsafe(32)}
    with cache.locked():
        cache.write(before)
        monkeypatch.setattr(os,'replace',lambda *a,**kw: (_ for _ in ()).throw(OSError('disk fault')))
        with pytest.raises(OSError):
            cache.write({**before,'token':secrets.token_urlsafe(32)})
        assert cache.read() == before
    assert not list(cache.root.glob("*.tmp"))


def test_password_login_cache_failure_revokes_unsaved_session(auth_server, monkeypatch, capsys):
    origin, app = auth_server
    password_login(origin, monkeypatch, capsys)
    with AuthStore(origin).reading() as cache:
        before = cache.read()
    monkeypatch.setattr(AuthStore, 'write', lambda *a: (_ for _ in ()).throw(OSError('disk-failure')))
    assert agf.main(['login','--hub',origin,'--method','password','--operator',EMAIL]) == 1
    user = app.extensions['accounts'].identity(before['token'])
    assert user and len(app.extensions['accounts'].sessions(user['id'],'')) == 1
    with AuthStore(origin).reading() as cache:
        assert cache.read() == before


def test_cache_rejects_other_users_read_access(tmp_path):
    cache = AuthStore('https://one.test', tmp_path.resolve()/'private')
    with cache.locked():
        cache.write({'schema':1,'origin':cache.origin,'token':secrets.token_urlsafe(32)})
    path = cache.root/cache.name
    if os.name == 'nt':
        result = subprocess.run(['icacls',str(path),'/grant','*S-1-5-32-545:(R)'],capture_output=True,timeout=10)
        assert result.returncode == 0
    else:
        path.chmod(0o644)
    with pytest.raises(AccountCliError, match='fleet_auth_store_unsafe'):
        with cache.reading():
            cache.read()
