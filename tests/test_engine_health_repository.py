"""Original-platform health observations: explicit schema and authenticated facts."""
import json
import sqlite3
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timezone

import pytest

from fleet_core.engine_health import EngineAccountBinding, parse_engine_account_health
from hub.infrastructure.capability_repository import CapabilityRepository
from hub.infrastructure.engine_health_repository import (
    EngineHealthRepository,
    EngineHealthStoreError,
)
from tests.test_capability_reservations import setup_catalog
from tests.test_capability_router import BOOT, OWNER


def health(*, stamp=100, **changes):
    value = {'schema_version': 1, 'family': 'codex', 'account_ref': 'account_a',
        'observed_at': datetime.fromtimestamp(stamp, timezone.utc).isoformat().replace('+00:00', 'Z'),
        'boot_id': 'node_boot_a', 'auth_state': 'ready', 'health_state': 'healthy',
        'quota_state': 'ok', 'active_slots': 0, 'capacity': 3}
    value.update(changes)
    return parse_engine_account_health(value)


def setup_health(tmp_path, *, slots=3, count=2):
    caps, platform, policy, fingerprint, credential, prepared, req = setup_catalog(tmp_path, slots=slots, count=count)
    repo = EngineHealthRepository(caps, boot_id=BOOT)
    artifacts = tmp_path / 'artifacts'
    artifacts.mkdir()
    repo.migrate(enabled=True, backup_root=tmp_path / 'health-backup', artifact_root=artifacts)
    binding = EngineAccountBinding(OWNER, 'node-a', 'codex', 'account_a', '1', 'b' * 64)
    return repo, platform, policy, fingerprint, credential, prepared, req, binding


def record(repo, fingerprint, value=None, *, now=100):
    return repo.record(OWNER, 'node-a', value or health(), credential_fingerprint=fingerprint, now=now)


def test_health_migration_is_explicit_original_store_and_backed_up(tmp_path):
    caps, _, _, _, _, _, _ = setup_catalog(tmp_path)
    repo = EngineHealthRepository(caps, boot_id=BOOT)
    assert repo.migrate() is False
    with pytest.raises(EngineHealthStoreError, match='engine_health_backup_required'):
        repo.migrate(enabled=True)
    artifacts = tmp_path / 'artifacts'
    artifacts.mkdir()
    assert repo.migrate(enabled=True, backup_root=tmp_path / 'backup', artifact_root=artifacts) is True
    assert repo.migrate(enabled=True) is False
    assert (tmp_path / 'backup' / 'platform.db').is_file()
    with sqlite3.connect(tmp_path / 'backup' / 'platform.db') as conn:
        assert conn.execute("SELECT 1 FROM sqlite_master WHERE name='engine_health_schema_meta'").fetchone() is None


def test_report_identity_revision_monotonicity_and_exact_retry_do_not_refresh_freshness(tmp_path):
    repo, _, _, fp, _, _, _, _ = setup_health(tmp_path)
    first = record(repo, fp)
    replay = record(repo, fp, now=110)
    assert replay == first and first.observation.revision == '1' and first.observation.received_s == 100
    second = record(repo, fp, health(stamp=101, quota_state='warning'), now=111)
    assert int(second.observation.revision) > int(first.observation.revision)
    assert second.owner_id == OWNER and second.node_id == 'node-a'
    assert second.credential_fingerprint == fp
    with pytest.raises(EngineHealthStoreError, match='engine_health_report_regressed'):
        record(repo, fp, now=112)
    with pytest.raises(EngineHealthStoreError, match='engine_health_report_conflict'):
        record(repo, fp, health(stamp=101, quota_state='blocked'), now=112)
    with pytest.raises(EngineHealthStoreError, match='credential_revoked'):
        record(repo, 'f' * 64, health(stamp=102), now=112)


def test_new_boot_retires_old_and_hub_restart_requires_new_report(tmp_path):
    repo, _, _, fp, _, _, _, _ = setup_health(tmp_path)
    record(repo, fp)
    current = record(repo, fp, health(stamp=99, boot_id='node_boot_b'), now=101)
    assert current.observation.health.boot_id == 'node_boot_b'
    with pytest.raises(EngineHealthStoreError, match='engine_health_boot_retired'):
        record(repo, fp, health(stamp=102), now=102)
    restarted = EngineHealthRepository(repo.capabilities, boot_id='hub_restart')
    rows = restarted.observations(OWNER, ('node-a',), 'codex')
    assert rows[0].hub_boot_id == BOOT
    fresh = record(restarted, fp, health(stamp=100, boot_id='node_boot_b'), now=103)
    assert fresh.hub_boot_id == 'hub_restart'
    assert int(fresh.observation.revision) > int(current.observation.revision)


@pytest.mark.parametrize('change', ['future', 'index', 'trigger', 'table'])
def test_health_schema_never_repairs_future_partial_or_trigger_declarations(tmp_path, change):
    repo, _, _, fp, _, _, _, _ = setup_health(tmp_path)
    record(repo, fp)
    with sqlite3.connect(repo.db_path) as conn:
        if change == 'future':
            conn.execute('UPDATE engine_health_schema_meta SET schema_version=2')
        elif change == 'index':
            conn.execute('DROP INDEX idx_engine_health_observation_node')
        elif change == 'trigger':
            conn.execute('CREATE TRIGGER engine_health_shadow AFTER INSERT ON engine_health_observations BEGIN SELECT 1; END')
        else:
            conn.execute('CREATE TABLE engine_health_shadow(value TEXT)')
        before = conn.execute("SELECT type,name,sql FROM sqlite_master WHERE name LIKE '%engine_health%' ORDER BY name").fetchall()
    with pytest.raises(EngineHealthStoreError):
        repo.validate_read()
    with pytest.raises(EngineHealthStoreError):
        repo.migrate(enabled=True)
    with sqlite3.connect(repo.db_path) as conn:
        assert conn.execute("SELECT type,name,sql FROM sqlite_master WHERE name LIKE '%engine_health%' ORDER BY name").fetchall() == before


def test_observation_reads_are_bounded_original_mode_ro_and_owner_scoped(tmp_path, monkeypatch):
    repo, _, _, fp, _, _, _, _ = setup_health(tmp_path)
    saved = record(repo, fp)
    original = repo._connect_readonly

    def only_read():
        conn = original()
        assert conn.execute('PRAGMA query_only').fetchone()[0] == 1
        return conn

    monkeypatch.setattr(repo, '_connect_readonly', only_read)
    monkeypatch.setattr(repo.capabilities.workflows, 'transaction', lambda **_: pytest.fail('read opened writable workflow port'))
    assert repo.observations(OWNER, ('node-a',), 'codex') == (saved,)
    assert repo.observations('other@example.test', ('node-a',), 'codex') == ()
    with pytest.raises(EngineHealthStoreError):
        repo.observations(OWNER, tuple(str(i) for i in range(257)), 'codex')
    assert 'token' not in json.dumps(saved.observation.health.payload())
    assert replace(saved.observation, revision='2').digest != saved.observation.digest


@pytest.mark.parametrize('change', ['digest', 'revision', 'identity', 'body'])
def test_observation_corruption_never_becomes_authoritative(tmp_path, change):
    repo, _, _, fp, _, _, _, _ = setup_health(tmp_path)
    record(repo, fp)
    with sqlite3.connect(repo.db_path) as conn:
        if change == 'digest':
            conn.execute("UPDATE engine_health_observations SET digest=?", ('f' * 64,))
        elif change == 'revision':
            conn.execute('UPDATE engine_health_observations SET report_revision=2')
        elif change == 'identity':
            conn.execute("UPDATE engine_health_observations SET account_ref='account_b'")
        else:
            conn.execute('UPDATE engine_health_observations SET snapshot=?', (b'{}',))
    with pytest.raises(EngineHealthStoreError, match='engine_health_observation_corrupt'):
        repo.observations(OWNER, ('node-a',), 'codex')


def test_report_is_bounded_per_node_and_rejects_hub_clock_regression(tmp_path):
    repo, _, _, fp, _, _, _, _ = setup_health(tmp_path)
    first = record(repo, fp)
    with pytest.raises(EngineHealthStoreError, match='engine_health_receipt_regressed'):
        record(repo, fp, health(stamp=101), now=99)
    for index in range(63):
        record(repo, fp, health(account_ref=f'account_{index}'))
    with pytest.raises(EngineHealthStoreError, match='engine_health_account_limit'):
        record(repo, fp, health(account_ref='one_too_many'))
    assert record(repo, fp) == first


def test_existing_optional_health_schema_is_inspected_by_original_capability_startup(tmp_path):
    repo, _, _, _, _, _, _, _ = setup_health(tmp_path)
    with sqlite3.connect(repo.db_path) as conn:
        conn.execute('DROP INDEX idx_engine_health_observation_node')
    with pytest.raises(Exception, match='incomplete_engine_health_schema'):
        CapabilityRepository(repo.capabilities.workflows, boot_id=BOOT).init()


def test_installed_schema_without_gate_never_writes_or_repairs(tmp_path):
    repo, _, _, fp, _, _, _, _ = setup_health(tmp_path)
    record(repo, fp)
    before = repo.db_path.read_bytes()
    assert repo.migrate(enabled=False) is False
    assert repo.db_path.read_bytes() == before


def test_original_backup_validator_rejects_corrupt_installed_health_facts(tmp_path):
    repo, _, _, fp, _, _, _, _ = setup_health(tmp_path)
    record(repo, fp)
    with sqlite3.connect(repo.db_path) as conn:
        conn.execute("UPDATE engine_health_observations SET digest=?", ('f' * 64,))
        with pytest.raises(EngineHealthStoreError, match='engine_health_observation_corrupt'):
            CapabilityRepository.validate_snapshot(conn)


def test_migration_locks_artifacts_before_original_writer_and_uses_held_barrier(tmp_path, monkeypatch):
    import hub.infrastructure.engine_health_repository as module
    from hub.infrastructure.platform_backup import PlatformBackupService

    caps, _, _, _, _, _, _ = setup_catalog(tmp_path)
    repo = EngineHealthRepository(caps, boot_id=BOOT)
    artifacts = tmp_path / 'artifacts'
    artifacts.mkdir()
    original_transaction = caps.workflows.transaction
    original_backup = PlatformBackupService._create_backup_under_barrier
    state = {'barrier': False, 'writer': False}
    order = []

    @contextmanager
    def barrier(path):
        assert path == artifacts
        assert state == {'barrier': False, 'writer': False}
        state['barrier'] = True
        order.append('artifact')
        try:
            yield
        finally:
            assert state['writer'] is False
            state['barrier'] = False

    @contextmanager
    def transaction(**kwargs):
        assert state['barrier'] is True
        with original_transaction(**kwargs) as conn:
            state['writer'] = True
            order.append('writer')
            try:
                yield conn
            finally:
                state['writer'] = False

    def backup(service, *args):
        assert state == {'barrier': True, 'writer': True}
        order.append('backup')
        return original_backup(service, *args)

    monkeypatch.setattr(module, 'artifact_snapshot_barrier', barrier, raising=False)
    monkeypatch.setattr(caps.workflows, 'transaction', transaction)
    monkeypatch.setattr(PlatformBackupService, '_create_backup_under_barrier', backup)
    monkeypatch.setattr(PlatformBackupService, 'create_backup', lambda *_: pytest.fail('migration reacquired artifact barrier'))
    assert repo.migrate(enabled=True, backup_root=tmp_path / 'backup', artifact_root=artifacts) is True
    assert order == ['artifact', 'writer', 'backup']


@pytest.mark.parametrize('failure', ['backup', 'install'])
def test_migration_failure_preserves_exact_original_tables_and_recoverable_backup(tmp_path, monkeypatch, failure):
    import hub.infrastructure.engine_health_repository as module
    from hub.infrastructure.platform_backup import BackupError, PlatformBackupService

    caps, _, _, _, _, _, _ = setup_catalog(tmp_path)
    repo = EngineHealthRepository(caps, boot_id=BOOT)
    artifacts = tmp_path / 'artifacts'
    artifacts.mkdir()
    with sqlite3.connect(repo.db_path) as conn:
        before = '\n'.join(conn.iterdump())
    backup = tmp_path / 'backup'
    if failure == 'backup':
        def failed_backup(*_args):
            raise BackupError('fixture_backup_failure')
        monkeypatch.setattr(PlatformBackupService, '_create_backup_under_barrier', failed_backup)
    else:
        original = module.schema.install

        def failed_install(conn):
            original(conn)
            raise RuntimeError('fixture_install_failure')

        monkeypatch.setattr(module.schema, 'install', failed_install)
    with pytest.raises((EngineHealthStoreError, RuntimeError)):
        repo.migrate(enabled=True, backup_root=backup, artifact_root=artifacts)
    with sqlite3.connect(repo.db_path) as conn:
        assert '\n'.join(conn.iterdump()) == before
    if failure == 'install':
        with sqlite3.connect(backup / 'platform.db') as conn:
            assert '\n'.join(conn.iterdump()) == before
    else:
        assert not backup.exists()
