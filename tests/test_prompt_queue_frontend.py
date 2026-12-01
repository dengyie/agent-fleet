"""Queue UI invariants. Browser coverage uses the existing local browser runtime."""
import os
from pathlib import Path
import subprocess
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest

ROOT = Path(__file__).resolve().parents[1]


def node(script):
    result = subprocess.run(['node', '--input-type=module'], cwd=ROOT,
                            text=True, input=script, capture_output=True, timeout=25)
    assert result.returncode == 0, result.stdout + result.stderr


def test_queue_controller_recovery_and_lifecycle():
    node(r"""
import assert from 'node:assert/strict';
import {createPromptQueueController} from './frontend/assets/views/agent-chat/prompt-queue.js';
const tick = () => new Promise(resolve => setTimeout(resolve,0));
const cap = {supported:true,available:true,reason_code:'session_busy'};
const item = {item_id:'pqi_1',state:'pending',text:'original',body_revision:1,command_id:null,allowed_actions:['edit','pause','move','cancel']};
const snapshot = () => ({session_id:'s',schema_version:1,revision:'9007199254740993',capabilities:{enqueue:true},items:[{...item}],active:null,barrier:null});
const saved = {kind:'submission',body:{client_token:'saved-token',text:'original'}};
let writes = [], lookups = [], durable = {draft:'draft',operations:[saved]};
const journal = {async read(){return structuredClone(durable);},async setDraft(text){durable.draft=text;return true;},
 async saveOperation(op){durable.operations.push(structuredClone(op));return true;},
 async removeOperation(key){durable.operations=durable.operations.filter(op => (op.body.client_token || op.body.request_id)!==key);return true;},
 async clear(){durable={draft:'',operations:[]};return true;}};
const service = {async read(){return snapshot();},async lookup(body){lookups.push(body);return {item:{...item},revision:'9007199254740993',replayed:true};},
 async submit(body){writes.push(body);throw Object.assign(new Error('lost response'),{status:503});},
 async mutate(body){writes.push(body);return {receipt:{request_id:body.request_id,outcome:'accepted',applied_revision:'9007199254740994'},snapshot:{...snapshot(),revision:'9007199254740994'}};}};
let changes=0;
const queue=createPromptQueueController({sessionId:'s',service,journal,onChange(){changes++;},interval:100000});
await queue.mount(cap);
assert.equal(writes.length,0,'restoration must never replay a business write');
assert.deepEqual(lookups,[{client_token:'saved-token'}]);
assert.equal(queue.getState().draft,'draft');
assert.equal(queue.getState().snapshot.revision,'9007199254740993');
await queue.setDraft('next message');
await queue.enqueue('next message');
assert.equal(writes.length,1);assert.equal(lookups.length,2,'lost response must first lookup the original token');
assert.equal(writes[0].text,'next message');assert.ok(writes[0].client_token);
assert.equal(queue.getState().draft,'','accepted original lookup clears only its matching draft');
await queue.mutate({type:'edit',item_id:'pqi_1',text:'edited'});
assert.equal(writes[1].expected_revision,'9007199254740993');
assert.equal(writes[1].action.item_id,'pqi_1');
assert.equal(saved.body.text,'original','edit must not alter the original submission identity');
queue.suspend();const before=changes;await queue.setDraft('hidden');assert.equal(changes,before,'suspended view cannot publish');
queue.dispose();

let release; const held=new Promise(resolve=>{release=resolve;});
const late=createPromptQueueController({sessionId:'s',journal:{...journal,async read(){return {draft:'',operations:[]};}},
 service:{...service,read:()=>held},onChange(){changes++;},interval:100000});
const mounting=late.mount(cap);await tick();late.suspend();const count=changes;release(snapshot());await mounting;
assert.equal(changes,count,'late pre-suspend responses cannot publish');assert.equal(late.getState().snapshot,null);late.dispose();

const unauthorized=createPromptQueueController({sessionId:'s',journal,service:{...service,async read(){throw {status:403,code:'forbidden'};}},interval:100000});
await unauthorized.mount(cap);assert.equal(durable.draft,'');assert.equal(durable.operations.length,0,'access loss clears persisted text');
assert.equal(unauthorized.getState().draft,'');unauthorized.dispose();

let directWrites=0;
const unsupported=createPromptQueueController({sessionId:'s',service:{...service,submit(){directWrites++;}},journal,interval:100000});
await unsupported.mount({supported:false,available:false});await unsupported.enqueue('must not send');
assert.equal(directWrites,0,'missing explicit queue capability must not call any write');unsupported.dispose();
""")


def test_prompt_queue_contracts_preserve_revisions_and_authority():
    node(r"""
import assert from 'node:assert/strict';
import {parsePromptQueueSnapshot,parsePromptQueueSubmission,parsePromptQueueMutation,parseInputCapabilities} from './frontend/assets/api/prompt-queue-contracts.js';
const item={item_id:'pqi_1',state:'unknown',text:'literal <script>',body_revision:1,command_id:'cmd_1',allowed_actions:[],secret:'strip'};
const raw={schema_version:1,session_id:'s',revision:'9007199254740993',capabilities:{enqueue:true,secret:true},items:[],active:item,barrier:{code:'command_unknown',command_id:'cmd_1'}};
const value=parsePromptQueueSnapshot(raw);assert.equal(value.revision,raw.revision);assert.equal(value.active.state,'unknown');assert.equal(value.active.secret,undefined);
assert.equal(parsePromptQueueSnapshot({...raw,active:{...item,text:null}}).active.text,null);
assert.throws(()=>parsePromptQueueSnapshot({...raw,revision:9007199254740993}));
assert.throws(()=>parsePromptQueueSnapshot({...raw,revision:'01'}));
assert.throws(()=>parsePromptQueueSnapshot({...raw,active:{...item,state:'appended'}}),'appended is not turn completion');
assert.throws(()=>parsePromptQueueSubmission({item:{...item,state:'pending'},revision:1,replayed:false}));
const mutation=parsePromptQueueMutation({receipt:{request_id:'rq',outcome:'accepted',applied_revision:'17'},snapshot:raw});
assert.equal(mutation.receipt.applied_revision,'17');
const rejected=parsePromptQueueMutation({receipt:{request_id:'rq2',outcome:'rejected',applied_revision:'17',error:{code:'queue_changed',status:409}},snapshot:raw});
assert.equal(rejected.receipt.error.code,'queue_changed');
assert.deepEqual(parseInputCapabilities({}),{});
assert.equal(parseInputCapabilities({queue:{supported:true,available:true,reason_code:'session_busy',raw:'discard'}}).queue.available,true);
assert.equal(parseInputCapabilities({queue:{supported:false,available:true,reason_code:'runtime_unsupported'}}).queue.available,false);
assert.equal(parseInputCapabilities({queue:{available:true,reason_code:'runtime_unsupported'}}).queue.available,false);
""")


def test_queue_browser():
    if not os.environ.get('FLEET_PLAYWRIGHT_MODULE'):
        pytest.skip('Set FLEET_PLAYWRIGHT_MODULE for prompt queue web acceptance')
    handler = partial(SimpleHTTPRequestHandler, directory=str(ROOT / 'frontend'))
    server = ThreadingHTTPServer(('127.0.0.1', 0), handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        result = subprocess.run(['node', str(ROOT / 'tests/fixtures/frontend/prompt_queue_browser.cjs'),
                                 f'http://127.0.0.1:{server.server_port}'],
                                text=True, capture_output=True, timeout=90)
        assert result.returncode == 0, result.stdout + result.stderr
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


def test_queue_real_http_lookup_never_replays_writes(tmp_path):
    if not os.environ.get('FLEET_PLAYWRIGHT_MODULE'):
        pytest.skip('Set FLEET_PLAYWRIGHT_MODULE for prompt queue HTTP acceptance')
    from hub.bootstrap import create_app
    from hub.config import FleetConfig
    from tests.test_prompt_queue_service import SID, OWNER, observation
    from werkzeug.serving import make_server

    app = create_app(FleetConfig.from_root(tmp_path, dev_operator=OWNER,
        frontend_dir=ROOT / 'frontend', session_repositories_enabled=True,
        supervisor_enabled=True, supervisor_signing_raw=bytes(range(32)),
        session_encryption_raw=bytes(range(32)), supervisor_credentials={'m1':'test-secret'},
        prompt_queue_enabled=True))
    services = app.extensions['fleet']['services']
    repo = services['sessions'].session_repo
    repo.upsert_session(dict(session_id=SID, machine_id='m1', attempt_id='a1',
        process_group_id='g1', managed=True, agent_family='agy', capture_quality='structured'))
    repo.update_session_metadata(SID, 1, {'runtime_protocol':'acp', 'native_identity_state':'verified'})
    repo.set_capabilities(SID, ['native_resume'])
    services['prompt_queue'].ingest_observations('m1', [observation('busy')])
    client = app.test_client()
    prefix = f'/api/sessions/{SID}/prompt-queue'
    submission = mutation = None
    from flask import jsonify, request
    from hub.application.prompt_queue_dispatcher import PromptQueueDispatcher
    dispatch = PromptQueueDispatcher(services['prompt_queue'],dispatch_enabled=True)
    command = None

    @app.post('/_fixture/queue-phase')
    def phase():
        nonlocal command
        value = request.json['phase']
        if value == 'committed':
            snapshot = services['prompt_queue'].snapshot(SID,OWNER)
            services['prompt_queue'].mutate(SID,{'request_id':'fixture-resume',
                'expected_revision':snapshot['revision'],'action':{'type':'resume','item_id':submission.json['item']['item_id']}},OWNER)
            services['prompt_queue'].ingest_observations('m1',[observation('idle',2)])
            assert dispatch.tick().promoted == 1
            command = services['supervisor'].poll('m1')[0]
        elif value in {'accepted','executing'}:
            services['supervisor'].receipt(command['command_id'],value,machine='m1')
            dispatch.tick()
        elif value == 'appended':
            services['supervisor'].receipt(command['command_id'],'succeeded','appended',machine='m1')
            services['prompt_queue'].ingest_observations('m1',[observation('idle',3)])
            dispatch.tick()
        else:
            raise AssertionError(value)
        return jsonify({'phase':value})

    submission = client.post(prefix+'/items', json={'client_token':'http-original-submit','text':'原始提交内容'})
    assert submission.status_code == 202, submission.json
    body = {'request_id':'http-original-mutation','expected_revision':submission.json['revision'],
            'action':{'type':'pause','item_id':submission.json['item']['item_id']}}
    mutation = client.post(prefix+'/mutations',json=body)
    assert mutation.status_code == 200, mutation.json
    server = make_server('127.0.0.1',0,app,threaded=True)
    thread = Thread(target=server.serve_forever,daemon=True)
    thread.start()
    try:
        result = subprocess.run(['node',str(ROOT/'tests/fixtures/frontend/prompt_queue_browser.cjs'),
            f'http://127.0.0.1:{server.server_port}','http-recovery',SID,OWNER,submission.json['item']['item_id'],submission.json['revision']],
            text=True,capture_output=True,timeout=60)
        assert result.returncode == 0,result.stdout+result.stderr
        snapshot = client.get(prefix).json
        assert len(snapshot['items']) == 0
        assert snapshot['active']['item_id'] == submission.json['item']['item_id']
        assert snapshot['active']['state'] == 'unknown'
        assert snapshot['active']['receipt_status'] == 'succeeded'
        assert not services['supervisor'].poll('m1')
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


def test_queue_frozen_mutation_conflict_and_offline_drafts():
    node(r"""
import assert from 'node:assert/strict';
import {createPromptQueueController,queueItemLabel} from './frontend/assets/views/agent-chat/prompt-queue.js';
const cap={supported:true,available:true,schema_version:1};
const snap={schema_version:1,session_id:'s',revision:'18',capabilities:{enqueue:true},items:[{item_id:'pqi_1',text:'current',state:'pending',allowed_actions:['edit']}],active:null,barrier:null};
let persisted={draft:'keep this private draft',operations:[{kind:'mutation',body:{request_id:'original-edit',expected_revision:'17',action:{type:'edit',item_id:'pqi_1',text:'edited'}}}]};
const journal={async read(){return structuredClone(persisted);},async setDraft(text){persisted.draft=text;return true;},async saveOperation(op){persisted.operations=[structuredClone(op)];return true;},async removeOperation(){persisted.operations=[];return true;},async clear(){persisted={draft:'',operations:[]};return true;}};
let mutations=0,submissions=0,lookups=[];
const service={async read(){return structuredClone(snap);},async lookup(body){lookups.push(body);return {receipt:{request_id:'original-edit',outcome:'rejected',applied_revision:'18',error:{code:'queue_changed',status:409}},snapshot:snap};},
 async mutate(body){mutations++;throw {status:409,code:'idempotency_conflict'};},async submit(){submissions++;throw {status:429,code:'queue_rate_limited',retryAfter:30};}};
const queue=createPromptQueueController({sessionId:'s',service,journal,interval:100000,isOnline:()=>false});
await queue.mount(cap);assert.deepEqual(lookups,[{request_id:'original-edit'}]);assert.equal(mutations,0);assert.match(queue.getState().error,/队列已变化/);assert.equal(persisted.operations.length,0);
await queue.enqueue('offline draft');assert.equal(submissions,0);assert.equal(persisted.draft,'offline draft');assert.match(queue.getState().error,/当前离线/);queue.dispose();
const online=createPromptQueueController({sessionId:'s',service,journal,interval:100000});await online.mount(cap);
await online.mutate({type:'edit',item_id:'pqi_1',text:'replacement'});assert.equal(mutations,1);assert.equal(online.getState().operations[0].status,'conflict');
assert.equal(persisted.operations[0].status,'conflict');await online.refresh();assert.equal(lookups.length,1,'conflict must not silently clear the frozen original identity');
await online.enqueue('another');assert.equal(submissions,0);online.dispose();
const stopped=createPromptQueueController({sessionId:'s',service,journal,interval:100000});await stopped.mount(cap);assert.equal(stopped.getState().operations[0].status,'conflict');assert.equal(lookups.length,1);stopped.dispose();
assert.match(queueItemLabel({state:'committed'}),/命令已创建/);
assert.match(queueItemLabel({state:'committed',receipt_status:'accepted'}),/节点已接收/);
assert.match(queueItemLabel({state:'committed',receipt_status:'succeeded'}),/等待本回合结束证据/);
assert.match(queueItemLabel({state:'unknown',receipt_status:'succeeded'}),/结果未知/);
assert.match(queueItemLabel({state:'succeeded'}),/本回合已完成/);
""")
