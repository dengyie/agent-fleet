"""Legacy integration boundary for the original schema-2 fixed-test path.

This fixture intentionally supplies only the older preparation and run-target
registrations. It does not install the authenticated reader-24 fixed-test
participant, so the original coordinator must stop at ``ready`` without creating
a fixed-test command. Positive schema-2 execution is covered by the authenticated
reader-24 integration tests; this test preserves the legacy fail-closed boundary
and prevents a generic RunStepExecutor from becoming a fixed-test authority.
The configured launcher is test plumbing, never Linux confinement evidence.
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree

import pytest

import fleet_core.backends.sandbox as sandbox_backend
from fleet_core.control import generate_ed25519_keypair
from fleet_core.remote_workflow_test import REMOTE_TEST_ACTION
from fleet_core.workflow.contract import reference_values
from fleet_core.workflow.contract_types import CatalogRef, NamedReference
from fleet_core.workflow.validators import CODING_DELIVERY_TEST_RECIPE
from hub.application.workflow_coordinator import (
    RegisteredDagPreparation,
    RegisteredWorkflowPlan,
    WorkflowCoordinator,
)
from hub.application.workflow_dispatch import WorkflowDispatchService
from hub.bootstrap import create_app
from hub.config import FleetConfig
from hub.domain.artifact_receive import RegisteredNodeInputs
from hub.domain.capability import NodePolicy
from hub.domain.capability_execution import RegisteredCapabilityAction
from hub.infrastructure.capability_repository import CapabilityRepository
from hub.infrastructure.command_repository import CommandRepository
from hub.infrastructure.platform_db import PlatformRepository
from hub.infrastructure.workflow_dag_execution_reader import WorkflowDagExecutionReader
from hub.infrastructure.workflow_inputs import WorkflowArtifactInputAuthorizer
from hub.infrastructure.workflow_repository import WorkflowRepository
from hub.infrastructure.workflow_run_executor import RegisteredRunTarget, RunStepExecutor
from hub.platform.artifacts import ArtifactStore
from hub.platform.workflow_source import SourceExporter
from tests.test_capability_router import definition as capability_definition
from tests.test_remote_workflow_test_node import fixture_test_launcher
from tests.test_workflow_coordinator import Clock
from tests.test_workflow_dag import definition, parse, step
from tests.test_workflow_dag_preparation_integration import FlaskLoopbackTransport
from tests.test_workflow_repository import OWNER, WORKSPACE
from tests.test_workflow_source import git, repo_with_commit
from tools.platform.artifact_transfer import InputDirectory
from tools.platform.node_capabilities import LocalCapability, NodeCapabilityConfig
from tools.platform.node_runtime import NodeRuntime, NodeRuntimeConfig


WORKFLOW = "dag-fixed-test-integration"
STEP = "validate-source"
NODE = "node-a"
ADAPTER = CatalogRef("fixed-tests", 1)
POLICY = CatalogRef("fixed-test-policy", 1)
CAPABILITY = CatalogRef("coding.test", 1)


class _RuntimeLoopbackTransport(FlaskLoopbackTransport):
    """Original Flask endpoints also carry the real runtime capability report."""

    def request_bounded_json(self, method, url, body, headers, *, deadline,
                             should_cancel, max_response_bytes=65536):
        del deadline
        assert method == "POST" and not should_cancel()
        path = self._path(url)
        self.requests.append((method, path, json.loads(body), dict(headers)))
        response = self.client.post(path, data=body, headers=headers)
        assert len(response.data) <= max_response_bytes
        payload = response.get_json()
        self.responses.append((path, response.status_code, payload))
        return response.status_code, payload


@dataclass
class _OriginalFixedTestSlice:
    workflows: WorkflowRepository
    artifacts: ArtifactStore
    commands: CommandRepository
    coordinator: WorkflowCoordinator
    transport: _RuntimeLoopbackTransport
    runtime: NodeRuntime
    clock: Clock
    fingerprint: str

    def facts(self):
        return WorkflowDagExecutionReader(self.workflows).read(OWNER, WORKFLOW)

    def tick(self):
        result = asyncio.run(self.coordinator.tick(self.clock()))
        self.clock.now += 1
        assert result.failures == (), result.failures
        return result


def _original_slice(tmp_path: Path, *, test_source: str | None = None,
                    step_dependencies: tuple[tuple[str, tuple[str, ...]], ...] | None = None,
                    sandbox_refs: dict[str, str] | None = None) -> _OriginalFixedTestSlice:
    """Create every authority through its original public operation."""
    clock = Clock(100)
    private_key, public_key = generate_ed25519_keypair()
    db_path = tmp_path / "platform.db"
    artifacts = ArtifactStore(tmp_path / "artifacts", clock=clock)
    artifacts.root.mkdir(parents=True, exist_ok=True)
    platform = PlatformRepository(db_path)
    platform.init()
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    platform.upsert_workspace(OWNER, {"workspace_id": WORKSPACE, "root_path": str(workspace)})
    platform.create_conversation(OWNER, "fixed-test-execution", title="Fixed tests", workspace_id=WORKSPACE)
    platform.upsert_node(OWNER, {"node_id": NODE})
    credential = platform.provision_node_credential(OWNER, NODE, secret="n" * 40)["credential"]
    fingerprint = platform.authenticate_node_credential(NODE, "n" * 40)["credential_fingerprint"]

    original = WorkflowRepository(db_path)
    original.init()
    commands = CommandRepository(db_path, clock=clock)
    commands.init()
    # Use the actual backed-up migrations, without seeding any workflow rows,
    # coordinator lease, prepared snapshot, dispatch, reservation or receipt.
    for migrate, name in (
        (original.migrate_dag, "dag"),
        (original.migrate_workflow_routing, "routing"),
        (original.migrate_workflow_isolation, "isolation"),
        (original.migrate_workflow_preparation, "preparation"),
    ):
        assert migrate(enabled=True, artifact_root=artifacts.root,
                       backup_root=tmp_path / ("before-" + name)) is True
    workflows = WorkflowRepository(db_path, dag_creation_enabled=True,
        dag_preparation_enabled=True,
        dag_input_authorizer=WorkflowArtifactInputAuthorizer(original, artifacts))

    source, base, _, _ = repo_with_commit(tmp_path)
    (source / "test_fixed_source.py").write_text(
        "def test_fixed_source():\n    assert 6 * 7 == 42\n" if test_source is None else test_source,
        encoding="utf-8")
    git(source, "add", "test_fixed_source.py")
    git(source, "commit", "-qm", "fixed source test")
    exported = asyncio.run(SourceExporter(source, artifacts).export(
        OWNER, WORKSPACE, repository_id="fixed-test-source", base_commit=base,
        head_commit=git(source, "rev-parse", "HEAD"),
        tree_id=git(source, "rev-parse", "HEAD^{tree}")))
    declared = step(STEP, isolation={"mode": "isolated_writer", "workspace_ref": {"id": "fixed-test-slot", "revision": 1}})
    declared["kind"] = "validation"
    declared["contract"].update(
        objective="Run the registered fixed pytest recipe on the received source",
        input_refs=reference_values((NamedReference("source", exported.revision),)),
        output_specs=[
            {"output_key": "test_report", "kind": "artifact", "required": True, "max_bytes": 8192},
            {"output_key": "junit", "kind": "artifact", "required": True, "max_bytes": 32768},
        ],
        capability_requirements=[{"id": CAPABILITY.id, "revisions": [1]}],
        policy_ref={"id": POLICY.id, "revision": POLICY.revision},
        validator_refs=[{"id": "test-report", "revision": 1}],
        retry_class="manual_only",
        budget={"max_tokens": 0, "max_model_requests": 0,
                "max_active_seconds": 30, "max_wait_seconds": 60},
    )
    declarations = []
    for key, dependencies in step_dependencies or ((STEP, ()),):
        item = copy.deepcopy(declared)
        item["step_key"] = key
        item["requires"] = list(dependencies)
        if sandbox_refs is not None:
            item["isolation"]["workspace_ref"]["id"] = sandbox_refs[key]
        declarations.append(item)
    graph = parse({**definition(declarations), "template_id": "fixed-test-integration",
                   "max_parallel": 1, "budget": {"max_tokens": 0, "max_model_requests": 0}})
    run = workflows.create_dag(OWNER, WORKSPACE, WORKFLOW, client_token=WORKFLOW,
                               definition=graph, now=clock())

    capability = capability_definition(capability_id=CAPABILITY.id,
        adapter_id=ADAPTER.id, retry_class="manual_only")
    capabilities = CapabilityRepository(workflows, boot_id="fixed-test-hub-boot")
    capabilities.init()
    capabilities.register_definition(capability, now=clock())
    capabilities.register_node(NodePolicy(OWNER, NODE, (WORKSPACE,), (POLICY,),
        (CAPABILITY,), slot_limit=1, input_aliases=("source",),
        residency_aliases=("private",), allowed_risks=("workspace_read",)), now=clock())
    target = RegisteredRunTarget(OWNER, WORKSPACE, NODE, ADAPTER, POLICY,
        "fixed-test-execution", b'{"execution_node_id":"node-a"}',
        test_recipe=CatalogRef("coding-delivery-tests", 1), remote_test=True)
    executor = RunStepExecutor(workflows, target, clock=clock)
    # These are the existing consumed registration surfaces. The run adapter
    # establishes an original dispatcher but cannot authorize schema-2 work.
    # A future dedicated DAG registration must replace this baseline; merely
    # attaching a pure RegisteredDagFixedTest DTO here would be a false test.
    preparations = tuple(RegisteredDagPreparation(OWNER, WORKSPACE, run.definition_digest,
        item.step_key, ADAPTER, POLICY, NODE) for item in graph.steps)
    registration = RegisteredWorkflowPlan(OWNER, WORKSPACE, run.definition_digest,
        STEP, ADAPTER, POLICY, NODE, 1, 0, 0)
    config = FleetConfig.from_root(tmp_path / "hub", ingest_token="integration-ingest",
        dev_operator=OWNER, tasks_enabled=False, serve_frontend=False,
        platform_enabled=True, platform_db=db_path, platform_artifact_root=artifacts.root,
        platform_workflows_enabled=True, platform_workflow_dispatch_enabled=True,
        platform_capability_routing_enabled=True, platform_remote_execution_enabled=True,
        platform_artifact_transfer_enabled=True, platform_command_signing_raw=private_key,
        platform_require_command_signature=True)
    app = create_app(config, repositories={
        "platform": platform, "platform_commands": commands, "workflows": workflows,
        "capabilities": capabilities, "workflow_clock": clock,
        "workflow_dag_preparation_enabled": True,
        "workflow_dag_preparations": preparations, "workflow_steps": (registration,),
        "workflow_executors": ((OWNER, WORKSPACE, NODE, executor),),
        "workflow_capability_actions": (RegisteredCapabilityAction(ADAPTER.id, CAPABILITY, REMOTE_TEST_ACTION),),
        "workflow_node_inputs": (RegisteredNodeInputs(OWNER, WORKSPACE, NODE,
            (("source", "source", ".tar"),)),),
    })
    services = app.extensions["fleet"]["services"]
    services["platform_delivery"].clock = clock
    transport = _RuntimeLoopbackTransport(app.test_client())
    input_root = tmp_path / "node-inputs"
    input_root.mkdir(mode=0o700)
    runtime = NodeRuntime(NodeRuntimeConfig(
        node_id=NODE, credential=credential, workspace_id=WORKSPACE,
        workspace_root=workspace, journal_path=tmp_path / "node.db",
        hub_url="https://hub.invalid", public_key=public_key, worker_id="fixed-test-node",
        capabilities=frozenset({"artifact.receive", REMOTE_TEST_ACTION}),
        artifact_inputs=(("source", InputDirectory(input_root, frozenset({".tar"}))),),
        sandbox_launcher=fixture_test_launcher(), workflow_test_enabled=True,
        capability_config=NodeCapabilityConfig(1,
            (LocalCapability(capability, (REMOTE_TEST_ACTION,)),), (CAPABILITY,), slots=1),
    ), transport=transport, clock=clock)
    return _OriginalFixedTestSlice(workflows, artifacts, commands,
        services["workflow_coordinator"], transport, runtime, clock, fingerprint)


def _completed_report_count(value: _OriginalFixedTestSlice, outputs: tuple) -> int:
    """Count only complete original published report/JUnit pairs, never DTOs."""
    by_key = {row["output_key"]: row for row in outputs}
    if set(by_key) != {"output:test_report", "output:junit"}:
        return 0
    raw = value.artifacts.read(OWNER, WORKSPACE, by_key["output:test_report"]["artifact_id"])
    junit = value.artifacts.read(OWNER, WORKSPACE, by_key["output:junit"]["artifact_id"])
    report = json.loads(raw)
    assert report["recipe"] == {"id": "coding-delivery-tests", "revision": 1}
    assert report["passed"] is True and report["exit_code"] == 0
    assert report["junit_sha256"] == hashlib.sha256(junit).hexdigest()
    assert ElementTree.fromstring(junit).findall(".//testcase")
    assert b"test_fixed_source" in junit
    assert report["environment"]["recipe_argv_sha256"]
    return 1


def test_legacy_registered_dag_test_stops_before_execution_without_reader24_authority(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    value = _original_slice(tmp_path)
    dispatch_calls = []
    runner_calls = []
    pytest_processes = []
    authenticated_receipts = []
    dispatcher = value.coordinator.dispatchers[(OWNER, WORKSPACE, NODE)]
    assert type(value.coordinator) is WorkflowCoordinator
    assert type(dispatcher) is WorkflowDispatchService
    assert value.coordinator.dispatch_enabled is True
    original_dispatch = dispatcher.dispatch
    original_runner = value.runtime.workflow_test_executor.runner.run
    original_process = sandbox_backend.run_bounded
    original_receipt = value.commands.record_receipt

    async def dispatch(*args, **kwargs):
        dispatch_calls.append((args, kwargs))
        return await original_dispatch(*args, **kwargs)

    async def runner(*args, **kwargs):
        runner_calls.append((args, kwargs))
        return await original_runner(*args, **kwargs)

    def process(argv, **kwargs):
        if tuple(argv[-len(CODING_DELIVERY_TEST_RECIPE.argv):]) == CODING_DELIVERY_TEST_RECIPE.argv:
            pytest_processes.append(tuple(argv))
        return original_process(argv, **kwargs)

    def receipt(command_id, status, **kwargs):
        row = original_receipt(command_id, status, **kwargs)
        if row["action"] == REMOTE_TEST_ACTION and row["status"] == "succeeded":
            assert (kwargs["owner_id"], kwargs["node_id"], kwargs["credential_fingerprint"]) == (
                OWNER, NODE, value.fingerprint)
            authenticated_receipts.append(row)
        return row

    # Pass-through observations preserve the actual dispatch, runner, process,
    # credential authentication, signature and original receipt guards.
    monkeypatch.setattr(dispatcher, "dispatch", dispatch)
    monkeypatch.setattr(value.runtime.workflow_test_executor.runner, "run", runner)
    monkeypatch.setattr(sandbox_backend, "run_bounded", process)
    monkeypatch.setattr(value.commands, "record_receipt", receipt)
    try:
        value.tick()
        assert value.facts().steps[0].state == "waiting_node"
        assert value.runtime.poll_once(limit=1) == {"ok": True, "commands": 1, "receipts": 1}
        receive = next(row for row in value.transport.requests
            if row[0] == "POST" and row[1].endswith("/receipts"))
        assert receive[2]["status"] == "succeeded"
        assert value.commands.get(receive[2]["command_id"])["action"] == "artifact.receive"
        value.tick()
        assert value.facts().steps[0].resolved_snapshot is not None
        # Bounded normal operation also proves repeated ticks/polls cannot be
        # mistaken for a successful single fixed pytest execution.
        for _ in range(6):
            value.tick()
            assert value.runtime.poll_once(limit=1)["ok"] is True

        with value.workflows.transaction(write=False) as connection:
            scope = (OWNER, WORKFLOW)
            dispatches = connection.execute(
                "SELECT * FROM workflow_dispatches WHERE owner_id=? AND workflow_id=?", scope).fetchall()
            commands = connection.execute(
                "SELECT * FROM platform_commands WHERE owner_id=? AND action=?",
                (OWNER, REMOTE_TEST_ACTION)).fetchall()
            outboxes = connection.execute(
                "SELECT o.* FROM platform_command_outbox o JOIN platform_commands c USING(command_id) "
                "WHERE c.owner_id=? AND c.action=?", (OWNER, REMOTE_TEST_ACTION)).fetchall()
            outputs = tuple(connection.execute(
                "SELECT * FROM workflow_artifact_refs WHERE owner_id=? AND workflow_id=? "
                "AND step_key=? AND generation=1 AND output_key LIKE 'output:%'", (*scope, STEP)))
            evidence = connection.execute(
                "SELECT * FROM workflow_evidence WHERE owner_id=? AND workflow_id=? "
                "AND step_key=? AND generation=1 AND is_current=1", (*scope, STEP)).fetchall()
            child = connection.execute(
                "SELECT * FROM workflow_budget_reservations WHERE owner_id=? AND workflow_id=?", scope).fetchall()
            root = connection.execute(
                "SELECT * FROM workflow_dag_root_reservations WHERE owner_id=? AND workflow_id=?", scope).fetchall()
            capability_holds = connection.execute(
                "SELECT * FROM capability_reservations WHERE owner_id=? AND workflow_id=?", scope).fetchall()
            writer_holds = connection.execute(
                "SELECT * FROM workflow_dag_writer_leases WHERE owner_id=? AND workflow_id=?", scope).fetchall()
            # A DAG fixed test has no provider Run, messages, or usage rows.
            for table in ("runs", "messages", "platform_usage_events", "platform_usage_reservations", "platform_run_usage"):
                assert connection.execute(f"SELECT count(*) FROM {table} WHERE owner_id=?", (OWNER,)).fetchone()[0] == 0

        facts = value.facts()
        observed = {
            "original_dispatch_calls": len(dispatch_calls),
            "original_dispatch_rows": len(dispatches),
            "fixed_runner_calls": len(runner_calls),
            "actual_pytest_processes": len(pytest_processes),
            "fixed_test_commands": len(commands),
            "fixed_test_outboxes": len(outboxes),
            "authenticated_terminal_receipts": len(authenticated_receipts),
            "complete_report_and_junit": _completed_report_count(value, outputs),
            "passed_current_evidence": sum(row["result"] == "passed" and row["validator_id"] == "test-report@1" for row in evidence),
            "settled_zero_child": sum((row["settlement"], row["charged_tokens"], row["charged_requests"], row["child_request_id"]) == ("settled", 0, 0, None) for row in child),
            "settled_zero_root": sum((row["settlement"], row["charged_tokens"], row["charged_requests"]) == ("settled", 0, 0) for row in root),
            "released_capability_holds": sum(row["state"] == "released" and bool(row["release_evidence_digest"]) for row in capability_holds),
            "released_writer_holds": sum(row["state"] == "released" for row in writer_holds),
            "terminal_step": int(facts.steps[0].state == "succeeded"),
            "terminal_graph": int(facts.workflow.execution_state == "succeeded"),
        }
        assert facts.steps[0].state == "ready"
        assert facts.workflow.execution_state == "running"
        assert observed == {name: 0 for name in observed}, (
            "Legacy preparation/run registrations must not authorize fixed-test execution; "
            f"step={facts.steps[0].state}, graph={facts.workflow.execution_state}, observed={observed}"
        )
    finally:
        value.runtime.close_all()
