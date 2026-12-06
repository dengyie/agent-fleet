"""Authenticated stopped receipt settles without publishing a test report."""
from types import SimpleNamespace

import pytest

from tests.test_workflow_fixed_test_coordinator_authenticated import coordinated as coordinated
from tests.test_workflow_fixed_test_stopped_provider import install_stop
from tests.test_workflow_fixed_test_terminal_authority import _terminal
from tests.test_workflow_fixed_test_terminal_lifecycle import _snapshot
from fleet_core.workflow.dag_fixed_test_stopped import parse_dag_fixed_test_outcome
from fleet_core.workflow.dag_fixed_test_codec import DagFixedTestRequest
from fleet_core.workflow.identity import canonical_json


def stop_setup(setup, monkeypatch, reason):
    runtime = setup.value.runtime
    executor = runtime.executor.workflow_test_executor
    value = SimpleNamespace(controller=setup.retained.controller,
        evidence=setup.retained.controller.confirm_closed(), events=setup.retained.events,
        executor=executor, provider=setup.retained.provider)
    install_stop(value, monkeypatch, reason=reason)
    # The recipe's monotonic deadline expires only after execute begins;
    # wall clocks remain within command, qualification and coordinator leases.
    return value


@pytest.mark.parametrize("reason,state", [("cancel", "cancelled"), ("timeout", "failed")])
def test_authenticated_stopped_terminal_releases_and_replays_without_outputs(coordinated, monkeypatch, reason, state):
    setup = coordinated
    stop_setup(setup, monkeypatch, reason)
    assert setup.value.runtime.poll_once(limit=1) == {"ok": True, "commands": 1, "receipts": 1}
    command = setup.value.commands.get(setup.dispatch.command_id)
    result = parse_dag_fixed_test_outcome(canonical_json(command["result"]["result"]),
        request=DagFixedTestRequest.from_context(setup.dispatch.context))
    assert result.terminal_reason == ("cancelled" if reason == "cancel" else "timed_out")
    setup.value.tick()
    facts = setup.value.facts()
    assert facts.steps[0].state == state
    assert facts.outputs == ()
    assert facts.root_budget.settlement == "settled"
    assert all(b.settlement == "settled" for b in facts.step_budgets)
    with setup.value.workflows.transaction() as connection:
        for table in ("capability_reservations", "workflow_dag_writer_leases"):
            assert connection.execute(f"SELECT state FROM {table} WHERE workflow_id=?",
                (setup.dispatch.workflow_id,)).fetchone()[0] == "released"
        _terminal(setup).settlement.verify_released_in_writer(connection,
            owner_id=setup.registered.owner_id, workflow_id=setup.dispatch.workflow_id,
            step_key=setup.dispatch.step_key, generation=setup.dispatch.generation)
    before = _snapshot(setup)
    setup.value.tick()
    assert _snapshot(setup) == before
    assert setup.retained.events.count("execute") == 1


@pytest.mark.parametrize("reason", ["cancel", "timeout"])
def test_stopped_terminal_rollback_keeps_occupancy_then_retries_same_receipt(coordinated, monkeypatch, reason):
    from hub.infrastructure.workflow_repository import WorkflowRepositoryError
    from tests.test_workflow_fixed_test_authenticated_node import _assert_held
    setup = coordinated
    stop_setup(setup, monkeypatch, reason)
    assert setup.value.runtime.poll_once(limit=1)["receipts"] == 1
    terminal = _terminal(setup)
    before = setup.value.facts()
    original = terminal.settlement.settle_stopped_in_writer
    def fail_after_settlement(*args, **kwargs):
        original(*args, **kwargs)
        raise WorkflowRepositoryError("dag_fixed_test_settlement_unavailable")
    with monkeypatch.context() as patch:
        patch.setattr(terminal.settlement, "settle_stopped_in_writer", fail_after_settlement)
        setup.value.tick()
    after = setup.value.facts()
    assert after.steps == before.steps and after.outputs == before.outputs == ()
    assert after.step_budgets == before.step_budgets and after.root_budget == before.root_budget
    _assert_held(setup)
    setup.value.tick()
    assert setup.value.facts().root_budget.settlement == "settled"
    assert setup.retained.events.count("execute") == 1


@pytest.mark.parametrize("accepted_before_restart", [False, True])
def test_stopped_outbox_restart_replays_exact_receipt_without_provider(coordinated, monkeypatch, accepted_before_restart):
    from dataclasses import replace
    from tools.platform.node_runtime import NodeRuntime
    from tests.test_workflow_fixed_test_authenticated_node import _fixed_receipt
    setup, value = coordinated, coordinated.value
    stop_setup(setup, monkeypatch, "cancel")
    original, captured = value.transport.post_json, []
    def lost_ack(url, body, headers):
        if url.endswith("/receipts") and body["command_id"] == setup.dispatch.command_id:
            captured.append((body, headers))
            if accepted_before_restart:
                original(url, body, headers)
            raise ConnectionError("fixture unavailable acknowledgement")
        return original(url, body, headers)
    with monkeypatch.context() as patch:
        patch.setattr(value.transport, "post_json", lost_ack)
        assert value.runtime.poll_once(limit=1) == {"ok": True, "commands": 1, "receipts": 0}
    evidence = value.runtime.journal.fixed_test_receipt_evidence(setup.dispatch.command_id)
    config = replace(value.runtime.config, fixed_test_execution_provider=None, fixed_test_execution_provider_factory=None)
    value.runtime.close_all()
    value.runtime = NodeRuntime(config, transport=value.transport, clock=value.clock)
    setup.retained.runtime = value.runtime
    assert value.runtime.journal.fixed_test_receipt_evidence(setup.dispatch.command_id) == evidence
    replay = value.runtime.poll_once(limit=1)
    assert (replay["ok"], replay["commands"], replay["receipts"]) == (True, 0, 1)
    assert _fixed_receipt(setup)[2:] == captured[-1]
    assert value.runtime.journal.get(setup.dispatch.command_id)["receipt_pending"] is False
    value.tick()
    assert value.facts().root_budget.settlement == "settled"
    assert setup.retained.events.count("execute") == 1


@pytest.mark.parametrize("rotate_client", [False, True])
def test_stopped_receipt_cannot_rebind_after_credential_rotation(coordinated, monkeypatch, rotate_client):
    from dataclasses import replace
    from tools.platform.node_runtime import NodeRuntime
    from tests.test_workflow_fixed_test_authenticated_node import _assert_held
    setup, value = coordinated, coordinated.value
    stop_setup(setup, monkeypatch, "cancel")
    original = value.transport.post_json
    def offline(url, body, headers):
        if url.endswith("/receipts") and body["command_id"] == setup.dispatch.command_id:
            raise ConnectionError("offline")
        return original(url, body, headers)
    with monkeypatch.context() as patch:
        patch.setattr(value.transport, "post_json", offline)
        assert value.runtime.poll_once(limit=1)["receipts"] == 0
    context = setup.dispatch.context
    rotated = setup.app.extensions["fleet"]["platform_repository"].provision_node_credential(
        context.owner_id, context.node_id, secret="r" * 40)
    if rotate_client:
        config = replace(value.runtime.config, credential=rotated["credential"])
        value.runtime.close_all()
        value.runtime = NodeRuntime(config, transport=value.transport, clock=value.clock)
        setup.retained.runtime = value.runtime
    saved = value.runtime.journal.get(setup.dispatch.command_id)
    assert value.runtime.client._upload_receipt(setup.dispatch.command_id,
        {"status": saved["state"], "result": saved["result"]}, worker_id=saved["worker_id"]) is False
    assert value.runtime.journal.get(setup.dispatch.command_id)["receipt_pending"] is True
    _assert_held(setup)
    assert setup.retained.events.count("execute") == 1


@pytest.mark.parametrize("wait_at", ["preparation", "writer"])
def test_stopped_terminal_rechecks_coordinator_lease_after_wait(coordinated, monkeypatch, wait_at):
    import asyncio
    from contextlib import contextmanager
    from tests.test_workflow_fixed_test_authenticated_node import _assert_held
    setup, value = coordinated, coordinated.value
    stop_setup(setup, monkeypatch, "cancel")
    assert value.runtime.poll_once(limit=1)["receipts"] == 1
    terminal = _terminal(setup)
    prepare, transaction = terminal.settlement.prepare_stopped, value.workflows.transaction
    armed = False
    def expire(connection):
        value.clock.now = connection.execute("SELECT lease_expires_at FROM workflow_runs WHERE workflow_id=?",
            (setup.dispatch.workflow_id,)).fetchone()[0] + 1
    @contextmanager
    def delayed_prepare(**scope):
        nonlocal armed
        with prepare(**scope) as prepared:
            if wait_at == "preparation":
                with transaction(write=False) as connection:
                    expire(connection)
            else:
                armed = True
            yield prepared
    @contextmanager
    def delayed_writer(*, write=True):
        nonlocal armed
        with transaction(write=write) as connection:
            if write and armed:
                armed = False
                expire(connection)
            yield connection
    before = value.facts()
    with monkeypatch.context() as patch:
        patch.setattr(terminal.settlement, "prepare_stopped", delayed_prepare)
        patch.setattr(value.workflows, "transaction", delayed_writer)
        summary = asyncio.run(value.coordinator.tick(value.clock()))
    assert [failure.code for failure in summary.failures] == ["lease_mismatch"]
    assert value.facts().steps == before.steps and value.facts().outputs == ()
    _assert_held(setup)
    value.tick()
    assert value.facts().root_budget.settlement == "settled"
    assert setup.retained.events.count("execute") == 1
