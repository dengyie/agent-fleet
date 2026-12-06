"""Bounded DAG budget prechecks; no execution or settlement authority."""
from __future__ import annotations

import hashlib
import types
from dataclasses import dataclass, fields, is_dataclass, replace
from functools import lru_cache
from typing import Literal, Union, get_args, get_origin, get_type_hints

from fleet_core.workflow.contract import parse_contract, parse_resolved, rebind_contract
from fleet_core.workflow.dag import WorkflowDagDefinition, parse_dag_definition
from fleet_core.workflow.dag_resolver import DAG_CURRENT_STATES, _typed_equal
from fleet_core.workflow.identity import (
    digest_value,
    dispatch_token,
    validate_reference,
)
from hub.domain.workflow_dag_execution_facts import (
    MAX_BUDGET_RESERVATIONS,
    DagDispatchFact,
    DagExecutionScope,
    DagRootBudgetFact,
    DagStepBudgetFact,
)
from hub.domain.workflow_dag_preparation import DagGenerationRef, DagGenerationRow
from hub.domain.workflow_errors import WorkflowValidationError
from hub.domain.workflow_execution import ExecutionBinding
from hub.domain.workflow_records import WorkflowStepRecord

MAX_SAFE_INTEGER = 9007199254740991
_BUDGET_STATES = frozenset({"reserved", "unknown", "settled"})
_DISPATCH_REQUIRED_STATES = frozenset({
    "dispatching", "running", "waiting_external", "cancelling", "unknown", "succeeded",
})
_MISSING = object()


@dataclass(frozen=True, slots=True)
class DagBudgetInventory:
    """A call-local view over original facts, never a separate durable ledger."""

    scope: DagExecutionScope
    definition: WorkflowDagDefinition
    generations: tuple[DagGenerationRow, ...]
    root_budget: DagRootBudgetFact | None
    step_budgets: tuple[DagStepBudgetFact, ...]
    dispatches: tuple[DagDispatchFact, ...]
    active_checks: tuple[DagGenerationRef, ...]


@dataclass(frozen=True, slots=True)
class DagStepOccupancy:
    step_key: str
    tokens: int
    requests: int


@dataclass(frozen=True, slots=True)
class DagBudgetDecision:
    budget_available: bool
    reason_code: str | None
    root_used_tokens: int
    root_used_requests: int
    step_occupancy: tuple[DagStepOccupancy, ...]
    first_root: bool
    existing_reservation: bool

    @property
    def execution_authorized(self) -> bool:
        """A budget-only precheck never supplies execution permission."""
        return False


def project_dag_budget(
    inventory: DagBudgetInventory, *, step_key: str, generation: int,
    reserve_tokens: int, reserve_requests: int,
) -> DagBudgetDecision:
    """Compute all-history occupancy without reserving or settling anything."""
    _validate_candidate(inventory, step_key, generation, reserve_tokens, reserve_requests)
    _rows, declared, current = _validate_inventory(inventory)
    if step_key not in declared or current.get(step_key) != generation:
        raise WorkflowValidationError("dag_budget_candidate_invalid")
    budgets = {(item.step_key, item.generation): item for item in inventory.step_budgets}

    # The root row is an aggregate projection.  Child occupancy is the sole
    # source for the reservation envelope and the root charged counters are
    # never added a second time.
    occupancy: dict[str, list[int]] = {key: [0, 0] for key in declared}
    unknown = inventory.root_budget is not None and inventory.root_budget.settlement == "unknown"
    overrun = False
    for item in inventory.step_budgets:
        tokens, requests, is_unknown = _occupancy(item)
        _add(occupancy[item.step_key], tokens)
        _add(occupancy[item.step_key], requests, index=1)
        unknown = unknown or is_unknown
        overrun = overrun or ((item.charged_tokens is not None and item.charged_tokens > item.reserved_tokens)
                              or (item.charged_requests is not None and item.charged_requests > item.reserved_requests))
    root_used = [0, 0]
    for values in occupancy.values():
        _add(root_used, values[0])
        _add(root_used, values[1], index=1)

    overrun = overrun or any(
        values[0] > declared[key].contract.budget.max_tokens
        or values[1] > declared[key].contract.budget.max_model_requests
        for key, values in occupancy.items())

    existing = budgets.get((step_key, generation))
    existing_reservation = bool(existing is not None and
                                existing.reserved_tokens == reserve_tokens and
                                existing.reserved_requests == reserve_requests)
    if existing is not None and not existing_reservation:
        # One immutable generation can have one reservation envelope only.
        reason = "dag_budget_reservation_conflict"
    else:
        reason = None
    projected_root = root_used.copy()
    projected_step = occupancy[step_key].copy()
    if not existing_reservation:
        _add(projected_root, reserve_tokens)
        _add(projected_root, reserve_requests, index=1)
        _add(projected_step, reserve_tokens)
        _add(projected_step, reserve_requests, index=1)

    dirty = bool(inventory.active_checks)
    if unknown:
        reason = reason or "dag_budget_unknown"
    elif dirty:
        reason = reason or "dag_budget_dirty"
    elif overrun:
        reason = reason or "dag_budget_overrun"
    step_limit = declared[step_key].contract.budget
    if (projected_step[0] > step_limit.max_tokens or
            projected_step[1] > step_limit.max_model_requests):
        reason = reason or "dag_budget_step_exhausted"
    root_limits = inventory.definition.budget
    if (projected_root[0] > root_limits.max_tokens or projected_root[1] > root_limits.max_model_requests):
        reason = reason or "dag_budget_root_exhausted"
    # A full root/child/dispatch footprint is validated above; this is the
    # only pristine state in which a root could be created by a future writer.
    first_root = inventory.root_budget is None and not inventory.step_budgets and not inventory.dispatches
    if reason is not None:
        available = False
    else:
        available = True
    return DagBudgetDecision(
        available, reason, root_used[0], root_used[1],
        tuple(DagStepOccupancy(key, values[0], values[1]) for key, values in occupancy.items()),
        first_root, existing_reservation,
    )


def _validate_candidate(inventory, step_key, generation, reserve_tokens, reserve_requests) -> None:
    if type(step_key) is not str or not step_key:
        raise WorkflowValidationError("dag_budget_candidate_invalid")
    for value in (generation, reserve_tokens, reserve_requests):
        if type(value) is not int or not 0 <= value <= MAX_SAFE_INTEGER:
            raise WorkflowValidationError("dag_budget_candidate_invalid")
    if generation < 1:
        raise WorkflowValidationError("dag_budget_candidate_invalid")
    if type(inventory) is not DagBudgetInventory:
        raise WorkflowValidationError("dag_budget_inventory_invalid")


@lru_cache(maxsize=64)
def _hints(kind: type) -> dict:
    return get_type_hints(kind)


def _accepts(kind: object, value: object) -> bool:
    origin = get_origin(kind)
    if origin in (Union, types.UnionType):
        return any(_accepts(item, value) for item in get_args(kind))
    if origin is Literal:
        return any(type(value) is type(item) and value == item for item in get_args(kind))
    if kind is float:
        return type(value) in (int, float)
    return type(value) is (origin or kind)


def _shape(value: object, kind: object, *, depth: int = 0, limit: int = MAX_BUDGET_RESERVATIONS) -> None:
    """Bound every exact scalar, collection and slot before semantic reads."""
    if depth > 32 or not _accepts(kind, value):
        raise WorkflowValidationError("dag_budget_inventory_invalid")
    if get_origin(kind) in (Union, types.UnionType):
        kind = next(item for item in get_args(kind) if _accepts(item, value))
    actual = type(value)
    if is_dataclass(actual):
        slots = fields(actual)
        if any(getattr(value, item.name, _MISSING) is _MISSING for item in slots):
            raise WorkflowValidationError("dag_budget_inventory_invalid")
        hints = _hints(actual)
        for item in slots:
            bound = MAX_BUDGET_RESERVATIONS
            if actual is WorkflowDagDefinition and item.name == "steps":
                bound = 32
            elif actual is WorkflowStepRecord:
                bound = {"evidence": 32, "output_keys": 16}.get(item.name, bound)
            _shape(getattr(value, item.name), hints[item.name], depth=depth + 1, limit=bound)
    elif actual is tuple:
        arguments = get_args(kind)
        if len(value) > limit or len(arguments) != 2 or arguments[1] is not Ellipsis:
            raise WorkflowValidationError("dag_budget_inventory_invalid")
        for item in value:
            _shape(item, arguments[0], depth=depth + 1)
    elif actual is str:
        if len(value) > 65536:
            raise WorkflowValidationError("dag_budget_inventory_invalid")
        try:
            size = len(value.encode("utf-8"))
        except UnicodeEncodeError as exc:
            raise WorkflowValidationError("dag_budget_inventory_invalid") from exc
        if size > 65536:
            raise WorkflowValidationError("dag_budget_inventory_invalid")
    elif actual is bytes and len(value) > 65536 or actual is int and not 0 <= value <= MAX_SAFE_INTEGER or actual is float and not 0 <= value <= 253402300799:
        raise WorkflowValidationError("dag_budget_inventory_invalid")


def _validate_inventory(inventory: DagBudgetInventory):
    _shape(inventory, DagBudgetInventory)
    if type(inventory.definition) is not WorkflowDagDefinition:
        raise WorkflowValidationError("dag_budget_inventory_invalid")
    definition = parse_dag_definition(inventory.definition.snapshot)
    if not _same(definition, inventory.definition):
        raise WorkflowValidationError("dag_budget_inventory_invalid")
    if (type(inventory.generations) is not tuple or type(inventory.step_budgets) is not tuple
            or type(inventory.dispatches) is not tuple
            or len(inventory.generations) > MAX_BUDGET_RESERVATIONS
            or len(inventory.step_budgets) > MAX_BUDGET_RESERVATIONS
            or len(inventory.dispatches) > MAX_BUDGET_RESERVATIONS):
        raise WorkflowValidationError("dag_budget_inventory_invalid")
    scope = inventory.scope
    if type(scope) is not DagExecutionScope or any(type(getattr(scope, field)) is not str for field in ("owner_id", "workspace_id", "workflow_id", "definition_digest")):
        raise WorkflowValidationError("dag_budget_inventory_invalid")
    for value in (scope.owner_id, scope.workspace_id, scope.workflow_id):
        validate_reference(value)
    digest_value(scope.definition_digest)
    if hashlib.sha256(inventory.definition.snapshot).hexdigest() != scope.definition_digest:
        raise WorkflowValidationError("dag_budget_inventory_invalid")
    if type(scope.workflow_revision) is not int or scope.workflow_revision < 1 or scope.workflow_revision > MAX_SAFE_INTEGER:
        raise WorkflowValidationError("dag_budget_inventory_invalid")
    if type(inventory.active_checks) is not tuple or len(inventory.active_checks) > MAX_BUDGET_RESERVATIONS:
        raise WorkflowValidationError("dag_budget_inventory_invalid")
    declared = {item.step_key: item for item in inventory.definition.steps}
    if len(declared) != len(inventory.definition.steps):
        raise WorkflowValidationError("dag_budget_inventory_invalid")
    rows: dict[tuple[str, int], DagGenerationRow] = {}
    current: dict[str, int] = {}
    for row in inventory.generations:
        if type(row) is not DagGenerationRow or type(row.identity) is not DagGenerationRef:
            raise WorkflowValidationError("dag_budget_inventory_invalid")
        identity = row.identity
        if (identity.owner_id, identity.workspace_id, identity.workflow_id) != (scope.owner_id, scope.workspace_id, scope.workflow_id):
            raise WorkflowValidationError("dag_budget_inventory_invalid")
        if identity.step_key not in declared or type(identity.generation) is not int or identity.generation < 1:
            raise WorkflowValidationError("dag_budget_inventory_invalid")
        if type(row.position) is not int or row.position != tuple(declared).index(identity.step_key):
            raise WorkflowValidationError("dag_budget_inventory_invalid")
        if type(row.is_current) is not bool or type(row.step) is not WorkflowStepRecord:
            raise WorkflowValidationError("dag_budget_inventory_invalid")
        if type(row.step.step_key) is not str or row.step.step_key != identity.step_key or row.step.generation != identity.generation:
            raise WorkflowValidationError("dag_budget_inventory_invalid")
        if (row.step.kind != declared[identity.step_key].kind or type(row.step.contract_snapshot) is not bytes
                or row.step.state not in DAG_CURRENT_STATES
                or (row.step.resolved_snapshot is None) != (row.step.resolved_digest is None)):
            raise WorkflowValidationError("dag_budget_inventory_invalid")
        contract = parse_contract(row.step.contract_snapshot)
        if (contract.snapshot != row.step.contract_snapshot or
                not _typed_equal(rebind_contract(declared[identity.step_key].contract, contract.input_refs), contract)):
            raise WorkflowValidationError("dag_budget_inventory_invalid")
        if row.step.resolved_snapshot is not None:
            resolved = parse_resolved(row.step.resolved_snapshot)
            if (resolved.snapshot != row.step.resolved_snapshot or resolved.digest != row.step.resolved_digest
                    or (resolved.owner_id, resolved.workspace_id, resolved.step_key)
                    != (scope.owner_id, scope.workspace_id, identity.step_key)
                    or not _typed_equal(replace(resolved.contract, input_refs=contract.input_refs,
                        context_refs=contract.context_refs, snapshot=contract.snapshot), contract)):
                raise WorkflowValidationError("dag_budget_inventory_invalid")
        key = (identity.step_key, identity.generation)
        if key in rows:
            raise WorkflowValidationError("dag_budget_inventory_invalid")
        rows[key] = row
        if row.is_current:
            if identity.step_key in current:
                raise WorkflowValidationError("dag_budget_inventory_invalid")
            current[identity.step_key] = identity.generation
    if set(current) != set(declared):
        raise WorkflowValidationError("dag_budget_inventory_invalid")
    for key, generation in current.items():
        maximum = declared[key].contract.budget.max_generations
        if generation > maximum:
            raise WorkflowValidationError("dag_budget_inventory_invalid")
        if any((key, number) not in rows for number in range(1, generation + 1)):
            raise WorkflowValidationError("dag_budget_inventory_invalid")
        if any(row_key == key and number > generation for row_key, number in rows):
            raise WorkflowValidationError("dag_budget_inventory_invalid")

    if inventory.root_budget is not None:
        root = inventory.root_budget
        if (type(root) is not DagRootBudgetFact or root.max_tokens != inventory.definition.budget.max_tokens
                or root.max_requests != inventory.definition.budget.max_model_requests
                or type(root.settlement) is not str or root.settlement not in _BUDGET_STATES):
            raise WorkflowValidationError("dag_budget_inventory_invalid")
        for value in (root.max_tokens, root.max_requests, root.charged_tokens, root.charged_requests):
            if type(value) is not int or not 0 <= value <= MAX_SAFE_INTEGER:
                raise WorkflowValidationError("dag_budget_inventory_invalid")
    budget_keys: set[tuple[str, int]] = set()
    for budget in inventory.step_budgets:
        if type(budget) is not DagStepBudgetFact or (budget.step_key, budget.generation) not in rows or (budget.step_key, budget.generation) in budget_keys:
            raise WorkflowValidationError("dag_budget_inventory_invalid")
        if (type(budget.is_current) is not bool or budget.is_current != rows[(budget.step_key, budget.generation)].is_current
                or type(budget.settlement) is not str or budget.settlement not in _BUDGET_STATES):
            raise WorkflowValidationError("dag_budget_inventory_invalid")
        for value in (budget.reserved_tokens, budget.reserved_requests):
            if type(value) is not int or not 0 <= value <= MAX_SAFE_INTEGER:
                raise WorkflowValidationError("dag_budget_inventory_invalid")
        for value in (budget.charged_tokens, budget.charged_requests):
            if value is not None and (type(value) is not int or not 0 <= value <= MAX_SAFE_INTEGER):
                raise WorkflowValidationError("dag_budget_inventory_invalid")
        if budget.settlement == "settled" and (budget.charged_tokens is None or budget.charged_requests is None):
            raise WorkflowValidationError("dag_budget_inventory_invalid")
        budget_keys.add((budget.step_key, budget.generation))
    dispatch_keys: set[tuple[str, int]] = set()
    dispatch_by_key: dict[tuple[str, int], DagDispatchFact] = {}
    for dispatch in inventory.dispatches:
        if type(dispatch) is not DagDispatchFact:
            raise WorkflowValidationError("dag_budget_inventory_invalid")
        key = (dispatch.step_key, dispatch.generation)
        if key not in rows or key in dispatch_keys:
            raise WorkflowValidationError("dag_budget_inventory_invalid")
        row = rows[key]
        if (type(dispatch.token) is not str or type(dispatch.payload_hash) is not str
                or type(dispatch.stage) is not str or dispatch.stage not in {"intent", "sending", "bound", "unknown"}
                or type(dispatch.target_key) is not str or row.step.resolved_digest is None
                or dispatch.payload_hash != row.step.resolved_digest
                or dispatch.token != dispatch_token(scope.owner_id, scope.workflow_id, *key)
                or dispatch.target_key != row.step.target_key or dispatch.stage != row.step.dispatch_stage):
            raise WorkflowValidationError("dag_budget_inventory_invalid")
        validate_reference(dispatch.target_key)
        binding = dispatch.binding
        if ((dispatch.stage == "bound" and binding is None)
                or (dispatch.stage in {"intent", "sending"} and binding is not None)):
            raise WorkflowValidationError("dag_budget_inventory_invalid")
        if binding is not None:
            if (type(binding) is not ExecutionBinding or
                    (binding.owner_id, binding.workspace_id, binding.target_key, binding.token, binding.payload_hash)
                    != (scope.owner_id, scope.workspace_id, dispatch.target_key, dispatch.token, dispatch.payload_hash)):
                raise WorkflowValidationError("dag_budget_inventory_invalid")
            ExecutionBinding(binding.owner_id, binding.workspace_id, binding.target_key, binding.token,
                             binding.payload_hash, binding.kind, binding.execution_id, binding.run_id)
        dispatch_keys.add(key)
        dispatch_by_key[key] = dispatch
    if budget_keys != dispatch_keys:
        raise WorkflowValidationError("dag_budget_inventory_invalid")
    for key, row in rows.items():
        # Admission writes the dispatch, reservation and active deadline
        # together. Losing both ledger rows must not make an executed current
        # or historical generation look pristine. Failed/cancelled and wait
        # states can also precede admission, so only their retained admission
        # markers require a footprint; a resolved contract alone does not.
        admitted = (row.step.state in _DISPATCH_REQUIRED_STATES
                    or row.step.dispatch_stage is not None
                    or row.step.active_deadline is not None)
        if admitted and key not in budget_keys:
            raise WorkflowValidationError("dag_budget_inventory_invalid")
    if bool(budget_keys) != (inventory.root_budget is not None):
        raise WorkflowValidationError("dag_budget_inventory_invalid")
    check_keys: set[tuple[str, int]] = set()
    for ref in inventory.active_checks:
        if (type(ref) is not DagGenerationRef
                or (ref.owner_id, ref.workspace_id, ref.workflow_id) != (scope.owner_id, scope.workspace_id, scope.workflow_id)
                or (ref.step_key, ref.generation) not in rows
                or (ref.step_key, ref.generation) in check_keys
                or (ref.step_key, ref.generation) not in budget_keys):
            raise WorkflowValidationError("dag_budget_inventory_invalid")
        check_keys.add((ref.step_key, ref.generation))
    if not budget_keys and inventory.active_checks:
        raise WorkflowValidationError("dag_budget_inventory_invalid")
    if inventory.root_budget is not None and inventory.root_budget.settlement == "settled":
        settled = [0, 0]
        for item in inventory.step_budgets:
            if item.settlement != "settled":
                raise WorkflowValidationError("dag_budget_inventory_invalid")
            _add(settled, item.charged_tokens)
            _add(settled, item.charged_requests, index=1)
        if (inventory.root_budget.charged_tokens, inventory.root_budget.charged_requests) != tuple(settled):
            raise WorkflowValidationError("dag_budget_inventory_invalid")
    for budget in inventory.step_budgets:
        if budget.child_request_id is not None:
            dispatch = dispatch_by_key[(budget.step_key, budget.generation)]
            if dispatch.binding is None or dispatch.binding.run_id != budget.child_request_id:
                raise WorkflowValidationError("dag_budget_inventory_invalid")
    return rows, declared, current


def _same(expected: object, actual: object) -> bool:
    if type(expected) is not type(actual):
        return False
    if hasattr(expected, "__dataclass_fields__"):
        return all(_same(getattr(expected, field.name), getattr(actual, field.name, _MISSING))
                   for field in fields(expected))
    if type(expected) is tuple:
        return len(expected) == len(actual) and all(_same(left, right) for left, right in zip(expected, actual))
    return expected == actual


def _occupancy(item: DagStepBudgetFact) -> tuple[int, int, bool]:
    if item.settlement == "settled":
        return item.charged_tokens, item.charged_requests, False
    unknown = item.settlement == "unknown"
    return max(item.reserved_tokens, item.charged_tokens or 0), max(item.reserved_requests, item.charged_requests or 0), unknown


def _add(target: list[int], value: int, *, index: int = 0) -> None:
    total = target[index] + value
    if total > MAX_SAFE_INTEGER:
        raise WorkflowValidationError("dag_budget_overflow")
    target[index] = total
