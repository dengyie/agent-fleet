"""Exact generation history on the original SQLite read transaction."""
import json
import sqlite3

import pytest

from fleet_core.artifact_receive import artifact_inputs
from fleet_core.workflow.contract_types import (
    AuthorizedInputs,
    CatalogRef,
    InputBinding,
    PriorOutputReference,
)
from fleet_core.workflow.dag import dag_ancestors
from hub.domain.workflow_dag_preparation import validate_persisted_preparation
from hub.infrastructure.workflow_dag_execution_adapter import resolve_execution_contract
from hub.infrastructure.workflow_dag_execution_reader import WorkflowDagExecutionReader
from hub.infrastructure.workflow_dag_preparation_reader import (
    WorkflowDagPreparationReader,
)
from hub.infrastructure.workflow_repository import WorkflowRepositoryError
from tests.test_workflow_dag import definition, diamond, prior, step
from tests.test_workflow_dag_execution_reader import _custom
from tests.test_workflow_dag_migration import declarations, inventory
from tests.test_workflow_repository import OWNER, WORKSPACE


def _insert(conn, table, row):
    conn.execute('INSERT INTO ' + table + '(' + ','.join(row) + ') VALUES('
                 + ','.join('?' for _ in row) + ')', tuple(row.values()))


def stored_prepared(tmp_path, *, data=None, consumer='join', historical=False):
    if data is None:
        data = diamond()
        data['steps'][-1]['contract']['input_refs'] = [prior('code')]
        data['steps'].append(step('unrelated'))
    repo, run, _ = _custom(tmp_path, data)
    from fleet_core.workflow.dag import parse_dag_definition
    graph = parse_dag_definition(run.definition_snapshot)
    ancestors = dag_ancestors(graph, consumer)
    with repo.transaction() as conn:
        for key in ancestors:
            contract = next(item.contract for item in graph.steps if item.step_key == key)
            conn.execute("UPDATE workflow_steps SET state='succeeded',subject_digest=? "
                         'WHERE workflow_id=? AND step_key=?', ('a' * 64, run.workflow_id, key))
            for spec in contract.output_specs:
                conn.execute('INSERT INTO workflow_artifact_refs VALUES(?,?,?,?,?,?,?,?,?)',
                    (OWNER, WORKSPACE, run.workflow_id, key, 1, 'output:' + spec.output_key,
                     'out-' + key + '-' + spec.output_key, 'b' * 64, 10))
            for index, validator in enumerate(contract.validator_refs):
                conn.execute('INSERT INTO workflow_evidence VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (OWNER, WORKSPACE, run.workflow_id, key, 1, f'proof-{key}-{index}',
                     f'{validator.id}@{validator.revision}', 'a' * 64, 'fixture', 'passed',
                     f'report-{key}-{index}', 'c' * 64, 10, 'd' * 64, 1, 102))
    current = WorkflowDagExecutionReader(repo).read(OWNER, run.workflow_id)
    contract = next(item.contract for item in graph.steps if item.step_key == consumer)
    outputs = {(item.step_key, item.output_key): item.artifact for item in current.outputs}
    bindings = tuple(InputBinding(named.ref_key, OWNER, WORKSPACE,
        outputs[(named.reference.step_key, named.reference.output_key)], named.reference)
        if type(named.reference) is PriorOutputReference else
        InputBinding(named.ref_key, OWNER, WORKSPACE, named.reference)
        for named in contract.input_refs + contract.context_refs)
    resolution = resolve_execution_contract(current, AuthorizedInputs(OWNER, WORKSPACE, consumer,
                                               CatalogRef('executor', 1), bindings))
    with repo.transaction() as conn:
        conn.execute("UPDATE workflow_steps SET state='waiting_node',resolved_snapshot=?,resolved_digest=?,"
                     'wait_deadline=120 WHERE workflow_id=? AND step_key=?',
                     (resolution.resolved.snapshot, resolution.resolved.digest, run.workflow_id, consumer))
        for key in ancestors:
            conn.execute('INSERT INTO workflow_dag_edges VALUES(?,?,?,?,?,?,?,?)',
                         (OWNER, WORKSPACE, run.workflow_id, consumer, 1, key, 1, run.definition_digest))
        for key, artifact in artifact_inputs(resolution.resolved):
            conn.execute('INSERT OR REPLACE INTO workflow_artifact_refs VALUES(?,?,?,?,?,?,?,?,?)',
                         (OWNER, WORKSPACE, run.workflow_id, consumer, 1, 'input:' + key,
                          artifact.artifact_id, artifact.sha256, artifact.size))
        if historical:
            for key in (*ancestors, consumer):
                row = dict(conn.execute('SELECT * FROM workflow_steps WHERE workflow_id=? AND step_key=?',
                                        (run.workflow_id, key)).fetchone())
                conn.execute('UPDATE workflow_steps SET is_current=0 WHERE workflow_id=? AND step_key=?',
                             (run.workflow_id, key))
                row.update(generation=2, is_current=1)
                if key == consumer:
                    row.update(state='pending', resolved_snapshot=None, resolved_digest=None, wait_deadline=None)
                _insert(conn, 'workflow_steps', row)
                if key != consumer:
                    for old in conn.execute('SELECT * FROM workflow_artifact_refs WHERE workflow_id=? AND step_key=?',
                                            (run.workflow_id, key)).fetchall():
                        _insert(conn, 'workflow_artifact_refs', {**dict(old), 'generation': 2})
                    for old in conn.execute('SELECT * FROM workflow_evidence WHERE workflow_id=? AND step_key=?',
                                            (run.workflow_id, key)).fetchall():
                        _insert(conn, 'workflow_evidence', {**dict(old), 'generation': 2,
                                'evidence_key': old['evidence_key'] + '-new'})
                    conn.execute('UPDATE workflow_evidence SET is_current=0 WHERE workflow_id=? AND step_key=? '
                                 'AND generation=1', (run.workflow_id, key))
    return repo, run, WorkflowDagPreparationReader(repo)


def read(reader, run, *, connection=None, step_key='join', generation=1):
    return reader.read(OWNER, run.workflow_id, step_key=step_key, generation=generation, connection=connection)


def test_history_read_never_substitutes_current_producer(tmp_path):
    repo, run, reader = stored_prepared(tmp_path, historical=True)
    before = inventory(repo.db_path), declarations(repo.db_path)
    value = read(reader, run)
    assert not value.consumer.is_current
    assert [(row.identity.step_key, row.identity.generation, row.is_current) for row in value.producers] == [
        ('code', 1, False), ('review-a', 1, False), ('review-b', 1, False)]
    assert value.producer_evidence and all(not item.is_current for item in value.producer_evidence)
    assert validate_persisted_preparation(value) is value
    with repo.transaction(write=False) as conn:
        assert conn.execute("SELECT generation FROM workflow_steps WHERE workflow_id=? AND step_key='review-a' "
                            'AND is_current=1', (run.workflow_id,)).fetchone()[0] == 2
    assert (inventory(repo.db_path), declarations(repo.db_path)) == before


def test_unprepared_consumer_is_refused_and_root_requires_resolved_pair(tmp_path):
    repo, run, reader = stored_prepared(tmp_path, data=definition([step('root')]), consumer='root')
    value = read(reader, run, step_key='root')
    assert value.edges == value.producers == value.input_artifacts == ()
    with repo.transaction() as conn:
        conn.execute('UPDATE workflow_steps SET resolved_snapshot=NULL,resolved_digest=NULL WHERE workflow_id=?',
                     (run.workflow_id,))
    with pytest.raises(WorkflowRepositoryError, match='dag_preparation_facts_invalid'):
        read(reader, run, step_key='root')


@pytest.mark.parametrize('factory', [None, sqlite3.Row])
def test_supplied_connection_preserves_factory_transaction_and_has_no_second_connection(tmp_path, monkeypatch, factory):
    repo, run, reader = stored_prepared(tmp_path)
    with repo.transaction() as conn:
        conn.execute('UPDATE workflow_runs SET pause_requested=1 WHERE workflow_id=?', (run.workflow_id,))
        conn.row_factory = factory
        before = conn.total_changes, tuple(tuple(row) for row in conn.execute('PRAGMA database_list'))
        trace = []
        conn.set_trace_callback(trace.append)
        def fail(*args, **kwargs):
            raise AssertionError('opened a second connection')
        monkeypatch.setattr(repo, 'transaction', fail)
        monkeypatch.setattr(sqlite3, 'connect', fail)
        value = read(reader, run, connection=conn)
        page = reader.page_prepared(OWNER, run.workflow_id, connection=conn)
        conn.set_trace_callback(None)
        assert value.workflow.pause_requested is True and len(page) == 1
        assert conn.row_factory is factory and conn.in_transaction and conn.total_changes == before[0]
        assert tuple(tuple(row) for row in conn.execute('PRAGMA database_list')) == before[1]
        assert trace and all(sql.lstrip().upper().startswith(('SELECT', 'PRAGMA')) for sql in trace)


@pytest.mark.parametrize('kind', ['no-transaction', 'wrong-file', 'fk-off', 'attachment', 'temp'])
def test_connection_guard(tmp_path, kind):
    repo, run, reader = stored_prepared(tmp_path)
    with sqlite3.connect(tmp_path / 'other.db' if kind == 'wrong-file' else repo.db_path) as conn:
        if kind != 'fk-off':
            conn.execute('PRAGMA foreign_keys=ON')
        if kind == 'attachment':
            conn.execute("ATTACH DATABASE ':memory:' AS other")
        if kind == 'temp':
            conn.execute('CREATE TEMP VIEW workflow_steps AS SELECT * FROM main.workflow_steps')
        if kind != 'no-transaction':
            conn.execute('BEGIN')
        before = conn.in_transaction, conn.total_changes
        with pytest.raises(WorkflowRepositoryError, match='dag_preparation_transaction_invalid'):
            read(reader, run, connection=conn)
        assert (conn.in_transaction, conn.total_changes) == before


@pytest.mark.parametrize('corrupt', ['missing-producer', 'missing-edge', 'extra-edge', 'edge-workspace',
                                    'producer-workspace', 'output-workspace', 'evidence-workspace',
                                    'missing-output', 'missing-evidence', 'edge-digest'])
def test_selected_closure_corruption_is_refused(tmp_path, corrupt):
    repo, run, reader = stored_prepared(tmp_path, historical=True)
    with sqlite3.connect(repo.db_path) as conn:
        if corrupt == 'missing-producer':
            conn.execute("DELETE FROM workflow_steps WHERE workflow_id=? AND step_key='review-a' AND generation=1",
                         (run.workflow_id,))
        elif corrupt == 'missing-edge':
            conn.execute("DELETE FROM workflow_dag_edges WHERE workflow_id=? AND producer_step='review-a'", (run.workflow_id,))
        elif corrupt == 'extra-edge':
            conn.execute('INSERT INTO workflow_dag_edges VALUES(?,?,?,?,?,?,?,?)',
                (OWNER, WORKSPACE, run.workflow_id, 'join', 1, 'unrelated', 1, run.definition_digest))
        elif corrupt == 'edge-digest':
            conn.execute('UPDATE workflow_dag_edges SET definition_digest=? WHERE workflow_id=?', ('f' * 64, run.workflow_id))
        else:
            table, column = {'edge-workspace': ('workflow_dag_edges', 'producer_step'),
                'producer-workspace': ('workflow_steps', 'step_key'),
                'output-workspace': ('workflow_artifact_refs', 'step_key'),
                'evidence-workspace': ('workflow_evidence', 'step_key'),
                'missing-output': ('workflow_artifact_refs', 'step_key'),
                'missing-evidence': ('workflow_evidence', 'step_key')}[corrupt]
            mutation = 'DELETE FROM ' + table if corrupt.startswith('missing-') else 'UPDATE ' + table + " SET workspace_id='other'"
            conn.execute(mutation + f' WHERE workflow_id=? AND {column}=?', (run.workflow_id, 'review-a'))
    with pytest.raises(WorkflowRepositoryError, match='dag_preparation_facts_invalid'):
        read(reader, run)


@pytest.mark.parametrize('table', ['workflow_dag_edges', 'workflow_artifact_refs', 'workflow_evidence'])
def test_selected_closure_rejects_foreign_owner_associations(tmp_path, table):
    repo, run, reader = stored_prepared(tmp_path)
    with sqlite3.connect(repo.db_path) as conn:
        conn.execute('UPDATE ' + table + " SET owner_id='other' WHERE workflow_id=?", (run.workflow_id,))
    with pytest.raises(WorkflowRepositoryError, match='dag_preparation_facts_invalid'):
        read(reader, run)


@pytest.mark.parametrize('namespace', ['output', 'input'])
@pytest.mark.parametrize('alias', ['upper', 'mixed', 'bytes', 'empty', 'nul'])
@pytest.mark.parametrize('case_sensitive_like', [False, True])
def test_namespace_aliases_never_hide_in_sqlite_like_mode(tmp_path, namespace, alias, case_sensitive_like):
    repo, run, reader = stored_prepared(tmp_path)
    key = namespace + ':' + 'source'
    bad = {'upper': key.upper(), 'mixed': key.capitalize(), 'bytes': key.encode(),
           'empty': namespace + ':', 'nul': key + '\x00tail'}[alias]
    with repo.transaction() as conn:
        conn.execute('UPDATE workflow_artifact_refs SET output_key=? WHERE workflow_id=? AND step_key=? AND output_key=?',
                     (bad, run.workflow_id, 'code' if namespace == 'output' else 'join', key))
    with repo.transaction(write=False) as conn:
        conn.execute('PRAGMA case_sensitive_like=' + ('ON' if case_sensitive_like else 'OFF'))
        with pytest.raises(WorkflowRepositoryError, match='dag_preparation_facts_invalid'):
            read(reader, run, connection=conn)


@pytest.mark.parametrize('table', ['workflow_dispatches', 'workflow_budget_reservations', 'capability_reservations',
                                  'workflow_dag_writer_leases', 'workflow_dag_root_reservations'])
@pytest.mark.parametrize('foreign_workspace', [False, True])
def test_consumer_footprint_is_never_preparation(tmp_path, table, foreign_workspace):
    repo, run, reader = stored_prepared(tmp_path)
    common = {'owner_id': OWNER, 'workspace_id': 'other' if foreign_workspace else WORKSPACE,
              'workflow_id': run.workflow_id, 'step_key': 'join', 'generation': 1}
    extra = {
        'workflow_dispatches': {'token': 'dispatch', 'payload_hash': 'a' * 64, 'target_key': 'target', 'created_at': 102, 'updated_at': 102},
        'workflow_budget_reservations': {'reserved_tokens': 0, 'reserved_requests': 0, 'created_at': 102, 'updated_at': 102},
        'capability_reservations': {'target_key': 'target', 'created_at': 102, 'updated_at': 102},
        'workflow_dag_writer_leases': {'writer_ref_id': 'writer', 'writer_ref_revision': 1, 'dispatch_token': 'missing', 'state': 'released'},
        'workflow_dag_root_reservations': {'max_tokens': 0, 'max_requests': 0, 'settlement': 'settled'},
    }[table]
    if table == 'workflow_dag_root_reservations':
        common = {key: value for key, value in common.items() if key not in {'step_key', 'generation'}}
    with sqlite3.connect(repo.db_path) as conn:
        _insert(conn, table, {**common, **extra})
    with pytest.raises(WorkflowRepositoryError, match='dag_preparation_facts_invalid'):
        read(reader, run)


@pytest.mark.parametrize('corrupt', ['snapshot-only', 'digest-only', 'edge-only'])
def test_page_surfaces_partial_freezes_for_exact_validation(tmp_path, corrupt):
    repo, run, reader = stored_prepared(tmp_path)
    with repo.transaction() as conn:
        column = 'resolved_digest' if corrupt == 'snapshot-only' else 'resolved_snapshot'
        conn.execute(f'UPDATE workflow_steps SET {column}=NULL WHERE workflow_id=? AND step_key=?', (run.workflow_id, 'join'))
        if corrupt == 'edge-only':
            conn.execute("UPDATE workflow_steps SET resolved_digest=NULL WHERE workflow_id=? AND step_key='join'", (run.workflow_id,))
    with repo.transaction(write=False) as conn:
        assert [(item.step_key, item.generation) for item in reader.page_prepared(OWNER, run.workflow_id, connection=conn)] == [('join', 1)]
        with pytest.raises(WorkflowRepositoryError, match='dag_preparation_facts_invalid'):
            read(reader, run, connection=conn)


@pytest.mark.parametrize('corrupt', ['target-only', 'ready-without-freeze'])
def test_reader20_root_page_surfaces_preparation_without_resolved_pair_or_edges(tmp_path, corrupt):
    from tests.test_workflow_dag_preparation_repository import (
        candidate_for,
        freeze,
        prepared_store,
    )

    repo, run, claim = prepared_store(tmp_path)
    assert run.workflow_definition_version == 2
    freeze(repo, claim, candidate_for(repo, run))
    reader = WorkflowDagPreparationReader(repo)
    with repo.transaction() as conn:
        conn.execute('UPDATE workflow_steps SET resolved_snapshot=NULL,resolved_digest=NULL,state=?,target_key=? '
            "WHERE owner_id=? AND workflow_id=? AND step_key='root'",
            ('waiting_node' if corrupt == 'target-only' else 'ready',
             'node-a' if corrupt == 'target-only' else None, OWNER, run.workflow_id))
        assert conn.execute('SELECT count(*) FROM workflow_dag_edges WHERE workflow_id=?',
                            (run.workflow_id,)).fetchone()[0] == 0
    before = inventory(repo.db_path), declarations(repo.db_path)
    with repo.transaction(write=False) as conn:
        assert [(item.step_key, item.generation) for item in
                reader.page_prepared(OWNER, run.workflow_id, connection=conn)] == [('root', 1)]
        with pytest.raises(WorkflowRepositoryError, match='dag_preparation_facts_invalid'):
            read(reader, run, step_key='root', connection=conn)
    assert (inventory(repo.db_path), declarations(repo.db_path)) == before


@pytest.mark.parametrize('state', ['pending', 'waiting_node'])
def test_unprepared_root_without_target_remains_absent_from_preparation_pages(tmp_path, state):
    repo, run, _ = _custom(tmp_path, definition([step('root')]))
    assert run.workflow_definition_version == 2
    with repo.transaction() as conn:
        conn.execute('UPDATE workflow_steps SET state=? WHERE owner_id=? AND workflow_id=?',
                     (state, OWNER, run.workflow_id))
    with repo.transaction(write=False) as conn:
        assert WorkflowDagPreparationReader(repo).page_prepared(OWNER, run.workflow_id, connection=conn) == ()


@pytest.mark.parametrize('table,corrupt', [(table, corrupt)
    for table in ('workflow_dag_edges', 'workflow_artifact_refs', 'workflow_evidence')
    for corrupt in ('orphan', 'workspace', 'owner', 'prefix')
    if table == 'workflow_artifact_refs' or corrupt != 'prefix'])
def test_page_scope_audit_cannot_hide_unselected_foreign_or_orphan_associations(tmp_path, table, corrupt):
    repo, run, reader = stored_prepared(tmp_path)
    with sqlite3.connect(repo.db_path) as conn:
        row = dict(zip([item[0] for item in conn.execute('SELECT * FROM ' + table).description],
                       conn.execute('SELECT * FROM ' + table + ' WHERE workflow_id=?', (run.workflow_id,)).fetchone()))
        if table == 'workflow_dag_edges':
            row.update(consumer_step='unrelated', consumer_generation=99 if corrupt == 'orphan' else 1)
        else:
            row.update(step_key='missing' if corrupt == 'orphan' else 'unrelated')
        if corrupt in {'workspace', 'owner'}:
            row['workspace_id' if corrupt == 'workspace' else 'owner_id'] = 'other'
        if corrupt == 'prefix':
            row['output_key'] = 'OUTPUT:source'
        if table == 'workflow_evidence':
            row['evidence_key'] += '-extra'
        _insert(conn, table, row)
    with repo.transaction(write=False) as conn, pytest.raises(WorkflowRepositoryError, match='dag_preparation_facts_invalid'):
        reader.page_prepared(OWNER, run.workflow_id, after=('zzzz', 999), connection=conn)


def test_more_than_32_generations_are_keyset_paged_without_history_truncation(tmp_path):
    data = definition([step('root')])
    data['steps'][0]['contract']['budget']['max_generations'] = 65
    repo, run, reader = stored_prepared(tmp_path, data=data, consumer='root')
    with repo.transaction() as conn:
        original = dict(conn.execute('SELECT * FROM workflow_steps WHERE workflow_id=?', (run.workflow_id,)).fetchone())
        conn.execute('UPDATE workflow_steps SET is_current=0 WHERE workflow_id=?', (run.workflow_id,))
        for generation in range(2, 66):
            _insert(conn, 'workflow_steps', {**original, 'generation': generation, 'is_current': int(generation == 65)})
    generations, sizes, trace = [], [], []
    with repo.transaction(write=False) as conn:
        conn.set_trace_callback(trace.append)
        after = None
        while True:
            page = reader.page_prepared(OWNER, run.workflow_id, after=after, connection=conn)
            sizes.append(len(page))
            if not page:
                break
            for item in page:
                read(reader, run, step_key=item.step_key, generation=item.generation, connection=conn)
                generations.append(item.generation)
            after = (page[-1].step_key, page[-1].generation)
        conn.set_trace_callback(None)
    assert sizes == [32, 32, 1, 0] and generations == list(range(1, 66))
    assert any('ORDER BY s.step_key,s.generation LIMIT 33' in sql for sql in trace)


@pytest.mark.parametrize('limit', [0, 33, True, 1.0, None])
def test_invalid_page_limit_is_refused(tmp_path, limit):
    repo, run, reader = stored_prepared(tmp_path)
    with repo.transaction(write=False) as conn, pytest.raises(WorkflowRepositoryError):
        reader.page_prepared(OWNER, run.workflow_id, limit=limit, connection=conn)


def _maximum_graph():
    return definition([step(f'n{index:02}', (f'n{index - 1:02}',) if index else ()) for index in range(32)])


@pytest.mark.parametrize('collection,maximum', [('edge', 31), ('output', 496), ('evidence', 992), ('input', 16)])
@pytest.mark.parametrize('overflow', [False, True])
def test_real_storage_sentinels_reject_incomplete_aggregates(tmp_path, collection, maximum, overflow):
    data = _maximum_graph() if collection != 'input' else definition([step('root')])
    if collection == 'output':
        for item in data['steps']:
            item['contract']['output_specs'] = [
                {'output_key': f'o{index:02}', 'kind': 'artifact', 'required': True, 'max_bytes': 10}
                for index in range(16)]
    if collection == 'input':
        data['steps'][0]['contract']['input_refs'] = [{'ref_key': f'r{index:02}', 'kind': 'artifact',
            'artifact_id': f'input-{index:02}', 'sha256': 'e' * 64, 'size': 10} for index in range(16)]
    consumer = 'root' if collection == 'input' else 'n31'
    if collection == 'input':
        # Creation uses the original artifact authorizer; this fixture is
        # storage-only and installs direct refs after no-input DAG creation.
        no_inputs = definition([step('root')])
        repo, run, _ = _custom(tmp_path, no_inputs)
        from fleet_core.workflow.dag import parse_dag_definition
        from fleet_core.workflow.identity import canonical_digest
        from tests.test_workflow_contract import encode
        graph = parse_dag_definition(encode(data))
        with repo.transaction() as conn:
            conn.execute('UPDATE workflow_runs SET definition_snapshot=?,definition_digest=? WHERE workflow_id=?',
                         (graph.snapshot, canonical_digest(json.loads(graph.snapshot)), run.workflow_id))
            conn.execute('UPDATE workflow_steps SET contract_snapshot=? WHERE workflow_id=?',
                         (graph.steps[0].contract.snapshot, run.workflow_id))
        current = WorkflowDagExecutionReader(repo).read(OWNER, run.workflow_id)
        bindings = tuple(InputBinding(named.ref_key, OWNER, WORKSPACE, named.reference)
                         for named in graph.steps[0].contract.input_refs + graph.steps[0].contract.context_refs)
        resolution = resolve_execution_contract(current, AuthorizedInputs(OWNER, WORKSPACE, 'root', CatalogRef('executor', 1), bindings))
        with repo.transaction() as conn:
            conn.execute("UPDATE workflow_steps SET state='ready',resolved_snapshot=?,resolved_digest=?,wait_deadline=120 "
                         'WHERE workflow_id=?',
                         (resolution.resolved.snapshot, resolution.resolved.digest, run.workflow_id))
            for key, artifact in artifact_inputs(resolution.resolved):
                conn.execute('INSERT INTO workflow_artifact_refs VALUES(?,?,?,?,?,?,?,?,?)',
                    (OWNER, WORKSPACE, run.workflow_id, 'root', 1, 'input:' + key, artifact.artifact_id, artifact.sha256, artifact.size))
        reader = WorkflowDagPreparationReader(repo)
    else:
        repo, run, reader = stored_prepared(tmp_path, data=data, consumer=consumer)
    if collection == 'evidence':
        with repo.transaction() as conn:
            for index in range(31):
                for local in range(1, 32):
                    conn.execute('INSERT INTO workflow_evidence VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                        (OWNER, WORKSPACE, run.workflow_id, f'n{index:02}', 1, f'e-{index:02}-{local:02}',
                         'source-check@1', 'a' * 64, 'fixture', 'passed', f'report-{index:02}-{local:02}',
                         'c' * 64, 10, 'd' * 64, 1, 102))
    if overflow:
        with repo.transaction() as conn:
            if collection == 'edge':
                conn.execute('PRAGMA ignore_check_constraints=ON')
                conn.execute('INSERT INTO workflow_dag_edges VALUES(?,?,?,?,?,?,?,?)',
                    (OWNER, WORKSPACE, run.workflow_id, consumer, 1, consumer, 1, run.definition_digest))
            elif collection in {'input', 'output'}:
                for index in range(17 if collection == 'input' else 1):
                    conn.execute('INSERT INTO workflow_artifact_refs VALUES(?,?,?,?,?,?,?,?,?)',
                        (OWNER, WORKSPACE, run.workflow_id, consumer if collection == 'input' else 'n00', 1,
                         collection + f':overflow-{index}', 'overflow', 'b' * 64, 10))
            else:
                conn.execute('INSERT INTO workflow_evidence VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (OWNER, WORKSPACE, run.workflow_id, 'n00', 1, 'overflow', 'source-check@1', 'a' * 64,
                     'fixture', 'passed', 'report-overflow', 'c' * 64, 10, 'd' * 64, 1, 102))
        with pytest.raises(WorkflowRepositoryError, match='dag_preparation_fact_limit'):
            read(reader, run, step_key=consumer)
    else:
        value = read(reader, run, step_key=consumer)
        assert len({'edge': value.edges, 'output': value.producer_outputs, 'evidence': value.producer_evidence,
                    'input': value.input_artifacts}[collection]) == maximum


def test_input_probe_rejects_semantically_impossible_32_rows_and_sentinels_33(tmp_path):
    repo, run, reader = stored_prepared(tmp_path)
    with repo.transaction() as conn:
        for index in range(31):
            conn.execute('INSERT INTO workflow_artifact_refs VALUES(?,?,?,?,?,?,?,?,?)',
                (OWNER, WORKSPACE, run.workflow_id, 'join', 1, f'input:extra-{index}', f'extra-{index}', 'e' * 64, 10))
    with pytest.raises(WorkflowRepositoryError, match='dag_preparation_facts_invalid'):
        read(reader, run)
    with repo.transaction() as conn:
        conn.execute('INSERT INTO workflow_artifact_refs VALUES(?,?,?,?,?,?,?,?,?)',
            (OWNER, WORKSPACE, run.workflow_id, 'join', 1, 'input:extra-overflow', 'extra-overflow', 'e' * 64, 10))
    with pytest.raises(WorkflowRepositoryError, match='dag_preparation_fact_limit'):
        read(reader, run)


@pytest.mark.parametrize('partial', [False, True])
def test_capability_binding_extension_is_inspected_before_absence_is_zero(tmp_path, partial):
    repo, run, reader = stored_prepared(tmp_path)
    from hub.infrastructure.capability_schema import STATEMENTS
    with sqlite3.connect(repo.db_path) as conn:
        for statement in STATEMENTS:
            conn.execute(statement)
        if partial:
            conn.execute('DROP TABLE capability_node_offers')
        else:
            _insert(conn, 'capability_step_bindings', {'owner_id': OWNER, 'workspace_id': WORKSPACE,
                'workflow_id': run.workflow_id, 'step_key': 'join', 'generation': 1, 'node_id': 'node',
                'snapshot': b'{}', 'digest': 'a' * 64, 'requirements_snapshot': b'{}', 'memory_bytes': 0,
                'disk_bytes': 0, 'created_at': 102, 'admission_revision': 1})
    with pytest.raises(WorkflowRepositoryError, match='incomplete_capability_schema' if partial else 'dag_preparation_facts_invalid'):
        read(reader, run)


def test_private_scope_audit_can_be_amortized_only_after_same_transaction_inspection(tmp_path, monkeypatch):
    repo, run, reader = stored_prepared(tmp_path)
    calls = []
    original = reader._audit_scope
    def audit(*args):
        calls.append(True)
        return original(*args)
    monkeypatch.setattr(reader, '_audit_scope', audit)
    with repo.transaction(write=False) as conn:
        reader._validate_scope_bound(OWNER, run.workflow_id, connection=conn)
        assert reader._page_bound(OWNER, run.workflow_id, connection=conn, scope_inspected=True)
        assert len(calls) == 1
        assert reader.page_prepared(OWNER, run.workflow_id, connection=conn)
        assert len(calls) == 2


def test_owned_cursors_close_after_success_and_failure(tmp_path):
    repo, run, reader = stored_prepared(tmp_path)
    class TrackingConnection(sqlite3.Connection):
        def cursor(self, *args, **kwargs):
            cursor = super().cursor(*args, **kwargs)
            self.owned.append(cursor)
            return cursor
    with sqlite3.connect(repo.db_path, factory=TrackingConnection) as conn:
        conn.owned = []
        conn.execute('PRAGMA foreign_keys=ON')
        conn.execute('BEGIN')
        read(reader, run, connection=conn)
        for cursor in conn.owned:
            with pytest.raises(sqlite3.ProgrammingError, match='closed cursor'):
                cursor.fetchone()
        conn.owned.clear()
        conn.execute('PRAGMA ignore_check_constraints=ON')
        conn.execute('UPDATE workflow_routing_schema_meta SET schema_version=2')
        with pytest.raises(WorkflowRepositoryError):
            read(reader, run, connection=conn)
        assert conn.owned
        for cursor in conn.owned:
            with pytest.raises(sqlite3.ProgrammingError, match='closed cursor'):
                cursor.fetchone()


def test_selected_generation_vm_work_does_not_grow_with_retained_history(tmp_path):
    data = diamond()
    data['steps'][-1]['contract']['input_refs'] = [prior('code')]
    for item in data['steps']:
        item['contract']['budget']['max_generations'] = 1000
    repo, run, reader = stored_prepared(tmp_path, data=data)
    def measured(conn):
        operations = 0
        def progress():
            nonlocal operations
            operations += 1
            return 0
        conn.set_progress_handler(progress, 1)
        try:
            assert read(reader, run, connection=conn).consumer.identity.generation == 1
        finally:
            conn.set_progress_handler(None, 0)
        return operations
    with repo.transaction() as conn:
        measured(conn)  # Warm SQLite's statement cache before the baseline.
        baseline = measured(conn)
        steps = [dict(row) for row in conn.execute('SELECT * FROM workflow_steps WHERE workflow_id=?', (run.workflow_id,))]
        outputs = [dict(row) for row in conn.execute('SELECT * FROM workflow_artifact_refs WHERE workflow_id=?', (run.workflow_id,))]
        evidence = [dict(row) for row in conn.execute('SELECT * FROM workflow_evidence WHERE workflow_id=?', (run.workflow_id,))]
        for generation in range(2, 501):
            for row in steps:
                _insert(conn, 'workflow_steps', {**row, 'generation': generation, 'is_current': 0})
            for row in outputs:
                _insert(conn, 'workflow_artifact_refs', {**row, 'generation': generation})
            for row in evidence:
                _insert(conn, 'workflow_evidence', {**row, 'generation': generation, 'is_current': 0,
                                                  'evidence_key': row['evidence_key'] + f'-{generation}'})
        measured(conn)
        retained = measured(conn)
    # SQLite's VM path uses the same exact indexed lookups; retained database
    # depth may affect physical B-tree probes, not examined history rows.
    assert retained <= baseline + 64, (baseline, retained)
