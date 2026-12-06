"""DAG input pins use exact current producer facts and the original envelope."""
from __future__ import annotations

import itertools
import json
from dataclasses import FrozenInstanceError, replace

import pytest

from fleet_core.workflow.contract import parse_resolved, rebind_contract, resolve_contract
from fleet_core.workflow.contract_types import (
    ArtifactReference,
    AuthorizedInputs,
    CatalogRef,
    CodeRevisionReference,
    InputBinding,
    NamedReference,
    PriorOutputReference,
)
from fleet_core.workflow.dag_resolver import (
    DagCurrentOutput,
    DagCurrentStep,
    DagProducerPin,
    resolve_dag_contract,
)
from fleet_core.workflow.errors import WorkflowValidationError
from tests.test_workflow_dag import definition, diamond, parse, prior, step


def fixture():
    data = diamond()
    data['steps'][-1]['contract']['input_refs'] = [
        prior('review-a', ref_key='left'), prior('review-b', ref_key='right'),
    ]
    graph = parse(data)
    left, right = ArtifactReference('left', 'a' * 64, 12), ArtifactReference('right', 'b' * 64, 13)
    scope = AuthorizedInputs('owner', 'workspace', 'join', CatalogRef('executor', 1), (
        InputBinding('left', 'owner', 'workspace', left, PriorOutputReference('review-a', 'source')),
        InputBinding('right', 'owner', 'workspace', right, PriorOutputReference('review-b', 'source')),
    ))
    steps = tuple(DagCurrentStep(item.step_key, 2 if item.step_key == 'review-a' else 1,
                                'pending' if item.step_key == 'join' else 'succeeded') for item in graph.steps)
    outputs = (DagCurrentOutput('review-a', 2, 'source', 'succeeded', left),
               DagCurrentOutput('review-b', 1, 'source', 'succeeded', right))
    return graph, scope, steps, outputs


def resolve(graph, scope, steps, outputs):
    return resolve_dag_contract(graph, scope, current_steps=steps, current_outputs=outputs)


def test_join_freezes_typed_current_generation_pins_and_legacy_resolved_envelope():
    graph, scope, steps, outputs = fixture()
    result = resolve(graph, scope, steps, outputs)
    assert result.producer_pins == (
        DagProducerPin('left', 'review-a', 2, 'source', outputs[0].reference),
        DagProducerPin('right', 'review-b', 1, 'source', outputs[1].reference),
    )
    assert result.resolved.contract.input_refs[0].reference == outputs[0].reference
    assert parse_resolved(result.resolved.snapshot) == result.resolved
    payload = json.loads(result.resolved.snapshot)
    assert payload['schema_version'] == 1 and payload['template_id'] == graph.template_id
    assert 'prior_step_output' not in result.resolved.snapshot.decode()
    assert 'producer_pins' not in payload
    with pytest.raises(FrozenInstanceError):
        result.producer_pins[0].generation = 3
    # A graph is still refused by the original linear resolver.
    with pytest.raises(WorkflowValidationError, match='invalid_resolution'):
        resolve_contract(graph, scope)


def test_pin_order_and_resolved_bytes_are_independent_of_dao_row_order():
    graph, scope, steps, outputs = fixture()
    expected = resolve(graph, scope, steps, outputs)
    for rows in itertools.permutations(steps):
        for published in itertools.permutations(outputs):
            assert resolve(graph, scope, rows, published) == expected
    assert resolve(graph, replace(scope, bindings=tuple(reversed(scope.bindings))), steps, outputs) == expected


@pytest.mark.parametrize('state', ['pending', 'ready', 'running', 'unknown', 'failed', 'cancelled'])
def test_published_state_cannot_override_authoritative_producer_state(state):
    graph, scope, steps, outputs = fixture()
    current = tuple(replace(item, state=state) if item.step_key == 'review-a' else item for item in steps)
    with pytest.raises(WorkflowValidationError):
        resolve(graph, scope, current, outputs)
    matching = (replace(outputs[0], state=state), outputs[1])
    with pytest.raises(WorkflowValidationError):
        resolve(graph, scope, current, matching)


@pytest.mark.parametrize('generation', [1, 3, True, False, 0, -1, 1.0, 2**53])
def test_output_generation_is_exact_and_matches_current_producer(generation):
    graph, scope, steps, outputs = fixture()
    with pytest.raises(WorkflowValidationError):
        resolve(graph, scope, steps, (replace(outputs[0], generation=generation), outputs[1]))


def test_multiple_valid_output_keys_from_one_current_producer_are_allowed():
    data = definition([step('code'), step('join', ('code',))])
    data['steps'][0]['contract']['output_specs'].append({
        'output_key': 'report', 'kind': 'artifact', 'required': True, 'max_bytes': 40,
    })
    data['steps'][1]['contract']['input_refs'] = [prior('code'), prior('code', 'report', 'report')]
    graph = parse(data)
    refs = (ArtifactReference('source', 'a' * 64, 12), ArtifactReference('report', 'b' * 64, 40))
    scope = AuthorizedInputs('owner', 'workspace', 'join', CatalogRef('executor', 1), tuple(
        InputBinding(key, 'owner', 'workspace', ref, PriorOutputReference('code', key))
        for key, ref in zip(('source', 'report'), refs)))
    steps = (DagCurrentStep('code', 2, 'succeeded'), DagCurrentStep('join', 1, 'pending'))
    outputs = tuple(DagCurrentOutput('code', 2, key, 'succeeded', ref)
                    for key, ref in zip(('source', 'report'), refs))
    assert len(resolve(graph, scope, steps, outputs).producer_pins) == 2
    for duplicate in (outputs[0], replace(outputs[0], reference=refs[1])):
        with pytest.raises(WorkflowValidationError):
            resolve(graph, scope, steps, outputs + (duplicate,))


def test_duplicate_artifact_identity_with_different_bytes_is_rejected():
    graph, scope, steps, outputs = fixture()
    changed = ArtifactReference('left', 'b' * 64, 12)
    bindings = (scope.bindings[0], replace(scope.bindings[1], reference=changed))
    with pytest.raises(WorkflowValidationError):
        resolve(graph, replace(scope, bindings=bindings), steps,
                (outputs[0], replace(outputs[1], reference=changed)))


@pytest.mark.parametrize('change', ['missing', 'duplicate', 'unknown', 'bad-generation', 'list'])
def test_current_step_projection_is_complete_unique_and_bounded(change):
    graph, scope, steps, outputs = fixture()
    bad = {'missing': steps[:-1], 'duplicate': steps + (steps[0],),
           'unknown': steps[:-1] + (DagCurrentStep('absent', 1, 'pending'),),
           'bad-generation': (replace(steps[0], generation=True),) + steps[1:],
           'list': list(steps)}[change]
    with pytest.raises(WorkflowValidationError):
        resolve(graph, scope, bad, outputs)


@pytest.mark.parametrize('change', ['missing', 'unknown-key', 'unknown-step', 'list', 'too-many', 'size', 'hash', 'bool-size'])
def test_all_output_rows_are_validated_even_when_not_used(change):
    graph, scope, steps, outputs = fixture()
    bad = {'missing': outputs[1:], 'unknown-key': outputs + (replace(outputs[0], output_key='absent'),),
           'unknown-step': outputs + (replace(outputs[0], step_key='absent'),),
           'list': list(outputs), 'too-many': outputs * 257,
           'size': (replace(outputs[0], reference=ArtifactReference('left', 'a' * 64, 101)), outputs[1]),
           'hash': (replace(outputs[0], reference=ArtifactReference('left', 'A' * 64, 12)), outputs[1]),
           'bool-size': (replace(outputs[0], reference=ArtifactReference('left', 'a' * 64, True)), outputs[1])}[change]
    with pytest.raises(WorkflowValidationError):
        resolve(graph, scope, steps, bad)


@pytest.mark.parametrize('change', ['scope', 'source', 'concrete', 'extra', 'missing'])
def test_original_scoped_bindings_and_exact_output_reference_remain_required(change):
    graph, scope, steps, outputs = fixture()
    changed = {'scope': (replace(scope.bindings[0], workspace_id='other'), scope.bindings[1]),
               'source': (replace(scope.bindings[0], source=PriorOutputReference('code', 'source')), scope.bindings[1]),
               'concrete': (replace(scope.bindings[0], reference=ArtifactReference('other', 'a' * 64, 12)), scope.bindings[1]),
               'extra': scope.bindings + (replace(scope.bindings[0], ref_key='extra'),),
               'missing': scope.bindings[1:]}[change]
    with pytest.raises(WorkflowValidationError):
        resolve(graph, replace(scope, bindings=changed), steps, outputs)


def test_sibling_output_and_manually_modified_frozen_definition_are_rejected():
    graph, scope, steps, outputs = fixture()
    data = diamond()
    data['steps'][1]['contract']['input_refs'] = [prior('review-b')]
    with pytest.raises(WorkflowValidationError, match='invalid_prior_output'):
        parse(data)
    for forged in (replace(graph, revision=True), replace(graph, max_parallel=True),
                   replace(graph, steps=tuple(reversed(graph.steps))),
                   replace(graph, budget=replace(graph.budget, max_model_requests=True))):
        with pytest.raises(WorkflowValidationError):
            resolve(forged, scope, steps, outputs)
    contract = graph.steps[0].contract
    malformed = replace(graph.steps[0], contract=replace(contract, budget=replace(contract.budget, max_tokens=True)))
    with pytest.raises(WorkflowValidationError):
        resolve(replace(graph, steps=(malformed,) + graph.steps[1:]), scope, steps, outputs)


def test_code_revision_pin_preserves_exact_fixed_bundle_and_declared_type():
    data = definition([step('code'), step('join', ('code',))])
    data['steps'][0]['contract']['output_specs'] = [{
        'output_key': 'source', 'kind': 'code_revision', 'required': True,
        'result_schema': {'type': 'object'},
    }]
    data['steps'][1]['contract']['input_refs'] = [prior('code')]
    graph = parse(data)
    ref = CodeRevisionReference('repo', 'a' * 40, 'b' * 40, 'c' * 40,
                                ArtifactReference('bundle', 'd' * 64, 100))
    scope = AuthorizedInputs('owner', 'workspace', 'join', CatalogRef('executor', 1), (
        InputBinding('source', 'owner', 'workspace', ref, PriorOutputReference('code', 'source')),))
    steps = (DagCurrentStep('code', 1, 'succeeded'), DagCurrentStep('join', 1, 'pending'))
    outputs = (DagCurrentOutput('code', 1, 'source', 'succeeded', ref),)
    assert resolve(graph, scope, steps, outputs).producer_pins[0].reference == ref
    bad = ArtifactReference('bundle', 'd' * 64, 100)
    with pytest.raises(WorkflowValidationError, match='prior_output_constraint'):
        resolve(graph, replace(scope, bindings=(replace(scope.bindings[0], reference=bad),)), steps,
                (replace(outputs[0], reference=bad),))


def test_direct_inputs_have_no_producer_pin_and_do_not_imply_execution_readiness():
    data = definition()
    data['steps'][0]['contract']['input_refs'] = [{
        'ref_key': 'input', 'kind': 'artifact', 'artifact_id': 'input', 'sha256': 'a' * 64, 'size': 12,
    }]
    graph = parse(data)
    scope = AuthorizedInputs('owner', 'workspace', 'root', CatalogRef('executor', 1), (
        InputBinding('input', 'owner', 'workspace', ArtifactReference('input', 'a' * 64, 12)),))
    result = resolve(graph, scope, (DagCurrentStep('root', 1, 'pending'),), ())
    assert result.producer_pins == ()
    assert result.resolved.contract.validator_refs  # Resolver does not manufacture validator evidence.


def test_original_input_override_cannot_change_policy_outputs_or_generation_dependencies():
    graph, scope, steps, outputs = fixture()
    template = graph.steps[-1].contract
    assert resolve_dag_contract(graph, scope, current_steps=steps, current_outputs=outputs,
                                contract_override=template) == resolve(graph, scope, steps, outputs)
    forged = replace(template, budget=replace(template.budget, max_tokens=True))
    with pytest.raises(WorkflowValidationError):
        resolve_dag_contract(graph, scope, current_steps=steps, current_outputs=outputs,
                             contract_override=forged)
    data = definition()
    data['steps'][0]['contract']['input_refs'] = [{
        'ref_key': 'input', 'kind': 'artifact', 'artifact_id': 'input', 'sha256': 'a' * 64, 'size': 12,
    }]
    graph = parse(data)
    reference = ArtifactReference('updated', 'b' * 64, 13)
    override = rebind_contract(graph.steps[0].contract, (NamedReference('input', reference),))
    scope = AuthorizedInputs('owner', 'workspace', 'root', CatalogRef('executor', 1), (
        InputBinding('input', 'owner', 'workspace', reference),))
    result = resolve_dag_contract(graph, scope, current_steps=(DagCurrentStep('root', 2, 'pending'),),
                                  current_outputs=(), contract_override=override)
    assert result.resolved.contract.input_refs[0].reference == reference and result.producer_pins == ()


def test_reusing_the_same_required_output_in_distinct_input_slots_is_unambiguous():
    data = definition([step('code'), step('join', ('code',))])
    data['steps'][1]['contract']['input_refs'] = [prior('code', ref_key='one'), prior('code', ref_key='two')]
    graph = parse(data)
    ref = ArtifactReference('source', 'a' * 64, 12)
    scope = AuthorizedInputs('owner', 'workspace', 'join', CatalogRef('executor', 1), tuple(
        InputBinding(key, 'owner', 'workspace', ref, PriorOutputReference('code', 'source')) for key in ('one', 'two')))
    result = resolve(graph, scope, (DagCurrentStep('code', 1, 'succeeded'), DagCurrentStep('join', 1, 'pending')),
                     (DagCurrentOutput('code', 1, 'source', 'succeeded', ref),))
    assert tuple(item.ref_key for item in result.producer_pins) == ('one', 'two')


@pytest.mark.parametrize('field,value', [('revision', True), ('max_parallel', True), ('acceptance_required', 1)])
def test_manual_dataclass_values_cannot_hide_behind_python_equality(field, value):
    graph, scope, steps, outputs = fixture()
    with pytest.raises(WorkflowValidationError, match='invalid_dag_definition'):
        resolve(replace(graph, **{field: value}), scope, steps, outputs)
