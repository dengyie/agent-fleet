"""Lifecycle boundaries for authenticated fixed-test terminal consumption."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace

import pytest

from hub.domain.workflow_errors import WorkflowPersistenceError
from hub.infrastructure.workflow_fixed_test_admission import WorkflowFixedTestAdmission
from hub.infrastructure.workflow_fixed_test_coordinator import (
    WorkflowFixedTestCoordinatorRepository,
)
from hub.infrastructure.workflow_fixed_test_dispatch_writer import (
    WorkflowFixedTestDispatchWriter,
)
from hub.infrastructure.workflow_repository import WorkflowRepositoryError
from tests.test_workflow_dag_fixed_test_integration import OWNER, WORKSPACE
from tests.test_workflow_fixed_test_authenticated_node import _assert_held
from tests.test_workflow_fixed_test_coordinator_authenticated import coordinated as coordinated


def _store(setup):
    participant, = setup.value.coordinator.dag_fixed_test_dispatchers.values()
    return participant.store


def _snapshot(setup):
    tables = ("workflow_runs", "workflow_steps", "workflow_dispatches",
              "workflow_budget_reservations", "workflow_dag_root_reservations",
              "capability_reservations", "workflow_dag_writer_leases",
              "workflow_fixed_test_contexts", "workflow_operations",
              "workflow_artifact_refs", "workflow_evidence", "workflow_events")
    with setup.value.workflows.transaction(write=False) as connection:
        return {table: tuple(tuple(row) for row in connection.execute(
            f"SELECT * FROM {table} WHERE workflow_id=? ORDER BY rowid",
            (setup.dispatch.workflow_id,),
        )) for table in tables}


def _assert_single_execution(setup):
    assert setup.value.runtime.poll_once(limit=1) == {"ok": True, "commands": 0, "receipts": 0}
    assert len(setup.retained.dispatches) == setup.retained.events.count("pytest") == 1
    with setup.value.workflows.transaction(write=False) as connection:
        assert connection.execute(
            "SELECT count(*) FROM platform_commands WHERE action='tool.workflow.test'",
        ).fetchone()[0] == 1


def _assert_settled(setup):
    facts = setup.value.facts()
    assert facts.workflow.execution_state == facts.steps[0].state == "succeeded"
    assert {item.output_key for item in facts.outputs} == {"junit", "test_report"}
    assert facts.root_budget.settlement == "settled"
    assert all(row.settlement == "settled" for row in facts.step_budgets)
    with setup.value.workflows.transaction(write=False) as connection:
        for table in ("capability_reservations", "workflow_dag_writer_leases"):
            assert connection.execute(
                f"SELECT state FROM {table} WHERE workflow_id=?",
                (setup.dispatch.workflow_id,),
            ).fetchone()[0] == "released"


def _completed_claim(setup, worker_id: str):
    value = setup.value
    assert value.runtime.poll_once(limit=1) == {"ok": True, "commands": 1, "receipts": 1}
    claim, = value.workflows.claim_due(
        setup.registered.owner_id, worker_id=worker_id, now=value.clock(),
        limit=1, lease_seconds=60,
    )
    return claim


def _terminalize(setup, claim, *, expected_revision):
    value = setup.value
    return _store(setup).terminalize(
        claim, registration=setup.registered,
        step_key=setup.dispatch.step_key, generation=setup.dispatch.generation,
        expected_revision=expected_revision, now=value.clock(),
    )


@pytest.mark.parametrize("lifecycle", ["revoke", "replace"])
def test_authenticated_completion_keeps_old_registration_history_usable(
        coordinated, lifecycle):
    setup, value = coordinated, coordinated.value
    assert value.runtime.poll_once(limit=1) == {"ok": True, "commands": 1, "receipts": 1}

    if lifecycle == "revoke":
        setup.service.revoke(
            OWNER, setup.registered.registration_id, WORKSPACE, "retired after dispatch",
        )
    else:
        replacement = replace(setup.registered, registration_id="registration-replacement")
        setup.service.replace(
            OWNER, setup.registered.registration_id,
            {"registration": replacement.payload(),
             "qualification_policy": setup.policy.payload(),
             "expected_issuer": "retained-controller"},
        )

    # The admitted context carries the old immutable registration digest. A
    # later retirement/replacement affects new admission, not this completed
    # command's authenticated settlement.
    value.tick()
    _assert_settled(setup)
    _assert_single_execution(setup)


def test_cancelling_step_with_authenticated_completion_settles(coordinated):
    setup, value = coordinated, coordinated.value
    assert value.runtime.poll_once(limit=1) == {"ok": True, "commands": 1, "receipts": 1}
    with value.workflows.transaction() as connection:
        connection.execute(
            "UPDATE workflow_steps SET state='cancelling' WHERE workflow_id=?",
            (setup.dispatch.workflow_id,),
        )
        connection.execute(
            "UPDATE workflow_runs SET cancel_requested=1 WHERE workflow_id=?",
            (setup.dispatch.workflow_id,),
        )

    value.tick()
    _assert_settled(setup)
    _assert_single_execution(setup)


@pytest.mark.parametrize("mutation", ["cancelled", "stale_current"])
def test_terminal_rejects_noncurrent_or_cancelled_generation_and_keeps_occupancy(
        coordinated, mutation):
    setup, value = coordinated, coordinated.value
    claim = _completed_claim(setup, "terminal-lifecycle-reject")
    before = value.facts()
    with value.workflows.transaction() as connection:
        if mutation == "cancelled":
            connection.execute(
                "UPDATE workflow_steps SET state='cancelled' WHERE workflow_id=?",
                (setup.dispatch.workflow_id,),
            )
        else:
            connection.execute(
                "UPDATE workflow_steps SET is_current=0 WHERE workflow_id=?",
                (setup.dispatch.workflow_id,),
            )

    expected_code = ("dag_fixed_test_terminal_projection_conflict" if mutation == "cancelled"
                     else "dag_fixed_test_delivery_step_conflict")
    baseline = _snapshot(setup)
    with pytest.raises(WorkflowPersistenceError, match=f"^{expected_code}$"):
        _terminalize(setup, claim, expected_revision=before.scope.workflow_revision)
    assert _snapshot(setup) == baseline
    _assert_held(setup)
    _assert_single_execution(setup)
    with value.workflows.transaction(write=False) as connection:
        state, current = connection.execute(
            "SELECT state,is_current FROM workflow_steps WHERE workflow_id=?",
            (setup.dispatch.workflow_id,),
        ).fetchone()
        assert (state, current) == (("cancelled", 1) if mutation == "cancelled" else ("dispatching", 0))
    # The failed terminal attempt cannot create a second command or execute
    # the retained Node command again.
    with value.workflows.transaction(write=False) as connection:
        revision, = connection.execute(
            "SELECT revision FROM workflow_runs WHERE workflow_id=?",
            (setup.dispatch.workflow_id,),
        ).fetchone()
    assert revision == before.scope.workflow_revision


def test_revision_change_after_preparation_rejects_and_retains_occupancy(
        coordinated, monkeypatch):
    setup, value = coordinated, coordinated.value
    claim = _completed_claim(setup, "terminal-lifecycle-revision")
    before = value.facts()
    terminal = _store(setup).terminal
    original_prepare = terminal.delivery.prepare_publication
    after_drift = None

    @contextmanager
    def changed_prepare(request):
        nonlocal after_drift
        with original_prepare(request) as prepared:
            # Simulate a concurrent original-writer mutation after artifact
            # preparation but before terminal's writer fence.
            with value.workflows.transaction() as connection:
                connection.execute(
                    "UPDATE workflow_runs SET revision=revision+1 WHERE workflow_id=?",
                    (setup.dispatch.workflow_id,),
                )
            after_drift = _snapshot(setup)
            yield prepared

    with monkeypatch.context() as patch:
        patch.setattr(terminal.delivery, "prepare_publication", changed_prepare)
        with pytest.raises(WorkflowRepositoryError, match="^revision_conflict$"):
            _terminalize(setup, claim, expected_revision=before.scope.workflow_revision)

    assert after_drift is not None and _snapshot(setup) == after_drift
    _assert_held(setup)
    _assert_single_execution(setup)
    with value.workflows.transaction(write=False) as connection:
        assert connection.execute(
            "SELECT state FROM workflow_steps WHERE workflow_id=?",
            (setup.dispatch.workflow_id,),
        ).fetchone()[0] == "dispatching"
        assert connection.execute(
            "SELECT settlement FROM workflow_budget_reservations WHERE workflow_id=?",
            (setup.dispatch.workflow_id,),
        ).fetchone()[0] == "reserved"
    # The deliberate revision mutation is the only revision change; the
    # terminal writer did not project a second state/event or execute Node.
    assert value.facts().scope.workflow_revision == before.scope.workflow_revision + 1


def test_replacement_registration_cannot_consume_old_admitted_context(coordinated):
    setup, value = coordinated, coordinated.value
    claim = _completed_claim(setup, "terminal-lifecycle-replacement")
    replacement = replace(setup.registered, registration_id="registration-new-writer")
    setup.service.replace(
        OWNER, setup.registered.registration_id,
        {"registration": replacement.payload(),
         "qualification_policy": setup.policy.payload(),
         "expected_issuer": "retained-controller"},
    )

    admission = WorkflowFixedTestAdmission(
        value.coordinator.capability_admission.capabilities, replacement,
        sandbox_ref=setup.writer.admission.sandbox_ref,
        qualification=setup.policy,
        node_inputs=setup.writer.admission.node_inputs,
        enabled=True,
        qualification_repository=setup.service.repository,
        qualification_issuer="retained-controller",
    )
    writer = WorkflowFixedTestDispatchWriter(
        admission, value.commands, signing_key=setup.writer.signing_key, enabled=True,
    )
    store = WorkflowFixedTestCoordinatorRepository(writer)
    store.configure_terminal(_store(setup).terminal)
    before = value.facts()
    baseline = _snapshot(setup)
    manifests = set(value.artifacts.root.glob("*/manifest.json"))
    with pytest.raises(WorkflowPersistenceError, match="^dag_fixed_test_registration_conflict$"):
        store.terminalize(
            claim, registration=replacement, step_key=setup.dispatch.step_key,
            generation=setup.dispatch.generation,
            expected_revision=before.scope.workflow_revision, now=value.clock(),
        )
    assert _snapshot(setup) == baseline
    assert set(value.artifacts.root.glob("*/manifest.json")) == manifests
    _assert_held(setup)
    _assert_single_execution(setup)
    assert value.facts().scope.workflow_revision == before.scope.workflow_revision
