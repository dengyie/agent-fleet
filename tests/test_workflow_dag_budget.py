"""All-history budget prechecks never write admission or zero settlement."""
from __future__ import annotations

import hashlib
import sqlite3
from dataclasses import replace

import pytest

from fleet_core.workflow.contract_types import AuthorizedInputs, CatalogRef
from fleet_core.workflow.dag_resolver import DagCurrentStep, resolve_dag_contract
from fleet_core.workflow.identity import dispatch_token
from hub.domain.workflow_dag_budget import DagBudgetInventory, project_dag_budget
from hub.domain.workflow_dag_execution_facts import (
    DagDispatchFact,
    DagExecutionScope,
    DagRootBudgetFact,
    DagStepBudgetFact,
)
from hub.domain.workflow_dag_preparation import DagGenerationRef, DagGenerationRow
from hub.domain.workflow_errors import WorkflowValidationError
from hub.domain.workflow_records import WorkflowStepRecord
from hub.infrastructure.workflow_dag_budget import WorkflowDagBudgetReader
from hub.infrastructure.workflow_repository import WorkflowRepositoryError
from tests.test_workflow_dag import definition, parse, step
from tests.test_workflow_dag_execution_reader import stored
from tests.test_workflow_repository import OWNER

_MAX = 9007199254740991


def inventory(*, keys=("a", "b"), generations=1, tokens=100, requests=10):
    data = definition([step(key) for key in keys])
    data["budget"] = {"max_tokens": min(_MAX, tokens * len(keys)),
                      "max_model_requests": min(_MAX, requests * len(keys))}
    for declared in data["steps"]:
        declared["contract"]["budget"].update(
            max_tokens=tokens, max_model_requests=requests, max_generations=max(generations, 3))
    graph = parse(data)
    scope = DagExecutionScope("owner", "workspace", "workflow", hashlib.sha256(graph.snapshot).hexdigest(), 1)
    rows = tuple(DagGenerationRow(DagGenerationRef(scope.owner_id, scope.workspace_id,
        scope.workflow_id, declared.step_key, generation), position, generation == generations,
        WorkflowStepRecord(declared.step_key, generation, declared.kind, "pending", None, None, None,
                           contract_snapshot=declared.contract.snapshot))
        for position, declared in enumerate(graph.steps) for generation in range(1, generations + 1))
    return DagBudgetInventory(scope, graph, rows, None, (), (), ())


def child(value, key="a", generation=1, *, reserved=(10, 1), charged=(None, None),
          settlement="reserved", check=False):
    resolved = resolve_dag_contract(value.definition,
        AuthorizedInputs(value.scope.owner_id, value.scope.workspace_id, key, CatalogRef("executor", 1), ()),
        current_steps=tuple(DagCurrentStep(item.identity.step_key, item.identity.generation, item.step.state)
                            for item in value.generations if item.is_current), current_outputs=()).resolved
    rows = tuple(replace(item, step=replace(item.step, state="running", resolved_snapshot=resolved.snapshot,
        resolved_digest=resolved.digest, target_key="target", dispatch_stage="intent"))
        if (item.identity.step_key, item.identity.generation) == (key, generation) else item
        for item in value.generations)
    budget = DagStepBudgetFact(key, generation, any(item.is_current for item in rows
        if (item.identity.step_key, item.identity.generation) == (key, generation)),
        *reserved, settlement, *charged, None)
    dispatch = DagDispatchFact(key, generation, dispatch_token(value.scope.owner_id,
        value.scope.workflow_id, key, generation), resolved.digest, "intent", "target", None)
    root = value.root_budget or DagRootBudgetFact(value.definition.budget.max_tokens,
        value.definition.budget.max_model_requests, 0, 0, "reserved")
    active = value.active_checks + ((DagGenerationRef(value.scope.owner_id, value.scope.workspace_id,
        value.scope.workflow_id, key, generation),) if check else ())
    return replace(value, generations=rows, root_budget=root,
        step_budgets=tuple(sorted(value.step_budgets + (budget,), key=lambda item: (item.step_key, item.generation))),
        dispatches=tuple(sorted(value.dispatches + (dispatch,), key=lambda item: (item.step_key, item.generation))),
        active_checks=active)


def decision(value, *, key="b", generation=1, tokens=0, requests=0):
    return project_dag_budget(value, step_key=key, generation=generation,
                              reserve_tokens=tokens, reserve_requests=requests)


def test_pristine_first_root_is_a_read_only_proposal():
    result = decision(inventory())
    assert result.budget_available and result.reason_code is None
    assert (result.root_used_tokens, result.root_used_requests) == (0, 0)
    assert result.first_root and not result.existing_reservation
    assert result.execution_authorized is False


def test_root_charge_is_not_added_to_all_history_child_occupancy():
    value = child(inventory(), settlement="settled", charged=(7, 1))
    value = replace(value, root_budget=replace(value.root_budget, charged_tokens=7, charged_requests=1))
    result = decision(value, tokens=5, requests=1)
    assert result.budget_available
    assert (result.root_used_tokens, result.root_used_requests) == (7, 1)
    assert [(item.step_key, item.tokens, item.requests) for item in result.step_occupancy] == [("a", 7, 1), ("b", 0, 0)]


def test_every_generation_and_sibling_counts_toward_root_and_step_limits():
    value = child(inventory(generations=2), generation=1, reserved=(60, 4))
    value = child(value, generation=2, reserved=(30, 3))
    result = decision(value, key="a", generation=2, tokens=11, requests=1)
    assert not result.budget_available and result.reason_code == "dag_budget_reservation_conflict"
    assert result.root_used_tokens == 90
    result = decision(value, key="b", generation=2, tokens=100, requests=10)
    assert result.budget_available and result.root_used_tokens == 90
    value = child(value, key="b", generation=1, reserved=(100, 10))
    result = decision(value, key="b", generation=2, tokens=11, requests=1)
    assert not result.budget_available and result.reason_code == "dag_budget_step_exhausted"
    assert result.root_used_tokens == 190


@pytest.mark.parametrize("charge", [None, 3, 20])
def test_unknown_nullable_charge_is_counted_and_refuses_budget_precheck(charge):
    value = child(inventory(), settlement="unknown", charged=(charge, None))
    result = decision(value)
    assert (result.root_used_tokens, result.root_used_requests) == (max(10, charge or 0), 1)
    assert not result.budget_available and result.reason_code == "dag_budget_unknown"


def test_dirty_settled_sibling_refuses_before_new_budget():
    value = child(inventory(), settlement="settled", charged=(7, 1), check=True)
    value = replace(value, root_budget=replace(value.root_budget, charged_tokens=7, charged_requests=1))
    result = decision(value)
    assert not result.budget_available and result.reason_code == "dag_budget_dirty"
    assert result.root_used_tokens == 7


@pytest.mark.parametrize("corrupt", ["missing-root", "extra-root", "missing-dispatch", "missing-child", "history-gap"])
def test_partial_root_child_dispatch_or_history_never_looks_pristine(corrupt):
    value = child(inventory(generations=2))
    if corrupt == "missing-root":
        value = replace(value, root_budget=None)
    elif corrupt == "extra-root":
        value = replace(value, step_budgets=(), dispatches=())
    elif corrupt == "missing-dispatch":
        value = replace(value, dispatches=())
    elif corrupt == "missing-child":
        value = replace(value, step_budgets=())
    else:
        value = replace(value, generations=tuple(item for item in value.generations
            if (item.identity.step_key, item.identity.generation) != ("b", 1)))
    with pytest.raises(WorkflowValidationError, match="dag_budget_inventory_invalid"):
        decision(value, generation=2)


@pytest.mark.parametrize("generation", [1, 2], ids=["history", "current"])
@pytest.mark.parametrize("state", [
    "dispatching", "running", "waiting_external", "cancelling", "unknown", "succeeded",
])
def test_executed_generation_cannot_lose_its_entire_budget_dispatch_footprint(generation, state):
    value = child(inventory(generations=2), generation=generation)
    rows = tuple(replace(row, step=replace(row.step, state=state, dispatch_stage=None))
        if (row.identity.step_key, row.identity.generation) == ("a", generation) else row
        for row in value.generations)
    damaged = replace(value, generations=rows, root_budget=None, step_budgets=(), dispatches=())
    with pytest.raises(WorkflowValidationError, match="dag_budget_inventory_invalid"):
        decision(damaged, generation=2)


@pytest.mark.parametrize("generation", [1, 2], ids=["history", "current"])
@pytest.mark.parametrize("state", ["waiting_node", "waiting_approval", "paused", "failed", "cancelled"])
def test_admitted_deadline_retains_footprint_requirement_in_ambiguous_states(generation, state):
    value = child(inventory(generations=2), generation=generation)
    rows = tuple(replace(row, step=replace(row.step, state=state, dispatch_stage=None, active_deadline=120))
        if (row.identity.step_key, row.identity.generation) == ("a", generation) else row
        for row in value.generations)
    damaged = replace(value, generations=rows, root_budget=None, step_budgets=(), dispatches=())
    with pytest.raises(WorkflowValidationError, match="dag_budget_inventory_invalid"):
        decision(damaged, generation=2)


@pytest.mark.parametrize("generation", [1, 2], ids=["history", "current"])
@pytest.mark.parametrize("state", ["pending", "ready", "waiting_node", "waiting_approval", "paused", "failed", "cancelled"])
def test_unadmitted_generation_may_have_no_execution_footprint(generation, state):
    value = child(inventory(generations=2), generation=generation)
    rows = tuple(replace(row, step=replace(row.step, state=state, dispatch_stage=None))
        if (row.identity.step_key, row.identity.generation) == ("a", generation) else row
        for row in value.generations)
    result = decision(replace(value, generations=rows, root_budget=None, step_budgets=(), dispatches=()), generation=2)
    assert result.budget_available and result.first_root
    assert result.root_used_tokens == result.root_used_requests == 0


def test_exact_existing_budget_envelope_is_not_reserved_twice():
    value = child(inventory())
    result = decision(value, key="a", tokens=10, requests=1)
    assert result.budget_available and result.existing_reservation
    assert not result.first_root and result.root_used_tokens == 10
    assert result.execution_authorized is False


@pytest.mark.parametrize("field,value", [("reserve_tokens", True), ("reserve_requests", -1), ("generation", True)])
def test_candidate_scalars_are_exact_safe_integers(field, value):
    values = {"step_key": "b", "generation": 1, "reserve_tokens": 0, "reserve_requests": 0}
    values[field] = value
    with pytest.raises(WorkflowValidationError, match="dag_budget_candidate_invalid"):
        project_dag_budget(inventory(), **values)


def test_python_safe_integer_overflow_never_returns_partial_sum():
    value = child(inventory(keys=("a",), generations=2, tokens=_MAX, requests=1),
                  generation=1, reserved=(_MAX, 0))
    value = child(value, generation=2, reserved=(1, 0))
    with pytest.raises(WorkflowValidationError, match="dag_budget_overflow"):
        decision(value, key="a", generation=2, tokens=1)


def precheck(reader, run, connection):
    return reader.precheck(OWNER, run.workflow_id, step_key="n00", generation=1,
                           reserve_tokens=0, reserve_requests=0, connection=connection)


def test_adapter_uses_same_uncommitted_connection_and_only_reads(tmp_path, monkeypatch):
    repo, run, _ = stored(tmp_path, 1)
    reader = WorkflowDagBudgetReader(repo)
    with repo.transaction() as connection:
        before = connection.total_changes
        old_factory = connection.row_factory
        trace = []
        connection.set_trace_callback(trace.append)
        monkeypatch.setattr(repo, "transaction", lambda *args, **kwargs: pytest.fail("opened another connection"))
        result = precheck(reader, run, connection)
        connection.set_trace_callback(None)
        assert result.budget_available and result.first_root
        assert connection.total_changes == before and connection.in_transaction
        assert connection.row_factory is old_factory
        assert all(sql.lstrip().upper().startswith(("SELECT", "PRAGMA")) for sql in trace)


@pytest.mark.parametrize("kind", ["no-transaction", "wrong-main", "foreign-keys-off", "query-only", "temp-shadow", "attached"])
def test_adapter_rejects_unsafe_connection_without_mutation(tmp_path, kind):
    repo, run, _ = stored(tmp_path, 1)
    path = tmp_path / "other.db" if kind == "wrong-main" else repo.db_path
    with sqlite3.connect(path, isolation_level=None) as connection:
        if kind != "foreign-keys-off":
            connection.execute("PRAGMA foreign_keys=ON")
        if kind == "temp-shadow":
            connection.execute("CREATE TEMP TABLE workflow_steps(value TEXT)")
        if kind == "attached":
            connection.execute("ATTACH DATABASE ':memory:' AS other")
        if kind != "no-transaction":
            connection.execute("BEGIN IMMEDIATE")
        if kind == "query-only":
            connection.execute("PRAGMA query_only=ON")
        changes, transaction = connection.total_changes, connection.in_transaction
        with pytest.raises(WorkflowRepositoryError, match="dag_budget_transaction_invalid"):
            precheck(WorkflowDagBudgetReader(repo), run, connection)
        assert connection.total_changes == changes and connection.in_transaction is transaction


def test_adapter_detects_wrong_workspace_before_any_scope_filtered_join(tmp_path):
    repo, run, _ = stored(tmp_path, 1)
    with sqlite3.connect(repo.db_path) as connection:
        connection.execute("UPDATE workflow_steps SET workspace_id='other' WHERE workflow_id=?", (run.workflow_id,))
    with repo.transaction() as connection, pytest.raises(WorkflowRepositoryError, match="dag_budget_inventory_invalid"):
        precheck(WorkflowDagBudgetReader(repo), run, connection)


def _budget_slot_cases():
    from dataclasses import fields

    sample = child(inventory(), check=True)
    paths = [(), ("scope",), ("definition",), ("definition", "steps", 0),
             ("definition", "steps", 0, "contract"), ("definition", "steps", 0, "contract", "budget"),
             ("generations", 0), ("generations", 0, "identity"), ("generations", 0, "step"),
             ("root_budget",), ("step_budgets", 0), ("dispatches", 0), ("active_checks", 0)]
    for path in paths:
        target = sample
        for key in path:
            target = target[key] if type(key) is int else getattr(target, key)
        for field in fields(target):
            yield pytest.param(path, field.name, id=".".join(map(str, path + (field.name,))))


@pytest.mark.parametrize("path,field", tuple(_budget_slot_cases()))
def test_budget_missing_frozen_slots_always_return_typed_validation(path, field):
    from copy import deepcopy

    value = deepcopy(child(inventory(), check=True))
    target = value
    for key in path:
        target = target[key] if type(key) is int else getattr(target, key)
    object.__delattr__(target, field)
    with pytest.raises(WorkflowValidationError):
        decision(value)


@pytest.mark.parametrize("kind", ["step-generation-bool", "budget-generation-bool", "dispatch-generation-bool",
                                 "check-generation-bool", "duplicate-check", "invalid-step-state",
                                 "resolved-bytes-conflict", "root-settled-with-live-child"])
def test_budget_rejects_invalid_history_and_association_types(kind):
    value = child(inventory(), check=kind in {"check-generation-bool", "duplicate-check"})
    if kind == "step-generation-bool":
        row = value.generations[0]
        value = replace(value, generations=(replace(row, step=replace(row.step, generation=True)),) + value.generations[1:])
    elif kind == "budget-generation-bool":
        value = replace(value, step_budgets=(replace(value.step_budgets[0], generation=True),))
    elif kind == "dispatch-generation-bool":
        value = replace(value, dispatches=(replace(value.dispatches[0], generation=True),))
    elif kind == "check-generation-bool":
        value = replace(value, active_checks=(replace(value.active_checks[0], generation=True),))
    elif kind == "duplicate-check":
        value = replace(value, active_checks=value.active_checks * 2)
    elif kind in {"invalid-step-state", "resolved-bytes-conflict"}:
        row = value.generations[0]
        changes = {"state": "not-a-state"} if kind == "invalid-step-state" else {"resolved_snapshot": b"{}"}
        value = replace(value, generations=(replace(row, step=replace(row.step, **changes)),) + value.generations[1:])
    else:
        value = replace(value, root_budget=replace(value.root_budget, settlement="settled"))
    with pytest.raises(WorkflowValidationError):
        decision(value)


def test_root_unknown_and_any_sibling_overrun_block_new_reservation():
    value = child(inventory(), settlement="settled", charged=(7, 1))
    value = replace(value, root_budget=replace(value.root_budget, settlement="unknown", charged_tokens=7, charged_requests=1))
    result = decision(value)
    assert not result.budget_available and result.reason_code == "dag_budget_unknown"
    value = child(inventory(), settlement="settled", charged=(11, 1))
    result = decision(value)
    assert not result.budget_available and result.reason_code == "dag_budget_overrun"


def _stored_child(connection, run):
    from fleet_core.workflow.dag import parse_dag_definition

    graph = parse_dag_definition(run.definition_snapshot)
    resolved = resolve_dag_contract(graph, AuthorizedInputs(OWNER, run.workspace_id,
        "n00", CatalogRef("executor", 1), ()), current_steps=(DagCurrentStep("n00", 1, "pending"),),
        current_outputs=()).resolved
    connection.execute("UPDATE workflow_steps SET state='running',resolved_snapshot=?,resolved_digest=?,target_key='target' "
                       "WHERE owner_id=? AND workflow_id=?", (resolved.snapshot, resolved.digest, OWNER, run.workflow_id))
    connection.execute("INSERT INTO workflow_dag_root_reservations VALUES(?,?,?,?,?,?,?,?)", (
        OWNER, run.workspace_id, run.workflow_id, graph.budget.max_tokens, graph.budget.max_model_requests, 0, 0, "reserved"))
    connection.execute("INSERT INTO workflow_budget_reservations(owner_id,workspace_id,workflow_id,step_key,generation,"
                       "reserved_tokens,reserved_requests,created_at,updated_at) VALUES(?,?,?,'n00',1,0,0,102,102)",
                       (OWNER, run.workspace_id, run.workflow_id))
    connection.execute("INSERT INTO workflow_dispatches(owner_id,workspace_id,workflow_id,step_key,generation,"
                       "token,payload_hash,stage,target_key,created_at,updated_at) VALUES(?,?,?,'n00',1,?,?,'intent','target',102,102)",
                       (OWNER, run.workspace_id, run.workflow_id, dispatch_token(OWNER, run.workflow_id, "n00", 1), resolved.digest))


def test_adapter_reads_existing_real_dispatch_association_without_writes(tmp_path):
    repo, run, _ = stored(tmp_path, 1)
    with repo.transaction() as connection:
        _stored_child(connection, run)
        before = connection.total_changes
        result = precheck(WorkflowDagBudgetReader(repo), run, connection)
        assert result.existing_reservation and result.budget_available
        assert result.execution_authorized is False
        assert connection.total_changes == before and connection.in_transaction


@pytest.mark.parametrize("kind", ["budget-workspace", "budget-orphan", "root-workspace", "dispatch-workspace",
                                 "dispatch-orphan", "current-two", "current-text", "check-active-two", "check-orphan"])
def test_adapter_rejects_corrupt_unfiltered_authority_rows(tmp_path, kind):
    repo, run, _ = stored(tmp_path, 1)
    with sqlite3.connect(repo.db_path) as connection:
        connection.execute("PRAGMA ignore_check_constraints=ON")
        _stored_child(connection, run)
        if kind.startswith("budget-"):
            column, value = ("workspace_id", "other") if kind.endswith("workspace") else ("generation", 2)
            connection.execute(f"UPDATE workflow_budget_reservations SET {column}=?", (value,))
        elif kind == "root-workspace":
            connection.execute("UPDATE workflow_dag_root_reservations SET workspace_id='other'")
        elif kind.startswith("dispatch-"):
            column, value = ("workspace_id", "other") if kind.endswith("workspace") else ("generation", 2)
            connection.execute(f"UPDATE workflow_dispatches SET {column}=?", (value,))
        elif kind.startswith("current-"):
            connection.execute("UPDATE workflow_steps SET is_current=?", (2 if kind == "current-two" else "true",))
        else:
            connection.execute("INSERT INTO workflow_budget_checks(owner_id,workflow_id,step_key,generation,active) VALUES(?,?,?,1,?)",
                               (OWNER, run.workflow_id, "missing" if kind == "check-orphan" else "n00", 2 if kind == "check-active-two" else 1))
    with repo.transaction() as connection:
        before = connection.total_changes
        with pytest.raises(WorkflowRepositoryError):
            precheck(WorkflowDagBudgetReader(repo), run, connection)
        assert connection.total_changes == before and connection.in_transaction


def test_historical_dirty_check_blocks_even_after_current_generation_changes():
    value = child(inventory(generations=2), generation=1, settlement="settled", charged=(7, 1), check=True)
    result = decision(value, generation=2)
    assert not result.budget_available and result.reason_code == "dag_budget_dirty"


@pytest.mark.parametrize("field", ["generations", "step_budgets", "dispatches", "active_checks"])
def test_budget_collection_overflow_is_rejected_before_partial_projection(field):
    value = child(inventory(), check=True)
    value = replace(value, **{field: getattr(value, field) * 1025})
    with pytest.raises(WorkflowValidationError, match="dag_budget_inventory_invalid"):
        decision(value)


@pytest.mark.parametrize("generation", [True, 1.0, _MAX + 1])
def test_nested_generation_aliases_and_oversize_are_rejected(generation):
    value = child(inventory())
    budget = replace(value.step_budgets[0], generation=generation)
    with pytest.raises(WorkflowValidationError):
        decision(replace(value, step_budgets=(budget,)))


@pytest.mark.parametrize("active,step_key,sequence", [(0, "missing", 0), (0, "n00", -1),
                                                     (1, "n00", _MAX + 1)])
def test_adapter_checks_all_budget_check_rows_including_inactive(tmp_path, active, step_key, sequence):
    repo, run, _ = stored(tmp_path, 1)
    with sqlite3.connect(repo.db_path) as connection:
        connection.execute("PRAGMA ignore_check_constraints=ON")
        _stored_child(connection, run)
        connection.execute("INSERT INTO workflow_budget_checks(owner_id,workflow_id,step_key,generation,active,service_sequence) "
                           "VALUES(?,?,?,1,?,?)", (OWNER, run.workflow_id, step_key, active, sequence))
    with repo.transaction() as connection, pytest.raises(WorkflowRepositoryError, match="dag_budget_inventory_invalid"):
        precheck(WorkflowDagBudgetReader(repo), run, connection)


def test_budget_keeps_valid_resolved_historical_producer_inputs():
    from hub.domain.workflow_execution import ExecutionBinding
    from tests.test_workflow_dag_resolver import fixture

    graph, authorized, steps, outputs = fixture()
    resolved = resolve_dag_contract(graph, authorized, current_steps=steps, current_outputs=outputs).resolved
    scope = DagExecutionScope(authorized.owner_id, authorized.workspace_id, "workflow",
                              hashlib.sha256(graph.snapshot).hexdigest(), 1)
    current = {row.step_key: row for row in steps}
    rows, budgets, dispatches = [], [], []
    for position, declared in enumerate(graph.steps):
        joining = declared.step_key == "join"
        prepared = resolved if joining else resolve_dag_contract(graph,
            AuthorizedInputs(scope.owner_id, scope.workspace_id, declared.step_key, CatalogRef("executor", 1), ()),
            current_steps=steps, current_outputs=outputs).resolved
        for generation in range(1, current[declared.step_key].generation + 1):
            is_current = generation == current[declared.step_key].generation
            token = dispatch_token(scope.owner_id, scope.workflow_id, declared.step_key, generation)
            run_id = None if joining else "wf-run-" + token
            binding = None if joining else ExecutionBinding(scope.owner_id, scope.workspace_id,
                "target", token, prepared.digest, "run", run_id, run_id)
            rows.append(DagGenerationRow(DagGenerationRef(scope.owner_id, scope.workspace_id, scope.workflow_id,
                declared.step_key, generation), position, is_current,
                WorkflowStepRecord(declared.step_key, generation, declared.kind,
                    "running" if joining else "succeeded", prepared.snapshot, prepared.digest, "target",
                    dispatch_stage="intent" if joining else "bound", contract_snapshot=declared.contract.snapshot)))
            budgets.append(DagStepBudgetFact(declared.step_key, generation, is_current, 0, 0,
                "reserved" if joining else "settled", None if joining else 0, None if joining else 0, run_id))
            dispatches.append(DagDispatchFact(declared.step_key, generation, token,
                prepared.digest, "intent" if joining else "bound", "target", binding))
    value = DagBudgetInventory(scope, graph, tuple(rows),
        DagRootBudgetFact(graph.budget.max_tokens, graph.budget.max_model_requests, 0, 0, "reserved"),
        tuple(budgets), tuple(dispatches), ())
    result = decision(value, key="join")
    assert result.budget_available and result.existing_reservation


@pytest.mark.parametrize("collection", ["steps", "budgets", "dispatches", "checks"])
def test_adapter_rejects_real_sql_inventory_sentinel_without_partial_reads(tmp_path, collection):
    repo, run, _ = stored(tmp_path, 1)
    table = {"steps": "workflow_steps", "budgets": "workflow_budget_reservations",
             "dispatches": "workflow_dispatches", "checks": "workflow_budget_checks"}[collection]
    with sqlite3.connect(repo.db_path) as connection:
        connection.row_factory = sqlite3.Row
        _stored_child(connection, run)
        if collection == "checks":
            connection.execute("INSERT INTO workflow_budget_checks(owner_id,workflow_id,step_key,generation) "
                               "VALUES(?,?,'n00',1)", (OWNER, run.workflow_id))
        original = dict(connection.execute(f"SELECT * FROM {table} WHERE owner_id=? AND workflow_id=?",
                                           (OWNER, run.workflow_id)).fetchone())
        if collection == "steps":
            connection.execute("UPDATE workflow_steps SET is_current=0 WHERE owner_id=? AND workflow_id=?",
                               (OWNER, run.workflow_id))
        for generation in range(2, 1026):
            row = {**original, "generation": generation}
            if collection == "steps":
                row["is_current"] = int(generation == 1025)
            elif collection == "dispatches":
                row["token"] = dispatch_token(OWNER, run.workflow_id, "n00", generation)
            connection.execute(f"INSERT INTO {table}(" + ",".join(row) + ") VALUES(" + ",".join("?" for _ in row) + ")",
                               tuple(row.values()))
    with repo.transaction() as connection:
        before = connection.total_changes
        with pytest.raises(WorkflowRepositoryError, match="dag_budget_inventory_limit"):
            precheck(WorkflowDagBudgetReader(repo), run, connection)
        assert connection.total_changes == before and connection.in_transaction


def test_adapter_budget_check_with_valid_inactive_row_is_not_dirty(tmp_path):
    repo, run, _ = stored(tmp_path, 1)
    with repo.transaction() as connection:
        _stored_child(connection, run)
        connection.execute("INSERT INTO workflow_budget_checks(owner_id,workflow_id,step_key,generation,active) "
                           "VALUES(?,?,'n00',1,0)", (OWNER, run.workflow_id))
        before = connection.total_changes
        assert precheck(WorkflowDagBudgetReader(repo), run, connection).budget_available
        assert connection.total_changes == before


def test_historical_sibling_step_overrun_does_not_hide_inside_larger_root():
    value = child(inventory(generations=2), generation=1, reserved=(60, 1))
    value = child(value, generation=2, reserved=(60, 1))
    result = decision(value, generation=2)
    assert result.root_used_tokens == 120
    assert not result.budget_available and result.reason_code == "dag_budget_overrun"
