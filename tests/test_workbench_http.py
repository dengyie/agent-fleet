"""HTTP gates, account boundary and metadata-only round trips."""
import sqlite3

import pytest

from hub.bootstrap import create_app
from hub.config import FleetConfig

KEY = b'w' * 32
OWNER = 'owner@example.test'


def config(tmp_path, **kwargs):
    return FleetConfig.from_root(tmp_path, platform_enabled=True, dev_operator=OWNER,
        session_encryption_raw=KEY, **kwargs)


def test_gate_off_has_no_routes_service_or_table(tmp_path):
    app = create_app(config(tmp_path))
    assert app.test_client().get('/api/workbench/capabilities').status_code == 404
    assert 'workbench' not in app.extensions['fleet']['services']
    repo = app.extensions['fleet']['platform_repository']
    with sqlite3.connect(repo.db_path) as conn:
        assert conn.execute("SELECT 1 FROM sqlite_master WHERE name='platform_conversation_directory'").fetchone() is None
    assert not (tmp_path / 'var' / 'workbench').exists()


def test_gate_on_without_migration_returns_explicit_unavailable(tmp_path):
    app = create_app(config(tmp_path, workbench_enabled=True))
    client = app.test_client()
    response = client.get('/api/workbench/capabilities')
    assert response.get_json() == {'enabled': True, 'allowed_source_kinds': ['platform'], 'inbox_enabled': False}
    assert response.headers['Cache-Control'] == 'no-store'
    response = client.get('/api/workbench/sessions?kind=platform')
    assert response.status_code == 200
    assert response.get_json() == {'items': [], 'next_cursor': None, 'source_status': 'unavailable', 'partial_sources': ['platform']}
    with sqlite3.connect(app.extensions['fleet']['platform_repository'].db_path) as conn:
        assert conn.execute("SELECT 1 FROM sqlite_master WHERE name='platform_conversation_directory'").fetchone() is None


def test_migration_gate_prebackup_and_public_round_trip(tmp_path):
    app = create_app(config(tmp_path, workbench_enabled=True, workbench_migrations_enabled=True))
    client = app.test_client()
    created = client.post('/api/platform/v1/conversations', json={'title': 'Review'}).get_json()['conversation']
    response = client.get('/api/workbench/sessions?kind=platform&limit=100')
    assert response.status_code == 200
    body = response.get_json(); row = body['items'][0]
    assert row['display_name'] == 'Review' and row['activity_state'] == 'unknown'
    assert created['conversation_id'] not in str(body)
    assert row['deep_link'] == '/workbench?kind=platform&ref=' + row['ref']['id']
    opened = client.get('/api/workbench/sessions/' + row['ref']['id'] + '/open?kind=platform')
    assert opened.get_json() == {'deep_link': '/conversation/' + created['conversation_id']}
    other = client.get('/api/workbench/sessions/' + row['ref']['id'] + '/open?kind=platform',
                       headers={'Cf-Access-Authenticated-User-Email': 'other@example.test'})
    assert other.status_code == 400 and other.get_json()['error'] == 'invalid_ref'
    assert list((tmp_path / 'state' / 'workbench-migrations').glob('*/backup.json'))


def test_migration_can_run_with_route_gate_off(tmp_path):
    app = create_app(config(tmp_path, workbench_migrations_enabled=True))
    assert app.test_client().get('/api/workbench/capabilities').status_code == 404
    assert app.extensions['fleet']['platform_repository'].schema_version() == 3
    assert 'workbench' not in app.extensions['fleet']['services']


def test_workbench_key_is_explicit_and_missing_fails_closed(tmp_path):
    with pytest.raises(ValueError, match='workbench requires explicit encryption key'):
        create_app(FleetConfig.from_root(tmp_path, platform_enabled=True, workbench_enabled=True))
    assert not (tmp_path / 'var' / 'workbench').exists()


@pytest.mark.parametrize('query', ['kind=muse', 'kind=workflow', 'limit=0', 'limit=101', 'limit=wat', 'cursor=/private/token'])
def test_invalid_parameters_are_bounded_errors(tmp_path, query):
    client = create_app(config(tmp_path, workbench_enabled=True)).test_client()
    response = client.get('/api/workbench/sessions?' + query)
    assert response.status_code == 400
    assert '/private/' not in response.get_data(as_text=True)


def test_no_identity_or_foreign_identity_gets_401(tmp_path):
    app = create_app(FleetConfig.from_root(tmp_path, platform_enabled=True, workbench_enabled=True,
                                         session_encryption_raw=KEY))
    assert app.test_client().get('/api/workbench/capabilities').status_code == 401
    client = create_app(config(tmp_path, workbench_enabled=True)).test_client()
    assert client.get('/api/workbench/sessions', headers={'X-Runner-Credential': 'node:secret'}).status_code == 401


def test_account_user_platform_only_and_admin_native_unchanged(tmp_path):
    app = create_app(config(tmp_path, workbench_enabled=True, workbench_migrations_enabled=True,
        session_repositories_enabled=True,
        accounts={'enabled': True, 'origin': 'http://localhost', 'registration': 'open'}))
    store = app.extensions['accounts']; mail = []
    store.issue_code('user@example.test', 'register', 'open', lambda *args: mail.append(args))
    store.complete_code('user@example.test', 'register', mail[-1][2], 'test-password-123!', registration='open')
    token, user = store.login('user@example.test', 'test-password-123!')
    client = app.test_client(); client.set_cookie('fleet_session', token)
    assert client.get('/api/workbench/capabilities').get_json()['allowed_source_kinds'] == ['platform']
    assert client.get('/api/workbench/sessions?kind=platform').status_code == 200
    assert client.get('/api/workbench/sessions?kind=native').status_code == 403
    assert client.get('/api/sessions').status_code == 403
    # Owner filtering is enforced by original platform owner identity.
    repo = app.extensions['fleet']['platform_repository']
    repo.create_conversation(OWNER, 'conv_foreign', title='Foreign', workspace_id=None)
    assert client.get('/api/workbench/sessions?kind=platform').get_json()['items'] == []
    repo.create_conversation(user['id'], 'conv_own', title='Own', workspace_id=None)
    assert client.get('/api/workbench/sessions?kind=platform').get_json()['items'][0]['display_name'] == 'Own'
    with store.connect() as db: db.execute("UPDATE users SET role='admin' WHERE id=?", (user['id'],))
    assert client.get('/api/workbench/capabilities').get_json()['allowed_source_kinds'] == ['platform', 'native']
    assert client.get('/api/workbench/sessions?kind=native').status_code == 200
    assert client.get('/api/sessions').status_code == 200
    # Deactivation is checked for each HTTP request and also direct service use.
    with store.connect() as db: db.execute('UPDATE users SET active=0 WHERE id=?', (user['id'],))
    assert client.get('/api/workbench/capabilities').status_code == 401
    with pytest.raises(Exception) as rejected: app.extensions['fleet']['services']['workbench'].list_sessions(user['id'], 'platform')
    assert rejected.value.code == 'forbidden'


def test_real_native_adapter_bounded_fixture_never_reads_transcript(tmp_path):
    app = create_app(config(tmp_path, workbench_enabled=True, session_repositories_enabled=True))
    sessions = app.extensions['fleet']['services']['sessions']
    repository = sessions.session_repo
    statements = []
    platform = app.extensions['fleet']['platform_repository']
    platform.migrate_workbench_directory(enabled=True,
        artifact_root=_empty_artifacts(tmp_path), backup_root=tmp_path / 'mixed-backup')
    with sqlite3.connect(platform.db_path) as conn:
        conn.executemany('INSERT INTO conversations(conversation_id,owner_id,title) VALUES(?,?,?)', [(f'conv_mix_{i}', OWNER, 'Mixed') for i in range(2500)])
        conn.executemany('INSERT INTO platform_conversation_directory(conversation_id,owner_id,created_at) VALUES(?,?,0)', [(f'conv_mix_{i}', OWNER) for i in range(2500)])
    with sqlite3.connect(repository.db_path) as conn:
        conn.executemany("INSERT INTO sessions(session_id,machine_id,managed,capture_quality,status) VALUES(?,?,0,'best_effort','running')",
            [(f'sess_{i}', 'node_fixture') for i in range(2500)])
        conn.executemany('INSERT INTO session_directory(session_id) VALUES(?)', [(f'sess_{i}',) for i in range(2500)])
    connect = repository._connect
    def traced():
        conn = connect(); conn.set_trace_callback(statements.append); return conn
    repository._connect = traced
    def no_transcript(*args, **kwargs): raise AssertionError('transcript read')
    sessions.transcript_repo.read_events = no_transcript
    client = app.test_client()
    capabilities = client.get('/api/workbench/capabilities').get_json()
    assert capabilities['allowed_source_kinds'] == ['platform', 'native']
    page = client.get('/api/workbench/sessions?kind=native&limit=100').get_json()
    assert len(page['items']) == 49 and page['source_status'] == 'partial'
    assert page['partial_sources'] == ['native']
    assert all('sess_' not in str(item) and 'node_fixture' not in str(item) for item in page['items'])
    assert any('LIMIT 50' in sql and 'session_directory' in sql for sql in statements)
    assert not any('transcript' in sql for sql in statements)
    ref = page['items'][0]['ref']
    assert client.get('/api/workbench/sessions/' + ref['id'] + '/open?kind=native').get_json() == {'deep_link': '/session/sess_2499?view=chat'}
    platform_page = client.get('/api/workbench/sessions?kind=platform&limit=100').get_json()
    assert len(platform_page['items']) == 50
    count = len(page['items'])
    while page['next_cursor']:
        response = client.get('/api/workbench/sessions', query_string={'kind': 'native', 'cursor': page['next_cursor']})
        assert response.status_code == 200
        page = response.get_json()
        assert len(page['items']) <= 49
        count += len(page['items'])
        assert count <= 2500
    assert count == 2500


def test_gate_off_does_not_open_additional_workbench_source(tmp_path, monkeypatch):
    from hub.infrastructure.platform_db import PlatformRepository
    def fail(*args, **kwargs): raise AssertionError('workbench source opened')
    monkeypatch.setattr(PlatformRepository, 'workbench_directory_ready', fail)
    monkeypatch.setattr(PlatformRepository, 'migrate_workbench_directory', fail)
    app = create_app(config(tmp_path))
    assert app.test_client().get('/api/workbench/sessions').status_code == 404


def _empty_artifacts(tmp_path):
    path = tmp_path / 'mixed-artifacts'; path.mkdir()
    return path


def test_production_startup_consumes_independent_workbench_gates(tmp_path, monkeypatch):
    from hub import web
    monkeypatch.setattr(web, 'FLEET_HOME', tmp_path)
    (tmp_path / 'fleet-gates.conf').write_text(
        'AGENT_FLEET_PLATFORM_ENABLED=1\n'
        'AGENT_FLEET_WORKBENCH_ENABLED=1\n'
        'AGENT_FLEET_WORKBENCH_MIGRATIONS_ENABLED=1\n', encoding='utf-8')
    app = web.make_app(ingest_token='test-only-ingest', dev_operator=OWNER,
                       session_encryption_raw=KEY)
    assert app.extensions['fleet']['config'].workbench_enabled is True
    assert app.extensions['fleet']['config'].workbench_migrations_enabled is True
    assert app.test_client().get('/api/workbench/capabilities').status_code == 200
    assert app.extensions['fleet']['platform_repository'].schema_version() == 3
    monkeypatch.setenv('AGENT_FLEET_WORKBENCH_ENABLED', '0')
    monkeypatch.setenv('AGENT_FLEET_WORKBENCH_MIGRATIONS_ENABLED', '0')
    disabled = web.make_app(ingest_token='test-only-ingest', dev_operator=OWNER,
                            session_encryption_raw=KEY)
    assert disabled.test_client().get('/api/workbench/capabilities').status_code == 404
    assert 'workbench' not in disabled.extensions['fleet']['services']
