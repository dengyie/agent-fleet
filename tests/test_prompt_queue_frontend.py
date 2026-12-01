"""Queue UI invariants. Browser coverage uses the existing local browser runtime."""
import os
import subprocess
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest

ROOT = Path(__file__).resolve().parents[1]


def node(script):
    result = subprocess.run(['node', '--input-type=module'], check=False, cwd=ROOT,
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


def test_queue_polling_respects_retry_after_for_background_and_explicit_refresh():
    node(r"""
import assert from 'node:assert/strict';
import {createPromptQueueController} from './frontend/assets/views/agent-chat/prompt-queue.js';
const snapshot={session_id:'s',revision:'1',capabilities:{enqueue:true},items:[],active:null,barrier:null};
const originalNow=Date.now,originalSetTimeout=globalThis.setTimeout,originalClearTimeout=globalThis.clearTimeout;
let now=1000,nextTimer=0,reads=0;
const timers=new Map();
Date.now=()=>now;
globalThis.setTimeout=(fn,delay)=>{const timer=++nextTimer;timers.set(timer,{fn,delay});return timer;};
globalThis.clearTimeout=timer=>timers.delete(timer);
const service={async read(){
  reads++;
  if (reads === 1) throw {status:429,retryAfter:60};
  return structuredClone(snapshot);
}};
const queue=createPromptQueueController({sessionId:'s',service,journal:{async read(){return {draft:'',operations:[]};}},interval:5});
try {
  await queue.mount({supported:true,available:true,schema_version:1});
  assert.equal(reads,1);assert.equal([...timers.values()].at(-1).delay,60000);
  now+=10000;await [...timers.values()].at(-1).fn();
  assert.equal(reads,1,'early timer cannot bypass Retry-After');
  assert.equal([...timers.values()].at(-1).delay,50000);
  await queue.refresh();assert.equal(reads,1,'explicit refresh must also respect Retry-After');
  now+=50000;await [...timers.values()].at(-1).fn();
  assert.equal(reads,2,'polling resumes after Retry-After expires');
  assert.equal([...timers.values()].at(-1).delay,5);
} finally {queue.dispose();Date.now=originalNow;globalThis.setTimeout=originalSetTimeout;globalThis.clearTimeout=originalClearTimeout;}
""")


@pytest.mark.parametrize('error_body', ['html', 'json'])
def test_queue_http_retry_after_survives_edge_error_body(error_body):
    node(r"""
import assert from 'node:assert/strict';
import {createPromptQueueController} from './frontend/assets/views/agent-chat/prompt-queue.js';
globalThis.window={location:{href:'https://fleet.test/'},sessionStorage:{getItem(){return null;}}};
const {platformRequest}=await import('./frontend/assets/api/client.js');
const body=ERROR_BODY === 'html' ? '<html>Too many requests</html>' : JSON.stringify({ok:false,error:'rate_limited',detail:'Wait',request_id:null});
globalThis.fetch=async()=>new Response(body,{status:429,headers:{'Retry-After':'60'}});
await assert.rejects(platformRequest('/queue'),error=>error.status===429 && error.retryAfter===60,
  'HTTP header must survive non-JSON edge response');
const originalNow=Date.now,originalSetTimeout=globalThis.setTimeout,originalClearTimeout=globalThis.clearTimeout;
let now=1000,reads=0,nextTimer=0;
const timers=new Map();
Date.now=()=>now;
globalThis.setTimeout=(fn,delay)=>{const id=++nextTimer;timers.set(id,{fn,delay});return id;};
globalThis.clearTimeout=id=>timers.delete(id);
const queue=createPromptQueueController({sessionId:'s',interval:5,
  service:{async read(){reads++;return platformRequest('/queue');}},
  journal:{async read(){return {draft:'',operations:[]};}}});
try {
  await queue.mount({supported:true,available:true,schema_version:1});
  assert.equal(reads,1);assert.equal([...timers.values()].at(-1).delay,60000);
  now+=5000;await queue.refresh();assert.equal(reads,1,'edge limit cannot be retried at the default delay');
} finally {queue.dispose();Date.now=originalNow;globalThis.setTimeout=originalSetTimeout;globalThis.clearTimeout=originalClearTimeout;}
""".replace('ERROR_BODY', repr(error_body)))


def test_queue_read_failures_back_off_with_cap_and_reset_after_success():
    node(r"""
import assert from 'node:assert/strict';
import {createPromptQueueController} from './frontend/assets/views/agent-chat/prompt-queue.js';
const originalNow=Date.now,originalSetTimeout=globalThis.setTimeout,originalClearTimeout=globalThis.clearTimeout;
let now=1000,nextTimer=0,reads=0;
const timers=new Map();
Date.now=()=>now;
globalThis.setTimeout=(fn,delay)=>{const timer=++nextTimer;timers.set(timer,{fn,delay});return timer;};
globalThis.clearTimeout=timer=>timers.delete(timer);
const snapshot={session_id:'s',revision:'1',capabilities:{enqueue:true},items:[],active:null,barrier:null};
const queue=createPromptQueueController({sessionId:'s',interval:5,journal:{async read(){return {draft:'',operations:[]};}},
  service:{async read(){reads++;if(reads!==7)throw {status:503};return structuredClone(snapshot);}}});
try {
  await queue.mount({supported:true,available:true,schema_version:1});
  for(const [index,delay] of [1000,2000,4000,8000,15000,15000].entries()) {
    const before=reads;
    assert.equal([...timers.values()].at(-1).delay,delay,'bounded read backoff '+index);
    await queue.refresh();assert.equal(reads,before,'explicit refresh cannot bypass read backoff');
    now+=delay;await queue.refresh();
  }
  assert.equal(reads,7);assert.equal(queue.getState().readError,'');
  assert.equal([...timers.values()].at(-1).delay,5,'success restores normal polling');
  await queue.refresh();assert.equal(reads,8);
  assert.equal([...timers.values()].at(-1).delay,1000,'success resets the failure counter');
} finally {queue.dispose();Date.now=originalNow;globalThis.setTimeout=originalSetTimeout;globalThis.clearTimeout=originalClearTimeout;}
""")


def test_retry_after_blocks_every_read_entrypoint_without_changing_explicit_write_semantics():
    node(r"""
import assert from 'node:assert/strict';
import {createPromptQueueController} from './frontend/assets/views/agent-chat/prompt-queue.js';
const originalNow=Date.now,originalSetTimeout=globalThis.setTimeout,originalClearTimeout=globalThis.clearTimeout;
let now=1000,nextTimer=0,reads=0,lookups=0,histories=0,mutations=0,failRead=false,failLookup=false,failHistory=false,lookupFound=false;
const timers=new Map();Date.now=()=>now;
globalThis.setTimeout=(fn,delay)=>{const timer=++nextTimer;timers.set(timer,{fn,delay});return timer;};
globalThis.clearTimeout=timer=>timers.delete(timer);
const snapshot={session_id:'s',revision:'1',capabilities:{enqueue:true,cancel:true},active:null,barrier:null,
  items:[{item_id:'pqi_1',state:'pending',text:'current',allowed_actions:['cancel']}]};
const op={kind:'submission',body:{client_token:'original',text:'unconfirmed'}};
const service={
  async read(){reads++;if(failRead)throw {status:429,retryAfter:60};return structuredClone(snapshot);},
  async lookup(){lookups++;if(failLookup)throw {status:429,retryAfter:60};if(lookupFound)return {item:{item_id:'pqi_1'}};throw {status:404};},
  async history(){histories++;if(failHistory)throw {status:429,retryAfter:60};return {session_id:'s',items:[],next_cursor:null};},
  async mutate(body){mutations++;return {receipt:{request_id:body.request_id,outcome:'accepted'},snapshot:structuredClone(snapshot)};},
};
const queue=createPromptQueueController({sessionId:'s',service,interval:5,
  journal:{async read(){return {draft:'',operations:[op]};},async saveOperation(){return true;},async removeOperation(){return true;}}});
try {
  await queue.mount({supported:true,available:true,schema_version:1});
  const blockedReads=async label=>{
    const before=[reads,lookups,histories];
    await queue.refresh();await queue.lookup('original');await queue.loadHistory();
    assert.deepEqual([reads,lookups,histories],before,label+' blocks every explicit read');
    assert.equal([...timers.values()].at(-1).delay,60000,label+' schedules after server deadline');
  };
  failRead=true;await queue.refresh();await blockedReads('snapshot 429');
  now+=60000;failRead=false;await queue.refresh();
  failLookup=true;await queue.lookup('original');await blockedReads('lookup 429');
  now+=60000;failLookup=false;await queue.refresh();
  failHistory=true;await queue.loadHistory();await blockedReads('history 429');
  now+=60000;failHistory=false;await queue.loadHistory();
  assert.equal(histories,2,'history can resume only after the deadline');
  lookupFound=true;await queue.lookup('original');
  failRead=true;await queue.refresh();
  await queue.mutate({type:'cancel',item_id:'pqi_1'});
  assert.equal(mutations,1,'read-only backoff does not invent a new business-write restriction');
} finally {queue.dispose();Date.now=originalNow;globalThis.setTimeout=originalSetTimeout;globalThis.clearTimeout=originalClearTimeout;}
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


def test_operator_session_contract_requires_verifiable_identity_context_without_account():
    node(r"""
import assert from 'node:assert/strict';
globalThis.window={FleetConfig:{apiBaseUrl:'http://fixture/api'},sessionStorage:{getItem(){return '';}}};
const {getOperatorSession}=await import('./frontend/assets/api/client.js');
let payload;
globalThis.fetch=async()=>new Response(JSON.stringify(payload),{status:200,headers:{'Content-Type':'application/json'}});
for(const auth_context of [undefined,null,{},'', 'oc1_'+ 'a'.repeat(65),'operator@example.test']) {
  payload={authenticated:true,...(auth_context===undefined?{}:{auth_context})};
  await assert.rejects(getOperatorSession(),error=>error.kind==='contract'&&error.code==='invalid_session');
}
payload={authenticated:true,auth_context:'oc1_'+'a'.repeat(64)};
assert.equal((await getOperatorSession()).auth_context,payload.auth_context);
payload={authenticated:true,user:{id:'account-a',role:'user'}};
assert.equal((await getOperatorSession()).user.id,'account-a','account mode retains its stable user DTO contract');
""")


def test_queue_restores_authority_without_stale_busy_state_or_private_text():
    node(r"""
import assert from 'node:assert/strict';
import {createPromptQueueController} from './frontend/assets/views/agent-chat/prompt-queue.js';
import {createQueueJournal} from './frontend/assets/views/agent-chat/queue-journal.js';
const cap={supported:true,available:true,schema_version:1};
const snap={schema_version:1,session_id:'s',revision:'1',capabilities:{enqueue:true},items:[],active:null,barrier:null};
for (const failure of ['read','submit','history']) {
  let denied=true,writes=0;
  const journal=createQueueJournal({apiOrigin:'http://fixture/api',accountId:null,sessionId:'s'});
  const service={async read(){if(failure==='read'&&denied)throw {status:403};return structuredClone(snap);},
    async submit(body){writes++;if(failure==='submit'&&denied)throw {status:403};return {item:{item_id:'pqi_1',text:body.text},revision:'1'};},
    async history(){if(denied)throw {status:403};return {session_id:'s',items:[],next_cursor:null};}};
  const queue=createPromptQueueController({sessionId:'s',service,journal,interval:100000});
  await queue.mount(cap);
  if(failure!=='read')await queue.setDraft('private before denial');
  if(failure==='submit')await queue.enqueue('private before denial');
  if(failure==='history')await queue.loadHistory();
  assert.equal(queue.getState().revoked,true,failure+' must revoke access');
  assert.equal(queue.getState().draft,'');assert.equal(queue.getState().operations.length,0);
  denied=false;await queue.updateAuthority(cap);await queue.refresh();
  assert.equal(queue.getState().snapshot?.revision,'1',failure+' must resume fresh snapshot reads');
  assert.equal(queue.getState().loading,false);assert.equal(queue.getState().writing,false);
  assert.equal(queue.getState().historyLoading,false);
  assert.equal(queue.getState().draft,'','reauthorization cannot restore cleared plaintext');
  await queue.enqueue('explicit message after restoration');
  assert.equal(writes,failure==='submit'?2:1,failure+' must permit a fresh explicit submission');
  queue.dispose();
}
""")


def test_queue_token_journal_is_memory_only_and_reports_refresh_loss():
    node(r"""
import assert from 'node:assert/strict';
import {createPromptQueueController} from './frontend/assets/views/agent-chat/prompt-queue.js';
import {createQueueJournal} from './frontend/assets/views/agent-chat/queue-journal.js';
const indexedDB={open(){throw new Error('token identity must not open persistent storage');}};
const options={apiOrigin:'http://fixture/api',accountId:null,sessionId:'s',indexedDB};
const journal=createQueueJournal(options);
await journal.setDraft('private token draft');
await journal.saveOperation({kind:'submission',body:{client_token:'frozen-token',text:'original'}});
assert.equal((await journal.read()).draft,'private token draft');
assert.equal((await createQueueJournal(options).read()).draft,'','another identity lifetime cannot recover token plaintext');
assert.equal((await createQueueJournal(options).read()).operations.length,0);
const queue=createPromptQueueController({sessionId:'s',journal,interval:100000,
  service:{async lookup(){throw {status:404};},async read(){return {session_id:'s',revision:'1',items:[],active:null,capabilities:{enqueue:true},barrier:null};}}});
await queue.mount({supported:true,available:true,schema_version:1});
assert.match(queue.getState().storageWarning,/没有稳定账号 ID/);
assert.match(queue.getState().storageWarning,/内存/);
assert.match(queue.getState().storageWarning,/刷新或关闭页面后无法找回/);
await queue.clearSensitive();await queue.updateAuthority({supported:true,available:true,schema_version:1});
assert.equal(queue.getState().draft,'');assert.equal(queue.getState().operations.length,0);queue.dispose();
""")


def test_queue_account_not_ready_allows_only_authorized_cancellation():
    node(r"""
import assert from 'node:assert/strict';
import {createPromptQueueController} from './frontend/assets/views/agent-chat/prompt-queue.js';
import {createQueueJournal} from './frontend/assets/views/agent-chat/queue-journal.js';
const snapshot={session_id:'s',revision:'1',capabilities:{enqueue:false,cancel:true,edit:true,pause:true,acknowledge_failure:true},
  items:[{item_id:'pqi_1',state:'pending',text:'original',allowed_actions:['cancel','edit','pause']}],active:null,
  barrier:{code:'review_required',command_id:'cmd_1'}};
const mutations=[],submissions=[];
const queue=createPromptQueueController({sessionId:'s',interval:100000,
  journal:createQueueJournal({apiOrigin:'http://fixture/api',accountId:null,sessionId:'s'}),
  service:{async read(){return structuredClone(snapshot);},async submit(body){submissions.push(body);},
    async mutate(body){mutations.push(body);return {receipt:{request_id:body.request_id,outcome:'accepted'},snapshot:structuredClone(snapshot)};}}});
await queue.mount({supported:true,available:false,schema_version:1,reason_code:'provider_account_not_ready'});
await queue.enqueue('cannot submit');await queue.mutate({type:'edit',item_id:'pqi_1',text:'cannot edit'});
await queue.mutate({type:'pause',item_id:'pqi_1'});await queue.mutate({type:'acknowledge_failure',command_id:'cmd_1'});
assert.equal(submissions.length,0);assert.equal(mutations.length,0,'native-use actions still require available');
await queue.mutate({type:'cancel',item_id:'pqi_1'});
assert.equal(mutations.length,1,'owner cancellation must not depend on enqueue permission');
assert.equal(mutations[0].action.type,'cancel');assert.equal(mutations[0].expected_revision,'1');
snapshot.capabilities.cancel=false;await queue.refresh();await queue.mutate({type:'cancel',item_id:'pqi_1'});
snapshot.capabilities.cancel=true;snapshot.items[0].allowed_actions=[];await queue.refresh();await queue.mutate({type:'cancel',item_id:'pqi_1'});
assert.equal(mutations.length,1,'cancellation requires both snapshot capability and item permission');queue.dispose();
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
                                check=False, text=True, capture_output=True, timeout=90)
        assert result.returncode == 0, result.stdout + result.stderr
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


def test_queue_real_http_lookup_never_replays_writes(tmp_path):
    if not os.environ.get('FLEET_PLAYWRIGHT_MODULE'):
        pytest.skip('Set FLEET_PLAYWRIGHT_MODULE for prompt queue HTTP acceptance')
    from werkzeug.serving import make_server

    from hub.bootstrap import create_app
    from hub.config import FleetConfig
    from tests.test_prompt_queue_service import OWNER, SID, observation

    app = create_app(FleetConfig.from_root(tmp_path, dev_operator=OWNER,
        frontend_dir=ROOT / 'frontend', session_repositories_enabled=True,
        supervisor_enabled=True, supervisor_signing_raw=bytes(range(32)),
        session_encryption_raw=bytes(range(32)), supervisor_credentials={'m1':'test-secret'},
        prompt_queue_enabled=True))
    services = app.extensions['fleet']['services']
    # Synthetic native sessions use an explicit fixture admission authority;
    # production personal-account binding is covered by the Hub/node suites.
    services['sessions'].account_admission = lambda session, actor: {
        'machine_id': session['machine_id'], 'session_id': session['session_id'],
        'attempt_id': session['attempt_id'], 'owner_id': actor,
        'provider_account_id': 'pa_' + 'c' * 32,
    }
    repo = services['sessions'].session_repo
    repo.upsert_session({'session_id':SID, 'machine_id':'m1', 'attempt_id':'a1',
        'process_group_id':'g1', 'managed':True, 'agent_family':'agy', 'capture_quality':'structured'})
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
            check=False,text=True,capture_output=True,timeout=60)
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


def test_queue_token_operator_real_http_memory_scope_and_access_restoration(tmp_path):
    if not os.environ.get('FLEET_PLAYWRIGHT_MODULE'):
        pytest.skip('Set FLEET_PLAYWRIGHT_MODULE for prompt queue token web acceptance')
    from flask import jsonify, request
    from werkzeug.serving import make_server

    from hub.bootstrap import create_app
    from hub.config import FleetConfig
    from tests.test_prompt_queue_service import OWNER, SID, observation

    app = create_app(FleetConfig.from_root(tmp_path, dev_operator=OWNER,
        frontend_dir=ROOT / 'frontend', session_repositories_enabled=True,
        supervisor_enabled=True, supervisor_signing_raw=bytes(range(32)),
        session_encryption_raw=bytes(range(32)), supervisor_credentials={'m1': 'test-secret'},
        prompt_queue_enabled=True))
    services = app.extensions['fleet']['services']
    services['sessions'].account_admission = lambda session, actor: {
        'machine_id': session['machine_id'], 'session_id': session['session_id'],
        'attempt_id': session['attempt_id'], 'owner_id': actor,
        'provider_account_id': 'pa_' + 'c' * 32,
    }
    repo = services['sessions'].session_repo
    repo.upsert_session({'session_id':SID, 'machine_id':'m1', 'attempt_id':'a1',
        'process_group_id':'g1', 'managed':True, 'agent_family':'agy', 'capture_quality':'structured'})
    repo.update_session_metadata(SID, 1, {'runtime_protocol': 'acp', 'native_identity_state': 'verified'})
    repo.set_capabilities(SID, ['native_resume'])
    services['prompt_queue'].ingest_observations('m1', [observation('busy')])
    prefix = f'/api/sessions/{SID}/prompt-queue'
    permission = {'deny': False}

    @app.before_request
    def deny_fixture_submission():
        if permission['deny'] and request.path == prefix + '/items' and request.method == 'POST':
            return jsonify(error='forbidden'), 403

    @app.post('/_fixture/queue-permission')
    def fixture_permission():
        permission['deny'] = request.json['deny']
        return jsonify(permission)

    with app.test_client() as setup_client:
        operator_session = setup_client.get('/api/operator/session').json
        assert operator_session['authenticated'] is True and 'user' not in operator_session
        assert operator_session['auth_context'].startswith('oc1_')

    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        result = subprocess.run(['node', str(ROOT / 'tests/fixtures/frontend/prompt_queue_browser.cjs'),
            f'http://127.0.0.1:{server.server_port}', 'http-token', SID],
            check=False, text=True, capture_output=True, timeout=90)
        assert result.returncode == 0, result.stdout + result.stderr
        snapshot = app.test_client().get(prefix).json
        assert [item['text'] for item in snapshot['items']] == [
            '令牌操作员 1440 入队', '重新授权后 1440 入队',
            '令牌操作员 390 入队', '重新授权后 390 入队']
        assert not services['supervisor'].poll('m1'), 'busy fixture must not dispatch an Agent command'
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


def test_queue_token_operator_same_tab_identity_switch_does_not_retain_draft(tmp_path):
    if not os.environ.get('FLEET_PLAYWRIGHT_MODULE'):
        pytest.skip('Set FLEET_PLAYWRIGHT_MODULE for prompt queue HTTP acceptance')
    from werkzeug.serving import make_server

    from hub.bootstrap import create_app
    from hub.config import FleetConfig
    from tests.test_prompt_queue_service import OWNER, SID, observation

    app = create_app(FleetConfig.from_root(tmp_path, dev_operator=OWNER,
        frontend_dir=ROOT / 'frontend', session_repositories_enabled=True,
        supervisor_enabled=True, supervisor_signing_raw=bytes(range(32)),
        session_encryption_raw=bytes(range(32)), supervisor_credentials={'m1': 'test-secret'},
        prompt_queue_enabled=True))
    services = app.extensions['fleet']['services']
    services['sessions'].account_admission = lambda session, actor: {
        'machine_id': session['machine_id'], 'session_id': session['session_id'],
        'attempt_id': session['attempt_id'], 'owner_id': actor,
        'provider_account_id': 'pa_' + 'c' * 32,
    }
    repo = services['sessions'].session_repo
    repo.upsert_session({'session_id':SID, 'machine_id':'m1', 'attempt_id':'a1',
        'process_group_id':'g1', 'managed':True, 'agent_family':'agy', 'capture_quality':'structured'})
    repo.update_session_metadata(SID, 1, {'runtime_protocol': 'acp', 'native_identity_state': 'verified'})
    repo.set_capabilities(SID, ['native_resume'])
    services['prompt_queue'].ingest_observations('m1', [observation('busy')])
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        result = subprocess.run(['node', str(ROOT / 'tests/fixtures/frontend/prompt_queue_browser.cjs'),
            f'http://127.0.0.1:{server.server_port}', 'http-token-switch', SID],
            check=False, text=True, capture_output=True, timeout=60)
        assert result.returncode == 0, result.stdout + result.stderr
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
