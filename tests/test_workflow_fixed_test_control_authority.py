"""Same-writer control using authenticated reader-24 publication authority.

The real receipt fixture retains explicit L2 controller ports: these tests
verify authority consumption and transactions, not live Linux confinement.
No-start remains unavailable without a durable original-writer proof.
"""
from __future__ import annotations

import sqlite3
from dataclasses import replace

import pytest
from test_workflow_repository import prepare_database
from test_workflow_fixed_test_reader24_settlement import (
    _prepare_writer, _settler,
    authenticated as authenticated, candidate as candidate, publication as publication,
)

from hub.infrastructure.workflow_fixed_test_control import (
    FixedTestControlRequest,
    FixedTestControlResult,
    WorkflowFixedTestControl,
)
from hub.domain.workflow_errors import WorkflowPersistenceError
from hub.infrastructure.workflow_fixed_test_delivery import WorkflowFixedTestDelivery
from hub.infrastructure.workflow_fixed_test_settlement import WorkflowFixedTestSettlement
from hub.infrastructure.workflow_repository import WorkflowRepositoryError

OWNER = "owner@example.test"
WORKSPACE = "workspace"
WORKFLOW = "fixed-test-control-red"
STEP = "validate-source"
TOKEN = "dispatch-token"


def request(*, action="cancel", context="a" * 64, generation=1, revision=1, **changes):
    values = {"owner_id": OWNER, "workspace_id": WORKSPACE, "workflow_id": WORKFLOW, "step_key": STEP,
              "generation": generation, "expected_revision": revision, "context_digest": context,
              "dispatch_token": TOKEN, "action": action}
    values.update(changes)
    return FixedTestControlRequest(**values)


def writer(repository):
    connection = sqlite3.connect(repository.db_path, isolation_level=None)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys=ON")
    connection.execute("BEGIN IMMEDIATE")
    return connection


def test_admitted_intent_requires_authenticated_no_start_before_release(tmp_path):
    repository = prepare_database(tmp_path / "platform.db")
    control = WorkflowFixedTestControl(repository, enabled=True)
    connection = writer(repository)
    try:
        with pytest.raises(WorkflowRepositoryError, match="dag_fixed_test_control_unavailable"):
            control.control_in_writer(connection, request(), now=100.0)
    finally:
        connection.rollback()
        connection.close()


def test_queued_or_accepted_and_lease_expiry_retain_unknown_occupancy(tmp_path):
    repository = prepare_database(tmp_path / "platform.db")
    control = WorkflowFixedTestControl(repository, enabled=True)
    connection = writer(repository)
    try:
        before = connection.total_changes
        for action in ("cancel", "reconcile"):
            with pytest.raises(WorkflowRepositoryError, match="dag_fixed_test_control_unavailable"):
                control.control_in_writer(connection, request(action=action), now=100.0)
        assert connection.total_changes == before
        assert connection.in_transaction
    finally:
        connection.rollback()
        connection.close()


@pytest.mark.parametrize("field,value", [
    ("context_digest", "bad"),
    ("generation", True),
    ("expected_revision", 0),
    ("action", "pause"),
    ("manual_only", 1),
])
def test_control_request_is_strictly_typed(field, value):
    with pytest.raises(Exception, match="invalid_dag_fixed_test_control_request"):
        request(**{field: value})


def test_absent_context_never_authorizes_no_start_release(tmp_path):
    """An empty database is missing evidence, not a positive no-start fixture."""
    repository = prepare_database(tmp_path / "platform.db")
    control = WorkflowFixedTestControl(repository, enabled=True)
    connection = writer(repository)
    try:
        before = connection.total_changes
        with pytest.raises(WorkflowRepositoryError, match="dag_fixed_test_control_unavailable"):
            control.control_in_writer(connection, request(), now=100.0)
        assert connection.total_changes == before and connection.in_transaction
    finally:
        connection.rollback()
        connection.close()


def _request(value, connection, *, action="cancel"):
    context = value.context
    revision = connection.execute(
        "SELECT revision FROM workflow_runs WHERE owner_id=? AND workflow_id=?",
        (context.owner_id, context.workflow_id),
    ).fetchone()[0]
    return FixedTestControlRequest(context.owner_id, context.workspace_id, context.workflow_id,
        context.step_key, context.generation, revision, context.context_digest,
        context.dispatch_token, action)


def _state(connection):
    cursor = connection.cursor()
    try:
        cursor.row_factory = None
        return tuple((table, tuple(cursor.execute(f"SELECT * FROM main.{table} ORDER BY rowid")))
            for table in ("workflow_budget_reservations", "workflow_dag_root_reservations",
                "capability_reservations", "workflow_dag_writer_leases", "workflow_runs",
                "workflow_steps", "workflow_dispatches", "workflow_events", "workflow_operations",
                "workflow_artifact_refs", "workflow_evidence"))
    finally:
        cursor.close()


def _control(value):
    return WorkflowFixedTestControl(value.repository, enabled=True, settlement=_settler(value))


@pytest.mark.parametrize("action", ["cancel", "reconcile"])
def test_authenticated_completed_publication_releases_and_replays_without_terminal_writes(publication, monkeypatch, action):
    value = publication
    control = _control(value)
    with value.delivery.prepare_publication(value.request) as prepared, value.repository.transaction() as connection:
        _prepare_writer(value, connection, prepared)
        req = _request(value, connection, action=action)
        projection_before = tuple(connection.execute("SELECT state,validation_state FROM workflow_steps").fetchone())
        monkeypatch.setattr(value.repository, "transaction", lambda **_: pytest.fail("second connection"))
        monkeypatch.setattr(value.setup.value.artifacts, "read", lambda *a, **k: pytest.fail("filesystem in writer"))
        result = control.control_in_writer(connection, req, now=value.setup.value.clock(), prepared=prepared)
        assert result.state == "released" and result.occupancy_retained is False
        assert result.execution_authorized is False and result.physical_stop_authority is True
        assert result.command_present and result.command_claimed and result.journal_receipt_present
        assert tuple(connection.execute("SELECT settlement,charged_tokens,charged_requests FROM workflow_budget_reservations").fetchone()) == ("settled", 0, 0)
        assert tuple(connection.execute("SELECT settlement,charged_tokens,charged_requests FROM workflow_dag_root_reservations").fetchone()) == ("settled", 0, 0)
        for table in ("capability_reservations", "workflow_dag_writer_leases"):
            assert connection.execute(f"SELECT state FROM {table}").fetchone()[0] == "released"
        assert tuple(connection.execute("SELECT state,validation_state FROM workflow_steps").fetchone()) == projection_before
        before, changes = _state(connection), connection.total_changes
        assert control.control_in_writer(connection, req, now=value.setup.value.clock(), prepared=prepared) == result
        assert _state(connection) == before and connection.total_changes == changes
        assert connection.in_transaction


@pytest.mark.parametrize("mutation", ["revision", "cancel-race", "unknown-budget", "isolated-lease", "missing-witness", "missing-receipt", "unknown-closure", "missing-context", "scope"])
def test_incomplete_or_racing_authority_preserves_occupancy(publication, mutation):
    value = publication
    control = _control(value)
    with value.delivery.prepare_publication(value.request) as prepared, value.repository.transaction() as connection:
        _prepare_writer(value, connection, prepared)
        req = _request(value, connection)
        if mutation == "revision":
            connection.execute("UPDATE workflow_runs SET revision=revision+1")
        elif mutation == "cancel-race":
            connection.execute("UPDATE workflow_steps SET state='cancelled'")
        elif mutation == "unknown-budget":
            connection.execute("UPDATE workflow_budget_reservations SET settlement='unknown'")
        elif mutation == "isolated-lease":
            connection.execute("UPDATE workflow_dag_writer_leases SET state='isolated'")
        elif mutation == "missing-witness":
            connection.execute("DELETE FROM platform_fixed_test_execution_witnesses")
        elif mutation == "missing-receipt":
            connection.execute("DELETE FROM platform_node_journal_receipts")
        elif mutation == "unknown-closure":
            connection.execute("UPDATE platform_fixed_test_closure_publications SET publication_state='unknown'")
        elif mutation == "missing-context":
            connection.execute("DELETE FROM workflow_fixed_test_contexts")
        elif mutation == "scope":
            req = replace(req, context_digest="f" * 64)
        before, changes = _state(connection), connection.total_changes
        with pytest.raises(WorkflowPersistenceError):
            control.control_in_writer(connection, req, now=value.setup.value.clock(), prepared=prepared)
        assert _state(connection) == before and connection.total_changes == changes
        assert connection.in_transaction


@pytest.mark.parametrize("missing", ["prepared", "publication", "terminal-projection", "settlement"])
def test_prepared_dto_or_completed_receipt_alone_cannot_release(publication, missing):
    value = publication
    control = _control(value) if missing != "settlement" else WorkflowFixedTestControl(value.repository, enabled=True)
    with value.delivery.prepare_publication(value.request) as prepared, value.repository.transaction() as connection:
        if missing not in {"publication", "terminal-projection"}:
            _prepare_writer(value, connection, prepared)
        elif missing == "terminal-projection":
            value.delivery.publish_in_writer(connection, value.request, prepared=prepared, now=value.setup.value.clock())
        req = _request(value, connection)
        before, changes = _state(connection), connection.total_changes
        if missing == "prepared":
            result = control.control_in_writer(connection, req, now=value.setup.value.clock())
            assert result.state == "unknown" and result.occupancy_retained
            assert result.physical_stop_authority is False
        else:
            with pytest.raises(WorkflowPersistenceError):
                control.control_in_writer(connection, req, now=value.setup.value.clock(), prepared=prepared)
        assert _state(connection) == before and connection.total_changes == changes


def test_expired_publication_barrier_cannot_release(publication):
    value = publication
    control = _control(value)
    with value.delivery.prepare_publication(value.request) as prepared, value.repository.transaction() as connection:
        _prepare_writer(value, connection, prepared)
    with value.repository.transaction() as connection:
        before, changes = _state(connection), connection.total_changes
        with pytest.raises(WorkflowPersistenceError):
            control.control_in_writer(connection, _request(value, connection),
                now=value.setup.value.clock(), prepared=prepared)
        assert _state(connection) == before and connection.total_changes == changes


@pytest.mark.parametrize("table", ["workflow_budget_reservations", "capability_reservations", "workflow_dag_writer_leases", "workflow_dag_root_reservations", "workflow_operations"])
def test_control_release_fault_rolls_back_savepoint_and_preserves_caller_writes(publication, table):
    value = publication
    control = _control(value)
    with value.delivery.prepare_publication(value.request) as prepared, value.repository.transaction() as connection:
        _prepare_writer(value, connection, prepared)
        connection.execute("UPDATE workflow_runs SET reason_code='caller-owned'")
        req, before = _request(value, connection), _state(connection)

        def deny(action, arg1, arg2, db, trigger):
            return sqlite3.SQLITE_DENY if action in (sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_INSERT) and arg1 == table else sqlite3.SQLITE_OK

        connection.set_authorizer(deny)
        try:
            with pytest.raises(WorkflowPersistenceError):
                control.control_in_writer(connection, req, now=value.setup.value.clock(), prepared=prepared)
        finally:
            connection.set_authorizer(None)
        assert _state(connection) == before and connection.in_transaction
        assert connection.execute("SELECT reason_code FROM workflow_runs").fetchone()[0] == "caller-owned"


def test_outer_rollback_restores_publication_projection_and_control_release(publication):
    value = publication
    control = _control(value)
    with value.repository.transaction(write=False) as connection:
        before = _state(connection)
    with pytest.raises(RuntimeError, match="caller rollback"):
        with value.delivery.prepare_publication(value.request) as prepared, value.repository.transaction() as connection:
            _prepare_writer(value, connection, prepared)
            control.control_in_writer(connection, _request(value, connection),
                now=value.setup.value.clock(), prepared=prepared)
            raise RuntimeError("caller rollback")
    with value.repository.transaction(write=False) as connection:
        assert _state(connection) == before


@pytest.mark.parametrize("state", ["queued", "leased", "accepted", "unknown", "missing-command"])
def test_real_command_without_terminal_authority_or_after_lease_expiry_remains_unknown(authenticated, state):
    setup = authenticated
    repository, context = setup.value.workflows, setup.dispatch.context
    control = WorkflowFixedTestControl(repository, enabled=True)
    with repository.transaction() as connection:
        if state == "missing-command":
            # These are test-database rows only. Missing Hub rows never prove
            # that an earlier delivery did not cross the Node claim boundary.
            connection.execute("DELETE FROM platform_command_outbox WHERE command_id=?", (setup.dispatch.command_id,))
            connection.execute("DELETE FROM platform_commands WHERE command_id=?", (setup.dispatch.command_id,))
        else:
            connection.execute("UPDATE platform_commands SET status=?,lease_owner=?,lease_until=? WHERE command_id=?",
                (state, "original-node" if state == "leased" else None, 1 if state == "leased" else None, setup.dispatch.command_id))
        revision = connection.execute("SELECT revision FROM workflow_runs WHERE workflow_id=?", (context.workflow_id,)).fetchone()[0]
        before, changes = _state(connection), connection.total_changes
        for action in ("cancel", "reconcile"):
            req = FixedTestControlRequest(context.owner_id, context.workspace_id, context.workflow_id,
                context.step_key, context.generation, revision, context.context_digest, context.dispatch_token, action)
            result = control.control_in_writer(connection, req, now=100000)
            assert result.state == "unknown" and result.occupancy_retained
            assert result.execution_authorized is False and result.physical_stop_authority is False
        assert _state(connection) == before and connection.total_changes == changes


@pytest.mark.parametrize("drift", ["foreign-settlement", "foreign-delivery", "disabled-settlement", "foreign-preparer", "disabled-control"])
def test_control_rechecks_original_enabled_participants(publication, monkeypatch, drift):
    value = publication
    control = _control(value)
    with value.delivery.prepare_publication(value.request) as prepared, value.repository.transaction() as connection:
        _prepare_writer(value, connection, prepared)
        req = _request(value, connection)
        if drift == "foreign-settlement":
            monkeypatch.setattr(control.settlement, "repository", object())
        elif drift == "foreign-delivery":
            monkeypatch.setattr(control.settlement.delivery, "repository", object())
        elif drift == "disabled-settlement":
            monkeypatch.setattr(control.settlement, "enabled", False)
        elif drift == "foreign-preparer":
            delivery = WorkflowFixedTestDelivery(value.repository, artifact_store=value.setup.value.artifacts,
                command_public_key=value.setup.public_key, enabled=True)
            monkeypatch.setattr(control.settlement, "delivery", delivery)
        elif drift == "disabled-control":
            monkeypatch.setattr(control, "enabled", False)
        before, changes = _state(connection), connection.total_changes
        with pytest.raises(WorkflowPersistenceError):
            control.control_in_writer(connection, req, now=value.setup.value.clock(), prepared=prepared)
        assert _state(connection) == before and connection.total_changes == changes


def test_control_constructor_rejects_foreign_or_incomplete_settlement(publication, tmp_path):
    value = publication
    other = prepare_database(tmp_path / "other.db")
    for settlement in (object(), WorkflowFixedTestSettlement(value.repository, enabled=True),
                       WorkflowFixedTestSettlement(other, enabled=True)):
        with pytest.raises(WorkflowRepositoryError, match="dag_fixed_test_control_configuration_invalid"):
            WorkflowFixedTestControl(value.repository, enabled=True, settlement=settlement)


@pytest.mark.parametrize("changes", [
    {"state": "released", "occupancy_retained": False},
    {"state": "unknown", "physical_stop_authority": True},
])
def test_positive_control_result_requires_completed_authority_contract(changes):
    values = {"state": "unknown", "occupancy_retained": True, **changes}
    with pytest.raises(WorkflowRepositoryError, match="invalid_dag_fixed_test_control_result"):
        FixedTestControlResult(**values)
