"""Explicit retained stop authority crosses the original NodeJournal fence."""
from dataclasses import replace
import threading
from types import SimpleNamespace

import pytest

from fleet_core.process.linux_sandbox_controller import (
    LinuxSandboxController, SandboxControllerError, StoppedExecutionEvidence,
)
from fleet_core.remote_workflow_test import RemoteTestError
from fleet_core.workflow.dag_fixed_test_codec import parse_dag_fixed_test_result
from fleet_core.workflow.dag_fixed_test_contract import DagFixedTestContractError
from fleet_core.workflow.dag_fixed_test_stopped import parse_dag_fixed_test_outcome
from fleet_core.workflow.identity import canonical_json
from tests.test_workflow_fixed_test_provider import retained, run  # noqa: F401
from tools.platform.journal import NodeJournal


def install_stop(value, monkeypatch, *, reason="cancel", drift=None):
    started, stop = threading.Event(), threading.Event()
    evidence = StoppedExecutionEvidence(reason, value.controller.scope_id, value.evidence)
    snapshot = (evidence.reason, evidence.scope_id, evidence.closure)

    def execute(controller):
        assert controller is value.controller
        value.events.append("execute")
        started.set()
        assert stop.wait(2), "explicit stop was never requested"
        raise SandboxControllerError("sandbox_execution_uncertain", retained_controller=controller)

    def request_stop(controller, actual):
        assert controller is value.controller and actual == reason and started.is_set()
        value.events.append("request_" + actual)
        stop.set()

    def confirm(controller):
        assert controller is value.controller and stop.is_set()
        value.events.append("confirmed_stopped")
        if drift == "unavailable":
            raise SandboxControllerError("sandbox_stopped_execution_unavailable")
        return replace(evidence) if drift == "copied" else evidence

    def validate(controller, supplied):
        if (controller is not value.controller or supplied is not evidence
                or (supplied.reason, supplied.scope_id, supplied.closure) != snapshot):
            raise SandboxControllerError("sandbox_stopped_execution_evidence_invalid")

    monkeypatch.setattr(LinuxSandboxController, "execute", execute)
    monkeypatch.setattr(LinuxSandboxController, "request_stop", request_stop)
    monkeypatch.setattr(LinuxSandboxController, "confirm_stopped_execution", confirm)
    monkeypatch.setattr(LinuxSandboxController, "validate_stopped_execution", validate)
    value.executor.should_cancel = started.is_set if reason == "cancel" else lambda: False
    if reason == "timeout":
        # Exercise the recipe's monotonic timeout while the signed command
        # and its independent qualification are still valid.
        monkeypatch.setattr("tools.platform.workflow_fixed_test_provider.time",
            SimpleNamespace(monotonic=lambda: 10000 if started.is_set() else 0))
    return started, stop


@pytest.mark.parametrize("reason,terminal", [("cancel", "cancelled"), ("timeout", "timed_out")])
def test_inflight_stop_has_original_atomic_receipt_and_restart_replay(retained, monkeypatch, reason, terminal):
    install_stop(retained, monkeypatch, reason=reason)
    result = run(retained)
    parsed = parse_dag_fixed_test_outcome(canonical_json(result), request=retained.request)
    assert parsed.terminal_reason == terminal
    assert "test_result" not in result
    with pytest.raises(DagFixedTestContractError):
        parse_dag_fixed_test_result(canonical_json(result), request=retained.request)
    journal = retained.fixture.journal
    before = journal.fixed_test_receipt_evidence(retained.request.command_id)
    assert before is not None and before["journal_receipt"]["journal_state"] == "succeeded"
    restarted = NodeJournal(journal.path)
    assert restarted.fixed_test_receipt_evidence(retained.request.command_id) == before
    stored = restarted.lookup_fixed_test(retained.command, now=152)
    assert stored["status"] == "succeeded"
    assert retained.events.count("execute") == 1
    assert retained.provider.outcome.state == "completed"
    assert retained.provider.outcome.occupancy_retained is True


@pytest.mark.parametrize("drift", ["copied", "unavailable"])
def test_inflight_stop_without_original_authority_cannot_issue_witness(retained, monkeypatch, drift):
    install_stop(retained, monkeypatch, drift=drift)
    with pytest.raises(RemoteTestError):
        run(retained)
    assert retained.provider.outcome.state == "unknown"
    assert retained.fixture.journal.fixed_test_receipt_evidence(retained.request.command_id) is None


@pytest.mark.parametrize("mutation", ["copied_stop", "copied_authority", "credential", "producer", "claim", "fence", "controller", "provider_attempt"])
def test_stopped_witness_cannot_outlive_original_invocation_authority(retained, monkeypatch, mutation):
    import copy
    from fleet_core.workflow.dag_fixed_test_execution_witness import DagFixedTestExecutionWitnessError
    from tools.platform.workflow_fixed_test_execution_witness import RetainedFixedTestExecutionWitnessProducer
    install_stop(retained, monkeypatch)
    original = RetainedFixedTestExecutionWitnessProducer.seal_stopped
    def seal(producer, **kwargs):
        if mutation == "copied_stop":
            kwargs["stopped"] = replace(kwargs["stopped"])
        elif mutation == "copied_authority":
            kwargs["closure_authority"] = copy.copy(kwargs["closure_authority"])
        elif mutation == "credential":
            retained.fixture.receiver.credential = "changed-credential"
        elif mutation == "producer":
            retained.provider._execution_witness_producer = copy.copy(producer)
        elif mutation == "claim":
            retained.provider._claim._revoked = True
        elif mutation == "fence":
            monkeypatch.setattr(NodeJournal, "_fence_is_held", lambda *args: False)
        elif mutation == "controller":
            retained.provider._controller = copy.copy(retained.controller)
        else:
            with pytest.raises(DagFixedTestExecutionWitnessError):
                producer.provider_invocation_attempt()
        return original(producer, **kwargs)
    monkeypatch.setattr(RetainedFixedTestExecutionWitnessProducer, "seal_stopped", seal)
    with pytest.raises(RemoteTestError):
        run(retained)
    assert retained.provider.outcome.state == "unknown" and retained.provider.outcome.occupancy_retained
    assert retained.fixture.journal.fixed_test_receipt_evidence(retained.request.command_id) is None
    assert retained.events.count("execute") == 1


def test_no_start_cancellation_has_no_stopped_receipt(retained):
    retained.executor.should_cancel = lambda: True
    with pytest.raises(RemoteTestError):
        run(retained)
    assert "execute" not in retained.events
    assert retained.fixture.journal.fixed_test_receipt_evidence(retained.request.command_id) is None
    assert retained.provider.outcome.occupancy_retained


@pytest.mark.parametrize("expires_at", ["during-execute", "during-publication"])
def test_qualification_expiry_cannot_be_reclassified_as_proven_timeout(retained, monkeypatch, expires_at):
    started, _ = install_stop(retained, monkeypatch, reason="timeout")
    if expires_at == "during-execute":
        retained.provider._clock = lambda: 1001 if started.is_set() else 100
    else:
        original = retained.provider._publisher.publish
        def publish(request):
            result = original(request)
            retained.provider._clock = lambda: 1001
            return result
        monkeypatch.setattr(retained.provider._publisher, "publish", publish)
    with pytest.raises(RemoteTestError):
        run(retained)
    assert retained.provider.outcome.state == "unknown"
    assert retained.fixture.journal.fixed_test_receipt_evidence(retained.request.command_id) is None
