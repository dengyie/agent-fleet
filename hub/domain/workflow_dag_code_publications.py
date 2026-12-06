"""Pure bounded code-publication material validation for exact DAG generations.

Envelope bytes establish a reference closure. They grant no storage access,
archive validity, preparation, receipt, or execution authority.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass

from jsonschema.exceptions import SchemaError
from referencing.exceptions import Unresolvable

from fleet_core.workflow.contract import parse_contract, parse_resolved
from fleet_core.workflow.contract_types import (
    ArtifactReference,
    CodeRevisionReference,
    OutputSpec,
    PriorOutputReference,
    ResolvedContract,
    WorkContract,
)
from fleet_core.workflow.dag import WorkflowDagDefinition, dag_ancestors
from fleet_core.workflow.dag_resolver import _remember_reference
from fleet_core.workflow.errors import WorkflowValidationError
from hub.domain.workflow_dag_execution_facts import (
    DagArtifactOutputFact,
    DagCodePublicationOutputFact,
    DagExecutionFacts,
    DagExecutionScope,
    _artifact,
    _require_fields,
    _same_value,
    validate_execution_facts,
)
from hub.domain.workflow_dag_preparation import (
    DagGenerationOutput,
    DagPreparedCodeMaterial,
    DagPreparedGenerationFacts,
    _definition,
    _producer_closure,
    _row,
    _shape,
)
from hub.domain.workflow_external_output_parser import (
    WorkflowExternalOutputsError,
    parse_code_revision_output,
)

MAX_CODE_PUBLICATION_BYTES = 65536
MAX_TOTAL_CODE_PUBLICATION_BYTES = 1048576
MAX_CODE_PUBLICATION_MATERIALS = 32


@dataclass(frozen=True, slots=True)
class DagCodePublicationMaterial:
    scope: DagExecutionScope
    step_key: str
    generation: int
    output_key: str
    publication_artifact: ArtifactReference
    raw: bytes
    source_bundle: ArtifactReference


def _invalid() -> WorkflowValidationError:
    return WorkflowValidationError("dag_code_publication_invalid")


def _checked(call, *args, **kwargs):
    try:
        return call(*args, **kwargs)
    except WorkflowValidationError as exc:
        if str(exc) in {"dag_code_publication_invalid", "dag_code_publication_limit",
                        "dag_code_output_resolution_required"}:
            raise
        raise _invalid() from exc
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError, RecursionError) as exc:
        raise _invalid() from exc


def _requested_code_outputs(definition: WorkflowDagDefinition, contract: WorkContract) -> tuple[tuple[str, str], ...]:
    specs = {(step.step_key, spec.output_key): spec for step in definition.steps
             for spec in step.contract.output_specs}
    requested = set()
    for named in contract.input_refs + contract.context_refs:
        source = named.reference
        if type(source) is PriorOutputReference:
            spec = specs.get((source.step_key, source.output_key))
            if spec is None or not spec.required:
                raise _invalid()
            if spec.kind == "code_revision":
                requested.add((source.step_key, source.output_key))
    return tuple(sorted(requested))


def requested_code_outputs(facts: DagExecutionFacts, step_key: str) -> tuple[tuple[str, str], ...]:
    """Select only code outputs referenced by this consumer's stored contract."""
    def select():
        validate_execution_facts(facts)
        if type(step_key) is not str:
            raise _invalid()
        target = next((row for row in facts.steps if row.step_key == step_key), None)
        if target is None:
            raise _invalid()
        return _requested_code_outputs(facts.definition, parse_contract(target.contract_snapshot))

    return _checked(select)


def selected_code_outputs(
    facts: DagExecutionFacts, requested_outputs: tuple[tuple[str, str], ...] | None = None,
) -> tuple[DagCodePublicationOutputFact, ...]:
    """Bound selected facts before an adapter reads any envelope bytes."""
    def select():
        validate_execution_facts(facts)
        all_outputs = tuple(item for item in facts.outputs if type(item) is DagCodePublicationOutputFact)
        if requested_outputs is None:
            outputs = all_outputs
        else:
            if (type(requested_outputs) is not tuple or len(requested_outputs) > MAX_CODE_PUBLICATION_MATERIALS
                    or any(type(item) is not tuple or len(item) != 2
                           or any(type(value) is not str for value in item) for item in requested_outputs)
                    or len(set(requested_outputs)) != len(requested_outputs)):
                raise _invalid()
            available = {(item.step_key, item.output_key): item for item in all_outputs}
            if not set(requested_outputs).issubset(available):
                raise WorkflowValidationError("dag_code_output_resolution_required")
            outputs = tuple(available[key] for key in requested_outputs)
        if (any(item.publication_artifact.size > MAX_CODE_PUBLICATION_BYTES for item in outputs)
                or sum(item.publication_artifact.size for item in outputs) > MAX_TOTAL_CODE_PUBLICATION_BYTES):
            raise WorkflowValidationError("dag_code_publication_limit")
        return outputs

    return _checked(select)


def parse_code_publication(raw: bytes, spec) -> CodeRevisionReference:
    """Use the one shared envelope/schema parser with DAG failure taxonomy."""
    try:
        return parse_code_revision_output(raw, spec)
    except (WorkflowExternalOutputsError, WorkflowValidationError, SchemaError, Unresolvable,
            AttributeError, KeyError, TypeError, ValueError, OverflowError, RecursionError) as exc:
        raise _invalid() from exc


def _checked_revision(material, publication: ArtifactReference, spec, identities: dict,
                      *, total: int) -> tuple[CodeRevisionReference, int]:
    _artifact(material.publication_artifact, max_bytes=MAX_CODE_PUBLICATION_BYTES)
    _artifact(material.source_bundle)
    if not _same_value(publication, material.publication_artifact) or type(material.raw) is not bytes:
        raise _invalid()
    total += len(material.raw)
    if len(material.raw) > MAX_CODE_PUBLICATION_BYTES or total > MAX_TOTAL_CODE_PUBLICATION_BYTES:
        raise WorkflowValidationError("dag_code_publication_limit")
    if len(material.raw) != publication.size or hashlib.sha256(material.raw).hexdigest() != publication.sha256:
        raise _invalid()
    revision = parse_code_publication(material.raw, spec)
    if not _same_value(revision.source_bundle, material.source_bundle):
        raise _invalid()
    _remember_reference(revision, identities)
    return revision, total


def _as_current(material, facts: DagExecutionFacts) -> DagCodePublicationMaterial:
    if type(material) is DagPreparedCodeMaterial:
        _shape(material, DagPreparedCodeMaterial)
        producer, scope = material.producer, material.scope
        if ((scope.owner_id, scope.workspace_id, scope.workflow_id, scope.definition_digest, scope.workflow_revision) !=
                (facts.scope.owner_id, facts.scope.workspace_id, facts.scope.workflow_id,
                 facts.scope.definition_digest, facts.scope.workflow_revision)
                or (producer.owner_id, producer.workspace_id, producer.workflow_id) !=
                (scope.owner_id, scope.workspace_id, scope.workflow_id)):
            raise _invalid()
        material = DagCodePublicationMaterial(facts.scope, producer.step_key, producer.generation,
            material.output_key, material.publication_artifact, material.raw, material.source_bundle)
    _require_fields(material, DagCodePublicationMaterial, code="dag_code_publication_invalid")
    if (not _same_value(facts.scope, material.scope) or type(material.step_key) is not str
            or type(material.output_key) is not str or type(material.generation) is not int):
        raise _invalid()
    return material


def validated_code_publications(
    facts: DagExecutionFacts, materials: tuple[DagCodePublicationMaterial | DagPreparedCodeMaterial, ...],
    *, requested_outputs: tuple[tuple[str, str], ...] | None = None,
) -> dict[tuple[str, str], CodeRevisionReference]:
    """Validate exact current-fact closure over pre-read bytes without IO."""
    def validate():
        outputs = selected_code_outputs(facts, requested_outputs)
        if type(materials) is not tuple or len(materials) > len(outputs):
            raise _invalid()
        expected = {(item.step_key, item.output_key): item for item in outputs}
        specs = {(item.step_key, spec.output_key): spec for item in facts.definition.steps
                 for spec in item.contract.output_specs}
        identities: dict[object, object] = {}
        for evidence in facts.evidence_headers:
            _remember_reference(evidence.report, identities)
        for output in facts.outputs:
            reference = output.artifact if type(output) is DagArtifactOutputFact else output.publication_artifact
            _remember_reference(reference, identities)
        result, total = {}, 0
        for supplied in materials:
            material = _as_current(supplied, facts)
            key = (material.step_key, material.output_key)
            output = expected.get(key)
            if output is None or key in result or material.generation != output.generation:
                raise _invalid()
            revision, total = _checked_revision(material, output.publication_artifact, specs[key],
                                                identities, total=total)
            result[key] = revision
        if set(result) != set(expected):
            raise WorkflowValidationError("dag_code_output_resolution_required")
        return result

    return _checked(validate)


def _historical_selection(facts: DagPreparedGenerationFacts):
    _shape(facts, DagPreparedGenerationFacts)
    definition = _definition(facts)
    contract = _row(facts.consumer, facts.scope, definition)
    requested = _requested_code_outputs(definition, contract)
    ancestors = set(dag_ancestors(definition, facts.consumer.identity.step_key))
    refs = tuple(edge.producer for edge in facts.edges)
    if (len(set(refs)) != len(refs) or {ref.step_key for ref in refs} != ancestors
            or not _same_value(refs, tuple(row.identity for row in facts.producers))
            or any(not _same_value(edge.consumer, facts.consumer.identity)
                   or edge.definition_digest != facts.scope.definition_digest for edge in facts.edges)):
        raise _invalid()
    _producer_closure(facts, definition)
    producers = {row.identity.step_key: row for row in facts.producers}
    outputs = {(item.producer, item.output_key): item for item in facts.producer_outputs}
    specs = {(step.step_key, spec.output_key): spec for step in definition.steps
             for spec in step.contract.output_specs}
    expected = {}
    for step_key, output_key in requested:
        producer = producers.get(step_key)
        if producer is None or producer.identity not in refs:
            raise _invalid()
        output = outputs.get((producer.identity, output_key))
        if output is None:
            raise _invalid()
        expected[(producer.identity, output_key)] = (output, specs[(step_key, output_key)])
    return expected


def selected_prepared_code_outputs(
    facts: DagPreparedGenerationFacts,
) -> tuple[tuple[DagGenerationOutput, OutputSpec], ...]:
    """Return consumed historical publication facts and their output specs.

    This selector reads only the bounded preparation metadata.  The caller
    owns storage access and must still validate the returned material closure.
    """
    def select():
        expected = _historical_selection(facts)
        if len(expected) > MAX_CODE_PUBLICATION_MATERIALS:
            raise WorkflowValidationError("dag_code_publication_limit")
        outputs = tuple((output, spec) for output, spec in expected.values())
        if (any(output.artifact.size > MAX_CODE_PUBLICATION_BYTES for output, _ in outputs)
                or sum(output.artifact.size for output, _ in outputs) > MAX_TOTAL_CODE_PUBLICATION_BYTES):
            raise WorkflowValidationError("dag_code_publication_limit")
        return outputs

    return _checked(select)


def validated_prepared_code_publications(
    facts: DagPreparedGenerationFacts, materials: tuple[DagPreparedCodeMaterial, ...], *,
    resolved: ResolvedContract | None = None,
) -> dict[tuple[str, str], CodeRevisionReference]:
    """Validate requested code envelopes against exact retained generations."""
    def validate():
        expected = _historical_selection(facts)
        if (type(materials) is not tuple or len(materials) > MAX_CODE_PUBLICATION_MATERIALS
                or len(materials) > len(expected)):
            raise _invalid()
        identities: dict[object, object] = {}
        for artifact in tuple(item.artifact for item in facts.producer_outputs) + tuple(
                item.report for item in facts.producer_evidence) + tuple(item.artifact for item in facts.input_artifacts):
            _remember_reference(artifact, identities)
        retained = resolved
        if retained is None and facts.consumer.step.resolved_snapshot is not None:
            retained = parse_resolved(facts.consumer.step.resolved_snapshot)
        if retained is not None:
            _shape(retained, ResolvedContract)
            for named in retained.contract.input_refs + retained.contract.context_refs:
                if type(named.reference) in (ArtifactReference, CodeRevisionReference):
                    _remember_reference(named.reference, identities)
        result, total = {}, 0
        for material in materials:
            _shape(material, DagPreparedCodeMaterial)
            if not _same_value(material.scope, facts.scope):
                raise _invalid()
            key = (material.producer, material.output_key)
            item = expected.get(key)
            if item is None or key in result:
                raise _invalid()
            output, spec = item
            revision, total = _checked_revision(material, output.artifact, spec, identities, total=total)
            result[key] = revision
        if set(result) != set(expected):
            raise WorkflowValidationError("dag_code_output_resolution_required")
        return {(producer.step_key, output_key): revision for (producer, output_key), revision in result.items()}

    return _checked(validate)
