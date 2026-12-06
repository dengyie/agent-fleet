"""Independent W5 assembly never initializes absent Muse credentials."""
from dataclasses import replace
import sqlite3

import pytest

from hub.bootstrap import create_app
from hub.config import FleetConfig
from hub.composition.workbench_muse import wire_workbench_muse  # noqa: F401
from hub.infrastructure.muse_repository import MuseRepository
from hub.infrastructure.platform_db_workbench_muse import WorkbenchMuseRepository

OWNER, KEY = 'owner@example.test', b'm' * 32
PREFIX = '/api/workbench/muse'


def config(root, **changes):
    return FleetConfig.from_root(root, **({'platform_enabled': True, 'dev_operator': OWNER,
        'session_encryption_raw': KEY, 'serve_frontend': False} | changes))


def seed_private(root):
    repository = MuseRepository(root / 'state' / 'muse')
    repository.import_login(OWNER, [{'name': 'hatch_sess', 'value': 'fixture-secret'}], 'a', 'Public')
    return repository


def enabled(root, **changes):
    seed_private(root)
    return create_app(config(root, workbench_muse_enabled=True, workbench_muse_migrations_enabled=True, **changes))


def test_default_off_w5_constructs_no_store_reads_key_or_opens_private_source(tmp_path, monkeypatch):
    from fleet_core.session import crypto
    monkeypatch.setattr(WorkbenchMuseRepository, '__init__', lambda *a, **k: pytest.fail('W5 repository constructed'))
    monkeypatch.setattr(MuseRepository, '_connect', lambda *a, **k: pytest.fail('private lazy init'))
    monkeypatch.setattr(MuseRepository, 'inspect_workbench_receipts', lambda *a, **k: pytest.fail('private W5 read'))
    monkeypatch.setattr(crypto, 'load_encryption_key', lambda *a, **k: pytest.fail('W5 token key read'))
    app = create_app(config(tmp_path))
    assert app.config['WORKBENCH_MUSE_ENABLED'] is False
    assert 'workbench_muse' not in app.extensions['fleet']['services']
    assert not (tmp_path / 'state' / 'muse').exists()
    response = app.test_client().get(PREFIX + '/capabilities')
    assert response.status_code == 404 and response.headers['Cache-Control'] == 'no-store'


@pytest.mark.parametrize('gate', ['workbench_muse_enabled', 'workbench_muse_migrations_enabled'])
def test_w5_gates_are_strict_booleans_requiring_platform(tmp_path, gate):
    for value in ('false', 1, None):
        with pytest.raises(ValueError):
            config(tmp_path, **{gate: value})
    with pytest.raises(ValueError):
        config(tmp_path, platform_enabled=False, **{gate: True})


def test_missing_private_source_never_initialized_by_explicit_migration(tmp_path):
    with pytest.raises(ValueError):
        create_app(config(tmp_path, workbench_muse_migrations_enabled=True))
    assert not (tmp_path / 'state' / 'muse').exists()
    assert not list((tmp_path / 'state' / 'workbench-migrations').glob('*'))
    with sqlite3.connect(tmp_path / 'var' / 'platform' / 'platform.db') as connection:
        assert connection.execute("SELECT 1 FROM sqlite_master WHERE name='workbench_muse_schema_meta'").fetchone() is None


@pytest.mark.parametrize('failure', ['missing-key', 'invalid-key', 'foreign-key', 'backup-error'])
def test_private_migration_failure_cannot_touch_platform_w5_schema_or_backup(tmp_path, monkeypatch, failure):
    repository = seed_private(tmp_path)
    key = repository.directory / 'credentials.key'
    if failure == 'missing-key':
        key.rename(key.with_name('credentials.key.saved'))
    elif failure == 'invalid-key':
        key.write_bytes(b'not-a-valid-key')
    elif failure == 'foreign-key':
        from cryptography.fernet import Fernet
        key.write_bytes(Fernet.generate_key())
    else:
        def fail_backup(*args):
            raise OSError('fixture backup denied')
        monkeypatch.setattr(MuseRepository, '_workbench_backup', fail_backup)
    with pytest.raises(ValueError):
        create_app(config(tmp_path, workbench_muse_migrations_enabled=True))
    assert not list((tmp_path / 'state' / 'workbench-migrations').glob('platform-muse-v1-*'))
    with sqlite3.connect(tmp_path / 'var' / 'platform' / 'platform.db') as connection:
        assert connection.execute("SELECT 1 FROM sqlite_master WHERE name='workbench_muse_schema_meta'").fetchone() is None


def test_migration_only_backs_up_separate_units_without_enabling_w5_or_w1(tmp_path):
    seed_private(tmp_path)
    app = create_app(config(tmp_path, workbench_muse_migrations_enabled=True, session_encryption_raw=None))
    assert app.config['WORKBENCH_MUSE_ENABLED'] is False
    assert 'workbench_muse' not in app.extensions['fleet']['services']
    assert app.test_client().get(PREFIX + '/accounts').status_code == 404
    assert app.test_client().get('/api/workbench/capabilities').status_code == 404
    backups = tmp_path / 'state' / 'workbench-migrations'
    assert len(list(backups.glob('platform-muse-v1-*/backup.json'))) == 1
    assert len(list(backups.glob('private-muse-v1-*/manifest.json'))) == 1
    assert WorkbenchMuseRepository(app.extensions['fleet']['config'].platform_db).inspect()
    assert app.extensions['fleet']['services']['muse'].repository.inspect_workbench_receipts()


def test_enabled_unmigrated_or_missing_token_key_fails_closed(tmp_path):
    seed_private(tmp_path)
    with pytest.raises(ValueError):
        create_app(config(tmp_path, workbench_muse_enabled=True))
    with pytest.raises(ValueError):
        create_app(config(tmp_path, workbench_muse_enabled=True, session_encryption_raw=None))
    assert not list((tmp_path / 'state' / 'workbench-migrations').glob('*'))


def test_enabled_reuses_original_muse_service_and_spawns_no_worker(tmp_path, monkeypatch):
    from hub.application.muse_service import MuseService
    monkeypatch.setattr(MuseService, 'start', lambda *a, **k: pytest.fail('W5 worker started'))
    app = enabled(tmp_path)
    fleet = app.extensions['fleet']
    assert app.config['WORKBENCH_MUSE_ENABLED'] is True
    assert fleet['services']['workbench_muse'].muse is fleet['services']['muse']
    assert fleet['services']['muse'].worker is None
    assert app.test_client().get(PREFIX + '/capabilities').json == {'schema_version': 1, 'enabled': True}
    assert not app.config['WORKBENCH_ENABLED'] and not app.config['WORKBENCH_INBOX_ENABLED']


def test_migrated_private_source_without_key_still_allows_cold_readonly_w5(tmp_path, monkeypatch):
    first = enabled(tmp_path)
    key = tmp_path / 'state' / 'muse' / 'credentials.key'
    key.rename(key.with_name('credentials.key.saved'))
    monkeypatch.setattr(MuseRepository, '_connect', lambda *a, **k: pytest.fail('cold RO reinitialized missing key'))
    restarted = create_app(config(tmp_path, workbench_muse_enabled=True))
    assert restarted.extensions['fleet']['services']['muse'] is not first.extensions['fleet']['services']['muse']
    client = restarted.test_client()
    assert client.get(PREFIX + '/accounts').status_code == 200
    assert not key.exists()


def test_migration_gate_still_requires_private_key_when_private_schema_already_installed(tmp_path):
    repository = seed_private(tmp_path)
    repository.migrate_workbench_receipts(enabled=True, backup_root=tmp_path / 'first-private-backup')
    key = repository.directory / 'credentials.key'
    key.rename(key.with_name('credentials.key.saved'))
    with pytest.raises(ValueError):
        create_app(config(tmp_path, workbench_muse_migrations_enabled=True))
    assert not list((tmp_path / 'state' / 'workbench-migrations').glob('platform-muse-v1-*'))
    with sqlite3.connect(tmp_path / 'var' / 'platform' / 'platform.db') as connection:
        assert connection.execute("SELECT 1 FROM sqlite_master WHERE name='workbench_muse_schema_meta'").fetchone() is None


def test_preflight_platform_optional_schema_failure_cannot_migrate_private_source(tmp_path, monkeypatch):
    repository = seed_private(tmp_path)
    from hub.domain.workbench_muse import MuseWorkbenchError
    def incompatible(*args):
        raise MuseWorkbenchError('muse_schema_unsupported', 503)
    monkeypatch.setattr(WorkbenchMuseRepository, 'inspect', incompatible)
    with pytest.raises(ValueError):
        create_app(config(tmp_path, workbench_muse_migrations_enabled=True))
    assert repository.inspect_workbench_receipts() is False
    assert not list((tmp_path / 'state' / 'workbench-migrations').glob('*'))


def test_migration_units_keep_private_completed_backup_when_platform_migration_fails(tmp_path, monkeypatch):
    repository = seed_private(tmp_path)
    from hub.domain.workbench_muse import MuseWorkbenchError
    from hub.infrastructure import platform_db_workbench_muse
    def failed_platform(*args, **kwargs):
        raise MuseWorkbenchError('muse_backup_failed', 503)
    monkeypatch.setattr(platform_db_workbench_muse, 'migrate_platform_muse', failed_platform)
    with pytest.raises(ValueError):
        create_app(config(tmp_path, workbench_muse_migrations_enabled=True))
    assert repository.inspect_workbench_receipts() is True
    assert len(list((tmp_path / 'state' / 'workbench-migrations').glob('private-muse-v1-*/manifest.json'))) == 1
    with sqlite3.connect(tmp_path / 'var' / 'platform' / 'platform.db') as connection:
        assert connection.execute("SELECT 1 FROM sqlite_master WHERE name='workbench_muse_schema_meta'").fetchone() is None


def test_other_workbench_gates_cannot_enable_w5(tmp_path):
    app = create_app(config(tmp_path, workbench_enabled=True, workbench_migrations_enabled=True,
                            workbench_inbox_enabled=True, workbench_inbox_migrations_enabled=True))
    assert app.test_client().get('/api/workbench/capabilities').status_code == 200
    assert app.test_client().get(PREFIX + '/capabilities').status_code == 404
    assert 'workbench_muse' not in app.extensions['fleet']['services']


def test_production_gate_file_environment_and_explicit_precedence(tmp_path, monkeypatch):
    from hub import web
    seed_private(tmp_path)
    monkeypatch.setattr(web, 'FLEET_HOME', tmp_path)
    (tmp_path / 'fleet-gates.conf').write_text('AGENT_FLEET_PLATFORM_ENABLED=1\n'
        'AGENT_FLEET_WORKBENCH_MUSE_ENABLED=1\nAGENT_FLEET_WORKBENCH_MUSE_MIGRATIONS_ENABLED=1\n', encoding='utf-8')
    app = web.make_app(ingest_token='fixture', dev_operator=OWNER, session_encryption_raw=KEY, serve_frontend=False)
    assert app.test_client().get(PREFIX + '/capabilities').status_code == 200
    monkeypatch.setenv('AGENT_FLEET_WORKBENCH_MUSE_ENABLED', '0')
    monkeypatch.setenv('AGENT_FLEET_WORKBENCH_MUSE_MIGRATIONS_ENABLED', '0')
    off = web.make_app(ingest_token='fixture', dev_operator=OWNER, session_encryption_raw=KEY, serve_frontend=False)
    assert off.test_client().get(PREFIX + '/capabilities').status_code == 404
    explicit = web.make_app(ingest_token='fixture', dev_operator=OWNER, session_encryption_raw=KEY,
                             serve_frontend=False, workbench_muse_enabled=True)
    assert explicit.test_client().get(PREFIX + '/capabilities').status_code == 200


def test_direct_dataclass_dependency_bypass_still_fails_before_w5_io(tmp_path):
    with pytest.raises(ValueError):
        create_app(replace(config(tmp_path, platform_enabled=False), workbench_muse_enabled=True))


@pytest.mark.parametrize('gate', ['workbench_muse_enabled', 'workbench_muse_migrations_enabled'])
def test_direct_dataclass_gate_type_bypass_fails_closed(tmp_path, gate):
    with pytest.raises(ValueError):
        create_app(replace(config(tmp_path), **{gate: 'false'}))


def test_gateoff_all_w5_router_responses_are_no_store_and_no_io(tmp_path):
    app = create_app(config(tmp_path, platform_enabled=False))
    for method, suffix in [('get', ''), ('get', '/accounts'), ('post', '/catalog/refresh'), ('head', '/capabilities')]:
        response = getattr(app.test_client(), method)(PREFIX + suffix)
        assert response.status_code == 404 and response.headers['Cache-Control'] == 'no-store'
    assert not (tmp_path / 'state' / 'muse').exists()
