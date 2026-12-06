"""Pure bounded projections distinguish current execution from delivery facts."""
from __future__ import annotations

import itertools
import json
from dataclasses import replace

import pytest

from fleet_core.workflow.identity import canonical_digest
from fleet_core.workflow.contract import rebind_contract
from fleet_core.workflow.contract_types import ArtifactReference, NamedReference
from hub.domain.workflow_dag_projection import project_dag_workflow
from hub.domain.workflow_errors import WorkflowValidationError
from hub.domain.workflow_evidence import ValidationEvidence
from hub.domain.workflow_records import WorkflowRecord, WorkflowSnapshot, WorkflowStepRecord
from tests.test_workflow_dag import definition, diamond, parse, step


def snapshot(graph, changes=None, *, cancel=False, pause=False, mode='open'):
    changes = changes or {}
    rows = tuple(replace(WorkflowStepRecord(item.step_key, 1, item.kind, 'pending', None, None, None,
                                          contract_snapshot=item.contract.snapshot), **changes.get(item.step_key, {}))
                 for item in graph.steps)
    workflow = WorkflowRecord('workflow', 'owner', 'workspace', graph.snapshot,
                              canonical_digest(json.loads(graph.snapshot)), 'queued', 'not_requested',
                              'pending', 1, cancel, pause, 1.0, 1.0, 1.0)
    return WorkflowSnapshot(workflow, rows, mode)


def success(graph, key, *, generation=1, verdict='passed', output=True):
    contract = next(item.contract for item in graph.steps if item.step_key == key)
    evidence = tuple(ValidationEvidence(f'e-{key}-{index}', f'{item.id}@{item.revision}', 'a' * 64, verdict)
                     for index, item in enumerate(contract.validator_refs))
    return {'state': 'succeeded', 'generation': generation, 'subject_digest': 'a' * 64,
            'evidence': evidence, 'output_keys': tuple(item.output_key for item in contract.output_specs) if output else ()}


def test_diamond_roots_and_join_require_current_outputs_and_validator_evidence():
    graph = parse(diamond())
    assert project_dag_workflow(graph, snapshot(graph)).ready_steps == ('code',)
    completed = {'code': success(graph, 'code')}
    assert project_dag_workflow(graph, snapshot(graph, completed)).ready_steps == ('review-a', 'review-b')
    completed['review-a'] = success(graph, 'review-a', generation=2)
    one = project_dag_workflow(graph, snapshot(graph, completed))
    assert one.ready_steps == ('review-b',) and not one.all_steps_succeeded
    completed['review-b'] = success(graph, 'review-b')
    assert project_dag_workflow(graph, snapshot(graph, completed)).ready_steps == ('join',)
    completed['join'] = success(graph, 'join')
    done = project_dag_workflow(graph, snapshot(graph, completed))
    assert (done.execution_state, done.validation_state, done.required_outputs_ready) == ('succeeded', 'passed', True)
    assert done.ready_steps == done.active_steps == done.cancel_steps == ()
    assert done.all_steps_succeeded and done.delivery_digest is None and done.delivery_state == 'unavailable'
    assert done.delivery_required_facts == ('current_output_references', 'current_evidence_headers', 'stored_acceptance_digest')


@pytest.mark.parametrize('complete_order', [('review-a', 'review-b'), ('review-b', 'review-a')])
def test_branches_can_finish_in_either_order_and_unrelated_nodes_remain_mandatory(complete_order):
    data = diamond()
    data['steps'].append(step('unrelated'))
    graph = parse(data)
    changes = {'code': success(graph, 'code')}
    for key in complete_order:
        changes[key] = success(graph, key)
        result = project_dag_workflow(graph, snapshot(graph, changes))
        assert 'unrelated' in result.ready_steps
        assert ('join' in result.ready_steps) == all(branch in changes for branch in complete_order)
    changes['join'] = success(graph, 'join')
    result = project_dag_workflow(graph, snapshot(graph, changes))
    assert result.execution_state == 'running' and result.ready_steps == ('unrelated',)
    changes['unrelated'] = success(graph, 'unrelated')
    assert project_dag_workflow(graph, snapshot(graph, changes)).all_steps_succeeded


def test_projection_is_invariant_under_current_row_permutation_and_ignores_cached_verdicts():
    graph = parse(diamond())
    value = snapshot(graph, {'code': {**success(graph, 'code'), 'validation_state': 'failed'}})
    expected = project_dag_workflow(graph, value)
    assert expected.step_validations[0] == ('code', 'passed')
    for rows in itertools.permutations(value.steps):
        assert project_dag_workflow(graph, replace(value, steps=rows)) == expected
    assert project_dag_workflow(graph, replace(value, workflow=replace(value.workflow, execution_state='failed'))) == expected


@pytest.mark.parametrize('missing', ['outputs', 'subject', 'evidence', 'stale-evidence', 'inconclusive'])
def test_state_succeeded_alone_never_releases_successor(missing):
    data = diamond()
    data['steps'].append(step('unrelated'))
    graph = parse(data)
    changes = success(graph, 'code')
    if missing == 'outputs':
        changes['output_keys'] = ()
    elif missing == 'subject':
        changes['subject_digest'] = None
    elif missing == 'evidence':
        changes['evidence'] = ()
    elif missing == 'stale-evidence':
        changes['evidence'] = (replace(changes['evidence'][0], subject_digest='b' * 64),)
    else:
        changes['evidence'] = (replace(changes['evidence'][0], result='inconclusive'),)
    result = project_dag_workflow(graph, snapshot(graph, {'code': changes}))
    assert result.ready_steps == ('unrelated',)
    assert 'join' not in result.ready_steps


@pytest.mark.parametrize('state', ['dispatching', 'running', 'waiting_node', 'waiting_external', 'waiting_approval', 'paused', 'cancelling', 'unknown'])
def test_unresolved_dispatches_hold_occupancy_and_never_release_dependencies(state):
    graph = parse(diamond())
    changes = {'code': success(graph, 'code'),
               'review-a': {'state': state, 'dispatch_stage': 'unknown' if state == 'unknown' else 'bound'}}
    result = project_dag_workflow(graph, snapshot(graph, changes))
    assert result.active_steps == ('review-a',)
    assert 'join' not in result.ready_steps
    if state == 'unknown':
        assert result.execution_state == 'unknown' and result.ready_steps == ()
    elif state == 'cancelling':
        assert result.ready_steps == ()
    else:
        assert result.ready_steps == ('review-b',)


def test_parallel_limit_is_a_transactional_admission_check_and_ready_set_is_a_proposal():
    graph = parse(definition([step(f'n{i:02}') for i in range(32)]))
    result = project_dag_workflow(graph, snapshot(graph))
    assert len(result.ready_steps) == 32 and result.active_steps == ()
    live = snapshot(graph, {'n00': {'state': 'running', 'dispatch_stage': 'bound'},
                            'n01': {'state': 'waiting_external', 'dispatch_stage': 'bound'}})
    result = project_dag_workflow(graph, live)
    assert result.active_steps == ('n00', 'n01') and len(result.ready_steps) == 30
    assert graph.max_parallel == 2


@pytest.mark.parametrize('failure', ['execution', 'validation', 'cancelled'])
def test_fail_fast_suppresses_roots_and_join_but_only_requests_stop_for_live_work(failure):
    data = diamond()
    data['steps'].append(step('unrelated'))
    graph = parse(data)
    changes = {'code': success(graph, 'code'), 'review-b': {'state': 'running', 'dispatch_stage': 'bound'}}
    changes['review-a'] = ({'state': 'failed', 'reason_code': 'worker_failed'} if failure == 'execution'
                           else {'state': 'cancelled'} if failure == 'cancelled'
                           else success(graph, 'review-a', verdict='failed'))
    result = project_dag_workflow(graph, snapshot(graph, changes))
    assert result.ready_steps == () and result.cancel_steps == ('review-b',)
    assert result.active_steps == ('review-b',)
    assert result.execution_state == ('cancelled' if failure == 'cancelled' else 'failed')
    assert result.validation_state == ('failed' if failure == 'validation' else 'pending')


def test_unknown_dominates_fail_fast_and_remains_an_unresolved_stop_candidate():
    graph = parse(diamond())
    changes = {'code': success(graph, 'code'), 'review-a': {'state': 'failed'},
               'review-b': {'state': 'unknown', 'dispatch_stage': 'unknown'}}
    result = project_dag_workflow(graph, snapshot(graph, changes))
    assert result.execution_state == 'unknown' and result.ready_steps == ()
    assert result.active_steps == result.cancel_steps == ('review-b',)


def test_pause_and_frozen_admission_suppress_proposals_while_retaining_active_steps():
    graph = parse(diamond())
    changes = {'code': success(graph, 'code'), 'review-a': {'state': 'running', 'dispatch_stage': 'bound'}}
    paused = project_dag_workflow(graph, snapshot(graph, changes, pause=True))
    assert paused.execution_state == 'paused' and paused.ready_steps == () and paused.active_steps == ('review-a',)
    frozen = project_dag_workflow(graph, snapshot(graph, changes, mode='frozen'))
    assert frozen.ready_steps == () and frozen.active_steps == ('review-a',)


def test_cancel_request_is_never_stop_confirmation_and_success_is_preserved():
    graph = parse(diamond())
    live = project_dag_workflow(graph, snapshot(graph, {'code': {'state': 'running', 'dispatch_stage': 'sending'}}, cancel=True))
    assert live.execution_state == 'cancelling' and live.active_steps == live.cancel_steps == ('code',)
    pending = project_dag_workflow(graph, snapshot(graph, cancel=True))
    assert pending.execution_state == 'cancelled' and pending.cancel_steps == ()
    done = {item.step_key: success(graph, item.step_key) for item in graph.steps}
    assert project_dag_workflow(graph, snapshot(graph, done, cancel=True)).execution_state == 'succeeded'


def test_all_nodes_completed_with_missing_validation_or_output_keep_real_execution_state():
    graph = parse(diamond())
    changes = {item.step_key: success(graph, item.step_key) for item in graph.steps}
    changes['join']['output_keys'] = ()
    changes['review-a']['evidence'] = ()
    result = project_dag_workflow(graph, snapshot(graph, changes))
    assert result.execution_state == 'succeeded' and result.validation_state == 'pending'
    assert result.all_steps_succeeded and not result.required_outputs_ready
    assert result.reason_code == 'awaiting_validation' and result.delivery_state == 'unavailable'


@pytest.mark.parametrize('change', ['definition-digest', 'definition-snapshot', 'duplicate', 'missing', 'unknown', 'kind',
                                  'generation-bool', 'generation-zero', 'generation-large', 'state', 'skipped',
                                  'rows-list', 'flag', 'mode', 'dispatch-stage', 'contract', 'contract-bool'])
def test_malformed_current_snapshot_is_refused(change):
    graph = parse(diamond())
    value = snapshot(graph)
    first = value.steps[0]
    if change == 'definition-digest':
        value = replace(value, workflow=replace(value.workflow, definition_digest='a' * 64))
    elif change == 'definition-snapshot':
        value = replace(value, workflow=replace(value.workflow, definition_snapshot=b'{}'))
    elif change == 'duplicate':
        value = replace(value, steps=(first,) + value.steps[:-1])
    elif change == 'missing':
        value = replace(value, steps=value.steps[:-1])
    elif change == 'rows-list':
        value = replace(value, steps=list(value.steps))
    elif change == 'flag':
        value = replace(value, workflow=replace(value.workflow, pause_requested=1))
    elif change == 'mode':
        value = replace(value, admission_mode='enabled')
    else:
        fields = {'unknown': {'step_key': 'absent'}, 'kind': {'kind': 'fixed_tool'},
                  'generation-bool': {'generation': True}, 'generation-zero': {'generation': 0},
                  'generation-large': {'generation': 2**53}, 'state': {'state': 'completed'},
                  'skipped': {'state': 'skipped'}, 'dispatch-stage': {'dispatch_stage': 'sent'},
                  'contract': {'contract_snapshot': graph.steps[1].contract.snapshot + b' '},
                  'contract-bool': {'contract_snapshot': graph.steps[0].contract.snapshot.replace(b'"max_tokens":10', b'"max_tokens":true')}}[change]
        value = replace(value, steps=(replace(first, **fields),) + value.steps[1:])
    with pytest.raises(WorkflowValidationError):
        project_dag_workflow(graph, value)


@pytest.mark.parametrize('change', ['output-duplicate', 'output-unknown', 'output-list', 'output-limit', 'evidence-list',
                                  'evidence-limit', 'evidence-conflict', 'evidence-without-subject', 'subject'])
def test_evidence_and_output_metadata_are_bounded_and_validated(change):
    graph = parse(diamond())
    fields = success(graph, 'code')
    evidence = fields['evidence'][0]
    fields.update({'output-duplicate': {'output_keys': ('source', 'source')},
                   'output-unknown': {'output_keys': ('other',)}, 'output-list': {'output_keys': ['source']},
                   'output-limit': {'output_keys': tuple(f'o{i}' for i in range(17))},
                   'evidence-list': {'evidence': list(fields['evidence'])},
                   'evidence-limit': {'evidence': (evidence,) * 33},
                   'evidence-conflict': {'evidence': (evidence, replace(evidence, result='failed'))},
                   'evidence-without-subject': {'subject_digest': None, 'evidence': (object(),)},
                   'subject': {'subject_digest': 'invalid'}}[change])
    with pytest.raises(WorkflowValidationError):
        project_dag_workflow(graph, snapshot(graph, {'code': fields}))


def test_steps_without_validators_or_required_outputs_can_complete_without_invented_evidence():
    data = definition()
    data['steps'][0]['contract']['validator_refs'] = []
    data['steps'][0]['contract']['output_specs'] = []
    graph = parse(data)
    result = project_dag_workflow(graph, snapshot(graph, {'root': {'state': 'succeeded'}}))
    assert result.execution_state == 'succeeded' and result.validation_state == 'not_requested'
    assert result.required_outputs_ready and result.all_steps_succeeded
    assert result.delivery_state == 'unavailable'


def test_admission_drain_and_frozen_preserve_completed_execution_and_block_new_work():
    graph = parse(diamond())
    for mode in ('drain', 'frozen'):
        assert project_dag_workflow(graph, snapshot(graph, mode=mode)).ready_steps == ()
        changes = {item.step_key: success(graph, item.step_key) for item in graph.steps}
        assert project_dag_workflow(graph, snapshot(graph, changes, mode=mode)).execution_state == 'succeeded'


def test_success_with_failed_evidence_keeps_execution_separate_from_validation():
    graph = parse(diamond())
    changes = {item.step_key: success(graph, item.step_key) for item in graph.steps}
    changes['join'] = success(graph, 'join', verdict='failed')
    result = project_dag_workflow(graph, snapshot(graph, changes))
    assert result.execution_state == 'succeeded' and result.validation_state == 'failed'
    assert result.reason_code == 'blocked_by_validation' and result.delivery_state == 'unavailable'


def test_pending_evidence_does_not_block_an_independent_root_or_discard_live_occupancy():
    data = definition([step('left'), step('left-child', ('left',)), step('right')])
    graph = parse(data)
    changes = {'left': {**success(graph, 'left'), 'evidence': ()},
               'right': {'state': 'unknown'}}
    result = project_dag_workflow(graph, snapshot(graph, changes))
    assert result.active_steps == ('right',) and result.ready_steps == ()
    assert result.execution_state == 'unknown'
    changes['right'] = {'state': 'running'}
    result = project_dag_workflow(graph, snapshot(graph, changes))
    assert result.active_steps == ('right',) and 'left-child' not in result.ready_steps


def test_rebound_contract_is_exactly_the_original_input_only_override():
    data = definition()
    data['steps'][0]['contract']['input_refs'] = [{
        'ref_key': 'input', 'kind': 'artifact', 'artifact_id': 'input', 'sha256': 'a' * 64, 'size': 12,
    }]
    graph = parse(data)
    changed = rebind_contract(graph.steps[0].contract, (NamedReference('input', ArtifactReference('updated', 'b' * 64, 13)),))
    value = snapshot(graph, {'root': {'generation': 2, 'contract_snapshot': changed.snapshot}})
    assert project_dag_workflow(graph, value).ready_steps == ('root',)
    raw = json.loads(changed.snapshot)
    raw['policy_ref']['revision'] = 2
    wrong = json.dumps(raw, sort_keys=True, separators=(',', ':')).encode()
    with pytest.raises(WorkflowValidationError):
        project_dag_workflow(graph, replace(value, steps=(replace(value.steps[0], contract_snapshot=wrong),)))


@pytest.mark.parametrize('mutation', ['digest', 'bytes', 'scope'])
def test_resolved_snapshot_fields_must_remain_canonical_and_consistent(mutation):
    from fleet_core.workflow.contract_types import AuthorizedInputs, CatalogRef
    from fleet_core.workflow.dag_resolver import DagCurrentStep, resolve_dag_contract

    graph = parse(definition())
    resolved = resolve_dag_contract(graph, AuthorizedInputs('owner', 'workspace', 'root', CatalogRef('executor', 1), ()),
                                    current_steps=(DagCurrentStep('root', 1, 'pending'),), current_outputs=()).resolved
    value = snapshot(graph, {'root': {'resolved_snapshot': resolved.snapshot, 'resolved_digest': resolved.digest}})
    assert project_dag_workflow(graph, value).ready_steps == ('root',)
    if mutation == 'digest':
        changes = {'resolved_digest': 'b' * 64}
    elif mutation == 'bytes':
        changes = {'resolved_snapshot': resolved.snapshot + b' '}
    else:
        other = resolve_dag_contract(graph, AuthorizedInputs('other', 'workspace', 'root', CatalogRef('executor', 1), ()),
                                     current_steps=(DagCurrentStep('root', 1, 'pending'),), current_outputs=()).resolved
        changes = {'resolved_snapshot': other.snapshot, 'resolved_digest': other.digest}
    with pytest.raises(WorkflowValidationError):
        project_dag_workflow(graph, replace(value, steps=(replace(value.steps[0], **changes),)))


@pytest.mark.parametrize('mutation', ['policy', 'validator', 'template', 'input-key', 'output'])
def test_valid_resolved_bytes_cannot_replace_registered_contract_fields(mutation):
    from fleet_core.workflow.contract import parse_resolved
    from fleet_core.workflow.contract_types import AuthorizedInputs, CatalogRef
    from fleet_core.workflow.dag_resolver import DagCurrentStep, resolve_dag_contract
    from fleet_core.workflow.identity import canonical_json

    graph = parse(definition())
    resolved = resolve_dag_contract(graph, AuthorizedInputs('owner', 'workspace', 'root', CatalogRef('executor', 1), ()),
                                    current_steps=(DagCurrentStep('root', 1, 'pending'),), current_outputs=()).resolved
    raw = json.loads(resolved.snapshot)
    if mutation == 'policy':
        raw['contract']['policy_ref']['revision'] = 2
    elif mutation == 'validator':
        raw['contract']['validator_refs'] = []
    elif mutation == 'template':
        raw['template_revision'] = 2
    elif mutation == 'input-key':
        raw['contract']['input_refs'] = [{'ref_key': 'extra', 'kind': 'artifact', 'artifact_id': 'input', 'sha256': 'a' * 64, 'size': 12}]
    else:
        raw['contract']['output_specs'] = []
    forged = parse_resolved(canonical_json(raw))
    value = snapshot(graph, {'root': {'resolved_snapshot': forged.snapshot, 'resolved_digest': forged.digest}})
    with pytest.raises(WorkflowValidationError):
        project_dag_workflow(graph, value)


@pytest.mark.parametrize('state', ['pending', 'ready'])
def test_dispatch_stage_cannot_be_attached_to_undispatched_state(state):
    graph = parse(definition())
    with pytest.raises(WorkflowValidationError):
        project_dag_workflow(graph, snapshot(graph, {'root': {'state': state, 'dispatch_stage': 'intent'}}))
