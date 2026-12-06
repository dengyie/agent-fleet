"""Separate structural history data from the original reader20 authority.

The SQLite characterization below installs a controlled future storage footprint
for sibling A, while retaining the original parent reader20 marker. It covers
every original execution-footprint table plus the candidate fixed-context leaf;
it is not an atomic admission, authenticated Command/source receipt, Linux
qualification, production reader21, or permission to execute. The existing
prepared-only reader and writer must still reject sibling B without mutation.

After-admission preparation still needs an aggregate reader/migration path,
writer-compatible same-transaction context validation, a complete authenticated
admitted-authority collector, and a separate root-permitted candidate contract.
The original reader20 zero-footprint semantics cannot supply these authorities.
"""
from __future__ import annotations

from dataclasses import replace
import hashlib
import sqlite3

import pytest

from fleet_core.workflow.errors import WorkflowValidationError
from fleet_core.remote_workflow_test import remote_test_command_id
from fleet_core.workflow.identity import canonical_json, dispatch_token
from hub.domain.workflow_fixed_test import (
    DagFixedTestAdmittedHistory,
    DagFixedTestAuthorityLink,
    validate_preparation_candidate_with_structural_admitted_history,
)
from hub.domain.capability import NodePolicy
from hub.infrastructure.capability_repository import CapabilityRepository
from hub.infrastructure.platform_db import PlatformRepository
from hub.infrastructure.workflow_dag_execution_reader import WorkflowDagExecutionReader
from hub.infrastructure.workflow_dag_preparation_reader import WorkflowDagPreparationReader
from hub.infrastructure.workflow_repository import WorkflowRepositoryError
from tests.test_workflow_dag import definition, step
from tests.test_workflow_dag_preparation_repository import (
    candidate_for,
    freeze,
    logical,
    prepared_store,
)
from tests.test_workflow_repository import OWNER, WORKSPACE
from test_workflow_dag_fixed_test_contract import admitted
from test_workflow_dag_preparation_contract import _candidate_fixture
from test_workflow_fixed_test_schema import _install


_REQUIRED = (
    "capability_binding",
    "capability_reservation",
    "child_budget",
    "command",
    "dispatch",
    "fixed_context",
    "source_receipt",
    "writer_lease",
)


def _history(current, *, links: tuple[str, ...] = _REQUIRED) -> DagFixedTestAdmittedHistory:
    template = admitted()
    historical = replace(
        template,
        owner_id=current.scope.owner_id,
        workspace_id=current.scope.workspace_id,
        workflow_id=current.scope.workflow_id,
        workflow_revision=current.scope.workflow_revision,
        definition_digest=current.scope.definition_digest,
        step_key="unrelated",
        dispatch_token=dispatch_token(current.scope.owner_id, current.scope.workflow_id,
                                      "unrelated", template.generation),
    )
    token = historical.dispatch_token
    command_id = remote_test_command_id(token)
    identities = {
        "fixed_context": (historical.context_digest, historical.context_digest),
        "dispatch": (token, historical.dispatch_payload_hash),
        "child_budget": (
            hashlib.sha256(canonical_json({
                "owner_id": historical.owner_id,
                "workspace_id": historical.workspace_id,
                "workflow_id": historical.workflow_id,
                "step_key": historical.step_key,
                "generation": historical.generation,
            })).hexdigest(),
            historical.resolved_digest,
        ),
        "capability_reservation": (historical.node_id, historical.binding_digest),
        "capability_binding": (historical.binding_digest, historical.binding_digest),
        "writer_lease": (historical.physical_resource_key, historical.physical_resource_key),
        "command": (command_id, historical.binding_digest),
        "source_receipt": (historical.source_input.receive_receipt.grant_id,
                           historical.source_input.reference.source_bundle.sha256),
    }
    associations = tuple(
        DagFixedTestAuthorityLink(
            kind,
            historical.owner_id,
            historical.workspace_id,
            historical.workflow_id,
            historical.step_key,
            historical.generation,
            identities[kind][0],
            identities[kind][1],
        )
        for kind in links
    )
    root_digest = hashlib.sha256(canonical_json({
        "owner_id": current.scope.owner_id,
        "workspace_id": current.scope.workspace_id,
        "workflow_id": current.scope.workflow_id,
        "max_tokens": current.definition.budget.max_tokens,
        "max_requests": current.definition.budget.max_model_requests,
    })).hexdigest()
    return DagFixedTestAdmittedHistory(historical, root_digest, associations)


def test_sibling_candidate_can_be_validated_only_after_explicit_history_links():
    _frozen, current, candidate = _candidate_fixture()
    history = _history(current)

    result = validate_preparation_candidate_with_structural_admitted_history(
        candidate, current, admitted_history=(history,)
    )

    assert result is candidate


@pytest.mark.parametrize(
    "missing",
    ["fixed_context", "dispatch", "child_budget", "capability_reservation",
     "capability_binding", "writer_lease", "command", "source_receipt"],
)
def test_incomplete_admitted_identity_links_fail_closed(missing: str):
    _frozen, current, candidate = _candidate_fixture()
    history = _history(current, links=tuple(item for item in _REQUIRED if item != missing))

    with pytest.raises(WorkflowValidationError, match="dag_fixed_test_admitted_history_unclosed"):
        validate_preparation_candidate_with_structural_admitted_history(
            candidate, current, admitted_history=(history,)
        )


def test_admitted_generation_cannot_be_prepared_again_as_the_candidate():
    _frozen, current, candidate = _candidate_fixture()
    history = _history(current)
    same_step = replace(candidate, consumer=replace(candidate.consumer, step_key=history.context.step_key))

    with pytest.raises(WorkflowValidationError, match="dag_fixed_test_admitted_candidate_conflict"):
        validate_preparation_candidate_with_structural_admitted_history(
            same_step, current, admitted_history=(history,)
        )


def test_reader20_prepared_validator_keeps_its_zero_footprint_contract():
    _frozen, current, candidate = _candidate_fixture()
    # The new validator is a separate pure seam. It must not mutate the
    # execution facts or add an execution-authorized result field.
    before = canonical_json({"revision": current.scope.workflow_revision,
                             "dispatch_count": len(current.dispatches),
                             "budget_count": len(current.step_budgets),
                             "root": current.root_budget is not None})
    result = validate_preparation_candidate_with_structural_admitted_history(
        candidate, current, admitted_history=()
    )
    after = canonical_json({"revision": current.scope.workflow_revision,
                            "dispatch_count": len(current.dispatches),
                            "budget_count": len(current.step_budgets),
                            "root": current.root_budget is not None})

    assert result is candidate
    assert before == after
    assert not any(name in type(result).__annotations__ for name in
                   ("permit", "authorized", "execution_authorized"))


_EXECUTION_FOOTPRINT_TABLES = (
    "workflow_dispatches",
    "workflow_budget_reservations",
    "capability_reservations",
    "capability_step_bindings",
    "workflow_dag_writer_leases",
    "workflow_fixed_test_contexts",
)


def _transaction_snapshot(connection):
    """Observe all original rows and declarations through the caller snapshot."""
    tables = tuple(row[0] for row in connection.execute(
        "SELECT name FROM main.sqlite_master WHERE type='table' "
        "AND name NOT LIKE 'sqlite_%' ORDER BY name"))
    rows = {name: tuple(tuple(row) for row in connection.execute(
        f'SELECT rowid,* FROM main."{name}" ORDER BY rowid')) for name in tables}
    declarations = tuple(tuple(row) for row in connection.execute(
        "SELECT type,name,tbl_name,sql FROM main.sqlite_master ORDER BY name"))
    return rows, declarations


def _connection_state(connection):
    return (
        connection.in_transaction,
        connection.row_factory,
        connection.execute("PRAGMA foreign_keys").fetchone()[0],
        connection.execute("PRAGMA query_only").fetchone()[0],
        tuple(tuple(row) for row in connection.execute("PRAGMA database_list")),
    )


def _assert_sibling_footprint(connection, workflow_id):
    assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
    assert connection.execute("SELECT minimum_reader_version FROM workflow_schema_meta").fetchone()[0] == 20
    assert connection.execute("SELECT count(*) FROM workflow_dag_root_reservations "
                              "WHERE owner_id=? AND workflow_id=?", (OWNER, workflow_id)).fetchone()[0] == 1
    for table in _EXECUTION_FOOTPRINT_TABLES:
        actual = tuple(tuple(row) for row in connection.execute(
            f"SELECT step_key,generation FROM {table} WHERE owner_id=? AND workflow_id=?",
            (OWNER, workflow_id)))
        assert actual == (("a", 1),), table


def _future_sibling_footprint(tmp_path, *, prepare_b):
    """Seed table-presence evidence only; no production admission is fabricated."""
    repository, run, claim = prepared_store(tmp_path, graph=definition([step("a"), step("b")]))
    freeze(repository, claim, candidate_for(repository, run, key="a"))
    candidate = candidate_for(repository, run, key="b")
    if prepare_b:
        freeze(repository, claim, candidate)
        candidate = candidate_for(repository, run, key="b")
    current = WorkflowDagExecutionReader(repository).read(OWNER, run.workflow_id)
    a = next(row for row in current.steps if row.step_key == "a")
    template = admitted()
    context = replace(template, owner_id=OWNER, workspace_id=WORKSPACE,
        workflow_id=run.workflow_id, workflow_revision=current.scope.workflow_revision,
        definition_digest=run.definition_digest, step_key="a", producer_pins=(),
        resolved_digest=a.resolved_digest, dispatch_payload_hash=a.resolved_digest,
        admission_revision=current.scope.workflow_revision + 1,
        dispatch_token=dispatch_token(OWNER, run.workflow_id, "a", 1))
    # Initialize the real capability subsystem and policy parent so all seeded
    # footprint rows satisfy the original foreign keys. Snapshot payloads below
    # deliberately confer no capability/receipt authority.
    PlatformRepository(repository.db_path).upsert_node(OWNER, {"node_id": context.node_id})
    capabilities = CapabilityRepository(repository, boot_id="future-footprint-fixture")
    capabilities.init()
    capabilities.register_node(NodePolicy(OWNER, context.node_id, (WORKSPACE,), (), ()), now=103)
    with repository.transaction() as connection:
        _install(connection, context)
        connection.execute("UPDATE workflow_steps SET state='dispatching',target_key=?,"
            "active_deadline=163,wait_deadline=NULL WHERE owner_id=? AND workflow_id=? AND step_key='a'",
            (context.node_id, OWNER, run.workflow_id))
        connection.execute("INSERT INTO workflow_dag_root_reservations VALUES(?,?,?,?,?,?,?,?)",
            (OWNER, WORKSPACE, run.workflow_id, current.definition.budget.max_tokens,
             current.definition.budget.max_model_requests, 0, 0, "reserved"))
        connection.execute("INSERT INTO workflow_budget_reservations VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (OWNER, WORKSPACE, run.workflow_id, "a", 1, 0, 0, "reserved", None, None, None, 103, 103))
        connection.execute("INSERT INTO capability_reservations VALUES(?,?,?,?,?,?,?,?,?,?)",
            (OWNER, WORKSPACE, run.workflow_id, "a", 1, context.node_id, "held", None, 103, 103))
        connection.execute("INSERT INTO capability_step_bindings VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (OWNER, WORKSPACE, run.workflow_id, "a", 1, context.node_id, b"{}", context.binding_digest,
             b"{}", 0, 0, 103, context.admission_revision))
        connection.execute("INSERT INTO workflow_dag_writer_leases VALUES(?,?,?,?,?,?,?,?,?)",
            (OWNER, WORKSPACE, "fixture-writer-a", 1, run.workflow_id, "a", 1,
             context.dispatch_token, "held"))
        connection.execute("UPDATE workflow_runs SET revision=revision+1 WHERE owner_id=? AND workflow_id=?",
            (OWNER, run.workflow_id))
        _assert_sibling_footprint(connection, run.workflow_id)
        # The unchanged execution reader accepts this original database and
        # exposes the root and sibling A rows; reader20 preparation rejection
        # below therefore cannot be attributed to a malformed parent catalog.
        facts = WorkflowDagExecutionReader(repository).read(OWNER, run.workflow_id, connection=connection)
        assert facts.root_budget is not None
        assert tuple((row.step_key, row.generation) for row in facts.dispatches) == (("a", 1),)
        assert tuple((row.step_key, row.generation) for row in facts.step_budgets) == (("a", 1),)
    return repository, run, claim, replace(candidate, workflow_revision=context.admission_revision)


@pytest.mark.parametrize("method", ["read", "read_metadata"])
@pytest.mark.parametrize("query_only", [False, True])
@pytest.mark.parametrize("factory", [None, sqlite3.Row])
def test_original_reader20_rejects_prepared_b_after_future_a_footprint(
    tmp_path, monkeypatch, method, query_only, factory,
):
    repository, run, _claim, _candidate = _future_sibling_footprint(tmp_path, prepare_b=True)
    reader = WorkflowDagPreparationReader(repository)
    committed = logical(repository)
    with repository.transaction(write=False) as connection:
        connection.row_factory = factory
        if query_only:
            connection.execute("PRAGMA query_only=ON")
        before = _transaction_snapshot(connection), _connection_state(connection), connection.total_changes
        trace = []
        connection.set_trace_callback(trace.append)
        with monkeypatch.context() as patch:
            def no_second_connection(*_args, **_kwargs):
                raise AssertionError("reader reopened caller snapshot")
            patch.setattr(repository, "transaction", no_second_connection)
            patch.setattr(sqlite3, "connect", no_second_connection)
            with pytest.raises(WorkflowRepositoryError, match="^dag_preparation_facts_invalid$"):
                getattr(reader, method)(OWNER, run.workflow_id, step_key="b", generation=1,
                                        connection=connection)
        connection.set_trace_callback(None)
        assert (_transaction_snapshot(connection), _connection_state(connection), connection.total_changes) == before
        _assert_sibling_footprint(connection, run.workflow_id)
        assert trace and all(sql.lstrip().upper().startswith(("SELECT", "PRAGMA"))
                             and not (sql.lstrip().upper().startswith("PRAGMA") and "=" in sql)
                             for sql in trace)
    assert logical(repository) == committed


@pytest.mark.parametrize("caller_commits", [False, True])
def test_original_writer_rejects_b_and_preserves_future_a_footprint_in_caller_transaction(
    tmp_path, monkeypatch, caller_commits,
):
    repository, run, claim, candidate = _future_sibling_footprint(tmp_path, prepare_b=False)
    committed = logical(repository)
    with repository.transaction() as connection:
        # The caller's uncommitted change must survive the writer's savepoint
        # failure. The caller, not the failed writer, still owns commit/rollback.
        connection.execute("UPDATE workflow_runs SET next_poll_at=117 WHERE owner_id=? AND workflow_id=?",
                           (OWNER, run.workflow_id))
        before = _transaction_snapshot(connection), _connection_state(connection), connection.total_changes
        trace = []
        connection.set_trace_callback(trace.append)
        with monkeypatch.context() as patch:
            def no_second_connection(*_args, **_kwargs):
                raise AssertionError("writer reopened caller snapshot")
            patch.setattr(repository, "transaction", no_second_connection)
            patch.setattr(sqlite3, "connect", no_second_connection)
            with pytest.raises(WorkflowRepositoryError, match="^dag_preparation_facts_invalid$"):
                freeze(repository, claim, candidate, connection=connection)
        connection.set_trace_callback(None)
        assert (_transaction_snapshot(connection), _connection_state(connection), connection.total_changes) == before
        assert [sql for sql in trace if sql.upper().startswith(("SAVEPOINT", "ROLLBACK", "RELEASE"))] == [
            "SAVEPOINT workflow_operation", "ROLLBACK TO workflow_operation", "RELEASE workflow_operation"]
        assert not any(sql.upper().startswith(("INSERT", "UPDATE", "DELETE", "COMMIT", "BEGIN")) for sql in trace)
        _assert_sibling_footprint(connection, run.workflow_id)
        assert tuple(connection.execute("SELECT state,resolved_snapshot,resolved_digest FROM workflow_steps "
            "WHERE owner_id=? AND workflow_id=? AND step_key='b'", (OWNER, run.workflow_id)).fetchone()) == (
                "pending", None, None)
        if not caller_commits:
            connection.rollback()
            assert not connection.in_transaction
    after = logical(repository)
    if caller_commits:
        assert after != committed
        with repository.transaction(write=False) as connection:
            assert connection.execute("SELECT next_poll_at FROM workflow_runs WHERE owner_id=? AND workflow_id=?",
                (OWNER, run.workflow_id)).fetchone()[0] == 117
            assert _transaction_snapshot(connection) == before[0]
    else:
        assert after == committed
