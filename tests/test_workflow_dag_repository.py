"""Durable schema-2 records are complete, replayable and never executable."""
import pytest

from hub.domain.workflow_dag_records import DagCreateReceipt, WorkflowDagSnapshot
from hub.infrastructure.workflow_repository import (
    WorkflowRepository,
    WorkflowRepositoryError,
)
from tests.test_workflow_dag import definition, parse, step
from tests.test_workflow_dag_routing import routed
from tests.test_workflow_repository import OWNER, WORKSPACE


def graph(count=9):
    return parse(definition([step(f'n{i:02}') for i in range(count)]))


def create(repo, count=9, *, token='dag-token', workflow='dag-workflow'):
    return repo.create_dag(OWNER, WORKSPACE, workflow, client_token=token, definition=graph(count), now=102)


@pytest.mark.parametrize('count', [1, 8, 9, 16, 32])
def test_full_create_snapshot_and_recovery(tmp_path, count):
    repo, _, _ = routed(tmp_path)
    with pytest.raises(WorkflowRepositoryError, match='dag_creation_disabled'):
        create(repo, count)
    repo = WorkflowRepository(repo.db_path, dag_creation_enabled=True)
    run = create(repo, count)
    assert run.workflow_definition_version == 2
    snapshot = repo.dag_snapshot(OWNER, run.workflow_id)
    assert type(snapshot) is WorkflowDagSnapshot
    assert len(snapshot.steps) == count
    assert [s.step_key for s in snapshot.steps] == [f'n{i:02}' for i in range(count)]
    assert snapshot.event_sequence == 1
    assert snapshot.definition == graph(count)
    receipt = repo.find_dag_create(OWNER, 'dag-token')
    assert type(receipt) is DagCreateReceipt
    assert (receipt.owner_id, receipt.workspace_id, receipt.workflow_id, receipt.client_token) == (OWNER, WORKSPACE, run.workflow_id, 'dag-token')
    closed = WorkflowRepository(repo.db_path)
    assert create(closed, count, workflow='ignored-id') == run
    assert closed.find_dag_create(OWNER, 'dag-token') == receipt
    assert closed.get(OWNER, run.workflow_id).workflow_definition_version == 2
    assert len(closed.dag_steps(OWNER, run.workflow_id).steps) == count
    with repo.transaction(write=False) as conn:
        assert conn.execute('SELECT count(*) FROM workflow_dispatches WHERE workflow_id=?', (run.workflow_id,)).fetchone()[0] == 0
        for table in ('workflow_dag_edges', 'workflow_dag_writer_leases', 'workflow_dag_root_reservations'):
            assert conn.execute(f'SELECT count(*) FROM {table}').fetchone()[0] == 0


@pytest.mark.parametrize('value', [None, 0, 1, 'true', [], {}])
def test_create_gate_strict(tmp_path, value):
    with pytest.raises(WorkflowRepositoryError, match='invalid_dag_creation_gate'):
        WorkflowRepository(tmp_path/'unused', dag_creation_enabled=value)


def test_replay_conflicts_and_legacy_guards(tmp_path):
    repo, _, _ = routed(tmp_path)
    repo = WorkflowRepository(repo.db_path, dag_creation_enabled=True)
    run = create(repo)
    with pytest.raises(WorkflowRepositoryError, match='idempotency_conflict'):
        create(repo, 8)
    for operation in (lambda: repo.current_steps(OWNER, run.workflow_id),
                      lambda: repo.get_dispatch(OWNER, run.workflow_id, 'n00', 1)):
        with pytest.raises(WorkflowRepositoryError, match='workflow_schema_unsupported'):
            operation()
    with repo.transaction(write=False) as conn, pytest.raises(WorkflowRepositoryError, match='workflow_schema_unsupported'):
        repo._snapshots(conn, (run.workflow_id,))
    from tests.test_workflow_repository import registered
    with pytest.raises(WorkflowRepositoryError, match='idempotency_conflict'):
        repo.create_or_get(OWNER, WORKSPACE, 'other', client_token='dag-token', definition=registered(), now=102)


@pytest.mark.parametrize('where', ['step', 'event', 'queue'])
def test_failure_rolls_back_entire_create(tmp_path, monkeypatch, where):
    repo, _, _ = routed(tmp_path)
    repo = WorkflowRepository(repo.db_path, dag_creation_enabled=True)
    def fail(*args, **kwargs):
        raise RuntimeError('injected')
    if where == 'step':
        original = repo._input_artifacts
        calls = 0
        def fail_step(*args, **kwargs):
            nonlocal calls
            calls += 1
            original(*args, **kwargs)
            if calls == 5:
                fail()
        monkeypatch.setattr(repo, '_input_artifacts', fail_step)
    else:
        monkeypatch.setattr(repo, '_event' if where == 'event' else '_refresh_owner_queue', fail)
    with pytest.raises(RuntimeError, match='injected'):
        create(repo)
    assert repo.find_dag_create(OWNER, 'dag-token') is None
    with repo.transaction(write=False) as conn:
        assert not conn.execute("SELECT 1 FROM workflow_steps WHERE workflow_id='dag-workflow'").fetchone()


def test_concurrent_original_writers_replay_one_graph_and_event(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    repo, _, _ = routed(tmp_path)
    barrier = Barrier(2)
    def writer(index):
        own = WorkflowRepository(repo.db_path, dag_creation_enabled=True)
        barrier.wait(timeout=10)
        return create(own, 32, workflow=f'racing-{index}')
    with ThreadPoolExecutor(max_workers=2) as pool:
        runs = list(pool.map(writer, range(2)))
    assert runs[0] == runs[1]
    with repo.transaction(write=False) as conn:
        assert conn.execute("SELECT count(*) FROM workflow_runs WHERE client_token='dag-token'").fetchone()[0] == 1
        assert conn.execute('SELECT count(*) FROM workflow_steps WHERE workflow_id=?', (runs[0].workflow_id,)).fetchone()[0] == 32
        assert conn.execute('SELECT count(*) FROM workflow_events WHERE workflow_id=?', (runs[0].workflow_id,)).fetchone()[0] == 1


def test_external_create_transaction_is_explicitly_unsupported(tmp_path):
    repo, _, _ = routed(tmp_path)
    repo = WorkflowRepository(repo.db_path, dag_creation_enabled=True)
    with repo.transaction() as conn:
        with pytest.raises(WorkflowRepositoryError, match='dag_external_transaction_unsupported'):
            repo.create_dag(OWNER, WORKSPACE, 'external', client_token='external', definition=graph(), now=103, connection=conn)
        assert not conn.execute("SELECT 1 FROM workflow_runs WHERE client_token='external'").fetchone()


def test_history_generation_pages_are_stable_and_validate_stale_contracts(tmp_path):
    repo, _, _ = routed(tmp_path)
    repo = WorkflowRepository(repo.db_path, dag_creation_enabled=True)
    run = create(repo, 9)
    with repo.transaction() as conn:
        row = dict(conn.execute("SELECT * FROM workflow_steps WHERE workflow_id=? AND step_key='n00'", (run.workflow_id,)).fetchone())
        conn.execute("UPDATE workflow_steps SET is_current=0 WHERE workflow_id=? AND step_key='n00'", (run.workflow_id,))
        row['generation'] = 2
        conn.execute('INSERT INTO workflow_steps(' + ','.join(row) + ') VALUES(' + ','.join('?' for _ in row) + ')', tuple(row.values()))
    first = repo.dag_steps(OWNER, run.workflow_id, history=True, limit=1)
    second = repo.dag_steps(OWNER, run.workflow_id, history=True, after=first.next_cursor, limit=1)
    assert [(item.step_key, item.generation) for item in first.steps + second.steps] == [('n00', 1), ('n00', 2)]
    with repo.transaction() as conn:
        conn.execute("UPDATE workflow_steps SET contract_snapshot=? WHERE workflow_id=? AND step_key='n00' AND generation=1", (b'{}', run.workflow_id))
    with pytest.raises(WorkflowRepositoryError, match='workflow_dag_step_closure'):
        repo.dag_steps(OWNER, run.workflow_id, history=True, limit=1)


def test_mixed_retention_and_capture_gc_preserve_dag_inputs_outputs_and_evidence(tmp_path):
    from hub.infrastructure.browser_capture_gc import BrowserCaptureGcRepository
    from hub.infrastructure.browser_repository import BrowserRepository
    from hub.infrastructure.command_repository import CommandRepository
    from hub.infrastructure.platform_retention import DAY_S, PlatformRetention
    from hub.infrastructure.workflow_inputs import WorkflowArtifactInputAuthorizer
    from hub.platform.artifacts import ArtifactStore
    from tests.test_workflow_dag_migration import inventory
    repo, artifacts, _ = routed(tmp_path)
    store = ArtifactStore(artifacts, clock=lambda: 0)
    refs = [store.put_bytes(OWNER, WORKSPACE, b'\x89PNG\r\n\x1a\n' + bytes([index])) for index in range(4)]
    data = definition([step('root')])
    data['steps'][0]['contract']['input_refs'] = [{'ref_key': 'source', 'kind': 'artifact',
        **{key: refs[0][key] for key in ('artifact_id', 'sha256', 'size')}}]
    repo = WorkflowRepository(repo.db_path, dag_creation_enabled=True,
        dag_input_authorizer=WorkflowArtifactInputAuthorizer(repo, store))
    run = repo.create_dag(OWNER, WORKSPACE, 'retained-dag', client_token='retained-dag', definition=parse(data), now=103)
    BrowserRepository(repo.db_path).init()
    CommandRepository(repo.db_path).init()
    with repo.transaction() as conn:
        output, evidence = refs[1:3]
        conn.execute('INSERT INTO workflow_artifact_refs VALUES(?,?,?,?,?,?,?,?,?)',
            (OWNER, WORKSPACE, run.workflow_id, 'root', 1, 'output:report', output['artifact_id'], output['sha256'], output['size']))
        conn.execute('INSERT INTO workflow_evidence VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
            (OWNER, WORKSPACE, run.workflow_id, 'root', 1, 'proof', 'fixture@1', 'b'*64, 'fixture', 'passed',
             evidence['artifact_id'], evidence['sha256'], evidence['size'], 'c'*64, 1, 103))
        for index, ref in enumerate(refs):
            conn.execute('INSERT INTO browser_artifact_tickets(ticket_id,token_digest,owner_id,workspace_id,run_id,node_id,'
                'command_id,content_type,max_bytes,expires_at,state,artifact_id,created_at,consumed_at) '
                "VALUES(?,?,?,?,?,?,?,'image/png',1024,1,'consumed',?,0,0)",
                (f'capture-{index}', b'fixture', OWNER, WORKSPACE, 'unused', 'unused', 'unused', ref['artifact_id']))
    before = inventory(repo.db_path)
    PlatformRetention(repo.db_path)(now=1000*DAY_S)
    gc = BrowserCaptureGcRepository(repo.db_path, artifacts)
    gc.init()
    assert gc.cleanup_expired(now=1000*DAY_S) == 1
    after = inventory(repo.db_path)
    for table in before:
        if table.startswith('workflow_'):
            assert after[table] == before[table], table
    for ref in refs[:3]:
        assert store.get(OWNER, WORKSPACE, ref['artifact_id']) is not None
    assert not (artifacts/refs[3]['artifact_id']).exists()
    assert repo.find_dag_create(OWNER, 'retained-dag') is not None
    snapshot = repo.dag_snapshot(OWNER, run.workflow_id)
    assert len(snapshot.steps[0].evidence) == len(snapshot.steps[0].outputs) == 1


@pytest.mark.parametrize('corrupt', ['missing', 'contract', 'kind', 'position'])
@pytest.mark.parametrize('reader', ['snapshot', 'current', 'history'])
def test_readers_validate_definition_step_closure(tmp_path, corrupt, reader):
    repo, _, _ = routed(tmp_path)
    repo = WorkflowRepository(repo.db_path, dag_creation_enabled=True)
    run = create(repo, 9)
    with repo.transaction() as conn:
        if corrupt == 'missing':
            conn.execute("DELETE FROM workflow_steps WHERE workflow_id=? AND step_key='n08'", (run.workflow_id,))
        else:
            sql, value = {'contract': ('contract_snapshot', b'{}'), 'kind': ('kind', 'validation'),
                          'position': ('position', 31)}[corrupt]
            conn.execute(f"UPDATE workflow_steps SET {sql}=? WHERE workflow_id=? AND step_key='n08'", (value, run.workflow_id))
    with pytest.raises(WorkflowRepositoryError, match='workflow_dag_step_'):
        if reader == 'snapshot':
            repo.dag_snapshot(OWNER, run.workflow_id)
        else:
            repo.dag_steps(OWNER, run.workflow_id, history=reader == 'history')


@pytest.mark.parametrize('helper', ['cancel', 'wake', 'stop', 'receive', 'source', 'evidence'])
def test_direct_legacy_helpers_reject_graph_before_side_effects(tmp_path, helper):
    from types import SimpleNamespace

    from hub.domain.workflow_control import WorkflowControlRequest
    from hub.infrastructure.artifact_input_repository import node_input_receipts_ready
    from hub.infrastructure.workflow_control_repository import WorkflowControlRepository
    from hub.infrastructure.workflow_delivery_repository import (
        WorkflowDeliveryRepository,
    )
    repo, _, _ = routed(tmp_path)
    repo = WorkflowRepository(repo.db_path, dag_creation_enabled=True)
    run = create(repo, 9)
    control = WorkflowControlRepository(repo)
    request = WorkflowControlRequest(OWNER, run.workflow_id, 'cancel', 1, 'helper-token')
    target = SimpleNamespace(binding=SimpleNamespace(owner_id=OWNER, workspace_id=WORKSPACE),
        workflow_id=run.workflow_id, step_key='n00', generation=1)
    with repo.transaction() as conn:
        row = conn.execute('SELECT * FROM workflow_runs WHERE workflow_id=?', (run.workflow_id,)).fetchone()
        operations = {
            'cancel': lambda: control._cancel(conn, row, 103, 30),
            'wake': lambda: control._wake(conn, request, 103, 'fixture'),
            'stop': lambda: control._stop_row(conn, row, 'n00', 1, 'fixture', 103, 30),
            'receive': lambda: node_input_receipts_ready(conn, owner=OWNER, workflow=run.workflow_id,
                generation=1, resolved=SimpleNamespace(contract=graph().steps[0].contract), target='node'),
            'source': lambda: WorkflowDeliveryRepository._source(conn, target),
            'evidence': lambda: WorkflowDeliveryRepository._evidence(conn, target, SimpleNamespace(evidence=None), None, 103),
        }
        if helper == 'receive':
            # The preparation readiness API now recognizes DAGs. An omitted
            # live time and malformed resolved value must still fail closed.
            assert operations[helper]() is False
        else:
            with pytest.raises(WorkflowRepositoryError, match='workflow_schema_unsupported'):
                operations[helper]()
        assert conn.execute('SELECT cancel_requested,revision FROM workflow_runs WHERE workflow_id=?', (run.workflow_id,)).fetchone()[:] == (0, 1)
        assert conn.execute('SELECT count(*) FROM workflow_stop_requests WHERE workflow_id=?', (run.workflow_id,)).fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM workflow_steps WHERE workflow_id=? AND state<>'pending'", (run.workflow_id,)).fetchone()[0] == 0


@pytest.mark.parametrize('corrupt', ['version', 'digest', 'request', 'inbox_fk'])
def test_backup_refuses_corrupt_graph_identity_or_inbox_closure(tmp_path, corrupt):
    from hub.infrastructure.platform_backup import BackupError, PlatformBackupService
    repo, artifacts, _ = routed(tmp_path)
    repo = WorkflowRepository(repo.db_path, dag_creation_enabled=True)
    run = create(repo, 9)
    with repo.transaction() as conn:
        if corrupt == 'inbox_fk':
            # Simulate damage from an old writer that did not enable FK checks.
            pass
        else:
            column, value = {'version': ('workflow_definition_version', 1), 'digest': ('definition_digest', 'a'*64),
                             'request': ('request_digest', 'a'*64)}[corrupt]
            conn.execute(f'UPDATE workflow_runs SET {column}=? WHERE workflow_id=?', (value, run.workflow_id))
    if corrupt == 'inbox_fk':
        import sqlite3
        with sqlite3.connect(repo.db_path) as conn:
            conn.execute('INSERT INTO workflow_workbench_state_entries VALUES(?,?,?,?,?,?,?,?)',
                (OWNER, run.workflow_id, 'n00', 1, 999, 'pending', 'failed', 103))
    with pytest.raises(BackupError):
        PlatformBackupService().create_backup(repo.db_path, artifacts, tmp_path/'corrupt-backup')


def test_backup_restore_remains_frozen_and_recoverable(tmp_path):
    from hub.infrastructure.platform_backup import PlatformBackupService
    repo, artifacts, _ = routed(tmp_path)
    repo = WorkflowRepository(repo.db_path, dag_creation_enabled=True)
    run = create(repo, 32)
    receipt = repo.find_dag_create(OWNER, 'dag-token')
    original = repo.dag_snapshot(OWNER, run.workflow_id)
    backup = PlatformBackupService()
    backup.create_backup(repo.db_path, artifacts, tmp_path/'mixed-backup')
    backup.restore_backup(tmp_path/'mixed-backup', tmp_path/'restored')
    restored = WorkflowRepository(tmp_path/'restored'/'platform.db')
    restored.init()
    assert restored.find_dag_create(OWNER, 'dag-token') == receipt
    recovered = restored.dag_snapshot(OWNER, run.workflow_id)
    assert recovered.steps == original.steps and recovered.definition == original.definition
    assert recovered.admission_mode == 'frozen'
    assert create(restored, 32, workflow='lost-response-id') == run


def test_readonly_recovery_after_revocation_and_gate_close(tmp_path):
    from hub.infrastructure.workflow_inputs import WorkflowArtifactInputAuthorizer
    from hub.platform.artifacts import ArtifactStore
    repo, artifacts, artifact = routed(tmp_path)
    data = definition([step('root')])
    data['steps'][0]['contract']['input_refs'] = [{'ref_key': 'source', 'kind': 'artifact',
        **{key: artifact[key] for key in ('artifact_id', 'sha256', 'size')}}]
    dag = parse(data)
    with pytest.raises(WorkflowRepositoryError, match='reference_forbidden'):
        WorkflowRepository(repo.db_path, dag_creation_enabled=True).create_dag(OWNER, WORKSPACE, 'with-input',
            client_token='with-input', definition=dag, now=102)
    repo = WorkflowRepository(repo.db_path, dag_creation_enabled=True,
        dag_input_authorizer=WorkflowArtifactInputAuthorizer(repo, ArtifactStore(artifacts)))
    run = repo.create_dag(OWNER, WORKSPACE, 'with-input', client_token='with-input', definition=dag, now=102)
    receipt = repo.find_dag_create(OWNER, 'with-input')
    with repo.transaction() as conn:
        conn.execute("UPDATE workflow_schema_meta SET admission_mode='frozen'")
        conn.execute('UPDATE workspaces SET enabled=0 WHERE owner_id=? AND workspace_id=?', (OWNER, WORKSPACE))
    closed = WorkflowRepository(repo.db_path)
    assert closed.create_dag(OWNER, WORKSPACE, 'ignored', client_token='with-input', definition=dag, now=103) == run
    assert closed.find_dag_create(OWNER, 'with-input') == receipt
    assert closed.dag_snapshot(OWNER, run.workflow_id).steps


def test_receipt_integrity_and_history_cursor(tmp_path):
    repo, _, _ = routed(tmp_path)
    repo = WorkflowRepository(repo.db_path, dag_creation_enabled=True)
    run = create(repo, 32)
    seen, cursor = [], None
    while True:
        page = repo.dag_steps(OWNER, run.workflow_id, history=True, after=cursor, limit=7)
        seen.extend((item.step_key, item.generation) for item in page.steps)
        if page.next_cursor is None:
            break
        assert page.next_cursor != cursor
        cursor = page.next_cursor
    assert len(seen) == len(set(seen)) == 32
    with repo.transaction() as conn:
        conn.execute("UPDATE workflow_runs SET request_digest=? WHERE workflow_id=?", ('a'*64, run.workflow_id))
    with pytest.raises(WorkflowRepositoryError, match='workflow_schema_discriminator'):
        repo.find_dag_create(OWNER, 'dag-token')


def test_receipt_does_not_reclassify_corrupt_graph_as_v1(tmp_path):
    repo, _, _ = routed(tmp_path)
    repo = WorkflowRepository(repo.db_path, dag_creation_enabled=True)
    run = create(repo, 1)
    with repo.transaction() as conn:
        conn.execute('UPDATE workflow_runs SET workflow_definition_version=1 WHERE workflow_id=?', (run.workflow_id,))
    with pytest.raises(WorkflowRepositoryError, match='workflow_schema_discriminator'):
        repo.find_dag_create(OWNER, 'dag-token')


@pytest.mark.parametrize('kind,count', [('evidence', 33), ('output', 17)])
def test_snapshot_fact_overflow_is_explicit(tmp_path, kind, count):
    repo, _, artifact = routed(tmp_path)
    repo = WorkflowRepository(repo.db_path, dag_creation_enabled=True)
    run = create(repo, 1)
    with repo.transaction() as conn:
        for index in range(count):
            if kind == 'evidence':
                conn.execute('INSERT INTO workflow_evidence VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (OWNER, WORKSPACE, run.workflow_id, 'n00', 1, f'proof-{index:02}', 'fixture@1', 'b'*64,
                     'fixture', 'passed', artifact['artifact_id'], artifact['sha256'], artifact['size'], 'c'*64, 1, 103))
            else:
                conn.execute('INSERT INTO workflow_artifact_refs VALUES(?,?,?,?,?,?,?,?,?)',
                    (OWNER, WORKSPACE, run.workflow_id, 'n00', 1, f'output:report-{index:02}',
                     artifact['artifact_id'], artifact['sha256'], artifact['size']))
    with pytest.raises(WorkflowRepositoryError, match='workflow_dag_fact_limit'):
        repo.dag_snapshot(OWNER, run.workflow_id)


def test_operator_reads_dag_but_controls_still_reject_before_receipt(tmp_path):
    from hub.domain.workflow_control import WorkflowControlRequest
    from hub.domain.workflow_records import CoordinatorClaim
    from hub.infrastructure.workflow_budget import WorkflowBudgetRepository
    from hub.infrastructure.workflow_control_repository import WorkflowControlRepository
    from hub.infrastructure.workflow_operator_repository import (
        WorkflowOperatorRepository,
    )
    repo, _, _ = routed(tmp_path)
    repo = WorkflowRepository(repo.db_path, dag_creation_enabled=True)
    run = create(repo, 32)
    operator = WorkflowOperatorRepository(repo, None)
    summaries = operator.list(OWNER, limit=100)['workflows']
    dag_summary = next(item for item in summaries if item['workflow_id'] == run.workflow_id)
    assert dag_summary['workflow_definition_version'] == 2
    assert dag_summary['execution_supported'] is False and dag_summary['operations_supported'] is False
    detail = operator.detail(OWNER, run.workflow_id)
    assert detail['workflow_definition_version'] == 2
    assert len(detail['steps']) == 32 and len(detail['budget']) == 32
    assert operator.events(OWNER, run.workflow_id)['events']
    request = WorkflowControlRequest(OWNER, run.workflow_id, 'pause', 1, 'control-token')
    operations = [lambda: WorkflowControlRepository(repo).control(request, now=103),
        lambda: repo.refresh_projection(CoordinatorClaim(OWNER, WORKSPACE, run.workflow_id, 'worker', 1, 200), expected_revision=1, now=103)]
    for operation in operations:
        with pytest.raises(WorkflowRepositoryError, match='workflow_schema_unsupported'):
            operation()
    with repo.transaction() as conn:
        with pytest.raises(WorkflowRepositoryError, match='workflow_schema_unsupported'):
            WorkflowBudgetRepository(repo)._project(conn, OWNER, run.workflow_id, 'n00', 1, 103)
        assert conn.execute('SELECT count(*) FROM workflow_operations WHERE workflow_id=?', (run.workflow_id,)).fetchone()[0] == 0


@pytest.mark.parametrize('binding', [None, {}, object()])
def test_executor_rejects_invalid_binding_before_dag_token_read(binding):
    from hub.application.workflow_dispatch import WorkflowDispatchError
    from hub.infrastructure.workflow_run_executor import RunStepExecutor

    executor = RunStepExecutor(None, None, clock=lambda: 100)
    with pytest.raises(WorkflowDispatchError, match='dispatch_conflict'):
        executor._inspect(binding)


@pytest.mark.parametrize('mutation', ['revision_bool', 'budget_float', 'nested_revision_bool',
                                      'step_key_subclass', 'missing_nested_field', 'missing_snapshot'])
def test_create_rejects_forged_definition_before_any_write(tmp_path, mutation):
    repo, _, _ = routed(tmp_path)
    repo = WorkflowRepository(repo.db_path, dag_creation_enabled=True)
    value = graph(1)
    if mutation == 'revision_bool':
        object.__setattr__(value, 'revision', True)
    elif mutation == 'budget_float':
        object.__setattr__(value.budget, 'max_tokens', float(value.budget.max_tokens))
    elif mutation == 'nested_revision_bool':
        object.__setattr__(value.steps[0].contract.policy_ref, 'revision', True)
    elif mutation == 'step_key_subclass':
        class Alias(str):
            pass
        object.__setattr__(value.steps[0], 'step_key', Alias(value.steps[0].step_key))
    elif mutation == 'missing_nested_field':
        object.__delattr__(value.steps[0].contract.policy_ref, 'id')
    else:
        object.__delattr__(value, 'snapshot')
    with repo.transaction(write=False) as connection:
        before = tuple(connection.iterdump())
    with pytest.raises(WorkflowRepositoryError, match='^invalid_dag_definition$'):
        repo.create_dag(OWNER, WORKSPACE, 'forged', client_token='forged', definition=value, now=102)
    with repo.transaction(write=False) as connection:
        assert tuple(connection.iterdump()) == before


@pytest.mark.parametrize('case_sensitive', [0, 1])
def test_compact_snapshot_rejects_output_namespace_case_alias(tmp_path, case_sensitive):
    repo, _, artifact = routed(tmp_path)
    repo = WorkflowRepository(repo.db_path, dag_creation_enabled=True)
    run = create(repo, 1)
    with repo.transaction() as connection:
        connection.execute('INSERT INTO workflow_artifact_refs VALUES(?,?,?,?,?,?,?,?,?)',
            (OWNER, WORKSPACE, run.workflow_id, 'n00', 1, 'OUTPUT:report',
             artifact['artifact_id'], artifact['sha256'], artifact['size']))
        connection.execute(f'PRAGMA case_sensitive_like={case_sensitive}')
        from hub.infrastructure.workflow_dag_repository import WorkflowDagRepository
        current = WorkflowDagRepository._current_steps(connection, OWNER, run.workflow_id, graph(1))
        with pytest.raises(WorkflowRepositoryError, match='^workflow_dag_fact_invalid$'):
            WorkflowDagRepository._attach_facts(connection, OWNER, run.workflow_id, current)
