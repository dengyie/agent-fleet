"""Reader-23 integration through original migrations and whole-pair backups."""
from __future__ import annotations

import sqlite3

import pytest

from hub.infrastructure.platform_backup import BackupError, PlatformBackupService
from hub.infrastructure.workflow_repository import WorkflowRepositoryError
from hub.infrastructure.workflow_schema import WorkflowSchemaError, inspect_schema
from tests.test_workflow_dag_preparation_migration import installed


def reader22(tmp_path):
    repository, artifacts, artifact = installed(tmp_path)
    assert repository.migrate_workflow_fixed_test(
        enabled=True, artifact_root=artifacts, backup_root=tmp_path / "before-fixed-test",
    )
    assert repository.migrate_workflow_fixed_test_closure(
        enabled=True, artifact_root=artifacts, backup_root=tmp_path / "before-closure",
    )
    return repository, artifacts, artifact


def migrate(repository, artifacts, destination, *, enabled=True):
    return repository.migrate_workflow_fixed_test_qualification(
        enabled=enabled, artifact_root=artifacts, backup_root=destination,
    )


def test_reader23_migration_preserves_predecessor_and_requires_explicit_gate(tmp_path):
    repository, artifacts, _artifact = reader22(tmp_path)
    backup = tmp_path / "before-qualification"
    assert migrate(repository, artifacts, backup, enabled=False) is False
    assert not backup.exists()
    assert migrate(repository, artifacts, backup) is True
    with sqlite3.connect(backup / "platform.db") as connection:
        assert connection.execute(
            "SELECT minimum_reader_version FROM workflow_schema_meta"
        ).fetchone() == (22,)
        assert connection.execute(
            "SELECT name FROM sqlite_master WHERE name=?",
            ("platform_fixed_test_qualification_schema_meta",),
        ).fetchone() is None
    with repository.transaction(write=False) as connection:
        assert inspect_schema(connection)["minimum_reader_version"] == 23
        assert tuple(connection.execute(
            "SELECT singleton,schema_version,minimum_reader_version "
            "FROM platform_fixed_test_qualification_schema_meta"
        ).fetchone()) == (1, 1, 23)
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
    assert migrate(repository, artifacts, backup) is False


def test_reader23_backup_failure_preserves_complete_reader22(tmp_path, monkeypatch):
    repository, artifacts, _artifact = reader22(tmp_path)

    def fail(*_args, **_kwargs):
        raise BackupError("injected")

    monkeypatch.setattr(PlatformBackupService, "_create_backup_under_barrier", fail)
    with pytest.raises(Exception, match="backup"):
        migrate(repository, artifacts, tmp_path / "failed-qualification")
    with repository.transaction(write=False) as connection:
        assert inspect_schema(connection)["minimum_reader_version"] == 22
        assert connection.execute(
            "SELECT name FROM sqlite_master WHERE name=?",
            ("platform_fixed_test_qualification_schema_meta",),
        ).fetchone() is None


@pytest.mark.parametrize("phase", ["leaf-installed", "marker-advanced"])
def test_reader23_partial_migration_rolls_back_catalog_and_retains_prebackup(tmp_path, monkeypatch, phase):
    from hub.infrastructure import workflow_fixed_test_qualification_schema as qualification

    repository, artifacts, _artifact = reader22(tmp_path)
    backup = tmp_path / "before-failed-migration"
    original_install = qualification._install_in_writer

    def fail_after_install(connection):
        original_install(connection)
        raise sqlite3.OperationalError("injected after leaf creation")

    def fail_after_marker(connection):
        assert inspect_schema(connection)["minimum_reader_version"] == 23
        raise sqlite3.OperationalError("injected after marker advance")

    if phase == "leaf-installed":
        monkeypatch.setattr(qualification, "_install_in_writer", fail_after_install)
    else:
        monkeypatch.setattr(qualification, "validate_snapshot", fail_after_marker)
    with pytest.raises(WorkflowRepositoryError, match="migration_failed"):
        migrate(repository, artifacts, backup)
    with repository.transaction(write=False) as connection:
        assert inspect_schema(connection)["minimum_reader_version"] == 22
        assert connection.execute(
            "SELECT name FROM main.sqlite_master WHERE name=?",
            (qualification.META_TABLE,),
        ).fetchone() is None
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
    assert PlatformBackupService().inspect_backup(backup)["workflow"]["minimum_reader_version"] == 22


def test_old_reader_and_future_marker_reject_installed_qualification(tmp_path, monkeypatch):
    repository, artifacts, _artifact = reader22(tmp_path)
    migrate(repository, artifacts, tmp_path / "before-qualification")
    from hub.infrastructure import workflow_schema

    with repository.transaction(write=False) as connection:
        with monkeypatch.context() as patch:
            patch.setattr(workflow_schema, "READER_VERSION", 22)
            with pytest.raises(WorkflowSchemaError, match="unsupported_workflow_schema"):
                inspect_schema(connection)
    with repository.transaction() as connection:
        connection.execute("UPDATE workflow_schema_meta SET minimum_reader_version=24")
        with pytest.raises(WorkflowSchemaError, match="unsupported_workflow_schema"):
            inspect_schema(connection)
        connection.rollback()


@pytest.mark.parametrize("encrypted", [False, True])
def test_reader23_whole_pair_restore_remains_frozen(tmp_path, encrypted):
    repository, artifacts, _artifact = reader22(tmp_path)
    migrate(repository, artifacts, tmp_path / "before-qualification")
    service = PlatformBackupService()
    backup, restored = tmp_path / "qualified-backup", tmp_path / "qualified-restore"
    if encrypted:
        key = b"q" * 32
        service.create_encrypted_backup(repository.db_path, artifacts, backup, key, "qualification")
        service.restore_encrypted_backup(backup, restored, key, expected_key_id="qualification")
    else:
        service.create_backup(repository.db_path, artifacts, backup)
        service.restore_backup(backup, restored)
    with sqlite3.connect(restored / "platform.db") as connection:
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("BEGIN")
        assert inspect_schema(connection) == {
            "schema_version": 1, "minimum_reader_version": 23, "admission_mode": "frozen",
        }
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
    service.inspect_backup(restored)


@pytest.mark.parametrize("mutation", ["downgrade", "missing-meta", "missing-observations"])
def test_partial_or_downgraded_qualification_catalog_is_rejected(tmp_path, mutation):
    repository, artifacts, _artifact = reader22(tmp_path)
    migrate(repository, artifacts, tmp_path / "before-qualification")
    with repository.transaction() as connection:
        if mutation == "downgrade":
            connection.execute("UPDATE workflow_schema_meta SET minimum_reader_version=22")
        elif mutation == "missing-meta":
            connection.execute("DROP TABLE platform_fixed_test_qualification_schema_meta")
        else:
            connection.execute("DROP TABLE platform_fixed_test_qualification_observations")
        with pytest.raises(WorkflowSchemaError):
            inspect_schema(connection)
        connection.rollback()
