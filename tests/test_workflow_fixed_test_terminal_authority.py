"""Coordinator terminal fences across artifact preparation and writer waits."""
from __future__ import annotations

import asyncio
import json
import os
from contextlib import contextmanager
from dataclasses import replace
from functools import partial

import pytest

from tests.test_workflow_fixed_test_authenticated_node import _assert_held, _authenticated_ready, _l2_controller
from tests.test_workflow_fixed_test_coordinator_authenticated import coordinated as coordinated
from tests.test_workflow_dag_fixed_test_integration import _original_slice
from hub.infrastructure.workflow_repository import WorkflowRepositoryError
from hub.domain.workflow_errors import WorkflowPersistenceError
from hub.infrastructure.workflow_fixed_test_terminal import WorkflowFixedTestTerminal
from hub.infrastructure.workflow_inbox import apply_workflow_inbox_schema
from hub.platform.artifacts import ArtifactStore


def _terminal(setup):
    participant, = setup.value.coordinator.dag_fixed_test_dispatchers.values()
    return participant.store.terminal


def _manifests(value):
    return {path.parent.name: path.read_bytes()
            for path in value.artifacts.root.glob("*/manifest.json")}


def _assert_unpublished(setup, before):
    after = setup.value.facts()
    assert after.steps == before.steps
    assert after.outputs == before.outputs == ()
    assert after.scope.workflow_revision == before.scope.workflow_revision
    assert after.event_sequence == before.event_sequence
    assert after.root_budget == before.root_budget
    assert after.step_budgets == before.step_budgets
    _assert_held(setup)


@pytest.mark.parametrize("wait_at", ["preparation", "writer"])
def test_expired_claim_after_terminal_wait_cannot_publish_or_release(
        coordinated, monkeypatch, wait_at):
    setup, value = coordinated, coordinated.value
    terminal = _terminal(setup)
    assert value.runtime.poll_once(limit=1) == {"ok": True, "commands": 1, "receipts": 1}
    before = value.facts()
    original_prepare = terminal.delivery.prepare_publication
    original_transaction = value.workflows.transaction
    armed = False

    def expire(connection):
        expires, = connection.execute(
            "SELECT lease_expires_at FROM workflow_runs WHERE workflow_id=?",
            (setup.dispatch.workflow_id,),
        ).fetchone()
        value.clock.now = expires + 1

    @contextmanager
    def delayed_prepare(request):
        nonlocal armed
        with original_prepare(request) as prepared:
            if wait_at == "preparation":
                with original_transaction(write=False) as connection:
                    expire(connection)
            else:
                armed = True
            yield prepared

    @contextmanager
    def delayed_writer(*, write=True):
        nonlocal armed
        with original_transaction(write=write) as connection:
            if write and armed:
                armed = False
                expire(connection)
            yield connection

    with monkeypatch.context() as patch:
        patch.setattr(terminal.delivery, "prepare_publication", delayed_prepare)
        patch.setattr(value.workflows, "transaction", delayed_writer)
        summary = asyncio.run(value.coordinator.tick(value.clock()))
    assert [failure.code for failure in summary.failures] == ["lease_mismatch"]
    _assert_unpublished(setup, before)
    # A new owner claim can consume the original receipt without executing again.
    value.tick()
    assert value.facts().workflow.execution_state == "succeeded"
    assert setup.retained.events.count("pytest") == 1


@pytest.mark.parametrize("fail_after", ["publication", "settlement"])
def test_terminal_rollback_and_retry_reuse_exact_artifacts(coordinated, monkeypatch, fail_after):
    setup, value = coordinated, coordinated.value
    terminal = _terminal(setup)
    assert value.runtime.poll_once(limit=1) == {"ok": True, "commands": 1, "receipts": 1}
    before = value.facts()
    manifests_before = _manifests(value)
    participant, method = ((terminal.delivery, "publish_in_writer") if fail_after == "publication"
                           else (terminal.settlement, "settle_in_writer"))
    original = getattr(participant, method)

    def fail_after_mutation(*args, **kwargs):
        original(*args, **kwargs)
        raise WorkflowRepositoryError("dag_fixed_test_settlement_unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(participant, method, fail_after_mutation)
        value.tick()
        _assert_unpublished(setup, before)
        staged = _manifests(value)
        assert len(staged) == len(manifests_before) + 2
        for _ in range(2):
            value.tick()
            _assert_unpublished(setup, before)
            assert _manifests(value) == staged
    value.tick()
    assert value.facts().workflow.execution_state == "succeeded"
    assert _manifests(value) == staged
    assert setup.retained.events.count("pytest") == 1


def test_direct_terminal_replay_preserves_events_revision_and_artifacts(coordinated):
    setup, value = coordinated, coordinated.value
    participant, = value.coordinator.dag_fixed_test_dispatchers.values()
    with value.workflows.transaction() as connection:
        apply_workflow_inbox_schema(connection)
    assert value.runtime.poll_once(limit=1) == {"ok": True, "commands": 1, "receipts": 1}
    claim, = value.workflows.claim_due(setup.registered.owner_id,
        worker_id="terminal-replay", now=value.clock(), limit=1, lease_seconds=60)

    def terminalize():
        return participant.store.terminalize(claim, registration=setup.registered,
            step_key=setup.dispatch.step_key, generation=setup.dispatch.generation,
            expected_revision=value.facts().scope.workflow_revision, now=value.clock())

    assert terminalize() is True
    before, manifests = value.facts(), _manifests(value)
    assert before.workflow.execution_state == "succeeded"
    for _ in range(2):
        assert terminalize() is True
        assert value.facts() == before
        assert _manifests(value) == manifests
    assert setup.retained.events.count("pytest") == 1


def test_terminal_observation_records_original_inbox_state_transition(coordinated):
    setup, value = coordinated, coordinated.value
    with value.workflows.transaction() as connection:
        apply_workflow_inbox_schema(connection)
    previous_state = value.facts().steps[0].state
    assert value.runtime.poll_once(limit=1) == {"ok": True, "commands": 1, "receipts": 1}
    value.tick()
    with value.workflows.transaction(write=False) as connection:
        sequence, = connection.execute(
            "SELECT sequence FROM workflow_events WHERE workflow_id=? AND kind='step.observed'",
            (setup.dispatch.workflow_id,),
        ).fetchone()
        assert sequence > 0
        assert tuple(connection.execute(
            "SELECT state,state_entry_event_sequence FROM workflow_steps WHERE workflow_id=?",
            (setup.dispatch.workflow_id,),
        ).fetchone()) == ("succeeded", sequence)
        entry, = connection.execute(
            "SELECT previous_state,state,state_entry_event_sequence "
            "FROM workflow_workbench_state_entries WHERE workflow_id=?",
            (setup.dispatch.workflow_id,),
        ).fetchall()
        assert tuple(entry) == (previous_state, "succeeded", sequence)
        raw, = connection.execute(
            "SELECT observation_snapshot FROM workflow_dispatches WHERE workflow_id=?",
            (setup.dispatch.workflow_id,),
        ).fetchone()
        assert json.loads(raw) == {"state": "succeeded", "reason_code": None,
            "task_id": None, "attempt_id": None, "evidence_source": "confirmed"}


def test_terminal_rejects_foreign_artifact_store_before_any_io(coordinated, tmp_path):
    terminal = _terminal(coordinated)
    with pytest.raises(WorkflowRepositoryError, match="^dag_fixed_test_terminal_configuration_invalid$"):
        WorkflowFixedTestTerminal(terminal.repository, delivery=terminal.delivery,
            settlement=terminal.settlement, artifact_store=ArtifactStore(tmp_path / "foreign"),
            clock=coordinated.value.clock)
    assert not (tmp_path / "foreign").exists()


def test_direct_terminal_rejects_registration_drift_without_output_artifacts(coordinated):
    setup, value = coordinated, coordinated.value
    assert value.runtime.poll_once(limit=1) == {"ok": True, "commands": 1, "receipts": 1}
    claim, = value.workflows.claim_due(setup.registered.owner_id,
        worker_id="registration-drift", now=value.clock(), limit=1, lease_seconds=60)
    before, manifests = value.facts(), _manifests(value)
    with pytest.raises(WorkflowPersistenceError, match="^dag_fixed_test_registration_conflict$"):
        _terminal(setup).terminalize(claim,
            registration=replace(setup.registered, registration_id="foreign-registration"),
            step_key=setup.dispatch.step_key, generation=setup.dispatch.generation,
            expected_revision=before.scope.workflow_revision, now=value.clock())
    _assert_unpublished(setup, before)
    assert _manifests(value) == manifests


def test_failed_pytest_publishes_failed_validation_and_settles_completed_execution(tmp_path, monkeypatch):
    monkeypatch.setattr("tests.test_workflow_fixed_test_authenticated_node._original_slice",
        partial(_original_slice, test_source="def test_fixed_source():\n    assert 6 * 7 == 43\n"))
    retained = _l2_controller(tmp_path, monkeypatch)
    try:
        setup = _authenticated_ready(tmp_path, monkeypatch, retained, coordinator_dispatch=True)
        value = setup.value
        assert value.runtime.poll_once(limit=1) == {"ok": True, "commands": 1, "receipts": 1}
        # The fixed recipe completed and reported a real failing test. The
        # authenticated Command succeeded; validation still has to fail.
        assert b"1 failed" in retained.captures[0].stdout
        assert value.commands.get(setup.dispatch.command_id)["status"] == "succeeded"
        _assert_held(setup)
        value.tick()
        facts = value.facts()
        assert facts.steps[0].state == facts.workflow.execution_state == "failed"
        assert facts.workflow.validation_state == "failed"
        assert {item.output_key for item in facts.outputs} == {"junit", "test_report"}
        assert facts.root_budget.settlement == "settled"
        with value.workflows.transaction(write=False) as connection:
            assert connection.execute("SELECT state FROM workflow_dag_writer_leases").fetchone()[0] == "released"
            assert connection.execute("SELECT state FROM capability_reservations").fetchone()[0] == "released"
        value.tick()
        assert retained.events.count("pytest") == 1
    finally:
        if retained.runtime is not None:
            retained.runtime.close_all()
        os.close(retained.fd)
        retained.root._close()
