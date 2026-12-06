"""Freeze platform writers across one backup and all platform W3 installs.

Session and supervisor-command migrations are separate recovery units. Nothing
here opens them or claims a cross-store transaction.
"""
from contextlib import closing
from pathlib import Path
import sqlite3

from hub.domain.workbench_inbox import InboxError
from hub.infrastructure.platform_backup import PlatformBackupService
from hub.infrastructure.platform_db_base import PlatformRepositoryError
from hub.infrastructure.platform_run_inbox import (
    apply_platform_run_inbox_schema, inspect_platform_run_inbox_schema,
)
from hub.infrastructure.workbench_inbox_repository import (
    WorkbenchInboxRepository, inspect_inbox_schema,
)
from hub.infrastructure.workflow_inbox import (
    apply_workflow_inbox_schema, inspect_workflow_inbox_schema,
)
from hub.infrastructure.workflow_repository import WorkflowRepositoryError
from hub.platform.artifact_lock import artifact_snapshot_barrier


def _inspect(connection):
    WorkbenchInboxRepository._base_schema(connection)
    try:
        workflow = inspect_workflow_inbox_schema(connection, allow_missing=True)
        has_workflows = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='workflow_steps'"
        ).fetchone() is not None
        return (inspect_inbox_schema(connection, allow_missing=True),
                inspect_platform_run_inbox_schema(connection, allow_missing=True),
                workflow or not has_workflows)
    except (PlatformRepositoryError, WorkflowRepositoryError):
        raise InboxError('inbox_schema_unsupported', 503) from None


def migrate_platform_inbox(platform, *, enabled=False, artifact_root=None, backup_root=None):
    if enabled is not True:
        raise InboxError('inbox_migration_disabled', 503)
    repository = WorkbenchInboxRepository(platform.db_path)
    try:
        with closing(repository._connect(read_only=True)) as connection:
            if all(_inspect(connection)):
                return False
        if artifact_root is None or backup_root is None:
            raise InboxError('inbox_backup_required', 503)
        # Match publication/GC order: artifact barrier, then DB writer. A
        # separate SQLite backup reader sees the pre-DDL committed snapshot
        # while BEGIN IMMEDIATE prevents a gap between that snapshot and DDL.
        with artifact_snapshot_barrier(Path(artifact_root)):
            with closing(platform._connect()) as connection:
                connection.execute('BEGIN IMMEDIATE')
                try:
                    installed = _inspect(connection)
                    if all(installed):
                        return False
                    platform._inspect_reader_schemas(connection)
                    try:
                        PlatformBackupService()._create_backup_under_barrier(
                            platform.db_path, Path(artifact_root), Path(backup_root))
                    except Exception:
                        raise InboxError('inbox_backup_failed', 503) from None
                    if not installed[0]:
                        repository._apply_schema(connection)
                    if not installed[1]:
                        apply_platform_run_inbox_schema(connection)
                    if not installed[2]:
                        apply_workflow_inbox_schema(connection)
                    _inspect(connection)
                    platform._inspect_reader_schemas(connection)
                    connection.execute('COMMIT')
                    return True
                finally:
                    if connection.in_transaction:
                        connection.execute('ROLLBACK')
    except InboxError:
        raise
    except (sqlite3.Error, PlatformRepositoryError, WorkflowRepositoryError, OSError, TypeError, ValueError):
        raise InboxError('inbox_migration_failed', 503) from None
