"""Schema-2 manual-only recovery reuses lookup facts without any side effect.

The original admission and signed Command/outbox fixture supplies the bound
reader seam. No production composition, Node provider, runtime proof or gate
is installed by this suite.
"""
from __future__ import annotations

import sqlite3
from dataclasses import FrozenInstanceError, replace

import pytest
from test_workflow_fixed_test_atomic_admission import _snapshot
from test_workflow_fixed_test_dispatch_reader import _drop_command, _fixture, _id

from fleet_core.workflow.identity import dispatch_token
from hub.domain.workflow_execution import ExecutionBinding, ExecutionObservation
from hub.infrastructure import workflow_fixed_test_dispatch_recovery as recovery
from hub.infrastructure.workflow_fixed_test_dispatch_reader import (
    WorkflowFixedTestDispatchObservation,
    WorkflowFixedTestDispatchReaderError,
)
from hub.infrastructure.workflow_fixed_test_dispatch_recovery import (
    FixedTestDispatchRecoveryObservation,
    FixedTestDispatchRecoveryService,
    recover_fixed_test_dispatch_in_writer,
)


def _arguments(value, context, registration, public, **changes):
    arguments = {"repository": value.workflows, "owner_id": context.owner_id,
        "workspace_id": context.workspace_id, "workflow_id": context.workflow_id,
        "step_key": context.step_key, "generation": context.generation,
        "registration": registration, "command_public_key": public}
    arguments.update(changes)
    return arguments


def _recover(value, context, registration, public, connection, **changes):
    return recover_fixed_test_dispatch_in_writer(connection,
        **_arguments(value, context, registration, public, **changes))


def _occupied(result):
    assert type(result) is FixedTestDispatchRecoveryObservation
    assert result.state == "unknown"
    assert result.runtime_state == "unknown"
    assert result.create_allowed is False
    assert result.execution_authorized is False
    assert result.release_authorized is False
    assert result.settlement_authorized is False
    assert result.occupancy_retained is True


def _deferred(result, reason="workflow_fixed_test_dispatch_recovery_unavailable"):
    _occupied(result)
    assert result.lookup_state == "unknown" and result.deferred is True
    assert result.reason_code == reason
    assert result.binding is None and result.observation is None


def test_present_binding_has_only_immutable_unknown_runtime_observation(tmp_path, monkeypatch):
    value, context, registration, _private, public = _fixture(tmp_path, monkeypatch)
    try:
        with value.workflows.transaction() as connection:
            before = _snapshot(connection)
            result = _recover(value, context, registration, public, connection)
            _occupied(result)
            expected = ExecutionBinding(context.owner_id, context.workspace_id, context.node_id,
                context.dispatch_token, context.resolved_digest, "external", _id(context), None)
            assert result.lookup_state == "present" and result.deferred is False
            assert result.binding == expected
            assert result.observation == ExecutionObservation(expected, "unknown",
                reason_code="workflow_fixed_test_runtime_unverified", evidence_source="unknown")
            assert result.reason_code == "workflow_fixed_test_runtime_unverified"
            assert (result.dispatch_token, result.context_digest, result.command_id) == (
                context.dispatch_token, context.context_digest, _id(context))
            assert _snapshot(connection) == before
            for target, attribute, replacement in ((result, "create_allowed", True),
                    (result, "occupancy_retained", False), (result.binding, "kind", "run"),
                    (result.observation, "state", "succeeded")):
                with pytest.raises(FrozenInstanceError):
                    setattr(target, attribute, replacement)
    finally:
        value.runtime.close_all()


@pytest.mark.parametrize("status", ["queued", "leased", "accepted", "running", "succeeded", "failed"])
def test_available_command_status_never_becomes_runtime_or_terminal_authority(tmp_path, monkeypatch, status):
    value, context, registration, _private, public = _fixture(tmp_path, monkeypatch)
    try:
        with value.workflows.transaction() as connection:
            connection.execute("UPDATE platform_commands SET status=? WHERE command_id=?", (status, _id(context)))
            result = _recover(value, context, registration, public, connection)
            _occupied(result)
            assert result.lookup_state == "present"
            assert result.observation.state == "unknown"
            assert result.observation.evidence_source == "unknown"
            assert result.observation.external_outputs is None
            assert not hasattr(result, "command_status")
    finally:
        value.runtime.close_all()


@pytest.mark.parametrize("status", ["unknown", "expired"])
def test_unknown_or_expired_command_status_defers_without_reusing_binding(tmp_path, monkeypatch, status):
    value, context, registration, _private, public = _fixture(tmp_path, monkeypatch)
    try:
        with value.workflows.transaction() as connection:
            connection.execute("UPDATE platform_commands SET status=? WHERE command_id=?", (status, _id(context)))
            result = _recover(value, context, registration, public, connection)
            _deferred(result, "workflow_fixed_test_command_state_unverified")
            assert result.runtime_state == "unknown"
            assert result.dispatch_token == context.dispatch_token
            assert result.command_id == _id(context)
    finally:
        value.runtime.close_all()


@pytest.mark.parametrize("field,value", [("owner_id", ""), ("workspace_id", None),
    ("workflow_id", "bad\x00workflow"), ("step_key", "bad" * 100), ("generation", True),
    ("registration", object()), ("command_public_key", b"short")])
def test_invalid_request_is_deferred_before_reader_or_storage(tmp_path, monkeypatch, field, value):
    platform, context, registration, _private, public = _fixture(tmp_path, monkeypatch)
    try:
        with platform.workflows.transaction() as connection:
            def forbidden(*_args, **_kwargs):
                pytest.fail("invalid request entered the reader")

            monkeypatch.setattr(recovery, "read_fixed_test_dispatch_in_writer", forbidden)
            arguments = _arguments(platform, context, registration, public)
            arguments[field] = value
            result = recover_fixed_test_dispatch_in_writer(connection, **arguments)
            _deferred(result)
            assert connection.in_transaction
    finally:
        platform.runtime.close_all()


@pytest.mark.parametrize("stage", ["intent", "sending", "unknown", "bound"])
def test_missing_lookup_never_authorizes_create_or_releases_occupancy(tmp_path, monkeypatch, stage):
    value, context, registration, _private, public = _fixture(tmp_path, monkeypatch)
    try:
        with value.workflows.transaction() as connection:
            _drop_command(connection, context)
            if stage != "bound":
                connection.execute("UPDATE workflow_dispatches SET stage=?,binding_kind=NULL,binding_id=NULL WHERE token=?",
                    (stage, context.dispatch_token))
            before = _snapshot(connection)
            result = _recover(value, context, registration, public, connection)
            _deferred(result, "workflow_fixed_test_command_unavailable")
            assert (result.dispatch_token, result.context_digest, result.command_id) == (
                context.dispatch_token, context.context_digest, _id(context))
            assert _snapshot(connection) == before
            assert connection.execute("SELECT state FROM capability_reservations WHERE workflow_id=?",
                (context.workflow_id,)).fetchone()[0] == "held"
            assert connection.execute("SELECT state FROM workflow_dag_writer_leases WHERE workflow_id=?",
                (context.workflow_id,)).fetchone()[0] == "held"
    finally:
        value.runtime.close_all()


@pytest.mark.parametrize("mutation", ["no-outbox", "orphan-outbox", "bad-outbox", "intent", "sending", "unknown",
    "signature", "arguments", "status", "run", "binding", "context", "registration", "schema"])
def test_malformed_or_conflicting_lookup_is_deferred_without_binding_or_mutation(tmp_path, monkeypatch, mutation):
    value, context, registration, _private, public = _fixture(tmp_path, monkeypatch)
    try:
        with value.workflows.transaction() as connection:
            if mutation == "no-outbox":
                connection.execute("DELETE FROM platform_command_outbox WHERE command_id=?", (_id(context),))
            elif mutation == "orphan-outbox":
                connection.execute("DELETE FROM platform_commands WHERE command_id=?", (_id(context),))
            elif mutation == "bad-outbox":
                connection.execute("UPDATE platform_command_outbox SET payload='{}' WHERE command_id=?", (_id(context),))
            elif mutation in {"intent", "sending", "unknown"}:
                connection.execute("UPDATE workflow_dispatches SET stage=?,binding_kind=NULL,binding_id=NULL WHERE token=?",
                    (mutation, context.dispatch_token))
            elif mutation == "signature":
                connection.execute("UPDATE platform_commands SET signature='bad' WHERE command_id=?", (_id(context),))
            elif mutation == "arguments":
                connection.execute("UPDATE platform_commands SET arguments='{}' WHERE command_id=?", (_id(context),))
            elif mutation == "status":
                connection.execute("UPDATE platform_commands SET status='corrupt' WHERE command_id=?", (_id(context),))
            elif mutation == "run":
                connection.execute("UPDATE platform_commands SET run_id='unexpected-run' WHERE command_id=?", (_id(context),))
            elif mutation == "binding":
                connection.execute("UPDATE workflow_dispatches SET binding_id='unexpected-command' WHERE token=?", (context.dispatch_token,))
            elif mutation == "context":
                connection.execute("UPDATE workflow_fixed_test_contexts SET context_digest=? WHERE dispatch_token=?",
                    ("0" * 64, context.dispatch_token))
            elif mutation == "registration":
                registration = replace(registration, definition_digest="0" * 64)
            else:
                connection.execute("UPDATE workflow_schema_meta SET minimum_reader_version=20")
            before = _snapshot(connection)
            changes = connection.total_changes
            result = _recover(value, context, registration, public, connection)
            _deferred(result)
            assert result.dispatch_token is None and result.context_digest is None and result.command_id is None
            assert _snapshot(connection) == before
            assert connection.total_changes == changes and connection.in_transaction
    finally:
        value.runtime.close_all()


@pytest.mark.parametrize("code", ["dag_fixed_test_dispatch_reader_unavailable", "dag_fixed_test_dispatch_transaction_invalid",
    "dag_fixed_test_dispatch_repository_invalid", "dag_fixed_test_dispatch_association_conflict",
    "dag_fixed_test_dispatch_context_conflict", "dag_fixed_test_dispatch_context_missing",
    "dag_fixed_test_dispatch_registration_conflict", "dag_fixed_test_dispatch_scope_conflict",
    "dag_fixed_test_dispatch_resolved_conflict", "dag_fixed_test_dispatch_input_conflict",
    "dag_fixed_test_dispatch_conflict", "dag_fixed_test_dispatch_binding_conflict",
    "dag_fixed_test_dispatch_outbox_conflict", "dag_fixed_test_dispatch_command_key_invalid",
    "dag_fixed_test_dispatch_command_conflict", "dag_fixed_test_dispatch_capability_conflict",
    "dag_fixed_test_dispatch_scope_invalid", "dag_fixed_test_dispatch_reader21_required",
    "unbounded secret exception contents" * 100])
def test_every_reader_error_is_a_bounded_deferred_result(tmp_path, monkeypatch, code):
    calls = []

    def unavailable(connection, **arguments):
        calls.append((connection, arguments))
        raise WorkflowFixedTestDispatchReaderError(code)

    monkeypatch.setattr(recovery, "read_fixed_test_dispatch_in_writer", unavailable)
    connection, public = object(), b"x" * 32
    from test_workflow_dag_fixed_test_contract import registration as valid_registration
    registration = valid_registration()
    repository = recovery.WorkflowRepository(tmp_path / "recovery-reader-test.db")
    arguments = {"owner_id": "owner", "workspace_id": "workspace", "workflow_id": "workflow", "step_key": "test",
        "generation": 1, "registration": registration, "command_public_key": public}
    result = FixedTestDispatchRecoveryService(repository).recover_in_writer(connection, **arguments)
    _deferred(result)
    assert len(calls) == 1
    assert calls[0][0] is connection
    assert calls[0][1] == {"repository": repository, **arguments}


def _reader_candidate():
    from test_workflow_dag_fixed_test_contract import registration as valid_registration
    registration = valid_registration()
    token = dispatch_token(registration.owner_id, "workflow-a", "test-a", 1)
    command = recovery.remote_test_command_id(token)
    binding = ExecutionBinding(registration.owner_id, registration.workspace_id, "node-a",
        token, "a" * 64, "external", command, None)
    result = WorkflowFixedTestDispatchObservation(registration.owner_id, registration.workspace_id,
        "workflow-a", "test-a", 1, token, "b" * 64, command, "present", None, binding,
        "queued", "pending")
    arguments = {"owner_id": registration.owner_id, "workspace_id": registration.workspace_id,
        "workflow_id": "workflow-a", "step_key": "test-a", "generation": 1,
        "registration": registration, "command_public_key": b"x" * 32}
    return result, arguments


@pytest.mark.parametrize("failure", [AssertionError("forbidden side effect"), RuntimeError("unexpected implementation failure")])
def test_unexpected_reader_failures_and_forbidden_spies_are_not_hidden(tmp_path, monkeypatch, failure):
    _candidate, arguments = _reader_candidate()

    def forbidden(*_args, **_kwargs):
        raise failure

    monkeypatch.setattr(recovery, "read_fixed_test_dispatch_in_writer", forbidden)
    service = FixedTestDispatchRecoveryService(recovery.WorkflowRepository(tmp_path / "reader.db"))
    with pytest.raises(type(failure), match=str(failure)):
        service.recover_in_writer(object(), **arguments)


@pytest.mark.parametrize("mutation", ["owner", "workspace", "workflow", "step", "generation", "token",
    "command", "context-digest", "create", "occupancy", "reason", "binding-kind", "binding-run",
    "binding-owner", "binding-token", "binding-command", "binding-digest", "status", "outbox", "wrong-type"])
def test_adapter_rejects_inconsistent_reader_dto_before_exposing_binding(tmp_path, monkeypatch, mutation):
    candidate, arguments = _reader_candidate()
    field_changes = {
        "owner": {"owner_id": "other-owner"}, "workspace": {"workspace_id": "other-workspace"},
        "workflow": {"workflow_id": "other-workflow"}, "step": {"step_key": "other-step"},
        "generation": {"generation": True}, "token": {"dispatch_token": "0" * 64},
        "command": {"command_id": "other-command"}, "context-digest": {"context_digest": "bad"},
        "create": {"create_allowed": True}, "occupancy": {"occupancy_retained": False},
        "reason": {"reason_code": "untrusted-reason"}, "status": {"command_status": "bad"},
        "outbox": {"outbox_state": "bad"},
    }
    if mutation in field_changes:
        candidate = replace(candidate, **field_changes[mutation])
    elif mutation.startswith("binding-"):
        binding = replace(candidate.binding)
        field, value = {"binding-kind": ("kind", "run"), "binding-run": ("run_id", "run-a"),
            "binding-owner": ("owner_id", "other-owner"), "binding-token": ("token", "0" * 64),
            "binding-command": ("execution_id", "other-command"), "binding-digest": ("payload_hash", "bad")}[mutation]
        object.__setattr__(binding, field, value)
        candidate = replace(candidate, binding=binding)
    else:
        candidate = object()
    monkeypatch.setattr(recovery, "read_fixed_test_dispatch_in_writer", lambda *_args, **_kwargs: candidate)
    service = FixedTestDispatchRecoveryService(recovery.WorkflowRepository(tmp_path / "reader.db"))
    _deferred(service.recover_in_writer(object(), **arguments))


@pytest.mark.parametrize("changes", [{"runtime_state": "succeeded"}, {"state": "running"},
    {"deferred": 1}, {"create_allowed": True}, {"execution_authorized": True},
    {"release_authorized": True}, {"settlement_authorized": True}, {"occupancy_retained": False},
    {"owner_id": None}, {"workspace_id": "other-workspace"}, {"generation": True},
    {"dispatch_token": "0" * 64}, {"context_digest": "bad"}, {"command_id": "other-command"},
    {"reason_code": "secret-reason"}, {"binding": None}, {"observation": None}])
def test_recovery_dto_rejects_changed_identity_digest_authority_and_runtime(tmp_path, monkeypatch, changes):
    candidate, arguments = _reader_candidate()
    monkeypatch.setattr(recovery, "read_fixed_test_dispatch_in_writer", lambda *_args, **_kwargs: candidate)
    service = FixedTestDispatchRecoveryService(recovery.WorkflowRepository(tmp_path / "reader.db"))
    result = service.recover_in_writer(object(), **arguments)
    _occupied(result)
    with pytest.raises(recovery.WorkflowValidationError, match="invalid_dag_fixed_test_dispatch_recovery"):
        replace(result, **changes)


@pytest.mark.parametrize("factory", [None, sqlite3.Row, lambda cursor, row: dict(zip([item[0] for item in cursor.description], row))])
@pytest.mark.parametrize("missing", [False, True])
def test_original_writer_factories_prior_writes_and_no_connection_or_side_effect_calls(tmp_path, monkeypatch, factory, missing):
    value, context, registration, _private, public = _fixture(tmp_path, monkeypatch)
    try:
        with value.workflows.transaction() as connection:
            if missing:
                _drop_command(connection, context)
            connection.execute("UPDATE workflow_runs SET reason_code='caller-prior-write' WHERE workflow_id=?", (context.workflow_id,))
            connection.row_factory = factory
            original_text_factory = connection.text_factory
            before = _snapshot(connection)
            changes = connection.total_changes
            trace = []

            def forbidden(*_args, **_kwargs):
                pytest.fail("recovery opened a connection or entered dispatch/terminal mutation")

            with monkeypatch.context() as patch:
                for name in ("transaction", "_connection", "begin_dispatch", "authorize_dispatch", "bind_dispatch", "fail_dispatch"):
                    patch.setattr(value.workflows, name, forbidden)
                for name in ("_connect", "get", "enqueue"):
                    patch.setattr(value.commands, name, forbidden)
                patch.setattr(sqlite3, "connect", forbidden)
                connection.set_trace_callback(trace.append)
                result = _recover(value, context, registration, public, connection)
                connection.set_trace_callback(None)
            _occupied(result)
            assert result.lookup_state == ("unknown" if missing else "present")
            assert trace and all(sql.lstrip().upper().startswith(("SELECT ", "PRAGMA ")) for sql in trace)
            assert connection.row_factory is factory and connection.text_factory is original_text_factory
            assert connection.in_transaction and connection.total_changes == changes
            assert _snapshot(connection) == before
            cursor = connection.cursor()
            cursor.row_factory = None
            assert cursor.execute("SELECT reason_code FROM workflow_runs WHERE workflow_id=?", (context.workflow_id,)).fetchone() == ("caller-prior-write",)
            cursor.close()
        with value.workflows.transaction(write=False) as connection:
            assert connection.execute("SELECT reason_code FROM workflow_runs WHERE workflow_id=?", (context.workflow_id,)).fetchone()[0] == "caller-prior-write"
    finally:
        value.runtime.close_all()


def test_v1_scope_is_unchanged_and_never_routed_into_legacy_dispatch(tmp_path, monkeypatch):
    from test_workflow_repository import registered as v1_definition

    value, context, registration, _private, public = _fixture(tmp_path, monkeypatch)
    try:
        with value.workflows.transaction() as connection:
            legacy = value.workflows.create_or_get(context.owner_id, context.workspace_id, "legacy-recovery",
                client_token="legacy-recovery", definition=v1_definition(), now=value.clock(), connection=connection)
            token = dispatch_token(context.owner_id, legacy.workflow_id, "develop", 1)
            connection.execute("INSERT INTO workflow_dispatches(owner_id,workspace_id,workflow_id,step_key,generation,token,"
                "payload_hash,target_key,stage,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (context.owner_id, context.workspace_id, legacy.workflow_id, "develop", 1, token, "0" * 64,
                    context.node_id, "intent", value.clock(), value.clock()))
            before = _snapshot(connection)

            def forbidden(*_args, **_kwargs):
                pytest.fail("schema-2 recovery entered v1 dispatch")

            with monkeypatch.context() as patch:
                for name in ("begin_dispatch", "authorize_dispatch", "bind_dispatch", "fail_dispatch"):
                    patch.setattr(value.workflows, name, forbidden)
                result = _recover(value, context, registration, public, connection,
                    workflow_id=legacy.workflow_id, step_key="develop")
            _deferred(result)
            assert _snapshot(connection) == before
            assert connection.execute("SELECT stage FROM workflow_dispatches WHERE token=?", (token,)).fetchone()[0] == "intent"
    finally:
        value.runtime.close_all()
