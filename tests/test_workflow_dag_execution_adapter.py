"""The adapter returns original D3a generation pins and grants no authority."""
import hashlib
from dataclasses import fields, replace

import pytest

from fleet_core.workflow.contract_types import (
    ArtifactReference,
    AuthorizedInputs,
    CatalogRef,
    InputBinding,
    PriorOutputReference,
)
from fleet_core.workflow.dag_resolver import DagResolvedContract
from hub.domain.workflow_dag_execution_facts import (
    DagExecutionScope,
    project_execution_facts,
)
from hub.domain.workflow_errors import WorkflowValidationError
from hub.infrastructure.workflow_dag_code_publications import prepare_code_publications
from hub.infrastructure.workflow_dag_execution_adapter import resolve_execution_contract
from hub.infrastructure.workflow_dag_execution_reader import WorkflowDagExecutionReader
from hub.platform.artifacts import ArtifactStore
from tests.test_workflow_dag import definition, parse, prior, step
from tests.test_workflow_dag_code_publications import code_facts, publish
from tests.test_workflow_dag_execution_facts import _without_slot, facts
from tests.test_workflow_dag_execution_reader import _custom
from tests.test_workflow_dag_migration import inventory
from tests.test_workflow_repository import OWNER, WORKSPACE


def test_code_bridge_returns_original_d3a_pin_and_requires_material(tmp_path):
    value, store, revision = code_facts(tmp_path)
    # Define the same prior source in both canonical definition and current contract.
    data = definition([step('code'), step('join', ('code',))])
    data['steps'][0]['contract']['output_specs'] = [{'output_key': 'source', 'kind': 'code_revision',
        'required': True, 'result_schema': {'type': 'object'}}]
    data['steps'][1]['contract']['input_refs'] = [prior('code')]
    graph = parse(data)
    value = replace(value, definition=graph, workflow=replace(value.workflow,
        definition_snapshot=graph.snapshot, definition_digest=hashlib.sha256(graph.snapshot).hexdigest()),
        steps=(value.steps[0], replace(value.steps[1], contract_snapshot=graph.steps[1].contract.snapshot)))
    value = replace(value, scope=replace(value.scope, definition_digest=value.workflow.definition_digest))
    scope = AuthorizedInputs(value.scope.owner_id, value.scope.workspace_id, 'join', CatalogRef('executor', 1), (
        InputBinding('source', value.scope.owner_id, value.scope.workspace_id, revision, PriorOutputReference('code', 'source')),))
    with pytest.raises(WorkflowValidationError, match='dag_code_output_resolution_required'):
        resolve_execution_contract(value, scope)
    result = resolve_execution_contract(value, scope, code_publications=prepare_code_publications(value, store))
    assert type(result) is DagResolvedContract
    pin = result.producer_pins[0]
    assert (pin.step_key, pin.generation, pin.output_key, pin.reference) == ('code', 1, 'source', revision)
    assert result.resolved.snapshot.startswith(b'{')


def test_scope_mismatch_and_arbitrary_dict_do_not_become_authorized_inputs():
    value = facts()
    scope = AuthorizedInputs('other', value.scope.workspace_id, 'code', CatalogRef('executor', 1), ())
    for invalid in (scope, {}, replace(scope, owner_id=value.scope.owner_id, step_key='missing')):
        with pytest.raises(WorkflowValidationError):
            resolve_execution_contract(value, invalid)


def test_original_sqlite_artifact_outputs_bridge_to_original_producer_generation_pin(tmp_path):
    data = definition([step('code'), step('join', ('code',))])
    data['steps'][1]['contract']['input_refs'] = [prior('code')]
    repo, run, root = _custom(tmp_path, data)
    store = ArtifactStore(root)
    output = publish(store, DagExecutionScope(OWNER, WORKSPACE, run.workflow_id, run.definition_digest, run.revision),
                     tmp_path, b'actual-result', 'actual.txt')
    with repo.transaction() as conn:
        conn.execute("UPDATE workflow_steps SET state='succeeded',subject_digest=? WHERE workflow_id=? AND step_key='code'",
                     ('a'*64, run.workflow_id))
        conn.execute('INSERT INTO workflow_artifact_refs VALUES(?,?,?,?,?,?,?,?,?)',
            (OWNER, WORKSPACE, run.workflow_id, 'code', 1, 'output:source', output.artifact_id, output.sha256, output.size))
        conn.execute('INSERT INTO workflow_evidence VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
            (OWNER, WORKSPACE, run.workflow_id, 'code', 1, 'proof-code', 'source-check@1', 'a'*64, 'fixture', 'passed',
             'report-proof', 'c'*64, 10, 'd'*64, 1, 102))
    before = inventory(repo.db_path)
    value = WorkflowDagExecutionReader(repo).read(OWNER, run.workflow_id)
    assert project_execution_facts(value).ready_steps == ('join',)
    scope = AuthorizedInputs(OWNER, WORKSPACE, 'join', CatalogRef('executor', 1), (
        InputBinding('source', OWNER, WORKSPACE, output, PriorOutputReference('code', 'source')),))
    result = resolve_execution_contract(value, scope)
    assert type(result) is DagResolvedContract
    assert result.producer_pins[0].generation == 1 and result.producer_pins[0].reference == output
    assert inventory(repo.db_path) == before


def test_stale_producer_generation_and_duplicate_or_unrelated_material_fail_closed(tmp_path):
    value, store, _ = code_facts(tmp_path)
    material = prepare_code_publications(value, store)
    rows = (replace(value.steps[0], generation=2, output_keys=()), value.steps[1])
    changed = replace(value, steps=rows, outputs=())
    scope = AuthorizedInputs(value.scope.owner_id, value.scope.workspace_id, 'join', CatalogRef('executor', 1), ())
    with pytest.raises(WorkflowValidationError, match='dag_code_publication_invalid'):
        resolve_execution_contract(changed, scope, code_publications=material)
    with pytest.raises(WorkflowValidationError):
        resolve_execution_contract(value, scope, code_publications=material * 2)


@pytest.mark.parametrize('field', [field.name for field in fields(AuthorizedInputs)])
def test_missing_authorized_input_slots_have_bounded_error(field):
    value = facts()
    inputs = AuthorizedInputs(value.scope.owner_id, value.scope.workspace_id, 'code', CatalogRef('executor', 1), ())
    with pytest.raises(WorkflowValidationError, match='invalid_resolution'):
        resolve_execution_contract(value, _without_slot(inputs, (), field))


@pytest.mark.parametrize('field', [field.name for field in fields(CatalogRef)])
def test_missing_authorized_adapter_slots_have_bounded_error(field):
    value = facts()
    inputs = AuthorizedInputs(value.scope.owner_id, value.scope.workspace_id, 'code', CatalogRef('executor', 1), ())
    with pytest.raises(WorkflowValidationError, match='invalid_resolution'):
        resolve_execution_contract(value, _without_slot(inputs, ('adapter_ref',), field))


@pytest.mark.parametrize('path,kind', [(('bindings', 0), InputBinding),
    (('bindings', 0, 'reference'), ArtifactReference), (('bindings', 0, 'source'), PriorOutputReference)])
def test_every_nested_authorized_binding_slot_is_required(path, kind):
    value = facts()
    inputs = AuthorizedInputs(value.scope.owner_id, value.scope.workspace_id, 'join', CatalogRef('executor', 1), (
        InputBinding('source', value.scope.owner_id, value.scope.workspace_id,
                     ArtifactReference('artifact', 'a' * 64, 10), PriorOutputReference('code', 'source')),))
    for field in fields(kind):
        with pytest.raises(WorkflowValidationError, match='invalid_resolution'):
            resolve_execution_contract(value, _without_slot(inputs, path, field.name))
