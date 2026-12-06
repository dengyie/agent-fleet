"""Real executor-path acceptance for fixed collaboration workflow presets."""
from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import replace
from types import SimpleNamespace

import pytest
from test_workflow_repository import OWNER, WORKSPACE, prepare_database

from hub.application.workflow_dispatch import WorkflowDispatchService
from hub.application.workflow_text_inputs import WorkflowTextInputs
from hub.domain.collaboration_workbench import fixed_workflow_definitions
from hub.domain.workflow_contract import (
    parse_definition,
    reference_values,
    resolve_contract,
)
from hub.domain.workflow_contract_types import (
    ArtifactReference,
    AuthorizedInputs,
    CatalogRef,
    InputBinding,
    NamedReference,
)
from hub.domain.workflow_execution import ExecutionObservation
from hub.domain.workflow_identity import canonical_json
from hub.infrastructure.platform_db import PlatformRepository
from hub.infrastructure.workflow_repository import WorkflowRepository
from hub.infrastructure.workflow_run_executor import (
    LegacyTaskTarget,
    RegisteredRunTarget,
    RunStepExecutor,
)
from hub.platform.artifacts import ArtifactStore


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def _completed_native(tmp_path, *, result: str = "# Findings\nOne durable execution authority.\n"):
    """Stop after the real worker succeeds, before output publication."""
    from hub.application.run_event_service import RunEventService
    from hub.application.run_worker_service import LocalRunWorkerService
    from hub.application.workflow_collaboration_delivery import (
        WorkflowCollaborationDeliveryService,
    )
    from hub.application.workflow_coordinator import (
        WorkflowCoordinator,
    )
    from hub.infrastructure.workflow_delivery_repository import (
        WorkflowDeliveryRepository,
    )
    from hub.infrastructure.workflow_input_resolver import WorkflowArtifactInputResolver
    from hub.infrastructure.workflow_native_memory_repository import (
        WorkflowNativeMemoryRepository,
    )
    from hub.platform.providers.base import ModelResponse

    repository = prepare_database(tmp_path / "platform.db")
    platform = PlatformRepository(repository.db_path)
    (tmp_path / "workspace").mkdir()
    platform.upsert_workspace(OWNER, {"workspace_id": WORKSPACE, "root_path": str(tmp_path / "workspace")})
    platform.upsert_model(OWNER, {"profile_id": "local", "provider": "deterministic", "model": "local"})
    platform.create_conversation(OWNER, "execution", title="Investigation", workspace_id=WORKSPACE)
    clock = Clock()
    store = ArtifactStore(tmp_path / "artifacts", clock=clock)
    brief = tmp_path / "brief.md"
    brief.write_text("Investigate the supplied architecture.\n", encoding="utf-8")
    metadata = store.put_file(OWNER, WORKSPACE, brief, name="brief.md", content_type="text/markdown")
    raw = json.loads(fixed_workflow_definitions()[1].snapshot)
    raw["steps"][0]["contract"]["input_refs"] = reference_values((NamedReference("brief", ArtifactReference(
        metadata["artifact_id"], metadata["sha256"], metadata["size"])),))
    definition = parse_definition(canonical_json(raw))
    targets = tuple(RegisteredRunTarget(OWNER, WORKSPACE, "native-" + step.step_key,
        CatalogRef(step.contract.capability_requirements[0].id, 1), step.contract.policy_ref, "execution",
        canonical_json({"model_profile_id": "local", "tool_policy": "acceptance_read_only", "provider_snapshot": {
            "provider": "deterministic", "model": "local", "provider_config": {}, "capabilities": {}}}),
        inline_text_inputs=True) for step in definition.steps)
    repository.configure_hub_input_targets(tuple(target.hub_input_target() for target in targets))
    delivery_repository = WorkflowDeliveryRepository(repository)
    delivery = WorkflowCollaborationDeliveryService(delivery_repository, store, clock=clock)
    from hub.application.collaboration_coding_delivery import (
        CollaborationCodingDeliveryService,
    )
    from hub.application.collaboration_execution import register_collaboration_execution

    coding = CollaborationCodingDeliveryService(delivery_repository, store, clock=clock)
    registration = register_collaboration_execution(definition, targets, workflows=repository, artifacts=store,
        clock=clock, coding_delivery=coding, native_delivery=delivery)
    executors = tuple(item[3] for item in registration.executors)
    coordinator = WorkflowCoordinator(repository, worker_id="coordinator", clock=clock, registrations=registration.plans,
        executors=registration.executors,
        dispatch_enabled=True, input_resolver=WorkflowArtifactInputResolver(repository, store))
    calls = []

    class Provider:
        def complete(self, messages, tools, *, request_observer=None):
            calls.append((messages, tools))
            return ModelResponse(kind="final", text=result)

    worker = LocalRunWorkerService(platform, RunEventService(platform, clock=clock), clock=clock,
        worker_id="native-worker", provider_factory=lambda profile: Provider(),
        workflow_memory_guard=WorkflowNativeMemoryRepository(repository, text_inputs=WorkflowTextInputs(store), clock=clock))
    repository.create_or_get(OWNER, WORKSPACE, "workflow-native", client_token="create", definition=definition, now=clock())
    for _ in range(6):
        tick = asyncio.run(coordinator.tick(clock()))
        assert not tick.failures
        completed = worker.run_once(OWNER)
        if completed is not None:
            assert completed["state"] == "succeeded"
            break
        clock.now += 2
    else:
        pytest.fail("native run was not dispatched")
    binding = repository.get_dispatch(OWNER, "workflow-native", "investigate", 1).binding
    assert binding is not None and len(calls) == 1
    return SimpleNamespace(repository=repository, platform=platform, store=store, clock=clock,
        definition=definition, targets=targets, executors=executors, delivery_repository=delivery_repository,
        delivery=delivery, coding=coding, registration=registration, coordinator=coordinator,
        worker=worker, binding=binding, calls=calls, brief=metadata)


@pytest.mark.parametrize("change", ["adapter", "inline", "policy"])
def test_native_factory_rejects_incomplete_or_incompatible_readiness(tmp_path, change) -> None:
    from hub.application.collaboration_execution import register_collaboration_execution
    from hub.domain.collaboration_workbench import CollaborationWorkbenchError

    fixture = _completed_native(tmp_path)
    config = json.loads(fixture.targets[0].config_snapshot)
    config.pop("tool_policy")
    replacement = {
        "adapter": {"adapter_ref": CatalogRef("unregistered-adapter", 1)},
        "inline": {"inline_text_inputs": False},
        "policy": {"config_snapshot": canonical_json(config)},
    }[change]
    targets = (replace(fixture.targets[0], **replacement), fixture.targets[1])
    with pytest.raises(CollaborationWorkbenchError, match="executor_unsupported"):
        register_collaboration_execution(fixture.definition, targets, workflows=fixture.repository,
            artifacts=fixture.store, clock=fixture.clock, coding_delivery=fixture.coding)


def test_native_publication_rejects_result_changed_inside_commit(tmp_path, monkeypatch) -> None:
    from hub.application.workflow_collaboration_delivery import (
        WorkflowCollaborationDeliveryError,
    )

    fixture = _completed_native(tmp_path)
    original = fixture.delivery_repository.commit

    def changed_result(target, operation, request_digest, record, *, now, **kwargs):
        with fixture.repository.transaction() as connection:
            connection.execute("UPDATE runs SET result_text=? WHERE owner_id=? AND run_id=?",
                ("# Replaced\nDifferent bytes after publication read.\n", OWNER, fixture.binding.run_id))
        return original(target, operation, request_digest, record, now=now, **kwargs)

    monkeypatch.setattr(fixture.delivery_repository, "commit", changed_result)
    with pytest.raises(WorkflowCollaborationDeliveryError, match="run_result_changed"):
        fixture.delivery.publish(fixture.binding)
    with fixture.repository.transaction(write=False) as connection:
        assert connection.execute("SELECT count(*) FROM workflow_operations").fetchone()[0] == 0
        assert connection.execute("SELECT count(*) FROM workflow_evidence").fetchone()[0] == 0
    assert len(fixture.calls) == 1


def test_native_publication_revision_race_retries_only_original_transaction(tmp_path, monkeypatch) -> None:
    fixture = _completed_native(tmp_path)
    original = fixture.delivery_repository.commit
    calls = []

    def conflict_once(*args, **kwargs):
        calls.append(args[1])
        if len(calls) == 1:
            with fixture.repository.transaction() as connection:
                connection.execute("UPDATE workflow_runs SET revision=revision+1")
        return original(*args, **kwargs)

    monkeypatch.setattr(fixture.delivery_repository, "commit", conflict_once)
    receipt = fixture.delivery.publish(fixture.binding)
    assert calls == ["collaboration_output", "collaboration_output"] and len(fixture.calls) == 1
    with fixture.repository.transaction(write=False) as connection:
        assert connection.execute("SELECT count(*) FROM workflow_operations").fetchone()[0] == 1
        assert connection.execute("SELECT count(*) FROM workflow_evidence").fetchone()[0] == 1
        assert connection.execute("SELECT count(*) FROM runs").fetchone()[0] == 1
        assert connection.execute("SELECT revision FROM workflow_runs").fetchone()[0] == receipt.revision


def test_native_lost_commit_response_recovers_receipt_before_artifact_io(tmp_path, monkeypatch) -> None:
    from hub.infrastructure.workflow_repository import WorkflowRepositoryError

    fixture = _completed_native(tmp_path)
    original = fixture.delivery_repository.commit
    calls = []

    def lost_response(*args, **kwargs):
        calls.append(args[1])
        result = original(*args, **kwargs)
        # A committed delivery remains recoverable after cancellation, expiry,
        # generation replacement, and removal of the artifact service.
        with fixture.repository.transaction() as connection:
            connection.execute("UPDATE workflow_runs SET cancel_requested=1")
            connection.execute("UPDATE workflow_steps SET is_current=0 WHERE step_key='investigate'")
            connection.execute("UPDATE workflow_dispatches SET stage='unknown' WHERE token=?", (fixture.binding.token,))
            connection.execute("UPDATE workspaces SET enabled=0")
        fixture.clock.now += 100000
        monkeypatch.setattr(fixture.delivery, "_read", lambda *args: pytest.fail("receipt recovery must not read artifacts"))
        monkeypatch.setattr(fixture.delivery, "_publish", lambda *args, **kwargs: pytest.fail("receipt recovery must not republish"))
        assert result.outputs
        raise WorkflowRepositoryError("workflow_store")

    monkeypatch.setattr(fixture.delivery_repository, "commit", lost_response)
    receipt = fixture.delivery.publish(fixture.binding)
    assert calls == ["collaboration_output"] and len(fixture.calls) == 1
    assert fixture.delivery.publish(fixture.binding) == receipt
    with fixture.repository.transaction(write=False) as connection:
        assert connection.execute("SELECT count(*) FROM workflow_operations").fetchone()[0] == 1
        assert connection.execute("SELECT count(*) FROM workflow_evidence").fetchone()[0] == 1
        assert connection.execute("SELECT revision FROM workflow_runs").fetchone()[0] == receipt.revision


@pytest.mark.parametrize("published", [False, True])
def test_native_unknown_requires_explicit_reconciliation_and_original_receipt(tmp_path, published) -> None:
    from hub.application.workflow_control import WorkflowControlService
    from hub.domain.workflow_control import WorkflowControlRequest
    from hub.infrastructure.workflow_control_repository import WorkflowControlRepository

    fixture = _completed_native(tmp_path)
    if published:
        fixture.delivery.publish(fixture.binding)
    with fixture.repository.transaction() as connection:
        connection.execute("UPDATE workflow_steps SET state='unknown' WHERE step_key='investigate'")
        connection.execute("UPDATE workflow_dispatches SET stage='unknown' WHERE step_key='investigate'")
        connection.execute("UPDATE workflow_runs SET execution_state='unknown',reason_code='inspection_failed'")
    fixture.clock.now += 2
    asyncio.run(fixture.coordinator.tick(fixture.clock()))
    assert fixture.repository.get(OWNER, "workflow-native").execution_state == "unknown"
    current = fixture.repository.get(OWNER, "workflow-native")
    control = WorkflowControlService(WorkflowControlRepository(fixture.repository), clock=fixture.clock)
    asyncio.run(control.execute(WorkflowControlRequest(OWNER, "workflow-native", "reconcile", current.revision,
        "reconcile-original", "investigate", 1)))
    fixture.clock.now += 2
    tick = asyncio.run(fixture.coordinator.tick(fixture.clock()))
    assert (not tick.failures) is published
    step = fixture.repository.current_steps(OWNER, "workflow-native")[0]
    assert step.state == ("succeeded" if published else "unknown")
    with fixture.repository.transaction(write=False) as connection:
        assert connection.execute("SELECT count(*) FROM workflow_operations WHERE client_token LIKE 'delivery:%'").fetchone()[0] == int(published)
        assert connection.execute("SELECT count(*) FROM runs").fetchone()[0] == 1
        assert connection.execute("SELECT count(*) FROM workflow_evidence").fetchone()[0] == int(published)
    assert len(fixture.calls) == 1


@pytest.mark.parametrize("change", ["cancel", "run_cancel", "deadline", "generation", "workspace", "frozen",
    "unknown", "config", "message", "payload", "validator", "input_hash"])
def test_native_unpublished_output_rechecks_authority_before_commit(tmp_path, monkeypatch, change) -> None:
    from hub.application.workflow_collaboration_delivery import (
        WorkflowCollaborationDeliveryError,
    )

    fixture = _completed_native(tmp_path)
    original = fixture.delivery_repository.commit

    def mutate_before_commit(*args, **kwargs):
        with fixture.repository.transaction() as connection:
            statements = {
                "cancel": "UPDATE workflow_runs SET cancel_requested=1",
                "run_cancel": "UPDATE runs SET cancel_requested=1",
                "deadline": "UPDATE workflow_steps SET active_deadline=1 WHERE step_key='investigate'",
                "generation": "UPDATE workflow_steps SET is_current=0 WHERE step_key='investigate'",
                "workspace": "UPDATE workspaces SET enabled=0",
                "frozen": "UPDATE workflow_schema_meta SET admission_mode='frozen'",
                "unknown": "UPDATE workflow_dispatches SET stage='unknown' WHERE step_key='investigate'",
                "message": "UPDATE messages SET content='changed'",
                "payload": "UPDATE workflow_dispatches SET payload_hash='aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa' WHERE step_key='investigate'",
            }
            if change in statements:
                connection.execute(statements[change])
            elif change == "config":
                config = json.loads(connection.execute("SELECT config_snapshot FROM runs").fetchone()[0])
                config["model_profile_id"] = "unregistered"
                connection.execute("UPDATE runs SET config_snapshot=?", (canonical_json(config).decode(),))
            else:
                raw = json.loads(connection.execute("SELECT resolved_snapshot FROM workflow_steps WHERE step_key='investigate'").fetchone()[0])
                if change == "validator":
                    raw["contract"]["validator_refs"][0]["revision"] = 2
                else:
                    raw["contract"]["input_refs"][0]["sha256"] = "a" * 64
                connection.execute("UPDATE workflow_steps SET resolved_snapshot=? WHERE step_key='investigate'", (canonical_json(raw),))
        return original(*args, **kwargs)

    monkeypatch.setattr(fixture.delivery_repository, "commit", mutate_before_commit)
    with pytest.raises(WorkflowCollaborationDeliveryError):
        fixture.delivery.publish(fixture.binding)
    with fixture.repository.transaction(write=False) as connection:
        assert connection.execute("SELECT count(*) FROM workflow_operations").fetchone()[0] == 0
        assert connection.execute("SELECT count(*) FROM workflow_evidence").fetchone()[0] == 0
        assert connection.execute("SELECT count(*) FROM workflow_artifact_refs WHERE output_key LIKE 'output:%'").fetchone()[0] == 0
        assert connection.execute("SELECT count(*) FROM runs").fetchone()[0] == 1
    assert len(fixture.calls) == 1


@pytest.mark.parametrize("change", ["hash", "scope"])
def test_native_publication_rechecks_input_artifact_bytes_and_scope(tmp_path, monkeypatch, change) -> None:
    from hub.application.workflow_collaboration_delivery import (
        WorkflowCollaborationDeliveryError,
    )

    fixture = _completed_native(tmp_path)
    if change == "hash":
        monkeypatch.setattr(fixture.store, "read", lambda *args: b"forged")
    else:
        original = fixture.store.get
        monkeypatch.setattr(fixture.store, "get", lambda *args: {**original(*args), "workspace_id": "other-workspace"})
    with pytest.raises(WorkflowCollaborationDeliveryError, match="artifact_hash_mismatch|reference_forbidden"):
        fixture.delivery.publish(fixture.binding)
    with fixture.repository.transaction(write=False) as connection:
        assert connection.execute("SELECT count(*) FROM workflow_operations").fetchone()[0] == 0
    assert len(fixture.calls) == 1


@pytest.mark.parametrize("result", [" \n", "Findings\0with a NUL", "x" * 8193, "字" * 12000],
    ids=["empty", "nul", "text-limit", "unicode-byte-limit"])
def test_native_structural_validation_records_failed_evidence_and_blocks_plan(tmp_path, result) -> None:
    fixture = _completed_native(tmp_path, result=result)
    receipt = fixture.delivery.publish(fixture.binding)
    assert receipt.evidence_key is not None
    assert fixture.store.read(OWNER, WORKSPACE, receipt.outputs[0].artifact.artifact_id) == result.encode("utf-8")
    for _ in range(3):
        fixture.clock.now += 2
        tick = asyncio.run(fixture.coordinator.tick(fixture.clock()))
        assert not tick.failures
    with fixture.repository.transaction(write=False) as connection:
        assert connection.execute("SELECT result FROM workflow_evidence").fetchone()[0] == "failed"
        assert connection.execute("SELECT count(*) FROM runs").fetchone()[0] == 1
        snapshot = fixture.repository._snapshots(connection, ("workflow-native",))[0]
    assert snapshot.workflow.validation_state == "failed"
    assert snapshot.steps[1].state == "pending"
    assert len(fixture.calls) == 1


@pytest.mark.parametrize("index,state", [(1, "running"), (2, "waiting_external")])
def test_fixed_presets_dispatch_through_original_run_executor_without_alternate_outbox(
    tmp_path, index: int, state: str,
) -> None:
    repository: WorkflowRepository = prepare_database(tmp_path / "platform.db")
    platform = PlatformRepository(repository.db_path)
    platform.upsert_workspace(OWNER, {"workspace_id": WORKSPACE, "root_path": str(tmp_path / "workspace")})
    platform.upsert_model(OWNER, {"profile_id": "local", "provider": "deterministic", "model": "local"})
    platform.create_conversation(OWNER, "execution", title="Collaboration", workspace_id=WORKSPACE)
    store = ArtifactStore(tmp_path / "artifacts", clock=lambda: 100)
    definition = fixed_workflow_definitions()[index]
    if index == 1:
        brief = tmp_path / "brief.md"
        brief.write_text("Investigate the supplied architecture and produce a plan.\n", encoding="utf-8")
        metadata = store.put_file(OWNER, WORKSPACE, brief, name="brief.md", content_type="text/markdown")
        raw = json.loads(definition.snapshot)
        raw["steps"][0]["contract"]["input_refs"] = reference_values((NamedReference("brief", ArtifactReference(
            metadata["artifact_id"], metadata["sha256"], metadata["size"])),))
        definition = parse_definition(canonical_json(raw))
    workflow = repository.create_or_get(OWNER, WORKSPACE, "workflow-a", client_token="create",
        definition=definition, now=100)
    claim = repository.claim_due(OWNER, worker_id="collaboration-test", now=100, limit=1, lease_seconds=60)[0]
    step = definition.steps[0]
    adapter = CatalogRef(step.contract.capability_requirements[0].id,
                         step.contract.capability_requirements[0].revisions[0])
    bindings = tuple(InputBinding(item.ref_key, OWNER, WORKSPACE, item.reference)
                     for item in step.contract.input_refs)
    resolved = resolve_contract(definition, AuthorizedInputs(OWNER, WORKSPACE, step.step_key, adapter, bindings))
    ready = repository.freeze_inputs(claim, step_key=step.step_key, generation=1, resolved=resolved,
        expected_revision=workflow.revision, now=101)
    repository.admit_step(claim, step_key=step.step_key, generation=1,
        expected_revision=ready.revision, target_key="collaboration-node", capacity=1,
        reserve_tokens=100, reserve_requests=2, now=102)

    if index == 1:
        target = RegisteredRunTarget(OWNER, WORKSPACE, "collaboration-node", adapter,
            step.contract.policy_ref, "execution", b'{"model_profile_id":"local","tool_policy":"acceptance_read_only","provider_snapshot":'
            b'{"provider":"deterministic","model":"local","provider_config":{},"capabilities":{}}}',
            inline_text_inputs=True)
    else:
        target = RegisteredRunTarget(OWNER, WORKSPACE, "collaboration-node", adapter,
            step.contract.policy_ref, "execution", b'{}',
            legacy_task=LegacyTaskTarget("mac-local", "codex", "agent-fleet"),
            source_repository_id="registered-repository")
    executor = RunStepExecutor(repository, target, clock=Clock(), text_inputs=WorkflowTextInputs(store))
    service = WorkflowDispatchService(repository, executor, clock=Clock())

    observation = asyncio.run(service.dispatch(claim, step_key=step.step_key, generation=1,
        expected_revision=repository.get(OWNER, "workflow-a").revision))
    assert observation.state == state and observation.binding.kind == "run"
    with repository.transaction(write=False) as connection:
        assert connection.execute("SELECT count(*) FROM runs").fetchone()[0] == 1
        assert connection.execute("SELECT count(*) FROM messages").fetchone()[0] == 1
        assert connection.execute("SELECT count(*) FROM workflow_dispatches WHERE stage='bound'").fetchone()[0] == 1
        assert connection.execute("SELECT count(*) FROM workflow_operations").fetchone()[0] == 0


def test_native_investigation_publishes_original_run_results_and_frozen_findings_handoff(tmp_path) -> None:
    from hub.application.run_event_service import RunEventService
    from hub.application.run_worker_service import LocalRunWorkerService
    from hub.application.workflow_collaboration_delivery import (
        WorkflowCollaborationDeliveryService,
    )
    from hub.application.workflow_coordinator import (
        RegisteredWorkflowPlan,
        WorkflowCoordinator,
    )
    from hub.infrastructure.collaboration_run_executor import (
        CollaborationRunStepExecutor,
    )
    from hub.infrastructure.workflow_delivery_repository import (
        WorkflowDeliveryRepository,
    )
    from hub.infrastructure.workflow_input_resolver import WorkflowArtifactInputResolver
    from hub.infrastructure.workflow_native_memory_repository import (
        WorkflowNativeMemoryRepository,
    )
    from hub.platform.providers.base import ModelResponse

    repository = prepare_database(tmp_path / "platform.db")
    platform = PlatformRepository(repository.db_path)
    (tmp_path / "workspace").mkdir()
    platform.upsert_workspace(OWNER, {"workspace_id": WORKSPACE, "root_path": str(tmp_path / "workspace")})
    platform.upsert_model(OWNER, {"profile_id": "local", "provider": "deterministic", "model": "local"})
    platform.create_conversation(OWNER, "execution", title="Collaboration", workspace_id=WORKSPACE)
    store = ArtifactStore(tmp_path / "artifacts", clock=lambda: 100)
    brief = tmp_path / "brief.md"
    brief.write_text("Investigate the supplied architecture and produce a plan.\n", encoding="utf-8")
    metadata = store.put_file(OWNER, WORKSPACE, brief, name="brief.md", content_type="text/markdown")
    raw = json.loads(fixed_workflow_definitions()[1].snapshot)
    raw["steps"][0]["contract"]["input_refs"] = reference_values((NamedReference("brief", ArtifactReference(
        metadata["artifact_id"], metadata["sha256"], metadata["size"])),))
    definition = parse_definition(canonical_json(raw))
    clock = Clock()
    delivery = WorkflowCollaborationDeliveryService(WorkflowDeliveryRepository(repository), store, clock=clock)
    targets = tuple(RegisteredRunTarget(OWNER, WORKSPACE, "native-" + step.step_key,
        CatalogRef(step.contract.capability_requirements[0].id, 1), step.contract.policy_ref, "execution",
        canonical_json({"model_profile_id": "local", "tool_policy": "acceptance_read_only", "provider_snapshot": {
            "provider": "deterministic", "model": "local", "provider_config": {}, "capabilities": {}}}),
        inline_text_inputs=True) for step in definition.steps)
    repository.configure_hub_input_targets(tuple(target.hub_input_target() for target in targets))
    executors = tuple(CollaborationRunStepExecutor(repository, target, clock=clock,
        text_inputs=WorkflowTextInputs(store), collaboration_delivery=delivery) for target in targets)
    plans = tuple(RegisteredWorkflowPlan(OWNER, WORKSPACE, hashlib.sha256(definition.snapshot).hexdigest(),
        step.step_key, target.adapter_ref, target.policy_ref, target.target_key, 1, 100, 2)
        for step, target in zip(definition.steps, targets))
    coordinator = WorkflowCoordinator(repository, worker_id="coordinator", clock=clock, registrations=plans,
        executors=tuple((OWNER, WORKSPACE, target.target_key, executor) for target, executor in zip(targets, executors)),
        dispatch_enabled=True, input_resolver=WorkflowArtifactInputResolver(repository, store))
    captured = []
    results = iter(("# Findings\nThe architecture has one durable authority.\n", "# Plan\n1. Preserve the authority.\n2. Test the bounded handoff.\n"))

    class Provider:
        def complete(self, messages, tools, *, request_observer=None):
            captured.append((messages, tools))
            return ModelResponse(kind="final", text=next(results))

    worker = LocalRunWorkerService(platform, RunEventService(platform, clock=clock), clock=clock,
        worker_id="native-worker", provider_factory=lambda profile: Provider(),
        workflow_memory_guard=WorkflowNativeMemoryRepository(repository, text_inputs=WorkflowTextInputs(store), clock=clock))
    repository.create_or_get(OWNER, WORKSPACE, "workflow-native", client_token="create", definition=definition, now=clock())
    for _ in range(12):
        tick = asyncio.run(coordinator.tick(clock()))
        if tick.failures:
            raise AssertionError([(error.code, repr(error.__cause__)) for error in tick.failures])
        worker.run_once(OWNER)
        clock.now += 2
    assert len(captured) == 2
    with repository.transaction(write=False) as connection:
        snapshot = repository._snapshots(connection, ("workflow-native",))[0]
    assert [step.state for step in snapshot.steps] == ["succeeded", "succeeded"]
    assert snapshot.workflow.validation_state == "passed"
    assert snapshot.workflow.acceptance_state == "pending"
    with repository.transaction(write=False) as connection:
        assert connection.execute("SELECT count(*) FROM workflow_operations").fetchone()[0] == 2
        assert connection.execute("SELECT count(*) FROM workflow_evidence WHERE result='passed'").fetchone()[0] == 2
        assert connection.execute("SELECT count(*) FROM runs").fetchone()[0] == 2
        evidence = connection.execute("SELECT validator_ref FROM workflow_evidence ORDER BY step_key").fetchall()
        assert [row[0] for row in evidence] == ["findings@1", "plan@1"]
        found = connection.execute("SELECT artifact_id FROM workflow_artifact_refs WHERE step_key='investigate' AND output_key='output:findings'").fetchone()[0]
    assert store.read(OWNER, WORKSPACE, found) == b"# Findings\nThe architecture has one durable authority.\n"
    assert "The architecture has one durable authority." in captured[1][0][0]["content"]
    assert all(tool["name"] == "workspace.list" for _messages, tools in captured for tool in tools)
    binding = repository.get_dispatch(OWNER, "workflow-native", "plan", 1).binding
    before = repository.get(OWNER, "workflow-native").revision
    assert asyncio.run(executors[1].inspect(binding)).state == "succeeded"
    assert repository.get(OWNER, "workflow-native").revision == before


@pytest.mark.parametrize("source_mismatch", [None, "base", "repository"])
def test_implementation_test_uses_source_task_and_original_fixed_test_worker(tmp_path, source_mismatch) -> None:
    from types import SimpleNamespace

    from test_workflow_source import git, repo_with_commit

    from fleet_core.backends.directory import DirectoryBackend
    from hub.application.collaboration_coding_delivery import (
        CollaborationCodingDeliveryService,
    )
    from hub.application.legacy_task_bridge import LegacyTaskBridge
    from hub.application.run_event_service import RunEventService
    from hub.application.run_worker_service import LocalRunWorkerService
    from hub.application.task_service import TaskHostPolicy, TaskService
    from hub.application.workflow_coding_delivery import WorkflowCodingDeliveryError
    from hub.application.workflow_test_execution import WorkflowTestExecutionService
    from hub.infrastructure.task_repository import SqliteTaskRepository
    from hub.infrastructure.workflow_delivery_repository import (
        WorkflowDeliveryRepository,
    )
    from hub.infrastructure.workflow_input_resolver import WorkflowArtifactInputResolver
    from hub.platform.workflow_source import SourceExporter
    from hub.platform.workflow_validators import FixedTestRunner

    repository = prepare_database(tmp_path / "platform.db")
    platform = PlatformRepository(repository.db_path)
    (tmp_path / "workspace").mkdir()
    platform.upsert_workspace(OWNER, {"workspace_id": WORKSPACE, "root_path": str(tmp_path / "workspace")})
    platform.create_conversation(OWNER, "execution", title="Implementation", workspace_id=WORKSPACE)
    store = ArtifactStore(tmp_path / "artifacts", clock=lambda: 100)
    (tmp_path / "root").mkdir()
    root_repo, root_base, root_head, root_tree = repo_with_commit(tmp_path / "root")
    (root_repo / "baseline.txt").write_text("frozen implementation baseline\n", encoding="utf-8")
    git(root_repo, "add", "baseline.txt")
    git(root_repo, "commit", "-qm", "baseline")
    root_head, root_tree = git(root_repo, "rev-parse", "HEAD"), git(root_repo, "rev-parse", "HEAD^{tree}")
    initial = tmp_path / "initial.tar"
    asyncio.run(SourceExporter(root_repo, store).export_archive(
        repository_id="registered-repository", base_commit=root_base, head_commit=root_head, tree_id=root_tree,
        destination=initial))
    initial_manifest = store.put_file(OWNER, WORKSPACE, initial, name="initial.tar", content_type="application/x-tar")
    raw = json.loads(fixed_workflow_definitions()[2].snapshot)
    raw["steps"][0]["contract"]["input_refs"][0].update(
        repository_id="registered-repository", base_commit=root_base, head_commit=root_head, tree_id=root_tree,
        source_bundle={"artifact_id": initial_manifest["artifact_id"], "sha256": initial_manifest["sha256"], "size": initial_manifest["size"]})
    definition = parse_definition(canonical_json(raw))
    repository.create_or_get(OWNER, WORKSPACE, "workflow-implementation", client_token="create", definition=definition, now=100)
    claim = repository.claim_due(OWNER, worker_id="coordinator", now=100, lease_seconds=60)[0]
    source_step = definition.steps[0]
    adapter = CatalogRef(source_step.contract.capability_requirements[0].id, 1)
    source_resolved = resolve_contract(definition, AuthorizedInputs(OWNER, WORKSPACE, "develop", adapter,
        tuple(InputBinding(item.ref_key, OWNER, WORKSPACE, item.reference) for item in source_step.contract.input_refs)))
    ready = repository.freeze_inputs(claim, step_key="develop", generation=1, resolved=source_resolved, expected_revision=1, now=101)
    repository.admit_step(claim, step_key="develop", generation=1, expected_revision=ready.revision, target_key="source-node",
        capacity=1, reserve_tokens=100, reserve_requests=2, now=102)
    tasks = SqliteTaskRepository(tmp_path / "tasks.db")
    tasks.init()
    task_service = TaskService(tasks, SimpleNamespace(read_current=lambda machine: {"reachable": True}),
        SimpleNamespace(emit=lambda *args, **kwargs: None), TaskHostPolicy(project_whitelist={"mac-local": ["agent-fleet"]}))
    clock = Clock()
    target = RegisteredRunTarget(OWNER, WORKSPACE, "source-node", adapter, source_step.contract.policy_ref, "execution",
        b"{}", LegacyTaskTarget("mac-local", "codex", "agent-fleet"), source_repository_id="registered-repository")
    source_executor = RunStepExecutor(repository, target, clock=clock)
    observation = asyncio.run(WorkflowDispatchService(repository, source_executor, clock=clock).dispatch(claim,
        step_key="develop", generation=1, expected_revision=repository.get(OWNER, "workflow-implementation").revision))
    bridge = LegacyTaskBridge(platform, task_service, tasks, clock=clock)
    bridge.process_once(OWNER)
    lease = tasks.lease_task(machine="mac-local", runner_id="fixture-runner", now=clock())
    repo = root_repo
    (repo / "src.txt").write_text("implemented\n", encoding="utf-8")
    (repo / "test_implementation.py").write_text("from pathlib import Path\ndef test_implementation():\n    assert Path('src.txt').read_text() == 'implemented\\n'\n", encoding="utf-8")
    git(repo, "add", "src.txt", "test_implementation.py")
    git(repo, "commit", "-qm", "implementation")
    head, tree = git(repo, "rev-parse", "HEAD"), git(repo, "rev-parse", "HEAD^{tree}")
    archive = tmp_path / "developer.tar"
    asyncio.run(SourceExporter(repo, store).export_archive(
        repository_id="different-repository" if source_mismatch == "repository" else "registered-repository",
        base_commit=root_base if source_mismatch == "base" else root_head,
        head_commit=head, tree_id=tree, destination=archive))
    delivery = WorkflowDeliveryRepository(repository, tasks)
    coding = CollaborationCodingDeliveryService(delivery, store, clock=clock, task_repository=tasks)
    if source_mismatch is not None:
        with pytest.raises(WorkflowCodingDeliveryError, match="source_base_mismatch|source_repository_mismatch"):
            asyncio.run(coding.record_task_source("mac-local", lease["attempt_id"], lease["nonce"], archive.read_bytes()))
        with repository.transaction(write=False) as connection:
            assert connection.execute("SELECT count(*) FROM workflow_operations").fetchone()[0] == 0
            assert connection.execute("SELECT count(*) FROM workflow_artifact_refs WHERE output_key LIKE 'output:%'").fetchone()[0] == 0
        return
    receipt = asyncio.run(coding.record_task_source("mac-local", lease["attempt_id"], lease["nonce"], archive.read_bytes()))
    assert {item.output_key for item in receipt.outputs} == {"source", "source_bundle"}
    tasks.complete_task(attempt_id=lease["attempt_id"], nonce=lease["nonce"],
        exit_code=0, log_summary="", diff_stat="", duration_s=1, now=clock())
    bridge.process_once(OWNER)
    repository.apply_observation(claim, repository.get_dispatch(OWNER, "workflow-implementation", "develop", 1),
        ExecutionObservation(observation.binding, "succeeded"), now=clock())
    test_step = definition.steps[1]
    test_adapter = CatalogRef(test_step.contract.capability_requirements[0].id, 1)
    # Resolve the prior source through the original artifact resolver, which verifies
    # the source metadata and bundle before freezing the test input.
    resolver = WorkflowArtifactInputResolver(repository, store)
    with repository.transaction(write=False) as connection:
        snap = repository._snapshots(connection, ("workflow-implementation",))[0]
    test_resolved = asyncio.run(resolver.resolve(snap, "test", test_adapter))
    ready = repository.freeze_inputs(claim, step_key="test", generation=1, resolved=test_resolved,
        expected_revision=repository.get(OWNER, "workflow-implementation").revision, now=clock())
    repository.admit_step(claim, step_key="test", generation=1, expected_revision=ready.revision, target_key="test-node",
        capacity=1, reserve_tokens=0, reserve_requests=0, now=clock())
    test_target = RegisteredRunTarget(OWNER, WORKSPACE, "test-node", test_adapter, test_step.contract.policy_ref, "execution",
        b"{}", test_recipe=CatalogRef("coding-delivery-tests", 1))
    from hub.application.collaboration_execution import register_collaboration_execution
    from hub.domain.collaboration_workbench import CollaborationWorkbenchError

    test_execution = WorkflowTestExecutionService(delivery, coding, clock=clock,
        runner=FixedTestRunner(backend_factory=DirectoryBackend))
    registration = register_collaboration_execution(definition, (target, test_target), workflows=repository,
        artifacts=store, clock=clock, coding_delivery=coding, test_execution=test_execution)
    assert tuple(item.step_key for item in registration.plans) == ("develop", "test")
    assert all(executor.supports_workflow(definition, step.step_key)
        for step, (_, _, _, executor) in zip(definition.steps, registration.executors))
    for invalid_targets, invalid_execution in (
        ((replace(target, source_repository_id="other-repository"), test_target), test_execution),
        ((replace(target, adapter_ref=CatalogRef("other-adapter", 1)), test_target), test_execution),
        ((target, test_target), None),
        ((target, test_target), SimpleNamespace(delivery=object())),
    ):
        with pytest.raises(CollaborationWorkbenchError, match="executor_unsupported"):
            register_collaboration_execution(definition, invalid_targets, workflows=repository,
                artifacts=store, clock=clock, coding_delivery=coding, test_execution=invalid_execution)
    test_executor = registration.executors[1][3]
    test_dispatch = asyncio.run(WorkflowDispatchService(repository, test_executor, clock=clock).dispatch(claim,
        step_key="test", generation=1, expected_revision=repository.get(OWNER, "workflow-implementation").revision))
    test_worker = LocalRunWorkerService(platform, RunEventService(platform, clock=clock), worker_id="test-worker", clock=clock,
        artifact_store=store, workflow_test_executor=test_execution, provider_factory=lambda profile: pytest.fail("no model"))
    assert test_worker.run_once(OWNER)["state"] == "succeeded"
    inspected = asyncio.run(test_executor.inspect(test_dispatch.binding))
    assert inspected.state == "succeeded"
    repository.apply_observation(claim, repository.get_dispatch(OWNER, "workflow-implementation", "test", 1),
        inspected, now=clock())
    with repository.transaction(write=False) as connection:
        assert [row[0] for row in connection.execute("SELECT output_key FROM workflow_artifact_refs WHERE step_key='test' AND output_key LIKE 'output:%'").fetchall()] == ["output:junit", "output:test_report"]
        snapshot = repository._snapshots(connection, ("workflow-implementation",))[0]
    assert [step.state for step in snapshot.steps] == ["succeeded", "succeeded"]
    assert snapshot.workflow.validation_state == "passed"
    assert snapshot.workflow.acceptance_state == "pending"
