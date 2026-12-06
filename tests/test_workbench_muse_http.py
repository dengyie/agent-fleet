"""Strict W5 HTTP transport and exact ordinary-account method boundaries."""
import hashlib
import io

from flask import jsonify
import pytest

from hub.application.errors import ApplicationError
from hub.domain.workbench import WorkbenchError
from hub.integrations.muse.client import MuseError
from tests.test_workbench_muse_composition import OWNER, PREFIX, config, enabled, seed_private
from hub.bootstrap import create_app


@pytest.fixture
def app(tmp_path):
    return enabled(tmp_path)


def catalog_item(app, owner=OWNER):
    service = app.extensions['fleet']['services']['workbench_muse']
    account_ref = service.codec.encode_muse_account(owner, 'a', '1')
    repository = service.repository
    claim = repository.claim_refresh(owner, 'a', '1', 'seed-' + hashlib.sha256(owner.encode()).hexdigest(), 'a' * 64)
    repository.complete_refresh(owner, 'a', '1', 'seed-' + hashlib.sha256(owner.encode()).hexdigest(), 'a' * 64, claim['generation'], {
        'items': [{'upstream_session_id': 'private-native-session', 'display_name': 'Public title',
                   'activity_at': None, 'activity_state': 'unknown'}], 'complete': False,
        'source_status': 'partial', 'warning_codes': ['upstream_pagination_unverified'],
        'observed_at': '2026-12-02T00:00:00Z'})
    # Fixture construction does not assume the actor is active in AccountStore;
    # the HTTP/service assertions below test that authorization boundary.
    row = repository.page(owner, 'a', '1', limit=1)['items'][0]
    return account_ref, service.codec.encode_ref(owner, 'muse', row['binding_id']).id


def test_local_accounts_catalog_and_open_read_no_credentials_no_upstream(app, monkeypatch):
    account_ref, ref = catalog_item(app)
    muse = app.extensions['fleet']['services']['muse']
    for name in ('_connect', 'account', 'list_accounts', 'audit', 'claim', 'finish', 'account_lease'):
        monkeypatch.setattr(muse.repository, name, lambda *a, **k: pytest.fail('local GET used source authority'))
    monkeypatch.setattr(muse, '_client', lambda *a, **k: pytest.fail('GET called upstream'))
    client = app.test_client()
    for path in ('/capabilities', '/accounts', '/catalog?account_ref=' + account_ref,
                 '/sessions/' + ref + '/open'):
        response = client.get(PREFIX + path)
        assert response.status_code == 200 and response.headers['Cache-Control'] == 'no-store'
        assert not any(value in response.get_data(as_text=True) for value in ('private-native-session', 'fixture-secret', OWNER))
    page = client.get(PREFIX + '/catalog', query_string={'account_ref': account_ref}).json
    assert page['items'][0]['ref']['id'] == ref
    assert page['source_status'] == 'partial'


@pytest.mark.parametrize('suffix', [
    '/capabilities?x=1', '/accounts?account_id=a', '/catalog', '/catalog?account_ref=one&account_ref=two',
    '/catalog?account_ref=one&limit=0', '/catalog?account_ref=one&limit=51', '/catalog?account_ref=one&limit=01',
    '/catalog?account_ref=one&limit=true', '/catalog?account_ref=one&limit=1&limit=2',
    '/catalog?account_ref=one&cursor=a&cursor=b', '/sessions/wb1_test/open?x=1',
    '/catalog?account_ref=' + 'a' * 2049,
    '/sessions/wb1_test/history?before=10', '/sessions/wb1_test/history?cursor=a&cursor=b',
    '/sessions/wb1_test/approvals?account_id=a', '/sessions/wb1_test/receipt?protocol=muse_send_v1',
])
def test_unknown_duplicate_or_invalid_query_never_calls_service(app, monkeypatch, suffix):
    service = app.extensions['fleet']['services']['workbench_muse']
    for name in ('capabilities', 'accounts', 'catalog', 'open', 'history', 'approvals', 'receipt'):
        monkeypatch.setattr(service, name, lambda *a, **k: pytest.fail('service called before query validation'))
    response = app.test_client().get(PREFIX + suffix)
    assert response.status_code == 400 and response.headers['Cache-Control'] == 'no-store'


@pytest.mark.parametrize('suffix', ['/capabilities', '/accounts', '/catalog?account_ref=a', '/sessions/a/open',
                                    '/sessions/a/history', '/sessions/a/approvals', '/sessions/a/receipt'])
def test_get_bodies_rejected_without_dispatch(app, suffix):
    response = app.test_client().get(PREFIX + suffix, data=b'{}', content_type='application/json')
    assert response.status_code == 400 and response.headers['Cache-Control'] == 'no-store'


@pytest.mark.parametrize('body,status', [
    (b'{"schema_version":1,"schema_version":1,"request_id":"r","text":"x"}', 400),
    (b'{"schema_version":1,"request_id":"r","text":NaN}', 400),
    (b'{"schema_version":1,"request_id":"r","text":1e999}', 400),
    (b'{"schema_version":1,"nested":{"same":1,"same":2}}', 400),
    (b'[]', 400), (b'{', 400), (b'\xff', 400), (b'{}' + b' ' * (40 * 1024), 413),
])
def test_json_is_bounded_utf8_strict_and_rejects_duplicate_keys(app, monkeypatch, body, status):
    service = app.extensions['fleet']['services']['workbench_muse']
    monkeypatch.setattr(service, 'mutate', lambda *a, **k: pytest.fail('malformed JSON reached service'))
    response = app.test_client().post(PREFIX + '/sessions/ref/messages', data=body,
        content_type='application/json', headers={'Origin': 'http://localhost'})
    assert response.status_code == status and response.headers['Cache-Control'] == 'no-store'


def test_mutation_origin_and_media_type_apply_in_non_account_mode(app):
    client = app.test_client()
    assert client.post(PREFIX + '/sessions/ref/messages', json={}).status_code == 403
    assert client.post(PREFIX + '/sessions/ref/messages', json={}, headers={'Origin': 'http://evil.test'}).status_code == 403
    assert client.post(PREFIX + '/sessions/ref/messages', data='{}', headers={'Origin': 'http://localhost'}).status_code == 415


def test_unknown_length_stream_is_bounded_before_json_or_service_dispatch(app, monkeypatch):
    monkeypatch.setattr(app.extensions['fleet']['services']['workbench_muse'], 'mutate',
                        lambda *args: pytest.fail('oversized stream reached source'))
    stream = io.BytesIO(b'{}' + b' ' * (40 * 1024 + 100))
    response = app.test_client().post(PREFIX + '/sessions/ref/messages',
        environ_overrides={'wsgi.input': stream, 'wsgi.input_terminated': True, 'CONTENT_LENGTH': ''},
        content_type='application/json', headers={'Origin': 'http://localhost'})
    assert response.status_code == 413 and response.headers['Cache-Control'] == 'no-store'
    assert stream.tell() <= 40 * 1024 + 1


def test_get_unknown_length_or_transfer_encoded_body_is_rejected(app, monkeypatch):
    monkeypatch.setattr(app.extensions['fleet']['services']['workbench_muse'], 'accounts',
                        lambda *args: pytest.fail('GET body reached source'))
    client = app.test_client()
    stream = io.BytesIO(b'{}' + b' ' * 1000)
    response = client.get(PREFIX + '/accounts', environ_overrides={
        'wsgi.input': stream, 'wsgi.input_terminated': True, 'CONTENT_LENGTH': ''})
    assert response.status_code == 400 and stream.tell() == 1
    assert client.get(PREFIX + '/accounts', headers={'Transfer-Encoding': 'chunked'}).status_code == 400


@pytest.mark.parametrize('path', ['/catalog/refresh', '/sessions/ref/messages', '/sessions/ref/cancel', '/sessions/ref/decisions'])
def test_mutations_reject_query_before_source_dispatch(app, monkeypatch, path):
    service = app.extensions['fleet']['services']['workbench_muse']
    for name in ('mutate', 'refresh'):
        monkeypatch.setattr(service, name, lambda *args: pytest.fail('POST query reached source'))
    response = app.test_client().post(PREFIX + path + '?account_id=a', json={}, headers={'Origin': 'http://localhost'})
    assert response.status_code == 400 and response.headers['Cache-Control'] == 'no-store'


@pytest.mark.parametrize('failure', [
    WorkbenchError('invalid_reference', 400),
    MuseError('upstream_unavailable', 'private-native-session fixture-secret /private/muse.db', 503),
    ApplicationError('operation_conflict', 'private-native-session', 409),
])
def test_service_errors_keep_bounded_empty_detail(app, monkeypatch, failure):
    def fail_read(*args):
        raise failure
    monkeypatch.setattr(app.extensions['fleet']['services']['workbench_muse'], 'accounts', fail_read)
    response = app.test_client().get(PREFIX + '/accounts')
    assert response.status_code == failure.status and response.json['error'] == failure.code
    assert response.json['detail'] == '' and response.headers['Cache-Control'] == 'no-store'


def test_unexpected_source_exception_keeps_bounded_error_and_no_store(app, monkeypatch):
    def fail_read(*args):
        raise RuntimeError('fixture-secret /private/muse.db')
    monkeypatch.setattr(app.extensions['fleet']['services']['workbench_muse'], 'accounts', fail_read)
    response = app.test_client().get(PREFIX + '/accounts')
    assert response.status_code == 500 and response.headers['Cache-Control'] == 'no-store'
    assert 'fixture-secret' not in response.get_data(as_text=True)


def test_mutation_route_protocol_mapping_preserves_exact_message_body(app, monkeypatch):
    service = app.extensions['fleet']['services']['workbench_muse']
    calls = []
    monkeypatch.setattr(service, 'mutate', lambda *args: calls.append(args) or {'schema_version': 1})
    client = app.test_client()
    for path, protocol, body in [('messages', 'muse_send_v1', {'text': ' 继续🌲\n'}),
        ('cancel', 'muse_cancel_v1', {}), ('decisions', 'muse_decision_v1', {'approval_ref': 'opaque', 'decision': 'deny'})]:
        raw = {'schema_version': 1, 'request_id': 'req-1', **body}
        response = client.post(PREFIX + '/sessions/opaque/' + path, json=raw, headers={'Origin': 'http://localhost'})
        assert response.status_code == 200
        assert calls[-1] == (OWNER, 'opaque', protocol, raw)


def test_refresh_history_approvals_and_receipt_dispatch_to_exact_service_methods(app, monkeypatch):
    service = app.extensions['fleet']['services']['workbench_muse']
    calls = []
    for name in ('refresh', 'history', 'approvals', 'receipt'):
        def invoke(*args, _name=name, **kwargs):
            calls.append((_name, args, kwargs))
            return {'schema_version': 1}
        monkeypatch.setattr(service, name, invoke)
    client = app.test_client()
    raw = {'schema_version': 1, 'account_ref': 'opaque-account', 'request_id': 'refresh-1'}
    assert client.post(PREFIX + '/catalog/refresh', json=raw, headers={'Origin': 'http://localhost'}).status_code == 200
    assert calls[-1] == ('refresh', (OWNER, raw), {})
    assert client.get(PREFIX + '/sessions/opaque/history?cursor=cursor').status_code == 200
    assert calls[-1] == ('history', (OWNER, 'opaque'), {'cursor': 'cursor'})
    assert client.get(PREFIX + '/sessions/opaque/approvals').status_code == 200
    assert calls[-1] == ('approvals', (OWNER, 'opaque'), {})
    query = {'protocol': 'muse_send_v1', 'token_digest': 'a' * 64, 'payload_digest': 'b' * 64}
    assert client.get(PREFIX + '/sessions/opaque/receipt', query_string=query).status_code == 200
    assert calls[-1] == ('receipt', (OWNER, 'opaque'), query)


@pytest.mark.parametrize('method,path,status', [
    ('get', '/unknown', 404), ('post', '/accounts', 405), ('delete', '/sessions/ref/messages', 405),
    ('head', '/capabilities', 405),
    ('options', '/accounts', 405),
])
def test_not_found_wrong_method_and_head_are_always_no_store(app, method, path, status):
    response = getattr(app.test_client(), method)(PREFIX + path)
    assert response.status_code == status and response.headers['Cache-Control'] == 'no-store'


def test_head_and_options_never_call_source_service(app, monkeypatch):
    monkeypatch.setattr(app.extensions['fleet']['services']['workbench_muse'], 'accounts',
                        lambda *args: pytest.fail('automatic safe method called source'))
    assert app.test_client().head(PREFIX + '/accounts').status_code == 405
    assert app.test_client().options(PREFIX + '/accounts').status_code == 405


def test_owner_session_and_foreign_machine_auth_boundaries(app):
    client = app.test_client()
    for headers in ({'X-Runner-Credential': 'node:fixture'}, {'X-Agent-Fleet-Token': 'fixture'}):
        response = client.get(PREFIX + '/accounts', headers=headers)
        assert response.status_code == 401 and response.headers['Cache-Control'] == 'no-store'


def test_account_owner_exact_allowlist_origin_cross_owner_and_revocation(tmp_path, monkeypatch):
    seed_private(tmp_path)
    app = create_app(config(tmp_path, workbench_muse_enabled=True, workbench_muse_migrations_enabled=True,
        session_repositories_enabled=True, accounts={'enabled': True, 'origin': 'http://localhost', 'registration': 'open'}))
    store, mail = app.extensions['accounts'], []
    store.issue_code('user@example.test', 'register', 'open', lambda *args: mail.append(args))
    store.complete_code('user@example.test', 'register', mail[-1][2], 'test-password-123!', registration='open')
    token, user = store.login('user@example.test', 'test-password-123!')
    muse = app.extensions['fleet']['services']['muse']
    muse.repository.import_login(user['id'], [{'name': 'hatch_sess', 'value': 'user-secret'}], 'a', 'User')
    own_account, own_ref = catalog_item(app, user['id'])
    foreign_account, foreign_ref = catalog_item(app, OWNER)
    # An arbitrary future endpoint on the blueprint remains admin-only.
    app.add_url_rule(PREFIX + '/unreviewed', 'workbench_muse.unreviewed', lambda: jsonify({}), methods=['GET'])
    client = app.test_client()
    client.set_cookie('fleet_session', token)
    assert client.get(PREFIX + '/capabilities').status_code == 200
    assert client.get(PREFIX + '/accounts').status_code == 200
    assert client.get(PREFIX + '/catalog', query_string={'account_ref': own_account}).status_code == 200
    assert client.get(PREFIX + '/sessions/' + own_ref + '/open').status_code == 200
    assert client.get(PREFIX + '/catalog', query_string={'account_ref': foreign_account}).status_code == 400
    assert client.get(PREFIX + '/sessions/' + foreign_ref + '/open').status_code == 400
    assert client.get(PREFIX + '/unreviewed').status_code == 403
    assert client.get('/api/sessions').status_code == 403
    service = app.extensions['fleet']['services']['workbench_muse']
    calls = []
    for name in ('history', 'approvals', 'receipt', 'mutate', 'refresh'):
        def invoke(*args, _name=name, **kwargs):
            calls.append((_name, args, kwargs))
            return {'schema_version': 1}
        monkeypatch.setattr(service, name, invoke)
    assert client.get(PREFIX + '/sessions/' + own_ref + '/history').status_code == 200
    assert client.get(PREFIX + '/sessions/' + own_ref + '/approvals').status_code == 200
    assert client.get(PREFIX + '/sessions/' + own_ref + '/receipt', query_string={
        'protocol': 'muse_send_v1', 'token_digest': 'a' * 64, 'payload_digest': 'b' * 64}).status_code == 200
    for route in ('messages', 'cancel', 'decisions'):
        response = client.post(PREFIX + '/sessions/' + own_ref + '/' + route, json={},
                               headers={'Origin': 'http://localhost'})
        assert response.status_code == 200
        assert calls[-1][1][0] == user['id']
    assert client.post(PREFIX + '/catalog/refresh', json={}, headers={'Origin': 'http://localhost'}).status_code == 200
    assert calls[-1][0] == 'refresh' and calls[-1][1][0] == user['id']
    assert client.post(PREFIX + '/sessions/' + own_ref + '/cancel', json={'schema_version': 1, 'request_id': 'r'}).status_code == 403
    # Disconnected source and failed Origin cannot enter a source mutation.
    assert client.post(PREFIX + '/catalog/refresh', json={'schema_version': 1, 'request_id': 'r', 'account_ref': own_account},
                       headers={'Origin': 'http://evil.test'}).status_code == 403
    with store.connect() as connection:
        connection.execute('UPDATE users SET active=0 WHERE id=?', (user['id'],))
    response = client.get(PREFIX + '/accounts')
    assert response.status_code == 401 and response.headers['Cache-Control'] == 'no-store'
    with pytest.raises(Exception) as failure:
        app.extensions['fleet']['services']['workbench_muse'].accounts(user['id'])
    assert failure.value.code == 'forbidden'
