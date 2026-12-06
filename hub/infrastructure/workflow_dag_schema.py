"""Explicit optional DAG schema beside the original Workflow authority.

No admission/dispatch is enabled here. The original database steps table is
rebuilt only after a whole-pair prebackup under its writer lock.
"""
from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from pathlib import Path

from hub.domain.workflow_errors import WorkflowPersistenceError
from hub.platform.artifact_lock import artifact_snapshot_barrier

READER_VERSION = 17
_TEMP_STEPS = 'workflow_dag_steps_migration'
_INBOX_COLUMN = 'state_entry_event_sequence INTEGER NOT NULL DEFAULT 0 CHECK(state_entry_event_sequence>=0)'
_MAX = 9007199254740991


class WorkflowDagSchemaError(WorkflowPersistenceError):
    """Bounded errors without SQL, paths, or snapshot content."""


def _integer(name, minimum=0):
    return f"CHECK(typeof({name})='integer' AND {name} BETWEEN {minimum} AND {_MAX})"


def _digest(name):
    return f"CHECK(typeof({name})='text' AND length({name})=64 AND {name} NOT GLOB '*[^0-9a-f]*')"


DDL = {
    'workflow_dag_schema_meta': '''CREATE TABLE workflow_dag_schema_meta (
        singleton INTEGER NOT NULL PRIMARY KEY CHECK(singleton=1),
        schema_version INTEGER NOT NULL CHECK(schema_version>=1),
        minimum_reader_version INTEGER NOT NULL CHECK(minimum_reader_version>=1))''',
    'workflow_dag_edges': f'''CREATE TABLE workflow_dag_edges (
        owner_id TEXT NOT NULL, workspace_id TEXT NOT NULL, workflow_id TEXT NOT NULL,
        consumer_step TEXT NOT NULL, consumer_generation INTEGER NOT NULL {_integer('consumer_generation', 1)},
        producer_step TEXT NOT NULL, producer_generation INTEGER NOT NULL {_integer('producer_generation', 1)},
        definition_digest TEXT NOT NULL {_digest('definition_digest')},
        PRIMARY KEY(owner_id,workflow_id,consumer_step,consumer_generation,producer_step),
        CHECK(consumer_step<>producer_step),
        FOREIGN KEY(owner_id,workspace_id,workflow_id,consumer_step,consumer_generation)
            REFERENCES workflow_steps(owner_id,workspace_id,workflow_id,step_key,generation),
        FOREIGN KEY(owner_id,workspace_id,workflow_id,producer_step,producer_generation)
            REFERENCES workflow_steps(owner_id,workspace_id,workflow_id,step_key,generation))''',
    'workflow_dag_root_reservations': f'''CREATE TABLE workflow_dag_root_reservations (
        owner_id TEXT NOT NULL, workspace_id TEXT NOT NULL, workflow_id TEXT NOT NULL,
        max_tokens INTEGER NOT NULL {_integer('max_tokens')},
        max_requests INTEGER NOT NULL {_integer('max_requests')},
        charged_tokens INTEGER NOT NULL DEFAULT 0 {_integer('charged_tokens')},
        charged_requests INTEGER NOT NULL DEFAULT 0 {_integer('charged_requests')},
        settlement TEXT NOT NULL CHECK(settlement IN ('reserved','unknown','settled')),
        PRIMARY KEY(owner_id,workflow_id),
        FOREIGN KEY(owner_id,workspace_id,workflow_id)
            REFERENCES workflow_runs(owner_id,workspace_id,workflow_id))''',
    'workflow_dag_writer_leases': f'''CREATE TABLE workflow_dag_writer_leases (
        owner_id TEXT NOT NULL, workspace_id TEXT NOT NULL,
        writer_ref_id TEXT NOT NULL, writer_ref_revision INTEGER NOT NULL {_integer('writer_ref_revision', 1)},
        workflow_id TEXT NOT NULL, step_key TEXT NOT NULL,
        generation INTEGER NOT NULL {_integer('generation', 1)},
        dispatch_token TEXT NOT NULL UNIQUE REFERENCES workflow_dispatches(token),
        state TEXT NOT NULL CHECK(state IN ('held','isolated','released')),
        PRIMARY KEY(owner_id,workflow_id,step_key,generation),
        FOREIGN KEY(owner_id,workspace_id,workflow_id,step_key,generation)
            REFERENCES workflow_steps(owner_id,workspace_id,workflow_id,step_key,generation))''',
}
INDEXES = {
    'idx_workflow_dag_producer': '''CREATE INDEX idx_workflow_dag_producer ON workflow_dag_edges
        (owner_id,workflow_id,producer_step,producer_generation)''',
    'idx_workflow_dag_live_writer': '''CREATE UNIQUE INDEX idx_workflow_dag_live_writer
        ON workflow_dag_writer_leases(owner_id,workspace_id,writer_ref_id)
        WHERE state IN ('held','isolated')''',
}


def _normalise(value):
    if type(value) is not str:
        return None
    parts = re.split(r"('(?:[^']|'')*')", value)
    return ''.join(part if index % 2 else re.sub(r'\s+', '', re.sub(
        r'"([A-Za-z0-9_]+)"', r'\1', part)).lower()
        for index, part in enumerate(parts)).rstrip(';')


def _step_declaration(connection, *, widened):
    # Only the base table and independently versioned inbox ADD COLUMN variant
    # are known. Unknown columns/CHECKs are never silently discarded.
    from .workflow_schema import SCHEMA_STATEMENTS

    base = next(sql for sql in SCHEMA_STATEMENTS if sql.startswith('CREATE TABLE workflow_steps ('))
    inbox = base.replace('updated_at REAL NOT NULL,', 'updated_at REAL NOT NULL, ' + _INBOX_COLUMN + ',')
    if widened:
        base, inbox = (sql.replace('BETWEEN 0 AND 7', 'BETWEEN 0 AND 31') for sql in (base, inbox))
    row = connection.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='workflow_steps'").fetchone()
    if row is None or _normalise(row[0]) not in {_normalise(base), _normalise(inbox)}:
        raise WorkflowDagSchemaError('unsupported_dag_steps_schema')
    return row[0]


def inspect_optional_schema(connection, *, _catalog=None):
    """Validate installed declarations and markers; never create or repair."""
    from .workflow_schema_catalog import read_schema_catalog

    catalog = _catalog if _catalog is not None else read_schema_catalog(connection)
    rows = catalog.containing('workflow_dag')
    main = catalog.has_table('workflow_schema_meta')
    marker = connection.execute('SELECT minimum_reader_version FROM workflow_schema_meta WHERE singleton=1').fetchone() if main else None
    # Reader-21 is an atomic parent contract: predecessor inspectors must not
    # accept a marker that has advanced before the fixed-test leaf is present.
    # Migration keeps the marker at 20 until the leaf is installed, so this
    # guard does not interfere with the additive install transaction.
    if marker is not None and tuple(marker) == (21,) and not catalog.has_table('workflow_fixed_test_schema_meta'):
        raise WorkflowDagSchemaError('incomplete_dag_schema')
    if not rows:
        steps = catalog.table_sql('workflow_steps')
        if (marker is not None and type(marker[0]) is int and marker[0] >= READER_VERSION) or (steps is not None and 'between0and31' in _normalise(steps)):
            raise WorkflowDagSchemaError('incomplete_dag_schema')
        return False
    explicit = [row for row in rows if not row[1].startswith('sqlite_autoindex_')]
    expected = {**DDL, **INDEXES}
    if {row[1] for row in explicit} != set(expected):
        raise WorkflowDagSchemaError('incomplete_dag_schema')
    for kind, name, _table, sql in explicit:
        if kind != ('table' if name in DDL else 'index') or _normalise(sql) != _normalise(expected[name]):
            raise WorkflowDagSchemaError('invalid_dag_schema')
    meta = connection.execute('SELECT singleton,schema_version,minimum_reader_version FROM workflow_dag_schema_meta LIMIT 2').fetchall()
    if len(meta) != 1 or any(type(value) is not int for value in meta[0]) or tuple(meta[0]) != (1, 1, 1):
        raise WorkflowDagSchemaError('unsupported_dag_schema')
    if marker is None or type(marker[0]) is not int or marker[0] not in (READER_VERSION, 18, 19, 20, 21, 22, 23, 24):
        raise WorkflowDagSchemaError('invalid_dag_reader')
    _step_declaration(connection, widened=True)
    _step_objects(connection)
    if marker[0] == 17 and READER_VERSION != 17:
        raise WorkflowDagSchemaError('invalid_dag_reader')
    if marker[0] in (18, 19, 20):
        from .workflow_routing_schema import (
            WorkflowRoutingSchemaError,
            inspect_optional_schema,
        )

        try:
            if not inspect_optional_schema(connection, _catalog=catalog):
                raise WorkflowDagSchemaError('incomplete_dag_reader')
        except WorkflowRoutingSchemaError as exc:
            raise WorkflowDagSchemaError(exc.code) from exc
    return True


def validate_snapshot(connection):
    """Validate optional FK closure for the original whole-pair backup path."""
    if not inspect_optional_schema(connection):
        return False
    for table in DDL:
        if connection.execute(f'PRAGMA foreign_key_check({table})').fetchone() is not None:
            raise WorkflowDagSchemaError('dag_reference_invalid')
    if connection.execute('SELECT 1 FROM workflow_dag_edges e JOIN workflow_runs r '
            'USING(owner_id,workspace_id,workflow_id) WHERE e.definition_digest<>r.definition_digest LIMIT 1').fetchone():
        raise WorkflowDagSchemaError('dag_definition_conflict')
    return True


def _execute(connection, sql, parameters=()):
    return connection.execute(sql, parameters)


def _step_objects(connection):
    rows = connection.execute("SELECT type,name,sql FROM sqlite_master WHERE tbl_name='workflow_steps' AND sql IS NOT NULL AND type IN ('index','trigger') ORDER BY name").fetchall()
    # No registered base trigger exists today. Unknown extension SQL cannot be
    # granted approval merely by replaying it during a migration.
    if {row[1] for row in rows} != {'workflow_current_step', 'workflow_current_order'}:
        raise WorkflowDagSchemaError('unsupported_dag_steps_indexes')
    from .workflow_schema import SCHEMA_STATEMENTS

    for _kind, name, ddl in rows:
        original = next(statement for statement in SCHEMA_STATEMENTS if statement.startswith('CREATE ') and f' {name} ' in statement)
        if _normalise(ddl) != _normalise(original):
            raise WorkflowDagSchemaError('unsupported_dag_steps_indexes')
    return rows


def _source(connection):
    return _step_declaration(connection, widened=False), _step_objects(connection)


def _install(connection):
    if not connection.in_transaction or connection.execute('PRAGMA foreign_keys').fetchone()[0]:
        raise WorkflowDagSchemaError('dag_migration_transaction_required')
    sql, objects = _source(connection)
    position_check = re.compile(r'CHECK\s*\(\s*position\s+BETWEEN\s+0\s+AND\s+7\s*\)', re.IGNORECASE)
    if len(position_check.findall(sql)) != 1:
        raise WorkflowDagSchemaError('unsupported_dag_steps_schema')
    rebuilt = re.sub(r'^CREATE\s+TABLE\s+(?:"workflow_steps"|workflow_steps)\s*\(',
                     'CREATE TABLE ' + _TEMP_STEPS + ' (', sql, count=1, flags=re.IGNORECASE)
    rebuilt = position_check.sub('CHECK(position BETWEEN 0 AND 31)', rebuilt, count=1)
    columns = tuple(row[1] for row in connection.execute('PRAGMA table_info(workflow_steps)'))
    names = ','.join('"' + name + '"' for name in ('rowid', *columns))
    _execute(connection, rebuilt)
    _execute(connection, f'INSERT INTO {_TEMP_STEPS}({names}) SELECT {names} FROM workflow_steps')
    for left, right in ((_TEMP_STEPS, 'workflow_steps'), ('workflow_steps', _TEMP_STEPS)):
        if connection.execute(f'SELECT {names} FROM {left} EXCEPT SELECT {names} FROM {right} LIMIT 1').fetchone() is not None:
            raise WorkflowDagSchemaError('dag_step_copy_conflict')
    _execute(connection, 'DROP TABLE workflow_steps')
    _execute(connection, f'ALTER TABLE {_TEMP_STEPS} RENAME TO workflow_steps')
    for _kind, _name, declaration in objects:
        _execute(connection, declaration)
    for declaration in DDL.values():
        _execute(connection, declaration)
    for declaration in INDEXES.values():
        _execute(connection, declaration)
    _execute(connection, 'INSERT INTO workflow_dag_schema_meta VALUES(1,1,1)')
    _execute(connection, 'UPDATE workflow_schema_meta SET minimum_reader_version=? WHERE singleton=1', (READER_VERSION,))
    if connection.execute('PRAGMA foreign_key_check').fetchone() is not None:
        raise WorkflowDagSchemaError('dag_reference_invalid')
    validate_snapshot(connection)


def migrate(repository, *, enabled=False, artifact_root=None, backup_root=None):
    """Explicit original-DB migration; a false gate still validates installed SQL."""
    if type(enabled) is not bool:
        raise WorkflowDagSchemaError('invalid_dag_migration_gate')
    from .workflow_schema import inspect_schema

    with closing(sqlite3.connect(repository.db_path.as_uri() + '?mode=ro', uri=True, timeout=10)) as reader:
        inspect_schema(reader)
        installed = inspect_optional_schema(reader)
    if not enabled or installed:
        return False
    if artifact_root is None or backup_root is None:
        raise WorkflowDagSchemaError('dag_backup_required')
    from .platform_backup import BackupError, PlatformBackupService

    # FK OFF must precede BEGIN, because replacing a referenced parent table
    # cannot commit even with deferred FK checks. No other connection is changed.
    with artifact_snapshot_barrier(Path(artifact_root)), closing(sqlite3.connect(
            repository.db_path.as_uri() + '?mode=rw', uri=True, timeout=10, isolation_level=None)) as connection:
        connection.execute('PRAGMA foreign_keys=OFF')
        connection.execute('BEGIN IMMEDIATE')
        try:
            inspect_schema(connection)
            if inspect_optional_schema(connection):
                return False
            _source(connection)
            try:
                PlatformBackupService()._create_backup_under_barrier(
                    repository.db_path, Path(artifact_root), Path(backup_root))
            except (BackupError, OSError, sqlite3.Error, TypeError, ValueError) as exc:
                raise WorkflowDagSchemaError('dag_backup_failed') from exc
            _install(connection)
            inspect_schema(connection)
            connection.commit()
        finally:
            if connection.in_transaction:
                connection.rollback()
            connection.execute('PRAGMA foreign_keys=ON')
            if connection.execute('PRAGMA foreign_keys').fetchone()[0] != 1:
                raise WorkflowDagSchemaError('dag_foreign_keys_disabled')
    return True
