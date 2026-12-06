"""Default-off first admission on the original writer, without execution.

The original coordinator/Node receipt creates the prepared input. Only the
uninstalled leaf DDL and trusted qualification pin are fixture supplied. These
tests do not qualify Linux, register a production consumer, or open the release
gate; they exercise atomic occupancy before Commands creation.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import replace

import pytest
from test_workflow_dag_fixed_test_integration import (
    CAPABILITY,
    NODE,
    OWNER,
    STEP,
    WORKFLOW,
    WORKSPACE,
)
from test_workflow_fixed_test_candidate import ready
from test_workflow_fixed_test_schema import FIXTURE_DDL

from fleet_core.artifact_receive import RegisteredNodeInputs
from fleet_core.capability import NodePolicy
from fleet_core.workflow.contract_types import CatalogRef
from hub.infrastructure.workflow_repository import WorkflowRepositoryError


def _prepared(tmp_path, *, leaf=True):
    value, facts, claim, registered, qualified, _reader = ready(tmp_path)
    capabilities = value.coordinator.capability_admission.capabilities
    capabilities.register_node(NodePolicy(OWNER, NODE, (WORKSPACE,),
        (CatalogRef(facts.definition.template_id, facts.definition.revision),),
        (CAPABILITY,), slot_limit=1, input_aliases=(registered.source_alias,),
        residency_aliases=("private",), allowed_risks=("workspace_read",)), now=value.clock())
    offer = {"schema_version": 1, "offer_revision": 2,
        "capabilities": [{"id": CAPABILITY.id, "revision": 1}],
        "local_allowed_capabilities": [{"id": CAPABILITY.id, "revision": 1}],
        "os": "linux", "architecture": "x86_64", "software": {"python": "3.14.8"},
        "slots": 1, "memory_bytes": 2 << 30, "disk_bytes": 2 << 30,
        "observed_at": "2026-12-04T00:00:00Z", "health": "healthy"}
    capabilities.record_offer(OWNER, NODE, json.dumps(offer, sort_keys=True,
        separators=(",", ":")).encode(), credential_fingerprint=value.fingerprint, now=value.clock())
    if leaf:
        with value.workflows.transaction() as connection:
            for statement in FIXTURE_DDL:
                connection.execute(statement)
            connection.execute("INSERT INTO workflow_fixed_test_schema_meta VALUES(1,1,21)")
    return value, facts, claim, registered, qualified, capabilities


def _service(setup, *, enabled=True, **changes):
    from hub.infrastructure.workflow_fixed_test_admission import (
        WorkflowFixedTestAdmission,
    )

    _value, facts, _claim, registered, qualified, capabilities = setup
    node_inputs = RegisteredNodeInputs(OWNER, WORKSPACE, qualified.node_id,
        ((registered.source_alias, registered.source_alias, ".tar"),))
    return WorkflowFixedTestAdmission(capabilities, changes.get("registration", registered),
        sandbox_ref=facts.definition.steps[0].isolation.workspace_ref,
        qualification=changes.get("qualification", qualified), node_inputs=node_inputs,
        enabled=enabled)


def _admit(service, setup, connection=None):
    value, facts, claim, _registered, _qualified, _capabilities = setup
    return service.admit(claim, step_key=STEP, generation=1,
        expected_revision=facts.scope.workflow_revision, now=value.clock(), connection=connection)


def _snapshot(connection):
    names = ("workflow_runs", "workflow_steps", "workflow_events", "workflow_coordinator_owners",
        "workflow_dispatches", "workflow_budget_reservations", "workflow_dag_root_reservations",
        "workflow_dag_writer_leases", "capability_reservations", "capability_step_bindings",
        "workflow_fixed_test_contexts", "workflow_dag_edges", "platform_commands",
        "platform_command_outbox", "runs", "messages", "platform_usage_events")
    cursor = connection.cursor()
    cursor.row_factory = None
    try:
        tables = {row[0] for row in cursor.execute("SELECT name FROM main.sqlite_master WHERE type='table'")}
        return tuple((name, tuple(cursor.execute(f'SELECT * FROM main."{name}" ORDER BY rowid')))
            for name in names if name in tables)
    finally:
        cursor.close()


def test_explicit_first_admission_commits_original_occupancy_only(tmp_path):
    setup = _prepared(tmp_path)
    value, facts, _claim, registered, qualified, _capabilities = setup
    try:
        result = _admit(_service(setup), setup)
        assert result.execution_authorized is False
        assert result.context.registration_digest == registered.registration_digest
        assert result.context.qualification_digest == qualified.qualification_digest
        assert result.context.admission_revision == facts.scope.workflow_revision + 1
        assert result.intent.token == result.context.dispatch_token
        assert result.selection.binding.node_id == qualified.node_id
        with value.workflows.transaction(write=False) as connection:
            assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
            for table in ("workflow_dispatches", "workflow_budget_reservations", "workflow_dag_root_reservations",
                    "workflow_dag_writer_leases", "capability_reservations", "capability_step_bindings",
                    "workflow_fixed_test_contexts"):
                assert connection.execute(f"SELECT count(*) FROM main.{table} WHERE workflow_id=?", (WORKFLOW,)).fetchone()[0] == 1
            assert tuple(connection.execute("SELECT stage,binding_kind,binding_id,binding_run_id FROM workflow_dispatches WHERE token=?",
                (result.intent.token,)).fetchone()) == ("intent", None, None, None)
            assert tuple(connection.execute("SELECT reserved_tokens,reserved_requests,settlement,charged_tokens,charged_requests,child_request_id "
                "FROM workflow_budget_reservations WHERE workflow_id=?", (WORKFLOW,)).fetchone()) == (0, 0, "reserved", None, None, None)
            assert tuple(connection.execute("SELECT state,active_deadline,wait_deadline FROM workflow_steps WHERE workflow_id=?",
                (WORKFLOW,)).fetchone()) == ("dispatching", value.clock() + 30, None)
            assert connection.execute("SELECT count(*) FROM platform_commands WHERE action='tool.workflow.test'").fetchone()[0] == 0
            assert connection.execute("SELECT count(*) FROM runs").fetchone()[0] == 0
    finally:
        value.runtime.close_all()


def test_missing_leaf_schema_is_rejected_without_runtime_migration(tmp_path):
    setup = _prepared(tmp_path, leaf=False)
    value = setup[0]
    try:
        with value.workflows.transaction() as connection:
            before = _snapshot(connection)
            schema_before = tuple(tuple(row) for row in connection.execute(
                "SELECT name,sql FROM main.sqlite_master ORDER BY name"))
            with pytest.raises(WorkflowRepositoryError, match="^dag_fixed_test_schema_required$"):
                _admit(_service(setup), setup, connection)
            assert _snapshot(connection) == before
            assert tuple(tuple(row) for row in connection.execute(
                "SELECT name,sql FROM main.sqlite_master ORDER BY name")) == schema_before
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
])
def test_each_original_write_failure_rolls_back_all_occupancy(tmp_path, operation, table, column):
    setup = _prepared(tmp_path)
    value = setup[0]
    try:
        with value.workflows.transaction() as connection:
            before = _snapshot(connection)
            rejected = []

            def deny(action, name, field, _database, _trigger):
                if action == operation and name == table and (column is None or field == column):
                    rejected.append((action, name, field))
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK

            connection.set_authorizer(deny)
            with pytest.raises(WorkflowRepositoryError):
                _admit(_service(setup), setup, connection)
            connection.set_authorizer(None)
            assert rejected, (table, column)
            assert connection.in_transaction
            assert _snapshot(connection) == before
            assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        value.runtime.close_all()


@pytest.mark.parametrize("mutation", [
    "claim", "revision", "registration", "qualification-expired", "qualification-node",
    "receipt-result", "receipt-signature", "credential", "node", "workspace", "policy",
    "offer", "offer-boot", "pause", "cancel", "frozen", "root", "capacity-unknown",
])
def test_original_authority_mutations_fail_without_admission_writes(tmp_path, mutation):
    setup = _prepared(tmp_path)
    value, facts, claim, registered, qualified, capabilities = setup
    try:
        with value.workflows.transaction() as connection:
            if mutation == "claim":
                setup = (value, facts, replace(claim, epoch=claim.epoch + 1), registered, qualified, capabilities)
            elif mutation == "revision":
                setup = (value, replace(facts, scope=replace(facts.scope,
                    workflow_revision=facts.scope.workflow_revision + 1)), claim, registered, qualified, capabilities)
            elif mutation == "registration":
                setup = (value, facts, claim, replace(registered, definition_digest="f" * 64), qualified, capabilities)
            elif mutation == "qualification-expired":
                setup = (value, facts, claim, registered, replace(qualified, valid_until=value.clock()), capabilities)
            elif mutation == "qualification-node":
                setup = (value, facts, claim, registered, replace(qualified, node_id="other-node"), capabilities)
            elif mutation == "receipt-result":
                connection.execute("UPDATE platform_commands SET result='{}' WHERE action='artifact.receive'")
            elif mutation == "receipt-signature":
                connection.execute("UPDATE platform_commands SET signature=NULL WHERE action='artifact.receive'")
            elif mutation == "credential":
                connection.execute("UPDATE node_credentials SET enabled=0 WHERE node_id=?", (NODE,))
            elif mutation == "node":
                connection.execute("UPDATE nodes SET enabled=0 WHERE node_id=?", (NODE,))
            elif mutation == "workspace":
                connection.execute("UPDATE workspaces SET enabled=0 WHERE workspace_id=?", (WORKSPACE,))
            elif mutation == "policy":
                row = connection.execute("SELECT snapshot FROM capability_node_policies WHERE owner_id=? AND node_id=?", (OWNER, NODE)).fetchone()
                replacement = replace(NodePolicy.from_snapshot(bytes(row[0])), templates=(CatalogRef("other-template", 1),))
                import hashlib

                connection.execute("UPDATE capability_node_policies SET snapshot=?,digest=? WHERE owner_id=? AND node_id=?",
                    (replacement.snapshot, hashlib.sha256(replacement.snapshot).hexdigest(), OWNER, NODE))
            elif mutation == "offer":
                connection.execute("UPDATE capability_node_offers SET received_at=? WHERE owner_id=? AND node_id=?",
                    (value.clock() + 1, OWNER, NODE))
            elif mutation == "offer-boot":
                capabilities._startup_sequence = 9007199254740991
            elif mutation in ("pause", "cancel"):
                connection.execute(f"UPDATE workflow_runs SET {mutation}_requested=1 WHERE workflow_id=?", (WORKFLOW,))
            elif mutation == "frozen":
                connection.execute("UPDATE workflow_schema_meta SET admission_mode='frozen'")
            elif mutation == "root":
                connection.execute("INSERT INTO workflow_dag_root_reservations VALUES(?,?,?,0,0,0,0,'reserved')",
                    (OWNER, WORKSPACE, WORKFLOW))
            elif mutation == "capacity-unknown":
                # An original v1 workflow row with an unclosed legacy hold is
                # a real globally occupied Node, even without a known binding.
                from test_workflow_repository import registered as v1_definition

                value.workflows.create_or_get(OWNER, WORKSPACE, "legacy-held", client_token="legacy-held",
                    definition=v1_definition(), now=value.clock(), connection=connection)
                connection.execute("INSERT INTO capability_reservations(owner_id,workspace_id,workflow_id,step_key,generation,target_key,created_at,updated_at) "
                    "VALUES(?,?,?,'develop',1,?,?,?)", (OWNER, WORKSPACE, "legacy-held", NODE, value.clock(), value.clock()))
            before = _snapshot(connection)
            with pytest.raises(WorkflowRepositoryError):
                _admit(_service(setup), setup, connection)
            assert _snapshot(connection) == before
    finally:
        value.runtime.close_all()


@pytest.mark.parametrize("factory", [None, lambda cursor, row: dict(zip([item[0] for item in cursor.description], row))])
def test_unfamiliar_row_factory_is_a_typed_rejection(tmp_path, factory):
    setup = _prepared(tmp_path)
    value = setup[0]
    try:
        with value.workflows.transaction() as connection:
            before = _snapshot(connection)
            connection.row_factory = factory
            with pytest.raises(WorkflowRepositoryError, match="^dag_fixed_test_admission_transaction_invalid$"):
                _admit(_service(setup), setup, connection)
            assert connection.row_factory is factory
            assert _snapshot(connection) == before
    finally:
        value.runtime.close_all()


@pytest.mark.parametrize("mutation", ["text-factory", "attach", "temp", "query-only"])
def test_nonoriginal_writer_namespace_and_factories_are_rejected(tmp_path, mutation):
    setup = _prepared(tmp_path)
    value = setup[0]
    try:
        with value.workflows.transaction() as connection:
            before = _snapshot(connection)
            if mutation == "text-factory":
                connection.text_factory = bytes
            elif mutation == "attach":
                connection.execute("ATTACH DATABASE ':memory:' AS foreign_authority")
            elif mutation == "temp":
                connection.execute("CREATE TEMP TABLE workflow_authority_shadow(value)")
            elif mutation == "query-only":
                connection.execute("PRAGMA query_only=ON")
            with pytest.raises(WorkflowRepositoryError, match="^dag_fixed_test_admission_transaction_invalid$"):
                _admit(_service(setup), setup, connection)
            connection.text_factory = str
            connection.execute("PRAGMA query_only=OFF")
            assert _snapshot(connection) == before
    finally:
        value.runtime.close_all()


def test_first_admission_rejects_existing_live_lease_without_comparable_context(tmp_path):
    setup = _prepared(tmp_path)
    value = setup[0]
    try:
        with value.workflows.transaction() as connection:
            from test_workflow_repository import registered as v1_definition

            from fleet_core.workflow.identity import dispatch_token

            value.workflows.create_or_get(OWNER, WORKSPACE, "other-live", client_token="other-live",
                definition=v1_definition(), now=value.clock(), connection=connection)
            token = dispatch_token(OWNER, "other-live", "develop", 1)
            connection.execute("INSERT INTO workflow_dispatches(owner_id,workspace_id,workflow_id,step_key,generation,token,"
                "payload_hash,target_key,created_at,updated_at) VALUES(?,?,?,'develop',1,?,?,?,1,1)",
                (OWNER, WORKSPACE, "other-live", token, "0" * 64, "unrelated-node"))
            connection.execute("INSERT INTO workflow_dag_writer_leases VALUES(?,?,?,?,?,?,?,?,?)",
                (OWNER, WORKSPACE, "other-alias", 1, "other-live", "develop", 1, token, "held"))
            assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
            before = _snapshot(connection)
            with pytest.raises(WorkflowRepositoryError, match="^dag_fixed_test_live_lease_uncomparable$"):
                _admit(_service(setup), setup, connection)
            assert _snapshot(connection) == before
    finally:
        value.runtime.close_all()


def test_replay_is_explicitly_refused_and_keeps_original_occupancy(tmp_path):
    setup = _prepared(tmp_path)
    value = setup[0]
    try:
        first = _admit(_service(setup), setup)
        setup = (value, replace(setup[1], scope=replace(setup[1].scope,
            workflow_revision=first.context.admission_revision)), *setup[2:])
        with value.workflows.transaction() as connection:
            before = _snapshot(connection)
            with pytest.raises(WorkflowRepositoryError, match="^dag_fixed_test_candidate_conflict$"):
                _admit(_service(setup), setup, connection)
            assert _snapshot(connection) == before
    finally:
        value.runtime.close_all()


def test_gate_defaults_closed_without_any_writer_changes(tmp_path):
    from hub.infrastructure.workflow_fixed_test_admission import (
        WorkflowFixedTestAdmission,
    )

    setup = _prepared(tmp_path)
    value, facts, _claim, registered, qualified, capabilities = setup
    try:
        node_inputs = RegisteredNodeInputs(OWNER, WORKSPACE, NODE,
            ((registered.source_alias, registered.source_alias, ".tar"),))
        service = WorkflowFixedTestAdmission(capabilities, registered,
            sandbox_ref=facts.definition.steps[0].isolation.workspace_ref, qualification=qualified,
            node_inputs=node_inputs)
        with value.workflows.transaction() as connection:
            before = _snapshot(connection)
            with pytest.raises(WorkflowRepositoryError, match="^dag_fixed_test_admission_disabled$"):
                _admit(service, setup, connection)
            assert _snapshot(connection) == before
    finally:
        value.runtime.close_all()


def test_caller_writer_is_used_and_caller_rollback_reverts_every_occupancy(tmp_path, monkeypatch):
    setup = _prepared(tmp_path)
    value = setup[0]
    service = _service(setup)
    try:
        with value.workflows.transaction() as connection:
            before = _snapshot(connection)
            names_before = tuple(tuple(row) for row in connection.execute("PRAGMA database_list"))
            original_factory, original_text = connection.row_factory, connection.text_factory
            monkeypatch.setattr(value.workflows, "transaction", lambda **kwargs: pytest.fail("second connection"))
            trace = []
            connection.set_trace_callback(trace.append)
            _admit(service, setup, connection)
            connection.set_trace_callback(None)
            assert connection.in_transaction
            assert connection.row_factory is original_factory and connection.text_factory is original_text
            assert tuple(tuple(row) for row in connection.execute("PRAGMA database_list")) == names_before
            assert not any("temp.sqlite" in sql.lower() for sql in trace)
            connection.rollback()
            connection.execute("BEGIN IMMEDIATE")
            assert _snapshot(connection) == before
    finally:
        value.runtime.close_all()
