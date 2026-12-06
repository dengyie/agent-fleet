"""Real gated app assembly for explicit native-rejection queue fallback."""
import json
import sqlite3

import pytest

from fleet_core.prompt_queue import QueueError
from hub.infrastructure.runtime_input_repository import RuntimeInputRepository
from hub.infrastructure.supervisor_command_repository import SupervisorCommandRepository
from tests.test_native_control_http import (HEADERS, OWNER, SID, configuration,
    enabled, install_test_binding, seed_source, steer)
from tests.test_prompt_queue_service import observation
from hub.bootstrap import create_app


@pytest.fixture
def live_fallback(tmp_path):
    app = enabled(tmp_path, prompt_queue_enabled=True, append_user_turn_enabled=True)
    sessions = seed_source(app)
    sessions.session_repo.set_capabilities(SID, ['native_resume'])
    native, binding, raw = install_test_binding(app)
    native.ingest_observations('m1', [raw])
    queue = app.extensions['fleet']['services']['prompt_queue']
    queue.ingest_observations('m1', [{**observation('busy'), 'session_id': SID,
                                    'process_group_id': 'group1'}])
    first = steer(app)
    assert first.status_code == 202, first.json
    receipt = first.json['receipt']
    app.extensions['fleet']['services']['supervisor'].poll('m1')
    outcome = app.test_client().post('/api/supervisor/runtime-input/outcomes',
        headers=HEADERS, json={'command_id': receipt['command_id'], 'outcome': {
            'request_id': receipt['request_id'], 'state': 'rejected', 'reason_code': 'no_active_turn'}})
    assert outcome.status_code == 200, outcome.json
    return app, native, binding, receipt


def path(receipt, *, lookup=False):
    return f'/api/sessions/{SID}/runtime-input/{receipt["request_id"]}/queue-fallback'+('/lookup' if lookup else '')


def test_real_assembly_queues_original_body_and_recovers_same_metadata(live_fallback, monkeypatch):
    app, service, binding, original = live_fallback
    client = app.test_client()
    first = client.post(path(original), json={'client_token': 'queue-fallback-token'})
    assert first.status_code == 202, first.json
    assert first.headers['Cache-Control'] == 'no-store'
    assert set(first.json) == {'receipt', 'queue', 'replayed', 'request_id'}
    assert set(first.json['queue']) == {'item_id', 'state', 'command_id', 'revision'}
    assert first.json['receipt']['request_id'] == original['request_id']
    assert first.json['request_id'] != original['request_id']
    assert first.json['receipt']['state'] == 'rejected'
    assert first.json['receipt']['writer_blocked'] is False
    assert first.json['replayed'] is False
    assert 'private supplement' not in json.dumps(first.json)
    assert client.post(path(original), json={'client_token': 'queue-fallback-token'}).json['replayed'] is True
    conflict = client.post(path(original), json={'client_token': 'other-token'})
    assert conflict.status_code == 409 and conflict.json['error'] == 'idempotency_conflict'
    queue = service.prompt_queue
    _, target = queue.read_context(SID, OWNER)
    assert target.target_digest != binding.target_digest
    assert queue.repository.snapshot(target)['items'][0]['text'] == 'private supplement'
    with sqlite3.connect(service.repository.db_path) as conn:
        conn.execute('UPDATE runtime_input_operations SET body_cipher=NULL')
        conn.execute("UPDATE prompt_queue_items SET state='cancelled',terminal_s=1,body_cipher=NULL")
    service.repository = RuntimeInputRepository(service.repository.db_path, key=None)
    service.binding_reader = None
    service.prompt_queue = None
    monkeypatch.setattr(SupervisorCommandRepository, '_connect',
                        lambda *_: pytest.fail('lookup used writable command repository'))
    found = client.post(path(original, lookup=True), json={'client_token': 'queue-fallback-token'})
    assert found.status_code == 200, found.json
    assert found.json['queue']['item_id'] == first.json['queue']['item_id']
    assert found.json['queue']['state'] == 'cancelled'
    assert found.json['receipt']['request_id'] == original['request_id']
    assert found.json['replayed'] is True
    assert found.headers['Cache-Control'] == 'no-store'


@pytest.mark.parametrize('lookup', [False, True])
@pytest.mark.parametrize('body', [{}, {'client_token': 't', 'text': 'forged'},
    {'client_token': 't', 'expected_runtime_generation': 'forged'},
    {'client_token': 't', 'item_id': 'forged'}, {'client_token': 't', 'method': 'forged'},
    {'client_token': 1}, {'client_token': ''}, []])
def test_fallback_bodies_are_strict_before_service(live_fallback, monkeypatch, lookup, body):
    app, service, _, original = live_fallback
    monkeypatch.setattr(service, 'lookup_queue_fallback' if lookup else 'queue_fallback',
                        lambda *_: pytest.fail('invalid request reached service'))
    response = app.test_client().post(path(original, lookup=lookup), json=body)
    assert response.status_code == 400, response.json
    assert response.headers['Cache-Control'] == 'no-store'


@pytest.mark.parametrize('lookup', [False, True])
def test_fallback_origin_operator_query_and_request_id_boundaries(live_fallback, lookup):
    app, _, _, original = live_fallback
    client = app.test_client()
    body = {'client_token': 'fallback-token'}
    url = path(original, lookup=lookup)
    app.config['DEV_OPERATOR'] = None
    assert client.post(url, json=body).status_code == 401
    app.config['DEV_OPERATOR'] = OWNER
    assert client.post(url, json=body, headers={'Origin': 'https://foreign.example'}).status_code == 403
    assert client.post(url, json=body, headers=HEADERS).status_code == 401
    assert client.post(url+'?client_token=leak', json=body).status_code == 400
    invalid = client.post(url.replace(original['request_id'], 'not-a-native-request'), json=body)
    assert invalid.status_code == 400
    assert invalid.headers['Cache-Control'] == 'no-store'
    assert client.get(url).status_code == 405


def test_fallback_readonly_missing_recovery_and_revocation_never_create(live_fallback):
    app, service, _, original = live_fallback
    client = app.test_client()
    body = {'client_token': 'fallback-token'}
    assert client.post(path(original, lookup=True), json=body).status_code == 404
    service.authorize = lambda _actor: False
    for lookup in (False, True):
        response = client.post(path(original, lookup=lookup), json=body)
        assert response.status_code == 404
        assert response.headers['Cache-Control'] == 'no-store'
    with sqlite3.connect(service.repository.db_path) as conn:
        assert conn.execute('SELECT count(*) FROM prompt_queue_items').fetchone() == (0,)
        assert conn.execute('SELECT count(*) FROM runtime_input_lanes').fetchone() == (1,)


def test_fallback_requires_independent_current_queue_gate(live_fallback):
    app, service, _, original = live_fallback
    service.prompt_queue = None
    response = app.test_client().post(path(original), json={'client_token': 'fallback-token'})
    assert response.status_code == 503
    assert response.json['error'] == 'queue_unavailable'
    assert response.headers['Cache-Control'] == 'no-store'


def test_fallback_queue_capacity_preserves_retry_and_original_lane(live_fallback, monkeypatch):
    app, service, _, original = live_fallback

    def unavailable(*_args, **_kwargs):
        raise QueueError('queue_capacity', 429, retry_after=60)

    monkeypatch.setattr(service.prompt_queue.repository, '_submit_in_transaction', unavailable)
    response = app.test_client().post(path(original), json={'client_token': 'fallback-token'})
    assert response.status_code == 429
    assert response.json['error'] == 'queue_capacity'
    assert response.json['retry_after'] == 60
    assert response.headers['Retry-After'] == '60'
    with sqlite3.connect(service.repository.db_path) as conn:
        assert conn.execute('SELECT count(*) FROM prompt_queue_items').fetchone() == (0,)
        assert conn.execute('SELECT state FROM runtime_input_lanes').fetchone() == ('rejected',)


@pytest.mark.parametrize('lookup', [False, True])
def test_feature_off_fallback_reserved_paths_are_private_404(tmp_path, lookup):
    app = create_app(configuration(tmp_path))
    response = app.test_client().post(path({'request_id': 'ri_'+'a'*32}, lookup=lookup),
                                      json={'client_token': 'fallback-token'})
    assert response.status_code == 404
    assert response.headers['Cache-Control'] == 'no-store'
