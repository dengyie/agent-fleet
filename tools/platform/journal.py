"""Node-local durable command admission and terminal outcome journal."""
from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import threading
import time
from collections.abc import Iterator, Mapping
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path
from typing import Any, TypedDict

from fleet_core.platform_command import (
    CommandValidationError,
    canonical_command_bytes,
)
from fleet_core.platform_command import (
    args_hash as command_args_hash,
)
from fleet_core.workflow.dag_fixed_test_lineage import (
    DagFixedTestClosurePublicationLineage,
    DagFixedTestLineageError,
)
from fleet_core.workflow.dag_fixed_test_stopped import parse_dag_fixed_test_outcome_unbound
from fleet_core.workflow.dag_fixed_test_receipt import (
    DagFixedTestJournalReceipt,
    DagFixedTestJournalReceiptError,
    dag_fixed_test_association_digest,
    dag_fixed_test_outer_result,
    dag_fixed_test_result_digest,
)
from fleet_core.workflow.errors import WorkflowValidationError
from fleet_core.workflow.json import decode_snapshot

from .journal_execution_lock import (
    JournalExecutionFenceError,
    JournalExecutionIdentity,
    bind_journal_identity_anchor,
    capture_journal_identity,
    journal_execution_fence,
    verify_journal_identity_anchor,
)


class JournalRecord(TypedDict):
    command_id: str
    state: str
    result: dict[str, Any] | None
    updated_at: float
    receipt_pending: bool
    worker_id: str | None


class JournalAdmission(JournalRecord):
    claimed: bool


class JournalError(RuntimeError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


# SQLite's stable primary result codes; sqlite3 exposes these names only from
# Python 3.11, while the journal also supports Python 3.10.
_SQLITE_CONTENTION_CODES = frozenset({5, 6})  # SQLITE_BUSY, SQLITE_LOCKED
_SQLITE_CONTENTION_MESSAGES = frozenset({
    "database is locked",
    "database table is locked",
    "database schema is locked",
})


def _enable_wal(conn: sqlite3.Connection) -> None:
    # Simultaneous bootstrap can make journal_mode return SQLITE_BUSY without
    # invoking SQLite's busy handler. Retry only that bounded startup race;
    # corruption, I/O and other failures must retain their original failure.
    for attempt in range(6):
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            return
        except sqlite3.OperationalError as exc:
            code = getattr(exc, "sqlite_errorcode", None)
            retryable = (code & 0xff in _SQLITE_CONTENTION_CODES if code is not None
                         else str(exc).strip().casefold() in _SQLITE_CONTENTION_MESSAGES)
            if not retryable or attempt == 5:
                raise
            time.sleep(0.01 * 2 ** attempt)


class _FixedTestFirstClaim:
    """Opaque, process-local capability issued by a schema-2 first claim.

    The signed command and its durable association remain the source of truth;
    this object only proves that the current ``NodeJournal`` transaction
    inserted the row.  Identity is deliberately checked by object identity,
    so copying or reconstructing a claim cannot authorize a provider call.
    """

    __slots__ = (
        "_consumed",
        "_journal",
        "_revoked",
        "_witness_producer",
        "args_hash",
        "command_digest",
        "command_id",
    )

    def __init__(self, journal, command_id: str, command_digest: str, args_hash: str):
        self._journal = journal
        self.command_id = command_id
        self.command_digest = command_digest
        self.args_hash = args_hash
        self._consumed = False
        self._revoked = False
        self._witness_producer = None

    def consume(self, command: Mapping[str, Any]) -> None:
        _consume_fixed_test_first_claim(self, command)


def _consume_fixed_test_first_claim(claim: object, command: Mapping[str, Any], *,
                                    expected_journal=None,
                                    execution_fence_held: bool = False) -> None:
    """Check both internal authority types before entering journal code."""
    if type(claim) is not _FixedTestFirstClaim or type(claim._journal) is not NodeJournal:
        raise JournalError("journal_fixed_test_claim_unavailable")
    journal = claim._journal
    if expected_journal is not None and journal is not expected_journal:
        raise JournalError("journal_fixed_test_claim_unavailable")
    if execution_fence_held:
        NodeJournal._consume_fixed_test_claim(journal, claim, command)
        return
    try:
        with journal.fixed_test_execution_fence(claim.command_id):
            NodeJournal._consume_fixed_test_claim(journal, claim, command)
    except JournalExecutionFenceError as exc:
        raise JournalError(exc.code) from exc


def _is_dag_command(command: Mapping[str, Any]) -> bool:
    arguments = command.get("arguments")
    if command.get("action") != "tool.workflow.test" or not isinstance(arguments, Mapping):
        return False
    marker = ("protocol" in arguments or "context_digest" in arguments
              or "qualification_digest" in arguments
              or ("schema_version" in arguments and (
                  type(arguments["schema_version"]) is not int
                  or arguments["schema_version"] != 1)))
    return command.get("run_id") is None or marker


def _dag_binding(command: Mapping[str, Any], *, binding: tuple[str, str], now: float,
                 require_live: bool = True) -> dict[str, Any] | None:
    """Validate and extract schema-2 identity facts without granting authority."""
    arguments = command.get("arguments")
    if not isinstance(arguments, Mapping):
        if command.get("action") == "tool.workflow.test":
            raise JournalError("journal_command_invalid")
        return None
    remote_test = command.get("action") == "tool.workflow.test"
    dag_marker = (
        "protocol" in arguments
        or ("schema_version" in arguments and
            (type(arguments["schema_version"]) is not int or arguments["schema_version"] != 1))
        or "context_digest" in arguments
        or "qualification_digest" in arguments
    )
    dag_candidate = (
        remote_test and (command.get("run_id") is None or dag_marker)
    ) or (
        not remote_test and (
            arguments.get("protocol") == "dag-fixed-test"
            or "context_digest" in arguments
            or "qualification_digest" in arguments
        )
    )
    if not dag_candidate:
        return None
    try:
        from fleet_core.capability import CapabilityError
        from fleet_core.capability_execution import (
            CAPABILITY_ARGUMENT,
            CapabilityExecutionContext,
        )
        from fleet_core.workflow.dag_fixed_test_codec import (
            parse_dag_fixed_test_request,
        )
        from fleet_core.workflow.errors import WorkflowValidationError
        from fleet_core.workflow.identity import canonical_json
        from platform_schema import validate_id

        # Bound the complete signed arguments before copying or canonicalizing.
        canonical_json(arguments)
        if len(canonical_command_bytes(command)) > 65536:
            raise ValueError("DAG command too large")
        if CAPABILITY_ARGUMENT not in arguments:
            raise ValueError("missing capability context")
        payload = dict(arguments)
        payload.pop(CAPABILITY_ARGUMENT)
        request_raw = canonical_json(payload)
        request = parse_dag_fixed_test_request(request_raw)
        context = CapabilityExecutionContext.from_command(command)
        target = command.get("target_node")
        expiry = command.get("expires_at")
        if type(now) not in (int, float) or not math.isfinite(now):
            raise ValueError("invalid current time")
        current = float(now)
        if (type(expiry) not in (int, float) or not math.isfinite(expiry)
                or not 0 < expiry <= 253402300799 or not math.isfinite(current)
                or not 0 <= current <= 253402300799 or (require_live and expiry <= current)):
            raise ValueError("invalid expiry")
        if (command.get("action"), command.get("retry_class"), command.get("run_id"),
                command.get("grant_id"), target, context.capability_id, context.binding.node_id,
                context.adapter_id, request.node_id, command.get("command_id"), request.payload_hash,
                request.binding_digest, command.get("args_hash")) != (
                "tool.workflow.test", "manual_only", None, None, target, "coding.test", target,
                "fixed-tests", target, request.command_id, context.binding.input_digest,
                hashlib.sha256(context.binding.snapshot).hexdigest(), binding[1]):
            raise ValueError("DAG command binding conflict")
        validate_id(command.get("resource_id"), "resource_id")
        return {
            "command_digest": binding[0],
            "args_hash": binding[1],
            "context_digest": request.context_digest,
            "capability_context_digest": hashlib.sha256(context.snapshot).hexdigest(),
            "binding_digest": request.binding_digest,
            "node_id": request.node_id,
            "node_boot_id": request.node_boot_id,
            "physical_resource_key": request.physical_resource_key,
            "qualification_digest": request.qualification_digest,
            "workflow_id": request.workflow_id,
            "step_key": request.step_key,
            "generation": request.generation,
            "dispatch_token": request.dispatch_token,
            "request_digest": hashlib.sha256(request_raw).hexdigest(),
        }
    except JournalError:
        raise
    except (CapabilityError, WorkflowValidationError, TypeError, ValueError, KeyError,
            UnicodeError, OverflowError, AttributeError) as exc:
        raise JournalError("journal_command_invalid") from exc


def _dag_binding_values(binding: tuple[str, str], value: Mapping[str, Any]) -> tuple[Any, ...]:
    return (binding[0], binding[1], value["context_digest"], value["capability_context_digest"],
            value["binding_digest"], value["node_id"], value["node_boot_id"],
            value["physical_resource_key"], value["qualification_digest"], value["workflow_id"],
            value["step_key"], value["generation"], value["dispatch_token"], value["request_digest"])


def _insert_dag_binding(conn: sqlite3.Connection, command_id: str,
                        value: Mapping[str, Any], *, now: float) -> None:
    conn.execute(
        "INSERT INTO command_dag_bindings(command_id,command_digest,args_hash,context_digest,"
        "capability_context_digest,binding_digest,node_id,node_boot_id,physical_resource_key,"
        "qualification_digest,workflow_id,step_key,generation,dispatch_token,request_digest,created_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (command_id, *_dag_binding_values((value["command_digest"], value["args_hash"]), value), now),
    )


_COLUMNS = (
    "command_id,state,result,updated_at,receipt_pending,worker_id,command_digest,args_hash,"
    "dag_binding_version,dag_binding_type,dag_binding_digest"
)
_DAG_BINDING_VERSION = 1
_DAG_BINDING_TYPE = "dag-fixed-test"


def _dag_association_digest(command_id: str, value: Mapping[str, Any]) -> str:
    """Digest the durable DAG association, including its version and type.

    The digest is stored on the primary journal row so a missing or damaged
    side row cannot make a terminal DAG command look like an ordinary legacy
    row.  It is an integrity check for accidental/cross-table corruption; the
    side row remains the source of the individual association fields.
    """
    try:
        return dag_fixed_test_association_digest({
            "version": _DAG_BINDING_VERSION,
            "type": _DAG_BINDING_TYPE,
            "command_id": command_id,
            **{key: value[key] for key in (
                "command_digest", "args_hash", "context_digest",
                "capability_context_digest", "binding_digest", "node_id",
                "node_boot_id", "physical_resource_key", "qualification_digest",
                "workflow_id", "step_key", "generation", "dispatch_token",
                "request_digest",
            )},
        })
    except DagFixedTestJournalReceiptError as exc:
        raise JournalError("journal_command_binding_corrupt") from exc


_FIXED_TEST_WITNESS_DDL = (
    "CREATE TABLE fixed_test_execution_witness ("
    "command_id TEXT PRIMARY KEY REFERENCES command_journal(command_id) ON DELETE RESTRICT,"
    "witness_digest TEXT NOT NULL CHECK(length(witness_digest)=64),"
    "witness_payload BLOB NOT NULL CHECK(typeof(witness_payload)='blob' AND length(witness_payload) BETWEEN 1 AND 24576),"
    "witness_size INTEGER NOT NULL CHECK(witness_size BETWEEN 1 AND 24576),"
    "receipt_digest TEXT NOT NULL CHECK(length(receipt_digest)=64))"
)
_FIXED_TEST_CLOSURE_RECEIPT_DDL = (
    "CREATE TABLE fixed_test_closure_receipt ("
    "command_id TEXT PRIMARY KEY REFERENCES command_journal(command_id) ON DELETE RESTRICT,"
    "closure_digest TEXT NOT NULL CHECK(length(closure_digest)=64),"
    "closure_payload BLOB NOT NULL CHECK(typeof(closure_payload)='blob' AND length(closure_payload) BETWEEN 1 AND 16384),"
    "closure_size INTEGER NOT NULL CHECK(closure_size BETWEEN 1 AND 16384),"
    "source_receipt_digest TEXT NOT NULL CHECK(length(source_receipt_digest)=64),"
    "lineage_digest TEXT NOT NULL CHECK(length(lineage_digest)=64),"
    "publication_state TEXT NOT NULL CHECK(publication_state='published'))"
)


class NodeJournal:
    """Only the transaction that inserts a command may dispatch it.

    A running row observed on redelivery is indeterminate. DAG recovery defers
    while its execution fence is busy or unavailable. Otherwise it records
    unknown without dispatch; a late executor cannot overwrite terminal history.
    """

    def __init__(self, path: Path) -> None:
        self.path = Path(path).expanduser()
        self._claim_lock = threading.RLock()
        self._active_fixed_claims: dict[str, _FixedTestFirstClaim] = {}
        self._execution_identity: JournalExecutionIdentity | None = None
        self._execution_fence_local = threading.local()

    def _fence_is_held(self, command_id: str) -> bool:
        active = getattr(self._execution_fence_local, "commands", frozenset())
        return command_id in active

    @staticmethod
    def _validate_fixed_test_success_result(
        command_id: str,
        result: object,
        association: Mapping[str, object],
        lineage: DagFixedTestClosurePublicationLineage | None = None,
    ):
        """Validate a replayable success against durable command identity.

        Terminal reads must validate the nested schema-2 report and proof,
        then bind both to the immutable journal association.  If publication
        lineage exists, its artifact identity is an additional independent
        closure binding.
        """
        try:
            if (type(result) is not dict or set(result) != {"command_id", "state", "result"}
                    or result.get("command_id") != command_id
                    or result.get("state") != "succeeded"
                    or type(result.get("result")) is not dict):
                raise JournalError("journal_fixed_test_result_invalid")
            inner = result["result"]
            parsed = parse_dag_fixed_test_outcome_unbound(
                json.dumps(inner, sort_keys=True, separators=(",", ":"),
                           ensure_ascii=True, allow_nan=False).encode("utf-8")
            )
        except JournalError:
            raise
        except (WorkflowValidationError, TypeError, ValueError, UnicodeError,
                KeyError, AttributeError) as exc:
            raise JournalError("journal_fixed_test_result_invalid") from exc
        proof = parsed.terminal_proof
        if (
            parsed.command_id, parsed.context_digest, parsed.workflow_id,
            parsed.step_key, parsed.generation, parsed.dispatch_token,
            parsed.binding_digest, parsed.node_id, parsed.node_boot_id,
            parsed.physical_resource_key, parsed.qualification_digest,
            proof.command_digest, proof.args_hash,
        ) != (
            command_id, association["context_digest"], association["workflow_id"],
            association["step_key"], association["generation"], association["dispatch_token"],
            association["binding_digest"], association["node_id"], association["node_boot_id"],
            association["physical_resource_key"], association["qualification_digest"],
            association["command_digest"], association["args_hash"],
        ):
            raise JournalError("journal_fixed_test_result_binding_conflict")
        if lineage is not None:
            if (lineage.publication_state != "published"
                    or lineage.command_id != command_id
                    or lineage.context_digest != association["context_digest"]
                    or lineage.binding_digest != association["binding_digest"]
                    or lineage.node_id != association["node_id"]
                    or lineage.node_boot_id != association["node_boot_id"]
                    or lineage.physical_resource_key != association["physical_resource_key"]
                    or lineage.qualification_digest != association["qualification_digest"]
                    or lineage.command_digest != association["command_digest"]
                    or lineage.args_hash != association["args_hash"]
                    or parsed.execution_result_digest != lineage.execution_result_digest
                    or len(proof.closure_evidence) != 1
                    or (proof.closure_evidence[0].artifact_id,
                        proof.closure_evidence[0].sha256,
                        proof.closure_evidence[0].size) != (
                            lineage.artifact_id, lineage.artifact_digest, lineage.artifact_size)):
                raise JournalError("journal_fixed_test_lineage_result_conflict")
        return parsed

    @staticmethod
    def _inspect_execution_identity(conn: sqlite3.Connection) -> JournalExecutionIdentity | None:
        """Read only the exact bounded identity schema this version creates."""
        table = conn.execute(
            "SELECT CASE WHEN typeof(sql)='text' AND length(sql)<=8192 THEN sql ELSE NULL END "
            "FROM sqlite_master WHERE type='table' AND name='journal_execution_identity' LIMIT 1"
        ).fetchone()
        if table is None or not isinstance(table[0], str) or len(table[0]) > 8192:
            return None
        expected_sql = (
            "CREATE TABLE journal_execution_identity (singleton INTEGER NOT NULL PRIMARY KEY "
            "CHECK(singleton=1), canonical_path TEXT NOT NULL, parent_device INTEGER NOT NULL, "
            "parent_inode INTEGER NOT NULL, device INTEGER NOT NULL, inode INTEGER NOT NULL)"
        )
        if "".join(table[0].lower().split()) != "".join(expected_sql.lower().split()):
            return None
        columns = conn.execute("PRAGMA table_info(journal_execution_identity)").fetchmany(7)
        expected_columns = [
            ("singleton", "INTEGER", 1, 1),
            ("canonical_path", "TEXT", 1, 0),
            ("parent_device", "INTEGER", 1, 0),
            ("parent_inode", "INTEGER", 1, 0),
            ("device", "INTEGER", 1, 0),
            ("inode", "INTEGER", 1, 0),
        ]
        observed_columns = [(row[1], str(row[2]).upper(), row[3], row[5]) for row in columns]
        if observed_columns != expected_columns:
            return None
        extras = conn.execute(
            "SELECT type,name FROM sqlite_master WHERE tbl_name='journal_execution_identity' "
            "AND type IN ('index','trigger') LIMIT 2"
        ).fetchall()
        if any(kind == "trigger" or (kind == "index" and name != "sqlite_autoindex_journal_execution_identity_1")
               for kind, name in extras):
            return None
        rows = conn.execute(
            "SELECT singleton,canonical_path,parent_device,parent_inode,device,inode "
            "FROM journal_execution_identity LIMIT 2"
        ).fetchall()
        if len(rows) != 1:
            return None
        row = tuple(rows[0])
        if (type(row[0]) is not int or row[0] != 1 or not isinstance(row[1], str)
                or not row[1] or len(row[1]) > 4096
                or any(type(value) is not int or value < 0 for value in row[2:])):
            return None
        return JournalExecutionIdentity(row[1], row[2], row[3], row[4], row[5])

    @staticmethod
    def _inspect_fixed_test_lineage_schema(conn: sqlite3.Connection) -> bool:
        """Accept only the exact additive lineage schema this version owns."""
        table = conn.execute(
            "SELECT CASE WHEN typeof(sql)='text' AND length(sql)<=8192 THEN sql ELSE NULL END "
            "FROM sqlite_master WHERE type='table' AND name='fixed_test_closure_lineage' LIMIT 1"
        ).fetchone()
        if table is None or not isinstance(table[0], str):
            return False
        expected_sql = (
            "CREATE TABLE fixed_test_closure_lineage ("
            "command_id TEXT PRIMARY KEY REFERENCES command_journal(command_id) ON DELETE RESTRICT,"
            "lineage_digest TEXT NOT NULL CHECK(length(lineage_digest)=64),"
            "lineage_payload TEXT NOT NULL CHECK(length(CAST(lineage_payload AS BLOB)) BETWEEN 1 AND 16384),"
            "publication_state TEXT NOT NULL CHECK(publication_state IN ('published','unknown')),"
            "created_at REAL NOT NULL)"
        )
        if "".join(table[0].lower().split()) != "".join(expected_sql.lower().split()):
            return False
        columns = conn.execute("PRAGMA table_info(fixed_test_closure_lineage)").fetchmany(8)
        expected_columns = [
            # SQLite does not report NOT NULL for a non-``INTEGER`` primary
            # key unless it is written explicitly in the DDL.  This table was
            # introduced with the compact primary-key form, so keep the exact
            # installed schema check aligned with that durable definition.
            ("command_id", "TEXT", 0, 1),
            ("lineage_digest", "TEXT", 1, 0),
            ("lineage_payload", "TEXT", 1, 0),
            ("publication_state", "TEXT", 1, 0),
            ("created_at", "REAL", 1, 0),
        ]
        observed = [(row[1], str(row[2]).upper(), row[3], row[5]) for row in columns]
        if observed != expected_columns:
            return False
        extras = conn.execute(
            "SELECT type,name FROM sqlite_master WHERE tbl_name='fixed_test_closure_lineage' "
            "AND type IN ('index','trigger') LIMIT 8"
        ).fetchall()
        return not any(
            kind == "trigger"
            or (kind == "index" and name != "sqlite_autoindex_fixed_test_closure_lineage_1")
            for kind, name in extras
        )

    @staticmethod
    def _inspect_fixed_test_witness_schema(conn: sqlite3.Connection) -> bool:
        row = conn.execute(
            "SELECT CASE WHEN typeof(sql)='text' AND length(sql)<=4096 THEN sql ELSE NULL END "
            "FROM sqlite_master WHERE type='table' AND name='fixed_test_execution_witness'"
        ).fetchone()
        if (row is None or type(row[0]) is not str or len(row[0]) > 4096
                or "".join(row[0].lower().split()) != "".join(_FIXED_TEST_WITNESS_DDL.lower().split())):
            return False
        extras = conn.execute(
            "SELECT type,name FROM sqlite_master WHERE tbl_name='fixed_test_execution_witness' "
            "AND type IN ('index','trigger')"
        ).fetchall()
        return all(kind == "index" and name == "sqlite_autoindex_fixed_test_execution_witness_1"
                   for kind, name in extras)

    @staticmethod
    def _inspect_fixed_test_closure_receipt_schema(conn: sqlite3.Connection) -> bool:
        row = conn.execute(
            "SELECT CASE WHEN typeof(sql)='text' AND length(sql)<=4096 THEN sql ELSE NULL END "
            "FROM sqlite_master WHERE type='table' AND name='fixed_test_closure_receipt'"
        ).fetchone()
        if (row is None or type(row[0]) is not str
                or "".join(row[0].lower().split()) != "".join(_FIXED_TEST_CLOSURE_RECEIPT_DDL.lower().split())):
            return False
        extras = conn.execute(
            "SELECT type,name FROM sqlite_master WHERE tbl_name='fixed_test_closure_receipt' "
            "AND type IN ('index','trigger') LIMIT 2"
        ).fetchall()
        return all(kind == "index" and name == "sqlite_autoindex_fixed_test_closure_receipt_1"
                   for kind, name in extras)

    @staticmethod
    def _validate_fixed_test_closure_bytes(raw, parsed, lineage):
        from fleet_core.workflow.dag_fixed_test_closure import validate_authority_issued_closure_against_terminal_proof
        from fleet_core.workflow.dag_fixed_test_closure_codec import parse_dag_fixed_test_authority_issued_closure_bytes

        issued = parse_dag_fixed_test_authority_issued_closure_bytes(raw)
        if (lineage is None or lineage.publication_state != "published"
                or issued.canonical_bytes != raw
                or (hashlib.sha256(raw).hexdigest(), len(raw)) != (lineage.artifact_digest, lineage.artifact_size)
                or lineage.artifact_id != "dag-fixed-test-closure-" + lineage.artifact_digest):
            raise JournalError("journal_fixed_test_closure_binding_conflict")
        validate_authority_issued_closure_against_terminal_proof(issued, parsed.terminal_proof)

    def _retain_fixed_test_witness_producer(self, claim, producer) -> None:
        from tools.platform.workflow_fixed_test_execution_witness import RetainedFixedTestExecutionWitnessProducer

        with self._claim_lock:
            if (type(claim) is not _FixedTestFirstClaim or claim._journal is not self
                    or not claim._consumed or claim._revoked or claim._witness_producer is not None
                    or self._active_fixed_claims.get(claim.command_id) is not claim
                    or not self._fence_is_held(claim.command_id)
                    or type(producer) is not RetainedFixedTestExecutionWitnessProducer
                    or producer._claim is not claim or producer._journal is not self
                    or producer._binding.phase != "prepared" or producer._started):
                raise JournalError("journal_fixed_test_witness_authority_unavailable")
            claim._witness_producer = producer

    @staticmethod
    def _fixed_test_receipt_value(row, side, result):
        return DagFixedTestJournalReceipt(
            version=row["dag_binding_version"], type=row["dag_binding_type"],
            command_id=row["command_id"], **dict(side),
            association_digest=row["dag_binding_digest"], journal_state=row["state"],
            result_digest=dag_fixed_test_result_digest(result),
        )

    @staticmethod
    def _validate_fixed_test_witness(witness, receipt, parsed, lineage) -> None:
        identity = witness.identity
        names = ("command_id", "command_digest", "args_hash", "context_digest", "dispatch_token",
                 "node_id", "node_boot_id", "physical_resource_key", "qualification_digest")
        if (any(getattr(identity, name) != getattr(receipt, name) for name in names)
                or lineage is None or lineage.publication_state != "published"
                or identity.execution_result_digest != parsed.execution_result_digest
                or identity.source_receipt_digest != lineage.source_receipt_digest
                or (identity.closure_digest, identity.closure_size) != (lineage.artifact_digest, lineage.artifact_size)):
            raise JournalError("journal_fixed_test_witness_binding_conflict")

    def _read_fixed_test_execution_witness(self, conn, command_id):
        """Read and bind terminal witness evidence in the caller's snapshot."""
        from fleet_core.workflow.dag_fixed_test_execution_witness import parse_dag_fixed_test_execution_witness

        if (not self._inspect_fixed_test_witness_schema(conn)
                or not self._inspect_fixed_test_lineage_schema(conn)):
            raise JournalError("journal_fixed_test_witness_schema_unavailable")
        stored = conn.execute(
            "SELECT witness_digest,CASE WHEN typeof(witness_payload)='blob' AND "
            "length(witness_payload) BETWEEN 1 AND 24576 THEN witness_payload ELSE NULL END AS witness_payload,"
            "witness_size,receipt_digest FROM fixed_test_execution_witness WHERE command_id=?",
            (command_id,),
        ).fetchone()
        if stored is None:
            return None
        row = conn.execute(
            "SELECT command_id,state,CASE WHEN typeof(result)='text' AND "
            "length(CAST(result AS BLOB)) BETWEEN 1 AND 65536 THEN result ELSE NULL END AS result,"
            "updated_at,receipt_pending,worker_id,command_digest,args_hash,"
            "dag_binding_version,dag_binding_type,dag_binding_digest "
            "FROM command_journal WHERE command_id=?", (command_id,),
        ).fetchone()
        if row is None or row["state"] != "succeeded":
            raise JournalError("journal_fixed_test_witness_terminal_unavailable")
        self._validate_row_association(conn, row)
        side = conn.execute(
            "SELECT command_digest,args_hash,context_digest,capability_context_digest,"
            "binding_digest,node_id,node_boot_id,physical_resource_key,qualification_digest,"
            "workflow_id,step_key,generation,dispatch_token,request_digest "
            "FROM command_dag_bindings WHERE command_id=?", (command_id,),
        ).fetchone()
        lineage_row = conn.execute(
            "SELECT lineage_digest,CASE WHEN typeof(lineage_payload)='text' AND "
            "length(CAST(lineage_payload AS BLOB)) BETWEEN 1 AND 16384 "
            "THEN lineage_payload ELSE NULL END AS lineage_payload,publication_state "
            "FROM fixed_test_closure_lineage WHERE command_id=?",
            (command_id,),
        ).fetchone()
        if side is None or lineage_row is None:
            raise JournalError("journal_fixed_test_witness_binding_unavailable")
        lineage = DagFixedTestClosurePublicationLineage.parse(lineage_row["lineage_payload"].encode("utf-8"))
        if (lineage.lineage_digest != lineage_row["lineage_digest"]
                or lineage.publication_state != lineage_row["publication_state"]):
            raise JournalError("journal_fixed_test_witness_binding_conflict")
        self._validate_lineage_binding(lineage, row, side)
        result = decode_snapshot(row["result"].encode("utf-8"))
        parsed = self._validate_fixed_test_success_result(command_id, result, dict(side), lineage)
        receipt = self._fixed_test_receipt_value(row, side, result)
        raw = stored["witness_payload"]
        witness = parse_dag_fixed_test_execution_witness(raw)
        self._validate_fixed_test_witness(witness, receipt, parsed, lineage)
        if (stored["witness_digest"] != witness.witness_digest or stored["witness_size"] != len(raw)
                or stored["receipt_digest"] != receipt.receipt_digest):
            raise JournalError("journal_fixed_test_witness_binding_conflict")
        return {"witness_bytes": raw, "witness_digest": witness.witness_digest,
                "witness_size": len(raw), "receipt_digest": receipt.receipt_digest}, receipt, parsed, lineage

    def fixed_test_execution_witness(self, command_id: str) -> dict[str, object] | None:
        """Read only original atomic terminal evidence; legacy rows stay absent."""
        if type(command_id) is not str or not command_id or len(command_id) > 128:
            raise JournalError("journal_command_invalid")
        try:
            with self._transaction() as conn:
                evidence = self._read_fixed_test_execution_witness(conn, command_id)
                return None if evidence is None else evidence[0]
        except JournalError:
            raise
        except (WorkflowValidationError, ValueError, TypeError, AttributeError, KeyError, sqlite3.Error) as exc:
            raise JournalError("journal_fixed_test_witness_unavailable") from exc

    def fixed_test_receipt_evidence(self, command_id: str) -> dict[str, object] | None:
        """Read the original receipt, witness and closure in one stable snapshot.

        Only the live terminal transaction can populate the closure outbox.
        Missing evidence stays absent across additive migration; this accessor
        neither reconstructs a provider nor retries publication or execution.
        """
        if type(command_id) is not str or not command_id or len(command_id) > 128:
            raise JournalError("journal_command_invalid")
        try:
            with self._transaction() as conn:
                if not self._inspect_fixed_test_closure_receipt_schema(conn):
                    raise JournalError("journal_fixed_test_closure_receipt_schema_unavailable")
                evidence = self._read_fixed_test_execution_witness(conn, command_id)
                if evidence is None:
                    return None
                witness, receipt, parsed, lineage = evidence
                stored = conn.execute(
                    "SELECT closure_digest,CASE WHEN typeof(closure_payload)='blob' AND "
                    "length(closure_payload) BETWEEN 1 AND 16384 THEN closure_payload ELSE NULL END AS closure_payload,"
                    "closure_size,source_receipt_digest,lineage_digest,publication_state "
                    "FROM fixed_test_closure_receipt WHERE command_id=?", (command_id,),
                ).fetchone()
                if stored is None:
                    return None
                raw = stored["closure_payload"]
                self._validate_fixed_test_closure_bytes(raw, parsed, lineage)
                if (stored["closure_digest"], stored["closure_size"], stored["source_receipt_digest"],
                        stored["lineage_digest"], stored["publication_state"]) != (
                        lineage.artifact_digest, len(raw), receipt.receipt_digest,
                        lineage.lineage_digest, "published"):
                    raise JournalError("journal_fixed_test_closure_binding_conflict")
                return {
                    "journal_receipt": receipt.payload(),
                    "execution_witness": {name: witness[name] for name in (
                        "witness_bytes", "witness_digest", "witness_size")},
                    "closure_publication": {
                        "closure_bytes": raw, "closure_digest": lineage.artifact_digest,
                        "closure_size": len(raw), "source_receipt_digest": receipt.receipt_digest,
                        "publication_state": "published",
                    },
                }
        except JournalError:
            raise
        except (WorkflowValidationError, ValueError, TypeError, AttributeError, KeyError, sqlite3.Error) as exc:
            raise JournalError("journal_fixed_test_receipt_evidence_unavailable") from exc

    def _load_execution_identity(self) -> JournalExecutionIdentity | None:
        try:
            with self._transaction() as conn:
                stored = self._inspect_execution_identity(conn)
            if stored is None:
                return None
            current = capture_journal_identity(self.path)
            return current if (current.values() == stored.values()
                               and verify_journal_identity_anchor(current)) else None
        except (JournalError, JournalExecutionFenceError, OSError):
            return None

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.path), timeout=10, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def _consume_fixed_test_claim(self, claim: _FixedTestFirstClaim,
                                  command: Mapping[str, Any]) -> None:
        with self._claim_lock:
            if (type(claim) is not _FixedTestFirstClaim or claim._journal is not self
                    or claim._consumed or claim._revoked
                    or self._active_fixed_claims.get(claim.command_id) is not claim):
                raise JournalError("journal_fixed_test_claim_unavailable")
            try:
                raw = canonical_command_bytes(command)
                digest = hashlib.sha256(raw).hexdigest()
                supplied = command.get("args_hash")
                actual = command_args_hash(command.get("arguments"))
            except (CommandValidationError, TypeError, ValueError) as exc:
                raise JournalError("journal_fixed_test_claim_unavailable") from exc
            if (command.get("command_id") != claim.command_id
                    or digest != claim.command_digest or supplied != claim.args_hash
                    or actual != claim.args_hash):
                raise JournalError("journal_fixed_test_claim_unavailable")
            # Claim consumption takes the same SQLite writer lock as recovery
            # and finish.  This linearizes the durable running-state check
            # across separate NodeJournal instances/processes while keeping
            # provider I/O entirely outside the transaction.
            with self._transaction(write=True) as conn:
                identity = self._execution_identity
                if (identity is None or self._inspect_execution_identity(conn) != identity
                        or capture_journal_identity(self.path) != identity):
                    raise JournalError("journal_fixed_test_claim_unavailable")
                row = conn.execute(
                    f"SELECT {_COLUMNS} FROM command_journal WHERE command_id=? LIMIT 1",
                    (claim.command_id,),
                ).fetchone()
                if row is None or row["state"] != "running":
                    raise JournalError("journal_fixed_test_claim_unavailable")
                self._validate_row_association(conn, row)
                if (row["command_digest"], row["args_hash"]) != (claim.command_digest, claim.args_hash):
                    raise JournalError("journal_fixed_test_claim_unavailable")
            claim._consumed = True

    def _finish_fixed_test_result(self, claim: object, state: str,
                                  result: dict[str, Any], *, now: float,
                                  worker_id: str | None = None) -> JournalRecord:
        """Durably hand off a verified fixed-test result while its fence is held.

        The provider-return to the outer NodeClient ``finish`` call is a crash
        window.  This private handoff is reachable only through the opaque
        claim minted by this journal and only on the thread that currently
        owns the command's execution fence.  Recovery in another process can
        therefore observe the terminal result instead of converting it to
        ``unknown`` before the outer response is assembled.
        """
        if state not in {"succeeded", "failed", "unknown"}:
            raise JournalError("journal_terminal_state_invalid")
        with self._claim_lock:
            if (type(claim) is not _FixedTestFirstClaim or claim._journal is not self
                    or not claim._consumed or claim._revoked
                    or self._active_fixed_claims.get(claim.command_id) is not claim
                    or not self._fence_is_held(claim.command_id)):
                raise JournalError("journal_fixed_test_result_handoff_unavailable")
            with self._transaction(write=True) as conn:
                identity = self._execution_identity
                if (identity is None or self._inspect_execution_identity(conn) != identity
                        or capture_journal_identity(self.path) != identity):
                    raise JournalError("journal_execution_identity_unavailable")
                row = conn.execute(
                    f"SELECT {_COLUMNS} FROM command_journal WHERE command_id=? LIMIT 1",
                    (claim.command_id,),
                ).fetchone()
                if row is None:
                    raise JournalError("journal_command_not_found")
                self._validate_row_association(conn, row)
                if row["state"] != "running":
                    raise JournalError("journal_fixed_test_result_handoff_unavailable")
                side = conn.execute(
                    "SELECT command_digest,args_hash,context_digest,capability_context_digest,"
                    "binding_digest,node_id,node_boot_id,physical_resource_key,qualification_digest,"
                    "workflow_id,step_key,generation,dispatch_token,request_digest "
                    "FROM command_dag_bindings WHERE command_id=?",
                    (claim.command_id,),
                ).fetchone()
                if side is None:
                    raise JournalError("journal_command_binding_unavailable")
                association = dict(zip((
                    "command_digest", "args_hash", "context_digest",
                    "capability_context_digest", "binding_digest", "node_id",
                    "node_boot_id", "physical_resource_key", "qualification_digest",
                    "workflow_id", "step_key", "generation", "dispatch_token",
                    "request_digest",
                ), tuple(side)))
                lineage_row = conn.execute(
                    "SELECT lineage_digest,lineage_payload,publication_state "
                    "FROM fixed_test_closure_lineage WHERE command_id=? LIMIT 1",
                    (claim.command_id,),
                ).fetchone()
                lineage = None
                if lineage_row is not None:
                    try:
                        lineage = DagFixedTestClosurePublicationLineage.parse(
                            str(lineage_row["lineage_payload"]).encode("utf-8"))
                    except (DagFixedTestLineageError, UnicodeError, TypeError) as exc:
                        raise JournalError("journal_fixed_test_lineage_corrupt") from exc
                    if (lineage_row["lineage_digest"] != lineage.lineage_digest
                            or lineage_row["publication_state"] != lineage.publication_state):
                        raise JournalError("journal_fixed_test_lineage_corrupt")
                    if state == "succeeded":
                        if lineage.publication_state != "published":
                            raise JournalError("journal_fixed_test_lineage_publication_unknown")
                        self._validate_lineage_binding(lineage, row, side)
                if state == "succeeded":
                    self._validate_fixed_test_success_result(
                        claim.command_id, result, association, lineage)
                conn.execute(
                    "UPDATE command_journal SET state=?,result=?,updated_at=?,receipt_pending=1,"
                    "worker_id=COALESCE(worker_id,?) WHERE command_id=? AND state='running'",
                    (state, json.dumps(result, sort_keys=True, separators=(",", ":"), allow_nan=False),
                     float(now), worker_id, claim.command_id),
                )
                row = conn.execute(
                    f"SELECT {_COLUMNS} FROM command_journal WHERE command_id=? LIMIT 1",
                    (claim.command_id,),
                ).fetchone()
                if state == "succeeded" and claim._witness_producer is not None:
                    from tools.platform.workflow_fixed_test_execution_witness import RetainedFixedTestExecutionWitnessProducer
                    producer = claim._witness_producer
                    if (type(producer) is not RetainedFixedTestExecutionWitnessProducer
                            or not self._inspect_fixed_test_witness_schema(conn)
                            or not self._inspect_fixed_test_closure_receipt_schema(conn)):
                        raise JournalError("journal_fixed_test_witness_authority_unavailable")
                    witness = RetainedFixedTestExecutionWitnessProducer.for_journal_commit(
                        producer, journal=self, claim=claim, result=result,
                    )
                    parsed = self._validate_fixed_test_success_result(claim.command_id, result, association, lineage)
                    receipt = self._fixed_test_receipt_value(row, side, result)
                    self._validate_fixed_test_witness(witness, receipt, parsed, lineage)
                    closure_bytes = RetainedFixedTestExecutionWitnessProducer.closure_for_journal_commit(
                        producer, journal=self, claim=claim, result=result,
                    )
                    self._validate_fixed_test_closure_bytes(closure_bytes, parsed, lineage)
                    conn.execute(
                        "INSERT INTO fixed_test_execution_witness VALUES(?,?,?,?,?)",
                        (claim.command_id, witness.witness_digest, witness.canonical_bytes,
                         len(witness.canonical_bytes), receipt.receipt_digest),
                    )
                    conn.execute(
                        "INSERT INTO fixed_test_closure_receipt VALUES(?,?,?,?,?,?,?)",
                        (claim.command_id, lineage.artifact_digest, closure_bytes, len(closure_bytes),
                         receipt.receipt_digest, lineage.lineage_digest, "published"),
                    )
                self._active_fixed_claims.pop(claim.command_id, None)
                claim._revoked = True
                return self._decode(row)

    @staticmethod
    def _validate_lineage_binding(
        lineage: DagFixedTestClosurePublicationLineage,
        row: sqlite3.Row,
        side: sqlite3.Row,
    ) -> None:
        """Bind lineage to the original durable DAG association."""
        values = dict(zip((
            "command_digest", "args_hash", "context_digest",
            "capability_context_digest", "binding_digest", "node_id",
            "node_boot_id", "physical_resource_key", "qualification_digest",
            "workflow_id", "step_key", "generation", "dispatch_token",
            "request_digest",
        ), tuple(side)))
        expected = {
            "command_id": row["command_id"],
            "command_digest": values["command_digest"],
            "args_hash": values["args_hash"],
            "context_digest": values["context_digest"],
            "binding_digest": values["binding_digest"],
            "node_id": values["node_id"],
            "node_boot_id": values["node_boot_id"],
            "physical_resource_key": values["physical_resource_key"],
            "qualification_digest": values["qualification_digest"],
        }
        observed = {name: getattr(lineage, name) for name in expected}
        if observed != expected:
            raise JournalError("journal_fixed_test_lineage_binding_conflict")

    def record_fixed_test_closure_lineage(
        self,
        claim: object,
        lineage: DagFixedTestClosurePublicationLineage,
        *,
        now: float,
    ) -> DagFixedTestClosurePublicationLineage:
        """Persist one closure publication attempt behind the original claim.

        This method is intentionally callable only by the provider that still
        owns the consumed first claim and its execution fence.  It records a
        durable replay fence while the command remains ``running``; a caller
        must separately hand the verified result to ``_finish_fixed_test_result``.
        The row is provenance for publication association only and grants no
        release, settlement, or physical-stop authority.
        """
        if type(lineage) is not DagFixedTestClosurePublicationLineage:
            raise JournalError("journal_fixed_test_lineage_invalid")
        if type(now) not in (int, float) or isinstance(now, bool):
            raise JournalError("journal_fixed_test_lineage_time_invalid")
        with self._claim_lock:
            if (type(claim) is not _FixedTestFirstClaim or claim._journal is not self
                    or not claim._consumed or claim._revoked
                    or self._active_fixed_claims.get(claim.command_id) is not claim
                    or not self._fence_is_held(claim.command_id)):
                raise JournalError("journal_fixed_test_lineage_authority_unavailable")
            if lineage.command_id != claim.command_id:
                raise JournalError("journal_fixed_test_lineage_binding_conflict")
            with self._transaction(write=True) as conn:
                identity = self._execution_identity
                if (identity is None or self._inspect_execution_identity(conn) != identity
                        or capture_journal_identity(self.path) != identity):
                    raise JournalError("journal_execution_identity_unavailable")
                row = conn.execute(
                    f"SELECT {_COLUMNS} FROM command_journal WHERE command_id=? LIMIT 1",
                    (claim.command_id,),
                ).fetchone()
                if row is None:
                    raise JournalError("journal_command_not_found")
                self._validate_row_association(conn, row)
                if row["state"] != "running":
                    raise JournalError("journal_fixed_test_lineage_authority_unavailable")
                side = conn.execute(
                    "SELECT command_digest,args_hash,context_digest,capability_context_digest,"
                    "binding_digest,node_id,node_boot_id,physical_resource_key,qualification_digest,"
                    "workflow_id,step_key,generation,dispatch_token,request_digest "
                    "FROM command_dag_bindings WHERE command_id=?",
                    (claim.command_id,),
                ).fetchone()
                if side is None:
                    raise JournalError("journal_command_binding_unavailable")
                self._validate_lineage_binding(lineage, row, side)
                existing = conn.execute(
                    "SELECT lineage_digest,lineage_payload,publication_state FROM fixed_test_closure_lineage "
                    "WHERE command_id=? LIMIT 1", (claim.command_id,),
                ).fetchone()
                if existing is not None:
                    try:
                        prior = DagFixedTestClosurePublicationLineage.parse(
                            str(existing["lineage_payload"]).encode("utf-8"))
                    except (DagFixedTestLineageError, UnicodeError, TypeError) as exc:
                        raise JournalError("journal_fixed_test_lineage_corrupt") from exc
                    if (existing["lineage_digest"] != prior.lineage_digest
                    or existing["publication_state"] != prior.publication_state
                            or prior.payload() != lineage.payload()):
                        raise JournalError("journal_fixed_test_lineage_conflict")
                    return prior
                conn.execute(
                    "INSERT INTO fixed_test_closure_lineage(command_id,lineage_digest,"
                    "lineage_payload,publication_state,created_at) VALUES(?,?,?,?,?)",
                    (lineage.command_id, lineage.lineage_digest,
                     lineage.canonical_bytes.decode("utf-8"),
                     lineage.publication_state, float(now)),
                )
                return lineage

    def fixed_test_closure_lineage(
        self, command_id: str,
    ) -> DagFixedTestClosurePublicationLineage | None:
        """Read the durable publication lineage without granting authority."""
        if type(command_id) is not str or not command_id:
            raise JournalError("journal_command_invalid")
        with self._transaction() as conn:
            row = conn.execute(
                f"SELECT {_COLUMNS} FROM command_journal WHERE command_id=? LIMIT 1",
                (command_id,),
            ).fetchone()
            if row is None:
                return None
            self._validate_row_association(conn, row)
            stored = conn.execute(
                "SELECT lineage_digest,lineage_payload,publication_state FROM fixed_test_closure_lineage "
                "WHERE command_id=? LIMIT 1", (command_id,),
            ).fetchone()
            if stored is None:
                return None
            try:
                lineage = DagFixedTestClosurePublicationLineage.parse(
                    str(stored["lineage_payload"]).encode("utf-8"))
            except (DagFixedTestLineageError, UnicodeError, TypeError) as exc:
                raise JournalError("journal_fixed_test_lineage_corrupt") from exc
            if (stored["lineage_digest"] != lineage.lineage_digest
                    or stored["publication_state"] != lineage.publication_state
                    or lineage.command_id != command_id):
                raise JournalError("journal_fixed_test_lineage_corrupt")
            side = conn.execute(
                "SELECT command_digest,args_hash,context_digest,capability_context_digest,"
                "binding_digest,node_id,node_boot_id,physical_resource_key,qualification_digest,"
                "workflow_id,step_key,generation,dispatch_token,request_digest "
                "FROM command_dag_bindings WHERE command_id=?",
                (command_id,),
            ).fetchone()
            if side is None:
                raise JournalError("journal_command_binding_unavailable")
            self._validate_lineage_binding(lineage, row, side)
            return lineage

    @contextmanager
    def fixed_test_execution_fence(self, command_id: str) -> Iterator[None]:
        identity = self._execution_identity
        if identity is None:
            raise JournalExecutionFenceError("journal_execution_fence_unavailable")
        with journal_execution_fence(self.path, identity, command_id):
            with self._transaction() as conn:
                if self._inspect_execution_identity(conn) != identity:
                    raise JournalExecutionFenceError("journal_execution_identity_unavailable")
            active = set(getattr(self._execution_fence_local, "commands", ()))
            active.add(command_id)
            self._execution_fence_local.commands = frozenset(active)
            try:
                yield
            finally:
                active = set(getattr(self._execution_fence_local, "commands", ()))
                active.discard(command_id)
                self._execution_fence_local.commands = frozenset(active)

    @contextmanager
    def _execution_mutation(self, conn: sqlite3.Connection, row: sqlite3.Row) -> Iterator[bool]:
        """DAG mutations never turn a busy or unsafe execution into terminal history."""
        if row["dag_binding_type"] is None:
            yield True
            return
        identity = self._execution_identity
        with ExitStack() as stack:
            try:
                if identity is None or self._inspect_execution_identity(conn) != identity:
                    raise JournalExecutionFenceError("journal_execution_identity_unavailable")
                stack.enter_context(journal_execution_fence(self.path, identity, row["command_id"]))
            except JournalExecutionFenceError:
                yield False
                return
            yield True

    @staticmethod
    def _deferred_running(record: JournalRecord) -> dict[str, Any]:
        return {**record, "deferred": True, "execution_authorized": False,
                "occupancy_retained": True}

    def claim_fixed_test(self, command: Mapping[str, Any], *, now: float,
                         worker_id: str | None = None) -> _FixedTestFirstClaim:
        """Return the claim capability minted by this call's original insert."""
        if not isinstance(command, Mapping) or not _is_dag_command(command):
            raise JournalError("journal_fixed_test_claim_unavailable")
        admission = self.begin(command["command_id"], now=now, command=command,
                                worker_id=worker_id)
        claim = admission.get("fixed_test_claim")
        if (admission.get("claimed") is not True
                or type(claim) is not _FixedTestFirstClaim):
            raise JournalError("journal_fixed_test_claim_unavailable")
        return claim

    def revoke_fixed_test_claim(self, command_id: str) -> None:
        with self._claim_lock:
            self._revoke_fixed_test_claim_locked(command_id)

    def _revoke_fixed_test_claim_locked(self, command_id: str) -> None:
        claim = self._active_fixed_claims.pop(command_id, None)
        if claim is not None:
            claim._revoked = True

    def lookup_fixed_test(self, command: Mapping[str, Any], *, now: float) -> dict[str, Any]:
        """Lookup-only recovery; never inserts a missing journal row."""
        with self._claim_lock:
            return self._lookup_fixed_test_locked(command, now=now)

    def _lookup_fixed_test_locked(self, command: Mapping[str, Any], *, now: float) -> dict[str, Any]:
        if not isinstance(command, Mapping) or not _is_dag_command(command):
            raise JournalError("journal_command_invalid")
        command_id = command.get("command_id")
        if not isinstance(command_id, str) or not command_id:
            raise JournalError("journal_command_invalid")
        try:
            raw = canonical_command_bytes(command)
            digest = hashlib.sha256(raw).hexdigest()
            supplied = command.get("args_hash")
            actual = command_args_hash(command.get("arguments"))
        except (CommandValidationError, TypeError, ValueError) as exc:
            raise JournalError("journal_command_invalid") from exc
        if not isinstance(supplied, str) or supplied != actual:
            raise JournalError("journal_command_invalid")
        binding = _dag_binding(
            command, binding=(digest, supplied), now=now, require_live=False,
        )
        if binding is None:
            raise JournalError("journal_command_invalid")
        with self._transaction(write=True) as conn:
            row = conn.execute(
                f"SELECT {_COLUMNS} FROM command_journal WHERE command_id=? LIMIT 1",
                (command_id,),
            ).fetchone()
            if row is None:
                return {"command_id": command_id, "status": "unknown",
                        "result": {"reason": "dag_fixed_test_lookup_unavailable"},
                        "deferred": True, "execution_authorized": False,
                        "occupancy_retained": True}
            self._validate_row_association(conn, row)
            if (row["command_digest"], row["args_hash"]) != (digest, supplied):
                raise JournalError("journal_command_binding_conflict")
            stored_dag = conn.execute(
                "SELECT command_digest,args_hash,context_digest,capability_context_digest,binding_digest,"
                "node_id,node_boot_id,physical_resource_key,qualification_digest,workflow_id,step_key,"
                "generation,dispatch_token,request_digest FROM command_dag_bindings WHERE command_id=?",
                (command_id,),
            ).fetchone()
            if stored_dag is None or tuple(stored_dag) != _dag_binding_values((digest, supplied), binding):
                raise JournalError("journal_command_binding_conflict")
            record = self._decode(row)
            if record["state"] == "running":
                with self._execution_mutation(conn, row) as permitted:
                    if not permitted:
                        return {"command_id": command_id, "status": "unknown",
                            "result": {"reason": "dag_fixed_test_execution_in_progress"},
                            "deferred": True, "execution_authorized": False,
                            "occupancy_retained": True}
                    self._revoke_fixed_test_claim_locked(command_id)
                    result = {**(record["result"] or {}), "reason": "executor_interrupted"}
                    conn.execute("UPDATE command_journal SET state='unknown',result=?,updated_at=?,receipt_pending=1 WHERE command_id=? AND state='running'",
                                 (json.dumps(result, separators=(",", ":")), float(now), command_id))
                    record = {**record, "state": "unknown", "result": result, "receipt_pending": True}
            return {"command_id": command_id, "status": record["state"],
                    "result": record["result"] or {}, "execution_authorized": False,
                    "occupancy_retained": True}

    @contextmanager
    def _transaction(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        try:
            with closing(self._connect()) as conn, conn:
                if write:
                    conn.execute("BEGIN IMMEDIATE")
                else:
                    # sqlite3 is configured for autocommit above, so a plain
                    # SELECT would otherwise run without a transaction.  The
                    # journal row and its DAG association must be observed
                    # from one stable snapshot while they are validated.
                    conn.execute("BEGIN")
                yield conn
        except sqlite3.Error as exc:
            raise JournalError("journal_store") from exc

    def init(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # journal_mode changes are transaction boundaries in SQLite and cannot
        # run inside the explicit read transaction used by _transaction().
        try:
            with closing(self._connect()) as conn:
                _enable_wal(conn)
        except sqlite3.Error as exc:
            raise JournalError("journal_store") from exc
        try:
            current_identity = capture_journal_identity(self.path)
        except JournalExecutionFenceError:
            current_identity = None
        # Keep additive migration atomic across processes. A concurrent startup
        # waits on BEGIN IMMEDIATE before inspecting or altering the columns.
        with self._transaction(write=True) as conn:
            existing_journal = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='command_journal'"
            ).fetchone() is not None
            conn.execute("CREATE TABLE IF NOT EXISTS command_journal (command_id TEXT PRIMARY KEY, state TEXT NOT NULL, result TEXT, updated_at REAL NOT NULL, receipt_pending INTEGER NOT NULL DEFAULT 0, worker_id TEXT, command_digest TEXT, args_hash TEXT, dag_binding_version INTEGER, dag_binding_type TEXT, dag_binding_digest TEXT)")
            columns = {row[1] for row in conn.execute("PRAGMA table_info(command_journal)")}
            if "receipt_pending" not in columns:
                conn.execute("ALTER TABLE command_journal ADD COLUMN receipt_pending INTEGER NOT NULL DEFAULT 0")
            if "worker_id" not in columns:
                conn.execute("ALTER TABLE command_journal ADD COLUMN worker_id TEXT")
            if "command_digest" not in columns:
                conn.execute("ALTER TABLE command_journal ADD COLUMN command_digest TEXT")
            if "args_hash" not in columns:
                conn.execute("ALTER TABLE command_journal ADD COLUMN args_hash TEXT")
            if "dag_binding_version" not in columns:
                conn.execute("ALTER TABLE command_journal ADD COLUMN dag_binding_version INTEGER")
            if "dag_binding_type" not in columns:
                conn.execute("ALTER TABLE command_journal ADD COLUMN dag_binding_type TEXT")
            if "dag_binding_digest" not in columns:
                conn.execute("ALTER TABLE command_journal ADD COLUMN dag_binding_digest TEXT")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS command_dag_bindings ("
                "command_id TEXT PRIMARY KEY REFERENCES command_journal(command_id) ON DELETE RESTRICT,"
                "command_digest TEXT NOT NULL CHECK(length(command_digest)=64),"
                "args_hash TEXT NOT NULL CHECK(length(args_hash)=64),"
                "context_digest TEXT NOT NULL CHECK(length(context_digest)=64),"
                "capability_context_digest TEXT NOT NULL CHECK(length(capability_context_digest)=64),"
                "binding_digest TEXT NOT NULL CHECK(length(binding_digest)=64),"
                "node_id TEXT NOT NULL, node_boot_id TEXT NOT NULL,"
                "physical_resource_key TEXT NOT NULL CHECK(length(physical_resource_key)=64),"
                "qualification_digest TEXT NOT NULL CHECK(length(qualification_digest)=64),"
                "workflow_id TEXT NOT NULL, step_key TEXT NOT NULL,"
                "generation INTEGER NOT NULL CHECK(generation>=1), dispatch_token TEXT NOT NULL,"
                "request_digest TEXT NOT NULL CHECK(length(request_digest)=64),"
                "created_at REAL NOT NULL)"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS fixed_test_closure_lineage ("
                "command_id TEXT PRIMARY KEY REFERENCES command_journal(command_id) ON DELETE RESTRICT,"
                "lineage_digest TEXT NOT NULL CHECK(length(lineage_digest)=64),"
                "lineage_payload TEXT NOT NULL CHECK(length(CAST(lineage_payload AS BLOB)) BETWEEN 1 AND 16384),"
                "publication_state TEXT NOT NULL CHECK(publication_state IN ('published','unknown')),"
                "created_at REAL NOT NULL)"
            )
            if not self._inspect_fixed_test_lineage_schema(conn):
                raise JournalError("journal_fixed_test_lineage_schema_unavailable")
            # Additive local migration: old results are deliberately not backfilled.
            # Only the original live producer can insert with terminal completion.
            conn.execute(_FIXED_TEST_WITNESS_DDL.replace("CREATE TABLE ", "CREATE TABLE IF NOT EXISTS ", 1))
            if not self._inspect_fixed_test_witness_schema(conn):
                raise JournalError("journal_fixed_test_witness_schema_unavailable")
            conn.execute(_FIXED_TEST_CLOSURE_RECEIPT_DDL.replace("CREATE TABLE ", "CREATE TABLE IF NOT EXISTS ", 1))
            if not self._inspect_fixed_test_closure_receipt_schema(conn):
                raise JournalError("journal_fixed_test_closure_receipt_schema_unavailable")
            # A database created before the primary-row marker existed may
            # already contain a DAG side row.  Its association was not
            # protected by a primary-row digest, so preserve that uncertainty
            # explicitly and prevent it from being treated as legacy data.
            conn.execute(
                "UPDATE command_journal SET dag_binding_version=0,"
                "dag_binding_type='unverified',dag_binding_digest=NULL "
                "WHERE dag_binding_version IS NULL AND dag_binding_type IS NULL "
                "AND dag_binding_digest IS NULL AND EXISTS ("
                "SELECT 1 FROM command_dag_bindings "
                "WHERE command_dag_bindings.command_id=command_journal.command_id"
                ")"
            )
            identity_table = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE name='journal_execution_identity' LIMIT 1"
            ).fetchone()
            if identity_table is None:
                conn.execute(
                    "CREATE TABLE journal_execution_identity (singleton INTEGER NOT NULL PRIMARY KEY "
                    "CHECK(singleton=1), canonical_path TEXT NOT NULL, parent_device INTEGER NOT NULL, "
                    "parent_inode INTEGER NOT NULL, device INTEGER NOT NULL, inode INTEGER NOT NULL)"
                )
                if current_identity is not None and not existing_journal:
                    try:
                        created = bind_journal_identity_anchor(current_identity)
                        anchored = created and verify_journal_identity_anchor(current_identity)
                    except (JournalExecutionFenceError, OSError):
                        anchored = False
                    if anchored:
                        conn.execute(
                            "INSERT INTO journal_execution_identity(singleton,canonical_path,parent_device,"
                            "parent_inode,device,inode) VALUES(1,?,?,?,?,?)", current_identity.values(),
                        )
        self._execution_identity = self._load_execution_identity()

    @staticmethod
    def _decode(row: sqlite3.Row) -> JournalRecord:
        return {"command_id": row["command_id"], "state": row["state"],
                "result": json.loads(row["result"]) if row["result"] else None,
                "updated_at": row["updated_at"],
                "receipt_pending": bool(row["receipt_pending"]),
                "worker_id": row["worker_id"]}

    @classmethod
    def _validate_row_association(cls, conn: sqlite3.Connection, row: sqlite3.Row) -> None:
        """Validate DAG side-table integrity before exposing or mutating a row."""
        version = row["dag_binding_version"]
        binding_type = row["dag_binding_type"]
        digest = row["dag_binding_digest"]
        summary = (version, binding_type, digest)
        if summary == (0, "unverified", None):
            raise JournalError("journal_command_binding_unavailable")
        if all(value is None for value in summary):
            side = conn.execute(
                "SELECT 1 FROM command_dag_bindings WHERE command_id=? LIMIT 1",
                (row["command_id"],),
            ).fetchone()
            if side is not None:
                raise JournalError("journal_command_binding_corrupt")
            return
        if (
            type(version) is not int or version != _DAG_BINDING_VERSION
            or binding_type != _DAG_BINDING_TYPE
            or not isinstance(digest, str) or len(digest) != 64
            or any(char not in "0123456789abcdef" for char in digest)
        ):
            raise JournalError("journal_command_binding_corrupt")
        side = conn.execute(
            "SELECT command_digest,args_hash,context_digest,capability_context_digest,binding_digest,"
            "node_id,node_boot_id,physical_resource_key,qualification_digest,workflow_id,step_key,"
            "generation,dispatch_token,request_digest FROM command_dag_bindings WHERE command_id=?",
            (row["command_id"],),
        ).fetchone()
        if side is None:
            raise JournalError("journal_command_binding_unavailable")
        value = dict(zip((
            "command_digest", "args_hash", "context_digest", "capability_context_digest",
            "binding_digest", "node_id", "node_boot_id", "physical_resource_key",
            "qualification_digest", "workflow_id", "step_key", "generation",
            "dispatch_token", "request_digest",
        ), tuple(side)))
        if (row["command_digest"], row["args_hash"]) != (
            value["command_digest"], value["args_hash"]
        ) or _dag_association_digest(row["command_id"], value) != digest:
            raise JournalError("journal_command_binding_corrupt")

    def get(self, command_id: str) -> JournalRecord | None:
        with self._transaction() as conn:
            row = conn.execute(f"SELECT {_COLUMNS} FROM command_journal WHERE command_id=? LIMIT 1", (command_id,)).fetchone()
            if row is not None:
                self._validate_row_association(conn, row)
            return self._decode(row) if row is not None else None

    def terminal_receipt(self, command_id: str) -> dict[str, object] | None:
        """Export the original validated DAG association and terminal result.

        The primary row and its side association are read within one explicit
        snapshot. This attests to the local journal history, including unknown
        outcomes, without granting publication or resource-release authority.
        """
        with self._transaction() as conn:
            row = conn.execute(
                "SELECT command_id,state,CASE WHEN typeof(result)='text' AND "
                "length(CAST(result AS BLOB)) BETWEEN 1 AND 65536 THEN result ELSE NULL END AS result,"
                "updated_at,receipt_pending,worker_id,command_digest,args_hash,dag_binding_version,"
                "dag_binding_type,dag_binding_digest FROM command_journal WHERE command_id=? LIMIT 1",
                (command_id,),
            ).fetchone()
            if row is None:
                return None
            self._validate_row_association(conn, row)
            if row["dag_binding_type"] is None or row["state"] == "running":
                return None
            side = conn.execute(
                "SELECT command_digest,args_hash,context_digest,capability_context_digest,"
                "binding_digest,node_id,node_boot_id,physical_resource_key,qualification_digest,"
                "workflow_id,step_key,generation,dispatch_token,request_digest "
                "FROM command_dag_bindings WHERE command_id=?",
                (command_id,),
            ).fetchone()
            if side is None:
                raise JournalError("journal_command_binding_unavailable")
            try:
                if not isinstance(row["result"], str):
                    raise DagFixedTestJournalReceiptError(
                        "invalid_dag_fixed_test_journal_receipt"
                    )
                result = decode_snapshot(row["result"].encode("utf-8"))
                result = dag_fixed_test_outer_result(command_id, row["state"], result)
                if row["state"] == "succeeded":
                    # Reads and handoffs share one parser/binder, keeping
                    # replay validation as strict as initial persistence.
                    values = dict(zip((
                        "command_digest", "args_hash", "context_digest",
                        "capability_context_digest", "binding_digest", "node_id",
                        "node_boot_id", "physical_resource_key", "qualification_digest",
                        "workflow_id", "step_key", "generation", "dispatch_token",
                        "request_digest",
                    ), tuple(side)))
                    lineage = None
                    lineage_row = conn.execute(
                        "SELECT lineage_digest,lineage_payload,publication_state "
                        "FROM fixed_test_closure_lineage WHERE command_id=? LIMIT 1",
                        (command_id,),
                    ).fetchone()
                    if lineage_row is not None:
                        try:
                            lineage = DagFixedTestClosurePublicationLineage.parse(
                                str(lineage_row["lineage_payload"]).encode("utf-8"))
                        except (DagFixedTestLineageError, UnicodeError, TypeError) as exc:
                            raise DagFixedTestJournalReceiptError(
                                "invalid_dag_fixed_test_journal_receipt") from exc
                        if (lineage_row["lineage_digest"] != lineage.lineage_digest
                                or lineage_row["publication_state"] != lineage.publication_state):
                            raise DagFixedTestJournalReceiptError(
                                "invalid_dag_fixed_test_journal_receipt")
                        self._validate_lineage_binding(lineage, row, side)
                    self._validate_fixed_test_success_result(
                        command_id, result, values, lineage)
                receipt = DagFixedTestJournalReceipt(
                    version=row["dag_binding_version"], type=row["dag_binding_type"],
                    command_id=command_id, **dict(side),
                    association_digest=row["dag_binding_digest"], journal_state=row["state"],
                    result_digest=dag_fixed_test_result_digest(result),
                )
                return receipt.payload()
            except (DagFixedTestJournalReceiptError, JournalError, WorkflowValidationError,
                    TypeError, UnicodeError, AttributeError, ValueError) as exc:
                raise JournalError("journal_command_binding_corrupt") from exc

    def pending_receipts(self, *, limit: int = 20) -> list[JournalRecord]:
        with self._transaction() as conn:
            rows = conn.execute(
                f"SELECT {_COLUMNS} FROM command_journal WHERE receipt_pending=1 ORDER BY updated_at,command_id LIMIT ?",
                (max(1, min(int(limit), 100)),),
            ).fetchall()
            for row in rows:
                self._validate_row_association(conn, row)
            return [self._decode(row) for row in rows]

    def acknowledge_receipt(self, command_id: str) -> None:
        with self._transaction(write=True) as conn:
            row = conn.execute(f"SELECT {_COLUMNS} FROM command_journal WHERE command_id=? LIMIT 1", (command_id,)).fetchone()
            if row is not None:
                self._validate_row_association(conn, row)
            conn.execute("UPDATE command_journal SET receipt_pending=0 WHERE command_id=?", (command_id,))

    def begin(self, command_id: str, *, now: float,
              command: Mapping[str, Any] | None = None,
              metadata: Mapping[str, str] | None = None,
              worker_id: str | None = None) -> JournalAdmission:
        # This lock also covers capability publication after SQLite commits;
        # a competing replay cannot revoke the just-inserted row in between.
        with self._claim_lock:
            admission = self._begin_locked(command_id, now=now, command=command,
                                           metadata=metadata, worker_id=worker_id)
            claim = admission.get("fixed_test_claim")
            if type(claim) is _FixedTestFirstClaim:
                self._active_fixed_claims[command_id] = claim
            return admission

    def _begin_locked(self, command_id: str, *, now: float,
                      command: Mapping[str, Any] | None = None,
                      metadata: Mapping[str, str] | None = None,
                      worker_id: str | None = None) -> JournalAdmission:
        binding: tuple[str, str] | None = None
        if command is not None:
            try:
                raw = canonical_command_bytes(command)
                supplied_args_hash = command.get("args_hash")
                actual_args_hash = command_args_hash(command.get("arguments"))
                if (command.get("command_id") != command_id
                        or not isinstance(supplied_args_hash, str)
                        or supplied_args_hash != actual_args_hash):
                    raise JournalError("journal_command_invalid")
                binding = (hashlib.sha256(raw).hexdigest(), supplied_args_hash)
                dag_binding = _dag_binding(command, binding=binding, now=now)
            except (CommandValidationError, TypeError, ValueError) as exc:
                if isinstance(exc, JournalError):
                    raise
                raise JournalError("journal_command_invalid") from exc
        else:
            dag_binding = None

        with self._transaction(write=True) as conn:
            row = conn.execute(f"SELECT {_COLUMNS} FROM command_journal WHERE command_id=? LIMIT 1", (command_id,)).fetchone()
            if row is None:
                initial = dict(metadata) if metadata else None
                summary = (
                    (_DAG_BINDING_VERSION, _DAG_BINDING_TYPE,
                     _dag_association_digest(command_id, dag_binding))
                    if dag_binding is not None else (None, None, None)
                )
                conn.execute(
                    "INSERT INTO command_journal(command_id,state,result,updated_at,worker_id,command_digest,args_hash,"
                    "dag_binding_version,dag_binding_type,dag_binding_digest) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (command_id, "running", json.dumps(initial) if initial else None, float(now), worker_id,
                     *(binding or (None, None)), *summary),
                )
                if dag_binding is not None:
                    _insert_dag_binding(conn, command_id, dag_binding, now=float(now))
                admission = {"command_id": command_id, "state": "running", "result": initial,
                        "updated_at": float(now), "receipt_pending": False,
                        "worker_id": worker_id, "claimed": True}
                if dag_binding is not None and command is not None and _is_dag_command(command):
                    admission["fixed_test_claim"] = _FixedTestFirstClaim(
                        self, command_id, binding[0], binding[1],
                    )
                return admission
            record = self._decode(row)
            self._validate_row_association(conn, row)
            if binding is not None:
                stored_digest, stored_args_hash = row["command_digest"], row["args_hash"]
                if stored_digest is None and stored_args_hash is None:
                    if record["state"] != "running":
                        if record["state"] == "unknown" and dag_binding is None:
                            return {**record, "claimed": False}
                        raise JournalError("journal_command_binding_unavailable")
                elif stored_digest is None or stored_args_hash is None:
                    raise JournalError("journal_command_binding_corrupt")
                elif (stored_digest != binding[0] or stored_args_hash != binding[1]):
                    raise JournalError("journal_command_binding_conflict")
            stored_dag = conn.execute(
                "SELECT command_digest,args_hash,context_digest,capability_context_digest,binding_digest,"
                "node_id,node_boot_id,physical_resource_key,qualification_digest,workflow_id,step_key,"
                "generation,dispatch_token,request_digest FROM command_dag_bindings WHERE command_id=?",
                (command_id,),
            ).fetchone()
            if dag_binding is None:
                if stored_dag is not None:
                    raise JournalError("journal_command_binding_corrupt")
            elif stored_dag is None:
                raise JournalError("journal_command_binding_unavailable")
            elif tuple(stored_dag) != _dag_binding_values(binding, dag_binding):
                raise JournalError("journal_command_binding_conflict")
            if record["state"] == "running":
                with self._execution_mutation(conn, row) as permitted:
                    if not permitted:
                        return {**self._deferred_running(record), "claimed": False,
                            "state": "unknown", "result": {"reason": "dag_fixed_test_execution_in_progress"}}
                    self._revoke_fixed_test_claim_locked(command_id)
                    result = {**(record["result"] or {}), "reason": "executor_interrupted"}
                    conn.execute("UPDATE command_journal SET state='unknown',result=?,updated_at=?,receipt_pending=1 WHERE command_id=? AND state='running'",
                                 (json.dumps(result, separators=(",", ":")), float(now), command_id))
                    record = {**record, "state": "unknown", "result": result, "updated_at": float(now), "receipt_pending": True}
            return {**record, "claimed": False}

    def finish(self, command_id: str, state: str, result: dict[str, Any] | None,
               *, now: float, worker_id: str | None = None) -> JournalRecord:
        with self._claim_lock:
            return self._finish_locked(command_id, state, result, now=now, worker_id=worker_id)

    def _finish_locked(self, command_id: str, state: str, result: dict[str, Any] | None,
                       *, now: float, worker_id: str | None = None) -> JournalRecord:
        if state not in {"succeeded", "failed", "unknown"}:
            raise ValueError("invalid journal state")
        with self._transaction(write=True) as conn:
            row = conn.execute(f"SELECT {_COLUMNS} FROM command_journal WHERE command_id=? LIMIT 1", (command_id,)).fetchone()
            if row is None:
                raise JournalError("journal_command_not_found")
            self._validate_row_association(conn, row)
            if row["state"] != "running":
                self._revoke_fixed_test_claim_locked(command_id)
                return self._decode(row)
            with self._execution_mutation(conn, row) as permitted:
                if not permitted:
                    return {**self._decode(row), "deferred": True,
                            "execution_authorized": False, "occupancy_retained": True}
                conn.execute("UPDATE command_journal SET state=?,result=?,updated_at=?,receipt_pending=1,worker_id=COALESCE(worker_id,?) WHERE command_id=? AND state='running'",
                             (state, json.dumps(result or {}, sort_keys=True, separators=(",", ":"), allow_nan=False), float(now), worker_id, command_id))
                row = conn.execute(f"SELECT {_COLUMNS} FROM command_journal WHERE command_id=? LIMIT 1", (command_id,)).fetchone()
                self._revoke_fixed_test_claim_locked(command_id)
                return self._decode(row)

    def recover_unknown(self, *, now: float) -> None:
        with self._claim_lock, self._transaction(write=True) as conn:
            rows = conn.execute(f"SELECT {_COLUMNS} FROM command_journal WHERE state='running'").fetchall()
            for row in rows:
                self._validate_row_association(conn, row)
            for row in rows:
                with self._execution_mutation(conn, row) as permitted:
                    if not permitted:
                        continue
                    self._revoke_fixed_test_claim_locked(row["command_id"])
                    conn.execute("UPDATE command_journal SET state='unknown',result=?,receipt_pending=1,updated_at=? WHERE command_id=? AND state='running'",
                        (json.dumps({**(json.loads(row["result"]) if row["result"] else {}),
                                     "reason": "executor_interrupted"}, separators=(",", ":")),
                         float(now), row["command_id"]))


__all__ = ["JournalError", "NodeJournal"]
