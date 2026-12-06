"""Exact, additive routing discriminator and bounded legacy scheduler indexes."""
from __future__ import annotations

import hashlib
import re
import sqlite3
from contextlib import closing
from pathlib import Path

from hub.domain.workflow_contract import parse_definition
from hub.domain.workflow_errors import WorkflowPersistenceError, WorkflowValidationError
from hub.domain.workflow_identity import canonical_digest
from hub.platform.artifact_lock import artifact_snapshot_barrier

READER_VERSION = 18
ROUTING_VERSION = 1
_MAX_ROWS = 128
_VERSION_COLUMN = "workflow_definition_version INTEGER NOT NULL DEFAULT 1 CHECK(typeof(workflow_definition_version)='integer' AND workflow_definition_version IN (1,2))"
_AVAILABLE = "max(next_poll_at,coalesce(lease_expires_at,0))"


class WorkflowRoutingSchemaError(WorkflowPersistenceError):
    """Bounded errors without SQL or persisted workflow content."""


META_DDL = '''CREATE TABLE workflow_routing_schema_meta (
    singleton INTEGER NOT NULL PRIMARY KEY CHECK(singleton=1),
    schema_version INTEGER NOT NULL CHECK(schema_version=1),
    minimum_reader_version INTEGER NOT NULL CHECK(minimum_reader_version=18))'''
_SCHEDULABLE = "(execution_state IN ('queued','running','waiting_node','waiting_external','waiting_approval','paused','cancelling') OR (execution_state='unknown' AND reason_code='reconciliation_requested'))"
INDEXES = {
    "workflow_routing_v1_due": "CREATE INDEX workflow_routing_v1_due ON workflow_runs(owner_id,next_poll_at,workflow_id) "
        f"WHERE workflow_definition_version=1 AND {_SCHEDULABLE}",
    "workflow_routing_v1_available": f"CREATE INDEX workflow_routing_v1_available ON workflow_runs(owner_id,{_AVAILABLE},workflow_id) "
        f"WHERE workflow_definition_version=1 AND {_SCHEDULABLE}",
}


def _normalise(value: str | None) -> str:
    parts = re.split(r"('(?:[^']|'')*')", value or "")
    return ''.join(part if index % 2 else re.sub(r'\s+', '', part).lower()
                   for index, part in enumerate(parts)).rstrip(';')


def _objects(connection: sqlite3.Connection):
    return connection.execute(
        "SELECT type,name,tbl_name,sql FROM sqlite_master WHERE "
        "instr(lower(name),'workflow_routing')>0 OR instr(lower(tbl_name),'workflow_routing')>0"
    ).fetchall()


def _check_column(connection: sqlite3.Connection) -> None:
    from .workflow_schema import SCHEMA_STATEMENTS
    columns = connection.execute("PRAGMA table_info(workflow_runs)").fetchall()
    match = [row for row in columns if row[1] == "workflow_definition_version"]
    if len(match) != 1 or tuple(match[0])[2:6] != ('INTEGER', 1, '1', 0):
        raise WorkflowRoutingSchemaError('workflow_routing_column')
    declaration = connection.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='workflow_runs'").fetchone()
    if declaration is None or _normalise(_VERSION_COLUMN) not in _normalise(declaration[0]):
        raise WorkflowRoutingSchemaError('workflow_routing_column')
    original = next(sql for sql in SCHEMA_STATEMENTS if sql.startswith('CREATE TABLE workflow_runs ('))
    expected = original.replace('updated_at REAL NOT NULL,', 'updated_at REAL NOT NULL, ' + _VERSION_COLUMN + ',')
    if _normalise(declaration[0]) != _normalise(expected):
        raise WorkflowRoutingSchemaError('workflow_routing_column')


def _validate_rows(connection: sqlite3.Connection) -> None:
    last = ""
    while True:
        rows = connection.execute(
            "SELECT workflow_id,owner_id,workspace_id,definition_snapshot,definition_digest,workflow_definition_version,"
            "conversation_id,request_digest "
            "FROM workflow_runs WHERE workflow_id>? ORDER BY workflow_id LIMIT ?", (last, _MAX_ROWS),
        ).fetchall()
        if not rows:
            return
        for row in rows:
            try:
                definition = parse_definition(bytes(row[3]))
            except (WorkflowValidationError, TypeError, ValueError):
                raise WorkflowRoutingSchemaError('workflow_routing_definition') from None
            if (type(row[5]) is not int
                    or row[5] != getattr(definition, "schema_version", 1)
                    or hashlib.sha256(definition.snapshot).hexdigest() != row[4]
                    or definition.snapshot != bytes(row[3])
                    or row[7] != canonical_digest({'workspace_id': row[2], 'conversation_id': row[6],
                        'definition_digest': row[4]})):
                raise WorkflowRoutingSchemaError('workflow_routing_discriminator')
            steps = connection.execute(
                "SELECT step_key,generation,position,is_current,contract_snapshot FROM workflow_steps "
                "WHERE owner_id=? AND workflow_id=? AND is_current=1 ORDER BY position LIMIT 33",
                (row[1], row[0]),
            ).fetchall()
            expected = tuple(item.step_key for item in definition.steps)
            if (len(steps) != len(expected) or tuple(item[0] for item in steps) != expected
                    or tuple(item[2] for item in steps) != tuple(range(len(expected)))
                    or any(type(item[1]) is not int or item[1] < 1 for item in steps)):
                raise WorkflowRoutingSchemaError('workflow_routing_step_closure')
            if row[5] == 2:
                _validate_dag_history(connection, row[1], row[0], definition)
        last = rows[-1][0]


def _validate_dag_history(connection, owner, workflow, definition):
    # This is an offline backup/migration validator, never a scheduler scan.
    from .workflow_dag_repository import WorkflowDagRepository
    WorkflowDagRepository._current_steps(connection, owner, workflow, definition)
    after = ('', 0)
    while True:
        rows = connection.execute("SELECT step_key,generation,position,kind,state,validation_state,reason_code,"
            "resolved_digest,contract_snapshot,active_deadline,wait_deadline FROM workflow_steps "
            "WHERE owner_id=? AND workflow_id=? AND (step_key>? OR (step_key=? AND generation>?)) "
            "ORDER BY step_key,generation LIMIT ?", (owner, workflow, after[0], after[0], after[1], _MAX_ROWS)).fetchall()
        if not rows:
            return
        WorkflowDagRepository._validate_steps(definition, rows, current=False)
        after = (WorkflowDagRepository._field(rows[-1], 'step_key', 0),
                 WorkflowDagRepository._field(rows[-1], 'generation', 1))


def inspect_optional_schema(connection: sqlite3.Connection, *, _catalog=None) -> bool:
    """Validate the complete routing seam; never create, repair, or infer it."""
    from .workflow_schema_catalog import read_schema_catalog

    catalog = _catalog if _catalog is not None else read_schema_catalog(connection)
    rows = catalog.containing('workflow_routing')
    marker_table = catalog.has_table('workflow_schema_meta')
    marker = connection.execute("SELECT minimum_reader_version FROM workflow_schema_meta WHERE singleton=1").fetchone() if marker_table else None
    if marker is not None and tuple(marker) == (21,) and not catalog.has_table('workflow_fixed_test_schema_meta'):
        raise WorkflowRoutingSchemaError('incomplete_workflow_routing_schema')
    columns = connection.execute("PRAGMA table_info(workflow_runs)").fetchall() if catalog.has_table('workflow_runs') else []
    has_column = any(row[1] == 'workflow_definition_version' for row in columns)
    if not rows:
        if has_column or (marker is not None and type(marker[0]) is int and marker[0] >= READER_VERSION):
            raise WorkflowRoutingSchemaError('incomplete_workflow_routing_schema')
        return False
    explicit = {row[1]: row for row in rows if not row[1].startswith('sqlite_autoindex_')}
    expected_names = {'workflow_routing_schema_meta', *INDEXES}
    if set(explicit) != expected_names:
        raise WorkflowRoutingSchemaError('incomplete_workflow_routing_schema')
    meta = explicit['workflow_routing_schema_meta']
    if meta[0] != 'table' or _normalise(meta[3]) != _normalise(META_DDL):
        raise WorkflowRoutingSchemaError('invalid_workflow_routing_schema')
    for name, declaration in INDEXES.items():
        item = explicit[name]
        if item[0] != 'index' or item[2] != 'workflow_runs' or _normalise(item[3]) != _normalise(declaration):
            raise WorkflowRoutingSchemaError('invalid_workflow_routing_schema')
    _check_column(connection)
    meta_rows = connection.execute('SELECT singleton,schema_version,minimum_reader_version FROM workflow_routing_schema_meta LIMIT 2').fetchall()
    if len(meta_rows) != 1 or tuple(meta_rows[0]) != (1, ROUTING_VERSION, READER_VERSION):
        raise WorkflowRoutingSchemaError('unsupported_workflow_routing_schema')
    if marker is None or type(marker[0]) is not int or marker[0] not in (READER_VERSION, 19, 20, 21, 22, 23, 24):
        raise WorkflowRoutingSchemaError('invalid_workflow_routing_reader')
    from .workflow_isolation_schema import WorkflowIsolationSchemaError
    from .workflow_isolation_schema import (
        inspect_optional_schema as inspect_isolation_schema,
    )

    try:
        isolation = inspect_isolation_schema(connection, _catalog=catalog)
        if marker[0] in (19, 20) and not isolation:
            raise WorkflowRoutingSchemaError('incomplete_workflow_isolation_schema')
    except WorkflowIsolationSchemaError as exc:
        raise WorkflowRoutingSchemaError(exc.code) from exc
    return True


def validate_snapshot(connection: sqlite3.Connection) -> bool:
    """Offline complete row closure; runtime routing inspection stays bounded."""
    if not inspect_optional_schema(connection):
        return False
    _validate_rows(connection)
    return True


def _execute(connection: sqlite3.Connection, sql: str, params=()):
    return connection.execute(sql, params)


def _install(connection: sqlite3.Connection) -> None:
    if not connection.in_transaction or connection.execute('PRAGMA foreign_keys').fetchone()[0]:
        raise WorkflowRoutingSchemaError('workflow_routing_transaction_required')
    if inspect_optional_schema(connection):
        raise WorkflowRoutingSchemaError('workflow_routing_already_installed')
    from .workflow_schema import inspect_schema

    metadata = inspect_schema(connection)
    if metadata is None or metadata['minimum_reader_version'] != 17:
        raise WorkflowRoutingSchemaError('workflow_routing_predecessor_required')
    _check_column_absent(connection)
    _validate_legacy_rows(connection)
    _execute(connection, 'ALTER TABLE workflow_runs ADD COLUMN ' + _VERSION_COLUMN)
    _execute(connection, META_DDL)
    for declaration in INDEXES.values():
        _execute(connection, declaration)
    _execute(connection, 'INSERT INTO workflow_routing_schema_meta VALUES(1,1,18)')
    _execute(connection, 'UPDATE workflow_schema_meta SET minimum_reader_version=18 WHERE singleton=1')
    if connection.execute('PRAGMA foreign_key_check').fetchone() is not None:
        raise WorkflowRoutingSchemaError('workflow_routing_reference_invalid')
    inspect_optional_schema(connection)
    _validate_rows(connection)


def _check_column_absent(connection: sqlite3.Connection) -> None:
    if any(row[1] == 'workflow_definition_version' for row in connection.execute('PRAGMA table_info(workflow_runs)')):
        raise WorkflowRoutingSchemaError('incomplete_workflow_routing_schema')


def _validate_legacy_rows(connection: sqlite3.Connection) -> None:
    last = ""
    while True:
        rows = connection.execute(
            "SELECT workflow_id,definition_snapshot,definition_digest FROM workflow_runs WHERE workflow_id>? ORDER BY workflow_id LIMIT ?",
            (last, _MAX_ROWS),
        ).fetchall()
        if not rows:
            return
        for row in rows:
            try:
                definition = parse_definition(bytes(row[1]))
            except (WorkflowValidationError, TypeError, ValueError):
                raise WorkflowRoutingSchemaError('workflow_routing_definition') from None
            if getattr(definition, "schema_version", 1) != 1 or definition.snapshot != bytes(row[1]) or hashlib.sha256(definition.snapshot).hexdigest() != row[2]:
                raise WorkflowRoutingSchemaError('workflow_routing_legacy_conflict')
        last = rows[-1][0]


def migrate(repository, *, enabled=False, artifact_root=None, backup_root=None) -> bool:
    """Install reader 18 routing only after an explicit full-pair prebackup."""
    if type(enabled) is not bool:
        raise WorkflowRoutingSchemaError('invalid_workflow_routing_gate')
    from .workflow_schema import inspect_schema

    try:
        with closing(sqlite3.connect(repository.db_path.as_uri() + '?mode=ro', uri=True, timeout=10)) as reader:
            reader.row_factory = sqlite3.Row
            inspect_schema(reader)
            installed = inspect_optional_schema(reader)
        if not enabled or installed:
            return False
        if artifact_root is None or backup_root is None:
            raise WorkflowRoutingSchemaError('workflow_routing_backup_required')
        from .platform_backup import BackupError, PlatformBackupService

        with artifact_snapshot_barrier(Path(artifact_root)), closing(sqlite3.connect(
                repository.db_path.as_uri() + '?mode=rw', uri=True, timeout=10, isolation_level=None)) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute('PRAGMA foreign_keys=OFF')
            connection.execute('BEGIN IMMEDIATE')
            try:
                inspect_schema(connection)
                if inspect_optional_schema(connection):
                    return False
                _validate_legacy_rows(connection)
                try:
                    PlatformBackupService()._create_backup_under_barrier(repository.db_path, Path(artifact_root), Path(backup_root))
                except (BackupError, OSError, sqlite3.Error, TypeError, ValueError) as exc:
                    raise WorkflowRoutingSchemaError('workflow_routing_backup_failed') from exc
                _install(connection)
                inspect_schema(connection)
                connection.commit()
            finally:
                if connection.in_transaction:
                    connection.rollback()
                connection.execute('PRAGMA foreign_keys=ON')
                if connection.execute('PRAGMA foreign_keys').fetchone()[0] != 1:
                    raise WorkflowRoutingSchemaError('workflow_routing_foreign_keys_disabled')
        return True
    except WorkflowRoutingSchemaError:
        raise
    except Exception as exc:
        if isinstance(exc, (sqlite3.Error, OSError, ValueError, TypeError)):
            raise WorkflowRoutingSchemaError('workflow_routing_migration_failed') from exc
        raise
