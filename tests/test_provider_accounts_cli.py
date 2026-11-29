"""User-initiated CLI over real account-authenticated Hub HTTP and SQLite.

Only native node reports are scripted. No vendor executable or OAuth is used.
"""
from contextlib import closing
import getpass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
from threading import Thread
import time

import pytest
from werkzeug.serving import make_server

from fleet_core.control import generate_ed25519_keypair
from hub.bootstrap import create_app
from support.hub_env import HubStores
from tests.test_provider_accounts import AUTH_URL
from tools import provider_accounts_cli as cli

ROOT = Path(__file__).resolve().parents[1]
PASSWORD = 'fixture-fleet-password-123!'
CODE = 'fixture-private-google-code'
EMAIL = 'admin@example.test'


@pytest.fixture
def live(tmp_path):
    if os.name == 'nt':
        pytest.skip('Real Hub signed store is POSIX; CLI validation tests run on Windows')
    stores = HubStores(tmp_path)
    private, _ = generate_ed25519_keypair()
    app = create_app(stores.config(supervisor_enabled=True, supervisor_signing_raw=private,
        session_encryption_raw=b'k' * 32, accounts={'enabled': True, 'origin': 'http://127.0.0.1'}))
    app.extensions['accounts'].bootstrap_admin(EMAIL, PASSWORD)
    services = app.extensions['fleet']['services']
    services['observe'].ingest({'machine': 'fixture-mac', 'reachable': True, 'agents': {
        'agy': {'installed': True, 'provider_accounts': {'schema_version': 1}}}})
    seen, wires = [], []
    behavior = {'settle': True, 'fail': False, 'revoke': False}

    @app.after_request
    def node_peer(response):
        from flask import request
        seen.append((request.method, request.path, dict(request.headers)))
        if response.status_code in (200, 201, 202) and request.method == 'POST' and '/provider-accounts' in request.path:
            if behavior['settle']:
                for wire in services['supervisor'].poll('fixture-mac'):
                    wires.append(wire)
                    payload = wire['payload']
                    state = {'create': 'signed_out', 'login': 'waiting', 'submit_login': 'ready',
                             'cancel_login': 'signed_out'}[payload['operation']]
                    data = {'command_id': wire['command_id'], 'account_id': payload['account_id'],
                            'revision': payload['revision'], 'state': 'failed' if behavior['fail'] else state}
                    if state == 'waiting' and not behavior['fail']:
                        data.update(authorization_url=AUTH_URL, expires_at=time.time() + 290)
                    services['provider_accounts'].report('fixture-mac', data)
                    services['supervisor'].receipt(wire['command_id'], 'succeeded', 'applied')
            if behavior['revoke']:
                # Current identity must still be required after accepting a write.
                from flask import g
                app.extensions['accounts'].revoke(g.account['id'])
        return response

    server = make_server('127.0.0.1', 0, app, threaded=True)
    origin = f'http://127.0.0.1:{server.server_port}'
    app.config['ACCOUNT_ORIGIN'] = origin
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield origin, app, services, seen, wires, behavior
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def invoke(live, monkeypatch, action, *, secrets=(PASSWORD,), token=None):
    values = iter(secrets)
    monkeypatch.setattr(getpass, 'getpass', lambda *a, **kw: next(values))
    main = runpy.run_path(str(ROOT / 'tools/fleet-client.py'))['main']
    args = ['provider-accounts', '--hub', live[0], '--operator', EMAIL, *action]
    if token:
        args += ['--client-token', token]
    return main(args)


def create(live, monkeypatch, capsys):
    assert invoke(live, monkeypatch, ['create', '--machine', 'fixture-mac', '--name', 'Google second'], token='create-01') == 0
    capsys.readouterr()
    return live[4][-1]['payload']['account_id']


def test_cli_create_is_signed_out_and_read_commands_never_login(live, monkeypatch, capsys):
    aid = create(live, monkeypatch, capsys)
    assert invoke(live, monkeypatch, ['list', '--machine', 'fixture-mac']) == 0
    assert invoke(live, monkeypatch, ['show', '--account', aid]) == 0
    text = capsys.readouterr().out
    assert aid in text and 'signed_out' in text
    assert [w['payload']['operation'] for w in live[4]] == ['create']
    assert live[3][-1][1] == '/api/accounts/logout'
    for _, _, headers in live[3]:
        assert headers.get('Origin') == live[0]
        assert not any(k in headers for k in ('X-Runner-Credential', 'X-Supervisor-Credential', 'X-Agent-Fleet-Token'))


def test_explicit_login_submits_original_flow_then_waits_ready(live, monkeypatch, capsys):
    aid = create(live, monkeypatch, capsys)
    assert invoke(live, monkeypatch, ['login', '--account', aid], secrets=(PASSWORD, CODE), token='login-01') == 0
    output = capsys.readouterr()
    assert AUTH_URL in output.out and 'ready' in output.out
    assert 'login-01' in output.err
    assert PASSWORD not in output.out + output.err and CODE not in output.out + output.err
    assert [w['payload']['operation'] for w in live[4]] == ['create', 'login', 'submit_login']
    repository = live[2]['provider_accounts'].repository
    with closing(repository._connect()) as conn:
        row = conn.execute("SELECT login_command_id,secret FROM provider_account_operations WHERE operation='submit_login'").fetchone()
        assert row['login_command_id'] == live[4][1]['command_id']
        assert row['secret'] is None


def test_lost_create_response_replays_same_token_one_command(live, monkeypatch, capsys):
    original = cli.ProviderAccountClient.request
    dropped = []

    def lose(self, path, body=None, **kwargs):
        result = original(self, path, body, **kwargs)
        if body and body.get('client_token') == 'lost-create' and not dropped:
            dropped.append(True)
            raise cli.AccountCliError('transport_unknown')
        return result

    monkeypatch.setattr(cli.ProviderAccountClient, 'request', lose)
    assert invoke(live, monkeypatch, ['create', '--machine', 'fixture-mac', '--name', 'Second'], token='lost-create') == 1
    assert 'lost-create' in capsys.readouterr().err
    assert invoke(live, monkeypatch, ['create', '--machine', 'fixture-mac', '--name', 'Second'], token='lost-create') == 0
    assert len(live[4]) == 1
    assert 'created' in capsys.readouterr().out


def test_ready_login_replay_does_not_start_or_prompt_again(live, monkeypatch, capsys):
    aid = create(live, monkeypatch, capsys)
    assert invoke(live, monkeypatch, ['login', '--account', aid], secrets=(PASSWORD, CODE), token='login-01') == 0
    capsys.readouterr()
    assert invoke(live, monkeypatch, ['login', '--account', aid], token='login-01') == 0
    assert len(live[4]) == 3


@pytest.mark.parametrize('lost_operation', ['login', 'submit_login'])
def test_lost_login_or_submission_response_recovers_without_new_flow(live, monkeypatch, capsys, lost_operation):
    aid = create(live, monkeypatch, capsys)
    original = cli.ProviderAccountClient.request
    dropped = []

    def lose(self, path, body=None, **kwargs):
        result = original(self, path, body, **kwargs)
        if body and body.get('operation') == lost_operation and not dropped:
            dropped.append(True)
            raise cli.AccountCliError('transport_unknown')
        return result

    monkeypatch.setattr(cli.ProviderAccountClient, 'request', lose)
    assert invoke(live, monkeypatch, ['login', '--account', aid], secrets=(PASSWORD, CODE), token='recover-01') == 1
    output = capsys.readouterr()
    assert 'recover-01' in output.err and CODE not in output.out + output.err
    # If submit reached the node, replay observes ready without requesting the code.
    values = (PASSWORD, CODE) if lost_operation == 'login' else (PASSWORD,)
    assert invoke(live, monkeypatch, ['login', '--account', aid], secrets=values, token='recover-01') == 0
    assert [w['payload']['operation'] for w in live[4]] == ['create', 'login', 'submit_login']


def test_conflicting_create_token_is_bounded_without_original_account(live, monkeypatch, capsys):
    aid = create(live, monkeypatch, capsys)
    assert invoke(live, monkeypatch, ['create', '--machine', 'fixture-mac', '--name', 'Changed'], token='create-01') == 1
    output = capsys.readouterr()
    assert 'http_409' in output.err and aid not in output.out + output.err
    assert len(live[4]) == 1


def test_cancel_is_explicit_and_requires_original_flow(live, monkeypatch, capsys):
    aid = create(live, monkeypatch, capsys)

    def interrupt(prompt):
        if 'Fleet' in prompt:
            return PASSWORD
        raise KeyboardInterrupt

    monkeypatch.setattr(getpass, 'getpass', interrupt)
    main = runpy.run_path(str(ROOT / 'tools/fleet-client.py'))['main']
    assert main(['provider-accounts', '--hub', live[0], '--operator', EMAIL,
                 'login', '--account', aid, '--client-token', 'interrupt-01']) == 130
    assert [w['payload']['operation'] for w in live[4]] == ['create', 'login']
    cid = live[4][-1]['command_id']
    assert invoke(live, monkeypatch, ['cancel-login', '--account', aid, '--login-command-id', cid], token='cancel-01') == 0
    assert live[4][-1]['payload']['operation'] == 'cancel_login'
    assert live[3][-1][1] == '/api/accounts/logout'


def test_failed_node_receipt_does_not_claim_ready(live, monkeypatch, capsys):
    aid = create(live, monkeypatch, capsys)
    live[5]['fail'] = True
    assert invoke(live, monkeypatch, ['login', '--account', aid], token='fail-01') == 1
    out = capsys.readouterr()
    assert 'provider_login_failed' in out.err
    assert 'ready' not in out.out


def test_revoked_session_stops_before_google_response(live, monkeypatch, capsys):
    aid = create(live, monkeypatch, capsys)
    live[5]['revoke'] = True
    assert invoke(live, monkeypatch, ['login', '--account', aid], token='revoked-01') == 1
    assert [w['payload']['operation'] for w in live[4]] == ['create', 'login']
    assert 'http_401' in capsys.readouterr().err


@pytest.mark.parametrize('origin', ['http://fleet.example.test', 'https://x.test/path', 'https://u:p@x.test',
                                 'https://x.test?token=private', 'https://x.test#private', 'https://x.test:bad'])
def test_invalid_origin_rejected_before_password_or_http(origin):
    with pytest.raises(cli.AccountCliError, match='invalid_hub_origin'):
        cli.ProviderAccountClient(origin)


def test_no_terminal_never_falls_back_to_echo(monkeypatch):
    import warnings

    def fallback(*a, **kw):
        warnings.warn('fixture', getpass.GetPassWarning)
        pytest.fail('must stop before reading an echoed secret')

    monkeypatch.setattr(getpass, 'getpass', fallback)
    with pytest.raises(cli.AccountCliError, match='private_terminal_required'):
        cli.private_input('Fixture: ')


def test_wait_rejects_replaced_flow_and_expired_or_hostile_url(monkeypatch):
    aid, cid = 'pa_' + 'a' * 32, 'cmd_' + 'b' * 32

    class ReadOnlyClient:
        row = {'account_id': aid, 'state': 'waiting', 'login_command_id': cid,
               'expires_at': time.time() - 1, 'authorization_url': AUTH_URL}

        def request(self, *a, **kw):
            return {'account': self.row}

    client = ReadOnlyClient()
    with pytest.raises(cli.AccountCliError, match='provider_login_expired_or_invalid'):
        cli._wait(client, aid, cid, time.monotonic() + 2, allow_waiting=True)
    client.row = {**client.row, 'expires_at': time.time() + 290, 'authorization_url': 'https://evil.test/'}
    with pytest.raises(cli.AccountCliError, match='provider_login_expired_or_invalid'):
        cli._wait(client, aid, cid, time.monotonic() + 2, allow_waiting=True)
    client.row = {**client.row, 'login_command_id': 'cmd_' + 'c' * 32}
    with pytest.raises(cli.AccountCliError, match='provider_login_replaced'):
        cli._wait(client, aid, cid, time.monotonic() + 2, allow_waiting=True)


def test_pending_login_wait_is_bounded_and_does_not_reissue_write():
    aid, cid = 'pa_' + 'a' * 32, 'cmd_' + 'b' * 32
    calls = []

    class Client:
        def request(self, path, body=None, **kwargs):
            calls.append((path, body))
            return {'account': {'account_id': aid, 'login_command_id': cid, 'state': 'starting'}}

    with pytest.raises(cli.AccountCliError, match='provider_wait_timeout'):
        cli._wait(Client(), aid, cid, time.monotonic(), allow_waiting=True)
    assert len(calls) == 1 and calls[0][1] is None


@pytest.mark.parametrize(('status', 'body', 'error'), [
    (503, ('upstream private ' + CODE).encode(), 'http_503'),
    (200, b'x' * (128 * 1024 + 1), 'response_too_large'),
    (200, b'not-json', 'invalid_response'),
    (200, b'[]', 'invalid_response'),
    (200, b'{"ok":false}', 'invalid_response'),
], ids=['http-error', 'oversized-body', 'invalid-json', 'non-object', 'unsuccessful-body'])
def test_bounded_http_errors_do_not_include_upstream_secret(status, body, error):
    class Peer(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(status)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), Peer)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        client = cli.ProviderAccountClient(f'http://127.0.0.1:{server.server_port}')
        with pytest.raises(cli.AccountCliError) as caught:
            client.request('/api/machines/fixture-mac/provider-accounts')
        assert str(caught.value) == error
        assert CODE not in str(caught.value)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_client_memory_session_roundtrip_on_all_platforms():
    requests = []

    class Peer(BaseHTTPRequestHandler):
        def do_POST(self):
            value = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            requests.append((self.path, value, self.headers.get('Cookie')))
            self.send_response(200)
            if self.path == '/api/accounts/login':
                self.send_header('Set-Cookie', 'fleet_session=fixture-session; HttpOnly; Path=/')
                body = {'authenticated': True, 'user': {'role': 'admin'}}
            else:
                body = {'ok': True, 'accounts': []}
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

        def log_message(self, *a):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), Peer)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        client = cli.ProviderAccountClient(f'http://127.0.0.1:{server.server_port}')
        client.authenticate(EMAIL, PASSWORD)
        assert client.cookie == 'fleet_session=fixture-session'
        client.close()
        assert client.cookie is None
        assert requests == [('/api/accounts/login', {'email': EMAIL, 'password': PASSWORD}, None),
                            ('/api/accounts/logout', {}, 'fleet_session=fixture-session')]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_cli_help_is_inert_from_unrelated_working_directory(tmp_path):
    result = subprocess.run([sys.executable, str(ROOT/'tools/fleet-client.py'), 'provider-accounts', '--help'],
                            cwd=tmp_path, capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    assert all(action in result.stdout for action in ('create', 'list', 'show', 'login', 'cancel-login'))
    assert 'Password' not in result.stdout


def test_redirect_never_receives_credentials_and_error_does_not_echo(live):
    from flask import redirect
    # Add a redirect-only second app; the real client must not follow it.
    from flask import Flask
    app = Flask(__name__)

    @app.post('/api/accounts/login')
    def redirect_login():
        return redirect(live[0] + '/api/accounts/login', code=307)

    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        client = cli.ProviderAccountClient(f'http://127.0.0.1:{server.server_port}')
        with pytest.raises(cli.AccountCliError, match='http_307'):
            client.authenticate(EMAIL, PASSWORD)
        assert not live[3]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
