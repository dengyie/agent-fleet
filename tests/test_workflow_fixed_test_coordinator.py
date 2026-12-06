"""Real first-dispatch persistence through a default-off coordinator seam.

Qualification remains the explicitly labelled admission fixture. These tests
never claim Linux qualification, Node execution or full-chain integration.
"""
from __future__ import annotations

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from types import SimpleNamespace

import pytest

from hub.application.workflow_coordinator import WorkflowCoordinator, WorkflowCoordinatorError
from hub.application.workflow_fixed_test_dispatch import WorkflowFixedTestCoordinatorDispatch
from hub.composition.workflows import wire_workflows
from hub.infrastructure.workflow_fixed_test_coordinator import WorkflowFixedTestCoordinatorRepository
from hub.infrastructure.workflow_repository import WorkflowRepositoryError
from hub.domain.workflow_errors import WorkflowPersistenceError
from test_workflow_dag_fixed_test_integration import OWNER, STEP, WORKFLOW
from test_workflow_fixed_test_atomic_admission import _snapshot
from test_workflow_fixed_test_dispatch_writer import _fixture


def _setup(tmp_path, **options):
    setup, writer, _private, _public = _fixture(tmp_path)
    value = setup[0]
    store = WorkflowFixedTestCoordinatorRepository(writer)
    participant = WorkflowFixedTestCoordinatorDispatch(store)
    arguments = {"worker_id": "fixed-test-coordinator", "clock": value.clock,
        "dispatch_enabled": True, "dag_preparation_enabled": True,
        "dag_preparations": tuple(value.coordinator.dag_preparations.values()),
        "dag_fixed_test_dispatchers": (participant,)}
    arguments.update(options)
    coordinator = WorkflowCoordinator(value.workflows, **arguments)
    value.workflows.release_claims((setup[2],), now=value.clock(), next_poll_at=value.clock())
    return setup, writer, store, participant, coordinator


def _tick(value, coordinator):
    result = asyncio.run(coordinator.tick(value.clock()))
    value.clock.now += 1
    return result


def _count(value, table):
    with value.workflows.transaction(write=False) as connection:
        return connection.execute(f"SELECT count(*) FROM {table} WHERE workflow_id=?", (WORKFLOW,)).fetchone()[0]


def test_enabled_original_coordinator_commits_one_atomic_first_dispatch(tmp_path, monkeypatch):
    setup, writer, _store, _participant, coordinator = _setup(tmp_path,
        dag_fixed_test_dispatch_enabled=True)
    value = setup[0]
    calls = []
    original = writer.dispatch_in_writer

    def record(connection, claim, **kwargs):
        assert connection.in_transaction
        calls.append((claim, kwargs))
        return original(connection, claim, **kwargs)

    monkeypatch.setattr(writer, "dispatch_in_writer", record)
    try:
        for _ in range(3):
            assert _tick(value, coordinator).failures == ()
        assert len(calls) == 1
        assert calls[0][1]["expected_revision"] == setup[1].scope.workflow_revision
        with value.workflows.transaction(write=False) as connection:
            assert connection.execute("SELECT count(*) FROM platform_commands WHERE action='tool.workflow.test'").fetchone()[0] == 1
            assert connection.execute("SELECT count(*) FROM platform_command_outbox o JOIN platform_commands c USING(command_id) WHERE c.action='tool.workflow.test'").fetchone()[0] == 1
            assert tuple(connection.execute("SELECT stage,binding_kind,binding_run_id FROM workflow_dispatches WHERE workflow_id=?", (WORKFLOW,)).fetchone()) == ("bound", "external", None)
            assert connection.execute("SELECT state FROM workflow_steps WHERE workflow_id=?", (WORKFLOW,)).fetchone()[0] == "dispatching"
            for table in ("runs", "messages", "platform_usage_events"):
                assert connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
        assert _count(value, "workflow_fixed_test_contexts") == 1
        assert _count(value, "workflow_budget_reservations") == 1
    finally:
        value.runtime.close_all()


@pytest.mark.parametrize("options", [{}, {"dispatch_enabled": False, "dag_fixed_test_dispatch_enabled": True},
    {"dag_preparation_enabled": False, "dag_fixed_test_dispatch_enabled": True}])
def test_each_outer_gate_prevents_writer_call(tmp_path, monkeypatch, options):
    setup, writer, _store, _participant, coordinator = _setup(tmp_path, **options)
    value = setup[0]
    monkeypatch.setattr(writer, "dispatch_in_writer", lambda *_args, **_kwargs: pytest.fail("closed gate called writer"))
    try:
        assert _tick(value, coordinator).failures == ()
        assert _count(value, "workflow_dispatches") == 0
        assert value.facts().steps[0].state == "ready"
    finally:
        value.runtime.close_all()


@pytest.mark.parametrize("mutation", ["pause", "cancel", "freeze", "expiry", "revision", "source"])
def test_original_writer_rechecks_changed_authority_and_rolls_back(tmp_path, monkeypatch, mutation):
    setup, writer, _store, _participant, coordinator = _setup(tmp_path,
        dag_fixed_test_dispatch_enabled=True)
    value = setup[0]
    original = writer.dispatch_in_writer

    def drift(connection, claim, **kwargs):
        if mutation in {"pause", "cancel"}:
            connection.execute(f"UPDATE workflow_runs SET {mutation}_requested=1 WHERE workflow_id=?", (WORKFLOW,))
        elif mutation == "freeze":
            connection.execute("UPDATE workflow_schema_meta SET admission_mode='frozen'")
        elif mutation == "expiry":
            connection.execute("UPDATE workflow_runs SET lease_expires_at=? WHERE workflow_id=?", (value.clock(), WORKFLOW))
        elif mutation == "revision":
            connection.execute("UPDATE workflow_runs SET revision=revision+1 WHERE workflow_id=?", (WORKFLOW,))
        else:
            connection.execute("UPDATE platform_commands SET result='{}' WHERE action='artifact.receive'")
        return original(connection, claim, **kwargs)

    monkeypatch.setattr(writer, "dispatch_in_writer", drift)
    try:
        result = _tick(value, coordinator)
        assert len(result.failures) == 1
        assert _count(value, "workflow_dispatches") == 0
        assert _count(value, "workflow_budget_reservations") == 0
        assert value.facts().steps[0].state == "ready"
    finally:
        value.runtime.close_all()


def test_store_postcheck_failure_rolls_back_successful_original_writer(tmp_path, monkeypatch):
    setup, writer, store, _participant, _coordinator = _setup(tmp_path)
    value, facts = setup[:2]
    claim, = value.workflows.claim_due(OWNER, worker_id="coordinator-direct", now=value.clock(), limit=1, lease_seconds=60)
    original = writer.dispatch_in_writer

    def bad_result(*args, **kwargs):
        result = original(*args, **kwargs)
        object.__setattr__(result, "workflow_id", "wrong-workflow")
        return result

    monkeypatch.setattr(writer, "dispatch_in_writer", bad_result)
    try:
        with value.workflows.transaction(write=False) as connection:
            before = _snapshot(connection)
        with pytest.raises(WorkflowRepositoryError, match="dag_fixed_test_coordinator_result_invalid"):
            store.dispatch_prepared(claim, registration=setup[3], step_key=STEP, generation=1,
                expected_revision=facts.scope.workflow_revision, now=value.clock())
        with value.workflows.transaction(write=False) as connection:
            assert _snapshot(connection) == before
    finally:
        value.runtime.close_all()


def test_coordinator_configuration_rejects_bad_gate_duplicate_and_foreign_scope(tmp_path):
    setup, _writer, _store, participant, _coordinator = _setup(tmp_path)
    value = setup[0]
    arguments = {"worker_id": "bad-fixed-test", "clock": value.clock,
        "dag_preparations": tuple(value.coordinator.dag_preparations.values())}
    try:
        for gate in (0, 1, None, "true"):
            with pytest.raises(WorkflowCoordinatorError, match="invalid_coordinator_configuration"):
                WorkflowCoordinator(value.workflows, **arguments, dag_fixed_test_dispatch_enabled=gate)
        with pytest.raises(WorkflowCoordinatorError, match="duplicate_workflow_registration"):
            WorkflowCoordinator(value.workflows, **arguments, dag_fixed_test_dispatchers=(participant, participant))
        with pytest.raises(WorkflowCoordinatorError, match="dag_fixed_test_registration_conflict"):
            WorkflowCoordinator(value.workflows, worker_id="missing-preparation", clock=value.clock,
                dag_fixed_test_dispatchers=(participant,))
        preparation, = arguments["dag_preparations"]
        with pytest.raises(WorkflowCoordinatorError, match="dag_fixed_test_registration_conflict"):
            WorkflowCoordinator(value.workflows, worker_id="foreign-input", clock=value.clock,
                dag_preparations=(replace(preparation, input_target="other-node"),),
                dag_fixed_test_dispatchers=(participant,))
        with pytest.raises(WorkflowCoordinatorError, match="dag_fixed_test_registration_conflict"):
            WorkflowCoordinator(object(), **arguments, dag_fixed_test_dispatchers=(participant,))
        with pytest.raises(WorkflowCoordinatorError, match="invalid_coordinator_configuration"):
            WorkflowCoordinator(value.workflows, **arguments, dag_fixed_test_dispatchers=(object(),))
    finally:
        value.runtime.close_all()


@pytest.mark.parametrize("options,reason", [
    ({"workflow_dag_fixed_test_dispatch_enabled": True}, "dag_fixed_test_production_authority_unavailable"),
    ({"workflow_dag_fixed_test_dispatch_enabled": 1}, "invalid_dag_fixed_test_dispatch_configuration"),
    ({"workflow_dag_fixed_test_dispatchers": []}, "invalid_dag_fixed_test_dispatch_configuration"),
    ({"workflow_dag_fixed_test_dispatchers": (object(),)}, "invalid_dag_fixed_test_dispatch_configuration"),
])
def test_production_composition_refuses_fixture_authority_before_repository_access(options, reason):
    app = SimpleNamespace(extensions={"fleet": {"services": {}}})
    # Deliberately no config/store methods: rejection must precede repository
    # init, automatic migrations, background work or any other side effect.
    with pytest.raises(WorkflowRepositoryError, match=f"^{reason}$"):
        wire_workflows(app, object(), options)


def test_missing_registration_keeps_original_ready_generation_without_fallback(tmp_path, monkeypatch):
    setup, writer, _store, _participant, coordinator = _setup(tmp_path,
        dag_fixed_test_dispatch_enabled=True, dag_fixed_test_dispatchers=())
    value = setup[0]
    monkeypatch.setattr(writer, "dispatch_in_writer", lambda *_args, **_kwargs: pytest.fail("unregistered dispatch"))
    try:
        assert _tick(value, coordinator).failures == ()
        assert value.facts().steps[0].state == "ready"
        assert _count(value, "workflow_dispatches") == 0
    finally:
        value.runtime.close_all()


def test_inner_writer_gate_and_registration_drift_reject_before_transaction(tmp_path, monkeypatch):
    setup, writer, store, participant, _coordinator = _setup(tmp_path)
    value, facts, claim, registration = setup[:4]
    monkeypatch.setattr(value.workflows, "transaction", lambda **_kwargs: pytest.fail("invalid adapter opened writer"))
    try:
        writer.enabled = False
        with pytest.raises(WorkflowRepositoryError, match="dag_fixed_test_dispatch_disabled"):
            store.dispatch_prepared(claim, registration=registration, step_key=STEP, generation=1,
                expected_revision=facts.scope.workflow_revision, now=value.clock())
        writer.enabled = True
        with pytest.raises(WorkflowRepositoryError, match="dag_fixed_test_registration_conflict"):
            store.dispatch_prepared(claim, registration=replace(registration, registration_id="foreign"),
                step_key=STEP, generation=1, expected_revision=facts.scope.workflow_revision, now=value.clock())
        participant.target_key = "wrong-node"
        with pytest.raises(WorkflowPersistenceError, match="dag_fixed_test_registration_conflict"):
            asyncio.run(participant.dispatch_prepared(claim, step_key=STEP, generation=1,
                expected_revision=facts.scope.workflow_revision, now=value.clock()))
    finally:
        value.runtime.close_all()


def test_two_original_coordinators_do_not_duplicate_first_dispatch(tmp_path, monkeypatch):
    setup, writer, _store, participant, first = _setup(tmp_path,
        dag_fixed_test_dispatch_enabled=True)
    value = setup[0]
    second = WorkflowCoordinator(value.workflows, worker_id="second-fixed-coordinator", clock=value.clock,
        dispatch_enabled=True, dag_preparation_enabled=True, dag_fixed_test_dispatch_enabled=True,
        dag_preparations=tuple(value.coordinator.dag_preparations.values()),
        dag_fixed_test_dispatchers=(participant,))
    original = writer.dispatch_in_writer
    calls = []
    start = threading.Barrier(2)

    def dispatch(*args, **kwargs):
        calls.append(kwargs)
        return original(*args, **kwargs)

    def tick(coordinator):
        start.wait(timeout=5)
        return asyncio.run(coordinator.tick(value.clock()))

    monkeypatch.setattr(writer, "dispatch_in_writer", dispatch)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(tick, item) for item in (first, second)]
            results = [future.result(timeout=15) for future in futures]
        assert all(result.failures == () for result in results)
        assert len(calls) == 1
        assert _count(value, "workflow_dispatches") == 1
        assert _count(value, "workflow_fixed_test_contexts") == 1
    finally:
        value.runtime.close_all()


def test_tick_cancellation_waits_for_original_writer_before_releasing_claim(tmp_path, monkeypatch):
    setup, writer, _store, _participant, coordinator = _setup(tmp_path,
        dag_fixed_test_dispatch_enabled=True)
    value = setup[0]
    original = writer.dispatch_in_writer
    entered, finish = threading.Event(), threading.Event()
    release_observations = []
    original_release = value.workflows.release_claims

    def dispatch(*args, **kwargs):
        entered.set()
        assert finish.wait(timeout=5)
        return original(*args, **kwargs)

    def release(*args, **kwargs):
        release_observations.append(_count(value, "workflow_fixed_test_contexts"))
        return original_release(*args, **kwargs)

    async def scenario():
        task = asyncio.create_task(coordinator.tick(value.clock()))
        try:
            assert await asyncio.to_thread(entered.wait, 5)
            task.cancel()
            await asyncio.sleep(0)
            assert release_observations == []
        finally:
            finish.set()
        with pytest.raises(asyncio.CancelledError):
            await task

    monkeypatch.setattr(writer, "dispatch_in_writer", dispatch)
    monkeypatch.setattr(value.workflows, "release_claims", release)
    try:
        asyncio.run(scenario())
        assert release_observations == [1]
        assert _count(value, "workflow_dispatches") == 1
    finally:
        finish.set()
        value.runtime.close_all()
