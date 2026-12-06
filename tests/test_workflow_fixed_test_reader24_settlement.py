"""Reader-24 original receipt plus live publication barrier settles atomically."""
from __future__ import annotations

import sqlite3
from dataclasses import replace
from types import SimpleNamespace

import pytest
from test_workflow_fixed_test_execution_witness_http import (
    _post, authenticated as authenticated, candidate as candidate,
)
from test_workflow_fixed_test_settlement_writer import _occupancy as _base_occupancy
from fleet_core.workflow.contract_types import ArtifactReference
from fleet_core.workflow.dag_fixed_test_codec import DagFixedTestRequest, parse_dag_fixed_test_result
from fleet_core.workflow.identity import canonical_json
from hub.domain.workflow_delivery import DeliveryOutput, DeliveryRecord
from hub.domain.workflow_fixed_test_settlement import DagFixedTestUsageEvidence
from hub.infrastructure.workflow_fixed_test_delivery import FixedTestDeliveryRequest, WorkflowFixedTestDelivery
from hub.infrastructure.workflow_fixed_test_dispatch_writer import WorkflowFixedTestDispatchWriterError
from hub.infrastructure.workflow_dag_execution_reader import WorkflowDagExecutionReader
from hub.infrastructure.workflow_fixed_test_settlement import (
    FixedTestSettlementRequest, WorkflowFixedTestSettlement, WorkflowFixedTestSettlementError,
)
from hub.infrastructure.workflow_repository import WorkflowRepositoryError


def _occupancy(connection):
    return _base_occupancy(connection) + tuple((table, tuple(tuple(row) for row in
        connection.execute(f"SELECT * FROM {table} ORDER BY rowid")))
        for table in ("workflow_fixed_test_contexts", "workflow_operations", "workflow_steps"))


@pytest.fixture
def publication(candidate, tmp_path):
    response = _post(candidate)
    assert response.status_code == 200, response.get_json()
    setup = candidate.setup
    context = setup.dispatch.context
    command = setup.value.commands.get(setup.dispatch.command_id)
    result = parse_dag_fixed_test_result(canonical_json(command["result"]["result"]),
        request=DagFixedTestRequest.from_context(context))
    outputs = []
    for key, raw in (("junit", result.test_result.junit), ("test_report", result.test_result.raw_report)):
        path = tmp_path / key
        path.write_bytes(raw)
        manifest = setup.value.artifacts.put_file(context.owner_id, context.workspace_id, path)
        outputs.append(DeliveryOutput(key, "artifact", ArtifactReference(
            manifest["artifact_id"], manifest["sha256"], manifest["size"])))
    pin = next((p for p in context.producer_pins if p.ref_key == context.source_input.ref_key), None)
    request = FixedTestDeliveryRequest(context.owner_id, context.workspace_id, context.workflow_id,
        context.step_key, context.generation, context.context_digest, context.source_subject_digest,
        context.source_input.reference, result.terminal_proof,
        DeliveryRecord(result.subject_digest, tuple(outputs), source_generation=pin.generation if pin else None))
    delivery = WorkflowFixedTestDelivery(setup.value.workflows, artifact_store=setup.value.artifacts,
        command_public_key=setup.public_key, enabled=True)
    settlement_request = FixedTestSettlementRequest(context.owner_id, context.workspace_id,
        context.workflow_id, context.step_key, context.generation, context.context_digest,
        command["command_id"], DagFixedTestUsageEvidence(result.terminal_proof,
        "succeeded", True, True, True, 0, 0, 0, 0))
    return SimpleNamespace(setup=setup, repository=setup.value.workflows, context=context,
        result=result, request=request, delivery=delivery, settlement_request=settlement_request)


def _prepare_writer(value, connection, prepared):
    value.delivery.publish_in_writer(connection, value.request, prepared=prepared, now=value.setup.value.clock())
    c = value.context
    # The coordinator owns terminal state; this test exercises its caller role.
    connection.execute("UPDATE workflow_steps SET state=? WHERE owner_id=? AND workflow_id=? AND step_key=? AND generation=?",
        ("succeeded" if value.result.test_result.passed else "failed", c.owner_id, c.workflow_id, c.step_key, c.generation))


def _settler(value):
    return WorkflowFixedTestSettlement(value.repository, enabled=True, delivery=value.delivery)


def _settle(value, connection, prepared, consumer=None):
    return (consumer or _settler(value)).settle_in_writer(connection, value.settlement_request,
        now=value.setup.value.clock(), prepared=prepared)


def test_reader24_published_delivery_settles_zero_and_exact_replay_is_noop(publication, monkeypatch):
    v = publication
    with v.delivery.prepare_publication(v.request) as prepared, v.repository.transaction() as connection:
        _prepare_writer(v, connection, prepared)
        monkeypatch.setattr(v.setup.value.artifacts, "read", lambda *a, **k: pytest.fail("filesystem in writer"))
        result = _settle(v, connection, prepared)
        assert (result.child_settlement, result.child_tokens, result.child_requests, result.root_settlement) == (
            "settled", 0, 0, "settled")
        assert tuple(connection.execute("SELECT state,release_evidence_digest FROM capability_reservations").fetchone())[0] == "released"
        assert connection.execute("SELECT state FROM workflow_dag_writer_leases").fetchone()[0] == "released"
        before, changes = _occupancy(connection), connection.total_changes
        assert _settle(v, connection, prepared) == result
        assert _occupancy(connection) == before and connection.total_changes == changes
        assert connection.in_transaction


def test_reader24_settlement_persists_terminal_proof_for_live_lease_audit(publication):
    v = publication
    proof = v.result.terminal_proof
    with v.delivery.prepare_publication(v.request) as prepared, v.repository.transaction() as connection:
        _prepare_writer(v, connection, prepared)
        _settle(v, connection, prepared)
        row = connection.execute(
            "SELECT terminal_proof_snapshot,terminal_proof_digest FROM workflow_fixed_test_contexts "
            "WHERE owner_id=? AND workflow_id=? AND step_key=? AND generation=?",
            (v.context.owner_id, v.context.workflow_id, v.context.step_key, v.context.generation),
        ).fetchone()
        assert tuple(row) == (proof.canonical_bytes, proof.proof_digest)
        changes = connection.total_changes
        for physical in (v.context.physical_resource_key, "e" * 64):
            v.setup.writer.admission._audit_global_live_leases(connection, physical_resource_key=physical)
        assert connection.total_changes == changes


def _next_ready(value):
    setup, runtime_value = value.setup, value.setup.value
    context, repository = value.context, value.repository
    workflow_id = context.workflow_id + "-next"
    definition = runtime_value.facts().definition
    repository.create_dag(context.owner_id, context.workspace_id, workflow_id,
        client_token=workflow_id, definition=definition, now=runtime_value.clock())
    runtime_value.tick()
    assert runtime_value.runtime.poll_once(limit=4)["ok"] is True
    runtime_value.tick()
    facts = WorkflowDagExecutionReader(repository).read(context.owner_id, workflow_id)
    assert facts.steps[0].state == "ready"
    claims = repository.claim_due(context.owner_id, worker_id="next-fixed-test",
        now=runtime_value.clock(), limit=32, lease_seconds=60)
    claim, = [item for item in claims if item.workflow_id == workflow_id]
    return claim, facts


@pytest.mark.parametrize("same_physical", [True, False])
def test_next_workflow_can_admit_same_physical_resource_after_authenticated_settlement(publication, same_physical):
    v = publication
    with v.delivery.prepare_publication(v.request) as prepared, v.repository.transaction() as connection:
        _prepare_writer(v, connection, prepared)
        _settle(v, connection, prepared)
    claim, facts = _next_ready(v)
    writer = v.setup.writer
    if not same_physical:
        from hub.infrastructure.workflow_fixed_test_admission import WorkflowFixedTestAdmission
        from hub.infrastructure.workflow_fixed_test_dispatch_writer import WorkflowFixedTestDispatchWriter

        policy = replace(v.setup.policy, physical_resource_key="e" * 64)
        registered = replace(v.setup.registered, registration_id="registration-next")
        response = v.setup.app.test_client().post(
            f"/api/platform/v1/workflow-fixed-test-qualifications/registrations/{v.setup.registered.registration_id}/replace",
            json={"registration": registered.payload(), "qualification_policy": policy.payload(),
                "expected_issuer": "retained-controller"}, headers={"Origin": "http://localhost"})
        assert response.status_code == 201, response.get_json()
        response = v.setup.app.test_client().post(
            "/api/platform/v1/nodes/fixed-test-qualifications/registration-next/observations",
            json={"registration": registered.payload(), "qualification": policy.payload(),
                "issuer_id": "retained-controller"},
            headers={"X-Platform-Node-Credential": v.setup.value.runtime.config.credential})
        assert response.status_code == 201, response.get_json()
        admission = writer.admission
        writer = WorkflowFixedTestDispatchWriter(WorkflowFixedTestAdmission(
            admission.capabilities, registered, sandbox_ref=admission.sandbox_ref,
            qualification=policy, node_inputs=admission.node_inputs, enabled=True,
            qualification_repository=admission.qualification_repository,
            qualification_issuer=admission.qualification_issuer), v.setup.value.commands,
            signing_key=writer.signing_key, enabled=True)
    with v.repository.transaction() as connection:
        admitted = writer.dispatch_in_writer(connection, claim,
            step_key=v.context.step_key, generation=1,
            expected_revision=facts.scope.workflow_revision, now=v.setup.value.clock())
        assert admitted.context.physical_resource_key == (v.context.physical_resource_key if same_physical else "e" * 64)
        assert admitted.context.workflow_id == claim.workflow_id
        rows = connection.execute("SELECT workflow_id,state FROM workflow_dag_writer_leases ORDER BY workflow_id").fetchall()
        assert {tuple(row) for row in rows} == {(v.context.workflow_id, "released"), (claim.workflow_id, "held")}


@pytest.mark.parametrize("mutation", ["proof-missing", "proof-drift", "operation-missing", "release-digest", "budget", "root", "witness", "delivery-output", "delivery-evidence", "restore-unknown"])
def test_next_workflow_rejects_incomplete_or_tampered_released_history(publication, mutation):
    v = publication
    with v.delivery.prepare_publication(v.request) as prepared, v.repository.transaction() as connection:
        _prepare_writer(v, connection, prepared)
        _settle(v, connection, prepared)
    claim, facts = _next_ready(v)
    with v.repository.transaction() as connection:
        if mutation == "proof-missing":
            connection.execute("UPDATE workflow_fixed_test_contexts SET terminal_proof_snapshot=NULL,terminal_proof_digest=NULL")
        elif mutation == "proof-drift":
            proof = replace(v.result.terminal_proof, execution_result_digest="f" * 64)
            connection.execute("UPDATE workflow_fixed_test_contexts SET terminal_proof_snapshot=?,terminal_proof_digest=?",
                (proof.canonical_bytes, proof.proof_digest))
        elif mutation == "operation-missing":
            connection.execute("DELETE FROM workflow_operations WHERE client_token LIKE 'settlement:%'")
        elif mutation == "release-digest":
            connection.execute("UPDATE capability_reservations SET release_evidence_digest=?", ("f" * 64,))
        elif mutation == "budget":
            connection.execute("UPDATE workflow_budget_reservations SET settlement='reserved'")
        elif mutation == "root":
            connection.execute("UPDATE workflow_dag_root_reservations SET settlement='reserved'")
        elif mutation == "witness":
            connection.execute("DELETE FROM platform_fixed_test_execution_witnesses")
        elif mutation == "delivery-output":
            connection.execute("DELETE FROM workflow_artifact_refs WHERE output_key='output:junit'")
        elif mutation == "delivery-evidence":
            connection.execute("DELETE FROM workflow_evidence")
        elif mutation == "restore-unknown":
            connection.execute("UPDATE platform_commands SET status='unknown' WHERE command_id=?", (v.setup.dispatch.command_id,))
        before, changes = _occupancy(connection), connection.total_changes
        with pytest.raises(WorkflowFixedTestDispatchWriterError):
            v.setup.writer.dispatch_in_writer(connection, claim, step_key=v.context.step_key,
                generation=1, expected_revision=facts.scope.workflow_revision, now=v.setup.value.clock())
        assert _occupancy(connection) == before and connection.total_changes == changes


@pytest.mark.parametrize("current_authority", ["credential-rotated", "qualification-revoked", "qualification-expired"])
def test_completed_history_does_not_bypass_current_admission_authority(publication, current_authority):
    v = publication
    with v.delivery.prepare_publication(v.request) as prepared, v.repository.transaction() as connection:
        _prepare_writer(v, connection, prepared)
        _settle(v, connection, prepared)
    claim, facts = _next_ready(v)
    if current_authority == "credential-rotated":
        v.setup.app.extensions["fleet"]["platform_repository"].provision_node_credential(
            v.context.owner_id, v.context.node_id, secret="r" * 40)
    elif current_authority == "qualification-revoked":
        v.setup.service.repository.revoke(v.setup.registered.registration_id,
            actor_id=v.context.owner_id, reason="test revoke", now=v.setup.value.clock(),
            owner_id=v.context.owner_id, workspace_id=v.context.workspace_id)
    else:
        v.setup.value.clock.now = v.setup.policy.valid_until
        claim, = [item for item in v.repository.claim_due(v.context.owner_id,
            worker_id="expired-qualification", now=v.setup.value.clock(), limit=32, lease_seconds=60)
            if item.workflow_id == facts.scope.workflow_id]
    with v.repository.transaction() as connection:
        # Historical verification itself is independent of current credentials
        # and registration lifecycle; only NEW admission needs current validity.
        _settler(v).verify_released_in_writer(connection, owner_id=v.context.owner_id,
            workflow_id=v.context.workflow_id, step_key=v.context.step_key, generation=v.context.generation)
        before, changes = _occupancy(connection), connection.total_changes
        with pytest.raises(WorkflowFixedTestDispatchWriterError):
            v.setup.writer.dispatch_in_writer(connection, claim, step_key=v.context.step_key,
                generation=1, expected_revision=facts.scope.workflow_revision, now=v.setup.value.clock())
        assert _occupancy(connection) == before and connection.total_changes == changes


@pytest.mark.parametrize("proof_state", ["missing", "different"])
def test_settlement_replay_requires_exact_retained_terminal_proof(publication, proof_state):
    v = publication
    with v.delivery.prepare_publication(v.request) as prepared, v.repository.transaction() as connection:
        _prepare_writer(v, connection, prepared)
        _settle(v, connection, prepared)
        if proof_state == "missing":
            connection.execute("UPDATE workflow_fixed_test_contexts SET terminal_proof_snapshot=NULL,terminal_proof_digest=NULL")
        else:
            proof = replace(v.result.terminal_proof, execution_result_digest="e" * 64)
            connection.execute("UPDATE workflow_fixed_test_contexts SET terminal_proof_snapshot=?,terminal_proof_digest=?",
                (proof.canonical_bytes, proof.proof_digest))
        before, changes = _occupancy(connection), connection.total_changes
        with pytest.raises(WorkflowRepositoryError):
            _settle(v, connection, prepared)
        assert _occupancy(connection) == before and connection.total_changes == changes


def test_reader24_requires_original_prepared_publication(publication):
    v = publication
    with v.repository.transaction() as connection:
        before, changes = _occupancy(connection), connection.total_changes
        with pytest.raises((WorkflowRepositoryError, WorkflowFixedTestSettlementError)):
            _settle(v, connection, None)
        assert _occupancy(connection) == before and connection.total_changes == changes


@pytest.mark.parametrize("mutation", ["missing-witness", "witness-receipt", "witness-fingerprint", "unknown-publication", "charge", "release", "root", "terminal"])
def test_missing_or_tampered_authority_retains_occupancy(publication, mutation):
    v = publication
    with v.delivery.prepare_publication(v.request) as prepared, v.repository.transaction() as connection:
        _prepare_writer(v, connection, prepared)
        if mutation == "missing-witness":
            connection.execute("DELETE FROM platform_fixed_test_execution_witnesses")
        elif mutation == "witness-receipt":
            connection.execute("UPDATE platform_fixed_test_execution_witnesses SET receipt_digest=?", ("f" * 64,))
        elif mutation == "witness-fingerprint":
            connection.execute("UPDATE platform_fixed_test_execution_witnesses SET credential_fingerprint=?", ("f" * 64,))
        elif mutation == "unknown-publication":
            connection.execute("UPDATE platform_fixed_test_closure_publications SET publication_state='unknown'")
        elif mutation == "charge":
            connection.execute("UPDATE workflow_budget_reservations SET charged_tokens=1")
        elif mutation == "release":
            connection.execute("UPDATE capability_reservations SET state='released',release_evidence_digest=?", ("f" * 64,))
        elif mutation == "root":
            connection.execute("UPDATE workflow_dag_root_reservations SET charged_tokens=1")
        elif mutation == "terminal":
            connection.execute("UPDATE workflow_steps SET state='running'")
        before, changes = _occupancy(connection), connection.total_changes
        with pytest.raises((WorkflowRepositoryError, WorkflowFixedTestSettlementError)):
            _settle(v, connection, prepared)
        assert _occupancy(connection) == before and connection.total_changes == changes
        assert connection.in_transaction


@pytest.mark.parametrize("table", ["workflow_fixed_test_contexts", "workflow_budget_reservations", "capability_reservations", "workflow_dag_writer_leases", "workflow_dag_root_reservations", "workflow_operations"])
def test_writer_fault_rolls_back_only_settlement_savepoint(publication, table):
    v = publication
    with v.delivery.prepare_publication(v.request) as prepared, v.repository.transaction() as connection:
        _prepare_writer(v, connection, prepared)
        connection.execute("UPDATE workflow_runs SET reason_code='caller-owned'")
        before = _occupancy(connection)
        def deny(action, arg1, arg2, db, trigger):
            return sqlite3.SQLITE_DENY if action in (sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_INSERT) and arg1 == table else sqlite3.SQLITE_OK
        connection.set_authorizer(deny)
        try:
            with pytest.raises((WorkflowRepositoryError, WorkflowFixedTestSettlementError)):
                _settle(v, connection, prepared)
        finally:
            connection.set_authorizer(None)
        assert _occupancy(connection) == before and connection.in_transaction
        assert connection.execute("SELECT reason_code FROM workflow_runs").fetchone()[0] == "caller-owned"


def test_expired_or_other_delivery_lease_cannot_settle(publication):
    v = publication
    with v.delivery.prepare_publication(v.request) as prepared, v.repository.transaction() as connection:
        _prepare_writer(v, connection, prepared)
    with v.repository.transaction() as connection:
        before = _occupancy(connection)
        with pytest.raises((WorkflowRepositoryError, WorkflowFixedTestSettlementError)):
            _settle(v, connection, prepared)
        assert _occupancy(connection) == before
