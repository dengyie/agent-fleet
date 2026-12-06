"""Reader-24 additive persistence for authenticated fixed-test execution witnesses.

The leaf stores transport evidence only.  It never grants physical-stop,
provider-zero, settlement, or re-execution authority.  Installation is owned by
an explicit whole-database migration; ordinary readers never create rows.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from hub.domain.workflow_errors import WorkflowPersistenceError
from hub.platform.artifact_lock import artifact_snapshot_barrier
from hub.infrastructure.workflow_schema_catalog import SchemaCatalog, read_schema_catalog

READER_VERSION = 24
SCHEMA_VERSION = 1
META_TABLE = "platform_fixed_test_execution_witness_schema_meta"
WITNESS_TABLE = "platform_fixed_test_execution_witnesses"
WITNESS_INDEX = "platform_fixed_test_execution_witnesses_receipt"
_MAX_BYTES = 24576
_MAX_TEXT = 128
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")


class WorkflowFixedTestExecutionWitnessSchemaError(WorkflowPersistenceError):
    """Bounded reader-24 witness schema failure."""


def _fail(code: str) -> None:
    raise WorkflowFixedTestExecutionWitnessSchemaError(code)


DDL = {
    META_TABLE: f"""CREATE TABLE {META_TABLE} (
        singleton INTEGER NOT NULL PRIMARY KEY CHECK(typeof(singleton)='integer' AND singleton=1),
        schema_version INTEGER NOT NULL CHECK(typeof(schema_version)='integer' AND schema_version={SCHEMA_VERSION}),
        minimum_reader_version INTEGER NOT NULL CHECK(typeof(minimum_reader_version)='integer' AND minimum_reader_version={READER_VERSION})
    )""",
    WITNESS_TABLE: f"""CREATE TABLE {WITNESS_TABLE} (
        command_id TEXT NOT NULL PRIMARY KEY
            REFERENCES platform_node_journal_receipts(command_id) ON DELETE CASCADE,
        receipt_digest TEXT NOT NULL
            CHECK(typeof(receipt_digest)='text' AND length(receipt_digest)=64
                AND receipt_digest NOT GLOB '*[^0-9a-f]*'),
        witness_bytes BLOB NOT NULL
            CHECK(typeof(witness_bytes)='blob' AND length(witness_bytes) BETWEEN 1 AND {_MAX_BYTES}),
        witness_digest TEXT NOT NULL
            CHECK(typeof(witness_digest)='text' AND length(witness_digest)=64
                AND witness_digest NOT GLOB '*[^0-9a-f]*'),
        witness_size INTEGER NOT NULL
            CHECK(typeof(witness_size)='integer' AND witness_size BETWEEN 1 AND {_MAX_BYTES}
                AND witness_size=length(witness_bytes)),
        owner_id TEXT NOT NULL
            CHECK(typeof(owner_id)='text' AND length(CAST(owner_id AS BLOB)) BETWEEN 1 AND {_MAX_TEXT}),
        workspace_id TEXT NOT NULL
            CHECK(typeof(workspace_id)='text' AND length(CAST(workspace_id AS BLOB)) BETWEEN 1 AND {_MAX_TEXT}),
        registration_id TEXT NOT NULL
            CHECK(typeof(registration_id)='text' AND length(CAST(registration_id AS BLOB)) BETWEEN 1 AND {_MAX_TEXT}),
        observation_sequence INTEGER NOT NULL
            CHECK(typeof(observation_sequence)='integer' AND observation_sequence BETWEEN 1 AND 9007199254740991),
        credential_fingerprint TEXT NOT NULL
            CHECK(typeof(credential_fingerprint)='text' AND length(credential_fingerprint)=64
                AND credential_fingerprint NOT GLOB '*[^0-9a-f]*'),
        credential_digest TEXT NOT NULL
            CHECK(typeof(credential_digest)='text' AND length(credential_digest)=64
                AND credential_digest NOT GLOB '*[^0-9a-f]*'),
        FOREIGN KEY(owner_id,workspace_id,registration_id,observation_sequence)
            REFERENCES platform_fixed_test_qualification_observations(owner_id,workspace_id,registration_id,observation_sequence)
            ON DELETE RESTRICT
    )""",
}
INDEXES = {
    WITNESS_INDEX: f"CREATE INDEX {WITNESS_INDEX} ON {WITNESS_TABLE}(receipt_digest)"
}
COLUMNS = (
    "command_id", "receipt_digest", "witness_bytes", "witness_digest", "witness_size",
    "owner_id", "workspace_id", "registration_id", "observation_sequence",
    "credential_fingerprint", "credential_digest",
)


def _rows(connection, sql: str, params: tuple[Any, ...] = ()):
    if isinstance(connection, sqlite3.Connection):
        cur = connection.cursor()
        cur.row_factory = None
        cur.execute(sql, params)
    else:
        cur = connection.execute(sql, params)
    try:
        return [tuple(row) for row in cur.fetchall()]
    finally:
        cur.close()


def _guard(connection, *, transaction: bool = True, query_only: int | None = None) -> None:
    original = connection if isinstance(connection, sqlite3.Connection) else getattr(connection, "connection", None)
    if not isinstance(original, sqlite3.Connection) or (transaction and not original.in_transaction):
        _fail("invalid_workflow_fixed_test_execution_witness_transaction")
    dbs = _rows(connection, "PRAGMA database_list")
    main = [row for row in dbs if row[1] == "main"]
    fk = _rows(connection, "PRAGMA foreign_keys")
    q = _rows(connection, "PRAGMA query_only")
    if len(main) != 1 or not main[0][2] or any(row[1] not in {"main", "temp"} for row in dbs):
        _fail("invalid_workflow_fixed_test_execution_witness_transaction")
    if (fk != [(1,)] or q not in ([(0,)], [(1,)])
            or (query_only is not None and q != [(query_only,)])):
        _fail("invalid_workflow_fixed_test_execution_witness_transaction")
    if any(row[1] == "temp" for row in dbs) and connection.execute("SELECT 1 FROM temp.sqlite_master LIMIT 1").fetchone() is not None:
        _fail("invalid_workflow_fixed_test_execution_witness_transaction")


def _parent_marker(connection) -> int | None:
    if not _rows(connection, "SELECT 1 FROM main.sqlite_master WHERE type='table' AND name='workflow_schema_meta'"):
        return None
    rows = _rows(connection, "SELECT minimum_reader_version FROM main.workflow_schema_meta WHERE singleton=1 LIMIT 2")
    if len(rows) != 1 or type(rows[0][0]) is not int:
        _fail("unsupported_workflow_fixed_test_execution_witness_reader")
    return rows[0][0]


def _normalise(sql: str | None) -> str:
    parts = re.split(r"('(?:[^']|'')*')", sql or "")
    return "".join(part if index % 2 else re.sub(r"\s+", "", part).lower()
                    for index, part in enumerate(parts)).rstrip(";")


def _verify_catalog(connection, catalog: SchemaCatalog | None = None, *, installing=False) -> bool:
    observed = read_schema_catalog(connection)
    if catalog is not None and observed != catalog:
        _fail("invalid_workflow_fixed_test_execution_witness_catalog")
    witness_objects = observed.containing("platform_fixed_test_execution_witness")
    objects = {row[1]: row for row in witness_objects if row[3] is not None}
    if not objects:
        marker = _parent_marker(connection)
        if isinstance(marker, int) and marker >= READER_VERSION:
            _fail("incomplete_workflow_fixed_test_execution_witness_schema")
        return False
    expected_parent = 23 if installing else 24
    if _parent_marker(connection) != expected_parent:
        _fail("unsupported_workflow_fixed_test_execution_witness_reader")
    expected_names = set(DDL) | set(INDEXES)
    implicit = {row[1] for row in witness_objects if row[3] is None}
    expected_implicit = {f"sqlite_autoindex_{WITNESS_TABLE}_1"}
    if (set(objects) != expected_names or implicit != expected_implicit
            or len(witness_objects) != len(expected_names) + len(expected_implicit)
            or any(row[0] != "index" or row[2] != WITNESS_TABLE
                   for row in witness_objects if row[3] is None)):
        _fail("incomplete_workflow_fixed_test_execution_witness_schema")
    for name, declaration in {**DDL, **INDEXES}.items():
        row = objects.get(name)
        kind = "table" if name in DDL else "index"
        parent = name if name in DDL else WITNESS_TABLE
        if row is None or row[0] != kind or row[2] != parent or _normalise(row[3]) != _normalise(declaration):
            _fail("invalid_workflow_fixed_test_execution_witness_schema")
    meta = _rows(connection, f"SELECT singleton,schema_version,minimum_reader_version FROM main.{META_TABLE} LIMIT 2")
    if len(meta) != 1 or tuple(meta[0]) != (1, SCHEMA_VERSION, READER_VERSION):
        _fail("unsupported_workflow_fixed_test_execution_witness_schema")
    columns = _rows(connection, f"PRAGMA main.table_xinfo({WITNESS_TABLE})")
    if tuple(row[1] for row in columns) != COLUMNS:
        _fail("invalid_workflow_fixed_test_execution_witness_schema")
    if WITNESS_INDEX not in {row[1] for row in _rows(connection, f"PRAGMA main.index_list({WITNESS_TABLE})")}:
        _fail("invalid_workflow_fixed_test_execution_witness_schema")
    triggers = _rows(connection, "SELECT name FROM main.sqlite_master WHERE type='trigger' AND tbl_name IN (?,?)",
                     (WITNESS_TABLE, META_TABLE))
    if triggers:
        _fail("invalid_workflow_fixed_test_execution_witness_schema")
    return True


def inspect_optional_schema(connection: sqlite3.Connection, *, _catalog: SchemaCatalog | None = None) -> bool:
    try:
        _guard(connection, transaction=not isinstance(connection, sqlite3.Connection), query_only=None)
        return _verify_catalog(connection, _catalog)
    except WorkflowFixedTestExecutionWitnessSchemaError:
        raise
    except (sqlite3.Error, TypeError, ValueError) as exc:
        raise WorkflowFixedTestExecutionWitnessSchemaError("workflow_fixed_test_execution_witness_schema_store") from exc


def inspect_optional_schema_in_writer(connection: sqlite3.Connection, *, _catalog: SchemaCatalog | None = None) -> bool:
    _guard(connection, query_only=0)
    return _verify_catalog(connection, _catalog)


def _projection(columns):
    """Bound every stored field inside SQLite before any Python decoding."""
    pieces = []
    for column in columns:
        if column == "witness_bytes":
            condition = f"typeof({column})='blob' AND length({column}) BETWEEN 1 AND {_MAX_BYTES}"
        elif column in {"witness_size", "observation_sequence"}:
            maximum = _MAX_BYTES if column == "witness_size" else 9007199254740991
            condition = f"typeof({column})='integer' AND {column} BETWEEN 1 AND {maximum}"
        else:
            maximum = 64 if column.endswith("digest") or column == "credential_fingerprint" else _MAX_TEXT
            condition = f"typeof({column})='text' AND length(CAST({column} AS BLOB)) BETWEEN 1 AND {maximum}"
        pieces.append(f"CASE WHEN {condition} THEN {column} ELSE NULL END AS {column}")
    return ",".join(pieces)


def _decode_row(values):
    row = dict(zip(COLUMNS, values))
    for column in COLUMNS:
        value = row[column]
        if column in {"witness_bytes", "witness_size", "observation_sequence"}:
            continue
        if type(value) is not str or not 1 <= len(value.encode("utf-8")) <= _MAX_TEXT or "\x00" in value:
            _fail("workflow_fixed_test_execution_witness_conflict")
        if (column.endswith("digest") or column == "credential_fingerprint") and not _SHA256.fullmatch(value):
            _fail("workflow_fixed_test_execution_witness_conflict")
    if (type(row["witness_bytes"]) is not bytes or not 1 <= len(row["witness_bytes"]) <= _MAX_BYTES
            or type(row["witness_size"]) is not int or row["witness_size"] != len(row["witness_bytes"])
            or type(row["observation_sequence"]) is not int
            or not 1 <= row["observation_sequence"] <= 9007199254740991
            or hashlib.sha256(row["witness_bytes"]).hexdigest() != row["witness_digest"]):
        _fail("workflow_fixed_test_execution_witness_conflict")
    return row


def _bounded_row(connection, command_id: str):
    rows = _rows(connection,
        "SELECT " + _projection(COLUMNS) + " FROM main." + WITNESS_TABLE +
        " WHERE command_id=? LIMIT 2", (command_id,))
    if len(rows) != 1:
        _fail("workflow_fixed_test_execution_witness_missing")
    return _decode_row(rows[0])


def _iter_witness_rows(connection):
    """Yield bounded witness rows using a rowid keyset, without a total cap."""
    last_rowid = None
    while True:
        page = _rows(connection,
            "SELECT rowid," + _projection(COLUMNS) + " FROM main." + WITNESS_TABLE
            + ("" if last_rowid is None else " WHERE rowid>?")
            + " ORDER BY rowid LIMIT 128", () if last_rowid is None else (last_rowid,))
        if not page:
            return
        for values in page:
            rowid, row = values[0], _decode_row(values[1:])
            if type(rowid) is not int or (last_rowid is not None and rowid <= last_rowid):
                _fail("workflow_fixed_test_execution_witness_conflict")
            last_rowid = rowid
            yield row
        if len(page) < 128:
            return


def read_execution_witness_in_writer(connection: sqlite3.Connection, *, command_id: str) -> dict[str, object]:
    """Read one bounded witness row from the caller's active transaction."""
    _guard(connection, query_only=0)
    if not _verify_catalog(connection):
        _fail("workflow_fixed_test_execution_witness_unavailable")
    if type(command_id) is not str or not command_id or len(command_id.encode("utf-8")) > _MAX_TEXT:
        _fail("workflow_fixed_test_execution_witness_invalid")
    return _bounded_row(connection, command_id)


def _related_row(connection, table, fields, command_id):
    """Bound related historical values before SQLite returns them to Python."""
    projections = []
    for name, (kind, maximum) in fields.items():
        if kind in {"text", "digest"}:
            condition = (f"typeof({name})='text' AND "
                         f"length(CAST({name} AS BLOB)) BETWEEN 1 AND {maximum}")
            if kind == "digest":
                condition += f" AND length({name})=64 AND {name} NOT GLOB '*[^0-9a-f]*'"
        elif kind == "blob":
            condition = f"typeof({name})='blob' AND length({name}) BETWEEN 1 AND {maximum}"
        elif kind == "real":
            condition = f"typeof({name})='real' AND {name} BETWEEN 0 AND {maximum}"
        else:
            condition = f"typeof({name})='integer' AND {name} BETWEEN 1 AND {maximum}"
        projections.append(f"CASE WHEN {condition} THEN {name} ELSE NULL END")
    rows = _rows(connection, "SELECT " + ",".join(projections) + f" FROM main.{table} "
                 "WHERE command_id=? LIMIT 2", (command_id,))
    if len(rows) != 1:
        _fail("workflow_fixed_test_execution_witness_reference_invalid")
    values = dict(zip(fields, rows[0]))
    for name, (kind, maximum) in fields.items():
        value = values[name]
        if kind in {"text", "digest"}:
            valid = (type(value) is str and 1 <= len(value.encode("utf-8")) <= maximum
                     and "\x00" not in value)
            if kind == "digest":
                valid = valid and _SHA256.fullmatch(value) is not None
        elif kind == "blob":
            valid = type(value) is bytes and 1 <= len(value) <= maximum
        elif kind == "real":
            valid = type(value) is float and math.isfinite(value) and 0 <= value <= maximum
        else:
            valid = type(value) is int and 1 <= value <= maximum
        if not valid:
            _fail("workflow_fixed_test_execution_witness_conflict")
    return values


def _validate_command_binding(command, context, receipt, public_key):
    """Check the signed original envelope even after restore removes its result."""
    from fleet_core.capability_execution import CAPABILITY_ARGUMENT, CapabilityExecutionContext
    from fleet_core.platform_command import args_hash, canonical_command_bytes, verify_command
    from fleet_core.workflow.dag_fixed_test_codec import DagFixedTestRequest, parse_dag_fixed_test_request
    from fleet_core.workflow.identity import canonical_json
    from .workflow_fixed_test_receipt import is_schema2_fixed_test

    expected = DagFixedTestRequest.from_context(context)
    if (not is_schema2_fixed_test(command) or len(public_key) != 32
            or not verify_command(command, public_key)
            or args_hash(command["arguments"]) != command["args_hash"]
            or (command["command_id"], command["owner_id"], command["target_node"],
                command["resource_id"], command["retry_class"], command["run_id"], command["grant_id"]) != (
                    expected.command_id, context.owner_id, context.node_id, context.workspace_id,
                    "manual_only", None, None)
            or hashlib.sha256(canonical_command_bytes(command)).hexdigest() != receipt.command_digest
            or command["args_hash"] != receipt.args_hash):
        _fail("workflow_fixed_test_execution_witness_command_conflict")
    payload = dict(command["arguments"])
    payload.pop(CAPABILITY_ARGUMENT, None)
    capability = CapabilityExecutionContext.from_command(command)
    if (parse_dag_fixed_test_request(canonical_json(payload)) != expected
            or capability.capability_id != "coding.test" or capability.adapter_id != "fixed-tests"
            or capability.binding.node_id != context.node_id
            or capability.binding.input_digest != context.dispatch_payload_hash
            or hashlib.sha256(capability.binding.snapshot).hexdigest() != context.binding_digest
            or hashlib.sha256(capability.snapshot).hexdigest() != receipt.capability_context_digest):
        _fail("workflow_fixed_test_execution_witness_command_conflict")


def _validate_restore_quarantine(connection, command, context):
    """A retained witness cannot turn arbitrary unknown work into valid history."""
    marker = '{"reason":"restored_backup_requires_reconciliation"}'
    command_state = _rows(connection,
        "SELECT 1 FROM main.platform_commands WHERE command_id=? AND status='unknown' "
        "AND typeof(result)='text' AND result=? AND lease_owner IS NULL AND lease_until IS NULL LIMIT 2",
        (command["command_id"], marker))
    frozen = _rows(connection,
        "SELECT 1 FROM main.workflow_schema_meta WHERE singleton=1 AND admission_mode='frozen' LIMIT 2")
    payload = json.dumps({"command_id": command["command_id"], "owner_id": context.owner_id,
                          "target_node": context.node_id}, sort_keys=True, separators=(",", ":"))
    outbox = _rows(connection,
        "SELECT CASE WHEN event_type='command_queued' AND typeof(payload)='text' AND payload=? "
        "AND state='quarantined' AND lease_owner IS NULL AND lease_until IS NULL THEN 1 ELSE 0 END "
        "FROM main.platform_command_outbox WHERE command_id=? LIMIT 2", (payload, command["command_id"]))
    scope = context.owner_id, context.workspace_id, context.workflow_id
    step_budget = _rows(connection,
        "SELECT 1 FROM main.workflow_budget_reservations WHERE owner_id=? AND workspace_id=? "
        "AND workflow_id=? AND step_key=? AND generation=? AND settlement='unknown' "
        "AND charged_tokens IS NULL AND charged_requests IS NULL LIMIT 2",
        (*scope, context.step_key, context.generation))
    root_budget = _rows(connection,
        "SELECT 1 FROM main.workflow_dag_root_reservations WHERE owner_id=? AND workspace_id=? "
        "AND workflow_id=? AND settlement='unknown' AND charged_tokens=0 AND charged_requests=0 LIMIT 2", scope)
    if any(rows != [(1,)] for rows in (command_state, frozen, outbox, step_budget, root_budget)):
        _fail("workflow_fixed_test_execution_witness_restore_state_invalid")


def _validate_witness_history(connection, row):
    from fleet_core.workflow.dag_fixed_test_receipt import parse_dag_fixed_test_journal_receipt
    from .workflow_fixed_test_receipt import (
        _command_row, _context, _validate, validate_execution_witness_binding,
        read_execution_witness_qualification_binding,
    )
    command_id = row["command_id"]
    journal = _related_row(connection, "platform_node_journal_receipts", {
        "receipt_snapshot": ("blob", 16384), "receipt_digest": ("digest", 64),
    }, command_id)
    provenance = _related_row(connection, "platform_command_receipt_provenance", {
        "owner_id": ("text", 128), "node_id": ("text", 128), "worker_id": ("text", 128),
        "credential_fingerprint": ("digest", 64), "received_at": ("real", 253402300799),
        "command_digest": ("digest", 64), "args_hash": ("digest", 64),
        "result_digest": ("digest", 64), "receipt_digest": ("digest", 64),
        "status": ("text", 32), "command_public_key": ("blob", 32),
    }, command_id)
    closure = _related_row(connection, "platform_fixed_test_closure_publications", {
        "source_receipt_digest": ("digest", 64), "closure_bytes": ("blob", 16384),
        "closure_digest": ("digest", 64), "closure_size": ("integer", 16384),
        "publication_state": ("text", 32),
    }, command_id)
    receipt = parse_dag_fixed_test_journal_receipt(journal["receipt_snapshot"])
    command = _command_row(connection, command_id)
    context = _context(connection, command)
    if ((row["owner_id"], row["workspace_id"]) != (context.owner_id, context.workspace_id)
            or provenance["owner_id"] != context.owner_id or provenance["node_id"] != context.node_id
            or provenance["receipt_digest"] != receipt.receipt_digest
            or row["receipt_digest"] != receipt.receipt_digest
            or journal["receipt_digest"] != receipt.receipt_digest
            or any(provenance[name] != getattr(receipt, name)
                   for name in ("command_digest", "args_hash", "result_digest"))
            or provenance["status"] != "succeeded" or receipt.journal_state != "succeeded"
            or row["credential_fingerprint"] != provenance["credential_fingerprint"]
            or provenance["received_at"] != command["updated_at"]
            or closure["source_receipt_digest"] != receipt.receipt_digest
            or closure["publication_state"] not in {"published", "unknown"}):
        _fail("workflow_fixed_test_execution_witness_receipt_conflict")
    _validate_command_binding(command, context, receipt, provenance["command_public_key"])
    result = None
    if command["status"] == "succeeded":
        result = command["result"]
        _validate(command, context, receipt, provenance["command_public_key"], "succeeded", result)
    elif command["status"] == "unknown":
        _validate_restore_quarantine(connection, command, context)
    else:
        _fail("workflow_fixed_test_execution_witness_terminal_conflict")
    witness = validate_execution_witness_binding(
        witness_bytes=row["witness_bytes"], witness_digest=row["witness_digest"],
        witness_size=row["witness_size"], receipt=receipt, context=context,
        result=result, closure_bytes=closure["closure_bytes"], closure_digest=closure["closure_digest"],
        closure_size=closure["closure_size"], credential_digest=row["credential_digest"],
    )
    if read_execution_witness_qualification_binding(
            connection, context=context, witness=witness,
            credential_fingerprint=provenance["credential_fingerprint"],
            registration_id=row["registration_id"], observation_sequence=row["observation_sequence"]) != (
                row["registration_id"], row["observation_sequence"]):
        _fail("workflow_fixed_test_execution_witness_qualification_conflict")


def validate_snapshot(connection: sqlite3.Connection) -> bool:
    """Page immutable evidence and its historical bindings; never grant authority."""
    from fleet_core.capability import CapabilityError
    from fleet_core.workflow.errors import WorkflowValidationError
    try:
        _guard(connection, query_only=None)
        if not _verify_catalog(connection):
            return False
        for row in _iter_witness_rows(connection):
            _validate_witness_history(connection, row)
        if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
            _fail("workflow_fixed_test_execution_witness_reference_invalid")
        return True
    except WorkflowFixedTestExecutionWitnessSchemaError:
        raise
    except (sqlite3.Error, WorkflowPersistenceError, WorkflowValidationError, CapabilityError,
            TypeError, ValueError, KeyError, AttributeError, RecursionError) as exc:
        raise WorkflowFixedTestExecutionWitnessSchemaError("workflow_fixed_test_execution_witness_conflict") from exc


def _install_in_writer(connection: sqlite3.Connection) -> None:
    _guard(connection, query_only=0)
    if _parent_marker(connection) != 23:
        _fail("workflow_fixed_test_execution_witness_predecessor_required")
    catalog = read_schema_catalog(connection)
    if set(DDL) & {row[1] for row in catalog.rows}:
        _fail("workflow_fixed_test_execution_witness_schema_already_present")
    try:
        for declaration in DDL.values():
            connection.execute(declaration)
        connection.execute(f"INSERT INTO {META_TABLE} VALUES(1,1,24)")
        for declaration in INDEXES.values():
            connection.execute(declaration)
        if not _verify_catalog(connection, installing=True):
            _fail("invalid_workflow_fixed_test_execution_witness_schema")
    except WorkflowFixedTestExecutionWitnessSchemaError:
        raise
    except (sqlite3.Error, TypeError, ValueError) as exc:
        raise WorkflowFixedTestExecutionWitnessSchemaError("workflow_fixed_test_execution_witness_install_failed") from exc


def migrate(repository, *, enabled=False, artifact_root=None, backup_root=None,
            fixed_test_command_public_key=None, fixed_test_source_command_public_key=None) -> bool:
    """Install reader-24 after an explicit gate and whole-pair backup."""
    if type(enabled) is not bool:
        _fail("invalid_fixed_test_execution_witness_migration_gate")
    from .platform_backup import BackupError, PlatformBackupService
    from .workflow_schema import WorkflowSchemaError, inspect_schema
    try:
        with closing(sqlite3.connect(repository.db_path.as_uri() + "?mode=ro", uri=True,
                                     timeout=10, isolation_level=None)) as reader:
            reader.row_factory = sqlite3.Row
            reader.execute("PRAGMA foreign_keys=ON")
            reader.execute("PRAGMA query_only=ON")
            reader.execute("BEGIN")
            metadata = inspect_schema(reader)
            present = _verify_catalog(reader)
        if not enabled or present:
            return False
        if metadata is None or metadata["minimum_reader_version"] != 23:
            _fail("workflow_fixed_test_execution_witness_predecessor_required")
        if artifact_root is None or backup_root is None:
            _fail("workflow_fixed_test_execution_witness_backup_required")
        with artifact_snapshot_barrier(Path(artifact_root)), closing(sqlite3.connect(
                repository.db_path.as_uri() + "?mode=rw", uri=True, timeout=10,
                isolation_level=None)) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("BEGIN IMMEDIATE")
            try:
                metadata = inspect_schema(connection)
                if metadata is None or metadata["minimum_reader_version"] != 23:
                    _fail("workflow_fixed_test_execution_witness_predecessor_required")
                if _verify_catalog(connection):
                    return False
                service = PlatformBackupService(
                    fixed_test_command_public_key=fixed_test_command_public_key,
                    fixed_test_source_command_public_key=fixed_test_source_command_public_key,
                )
                try:
                    saved = service._create_backup_under_barrier(repository.db_path, Path(artifact_root), Path(backup_root))
                    if service.inspect_backup(Path(backup_root)) != saved:
                        _fail("workflow_fixed_test_execution_witness_backup_failed")
                except (BackupError, OSError, sqlite3.Error, TypeError, ValueError) as exc:
                    raise WorkflowFixedTestExecutionWitnessSchemaError("workflow_fixed_test_execution_witness_backup_failed") from exc
                _install_in_writer(connection)
                changed = connection.execute(
                    "UPDATE main.workflow_schema_meta SET minimum_reader_version=24 "
                    "WHERE singleton=1 AND minimum_reader_version=23").rowcount
                if changed != 1:
                    _fail("workflow_fixed_test_execution_witness_reader_conflict")
                if not inspect_schema(connection) or not validate_snapshot(connection):
                    _fail("workflow_fixed_test_execution_witness_schema_unavailable")
                if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
                    _fail("workflow_fixed_test_execution_witness_reference_invalid")
                connection.commit()
            finally:
                if connection.in_transaction:
                    connection.rollback()
        return True
    except WorkflowFixedTestExecutionWitnessSchemaError:
        raise
    except (WorkflowSchemaError, sqlite3.Error, OSError, TypeError, ValueError) as exc:
        raise WorkflowFixedTestExecutionWitnessSchemaError("workflow_fixed_test_execution_witness_migration_failed") from exc


__all__ = [
    "COLUMNS", "DDL", "INDEXES", "META_TABLE", "READER_VERSION", "SCHEMA_VERSION",
    "WITNESS_TABLE", "WorkflowFixedTestExecutionWitnessSchemaError",
    "_install_in_writer", "inspect_optional_schema", "inspect_optional_schema_in_writer",
    "migrate", "read_execution_witness_in_writer", "validate_snapshot",
]
