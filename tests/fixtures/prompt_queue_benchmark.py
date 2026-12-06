"""Non-gating queue microbenchmark using real SQLite, AEAD and signed issuance.

Run from repository root:
  python3 tests/fixtures/prompt_queue_benchmark.py

No node, account or model is contacted. The 10,000-item fixture lives in a
private TemporaryDirectory and is not the user's Supervisor database.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import math
import platform
from pathlib import Path
import sqlite3
import statistics
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT))

from fleet_core.control import generate_ed25519_keypair
from fleet_core.prompt_queue import canonical_bytes, content_digest, parse_submission
from fleet_core.session.crypto import AeadBox
from hub.application.prompt_queue_dispatcher import PromptQueueDispatcher
from hub.application.supervisor_service import SupervisorService
from hub.domain.prompt_queue import CompletionEvidence, QueueScope, target_digest_from_session
from hub.infrastructure.prompt_queue_observations import PromptQueueObservations
from hub.infrastructure.prompt_queue_repository import PromptQueueRepository
from hub.infrastructure.supervisor_command_repository import SupervisorCommandRepository


def stats(values):
    ordered=sorted(values)
    return {'samples':len(ordered),'median_ms':round(statistics.median(ordered),3),
            'p95_ms':round(ordered[math.ceil(len(ordered)*.95)-1],3),
            'maximum_ms':round(max(ordered),3)}


def run():
    fixed_time=time.time()
    key=bytes(range(32))
    key_sign,_=generate_ed25519_keypair()
    with tempfile.TemporaryDirectory(prefix='fleet-queue-benchmark-') as temporary:
        db=Path(temporary)/'supervisor'/'commands.db'
        commands=SupervisorCommandRepository(db)
        commands.init()
        queue=PromptQueueRepository(db,key=key,clock=lambda:fixed_time)
        queue.init()
        observations=PromptQueueObservations(db,clock=lambda:fixed_time)
        observations.init()
        issuer=SupervisorService(signing_key=key_sign,now_fn=lambda:fixed_time,
            append_user_turn_enabled=True,command_repository=commands)
        box=AeadBox(key)
        scopes={}
        text='基准测试：保留已绑定的原生会话并补充边界条件。'
        digest=content_digest(text)
        with commands._connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            conn.execute("INSERT INTO native_followup_boots VALUES('benchmark-machine','boot_benchmark',0)")
            for n in range(1000):
                sid=f'runner_bench_{n:04d}'
                observation={'version':1,'machine_id':'benchmark-machine','session_id':sid,
                    'attempt_id':f'attempt_{n:04d}','process_group_id':f'pg_{n:04d}',
                    'provider_account_id':'pa_'+'1'*32,'workspace_registration_identity':'2'*64,
                    'native_binding_revision':'3'*64,'queued_followup_v1':True,
                    'native_identity_state':'verified','state':'idle','end_observed':True,
                    'node_boot_id':'boot_benchmark','observation_sequence':1}
                target=target_digest_from_session(observation)
                scope=QueueScope(f'actor_{n:04d}',sid,'benchmark-machine',f'attempt_{n:04d}',target,True,True,'',True)
                scopes[sid]=scope
                conn.execute('INSERT INTO prompt_queue_sessions(session_id,target_digest,revision,next_position,updated_s) VALUES(?,?,1,11,?)',(sid,target,fixed_time))
                conn.execute('INSERT INTO native_followup_observations VALUES(?,?,?,?,?,?)',
                    (sid,scope.machine_id,observation['node_boot_id'],1,fixed_time,json.dumps(observation,sort_keys=True,separators=(',',':'))))
                for offset in range(10):
                    item=f'pqi_bench_{n:04d}_{offset:02d}'
                    aad=canonical_bytes({'schema':1,'session_id':sid,'item_id':item,
                                         'operator_id':scope.actor,'body_revision':1})
                    body=box.encrypt(text.encode(),aad)
                    conn.execute('INSERT INTO prompt_queue_items(item_id,session_id,operator_id,machine_id,attempt_id,target_digest,submission_token_digest,initial_content_digest,current_content_digest,body_cipher,body_revision,position,state,created_s,updated_s,expires_s,reason_code) VALUES(?,?,?,?,?,?,?,?,?,?,1,?,?,?,?,?,?)',
                        (item,sid,scope.actor,scope.machine_id,scope.attempt_id,target,f'{n*10+offset:064x}',
                         digest,digest,body,offset+1,'pending',fixed_time,fixed_time,fixed_time+86400,''))
            conn.commit()
            initial_count=conn.execute("SELECT count(*) FROM prompt_queue_items WHERE state='pending'").fetchone()[0]
            # Reserve 64 capacity slots for timed new writes, preserving every
            # tombstone and retaining a total fixture scale of 10,000 items.
            conn.execute("UPDATE prompt_queue_items SET state='cancelled',terminal_s=? WHERE item_id IN (SELECT item_id FROM prompt_queue_items ORDER BY item_id LIMIT 64)",(fixed_time,))
            plans={
                'dispatch':[list(row) for row in conn.execute("EXPLAIN QUERY PLAN SELECT DISTINCT session_id FROM prompt_queue_items WHERE state IN ('pending','paused','blocked','committed','running','unknown') AND session_id>'' ORDER BY session_id LIMIT 32")],
                'head':[list(row) for row in conn.execute("EXPLAIN QUERY PLAN SELECT * FROM prompt_queue_items WHERE session_id='runner_bench_0050' AND state IN ('pending','paused','blocked') ORDER BY position,item_id LIMIT 1")],
                'expiry':[list(row) for row in conn.execute("EXPLAIN QUERY PLAN SELECT item_id FROM prompt_queue_items WHERE state IN ('pending','paused','blocked') AND expires_s<0 ORDER BY expires_s,item_id LIMIT 50")],
            }
        def save(n):
            scope=scopes[f'runner_bench_{n:04d}']
            start=time.perf_counter()
            queue.submit(scope,parse_submission({'client_token':f'benchmark_new_{n}','text':text}))
            return (time.perf_counter()-start)*1000
        with ThreadPoolExecutor(max_workers=8) as workers:
            saves=list(workers.map(save,range(64)))
        class BenchService:
            repository=queue
            def read_evidence(self,sid,actor):
                scope=scopes[sid]
                return scope,CompletionEvidence(sid,None,scope.attempt_id,'idle',True,scope.target_digest,'')
            def issue(self,conn,scope,text,item_id):
                return issuer.enqueue(scope.machine_id,scope.session_id,scope.attempt_id,
                    'append_user_turn','queued_followup',payload={'text':text},
                    connection=conn,queue_item_id=item_id,idempotency_key='prompt-queue:'+item_id)
        dispatcher=PromptQueueDispatcher(BenchService(),dispatch_enabled=True,batch_size=32)
        ticks=[]
        summaries=[]
        for _ in range(31):
            start=time.perf_counter()
            summary=dispatcher.tick()
            ticks.append((time.perf_counter()-start)*1000)
            summaries.append(vars(summary))
        with commands._connect() as conn:
            final_count=conn.execute('SELECT count(*) FROM supervisor_commands').fetchone()[0]
        return {'schema_version':1,'platform':platform.platform(),'processor':platform.processor(),
            'python':platform.python_version(),'sqlite':sqlite3.sqlite_version,
            'fixture':{'sessions':1000,'initial_pending':initial_count,
                'pending_before_submit':initial_count-64,'new_submit_samples':64,
                'concurrent_submit_writers':8,'tick_batch_sessions':32,
                'uses_real_aead':True,'uses_real_supervisor_signing':True,
                'native_runtime':'fixture idle evidence; no real model or process'},
            'submit':stats(saves),'full_tick':stats(ticks),'tick_summaries':summaries,
            'commands_created':final_count,'query_plans':plans,
            'notes':['Measurements are evidence, not a portable performance assertion.',
                     'Read-side admission/authentication uses trusted fixture scope; queue and Supervisor command operations use production repositories.',
                     '64 terminal tombstones reserve global capacity before timed submissions; no ledger rows are deleted.']}


if __name__=='__main__':
    result=run()
    output=Path('/tmp/fleet-prompt-queue/benchmark.json')
    output.parent.mkdir(parents=True,exist_ok=True)
    output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(json.dumps({'output':str(output),'submit':result['submit'],'full_tick':result['full_tick'],
        'commands_created':result['commands_created']},ensure_ascii=False))
