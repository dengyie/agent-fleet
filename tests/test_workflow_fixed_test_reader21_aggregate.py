"""Reader-21 aggregate closure tests."""
from __future__ import annotations

import sqlite3
from dataclasses import replace
from pathlib import Path

import pytest
from test_workflow_dag_fixed_test_integration import (
    NODE,
    OWNER,
    STEP,
    WORKFLOW,
    WORKSPACE,
)
from test_workflow_fixed_test_atomic_admission import _admit, _prepared, _service

from fleet_core.artifact_receive import RegisteredNodeInputs
from hub.infrastructure.workflow_fixed_test_reader21 import (
    WorkflowFixedTestReader21Error,
    read_reader21_aggregate,
)


def _fixture(tmp_path: Path):
    setup = _prepared(tmp_path, leaf=False)
    value = setup[0]
    assert value.workflows.migrate_workflow_fixed_test(
        enabled=True, artifact_root=value.artifacts.root, backup_root=tmp_path / "before")
    result = _admit(_service(setup), setup)
    registration = setup[3]
    inputs = RegisteredNodeInputs(OWNER, WORKSPACE, NODE, ((registration.source_alias, registration.source_alias, ".tar"),))
    return setup, result.context, registration, inputs


def test_reader21_reads_same_connection_without_authority(tmp_path):
    setup, context, registration, inputs = _fixture(tmp_path)
    value = setup[0]
    try:
        with value.workflows.transaction() as connection:
            before = connection.total_changes
            result = read_reader21_aggregate(connection, repository=value.workflows,
                owner_id=OWNER, workspace_id=WORKSPACE, workflow_id=WORKFLOW,
                registration=registration, node_inputs=inputs)
            assert result.context_records[0].context == context
            assert result.footprint_keys == ((STEP, 1),)
            assert result.root_settlement == "reserved"
            assert result.execution_authorized is False
            assert result.terminal_receipt_authenticated is False
            assert result.zero_settlement_verified is False
            assert connection.total_changes == before
            assert connection.in_transaction
    finally:
        value.runtime.close_all()


def test_reader21_refuses_marker_without_leaf(tmp_path):
    setup = _prepared(tmp_path, leaf=False)
    value = setup[0]
    try:
        with value.workflows.transaction() as connection:
            connection.execute("UPDATE workflow_schema_meta SET minimum_reader_version=21 WHERE singleton=1")
            with pytest.raises(WorkflowFixedTestReader21Error):
                read_reader21_aggregate(connection, repository=value.workflows,
                    owner_id=OWNER, workspace_id=WORKSPACE, workflow_id=WORKFLOW,
                    registration=setup[3], node_inputs=RegisteredNodeInputs(OWNER, WORKSPACE, NODE, (("source", "source", ".tar"),)))
    finally:
        value.runtime.close_all()


@pytest.mark.parametrize("mutation", ["workspace", "unknown-root", "partial-context", "terminal-step", "terminal-proof"])
def test_reader21_rejects_scope_or_partial_terminal_closure(tmp_path, mutation):
    setup, _context, registration, inputs = _fixture(tmp_path)
    value = setup[0]
    try:
        with value.workflows.transaction() as connection:
            if mutation == "workspace":
                # The identity columns are composite-FK protected.  Corrupt
                # the persisted qualification binding instead so the reader
                # observes a scope/identity drift without making the caller
                # transaction fail before the read-only seam is exercised.
                connection.execute(
                    "UPDATE workflow_fixed_test_contexts SET qualification_digest=?",
                    ("f" * 64,),
                )
            elif mutation == "unknown-root":
                connection.execute("UPDATE workflow_dag_root_reservations SET settlement='unknown'")
            elif mutation == "partial-context":
                connection.execute("DELETE FROM workflow_fixed_test_contexts")
            elif mutation == "terminal-step":
                connection.execute("UPDATE workflow_steps SET state='succeeded' WHERE workflow_id=?", (WORKFLOW,))
            else:
                connection.execute("PRAGMA ignore_check_constraints=ON")
                connection.execute("UPDATE workflow_fixed_test_contexts SET terminal_proof_snapshot=X'01', terminal_proof_digest=?", ('f' * 64,))
            before = connection.total_changes
            with pytest.raises(WorkflowFixedTestReader21Error):
                read_reader21_aggregate(connection, repository=value.workflows,
                    owner_id=OWNER, workspace_id=WORKSPACE, workflow_id=WORKFLOW,
                    registration=registration, node_inputs=inputs)
            assert connection.total_changes == before
            assert connection.in_transaction
    finally:
        value.runtime.close_all()


@pytest.mark.parametrize("mutation", [
    "unknown-dispatch", "settled-child", "released-capability", "isolated-lease",
    "binding-memory", "dispatch-target", "definition-digest",
])
def test_reader21_rejects_admission_association_drift(tmp_path, mutation):
    setup, _context, registration, inputs = _fixture(tmp_path)
    value = setup[0]
    try:
        with value.workflows.transaction() as connection:
            if mutation == "unknown-dispatch":
                connection.execute("UPDATE workflow_dispatches SET stage='unknown' WHERE workflow_id=?", (WORKFLOW,))
            elif mutation == "settled-child":
                connection.execute("UPDATE workflow_budget_reservations SET settlement='settled',charged_tokens=0,charged_requests=0 WHERE workflow_id=?", (WORKFLOW,))
            elif mutation == "released-capability":
                connection.execute("UPDATE capability_reservations SET state='released',release_evidence_digest=? WHERE workflow_id=?", ('a' * 64, WORKFLOW))
            elif mutation == "isolated-lease":
                connection.execute("UPDATE workflow_dag_writer_leases SET state='isolated' WHERE workflow_id=?", (WORKFLOW,))
            elif mutation == "binding-memory":
                connection.execute("UPDATE capability_step_bindings SET memory_bytes=memory_bytes+1 WHERE workflow_id=?", (WORKFLOW,))
            elif mutation == "dispatch-target":
                connection.execute("UPDATE workflow_dispatches SET target_key='node-other' WHERE workflow_id=?", (WORKFLOW,))
            else:
                connection.execute("UPDATE workflow_runs SET definition_digest=? WHERE workflow_id=?", ('f' * 64, WORKFLOW))
            with pytest.raises(WorkflowFixedTestReader21Error):
                read_reader21_aggregate(connection, repository=value.workflows,
                    owner_id=OWNER, workspace_id=WORKSPACE, workflow_id=WORKFLOW,
                    registration=registration, node_inputs=inputs)
            assert connection.in_transaction
    finally:
        value.runtime.close_all()


def test_reader21_rejects_node_input_alias_and_suffix_drift(tmp_path):
    setup, _context, registration, inputs = _fixture(tmp_path)
    value = setup[0]
    try:
        with value.workflows.transaction() as connection:
            for mutated in (
                replace(inputs, aliases=((registration.source_alias, "other", ".tar"),)),
                replace(inputs, aliases=((registration.source_alias, registration.source_alias, ".zip"),)),
            ):
                with pytest.raises(WorkflowFixedTestReader21Error):
                    read_reader21_aggregate(connection, repository=value.workflows,
                        owner_id=OWNER, workspace_id=WORKSPACE, workflow_id=WORKFLOW,
                        registration=registration, node_inputs=mutated)
            assert connection.in_transaction
    finally:
        value.runtime.close_all()


def test_reader21_rejects_extra_or_malformed_registered_input_aliases(tmp_path):
    setup, _context, registration, inputs = _fixture(tmp_path)
    value = setup[0]
    malformed = object.__new__(RegisteredNodeInputs)
    object.__setattr__(malformed, "owner_id", OWNER)
    object.__setattr__(malformed, "workspace_id", WORKSPACE)
    object.__setattr__(malformed, "node_id", NODE)
    object.__setattr__(malformed, "aliases", ((registration.source_alias, registration.source_alias),))
    try:
        with value.workflows.transaction() as connection:
            extra_alias = replace(inputs, aliases=inputs.aliases + (("other", "other", ".txt"),))
            for supplied in (extra_alias, malformed):
                with pytest.raises(WorkflowFixedTestReader21Error):
                    read_reader21_aggregate(connection, repository=value.workflows,
                        owner_id=OWNER, workspace_id=WORKSPACE, workflow_id=WORKFLOW,
                        registration=registration, node_inputs=supplied)
            assert connection.in_transaction
    finally:
        value.runtime.close_all()


@pytest.mark.parametrize("mutation", ["running-step", "revision-drift", "fixed-command"])
def test_reader21_rejects_post_admission_or_execution_state(tmp_path, mutation):
    setup, context, registration, inputs = _fixture(tmp_path)
    value = setup[0]
    try:
        with value.workflows.transaction() as connection:
            if mutation == "running-step":
                connection.execute("UPDATE workflow_steps SET state='running' WHERE workflow_id=?", (WORKFLOW,))
            elif mutation == "revision-drift":
                connection.execute("UPDATE workflow_runs SET revision=revision+1 WHERE workflow_id=?", (WORKFLOW,))
            else:
                command_id = "workflow-test-" + context.dispatch_token
                connection.execute(
                    "INSERT INTO platform_commands(command_id,owner_id,target_node,action,resource_id,arguments,retry_class,expires_at,args_hash,status,created_at,updated_at,idempotency_key) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (command_id, OWNER, NODE, "tool.workflow.test", WORKSPACE, "{}", "manual_only", 200,
                     "f" * 64, "queued", 1, 1, context.dispatch_token),
                )
            with pytest.raises(WorkflowFixedTestReader21Error):
                read_reader21_aggregate(connection, repository=value.workflows,
                    owner_id=OWNER, workspace_id=WORKSPACE, workflow_id=WORKFLOW,
                    registration=registration, node_inputs=inputs)
            assert connection.in_transaction
    finally:
        value.runtime.close_all()


def test_reader21_rejects_unbound_connection_without_reopening(tmp_path):
    setup, _context, registration, inputs = _fixture(tmp_path)
    value = setup[0]
    connection = sqlite3.connect(value.workflows.db_path)
    try:
        with pytest.raises(WorkflowFixedTestReader21Error, match="transaction_invalid"):
            read_reader21_aggregate(connection, repository=value.workflows,
                owner_id=OWNER, workspace_id=WORKSPACE, workflow_id=WORKFLOW,
                registration=registration, node_inputs=inputs)
    finally:
        connection.close()
        value.runtime.close_all()
