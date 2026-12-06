"""Exact reader20 preparation metadata and bounded v2 candidate indexes."""
from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from pathlib import Path

from hub.domain.workflow_errors import WorkflowPersistenceError
from hub.platform.artifact_lock import artifact_snapshot_barrier

READER_VERSION = 20
_AVAILABLE = 'max(next_poll_at,coalesce(lease_expires_at,0))'
_SCHEDULABLE = "(execution_state IN ('queued','running','waiting_node','waiting_external','waiting_approval','paused','cancelling') OR (execution_state='unknown' AND reason_code='reconciliation_requested'))"


class WorkflowPreparationSchemaError(WorkflowPersistenceError):
    """Bounded migration and shape failures."""


DDL = {'workflow_preparation_schema_meta': """CREATE TABLE workflow_preparation_schema_meta (
    singleton INTEGER NOT NULL PRIMARY KEY
        CHECK(typeof(singleton)='integer' AND singleton=1),
    schema_version INTEGER NOT NULL
        CHECK(typeof(schema_version)='integer' AND schema_version=1),
    minimum_reader_version INTEGER NOT NULL
        CHECK(typeof(minimum_reader_version)='integer' AND minimum_reader_version=20)
)"""}
INDEXES = {
    'workflow_preparation_v2_due': 'CREATE INDEX workflow_preparation_v2_due ON workflow_runs(owner_id,next_poll_at,workflow_id) '
        f'WHERE workflow_definition_version=2 AND {_SCHEDULABLE}',
    'workflow_preparation_v2_available': f'CREATE INDEX workflow_preparation_v2_available ON workflow_runs(owner_id,{_AVAILABLE},workflow_id) '
        f'WHERE workflow_definition_version=2 AND {_SCHEDULABLE}',
    'workflow_preparation_command_assoc': "CREATE INDEX workflow_preparation_command_assoc ON platform_commands(owner_id,"
        "(CASE WHEN json_valid(arguments) THEN json_extract(arguments,'$.workflow_id') END),"
        "(CASE WHEN json_valid(arguments) THEN json_extract(arguments,'$.step_key') END),"
        "(CASE WHEN json_valid(arguments) THEN json_extract(arguments,'$.generation') END))",
}


def _rows(connection, sql, parameters=()):
    cursor = connection.execute(sql, parameters)
    try:
        return cursor.fetchall()
    finally:
        cursor.close()


def _one(connection, sql, parameters=()):
    cursor = connection.execute(sql, parameters)
    try:
        return cursor.fetchone()
    finally:
        cursor.close()


def _execute(connection, sql, parameters=()):
    return connection.execute(sql, parameters)


def _normalise(value):
    parts = re.split(r"('(?:[^']|'')*')", value or '')
    return ''.join(part if index % 2 else re.sub(r'\s+', '', part).lower()
        for index, part in enumerate(parts)).rstrip(';')


def _guard_connection(connection, db_path, *, transaction=True):
    if not isinstance(connection, sqlite3.Connection):
        raise WorkflowPreparationSchemaError('invalid_workflow_preparation_transaction')
    databases = _rows(connection, 'PRAGMA database_list')
    main = [row for row in databases if row[1] == 'main']
    foreign = _one(connection, 'PRAGMA foreign_keys')
    if (len(main) != 1 or not main[0][2] or Path(main[0][2]).resolve() != Path(db_path)
            or any(row[1] not in {'main', 'temp'} for row in databases)
            or (transaction and not connection.in_transaction)
            or foreign is None or foreign[0] != 1):
        raise WorkflowPreparationSchemaError('invalid_workflow_preparation_transaction')
    if any(row[1] == 'temp' for row in databases) and _one(
            connection, 'SELECT 1 FROM temp.sqlite_master LIMIT 1') is not None:
        raise WorkflowPreparationSchemaError('invalid_workflow_preparation_transaction')
    if _one(connection, "SELECT value FROM main.meta WHERE key='schema_version'") is None:
        raise WorkflowPreparationSchemaError('invalid_workflow_preparation_transaction')


def _physical_contract(connection):
    expected = [(0, 'singleton', 'INTEGER', 1, None, 1, 0),
        (1, 'schema_version', 'INTEGER', 1, None, 0, 0),
        (2, 'minimum_reader_version', 'INTEGER', 1, None, 0, 0)]
    if [tuple(row) for row in _rows(connection, 'PRAGMA main.table_xinfo(workflow_preparation_schema_meta)')] != expected:
        raise WorkflowPreparationSchemaError('invalid_workflow_preparation_schema')
    columns = {row[1]: row[0] for row in _rows(connection, 'PRAGMA main.table_xinfo(workflow_runs)')}
    if not {'owner_id', 'workflow_id', 'next_poll_at', 'lease_expires_at', 'workflow_definition_version', 'execution_state', 'reason_code'}.issubset(columns):
        raise WorkflowPreparationSchemaError('invalid_workflow_preparation_schema')
    indexes = {row[1]: row for row in _rows(connection, 'PRAGMA main.index_list(workflow_runs)')}
    for name in INDEXES:
        if name == 'workflow_preparation_command_assoc':
            command_columns = {item[1]: item[0] for item in
                _rows(connection, 'PRAGMA main.table_xinfo(platform_commands)')}
            command_indexes = {item[1]: item for item in
                _rows(connection, 'PRAGMA main.index_list(platform_commands)')}
            row = command_indexes.get(name)
            if not {'command_id', 'owner_id', 'arguments'}.issubset(command_columns):
                raise WorkflowPreparationSchemaError('invalid_workflow_preparation_schema')
            if row is None or tuple(row)[2:5] != (0, 'c', 0):
                raise WorkflowPreparationSchemaError('invalid_workflow_preparation_schema')
            info = [tuple(item) for item in _rows(connection, f'PRAGMA main.index_xinfo({name})')]
            expected_info = [(0, command_columns['owner_id'], 'owner_id', 0, 'BINARY', 1),
                (1, -2, None, 0, 'BINARY', 1), (2, -2, None, 0, 'BINARY', 1),
                (3, -2, None, 0, 'BINARY', 1), (4, -1, None, 0, 'BINARY', 0)]
            if info != expected_info:
                raise WorkflowPreparationSchemaError('invalid_workflow_preparation_schema')
            continue
        row = indexes.get(name)
        if row is None or tuple(row)[2:5] != (0, 'c', 1):
            raise WorkflowPreparationSchemaError('invalid_workflow_preparation_schema')
        info = [tuple(item) for item in _rows(connection, f'PRAGMA main.index_xinfo({name})')]
        second = 'next_poll_at' if name.endswith('_due') else None
        expected_info = [(0, columns['owner_id'], 'owner_id', 0, 'BINARY', 1),
            (1, columns[second] if second else -2, second, 0, 'BINARY', 1),
            (2, columns['workflow_id'], 'workflow_id', 0, 'BINARY', 1),
            (3, -1, None, 0, 'BINARY', 0)]
        if info != expected_info:
            raise WorkflowPreparationSchemaError('invalid_workflow_preparation_schema')


def inspect_optional_schema(connection, *, _catalog=None) -> bool:
    from .workflow_schema_catalog import read_schema_catalog
    catalog = _catalog if _catalog is not None else read_schema_catalog(connection)
    objects = catalog.containing('workflow_preparation')
    marker = _one(connection, 'SELECT minimum_reader_version FROM main.workflow_schema_meta WHERE singleton=1') if catalog.has_table('workflow_schema_meta') else None
    if marker is not None and tuple(marker) == (21,) and not catalog.has_table('workflow_fixed_test_schema_meta'):
        raise WorkflowPreparationSchemaError('incomplete_workflow_preparation_schema')
    if marker is not None and (type(marker[0]) is not int or marker[0] > 24):
        raise WorkflowPreparationSchemaError('invalid_workflow_preparation_reader')
    if not objects:
        if marker is not None and marker[0] in (READER_VERSION, 21, 22, 23, 24):
            raise WorkflowPreparationSchemaError('incomplete_workflow_preparation_schema')
        return False
    expected = {**DDL, **INDEXES}
    explicit = {row[1]: row for row in objects}
    if set(explicit) != set(expected) or len(explicit) != len(expected):
        raise WorkflowPreparationSchemaError('incomplete_workflow_preparation_schema')
    for name, declaration in expected.items():
        row = explicit[name]
        table = name if name in DDL else ('platform_commands' if name == 'workflow_preparation_command_assoc'
                                          else 'workflow_runs')
        if (row[0] != ('table' if name in DDL else 'index') or row[2] != table
                or _normalise(row[3]) != _normalise(declaration)):
            raise WorkflowPreparationSchemaError('invalid_workflow_preparation_schema')
    _physical_contract(connection)
    rows = _rows(connection, 'SELECT singleton,schema_version,minimum_reader_version FROM main.workflow_preparation_schema_meta LIMIT 2')
    if len(rows) != 1 or any(type(value) is not int for value in rows[0]) or tuple(rows[0]) != (1, 1, READER_VERSION):
        raise WorkflowPreparationSchemaError('unsupported_workflow_preparation_schema')
    if marker is None or marker[0] not in (READER_VERSION, 21, 22, 23, 24):
        raise WorkflowPreparationSchemaError('invalid_workflow_preparation_reader')
    return True


def validate_snapshot(connection):
    return inspect_optional_schema(connection)


def migrate(repository, *, enabled=False, artifact_root=None, backup_root=None) -> bool:
    if type(enabled) is not bool:
        raise WorkflowPreparationSchemaError('invalid_workflow_preparation_gate')
    from .workflow_schema import WorkflowSchemaError, inspect_schema
    try:
        with closing(sqlite3.connect(repository.db_path.as_uri() + '?mode=ro', uri=True, timeout=10)) as reader:
            reader.execute('PRAGMA foreign_keys=ON').close()
            _guard_connection(reader, repository.db_path, transaction=False)
            metadata = inspect_schema(reader)
            installed = validate_snapshot(reader)
        if not enabled or installed:
            return False
        if metadata is None or metadata['minimum_reader_version'] != 19:
            raise WorkflowPreparationSchemaError('workflow_preparation_predecessor_required')
        if artifact_root is None or backup_root is None:
            raise WorkflowPreparationSchemaError('workflow_preparation_backup_required')
        from .platform_backup import BackupError, PlatformBackupService
        with artifact_snapshot_barrier(Path(artifact_root)), closing(sqlite3.connect(repository.db_path.as_uri() + '?mode=rw', uri=True, timeout=10, isolation_level=None)) as connection:
            connection.execute('PRAGMA foreign_keys=ON').close()
            connection.execute('BEGIN IMMEDIATE').close()
            try:
                _guard_connection(connection, repository.db_path)
                metadata = inspect_schema(connection)
                if validate_snapshot(connection):
                    return False
                if metadata is None or metadata['minimum_reader_version'] != 19:
                    raise WorkflowPreparationSchemaError('workflow_preparation_predecessor_required')
                command_columns = {row[1] for row in _rows(connection,
                    'PRAGMA main.table_xinfo(platform_commands)')}
                if not {'command_id', 'owner_id', 'arguments'}.issubset(command_columns):
                    raise WorkflowPreparationSchemaError('workflow_preparation_command_schema_required')
                service = PlatformBackupService()
                try:
                    created = service._create_backup_under_barrier(repository.db_path, Path(artifact_root), Path(backup_root))
                    if service.inspect_backup(Path(backup_root)) != created:
                        raise WorkflowPreparationSchemaError('workflow_preparation_backup_failed')
                except (BackupError, OSError, sqlite3.Error, TypeError, ValueError) as exc:
                    raise WorkflowPreparationSchemaError('workflow_preparation_backup_failed') from exc
                for declaration in (*DDL.values(), *INDEXES.values()):
                    _execute(connection, declaration).close()
                _execute(connection, 'INSERT INTO workflow_preparation_schema_meta VALUES(1,1,20)').close()
                cursor = _execute(connection, 'UPDATE workflow_schema_meta SET minimum_reader_version=20 WHERE singleton=1 AND minimum_reader_version=19')
                try:
                    if cursor.rowcount != 1:
                        raise WorkflowPreparationSchemaError('invalid_workflow_preparation_reader')
                finally:
                    cursor.close()
                inspect_schema(connection)
                validate_snapshot(connection)
                if _one(connection, 'PRAGMA main.foreign_key_check') is not None:
                    raise WorkflowPreparationSchemaError('workflow_preparation_reference_invalid')
                _execute(connection, 'COMMIT').close()
            finally:
                if connection.in_transaction:
                    connection.rollback()
        return True
    except WorkflowPreparationSchemaError:
        raise
    except WorkflowSchemaError as exc:
        raise WorkflowPreparationSchemaError(exc.code) from exc
    except (sqlite3.Error, OSError, ValueError, TypeError) as exc:
        raise WorkflowPreparationSchemaError('workflow_preparation_migration_failed') from exc
