"""Interactive provenance crosses the real HTTP/SQLite control boundary safely."""
from __future__ import annotations

import sqlite3

import pytest

from hub.bootstrap import create_app
from hub.config import FleetConfig
from hub.infrastructure.session_repository import SessionRepository
from tests.test_session_interactions import event
from tools.session.runner_capture import session_prefix


SID = session_prefix('m1') + 'cli_fixture'


@pytest.fixture
def hub(tmp_path):
    app = create_app(FleetConfig.from_root(tmp_path / 'hub', dev_operator='owner@test',
        supervisor_enabled=True, supervisor_signing_raw=bytes(range(32)),
        session_repositories_enabled=True, append_user_turn_enabled=True,
        runner_credentials={'m1': 'secret'}))
    return app, app.extensions['fleet']['services']


def ingest(app, sequence, kind, payload, *, family='codex'):
    row = event(sequence, kind, payload)
    row.update(session_id=SID, agent_family=family, event_id=f'agf_{sequence}')
    with app.test_client() as client:
        return client.post('/api/runner-session-events', json=[row],
            headers={'X-Runner-Credential': 'm1:secret'})


def start(app, *, verified=False, family='codex'):
    response = ingest(app, 1, 'session_start', {'agent_family': family,
        'adapter': 'agf', 'launch_origin': 'agf', 'terminal_kind': 'pty',
        'native_identity_state': 'verified' if verified else 'pending',
        'native_resume': verified})
    assert response.status_code == 200, response.get_json()
    assert response.get_json()['rejected'] == []


def message(app, token='fixture-token'):
    return app.test_client().post(f'/api/sessions/{SID}/messages',
        json={'text': 'fixture followup', 'client_token': token})


def test_unbound_and_live_terminals_cannot_accept_web_stdin(hub):
    app, _ = hub
    start(app)
    detail = app.test_client().get(f'/api/sessions/{SID}').get_json()['session']
    assert detail['launch_origin'] == 'agf'
    assert detail['terminal_kind'] == 'pty'
    assert detail['native_identity_state'] == 'pending'
    assert 'append_user_turn' not in detail['allowed_actions']
    assert message(app).get_json()['error'] == 'native_session_unbound'
    assert ingest(app, 2, 'session_metadata', {
        'native_identity_state': 'verified', 'native_resume': True}).status_code == 200
    response = message(app)
    assert response.status_code == 409
    assert response.get_json()['error'] == 'session_busy'
    assert app.test_client().post(f'/api/sessions/{SID}/messages',
        json={'stdin': 'arbitrary input'}).status_code == 400


def test_closed_exact_identity_replays_original_command_receipt(hub):
    app, services = hub
    start(app, verified=True)
    assert ingest(app, 2, 'session_metadata', {'native_resume': True}).status_code == 200
    assert ingest(app, 3, 'session_close', {'reason': 'completed'}).status_code == 200
    first = message(app)
    assert first.status_code == 202, first.get_json()
    # Client loses first response; a fresh HTTP client recovers the same command.
    replay = message(app)
    assert replay.status_code == 202
    assert replay.get_json()['command_id'] == first.get_json()['command_id']
    services['supervisor'].poll('m1')
    services['supervisor'].receipt(first.get_json()['command_id'], 'failed',
        'agent_rejected', machine='m1')
    assert message(app).get_json()['status'] == 'failed'
    with sqlite3.connect(services['supervisor']._command_repository.db_path) as db:
        assert db.execute('SELECT count(*) FROM supervisor_commands').fetchone()[0] == 1


@pytest.mark.parametrize('family', ['zcode', 'hermes', 'agy'])
def test_unsupported_interactive_family_stays_read_only_after_close(hub, family):
    app, _ = hub
    start(app, verified=True, family=family)
    ingest(app, 2, 'session_close', {'reason': 'completed'}, family=family)
    response = message(app)
    assert response.status_code == 409
    assert response.get_json()['error'] == 'unsupported_action'


@pytest.mark.parametrize('field,value', [
    ('launch_origin', 'PRIVATE_SENTINEL'), ('terminal_kind', 'shell'),
    ('native_identity_state', 'true'), ('native_identity_state', None),
    ('native_identity_state', True),
])
def test_invalid_provenance_is_rejected_and_error_is_bounded(hub, field, value):
    app, services = hub
    payload = {'agent_family': 'codex', 'launch_origin': 'agf', 'terminal_kind': 'pty',
               'native_identity_state': 'pending', field: value}
    response = ingest(app, 1, 'session_start', payload)
    assert response.status_code == 200
    assert response.get_json()['rejected'] == [{'code': 'invalid_payload_value', 'index': 0}]
    assert 'PRIVATE_SENTINEL' not in response.get_data(as_text=True)
    assert services['sessions'].session_repo.get_session(SID) is None


def test_provenance_uses_ingestion_order_and_old_start_replay_cannot_revoke(hub):
    app, services = hub
    start(app)
    assert ingest(app, 2, 'session_metadata', {'native_identity_state': 'verified'}).status_code == 200
    start(app)  # replay of the stored original start event
    repo = services['sessions'].session_repo
    assert repo.get_session(SID)['native_identity_state'] == 'verified'
    # Direct ordered projector cannot overwrite a newer value with an old event.
    repo.update_session_metadata(SID, 1, {'native_identity_state': 'pending'})
    assert repo.get_session(SID)['native_identity_state'] == 'verified'
    assert ingest(app, 3, 'session_metadata', {'native_identity_state': 'unbound'}).status_code == 200
    assert repo.get_session(SID)['native_identity_state'] == 'unbound'


def test_runner_credential_never_grants_operator_control(tmp_path):
    app = create_app(FleetConfig.from_root(tmp_path, session_repositories_enabled=True,
        runner_credentials={'m1': 'secret'}))
    client = app.test_client()
    headers = {'X-Runner-Credential': 'm1:secret'}
    assert client.get('/api/sessions', headers=headers).status_code in {401, 403}
    assert client.post(f'/api/sessions/{SID}/messages', headers=headers,
        json={'text': 'no browser identity'}).status_code in {401, 403}


def old_database(tmp_path):
    class V6Repository(SessionRepository):
        @staticmethod
        def _migrate_v7(connection):
            pass
    path = tmp_path / 'sessions.db'
    old = V6Repository(path)
    old.init()
    with sqlite3.connect(path) as db:
        db.execute("UPDATE meta SET value='6' WHERE key='schema_version'")
        db.execute("INSERT INTO sessions(session_id,machine_id) VALUES('existing','m1')")
    return path


def test_v6_migration_preserves_rows_and_initializes_safe_provenance(tmp_path):
    path = old_database(tmp_path)
    repo = SessionRepository(path)
    repo.init()
    assert repo.management_available
    assert repo.schema_version() == 7
    existing = repo.get_session('existing')
    assert existing['native_identity_state'] == 'unknown'
    assert existing['launch_origin'] is None
    repo.init()
    assert repo.management_available


@pytest.mark.parametrize('declaration, stored', [
    ('launch_origin INTEGER', None),
    ('native_identity_state TEXT', None),
    ('terminal_kind TEXT', 'private-invalid'),
    ('launch_origin_cursor INTEGER', -1),
])
def test_damaged_migration_rolls_back_new_columns_and_version(tmp_path, declaration, stored):
    path = old_database(tmp_path)
    field = declaration.split()[0]
    with sqlite3.connect(path) as db:
        db.execute('ALTER TABLE sessions ADD COLUMN ' + declaration)
        if stored is not None:
            db.execute(f'UPDATE sessions SET {field}=?', (stored,))
        before = db.execute('PRAGMA table_info(sessions)').fetchall()
    repo = SessionRepository(path)
    repo.init()
    assert not repo.management_available
    assert repo.schema_version() == 6
    with sqlite3.connect(path) as db:
        assert db.execute('PRAGMA table_info(sessions)').fetchall() == before
        assert db.execute('SELECT session_id FROM sessions').fetchall() == [('existing',)]


def test_future_database_version_is_not_downgraded(tmp_path):
    path = old_database(tmp_path)
    with sqlite3.connect(path) as db:
        db.execute("UPDATE meta SET value='8' WHERE key='schema_version'")
    repo = SessionRepository(path)
    repo.init()
    assert not repo.management_available and repo.schema_version() == 8


@pytest.mark.parametrize('state,identity,action,expected', [
    ('running', 'verified', 'append_user_turn', 'session_busy'),
    ('terminated', 'pending', 'append_user_turn', 'native_session_unbound'),
    ('running', 'verified', 'answer_native_request', 'unsupported_action'),
])
def test_signed_control_refusal_receipt_survives_client_restart(
        tmp_path, state, identity, action, expected):
    from types import SimpleNamespace
    from tests.test_supervisor_control import _keypair, _command_payload, _sign, _Pipe
    from tools.supervisor.control_client import ControlClient, NonceStore
    from tools.supervisor.model import ManagedSessionManifest
    private, public = _keypair()
    manifest = ManagedSessionManifest(session_id=SID, machine_id='m1',
        process_group_id='fixture_group', agent='codex', state=state,
        reason='completed' if state == 'terminated' else None,
        capability_manifest={'launch_origin': 'agf', 'native_identity_state': identity})
    body = _command_payload(machine='m1', session=SID, action=action, command_id='agf_control_1')
    body['payload'] = ({'text': 'must never reach terminal'} if action == 'append_user_turn'
                       else {'request_id': 'question_1', 'selected': 'allow'})
    command = _sign(body, private)
    pipe = _Pipe([command])
    supervisor = SimpleNamespace(get=lambda _sid: manifest,
        append_user_turn=lambda *_a, **_kw: pytest.fail('terminal stdin injection forbidden'))
    def client():
        return ControlClient(hub_url='https://fixture.test', machine_id='m1', credential='fixture',
            hub_public_key=public, public_supervisor=supervisor, transport=pipe,
            nonce_store=NonceStore(path=tmp_path / 'nonces'))
    assert client().poll_once()['ok']
    first = dict(pipe.uploads[-1])
    assert first['status'] == 'rejected' and first['reason'] == expected
    # Restart retains the original durable receipt even if state later changes.
    manifest.state = 'terminated'
    manifest.capability_manifest['native_identity_state'] = 'verified'
    assert client().poll_once()['ok']
    assert pipe.uploads[-1] == first


@pytest.mark.parametrize('record_origin,manifest_origin,allowed', [
    ('agf', 'agf', True), ('runner', 'runner', False), ('agf', 'runner', False),
])
def test_taskless_interactive_two_turns_have_no_task_result_fence(
        tmp_path, monkeypatch, record_origin, manifest_origin, allowed):
    import json
    import time
    from types import SimpleNamespace
    from tests.test_review_node_sync import _cfg, _client
    from tools.session.runner_capture import RunnerCapture, session_prefix
    from tools.supervisor import continuation_capture
    from tools.supervisor.continuation_capture import ContinuationCapture
    from tools.supervisor.model import ManagedSessionManifest
    cfg, client = _cfg(tmp_path), _client(tmp_path)
    task = {'task_id': '', 'attempt_id': 'cli_taskless', 'agent_type': 'codex',
            'project': 'fixture', 'launch_origin': record_origin, 'terminal_kind': 'pty'}
    sid = session_prefix(cfg.machine) + task['attempt_id']
    uploads = []
    def post(cfg, path, body):
        uploads.append(path)
        response = client.post(path, json=body, headers={'X-Runner-Credential': 'pxed:secret'})
        return response.status_code, response.get_json()
    monkeypatch.setattr(continuation_capture, 'post', post)
    initial = RunnerCapture(cfg, task, post, process_group_id='fixture_group')
    initial.finish(0, resumable=True)
    initial.bridge.close()
    manifest = ManagedSessionManifest(session_id=sid, machine_id=cfg.machine,
        agent='codex', attempt_id=task['attempt_id'], process_group_id='fixture_group',
        state='terminated', reason='completed',
        capability_manifest={'launch_origin': manifest_origin, 'native_identity_state': 'verified', 'resume': True})
    calls = []
    class FixtureSupervisor:
        def get(self, _sid):
            return manifest
        def continuation_ready(self, _sid):
            return True
        def append_user_turn(self, _sid, text):
            calls.append(text)
            manifest.state = 'running'
            return 'appended'
        def wait_session(self, _sid, timeout_s, on_line):
            on_line(json.dumps({'type': 'item.completed', 'item': {
                'type': 'agent_message', 'text': f'fixture answer {len(calls)}'}}))
            manifest.state = 'terminated'
            return SimpleNamespace(exit_code=0, aborted=False)
        def terminate_session(self, *_a, **_kw):
            pytest.fail('taskless fixture capture must not fail or terminate')
    for number in range(2):
        controller = ContinuationCapture(cfg, FixtureSupervisor())
        outcome = controller.send(sid, f'turn {number + 1}', command_id=f'cmd_taskless_{number}')
        assert outcome == ('appended' if allowed else 'capture_unavailable')
        deadline = time.monotonic() + 5
        while controller.active and time.monotonic() < deadline:
            time.sleep(.01)
        assert not controller.active
        assert not controller.results.root.exists()
    assert len(calls) == (2 if allowed else 0)
    assert '/api/runner-continuation-results' not in uploads
    if allowed:
        response = client.get('/api/sessions/' + sid + '/events?limit=100')
        messages = [row['payload']['text'] for row in response.get_json()['events']
                    if row['kind'] in {'user_message', 'assistant_message'}]
        assert messages == ['turn 1', 'fixture answer 1', 'turn 2', 'fixture answer 2']
