"""Exact reader-19 isolation observations in the original platform database.

No runtime activation, live filesystem observation or execution permit exists
here. Installation is explicit and follows the original whole-pair prebackup.
"""
from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path

from fleet_core.workflow.contract_types import CatalogRef
from hub.domain.workflow_errors import WorkflowPersistenceError, WorkflowValidationError
from hub.domain.workflow_isolation import (
    DirectoryObjectIdentity,
    DirectoryResourceIdentity,
    IsolationRegistration,
    IsolationTargetBinding,
)
from hub.platform.artifact_lock import artifact_snapshot_barrier

READER_VERSION = 19
_MAX_ROWS = 128


class WorkflowIsolationSchemaError(WorkflowPersistenceError):
    """Bounded failures without SQL, paths or snapshot contents."""


DDL = {
    'workflow_isolation_schema_meta': "CREATE TABLE workflow_isolation_schema_meta (\n    singleton INTEGER NOT NULL PRIMARY KEY\n        CHECK(typeof(singleton)='integer' AND singleton=1),\n    schema_version INTEGER NOT NULL\n        CHECK(typeof(schema_version)='integer' AND schema_version=1),\n    minimum_reader_version INTEGER NOT NULL\n        CHECK(typeof(minimum_reader_version)='integer' AND minimum_reader_version=19)\n)",
    'workflow_isolation_registrations': "CREATE TABLE workflow_isolation_registrations (\n    owner_id TEXT NOT NULL\n        CHECK(typeof(owner_id)='text' AND length(CAST(owner_id AS BLOB)) BETWEEN 1 AND 128),\n    workspace_id TEXT NOT NULL\n        CHECK(typeof(workspace_id)='text' AND length(CAST(workspace_id AS BLOB)) BETWEEN 1 AND 128),\n    isolation_ref_id TEXT NOT NULL\n        CHECK(typeof(isolation_ref_id)='text' AND length(CAST(isolation_ref_id AS BLOB)) BETWEEN 1 AND 128),\n    isolation_ref_revision INTEGER NOT NULL\n        CHECK(typeof(isolation_ref_revision)='integer' AND isolation_ref_revision BETWEEN 1 AND 9007199254740991),\n    mode TEXT NOT NULL\n        CHECK(typeof(mode)='text' AND mode IN ('isolated_writer','serial_writer')),\n    backend TEXT NOT NULL\n        CHECK(typeof(backend)='text' AND backend='directory'),\n    target_key TEXT NOT NULL\n        CHECK(typeof(target_key)='text' AND length(CAST(target_key AS BLOB)) BETWEEN 1 AND 128),\n    adapter_ref_id TEXT NOT NULL\n        CHECK(typeof(adapter_ref_id)='text' AND length(CAST(adapter_ref_id AS BLOB)) BETWEEN 1 AND 128),\n    adapter_ref_revision INTEGER NOT NULL\n        CHECK(typeof(adapter_ref_revision)='integer' AND adapter_ref_revision BETWEEN 1 AND 9007199254740991),\n    policy_ref_id TEXT NOT NULL\n        CHECK(typeof(policy_ref_id)='text' AND length(CAST(policy_ref_id AS BLOB)) BETWEEN 1 AND 128),\n    policy_ref_revision INTEGER NOT NULL\n        CHECK(typeof(policy_ref_revision)='integer' AND policy_ref_revision BETWEEN 1 AND 9007199254740991),\n    workspace_catalog_digest TEXT NOT NULL\n        CHECK(typeof(workspace_catalog_digest)='text' AND length(workspace_catalog_digest)=64\n            AND workspace_catalog_digest NOT GLOB '*[^0-9a-f]*'),\n    target_digest TEXT NOT NULL\n        CHECK(typeof(target_digest)='text' AND length(target_digest)=64\n            AND target_digest NOT GLOB '*[^0-9a-f]*'),\n    resource_key TEXT NOT NULL\n        CHECK(typeof(resource_key)='text' AND length(resource_key)=64\n            AND resource_key NOT GLOB '*[^0-9a-f]*'),\n    resource_snapshot BLOB NOT NULL\n        CHECK(typeof(resource_snapshot)='blob' AND length(resource_snapshot) BETWEEN 1 AND 16384),\n    resource_digest TEXT NOT NULL\n        CHECK(typeof(resource_digest)='text' AND length(resource_digest)=64\n            AND resource_digest NOT GLOB '*[^0-9a-f]*'),\n    registration_snapshot BLOB NOT NULL\n        CHECK(typeof(registration_snapshot)='blob' AND length(registration_snapshot) BETWEEN 1 AND 32768),\n    registration_digest TEXT NOT NULL\n        CHECK(typeof(registration_digest)='text' AND length(registration_digest)=64\n            AND registration_digest NOT GLOB '*[^0-9a-f]*'),\n    PRIMARY KEY(owner_id,workspace_id,isolation_ref_id,isolation_ref_revision),\n    FOREIGN KEY(owner_id,workspace_id) REFERENCES workspaces(owner_id,workspace_id)\n)",
}
INDEXES = {
    'workflow_isolation_resource': 'CREATE INDEX workflow_isolation_resource\n    ON workflow_isolation_registrations(resource_key,owner_id,workspace_id,isolation_ref_id,isolation_ref_revision)',
}

ROW_COLUMNS = (
    "owner_id", "workspace_id", "isolation_ref_id", "isolation_ref_revision",
    "mode", "backend", "target_key", "adapter_ref_id", "adapter_ref_revision",
    "policy_ref_id", "policy_ref_revision", "workspace_catalog_digest", "target_digest",
    "resource_key", "resource_snapshot", "resource_digest", "registration_snapshot", "registration_digest",
)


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
    parts = re.split(r"('(?:[^']|'')*')", value or "")
    return "".join(part if index % 2 else re.sub(r"\s+", "", part).lower()
        for index, part in enumerate(parts)).rstrip(";")


def _guard_connection(connection, db_path, *, transaction=True):
    """Read connection identity without opening TEMP or changing caller state."""
    if not isinstance(connection, sqlite3.Connection):
        raise WorkflowIsolationSchemaError("invalid_workflow_isolation_transaction")
    databases = _rows(connection, "PRAGMA database_list")
    main = [item for item in databases if item[1] == "main"]
    if (len(main) != 1 or not main[0][2] or Path(main[0][2]).resolve() != Path(db_path)
            or any(item[1] not in {"main", "temp"} for item in databases)
            or (transaction and not connection.in_transaction)
            or _one(connection, "PRAGMA foreign_keys")[0] != 1):
        raise WorkflowIsolationSchemaError("invalid_workflow_isolation_transaction")
    # Reading temp.sqlite_master on a fresh connection would attach TEMP. Do it
    # only when database_list already proves that TEMP exists.
    if any(item[1] == "temp" for item in databases) and _one(
            connection, "SELECT 1 FROM temp.sqlite_master LIMIT 1") is not None:
        raise WorkflowIsolationSchemaError("invalid_workflow_isolation_transaction")
    if _one(connection, "SELECT value FROM main.meta WHERE key='schema_version'") is None:
        raise WorkflowIsolationSchemaError("invalid_workflow_isolation_transaction")


def _column_contract(connection):
    for table, names in (("workflow_isolation_schema_meta", (
            "singleton", "schema_version", "minimum_reader_version")),
            ("workflow_isolation_registrations", ROW_COLUMNS)):
        columns = _rows(connection, f"PRAGMA main.table_xinfo({table})")
        integer_names = {"singleton", "schema_version", "minimum_reader_version",
            "isolation_ref_revision", "adapter_ref_revision", "policy_ref_revision"}
        blob_names = {"resource_snapshot", "registration_snapshot"}
        expected = [(index, name, "INTEGER" if name in integer_names else
            "BLOB" if name in blob_names else "TEXT", 1, None,
            (1 if index == 0 else 0) if table.endswith("_meta") else
            (index + 1 if index < 4 else 0), 0) for index, name in enumerate(names)]
        if [tuple(row) for row in columns] != expected:
            raise WorkflowIsolationSchemaError("invalid_workflow_isolation_schema")
    indexes = _rows(connection, "PRAGMA main.index_list(workflow_isolation_registrations)")
    if {(row[1], row[2], row[3], row[4]) for row in indexes} != {
            ("workflow_isolation_resource", 0, "c", 0),
            ("sqlite_autoindex_workflow_isolation_registrations_1", 1, "pk", 0)}:
        raise WorkflowIsolationSchemaError("invalid_workflow_isolation_schema")
    for name, columns in (("workflow_isolation_resource", (
            "resource_key", "owner_id", "workspace_id", "isolation_ref_id", "isolation_ref_revision")),
            ("sqlite_autoindex_workflow_isolation_registrations_1", ROW_COLUMNS[:4])):
        info = _rows(connection, f"PRAGMA main.index_xinfo({name})")
        expected = [(index, ROW_COLUMNS.index(column), column, 0, "BINARY", 1)
            for index, column in enumerate(columns)] + [(len(columns), -1, None, 0, "BINARY", 0)]
        if [tuple(row) for row in info] != expected:
            raise WorkflowIsolationSchemaError("invalid_workflow_isolation_schema")
    foreign = _rows(connection, "PRAGMA main.foreign_key_list(workflow_isolation_registrations)")
    if [tuple(row) for row in foreign] != [
            (0, 0, "workspaces", "owner_id", "owner_id", "NO ACTION", "NO ACTION", "NONE"),
            (0, 1, "workspaces", "workspace_id", "workspace_id", "NO ACTION", "NO ACTION", "NONE")]:
        raise WorkflowIsolationSchemaError("invalid_workflow_isolation_schema")


def inspect_optional_schema(connection, *, _catalog=None) -> bool:
    """Leaf inspection; never call aggregate inspectors or observe live paths."""
    from .workflow_schema_catalog import read_schema_catalog

    catalog = _catalog if _catalog is not None else read_schema_catalog(connection)
    objects = catalog.containing("workflow_isolation")
    marker = _one(connection, "SELECT minimum_reader_version FROM main.workflow_schema_meta WHERE singleton=1"
        ) if catalog.has_table("workflow_schema_meta") else None
    if marker is not None and tuple(marker) == (21,) and not catalog.has_table("workflow_fixed_test_schema_meta"):
        raise WorkflowIsolationSchemaError("incomplete_workflow_isolation_schema")
    if marker is not None and (type(marker[0]) is not int or marker[0] > 24):
        raise WorkflowIsolationSchemaError("invalid_workflow_isolation_reader")
    if not objects:
        if marker is not None and marker[0] in (READER_VERSION, 20, 21, 22, 23, 24):
            raise WorkflowIsolationSchemaError("incomplete_workflow_isolation_schema")
        return False
    expected = {**DDL, **INDEXES}
    explicit = {row[1]: row for row in objects if not row[1].startswith("sqlite_autoindex_")}
    auto = [row for row in objects if row[1].startswith("sqlite_autoindex_")]
    if (set(explicit) != set(expected) or len(auto) != 1 or tuple(auto[0]) != (
            "index", "sqlite_autoindex_workflow_isolation_registrations_1",
            "workflow_isolation_registrations", None)):
        raise WorkflowIsolationSchemaError("incomplete_workflow_isolation_schema")
    for name, declaration in expected.items():
        row = explicit[name]
        if (row[0] != ("table" if name in DDL else "index")
                or row[2] != (name if name in DDL else "workflow_isolation_registrations")
                or _normalise(row[3]) != _normalise(declaration)):
            raise WorkflowIsolationSchemaError("invalid_workflow_isolation_schema")
    _column_contract(connection)
    meta = _rows(connection, "SELECT singleton,schema_version,minimum_reader_version FROM main.workflow_isolation_schema_meta LIMIT 2")
    if len(meta) != 1 or any(type(item) is not int for item in meta[0]) or tuple(meta[0]) != (1, 1, READER_VERSION):
        raise WorkflowIsolationSchemaError("unsupported_workflow_isolation_schema")
    if marker is None or marker[0] not in (READER_VERSION, 20, 21, 22, 23, 24):
        raise WorkflowIsolationSchemaError("invalid_workflow_isolation_reader")
    from .workflow_preparation_schema import WorkflowPreparationSchemaError
    from .workflow_preparation_schema import (
        inspect_optional_schema as inspect_preparation_schema,
    )
    try:
        preparation = inspect_preparation_schema(connection, _catalog=catalog)
        if marker[0] in (20, 21, 22, 23, 24) and not preparation:
            raise WorkflowIsolationSchemaError('incomplete_workflow_preparation_schema')
    except WorkflowPreparationSchemaError as exc:
        raise WorkflowIsolationSchemaError(exc.code) from exc
    return True


def _object(value, keys):
    if type(value) is not dict or set(value) != set(keys):
        raise WorkflowIsolationSchemaError("invalid_workflow_isolation_snapshot")
    return value


def _json(blob, maximum):
    if type(blob) is not bytes or not 1 <= len(blob) <= maximum:
        raise WorkflowIsolationSchemaError("invalid_workflow_isolation_snapshot")

    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise WorkflowIsolationSchemaError("invalid_workflow_isolation_snapshot")
            result[key] = value
        return result

    def invalid(_):
        raise WorkflowIsolationSchemaError("invalid_workflow_isolation_snapshot")

    try:
        return json.loads(blob.decode("utf-8"), object_pairs_hook=pairs, parse_constant=invalid)
    except (ValueError, UnicodeError, TypeError, RecursionError):
        raise WorkflowIsolationSchemaError("invalid_workflow_isolation_snapshot") from None


def _resource(value):
    value = _object(value, ("host_ref", "namespace_ref", "canonical_root", "lineage"))
    lineage = value["lineage"]
    if (type(lineage) is not list or not 2 <= len(lineage) <= 65
            or any(type(pair) is not list or len(pair) != 2 for pair in lineage)):
        raise WorkflowIsolationSchemaError("invalid_workflow_isolation_snapshot")
    return DirectoryResourceIdentity(value["host_ref"], value["namespace_ref"], value["canonical_root"],
        tuple(DirectoryObjectIdentity(*pair) for pair in lineage))


def _binding(value):
    value = _object(value, ("owner_id", "workspace_id", "isolation_ref", "mode", "backend", "target_key",
        "adapter_ref", "policy_ref", "workspace_catalog_digest", "target_digest"))
    refs = {}
    for name in ("isolation_ref", "adapter_ref", "policy_ref"):
        item = value[name]
        if type(item) is not list or len(item) != 2:
            raise WorkflowIsolationSchemaError("invalid_workflow_isolation_snapshot")
        refs[name] = CatalogRef(*item)
    return IsolationTargetBinding(**{**value, **refs})


def registration_columns(registration):
    if type(registration) is not IsolationRegistration:
        raise WorkflowIsolationSchemaError("invalid_workflow_isolation_snapshot")
    try:
        snapshot = registration.snapshot  # Recursively revalidates forged frozen values.
        binding, resource = registration.binding, registration.resource
        if not 1 <= len(snapshot) <= 32768 or not 1 <= len(resource.snapshot) <= 16384:
            raise WorkflowIsolationSchemaError("invalid_workflow_isolation_snapshot")
        return (binding.owner_id, binding.workspace_id, binding.isolation_ref.id, binding.isolation_ref.revision,
            binding.mode, binding.backend, binding.target_key, binding.adapter_ref.id, binding.adapter_ref.revision,
            binding.policy_ref.id, binding.policy_ref.revision, binding.workspace_catalog_digest, binding.target_digest,
            resource.resource_key, resource.snapshot, resource.digest, snapshot, registration.digest)
    except WorkflowValidationError as exc:
        raise WorkflowIsolationSchemaError(exc.code) from exc


def registration_from_row(row):
    try:
        values = tuple(row)
        if len(values) != len(ROW_COLUMNS):
            raise WorkflowIsolationSchemaError("invalid_workflow_isolation_snapshot")
        decoded = _object(_json(values[16], 32768), ("schema_version", "binding", "resource", "resource_key"))
        if type(decoded["schema_version"]) is not int or decoded["schema_version"] != 1:
            raise WorkflowIsolationSchemaError("invalid_workflow_isolation_snapshot")
        resource = _resource(decoded["resource"])
        resource_copy = _resource(_json(values[14], 16384))
        registration = IsolationRegistration(_binding(decoded["binding"]), resource)
        expected = registration_columns(registration)
        if (resource != resource_copy or decoded["resource_key"] != resource.resource_key
                or any(type(actual) is not type(wanted) or actual != wanted
                    for actual, wanted in zip(values, expected))):
            raise WorkflowIsolationSchemaError("invalid_workflow_isolation_snapshot")
        return registration
    except (WorkflowValidationError, KeyError, TypeError, ValueError, RecursionError) as exc:
        raise WorkflowIsolationSchemaError("invalid_workflow_isolation_snapshot") from exc


def validate_snapshot(connection) -> bool:
    """Validate every recorded fact offline, independent of today's catalog."""
    if not inspect_optional_schema(connection):
        return False
    if _one(connection, "PRAGMA main.foreign_key_check(workflow_isolation_registrations)") is not None:
        raise WorkflowIsolationSchemaError("workflow_isolation_reference_invalid")
    after = None
    while True:
        query = "SELECT rowid," + ",".join(ROW_COLUMNS) + " FROM main.workflow_isolation_registrations"
        rows = _rows(connection, query + ("" if after is None else " WHERE rowid>?") + " ORDER BY rowid LIMIT ?",
            (_MAX_ROWS,) if after is None else (after, _MAX_ROWS))
        if not rows:
            return True
        for row in rows:
            registration_from_row(tuple(row)[1:])
        after = rows[-1][0]


def migrate(repository, *, enabled=False, artifact_root=None, backup_root=None) -> bool:
    """Install an empty observation registry after the original full prebackup."""
    if type(enabled) is not bool:
        raise WorkflowIsolationSchemaError("invalid_workflow_isolation_gate")
    from .workflow_schema import WorkflowSchemaError, inspect_schema

    try:
        with closing(sqlite3.connect(repository.db_path.as_uri() + "?mode=ro", uri=True, timeout=10)) as reader:
            reader.execute("PRAGMA foreign_keys=ON").close()
            _guard_connection(reader, repository.db_path, transaction=False)
            metadata = inspect_schema(reader)
            installed = validate_snapshot(reader)
        if not enabled or installed:
            return False
        if metadata is None or metadata["minimum_reader_version"] != 18:
            raise WorkflowIsolationSchemaError("workflow_isolation_predecessor_required")
        if artifact_root is None or backup_root is None:
            raise WorkflowIsolationSchemaError("workflow_isolation_backup_required")
        from .platform_backup import BackupError, PlatformBackupService

        with artifact_snapshot_barrier(Path(artifact_root)), closing(sqlite3.connect(
                repository.db_path.as_uri() + "?mode=rw", uri=True, timeout=10, isolation_level=None)) as connection:
            connection.execute("PRAGMA foreign_keys=ON").close()
            connection.execute("BEGIN IMMEDIATE").close()
            try:
                _guard_connection(connection, repository.db_path)
                metadata = inspect_schema(connection)
                if validate_snapshot(connection):
                    return False
                if metadata is None or metadata["minimum_reader_version"] != 18:
                    raise WorkflowIsolationSchemaError("workflow_isolation_predecessor_required")
                service = PlatformBackupService()
                try:
                    created = service._create_backup_under_barrier(repository.db_path, Path(artifact_root), Path(backup_root))
                    if service.inspect_backup(Path(backup_root)) != created:
                        raise WorkflowIsolationSchemaError("workflow_isolation_backup_failed")
                except (BackupError, OSError, sqlite3.Error, TypeError, ValueError) as exc:
                    raise WorkflowIsolationSchemaError("workflow_isolation_backup_failed") from exc
                for declaration in (*DDL.values(), *INDEXES.values()):
                    _execute(connection, declaration).close()
                _execute(connection, "INSERT INTO workflow_isolation_schema_meta VALUES(1,1,19)").close()
                cursor = _execute(connection, "UPDATE workflow_schema_meta SET minimum_reader_version=19 WHERE singleton=1 AND minimum_reader_version=18")
                try:
                    if cursor.rowcount != 1:
                        raise WorkflowIsolationSchemaError("invalid_workflow_isolation_reader")
                finally:
                    cursor.close()
                inspect_schema(connection)
                validate_snapshot(connection)
                if _one(connection, "PRAGMA foreign_key_check") is not None:
                    raise WorkflowIsolationSchemaError("workflow_isolation_reference_invalid")
                _execute(connection, "COMMIT").close()
            finally:
                if connection.in_transaction:
                    connection.rollback()
        return True
    except WorkflowIsolationSchemaError:
        raise
    except WorkflowSchemaError as exc:
        raise WorkflowIsolationSchemaError(exc.code) from exc
    except (sqlite3.Error, OSError, ValueError, TypeError) as exc:
        raise WorkflowIsolationSchemaError("workflow_isolation_migration_failed") from exc
