"""The original coordinator observes one fenced DAG budget, never admits it."""
from __future__ import annotations

import asyncio
import inspect
import json
import sqlite3
from contextlib import contextmanager
from dataclasses import FrozenInstanceError, asdict, replace

import pytest

from fleet_core.workflow.identity import dispatch_token
from hub.application.workflow_coordinator import (
    TickSummary,
    WorkflowCoordinator,
    WorkflowCoordinatorError,
)
from hub.infrastructure.workflow_dag_budget import WorkflowDagBudgetReader
from hub.infrastructure.workflow_dag_execution_reader import WorkflowDagExecutionReader
from hub.infrastructure.workflow_repository import (
    WorkflowRepository,
    WorkflowRepositoryError,
)
from hub.platform.artifacts import ArtifactStore
from tests.test_workflow_coordinator import Clock
from tests.test_workflow_dag import definition, parse, step
from tests.test_workflow_dag_migration import inventory
from tests.test_workflow_dag_preparation_coordinator import (
    available,
    coordinator,
    trap_linear,
)
from tests.test_workflow_dag_preparation_repository import (
    candidate_for,
    freeze,
    prepared_store,
)
from tests.test_workflow_repository import OWNER, WORKSPACE


def ready_store(tmp_path, *, keys=('root',)):
    repository, run, claim = prepared_store(tmp_path, graph=definition([step(key) for key in keys]))
    for key in keys:
        freeze(repository, claim, candidate_for(repository, run, key=key))
    return repository, run, claim


def precheck(repository, claim, *, key='root', generation=1, revision=None, now=104):
    if revision is None:
        revision = repository.get(OWNER, claim.workflow_id).revision
    return repository.precheck_dag_budget(claim, step_key=key, generation=generation,
        expected_revision=revision, now=now)


def enable(repository):
    repository.dag_budget_precheck_enabled = True


def assert_no_execution(repository, workflow):
    with repository.transaction(write=False) as connection:
        for table in ('workflow_dispatches', 'workflow_budget_reservations',
                      'workflow_dag_root_reservations', 'capability_reservations',
                      'workflow_dag_writer_leases'):
            assert connection.execute(f'SELECT count(*) FROM {table} WHERE workflow_id=?',
                                      (workflow,)).fetchone()[0] == 0


def test_precheck_gates_and_tick_field_are_backwards_compatible(tmp_path):
    repository, _, _ = prepared_store(tmp_path)
    assert repository.dag_budget_precheck_enabled is False
    assert inspect.signature(WorkflowRepository).parameters['dag_budget_precheck_enabled'].default is False
    assert inspect.signature(WorkflowCoordinator).parameters['dag_budget_precheck_enabled'].default is False
    assert TickSummary(0, 0, 0, 0).dag_budget_prechecks == ()
    assert TickSummary(0, 0, 0, 0, ()).dag_budget_prechecks == ()
    assert json.loads(json.dumps(asdict(TickSummary(0, 0, 0, 0))))['dag_budget_prechecks'] == []


@pytest.mark.parametrize('value', [None, 0, 1, 'true', (), {}])
def test_precheck_gates_require_exact_bool(tmp_path, value):
    repository, _, _ = prepared_store(tmp_path)
    with pytest.raises(WorkflowRepositoryError, match='invalid_dag_budget_precheck_gate'):
        WorkflowRepository(repository.db_path, dag_budget_precheck_enabled=value)
    with pytest.raises(WorkflowCoordinatorError, match='invalid_coordinator_configuration'):
        coordinator(repository, Clock(104), dag_budget_precheck_enabled=value)


def test_default_off_ready_tick_never_calls_budget_reader(tmp_path, monkeypatch):
    repository, run, _ = ready_store(tmp_path)
    available(repository, run.workflow_id)
    monkeypatch.setattr(WorkflowDagBudgetReader, 'precheck',
        lambda *_args, **_kwargs: pytest.fail('disabled budget precheck ran'))
    trap_linear(repository, monkeypatch)
    before_revision = repository.get(OWNER, run.workflow_id).revision
    result = asyncio.run(coordinator(repository, Clock(104), dispatch_enabled=True).tick(104))
    assert result.failures == () and result.dag_budget_prechecks == ()
    assert repository.get(OWNER, run.workflow_id).revision == before_revision
    assert_no_execution(repository, run.workflow_id)


def test_disabled_repository_returns_before_any_transaction(tmp_path, monkeypatch):
    repository, _, claim = ready_store(tmp_path)
    monkeypatch.setattr(repository, 'transaction',
        lambda *_args, **_kwargs: pytest.fail('disabled precheck opened transaction'))
    with pytest.raises(WorkflowRepositoryError, match='dag_budget_precheck_disabled'):
        precheck(repository, claim, revision=2)


def test_original_writer_fence_and_budget_share_one_connection_without_any_write(tmp_path, monkeypatch):
    repository, run, claim = ready_store(tmp_path)
    enable(repository)
    before = inventory(repository.db_path)
    original_transaction, original_fenced = repository.transaction, repository._fenced
    original_open, original_reader = repository._creation_open, WorkflowDagBudgetReader.precheck
    events, connections, changes = [], [], []

    @contextmanager
    def transaction(*, write=True):
        assert write is True
        with original_transaction(write=write) as connection:
            connections.append(connection)
            changes.append(connection.total_changes)
            yield connection
            assert connection.total_changes == changes[-1]

    def fenced(connection, *args, **kwargs):
        assert connection is connections[-1] and connection.in_transaction
        assert kwargs['workflow_schema_version'] == 2
        events.append('fence')
        return original_fenced(connection, *args, **kwargs)

    def creation_open(connection, *args, **kwargs):
        assert connection is connections[-1] and kwargs['workflow_schema_version'] == 2
        events.append('open')
        return original_open(connection, *args, **kwargs)

    def reader(self, owner, workflow, **kwargs):
        assert kwargs['connection'] is connections[-1]
        assert (owner, workflow, kwargs['step_key'], kwargs['generation']) == (OWNER, run.workflow_id, 'root', 1)
        assert (kwargs['reserve_tokens'], kwargs['reserve_requests']) == (10, 2)
        events.append('budget')
        monkeypatch.setattr(repository, 'transaction',
            lambda *_args, **_kwargs: pytest.fail('budget reader reopened the store'))
        return original_reader(self, owner, workflow, **kwargs)

    monkeypatch.setattr(repository, 'transaction', transaction)
    monkeypatch.setattr(repository, '_fenced', fenced)
    monkeypatch.setattr(repository, '_creation_open', creation_open)
    monkeypatch.setattr(WorkflowDagBudgetReader, 'precheck', reader)
    monkeypatch.setattr(ArtifactStore, 'read', lambda *_args, **_kwargs: pytest.fail('artifact IO inside writer'))
    result = precheck(repository, claim, revision=run.revision + 1)
    assert result.budget_available and result.first_root and result.execution_authorized is False
    assert events == ['fence', 'open', 'budget'] and len(connections) == 1
    assert inventory(repository.db_path) == before


def test_enabled_tick_emits_one_immutable_scoped_observation_for_multiple_ready_steps(tmp_path, monkeypatch):
    repository, run, _ = ready_store(tmp_path, keys=('left', 'right'))
    enable(repository)
    available(repository, run.workflow_id)
    trap_linear(repository, monkeypatch)
    calls = []
    original = repository.precheck_dag_budget

    def observed(claim, **kwargs):
        calls.append((claim, kwargs))
        return original(claim, **kwargs)

    monkeypatch.setattr(repository, 'precheck_dag_budget', observed)
    monkeypatch.setattr(ArtifactStore, 'read', lambda *_args, **_kwargs: pytest.fail('budget tick reads artifacts'))
    revision = repository.get(OWNER, run.workflow_id).revision
    result = asyncio.run(coordinator(repository, Clock(104), dag_budget_precheck_enabled=True,
        dispatch_enabled=True).tick(104))
    assert result.failures == () and len(calls) == len(result.dag_budget_prechecks) == 1
    observed = result.dag_budget_prechecks[0]
    assert (observed.owner_id, observed.workspace_id, observed.workflow_id, observed.workflow_revision,
            observed.step_key, observed.generation) == (OWNER, WORKSPACE, run.workflow_id, revision, 'left', 1)
    assert observed.decision.budget_available and observed.execution_authorized is False
    assert observed.decision.root_used_tokens == observed.decision.root_used_requests == 0
    assert [(item.step_key, item.tokens, item.requests) for item in observed.decision.step_occupancy] == [
        ('left', 0, 0), ('right', 0, 0)]
    with pytest.raises(FrozenInstanceError):
        observed.generation = 2
    assert json.loads(json.dumps(asdict(result)))['dag_budget_prechecks'][0]['step_key'] == 'left'
    assert repository.get(OWNER, run.workflow_id).revision == revision
    assert_no_execution(repository, run.workflow_id)


@pytest.mark.parametrize('change,code', [
    ('revision', 'revision_conflict'), ('worker', 'lease_mismatch'), ('epoch', 'lease_mismatch'),
    ('expired', 'lease_mismatch'), ('generation', 'dag_generation_conflict'),
    ('pending', 'dag_budget_precheck_not_ready'), ('pause', 'admission_closed'),
    ('cancel', 'admission_closed'), ('drain', 'admission_closed'), ('frozen', 'admission_frozen'),
])
def test_fences_and_ready_recheck_fail_without_writes(tmp_path, change, code):
    repository, run, claim = ready_store(tmp_path)
    enable(repository)
    revision, generation, now = repository.get(OWNER, run.workflow_id).revision, 1, 104
    if change in {'pause', 'cancel', 'pending', 'drain', 'frozen'}:
        with repository.transaction() as connection:
            if change in {'pause', 'cancel'}:
                connection.execute(f'UPDATE workflow_runs SET {change}_requested=1 WHERE workflow_id=?', (run.workflow_id,))
            elif change == 'pending':
                connection.execute("UPDATE workflow_steps SET state='pending' WHERE workflow_id=?", (run.workflow_id,))
            else:
                connection.execute('UPDATE workflow_schema_meta SET admission_mode=?', (change,))
    elif change == 'revision':
        revision += 1
    elif change in {'worker', 'epoch'}:
        claim = replace(claim, **({'worker_id': 'other'} if change == 'worker' else {'epoch': 2}))
    elif change == 'expired':
        now = 200
    else:
        generation = 2
    before = inventory(repository.db_path)
    with pytest.raises(WorkflowRepositoryError, match=code):
        precheck(repository, claim, revision=revision, generation=generation, now=now)
    assert inventory(repository.db_path) == before


@pytest.mark.parametrize('code', ['dag_budget_inventory_invalid', 'dag_budget_transaction_invalid',
                                'dag_budget_unknown', 'revision_conflict'])
def test_tick_omits_invalid_or_stale_budget_result_and_keeps_original_state(tmp_path, monkeypatch, code):
    repository, run, _ = ready_store(tmp_path)
    enable(repository)
    available(repository, run.workflow_id)
    revision = repository.get(OWNER, run.workflow_id).revision

    def reject(*_args, **_kwargs):
        raise WorkflowRepositoryError(code)

    monkeypatch.setattr(repository, 'precheck_dag_budget', reject)
    result = asyncio.run(coordinator(repository, Clock(104), dag_budget_precheck_enabled=True).tick(104))
    assert result.failures == () and result.dag_budget_prechecks == ()
    assert repository.get(OWNER, run.workflow_id).revision == revision
    assert_no_execution(repository, run.workflow_id)


def sibling_budget(repository, run, *, kind):
    current = WorkflowDagExecutionReader(repository).read(OWNER, run.workflow_id)
    sibling = next(item for item in current.steps if item.step_key == 'used')
    settlement = 'unknown' if kind == 'unknown' else 'reserved'
    with repository.transaction() as connection:
        connection.execute("UPDATE workflow_steps SET state='running',target_key='target' "
            "WHERE workflow_id=? AND step_key='used'", (run.workflow_id,))
        connection.execute('INSERT INTO workflow_dag_root_reservations VALUES(?,?,?,?,?,?,?,?)', (
            OWNER, WORKSPACE, run.workflow_id, current.definition.budget.max_tokens,
            current.definition.budget.max_model_requests, 0, 0, 'reserved'))
        connection.execute('INSERT INTO workflow_budget_reservations(owner_id,workspace_id,workflow_id,step_key,'
            'generation,reserved_tokens,reserved_requests,settlement,charged_tokens,charged_requests,created_at,updated_at) '
            "VALUES(?,?,?,'used',1,10,2,?,?,?,103,103)",
            (OWNER, WORKSPACE, run.workflow_id, settlement, 11 if kind == 'overrun' else None, None))
        connection.execute('INSERT INTO workflow_dispatches(owner_id,workspace_id,workflow_id,step_key,generation,'
            "token,payload_hash,stage,target_key,created_at,updated_at) VALUES(?,?,?,'used',1,?,?,'intent','target',103,103)",
            (OWNER, WORKSPACE, run.workflow_id, dispatch_token(OWNER, run.workflow_id, 'used', 1), sibling.resolved_digest))
        if kind == 'dirty':
            connection.execute('INSERT INTO workflow_budget_checks(owner_id,workflow_id,step_key,generation,active,'
                "service_sequence) VALUES(?,?,'used',1,1,0)", (OWNER, run.workflow_id))


@pytest.mark.parametrize('kind', ['unknown', 'dirty', 'overrun'])
def test_tick_exposes_all_history_budget_refusal_without_new_reservation_or_write(tmp_path, monkeypatch, kind):
    repository, run, _ = ready_store(tmp_path, keys=('candidate', 'used'))
    enable(repository)
    sibling_budget(repository, run, kind=kind)
    available(repository, run.workflow_id)
    trap_linear(repository, monkeypatch)
    revision = repository.get(OWNER, run.workflow_id).revision
    before = inventory(repository.db_path)
    result = asyncio.run(coordinator(repository, Clock(104), dag_budget_precheck_enabled=True).tick(104))
    assert result.failures == () and len(result.dag_budget_prechecks) == 1
    observed = result.dag_budget_prechecks[0]
    assert observed.step_key == 'candidate'
    assert observed.decision.reason_code == 'dag_budget_' + kind
    assert not observed.decision.budget_available and observed.execution_authorized is False
    assert repository.get(OWNER, run.workflow_id).revision == revision
    after = inventory(repository.db_path)
    for table, rows in before.items():
        if table not in {'workflow_runs', 'workflow_coordinator_owners'}:
            assert after[table] == rows


def test_reader_failure_rolls_back_original_transaction_and_does_not_mutate_store(tmp_path, monkeypatch):
    repository, _, claim = ready_store(tmp_path)
    enable(repository)
    before = inventory(repository.db_path)
    transactions = []
    original = repository.transaction

    @contextmanager
    def transaction(*, write=True):
        with original(write=write) as connection:
            transactions.append(connection)
            yield connection

    def reject(_reader, *_args, **kwargs):
        assert kwargs['connection'] is transactions[-1]
        raise WorkflowRepositoryError('dag_budget_inventory_invalid')

    monkeypatch.setattr(repository, 'transaction', transaction)
    monkeypatch.setattr(WorkflowDagBudgetReader, 'precheck', reject)
    with pytest.raises(WorkflowRepositoryError, match='dag_budget_inventory_invalid'):
        precheck(repository, claim, revision=2)
    assert inventory(repository.db_path) == before
    with pytest.raises(sqlite3.ProgrammingError, match='closed'):
        transactions[0].execute('SELECT 1')


@pytest.mark.parametrize('state', ['dispatching', 'running', 'waiting_external', 'succeeded'])
def test_writer_rejects_sibling_execution_without_budget_or_dispatch_history(tmp_path, state):
    repository, run, claim = ready_store(tmp_path, keys=('candidate', 'used'))
    enable(repository)
    with repository.transaction() as connection:
        connection.execute('UPDATE workflow_steps SET state=? WHERE workflow_id=? AND step_key=\'used\'',
            (state, run.workflow_id))
    before = inventory(repository.db_path)
    with pytest.raises(WorkflowRepositoryError, match='dag_budget_inventory_invalid'):
        precheck(repository, claim, key='candidate')
    assert inventory(repository.db_path) == before


def second_ready_workflow(repository):
    run = repository.create_dag(OWNER, WORKSPACE, 'second-dag', client_token='second-dag-token',
        definition=parse(definition([step('other')])), now=102)
    with repository.transaction() as connection:
        connection.execute('UPDATE workflow_runs SET lease_owner=NULL,lease_expires_at=NULL')
    claims = repository.claim_fair_due(worker_id='second-worker', now=104, limit=32)
    claim = next(item for item in claims if item.workflow_id == run.workflow_id)
    freeze(repository, claim, candidate_for(repository, run, key='other'), now=104)
    repository.release_claims(claims, now=104, next_poll_at=104)
    return run


def test_original_tick_budget_reader_is_globally_bounded_to_one_workflow(tmp_path, monkeypatch):
    repository, first, _ = ready_store(tmp_path)
    available(repository, first.workflow_id)
    second = second_ready_workflow(repository)
    enable(repository)
    calls = []
    original = repository.precheck_dag_budget

    def count(claim, **kwargs):
        calls.append(claim.workflow_id)
        return original(claim, **kwargs)

    monkeypatch.setattr(repository, 'precheck_dag_budget', count)
    result = asyncio.run(coordinator(repository, Clock(105), dag_budget_precheck_enabled=True).tick(105))
    assert result.claimed == result.examined == 2 and result.failures == ()
    assert len(calls) == len(result.dag_budget_prechecks) == 1
    assert calls[0] in {first.workflow_id, second.workflow_id}
    assert_no_execution(repository, first.workflow_id)
    assert_no_execution(repository, second.workflow_id)


def test_budget_observation_waits_for_pending_preparation_without_starving_next_step(tmp_path, monkeypatch):
    repository, run, claim = prepared_store(tmp_path, graph=definition([step('left'), step('right')]))
    freeze(repository, claim, candidate_for(repository, run, key='left'))
    enable(repository)
    available(repository, run.workflow_id)
    facts = WorkflowDagExecutionReader(repository).read(OWNER, run.workflow_id)
    from tests.test_workflow_dag_preparation_coordinator import registration

    monkeypatch.setattr(WorkflowDagBudgetReader, 'precheck',
        lambda *_args, **_kwargs: pytest.fail('precheck overtook input preparation'))
    result = asyncio.run(coordinator(repository, Clock(104), dag_budget_precheck_enabled=True,
        preparations=(registration(facts, 'right'),)).tick(104))
    assert result.failures == () and result.dag_budget_prechecks == ()
    current = WorkflowDagExecutionReader(repository).read(OWNER, run.workflow_id)
    assert tuple(item.state for item in current.steps) == ('ready', 'ready')


def test_waiting_receipt_is_reconciled_before_budget_observation(tmp_path, monkeypatch):
    repository, run, claim = prepared_store(tmp_path, graph=definition([step('left'), step('right')]))
    freeze(repository, claim, candidate_for(repository, run, key='left'))
    freeze(repository, claim, candidate_for(repository, run, key='right'))
    with repository.transaction() as connection:
        connection.execute("UPDATE workflow_steps SET state='waiting_node' WHERE workflow_id=? AND step_key='right'",
            (run.workflow_id,))
    enable(repository)
    available(repository, run.workflow_id)
    calls = []
    original = repository.mark_dag_inputs_ready

    def reconcile(claim, **kwargs):
        calls.append(kwargs['step_key'])
        return original(claim, **kwargs)

    monkeypatch.setattr(repository, 'mark_dag_inputs_ready', reconcile)
    monkeypatch.setattr(WorkflowDagBudgetReader, 'precheck',
        lambda *_args, **_kwargs: pytest.fail('precheck overtook waiting generation'))
    result = asyncio.run(coordinator(repository, Clock(104), dag_budget_precheck_enabled=True).tick(104))
    assert calls == ['right'] and result.failures == () and result.dag_budget_prechecks == ()


def test_writer_rechecks_graph_ready_after_original_snapshot_without_new_write(tmp_path, monkeypatch):
    graph = definition([step('parent'), step('child', ('parent',))])
    for item in graph['steps']:
        item['contract']['output_specs'] = []
        item['contract']['validator_refs'] = []
    repository, run, claim = prepared_store(tmp_path, graph=graph)
    with repository.transaction() as connection:
        connection.execute("UPDATE workflow_steps SET state='succeeded' WHERE workflow_id=? AND step_key='parent'",
            (run.workflow_id,))
    freeze(repository, claim, candidate_for(repository, run, key='child'))
    enable(repository)
    with repository.transaction() as connection:
        connection.execute("UPDATE workflow_steps SET state='pending' WHERE workflow_id=? AND step_key='parent'",
            (run.workflow_id,))
    before = inventory(repository.db_path)
    monkeypatch.setattr(WorkflowDagBudgetReader, 'precheck',
        lambda *_args, **_kwargs: pytest.fail('budget read before graph-ready recheck'))
    with pytest.raises(WorkflowRepositoryError, match='dag_budget_precheck_not_ready'):
        precheck(repository, claim, key='child')
    assert inventory(repository.db_path) == before


def test_real_composition_exposes_default_off_precheck_gate(tmp_path):
    from hub.bootstrap import create_app
    from hub.config import FleetConfig

    config = FleetConfig.from_root(tmp_path, platform_enabled=True, platform_workflows_enabled=True,
        serve_frontend=False, dev_operator=OWNER)
    fleet = create_app(config).extensions['fleet']
    assert fleet['repositories']['workflows'].dag_budget_precheck_enabled is False
    assert fleet['services']['workflow_coordinator'].dag_budget_precheck_enabled is False


def test_real_composition_explicit_budget_dependency_reaches_existing_tick(tmp_path, monkeypatch):
    from hub.bootstrap import create_app
    from hub.config import FleetConfig

    repository, run, _ = ready_store(tmp_path)
    enable(repository)
    available(repository, run.workflow_id)
    clock = Clock(104)
    config = FleetConfig.from_root(tmp_path, platform_enabled=True, platform_workflows_enabled=True,
        platform_workflow_dispatch_enabled=True, platform_db=repository.db_path,
        platform_artifact_root=tmp_path / 'artifacts', serve_frontend=False, dev_operator=OWNER)
    app = create_app(config, repositories={'workflows': repository, 'workflow_clock': clock,
        'workflow_dag_preparation_enabled': True, 'workflow_dag_budget_precheck_enabled': True})
    service = app.extensions['fleet']['services']['workflow_coordinator']
    assert service.dag_budget_precheck_enabled is repository.dag_budget_precheck_enabled is True
    trap_linear(repository, monkeypatch)
    result = asyncio.run(service.tick(clock()))
    assert result.failures == () and len(result.dag_budget_prechecks) == 1
    assert result.dag_budget_prechecks[0].decision.budget_available
    assert_no_execution(repository, run.workflow_id)


@pytest.mark.parametrize('requested,repository_gate', [(False, True), (True, False), (None, False), ('true', False)])
def test_real_composition_rejects_budget_gate_disagreement(tmp_path, requested, repository_gate):
    from hub.bootstrap import create_app
    from hub.config import FleetConfig

    repository, _, _ = prepared_store(tmp_path)
    repository.dag_budget_precheck_enabled = repository_gate
    config = FleetConfig.from_root(tmp_path, platform_enabled=True, platform_workflows_enabled=True,
        platform_db=repository.db_path, serve_frontend=False, dev_operator=OWNER)
    with pytest.raises(WorkflowRepositoryError):
        create_app(config, repositories={'workflows': repository, 'workflow_dag_preparation_enabled': True,
            'workflow_dag_budget_precheck_enabled': requested})
