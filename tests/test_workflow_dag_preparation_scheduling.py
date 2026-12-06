"""Preparation uses the original fair queue with indexed schema candidates."""
from contextlib import contextmanager
from dataclasses import replace

import pytest

from hub.domain.workflow_dag_execution_facts import DagExecutionFacts
from hub.domain.workflow_records import WorkflowSnapshot
from hub.infrastructure.workflow_repository import (
    WorkflowRepository,
    WorkflowRepositoryError,
)
from tests.test_workflow_dag import definition, parse, step
from tests.test_workflow_dag_migration import declarations, inventory
from tests.test_workflow_dag_preparation_repository import (
    candidate_for,
    freeze,
    prepared_store,
)
from tests.test_workflow_repository import OWNER, WORKSPACE, registered


def mixed(tmp_path, *, enabled=True):
    repository, run, _ = prepared_store(tmp_path, enabled=enabled)
    with repository.transaction() as connection:
        connection.execute('UPDATE workflow_runs SET lease_owner=NULL,lease_expires_at=NULL')
    return repository, run


def test_gate_on_claims_original_versions_with_complete_typed_snapshots(tmp_path):
    repository, run = mixed(tmp_path)
    claims = repository.claim_fair_due(worker_id='mixed', now=103, limit=2)
    assert {item.workflow_id for item in claims} == {'workflow-a', run.workflow_id}
    snapshots = repository.coordinator_snapshots(claims, now=103)
    assert tuple(item.workflow.workflow_id for item in snapshots) == tuple(item.workflow_id for item in claims)
    assert {type(item) for item in snapshots} == {WorkflowSnapshot, DagExecutionFacts}
    assert repository.release_claims(claims, now=103, next_poll_at=104) == (True, True)


def test_gate_off_never_discovers_dag_and_existing_linear_snapshot_api_stays_closed(tmp_path):
    repository, run = mixed(tmp_path, enabled=False)
    claims = repository.claim_fair_due(worker_id='linear', now=103, limit=4)
    assert tuple(item.workflow_id for item in claims) == ('workflow-a',)
    assert len(repository.snapshots(claims, now=103)) == 1
    with repository.transaction(write=False) as connection:
        assert connection.execute('SELECT lease_owner FROM workflow_runs WHERE workflow_id=?', (run.workflow_id,)).fetchone()[0] is None


def test_claim_due_merges_indexed_versions_by_original_due_identity(tmp_path):
    repository, _run = mixed(tmp_path)
    for index in range(3):
        repository.create_dag(OWNER, WORKSPACE, f'dag-{index}', client_token=f'dag-{index}',
            definition=parse(definition([step('root')])), now=101)
    claims = repository.claim_due(OWNER, worker_id='due', now=103, limit=3)
    assert tuple(item.workflow_id for item in claims) == ('workflow-a', 'dag-0', 'dag-1')
    assert repository.release_claims(claims, now=103, next_poll_at=104) == (True, True, True)


def test_init_refreshes_preexisting_dag_only_owner_without_a_new_queue(tmp_path):
    repository, run = mixed(tmp_path, enabled=False)
    with repository.transaction() as connection:
        connection.execute("UPDATE workflow_runs SET execution_state='succeeded' WHERE workflow_definition_version=1")
        repository._refresh_owner_queue(connection, OWNER)
    assert repository.claim_fair_due(worker_id='off', now=103) == ()
    opened = WorkflowRepository(repository.db_path, dag_preparation_enabled=True)
    opened.init()
    claims = opened.claim_fair_due(worker_id='on', now=103)
    assert tuple(item.workflow_id for item in claims) == (run.workflow_id,)
    assert len(opened.coordinator_snapshots(claims, now=103)[0].steps) == 1


@pytest.mark.parametrize('field,value', [('worker_id', 'other'), ('epoch', 99), ('workspace_id', 'other')])
def test_discriminated_snapshot_rejects_a_stale_or_foreign_claim(tmp_path, field, value):
    repository, _ = mixed(tmp_path)
    claims = repository.claim_fair_due(worker_id='owner', now=103, limit=2)
    invalid = tuple(replace(item, **{field: value}) for item in claims)
    with pytest.raises(WorkflowRepositoryError, match='lease_mismatch'):
        repository.coordinator_snapshots(invalid, now=103)
    assert repository.release_claims(invalid, now=103, next_poll_at=104) == (False, False)


def test_equal_time_mixed_schema_uses_workflow_id_and_fair_owner_sequence(tmp_path):
    repository, run = mixed(tmp_path)
    other = 'other@example.test'
    repository.create_or_get(other, WORKSPACE, 'other-linear', client_token='other-linear',
                             definition=registered(), now=102)
    with repository.transaction() as connection:
        connection.execute('UPDATE workflow_runs SET next_poll_at=102')
        repository._refresh_owner_queue(connection, OWNER)
        repository._refresh_owner_queue(connection, other)
    claims = repository.claim_fair_due(worker_id='fair', now=103, limit=3)
    assert len(claims) == 3
    assert {item.owner_id for item in claims[:2]} == {OWNER, other}
    assert tuple(item.workflow_id for item in claims if item.owner_id == OWNER) == (run.workflow_id, 'workflow-a')


def test_schema2_snapshot_keeps_all_exactly_32_steps(tmp_path):
    graph = definition([step(f'step-{index:02d}') for index in range(32)])
    repository, run, _ = prepared_store(tmp_path, graph=graph)
    with repository.transaction() as connection:
        connection.execute('UPDATE workflow_runs SET lease_owner=NULL,lease_expires_at=NULL WHERE workflow_id=?',
                           (run.workflow_id,))
        connection.execute("UPDATE workflow_runs SET execution_state='succeeded' WHERE workflow_id='workflow-a'")
        repository._refresh_owner_queue(connection, OWNER)
    claim = repository.claim_fair_due(worker_id='snapshot-worker', now=103, limit=1)[0]
    facts = repository.coordinator_snapshots((claim,), now=103)[0]
    assert type(facts) is DagExecutionFacts
    assert len(facts.steps) == 32
    assert tuple(item.step_key for item in facts.steps) == tuple(f'step-{index:02d}' for index in range(32))
    assert repository.release_claim(claim, now=103, next_poll_at=104)


def test_newer_epoch_makes_old_release_zero_change(tmp_path):
    repository, run = mixed(tmp_path)
    with repository.transaction() as connection:
        connection.execute("UPDATE workflow_runs SET execution_state='succeeded' WHERE workflow_id='workflow-a'")
        repository._refresh_owner_queue(connection, OWNER)
    old_claim, = repository.claim_fair_due(worker_id='old', now=103, limit=1, lease_seconds=1)
    new_claim, = repository.claim_fair_due(worker_id='new', now=105, limit=1)
    assert old_claim.workflow_id == new_claim.workflow_id == run.workflow_id
    assert new_claim.epoch > old_claim.epoch
    before = inventory(repository.db_path), declarations(repository.db_path)
    assert repository.release_claim(old_claim, now=105, next_poll_at=106) is False
    assert (inventory(repository.db_path), declarations(repository.db_path)) == before
    assert type(repository.coordinator_snapshots((new_claim,), now=105)[0]) is DagExecutionFacts


def test_gate_off_repository_releases_issued_schema2_claim_without_touching_pins(tmp_path):
    enabled, run, original = prepared_store(tmp_path)
    freeze(enabled, original, candidate_for(enabled, run))
    with enabled.transaction(write=False) as connection:
        assert connection.execute('SELECT resolved_digest FROM workflow_steps WHERE workflow_id=?',
                                  (run.workflow_id,)).fetchone()[0] is not None
    assert enabled.release_claim(original, now=103, next_poll_at=104)
    claims = enabled.claim_fair_due(worker_id='enabled', now=104, limit=2)
    claim, = (item for item in claims if item.workflow_id == run.workflow_id)
    before = inventory(enabled.db_path)
    disabled = WorkflowRepository(enabled.db_path, dag_preparation_enabled=False)
    assert disabled.release_claim(claim, now=104, next_poll_at=105) is True
    after = inventory(disabled.db_path)
    for table in before.keys() - {'workflow_runs', 'workflow_coordinator_owners'}:
        assert after[table] == before[table]
    with disabled.transaction(write=False) as connection:
        assert tuple(connection.execute('SELECT lease_owner,lease_expires_at,next_poll_at FROM workflow_runs '
            'WHERE workflow_id=?', (run.workflow_id,)).fetchone()) == (None, None, 105)


@pytest.mark.parametrize('value', [None, 0, 1, 'true', [], {}])
@pytest.mark.parametrize('operation', ['claim_due', 'claim_fair_due', 'coordinator_snapshots', 'init'])
def test_runtime_gate_mutation_is_strictly_rejected(tmp_path, value, operation):
    repository, _ = mixed(tmp_path)
    claims = repository.claim_fair_due(worker_id='before-mutation', now=103, limit=2)
    assert repository.release_claims(claims, now=103, next_poll_at=104) == (True, True)
    repository.dag_preparation_enabled = value
    before = inventory(repository.db_path), declarations(repository.db_path)
    with pytest.raises(WorkflowRepositoryError, match='invalid_dag_preparation_gate'):
        if operation == 'claim_due':
            repository.claim_due(OWNER, worker_id='mutated', now=104, limit=1)
        elif operation == 'claim_fair_due':
            repository.claim_fair_due(worker_id='mutated', now=104, limit=1)
        elif operation == 'coordinator_snapshots':
            repository.coordinator_snapshots(claims, now=104)
        else:
            repository.init()
    assert (inventory(repository.db_path), declarations(repository.db_path)) == before


@pytest.mark.parametrize('isolation', ['routing-only', 'routing-and-isolation'])
@pytest.mark.parametrize('operation', ['claim_due', 'claim_fair_due', 'coordinator_snapshots', 'init'])
def test_gate_on_rejects_reader18_and_reader19(tmp_path, isolation, operation):
    from tests.test_workflow_dag_routing import routed

    repository, artifacts, _ = routed(tmp_path)
    if isolation == 'routing-and-isolation':
        repository.migrate_workflow_isolation(enabled=True, artifact_root=artifacts,
            backup_root=tmp_path / 'before-isolation')
    claims = repository.claim_due(OWNER, worker_id='before-enable', now=103, limit=1)
    opened = WorkflowRepository(repository.db_path, dag_creation_enabled=True, dag_preparation_enabled=True)
    before = inventory(repository.db_path), declarations(repository.db_path)
    with pytest.raises(WorkflowRepositoryError, match='workflow_preparation_required'):
        if operation == 'claim_due':
            opened.claim_due(OWNER, worker_id='reader', now=103, limit=1)
        elif operation == 'claim_fair_due':
            opened.claim_fair_due(worker_id='reader', now=103, limit=1)
        elif operation == 'coordinator_snapshots':
            opened.coordinator_snapshots(claims, now=103)
        else:
            opened.init()
    assert (inventory(repository.db_path), declarations(repository.db_path)) == before


def test_mixed_schema_fairness_rotates_original_owner_sequence_once_per_claim(tmp_path):
    repository, run = mixed(tmp_path)
    others = ('other@example.test',)
    for owner in others:
        repository.create_or_get(owner, WORKSPACE, owner + '-linear', client_token='linear',
                                 definition=registered(), now=102)
        repository.create_dag(owner, WORKSPACE, owner + '-dag', client_token='dag',
                              definition=parse(definition([step('root')])), now=102)
    with repository.transaction() as connection:
        connection.execute('UPDATE workflow_runs SET next_poll_at=102')
        for owner in (OWNER, *others):
            repository._refresh_owner_queue(connection, owner)
        assert tuple(row[0] for row in connection.execute(
            'SELECT DISTINCT service_sequence FROM workflow_coordinator_owners')) == (0,)
    ordered = tuple(sorted((OWNER, *others)))
    claims = repository.claim_fair_due(worker_id='owner-rotation', now=103, limit=4)
    assert tuple(claim.owner_id for claim in claims) == ordered + ordered
    assert len({claim.workflow_id for claim in claims}) == 4
    for owner in ordered:
        owned = tuple(item for item in claims if item.owner_id == owner)
        assert len(owned) == 2
        expected = (run.workflow_id, 'workflow-a') if owner == OWNER else (owner + '-dag', owner + '-linear')
        assert tuple(item.workflow_id for item in owned) == expected
    with repository.transaction(write=False) as connection:
        queues = {row[0]: tuple(row[1:]) for row in connection.execute(
            'SELECT owner_id,service_sequence,last_served_at FROM workflow_coordinator_owners')}
        assert queues == {owner: (len(ordered) + index + 1, 103) for index, owner in enumerate(ordered)}
        for claim in claims:
            row = connection.execute('SELECT lease_owner,coordinator_epoch,lease_expires_at FROM workflow_runs '
                'WHERE workflow_id=?', (claim.workflow_id,)).fetchone()
            assert tuple(row) == (claim.worker_id, claim.epoch, claim.expires_at)


@pytest.mark.parametrize('gate', [False, True])
def test_large_earlier_active_dag_prefix_never_hides_v1_or_bypasses_owner_fairness(tmp_path, gate):
    repository, run = mixed(tmp_path, enabled=gate)
    _clone_completed_runs(repository, run.workflow_id, version=2, start=0, stop=128)
    other = 'other@example.test'
    repository.create_or_get(other, WORKSPACE, 'other-linear', client_token='other-linear',
                             definition=registered(), now=100)
    with repository.transaction() as connection:
        connection.execute("UPDATE workflow_runs SET execution_state='queued',next_poll_at=99 "
                           "WHERE workflow_id LIKE 'a-prefix-completed-2-%'")
        for owner in (OWNER, other):
            repository._refresh_owner_queue(connection, owner)
    claims = repository.claim_fair_due(worker_id='prefix', now=103, limit=3)
    assert len(claims) == (3 if gate else 2)
    if gate:
        assert tuple(claim.workflow_id for claim in claims) == (
            'a-prefix-completed-2-0000', 'other-linear', 'a-prefix-completed-2-0001')
    else:
        assert tuple(claim.workflow_id for claim in claims) == ('other-linear', 'workflow-a')
        with repository.transaction(write=False) as connection:
            assert connection.execute('SELECT count(*) FROM workflow_runs WHERE workflow_definition_version=2 '
                                      'AND lease_owner IS NOT NULL').fetchone()[0] == 0


def _clone_completed_runs(repository, source_workflow, *, version, start, stop):
    """Batch real canonical row copies; no repeated public create/init work."""
    with repository.transaction() as connection:
        source = dict(connection.execute('SELECT * FROM workflow_runs WHERE workflow_id=?', (source_workflow,)).fetchone())
        source_step = dict(connection.execute('SELECT * FROM workflow_steps WHERE workflow_id=? '
            'AND is_current=1 ORDER BY position LIMIT 1', (source_workflow,)).fetchone())
        columns = tuple(source)
        rows, historical = [], []
        for index in range(start, stop):
            row = dict(source)
            row.update(workflow_id=f'a-prefix-completed-{version}-{index:04d}', client_token=f'completed-{version}-{index:04d}',
                       execution_state='succeeded', lease_owner=None, lease_expires_at=None,
                       next_poll_at=1, coordinator_epoch=0, revision=1, event_sequence=0,
                       workflow_definition_version=version)
            rows.append(tuple(row[column] for column in columns))
            for generation in (1, 2):
                retained = source_step | {'workflow_id': row['workflow_id'], 'generation': generation,
                    'state': 'succeeded', 'is_current': int(generation == 2)}
                historical.append(tuple(retained[column] for column in source_step))
        connection.executemany('INSERT INTO workflow_runs(' + ','.join(columns) + ') VALUES(' +
                               ','.join('?' for _ in columns) + ')', rows)
        connection.executemany('INSERT INTO workflow_steps(' + ','.join(source_step) + ') VALUES(' +
                               ','.join('?' for _ in source_step) + ')', historical)


@pytest.mark.parametrize('due', [True, False])
@pytest.mark.parametrize('enabled', [False, True])
def test_scheduler_candidate_indexes_and_progress_are_bounded_by_irrelevant_history(tmp_path, monkeypatch, due, enabled):
    repository, run = mixed(tmp_path, enabled=enabled)

    def candidates():
        statements, counts = [], [0]
        with repository.transaction(write=False) as connection:
            def progressed():
                counts[0] += 1
                return 0

            connection.set_trace_callback(statements.append)
            connection.set_progress_handler(progressed, 1)
            try:
                rows = repository._scheduler_candidates(connection, OWNER, now=103, limit=1, due=due)
                assert len(rows) == 1 and rows[0]['workflow_id'] == 'workflow-a'
            finally:
                connection.set_progress_handler(None, 0)
                connection.set_trace_callback(None)
            queries = [sql for sql in statements if sql.startswith('SELECT workflow_id,workspace_id,coordinator_epoch,')]
            assert len(queries) == 1 + int(enabled)
            query_counts = []
            for version, query in enumerate(queries, 1):
                suffix = 'due' if due else 'available'
                expected = f'workflow_routing_v1_{suffix}' if version == 1 else f'workflow_preparation_v2_{suffix}'
                plan = ' '.join(str(tuple(row)) for row in connection.execute('EXPLAIN QUERY PLAN ' + query))
                assert expected in plan and 'SEARCH workflow_runs' in plan and 'TEMP B-TREE' not in plan, plan
                probe = [0]

                def counted(counter=probe):
                    counter[0] += 1
                    return 0

                connection.set_progress_handler(counted, 1)
                try:
                    connection.execute(query).fetchall()
                finally:
                    connection.set_progress_handler(None, 0)
                query_counts.append(probe[0])
        return counts[0], tuple(query_counts)

    def fair_claim():
        counts, statements = [0], []
        original = repository.transaction

        @contextmanager
        def instrumented(*, write=True):
            with original(write=write) as connection:
                def progressed():
                    counts[0] += 1
                    return 0

                connection.set_trace_callback(statements.append)
                connection.set_progress_handler(progressed, 1)
                try:
                    yield connection
                finally:
                    connection.set_progress_handler(None, 0)
                    connection.set_trace_callback(None)

        with monkeypatch.context() as patch:
            patch.setattr(repository, 'transaction', instrumented)
            claims = repository.claim_fair_due(worker_id='vm-probe', now=103, limit=1)
        assert len(claims) == 1 and claims[0].workflow_id == 'workflow-a'
        owner_queries = [sql for sql in statements if sql.startswith('SELECT owner_id FROM workflow_coordinator_owners WHERE ready_at<=')]
        assert len(owner_queries) == 1
        with original(write=False) as connection:
            plan = ' '.join(str(tuple(row)) for row in connection.execute('EXPLAIN QUERY PLAN ' + owner_queries[0]))
            assert 'workflow_coordinator_ready' in plan and 'TEMP B-TREE' not in plan, plan
        assert repository.release_claim(claims[0], now=103, next_poll_at=103)
        with original() as connection:
            connection.execute("UPDATE workflow_runs SET next_poll_at=100 WHERE workflow_id='workflow-a'")
            repository._refresh_owner_queue(connection, OWNER)
        return counts[0]

    measurements, previous = [], 0
    for count in (0, 128, 2048):
        if count:
            _clone_completed_runs(repository, 'workflow-a', version=1, start=previous, stop=count)
            _clone_completed_runs(repository, run.workflow_id, version=2, start=previous, stop=count)
        previous = count
        candidate_steps, query_steps = candidates()
        measurements.append((count, candidate_steps, query_steps, fair_claim()))
    baseline = measurements[0]
    for _count, candidate_steps, query_steps, fair_steps in measurements[1:]:
        assert candidate_steps <= baseline[1] + 256, measurements
        assert all(actual <= base + 32 for actual, base in zip(query_steps, baseline[2])), measurements
        assert fair_steps <= baseline[3] + 512, measurements
    print(f'scheduler_vm due={due} gate={enabled} (completed_per_version, candidate, queries, fair)={measurements}')
