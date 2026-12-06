"""Explicit reader-23 migration through the original whole-pair backup owner."""
from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

from hub.platform.artifact_lock import artifact_snapshot_barrier


def migrate(repository, *, enabled=False, artifact_root=None, backup_root=None,
            fixed_test_command_public_key=None, fixed_test_source_command_public_key=None) -> bool:
    from .platform_backup import BackupError, PlatformBackupService
    from .workflow_fixed_test_qualification_schema import (
        WorkflowFixedTestQualificationSchemaError,
        _install_in_writer,
        inspect_optional_schema,
        validate_snapshot,
    )
    from .workflow_schema import WorkflowSchemaError, inspect_schema

    def fail(code):
        raise WorkflowFixedTestQualificationSchemaError(code)

    if type(enabled) is not bool:
        fail("invalid_fixed_test_qualification_migration_gate")
    try:
        with closing(sqlite3.connect(repository.db_path.as_uri() + "?mode=ro", uri=True,
                                     timeout=10, isolation_level=None)) as reader:
            reader.row_factory = sqlite3.Row
            reader.execute("PRAGMA foreign_keys=ON")
            reader.execute("PRAGMA query_only=ON")
            reader.execute("BEGIN")
            metadata = inspect_schema(reader)
            present = inspect_optional_schema(reader)
        if not enabled or present:
            return False
        if metadata is None or metadata["minimum_reader_version"] != 22:
            fail("fixed_test_qualification_predecessor_required")
        if artifact_root is None or backup_root is None:
            fail("fixed_test_qualification_backup_required")
        with artifact_snapshot_barrier(Path(artifact_root)), closing(sqlite3.connect(
                repository.db_path.as_uri() + "?mode=rw", uri=True, timeout=10,
                isolation_level=None)) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("BEGIN IMMEDIATE")
            try:
                metadata = inspect_schema(connection)
                if inspect_optional_schema(connection):
                    return False
                if metadata is None or metadata["minimum_reader_version"] != 22:
                    fail("fixed_test_qualification_predecessor_required")
                service = PlatformBackupService(
                    fixed_test_command_public_key=fixed_test_command_public_key,
                    fixed_test_source_command_public_key=fixed_test_source_command_public_key,
                )
                try:
                    saved = service._create_backup_under_barrier(
                        repository.db_path, Path(artifact_root), Path(backup_root))
                    if service.inspect_backup(Path(backup_root)) != saved:
                        fail("fixed_test_qualification_backup_failed")
                except (BackupError, OSError, sqlite3.Error, TypeError, ValueError) as exc:
                    raise WorkflowFixedTestQualificationSchemaError(
                        "fixed_test_qualification_backup_failed") from exc
                _install_in_writer(connection)
                changed = connection.execute(
                    "UPDATE main.workflow_schema_meta SET minimum_reader_version=23 "
                    "WHERE singleton=1 AND minimum_reader_version=22"
                ).rowcount
                if changed != 1 or inspect_schema(connection)["minimum_reader_version"] != 23:
                    fail("fixed_test_qualification_reader_conflict")
                if not validate_snapshot(connection):
                    fail("fixed_test_qualification_schema_unavailable")
                if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
                    fail("fixed_test_qualification_reference_invalid")
                connection.commit()
            finally:
                if connection.in_transaction:
                    connection.rollback()
        return True
    except WorkflowFixedTestQualificationSchemaError:
        raise
    except (WorkflowSchemaError, sqlite3.Error, OSError, TypeError, ValueError) as exc:
        raise WorkflowFixedTestQualificationSchemaError(
            "fixed_test_qualification_migration_failed") from exc
