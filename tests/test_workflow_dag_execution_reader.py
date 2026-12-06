"""Read schema-2 execution metadata on the original connection, without writes."""
import sqlite3

import pytest

from hub.domain.workflow_dag_execution_facts import project_execution_facts
from hub.infrastructure.workflow_dag_execution_reader import WorkflowDagExecutionReader
from hub.infrastructure.workflow_repository import (
    WorkflowRepository,
    WorkflowRepositoryError,
)
from tests.test_workflow_dag import definition, parse, step
from tests.test_workflow_dag_migration import inventory
from tests.test_workflow_dag_repository import create
from tests.test_workflow_dag_routing import routed
from tests.test_workflow_repository import OWNER, WORKSPACE


def stored(tmp_path, count=9):
    repo, artifacts, _ = routed(tmp_path)
    repo = WorkflowRepository(repo.db_path, dag_creation_enabled=True)
    run = create(repo, count)
    return repo, run, artifacts


@pytest.mark.parametrize('count', [1, 9, 32])
def test_original_store_current_snapshot_is_complete_and_has_no_side_effects(tmp_path, count):
    repo, run, _ = stored(tmp_path, count)
    before = inventory(repo.db_path)
    value = WorkflowDagExecutionReader(repo).read(OWNER, run.workflow_id)
    assert len(value.steps) == count and value.workflow.workflow_definition_version == 2
    assert value.root_budget is None and value.dispatches == value.step_budgets == ()
    assert len(project_execution_facts(value).ready_steps) == count
    assert inventory(repo.db_path) == before


def test_same_uncommitted_connection_no_reopen_or_connection_mutation(tmp_path, monkeypatch):
    repo, run, _ = stored(tmp_path)
    with repo.transaction() as conn:
        conn.execute("UPDATE workflow_runs SET pause_requested=1 WHERE workflow_id=?", (run.workflow_id,))
        old_factory, before_changes = conn.row_factory, conn.total_changes
        trace = []
        conn.set_trace_callback(trace.append)
        def fail(*args, **kwargs):
            raise AssertionError('opened another connection')
        monkeypatch.setattr(repo, 'transaction', fail)
        value = WorkflowDagExecutionReader(repo).read(OWNER, run.workflow_id, connection=conn)
        conn.set_trace_callback(None)
        assert value.workflow.pause_requested is True
        assert conn.row_factory is old_factory and conn.total_changes == before_changes and conn.in_transaction
        assert all(sql.lstrip().upper().startswith(('SELECT', 'PRAGMA')) for sql in trace)


@pytest.mark.parametrize('factory', [None, sqlite3.Row])
def test_reader_preserves_tuple_or_row_factory(tmp_path, factory):
    repo, run, _ = stored(tmp_path)
    with repo.transaction(write=False) as conn:
        conn.row_factory = factory
        assert len(WorkflowDagExecutionReader(repo).read(OWNER, run.workflow_id, connection=conn).steps) == 9
        assert conn.row_factory is factory


@pytest.mark.parametrize('corrupt', ['workspace', 'position', 'contract', 'subject', 'schema'])
def test_corrupt_metadata_never_returns_a_partial_snapshot(tmp_path, corrupt):
    repo, run, _ = stored(tmp_path)
    with sqlite3.connect(repo.db_path) as conn:
        conn.execute('PRAGMA ignore_check_constraints=ON')
        if corrupt == 'schema':
            conn.execute('UPDATE workflow_routing_schema_meta SET schema_version=2')
        else:
            conn.execute('PRAGMA ignore_check_constraints=ON')
            sql, value = {'workspace': ('workspace_id', 'other'), 'position': ('position', 31),
                          'contract': ('contract_snapshot', b'{}'), 'subject': ('subject_digest', 'invalid')}[corrupt]
            conn.execute(f"UPDATE workflow_steps SET {sql}=? WHERE workflow_id=? AND step_key='n00'", (value, run.workflow_id))
    with pytest.raises(WorkflowRepositoryError):
        WorkflowDagExecutionReader(repo).read(OWNER, run.workflow_id)


def test_invalid_connection_is_rejected_without_starting_a_transaction(tmp_path):
    repo, run, _ = stored(tmp_path)
    with sqlite3.connect(repo.db_path) as conn:
        with pytest.raises(WorkflowRepositoryError, match='dag_execution_transaction_invalid'):
            WorkflowDagExecutionReader(repo).read(OWNER, run.workflow_id, connection=conn)
        assert not conn.in_transaction


@pytest.mark.parametrize('connection_kind', ['wrong-file', 'foreign-keys-off'])
def test_same_connection_guard_rejects_wrong_store_or_fk_state(tmp_path, connection_kind):
    repo, run, _ = stored(tmp_path)
    path = tmp_path/'other.db' if connection_kind == 'wrong-file' else repo.db_path
    with sqlite3.connect(path) as conn:
        if connection_kind == 'wrong-file':
            conn.execute('PRAGMA foreign_keys=ON')
        conn.execute('BEGIN')
        with pytest.raises(WorkflowRepositoryError, match='dag_execution_transaction_invalid'):
            WorkflowDagExecutionReader(repo).read(OWNER, run.workflow_id, connection=conn)
        assert conn.in_transaction


def _custom(tmp_path, graph):
    repo, artifacts, _ = routed(tmp_path)
    repo = WorkflowRepository(repo.db_path, dag_creation_enabled=True)
    run = repo.create_dag(OWNER, WORKSPACE, 'facts-dag', client_token='facts-dag', definition=parse(graph), now=102)
    return repo, run, artifacts


def _output(conn, run, *, step_key='n00', generation=1, workspace=WORKSPACE, key='source'):
    conn.execute('INSERT INTO workflow_artifact_refs VALUES(?,?,?,?,?,?,?,?,?)', (
        OWNER, workspace, run.workflow_id, step_key, generation, 'output:' + key, 'artifact-' + key, 'b'*64, 10))


def _evidence(conn, run, *, step_key='n00', generation=1, workspace=WORKSPACE, key='proof', current=1, subject='a'*64):
    conn.execute('INSERT INTO workflow_evidence VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)', (
        OWNER, workspace, run.workflow_id, step_key, generation, key, 'source-check@1', subject, 'fixture', 'passed',
        'report-' + key, 'c'*64, 10, 'd'*64, current, 102))


@pytest.mark.parametrize('collection', ['output', 'evidence'])
@pytest.mark.parametrize('corrupt', ['workspace', 'orphan'])
def test_current_fact_association_corruption_cannot_be_hidden_by_a_join(tmp_path, collection, corrupt):
    repo, run, _ = stored(tmp_path, 1)
    with sqlite3.connect(repo.db_path) as conn:
        conn.execute("UPDATE workflow_steps SET subject_digest=? WHERE workflow_id=?", ('a'*64, run.workflow_id))
        insert = _output if collection == 'output' else _evidence
        insert(conn, run, workspace='other' if corrupt == 'workspace' else WORKSPACE,
               step_key='missing' if corrupt == 'orphan' else 'n00')
    with pytest.raises(WorkflowRepositoryError, match='dag_execution_facts_invalid'):
        WorkflowDagExecutionReader(repo).read(OWNER, run.workflow_id)


@pytest.mark.parametrize('current,subject', [(2, 'a'*64), (1, 'e'*64)])
def test_invalid_current_evidence_flag_or_subject_is_rejected(tmp_path, current, subject):
    repo, run, _ = stored(tmp_path, 1)
    with sqlite3.connect(repo.db_path) as conn:
        conn.execute('PRAGMA ignore_check_constraints=ON')
        conn.execute("UPDATE workflow_steps SET subject_digest=? WHERE workflow_id=?", ('a'*64, run.workflow_id))
        _evidence(conn, run, current=current, subject=subject)
    with pytest.raises(WorkflowRepositoryError):
        WorkflowDagExecutionReader(repo).read(OWNER, run.workflow_id)


def _regenerate(conn, run, *, generation=2):
    row = dict(conn.execute("SELECT * FROM workflow_steps WHERE workflow_id=? AND step_key='n00'", (run.workflow_id,)).fetchone())
    conn.execute("UPDATE workflow_steps SET is_current=0 WHERE workflow_id=? AND step_key='n00'", (run.workflow_id,))
    row['generation'] = generation
    conn.execute('INSERT INTO workflow_steps(' + ','.join(row) + ') VALUES(' + ','.join('?' for _ in row) + ')', tuple(row.values()))


def test_history_outputs_are_not_current_and_current_evidence_cannot_point_to_history(tmp_path):
    repo, run, _ = stored(tmp_path, 1)
    with repo.transaction() as conn:
        _output(conn, run)
        _regenerate(conn, run)
    current = WorkflowDagExecutionReader(repo).read(OWNER, run.workflow_id)
    assert current.steps[0].generation == 2 and current.outputs == ()
    with repo.transaction() as conn:
        _evidence(conn, run, generation=1)
    with pytest.raises(WorkflowRepositoryError, match='dag_execution_facts_invalid'):
        WorkflowDagExecutionReader(repo).read(OWNER, run.workflow_id)


@pytest.mark.parametrize('overflow', [False, True])
def test_all_1024_budget_rows_include_current_or_the_read_fails(tmp_path, overflow):
    graph = definition([step('n00')])
    graph['steps'][0]['contract']['budget']['max_generations'] = 1025
    repo, run, _ = _custom(tmp_path, graph)
    count = 1025 if overflow else 1024
    with repo.transaction() as conn:
        original = dict(conn.execute('SELECT * FROM workflow_steps WHERE workflow_id=?', (run.workflow_id,)).fetchone())
        conn.execute('UPDATE workflow_steps SET is_current=0 WHERE workflow_id=?', (run.workflow_id,))
        for generation in range(2, count + 1):
            row = {**original, 'generation': generation, 'is_current': int(generation == count)}
            conn.execute('INSERT INTO workflow_steps(' + ','.join(row) + ') VALUES(' + ','.join('?' for _ in row) + ')', tuple(row.values()))
        conn.executemany('INSERT INTO workflow_budget_reservations(owner_id,workspace_id,workflow_id,step_key,generation,'
            'reserved_tokens,reserved_requests,settlement,created_at,updated_at) VALUES(?,?,?,?,?,0,0,\'unknown\',102,102)',
            [(OWNER, WORKSPACE, run.workflow_id, 'n00', generation) for generation in range(1, count + 1)])
    if overflow:
        with pytest.raises(WorkflowRepositoryError, match='dag_execution_fact_limit'):
            WorkflowDagExecutionReader(repo).read(OWNER, run.workflow_id)
    else:
        value = WorkflowDagExecutionReader(repo).read(OWNER, run.workflow_id)
        assert len(value.step_budgets) == 1024
        assert [item.generation for item in value.step_budgets if item.is_current] == [1024]
        assert all(item.settlement == 'unknown' and item.charged_tokens is None for item in value.step_budgets)


@pytest.mark.parametrize('collection,maximum', [('output', 512), ('evidence', 1024)])
@pytest.mark.parametrize('overflow', [False, True])
def test_complete_aggregate_fact_limits_and_sentinel(tmp_path, collection, maximum, overflow):
    data = definition([step(f'n{i:02}') for i in range(32)])
    per_step = 16 if collection == 'output' else 32
    if collection == 'output':
        for item in data['steps']:
            item['contract']['output_specs'] = [{'output_key': f'o{i:02}', 'kind': 'artifact', 'required': False,
                                                'max_bytes': 10} for i in range(16)]
    repo, run, _ = _custom(tmp_path, data)
    with repo.transaction() as conn:
        conn.execute('UPDATE workflow_steps SET subject_digest=? WHERE workflow_id=?', ('a'*64, run.workflow_id))
        for index in range(maximum):
            key, local = f'n{index // per_step:02}', index % per_step
            if collection == 'output':
                _output(conn, run, step_key=key, key=f'o{local:02}')
            else:
                _evidence(conn, run, step_key=key, key=f'e{index:04}')
        if overflow:
            if collection == 'output':
                _output(conn, run, key='overflow')
            else:
                _evidence(conn, run, key='overflow')
    if overflow:
        with pytest.raises(WorkflowRepositoryError, match='dag_execution_fact_limit'):
            WorkflowDagExecutionReader(repo).read(OWNER, run.workflow_id)
    else:
        value = WorkflowDagExecutionReader(repo).read(OWNER, run.workflow_id)
        assert len(value.outputs if collection == 'output' else value.evidence_headers) == maximum


def test_every_owned_cursor_closes_even_on_schema_failure(tmp_path):
    repo, run, _ = stored(tmp_path)
    class TrackingConnection(sqlite3.Connection):
        def cursor(self, *args, **kwargs):
            cursor = super().cursor(*args, **kwargs)
            self.owned.append(cursor)
            return cursor
    with sqlite3.connect(repo.db_path, factory=TrackingConnection) as conn:
        conn.owned = []
        conn.execute('PRAGMA foreign_keys=ON')
        conn.execute('BEGIN')
        WorkflowDagExecutionReader(repo).read(OWNER, run.workflow_id, connection=conn)
        assert conn.owned
        for cursor in conn.owned:
            with pytest.raises(sqlite3.ProgrammingError, match='closed cursor'):
                cursor.fetchone()
        conn.execute('PRAGMA ignore_check_constraints=ON')
        conn.execute('UPDATE workflow_routing_schema_meta SET minimum_reader_version=19')
        conn.owned.clear()
        with pytest.raises(WorkflowRepositoryError):
            WorkflowDagExecutionReader(repo).read(OWNER, run.workflow_id, connection=conn)
        for cursor in conn.owned:
            with pytest.raises(sqlite3.ProgrammingError, match='closed cursor'):
                cursor.fetchone()


@pytest.mark.parametrize('shadow', ['workflow_runs', 'workflow_steps', 'workflow_schema_meta'])
def test_external_connection_cannot_shadow_original_authority_with_temp_objects(tmp_path, shadow):
    repo, run, _ = stored(tmp_path)
    with repo.transaction(write=False) as conn:
        conn.execute(f'CREATE TEMP VIEW {shadow} AS SELECT * FROM main.{shadow}')
        before = conn.total_changes
        with pytest.raises(WorkflowRepositoryError, match='dag_execution_transaction_invalid'):
            WorkflowDagExecutionReader(repo).read(OWNER, run.workflow_id, connection=conn)
        assert conn.total_changes == before and conn.in_transaction
        assert conn.execute(f'SELECT count(*) FROM temp.{shadow}').fetchone()[0] > 0


def test_external_connection_with_another_attached_database_is_rejected(tmp_path):
    repo, run, _ = stored(tmp_path)
    with repo.transaction(write=False) as conn:
        conn.execute("ATTACH DATABASE ':memory:' AS other_store")
        with pytest.raises(WorkflowRepositoryError, match='dag_execution_transaction_invalid'):
            WorkflowDagExecutionReader(repo).read(OWNER, run.workflow_id, connection=conn)
        assert conn.in_transaction


@pytest.mark.parametrize('key', ['OUTPUT:source', 'Output:source', 'outPUT:source',
                                'output:', 'output:source\x00tail', b'output:source'])
@pytest.mark.parametrize('case_sensitive_like', [False, True])
def test_output_namespace_alias_or_invalid_key_never_releases_child(tmp_path, key, case_sensitive_like):
    repo, run, _ = _custom(tmp_path, definition([step('parent'), step('child', ('parent',))]))
    with repo.transaction() as conn:
        conn.execute("UPDATE workflow_steps SET state='succeeded',subject_digest=? "
                     "WHERE workflow_id=? AND step_key='parent'", ('a' * 64, run.workflow_id))
        _evidence(conn, run, step_key='parent')
        conn.execute('INSERT INTO workflow_artifact_refs VALUES(?,?,?,?,?,?,?,?,?)',
                     (OWNER, WORKSPACE, run.workflow_id, 'parent', 1, key, 'artifact-source', 'b' * 64, 10))
    with repo.transaction(write=False) as conn:
        conn.execute('PRAGMA case_sensitive_like=' + ('ON' if case_sensitive_like else 'OFF'))
        with pytest.raises(WorkflowRepositoryError, match='dag_execution_facts_invalid'):
            WorkflowDagExecutionReader(repo).read(OWNER, run.workflow_id, connection=conn)


def test_clean_external_connection_keeps_exact_database_topology(tmp_path):
    repo, run, _ = stored(tmp_path, 1)
    with repo.transaction(write=False) as conn:
        before = tuple(tuple(row) for row in conn.execute('PRAGMA database_list'))
        assert all(row[1] != 'temp' for row in before)
        WorkflowDagExecutionReader(repo).read(OWNER, run.workflow_id, connection=conn)
        assert tuple(tuple(row) for row in conn.execute('PRAGMA database_list')) == before


def test_malformed_nonzero_current_step_cannot_be_hidden_as_history(tmp_path):
    repo, run, _ = stored(tmp_path, 1)
    with repo.transaction() as conn:
        conn.execute('PRAGMA ignore_check_constraints=ON')
        original = dict(conn.execute('SELECT * FROM workflow_steps WHERE workflow_id=?', (run.workflow_id,)).fetchone())
        original.update(generation=2, is_current=2)
        conn.execute('INSERT INTO workflow_steps(' + ','.join(original) + ') VALUES('
                     + ','.join('?' for _ in original) + ')', tuple(original.values()))
        _output(conn, run, generation=2)
    with pytest.raises(WorkflowRepositoryError, match='dag_execution_facts_invalid'):
        WorkflowDagExecutionReader(repo).read(OWNER, run.workflow_id)
