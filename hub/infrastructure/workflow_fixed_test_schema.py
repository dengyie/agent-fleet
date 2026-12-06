"""Explicit reader-21 migration and bounded read-only context inspection."""
from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from fleet_core.platform_command import args_hash, canonical_command_bytes
from fleet_core.remote_workflow_test import (
    REMOTE_TEST_ACTION,
    RemoteTestError,
    remote_test_command_id,
)
from fleet_core.workflow.dag_fixed_test_contract import (
    DagAdmittedTestContext,
    DagFixedTestTerminalProof,
    NodeSandboxQualification,
)
from fleet_core.workflow.errors import WorkflowValidationError
from fleet_core.workflow.identity import dispatch_token as make_dispatch_token
from fleet_core.workflow.identity import validate_reference
from hub.domain.workflow_errors import WorkflowPersistenceError
from hub.platform.artifact_lock import artifact_snapshot_barrier

from .workflow_repository import WorkflowRepository
from .workflow_schema_catalog import SchemaCatalog

READER_VERSION = 21
CLOSURE_READER_VERSION = 22
MAX_CONTEXT_ROWS = 256
_MAX_INTEGER = 9007199254740991
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_META_TABLE = "workflow_fixed_test_schema_meta"
_CONTEXT_TABLE = "workflow_fixed_test_contexts"
_PHYSICAL_INDEX = "workflow_fixed_test_contexts_physical_resource"
_PROVENANCE_TABLE = "platform_command_receipt_provenance"
_JOURNAL_TABLE = "platform_node_journal_receipts"
_CLOSURE_META_TABLE = "workflow_fixed_test_closure_schema_meta"
_CLOSURE_TABLE = "platform_fixed_test_closure_publications"
_CONTEXT_COLUMNS = (
    "owner_id", "workspace_id", "workflow_id", "step_key", "generation", "dispatch_token",
    "context_snapshot", "context_digest", "command_id", "physical_resource_key",
    "qualification_snapshot", "qualification_digest", "terminal_proof_snapshot", "terminal_proof_digest",
)


class WorkflowFixedTestSchemaError(WorkflowPersistenceError):
    """Bounded fixed-test storage and read failures."""


DDL = {
    _META_TABLE: """CREATE TABLE workflow_fixed_test_schema_meta (
        singleton INTEGER NOT NULL PRIMARY KEY
            CHECK(typeof(singleton)='integer' AND singleton=1),
        schema_version INTEGER NOT NULL
            CHECK(typeof(schema_version)='integer' AND schema_version=1),
        minimum_reader_version INTEGER NOT NULL
            CHECK(typeof(minimum_reader_version)='integer' AND minimum_reader_version=21)
    )""",
    _CONTEXT_TABLE: """CREATE TABLE workflow_fixed_test_contexts (
        owner_id TEXT NOT NULL,
        workspace_id TEXT NOT NULL,
        workflow_id TEXT NOT NULL,
        step_key TEXT NOT NULL,
        generation INTEGER NOT NULL
            CHECK(typeof(generation)='integer' AND generation BETWEEN 1 AND 9007199254740991),
        dispatch_token TEXT NOT NULL UNIQUE
            CHECK(typeof(dispatch_token)='text' AND length(dispatch_token)=64
                AND dispatch_token NOT GLOB '*[^0-9a-f]*')
            REFERENCES workflow_dispatches(token),
        context_snapshot BLOB NOT NULL
            CHECK(typeof(context_snapshot)='blob' AND length(context_snapshot) BETWEEN 1 AND 65536),
        context_digest TEXT NOT NULL
            CHECK(typeof(context_digest)='text' AND length(context_digest)=64
                AND context_digest NOT GLOB '*[^0-9a-f]*'),
        command_id TEXT NOT NULL CHECK(typeof(command_id)='text' AND length(command_id) BETWEEN 1 AND 128),
        physical_resource_key TEXT NOT NULL
            CHECK(typeof(physical_resource_key)='text' AND length(physical_resource_key)=64
                AND physical_resource_key NOT GLOB '*[^0-9a-f]*'),
        qualification_snapshot BLOB NOT NULL
            CHECK(typeof(qualification_snapshot)='blob' AND length(qualification_snapshot) BETWEEN 1 AND 65536),
        qualification_digest TEXT NOT NULL
            CHECK(typeof(qualification_digest)='text' AND length(qualification_digest)=64
                AND qualification_digest NOT GLOB '*[^0-9a-f]*'),
        terminal_proof_snapshot BLOB
            CHECK(terminal_proof_snapshot IS NULL OR
                (typeof(terminal_proof_snapshot)='blob' AND length(terminal_proof_snapshot) BETWEEN 1 AND 8192)),
        terminal_proof_digest TEXT
            CHECK(terminal_proof_digest IS NULL OR
                (typeof(terminal_proof_digest)='text' AND length(terminal_proof_digest)=64
                    AND terminal_proof_digest NOT GLOB '*[^0-9a-f]*')),
        PRIMARY KEY(owner_id,workflow_id,step_key,generation),
        CHECK((terminal_proof_snapshot IS NULL AND terminal_proof_digest IS NULL) OR
            (terminal_proof_snapshot IS NOT NULL AND terminal_proof_digest IS NOT NULL)),
        FOREIGN KEY(owner_id,workspace_id,workflow_id,step_key,generation)
            REFERENCES workflow_steps(owner_id,workspace_id,workflow_id,step_key,generation)
    )""",
}
RECEIPT_DDL = {
    _PROVENANCE_TABLE: """CREATE TABLE platform_command_receipt_provenance (
        command_id TEXT NOT NULL PRIMARY KEY REFERENCES platform_commands(command_id) ON DELETE CASCADE,
        owner_id TEXT NOT NULL CHECK(typeof(owner_id)='text' AND length(CAST(owner_id AS BLOB)) BETWEEN 1 AND 128),
        node_id TEXT NOT NULL CHECK(typeof(node_id)='text' AND length(CAST(node_id AS BLOB)) BETWEEN 1 AND 128),
        worker_id TEXT NOT NULL CHECK(typeof(worker_id)='text' AND length(CAST(worker_id AS BLOB)) BETWEEN 1 AND 128),
        credential_fingerprint TEXT NOT NULL CHECK(typeof(credential_fingerprint)='text' AND length(credential_fingerprint)=64 AND credential_fingerprint NOT GLOB '*[^0-9a-f]*'),
        received_at REAL NOT NULL CHECK(typeof(received_at)='real' AND received_at>=0 AND received_at<=253402300799),
        command_digest TEXT NOT NULL CHECK(typeof(command_digest)='text' AND length(command_digest)=64 AND command_digest NOT GLOB '*[^0-9a-f]*'),
        args_hash TEXT NOT NULL CHECK(typeof(args_hash)='text' AND length(args_hash)=64 AND args_hash NOT GLOB '*[^0-9a-f]*'),
        result_digest TEXT NOT NULL CHECK(typeof(result_digest)='text' AND length(result_digest)=64 AND result_digest NOT GLOB '*[^0-9a-f]*'),
        receipt_digest TEXT NOT NULL CHECK(typeof(receipt_digest)='text' AND length(receipt_digest)=64 AND receipt_digest NOT GLOB '*[^0-9a-f]*'),
        status TEXT NOT NULL CHECK(typeof(status)='text' AND status IN ('succeeded','failed','unknown')),
        command_public_key BLOB NOT NULL CHECK(typeof(command_public_key)='blob' AND length(command_public_key)=32)
    )""",
    _JOURNAL_TABLE: """CREATE TABLE platform_node_journal_receipts (
        command_id TEXT NOT NULL PRIMARY KEY REFERENCES platform_command_receipt_provenance(command_id) ON DELETE CASCADE,
        receipt_snapshot BLOB NOT NULL CHECK(typeof(receipt_snapshot)='blob' AND length(receipt_snapshot) BETWEEN 1 AND 16384),
        receipt_digest TEXT NOT NULL CHECK(typeof(receipt_digest)='text' AND length(receipt_digest)=64 AND receipt_digest NOT GLOB '*[^0-9a-f]*')
    )""",
}
DDL.update(RECEIPT_DDL)
CLOSURE_DDL = {
    _CLOSURE_META_TABLE: """CREATE TABLE workflow_fixed_test_closure_schema_meta (
        singleton INTEGER NOT NULL PRIMARY KEY
            CHECK(typeof(singleton)='integer' AND singleton=1),
        schema_version INTEGER NOT NULL
            CHECK(typeof(schema_version)='integer' AND schema_version=1),
        minimum_reader_version INTEGER NOT NULL
            CHECK(typeof(minimum_reader_version)='integer' AND minimum_reader_version=22)
    )""",
    _CLOSURE_TABLE: """CREATE TABLE platform_fixed_test_closure_publications (
        command_id TEXT NOT NULL PRIMARY KEY
            REFERENCES platform_node_journal_receipts(command_id) ON DELETE CASCADE,
        source_receipt_digest TEXT NOT NULL
            CHECK(typeof(source_receipt_digest)='text' AND length(source_receipt_digest)=64
                AND source_receipt_digest NOT GLOB '*[^0-9a-f]*'),
        closure_bytes BLOB NOT NULL
            CHECK(typeof(closure_bytes)='blob' AND length(closure_bytes) BETWEEN 1 AND 16384),
        closure_digest TEXT NOT NULL
            CHECK(typeof(closure_digest)='text' AND length(closure_digest)=64
                AND closure_digest NOT GLOB '*[^0-9a-f]*'),
        closure_size INTEGER NOT NULL
            CHECK(typeof(closure_size)='integer' AND closure_size BETWEEN 1 AND 16384
                AND closure_size=length(closure_bytes)),
        publication_state TEXT NOT NULL
            CHECK(typeof(publication_state)='text' AND publication_state IN ('published','unknown'))
    )""",
}
INDEXES = {
    _PHYSICAL_INDEX: "CREATE INDEX workflow_fixed_test_contexts_physical_resource "
        "ON workflow_fixed_test_contexts(physical_resource_key)",
}
CLOSURE_INDEXES: dict[str, str] = {}


@dataclass(frozen=True, slots=True)
class WorkflowFixedTestContextRecord:
    """Validated stored admission facts; parsing conveys no execution authority."""

    owner_id: str
    workspace_id: str
    workflow_id: str
    step_key: str
    generation: int
    dispatch_token: str
    command_id: str
    physical_resource_key: str
    context: DagAdmittedTestContext
    qualification: NodeSandboxQualification
    terminal_proof: DagFixedTestTerminalProof | None


def _invalid(code: str = "invalid_workflow_fixed_test_schema") -> None:
    raise WorkflowFixedTestSchemaError(code)


def _fetchall(connection: sqlite3.Connection, sql: str, parameters=()):
    # Aggregate readers deliberately expose only a guarded execute(). Keep
    # their SQL policy and cursor ownership instead of reaching through to
    # the underlying writer connection.
    if not isinstance(connection, sqlite3.Connection):
        return connection.execute(sql, parameters).fetchall()
    cursor = connection.cursor()
    try:
        cursor.row_factory = sqlite3.Row
        return cursor.execute(sql, parameters).fetchall()
    finally:
        cursor.close()


def _fetchone(connection: sqlite3.Connection, sql: str, parameters=()):
    if not isinstance(connection, sqlite3.Connection):
        return connection.execute(sql, parameters).fetchone()
    cursor = connection.cursor()
    try:
        cursor.row_factory = sqlite3.Row
        return cursor.execute(sql, parameters).fetchone()
    finally:
        cursor.close()


def _normalise(sql: str | None) -> str:
    parts = re.split(r"('(?:[^']|'')*')", sql or "")
    return "".join(part if index % 2 else re.sub(r"\s+", "", part).lower()
                   for index, part in enumerate(parts)).rstrip(";")


def _guard_connection(connection: sqlite3.Connection, repository: WorkflowRepository, *, query_only: int) -> None:
    # The parent schema inspector has no repository object: it only needs to
    # validate the connection's SQLite namespace and the leaf catalog.  The
    # repository-aware leaf entry points still pass a real repository and
    # retain the path binding check below.
    if repository is not None and not isinstance(repository, WorkflowRepository):
        _invalid("invalid_workflow_fixed_test_transaction")
    if not isinstance(connection, sqlite3.Connection):
        _invalid("invalid_workflow_fixed_test_transaction")
    if not connection.in_transaction:
        _invalid("invalid_workflow_fixed_test_transaction")
    databases = _fetchall(connection, "PRAGMA database_list")
    main = [row for row in databases if row[1] == "main"]
    names = {row[1] for row in databases}
    foreign_keys = _fetchone(connection, "PRAGMA foreign_keys")
    observed_query_only = _fetchone(connection, "PRAGMA query_only")
    try:
        bound_path = Path(main[0][2]).resolve() if len(main) == 1 and main[0][2] else None
    except (OSError, RuntimeError, ValueError):
        bound_path = None
    allowed_names = {"main", "temp"} if query_only else {"main"}
    if ((repository is not None and bound_path != repository.db_path) or names - allowed_names
            or foreign_keys is None or type(foreign_keys[0]) is not int or foreign_keys[0] != 1
            or observed_query_only is None or type(observed_query_only[0]) is not int
            or observed_query_only[0] != query_only):
        _invalid("invalid_workflow_fixed_test_transaction")
    if "temp" in names and _fetchone(connection, "SELECT 1 FROM temp.sqlite_master LIMIT 1") is not None:
        _invalid("invalid_workflow_fixed_test_transaction")


def _catalog_objects(catalog: SchemaCatalog):
    return tuple(row for row in catalog.rows if "workflow_fixed_test" in row[1].lower()
                 or "workflow_fixed_test" in row[2].lower()
                 or any(prefix in row[1].lower() or prefix in row[2].lower()
                        for prefix in (_PROVENANCE_TABLE, _JOURNAL_TABLE, _CLOSURE_TABLE)))


def _read_catalog(connection: sqlite3.Connection) -> SchemaCatalog:
    # A local cursor factory must not inherit or change the writer's factory.
    return SchemaCatalog(tuple(tuple(row) for row in _fetchall(connection,
        "SELECT type,name,tbl_name,sql FROM main.sqlite_master")))


def _parent_reader_version(connection: sqlite3.Connection) -> int | None:
    catalog = _read_catalog(connection)
    if not catalog.has_table("workflow_schema_meta"):
        return None
    row = _fetchone(connection,
        "SELECT minimum_reader_version FROM main.workflow_schema_meta WHERE singleton=1 LIMIT 2")
    if row is None or type(row[0]) is not int:
        return None
    return row[0]


def _expected_table_info(table: str):
    if table in (_META_TABLE, _CLOSURE_META_TABLE):
        columns = (("singleton", "INTEGER", 1, 1),
                   ("schema_version", "INTEGER", 1, 0),
                   ("minimum_reader_version", "INTEGER", 1, 0))
    elif table == _CLOSURE_TABLE:
        columns = (("command_id", "TEXT", 1, 1), ("source_receipt_digest", "TEXT", 1, 0),
                   ("closure_bytes", "BLOB", 1, 0), ("closure_digest", "TEXT", 1, 0),
                   ("closure_size", "INTEGER", 1, 0), ("publication_state", "TEXT", 1, 0))
    elif table == _PROVENANCE_TABLE:
        columns = tuple((name, kind, 1, int(name == "command_id")) for name, kind in (
            ("command_id", "TEXT"), ("owner_id", "TEXT"), ("node_id", "TEXT"), ("worker_id", "TEXT"),
            ("credential_fingerprint", "TEXT"), ("received_at", "REAL"), ("command_digest", "TEXT"),
            ("args_hash", "TEXT"), ("result_digest", "TEXT"), ("receipt_digest", "TEXT"),
            ("status", "TEXT"), ("command_public_key", "BLOB")))
    elif table == _JOURNAL_TABLE:
        columns = (("command_id", "TEXT", 1, 1), ("receipt_snapshot", "BLOB", 1, 0),
                   ("receipt_digest", "TEXT", 1, 0))
    else:
        columns = (("owner_id", "TEXT", 1, 1), ("workspace_id", "TEXT", 1, 0),
                   ("workflow_id", "TEXT", 1, 2), ("step_key", "TEXT", 1, 3),
                   ("generation", "INTEGER", 1, 4), ("dispatch_token", "TEXT", 1, 0),
                   ("context_snapshot", "BLOB", 1, 0), ("context_digest", "TEXT", 1, 0),
                   ("command_id", "TEXT", 1, 0), ("physical_resource_key", "TEXT", 1, 0),
                   ("qualification_snapshot", "BLOB", 1, 0), ("qualification_digest", "TEXT", 1, 0),
                   ("terminal_proof_snapshot", "BLOB", 0, 0), ("terminal_proof_digest", "TEXT", 0, 0))
    return [(index, name, kind, notnull, None, primary, 0)
            for index, (name, kind, notnull, primary) in enumerate(columns)]


def _index_info(connection: sqlite3.Connection, index: str):
    rows = _fetchall(connection, f'PRAGMA main.index_xinfo("{index}")')
    return tuple(tuple(row) for row in rows)


def _index_columns(connection: sqlite3.Connection, index: str) -> tuple[str, ...]:
    return tuple(row[2] for row in _index_info(connection, index) if row[5] == 1)


def _verify_physical_catalog(connection: sqlite3.Connection, *, closure: bool = False) -> None:
    tables = {**DDL, **CLOSURE_DDL} if closure else DDL
    for table in tables:
        columns = _fetchall(connection, f'PRAGMA main.table_xinfo("{table}")')
        if [tuple(row) for row in columns] != _expected_table_info(table):
            _invalid("invalid_workflow_fixed_test_columns")
    context_indexes = _fetchall(connection, f'PRAGMA main.index_list("{_CONTEXT_TABLE}")')
    meta_indexes = _fetchall(connection, f'PRAGMA main.index_list("{_META_TABLE}")')
    if len(context_indexes) != 3 or meta_indexes:
        _invalid("invalid_workflow_fixed_test_indexes")
    named = [row for row in context_indexes if row[1] == _PHYSICAL_INDEX]
    auto = [row for row in context_indexes if row[1] != _PHYSICAL_INDEX]
    if (len(named) != 1 or tuple(named[0])[2:5] != (0, "c", 0)
            or len(auto) != 2 or any(row[2] != 1 for row in auto)
            or _index_columns(connection, _PHYSICAL_INDEX) != ("physical_resource_key",)):
        _invalid("invalid_workflow_fixed_test_indexes")
    auto_columns = sorted(_index_columns(connection, row[1]) for row in auto)
    if auto_columns != sorted((("owner_id", "workflow_id", "step_key", "generation"),
                               ("dispatch_token",))):
        _invalid("invalid_workflow_fixed_test_indexes")
    context_column_ids = {row[1]: row[0] for row in _fetchall(
        connection, f'PRAGMA main.table_xinfo("{_CONTEXT_TABLE}")')}
    expected_infos = {
        ("physical_resource_key",): ((0, context_column_ids["physical_resource_key"],
                                       "physical_resource_key", 0, "BINARY", 1),
                                      (1, -1, None, 0, "BINARY", 0)),
        ("dispatch_token",): ((0, context_column_ids["dispatch_token"],
                               "dispatch_token", 0, "BINARY", 1),
                              (1, -1, None, 0, "BINARY", 0)),
        ("owner_id", "workflow_id", "step_key", "generation"): (
            (0, context_column_ids["owner_id"], "owner_id", 0, "BINARY", 1),
            (1, context_column_ids["workflow_id"], "workflow_id", 0, "BINARY", 1),
            (2, context_column_ids["step_key"], "step_key", 0, "BINARY", 1),
            (3, context_column_ids["generation"], "generation", 0, "BINARY", 1),
            (4, -1, None, 0, "BINARY", 0)),
    }
    for row in context_indexes:
        key_columns = _index_columns(connection, row[1])
        if _index_info(connection, row[1]) != expected_infos.get(key_columns):
            _invalid("invalid_workflow_fixed_test_indexes")
    foreign_keys = _fetchall(connection, f'PRAGMA main.foreign_key_list("{_CONTEXT_TABLE}")')
    grouped: dict[int, list[tuple[int, str, str, str, str, str, str]]] = {}
    for row in foreign_keys:
        grouped.setdefault(row[0], []).append((row[1], row[2], row[3], row[4], row[5], row[6], row[7]))
    observed = {
        tuple(sorted(values)) for values in grouped.values()
    }
    expected = {
        ((0, "workflow_dispatches", "dispatch_token", "token", "NO ACTION", "NO ACTION", "NONE"),),
        ((0, "workflow_steps", "owner_id", "owner_id", "NO ACTION", "NO ACTION", "NONE"),
         (1, "workflow_steps", "workspace_id", "workspace_id", "NO ACTION", "NO ACTION", "NONE"),
         (2, "workflow_steps", "workflow_id", "workflow_id", "NO ACTION", "NO ACTION", "NONE"),
         (3, "workflow_steps", "step_key", "step_key", "NO ACTION", "NO ACTION", "NONE"),
         (4, "workflow_steps", "generation", "generation", "NO ACTION", "NO ACTION", "NONE")),
    }
    if observed != expected or _fetchall(connection, f'PRAGMA main.foreign_key_list("{_META_TABLE}")'):
        _invalid("invalid_workflow_fixed_test_foreign_keys")
    receipt_tables = ((_PROVENANCE_TABLE, "platform_commands"),
                      (_JOURNAL_TABLE, _PROVENANCE_TABLE))
    if closure:
        receipt_tables += ((_CLOSURE_TABLE, _JOURNAL_TABLE),)
    for table, parent in receipt_tables:
        indexes = _fetchall(connection, f'PRAGMA main.index_list("{table}")')
        if (len(indexes) != 1 or tuple(indexes[0])[2:5] != (1, "pk", 0)
                or _index_info(connection, indexes[0][1]) != (
                    (0, 0, "command_id", 0, "BINARY", 1), (1, -1, None, 0, "BINARY", 0))):
            _invalid("invalid_workflow_fixed_test_indexes")
        if [tuple(row) for row in _fetchall(connection, f'PRAGMA main.foreign_key_list("{table}")')] != [
                (0, 0, parent, "command_id", "command_id", "NO ACTION", "CASCADE", "NONE")]:
            _invalid("invalid_workflow_fixed_test_foreign_keys")
    if closure and (_fetchall(connection, f'PRAGMA main.index_list("{_CLOSURE_META_TABLE}")')
                    or _fetchall(connection, f'PRAGMA main.foreign_key_list("{_META_TABLE}")')
                    or _fetchall(connection, f'PRAGMA main.foreign_key_list("{_CLOSURE_META_TABLE}")')):
        _invalid("invalid_workflow_fixed_test_foreign_keys")
    trigger_placeholders = ",".join("?" for _ in tables)
    triggers = _fetchall(connection,
        "SELECT name FROM main.sqlite_master WHERE type='trigger' AND tbl_name IN ("
        + trigger_placeholders + ")", tuple(tables))
    if triggers:
        _invalid("invalid_workflow_fixed_test_triggers")


def inspect_optional_schema(connection: sqlite3.Connection, *, repository: WorkflowRepository,
                             _catalog: SchemaCatalog | None = None) -> bool:
    """Inspect only the candidate leaf; success is not global reader-21 approval.

    Parent workflow marker lineage, predecessor extension compatibility,
    backup/restore, and migration coordination remain owned by the later
    aggregate schema task. This function never installs or enables anything.
    """
    return _inspect_optional_schema(connection, repository=repository, _catalog=_catalog, query_only=1)


def inspect_optional_schema_in_writer(connection: sqlite3.Connection, *, repository: WorkflowRepository,
                                       _catalog: SchemaCatalog | None = None) -> bool:
    """Inspect the candidate leaf on the original active writer transaction.

    All issued SQL is read-only. This API neither installs schema nor advances
    markers, commits, reopens, or changes the supplied connection. A valid leaf
    alone does not establish admission authority or aggregate reader approval.
    """
    return _inspect_optional_schema(connection, repository=repository, _catalog=_catalog, query_only=0)


def inspect_catalog_schema(connection, *, _catalog: SchemaCatalog | None = None) -> bool:
    """Inspect only the exact leaf catalog from an already-scoped caller.

    Parent schema inspection and wrapper readers use this API after their own
    transaction checks. Public repository-bound leaf inspection continues to
    require the exact database path, transaction and query-only mode.
    """
    raw_connection = connection if isinstance(connection, sqlite3.Connection) else getattr(
        connection, "connection", None)
    if not isinstance(raw_connection, sqlite3.Connection):
        _invalid("invalid_workflow_fixed_test_transaction")
    if not isinstance(connection, sqlite3.Connection) and not raw_connection.in_transaction:
        _invalid("invalid_workflow_fixed_test_transaction")
    try:
        databases = _fetchall(connection, "PRAGMA database_list")
        main = [row for row in databases if row[1] == "main"]
        if (len(main) != 1 or not main[0][2]
                or {row[1] for row in databases} - {"main", "temp"}
                or _fetchone(connection, "PRAGMA foreign_keys")[0] != 1):
            _invalid("invalid_workflow_fixed_test_transaction")
        if any(row[1] == "temp" for row in databases) and _fetchone(
                connection, "SELECT 1 FROM temp.sqlite_master LIMIT 1") is not None:
            _invalid("invalid_workflow_fixed_test_transaction")
        marker = _parent_reader_version(connection)
        return _verify_catalog(connection, _catalog, closure=(marker in (CLOSURE_READER_VERSION, 23, 24)))
    except WorkflowFixedTestSchemaError:
        raise
    except sqlite3.Error as exc:
        raise WorkflowFixedTestSchemaError("workflow_fixed_test_schema_store") from exc


def inspect_closure_catalog_schema(connection, *, _catalog: SchemaCatalog | None = None) -> bool:
    """Inspect the additive reader-22 closure catalog exactly.

    The reader-21 entry point intentionally keeps its old object set and will
    reject a database whose parent marker has advanced to 22. Callers that
    have independently accepted the reader-22 parent marker use this entry
    point to validate the complete base plus closure catalog.
    """
    raw_connection = connection if isinstance(connection, sqlite3.Connection) else getattr(
        connection, "connection", None)
    if not isinstance(raw_connection, sqlite3.Connection):
        _invalid("invalid_workflow_fixed_test_transaction")
    # Aggregate schema inspection may run on a plain read connection without
    # an explicit transaction.  Leaf writer/read APIs still enforce their
    # transaction contract at their own entry points.
    try:
        catalog = _read_catalog(connection)
        closure_names = {*CLOSURE_DDL, *CLOSURE_INDEXES}
        observed_names = {row[1] for row in catalog.rows}
        if not observed_names.intersection(closure_names):
            # A valid reader-21 base is the predecessor state for the
            # additive migration.  Absence is a negative result. Do not call
            # the reader-21 inspector here: with parent marker 22 it would
            # treat the deliberately absent successor as an incomplete leaf.
            return False
        return _verify_catalog(connection, _catalog, closure=True)
    except WorkflowFixedTestSchemaError:
        raise
    except sqlite3.Error as exc:
        raise WorkflowFixedTestSchemaError("workflow_fixed_test_schema_store") from exc


def _inspect_optional_schema(connection: sqlite3.Connection, *, repository: WorkflowRepository,
                             _catalog: SchemaCatalog | None, query_only: int) -> bool:
    try:
        _guard_connection(connection, repository, query_only=query_only)
        marker = _parent_reader_version(connection)
        return _verify_catalog(connection, _catalog, closure=(marker in (CLOSURE_READER_VERSION, 23, 24)))
    except WorkflowFixedTestSchemaError:
        raise
    except sqlite3.Error as exc:
        raise WorkflowFixedTestSchemaError("workflow_fixed_test_schema_store") from exc
    except (OSError, TypeError, ValueError) as exc:
        raise WorkflowFixedTestSchemaError("invalid_workflow_fixed_test_schema") from exc


def _verify_catalog(connection, _catalog, *, closure: bool = False):
    observed_catalog = _read_catalog(connection)
    if _catalog is not None and _catalog != observed_catalog:
        _invalid("invalid_workflow_fixed_test_catalog")
    catalog = observed_catalog
    if not isinstance(catalog, SchemaCatalog):
        _invalid("invalid_workflow_fixed_test_catalog")
    objects = _catalog_objects(catalog)
    closure_names = {*CLOSURE_DDL, *CLOSURE_INDEXES}
    if not closure and any(row[1] in closure_names for row in objects):
        _invalid("unsupported_workflow_fixed_test_schema")
    if not objects:
        # A parent reader marker cannot claim this candidate leaf is present
        # when its declarations are missing. Workflow itself is optional in
        # platform-only backups, so absence of its parent table is valid here.
        row = (_fetchone(connection,
            "SELECT minimum_reader_version FROM main.workflow_schema_meta WHERE singleton=1")
            if catalog.has_table("workflow_schema_meta") else None)
        if row is not None and type(row[0]) is int and row[0] >= READER_VERSION:
            _invalid("incomplete_workflow_fixed_test_schema")
        return False
    explicit = {row[1]: row for row in objects if row[3] is not None}
    expected: dict[str, tuple[str, str]] = {
        **{name: ("table", declaration) for name, declaration in DDL.items()},
        **{name: ("index", declaration) for name, declaration in INDEXES.items()},
    }
    if closure:
        expected.update({name: ("table", declaration) for name, declaration in CLOSURE_DDL.items()})
        expected.update({name: ("index", declaration) for name, declaration in CLOSURE_INDEXES.items()})
    if set(explicit) != set(expected) or len(explicit) != len(expected):
        _invalid("incomplete_workflow_fixed_test_schema")
    for name, (kind, declaration) in expected.items():
        row = explicit[name]
        table = name if kind == "table" else _CONTEXT_TABLE
        if (row[0] != kind or row[2] != table
                or _normalise(row[3]) != _normalise(declaration)):
            _invalid("invalid_workflow_fixed_test_schema")
    if any(row[0] != "index" or not row[1].startswith("sqlite_autoindex_") or row[3] is not None
           for row in objects if row[3] is None):
        _invalid("invalid_workflow_fixed_test_schema")
    _verify_physical_catalog(connection, closure=closure)
    rows = _fetchall(connection,
        f"SELECT singleton,schema_version,minimum_reader_version FROM main.{_META_TABLE} LIMIT 2")
    # The base fixed-test leaf keeps its reader-21 marker; the additive
    # closure successor has its own marker and advances the parent aggregate.
    expected_meta = (1, 1, READER_VERSION)
    if (len(rows) != 1 or any(type(value) is not int for value in rows[0])
            or tuple(rows[0]) != expected_meta):
        _invalid("unsupported_workflow_fixed_test_schema")
    if closure:
        closure_rows = _fetchall(connection,
            f"SELECT singleton,schema_version,minimum_reader_version FROM main.{_CLOSURE_META_TABLE} LIMIT 2")
        if (len(closure_rows) != 1 or any(type(value) is not int for value in closure_rows[0])
                or tuple(closure_rows[0]) != (1, 1, CLOSURE_READER_VERSION)):
            _invalid("unsupported_workflow_fixed_test_schema")
    return True


def _digest(value: object) -> bool:
    return type(value) is str and _DIGEST.fullmatch(value) is not None


def _bounded_json(raw: bytes, *, maximum: int) -> dict[str, object]:
    if type(raw) is not bytes or not 1 <= len(raw) <= maximum:
        _invalid("invalid_workflow_fixed_test_snapshot")
    try:
        text = raw.decode("utf-8", errors="strict")

        def object_pairs(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    _invalid("duplicate_workflow_fixed_test_json_key")
                result[key] = value
            return result

        def reject_constant(_value):
            _invalid("invalid_workflow_fixed_test_json")

        value = json.loads(text, object_pairs_hook=object_pairs, parse_constant=reject_constant)
    except WorkflowFixedTestSchemaError:
        raise
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError, ValueError, TypeError) as exc:
        raise WorkflowFixedTestSchemaError("invalid_workflow_fixed_test_snapshot") from exc
    if type(value) is not dict:
        _invalid("invalid_workflow_fixed_test_snapshot")
    return value


def _text_projection(name: str, *, maximum: int, minimum: int = 1, nullable: bool = False) -> str:
    """Return bounded bytes rather than invoking a caller's TEXT decoder.

    Names and bounds are module-owned constants. SQLite TEXT length stops at
    NUL and counts characters, so every boundary must use the stored byte size.
    Invalid nullable values use an empty BLOB to remain distinct from SQL NULL.
    """
    original_null = f'WHEN "{name}" IS NULL THEN NULL ' if nullable else ""
    invalid = "X''" if nullable else "NULL"
    return (f'CASE {original_null}WHEN typeof("{name}")=\'text\' '
            f'AND length(CAST("{name}" AS BLOB)) BETWEEN {minimum} AND {maximum} '
            f'THEN CAST("{name}" AS BLOB) ELSE {invalid} END AS "{name}"')


def _text(raw: object, code: str) -> str:
    if type(raw) is not bytes or not raw:
        _invalid(code)
    try:
        return raw.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise WorkflowFixedTestSchemaError(code) from exc


def _one_identity(connection: sqlite3.Connection, table: str, columns: tuple[str, ...], predicate: str,
                  parameters, expected: tuple[object, ...]) -> None:
    # Compare inside SQLite and return only a scalar. Corrupt scope TEXT must
    # never be materialized, even if it is megabytes long or invalid UTF-8.
    checks = []
    values = []
    for name, value in zip(columns, expected):
        if type(value) is str:
            checks.append(f'(typeof("{name}")=\'text\' AND CAST("{name}" AS BLOB)=?)')
            values.append(value.encode("utf-8"))
        else:
            checks.append(f'(typeof("{name}")=\'integer\' AND "{name}"=?)')
            values.append(value)
    rows = _fetchall(connection, "SELECT CASE WHEN " + " AND ".join(checks)
        + f' THEN 1 ELSE 0 END FROM main."{table}" WHERE {predicate} LIMIT 2', (*values, *parameters))
    if len(rows) != 1 or tuple(rows[0]) != (1,):
        _invalid("workflow_fixed_test_scope_conflict")


def _check_command_identity(connection: sqlite3.Connection, catalog: SchemaCatalog,
                            record: WorkflowFixedTestContextRecord, proof: DagFixedTestTerminalProof | None) -> None:
    if not catalog.has_table("platform_commands"):
        return
    columns = {row[1] for row in _fetchall(connection, 'PRAGMA main.table_xinfo("platform_commands")')}
    if "command_id" not in columns:
        if proof is not None:
            _invalid("workflow_fixed_test_command_conflict")
        return
    available = ("command_id", "owner_id", "target_node", "action", "resource_id", "arguments",
                 "retry_class", "expires_at", "args_hash", "run_id", "grant_id")
    selected = tuple(name for name in available if name in columns and name != "arguments")
    # command_id alone is a persisted identity surface; the wider canonical
    # command is checked when this schema stores enough fields to reconstruct it.
    # Read only scalar metadata for arguments here. SQLite's text length is a
    # character count and stops at NUL; casting to BLOB measures stored bytes.
    # The follow-up projection returns at most 65,536 bytes and never returns
    # or encodes an unbounded stored value merely to discover it is oversized.
    text_columns = {"command_id", "owner_id", "target_node", "action", "resource_id", "retry_class", "args_hash"}
    projection = []
    for name in selected:
        if name in text_columns:
            projection.append(_text_projection(name, maximum=64 if name == "args_hash" else 128))
        elif name == "expires_at":
            projection.append('CASE WHEN typeof("expires_at") IN (\'integer\',\'real\') '
                              'THEN "expires_at" ELSE NULL END AS "expires_at"')
        else:
            # The supported fixed-test command requires NULL run/grant ids;
            # only the nullness of potentially unbounded values is relevant.
            projection.append(f'CASE WHEN "{name}" IS NULL THEN NULL ELSE 1 END AS "{name}"')
    if "arguments" in columns:
        projection.extend((
            'typeof("arguments") AS "__arguments_type"',
            'length(CAST("arguments" AS BLOB)) AS "__arguments_bytes"',
        ))
    rows = _fetchall(connection,
        "SELECT " + ",".join(projection)
        + " FROM main.platform_commands WHERE command_id=? LIMIT 2", (record.command_id,))
    if len(rows) > 1:
        _invalid("workflow_fixed_test_command_conflict")
    if not rows:
        if proof is not None:
            _invalid("workflow_fixed_test_command_conflict")
        return
    required = {"command_id", "owner_id", "target_node", "action", "resource_id", "arguments",
                "retry_class", "expires_at", "args_hash", "run_id", "grant_id"}
    if not required.issubset(columns):
        _invalid("workflow_fixed_test_command_conflict")
    command = {name: (_text(rows[0][name], "workflow_fixed_test_command_conflict")
                      if name in text_columns else rows[0][name]) for name in selected}
    if command["command_id"] != record.command_id:
        _invalid("workflow_fixed_test_command_conflict")
    if (rows[0]["__arguments_type"] != "text"
            or type(rows[0]["__arguments_bytes"]) is not int
            or not 1 <= rows[0]["__arguments_bytes"] <= 65536):
        _invalid("workflow_fixed_test_command_conflict")
    try:
        argument_rows = _fetchall(connection,
            'SELECT CASE WHEN typeof("arguments")=\'text\' '
            'AND length(CAST("arguments" AS BLOB)) BETWEEN 1 AND 65536 '
            'THEN CAST("arguments" AS BLOB) ELSE NULL END AS "arguments" '
            "FROM main.platform_commands WHERE command_id=? LIMIT 2", (record.command_id,))
    except (sqlite3.Error, UnicodeError) as exc:
        raise WorkflowFixedTestSchemaError("workflow_fixed_test_command_conflict") from exc
    if len(argument_rows) != 1 or type(argument_rows[0]["arguments"]) is not bytes:
        _invalid("workflow_fixed_test_command_conflict")
    command["arguments"] = argument_rows[0]["arguments"]
    if command["owner_id"] != record.owner_id:
        _invalid("workflow_fixed_test_command_conflict")
    if command["action"] != REMOTE_TEST_ACTION:
        _invalid("workflow_fixed_test_command_conflict")
    if command["target_node"] != record.context.node_id:
        _invalid("workflow_fixed_test_command_conflict")
    if command["resource_id"] != record.workspace_id:
        _invalid("workflow_fixed_test_command_conflict")
    if command["run_id"] is not None:
        _invalid("workflow_fixed_test_command_conflict")
    if command["retry_class"] != "manual_only":
        _invalid("workflow_fixed_test_command_conflict")
    if command["grant_id"] is not None:
        _invalid("workflow_fixed_test_command_conflict")
    if (type(command["expires_at"]) not in (int, float) or not math.isfinite(command["expires_at"])
            or command["expires_at"] <= 0):
        _invalid("workflow_fixed_test_command_conflict")
    if not _digest(command["args_hash"]):
        _invalid("workflow_fixed_test_command_conflict")
    parsed_arguments: dict[str, object] | None = None
    if "arguments" in command:
        arguments = command["arguments"]
        if type(arguments) is bytes:
            try:
                parsed = _bounded_json(arguments, maximum=65536)
            except WorkflowFixedTestSchemaError as exc:
                raise WorkflowFixedTestSchemaError("workflow_fixed_test_command_conflict") from exc
            from fleet_core.workflow.dag_fixed_test_codec import DagFixedTestRequest

            expected_request = DagFixedTestRequest.from_context(record.context).payload()
            if (set(parsed) != set(expected_request) | {"_fleet_capability"}
                    or any(parsed.get(key) != value for key, value in expected_request.items())):
                _invalid("workflow_fixed_test_command_conflict")
            if args_hash(parsed) != command["args_hash"]:
                _invalid("workflow_fixed_test_command_conflict")
            parsed_arguments = parsed
        else:
            _invalid("workflow_fixed_test_command_conflict")
    canonical_fields = {"target_node", "action", "resource_id", "arguments", "retry_class", "expires_at",
                        "args_hash", "run_id", "grant_id"}
    if proof is not None:
        if not canonical_fields.issubset(command) or parsed_arguments is None:
            _invalid("workflow_fixed_test_command_conflict")
        if proof.args_hash != command["args_hash"]:
            _invalid("workflow_fixed_test_command_conflict")
        try:
            canonical = canonical_command_bytes({"command_id": command["command_id"],
                **command, "arguments": parsed_arguments})
        except (ValueError, TypeError, UnicodeEncodeError) as exc:
            raise WorkflowFixedTestSchemaError("workflow_fixed_test_command_conflict") from exc
        if hashlib.sha256(canonical).hexdigest() != proof.command_digest:
            _invalid("workflow_fixed_test_command_conflict")


def _parse_record(connection: sqlite3.Connection, row, catalog: SchemaCatalog) -> WorkflowFixedTestContextRecord:
    scope_names = ("owner_id", "workspace_id", "workflow_id", "step_key", "generation")
    row = dict(row)
    for name in scope_names[:4]:
        row[name] = _text(row[name], "workflow_fixed_test_scope_conflict")
    for name in ("dispatch_token", "command_id", "physical_resource_key"):
        row[name] = _text(row[name], "workflow_fixed_test_identity_invalid")
    row["context_digest"] = _text(row["context_digest"], "workflow_fixed_test_context_digest_conflict")
    row["qualification_digest"] = _text(row["qualification_digest"], "workflow_fixed_test_qualification_digest_conflict")
    if row["terminal_proof_digest"] is not None:
        row["terminal_proof_digest"] = _text(row["terminal_proof_digest"], "workflow_fixed_test_proof_link_conflict")
    if any(type(row[name]) is not str for name in scope_names[:4]) or type(row["generation"]) is not int:
        _invalid("workflow_fixed_test_scope_conflict")
    try:
        for name in scope_names[:4]:
            validate_reference(row[name])
    except WorkflowValidationError as exc:
        raise WorkflowFixedTestSchemaError("workflow_fixed_test_scope_conflict") from exc
    if not 1 <= row["generation"] <= _MAX_INTEGER:
        _invalid("workflow_fixed_test_scope_conflict")
    token, command_id, resource = row["dispatch_token"], row["command_id"], row["physical_resource_key"]
    if type(command_id) is not str:
        _invalid("workflow_fixed_test_identity_invalid")
    try:
        command_id_bytes = command_id.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise WorkflowFixedTestSchemaError("workflow_fixed_test_identity_invalid") from exc
    if type(token) is not str or not _digest(token) or not 1 <= len(command_id_bytes) <= 128:
        _invalid("workflow_fixed_test_identity_invalid")
    if not _digest(resource):
        _invalid("workflow_fixed_test_identity_invalid")
    context_bytes, context_digest = row["context_snapshot"], row["context_digest"]
    qualification_bytes, qualification_digest = row["qualification_snapshot"], row["qualification_digest"]
    if (type(context_bytes) is not bytes or len(context_bytes) > 65536 or not _digest(context_digest)
            or hashlib.sha256(context_bytes).hexdigest() != context_digest):
        _invalid("workflow_fixed_test_context_digest_conflict")
    if (type(qualification_bytes) is not bytes or len(qualification_bytes) > 65536
            or not _digest(qualification_digest)
            or hashlib.sha256(qualification_bytes).hexdigest() != qualification_digest):
        _invalid("workflow_fixed_test_qualification_digest_conflict")
    try:
        context = DagAdmittedTestContext.parse(context_bytes)
        qualification = NodeSandboxQualification.parse(qualification_bytes)
    except (WorkflowValidationError, TypeError, ValueError) as exc:
        raise WorkflowFixedTestSchemaError("invalid_workflow_fixed_test_snapshot") from exc
    row_scope = tuple(row[name] for name in scope_names)
    context_scope = (context.owner_id, context.workspace_id, context.workflow_id, context.step_key, context.generation)
    if (row_scope != context_scope or token != context.dispatch_token or context.context_digest != context_digest
            or context.physical_resource_key != resource
            or context.qualification_digest != qualification_digest
            or context.qualification_snapshot != qualification_bytes
            or qualification.qualification_digest != qualification_digest
            or (qualification.node_id, qualification.node_boot_id, qualification.physical_resource_key)
                != (context.node_id, context.node_boot_id, resource)):
        _invalid("workflow_fixed_test_context_scope_conflict")
    try:
        expected_command_id = remote_test_command_id(token)
    except RemoteTestError as exc:
        raise WorkflowFixedTestSchemaError("workflow_fixed_test_identity_invalid") from exc
    if command_id != expected_command_id:
        _invalid("workflow_fixed_test_command_conflict")
    if token != make_dispatch_token(row["owner_id"], row["workflow_id"], row["step_key"], row["generation"]):
        _invalid("workflow_fixed_test_dispatch_token_conflict")
    dispatch_expected = (*row_scope, token, context.dispatch_payload_hash)
    _one_identity(connection, "workflow_dispatches", (*scope_names, "token", "payload_hash"), "token=?",
        (token,), dispatch_expected)
    step_expected = row_scope
    _one_identity(connection, "workflow_steps", scope_names,
        "owner_id=? AND workflow_id=? AND step_key=? AND generation=?",
        (row["owner_id"], row["workflow_id"], row["step_key"], row["generation"]), step_expected)
    proof = None
    proof_bytes, proof_digest = row["terminal_proof_snapshot"], row["terminal_proof_digest"]
    if (proof_bytes is None) != (proof_digest is None):
        _invalid("workflow_fixed_test_proof_pair_conflict")
    if proof_bytes is not None:
        proof_value = _bounded_json(proof_bytes, maximum=8192)
        try:
            proof = DagFixedTestTerminalProof.parse(proof_value)
        except (WorkflowValidationError, TypeError, ValueError) as exc:
            raise WorkflowFixedTestSchemaError("invalid_workflow_fixed_test_terminal_proof") from exc
        if (type(proof_bytes) is not bytes or proof.canonical_bytes != proof_bytes
                or not _digest(proof_digest) or proof.proof_digest != proof_digest
                or (proof.command_id, proof.context_digest, proof.dispatch_token, proof.physical_resource_key,
                    proof.qualification_digest, proof.node_id, proof.node_boot_id,
                    proof.provider_architecture_revision) != (
                        command_id, context_digest, token, resource, qualification_digest,
                        context.node_id, context.node_boot_id, context.architecture_revision)):
            _invalid("workflow_fixed_test_proof_link_conflict")
    record = WorkflowFixedTestContextRecord(*row_scope, token, command_id, resource, context, qualification, proof)
    _check_command_identity(connection, catalog, record, proof)
    return record


def read_contexts(connection: sqlite3.Connection, *, repository: WorkflowRepository, owner_id: str,
                  workflow_id: str, step_key: str | None = None, generation: int | None = None,
                  limit: int = MAX_CONTEXT_ROWS) -> tuple[WorkflowFixedTestContextRecord, ...]:
    """Read and validate at most ``limit`` direct context rows from this snapshot."""
    return _read_contexts(connection, repository=repository, owner_id=owner_id, workflow_id=workflow_id,
                          step_key=step_key, generation=generation, limit=limit, query_only=1)


def read_contexts_in_writer(connection: sqlite3.Connection, *, repository: WorkflowRepository, owner_id: str,
                           workflow_id: str, step_key: str | None = None, generation: int | None = None,
                           limit: int = MAX_CONTEXT_ROWS) -> tuple[WorkflowFixedTestContextRecord, ...]:
    """Read candidate leaf records in the caller's original writer transaction.

    Uses only SELECT/read-only PRAGMA and leaves transaction lifecycle and
    connection factories to the caller. Parsed records confer no authority.
    """
    return _read_contexts(connection, repository=repository, owner_id=owner_id, workflow_id=workflow_id,
                          step_key=step_key, generation=generation, limit=limit, query_only=0)


def _read_contexts(connection: sqlite3.Connection, *, repository: WorkflowRepository, owner_id: str,
                   workflow_id: str, step_key: str | None, generation: int | None,
                   limit: int, query_only: int) -> tuple[WorkflowFixedTestContextRecord, ...]:
    if type(limit) is not int or not 1 <= limit <= MAX_CONTEXT_ROWS:
        _invalid("workflow_fixed_test_limit_invalid")
    try:
        validate_reference(owner_id)
        validate_reference(workflow_id)
        if step_key is not None:
            validate_reference(step_key)
        if generation is not None and (type(generation) is not int or not 1 <= generation <= _MAX_INTEGER):
            _invalid("workflow_fixed_test_scope_invalid")
    except WorkflowValidationError as exc:
        raise WorkflowFixedTestSchemaError("workflow_fixed_test_scope_invalid") from exc
    try:
        if not _inspect_optional_schema(connection, repository=repository, _catalog=None, query_only=query_only):
            return ()
        catalog = _read_catalog(connection)
        predicates = ["owner_id=?", "workflow_id=?"]
        parameters: list[object] = [owner_id, workflow_id]
        if step_key is not None:
            predicates.append("step_key=?")
            parameters.append(step_key)
        if generation is not None:
            predicates.append("generation=?")
            parameters.append(generation)
        bounded_columns = (
            *(_text_projection(name, maximum=128) for name in ("owner_id", "workspace_id", "workflow_id", "step_key")),
            "CASE WHEN typeof(generation)='integer' THEN generation ELSE NULL END AS generation",
            _text_projection("dispatch_token", minimum=64, maximum=64),
            ("CASE WHEN typeof(context_snapshot)='blob' AND length(context_snapshot) BETWEEN 1 AND 65536 "
                "THEN context_snapshot ELSE NULL END AS context_snapshot"),
            _text_projection("context_digest", minimum=64, maximum=64),
            _text_projection("command_id", maximum=128),
            _text_projection("physical_resource_key", minimum=64, maximum=64),
            ("CASE WHEN typeof(qualification_snapshot)='blob' AND length(qualification_snapshot) BETWEEN 1 AND 65536 "
                "THEN qualification_snapshot ELSE X'' END AS qualification_snapshot"),
            _text_projection("qualification_digest", minimum=64, maximum=64),
            ("CASE WHEN terminal_proof_snapshot IS NULL THEN NULL "
                "WHEN typeof(terminal_proof_snapshot)='blob' AND length(terminal_proof_snapshot) BETWEEN 1 AND 8192 "
                "THEN terminal_proof_snapshot ELSE X'' END AS terminal_proof_snapshot"),
            _text_projection("terminal_proof_digest", minimum=64, maximum=64, nullable=True),
        )
        sql = ("SELECT " + ",".join(bounded_columns) + f" FROM main.{_CONTEXT_TABLE} WHERE "
               + " AND ".join(predicates) + " ORDER BY step_key,generation LIMIT ?")
        rows = _fetchall(connection, sql, (*parameters, limit + 1))
        if len(rows) > limit:
            _invalid("workflow_fixed_test_limit_exceeded")
        return tuple(_parse_record(connection, row, catalog) for row in rows)
    except WorkflowFixedTestSchemaError:
        raise
    except sqlite3.Error as exc:
        raise WorkflowFixedTestSchemaError("workflow_fixed_test_schema_store") from exc


def validate_snapshot(connection: sqlite3.Connection, *, repository: WorkflowRepository | None = None) -> bool:
    """Validate every retained fixed-test context on the backup snapshot.

    The parent inspector checks only the physical catalog.  Backup and restore
    additionally need the row-level closure, so every context is parsed through
    the bounded reader and every scope is visited exactly once.
    """
    if not inspect_catalog_schema(connection):
        return False
    if repository is None:
        database = _fetchone(connection, "PRAGMA database_list")
        if database is None or not database[2]:
            _invalid("invalid_workflow_fixed_test_transaction")
        repository = WorkflowRepository(Path(database[2]))
    scopes = _fetchall(connection,
        "SELECT DISTINCT " + _text_projection("owner_id", maximum=128) + ","
        + _text_projection("workflow_id", maximum=128)
        + f" FROM main.{_CONTEXT_TABLE} LIMIT ?", (MAX_CONTEXT_ROWS + 1,))
    if len(scopes) > MAX_CONTEXT_ROWS:
        _invalid("workflow_fixed_test_limit_exceeded")
    total = _fetchone(connection, f"SELECT count(*) FROM main.{_CONTEXT_TABLE}")
    if total is None or type(total[0]) is not int or total[0] > MAX_CONTEXT_ROWS:
        _invalid("workflow_fixed_test_limit_exceeded")
    for scope in scopes:
        owner_id = _text(scope[0], "workflow_fixed_test_scope_conflict")
        workflow_id = _text(scope[1], "workflow_fixed_test_scope_conflict")
        rows = _read_contexts(connection, repository=repository, owner_id=owner_id,
                       workflow_id=workflow_id, step_key=None, generation=None,
                       limit=MAX_CONTEXT_ROWS, query_only=0)
        if any(record.terminal_proof is not None for record in rows):
            _invalid("workflow_fixed_test_terminal_authority_unavailable")
        for record in rows:
            _validate_preterminal_command(connection, record)
    return True


def _validate_preterminal_command(connection: sqlite3.Connection,
                                  record: WorkflowFixedTestContextRecord) -> None:
    """Require nonterminal work or the exact frozen restore quarantine.

    The snapshot validator has no NodeJournal or publication consumer. A
    terminal command or a stored proof therefore cannot be upgraded to a
    backupable successful result here.
    """
    command = _fetchall(connection,
        "SELECT CASE WHEN typeof(status)='text' AND length(CAST(status AS BLOB)) BETWEEN 1 AND 32 "
        "THEN CAST(status AS BLOB) ELSE NULL END, "
        "CASE WHEN result IS NULL THEN NULL "
        "WHEN typeof(result)='text' AND length(CAST(result AS BLOB)) BETWEEN 1 AND 1024 "
        "THEN CAST(result AS BLOB) ELSE X'' END, "
        "CASE WHEN typeof(target_node)='text' AND length(CAST(target_node AS BLOB)) BETWEEN 1 AND 128 "
        "THEN CAST(target_node AS BLOB) ELSE NULL END,lease_owner,lease_until "
        "FROM main.platform_commands WHERE command_id=? LIMIT 2", (record.command_id,))
    if (len(command) != 1 or type(command[0][2]) is not bytes
            or _text(command[0][2], "workflow_fixed_test_command_conflict") != record.context.node_id):
        _invalid("workflow_fixed_test_terminal_authority_unavailable")
    quarantine = b'{"reason":"restored_backup_requires_reconciliation"}'
    restored = (command[0][0] == b"unknown" and command[0][1] == quarantine
                and command[0][3] is None and command[0][4] is None)
    succeeded = command[0][0] == b"succeeded"
    if succeeded:
        # A succeeded command remains backupable only after reader-22 has
        # retained and authenticated its canonical closure alongside the
        # original signed NodeJournal receipt. This observation is evidence
        # retention only; it cannot settle budget, release occupancy, or
        # authorize a physical stop.
        try:
            from .workflow_fixed_test_closure import (
                FixedTestClosurePersistenceObservation,
                read_authenticated_fixed_test_closure_in_writer,
            )
            from .workflow_fixed_test_receipt import _command_row
            from .workflow_schema import inspect_schema

            metadata = inspect_schema(connection)
            if metadata is None or metadata["minimum_reader_version"] not in (22, 23, 24):
                _invalid("workflow_fixed_test_terminal_authority_unavailable")
            observation = read_authenticated_fixed_test_closure_in_writer(
                connection,
                command=_command_row(connection, record.command_id),
                context=record.context,
            )
            if (type(observation) is not FixedTestClosurePersistenceObservation
                    or observation.source_receipt_authenticated is not True
                    or observation.physical_stop_authority is not False
                    or observation.settlement_authorized is not False
                    or observation.occupancy_retained is not True):
                _invalid("workflow_fixed_test_terminal_authority_unavailable")
        except WorkflowFixedTestSchemaError:
            raise
        except Exception as exc:
            raise WorkflowFixedTestSchemaError(
                "workflow_fixed_test_terminal_authority_unavailable"
            ) from exc
    elif not restored and (command[0][0] not in (b"queued", b"leased", b"accepted", b"running")
                           or command[0][1] is not None):
        _invalid("workflow_fixed_test_terminal_authority_unavailable")
    payload = json.dumps({"command_id": record.command_id, "owner_id": record.owner_id,
                          "target_node": record.context.node_id},
                         sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    outbox = _fetchall(connection,
        "SELECT CASE WHEN typeof(event_type)='text' AND length(CAST(event_type AS BLOB)) BETWEEN 1 AND 32 "
        "THEN CAST(event_type AS BLOB) ELSE NULL END, "
        "CASE WHEN typeof(payload)='text' AND length(CAST(payload AS BLOB)) BETWEEN 1 AND 1024 "
        "THEN CAST(payload AS BLOB) ELSE NULL END,state,lease_owner,lease_until "
        "FROM main.platform_command_outbox WHERE command_id=? LIMIT 2", (record.command_id,))
    if len(outbox) != 1 or tuple(outbox[0][:2]) != (b"command_queued", payload):
        _invalid("workflow_fixed_test_outbox_conflict")
    if restored:
        scope = (record.owner_id, record.workspace_id, record.workflow_id)
        metadata = _fetchone(connection,
            "SELECT admission_mode FROM main.workflow_schema_meta WHERE singleton=1")
        budget = _fetchall(connection,
            "SELECT settlement,charged_tokens,charged_requests FROM main.workflow_budget_reservations "
            "WHERE owner_id=? AND workspace_id=? AND workflow_id=? AND step_key=? AND generation=? LIMIT 2",
            (*scope, record.step_key, record.generation))
        root = _fetchall(connection,
            "SELECT settlement,charged_tokens,charged_requests FROM main.workflow_dag_root_reservations "
            "WHERE owner_id=? AND workspace_id=? AND workflow_id=? LIMIT 2", scope)
        if (metadata is None or metadata[0] != "frozen"
                or tuple(outbox[0][2:]) != ("quarantined", None, None)
                or len(budget) != 1 or tuple(budget[0]) != ("unknown", None, None)
                or len(root) != 1 or tuple(root[0]) != ("unknown", 0, 0)):
            _invalid("workflow_fixed_test_terminal_authority_unavailable")


def _execute(connection: sqlite3.Connection, sql: str, parameters=()):
    return connection.execute(sql, parameters)


def _install(connection: sqlite3.Connection) -> None:
    if not connection.in_transaction:
        _invalid("workflow_fixed_test_migration_transaction_required")
    if inspect_optional_schema_in_writer(connection, repository=_migration_repository(connection)):
        _invalid("workflow_fixed_test_already_installed")
    for declaration in (*DDL.values(), *INDEXES.values()):
        _execute(connection, declaration).close()
    _execute(connection, "INSERT INTO workflow_fixed_test_schema_meta VALUES(1,1,21)").close()
    cursor = _execute(connection,
        "UPDATE workflow_schema_meta SET minimum_reader_version=21 "
        "WHERE singleton=1 AND minimum_reader_version=20")
    try:
        if cursor.rowcount != 1:
            _invalid("invalid_workflow_fixed_test_reader")
    finally:
        cursor.close()


def _install_closure(connection: sqlite3.Connection) -> None:
    if not connection.in_transaction:
        _invalid("workflow_fixed_test_migration_transaction_required")
    if not inspect_optional_schema_in_writer(connection, repository=_migration_repository(connection)):
        _invalid("workflow_fixed_test_predecessor_required")
    partial = _fetchall(connection,
        "SELECT name FROM main.sqlite_master WHERE name IN (?,?) LIMIT 3",
        (_CLOSURE_META_TABLE, _CLOSURE_TABLE))
    if partial:
        _invalid("workflow_fixed_test_closure_already_installed")
    for declaration in (*CLOSURE_DDL.values(), *CLOSURE_INDEXES.values()):
        _execute(connection, declaration).close()
    _execute(connection, "INSERT INTO workflow_fixed_test_closure_schema_meta VALUES(1,1,22)").close()
    cursor = _execute(connection,
        "UPDATE workflow_schema_meta SET minimum_reader_version=22 "
        "WHERE singleton=1 AND minimum_reader_version=21")
    try:
        if cursor.rowcount != 1:
            _invalid("invalid_workflow_fixed_test_reader")
    finally:
        cursor.close()


def _migration_repository(connection: sqlite3.Connection) -> WorkflowRepository:
    row = _fetchone(connection, "PRAGMA database_list")
    if row is None or not row[2]:
        _invalid("invalid_workflow_fixed_test_transaction")
    return WorkflowRepository(Path(row[2]))


def migrate(repository: WorkflowRepository, *, enabled=False, artifact_root=None, backup_root=None) -> bool:
    """Install reader-21 fixed-test storage after a verified whole-pair backup."""
    if type(enabled) is not bool:
        _invalid("invalid_workflow_fixed_test_migration_gate")
    try:
        with closing(sqlite3.connect(repository.db_path.as_uri() + "?mode=ro", uri=True, timeout=10)) as reader:
            reader.execute("PRAGMA foreign_keys=ON").close()
            reader.execute("BEGIN").close()
            reader.execute("PRAGMA query_only=ON").close()
            metadata = __import__("hub.infrastructure.workflow_schema", fromlist=["inspect_schema"]).inspect_schema(reader)
            installed = inspect_optional_schema(reader, repository=repository)
        if not enabled or installed:
            return False
        if metadata is None or metadata["minimum_reader_version"] != 20:
            _invalid("workflow_fixed_test_predecessor_required")
        if artifact_root is None or backup_root is None:
            _invalid("workflow_fixed_test_backup_required")
        from .platform_backup import BackupError, PlatformBackupService
        with artifact_snapshot_barrier(Path(artifact_root)), closing(sqlite3.connect(
                repository.db_path.as_uri() + "?mode=rw", uri=True, timeout=10, isolation_level=None)) as connection:
            connection.execute("PRAGMA foreign_keys=ON").close()
            connection.execute("BEGIN IMMEDIATE").close()
            try:
                metadata = __import__("hub.infrastructure.workflow_schema", fromlist=["inspect_schema"]).inspect_schema(connection)
                if metadata is None or metadata["minimum_reader_version"] != 20:
                    _invalid("workflow_fixed_test_predecessor_required")
                if inspect_optional_schema_in_writer(connection, repository=repository):
                    return False
                service = PlatformBackupService()
                try:
                    created = service._create_backup_under_barrier(repository.db_path, Path(artifact_root), Path(backup_root))
                    if service.inspect_backup(Path(backup_root)) != created:
                        _invalid("workflow_fixed_test_backup_failed")
                except (BackupError, OSError, sqlite3.Error, TypeError, ValueError) as exc:
                    raise WorkflowFixedTestSchemaError("workflow_fixed_test_backup_failed") from exc
                _install(connection)
                __import__("hub.infrastructure.workflow_schema", fromlist=["inspect_schema"]).inspect_schema(connection)
                validate_snapshot(connection, repository=repository)
                if _fetchone(connection, "PRAGMA foreign_key_check") is not None:
                    _invalid("workflow_fixed_test_reference_invalid")
                connection.commit()
            finally:
                if connection.in_transaction:
                    connection.rollback()
        return True
    except WorkflowFixedTestSchemaError:
        raise
    except (sqlite3.Error, OSError, TypeError, ValueError) as exc:
        raise WorkflowFixedTestSchemaError("workflow_fixed_test_migration_failed") from exc


def migrate_closure(repository: WorkflowRepository, *, enabled=False, artifact_root=None, backup_root=None,
                    fixed_test_command_public_key: bytes | None = None,
                    fixed_test_source_command_public_key: bytes | None = None) -> bool:
    """Install additive reader-22 closure storage behind a backed-up gate."""
    if type(enabled) is not bool:
        _invalid("invalid_workflow_fixed_test_migration_gate")
    try:
        with closing(sqlite3.connect(repository.db_path.as_uri() + "?mode=ro", uri=True, timeout=10)) as reader:
            reader.execute("PRAGMA foreign_keys=ON").close()
            reader.execute("BEGIN").close()
            reader.execute("PRAGMA query_only=ON").close()
            metadata = __import__("hub.infrastructure.workflow_schema", fromlist=["inspect_schema"]).inspect_schema(reader)
            installed = _read_catalog(reader).has_table(_CLOSURE_TABLE)
        if not enabled or installed:
            return False
        if metadata is None or metadata["minimum_reader_version"] != 21:
            _invalid("workflow_fixed_test_predecessor_required")
        if artifact_root is None or backup_root is None:
            _invalid("workflow_fixed_test_backup_required")
        from .platform_backup import BackupError, PlatformBackupService
        with artifact_snapshot_barrier(Path(artifact_root)), closing(sqlite3.connect(
                repository.db_path.as_uri() + "?mode=rw", uri=True, timeout=10, isolation_level=None)) as connection:
            connection.execute("PRAGMA foreign_keys=ON").close()
            connection.execute("BEGIN IMMEDIATE").close()
            try:
                metadata = __import__("hub.infrastructure.workflow_schema", fromlist=["inspect_schema"]).inspect_schema(connection)
                if metadata is None or metadata["minimum_reader_version"] != 21:
                    _invalid("workflow_fixed_test_predecessor_required")
                closure_objects = _fetchall(connection,
                    "SELECT name FROM main.sqlite_master WHERE name IN (?,?) LIMIT 3",
                    (_CLOSURE_META_TABLE, _CLOSURE_TABLE))
                if closure_objects and inspect_closure_catalog_schema(connection):
                    return False
                service = PlatformBackupService(
                    fixed_test_command_public_key=fixed_test_command_public_key,
                    fixed_test_source_command_public_key=fixed_test_source_command_public_key,
                )
                try:
                    created = service._create_backup_under_barrier(repository.db_path, Path(artifact_root), Path(backup_root))
                    if service.inspect_backup(Path(backup_root)) != created:
                        _invalid("workflow_fixed_test_backup_failed")
                except (BackupError, OSError, sqlite3.Error, TypeError, ValueError) as exc:
                    raise WorkflowFixedTestSchemaError("workflow_fixed_test_backup_failed") from exc
                _install_closure(connection)
                # The parent aggregate reader has independent successor
                # migration checks. Validate this leaf and its marker here;
                # do not re-enter unrelated routing readers while the outer
                # migration transaction is still open.
                if not inspect_closure_catalog_schema(connection):
                    _invalid("invalid_workflow_fixed_test_schema")
                if not validate_snapshot(connection, repository=repository):
                    _invalid("invalid_workflow_fixed_test_schema")
                if _fetchone(connection, "PRAGMA foreign_key_check") is not None:
                    _invalid("workflow_fixed_test_reference_invalid")
                connection.commit()
            finally:
                if connection.in_transaction:
                    connection.rollback()
        return True
    except WorkflowFixedTestSchemaError:
        raise
    except (sqlite3.Error, OSError, TypeError, ValueError) as exc:
        raise WorkflowFixedTestSchemaError("workflow_fixed_test_migration_failed") from exc


__all__ = [
    "CLOSURE_DDL",
    "CLOSURE_INDEXES",
    "CLOSURE_READER_VERSION",
    "DDL",
    "INDEXES",
    "MAX_CONTEXT_ROWS",
    "READER_VERSION",
    "RECEIPT_DDL",
    "WorkflowFixedTestContextRecord",
    "WorkflowFixedTestSchemaError",
    "inspect_catalog_schema",
    "inspect_closure_catalog_schema",
    "inspect_optional_schema",
    "inspect_optional_schema_in_writer",
    "migrate",
    "migrate_closure",
    "read_contexts",
    "read_contexts_in_writer",
    "validate_snapshot",
]
