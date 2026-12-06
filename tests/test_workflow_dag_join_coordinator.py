"""Join preparation through the original coordinator, reader and fenced writer.

Producer terminal rows are fixture facts, not execution or settlement evidence.
The root-budget refusal is intentional: this slice cannot execute a multi-step
DAG and must not relax the prepared-only contract to make a join pass.
"""
from __future__ import annotations

import asyncio
from dataclasses import replace

import pytest

from fleet_core.workflow.contract_types import CatalogRef
from hub.domain.workflow_dag_execution_facts import project_execution_facts
from hub.infrastructure.workflow_dag_execution_reader import WorkflowDagExecutionReader
from hub.infrastructure.workflow_dag_preparation_reader import WorkflowDagPreparationReader
from hub.infrastructure.workflow_input_resolver import WorkflowArtifactInputResolver
from hub.infrastructure.workflow_repository import WorkflowRepositoryError
from hub.platform.artifacts import ArtifactStore
from tests.test_workflow_coordinator import Clock
from tests.test_workflow_dag import diamond, prior
from tests.test_workflow_dag_migration import inventory
from tests.test_workflow_dag_preparation_coordinator import available, coordinator, registration, trap_linear
from tests.test_workflow_dag_preparation_repository import candidate_for, freeze, prepared_store
from tests.test_workflow_repository import OWNER, WORKSPACE


def join_store(tmp_path):
    data = diamond()
    # review-b is deliberately unconsumed; its generation/evidence must still
    # gate the join and be pinned in the ancestor closure.
    data['steps'][-1]['contract']['input_refs'] = [prior('code'), prior('review-a', ref_key='review')]
    repository, run, claim = prepared_store(tmp_path, graph=data)
    artifacts = ArtifactStore(tmp_path / 'artifacts')
    source = tmp_path / 'join-ancestor.txt'
    source.write_text('join ancestor fixture', encoding='utf-8')
    manifest = artifacts.put_file(OWNER, WORKSPACE, source)
    with repository.transaction() as connection:
        for key in ('code', 'review-a', 'review-b'):
            connection.execute("UPDATE workflow_steps SET state='succeeded',subject_digest=? "
                'WHERE workflow_id=? AND step_key=?', ('a' * 64, run.workflow_id, key))
            connection.execute('INSERT INTO workflow_artifact_refs VALUES(?,?,?,?,?,?,?,?,?)',
                (OWNER, WORKSPACE, run.workflow_id, key, 1, 'output:source',
                 manifest['artifact_id'], manifest['sha256'], manifest['size']))
            connection.execute('INSERT INTO workflow_evidence VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (OWNER, WORKSPACE, run.workflow_id, key, 1, 'proof-' + key, 'source-check@1',
                 'a' * 64, 'fixture', 'passed', manifest['artifact_id'], manifest['sha256'],
                 manifest['size'], 'd' * 64, 1, 102))
    current = read(repository, run)
    service = coordinator(repository, Clock(103), preparations=(registration(current, 'join'),),
        input_resolver=WorkflowArtifactInputResolver(repository, artifacts), action_limit=1)
    return repository, run, claim, service


def read(repository, run):
    return WorkflowDagExecutionReader(repository).read(OWNER, run.workflow_id)


def advance(repository, run, claim, service):
    return asyncio.run(service._advance(claim, read(repository, run)))


def assert_no_execution(repository, run):
    with repository.transaction(write=False) as connection:
        for table in ('platform_commands', 'platform_command_outbox', 'workflow_dispatches',
                      'workflow_budget_reservations', 'workflow_dag_root_reservations',
                      'capability_reservations', 'workflow_dag_writer_leases'):
            assert connection.execute(f'SELECT count(*) FROM {table}').fetchone()[0] == 0, table
        assert connection.execute(
            'SELECT count(*) FROM workflow_runs WHERE workflow_id=?', (run.workflow_id,),
        ).fetchone()[0] == 1


def test_original_tick_join_freeze_replay_keeps_every_ancestor_without_execution(tmp_path, monkeypatch):
    repository, run, _claim, service = join_store(tmp_path)
    available(repository, run.workflow_id)
    trap_linear(repository, monkeypatch)
    assert service.dag_fixed_test_dispatch_enabled is False
    assert project_execution_facts(read(repository, run)).ready_steps == ('join',)

    result = asyncio.run(service.tick(103))

    assert result.claimed == 1 and result.failures == ()
    frozen = WorkflowDagPreparationReader(repository).read(
        OWNER, run.workflow_id, step_key='join', generation=1,
    )
    assert frozen.consumer.step.state == 'ready'
    assert [(edge.producer.step_key, edge.producer.generation, edge.definition_digest)
            for edge in frozen.edges] == [(key, 1, run.definition_digest)
                                         for key in ('code', 'review-a', 'review-b')]
    assert [item.ref_key for item in frozen.input_artifacts] == ['review', 'source']
    service.clock.now = 104
    assert asyncio.run(service.tick(104)).failures == ()
    replayed = WorkflowDagPreparationReader(repository).read(
        OWNER, run.workflow_id, step_key='join', generation=1,
    )
    # The coordinator releases its claim with a later polling time. Every
    # preparation fact and workflow revision must remain identical.
    assert replace(replayed, workflow=replace(
        replayed.workflow, next_poll_at=frozen.workflow.next_poll_at,
    )) == frozen
    assert_no_execution(repository, run)


@pytest.mark.parametrize('condition', ['unknown', 'failed', 'cancelled', 'missing-evidence',
                                     'inconclusive', 'missing-output'])
def test_join_coordinator_holds_on_unconsumed_sibling_state_or_evidence(tmp_path, monkeypatch, condition):
    repository, run, claim, service = join_store(tmp_path)
    with repository.transaction() as connection:
        parameters = (run.workflow_id, 'review-b')
        if condition in {'unknown', 'failed', 'cancelled'}:
            connection.execute('UPDATE workflow_steps SET state=? WHERE workflow_id=? AND step_key=?',
                               (condition, *parameters))
        elif condition == 'missing-evidence':
            connection.execute('UPDATE workflow_evidence SET is_current=0 WHERE workflow_id=? AND step_key=?',
                               parameters)
        elif condition == 'inconclusive':
            connection.execute("UPDATE workflow_evidence SET result='inconclusive' "
                               'WHERE workflow_id=? AND step_key=?', parameters)
        else:
            connection.execute('DELETE FROM workflow_artifact_refs WHERE workflow_id=? AND step_key=?', parameters)
    current = read(repository, run)
    assert 'join' not in project_execution_facts(current).ready_steps
    before = inventory(repository.db_path)
    monkeypatch.setattr(service.input_resolver, 'resolve_dag_materials',
                        lambda *_a, **_kw: pytest.fail('held join reached material resolution'))

    assert advance(repository, run, claim, service) is None

    assert inventory(repository.db_path) == before
    assert_no_execution(repository, run)


@pytest.mark.parametrize('field,value,reason', [
    ('owner_id', 'other-owner', 'step_registration_missing'),
    ('workspace_id', 'other-workspace', 'step_registration_missing'),
    ('definition_digest', 'e' * 64, 'step_registration_missing'),
    ('policy_ref', CatalogRef('workspace-safe', 2), 'registration_conflict'),
])
def test_join_registration_scope_and_policy_defer_once_without_preparation(tmp_path, field, value, reason):
    repository, run, claim, _service = join_store(tmp_path)
    wrong = replace(registration(read(repository, run), 'join'), **{field: value})
    service = coordinator(repository, Clock(103), preparations=(wrong,))

    advance(repository, run, claim, service)

    current = read(repository, run)
    join = next(item for item in current.steps if item.step_key == 'join')
    assert (join.state, join.reason_code, join.resolved_snapshot) == ('waiting_node', reason, None)
    before = inventory(repository.db_path)
    advance(repository, run, claim, service)
    assert inventory(repository.db_path) == before
    with repository.transaction(write=False) as connection:
        assert connection.execute('SELECT count(*) FROM workflow_dag_edges').fetchone()[0] == 0
    assert_no_execution(repository, run)


@pytest.mark.parametrize('race,error', [
    ('lease', 'lease_mismatch'),
    ('ancestor-generation', 'dag_generation_conflict'),
    ('root-budget', 'dag_preparation_facts_invalid'),
])
def test_join_writer_rechecks_lease_ancestor_and_budget_after_original_resolution(tmp_path, race, error):
    repository, run, claim, service = join_store(tmp_path)
    original = service.input_resolver
    after_race = []

    class RacingOriginalResolver:
        async def resolve_dag(self, facts, key, adapter):
            resolution = await original.resolve_dag(facts, key, adapter)
            with repository.transaction() as connection:
                if race == 'lease':
                    connection.execute('UPDATE workflow_runs SET lease_expires_at=103 WHERE workflow_id=?',
                                       (run.workflow_id,))
                elif race == 'ancestor-generation':
                    row = dict(connection.execute("SELECT * FROM workflow_steps WHERE workflow_id=? "
                        "AND step_key='review-b' AND is_current=1", (run.workflow_id,)).fetchone())
                    connection.execute("UPDATE workflow_steps SET is_current=0 WHERE workflow_id=? "
                                       "AND step_key='review-b'", (run.workflow_id,))
                    connection.execute("UPDATE workflow_evidence SET is_current=0 WHERE workflow_id=? "
                                       "AND step_key='review-b'", (run.workflow_id,))
                    row.update(generation=2)
                    connection.execute('INSERT INTO workflow_steps(' + ','.join(row) + ') VALUES('
                        + ','.join('?' for _ in row) + ')', tuple(row.values()))
                else:
                    # Presence is enough to fail closed. This is deliberately
                    # not a simulated admission, settlement or provider usage.
                    connection.execute('INSERT INTO workflow_dag_root_reservations VALUES(?,?,?,?,?,?,?,?)',
                        (OWNER, WORKSPACE, run.workflow_id, facts.definition.budget.max_tokens,
                         facts.definition.budget.max_model_requests, 0, 0, 'reserved'))
            after_race.append(inventory(repository.db_path))
            return resolution

    service.input_resolver = RacingOriginalResolver()
    with pytest.raises(WorkflowRepositoryError, match='^' + error + '$'):
        advance(repository, run, claim, service)

    assert len(after_race) == 1
    assert inventory(repository.db_path) == after_race[0]
    join = next(item for item in read(repository, run).steps if item.step_key == 'join')
    assert (join.state, join.resolved_snapshot) == ('pending', None)


@pytest.mark.parametrize('stage', ['input-refs', 'event'])
def test_join_coordinator_writer_failure_rolls_back_all_ancestor_edges_and_inputs(tmp_path, monkeypatch, stage):
    repository, run, claim, service = join_store(tmp_path)
    method = '_input_artifacts' if stage == 'input-refs' else '_event'
    original = getattr(repository, method)

    def fail_after_write(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError('join-writer-failure')

    monkeypatch.setattr(repository, method, fail_after_write)
    before = inventory(repository.db_path)
    with pytest.raises(RuntimeError, match='^join-writer-failure$'):
        advance(repository, run, claim, service)
    assert inventory(repository.db_path) == before
    assert_no_execution(repository, run)


def test_join_replay_rejects_changed_ancestor_digest_without_overwriting_history(tmp_path):
    repository, run, claim, service = join_store(tmp_path)
    advance(repository, run, claim, service)
    candidate = candidate_for(repository, run, key='join')
    with repository.transaction() as connection:
        connection.execute("UPDATE workflow_dag_edges SET definition_digest=? "
            "WHERE workflow_id=? AND consumer_step='join' AND producer_step='review-b'",
            ('f' * 64, run.workflow_id))
    before = inventory(repository.db_path)

    with pytest.raises(WorkflowRepositoryError, match='^dag_preparation_facts_invalid$'):
        freeze(repository, claim, candidate)
    assert inventory(repository.db_path) == before
    assert_no_execution(repository, run)
