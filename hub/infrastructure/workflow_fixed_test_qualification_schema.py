"""Persistent leaf schema for the fixed-test qualification authority.

This module owns only the additive leaf declarations and their bounded reader.
The aggregate Workflow marker, whole-database backup barrier, and public
composition are owned by the migration integrator.  In particular, an
ordinary repository operation never installs this schema and this module
never treats a row in this leaf as execution permission.
"""
from __future__ import annotations

import math
import sqlite3
from typing import Any

from fleet_core.workflow.dag_fixed_test_contract import (
    NodeSandboxQualification,
    RegisteredDagFixedTest,
)
from fleet_core.workflow.errors import WorkflowValidationError
from fleet_core.workflow.identity import validate_reference
from hub.domain.workflow_errors import WorkflowPersistenceError
from hub.infrastructure.workflow_schema_catalog import SchemaCatalog, read_schema_catalog


READER_VERSION = 23
SCHEMA_VERSION = 1
_MAX_INTEGER = 9007199254740991
_MAX_TIMESTAMP = 253402300799
_MAX_REGISTRATION = 32768
_MAX_QUALIFICATION = 65536
_MAX_TEXT = 128

META_TABLE = "platform_fixed_test_qualification_schema_meta"
REGISTRATION_TABLE = "platform_fixed_test_sandbox_registrations"
OBSERVATION_TABLE = "platform_fixed_test_qualification_observations"
REGISTRATION_INDEX = "platform_fixed_test_sandbox_registrations_active"
OBSERVATION_INDEX = "platform_fixed_test_qualification_observations_latest"


class WorkflowFixedTestQualificationSchemaError(WorkflowPersistenceError):
    """Bounded qualification schema failure."""


DDL: dict[str, str] = {
    META_TABLE: f"""CREATE TABLE {META_TABLE} (
        singleton INTEGER NOT NULL PRIMARY KEY
            CHECK(typeof(singleton)='integer' AND singleton=1),
        schema_version INTEGER NOT NULL
            CHECK(typeof(schema_version)='integer' AND schema_version={SCHEMA_VERSION}),
        minimum_reader_version INTEGER NOT NULL
            CHECK(typeof(minimum_reader_version)='integer' AND minimum_reader_version={READER_VERSION})
    )""",
    REGISTRATION_TABLE: f"""CREATE TABLE {REGISTRATION_TABLE} (
        owner_id TEXT NOT NULL
            CHECK(typeof(owner_id)='text' AND length(CAST(owner_id AS BLOB)) BETWEEN 1 AND {_MAX_TEXT}),
        workspace_id TEXT NOT NULL
            CHECK(typeof(workspace_id)='text' AND length(CAST(workspace_id AS BLOB)) BETWEEN 1 AND {_MAX_TEXT}),
        registration_id TEXT NOT NULL
            CHECK(typeof(registration_id)='text' AND length(CAST(registration_id AS BLOB)) BETWEEN 1 AND {_MAX_TEXT}),
        node_id TEXT NOT NULL
            CHECK(typeof(node_id)='text' AND length(CAST(node_id AS BLOB)) BETWEEN 1 AND {_MAX_TEXT}),
        registration_snapshot BLOB NOT NULL
            CHECK(typeof(registration_snapshot)='blob' AND length(registration_snapshot) BETWEEN 1 AND {_MAX_REGISTRATION}),
        registration_digest TEXT NOT NULL
            CHECK(typeof(registration_digest)='text' AND length(registration_digest)=64
                AND registration_digest NOT GLOB '*[^0-9a-f]*'),
        expected_issuer TEXT NOT NULL
            CHECK(typeof(expected_issuer)='text' AND length(CAST(expected_issuer AS BLOB)) BETWEEN 1 AND {_MAX_TEXT}),
        qualification_policy_snapshot BLOB NOT NULL
            CHECK(typeof(qualification_policy_snapshot)='blob' AND length(qualification_policy_snapshot) BETWEEN 1 AND {_MAX_QUALIFICATION}),
        qualification_policy_digest TEXT NOT NULL
            CHECK(typeof(qualification_policy_digest)='text' AND length(qualification_policy_digest)=64
                AND qualification_policy_digest NOT GLOB '*[^0-9a-f]*'),
        actor_id TEXT NOT NULL
            CHECK(typeof(actor_id)='text' AND length(CAST(actor_id AS BLOB)) BETWEEN 1 AND {_MAX_TEXT}),
        created_at REAL NOT NULL
            CHECK(typeof(created_at)='real' AND created_at>=0 AND created_at<={_MAX_TIMESTAMP}),
        lifecycle TEXT NOT NULL
            CHECK(typeof(lifecycle)='text' AND lifecycle IN ('active','revoked','replaced')),
        retired_at REAL
            CHECK(retired_at IS NULL OR (typeof(retired_at)='real' AND retired_at>=0 AND retired_at<={_MAX_TIMESTAMP})),
        retired_actor_id TEXT
            CHECK(retired_actor_id IS NULL OR (typeof(retired_actor_id)='text' AND length(CAST(retired_actor_id AS BLOB)) BETWEEN 1 AND {_MAX_TEXT})),
        retirement_reason TEXT
            CHECK(retirement_reason IS NULL OR (typeof(retirement_reason)='text' AND length(CAST(retirement_reason AS BLOB)) BETWEEN 1 AND {_MAX_TEXT})),
        replacement_registration_id TEXT
            CHECK(replacement_registration_id IS NULL OR (typeof(replacement_registration_id)='text' AND length(CAST(replacement_registration_id AS BLOB)) BETWEEN 1 AND {_MAX_TEXT})),
        PRIMARY KEY(owner_id,workspace_id,registration_id),
        FOREIGN KEY(owner_id,workspace_id) REFERENCES workspaces(owner_id,workspace_id),
        FOREIGN KEY(owner_id,node_id) REFERENCES nodes(owner_id,node_id),
        CHECK((lifecycle='active' AND retired_at IS NULL AND retired_actor_id IS NULL
                    AND retirement_reason IS NULL AND replacement_registration_id IS NULL)
            OR (lifecycle IN ('revoked','replaced') AND retired_at IS NOT NULL
                    AND retired_actor_id IS NOT NULL AND retirement_reason IS NOT NULL
                    AND (lifecycle='revoked' OR replacement_registration_id IS NOT NULL)))
    )""",
    OBSERVATION_TABLE: f"""CREATE TABLE {OBSERVATION_TABLE} (
        owner_id TEXT NOT NULL
            CHECK(typeof(owner_id)='text' AND length(CAST(owner_id AS BLOB)) BETWEEN 1 AND {_MAX_TEXT}),
        workspace_id TEXT NOT NULL
            CHECK(typeof(workspace_id)='text' AND length(CAST(workspace_id AS BLOB)) BETWEEN 1 AND {_MAX_TEXT}),
        registration_id TEXT NOT NULL
            CHECK(typeof(registration_id)='text' AND length(CAST(registration_id AS BLOB)) BETWEEN 1 AND {_MAX_TEXT}),
        observation_sequence INTEGER NOT NULL
            CHECK(typeof(observation_sequence)='integer' AND observation_sequence BETWEEN 1 AND {_MAX_INTEGER}),
        issuer_id TEXT NOT NULL
            CHECK(typeof(issuer_id)='text' AND length(CAST(issuer_id AS BLOB)) BETWEEN 1 AND {_MAX_TEXT}),
        node_id TEXT NOT NULL
            CHECK(typeof(node_id)='text' AND length(CAST(node_id AS BLOB)) BETWEEN 1 AND {_MAX_TEXT}),
        node_boot_id TEXT NOT NULL
            CHECK(typeof(node_boot_id)='text' AND length(CAST(node_boot_id AS BLOB)) BETWEEN 1 AND {_MAX_TEXT}),
        credential_fingerprint TEXT NOT NULL
            CHECK(typeof(credential_fingerprint)='text' AND length(credential_fingerprint)=64
                AND credential_fingerprint NOT GLOB '*[^0-9a-f]*'),
        qualification_snapshot BLOB NOT NULL
            CHECK(typeof(qualification_snapshot)='blob' AND length(qualification_snapshot) BETWEEN 1 AND {_MAX_QUALIFICATION}),
        qualification_digest TEXT NOT NULL
            CHECK(typeof(qualification_digest)='text' AND length(qualification_digest)=64
                AND qualification_digest NOT GLOB '*[^0-9a-f]*'),
        observed_at REAL NOT NULL
            CHECK(typeof(observed_at)='real' AND observed_at>=0 AND observed_at<={_MAX_TIMESTAMP}),
        PRIMARY KEY(owner_id,workspace_id,registration_id,observation_sequence),
        UNIQUE(owner_id,workspace_id,registration_id,issuer_id,node_boot_id,credential_fingerprint,qualification_digest),
        FOREIGN KEY(owner_id,workspace_id,registration_id)
            REFERENCES {REGISTRATION_TABLE}(owner_id,workspace_id,registration_id)
    )""",
}

INDEXES: dict[str, str] = {
    REGISTRATION_INDEX: f"CREATE UNIQUE INDEX {REGISTRATION_INDEX} ON {REGISTRATION_TABLE}(owner_id,workspace_id,node_id) WHERE lifecycle='active'",
    OBSERVATION_INDEX: f"CREATE INDEX {OBSERVATION_INDEX} ON {OBSERVATION_TABLE}(owner_id,workspace_id,registration_id,observation_sequence DESC)",
}

ROW_COLUMNS = (
    "owner_id", "workspace_id", "registration_id", "node_id", "registration_snapshot",
    "registration_digest", "expected_issuer", "qualification_policy_snapshot",
    "qualification_policy_digest", "actor_id", "created_at", "lifecycle", "retired_at",
    "retired_actor_id", "retirement_reason", "replacement_registration_id",
)
OBSERVATION_COLUMNS = (
    "owner_id", "workspace_id", "registration_id", "observation_sequence", "issuer_id",
    "node_id", "node_boot_id", "credential_fingerprint", "qualification_snapshot",
    "qualification_digest", "observed_at",
)


def _fail(code: str) -> None:
    raise WorkflowFixedTestQualificationSchemaError(code)


def _rows(connection: sqlite3.Connection, sql: str, parameters: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
    if isinstance(connection, sqlite3.Connection):
        cursor = connection.cursor()
        cursor.row_factory = None
        cursor.execute(sql, parameters)
    else:
        cursor = connection.execute(sql, parameters)
    try:
        return cursor.fetchall()
    finally:
        cursor.close()


def _one(connection: sqlite3.Connection, sql: str, parameters: tuple[Any, ...] = ()) -> sqlite3.Row | None:
    if isinstance(connection, sqlite3.Connection):
        cursor = connection.cursor()
        cursor.row_factory = None
        cursor.execute(sql, parameters)
    else:
        cursor = connection.execute(sql, parameters)
    try:
        return cursor.fetchone()
    finally:
        cursor.close()


def _normalise(sql: str | None) -> str:
    import re
    parts = re.split(r"('(?:[^']|'')*')", sql or "")
    return "".join(part if index % 2 else re.sub(r"\s+", "", part).lower()
        for index, part in enumerate(parts)).rstrip(";")


def _read_catalog(connection: sqlite3.Connection, value: SchemaCatalog | None) -> SchemaCatalog:
    observed = read_schema_catalog(connection)
    if value is not None and value != observed:
        _fail("invalid_workflow_fixed_test_qualification_catalog")
    return observed


def _guard(connection: sqlite3.Connection, *, transaction: bool = True, query_only: int | None = 0) -> None:
    original = connection if isinstance(connection, sqlite3.Connection) else getattr(connection, "connection", None)
    if not isinstance(original, sqlite3.Connection) or (transaction and not original.in_transaction):
        _fail("invalid_workflow_fixed_test_qualification_transaction")
    databases = _rows(connection, "PRAGMA database_list")
    main = [row for row in databases if row[1] == "main"]
    if len(main) != 1 or not main[0][2] or any(row[1] not in {"main", "temp"} for row in databases):
        _fail("invalid_workflow_fixed_test_qualification_transaction")
    foreign = _one(connection, "PRAGMA foreign_keys")
    readonly = _one(connection, "PRAGMA query_only")
    if (foreign is None or tuple(foreign) != (1,) or readonly is None
            or tuple(readonly) not in ((0,), (1,))
            or (query_only is not None and tuple(readonly) != (query_only,))):
        _fail("invalid_workflow_fixed_test_qualification_transaction")
    if any(row[1] == "temp" for row in databases) and _one(connection, "SELECT 1 FROM temp.sqlite_master LIMIT 1") is not None:
        _fail("invalid_workflow_fixed_test_qualification_transaction")


def _parent_marker(connection: sqlite3.Connection) -> int | None:
    if _one(connection, "SELECT 1 FROM main.sqlite_master WHERE type='table' AND name='workflow_schema_meta'") is None:
        return None
    row = _one(connection, "SELECT minimum_reader_version FROM main.workflow_schema_meta WHERE singleton=1")
    return None if row is None else row[0]


def _verify_catalog(connection: sqlite3.Connection, catalog: SchemaCatalog, *, installing=False) -> bool:
    objects = tuple(row for row in catalog.rows if any(
        prefix in row[1].lower() or prefix in row[2].lower()
        for prefix in ("platform_fixed_test_qualification", "platform_fixed_test_sandbox_registration")))
    expected: dict[str, tuple[str, str, str]] = {
        **{name: ("table", name, declaration) for name, declaration in DDL.items()},
        **{name: ("index", REGISTRATION_TABLE if name == REGISTRATION_INDEX else OBSERVATION_TABLE, declaration)
           for name, declaration in INDEXES.items()},
    }
    if not objects:
        marker = _parent_marker(connection)
        if marker is not None and type(marker) is int and marker >= READER_VERSION:
            _fail("incomplete_workflow_fixed_test_qualification_schema")
        return False
    expected_parent = (22,) if installing else (READER_VERSION, 24)
    if _parent_marker(connection) not in expected_parent:
        _fail("unsupported_workflow_fixed_test_qualification_reader")
    explicit = {row[1]: row for row in objects if row[3] is not None}
    if set(explicit) != set(expected):
        _fail("incomplete_workflow_fixed_test_qualification_schema")
    implicit = tuple(row for row in objects if row[3] is None)
    if set(implicit) != {
        ("index", f"sqlite_autoindex_{REGISTRATION_TABLE}_1", REGISTRATION_TABLE, None),
        ("index", f"sqlite_autoindex_{OBSERVATION_TABLE}_1", OBSERVATION_TABLE, None),
        ("index", f"sqlite_autoindex_{OBSERVATION_TABLE}_2", OBSERVATION_TABLE, None),
    }:
        _fail("invalid_workflow_fixed_test_qualification_schema")
    for name, (kind, table, declaration) in expected.items():
        row = explicit.get(name)
        if row is None or row[0] != kind or row[2] != table or _normalise(row[3]) != _normalise(declaration):
            _fail("invalid_workflow_fixed_test_qualification_schema")
    metadata = _rows(connection, f"SELECT singleton,schema_version,minimum_reader_version FROM main.{META_TABLE} LIMIT 2")
    if (len(metadata) != 1 or any(type(item) is not int for item in metadata[0])
            or tuple(metadata[0]) != (1, SCHEMA_VERSION, READER_VERSION)):
        _fail("unsupported_workflow_fixed_test_qualification_schema")
    for table, columns in ((REGISTRATION_TABLE, ROW_COLUMNS), (OBSERVATION_TABLE, OBSERVATION_COLUMNS)):
        observed = _rows(connection, f"PRAGMA main.table_xinfo({table})")
        if len(observed) != len(columns) or tuple(row[1] for row in observed) != columns:
            _fail("invalid_workflow_fixed_test_qualification_schema")
    indexes = {row[1] for row in _rows(connection, f"PRAGMA main.index_list({REGISTRATION_TABLE})")} | {
        row[1] for row in _rows(connection, f"PRAGMA main.index_list({OBSERVATION_TABLE})")}
    if not {REGISTRATION_INDEX, OBSERVATION_INDEX}.issubset(indexes):
        _fail("invalid_workflow_fixed_test_qualification_schema")
    return True


def inspect_optional_schema(connection: sqlite3.Connection, *, _catalog: SchemaCatalog | None = None) -> bool:
    """Inspect the qualification leaf without changing caller state."""
    try:
        _guard(connection, transaction=not isinstance(connection, sqlite3.Connection), query_only=None)
        catalog = _read_catalog(connection, _catalog)
        return _verify_catalog(connection, catalog)
    except WorkflowFixedTestQualificationSchemaError:
        raise
    except (sqlite3.Error, OSError, TypeError, ValueError) as exc:
        raise WorkflowFixedTestQualificationSchemaError("workflow_fixed_test_qualification_schema_store") from exc


def _text(value, *, nullable=False):
    if value is None and nullable:
        return
    if type(value) is not str or not 1 <= len(value.encode("utf-8")) <= _MAX_TEXT:
        _fail("invalid_workflow_fixed_test_qualification_snapshot")
    validate_reference(value)


def _time(value):
    if (type(value) not in (int, float) or not 0 <= value <= _MAX_TIMESTAMP
            or not math.isfinite(value)):
        _fail("invalid_workflow_fixed_test_qualification_snapshot")


def _projection(columns):
    """Bound corrupt stored values in SQLite before materializing Python rows."""
    blobs = {"registration_snapshot": _MAX_REGISTRATION,
             "qualification_policy_snapshot": _MAX_QUALIFICATION,
             "qualification_snapshot": _MAX_QUALIFICATION}
    nullable = {"retired_at", "retired_actor_id", "retirement_reason", "replacement_registration_id"}
    expressions = []
    for column in columns:
        null = f"WHEN {column} IS NULL THEN NULL " if column in nullable else ""
        if column in blobs:
            condition = f"typeof({column})='blob' AND length({column}) BETWEEN 1 AND {blobs[column]}"
        elif column.endswith("_at"):
            condition = f"typeof({column}) IN ('integer','real') AND {column} BETWEEN 0 AND {_MAX_TIMESTAMP}"
        elif column == "observation_sequence":
            condition = f"typeof({column})='integer' AND {column} BETWEEN 1 AND {_MAX_INTEGER}"
        else:
            condition = f"typeof({column})='text' AND length(CAST({column} AS BLOB)) BETWEEN 1 AND {_MAX_TEXT}"
        expressions.append(f"CASE {null}WHEN {condition} THEN {column} ELSE X'' END AS {column}")
    return ",".join(expressions)


def _registration(row):
    registration = RegisteredDagFixedTest.parse(row[4])
    qualification = NodeSandboxQualification.parse(row[7])
    for index in (0, 1, 2, 3, 6, 9, 11):
        _text(row[index])
    for index in (13, 14, 15):
        _text(row[index], nullable=True)
    _time(row[10])
    if (row[0], row[1], row[2], row[3], row[5], row[8]) != (
            registration.owner_id, registration.workspace_id, registration.registration_id,
            qualification.node_id, registration.registration_digest, qualification.qualification_digest):
        _fail("invalid_workflow_fixed_test_qualification_snapshot")
    if (not qualification.qualified_at < qualification.valid_until
            or not qualification.qualified_at <= row[10] < qualification.valid_until):
        _fail("invalid_workflow_fixed_test_qualification_snapshot")
    lifecycle = row[11]
    if lifecycle == "active":
        if any(value is not None for value in row[12:16]):
            _fail("invalid_workflow_fixed_test_qualification_snapshot")
    elif lifecycle in {"revoked", "replaced"}:
        _time(row[12])
        if row[12] < row[10] or row[13] is None or row[14] is None:
            _fail("invalid_workflow_fixed_test_qualification_snapshot")
        if ((lifecycle == "revoked" and row[15] is not None)
                or (lifecycle == "replaced" and (row[15] is None or row[15] == row[2]))):
            _fail("invalid_workflow_fixed_test_qualification_snapshot")
    else:
        _fail("invalid_workflow_fixed_test_qualification_snapshot")
    return registration, qualification


def validate_snapshot(connection: sqlite3.Connection) -> bool:
    """Page immutable history and check observation-to-policy lineage offline.

    Historical credential rotation and expired policies remain valid backup
    history. Current credential and wall-clock checks belong to admission.
    No restored snapshot grants execution permission.
    """
    try:
        if not inspect_optional_schema(connection):
            return False
        for table in (REGISTRATION_TABLE, OBSERVATION_TABLE):
            if _one(connection, f"PRAGMA main.foreign_key_check({table})") is not None:
                _fail("workflow_fixed_test_qualification_reference_invalid")
        if _one(connection, f"SELECT 1 FROM main.{OBSERVATION_TABLE} WHERE "
                f"typeof(observation_sequence)<>'integer' OR observation_sequence NOT BETWEEN 1 AND {_MAX_INTEGER} LIMIT 1"):
            _fail("invalid_workflow_fixed_test_qualification_snapshot")
        projection = _projection(ROW_COLUMNS)
        observations = _projection(OBSERVATION_COLUMNS)
        last = None
        while True:
            page = _rows(connection, f"SELECT rowid,{projection} FROM main.{REGISTRATION_TABLE} "
                + ("" if last is None else "WHERE rowid>? ") + "ORDER BY rowid LIMIT 128",
                () if last is None else (last,))
            if not page:
                break
            for entry in page:
                row = entry[1:]
                _registered, policy = _registration(row)
                if row[11] == "replaced":
                    replacement = _one(connection, f"SELECT {projection} FROM main.{REGISTRATION_TABLE} "
                        "WHERE owner_id=? AND workspace_id=? AND registration_id=?", (row[0], row[1], row[15]))
                    if replacement is None:
                        _fail("invalid_workflow_fixed_test_qualification_replacement")
                    _registration(replacement)
                    if replacement[3] != row[3] or replacement[10] != row[12]:
                        _fail("invalid_workflow_fixed_test_qualification_replacement")
                sequence, observed_at = 0, row[10]
                while True:
                    observed = _rows(connection, f"SELECT {observations} FROM main.{OBSERVATION_TABLE} "
                        "WHERE owner_id=? AND workspace_id=? AND registration_id=? AND observation_sequence>? "
                        "ORDER BY observation_sequence LIMIT 128", (*row[:3], sequence))
                    if not observed:
                        break
                    for observation in observed:
                        qualification = NodeSandboxQualification.parse(observation[8])
                        for index in (0, 1, 2, 4, 5, 6):
                            _text(observation[index])
                        _time(observation[10])
                        fingerprint = observation[7]
                        if (type(fingerprint) is not str or len(fingerprint) != 64
                                or any(char not in "0123456789abcdef" for char in fingerprint)):
                            _fail("invalid_workflow_fixed_test_qualification_snapshot")
                        if (observation[:3] != row[:3] or observation[3] != sequence + 1
                                or observation[4] != row[6] or observation[5] != row[3]
                                or observation[6] != policy.node_boot_id
                                or qualification.canonical_bytes != policy.canonical_bytes
                                or observation[9] != policy.qualification_digest
                                or not policy.qualified_at <= observation[10] < policy.valid_until
                                or observation[10] < observed_at
                                or (row[12] is not None and observation[10] > row[12])):
                            _fail("invalid_workflow_fixed_test_qualification_snapshot")
                        sequence, observed_at = observation[3], observation[10]
            last = page[-1][0]
        return True
    except WorkflowFixedTestQualificationSchemaError:
        raise
    except (WorkflowValidationError, sqlite3.Error, OSError, TypeError, ValueError,
            UnicodeError, OverflowError, AttributeError) as exc:
        raise WorkflowFixedTestQualificationSchemaError("workflow_fixed_test_qualification_snapshot_store") from exc


def iter_artifact_references(connection):
    """Yield bounded qualification artifact references after snapshot validation."""
    projection = _projection(ROW_COLUMNS)
    last = None
    while True:
        page = _rows(connection, f"SELECT rowid,{projection} FROM main.{REGISTRATION_TABLE} "
            + ("" if last is None else "WHERE rowid>? ") + "ORDER BY rowid LIMIT 128",
            () if last is None else (last,))
        if not page:
            return
        for entry in page:
            row = entry[1:]
            _registered, qualification = _registration(row)
            for artifact in qualification.qualification_evidence:
                yield row[0], row[1], artifact
        last = page[-1][0]


def _install_in_writer(connection: sqlite3.Connection) -> None:
    """Install only the leaf inside root's already-backed-up transaction."""
    _guard(connection, transaction=True, query_only=0)
    if _parent_marker(connection) != 22 or not _one(connection, "SELECT 1 FROM main.workflow_fixed_test_closure_schema_meta WHERE singleton=1"):
        _fail("workflow_fixed_test_qualification_predecessor_required")
    catalog = read_schema_catalog(connection)
    names = {row[1] for row in catalog.rows}
    leaf_names = set(DDL) | set(INDEXES)
    if names.intersection(leaf_names):
        _fail("workflow_fixed_test_qualification_schema_already_present")
    try:
        for declaration in DDL.values():
            connection.execute(declaration)
        connection.execute(f"INSERT INTO {META_TABLE} VALUES(1,1,23)")
        for declaration in INDEXES.values():
            connection.execute(declaration)
        if not _verify_catalog(connection, read_schema_catalog(connection), installing=True):
            _fail("invalid_workflow_fixed_test_qualification_schema")
    except WorkflowFixedTestQualificationSchemaError:
        raise
    except (sqlite3.Error, OSError, TypeError, ValueError) as exc:
        raise WorkflowFixedTestQualificationSchemaError("workflow_fixed_test_qualification_install_failed") from exc


def migrate(repository, *, enabled=False, artifact_root=None, backup_root=None,
            fixed_test_command_public_key=None, fixed_test_source_command_public_key=None) -> bool:
    """Delegate to the original aggregate/backup migration owner."""
    from .workflow_fixed_test_qualification_migration import migrate as migrate_qualification
    return migrate_qualification(repository, enabled=enabled, artifact_root=artifact_root,
        backup_root=backup_root, fixed_test_command_public_key=fixed_test_command_public_key,
        fixed_test_source_command_public_key=fixed_test_source_command_public_key)


__all__ = [
    "DDL", "INDEXES", "META_TABLE", "OBSERVATION_COLUMNS", "OBSERVATION_INDEX",
    "OBSERVATION_TABLE", "READER_VERSION", "REGISTRATION_COLUMNS", "REGISTRATION_INDEX",
    "REGISTRATION_TABLE", "ROW_COLUMNS", "SCHEMA_VERSION", "WorkflowFixedTestQualificationSchemaError",
    "_install_in_writer", "inspect_optional_schema", "migrate", "validate_snapshot", "iter_artifact_references",
]

# Public alias used by repository readers and tests when describing the
# immutable registration row shape; the schema itself remains the authority.
REGISTRATION_COLUMNS = ROW_COLUMNS
