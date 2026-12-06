"""Production assembly of read-only receipts, independently of inbox rollout."""
import hashlib
import sqlite3

import pytest

from hub.bootstrap import create_app
from hub.config import FleetConfig

OWNER = 'owner@example.test'


def config(root, **overrides):
    return FleetConfig.from_root(root, platform_enabled=True, dev_operator=OWNER,
        session_encryption_raw=b'r' * 32, **overrides)


def enabled(root, **overrides):
    return create_app(config(root, workbench_enabled=True, workbench_migrations_enabled=True, **overrides))


def seed(app, actor=OWNER):
    repository = app.extensions['fleet']['platform_repository']
    repository.create_conversation(actor, 'receipt-conv', title='private title', workspace_id=None)
    repository.append_turn(actor, 'receipt-conv', 'receipt-message', 'receipt-run',
        text='private body', client_token='receipt-token', config_snapshot={}, now=1)
    codec = app.extensions['fleet']['services']['workbench'].codec
    return codec.encode_ref(actor, 'platform', 'receipt-conv').id


def path(ref, kind='platform', protocol='platform_turn'):
    digest = hashlib.sha256(b'receipt-token').hexdigest()
    return f'/api/workbench/sessions/{ref}/receipt?kind={kind}&protocol={protocol}&token_digest={digest}'


def test_receipts_disabled_with_workbench_gate(tmp_path):
    app = create_app(config(tmp_path))
    assert app.test_client().get(path('missing')).status_code == 404
    assert 'workbench_receipts' not in app.extensions['fleet']['services']


def test_workbench_receipt_is_production_wired_without_inbox_schema(tmp_path):
    app = enabled(tmp_path, session_repositories_enabled=True)
    ref = seed(app)
    services = app.extensions['fleet']['services']
    assert 'workbench_inbox' not in services
    assert services['sessions'].inbox_authorize(OWNER) is True
    client = app.test_client()
    response = client.get(path(ref))
    assert response.status_code == 200, response.json
    assert response.json['state'] == 'confirmed'
    assert response.json['proof']['digest'] == hashlib.sha256(b'private body').hexdigest()
    assert response.headers['Cache-Control'] == 'no-store'
    assert 'private' not in str(response.json)
    with sqlite3.connect(app.extensions['fleet']['config'].session_db) as connection:
        assert not connection.execute("SELECT 1 FROM sqlite_master WHERE name='session_workbench_inbox_meta'").fetchone()
    assert client.post(path(ref), json={}).status_code == 405


@pytest.mark.parametrize('extra', ['&extra=1', '&kind=platform', '&token_digest=x'])
def test_receipt_transport_rejects_duplicate_and_unknown_query_before_io(tmp_path, monkeypatch, extra):
    app = enabled(tmp_path)
    service = app.extensions['fleet']['services']['workbench_receipts']
    monkeypatch.setattr(service, 'get', lambda *a, **kw: pytest.fail('IO before strict query'))
    response = app.test_client().get(path('invalid') + extra)
    assert response.status_code == 400 and response.headers['Cache-Control'] == 'no-store'


def test_ordinary_account_can_only_recover_its_platform_receipts(tmp_path):
    app = enabled(tmp_path, accounts={'enabled': True, 'origin': 'http://localhost', 'registration': 'open'})
    accounts, messages = app.extensions['accounts'], []
    accounts.issue_code('user@example.test', 'register', 'open', lambda *args: messages.append(args))
    accounts.complete_code('user@example.test', 'register', messages[-1][2], 'test-password-123!', registration='open')
    token, user = accounts.login('user@example.test', 'test-password-123!')
    ref = seed(app, user['id'])
    client = app.test_client()
    client.set_cookie('fleet_session', token)
    assert client.get(path(ref)).status_code == 200
    assert client.get(path(ref, 'native', 'native_message')).status_code == 403
    assert client.get(path(ref), headers={'Cf-Access-Authenticated-User-Email': OWNER}).status_code == 200
    with accounts.connect() as connection:
        connection.execute('UPDATE users SET active=0 WHERE id=?', (user['id'],))
    assert client.get(path(ref)).status_code == 401
