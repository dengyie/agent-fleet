"""Actual first-dispatch persistence on the original Workflow writer.

Preparation/receive and migration use original APIs. Qualification is a trusted
fixture pin; no production registration, Node execution or Linux gate opens.
"""
from __future__ import annotations

import sqlite3
from dataclasses import FrozenInstanceError, replace

import pytest
from test_workflow_dag_fixed_test_integration import OWNER, STEP, WORKFLOW, WORKSPACE
from test_workflow_fixed_test_atomic_admission import _prepared, _service, _snapshot

from fleet_core.control import generate_ed25519_keypair
from fleet_core.platform_command import PlatformCommand, args_hash, verify_command
from fleet_core.remote_workflow_test import REMOTE_TEST_ACTION
from fleet_core.workflow.dag_fixed_test_codec import DagFixedTestRequest
from hub.infrastructure.command_repository import CommandRepositoryError
from hub.infrastructure.workflow_fixed_test_dispatch_reader import (
    read_fixed_test_dispatch_in_writer,
)
from hub.infrastructure.workflow_fixed_test_dispatch_writer import (
    WorkflowFixedTestDispatchWriter,
    WorkflowFixedTestDispatchWriterError,
)


def _fixture(tmp_path):
    setup = _prepared(tmp_path, leaf=False)
    value = setup[0]
    assert value.workflows.migrate_workflow_fixed_test(enabled=True,
        artifact_root=value.artifacts.root, backup_root=tmp_path / "writer-reader21-backup")
    private, public = generate_ed25519_keypair()
    admission = _service(setup)
    writer = WorkflowFixedTestDispatchWriter(admission, value.commands,
        signing_key=private, enabled=True)
    return setup, writer, private, public


def _dispatch(setup, writer, connection, **changes):
    value, facts, claim, *_ = setup
    arguments = {"step_key": STEP, "generation": 1,
        "expected_revision": facts.scope.workflow_revision, "now": value.clock()}
    arguments.update(changes)
    return writer.dispatch_in_writer(connection, claim, **arguments)


def test_actual_signed_command_outbox_and_binding_are_atomic_without_runtime_claim(tmp_path):
    setup, writer, _private, public = _fixture(tmp_path)
    value, facts, _claim, registration, *_ = setup
    original_guard = value.commands.capability_guard
    try:
        with value.workflows.transaction() as connection:
            result = _dispatch(setup, writer, connection)
            assert result.execution_authorized is False and result.occupancy_retained is True
            assert result.binding.kind == "external" and result.binding.run_id is None
            observed = read_fixed_test_dispatch_in_writer(connection, repository=value.workflows,
                owner_id=OWNER, workspace_id=WORKSPACE, workflow_id=WORKFLOW, step_key=STEP,
                generation=1, registration=registration, command_public_key=public)
            assert observed.binding == result.binding
            assert observed.command_status == "queued" and observed.outbox_state == "pending"
            command = dict(connection.execute("SELECT * FROM platform_commands WHERE command_id=?",
                (result.binding.execution_id,)).fetchone())
            import json
            command["arguments"] = json.loads(command["arguments"])
            assert verify_command(command, public)
            assert command["idempotency_key"] == result.context.dispatch_token
            assert connection.execute("SELECT count(*) FROM platform_command_outbox WHERE command_id=?",
                (result.binding.execution_id,)).fetchone()[0] == 1
            assert connection.execute("SELECT state FROM workflow_steps WHERE workflow_id=?",
                (WORKFLOW,)).fetchone()[0] == "dispatching"
            assert result.workflow_revision == facts.scope.workflow_revision + 2
            assert result.context.admission_revision == facts.scope.workflow_revision + 1
            assert connection.execute("SELECT count(*) FROM runs").fetchone()[0] == 0
            assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
            assert value.commands.capability_guard is original_guard
            with pytest.raises(FrozenInstanceError):
                result.execution_authorized = True
        # The persisted schema-2 command remains denied by the original Node
        # lease path. First dispatch does not turn queue persistence into run
        # authority, even with the compatibility guard removed.
        value.commands.capability_guard = None
        assert value.commands.claim_for_node(result.context.node_id, "fixed-test-node", owner_id=OWNER) == []
        request = DagFixedTestRequest.from_context(result.context)
        bare = PlatformCommand.create(command_id=request.command_id, owner_id=OWNER,
            target_node=result.context.node_id, resource_id=WORKSPACE, action=REMOTE_TEST_ACTION,
            retry_class="manual_only", expires_at=value.clock() + 20, arguments=request.payload())
        with (value.workflows.transaction() as connection,
                pytest.raises(CommandRepositoryError, match="^capability_unavailable$")):
            value.commands.enqueue(bare, idempotency_key=None,
                require_signature=True, prepare=lambda _conn, command: command.signed(_private),
                connection=connection)
    finally:
        value.runtime.close_all()


@pytest.mark.parametrize(("mutation", "expected_code"), [
    ("action", "fixed_test_authority_scope_invalid"),
    ("command_id", "fixed_test_authority_scope_invalid"),
    ("expiry", "fixed_test_authority_scope_invalid"),
    ("grant", "fixed_test_authority_scope_invalid"),
    ("request", "fixed_test_authority_scope_invalid"),
    ("capability", "dag_fixed_test_dispatch_capability_conflict"),
    ("source_receipt", "input_receipt_required"),
])
def test_preparation_drift_rolls_back_admission_command_and_outbox(
        tmp_path, monkeypatch, mutation, expected_code):
    setup, writer, _private, _public = _fixture(tmp_path)
    value = setup[0]
    original_enqueue = value.commands.enqueue

    def forged_enqueue(command, **kwargs):
        prepare = kwargs["prepare"]

        def mutate(connection, pending):
            if mutation == "source_receipt":
                connection.execute("UPDATE platform_commands SET result='{}' WHERE action='artifact.receive'")
            signed = prepare(connection, pending)
            if mutation == "source_receipt":
                return signed
            if mutation == "action":
                return replace(signed, action="tool.workspace.read", signature=None).signed(writer.signing_key)
            if mutation == "command_id":
                return replace(signed, command_id="forged-command", signature=None).signed(writer.signing_key)
            if mutation == "expiry":
                return replace(signed, expires_at=signed.expires_at - 1, signature=None).signed(writer.signing_key)
            if mutation == "grant":
                return replace(signed, grant_id="forged-grant", signature=None).signed(writer.signing_key)
            if mutation == "request":
                arguments = dict(signed.arguments)
                arguments["workflow_id"] = "forged-workflow"
                return replace(signed, arguments=arguments, args_digest=args_hash(arguments),
                    signature=None).signed(writer.signing_key)
            arguments = dict(signed.arguments)
            arguments["_fleet_capability"] = {"schema_version": 1, "capability_id": "other"}
            return replace(signed, arguments=arguments, args_digest=args_hash(arguments),
                signature=None).signed(writer.signing_key)

        kwargs["prepare"] = mutate
        return original_enqueue(command, **kwargs)

    monkeypatch.setattr(value.commands, "enqueue", forged_enqueue)
    try:
        with value.workflows.transaction() as connection:
            connection.execute("UPDATE workflow_runs SET reason_code='caller-prior-write' WHERE workflow_id=?", (WORKFLOW,))
            before = _snapshot(connection)
            with pytest.raises(WorkflowFixedTestDispatchWriterError, match=f"^{expected_code}$"):
                _dispatch(setup, writer, connection)
            assert connection.in_transaction and _snapshot(connection) == before
    finally:
        value.runtime.close_all()


def test_scoped_enqueue_rejects_bad_scalar_and_signature_requirement(tmp_path):
    setup, writer, private, _public = _fixture(tmp_path)
    value = setup[0]
    try:
        with value.workflows.transaction() as connection:
            admitted = writer.admission.admit(setup[2], step_key=STEP, generation=1,
                expected_revision=setup[1].scope.workflow_revision, now=value.clock(), connection=connection)
            request = DagFixedTestRequest.from_context(admitted.context)
            pending = PlatformCommand.create(command_id=request.command_id, owner_id=OWNER,
                target_node=admitted.context.node_id, resource_id=WORKSPACE, action=REMOTE_TEST_ACTION,
                retry_class="manual_only", expires_at=value.clock() + 20, arguments=request.payload())
            with pytest.raises(CommandRepositoryError, match="^fixed_test_authority_scope_invalid$"):
                value.commands.enqueue(pending, idempotency_key=request.dispatch_token,
                    require_signature=False, prepare=lambda _conn, item: item.signed(private),
                    fixed_test_authority_guard=lambda *_args: None, connection=connection)
            malformed = dict(request.payload())
            malformed["schema_version"] = 2.0
            invalid = replace(pending, arguments=malformed, args_digest=args_hash(malformed))
            with pytest.raises(CommandRepositoryError, match="^fixed_test_authority_scope_invalid$"):
                value.commands.enqueue(invalid, idempotency_key=request.dispatch_token,
                    require_signature=True, prepare=lambda _conn, item: item.signed(private),
                    fixed_test_authority_guard=lambda *_args: None, connection=connection)
    finally:
        value.runtime.close_all()


@pytest.mark.parametrize("mutation", ["action", "schema", "idempotency", "run", "grant", "standalone", "guard"])
def test_scoped_enqueue_is_confined_to_schema2_original_connection(tmp_path, mutation):
    setup, _writer, private, _public = _fixture(tmp_path)
    value = setup[0]
    guard = lambda *_args: None
    try:
        with value.workflows.transaction() as connection:
            admitted = _writer.admission.admit(setup[2], step_key=STEP, generation=1,
                expected_revision=setup[1].scope.workflow_revision, now=value.clock(), connection=connection)
            request = DagFixedTestRequest.from_context(admitted.context)
            pending = PlatformCommand.create(command_id=request.command_id, owner_id=OWNER,
                target_node=admitted.context.node_id, resource_id=WORKSPACE, action=REMOTE_TEST_ACTION,
                retry_class="manual_only", expires_at=value.clock() + 20, arguments=request.payload())
            options = {"idempotency_key": request.dispatch_token, "require_signature": True,
                "prepare": lambda _conn, item: item.signed(private),
                "fixed_test_authority_guard": guard, "connection": connection}
            if mutation == "action":
                pending = replace(pending, action="tool.workspace.read")
            elif mutation == "schema":
                arguments = dict(pending.arguments)
                arguments["schema_version"] = True
                pending = replace(pending, arguments=arguments, args_digest=args_hash(arguments))
            elif mutation == "idempotency":
                options["idempotency_key"] = "0" * 64
            elif mutation == "run":
                pending = replace(pending, run_id="workflow-run")
            elif mutation == "grant":
                pending = replace(pending, grant_id="grant")
            elif mutation == "standalone":
                options["connection"] = None
            else:
                options["fixed_test_authority_guard"] = object()
            with pytest.raises(CommandRepositoryError, match="^fixed_test_authority_scope_invalid$"):
                value.commands.enqueue(pending, **options)
    finally:
        value.runtime.close_all()


def test_writer_gate_and_foreign_database_connection_fail_without_writes(tmp_path):
    setup, writer, _private, _public = _fixture(tmp_path)
    value = setup[0]
    try:
        disabled = type(writer)(writer.admission, writer.commands, signing_key=writer.signing_key)
        with value.workflows.transaction() as connection:
            before = _snapshot(connection)
            with pytest.raises(WorkflowFixedTestDispatchWriterError, match="^dag_fixed_test_dispatch_disabled$"):
                _dispatch(setup, disabled, connection)
            assert _snapshot(connection) == before
        foreign = sqlite3.connect(tmp_path / "different-writer.db")
        foreign.row_factory = sqlite3.Row
        foreign.execute("PRAGMA foreign_keys=ON")
        foreign.execute("BEGIN IMMEDIATE")
        before = _snapshot(foreign)
        with pytest.raises(WorkflowFixedTestDispatchWriterError, match="^dag_fixed_test_dispatch_transaction_invalid$"):
            _dispatch(setup, writer, foreign)
        assert foreign.in_transaction and _snapshot(foreign) == before
        foreign.rollback()
        foreign.close()
    finally:
        value.runtime.close_all()


def test_no_second_connection_and_replay_keeps_bound_occupancy(tmp_path, monkeypatch):
    setup, writer, _private, _public = _fixture(tmp_path)
    value = setup[0]
    original_revision = setup[1].scope.workflow_revision
    try:
        transaction = value.workflows.transaction
        monkeypatch.setattr(value.workflows, "transaction", lambda **_kwargs: pytest.fail("second workflow connection"))
        monkeypatch.setattr(value.commands, "_connect", lambda: pytest.fail("second command connection"))
        with transaction() as connection:
            first = _dispatch(setup, writer, connection)
        with transaction() as connection:
            before = _snapshot(connection)
            with pytest.raises(WorkflowFixedTestDispatchWriterError):
                _dispatch(setup, writer, connection, expected_revision=first.workflow_revision)
            assert _snapshot(connection) == before
            assert connection.execute("SELECT count(*) FROM platform_commands WHERE action=?",
                (REMOTE_TEST_ACTION,)).fetchone()[0] == 1
            assert connection.execute("SELECT stage FROM workflow_dispatches WHERE workflow_id=?",
                (WORKFLOW,)).fetchone()[0] == "bound"
        assert first.workflow_revision == original_revision + 2
    finally:
        value.runtime.close_all()


def test_scoped_writer_works_with_generic_guard_absent_and_never_grants_node_lease(tmp_path):
    setup, writer, _private, _public = _fixture(tmp_path)
    value = setup[0]
    value.commands.capability_guard = None
    try:
        with value.workflows.transaction() as connection:
            result = _dispatch(setup, writer, connection)
            assert value.commands.capability_guard is None
        assert value.commands.claim_for_node(result.context.node_id, "node-worker", owner_id=OWNER) == []
        with value.workflows.transaction() as connection:
            assert connection.execute("SELECT status FROM platform_commands WHERE command_id=?",
                (result.command_id,)).fetchone()[0] == "queued"
            assert connection.execute("SELECT state FROM capability_reservations WHERE workflow_id=?",
                (WORKFLOW,)).fetchone()[0] == "held"
    finally:
        value.runtime.close_all()


def test_scoped_enqueue_rejects_existing_idempotency_row_before_replay_return(tmp_path):
    setup, writer, private, _public = _fixture(tmp_path)
    value = setup[0]
    try:
        with value.workflows.transaction() as connection:
            result = _dispatch(setup, writer, connection)
        request = DagFixedTestRequest.from_context(result.context)
        pending = PlatformCommand.create(command_id=request.command_id, owner_id=OWNER,
            target_node=result.context.node_id, resource_id=WORKSPACE, action=REMOTE_TEST_ACTION,
            retry_class="manual_only", expires_at=value.clock() + 20,
            arguments=request.payload())
        with (value.workflows.transaction() as connection,
                pytest.raises(CommandRepositoryError, match="^fixed_test_dispatch_replay_conflict$")):
            value.commands.enqueue(pending, idempotency_key=request.dispatch_token,
                require_signature=True, prepare=lambda _conn, item: item.signed(private),
                fixed_test_authority_guard=lambda *_args: None, connection=connection)
    finally:
        value.runtime.close_all()


def test_frozen_result_dto_rejects_authority_and_identity_forgery(tmp_path):
    setup, writer, _private, _public = _fixture(tmp_path)
    value = setup[0]
    try:
        with value.workflows.transaction() as connection:
            result = _dispatch(setup, writer, connection)
        with pytest.raises(WorkflowFixedTestDispatchWriterError, match="^dag_fixed_test_dispatch_result_invalid$"):
            replace(result, execution_authorized=True)
        with pytest.raises(WorkflowFixedTestDispatchWriterError, match="^dag_fixed_test_dispatch_result_invalid$"):
            replace(result, workflow_revision=result.workflow_revision + 1)
        with pytest.raises(WorkflowFixedTestDispatchWriterError, match="^dag_fixed_test_dispatch_result_invalid$"):
            replace(result, command_id="different-command")
    finally:
        value.runtime.close_all()


@pytest.mark.parametrize("mutation", ["row", "text", "temp", "attach", "query-only", "no-transaction", "closed"])
def test_writer_namespace_factory_and_transaction_guards_preserve_caller(tmp_path, mutation):
    setup, writer, _private, _public = _fixture(tmp_path)
    value = setup[0]
    try:
        if mutation == "closed":
            closed = sqlite3.connect(value.workflows.db_path)
            closed.close()
            with pytest.raises(WorkflowFixedTestDispatchWriterError, match="^dag_fixed_test_dispatch_transaction_invalid$"):
                _dispatch(setup, writer, closed)
            return
        with value.workflows.transaction() as connection:
            before = _snapshot(connection)
            if mutation == "row":
                connection.row_factory = None
            elif mutation == "text":
                connection.text_factory = bytes
            elif mutation == "temp":
                connection.execute("CREATE TEMP TABLE workflow_authority_shadow(value)")
            elif mutation == "attach":
                connection.execute("ATTACH DATABASE ':memory:' AS foreign_authority")
            elif mutation == "query-only":
                connection.execute("PRAGMA query_only=ON")
            elif mutation == "no-transaction":
                connection.rollback()
            with pytest.raises(WorkflowFixedTestDispatchWriterError, match="^dag_fixed_test_dispatch_transaction_invalid$"):
                _dispatch(setup, writer, connection)
            connection.row_factory, connection.text_factory = sqlite3.Row, str
            connection.execute("PRAGMA query_only=OFF")
            assert _snapshot(connection) == before
    finally:
        value.runtime.close_all()


@pytest.mark.parametrize("field,table", [
    ("revision", "workflow_runs"),
    ("event_sequence", "workflow_runs"),
    (None, "workflow_events"),
])
def test_second_revision_or_bound_event_failure_rolls_back_whole_first_dispatch(tmp_path, monkeypatch, field, table):
    setup, writer, _private, _public = _fixture(tmp_path)
    value = setup[0]
    try:
        with value.workflows.transaction() as connection:
            connection.execute("UPDATE workflow_runs SET reason_code='caller-prior-write' WHERE workflow_id=?", (WORKFLOW,))
            before = _snapshot(connection)
            matches = 0
            original_enqueue = value.commands.enqueue

            def deny(action, name, column, _database, _trigger):
                nonlocal matches
                if (action == sqlite3.SQLITE_INSERT and table == "workflow_events" and name == table
                        or action == sqlite3.SQLITE_UPDATE and name == table
                        and (field is None or column == field)):
                    matches += 1
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK

            def enqueue_then_deny(command, **kwargs):
                result = original_enqueue(command, **kwargs)
                # Changing authorizer clears SQLite's prepared-statement
                # cache, so this denies bookkeeping after both real inserts.
                connection.set_authorizer(deny)
                return result

            monkeypatch.setattr(value.commands, "enqueue", enqueue_then_deny)
            try:
                with pytest.raises(WorkflowFixedTestDispatchWriterError):
                    _dispatch(setup, writer, connection)
            finally:
                connection.set_authorizer(None)
            assert matches == 1
            assert connection.in_transaction and _snapshot(connection) == before
            assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        value.runtime.close_all()


def test_caller_can_rollback_all_successful_dispatch_facts(tmp_path):
    setup, writer, _private, _public = _fixture(tmp_path)
    value = setup[0]
    try:
        with value.workflows.transaction() as connection:
            before = _snapshot(connection)
            _dispatch(setup, writer, connection)
            assert connection.in_transaction
            connection.rollback()
            connection.execute("BEGIN IMMEDIATE")
            assert _snapshot(connection) == before
    finally:
        value.runtime.close_all()


@pytest.mark.parametrize("operation,table,column", [
    (sqlite3.SQLITE_INSERT, "workflow_dispatches", None),
    (sqlite3.SQLITE_INSERT, "workflow_budget_reservations", None),
    (sqlite3.SQLITE_INSERT, "capability_reservations", None),
    (sqlite3.SQLITE_INSERT, "capability_step_bindings", None),
    (sqlite3.SQLITE_INSERT, "workflow_dag_root_reservations", None),
    (sqlite3.SQLITE_INSERT, "workflow_dag_writer_leases", None),
    (sqlite3.SQLITE_INSERT, "workflow_fixed_test_contexts", None),
    (sqlite3.SQLITE_UPDATE, "workflow_steps", "state"),
    (sqlite3.SQLITE_UPDATE, "workflow_runs", "revision"),
    (sqlite3.SQLITE_UPDATE, "workflow_runs", "event_sequence"),
    (sqlite3.SQLITE_INSERT, "workflow_events", None),
    (sqlite3.SQLITE_INSERT, "workflow_coordinator_owners", None),
    (sqlite3.SQLITE_INSERT, "platform_commands", None),
    (sqlite3.SQLITE_INSERT, "platform_command_outbox", None),
    (sqlite3.SQLITE_UPDATE, "workflow_dispatches", "stage"),
    (sqlite3.SQLITE_UPDATE, "workflow_dispatches", "binding_kind"),
    (sqlite3.SQLITE_UPDATE, "workflow_dispatches", "binding_id"),
    (sqlite3.SQLITE_UPDATE, "workflow_dispatches", "binding_run_id"),
])
def test_every_write_failure_rolls_back_operation_and_preserves_caller_prior_write(
        tmp_path, operation, table, column):
    setup, writer, _private, _public = _fixture(tmp_path)
    value = setup[0]
    try:
        with value.workflows.transaction() as connection:
            connection.execute("UPDATE workflow_runs SET reason_code='caller-prior-write' WHERE workflow_id=?", (WORKFLOW,))
            before = _snapshot(connection)
            rejected = []

            def deny(action, name, field, _database, _trigger):
                if action == operation and name == table and (column is None or field == column):
                    rejected.append((action, name, field))
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK

            connection.set_authorizer(deny)
            try:
                with pytest.raises(WorkflowFixedTestDispatchWriterError):
                    _dispatch(setup, writer, connection)
            finally:
                connection.set_authorizer(None)
            assert rejected, (table, column)
            assert connection.in_transaction and _snapshot(connection) == before
            assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        value.runtime.close_all()
