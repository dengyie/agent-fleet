"""Atomic Supervisor admission tests for ordinary native follow-up commands."""
from concurrent.futures import ThreadPoolExecutor
import json
import sqlite3
from pathlib import Path

import pytest

from hub.domain.prompt_queue import CompletionEvidence, QueueScope, target_digest_from_session
from hub.infrastructure.prompt_queue_observations import PromptQueueObservations
from hub.infrastructure.prompt_queue_repository import PromptQueueRepository
from hub.infrastructure.supervisor_command_repository import (
    SupervisorCommandRepository, SupervisorCommandRepositoryError,
)
from fleet_core.prompt_queue import parse_submission


NOW = 2_000_000_000.0


def observation():
    return {
        'version': 1, 'machine_id': 'machine1', 'session_id': 'runner_session1',
        'attempt_id': 'attempt1', 'process_group_id': 'group1',
        'provider_account_id': 'pa_'+'1'*32,
        'workspace_registration_identity': '2'*64,
        'native_binding_revision': '3'*64,
        'queued_followup_v1': True, 'native_identity_state': 'verified',
        'state': 'idle', 'end_observed': True, 'node_boot_id': 'boot1',
        'observation_sequence': 1,
    }


def trusted_scope(actor='owner'):
    row = {**observation(), 'managed': True, 'agent_family': 'codex',
           'capabilities': ['native_resume', 'queued_followup_v1'],
           'current_state': 'completed'}
    return QueueScope(actor, row['session_id'], row['machine_id'], row['attempt_id'],
                      target_digest_from_session(row), True, True, '', True)


@pytest.fixture
def repos(tmp_path):
    path = tmp_path/'var'/'supervisor'/'commands.db'
    commands = SupervisorCommandRepository(path)
    commands.init()
    queue = PromptQueueRepository(path, key=bytes(range(32)), clock=lambda: NOW)
    queue.init()
    observations = PromptQueueObservations(path, clock=lambda: NOW)
    observations.init()
    with commands._connect() as conn:
        value = observation()
        conn.execute('INSERT INTO native_followup_boots VALUES(?,?,0)', (value['machine_id'],value['node_boot_id']))
        conn.execute('INSERT INTO native_followup_observations VALUES(?,?,?,?,?,?)',
                     (value['session_id'],value['machine_id'],value['node_boot_id'],value['observation_sequence'],NOW,json.dumps(value,sort_keys=True,separators=(',',':'))))
    return path, commands, queue, observations


def wire(command_id, *, action='append_user_turn', session=None, attempt='attempt1'):
    return {'command_id': command_id, 'action': action,
            'target': {'machine_id':'machine1','session_id':session or 'runner_session1','attempt_id':attempt},
            'issued_at':'2033-05-18T03:33:20Z','expires_at':'2033-05-18T04:33:20Z',
            'nonce':'nonce_'+command_id,'reason_code':'operator_requested',
            **({'payload':{'text':'hello'}} if action=='append_user_turn' else {})}


def insert(commands, *, command_id, action='append_user_turn', connection=None,
           queue_item_id=None, idempotency_key=None, issued=NOW):
    return commands.insert(command_id=command_id,machine='machine1',session_id='runner_session1',
        attempt_id='attempt1',action=action,nonce='nonce_'+command_id,
        idempotency_key=idempotency_key,wire=wire(command_id,action=action),
        issued_s=issued,expires_s=issued+3600,connection=connection,queue_item_id=queue_item_id)


def test_legacy_database_does_not_enable_followup_guard(tmp_path):
    path=tmp_path/'legacy.db'
    commands=SupervisorCommandRepository(path)
    commands.init()
    assert insert(commands,command_id='legacy_append')


def test_guard_requires_fresh_idle_trusted_observation(repos):
    path,commands,_,observations=repos
    assert insert(commands,command_id='accepted')
    for changed in ({'state':'busy','end_observed':False}, {'queued_followup_v1':False},
                    {'native_identity_state':'unbound'}):
        value={**observation(),**changed,'observation_sequence':2}
        observations.put('machine1',[value])
        with pytest.raises(SupervisorCommandRepositoryError) as caught:
            insert(commands,command_id='blocked_'+str(len(changed))+str(value['state']))
        assert caught.value.code == 'session_busy'
    with sqlite3.connect(path) as conn:
        conn.execute("INSERT INTO native_followup_completions VALUES('accepted','succeeded',?,0)", (trusted_scope().target_digest,))
    value={**observation(),'node_boot_id':'new_boot','observation_sequence':1}
    observations.put('machine1',[value])
    # New authenticated boot retires the prior boot. The same current observation is valid.
    assert insert(commands,command_id='new_boot_ok')
    with sqlite3.connect(path) as conn:
        conn.execute("UPDATE native_followup_boots SET retired=1 WHERE node_boot_id='new_boot'")
    with pytest.raises(SupervisorCommandRepositoryError,match='session_busy'):
        insert(commands,command_id='retired_boot_denied')


def test_queue_head_owns_lane_and_direct_send_yields(repos):
    path,commands,queue,_=repos
    scope=trusted_scope()
    saved=queue.submit(scope,parse_submission({'client_token':'q1','text':'queued'}))
    with pytest.raises(SupervisorCommandRepositoryError) as caught:
        insert(commands,command_id='direct1')
    assert caught.value.code == 'queue_pending'
    item=saved['item']['item_id']
    conn=commands._connect()
    try:
        conn.execute('BEGIN IMMEDIATE')
        created=insert(commands,command_id='queue1',connection=conn,queue_item_id=item,
                       idempotency_key='prompt-queue:'+item)
        conn.execute("UPDATE prompt_queue_items SET state='committed',command_id=? WHERE item_id=?",('queue1',item))
        conn.commit()
    finally:
        conn.close()
    assert created['command_id']=='queue1'
    with pytest.raises(SupervisorCommandRepositoryError) as caught:
        insert(commands,command_id='direct2')
    assert caught.value.code == 'session_busy'


def test_queue_item_id_requires_owned_transaction_and_exact_head_key(repos,tmp_path):
    path,commands,queue,_=repos
    item=queue.submit(trusted_scope(),parse_submission({'client_token':'q1','text':'q'}))['item']['item_id']
    with pytest.raises(SupervisorCommandRepositoryError,match='command_transaction_required'):
        insert(commands,command_id='no_tx',queue_item_id=item,idempotency_key='prompt-queue:'+item)
    foreign=tmp_path/'foreign.db'
    SupervisorCommandRepository(foreign).init()
    with sqlite3.connect(foreign) as conn:
        conn.execute('BEGIN')
        with pytest.raises(SupervisorCommandRepositoryError,match='command_transaction_required'):
            insert(commands,command_id='foreign_tx',connection=conn,queue_item_id=item,idempotency_key='prompt-queue:'+item)
    conn=commands._connect()
    try:
        conn.execute('BEGIN IMMEDIATE')
        with pytest.raises(SupervisorCommandRepositoryError,match='queue_changed'):
            insert(commands,command_id='wrong_key',connection=conn,queue_item_id=item,idempotency_key='wrong')
    finally:
        conn.rollback()
        conn.close()


def issue_service(commands, conn,scope,text,item_id):
    from hub.application.supervisor_service import SupervisorService, SupervisorServiceError
    from fleet_core.control import generate_ed25519_keypair
    key,_=generate_ed25519_keypair()
    service=SupervisorService(signing_key=key,now_fn=lambda:NOW,append_user_turn_enabled=True)
    service._repository=commands
    return service.enqueue(scope.machine_id,scope.session_id,scope.attempt_id,
        'append_user_turn','queued_followup',payload={'text':text},connection=conn,
        queue_item_id=item_id,idempotency_key='prompt-queue:'+item_id)


def test_prior_append_blocks_until_exact_completion_or_failure_ack(repos):
    path,commands,queue,_=repos
    insert(commands,command_id='prior')
    scope=trusted_scope()
    saved=queue.submit(scope,parse_submission({'client_token':'q1','text':'queued'}))
    assert queue.promote(scope, CompletionEvidence(
        scope.session_id,None,scope.attempt_id,'idle',True,scope.target_digest,''),
        lambda conn,scope,text,item_id: issue_service(commands, conn,scope,text,item_id)) is None
    with sqlite3.connect(path) as conn:
        conn.execute("INSERT INTO native_followup_completions VALUES('prior','succeeded',?,0)",(scope.target_digest,))
    result=queue.promote(scope, CompletionEvidence(
        scope.session_id,None,scope.attempt_id,'idle',True,scope.target_digest,''),
        lambda conn,scope,text,item_id: issue_service(commands, conn,scope,text,item_id))
    assert result['command_id']
    with pytest.raises(SupervisorCommandRepositoryError,match='session_busy'):
        insert(commands,command_id='while_next_active')


def test_stop_command_sets_same_transaction_barrier_and_blocks_pending(repos):
    path,commands,queue,_=repos
    scope=trusted_scope()
    saved=queue.submit(scope,parse_submission({'client_token':'q1','text':'queued'}))
    insert(commands,command_id='stop1',action='terminate_session')
    snapshot=queue.snapshot(scope)
    assert snapshot['barrier']=={'code':'session_stopping','command_id':'stop1'}
    assert snapshot['items'][0]['state']=='blocked'
    assert snapshot['items'][0]['allowed_actions']==['cancel']
    with pytest.raises(SupervisorCommandRepositoryError,match='session_busy'):
        insert(commands,command_id='after_stop')
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT count(*) FROM prompt_queue_events WHERE kind='blocked'").fetchone()[0]==1


def test_concurrent_queue_and_direct_append_has_one_winner(repos):
    path,commands,queue,_=repos
    scope=trusted_scope()
    queue.submit(scope,parse_submission({'client_token':'q1','text':'queued'}))
    def direct(_):
        try:
            insert(commands,command_id='race_direct_'+str(_))
            return 'direct'
        except SupervisorCommandRepositoryError as exc:
            return exc.code
    def promote(_):
        from hub.domain.prompt_queue import CompletionEvidence
        return queue.promote(scope,CompletionEvidence(scope.session_id,None,scope.attempt_id,'idle',True,scope.target_digest,''),
            lambda conn,scope,text,item_id: insert(commands,command_id='race_queue',connection=conn,
                queue_item_id=item_id,idempotency_key='prompt-queue:'+item_id))
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(lambda fn: fn(None),(direct,promote)))
    with sqlite3.connect(path) as conn:
        count=conn.execute("SELECT count(*) FROM supervisor_commands WHERE action='append_user_turn'").fetchone()[0]
    assert count <= 1
    assert not (results[0]=='direct' and results[1] is not None)


def test_unresolved_expired_dispatched_command_still_holds_lane(repos):
    path,commands,_,_=repos
    insert(commands,command_id='old')
    with sqlite3.connect(path) as conn:
        conn.execute("UPDATE supervisor_commands SET status='expired',dispatched_s=? WHERE command_id='old'",(NOW,))
    with pytest.raises(SupervisorCommandRepositoryError,match='session_busy'):
        insert(commands,command_id='new')
    with sqlite3.connect(path) as conn:
        conn.execute("INSERT INTO native_followup_completions VALUES('old','failed',?,1)",(trusted_scope().target_digest,))
    assert insert(commands,command_id='after_ack')


def test_queue_enabled_other_legacy_sessions_keep_direct_path(repos):
    path,commands,queue,_=repos
    # The queue participant cannot force legacy nodes into the new protocol.
    queue.submit(trusted_scope(),parse_submission({'client_token':'q1','text':'queued'}))
    for sid in ('runner_legacy1','runner_legacy2'):
        commands.insert(command_id=sid,machine='oldnode',session_id=sid,attempt_id='oldattempt',
            action='append_user_turn',nonce='nonce_'+sid,idempotency_key=None,
            wire=wire(sid,session=sid,attempt='oldattempt'),issued_s=NOW,expires_s=NOW+3600)
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT count(*) FROM supervisor_commands WHERE machine_id='oldnode'").fetchone()[0]==2


def test_former_queue_participant_cannot_escape_via_missing_observation(repos):
    path,commands,queue,_=repos
    saved=queue.submit(trusted_scope(),parse_submission({'client_token':'q1','text':'queued'}))
    with sqlite3.connect(path) as conn:
        conn.execute("UPDATE prompt_queue_items SET state='cancelled',terminal_s=?",(NOW,))
        conn.execute('DELETE FROM native_followup_observations')
    with pytest.raises(SupervisorCommandRepositoryError,match='session_busy'):
        insert(commands,command_id='legacy_bypass')


def test_every_prior_append_needs_completion_not_only_latest(repos):
    path,commands,queue,_=repos
    # Historical commands from before the queue opt-in must all be accounted
    # for; the most recent known success cannot hide an older unresolved run.
    with sqlite3.connect(path) as conn:
        for cid in ('older','latest'):
            conn.execute('INSERT INTO supervisor_commands(command_id,machine_id,session_id,attempt_id,action,nonce,wire_json,issued_s,expires_s,status) VALUES(?,?,?,?,?,?,?,?,?,?)',
                         (cid,'machine1','runner_session1','attempt1','append_user_turn','nonce_'+cid,'{}',NOW-10,NOW+3600,'succeeded'))
        conn.execute("INSERT INTO native_followup_completions VALUES('latest','succeeded',?,0)",(trusted_scope().target_digest,))
    with pytest.raises(SupervisorCommandRepositoryError,match='session_busy'):
        insert(commands,command_id='cannot_hide_older')


def test_enqueue_recovery_precedes_new_lane_restrictions(repos):
    path,commands,queue,_=repos
    original=insert(commands,command_id='original',idempotency_key='direct_token')
    queue.submit(trusted_scope(),parse_submission({'client_token':'q1','text':'queued'}))
    replay=insert(commands,command_id='duplicate',idempotency_key='direct_token')
    assert replay['command_id']==original['command_id']
    with sqlite3.connect(path) as conn:
        assert conn.execute('SELECT count(*) FROM supervisor_commands').fetchone()[0]==1


def test_answer_native_request_does_not_use_ordinary_append_lane(repos):
    path,commands,queue,_=repos
    queue.submit(trusted_scope(),parse_submission({'client_token':'q1','text':'queued'}))
    assert insert(commands,command_id='permission_answer',action='answer_native_request')


def test_service_signed_command_and_item_roll_back_together(repos):
    path,commands,queue,_=repos
    scope=trusted_scope()
    queue.submit(scope,parse_submission({'client_token':'q1','text':'queued'}))
    def failed_after_insert(conn,scope,text,item_id):
        issue_service(commands,conn,scope,text,item_id)
        raise RuntimeError('after signed command insert')
    with pytest.raises(RuntimeError,match='after signed command insert'):
        queue.promote(scope,CompletionEvidence(scope.session_id,None,scope.attempt_id,'idle',True,scope.target_digest,''),failed_after_insert)
    with sqlite3.connect(path) as conn:
        assert conn.execute('SELECT count(*) FROM supervisor_commands').fetchone()[0]==0
        assert conn.execute("SELECT count(*) FROM supervisor_audit_events").fetchone()[0]==0
    assert queue.snapshot(scope)['items'][0]['state']=='pending'


def test_final_guard_rereads_busy_update_after_service_sampling(repos):
    path,commands,queue,observations=repos
    scope=trusted_scope()
    queue.submit(scope,parse_submission({'client_token':'q1','text':'queued'}))
    evidence=CompletionEvidence(scope.session_id,None,scope.attempt_id,'idle',True,scope.target_digest,'')
    observations.put(scope.machine_id,[{**observation(),'state':'busy','end_observed':False,'observation_sequence':2}])
    assert queue.promote(scope,evidence,lambda conn,scope,text,item_id:issue_service(commands,conn,scope,text,item_id)) is None
    with sqlite3.connect(path) as conn:
        assert conn.execute('SELECT count(*) FROM supervisor_commands').fetchone()[0]==0


def test_initial_unsupported_observation_allows_legacy_direct(repos):
    path,commands,queue,_=repos
    # The node knows the new observation format, but this session has never
    # advertised the capability and therefore has no persistent queue lane.
    with sqlite3.connect(path) as conn:
        value={**observation(),'queued_followup_v1':False,'state':'unsupported',
               'end_observed':False,'native_identity_state':'unbound'}
        conn.execute('UPDATE native_followup_observations SET observation_json=?',(json.dumps(value),))
    assert insert(commands,command_id='unsupported_legacy')


def test_revoked_observation_with_existing_lane_never_uses_legacy_path(repos):
    path,commands,queue,_=repos
    scope=trusted_scope()
    queue.submit(scope,parse_submission({'client_token':'q1','text':'queued'}))
    with sqlite3.connect(path) as conn:
        conn.execute("UPDATE prompt_queue_items SET state='cancelled',terminal_s=?",(NOW,))
        value={**observation(),'queued_followup_v1':False,'state':'unsupported',
               'end_observed':False,'native_identity_state':'unbound'}
        conn.execute('UPDATE native_followup_observations SET observation_json=?',(json.dumps(value),))
    with pytest.raises(SupervisorCommandRepositoryError,match='session_busy'):
        insert(commands,command_id='revoked_cannot_bypass')
