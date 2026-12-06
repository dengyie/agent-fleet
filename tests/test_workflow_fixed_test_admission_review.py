"""Independent first-admission review on original SQLite authorities.

Qualification is a trusted fixture pin, never live Linux evidence. These
checks exercise reservation only and grant no Command or Node execution.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import subprocess
from dataclasses import fields, replace

import pytest
from test_workflow_dag_fixed_test_integration import (
    NODE,
    OWNER,
    STEP,
    WORKFLOW,
    WORKSPACE,
)
from test_workflow_fixed_test_atomic_admission import _admit, _prepared, _snapshot

from fleet_core.artifact_receive import RegisteredNodeInputs
from fleet_core.capability import NodePolicy, SelectionRequirements
from fleet_core.platform_command import PlatformCommand, args_hash, sign_command
from fleet_core.workflow.contract import parse_resolved
from fleet_core.workflow.contract_types import CatalogRef
from fleet_core.workflow.identity import dispatch_token
from hub.infrastructure.usage_repository import UsageRepository
from hub.infrastructure.workflow_fixed_test_admission import WorkflowFixedTestAdmission
from hub.infrastructure.workflow_repository import WorkflowRepositoryError


def _insert(connection, table, row):
    columns = tuple(row)
    connection.execute('INSERT INTO main."' + table + '"(' + ','.join(columns)
        + ') VALUES(' + ','.join('?' for _ in columns) + ')', tuple(row.values()))


def _valid_prepared(tmp_path):
    """Align the fixture's original node policy with the graph template."""
    setup = _prepared(tmp_path)
    value, facts, _claim, registered, _qualified, capabilities = setup
    capabilities.register_node(NodePolicy(OWNER, NODE, (WORKSPACE,),
        (CatalogRef(facts.definition.template_id, facts.definition.revision),),
        (registered.capability_refs[0],), slot_limit=1, input_aliases=(registered.source_alias,),
        residency_aliases=("private",), allowed_risks=("workspace_read",)), now=value.clock())
    return setup


def _review_service(setup, *, enabled=True, **changes):
    _value, facts, _claim, registered, qualified, capabilities = setup
    node_inputs = RegisteredNodeInputs(OWNER, WORKSPACE, NODE,
        ((registered.source_alias, registered.source_alias, ".tar"),))
    return WorkflowFixedTestAdmission(capabilities, changes.get("registration", registered),
        node_inputs=node_inputs,
        sandbox_ref=facts.definition.steps[0].isolation.workspace_ref,
        qualification=changes.get("qualification", qualified), enabled=enabled)


def _history(connection, *, owner=OWNER, workspace=WORKSPACE):
    """Retain an unrelated FK-valid history in the same original database."""
    workflow = "independent-review-history"
    if (owner, workspace) != (OWNER, WORKSPACE):
        row = dict(connection.execute("SELECT * FROM workspaces WHERE owner_id=? AND workspace_id=?",
                                     (OWNER, WORKSPACE)).fetchone())
        row.update(owner_id=owner, workspace_id=workspace, default_node_id=None)
        _insert(connection, "workspaces", row)
    row = dict(connection.execute("SELECT * FROM workflow_runs WHERE workflow_id=?", (WORKFLOW,)).fetchone())
    row.update(owner_id=owner, workspace_id=workspace, workflow_id=workflow,
               client_token=workflow, conversation_id=None)
    _insert(connection, "workflow_runs", row)
    row = dict(connection.execute("SELECT * FROM workflow_steps WHERE workflow_id=?", (WORKFLOW,)).fetchone())
    row.update(owner_id=owner, workspace_id=workspace, workflow_id=workflow)
    _insert(connection, "workflow_steps", row)
    return owner, workspace, workflow, STEP, 1


def _context_row(connection, value, *, key, context_snapshot, physical):
    """Insert only the durable dispatch/context pair for an inventory probe."""
    token = dispatch_token(key[0], key[2], key[3], key[4])
    connection.execute("INSERT INTO workflow_dispatches(owner_id,workspace_id,workflow_id,step_key,"
        "generation,token,payload_hash,target_key,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
        (*key, token, "f" * 64, NODE, value.clock(), value.clock()))
    connection.execute("INSERT INTO workflow_fixed_test_contexts(owner_id,workspace_id,workflow_id,step_key,"
        "generation,dispatch_token,context_snapshot,context_digest,command_id,physical_resource_key,"
        "qualification_snapshot,qualification_digest,terminal_proof_snapshot,terminal_proof_digest) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,NULL,NULL)",
        (*key, token, context_snapshot, "f" * 64, "orphan-command", physical, b"qualification", "f" * 64))
    return token


def _selected(setup, connection):
    value, facts, _claim, registered, qualified, capabilities = setup
    resolved = parse_resolved(facts.steps[0].resolved_snapshot)
    requirements = SelectionRequirements(OWNER, WORKSPACE,
        CatalogRef(facts.definition.template_id, facts.definition.revision), "operator",
        registered.adapter_ref.id, resolved.contract.capability_requirements, resolved.digest,
        operating_systems=("linux",), input_aliases=(registered.source_alias,),
        residency_aliases=("private",), memory_bytes=qualified.resource_limits.memory_bytes,
        disk_bytes=qualified.resource_limits.disk_bytes, max_active_seconds=30)
    binding = capabilities._select(connection, requirements, now=value.clock(), node_id=NODE).binding
    assert binding is not None
    return requirements, binding


@pytest.mark.parametrize("scope", ["other-owner", "other-workspace"])
@pytest.mark.parametrize("state", ["held", "isolated"])
def test_global_capability_unknown_history_blocks_cross_scope_admission(tmp_path, scope, state):
    setup = _valid_prepared(tmp_path)
    value = setup[0]
    try:
        with value.workflows.transaction() as connection:
            key = _history(connection, owner="other@example.test" if scope == "other-owner" else OWNER,
                           workspace="other-workspace" if scope == "other-workspace" else WORKSPACE)
            connection.execute("INSERT INTO capability_reservations(owner_id,workspace_id,workflow_id,step_key,"
                "generation,target_key,state,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
                (*key, NODE, state, value.clock(), value.clock()))
            assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
            before = _snapshot(connection)
            with pytest.raises(WorkflowRepositoryError, match="^dag_fixed_test_capability_unavailable$"):
                _admit(_review_service(setup), setup, connection)
            assert _snapshot(connection) == before
    finally:
        value.runtime.close_all()


@pytest.mark.parametrize("scope", ["other-owner", "other-workspace"])
def test_uncomparable_global_live_writer_lease_is_not_spare_capacity(tmp_path, scope):
    setup = _valid_prepared(tmp_path)
    value = setup[0]
    try:
        with value.workflows.transaction() as connection:
            key = _history(connection, owner="other@example.test" if scope == "other-owner" else OWNER,
                           workspace="other-workspace" if scope == "other-workspace" else WORKSPACE)
            token = dispatch_token(key[0], key[2], key[3], key[4])
            connection.execute("INSERT INTO workflow_dispatches(owner_id,workspace_id,workflow_id,step_key,"
                "generation,token,payload_hash,target_key,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (*key, token, "f" * 64, NODE, value.clock(), value.clock()))
            connection.execute("INSERT INTO workflow_dag_writer_leases VALUES(?,?,?,?,?,?,?,?,?)",
                (key[0], key[1], "uncomparable-writer", 1, *key[2:], token, "isolated"))
            assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
            before = _snapshot(connection)
            with pytest.raises(WorkflowRepositoryError, match="^dag_fixed_test_live_lease_uncomparable$"):
                _admit(_review_service(setup), setup, connection)
            assert _snapshot(connection) == before
    finally:
        value.runtime.close_all()


def test_orphan_fixed_context_without_matching_lease_blocks_physical_reuse(tmp_path):
    setup = _valid_prepared(tmp_path)
    value, _facts, _claim, _registered, qualified, _capabilities = setup
    try:
        with value.workflows.transaction() as connection:
            key = _history(connection, owner="other@example.test")
            _context_row(connection, value, key=key, context_snapshot=b"orphan-context",
                         physical=qualified.physical_resource_key)
            assert connection.execute("SELECT count(*) FROM workflow_dag_writer_leases WHERE workflow_id=?",
                                      (key[2],)).fetchone()[0] == 0
            before = _snapshot(connection)
            with pytest.raises(WorkflowRepositoryError) as error:
                _admit(_review_service(setup), setup, connection)
            assert error.value.code in {"dag_fixed_test_physical_resource_busy",
                                        "dag_fixed_test_live_lease_uncomparable"}
            assert _snapshot(connection) == before
    finally:
        value.runtime.close_all()


def test_cross_scope_dispatch_and_context_mismatch_is_uncomparable(tmp_path):
    donor = _valid_prepared(tmp_path / "donor")
    donor_value = donor[0]
    donor_result = _admit(_review_service(donor), donor)
    target = _valid_prepared(tmp_path / "target")
    value = target[0]
    try:
        with value.workflows.transaction() as connection:
            key = _history(connection, owner="other@example.test")
            token = _context_row(connection, value, key=key,
                context_snapshot=donor_result.context.canonical_bytes,
                physical=target[4].physical_resource_key)
            connection.execute("INSERT INTO workflow_dag_writer_leases(owner_id,workspace_id,writer_ref_id,"
                "writer_ref_revision,workflow_id,step_key,generation,dispatch_token,state) VALUES(?,?,?,?,?,?,?,?,?)",
                (key[0], key[1], "uncomparable-writer", 1, *key[2:], token, "held"))
            before = _snapshot(connection)
            with pytest.raises(WorkflowRepositoryError, match="^dag_fixed_test_live_lease_uncomparable$"):
                _admit(_review_service(target), target, connection)
            assert _snapshot(connection) == before
    finally:
        value.runtime.close_all()
        donor_value.runtime.close_all()


def test_binding_catalog_limit_rolls_back_earlier_original_inserts(tmp_path, monkeypatch):
    import hub.infrastructure.workflow_fixed_test_admission as leaf

    setup = _valid_prepared(tmp_path)
    value = setup[0]
    try:
        with value.workflows.transaction() as connection:
            requirements, binding = _selected(setup, connection)
            key = _history(connection)
            connection.execute("INSERT INTO capability_reservations(owner_id,workspace_id,workflow_id,step_key,"
                "generation,target_key,state,created_at,updated_at) VALUES(?,?,?,?,?,?,'released',?,?)",
                (*key, NODE, value.clock(), value.clock()))
            connection.execute("INSERT INTO capability_step_bindings VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (*key, NODE, binding.snapshot, hashlib.sha256(binding.snapshot).hexdigest(), requirements.snapshot,
                 binding.memory_bytes, binding.disk_bytes, value.clock(), 1))
            monkeypatch.setattr(leaf, "MAX_BINDINGS", 1)
            assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
            before = _snapshot(connection)
            with pytest.raises(WorkflowRepositoryError, match="^capability_catalog_limit$"):
                _admit(_review_service(setup), setup, connection)
            assert connection.in_transaction and _snapshot(connection) == before
    finally:
        value.runtime.close_all()


@pytest.mark.parametrize("mutation", ["owner", "workspace", "step", "future", "expired", "subclass"])
def test_registration_and_qualification_scope_cannot_write_admission(tmp_path, mutation):
    setup = _valid_prepared(tmp_path)
    value, _facts, _claim, registered, qualified, _capabilities = setup
    changes = {}
    if mutation == "owner":
        changes["registration"] = replace(registered, owner_id="other@example.test")
    elif mutation == "workspace":
        changes["registration"] = replace(registered, workspace_id="other-workspace")
    elif mutation == "step":
        changes["registration"] = replace(registered, step_keys=("undeclared",))
    elif mutation == "future":
        changes["qualification"] = replace(qualified, qualified_at=value.clock() + 1)
    elif mutation == "expired":
        changes["qualification"] = replace(qualified, valid_until=value.clock())
    else:
        subclass = type("UntrustedQualificationSubclass", (type(qualified),), {})
        changes["qualification"] = subclass(**{field.name: getattr(qualified, field.name) for field in fields(qualified)})
    try:
        with value.workflows.transaction() as connection:
            before = _snapshot(connection)
            with pytest.raises(WorkflowRepositoryError):
                _admit(_review_service(setup, **changes), setup, connection)
            assert _snapshot(connection) == before
    finally:
        value.runtime.close_all()


def test_failed_final_leaf_insert_preserves_caller_prior_writes_and_original_writer(tmp_path):
    setup = _valid_prepared(tmp_path)
    value = setup[0]
    try:
        with value.workflows.transaction() as connection:
            connection.execute("UPDATE workflow_runs SET reason_code='caller-prior-write' WHERE workflow_id=?", (WORKFLOW,))
            before = _snapshot(connection)
            connection.set_authorizer(lambda action, name, *_rest:
                sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_INSERT and name == "workflow_fixed_test_contexts"
                else sqlite3.SQLITE_OK)
            try:
                with pytest.raises(WorkflowRepositoryError):
                    _admit(_review_service(setup), setup, connection)
            finally:
                connection.set_authorizer(None)
            assert connection.in_transaction and connection.row_factory is sqlite3.Row
            assert _snapshot(connection) == before
            assert connection.execute("SELECT reason_code FROM workflow_runs WHERE workflow_id=?", (WORKFLOW,)).fetchone()[0] == "caller-prior-write"
    finally:
        value.runtime.close_all()


def test_default_gate_and_explicit_reservation_have_no_external_execution_effects(tmp_path, monkeypatch):
    setup = _valid_prepared(tmp_path)
    value, facts, _claim, registered, qualified, capabilities = setup
    try:
        monkeypatch.setattr(value.commands, "enqueue", lambda *_args, **_kwargs: pytest.fail("Command side effect"))
        monkeypatch.setattr(value.runtime, "poll_once", lambda *_args, **_kwargs: pytest.fail("Node side effect"))
        monkeypatch.setattr(UsageRepository, "admit", lambda *_args, **_kwargs: pytest.fail("provider side effect"))
        monkeypatch.setattr(subprocess, "Popen", lambda *_args, **_kwargs: pytest.fail("subprocess side effect"))
        closed = WorkflowFixedTestAdmission(capabilities, registered,
            node_inputs=RegisteredNodeInputs(OWNER, WORKSPACE, NODE,
                ((registered.source_alias, registered.source_alias, ".tar"),)),
            sandbox_ref=facts.definition.steps[0].isolation.workspace_ref, qualification=qualified)
        with value.workflows.transaction() as connection:
            before = dict(_snapshot(connection))
            with pytest.raises(WorkflowRepositoryError, match="^dag_fixed_test_admission_disabled$"):
                _admit(closed, setup, connection)
            assert dict(_snapshot(connection)) == before
            result = _admit(_review_service(setup), setup, connection)
            assert result.execution_authorized is False
            after = dict(_snapshot(connection))
            for table in ("platform_commands", "platform_command_outbox", "runs", "messages", "platform_usage_events"):
                if table in before:
                    assert after[table] == before[table]
    finally:
        value.runtime.close_all()


def test_correctly_signed_receive_suffix_cannot_bypass_registered_node_input(tmp_path, monkeypatch):
    """A signed receive remains subject to the trusted registered source suffix."""
    signing_keys = {}
    signed = PlatformCommand.signed

    def capture(command, private_key):
        signing_keys[command.command_id] = private_key
        return signed(command, private_key)

    monkeypatch.setattr(PlatformCommand, "signed", capture)
    setup = _valid_prepared(tmp_path)
    value = setup[0]
    try:
        with value.workflows.transaction() as connection:
            # Establish a valid selection before the independent mutation.
            _selected(setup, connection)
            row = dict(connection.execute("SELECT * FROM platform_commands WHERE action='artifact.receive'").fetchone())
            arguments = json.loads(row["arguments"])
            assert arguments["suffix"] == ".tar"
            arguments["suffix"] = ".zip"
            row.update(arguments=arguments, args_hash=args_hash(arguments))
            connection.execute("UPDATE platform_commands SET arguments=?,args_hash=?,signature=? WHERE command_id=?",
                (json.dumps(arguments, sort_keys=True, separators=(",", ":")), row["args_hash"],
                 sign_command(row, signing_keys[row["command_id"]]), row["command_id"]))
            before = _snapshot(connection)
            with pytest.raises(WorkflowRepositoryError):
                _admit(_review_service(setup), setup, connection)
            assert _snapshot(connection) == before
    finally:
        value.runtime.close_all()
