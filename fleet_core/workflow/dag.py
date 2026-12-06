"""Immutable schema 2 DAG contracts and bounded deterministic graph traversal.

These values declare registered execution requirements, not authority. They do
not inherit the linear WorkflowDefinition type: legacy stores/resolvers refuse
them until a version-aware integration explicitly owns admission and recovery.
"""
from __future__ import annotations

import heapq
import json
from dataclasses import dataclass
from typing import Literal

from .contract import (
    _KINDS,
    MAX_SAFE_INTEGER,
    _bool,
    _catalog,
    _catalog_dict,
    _contract,
    _id,
    _integer,
    _items,
    _object,
)
from .contract_types import CatalogRef, PriorOutputReference, WorkContract
from .errors import WorkflowValidationError
from .identity import canonical_json
from .json import decode_snapshot

MAX_DAG_STEPS = 32
MAX_DIRECT_DEPENDENCIES = 8
MAX_PARALLEL = 4


@dataclass(frozen=True, slots=True)
class DagBudget:
    max_tokens: int
    max_model_requests: int


@dataclass(frozen=True, slots=True)
class ReadOnlyIsolation:
    mode: Literal["read_only"] = "read_only"


@dataclass(frozen=True, slots=True)
class IsolatedWriterIsolation:
    workspace_ref: CatalogRef
    mode: Literal["isolated_writer"] = "isolated_writer"


@dataclass(frozen=True, slots=True)
class SerialWriterIsolation:
    writer_ref: CatalogRef
    mode: Literal["serial_writer"] = "serial_writer"


DagIsolation = ReadOnlyIsolation | IsolatedWriterIsolation | SerialWriterIsolation


@dataclass(frozen=True, slots=True)
class DagStepDefinition:
    step_key: str
    kind: str
    requires: tuple[str, ...]
    contract: WorkContract
    isolation: DagIsolation


@dataclass(frozen=True, slots=True)
class WorkflowDagDefinition:
    template_id: str
    revision: int
    steps: tuple[DagStepDefinition, ...]
    acceptance_required: bool
    max_parallel: int
    failure_policy: Literal["fail_fast"]
    budget: DagBudget
    snapshot: bytes
    schema_version: Literal[2] = 2


def _isolation(value: object) -> DagIsolation:
    if type(value) is not dict:
        raise WorkflowValidationError("invalid_isolation")
    mode = value.get("mode")
    if type(mode) is not str:
        raise WorkflowValidationError("invalid_isolation")
    if mode == "read_only":
        _object(value, {"mode"})
        return ReadOnlyIsolation()
    if mode == "isolated_writer":
        raw = _object(value, {"mode", "workspace_ref"})
        return IsolatedWriterIsolation(_catalog(raw["workspace_ref"]))
    if mode == "serial_writer":
        raw = _object(value, {"mode", "writer_ref"})
        return SerialWriterIsolation(_catalog(raw["writer_ref"]))
    raise WorkflowValidationError("invalid_isolation")


def _isolation_dict(value: DagIsolation) -> dict[str, object]:
    if type(value) is ReadOnlyIsolation and value.mode == "read_only":
        return {"mode": value.mode}
    if type(value) is IsolatedWriterIsolation and value.mode == "isolated_writer":
        return {"mode": value.mode, "workspace_ref": _catalog_dict(value.workspace_ref)}
    if type(value) is SerialWriterIsolation and value.mode == "serial_writer":
        return {"mode": value.mode, "writer_ref": _catalog_dict(value.writer_ref)}
    raise WorkflowValidationError("invalid_isolation")


def _graph(steps: tuple[DagStepDefinition, ...]) -> dict[str, DagStepDefinition]:
    if type(steps) is not tuple or len(steps) > MAX_DAG_STEPS:
        raise WorkflowValidationError("invalid_collection")
    if not steps:
        raise WorkflowValidationError("empty_workflow")
    by_key: dict[str, DagStepDefinition] = {}
    for step in steps:
        if type(step) is not DagStepDefinition or type(step.contract) is not WorkContract:
            raise WorkflowValidationError("invalid_step")
        key = _id(step.step_key)
        if key in by_key:
            raise WorkflowValidationError("duplicate_step")
        if type(step.kind) is not str or step.kind not in _KINDS:
            raise WorkflowValidationError("invalid_step")
        if type(step.requires) is not tuple or len(step.requires) > MAX_DIRECT_DEPENDENCIES:
            raise WorkflowValidationError("invalid_collection")
        dependencies = tuple(_id(item) for item in step.requires)
        if len(set(dependencies)) != len(dependencies):
            raise WorkflowValidationError("duplicate_dependency")
        if key in dependencies:
            raise WorkflowValidationError("self_dependency")
        _isolation(_isolation_dict(step.isolation))
        by_key[key] = step
    if any(dependency not in by_key for step in steps for dependency in step.requires):
        raise WorkflowValidationError("missing_dependency")
    return by_key


def _order(by_key: dict[str, DagStepDefinition]) -> tuple[str, ...]:
    indegrees = {key: len(step.requires) for key, step in by_key.items()}
    children: dict[str, list[str]] = {key: [] for key in by_key}
    for key, step in by_key.items():
        for parent in step.requires:
            children[parent].append(key)
    ready = [key for key, degree in indegrees.items() if degree == 0]
    heapq.heapify(ready)
    ordered = []
    while ready:
        key = heapq.heappop(ready)
        ordered.append(key)
        for child in children[key]:
            indegrees[child] -= 1
            if indegrees[child] == 0:
                heapq.heappush(ready, child)
    if len(ordered) != len(by_key):
        raise WorkflowValidationError("cyclic_workflow")
    return tuple(ordered)


def topological_order(steps: tuple[DagStepDefinition, ...]) -> tuple[str, ...]:
    """Kahn order with lexical ties; disconnected declared nodes stay explicit."""
    return _order(_graph(steps))


def _ancestors(by_key: dict[str, DagStepDefinition], order: tuple[str, ...]) -> dict[str, frozenset[str]]:
    ancestors: dict[str, frozenset[str]] = {}
    for key in order:
        values = set(by_key[key].requires)
        for parent in by_key[key].requires:
            values.update(ancestors[parent])
        ancestors[key] = frozenset(values)
    return ancestors


def _context(
    definition: WorkflowDagDefinition, step_key: str,
) -> tuple[str, tuple[str, ...], dict[str, frozenset[str]]]:
    if type(definition) is not WorkflowDagDefinition:
        raise WorkflowValidationError("invalid_dag_definition")
    key = _id(step_key)
    by_key = _graph(definition.steps)
    if key not in by_key:
        raise WorkflowValidationError("unknown_step")
    order = _order(by_key)
    return key, order, _ancestors(by_key, order)


def dag_ancestors(definition: WorkflowDagDefinition, step_key: str) -> tuple[str, ...]:
    """Return transitive predecessors in stable topological order."""
    key, order, ancestors = _context(definition, step_key)
    return tuple(item for item in order if item in ancestors[key])


def dag_descendants(definition: WorkflowDagDefinition, step_key: str) -> tuple[str, ...]:
    """Return only recursive downstream steps; never a declaration-order tail."""
    key, order, ancestors = _context(definition, step_key)
    return tuple(item for item in order if key in ancestors[item])


def _check_inputs(by_key: dict[str, DagStepDefinition], ancestors: dict[str, frozenset[str]]) -> None:
    outputs = {key: {item.output_key: item for item in step.contract.output_specs}
               for key, step in by_key.items()}
    for key, step in by_key.items():
        for named in step.contract.input_refs:
            reference = named.reference
            if type(reference) is not PriorOutputReference:
                continue
            output = outputs.get(reference.step_key, {}).get(reference.output_key)
            if reference.step_key not in ancestors[key] or output is None or not output.required:
                raise WorkflowValidationError("invalid_prior_output")


def _check_budget(budget: DagBudget, steps: tuple[DagStepDefinition, ...]) -> None:
    for field in ("max_tokens", "max_model_requests"):
        ceiling = getattr(budget, field)
        total = 0
        for step in steps:
            total += getattr(step.contract.budget, field)
            if total > MAX_SAFE_INTEGER or total > ceiling:
                raise WorkflowValidationError("workflow_budget_exceeded")


def _check_writers(by_key: dict[str, DagStepDefinition], ancestors: dict[str, frozenset[str]]) -> None:
    isolated = [(key, step.isolation.workspace_ref.id) for key, step in by_key.items()
                if type(step.isolation) is IsolatedWriterIsolation]
    for index, (left, workspace) in enumerate(isolated):
        for right, other in isolated[index + 1:]:
            if workspace == other and left not in ancestors[right] and right not in ancestors[left]:
                raise WorkflowValidationError("parallel_workspace_conflict")


def parse_dag_definition(raw_json: bytes) -> WorkflowDagDefinition:
    """Parse an expanded immutable schema 2 snapshot; no live registry lookup."""
    raw = _object(decode_snapshot(raw_json), {"schema_version", "template_id", "revision", "steps",
                                           "acceptance_required", "max_parallel", "failure_policy", "budget"})
    if type(raw["schema_version"]) is not int or raw["schema_version"] != 2:
        raise WorkflowValidationError("unsupported_workflow_schema")
    template_id, revision = _id(raw["template_id"]), _integer(raw["revision"])
    acceptance = _bool(raw["acceptance_required"])
    parallel = _integer(raw["max_parallel"])
    if parallel > MAX_PARALLEL:
        raise WorkflowValidationError("invalid_parallel_limit")
    if type(raw["failure_policy"]) is not str or raw["failure_policy"] != "fail_fast":
        raise WorkflowValidationError("unsupported_failure_policy")
    root_budget = _object(raw["budget"], {"max_tokens", "max_model_requests"})
    budget = DagBudget(_integer(root_budget["max_tokens"], minimum=0),
                       _integer(root_budget["max_model_requests"], minimum=0))
    steps = []
    for value in _items(raw["steps"], maximum=MAX_DAG_STEPS):
        item = _object(value, {"step_key", "kind", "requires", "contract", "isolation"})
        requires = tuple(sorted(_id(parent) for parent in _items(item["requires"], maximum=MAX_DIRECT_DEPENDENCIES)))
        steps.append(DagStepDefinition(_id(item["step_key"]), item["kind"], requires,
                                       _contract(item["contract"]), _isolation(item["isolation"])))
    by_key = _graph(tuple(steps))
    order = _order(by_key)
    ordered_steps = tuple(by_key[key] for key in order)
    ancestors = _ancestors(by_key, order)
    _check_inputs(by_key, ancestors)
    _check_budget(budget, ordered_steps)
    _check_writers(by_key, ancestors)
    snapshot = canonical_json({
        "schema_version": 2, "template_id": template_id, "revision": revision,
        "acceptance_required": acceptance, "max_parallel": parallel, "failure_policy": "fail_fast",
        "budget": {"max_tokens": budget.max_tokens, "max_model_requests": budget.max_model_requests},
        "steps": [{"step_key": step.step_key, "kind": step.kind, "requires": list(step.requires),
                   "contract": json.loads(step.contract.snapshot), "isolation": _isolation_dict(step.isolation)}
                  for step in ordered_steps],
    })
    return WorkflowDagDefinition(template_id, revision, ordered_steps, acceptance, parallel,
                                 "fail_fast", budget, snapshot)
