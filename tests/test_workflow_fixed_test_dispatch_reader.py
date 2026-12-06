"""Read-only recovery facts for the original schema-2 fixed-test dispatch.

Migration, admission and signed Command/outbox enqueue use the original APIs.
The bound dispatch is an explicit fixture seam; no Node provider, delivery,
terminal receipt, Run or production execution gate is installed.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import FrozenInstanceError, replace

import pytest
from test_workflow_fixed_test_atomic_admission import _admit, _prepared, _service

from fleet_core.capability_execution import (
    CAPABILITY_ARGUMENT,
    CapabilityExecutionContext,
)
from fleet_core.control import generate_ed25519_keypair
from fleet_core.platform_command import PlatformCommand, args_hash, sign_command
from fleet_core.remote_workflow_test import remote_test_command_id
from fleet_core.workflow.dag_fixed_test_codec import DagFixedTestRequest
from hub.domain.workflow_execution import ExecutionBinding
from hub.infrastructure.workflow_fixed_test_dispatch_reader import (
    WorkflowFixedTestDispatchReaderError,
    read_fixed_test_dispatch_in_writer,
)
from hub.infrastructure.workflow_repository import WorkflowRepository


def _fixture(tmp_path, monkeypatch):
    setup = _prepared(tmp_path, leaf=False)
    value = setup[0]
    assert value.workflows.migrate_workflow_fixed_test(enabled=True,
        artifact_root=value.artifacts.root, backup_root=tmp_path / "dispatch-reader21-backup")
    admission = _admit(_service(setup), setup)
    context = admission.context
    request = DagFixedTestRequest.from_context(context)
    private, public = generate_ed25519_keypair()
    capability = CapabilityExecutionContext("coding.test", "fixed-tests", admission.selection.binding)
    pending = PlatformCommand.create(command_id=request.command_id, owner_id=context.owner_id,
        target_node=context.node_id, resource_id=context.workspace_id, action="tool.workflow.test",
        retry_class="manual_only", expires_at=value.clock() + 30, arguments=request.payload())

    def prepare(_connection, command):
        arguments = {**command.arguments, CAPABILITY_ARGUMENT: json.loads(capability.snapshot)}
        return replace(command, arguments=arguments, args_digest=args_hash(arguments)).signed(private)

    def guard(_connection, command, _now):
        assert CapabilityExecutionContext.from_command(command) == capability

    monkeypatch.setattr(value.commands, "capability_guard", guard)
    with value.workflows.transaction() as connection:
        value.commands.enqueue(pending, idempotency_key=request.dispatch_token,
            require_signature=True, prepare=prepare, connection=connection)
        # This candidate reader exposes a future dispatch adapter seam. It
        # does not install that adapter or claim a production bound execution.
        connection.execute("UPDATE workflow_dispatches SET stage='bound',binding_kind='external',"
            "binding_id=?,binding_run_id=NULL WHERE token=?", (request.command_id, request.dispatch_token))
    return value, context, setup[3], private, public


def _id(context):
    return remote_test_command_id(context.dispatch_token)


def _read(value, context, registration, private, public, connection, **scope):
    arguments = {"repository": value.workflows, "owner_id": context.owner_id,
        "workspace_id": context.workspace_id, "workflow_id": context.workflow_id,
        "step_key": context.step_key, "generation": context.generation,
        "registration": registration, "command_public_key": public}
    arguments.update(scope)
    return read_fixed_test_dispatch_in_writer(connection, **arguments)


def _drop_command(connection, context):
    connection.execute("DELETE FROM platform_command_outbox WHERE command_id=?", (_id(context),))
    connection.execute("DELETE FROM platform_commands WHERE command_id=?", (_id(context),))


def test_matching_bound_command_returns_immutable_binding_without_writes(tmp_path, monkeypatch):
    value, context, registration, private, public = _fixture(tmp_path, monkeypatch)
    try:
        with value.workflows.transaction() as connection:
            before = connection.total_changes
            trace = []
            connection.set_trace_callback(trace.append)
            result = _read(value, context, registration, private, public, connection)
            connection.set_trace_callback(None)
            assert result.binding == ExecutionBinding(context.owner_id, context.workspace_id,
                context.node_id, context.dispatch_token, context.resolved_digest, "external", _id(context), None)
            assert result.lookup_state == "present"
            assert result.command_status == "queued" and result.outbox_state == "pending"
            assert result.create_allowed is False and result.occupancy_retained is True
            assert connection.total_changes == before and connection.in_transaction
            assert all(sql.lstrip().upper().startswith(("SELECT", "PRAGMA")) for sql in trace)
            with pytest.raises(FrozenInstanceError):
                result.create_allowed = True
    finally:
        value.runtime.close_all()


@pytest.mark.parametrize("stage", ["intent", "sending", "unknown", "bound"])
def test_missing_command_is_unknown_and_retains_original_occupancy(tmp_path, monkeypatch, stage):
    value, context, registration, private, public = _fixture(tmp_path, monkeypatch)
    try:
        with value.workflows.transaction() as connection:
            _drop_command(connection, context)
            if stage != "bound":
                connection.execute("UPDATE workflow_dispatches SET stage=?,binding_kind=NULL,binding_id=NULL "
                    "WHERE token=?", (stage, context.dispatch_token))
            before = connection.total_changes
            result = _read(value, context, registration, private, public, connection)
            assert result.binding is None and result.lookup_state == "unknown"
            assert result.reason_code == "workflow_fixed_test_command_unavailable"
            assert result.command_id == _id(context) and result.dispatch_token == context.dispatch_token
            assert result.create_allowed is False and result.occupancy_retained is True
            assert connection.total_changes == before
            assert connection.execute("SELECT state FROM capability_reservations WHERE workflow_id=?",
                (context.workflow_id,)).fetchone()[0] == "held"
            assert connection.execute("SELECT state FROM workflow_dag_writer_leases WHERE workflow_id=?",
                (context.workflow_id,)).fetchone()[0] == "held"
    finally:
        value.runtime.close_all()


@pytest.mark.parametrize("field,value", [("owner_id", "wrong"), ("workspace_id", "wrong"),
    ("workflow_id", "wrong"), ("step_key", "wrong"), ("generation", 2), ("generation", True)])
def test_cross_scope_lookup_is_rejected(tmp_path, monkeypatch, field, value):
    platform, context, registration, private, public = _fixture(tmp_path, monkeypatch)
    try:
        with platform.workflows.transaction() as connection, pytest.raises(WorkflowFixedTestDispatchReaderError):
            _read(platform, context, registration, private, public, connection, **{field: value})
    finally:
        platform.runtime.close_all()


@pytest.mark.parametrize("mutation", ["token", "payload_hash", "target_key", "stage",
    "binding_kind", "binding_id", "binding_run_id"])
def test_dispatch_identity_conflict_fails_closed(tmp_path, monkeypatch, mutation):
    value, context, registration, private, public = _fixture(tmp_path, monkeypatch)
    try:
        with value.workflows.transaction() as connection:
            if mutation == "token":
                changed = replace(context, dispatch_token="0" * 64)
                connection.execute("UPDATE workflow_fixed_test_contexts SET context_snapshot=?,context_digest=? "
                    "WHERE dispatch_token=?", (changed.canonical_bytes, changed.context_digest, context.dispatch_token))
            elif mutation == "binding_run_id":
                # Defer only this fixture's invalid FK; restore it before the
                # caller transaction commits, so the reader sees the conflict.
                connection.execute("PRAGMA defer_foreign_keys=ON")
                connection.execute("UPDATE workflow_dispatches SET binding_run_id='wrong-run' WHERE token=?",
                    (context.dispatch_token,))
            else:
                replacement = {"payload_hash": "0" * 64, "target_key": "other-node", "stage": "sending",
                    "binding_kind": "run", "binding_id": "wrong-command"}[mutation]
                connection.execute(f"UPDATE workflow_dispatches SET {mutation}=? WHERE token=?",
                    (replacement, context.dispatch_token))
            with pytest.raises(WorkflowFixedTestDispatchReaderError):
                _read(value, context, registration, private, public, connection)
            if mutation == "binding_run_id":
                connection.execute("UPDATE workflow_dispatches SET binding_run_id=NULL WHERE token=?",
                    (context.dispatch_token,))
    finally:
        value.runtime.close_all()


@pytest.mark.parametrize("mutation", ["registration", "resolved_digest", "definition_digest", "contract",
    "source", "context_digest", "binding_snapshot", "workflow_terminal", "step_terminal", "parent"])
def test_registration_resolved_context_and_binding_are_exact(tmp_path, monkeypatch, mutation):
    value, context, registration, private, public = _fixture(tmp_path, monkeypatch)
    try:
        with value.workflows.transaction() as connection:
            if mutation == "registration":
                registration = replace(registration, definition_digest="0" * 64)
            elif mutation == "resolved_digest":
                connection.execute("UPDATE workflow_steps SET resolved_digest=? WHERE workflow_id=?",
                    ("0" * 64, context.workflow_id))
            elif mutation == "definition_digest":
                connection.execute("UPDATE workflow_runs SET definition_digest=? WHERE workflow_id=?",
                    ("0" * 64, context.workflow_id))
            elif mutation == "contract":
                connection.execute("UPDATE workflow_steps SET contract_snapshot=X'7B7D' WHERE workflow_id=?",
                    (context.workflow_id,))
            elif mutation == "source":
                changed = replace(context, source_subject_digest="0" * 64)
                connection.execute("UPDATE workflow_fixed_test_contexts SET context_snapshot=?,context_digest=? "
                    "WHERE dispatch_token=?", (changed.canonical_bytes, changed.context_digest, context.dispatch_token))
            elif mutation == "context_digest":
                connection.execute("UPDATE workflow_fixed_test_contexts SET context_digest=? WHERE dispatch_token=?",
                    ("0" * 64, context.dispatch_token))
            elif mutation == "binding_snapshot":
                connection.execute("UPDATE capability_step_bindings SET snapshot=X'7B7D' WHERE workflow_id=?",
                    (context.workflow_id,))
            elif mutation == "workflow_terminal":
                connection.execute("UPDATE workflow_runs SET execution_state='succeeded' WHERE workflow_id=?", (context.workflow_id,))
            elif mutation == "step_terminal":
                connection.execute("UPDATE workflow_steps SET state='succeeded' WHERE workflow_id=?", (context.workflow_id,))
            else:
                connection.execute("UPDATE workflow_schema_meta SET minimum_reader_version=20")
            with pytest.raises(WorkflowFixedTestDispatchReaderError):
                _read(value, context, registration, private, public, connection)
    finally:
        value.runtime.close_all()


@pytest.mark.parametrize("mutation", ["signature", "capability", "schema", "extra_argument", "idempotency",
    "run_id", "grant_id", "status", "expiry", "oversized", "invalid_utf8", "duplicate_json"])
def test_command_malformed_or_conflicting_identity_never_returns_binding(tmp_path, monkeypatch, mutation):
    value, context, registration, private, public = _fixture(tmp_path, monkeypatch)
    try:
        with value.workflows.transaction() as connection:
            if mutation in {"capability", "schema", "extra_argument"}:
                command = value.commands.get(_id(context))
                arguments = command["arguments"]
                if mutation == "capability":
                    arguments[CAPABILITY_ARGUMENT]["adapter_id"] = "other"
                elif mutation == "schema":
                    arguments["schema_version"] = 1
                else:
                    arguments["extra"] = "unadmitted"
                command["args_hash"] = args_hash(arguments)
                signature = sign_command(command, private)
                connection.execute("UPDATE platform_commands SET arguments=?,args_hash=?,signature=? WHERE command_id=?",
                    (json.dumps(arguments, sort_keys=True, separators=(",", ":")), command["args_hash"], signature, _id(context)))
            elif mutation in {"run_id", "grant_id", "status"}:
                connection.execute(f"UPDATE platform_commands SET {mutation}='wrong' WHERE command_id=?", (_id(context),))
            elif mutation == "idempotency":
                connection.execute("UPDATE platform_commands SET idempotency_key=? WHERE command_id=?", ("0" * 64, _id(context)))
            elif mutation == "expiry":
                connection.execute("UPDATE platform_commands SET expires_at=-1 WHERE command_id=?", (_id(context),))
            elif mutation == "oversized":
                connection.execute("UPDATE platform_commands SET arguments=? WHERE command_id=?", ("x" * 65537, _id(context)))
            elif mutation == "invalid_utf8":
                connection.execute("UPDATE platform_commands SET signature=CAST(X'FF' AS TEXT) WHERE command_id=?", (_id(context),))
            elif mutation == "duplicate_json":
                connection.execute("UPDATE platform_commands SET arguments=? WHERE command_id=?", ('{"schema_version":2,"schema_version":2}', _id(context)))
            else:
                connection.execute("UPDATE platform_commands SET signature='bad' WHERE command_id=?", (_id(context),))
            before = connection.total_changes
            with pytest.raises(WorkflowFixedTestDispatchReaderError):
                _read(value, context, registration, private, public, connection)
            assert connection.total_changes == before and connection.in_transaction
    finally:
        value.runtime.close_all()


@pytest.mark.parametrize("status", ["queued", "leased", "accepted", "running", "succeeded", "failed", "unknown", "expired"])
def test_every_known_command_status_is_observed_without_create_or_release(tmp_path, monkeypatch, status):
    value, context, registration, private, public = _fixture(tmp_path, monkeypatch)
    try:
        with value.workflows.transaction() as connection:
            connection.execute("UPDATE platform_commands SET status=? WHERE command_id=?", (status, _id(context)))
            result = _read(value, context, registration, private, public, connection)
            assert result.command_status == status
            assert result.create_allowed is False and result.occupancy_retained is True
    finally:
        value.runtime.close_all()


@pytest.mark.parametrize("mutation", ["delete", "duplicate", "bad_payload", "bad_state", "bad_event", "oversized", "invalid_utf8", "orphan"])
def test_outbox_identity_and_state_are_required(tmp_path, monkeypatch, mutation):
    value, context, registration, private, public = _fixture(tmp_path, monkeypatch)
    try:
        with value.workflows.transaction() as connection:
            if mutation == "delete":
                connection.execute("DELETE FROM platform_command_outbox WHERE command_id=?", (_id(context),))
            elif mutation == "duplicate":
                connection.execute("INSERT INTO platform_command_outbox(command_id,event_type,payload,state,created_at,updated_at) VALUES(?,?,?,?,?,?)",
                    (_id(context), "other_event", "{}", "pending", 104, 104))
            elif mutation == "bad_payload":
                connection.execute("UPDATE platform_command_outbox SET payload=? WHERE command_id=?",
                    (json.dumps({"command_id": "wrong", "owner_id": context.owner_id, "target_node": context.node_id}), _id(context)))
            elif mutation == "bad_state":
                connection.execute("UPDATE platform_command_outbox SET state='broken' WHERE command_id=?", (_id(context),))
            elif mutation == "bad_event":
                connection.execute("UPDATE platform_command_outbox SET event_type='wrong' WHERE command_id=?", (_id(context),))
            elif mutation == "oversized":
                connection.execute("UPDATE platform_command_outbox SET payload=? WHERE command_id=?", ("x" * 1025, _id(context)))
            elif mutation == "invalid_utf8":
                connection.execute("UPDATE platform_command_outbox SET payload=CAST(X'FF' AS TEXT) WHERE command_id=?", (_id(context),))
            else:
                connection.execute("DELETE FROM platform_commands WHERE command_id=?", (_id(context),))
            with pytest.raises(WorkflowFixedTestDispatchReaderError):
                _read(value, context, registration, private, public, connection)
    finally:
        value.runtime.close_all()


@pytest.mark.parametrize("state", ["pending", "leased", "sent"])
def test_outbox_delivery_state_is_observed(tmp_path, monkeypatch, state):
    value, context, registration, private, public = _fixture(tmp_path, monkeypatch)
    try:
        with value.workflows.transaction() as connection:
            connection.execute("UPDATE platform_command_outbox SET state=? WHERE command_id=?", (state, _id(context)))
            assert _read(value, context, registration, private, public, connection).outbox_state == state
    finally:
        value.runtime.close_all()


@pytest.mark.parametrize("factory", [None, sqlite3.Row, lambda cursor, row: {description[0]: item for description, item in zip(cursor.description, row)}])
def test_reader_preserves_factories_and_prior_writes_without_second_connection(tmp_path, monkeypatch, factory):
    value, context, registration, private, public = _fixture(tmp_path, monkeypatch)
    try:
        with value.workflows.transaction() as connection:
            connection.execute("UPDATE workflow_runs SET reason_code='caller-prior-write' WHERE workflow_id=?", (context.workflow_id,))
            connection.row_factory = factory
            before = connection.total_changes

            def forbidden(*_args, **_kwargs):
                pytest.fail("reader opened another connection or called command creation")

            with monkeypatch.context() as patch:
                patch.setattr(value.workflows, "transaction", forbidden)
                patch.setattr(value.workflows, "_connection", forbidden)
                patch.setattr(value.commands, "_connect", forbidden)
                patch.setattr(value.commands, "get", forbidden)
                patch.setattr(value.commands, "enqueue", forbidden)
                patch.setattr(sqlite3, "connect", forbidden)
                assert _read(value, context, registration, private, public, connection).lookup_state == "present"
            assert connection.row_factory is factory
            assert connection.in_transaction and connection.total_changes == before
            cursor = connection.cursor()
            cursor.row_factory = None
            assert cursor.execute("SELECT reason_code FROM workflow_runs WHERE workflow_id=?", (context.workflow_id,)).fetchone() == ("caller-prior-write",)
            cursor.close()
    finally:
        value.runtime.close_all()


@pytest.mark.parametrize("mutation", ["foreign_repository", "no_transaction", "query_only", "attached", "temp", "foreign_keys", "bad_key"])
def test_caller_writer_ownership_is_mandatory(tmp_path, monkeypatch, mutation):
    value, context, registration, private, public = _fixture(tmp_path, monkeypatch)
    connection = sqlite3.connect(value.workflows.db_path, isolation_level=None)
    connection.execute("PRAGMA foreign_keys=ON")
    try:
        if mutation == "foreign_keys":
            connection.execute("PRAGMA foreign_keys=OFF")
        if mutation != "no_transaction":
            connection.execute("BEGIN IMMEDIATE")
        changes = {}
        if mutation == "foreign_repository":
            changes["repository"] = WorkflowRepository(tmp_path / "foreign.db")
        elif mutation == "query_only":
            connection.execute("PRAGMA query_only=ON")
        elif mutation == "attached":
            connection.execute("ATTACH ':memory:' AS foreign_db")
        elif mutation == "temp":
            connection.execute("CREATE TEMP TABLE platform_commands(secret TEXT)")
        elif mutation == "bad_key":
            changes["command_public_key"] = b"wrong"
        before = connection.total_changes
        with pytest.raises(WorkflowFixedTestDispatchReaderError):
            _read(value, context, registration, private, public, connection, **changes)
        assert connection.total_changes == before
        assert connection.in_transaction == (mutation != "no_transaction")
    finally:
        connection.rollback()
        connection.close()
        value.runtime.close_all()
