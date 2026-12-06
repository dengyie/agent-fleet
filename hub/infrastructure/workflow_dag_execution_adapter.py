"""Pure bridge from exact original-store metadata to the D3a input resolver."""
from __future__ import annotations

from fleet_core.workflow.contract import parse_contract
from fleet_core.workflow.contract_types import (
    ArtifactReference,
    AuthorizedInputs,
    CatalogRef,
    CodeRevisionReference,
    ContextReference,
    InputBinding,
    PriorOutputReference,
)
from fleet_core.workflow.dag_resolver import (
    DagCurrentOutput,
    DagCurrentStep,
    DagResolvedContract,
    resolve_dag_contract,
)
from fleet_core.workflow.errors import WorkflowValidationError
from hub.domain.workflow_dag_code_publications import (
    DagCodePublicationMaterial,
    requested_code_outputs,
    validated_code_publications,
)
from hub.domain.workflow_dag_execution_facts import (
    DagArtifactOutputFact,
    DagExecutionFacts,
    _require_fields,
    validate_execution_facts,
)
from hub.domain.workflow_dag_preparation import DagPreparedCodeMaterial


def resolve_execution_contract(
    facts: DagExecutionFacts, authorized_inputs: AuthorizedInputs, *,
    code_publications: tuple[DagCodePublicationMaterial | DagPreparedCodeMaterial, ...] = (),
) -> DagResolvedContract:
    facts = validate_execution_facts(facts)
    _require_fields(authorized_inputs, AuthorizedInputs, code="invalid_resolution")
    _require_fields(authorized_inputs.adapter_ref, CatalogRef, code="invalid_resolution")
    if ((authorized_inputs.owner_id, authorized_inputs.workspace_id) != (facts.scope.owner_id, facts.scope.workspace_id)
            or type(authorized_inputs.step_key) is not str):
        raise WorkflowValidationError("invalid_resolution")
    if type(authorized_inputs.bindings) is not tuple or len(authorized_inputs.bindings) > 32:
        raise WorkflowValidationError("invalid_resolution")
    for binding in authorized_inputs.bindings:
        _require_fields(binding, InputBinding, code="invalid_resolution")
        if any(type(value) is not str for value in (binding.ref_key, binding.owner_id, binding.workspace_id)):
            raise WorkflowValidationError("invalid_resolution")
        reference = binding.reference
        if type(reference) not in (ArtifactReference, CodeRevisionReference, ContextReference):
            raise WorkflowValidationError("invalid_resolution")
        _require_fields(reference, type(reference), code="invalid_resolution")
        if type(reference) is CodeRevisionReference:
            _require_fields(reference.source_bundle, ArtifactReference, code="invalid_resolution")
        if binding.source is not None:
            _require_fields(binding.source, PriorOutputReference, code="invalid_resolution")
            if any(type(value) is not str for value in (binding.source.step_key, binding.source.output_key)):
                raise WorkflowValidationError("invalid_resolution")
    steps = {item.step_key: item for item in facts.steps}
    target = steps.get(authorized_inputs.step_key)
    if target is None:
        raise WorkflowValidationError("unknown_step")
    contract = parse_contract(target.contract_snapshot)
    requested = requested_code_outputs(facts, target.step_key)
    revisions = validated_code_publications(facts, code_publications, requested_outputs=requested)
    current_steps = tuple(DagCurrentStep(item.step_key, item.generation, item.state) for item in facts.steps)
    current_outputs = tuple(DagCurrentOutput(item.step_key, item.generation, item.output_key, item.state,
        item.artifact if type(item) is DagArtifactOutputFact else revisions[(item.step_key, item.output_key)])
        for item in facts.outputs if (type(item) is DagArtifactOutputFact
            or (item.step_key, item.output_key) in requested))
    return resolve_dag_contract(facts.definition, authorized_inputs, current_steps=current_steps,
                               current_outputs=current_outputs, contract_override=contract)
