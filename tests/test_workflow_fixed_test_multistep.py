"""Reader24 original coordinator/authenticated Node sequential DAG acceptance.

Linux controller syscalls are explicit L2 fixtures; pytest, signed commands,
credential-bound receipts, publication and settlement use original owners.
"""
import asyncio
import os
import sqlite3

import pytest

from hub.infrastructure.workflow_fixed_test_dispatch_writer import WorkflowFixedTestDispatchWriterError
from tests.test_workflow_repository import OWNER

from tests.test_workflow_fixed_test_authenticated_node import (
    _authenticated_ready, _l2_controller, _install_authenticated_provider,
)
from tests.test_workflow_dag_fixed_test_integration import STEP


def test_reader24_two_step_first_result_preserves_running_workflow(tmp_path, monkeypatch):
    retained = _l2_controller(tmp_path, monkeypatch)
    next_retained = None
    try:
        setup = _authenticated_ready(tmp_path, monkeypatch, retained,
            coordinator_dispatch=True, step_dependencies=((STEP, ()), ("validate-again", (STEP,))))
        value = setup.value
        assert len(retained.dispatches) == 1
        assert value.runtime.poll_once(limit=1) == {"ok": True, "commands": 1, "receipts": 1}
        value.tick()
        facts = value.facts()
        assert facts.steps[0].state == "succeeded"
        assert facts.steps[1].state == "pending"
        assert facts.workflow.execution_state == "running"
        assert facts.root_budget.settlement == "reserved"
        assert facts.step_budgets[0].settlement == "settled"
        assert retained.events.count("pytest") == 1
        from hub.bootstrap import create_app
        # Recompose the Hub from the original repositories after the first
        # settlement; no in-memory claim or previous projection can authorize
        # the second step.
        app = create_app(setup.app.extensions["fleet"]["config"],
            repositories=dict(setup.app.extensions["fleet"]["repositories"]))
        app.extensions["fleet"]["services"]["platform_delivery"].clock = value.clock
        value.transport.client = app.test_client()
        value.coordinator = app.extensions["fleet"]["services"]["workflow_coordinator"]
        value.tick()
        assert value.facts().steps[1].state == "waiting_node"
        assert value.runtime.poll_once(limit=1) == {"ok": True, "commands": 1, "receipts": 1}
        value.tick()
        assert value.facts().steps[1].state == "ready"
        value.tick()
        assert len(retained.dispatches) == 2
        next_path = tmp_path / "next-slot"
        next_path.mkdir()
        next_retained = _l2_controller(next_path, monkeypatch)
        _install_authenticated_provider(next_path, value, next_retained,
            retained.dispatches[-1], setup.policy)
        assert value.runtime.poll_once(limit=1) == {"ok": True, "commands": 1, "receipts": 1}
        value.tick()
        facts = value.facts()
        assert [step.state for step in facts.steps] == ["succeeded", "succeeded"]
        assert facts.workflow.execution_state == "succeeded"
        assert facts.workflow.validation_state == "passed"
        assert facts.root_budget.settlement == "settled"
        assert all(row.settlement == "settled" for row in facts.step_budgets)
        assert len(facts.outputs) == 4
        sequence, revision = facts.event_sequence, facts.scope.workflow_revision
        for _ in range(3):
            value.tick()
            assert value.runtime.poll_once(limit=1) == {"ok": True, "commands": 0, "receipts": 0}
        after = value.facts()
        assert (after.event_sequence, after.scope.workflow_revision) == (sequence, revision)
        assert len(retained.dispatches) == 2
        assert retained.events.count("pytest") == next_retained.events.count("pytest") == 1
    finally:
        if next_retained is not None:
            if next_retained.runtime is not None:
                next_retained.runtime.close_all()
            os.close(next_retained.fd)
            next_retained.root._close()
        if retained.runtime is not None:
            retained.runtime.close_all()
        os.close(retained.fd)
        retained.root._close()


def test_reader23_keeps_multistep_dispatch_disabled(tmp_path, monkeypatch):
    retained = _l2_controller(tmp_path, monkeypatch)
    try:
        with pytest.raises(WorkflowFixedTestDispatchWriterError, match="workflow_fixed_test_reader21_graph_unavailable"):
            _authenticated_ready(tmp_path, monkeypatch, retained,
                coordinator_dispatch=False,
                step_dependencies=((STEP, ()), ("validate-again", (STEP,))))
    finally:
        if retained.runtime is not None:
            retained.runtime.close_all()
        os.close(retained.fd)
        retained.root._close()


@pytest.fixture
def first_settled(tmp_path, monkeypatch):
    retained = _l2_controller(tmp_path, monkeypatch)
    try:
        setup = _authenticated_ready(tmp_path, monkeypatch, retained,
            coordinator_dispatch=True, step_dependencies=((STEP, ()), ("validate-again", (STEP,))))
        assert setup.value.runtime.poll_once(limit=1) == {"ok": True, "commands": 1, "receipts": 1}
        setup.value.tick()
        assert setup.value.facts().steps[0].state == "succeeded"
        yield setup
    finally:
        if retained.runtime is not None:
            retained.runtime.close_all()
        os.close(retained.fd)
        retained.root._close()


def _execution_rows(connection):
    return tuple((table, tuple(tuple(row) for row in connection.execute(
        f"SELECT * FROM {table} ORDER BY rowid"))) for table in (
        "workflow_dispatches", "workflow_budget_reservations", "workflow_dag_root_reservations",
        "workflow_fixed_test_contexts", "workflow_dag_writer_leases", "capability_reservations",
        "capability_step_bindings", "workflow_dag_edges", "platform_commands", "platform_command_outbox"))


@pytest.mark.parametrize("mutation", ["proof-missing", "release-digest", "root-state", "unknown-command",
                                      "witness-missing", "ancestor-evidence", "budget-unknown"])
def test_second_preparation_rejects_unverified_history_without_execution_writes(first_settled, mutation):
    setup, value = first_settled, first_settled.value
    with value.workflows.transaction() as connection:
        if mutation == "proof-missing":
            connection.execute("UPDATE workflow_fixed_test_contexts SET terminal_proof_snapshot=NULL,terminal_proof_digest=NULL")
        elif mutation == "release-digest":
            connection.execute("UPDATE capability_reservations SET release_evidence_digest=?", ("f" * 64,))
        elif mutation == "root-state":
            connection.execute("UPDATE workflow_dag_root_reservations SET settlement='settled'")
        elif mutation == "unknown-command":
            connection.execute("UPDATE platform_commands SET status='unknown' WHERE command_id=?", (setup.dispatch.command_id,))
        elif mutation == "witness-missing":
            connection.execute("DELETE FROM platform_fixed_test_execution_witnesses")
        elif mutation == "ancestor-evidence":
            connection.execute("DELETE FROM workflow_evidence")
        elif mutation == "budget-unknown":
            connection.execute("UPDATE workflow_budget_reservations SET settlement='unknown',charged_tokens=NULL,charged_requests=NULL")
        before = _execution_rows(connection)
    result = asyncio.run(value.coordinator.tick(value.clock()))
    if mutation != "ancestor-evidence":
        assert result.failures, result
    with value.workflows.transaction(write=False) as connection:
        assert _execution_rows(connection) == before
        assert connection.execute("SELECT resolved_snapshot FROM workflow_steps WHERE step_key='validate-again'").fetchone()[0] is None
    assert len(setup.retained.dispatches) == 1
    assert setup.retained.events.count("pytest") == 1


def test_reader24_diamond_executes_each_step_and_freezes_all_join_ancestors(tmp_path, monkeypatch):
    shape = ((STEP, ()), ("left", (STEP,)), ("right", (STEP,)), ("join", ("left", "right")))
    refs = {key: "slot-" + key for key, _ in shape}
    first = _l2_controller(tmp_path, monkeypatch)
    controllers = [first]
    try:
        setup = _authenticated_ready(tmp_path, monkeypatch, first, coordinator_dispatch=True,
            step_dependencies=shape, sandbox_refs=refs)
        value = setup.value
        for index, (key, _) in enumerate(shape):
            if index:
                for _ in range(12):
                    value.tick()
                    if len(first.dispatches) == index + 1:
                        break
                    # Sibling source preparation may happen before dispatch.
                    poll = value.runtime.poll_once(limit=1)
                    assert poll["ok"] is True and poll["commands"] == poll["receipts"]
                assert len(first.dispatches) == index + 1
                dispatch = first.dispatches[-1]
                assert dispatch.context.step_key == key
                slot_path = tmp_path / ("slot-" + key)
                slot_path.mkdir()
                retained = _l2_controller(slot_path, monkeypatch)
                controllers.append(retained)
                _install_authenticated_provider(slot_path, value, retained, dispatch, setup.policy)
            assert value.runtime.poll_once(limit=1) == {"ok": True, "commands": 1, "receipts": 1}
            value.tick()
            assert next(step for step in value.facts().steps if step.step_key == key).state == "succeeded"
        facts = value.facts()
        assert facts.workflow.execution_state == "succeeded"
        assert facts.workflow.validation_state == "passed"
        assert facts.root_budget.settlement == "settled"
        assert len(facts.outputs) == 8
        assert len(first.dispatches) == 4
        assert len({dispatch.context.dispatch_token for dispatch in first.dispatches}) == 4
        with value.workflows.transaction(write=False) as connection:
            assert {tuple(row) for row in connection.execute(
                "SELECT producer_step,producer_generation FROM workflow_dag_edges WHERE consumer_step='join'")} == {
                (STEP, 1), ("left", 1), ("right", 1)}
            assert {row[0] for row in connection.execute("SELECT state FROM workflow_dag_writer_leases")} == {"released"}
        sequence, revision = facts.event_sequence, facts.scope.workflow_revision
        for _ in range(3):
            value.tick()
            assert value.runtime.poll_once(limit=1) == {"ok": True, "commands": 0, "receipts": 0}
        assert (value.facts().event_sequence, value.facts().scope.workflow_revision) == (sequence, revision)
        assert all(controller.events.count("pytest") == 1 for controller in controllers)
    finally:
        for retained in reversed(controllers):
            if retained.runtime is not None:
                retained.runtime.close_all()
            os.close(retained.fd)
            retained.root._close()


def _second_ready(setup):
    value = setup.value
    value.tick()
    assert value.runtime.poll_once(limit=1) == {"ok": True, "commands": 1, "receipts": 1}
    value.tick()
    facts = value.facts()
    assert facts.steps[1].state == "ready"
    claim, = value.workflows.claim_due(OWNER, worker_id="second-admission-audit", now=value.clock(),
        limit=1, lease_seconds=60)
    return claim, facts


@pytest.mark.parametrize("mutation", ["ancestor-edge", "credential", "qualification", "registration", "sandbox-map"])
def test_next_admission_rechecks_current_authority_and_frozen_history(first_settled, mutation):
    from dataclasses import replace
    from fleet_core.workflow.contract_types import CatalogRef

    setup, value = first_settled, first_settled.value
    claim, facts = _second_ready(setup)
    if mutation == "credential":
        setup.app.extensions["fleet"]["platform_repository"].provision_node_credential(
            OWNER, setup.dispatch.context.node_id, secret="rotated-" + "z" * 40)
    elif mutation == "qualification":
        value.clock.now = setup.policy.valid_until
        claim, = value.workflows.claim_due(OWNER, worker_id="expired-qualification-audit",
            now=value.clock(), limit=1, lease_seconds=60)
    elif mutation == "registration":
        setup.writer.admission.registration = replace(setup.registered, registration_id="foreign-registration")
    elif mutation == "sandbox-map":
        setup.writer.admission.sandbox_refs = ((STEP, CatalogRef("other", 1)),)
    with value.workflows.transaction() as connection:
        if mutation == "ancestor-edge":
            connection.execute("UPDATE workflow_dag_edges SET definition_digest=? WHERE consumer_step='validate-again'",
                ("f" * 64,))
        before = _execution_rows(connection)
        with pytest.raises(WorkflowFixedTestDispatchWriterError):
            setup.writer.dispatch_in_writer(connection, claim, step_key="validate-again", generation=1,
                expected_revision=facts.scope.workflow_revision, now=value.clock())
        assert _execution_rows(connection) == before
        assert connection.in_transaction
    assert len(setup.retained.dispatches) == 1


def test_second_dispatch_savepoint_rolls_back_admission_when_command_write_fails(first_settled, monkeypatch):
    import sqlite3

    setup, value = first_settled, first_settled.value
    claim, facts = _second_ready(setup)
    monkeypatch.setattr(value.commands, "enqueue", lambda *a, **k: (_ for _ in ()).throw(sqlite3.OperationalError("injected")))
    with value.workflows.transaction() as connection:
        before = _execution_rows(connection)
        with pytest.raises(WorkflowFixedTestDispatchWriterError):
            setup.writer.dispatch_in_writer(connection, claim, step_key="validate-again", generation=1,
                expected_revision=facts.scope.workflow_revision, now=value.clock())
        assert _execution_rows(connection) == before
        assert connection.execute("SELECT state FROM workflow_steps WHERE step_key='validate-again'").fetchone()[0] == "ready"
        assert connection.execute("SELECT revision FROM workflow_runs").fetchone()[0] == facts.scope.workflow_revision


@pytest.mark.parametrize("mutation", ["missing", "duplicate", "foreign", "mutable", "bad-ref"])
def test_sandbox_ref_mapping_must_cover_exact_registered_steps(first_settled, mutation):
    from fleet_core.workflow.contract_types import CatalogRef
    from hub.infrastructure.workflow_fixed_test_candidate import WorkflowFixedTestCandidateReader
    from hub.infrastructure.workflow_repository import WorkflowRepositoryError

    setup = first_settled
    ref = setup.writer.admission.sandbox_ref
    mapping = ((STEP, ref), ("validate-again", ref))
    mapping = {
        "missing": mapping[:1],
        "duplicate": (mapping[0], mapping[0]),
        "foreign": (mapping[0], ("foreign", ref)),
        "mutable": list(mapping),
        "bad-ref": (mapping[0], ("validate-again", CatalogRef("invalid ref", 1))),
    }[mutation]
    with pytest.raises(WorkflowRepositoryError, match="dag_fixed_test_registration_conflict"):
        WorkflowFixedTestCandidateReader(setup.value.workflows, setup.registered,
            sandbox_ref=ref, node_inputs=setup.writer.admission.node_inputs, sandbox_refs=mapping)


@pytest.mark.parametrize("factory", [None, sqlite3.Row])
def test_sequential_history_keeps_caller_factories_and_prior_writes(first_settled, factory):
    from hub.infrastructure.workflow_fixed_test_history_reader import verify_sequential_history_in_writer

    setup, value = first_settled, first_settled.value
    revision = value.facts().scope.workflow_revision
    with value.workflows.transaction() as connection:
        connection.execute("UPDATE workflow_runs SET reason_code='caller-prior-write'")
        connection.row_factory = factory
        before = connection.total_changes
        observed = verify_sequential_history_in_writer(connection, repository=value.workflows,
            owner_id=OWNER, workspace_id=setup.dispatch.context.workspace_id,
            workflow_id=setup.dispatch.context.workflow_id, expected_revision=revision,
            selected=("validate-again", 1))
        assert len(observed.generations) == 2
        assert connection.row_factory is factory
        assert connection.total_changes == before and connection.in_transaction
