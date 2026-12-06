"""Retained producer inputs consumed by the original first-admission reader.

The publication is controlled fixture history; source preparation and receive
use the original coordinator and authenticated command writer. Nothing here
constitutes native/model production, sandbox qualification or execution.
"""
from __future__ import annotations

from dataclasses import replace

import pytest

from fleet_core.artifact_receive import RegisteredNodeInputs
from fleet_core.workflow.contract import parse_input_references, reference_values
from fleet_core.workflow.contract_types import ArtifactReference, NamedReference
from fleet_core.workflow.identity import canonical_json
from hub.infrastructure.workflow_dag_code_publications import prepare_prepared_code_publications
from hub.infrastructure.workflow_dag_preparation_reader import WorkflowDagPreparationReader
from hub.infrastructure.workflow_fixed_test_candidate import WorkflowFixedTestCandidateReader
from hub.infrastructure.workflow_repository import WorkflowRepositoryError
from test_workflow_dag_fixed_test_contract import qualification, registration
from test_workflow_dag_fixed_test_integration import (
    ADAPTER, CAPABILITY, OWNER, POLICY, STEP, WORKFLOW, WORKSPACE,
)
from tests.test_workflow_dag import step as graph_step
import test_workflow_dag_fixed_test_integration as original


def _ready(tmp_path, monkeypatch):
    original_definition = original.definition
    revision = None

    def definition(steps):
        nonlocal revision
        consumer, = steps
        revision = parse_input_references(consumer["contract"]["input_refs"])[0].reference
        consumer["requires"] = ["producer-a"]
        consumer["contract"]["input_refs"] = [{"ref_key": "source", "kind": "prior_step_output",
            "step_key": "producer-a", "output_key": "source"}]
        producer = graph_step("producer-a")
        producer["contract"]["budget"].update(max_tokens=0, max_model_requests=0)
        producer["contract"].update(validator_refs=[], output_specs=[{
            "output_key": "source", "kind": "code_revision", "required": True,
            "result_schema": {"type": "object"}}])
        return original_definition([producer, consumer])

    with monkeypatch.context() as patch:
        patch.setattr(original, "definition", definition)
        value = original._original_slice(tmp_path)
    try:
        raw = canonical_json({"schema_version": 1, "executor_id": "retained-producer-fixture",
            "source_revision": reference_values((NamedReference("source", revision),))[0]})
        publication_path = tmp_path / "retained-publication.json"
        publication_path.write_bytes(raw)
        manifest = value.artifacts.put_file(OWNER, WORKSPACE, publication_path,
                                            content_type="application/json")
        publication = ArtifactReference(manifest["artifact_id"], manifest["sha256"], manifest["size"])
        with value.workflows.transaction() as connection:
            connection.execute("UPDATE workflow_steps SET state='succeeded',subject_digest=? "
                "WHERE workflow_id=? AND step_key='producer-a'", ("a" * 64, WORKFLOW))
            connection.execute("INSERT INTO workflow_artifact_refs VALUES(?,?,?,?,?,?,?,?,?)",
                (OWNER, WORKSPACE, WORKFLOW, "producer-a", 1, "output:source",
                 publication.artifact_id, publication.sha256, publication.size))
        value.tick()
        assert value.runtime.poll_once(limit=1) == {"ok": True, "commands": 1, "receipts": 1}
        value.tick()
        facts = value.facts()
        assert next(row for row in facts.steps if row.step_key == STEP).state == "ready"
        claim, = value.workflows.claim_due(OWNER, worker_id="retained-candidate", now=value.clock(),
                                          limit=1, lease_seconds=60)
        registered = replace(registration(), owner_id=OWNER, workspace_id=WORKSPACE,
            definition_digest=facts.scope.definition_digest, step_keys=(STEP,), adapter_ref=ADAPTER,
            policy_ref=POLICY, capability_refs=(CAPABILITY,))
        qualified = replace(qualification(), qualified_at=90.0, valid_until=1000.0)
        declared = next(row for row in facts.definition.steps if row.step_key == STEP)
        node_inputs = RegisteredNodeInputs(OWNER, WORKSPACE, "node-a",
            ((registered.source_alias, registered.source_alias, ".tar"),))
        reader = WorkflowFixedTestCandidateReader(value.workflows, registered,
                                                  sandbox_ref=declared.isolation.workspace_ref,
                                                  node_inputs=node_inputs)
        metadata = WorkflowDagPreparationReader(value.workflows).read_metadata(
            OWNER, WORKFLOW, step_key=STEP, generation=1)
        materials = prepare_prepared_code_publications(metadata, value.artifacts)
        return value, facts, claim, qualified, reader, revision, publication, materials
    except BaseException:
        value.runtime.close_all()
        raise


def _read(value, facts, claim, qualified, reader, materials, connection):
    return reader.read(claim, step_key=STEP, generation=1,
        expected_revision=facts.scope.workflow_revision, qualification=qualified,
        now=value.clock(), connection=connection, code_materials=materials)


def test_retained_producer_pin_subject_and_bundle_survive_a_new_current_head(tmp_path, monkeypatch):
    value, facts, claim, qualified, reader, revision, publication, materials = _ready(tmp_path, monkeypatch)
    try:
        with value.workflows.transaction() as connection:
            row = dict(connection.execute("SELECT * FROM workflow_steps WHERE workflow_id=? "
                "AND step_key='producer-a' AND generation=1", (WORKFLOW,)).fetchone())
            connection.execute("UPDATE workflow_steps SET is_current=0 WHERE workflow_id=? AND step_key='producer-a'",
                               (WORKFLOW,))
            row.update(generation=2, is_current=1, state="pending", subject_digest=None)
            connection.execute(f"INSERT INTO workflow_steps({','.join(row)}) "
                f"VALUES({','.join('?' for _ in row)})", tuple(row.values()))
            before = connection.total_changes
            result = _read(value, facts, claim, qualified, reader, materials, connection)
            assert result.source_subject_digest == "a" * 64
            assert result.source_input.reference == revision
            assert result.source_input.reference.source_bundle != publication
            pin, = result.producer_pins
            assert (pin.step_key, pin.generation, pin.output_key, pin.reference) == (
                "producer-a", 1, "source", revision)
            assert connection.total_changes == before and connection.in_transaction
            connection.rollback()
    finally:
        value.runtime.close_all()


@pytest.mark.parametrize("mutation", ["subject", "envelope", "scope", "generation", "bundle"])
def test_retained_source_candidate_rejects_changed_history_and_material(tmp_path, monkeypatch, mutation):
    value, facts, claim, qualified, reader, _revision, _publication, materials = _ready(tmp_path, monkeypatch)
    try:
        with value.workflows.transaction() as connection:
            if mutation == "subject":
                connection.execute("UPDATE workflow_steps SET subject_digest=NULL WHERE workflow_id=? "
                    "AND step_key='producer-a'", (WORKFLOW,))
            elif mutation == "envelope":
                materials = (replace(materials[0], raw=b"{}"),)
            elif mutation == "scope":
                materials = (replace(materials[0], scope=replace(materials[0].scope, workspace_id="other")),)
            elif mutation == "generation":
                materials = (replace(materials[0], producer=replace(materials[0].producer, generation=2)),)
            else:
                materials = (replace(materials[0], source_bundle=ArtifactReference("other", "0" * 64, 1)),)
            before = connection.total_changes
            with pytest.raises(WorkflowRepositoryError):
                _read(value, facts, claim, qualified, reader, materials, connection)
            assert connection.total_changes == before and connection.in_transaction
            connection.rollback()
    finally:
        value.runtime.close_all()
