"""Generation history is a bounded preparation proposal, never admission."""
import builtins
import hashlib
from copy import deepcopy
from dataclasses import fields, is_dataclass, replace

import pytest

from fleet_core.artifact_receive import artifact_inputs
from fleet_core.workflow.contract import parse_resolved, reference_values
from fleet_core.workflow.contract_types import (
    ArtifactReference,
    AuthorizedInputs,
    CatalogRef,
    CodeRevisionReference,
    InputBinding,
    NamedReference,
    PriorOutputReference,
)
from fleet_core.workflow.dag_resolver import DagProducerPin, DagResolvedContract
from fleet_core.workflow.errors import WorkflowValidationError
from fleet_core.workflow.identity import canonical_json
from hub.domain.workflow_dag_preparation import (
    DagAncestorEdge,
    DagGenerationEvidence,
    DagGenerationOutput,
    DagGenerationRef,
    DagGenerationRow,
    DagInputArtifact,
    DagPreparationFootprint,
    DagPreparationScope,
    DagPreparedCodeMaterial,
    DagPreparedGenerationFacts,
    build_preparation_candidate,
    validate_live_preparation,
    validate_persisted_preparation,
    validate_preparation_candidate,
)
from hub.domain.workflow_evidence import ValidationEvidence
from hub.infrastructure.workflow_dag_execution_adapter import resolve_execution_contract
from tests.test_workflow_dag import definition, diamond, parse, prior, step
from tests.test_workflow_dag_execution_facts import facts
from tests.test_workflow_dag_projection import success


def _identity(current, row):
    return DagGenerationRef(current.scope.owner_id, current.scope.workspace_id,
                            current.scope.workflow_id, row.step_key, row.generation)


def _freeze(current, step_key, resolution, *, historical=False):
    from fleet_core.workflow.dag import dag_ancestors

    rows = {row.step_key: row for row in current.steps}
    consumer = rows[step_key]
    ref = _identity(current, consumer)
    ancestors = set(dag_ancestors(current.definition, step_key))
    positions = {item.step_key: index for index, item in enumerate(current.definition.steps)}
    producers = tuple(DagGenerationRow(_identity(current, row), positions[key], not historical, row)
                      for key, row in sorted(rows.items()) if key in ancestors)
    edges = tuple(DagAncestorEdge(ref, row.identity, current.scope.definition_digest) for row in producers)
    outputs = tuple(DagGenerationOutput(_identity(current, rows[item.step_key]), item.output_key,
                                        item.artifact)
                    for item in current.outputs if item.step_key in ancestors)
    evidence = tuple(DagGenerationEvidence(_identity(current, rows[item.step_key]), item.evidence,
                    item.source, item.report, item.content_digest, not historical)
                    for item in current.evidence_headers if item.step_key in ancestors)
    return DagPreparedGenerationFacts(
        DagPreparationScope(current.scope.owner_id, current.scope.workspace_id, current.scope.workflow_id,
                            current.scope.definition_digest, current.scope.workflow_revision),
        current.workflow, DagGenerationRow(ref, positions[step_key], not historical, consumer), edges,
        producers, outputs, evidence,
        tuple(DagInputArtifact(ref, key, artifact) for key, artifact in sorted(artifact_inputs(resolution.resolved))),
        DagPreparationFootprint(0, 0, 0, 0, 0, 0))


def _prepared_fixture(*, historical=False, consumer_generation=1):
    data = diamond()
    data['steps'][-1]['contract']['input_refs'] = [prior('code')]
    data['steps'].append(step('unrelated'))
    graph = parse(data)
    current = facts(graph, {key: success(graph, key) for key in ('code', 'review-a', 'review-b')})
    current = replace(current, steps=tuple(replace(row, generation=consumer_generation)
                      if row.step_key == 'join' else row for row in current.steps))
    output = next(item.artifact for item in current.outputs if item.step_key == 'code')
    resolution = resolve_execution_contract(current, AuthorizedInputs('owner', 'workspace', 'join',
        CatalogRef('executor', 1), (InputBinding('source', 'owner', 'workspace', output,
                                               PriorOutputReference('code', 'source')),)))
    current = replace(current, steps=tuple(replace(row, state='waiting_node', target_key='target',
                      resolved_snapshot=resolution.resolved.snapshot, resolved_digest=resolution.resolved.digest,
                      wait_deadline=120.0) if row.step_key == 'join' else row for row in current.steps))
    frozen = _freeze(current, 'join', resolution, historical=historical)
    if historical:
        for key in ('code', 'review-a', 'review-b', 'join'):
            current = _regenerate_current_with_identical_output(current, key)
    return frozen, current


def _prepared_root_fixture():
    current = facts(parse(definition([step('root')])))
    resolution = resolve_execution_contract(current, AuthorizedInputs('owner', 'workspace', 'root',
                                               CatalogRef('executor', 1), ()))
    row = replace(current.steps[0], state='waiting_node', wait_deadline=120.0,
                  resolved_snapshot=resolution.resolved.snapshot, resolved_digest=resolution.resolved.digest)
    return _freeze(replace(current, steps=(row,)), 'root', resolution)


def _regenerate_current_with_identical_output(current, step_key):
    return replace(current,
        steps=tuple(replace(item, generation=item.generation + 1) if item.step_key == step_key else item
                    for item in current.steps),
        outputs=tuple(replace(item, generation=item.generation + 1) if item.step_key == step_key else item
                      for item in current.outputs),
        evidence_headers=tuple(replace(item, generation=item.generation + 1)
                               if item.step_key == step_key else item for item in current.evidence_headers))


def test_empty_ancestor_root_requires_real_resolved_freeze():
    frozen = _prepared_root_fixture()
    assert frozen.edges == frozen.producers == frozen.input_artifacts == ()
    assert frozen.consumer.step.resolved_snapshot is not None
    assert validate_persisted_preparation(frozen) is frozen


def test_history_closure_accepts_retained_exact_producer_generation():
    frozen, current = _prepared_fixture(historical=True)
    assert not frozen.consumer.is_current
    assert validate_persisted_preparation(frozen) is frozen
    with pytest.raises(WorkflowValidationError, match='dag_generation_conflict'):
        validate_live_preparation(frozen, current, now=110)


def test_live_same_content_new_generation_is_not_pin_replay():
    frozen, current = _prepared_fixture()
    changed = _regenerate_current_with_identical_output(current, 'review-a')
    with pytest.raises(WorkflowValidationError, match='dag_generation_conflict'):
        validate_live_preparation(frozen, changed, now=110)


def _candidate_fixture():
    frozen, current = _prepared_fixture()
    resolved = parse_resolved(frozen.consumer.step.resolved_snapshot)
    artifact = frozen.input_artifacts[0].artifact
    resolution = DagResolvedContract(resolved, (DagProducerPin('source', 'code', 1, 'source', artifact),))
    return frozen, current, build_preparation_candidate(current, step_key='join', resolution=resolution,
                                                       input_target='target')


def test_live_and_candidate_preserve_original_exact_values():
    frozen, current, candidate = _candidate_fixture()
    assert validate_live_preparation(frozen, current, now=110) is frozen
    assert validate_preparation_candidate(candidate, current) is candidate
    assert tuple(item.step_key for item in candidate.ancestors) == ('code', 'review-a', 'review-b')
    assert len(candidate.resolution.producer_pins) == 1
    pending = replace(current, steps=tuple(replace(row, state='pending', resolved_snapshot=None,
        resolved_digest=None, target_key=None, wait_deadline=None) if row.step_key == 'join' else row
        for row in current.steps))
    assert validate_preparation_candidate(candidate, pending) is candidate


@pytest.mark.parametrize('corrupt', [
    'missing-edge', 'extra-edge', 'duplicate-edge', 'foreign-edge', 'edge-digest', 'edge-generation',
    'missing-producer', 'bool-current', 'position', 'contract', 'missing-output', 'missing-evidence',
    'subject', 'validator', 'extra-input', 'case-input', 'artifact-collision', 'footprint',
    'pending', 'dispatch', 'active', 'unresolved', 'workflow-version', 'scope',
])
def test_persistent_negative_closure_matrix(corrupt):
    value, _ = _prepared_fixture()
    if corrupt == 'missing-edge':
        value = replace(value, edges=value.edges[:-1])
    elif corrupt in {'extra-edge', 'duplicate-edge'}:
        value = replace(value, edges=value.edges + (value.edges[-1],))
    elif corrupt == 'foreign-edge':
        edge = value.edges[0]
        value = replace(value, edges=(replace(edge, producer=replace(edge.producer, owner_id='other')),)
                        + value.edges[1:])
    elif corrupt in {'edge-digest', 'edge-generation'}:
        edge = value.edges[0]
        edge = replace(edge, definition_digest='a' * 64) if corrupt == 'edge-digest' else replace(
            edge, producer=replace(edge.producer, generation=2))
        value = replace(value, edges=(edge,) + value.edges[1:])
    elif corrupt == 'missing-producer':
        value = replace(value, producers=value.producers[:-1])
    elif corrupt in {'bool-current', 'position', 'contract', 'subject'}:
        producer = value.producers[0]
        if corrupt == 'bool-current':
            producer = replace(producer, is_current=1)
        elif corrupt == 'position':
            producer = replace(producer, position=1)
        elif corrupt == 'contract':
            producer = replace(producer, step=replace(producer.step, contract_snapshot=b'{}'))
        else:
            producer = replace(producer, step=replace(producer.step, subject_digest='b' * 64))
        value = replace(value, producers=(producer,) + value.producers[1:])
    elif corrupt == 'missing-output':
        value = replace(value, producer_outputs=value.producer_outputs[1:])
    elif corrupt == 'missing-evidence':
        value = replace(value, producer_evidence=value.producer_evidence[1:])
    elif corrupt == 'validator':
        header = value.producer_evidence[0]
        value = replace(value, producer_evidence=(replace(header,
            evidence=replace(header.evidence, validator_ref='other@1')),) + value.producer_evidence[1:])
    elif corrupt == 'extra-input':
        value = replace(value, input_artifacts=value.input_artifacts + (
            replace(value.input_artifacts[0], ref_key='extra'),))
    elif corrupt == 'case-input':
        value = replace(value, input_artifacts=(replace(value.input_artifacts[0], ref_key='Source'),))
    elif corrupt == 'artifact-collision':
        evidence = value.producer_evidence[0]
        value = replace(value, producer_evidence=(replace(evidence, report=replace(
            value.producer_outputs[0].artifact, sha256='c' * 64)),) + value.producer_evidence[1:])
    elif corrupt == 'footprint':
        value = replace(value, footprint=replace(value.footprint, writer_leases=1))
    elif corrupt in {'pending', 'dispatch', 'active', 'unresolved'}:
        changes = {'state': 'pending'} if corrupt == 'pending' else {'dispatch_stage': 'intent'} if corrupt == 'dispatch' else (
            {'active_deadline': 115.0} if corrupt == 'active' else {'resolved_snapshot': None, 'resolved_digest': None})
        value = replace(value, consumer=replace(value.consumer, step=replace(value.consumer.step, **changes)))
    elif corrupt == 'workflow-version':
        value = replace(value, workflow=replace(value.workflow, workflow_definition_version=1))
    else:
        value = replace(value, scope=replace(value.scope, workspace_id='other'))
    with pytest.raises(WorkflowValidationError, match='dag_preparation_facts_invalid'):
        validate_persisted_preparation(value)


@pytest.mark.parametrize('state', ['waiting_node', 'ready', 'waiting_approval', 'paused', 'failed', 'cancelled'])
def test_persistent_retains_durable_states_and_expired_deadlines(state):
    value = _prepared_root_fixture()
    value = replace(value, consumer=replace(value.consumer, step=replace(value.consumer.step,
        state=state, wait_deadline=1)))
    assert validate_persisted_preparation(value) is value


def test_prepared_root_always_retains_the_original_finite_wait_deadline():
    frozen = _prepared_root_fixture()
    changed = replace(frozen, consumer=replace(frozen.consumer,
        step=replace(frozen.consumer.step, wait_deadline=None)))
    with pytest.raises(WorkflowValidationError, match='dag_preparation_facts_invalid'):
        validate_persisted_preparation(changed)


@pytest.mark.parametrize('corrupt', ['expired', 'drain', 'frozen', 'pause', 'cancel'])
def test_live_gates_fail_without_mutating_history(corrupt):
    frozen, current = _prepared_fixture()
    if corrupt in {'drain', 'frozen'}:
        current = replace(current, admission_mode=corrupt)
    elif corrupt in {'pause', 'cancel'}:
        current = replace(current, workflow=replace(current.workflow, **{corrupt + '_requested': True}))
    with pytest.raises(WorkflowValidationError, match='dag_preparation_facts_invalid'):
        validate_live_preparation(frozen, current, now=120 if corrupt == 'expired' else 110)
    assert frozen.consumer.step.wait_deadline == 120


@pytest.mark.parametrize('now', [True, float('nan'), float('inf'), -1, 10 ** 1000])
def test_live_time_is_bounded_before_float_conversion(now):
    frozen, current = _prepared_fixture()
    with pytest.raises(WorkflowValidationError, match='dag_preparation_facts_invalid'):
        validate_live_preparation(frozen, current, now=now)


def test_live_ignores_cached_verdict_but_preserves_evidence_identity():
    frozen, current = _prepared_fixture()
    current = replace(current, steps=tuple(replace(row, validation_state='failed') for row in current.steps))
    assert validate_live_preparation(frozen, current, now=110) is frozen
    header = current.evidence_headers[0]
    changed = replace(current, evidence_headers=(replace(header, content_digest='c' * 64),)
                      + current.evidence_headers[1:])
    with pytest.raises(WorkflowValidationError, match='dag_resolved_conflict'):
        validate_live_preparation(frozen, changed, now=110)


@pytest.mark.parametrize('corrupt,code', [
    ('revision', 'dag_generation_conflict'), ('generation', 'dag_generation_conflict'),
    ('ancestor-subset', 'dag_generation_conflict'), ('unused-ancestor', 'dag_generation_conflict'),
    ('definition', 'dag_resolved_conflict'), ('target', 'dag_resolved_conflict'),
    ('pin', 'dag_resolved_conflict'), ('budget', 'dag_preparation_facts_invalid'),
])
def test_candidate_negative_matrix(corrupt, code):
    _, current, candidate = _candidate_fixture()
    if corrupt == 'revision':
        candidate = replace(candidate, workflow_revision=2)
    elif corrupt == 'generation':
        candidate = replace(candidate, consumer=replace(candidate.consumer, generation=2))
    elif corrupt == 'ancestor-subset':
        candidate = replace(candidate, ancestors=candidate.ancestors[:1])
    elif corrupt == 'unused-ancestor':
        current = _regenerate_current_with_identical_output(current, 'review-a')
    elif corrupt == 'definition':
        candidate = replace(candidate, definition_digest='c' * 64)
    elif corrupt == 'target':
        candidate = replace(candidate, input_target='changed')
    elif corrupt == 'pin':
        pin = candidate.resolution.producer_pins[0]
        candidate = replace(candidate, resolution=replace(candidate.resolution,
            producer_pins=(replace(pin, generation=2),)))
    else:
        from hub.domain.workflow_dag_execution_facts import DagStepBudgetFact
        current = replace(current, step_budgets=(DagStepBudgetFact('join', 1, True, 10, 2,
                                                                   'reserved', None, None, None),))
    with pytest.raises(WorkflowValidationError, match=code):
        validate_preparation_candidate(candidate, current)


def _slot_cases(value, path=()):
    if is_dataclass(value):
        for field in fields(value):
            yield path, field.name
            yield from _slot_cases(getattr(value, field.name), path + (field.name,))
    elif type(value) is tuple:
        # One instance of each exact nested shape suffices for field coverage.
        seen = set()
        for index, item in enumerate(value):
            if type(item) not in seen:
                seen.add(type(item))
                yield from _slot_cases(item, path + (index,))


_SAMPLE, _CURRENT, _CANDIDATE = _candidate_fixture()


@pytest.mark.parametrize('boundary,value', [(validate_persisted_preparation, _SAMPLE),
    (lambda value: validate_preparation_candidate(value, _CURRENT), _CANDIDATE)])
def test_every_preparation_and_resolution_slot_is_required(boundary, value):
    for path, name in _slot_cases(value):
        broken = deepcopy(value)
        target = broken
        for part in path:
            target = target[part] if type(part) is int else getattr(target, part)
        object.__delattr__(target, name)
        with pytest.raises(WorkflowValidationError, match='dag_preparation_facts_invalid'):
            boundary(broken)


@pytest.mark.parametrize('value', [True, 1.0, -1, 10 ** 1000])
def test_footprint_requires_exact_bounded_integer_zero(value):
    frozen = _prepared_root_fixture()
    with pytest.raises(WorkflowValidationError, match='dag_preparation_facts_invalid'):
        validate_persisted_preparation(replace(frozen,
            footprint=replace(frozen.footprint, dispatches=value)))


def _direct_root(data):
    graph = parse(definition([data]))
    current = facts(graph)
    contract = graph.steps[0].contract
    resolution = resolve_execution_contract(current, AuthorizedInputs('owner', 'workspace', 'root',
        CatalogRef('executor', 1), tuple(InputBinding(item.ref_key, 'owner', 'workspace', item.reference)
                                       for item in contract.input_refs + contract.context_refs)))
    candidate = build_preparation_candidate(current, step_key='root', resolution=resolution, input_target='target')
    current = replace(current, steps=(replace(current.steps[0], state='waiting_node', target_key='target',
        wait_deadline=120.0, resolved_snapshot=resolution.resolved.snapshot,
        resolved_digest=resolution.resolved.digest),))
    return _freeze(current, 'root', resolution), current, candidate


@pytest.mark.parametrize('kind', ['artifact', 'code_revision', 'context'])
def test_direct_immutable_references_preserve_original_identity(kind):
    data = step('root')
    if kind == 'artifact':
        data['contract']['input_refs'] = [{'ref_key': 'source', 'kind': kind,
            'artifact_id': 'direct', 'sha256': 'a' * 64, 'size': 10}]
    elif kind == 'code_revision':
        data['contract']['input_refs'] = [{'ref_key': 'source', 'kind': kind, 'repository_id': 'repo',
            'base_commit': 'a' * 40, 'head_commit': 'b' * 40, 'tree_id': 'c' * 40,
            'source_bundle': {'artifact_id': 'bundle', 'sha256': 'd' * 64, 'size': 10}}]
    else:
        data['contract']['context_refs'] = [{'ref_key': 'memory', 'kind': 'memory', 'ref_id': 'fixed', 'revision': 1}]
    frozen, current, candidate = _direct_root(data)
    assert validate_persisted_preparation(frozen) is frozen
    assert validate_live_preparation(frozen, current, now=110) is frozen
    assert validate_preparation_candidate(candidate, current) is candidate
    assert len(frozen.input_artifacts) == (0 if kind == 'context' else 1)


def _max_fixture():
    nodes = []
    for index in range(32):
        data = step(f'n{index:02}', (f'n{index - 1:02}',) if index else ())
        data['contract'].update(objective='x', capability_requirements=[])
        data['contract']['output_specs'] = [{'output_key': f'o{number:02}', 'kind': 'artifact',
            'required': True, 'max_bytes': 100} for number in range(16 if index < 31 else 1)]
        nodes.append(data)
    graph = parse(definition(nodes))
    changes = {}
    for index in range(31):
        key = f'n{index:02}'
        changes[key] = success(graph, key)
        changes[key]['evidence'] = tuple(ValidationEvidence(f'e-{index:02}-{number:02}',
            'source-check@1', 'a' * 64, 'passed') for number in range(32))
    current = facts(graph, changes)
    resolution = resolve_execution_contract(current, AuthorizedInputs('owner', 'workspace', 'n31',
                                                                      CatalogRef('executor', 1), ()))
    current = replace(current, steps=current.steps[:-1] + (replace(current.steps[-1], state='waiting_node',
        wait_deadline=120.0, resolved_snapshot=resolution.resolved.snapshot,
        resolved_digest=resolution.resolved.digest),))
    return _freeze(current, 'n31', resolution)


def test_exact_31_ancestor_496_output_992_evidence_limits_and_one_over():
    frozen = _max_fixture()
    assert (len(frozen.producers), len(frozen.producer_outputs), len(frozen.producer_evidence)) == (31, 496, 992)
    assert validate_persisted_preparation(frozen) is frozen
    for field in ('producers', 'edges', 'producer_outputs', 'producer_evidence'):
        values = getattr(frozen, field)
        with pytest.raises(WorkflowValidationError, match='dag_preparation_facts_invalid'):
            validate_persisted_preparation(replace(frozen, **{field: values + (values[-1],)}))


def test_exact_32_input_limit_and_one_over():
    data = step('root')
    data['contract']['input_refs'] = [{'ref_key': f'i{index:02}', 'kind': 'artifact', 'artifact_id': f'input-{index}',
                                         'sha256': 'a' * 64, 'size': 10} for index in range(16)]
    data['contract']['context_refs'] = [{'ref_key': f'c{index:02}', 'kind': 'memory', 'ref_id': f'memory-{index}',
                                           'revision': 1} for index in range(16)]
    frozen, _, _ = _direct_root(data)
    # Original schema permits 16 refs in each input/context list. Fixed
    # memory/summary contexts do not emit artifact_inputs, so 32 artifact input
    # triples are currently unreachable; the DTO retains its conservative cap.
    assert len(frozen.input_artifacts) == 16
    assert validate_persisted_preparation(frozen) is frozen
    from hub.domain.workflow_dag_preparation import _shape
    structural_maximum = replace(frozen, input_artifacts=frozen.input_artifacts * 2)
    _shape(structural_maximum, DagPreparedGenerationFacts)
    with pytest.raises(WorkflowValidationError, match='dag_preparation_facts_invalid'):
        validate_persisted_preparation(replace(frozen, input_artifacts=structural_maximum.input_artifacts +
                                             (frozen.input_artifacts[-1],)))


def test_persistent_never_calls_current_graph_resolver(monkeypatch):
    import hub.domain.workflow_dag_preparation as preparation

    frozen, _ = _prepared_fixture(historical=True)
    def forbidden(*args, **kwargs):
        raise AssertionError('history must not fabricate current graph')
    monkeypatch.setattr(preparation, 'resolve_dag_contract', forbidden)
    assert validate_persisted_preparation(frozen) is frozen


def _code_fixture(*, consumed):
    from fleet_core.workflow.contract import parse_contract
    from fleet_core.workflow.contract_types import CodeRevisionReference
    from fleet_core.workflow.dag_resolver import (
        DagCurrentOutput,
        DagCurrentStep,
        resolve_dag_contract,
    )
    from hub.domain.workflow_dag_execution_facts import DagCodePublicationOutputFact

    data = definition([step('code'), step('join', ('code',))])
    data['steps'][0]['contract']['output_specs'] = [{'output_key': 'source', 'kind': 'code_revision', 'required': True,
                                                      'result_schema': {'type': 'object'}}]
    if consumed:
        data['steps'][1]['contract']['input_refs'] = [prior('code')]
    graph = parse(data)
    current = facts(graph, {'code': success(graph, 'code')})
    code = CodeRevisionReference('repo', 'a' * 40, 'b' * 40, 'c' * 40,
                                ArtifactReference('bundle', 'd' * 64, 10))
    output = current.outputs[0]
    current = replace(current, outputs=(DagCodePublicationOutputFact(output.step_key, output.generation,
        output.output_key, output.state, ArtifactReference('publication', 'e' * 64, 50)),))
    resolution = resolve_dag_contract(graph, AuthorizedInputs('owner', 'workspace', 'join', CatalogRef('executor', 1),
        (InputBinding('source', 'owner', 'workspace', code, PriorOutputReference('code', 'source')),)
        if consumed else ()),
        current_steps=tuple(DagCurrentStep(row.step_key, row.generation, row.state) for row in current.steps),
        current_outputs=(DagCurrentOutput('code', 1, 'source', 'succeeded', code),) if consumed else (),
        contract_override=parse_contract(current.steps[-1].contract_snapshot))
    # Build the history fixture explicitly: code metadata is the publication
    # envelope, while only direct/source references contain immutable bundles.
    pending = current
    current = replace(current, steps=current.steps[:-1] + (replace(current.steps[-1], state='waiting_node',
        target_key='target', wait_deadline=120.0, resolved_snapshot=resolution.resolved.snapshot,
        resolved_digest=resolution.resolved.digest),))
    ref = _identity(current, current.steps[-1])
    producer = DagGenerationRow(_identity(current, current.steps[0]), 0, True, current.steps[0])
    header = current.evidence_headers[0]
    frozen = DagPreparedGenerationFacts(DagPreparationScope('owner', 'workspace', 'workflow',
        current.scope.definition_digest, 1), current.workflow, DagGenerationRow(ref, 1, True, current.steps[-1]),
        (DagAncestorEdge(ref, producer.identity, current.scope.definition_digest),), (producer,),
        (DagGenerationOutput(producer.identity, 'source', current.outputs[0].publication_artifact),),
        (DagGenerationEvidence(producer.identity, header.evidence, header.source, header.report,
                               header.content_digest, True),),
        tuple(DagInputArtifact(ref, key, artifact) for key, artifact in artifact_inputs(resolution.resolved)),
        DagPreparationFootprint(0, 0, 0, 0, 0, 0))
    return frozen, current, pending, resolution


def test_consumed_prior_code_is_rejected_before_resolver_for_stored_and_candidate(monkeypatch):
    import hub.domain.workflow_dag_preparation as preparation

    frozen, _, pending, resolution = _code_fixture(consumed=True)
    def forbidden(*args, **kwargs):
        raise AssertionError('prior code must be rejected before core resolver')
    monkeypatch.setattr(preparation, 'resolve_dag_contract', forbidden)
    for call in (lambda: validate_persisted_preparation(frozen),
                 lambda: build_preparation_candidate(pending, step_key='join', resolution=resolution,
                                                       input_target='target')):
        with pytest.raises(WorkflowValidationError, match='dag_code_output_preparation_unsupported'):
            call()


def test_unconsumed_code_envelope_is_retained_as_metadata_only():
    frozen, current, pending, resolution = _code_fixture(consumed=False)
    assert validate_persisted_preparation(frozen) is frozen
    assert validate_live_preparation(frozen, current, now=110) is frozen
    candidate = build_preparation_candidate(pending, step_key='join', resolution=resolution, input_target='target')
    assert len(candidate.ancestors) == 1 and candidate.resolution.producer_pins == ()


def _code_material_fixture():
    frozen, current, pending, resolution = _code_fixture(consumed=True)
    revision = resolution.resolved.contract.input_refs[0].reference
    raw = canonical_json({'schema_version': 1, 'executor_id': 'executor',
        'source_revision': reference_values((NamedReference('source', revision),))[0]})
    publication = ArtifactReference('publication', hashlib.sha256(raw).hexdigest(), len(raw))
    frozen = replace(frozen, producer_outputs=(replace(frozen.producer_outputs[0], artifact=publication),))
    current = replace(current, outputs=(replace(current.outputs[0], publication_artifact=publication),))
    pending = replace(pending, outputs=(replace(pending.outputs[0], publication_artifact=publication),))
    material = DagPreparedCodeMaterial(frozen.scope, frozen.producers[0].identity, 'source',
                                      publication, raw, revision.source_bundle)
    return frozen, current, pending, resolution, material


def test_exact_code_material_validates_history_live_and_candidate_without_storage():
    frozen, current, pending, resolution, material = _code_material_fixture()
    assert validate_persisted_preparation(frozen, code_materials=(material,)) is frozen
    assert validate_live_preparation(frozen, current, now=110, code_materials=(material,)) is frozen
    candidate = build_preparation_candidate(pending, step_key='join', resolution=resolution,
        input_target='target', code_materials=(material,))
    assert candidate.code_materials == (material,)
    assert validate_preparation_candidate(candidate, pending) is candidate


def test_code_material_validation_keeps_domain_free_of_storage_and_application_imports(monkeypatch):
    frozen, _, _, _, material = _code_material_fixture()
    original = builtins.__import__
    def pure_import(name, *args, **kwargs):
        if name.startswith(('hub.infrastructure', 'hub.application', 'hub.platform')):
            raise AssertionError(f'domain attempted impure import: {name}')
        return original(name, *args, **kwargs)
    monkeypatch.setattr(builtins, '__import__', pure_import)
    assert validate_persisted_preparation(frozen, code_materials=(material,)) is frozen


def test_pure_historical_validator_requires_material_for_every_consumed_code_output():
    from hub.domain.workflow_dag_code_publications import (
        validated_prepared_code_publications,
    )

    frozen, _, _, _, _ = _code_material_fixture()
    with pytest.raises(WorkflowValidationError, match='dag_code_output_resolution_required'):
        validated_prepared_code_publications(frozen, ())


def test_partial_material_resolution_error_survives_domain_preparation_wrapper(monkeypatch):
    import hub.domain.workflow_dag_code_publications as pure

    frozen, _, _, _, material = _code_material_fixture()
    def missing(*args, **kwargs):
        raise WorkflowValidationError('dag_code_output_resolution_required')
    monkeypatch.setattr(pure, 'validated_prepared_code_publications', missing)
    with pytest.raises(WorkflowValidationError, match='dag_code_output_resolution_required'):
        validate_persisted_preparation(frozen, code_materials=(material,))


@pytest.mark.parametrize('corrupt', ['owner', 'workspace', 'workflow', 'definition', 'revision',
    'producer-owner', 'producer-workspace', 'producer-workflow', 'generation', 'output',
    'publication', 'raw-kind', 'raw-hash', 'bundle', 'duplicate', 'extra'])
def test_prepared_code_material_rejects_foreign_extra_or_changed_values(corrupt):
    frozen, _, _, _, material = _code_material_fixture()
    if corrupt in {'owner', 'workspace', 'workflow', 'definition', 'revision'}:
        field = {'owner': 'owner_id', 'workspace': 'workspace_id', 'workflow': 'workflow_id',
                 'definition': 'definition_digest', 'revision': 'workflow_revision'}[corrupt]
        changed = 2 if corrupt == 'revision' else 'f' * 64 if corrupt == 'definition' else 'other'
        material = replace(material, scope=replace(material.scope, **{field: changed}))
    elif corrupt.startswith('producer-'):
        field = corrupt.removeprefix('producer-') + '_id'
        material = replace(material, producer=replace(material.producer, **{field: 'other'}))
    elif corrupt == 'generation':
        material = replace(material, producer=replace(material.producer, generation=2))
    elif corrupt == 'output':
        material = replace(material, output_key='other')
    elif corrupt == 'publication':
        material = replace(material, publication_artifact=replace(material.publication_artifact, sha256='f' * 64))
    elif corrupt == 'raw-kind':
        material = replace(material, raw=bytearray(material.raw))
    elif corrupt == 'raw-hash':
        material = replace(material, raw=b'0' * len(material.raw))
    elif corrupt == 'bundle':
        material = replace(material, source_bundle=replace(material.source_bundle, sha256='f' * 64))
    materials = (material, material) if corrupt == 'duplicate' else (material,)
    if corrupt == 'extra':
        materials += (replace(material, output_key='unused'),)
    with pytest.raises(WorkflowValidationError, match='dag_preparation_facts_invalid'):
        validate_persisted_preparation(frozen, code_materials=materials)


@pytest.mark.parametrize('path,field', [((), item.name) for item in fields(DagPreparedCodeMaterial)] + [
    (('scope',), 'workflow_id'), (('producer',), 'generation'),
    (('publication_artifact',), 'size'), (('source_bundle',), 'sha256')])
def test_prepared_code_material_missing_slots_have_bounded_error(path, field):
    from tests.test_workflow_dag_execution_facts import _without_slot

    frozen, _, _, _, material = _code_material_fixture()
    with pytest.raises(WorkflowValidationError, match='dag_preparation_facts_invalid'):
        validate_persisted_preparation(frozen, code_materials=(_without_slot(material, path, field),))


def test_historical_code_material_retains_original_generation_when_current_has_changed():
    frozen, current, _, _, material = _code_material_fixture()
    historical = replace(frozen, producers=tuple(replace(row, is_current=False) for row in frozen.producers),
        consumer=replace(frozen.consumer, is_current=False))
    assert validate_persisted_preparation(historical, code_materials=(material,)) is historical
    changed = _regenerate_current_with_identical_output(current, 'code')
    with pytest.raises(WorkflowValidationError, match='dag_generation_conflict'):
        validate_live_preparation(historical, changed, now=110, code_materials=(material,))


def test_code_material_reference_identity_must_match_frozen_resolved_revision():
    frozen, _, _, _, material = _code_material_fixture()
    changed_revision = CodeRevisionReference('different-repository', 'e' * 40, 'f' * 40, '1' * 40,
        material.source_bundle)
    raw = canonical_json({'schema_version': 1, 'executor_id': 'executor',
        'source_revision': reference_values((NamedReference('source', changed_revision),))[0]})
    publication = replace(material.publication_artifact, sha256=hashlib.sha256(raw).hexdigest(), size=len(raw))
    material = replace(material, publication_artifact=publication, raw=raw)
    frozen = replace(frozen, producer_outputs=(replace(frozen.producer_outputs[0], artifact=publication),))
    with pytest.raises(WorkflowValidationError, match='dag_preparation_facts_invalid'):
        validate_persisted_preparation(frozen, code_materials=(material,))


@pytest.mark.parametrize('kind', ['prior_step_output', 'code_revision'])
def test_code_context_refs_are_rejected_by_the_existing_contract_schema(kind):
    data = definition([step('code'), step('join', ('code',))])
    reference = prior('code') if kind == 'prior_step_output' else {
        'ref_key': 'source', 'kind': 'code_revision', 'repository_id': 'repo', 'base_commit': 'a' * 40,
        'head_commit': 'b' * 40, 'tree_id': 'c' * 40,
        'source_bundle': {'artifact_id': 'bundle', 'sha256': 'd' * 64, 'size': 10}}
    data['steps'][1]['contract']['context_refs'] = [reference]
    with pytest.raises(WorkflowValidationError, match='invalid_context_kind'):
        parse(data)


def test_changed_current_consumed_artifact_is_resolved_conflict():
    _, current, candidate = _candidate_fixture()
    output = current.outputs[0]
    changed = replace(current, outputs=(replace(output, artifact=replace(output.artifact, sha256='c' * 64)),)
                      + current.outputs[1:])
    with pytest.raises(WorkflowValidationError, match='dag_resolved_conflict'):
        validate_preparation_candidate(candidate, changed)


@pytest.mark.parametrize('field', ['next_poll_at', 'created_at', 'updated_at'])
def test_giant_integer_workflow_times_have_bounded_failure(field):
    value = _prepared_root_fixture()
    with pytest.raises(WorkflowValidationError, match='dag_preparation_facts_invalid'):
        validate_persisted_preparation(replace(value, workflow=replace(value.workflow, **{field: 10 ** 1000})))


def test_mutable_tuples_subclasses_invalid_utf8_and_oversized_bytes_fail_bounded():
    class String(str):
        pass
    frozen, _ = _prepared_fixture()
    invalid = [replace(frozen, producers=list(frozen.producers)),
        replace(frozen, scope=replace(frozen.scope, owner_id=String('owner'))),
        replace(frozen, scope=replace(frozen.scope, owner_id='\ud800')),
        replace(frozen, workflow=replace(frozen.workflow, definition_snapshot=b'x' * 65537)),
        replace(frozen, consumer=replace(frozen.consumer, step=replace(frozen.consumer.step,
            wait_deadline=10 ** 1000)))]
    for value in invalid:
        with pytest.raises(WorkflowValidationError, match='dag_preparation_facts_invalid'):
            validate_persisted_preparation(value)


@pytest.mark.parametrize('count', [1, -1, True, False, 0.0, 10 ** 1000])
def test_root_only_footprint_blocks_persistent_and_live(count):
    frozen, current = _prepared_fixture()
    frozen = replace(frozen, footprint=replace(frozen.footprint, root_budgets=count))
    for call in (lambda: validate_persisted_preparation(frozen),
                 lambda: validate_live_preparation(frozen, current, now=110)):
        with pytest.raises(WorkflowValidationError, match='dag_preparation_facts_invalid'):
            call()


def test_candidate_refuses_workflow_root_budget_even_without_child_reservation():
    from hub.domain.workflow_dag_execution_facts import DagRootBudgetFact

    _, current, candidate = _candidate_fixture()
    current = replace(current, root_budget=DagRootBudgetFact(1000, 100, 0, 0, 'reserved'))
    with pytest.raises(WorkflowValidationError, match='dag_preparation_facts_invalid'):
        validate_preparation_candidate(candidate, current)


@pytest.mark.parametrize('state', ['pending', 'waiting_node'])
@pytest.mark.parametrize('deadline', [None, 1, 120.0])
def test_first_freeze_after_defer_keeps_existing_finite_wait_timer_without_clock_claim(state, deadline):
    _, current, candidate = _candidate_fixture()
    current = replace(current, steps=tuple(replace(row, state=state, resolved_snapshot=None,
        resolved_digest=None, target_key=None, wait_deadline=deadline) if row.step_key == 'join' else row
        for row in current.steps))
    result = build_preparation_candidate(current, step_key='join', resolution=candidate.resolution,
                                         input_target='target')
    assert validate_preparation_candidate(result, current) is result
    assert next(row for row in current.steps if row.step_key == 'join').wait_deadline == deadline


@pytest.mark.parametrize('corrupt', ['partial-snapshot', 'partial-digest', 'target-unresolved',
                                   'ready-unresolved', 'pending-resolved', 'null-target-replay'])
def test_first_freeze_and_replay_reject_partial_or_mismatching_state(corrupt):
    _, current, candidate = _candidate_fixture()
    changes = {'state': 'waiting_node', 'resolved_snapshot': None, 'resolved_digest': None, 'target_key': None}
    if corrupt == 'partial-snapshot':
        changes['resolved_snapshot'] = candidate.resolution.resolved.snapshot
    elif corrupt == 'partial-digest':
        changes['resolved_digest'] = candidate.resolution.resolved.digest
    elif corrupt == 'target-unresolved':
        changes['target_key'] = 'target'
    elif corrupt == 'ready-unresolved':
        changes['state'] = 'ready'
    elif corrupt == 'pending-resolved':
        changes = {'state': 'pending'}
    else:
        changes = {'target_key': None}
    current = replace(current, steps=tuple(replace(row, **changes) if row.step_key == 'join' else row
                                          for row in current.steps))
    with pytest.raises(WorkflowValidationError):
        validate_preparation_candidate(candidate, current)


def test_candidate_checks_input_identity_against_unconsumed_ancestor_outputs():
    data = diamond()
    data['steps'][-1]['contract']['input_refs'] = [{'ref_key': 'direct', 'kind': 'artifact',
        'artifact_id': 'out-review-a-source', 'sha256': 'c' * 64, 'size': 10}]
    graph = parse(data)
    current = facts(graph, {key: success(graph, key) for key in ('code', 'review-a', 'review-b')})
    # The original resolver only checks outputs supplied to it. Here the input
    # is direct, so the preparation closure must additionally notice its clash
    # with an unconsumed ancestor publication.
    from fleet_core.workflow.dag_resolver import DagCurrentStep, resolve_dag_contract
    ref = graph.steps[-1].contract.input_refs[0].reference
    resolution = resolve_dag_contract(graph, AuthorizedInputs('owner', 'workspace', 'join', CatalogRef('executor', 1),
        (InputBinding('direct', 'owner', 'workspace', ref),)),
        current_steps=tuple(DagCurrentStep(row.step_key, row.generation, row.state) for row in current.steps),
        current_outputs=())
    with pytest.raises(WorkflowValidationError, match='dag_preparation_facts_invalid'):
        build_preparation_candidate(current, step_key='join', resolution=resolution, input_target='target')


@pytest.mark.parametrize('same_bundle', [False, True])
def test_historical_direct_code_identity_requires_one_immutable_bundle(same_bundle):
    import json

    from fleet_core.workflow.contract import parse_contract
    from fleet_core.workflow.identity import canonical_digest, canonical_json

    data = step('root')
    refs = []
    for index in range(2):
        refs.append({'ref_key': f'code{index}', 'kind': 'code_revision', 'repository_id': 'repo',
            'base_commit': 'a' * 40, 'head_commit': 'b' * 40, 'tree_id': 'c' * 40,
            'source_bundle': {'artifact_id': 'bundle' if same_bundle else f'bundle-{index}',
                              'sha256': 'd' * 64, 'size': 10}})
    data['contract']['input_refs'] = refs
    graph = parse(definition([data]))
    current = facts(graph)
    # Original core resolver correctly rejects the conflicting case. Construct
    # persisted canonical bytes independently to exercise history's own check.
    contract = parse_contract(graph.steps[0].contract.snapshot)
    payload = {'schema_version': 1, 'owner_id': 'owner', 'workspace_id': 'workspace',
        'step_key': 'root', 'template_id': graph.template_id, 'template_revision': graph.revision,
        'adapter_ref': {'id': 'executor', 'revision': 1}, 'contract': json.loads(contract.snapshot)}
    resolved = parse_resolved(canonical_json(payload))
    assert resolved.digest == canonical_digest(payload)
    resolution = DagResolvedContract(resolved, ())
    current = replace(current, steps=(replace(current.steps[0], state='waiting_node', wait_deadline=120.0,
        resolved_snapshot=resolved.snapshot, resolved_digest=resolved.digest),))
    frozen = _freeze(current, 'root', resolution)
    for call in (lambda: validate_persisted_preparation(frozen),
                 lambda: validate_live_preparation(frozen, current, now=110)):
        if same_bundle:
            assert call() is frozen
        else:
            with pytest.raises(WorkflowValidationError, match='dag_preparation_facts_invalid'):
                call()
