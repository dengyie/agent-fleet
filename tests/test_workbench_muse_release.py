"""Optional Muse reader obligations hold across startup, backup and rollback."""
import json
import sqlite3

import pytest

from deploy import auto_release as release
from hub.infrastructure.platform_backup import BackupError, PlatformBackupService
from hub.infrastructure.platform_db import PlatformRepository, PlatformRepositoryError
from hub.infrastructure.platform_db_workbench_muse import (
    WorkbenchMuseRepository, apply_workbench_muse_schema,
    inspect_workbench_muse_schema,
)
from tests.test_auto_deploy import NEW, OLD, Hooks, deployment  # noqa: F401

OWNER = 'owner@example.test'
CATALOG_MARKER = 'workbench_muse_schema_meta'
RECEIPT_MARKER = 'muse_workbench_receipt_meta'


def _damage(connection, variant):
    if variant == 'future_object':
        connection.execute('CREATE TABLE workbench_muse_future(private TEXT)')
    elif variant == 'partial_marker':
        connection.execute('CREATE TABLE workbench_muse_schema_meta(singleton INTEGER PRIMARY KEY,'
                           'schema_version INTEGER NOT NULL,minimum_reader_version INTEGER NOT NULL)')
        connection.execute('INSERT INTO workbench_muse_schema_meta VALUES(1,1,1)')
    else:
        apply_workbench_muse_schema(connection)
        if variant == 'future_reader':
            connection.execute('UPDATE workbench_muse_schema_meta SET minimum_reader_version=2')
        elif variant == 'future_schema':
            connection.execute('UPDATE workbench_muse_schema_meta SET schema_version=2')
        elif variant == 'empty_marker':
            connection.execute('DELETE FROM workbench_muse_schema_meta')
        elif variant == 'missing_index':
            connection.execute('DROP INDEX idx_workbench_muse_catalog_owner_account_cursor')
        elif variant == 'missing_trigger':
            connection.execute('DROP TRIGGER workbench_muse_bindings_no_update')
        else:
            raise AssertionError(variant)


@pytest.mark.parametrize('variant', [
    'future_object', 'partial_marker', 'future_reader', 'future_schema',
    'empty_marker', 'missing_index', 'missing_trigger',
])
def test_platform_startup_rejects_installed_unsupported_muse_before_baseline_ddl(tmp_path, variant, monkeypatch):
    path = tmp_path / 'platform.db'
    with sqlite3.connect(path) as connection:
        _damage(connection, variant)
        original_schema = connection.execute('SELECT type,name,sql FROM sqlite_master ORDER BY type,name').fetchall()
    platform = PlatformRepository(path)
    original_connect = platform._connect
    statements = []

    def connect():
        connection = original_connect()
        connection.set_trace_callback(statements.append)
        return connection

    monkeypatch.setattr(platform, '_connect', connect)
    with pytest.raises(PlatformRepositoryError, match='muse_schema_unsupported'):
        platform.init()
    assert not any(sql.lstrip().upper().startswith(('CREATE', 'ALTER', 'INSERT', 'UPDATE', 'DELETE')) for sql in statements)
    with sqlite3.connect(path) as connection:
        assert connection.execute('SELECT type,name,sql FROM sqlite_master ORDER BY type,name').fetchall() == original_schema
        assert connection.execute("SELECT 1 FROM sqlite_master WHERE name='meta'").fetchone() is None


def test_second_startup_reader_inspection_rejects_race_before_baseline(tmp_path, monkeypatch):
    platform = PlatformRepository(tmp_path / 'platform.db')
    original_connect = platform._connect
    writes = []
    raced = []

    def connect():
        connection = original_connect()
        def trace(sql):
            if sql == 'BEGIN IMMEDIATE' and not raced:
                with sqlite3.connect(platform.db_path) as other:
                    _damage(other, 'partial_marker')
                raced.append(True)
            if sql.lstrip().upper().startswith(('CREATE', 'ALTER', 'INSERT', 'UPDATE', 'DELETE')):
                writes.append(sql)
        connection.set_trace_callback(trace)
        return connection

    monkeypatch.setattr(platform, '_connect', connect)
    with pytest.raises(PlatformRepositoryError, match='muse_schema_unsupported'):
        platform.init()
    assert raced == [True] and writes == []
    with sqlite3.connect(platform.db_path) as connection:
        assert connection.execute("SELECT 1 FROM sqlite_master WHERE name='meta'").fetchone() is None


@pytest.mark.parametrize('variant', [
    'future_object', 'partial_marker', 'future_reader', 'future_schema',
    'empty_marker', 'missing_index', 'missing_trigger',
])
def test_platform_backup_refuses_unsupported_muse_even_when_routes_are_off(tmp_path, variant):
    platform = PlatformRepository(tmp_path / 'platform.db')
    platform.init()
    artifacts = tmp_path / 'artifacts'
    artifacts.mkdir()
    with sqlite3.connect(platform.db_path) as connection:
        _damage(connection, variant)
    target = tmp_path / 'backup'
    with pytest.raises(BackupError, match='muse_schema_unsupported'):
        PlatformBackupService().create_backup(platform.db_path, artifacts, target)
    assert not target.exists()


def test_absent_optional_domain_is_not_created_by_startup_or_backup(tmp_path):
    platform = PlatformRepository(tmp_path / 'platform.db')
    platform.init()
    artifacts = tmp_path / 'artifacts'
    artifacts.mkdir()
    backup = tmp_path / 'backup'
    PlatformBackupService().create_backup(platform.db_path, artifacts, backup)
    for path in (platform.db_path, backup / 'platform.db'):
        with sqlite3.connect(path) as connection:
            assert inspect_workbench_muse_schema(connection, allow_missing=True) is False


def test_valid_optional_muse_survives_backup_restore_and_startup(tmp_path):
    platform = PlatformRepository(tmp_path / 'platform.db')
    platform.init()
    with sqlite3.connect(platform.db_path) as connection:
        apply_workbench_muse_schema(connection)
    artifacts = tmp_path / 'artifacts'
    artifacts.mkdir()
    backup, restored = tmp_path / 'backup', tmp_path / 'restored'
    service = PlatformBackupService()
    service.create_backup(platform.db_path, artifacts, backup)
    service.restore_backup(backup, restored)
    PlatformRepository(restored / 'platform.db').init()
    assert WorkbenchMuseRepository(restored / 'platform.db').inspect() is True


@pytest.mark.parametrize('marker', [CATALOG_MARKER, RECEIPT_MARKER])
@pytest.mark.parametrize('column', ['schema_version', 'minimum_reader_version'])
def test_muse_domain_version_row_changes_are_in_release_fingerprint(tmp_path, marker, column):
    path = tmp_path / 'database.db'
    with sqlite3.connect(path) as connection:
        connection.execute(f'CREATE TABLE {marker}(singleton INTEGER PRIMARY KEY,'
                           'schema_version INTEGER NOT NULL,minimum_reader_version INTEGER NOT NULL)')
        connection.execute(f'INSERT INTO {marker} VALUES(1,1,1)')
    before = release.database_schema_fingerprint(path)
    with sqlite3.connect(path) as connection:
        connection.execute(f'UPDATE {marker} SET {column}=2')
    assert release.database_schema_fingerprint(path) != before


@pytest.mark.parametrize('marker', [CATALOG_MARKER, RECEIPT_MARKER])
def test_empty_or_malformed_muse_marker_is_release_drift(tmp_path, marker):
    path = tmp_path / 'database.db'
    with sqlite3.connect(path) as connection:
        connection.execute(f'CREATE TABLE {marker}(singleton INTEGER PRIMARY KEY,'
                           'schema_version INTEGER NOT NULL,minimum_reader_version INTEGER NOT NULL)')
        connection.execute(f'INSERT INTO {marker} VALUES(1,1,1)')
    before = release.database_schema_fingerprint(path)
    with sqlite3.connect(path) as connection:
        connection.execute(f'DELETE FROM {marker}')
    assert release.database_schema_fingerprint(path) != before


def test_catalog_refresh_and_receipt_business_rows_never_trigger_schema_restore(tmp_path):
    path = tmp_path / 'platform.db'
    PlatformRepository(path).init()
    with sqlite3.connect(path) as connection:
        apply_workbench_muse_schema(connection)
    private_path = tmp_path / 'muse.db'
    with sqlite3.connect(private_path) as connection:
        connection.execute(f'CREATE TABLE {RECEIPT_MARKER}(singleton INTEGER PRIMARY KEY,'
                           'schema_version INTEGER NOT NULL,minimum_reader_version INTEGER NOT NULL)')
        connection.execute(f'INSERT INTO {RECEIPT_MARKER} VALUES(1,1,1)')
        connection.execute('CREATE TABLE workbench_muse_receipt_bindings(operation_digest TEXT,request_id_digest TEXT)')
    before = release.database_schema_fingerprint(path)
    private_before = release.database_schema_fingerprint(private_path)
    repository = WorkbenchMuseRepository(path)
    claim = repository.claim_refresh(OWNER, 'account-1', '1', 'request-1', 'a' * 64)
    repository.complete_refresh(OWNER, 'account-1', '1', 'request-1', 'a' * 64, claim['generation'], {
        'items': [{'upstream_session_id': 'session-1', 'display_name': 'Title',
                   'activity_at': None, 'activity_state': 'unknown'}],
        'source_status': 'partial', 'warning_codes': ['upstream_pagination_unverified'],
        'observed_at': '2026-12-02T00:00:00Z', 'complete': False})
    with sqlite3.connect(private_path) as connection:
        connection.execute('INSERT INTO workbench_muse_receipt_bindings VALUES(?,?)', ('b' * 64, 'c' * 64))
    assert release.database_schema_fingerprint(path) == before
    assert release.database_schema_fingerprint(private_path) == private_before


@pytest.mark.parametrize('relative,marker,other_relative', [
    ('var/data.db', CATALOG_MARKER, 'state/muse/muse.db'),
    ('state/muse/muse.db', RECEIPT_MARKER, 'var/data.db'),
])
def test_reader_upgrade_rollback_restores_only_affected_unit_and_preserves_failed_evidence(
        deployment, relative, marker, other_relative):  # noqa: F811
    manager, stage, _ = deployment
    for current in (relative, other_relative):
        with sqlite3.connect(manager.live / current) as connection:
            connection.execute('CREATE TABLE w5_evidence(value TEXT)')
    with sqlite3.connect(manager.live / relative) as connection:
        connection.execute(f'CREATE TABLE {marker}(singleton INTEGER PRIMARY KEY,'
                           'schema_version INTEGER NOT NULL,minimum_reader_version INTEGER NOT NULL)')
        connection.execute(f'INSERT INTO {marker} VALUES(1,1,1)')

    class MuseReaderUpgrade(Hooks):
        def start(self):
            super().start()
            with sqlite3.connect(self.live / relative) as connection:
                if NEW in (self.live / 'RELEASE_ORIGIN').read_text(encoding='utf-8'):
                    connection.execute(f'UPDATE {marker} SET minimum_reader_version=2')
                    connection.execute("INSERT INTO w5_evidence VALUES('new-dispatched-evidence')")
                    with sqlite3.connect(self.live / other_relative) as other:
                        other.execute("INSERT INTO w5_evidence VALUES('unaffected-unit-evidence')")
                elif connection.execute(f'SELECT minimum_reader_version FROM {marker}').fetchone()[0] != 1:
                    raise RuntimeError('unsupported_muse_reader')
        def public_verify(self, sha):
            super().public_verify(sha)
            if sha == NEW:
                raise RuntimeError('public_verify_failed')

    manager.hooks = MuseReaderUpgrade(manager.live)
    with pytest.raises(release.DeployError, match='rolled_back'):
        manager.apply(stage, NEW, '100')
    backup = next(path for path in manager.state.iterdir() if path.is_dir())
    result = json.loads((backup / 'result.json').read_text(encoding='utf-8'))
    assert result['restored_databases'] == [relative]
    with sqlite3.connect(manager.live / relative) as connection:
        assert connection.execute(f'SELECT minimum_reader_version FROM {marker}').fetchone() == (1,)
        assert connection.execute('SELECT value FROM w5_evidence').fetchall() == []
    with sqlite3.connect(backup / 'failed-databases' / relative) as connection:
        assert connection.execute(f'SELECT minimum_reader_version FROM {marker}').fetchone() == (2,)
        assert connection.execute('SELECT value FROM w5_evidence').fetchall() == [('new-dispatched-evidence',)]
    with sqlite3.connect(manager.live / other_relative) as connection:
        assert connection.execute('SELECT value FROM w5_evidence').fetchall() == [('unaffected-unit-evidence',)]
    assert OLD in (manager.live / 'RELEASE_ORIGIN').read_text(encoding='utf-8')
