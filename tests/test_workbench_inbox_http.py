"""Independent inbox rollout and exact HTTP/account authorization boundaries."""
import sqlite3

import pytest

from hub.bootstrap import create_app
from hub.config import FleetConfig
from hub.domain.workbench_inbox import InboxError

OWNER = 'inbox-owner@example.test'


def config(root, **overrides):
    return FleetConfig.from_root(root, platform_enabled=True, dev_operator=OWNER,
        session_encryption_raw=b'i' * 32, **overrides)


def seed(app, owner=OWNER, suffix='one'):
    repository = app.extensions['fleet']['platform_repository']
    repository.create_conversation(owner, 'conv-' + suffix, title='PRIVATE TITLE', workspace_id=None)
    repository.append_turn(owner, 'conv-' + suffix, 'msg-' + suffix, 'run-' + suffix,
        text='PRIVATE BODY', client_token='token-' + suffix, config_snapshot={}, now=1)
    repository.set_run_state(owner, 'run-' + suffix, 'failed', now=2)
    return repository


def test_gate_off_does_not_construct_or_migrate_inbox(tmp_path, monkeypatch):
    from hub.infrastructure.workbench_inbox_repository import WorkbenchInboxRepository
    monkeypatch.setattr(WorkbenchInboxRepository, '__init__', lambda *a, **k: pytest.fail('inbox opened'))
    app = create_app(config(tmp_path))
    assert app.test_client().get('/api/workbench/inbox').status_code == 404
    assert 'workbench_inbox' not in app.extensions['fleet']['services']
    with sqlite3.connect(app.extensions['fleet']['config'].platform_db) as connection:
        assert not connection.execute("SELECT 1 FROM sqlite_master WHERE name='workbench_inbox_items'").fetchone()


def test_migration_only_is_independent_of_directory_and_keeps_routes_closed(tmp_path):
    app = create_app(config(tmp_path, workbench_inbox_migrations_enabled=True))
    assert app.test_client().get('/api/workbench/inbox').status_code == 404
    assert app.test_client().get('/api/workbench/sessions').status_code == 404
    with sqlite3.connect(app.extensions['fleet']['config'].platform_db) as connection:
        assert connection.execute("SELECT COUNT(*) FROM workbench_inbox_items").fetchone() == (0,)
        assert connection.execute("SELECT COUNT(*) FROM platform_workbench_run_state_entries").fetchone() == (0,)
        assert not connection.execute("SELECT 1 FROM sqlite_master WHERE name='platform_conversation_directory'").fetchone()
    assert len(list((tmp_path / 'state' / 'workbench-migrations').glob('platform-inbox-v1-*/backup.json'))) == 1


def test_unmigrated_enable_fails_closed_without_installing_tables(tmp_path):
    with pytest.raises(InboxError, match='inbox_schema_unsupported'):
        create_app(config(tmp_path, workbench_inbox_enabled=True))
    with sqlite3.connect(tmp_path / 'var' / 'platform' / 'platform.db') as connection:
        assert not connection.execute("SELECT 1 FROM sqlite_master WHERE name='workbench_inbox_items'").fetchone()


def enabled(root, **overrides):
    return create_app(config(root, workbench_inbox_enabled=True,
                            workbench_inbox_migrations_enabled=True, **overrides))


def test_metadata_only_round_trip_read_does_not_resolve_and_open_rechecks_source(tmp_path):
    app = enabled(tmp_path)
    repository = seed(app)
    client = app.test_client()
    response = client.get('/api/workbench/inbox')
    assert response.status_code == 200 and response.headers['Cache-Control'] == 'no-store'
    page = response.json
    assert page['source_status'] == 'ok' and len(page['items']) == 1
    assert 'PRIVATE' not in str(page) and 'run-one' not in str(page) and 'conv-one' not in str(page)
    row = page['items'][0]
    base = '/api/workbench/inbox/' + row['item_id']
    read = client.post(base + '/read', json={'request_id': 'read-one'})
    assert read.status_code == 200 and read.json['state'] == 'read' and not read.json['resolved']
    assert client.post(base + '/read', json={'request_id': 'read-one'}).json == read.json
    assert client.get(base + '/open').json == {'deep_link': '/conversation/conv-one'}
    assert repository.get_run(OWNER, 'run-one')['state'] == 'failed'
    repository.set_run_state(OWNER, 'run-one', 'succeeded', now=3)
    assert client.get('/api/workbench/inbox').json['items'][0]['resolved'] is True
    with repository._connect() as connection:
        connection.execute("UPDATE conversations SET owner_id='other' WHERE conversation_id='conv-one'")
    assert client.get(base + '/open').status_code == 404
    assert client.get('/api/workbench/inbox').json['items'] == []


@pytest.mark.parametrize('query', ['limit=0', 'limit=101', 'limit=true', 'limit=1&limit=2',
    'cursor=/PRIVATE', 'cursor=one&cursor=two', 'kind=native', 'extra=1'])
def test_strict_query_is_rejected_before_source_access(tmp_path, monkeypatch, query):
    app = enabled(tmp_path)
    observer = app.extensions['fleet']['services']['workbench_inbox'].observers['platform']
    monkeypatch.setattr(observer, 'observe', lambda *a, **k: pytest.fail('read before validation'))
    response = app.test_client().get('/api/workbench/inbox?' + query)
    assert response.status_code == 400 and response.headers['Cache-Control'] == 'no-store'
    assert 'PRIVATE' not in str(response.json)


@pytest.mark.parametrize('body', [{}, [], {'request_id': True}, {'request_id': 'one', 'retry': True}])
def test_read_marker_has_strict_shape(tmp_path, body):
    app = enabled(tmp_path)
    seed(app)
    client = app.test_client()
    item = client.get('/api/workbench/inbox').json['items'][0]['item_id']
    assert client.post('/api/workbench/inbox/' + item + '/read', json=body).status_code == 400


def test_account_user_only_owner_platform_endpoints_and_origin_guard(tmp_path):
    app = enabled(tmp_path, accounts={'enabled': True, 'origin': 'http://localhost', 'registration': 'open'})
    store, mail = app.extensions['accounts'], []
    store.issue_code('user@example.test', 'register', 'open', lambda *args: mail.append(args))
    store.complete_code('user@example.test', 'register', mail[-1][2], 'test-password-123!', registration='open')
    token, user = store.login('user@example.test', 'test-password-123!')
    seed(app, OWNER, 'foreign')
    seed(app, user['id'], 'own')
    client = app.test_client()
    client.set_cookie('fleet_session', token)
    assert client.get('/api/workbench/inbox-capabilities').json == {'enabled': True, 'allowed_source_kinds': ['platform']}
    rows = client.get('/api/workbench/inbox').json['items']
    assert len(rows) == 1
    base = '/api/workbench/inbox/' + rows[0]['item_id']
    assert client.get(base + '/open').json == {'deep_link': '/conversation/conv-own'}
    assert client.post(base + '/read', json={'request_id': 'once'}).status_code == 403
    assert client.post(base + '/read', json={'request_id': 'once'}, headers={'Origin': 'http://evil.test'}).status_code == 403
    assert client.post(base + '/read', json={'request_id': 'once'}, headers={'Origin': 'http://localhost'}).status_code == 200
    assert client.post(base + '/open', json={}, headers={'Origin': 'http://localhost'}).status_code == 405
    assert client.get('/api/sessions').status_code in (403, 404)
    with store.connect() as connection:
        connection.execute('UPDATE users SET active=0 WHERE id=?', (user['id'],))
    assert client.get('/api/workbench/inbox').status_code == 401
    with pytest.raises(InboxError, match='forbidden'):
        app.extensions['fleet']['services']['workbench_inbox'].page(user['id'])


def test_inbox_composition_runs_after_optional_source_assembly(tmp_path, monkeypatch):
    from hub.composition import prompt_queue

    class Queue:
        def observe(self, *args, **kwargs):
            raise AssertionError('startup must not scan')

    queue = Queue()

    def wire(app, config):
        app.extensions['fleet']['services']['prompt_queue'] = queue

    monkeypatch.setattr(prompt_queue, 'wire_prompt_queue', wire)
    # Seed the platform recovery unit directly; this injected observer has no
    # source store and must not be used as a migration implementation.
    from hub.infrastructure.platform_db import PlatformRepository
    from hub.infrastructure.workbench_inbox_migration import migrate_platform_inbox
    cfg = config(tmp_path)
    platform = PlatformRepository(cfg.platform_db)
    platform.init()
    cfg.platform_artifact_root.mkdir(parents=True)
    migrate_platform_inbox(platform, enabled=True, artifact_root=cfg.platform_artifact_root,
                           backup_root=tmp_path / 'pre-inbox')
    app = create_app(config(tmp_path, workbench_inbox_enabled=True))
    assert app.extensions['fleet']['services']['workbench_inbox'].observers['queue'] is queue


@pytest.mark.parametrize('gate', ['workbench_inbox_enabled', 'workbench_inbox_migrations_enabled'])
def test_gates_are_strict_and_require_existing_platform_store(tmp_path, gate):
    with pytest.raises(ValueError):
        FleetConfig.from_root(tmp_path, **{gate: True})
    with pytest.raises(ValueError):
        config(tmp_path, **{gate: 'false'})


def test_real_optional_sources_are_assembled_and_observed_without_business_writes(tmp_path):
    from test_workflow_coordinator import make_setup
    from test_workflow_repository import OWNER as WORKFLOW_OWNER

    setup = make_setup(tmp_path)
    cfg = FleetConfig.from_root(tmp_path, platform_enabled=True, platform_db=setup.repository.db_path,
        platform_workflows_enabled=True, session_repositories_enabled=True, supervisor_enabled=True,
        supervisor_signing_raw=bytes(range(32)), supervisor_credentials={'m1': 'test-secret'},
        prompt_queue_enabled=True, dev_operator=WORKFLOW_OWNER, session_encryption_raw=b'i' * 32,
        workbench_inbox_enabled=True, workbench_inbox_migrations_enabled=True)
    app = create_app(cfg)
    services = app.extensions['fleet']['services']
    inbox = services['workbench_inbox']
    assert set(inbox.observers) == {'platform', 'native', 'queue', 'workflow'}
    assert services['sessions'].session_repo.inbox_cursor_key == b'i' * 32
    native = services['sessions'].session_repo
    native.upsert_session({'session_id': 'native-one', 'machine_id': 'm1', 'attempt_id': 'a1',
        'process_group_id': 'g1', 'managed': True, 'agent_family': 'claude', 'capture_quality': 'structured'})
    native.update_agent_state('native-one', 'running', 'hook', 'high', 1)
    native.update_agent_state('native-one', 'unknown', 'hook', 'high', 2)
    for _ in range(3):
        setup.tick()
    setup.platform.set_run_state(WORKFLOW_OWNER, setup.run_id(), 'unknown', now=setup.clock())
    setup.tick()
    seed(app, WORKFLOW_OWNER)
    from test_native_session_inbox import dump
    native_before = dump(native.db_path)
    commands_before = dump(services['prompt_queue'].repository.db_path)
    client = app.test_client()
    page = client.get('/api/workbench/inbox').json
    assert {'native_unknown', 'workflow_unknown', 'platform_failed'} <= {item['notice_class'] for item in page['items']}
    native_item = next(item for item in page['items'] if item['notice_class'] == 'native_unknown')
    assert client.get('/api/workbench/inbox/' + native_item['item_id'] + '/open').json == {
        'deep_link': '/session/native-one?view=chat'}
    workflow_item = next(item for item in page['items'] if item['notice_class'] == 'workflow_unknown')
    assert client.get('/api/workbench/inbox/' + workflow_item['item_id'] + '/open').json == {
        'deep_link': '/assistant?workflow=workflow-a'}
    assert dump(native.db_path) == native_before
    assert dump(services['prompt_queue'].repository.db_path) == commands_before
    for name, marker in ((cfg.session_db, 'session_workbench_inbox_meta'),
                         (cfg.supervisor_command_db, 'supervisor_workbench_inbox_meta')):
        with sqlite3.connect(name) as connection:
            assert connection.execute(f'SELECT * FROM {marker}').fetchall() == [(1, 1, 1)]
    backups = cfg.state_dir / 'workbench-migrations'
    assert len(list(backups.glob('platform-inbox-v1-*/backup.json'))) == 1
    assert len(list(backups.glob('native-inbox-v1-*/manifest.json'))) == 1
    assert len(list(backups.glob('queue-inbox-v1-*/manifest.json'))) == 1
