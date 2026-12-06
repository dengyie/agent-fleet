"""An unadmitted context is rebuilt from the original writer snapshot.

The existing coordinator, signed receive and authenticated Node receipt create
the prepared source. Qualification here is a supplied candidate snapshot, not
live Linux evidence; no dispatch, hold, lease or execution is authorized.
"""
from __future__ import annotations

from dataclasses import replace

import pytest

from fleet_core.artifact_receive import RegisteredNodeInputs
from fleet_core.workflow.contract import parse_resolved, reference_values
from fleet_core.workflow.contract_types import NamedReference
from fleet_core.workflow.identity import canonical_digest
from hub.infrastructure.workflow_fixed_test_candidate import WorkflowFixedTestCandidateReader
from hub.infrastructure.workflow_repository import WorkflowRepositoryError
from test_workflow_dag_fixed_test_contract import qualification, registration
from test_workflow_dag_fixed_test_integration import (
    ADAPTER, CAPABILITY, NODE, OWNER, POLICY, STEP, WORKFLOW, WORKSPACE, _original_slice,
)


def ready(tmp_path):
    value = _original_slice(tmp_path)
    value.tick()
    assert value.runtime.poll_once(limit=1) == {"ok": True, "commands": 1, "receipts": 1}
    value.tick()
    facts = value.facts()
    assert facts.steps[0].state == "ready"
    claim, = value.workflows.claim_due(OWNER, worker_id="candidate-reader", now=value.clock(),
                                      limit=1, lease_seconds=60)
    registered = replace(registration(), owner_id=OWNER, workspace_id=WORKSPACE,
        definition_digest=facts.scope.definition_digest, step_keys=(STEP,),
        adapter_ref=ADAPTER, policy_ref=POLICY, capability_refs=(CAPABILITY,))
    qualified = replace(qualification(), qualified_at=90.0, valid_until=1000.0)
    node_inputs = RegisteredNodeInputs(OWNER, WORKSPACE, NODE,
        ((registered.source_alias, registered.source_alias, ".tar"),))
    reader = WorkflowFixedTestCandidateReader(value.workflows, registered,
        sandbox_ref=facts.definition.steps[0].isolation.workspace_ref, node_inputs=node_inputs)
    return value, facts, claim, registered, qualified, reader


def read(value, facts, claim, qualified, reader, connection):
    return reader.read(claim, step_key=STEP, generation=1,
        expected_revision=facts.scope.workflow_revision, qualification=qualified,
        now=value.clock(), connection=connection)


def test_original_same_connection_candidate_contains_authenticated_source(tmp_path, monkeypatch):
    value, facts, claim, registered, qualified, reader = ready(tmp_path)
    try:
        with value.workflows.transaction() as connection:
            before = connection.total_changes
            factory = connection.row_factory
            monkeypatch.setattr(value.workflows, "transaction",
                lambda **kwargs: pytest.fail("candidate opened a second connection"))
            trace = []
            connection.set_trace_callback(trace.append)
            result = read(value, facts, claim, qualified, reader, connection)
            connection.set_trace_callback(None)
            resolved = parse_resolved(facts.steps[0].resolved_snapshot)
            source, = resolved.contract.input_refs
            assert result.source_input.reference == source.reference
            assert result.source_input.receive_receipt.artifact_id == source.reference.source_bundle.artifact_id
            assert result.source_input.receive_receipt.input_alias == registered.source_alias
            assert result.registration_digest == registered.registration_digest
            assert result.qualification_digest == qualified.qualification_digest
            assert result.producer_pins == ()
            assert result.source_subject_digest == canonical_digest({
                "schema_version": 1, "kind": "dag-fixed-test-external-source",
                "source": reference_values((NamedReference(registered.source_alias, source.reference),))[0],
            })
            assert result.workflow_revision == facts.scope.workflow_revision
            assert connection.total_changes == before
            assert connection.row_factory is factory and connection.in_transaction
            assert all(sql.lstrip().upper().startswith(("SELECT", "PRAGMA")) for sql in trace)
            assert not hasattr(result, "dispatch_token")
    finally:
        value.runtime.close_all()


@pytest.mark.parametrize("mutation", [
    "revision", "generation", "claim", "registration", "node", "expired-qualification",
    "receipt", "signature", "revoke", "pause", "cancel", "frozen", "root",
])
def test_candidate_revalidates_authorities_in_the_original_snapshot(tmp_path, mutation):
    value, facts, claim, registered, qualified, reader = ready(tmp_path)
    try:
        with value.workflows.transaction() as connection:
            if mutation == "revision":
                facts = replace(facts, scope=replace(facts.scope,
                    workflow_revision=facts.scope.workflow_revision + 1))
            elif mutation == "generation":
                connection.execute("UPDATE workflow_steps SET is_current=0 WHERE workflow_id=?", (WORKFLOW,))
            elif mutation == "claim":
                claim = replace(claim, epoch=claim.epoch + 1)
            elif mutation == "registration":
                reader = WorkflowFixedTestCandidateReader(value.workflows,
                    replace(registered, definition_digest="1" * 64),
                    sandbox_ref=facts.definition.steps[0].isolation.workspace_ref,
                    node_inputs=RegisteredNodeInputs(OWNER, WORKSPACE, NODE,
                        ((registered.source_alias, registered.source_alias, ".tar"),)))
            elif mutation == "node":
                qualified = replace(qualified, node_id="other-node")
            elif mutation == "expired-qualification":
                qualified = replace(qualified, valid_until=value.clock())
            elif mutation == "receipt":
                connection.execute("UPDATE platform_commands SET result='{}' WHERE action='artifact.receive'")
            elif mutation == "signature":
                connection.execute("UPDATE platform_commands SET signature=NULL WHERE action='artifact.receive'")
            elif mutation == "revoke":
                connection.execute("UPDATE node_credentials SET enabled=0 WHERE node_id=?", (NODE,))
            elif mutation in ("pause", "cancel"):
                connection.execute(f"UPDATE workflow_runs SET {mutation}_requested=1 WHERE workflow_id=?", (WORKFLOW,))
            elif mutation == "frozen":
                connection.execute("UPDATE workflow_schema_meta SET admission_mode='frozen'")
            elif mutation == "root":
                connection.execute("INSERT INTO workflow_dag_root_reservations VALUES(?,?,?,0,0,0,0,'reserved')",
                                   (OWNER, WORKSPACE, WORKFLOW))
            before = connection.total_changes
            with pytest.raises(WorkflowRepositoryError):
                read(value, facts, claim, qualified, reader, connection)
            assert connection.total_changes == before and connection.in_transaction
    finally:
        value.runtime.close_all()
