"""Freeze scoped DAG inputs with exact current producer generation pins.

The caller supplies current facts read by the original authorized repository.
These immutable values carry no publication, validation, policy or isolation
authority. The writer must reread them before admission. Resolved contracts keep
the existing schema 1 envelope; generation pins are separate transaction facts.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, fields, is_dataclass, replace

from .contract import (
    _binding_map,
    _catalog,
    _catalog_dict,
    _contract,
    _contract_dict,
    _id,
    _integer,
    _reference,
    _reference_dict,
    _resolve,
    rebind_contract,
)
from .contract_types import (
    ArtifactReference,
    AuthorizedInputs,
    CodeRevisionReference,
    NamedReference,
    PriorOutputReference,
    ResolvedContract,
    WorkContract,
)
from .dag import WorkflowDagDefinition, dag_ancestors, parse_dag_definition
from .errors import WorkflowValidationError
from .identity import canonical_digest, canonical_json, validate_reference

# The core does not import Hub. Skipped is intentionally not a DAG current state.
DAG_CURRENT_STATES = frozenset({
    "pending", "ready", "dispatching", "running", "waiting_node", "waiting_external",
    "waiting_approval", "paused", "cancelling", "succeeded", "failed", "unknown", "cancelled",
})


@dataclass(frozen=True, slots=True)
class DagCurrentStep:
    step_key: str
    generation: int
    state: str


@dataclass(frozen=True, slots=True)
class DagCurrentOutput:
    step_key: str
    generation: int
    output_key: str
    state: str
    reference: ArtifactReference | CodeRevisionReference


@dataclass(frozen=True, slots=True)
class DagProducerPin:
    ref_key: str
    step_key: str
    generation: int
    output_key: str
    reference: ArtifactReference | CodeRevisionReference


@dataclass(frozen=True, slots=True)
class DagResolvedContract:
    resolved: ResolvedContract
    producer_pins: tuple[DagProducerPin, ...]


def _typed_equal(expected: object, actual: object) -> bool:
    """Bounded structural comparison also rejects bool/int dataclass aliases."""
    if type(expected) is not type(actual):
        return False
    if is_dataclass(expected):
        return all(_typed_equal(getattr(expected, field.name), getattr(actual, field.name))
                   for field in fields(expected))
    if type(expected) is tuple:
        return len(expected) == len(actual) and all(_typed_equal(left, right) for left, right in zip(expected, actual))
    return expected == actual


def validated_dag_definition(definition: WorkflowDagDefinition) -> WorkflowDagDefinition:
    """Require the exact parsed canonical value, including nested scalar types."""
    if type(definition) is not WorkflowDagDefinition or type(definition.snapshot) is not bytes:
        raise WorkflowValidationError("invalid_dag_definition")
    parsed = parse_dag_definition(definition.snapshot)
    if not _typed_equal(parsed, definition):
        raise WorkflowValidationError("invalid_dag_definition")
    return parsed


def _current_step_map(definition: WorkflowDagDefinition, current_steps: tuple[DagCurrentStep, ...]) -> dict[str, DagCurrentStep]:
    if type(current_steps) is not tuple or len(current_steps) != len(definition.steps):
        raise WorkflowValidationError("invalid_current_steps")
    declared = {item.step_key: item for item in definition.steps}
    result: dict[str, DagCurrentStep] = {}
    for item in current_steps:
        if type(item) is not DagCurrentStep:
            raise WorkflowValidationError("invalid_current_step")
        key = _id(item.step_key)
        generation = _integer(item.generation)
        if (key not in declared or key in result or generation > declared[key].contract.budget.max_generations
                or type(item.state) is not str or item.state not in DAG_CURRENT_STATES):
            raise WorkflowValidationError("invalid_current_step")
        result[key] = item
    return result


def _remember_reference(reference: ArtifactReference | CodeRevisionReference, identities: dict[object, object]) -> None:
    bundle = reference.source_bundle if type(reference) is CodeRevisionReference else reference
    key = ("artifact", bundle.artifact_id)
    previous = identities.get(key)
    if previous is not None and not _typed_equal(previous, bundle):
        raise WorkflowValidationError("artifact_identity_conflict")
    identities[key] = bundle
    if type(reference) is CodeRevisionReference:
        key = ("code", reference.repository_id, reference.base_commit, reference.head_commit, reference.tree_id)
        previous = identities.get(key)
        if previous is not None and not _typed_equal(previous, reference):
            raise WorkflowValidationError("code_identity_conflict")
        identities[key] = reference


def _current_output_map(
    definition: WorkflowDagDefinition, current: dict[str, DagCurrentStep],
    current_outputs: tuple[DagCurrentOutput, ...], identities: dict[object, object],
) -> dict[tuple[str, str], DagCurrentOutput]:
    if type(current_outputs) is not tuple or len(current_outputs) > len(definition.steps) * 16:
        raise WorkflowValidationError("invalid_current_outputs")
    specs = {(item.step_key, output.output_key): output for item in definition.steps for output in item.contract.output_specs}
    result: dict[tuple[str, str], DagCurrentOutput] = {}
    for item in current_outputs:
        if type(item) is not DagCurrentOutput:
            raise WorkflowValidationError("invalid_current_output")
        key = (_id(item.step_key), _id(item.output_key))
        generation = _integer(item.generation)
        producer, spec = current.get(key[0]), specs.get(key)
        if (producer is None or spec is None or key in result or generation != producer.generation
                or type(item.state) is not str or item.state != producer.state):
            raise WorkflowValidationError("current_output_conflict")
        if type(item.reference) not in (ArtifactReference, CodeRevisionReference):
            raise WorkflowValidationError("invalid_prior_output_type")
        normalized = _reference(_reference_dict(NamedReference("current", item.reference))).reference
        if not _typed_equal(normalized, item.reference):
            raise WorkflowValidationError("invalid_current_output")
        expected_type = CodeRevisionReference if spec.kind == "code_revision" else ArtifactReference
        if type(item.reference) is not expected_type or (spec.kind == "artifact" and item.reference.size > spec.max_bytes):
            raise WorkflowValidationError("prior_output_constraint")
        _remember_reference(item.reference, identities)
        result[key] = item
    return result


def resolve_dag_contract(
    definition: WorkflowDagDefinition, authorized_inputs: AuthorizedInputs, *,
    current_steps: tuple[DagCurrentStep, ...], current_outputs: tuple[DagCurrentOutput, ...],
    contract_override: WorkContract | None = None,
) -> DagResolvedContract:
    """Resolve original AuthorizedInputs; publication/readiness is a separate gate."""
    definition = validated_dag_definition(definition)
    if type(authorized_inputs) is not AuthorizedInputs:
        raise WorkflowValidationError("invalid_resolution")
    scope = authorized_inputs
    validate_reference(scope.owner_id)
    _id(scope.workspace_id)
    _id(scope.step_key)
    adapter = _catalog(_catalog_dict(scope.adapter_ref))
    steps = {item.step_key: item for item in definition.steps}
    step = steps.get(scope.step_key)
    if step is None:
        raise WorkflowValidationError("unknown_step")
    current = _current_step_map(definition, current_steps)
    identities: dict[object, object] = {}
    published = _current_output_map(definition, current, current_outputs, identities)
    bindings = _binding_map(scope)
    contract = step.contract
    if contract_override is not None:
        if type(contract_override) is not WorkContract or not _typed_equal(
            rebind_contract(contract, contract_override.input_refs), contract_override,
        ):
            raise WorkflowValidationError("invalid_contract_override")
        contract = contract_override
    if set(bindings) != {item.ref_key for item in contract.input_refs + contract.context_refs}:
        raise WorkflowValidationError("input_binding_mismatch")
    outputs = {(item.step_key, output.output_key): output for item in definition.steps for output in item.contract.output_specs}
    ancestors = frozenset(dag_ancestors(definition, step.step_key))
    resolved_inputs = []
    pins = []
    for named in contract.input_refs:
        concrete = _resolve(named, bindings, outputs)
        if not _typed_equal(concrete.reference, bindings[named.ref_key].reference):
            raise WorkflowValidationError("invalid_input_binding")
        _remember_reference(concrete.reference, identities)
        source = named.reference
        if type(source) is PriorOutputReference:
            spec = outputs.get((source.step_key, source.output_key))
            output = published.get((source.step_key, source.output_key))
            if (source.step_key not in ancestors or spec is None or not spec.required or output is None
                    or output.state != "succeeded" or not _typed_equal(output.reference, concrete.reference)):
                raise WorkflowValidationError("current_producer_unavailable")
            pins.append(DagProducerPin(named.ref_key, output.step_key, output.generation, output.output_key, output.reference))
        resolved_inputs.append(concrete)
    resolved = _contract(_contract_dict(replace(
        contract, input_refs=tuple(resolved_inputs),
        context_refs=tuple(_resolve(item, bindings, outputs, context=True, schema_version=contract.schema_version)
                           for item in contract.context_refs), snapshot=b"",
    )))
    payload = {
        "schema_version": 1, "owner_id": scope.owner_id, "workspace_id": scope.workspace_id,
        "template_id": definition.template_id, "template_revision": definition.revision,
        "step_key": step.step_key, "adapter_ref": _catalog_dict(adapter), "contract": json.loads(resolved.snapshot),
    }
    frozen = ResolvedContract(scope.owner_id, scope.workspace_id, step.step_key, resolved,
                              canonical_json(payload), canonical_digest(payload))
    return DagResolvedContract(frozen, tuple(sorted(pins, key=lambda item: item.ref_key)))
