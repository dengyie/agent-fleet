"""Original writer guards for durable schema-2 Commands; no production gate."""
from __future__ import annotations

import sqlite3

import pytest

from fleet_core.capability_execution import RegisteredCapabilityAction
from fleet_core.remote_workflow_test import REMOTE_TEST_ACTION
from hub.domain.capability import CapabilityStoreError
from hub.infrastructure.capability_dispatch import CapabilityDispatchRepository
from tests.test_workflow_dag_fixed_test_integration import ADAPTER, CAPABILITY
from tests.test_workflow_fixed_test_authenticated_node import (
    authenticated as authenticated,  # noqa: PLC0414
)


def guard(setup, *, enabled=True, actions=True):
    capabilities = setup.app.extensions["fleet"]["repositories"]["capabilities"]
    return CapabilityDispatchRepository(capabilities,
        actions=(RegisteredCapabilityAction(ADAPTER.id, CAPABILITY, REMOTE_TEST_ACTION),) if actions else (),
        fixed_test_command_public_key=setup.public_key if enabled else None)


def test_original_schema2_guard_accepts_without_run_or_writes(authenticated, monkeypatch):
    setup = authenticated
    dispatch = guard(setup)
    with setup.value.workflows.transaction() as connection:
        before = connection.total_changes
        runs = connection.execute("SELECT count(*) FROM runs").fetchone()[0]
        statements = []
        connection.set_trace_callback(statements.append)

        def no_connect(*args, **kwargs):
            raise AssertionError("guard opened another connection")

        monkeypatch.setattr(sqlite3, "connect", no_connect)
        for _ in range(2):
            dispatch.guard_command(connection, setup.command, setup.value.clock())
        connection.set_trace_callback(None)
        assert connection.total_changes == before
        assert connection.execute("SELECT count(*) FROM runs").fetchone()[0] == runs
        assert setup.command["run_id"] is None
        assert all(sql.lstrip().upper().startswith(("SELECT", "PRAGMA")) for sql in statements)


def test_schema2_guard_defaults_off(authenticated):
    with authenticated.value.workflows.transaction() as connection, pytest.raises(CapabilityStoreError):
        guard(authenticated, enabled=False).guard_command(
            connection, authenticated.command, authenticated.value.clock())


@pytest.mark.parametrize("mutation", [
    "missing_schema", "revoked", "rotated_credential", "expired", "cancelled", "paused",
    "step_cancelled", "wrong_command", "bad_signature", "stored_signature", "outbox_missing",
    "writer_released", "capability_released", "budget_settled", "source_changed", "action_unregistered",
    "qualification_changed", "requirements_changed", "writer_isolated", "root_budget_settled",
    "wrong_writer", "command_expired", "command_terminal", "legacy_wire",
])
def test_schema2_guard_rechecks_original_authorities(authenticated, mutation):
    setup = authenticated
    dispatch = guard(setup, actions=mutation != "action_unregistered")
    command = dict(setup.command)
    with setup.value.workflows.transaction() as connection:
        if mutation == "missing_schema":
            connection.execute("DELETE FROM platform_fixed_test_qualification_schema_meta")
        elif mutation == "revoked":
            connection.execute("UPDATE platform_fixed_test_sandbox_registrations SET lifecycle='revoked',"
                "retired_at=100.0,retired_actor_id='operator',retirement_reason='test'")
        elif mutation == "rotated_credential":
            connection.execute("UPDATE node_credentials SET salt=?", (b"rotated-generation",))
        elif mutation == "cancelled":
            connection.execute("UPDATE workflow_runs SET cancel_requested=1")
        elif mutation == "paused":
            connection.execute("UPDATE workflow_runs SET pause_requested=1")
        elif mutation == "step_cancelled":
            connection.execute("UPDATE workflow_steps SET state='cancelling'")
        elif mutation == "wrong_command":
            command["command_id"] = "wrong-command"
        elif mutation == "bad_signature":
            command["signature"] = "a" * 88
        elif mutation == "stored_signature":
            connection.execute("UPDATE platform_commands SET signature=? WHERE command_id=?",
                ("a" * 88, setup.dispatch.command_id))
        elif mutation == "outbox_missing":
            connection.execute("DELETE FROM platform_command_outbox WHERE command_id=?", (setup.dispatch.command_id,))
        elif mutation == "writer_released":
            connection.execute("UPDATE workflow_dag_writer_leases SET state='released'")
        elif mutation == "capability_released":
            connection.execute("UPDATE capability_reservations SET state='released'")
        elif mutation == "budget_settled":
            connection.execute("UPDATE workflow_budget_reservations SET settlement='settled'")
        elif mutation == "source_changed":
            connection.execute("UPDATE platform_commands SET signature=? WHERE action='artifact.receive'", ("a" * 88,))
        elif mutation == "qualification_changed":
            connection.execute("UPDATE platform_fixed_test_qualification_observations SET qualification_digest=?",
                ("a" * 64,))
        elif mutation == "requirements_changed":
            connection.execute("UPDATE capability_step_bindings SET requirements_snapshot=?", (b"{}",))
        elif mutation == "writer_isolated":
            connection.execute("UPDATE workflow_dag_writer_leases SET state='isolated'")
        elif mutation == "root_budget_settled":
            connection.execute("UPDATE workflow_dag_root_reservations SET settlement='settled'")
        elif mutation == "wrong_writer":
            connection.execute("UPDATE workflow_dag_writer_leases SET writer_ref_id='other-writer'")
        elif mutation == "command_expired":
            connection.execute("UPDATE workflow_steps SET active_deadline=?", (setup.value.clock(),))
        elif mutation == "command_terminal":
            connection.execute("UPDATE platform_commands SET status='succeeded' WHERE command_id=?",
                (setup.dispatch.command_id,))
        elif mutation == "legacy_wire":
            command["arguments"] = {**command["arguments"], "schema_version": 1}
        now = setup.policy.valid_until if mutation == "expired" else setup.value.clock()
        before = connection.total_changes
        with pytest.raises(CapabilityStoreError):
            dispatch.guard_command(connection, command, now)
        assert connection.total_changes == before
