"""Fixed-cardinality observations cannot alter the durable queue contract."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
import json
import logging
import sqlite3
from unittest.mock import Mock

import pytest

from fleet_core.prompt_queue import QueueError
from hub.application.errors import ApplicationError
from hub.application.prompt_queue_dispatcher import PromptQueueDispatcher
from hub.application.prompt_queue_telemetry import PromptQueueTelemetry
from tests.test_prompt_queue_repository import (store, submit, mutate, idle_for,
                                               insert_command)  # noqa: F401
from tests.test_prompt_queue_service import app, SID, OWNER  # noqa: F401


def test_fixed_fields_thread_safe_counters_and_latency_buckets():
    telemetry = PromptQueueTelemetry()
    with ThreadPoolExecutor(max_workers=8) as workers:
        list(workers.map(lambda _: telemetry.increment('recovered_operation'), range(100)))
    telemetry.promoted(6)
    telemetry.promoted(120)
    snapshot = telemetry.snapshot()
    assert snapshot['recovered_operation'] == 100
    assert snapshot['promotion_latency'] == {
        'count': 2, 'sum_s': 126.0, 'max_s': 120,
        'buckets': {'1': 0, '5': 0, '30': 1, '120': 2,
                    '600': 2, '3600': 2, '86400': 2, '+Inf': 2}}
    assert snapshot['process_lifetime'] is True
    assert snapshot['duplicate_command_audit_complete'] is False
    with pytest.raises(ValueError):
        telemetry.increment('session_id')
    with pytest.raises(ValueError):
        telemetry.promoted(float('nan'))
    snapshot['promotion_latency']['buckets']['1'] = 999
    assert telemetry.snapshot()['promotion_latency']['buckets']['1'] == 0


def test_submit_and_mutation_recovery_keep_wire_fields_unchanged(store):
    repo, scope, _ = store
    first = submit(repo, scope)
    assert repo.telemetry.snapshot()['recovered_operation'] == 0
    assert submit(repo, scope)['replayed'] is True
    assert repo.telemetry.snapshot()['recovered_operation'] == 1
    action = {'type': 'pause', 'item_id': first['item']['item_id']}
    original = mutate(repo, scope, first['revision'], action)
    assert repo.telemetry.snapshot()['recovered_operation'] == 1
    replay = mutate(repo, scope, first['revision'], action)
    assert set(replay) == set(original) == {'receipt', 'snapshot'}
    assert replay['receipt'] == original['receipt']
    assert repo.telemetry.snapshot()['recovered_operation'] == 2


def test_conflict_replay_counts_recovery_without_another_conflict(store):
    repo, scope, _ = store
    first = submit(repo, scope)
    action = {'type': 'pause', 'item_id': first['item']['item_id']}
    for attempt in range(2):
        with pytest.raises(QueueError, match='queue_changed'):
            mutate(repo, scope, '1', action)
        metrics = repo.telemetry.snapshot()
        assert metrics['mutation_conflict'] == 1
        assert metrics['recovered_operation'] == attempt
    with pytest.raises(QueueError, match='idempotency_conflict'):
        mutate(repo, scope, first['revision'], action)
    assert repo.telemetry.snapshot()['mutation_conflict'] == 1


def test_public_lookup_counts_recovery_only_after_a_durable_match(app):
    service = app.extensions['fleet']['services']['prompt_queue']
    service.submit(SID, {'client_token': 'recover', 'text': 'private prompt'}, OWNER)
    service.find_operation(SID, {'client_token': 'recover'}, OWNER)
    assert service.telemetry.snapshot()['recovered_operation'] == 1
    with pytest.raises(QueueError, match='queue_operation_not_found'):
        service.find_operation(SID, {'client_token': 'missing'}, OWNER)
    assert service.telemetry.snapshot()['recovered_operation'] == 1


def test_successful_promotion_records_wait_after_commit(store):
    repo, scope, clock = store
    submit(repo, scope)
    clock[0] += 12

    def issue(conn, current_scope, text, item_id):
        assert repo.telemetry.snapshot()['promotion_latency']['count'] == 0
        return insert_command(conn, current_scope, 'committed-command')

    repo.promote(scope, idle_for(scope), issue)
    assert repo.telemetry.snapshot()['promotion_latency']['count'] == 1
    assert repo.telemetry.snapshot()['promotion_latency']['sum_s'] == 12
    assert repo.telemetry.snapshot()['duplicate_command_created'] == 0


def test_final_account_revocation_does_not_record_a_promotion(app, monkeypatch):
    services = app.extensions['fleet']['services']
    service = services['prompt_queue']
    service.submit(SID, {'client_token': 'revoke-race', 'text': 'retained'}, OWNER)
    original = service.sessions._check_personal_account

    def revoked_at_issue(row, actor, **kwargs):
        if kwargs.get('connection') is not None:
            raise ApplicationError('provider_account_not_ready', '', 409)
        return original(row, actor)

    monkeypatch.setattr(service.sessions, '_check_personal_account', revoked_at_issue)
    summary = PromptQueueDispatcher(service, dispatch_enabled=True).tick()
    assert summary.promoted == 0 and summary.errors == 1
    assert service.telemetry.snapshot()['promotion_latency']['count'] == 0
    assert service.telemetry.snapshot()['duplicate_command_created'] == 0
    assert service.snapshot(SID, OWNER)['items'][0]['state'] == 'pending'
    assert services['supervisor'].poll('m1') == []


@pytest.mark.parametrize('failure', ['issuer', 'commit'])
def test_promotion_rollback_never_records_latency_or_duplicate(store, monkeypatch, failure):
    repo, scope, _ = store
    item_id = submit(repo, scope)['item']['item_id']
    with sqlite3.connect(repo.db_path) as conn:
        insert_command(conn, scope, 'already-durable')
        conn.execute('UPDATE supervisor_commands SET idempotency_key=?', ('prompt-queue:' + item_id,))

    def issue(conn, current_scope, text, item_id):
        result = insert_command(conn, current_scope, 'new-command')
        if failure == 'issuer':
            raise RuntimeError('issuer failure')
        return result

    if failure == 'commit':
        original = repo._transaction

        @contextmanager
        def fail_commit(**kwargs):
            with original(**kwargs) as conn:
                yield conn
                raise RuntimeError('commit failure')

        monkeypatch.setattr(repo, '_transaction', fail_commit)
    with pytest.raises(RuntimeError, match='failure'):
        repo.promote(scope, idle_for(scope), issue)
    assert repo.telemetry.snapshot()['promotion_latency']['count'] == 0
    assert repo.telemetry.snapshot()['duplicate_command_created'] == 0
    with sqlite3.connect(repo.db_path) as conn:
        assert conn.execute("SELECT count(*) FROM supervisor_commands WHERE command_id='new-command'").fetchone()[0] == 0


def test_idempotent_reuse_is_not_a_duplicate_created(store):
    repo, scope, _ = store
    item_id = submit(repo, scope)['item']['item_id']
    with sqlite3.connect(repo.db_path) as conn:
        insert_command(conn, scope, 'already-durable')
        conn.execute('UPDATE supervisor_commands SET idempotency_key=?', ('prompt-queue:' + item_id,))
    repo.promote(scope, idle_for(scope), lambda *_: {'command_id': 'already-durable'})
    assert repo.telemetry.snapshot()['duplicate_command_created'] == 0


def test_two_observed_persistent_commands_increment_duplicate_after_commit(store):
    repo, scope, _ = store
    item_id = submit(repo, scope)['item']['item_id']
    with sqlite3.connect(repo.db_path) as conn:
        insert_command(conn, scope, 'already-durable')
        conn.execute('UPDATE supervisor_commands SET idempotency_key=?', ('prompt-queue:' + item_id,))

    def broken_issuer(conn, current_scope, text, item_id):
        # Simulate a faulty issuer ignoring the item's stable key. Both rows
        # must actually survive commit before this process reports a duplicate.
        assert repo.telemetry.snapshot()['duplicate_command_created'] == 0
        return insert_command(conn, current_scope, 'unexpected-second')

    repo.promote(scope, idle_for(scope), broken_issuer)
    with sqlite3.connect(repo.db_path) as conn:
        assert conn.execute('SELECT count(*) FROM supervisor_commands').fetchone()[0] == 2
    assert repo.telemetry.snapshot()['duplicate_command_created'] == 1


def test_replaced_command_is_not_a_persistent_duplicate(store):
    repo, scope, _ = store
    item_id = submit(repo, scope)['item']['item_id']
    with sqlite3.connect(repo.db_path) as conn:
        insert_command(conn, scope, 'already-durable')
        conn.execute('UPDATE supervisor_commands SET idempotency_key=?', ('prompt-queue:' + item_id,))

    def replacing_issuer(conn, current_scope, text, item_id):
        conn.execute("DELETE FROM supervisor_commands WHERE command_id='already-durable'")
        return insert_command(conn, current_scope, 'replacement')

    repo.promote(scope, idle_for(scope), replacing_issuer)
    assert repo.telemetry.snapshot()['duplicate_command_created'] == 0


def test_gauges_use_bounded_existing_indexes_and_no_decryption(store, monkeypatch):
    repo, scope, clock = store
    submit(repo, scope)
    clock[0] += 5
    submit(repo, scope, 'second')
    repo.promote(scope, idle_for(scope), lambda conn, scope, *_: insert_command(conn, scope, 'active'))
    repo.reconcile(scope, replace(idle_for(scope), command_id='active', execution='unknown'))
    clock[0] += 10
    monkeypatch.setattr(repo, '_decrypt', lambda *_: pytest.fail('metrics decrypted a body'))
    assert repo.telemetry_gauges() == {'pending_count': 1, 'oldest_pending_age': 10.0,
                                      'unknown_count': 1, 'gauges_complete': True}
    with sqlite3.connect(repo.db_path) as conn:
        queries = [
            "SELECT created_s FROM prompt_queue_items INDEXED BY idx_prompt_queue_pending WHERE state IN ('pending','paused','blocked') ORDER BY session_id,position,item_id LIMIT 2",
            "SELECT state FROM prompt_queue_items INDEXED BY uq_prompt_queue_active WHERE state IN ('committed','running','unknown') ORDER BY session_id LIMIT 2"]
        plans = [' '.join(str(row) for row in conn.execute('EXPLAIN QUERY PLAN ' + query)) for query in queries]
    assert 'idx_prompt_queue_pending' in plans[0]
    assert 'uq_prompt_queue_active' in plans[1]
    assert all('TEMP B-TREE' not in plan for plan in plans)


def test_truncated_gauges_do_not_claim_partial_counts_or_age(store):
    repo, scope, _ = store
    submit(repo, scope)
    submit(repo, scope, 'second')
    assert repo.telemetry_gauges(limit=1) == {
        'pending_count': None, 'oldest_pending_age': None,
        'unknown_count': 0, 'gauges_complete': False}
    for index in range(2):
        other = replace(scope, session_id=f'runner_other_{index}')
        submit(repo, other, f'other-{index}')
        repo.promote(other, idle_for(other),
                     lambda conn, scope, *_, index=index: insert_command(conn, scope, f'active-{index}'))
    assert repo.telemetry_gauges(limit=1)['unknown_count'] is None
    assert repo.telemetry_gauges(limit=1)['gauges_complete'] is False


def test_summary_rate_is_shared_fixed_and_contains_no_private_values(store, caplog):
    repo, scope, _ = store
    now = [1.0]
    repo.telemetry = PromptQueueTelemetry(clock=lambda: now[0])
    submit(repo, scope, 'private-client-token', 'private prompt body')
    service = Mock(repository=repo)
    first, second = PromptQueueDispatcher(service), PromptQueueDispatcher(service)
    with caplog.at_level(logging.INFO, logger='hub.application.prompt_queue_dispatcher'):
        first._emit_telemetry()
        second._emit_telemetry()
        now[0] += 29
        second._emit_telemetry()
        assert len(caplog.records) == 1
        now[0] += 1
        second._emit_telemetry()
    assert len(caplog.records) == 2
    for message in (record.getMessage() for record in caplog.records):
        summary = json.loads(message)
        assert summary['event'] == 'prompt_queue_telemetry'
        assert summary['pending_count'] == 1
        assert summary['gauges_complete'] is True
        assert summary['duplicate_command_audit_complete'] is False
        assert len(message) < 2048
        assert not any(private in message for private in (
            scope.actor, scope.session_id, scope.machine_id, scope.attempt_id,
            'pqi_', 'private-client-token', 'private prompt body',
            'session_id', 'item_id', 'command_id', 'request_id', 'token', 'text'))


def test_telemetry_failures_never_block_queue_mutation_promotion_or_dispatch(app, monkeypatch):
    services = app.extensions['fleet']['services']
    service = services['prompt_queue']
    broken = Mock()
    broken.increment.side_effect = RuntimeError('telemetry down')
    broken.promoted.side_effect = RuntimeError('telemetry down')
    broken.claim_summary.side_effect = RuntimeError('telemetry down')
    service.repository.telemetry = service.telemetry = broken
    original = service.submit(SID, {'client_token': 'q1', 'text': 'first'}, OWNER)
    assert service.submit(SID, {'client_token': 'q1', 'text': 'first'}, OWNER)['replayed']
    request = {'request_id': 'pause', 'expected_revision': original['revision'],
               'action': {'type': 'pause', 'item_id': original['item']['item_id']}}
    paused = service.mutate(SID, request, OWNER)
    assert service.mutate(SID, request, OWNER)['receipt'] == paused['receipt']
    service.find_operation(SID, {'request_id': 'pause'}, OWNER)
    service.mutate(SID, {'request_id': 'resume', 'expected_revision': paused['snapshot']['revision'],
                        'action': {'type': 'resume', 'item_id': original['item']['item_id']}}, OWNER)
    dispatcher = PromptQueueDispatcher(service, dispatch_enabled=True)
    assert dispatcher.tick().promoted == 1
    assert len(services['supervisor'].poll('m1')) == 1


def test_gauge_failure_emits_incomplete_summary_without_stale_values(store, monkeypatch, caplog):
    repo, _, _ = store
    repo.telemetry.gauges({'pending_count': 42, 'oldest_pending_age': 100,
                           'unknown_count': 2, 'gauges_complete': True})
    monkeypatch.setattr(repo, 'telemetry_gauges', Mock(side_effect=sqlite3.OperationalError('no store')))
    dispatcher = PromptQueueDispatcher(Mock(repository=repo))
    with caplog.at_level(logging.INFO, logger='hub.application.prompt_queue_dispatcher'):
        dispatcher._emit_telemetry()
    summary = json.loads(caplog.records[0].getMessage())
    assert summary['pending_count'] is None and summary['unknown_count'] is None
    assert summary['oldest_pending_age'] is None and summary['gauges_complete'] is False
