"""Pure Hub consumer for an authenticated schema-2 physical closure.

The current reader-21 receipt schema does not persist closure bytes. This
module therefore consumes a caller-owned, already fetched snapshot row and
never invents a SQL column or performs storage I/O. The caller must obtain the
row from the original authenticated receipt transaction once that persistence
surface exists. This seam checks bounded canonical bytes and exact identity
association; it never authorizes settlement or execution.
"""
from __future__ import annotations

import hashlib
import re
import sqlite3
from dataclasses import dataclass
from typing import Literal

from fleet_core.workflow.dag_fixed_test_closure import (
    DagFixedTestAuthorityIssuedClosure,
    DagFixedTestClosureError,
    DagFixedTestClosureIssuerProvenance,
    DagFixedTestPhysicalClosure,
    RetainedFixedTestClosureAuthority,
    validate_authority_issued_closure,
    validate_closure_against_terminal_proof,
)
from fleet_core.workflow.dag_fixed_test_closure_codec import (
    parse_dag_fixed_test_authority_issued_closure_bytes,
    parse_dag_fixed_test_physical_closure_bytes,
)
from fleet_core.workflow.dag_fixed_test_contract import (
    DagAdmittedTestContext,
    DagFixedTestTerminalProof,
)
from fleet_core.workflow.dag_fixed_test_receipt import DagFixedTestJournalReceipt
from fleet_core.workflow.errors import WorkflowValidationError
from fleet_core.workflow.identity import validate_reference

_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_MAX_CLOSURE_BYTES = 16 * 1024
_MAX_SAFE_INTEGER = 9007199254740991


class WorkflowFixedTestClosureError(WorkflowValidationError):
    """Malformed, unavailable, replayed, or conflicting closure authority."""


def _fail(code: str = "workflow_fixed_test_closure_conflict") -> None:
    raise WorkflowFixedTestClosureError(code)


def _digest(value: object, code: str = "workflow_fixed_test_closure_digest_invalid") -> str:
    if type(value) is not str or _DIGEST.fullmatch(value) is None:
        _fail(code)
    return value


def _scope(value: object, code: str = "workflow_fixed_test_closure_scope_invalid") -> str:
    if type(value) is not str:
        _fail(code)
    try:
        return validate_reference(value)
    except WorkflowValidationError as exc:
        raise WorkflowFixedTestClosureError(code) from exc


def validate_schema2_closure_evidence_binding(
    issued: DagFixedTestAuthorityIssuedClosure,
    proof: DagFixedTestTerminalProof,
    *,
    closure_digest: str,
    closure_size: int,
) -> None:
    """Bind the stored schema-2 envelope to its one terminal artifact.

    The outer persisted bytes are the physical closure artifact.  A schema-2
    proof must name exactly that artifact, including its digest and byte size;
    checking only the inner closure fields would allow a canonical envelope to
    be paired with unrelated evidence.  Legacy schema-1 rows intentionally do
    not pass through this helper.
    """
    if type(issued) is not DagFixedTestAuthorityIssuedClosure:
        _fail("workflow_fixed_test_closure_authority_invalid")
    if type(proof) is not DagFixedTestTerminalProof:
        _fail("workflow_fixed_test_closure_terminal_proof_invalid")
    if type(closure_digest) is not str or _DIGEST.fullmatch(closure_digest) is None:
        _fail("workflow_fixed_test_closure_digest_invalid")
    if type(closure_size) is not int or type(closure_size) is bool or closure_size < 1:
        _fail("workflow_fixed_test_closure_size_invalid")
    evidence = proof.closure_evidence
    if type(evidence) is not tuple or len(evidence) != 1:
        _fail("workflow_fixed_test_closure_evidence_conflict")
    artifact = evidence[0]
    if (artifact.artifact_id, artifact.sha256, artifact.size) != (
            "dag-fixed-test-closure-" + closure_digest, closure_digest, closure_size):
        _fail("workflow_fixed_test_closure_evidence_conflict")


@dataclass(frozen=True, slots=True)
class FixedTestClosureSnapshot:
    """One future receipt-persistence row supplied by an original reader.

    ``source_receipt_digest`` binds the row to the immutable authenticated
    NodeJournal receipt. The row is intentionally a DTO: only the original
    receipt reader and producer can establish that these bytes were persisted
    by the authenticated transaction.
    """

    command_id: str
    source_receipt_digest: str
    closure_bytes: bytes
    closure_digest: str
    closure_size: int

    def __post_init__(self) -> None:
        _scope(self.command_id)
        _digest(self.source_receipt_digest)
        if type(self.closure_bytes) is not bytes or not 1 <= len(self.closure_bytes) <= _MAX_CLOSURE_BYTES:
            _fail("workflow_fixed_test_closure_bytes_invalid")
        _digest(self.closure_digest)
        if type(self.closure_size) is not int or type(self.closure_size) is bool or not 1 <= self.closure_size <= _MAX_CLOSURE_BYTES:
            _fail("workflow_fixed_test_closure_size_invalid")
        if self.closure_size != len(self.closure_bytes):
            _fail("workflow_fixed_test_closure_size_conflict")
        if hashlib.sha256(self.closure_bytes).hexdigest() != self.closure_digest:
            _fail("workflow_fixed_test_closure_digest_conflict")


@dataclass(frozen=True, slots=True)
class AuthenticatedFixedTestClosureInput:
    """All already authenticated original facts needed by the pure consumer."""

    owner_id: str
    workspace_id: str
    workflow_id: str
    step_key: str
    generation: int
    context_digest: str
    command_id: str
    journal_receipt: DagFixedTestJournalReceipt
    terminal_proof: DagFixedTestTerminalProof
    context: DagAdmittedTestContext
    closure_rows: tuple[FixedTestClosureSnapshot, ...]
    closure_authority: RetainedFixedTestClosureAuthority | None = None
    authority_issued_closure: DagFixedTestAuthorityIssuedClosure | None = None

    def __post_init__(self) -> None:
        for value in (self.owner_id, self.workspace_id, self.workflow_id, self.step_key):
            _scope(value, "workflow_fixed_test_closure_scope_invalid")
        if type(self.generation) is not int or type(self.generation) is bool or not 1 <= self.generation <= _MAX_SAFE_INTEGER:
            _fail("workflow_fixed_test_closure_scope_invalid")
        _digest(self.context_digest)
        _scope(self.command_id)
        if type(self.journal_receipt) is not DagFixedTestJournalReceipt:
            _fail("workflow_fixed_test_closure_receipt_invalid")
        if type(self.terminal_proof) is not DagFixedTestTerminalProof:
            _fail("workflow_fixed_test_closure_terminal_proof_invalid")
        if type(self.context) is not DagAdmittedTestContext:
            _fail("workflow_fixed_test_closure_context_invalid")
        if type(self.closure_rows) is not tuple or len(self.closure_rows) > 16:
            _fail("workflow_fixed_test_closure_rows_invalid")
        if any(type(row) is not FixedTestClosureSnapshot for row in self.closure_rows):
            _fail("workflow_fixed_test_closure_snapshot_invalid")
        if self.closure_authority is not None and not isinstance(
                self.closure_authority, RetainedFixedTestClosureAuthority):
            _fail("workflow_fixed_test_closure_authority_invalid")
        if self.authority_issued_closure is not None and type(
                self.authority_issued_closure) is not DagFixedTestAuthorityIssuedClosure:
            _fail("workflow_fixed_test_closure_authority_invalid")


@dataclass(frozen=True, slots=True)
class FixedTestClosureAuthorityObservation:
    """Validated closure facts; no settlement or execution authorization."""

    owner_id: str
    workspace_id: str
    workflow_id: str
    step_key: str
    generation: int
    context_digest: str
    command_id: str
    receipt_digest: str
    closure_digest: str
    closure_size: int
    closure: DagFixedTestPhysicalClosure
    source_receipt_authenticated: Literal[True]
    identity_verified: Literal[True]
    closure_schema_version: Literal[1, 2] = 1
    issuer_provenance: DagFixedTestClosureIssuerProvenance | None = None

    def __post_init__(self) -> None:
        for value in (self.owner_id, self.workspace_id, self.workflow_id, self.step_key, self.command_id):
            _scope(value)
        _digest(self.context_digest)
        _digest(self.receipt_digest)
        _digest(self.closure_digest)
        if type(self.closure_size) is not int or type(self.closure_size) is bool or self.closure_size < 1:
            _fail("workflow_fixed_test_closure_size_invalid")
        if type(self.closure) is not DagFixedTestPhysicalClosure:
            _fail("workflow_fixed_test_closure_invalid")
        if type(self.source_receipt_authenticated) is not bool or self.source_receipt_authenticated is not True:
            _fail("workflow_fixed_test_closure_authentication_invalid")
        if type(self.identity_verified) is not bool or self.identity_verified is not True:
            _fail("workflow_fixed_test_closure_identity_invalid")
        if type(self.closure_schema_version) is not int or self.closure_schema_version not in (1, 2):
            _fail("workflow_fixed_test_closure_version_invalid")
        if self.closure_schema_version == 1 and self.issuer_provenance is not None:
            _fail("workflow_fixed_test_closure_issuer_invalid")
        if self.closure_schema_version == 2:
            if type(self.issuer_provenance) is not DagFixedTestClosureIssuerProvenance:
                _fail("workflow_fixed_test_closure_issuer_invalid")
            self.issuer_provenance.__post_init__()


@dataclass(frozen=True, slots=True)
class FixedTestClosurePersistenceObservation:
    """Persisted row/source-receipt association, never physical-stop authority."""

    command_id: str
    source_receipt_digest: str
    publication_state: Literal["published", "unknown"]
    snapshot: FixedTestClosureSnapshot
    source_receipt_authenticated: Literal[True]
    physical_stop_authority: Literal[False]
    settlement_authorized: Literal[False]
    occupancy_retained: Literal[True]

    def __post_init__(self) -> None:
        _scope(self.command_id)
        _digest(self.source_receipt_digest)
        if self.publication_state not in {"published", "unknown"}:
            _fail("workflow_fixed_test_closure_publication_invalid")
        if type(self.snapshot) is not FixedTestClosureSnapshot:
            _fail("workflow_fixed_test_closure_snapshot_invalid")
        if (self.snapshot.command_id, self.snapshot.source_receipt_digest) != (
                self.command_id, self.source_receipt_digest):
            _fail("workflow_fixed_test_closure_receipt_conflict")
        if (self.source_receipt_authenticated is not True
                or self.physical_stop_authority is not False
                or self.settlement_authorized is not False
                or self.occupancy_retained is not True):
            _fail("workflow_fixed_test_closure_persistence_invalid")


def _validate_input(value: object) -> AuthenticatedFixedTestClosureInput:
    if type(value) is not AuthenticatedFixedTestClosureInput:
        _fail("workflow_fixed_test_closure_input_invalid")
    try:
        value.__post_init__()
        # The outer DTO only checks exact nested types.  Re-run every nested
        # validator here so a caller cannot use object.__setattr__ to smuggle
        # a forged frozen receipt, proof, context, or snapshot across this
        # pure consumer boundary.
        try:
            value.journal_receipt.__post_init__()
            value.terminal_proof.__post_init__()
            value.context.__post_init__()
            for row in value.closure_rows:
                row.__post_init__()
            if value.authority_issued_closure is not None:
                value.authority_issued_closure.__post_init__()
        except Exception as exc:
            raise WorkflowFixedTestClosureError("workflow_fixed_test_closure_input_invalid") from exc
    except WorkflowFixedTestClosureError:
        raise
    except Exception as exc:
        raise WorkflowFixedTestClosureError("workflow_fixed_test_closure_input_invalid") from exc
    return value


def read_authenticated_fixed_test_closure(
    value: AuthenticatedFixedTestClosureInput,
    *,
    prior_closure_digests: tuple[str, ...] = (),
) -> FixedTestClosureAuthorityObservation:
    """Validate one caller-fetched closure row against authenticated facts.

    This function deliberately accepts exactly one snapshot DTO rather than a
    list of rows. A future SQL adapter must reject zero or multiple rows before
    constructing it; that adapter must also bind the bytes to the same
    original receipt transaction. ``prior_closure_digests`` is an explicit
    replay fence supplied by that adapter; matching a prior digest is rejected
    even when the closure bytes remain valid.
    """
    item = _validate_input(value)
    if type(prior_closure_digests) is not tuple or len(prior_closure_digests) > 16:
        _fail("workflow_fixed_test_closure_replay_input_invalid")
    for digest in prior_closure_digests:
        _digest(digest, "workflow_fixed_test_closure_replay_input_invalid")
    try:
        receipt = item.journal_receipt
        proof = item.terminal_proof
        context = item.context
        if len(item.closure_rows) == 0:
            _fail("workflow_fixed_test_closure_missing")
        if len(item.closure_rows) != 1:
            _fail("workflow_fixed_test_closure_duplicate")
        snapshot = item.closure_rows[0]
        snapshot.__post_init__()
        if snapshot.command_id != item.command_id:
            _fail("workflow_fixed_test_closure_command_conflict")
        if snapshot.source_receipt_digest != receipt.receipt_digest:
            _fail("workflow_fixed_test_closure_receipt_conflict")
        if snapshot.closure_digest in prior_closure_digests:
            _fail("workflow_fixed_test_closure_replay")
        schema2 = False
        try:
            # Parse the bounded wire value first.  This only proves canonical
            # transport shape; retained authority is checked below using the
            # caller-owned original issued object.
            wire_issued = parse_dag_fixed_test_authority_issued_closure_bytes(
                snapshot.closure_bytes,
            )
            schema2 = True
        except DagFixedTestClosureError:
            pass
        if schema2:
            if item.authority_issued_closure is None or item.closure_authority is None:
                _fail("workflow_fixed_test_closure_authority_unavailable")
            issued = item.authority_issued_closure
            if issued.canonical_bytes != snapshot.closure_bytes:
                _fail("workflow_fixed_test_closure_authority_conflict")
            try:
                validate_authority_issued_closure(issued, proof, item.closure_authority)
            except (DagFixedTestClosureError, WorkflowValidationError, TypeError, ValueError, AttributeError) as exc:
                raise WorkflowFixedTestClosureError(
                    "workflow_fixed_test_closure_authority_conflict",
                ) from exc
            closure = issued.closure
            issuer_provenance = issued.issuer_provenance
            schema_version = 2
        else:
            if item.authority_issued_closure is not None or item.closure_authority is not None:
                _fail("workflow_fixed_test_closure_authority_conflict")
            closure = parse_dag_fixed_test_physical_closure_bytes(snapshot.closure_bytes)
            issuer_provenance = None
            schema_version = 1
        if snapshot.closure_digest != (
                wire_issued.closure_digest if schema2 else closure.closure_digest):
            _fail("workflow_fixed_test_closure_snapshot_conflict")
        if snapshot.closure_size != len(snapshot.closure_bytes):
            _fail("workflow_fixed_test_closure_snapshot_conflict")
        if (item.command_id, receipt.command_id, proof.command_id) != (
                item.command_id, item.command_id, item.command_id):
            _fail("workflow_fixed_test_closure_command_conflict")
        if (item.context_digest, receipt.context_digest, proof.context_digest, context.context_digest) != (
                item.context_digest, item.context_digest, item.context_digest, item.context_digest):
            _fail("workflow_fixed_test_closure_context_conflict")
        if receipt.journal_state != "succeeded" or proof.terminal_reason != "completed":
            _fail("workflow_fixed_test_closure_terminal_state_conflict")
        if (receipt.command_digest, receipt.args_hash, receipt.context_digest,
                receipt.dispatch_token, receipt.node_id, receipt.node_boot_id,
                receipt.physical_resource_key, receipt.qualification_digest) != (
                proof.command_digest, proof.args_hash, proof.context_digest,
                proof.dispatch_token, proof.node_id, proof.node_boot_id,
                proof.physical_resource_key, proof.qualification_digest):
            _fail("workflow_fixed_test_closure_receipt_conflict")
        if (receipt.workflow_id, receipt.step_key, receipt.generation) != (
                context.workflow_id, context.step_key, context.generation):
            _fail("workflow_fixed_test_closure_receipt_conflict")
        if (receipt.node_id, receipt.node_boot_id, receipt.physical_resource_key, receipt.qualification_digest) != (
                context.node_id, context.node_boot_id, context.physical_resource_key, context.qualification_digest):
            _fail("workflow_fixed_test_closure_qualification_conflict")
        validate_closure_against_terminal_proof(closure, proof)
        if (closure.node_id, closure.node_boot_id, closure.physical_resource_key, closure.qualification_digest) != (
                context.node_id, context.node_boot_id, context.physical_resource_key, context.qualification_digest):
            _fail("workflow_fixed_test_closure_qualification_conflict")
        if (item.owner_id, item.workspace_id, item.workflow_id, item.step_key, item.generation) != (
                context.owner_id, context.workspace_id, context.workflow_id, context.step_key, context.generation):
            _fail("workflow_fixed_test_closure_scope_conflict")
        return FixedTestClosureAuthorityObservation(
            item.owner_id, item.workspace_id, item.workflow_id, item.step_key, item.generation,
            item.context_digest, item.command_id, receipt.receipt_digest,
            snapshot.closure_digest, snapshot.closure_size, closure, True, True,
            schema_version, issuer_provenance,
        )
    except WorkflowFixedTestClosureError:
        raise
    except (DagFixedTestClosureError, WorkflowValidationError, TypeError, ValueError, AttributeError, KeyError) as exc:
        raise WorkflowFixedTestClosureError("workflow_fixed_test_closure_unavailable") from exc


def read_authenticated_fixed_test_closure_in_writer(
    connection: sqlite3.Connection, *, command: dict, context: DagAdmittedTestContext,
) -> FixedTestClosurePersistenceObservation:
    """Read persisted bytes and receipt association from the original transaction.

    This result proves only that one bounded row is stored and associated with
    the authenticated receipt. It deliberately does not reconstitute the
    retained Node controller authority needed to verify physical stop. Unknown
    publication is returned as unknown occupancy with both settlement and
    physical-stop authority fixed false.
    """
    try:
        if type(connection) is not sqlite3.Connection or not connection.in_transaction:
            _fail("workflow_fixed_test_closure_transaction_invalid")
        from .workflow_fixed_test_receipt import (
            _command_row,
            _context,
            _rows,
            _schema,
            read_authenticated_fixed_test_receipt,
        )
        from .workflow_fixed_test_schema import _text, _text_projection
        if not _schema(connection, require_closure=True):
            _fail("workflow_fixed_test_closure_unavailable")
        stored = _command_row(connection, command["command_id"])
        if any(stored[key] != command.get(key) for key in stored):
            _fail("workflow_fixed_test_closure_command_conflict")
        stored_context = _context(connection, stored)
        if stored_context != context:
            _fail("workflow_fixed_test_closure_context_conflict")
        receipt = read_authenticated_fixed_test_receipt(
            connection, command=stored, context=stored_context,
        )
        rows = _rows(connection,
            "SELECT " + _text_projection("command_id", maximum=128) + ","
            + _text_projection("source_receipt_digest", maximum=64, minimum=64) + ","
            + ("CASE WHEN typeof(closure_bytes)='blob' AND length(closure_bytes) BETWEEN 1 AND 16384 "
               "THEN closure_bytes ELSE NULL END AS closure_bytes") + ","
            + _text_projection("closure_digest", maximum=64, minimum=64) + ","
            + ("CASE WHEN typeof(closure_size)='integer' AND closure_size BETWEEN 1 AND 16384 "
               "THEN closure_size ELSE NULL END AS closure_size") + ","
            + _text_projection("publication_state", maximum=16)
            + " FROM main.platform_fixed_test_closure_publications WHERE command_id=? LIMIT 2",
            (stored["command_id"],))
        if len(rows) == 0:
            _fail("workflow_fixed_test_closure_missing")
        if len(rows) != 1:
            _fail("workflow_fixed_test_closure_duplicate")
        row = rows[0]
        command_id = _text(row["command_id"], "workflow_fixed_test_closure_command_conflict")
        source_receipt_digest = _text(row["source_receipt_digest"],
                                      "workflow_fixed_test_closure_receipt_conflict")
        closure_digest = _text(row["closure_digest"], "workflow_fixed_test_closure_digest_invalid")
        publication_state = _text(row["publication_state"],
                                  "workflow_fixed_test_closure_publication_invalid")
        if row["closure_bytes"] is None or type(row["closure_size"]) is not int:
            _fail("workflow_fixed_test_closure_snapshot_conflict")
        snapshot = FixedTestClosureSnapshot(
            command_id, source_receipt_digest, row["closure_bytes"], closure_digest, row["closure_size"],
        )
        if snapshot.source_receipt_digest != receipt.receipt_digest:
            _fail("workflow_fixed_test_closure_receipt_conflict")
        from fleet_core.workflow.dag_fixed_test_closure import (
            validate_closure_against_terminal_proof,
        )
        from fleet_core.workflow.dag_fixed_test_closure_codec import (
            parse_dag_fixed_test_authority_issued_closure_bytes,
            parse_dag_fixed_test_physical_closure_bytes,
        )
        from fleet_core.workflow.dag_fixed_test_codec import (
            DagFixedTestRequest,
        )
        from fleet_core.workflow.identity import canonical_json
        from fleet_core.workflow.dag_fixed_test_stopped import parse_dag_fixed_test_outcome
        parsed = parse_dag_fixed_test_outcome(
            canonical_json(stored["result"]["result"]),
            request=DagFixedTestRequest.from_context(stored_context),
        )
        issued = None
        try:
            issued = parse_dag_fixed_test_authority_issued_closure_bytes(
                snapshot.closure_bytes,
            )
            closure = issued.closure
            # The persisted digest is over the physical bytes in the table.
            # For a schema-2 row those bytes are the issuer envelope, whose
            # digest is distinct from the inner schema-1 closure digest.
            if (issued.canonical_bytes != snapshot.closure_bytes
                    or issued.closure_digest != snapshot.closure_digest):
                _fail("workflow_fixed_test_closure_snapshot_conflict")
        except (DagFixedTestClosureError, TypeError, ValueError, AttributeError):
            closure = parse_dag_fixed_test_physical_closure_bytes(snapshot.closure_bytes)
            if (closure.canonical_bytes != snapshot.closure_bytes
                    or closure.closure_digest != snapshot.closure_digest):
                _fail("workflow_fixed_test_closure_snapshot_conflict")
        validate_closure_against_terminal_proof(closure, parsed.terminal_proof)
        if issued is not None:
            validate_schema2_closure_evidence_binding(
                issued,
                parsed.terminal_proof,
                closure_digest=snapshot.closure_digest,
                closure_size=snapshot.closure_size,
            )
        if (closure.command_id, closure.context_digest, closure.node_id,
                closure.physical_resource_key, closure.qualification_digest) != (
                stored["command_id"], stored_context.context_digest, stored_context.node_id,
                stored_context.physical_resource_key, stored_context.qualification_digest):
            _fail("workflow_fixed_test_closure_scope_conflict")
        return FixedTestClosurePersistenceObservation(
            stored["command_id"], receipt.receipt_digest, publication_state, snapshot,
            True, False, False, True,
        )
    except WorkflowFixedTestClosureError:
        raise
    except (sqlite3.Error, WorkflowValidationError, TypeError, ValueError, KeyError,
            AttributeError) as exc:
        raise WorkflowFixedTestClosureError("workflow_fixed_test_closure_unavailable") from exc


__all__ = [
    "AuthenticatedFixedTestClosureInput",
    "FixedTestClosureAuthorityObservation",
    "FixedTestClosurePersistenceObservation",
    "FixedTestClosureSnapshot",
    "WorkflowFixedTestClosureError",
    "read_authenticated_fixed_test_closure",
    "read_authenticated_fixed_test_closure_in_writer",
]
