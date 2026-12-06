"""Original bounded coordinator prepares DAG generations and stops at ready."""
from __future__ import annotations

import asyncio
import hashlib
import multiprocessing
import threading
from contextlib import contextmanager
from dataclasses import FrozenInstanceError, fields, replace

import pytest

from fleet_core.workflow.contract_types import CatalogRef
from hub.application.workflow_coordinator import (
    RegisteredDagPreparation,
    WorkflowCoordinator,
    WorkflowCoordinatorError,
)
from hub.domain.workflow_errors import WorkflowValidationError
from hub.infrastructure.workflow_dag_execution_reader import WorkflowDagExecutionReader
from hub.infrastructure.workflow_input_resolver import WorkflowArtifactInputResolver
from hub.infrastructure.workflow_repository import WorkflowRepositoryError
from hub.platform.artifacts import ArtifactStore
from tests.test_workflow_coordinator import Clock, make_setup
from tests.test_workflow_dag import definition, diamond, parse, prior, step
from tests.test_workflow_dag_execution_facts import facts as pure_facts
from tests.test_workflow_dag_preparation_receipts import make_dag_inputs
from tests.test_workflow_dag_preparation_repository import prepared_store
from tests.test_workflow_dag_projection import success
from tests.test_workflow_repository import OWNER, WORKSPACE


def registration(facts, key, *, target=None):
    declared = next(item for item in facts.definition.steps if item.step_key == key)
    return RegisteredDagPreparation(OWNER, WORKSPACE, facts.scope.definition_digest, key,
        CatalogRef('executor', 1), declared.contract.policy_ref, target)


def available(repository, workflow):
    with repository.transaction() as connection:
        connection.execute("UPDATE workflow_runs SET execution_state='succeeded' WHERE workflow_definition_version=1")
        connection.execute('UPDATE workflow_runs SET lease_owner=NULL,lease_expires_at=NULL WHERE workflow_id=?',
                           (workflow,))
    repository.init()


def coordinator(repository, clock, *, preparations=(), **kwargs):
    values = {'worker_id': 'dag-coordinator', 'clock': clock, 'dag_preparation_enabled': True,
              'dag_preparations': preparations,
              'input_resolver': WorkflowArtifactInputResolver(repository, ArtifactStore(repository.db_path.parent / 'artifacts'))}
    values.update(kwargs)
    return WorkflowCoordinator(repository, **values)


def trap_linear(repository, monkeypatch):
    def forbidden(*_args, **_kwargs):
        pytest.fail('DAG entered a linear execution or admission path')
    for method in ('admit_step', 'refresh_projection', 'expire_waiting', 'defer_admission',
                   'get_dispatch', 'ensure_stop', 'reconciliation_request'):
        monkeypatch.setattr(repository, method, forbidden)


def states(repository, workflow):
    return {item.step_key: item for item in WorkflowDagExecutionReader(repository).read(OWNER, workflow).steps}


def test_preparation_registration_is_frozen_and_has_no_execution_fields(tmp_path):
    repository, run, _ = prepared_store(tmp_path)
    facts = WorkflowDagExecutionReader(repository).read(OWNER, run.workflow_id)
    item = registration(facts, 'root')
    assert tuple(field.name for field in fields(item)) == (
        'owner_id', 'workspace_id', 'definition_digest', 'step_key', 'adapter_ref', 'policy_ref', 'input_target')
    with pytest.raises(FrozenInstanceError):
        item.input_target = 'node'


@pytest.mark.parametrize('field,value', [('owner_id', ''), ('workspace_id', 0), ('definition_digest', 'A' * 64),
    ('step_key', None), ('adapter_ref', ('executor', 1)), ('policy_ref', CatalogRef('safe', True)),
    ('input_target', ''), ('input_target', 1)])
def test_preparation_registration_rejects_malformed_values(tmp_path, field, value):
    repository, run, _ = prepared_store(tmp_path)
    facts = WorkflowDagExecutionReader(repository).read(OWNER, run.workflow_id)
    with pytest.raises(WorkflowValidationError):
        replace(registration(facts, 'root'), **{field: value})


@pytest.mark.parametrize('value', [None, 0, 1, 'true', (), {}])
def test_coordinator_preparation_gate_requires_exact_bool(tmp_path, value):
    repository, _, _ = prepared_store(tmp_path)
    with pytest.raises(WorkflowCoordinatorError, match='invalid_coordinator_configuration'):
        coordinator(repository, Clock(103), dag_preparation_enabled=value)


def test_original_tick_freezes_one_root_then_skips_ready_root(tmp_path, monkeypatch):
    repository, run, _ = prepared_store(tmp_path, graph=definition([step('left'), step('right')]))
    available(repository, run.workflow_id)
    facts = WorkflowDagExecutionReader(repository).read(OWNER, run.workflow_id)
    clock = Clock(103)
    service = coordinator(repository, clock, preparations=tuple(registration(facts, key) for key in ('left', 'right')),
                          dispatch_enabled=True, action_limit=1)
    trap_linear(repository, monkeypatch)
    first = asyncio.run(service.tick(clock()))
    assert (first.claimed, first.examined, first.action_budget_used, first.failures) == (1, 1, 1, ())
    assert {key: item.state for key, item in states(repository, run.workflow_id).items()} == {'left': 'ready', 'right': 'pending'}
    clock.now += 1
    assert asyncio.run(service.tick(clock())).failures == ()
    assert all(item.state == 'ready' for item in states(repository, run.workflow_id).values())
    with repository.transaction(write=False) as connection:
        for table in ('workflow_dispatches', 'workflow_budget_reservations', 'workflow_dag_root_reservations',
                      'capability_reservations', 'workflow_dag_writer_leases'):
            assert connection.execute(f'SELECT count(*) FROM {table}').fetchone()[0] == 0
    revision = repository.get(OWNER, run.workflow_id).revision
    clock.now += 1
    assert asyncio.run(service.tick(clock())).failures == ()
    assert repository.get(OWNER, run.workflow_id).revision == revision


def test_initial_preparation_holds_artifact_snapshot_through_writer(tmp_path, monkeypatch):
    import hub.infrastructure.workflow_input_resolver as resolver_module

    repository, run, _ = prepared_store(tmp_path)
    available(repository, run.workflow_id)
    facts = WorkflowDagExecutionReader(repository).read(OWNER, run.workflow_id)
    active = False
    writer_observed_barrier = []

    @contextmanager
    def snapshot(_root):
        nonlocal active
        assert not active
        active = True
        try:
            yield
        finally:
            active = False

    monkeypatch.setattr(resolver_module, 'artifact_snapshot_barrier', snapshot)
    original_freeze = repository.freeze_inputs

    def freeze_under_snapshot(*args, **kwargs):
        writer_observed_barrier.append(active)
        return original_freeze(*args, **kwargs)

    monkeypatch.setattr(repository, 'freeze_inputs', freeze_under_snapshot)
    service = coordinator(repository, Clock(103), preparations=(registration(facts, 'root'),))
    result = asyncio.run(service.tick(103))
    assert result.failures == ()
    assert writer_observed_barrier == [True]
    assert active is False
    assert states(repository, run.workflow_id)['root'].state == 'ready'


def test_dispatch_enabled_does_not_enable_dag_preparation(tmp_path, monkeypatch):
    repository, run, _ = prepared_store(tmp_path)
    available(repository, run.workflow_id)
    facts = WorkflowDagExecutionReader(repository).read(OWNER, run.workflow_id)
    service = coordinator(repository, Clock(103), preparations=(registration(facts, 'root'),),
                          dag_preparation_enabled=False, dispatch_enabled=True)
    trap_linear(repository, monkeypatch)
    assert asyncio.run(service.tick(103)).failures == ()
    assert states(repository, run.workflow_id)['root'].resolved_snapshot is None


def test_missing_registration_defers_once_and_expires_original_deadline(tmp_path, monkeypatch):
    repository, run, _ = prepared_store(tmp_path)
    available(repository, run.workflow_id)
    clock = Clock(103)
    service = coordinator(repository, clock)
    trap_linear(repository, monkeypatch)
    assert asyncio.run(service.tick(clock())).failures == ()
    row = states(repository, run.workflow_id)['root']
    assert row.reason_code == 'step_registration_missing' and row.resolved_snapshot is None
    revision, deadline = repository.get(OWNER, run.workflow_id).revision, row.wait_deadline
    clock.now += 1
    assert asyncio.run(service.tick(clock())).failures == ()
    assert repository.get(OWNER, run.workflow_id).revision == revision
    assert states(repository, run.workflow_id)['root'].wait_deadline == deadline
    clock.now = deadline
    assert asyncio.run(service.tick(clock())).failures == ()
    assert states(repository, run.workflow_id)['root'].reason_code == 'wait_deadline_exceeded'


def test_original_node_receipt_promotes_only_on_next_tick(tmp_path, monkeypatch):
    fixture = make_dag_inputs(tmp_path)
    repository, clock = fixture.workflows, fixture.clock
    available(repository, fixture.claim.workflow_id)
    facts = WorkflowDagExecutionReader(repository).read(OWNER, fixture.claim.workflow_id)
    service = coordinator(repository, clock, preparations=(registration(facts, 'root', target='node-a'),),
        input_resolver=WorkflowArtifactInputResolver(repository, fixture.artifacts),
        artifact_input_service=fixture.service, action_limit=1)
    trap_linear(repository, monkeypatch)
    first = asyncio.run(service.tick(clock()))
    assert first.failures == ()
    assert states(repository, fixture.claim.workflow_id)['root'].state == 'waiting_node'
    command = fixture.lease()
    with fixture.content(command) as (_request, chunks):
        assert b''.join(chunks)
    fixture.receipt(command)
    assert states(repository, fixture.claim.workflow_id)['root'].state == 'waiting_node'
    clock.now += 1
    assert asyncio.run(service.tick(clock())).failures == ()
    assert states(repository, fixture.claim.workflow_id)['root'].state == 'ready'
    assert fixture.count('platform_commands') == fixture.count('platform_command_outbox') == 1


@pytest.fixture
def received_prior_code(tmp_path):
    from tests.test_workflow_dag_prior_code_integration import make_prior_code_slice

    fixture = make_prior_code_slice(tmp_path)
    value = fixture.value
    assert asyncio.run(value.coordinator.tick(value.clock())).failures == ()
    assert value.step().state == 'waiting_node'
    assert value.node.poll_once(limit=1) == {'ok': True, 'commands': 1, 'receipts': 1}
    assert value.command()['status'] == 'succeeded'
    value.clock.now += 1
    return fixture


def test_publication_pre_read_crossing_wait_deadline_expires_instead_of_ready(received_prior_code, monkeypatch):
    fixture = received_prior_code
    value = fixture.value
    # Keep this claim alive so only the consumer's original wait timer expires.
    value.coordinator.lease_seconds = 300
    before = value.step()
    revision = value.workflows.get(OWNER, value.fixture.claim.workflow_id).revision
    command = value.command()
    prepare = value.coordinator.input_resolver.prepare_dag_materials
    reads = []

    async def delayed_publication_pre_read(*args, **kwargs):
        materials = await prepare(*args, **kwargs)
        assert len(materials) == 1 and materials[0].publication_artifact == fixture.publication
        reads.append(materials[0].raw)
        value.clock.now = before.wait_deadline
        return materials

    monkeypatch.setattr(value.coordinator.input_resolver, 'prepare_dag_materials', delayed_publication_pre_read)
    result = asyncio.run(value.coordinator.tick(value.clock()))

    assert reads == [fixture.raw]
    assert result.failures == ()
    after = value.step()
    assert (after.state, after.reason_code) == ('failed', 'wait_deadline_exceeded')
    assert (after.resolved_snapshot, after.resolved_digest, after.wait_deadline) == (
        before.resolved_snapshot, before.resolved_digest, before.wait_deadline)
    assert value.workflows.get(OWNER, value.fixture.claim.workflow_id).revision == revision + 1
    assert value.command() == command


def test_publication_pre_read_crossing_claim_lease_fails_without_becoming_ready(received_prior_code, monkeypatch):
    fixture = received_prior_code
    value = fixture.value
    # Expire this claim while the consumer's original wait timer is still live.
    value.coordinator.lease_seconds = 10
    before = value.step()
    revision = value.workflows.get(OWNER, value.fixture.claim.workflow_id).revision
    command = value.command()
    prepare = value.coordinator.input_resolver.prepare_dag_materials
    reads = []

    async def delayed_publication_pre_read(*args, **kwargs):
        materials = await prepare(*args, **kwargs)
        assert len(materials) == 1 and materials[0].publication_artifact == fixture.publication
        reads.append(materials[0].raw)
        with value.workflows.transaction(write=False) as connection:
            lease_until = connection.execute(
                'SELECT lease_expires_at FROM workflow_runs WHERE owner_id=? AND workflow_id=?',
                (OWNER, value.fixture.claim.workflow_id),
            ).fetchone()[0]
        assert value.clock() < lease_until < before.wait_deadline
        value.clock.now = lease_until
        return materials

    monkeypatch.setattr(value.coordinator.input_resolver, 'prepare_dag_materials', delayed_publication_pre_read)
    result = asyncio.run(value.coordinator.tick(value.clock()))

    assert reads == [fixture.raw]
    assert tuple(error.code for error in result.failures) == ('lease_mismatch',)
    assert value.step() == before
    assert value.workflows.get(OWNER, value.fixture.claim.workflow_id).revision == revision
    assert value.command() == command


def test_unready_original_receive_does_not_replay_or_renew_grants(tmp_path):
    fixture = make_dag_inputs(tmp_path)
    repository, clock = fixture.workflows, fixture.clock
    available(repository, fixture.claim.workflow_id)
    facts = WorkflowDagExecutionReader(repository).read(OWNER, fixture.claim.workflow_id)
    service = coordinator(repository, clock, preparations=(registration(facts, 'root', target='node-a'),),
        input_resolver=WorkflowArtifactInputResolver(repository, fixture.artifacts), artifact_input_service=fixture.service)
    assert asyncio.run(service.tick(clock())).failures == ()
    before = fixture.command_row()
    revision = repository.get(OWNER, fixture.claim.workflow_id).revision
    clock.now += 1
    assert asyncio.run(service.tick(clock())).failures == ()
    assert fixture.command_row() == before
    assert repository.get(OWNER, fixture.claim.workflow_id).revision == revision


def test_resolver_dag_authorizes_scoped_fixed_artifact_without_publication_bytes(tmp_path, monkeypatch):
    fixture = make_dag_inputs(tmp_path)
    facts = WorkflowDagExecutionReader(fixture.workflows).read(OWNER, fixture.claim.workflow_id)
    monkeypatch.setattr(fixture.artifacts, 'read', lambda *_a, **_kw: pytest.fail('unexpected artifact bytes'))
    value = asyncio.run(WorkflowArtifactInputResolver(fixture.workflows, fixture.artifacts).resolve_dag(
        facts, 'root', CatalogRef('executor', 1)))
    assert value == fixture.candidate.resolution
    assert states(fixture.workflows, fixture.claim.workflow_id)['root'].resolved_snapshot is None


def test_resolver_dag_refuses_foreign_metadata(tmp_path, monkeypatch):
    fixture = make_dag_inputs(tmp_path)
    facts = WorkflowDagExecutionReader(fixture.workflows).read(OWNER, fixture.claim.workflow_id)
    original = fixture.artifacts.get
    monkeypatch.setattr(fixture.artifacts, 'get', lambda *args: original(*args) | {'owner_id': 'foreign'})
    with pytest.raises(WorkflowRepositoryError, match='reference_forbidden'):
        asyncio.run(WorkflowArtifactInputResolver(fixture.workflows, fixture.artifacts).resolve_dag(
            facts, 'root', CatalogRef('executor', 1)))


def test_original_tick_resolves_exact_artifact_outputs_and_freezes_all_ancestors(tmp_path, monkeypatch):
    data = diamond()
    data['steps'][-1]['contract']['input_refs'] = [prior('code'), prior('review-a', ref_key='review')]
    repository, run, _ = prepared_store(tmp_path, graph=data)
    artifacts = ArtifactStore(tmp_path / 'artifacts')
    source = tmp_path / 'ancestor.txt'
    source.write_text('exact ancestor artifact', encoding='utf-8')
    manifest = artifacts.put_file(OWNER, WORKSPACE, source)
    facts = WorkflowDagExecutionReader(repository).read(OWNER, run.workflow_id)
    with repository.transaction() as connection:
        for declared in facts.definition.steps:
            if declared.step_key == 'join':
                continue
            connection.execute("UPDATE workflow_steps SET state='succeeded',subject_digest=? "
                'WHERE workflow_id=? AND step_key=?', ('a' * 64, run.workflow_id, declared.step_key))
            for output in declared.contract.output_specs:
                connection.execute('INSERT INTO workflow_artifact_refs VALUES(?,?,?,?,?,?,?,?,?)',
                    (OWNER, WORKSPACE, run.workflow_id, declared.step_key, 1, 'output:' + output.output_key,
                     manifest['artifact_id'], manifest['sha256'], manifest['size']))
            for index, validator in enumerate(declared.contract.validator_refs):
                connection.execute('INSERT INTO workflow_evidence VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (OWNER, WORKSPACE, run.workflow_id, declared.step_key, 1, f'proof-{declared.step_key}-{index}',
                     f'{validator.id}@{validator.revision}', 'a' * 64, 'fixture', 'passed',
                     manifest['artifact_id'], manifest['sha256'], manifest['size'], 'd' * 64, 1, 102))
    available(repository, run.workflow_id)
    facts = WorkflowDagExecutionReader(repository).read(OWNER, run.workflow_id)
    calls = []
    original_get = artifacts.get

    def scoped_metadata(owner, workspace, artifact):
        calls.append((owner, workspace, artifact))
        return original_get(owner, workspace, artifact)

    monkeypatch.setattr(artifacts, 'get', scoped_metadata)
    monkeypatch.setattr(artifacts, 'read', lambda *_args: pytest.fail('preparation read artifact bytes'))
    trap_linear(repository, monkeypatch)
    service = coordinator(repository, Clock(103), preparations=(registration(facts, 'join'),),
        input_resolver=WorkflowArtifactInputResolver(repository, artifacts), action_limit=1)
    result = asyncio.run(service.tick(103))
    assert (result.claimed, result.examined, result.action_budget_used, result.failures) == (1, 1, 1, ())
    assert states(repository, run.workflow_id)['join'].state == 'ready'
    assert calls == [(OWNER, WORKSPACE, manifest['artifact_id'])] * 2
    with repository.transaction(write=False) as connection:
        assert tuple(tuple(row) for row in connection.execute('SELECT producer_step,producer_generation FROM '
            'workflow_dag_edges WHERE workflow_id=? ORDER BY producer_step', (run.workflow_id,))) == (
                ('code', 1), ('review-a', 1), ('review-b', 1))
        assert tuple(tuple(row) for row in connection.execute('SELECT output_key,artifact_id,sha256,size FROM '
            "workflow_artifact_refs WHERE workflow_id=? AND step_key='join' ORDER BY output_key",
            (run.workflow_id,))) == tuple(('input:' + key, manifest['artifact_id'], manifest['sha256'], manifest['size'])
                                         for key in ('review', 'source'))


def test_resolver_skips_unconsumed_code_envelopes_and_rejects_consumed_before_io(tmp_path, monkeypatch):
    from hub.domain.workflow_dag_execution_facts import DagCodePublicationOutputFact

    data = definition([step('code'), step('join', ('code',))])
    data['steps'][0]['contract']['output_specs'] = [{'output_key': 'source', 'kind': 'code_revision',
        'required': True, 'result_schema': {'type': 'object'}}]
    graph = parse(data)
    facts = pure_facts(graph, {'code': success(graph, 'code')})
    original = facts.outputs[0]
    facts = replace(facts, outputs=(DagCodePublicationOutputFact('code', 1, 'source', 'succeeded', original.artifact),))
    repository, _, _ = prepared_store(tmp_path)
    artifacts = ArtifactStore(tmp_path / 'never-used')
    monkeypatch.setattr(artifacts, 'get', lambda *_args: pytest.fail('unused publication metadata was read'))
    monkeypatch.setattr(artifacts, 'read', lambda *_args: pytest.fail('publication bytes were read'))
    resolver = WorkflowArtifactInputResolver(repository, artifacts)
    resolution = asyncio.run(resolver.resolve_dag(facts, 'join', CatalogRef('executor', 1)))
    assert resolution.producer_pins == ()
    data['steps'][1]['contract']['input_refs'] = [prior('code')]
    graph = parse(data)
    digest = hashlib.sha256(graph.snapshot).hexdigest()
    consumed = replace(facts, definition=graph, scope=replace(facts.scope, definition_digest=digest),
        workflow=replace(facts.workflow, definition_snapshot=graph.snapshot, definition_digest=digest),
        steps=facts.steps[:-1] + (replace(facts.steps[-1], contract_snapshot=graph.steps[-1].contract.snapshot),))
    with pytest.raises(WorkflowRepositoryError, match='dag_code_output_preparation_unsupported'):
        asyncio.run(resolver.resolve_dag(consumed, 'join', CatalogRef('executor', 1)))


@pytest.mark.parametrize('kind', ['context', 'code_revision'])
def test_resolver_preserves_direct_source_bundle_and_refuses_live_context(tmp_path, kind):
    from tests.test_workflow_dag_preparation_contract import _direct_root

    data = step('root')
    if kind == 'context':
        data['contract']['context_refs'] = [{'ref_key': 'memory', 'kind': 'memory', 'ref_id': 'fixed', 'revision': 1}]
    else:
        data['contract']['input_refs'] = [{'ref_key': 'source', 'kind': kind, 'repository_id': 'repo',
            'base_commit': 'a' * 40, 'head_commit': 'b' * 40, 'tree_id': 'c' * 40,
            'source_bundle': {'artifact_id': 'bundle', 'sha256': 'd' * 64, 'size': 10}}]
    _frozen, facts, candidate = _direct_root(data)
    repository, _, _ = prepared_store(tmp_path)
    calls = []

    class ScopedArtifacts:
        def get(self, owner, workspace, artifact):
            calls.append((owner, workspace, artifact))
            return {'owner_id': owner, 'workspace_id': workspace, 'artifact_id': artifact, 'sha256': 'd' * 64, 'size': 10}

    resolver = WorkflowArtifactInputResolver(repository, ScopedArtifacts())
    if kind == 'context':
        with pytest.raises(WorkflowRepositoryError, match='context_resolution_required'):
            asyncio.run(resolver.resolve_dag(facts, 'root', CatalogRef('executor', 1)))
        assert calls == []
    else:
        result = asyncio.run(resolver.resolve_dag(facts, 'root', CatalogRef('executor', 1)))
        assert result == candidate.resolution
        assert calls == [('owner', 'workspace', 'bundle')]


@pytest.mark.parametrize('gate', ['cancel', 'pause', 'drain', 'frozen'])
def test_dag_mutable_gate_never_writes_preparation(tmp_path, monkeypatch, gate):
    repository, run, claim = prepared_store(tmp_path)
    facts = WorkflowDagExecutionReader(repository).read(OWNER, run.workflow_id)
    if gate in {'cancel', 'pause'}:
        facts = replace(facts, workflow=replace(facts.workflow, **{gate + '_requested': True}))
    else:
        facts = replace(facts, admission_mode=gate)
    before = repository.get(OWNER, run.workflow_id)
    trap_linear(repository, monkeypatch)
    service = coordinator(repository, Clock(103), preparations=(registration(facts, 'root'),))
    asyncio.run(service._advance(claim, facts))
    assert repository.get(OWNER, run.workflow_id) == before
    assert states(repository, run.workflow_id)['root'].resolved_snapshot is None


def test_cancel_during_outside_writer_resolution_releases_original_claim(tmp_path):
    repository, run, _ = prepared_store(tmp_path)
    available(repository, run.workflow_id)
    facts = WorkflowDagExecutionReader(repository).read(OWNER, run.workflow_id)
    entered = asyncio.Event()

    class PausedResolver:
        async def resolve_dag(self, *_args):
            entered.set()
            await asyncio.Future()

    service = coordinator(repository, Clock(103), preparations=(registration(facts, 'root'),),
                          input_resolver=PausedResolver())

    async def cancel():
        task = asyncio.create_task(service.tick(103))
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancel())
    assert states(repository, run.workflow_id)['root'].resolved_snapshot is None
    with repository.transaction(write=False) as connection:
        assert connection.execute('SELECT lease_owner FROM workflow_runs WHERE workflow_id=?', (run.workflow_id,)).fetchone()[0] is None


def test_resolver_failure_is_bounded_and_releases_claim(tmp_path):
    repository, run, _ = prepared_store(tmp_path)
    available(repository, run.workflow_id)
    facts = WorkflowDagExecutionReader(repository).read(OWNER, run.workflow_id)

    class FailingResolver:
        async def resolve_dag(self, *_args):
            raise WorkflowRepositoryError('dag_code_output_preparation_unsupported')

    service = coordinator(repository, Clock(103), preparations=(registration(facts, 'root'),),
                          input_resolver=FailingResolver())
    result = asyncio.run(service.tick(103))
    assert tuple(error.code for error in result.failures) == ('dag_code_output_preparation_unsupported',)
    assert states(repository, run.workflow_id)['root'].state == 'pending'
    assert repository.get(OWNER, run.workflow_id).revision == run.revision
    with repository.transaction(write=False) as connection:
        assert connection.execute('SELECT lease_owner FROM workflow_runs WHERE workflow_id=?', (run.workflow_id,)).fetchone()[0] is None


def test_snapshot_failure_releases_already_claimed_workflows(tmp_path, monkeypatch):
    repository, run, _ = prepared_store(tmp_path)
    available(repository, run.workflow_id)

    def fail(*_args, **_kwargs):
        raise WorkflowRepositoryError('dag_execution_facts_invalid')

    monkeypatch.setattr(repository, 'coordinator_snapshots', fail)
    with pytest.raises(WorkflowCoordinatorError, match='dag_execution_facts_invalid'):
        asyncio.run(coordinator(repository, Clock(103)).tick(103))
    with repository.transaction(write=False) as connection:
        assert connection.execute('SELECT lease_owner FROM workflow_runs WHERE workflow_id=?', (run.workflow_id,)).fetchone()[0] is None


def test_cancel_joins_freeze_worker_before_finally_releases_original_claim(tmp_path, monkeypatch):
    repository, run, _ = prepared_store(tmp_path)
    available(repository, run.workflow_id)
    facts = WorkflowDagExecutionReader(repository).read(OWNER, run.workflow_id)
    entered, finish = threading.Event(), threading.Event()
    original = repository.freeze_inputs

    def blocked(*args, **kwargs):
        entered.set()
        if not finish.wait(5):
            raise AssertionError('freeze worker was not joined')
        return original(*args, **kwargs)

    monkeypatch.setattr(repository, 'freeze_inputs', blocked)
    service = coordinator(repository, Clock(103), preparations=(registration(facts, 'root'),))

    async def cancel():
        task = asyncio.create_task(service.tick(103))
        assert await asyncio.to_thread(entered.wait, 5)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        with repository.transaction(write=False) as connection:
            assert connection.execute('SELECT lease_owner FROM workflow_runs WHERE workflow_id=?',
                                      (run.workflow_id,)).fetchone()[0] == 'dag-coordinator'
        finish.set()
        with pytest.raises(asyncio.CancelledError):
            await task

    try:
        asyncio.run(cancel())
    finally:
        finish.set()
    assert states(repository, run.workflow_id)['root'].state == 'ready'
    with repository.transaction(write=False) as connection:
        assert connection.execute('SELECT lease_owner FROM workflow_runs WHERE workflow_id=?', (run.workflow_id,)).fetchone()[0] is None


def test_two_thread_coordinators_have_one_original_preparation_winner(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    repository, run, _ = prepared_store(tmp_path)
    available(repository, run.workflow_id)
    facts = WorkflowDagExecutionReader(repository).read(OWNER, run.workflow_id)
    preparations = (registration(facts, 'root'),)
    barrier = threading.Barrier(2)

    def tick(worker):
        service = coordinator(repository, Clock(103), preparations=preparations, worker_id=worker)
        barrier.wait(timeout=5)
        return asyncio.run(service.tick(103))

    with ThreadPoolExecutor(max_workers=2) as workers:
        first, second = tuple(workers.map(tick, ('first-coordinator', 'second-coordinator')))
    assert first.failures == second.failures == ()
    assert first.claimed + second.claimed == 1
    assert repository.get(OWNER, run.workflow_id).revision == run.revision + 1
    with repository.transaction(write=False) as connection:
        assert connection.execute("SELECT count(*) FROM workflow_events WHERE workflow_id=? AND kind='step.ready'",
                                  (run.workflow_id,)).fetchone()[0] == 1


@pytest.mark.parametrize('schema', ['v1', 'v2'])
def test_cancel_during_claim_joins_claim_worker_and_releases_issued_claim(tmp_path, monkeypatch, schema):
    if schema == 'v1':
        setup = make_setup(tmp_path)
        repository, workflow_id, clock = setup.repository, 'workflow-a', setup.clock
        enabled = False
    else:
        repository, run, _claim = prepared_store(tmp_path)
        available(repository, run.workflow_id)
        workflow_id, clock, enabled = run.workflow_id, Clock(103), True
    issued, finish = threading.Event(), threading.Event()
    original = repository.claim_fair_due

    def blocked(**kwargs):
        result = original(**kwargs)
        issued.set()
        if not finish.wait(5):
            raise AssertionError('claim worker was not joined')
        return result

    monkeypatch.setattr(repository, 'claim_fair_due', blocked)
    service = coordinator(repository, clock, dag_preparation_enabled=enabled)

    async def cancel():
        task = asyncio.create_task(service.tick(clock()))
        assert await asyncio.to_thread(issued.wait, 5)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        with repository.transaction(write=False) as connection:
            assert connection.execute('SELECT lease_owner FROM workflow_runs WHERE workflow_id=?',
                                      (workflow_id,)).fetchone()[0] == service.worker_id
        finish.set()
        with pytest.raises(asyncio.CancelledError):
            await task

    try:
        asyncio.run(cancel())
    finally:
        finish.set()
    with repository.transaction(write=False) as connection:
        assert connection.execute('SELECT lease_owner FROM workflow_runs WHERE workflow_id=?',
                                  (workflow_id,)).fetchone()[0] is None


def _dag_process_tick(path, preparation, barrier, queue, node_inputs=None):
    from hub.infrastructure.workflow_repository import WorkflowRepository

    repository = WorkflowRepository(path, dag_preparation_enabled=True)
    options = {}
    clock = Clock(103)
    if node_inputs is not None:
        from hub.application.artifact_input_service import ArtifactInputService
        from hub.infrastructure.artifact_input_repository import ArtifactInputRepository
        from hub.infrastructure.command_repository import CommandRepository

        root, signing_key, public_key, targets = node_inputs
        artifacts = ArtifactStore(root)
        receives = ArtifactInputRepository(repository, CommandRepository(path, clock=clock),
            signing_key=signing_key, public_key=public_key)
        options = {'artifact_input_service': ArtifactInputService(receives, artifacts, targets=targets, clock=clock),
                   'input_resolver': WorkflowArtifactInputResolver(repository, artifacts)}
    service = coordinator(repository, clock, preparations=(preparation,),
        worker_id='process-' + str(multiprocessing.current_process().pid), **options)
    barrier.wait(timeout=10)
    summary = asyncio.run(service.tick(103))
    queue.put((summary.claimed, summary.examined, tuple(error.code for error in summary.failures)))


@pytest.mark.parametrize('node', [False, True])
def test_two_real_process_coordinators_have_one_original_preparation_winner(tmp_path, node):
    if node:
        fixture = make_dag_inputs(tmp_path)
        repository = fixture.workflows
        run = repository.get(OWNER, fixture.claim.workflow_id)
        node_inputs = (str(fixture.artifacts.root), fixture.repository.signing_key, fixture.public_key,
                       tuple(fixture.service.targets.values()))
    else:
        repository, run, _ = prepared_store(tmp_path)
        node_inputs = None
    available(repository, run.workflow_id)
    facts = WorkflowDagExecutionReader(repository).read(OWNER, run.workflow_id)
    preparation = registration(facts, 'root', target='node-a' if node else None)
    context = multiprocessing.get_context('spawn')
    barrier, queue = context.Barrier(2), context.Queue()
    processes = [context.Process(target=_dag_process_tick,
        args=(str(repository.db_path), preparation, barrier, queue, node_inputs))
                 for _ in range(2)]
    try:
        for process in processes:
            process.start()
        outcomes = sorted(queue.get(timeout=20) for _ in processes)
        for process in processes:
            process.join(timeout=20)
            assert process.exitcode == 0
    finally:
        for process in processes:
            if process.is_alive():
                process.terminate()
                process.join(timeout=5)
    assert outcomes == [(0, 0, ()), (1, 1, ())]
    assert repository.get(OWNER, run.workflow_id).revision == run.revision + 1
    with repository.transaction(write=False) as connection:
        assert connection.execute('SELECT count(*) FROM workflow_events WHERE workflow_id=? AND kind=?',
            (run.workflow_id, 'step.inputs_receiving' if node else 'step.ready')).fetchone()[0] == 1
    if node:
        assert fixture.count('platform_commands') == fixture.count('platform_command_outbox') == 1
        command = fixture.lease()
        with fixture.content(command) as (_request, chunks):
            assert b''.join(chunks)


def test_composition_default_gates_are_both_closed(tmp_path):
    from hub.bootstrap import create_app
    from hub.config import FleetConfig

    config = FleetConfig.from_root(tmp_path, platform_enabled=True, platform_workflows_enabled=True,
        serve_frontend=False, dev_operator=OWNER)
    app = create_app(config)
    fleet = app.extensions['fleet']
    assert fleet['repositories']['workflows'].dag_preparation_enabled is False
    assert fleet['services']['workflow_coordinator'].dag_preparation_enabled is False
    assert fleet['services']['workflow_coordinator'].dag_preparations == {}


def test_composition_explicit_preparation_dependency_reaches_ready_without_execution(tmp_path, monkeypatch):
    from hub.bootstrap import create_app
    from hub.config import FleetConfig

    repository, run, _ = prepared_store(tmp_path)
    available(repository, run.workflow_id)
    facts = WorkflowDagExecutionReader(repository).read(OWNER, run.workflow_id)
    preparation = registration(facts, 'root')
    clock = Clock(103)
    config = FleetConfig.from_root(tmp_path, platform_enabled=True, platform_workflows_enabled=True,
        platform_workflow_dispatch_enabled=True, platform_db=repository.db_path,
        platform_artifact_root=tmp_path / 'artifacts', serve_frontend=False, dev_operator=OWNER)
    app = create_app(config, repositories={'workflows': repository, 'workflow_clock': clock,
        'workflow_dag_preparation_enabled': True, 'workflow_dag_preparations': (preparation,)})
    service = app.extensions['fleet']['services']['workflow_coordinator']
    assert service.dag_preparation_enabled is repository.dag_preparation_enabled is True
    assert tuple(service.dag_preparations.values()) == (preparation,)
    assert service.registrations == service.dispatchers == {}
    assert service.capability_admission is service.artifact_input_service is None
    trap_linear(repository, monkeypatch)
    result = asyncio.run(service.tick(clock()))
    assert (result.claimed, result.examined, result.failures) == (1, 1, ())
    assert states(repository, run.workflow_id)['root'].state == 'ready'
    with repository.transaction(write=False) as connection:
        for table in ('workflow_dispatches', 'workflow_budget_reservations', 'workflow_dag_root_reservations',
                      'capability_reservations', 'workflow_dag_writer_leases', 'platform_commands'):
            assert connection.execute(f'SELECT count(*) FROM {table}').fetchone()[0] == 0


@pytest.mark.parametrize('requested,repository_gate', [(False, True), (True, False), (None, False), ('true', False)])
def test_composition_rejects_gate_disagreement_before_start(tmp_path, requested, repository_gate):
    from hub.bootstrap import create_app
    from hub.config import FleetConfig

    repository, _, _ = prepared_store(tmp_path, enabled=repository_gate)
    config = FleetConfig.from_root(tmp_path, platform_enabled=True, platform_workflows_enabled=True,
        platform_db=repository.db_path, serve_frontend=False, dev_operator=OWNER)
    with pytest.raises(WorkflowRepositoryError, match='dag_preparation_(configuration_conflict|configuration)'):
        create_app(config, repositories={'workflows': repository, 'workflow_dag_preparation_enabled': requested})
