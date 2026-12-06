"""Live closure preparation for stopped fixed tests without report publication.

Only the issuing settlement participant can retain a prepared object. It is
valid on the original thread/process while its ArtifactStore barrier is held.
All database authority is re-read in the eventual writer; artifact reads occur
before that writer and remain fenced by the barrier.
"""
from __future__ import annotations

import os
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from types import SimpleNamespace

from fleet_core.workflow.dag_fixed_test_codec import DagFixedTestRequest
from fleet_core.workflow.dag_fixed_test_stopped import DagFixedTestStoppedResult, parse_dag_fixed_test_outcome
from fleet_core.workflow.identity import canonical_digest
from hub.infrastructure.workflow_fixed_test_schema import read_contexts_in_writer
from hub.infrastructure.workflow_fixed_test_settlement_reader import FixedTestSettlementAuthorityReader
from hub.infrastructure.workflow_repository import WorkflowRepositoryError
from hub.platform.artifact_lock import artifact_snapshot_barrier


def _fail():
    raise WorkflowRepositoryError("dag_fixed_test_stopped_authority_unavailable")


def stopped_scope(context):
    return (context.owner_id, context.workspace_id, context.workflow_id,
            context.step_key, context.generation)


def stopped_source_request(context, result):
    pin = next((p for p in context.producer_pins if p.ref_key == context.source_input.ref_key), None)
    return SimpleNamespace(owner_id=context.owner_id, workspace_id=context.workspace_id,
        workflow_id=context.workflow_id, step_key=context.step_key, generation=context.generation,
        context_digest=context.context_digest, source_subject_digest=context.source_subject_digest,
        source_revision=context.source_input.reference, terminal_proof=result.terminal_proof,
        record=SimpleNamespace(source_generation=None if pin is None else pin.generation))


def stopped_publication_digest(context, result, command, authority, source_authority):
    return canonical_digest({
        "operation": "dag-fixed-test-stopped-publication-v1", "scope": list(stopped_scope(context)),
        "context_digest": context.context_digest, "command_id": result.command_id,
        "command_result_digest": command["result_digest"],
        "receipt_digest": authority.journal_receipt.receipt_digest,
        "closure_digest": authority.closure_persistence.snapshot.closure_digest,
        "source_authority": [list(item) for item in source_authority],
        "terminal_proof": result.terminal_proof.proof_digest,
    })


@dataclass(frozen=True, slots=True)
class PreparedFixedTestStopped:
    scope: tuple[str, str, str, str, int]
    context_digest: str
    result: DagFixedTestStoppedResult
    request_digest: str
    journal_receipt_digest: str
    source_authority: tuple[tuple[object, ...], ...]
    command_result_digest: str

    @property
    def command_id(self):
        return self.result.command_id


class FixedTestStoppedPreparation:
    def __init__(self, settlement):
        self.settlement = settlement
        self._active = {}

    def _read(self, connection, scope):
        owner, workspace, workflow, step, generation = scope
        repository = self.settlement.repository
        records = read_contexts_in_writer(connection, repository=repository,
            owner_id=owner, workflow_id=workflow, step_key=step, generation=generation, limit=2)
        if len(records) != 1 or stopped_scope(records[0].context) != scope:
            _fail()
        context = records[0].context
        delivery = self.settlement.delivery
        if delivery is None or not delivery.enabled:
            _fail()
        command = delivery._read_command(connection, records[0].command_id,
            SimpleNamespace(owner_id=owner, workspace_id=workspace), context)
        result = parse_dag_fixed_test_outcome(command["result_payload"],
            request=DagFixedTestRequest.from_context(context))
        if type(result) is not DagFixedTestStoppedResult:
            _fail()
        authority = FixedTestSettlementAuthorityReader(repository).read_in_writer(connection,
            owner_id=owner, workspace_id=workspace, workflow_id=workflow, step_key=step,
            generation=generation, context_digest=context.context_digest)
        if (not authority.settlement_ready or authority.trusted_execution_witness is None
                or authority.closure_persistence is None
                or authority.closure_persistence.publication_state != "published"
                or authority.trusted_execution_witness.identity.execution_result_digest != result.execution_result_digest):
            _fail()
        # Stopping cannot publish outputs or validator evidence for this recipe.
        if connection.execute("SELECT 1 FROM workflow_artifact_refs WHERE owner_id=? AND workspace_id=? "
                "AND workflow_id=? AND step_key=? AND generation=? AND output_key LIKE 'output:%' LIMIT 1",
                scope).fetchone() is not None:
            _fail()
        if connection.execute("SELECT 1 FROM workflow_evidence WHERE owner_id=? AND workspace_id=? "
                "AND workflow_id=? AND step_key=? AND generation=? LIMIT 1", scope).fetchone() is not None:
            _fail()
        request = stopped_source_request(context, result)
        source = delivery._source_rows(connection, request, context)
        prepared = PreparedFixedTestStopped(scope, context.context_digest, result,
            stopped_publication_digest(context, result, command, authority, source),
            authority.journal_receipt.receipt_digest, source, command["result_digest"])
        return prepared, context, request, authority

    @contextmanager
    def prepare(self, *, owner_id, workspace_id, workflow_id, step_key, generation):
        owner = self.settlement
        if not owner.enabled or owner.delivery is None:
            _fail()
        owner.delivery._require_artifact_services()
        scope = (owner_id, workspace_id, workflow_id, step_key, generation)
        prepared = None
        with artifact_snapshot_barrier(owner.delivery.artifact_store.root):
            with owner.repository.transaction(write=False) as connection:
                prepared, context, request, authority = self._read(connection, scope)
                source = owner.delivery._prepare_source_authority(connection, request, context)
                if source != prepared.source_authority:
                    _fail()
            owner.delivery._check_source_publication(request, context)
            proof = prepared.result.terminal_proof
            if len(proof.closure_evidence) != 1:
                _fail()
            raw = owner.delivery._verify_artifact(proof.closure_evidence[0], owner_id, workspace_id)
            if raw != authority.closure_persistence.snapshot.closure_bytes:
                _fail()
            artifact = proof.closure_evidence[0]
            manifest = owner.delivery.artifact_store.get(owner_id, workspace_id, artifact.artifact_id)
            expected = {
                "schema_version": 2,
                "artifact_id": "dag-fixed-test-closure-" + artifact.sha256,
                "owner_id": owner_id, "workspace_id": workspace_id,
                "name": "dag-fixed-test-physical-closure.json",
                "content_type": "application/json", "sha256": artifact.sha256,
                # ArtifactStore.get itself requires ready=True and omits the
                # internal readiness flag from this public manifest.
                "size": artifact.size,
                "provenance_ref": {"type": "dag-fixed-test-physical-closure",
                    "owner_id": owner_id, "workspace_id": workspace_id,
                    "closure_digest": artifact.sha256},
            }
            if type(manifest) is not dict or any(manifest.get(key) != value for key, value in expected.items()):
                _fail()
            snapshot = (prepared, prepared.result.canonical_bytes, threading.current_thread(), os.getpid())
            self._active[id(prepared)] = snapshot
            try:
                yield prepared
            finally:
                self._active.pop(id(prepared), None)

    def verify(self, connection, prepared):
        if type(prepared) is not PreparedFixedTestStopped:
            _fail()
        snapshot = self._active.get(id(prepared))
        if (snapshot is None or snapshot[0] is not prepared
                or snapshot[1] != prepared.result.canonical_bytes
                or snapshot[2] is not threading.current_thread() or snapshot[3] != os.getpid()):
            _fail()
        fresh, context, request, authority = self._read(connection, prepared.scope)
        if fresh != prepared:
            _fail()
        return fresh, context, request, authority


def verify_stopped_history(settlement, connection, *, context, result, command, authority):
    """Validate an existing release; this never creates a live preparation."""
    from hub.infrastructure.workflow_fixed_test_delivery import WorkflowFixedTestDelivery
    from hub.infrastructure.workflow_dag_budget import WorkflowDagBudgetReader
    from hub.domain.workflow_dag_budget import _validate_inventory
    from fleet_core.workflow.identity import canonical_json
    import hashlib

    key = stopped_scope(context)
    reader = WorkflowFixedTestDelivery(settlement.repository)
    request = stopped_source_request(context, result)
    source = reader._source_rows(connection, request, context)
    publication_digest = stopped_publication_digest(context, result,
        {"result_digest": hashlib.sha256(canonical_json(command["result"])).hexdigest()}, authority, source)
    token, digest, receipt = settlement._identity(key, context.context_digest, result.command_id,
        authority, publication_digest, result.terminal_proof.proof_digest)
    if settlement._operation(connection, key, token) != (context.workspace_id, digest, receipt):
        _fail()
    inventory = WorkflowDagBudgetReader(settlement.repository)._inventory(connection, key[0], key[2])
    rows, _, _ = _validate_inventory(inventory)
    budget = next((b for b in inventory.step_budgets if (b.step_key, b.generation) == key[3:]), None)
    root = inventory.root_budget
    cap = settlement._one(connection, "SELECT target_key,state,release_evidence_digest FROM capability_reservations "
        "WHERE owner_id=? AND workspace_id=? AND workflow_id=? AND step_key=? AND generation=?", key)
    lease = settlement._one(connection, "SELECT dispatch_token,state FROM workflow_dag_writer_leases "
        "WHERE owner_id=? AND workspace_id=? AND workflow_id=? AND step_key=? AND generation=?", key)
    expected = "cancelled" if result.terminal_reason == "cancelled" else "failed"
    if (budget is None or root is None
            or (budget.settlement, budget.charged_tokens, budget.charged_requests) != ("settled", 0, 0)
            or cap != (context.node_id, "released", digest)
            or lease != (context.dispatch_token, "released")
            or rows[key[3:]].step.state != expected
            or (rows[key[3:]].step.validation_state, rows[key[3:]].step.reason_code) != (
                "inconclusive", "dag_fixed_test_" + result.terminal_reason)
            or (root.charged_tokens, root.charged_requests, root.settlement) != settlement._root_projection(inventory)):
        _fail()
    for table, extra in (("workflow_artifact_refs", " AND output_key LIKE 'output:%'"), ("workflow_evidence", "")):
        if connection.execute(f"SELECT 1 FROM {table} WHERE owner_id=? AND workspace_id=? AND workflow_id=? "
                f"AND step_key=? AND generation=?{extra} LIMIT 1", key).fetchone() is not None:
            _fail()
