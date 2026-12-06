"""Schema-2 fixed-test control and recovery boundary (default-off).

Cancel and reconciliation can release a completed or proven stopped generation through
the authenticated reader-24 settlement participant and its live publication
barrier.  This boundary never starts or stops a process or writes terminal
state.  No-start and incomplete authority retain occupancy.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from fleet_core.workflow.identity import digest_value, validate_reference
from hub.domain.workflow_fixed_test_settlement import DagFixedTestUsageEvidence
from hub.infrastructure.workflow_fixed_test_delivery import (
    PreparedFixedTestDelivery,
    WorkflowFixedTestDelivery,
)
from hub.infrastructure.workflow_fixed_test_schema import (
    WorkflowFixedTestSchemaError,
    read_contexts_in_writer,
)
from hub.infrastructure.workflow_fixed_test_settlement import (
    FixedTestSettlementRequest,
    WorkflowFixedTestSettlement,
)
from hub.infrastructure.workflow_fixed_test_stopped import PreparedFixedTestStopped
from hub.infrastructure.workflow_repository import (
    WorkflowRepository,
    WorkflowRepositoryError,
)


class WorkflowFixedTestControlError(RuntimeError):
    """Bounded control errors without authority or artifact contents."""


@dataclass(frozen=True, slots=True)
class FixedTestControlRequest:
    """Candidate scope and action; the writer rechecks retained authority."""

    owner_id: str
    workspace_id: str
    workflow_id: str
    step_key: str
    generation: int
    expected_revision: int
    context_digest: str
    dispatch_token: str
    action: Literal["cancel", "reconcile"]
    manual_only: bool = True

    def __post_init__(self) -> None:
        for value in (self.owner_id, self.workspace_id, self.workflow_id, self.step_key, self.dispatch_token):
            try:
                validate_reference(value)
            except Exception as exc:  # normalize the public contract error
                raise WorkflowFixedTestControlError("invalid_dag_fixed_test_control_request") from exc
        try:
            digest_value(self.context_digest)
        except Exception as exc:
            raise WorkflowFixedTestControlError("invalid_dag_fixed_test_control_request") from exc
        if (type(self.generation) is not int or type(self.generation) is bool
                or not 1 <= self.generation <= 9007199254740991
                or type(self.expected_revision) is not int or type(self.expected_revision) is bool
                or not 1 <= self.expected_revision <= 9007199254740991
                or type(self.manual_only) is not bool
                or self.action not in ("cancel", "reconcile")):
            raise WorkflowFixedTestControlError("invalid_dag_fixed_test_control_request")


@dataclass(frozen=True, slots=True)
class FixedTestControlResult:
    """Same-writer control observation; it never grants execution.

    ``unknown`` is deliberately retained when the original NodeJournal or
    retained controller authority is unavailable.  The reason is an
    operational classification only; it is not a proof and cannot be copied
    into a release operation.
    """

    state: Literal["released", "unknown", "stopped"]
    occupancy_retained: bool
    execution_authorized: Literal[False] = False
    reason_code: str = "dag_fixed_test_control_authority_unavailable"
    command_present: bool = False
    command_claimed: bool = False
    outbox_present: bool = False
    dispatch_stage: str | None = None
    journal_receipt_present: bool = False
    physical_stop_authority: bool = False

    def __post_init__(self) -> None:
        if (self.state not in {"released", "unknown", "stopped"}
                or type(self.occupancy_retained) is not bool
                or self.execution_authorized is not False
                or type(self.reason_code) is not str or not self.reason_code
                or type(self.command_present) is not bool
                or type(self.command_claimed) is not bool
                or type(self.outbox_present) is not bool
                or (self.dispatch_stage is not None
                    and self.dispatch_stage not in {"intent", "sending", "bound", "unknown"})
                or type(self.journal_receipt_present) is not bool
                or type(self.physical_stop_authority) is not bool):
            raise WorkflowRepositoryError("invalid_dag_fixed_test_control_result")
        if self.state == "unknown" and self.occupancy_retained is not True:
            raise WorkflowRepositoryError("invalid_dag_fixed_test_control_result")
        if self.state in {"released", "stopped"} and (self.occupancy_retained is not False
                or self.physical_stop_authority is not True):
            raise WorkflowRepositoryError("invalid_dag_fixed_test_control_result")
        if self.physical_stop_authority is True and self.state == "unknown":
            raise WorkflowRepositoryError("invalid_dag_fixed_test_control_result")


class WorkflowFixedTestControl:
    """Original-writer control/recovery authority boundary.

    This slice rereads the durable Hub side of the authority graph in the
    caller's transaction. Completed publication or retained in-flight stop
    evidence requires its original active preparation, and is released by the
    settlement participant on this same writer. No-start and every incomplete
    authority remain ``unknown`` and occupied.
    """

    def __init__(self, repository: WorkflowRepository, *, enabled: bool = False,
                 settlement: WorkflowFixedTestSettlement | None = None) -> None:
        if (type(repository) is not WorkflowRepository or type(enabled) is not bool
                or settlement is not None and (type(settlement) is not WorkflowFixedTestSettlement
                    or settlement.repository is not repository
                    or type(settlement.delivery) is not WorkflowFixedTestDelivery
                    or settlement.delivery.repository is not repository)):
            raise WorkflowRepositoryError("dag_fixed_test_control_configuration_invalid")
        self.repository = repository
        self.enabled = enabled
        self.settlement = settlement

    def control_in_writer(
        self, connection: sqlite3.Connection, request: FixedTestControlRequest, *, now: float,
        prepared: PreparedFixedTestDelivery | PreparedFixedTestStopped | None = None,
    ) -> FixedTestControlResult:
        if type(request) is not FixedTestControlRequest:
            raise WorkflowRepositoryError("invalid_dag_fixed_test_control_request")
        if type(now) not in (int, float) or not 0 <= now <= 253402300799:
            raise WorkflowRepositoryError("invalid_dag_fixed_test_control_time")
        self._guard(connection)
        if not self.enabled:
            raise WorkflowRepositoryError("dag_fixed_test_control_disabled")

        # The context reader is the single source of truth for the admission
        # snapshot, token and command identity.  A missing leaf is an
        # unavailable authority, never permission to release a reservation.
        try:
            records = read_contexts_in_writer(
                connection,
                repository=self.repository,
                owner_id=request.owner_id,
                workflow_id=request.workflow_id,
                step_key=request.step_key,
                generation=request.generation,
                limit=2,
            )
        except (WorkflowFixedTestSchemaError, sqlite3.Error, TypeError, ValueError, KeyError) as exc:
            raise WorkflowRepositoryError("dag_fixed_test_control_unavailable") from exc
        if len(records) != 1:
            raise WorkflowRepositoryError("dag_fixed_test_control_unavailable")
        record = records[0]
        context = record.context
        if (record.owner_id, record.workspace_id, record.workflow_id, record.step_key,
                record.generation, context.context_digest, context.dispatch_token) != (
                    request.owner_id, request.workspace_id, request.workflow_id,
                    request.step_key, request.generation, request.context_digest,
                    request.dispatch_token):
            raise WorkflowRepositoryError("dag_fixed_test_control_scope_conflict")

        key = (request.owner_id, request.workspace_id, request.workflow_id,
               request.step_key, request.generation)
        dispatch = self._one(
            connection,
            "SELECT owner_id,workspace_id,workflow_id,step_key,generation,token,payload_hash,"
            "stage,target_key,binding_kind,binding_id,binding_run_id "
            "FROM main.workflow_dispatches WHERE owner_id=? AND workspace_id=? AND workflow_id=? "
            "AND step_key=? AND generation=?",
            key,
        )
        if dispatch is None:
            raise WorkflowRepositoryError("dag_fixed_test_control_dispatch_unavailable")
        if tuple(dispatch[:7]) != (*key, context.dispatch_token, context.dispatch_payload_hash):
            raise WorkflowRepositoryError("dag_fixed_test_control_dispatch_conflict")
        dispatch_stage = dispatch[7]
        if dispatch[8] != context.node_id:
            raise WorkflowRepositoryError("dag_fixed_test_control_dispatch_conflict")

        command_row = self._one(
            connection,
            "SELECT status,lease_owner,lease_until FROM main.platform_commands "
            "WHERE command_id=? AND owner_id=? AND target_node=? AND resource_id=? LIMIT 2",
            (record.command_id, request.owner_id, context.node_id, request.workspace_id),
        )
        outbox_row = self._one(
            connection,
            "SELECT state,lease_owner,lease_until FROM main.platform_command_outbox "
            "WHERE command_id=? LIMIT 2",
            (record.command_id,),
        )
        claimed = bool(command_row is not None and (
            command_row[1] is not None or command_row[2] is not None
            or command_row[0] in {"leased", "accepted", "running", "succeeded", "failed", "unknown"}
        ))
        receipt_present = False
        if self._table_exists(connection, "platform_node_journal_receipts"):
            receipt_present = self._one(
                connection,
                "SELECT 1 FROM main.platform_node_journal_receipts WHERE command_id=? LIMIT 2",
                (record.command_id,),
                missing_ok=True,
            ) is not None

        # Read all occupancy rows before classifying the result.  Missing or
        # drifting rows are an authority error; no partial release is safe.
        budget = self._one(connection,
            "SELECT settlement,charged_tokens,charged_requests FROM main.workflow_budget_reservations "
            "WHERE owner_id=? AND workspace_id=? AND workflow_id=? AND step_key=? AND generation=?",
            key)
        capability = self._one(connection,
            "SELECT target_key,state,release_evidence_digest FROM main.capability_reservations "
            "WHERE owner_id=? AND workspace_id=? AND workflow_id=? AND step_key=? AND generation=?",
            key)
        lease = self._one(connection,
            "SELECT dispatch_token,state FROM main.workflow_dag_writer_leases "
            "WHERE owner_id=? AND workspace_id=? AND workflow_id=? AND step_key=? AND generation=?",
            key)
        root = self._one(connection,
            "SELECT settlement,charged_tokens,charged_requests FROM main.workflow_dag_root_reservations "
            "WHERE owner_id=? AND workspace_id=? AND workflow_id=?",
            key[:3])
        step = self._one(connection,
            "SELECT state FROM main.workflow_steps WHERE owner_id=? AND workspace_id=? AND workflow_id=? "
            "AND step_key=? AND generation=? AND is_current=1",
            key)
        run = self._one(connection,
            "SELECT revision FROM main.workflow_runs WHERE owner_id=? AND workspace_id=? AND workflow_id=?",
            key[:3])
        if any(row is None for row in (budget, capability, lease, root, step, run)):
            raise WorkflowRepositoryError("dag_fixed_test_control_authority_unavailable")
        if run[0] != request.expected_revision:
            raise WorkflowRepositoryError("dag_fixed_test_control_revision_conflict")
        if (capability[0] != context.node_id or lease[0] != context.dispatch_token
                or capability[1] not in {"held", "isolated", "released"}
                or lease[1] not in {"held", "isolated", "released"}
                or budget[0] not in {"reserved", "unknown", "settled"}
                or root[0] not in {"reserved", "unknown", "settled"}):
            raise WorkflowRepositoryError("dag_fixed_test_control_occupancy_conflict")

        # Both positive paths require an authenticated reader-24 outcome.
        # Settlement owns the complete witness,
        # closure, provider-zero and publication checks, then releases the
        # child/root ledgers, capability and lease under this writer savepoint.
        # A DTO or an expired/transferred preparation barrier cannot pass.
        if prepared is not None:
            if (type(self.settlement) is not WorkflowFixedTestSettlement
                    or self.settlement.repository is not self.repository
                    or type(self.settlement.delivery) is not WorkflowFixedTestDelivery
                    or self.settlement.delivery.repository is not self.repository
                    or type(prepared) not in (PreparedFixedTestDelivery, PreparedFixedTestStopped)):
                raise WorkflowRepositoryError("dag_fixed_test_control_authority_unavailable")
            if type(prepared) is PreparedFixedTestStopped:
                if (prepared.scope != key or prepared.context_digest != request.context_digest
                        or prepared.command_id != record.command_id):
                    raise WorkflowRepositoryError("dag_fixed_test_control_scope_conflict")
                self.settlement.settle_stopped_in_writer(
                    connection, prepared=prepared, now=float(now),
                )
                return FixedTestControlResult(
                    state="stopped", occupancy_retained=False,
                    reason_code="dag_fixed_test_control_authenticated_stopped_released",
                    command_present=command_row is not None, command_claimed=claimed,
                    outbox_present=outbox_row is not None, dispatch_stage=dispatch_stage,
                    journal_receipt_present=receipt_present, physical_stop_authority=True,
                )
            result = prepared.result
            evidence = DagFixedTestUsageEvidence(
                result.terminal_proof, "succeeded", True, True, True, 0, 0, 0, 0,
            )
            settlement_request = FixedTestSettlementRequest(
                request.owner_id, request.workspace_id, request.workflow_id,
                request.step_key, request.generation, request.context_digest,
                record.command_id, evidence,
            )
            self.settlement.settle_in_writer(
                connection, settlement_request, now=float(now), prepared=prepared,
            )
            return FixedTestControlResult(
                state="released", occupancy_retained=False,
                reason_code="dag_fixed_test_control_authenticated_completed_stop_released",
                command_present=command_row is not None, command_claimed=claimed,
                outbox_present=outbox_row is not None, dispatch_stage=dispatch_stage,
                journal_receipt_present=receipt_present, physical_stop_authority=True,
            )

        # Released rows are accepted above only for authenticated settlement
        # replay.  Without that replay authority, avoid reporting them as held.
        if capability[1] == "released" or lease[1] == "released" or budget[0] == "settled":
            raise WorkflowRepositoryError("dag_fixed_test_control_authority_unavailable")

        # A missing command/outbox and dispatch intent are only a *candidate*
        # no-start shape.  No durable original-writer no-start proof exists;
        # absence cannot prove that a NodeJournal claim never happened.
        if command_row is not None or outbox_row is not None or dispatch_stage != "intent":
            reason_code = "dag_fixed_test_control_execution_unresolved"
        elif receipt_present:
            reason_code = "dag_fixed_test_control_physical_stop_authority_unavailable"
        else:
            reason_code = "dag_fixed_test_control_no_start_authority_unavailable"
        return FixedTestControlResult(
            state="unknown",
            occupancy_retained=True,
            reason_code=reason_code,
            command_present=command_row is not None,
            command_claimed=claimed,
            outbox_present=outbox_row is not None,
            dispatch_stage=dispatch_stage,
            journal_receipt_present=receipt_present,
        )

    @staticmethod
    def _one(connection: sqlite3.Connection, sql: str, parameters=(), *, missing_ok: bool = False):
        rows = connection.execute(sql, parameters).fetchmany(2)
        if len(rows) > 1:
            raise WorkflowRepositoryError("dag_fixed_test_control_authority_ambiguous")
        if not rows and not missing_ok:
            return None
        return rows[0] if rows else None

    @staticmethod
    def _table_exists(connection: sqlite3.Connection, table: str) -> bool:
        row = connection.execute(
            "SELECT 1 FROM main.sqlite_schema WHERE type='table' AND name=? LIMIT 2", (table,)
        ).fetchone()
        return row is not None

    def _guard(self, connection: sqlite3.Connection) -> None:
        if (type(connection) is not sqlite3.Connection or not connection.in_transaction
                or connection.row_factory not in (None, sqlite3.Row)
                or connection.text_factory is not str):
            raise WorkflowRepositoryError("dag_fixed_test_control_transaction_invalid")
        cursor = connection.cursor()
        try:
            cursor.row_factory = None
            databases = cursor.execute("PRAGMA database_list").fetchall()
            main = [row[2] for row in databases if row[1] == "main"]
            foreign_keys = cursor.execute("PRAGMA foreign_keys").fetchone()
            query_only = cursor.execute("PRAGMA query_only").fetchone()
        finally:
            cursor.close()
        if (len(main) != 1 or not main[0] or Path(main[0]).resolve() != self.repository.db_path
                or {row[1] for row in databases} != {"main"}
                or foreign_keys != (1,) or query_only != (0,)):
            raise WorkflowRepositoryError("dag_fixed_test_control_transaction_invalid")


__all__ = ["FixedTestControlRequest", "FixedTestControlResult", "WorkflowFixedTestControl", "WorkflowFixedTestControlError"]
