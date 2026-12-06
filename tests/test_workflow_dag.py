"""Pure bounded DAG contracts, with immutable schema 1 compatibility fixtures."""
from __future__ import annotations

import copy
import hashlib
import itertools
import json
from dataclasses import FrozenInstanceError

import pytest

from fleet_core.workflow.contract import parse_definition, resolve_contract
from fleet_core.workflow.contract_types import (
    AuthorizedInputs,
    CatalogRef,
    WorkflowDefinition,
)
from fleet_core.workflow.dag import (
    DagBudget,
    IsolatedWriterIsolation,
    ReadOnlyIsolation,
    SerialWriterIsolation,
    WorkflowDagDefinition,
    dag_ancestors,
    dag_descendants,
    parse_dag_definition,
    topological_order,
)
from fleet_core.workflow.errors import WorkflowValidationError
from tests.test_workflow_contract import contract as original_contract
from tests.test_workflow_contract import definition as original_definition
from tests.test_workflow_contract import encode


def step(key: str, requires: tuple[str, ...] = (), *, isolation=None) -> dict:
    work = original_contract()
    work['input_refs'] = []
    work['budget'].update(max_tokens=10, max_model_requests=2)
    return {'step_key': key, 'kind': 'native_run', 'requires': list(requires),
            'contract': work, 'isolation': isolation or {'mode': 'read_only'}}


def definition(steps: list[dict] | None = None) -> dict:
    return {'schema_version': 2, 'template_id': 'review-fan', 'revision': 1,
            'acceptance_required': True, 'max_parallel': 2, 'failure_policy': 'fail_fast',
            'budget': {'max_tokens': 1000, 'max_model_requests': 100},
            'steps': steps if steps is not None else [step('root')]}


def diamond() -> dict:
    return definition([step('code'), step('review-a', ('code',)), step('review-b', ('code',)),
                       step('join', ('review-b', 'review-a'))])


def parse(data: dict) -> WorkflowDagDefinition:
    return parse_definition(encode(data))


def prior(key: str, output: str = 'source', ref_key: str = 'source') -> dict:
    return {'ref_key': ref_key, 'kind': 'prior_step_output', 'step_key': key, 'output_key': output}


def test_diamond_roundtrips_as_separate_immutable_type():
    result = parse(diamond())
    assert type(result) is WorkflowDagDefinition and not isinstance(result, WorkflowDefinition)
    assert result.schema_version == 2 and result.max_parallel == 2
    assert result.failure_policy == 'fail_fast' and result.budget == DagBudget(1000, 100)
    assert tuple(item.step_key for item in result.steps) == ('code', 'review-a', 'review-b', 'join')
    assert result.steps[-1].requires == ('review-a', 'review-b')
    assert all(type(item.isolation) is ReadOnlyIsolation for item in result.steps)
    assert parse_dag_definition(result.snapshot) == result
    assert parse_definition(result.snapshot) == result
    with pytest.raises(FrozenInstanceError):
        result.max_parallel = 4
    with pytest.raises(FrozenInstanceError):
        result.steps[0].isolation.mode = 'serial_writer'


def test_graph_algorithms_and_canonical_bytes_ignore_declaration_order():
    expected = parse(diamond())
    for order in itertools.permutations(diamond()['steps']):
        data = definition(list(copy.deepcopy(order)))
        assert parse(data).snapshot == expected.snapshot
        assert topological_order(tuple(reversed(parse(data).steps))) == ('code', 'review-a', 'review-b', 'join')
    assert dag_ancestors(expected, 'join') == ('code', 'review-a', 'review-b')
    assert dag_descendants(expected, 'code') == ('review-a', 'review-b', 'join')
    assert dag_descendants(expected, 'review-a') == ('join',)
    assert dag_ancestors(expected, 'code') == ()
    assert dag_descendants(expected, 'join') == ()
    with pytest.raises(WorkflowValidationError, match='unknown_step'):
        dag_ancestors(expected, 'missing')


def test_branches_multiple_roots_and_isolated_nodes_are_explicit_mandatory_work():
    result = parse(definition([step('unrelated'), step('right'), step('join', ('left', 'right')), step('left')]))
    assert topological_order(result.steps) == ('left', 'right', 'join', 'unrelated')
    assert dag_ancestors(result, 'join') == ('left', 'right')
    assert dag_descendants(result, 'unrelated') == ()
    assert parse(definition()).steps[0].step_key == 'root'


@pytest.mark.parametrize('steps,code', [
    ([], 'empty_workflow'),
    ([step('same'), step('same')], 'duplicate_step'),
    ([step('a', ('missing',))], 'missing_dependency'),
    ([step('a', ('a',))], 'self_dependency'),
    ([step('a'), step('b', ('a', 'a'))], 'duplicate_dependency'),
    ([step('a', ('b',)), step('b', ('a',))], 'cyclic_workflow'),
    ([step('root'), step('a', ('b',)), step('b', ('a',))], 'cyclic_workflow'),
])
def test_invalid_graph_structure_rejects_before_any_execution(steps, code):
    with pytest.raises(WorkflowValidationError, match=code):
        parse(definition(steps))


def test_step_dependency_and_parallel_limits():
    assert len(parse(definition([step(f'n{i:02}') for i in range(32)])).steps) == 32
    with pytest.raises(WorkflowValidationError):
        parse(definition([step(f'n{i:02}') for i in range(33)]))
    roots = [step(f'n{i}') for i in range(9)]
    joined = parse(definition(roots + [step('join', tuple(f'n{i}' for i in range(8)))]))
    assert len(next(item for item in joined.steps if item.step_key == 'join').requires) == 8
    with pytest.raises(WorkflowValidationError):
        parse(definition(roots + [step('join', tuple(f'n{i}' for i in range(9)))]))
    for limit in (1, 4):
        assert parse({**definition(), 'max_parallel': limit}).max_parallel == limit
    for limit in (0, 5, True, False, 1.0, '2', None, 2**53):
        with pytest.raises(WorkflowValidationError):
            parse({**definition(), 'max_parallel': limit})


@pytest.mark.parametrize('schema', [True, False, 1.0, 2.0, 0, 3, None, '2'])
def test_version_requires_exact_supported_integer(schema):
    with pytest.raises(WorkflowValidationError):
        parse({**definition(), 'schema_version': schema})


@pytest.mark.parametrize('field,value', [
    ('revision', True), ('revision', 2**53), ('revision', 0), ('template_id', 'x' * 129),
    ('template_id', '../project'), ('template_id', '中'), ('template_id', '\ud800'),
    ('failure_policy', 'continue'), ('failure_policy', {}), ('acceptance_required', 1),
])
def test_versioned_fields_are_strict_and_bounded(field, value):
    with pytest.raises(WorkflowValidationError):
        parse({**definition(), field: value})


@pytest.mark.parametrize('location', ['root', 'step', 'budget', 'contract', 'isolation', 'writer_ref'])
def test_every_new_object_rejects_unknown_fields(location):
    data = definition([step('root', isolation={'mode': 'serial_writer', 'writer_ref': {'id': 'writer', 'revision': 1}})])
    target = {'root': data, 'step': data['steps'][0], 'budget': data['budget'],
              'contract': data['steps'][0]['contract'], 'isolation': data['steps'][0]['isolation'],
              'writer_ref': data['steps'][0]['isolation']['writer_ref']}[location]
    target['shell'] = '/private/command'
    with pytest.raises(WorkflowValidationError):
        parse(data)


@pytest.mark.parametrize('field', ['max_tokens', 'max_model_requests'])
@pytest.mark.parametrize('value', [True, False, -1, 1.5, '2', {}, None, 2**53])
def test_root_budget_uses_safe_exact_integers(field, value):
    data = definition()
    data['budget'][field] = value
    with pytest.raises(WorkflowValidationError):
        parse(data)


def test_root_budget_covers_all_nodes_and_never_overflows_or_multiplies_by_parallelism():
    data = diamond()
    data['budget'] = {'max_tokens': 40, 'max_model_requests': 8}
    assert parse(data).budget == DagBudget(40, 8)
    for field, amount in [('max_tokens', 39), ('max_model_requests', 7)]:
        bad = copy.deepcopy(data)
        bad['budget'][field] = amount
        with pytest.raises(WorkflowValidationError, match='workflow_budget_exceeded'):
            parse(bad)
    for field in ('max_tokens', 'max_model_requests'):
        bad = diamond()
        bad['budget'][field] = 2**53 - 1
        bad['steps'][0]['contract']['budget'][field] = 2**53 - 1
        with pytest.raises(WorkflowValidationError, match='workflow_budget_exceeded'):
            parse(bad)
    zero = definition()
    zero['budget'] = {'max_tokens': 0, 'max_model_requests': 0}
    zero['steps'][0]['contract']['budget'].update(max_tokens=0, max_model_requests=0)
    assert parse(zero).budget == DagBudget(0, 0)


def test_prior_output_requires_required_transitive_ancestor_and_exact_resolution():
    data = diamond()
    data['steps'][-1]['contract']['input_refs'] = [prior('code')]
    result = parse(data)
    assert result.steps[-1].contract.input_refs[0].reference.step_key == 'code'
    for producer, output in [('review-b', 'missing'), ('absent', 'source'), ('join', 'source')]:
        bad = copy.deepcopy(data)
        bad['steps'][1]['contract']['input_refs'] = [prior(producer, output)]
        with pytest.raises(WorkflowValidationError, match='invalid_prior_output'):
            parse(bad)
    bad = copy.deepcopy(data)
    bad['steps'][0]['contract']['output_specs'][0]['required'] = False
    with pytest.raises(WorkflowValidationError, match='invalid_prior_output'):
        parse(bad)
    # Existing v1-only resolver refuses the distinct type until D2 integration.
    with pytest.raises(WorkflowValidationError, match='invalid_resolution'):
        resolve_contract(result, AuthorizedInputs('owner', 'workspace', 'join', CatalogRef('executor', 1), ()))


def test_join_can_require_outputs_from_both_branches_but_not_a_sibling():
    data = diamond()
    data['steps'][-1]['contract']['input_refs'] = [prior('review-a', ref_key='left'), prior('review-b', ref_key='right')]
    parsed = parse(data)
    assert len(parsed.steps[-1].contract.input_refs) == 2
    data['steps'][1]['contract']['input_refs'] = [prior('review-b')]
    with pytest.raises(WorkflowValidationError, match='invalid_prior_output'):
        parse(data)


def test_original_repository_refuses_schema_two_before_opening_database(tmp_path):
    from hub.infrastructure.workflow_repository import (
        WorkflowRepository,
        WorkflowRepositoryError,
    )

    path = tmp_path / 'must-stay-absent.db'
    repository = WorkflowRepository(path)
    with pytest.raises(WorkflowRepositoryError, match='invalid_definition_snapshot'):
        repository.create_or_get('owner', 'workspace', 'workflow', client_token='token',
                                 definition=parse(diamond()), now=1)
    assert not path.exists()


def test_isolation_is_typed_frozen_canonical_and_registry_reference_only():
    first = step('code', isolation={'mode': 'isolated_writer', 'workspace_ref': {'id': 'worktree-a', 'revision': 2}})
    second = step('join', ('code',), isolation={'mode': 'serial_writer', 'writer_ref': {'id': 'writer-a', 'revision': 1}})
    result = parse(definition([second, first]))
    assert result.steps[0].isolation == IsolatedWriterIsolation(CatalogRef('worktree-a', 2))
    assert result.steps[1].isolation == SerialWriterIsolation(CatalogRef('writer-a', 1))
    changed = definition([copy.deepcopy(first), second])
    changed['steps'][0]['isolation']['workspace_ref']['revision'] = 3
    assert parse(changed).snapshot != result.snapshot
    for isolation in [
        {}, {'mode': 'unknown'}, {'mode': 'read_only', 'writer_ref': {'id': 'a', 'revision': 1}},
        {'mode': 'isolated_writer'}, {'mode': 'isolated_writer', 'workspace_ref': '/tmp/work'},
        {'mode': 'serial_writer', 'writer_ref': {'id': '../worktree', 'revision': 1}},
        {'mode': 'serial_writer', 'writer_ref': {'id': 'writer', 'revision': True}},
        {'mode': 'serial_writer', 'writer_ref': {'id': 'writer', 'revision': 1}, 'workspace_ref': {'id': 'a', 'revision': 1}},
    ]:
        bad = definition()
        bad['steps'][0]['isolation'] = isolation
        with pytest.raises(WorkflowValidationError):
            parse(bad)


def test_incomparable_isolated_writers_cannot_share_worktree_but_serial_lease_can():
    isolation = {'mode': 'isolated_writer', 'workspace_ref': {'id': 'same-tree', 'revision': 1}}
    data = definition([step('a', isolation=isolation), step('b', isolation=copy.deepcopy(isolation))])
    with pytest.raises(WorkflowValidationError, match='parallel_workspace_conflict'):
        parse(data)
    data['steps'][1]['isolation']['workspace_ref']['revision'] = 2
    with pytest.raises(WorkflowValidationError, match='parallel_workspace_conflict'):
        parse(data)
    data['steps'][1]['requires'] = ['a']
    assert len(parse(data).steps) == 2
    lease = {'mode': 'serial_writer', 'writer_ref': {'id': 'same-writer', 'revision': 1}}
    assert len(parse(definition([step('a', isolation=lease), step('b', isolation=lease)])).steps) == 2


def test_snapshot_and_contract_limits_are_not_expanded_by_schema_two():
    data = definition([step(f'n{i:02}') for i in range(32)])
    for item in data['steps']:
        item['contract']['objective'] = 'x' * 2000
    with pytest.raises(WorkflowValidationError, match='json_too_large'):
        parse(data)
    data = definition()
    data['steps'][0]['contract']['objective'] = '中' * 1366
    with pytest.raises(WorkflowValidationError, match='invalid_objective'):
        parse(data)
    data['steps'][0]['contract']['objective'] = 'x' * 4096
    assert parse(data).steps[0].contract.objective == 'x' * 4096


def test_schema_one_snapshot_and_digest_are_byte_for_byte_unchanged():
    result = parse_definition(encode(original_definition()))
    expected = ('{"acceptance_required":true,"revision":1,"schema_version":1,"steps":[{"contract":'
                '{"budget":{"max_active_seconds":30,"max_generations":3,"max_model_requests":0,"max_tokens":0,"max_wait_seconds":60},'
                '"capability_requirements":[{"id":"coding.develop","revisions":[1,2]}],"context_refs":[],"input_refs":'
                '[{"artifact_id":"source-a","kind":"artifact","ref_key":"source","sha256":"' + 'a' * 64 + '","size":12}],'
                '"objective":"实现并验证中文目标","output_specs":[{"kind":"artifact","max_bytes":100,"output_key":"source","required":true}],'
                '"policy_ref":{"id":"workspace-safe","revision":1},"retry_class":"reconcile_before_retry","schema_version":1,'
                '"validator_refs":[{"id":"source-check","revision":1}]},"kind":"coding_task","requires":[],"step_key":"develop"}],'
                '"template_id":"coding-delivery"}').encode('utf-8')
    assert result.snapshot == expected
    assert hashlib.sha256(result.snapshot).hexdigest() == 'eb24703b5796305badd6d5c57457da052b64566fd8703a33b1491b4633487e8c'
    data = original_definition()
    for index in range(1, 8):
        item = copy.deepcopy(data['steps'][0])
        item.update(step_key=f'step-{index}', requires=[data['steps'][-1]['step_key']])
        item['contract']['input_refs'] = [prior('develop')]
        data['steps'].append(item)
    assert hashlib.sha256(parse_definition(encode(data)).snapshot).hexdigest() == '501d94210b3f4aa33663cfa4c65ba56ff1a10ea57a86217a81a59baf0b460c60'
    for version in (True, False, 1.0, 2.0):
        bad = original_definition()
        bad['schema_version'] = version
        with pytest.raises(WorkflowValidationError, match='unsupported_workflow_schema'):
            parse_definition(encode(bad))
    bad = original_definition()
    bad['max_parallel'] = 1
    with pytest.raises(WorkflowValidationError, match='invalid_object_fields'):
        parse_definition(encode(bad))


def test_registered_contract_refs_and_unbounded_json_are_not_executable_snapshots():
    data = definition()
    data['steps'][0]['contract_ref'] = 'live-contract'
    del data['steps'][0]['contract']
    with pytest.raises(WorkflowValidationError):
        parse(data)
    for raw in (b'{"schema_version":2,"schema_version":2}', b'\xff', b'{"schema_version":NaN}', b'{"steps":' + b'[' * 34):
        with pytest.raises(WorkflowValidationError):
            parse_definition(raw)
    with pytest.raises(WorkflowValidationError):
        parse_dag_definition(json.dumps(original_definition()).encode())
