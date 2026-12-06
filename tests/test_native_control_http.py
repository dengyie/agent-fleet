"""Native input uses real app assembly, source metadata and original SQLite."""
from dataclasses import asdict, replace
import json
import sqlite3

import pytest

from fleet_core.runtime_input import RuntimeInputError, runtime_target_digest
from hub.application.runtime_input_service import RuntimeInputBinding
from hub.bootstrap import create_app
from hub.config import FleetConfig
from hub.domain.runtime_input import RuntimeObservation
from hub.infrastructure.runtime_input_repository import RuntimeInputRepository
from hub.infrastructure.runtime_input_binding_repository import RuntimeInputBindingRepository
from hub.infrastructure.supervisor_command_repository import SupervisorCommandRepository


OWNER = 'owner@example.test'
SID = 'runner_runtime_http'
GEN = 'rig_' + 'a'*64
GATES = ('native_input_enabled', 'native_input_migrations_enabled',
    'codex_app_server_input_enabled', 'claude_stream_input_enabled',
    'pi_rpc_input_enabled', 'agy_acp_input_enabled')
SESSION_PATHS = ('steering', 'interrupt', 'runtime-input/operations/lookup')
NODE_PATHS = ('observations', 'authorize', 'outcomes')
HEADERS = {'X-Supervisor-Credential': 'm1:node-secret'}


def configuration(root, **overrides):
    defaults = dict(dev_operator=OWNER, tasks_enabled=False, supervisor_enabled=True,
        supervisor_signing_raw=bytes(range(32)), session_repositories_enabled=True,
        session_encryption_raw=b'r'*32, supervisor_credentials={'m1': 'node-secret', 'm2': 'other-secret'})
    defaults.update(overrides)
    return FleetConfig.from_root(root, **defaults)


def original_store(root):
    path = root/'var'/'supervisor'/'commands.db'
    SupervisorCommandRepository(path).init()
    return path


def enabled(root, **overrides):
    original_store(root)
    defaults = dict(native_input_enabled=True, native_input_migrations_enabled=True,
        codex_app_server_input_enabled=True)
    defaults.update(overrides)
    return create_app(configuration(root, **defaults))


def seed_source(app):
    sessions = app.extensions['fleet']['services']['sessions']
    sessions.session_repo.upsert_session({'session_id': SID, 'machine_id': 'm1',
        'managed': True, 'capture_quality': 'structured', 'process_group_id': 'group1',
        'attempt_id': 'a1', 'agent_family': 'codex'})
    with sqlite3.connect(sessions.session_repo.db_path) as conn:
        conn.execute("UPDATE sessions SET current_state='running',native_identity_state='verified',"
                     "launch_origin='runner' WHERE session_id=?", (SID,))
    return sessions


def install_test_binding(app):
    """Independent original-launch attestation fixture; never production wiring."""
    service = app.extensions['fleet']['services']['runtime_input']
    target = runtime_target_digest(machine_id='m1', session_id=SID, attempt_id='a1',
        account_digest='c'*64, workspace_digest='d'*64)
    binding = RuntimeInputBinding(SID, 'm1', 'a1', target, 'c'*64, 'd'*64, '1', True)
    service.binding_reader = lambda row, actor: binding if actor == OWNER else None
    observation = RuntimeObservation('m1', SID, 'a1', 'boot1', 1, GEN, target,
        binding.account_digest, binding.workspace_digest, ('steer', 'interrupt'),
        'codex-app-server', '0.160.0')
    return service, binding, {**asdict(observation), 'capabilities': list(observation.capabilities)}


@pytest.fixture
def live(tmp_path):
    app = enabled(tmp_path)
    seed_source(app)
    service, binding, observation = install_test_binding(app)
    response = app.test_client().post('/api/supervisor/runtime-input/observations',
        json=[observation], headers=HEADERS)
    assert response.status_code == 200, response.json
    return app, service, binding, observation


def submission(**changes):
    return {'client_token': 'http-token', 'text': 'private supplement',
        'expected_runtime_generation': GEN, **changes}


def steer(app, **changes):
    return app.test_client().post(f'/api/sessions/{SID}/steering', json=submission(**changes))


def command_count(app):
    path = app.extensions['fleet']['config'].supervisor_command_db
    with sqlite3.connect(path) as conn:
        return conn.execute('SELECT count(*) FROM supervisor_commands').fetchone()[0]


def test_all_six_gates_default_off_and_do_not_add_runtime_store(tmp_path):
    config = configuration(tmp_path)
    assert all(getattr(config, name) is False for name in GATES)
    app = create_app(config)
    assert app.config['NATIVE_INPUT_ENABLED'] is False
    assert 'runtime_input' not in app.extensions['fleet']['services']
    assert 'runtime_input' not in app.extensions['fleet']['repositories']
    with sqlite3.connect(config.supervisor_command_db) as conn:
        assert conn.execute("SELECT name FROM sqlite_master WHERE name LIKE 'runtime_input_%'").fetchall() == []
    seed_source(app)
    assert 'runtime_input' not in app.test_client().get(f'/api/sessions/{SID}').json['session']


@pytest.mark.parametrize('gate', GATES)
@pytest.mark.parametrize('value', (1, 'true', None))
def test_six_gates_reject_truthy_and_non_boolean_values(tmp_path, gate, value):
    with pytest.raises(ValueError, match='native input gate'):
        configuration(tmp_path, **{gate: value})
    valid = configuration(tmp_path)
    with pytest.raises(ValueError, match='native input gate'):
        create_app(replace(valid, **{gate: value}))
    assert not tmp_path.joinpath('var').exists()


@pytest.mark.parametrize('suffix', SESSION_PATHS)
def test_feature_off_session_routes_are_private_404(tmp_path, suffix):
    app = create_app(configuration(tmp_path))
    response = app.test_client().post(f'/api/sessions/{SID}/{suffix}', json={})
    assert response.status_code == 404
    assert response.headers['Cache-Control'] == 'no-store'


@pytest.mark.parametrize('suffix', NODE_PATHS)
def test_feature_off_machine_routes_are_private_404(tmp_path, suffix):
    app = create_app(configuration(tmp_path))
    response = app.test_client().post('/api/supervisor/runtime-input/'+suffix, json={})
    assert response.status_code == 404
    assert response.headers['Cache-Control'] == 'no-store'


def test_api_requires_existing_migrated_original_db_without_lazy_creation(tmp_path):
    config = configuration(tmp_path, native_input_enabled=True)
    with pytest.raises(RuntimeInputError):
        create_app(config)
    assert not tmp_path.joinpath('var').exists()
    path = original_store(tmp_path)
    with pytest.raises(RuntimeInputError):
        create_app(config)
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT name FROM sqlite_master WHERE name LIKE 'runtime_input_%'").fetchall() == []
    assert not config.session_db.exists()


@pytest.mark.parametrize('missing', ('supervisor', 'signing', 'session', 'body_key'))
def test_api_dependencies_fail_before_migration_or_source_creation(tmp_path, missing, monkeypatch):
    monkeypatch.setattr('hub.auth.load_supervisor_signing_key', lambda: None)
    path = original_store(tmp_path)
    changes = {'supervisor': {'supervisor_enabled': False},
        'signing': {'supervisor_signing_raw': None},
        'session': {'session_repositories_enabled': False},
        'body_key': {'session_encryption_raw': None}}[missing]
    with pytest.raises((RuntimeInputError, ValueError)):
        create_app(configuration(tmp_path, native_input_enabled=True,
            native_input_migrations_enabled=True, **changes))
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT name FROM sqlite_master WHERE name LIKE 'runtime_input_%'").fetchall() == []
    assert not tmp_path.joinpath('var', 'sessions').exists()


def test_migration_is_independent_backed_up_and_does_not_expose_api(tmp_path):
    path = original_store(tmp_path)
    app = create_app(configuration(tmp_path, native_input_migrations_enabled=True,
        supervisor_enabled=False, session_repositories_enabled=False, supervisor_signing_raw=None))
    assert 'runtime_input' not in app.extensions['fleet']['services']
    assert app.config['NATIVE_INPUT_ENABLED'] is False
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT value FROM supervisor_meta WHERE key='runtime_input_schema'").fetchone() == ('1',)
    manifests = list(tmp_path.joinpath('state', 'runtime-input-migrations').glob('*/manifest.json'))
    assert len(manifests) == 1
    backup = manifests[0].parent/'commands.db'
    assert backup.stat().st_mode & 0o077 == 0
    with sqlite3.connect(backup) as conn:
        assert conn.execute("SELECT value FROM supervisor_meta WHERE key='runtime_input_schema'").fetchone() is None
    assert app.test_client().post(f'/api/sessions/{SID}/steering', json={}).status_code == 404


def test_migration_only_honors_explicit_original_command_path(tmp_path):
    path = tmp_path/'separate-authority'/'original.db'
    SupervisorCommandRepository(path).init()
    config = configuration(tmp_path, supervisor_enabled=False, session_repositories_enabled=False,
        supervisor_command_db=path, native_input_migrations_enabled=True)
    app = create_app(config)
    assert app.config['NATIVE_INPUT_ENABLED'] is False
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT value FROM supervisor_meta WHERE key='runtime_input_schema'").fetchone() == ('1',)
    assert not tmp_path.joinpath('var', 'supervisor', 'commands.db').exists()


@pytest.mark.parametrize('kind', ('partial', 'future'))
def test_api_rejects_partial_or_future_runtime_schema_without_source_creation(tmp_path, kind):
    path = original_store(tmp_path)
    if kind == 'future':
        RuntimeInputRepository(path, key=b'r'*32).migrate(enabled=True, backup_root=tmp_path/'prior-backup')
    with sqlite3.connect(path) as conn:
        if kind == 'partial':
            conn.execute('CREATE TABLE runtime_input_partial(value TEXT)')
        else:
            conn.execute("UPDATE supervisor_meta SET value='2' WHERE key='runtime_input_schema'")
    with pytest.raises(RuntimeInputError):
        create_app(configuration(tmp_path, native_input_enabled=True))
    assert not tmp_path.joinpath('var', 'sessions').exists()


def test_production_wiring_never_uses_observation_as_original_account_authority(tmp_path):
    app = enabled(tmp_path)
    seed_source(app)
    service = app.extensions['fleet']['services']['runtime_input']
    # The composition now installs the fail-closed adapter, but no original
    # launch/account source is registered by production composition. An
    # observation can never be promoted into that source authority.
    assert isinstance(service.binding_reader, RuntimeInputBindingRepository)
    assert service.binding_reader.source is None
    assert service.binding_reader.enabled is True
    _, _, observation = install_test_binding(app)
    service.binding_reader = None
    client = app.test_client()
    assert client.post('/api/supervisor/runtime-input/observations', json=[observation], headers=HEADERS).status_code == 200
    detail = client.get(f'/api/sessions/{SID}')
    assert detail.status_code == 200, detail.json
    capability = detail.json['session']['runtime_input']
    assert capability == {'available': False, 'capabilities': [], 'runtime_generation': None,
        'reason_code': 'account_binding_unverified'}
    assert steer(app).status_code == 403
    assert command_count(app) == 0


def test_family_allowlist_is_explicit_codex_only(tmp_path):
    app = enabled(tmp_path, codex_app_server_input_enabled=False,
        claude_stream_input_enabled=True, pi_rpc_input_enabled=True, agy_acp_input_enabled=True)
    service = app.extensions['fleet']['services']['runtime_input']
    assert service.protocol_versions == frozenset()
    seed_source(app)
    _, _, observation = install_test_binding(app)
    client = app.test_client()
    assert client.post('/api/supervisor/runtime-input/observations', json=[observation], headers=HEADERS).status_code == 200
    assert client.get(f'/api/sessions/{SID}').json['session']['runtime_input']['reason_code'] == 'unsupported_version'
    assert steer(app).status_code == 403
    assert command_count(app) == 0


def test_submit_lookup_and_outcome_preserve_original_request_identity(live):
    app, service, _, _ = live
    first = steer(app)
    assert first.status_code == 202, first.json
    original = first.json['receipt']
    assert set(first.json) == {'receipt', 'request_id'}
    assert original['request_id'].startswith('ri_')
    assert first.json['request_id'] != original['request_id']
    assert steer(app).json['receipt']['request_id'] == original['request_id']
    # Machine poll claims the same signed original command, with no side store.
    commands = app.extensions['fleet']['services']['supervisor'].poll('m1')
    assert len(commands) == 1 and commands[0]['command_id'] == original['command_id']
    assert commands[0]['action'] == 'steer_native_turn'
    assert commands[0]['payload']['text'] == 'private supplement'
    client = app.test_client()
    authorize = client.post('/api/supervisor/runtime-input/authorize',
        json={'command_id': original['command_id']}, headers=HEADERS)
    assert authorize.status_code == 200, authorize.json
    assert set(authorize.json) == {'permit', 'request_id'}
    assert authorize.json['permit']['request_id'] == original['request_id']
    outcome = {'command_id': original['command_id'], 'outcome': {
        'request_id': original['request_id'], 'state': 'unknown', 'reason_code': 'native_input_unknown'}}
    response = client.post('/api/supervisor/runtime-input/outcomes', json=outcome, headers=HEADERS)
    assert response.status_code == 200, response.json
    assert response.json['receipt']['state'] == 'unknown'
    assert response.json['receipt']['request_id'] == original['request_id']
    # Unknown recovery is metadata-only and cannot enqueue or negotiate WAL.
    service.supervisor.enqueue = lambda *a, **kw: pytest.fail('lookup enqueued')
    original_connect = SupervisorCommandRepository._connect
    try:
        SupervisorCommandRepository._connect = lambda *_: pytest.fail('lookup opened writable commands')
        found = client.post(f'/api/sessions/{SID}/runtime-input/operations/lookup', json={'client_token': 'http-token'})
    finally:
        SupervisorCommandRepository._connect = original_connect
    assert found.status_code == 200, found.json
    assert found.json['receipt']['request_id'] == original['request_id']
    assert found.json['receipt']['state'] == 'unknown'
    assert found.json['receipt']['writer_blocked'] is True
    assert command_count(app) == 1
    assert 'private supplement' not in json.dumps(first.json)
    for response in (first, authorize, response, found):
        assert response.headers['Cache-Control'] == 'no-store'


def test_interrupt_202_and_native_ack_do_not_claim_writer_or_child_release(live):
    app, _, _, _ = live
    client = app.test_client()
    first = client.post(f'/api/sessions/{SID}/interrupt', json={
        'client_token': 'interrupt-token', 'expected_runtime_generation': GEN})
    assert first.status_code == 202, first.json
    receipt = first.json['receipt']
    assert receipt['state'] == 'pending' and receipt['writer_blocked'] is True
    app.extensions['fleet']['services']['supervisor'].poll('m1')
    response = client.post('/api/supervisor/runtime-input/outcomes', headers=HEADERS,
        json={'command_id': receipt['command_id'], 'outcome': {'request_id': receipt['request_id'],
            'state': 'accepted', 'reason_code': 'interrupted', 'completion_observed': True}})
    assert response.status_code == 200, response.json
    assert response.json['receipt']['completion_observed'] is True
    assert response.json['receipt']['writer_blocked'] is True
    assert client.get(f'/api/sessions/{SID}').json['session']['runtime_input']['reason_code'] == 'writer_busy'


@pytest.mark.parametrize('action', ('terminate_session', 'quarantine_session'))
@pytest.mark.parametrize('delivered', (False, True))
def test_stop_preempts_original_native_command_but_never_releases_runtime_lane(live, action, delivered):
    app, service, _, _ = live
    first = steer(app).json['receipt']
    supervisor = app.extensions['fleet']['services']['supervisor']
    if delivered:
        supervisor.poll('m1')
    stop = supervisor.enqueue('m1', SID, 'a1', action, 'operator_requested')
    with sqlite3.connect(service.repository.db_path) as conn:
        row = conn.execute('SELECT status,receipt_status,receipt_reason FROM supervisor_commands '
            'WHERE command_id=?', (first['command_id'],)).fetchone()
        assert row == ('expired', 'expired', 'superseded')
    response = app.test_client().post('/api/supervisor/runtime-input/authorize',
        json={'command_id': first['command_id']}, headers=HEADERS)
    assert response.status_code == 403 and 'permit' not in response.json
    recovered = service.lookup(OWNER, SID, 'http-token')
    assert recovered['request_id'] == first['request_id']
    assert recovered['writer_blocked'] is True
    assert recovered['state'] == 'pending'
    assert service.repository.lane_status(service._context(OWNER, SID)[0]) is not None
    assert stop['command_id'] != first['command_id']
    assert command_count(app) == 2


@pytest.mark.parametrize('action', ('terminate_session', 'quarantine_session'))
def test_existing_stop_blocks_new_native_submission_without_second_command(live, action):
    app, _, _, _ = live
    supervisor = app.extensions['fleet']['services']['supervisor']
    supervisor.enqueue('m1', SID, 'a1', action, 'operator_requested')
    response = steer(app)
    assert response.status_code == 409, response.json
    assert command_count(app) == 1


def test_detail_capability_is_additive_and_does_not_expand_allowed_actions(live):
    app, _, _, _ = live
    client = app.test_client()
    detail = client.get(f'/api/sessions/{SID}').json['session']
    assert detail['runtime_input'] == {'available': True, 'capabilities': ['steer', 'interrupt'],
        'runtime_generation': GEN, 'reason_code': 'native_ack'}
    assert not {'steer_native_turn', 'interrupt_native_turn', 'steer', 'interrupt'} & set(detail['allowed_actions'])
    assert 'append_user_turn' not in detail['allowed_actions']
    assert steer(app).status_code == 202
    busy = client.get(f'/api/sessions/{SID}').json['session']['runtime_input']
    assert busy == {'available': False, 'capabilities': [], 'runtime_generation': None,
        'reason_code': 'writer_busy'}


@pytest.mark.parametrize('suffix', ('steering', 'interrupt'))
@pytest.mark.parametrize('field', ('method', 'params', 'pid', 'thread_id', 'turn_id', 'action'))
def test_operator_transport_rejects_arbitrary_native_fields_before_service(live, monkeypatch, suffix, field):
    app, service, _, _ = live
    monkeypatch.setattr(service, 'submit', lambda *a, **kw: pytest.fail('invalid body reached service'))
    body = submission(**{field: 'forged'})
    if suffix == 'interrupt':
        body.pop('text')
    response = app.test_client().post(f'/api/sessions/{SID}/{suffix}', json=body)
    assert response.status_code == 400, response.json
    assert response.headers['Cache-Control'] == 'no-store'


@pytest.mark.parametrize('suffix,body', [
    ('steering', []), ('steering', {}), ('steering', submission(text='')),
    ('steering', submission(text='x'*2001)), ('steering', submission(expected_runtime_generation='native-turn-id')),
    ('interrupt', submission()), ('runtime-input/operations/lookup', {}),
    ('runtime-input/operations/lookup', {'client_token': 'one', 'extra': 1}),
    ('runtime-input/operations/lookup', {'client_token': ['invalid']}),
])
def test_public_bodies_are_strict_before_service(live, monkeypatch, suffix, body):
    app, service, _, _ = live
    monkeypatch.setattr(service, 'submit', lambda *a, **kw: pytest.fail('invalid body reached service'))
    monkeypatch.setattr(service, 'lookup', lambda *a, **kw: pytest.fail('invalid body reached service'))
    response = app.test_client().post(f'/api/sessions/{SID}/{suffix}', json=body)
    assert response.status_code == 400
    assert response.headers['Cache-Control'] == 'no-store'


@pytest.mark.parametrize('suffix', NODE_PATHS)
def test_machine_endpoints_never_accept_operator_identity(live, suffix):
    app, _, _, _ = live
    response = app.test_client().post('/api/supervisor/runtime-input/'+suffix, json={})
    assert response.status_code == 403
    assert response.headers['Cache-Control'] == 'no-store'


@pytest.mark.parametrize('suffix', SESSION_PATHS)
def test_supervisor_credential_never_becomes_operator(live, suffix):
    app, _, _, _ = live
    response = app.test_client().post(f'/api/sessions/{SID}/{suffix}', json={}, headers=HEADERS)
    assert response.status_code == 401
    assert response.headers['Cache-Control'] == 'no-store'


def test_machine_cannot_authorize_or_post_outcome_for_another_machine(live):
    app, _, _, _ = live
    first = steer(app).json['receipt']
    app.extensions['fleet']['services']['supervisor'].poll('m1')
    headers = {'X-Supervisor-Credential': 'm2:other-secret'}
    client = app.test_client()
    authorize = client.post('/api/supervisor/runtime-input/authorize',
        json={'command_id': first['command_id']}, headers=headers)
    outcome = client.post('/api/supervisor/runtime-input/outcomes', headers=headers,
        json={'command_id': first['command_id'], 'outcome': {'request_id': first['request_id'],
            'state': 'accepted', 'reason_code': 'native_ack'}})
    assert authorize.status_code == 404 and outcome.status_code == 404
    assert 'permit' not in authorize.json
    assert 'target_digest' not in json.dumps(authorize.json)
    assert authorize.headers['Cache-Control'] == outcome.headers['Cache-Control'] == 'no-store'


def test_observation_binding_and_batch_limits_are_atomic(live):
    app, service, _, observation = live
    client = app.test_client()
    for raw in ([observation]*33, {'observations': [observation]},
                [{**observation, 'machine_id': 'm2'}], [{**observation, 'extra': 'native secret'}]):
        response = client.post('/api/supervisor/runtime-input/observations', json=raw, headers=HEADERS)
        assert response.status_code == 400
        assert response.headers['Cache-Control'] == 'no-store'
    assert service.repository.observation(service._context(OWNER, SID)[0])['sequence'] == 1


@pytest.mark.parametrize('body', ({}, {'command_id': 'one', 'machine_id': 'm1'},
    {'command_id': ['invalid']}, {'command_id': '/private/path'}))
def test_machine_authorize_transport_is_strict_before_service(live, monkeypatch, body):
    app, service, _, _ = live
    monkeypatch.setattr(service, 'authorize_dispatch', lambda *a, **kw: pytest.fail('invalid authorize reached service'))
    response = app.test_client().post('/api/supervisor/runtime-input/authorize', json=body, headers=HEADERS)
    assert response.status_code == 400
    assert response.headers['Cache-Control'] == 'no-store'


@pytest.mark.parametrize('suffix', SESSION_PATHS)
def test_url_query_never_carries_recovery_token_or_changes_scope(live, monkeypatch, suffix):
    app, service, _, _ = live
    monkeypatch.setattr(service, 'submit', lambda *a, **kw: pytest.fail('query reached service'))
    monkeypatch.setattr(service, 'lookup', lambda *a, **kw: pytest.fail('query reached service'))
    response = app.test_client().post(f'/api/sessions/{SID}/{suffix}?client_token=private', json=submission())
    assert response.status_code == 400 and response.headers['Cache-Control'] == 'no-store'


def test_unexpected_and_oversized_errors_are_private_and_bounded(live, monkeypatch):
    app, service, _, _ = live
    def broken(*_args, **_kwargs):
        raise RuntimeError('private exception /secret/local/file')
    monkeypatch.setattr(service, 'submit', broken)
    response = steer(app)
    assert response.status_code == 500
    assert response.headers['Cache-Control'] == 'no-store'
    assert 'private exception' not in response.get_data(as_text=True)
    oversized = app.test_client().post(f'/api/sessions/{SID}/steering', json=submission(text='x'*300000))
    assert oversized.status_code == 413
    assert oversized.headers['Cache-Control'] == 'no-store'


@pytest.mark.parametrize('path', [f'/api/sessions/{SID}/steering',
    f'/api/sessions/{SID}/interrupt', f'/api/sessions/{SID}/runtime-input/operations/lookup',
    '/api/supervisor/runtime-input/observations', '/api/supervisor/runtime-input/authorize',
    '/api/supervisor/runtime-input/outcomes', '/api/supervisor/runtime-input/unknown',
    f'/api/sessions/{SID}/steering/', f'/api/sessions/{SID}/interrupt/'])
def test_method_errors_and_reserved_unknown_paths_are_no_store(live, path):
    app, _, _, _ = live
    response = app.test_client().get(path)
    assert response.status_code in {404, 405}
    assert response.headers['Cache-Control'] == 'no-store'


def test_ordinary_account_denied_native_controls_but_node_domain_still_works(tmp_path):
    app = enabled(tmp_path, accounts={'enabled': True, 'origin': 'http://localhost', 'registration': 'open'})
    seed_source(app)
    _, _, observation = install_test_binding(app)
    accounts, messages = app.extensions['accounts'], []
    accounts.issue_code('user@example.test', 'register', 'open', lambda *args: messages.append(args))
    accounts.complete_code('user@example.test', 'register', messages[-1][2], 'test-password-123!', registration='open')
    token, _ = accounts.login('user@example.test', 'test-password-123!')
    client = app.test_client()
    client.set_cookie('fleet_session', token)
    for suffix in SESSION_PATHS:
        response = client.post(f'/api/sessions/{SID}/{suffix}', json=submission(), headers={'Origin': 'http://localhost'})
        assert response.status_code == 403, response.json
        assert response.headers['Cache-Control'] == 'no-store'
    response = client.post('/api/supervisor/runtime-input/observations', json=[observation], headers=HEADERS)
    assert response.status_code == 200, response.json
    assert response.json['accepted'] == 1
    assert command_count(app) == 0
