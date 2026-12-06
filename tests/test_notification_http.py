"""Owner-scoped notification HTTP with durable CAS and lost-response lookup."""
import base64

import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from hub.bootstrap import create_app
from hub.config import FleetConfig

OWNER = 'notification-owner@example.test'
DEVICE = 'nd_' + '1' * 32
BASE = '/api/workbench/notification-'


def enabled(root, **overrides):
    options = dict(platform_enabled=True, dev_operator=OWNER, session_encryption_raw=b'i' * 32,
        workbench_inbox_enabled=True, workbench_inbox_migrations_enabled=True,
        workbench_notifications_enabled=True, workbench_notifications_migrations_enabled=True,
        workbench_notifications_allowed_origins=('https://push.example.test',))
    options.update(overrides)
    return create_app(FleetConfig.from_root(root, **options))


def owner_client(app, owner=OWNER):
    client = app.test_client()
    client.environ_base['HTTP_X_EXPECTED_OPERATOR'] = owner
    return client


def subscription():
    point = ec.derive_private_key(1, ec.SECP256R1()).public_key().public_bytes(
        Encoding.X962, PublicFormat.UncompressedPoint)
    encode = lambda value: base64.urlsafe_b64encode(value).decode('ascii').rstrip('=')
    return {'endpoint': 'https://push.example.test/PRIVATE-ENDPOINT',
        'keys': {'p256dh': encode(point), 'auth': encode(b'a' * 16)}}


def binding(token='bind', revision=None):
    return {'client_token': token, 'expected_revision': revision, 'subscription': subscription()}


def preferences(client):
    return {key: value for key, value in client.get(BASE + 'preferences').json.items()
        if key not in ('owner_id', 'revision')}


def test_cas_replay_lookup_and_metadata_only_round_trip(tmp_path):
    client = owner_client(enabled(tmp_path))
    capabilities = client.get(BASE + 'capabilities')
    assert capabilities.status_code == 200
    assert capabilities.json == {'enabled': True, 'dispatch_enabled': False, 'public_key': None}
    bound = client.post(BASE + 'devices/' + DEVICE + '/bind', json=binding())
    assert bound.status_code == 200 and bound.json['device']['revision'] == '1'
    assert client.post(BASE + 'devices/' + DEVICE + '/bind', json=binding()).json['replayed'] is True
    receipt = client.get(BASE + 'operations', query_string={'client_token': 'bind'})
    assert receipt.status_code == 200 and receipt.json['device'] == bound.json['device']
    assert client.post(BASE + 'devices/' + DEVICE + '/bind', json=binding('new', '0')).status_code == 409
    saved = client.post(BASE + 'preferences', json={'client_token': 'prefs', 'expected_revision': '0',
        'preferences': preferences(client) | {'enabled': True}})
    assert saved.status_code == 200 and saved.json['preferences']['revision'] == '1'
    assert client.post(BASE + 'preferences', json={'client_token': 'stale', 'expected_revision': '0',
        'preferences': preferences(client)}).status_code == 409
    revoked = client.post(BASE + 'devices/' + DEVICE + '/revoke',
        json={'client_token': 'revoke', 'expected_revision': '1'})
    assert revoked.status_code == 200 and revoked.json['device']['enabled'] is False
    for response in (bound, saved, revoked, receipt, client.get(BASE + 'devices')):
        assert response.headers['Cache-Control'] == 'no-store'
        assert all(secret not in response.get_data(as_text=True) for secret in (
            'PRIVATE-ENDPOINT', subscription()['keys']['auth'], subscription()['keys']['p256dh']))


@pytest.mark.parametrize('suffix', ['capabilities', 'preferences', 'devices', 'operations'])
@pytest.mark.parametrize('query', ['owner_id=foreign', 'extra=1', 'client_token=a&client_token=b'])
def test_query_extras_duplicates_fail_before_service(tmp_path, monkeypatch, suffix, query):
    app = enabled(tmp_path)
    service = app.extensions['fleet']['services']['notifications']
    monkeypatch.setattr(service, '_actor', lambda *_: pytest.fail('service accessed'))
    response = owner_client(app).get(BASE + suffix + '?' + query)
    assert response.status_code == 400


@pytest.mark.parametrize('body', [
    '{}', '[]', 'null', '{"client_token":"a","client_token":"b"}',
    '{"client_token":"a","expected_revision":null,"subscription":{"keys":{"auth":"a","auth":"b"}}}',
    '{"client_token":NaN}', '{"owner_id":"foreign"}', '\ufeff{}',
    '[' * 140 + '0' + ']' * 140,
])
def test_strict_json_shape_and_duplicates(tmp_path, body):
    response = owner_client(enabled(tmp_path)).post(BASE + 'devices/' + DEVICE + '/bind',
        data=body.encode('utf-8'), content_type='application/json')
    assert response.status_code == 400 and response.headers['Cache-Control'] == 'no-store'


def test_content_type_and_body_limit(tmp_path):
    client = owner_client(enabled(tmp_path))
    path = BASE + 'devices/' + DEVICE + '/bind'
    assert client.post(path, data='{}', content_type='text/plain').status_code == 415
    assert client.post(path, data=' ' * 32769, content_type='application/json').status_code == 413


@pytest.mark.parametrize('changes', [{'enabled': 1}, {'preview': 'false'}, {'timezone': 'PRIVATE/invalid'},
    {'notice_classes': ['unknown']}, {'muted_sources': ['raw-source']}, {'owner_id': 'foreign'}])
def test_invalid_preferences_are_client_errors(tmp_path, changes):
    client = owner_client(enabled(tmp_path))
    response = client.post(BASE + 'preferences', json={'client_token': 'prefs', 'expected_revision': '0',
        'preferences': preferences(client) | changes})
    assert response.status_code == 400


@pytest.mark.parametrize('header', ['X-Agent-Fleet-Token', 'X-Runner-Credential',
    'X-Supervisor-Credential', 'X-Platform-Node-Credential'])
def test_machine_credentials_never_become_operator_even_with_cf_header(tmp_path, header):
    client = owner_client(enabled(tmp_path))
    response = client.get(BASE + 'devices', headers={header: 'fixture', 'Cf-Access-Authenticated-User-Email': OWNER})
    assert response.status_code == 401


def test_cross_owner_binding_receipt_and_write_origin(tmp_path):
    client = owner_client(enabled(tmp_path))
    assert client.post(BASE + 'devices/' + DEVICE + '/bind', json=binding()).status_code == 200
    headers = {'Cf-Access-Authenticated-User-Email': 'other@example.test', 'X-Expected-Operator': 'other@example.test'}
    assert client.get(BASE + 'devices', headers=headers).json == {'devices': []}
    assert client.get(BASE + 'operations', query_string={'client_token': 'bind'}, headers=headers).status_code == 404
    assert client.post(BASE + 'devices/' + DEVICE + '/revoke',
        json={'client_token': 'foreign', 'expected_revision': '1'}, headers=headers).status_code == 404
    assert client.post(BASE + 'devices/' + DEVICE + '/bind', json=binding('cross'),
        headers={'Origin': 'https://evil.example.test'}).status_code == 403


def test_ordinary_account_uses_original_inbox_authority_and_rechecks_active(tmp_path):
    app = enabled(tmp_path, accounts={'enabled': True, 'origin': 'http://localhost', 'registration': 'open'})
    store = app.extensions['accounts']
    messages = []
    store.issue_code('user@example.test', 'register', 'open', lambda *args: messages.append(args))
    store.complete_code('user@example.test', 'register', messages[-1][2], 'fixture-password-123!', registration='open')
    token, user = store.login('user@example.test', 'fixture-password-123!')
    client = owner_client(app)
    client.set_cookie('fleet_session', token)
    client.environ_base['HTTP_X_EXPECTED_OPERATOR'] = user['id']
    assert client.get(BASE + 'capabilities').status_code == 200
    path = BASE + 'devices/' + DEVICE + '/bind'
    assert client.post(path, json=binding()).status_code == 403
    assert client.post(path, json=binding(), headers={'Origin': 'http://localhost'}).status_code == 200
    assert client.get(BASE + 'operations', query_string={'client_token': 'bind'}).status_code == 200
    with store.connect() as db:
        db.execute('UPDATE users SET active=0 WHERE id=?', (user['id'],))
    assert client.get(BASE + 'devices').status_code == 401


def test_lookup_supports_original_opaque_token_and_is_read_only(tmp_path):
    client = owner_client(enabled(tmp_path))
    token = '操作 / token?%'
    bound = client.post(BASE + 'devices/' + DEVICE + '/bind', json=binding(token))
    assert bound.status_code == 200
    assert client.get(BASE + 'operations', query_string={'client_token': token}).json['device'] == bound.json['device']
    assert client.get(BASE + 'operations', query_string={'client_token': 'absent'}).status_code == 404
    assert client.get(BASE + 'devices').json['devices'][0]['revision'] == '1'


def test_get_routes_do_not_implicitly_bind_or_save(tmp_path):
    app = enabled(tmp_path)
    client = owner_client(app)
    before = client.get(BASE + 'preferences').json
    for suffix in ('capabilities', 'devices', 'preferences'):
        assert client.get(BASE + suffix).status_code == 200
    assert client.get(BASE + 'devices').json == {'devices': []}
    assert client.get(BASE + 'preferences').json == before


def test_capabilities_rechecks_original_actor_and_405_is_private(tmp_path, monkeypatch):
    from hub.domain.notifications import NotificationError
    app = enabled(tmp_path)
    service = app.extensions['fleet']['services']['notifications']
    monkeypatch.setattr(service, '_actor', lambda *_: (_ for _ in ()).throw(
        NotificationError('notification_forbidden', 403)))
    response = owner_client(app).get(BASE + 'capabilities')
    assert response.status_code == 403 and response.headers['Cache-Control'] == 'no-store'
    response = app.test_client().delete(BASE + 'capabilities')
    assert response.status_code == 405 and response.headers['Cache-Control'] == 'no-store'
