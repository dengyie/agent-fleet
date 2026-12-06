"""Exact, complete schema-2 metadata feeds the existing pure projection."""
from copy import deepcopy
from dataclasses import fields, replace

import pytest

from hub.domain.workflow_contract_types import ArtifactReference
from hub.domain.workflow_dag_execution_facts import (
    DagArtifactOutputFact,
    DagDispatchFact,
    DagEvidenceFact,
    DagExecutionFacts,
    DagExecutionScope,
    DagRootBudgetFact,
    DagStepBudgetFact,
    project_execution_facts,
    to_projection_snapshot,
    validate_execution_facts,
)
from hub.domain.workflow_errors import WorkflowValidationError
from hub.domain.workflow_records import WorkflowSnapshot
from tests.test_workflow_dag import definition, diamond, parse, step
from tests.test_workflow_dag_projection import snapshot, success


def facts(graph=None, changes=None):
    graph = graph or parse(diamond())
    original = snapshot(graph, changes)
    run = replace(original.workflow, workflow_definition_version=2)
    headers, outputs = [], []
    for row in original.steps:
        headers.extend(DagEvidenceFact(row.step_key, row.generation, item, 'fixture',
                                      ArtifactReference('report-' + item.evidence_key, 'e' * 64, 10), 'f' * 64)
                       for item in row.evidence)
        outputs.extend(DagArtifactOutputFact(row.step_key, row.generation, key, row.state,
                                            ArtifactReference('out-' + row.step_key + '-' + key, 'b' * 64, 10))
                       for key in row.output_keys)
    return DagExecutionFacts(DagExecutionScope(run.owner_id, run.workspace_id, run.workflow_id,
        run.definition_digest, run.revision), run, graph, original.steps,
        tuple(sorted(headers, key=lambda item: (item.step_key, item.generation, item.evidence.evidence_key))),
        tuple(sorted(outputs, key=lambda item: (item.step_key, item.generation, item.output_key))),
        (), None, (), 1, original.admission_mode)


def test_exact_snapshot_and_original_diamond_projection():
    value = facts()
    result = to_projection_snapshot(value)
    assert type(result) is WorkflowSnapshot and result.steps is value.steps
    assert project_execution_facts(value).ready_steps == ('code',)
    done = facts(changes={key: success(value.definition, key) for key in ('code', 'review-a', 'review-b', 'join')})
    projected = project_execution_facts(done)
    assert projected.all_steps_succeeded and projected.delivery_state == 'unavailable'
    assert projected.delivery_digest is None


def test_32_current_steps_and_absent_root_remain_complete():
    value = facts(parse(definition([step(f'n{i:02}') for i in range(32)])))
    assert len(to_projection_snapshot(value).steps) == len(project_execution_facts(value).ready_steps) == 32
    assert value.root_budget is None and value.step_budgets == ()


@pytest.mark.parametrize('corrupt', ['scope', 'version', 'generation', 'state', 'missing-step',
                                    'output', 'evidence', 'subject', 'duplicate-output', 'duplicate-evidence'])
def test_fact_closure_never_releases_with_missing_or_forged_facts(corrupt):
    base = facts()
    value = facts(changes={'code': success(base.definition, 'code')})
    first = value.steps[0]
    if corrupt == 'scope':
        value = replace(value, scope=replace(value.scope, workspace_id='other'))
    elif corrupt == 'version':
        value = replace(value, workflow=replace(value.workflow, workflow_definition_version=1))
    elif corrupt in {'generation', 'state', 'subject'}:
        replacement = {'generation': True} if corrupt == 'generation' else {'state': 'skipped'} if corrupt == 'state' else {'subject_digest': 'c' * 64}
        value = replace(value, steps=(replace(first, **replacement),) + value.steps[1:])
    elif corrupt == 'missing-step':
        value = replace(value, steps=value.steps[:-1])
    elif corrupt == 'output':
        value = replace(value, outputs=())
    elif corrupt == 'evidence':
        value = replace(value, evidence_headers=())
    elif corrupt == 'duplicate-output':
        value = replace(value, outputs=value.outputs * 2)
    else:
        value = replace(value, evidence_headers=value.evidence_headers * 2)
    with pytest.raises(WorkflowValidationError):
        project_execution_facts(value)


@pytest.mark.parametrize('charge', [None, 0, 3])
def test_unknown_budget_retains_nullable_actual_charge(charge):
    value = facts()
    row = DagStepBudgetFact('code', 1, True, 10, 2, 'unknown', charge, None, None)
    root = DagRootBudgetFact(1000, 100, 0, 0, 'unknown')
    value = replace(value, step_budgets=(row,), root_budget=root)
    to_projection_snapshot(value)
    assert value.step_budgets[0].charged_tokens is charge and value.step_budgets[0].charged_requests is None


@pytest.mark.parametrize('field,value', [('is_current', 1), ('reserved_tokens', True),
                                        ('settlement', 'released'), ('generation', 4)])
def test_invalid_budget_facts_fail_closed(field, value):
    original = facts()
    budget = DagStepBudgetFact('code', 1, True, 10, 2, 'reserved', None, None, None)
    with pytest.raises(WorkflowValidationError):
        to_projection_snapshot(replace(original, step_budgets=(replace(budget, **{field: value}),)))


def _without_slot(value, path, field):
    changed = deepcopy(value)
    target = changed
    for component in path:
        target = target[component] if type(component) is int else getattr(target, component)
    object.__delattr__(target, field)
    return changed


def _complete_sample():
    original = facts()
    return replace(facts(changes={'code': success(original.definition, 'code')}),
                   root_budget=DagRootBudgetFact(1000, 100, 0, 0, 'reserved'),
                   step_budgets=(DagStepBudgetFact('code', 1, True, 10, 2, 'reserved', None, None, None),))


_COMPLETE = _complete_sample()
_SLOT_PATHS = [(), ('scope',), ('workflow',), ('definition',), ('definition', 'steps', 0),
               ('definition', 'steps', 0, 'contract'), ('definition', 'steps', 0, 'contract', 'budget'),
               ('steps', 0), ('steps', 0, 'evidence', 0), ('evidence_headers', 0),
               ('evidence_headers', 0, 'evidence'), ('evidence_headers', 0, 'report'),
               ('outputs', 0), ('outputs', 0, 'artifact'), ('root_budget',), ('step_budgets', 0)]


def _missing_slots():
    for path in _SLOT_PATHS:
        target = _COMPLETE
        for component in path:
            target = target[component] if type(component) is int else getattr(target, component)
        for field in fields(target):
            yield pytest.param(path, field.name, id='.'.join(map(str, path + (field.name,))))


@pytest.mark.parametrize('path,field', tuple(_missing_slots()))
@pytest.mark.parametrize('boundary', [validate_execution_facts, to_projection_snapshot, project_execution_facts])
def test_missing_frozen_fact_slots_always_return_bounded_validation(path, field, boundary):
    with pytest.raises(WorkflowValidationError, match='dag_execution_facts_invalid'):
        boundary(_without_slot(_COMPLETE, path, field))


@pytest.mark.parametrize('field', ['next_poll_at', 'created_at', 'updated_at'])
def test_unbounded_integer_time_is_rejected_before_float_conversion(field):
    value = facts()
    with pytest.raises(WorkflowValidationError, match='dag_execution_facts_invalid'):
        validate_execution_facts(replace(value, workflow=replace(value.workflow, **{field: 10 ** 1000})))


def _dispatched_sample():
    from fleet_core.workflow.contract_types import AuthorizedInputs, CatalogRef
    from fleet_core.workflow.identity import dispatch_token
    from hub.domain.workflow_execution import ExecutionBinding
    from hub.infrastructure.workflow_dag_execution_adapter import (
        resolve_execution_contract,
    )

    value = facts()
    resolved = resolve_execution_contract(value, AuthorizedInputs(value.scope.owner_id, value.scope.workspace_id,
        'code', CatalogRef('executor', 1), ())).resolved
    token = dispatch_token(value.scope.owner_id, value.scope.workflow_id, 'code', 1)
    row = replace(value.steps[0], state='running', resolved_snapshot=resolved.snapshot,
                  resolved_digest=resolved.digest, target_key='target', dispatch_stage='bound')
    binding = ExecutionBinding(value.scope.owner_id, value.scope.workspace_id, 'target', token,
                               resolved.digest, 'external', 'execution')
    dispatch = DagDispatchFact('code', 1, token, resolved.digest, 'bound', 'target', binding)
    return replace(value, steps=(row,) + value.steps[1:], dispatches=(dispatch,))


@pytest.mark.parametrize('target', ['dispatch', 'binding'])
def test_every_dispatch_and_binding_slot_is_required(target):
    value = _dispatched_sample()
    path = ('dispatches', 0) + (('binding',) if target == 'binding' else ())
    item = value.dispatches[0].binding if target == 'binding' else value.dispatches[0]
    for field in fields(item):
        with pytest.raises(WorkflowValidationError, match='dag_execution_facts_invalid'):
            validate_execution_facts(_without_slot(value, path, field.name))


@pytest.mark.parametrize('target', ['workflow-digest', 'resolved-digest', 'binding-kind', 'dispatch-stage'])
def test_string_subclasses_cannot_alias_exact_fact_scalars(target):
    class String(str):
        pass

    value = _dispatched_sample()
    if target == 'workflow-digest':
        value = replace(value, workflow=replace(value.workflow, definition_digest=String(value.workflow.definition_digest)))
    elif target == 'resolved-digest':
        row = replace(value.steps[0], resolved_digest=String(value.steps[0].resolved_digest))
        value = replace(value, steps=(row,) + value.steps[1:])
    elif target == 'dispatch-stage':
        row = replace(value.steps[0], dispatch_stage=String('bound'))
        value = replace(value, steps=(row,) + value.steps[1:])
    else:
        dispatch = value.dispatches[0]
        value = replace(value, dispatches=(replace(dispatch, binding=replace(dispatch.binding, kind=String('external'))),))
    with pytest.raises(WorkflowValidationError):
        validate_execution_facts(value)
