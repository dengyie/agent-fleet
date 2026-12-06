"""Rejected native steer transfers preserve their parent and independent token."""
from __future__ import annotations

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
                            text=True, input=script, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr


COMMON = r"""
import assert from 'node:assert/strict';
const generation='rig_'+'a'.repeat(64), requestId='ri_'+'b'.repeat(32);
const capability={available:true,capabilities:['steer','interrupt'],runtime_generation:generation,reason_code:'native_ack'};
const unavailable={available:false,capabilities:[],runtime_generation:null,reason_code:'no_active_turn'};
const queueCapability={supported:true,available:true,schema_version:1,reason_code:'available'};
const receipt=(changes={})=>({request_id:requestId,command_id:'cmd_1',session_id:'s',operation:'steer',
 runtime_generation:generation,created_s:1796200000,state:'rejected',reason_code:'native_error',writer_blocked:true,replayed:false,...changes});
const result=(changes={})=>({receipt:receipt({writer_blocked:false}),queue:{item_id:'pqi_ri_'+'b'.repeat(32),state:'pending',command_id:null,revision:'3'},
 replayed:false,request_id:'transport-trace',...changes});
const original={operation:'steer',body:{client_token:'original-token',expected_runtime_generation:generation,text:' 原补充 \n保持原样 '},createdAt:1,receipt:receipt()};
const fallback={operation:'queue_fallback',body:{client_token:'transfer-token',parent_request_id:requestId},createdAt:2};
"""


def test_fallback_dto_binds_parent_queue_identity_and_monotonic_revision():
    node(COMMON + r"""
import {parseRuntimeInputQueueFallback as parse} from './frontend/assets/api/runtime-input-fallback-contracts.js';
const parsed=parse(result(),{receipt:{session_id:'s',request_id:requestId,runtime_generation:generation,command_id:'cmd_1'}});
assert.equal(parsed.receipt.request_id,requestId);assert.equal(parsed.request_id,'transport-trace');
assert.ok(Object.isFrozen(parsed));assert.ok(Object.isFrozen(parsed.receipt));assert.ok(Object.isFrozen(parsed.queue));
for(const value of [result({extra:true}),result({text:'secret'}),result({replayed:1}),result({replayed:true}),result({request_id:''}),
 result({receipt:receipt({state:'accepted',writer_blocked:false})}),result({receipt:receipt({operation:'interrupt',writer_blocked:false})}),
 result({receipt:receipt()}),result({queue:{...result().queue,item_id:'pqi_other'}}),
 result({queue:{...result().queue,revision:3}}),result({queue:{...result().queue,revision:'0'}}),
 result({queue:{...result().queue,revision:'9223372036854775808'}}),result({queue:{...result().queue,text:'body'}}),
 result({queue:{...result().queue,state:'arbitrary'}})]) assert.throws(()=>parse(value));
for(const field of ['session_id','request_id','command_id','runtime_generation','reason_code','created_s']) {
 const bad={...parsed.receipt,[field]:field==='created_s'?1:'foreign'};
 assert.throws(()=>parse(result(),{receipt:bad}));
}
const newer=result({queue:{...result().queue,revision:'8',state:'running',command_id:'cmd_next'}});
assert.equal(parse(newer,{queue:parsed.queue}).queue.revision,'8');
assert.throws(()=>parse(result(),{queue:newer.queue}));
assert.throws(()=>parse(result({queue:{...newer.queue,revision:'8',state:'pending'}}),{queue:newer.queue}));
assert.throws(()=>parse(result({queue:{...newer.queue,revision:'9',command_id:'cmd_other'}}),{queue:newer.queue}));
""")


def test_fallback_api_routes_send_only_new_token_and_service_preserves_binding():
    node(COMMON + r"""
globalThis.window={location:{href:'https://fleet.test/',origin:'https://fleet.test'},sessionStorage:{getItem(){return '';}}};
const api=await import('./frontend/assets/api/client.js');
const calls=[];globalThis.fetch=async(url,options)=>{calls.push({url,...options,body:JSON.parse(options.body)});
 return new Response(JSON.stringify(result()),{status:200});};
const signal=new AbortController().signal,body={client_token:'transfer-token'};
await api.queueRuntimeInputFallback('s',requestId,body,{signal});
await api.lookupRuntimeInputQueueFallback('s',requestId,body,{signal});
assert.deepEqual(calls.map(value=>value.url),['/api/sessions/s/runtime-input/'+requestId+'/queue-fallback',
 '/api/sessions/s/runtime-input/'+requestId+'/queue-fallback/lookup']);
assert.ok(calls.every(value=>value.method==='POST'&&value.cache==='no-store'));
assert.deepEqual(calls.map(value=>value.body),[body,body]);
for(const bad of [{...body,text:'must never resend'},{...body,parent_request_id:requestId},{...body,expected_runtime_generation:generation}])
 await assert.rejects(api.queueRuntimeInputFallback('s',requestId,bad));
await assert.rejects(api.queueRuntimeInputFallback('s','foreign',body));assert.equal(calls.length,2);
const {createNativeChatService}=await import('./frontend/assets/views/agent-chat/service.js');
const service=createNativeChatService({queueRuntimeInputFallback:async()=>result({receipt:receipt({session_id:'other',writer_blocked:false})}),
 lookupRuntimeInputQueueFallback:async()=>result()});
await assert.rejects(service.queueRuntimeInputFallback('s',requestId,body));
assert.equal((await service.lookupRuntimeInputQueueFallback('s',requestId,body)).receipt.request_id,requestId);
""")


def test_fallback_journal_requires_rejected_parent_independent_token_and_atomic_release():
    node(COMMON + r"""
import {createRuntimeInputJournal} from './frontend/assets/views/agent-chat/runtime-input-journal.js';
const journal=createRuntimeInputJournal({apiOrigin:'/api',accountId:'a',sessionId:'s',indexedDB:null,storage:null});
assert.equal((await journal.saveOperation(fallback)).ok,false,'unproven parent must not transfer');
assert.equal((await journal.saveOperation(original)).ok,true);
assert.equal((await journal.saveOperation(fallback)).ok,false,'missing original receipt must not transfer');
await journal.noteReceipt(original,receipt({state:'pending',reason_code:'command_pending'}));
assert.equal((await journal.saveOperation(fallback)).ok,false,'pending outcome cannot transfer');
await journal.noteReceipt(original,receipt());
assert.equal((await journal.saveOperation({...fallback,body:{...fallback.body,client_token:'original-token'}})).ok,false);
assert.equal((await journal.saveOperation(fallback)).ok,true);
assert.equal((await journal.saveOperation(fallback)).ok,true,'same operation is idempotent');
assert.equal((await journal.saveOperation({...fallback,body:{...fallback.body,client_token:'second-token'}})).ok,false,'one token per parent');
assert.equal((await journal.saveOperation({...original,body:{...original.body,client_token:'next-token'}})).ok,false);
assert.equal((await journal.noteFallbackReceipt(fallback,result())).ok,true);
const stored=await journal.read();assert.equal(stored.operations.length,1);assert.equal(stored.fallbackOperations.length,1);
assert.equal(stored.operations[0].receipt.writer_blocked,false);assert.equal(stored.operations[0].receipt.state,'rejected');
assert.equal(stored.fallbackOperations[0].result.queue.item_id,result().queue.item_id);
assert.equal(stored.operations[0].body.text,original.body.text);
assert.equal((await journal.noteReceipt(original,receipt())).ok,false,'late parent cannot restore writer block');
const advanced=result({queue:{...result().queue,revision:'6',state:'running',command_id:'cmd_next'}});
assert.equal((await journal.noteFallbackReceipt(fallback,advanced)).ok,true);
await assert.rejects(journal.noteFallbackReceipt(fallback,result()),'revision cannot move back');
assert.equal((await journal.read()).fallbackOperations[0].result.queue.revision,'6');
assert.equal((await journal.saveOperation({...original,body:{...original.body,client_token:'next-token'},createdAt:3})).ok,true);
journal.dispose();
""")


def test_fallback_native_protocol_is_not_public_and_generic_recovery_cannot_post():
    node(COMMON + r"""
import {parseNativeSessionPendingOperation,parsePendingOperation,createWorkbenchRecovery} from './frontend/assets/views/workbench/pending-operations.js';
const op={protocol:'native_runtime_queue_fallback',ref:{kind:'native_session',id:'s'},payload:fallback.body,createdAt:2};
assert.ok(Object.isFrozen(parseNativeSessionPendingOperation(op,'s').payload));
assert.throws(()=>parsePendingOperation(op));assert.throws(()=>parseNativeSessionPendingOperation(op,'other'));
for(const extra of [{text:'secret'},{expected_runtime_generation:generation},{native_thread_id:'hidden'}])
 assert.throws(()=>parseNativeSessionPendingOperation({...op,payload:{...op.payload,...extra}},'s'));
let posts=0,state;
const recovery=createWorkbenchRecovery({journal:{status:()=>({revoked:false}),readOperations:async()=>({operations:[{...op,id:'fallback-id'}]}),
 async setOperationRecovery(id,value){state=value;}},receipts:{native_runtime_queue_fallback:{method:'POST',read(){posts++;}}}});
await recovery.recover();assert.equal(posts,0);assert.equal(state,'unknown_unsupported');recovery.dispose();
""")


def test_fallback_controller_explicit_transfer_does_not_depend_on_live_generation():
    node(COMMON + r"""
import {createRuntimeInputController} from './frontend/assets/views/agent-chat/runtime-input.js';
const calls=[];let next=0;
const journal={async read(){return {operations:[original]};},async saveOperation(value){calls.push(['save',value]);return {ok:true,durable:true};},
 async noteFallbackReceipt(op,value){calls.push(['proof',op,value]);return {ok:true};},dispose(){}};
const controller=createRuntimeInputController({sessionId:'s',journal,newToken:()=>{next++;return 'transfer-token';},
 service:{async queueRuntimeInputFallback(...args){calls.push(['write',...args]);return result();}}});
await controller.mount(unavailable,queueCapability);assert.equal(controller.canQueueFallback('original-token'),true);
assert.equal(calls.length,0,'rejected receipt alone cannot trigger a write');
controller.prepareQueueFallback('original-token');assert.equal(calls.length,0,'confirmation preview cannot trigger a write');
assert.equal(controller.getState().confirmationToken,'original-token');
await controller.queueFallback('original-token');
assert.deepEqual(calls.map(value=>value[0]),['save','write','proof']);
assert.deepEqual(calls[0][1].body,{client_token:'transfer-token',parent_request_id:requestId});
assert.deepEqual(calls[1].slice(1,4),['s',requestId,{client_token:'transfer-token'}]);
assert.equal(controller.getState().operations[0].body.text,original.body.text);
assert.equal(controller.getState().operations[0].receipt.state,'rejected');
assert.equal(controller.getState().operations[0].receipt.writer_blocked,false);
assert.ok(Object.isFrozen(controller.getState().fallbackOperations[0].body));
await controller.queueFallback('original-token');assert.equal(next,1,'cannot create another token after association');controller.dispose();
""")


def test_fallback_timeout_reload_and_404_only_allow_explicit_same_token_retry():
    node(COMMON + r"""
import {createRuntimeInputController} from './frontend/assets/views/agent-chat/runtime-input.js';
const calls=[];let written=0,newTokens=0;
const journal={async read(){return {operations:[original]};},async saveOperation(value){calls.push(['save',value.body]);return {ok:true};},
 async noteFallbackReceipt(){return {ok:true};},dispose(){}};
const service={async queueRuntimeInputFallback(id,parent,body){calls.push(['write',parent,body]);if(++written===1)throw {status:0};return result();},
 async lookupRuntimeInputQueueFallback(id,parent,body){calls.push(['lookup',parent,body]);throw {status:404};}};
const controller=createRuntimeInputController({sessionId:'s',journal,service,newToken:()=>{newTokens++;return 'transfer-token';}});
await controller.mount(capability,queueCapability);await controller.queueFallback('original-token');
assert.deepEqual(calls.map(value=>value[0]),['save','write','lookup']);
assert.equal(controller.getState().fallbackOperations[0].recoveryState,'not_found');assert.equal(controller.canWrite('steer'),false);
await controller.refresh();await controller.lookupQueueFallback('transfer-token');
assert.equal(written,1);assert.equal(newTokens,1);
await controller.retryQueueFallback('transfer-token');assert.equal(written,2);assert.equal(newTokens,1);
assert.ok(calls.filter(value=>value[0]==='write'||value[0]==='lookup').every(value=>value[1]===requestId&&value[2].client_token==='transfer-token'));
controller.dispose();
const restored=createRuntimeInputController({sessionId:'s',journal:{...journal,async read(){return {operations:[original],fallbackOperations:[fallback]};}},service,
 newToken(){throw new Error('restore must not generate a token');}});
await restored.mount(unavailable,{...queueCapability,available:false});await restored.refresh();
assert.equal(written,2,'restore only queries even if queue is disabled');assert.equal(restored.canRetryFallback('transfer-token'),false);
assert.equal(restored.getState().fallbackOperations[0].recoveryState,'not_found');restored.dispose();
""")


def test_fallback_wrong_receipt_and_late_revision_cannot_release_parent_or_replace_queue():
    node(COMMON + r"""
import {createRuntimeInputController} from './frontend/assets/views/agent-chat/runtime-input.js';
let answer=result({receipt:receipt({session_id:'foreign',writer_blocked:false})}),proofs=0;
const controller=createRuntimeInputController({sessionId:'s',newToken:()=> 'transfer-token',
 journal:{async read(){return {operations:[original]};},async saveOperation(){return {ok:true};},async noteFallbackReceipt(){proofs++;return {ok:true};},dispose(){}},
 service:{async queueRuntimeInputFallback(){return answer;},async lookupRuntimeInputQueueFallback(){return answer;}}});
await controller.mount(capability,queueCapability);await controller.queueFallback('original-token');
assert.equal(proofs,0);assert.equal(controller.getState().operations[0].receipt.writer_blocked,true);
answer=result({queue:{...result().queue,revision:'10',state:'running',command_id:'cmd_next'}});
await controller.lookupQueueFallback('transfer-token');assert.equal(proofs,1);
answer=result();await controller.lookupQueueFallback('transfer-token');assert.equal(proofs,1);
assert.equal(controller.getState().fallbackOperations[0].result.queue.revision,'10');
assert.equal(controller.getState().operations[0].receipt.request_id,requestId);controller.dispose();
""")


@pytest.mark.parametrize('state,operation', [('pending', 'steer'), ('unknown', 'steer'), ('accepted', 'steer'), ('rejected', 'interrupt')])
def test_fallback_rejects_non_rejected_steer_and_missing_gates(state, operation):
    node(COMMON + f"const parent={{...original,operation:'{operation}',receipt:receipt({{state:'{state}',operation:'{operation}'}})}};" + r"""
import {createRuntimeInputController} from './frontend/assets/views/agent-chat/runtime-input.js';
let writes=0;
const journal={async read(){return {operations:[parent]};},async noteReceipt(){return {ok:true};},dispose(){}};
const controller=createRuntimeInputController({sessionId:'s',journal,service:{async lookupRuntimeInput(){return parent.receipt;},
 async queueRuntimeInputFallback(){writes++;}}});
await controller.mount(capability,queueCapability);assert.equal(controller.canQueueFallback('original-token'),false);
await controller.queueFallback('original-token');assert.equal(writes,0);controller.dispose();
for(const [native,queue]of [[null,queueCapability],[capability,null],[capability,{...queueCapability,available:false}],
 [capability,{...queueCapability,schema_version:2}],[capability,{...queueCapability,supported:false}]]) {
 const c=createRuntimeInputController({sessionId:'s',journal:{...journal,async read(){return {operations:[original]};}},service:{}});
 await c.mount(native,queue);assert.equal(c.canQueueFallback('original-token'),false);await c.queueFallback('original-token');c.dispose();
}
""")


def test_fallback_late_identity_result_and_authority_change_cannot_write_or_persist():
    node(COMMON + r"""
import {createRuntimeInputController} from './frontend/assets/views/agent-chat/runtime-input.js';
let resolve,proofs=0,changes=0,writes=0;
const held=new Promise(done=>resolve=done),identity=new AbortController();
const journal={async read(){return {operations:[original]};},async saveOperation(){return {ok:true};},async noteFallbackReceipt(){proofs++;return {ok:true};},dispose(){}};
const controller=createRuntimeInputController({sessionId:'s',journal,identitySignal:identity.signal,newToken:()=> 'transfer-token',
 onChange(){changes++;},service:{queueRuntimeInputFallback(){writes++;return held;}}});
await controller.mount(capability,queueCapability);const transfer=controller.queueFallback('original-token');
await new Promise(done=>setTimeout(done,0));identity.abort();const before=changes;resolve(result());await transfer;
assert.equal(writes,1);assert.equal(proofs,0);assert.equal(changes,before);
assert.equal(controller.getState().operations.length,0);assert.equal(controller.getState().fallbackOperations.length,0);controller.dispose();
let save;const stored=new Promise(done=>save=done);
const changed=createRuntimeInputController({sessionId:'s',journal:{...journal,saveOperation:()=>stored},newToken:()=> 'transfer-token',
 service:{queueRuntimeInputFallback(){writes++;}}});
await changed.mount(capability,queueCapability);const pending=changed.queueFallback('original-token');
changed.updateAuthority(capability,{...queueCapability,available:false});save({ok:true});await pending;
assert.equal(writes,1,'authority lost during persistence must fence dispatch');changed.dispose();
""")


def test_runtime_reader_cannot_race_frozen_write_or_invalidate_identical_authority():
    node(COMMON + r"""
import {createRuntimeInputController} from './frontend/assets/views/agent-chat/runtime-input.js';
let resolveSave,lookups=0,writes=0;
const held=new Promise(done=>resolveSave=done);
const controller=createRuntimeInputController({sessionId:'s',newToken:()=> 'new-steer',
 journal:{async read(){return {operations:[]};},saveOperation:()=>held,async noteReceipt(){return {ok:true};},dispose(){}},
 service:{async steer(){writes++;return receipt({state:'accepted',reason_code:'native_ack'});},
 async lookupRuntimeInput(){lookups++;return receipt({state:'accepted',reason_code:'native_ack'});}}});
await controller.mount(capability,queueCapability);const writing=controller.steer('new input');
controller.updateAuthority({...capability},{...queueCapability});await controller.refresh();
assert.equal(lookups,0,'reader must not recover a request while its first dispatch is being persisted');
resolveSave({ok:true});await writing;assert.equal(writes,1,'identical reader authority does not invalidate a click');controller.dispose();
let save;const frozen=new Promise(done=>save=done);
const fallbackController=createRuntimeInputController({sessionId:'s',newToken:()=> 'transfer-token',
 journal:{async read(){return {operations:[original]};},saveOperation:()=>frozen,async noteFallbackReceipt(){return {ok:true};},dispose(){}},
 service:{async queueRuntimeInputFallback(){writes++;return result();},async lookupRuntimeInputQueueFallback(){lookups++;return result();}}});
await fallbackController.mount(capability,queueCapability);const transfer=fallbackController.queueFallback('original-token');
fallbackController.updateAuthority(unavailable,{...queueCapability});await fallbackController.refresh();
assert.equal(lookups,0);save({ok:true});await transfer;
assert.equal(writes,2,'current runtime generation is irrelevant to the original rejected handoff');fallbackController.dispose();
""")


def test_native_control_fallback_browser():
    if not os.environ.get('FLEET_PLAYWRIGHT_MODULE'):
        pytest.skip('Set FLEET_PLAYWRIGHT_MODULE for native fallback browser acceptance')
    handler = partial(SimpleHTTPRequestHandler, directory=str(ROOT / 'frontend'))
    server = ThreadingHTTPServer(('127.0.0.1', 0), handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        result = subprocess.run(['node', str(ROOT / 'tests/fixtures/frontend/native_control_fallback_browser.cjs'),
                                 f'http://127.0.0.1:{server.server_port}'], check=False, cwd=ROOT,
                                text=True, capture_output=True, timeout=150)
        assert result.returncode == 0, result.stdout + result.stderr
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)
