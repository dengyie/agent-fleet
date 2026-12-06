"""Original-writer terminal consumer for authenticated fixed-test Commands.

The terminal path is deliberately a small coordinator-owned adapter.  It
prepares report/JUnit references while the ArtifactStore snapshot barrier is
held, then re-enters the original Workflow writer and performs publication,
terminal projection and reader-24 settlement in one savepoint.
"""
from __future__ import annotations

import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Callable

from fleet_core.workflow.dag_fixed_test_codec import (
    DagFixedTestRequest,
)
from fleet_core.workflow.dag_fixed_test_contract import RegisteredDagFixedTest
from fleet_core.workflow.dag_fixed_test_stopped import DagFixedTestStoppedResult, parse_dag_fixed_test_outcome
from fleet_core.workflow.identity import canonical_digest, canonical_json
from hub.domain.workflow_delivery import DeliveryOutput, DeliveryRecord
from hub.domain.workflow_fixed_test_settlement import DagFixedTestUsageEvidence
from hub.domain.workflow_errors import WorkflowPersistenceError
from hub.infrastructure.workflow_fixed_test_delivery import (
    FixedTestDeliveryRequest, WorkflowFixedTestDelivery,
)
from hub.infrastructure.workflow_fixed_test_settlement import (
    FixedTestSettlementRequest, WorkflowFixedTestSettlement,
)
from hub.domain.workflow_dag_execution_facts import project_execution_facts
from hub.infrastructure.workflow_dag_execution_reader import WorkflowDagExecutionReader
from hub.infrastructure.workflow_fixed_test_schema import read_contexts_in_writer
from hub.infrastructure.workflow_repository import WorkflowRepository, WorkflowRepositoryError, _time


class WorkflowFixedTestTerminalError(WorkflowPersistenceError):
    pass


class WorkflowFixedTestTerminal:
    """Build and consume exactly one authenticated terminal result."""

    def __init__(self, repository: WorkflowRepository, *, delivery: WorkflowFixedTestDelivery,
                 settlement: WorkflowFixedTestSettlement, artifact_store,
                 clock: Callable[[], float] = time.time) -> None:
        if (type(repository) is not WorkflowRepository
                or type(delivery) is not WorkflowFixedTestDelivery
                or type(settlement) is not WorkflowFixedTestSettlement
                or delivery.repository is not repository
                or settlement.repository is not repository
                or settlement.delivery is not delivery
                or artifact_store is None or artifact_store is not delivery.artifact_store
                or not callable(clock)):
            raise WorkflowRepositoryError("dag_fixed_test_terminal_configuration_invalid")
        self.repository = repository
        self.delivery = delivery
        self.settlement = settlement
        self.artifact_store = artifact_store
        self.clock = clock

    def terminalize(self, claim, *, registration, step_key: str, generation: int,
                    expected_revision: int, now: float) -> bool:
        """Consume an authenticated terminal result; incomplete authority raises."""
        now = _time(now)
        if (type(registration) is not RegisteredDagFixedTest
                or (claim.owner_id, claim.workspace_id) != (
                    registration.owner_id, registration.workspace_id)
                or step_key not in registration.step_keys):
            raise WorkflowFixedTestTerminalError("dag_fixed_test_registration_conflict")
        _probe, result, command_id = self._request(step_key=step_key, generation=generation,
                                        owner_id=claim.owner_id, workspace_id=claim.workspace_id,
                                        workflow_id=claim.workflow_id, registration=registration,
                                        publish_artifacts=False)
        if result is None:
            return False
        if type(result) is DagFixedTestStoppedResult:
            return self._terminalize_stopped(claim, result=result, step_key=step_key,
                generation=generation, expected_revision=expected_revision, now=now)
        def request_factory():
            request, factory_result, factory_command_id = self._request(
                step_key=step_key, generation=generation, owner_id=claim.owner_id,
                workspace_id=claim.workspace_id, workflow_id=claim.workflow_id,
                registration=registration, publish_artifacts=True, barrier_held=True)
            if (factory_result != result or factory_command_id != command_id):
                raise WorkflowFixedTestTerminalError("dag_fixed_test_terminal_result_conflict")
            return request
        with self.delivery.prepare_publication(request_factory) as prepared:
            request = prepared.request
            result = prepared.result
            command_id = prepared.command_id
            settlement_request = FixedTestSettlementRequest(
                request.owner_id, request.workspace_id, request.workflow_id,
                request.step_key, request.generation, request.context_digest,
                command_id,
                DagFixedTestUsageEvidence(result.terminal_proof, "succeeded", True, True, True, 0, 0, 0, 0),
            )
            with self.repository.transaction() as connection:
                # Both artifact preparation and SQLite writer acquisition may
                # outlive the coordinator lease. Re-read the shared clock only
                # after acquiring both; the pre-wait timestamp is not a fence.
                now = max(now, _time(self.clock()))
                self.repository._fenced(connection, claim, now, expected_revision,
                                         workflow_schema_version=2)
                # Publication increments the original workflow revision.  All
                # terminal mutations below are still protected by this writer
                # savepoint and settlement sees the same prepared lease.
                self.delivery.publish_in_writer(connection, request, prepared=prepared, now=float(now))
                expected_state = "succeeded" if result.test_result.passed else "failed"
                previous_row = connection.execute(
                    "SELECT state FROM workflow_steps WHERE owner_id=? AND workspace_id=? "
                    "AND workflow_id=? AND step_key=? AND generation=? AND is_current=1",
                    (claim.owner_id, claim.workspace_id, claim.workflow_id, step_key, generation),
                ).fetchone()
                if previous_row is None:
                    raise WorkflowFixedTestTerminalError("dag_fixed_test_terminal_projection_conflict")
                previous_state = previous_row["state"]
                transitioned = connection.execute(
                    "UPDATE workflow_steps SET state=?,validation_state=?,reason_code=NULL,"
                    "coordinator_epoch=?,updated_at=? WHERE owner_id=? AND workspace_id=? "
                    "AND workflow_id=? AND step_key=? AND generation=? AND is_current=1 "
                    "AND state NOT IN ('succeeded','failed','cancelled')",
                    (expected_state, "passed" if result.test_result.passed else "failed",
                     claim.epoch, float(now), claim.owner_id, claim.workspace_id,
                     claim.workflow_id, step_key, generation),
                ).rowcount == 1
                if connection.execute(
                    "SELECT state FROM workflow_steps WHERE owner_id=? AND workspace_id=? "
                    "AND workflow_id=? AND step_key=? AND generation=?",
                    (claim.owner_id, claim.workspace_id, claim.workflow_id, step_key, generation),
                ).fetchone()[0] != expected_state:
                    raise WorkflowFixedTestTerminalError("dag_fixed_test_terminal_projection_conflict")
                if transitioned:
                    observation = canonical_json({
                        "state": expected_state,
                        "reason_code": None,
                        "task_id": None,
                        "attempt_id": None,
                        "evidence_source": "confirmed",
                    })
                    connection.execute(
                        "UPDATE workflow_dispatches SET observation_snapshot=?,updated_at=? "
                        "WHERE owner_id=? AND workspace_id=? AND workflow_id=? AND step_key=? "
                        "AND generation=?",
                        (observation, float(now), claim.owner_id, claim.workspace_id,
                         claim.workflow_id, step_key, generation),
                    )
                    self.repository._event(connection, claim.owner_id, claim.workflow_id,
                        "step.observed", {"step_key": step_key, "generation": generation,
                        "state": expected_state, "evidence_source": "confirmed"}, float(now),
                        state_changes=((step_key, generation, previous_state),))
                # Recompute the schema-2 DAG terminal state on this same
                # original writer connection.  WorkflowRepository._project()
                # is the schema-1 projector and rejects DAG executions.
                facts = WorkflowDagExecutionReader(self.repository).read(
                    claim.owner_id, claim.workflow_id, connection=connection)
                projection = project_execution_facts(facts)
                workflow = facts.workflow
                changed = (workflow.execution_state, workflow.validation_state,
                           workflow.reason_code) != (
                               projection.execution_state,
                               projection.validation_state,
                               projection.reason_code,
                           )
                if changed:
                    connection.execute(
                        "UPDATE workflow_runs SET execution_state=?,validation_state=?,reason_code=?,"
                        "revision=revision+1,updated_at=? WHERE owner_id=? AND workspace_id=? AND workflow_id=?",
                        (projection.execution_state, projection.validation_state,
                         projection.reason_code, float(now), claim.owner_id,
                         claim.workspace_id, claim.workflow_id),
                    )
                    self.repository._event(connection, claim.owner_id, claim.workflow_id,
                        "workflow.projected", {
                            "execution_state": projection.execution_state,
                            "validation_state": projection.validation_state,
                            "reason_code": projection.reason_code,
                        }, float(now))
                if transitioned or changed:
                    self.repository._refresh_owner_queue(connection, claim.owner_id)
                self.settlement.settle_in_writer(connection, settlement_request,
                                                 now=float(now), prepared=prepared)
        return True

    def _terminalize_stopped(self, claim, *, result, step_key, generation, expected_revision, now):
        with self.settlement.prepare_stopped(owner_id=claim.owner_id,
                workspace_id=claim.workspace_id, workflow_id=claim.workflow_id,
                step_key=step_key, generation=generation) as prepared:
            if prepared.result != result:
                raise WorkflowFixedTestTerminalError("dag_fixed_test_terminal_result_conflict")
            with self.repository.transaction() as connection:
                now = max(now, _time(self.clock()))
                self.repository._fenced(connection, claim, now, expected_revision,
                                         workflow_schema_version=2)
                # Recheck the live artifact lease and original evidence before
                # projecting; any failure rolls back the entire writer.
                self.settlement._stopped.verify(connection, prepared)
                expected_state = "cancelled" if result.terminal_reason == "cancelled" else "failed"
                reason = "dag_fixed_test_" + result.terminal_reason
                key = (claim.owner_id, claim.workspace_id, claim.workflow_id, step_key, generation)
                row = connection.execute("SELECT state FROM workflow_steps WHERE owner_id=? AND workspace_id=? "
                    "AND workflow_id=? AND step_key=? AND generation=? AND is_current=1", key).fetchone()
                if row is None:
                    raise WorkflowFixedTestTerminalError("dag_fixed_test_terminal_projection_conflict")
                previous = row[0]
                if previous in {"succeeded", "failed", "cancelled"} and previous != expected_state:
                    raise WorkflowFixedTestTerminalError("dag_fixed_test_terminal_projection_conflict")
                transitioned = previous != expected_state
                if transitioned:
                    connection.execute("UPDATE workflow_steps SET state=?,validation_state='inconclusive',reason_code=?,"
                        "coordinator_epoch=?,updated_at=? WHERE owner_id=? AND workspace_id=? AND workflow_id=? "
                        "AND step_key=? AND generation=? AND is_current=1",
                        (expected_state, reason, claim.epoch, float(now), *key))
                    observation = canonical_json({"state": expected_state, "reason_code": reason,
                        "task_id": None, "attempt_id": None, "evidence_source": "confirmed"})
                    connection.execute("UPDATE workflow_dispatches SET observation_snapshot=?,updated_at=? "
                        "WHERE owner_id=? AND workspace_id=? AND workflow_id=? AND step_key=? AND generation=?",
                        (observation, float(now), *key))
                    self.repository._event(connection, claim.owner_id, claim.workflow_id,
                        "step.observed", {"step_key": step_key, "generation": generation,
                        "state": expected_state, "evidence_source": "confirmed", "reason_code": reason},
                        float(now), state_changes=((step_key, generation, previous),))
                facts = WorkflowDagExecutionReader(self.repository).read(
                    claim.owner_id, claim.workflow_id, connection=connection)
                projection = project_execution_facts(facts)
                changed = (facts.workflow.execution_state, facts.workflow.validation_state,
                    facts.workflow.reason_code) != (projection.execution_state,
                    projection.validation_state, projection.reason_code)
                if changed or transitioned:
                    connection.execute("UPDATE workflow_runs SET execution_state=?,validation_state=?,reason_code=?,"
                        "revision=revision+1,updated_at=? WHERE owner_id=? AND workspace_id=? AND workflow_id=?",
                        (projection.execution_state, projection.validation_state, projection.reason_code,
                         float(now), *key[:3]))
                    self.repository._event(connection, claim.owner_id, claim.workflow_id,
                        "workflow.projected", {"execution_state": projection.execution_state,
                        "validation_state": projection.validation_state, "reason_code": projection.reason_code}, float(now))
                    self.repository._refresh_owner_queue(connection, claim.owner_id)
                self.settlement.settle_stopped_in_writer(connection, prepared=prepared, now=float(now))
        return True

    def _request(self, *, owner_id, workspace_id, workflow_id, step_key, generation, registration,
                 publish_artifacts: bool = True, barrier_held: bool = False):
        with self.repository.transaction(write=False) as connection:
            contexts = read_contexts_in_writer(connection, repository=self.repository,
                owner_id=owner_id, workflow_id=workflow_id,
                step_key=step_key, generation=generation)
            if len(contexts) != 1:
                raise WorkflowFixedTestTerminalError("dag_fixed_test_terminal_context_unavailable")
            record = contexts[0]
            context = record.context
            # Registration retirement cannot invalidate already-completed
            # work, but another configured consumer cannot inherit its scope.
            if context.registration_digest != registration.registration_digest:
                raise WorkflowFixedTestTerminalError("dag_fixed_test_registration_conflict")
            command = self.delivery._read_command(connection, record.command_id,
                SimpleNamespace(owner_id=owner_id, workspace_id=workspace_id), context)
            if command["command"]["status"] != "succeeded":
                return None, None, None
            result = parse_dag_fixed_test_outcome(command["result_payload"],
                request=DagFixedTestRequest.from_context(context))
            if not publish_artifacts:
                return None, result, record.command_id
            outputs = []
            # The Node result bytes are authenticated by delivery.prepare.  We
            # publish their immutable manifests before prepare so prepare can
            # verify the exact bytes while holding its ArtifactStore barrier.
            for key, raw, name, content_type in (
                    ("junit", result.test_result.junit, "junit.xml", "application/xml"),
                    ("test_report", result.test_result.raw_report, "test-report.json", "application/json")):
                with tempfile.NamedTemporaryFile(prefix="fixed-test-", delete=False) as temp:
                    temp.write(raw)
                    temp_path = Path(temp.name)
                try:
                    # Files survive a rolled-back SQLite writer. Bind their
                    # identity to this immutable authenticated result so every
                    # retry reuses the original manifests and delivery digest.
                    artifact_id = "dag-fixed-test-output-" + canonical_digest({
                        "version": 1, "owner_id": owner_id, "workspace_id": workspace_id,
                        "workflow_id": workflow_id, "step_key": step_key,
                        "generation": generation, "context_digest": context.context_digest,
                        "command_id": record.command_id, "result_digest": command["result_digest"],
                        "output_key": key,
                    })
                    manifest = self.artifact_store.put_file(owner_id, workspace_id, temp_path,
                        name=name, content_type=content_type, artifact_id=artifact_id,
                        barrier_held=barrier_held)
                finally:
                    temp_path.unlink(missing_ok=True)
                from fleet_core.workflow.contract_types import ArtifactReference
                outputs.append(DeliveryOutput(key, "artifact", ArtifactReference(
                    manifest["artifact_id"], manifest["sha256"], manifest["size"])))
            pin = next((item for item in context.producer_pins
                        if item.ref_key == context.source_input.ref_key), None)
            delivery_record = DeliveryRecord(result.subject_digest, tuple(outputs),
                source_generation=None if pin is None else pin.generation)
            request = FixedTestDeliveryRequest(owner_id, workspace_id, workflow_id,
                step_key, generation, context.context_digest, context.source_subject_digest,
                context.source_input.reference, result.terminal_proof, delivery_record)
            return request, result, record.command_id


__all__ = ["WorkflowFixedTestTerminal", "WorkflowFixedTestTerminalError"]
