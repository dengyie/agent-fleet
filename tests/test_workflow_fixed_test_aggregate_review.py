"""Independent active-association review of the candidate aggregate observer.

The accepted baseline is the worker's controlled association fixture backed by
the original coordinator's signed receive. It does not prove admission, live
sandbox qualification, a terminal receipt or execution authorization. Every
mutation stays inside an isolated test transaction and is rolled back.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import replace

import pytest

from fleet_core.platform_command import PlatformCommand, args_hash, sign_command
from fleet_core.remote_workflow_test import remote_test_command_id
from fleet_core.workflow.dag_fixed_test_codec import DagFixedTestRequest
from hub.infrastructure.workflow_fixed_test_execution_reader import (
    WorkflowFixedTestAggregateError,
    read_admitted_candidate_in_writer,
)
from test_workflow_fixed_test_execution_reader import _complete_candidate


def _observe(value, context, registered, node_inputs, connection):
    return read_admitted_candidate_in_writer(connection, repository=value.workflows,
        registration=registered, node_inputs=node_inputs, owner_id=context.owner_id, workflow_id=context.workflow_id)


def _state(connection):
    cursor = connection.cursor()
    cursor.row_factory = None
    try:
        return (connection.in_transaction, connection.row_factory, connection.text_factory,
            connection.total_changes, cursor.execute("PRAGMA foreign_keys").fetchone(),
            cursor.execute("PRAGMA query_only").fetchone(),
            tuple(cursor.execute("PRAGMA database_list").fetchall()))
    finally:
        cursor.close()


@pytest.fixture
def active(tmp_path, monkeypatch):
    keys = {}
    signed = PlatformCommand.signed

    def capture_key(command, private_key):
        keys[command.command_id] = private_key
        return signed(command, private_key)

    monkeypatch.setattr(PlatformCommand, "signed", capture_key)
    value, context, registered, node_inputs = _complete_candidate(tmp_path, monkeypatch)
    try:
        key = keys[remote_test_command_id(context.dispatch_token)]
        with value.workflows.transaction() as connection:
            result = _observe(value, context, registered, node_inputs, connection)
            assert result.records[0].context == context
            assert not result.execution_authorized
        yield value, context, registered, node_inputs, key
    finally:
        value.runtime.close_all()


def _rewrite_signed(connection, command_id, private_key, *, arguments=None, result=None,
                    update_result=False):
    row = dict(connection.execute("SELECT * FROM platform_commands WHERE command_id=?",
                                   (command_id,)).fetchone())
    row["arguments"] = json.loads(row["arguments"]) if arguments is None else arguments
    row["args_hash"] = args_hash(row["arguments"])
    signature = sign_command(row, private_key)
    connection.execute("UPDATE platform_commands SET arguments=?,args_hash=?,signature=? WHERE command_id=?",
        (json.dumps(row["arguments"], sort_keys=True, separators=(",", ":")),
         row["args_hash"], signature, command_id))
    if update_result:
        connection.execute("UPDATE platform_commands SET result=? WHERE command_id=?",
            (json.dumps(result, sort_keys=True, separators=(",", ":")), command_id))


def _store_context(connection, context, private_key):
    connection.execute("UPDATE workflow_fixed_test_contexts SET context_snapshot=?,context_digest=? "
        "WHERE owner_id=? AND workflow_id=? AND step_key=? AND generation=?",
        (context.canonical_bytes, context.context_digest, context.owner_id, context.workflow_id,
         context.step_key, context.generation))
    command_id = remote_test_command_id(context.dispatch_token)
    command = connection.execute("SELECT arguments FROM platform_commands WHERE command_id=?",
                                (command_id,)).fetchone()
    arguments = DagFixedTestRequest.from_context(context).payload()
    arguments["_fleet_capability"] = json.loads(command[0])["_fleet_capability"]
    _rewrite_signed(connection, command_id, private_key, arguments=arguments)


@pytest.mark.parametrize("factory", [None, sqlite3.Row, lambda *_args: pytest.fail("inherited row factory used")])
def test_aggregate_keeps_same_writer_factories_and_uncommitted_state(active, monkeypatch, factory):
    value, context, registered, node_inputs, _key = active
    with value.workflows.transaction() as connection:
        connection.execute("UPDATE workflow_runs SET reason_code='review-uncommitted' WHERE workflow_id=?",
                           (context.workflow_id,))
        connection.row_factory = factory
        before = _state(connection)
        trace = []
        connection.set_trace_callback(trace.append)
        monkeypatch.setattr(value.workflows, "transaction", lambda **_kwargs: pytest.fail("second transaction"))

        result = _observe(value, context, registered, node_inputs, connection)

        connection.set_trace_callback(None)
        assert result.records[0].context == context
        assert _state(connection) == before
        assert all(sql.lstrip().upper().startswith(("SELECT", "PRAGMA")) for sql in trace)
        cursor = connection.cursor()
        cursor.row_factory = None
        assert cursor.execute("SELECT reason_code FROM workflow_runs WHERE workflow_id=?",
                              (context.workflow_id,)).fetchone() == ("review-uncommitted",)
        cursor.close()
        connection.rollback()


@pytest.mark.parametrize("bad", ["", "x" * 65537, sqlite3.Binary(b"{}"), sqlite3.Binary(b"\xff")],
    ids=["empty", "oversized", "blob", "invalid-bytes"])
def test_invalid_nonnull_fixed_command_result_is_never_observed_as_null(active, bad):
    value, context, registered, node_inputs, _key = active
    with value.workflows.transaction() as connection:
        connection.execute("UPDATE platform_commands SET result=? WHERE command_id=?",
            (bad, remote_test_command_id(context.dispatch_token)))
        before = _state(connection)

        with pytest.raises(WorkflowFixedTestAggregateError):
            _observe(value, context, registered, node_inputs, connection)

        assert _state(connection) == before
        connection.rollback()


@pytest.mark.parametrize("field", ["input_alias", "artifact_id", "sha256", "size", "resource_id"])
def test_signed_receive_bad_source_scope_is_rejected(active, field):
    value, context, registered, node_inputs, private_key = active
    receive_id = "receive-" + context.source_input.receive_receipt.grant_id
    with value.workflows.transaction() as connection:
        row = dict(connection.execute("SELECT * FROM platform_commands WHERE command_id=?", (receive_id,)).fetchone())
        arguments = json.loads(row["arguments"])
        if field == "resource_id":
            row["resource_id"] = "wrong-workspace"
            row["arguments"] = arguments
            connection.execute("UPDATE platform_commands SET resource_id=?,signature=? WHERE command_id=?",
                (row["resource_id"], sign_command(row, private_key), receive_id))
        else:
            changes = {"input_alias": "other-source", "artifact_id": "other-artifact",
                       "sha256": "f" * 64, "size": arguments["size"] + 1, "suffix": ".zip"}
            arguments[field] = changes[field]
            receipt = {name: arguments[name] for name in ("artifact_id", "sha256", "size", "input_alias")}
            receipt["grant_id"] = row["grant_id"]
            _rewrite_signed(connection, receive_id, private_key, arguments=arguments,
                            result=receipt, update_result=True)
        before = _state(connection)

        with pytest.raises(WorkflowFixedTestAggregateError):
            _observe(value, context, registered, node_inputs, connection)

        assert _state(connection) == before
        connection.rollback()


def test_signed_receive_suffix_scope_is_rejected(active):
    """RED: a signed .zip receive can replace the registered .tar source."""
    value, context, registered, node_inputs, private_key = active
    receive_id = "receive-" + context.source_input.receive_receipt.grant_id
    with value.workflows.transaction() as connection:
        row = dict(connection.execute("SELECT * FROM platform_commands WHERE command_id=?", (receive_id,)).fetchone())
        arguments = json.loads(row["arguments"])
        arguments["suffix"] = ".zip"
        _rewrite_signed(connection, receive_id, private_key, arguments=arguments,
                        result={"grant_id": row["grant_id"], **{
                            name: arguments[name] for name in ("artifact_id", "sha256", "size", "input_alias")}},
                        update_result=True)
        with pytest.raises(WorkflowFixedTestAggregateError):
            _observe(value, context, registered, node_inputs, connection)
        connection.rollback()


def test_correctly_signed_empty_capability_context_cannot_replace_original_binding(active):
    value, context, registered, node_inputs, private_key = active
    command_id = remote_test_command_id(context.dispatch_token)
    with value.workflows.transaction() as connection:
        arguments = json.loads(connection.execute("SELECT arguments FROM platform_commands WHERE command_id=?",
                                                 (command_id,)).fetchone()[0])
        arguments["_fleet_capability"] = {}
        _rewrite_signed(connection, command_id, private_key, arguments=arguments)
        before = _state(connection)

        with pytest.raises(WorkflowFixedTestAggregateError):
            _observe(value, context, registered, node_inputs, connection)

        assert _state(connection) == before
        connection.rollback()


def test_fixed_context_registration_digest_requires_trusted_registration_boundary(active):
    """RED: a consistent signed envelope cannot supply registration authority."""
    value, context, registered, node_inputs, private_key = active
    with value.workflows.transaction() as connection:
        changed = replace(context, registration_digest="f" * 64)
        _store_context(connection, changed, private_key)
        before = _state(connection)

        with pytest.raises(WorkflowFixedTestAggregateError):
            _observe(value, changed, registered, node_inputs, connection)

        assert _state(connection) == before
        connection.rollback()


@pytest.mark.parametrize("mutation", ["run-terminal", "step-kind", "extra-active-step"])
def test_active_aggregate_rejects_inconsistent_original_execution_history(active, mutation):
    """RED probes original run/step closure rather than only leaf footprints."""
    value, context, registered, node_inputs, _private_key = active
    with value.workflows.transaction() as connection:
        if mutation == "run-terminal":
            connection.execute("UPDATE workflow_runs SET execution_state='succeeded' WHERE workflow_id=?",
                               (context.workflow_id,))
        elif mutation == "step-kind":
            connection.execute("UPDATE workflow_steps SET kind='implementation' WHERE workflow_id=?",
                               (context.workflow_id,))
        else:
            row = dict(connection.execute("SELECT * FROM workflow_steps WHERE workflow_id=?",
                                          (context.workflow_id,)).fetchone())
            row.update(step_key="undeclared-active", position=1)
            columns = tuple(row)
            connection.execute("INSERT INTO workflow_steps(" + ",".join(columns) + ") VALUES("
                + ",".join("?" for _name in columns) + ")", tuple(row.values()))
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        before = _state(connection)

        with pytest.raises(WorkflowFixedTestAggregateError):
            _observe(value, context, registered, node_inputs, connection)

        assert _state(connection) == before
        connection.rollback()
