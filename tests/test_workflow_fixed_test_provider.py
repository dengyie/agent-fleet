"""Concrete orchestration with trusted local ports, not Linux qualification.

Source receipt, descriptor extraction, journal fence and artifact publication
are real. Linux controller operations are instrumented fixture ports; these
tests do not establish confinement or enable public production composition.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat
import copy
import subprocess
import threading
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from fleet_core.capability import BoundCapability, TargetBinding
from fleet_core.capability_execution import CapabilityExecutionContext
from fleet_core.platform_command import PlatformCommand, canonical_command_bytes
from fleet_core.process.linux_sandbox_controller import (
    FixedTestControllerProfile,
    FixedTestProcessResult,
    LinuxSandboxController,
    LinuxSandboxRetainedSlotSnapshot,
    LinuxSandboxSlotFacts,
    SandboxClosureEvidence,
    SourceMaterializationHandle,
    _tree_digest,
)
from fleet_core.remote_workflow_test import REMOTE_TEST_ACTION, RemoteTestError
from fleet_core.workflow.dag_fixed_test_closure import DagFixedTestClosureIssuerProvenance
from fleet_core.workflow.dag_fixed_test_codec import DagFixedTestRequest, parse_dag_fixed_test_result
from fleet_core.workflow.dag_fixed_test_receipt import dag_fixed_test_result_digest
from fleet_core.workflow.dag_fixed_test_contract import DagFixedTestInput, DagFixedTestReceiveReceipt
from fleet_core.workflow.node_sandbox_identity import SandboxPin, qualification_identity
from fleet_core.workflow.identity import canonical_json
from hub.platform.artifacts import ArtifactStore
from test_remote_workflow_test_node import NodeFixture
from test_workflow_dag_fixed_test_contract import admitted
from tools.platform.journal import JournalError, NodeJournal, _consume_fixed_test_first_claim
from tools.platform.linux_sandbox_slot_authority import LinuxSandboxSlotAnchors, observe_retained_linux_slot
from tools.platform.workflow_fixed_test_admission import FixedTestAdmissionSource
from tools.platform.workflow_fixed_test_closure import TerminalClosurePublisher
from tools.platform.workflow_fixed_test_provider import RetainedLinuxFixedTestProvider
from tools.platform.workflow_remote_test import NodeRemoteTestExecutor
from tools.platform.workflow_sandbox_qualification import RetainedSandboxRoot


@pytest.fixture
def retained(tmp_path, monkeypatch):
    fixture = NodeFixture(tmp_path)
    root_path = tmp_path / "sandbox-source"
    root_path.mkdir(mode=0o700)
    root = RetainedSandboxRoot(root_path, host_ref="host-a", namespace_ref="ns-a")
    fd = os.open(root_path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    base = admitted()
    original_q = __import__(
        "fleet_core.workflow.dag_fixed_test_contract", fromlist=["NodeSandboxQualification"]
    ).NodeSandboxQualification.parse(base.qualification_snapshot)
    controller = LinuxSandboxController(FixedTestControllerProfile(original_q.resource_limits))
    controller._root = root
    controller._scope_id = "linux-fixture-scope"
    controller._cgroup = SimpleNamespace(fileno=lambda: fd)
    controller._source_fd = fd
    controller._source_identity = (
        os.fstat(fd).st_dev, os.fstat(fd).st_ino, stat.S_IFMT(os.fstat(fd).st_mode),
        os.fstat(fd).st_mode & 0o7777,
    )
    controller._defer_materialization = True
    controller._source_sealed = False
    controller._source_digest, controller._source_entries = _tree_digest(fd, content=True)
    facts = LinuxSandboxSlotFacts(
        controller.scope_id, "boot-a", "1" * 64, "2" * 64, controller.profile.digest,
        "4" * 64, "5" * 64, controller.profile.limits,
    )
    anchors = LinuxSandboxSlotAnchors("node-a", "boot-a", "host-a", "ns-a", "6" * 64,
                                      "7" * 64, facts.namespace_identity_digest)
    events = []
    state = SimpleNamespace(facts=facts, copied_pin=False, closure_copy=False, fail_at=None)

    def snapshot(_self):
        if state.fail_at == "snapshot":
            raise RuntimeError("snapshot_unavailable")
        return LinuxSandboxRetainedSlotSnapshot(root, root.identity, controller._source_identity, state.facts)

    monkeypatch.setattr(LinuxSandboxController, "retained_slot_snapshot", snapshot)
    observation = observe_retained_linux_slot(controller, anchors)
    qualified = replace(
        original_q, physical_resource_key=qualification_identity(observation)[0],
        host_identity_digest=anchors.host_identity_digest,
        namespace_identity_digest=facts.namespace_identity_digest,
        launcher_digest=facts.launcher_digest, profile_digest=facts.profile_digest,
        runtime_digest=facts.runtime_digest, qualified_at=90, valid_until=150,
    )
    context = replace(
        base, owner_id="owner", workspace_id="workspace", step_key="test",
        source_input=DagFixedTestInput("source", fixture.revision, DagFixedTestReceiveReceipt(**fixture.receipt)),
        source_subject_digest=fixture.request.subject_digest,
        resolved_digest=fixture.request.input_digest,
        dispatch_payload_hash=fixture.request.input_digest,
        qualification_snapshot=qualified.canonical_bytes,
        qualification_digest=qualified.qualification_digest,
        physical_resource_key=qualified.physical_resource_key,
    )
    binding = TargetBinding("node-a", 1, "a" * 64, "b" * 64,
        (BoundCapability("coding.test", 1, "d" * 64),), context.resolved_digest, "e" * 64, 0, 0)
    context = replace(context, binding_digest=hashlib.sha256(binding.snapshot).hexdigest())
    request = DagFixedTestRequest.from_context(context)
    capability = CapabilityExecutionContext("coding.test", "fixed-tests", binding)
    command = PlatformCommand.create(
        command_id=request.command_id, target_node="node-a", resource_id="workspace",
        action=REMOTE_TEST_ACTION, retry_class="manual_only", expires_at=150,
        arguments={**request.payload(), "_fleet_capability": json.loads(capability.snapshot)},
    ).signed(fixture.private).as_dict()
    digest = hashlib.sha256(canonical_command_bytes(command)).hexdigest()
    pin = SandboxPin("node-a", "boot-a", qualified.physical_resource_key,
        qualification_identity(observation)[1], context.context_digest, digest)

    class Resolver:
        def resolve_pin(self, **kwargs):
            assert kwargs["admitted_context"] is context
            assert kwargs["qualification"] is qualified
            assert kwargs["command_digest"] == digest
            return replace(pin) if state.copied_pin else pin

    original_open = LinuxSandboxController.open_source_materialization

    def open_source(_self):
        events.append("open")
        return original_open(_self)

    def seal(_self):
        events.append("seal")
        assert _self._materialization_open is None
        assert (root_path / "test_delivery.py").exists()
        _self._source_sealed = True
        state.facts = replace(state.facts, control_domain_digest="8" * 64)
        if state.fail_at == "seal_drift":
            state.facts = replace(state.facts, runtime_digest="9" * 64)

    def execute(_self):
        events.append("execute")
        assert _self._source_sealed
        if state.fail_at == "execute":
            raise RuntimeError("fixture_execution_uncertain")
        return FixedTestProcessResult(0, b"one passed", b"",
            b'<testsuite><testcase name="fixture"/></testsuite>')

    evidence = SandboxClosureEvidence(controller.scope_id, "a" * 64, "b" * 64, "c" * 64, "d" * 64)

    def confirm(_self):
        events.append("confirm")
        if state.fail_at == "close":
            raise RuntimeError("fixture_closure_unconfirmed")
        return replace(evidence) if state.closure_copy else evidence

    monkeypatch.setattr(LinuxSandboxController, "open_source_materialization", open_source)
    monkeypatch.setattr(LinuxSandboxController, "seal_source", seal)
    monkeypatch.setattr(LinuxSandboxController, "execute", execute)
    monkeypatch.setattr(LinuxSandboxController, "stop", lambda _self: events.append("stop"))
    monkeypatch.setattr(LinuxSandboxController, "confirm_closed", confirm)
    monkeypatch.setattr(LinuxSandboxController, "release", lambda _self: pytest.fail("provider must retain occupancy"))
    monkeypatch.setattr("tools.platform.workflow_fixed_test_provider._linux_runtime", lambda: True)
    provider = RetainedLinuxFixedTestProvider(
        source=FixedTestAdmissionSource(context, qualified, Resolver()), controller=controller,
        anchors=anchors, receiver=fixture.receiver, journal=fixture.journal,
        publisher=TerminalClosurePublisher(ArtifactStore(tmp_path / "closure-artifacts"), enabled=True),
        issuer=DagFixedTestClosureIssuerProvenance("retained-node-controller", "controller-a", "e" * 64, "f" * 64),
        staging_directory=tmp_path / "staging", clock=lambda: 100, enabled=True,
    )
    executor = NodeRemoteTestExecutor(fixture.receiver, launcher=(), clock=lambda: 100,
        should_cancel=lambda: False, provider=provider, expected_fixed_test_journal=fixture.journal)
    yield SimpleNamespace(**locals())
    os.close(fd)
    root._close()


@contextmanager
def prepared(value, *, verify_now=None):
    now = value.provider._clock()
    claim = value.fixture.journal.claim_fixed_test(value.command, now=now)
    with value.fixture.journal.fixed_test_execution_fence(value.request.command_id):
        _consume_fixed_test_first_claim(claim, value.command, expected_journal=value.fixture.journal,
                                       execution_fence_held=True)
        admission = value.provider.prepare(command=value.command, request=value.request,
            context=value.capability, command_digest=value.digest, args_hash=value.command["args_hash"])
        value.provider.verify_admission(admission=admission, request=value.request,
            command_digest=value.digest, args_hash=value.command["args_hash"],
            now=now if verify_now is None else verify_now)
        yield admission


def run(value):
    claim = value.fixture.journal.claim_fixed_test(value.command, now=100)
    return value.executor.execute(value.command, fixed_test_claim=claim)


def test_first_claim_materializes_executes_publishes_and_recovery_is_lookup_only(retained):
    result = run(retained)
    parsed = parse_dag_fixed_test_result(canonical_json(result), request=retained.request)
    assert parsed.test_result.passed
    assert retained.events[:4] == ["open", "seal", "execute", "stop"]
    assert retained.events.count("execute") == 1
    assert retained.provider.outcome.state == "completed"
    assert retained.provider.outcome.occupancy_retained is True
    stored = retained.fixture.journal.lookup_fixed_test(retained.command, now=100)
    assert stored["status"] == "succeeded"
    lineage = retained.fixture.journal.fixed_test_closure_lineage(retained.request.command_id)
    assert lineage.publication_state == "published"
    assert lineage.execution_result_digest == parsed.execution_result_digest
    receipt = retained.fixture.journal.terminal_receipt(retained.request.command_id)
    outer = {"command_id": retained.request.command_id, "state": "succeeded", "result": result}
    assert receipt["result_digest"] == dag_fixed_test_result_digest(outer)
    before = tuple(retained.events)
    assert retained.fixture.journal.lookup_fixed_test(retained.command, now=101) == stored
    assert tuple(retained.events) == before


def test_provider_fixed_recipe_runs_real_fixture_pytest_and_collects_junit(retained, monkeypatch):
    """L2 plumbing: execute the controller's registered recipe as a process.

    The controller remains a trusted fixture port; this proves the provider
    passes its materialized source to the fixed recipe and carries real
    stdout/JUnit through the existing result, journal and closure path. It
    does not establish Linux namespace or cgroup confinement.
    """
    captures = []

    def execute_fixture(self):
        retained.events.append("execute-live")
        assert self._source_sealed
        python_root = str(Path(pytest.__file__).resolve().parents[1])
        home = retained.tmp_path / "fixture-home"
        temp = retained.tmp_path / "fixture-tmp"
        home.mkdir()
        temp.mkdir()
        environment = dict(self.profile.environment)
        environment.update({
            "HOME": str(home),
            "TMPDIR": str(temp),
            "PYTHONPATH": python_root,
        })
        completed = subprocess.run(
            self.profile.argv,
            cwd=retained.root_path,
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
            timeout=self.profile.limits.timeout_seconds,
        )
        junit = (retained.root_path / ".fleet-workflow-results.xml").read_bytes()
        capture = FixedTestProcessResult(completed.returncode, completed.stdout,
                                         completed.stderr, junit)
        captures.append(capture)
        return capture

    monkeypatch.setattr(LinuxSandboxController, "execute", execute_fixture)
    result = run(retained)
    parsed = parse_dag_fixed_test_result(canonical_json(result), request=retained.request)
    assert parsed.test_result.passed
    assert b"test_delivery" in parsed.test_result.junit
    assert b"1 passed" in captures[0].stdout
    assert retained.events[:4] == ["open", "seal", "execute-live", "stop"]
    assert retained.fixture.journal.terminal_receipt(retained.request.command_id) is not None


def test_prepare_performs_no_materialization_or_execution(retained):
    with prepared(retained):
        assert retained.events == []


def test_qualification_is_valid_at_qualified_at_boundary(retained):
    with prepared(retained, verify_now=90):
        assert retained.events == []


def test_qualification_expires_at_valid_until_boundary(retained):
    retained.provider._clock = lambda: 150
    with pytest.raises(RemoteTestError, match="expired"):
        run(retained)
    assert retained.events == []


def test_default_off_never_enables_production_provider(retained):
    retained.provider._enabled = False
    assert not retained.provider.available
    with pytest.raises(RemoteTestError, match="execution_unavailable"):
        run(retained)
    assert retained.events == []


def test_direct_provider_call_without_original_first_claim_fails(retained):
    with pytest.raises(RemoteTestError, match="first_claim"):
        retained.provider.prepare(command=retained.command, request=retained.request,
            context=retained.capability, command_digest=retained.digest,
            args_hash=retained.command["args_hash"])
    assert retained.events == []
    assert retained.provider.outcome.occupancy_retained is True


@pytest.mark.parametrize("field", ["admitted_context", "qualification", "pin"])
def test_equal_copied_admission_fields_never_recover_retained_authority(retained, field):
    with prepared(retained) as admission:
        copied = replace(admission, **{field: replace(getattr(admission, field))})
        with pytest.raises(RemoteTestError, match="identity"):
            retained.provider.assert_retained_authority(admission=copied, request=retained.request,
                command_digest=retained.digest, args_hash=retained.command["args_hash"])
    assert retained.events == []
    assert retained.provider.outcome.state == "unknown"


def test_resolver_switching_to_copied_pin_is_unknown(retained):
    with prepared(retained) as admission:
        retained.state.copied_pin = True
        with pytest.raises(RemoteTestError, match="pin_identity"):
            retained.provider.verify_admission(admission=admission, request=retained.request,
                command_digest=retained.digest, args_hash=retained.command["args_hash"], now=100)
    assert retained.events == []


def test_fence_loss_between_prepare_and_execute_never_runs(retained):
    with prepared(retained) as admission:
        pass
    with pytest.raises(RemoteTestError, match="fence"):
        retained.provider.execute(command=retained.command, request=retained.request,
            context=retained.capability, command_digest=retained.digest,
            args_hash=retained.command["args_hash"], admission=admission, should_cancel=lambda: False)
    assert "execute" not in retained.events
    assert retained.provider.outcome.state == "unknown"


@pytest.mark.parametrize("stage", ["seal_drift", "execute", "close"])
def test_uncertainty_keeps_occupancy_and_cannot_retry(retained, stage):
    retained.state.fail_at = stage
    with pytest.raises(RemoteTestError) as error:
        run(retained)
    assert error.value.uncertain
    assert retained.provider.outcome.state == "unknown"
    assert retained.provider.outcome.occupancy_retained is True
    before = tuple(retained.events)
    stored = retained.fixture.journal.lookup_fixed_test(retained.command, now=101)
    assert stored["status"] == "unknown"
    assert tuple(retained.events) == before
    assert retained.events.count("execute") <= 1


def test_cancellation_before_materialization_never_opens_source(retained):
    with prepared(retained) as admission:
        with pytest.raises(RemoteTestError, match="cancelled"):
            retained.provider.execute(command=retained.command, request=retained.request,
                context=retained.capability, command_digest=retained.digest,
                args_hash=retained.command["args_hash"], admission=admission, should_cancel=lambda: True)
    assert "open" not in retained.events


def test_cancellation_monitor_keeps_occupancy_when_stop_is_uncertain(retained):
    retained.state.fail_at = "execute"
    with pytest.raises(RemoteTestError) as error:
        run(retained)
    assert error.value.uncertain
    assert retained.provider.outcome.occupancy_retained is True
    assert "execute" in retained.events


def test_cancellation_monitor_stop_failure_keeps_occupancy(retained, monkeypatch):
    entered, cancel_requested, stop_attempted = threading.Event(), threading.Event(), threading.Event()

    def blocking_execute(_self):
        retained.events.append("execute-monitor")
        entered.set()
        assert stop_attempted.wait(timeout=2)
        return FixedTestProcessResult(0, b"fixture", b"",
            b'<testsuite><testcase name="fixture"/></testsuite>')

    def fail_stop(_self):
        retained.events.append("stop-monitor-failed")
        stop_attempted.set()
        raise RuntimeError("fixture_stop_uncertain")

    monkeypatch.setattr(LinuxSandboxController, "execute", blocking_execute)
    monkeypatch.setattr(LinuxSandboxController, "stop", fail_stop)
    retained.executor.should_cancel = lambda: cancel_requested.is_set()

    def cancel_after_execute_starts():
        assert entered.wait(timeout=2)
        cancel_requested.set()
    trigger = threading.Thread(target=cancel_after_execute_starts, daemon=True)
    trigger.start()
    with pytest.raises(RemoteTestError) as error:
        run(retained)
    trigger.join(timeout=2)
    assert not trigger.is_alive()
    assert error.value.uncertain
    assert retained.events.count("execute-monitor") == 1
    assert retained.events.count("stop-monitor-failed") >= 1
    assert retained.provider.outcome.state == "unknown"
    assert retained.provider.outcome.occupancy_retained is True


def test_materialization_window_uses_existing_exact_handle_type(retained):
    with prepared(retained):
        handle = retained.controller.open_source_materialization()
        assert type(handle) is SourceMaterializationHandle
        handle.close()


@pytest.mark.parametrize("mutation", ["inner", "proof", "outer", "closure"])
def test_journal_handoff_rejects_tampered_result_layers(retained, monkeypatch, mutation):
    """The journal validates every result layer before leaving ``running``.

    The provider has already recorded publication lineage when the Node
    consumer hands the result to the journal.  Mutating one layer in that
    crash-window handoff must therefore fail closed and retain the occupancy.
    """
    original = NodeJournal._finish_fixed_test_result

    def tamper(journal, claim, state, result, *, now, worker_id=None):
        value = copy.deepcopy(result)
        inner = value["result"]
        if mutation == "inner":
            nested = inner["test_result"]
            nested["passed"] = not nested["passed"]
        elif mutation == "proof":
            inner["terminal_proof"]["execution_result_digest"] = "0" * 64
        elif mutation == "outer":
            value["command_id"] = "tampered-command"
        else:
            inner["terminal_proof"]["closure_evidence"][0]["artifact_id"] = "tampered-artifact"
        return original(journal, claim, state, value, now=now, worker_id=worker_id)

    monkeypatch.setattr(NodeJournal, "_finish_fixed_test_result", tamper)
    with pytest.raises(RemoteTestError, match="dag_fixed_test_first_claim_unavailable") as error:
        run(retained)
    assert error.value.uncertain is True
    assert retained.fixture.journal.get(retained.request.command_id)["state"] == "running"
    assert retained.provider.outcome.occupancy_retained is True


@pytest.mark.parametrize("mutation", ["inner", "proof", "outer", "closure"])
def test_terminal_receipt_rejects_tampered_result_layers(retained, mutation):
    result = run(retained)
    outer = {"command_id": retained.request.command_id, "state": "succeeded", "result": result}
    if mutation == "inner":
        outer["result"]["test_result"]["passed"] = not outer["result"]["test_result"]["passed"]
    elif mutation == "proof":
        outer["result"]["terminal_proof"]["execution_result_digest"] = "0" * 64
    elif mutation == "outer":
        outer["command_id"] = "tampered-command"
    else:
        outer["result"]["terminal_proof"]["closure_evidence"][0]["artifact_id"] = "tampered-artifact"
    with sqlite3.connect(retained.fixture.journal.path) as connection:
        connection.execute(
            "UPDATE command_journal SET result=? WHERE command_id=?",
            (json.dumps(outer, sort_keys=True, separators=(",", ":")), retained.request.command_id),
        )
    with pytest.raises(JournalError, match="command_binding_corrupt"):
        retained.fixture.journal.terminal_receipt(retained.request.command_id)
