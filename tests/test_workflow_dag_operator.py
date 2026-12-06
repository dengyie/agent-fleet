"""Real operator HTTP consumes bounded DAG metadata without write authority."""
from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest

from hub.domain.integration_identity import (
    IntegrationIdentity,
    IntegrationIdentityError,
)
from hub.domain.workflow_identity import canonical_json
from hub.domain.workflow_operator import WorkflowAcceptanceRequest
from hub.infrastructure.integration_identity_repository import (
    IntegrationIdentityRepository,
)
from hub.infrastructure.workflow_repository import (
    WorkflowRepository,
    WorkflowRepositoryError,
)
from tests.test_workflow_dag import definition, parse, step
from tests.test_workflow_dag_execution_reader import _evidence, _output
from tests.test_workflow_http import ORIGIN, http_setup
from tests.test_workflow_repository import OWNER, WORKSPACE

SUMMARY_FIELDS = {
    'workflow_id', 'workspace_id', 'template_id', 'template_revision',
    'execution_state', 'validation_state', 'acceptance_state', 'revision',
    'reason_code', 'created_at', 'updated_at',
}
FLAGS = {
    'workflow_definition_version': 2,
    'execution_supported': False,
    'operations_supported': False,
    'support_reason_code': 'dag_dispatch_unsupported',
}


def dump(path):
    with closing(sqlite3.connect(path)) as connection:
        return tuple(connection.iterdump())


def dag_http(tmp_path, count=9, *, reader=18, graph=None):
    app, client, setup = http_setup(tmp_path)
    repository = setup.repository
    artifacts = tmp_path / 'var/platform/artifacts'
    artifacts.mkdir(parents=True, exist_ok=True)
    repository.migrate_dag(enabled=True, artifact_root=artifacts,
                           backup_root=tmp_path / 'before-dag')
    repository.migrate_workflow_routing(enabled=True, artifact_root=artifacts,
                                        backup_root=tmp_path / 'before-routing')
    if reader == 19:
        repository.migrate_workflow_isolation(enabled=True, artifact_root=artifacts,
                                              backup_root=tmp_path / 'before-isolation')
    writer = WorkflowRepository(repository.db_path, dag_creation_enabled=True)
    graph = graph if graph is not None else definition([step(f'n{i:02}') for i in range(count)])
    run = writer.create_dag(OWNER, WORKSPACE, 'dag-workflow', client_token='dag-token',
                            definition=parse(graph), now=102)
    operator = app.extensions['fleet']['services']['workflows'].repository
    return app, client, setup, operator, writer, run


@pytest.mark.parametrize('reader', [18, 19])
@pytest.mark.parametrize('count', [1, 9, 32])
def test_existing_operator_get_reads_every_dag_step_without_writes(tmp_path, count, reader):
    _, client, _, _, repository, run = dag_http(tmp_path, count, reader=reader)
    before = dump(repository.db_path)
    response = client.get('/api/platform/v1/workflows/' + run.workflow_id)
    assert response.status_code == 200, response.get_json()
    value = response.get_json()['workflow']
    assert all(value[key] == expected for key, expected in FLAGS.items())
    assert value['delivery_state'] == 'unavailable' and value['delivery_digest'] is None
    assert value['root_budget'] is None
    assert len(value['steps']) == len(value['budget']) == count
    assert [item['step_key'] for item in value['steps']] == [f'n{i:02}' for i in range(count)]
    assert value['ready_steps'] == [f'n{i:02}' for i in range(count)]
    assert value['active_steps'] == [] and 'cancel_steps' not in value
    for position, item in enumerate(value['steps']):
        assert item['position'] == position and item['requires'] == []
        assert item['isolation_mode'] == 'read_only'
    for item in value['budget']:
        assert item['settlement'] == 'unavailable' and item['generation_count'] == 0
        assert all(item[key] is None for key in ('reserved_tokens', 'reserved_requests',
                                               'charged_tokens', 'charged_requests', 'cost'))
    assert dump(repository.db_path) == before


def test_mixed_list_paginates_both_versions_and_preserves_v1_shape(tmp_path):
    _, client, _, _, repository, run = dag_http(tmp_path)
    before = dump(repository.db_path)
    first = client.get('/api/platform/v1/workflows?limit=1')
    assert first.status_code == 200, first.get_json()
    page = first.get_json()
    assert set(page['workflows'][0]) == SUMMARY_FIELDS
    second = client.get('/api/platform/v1/workflows?limit=1&cursor=' + page['next_cursor'])
    assert second.status_code == 200, second.get_json()
    dag = second.get_json()['workflows'][0]
    assert dag['workflow_id'] == run.workflow_id
    assert set(dag) == SUMMARY_FIELDS | set(FLAGS)
    assert all(dag[key] == expected for key, expected in FLAGS.items())
    third = client.get('/api/platform/v1/workflows?limit=1&cursor=' + second.get_json()['next_cursor'])
    assert third.get_json()['workflows'] == []
    foreign = client.get('/api/platform/v1/workflows',
        headers={'Cf-Access-Authenticated-User-Email': 'other@example.test'})
    assert foreign.get_json()['workflows'] == []
    assert dump(repository.db_path) == before


def test_dag_events_are_readable_and_keep_original_cursor(tmp_path):
    _, client, _, _, repository, run = dag_http(tmp_path)
    before = dump(repository.db_path)
    response = client.get('/api/platform/v1/workflows/' + run.workflow_id + '/events?limit=1')
    assert response.status_code == 200, response.get_json()
    page = response.get_json()
    assert len(page['events']) == 1 and page['next_cursor'] == 1
    assert page['events'][0]['payload'] == {'definition_digest': run.definition_digest}
    assert dump(repository.db_path) == before


def test_v1_detail_retains_exact_shape_and_dag_controls_still_reject(tmp_path):
    _, client, _, _, repository, run = dag_http(tmp_path)
    value = client.get('/api/platform/v1/workflows/workflow-a').get_json()['workflow']
    assert set(value) == SUMMARY_FIELDS | {'delivery_state', 'delivery_digest', 'steps',
        'budget', 'cancel_requested', 'pause_requested', 'admission_mode'}
    before = dump(repository.db_path)
    response = client.post('/api/platform/v1/workflows/' + run.workflow_id + '/pause',
        json={'expected_revision': 1, 'client_token': 'pause'}, headers=ORIGIN)
    assert response.status_code == 503 and response.get_json()['error'] == 'workflow_schema_unsupported'
    assert dump(repository.db_path) == before


def test_graph_edges_and_all_isolation_modes_are_metadata_only(tmp_path):
    graph = definition([
        step('join', ('read', 'write'), isolation={'mode': 'serial_writer',
             'writer_ref': {'id': 'private-writer', 'revision': 7}}),
        step('write', ('read',), isolation={'mode': 'isolated_writer',
             'workspace_ref': {'id': 'private-worktree', 'revision': 3}}),
        step('read'),
    ])
    _, client, _, _, repository, run = dag_http(tmp_path, graph=graph)
    before = dump(repository.db_path)
    response = client.get('/api/platform/v1/workflows/' + run.workflow_id)
    assert response.status_code == 200, response.get_json()
    value = response.get_json()['workflow']
    assert [(item['step_key'], item['requires'], item['isolation_mode']) for item in value['steps']] == [
        ('read', [], 'read_only'), ('write', ['read'], 'isolated_writer'),
        ('join', ['read', 'write'], 'serial_writer')]
    assert value['ready_steps'] == ['read'] and value['max_parallel'] == 2
    serialized = response.get_data(as_text=True)
    for forbidden in ('private-writer', 'private-worktree', 'workspace_ref', 'writer_ref', 'registry'):
        assert forbidden not in serialized
    assert dump(repository.db_path) == before


@pytest.mark.parametrize('reader', [18, 19])
def test_output_envelopes_and_evidence_are_complete_without_artifact_content_reads(tmp_path, monkeypatch, reader):
    from hub.platform.artifacts import ArtifactStore

    graph = definition([step('n00')])
    graph['steps'][0]['contract']['output_specs'] = [
        {'output_key': 'source', 'kind': 'artifact', 'required': True, 'max_bytes': 10},
        {'output_key': 'data', 'kind': 'structured', 'required': True, 'result_schema': {'type': 'object'}},
        {'output_key': 'code', 'kind': 'code_revision', 'required': True, 'result_schema': {'type': 'object'}},
    ]
    _, client, setup, operator, repository, run = dag_http(tmp_path, reader=reader, graph=graph)
    with repository.transaction() as connection:
        connection.execute("UPDATE workflow_steps SET state='succeeded',subject_digest=? WHERE workflow_id=?",
                           ('a' * 64, run.workflow_id))
        for key in ('source', 'data', 'code'):
            _output(connection, run, key=key)
        _evidence(connection, run)
    before = dump(repository.db_path)

    def no_authority(*args, **kwargs):
        raise AssertionError('operator read attempted execution or content authority')

    for name in ('get', 'read', 'read_preview', 'open_verified', 'put_file', 'put_bytes'):
        monkeypatch.setattr(ArtifactStore, name, no_authority)
    monkeypatch.setattr(operator.input_authorizer, 'authorize_references', no_authority)
    monkeypatch.setattr(setup.executor, 'create_or_lookup', no_authority)
    monkeypatch.setattr(setup.executor, 'lookup', no_authority)
    monkeypatch.setattr(setup.executor, 'inspect', no_authority)
    response = client.get('/api/platform/v1/workflows/' + run.workflow_id)
    assert response.status_code == 200, response.get_json()
    value = response.get_json()['workflow']
    assert value['steps'][0]['outputs'] == [
        {'output_key': key, 'kind': kind, 'artifact_id': 'artifact-' + key, 'sha256': 'b' * 64, 'size': 10}
        for key, kind in (('code', 'code_publication'), ('data', 'structured'), ('source', 'artifact'))]
    assert value['steps'][0]['evidence'] == [{
        'evidence_key': 'proof', 'validator_ref': 'source-check@1', 'subject_digest': 'a' * 64,
        'source': 'fixture', 'result': 'passed', 'report': {'artifact_id': 'report-proof',
            'sha256': 'c' * 64, 'size': 10, 'content_digest': 'd' * 64}}]
    assert value['all_steps_succeeded'] and value['required_outputs_ready']
    assert value['delivery_state'] == 'unavailable' and value['delivery_digest'] is None
    serialized = response.get_data(as_text=True)
    for forbidden in ('source_bundle', 'source_revision', 'base_commit', 'head_commit', 'tree_id',
                      'resolved_snapshot', 'instruction', 'owner_id', str(tmp_path)):
        assert forbidden not in serialized
    assert setup.executor.created == 0 and dump(repository.db_path) == before


def generations(connection, run, count):
    original = dict(connection.execute('SELECT * FROM workflow_steps WHERE workflow_id=?', (run.workflow_id,)).fetchone())
    connection.execute('UPDATE workflow_steps SET is_current=? WHERE workflow_id=?', (int(count == 1), run.workflow_id))
    for generation in range(2, count + 1):
        row = {**original, 'generation': generation, 'is_current': int(generation == count)}
        connection.execute('INSERT INTO workflow_steps(' + ','.join(row) + ') VALUES('
                           + ','.join('?' for _ in row) + ')', tuple(row.values()))


def reserve(connection, run, generation, *, settlement='unknown', tokens=None, requests=None, reserved=10):
    connection.execute('INSERT INTO workflow_budget_reservations VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
        (OWNER, WORKSPACE, run.workflow_id, 'n00', generation, reserved, 2,
         settlement, tokens, requests, None, 102, 102))


@pytest.mark.parametrize('states,charges,expected', [
    (['settled', 'settled', 'settled'], [(2, 1), (3, 2), (4, 1)], ('settled', 9, 4)),
    (['settled', 'reserved', 'settled'], [(2, 1), (None, None), (4, 1)], ('reserved', None, None)),
    (['reserved', 'unknown', 'settled'], [(2, 1), (None, 1), (4, 1)], ('unknown', None, 3)),
])
def test_budget_includes_every_generation_and_preserves_each_unknown_dimension(tmp_path, states, charges, expected):
    _, client, _, _, repository, run = dag_http(tmp_path, 1)
    with repository.transaction() as connection:
        generations(connection, run, 3)
        for generation, (state, (tokens, requests)) in enumerate(zip(states, charges), 1):
            reserve(connection, run, generation, settlement=state, tokens=tokens, requests=requests)
        connection.execute('INSERT INTO workflow_dag_root_reservations VALUES(?,?,?,?,?,?,?,?)',
            (OWNER, WORKSPACE, run.workflow_id, 1000, 100, 12, 3, 'unknown'))
    before = dump(repository.db_path)
    response = client.get('/api/platform/v1/workflows/' + run.workflow_id)
    assert response.status_code == 200, response.get_json()
    value = response.get_json()['workflow']
    assert value['steps'][0]['generation'] == 3
    assert value['budget'] == [{'step_key': 'n00', 'generation_count': 3,
        'reserved_tokens': 30, 'reserved_requests': 6, 'charged_tokens': expected[1],
        'charged_requests': expected[2], 'settlement': expected[0], 'cost': None, 'cost_state': 'unknown'}]
    assert value['root_budget'] == {'max_tokens': 1000, 'max_requests': 100,
                                  'charged_tokens': 12, 'charged_requests': 3, 'settlement': 'unknown'}
    assert dump(repository.db_path) == before


@pytest.mark.parametrize('count', [1024, 1025])
def test_all_generation_budget_limit_is_complete_and_exact(tmp_path, count):
    graph = definition([step('n00')])
    maximum = 9007199254740991
    graph['budget']['max_tokens'] = maximum
    graph['steps'][0]['contract']['budget'].update(max_tokens=maximum, max_generations=count)
    _, client, _, _, repository, run = dag_http(tmp_path, 1, graph=graph)
    with repository.transaction() as connection:
        generations(connection, run, count)
        for generation in range(1, count + 1):
            reserve(connection, run, generation, settlement='settled', tokens=maximum,
                    requests=1, reserved=maximum)
    before = dump(repository.db_path)
    response = client.get('/api/platform/v1/workflows/' + run.workflow_id)
    if count == 1025:
        assert response.status_code == 503 and response.get_json()['error'] == 'dag_execution_fact_limit'
        assert 'workflow' not in response.get_json()
    else:
        assert response.status_code == 200, response.get_json()
        budget = response.get_json()['workflow']['budget'][0]
        assert budget['generation_count'] == 1024
        assert budget['reserved_tokens'] == budget['charged_tokens'] == str(maximum * 1024)
        assert budget['reserved_requests'] == 2048 and budget['charged_requests'] == 1024
        assert budget['settlement'] == 'settled'
    assert dump(repository.db_path) == before


def test_original_read_transaction_is_reused_and_never_opens_a_second_one(tmp_path, monkeypatch):
    _, _, _, operator, repository, run = dag_http(tmp_path, 1)
    transactions = operator.repository.transaction
    opened = []

    from contextlib import contextmanager

    @contextmanager
    def once(*args, **kwargs):
        assert not opened, 'DAG read opened a second transaction'
        opened.append(kwargs)
        with transactions(*args, **kwargs) as connection:
            trace = []
            connection.set_trace_callback(trace.append)
            yield connection
            assert all(sql.lstrip().upper().startswith(('SELECT', 'PRAGMA')) for sql in trace)
            connection.set_trace_callback(None)

    before = dump(repository.db_path)
    monkeypatch.setattr(operator.repository, 'transaction', once)
    assert operator.detail(OWNER, run.workflow_id)['steps'][0]['step_key'] == 'n00'
    assert opened == [{'write': False}] and dump(repository.db_path) == before


@pytest.mark.parametrize('corrupt', ['position', 'association', 'namespace', 'discriminator', 'definition', 'future', 'partial'])
def test_dag_corruption_fails_without_partial_graph_or_side_effects(tmp_path, corrupt):
    _, client, _, _, repository, run = dag_http(tmp_path, 9)
    with repository.transaction() as connection:
        connection.execute('PRAGMA ignore_check_constraints=ON')
        if corrupt == 'position':
            connection.execute("UPDATE workflow_steps SET position=31 WHERE workflow_id=? AND step_key='n08'", (run.workflow_id,))
        elif corrupt == 'namespace':
            _output(connection, run)
            connection.execute("UPDATE workflow_artifact_refs SET output_key='OUTPUT:source' WHERE workflow_id=?", (run.workflow_id,))
        elif corrupt == 'discriminator':
            connection.execute('UPDATE workflow_runs SET workflow_definition_version=1 WHERE workflow_id=?', (run.workflow_id,))
        elif corrupt == 'definition':
            connection.execute('UPDATE workflow_runs SET definition_snapshot=? WHERE workflow_id=?', (b'{}', run.workflow_id))
        elif corrupt == 'future':
            connection.execute('UPDATE workflow_routing_schema_meta SET minimum_reader_version=999')
        elif corrupt == 'partial':
            connection.execute('DROP INDEX idx_workflow_dag_producer')
    if corrupt == 'association':
        with sqlite3.connect(repository.db_path) as connection:
            _output(connection, run, workspace='foreign-workspace')
    before = dump(repository.db_path)
    response = client.get('/api/platform/v1/workflows/' + run.workflow_id)
    if corrupt == 'definition':
        # The established wrapper maps invalid_* repository errors to HTTP 400.
        assert response.status_code == 400 and response.get_json()['error'] == 'invalid_workflow_snapshot'
    else:
        assert response.status_code == 503, response.get_json()
    assert set(response.get_json()) >= {'error'} and 'workflow' not in response.get_json()
    assert str(tmp_path) not in response.get_data(as_text=True)
    assert dump(repository.db_path) == before


@pytest.mark.parametrize('endpoint', ['', '/events'])
def test_foreign_and_missing_dag_remain_opaque(tmp_path, endpoint):
    _, client, _, _, repository, run = dag_http(tmp_path)
    before = dump(repository.db_path)
    headers = {'Cf-Access-Authenticated-User-Email': 'foreign@example.test'}
    foreign = client.get('/api/platform/v1/workflows/' + run.workflow_id + endpoint, headers=headers)
    missing = client.get('/api/platform/v1/workflows/missing' + endpoint, headers=headers)
    assert foreign.status_code == missing.status_code == 404
    assert foreign.get_json()['error'] == missing.get_json()['error'] == 'not_found'
    assert dump(repository.db_path) == before


@pytest.mark.parametrize('header', ['Authorization', 'X-Runner-Credential', 'X-Agent-Fleet-Token',
                                  'X-Platform-Node-Credential', 'X-Supervisor-Credential'])
def test_machine_credentials_cannot_read_dag_operator_endpoints(tmp_path, header):
    _, client, _, _, repository, run = dag_http(tmp_path, 1)
    before = dump(repository.db_path)
    for endpoint in ('', '/' + run.workflow_id, '/' + run.workflow_id + '/events'):
        response = client.get('/api/platform/v1/workflows' + endpoint,
            headers={header: 'machine-token', 'Cf-Access-Authenticated-User-Email': OWNER})
        assert response.status_code == 401
    assert dump(repository.db_path) == before


def test_dag_acceptance_and_active_integration_stop_before_shared_detail(tmp_path, monkeypatch):
    _, client, _, operator, repository, run = dag_http(tmp_path, 1)
    identity = IntegrationIdentity.register('dag-integration', OWNER, 'test-token-' + ('x' * 40),
        template_ids={'review-fan'}, workspace_ids={WORKSPACE})
    identities = IntegrationIdentityRepository(repository)
    identities.init()
    identities.register(identity, now=102)
    with repository.transaction() as connection:
        connection.execute('UPDATE workflow_runs SET client_token=? WHERE workflow_id=?',
                           (identity.namespace_token('dag'), run.workflow_id))
    before = dump(repository.db_path)

    def no_shared_detail(*args, **kwargs):
        raise AssertionError('unsupported authority entered shared detail')

    monkeypatch.setattr(operator, '_detail', no_shared_detail)
    with pytest.raises(WorkflowRepositoryError, match='workflow_schema_unsupported'):
        operator.integration_detail(identity, run.workflow_id, scope='workflow.get')
    request = WorkflowAcceptanceRequest(OWNER, run.workflow_id, 'accepted', 'a' * 64, 1, 'accept')
    with pytest.raises(WorkflowRepositoryError, match='workflow_schema_unsupported'):
        operator.acceptance(request, now=103)
    response = client.post('/api/platform/v1/workflows/' + run.workflow_id + '/acceptance',
        json={'expected_revision': 1, 'client_token': 'http-accept',
              'decision': 'accepted', 'delivery_digest': 'a' * 64}, headers=ORIGIN)
    assert response.status_code == 503 and response.get_json()['error'] == 'workflow_schema_unsupported'
    assert dump(repository.db_path) == before
    identities.revoke(identity.owner_id, identity.integration_id, expected_digest=identity.definition_digest, now=104)
    with pytest.raises(IntegrationIdentityError):
        operator.integration_detail(identity, run.workflow_id, scope='workflow.get')


@pytest.mark.parametrize('endpoint,extra', [
    ('pause', {}), ('resume', {}), ('cancel', {}),
    ('steps/n00/retry', {'expected_generation': 1}),
])
def test_all_original_dag_controls_remain_fail_closed(tmp_path, endpoint, extra):
    _, client, _, _, repository, run = dag_http(tmp_path, 1)
    before = dump(repository.db_path)
    response = client.post('/api/platform/v1/workflows/' + run.workflow_id + '/' + endpoint,
        json={'expected_revision': 1, 'client_token': 'control', **extra}, headers=ORIGIN)
    assert response.status_code == 503 and response.get_json()['error'] == 'workflow_schema_unsupported'
    assert dump(repository.db_path) == before


def test_event_redaction_is_deep_and_typed_with_original_paging(tmp_path):
    _, client, _, _, repository, run = dag_http(tmp_path, 1)
    payload = {'step_key': 'n00', 'generation': 1, 'state': 'running', 'subject_digest': 'a' * 64,
        'generations': [['n00', 1]], 'output_keys': ['source'], 'tokens': 3, 'requests': 1,
        'unknown_execution': False, 'dispatch_token': 'private-dispatch-token',
        'binding_id': 'private-binding', 'attempt_id': 'private-attempt', 'config_snapshot': {'secret': 'private-config'}}
    poisoned = {'step_key': {'path': '/private/n00'}, 'generation': True,
        'state': {'token': 'private-state'}, 'subject_digest': '../private-hash',
        'generations': [['n00', {'token': 'private-generation'}]],
        'output_keys': [{'token': 'private-output'}], 'tokens': True,
        'requests': 'private-request', 'reason_code': '/private/reason',
        'reason': {'token': 'private-reason'}, 'unknown_execution': 1}
    with repository.transaction() as connection:
        for sequence, value in ((2, payload), (3, poisoned)):
            connection.execute('INSERT INTO workflow_events VALUES(?,?,?,?,?,?,?)',
                (OWNER, WORKSPACE, run.workflow_id, sequence, 'dag.status', canonical_json(value), 103))
    before = dump(repository.db_path)
    response = client.get('/api/platform/v1/workflows/' + run.workflow_id + '/events?after=1&limit=1')
    assert response.status_code == 200, response.get_json()
    page = response.get_json()
    assert page['next_cursor'] == 2 and page['events'][0]['payload'] == {
        'step_key': 'n00', 'generation': 1, 'state': 'running', 'subject_digest': 'a' * 64,
        'generations': [['n00', 1]], 'output_keys': ['source'], 'charged_tokens': 3,
        'charged_requests': 1, 'unknown_execution': False}
    assert 'private-' not in response.get_data(as_text=True)
    next_page = client.get('/api/platform/v1/workflows/' + run.workflow_id + '/events?after=2&limit=1')
    assert next_page.status_code == 200 and next_page.get_json()['events'][0]['payload'] == {}
    empty = client.get('/api/platform/v1/workflows/' + run.workflow_id + '/events?after=3&limit=1')
    assert empty.get_json() == {'ok': True, 'events': [], 'next_cursor': 3}
    assert dump(repository.db_path) == before


@pytest.mark.parametrize('column,value', [
    ('payload', b'[]'), ('payload', b'{'), ('payload', b'{"generation":1,"generation":2}'),
    ('kind', '../private-kind'), ('created_at', -1), ('created_at', float('inf')),
])
def test_malformed_dag_event_never_returns_unvalidated_metadata(tmp_path, column, value):
    _, client, _, _, repository, run = dag_http(tmp_path, 1)
    with repository.transaction() as connection:
        connection.execute(f'UPDATE workflow_events SET {column}=? WHERE workflow_id=?', (value, run.workflow_id))
    before = dump(repository.db_path)
    response = client.get('/api/platform/v1/workflows/' + run.workflow_id + '/events')
    assert response.status_code == 503 and response.get_json()['error'] == 'dag_operator_events_invalid'
    assert 'events' not in response.get_json() and 'private-' not in response.get_data(as_text=True)
    assert dump(repository.db_path) == before


def test_repeated_concurrent_reads_and_dto_fault_never_write(tmp_path, monkeypatch):
    import hub.infrastructure.workflow_dag_operator as mapper

    _, _, _, operator, repository, run = dag_http(tmp_path, 9)
    before = dump(repository.db_path)
    with ThreadPoolExecutor(max_workers=4) as executor:
        details = list(executor.map(lambda _: operator.detail(OWNER, run.workflow_id), range(12)))
    assert all(len(value['steps']) == 9 for value in details)
    assert dump(repository.db_path) == before

    def projection_fault(*args):
        raise WorkflowRepositoryError('dag_execution_facts_invalid')

    monkeypatch.setattr(mapper, 'project_execution_facts', projection_fault)
    with pytest.raises(WorkflowRepositoryError, match='dag_execution_facts_invalid'):
        operator.detail(OWNER, run.workflow_id)
    assert dump(repository.db_path) == before
