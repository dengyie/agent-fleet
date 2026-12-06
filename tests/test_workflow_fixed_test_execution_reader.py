"""Bounded aggregate observations and fail-closed association mutations.

Original source preparation and signed receives back the controlled admission
fixture. None of these tests qualifies a physical sandbox or opens execution.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from hub.infrastructure.workflow_fixed_test_execution_reader import (
    WorkflowFixedTestAggregateError,
    read_admitted_candidate_in_writer,
)
from fleet_core.remote_workflow_test import remote_test_command_id
from test_workflow_fixed_test_schema import _context, _install


@pytest.fixture
def repository(tmp_path: Path):
    from test_workflow_repository import prepare_database
    return prepare_database(tmp_path / "platform.db")


def _install_leaf(repository, context):
    with repository.transaction() as connection:
        # The schema fixture owns the exact catalog installation and leaf
        # insertion.  Reusing it keeps this observer test independent of any
        # production migration or marker update.
        _install(connection, context)


def _call(repository, context, connection):
    from test_workflow_dag_fixed_test_contract import registration
    from fleet_core.artifact_receive import RegisteredNodeInputs
    return read_admitted_candidate_in_writer(connection, repository=repository,
        registration=registration(), node_inputs=RegisteredNodeInputs(
            context.owner_id, context.workspace_id, "node-a", (("source", "source", ".tar"),)),
        owner_id=context.owner_id, workflow_id=context.workflow_id,
        )


def test_leaf_without_parent_authorities_is_rejected_without_writes(repository):
    context = _context(repository)
    _install_leaf(repository, context)
    with repository.transaction() as connection:
        before_changes = connection.total_changes
        before_marker = connection.execute(
            "SELECT minimum_reader_version FROM workflow_schema_meta WHERE singleton=1").fetchone()[0]
        with pytest.raises(WorkflowFixedTestAggregateError, match="dag_fixed_test_aggregate_parent_unavailable"):
            _call(repository, context, connection)
        assert connection.total_changes == before_changes
        assert connection.in_transaction
        assert connection.execute(
            "SELECT minimum_reader_version FROM workflow_schema_meta WHERE singleton=1").fetchone()[0] == before_marker


def test_leaf_context_is_not_an_admission_even_when_schema_is_present(repository):
    context = _context(repository)
    _install_leaf(repository, context)
    with repository.transaction() as connection:
        # The fixture has a dispatch leaf only.  No root, budget, hold, binding,
        # lease, command, or terminal proof may be synthesized by this reader.
        with pytest.raises(WorkflowFixedTestAggregateError) as error:
            _call(repository, context, connection)
        assert error.value.code == "dag_fixed_test_aggregate_parent_unavailable"


def test_read_only_connection_is_rejected_before_leaf_read(repository):
    context = _context(repository)
    _install_leaf(repository, context)
    connection = sqlite3.connect(repository.db_path, isolation_level=None)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("BEGIN")
        connection.execute("PRAGMA query_only=ON")
        with pytest.raises(WorkflowFixedTestAggregateError, match="dag_fixed_test_aggregate_transaction_invalid"):
            _call(repository, context, connection)
    finally:
        connection.close()


def test_leaf_schema_marker_and_catalog_remain_unchanged(repository):
    context = _context(repository)
    _install_leaf(repository, context)
    with repository.transaction() as connection:
        before = connection.execute(
            "SELECT name,sql FROM main.sqlite_master ORDER BY name").fetchall()
        with pytest.raises(WorkflowFixedTestAggregateError):
            _call(repository, context, connection)
        after = connection.execute(
            "SELECT name,sql FROM main.sqlite_master ORDER BY name").fetchall()
        assert [tuple(row) for row in after] == [tuple(row) for row in before]


def _complete_candidate(tmp_path, monkeypatch):
    """Original prepared source plus controlled preterminal associations.

    The original coordinator and authenticated receive writer create the source.
    The admission rows below are deliberately test-controlled, so this fixture
    does not claim a production admission or sandbox qualification.
    """
    import hashlib
    import json
    from dataclasses import fields
    from fleet_core.capability import SelectionRequirements, NodePolicy
    from fleet_core.capability_execution import CapabilityExecutionContext
    from fleet_core.control import generate_ed25519_keypair
    from fleet_core.platform_command import PlatformCommand
    from fleet_core.remote_workflow_test import remote_test_command_id
    from fleet_core.workflow.contract_types import CatalogRef
    from fleet_core.workflow.dag_fixed_test_contract import DagAdmittedTestContext
    from fleet_core.workflow.dag_fixed_test_codec import DagFixedTestRequest
    from fleet_core.workflow.identity import dispatch_token
    import test_workflow_dag_fixed_test_integration as original
    from test_workflow_fixed_test_candidate import ready, read

    private_key, public_key = generate_ed25519_keypair()
    with monkeypatch.context() as patch:
        patch.setattr(original, "generate_ed25519_keypair", lambda: (private_key, public_key))
        value, facts, claim, registered, qualified, candidate_reader = ready(tmp_path)
    try:
        capabilities = value.coordinator.capability_admission.capabilities
        template = CatalogRef(facts.definition.template_id, facts.definition.revision)
        capabilities.register_node(NodePolicy(facts.scope.owner_id, qualified.node_id,
            (facts.scope.workspace_id,), (template,), (CatalogRef("coding.test", 1),),
            slot_limit=1, input_aliases=("source",), residency_aliases=("private",),
            allowed_risks=("workspace_read",)), now=value.clock())
        offer = {"schema_version": 1, "offer_revision": 2,
            "capabilities": [{"id": "coding.test", "revision": 1}],
            "local_allowed_capabilities": [{"id": "coding.test", "revision": 1}],
            "os": "linux", "architecture": "x86_64", "software": {"python": "3.14.8"},
            "slots": 1, "memory_bytes": 2 << 30, "disk_bytes": 2 << 30,
            "observed_at": "2026-12-04T00:00:00Z", "health": "healthy"}
        capabilities.record_offer(facts.scope.owner_id, qualified.node_id,
            json.dumps(offer, sort_keys=True, separators=(",", ":")).encode(),
            credential_fingerprint=value.fingerprint, now=value.clock())
        with value.workflows.transaction() as connection:
            candidate = read(value, facts, claim, qualified, candidate_reader, connection)
            step = facts.steps[0]
            from fleet_core.workflow.contract import parse_resolved
            resolved = parse_resolved(step.resolved_snapshot)
            requirements = SelectionRequirements(candidate.owner_id, candidate.workspace_id,
                template, "operator", "fixed-tests",
                resolved.contract.capability_requirements, candidate.resolved_digest,
                operating_systems=("linux",), memory_bytes=0, disk_bytes=0,
                max_active_seconds=30)
            # Configure the fixture's authorized graph template through the
            # original policy writer, then consume the original selector's
            # immutable TargetBinding.  The admission rows remain controlled.
            selection = capabilities._select(connection, requirements, now=value.clock(), node_id=qualified.node_id)
            assert selection.binding is not None, selection.exclusions
            binding = selection.binding
            token = dispatch_token(candidate.owner_id, candidate.workflow_id, candidate.step_key, candidate.generation)
            context = DagAdmittedTestContext(**{field.name: getattr(candidate, field.name) for field in fields(candidate)},
                admission_revision=candidate.workflow_revision + 1, dispatch_token=token,
                dispatch_payload_hash=candidate.resolved_digest, binding_digest=hashlib.sha256(binding.snapshot).hexdigest(),
                node_id=qualified.node_id, node_boot_id=qualified.node_boot_id, physical_resource_key=qualified.physical_resource_key,
                qualification_snapshot=qualified.canonical_bytes, architecture_revision=CatalogRef("dag-fixed-test-no-provider", 1))
            _install(connection, context)
            command = PlatformCommand.create(command_id=remote_test_command_id(token), owner_id=context.owner_id,
                target_node=context.node_id, resource_id=context.workspace_id, action="tool.workflow.test",
                arguments={**DagFixedTestRequest.from_context(context).payload(),
                    "_fleet_capability": json.loads(CapabilityExecutionContext("coding.test", "fixed-tests", binding).snapshot)},
                retry_class="manual_only", expires_at=200).signed(private_key)
            wire = command.as_dict()
            connection.execute("INSERT INTO platform_commands(command_id,owner_id,target_node,action,resource_id,arguments,"
                "retry_class,expires_at,args_hash,run_id,grant_id,signature,status,created_at,updated_at,idempotency_key) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (command.command_id, command.owner_id, command.target_node,
                command.action, command.resource_id, json.dumps(command.arguments, sort_keys=True, separators=(",", ":")),
                command.retry_class, command.expires_at, command.args_digest, None, None, command.signature, "queued", 104, 104, command.command_id))
            connection.execute("INSERT INTO platform_command_outbox(command_id,event_type,payload,state,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?)", (command.command_id, "command_queued", json.dumps({"command_id": command.command_id,
                "owner_id": command.owner_id, "target_node": command.target_node}, sort_keys=True, separators=(",", ":")), "pending", 104, 104))
            connection.execute("UPDATE workflow_dispatches SET stage='bound',binding_kind='external',binding_id=? WHERE token=?",
                               (command.command_id, token))
            connection.execute("UPDATE workflow_steps SET state='dispatching',active_deadline=134,wait_deadline=NULL WHERE workflow_id=?",
                               (context.workflow_id,))
            connection.execute("UPDATE workflow_runs SET revision=? WHERE workflow_id=?", (context.admission_revision, context.workflow_id))
            scope = (context.owner_id, context.workspace_id, context.workflow_id, context.step_key, context.generation)
            connection.execute("INSERT INTO workflow_dag_root_reservations VALUES(?,?,?,0,0,0,0,'reserved')", scope[:3])
            connection.execute("INSERT INTO workflow_budget_reservations VALUES(?,?,?,?,?,0,0,'reserved',NULL,NULL,NULL,104,104)", scope)
            connection.execute("INSERT INTO capability_reservations VALUES(?,?,?,?,?,?,'held',NULL,104,104)", (*scope, context.node_id))
            connection.execute("INSERT INTO capability_step_bindings VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", (*scope, context.node_id,
                binding.snapshot, context.binding_digest, requirements.snapshot, binding.memory_bytes, binding.disk_bytes, 104, context.admission_revision))
            declared = facts.definition.steps[0]
            connection.execute("INSERT INTO workflow_dag_writer_leases VALUES(?,?,?,?,?,?,?,?,?)", (context.owner_id, context.workspace_id,
                declared.isolation.workspace_ref.id, declared.isolation.workspace_ref.revision, context.workflow_id,
                context.step_key, context.generation, token, "held"))
            assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        # Keep the trusted registration alongside the controlled context for
        # callers that exercise the aggregate observer.
        node_inputs = value.coordinator.artifact_input_service.targets[
            (context.owner_id, context.workspace_id, context.node_id)]
        return value, context, registered, node_inputs
    except BaseException:
        value.runtime.close_all()
        raise


@pytest.mark.parametrize("factory", [None, sqlite3.Row])
def test_complete_original_source_associations_are_observed_without_authority(tmp_path, monkeypatch, factory):
    value, context, registered, node_inputs = _complete_candidate(tmp_path, monkeypatch)
    try:
        with value.workflows.transaction() as connection:
            connection.row_factory = factory
            before = connection.total_changes
            trace = []
            connection.set_trace_callback(trace.append)
            result = read_admitted_candidate_in_writer(connection, repository=value.workflows,
                registration=registered, node_inputs=node_inputs,
                owner_id=context.owner_id, workflow_id=context.workflow_id)
            connection.set_trace_callback(None)
            assert result.records[0].context == context
            assert result.workflow_revision == context.admission_revision
            assert result.execution_authorized is False
            assert result.terminal_receipt_authenticated is False
            assert result.physical_stop_verified is False
            assert result.zero_settlement_verified is False
            assert connection.total_changes == before and connection.in_transaction
            assert connection.row_factory is factory
            assert all(sql.lstrip().upper().startswith(("SELECT", "PRAGMA")) for sql in trace)
    finally:
        value.runtime.close_all()


@pytest.mark.parametrize("mutation", [
    "root-unknown", "root-settled", "child-tokens", "child-settled", "dispatch-stage", "dispatch-binding",
    "capability-released", "capability-digest", "lease-slot", "lease-released", "command-signature",
    "command-arguments", "command-terminal", "receive-result", "extra-footprint",
])
def test_each_authority_link_mutation_fails_closed_without_reader_writes(tmp_path, monkeypatch, mutation):
    value, context, registered, node_inputs = _complete_candidate(tmp_path, monkeypatch)
    try:
        with value.workflows.transaction() as connection:
            if mutation == "root-unknown":
                connection.execute("UPDATE workflow_dag_root_reservations SET settlement='unknown' WHERE workflow_id=?", (context.workflow_id,))
            elif mutation == "root-settled":
                connection.execute("UPDATE workflow_dag_root_reservations SET settlement='settled' WHERE workflow_id=?", (context.workflow_id,))
            elif mutation == "child-tokens":
                connection.execute("UPDATE workflow_budget_reservations SET reserved_tokens=1 WHERE workflow_id=?", (context.workflow_id,))
            elif mutation == "child-settled":
                connection.execute("UPDATE workflow_budget_reservations SET settlement='settled',charged_tokens=0,charged_requests=0 WHERE workflow_id=?", (context.workflow_id,))
            elif mutation == "dispatch-stage":
                connection.execute("UPDATE workflow_dispatches SET stage='intent' WHERE workflow_id=?", (context.workflow_id,))
            elif mutation == "dispatch-binding":
                connection.execute("UPDATE workflow_dispatches SET binding_id=? WHERE workflow_id=?", ("wrong-command", context.workflow_id))
            elif mutation == "capability-released":
                connection.execute("UPDATE capability_reservations SET state='released',release_evidence_digest=? WHERE workflow_id=?", ("a" * 64, context.workflow_id))
            elif mutation == "capability-digest":
                connection.execute("UPDATE capability_step_bindings SET digest=? WHERE workflow_id=?", ("b" * 64, context.workflow_id))
            elif mutation == "lease-slot":
                connection.execute("UPDATE workflow_dag_writer_leases SET writer_ref_id=? WHERE workflow_id=?", ("wrong-slot", context.workflow_id))
            elif mutation == "lease-released":
                connection.execute("UPDATE workflow_dag_writer_leases SET state='released' WHERE workflow_id=?", (context.workflow_id,))
            elif mutation == "command-signature":
                command_id = remote_test_command_id(context.dispatch_token)
                connection.execute("UPDATE platform_commands SET signature=? WHERE command_id=?", ("bad", command_id))
            elif mutation == "command-arguments":
                command_id = remote_test_command_id(context.dispatch_token)
                connection.execute("UPDATE platform_commands SET arguments=? WHERE command_id=?", ("{}", command_id))
            elif mutation == "command-terminal":
                connection.execute("UPDATE platform_commands SET status='succeeded',result='{}' WHERE command_id=?",
                                   (remote_test_command_id(context.dispatch_token),))
            elif mutation == "receive-result":
                receive_id = "receive-" + context.source_input.receive_receipt.grant_id
                connection.execute("UPDATE platform_commands SET result=? WHERE command_id=?", ("{}", receive_id))
            else:
                # Remove only the controlled leaf row.  The other footprint
                # tables then retain a key with no corresponding context.
                connection.execute("DELETE FROM workflow_fixed_test_contexts WHERE workflow_id=?", (context.workflow_id,))
            before = connection.total_changes
            with pytest.raises(WorkflowFixedTestAggregateError):
                read_admitted_candidate_in_writer(connection, repository=value.workflows,
                    registration=registered, node_inputs=node_inputs,
                    owner_id=context.owner_id, workflow_id=context.workflow_id)
            assert connection.total_changes == before
            assert connection.in_transaction
            connection.rollback()
    finally:
        value.runtime.close_all()


@pytest.mark.parametrize("column", ["grant_id", "result"])
@pytest.mark.parametrize("storage", ["empty", "blob", "oversized", "invalid-utf8"])
def test_malformed_nonnull_command_fields_cannot_become_absent(tmp_path, monkeypatch, column, storage):
    value, context, registered, node_inputs = _complete_candidate(tmp_path, monkeypatch)
    try:
        with value.workflows.transaction() as connection:
            expression, parameter = {"empty": ("?", ""), "blob": ("?", sqlite3.Binary(b"{}")),
                "oversized": ("?", "x" * 65537), "invalid-utf8": ("CAST(? AS TEXT)", sqlite3.Binary(b"\xff"))}[storage]
            connection.execute(f"UPDATE platform_commands SET {column}={expression} WHERE command_id=?",
                               (parameter, remote_test_command_id(context.dispatch_token)))
            before = connection.total_changes
            with pytest.raises(WorkflowFixedTestAggregateError):
                read_admitted_candidate_in_writer(connection, repository=value.workflows,
                    registration=registered, node_inputs=node_inputs,
                    owner_id=context.owner_id, workflow_id=context.workflow_id)
            assert connection.total_changes == before and connection.in_transaction
            connection.rollback()
    finally:
        value.runtime.close_all()


@pytest.mark.parametrize("table", ["workflow_dag_root_reservations", "workflow_budget_reservations",
    "capability_reservations", "capability_step_bindings", "workflow_dag_writer_leases", "workflow_fixed_test_contexts"])
def test_missing_each_required_footprint_fails_closed(tmp_path, monkeypatch, table):
    value, context, registered, node_inputs = _complete_candidate(tmp_path, monkeypatch)
    try:
        with value.workflows.transaction() as connection:
            if table == "capability_reservations":
                connection.execute("DELETE FROM capability_step_bindings WHERE workflow_id=?", (context.workflow_id,))
            connection.execute(f"DELETE FROM {table} WHERE workflow_id=?", (context.workflow_id,))
            assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
            before = connection.total_changes
            with pytest.raises(WorkflowFixedTestAggregateError):
                read_admitted_candidate_in_writer(connection, repository=value.workflows,
                    registration=registered, node_inputs=node_inputs,
                    owner_id=context.owner_id, workflow_id=context.workflow_id)
            assert connection.total_changes == before and connection.in_transaction
            connection.rollback()
    finally:
        value.runtime.close_all()


@pytest.mark.parametrize("mode", ["no-transaction", "foreign-keys-off", "attached", "temp", "other-main"])
def test_aggregate_requires_the_original_unshadowed_writer(repository, tmp_path, mode):
    context = _context(repository)
    database = tmp_path / "other.db" if mode == "other-main" else repository.db_path
    connection = sqlite3.connect(database, isolation_level=None)
    try:
        connection.execute("PRAGMA foreign_keys=ON")
        if mode == "foreign-keys-off":
            connection.execute("PRAGMA foreign_keys=OFF")
        if mode == "attached":
            connection.execute("ATTACH ':memory:' AS shadow")
        if mode == "temp":
            connection.execute("CREATE TEMP TABLE unrelated(value)")
        if mode != "no-transaction":
            connection.execute("BEGIN")
        before = connection.total_changes
        with pytest.raises(WorkflowFixedTestAggregateError, match="dag_fixed_test_aggregate_transaction_invalid"):
            _call(repository, context, connection)
        assert connection.total_changes == before
        assert connection.in_transaction is (mode != "no-transaction")
    finally:
        connection.close()


def test_observer_preserves_caller_rollback_and_never_opens_a_second_connection(tmp_path, monkeypatch):
    value, context, registered, node_inputs = _complete_candidate(tmp_path, monkeypatch)
    try:
        with value.workflows.transaction() as connection:
            initial = connection.execute("SELECT reason_code FROM workflow_runs WHERE workflow_id=?", (context.workflow_id,)).fetchone()[0]
            connection.execute("UPDATE workflow_runs SET reason_code='caller-pending' WHERE workflow_id=?", (context.workflow_id,))
            monkeypatch.setattr(value.workflows, "transaction", lambda **_kwargs: pytest.fail("second transaction"))
            before = connection.total_changes
            result = read_admitted_candidate_in_writer(connection, repository=value.workflows,
                registration=registered, node_inputs=node_inputs,
                owner_id=context.owner_id, workflow_id=context.workflow_id)
            assert result.records[0].context == context
            assert connection.total_changes == before and connection.in_transaction
            connection.rollback()
            assert connection.execute("SELECT reason_code FROM workflow_runs WHERE workflow_id=?", (context.workflow_id,)).fetchone()[0] == initial
    finally:
        value.runtime.close_all()


@pytest.mark.parametrize("mutation", ["owner", "workspace", "node", "alias", "suffix", "non-tuple", "duplicate-key"])
def test_original_input_registration_must_match_the_stored_receive(tmp_path, monkeypatch, mutation):
    from dataclasses import replace
    value, context, registered, node_inputs = _complete_candidate(tmp_path, monkeypatch)
    try:
        if mutation in {"owner", "workspace", "node"}:
            field = {"owner": "owner_id", "workspace": "workspace_id", "node": "node_id"}[mutation]
            changed = replace(node_inputs, **{field: "other"})
        elif mutation == "alias":
            changed = replace(node_inputs, aliases=(("source", "other", ".tar"),))
        elif mutation == "suffix":
            changed = replace(node_inputs, aliases=(("source", "source", ".zip"),))
        else:
            changed = replace(node_inputs)
            object.__setattr__(changed, "aliases", list(node_inputs.aliases) if mutation == "non-tuple"
                               else node_inputs.aliases + node_inputs.aliases)
        with value.workflows.transaction() as connection:
            before = connection.total_changes
            with pytest.raises(WorkflowFixedTestAggregateError):
                read_admitted_candidate_in_writer(connection, repository=value.workflows,
                    registration=registered, node_inputs=changed,
                    owner_id=context.owner_id, workflow_id=context.workflow_id)
            assert connection.total_changes == before and connection.in_transaction
    finally:
        value.runtime.close_all()


@pytest.mark.parametrize("mutation", ["historical-generation", "terminal-run", "step-kind", "uncovered-active-step"])
def test_full_original_history_cannot_hide_unread_associations(tmp_path, monkeypatch, mutation):
    value, context, registered, node_inputs = _complete_candidate(tmp_path, monkeypatch)
    try:
        with value.workflows.transaction() as connection:
            if mutation == "terminal-run":
                connection.execute("UPDATE workflow_runs SET execution_state='succeeded' WHERE workflow_id=?", (context.workflow_id,))
            elif mutation == "step-kind":
                connection.execute("UPDATE workflow_steps SET kind='implementation' WHERE workflow_id=?", (context.workflow_id,))
            else:
                row = dict(connection.execute("SELECT * FROM workflow_steps WHERE workflow_id=?", (context.workflow_id,)).fetchone())
                row.update(generation=2, is_current=0) if mutation == "historical-generation" else row.update(step_key="uncovered", position=1)
                connection.execute("INSERT INTO workflow_steps(" + ",".join(row) + ") VALUES("
                    + ",".join("?" for _key in row) + ")", tuple(row.values()))
            assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
            before = connection.total_changes
            with pytest.raises(WorkflowFixedTestAggregateError):
                read_admitted_candidate_in_writer(connection, repository=value.workflows,
                    registration=registered, node_inputs=node_inputs,
                    owner_id=context.owner_id, workflow_id=context.workflow_id)
            assert connection.total_changes == before and connection.in_transaction
            connection.rollback()
    finally:
        value.runtime.close_all()


def test_terminal_proof_is_not_authenticated_by_leaf_storage(tmp_path, monkeypatch):
    value, context, registered, node_inputs = _complete_candidate(tmp_path, monkeypatch)
    try:
        import hashlib
        import json
        from fleet_core.platform_command import canonical_command_bytes
        from fleet_core.workflow.contract_types import CatalogRef, ArtifactReference
        from fleet_core.workflow.dag_fixed_test_contract import DagFixedTestTerminalProof
        with value.workflows.transaction() as connection:
            command_id = remote_test_command_id(context.dispatch_token)
            command = dict(connection.execute(
                "SELECT command_id,target_node,action,resource_id,arguments,retry_class,expires_at,args_hash,run_id,grant_id "
                "FROM platform_commands WHERE command_id=?", (command_id,)).fetchone())
            command["arguments"] = json.loads(command["arguments"])
            command_digest = hashlib.sha256(canonical_command_bytes(command)).hexdigest()
            proof = DagFixedTestTerminalProof(1, command_id, command_digest, command["args_hash"],
                context.context_digest, context.dispatch_token, context.node_id, context.node_boot_id,
                context.physical_resource_key, context.qualification_digest, "c" * 64, "completed",
                (ArtifactReference("closed", "d" * 64, 1),), CatalogRef("dag-fixed-test-no-provider", 1), 0, 0)
            connection.execute("UPDATE workflow_fixed_test_contexts SET terminal_proof_snapshot=?,terminal_proof_digest=? WHERE workflow_id=?",
                               (proof.canonical_bytes, proof.proof_digest, context.workflow_id))
            with pytest.raises(WorkflowFixedTestAggregateError, match="dag_fixed_test_aggregate_terminal_unavailable"):
                read_admitted_candidate_in_writer(connection, repository=value.workflows,
                    registration=registered, node_inputs=node_inputs,
                    owner_id=context.owner_id, workflow_id=context.workflow_id)
            connection.rollback()
    finally:
        value.runtime.close_all()
