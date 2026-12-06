"""Rejected native input may become one explicit, original queue operation."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
import sqlite3
from types import SimpleNamespace

import pytest

from fleet_core.prompt_queue import QueueError, parse_mutation, parse_submission
from fleet_core.runtime_input import (
    InterruptOutcome, RuntimeInputError, SteeringOutcome, runtime_target_digest,
)
from hub.domain.prompt_queue import QueueScope
from hub.infrastructure.prompt_queue_repository import PromptQueueRepository, _QUEUE_WRITER
from hub.infrastructure.runtime_input_repository import RuntimeInputRepository
from hub.infrastructure.supervisor_command_repository import SupervisorCommandRepository
from tests.test_runtime_input_service import GEN, SID, deliver, runtime, submit  # noqa: F401


@pytest.fixture
def fallback(runtime):
    service, state, clock, public = runtime
    queue = PromptQueueRepository(service.repository.db_path, key=bytes(range(32)),
                                  clock=lambda: clock[0])
    queue.init()
    scope = QueueScope('owner', SID, 'm1', 'a1', 'e'*64, True, True, 'session_busy', True)
    state['queue_scope'] = scope
    state['queue_reads'] = []

    def current(session_id, actor, *, connection=None):
        assert connection is not None and connection.in_transaction
        state['queue_reads'].append((session_id, actor))
        return state['row'], state['queue_scope']

    service.prompt_queue = SimpleNamespace(repository=queue, read_context=current)
    return service, state, clock, public


def rejected(service, *, operation='steer', token='token-1', outcome='rejected'):
    original = (submit(service, client_token=token) if operation == 'steer' else
                service.submit('owner', SID, operation, {'client_token': token,
                    'expected_runtime_generation': GEN}))
    deliver(service, original['command_id'])
    if outcome is not None:
        kind = SteeringOutcome if operation == 'steer' else InterruptOutcome
        args = (original['request_id'], outcome,
                'no_active_turn' if outcome == 'rejected' else
                'native_ack' if outcome == 'accepted' else 'native_input_unknown')
        value = kind(*args) if operation == 'steer' else kind(*args, False)
        service.repository.record_outcome('m1', original['command_id'], value)
    return original


def convert(service, original, token='fallback-1'):
    return service.queue_fallback('owner', SID, original['request_id'],
                                  {'client_token': token})


def counts(service):
    with sqlite3.connect(service.repository.db_path) as conn:
        return tuple(conn.execute('SELECT count(*) FROM '+table).fetchone()[0]
                     for table in ('prompt_queue_items', 'prompt_queue_events',
                                   'prompt_queue_rate_windows', 'runtime_input_lanes',
                                   'supervisor_commands'))


def test_original_rejected_text_is_atomically_queued_without_second_native_command(fallback):
    service, _, _, _ = fallback
    original = rejected(service)
    assert counts(service) == (0, 0, 0, 1, 1)
    result = convert(service, original)
    assert set(result) == {'receipt', 'queue', 'replayed'}
    assert result['receipt']['request_id'] == original['request_id']
    assert result['receipt']['state'] == 'rejected'
    assert result['receipt']['writer_blocked'] is False
    assert result['queue'] == {'item_id': 'pqi_ri_'+original['request_id'][3:],
        'state': 'pending', 'command_id': None, 'revision': '3'}
    assert result['replayed'] is False
    assert 'private supplement' not in json.dumps(result)
    assert counts(service) == (1, 2, 1, 0, 1)
    queue = service.prompt_queue.repository
    scope = service.prompt_queue.read_context(SID, 'owner', connection=SimpleNamespace(in_transaction=True))[1]
    assert queue.snapshot(scope)['items'][0]['text'] == 'private supplement'
    with sqlite3.connect(service.repository.db_path) as conn:
        assert conn.execute("SELECT item_id,kind,reason_code,actor_id,submitter_id "
            "FROM prompt_queue_events WHERE kind='runtime_input_fallback'").fetchall() == [
                (result['queue']['item_id'], 'runtime_input_fallback', original['request_id'], 'owner', 'owner')]


@pytest.mark.parametrize('outcome,operation', [
    ('accepted', 'steer'), ('unknown', 'steer'), (None, 'steer'), ('rejected', 'interrupt')])
def test_only_first_explicit_rejected_steer_can_fallback(fallback, outcome, operation):
    service, _, _, _ = fallback
    original = rejected(service, operation=operation, outcome=outcome)
    before = counts(service)
    with pytest.raises(RuntimeInputError, match='queue_fallback_unavailable'):
        convert(service, original)
    assert counts(service) == before


def test_same_token_concurrency_and_restart_recover_one_original_item(fallback):
    service, _, _, _ = fallback
    original = rejected(service)
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda _: convert(service, original), range(6)))
    assert len({result['queue']['item_id'] for result in results}) == 1
    assert sum(not result['replayed'] for result in results) == 1
    assert counts(service) == (1, 2, 1, 0, 1)
    service.repository = RuntimeInputRepository(service.repository.db_path, key=None)
    recovered = service.lookup_queue_fallback('owner', SID, original['request_id'],
                                              {'client_token': 'fallback-1'})
    assert recovered['queue']['item_id'] == results[0]['queue']['item_id']
    assert recovered['replayed'] is True


def test_distinct_fallback_tokens_have_one_winner_and_no_alias(fallback):
    service, _, _, _ = fallback
    original = rejected(service)

    def attempt(token):
        try:
            return convert(service, original, token)
        except (QueueError, RuntimeInputError) as exc:
            return exc.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, ('first-fallback', 'second-fallback')))
    assert sum(isinstance(result, dict) for result in results) == 1
    assert 'idempotency_conflict' in results
    assert counts(service) == (1, 2, 1, 0, 1)


def test_normal_queue_token_cannot_alias_fallback_even_with_identical_text(fallback):
    service, state, _, _ = fallback
    queue = service.prompt_queue.repository
    prior = queue.submit(state['queue_scope'], parse_submission({
        'client_token': 'fallback-1', 'text': 'private supplement'}))
    queue.mutate(state['queue_scope'], parse_mutation({'request_id': 'cancel-prior',
        'expected_revision': prior['revision'],
        'action': {'type': 'cancel', 'item_id': prior['item']['item_id']}}))
    original = rejected(service)
    before = counts(service)
    with pytest.raises((QueueError, RuntimeInputError), match='idempotency_conflict'):
        convert(service, original)
    assert counts(service) == before


@pytest.mark.parametrize('change', ['machine', 'attempt', 'control', 'queue', 'source', 'actor',
                                  'binding_control', 'binding_missing', 'account', 'workspace'])
def test_current_original_and_queue_authorities_are_rechecked_inside_writer(fallback, change):
    service, state, _, _ = fallback
    original = rejected(service)
    before = counts(service)
    if change in {'machine', 'attempt'}:
        field = 'machine_id' if change == 'machine' else 'attempt_id'
        state['queue_scope'] = replace(state['queue_scope'], **{field: 'other'})
    elif change == 'control':
        state['queue_scope'] = replace(state['queue_scope'], can_control=False)
    elif change == 'queue':
        state['queue_scope'] = replace(state['queue_scope'], can_enqueue=False,
                                       reason_code='queue_unsupported')
    elif change == 'source':
        state['row']['machine_id'] = 'different-source'
    elif change == 'binding_control':
        state['binding'] = replace(state['binding'], can_control=False)
    elif change == 'binding_missing':
        state['binding'] = None
    elif change in {'account', 'workspace'}:
        binding = state['binding']
        changes = {change+'_digest': 'f'*64}
        changes['target_digest'] = runtime_target_digest(
            machine_id=binding.machine_id, session_id=binding.session_id,
            attempt_id=binding.attempt_id,
            account_digest=changes.get('account_digest', binding.account_digest),
            workspace_digest=changes.get('workspace_digest', binding.workspace_digest))
        state['binding'] = replace(binding, **changes)
    else:
        state['active'] = False
    with pytest.raises((RuntimeInputError, QueueError)):
        convert(service, original)
    assert counts(service) == before


def test_actor_revocation_during_queue_admission_rolls_back_everything(fallback):
    service, state, _, _ = fallback
    original = rejected(service)
    before = counts(service)
    reader = service.prompt_queue.read_context

    def revoke(*args, **kwargs):
        result = reader(*args, **kwargs)
        state['active'] = False
        return result

    service.prompt_queue.read_context = revoke
    with pytest.raises(RuntimeInputError, match='authorization_revoked'):
        convert(service, original)
    assert counts(service) == before


@pytest.mark.parametrize('statement', ['COMMIT', 'ROLLBACK'])
def test_admission_cannot_end_original_transaction(fallback, statement):
    service, _, _, _ = fallback
    original = rejected(service)
    before = counts(service)
    reader = service.prompt_queue.read_context

    def end_transaction(*args, **kwargs):
        kwargs['connection'].execute(statement)
        return reader(*args, **kwargs)

    service.prompt_queue.read_context = end_transaction
    with pytest.raises(RuntimeInputError, match='runtime_input_unavailable'):
        convert(service, original)
    assert counts(service) == before


@pytest.mark.parametrize('body', ['missing', 'corrupt', 'content_digest', 'binding_digest'])
def test_original_body_must_authenticate_before_any_queue_or_lane_change(fallback, body):
    service, _, _, _ = fallback
    original = rejected(service)
    with sqlite3.connect(service.repository.db_path) as conn:
        if body == 'missing':
            conn.execute('UPDATE runtime_input_operations SET body_cipher=NULL')
        elif body == 'corrupt':
            conn.execute('UPDATE runtime_input_operations SET body_cipher=?', (b'x'*28,))
        else:
            conn.execute('UPDATE runtime_input_operations SET '+body+'=?', ('f'*64,))
    before = counts(service)
    with pytest.raises(RuntimeInputError, match='runtime_input_body_unavailable'):
        convert(service, original)
    assert counts(service) == before


def test_expired_original_body_cannot_become_a_fresh_queue_item(fallback):
    service, _, clock, _ = fallback
    original = rejected(service)
    clock[0] += 7*86400
    before = counts(service)
    with pytest.raises(RuntimeInputError, match='runtime_input_body_unavailable'):
        convert(service, original)
    assert counts(service) == before


def test_same_fallback_token_cannot_associate_a_second_original_request(fallback):
    service, state, _, _ = fallback
    first = rejected(service)
    convert(service, first)
    # Finish/cancel the original queue item so a separate native request may
    # be admitted, preserving its immutable association and original token.
    with sqlite3.connect(service.repository.db_path) as conn:
        conn.execute("UPDATE prompt_queue_items SET state='cancelled',terminal_s=1000")
    second = rejected(service, token='second-native')
    before = counts(service)
    with pytest.raises((QueueError, RuntimeInputError), match='idempotency_conflict'):
        convert(service, second)
    assert counts(service) == before
    assert state['queue_scope'].target_digest != state['binding'].target_digest


def test_completed_source_and_changed_generation_do_not_replay_native_input(fallback):
    service, state, _, _ = fallback
    original = rejected(service)
    state['row']['current_state'] = 'completed'
    service.protocol_versions = frozenset()
    result = convert(service, original)
    assert result['queue']['state'] == 'pending'
    assert counts(service)[-1] == 1


@pytest.mark.parametrize('change', ['state', 'generation', 'command', 'missing'])
def test_only_exact_original_rejected_lane_is_released(fallback, change):
    service, _, _, _ = fallback
    original = rejected(service)
    with sqlite3.connect(service.repository.db_path) as conn:
        if change == 'state':
            conn.execute("UPDATE runtime_input_lanes SET state='unknown'")
        elif change == 'generation':
            conn.execute('UPDATE runtime_input_lanes SET runtime_generation=?', ('rig_'+'f'*64,))
        elif change == 'command':
            conn.execute("PRAGMA foreign_keys=OFF")
            conn.execute("UPDATE runtime_input_lanes SET command_id='different-command'")
        else:
            conn.execute('DELETE FROM runtime_input_lanes')
    before = counts(service)
    with pytest.raises(RuntimeInputError, match='writer_busy'):
        convert(service, original)
    assert counts(service) == before


def test_association_event_failure_rolls_back_item_rate_revision_and_lane(fallback, monkeypatch):
    service, _, _, _ = fallback
    original = rejected(service)
    queue = service.prompt_queue.repository
    original_event = queue._event

    def broken(conn, scope, item, kind, *args, **kwargs):
        if kind == 'runtime_input_fallback':
            raise RuntimeError('injected association failure')
        return original_event(conn, scope, item, kind, *args, **kwargs)

    monkeypatch.setattr(queue, '_event', broken)
    before = counts(service)
    with pytest.raises(RuntimeError, match='injected association failure'):
        convert(service, original)
    assert counts(service) == before
    with sqlite3.connect(service.repository.db_path) as conn:
        assert conn.execute('SELECT * FROM prompt_queue_sessions').fetchall() == []


def test_lookup_after_purge_is_metadata_only_readonly_and_never_resubmits(fallback, monkeypatch):
    service, state, _, _ = fallback
    original = rejected(service)
    created = convert(service, original)
    with sqlite3.connect(service.repository.db_path) as conn:
        conn.execute('UPDATE runtime_input_operations SET body_cipher=NULL')
        conn.execute("UPDATE prompt_queue_items SET state='cancelled',terminal_s=1001,body_cipher=NULL")
    before = counts(service)
    state['binding'] = None
    state['row']['current_state'] = 'completed'
    state['queue_scope'] = replace(state['queue_scope'], can_enqueue=False)
    service.repository = RuntimeInputRepository(service.repository.db_path, key=None)
    connect = service.repository._connect

    def guarded(*, read_only):
        assert read_only
        conn = connect(read_only=read_only)

        def deny_bodies(action, first, second, _database, _trigger):
            if (action == sqlite3.SQLITE_READ and (second in {'body_cipher', 'wire_json'}
                    or first in {'prompt_queue_events', 'supervisor_audit'})):
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        conn.set_authorizer(deny_bodies)
        return conn

    monkeypatch.setattr(service.repository, '_connect', guarded)
    monkeypatch.setattr(SupervisorCommandRepository, '_connect',
                        lambda *_: pytest.fail('lookup opened writable original store'))
    monkeypatch.setattr(PromptQueueRepository, '_decrypt',
                        lambda *_: pytest.fail('lookup decrypted body'))
    result = service.lookup_queue_fallback('owner', SID, original['request_id'],
                                          {'client_token': 'fallback-1'})
    assert result['queue']['item_id'] == created['queue']['item_id']
    assert result['queue']['state'] == 'cancelled'
    assert result['receipt']['state'] == 'rejected'
    assert counts(service) == before
    for actor, sid, rid, token in [('other', SID, original['request_id'], 'fallback-1'),
            ('owner', 'runner_other', original['request_id'], 'fallback-1'),
            ('owner', SID, 'ri_'+'0'*32, 'fallback-1'),
            ('owner', SID, original['request_id'], 'wrong-token')]:
        with pytest.raises(RuntimeInputError) as exc:
            service.lookup_queue_fallback(actor, sid, rid, {'client_token': token})
        assert exc.value.status == 404


def test_lookup_missing_is_readonly_and_never_creates_an_item(fallback):
    service, _, _, _ = fallback
    original = rejected(service)
    before = counts(service)
    with pytest.raises(RuntimeInputError, match='runtime_input_not_found'):
        service.lookup_queue_fallback('owner', SID, original['request_id'],
                                      {'client_token': 'fallback-1'})
    assert counts(service) == before


def test_protected_queue_writer_port_rejects_ordinary_or_foreign_connection(fallback, tmp_path):
    service, state, _, _ = fallback
    queue = service.prompt_queue.repository
    value = parse_submission({'client_token': 'port-token', 'text': 'text'})
    for path in (queue.db_path, tmp_path/'foreign.db'):
        with sqlite3.connect(path) as conn:
            conn.execute('BEGIN')
            with pytest.raises(QueueError, match='queue_unavailable'):
                queue._submit_in_transaction(conn, state['queue_scope'], value)
    with sqlite3.connect(tmp_path/'foreign.db') as conn:
        conn.execute('BEGIN IMMEDIATE')
        with pytest.raises(QueueError, match='queue_unavailable'):
            queue._submit_in_transaction(conn, state['queue_scope'], value,
                                         _writer=_QUEUE_WRITER)
    with sqlite3.connect(queue.db_path) as conn:
        with pytest.raises(QueueError, match='queue_unavailable'):
            queue._submit_in_transaction(conn, state['queue_scope'], value,
                                         _writer=_QUEUE_WRITER)
    assert counts(service) == (0, 0, 0, 0, 0)


def test_queue_schema_one_is_not_changed_and_partial_schema_fails_closed(fallback):
    service, _, _, _ = fallback
    original = rejected(service)
    with sqlite3.connect(service.repository.db_path) as conn:
        before = conn.execute("SELECT name,sql FROM sqlite_master WHERE name LIKE '%prompt_queue%' "
                              'ORDER BY name').fetchall()
    convert(service, original)
    with sqlite3.connect(service.repository.db_path) as conn:
        assert conn.execute("SELECT name,sql FROM sqlite_master WHERE name LIKE '%prompt_queue%' "
                            'ORDER BY name').fetchall() == before
        assert conn.execute("SELECT value FROM supervisor_meta WHERE key='prompt_queue_schema'").fetchone() == ('1',)
        conn.execute('DROP INDEX idx_prompt_queue_event_cursor')
    with pytest.raises(QueueError, match='queue_unavailable'):
        service.lookup_queue_fallback('owner', SID, original['request_id'], {'client_token': 'fallback-1'})
