from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import sqlite3

import pytest

from fleet_core.prompt_queue import QueueError, parse_mutation, parse_submission
from hub.domain.prompt_queue import CompletionEvidence, QueueScope
from hub.infrastructure.supervisor_command_repository import SupervisorCommandRepository
from hub.infrastructure.prompt_queue_repository import PromptQueueRepository
from hub.infrastructure.runtime_input_repository import RuntimeInputRepository


@pytest.fixture
def store(tmp_path):
    db = tmp_path / 'supervisor' / 'commands.db'
    SupervisorCommandRepository(db).init()
    clock = [1000.]
    repo = PromptQueueRepository(db, key=bytes(range(32)), clock=lambda: clock[0])
    repo.init()
    scope = QueueScope('owner', 'runner_one', 'm1', 'a1', 'a'*64, True, True, '')
    return repo, scope, clock


def submit(repo, scope, token='q1', text='hello'):
    return repo.submit(scope, parse_submission({'client_token': token, 'text': text}))


def install_runtime_lane(repo, scope, state='pending'):
    runtime = RuntimeInputRepository(repo.db_path, key=bytes(range(32)), clock=lambda: 1000.)
    runtime.migrate(enabled=True, backup_root=repo.db_path.parent / ('runtime-backup-' + state))
    request_id = 'ri_' + 'a' * 32
    command_id = 'runtime-command-' + state
    with sqlite3.connect(repo.db_path) as conn:
        conn.execute('INSERT INTO supervisor_commands(command_id,machine_id,session_id,attempt_id,action,nonce,wire_json,issued_s,expires_s,status) '
                     'VALUES(?,?,?,?,?,?,?,?,?,?)',
                     (command_id, scope.machine_id, scope.session_id, scope.attempt_id,
                      'steer_native_turn', request_id, '{}', 1, 2000, 'queued'))
        conn.execute('INSERT INTO runtime_input_operations(request_id,command_id,token_digest,actor_id,session_id,machine_id,attempt_id,operation,target_digest,account_digest,workspace_digest,content_digest,binding_digest,body_cipher,runtime_generation,created_s) '
                     'VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                     (request_id, command_id, 'a' * 64, scope.actor, scope.session_id,
                      scope.machine_id, scope.attempt_id, 'steer', scope.target_digest,
                      'c' * 64, 'd' * 64, 'e' * 64, 'f' * 64, b'x' * 28,
                      'rig_' + 'a' * 64, 1))
        conn.execute('INSERT INTO runtime_input_lanes(session_id,command_id,request_id,state,runtime_generation,updated_s) '
                     'VALUES(?,?,?,?,?,?)',
                     (scope.session_id, command_id, request_id, state,
                      'rig_' + 'a' * 64, 1))
    return request_id


def mutate(repo, scope, revision, action, token='m1'):
    return repo.mutate(scope, parse_mutation({'request_id': token, 'expected_revision': revision, 'action': action}))


def test_parallel_submission_and_restart_preserve_one_item(store):
    repo, scope, _ = store
    with ThreadPoolExecutor(max_workers=8) as workers:
        results = list(workers.map(lambda _: submit(repo, scope), range(8)))
    assert len({r['item']['item_id'] for r in results}) == 1
    assert sum(not r['replayed'] for r in results) == 1
    restarted = PromptQueueRepository(repo.db_path, key=bytes(range(32)), clock=lambda: 1000.)
    restarted.init()
    assert len(restarted.snapshot(scope)['items']) == 1


@pytest.mark.parametrize('state', ['pending', 'accepted', 'rejected', 'unknown'])
def test_runtime_input_lane_blocks_new_queue_item_but_not_existing_token_replay(store, state):
    repo, scope, _ = store
    first = submit(repo, scope, token='before-runtime')
    install_runtime_lane(repo, scope, state)
    replay = submit(repo, scope, token='before-runtime')
    assert replay['replayed'] is True
    with pytest.raises(QueueError, match='writer_busy'):
        submit(repo, scope, token='after-runtime')
    assert repo.snapshot(scope)['items'][0]['item_id'] == first['item']['item_id']


def test_partial_or_future_runtime_schema_fails_closed_without_creating_item(store):
    repo, scope, _ = store
    with sqlite3.connect(repo.db_path) as conn:
        conn.execute("INSERT INTO supervisor_meta(key,value) VALUES('runtime_input_schema','2')")
    with pytest.raises(QueueError, match='queue_unavailable'):
        submit(repo, scope, token='future-runtime')
    with sqlite3.connect(repo.db_path) as conn:
        conn.execute("DELETE FROM supervisor_meta WHERE key='runtime_input_schema'")
        conn.execute("CREATE TABLE runtime_input_lanes(session_id TEXT PRIMARY KEY)")
    with pytest.raises(QueueError, match='queue_unavailable'):
        submit(repo, scope, token='partial-runtime')
    assert repo.snapshot(scope)['items'] == []


def test_initial_submission_replay_after_edit_and_token_conflict(store):
    repo, scope, _ = store
    original = submit(repo, scope)
    item_id = original['item']['item_id']
    mutate(repo, scope, original['revision'], {'type': 'edit', 'item_id': item_id, 'text': 'changed'})
    assert submit(repo, scope)['item']['text'] == 'changed'
    with pytest.raises(QueueError, match='idempotency_conflict'):
        submit(repo, scope, text='different')
    with pytest.raises(QueueError, match='queue_operation_not_found'):
        repo.find_operation(replace(scope, actor='other'), client_token='q1')


def test_rejected_mutation_is_not_reapplied_when_revision_matches_later(store):
    repo, scope, _ = store
    first = submit(repo, scope)
    action = {'type': 'pause', 'item_id': first['item']['item_id']}
    future = str(int(first['revision'])+1)
    with pytest.raises(QueueError, match='queue_changed'):
        mutate(repo, scope, future, action)
    submit(repo, scope, 'q2')
    with pytest.raises(QueueError, match='queue_changed'):
        mutate(repo, scope, future, action)
    assert repo.snapshot(scope)['items'][0]['state'] == 'pending'


def test_edit_resume_does_not_extend_expiry_and_lookup_is_read_only(store):
    repo, scope, clock = store
    first = submit(repo, scope)
    item = first['item']
    clock[0] += 10
    result = mutate(repo, scope, first['revision'], {'type': 'edit', 'item_id': item['item_id'], 'text': 'edited'})
    assert result['snapshot']['items'][0]['expires_at'] == item['expires_at']
    clock[0] += 86400
    idle = CompletionEvidence(scope.session_id, None, 'a1', 'idle', True, scope.target_digest, '')
    assert repo.promote(scope, idle, lambda *_: pytest.fail('expired item promoted')) is None
    assert repo.history(scope)['items'][0]['state'] == 'expired'


def test_promotion_rollback_and_exact_completion(store):
    repo, scope, _ = store
    submit(repo, scope)
    idle = CompletionEvidence(scope.session_id, None, 'a1', 'idle', True, scope.target_digest, '')
    def broken(conn, scope, text, item_id):
        insert_command(conn, scope, 'command1')
        raise RuntimeError('injected')
    with pytest.raises(RuntimeError, match='injected'):
        repo.promote(scope, idle, broken)
    with sqlite3.connect(repo.db_path) as conn:
        assert conn.execute("SELECT count(*) FROM supervisor_commands WHERE command_id='command1'").fetchone()[0] == 0
    assert repo.snapshot(scope)['items'][0]['state'] == 'pending'
    result = repo.promote(scope, idle, lambda conn, scope, text, item_id: insert_command(conn, scope, 'command1'))
    assert result['command_id'] == 'command1'
    mismatched = replace(idle, command_id='other', execution='succeeded')
    repo.reconcile(scope, mismatched)
    assert repo.snapshot(scope)['active']['command_id'] == 'command1'
    repo.reconcile(scope, replace(idle, command_id='command1', execution='succeeded'))
    assert repo.snapshot(scope)['active'] is None


def insert_command(conn, scope, command_id):
    conn.execute('INSERT INTO supervisor_commands(command_id,machine_id,session_id,attempt_id,action,nonce,wire_json,issued_s,expires_s,status) VALUES(?,?,?,?,?,?,?,?,?,?)',
                 (command_id, scope.machine_id, scope.session_id, scope.attempt_id, 'append_user_turn', command_id, '{}', 1000, 1100, 'queued'))
    return {'command_id': command_id}


def test_corrupt_ciphertext_blocks_without_emitting_command(store):
    repo, scope, _ = store
    submit(repo, scope)
    with sqlite3.connect(repo.db_path) as conn:
        conn.execute('UPDATE prompt_queue_items SET body_cipher=?', (b'z'*50,))
    idle = CompletionEvidence(scope.session_id, None, 'a1', 'idle', True, scope.target_digest, '')
    assert repo.promote(scope, idle, lambda *_: pytest.fail('corrupt body promoted')) is None
    item = repo.snapshot(scope)['items'][0]
    assert item['state'] == 'blocked' and item['reason_code'] == 'queue_body_unavailable'
    assert item['text'] is None


def test_unknown_schema_rejected_without_repair(store):
    repo, _, _ = store
    with sqlite3.connect(repo.db_path) as conn:
        conn.execute("UPDATE supervisor_meta SET value='999' WHERE key='prompt_queue_schema'")
    with pytest.raises(QueueError, match='queue_unavailable'):
        repo.init()
    with sqlite3.connect(repo.db_path) as conn:
        assert conn.execute("SELECT value FROM supervisor_meta WHERE key='prompt_queue_schema'").fetchone()[0] == '999'


def idle_for(scope):
    return CompletionEvidence(scope.session_id, None, scope.attempt_id, 'idle', True, scope.target_digest, '')


def test_pause_head_requires_explicit_reorder(store):
    repo, scope, _ = store
    first = submit(repo, scope)
    second = submit(repo, scope, 'q2', 'second')
    paused = mutate(repo, scope, second['revision'], {'type': 'pause', 'item_id': first['item']['item_id']})
    assert repo.promote(scope, idle_for(scope), lambda *_: pytest.fail('paused head bypass')) is None
    moved = mutate(repo, scope, paused['snapshot']['revision'],
                   {'type': 'move', 'item_id': second['item']['item_id'], 'before_id': first['item']['item_id']}, 'm2')
    assert moved['snapshot']['items'][0]['item_id'] == second['item']['item_id']
    result = repo.promote(scope, idle_for(scope), lambda conn, scope, text, item_id: insert_command(conn, scope, 'command2'))
    assert result['item_id'] == second['item']['item_id']


def test_unknown_holds_active_slot_and_cannot_be_acknowledged(store):
    repo, scope, _ = store
    submit(repo, scope)
    second = submit(repo, scope, 'q2')
    repo.promote(scope, idle_for(scope), lambda conn, scope, text, item_id: insert_command(conn, scope, 'c1'))
    repo.reconcile(scope, replace(idle_for(scope), command_id='c1', execution='unknown', reason_code='result_missing'))
    snapshot = repo.snapshot(scope)
    assert snapshot['active']['state'] == 'unknown'
    with pytest.raises(QueueError, match='invalid_queue_action'):
        mutate(repo, scope, snapshot['revision'], {'type': 'acknowledge_failure', 'command_id': 'c1'})
    assert repo.promote(scope, idle_for(scope), lambda *_: pytest.fail('unknown bypass')) is None
    repo.reconcile(scope, replace(idle_for(scope), command_id='c1', execution='succeeded'))
    assert repo.promote(scope, idle_for(scope), lambda conn, scope, text, item_id: insert_command(conn, scope, 'c2'))['item_id'] == second['item']['item_id']


def test_known_failure_requires_matching_explicit_ack(store):
    repo, scope, _ = store
    submit(repo, scope)
    submit(repo, scope, 'q2')
    repo.promote(scope, idle_for(scope), lambda conn, scope, text, item_id: insert_command(conn, scope, 'c1'))
    repo.reconcile(scope, replace(idle_for(scope), command_id='c1', execution='failed', reason_code='engine_failed'))
    snapshot = repo.snapshot(scope)
    assert snapshot['barrier'] == {'code': 'review_required', 'command_id': 'c1'}
    assert snapshot['capabilities']['acknowledge_failure']
    assert repo.promote(scope, idle_for(scope), lambda *_: pytest.fail('failed bypass')) is None
    ack = mutate(repo, replace(scope, actor='operator2'), snapshot['revision'], {'type': 'acknowledge_failure', 'command_id': 'c1'})
    assert ack['snapshot']['barrier']['code'] == ''
    assert repo.promote(scope, idle_for(scope), lambda conn, scope, text, item_id: insert_command(conn, scope, 'c2'))


def test_direct_failure_ack_updates_shared_completion_ledger(store):
    repo, scope, _ = store
    submit(repo, scope)
    with sqlite3.connect(repo.db_path) as conn:
        conn.execute('CREATE TABLE native_followup_completions(command_id TEXT PRIMARY KEY,execution TEXT,target_digest TEXT,acknowledged INTEGER)')
        insert_command(conn, scope, 'direct1')
        conn.execute('INSERT INTO native_followup_completions VALUES(?,?,?,0)', ('direct1','failed',scope.target_digest))
        conn.execute("UPDATE prompt_queue_sessions SET barrier_code='review_required',barrier_command_id='direct1'")
    snapshot = repo.snapshot(scope)
    mutate(repo, scope, snapshot['revision'], {'type': 'acknowledge_failure', 'command_id': 'direct1'})
    with sqlite3.connect(repo.db_path) as conn:
        assert conn.execute('SELECT acknowledged FROM native_followup_completions').fetchone()[0] == 1


def test_mutation_denial_receipt_can_be_found_read_only(store):
    repo, scope, _ = store
    first = submit(repo, scope)
    with pytest.raises(QueueError, match='queue_changed'):
        mutate(repo, scope, '1', {'type': 'cancel', 'item_id': first['item']['item_id']})
    with sqlite3.connect(repo.db_path) as conn:
        before = conn.execute('SELECT sum(used) FROM prompt_queue_rate_windows').fetchone()[0]
    recovered = repo.find_operation(replace(scope, can_enqueue=False, can_control=False), request_id='m1')
    assert recovered['receipt']['outcome'] == 'rejected'
    assert recovered['receipt']['error'] == {'code': 'queue_changed', 'status': 409}
    with sqlite3.connect(repo.db_path) as conn:
        assert conn.execute('SELECT sum(used) FROM prompt_queue_rate_windows').fetchone()[0] == before


def test_read_permission_required_for_replay_and_lookup(store):
    repo, scope, _ = store
    submit(repo, scope)
    readonly = replace(scope, can_enqueue=False, can_control=False)
    assert submit(repo, readonly)['replayed']
    with pytest.raises(QueueError, match='control_unavailable'):
        submit(repo, readonly, 'new')
    invisible = replace(scope, can_read=False)
    with pytest.raises(QueueError, match='queue_not_found'):
        submit(repo, invisible)
    with pytest.raises(QueueError, match='queue_not_found'):
        repo.find_operation(invisible, client_token='q1')


def test_cross_operator_cancel_records_both_actors(store):
    repo, scope, _ = store
    first = submit(repo, scope)
    other = replace(scope, actor='other', can_enqueue=False, can_control=True)
    result = mutate(repo, other, first['revision'], {'type': 'cancel','item_id':first['item']['item_id']})
    assert result['snapshot']['items'] == []
    with sqlite3.connect(repo.db_path) as conn:
        assert conn.execute("SELECT actor_id,submitter_id FROM prompt_queue_events WHERE kind='cancel'").fetchone() == ('other','owner')


def test_lost_native_grant_projects_cancel_only_and_cannot_acknowledge(store):
    repo, scope, _ = store
    first = submit(repo, scope)
    denied = replace(scope, can_enqueue=False, can_control=True,
                     reason_code='provider_account_not_ready')
    snapshot = repo.snapshot(denied)
    assert snapshot['items'][0]['allowed_actions'] == ['cancel']
    assert snapshot['capabilities'] == {
        'enqueue': False, 'edit': False, 'move': False, 'cancel': True,
        'pause': False, 'resume': False, 'acknowledge_failure': False}
    with sqlite3.connect(repo.db_path) as conn:
        conn.execute("UPDATE prompt_queue_sessions SET barrier_code='review_required',barrier_command_id='c1'")
    snapshot = repo.snapshot(denied)
    assert not snapshot['capabilities']['acknowledge_failure']
    with pytest.raises(QueueError, match='provider_account_not_ready'):
        mutate(repo, denied, snapshot['revision'], {'type': 'acknowledge_failure', 'command_id': 'c1'})
    cancelled = mutate(repo, denied, snapshot['revision'],
                       {'type': 'cancel', 'item_id': first['item']['item_id']}, token='cancel1')
    assert cancelled['snapshot']['items'] == []
    assert repo.history(denied)['items'][0]['state'] == 'cancelled'


def test_target_change_blocks_never_rebinds_and_can_be_cancelled(store):
    repo, scope, _ = store
    first = submit(repo, scope)
    changed = replace(scope, target_digest='b'*64)
    assert repo.promote(changed, idle_for(changed), lambda *_: pytest.fail('target changed')) is None
    snapshot = repo.snapshot(changed)
    assert snapshot['items'][0]['state'] == 'blocked'
    assert snapshot['items'][0]['allowed_actions'] == ['cancel']
    mutate(repo, changed, snapshot['revision'], {'type':'cancel','item_id':first['item']['item_id']})
    with pytest.raises(QueueError, match='queue_target_changed'):
        submit(repo, changed, 'new')


def test_one_session_capacity_50_and_rate_replay_free(store):
    repo, scope, clock = store
    for n in range(50):
        submit(repo, scope, f'q{n}')
    with pytest.raises(QueueError, match='queue_capacity'):
        submit(repo, scope, 'q50')
    other_scope = replace(scope, session_id='runner_two')
    for n in range(10):
        submit(repo, other_scope, f'second{n}')
    with pytest.raises(QueueError, match='queue_rate_limited') as caught:
        submit(repo, other_scope, 'rate61')
    assert caught.value.retry_after == 20
    assert submit(repo, scope, 'q1')['replayed']
    clock[0] += 20
    assert submit(repo, other_scope, 'rate61')


def test_actor_and_global_capacity(store):
    repo, scope, _ = store
    # Populate capacity facts in other lanes without exercising model/runtime I/O.
    with sqlite3.connect(repo.db_path) as conn:
        conn.execute('INSERT INTO prompt_queue_sessions(session_id,target_digest,revision,next_position,updated_s) VALUES(?,?,?,?,?)',
                     ('runner_seed','a'*64,1,10001,1000))
        template = ('runner_seed','owner','m1','a1','a'*64,'c'*64,'c'*64,b'c'*28,1,'pending',1000,1000,87400,'')
        for n in range(500):
            conn.execute('INSERT INTO prompt_queue_items(item_id,submission_token_digest,position,session_id,operator_id,machine_id,attempt_id,target_digest,initial_content_digest,current_content_digest,body_cipher,body_revision,state,created_s,updated_s,expires_s,reason_code) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                         (f'seed{n}',f'{n:064x}',n+1,*template))
    with pytest.raises(QueueError, match='queue_capacity'):
        submit(repo, scope)
    with sqlite3.connect(repo.db_path) as conn:
        for n in range(500,10000):
            args = list(template)
            args[1] = 'other'
            conn.execute('INSERT INTO prompt_queue_items(item_id,submission_token_digest,position,session_id,operator_id,machine_id,attempt_id,target_digest,initial_content_digest,current_content_digest,body_cipher,body_revision,state,created_s,updated_s,expires_s,reason_code) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                         (f'seed{n}',f'{n:064x}',n+1,*args))
    with pytest.raises(QueueError, match='queue_capacity'):
        submit(repo, replace(scope, actor='fresh_actor'), 'global_limit')


@pytest.mark.parametrize('alteration', [
    'DROP INDEX idx_prompt_queue_pending',
    "UPDATE supervisor_meta SET value='2' WHERE key='prompt_queue_schema'",
    "DELETE FROM supervisor_meta WHERE key='prompt_queue_schema'",
])
def test_schema_drift_is_rejected_without_auto_repair(store, alteration):
    repo, _, _ = store
    with sqlite3.connect(repo.db_path) as conn:
        conn.execute(alteration)
        expected = conn.execute('SELECT name,sql FROM sqlite_master ORDER BY name').fetchall()
    with pytest.raises(QueueError, match='queue_unavailable'):
        repo.init()
    with sqlite3.connect(repo.db_path) as conn:
        assert conn.execute('SELECT name,sql FROM sqlite_master ORDER BY name').fetchall() == expected


def test_missing_db_and_missing_key_fail_closed(tmp_path):
    path = tmp_path/'not-created.db'
    with pytest.raises(QueueError, match='queue_unavailable'):
        PromptQueueRepository(path, key=bytes(range(32))).init()
    assert not path.exists()
    with pytest.raises(QueueError, match='queue_key_unavailable'):
        PromptQueueRepository(path, key=None).init()
    assert not path.exists()


def test_queue_encryption_has_no_plaintext_and_revision_aad_detects_tamper(store):
    repo, scope, _ = store
    submit(repo, scope, text='unique plaintext queue body')
    with sqlite3.connect(repo.db_path) as conn:
        cipher = conn.execute('SELECT body_cipher FROM prompt_queue_items').fetchone()[0]
        assert b'unique plaintext' not in cipher
        assert conn.execute('SELECT count(*) FROM supervisor_commands').fetchone()[0] == 0
        conn.execute('UPDATE prompt_queue_items SET body_revision=body_revision+1')
    assert repo.promote(scope, idle_for(scope), lambda *_: pytest.fail('wrong AAD')) is None
    assert repo.snapshot(scope)['items'][0]['reason_code'] == 'queue_body_unavailable'


def test_cursor_pagination_is_session_bound_and_events_have_no_body(store):
    repo, scope, _ = store
    initial = repo.events(scope)
    assert initial['reset_required'] and initial['events'] == []
    for n in range(3):
        result = submit(repo, scope, f'q{n}', f'private-{n}')
        mutate(repo, scope, result['revision'], {'type':'cancel','item_id':result['item']['item_id']}, f'm{n}')
    first = repo.history(scope, limit=2)
    second = repo.history(scope, limit=2, before=first['next_cursor'])
    assert len(first['items']) == 2 and len(second['items']) == 1 and second['next_cursor'] is None
    assert len({i['item_id'] for i in first['items']+second['items']}) == 3
    with pytest.raises(QueueError, match='invalid_cursor'):
        repo.history(replace(scope, session_id='runner_other'), before=first['next_cursor'])
    events = repo.events(scope, after=initial['next_cursor'])
    assert len(events['events']) == 6 and not events['reset_required']
    assert 'private-' not in repr(events)
    with pytest.raises(QueueError, match='invalid_cursor'):
        repo.events(scope, after=initial['next_cursor']+'tamper')


def test_nullable_text_primary_key_is_rejected(store):
    from hub.infrastructure.prompt_queue_schema import DDL
    repo, _, _ = store
    with sqlite3.connect(repo.db_path) as conn:
        conn.execute('DROP TABLE prompt_queue_mutations')
        conn.execute(DDL['prompt_queue_mutations'].replace('token_digest TEXT NOT NULL PRIMARY KEY', 'token_digest TEXT PRIMARY KEY'))
    with pytest.raises(QueueError, match='queue_unavailable'):
        repo.init()
    with sqlite3.connect(repo.db_path) as conn:
        assert conn.execute('PRAGMA table_info(prompt_queue_mutations)').fetchone()[3] == 0


def test_wrong_index_definition_is_rejected(store):
    repo, _, _ = store
    with sqlite3.connect(repo.db_path) as conn:
        conn.execute('DROP INDEX uq_prompt_queue_active')
        conn.execute("CREATE UNIQUE INDEX uq_prompt_queue_active ON prompt_queue_items(session_id) WHERE state IN ('committed','running')")
    with pytest.raises(QueueError, match='queue_unavailable'):
        repo.init()


def test_interrupted_migration_rolls_back_all_new_tables(tmp_path, monkeypatch):
    from hub.infrastructure import prompt_queue_schema
    db = tmp_path/'supervisor'/'commands.db'
    SupervisorCommandRepository(db).init()
    def fail(_):
        raise sqlite3.DatabaseError('injected migration interruption')
    monkeypatch.setattr(prompt_queue_schema, '_probe', fail)
    repo = PromptQueueRepository(db,key=bytes(range(32)))
    with pytest.raises(QueueError, match='queue_unavailable'):
        repo.init()
    with sqlite3.connect(db) as conn:
        assert not conn.execute("SELECT name FROM sqlite_master WHERE name LIKE 'prompt_queue_%'").fetchall()
        assert conn.execute("SELECT value FROM supervisor_meta WHERE key='prompt_queue_schema'").fetchone() is None
        assert dict(conn.execute('SELECT key,value FROM supervisor_meta')) == {'schema_version':'2','dispatch_schema':'1'}


def test_dual_dispatchers_create_one_command(store):
    repo, scope, _ = store
    submit(repo,scope)
    def tick(_):
        return repo.promote(scope,idle_for(scope),lambda conn, scope, text, item_id: insert_command(conn,scope,'c_'+item_id))
    with ThreadPoolExecutor(max_workers=8) as workers:
        outcomes = list(workers.map(tick,range(8)))
    assert sum(outcome is not None for outcome in outcomes) == 1
    with sqlite3.connect(repo.db_path) as conn:
        assert conn.execute('SELECT count(*) FROM supervisor_commands').fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM prompt_queue_items WHERE state='committed'").fetchone()[0] == 1


def test_stale_and_busy_observation_never_promotes(store):
    repo, scope, _ = store
    submit(repo,scope)
    for evidence in (replace(idle_for(scope),fresh=False), replace(idle_for(scope),execution='running'),
                     replace(idle_for(scope),attempt_id='other'), replace(idle_for(scope),session_id='other')):
        assert repo.promote(scope,evidence,lambda *_: pytest.fail('invalid observation')) is None


def test_old_bad_stored_value_prevents_initialization(store):
    repo, scope, _ = store
    submit(repo,scope)
    with sqlite3.connect(repo.db_path) as conn:
        conn.execute('PRAGMA ignore_check_constraints=ON')
        conn.execute('UPDATE prompt_queue_items SET body_revision=0')
    with pytest.raises(QueueError,match='queue_unavailable'):
        repo.init()


def test_snapshot_persists_corrupt_body_block_and_ttl_expiry(store):
    repo, scope, clock = store
    first = submit(repo,scope)
    with sqlite3.connect(repo.db_path) as conn:
        conn.execute('UPDATE prompt_queue_items SET body_cipher=?',(b'x'*50,))
    snapshot = repo.snapshot(scope)
    assert snapshot['items'][0]['state'] == 'blocked'
    assert int(snapshot['revision'])>int(first['revision'])
    clock[0] += 86401
    assert repo.snapshot(scope)['items'] == []
    assert repo.history(scope)['items'][0]['state'] == 'expired'


def test_mutation_rate_rejection_is_durable_even_after_window_reset(store):
    repo, scope, clock = store
    first = submit(repo,scope)
    with sqlite3.connect(repo.db_path) as conn:
        conn.execute('UPDATE prompt_queue_rate_windows SET used=60')
    action = {'type':'pause','item_id':first['item']['item_id']}
    with pytest.raises(QueueError, match='queue_rate_limited'):
        mutate(repo,scope,first['revision'],action)
    clock[0] += 60
    with pytest.raises(QueueError, match='queue_rate_limited'):
        mutate(repo,scope,first['revision'],action)
    assert repo.snapshot(scope)['items'][0]['state'] == 'pending'
    assert repo.find_operation(scope,request_id='m1')['receipt']['outcome'] == 'rejected'


def test_terminal_cipher_cleanup_preserves_tombstone_and_unresolved_evidence(store):
    from fleet_core.prompt_queue import BODY_RETENTION_S
    repo,scope,clock=store
    first=submit(repo,scope)
    mutate(repo,scope,first['revision'],{'type':'cancel','item_id':first['item']['item_id']})
    second=submit(repo,scope,'q2')
    repo.promote(scope,idle_for(scope),lambda conn,scope,text,item_id:insert_command(conn,scope,'c1'))
    repo.reconcile(scope,replace(idle_for(scope),command_id='c1',execution='succeeded'))
    clock[0] += BODY_RETENTION_S+1
    assert repo.maintain()==1
    with sqlite3.connect(repo.db_path) as conn:
        assert conn.execute('SELECT body_cipher FROM prompt_queue_items WHERE item_id=?',(first['item']['item_id'],)).fetchone()[0] is None
        assert conn.execute('SELECT body_cipher FROM prompt_queue_items WHERE item_id=?',(second['item']['item_id'],)).fetchone()[0] is not None
        assert conn.execute('SELECT count(*) FROM prompt_queue_mutations').fetchone()[0]==1
    assert repo.find_operation(scope,client_token='q1')['item']['text'] is None
    assert submit(repo,scope)['replayed']


def test_snapshot_active_receipt_reports_accepted_without_running(store):
    repo,scope,_=store
    submit(repo,scope)
    repo.promote(scope,idle_for(scope),lambda conn,scope,text,item_id:insert_command(conn,scope,'c1'))
    with sqlite3.connect(repo.db_path) as conn:
        conn.execute("UPDATE supervisor_commands SET status='accepted',receipt_status='accepted' WHERE command_id='c1'")
    snapshot=repo.snapshot(scope)
    assert snapshot['active']['state']=='committed'
    assert snapshot['active']['receipt_status']=='accepted'
