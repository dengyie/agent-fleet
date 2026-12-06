"""Read-only settlement authority boundary for schema-2 fixed tests.

This reader binds a caller-owned writer snapshot to the original admitted
context, Command row, and authenticated NodeJournal receipt. It intentionally
does not settle budgets, release capabilities, emit usage events, or infer
physical stop/publication evidence from DTOs.
"""
from __future__ import annotations

import hashlib
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from fleet_core.workflow.dag_fixed_test_receipt import DagFixedTestJournalReceipt
from fleet_core.workflow.dag_fixed_test_execution_witness import (
    DagFixedTestExecutionWitness,
    parse_dag_fixed_test_execution_witness,
)
from fleet_core.workflow.errors import WorkflowValidationError
from fleet_core.workflow.identity import digest_value, validate_reference
from hub.infrastructure.workflow_fixed_test_closure import (
    FixedTestClosurePersistenceObservation,
    WorkflowFixedTestClosureError,
    read_authenticated_fixed_test_closure_in_writer,
)
from hub.infrastructure.workflow_fixed_test_receipt import (
    WorkflowFixedTestReceiptError,
    _command_row,
    read_authenticated_fixed_test_receipt,
)
from hub.infrastructure.workflow_fixed_test_schema import read_contexts_in_writer
from hub.infrastructure.workflow_repository import (
    WorkflowRepository,
    WorkflowRepositoryError,
)
from hub.infrastructure.workflow_schema import WorkflowSchemaError, inspect_schema
from hub.domain.workflow_errors import WorkflowPersistenceError


class WorkflowFixedTestSettlementAuthorityError(WorkflowRepositoryError):
    """The original settlement authority chain is unavailable or inconsistent."""


@dataclass(frozen=True, slots=True)
class FixedTestSettlementAuthorityObservation:
    owner_id: str
    workspace_id: str
    workflow_id: str
    step_key: str
    generation: int
    context_digest: str
    command_id: str
    command_state: str
    journal_receipt: DagFixedTestJournalReceipt
    closure_persistence: FixedTestClosurePersistenceObservation | None
    budget_reservation_present: bool
    budget_settlement: str | None
    capability_reservation_present: bool
    capability_state: str | None
    writer_lease_present: bool
    writer_lease_state: str | None
    dispatch_stage: str | None
    root_reservation_present: bool
    root_settlement: str | None
    linked_run_count: int | None
    provider_usage_event_count: int | None
    provider_pending_reservation_count: int | None
    physical_stop_authority: bool
    publication_verified: bool
    settlement_ready: bool
    settlement_authorized: Literal[False]
    occupancy_retained: Literal[True]
    execution_authorized: Literal[False]
    blockers: tuple[str, ...]
    trusted_execution_witness: DagFixedTestExecutionWitness | None = None
    trusted_lineage_digest: str | None = None


def _fail(code: str = "dag_fixed_test_settlement_authority_unavailable") -> None:
    raise WorkflowFixedTestSettlementAuthorityError(code)


def _guard(connection: sqlite3.Connection, repository: WorkflowRepository) -> None:
    if type(connection) is not sqlite3.Connection or not connection.in_transaction:
        _fail("dag_fixed_test_settlement_transaction_invalid")
    if type(repository) is not WorkflowRepository:
        _fail("dag_fixed_test_settlement_repository_invalid")
    databases = connection.execute("PRAGMA database_list").fetchall()
    main = [row[2] for row in databases if row[1] == "main"]
    foreign_keys = connection.execute("PRAGMA foreign_keys").fetchone()
    query_only = connection.execute("PRAGMA query_only").fetchone()
    if (len(main) != 1 or not main[0]
            or repository.db_path != Path(main[0]).resolve()
            or {row[1] for row in databases} - {"main"}
            or foreign_keys is None or tuple(foreign_keys) != (1,)
            or query_only is None or tuple(query_only) != (0,)):
        _fail("dag_fixed_test_settlement_transaction_invalid")


def _rows(connection: sqlite3.Connection, sql: str, parameters: tuple[object, ...] = ()):
    cursor = connection.cursor()
    try:
        return cursor.execute(sql, parameters).fetchmany(2)
    finally:
        cursor.close()


def _one(connection: sqlite3.Connection, sql: str, parameters: tuple[object, ...] = ()):
    rows = _rows(connection, sql + " LIMIT 2", parameters)
    if len(rows) > 1:
        _fail("dag_fixed_test_settlement_authority_ambiguous")
    return rows[0] if rows else None


def _has_table(connection: sqlite3.Connection, table: str) -> bool:
    row = _one(connection,
        "SELECT name FROM main.sqlite_schema WHERE type='table' AND name=?", (table,))
    return row is not None


def _count_for_run_ids(connection: sqlite3.Connection, table: str, run_ids: tuple[str, ...]) -> int | None:
    if not _has_table(connection, table):
        return None
    if not run_ids:
        return 0
    placeholders = ",".join("?" for _ in run_ids)
    row = _one(connection,
        f"SELECT count(*) FROM main.{table} WHERE run_id IN ({placeholders})", run_ids)
    if row is None or type(row[0]) is not int or row[0] < 0:
        _fail("dag_fixed_test_settlement_usage_unavailable")
    return row[0]


def _scope(request: dict[str, object]) -> None:
    for key in ("owner_id", "workspace_id", "workflow_id", "step_key"):
        try:
            validate_reference(request[key])
        except (WorkflowValidationError, TypeError, ValueError) as exc:
            raise WorkflowFixedTestSettlementAuthorityError(
                "invalid_dag_fixed_test_settlement_scope"
            ) from exc
    if (type(request["generation"]) is not int or type(request["generation"]) is bool
            or not 1 <= request["generation"] <= 9007199254740991):
        _fail("invalid_dag_fixed_test_settlement_scope")
    try:
        digest_value(request["context_digest"])
    except (WorkflowValidationError, TypeError, ValueError) as exc:
        raise WorkflowFixedTestSettlementAuthorityError(
            "invalid_dag_fixed_test_settlement_scope"
        ) from exc


class FixedTestSettlementAuthorityReader:
    """Same-connection observer used before any future settlement projector."""

    def __init__(self, repository: WorkflowRepository) -> None:
        if type(repository) is not WorkflowRepository:
            raise WorkflowRepositoryError("dag_fixed_test_settlement_repository_invalid")
        self.repository = repository

    def read_in_writer(
        self, connection: sqlite3.Connection, *, owner_id: str, workspace_id: str,
        workflow_id: str, step_key: str, generation: int, context_digest: str,
    ) -> FixedTestSettlementAuthorityObservation:
        request = {
            "owner_id": owner_id, "workspace_id": workspace_id, "workflow_id": workflow_id,
            "step_key": step_key, "generation": generation, "context_digest": context_digest,
        }
        _scope(request)
        _guard(connection, self.repository)
        try:
            # The leaf inspector validates reader-21 declarations or the
            # reader-22 successor. The settlement boundary requires either
            # exact aggregate marker and the original DAG schema in this
            # snapshot; only reader-22 can carry a closure persistence row.
            metadata = inspect_schema(connection)
            if metadata is None or metadata.get("minimum_reader_version") not in (21, 22, 23, 24):
                _fail("dag_fixed_test_settlement_reader21_required")
            reader_version = metadata["minimum_reader_version"]
            from hub.infrastructure.workflow_dag_schema import (
                WorkflowDagSchemaError,
                inspect_optional_schema,
            )
            if not inspect_optional_schema(connection):
                _fail("dag_fixed_test_settlement_dag_schema_unavailable")
            records = read_contexts_in_writer(
                connection, repository=self.repository, owner_id=owner_id,
                workflow_id=workflow_id, step_key=step_key, generation=generation,
            )
            if len(records) != 1:
                _fail("dag_fixed_test_settlement_context_unavailable")
            record = records[0]
            context = record.context
            if (record.owner_id, record.workspace_id, record.workflow_id, record.step_key,
                    record.generation, context.context_digest) != (
                    owner_id, workspace_id, workflow_id, step_key, generation, context_digest):
                _fail("dag_fixed_test_settlement_context_conflict")
            command = _command_row(connection, record.command_id)
            if (command["owner_id"], command["target_node"], command["resource_id"],
                    command["command_id"]) != (owner_id, context.node_id, workspace_id, record.command_id):
                _fail("dag_fixed_test_settlement_command_conflict")
            dispatch = _one(connection,
                "SELECT owner_id,workspace_id,workflow_id,step_key,generation,token,stage,target_key,"
                "binding_run_id FROM main.workflow_dispatches WHERE owner_id=? AND workspace_id=? "
                "AND workflow_id=? AND step_key=? AND generation=?",
                (owner_id, workspace_id, workflow_id, step_key, generation))
            if (dispatch is None or tuple(dispatch[:6]) != (
                    owner_id, workspace_id, workflow_id, step_key, generation, context.dispatch_token)
                    or dispatch[7] != context.node_id):
                _fail("dag_fixed_test_settlement_dispatch_conflict")
            budget = _one(connection,
                "SELECT owner_id,workspace_id,workflow_id,step_key,generation,settlement "
                "FROM main.workflow_budget_reservations WHERE owner_id=? AND workspace_id=? "
                "AND workflow_id=? AND step_key=? AND generation=?",
                (owner_id, workspace_id, workflow_id, step_key, generation))
            capability = _one(connection,
                "SELECT owner_id,workspace_id,workflow_id,step_key,generation,target_key,state "
                "FROM main.capability_reservations WHERE owner_id=? AND workspace_id=? "
                "AND workflow_id=? AND step_key=? AND generation=?",
                (owner_id, workspace_id, workflow_id, step_key, generation))
            writer_lease = _one(connection,
                "SELECT owner_id,workspace_id,workflow_id,step_key,generation,dispatch_token,state "
                "FROM main.workflow_dag_writer_leases WHERE owner_id=? AND workspace_id=? "
                "AND workflow_id=? AND step_key=? AND generation=?",
                (owner_id, workspace_id, workflow_id, step_key, generation))
            root = _one(connection,
                "SELECT owner_id,workspace_id,workflow_id,settlement "
                "FROM main.workflow_dag_root_reservations WHERE owner_id=? AND workspace_id=? AND workflow_id=?",
                (owner_id, workspace_id, workflow_id))
            if budget is not None and tuple(budget[:5]) != (owner_id, workspace_id, workflow_id, step_key, generation):
                _fail("dag_fixed_test_settlement_budget_conflict")
            if (capability is not None and tuple(capability[:6]) !=
                    (owner_id, workspace_id, workflow_id, step_key, generation, context.node_id)):
                _fail("dag_fixed_test_settlement_capability_conflict")
            if (writer_lease is not None and tuple(writer_lease[:6]) !=
                    (owner_id, workspace_id, workflow_id, step_key, generation, context.dispatch_token)):
                _fail("dag_fixed_test_settlement_lease_conflict")
            if root is not None and tuple(root[:3]) != (owner_id, workspace_id, workflow_id):
                _fail("dag_fixed_test_settlement_root_conflict")
            receipt = read_authenticated_fixed_test_receipt(
                connection, command=command, context=context,
            )
            if type(receipt) is not DagFixedTestJournalReceipt:
                _fail("dag_fixed_test_settlement_receipt_invalid")
            closure_persistence = None
            if reader_version in (22, 23, 24):
                closure_persistence = read_authenticated_fixed_test_closure_in_writer(
                    connection, command=command, context=context,
                )
                if type(closure_persistence) is not FixedTestClosurePersistenceObservation:
                    _fail("dag_fixed_test_settlement_closure_invalid")
            trusted_witness = None
            trusted_lineage_digest = None
            physical_stop_authority = False
            provider_zero_authority = False
            publication_verified = False
            settlement_ready = False
            if reader_version == 24:
                # Reader-24 is the first leaf that durably stores the complete
                # producer witness.  Re-run the semantic binding here in the
                # caller's original transaction; a bounded row/digest alone
                # is transport evidence and cannot authorize settlement.
                if command.get("status") != "succeeded" or closure_persistence is None:
                    _fail("dag_fixed_test_settlement_terminal_success_unavailable")
                if closure_persistence.publication_state != "published":
                    _fail("dag_fixed_test_settlement_publication_unverified")
                from .workflow_fixed_test_execution_witness_schema import (
                    _validate_witness_history,
                    read_execution_witness_in_writer,
                )
                stored_witness = read_execution_witness_in_writer(
                    connection, command_id=command["command_id"],
                )
                # Includes bounded provenance, original signature/result,
                # witness receipt and credential commitment, immutable
                # registration/observation and the two distinct receipt
                # digest domains. A restored unknown command is refused above.
                _validate_witness_history(connection, stored_witness)
                trusted_witness = parse_dag_fixed_test_execution_witness(stored_witness["witness_bytes"])
                physical_stop_authority = True
                provider_zero_authority = True
                trusted_lineage_digest = hashlib.sha256(
                    trusted_witness.physical_stop.canonical_bytes
                    + trusted_witness.provider_zero.canonical_bytes
                ).hexdigest()
                settlement_ready = True
            # ArtifactStore publication is independently checked by the
            # consumer's live prepared-delivery barrier, never this SQL reader.
            blockers = []
            if not physical_stop_authority:
                blockers.append("physical_stop_authority_unavailable")
            if not settlement_ready:
                blockers.append("settlement_authority_incomplete")
            if budget is None or budget[5] not in ("reserved", "unknown", "settled"):
                blockers.append("budget_occupancy_unavailable")
            if capability is None or capability[6] not in ("held", "isolated", "released"):
                blockers.append("capability_occupancy_unavailable")
            if writer_lease is None or writer_lease[6] not in ("held", "isolated", "released"):
                blockers.append("writer_lease_occupancy_unavailable")
            if dispatch[6] not in ("intent", "sending", "bound", "unknown"):
                blockers.append("dispatch_not_unambiguously_unbound")
            if root is None or root[3] not in ("reserved", "unknown", "settled"):
                blockers.append("root_budget_occupancy_unavailable")
            run_ids = tuple(sorted({
                value for value in (record.command_id, command.get("run_id"), dispatch[8])
                if type(value) is str
            }))
            linked_runs = 0
            if _has_table(connection, "runs"):
                if run_ids:
                    placeholders = ",".join("?" for _ in run_ids)
                    run_row = _one(connection,
                        f"SELECT count(*) FROM main.runs WHERE owner_id=? AND run_id IN ({placeholders})",
                        (owner_id, *run_ids))
                    linked_runs = run_row[0] if run_row is not None and type(run_row[0]) is int else -1
                if linked_runs != 0:
                    blockers.append("unexpected_run_linkage")
            else:
                linked_runs = -1
                blockers.append("run_authority_unavailable")
            usage_events = _count_for_run_ids(connection, "platform_usage_events", run_ids)
            pending_reservations = _count_for_run_ids(connection, "platform_usage_reservations", run_ids)
            if usage_events is None or pending_reservations is None:
                blockers.append("provider_usage_authority_unavailable")
            elif usage_events != 0 or pending_reservations != 0:
                blockers.append("provider_usage_present")
            elif not provider_zero_authority:
                # Empty provider rows are only an observation.  No command to
                # provider-usage lineage exists, so they cannot authorize zero.
                blockers.append("provider_usage_unverified")
            if record.terminal_proof is not None and not physical_stop_authority:
                # closure_evidence values are artifact references, not an
                # independent process-domain stop authority.
                blockers.append("stored_terminal_proof_not_stop_authority")
            if closure_persistence is not None and not physical_stop_authority:
                # The row is authenticated persistence evidence only. The
                # SQL reader deliberately fixes stop and settlement fields
                # false, so even published closure bytes cannot clear these
                # blockers or release occupancy.
                blockers.append("persisted_closure_not_stop_authority")
            if not publication_verified:
                blockers.append("artifact_publication_unverified")
            blockers.append("occupancy_retained")
            if receipt.journal_state != "succeeded":
                blockers.append("terminal_success_unavailable")
            settlement_ready = bool(settlement_ready and linked_runs == 0
                                    and usage_events == 0 and pending_reservations == 0)
            return FixedTestSettlementAuthorityObservation(
                owner_id, workspace_id, workflow_id, step_key, generation, context_digest,
                command["command_id"], receipt.journal_state, receipt, closure_persistence,
                budget is not None, budget[5] if budget is not None else None,
                capability is not None, capability[6] if capability is not None else None,
                writer_lease is not None, writer_lease[6] if writer_lease is not None else None,
                dispatch[6], root is not None, root[3] if root is not None else None,
                linked_runs, usage_events, pending_reservations,
                physical_stop_authority=physical_stop_authority,
                publication_verified=publication_verified,
                settlement_ready=settlement_ready, settlement_authorized=False,
                occupancy_retained=True, execution_authorized=False,
                blockers=tuple(dict.fromkeys(blockers)),
                trusted_execution_witness=trusted_witness,
                trusted_lineage_digest=trusted_lineage_digest,
            )
        except WorkflowFixedTestSettlementAuthorityError:
            raise
        except (WorkflowPersistenceError, WorkflowValidationError, WorkflowFixedTestClosureError, WorkflowFixedTestReceiptError,
                WorkflowRepositoryError, WorkflowSchemaError,
                WorkflowDagSchemaError,
                sqlite3.Error, TypeError, ValueError, KeyError, AttributeError) as exc:
            raise WorkflowFixedTestSettlementAuthorityError(
                "dag_fixed_test_settlement_authority_unavailable"
            ) from exc


__all__ = [
    "FixedTestSettlementAuthorityObservation",
    "FixedTestSettlementAuthorityReader",
    "WorkflowFixedTestSettlementAuthorityError",
]
