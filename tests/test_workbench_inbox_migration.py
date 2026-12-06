"""One frozen platform restore point covers inbox and source evidence schemas."""
import sqlite3

import pytest

from hub.domain.workbench_inbox import InboxError
from hub.infrastructure.platform_backup import PlatformBackupService
from hub.infrastructure.platform_db import PlatformRepository
from hub.infrastructure.platform_run_inbox import inspect_platform_run_inbox_schema
from hub.infrastructure.workbench_inbox_repository import inspect_inbox_schema
from hub.infrastructure.workbench_inbox_migration import migrate_platform_inbox


@pytest.fixture
def store(tmp_path):
    platform = PlatformRepository(tmp_path / 'platform.db')
    platform.init()
    artifacts = tmp_path / 'artifacts'
    artifacts.mkdir()
    return platform, artifacts, tmp_path / 'backup'


def migrate(store, **kwargs):
    platform, artifacts, backup = store
    return migrate_platform_inbox(platform, enabled=True, artifact_root=artifacts,
                                  backup_root=backup, **kwargs)


def test_default_off_performs_no_io(tmp_path):
    with pytest.raises(InboxError, match='inbox_migration_disabled'):
        migrate_platform_inbox(PlatformRepository(tmp_path / 'missing' / 'platform.db'))
    assert not (tmp_path / 'missing').exists()


def test_one_backup_precedes_both_schemas_and_writer_is_frozen(store, monkeypatch):
    platform, _, backup = store
    snapshots = []
    original = PlatformBackupService._create_backup_under_barrier

    def capture(self, db, artifacts, target):
        with sqlite3.connect(db, timeout=0) as other:
            with pytest.raises(sqlite3.OperationalError, match='locked'):
                other.execute("UPDATE meta SET value=value WHERE key='schema_version'")
        snapshots.append(target)
        return original(self, db, artifacts, target)

    monkeypatch.setattr(PlatformBackupService, '_create_backup_under_barrier', capture)
    assert migrate(store) is True
    assert snapshots == [backup]
    with sqlite3.connect(platform.db_path) as connection:
        assert inspect_inbox_schema(connection)
        assert inspect_platform_run_inbox_schema(connection)
        assert connection.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone() == ('3',)
    assert migrate(store) is False
    assert snapshots == [backup]
    with sqlite3.connect(backup / 'platform.db') as connection:
        assert not inspect_inbox_schema(connection, allow_missing=True)
        assert not inspect_platform_run_inbox_schema(connection, allow_missing=True)
    restored = backup.parent / 'restored'
    PlatformBackupService().restore_backup(backup, restored)
    with sqlite3.connect(restored / 'platform.db') as connection:
        assert not inspect_inbox_schema(connection, allow_missing=True)
        assert not inspect_platform_run_inbox_schema(connection, allow_missing=True)


def test_second_schema_fault_rolls_back_first_and_keeps_complete_restore_point(store, monkeypatch):
    from hub.infrastructure import workbench_inbox_migration as module

    def fail(connection):
        raise sqlite3.OperationalError('PRIVATE_PATH')

    monkeypatch.setattr(module, 'apply_platform_run_inbox_schema', fail)
    with pytest.raises(InboxError, match='inbox_migration_failed') as error:
        migrate(store)
    assert 'PRIVATE' not in str(error.value)
    with sqlite3.connect(store[0].db_path) as connection:
        assert not inspect_inbox_schema(connection, allow_missing=True)
        assert not inspect_platform_run_inbox_schema(connection, allow_missing=True)
    assert PlatformBackupService().inspect_backup(store[2])['platform_schema_version'] == 3


def test_backup_failure_never_installs_either_schema(store, monkeypatch):
    def fail(*args):
        raise OSError('PRIVATE_PATH')

    monkeypatch.setattr(PlatformBackupService, '_create_backup_under_barrier', fail)
    with pytest.raises(InboxError, match='inbox_backup_failed'):
        migrate(store)
    with sqlite3.connect(store[0].db_path) as connection:
        assert not inspect_inbox_schema(connection, allow_missing=True)
        assert not inspect_platform_run_inbox_schema(connection, allow_missing=True)


def test_existing_workflow_extension_shares_one_backup_and_transaction(store):
    from hub.infrastructure.workflow_repository import WorkflowRepository
    from hub.infrastructure.workflow_inbox import inspect_workflow_inbox_schema

    WorkflowRepository(store[0].db_path).init()
    assert migrate(store) is True
    with sqlite3.connect(store[0].db_path) as connection:
        assert inspect_workflow_inbox_schema(connection)
    with sqlite3.connect(store[2] / 'platform.db') as connection:
        assert not inspect_workflow_inbox_schema(connection, allow_missing=True)
        assert not inspect_inbox_schema(connection, allow_missing=True)
    restored = store[2].parent / 'workflow-restored'
    PlatformBackupService().restore_backup(store[2], restored)
    with sqlite3.connect(restored / 'platform.db') as connection:
        assert not inspect_workflow_inbox_schema(connection, allow_missing=True)


def test_workflow_schema_failure_rolls_back_all_platform_extensions(store, monkeypatch):
    from hub.infrastructure import workbench_inbox_migration as module
    from hub.infrastructure.workflow_repository import WorkflowRepository

    WorkflowRepository(store[0].db_path).init()

    def fail(connection):
        raise sqlite3.OperationalError('PRIVATE_PATH')

    monkeypatch.setattr(module, 'apply_workflow_inbox_schema', fail)
    with pytest.raises(InboxError, match='inbox_migration_failed'):
        migrate(store)
    with sqlite3.connect(store[0].db_path) as connection:
        assert not inspect_inbox_schema(connection, allow_missing=True)
        assert not inspect_platform_run_inbox_schema(connection, allow_missing=True)
    assert PlatformBackupService().inspect_backup(store[2])['platform_schema_version'] == 3


def test_workflow_reader_is_validated_even_when_inbox_routes_are_disabled(store):
    from hub.infrastructure.platform_db import PlatformRepositoryError

    with sqlite3.connect(store[0].db_path) as connection:
        connection.execute('CREATE TABLE workflow_workbench_future(private TEXT)')
    with pytest.raises(PlatformRepositoryError):
        store[0].init()


@pytest.mark.parametrize('object_name', [
    'workflow_workbench_future', 'platform_workbench_run_future', 'workbench_inbox_future',
])
def test_backup_rejects_unknown_installed_inbox_reader_domains(store, object_name):
    from hub.infrastructure.platform_backup import BackupError

    with sqlite3.connect(store[0].db_path) as connection:
        connection.execute(f'CREATE TABLE {object_name}(private TEXT)')
    with pytest.raises(BackupError):
        PlatformBackupService().create_backup(store[0].db_path, store[1], store[2])


@pytest.mark.parametrize('damage', [
    'CREATE TABLE workbench_inbox_future(private TEXT)',
    'CREATE TABLE platform_workbench_run_future(private TEXT)',
])
def test_schema_drift_after_preflight_is_rejected_before_backup(store, monkeypatch, damage):
    platform = store[0]
    connect = platform._connect

    def raced():
        with sqlite3.connect(platform.db_path) as other:
            other.execute(damage)
        return connect()

    monkeypatch.setattr(platform, '_connect', raced)
    with pytest.raises(InboxError, match='inbox_schema_unsupported'):
        migrate(store)
    assert not store[2].exists()
