"""Original Task lease denial until a real hard-budget implementation exists.

Historical fixture writes below model old retained records only. They never
call, patch or register an executable permit in current production code.
"""
import inspect
import sqlite3
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest

from fleet_core.delegation import (
    DelegationBudget,
    DelegationError,
    DelegationGrant,
    parse_delegation_request,
)
from hub.infrastructure.agent_delegation_repository import (
    AgentDelegationRepository,
    DelegationAgentRegistration,
    DelegationSource,
    DispatchAuthorityObservation,
)
from hub.infrastructure.task_repository import SqliteTaskRepository, _audit, _iso

OWNER = 'execution-owner@example.test'
NOW = 1796173323
BUDGET = DelegationBudget(100, 10, 100)


def seed_historical_dispatched_task(db_path, receipt, *, now, runner_id='historical-runner', lease_ttl_s=120):
    """Faithfully seed one pre-guard Task/lease/dispatch; never authorize a run.

    The actual attempt and nonce are generated independently from the original
    creation receipt. Only tests of retained old data may use this fixture.
    """
    attempt, nonce = uuid.uuid4().hex, uuid.uuid4().hex
    with sqlite3.connect(db_path) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute('PRAGMA foreign_keys=ON')
        connection.execute('BEGIN IMMEDIATE')
        task = connection.execute('SELECT * FROM tasks WHERE task_id=?', (receipt.child_task_ref,)).fetchone()
        row = connection.execute('SELECT * FROM agent_delegations WHERE operation_ref=?',
            (receipt.operation_ref,)).fetchone()
        assert task is not None and row is not None
        assert task['state'] == 'queued' and task['attempt_id'] == receipt.child_attempt_ref
        assert row['child_task_ref'] == task['task_id'] and row['dispatched_attempt_ref'] is None
        assert connection.execute('SELECT 1 FROM leases WHERE task_id=?', (task['task_id'],)).fetchone() is None
        assert connection.execute('SELECT 1 FROM results WHERE task_id=?', (task['task_id'],)).fetchone() is None
        connection.execute("UPDATE tasks SET state='leased',attempt_id=? WHERE task_id=?", (attempt, task['task_id']))
        connection.execute('INSERT INTO leases(attempt_id,task_id,runner_id,nonce,leased_at,expires_at) VALUES(?,?,?,?,?,?)',
            (attempt, task['task_id'], runner_id, nonce, _iso(now), _iso(now + lease_ttl_s)))
        assert connection.execute('UPDATE agent_delegations SET dispatched_attempt_ref=? '
            'WHERE operation_ref=? AND dispatched_attempt_ref IS NULL', (attempt, receipt.operation_ref)).rowcount == 1
        _audit(connection, runner_id, 'lease_task', task['task_id'], {'attempt_id': attempt}, now)
        assert connection.execute('PRAGMA foreign_key_check').fetchall() == []
    return {**dict(task), 'state': 'leased', 'attempt_id': attempt, 'nonce': nonce,
        'lease_expires_at': _iso(now + lease_ttl_s)}


def snapshot_without_scan_hints(path):
    """Include all persistent schema/data except the preexisting cursor hint."""
    with sqlite3.connect(path) as connection:
        schema = tuple(connection.execute('SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY name'))
        tables = {}
        for name, in connection.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"):
            values = connection.execute('SELECT * FROM "' + name.replace('"', '""') + '"').fetchall()
            if name == 'task_repository_meta':
                values = [row for row in values if not row[0].startswith('task_lease_scan_v1:')]
            tables[name] = tuple(sorted(values, key=repr))
        return schema, tables


@pytest.fixture
def admission_store(tmp_path):
    path = tmp_path / 'fleet.db'
    tasks = SqliteTaskRepository(path)
    tasks.init()
    repo = AgentDelegationRepository(path, clock=lambda: NOW)
    repo.migrate(enabled=True, backup_root=tmp_path / 'prebackup')
    source = DelegationAgentRegistration('source', OWNER, 'workspace', 'task', 1,
        'source-machine', 'codex', 'project')
    repo.register_agent(source)
    repo.register_agent(replace(source, agent_ref='target', machine='child-machine'))
    grant = DelegationGrant('grant', OWNER, 'source', 'target', 'workspace', 'delegate', 1, NOW + 600)
    repo.put_grant(grant)
    identity = new_root(repo, tasks)
    return repo, tasks, identity, grant


def new_root(repo, tasks):
    parent, _ = tasks.create_task(machine='source-machine', agent_type='codex', project='project',
        instruction='ordinary root', requested_by=OWNER, now=NOW)
    lease = tasks.lease_task(machine='source-machine', runner_id='source-runner', now=NOW)
    assert lease['task_id'] == parent['task_id']
    source = DelegationSource(OWNER, 'source', parent['task_id'], lease['attempt_id'])
    repo.initialize_root(source, workspace_id='workspace', trace_id='trace-' + parent['task_id'], budget=BUDGET)
    return source


def child_request(source, token='one', *, target='target'):
    return parse_delegation_request({'client_token': token, 'source_ref': source.agent_ref, 'target_ref': target,
        'parent_task_ref': source.task_ref, 'instruction': 'bounded review', 'artifact_refs': [],
        'max_budget': {'max_tokens': 1, 'max_model_requests': 1, 'max_active_seconds': 1}})


def add_children(store, count, *, target='target'):
    repo, tasks, _, _ = store
    receipts = []
    for index in range(count):
        if index % 10 == 0:
            source = new_root(repo, tasks)
        receipt, _ = repo.submit_task(child_request(source, str(index), target=target),
            source=source, task_repository=tasks)
        receipts.append(receipt)
    return receipts


def observe_guard(monkeypatch):
    checked = []
    original = AgentDelegationRepository.task_dispatch_allowed

    def observe(connection, task, *, now):
        checked.append(task['task_id'])
        return original(connection, task, now=now)

    monkeypatch.setattr(AgentDelegationRepository, 'task_dispatch_allowed', observe)
    return checked


def test_valid_original_authority_still_cannot_lease_without_implemented_budget_boundary(admission_store):
    repo, tasks, source, _ = admission_store
    request = child_request(source)
    receipt, _ = repo.submit_task(request, source=source, task_repository=tasks)
    with sqlite3.connect(repo.db_path) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute('BEGIN IMMEDIATE')
        task = connection.execute('SELECT * FROM tasks WHERE task_id=?', (receipt.child_task_ref,)).fetchone()
        delegation = connection.execute('SELECT * FROM agent_delegations WHERE operation_ref=?',
            (receipt.operation_ref,)).fetchone()
        # Prove this is valid original authority, not a revoked/invalid fixture.
        AgentDelegationRepository._dispatch_admission(connection, delegation, task, NOW + 1)
    before = snapshot_without_scan_hints(repo.db_path)
    assert tasks.lease_task(machine='child-machine', runner_id='current-runner', now=NOW + 1) is None
    assert snapshot_without_scan_hints(repo.db_path) == before
    assert repo.find_original(request, source=source) == receipt
    assert repo.budget(source)['held'] == DelegationBudget(1, 1, 1)


@pytest.mark.parametrize('claim', [
    {'hard_budget_supported': True},
    {'capabilities': {'delegation_execution': True, 'hard_budget_enforced': True}},
    {'adapter_ref': 'codex', 'adapter_revision': 1, 'implementation_digest': 'a' * 64},
    {'engine_version': 'trusted', 'provider_requests_enforced': True, 'tokens_enforced': True},
])
def test_node_claims_cannot_change_original_guard(admission_store, claim):
    repo, tasks, source, _ = admission_store
    receipt, _ = repo.submit_task(child_request(source), source=source, task_repository=tasks)
    before = snapshot_without_scan_hints(repo.db_path)
    with sqlite3.connect(repo.db_path) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute('BEGIN IMMEDIATE')
        task = dict(connection.execute('SELECT * FROM tasks WHERE task_id=?', (receipt.child_task_ref,)).fetchone())
        assert AgentDelegationRepository.task_dispatch_allowed(connection, {**task, **claim}, now=NOW + 1) is False
    assert snapshot_without_scan_hints(repo.db_path) == before


def test_original_guard_api_accepts_no_registry_capability_or_callback(admission_store):
    repo, tasks, source, _ = admission_store
    assert tuple(inspect.signature(AgentDelegationRepository.task_dispatch_allowed).parameters) == ('connection', 'task', 'now')
    receipt, _ = repo.submit_task(child_request(source), source=source, task_repository=tasks)
    with sqlite3.connect(repo.db_path) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute('BEGIN IMMEDIATE')
        task = connection.execute('SELECT * FROM tasks WHERE task_id=?', (receipt.child_task_ref,)).fetchone()
        for field in ('execution_registry', 'capabilities', 'permit'):
            with pytest.raises(TypeError):
                AgentDelegationRepository.task_dispatch_allowed(connection, task, now=NOW, **{field: True})


@pytest.mark.parametrize('mutation', ['none', 'revoke', 'parent_cancel', 'target_revision', 'reservation', 'budget'])
def test_original_authority_checks_run_before_fixed_denial(admission_store, monkeypatch, mutation):
    repo, tasks, source, grant = admission_store
    receipt, _ = repo.submit_task(child_request(source), source=source, task_repository=tasks)
    if mutation == 'revoke':
        repo.revoke_grant(OWNER, grant.grant_id, expected_revision=1)
    elif mutation == 'parent_cancel':
        tasks.cancel_task(source.task_ref, OWNER, now=NOW + 1)
    elif mutation in ('target_revision', 'reservation', 'budget'):
        with sqlite3.connect(repo.db_path) as connection:
            if mutation == 'target_revision':
                connection.execute("UPDATE agent_delegation_agents SET revision=2 WHERE agent_ref='target'")
            elif mutation == 'reservation':
                connection.execute('UPDATE agent_delegation_reservations SET tokens=2 WHERE operation_ref=?',
                    (receipt.operation_ref,))
            else:
                connection.execute('UPDATE agent_delegation_budget_accounts SET limit_tokens=2 WHERE task_ref=?',
                    (receipt.child_task_ref,))
    checked, admitted = [], []
    original = AgentDelegationRepository._dispatch_admission

    def observe(connection, row, task, now):
        checked.append(task['task_id'])
        original(connection, row, task, now)
        admitted.append(task['task_id'])

    monkeypatch.setattr(AgentDelegationRepository, '_dispatch_admission', observe)
    before = snapshot_without_scan_hints(repo.db_path)
    assert tasks.lease_task(machine='child-machine', runner_id='runner', now=NOW + 2) is None
    assert checked == [receipt.child_task_ref]
    assert admitted == ([receipt.child_task_ref] if mutation == 'none' else [])
    assert snapshot_without_scan_hints(repo.db_path) == before


def test_seventy_valid_unsupported_children_allow_normal_work_after_bounded_restart_polls(admission_store, monkeypatch):
    repo, tasks, _, _ = admission_store
    receipts = add_children(admission_store, 70)
    normal, _ = tasks.create_task(machine='child-machine', agent_type='codex', project='project',
        instruction='normal behind unsupported children', requested_by=OWNER, now=NOW + 1)
    before = snapshot_without_scan_hints(repo.db_path)
    checked = observe_guard(monkeypatch)
    all_checked = []
    for poll in range(3):
        checked.clear()
        lease = tasks.lease_task(machine='child-machine', runner_id='runner', now=NOW + 2)
        assert len(checked) <= 32 and len(checked) == len(set(checked))
        all_checked.extend(checked)
        if poll < 2:
            assert lease is None
            assert snapshot_without_scan_hints(repo.db_path) == before
            tasks = SqliteTaskRepository(repo.db_path)
            tasks.init()
        else:
            assert lease['task_id'] == normal['task_id']
    assert len(all_checked) == 71 == len(set(all_checked))
    assert set(all_checked) == {receipt.child_task_ref for receipt in receipts} | {normal['task_id']}
    assert all(tasks.get_task(receipt.child_task_ref)['state'] == 'queued' for receipt in receipts)
    after = snapshot_without_scan_hints(repo.db_path)[1]
    assert {key: value for key, value in before[1].items() if key.startswith('agent_delegation_')} == {
        key: value for key, value in after.items() if key.startswith('agent_delegation_')}
    with sqlite3.connect(repo.db_path) as connection:
        assert connection.execute('SELECT count(*) FROM agent_delegations WHERE dispatched_attempt_ref IS NOT NULL').fetchone()[0] == 0


@pytest.mark.parametrize('count', [5, 35])
def test_valid_unsupported_scan_wraps_without_duplicate_checks(admission_store, monkeypatch, count):
    repo, tasks, _, _ = admission_store
    receipts = add_children(admission_store, count)
    checked = observe_guard(monkeypatch)
    observed = set()
    before = snapshot_without_scan_hints(repo.db_path)
    for _ in range(3):
        checked.clear()
        assert tasks.lease_task(machine='child-machine', runner_id='runner', now=NOW + 1) is None
        assert len(checked) == min(32, count) == len(set(checked))
        observed.update(checked)
    assert observed == {receipt.child_task_ref for receipt in receipts}
    assert snapshot_without_scan_hints(repo.db_path) == before


def test_valid_unsupported_scan_progress_is_machine_scoped(admission_store, monkeypatch):
    repo, tasks, _, grant = admission_store
    repo.register_agent(DelegationAgentRegistration('other', OWNER, 'workspace', 'task', 1,
        'other-machine', 'codex', 'project'))
    repo.put_grant(replace(grant, grant_id='other-grant', target_agent_ref='other'))
    first = add_children(admission_store, 35)
    second = add_children(admission_store, 35, target='other')
    checked = observe_guard(monkeypatch)
    for machine, receipts in [('child-machine', first), ('other-machine', second)]:
        checked.clear()
        assert tasks.lease_task(machine=machine, runner_id='runner', now=NOW + 1) is None
        assert len(checked) == 32 and set(checked) <= {receipt.child_task_ref for receipt in receipts}
    for machine in ('child-machine', 'other-machine'):
        normal, _ = tasks.create_task(machine=machine, agent_type='codex', project='project',
            instruction='machine-local ordinary work', requested_by=OWNER, now=NOW + 1)
        checked.clear()
        assert tasks.lease_task(machine=machine, runner_id='runner', now=NOW + 2)['task_id'] == normal['task_id']
        assert len(checked) == 4


def test_concurrent_original_polls_lease_only_unique_ordinary_tasks(admission_store):
    repo, tasks, _, _ = admission_store
    receipts = add_children(admission_store, 2)
    ordinary = [tasks.create_task(machine='child-machine', agent_type='codex', project='project',
        instruction='ordinary ' + str(index), requested_by=OWNER, now=NOW + 1)[0] for index in range(2)]
    before = snapshot_without_scan_hints(repo.db_path)[1]
    barrier = threading.Barrier(2)

    def poll(index):
        barrier.wait()
        return SqliteTaskRepository(repo.db_path).lease_task(machine='child-machine',
            runner_id='runner-' + str(index), now=NOW + 2)

    with ThreadPoolExecutor(max_workers=2) as pool:
        leases = list(pool.map(poll, range(2)))
    assert {lease['task_id'] for lease in leases} == {task['task_id'] for task in ordinary}
    assert len({lease['attempt_id'] for lease in leases}) == 2
    assert all(tasks.get_task(receipt.child_task_ref)['attempt_id'] == receipt.child_attempt_ref for receipt in receipts)
    after = snapshot_without_scan_hints(repo.db_path)[1]
    assert {key: value for key, value in before.items() if key.startswith('agent_delegation_')} == {
        key: value for key, value in after.items() if key.startswith('agent_delegation_')}
    with sqlite3.connect(repo.db_path) as connection:
        assert connection.execute('SELECT count(*) FROM leases l JOIN agent_delegations d ON d.child_task_ref=l.task_id').fetchone()[0] == 0


@pytest.mark.parametrize('state', ['leased', 'expired', 'requeued', 'cancelled', 'succeeded', 'failed'])
def test_historical_unknown_execution_keeps_attempt_receipt_and_reservation(admission_store, state):
    repo, tasks, source, _ = admission_store
    request = child_request(source)
    receipt, _ = repo.submit_task(request, source=source, task_repository=tasks)
    old = seed_historical_dispatched_task(repo.db_path, receipt, now=NOW + 1, lease_ttl_s=1)
    if state == 'expired':
        tasks.expire_leases(now=NOW + 3)
    elif state == 'requeued':
        with sqlite3.connect(repo.db_path) as connection:
            connection.execute("UPDATE tasks SET state='queued' WHERE task_id=?", (receipt.child_task_ref,))
    elif state == 'cancelled':
        tasks.cancel_task(receipt.child_task_ref, OWNER, now=NOW + 2)
    elif state in ('succeeded', 'failed'):
        result = tasks.complete_task(attempt_id=old['attempt_id'], nonce=old['nonce'],
            exit_code=0 if state == 'succeeded' else 1, log_summary='historical terminal without provider usage',
            diff_stat='', duration_s=1, now=NOW + 2, machine='child-machine')
        assert result['state'] == state
    before = snapshot_without_scan_hints(repo.db_path)
    assert tasks.lease_task(machine='child-machine', runner_id='new-runner', now=NOW + 4) is None
    assert repo.release_unstarted(receipt.operation_ref, source=source) is False
    assert repo.find_original(request, source=source) == receipt
    assert repo.budget(source)['held'] == DelegationBudget(1, 1, 1)
    assert snapshot_without_scan_hints(repo.db_path) == before
    with sqlite3.connect(repo.db_path) as connection:
        assert connection.execute('SELECT dispatched_attempt_ref FROM agent_delegations WHERE operation_ref=?',
            (receipt.operation_ref,)).fetchone()[0] == old['attempt_id']


def test_original_unstarted_release_and_receipt_survive_guard_and_restart(admission_store):
    repo, tasks, source, _ = admission_store
    request = child_request(source)
    receipt, _ = repo.submit_task(request, source=source, task_repository=tasks)
    tasks.cancel_task(receipt.child_task_ref, OWNER, now=NOW + 1)
    assert repo.release_unstarted(receipt.operation_ref, source=source) is True
    before = snapshot_without_scan_hints(repo.db_path)
    with sqlite3.connect(repo.db_path) as connection:
        evidence = connection.execute('SELECT state,evidence_ref FROM agent_delegation_reservations WHERE operation_ref=?',
            (receipt.operation_ref,)).fetchone()
    assert evidence == ('released', 'task_cancelled_unstarted:' + receipt.child_task_ref + ':' + receipt.child_attempt_ref)
    repo = AgentDelegationRepository(repo.db_path, clock=lambda: NOW)
    tasks = SqliteTaskRepository(repo.db_path)
    tasks.init()
    assert tasks.lease_task(machine='child-machine', runner_id='runner', now=NOW + 2) is None
    assert repo.release_unstarted(receipt.operation_ref, source=source) is False
    assert repo.find_original(request, source=source) == receipt
    assert repo.budget(source)['held'] == repo.budget(source)['spent'] == DelegationBudget(0, 0, 0)
    assert snapshot_without_scan_hints(repo.db_path) == before


def test_guard_requires_original_transaction_and_rejects_reserved_namespace_orphan(admission_store):
    repo, tasks, source, _ = admission_store
    receipt, _ = repo.submit_task(child_request(source), source=source, task_repository=tasks)
    with sqlite3.connect(repo.db_path) as connection:
        connection.row_factory = sqlite3.Row
        task = dict(connection.execute('SELECT * FROM tasks WHERE task_id=?', (receipt.child_task_ref,)).fetchone())
        with pytest.raises(DelegationError, match='delegation_task_atomicity_unavailable'):
            AgentDelegationRepository.task_dispatch_allowed(connection, task, now=NOW)
        connection.execute('BEGIN IMMEDIATE')
        assert AgentDelegationRepository.task_dispatch_allowed(connection,
            {**task, 'task_id': 'orphan', 'client_token': 'delegation_orphan'}, now=NOW) is False
        assert AgentDelegationRepository.task_dispatch_allowed(connection,
            {**task, 'task_id': 'ordinary', 'client_token': None}, now=NOW) is True


def _external_read_transaction(path):
    connection = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True,
        isolation_level=None)
    connection.row_factory = sqlite3.Row
    connection.execute('PRAGMA foreign_keys=ON')
    connection.execute('PRAGMA query_only=ON')
    connection.execute('BEGIN')
    return connection


def _temp_shadow_read_transaction(path, task_ref, operation_ref):
    """Create TEMP shadows before toggling query_only and starting the read."""
    connection = sqlite3.connect(path.resolve().as_uri() + '?mode=rw', uri=True,
        isolation_level=None)
    connection.row_factory = sqlite3.Row
    connection.execute('PRAGMA foreign_keys=OFF')
    connection.execute('PRAGMA query_only=OFF')
    connection.execute('CREATE TEMP TABLE tasks AS SELECT * FROM main.tasks WHERE task_id=?',
        (task_ref,))
    connection.execute('CREATE TEMP TABLE agent_delegations AS '
        'SELECT * FROM main.agent_delegations WHERE operation_ref=?', (operation_ref,))
    connection.execute("UPDATE temp.tasks SET client_token='delegation_shadowed_task'")
    connection.execute("UPDATE temp.agent_delegations SET owner_id='shadowed-owner@example.test'")
    connection.execute('PRAGMA foreign_keys=ON')
    # The table shadow exists before the transaction begins.  query_only does
    # not make TEMP schema contents safe to consume, so the reader must reject
    # the connection based on the nonempty TEMP catalog itself.
    connection.execute('PRAGMA query_only=ON')
    connection.execute('BEGIN')
    return connection


def test_dispatch_authority_observation_is_immutable_fixed_deny_and_repeatable(admission_store):
    repo, tasks, source, _ = admission_store
    receipt, _ = repo.submit_task(child_request(source), source=source, task_repository=tasks)
    with repo._transaction(read_only=True) as connection:
        task = connection.execute('SELECT * FROM tasks WHERE task_id=?',
            (receipt.child_task_ref,)).fetchone()
        first = repo.observe_task_dispatch_authority(connection, task, now=NOW + 1)
        second = repo.observe_task_dispatch_authority(connection, task, now=NOW + 1)
        assert type(first) is DispatchAuthorityObservation
        assert first == second
        assert first.task_ref == receipt.child_task_ref
        assert first.operation_ref == receipt.operation_ref
        assert first.delegated is True
        assert first.authority_valid is True
        assert first.execution_supported is False
        assert first.dispatch_allowed is False
        assert first.reason_code == 'delegation_execution_unsupported'
        assert first.reservation_held is True
        assert first.attempt_ref == receipt.child_attempt_ref
        assert first.dispatched_attempt_ref is None
        assert connection.in_transaction
        with pytest.raises((AttributeError, TypeError)):
            first.dispatch_allowed = True


def test_dispatch_authority_observation_performs_no_task_or_delegation_writes(admission_store):
    repo, tasks, source, _ = admission_store
    receipt, _ = repo.submit_task(child_request(source), source=source, task_repository=tasks)
    before = snapshot_without_scan_hints(repo.db_path)
    with repo._transaction(read_only=True) as connection:
        trace = []
        connection.set_trace_callback(trace.append)
        task = connection.execute('SELECT * FROM tasks WHERE task_id=?',
            (receipt.child_task_ref,)).fetchone()
        observation = repo.observe_task_dispatch_authority(connection, task, now=NOW + 1)
        assert observation.dispatch_allowed is False
        statements = [item.lstrip().upper() for item in trace]
        assert statements and all(item.startswith(('SELECT', 'PRAGMA')) for item in statements)
        assert not any(item.startswith(('INSERT', 'UPDATE', 'DELETE', 'CREATE', 'ALTER',
            'DROP', 'ATTACH', 'DETACH', 'VACUUM')) for item in statements)
    assert snapshot_without_scan_hints(repo.db_path) == before


def test_dispatch_authority_observation_accepts_caller_owned_read_only_transaction_without_ownership_side_effects(admission_store):
    repo, tasks, source, _ = admission_store
    receipt, _ = repo.submit_task(child_request(source), source=source, task_repository=tasks)
    before = snapshot_without_scan_hints(repo.db_path)
    connection = _external_read_transaction(repo.db_path)
    try:
        task = connection.execute('SELECT * FROM tasks WHERE task_id=?',
            (receipt.child_task_ref,)).fetchone()
        observation = repo.observe_task_dispatch_authority(connection, task, now=NOW + 1)
        assert observation.authority_valid is True
        assert observation.dispatch_allowed is False
        assert connection.in_transaction
        assert connection.execute('PRAGMA query_only').fetchone()[0] == 1
        # The reader neither commits nor closes a transaction owned by its caller.
        connection.execute('SELECT 1').fetchone()
    finally:
        connection.rollback()
        connection.close()
    assert snapshot_without_scan_hints(repo.db_path) == before


def test_dispatch_authority_observation_rejects_temp_shadow_catalog_with_read_only_trace(admission_store):
    repo, tasks, source, _ = admission_store
    receipt, _ = repo.submit_task(child_request(source), source=source, task_repository=tasks)
    task = tasks.get_task(receipt.child_task_ref)
    before = snapshot_without_scan_hints(repo.db_path)
    connection = _temp_shadow_read_transaction(repo.db_path, receipt.child_task_ref,
        receipt.operation_ref)
    trace = []
    connection.set_trace_callback(trace.append)
    try:
        assert connection.execute('SELECT client_token FROM temp.tasks').fetchone()[0] == 'delegation_shadowed_task'
        assert connection.execute('SELECT owner_id FROM temp.agent_delegations').fetchone()[0] == 'shadowed-owner@example.test'
        # SQLite resolves unqualified names against TEMP before main; a reader
        # that only checks PRAGMA database_list would consume these shadows.
        assert connection.execute('SELECT client_token FROM tasks').fetchone()[0] == 'delegation_shadowed_task'
        assert connection.execute('SELECT owner_id FROM agent_delegations').fetchone()[0] == 'shadowed-owner@example.test'
        with pytest.raises(DelegationError, match='delegation_task_atomicity_unavailable'):
            repo.observe_task_dispatch_authority(connection, task, now=NOW + 1)
        assert connection.in_transaction
        assert connection.execute('PRAGMA query_only').fetchone()[0] == 1
        assert connection.execute("SELECT count(*) FROM temp.sqlite_master").fetchone()[0] >= 2
        statements = [item.lstrip().upper() for item in trace]
        assert statements and all(item.startswith(('SELECT', 'PRAGMA')) for item in statements)
        assert not any(item.startswith(('INSERT', 'UPDATE', 'DELETE', 'CREATE', 'ALTER',
            'DROP', 'ATTACH', 'DETACH', 'VACUUM')) for item in statements)
    finally:
        connection.rollback()
        connection.close()
    assert snapshot_without_scan_hints(repo.db_path) == before


@pytest.mark.parametrize('stale_field,value', [
    ('owner_id', 'stale-owner@example.test'),
    ('workspace_id', 'stale-workspace'),
])
def test_dispatch_authority_observation_holds_reservation_on_stale_owner_or_workspace(
        admission_store, stale_field, value):
    repo, tasks, source, _ = admission_store
    receipt, _ = repo.submit_task(child_request(source), source=source, task_repository=tasks)
    with sqlite3.connect(repo.db_path) as connection:
        connection.execute('PRAGMA foreign_keys=OFF')
        connection.execute('UPDATE agent_delegation_task_scopes SET ' + stale_field + '=? '
            'WHERE task_ref=?', (value, receipt.child_task_ref))
    before = snapshot_without_scan_hints(repo.db_path)
    with repo._transaction(read_only=True) as connection:
        task = connection.execute('SELECT * FROM tasks WHERE task_id=?',
            (receipt.child_task_ref,)).fetchone()
        observation = repo.observe_task_dispatch_authority(connection, task, now=NOW + 1)
        assert observation.delegated is True
        assert observation.authority_valid is False
        assert observation.execution_supported is False
        assert observation.dispatch_allowed is False
        assert observation.reservation_held is True
        assert observation.reason_code == 'delegation_authority_changed'
    after = snapshot_without_scan_hints(repo.db_path)
    assert after == before
    with sqlite3.connect(repo.db_path) as connection:
        row = connection.execute('SELECT state FROM agent_delegation_reservations WHERE operation_ref=?',
            (receipt.operation_ref,)).fetchone()
        assert row[0] == 'held'


def test_dispatch_authority_observation_reports_historical_dispatched_attempt_as_unknown_held(
        admission_store):
    repo, tasks, source, _ = admission_store
    receipt, _ = repo.submit_task(child_request(source), source=source, task_repository=tasks)
    old = seed_historical_dispatched_task(repo.db_path, receipt, now=NOW + 1)
    before = snapshot_without_scan_hints(repo.db_path)
    connection = _external_read_transaction(repo.db_path)
    try:
        task = connection.execute('SELECT * FROM tasks WHERE task_id=?',
            (receipt.child_task_ref,)).fetchone()
        observation = repo.observe_task_dispatch_authority(connection, task, now=NOW + 2)
        assert observation.delegated is True
        assert observation.authority_valid is False
        assert observation.execution_supported is False
        assert observation.dispatch_allowed is False
        assert observation.reason_code == 'delegation_authority_changed'
        assert observation.reservation_held is True
        assert observation.attempt_ref == old['attempt_id']
        assert observation.dispatched_attempt_ref == old['attempt_id']
        assert connection.in_transaction
    finally:
        connection.rollback()
        connection.close()
    assert snapshot_without_scan_hints(repo.db_path) == before


@pytest.mark.parametrize('snapshot_kind', ['stale_attempt', 'forged_token'])
def test_dispatch_authority_observation_snapshot_mismatch_retains_persisted_held_and_attempts(
        admission_store, snapshot_kind):
    repo, tasks, source, _ = admission_store
    receipt, _ = repo.submit_task(child_request(source), source=source, task_repository=tasks)
    with repo._transaction(read_only=True) as connection:
        stale = dict(connection.execute('SELECT * FROM tasks WHERE task_id=?',
            (receipt.child_task_ref,)).fetchone())
    current = seed_historical_dispatched_task(repo.db_path, receipt, now=NOW + 1)
    before = snapshot_without_scan_hints(repo.db_path)
    connection = _external_read_transaction(repo.db_path)
    try:
        stored = dict(connection.execute('SELECT * FROM tasks WHERE task_id=?',
            (receipt.child_task_ref,)).fetchone())
        provided = (stale if snapshot_kind == 'stale_attempt' else
            {**stored, 'client_token': 'delegation_forged'})
        trace = []
        connection.set_trace_callback(trace.append)
        observation = repo.observe_task_dispatch_authority(connection, provided, now=NOW + 2)
        assert observation.delegated is True
        assert observation.operation_ref == receipt.operation_ref
        assert observation.authority_valid is False
        assert observation.execution_supported is False
        assert observation.dispatch_allowed is False
        assert observation.reason_code == 'delegation_task_snapshot_changed'
        assert observation.reservation_held is True
        assert observation.attempt_ref == current['attempt_id']
        assert observation.dispatched_attempt_ref == current['attempt_id']
        reservation = connection.execute('SELECT state,evidence_ref FROM agent_delegation_reservations '
            'WHERE operation_ref=?', (receipt.operation_ref,)).fetchone()
        assert tuple(reservation) == ('held', None)
        assert connection.in_transaction
        assert trace and all(item.lstrip().upper().startswith(('SELECT', 'PRAGMA')) for item in trace)
    finally:
        connection.rollback()
        connection.close()
    assert snapshot_without_scan_hints(repo.db_path) == before


def test_dispatch_authority_observation_rejects_forged_ordinary_snapshot(admission_store):
    repo, tasks, _source, _ = admission_store
    ordinary, _ = tasks.create_task(machine='child-machine', agent_type='codex', project='project',
        instruction='ordinary', requested_by=OWNER, now=NOW)
    forged = {**ordinary, 'client_token': 'delegation_forged'}
    before = snapshot_without_scan_hints(repo.db_path)
    with repo._transaction(read_only=True) as connection:
        observation = repo.observe_task_dispatch_authority(connection, forged, now=NOW + 1)
        assert observation.delegated is False
        assert observation.authority_valid is False
        assert observation.execution_supported is False
        assert observation.dispatch_allowed is False
        assert observation.reason_code == 'delegation_task_snapshot_changed'
        assert observation.operation_ref is None
        assert observation.reservation_held is False
        assert observation.attempt_ref == ordinary['attempt_id']
    assert snapshot_without_scan_hints(repo.db_path) == before


@pytest.mark.parametrize('field,value', [
    ('attempt_id', True),
    ('created_at', 1.0),
    ('expires_at', 1796173324.0),
    ('provider_account_id', object()),
])
def test_dispatch_authority_observation_rejects_non_exact_snapshot_scalar_types(
        admission_store, field, value):
    repo, tasks, source, _ = admission_store
    receipt, _ = repo.submit_task(child_request(source), source=source, task_repository=tasks)
    with repo._transaction(read_only=True) as connection:
        task = dict(connection.execute('SELECT * FROM tasks WHERE task_id=?',
            (receipt.child_task_ref,)).fetchone())
        task[field] = value
        observation = repo.observe_task_dispatch_authority(connection, task, now=NOW + 1)
        assert observation.authority_valid is False
        assert observation.execution_supported is False
        assert observation.dispatch_allowed is False
        assert observation.reason_code == 'delegation_task_snapshot_changed'


def test_dispatch_authority_observation_rejects_foreign_or_writable_handles(admission_store, tmp_path):
    repo, tasks, source, _ = admission_store
    receipt, _ = repo.submit_task(child_request(source), source=source, task_repository=tasks)
    with sqlite3.connect(repo.db_path, isolation_level=None) as writable:
        writable.row_factory = sqlite3.Row
        writable.execute('PRAGMA foreign_keys=ON')
        writable.execute('BEGIN')
        task = writable.execute('SELECT * FROM tasks WHERE task_id=?',
            (receipt.child_task_ref,)).fetchone()
        with pytest.raises(DelegationError, match='delegation_task_atomicity_unavailable'):
            repo.observe_task_dispatch_authority(writable, task, now=NOW + 1)
        assert writable.in_transaction

    foreign_path = tmp_path / 'foreign.db'
    foreign_tasks = SqliteTaskRepository(foreign_path)
    foreign_tasks.init()
    foreign_task, _ = foreign_tasks.create_task(machine='child-machine', agent_type='codex', project='project',
        instruction='foreign', requested_by=OWNER, now=NOW)
    foreign = _external_read_transaction(foreign_path)
    try:
        with pytest.raises(DelegationError, match='delegation_task_atomicity_unavailable'):
            repo.observe_task_dispatch_authority(foreign, foreign_task, now=NOW + 1)
        assert foreign.in_transaction
    finally:
        foreign.rollback()
        foreign.close()


@pytest.mark.parametrize('mutate', ['foreign_keys', 'query_only', 'attach', 'isolation'])
def test_dispatch_authority_observation_rejects_unsafe_read_transaction(admission_store, mutate):
    repo, tasks, source, _ = admission_store
    receipt, _ = repo.submit_task(child_request(source), source=source, task_repository=tasks)
    with repo._transaction(read_only=True) as connection:
        task = connection.execute('SELECT * FROM tasks WHERE task_id=?',
            (receipt.child_task_ref,)).fetchone()
        if mutate == 'foreign_keys':
            # SQLite does not allow changing foreign_keys during a transaction;
            # use a raw connection below to test the actual disabled pragma.
            connection.execute('ROLLBACK')
            connection.execute('PRAGMA foreign_keys=OFF')
            connection.execute('BEGIN')
        elif mutate == 'query_only':
            connection.execute('ROLLBACK')
            connection.execute('PRAGMA query_only=OFF')
            connection.execute('BEGIN')
        elif mutate == 'attach':
            connection.execute("ATTACH DATABASE ':memory:' AS other")
        elif mutate == 'isolation':
            connection.isolation_level = 'DEFERRED'
        with pytest.raises(DelegationError, match='delegation_task_atomicity_unavailable'):
            repo.observe_task_dispatch_authority(connection, task, now=NOW + 1)


@pytest.mark.parametrize('bad_task', [None, {}, {'task_id': 'only'}, {'task_id': 'x', 'extra': 1}])
def test_dispatch_authority_observation_rejects_untrusted_task_shape(admission_store, bad_task):
    repo, _tasks, _source, _ = admission_store
    with repo._transaction(read_only=True) as connection, pytest.raises(
            DelegationError, match='invalid_delegation_task'):
        repo.observe_task_dispatch_authority(connection, bad_task, now=NOW)


@pytest.mark.parametrize('bad_now', [True, 1.5, '1796173323', -1])
def test_dispatch_authority_observation_rejects_non_exact_clock(admission_store, bad_now):
    repo, tasks, source, _ = admission_store
    receipt, _ = repo.submit_task(child_request(source), source=source, task_repository=tasks)
    with repo._transaction(read_only=True) as connection:
        task = connection.execute('SELECT * FROM tasks WHERE task_id=?',
            (receipt.child_task_ref,)).fetchone()
        with pytest.raises(DelegationError, match='invalid_delegation_time'):
            repo.observe_task_dispatch_authority(connection, task, now=bad_now)


def test_dispatch_authority_observation_fails_closed_for_changed_snapshot_and_keeps_ordinary_dispatch(admission_store):
    repo, tasks, source, _ = admission_store
    receipt, _ = repo.submit_task(child_request(source), source=source, task_repository=tasks)
    with repo._transaction(read_only=True) as connection:
        task = dict(connection.execute('SELECT * FROM tasks WHERE task_id=?',
            (receipt.child_task_ref,)).fetchone())
        changed = {**task, 'client_token': 'delegation_forged'}
        observation = repo.observe_task_dispatch_authority(connection, changed, now=NOW + 1)
        assert observation.delegated is True
        assert observation.authority_valid is False
        assert observation.execution_supported is False
        assert observation.dispatch_allowed is False
        assert observation.reason_code == 'delegation_task_snapshot_changed'
        assert observation.operation_ref == receipt.operation_ref
        assert observation.reservation_held is True
        assert observation.attempt_ref == receipt.child_attempt_ref
        assert observation.dispatched_attempt_ref is None
        assert connection.execute('SELECT count(*) FROM agent_delegations').fetchone()[0] == 1
    # The separate original guard still allows ordinary tasks; the new reader
    # does not replace or broaden that existing Task dispatch decision.
    ordinary = {'task_id': 'ordinary', 'client_token': None}
    with repo._transaction(read_only=True) as connection:
        assert AgentDelegationRepository.task_dispatch_allowed(connection, ordinary, now=NOW + 1) is True
