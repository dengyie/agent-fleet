"""Stopped reader-24 control requires its original live preparation and writer."""
from dataclasses import replace
import sqlite3
from types import SimpleNamespace

import pytest

from hub.domain.workflow_errors import WorkflowPersistenceError
from hub.infrastructure.workflow_fixed_test_control import FixedTestControlRequest, WorkflowFixedTestControl
from tests.test_workflow_fixed_test_coordinator_authenticated import coordinated as coordinated
from tests.test_workflow_fixed_test_control_authority import _state
from tests.test_workflow_fixed_test_stopped_terminal import stop_setup
from tests.test_workflow_fixed_test_terminal_authority import _terminal


@pytest.fixture
def stopped_control(coordinated, monkeypatch):
    setup = coordinated
    stop_setup(setup, monkeypatch, "cancel")
    assert setup.value.runtime.poll_once(limit=1) == {"ok": True, "commands": 1, "receipts": 1}
    settlement = _terminal(setup).settlement
    context = setup.dispatch.context
    return SimpleNamespace(setup=setup, repository=setup.value.workflows, settlement=settlement,
        control=WorkflowFixedTestControl(setup.value.workflows, enabled=True, settlement=settlement),
        scope=dict(owner_id=context.owner_id, workspace_id=context.workspace_id,
            workflow_id=context.workflow_id, step_key=context.step_key, generation=context.generation),
        context=context)


def _request(value, connection, action="cancel"):
    context = value.context
    revision = connection.execute("SELECT revision FROM workflow_runs WHERE owner_id=? AND workflow_id=?",
        (context.owner_id, context.workflow_id)).fetchone()[0]
    return FixedTestControlRequest(**value.scope, expected_revision=revision,
        context_digest=context.context_digest, dispatch_token=context.dispatch_token, action=action)


def _projection(connection):
    connection.execute("UPDATE workflow_steps SET state='cancelled',validation_state='inconclusive',"
        "reason_code='dag_fixed_test_cancelled'")


@pytest.mark.parametrize("action", ["cancel", "reconcile"])
def test_stopped_control_releases_original_ledgers_and_exact_replay(stopped_control, monkeypatch, action):
    value = stopped_control
    with value.settlement.prepare_stopped(**value.scope) as prepared, value.repository.transaction() as connection:
        _projection(connection)
        request = _request(value, connection, action)
        monkeypatch.setattr(value.repository, "transaction", lambda **_: pytest.fail("second connection"))
        monkeypatch.setattr(value.setup.value.artifacts, "read", lambda *a, **k: pytest.fail("artifact I/O in writer"))
        result = value.control.control_in_writer(connection, request,
            now=value.setup.value.clock(), prepared=prepared)
        assert result.state == "stopped" and not result.occupancy_retained
        assert result.physical_stop_authority and not result.execution_authorized
        assert result.journal_receipt_present
        assert connection.execute("SELECT settlement FROM workflow_budget_reservations").fetchone()[0] == "settled"
        before, changes = _state(connection), connection.total_changes
        assert value.control.control_in_writer(connection, request,
            now=value.setup.value.clock(), prepared=prepared) == result
        assert _state(connection) == before and connection.total_changes == changes


@pytest.mark.parametrize("authority", ["copy", "expired", "foreign", "thread", "process", "mutated"])
def test_stopped_preparation_cannot_be_copied_or_transferred(stopped_control, monkeypatch, authority):
    value = stopped_control
    with value.settlement.prepare_stopped(**value.scope) as original:
        prepared = replace(original) if authority == "copy" else original
        if authority == "foreign":
            from hub.infrastructure.workflow_fixed_test_settlement import WorkflowFixedTestSettlement
            value.control.settlement = WorkflowFixedTestSettlement(value.repository,
                enabled=True, delivery=value.settlement.delivery)
        if authority == "expired":
            value.settlement._stopped._active.clear()
        elif authority == "thread":
            monkeypatch.setattr("hub.infrastructure.workflow_fixed_test_stopped.threading.current_thread", lambda: object())
        elif authority == "process":
            monkeypatch.setattr("hub.infrastructure.workflow_fixed_test_stopped.os.getpid", lambda: -1)
        elif authority == "mutated":
            object.__setattr__(prepared, "request_digest", "e" * 64)
        with value.repository.transaction() as connection:
            _projection(connection)
            before, changes = _state(connection), connection.total_changes
            with pytest.raises(WorkflowPersistenceError):
                value.control.control_in_writer(connection, _request(value, connection),
                    now=value.setup.value.clock(), prepared=prepared)
            assert _state(connection) == before and connection.total_changes == changes


@pytest.mark.parametrize("mutation", ["witness", "receipt", "closure", "context", "command", "budget", "lease", "terminal", "validation", "reason", "revision"])
def test_stopped_authority_drift_preserves_original_occupancy(stopped_control, mutation):
    value = stopped_control
    with value.settlement.prepare_stopped(**value.scope) as prepared, value.repository.transaction() as connection:
        _projection(connection)
        request = _request(value, connection)
        sql = {
            "witness": "DELETE FROM platform_fixed_test_execution_witnesses",
            "receipt": "DELETE FROM platform_node_journal_receipts",
            "closure": "UPDATE platform_fixed_test_closure_publications SET publication_state='unknown'",
            "context": "DELETE FROM workflow_fixed_test_contexts",
            "command": "UPDATE platform_commands SET status='unknown'",
            "budget": "UPDATE workflow_budget_reservations SET settlement='unknown'",
            "lease": "UPDATE workflow_dag_writer_leases SET state='isolated'",
            "terminal": "UPDATE workflow_steps SET state='succeeded'",
            "validation": "UPDATE workflow_steps SET validation_state='passed'",
            "reason": "UPDATE workflow_steps SET reason_code='unrelated'",
            "revision": "UPDATE workflow_runs SET revision=revision+1",
        }[mutation]
        connection.execute(sql)
        before, changes = _state(connection), connection.total_changes
        with pytest.raises(WorkflowPersistenceError):
            value.control.control_in_writer(connection, request,
                now=value.setup.value.clock(), prepared=prepared)
        assert _state(connection) == before and connection.total_changes == changes


@pytest.mark.parametrize("table", ["workflow_fixed_test_contexts", "workflow_budget_reservations",
    "capability_reservations", "workflow_dag_writer_leases", "workflow_dag_root_reservations", "workflow_operations"])
def test_stopped_release_fault_preserves_callers_transaction(stopped_control, table):
    value = stopped_control
    with value.settlement.prepare_stopped(**value.scope) as prepared, value.repository.transaction() as connection:
        _projection(connection)
        connection.execute("UPDATE workflow_runs SET reason_code='caller-owned'")
        request, before = _request(value, connection), _state(connection)
        def deny(action, name, *unused):
            return sqlite3.SQLITE_DENY if action in (sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_INSERT) and name == table else sqlite3.SQLITE_OK
        connection.set_authorizer(deny)
        try:
            with pytest.raises(WorkflowPersistenceError):
                value.control.control_in_writer(connection, request,
                    now=value.setup.value.clock(), prepared=prepared)
        finally:
            connection.set_authorizer(None)
        assert _state(connection) == before and connection.in_transaction
        assert connection.execute("SELECT reason_code FROM workflow_runs").fetchone()[0] == "caller-owned"


def test_stopped_receipt_without_live_preparation_retains_unknown(stopped_control):
    value = stopped_control
    with value.repository.transaction() as connection:
        before, changes = _state(connection), connection.total_changes
        result = value.control.control_in_writer(connection, _request(value, connection), now=value.setup.value.clock())
        assert result.state == "unknown" and result.occupancy_retained and not result.physical_stop_authority
        assert _state(connection) == before and connection.total_changes == changes


def test_stopped_outer_rollback_preserves_original_occupancy(stopped_control):
    value = stopped_control
    with value.repository.transaction(write=False) as connection:
        before = _state(connection)
    with value.settlement.prepare_stopped(**value.scope) as prepared:
        with pytest.raises(RuntimeError, match="rollback"):
            with value.repository.transaction() as connection:
                _projection(connection)
                result = value.control.control_in_writer(connection, _request(value, connection),
                    now=value.setup.value.clock(), prepared=prepared)
                assert result.state == "stopped"
                raise RuntimeError("rollback")
    with value.repository.transaction(write=False) as connection:
        assert _state(connection) == before
