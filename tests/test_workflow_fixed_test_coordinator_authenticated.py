"""Original app/coordinator dispatch using durable credential-bound qualification.

The retained Linux controller ports are explicit L2 fixtures. Registration,
migration, admission, dispatch, Node execution and receipt use their owners.
"""
from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

from tests.test_workflow_fixed_test_authenticated_node import (
    _authenticated_ready, _assert_held, _l2_controller,
    authenticated as authenticated,
)
from hub.application.workflow_fixed_test_dispatch import WorkflowFixedTestCoordinatorDispatch
from hub.composition.workflows import wire_workflows
from hub.infrastructure.workflow_fixed_test_coordinator import WorkflowFixedTestCoordinatorRepository
from hub.infrastructure.workflow_repository import WorkflowRepositoryError


@pytest.fixture
def coordinated(tmp_path, monkeypatch):
    retained = _l2_controller(tmp_path, monkeypatch)
    try:
        yield _authenticated_ready(tmp_path, monkeypatch, retained, coordinator_dispatch=True)
    finally:
        if retained.runtime is not None:
            retained.runtime.close_all()
        os.close(retained.fd)
        retained.root._close()


def test_original_app_coordinator_dispatches_once_and_node_authenticates_receipt(coordinated):
    setup, value = coordinated, coordinated.value
    assert value.coordinator.dag_fixed_test_dispatch_enabled is True
    assert len(setup.retained.dispatches) == 1
    assert value.runtime.poll_once(limit=1) == {"ok": True, "commands": 1, "receipts": 1}
    assert value.commands.get(setup.dispatch.command_id)["status"] == "succeeded"
    # Receipt authentication alone does not settle the original occupancy;
    # the coordinator terminal consumer owns publication and settlement.
    _assert_held(setup)
    for _ in range(3):
        value.tick()
        assert value.runtime.poll_once(limit=1) == {"ok": True, "commands": 0, "receipts": 0}
    assert len(setup.retained.dispatches) == 1
    assert setup.retained.events.count("pytest") == 1
    assert b"1 passed" in setup.retained.captures[0].stdout
    with value.workflows.transaction(write=False) as connection:
        assert connection.execute("SELECT state FROM workflow_dag_writer_leases WHERE dispatch_token=?",
            (setup.dispatch.context.dispatch_token,)).fetchone()[0] == "released"


def test_original_coordinator_publishes_settles_and_releases_one_complete_generation(coordinated):
    setup, value = coordinated, coordinated.value
    assert value.runtime.poll_once(limit=1) == {"ok": True, "commands": 1, "receipts": 1}
    value.tick()
    facts = value.facts()
    assert facts.steps[0].state == "succeeded"
    assert facts.workflow.execution_state == "succeeded"
    assert facts.workflow.validation_state == "passed"
    assert {item.output_key for item in facts.outputs} == {"junit", "test_report"}
    assert facts.root_budget.settlement == "settled"
    assert (facts.root_budget.charged_tokens, facts.root_budget.charged_requests) == (0, 0)
    assert all((row.settlement, row.charged_tokens, row.charged_requests) == ("settled", 0, 0)
        for row in facts.step_budgets)
    with value.workflows.transaction(write=False) as connection:
        for table in ("capability_reservations", "workflow_dag_writer_leases"):
            assert connection.execute(f"SELECT state FROM {table} WHERE workflow_id=?",
                (facts.scope.workflow_id,)).fetchone()[0] == "released"
    sequence, revision = facts.event_sequence, facts.scope.workflow_revision
    for _ in range(3):
        value.tick()
        assert value.runtime.poll_once(limit=1) == {"ok": True, "commands": 0, "receipts": 0}
    after = value.facts()
    assert (after.event_sequence, after.scope.workflow_revision) == (sequence, revision)
    assert len(setup.retained.dispatches) == setup.retained.events.count("pytest") == 1


@pytest.mark.parametrize("drift", [
    "missing_qualification", "foreign_qualification", "disabled_admission",
    "disabled_writer", "signer", "commands", "repository", "issuer",
])
def test_composition_rejects_authority_drift_before_repository_access(authenticated, monkeypatch, drift):
    setup = authenticated
    writer, repository = setup.writer, setup.value.workflows
    store = WorkflowFixedTestCoordinatorRepository(writer)
    participant = WorkflowFixedTestCoordinatorDispatch(store)
    config = setup.app.extensions["fleet"]["config"]
    dependencies = {"workflows": repository, "platform_commands": setup.value.commands,
        "workflow_dag_fixed_test_dispatch_enabled": True,
        "workflow_dag_fixed_test_dispatchers": (participant,)}
    if drift == "missing_qualification":
        monkeypatch.setattr(writer.admission, "qualification_repository", None)
    elif drift == "foreign_qualification":
        monkeypatch.setattr(writer.admission.qualification_repository, "repository", object())
    elif drift == "disabled_admission":
        monkeypatch.setattr(writer.admission, "enabled", False)
    elif drift == "disabled_writer":
        monkeypatch.setattr(writer, "enabled", False)
    elif drift == "signer":
        monkeypatch.setattr(writer, "signing_key", b"x" * 32)
    elif drift == "issuer":
        monkeypatch.setattr(writer.admission, "qualification_issuer", None)
    else:
        dependencies["platform_commands" if drift == "commands" else "workflows"] = object()
    monkeypatch.setattr(repository, "transaction", lambda **_: pytest.fail("invalid assembly opened store"))
    monkeypatch.setattr(repository, "init", lambda: pytest.fail("invalid assembly initialized store"))
    with pytest.raises(WorkflowRepositoryError, match="^dag_fixed_test_production_authority_unavailable$"):
        wire_workflows(SimpleNamespace(extensions={"fleet": {"services": {}}}), config, dependencies)


def test_durable_dispatch_composition_requires_execution_witness_reader(authenticated):
    setup = authenticated
    participant = WorkflowFixedTestCoordinatorDispatch(WorkflowFixedTestCoordinatorRepository(setup.writer))
    dependencies = {"workflows": setup.value.workflows, "platform_commands": setup.value.commands,
        "workflow_dag_preparation_enabled": True,
        "workflow_dag_fixed_test_dispatch_enabled": True,
        "workflow_dag_fixed_test_dispatchers": (participant,)}
    with pytest.raises(WorkflowRepositoryError, match="^dag_fixed_test_execution_witness_required$"):
        wire_workflows(SimpleNamespace(extensions={"fleet": {"services": {}}}),
            setup.app.extensions["fleet"]["config"], dependencies)
