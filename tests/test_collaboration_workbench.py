"""Fixed workflow presets and authority-preserving workbench projection tests."""
from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from dataclasses import FrozenInstanceError, replace
import sqlite3
from unittest.mock import AsyncMock

import pytest

from hub.application.collaboration_workbench import CollaborationWorkbenchService
from hub.domain.workflow_control import WorkflowControlRequest
from hub.domain.workflow_contract_types import CatalogRef
from hub.domain.workflow_contract import parse_definition, rebind_contract
from hub.domain.workflow_identity import canonical_json
from hub.domain.workflow_operator import WorkflowAcceptanceRequest, WorkflowCreateRequest
from hub.domain.collaboration_workbench import (
    CollaborationStepBinding,
    CollaborationTemplateRegistration,
    CollaborationWorkbenchError,
    fixed_workflow_definitions,
    opaque_target_ref,
    project_workflow_detail,
)
from hub.infrastructure.collaboration_workbench_reader import CollaborationWorkflowReader, CollaborationReaderError
from test_workflow_repository import OWNER, WORKSPACE, prepare_database


def test_three_fixed_presets_are_schema_one_canonical_snapshots() -> None:
    definitions = fixed_workflow_definitions()
    assert [(item.template_id, item.revision) for item in definitions] == [
        ("coding-delivery", 1), ("investigation-plan", 1), ("implementation-test", 1),
    ]
    assert [tuple(step.step_key for step in item.steps) for item in definitions] == [
        ("develop", "review", "test"), ("investigate", "plan"), ("develop", "test"),
    ]
    for definition in definitions:
        assert json.loads(definition.snapshot)["schema_version"] == 1
        assert hashlib.sha256(definition.snapshot).hexdigest()


def test_coding_preset_reuses_existing_definition_and_other_presets_bind_exact_outputs() -> None:
    from hub.application.workflow_templates import coding_delivery_definition

    coding, investigation, implementation = fixed_workflow_definitions()
    assert coding.snapshot == coding_delivery_definition().snapshot
    assert investigation.steps[0].contract.input_refs[0].ref_key == "brief"
    assert investigation.steps[1].contract.input_refs[0].reference.step_key == "investigate"
    assert implementation.steps[0].contract.input_refs[0].reference.repository_id == "registered-repository"
    assert implementation.steps[1].contract.input_refs[0].reference.step_key == "develop"
    assert implementation.steps[1].contract.input_refs[0].reference.output_key == "source"
    assert [(item.output_key, item.kind, item.required) for item in implementation.steps[0].contract.output_specs] == [
        ("source", "code_revision", True), ("source_bundle", "artifact", True),
    ]


def make_registration(owner: str = OWNER, workspace: str = WORKSPACE, index: int = 0, *, definition=None):
    definition = definition or fixed_workflow_definitions()[index]
    bindings = []
    for step in definition.steps:
        capability = step.contract.capability_requirements[0]
        bindings.append(CollaborationStepBinding(
            step_key=step.step_key,
            executor_ref=CatalogRef(capability.id, capability.revisions[0]),
            capability_ref=CatalogRef(capability.id, capability.revisions[0]),
            policy_ref=step.contract.policy_ref,
            target_ref=opaque_target_ref(owner, workspace, "target-" + step.step_key),
            node_label="registered node",
        ))
    return CollaborationTemplateRegistration(owner, workspace, definition.template_id, definition.revision,
        hashlib.sha256(definition.snapshot).hexdigest(), tuple(bindings), definition.snapshot)


def test_registration_binds_exact_snapshot_step_capability_policy_and_target() -> None:
    registration = make_registration(index=1)
    assert registration.definition_digest == hashlib.sha256(fixed_workflow_definitions()[1].snapshot).hexdigest()
    with pytest.raises(CollaborationWorkbenchError, match="registration_definition_conflict"):
        CollaborationTemplateRegistration(OWNER, WORKSPACE, registration.template_id, 1, "0" * 64,
                                           registration.step_bindings)
    with pytest.raises(CollaborationWorkbenchError, match="registration_step_mismatch"):
        CollaborationTemplateRegistration(OWNER, WORKSPACE, registration.template_id, 1,
            registration.definition_digest, tuple(reversed(registration.step_bindings)))


def test_reader_returns_scoped_immutable_snapshot_facts_and_opaque_refs(tmp_path: Path) -> None:
    database = prepare_database(tmp_path / "platform.db")
    definition = fixed_workflow_definitions()[0]
    database.create_or_get(OWNER, WORKSPACE, "workflow-a", client_token="workflow-a", definition=definition, now=100)
    reader = CollaborationWorkflowReader(database.db_path)
    context = reader.read_workflow(OWNER, WORKSPACE, "workflow-a")
    assert context.workflow_id == "workflow-a"
    assert context.definition_digest == hashlib.sha256(definition.snapshot).hexdigest()
    assert context.source_session_ref is None
    assert tuple(step.step_key for step in context.steps) == ("develop", "review", "test")
    with pytest.raises(CollaborationReaderError, match="workflow_not_found"):
        reader.read_workflow("other@example.test", WORKSPACE, "workflow-a")


def test_reader_is_read_only_and_bounds_list_and_step_cardinality(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    database = prepare_database(tmp_path / "platform.db")
    for index in range(52):
        database.create_or_get(OWNER, WORKSPACE, f"workflow-{index:03d}", client_token=f"token-{index}",
                               definition=fixed_workflow_definitions()[0], now=100)
    reader = CollaborationWorkflowReader(database.db_path)
    page = reader.list_workflows(OWNER, limit=50)
    assert len(page["workflows"]) == 50 and page["next_cursor"]
    connection_state = []
    original = reader._connect

    def measured():
        connection = original()
        connection_state.append((connection.execute("PRAGMA query_only").fetchone()[0],
                                 connection.execute("PRAGMA database_list").fetchone()[2]))
        return connection

    monkeypatch.setattr(reader, "_connect", measured)
    reader.read_workflow(OWNER, WORKSPACE, "workflow-000")
    assert connection_state and connection_state[-1][0] == 1
    assert Path(connection_state[-1][1]).resolve() == database.db_path.resolve()


@pytest.mark.parametrize("state", ["running", "waiting_node", "waiting_external", "waiting_approval", "failed", "unknown", "succeeded"])
def test_detail_projection_preserves_original_execution_state_and_step_evidence(state: str) -> None:
    definition = fixed_workflow_definitions()[0]
    from hub.domain.collaboration_workbench import CollaborationStepContext, WorkflowContext

    context = WorkflowContext(OWNER, "workflow-a", WORKSPACE, 7, hashlib.sha256(definition.snapshot).hexdigest(),
        definition.snapshot, None, (), tuple(CollaborationStepContext(step.step_key, 2, step.kind, None) for step in definition.steps))
    original = {
        "workflow_id": "workflow-a", "workspace_id": WORKSPACE, "template_id": definition.template_id,
        "template_revision": 1, "execution_state": state, "validation_state": "pending",
        "acceptance_state": "pending", "revision": 7, "reason_code": "original_reason",
        "created_at": "now", "updated_at": "now", "delivery_state": "in_progress",
        "delivery_digest": "a" * 64, "steps": [
            {"step_key": step.step_key, "generation": 2, "kind": step.kind, "execution_state": state if index == 0 else "pending",
             "validation_state": "pending", "subject_digest": None, "reason_code": "original_reason" if index == 0 else None,
             "outputs": [], "evidence": []}
            for index, step in enumerate(definition.steps)
        ], "budget": [], "cancel_requested": False, "pause_requested": False, "admission_mode": "open",
    }
    projected = project_workflow_detail(original, context)
    assert projected["execution_state"] == state
    assert projected["steps"][0]["generation"] == 2
    assert projected["steps"][0]["reason_code"] == "original_reason"
    assert projected["acceptance_state"] == "pending"


def test_projection_rejects_live_template_or_registration_snapshot_drift() -> None:
    definition = fixed_workflow_definitions()[0]
    from hub.domain.collaboration_workbench import CollaborationStepContext, WorkflowContext

    context = WorkflowContext(OWNER, "workflow-a", WORKSPACE, 1, "b" * 64, definition.snapshot, None, (),
        tuple(CollaborationStepContext(step.step_key, 1, step.kind, None) for step in definition.steps))
    detail = {"workflow_id": "workflow-a", "workspace_id": WORKSPACE, "template_id": definition.template_id,
              "template_revision": 1, "steps": []}
    with pytest.raises(CollaborationWorkbenchError, match="workflow_snapshot_conflict"):
        project_workflow_detail(detail, context)


def test_application_adapter_delegates_controls_acceptance_and_rejects_unready_create() -> None:
    definition = fixed_workflow_definitions()[0]
    catalog_item = SimpleNamespace(definition=definition, owner_id=OWNER, workspace_id=WORKSPACE)
    operator = SimpleNamespace(catalog=SimpleNamespace(available=lambda owner: (catalog_item,) if owner == OWNER else ()),
        create=AsyncMock(), control=AsyncMock(return_value={"action": "retry"}),
        acceptance=AsyncMock(return_value={"action": "acceptance"}))
    service = CollaborationWorkbenchService(operator, SimpleNamespace(), registrations=())
    request = WorkflowCreateRequest(OWNER, WORKSPACE, definition.template_id, 1, (), "create", 1)
    with pytest.raises(CollaborationWorkbenchError, match="registration_required"):
        asyncio.run(service.create(request))
    registration = make_registration()
    service = CollaborationWorkbenchService(operator, SimpleNamespace(), registrations=(registration,))
    with pytest.raises(CollaborationWorkbenchError, match="registration_required"):
        asyncio.run(service.create(request))
    control = WorkflowControlRequest(OWNER, "workflow-a", "retry", 9, "retry", "develop", 2)
    asyncio.run(service.control(control))
    accept = WorkflowAcceptanceRequest(OWNER, "workflow-a", "accepted", "a" * 64, 9, "accept")
    asyncio.run(service.acceptance(accept))
    operator.create.assert_not_awaited()
    operator.control.assert_awaited_once_with(control)
    operator.acceptance.assert_awaited_once_with(accept)


def test_reader_and_projection_never_return_dispatch_or_secret_material(tmp_path: Path) -> None:
    database = prepare_database(tmp_path / "platform.db")
    definition = fixed_workflow_definitions()[0]
    database.create_or_get(OWNER, WORKSPACE, "workflow-a", client_token="workflow-a", definition=definition, now=100)
    context = CollaborationWorkflowReader(database.db_path).read_workflow(OWNER, WORKSPACE, "workflow-a")
    serialized = json.dumps(context.as_dict(), sort_keys=True)
    for forbidden in ("client_token", "dispatch_token", "payload_hash", "resolved_snapshot", "secret_ref", "command_json"):
        assert forbidden not in serialized


def service_setup(tmp_path: Path, *, index: int = 0, definition=None):
    """Real operator/coordinator stores with a non-executing registration fixture."""
    from hub.application.workflow_operator import WorkflowOperatorService
    from hub.application.workflow_control import WorkflowControlService
    from hub.application.workflow_coordinator import RegisteredWorkflowPlan, WorkflowCoordinator
    from hub.application.workflow_templates import RegisteredWorkflowTemplate, WorkflowTemplateCatalog
    from hub.infrastructure.workflow_control_repository import WorkflowControlRepository
    from hub.infrastructure.workflow_operator_repository import WorkflowOperatorRepository
    from hub.infrastructure.workflow_inputs import WorkflowArtifactInputAuthorizer
    from hub.infrastructure.workflow_input_resolver import WorkflowArtifactInputResolver
    from hub.domain.workflow_execution import ExecutorCapabilities

    database = prepare_database(tmp_path / "platform.db")
    definition = definition or fixed_workflow_definitions()[index]
    registration = make_registration(index=index, definition=definition)

    class Metadata:
        extra = {}

        def get(self, owner, workspace, artifact):
            if (owner, workspace, artifact) in self.extra:
                return self.extra[(owner, workspace, artifact)]
            for step in definition.steps:
                for named in step.contract.input_refs:
                    ref = named.reference
                    ref = getattr(ref, "source_bundle", ref)
                    if getattr(ref, "artifact_id", None) == artifact:
                        return {"artifact_id": artifact, "owner_id": owner, "workspace_id": workspace,
                                "sha256": ref.sha256, "size": ref.size}
            return None

    class RegistrationExecutor:
        capabilities = ExecutorCapabilities(True, True, True)

        def supports_workflow(self, candidate, step_key):
            return candidate == definition and step_key in {step.step_key for step in definition.steps}

        async def create_or_lookup(self, *args):
            raise AssertionError("readiness must not execute a workflow")

    catalog = WorkflowTemplateCatalog((RegisteredWorkflowTemplate(OWNER, WORKSPACE, definition),))
    metadata = Metadata()
    authorizer = WorkflowArtifactInputAuthorizer(database, metadata)
    controls = WorkflowControlService(WorkflowControlRepository(database), clock=lambda: 100, input_authorizer=authorizer)
    operator = WorkflowOperatorService(WorkflowOperatorRepository(database, authorizer), controls, catalog,
                                       clock=lambda: 100, identity=lambda: "workflow-a")
    plans = tuple(RegisteredWorkflowPlan(OWNER, WORKSPACE, registration.definition_digest, step.step_key,
        binding.executor_ref, binding.policy_ref, "target-" + step.step_key, 1, 0, 0)
        for step, binding in zip(definition.steps, registration.step_bindings))
    executors = tuple((OWNER, WORKSPACE, "target-" + step.step_key, RegistrationExecutor()) for step in definition.steps)
    coordinator = WorkflowCoordinator(database, worker_id="workbench-test", clock=lambda: 100,
        registrations=plans, executors=executors, dispatch_enabled=True,
        input_resolver=WorkflowArtifactInputResolver(database, metadata))
    service = CollaborationWorkbenchService(operator, CollaborationWorkflowReader(database.db_path),
        registrations=(registration,), coordinator=coordinator)
    return SimpleNamespace(database=database, definition=definition, operator=operator, service=service,
                           coordinator=coordinator, registration=registration, metadata=metadata)


@pytest.mark.parametrize("index", range(3))
def test_exact_registered_presets_create_only_through_original_operator(tmp_path: Path, index: int) -> None:
    setup = service_setup(tmp_path, index=index)
    request = WorkflowCreateRequest(OWNER, WORKSPACE, setup.definition.template_id, 1,
        setup.definition.steps[0].contract.input_refs, "create", 1)
    first = asyncio.run(setup.service.create(request))
    second = asyncio.run(setup.service.create(request))
    assert first == second and first["workflow_id"] == "workflow-a"
    with setup.database.transaction(write=False) as connection:
        assert connection.execute("SELECT count(*) FROM workflow_runs").fetchone()[0] == 1
        assert connection.execute("SELECT count(*) FROM workflow_dispatches").fetchone()[0] == 0
    detail = asyncio.run(setup.service.detail(OWNER, "workflow-a"))
    assert detail["definition_digest"] == setup.registration.definition_digest
    assert detail["input_refs"] == json.loads(setup.definition.steps[0].contract.snapshot)["input_refs"]
    assert detail["execution_ready"] is True


@pytest.mark.parametrize("change,code", [("dispatch", "dispatch_disabled"), ("plan", "registration_required"),
    ("executor", "executor_missing"), ("support", "executor_unsupported"), ("policy", "registration_stale")])
def test_readiness_rechecks_original_coordinator_installation_each_time(tmp_path: Path, change: str, code: str) -> None:
    setup = service_setup(tmp_path)
    assert setup.service.templates(OWNER, WORKSPACE)["templates"][0]["execution_ready"] is True
    key = (OWNER, WORKSPACE, setup.registration.definition_digest, "develop")
    if change == "dispatch":
        setup.coordinator.dispatch_enabled = False
    elif change == "plan":
        del setup.coordinator.registrations[key]
    elif change == "executor":
        del setup.coordinator.dispatchers[(OWNER, WORKSPACE, "target-develop")]
    elif change == "support":
        setup.coordinator.dispatchers[(OWNER, WORKSPACE, "target-develop")].executor.supports_workflow = lambda *args: False
    else:
        setup.coordinator.registrations[key] = replace(setup.coordinator.registrations[key], policy_ref=CatalogRef("stale", 2))
    status = setup.service.templates(OWNER, WORKSPACE)["templates"][0]
    assert status["execution_ready"] is False and status["readiness_code"] == code
    with pytest.raises(CollaborationWorkbenchError, match=code):
        asyncio.run(setup.service.create(WorkflowCreateRequest(OWNER, WORKSPACE, "coding-delivery", 1, (), "create", 1)))


def test_readiness_rejects_static_registration_with_different_contract(tmp_path: Path) -> None:
    from hub.application.workflow_coordinator import RegisteredWorkflowStep
    from hub.domain.workflow_contract import resolve_contract
    from hub.domain.workflow_contract_types import AuthorizedInputs

    setup = service_setup(tmp_path)
    raw = json.loads(setup.definition.snapshot)
    raw["steps"][0]["contract"]["objective"] = "different fixed execution contract"
    different = parse_definition(canonical_json(raw))
    resolved = resolve_contract(different, AuthorizedInputs(OWNER, WORKSPACE, "develop", CatalogRef("coding.develop", 1), ()))
    key = (OWNER, WORKSPACE, setup.registration.definition_digest, "develop")
    setup.coordinator.registrations[key] = RegisteredWorkflowStep(
        setup.registration.definition_digest, resolved, "target-develop", 1, 0, 0)
    status = setup.service.templates(OWNER, WORKSPACE)["templates"][0]
    assert status["execution_ready"] is False and status["readiness_code"] == "registration_stale"


def test_template_input_projection_selects_exact_registered_revision(tmp_path: Path) -> None:
    from hub.application.workflow_templates import RegisteredWorkflowTemplate, WorkflowTemplateCatalog

    setup = service_setup(tmp_path, index=1)
    wrong = json.loads(setup.definition.snapshot)
    wrong["revision"] = 2
    wrong["steps"][0]["contract"]["input_refs"][0]["artifact_id"] = "wrong-revision-brief"
    changed = parse_definition(canonical_json(wrong))
    setup.operator.catalog = WorkflowTemplateCatalog((
        RegisteredWorkflowTemplate(OWNER, WORKSPACE, changed),
        RegisteredWorkflowTemplate(OWNER, WORKSPACE, setup.definition),
    ))
    status = setup.service.templates(OWNER, WORKSPACE)["templates"][1]
    assert status["execution_ready"] is True
    assert status["input_refs"][0]["artifact_id"] == "registered-brief"


def test_catalog_mutation_does_not_replace_saved_workflow_snapshot(tmp_path: Path) -> None:
    setup = service_setup(tmp_path, index=1)
    request = WorkflowCreateRequest(OWNER, WORKSPACE, setup.definition.template_id, 1,
        setup.definition.steps[0].contract.input_refs, "create", 1)
    asyncio.run(setup.service.create(request))
    setup.operator.catalog.templates.clear()
    detail = asyncio.run(setup.service.detail(OWNER, "workflow-a"))
    assert detail["definition_digest"] == setup.registration.definition_digest
    assert detail["readiness_code"] == "registration_stale"
    assert detail["steps"][0]["input_refs"][0]["artifact_id"] == "registered-brief"


def test_control_generation_idempotence_and_unknown_reconciliation_remain_original(tmp_path: Path) -> None:
    from hub.application.workflow_operator import WorkflowOperatorError

    setup = service_setup(tmp_path)
    asyncio.run(setup.service.create(WorkflowCreateRequest(OWNER, WORKSPACE, "coding-delivery", 1, (), "create", 1)))
    with setup.database.transaction() as connection:
        connection.execute("UPDATE workflow_steps SET state='unknown' WHERE step_key='develop'")
        connection.execute("UPDATE workflow_runs SET execution_state='unknown'")
    with pytest.raises(WorkflowOperatorError, match="unresolved_execution"):
        asyncio.run(setup.service.control(WorkflowControlRequest(OWNER, "workflow-a", "retry", 1, "retry", "develop", 1)))
    request = WorkflowControlRequest(OWNER, "workflow-a", "reconcile", 1, "reconcile", "develop", 1)
    first = asyncio.run(setup.service.control(request))
    assert asyncio.run(setup.service.control(request)) == first
    assert setup.database.current_steps(OWNER, "workflow-a")[0].state == "unknown"
    with setup.database.transaction(write=False) as connection:
        assert connection.execute("SELECT count(*) FROM workflow_reconciliation_requests").fetchone()[0] == 1
        assert connection.execute("SELECT count(*) FROM workflow_dispatches").fetchone()[0] == 0


@pytest.mark.parametrize("foreign_workspace", [WORKSPACE, "wrong-workspace"])
def test_reader_cross_scope_is_not_found_and_no_raw_owner_is_projected(tmp_path: Path, foreign_workspace: str) -> None:
    setup = service_setup(tmp_path)
    asyncio.run(setup.service.create(WorkflowCreateRequest(OWNER, WORKSPACE, "coding-delivery", 1, (), "create", 1)))
    reader = setup.service.reader
    with pytest.raises(CollaborationReaderError, match="workflow_not_found"):
        reader.read_workflow("other@example.test" if foreign_workspace == WORKSPACE else OWNER,
                             foreign_workspace, "workflow-a")
    assert OWNER not in json.dumps(reader.read_workflow(OWNER, WORKSPACE, "workflow-a").as_dict())


@pytest.mark.parametrize("limit", [0, 51, 100, True, 1.0, "1"])
def test_workbench_read_limits_are_exact_and_bounded(tmp_path: Path, limit) -> None:
    setup = service_setup(tmp_path)
    with pytest.raises(CollaborationReaderError, match="invalid_limit"):
        setup.service.reader.list_workflows(OWNER, limit=limit)
    with pytest.raises(CollaborationWorkbenchError, match="invalid_limit"):
        asyncio.run(setup.service.list(OWNER, limit=limit))


def test_missing_and_symlink_stores_are_not_created_or_opened(tmp_path: Path) -> None:
    missing = tmp_path / "absent.db"
    with pytest.raises(CollaborationReaderError, match="workflow_store_unavailable"):
        CollaborationWorkflowReader(missing).list_workflows(OWNER)
    assert not missing.exists()
    database = prepare_database(tmp_path / "platform.db")
    link = tmp_path / "link.db"
    link.symlink_to(database.db_path)
    with pytest.raises(CollaborationReaderError, match="workflow_store_unavailable"):
        CollaborationWorkflowReader(link).list_workflows(OWNER)


def test_reader_retains_query_only_even_if_an_operation_attempts_a_write(tmp_path: Path) -> None:
    reader = CollaborationWorkflowReader(prepare_database(tmp_path / "platform.db").db_path)
    connection = reader._connect()
    try:
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            connection.execute("DELETE FROM workflow_runs")
    finally:
        connection.close()


def test_reader_rejects_future_schema_and_corrupted_snapshot(tmp_path: Path) -> None:
    setup = service_setup(tmp_path)
    asyncio.run(setup.service.create(WorkflowCreateRequest(OWNER, WORKSPACE, "coding-delivery", 1, (), "create", 1)))
    with setup.database.transaction() as connection:
        connection.execute("UPDATE workflow_schema_meta SET minimum_reader_version=999")
    with pytest.raises(CollaborationReaderError, match="workflow_store_unavailable"):
        setup.service.reader.read_workflow(OWNER, WORKSPACE, "workflow-a")
    with setup.database.transaction() as connection:
        connection.execute("UPDATE workflow_schema_meta SET minimum_reader_version=1")
        connection.execute("UPDATE workflow_runs SET definition_digest=?", ("0" * 64,))
    with pytest.raises(CollaborationReaderError, match="workflow_snapshot_invalid"):
        setup.service.reader.read_workflow(OWNER, WORKSPACE, "workflow-a")


def test_template_and_contract_values_are_deeply_immutable() -> None:
    definition = fixed_workflow_definitions()[1]
    with pytest.raises(FrozenInstanceError):
        definition.steps[0].contract.objective = "mutated"
    with pytest.raises(FrozenInstanceError):
        definition.steps[0].contract.input_refs[0].reference.artifact_id = "mutated"
    registration = make_registration(index=1)
    assert type(registration.definition_snapshot) is bytes
    with pytest.raises(FrozenInstanceError):
        registration.definition_digest = "0" * 64


def complete_delivery_fixture(setup) -> None:
    with setup.database.transaction() as connection:
        connection.execute("UPDATE workflow_steps SET state='succeeded',subject_digest=?", ("c" * 64,))
        connection.execute("UPDATE workflow_runs SET execution_state='succeeded'")
        for step in setup.definition.steps:
            for output in step.contract.output_specs:
                connection.execute("INSERT INTO workflow_artifact_refs VALUES(?,?,?,?,?,?,?,?,?)", (
                    OWNER, WORKSPACE, "workflow-a", step.step_key, 1, "output:" + output.output_key,
                    step.step_key + "-" + output.output_key, "b" * 64, 1))
            for validator in step.contract.validator_refs:
                connection.execute("INSERT INTO workflow_evidence VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,1,?)", (
                    OWNER, WORKSPACE, "workflow-a", step.step_key, 1, step.step_key + "-" + validator.id,
                    validator.id + "@" + str(validator.revision), "c" * 64, "independent-fixture", "passed",
                    step.step_key + "-report", "d" * 64, 1, "e" * 64, 100))


def test_acceptance_uses_original_delivery_digest_revision_and_idempotent_journal(tmp_path: Path) -> None:
    from hub.application.workflow_operator import WorkflowOperatorError

    setup = service_setup(tmp_path)
    asyncio.run(setup.service.create(WorkflowCreateRequest(OWNER, WORKSPACE, "coding-delivery", 1, (), "create", 1)))
    complete_delivery_fixture(setup)
    detail = asyncio.run(setup.service.detail(OWNER, "workflow-a"))
    assert detail["delivery_state"] == "awaiting_acceptance"
    request = WorkflowAcceptanceRequest(OWNER, "workflow-a", "accepted", detail["delivery_digest"], detail["revision"], "accept")
    first = asyncio.run(setup.service.acceptance(request))
    assert asyncio.run(setup.service.acceptance(request)) == first
    assert asyncio.run(setup.service.detail(OWNER, "workflow-a"))["delivery_state"] == "delivered"
    with pytest.raises(WorkflowOperatorError, match="revision_conflict"):
        asyncio.run(setup.service.acceptance(replace(request, client_token="stale", delivery_digest="0" * 64)))
    with setup.database.transaction(write=False) as connection:
        assert connection.execute("SELECT count(*) FROM workflow_operations").fetchone()[0] == 1


def test_input_version_change_invalidates_prior_validation_and_acceptance(tmp_path: Path) -> None:
    from hub.domain.workflow_contract_types import ArtifactReference, NamedReference

    setup = service_setup(tmp_path, index=1)
    asyncio.run(setup.service.create(WorkflowCreateRequest(OWNER, WORKSPACE, setup.definition.template_id, 1,
        setup.definition.steps[0].contract.input_refs, "create", 1)))
    complete_delivery_fixture(setup)
    before = asyncio.run(setup.service.detail(OWNER, "workflow-a"))
    asyncio.run(setup.service.acceptance(WorkflowAcceptanceRequest(OWNER, "workflow-a", "accepted",
        before["delivery_digest"], before["revision"], "accept")))
    accepted = asyncio.run(setup.service.detail(OWNER, "workflow-a"))
    reference = ArtifactReference("brief-version-2", "f" * 64, 2)
    setup.metadata.extra[(OWNER, WORKSPACE, reference.artifact_id)] = {"owner_id": OWNER, "workspace_id": WORKSPACE,
        "artifact_id": reference.artifact_id, "sha256": reference.sha256, "size": reference.size}
    asyncio.run(setup.service.control(WorkflowControlRequest(OWNER, "workflow-a", "invalidate", accepted["revision"],
        "revise-input", "investigate", 1, "new_brief", (NamedReference("brief", reference),))))
    refreshed = asyncio.run(setup.service.detail(OWNER, "workflow-a"))
    assert refreshed["acceptance_state"] == "pending" and refreshed["validation_state"] == "pending"
    assert [step["generation"] for step in refreshed["steps"]] == [2, 2]
    assert refreshed["steps"][0]["input_refs"][0]["artifact_id"] == "brief-version-2"
    assert refreshed["definition_digest"] == before["definition_digest"]
    assert all(not step["evidence"] for step in refreshed["steps"])
    with setup.database.transaction(write=False) as connection:
        assert connection.execute("SELECT count(*) FROM workflow_evidence WHERE is_current=0").fetchone()[0] == 2


def test_reader_gets_real_execution_session_and_fixed_resolved_input_version(tmp_path: Path) -> None:
    from test_workflow_coordinator import make_setup

    setup = make_setup(tmp_path, source={"artifact_id": "fixed-source", "sha256": "a" * 64, "size": 2})
    for _ in range(3):
        setup.tick()
    context = CollaborationWorkflowReader(setup.repository.db_path).read_workflow(OWNER, WORKSPACE, "workflow-a")
    assert context.steps[0].source_session_ref
    assert "execution" not in context.steps[0].source_session_ref
    assert context.steps[0].inputs_resolved is True
    assert context.steps[0].input_refs[0].reference.sha256 == "a" * 64
    assert context.steps[0].target_ref == opaque_target_ref(OWNER, WORKSPACE, "node-a")


def test_root_rebinding_can_freeze_a_new_registered_definition_without_changing_contract_policy(tmp_path: Path) -> None:
    from hub.domain.workflow_contract_types import ArtifactReference, NamedReference

    base = fixed_workflow_definitions()[1]
    raw = json.loads(base.snapshot)
    root = rebind_contract(base.steps[0].contract, (NamedReference("brief", ArtifactReference("real-brief", "a" * 64, 2)),))
    raw["steps"][0]["contract"] = json.loads(root.snapshot)
    definition = parse_definition(canonical_json(raw))
    setup = service_setup(tmp_path, index=1, definition=definition)
    asyncio.run(setup.service.create(WorkflowCreateRequest(OWNER, WORKSPACE, definition.template_id, 1,
        root.input_refs, "create", 1)))
    detail = asyncio.run(setup.service.detail(OWNER, "workflow-a"))
    assert detail["input_refs"][0]["artifact_id"] == "real-brief"
    assert detail["definition_digest"] != hashlib.sha256(base.snapshot).hexdigest()


def test_separate_reads_with_revision_or_generation_drift_fail_closed(tmp_path: Path) -> None:
    setup = service_setup(tmp_path)
    asyncio.run(setup.service.create(WorkflowCreateRequest(OWNER, WORKSPACE, "coding-delivery", 1, (), "create", 1)))
    detail = asyncio.run(setup.operator.detail(OWNER, "workflow-a"))
    context = setup.service.reader.read_workflow(OWNER, WORKSPACE, "workflow-a")
    with pytest.raises(CollaborationWorkbenchError, match="workflow_projection_changed"):
        project_workflow_detail({**detail, "revision": detail["revision"] + 1}, context)
    detail["steps"][0]["generation"] += 1
    with pytest.raises(CollaborationWorkbenchError, match="workflow_snapshot_conflict"):
        project_workflow_detail(detail, context)


def test_projection_removes_accidental_extra_private_fields_from_original_dto(tmp_path: Path) -> None:
    setup = service_setup(tmp_path)
    asyncio.run(setup.service.create(WorkflowCreateRequest(OWNER, WORKSPACE, "coding-delivery", 1, (), "create", 1)))
    detail = asyncio.run(setup.operator.detail(OWNER, "workflow-a"))
    context = setup.service.reader.read_workflow(OWNER, WORKSPACE, "workflow-a")
    detail["command_json"] = "secret-command"
    detail["steps"][0]["dispatch_token"] = "secret-dispatch"
    public = project_workflow_detail(detail, context)
    assert "secret-" not in json.dumps(public)


def test_reader_never_selects_secret_columns_or_reads_input_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    setup = service_setup(tmp_path, index=1)
    asyncio.run(setup.service.create(WorkflowCreateRequest(OWNER, WORKSPACE, setup.definition.template_id, 1,
        setup.definition.steps[0].contract.input_refs, "create", 1)))
    original = sqlite3.connect
    connections = []

    def guarded(database_uri, *args, **kwargs):
        assert "mode=ro" in str(database_uri) and kwargs.get("uri") is True
        connection = original(database_uri, *args, **kwargs)
        connections.append(connection)

        def authorize(action, table, column, *extra):
            if action == sqlite3.SQLITE_READ and column in {"client_token", "request_digest", "token", "payload_hash", "command_json", "config_snapshot"}:
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        connection.set_authorizer(authorize)
        return connection

    def no_file_read(*args, **kwargs):
        raise AssertionError("reader may not load a workspace or artifact file")

    monkeypatch.setattr(sqlite3, "connect", guarded)
    monkeypatch.setattr(Path, "read_bytes", no_file_read)
    monkeypatch.setattr(Path, "read_text", no_file_read)
    monkeypatch.setattr(Path, "open", no_file_read)
    context = setup.service.reader.read_workflow(OWNER, WORKSPACE, "workflow-a")
    assert context.input_refs[0].reference.artifact_id == "registered-brief"
    assert setup.service.reader.list_workflows(OWNER)["workflows"][0]["workflow_id"] == "workflow-a"
    assert len(connections) == 2


def test_reader_rejects_extra_current_steps_and_current_contract_mutation(tmp_path: Path) -> None:
    setup = service_setup(tmp_path)
    asyncio.run(setup.service.create(WorkflowCreateRequest(OWNER, WORKSPACE, "coding-delivery", 1, (), "create", 1)))
    with setup.database.transaction() as connection:
        connection.execute("INSERT INTO workflow_steps(owner_id,workspace_id,workflow_id,step_key,generation,position,kind,contract_snapshot,created_at,updated_at) "
            "VALUES(?,?,?,?,1,0,?,?,100,100)", (OWNER, WORKSPACE, "workflow-a", "unexpected", "native_run", setup.definition.steps[0].contract.snapshot))
    with pytest.raises(CollaborationReaderError, match="workflow_cardinality"):
        setup.service.reader.read_workflow(OWNER, WORKSPACE, "workflow-a")
    with setup.database.transaction() as connection:
        connection.execute("UPDATE workflow_steps SET is_current=0 WHERE step_key='unexpected'")
        raw = json.loads(setup.definition.steps[0].contract.snapshot)
        raw["objective"] = "mutable contract corruption"
        connection.execute("UPDATE workflow_steps SET contract_snapshot=? WHERE step_key='develop'", (canonical_json(raw),))
    with pytest.raises(CollaborationReaderError, match="workflow_snapshot_invalid"):
        setup.service.reader.read_workflow(OWNER, WORKSPACE, "workflow-a")


def test_reader_cursor_is_bound_to_owner_workspace_and_canonical_encoding(tmp_path: Path) -> None:
    setup = service_setup(tmp_path)
    for index in range(3):
        setup.database.create_or_get(OWNER, WORKSPACE, f"workflow-{index}", client_token=f"create-{index}",
                                     definition=setup.definition, now=100)
    first = setup.service.reader.list_workflows(OWNER, workspace_id=WORKSPACE, limit=2)
    second = setup.service.reader.list_workflows(OWNER, workspace_id=WORKSPACE, limit=2, before=first["next_cursor"])
    assert len(first["workflows"]) == 2 and len(second["workflows"]) == 1
    assert not ({item["workflow_id"] for item in first["workflows"]} & {item["workflow_id"] for item in second["workflows"]})
    for owner, workspace, cursor in (("other@example.test", WORKSPACE, first["next_cursor"]),
                                     (OWNER, "other-workspace", first["next_cursor"]),
                                     (OWNER, WORKSPACE, first["next_cursor"] + "=")):
        with pytest.raises(CollaborationReaderError, match="invalid_cursor"):
            setup.service.reader.list_workflows(owner, workspace_id=workspace, before=cursor)


@pytest.mark.parametrize("field,value", [("objective", "user instruction replaced contract"),
    ("validator_refs", []), ("policy_ref", {"id": "other", "revision": 2}),
    ("capability_requirements", [{"id": "arbitrary.shell", "revisions": [1]}])])
def test_registration_cannot_change_fixed_contract_semantics(field, value) -> None:
    base = fixed_workflow_definitions()[1]
    raw = json.loads(base.snapshot)
    raw["steps"][0]["contract"][field] = value
    changed = parse_definition(canonical_json(raw))
    with pytest.raises(CollaborationWorkbenchError, match="preset_definition_conflict"):
        make_registration(index=1, definition=changed)


def test_cross_owner_detail_acceptance_and_control_stop_at_original_authority(tmp_path: Path) -> None:
    from hub.application.workflow_operator import WorkflowOperatorError

    setup = service_setup(tmp_path)
    asyncio.run(setup.service.create(WorkflowCreateRequest(OWNER, WORKSPACE, "coding-delivery", 1, (), "create", 1)))
    original_reader = setup.service.reader
    setup.service.reader = SimpleNamespace(read_workflow=lambda *args: pytest.fail("foreign detail must not reach reader"))
    with pytest.raises(WorkflowOperatorError, match="workflow_not_found"):
        asyncio.run(setup.service.detail("other@example.test", "workflow-a"))
    with pytest.raises(WorkflowOperatorError, match="workflow_not_found"):
        asyncio.run(setup.service.control(WorkflowControlRequest("other@example.test", "workflow-a", "cancel", 1, "cancel")))
    with pytest.raises(WorkflowOperatorError, match="workflow_not_found"):
        asyncio.run(setup.service.acceptance(WorkflowAcceptanceRequest("other@example.test", "workflow-a", "accepted", "a" * 64, 1, "accept")))
    setup.service.reader = original_reader
    assert setup.database.get(OWNER, "workflow-a").revision == 1


def test_node_and_executor_labels_only_match_the_persisted_target(tmp_path: Path) -> None:
    setup = service_setup(tmp_path)
    asyncio.run(setup.service.create(WorkflowCreateRequest(OWNER, WORKSPACE, "coding-delivery", 1, (), "create", 1)))
    with setup.database.transaction() as connection:
        connection.execute("UPDATE workflow_steps SET target_key='target-develop' WHERE step_key='develop'")
    detail = asyncio.run(setup.service.detail(OWNER, "workflow-a"))
    assert detail["steps"][0]["node_label"] == "registered node"
    assert detail["steps"][0]["executor_ref"] == {"id": "coding.develop", "revision": 1}
    with setup.database.transaction() as connection:
        connection.execute("UPDATE workflow_steps SET target_key='different-node' WHERE step_key='develop'")
    detail = asyncio.run(setup.service.detail(OWNER, "workflow-a"))
    assert detail["steps"][0]["node_label"] is None and detail["steps"][0]["executor_ref"] is None
