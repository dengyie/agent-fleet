"""Independent profile rollout gates against the real application assembly."""
from datetime import datetime, timezone
import sqlite3
from pathlib import Path

import pytest

from hub.bootstrap import create_app
from hub.config import FleetConfig
from hub.domain.agent_profiles import ProfileError

OWNER = 'owner@example.test'
ROOT = Path(__file__).resolve().parents[1]


def config(root, **overrides):
    return FleetConfig.from_root(root, dev_operator=OWNER, frontend_dir=ROOT / 'frontend',
        project_whitelist={'m1': ['agent-fleet']}, **overrides)


def tables(app):
    with sqlite3.connect(app.extensions['fleet']['config'].task_db) as connection:
        return {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def test_disabled_profiles_construct_nothing_and_are_independent_of_w1(tmp_path, monkeypatch):
    from hub.infrastructure.agent_profile_repository import AgentProfileRepository
    monkeypatch.setattr(AgentProfileRepository, '__init__', lambda *a, **kw: pytest.fail('disabled profile repository constructed'))
    app = create_app(config(tmp_path, workbench_enabled=True, session_encryption_raw=b'x' * 32))
    client = app.test_client()
    assert client.get('/api/workbench/capabilities').status_code == 200
    assert client.get('/api/workbench/agent-profiles').status_code == 404
    assert client.get('/api/workbench/registered-targets').status_code == 404
    assert client.get('/agent-profiles').status_code == 404
    assert 'agent_profiles' not in tables(app)
    assert 'workbench_profiles' not in app.extensions['fleet']['services']


def test_migration_only_mode_keeps_profile_routes_closed_and_backup_complete(tmp_path):
    app = create_app(config(tmp_path, workbench_profile_migrations_enabled=True))
    assert {'agent_profiles', 'agent_profile_mutations', 'task_profile_snapshots'} <= tables(app)
    assert 'workbench_profiles' not in app.extensions['fleet']['services']
    assert app.test_client().get('/api/workbench/agent-profiles').status_code == 404
    assert list((tmp_path / 'state' / 'workbench-migrations').glob('task-profiles-v1-*/manifest.json'))
    restarted = create_app(config(tmp_path))
    assert 'agent_profiles' in tables(restarted)


def test_enabled_unmigrated_profile_schema_fails_closed(tmp_path):
    with pytest.raises(Exception, match='profile_schema_required'):
        create_app(config(tmp_path, workbench_profiles_enabled=True))
    with sqlite3.connect(tmp_path / 'state' / 'fleet.db') as connection:
        assert connection.execute("SELECT 1 FROM sqlite_master WHERE name='agent_profiles'").fetchone() is None


@pytest.mark.parametrize('gate', ['workbench_profiles_enabled', 'workbench_profile_migrations_enabled'])
def test_profile_gates_fail_closed_when_task_store_init_is_disabled(tmp_path, gate):
    seed = create_app(config(tmp_path, workbench_profile_migrations_enabled=True))
    task_db = seed.extensions['fleet']['config'].task_db
    with sqlite3.connect(task_db) as connection:
        connection.execute("UPDATE task_repository_meta SET value='2' WHERE key='provider_account_schema'")
    with sqlite3.connect(task_db) as connection:
        before = '\n'.join(connection.iterdump())
    backups = set((tmp_path / 'state' / 'workbench-migrations').iterdir())
    degraded = create_app(config(tmp_path))
    assert degraded.config['TASKS_ENABLED'] is False
    assert degraded.test_client().get('/api/tasks').status_code == 503

    with pytest.raises(ProfileError, match='profile_task_atomicity_unavailable') as rejected:
        create_app(config(tmp_path, **{gate: True}))
    assert rejected.value.status == 503
    with sqlite3.connect(task_db) as connection:
        assert '\n'.join(connection.iterdump()) == before
    assert set((tmp_path / 'state' / 'workbench-migrations').iterdir()) == backups


def test_enabled_profile_round_trip_works_with_w1_and_platform_off(tmp_path):
    app = create_app(config(tmp_path, workbench_profiles_enabled=True, workbench_profile_migrations_enabled=True))
    client = app.test_client()
    assert client.get('/api/workbench/capabilities').status_code == 404
    assert client.get('/workbench').status_code == 404
    assert client.get('/agent-profiles').status_code == 200
    targets = client.get('/api/workbench/registered-targets')
    assert targets.status_code == 200
    target = targets.json['targets'][0]
    assert target['families']['codex'] == {'installed': None, 'available': False}
    body = {'client_token': 'create-once', 'profile': {'display_name': 'Native only',
        'registered_project_id': target['registered_project_id'],
        'registered_project_revision': target['registered_project_revision'], 'family': 'codex'}}
    created = client.post('/api/workbench/agent-profiles', json=body)
    assert created.status_code == 201 and created.headers['Cache-Control'] == 'no-store'
    profile = created.json['profile']
    assert client.post('/api/workbench/agent-profiles', json=body).json['profile'] == profile
    launch = {'expected_profile_revision': 1, 'instruction': 'Inspect without running a real model', 'client_token': 'one-task'}
    url = '/api/workbench/agent-profiles/' + profile['profile_id'] + '/launch'
    assert client.post(url, json=launch).json['error'] == 'profile_target_unavailable'
    observations = app.extensions['fleet']['services']['tasks'].observation_repo
    observations.read_current = lambda machine: {'reachable': True,
        'timestamp': datetime.now(timezone.utc).isoformat(), 'agents': {'codex': {'installed': True}}}
    started = client.post(url, json=launch)
    assert started.status_code == 201
    result = started.json
    assert result['profile_snapshot']['execution_mode'] == 'native_only'
    assert client.post(url, json=launch).json['task']['task_id'] == result['task']['task_id']
    recovered = client.get('/api/workbench/agent-profiles/' + profile['profile_id'] + '/launch-receipts/one-task')
    assert recovered.status_code == 200 and recovered.json['task']['task_id'] == result['task']['task_id']
    with sqlite3.connect(app.extensions['fleet']['config'].task_db) as connection:
        assert connection.execute('SELECT count(*) FROM tasks').fetchone()[0] == 1
        assert connection.execute('SELECT count(*) FROM task_profile_snapshots').fetchone()[0] == 1


def test_account_mode_user_denied_and_direct_service_revocation_rechecked(tmp_path):
    app = create_app(config(tmp_path, workbench_profiles_enabled=True, workbench_profile_migrations_enabled=True,
        accounts={'enabled': True, 'origin': 'http://localhost', 'registration': 'open'}))
    accounts, mail = app.extensions['accounts'], []
    accounts.issue_code('user@example.test', 'register', 'open', lambda *args: mail.append(args))
    accounts.complete_code('user@example.test', 'register', mail[-1][2], 'test-password-123!', registration='open')
    token, user = accounts.login('user@example.test', 'test-password-123!')
    client = app.test_client(); client.set_cookie('fleet_session', token)
    assert client.get('/api/workbench/registered-targets').status_code == 403
    assert client.get('/api/workbench/agent-profiles').status_code == 403
    with accounts.connect() as connection:
        connection.execute("UPDATE users SET role='admin' WHERE id=?", (user['id'],))
    assert client.get('/api/workbench/registered-targets').status_code == 200
    service = app.extensions['fleet']['services']['workbench_profiles']
    assert service.list(user['id'])['profiles'] == []
    with accounts.connect() as connection:
        connection.execute("UPDATE users SET role='user' WHERE id=?", (user['id'],))
    with pytest.raises(Exception, match='forbidden'):
        service.list(user['id'])
    assert client.get('/api/workbench/agent-profiles').status_code == 403


@pytest.mark.parametrize('gate', ['workbench_profiles_enabled', 'workbench_profile_migrations_enabled'])
def test_profile_gate_requires_task_store_and_strict_bool(tmp_path, gate):
    with pytest.raises(ValueError):
        config(tmp_path, tasks_enabled=False, **{gate: True})
    with pytest.raises(ValueError):
        config(tmp_path, **{gate: 'false'})


def test_production_entrypoint_reads_profile_gates_from_gate_file(tmp_path, monkeypatch):
    from hub import web
    monkeypatch.setattr(web, 'FLEET_HOME', tmp_path)
    (tmp_path / 'fleet-gates.conf').write_text('AGENT_FLEET_WORKBENCH_PROFILES_ENABLED=1\n'
        'AGENT_FLEET_WORKBENCH_PROFILE_MIGRATIONS_ENABLED=1\n', encoding='utf-8')
    app = web.make_app(ingest_token='fixture-ingest-only', dev_operator=OWNER, project_whitelist={'m1': ['agent-fleet']})
    assert app.test_client().get('/api/workbench/agent-profiles').status_code == 200
    monkeypatch.setenv('AGENT_FLEET_WORKBENCH_PROFILES_ENABLED', '0')
    monkeypatch.setenv('AGENT_FLEET_WORKBENCH_PROFILE_MIGRATIONS_ENABLED', '0')
    assert web.make_app(ingest_token='fixture-ingest-only', dev_operator=OWNER).test_client().get('/api/workbench/agent-profiles').status_code == 404
