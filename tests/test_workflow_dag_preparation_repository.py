"""Phase P freezes the original generation in one fenced transaction."""
import inspect
from dataclasses import replace

import pytest

from fleet_core.workflow.contract_types import (
    AuthorizedInputs,
    CatalogRef,
    InputBinding,
    PriorOutputReference,
)
from hub.domain.workflow_dag_preparation import build_preparation_candidate
from hub.domain.workflow_records import CoordinatorClaim
from hub.infrastructure.command_repository import CommandRepository
from hub.infrastructure.workflow_dag_execution_adapter import resolve_execution_contract
from hub.infrastructure.workflow_dag_execution_reader import WorkflowDagExecutionReader
from hub.infrastructure.workflow_repository import (
    WorkflowRepository,
    WorkflowRepositoryError,
)
from tests.test_workflow_dag import definition, diamond, parse, prior, step
from tests.test_workflow_dag_migration import declarations, inventory
from tests.test_workflow_dag_routing import routed
from tests.test_workflow_repository import OWNER, WORKSPACE


def prepared_store(tmp_path, *, graph=None, enabled=True):
    repository, artifacts, _ = routed(tmp_path)
    # Match production composition: Reader20 adds an index to the already
    # initialized original command table rather than creating that subsystem.
    CommandRepository(repository.db_path).init()
    repository.migrate_workflow_isolation(enabled=True, artifact_root=artifacts,
        backup_root=tmp_path / 'before-isolation')
    repository.migrate_workflow_preparation(enabled=True, artifact_root=artifacts,
        backup_root=tmp_path / 'before-preparation')
    repository = WorkflowRepository(repository.db_path, dag_creation_enabled=True,
                                    dag_preparation_enabled=enabled)
    run = repository.create_dag(OWNER, WORKSPACE, 'preparation-dag', client_token='preparation-token',
        definition=parse(graph or definition([step('root')])), now=102)
    claim = CoordinatorClaim(OWNER, WORKSPACE, run.workflow_id, 'preparation-worker', 1, 200)
    with repository.transaction() as connection:
        connection.execute('UPDATE workflow_runs SET lease_owner=?,coordinator_epoch=1,lease_expires_at=200 '
                           'WHERE workflow_id=?', (claim.worker_id, run.workflow_id))
    return repository, run, claim


def candidate_for(repository, run, *, key='root', target=None):
    current = WorkflowDagExecutionReader(repository).read(OWNER, run.workflow_id)
    contract = next(item.contract for item in current.definition.steps if item.step_key == key)
    outputs = {(item.step_key, item.output_key): item.artifact for item in current.outputs}
    bindings = tuple(InputBinding(named.ref_key, OWNER, WORKSPACE,
        outputs[(named.reference.step_key, named.reference.output_key)], named.reference)
        if type(named.reference) is PriorOutputReference else
        InputBinding(named.ref_key, OWNER, WORKSPACE, named.reference)
        for named in contract.input_refs + contract.context_refs)
    resolution = resolve_execution_contract(current, AuthorizedInputs(OWNER, WORKSPACE, key,
        CatalogRef('executor', 1), bindings))
    return build_preparation_candidate(current, step_key=key, resolution=resolution, input_target=target)


def freeze(repository, claim, candidate, *, now=103, pending=False, connection=None):
    return repository.freeze_inputs(claim, step_key=candidate.consumer.step_key,
        generation=candidate.consumer.generation, resolved=candidate.resolution.resolved,
        expected_revision=candidate.workflow_revision, now=now, input_target=candidate.input_target,
        inputs_pending=pending, connection=connection, dag_candidate=candidate)


def logical(repository):
    return inventory(repository.db_path), declarations(repository.db_path)


def test_writer_seams_accept_ephemeral_code_materials_without_changing_v1_defaults():
    from hub.infrastructure.workflow_dag_preparation_repository import (
        WorkflowDagPreparationRepository,
    )

    freeze = inspect.signature(WorkflowDagPreparationRepository.freeze)
    mark_ready = inspect.signature(WorkflowDagPreparationRepository.mark_ready)
    freeze_inputs = inspect.signature(WorkflowRepository.freeze_inputs)
    mark_dag_inputs_ready = inspect.signature(WorkflowRepository.mark_dag_inputs_ready)
    for signature in (freeze, mark_ready, freeze_inputs, mark_dag_inputs_ready):
        parameter = signature.parameters['code_materials']
        assert parameter.default == ()
        assert parameter.kind is inspect.Parameter.KEYWORD_ONLY


def test_expiry_uses_metadata_only_reader_for_frozen_records(tmp_path, monkeypatch):
    repository, run, claim = prepared_store(tmp_path)
    result = freeze(repository, claim, candidate_for(repository, run))
    current = WorkflowDagExecutionReader(repository).read(OWNER, run.workflow_id)
    deadline = current.steps[0].wait_deadline

    def fail_full_read(*args, **kwargs):
        raise AssertionError('expiry must not require envelope material reads')

    monkeypatch.setattr(
        'hub.infrastructure.workflow_dag_preparation_repository.WorkflowDagPreparationReader.read',
        fail_full_read,
    )
    assert repository.expire_dag_preparation_wait(
        claim, step_key='root', generation=1,
        expected_revision=result.revision, now=deadline,
    ) is True


def test_first_root_freeze_replay_has_no_execution_or_second_event(tmp_path):
    repository, run, claim = prepared_store(tmp_path)
    result = freeze(repository, claim, candidate_for(repository, run))
    assert result.revision == run.revision + 1 and result.workflow_definition_version == 2
    snapshot = repository.dag_snapshot(OWNER, run.workflow_id)
    assert snapshot.steps[0].state == 'ready'
    assert snapshot.steps[0].resolved_digest is not None
    before = logical(repository)
    assert freeze(repository, claim, candidate_for(repository, run)) == result
    assert logical(repository) == before
    with repository.transaction(write=False) as connection:
        for table in ('workflow_dispatches', 'workflow_budget_reservations', 'workflow_dag_root_reservations',
                      'capability_reservations', 'workflow_dag_writer_leases'):
            assert connection.execute(f'SELECT count(*) FROM {table}').fetchone()[0] == 0


def test_freeze_pins_all_transitive_ancestors(tmp_path):
    graph = diamond()
    graph['steps'][-1]['contract']['input_refs'] = [prior('code')]
    repository, run, claim = prepared_store(tmp_path, graph=graph)
    with repository.transaction() as connection:
        for key in ('code', 'review-a', 'review-b'):
            connection.execute("UPDATE workflow_steps SET state='succeeded',subject_digest=? "
                'WHERE workflow_id=? AND step_key=?', ('a' * 64, run.workflow_id, key))
            connection.execute('INSERT INTO workflow_artifact_refs VALUES(?,?,?,?,?,?,?,?,?)',
                (OWNER, WORKSPACE, run.workflow_id, key, 1, 'output:source', 'out-' + key, 'b' * 64, 10))
            connection.execute('INSERT INTO workflow_evidence VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (OWNER, WORKSPACE, run.workflow_id, key, 1, 'proof-' + key, 'source-check@1', 'a' * 64,
                 'fixture', 'passed', 'report-' + key, 'c' * 64, 10, 'd' * 64, 1, 102))
    result = freeze(repository, claim, candidate_for(repository, run, key='join', target='node'), pending=True)
    assert result.revision == 2
    with repository.transaction(write=False) as connection:
        assert tuple(row[0] for row in connection.execute('SELECT producer_step FROM workflow_dag_edges '
            'WHERE workflow_id=? ORDER BY producer_step', (run.workflow_id,))) == ('code', 'review-a', 'review-b')
        assert tuple(row[0] for row in connection.execute('SELECT output_key FROM workflow_artifact_refs '
            "WHERE workflow_id=? AND step_key='join'", (run.workflow_id,))) == ('input:source',)


def test_private_gate_refuses_without_any_write(tmp_path):
    repository, run, claim = prepared_store(tmp_path, enabled=False)
    before = logical(repository)
    with pytest.raises(WorkflowRepositoryError, match='dag_preparation_disabled'):
        freeze(repository, claim, candidate_for(repository, run))
    assert logical(repository) == before


@pytest.mark.parametrize('value', [None, 0, 1, 'true', [], {}])
def test_preparation_gate_requires_an_exact_bool(tmp_path, value):
    with pytest.raises(WorkflowRepositoryError, match='invalid_dag_preparation_gate'):
        WorkflowRepository(tmp_path / 'unused', dag_preparation_enabled=value)


@pytest.mark.parametrize('change,error', [
    ('revision', 'revision_conflict'), ('worker', 'lease_mismatch'), ('epoch', 'lease_mismatch'),
    ('workspace', 'lease_mismatch'), ('lease', 'lease_mismatch'), ('cancel', 'admission_closed'),
    ('pause', 'admission_closed'), ('drain', 'admission_closed'), ('frozen', 'admission_frozen'),
    ('generation', 'dag_generation_conflict'), ('digest', 'dag_resolved_conflict'),
])
def test_rechecks_original_fence_and_candidate_without_writes(tmp_path, change, error):
    repository, run, claim = prepared_store(tmp_path)
    candidate = candidate_for(repository, run)
    if change in {'worker', 'epoch', 'workspace'}:
        claim = replace(claim, **{'worker': {'worker_id': 'other'}, 'epoch': {'epoch': 2},
                                  'workspace': {'workspace_id': 'other'}}[change])
    elif change == 'generation':
        candidate = replace(candidate, consumer=replace(candidate.consumer, generation=2))
    elif change == 'digest':
        candidate = replace(candidate, definition_digest='f' * 64)
    else:
        with repository.transaction() as connection:
            if change in {'drain', 'frozen'}:
                connection.execute('UPDATE workflow_schema_meta SET admission_mode=?', (change,))
            else:
                expression = {'revision': 'revision=revision+1', 'lease': 'lease_expires_at=103',
                              'cancel': 'cancel_requested=1', 'pause': 'pause_requested=1'}[change]
                connection.execute('UPDATE workflow_runs SET ' + expression + ' WHERE workflow_id=?', (run.workflow_id,))
    before = logical(repository)
    with pytest.raises(WorkflowRepositoryError, match=error):
        freeze(repository, claim, candidate)
    assert logical(repository) == before


@pytest.mark.parametrize('stage', ['refs', 'run', 'event'])
@pytest.mark.parametrize('external', [False, True])
def test_failure_rolls_back_the_complete_original_transaction(tmp_path, stage, external, monkeypatch):
    repository, run, claim = prepared_store(tmp_path)
    candidate = candidate_for(repository, run)
    before = logical(repository)
    def fail(*args, **kwargs):
        raise RuntimeError('injected-preparation')
    if stage in {'refs', 'event'}:
        name = '_input_artifacts' if stage == 'refs' else '_event'
        original = getattr(repository, name)
        def after(*args, **kwargs):
            original(*args, **kwargs)
            fail()
        monkeypatch.setattr(repository, name, after)
    else:
        with repository.transaction() as connection:
            connection.execute("CREATE TRIGGER fail_preparation_run BEFORE UPDATE OF revision ON workflow_runs "
                               "BEGIN SELECT RAISE(ABORT,'injected-preparation'); END")
        before = logical(repository)
    expected = (RuntimeError, WorkflowRepositoryError)
    if external:
        with repository.transaction() as connection:
            with pytest.raises(expected):
                freeze(repository, claim, candidate, connection=connection)
            assert connection.execute("SELECT state FROM workflow_steps WHERE workflow_id=?", (run.workflow_id,)).fetchone()[0] == 'pending'
    else:
        with pytest.raises(expected):
            freeze(repository, claim, candidate)
    assert logical(repository) == before


def test_original_writer_does_not_open_connections_or_read_artifact_bytes(tmp_path, monkeypatch):
    import sqlite3

    from hub.platform.artifacts import ArtifactStore
    repository, run, claim = prepared_store(tmp_path)
    candidate = candidate_for(repository, run)
    def fail(*args, **kwargs):
        raise AssertionError('unexpected writer IO')
    with repository.transaction() as connection:
        monkeypatch.setattr(sqlite3, 'connect', fail)
        monkeypatch.setattr(repository, 'transaction', fail)
        monkeypatch.setattr(ArtifactStore, 'read', fail)
        result = freeze(repository, claim, candidate, connection=connection)
        assert result.revision == 2


def test_unprepared_defer_is_idempotent_preserves_deadline_and_can_freeze(tmp_path):
    repository, run, claim = prepared_store(tmp_path)
    result = repository.defer_dag_preparation(claim, step_key='root', generation=1,
        expected_revision=run.revision, reason_code='step_registration_missing', now=103)
    current = WorkflowDagExecutionReader(repository).read(OWNER, run.workflow_id)
    assert current.steps[0].state == 'waiting_node'
    assert current.steps[0].resolved_snapshot is None
    deadline = current.steps[0].wait_deadline
    before = logical(repository)
    assert repository.defer_dag_preparation(claim, step_key='root', generation=1,
        expected_revision=result.revision, reason_code='step_registration_missing', now=104) == result
    assert logical(repository) == before
    freeze(repository, claim, candidate_for(repository, run), now=105)
    assert WorkflowDagExecutionReader(repository).read(OWNER, run.workflow_id).steps[0].wait_deadline == deadline


def test_unprepared_defer_requires_graph_ready_generation(tmp_path):
    repository, run, claim = prepared_store(tmp_path, graph=definition([step('root'), step('child', ('root',))]))
    before = logical(repository)
    with pytest.raises(WorkflowRepositoryError, match='step_not_graph_ready'):
        repository.defer_dag_preparation(claim, step_key='child', generation=1,
            expected_revision=run.revision, reason_code='input_resolution_required', now=103)
    assert logical(repository) == before


def test_expiry_is_exact_generation_preserves_freeze_and_never_extends_wait(tmp_path):
    repository, run, claim = prepared_store(tmp_path)
    result = freeze(repository, claim, candidate_for(repository, run))
    current = WorkflowDagExecutionReader(repository).read(OWNER, run.workflow_id)
    deadline = current.steps[0].wait_deadline
    with repository.transaction() as connection:
        connection.execute('UPDATE workflow_runs SET lease_expires_at=? WHERE workflow_id=?',
                           (deadline + 50, run.workflow_id))
    assert repository.expire_dag_preparation_wait(claim, step_key='root', generation=1,
        expected_revision=result.revision, now=deadline - 1) is False
    assert repository.expire_dag_preparation_wait(claim, step_key='root', generation=1,
        expected_revision=result.revision, now=deadline) is True
    expired = WorkflowDagExecutionReader(repository).read(OWNER, run.workflow_id)
    assert expired.workflow.execution_state == expired.steps[0].state == 'failed'
    assert expired.steps[0].reason_code == 'wait_deadline_exceeded'
    assert expired.steps[0].resolved_snapshot == current.steps[0].resolved_snapshot
    assert expired.steps[0].wait_deadline == deadline
    before = logical(repository)
    assert repository.expire_dag_preparation_wait(claim, step_key='root', generation=1,
        expected_revision=expired.workflow.revision, now=deadline + 1) is False
    assert logical(repository) == before


def test_ready_root_check_replays_without_any_mutation(tmp_path):
    repository, run, claim = prepared_store(tmp_path)
    result = freeze(repository, claim, candidate_for(repository, run))
    before = logical(repository)
    ready = repository.mark_dag_inputs_ready(claim, step_key='root', generation=1,
        expected_revision=result.revision, now=104)
    assert ready.state == 'ready' and ready.changed is False and ready.workflow_revision == result.revision
    assert logical(repository) == before


def test_node_target_with_no_artifacts_still_requires_an_exact_empty_command_set(tmp_path, monkeypatch):
    from hub.infrastructure import artifact_input_repository

    repository, run, claim = prepared_store(tmp_path)
    frozen = freeze(repository, claim, candidate_for(repository, run, target='node'))
    calls = []
    def corrupt(*args, **kwargs):
        calls.append(kwargs)
        return False
    monkeypatch.setattr(artifact_input_repository, 'node_input_receipts_ready', corrupt)
    before = logical(repository)
    with pytest.raises(WorkflowRepositoryError, match='input_receipt_required'):
        repository.mark_dag_inputs_ready(claim, step_key='root', generation=1,
            expected_revision=frozen.revision, now=104)
    assert len(calls) == 1
    assert logical(repository) == before
