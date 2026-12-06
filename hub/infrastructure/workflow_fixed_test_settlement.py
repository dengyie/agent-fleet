"""Reader-24 settlement of original authenticated fixed-test execution.

The producer witness, receipt, closure, qualification history and live artifact
publication barrier are rechecked before atomically settling original ledgers.
Legacy DTO-only callers retain occupancy. Coordinator terminal state belongs
to the enclosing transaction and is never written by this participant.
"""
from __future__ import annotations

import hashlib
import math
import sqlite3
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

from hub.domain.workflow_errors import WorkflowPersistenceError
from fleet_core.workflow.dag_fixed_test_contract import DagFixedTestTerminalProof
from fleet_core.workflow.dag_fixed_test_contract import DagAdmittedTestContext
from fleet_core.workflow.errors import WorkflowValidationError
from fleet_core.workflow.identity import canonical_digest, canonical_json, digest_value, validate_reference
from hub.domain.workflow_fixed_test_settlement import DagFixedTestUsageEvidence
from hub.infrastructure.workflow_fixed_test_closure import (
    AuthenticatedFixedTestClosureInput,
    FixedTestClosureAuthorityObservation,
    WorkflowFixedTestClosureError,
    read_authenticated_fixed_test_closure,
)
from hub.infrastructure.workflow_repository import (
    WorkflowRepository,
    WorkflowRepositoryError,
)
from hub.infrastructure.workflow_fixed_test_delivery import PreparedFixedTestDelivery, WorkflowFixedTestDelivery
from hub.infrastructure.workflow_fixed_test_settlement_reader import (
    FixedTestSettlementAuthorityReader,
)


class WorkflowFixedTestSettlementError(WorkflowPersistenceError):
    """Bounded settlement errors; SQL, command and artifact details are omitted."""


def _writer_guard(connection: sqlite3.Connection, repository: WorkflowRepository) -> None:
    """Require the caller's original, writable SQLite transaction."""
    if (type(connection) is not sqlite3.Connection or not connection.in_transaction
            or connection.row_factory not in (None, sqlite3.Row)
            or connection.text_factory is not str):
        raise WorkflowFixedTestSettlementError(
            "dag_fixed_test_settlement_transaction_invalid"
        )
    if type(repository) is not WorkflowRepository:
        raise WorkflowFixedTestSettlementError(
            "dag_fixed_test_settlement_repository_invalid"
        )
    try:
        cursor = connection.cursor()
        try:
            cursor.row_factory = None
            databases = cursor.execute("PRAGMA database_list").fetchall()
            main = [row[2] for row in databases if row[1] == "main"]
            foreign_keys = cursor.execute("PRAGMA foreign_keys").fetchone()
            query_only = cursor.execute("PRAGMA query_only").fetchone()
            if (len(main) != 1 or not main[0]
                    or repository.db_path != Path(main[0]).resolve()
                    or {row[1] for row in databases} != {"main"}
                    or foreign_keys != (1,) or query_only != (0,)):
                raise WorkflowFixedTestSettlementError(
                    "dag_fixed_test_settlement_transaction_invalid"
                )
        finally:
            cursor.close()
    except WorkflowFixedTestSettlementError:
        raise
    except (OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
        raise WorkflowFixedTestSettlementError(
            "dag_fixed_test_settlement_transaction_invalid"
        ) from exc


@dataclass(frozen=True, slots=True)
class FixedTestSettlementRequest:
    """All facts a future writer must bind to original authorities.

    ``evidence`` is a pure validator input only.  It is not trusted receipt or
    stop authority; the implementation must re-read the command, context,
    publication and Node journal from the same original writer transaction.
    """

    owner_id: str
    workspace_id: str
    workflow_id: str
    step_key: str
    generation: int
    context_digest: str
    command_id: str
    evidence: DagFixedTestUsageEvidence


@dataclass(frozen=True, slots=True)
class FixedTestSettlementResult:
    """The only positive result shape permitted by the fixed-test contract."""

    child_settlement: Literal["settled"]
    child_tokens: Literal[0]
    child_requests: Literal[0]
    root_settlement: Literal["reserved", "unknown", "settled"]
    execution_authorized: Literal[False] = False


@dataclass(frozen=True, slots=True)
class FixedTestSettlementClosureObservation:
    """Pure candidate facts for a future same-writer projector.

    This value records that the closure reader accepted one authenticated
    receipt-bound envelope.  It deliberately does not claim physical stop,
    settlement, execution permission, or a provider ledger transition.
    """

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
    child_tokens: Literal[0]
    child_requests: Literal[0]
    settlement_ready: Literal[False]
    settlement_authorized: Literal[False]
    execution_authorized: Literal[False]
    physical_stop_authority: Literal[False]
    occupancy_retained: Literal[True]
    blockers: tuple[str, ...]

    def __post_init__(self) -> None:
        if any(type(value) is not str or not value for value in (
                self.owner_id, self.workspace_id, self.workflow_id, self.step_key,
                self.command_id, self.receipt_digest, self.closure_digest, self.context_digest)):
            raise WorkflowFixedTestSettlementError(
                "dag_fixed_test_settlement_observation_invalid"
            )
        if type(self.generation) is not int or type(self.generation) is bool or self.generation < 1:
            raise WorkflowFixedTestSettlementError(
                "dag_fixed_test_settlement_observation_invalid"
            )
        if type(self.closure_size) is not int or type(self.closure_size) is bool or self.closure_size < 1:
            raise WorkflowFixedTestSettlementError(
                "dag_fixed_test_settlement_observation_invalid"
            )
        if any(type(value) is not int or value != 0 for value in (self.child_tokens, self.child_requests)):
            raise WorkflowFixedTestSettlementError(
                "dag_fixed_test_settlement_observation_invalid"
            )
        if (self.settlement_ready is not False or self.settlement_authorized is not False
                or self.execution_authorized is not False or self.physical_stop_authority is not False
                or self.occupancy_retained is not True):
            raise WorkflowFixedTestSettlementError(
                "dag_fixed_test_settlement_observation_invalid"
            )
        if (type(self.blockers) is not tuple or not self.blockers
                or any(type(item) is not str or not item for item in self.blockers)):
            raise WorkflowFixedTestSettlementError(
                "dag_fixed_test_settlement_observation_invalid"
            )


def _closure_identity_conflict(
    request: FixedTestSettlementRequest,
    evidence: DagFixedTestUsageEvidence,
    closure_input: AuthenticatedFixedTestClosureInput,
    closure: FixedTestClosureAuthorityObservation,
) -> None:
    proof = evidence.proof
    if (closure.owner_id, closure.workspace_id, closure.workflow_id, closure.step_key,
            closure.generation, closure.context_digest, closure.command_id) != (
            request.owner_id, request.workspace_id, request.workflow_id, request.step_key,
            request.generation, request.context_digest, request.command_id):
        raise WorkflowFixedTestSettlementError(
            "dag_fixed_test_settlement_closure_identity_conflict"
        )
    if (proof.proof_digest != closure_input.terminal_proof.proof_digest
            or proof.command_id != closure.command_id
            or proof.context_digest != closure.context_digest):
        raise WorkflowFixedTestSettlementError(
            "dag_fixed_test_settlement_closure_proof_conflict"
        )


def observe_fixed_test_settlement_closure(
    request: FixedTestSettlementRequest,
    closure_input: AuthenticatedFixedTestClosureInput,
    *,
    prior_closure_digests: tuple[str, ...] = (),
) -> FixedTestSettlementClosureObservation:
    """Consume the pure closure reader without performing settlement.

    The caller owns the future receipt transaction and must supply its
    already-authenticated receipt/context/proof plus closure row.  This
    function performs no SQL, filesystem access, provider call, or writer
    mutation.  It is a candidate observation only; the real projector remains
    unavailable until stop/publication and whole-history authority are wired.
    """

    if type(request) is not FixedTestSettlementRequest:
        raise WorkflowFixedTestSettlementError(
            "dag_fixed_test_settlement_request_invalid"
        )
    if type(closure_input) is not AuthenticatedFixedTestClosureInput:
        raise WorkflowFixedTestSettlementError(
            "dag_fixed_test_settlement_closure_input_invalid"
        )
    try:
        DagFixedTestUsageEvidence.__post_init__(request.evidence)
        if type(request.evidence.proof) is not DagFixedTestTerminalProof:
            raise WorkflowFixedTestSettlementError(
                "dag_fixed_test_settlement_proof_invalid"
            )
        DagAdmittedTestContext.__post_init__(closure_input.context)
        observation = read_authenticated_fixed_test_closure(
            closure_input, prior_closure_digests=prior_closure_digests
        )
        _closure_identity_conflict(request, request.evidence, closure_input, observation)
    except WorkflowFixedTestSettlementError:
        raise
    except WorkflowFixedTestClosureError as exc:
        raise WorkflowFixedTestSettlementError(exc.code) from exc
    except (AttributeError, TypeError, ValueError) as exc:
        raise WorkflowFixedTestSettlementError(
            "dag_fixed_test_settlement_closure_unavailable"
        ) from exc
    return FixedTestSettlementClosureObservation(
        observation.owner_id, observation.workspace_id, observation.workflow_id,
        observation.step_key, observation.generation, observation.context_digest,
        observation.command_id, observation.receipt_digest, observation.closure_digest,
        observation.closure_size, 0, 0, False, False, False, False, True,
        ("physical_stop_authority_unavailable",
         "artifact_publication_unverified",
         "settlement_projector_unavailable",
         "occupancy_retained"),
    )


class WorkflowFixedTestSettlement:
    """Default-off participant; the caller owns publication and terminal state."""

    def __init__(self, repository: WorkflowRepository, *, enabled: bool = False,
                 delivery: WorkflowFixedTestDelivery | None = None) -> None:
        if (type(repository) is not WorkflowRepository or type(enabled) is not bool
                or delivery is not None and (type(delivery) is not WorkflowFixedTestDelivery
                    or delivery.repository is not repository)):
            raise WorkflowRepositoryError("dag_fixed_test_settlement_configuration_invalid")
        self.repository, self.enabled, self.delivery = repository, enabled, delivery
        from .workflow_fixed_test_stopped import FixedTestStoppedPreparation
        self._stopped = FixedTestStoppedPreparation(self)

    def settle_in_writer(
        self, connection: sqlite3.Connection, request: FixedTestSettlementRequest, *,
        now: float, prepared: PreparedFixedTestDelivery | None = None,
    ) -> FixedTestSettlementResult:
        """Recheck source authority and settle under a caller-owned savepoint.

        The caller must hold ``delivery.prepare_publication`` across this
        transaction, publish the outputs and project the step terminal state
        first. Neither SQL status nor candidate booleans stand in for evidence.
        """
        if not self.enabled:
            raise WorkflowFixedTestSettlementError("dag_fixed_test_settlement_disabled")
        _writer_guard(connection, self.repository)
        try:
            if type(request) is not FixedTestSettlementRequest:
                raise ValueError("request type")
            if (type(now) not in (int, float) or not math.isfinite(now)
                    or not 0 <= now <= 253402300799):
                raise ValueError("time")
            for value in (request.owner_id, request.workspace_id, request.workflow_id,
                          request.step_key, request.command_id):
                validate_reference(value)
            digest_value(request.context_digest)
            if type(request.generation) is not int or not 1 <= request.generation <= 9007199254740991:
                raise ValueError("generation")
            if type(request.evidence) is not DagFixedTestUsageEvidence:
                raise ValueError("evidence type")
            request.evidence.__post_init__()
        except (WorkflowValidationError, AttributeError, TypeError, ValueError) as exc:
            raise WorkflowFixedTestSettlementError("dag_fixed_test_settlement_request_invalid") from exc
        try:
            authority = FixedTestSettlementAuthorityReader(self.repository).read_in_writer(
                connection, owner_id=request.owner_id, workspace_id=request.workspace_id,
                workflow_id=request.workflow_id, step_key=request.step_key,
                generation=request.generation, context_digest=request.context_digest,
            )
            if authority.command_id != request.command_id:
                raise WorkflowFixedTestSettlementError("dag_fixed_test_settlement_command_conflict")
            if (not authority.settlement_ready or authority.command_state != "succeeded"
                    or authority.trusted_execution_witness is None
                    or authority.closure_persistence is None
                    or authority.closure_persistence.publication_state != "published"):
                raise WorkflowRepositoryError("dag_fixed_test_settlement_unavailable")
            if self.delivery is None or type(prepared) is not PreparedFixedTestDelivery:
                raise WorkflowRepositoryError("dag_fixed_test_settlement_unavailable")
            # This original participant checks the active barrier, producer
            # HMAC, receipt/source bytes and persisted report/JUnit/evidence.
            self.delivery.verify_published_in_writer(connection, prepared)
            scope = (request.owner_id, request.workspace_id, request.workflow_id,
                     request.step_key, request.generation)
            dr = prepared.request
            if ((dr.owner_id, dr.workspace_id, dr.workflow_id, dr.step_key, dr.generation) != scope
                    or dr.context_digest != request.context_digest
                    or prepared.command_id != request.command_id
                    or prepared.journal_receipt_digest != authority.journal_receipt.receipt_digest
                    or request.evidence.proof != prepared.result.terminal_proof):
                raise WorkflowFixedTestSettlementError("dag_fixed_test_settlement_proof_conflict")
            witness = authority.trusted_execution_witness
            if witness.identity.execution_result_digest != prepared.result.execution_result_digest:
                raise WorkflowFixedTestSettlementError("dag_fixed_test_settlement_witness_conflict")
            token, request_digest, receipt_bytes = self._identity(scope, request.context_digest,
                request.command_id, authority, prepared.request_digest,
                prepared.result.terminal_proof.proof_digest)
            return self._project(connection, request, prepared, witness, scope, token,
                                 request_digest, receipt_bytes, float(now))
        except (WorkflowFixedTestSettlementError, WorkflowRepositoryError):
            raise
        except (WorkflowPersistenceError, WorkflowValidationError, sqlite3.Error,
                AttributeError, KeyError, TypeError, ValueError) as exc:
            raise WorkflowRepositoryError("dag_fixed_test_settlement_unavailable") from exc

    def prepare_stopped(self, **scope):
        return self._stopped.prepare(**scope)

    def settle_stopped_in_writer(self, connection, *, prepared, now):
        if not self.enabled:
            raise WorkflowFixedTestSettlementError("dag_fixed_test_settlement_disabled")
        _writer_guard(connection, self.repository)
        if type(now) not in (int, float) or not math.isfinite(now) or not 0 <= now <= 253402300799:
            raise WorkflowFixedTestSettlementError("dag_fixed_test_settlement_request_invalid")
        try:
            fresh, context, request, authority = self._stopped.verify(connection, prepared)
            from types import SimpleNamespace
            request = SimpleNamespace(command_id=fresh.command_id)
            token, digest, receipt = self._identity(fresh.scope, fresh.context_digest,
                fresh.command_id, authority, fresh.request_digest, fresh.result.terminal_proof.proof_digest)
            return self._project(connection, request, prepared, authority.trusted_execution_witness,
                                 fresh.scope, token, digest, receipt, float(now))
        except (WorkflowFixedTestSettlementError, WorkflowRepositoryError):
            raise
        except (WorkflowPersistenceError, WorkflowValidationError, sqlite3.Error,
                AttributeError, KeyError, TypeError, ValueError) as exc:
            raise WorkflowRepositoryError("dag_fixed_test_settlement_unavailable") from exc

    @staticmethod
    def _identity(scope, context_digest, command_id, authority, publication_digest, proof_digest):
        witness = authority.trusted_execution_witness
        request_digest = canonical_digest({
            "operation": "dag-fixed-test-settlement-v1", "scope": list(scope),
            "context_digest": context_digest, "command_id": command_id,
            "receipt_digest": authority.journal_receipt.receipt_digest,
            "witness_digest": witness.witness_digest,
            "closure_digest": authority.closure_persistence.snapshot.closure_digest,
            "publication_digest": publication_digest, "proof_digest": proof_digest,
        })
        token = "settlement:" + canonical_digest({
            "operation": "dag-fixed-test", "dispatch_token": witness.identity.dispatch_token,
        })
        receipt_bytes = canonical_json({"version": 1, "request_digest": request_digest,
            "command_id": command_id, "child_tokens": 0, "child_requests": 0})
        return token, request_digest, receipt_bytes

    def verify_released_in_writer(self, connection, *, owner_id, workflow_id, step_key, generation):
        """Verify retained release history before another admission reuses a slot.

        This only checks a previously committed settlement. It cannot create a
        release or substitute for the live publication barrier required by the
        settlement writer. Current Node qualification remains admission-owned.
        """
        from fleet_core.workflow.dag_fixed_test_codec import DagFixedTestRequest
        from fleet_core.workflow.dag_fixed_test_stopped import DagFixedTestStoppedResult, parse_dag_fixed_test_outcome
        from types import SimpleNamespace
        from hub.domain.workflow_delivery import DeliveryEvidence, DeliveryRecord
        from hub.infrastructure.workflow_fixed_test_delivery import FixedTestDeliveryRequest
        from hub.infrastructure.workflow_fixed_test_receipt import _command_row
        from hub.infrastructure.workflow_fixed_test_schema import read_contexts_in_writer
        from hub.infrastructure.workflow_dag_budget import WorkflowDagBudgetReader
        from hub.domain.workflow_dag_budget import _validate_inventory

        _writer_guard(connection, self.repository)
        try:
            records = read_contexts_in_writer(connection, repository=self.repository,
                owner_id=owner_id, workflow_id=workflow_id, step_key=step_key, generation=generation, limit=2)
            if len(records) != 1 or records[0].terminal_proof is None:
                raise WorkflowRepositoryError("dag_fixed_test_settlement_release_unverified")
            record, context = records[0], records[0].context
            key = (owner_id, record.workspace_id, workflow_id, step_key, generation)
            authority = FixedTestSettlementAuthorityReader(self.repository).read_in_writer(
                connection, owner_id=owner_id, workspace_id=record.workspace_id,
                workflow_id=workflow_id, step_key=step_key, generation=generation,
                context_digest=context.context_digest)
            if not authority.settlement_ready or authority.trusted_execution_witness is None:
                raise WorkflowRepositoryError("dag_fixed_test_settlement_release_unverified")
            command = _command_row(connection, record.command_id)
            result = parse_dag_fixed_test_outcome(canonical_json(command["result"]["result"]),
                request=DagFixedTestRequest.from_context(context))
            if result.terminal_proof != record.terminal_proof:
                raise WorkflowRepositoryError("dag_fixed_test_settlement_terminal_proof_conflict")
            if type(result) is DagFixedTestStoppedResult:
                from .workflow_fixed_test_stopped import verify_stopped_history
                verify_stopped_history(self, connection, context=context, result=result,
                    command=command, authority=authority)
                return
            publication = self._operation(connection, key,
                WorkflowFixedTestDelivery._operation_token(context))
            digest_value(publication[1])
            delivery_receipt = WorkflowFixedTestDelivery._decode_receipt(publication[2])
            outputs = {item.output_key: item for item in delivery_receipt.outputs}
            for output_key, raw in (("test_report", result.test_result.raw_report), ("junit", result.test_result.junit)):
                artifact = outputs[output_key].artifact
                if (outputs[output_key].kind != "artifact"
                        or (artifact.sha256, artifact.size) != (hashlib.sha256(raw).hexdigest(), len(raw))):
                    raise WorkflowRepositoryError("dag_fixed_test_settlement_release_unverified")
            evidence = DeliveryEvidence("test-report@1", "passed" if result.test_result.passed else "failed",
                "dag-fixed-test:" + canonical_digest({"command_id": record.command_id,
                    "context_digest": context.context_digest, "result_digest": result.execution_result_digest}),
                outputs["test_report"].artifact, hashlib.sha256(result.test_result.raw_report).hexdigest())
            pin = next((p for p in context.producer_pins if p.ref_key == context.source_input.ref_key), None)
            delivered = DeliveryRecord(result.subject_digest, delivery_receipt.outputs,
                evidence=evidence, source_generation=pin.generation if pin else None)
            delivery_request = FixedTestDeliveryRequest(*key, context.context_digest,
                context.source_subject_digest, context.source_input.reference, record.terminal_proof, delivered)
            reader = WorkflowFixedTestDelivery(self.repository)
            source_rows = reader._source_rows(connection, delivery_request, context)
            publication_digest = canonical_digest({"context_digest": context.context_digest,
                "command_id": record.command_id, "command_result_digest": hashlib.sha256(canonical_json(command["result"])).hexdigest(),
                "journal_receipt_digest": authority.journal_receipt.receipt_digest,
                "source_revision_digest": result.source_revision_digest, "subject_digest": result.subject_digest,
                "source_generation": delivered.source_generation,
                "source_authority": [list(item) for item in source_rows],
                "outputs": [{"key": item.output_key, "artifact_id": item.artifact.artifact_id,
                             "sha256": item.artifact.sha256, "size": item.artifact.size} for item in delivered.outputs]})
            # A historical projection, never a PreparedFixedTestDelivery: it
            # cannot pass either live barrier or authorise any mutation.
            reader._published(connection, SimpleNamespace(request=delivery_request,
                record=delivered, request_digest=publication_digest), context, required=True)
            token, digest, receipt_bytes = self._identity(key, context.context_digest,
                record.command_id, authority, publication_digest, record.terminal_proof.proof_digest)
            operation = self._operation(connection, key, token)
            if publication[0] != record.workspace_id or operation != (record.workspace_id, digest, receipt_bytes):
                raise WorkflowRepositoryError("dag_fixed_test_settlement_replay_conflict")
            inventory = WorkflowDagBudgetReader(self.repository)._inventory(connection, owner_id, workflow_id)
            rows, _, _ = _validate_inventory(inventory)
            budget = next((b for b in inventory.step_budgets
                if (b.step_key, b.generation) == (step_key, generation)), None)
            cap = self._one(connection,
                "SELECT target_key,state,release_evidence_digest FROM main.capability_reservations "
                "WHERE owner_id=? AND workspace_id=? AND workflow_id=? AND step_key=? AND generation=?", key)
            lease = self._one(connection,
                "SELECT dispatch_token,state FROM main.workflow_dag_writer_leases "
                "WHERE owner_id=? AND workspace_id=? AND workflow_id=? AND step_key=? AND generation=?", key)
            root = inventory.root_budget
            expected_state = "succeeded" if result.test_result.passed else "failed"
            if (budget is None or root is None
                    or (budget.settlement, budget.charged_tokens, budget.charged_requests) != ("settled", 0, 0)
                    or cap != (context.node_id, "released", digest)
                    or lease != (context.dispatch_token, "released")
                    or rows[(step_key, generation)].step.state != expected_state
                    or (root.charged_tokens, root.charged_requests, root.settlement) != self._root_projection(inventory)):
                raise WorkflowRepositoryError("dag_fixed_test_settlement_release_unverified")
        except WorkflowRepositoryError:
            raise
        except (WorkflowPersistenceError, WorkflowValidationError, sqlite3.Error,
                AttributeError, KeyError, TypeError, ValueError) as exc:
            raise WorkflowRepositoryError("dag_fixed_test_settlement_release_unverified") from exc

    def _operation(self, connection, key, token):
        return self._one(connection,
            "SELECT CASE WHEN typeof(workspace_id)='text' AND length(CAST(workspace_id AS BLOB)) BETWEEN 1 AND 128 "
            "THEN workspace_id END, CASE WHEN typeof(request_digest)='text' AND length(request_digest)=64 THEN request_digest END, "
            "CASE WHEN typeof(receipt)='blob' AND length(receipt) BETWEEN 1 AND 16384 THEN receipt END "
            "FROM main.workflow_operations WHERE owner_id=? AND workflow_id=? AND client_token=?",
            (key[0], key[2], token))

    @staticmethod
    def _one(connection, sql, params):
        cursor = connection.cursor()
        try:
            cursor.row_factory = None
            rows = cursor.execute(sql + " LIMIT 2", params).fetchmany(2)
        finally:
            cursor.close()
        if len(rows) != 1:
            raise WorkflowRepositoryError("dag_fixed_test_settlement_occupancy_unavailable")
        return rows[0]

    def _project(self, connection, request, prepared, witness, key, token, digest, receipt_bytes, now):
        from hub.infrastructure.workflow_dag_budget import WorkflowDagBudgetReader
        from hub.domain.workflow_dag_budget import _validate_inventory

        # This existing bounded reader checks every retained generation,
        # dispatch and child budget against the immutable DAG definition.
        inventory = WorkflowDagBudgetReader(self.repository)._inventory(connection, key[0], key[2])
        rows, declared, current = _validate_inventory(inventory)
        target = (key[3], key[4])
        budgets = {(b.step_key, b.generation): b for b in inventory.step_budgets}
        budget = budgets.get(target)
        root = inventory.root_budget
        if (budget is None or root is None or current.get(key[3]) != key[4]
                or budget.child_request_id is not None
                or (budget.reserved_tokens, budget.reserved_requests) != (0, 0)
                or budget.settlement not in {"reserved", "settled"}
                or inventory.active_checks):
            raise WorkflowRepositoryError("dag_fixed_test_settlement_occupancy_conflict")
        from fleet_core.workflow.dag_fixed_test_stopped import DagFixedTestStoppedResult
        expected_state = ("cancelled" if prepared.result.terminal_reason == "cancelled" else "failed") \
            if type(prepared.result) is DagFixedTestStoppedResult else \
            ("succeeded" if prepared.result.test_result.passed else "failed")
        if rows[target].step.state != expected_state:
            raise WorkflowRepositoryError("dag_fixed_test_settlement_terminal_projection_required")
        if (type(prepared.result) is DagFixedTestStoppedResult
                and (rows[target].step.validation_state, rows[target].step.reason_code) != (
                    "inconclusive", "dag_fixed_test_" + prepared.result.terminal_reason)):
            raise WorkflowRepositoryError("dag_fixed_test_settlement_terminal_projection_required")
        dispatch = next(d for d in inventory.dispatches if (d.step_key, d.generation) == target)
        if (dispatch.stage not in {"intent", "sending", "bound"}
                or dispatch.target_key != witness.identity.node_id
                or dispatch.token != witness.identity.dispatch_token
                or dispatch.binding is not None and (dispatch.binding.kind != "external"
                    or dispatch.binding.execution_id != request.command_id
                    or dispatch.binding.run_id is not None)):
            raise WorkflowRepositoryError("dag_fixed_test_settlement_dispatch_conflict")
        mode = self._one(connection,
            "SELECT admission_mode FROM main.workflow_schema_meta WHERE singleton=?", (1,))[0]
        if mode != "open":
            raise WorkflowRepositoryError("dag_fixed_test_settlement_frozen")
        cap = self._one(connection,
            "SELECT target_key,state,release_evidence_digest FROM main.capability_reservations "
            "WHERE owner_id=? AND workspace_id=? AND workflow_id=? AND step_key=? AND generation=?", key)
        lease = self._one(connection,
            "SELECT dispatch_token,state FROM main.workflow_dag_writer_leases "
            "WHERE owner_id=? AND workspace_id=? AND workflow_id=? AND step_key=? AND generation=?", key)
        if cap[0] != witness.identity.node_id or lease[0] != witness.identity.dispatch_token:
            raise WorkflowRepositoryError("dag_fixed_test_settlement_occupancy_conflict")
        prior = connection.execute(
            "SELECT CASE WHEN typeof(workspace_id)='text' AND length(CAST(workspace_id AS BLOB)) BETWEEN 1 AND 128 "
            "THEN workspace_id END, CASE WHEN typeof(request_digest)='text' AND length(request_digest)=64 THEN request_digest END, "
            "CASE WHEN typeof(receipt)='blob' AND length(receipt) BETWEEN 1 AND 16384 THEN receipt END "
            "FROM main.workflow_operations WHERE owner_id=? AND workflow_id=? AND client_token=? LIMIT 2",
            (key[0], key[2], token)).fetchall()
        proof_bytes = prepared.result.terminal_proof.canonical_bytes
        proof_digest = prepared.result.terminal_proof.proof_digest
        stored_proof = self._one(connection,
            "SELECT terminal_proof_snapshot,terminal_proof_digest "
            "FROM main.workflow_fixed_test_contexts "
            "WHERE owner_id=? AND workspace_id=? AND workflow_id=? AND step_key=? AND generation=?", key)
        original_projection = self._root_projection(inventory)
        if (root.charged_tokens, root.charged_requests, root.settlement) != original_projection:
            raise WorkflowRepositoryError("dag_fixed_test_settlement_root_conflict")
        if prior:
            if (len(prior) != 1 or tuple(prior[0]) != (key[1], digest, receipt_bytes)
                    or (budget.settlement, budget.charged_tokens, budget.charged_requests) != ("settled", 0, 0)
                    or cap[1:] != ("released", digest) or lease[1] != "released"
                    or stored_proof != (proof_bytes, proof_digest)):
                raise WorkflowRepositoryError("dag_fixed_test_settlement_replay_conflict")
            return FixedTestSettlementResult("settled", 0, 0, root.settlement)
        if (budget.settlement != "reserved" or budget.charged_tokens is not None
                or budget.charged_requests is not None or cap[1:] != ("held", None) or lease[1] != "held"
                or stored_proof != (None, None)):
            raise WorkflowRepositoryError("dag_fixed_test_settlement_occupancy_conflict")
        next_budget = replace(budget, settlement="settled", charged_tokens=0, charged_requests=0)
        next_inventory = replace(inventory, step_budgets=tuple(
            next_budget if (b.step_key, b.generation) == target else b for b in inventory.step_budgets))
        tokens, requests, state = self._root_projection(next_inventory)
        if tokens > root.max_tokens or requests > root.max_requests:
            raise WorkflowRepositoryError("dag_fixed_test_settlement_budget_overrun")
        with self.repository._connection(connection) as writer:
            mutations = (
                ("UPDATE main.workflow_fixed_test_contexts SET terminal_proof_snapshot=?,terminal_proof_digest=? "
                 "WHERE owner_id=? AND workspace_id=? AND workflow_id=? AND step_key=? AND generation=? "
                 "AND terminal_proof_snapshot IS NULL AND terminal_proof_digest IS NULL",
                 (proof_bytes, proof_digest, *key)),
                ("UPDATE main.workflow_budget_reservations SET settlement='settled',charged_tokens=0,charged_requests=0,updated_at=? "
                 "WHERE owner_id=? AND workspace_id=? AND workflow_id=? AND step_key=? AND generation=? AND settlement='reserved'", (now, *key)),
                ("UPDATE main.capability_reservations SET state='released',release_evidence_digest=?,updated_at=? "
                 "WHERE owner_id=? AND workspace_id=? AND workflow_id=? AND step_key=? AND generation=? AND state='held'", (digest, now, *key)),
                ("UPDATE main.workflow_dag_writer_leases SET state='released' WHERE owner_id=? AND workspace_id=? "
                 "AND workflow_id=? AND step_key=? AND generation=? AND state='held'", key),
                ("UPDATE main.workflow_dag_root_reservations SET charged_tokens=?,charged_requests=?,settlement=? "
                 "WHERE owner_id=? AND workspace_id=? AND workflow_id=?", (tokens, requests, state, *key[:3])),
                ("INSERT INTO main.workflow_operations(owner_id,workspace_id,workflow_id,client_token,request_digest,receipt,created_at) "
                 "VALUES(?,?,?,?,?,?,?)", (*key[:3], token, digest, receipt_bytes, now)),
            )
            for sql, parameters in mutations:
                if writer.execute(sql, parameters).rowcount != 1:
                    raise WorkflowRepositoryError("dag_fixed_test_settlement_write_conflict")
        return FixedTestSettlementResult("settled", 0, 0, state)

    @staticmethod
    def _root_projection(inventory):
        tokens = sum(b.charged_tokens or 0 for b in inventory.step_budgets)
        requests = sum(b.charged_requests or 0 for b in inventory.step_budgets)
        if tokens > 9007199254740991 or requests > 9007199254740991:
            raise WorkflowRepositoryError("dag_fixed_test_settlement_budget_overflow")
        if any(b.settlement == "unknown" for b in inventory.step_budgets):
            state = "unknown"
        elif (all(b.settlement == "settled" for b in inventory.step_budgets)
                and all(r.step.state in {"succeeded", "failed", "cancelled"}
                        for r in inventory.generations if r.is_current)):
            state = "settled"
        else:
            state = "reserved"
        return tokens, requests, state


__all__ = [
    "FixedTestSettlementRequest", "FixedTestSettlementResult", "WorkflowFixedTestSettlement",
    "WorkflowFixedTestSettlementError", "FixedTestSettlementClosureObservation",
    "observe_fixed_test_settlement_closure",
]
