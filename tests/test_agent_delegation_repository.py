"""Original Task-DB delegation persistence, rollback and authority race evidence."""
import hashlib
import json
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest

from fleet_core.delegation import DelegationBudget, DelegationError, DelegationGrant, parse_delegation_request
from hub.domain.delegation_execution import LegacyReleaseReceipt
from hub.infrastructure.agent_delegation_repository import (
    AgentDelegationRepository, DelegationAgentRegistration, DelegationSource,
)
from hub.infrastructure.task_repository import SqliteTaskRepository
from tests.test_delegation_execution_admission import seed_historical_dispatched_task

OWNER = 'owner@example.test'
NOW = 1796173323
BUDGET = DelegationBudget(100, 10, 100)


def dump(path):
    with sqlite3.connect(path) as connection:
        return '\n'.join(connection.iterdump())


def rows(path, table):
    with sqlite3.connect(path) as connection:
        connection.row_factory = sqlite3.Row
        return [dict(row) for row in connection.execute('SELECT * FROM ' + table)]


@pytest.fixture
def base(tmp_path):
    path = tmp_path / 'fleet.db'
    tasks = SqliteTaskRepository(path)
    tasks.init()
    return path, tasks


@pytest.fixture
def ready(base, tmp_path):
    path, tasks = base
    repo = AgentDelegationRepository(path, clock=lambda: NOW)
    assert repo.migrate(enabled=True, backup_root=tmp_path / 'prebackup')
    source = DelegationAgentRegistration('source', OWNER, 'workspace', 'task', 1,
        'source-machine', 'codex', 'project')
    target = replace(source, agent_ref='target', machine='child-machine')
    repo.register_agent(source)
    repo.register_agent(target)
    parent, _ = tasks.create_task(machine=source.machine, agent_type=source.agent_type,
        project=source.project, instruction='parent', requested_by=OWNER, now=NOW)
    lease = tasks.lease_task(machine=source.machine, runner_id='source-runner', now=NOW)
    identity = DelegationSource(OWNER, source.agent_ref, parent['task_id'], lease['attempt_id'])
    repo.initialize_root(identity, workspace_id='workspace', trace_id='trace', budget=BUDGET)
    grant = DelegationGrant('grant', OWNER, 'source', 'target', 'workspace', 'delegate', 1, NOW + 600)
    repo.put_grant(grant)
    return repo, tasks, identity, grant


def request(identity, token='one', **changes):
    raw = {'client_token': token, 'source_ref': identity.agent_ref, 'target_ref': 'target',
        'parent_task_ref': identity.task_ref, 'instruction': 'review only', 'artifact_refs': [],
        'max_budget': BUDGET.payload()}
    raw.update(changes)
    return parse_delegation_request(raw)


def test_new_module_red_contract():
    assert AgentDelegationRepository is not None


def test_constructor_and_disabled_missing_migration_do_no_io(tmp_path):
    repo = AgentDelegationRepository(tmp_path / 'missing.db')
    assert repo.migrate() is False
    assert list(tmp_path.iterdir()) == []


def test_explicit_migration_backs_up_whole_taskdb_and_repeats(base, tmp_path):
    path, tasks = base
    tasks.create_task(machine='m', agent_type='codex', project='p', instruction='keep', requested_by=OWNER)
    before = dump(path)
    repo = AgentDelegationRepository(path)
    with pytest.raises(DelegationError, match='delegation_backup_required'):
        repo.migrate(enabled=True)
    target = tmp_path / 'snapshot'
    assert repo.migrate(enabled=True, backup_root=target)
    assert dump(target / 'fleet.db') == before
    manifest = json.loads((target / 'manifest.json').read_text())
    assert manifest['sha256'] == hashlib.sha256((target / 'fleet.db').read_bytes()).hexdigest()
    assert manifest['integrity_check'] == 'ok' and manifest['foreign_key_check'] == []
    assert repo.migrate(enabled=True, backup_root=tmp_path / 'unused') is False
    assert not (tmp_path / 'unused').exists()
    tasks.init()


@pytest.mark.parametrize('mutation', [
    "INSERT INTO task_repository_meta VALUES('agent_delegation_schema','99')",
    "INSERT INTO task_repository_meta VALUES('agent_delegation_min_reader','1')",
    'CREATE TABLE agent_delegation_grants(owner_id TEXT)',
    'CREATE TABLE agent_delegation_future(value TEXT)',
])
def test_partial_future_installed_schema_refused_even_gate_off(base, tmp_path, mutation):
    path, tasks = base
    with sqlite3.connect(path) as connection:
        connection.execute(mutation)
    before = dump(path)
    repo = AgentDelegationRepository(path)
    for action in (lambda: repo.migrate(enabled=False), lambda: repo.migrate(enabled=True,
            backup_root=tmp_path / 'bad'), tasks.init):
        with pytest.raises(DelegationError, match='delegation_schema_unsupported'):
            action()
        assert dump(path) == before
    assert not (tmp_path / 'bad').exists()
    assert not list(tmp_path.glob('*.corrupt-*'))


def test_submit_commits_original_task_receipt_budget_trace_and_child_account(ready):
    repo, tasks, identity, _ = ready
    receipt, created = repo.submit_task(request(identity), source=identity, task_repository=tasks)
    assert created and receipt.delivery_channel == 'task'
    assert tasks.get_task(receipt.child_task_ref)['instruction'] == 'review only'
    assert repo.budget(identity) == {'limit': BUDGET, 'held': BUDGET, 'spent': DelegationBudget(0, 0, 0)}
    assert rows(repo.db_path, 'agent_delegation_trace_totals')[0]['children'] == 1
    child = DelegationSource(OWNER, 'target', receipt.child_task_ref, receipt.child_attempt_ref)
    assert repo.budget(child)['limit'] == BUDGET
    assert repo.find_original(request(identity), source=identity) == receipt


def test_receipt_first_after_revoke_cancel_and_restart(ready):
    repo, tasks, identity, grant = ready
    req = request(identity)
    receipt, _ = repo.submit_task(req, source=identity, task_repository=tasks)
    repo.revoke_grant(OWNER, grant.grant_id, expected_revision=1)
    tasks.cancel_task(identity.task_ref, OWNER, now=NOW)
    restarted = AgentDelegationRepository(repo.db_path, clock=lambda: NOW + 900)
    assert restarted.submit_task(req, source=identity, task_repository=tasks) == (receipt, False)
    assert len(rows(repo.db_path, 'agent_delegations')) == 1
    assert len(rows(repo.db_path, 'tasks')) == 2
    with pytest.raises(DelegationError, match='delegation_submission_conflict'):
        restarted.submit_task(request(identity, instruction='changed'), source=identity, task_repository=tasks)


@pytest.mark.parametrize('mutation,code', [
    ('budget', 'delegation_budget_required'), ('grant', 'delegation_grant_required'),
    ('source', 'delegation_forbidden'), ('target', 'delegation_forbidden'),
    ('cancel', 'delegation_parent_cancelled'), ('expiry', 'delegation_grant_expired'),
    ('native', 'delegation_native_unsupported'),
])
def test_current_authority_rechecked_without_side_effects(ready, mutation, code):
    repo, tasks, identity, grant = ready
    with sqlite3.connect(repo.db_path) as connection:
        if mutation == 'budget':
            connection.execute('DELETE FROM agent_delegation_budget_accounts WHERE task_ref=?', (identity.task_ref,))
        elif mutation == 'grant':
            connection.execute('DELETE FROM agent_delegation_grants')
        elif mutation in ('source', 'target'):
            connection.execute('UPDATE agent_delegation_agents SET active=0 WHERE agent_ref=?', (mutation,))
        elif mutation == 'native':
            connection.execute("UPDATE agent_delegation_agents SET kind='native' WHERE agent_ref='target'")
    if mutation == 'cancel':
        tasks.cancel_task(identity.task_ref, OWNER, now=NOW)
    if mutation == 'expiry':
        repo.clock = lambda: grant.expires_at
        with sqlite3.connect(repo.db_path) as connection:
            connection.execute("UPDATE leases SET expires_at='2099-01-01T00:00:00Z'")
    before = dump(repo.db_path)
    with pytest.raises(DelegationError, match=code):
        repo.submit_task(request(identity), source=identity, task_repository=tasks)
    assert dump(repo.db_path) == before


def test_task_creation_failure_rolls_back_all_new_state(ready, monkeypatch):
    repo, tasks, identity, _ = ready
    before = dump(repo.db_path)
    original = tasks.create_task
    def fail(**kwargs):
        original(**kwargs)
        raise RuntimeError('injected after original insert')
    monkeypatch.setattr(tasks, 'create_task', fail)
    with pytest.raises(RuntimeError, match='injected'):
        repo.submit_task(request(identity), source=identity, task_repository=tasks)
    assert dump(repo.db_path) == before


def test_two_connections_compete_for_one_finite_budget(ready):
    repo, tasks, identity, _ = ready
    barrier = threading.Barrier(2)
    def submit(number):
        worker = AgentDelegationRepository(repo.db_path, clock=lambda: NOW)
        barrier.wait()
        try:
            return worker.submit_task(request(identity, str(number)), source=identity, task_repository=tasks)[1]
        except DelegationError as error:
            return error.code
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(submit, range(2)))
    assert sorted(results, key=str) == sorted([True, 'delegation_budget_exceeded'], key=str)
    assert len(rows(repo.db_path, 'agent_delegations')) == 1
    assert rows(repo.db_path, 'agent_delegation_trace_totals')[0]['children'] == 1


def test_two_connections_compete_for_sixteenth_cumulative_child(ready):
    repo, tasks, identity, _ = ready
    with sqlite3.connect(repo.db_path) as connection:
        connection.execute('UPDATE agent_delegation_trace_totals SET children=15')
    barrier = threading.Barrier(2)
    def submit(number):
        barrier.wait()
        try:
            return AgentDelegationRepository(repo.db_path, clock=lambda: NOW).submit_task(
                request(identity, str(number), max_budget={'max_tokens': 1, 'max_model_requests': 1,
                    'max_active_seconds': 1}), source=identity, task_repository=tasks)[1]
        except DelegationError as error:
            return error.code
    with ThreadPoolExecutor(max_workers=2) as pool:
        result = list(pool.map(submit, range(2)))
    assert sorted(result, key=str) == sorted([True, 'delegation_children_exceeded'], key=str)
    assert rows(repo.db_path, 'agent_delegation_trace_totals')[0]['children'] == 16


@pytest.mark.parametrize('fence', ['revoke', 'cancel', 'expiry', 'source', 'target'])
def test_original_task_lease_fence_blocks_changed_delegation_without_starving_normal_queue(ready, fence):
    repo, tasks, identity, grant = ready
    receipt, _ = repo.submit_task(request(identity), source=identity, task_repository=tasks)
    if fence == 'revoke':
        repo.revoke_grant(OWNER, grant.grant_id, expected_revision=1)
    elif fence == 'cancel':
        tasks.cancel_task(identity.task_ref, OWNER, now=NOW)
    elif fence in ('source', 'target'):
        with sqlite3.connect(repo.db_path) as connection:
            connection.execute('UPDATE agent_delegation_agents SET revision=2 WHERE agent_ref=?', (fence,))
    normal, _ = tasks.create_task(machine='child-machine', agent_type='codex', project='project',
        instruction='normal', requested_by=OWNER, now=NOW + 1)
    leased = tasks.lease_task(machine='child-machine', runner_id='runner', now=NOW + (601 if fence == 'expiry' else 2))
    assert leased['task_id'] == normal['task_id']
    assert tasks.get_task(receipt.child_task_ref)['state'] == 'queued'
    assert repo.budget(identity)['held'] == BUDGET


def test_original_task_valid_authority_without_execution_support_keeps_original_attempt(ready):
    repo, tasks, identity, _ = ready
    receipt, _ = repo.submit_task(request(identity), source=identity, task_repository=tasks)
    leased = tasks.lease_task(machine='child-machine', runner_id='runner', now=NOW + 1)
    assert leased is None
    assert tasks.get_task(receipt.child_task_ref)['attempt_id'] == receipt.child_attempt_ref
    assert tasks.get_task(receipt.child_task_ref)['state'] == 'queued'
    assert rows(repo.db_path, 'agent_delegations')[0]['dispatched_attempt_ref'] is None
    assert repo.release_unstarted(receipt.operation_ref, source=identity) is False
    assert repo.budget(identity)['held'] == BUDGET


def queued_scan_children(ready, count, *, target_ref='target', machine='child-machine'):
    """Create real delegated Tasks across finite independent root budgets/traces."""
    repo, tasks, _, grant = ready
    if target_ref != 'target':
        repo.register_agent(DelegationAgentRegistration(target_ref, OWNER, 'workspace', 'task', 1,
            machine, 'codex', 'project'))
        grant = replace(grant, grant_id='grant-' + target_ref, target_agent_ref=target_ref)
        repo.put_grant(grant)
    children = []
    for index in range(count):
        if index % 10 == 0:
            parent, _ = tasks.create_task(machine='source-machine', agent_type='codex', project='project',
                instruction='scan source', requested_by=OWNER, now=NOW)
            lease = tasks.lease_task(machine='source-machine', runner_id='source', now=NOW)
            source = DelegationSource(OWNER, 'source', parent['task_id'], lease['attempt_id'])
            repo.initialize_root(source, workspace_id='workspace', trace_id='scan-' + parent['task_id'], budget=BUDGET)
        receipt, _ = repo.submit_task(request(source, 'scan-' + str(index), target_ref=target_ref,
            max_budget={'max_tokens': 1, 'max_model_requests': 1, 'max_active_seconds': 1}),
            source=source, task_repository=tasks)
        children.append(receipt.child_task_ref)
    return children, grant


def record_dispatch_checks(monkeypatch):
    checked = []
    original = AgentDelegationRepository.task_dispatch_allowed

    def check(connection, candidate, *, now):
        checked.append(candidate['task_id'])
        return original(connection, candidate, now=now)

    monkeypatch.setattr(AgentDelegationRepository, 'task_dispatch_allowed', check)
    return checked


def test_delegation_scan_is_bounded_and_reaches_normal_work_after_restart(ready, monkeypatch):
    repo, tasks, _, _ = ready
    children, grant = queued_scan_children(ready, 70)
    repo.revoke_grant(OWNER, grant.grant_id, expected_revision=1)
    normal, _ = tasks.create_task(machine='child-machine', agent_type='codex', project='project',
        instruction='normal behind revoked children', requested_by=OWNER, now=NOW + 1)
    checked = record_dispatch_checks(monkeypatch)
    observed = []
    for poll in range(3):
        checked.clear()
        leased = tasks.lease_task(machine='child-machine', runner_id='runner', now=NOW + 2)
        assert len(checked) <= 32
        assert len(checked) == len(set(checked))
        observed.extend(checked)
        if poll < 2:
            assert leased is None
            tasks = SqliteTaskRepository(repo.db_path)
            tasks.init()
        else:
            assert leased['task_id'] == normal['task_id']
    # All children share created_at. The persisted tie-breaker crosses page
    # boundaries exactly once even when repository instances are replaced.
    assert len(observed) == 71
    assert set(observed) == set(children) | {normal['task_id']}
    assert len(set(observed)) == 71
    assert all(tasks.get_task(child)['state'] == 'queued' for child in children)


@pytest.mark.parametrize('count', [5, 35])
def test_delegation_scan_wraps_once_without_rechecking_rows_in_one_poll(ready, monkeypatch, count):
    repo, tasks, _, _ = ready
    children, grant = queued_scan_children(ready, count)
    repo.revoke_grant(OWNER, grant.grant_id, expected_revision=1)
    checked = record_dispatch_checks(monkeypatch)
    observed = set()
    for _ in range(3):
        checked.clear()
        assert tasks.lease_task(machine='child-machine', runner_id='runner', now=NOW + 1) is None
        assert len(checked) == min(32, count)
        assert len(checked) == len(set(checked))
        observed.update(checked)
    assert observed == set(children)


def test_delegation_scan_after_blocked_poll_reaches_new_work_behind_cursor(ready, monkeypatch):
    repo, tasks, _, _ = ready
    _, grant = queued_scan_children(ready, 40)
    repo.revoke_grant(OWNER, grant.grant_id, expected_revision=1)
    checked = record_dispatch_checks(monkeypatch)
    assert tasks.lease_task(machine='child-machine', runner_id='runner', now=NOW + 1) is None
    assert len(checked) == 32
    normal, _ = tasks.create_task(machine='child-machine', agent_type='codex', project='project',
        instruction='new work with earlier timestamp', requested_by=OWNER, now=NOW - 1)
    checked.clear()
    leased = tasks.lease_task(machine='child-machine', runner_id='runner', now=NOW + 2)
    assert leased['task_id'] == normal['task_id']
    assert len(checked) == 9
    assert len(set(checked)) == 9


def test_delegation_scan_cursors_are_machine_scoped(ready, monkeypatch):
    repo, tasks, _, _ = ready
    first, grant = queued_scan_children(ready, 35)
    second, other_grant = queued_scan_children(ready, 35, target_ref='target-two', machine='other-machine')
    repo.revoke_grant(OWNER, grant.grant_id, expected_revision=1)
    repo.revoke_grant(OWNER, other_grant.grant_id, expected_revision=1)
    checked = record_dispatch_checks(monkeypatch)
    expected = {'child-machine': set(first), 'other-machine': set(second)}
    for machine in expected:
        checked.clear()
        assert tasks.lease_task(machine=machine, runner_id='runner', now=NOW + 1) is None
        assert len(checked) == 32
        assert set(checked) <= expected[machine]
    for machine in expected:
        normal, _ = tasks.create_task(machine=machine, agent_type='codex', project='project',
            instruction='machine local', requested_by=OWNER, now=NOW + 1)
        checked.clear()
        leased = tasks.lease_task(machine=machine, runner_id='runner', now=NOW + 2)
        assert leased['task_id'] == normal['task_id']
        assert len(checked) == 4
        assert set(checked[:-1]) <= expected[machine]


@pytest.mark.parametrize('value', ['not json', '{}', '[true,1]', '["",""]', '["a"]', 'null',
    pytest.param('x' * 4097, id='oversized'),
    pytest.param('[' * 1500 + ']' * 1500, id='nested'),
    pytest.param(sqlite3.Binary(b'[]'), id='blob')])
def test_malformed_delegation_scan_hint_resets_without_creating_authority(ready, monkeypatch, value):
    repo, tasks, _, grant = ready
    child, _ = repo.submit_task(request(ready[2]), source=ready[2], task_repository=tasks)
    repo.revoke_grant(OWNER, grant.grant_id, expected_revision=1)
    normal, _ = tasks.create_task(machine='child-machine', agent_type='codex', project='project',
        instruction='allowed without delegation', requested_by=OWNER, now=NOW + 1)
    key = 'task_lease_scan_v1:' + hashlib.sha256(b'child-machine').hexdigest()
    with sqlite3.connect(repo.db_path) as connection:
        connection.execute('INSERT INTO task_repository_meta(key,value) VALUES(?,?)', (key, value))
    checked = record_dispatch_checks(monkeypatch)
    assert tasks.lease_task(machine='child-machine', runner_id='runner', now=NOW + 2)['task_id'] == normal['task_id']
    assert checked == [child.child_task_ref, normal['task_id']]
    assert tasks.get_task(child.child_task_ref)['state'] == 'queued'


def test_no_delegation_schema_keeps_single_candidate_query_and_no_scan_hint(base, monkeypatch):
    path, tasks = base
    for index in range(3):
        tasks.create_task(machine='m', agent_type='codex', project='project', instruction='normal',
            requested_by=OWNER, now=NOW + index)
    statements = []
    original = tasks._connect

    def connect():
        connection = original()
        connection.set_trace_callback(statements.append)
        return connection

    monkeypatch.setattr(tasks, '_connect', connect)
    assert tasks.lease_task(machine='m', runner_id='runner', now=NOW + 4) is not None
    selects = [sql for sql in statements if sql.startswith('SELECT t.*,o.repository_id')]
    assert len(selects) == 1 and selects[0].endswith('ORDER BY t.created_at LIMIT 1')
    assert not any(row['key'].startswith('task_lease_scan_v1:') for row in rows(path, 'task_repository_meta'))


def test_concurrent_bounded_polls_keep_original_unique_leases(ready):
    repo, tasks, _, _ = ready
    children, _ = queued_scan_children(ready, 2)
    ordinary = [tasks.create_task(machine='child-machine', agent_type='codex', project='project',
        instruction='ordinary ' + str(index), requested_by=OWNER, now=NOW + 1)[0] for index in range(2)]
    barrier = threading.Barrier(2)

    def lease(index):
        barrier.wait()
        return SqliteTaskRepository(repo.db_path).lease_task(machine='child-machine',
            runner_id='runner-' + str(index), now=NOW + 2)

    with ThreadPoolExecutor(max_workers=2) as pool:
        leased = list(pool.map(lease, range(2)))
    assert {item['task_id'] for item in leased} == {task['task_id'] for task in ordinary}
    assert len({item['attempt_id'] for item in leased}) == 2
    stored = {row['child_task_ref']: row['dispatched_attempt_ref'] for row in rows(repo.db_path, 'agent_delegations')}
    assert stored == dict.fromkeys(children)
    assert all(tasks.get_task(child)['state'] == 'queued' for child in children)
    assert all(tasks.get_task(task['task_id'])['state'] == 'leased' for task in ordinary)


def test_proved_unstarted_release_once_and_trace_count_never_decrements(ready):
    repo, tasks, identity, _ = ready
    receipt, _ = repo.submit_task(request(identity), source=identity, task_repository=tasks)
    assert repo.release_unstarted(receipt.operation_ref, source=identity) is False
    tasks.cancel_task(receipt.child_task_ref, OWNER, now=NOW + 1)
    assert repo.release_unstarted(receipt.operation_ref, source=identity) is True
    assert repo.release_unstarted(receipt.operation_ref, source=identity) is False
    assert repo.budget(identity)['held'] == DelegationBudget(0, 0, 0)
    assert rows(repo.db_path, 'agent_delegation_trace_totals')[0]['children'] == 1


def test_legacy_release_receipt_api_is_stable_and_bool_adapter_remains_compatible(ready):
    repo, tasks, identity, _ = ready
    receipt, _ = repo.submit_task(request(identity), source=identity, task_repository=tasks)

    # A child that has not yet acquired the proved cancellation state cannot
    # manufacture a receipt; the compatibility bool remains false as well.
    assert repo.release_unstarted_receipt(receipt.operation_ref, source=identity) is None
    assert repo.release_unstarted(receipt.operation_ref, source=identity) is False

    tasks.cancel_task(receipt.child_task_ref, OWNER, now=NOW + 1)
    released = repo.release_unstarted_receipt(receipt.operation_ref, source=identity)
    assert type(released) is LegacyReleaseReceipt
    assert released.operation_ref == receipt.operation_ref
    assert released.child_attempt_ref == receipt.child_attempt_ref
    assert repo.release_unstarted_receipt(receipt.operation_ref, source=identity) == released
    assert repo.release_unstarted(receipt.operation_ref, source=identity) is False


def test_unknown_or_terminal_without_original_usage_never_releases_budget(ready):
    repo, tasks, identity, _ = ready
    receipt, _ = repo.submit_task(request(identity), source=identity, task_repository=tasks)
    lease = seed_historical_dispatched_task(repo.db_path, receipt, now=NOW + 1)
    tasks.cancel_task(receipt.child_task_ref, OWNER, now=NOW + 2)
    assert lease['attempt_id'] != receipt.child_attempt_ref
    assert repo.release_unstarted(receipt.operation_ref, source=identity) is False
    assert repo.budget(identity)['held'] == BUDGET


def test_interrupted_schema_ddl_rolls_back_whole_taskdb_and_keeps_prebackup(base, tmp_path, monkeypatch):
    path, _ = base
    before = dump(path)
    repo = AgentDelegationRepository(path)
    original = repo._connect
    def failing(*, read_only=False):
        connection = original(read_only=read_only)
        if not read_only:
            connection.set_authorizer(lambda action, first, *_: sqlite3.SQLITE_DENY
                if action == sqlite3.SQLITE_CREATE_INDEX and first == 'idx_agent_delegation_parent'
                else sqlite3.SQLITE_OK)
        return connection
    monkeypatch.setattr(repo, '_connect', failing)
    backup = tmp_path / 'interrupted'
    with pytest.raises(DelegationError, match='delegation_store_unavailable'):
        repo.migrate(enabled=True, backup_root=backup)
    assert dump(path) == before == dump(backup / 'fleet.db')
    assert json.loads((backup / 'manifest.json').read_text())['integrity_check'] == 'ok'


@pytest.mark.parametrize('object_name,sql', [
    ('idx_agent_delegation_parent', 'CREATE INDEX idx_agent_delegation_parent ON agent_delegations(parent_task_ref,owner_id)'),
    ('extra', "CREATE TRIGGER extra BEFORE DELETE ON agent_delegation_agents BEGIN SELECT RAISE(ABORT,'x'); END"),
    ('metadata', "INSERT INTO task_repository_meta VALUES('agent_delegation_future','1')"),
])
def test_installed_schema_fingerprint_includes_indexes_triggers_and_unknown_metadata(ready, object_name, sql):
    repo, tasks, _, _ = ready
    with sqlite3.connect(repo.db_path) as connection:
        if object_name.startswith('idx_'):
            connection.execute('DROP INDEX ' + object_name)
        connection.execute(sql)
    before = dump(repo.db_path)
    for action in (tasks.init, lambda: repo.migrate(enabled=False)):
        with pytest.raises(DelegationError, match='delegation_schema_unsupported'):
            action()
    assert dump(repo.db_path) == before


@pytest.mark.parametrize('table', ['agent_delegations', 'agent_delegation_reservations'])
def test_late_persistence_failure_rolls_back_original_child_and_budget_trace(ready, monkeypatch, table):
    repo, tasks, identity, _ = ready
    before = dump(repo.db_path)
    original_connect = repo._connect
    def failing(*, read_only=False):
        connection = original_connect(read_only=read_only)
        if not read_only:
            original_authorizer = connection.set_authorizer
            def set_authorizer(authorizer):
                def denied(action, first, second, database, source):
                    if action == sqlite3.SQLITE_INSERT and first == table:
                        return sqlite3.SQLITE_DENY
                    return sqlite3.SQLITE_OK if authorizer is None else authorizer(action, first, second, database, source)
                original_authorizer(denied)
            connection.set_authorizer = set_authorizer
            set_authorizer(None)
        return connection
    monkeypatch.setattr(repo, '_connect', failing)
    with pytest.raises(DelegationError, match='delegation_store_unavailable'):
        repo.submit_task(request(identity), source=identity, task_repository=tasks)
    assert dump(repo.db_path) == before


@pytest.mark.parametrize('action', ['commit', 'rollback', 'close', 'executescript', 'isolation_level', 'grant',
    'attach', 'parent_update', 'schema_ddl', 'pragma'])
def test_task_insertion_cannot_escape_transaction_or_mutate_delegation_authority(ready, monkeypatch, action):
    repo, tasks, identity, _ = ready
    before = dump(repo.db_path)
    original = tasks.create_task
    def injected(**kwargs):
        result = original(**kwargs)
        connection = kwargs['connection']
        try:
            if action in ('commit', 'rollback', 'close'):
                getattr(connection, action)()
            elif action == 'executescript':
                connection.executescript('SELECT 1;')
            elif action == 'isolation_level':
                connection.isolation_level = None
            elif action == 'grant':
                connection.execute('UPDATE agent_delegation_grants SET revoked=1')
            elif action == 'parent_update':
                connection.execute("UPDATE tasks SET state='cancelled' WHERE task_id=?", (identity.task_ref,))
            elif action == 'schema_ddl':
                connection.execute('CREATE TABLE agent_delegation_unauthorized(x TEXT)')
            elif action == 'pragma':
                connection.execute('PRAGMA writable_schema=ON')
            else:
                connection.execute("ATTACH DATABASE ':memory:' AS other")
        except (DelegationError, sqlite3.Error):
            pass
        return result
    monkeypatch.setattr(tasks, 'create_task', injected)
    with pytest.raises(DelegationError, match='delegation_task_atomicity_unavailable'):
        repo.submit_task(request(identity), source=identity, task_repository=tasks)
    assert dump(repo.db_path) == before


def test_same_token_race_returns_one_original_receipt_and_one_reservation(ready):
    repo, tasks, identity, _ = ready
    barrier = threading.Barrier(2)
    def submit(_):
        barrier.wait()
        return AgentDelegationRepository(repo.db_path, clock=lambda: NOW).submit_task(
            request(identity), source=identity, task_repository=tasks)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(submit, range(2)))
    assert results[0][0] == results[1][0]
    assert sorted(created for _, created in results) == [False, True]
    assert len(rows(repo.db_path, 'agent_delegation_reservations')) == 1


def test_root_allowance_is_immutable_and_cannot_refill_held_budget(ready):
    repo, tasks, identity, _ = ready
    repo.submit_task(request(identity), source=identity, task_repository=tasks)
    assert repo.initialize_root(identity, workspace_id='workspace', trace_id='trace', budget=BUDGET) is False
    assert repo.budget(identity)['held'] == BUDGET
    with pytest.raises(DelegationError, match='delegation_root_conflict'):
        repo.initialize_root(identity, workspace_id='workspace', trace_id='trace', budget=DelegationBudget(101, 10, 100))
    assert repo.budget(identity)['held'] == BUDGET


def test_wrong_owner_source_or_attempt_never_creates_a_child(ready):
    repo, tasks, identity, _ = ready
    for source in (replace(identity, owner_id='other@example.test'), replace(identity, agent_ref='target'),
            replace(identity, attempt_ref='wrong')):
        before = dump(repo.db_path)
        with pytest.raises(DelegationError, match='delegation_forbidden'):
            repo.submit_task(request(source), source=source, task_repository=tasks)
        assert dump(repo.db_path) == before
    with pytest.raises(DelegationError, match='invalid_delegation_source'):
        repo.submit_task(request(identity), source=identity.__dict__ if hasattr(identity, '__dict__') else {}, task_repository=tasks)


def test_dispatch_and_revoke_are_serialized_by_original_task_writer(ready, monkeypatch):
    repo, tasks, identity, grant = ready
    receipt, _ = repo.submit_task(request(identity), source=identity, task_repository=tasks)
    entered, release, revoke_entered, revoke_finished = (threading.Event() for _ in range(4))
    original_admission = AgentDelegationRepository._dispatch_admission
    def hold_after_authority(connection, row, task, now):
        original_admission(connection, row, task, now)
        if task['task_id'] == receipt.child_task_ref:
            assert connection.in_transaction
            entered.set()
            assert release.wait(5)
    monkeypatch.setattr(AgentDelegationRepository, '_dispatch_admission', hold_after_authority)
    def revoke():
        revoke_entered.set()
        result = repo.revoke_grant(OWNER, grant.grant_id, expected_revision=1)
        revoke_finished.set()
        return result
    with ThreadPoolExecutor(max_workers=2) as pool:
        lease_future = pool.submit(tasks.lease_task, machine='child-machine', runner_id='runner', now=NOW + 1)
        try:
            assert entered.wait(5)
            revoke_future = pool.submit(revoke)
            assert revoke_entered.wait(5)
            assert not revoke_finished.wait(0.05)
        finally:
            release.set()
        lease = lease_future.result(timeout=5)
        assert revoke_future.result(timeout=5)
    assert lease is None
    assert tasks.get_task(receipt.child_task_ref)['state'] == 'queued'
    assert tasks.get_task(receipt.child_task_ref)['attempt_id'] == receipt.child_attempt_ref
    assert rows(repo.db_path, 'agent_delegations')[0]['dispatched_attempt_ref'] is None
    assert repo.release_unstarted(receipt.operation_ref, source=identity) is False
    assert repo.budget(identity)['held'] == BUDGET


def test_retried_or_requeued_child_cannot_run_a_second_attempt(ready):
    repo, tasks, identity, _ = ready
    receipt, _ = repo.submit_task(request(identity), source=identity, task_repository=tasks)
    lease = seed_historical_dispatched_task(repo.db_path, receipt, now=NOW + 1)
    with sqlite3.connect(repo.db_path) as connection:
        connection.execute("UPDATE tasks SET state='queued' WHERE task_id=?", (receipt.child_task_ref,))
    assert tasks.lease_task(machine='child-machine', runner_id='runner-again', now=NOW + 2) is None
    assert rows(repo.db_path, 'agent_delegations')[0]['dispatched_attempt_ref'] == lease['attempt_id']
    assert repo.budget(identity)['held'] == BUDGET


def test_delegation_metadata_does_not_duplicate_instruction_or_expose_token_in_receipt(ready):
    repo, tasks, identity, _ = ready
    req = request(identity, token='secret-token', instruction='unique task body')
    receipt, _ = repo.submit_task(req, source=identity, task_repository=tasks)
    metadata = rows(repo.db_path, 'agent_delegations')[0]['request_metadata_json']
    assert 'unique task body' not in metadata
    assert 'unique task body' not in repr(receipt) and 'secret-token' not in repr(receipt)


def test_persistent_path_cycle_depth_and_ancestor_cancel_are_current_original_facts(ready):
    repo, tasks, identity, _ = ready
    parent = identity
    receipts = []
    for index, target_ref in enumerate(('target', 'third', 'fourth', 'fifth')):
        if index:
            repo.register_agent(DelegationAgentRegistration(target_ref, OWNER, 'workspace', 'task', 1,
                target_ref + '-machine', 'codex', 'project'))
            repo.put_grant(DelegationGrant('grant-' + str(index), OWNER, parent.agent_ref, target_ref,
                'workspace', 'delegate', 1, NOW + 600))
        req = request(parent, token='child-' + str(index), target_ref=target_ref)
        if index == 3:
            before = dump(repo.db_path)
            with pytest.raises(DelegationError, match='delegation_depth_exceeded'):
                repo.submit_task(req, source=parent, task_repository=tasks)
            assert dump(repo.db_path) == before
            break
        receipt, _ = repo.submit_task(req, source=parent, task_repository=tasks)
        receipts.append(receipt)
        child_machine = 'child-machine' if index == 0 else target_ref + '-machine'
        lease = seed_historical_dispatched_task(repo.db_path, receipt, now=NOW + 1)
        assert lease['task_id'] == receipt.child_task_ref
        assert lease['machine'] == child_machine
        parent = DelegationSource(OWNER, target_ref, receipt.child_task_ref, lease['attempt_id'])
        if index == 0:
            repo.put_grant(DelegationGrant('reverse', OWNER, 'target', 'source', 'workspace', 'delegate', 1, NOW + 600))
            with pytest.raises(DelegationError, match='delegation_cycle'):
                repo.submit_task(request(parent, target_ref='source'), source=parent, task_repository=tasks)
    assert rows(repo.db_path, 'agent_delegation_trace_totals')[0]['children'] == 3
    tasks.cancel_task(identity.task_ref, OWNER, now=NOW + 2)
    before = dump(repo.db_path)
    with pytest.raises(DelegationError, match='delegation_parent_cancelled'):
        repo.submit_task(request(parent, target_ref='fifth'), source=parent, task_repository=tasks)
    assert dump(repo.db_path) == before
    assert len(receipts) == 3


def test_replacing_grant_revision_never_reauthorizes_frozen_child(ready):
    repo, tasks, identity, grant = ready
    receipt, _ = repo.submit_task(request(identity), source=identity, task_repository=tasks)
    updated = replace(grant, revision=2, expires_at=NOW + 1200)
    assert repo.put_grant(updated, expected_revision=1)
    assert tasks.lease_task(machine='child-machine', runner_id='runner', now=NOW + 1) is None
    assert tasks.get_task(receipt.child_task_ref)['state'] == 'queued'
    assert json.loads(rows(repo.db_path, 'agent_delegations')[0]['grant_snapshot_json'])['revision'] == 1
    assert repo.budget(identity)['held'] == BUDGET


def test_lost_receipt_response_recovers_original_without_reentering_mutable_admission(ready, monkeypatch):
    repo, tasks, identity, _ = ready
    receipt, _ = repo.submit_task(request(identity), source=identity, task_repository=tasks)
    repo.register_agent(DelegationAgentRegistration('target', OWNER, 'workspace', 'task', 2,
        'child-machine', 'codex', 'project', active=False), expected_revision=1)
    monkeypatch.setattr(tasks, 'create_task', lambda **_: pytest.fail('replayed creation'))
    assert repo.submit_task(request(identity), source=identity, task_repository=tasks) == (receipt, False)
    assert repo.find_original(request(identity), source=identity) == receipt


def test_replay_and_lookup_require_the_exact_original_source_attempt(ready):
    repo, tasks, identity, _ = ready
    original = request(identity)
    receipt, _ = repo.submit_task(original, source=identity, task_repository=tasks)
    stale = replace(identity, attempt_ref='other-attempt')
    before = dump(repo.db_path)
    with pytest.raises(DelegationError, match='delegation_forbidden'):
        repo.submit_task(original, source=stale, task_repository=tasks)
    with pytest.raises(DelegationError, match='delegation_forbidden'):
        repo.find_original(original, source=stale)
    assert repo.find_original(original, source=identity) == receipt
    assert dump(repo.db_path) == before


def test_tampered_persisted_ancestor_path_fails_closed_before_new_reservation(ready):
    repo, tasks, identity, _ = ready
    receipt, _ = repo.submit_task(request(identity), source=identity, task_repository=tasks)
    lease = seed_historical_dispatched_task(repo.db_path, receipt, now=NOW + 1)
    child = DelegationSource(OWNER, 'target', receipt.child_task_ref, lease['attempt_id'])
    with sqlite3.connect(repo.db_path) as connection:
        connection.execute("UPDATE agent_delegation_task_scopes SET agent_path_json='[\"source\",\"other\"]' WHERE task_ref=?",
            (child.task_ref,))
    before = dump(repo.db_path)
    with pytest.raises(DelegationError, match='delegation_store_unavailable'):
        repo.submit_task(request(child, token='forged-path', max_budget={'max_tokens': 1,
            'max_model_requests': 1, 'max_active_seconds': 1}), source=child, task_repository=tasks)
    assert dump(repo.db_path) == before


def test_migration_preserves_missing_corrupt_and_existing_backup_evidence(tmp_path):
    missing = tmp_path / 'missing.db'
    with pytest.raises(DelegationError, match='delegation_store_unavailable'):
        AgentDelegationRepository(missing).migrate(enabled=True, backup_root=tmp_path / 'missing-backup')
    assert not missing.exists()
    corrupt = tmp_path / 'corrupt.db'
    content = b'unique user evidence'
    corrupt.write_bytes(content)
    with pytest.raises(DelegationError, match='delegation_store_unavailable'):
        AgentDelegationRepository(corrupt).migrate(enabled=True, backup_root=tmp_path / 'corrupt-backup')
    assert corrupt.read_bytes() == content
    assert not (tmp_path / 'missing-backup').exists() and not (tmp_path / 'corrupt-backup').exists()


@pytest.mark.parametrize('value', [True, 1, 'true', None, {}, 0.0])
def test_migration_gate_exact_bool_only(base, value):
    path, _ = base
    before = dump(path)
    if type(value) is bool:
        with pytest.raises(DelegationError, match='delegation_backup_required'):
            AgentDelegationRepository(path).migrate(enabled=value)
    else:
        with pytest.raises(DelegationError, match='invalid_delegation_migration_gate'):
            AgentDelegationRepository(path).migrate(enabled=value)
    assert dump(path) == before


def test_request_with_artifacts_waits_for_original_artifact_authority(ready):
    repo, tasks, identity, _ = ready
    before = dump(repo.db_path)
    refs = [{'owner_id': OWNER, 'workspace_id': 'workspace', 'artifact_id': 'art_' + 'a' * 32,
        'sha256': 'b' * 64, 'size': 1}]
    with pytest.raises(DelegationError, match='delegation_artifact_authority_required'):
        repo.submit_task(request(identity, artifact_refs=refs), source=identity, task_repository=tasks)
    assert dump(repo.db_path) == before
