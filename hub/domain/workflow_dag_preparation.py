"""Pure, bounded preparation history and current-snapshot proposals.

These values retain generation identity. They neither read storage nor authorize
execution, publication, artifact delivery or admission.
"""
from __future__ import annotations

import hashlib
import json
import types
from dataclasses import dataclass, fields, is_dataclass, replace
from functools import lru_cache
from typing import Literal, Union, get_args, get_origin, get_type_hints

from fleet_core.artifact_receive import artifact_inputs
from fleet_core.workflow.contract import (
    _binding_map,
    _catalog,
    _contract,
    _contract_dict,
    _id,
    _resolve,
    parse_contract,
    parse_resolved,
    rebind_contract,
)
from fleet_core.workflow.contract_types import (
    ArtifactReference,
    AuthorizedInputs,
    CodeRevisionReference,
    InputBinding,
    PriorOutputReference,
    ResolvedContract,
    WorkContract,
)
from fleet_core.workflow.dag import (
    WorkflowDagDefinition,
    dag_ancestors,
    parse_dag_definition,
)
from fleet_core.workflow.dag_resolver import (
    DAG_CURRENT_STATES,
    DagCurrentOutput,
    DagCurrentStep,
    DagResolvedContract,
    _remember_reference,
    resolve_dag_contract,
)
from fleet_core.workflow.errors import WorkflowValidationError
from fleet_core.workflow.identity import digest_value, validate_reference
from hub.domain.workflow_dag_execution_facts import (
    DagArtifactOutputFact,
    DagCodePublicationOutputFact,
    DagExecutionFacts,
    _artifact,
    _same_value,
    validate_execution_facts,
)
from hub.domain.workflow_evidence import (
    VALIDATION_STATES,
    ValidationEvidence,
    validation_state,
)
from hub.domain.workflow_records import WorkflowRecord, WorkflowStepRecord

MAX_PREPARED_ANCESTORS = 31
MAX_PREPARED_OUTPUTS = 31 * 16
MAX_PREPARED_EVIDENCE = 31 * 32
MAX_PREPARED_INPUTS = 32
_MAX_BYTES = 65536
_MAX_INTEGER = 9007199254740991
_DURABLE_STATES = frozenset({'waiting_node', 'ready', 'waiting_approval', 'paused', 'failed', 'cancelled'})
_CONFLICTS = frozenset({'dag_generation_conflict', 'dag_resolved_conflict',
                      'dag_code_output_preparation_unsupported', 'dag_code_output_resolution_required',
                      'context_resolution_required'})
_MISSING = object()


@dataclass(frozen=True, slots=True)
class DagPreparationScope:
    owner_id: str
    workspace_id: str
    workflow_id: str
    definition_digest: str
    workflow_revision: int


@dataclass(frozen=True, slots=True)
class DagGenerationRef:
    owner_id: str
    workspace_id: str
    workflow_id: str
    step_key: str
    generation: int


@dataclass(frozen=True, slots=True)
class DagGenerationRow:
    identity: DagGenerationRef
    position: int
    is_current: bool
    step: WorkflowStepRecord


@dataclass(frozen=True, slots=True)
class DagAncestorEdge:
    consumer: DagGenerationRef
    producer: DagGenerationRef
    definition_digest: str


@dataclass(frozen=True, slots=True)
class DagGenerationOutput:
    producer: DagGenerationRef
    output_key: str
    artifact: ArtifactReference


@dataclass(frozen=True, slots=True)
class DagGenerationEvidence:
    producer: DagGenerationRef
    evidence: ValidationEvidence
    source: str
    report: ArtifactReference
    content_digest: str
    is_current: bool


@dataclass(frozen=True, slots=True)
class DagInputArtifact:
    consumer: DagGenerationRef
    ref_key: str
    artifact: ArtifactReference


@dataclass(frozen=True, slots=True)
class DagPreparedCodeMaterial:
    """Ephemeral envelope bytes bound to one exact retained producer output."""

    scope: DagPreparationScope
    producer: DagGenerationRef
    output_key: str
    publication_artifact: ArtifactReference
    raw: bytes
    source_bundle: ArtifactReference


@dataclass(frozen=True, slots=True)
class DagPreparationFootprint:
    dispatches: int
    child_budgets: int
    capability_reservations: int
    capability_bindings: int
    writer_leases: int
    root_budgets: int


@dataclass(frozen=True, slots=True)
class DagPreparedGenerationFacts:
    scope: DagPreparationScope
    workflow: WorkflowRecord
    consumer: DagGenerationRow
    edges: tuple[DagAncestorEdge, ...]
    producers: tuple[DagGenerationRow, ...]
    producer_outputs: tuple[DagGenerationOutput, ...]
    producer_evidence: tuple[DagGenerationEvidence, ...]
    input_artifacts: tuple[DagInputArtifact, ...]
    footprint: DagPreparationFootprint


@dataclass(frozen=True, slots=True)
class DagPreparationCandidate:
    workflow_revision: int
    definition_digest: str
    consumer: DagGenerationRef
    resolution: DagResolvedContract
    ancestors: tuple[DagGenerationRef, ...]
    input_target: str | None
    code_materials: tuple[DagPreparedCodeMaterial, ...] = ()


@dataclass(frozen=True, slots=True)
class DagPreparationResult:
    consumer: DagGenerationRef
    workflow_revision: int
    resolved_digest: str
    state: Literal['waiting_node', 'ready']
    changed: bool


def _invalid() -> WorkflowValidationError:
    return WorkflowValidationError('dag_preparation_facts_invalid')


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


def _shape(value: object, kind: object, *, depth: int = 0, limit: int = 1024) -> None:
    """Preflight every slot and exact scalar before semantic helpers read it."""
    if depth > 32 or not _accepts(kind, value):
        raise _invalid()
    origin = get_origin(kind)
    if origin in (Union, types.UnionType):
        kind = next(item for item in get_args(kind) if _accepts(item, value))
        origin = get_origin(kind)
    actual = type(value)
    if is_dataclass(actual):
        hints = _hints(actual)
        slots = fields(actual)
        if any(getattr(value, item.name, _MISSING) is _MISSING for item in slots):
            raise _invalid()
        for item in slots:
            bound = 1024
            if actual is DagPreparedGenerationFacts:
                bound = {'edges': MAX_PREPARED_ANCESTORS, 'producers': MAX_PREPARED_ANCESTORS,
                         'producer_outputs': MAX_PREPARED_OUTPUTS, 'producer_evidence': MAX_PREPARED_EVIDENCE,
                         'input_artifacts': MAX_PREPARED_INPUTS}.get(item.name, bound)
            elif actual is DagPreparationCandidate and item.name == 'ancestors':
                bound = MAX_PREPARED_ANCESTORS
            elif ((actual is DagPreparationCandidate and item.name == 'code_materials')
                  or (actual is DagResolvedContract and item.name == 'producer_pins')):
                bound = MAX_PREPARED_INPUTS
            elif actual is WorkContract or actual is WorkflowStepRecord:
                bound = 32
            _shape(getattr(value, item.name), hints[item.name], depth=depth + 1, limit=bound)
        return
    if actual is tuple:
        if len(value) > limit:
            raise _invalid()
        args = get_args(kind)
        if len(args) != 2 or args[1] is not Ellipsis:
            raise _invalid()
        for item in value:
            _shape(item, args[0], depth=depth + 1)
    elif actual is str:
        if len(value) > _MAX_BYTES or len(value.encode('utf-8')) > _MAX_BYTES:
            raise _invalid()
    elif actual is bytes:
        if len(value) > _MAX_BYTES:
            raise _invalid()
    elif actual is int:
        if not 0 <= value <= _MAX_INTEGER:
            raise _invalid()
    elif actual is float and not 0 <= value <= 253402300799:
        raise _invalid()


def _checked(call, *args, **kwargs):
    try:
        return call(*args, **kwargs)
    except WorkflowValidationError as exc:
        if str(exc) in _CONFLICTS:
            raise
        raise _invalid() from exc
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError, RecursionError) as exc:
        raise _invalid() from exc


def _ref_key(ref: DagGenerationRef) -> tuple:
    return ref.owner_id, ref.workspace_id, ref.workflow_id, ref.step_key, ref.generation


def _identity(scope, row: WorkflowStepRecord) -> DagGenerationRef:
    return DagGenerationRef(scope.owner_id, scope.workspace_id, scope.workflow_id, row.step_key, row.generation)


def _validate_identity(ref: DagGenerationRef, scope) -> None:
    for value in (ref.owner_id, ref.workspace_id, ref.workflow_id):
        validate_reference(value)
    _id(ref.step_key)
    if ((ref.owner_id, ref.workspace_id, ref.workflow_id) !=
            (scope.owner_id, scope.workspace_id, scope.workflow_id) or ref.generation < 1):
        raise _invalid()


def _time(value: object) -> None:
    if type(value) not in (int, float) or not 0 <= value <= 253402300799:
        raise _invalid()


def _definition(facts: DagPreparedGenerationFacts) -> WorkflowDagDefinition:
    scope, workflow = facts.scope, facts.workflow
    for value in (scope.owner_id, scope.workspace_id, scope.workflow_id):
        validate_reference(value)
    digest_value(scope.definition_digest)
    if (scope.workflow_revision < 1 or workflow.workflow_definition_version != 2
            or (workflow.owner_id, workflow.workspace_id, workflow.workflow_id,
                workflow.definition_digest, workflow.revision) !=
            (scope.owner_id, scope.workspace_id, scope.workflow_id,
             scope.definition_digest, scope.workflow_revision)
            or hashlib.sha256(workflow.definition_snapshot).hexdigest() != scope.definition_digest):
        raise _invalid()
    for value in (workflow.next_poll_at, workflow.created_at, workflow.updated_at):
        _time(value)
    if (workflow.execution_state not in (DAG_CURRENT_STATES - {'pending', 'ready', 'dispatching'}) | {'queued'}
            or workflow.validation_state not in VALIDATION_STATES
            or workflow.acceptance_state not in {'not_requested', 'pending', 'accepted', 'rejected'}):
        raise _invalid()
    if workflow.reason_code is not None:
        validate_reference(workflow.reason_code)
    definition = parse_dag_definition(workflow.definition_snapshot)
    if definition.snapshot != workflow.definition_snapshot:
        raise _invalid()
    return definition


def _resolved(snapshot: bytes, digest: str, scope, step_key: str,
              definition: WorkflowDagDefinition) -> ResolvedContract:
    digest_value(digest)
    resolved = parse_resolved(snapshot)
    payload = json.loads(snapshot)
    if (resolved.snapshot != snapshot or resolved.digest != digest
            or (resolved.owner_id, resolved.workspace_id, resolved.step_key) !=
            (scope.owner_id, scope.workspace_id, step_key)
            or (payload['template_id'], payload['template_revision']) !=
            (definition.template_id, definition.revision)):
        raise _invalid()
    return resolved


def _row(row: DagGenerationRow, scope, definition: WorkflowDagDefinition) -> WorkContract:
    _validate_identity(row.identity, scope)
    declared = {item.step_key: (index, item) for index, item in enumerate(definition.steps)}
    match = declared.get(row.identity.step_key)
    if match is None:
        raise _invalid()
    position, step = match
    record = row.step
    if (row.position != position or record.step_key != row.identity.step_key
            or record.generation != row.identity.generation or record.kind != step.kind
            or record.generation > step.contract.budget.max_generations
            or record.state not in DAG_CURRENT_STATES or record.validation_state not in VALIDATION_STATES
            or record.contract_snapshot is None
            or (record.resolved_snapshot is None) != (record.resolved_digest is None)):
        raise _invalid()
    for value in (record.reason_code, record.target_key):
        if value is not None:
            validate_reference(value)
    if record.subject_digest is not None:
        digest_value(record.subject_digest)
    for value in (record.active_deadline, record.wait_deadline):
        if value is not None:
            _time(value)
    if record.dispatch_stage is not None and record.dispatch_stage not in {'intent', 'sending', 'bound', 'unknown'}:
        raise _invalid()
    if len(record.output_keys) > 16 or len(set(record.output_keys)) != len(record.output_keys):
        raise _invalid()
    for key in record.output_keys:
        _id(key)
    for evidence in record.evidence:
        _evidence_header(evidence)
    contract = parse_contract(record.contract_snapshot)
    if (contract.snapshot != record.contract_snapshot or
            not _same_value(rebind_contract(step.contract, contract.input_refs), contract)):
        raise _invalid()
    if record.resolved_snapshot is not None:
        resolved = _resolved(record.resolved_snapshot, record.resolved_digest, scope, record.step_key, definition)
        _rebuild(contract, resolved, scope, record.step_key, definition)
    return contract


def _evidence_header(evidence: ValidationEvidence) -> None:
    ValidationEvidence(evidence.evidence_key, evidence.validator_ref, evidence.subject_digest, evidence.result)


def _reject_prior_code(contract: WorkContract, definition: WorkflowDagDefinition,
                       resolved_code_outputs: set[tuple[str, str]] | None = None) -> None:
    specs = {(item.step_key, spec.output_key): spec for item in definition.steps for spec in item.contract.output_specs}
    for named in contract.input_refs + contract.context_refs:
        source = named.reference
        if type(source) is PriorOutputReference:
            spec = specs.get((source.step_key, source.output_key))
            if spec is None:
                raise _invalid()
            if (spec.kind == 'code_revision' and
                    (resolved_code_outputs is None or (source.step_key, source.output_key) not in resolved_code_outputs)):
                raise WorkflowValidationError('dag_code_output_preparation_unsupported')


def _prepared_code_outputs(facts: DagPreparedGenerationFacts,
                           materials: tuple[DagPreparedCodeMaterial, ...], resolved=None) -> dict:
    """Load the pure sibling validator after preparation DTOs are defined."""
    if type(materials) is not tuple:
        raise _invalid()
    if not materials:
        return {}
    from hub.domain.workflow_dag_code_publications import (
        validated_prepared_code_publications,
    )

    return validated_prepared_code_publications(facts, materials, resolved=resolved)


def _inputs(contract: WorkContract, resolved: ResolvedContract, scope, step_key: str) -> AuthorizedInputs:
    original = {item.ref_key: item.reference for item in contract.input_refs + contract.context_refs}
    concrete = resolved.contract.input_refs + resolved.contract.context_refs
    if len(concrete) > MAX_PREPARED_INPUTS or {item.ref_key for item in concrete} != set(original):
        raise _invalid()
    adapter = _catalog(json.loads(resolved.snapshot)['adapter_ref'])
    return AuthorizedInputs(scope.owner_id, scope.workspace_id, step_key, adapter,
        tuple(InputBinding(item.ref_key, scope.owner_id, scope.workspace_id, item.reference,
                           original[item.ref_key] if type(original[item.ref_key]) is PriorOutputReference else None)
              for item in concrete))


def _rebuild(contract: WorkContract, resolved: ResolvedContract, scope, step_key: str,
             definition: WorkflowDagDefinition) -> AuthorizedInputs:
    authorized = _inputs(contract, resolved, scope, step_key)
    bindings = _binding_map(authorized)
    specs = {(item.step_key, spec.output_key): spec for item in definition.steps for spec in item.contract.output_specs}
    rebuilt = _contract(_contract_dict(replace(contract,
        input_refs=tuple(_resolve(item, bindings, specs) for item in contract.input_refs),
        context_refs=tuple(_resolve(item, bindings, specs, context=True, schema_version=contract.schema_version)
                           for item in contract.context_refs), snapshot=b'')))
    if not _same_value(rebuilt, resolved.contract):
        raise _invalid()
    # Reuse the core's reference identity rule without fabricating a complete
    # current graph: one (repository, base, head, tree) identity has one bundle.
    # Its registry also preserves artifact-ID/triple consistency between direct
    # code bundles and artifact refs inside this frozen contract.
    identities: dict[object, object] = {}
    for named in rebuilt.input_refs:
        _remember_reference(named.reference, identities)
    return authorized


def _remember(identities: dict, artifact: ArtifactReference, *, maximum: int | None = None) -> None:
    _artifact(artifact, max_bytes=maximum)
    previous = identities.get(artifact.artifact_id)
    if previous is not None and not _same_value(previous, artifact):
        raise _invalid()
    identities[artifact.artifact_id] = artifact


def _producer_closure(facts: DagPreparedGenerationFacts, definition: WorkflowDagDefinition) -> dict:
    """Check the exact historical generation locally, without recursive graphs."""
    rows = { _ref_key(row.identity): row for row in facts.producers }
    specs = {(step.step_key, spec.output_key): spec for step in definition.steps for spec in step.contract.output_specs}
    outputs, evidence, identities = {}, {}, {}
    previous = None
    for item in facts.producer_outputs:
        key = _ref_key(item.producer) + (item.output_key,)
        producer = rows.get(_ref_key(item.producer))
        spec = specs.get((item.producer.step_key, item.output_key))
        _id(item.output_key)
        if producer is None or spec is None or previous is not None and key <= previous:
            raise _invalid()
        previous = key
        _remember(identities, item.artifact, maximum=65536 if spec.kind == 'code_revision' else spec.max_bytes)
        outputs[key] = item.artifact
    previous = None
    evidence_keys = set()
    for item in facts.producer_evidence:
        _evidence_header(item.evidence)
        key = _ref_key(item.producer) + (item.evidence.evidence_key,)
        producer = rows.get(_ref_key(item.producer))
        if producer is None or previous is not None and key <= previous or item.evidence.evidence_key in evidence_keys:
            raise _invalid()
        previous = key
        evidence_keys.add(item.evidence.evidence_key)
        validate_reference(item.source)
        digest_value(item.content_digest)
        _remember(identities, item.report, maximum=65536)
        evidence.setdefault(_ref_key(item.producer), []).append(item.evidence)
    for key, producer in rows.items():
        contract = _row(producer, facts.scope, definition)
        row = producer.step
        output_keys = tuple(item.output_key for item in facts.producer_outputs if _ref_key(item.producer) == key)
        headers = tuple(evidence.get(key, ()))
        required = frozenset(f'{item.id}@{item.revision}' for item in contract.validator_refs)
        if (row.state != 'succeeded' or row.output_keys != output_keys or not _same_value(row.evidence, headers)
                or any(spec.required and spec.output_key not in output_keys for spec in contract.output_specs)
                or len(headers) > 32 or any(header.validator_ref not in required or
                    header.subject_digest != row.subject_digest for header in headers)):
            raise _invalid()
        verdict = validation_state(row.subject_digest, required, headers) if row.subject_digest is not None else (
            'not_requested' if not required else 'pending')
        if verdict not in {'passed', 'not_requested'}:
            raise _invalid()
    return identities


def _validate_persisted_preparation(
    facts: DagPreparedGenerationFacts, *, code_materials: tuple[DagPreparedCodeMaterial, ...] = (),
    metadata_only: bool = False, allow_root_budget: bool = False,
) -> DagPreparedGenerationFacts:
    _shape(facts, DagPreparedGenerationFacts)
    definition = _definition(facts)
    if facts.consumer.step.contract_snapshot is None:
        raise _invalid()
    stored = parse_contract(facts.consumer.step.contract_snapshot)
    contract = _row(facts.consumer, facts.scope, definition)
    consumer = facts.consumer.step
    if (consumer.resolved_snapshot is None or consumer.wait_deadline is None
            or consumer.state not in _DURABLE_STATES
            or consumer.dispatch_stage is not None or consumer.active_deadline is not None
            or consumer.output_keys or consumer.evidence or consumer.subject_digest is not None):
        raise _invalid()
    resolved = _resolved(consumer.resolved_snapshot, consumer.resolved_digest,
                         facts.scope, consumer.step_key, definition)
    ancestors = set(dag_ancestors(definition, consumer.step_key))
    previous = None
    names = set()
    edge_refs = []
    for edge in facts.edges:
        _validate_identity(edge.consumer, facts.scope)
        _validate_identity(edge.producer, facts.scope)
        key = _ref_key(edge.producer)
        if (not _same_value(edge.consumer, facts.consumer.identity)
                or edge.definition_digest != facts.scope.definition_digest
                or previous is not None and key <= previous or edge.producer.step_key in names):
            raise _invalid()
        previous = key
        names.add(edge.producer.step_key)
        edge_refs.append(edge.producer)
    if names != ancestors or not _same_value(tuple(edge_refs), tuple(row.identity for row in facts.producers)):
        raise _invalid()
    identities = _producer_closure(facts, definition)
    code_revisions = {} if metadata_only else _prepared_code_outputs(facts, code_materials, resolved)
    if metadata_only:
        # A metadata pre-read may establish that a prior-code slot is a legal
        # historical output and that the resolved snapshot carries the right
        # concrete type.  It deliberately does not establish envelope bytes,
        # source-bundle linkage, or preparation authority.
        for named in stored.input_refs + stored.context_refs:
            source = named.reference
            if type(source) is not PriorOutputReference:
                continue
            spec = next((item for step in definition.steps if step.step_key == source.step_key
                         for item in step.contract.output_specs if item.output_key == source.output_key), None)
            producer = next((edge.producer for edge in facts.edges
                             if edge.producer.step_key == source.step_key), None)
            if spec is None or not spec.required or spec.kind != 'code_revision' or producer is None:
                continue
            if not any(item.producer == producer and item.output_key == source.output_key
                       for item in facts.producer_outputs):
                raise _invalid()
    else:
        _reject_prior_code(stored, definition, set(code_revisions))
    _rebuild(contract, resolved, facts.scope, consumer.step_key, definition)
    producers = {edge.producer.step_key: edge.producer for edge in facts.edges}
    outputs = {(_ref_key(item.producer), item.output_key): item.artifact for item in facts.producer_outputs}
    concrete = {item.ref_key: item.reference for item in resolved.contract.input_refs + resolved.contract.context_refs}
    specs = {(item.step_key, spec.output_key): spec for item in definition.steps for spec in item.contract.output_specs}
    for item in contract.input_refs + contract.context_refs:
        source = item.reference
        if type(source) is PriorOutputReference:
            producer = producers.get(source.step_key)
            spec = specs.get((source.step_key, source.output_key))
            if spec is not None and spec.kind == 'code_revision' and metadata_only:
                reference = concrete.get(item.ref_key)
                if type(reference) is not CodeRevisionReference:
                    raise _invalid()
            else:
                reference = (code_revisions.get((source.step_key, source.output_key))
                    if spec is not None and spec.kind == 'code_revision' else
                    outputs.get((_ref_key(producer), source.output_key)) if producer is not None else None)
            if spec is None or not spec.required or reference is None or not _same_value(reference, concrete[item.ref_key]):
                raise _invalid()
    expected = tuple(DagInputArtifact(facts.consumer.identity, key, artifact)
                     for key, artifact in sorted(artifact_inputs(resolved)))
    if not _same_value(expected, facts.input_artifacts):
        raise _invalid()
    for item in facts.input_artifacts:
        _remember(identities, item.artifact)
    if any(type(getattr(facts.footprint, item.name)) is not int
           or getattr(facts.footprint, item.name) != 0
           for item in fields(DagPreparationFootprint) if item.name != 'root_budgets'):
        raise _invalid()
    if (type(allow_root_budget) is not bool
            or type(facts.footprint.root_budgets) is not int
            or facts.footprint.root_budgets != int(allow_root_budget)):
        raise _invalid()
    return facts


def _current(current: DagExecutionFacts) -> DagExecutionFacts:
    _shape(current, DagExecutionFacts)
    return validate_execution_facts(current)


def _open(current: DagExecutionFacts) -> None:
    if current.admission_mode != 'open' or current.workflow.cancel_requested or current.workflow.pause_requested:
        raise _invalid()


def _validate_live_preparation(facts: DagPreparedGenerationFacts, current: DagExecutionFacts, *, now: float,
                               code_materials: tuple[DagPreparedCodeMaterial, ...] = (),
                               allow_root_budget: bool = False):
    _validate_persisted_preparation(facts, code_materials=code_materials,
                                    allow_root_budget=allow_root_budget)
    _current(current)
    _time(now)
    if ((facts.scope.owner_id, facts.scope.workspace_id, facts.scope.workflow_id, facts.scope.definition_digest) !=
            (current.scope.owner_id, current.scope.workspace_id, current.scope.workflow_id, current.scope.definition_digest)
            or facts.workflow.definition_snapshot != current.workflow.definition_snapshot):
        raise WorkflowValidationError('dag_resolved_conflict')
    if facts.scope.workflow_revision != current.scope.workflow_revision:
        raise WorkflowValidationError('dag_generation_conflict')
    rows = {row.step_key: row for row in current.steps}
    for frozen in (facts.consumer,) + facts.producers:
        row = rows.get(frozen.identity.step_key)
        if row is None or row.generation != frozen.identity.generation or not frozen.is_current:
            raise WorkflowValidationError('dag_generation_conflict')
        if not _same_value(replace(frozen.step, validation_state='not_requested'),
                           replace(row, validation_state='not_requested')):
            raise WorkflowValidationError('dag_resolved_conflict')
    _open(current)
    consumer = facts.consumer.step
    if consumer.state not in {'waiting_node', 'ready'} or consumer.wait_deadline is None or consumer.wait_deadline <= now:
        raise _invalid()
    ancestor_keys = {row.identity.step_key for row in facts.producers}
    expected_outputs = tuple(DagGenerationOutput(_identity(current.scope, rows[item.step_key]), item.output_key,
        item.artifact if type(item) is DagArtifactOutputFact else item.publication_artifact)
        for item in current.outputs if item.step_key in ancestor_keys)
    expected_evidence = tuple(DagGenerationEvidence(_identity(current.scope, rows[item.step_key]), item.evidence,
        item.source, item.report, item.content_digest, True)
        for item in current.evidence_headers if item.step_key in ancestor_keys)
    if (not _same_value(expected_outputs, facts.producer_outputs)
            or not _same_value(expected_evidence, facts.producer_evidence)):
        raise WorkflowValidationError('dag_resolved_conflict')
    return facts


def _build_preparation_candidate(current: DagExecutionFacts, *, step_key: str,
                                  resolution: DagResolvedContract, input_target: str | None,
                                  code_materials: tuple[DagPreparedCodeMaterial, ...] = (),
                                  allow_root_budget: bool = False):
    _current(current)
    _id(step_key)
    rows = {row.step_key: row for row in current.steps}
    row = rows.get(step_key)
    if row is None:
        raise _invalid()
    candidate = DagPreparationCandidate(current.scope.workflow_revision, current.scope.definition_digest,
        _identity(current.scope, row), resolution,
        tuple(sorted((_identity(current.scope, rows[key]) for key in dag_ancestors(current.definition, step_key)),
                     key=_ref_key)), input_target, code_materials)
    return _validate_preparation_candidate(candidate, current, allow_root_budget=allow_root_budget)


def _validate_preparation_candidate(candidate: DagPreparationCandidate, current: DagExecutionFacts, *,
                                    allow_root_budget: bool = False):
    if type(allow_root_budget) is not bool:
        raise _invalid()
    _shape(candidate, DagPreparationCandidate)
    _current(current)
    _validate_identity(candidate.consumer, current.scope)
    digest_value(candidate.definition_digest)
    if candidate.input_target is not None:
        validate_reference(candidate.input_target)
    rows = {row.step_key: row for row in current.steps}
    consumer = rows.get(candidate.consumer.step_key)
    if (consumer is None or candidate.workflow_revision != current.scope.workflow_revision
            or candidate.consumer.generation != consumer.generation):
        raise WorkflowValidationError('dag_generation_conflict')
    if candidate.definition_digest != current.scope.definition_digest:
        raise WorkflowValidationError('dag_resolved_conflict')
    expected_refs = tuple(sorted((_identity(current.scope, rows[key])
        for key in dag_ancestors(current.definition, consumer.step_key)), key=_ref_key))
    for ref in candidate.ancestors:
        _validate_identity(ref, current.scope)
    if not _same_value(expected_refs, candidate.ancestors):
        raise WorkflowValidationError('dag_generation_conflict')
    _open(current)
    if ((current.root_budget is not None and not allow_root_budget)
            or consumer.dispatch_stage is not None or consumer.active_deadline is not None
            or consumer.subject_digest is not None or consumer.output_keys or consumer.evidence
            or any(item.step_key == consumer.step_key and item.generation == consumer.generation
                   for item in current.dispatches + current.step_budgets)):
        raise _invalid()
    supplied = candidate.resolution.resolved
    resolved = _resolved(supplied.snapshot, supplied.digest, current.scope, consumer.step_key, current.definition)
    if not _same_value(resolved, supplied):
        raise _invalid()
    if consumer.state in {'pending', 'waiting_node'} and consumer.resolved_snapshot is None:
        # A defer may have started the existing wait timer before the first
        # freeze. Candidate validation has no clock and must not refresh it.
        if consumer.resolved_digest is not None or consumer.target_key is not None:
            raise _invalid()
    elif consumer.state in {'waiting_node', 'ready'}:
        if (consumer.resolved_snapshot != resolved.snapshot or consumer.resolved_digest != resolved.digest
                or consumer.target_key != candidate.input_target):
            raise WorkflowValidationError('dag_resolved_conflict')
    else:
        raise _invalid()
    contract = parse_contract(consumer.contract_snapshot)
    try:
        authorized = _rebuild(contract, resolved, current.scope, consumer.step_key, current.definition)
    except WorkflowValidationError as exc:
        raise WorkflowValidationError('dag_resolved_conflict') from exc
    positions = {item.step_key: index for index, item in enumerate(current.definition.steps)}
    frozen_rows = tuple(DagGenerationRow(ref, positions[ref.step_key], True, rows[ref.step_key]) for ref in expected_refs)
    names = {ref.step_key for ref in expected_refs}
    preparation_scope = DagPreparationScope(current.scope.owner_id, current.scope.workspace_id, current.scope.workflow_id,
                                            current.scope.definition_digest, current.scope.workflow_revision)
    history = DagPreparedGenerationFacts(
        preparation_scope,
        current.workflow, DagGenerationRow(candidate.consumer, positions[consumer.step_key], True, consumer),
        tuple(DagAncestorEdge(candidate.consumer, ref, current.scope.definition_digest) for ref in expected_refs),
        frozen_rows,
        tuple(DagGenerationOutput(_identity(current.scope, rows[item.step_key]), item.output_key,
              item.artifact if type(item) is DagArtifactOutputFact else item.publication_artifact)
              for item in current.outputs if item.step_key in names),
        tuple(DagGenerationEvidence(_identity(current.scope, rows[item.step_key]), item.evidence,
              item.source, item.report, item.content_digest, True)
              for item in current.evidence_headers if item.step_key in names),
        tuple(DagInputArtifact(candidate.consumer, key, artifact) for key, artifact in sorted(artifact_inputs(resolved))),
        DagPreparationFootprint(0, 0, 0, 0, 0, 0))
    identities = _producer_closure(history, current.definition)
    code_revisions = _prepared_code_outputs(history, candidate.code_materials, resolved)
    _reject_prior_code(contract, current.definition, set(code_revisions))
    # Only consumed artifact outputs cross the core resolver boundary. Code
    # publication envelopes remain metadata and never impersonate source bundles.
    consumed = {(item.reference.step_key, item.reference.output_key) for item in contract.input_refs + contract.context_refs
                if type(item.reference) is PriorOutputReference}
    outputs = tuple(DagCurrentOutput(item.step_key, item.generation, item.output_key, item.state, item.artifact)
        for item in current.outputs if (item.step_key, item.output_key) in consumed
        and type(item) is DagArtifactOutputFact)
    outputs += tuple(DagCurrentOutput(item.step_key, item.generation, item.output_key, item.state,
                                      code_revisions[(item.step_key, item.output_key)])
        for item in current.outputs if (item.step_key, item.output_key) in consumed
        and type(item) is DagCodePublicationOutputFact)
    try:
        rebuilt = resolve_dag_contract(current.definition, authorized,
            current_steps=tuple(DagCurrentStep(row.step_key, row.generation, row.state) for row in current.steps),
            current_outputs=outputs, contract_override=contract)
    except WorkflowValidationError as exc:
        if str(exc) in {'current_producer_unavailable', 'artifact_identity_conflict', 'code_identity_conflict'}:
            raise WorkflowValidationError('dag_resolved_conflict') from exc
        raise
    if not _same_value(rebuilt, candidate.resolution):
        raise WorkflowValidationError('dag_resolved_conflict')
    for _key, artifact in artifact_inputs(resolved):
        _remember(identities, artifact)
    return candidate


def validate_persisted_preparation(
    facts: DagPreparedGenerationFacts, *, code_materials: tuple[DagPreparedCodeMaterial, ...] = (),
    allow_root_budget: bool = False,
) -> DagPreparedGenerationFacts:
    """Check retained history; no currentness, time or permit claim."""
    return _checked(_validate_persisted_preparation, facts, code_materials=code_materials,
                    allow_root_budget=allow_root_budget)


def validate_preparation_metadata(facts: DagPreparedGenerationFacts, *,
                                  allow_root_budget: bool = False) -> DagPreparedGenerationFacts:
    """Validate retained preparation metadata before reading code envelopes.

    This pre-read validates generation closure, resolved-contract shape and
    prior-code slot/type metadata.  It intentionally does not authorize a
    material-free preparation and does not prove publication or source-bundle
    bytes; callers must still pass exact prepared materials to
    :func:`validate_persisted_preparation`.
    """
    return _checked(_validate_persisted_preparation, facts, metadata_only=True,
                    allow_root_budget=allow_root_budget)


def validate_live_preparation(facts: DagPreparedGenerationFacts, current: DagExecutionFacts, *, now: float,
                              code_materials: tuple[DagPreparedCodeMaterial, ...] = (),
                              allow_root_budget: bool = False) -> DagPreparedGenerationFacts:
    """Add current generations, open gates and an unexpired wait deadline."""
    return _checked(_validate_live_preparation, facts, current, now=now, code_materials=code_materials,
                    allow_root_budget=allow_root_budget)


def build_preparation_candidate(current: DagExecutionFacts, *, step_key: str, resolution: DagResolvedContract,
                                input_target: str | None,
                                code_materials: tuple[DagPreparedCodeMaterial, ...] = (),
                                allow_root_budget: bool = False) -> DagPreparationCandidate:
    """Derive every ancestor from a real complete current read snapshot."""
    return _checked(_build_preparation_candidate, current, step_key=step_key,
                    resolution=resolution, input_target=input_target, code_materials=code_materials,
                    allow_root_budget=allow_root_budget)


def validate_preparation_candidate(candidate: DagPreparationCandidate, current: DagExecutionFacts, *,
                                   allow_root_budget: bool = False) -> DagPreparationCandidate:
    """Recompute current generations, consumed pins and fixed contract shape."""
    return _checked(_validate_preparation_candidate, candidate, current,
                    allow_root_budget=allow_root_budget)
