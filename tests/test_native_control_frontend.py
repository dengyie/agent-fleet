"""Runtime input UI preserves original operation identity and never replays."""
from __future__ import annotations

import subprocess
import os
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest

ROOT = Path(__file__).resolve().parents[1]


def node(script):
    result = subprocess.run(['node', '--input-type=module'], check=False, cwd=ROOT,
                            text=True, input=script, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr


RECEIPT = """
const generation='rig_'+'a'.repeat(64);
const receipt=(changes={})=>({request_id:'ri_'+'b'.repeat(32),command_id:'cmd_1',session_id:'s',
 operation:'steer',runtime_generation:generation,created_s:1796200000,state:'accepted',reason_code:'native_ack',
 writer_blocked:true,replayed:false,...changes});
const capability={available:true,capabilities:['steer','interrupt'],runtime_generation:generation,reason_code:'native_ack'};
"""


def test_runtime_input_strict_dto_preserves_operation_id_and_current_capability():
    node(RECEIPT + r"""
import assert from 'node:assert/strict';
import {parseRuntimeInputReceipt,parseRuntimeInputCapabilities,parseSession} from './frontend/assets/api/contracts.js';
const value=parseRuntimeInputReceipt({receipt:receipt(),request_id:'transport-trace'}, {session_id:'s',operation:'steer',runtime_generation:generation});
assert.equal(value.request_id,receipt().request_id);
assert.notEqual(value.request_id,'transport-trace');
assert.ok(Object.isFrozen(value));
assert.deepEqual(parseRuntimeInputCapabilities(capability),capability);
for(const extra of [{native_thread_id:'hidden'},{turn_id:'hidden'},{raw:'hidden'},{unexpected:true}]) {
 assert.throws(()=>parseRuntimeInputReceipt({receipt:receipt(extra),request_id:'transport'}));
 assert.throws(()=>parseRuntimeInputCapabilities({...capability,...extra}));
}
for(const changes of [{session_id:'other'},{operation:'interrupt'},{command_id:'other'},
 {request_id:'ri_'+'c'.repeat(32)},{runtime_generation:'rig_'+'f'.repeat(64)}])
 assert.throws(()=>parseRuntimeInputReceipt({receipt:receipt(changes)},
   {session_id:'s',operation:'steer',command_id:'cmd_1',request_id:receipt().request_id,runtime_generation:generation}));
for(const changes of [{state:'succeeded'},{writer_blocked:1},{replayed:null},{created_s:NaN},
 {completion_observed:1},{request_id:'native-thread'},{reason_code:'arbitrary_native_error'}])
 assert.throws(()=>parseRuntimeInputReceipt({receipt:receipt(changes)}));
assert.throws(()=>parseRuntimeInputCapabilities({...capability,available:false}));
assert.throws(()=>parseRuntimeInputCapabilities({...capability,capabilities:['steer','steer']}));
assert.equal(parseSession({session:{session_id:'s',runtime_input:capability}}).session.runtime_input.available,true);
""")


def test_runtime_input_client_uses_exact_routes_and_bodies():
    node(RECEIPT + r"""
import assert from 'node:assert/strict';
globalThis.window={location:{href:'https://fleet.test/',origin:'https://fleet.test'},sessionStorage:{getItem(){return '';}}};
const api=await import('./frontend/assets/api/client.js');
const calls=[];
globalThis.fetch=async(url,options)=>{calls.push({url,...options,body:JSON.parse(options.body)});
 return new Response(JSON.stringify({receipt:receipt({operation:url.endsWith('/interrupt')?'interrupt':'steer'}),request_id:'trace'}),{status:200});};
const body={client_token:'original-token',expected_runtime_generation:generation,text:'补充'};
assert.equal((await api.steerSession('s',body)).request_id,receipt().request_id);
await api.interruptSession('s',{client_token:'interrupt-token',expected_runtime_generation:generation});
await api.lookupRuntimeInput('s',{client_token:'original-token'});
assert.deepEqual(calls.map(row=>row.url),['/api/sessions/s/steering','/api/sessions/s/interrupt','/api/sessions/s/runtime-input/operations/lookup']);
assert.deepEqual(calls.map(row=>row.body),[body,{client_token:'interrupt-token',expected_runtime_generation:generation},{client_token:'original-token'}]);
assert.ok(calls.every(row=>row.method==='POST'&&row.cache==='no-store'));
for(const changes of [{method:'turn/steer'},{native_thread_id:'hidden'},{expected_generation:generation}])
 await assert.rejects(api.steerSession('s',{...body,...changes}));
assert.equal(calls.length,3,'invalid browser fields never reach fetch');
""")


def test_native_chat_service_binds_runtime_receipts_without_native_protocol():
    node(RECEIPT + r"""
import assert from 'node:assert/strict';
import {createNativeChatService} from './frontend/assets/views/agent-chat/service.js';
const calls=[],aborter=new AbortController();
let answer=receipt();
const api={steerSession:async(...args)=>{calls.push(args);return answer;},
 interruptSession:async(...args)=>{calls.push(args);return receipt({operation:'interrupt'});},
 lookupRuntimeInput:async(...args)=>{calls.push(args);return answer;}};
const service=createNativeChatService(api);
const operation={client_token:'original-token',expected_runtime_generation:generation,text:'补充'};
await service.steer('s',operation,{signal:aborter.signal});
await service.interrupt('s',{client_token:'interrupt-token',expected_runtime_generation:generation},{signal:aborter.signal});
await service.lookupRuntimeInput('s',{client_token:'original-token'},{signal:aborter.signal});
assert.equal(calls.length,3);assert.ok(calls.every(row=>row[2].signal===aborter.signal));
answer=receipt({session_id:'foreign'});await assert.rejects(service.steer('s',operation));
answer=receipt({operation:'interrupt'});await assert.rejects(service.steer('s',operation));
""")


def test_runtime_presentation_never_claims_accepted_is_completed_or_stop_ack_is_stopped():
    node(RECEIPT + r"""
import assert from 'node:assert/strict';
import {runtimeInputPresentation} from './frontend/assets/views/agent-chat/runtime-input.js';
assert.equal(runtimeInputPresentation(receipt()).label,'当前轮已接受补充');
assert.equal(runtimeInputPresentation(receipt({state:'unknown',reason_code:'native_input_unknown'})).label,'补充是否送达尚未确认');
assert.equal(runtimeInputPresentation(receipt({state:'unknown'})).readOnly,true);
assert.equal(runtimeInputPresentation(receipt({state:'unknown'})).canQueue,false);
assert.equal(runtimeInputPresentation(receipt({state:'rejected',reason_code:'native_error'})).canQueue,false,'fallback remains hidden until its separate contract is wired');
const stopped=receipt({operation:'interrupt',completion_observed:true,writer_blocked:true});
assert.equal(runtimeInputPresentation(stopped).label,'已请求中断，等待结束确认');
assert.equal(runtimeInputPresentation({...stopped,writer_blocked:false}).label,'已确认中断且写入已释放');
assert.equal(runtimeInputPresentation(receipt({operation:'interrupt',writer_blocked:false,completion_observed:false})).label,'已请求中断，等待结束确认');
""")


def test_runtime_controller_persists_before_write_then_recovers_only_by_original_lookup():
    node(RECEIPT + r"""
import assert from 'node:assert/strict';
import {createRuntimeInputController} from './frontend/assets/views/agent-chat/runtime-input.js';
const calls=[],saved=[],updates=[];
const journal={async read(){return {operations:[]};},async saveOperation(op){calls.push('persist');saved.push(structuredClone(op));return {ok:true,durable:true};},
 async noteReceipt(op,value){calls.push('receipt');updates.push(value);return {ok:true};},dispose(){}};
const service={async steer(id,body){calls.push(['write',body]);throw {kind:'network'};},
 async lookupRuntimeInput(id,body){calls.push(['lookup',body]);return receipt({state:'unknown',reason_code:'native_input_unknown'});}};
const controller=createRuntimeInputController({sessionId:'s',service,journal,newToken:()=> 'original-token'});
await controller.mount(capability);
assert.equal(await controller.steer('补充'),true);
assert.equal(calls[0],'persist');assert.equal(calls[1][0],'write');
assert.deepEqual(calls[2],['lookup',{client_token:'original-token'}]);
assert.equal(saved[0].body.client_token,'original-token');
assert.equal(saved[0].body.expected_runtime_generation,generation);
assert.ok(Object.isFrozen(controller.getState().operations[0].body));
assert.equal(controller.getState().operations[0].receipt.state,'unknown');
await controller.lookup('original-token');await controller.steer('do not replace unknown');
assert.equal(calls.filter(row=>Array.isArray(row)&&row[0]==='write').length,1);
controller.dispose();
""")


def test_runtime_controller_ignores_late_identity_ack_and_keeps_generation_frozen():
    node(RECEIPT + r"""
import assert from 'node:assert/strict';
import {createRuntimeInputController} from './frontend/assets/views/agent-chat/runtime-input.js';
let resolve,changes=0;
const held=new Promise(done=>{resolve=done;});
const lifetime=new AbortController();
const journal={async read(){return {operations:[]};},async saveOperation(){return {ok:true};},async noteReceipt(){throw new Error('late ack must not persist');},dispose(){}};
const controller=createRuntimeInputController({sessionId:'s',identitySignal:lifetime.signal,journal,
 service:{steer:()=>held},onChange(){changes++;},newToken:()=> 'original-token'});
await controller.mount(capability);const writing=controller.steer('private draft');
await new Promise(done=>setTimeout(done,0));
const frozen=controller.getState().operations[0].body.expected_runtime_generation;
controller.updateAuthority({...capability,runtime_generation:'rig_'+'c'.repeat(64)});
assert.equal(frozen,generation);
lifetime.abort();const count=changes;resolve(receipt());await writing;
assert.equal(controller.getState().operations.length,0);assert.equal(changes,count);
controller.dispose();
""")


def test_runtime_native_scope_is_pending_only_and_generic_recovery_stays_read_only():
    node(RECEIPT + r"""
import assert from 'node:assert/strict';
import {createNativeSessionJournal,createWorkbenchJournal} from './frontend/assets/views/workbench/journal.js';
import {createNativeSessionScope} from './frontend/assets/views/workbench/scope.js';
import {parseWorkbenchRef} from './frontend/assets/views/workbench/refs.js';
import {parsePendingOperation,parseNativeSessionPendingOperation,createWorkbenchRecovery} from './frontend/assets/views/workbench/pending-operations.js';
const scope=createNativeSessionScope({apiOrigin:'https://fleet.test/api',accountId:'a',sessionId:'s'});
assert.deepEqual(scope.ref,{kind:'native_session',id:'s'});assert.throws(()=>parseWorkbenchRef(scope.ref));
assert.throws(()=>createWorkbenchJournal({scope}));
const journal=createNativeSessionJournal({apiOrigin:scope.origin,accountId:'a',sessionId:'s',indexedDB:null,storage:null});
for(const name of ['writeDraft','writeLayout','writePosition','beginOperation','readDraft'])assert.equal(journal[name],undefined);
const op={protocol:'native_runtime_steer',ref:scope.ref,payload:{client_token:'original',expected_runtime_generation:generation,text:'private'},createdAt:1};
const parsed=parseNativeSessionPendingOperation(op,'s');assert.ok(Object.isFrozen(parsed.payload));
assert.throws(()=>parsePendingOperation(op));
assert.throws(()=>parseNativeSessionPendingOperation({...op,payload:{...op.payload,native_thread_id:'hidden'}},'s'));
assert.throws(()=>parsePendingOperation({protocol:'native_message',ref:{kind:'native',id:'wb1_'+'a'.repeat(40)},createdAt:1,payload:{client_token:'x',text:'x',expected_runtime_generation:generation}}));
assert.equal((await journal.saveOperation(op)).ok,true);
assert.equal((await journal.saveOperation(op)).ok,true);
assert.equal((await journal.saveOperation({...op,payload:{...op.payload,text:'changed'}})).reason,'operation_identity_conflict');
assert.equal((await journal.saveOperation({...op,payload:{...op.payload,client_token:'another'}})).reason,'operation_pending');
let posts=0;
const recovery=createWorkbenchRecovery({journal,receipts:{native_runtime_steer:{method:'POST',read(){posts++;}}}});
await recovery.recover();
assert.equal(posts,0);assert.equal((await journal.readOperations()).operations[0].recoveryState,'unknown_unsupported');
assert.equal((await journal.readOperations()).operations[0].payload.text,'private');
recovery.dispose();journal.dispose();
""")


def test_runtime_controller_gate_off_never_looks_up_and_writer_ack_keeps_lane_blocked():
    node(RECEIPT + r"""
import assert from 'node:assert/strict';
import {createRuntimeInputController} from './frontend/assets/views/agent-chat/runtime-input.js';
const operation={operation:'steer',body:{client_token:'old',expected_runtime_generation:generation,text:'original'},createdAt:1,receipt:receipt()};
let lookups=0,writes=0;
const journal={async read(){return {operations:[operation]};},async noteReceipt(){return {ok:true};},async saveOperation(){return {ok:true};},dispose(){}};
const controller=createRuntimeInputController({sessionId:'s',journal,service:{async lookupRuntimeInput(){lookups++;return receipt({writer_blocked:false});},async interrupt(){writes++;}}});
await controller.mount(null);await controller.refresh();await controller.lookup('old');
assert.equal(lookups,0,'missing server field keeps all runtime routes closed');
controller.updateAuthority(capability);assert.equal(controller.canWrite('interrupt'),false);await controller.interrupt();
assert.equal(writes,0,'accepted ack does not permit a second input before writer release');
await controller.refresh();assert.equal(controller.canWrite('interrupt'),true);controller.dispose();
""")


def test_runtime_input_browser():
    if not os.environ.get('FLEET_PLAYWRIGHT_MODULE'):
        pytest.skip('Set FLEET_PLAYWRIGHT_MODULE for runtime input browser acceptance')
    handler = partial(SimpleHTTPRequestHandler, directory=str(ROOT / 'frontend'))
    server = ThreadingHTTPServer(('127.0.0.1', 0), handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        result = subprocess.run(['node', str(ROOT / 'tests/fixtures/frontend/native_control_browser.cjs'),
                                 f'http://127.0.0.1:{server.server_port}'], check=False, cwd=ROOT,
                                text=True, capture_output=True, timeout=120)
        assert result.returncode == 0, result.stdout + result.stderr
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)
