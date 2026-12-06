"""Recovery uses the original cancellation authority and outbox after commit."""
from __future__ import annotations

import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from types import SimpleNamespace

import pytest

from tests.test_delegation_cancel_fanout import _intent_rows, _service
from tests.test_delegation_execution_admission import (
    child_request,
    seed_historical_dispatched_task,
)

pytest_plugins = ('tests.test_delegation_cancel_fanout',)


def _cancel(store, count=1, *, dispatched=False):
    repo, tasks, source, _ = store
    receipts = [repo.submit_task(child_request(source, str(i)), source=source,
        task_repository=tasks)[0] for i in range(count)]
    if dispatched:
        for receipt in receipts:
            seed_historical_dispatched_task(repo.db_path, receipt, now=1796173324)
    tasks.cancel_task(source.task_ref, source.owner_id, now=1796173330)
    return receipts


def _worker(tasks, *, publisher=None, router=None, batch_size=16):
    from hub.application.task_cancel_recovery_worker import TaskCancelRecoveryWorker
    return TaskCancelRecoveryWorker(tasks, publisher=publisher or _service(tasks).publisher,
        cancel_router=router, batch_size=batch_size)


def test_tick_recovers_persisted_events_with_bounded_keyset_scan(cancel_store):
    repo, tasks, _, _ = cancel_store
    _cancel(cancel_store, count=3)
    worker = _worker(tasks, batch_size=1)
    assert [worker.tick().scanned for _ in range(3)] == [1, 1, 1]
    assert all(row['child_cancel_event_pending'] == 0 for row in _intent_rows(repo.db_path))
    assert worker.tick().scanned == 0


def test_scan_uses_limit_and_keyset_without_offset(cancel_store, monkeypatch):
    _, tasks, _, _ = cancel_store
    _cancel(cancel_store, count=3)
    queries = []
    original = tasks._connect

    def connect():
        connection = original()
        connection.set_trace_callback(queries.append)
        return connection

    monkeypatch.setattr(tasks, '_connect', connect)
    worker = _worker(tasks, batch_size=1)
    worker.tick()
    worker.tick()
    scans = [query for query in queries if 'ORDER BY operation_ref LIMIT' in query]
    assert len(scans) == 2
    assert all('LIMIT 1' in query and 'OFFSET' not in query for query in scans)
    assert 'operation_ref>' in scans[1]


@pytest.mark.parametrize('field,value', [('owner_id', 'other-owner'),
    ('actual_attempt_ref', 'forged-attempt'), ('control_token', 'forged-token')])
def test_candidate_drift_prevents_any_external_call(cancel_store, monkeypatch, field, value):
    repo, tasks, _, _ = cancel_store
    _cancel(cancel_store, dispatched=True)
    calls = []
    original = tasks.delegation_cancel_recovery_candidates

    def drift(**kwargs):
        rows = original(**kwargs)
        with sqlite3.connect(repo.db_path) as connection:
            connection.execute(f'UPDATE agent_delegation_cancel_intents SET {field}=?', (value,))
        return rows

    monkeypatch.setattr(tasks, 'delegation_cancel_recovery_candidates', drift)
    publisher = SimpleNamespace(emit=lambda *args, **kwargs: calls.append((args, kwargs)))
    summary = _worker(tasks, publisher=publisher).tick()
    assert summary.stale + summary.errors == 1
    assert calls == []


@pytest.mark.parametrize('state,attempt', [('cancelled', 'new-attempt'),
    ('queued', 'new-attempt'), ('succeeded', 'historical-child-attempt')])
def test_current_child_lifetime_drift_fails_closed(cancel_store, state, attempt):
    repo, tasks, _, _ = cancel_store
    receipt = _cancel(cancel_store, dispatched=True)[0]
    with sqlite3.connect(repo.db_path) as connection:
        connection.execute('UPDATE tasks SET state=?,attempt_id=? WHERE task_id=?',
            (state, attempt, receipt.child_task_ref))
    calls = []
    publisher = SimpleNamespace(emit=lambda *args, **kwargs: calls.append((args, kwargs)))
    summary = _worker(tasks, publisher=publisher).tick()
    assert summary.errors + summary.stale == 1
    assert calls == []


def test_event_publish_before_ack_crash_replays_same_event(cancel_store, monkeypatch):
    repo, tasks, _, _ = cancel_store
    _cancel(cancel_store)
    calls = []
    publisher = SimpleNamespace(emit=lambda event, **kwargs: calls.append((event, kwargs)) or {})
    original = tasks.complete_delegation_cancel_recovery

    def crash(*args, **kwargs):
        raise KeyboardInterrupt('crash after external publication')

    monkeypatch.setattr(tasks, 'complete_delegation_cancel_recovery', crash)
    with pytest.raises(KeyboardInterrupt):
        _worker(tasks, publisher=publisher).tick()
    assert _intent_rows(repo.db_path)[0]['child_cancel_event_pending'] == 1
    monkeypatch.setattr(tasks, 'complete_delegation_cancel_recovery', original)
    assert _worker(tasks, publisher=publisher).tick().events_accepted == 1
    assert calls[0] == calls[1]
    assert _intent_rows(repo.db_path)[0]['child_cancel_event_pending'] == 0


def test_failed_publication_stays_pending(cancel_store):
    repo, tasks, _, _ = cancel_store
    _cancel(cancel_store)

    def fail(*args, **kwargs):
        raise RuntimeError('publisher unavailable')

    result = _worker(tasks, publisher=SimpleNamespace(emit=fail)).tick()
    assert result.events_accepted == 0
    assert _intent_rows(repo.db_path)[0]['child_cancel_event_pending'] == 1


def test_duplicate_workers_cas_ack_and_repeat_only_same_event(cancel_store):
    repo, tasks, _, _ = cancel_store
    _cancel(cancel_store)
    barrier = threading.Barrier(2)
    calls = []

    def emit(event, **kwargs):
        calls.append((event, kwargs))
        barrier.wait(timeout=3)
        return {}

    workers = [_worker(tasks, publisher=SimpleNamespace(emit=emit)) for _ in range(2)]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda worker: worker.tick(), workers))
    assert sum(result.events_accepted for result in results) == 1
    assert calls[0] == calls[1]
    assert _intent_rows(repo.db_path)[0]['child_cancel_event_pending'] == 0


def test_ack_and_finish_cas_refuse_changed_snapshot(cancel_store):
    repo, tasks, _, _ = cancel_store
    _cancel(cancel_store, dispatched=True)
    snapshot = tasks.delegation_cancel_recovery_candidates(limit=1)[0]
    with sqlite3.connect(repo.db_path) as connection:
        connection.execute("UPDATE agent_delegation_cancel_intents SET state='control_failed'")
    assert tasks.complete_delegation_cancel_recovery(snapshot, event_accepted=True,
        state='control_pending', command_ref='other-command') is False
    row = _intent_rows(repo.db_path)[0]
    assert row['state'] == 'control_failed'
    assert row['command_ref'] is None
    assert row['child_cancel_event_pending'] == 1


def test_external_control_and_event_have_no_task_writer_overlap(cancel_store):
    repo, tasks, source, _ = cancel_store
    _cancel(cancel_store, dispatched=True)
    calls = []

    def independent_writer():
        with sqlite3.connect(repo.db_path, timeout=0.1) as connection:
            connection.execute('BEGIN IMMEDIATE')
            connection.execute("UPDATE tasks SET state=state WHERE task_id=?", (source.task_ref,))

    def emit(*args, **kwargs):
        independent_writer()
        return {}

    def enqueue(**kwargs):
        independent_writer()
        calls.append(kwargs)
        return 'original-command'

    result = _worker(tasks, publisher=SimpleNamespace(emit=emit),
        router=SimpleNamespace(enqueue_cancel_attempt=enqueue)).tick()
    assert result.controls_observed == 1
    assert len(calls) == 1
    assert repo.budget(source)['held'].max_tokens == 1


def test_control_publish_before_ack_crash_recovers_original_supervisor_outbox(cancel_store,
        tmp_path, monkeypatch):
    from fleet_core import control
    from hub.application.control_router import ControlRouter
    from hub.application.supervisor_service import SupervisorService
    from hub.infrastructure.session_repository import SessionRepository
    from hub.infrastructure.supervisor_command_repository import (
        SupervisorCommandRepository,
    )

    repo, tasks, source, _ = cancel_store
    receipt = _cancel(cancel_store, dispatched=True)[0]
    intent = _intent_rows(repo.db_path)[0]
    sessions = SessionRepository(tmp_path / 'sessions.db')
    sessions.init()
    sessions.upsert_session({'session_id': 'managed-child-session', 'machine_id': 'child-machine',
        'managed': True, 'process_group_id': 'child-pg', 'attempt_id': intent['actual_attempt_ref']})
    private, _ = control.generate_ed25519_keypair()
    commands = SupervisorCommandRepository(tmp_path / 'commands.db')
    commands.init()
    supervisor = SupervisorService(signing_key=private, command_repository=commands)
    router = ControlRouter(supervisor=supervisor, task_repository=tasks, session_repo=sessions)
    original = tasks.complete_delegation_cancel_recovery

    def crash(snapshot, **kwargs):
        if kwargs.get('command_ref'):
            raise KeyboardInterrupt('crash after command commit')
        return original(snapshot, **kwargs)

    monkeypatch.setattr(tasks, 'complete_delegation_cancel_recovery', crash)
    with pytest.raises(KeyboardInterrupt):
        _worker(tasks, router=router).tick()
    command = supervisor.find_idempotency(intent['control_token'])
    assert command is not None
    assert _intent_rows(repo.db_path)[0]['command_ref'] is None
    monkeypatch.setattr(tasks, 'complete_delegation_cancel_recovery', original)
    reopened = SupervisorService(signing_key=private,
        command_repository=SupervisorCommandRepository(tmp_path / 'commands.db'))
    recovered_router = ControlRouter(supervisor=reopened, task_repository=tasks, session_repo=sessions)
    result = _worker(tasks, router=recovered_router).tick()
    assert result.controls_observed == 1
    assert _intent_rows(repo.db_path)[0]['command_ref'] == command['command_id']
    assert reopened.find_idempotency(intent['control_token'])['command_id'] == command['command_id']
    assert tasks.retry_task(receipt.child_task_ref, source.owner_id)[1] is False
    assert repo.budget(source)['held'].max_tokens == 1


@pytest.mark.parametrize('router_mode', ['missing', 'lookup_failure', 'unknown'])
def test_unknown_or_unsupported_control_retains_hold_and_cancelled_child(cancel_store, router_mode):
    repo, tasks, source, _ = cancel_store
    receipt = _cancel(cancel_store, dispatched=True)[0]

    def enqueue(**kwargs):
        if router_mode == 'lookup_failure':
            raise RuntimeError('control lookup failed')

    router = None if router_mode == 'missing' else SimpleNamespace(enqueue_cancel_attempt=enqueue)
    result = _worker(tasks, router=router).tick()
    assert result.held == 1
    assert repo.budget(source)['held'].max_tokens == 1
    assert repo.budget(source)['spent'].max_tokens == 0
    assert tasks.get_task(receipt.child_task_ref)['state'] == 'cancelled'
    assert tasks.retry_task(receipt.child_task_ref, source.owner_id)[1] is False


def test_observation_contains_counts_only(cancel_store):
    _, tasks, _, _ = cancel_store
    _cancel(cancel_store, dispatched=True)
    summary = asdict(_worker(tasks).tick())
    assert all(type(value) is int and 0 <= value <= 16 for value in summary.values())


@pytest.mark.parametrize('batch_size', [0, 17, True, 1.5])
def test_invalid_worker_bounds_fail_before_scan(cancel_store, batch_size):
    _, tasks, _, _ = cancel_store
    with pytest.raises(ValueError):
        _worker(tasks, batch_size=batch_size)


def test_disabled_lifecycle_constructs_and_starts_nothing():
    from hub.composition.task_recovery import start_task_recovery, wire_task_recovery
    app = SimpleNamespace(extensions={}, config={})
    config = SimpleNamespace(task_cancel_recovery_enabled=False)
    assert wire_task_recovery(app, config) is None
    assert start_task_recovery(app, config) is None
    assert app.extensions == {}


def test_enabled_wiring_constructs_only_and_start_is_explicit(cancel_store, monkeypatch):
    from hub.application import task_cancel_recovery_worker as module
    from hub.composition.task_recovery import start_task_recovery, wire_task_recovery
    _, tasks, _, _ = cancel_store
    config = SimpleNamespace(task_cancel_recovery_enabled=True, tasks_enabled=True,
        task_cancel_recovery_batch_size=2, task_cancel_recovery_interval_s=1.0)
    app = SimpleNamespace(extensions={'fleet': {'services': {'tasks': _service(tasks)}}}, config={})
    starts = []
    monkeypatch.setattr(module, 'start_task_cancel_recovery_worker',
        lambda worker, **kwargs: starts.append((worker, kwargs)) or (lambda: None))
    worker = wire_task_recovery(app, config)
    assert starts == []
    assert wire_task_recovery(app, config) is worker
    assert callable(start_task_recovery(app, config))
    assert callable(start_task_recovery(app, config))
    assert len(starts) == 1


def test_unknown_intents_do_not_starve_later_keys(cancel_store):
    repo, tasks, _, _ = cancel_store
    _cancel(cancel_store, count=3, dispatched=True)
    calls = []
    router = SimpleNamespace(enqueue_cancel_attempt=lambda **kwargs:
        calls.append(kwargs['idempotency_key']))
    worker = _worker(tasks, router=router, batch_size=1)
    assert [worker.tick().scanned for _ in range(5)] == [1, 1, 1, 0, 1]
    tokens = [row['control_token'] for row in _intent_rows(repo.db_path)]
    assert calls == [*tokens, tokens[0]]


@pytest.mark.parametrize('drift', ['owner', 'attempt', 'path'])
def test_ack_rereads_source_authority_after_external_publication(cancel_store, drift):
    repo, tasks, _, _ = cancel_store
    receipt = _cancel(cancel_store, dispatched=True)[0]

    def emit(*args, **kwargs):
        with sqlite3.connect(repo.db_path) as connection:
            if drift == 'owner':
                connection.execute("UPDATE tasks SET requested_by='other-owner' WHERE task_id=?",
                    (receipt.child_task_ref,))
            elif drift == 'attempt':
                connection.execute("UPDATE tasks SET attempt_id='new-attempt' WHERE task_id=?",
                    (receipt.child_task_ref,))
            else:
                connection.execute("UPDATE agent_delegation_task_scopes SET task_path_json='[]' "
                    'WHERE task_ref=?', (receipt.child_task_ref,))
        return {}

    result = _worker(tasks, publisher=SimpleNamespace(emit=emit)).tick()
    assert result.errors + result.stale == 1
    assert _intent_rows(repo.db_path)[0]['child_cancel_event_pending'] == 1
    assert _intent_rows(repo.db_path)[0]['command_ref'] is None


def test_finish_cannot_overwrite_existing_command_or_claim_child_stop(cancel_store):
    from fleet_core.delegation import DelegationError
    repo, tasks, _, _ = cancel_store
    _cancel(cancel_store, dispatched=True)
    with sqlite3.connect(repo.db_path) as connection:
        connection.execute("UPDATE agent_delegation_cancel_intents SET command_ref='first-command'")
    snapshot = tasks.delegation_cancel_recovery_candidates(limit=1)[0]
    assert tasks.complete_delegation_cancel_recovery(snapshot,
        state='control_pending', command_ref='different-command') is False
    with pytest.raises(DelegationError):
        tasks.complete_delegation_cancel_recovery(snapshot, state='child_cancelled')
    assert _intent_rows(repo.db_path)[0] == snapshot


def test_absent_optional_schema_is_not_installed_by_worker(admission_store):
    repo, tasks, _, _ = admission_store
    with sqlite3.connect(repo.db_path) as connection:
        before = tuple(connection.iterdump())
    assert _worker(tasks).tick().scanned == 0
    with sqlite3.connect(repo.db_path) as connection:
        assert tuple(connection.iterdump()) == before
        assert connection.execute("SELECT 1 FROM sqlite_master WHERE "
            "name='agent_delegation_cancel_intents'").fetchone() is None


@pytest.mark.parametrize('option,value', [
    ('task_cancel_recovery_enabled', 'true'), ('task_cancel_recovery_batch_size', 17),
    ('task_cancel_recovery_interval_s', True), ('task_cancel_recovery_interval_s', float('nan')),
    ('task_cancel_recovery_interval_s', 0), ('task_cancel_recovery_interval_s', 61),
])
def test_config_rejects_invalid_recovery_settings(tmp_path, option, value):
    from hub.config import FleetConfig
    with pytest.raises(ValueError, match='invalid task cancel recovery configuration'):
        FleetConfig.from_root(tmp_path, **{option: value})


def test_bootstrap_default_off_and_explicit_gate_construct_no_threads(tmp_path, monkeypatch):
    from hub.bootstrap import create_app
    from hub.config import FleetConfig
    starts = []
    monkeypatch.setattr(threading.Thread, 'start', lambda self: starts.append(self.name))
    config = FleetConfig.from_root(tmp_path, serve_frontend=False)
    assert config.task_cancel_recovery_enabled is False
    app = create_app(config)
    assert 'task_cancel_recovery' not in app.extensions['fleet']['services']
    enabled = FleetConfig.from_root(tmp_path, serve_frontend=False,
        task_cancel_recovery_enabled=True)
    app = create_app(enabled)
    assert 'task_cancel_recovery' in app.extensions['fleet']['services']
    assert starts == []


def test_duplicate_workers_publish_one_original_supervisor_command(cancel_store, tmp_path):
    from fleet_core import control
    from hub.application.control_router import ControlRouter
    from hub.application.supervisor_service import SupervisorService
    from hub.infrastructure.session_repository import SessionRepository
    from hub.infrastructure.supervisor_command_repository import (
        SupervisorCommandRepository,
    )

    repo, tasks, source, _ = cancel_store
    _cancel(cancel_store, dispatched=True)
    intent = _intent_rows(repo.db_path)[0]
    tasks.acknowledge_delegation_cancel_event(operation_ref=intent['operation_ref'],
        owner_id=source.owner_id)
    sessions = SessionRepository(tmp_path / 'sessions.db')
    sessions.init()
    sessions.upsert_session({'session_id': 'managed-child-session', 'machine_id': 'child-machine',
        'managed': True, 'process_group_id': 'child-pg', 'attempt_id': intent['actual_attempt_ref']})
    private, _ = control.generate_ed25519_keypair()
    commands = SupervisorCommandRepository(tmp_path / 'commands.db')
    commands.init()
    supervisor = SupervisorService(signing_key=private, command_repository=commands)
    barrier = threading.Barrier(2)
    calls = []
    workers = []
    for _ in range(2):
        router = ControlRouter(supervisor=supervisor, task_repository=tasks, session_repo=sessions)

        def enqueue(_router=router, **kwargs):
            calls.append(kwargs)
            barrier.wait(timeout=3)
            return _router.enqueue_cancel_attempt(**kwargs)

        workers.append(_worker(tasks, router=SimpleNamespace(enqueue_cancel_attempt=enqueue)))
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda worker: worker.tick(), workers))
    assert calls[0] == calls[1]
    assert sum(result.controls_observed for result in results) == 1
    command = supervisor.find_idempotency(intent['control_token'])
    assert command is not None
    assert _intent_rows(repo.db_path)[0]['command_ref'] == command['command_id']
    with sqlite3.connect(tmp_path / 'commands.db') as connection:
        assert connection.execute('SELECT count(*) FROM supervisor_commands').fetchone()[0] == 1
    assert repo.budget(source)['held'].max_tokens == 1


def test_explicit_worker_lifecycle_stops_background_recovery():
    from hub.application.task_cancel_recovery_worker import (
        start_task_cancel_recovery_worker,
    )
    called = threading.Event()
    stop = start_task_cancel_recovery_worker(SimpleNamespace(tick=called.set), interval_s=1)
    try:
        assert called.wait(timeout=2)
    finally:
        stop()
    assert not any(thread.name == 'task-cancel-recovery' and thread.is_alive()
        for thread in threading.enumerate())


@pytest.mark.parametrize('gate', ['false', 1, None])
def test_lifecycle_requires_explicit_boolean_gate(gate):
    from hub.composition.task_recovery import start_task_recovery, wire_task_recovery
    app = SimpleNamespace(extensions={}, config={})
    config = SimpleNamespace(task_cancel_recovery_enabled=gate)
    for operation in (wire_task_recovery, start_task_recovery):
        with pytest.raises(ValueError, match='invalid task cancel recovery gate'):
            operation(app, config)
    assert app.extensions == {}


def test_real_publisher_ephemeral_event_is_not_acknowledged(cancel_store):
    from hub.application.event_publisher import EventPublisher
    repo, tasks, _, _ = cancel_store
    _cancel(cancel_store)

    def append(event):
        raise OSError('event log unavailable')

    publisher = EventPublisher(SimpleNamespace(append=append))
    delivered = []
    publisher.subscribe(delivered.append)
    result = _worker(tasks, publisher=publisher).tick()
    assert delivered[0]['durable'] is False
    assert result.events_accepted == 0
    assert result.errors == 1
    assert _intent_rows(repo.db_path)[0]['child_cancel_event_pending'] == 1
