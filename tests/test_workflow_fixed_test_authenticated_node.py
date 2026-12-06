"""Authenticated reader-23 fixed-test chain with an explicit L2 controller.

Registration, observation, capability guard, admission, dispatch, poll and
receipt are original authorities. The retained controller is fixture plumbing;
this suite cannot establish live Linux confinement or enable production gates.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import stat
import subprocess
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from fleet_core.artifact_receive import RegisteredNodeInputs
from fleet_core.capability import NodePolicy
from fleet_core.platform_command import canonical_command_bytes
from fleet_core.process.linux_sandbox_controller import (
    FixedTestControllerProfile,
    FixedTestProcessResult,
    LinuxSandboxController,
    LinuxSandboxRetainedSlotSnapshot,
    LinuxSandboxSlotFacts,
    SandboxClosureEvidence,
    _tree_digest,
)
from fleet_core.workflow.contract_types import ArtifactReference, CatalogRef
from fleet_core.workflow.dag_fixed_test_closure import (
    DagFixedTestClosureIssuerProvenance,
)
from fleet_core.workflow.dag_fixed_test_closure_codec import (
    parse_dag_fixed_test_authority_issued_closure_bytes,
)
from fleet_core.workflow.dag_fixed_test_codec import (
    DagFixedTestRequest,
    parse_dag_fixed_test_result,
)
from fleet_core.workflow.identity import canonical_json
from fleet_core.workflow.node_sandbox_identity import SandboxPin, qualification_identity
from hub.bootstrap import create_app
from hub.infrastructure.workflow_fixed_test_admission import WorkflowFixedTestAdmission
from hub.infrastructure.workflow_fixed_test_dispatch_writer import (
    WorkflowFixedTestDispatchWriter,
)
from tests.test_workflow_dag_fixed_test_contract import qualification, registration
from tests.test_workflow_dag_fixed_test_integration import (
    ADAPTER,
    CAPABILITY,
    NODE,
    OWNER,
    POLICY,
    STEP,
    _original_slice,
)
from tests.test_workflow_repository import WORKSPACE
from tools.platform.journal import NodeJournal
from tools.platform.linux_sandbox_slot_authority import (
    LinuxSandboxSlotAnchors,
    observe_retained_linux_slot,
)
from tools.platform.node_capabilities import NodeCapabilityFacts
from tools.platform.node_runtime import NodeRuntime
from tools.platform.workflow_fixed_test_admission import FixedTestAdmissionSource
from tools.platform.workflow_fixed_test_closure import TerminalClosurePublisher
from tools.platform.workflow_fixed_test_provider import RetainedLinuxFixedTestProvider
from tools.platform.workflow_sandbox_qualification import RetainedSandboxRoot


def _l2_controller(tmp_path, monkeypatch):
    """Retain descriptor identity while substituting Linux-only control ports."""
    root_path = tmp_path / "retained-source"
    root_path.mkdir(mode=0o700)
    root = RetainedSandboxRoot(root_path, host_ref="host-a", namespace_ref="ns-a")
    fd = os.open(root_path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    controller = LinuxSandboxController(FixedTestControllerProfile(qualification().resource_limits))
    controller._root, controller._source_fd = root, fd
    controller._scope_id = "authenticated-l2-scope"
    controller._cgroup = SimpleNamespace(fileno=lambda: fd)
    info = os.fstat(fd)
    controller._source_identity = (info.st_dev, info.st_ino, stat.S_IFMT(info.st_mode), info.st_mode & 0o7777)
    controller._defer_materialization, controller._source_sealed = True, False
    controller._source_digest, controller._source_entries = _tree_digest(fd, content=True)
    facts = LinuxSandboxSlotFacts(controller.scope_id, "boot-a", "1" * 64, "2" * 64,
        controller.profile.digest, "4" * 64, "5" * 64, controller.profile.limits)
    anchors = LinuxSandboxSlotAnchors(NODE, "boot-a", "host-a", "ns-a", "6" * 64,
        "7" * 64, facts.namespace_identity_digest)
    state = SimpleNamespace(facts=facts, events=[], captures=[], root=root, fd=fd,
        controller=controller, anchors=anchors, runtime=None)

    def snapshot(self):
        assert self is controller
        return LinuxSandboxRetainedSlotSnapshot(root, root.identity, controller._source_identity, state.facts)

    def seal(self):
        assert self is controller and self._materialization_open is None
        assert (root_path / "test_fixed_source.py").is_file()
        state.events.append("seal")
        self._source_sealed = True
        state.facts = replace(state.facts, control_domain_digest="8" * 64)

    def execute(self):
        assert self is controller and self._source_sealed
        state.events.append("pytest")
        home, temp = tmp_path / "recipe-home", tmp_path / "recipe-tmp"
        home.mkdir(exist_ok=True)
        temp.mkdir(exist_ok=True)
        environment = dict(self.profile.environment)
        environment.update(HOME=str(home), TMPDIR=str(temp),
            PYTHONPATH=str(Path(pytest.__file__).resolve().parents[1]))
        completed = subprocess.run(self.profile.argv, cwd=root_path, env=environment,
            capture_output=True, check=False, timeout=self.profile.limits.timeout_seconds)
        capture = FixedTestProcessResult(completed.returncode, completed.stdout,
            completed.stderr, (root_path / ".fleet-workflow-results.xml").read_bytes())
        state.captures.append(capture)
        return capture

    evidence = SandboxClosureEvidence(controller.scope_id, "a" * 64, "b" * 64, "c" * 64, "d" * 64)

    def confirm(self):
        assert self is controller
        state.events.append("confirm")
        return evidence

    monkeypatch.setattr(LinuxSandboxController, "retained_slot_snapshot", snapshot)
    monkeypatch.setattr(LinuxSandboxController, "seal_source", seal)
    monkeypatch.setattr(LinuxSandboxController, "execute", execute)
    monkeypatch.setattr(LinuxSandboxController, "stop", lambda self: state.events.append("stop"))
    monkeypatch.setattr(LinuxSandboxController, "confirm_closed", confirm)
    monkeypatch.setattr(LinuxSandboxController, "release", lambda self: pytest.fail("occupancy must remain held"))
    monkeypatch.setattr("tools.platform.workflow_fixed_test_provider._linux_runtime", lambda: True)
    observation = observe_retained_linux_slot(controller, anchors)
    state.qualification = replace(qualification(),
        physical_resource_key=qualification_identity(observation)[0],
        host_identity_digest=anchors.host_identity_digest,
        namespace_identity_digest=facts.namespace_identity_digest,
        launcher_digest=facts.launcher_digest, profile_digest=facts.profile_digest,
        runtime_digest=facts.runtime_digest, qualified_at=90.0, valid_until=1000.0)
    state.identity_digest = qualification_identity(observation)[1]
    return state


@pytest.fixture
def authenticated(tmp_path, monkeypatch):
    controller = _l2_controller(tmp_path, monkeypatch)
    try:
        yield _authenticated_ready(tmp_path, monkeypatch, controller)
    finally:
        if controller.runtime is not None:
            controller.runtime.close_all()
        os.close(controller.fd)
        controller.root._close()


@pytest.fixture
def authenticated_reader24(authenticated, tmp_path):
    """Install reader-24 before the queued command can execute.

    The plain ``authenticated`` fixture intentionally remains the explicit
    reader-23 legacy surface. Witness-producing Node tests opt into this
    fixture so migration backs up the complete pending pair before execution.
    """
    setup = authenticated
    value = setup.value
    assert value.workflows.migrate_workflow_fixed_test_execution_witness(
        enabled=True, artifact_root=value.artifacts.root,
        backup_root=tmp_path / "before-execution-witness",
        fixed_test_command_public_key=setup.public_key,
        fixed_test_source_command_public_key=value.workflows.artifact_input_public_key,
    ) is True
    yield setup

def _authenticated_ready(tmp_path: Path, monkeypatch, retained, *, coordinator_dispatch=False,
                         step_dependencies=None, sandbox_refs=None):
    # Host platform is an L2 fixture fact; no real Linux confinement is claimed.
    monkeypatch.setattr("tools.platform.workflow_remote_test.sys", SimpleNamespace(platform="linux"))
    value = _original_slice(tmp_path, step_dependencies=step_dependencies, sandbox_refs=sandbox_refs)
    retained.runtime = value.runtime
    value.tick()
    assert value.runtime.poll_once(limit=1) == {"ok": True, "commands": 1, "receipts": 1}
    value.tick()
    facts = value.facts()
    assert facts.steps[0].state == "ready"
    private = value.transport.client.application.extensions["fleet"]["config"].platform_command_signing_raw
    public = value.runtime.config.public_key
    assert value.workflows.migrate_workflow_fixed_test(enabled=True,
        artifact_root=value.artifacts.root, backup_root=tmp_path / "before-fixed-test")
    assert value.workflows.migrate_workflow_fixed_test_closure(enabled=True,
        artifact_root=value.artifacts.root, backup_root=tmp_path / "before-closure",
        fixed_test_command_public_key=public,
        fixed_test_source_command_public_key=value.workflows.artifact_input_public_key)
    assert value.workflows.migrate_workflow_fixed_test_qualification(enabled=True,
        artifact_root=value.artifacts.root, backup_root=tmp_path / "before-qualification",
        fixed_test_command_public_key=public,
        fixed_test_source_command_public_key=value.workflows.artifact_input_public_key)
    app = value.transport.client.application
    config = replace(app.extensions["fleet"]["config"],
        platform_workflow_fixed_test_qualification_enabled=True,
        platform_command_signing_raw=private)
    app = create_app(config, repositories=dict(app.extensions["fleet"]["repositories"]))
    value.transport.client = app.test_client()
    app.extensions["fleet"]["services"]["platform_delivery"].clock = value.clock
    service = app.extensions["fleet"]["services"]["workflow_fixed_test_qualification"]
    evidence_path = tmp_path / "qualification-evidence.json"
    evidence_path.write_bytes(b'{"kind":"authenticated-node-l2"}')
    evidence = value.artifacts.put_file(OWNER, WORKSPACE, evidence_path)
    policy = replace(retained.qualification,
        qualification_evidence=(ArtifactReference(
            evidence["artifact_id"], evidence["sha256"], evidence["size"]),))
    registered = replace(registration(), owner_id=OWNER, workspace_id=WORKSPACE,
        definition_digest=facts.scope.definition_digest, step_keys=tuple(item.step_key for item in facts.definition.steps),
        adapter_ref=ADAPTER, policy_ref=POLICY, capability_refs=(CAPABILITY,))
    registered_response = value.transport.client.post(
        "/api/platform/v1/workflow-fixed-test-qualifications/registrations",
        json={"registration": registered.payload(), "qualification_policy": policy.payload(),
              "expected_issuer": "retained-controller"},
        headers={"Origin": "http://localhost"})
    assert registered_response.status_code == 201, registered_response.get_json()
    observed_response = value.transport.client.post(
        "/api/platform/v1/nodes/fixed-test-qualifications/registration-a/observations",
        json={"registration": registered.payload(), "qualification": policy.payload(),
              "issuer_id": "retained-controller"},
        headers={"X-Platform-Node-Credential": value.runtime.config.credential})
    assert observed_response.status_code == 201, observed_response.get_json()
    capabilities = value.coordinator.capability_admission.capabilities
    capabilities.register_node(NodePolicy(OWNER, NODE, (WORKSPACE,),
        (CatalogRef(facts.definition.template_id, facts.definition.revision),),
        (CAPABILITY,), slot_limit=1, input_aliases=(registered.source_alias,),
        residency_aliases=("private",), allowed_risks=("workspace_read",)), now=value.clock())
    runtime_config = replace(value.runtime.config, public_key=public,
        capability_config=replace(value.runtime.config.capability_config, offer_revision=2))
    value.runtime.close_all()
    value.runtime = NodeRuntime(runtime_config, transport=value.transport, clock=value.clock,
        capability_observer=lambda: NodeCapabilityFacts("linux", "x86_64",
            (("python", "3.14.8"),), 2 << 30, 2 << 30))
    retained.runtime = value.runtime
    value.runtime.report_capabilities()
    admission = WorkflowFixedTestAdmission(capabilities, registered,
        sandbox_ref=facts.definition.steps[0].isolation.workspace_ref,
        qualification=policy, node_inputs=RegisteredNodeInputs(OWNER, WORKSPACE, NODE,
            ((registered.source_alias, registered.source_alias, ".tar"),)),
        enabled=True, qualification_repository=service.repository,
        qualification_issuer="retained-controller",
        sandbox_refs=tuple((item.step_key, item.isolation.workspace_ref)
            for item in facts.definition.steps) if sandbox_refs else ())
    writer = WorkflowFixedTestDispatchWriter(admission, value.commands,
        signing_key=private, enabled=True)
    if coordinator_dispatch:
        from hub.application.workflow_fixed_test_dispatch import WorkflowFixedTestCoordinatorDispatch
        from hub.infrastructure.workflow_fixed_test_coordinator import WorkflowFixedTestCoordinatorRepository

        assert value.workflows.migrate_workflow_fixed_test_execution_witness(
            enabled=True, artifact_root=value.artifacts.root,
            backup_root=tmp_path / "before-coordinator-witness",
            fixed_test_command_public_key=public,
            fixed_test_source_command_public_key=value.workflows.artifact_input_public_key)
        participant = WorkflowFixedTestCoordinatorDispatch(WorkflowFixedTestCoordinatorRepository(writer))
        dependencies = dict(app.extensions["fleet"]["repositories"])
        dependencies.update(workflow_clock=value.clock,
            workflow_dag_preparation_enabled=True,
            workflow_dag_preparations=tuple(value.coordinator.dag_preparations.values()),
            workflow_dag_fixed_test_dispatch_enabled=True,
            workflow_dag_fixed_test_dispatchers=(participant,))
        app = create_app(config, repositories=dependencies)
        value.transport.client = app.test_client()
        app.extensions["fleet"]["services"]["platform_delivery"].clock = value.clock
        value.coordinator = app.extensions["fleet"]["services"]["workflow_coordinator"]
        retained.dispatches = []
        original_dispatch = writer.dispatch_in_writer

        def observed_dispatch(*args, **kwargs):
            result = original_dispatch(*args, **kwargs)
            retained.dispatches.append(result)
            return result

        monkeypatch.setattr(writer, "dispatch_in_writer", observed_dispatch)
        value.tick()
        dispatch, = retained.dispatches
    else:
        claim, = value.workflows.claim_due(OWNER, worker_id="authenticated-fixed-test",
            now=value.clock(), limit=1, lease_seconds=60)
        with value.workflows.transaction() as connection:
            dispatch = writer.dispatch_in_writer(connection, claim, step_key=STEP,
                generation=1, expected_revision=facts.scope.workflow_revision, now=value.clock())
    _install_authenticated_provider(tmp_path, value, retained, dispatch, policy)
    return SimpleNamespace(value=value, dispatch=dispatch, policy=policy, registered=registered,
        public_key=public, service=service, app=app, retained=retained,
        command=value.commands.get(dispatch.command_id), writer=writer)


def _install_authenticated_provider(tmp_path, value, retained, dispatch, policy):
    """Bind a fresh retained controller to one original admitted command."""
    runtime_config = value.runtime.config
    command = value.commands.get(dispatch.command_id)
    digest = hashlib.sha256(canonical_command_bytes(command)).hexdigest()
    pin = SandboxPin(NODE, policy.node_boot_id, policy.physical_resource_key,
        retained.identity_digest, dispatch.context.context_digest, digest)

    class Resolver:
        def resolve_pin(self, **kwargs):
            assert kwargs["admitted_context"] is dispatch.context
            assert kwargs["qualification"] is policy
            assert kwargs["command_digest"] == digest
            return pin

    def factory(journal, receiver):
        retained.provider = RetainedLinuxFixedTestProvider(
            source=FixedTestAdmissionSource(dispatch.context, policy, Resolver()),
            controller=retained.controller, anchors=retained.anchors, receiver=receiver, journal=journal,
            publisher=TerminalClosurePublisher(value.artifacts, enabled=True),
            issuer=DagFixedTestClosureIssuerProvenance("retained-node-controller", "retained-controller", "e" * 64, "f" * 64),
            staging_directory=tmp_path / "provider-staging", clock=value.clock, enabled=True)
        return retained.provider

    value.runtime.close_all()
    value.runtime = NodeRuntime(replace(runtime_config, fixed_test_execution_provider_factory=factory),
        transport=value.transport, clock=value.clock,
        capability_observer=lambda: NodeCapabilityFacts("linux", "x86_64",
            (("python", "3.14.8"),), 2 << 30, 2 << 30))
    retained.runtime = value.runtime



def _fixed_receipt(setup):
    return [item for item in setup.value.transport.requests
            if item[1].endswith("/receipts")
            and item[2]["command_id"] == setup.dispatch.command_id][-1]


def _closure_rows(setup):
    with setup.value.workflows.transaction(write=False) as connection:
        return [dict(row) for row in connection.execute(
            "SELECT * FROM platform_fixed_test_closure_publications WHERE command_id=?",
            (setup.dispatch.command_id,))]


def _assert_held(setup):
    with setup.value.workflows.transaction(write=False) as connection:
        assert connection.execute("SELECT state FROM workflow_dag_writer_leases WHERE dispatch_token=?",
            (setup.dispatch.context.dispatch_token,)).fetchone()[0] == "held"
        assert connection.execute("SELECT settlement FROM workflow_budget_reservations WHERE owner_id=? AND workflow_id=? AND step_key=? AND generation=?",
            (OWNER, setup.dispatch.workflow_id, STEP, 1)).fetchone()[0] == "reserved"


def test_authenticated_admission_dispatch_poll_and_receipt_reaches_real_node_routes(authenticated_reader24):
    setup, value = authenticated_reader24, authenticated_reader24.value
    assert setup.dispatch.execution_authorized is False
    assert setup.dispatch.occupancy_retained is True
    missing = value.runtime.client.recover_fixed_test(setup.command)
    assert missing["status"] == "unknown" and missing["deferred"] is True
    assert missing["occupancy_retained"] is True
    assert setup.retained.captures == []
    assert value.runtime.poll_once(limit=1) == {"ok": True, "commands": 1, "receipts": 1}
    command = value.commands.get(setup.dispatch.command_id)
    assert command["status"] == "succeeded", command
    assert setup.retained.events[:4] == ["seal", "pytest", "stop", "confirm"]
    assert all(event == "confirm" for event in setup.retained.events[4:])
    assert b"1 passed" in setup.retained.captures[0].stdout
    parsed = parse_dag_fixed_test_result(canonical_json(command["result"]["result"]),
        request=DagFixedTestRequest.from_context(setup.dispatch.context))
    assert parsed.test_result.passed and b"test_fixed_source" in parsed.test_result.junit
    receipt = _fixed_receipt(setup)
    assert receipt[3]["X-Platform-Node-Credential"] == value.runtime.config.credential
    assert receipt[2]["journal_receipt"] == value.runtime.journal.terminal_receipt(setup.dispatch.command_id)
    closure, = _closure_rows(setup)
    transmitted = receipt[2]["closure_publication"]
    lineage = value.runtime.journal.fixed_test_closure_lineage(setup.dispatch.command_id)
    terminal_receipt = receipt[2]["journal_receipt"]
    from fleet_core.workflow.dag_fixed_test_receipt import DagFixedTestJournalReceipt
    assert transmitted["source_receipt_digest"] == DagFixedTestJournalReceipt(**terminal_receipt).receipt_digest
    assert closure["closure_bytes"] == base64.b64decode(transmitted["closure_bytes"], validate=True)
    assert closure["closure_bytes"] == value.artifacts.read(OWNER, WORKSPACE, lineage.artifact_id)
    assert (closure["closure_digest"], closure["closure_size"], closure["source_receipt_digest"],
        closure["publication_state"]) == (lineage.artifact_digest, lineage.artifact_size,
        transmitted["source_receipt_digest"], "published")
    assert lineage.source_receipt_digest != transmitted["source_receipt_digest"]
    with value.workflows.transaction(write=False) as connection:
        provenance = dict(connection.execute(
            "SELECT * FROM platform_command_receipt_provenance WHERE command_id=?",
            (setup.dispatch.command_id,)).fetchone())
        assert provenance["credential_fingerprint"] == value.fingerprint
        assert provenance["node_id"] == NODE
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
    saved = value.runtime.journal.get(setup.dispatch.command_id)
    assert saved["state"] == "succeeded" and saved["receipt_pending"] is False
    witness = value.runtime.journal.fixed_test_execution_witness(setup.dispatch.command_id)
    assert witness is not None
    assert witness["witness_digest"] == hashlib.sha256(witness["witness_bytes"]).hexdigest()
    assert witness["witness_size"] == len(witness["witness_bytes"])
    assert witness["receipt_digest"] == provenance["receipt_digest"]
    assert NodeJournal(value.runtime.journal.path).fixed_test_execution_witness(
        setup.dispatch.command_id) == witness
    assert setup.retained.provider._journal is value.runtime.journal
    assert value.runtime.client.handle(setup.command)["status"] == "succeeded"
    assert value.runtime.poll_once(limit=1) == {"ok": True, "commands": 0, "receipts": 0}
    assert setup.retained.events.count("pytest") == 1
    # Reposting the exact original receipt is idempotent at the authenticated HTTP boundary.
    replay = setup.app.test_client().post("/api/platform/v1/nodes/receipts",
        json=receipt[2], headers=receipt[3])
    assert replay.status_code == 200, replay.get_json()
    assert _closure_rows(setup) == [closure]
    _assert_held(setup)


def test_closure_mismatch_is_rejected_by_authenticated_http_and_remains_pending(authenticated_reader24, monkeypatch):
    setup, value = authenticated_reader24, authenticated_reader24.value
    original = value.transport.post_json

    def corrupt(url, body, headers):
        if url.endswith("/receipts") and body["command_id"] == setup.dispatch.command_id:
            payload = json.loads(base64.b64decode(body["closure_publication"]["closure_bytes"]))
            payload["closure"]["execution_result_digest"] = "0" * 64
            forged = canonical_json(payload)
            # The forged envelope remains canonical and structurally valid;
            # the Hub must reject its disagreement with the original result.
            assert parse_dag_fixed_test_authority_issued_closure_bytes(forged).canonical_bytes == forged
            body = {**body, "closure_publication": {**body["closure_publication"],
                "closure_bytes": base64.b64encode(forged).decode(),
                "closure_digest": hashlib.sha256(forged).hexdigest(),
                "closure_size": len(forged)}}
        return original(url, body, headers)

    monkeypatch.setattr(value.transport, "post_json", corrupt)
    assert value.runtime.poll_once(limit=1) == {"ok": True, "commands": 1, "receipts": 0}
    response = [row for row in value.transport.responses if row[0].endswith("/receipts")][-1]
    assert response[1] >= 400
    assert value.commands.get(setup.dispatch.command_id)["status"] == "leased"
    assert value.runtime.journal.get(setup.dispatch.command_id)["receipt_pending"] is True
    assert _closure_rows(setup) == []
    _assert_held(setup)
    monkeypatch.setattr(value.transport, "post_json", original)
    assert value.runtime.poll_once(limit=1) == {"ok": True, "commands": 0, "receipts": 1}
    assert len(_closure_rows(setup)) == 1
    assert setup.retained.events.count("pytest") == 1


def test_rotated_credential_cannot_poll_or_observe_old_registration(authenticated_reader24):
    setup, value = authenticated_reader24, authenticated_reader24.value
    platform = setup.app.extensions["fleet"]["platform_repository"]
    platform.provision_node_credential(OWNER, NODE, secret="r" * 40)
    response = value.runtime.poll_once(limit=1)
    assert response["ok"] is False and response["error"] == "poll_failed"
    assert setup.retained.captures == []
    observed = setup.app.test_client().post(
        "/api/platform/v1/nodes/fixed-test-qualifications/registration-a/observations",
        json={"registration": setup.registered.payload(), "qualification": setup.policy.payload(),
              "issuer_id": "retained-controller"},
        headers={"X-Platform-Node-Credential": value.runtime.config.credential})
    assert observed.status_code == 403
    assert _closure_rows(setup) == []
    _assert_held(setup)


def test_closure_artifact_upload_failure_returns_unknown_and_retains_occupancy(authenticated_reader24, monkeypatch):
    setup, value = authenticated_reader24, authenticated_reader24.value

    def unavailable(*args, **kwargs):
        raise OSError("fixture closure artifact upload unavailable")

    monkeypatch.setattr(value.artifacts, "put_stream", unavailable)
    result = value.runtime.poll_once(limit=1)
    assert result["commands"] == 1
    saved = value.runtime.journal.get(setup.dispatch.command_id)
    assert saved["state"] == "unknown"
    assert setup.retained.provider.outcome.state == "unknown"
    assert setup.retained.provider.outcome.occupancy_retained is True
    assert value.commands.get(setup.dispatch.command_id)["status"] != "succeeded"
    assert _closure_rows(setup) == []
    assert value.runtime.client.recover_fixed_test(setup.command)["status"] == "unknown"
    assert setup.retained.events.count("pytest") == 1
    _assert_held(setup)


def test_receipt_upload_failure_preserves_outbox_and_retries_without_pytest(authenticated_reader24, monkeypatch):
    setup, value = authenticated_reader24, authenticated_reader24.value
    original = value.transport.post_json

    def offline(url, body, headers):
        if url.endswith("/receipts") and body["command_id"] == setup.dispatch.command_id:
            raise ConnectionError("fixture receipt upload unavailable")
        return original(url, body, headers)

    monkeypatch.setattr(value.transport, "post_json", offline)
    assert value.runtime.poll_once(limit=1) == {"ok": True, "commands": 1, "receipts": 0}
    assert value.runtime.journal.get(setup.dispatch.command_id)["receipt_pending"] is True
    assert value.commands.get(setup.dispatch.command_id)["status"] == "leased"
    assert _closure_rows(setup) == []
    _assert_held(setup)
    monkeypatch.setattr(value.transport, "post_json", original)
    assert value.runtime.poll_once(limit=1) == {"ok": True, "commands": 0, "receipts": 1}
    assert len(_closure_rows(setup)) == 1
    assert value.runtime.journal.get(setup.dispatch.command_id)["receipt_pending"] is False
    assert setup.retained.events.count("pytest") == 1
