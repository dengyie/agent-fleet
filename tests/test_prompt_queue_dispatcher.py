"""Real command creation and conservative, bounded queue advancement."""
from dataclasses import replace
import sqlite3
from unittest.mock import Mock

import pytest

from hub.application.prompt_queue_dispatcher import PromptQueueDispatcher
from tests.test_prompt_queue_service import app, observation, SID, OWNER  # noqa: F401


def submit(app,token='q1',text='first'):
    return app.extensions['fleet']['services']['prompt_queue'].submit(SID,{'client_token':token,'text':text},OWNER)


def dispatcher(app):
    services=app.extensions['fleet']['services']
    return services, PromptQueueDispatcher(services['prompt_queue'],dispatch_enabled=True)


def complete(services, command_id, execution='succeeded', *, boot='boot1'):
    result=dict(session_id=SID,command_id=command_id,finished_at='2026-12-01T00:00:01Z',
        execution_state=execution,completion=dict(version=1,machine_id='m1',attempt_id='a1',
        process_group_id='g1',native_binding_revision='b'*64,node_boot_id=boot,end_observed=True))
    services['prompt_queue'].results=Mock(get=Mock(return_value=result))


def test_atomic_promotion_uses_real_signed_command_and_appended_never_unlocks(app):
    services,d=dispatcher(app)
    first=submit(app); second=submit(app,'q2','second')
    summary=d.tick()
    assert summary.promoted == 1 and summary.errors == 0
    commands=services['supervisor'].poll('m1')
    assert len(commands)==1
    cmd=commands[0]
    assert cmd['reason_code']=='queued_followup' and cmd['payload']=={'text':'first'}
    assert cmd['target']['session_id']==SID
    services['supervisor'].receipt(cmd['command_id'],'succeeded','appended',machine='m1')
    summary=d.tick()
    assert summary.promoted == 0
    snap=services['prompt_queue'].snapshot(SID,OWNER)
    assert snap['active']['command_id']==cmd['command_id']
    assert snap['active']['state']=='unknown'
    assert services['supervisor'].poll('m1')==[]
    complete(services,cmd['command_id'])
    services['prompt_queue'].ingest_observations('m1',[observation('idle',2)])
    summary=d.tick()
    assert summary.promoted==1 and summary.errors==0
    assert services['supervisor'].poll('m1')[0]['payload']=={'text':'second'}


def test_failure_ack_is_durable_and_duplicate_evidence_cannot_restore_barrier(app):
    services,d=dispatcher(app)
    submit(app); submit(app,'q2','second')
    assert d.tick().promoted==1
    cmd=services['supervisor'].poll('m1')[0]
    services['supervisor'].receipt(cmd['command_id'],'succeeded','appended',machine='m1')
    complete(services,cmd['command_id'],'failed')
    assert d.tick().promoted==0
    svc=services['prompt_queue']; snap=svc.snapshot(SID,OWNER)
    assert snap['barrier']['code']=='review_required'
    svc.mutate(SID,dict(request_id='ack1',expected_revision=snap['revision'],
        action=dict(type='acknowledge_failure',command_id=cmd['command_id'])),OWNER)
    next_tick=d.tick()
    assert next_tick.errors==0 and next_tick.promoted==1


def test_dispatch_frozen_preserves_operations_and_reconciles_original(app):
    services,d=dispatcher(app)
    submit(app)
    frozen=services['prompt_queue_dispatcher']
    assert frozen.tick().promoted==0
    assert d.tick().promoted==1
    cmd=services['supervisor'].poll('m1')[0]
    services['supervisor'].receipt(cmd['command_id'],'succeeded','appended',machine='m1')
    complete(services,cmd['command_id'])
    summary=frozen.tick()
    assert summary.promoted==0 and summary.reconciled==1


def test_fair_scan_does_not_starve_sessions_after_first_batch():
    ids=[f'runner_{i:03d}' for i in range(70)]
    repo=Mock()
    repo.dispatch_candidates.side_effect=lambda limit,after=None:[sid for sid in ids if sid>(after or '')][:limit]
    repo.active_binding.return_value=None
    repo.dispatch_binding.return_value=None
    d=PromptQueueDispatcher(Mock(repository=repo),batch_size=32)
    assert [d.tick().scanned_sessions for _ in range(4)]==[32,32,6,32]
    assert repo.active_binding.call_count==102


def test_two_dispatchers_share_atomic_claim(app):
    from concurrent.futures import ThreadPoolExecutor
    services,d1=dispatcher(app); d2=PromptQueueDispatcher(services['prompt_queue'],dispatch_enabled=True)
    submit(app)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(lambda d:d.tick(),[d1,d2]))
    assert sum(r.promoted for r in results)==1
    assert len(services['supervisor'].poll('m1'))==1


def test_issuer_failure_rolls_back_actual_supervisor_insert(app,monkeypatch):
    services,d=dispatcher(app); submit(app)
    service=services['prompt_queue']; original=service.issue
    def explode(conn,scope,text,item_id):
        original(conn,scope,text,item_id)
        raise RuntimeError('after-insert crash')
    monkeypatch.setattr(service,'issue',explode)
    assert d.tick().errors==1
    assert services['supervisor'].poll('m1')==[]
    assert service.snapshot(SID,OWNER)['items'][0]['state']=='pending'
    monkeypatch.setattr(service,'issue',original)
    assert d.tick().promoted==1


def test_stale_observation_never_promotes_and_identity_change_blocks(app):
    services,d=dispatcher(app); svc=services['prompt_queue']; submit(app)
    old=svc.clock; svc.clock=lambda:old()+121
    assert d.tick().promoted==0
    svc.clock=old
    changed=observation('idle',2); changed['native_binding_revision']='d'*64
    svc.ingest_observations('m1',[changed])
    assert d.tick().promoted==0
    assert svc.snapshot(SID,OWNER)['items'][0]['state']=='blocked'


def test_saved_result_from_retired_boot_can_finish_same_native_binding(app):
    services,d=dispatcher(app); svc=services['prompt_queue']
    submit(app); submit(app,'q2','second')
    assert d.tick().promoted==1
    cmd=services['supervisor'].poll('m1')[0]
    services['supervisor'].receipt(cmd['command_id'],'succeeded','appended',machine='m1')
    next_boot=observation('idle',1); next_boot['node_boot_id']='boot2'
    svc.ingest_observations('m1',[next_boot])
    complete(services,cmd['command_id'],boot='boot1')
    assert d.tick().promoted==1


def test_result_claiming_unobserved_boot_never_releases_slot(app):
    services,d=dispatcher(app); submit(app); submit(app,'q2','second')
    assert d.tick().promoted==1
    cmd=services['supervisor'].poll('m1')[0]
    services['supervisor'].receipt(cmd['command_id'],'succeeded','appended',machine='m1')
    complete(services,cmd['command_id'],boot='invented-boot')
    assert d.tick().promoted==0
    assert services['prompt_queue'].snapshot(SID,OWNER)['active']['state']=='unknown'
