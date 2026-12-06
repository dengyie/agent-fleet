"""Durable parent-cancel fanout for delegated children.

These tests exercise the original Task writer first.  A later application
drain may issue Supervisor control, but no control call can be the source of
truth for the parent transition or the child reservation.
"""
from __future__ import annotations

import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest

from fleet_core.delegation import DelegationError
from tests.test_delegation_execution_admission import child_request

pytest_plugins = ('tests.test_delegation_execution_admission',)


@pytest.fixture
def cancel_store(admission_store, tmp_path):
    repo, _, _, _ = admission_store
    repo.migrate_cancel_fanout(enabled=True, backup_root=tmp_path / 'cancel-prebackup')
    return admission_store


def _intent_rows(path):
    with sqlite3.connect(path) as connection:
        connection.row_factory = sqlite3.Row
        return [dict(row) for row in connection.execute(
            "SELECT * FROM agent_delegation_cancel_intents ORDER BY operation_ref"
        ).fetchall()]


def test_parent_cancel_commits_source_owned_child_intent_in_same_task_writer(cancel_store):
    repo, tasks, source, _ = cancel_store
    receipt, _ = repo.submit_task(child_request(source), source=source, task_repository=tasks)

    parent, changed = tasks.cancel_task(source.task_ref, source.owner_id, now=1796173330)

    assert changed is True
    assert parent["state"] == "cancelled"
    rows = _intent_rows(repo.db_path)
    assert len(rows) == 1
    intent = rows[0]
    assert intent["operation_ref"] == receipt.operation_ref
    assert intent["owner_id"] == source.owner_id
    assert intent["parent_task_ref"] == source.task_ref
    assert intent["child_task_ref"] == receipt.child_task_ref
    assert intent["actual_attempt_ref"] is None
    assert intent["state"] == "child_cancelled"
    assert intent["command_ref"] is None
    assert intent["control_token"] == (
        "delegation-cancel:" + receipt.operation_ref + ":" + receipt.child_attempt_ref
    )
    assert repo.budget(source)["held"].max_tokens == 0
    assert tasks.get_task(receipt.child_task_ref)["state"] == "cancelled"
    # The lease writer runs after the parent T commit but before any service
    # fanout drain, and must already skip the atomically fenced child.
    assert tasks.lease_task(machine='child-machine', runner_id='racer', now=1796173330) is None


def test_paused_unstarted_child_uses_original_release_proof(cancel_store):
    repo, tasks, source, _ = cancel_store
    receipt, _ = repo.submit_task(child_request(source), source=source, task_repository=tasks)
    paused, changed = tasks.pause_task(receipt.child_task_ref, source.owner_id, now=1796173329)
    assert changed and paused['state'] == 'paused'

    result = _service(tasks).cancel(source.task_ref, source.owner_id)

    assert result['changed'] is True
    assert result['delegation_fanout']['partial'] is False
    assert tasks.get_task(receipt.child_task_ref)['state'] == 'cancelled'
    assert _intent_rows(repo.db_path)[0]['control_required'] == 0
    assert repo.budget(source)['held'].max_tokens == 0


def test_paused_child_with_replaced_attempt_is_cancelled_without_stale_control(cancel_store):
    from tests.test_delegation_execution_admission import (
        seed_historical_dispatched_task,
    )
    repo, tasks, source, _ = cancel_store
    receipt, _ = repo.submit_task(child_request(source), source=source, task_repository=tasks)
    lease = seed_historical_dispatched_task(repo.db_path, receipt, now=1796173324)
    tasks.pause_task(receipt.child_task_ref, source.owner_id, now=1796173325)
    continued, _ = tasks.continue_task(receipt.child_task_ref, source.owner_id, now=1796173326)
    assert continued['attempt_id'] != lease['attempt_id']
    tasks.pause_task(receipt.child_task_ref, source.owner_id, now=1796173327)

    result = _service(tasks).cancel(source.task_ref, source.owner_id)

    assert result['changed'] is True
    assert result['delegation_fanout']['partial'] is True
    assert _intent_rows(repo.db_path)[0]['actual_attempt_ref'] == lease['attempt_id']
    assert _intent_rows(repo.db_path)[0]['control_required'] == 0
    assert tasks.get_task(receipt.child_task_ref)['state'] == 'cancelled'
    assert repo.budget(source)['held'].max_tokens == 1


def test_scheduler_writer_cannot_claim_child_before_parent_cancel_commit(cancel_store, monkeypatch):
    from hub.infrastructure import task_repository as module
    repo, tasks, source, _ = cancel_store
    receipt, _ = repo.submit_task(child_request(source), source=source, task_repository=tasks)
    entered, release = threading.Event(), threading.Event()
    original = module._audit

    def pause_inside_parent_writer(connection, actor, action, task_id=None, detail=None, now=None):
        if action == 'cancel_task' and task_id == receipt.child_task_ref:
            entered.set()
            assert release.wait(3)
        return original(connection, actor, action, task_id, detail, now)

    monkeypatch.setattr(module, '_audit', pause_inside_parent_writer)
    with ThreadPoolExecutor(max_workers=2) as pool:
        cancel = pool.submit(tasks.cancel_task, source.task_ref, source.owner_id, 1796173330)
        assert entered.wait(2)
        lease = pool.submit(tasks.lease_task, machine='child-machine', runner_id='racer', now=1796173330)
        time.sleep(0.05)
        assert not lease.done()
        release.set()
        parent, changed = cancel.result(timeout=3)
        assert changed and parent['state'] == 'cancelled'
        assert lease.result(timeout=3) is None
    assert tasks.get_task(receipt.child_task_ref)['state'] == 'cancelled'


def test_repeated_parent_cancel_returns_existing_intent_for_recovery(cancel_store):
    repo, tasks, source, _ = cancel_store
    receipt, _ = repo.submit_task(child_request(source), source=source, task_repository=tasks)

    tasks.cancel_task(source.task_ref, source.owner_id, now=1796173330)
    row, changed = tasks.cancel_task(source.task_ref, source.owner_id, now=1796173331)

    assert changed is False
    assert row["state"] == "cancelled"
    rows = _intent_rows(repo.db_path)
    assert len(rows) == 1
    assert rows[0]["operation_ref"] == receipt.operation_ref


def test_dispatched_child_cancel_intent_retains_attempt_and_unknown_control(cancel_store):
    repo, tasks, source, _ = cancel_store
    receipt, _ = repo.submit_task(child_request(source), source=source, task_repository=tasks)
    with sqlite3.connect(repo.db_path) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute("BEGIN IMMEDIATE")
        task = connection.execute("SELECT * FROM tasks WHERE task_id=?", (receipt.child_task_ref,)).fetchone()
        attempt = "historical-child-attempt"
        nonce = "historical-child-nonce"
        connection.execute("UPDATE tasks SET state='running', attempt_id=? WHERE task_id=?", (attempt, task["task_id"]))
        connection.execute(
            "INSERT INTO leases(attempt_id,task_id,runner_id,nonce,leased_at,expires_at) VALUES(?,?,?,?,?,?)",
            (attempt, task["task_id"], "runner", nonce, "2026-12-05T00:00:00Z", "2026-12-05T00:10:00Z"),
        )
        connection.execute("UPDATE agent_delegations SET dispatched_attempt_ref=? WHERE operation_ref=?",
                           (attempt, receipt.operation_ref))
        connection.commit()

    tasks.cancel_task(source.task_ref, source.owner_id, now=1796173330)
    rows = _intent_rows(repo.db_path)
    assert rows[0]["actual_attempt_ref"] == attempt
    assert rows[0]["state"] == "control_pending"
    assert rows[0]["control_token"] == "delegation-cancel:" + receipt.operation_ref + ":" + attempt
    assert repo.budget(source)["held"].max_tokens == 1


def test_corrupt_trace_total_fails_closed_without_truncating_fanout(cancel_store):
    repo, tasks, source, _ = cancel_store
    repo.submit_task(child_request(source), source=source, task_repository=tasks)
    with sqlite3.connect(repo.db_path) as connection:
        connection.execute("UPDATE agent_delegation_trace_totals SET children=16")

    parent = tasks.get_task(source.task_ref)
    with pytest.raises(DelegationError, match='delegation_store_unavailable'):
        tasks.cancel_task(source.task_ref, source.owner_id, now=1796173330)
    assert _intent_rows(repo.db_path) == []
    assert tasks.get_task(source.task_ref)["state"] == parent["state"]


@pytest.mark.parametrize('corrupt_seventeenth', [False, True])
def test_sixteen_child_bound_never_truncates_a_corrupt_seventeenth(cancel_store, corrupt_seventeenth):
    from fleet_core.delegation import DelegationBudget
    from hub.infrastructure.agent_delegation_repository import DelegationSource
    repo, tasks, original_source, _ = cancel_store
    parent, _ = tasks.create_task(machine='source-machine', agent_type='codex', project='project',
        instruction='sixteen-child root', requested_by=original_source.owner_id, now=1796173323)
    lease = tasks.lease_task(machine='source-machine', runner_id='source-runner', now=1796173323)
    assert lease['task_id'] == parent['task_id']
    source = DelegationSource(original_source.owner_id, original_source.agent_ref,
        parent['task_id'], lease['attempt_id'])
    repo.initialize_root(source, workspace_id='workspace', trace_id='sixteen-child-trace',
        budget=DelegationBudget(100, 100, 100))
    receipts = [repo.submit_task(child_request(source, str(index)), source=source,
        task_repository=tasks)[0] for index in range(16)]
    if corrupt_seventeenth:
        # Simulate one extra persisted link while the strict original counter
        # still says sixteen. Its missing subordinate rows must never be hidden
        # by a LIMIT 16 scan or a best-effort partial child cancellation.
        extra, _ = tasks.create_task(machine='child-machine', agent_type='codex', project='project',
            instruction='corrupt extra link', requested_by=source.owner_id, now=1796173323)
        with sqlite3.connect(repo.db_path) as connection:
            cursor = connection.execute('SELECT * FROM agent_delegations WHERE operation_ref=?',
                (receipts[0].operation_ref,))
            columns = [item[0] for item in cursor.description]
            values = dict(zip(columns, cursor.fetchone(), strict=True))
            values.update(operation_ref='corrupt-seventeenth-operation', token_digest='corrupt-token',
                child_task_ref=extra['task_id'], child_attempt_ref=extra['attempt_id'])
            connection.execute('INSERT INTO agent_delegations (' + ','.join(columns)
                + ') VALUES (' + ','.join('?' for _ in columns) + ')', tuple(values.values()))
        before = _dump(repo.db_path)
        with pytest.raises(DelegationError, match='delegation_store_unavailable'):
            tasks.cancel_task(source.task_ref, source.owner_id, now=1796173330)
        assert _dump(repo.db_path) == before
        assert _intent_rows(repo.db_path) == []
    else:
        result = _service(tasks).cancel(source.task_ref, source.owner_id)
        assert result['delegation_fanout']['partial'] is False
        assert len(result['delegation_fanout']['child_results']) == 16
        assert len(_intent_rows(repo.db_path)) == 16
        assert all(tasks.get_task(receipt.child_task_ref)['state'] == 'cancelled' for receipt in receipts)
        assert repo.budget(source)['held'].max_tokens == 0


def _service(tasks):
    from hub.application.task_service import TaskHostPolicy, TaskService

    class Publisher:
        def emit(self, event, **kwargs):
            return {'type': event, **kwargs}

    service = TaskService(tasks, None, None, TaskHostPolicy())
    service.publisher = Publisher()
    return service


def _dump(path):
    with sqlite3.connect(path) as connection:
        return '\n'.join(connection.iterdump())


def test_service_recovers_after_parent_commit_and_releases_only_original_unstarted(cancel_store):
    repo, tasks, source, _ = cancel_store
    receipt, _ = repo.submit_task(child_request(source), source=source, task_repository=tasks)
    tasks.cancel_task(source.task_ref, source.owner_id, now=1796173330)
    assert tasks.get_task(receipt.child_task_ref)['state'] == 'cancelled'

    # Recreate the original repository and service, as after a process crash.
    from hub.infrastructure.task_repository import SqliteTaskRepository
    reopened = SqliteTaskRepository(repo.db_path)
    result = _service(reopened).cancel(source.task_ref, source.owner_id)
    assert result['changed'] is False
    assert result['delegation_fanout']['partial'] is False
    assert tasks.get_task(receipt.child_task_ref)['state'] == 'cancelled'
    assert _intent_rows(repo.db_path)[0]['state'] == 'child_cancelled'
    assert repo.budget(source)['held'].max_tokens == 0
    assert repo.budget(source)['spent'].max_tokens == 0
    first = _dump(repo.db_path)
    assert _service(reopened).cancel(source.task_ref, source.owner_id)['changed'] is False
    assert _dump(repo.db_path) == first


def test_failed_child_event_publication_remains_pending_for_repeated_cancel(cancel_store):
    repo, tasks, source, _ = cancel_store
    receipt, _ = repo.submit_task(child_request(source), source=source, task_repository=tasks)
    tasks.cancel_task(source.task_ref, source.owner_id, now=1796173330)
    calls = []

    class Publisher:
        def emit(self, event, **kwargs):
            calls.append((event, kwargs))
            if len(calls) == 1:
                raise RuntimeError('temporary publisher failure')
            return {'type': event, **kwargs}

    service = _service(tasks)
    service.publisher = Publisher()
    first = service.cancel(source.task_ref, source.owner_id)
    assert first['changed'] is False
    assert _intent_rows(repo.db_path)[0]['child_cancel_event_pending'] == 1
    second = service.cancel(source.task_ref, source.owner_id)
    assert second['changed'] is False
    assert _intent_rows(repo.db_path)[0]['child_cancel_event_pending'] == 0
    assert [kwargs['task_id'] for _event, kwargs in calls] == [receipt.child_task_ref] * 2
    service.cancel(source.task_ref, source.owner_id)
    assert len(calls) == 2


def test_child_cancel_commit_before_drain_crash_is_resumable(cancel_store):
    repo, tasks, source, _ = cancel_store
    receipt, _ = repo.submit_task(child_request(source), source=source, task_repository=tasks)
    tasks.cancel_task(source.task_ref, source.owner_id, now=1796173330)
    tasks.cancel_task(receipt.child_task_ref, source.owner_id, now=1796173331)
    assert _intent_rows(repo.db_path)[0]['state'] == 'child_cancelled'
    assert _intent_rows(repo.db_path)[0]['child_cancel_event_pending'] == 1
    result = _service(tasks).cancel(source.task_ref, source.owner_id)
    assert result['delegation_fanout']['partial'] is False
    assert _intent_rows(repo.db_path)[0]['state'] == 'child_cancelled'


def test_historical_running_child_retains_hold_and_retries_control_after_failure(cancel_store):
    from tests.test_delegation_execution_admission import (
        seed_historical_dispatched_task,
    )
    repo, tasks, source, _ = cancel_store
    receipt, _ = repo.submit_task(child_request(source), source=source, task_repository=tasks)
    lease = seed_historical_dispatched_task(repo.db_path, receipt, now=1796173324)
    calls = []

    class Router:
        def enqueue_cancel_attempt(self, **kwargs):
            # An independent original writer must commit: the drain holds no T.
            with sqlite3.connect(repo.db_path, timeout=0.1) as connection:
                connection.execute('BEGIN IMMEDIATE')
                assert connection.execute('SELECT state FROM tasks WHERE task_id=?',
                    (source.task_ref,)).fetchone()[0] == 'cancelled'
            calls.append(kwargs)
            if len(calls) == 1:
                raise RuntimeError('response lost')
            return 'original-command'

    service = _service(tasks)
    service.cancel_router = Router()
    first = service.cancel(source.task_ref, source.owner_id)
    assert first['delegation_fanout']['partial'] is True
    assert tasks.get_task(receipt.child_task_ref)['state'] == 'cancelled'
    second = service.cancel(source.task_ref, source.owner_id)
    assert second['changed'] is False
    assert second['delegation_fanout']['child_results'][0]['state'] == 'control_pending'
    assert calls[-1]['attempt_id'] == lease['attempt_id']
    assert calls[-1]['idempotency_key'] == 'delegation-cancel:' + receipt.operation_ref + ':' + lease['attempt_id']
    assert repo.budget(source)['held'].max_tokens == 1
    assert repo.budget(source)['spent'].max_tokens == 0


def test_control_command_response_loss_recovers_same_outbox_command(cancel_store, tmp_path):
    from fleet_core import control
    from hub.application.control_router import ControlRouter
    from hub.application.supervisor_service import SupervisorService
    from hub.infrastructure.session_repository import SessionRepository
    from tests.test_delegation_execution_admission import (
        seed_historical_dispatched_task,
    )
    repo, tasks, source, _ = cancel_store
    receipt, _ = repo.submit_task(child_request(source), source=source, task_repository=tasks)
    lease = seed_historical_dispatched_task(repo.db_path, receipt, now=1796173324)
    sessions = SessionRepository(tmp_path / 'sessions.db')
    sessions.init()
    sessions.upsert_session({'session_id': 'managed-child-session', 'machine_id': 'child-machine',
        'managed': True, 'process_group_id': 'pg-child', 'attempt_id': lease['attempt_id']})
    private, _public = control.generate_ed25519_keypair()
    supervisor = SupervisorService(signing_key=private)
    original = supervisor.enqueue
    attempts = []

    def insert_then_lose_response(*args, **kwargs):
        envelope = original(*args, **kwargs)
        attempts.append(envelope['command_id'])
        if len(attempts) == 1:
            raise RuntimeError('response lost after commit')
        return envelope

    supervisor.enqueue = insert_then_lose_response
    router = ControlRouter(supervisor=supervisor, task_repository=tasks, session_repo=sessions)
    service = _service(tasks)
    service.cancel_router = router
    first = service.cancel(source.task_ref, source.owner_id)
    assert first['delegation_fanout']['partial'] is True
    second = service.cancel(source.task_ref, source.owner_id)
    command_id = second['delegation_fanout']['child_results'][0]['command_ref']
    assert command_id == attempts[0]
    assert attempts == [command_id]
    assert router.tracked(command_id)['attempt_id'] == lease['attempt_id']
    stored = supervisor.find_idempotency('delegation-cancel:' + receipt.operation_ref + ':' + lease['attempt_id'])
    assert stored['command_id'] == command_id
    assert repo.budget(source)['held'].max_tokens == 1


def test_control_router_refuses_stale_attempt_snapshot_after_parent_commit(cancel_store, tmp_path):
    from fleet_core import control
    from hub.application.control_router import ControlRouter
    from hub.application.supervisor_service import SupervisorService
    from hub.infrastructure.session_repository import SessionRepository
    from tests.test_delegation_execution_admission import (
        seed_historical_dispatched_task,
    )
    repo, tasks, source, _ = cancel_store
    receipt, _ = repo.submit_task(child_request(source), source=source, task_repository=tasks)
    lease = seed_historical_dispatched_task(repo.db_path, receipt, now=1796173324)
    snapshot, _ = tasks.cancel_task(source.task_ref, source.owner_id, now=1796173330)
    # Model an old or externally changed row after the parent transaction but
    # before draining its old snapshot. The old lease/session is retained.
    with sqlite3.connect(repo.db_path) as connection:
        connection.execute("UPDATE tasks SET state='queued',attempt_id='newer-attempt' WHERE task_id=?",
            (receipt.child_task_ref,))
    sessions = SessionRepository(tmp_path / 'retry-sessions.db')
    sessions.init()
    sessions.upsert_session({'session_id': 'old-managed-session', 'machine_id': 'child-machine',
        'managed': True, 'process_group_id': 'old-pg', 'attempt_id': lease['attempt_id']})
    private, _public = control.generate_ed25519_keypair()
    supervisor = SupervisorService(signing_key=private)
    service = _service(tasks)
    service.cancel_router = ControlRouter(supervisor=supervisor, task_repository=tasks,
        session_repo=sessions)

    result = service._drain_delegation_cancels(source.task_ref, source.owner_id,
        source.owner_id, snapshot['delegation_cancel_intents'])

    assert result['partial'] is True
    assert supervisor.find_idempotency(snapshot['delegation_cancel_intents'][0]['control_token']) is None
    assert repo.budget(source)['held'].max_tokens == 1


def test_original_retry_cannot_revive_child_between_task_read_and_control(cancel_store, tmp_path):
    from fleet_core import control
    from hub.application.control_router import ControlRouter
    from hub.application.supervisor_service import SupervisorService
    from hub.infrastructure.session_repository import SessionRepository
    from tests.test_delegation_execution_admission import (
        seed_historical_dispatched_task,
    )
    repo, tasks, source, _ = cancel_store
    receipt, _ = repo.submit_task(child_request(source), source=source, task_repository=tasks)
    lease = seed_historical_dispatched_task(repo.db_path, receipt, now=1796173324)
    snapshot, _ = tasks.cancel_task(source.task_ref, source.owner_id, now=1796173330)
    sessions = SessionRepository(tmp_path / 'interleaved-sessions.db')
    sessions.init()
    sessions.upsert_session({'session_id': 'managed-session', 'machine_id': 'child-machine',
        'managed': True, 'process_group_id': 'pg', 'attempt_id': lease['attempt_id']})
    private, _public = control.generate_ed25519_keypair()
    supervisor = SupervisorService(signing_key=private)
    router = ControlRouter(supervisor=supervisor, task_repository=tasks, session_repo=sessions)
    original = router._get_task
    interleaved = []

    def read_then_retry(task_id):
        value = original(task_id)
        row, changed = tasks.retry_task(task_id, source.owner_id, now=1796173331)
        interleaved.append((row, changed))
        return value

    router._get_task = read_then_retry
    service = _service(tasks)
    service.cancel_router = router
    result = service._drain_delegation_cancels(source.task_ref, source.owner_id,
        source.owner_id, snapshot['delegation_cancel_intents'])

    assert interleaved and interleaved[0][1] is False
    child = tasks.get_task(receipt.child_task_ref)
    assert child['state'] == 'cancelled' and child['attempt_id'] == lease['attempt_id']
    assert result['child_results'][0]['command_ref']
    assert repo.budget(source)['held'].max_tokens == 1


def test_ordinary_and_independently_cancelled_child_retry_stay_compatible(cancel_store):
    repo, tasks, source, _ = cancel_store
    child, _ = repo.submit_task(child_request(source), source=source, task_repository=tasks)
    ordinary, _ = tasks.create_task(machine='child-machine', agent_type='codex', project='project',
        instruction='ordinary work', requested_by=source.owner_id, now=1796173323)
    for task_ref in (ordinary['task_id'], child.child_task_ref):
        tasks.cancel_task(task_ref, source.owner_id, now=1796173324)
        old_attempt = tasks.get_task(task_ref)['attempt_id']
        _row, changed = tasks.retry_task(task_ref, source.owner_id, now=1796173325)
        current = tasks.get_task(task_ref)
        assert changed and current['state'] == 'queued' and current['attempt_id'] != old_attempt
    assert _intent_rows(repo.db_path) == []
    assert repo.budget(source)['held'].max_tokens == 1


def test_root_retry_and_recancel_preserve_old_child_fence_and_unknown_hold(cancel_store):
    from tests.test_delegation_execution_admission import (
        seed_historical_dispatched_task,
    )
    repo, tasks, source, _ = cancel_store
    receipt, _ = repo.submit_task(child_request(source), source=source, task_repository=tasks)
    lease = seed_historical_dispatched_task(repo.db_path, receipt, now=1796173324)
    service = _service(tasks)
    service.cancel(source.task_ref, source.owner_id)
    original = _intent_rows(repo.db_path)[0]
    _root, changed = tasks.retry_task(source.task_ref, source.owner_id, now=1796173331)
    assert changed and tasks.get_task(source.task_ref)['state'] == 'queued'
    _child, changed = tasks.retry_task(receipt.child_task_ref, source.owner_id, now=1796173332)
    assert changed is False
    result = service.cancel(source.task_ref, source.owner_id)
    assert result['changed'] is True and result['delegation_fanout']['partial'] is True
    current = _intent_rows(repo.db_path)[0]
    assert current['control_token'] == original['control_token']
    assert current['root_task_ref'] == source.task_ref
    assert current['actual_attempt_ref'] == lease['attempt_id']
    assert tasks.get_task(receipt.child_task_ref)['state'] == 'cancelled'
    current_source = replace(source, attempt_ref=tasks.get_task(source.task_ref)['attempt_id'])
    assert repo.budget(current_source)['held'].max_tokens == 1
    assert repo.budget(current_source)['spent'].max_tokens == 0


@pytest.mark.parametrize('mutation', [
    "UPDATE agent_delegation_cancel_intents SET owner_id='forged'",
    "UPDATE agent_delegation_cancel_intents SET parent_task_ref=child_task_ref",
    "UPDATE agent_delegation_cancel_intents SET root_task_ref=child_task_ref",
    "UPDATE agent_delegation_task_scopes SET task_path_json='[]' WHERE agent_ref='target'",
    "UPDATE agent_delegation_cancel_intents SET operation_ref='missing-operation'",
])
def test_retry_fence_validates_exact_owner_path_and_operation(cancel_store, mutation):
    repo, tasks, source, _ = cancel_store
    receipt, _ = repo.submit_task(child_request(source), source=source, task_repository=tasks)
    tasks.cancel_task(source.task_ref, source.owner_id, now=1796173330)
    with sqlite3.connect(repo.db_path) as connection:
        connection.execute(mutation)
    before = _dump(repo.db_path)
    with pytest.raises(DelegationError, match='delegation_store_unavailable'):
        tasks.retry_task(receipt.child_task_ref, source.owner_id, now=1796173331)
    assert _dump(repo.db_path) == before


def test_terminal_root_recovery_validates_pending_intent_before_control(cancel_store):
    from tests.test_delegation_execution_admission import (
        seed_historical_dispatched_task,
    )
    repo, tasks, source, _ = cancel_store
    receipt, _ = repo.submit_task(child_request(source), source=source, task_repository=tasks)
    seed_historical_dispatched_task(repo.db_path, receipt, now=1796173324)
    tasks.cancel_task(source.task_ref, source.owner_id, now=1796173330)
    with sqlite3.connect(repo.db_path) as connection:
        connection.execute("UPDATE agent_delegation_cancel_intents SET machine_id='forged'")
        connection.execute("UPDATE tasks SET state='succeeded' WHERE task_id=?", (source.task_ref,))
    before = _dump(repo.db_path)
    with pytest.raises(DelegationError, match='delegation_store_unavailable'):
        tasks.cancel_task(source.task_ref, source.owner_id, now=1796173331)
    assert _dump(repo.db_path) == before


def test_existing_cancel_intent_does_not_reissue_for_child_that_finished(cancel_store):
    from tests.test_delegation_execution_admission import (
        seed_historical_dispatched_task,
    )
    repo, tasks, source, _ = cancel_store
    receipt, _ = repo.submit_task(child_request(source), source=source, task_repository=tasks)
    lease = seed_historical_dispatched_task(repo.db_path, receipt, now=1796173324)
    calls = []

    class Router:
        def enqueue_cancel_attempt(self, **kwargs):
            calls.append(kwargs)
            return 'existing-command'

    service = _service(tasks)
    service.cancel_router = Router()
    service.cancel(source.task_ref, source.owner_id)
    child_calls = [call for call in calls if call['task_id'] == receipt.child_task_ref]
    assert len(child_calls) == 1
    with sqlite3.connect(repo.db_path) as connection:
        connection.execute("UPDATE tasks SET state='succeeded' WHERE task_id=?", (receipt.child_task_ref,))
        connection.execute('INSERT INTO results(attempt_id,task_id,exit_code,finished_at) VALUES(?,?,?,?)',
            (lease['attempt_id'], receipt.child_task_ref, 0, '2026-12-05T00:01:00Z'))
    service.cancel(source.task_ref, source.owner_id)
    assert len([call for call in calls if call['task_id'] == receipt.child_task_ref]) == 1
    intent = _intent_rows(repo.db_path)[0]
    assert intent['control_required'] == 0
    assert intent['state'] == 'termination_unknown'
    assert repo.budget(source)['held'].max_tokens == 1


def test_same_trace_sibling_is_not_cancelled_when_one_child_is_cancelled(cancel_store):
    from tests.test_delegation_execution_admission import (
        seed_historical_dispatched_task,
    )
    repo, tasks, source, _ = cancel_store
    first, _ = repo.submit_task(child_request(source), source=source, task_repository=tasks)
    second, _ = repo.submit_task(child_request(source, 'two'), source=source, task_repository=tasks)
    seed_historical_dispatched_task(repo.db_path, first, now=1796173324)
    result = _service(tasks).cancel(first.child_task_ref, source.owner_id)
    assert result['changed'] is True
    assert 'delegation_fanout' not in result
    assert tasks.get_task(second.child_task_ref)['state'] == 'queued'
    assert _intent_rows(repo.db_path) == []
    assert repo.budget(source)['held'].max_tokens == 2


def test_unrelated_root_is_not_in_parent_fanout(cancel_store):
    from tests.test_delegation_execution_admission import new_root
    repo, tasks, source, _ = cancel_store
    own, _ = repo.submit_task(child_request(source), source=source, task_repository=tasks)
    other = new_root(repo, tasks)
    unrelated, _ = repo.submit_task(child_request(other, 'unrelated'), source=other, task_repository=tasks)
    result = _service(tasks).cancel(source.task_ref, source.owner_id)
    assert [item['child_task_ref'] for item in result['delegation_fanout']['child_results']] == [own.child_task_ref]
    assert tasks.get_task(unrelated.child_task_ref)['state'] == 'queued'


@pytest.mark.parametrize('terminal', ['succeeded', 'failed', 'expired', 'cancelled'])
def test_completed_or_terminal_child_never_gets_a_stale_cancel_attempt(cancel_store, terminal):
    from tests.test_delegation_execution_admission import (
        seed_historical_dispatched_task,
    )
    repo, tasks, source, _ = cancel_store
    receipt, _ = repo.submit_task(child_request(source), source=source, task_repository=tasks)
    lease = seed_historical_dispatched_task(repo.db_path, receipt, now=1796173324)
    with sqlite3.connect(repo.db_path) as connection:
        connection.execute('UPDATE tasks SET state=? WHERE task_id=?', (terminal, receipt.child_task_ref))
        if terminal in ('succeeded', 'failed'):
            connection.execute('INSERT INTO results(attempt_id,task_id,exit_code,finished_at) '
                'VALUES(?,?,?,?)', (lease['attempt_id'], receipt.child_task_ref,
                    0 if terminal == 'succeeded' else 1, '2026-12-05T00:01:00Z'))
    calls = []

    class Router:
        def enqueue_cancel_attempt(self, **kwargs):
            calls.append(kwargs)
            return 'should-not-be-used'

    service = _service(tasks)
    service.cancel_router = Router()
    service.cancel(source.task_ref, source.owner_id)
    assert not any(call['task_id'] == receipt.child_task_ref for call in calls)
    assert _intent_rows(repo.db_path) == []
    assert tasks.get_task(receipt.child_task_ref)['state'] == terminal
    assert repo.budget(source)['held'].max_tokens == 1


@pytest.mark.parametrize('mutation', [
    "UPDATE agent_delegation_cancel_intents SET owner_id='forged'",
    "UPDATE agent_delegation_cancel_intents SET machine_id='other'",
    "UPDATE agent_delegation_cancel_intents SET actual_attempt_ref='forged'",
    "UPDATE agent_delegation_cancel_intents SET control_token='forged'",
])
def test_changed_frozen_cancel_intent_is_rejected_before_child_mutation(cancel_store, mutation):
    repo, tasks, source, _ = cancel_store
    receipt, _ = repo.submit_task(child_request(source), source=source, task_repository=tasks)
    tasks.cancel_task(source.task_ref, source.owner_id, now=1796173330)
    with sqlite3.connect(repo.db_path) as connection:
        connection.execute(mutation)
    before = _dump(repo.db_path)
    with pytest.raises(DelegationError, match='delegation_store_unavailable'):
        tasks.cancel_task(source.task_ref, source.owner_id, now=1796173331)
    assert _dump(repo.db_path) == before
    assert tasks.get_task(receipt.child_task_ref)['state'] == 'cancelled'


def test_v2_migration_is_explicit_backed_up_and_preserves_held_and_released(admission_store, tmp_path):
    import hashlib
    import json
    repo, tasks, source, _ = admission_store
    first, _ = repo.submit_task(child_request(source), source=source, task_repository=tasks)
    second, _ = repo.submit_task(child_request(source, 'two'), source=source, task_repository=tasks)
    tasks.cancel_task(second.child_task_ref, source.owner_id, now=1796173330)
    release = repo.release_unstarted_receipt(second.operation_ref, source=source)
    before = _dump(repo.db_path)
    assert repo.migrate_cancel_fanout(enabled=False) is False
    assert _dump(repo.db_path) == before
    target = tmp_path / 'v2-backup'
    assert repo.migrate_cancel_fanout(enabled=True, backup_root=target) is True
    assert _dump(target / 'fleet.db') == before
    manifest = json.loads((target / 'manifest.json').read_text())
    assert manifest['sha256'] == hashlib.sha256((target / 'fleet.db').read_bytes()).hexdigest()
    assert repo.find_original(child_request(source), source=source) == first
    assert repo.release_unstarted_receipt(second.operation_ref, source=source) == release
    assert repo.budget(source)['held'].max_tokens == 1
    tasks.init()
    assert repo.migrate_cancel_fanout(enabled=True, backup_root=tmp_path / 'unused') is False
    assert not (tmp_path / 'unused').exists()


def test_v2_migration_ddl_failure_restores_exact_v1_snapshot(admission_store, tmp_path, monkeypatch):
    from hub.infrastructure import agent_delegation_repository as module
    repo, _, _, _ = admission_store
    before = _dump(repo.db_path)
    original = module.DELEGATION_CANCEL_OBJECTS
    monkeypatch.setattr(module, 'DELEGATION_CANCEL_OBJECTS', (*original, ('table', 'invalid', 'not SQL')))
    with pytest.raises(DelegationError, match='delegation_store_unavailable'):
        repo.migrate_cancel_fanout(enabled=True, backup_root=tmp_path / 'rollback-backup')
    assert _dump(repo.db_path) == before
    assert _dump(tmp_path / 'rollback-backup' / 'fleet.db') == before
