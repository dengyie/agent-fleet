"""W5 pure browser contracts and adapter evidence, without a live Muse account."""
import json
import re
import subprocess
from pathlib import Path

from hub.domain.workbench_muse import operation_digest

ROOT = Path(__file__).resolve().parents[1]
REF = 'wb1_' + 'M' * 64


def node(source):
    result = subprocess.run(['node', '--input-type=module'], input=source,
        cwd=ROOT, text=True, capture_output=True, timeout=30, check=False)
    assert result.returncode == 0, result.stdout + result.stderr


PRELUDE = r"""
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import * as c from './frontend/assets/api/workbench-muse-contracts.js';
const token='wb1_'+'M'.repeat(64), ref={kind:'muse',id:token};
const other={kind:'muse',id:'wb1_'+'N'.repeat(64)};
const sha=s=>createHash('sha256').update(s).digest('hex');
const status={source_status:'partial',warning_codes:['upstream_pagination_unverified']};
const cap={read:true,message:true,control:true};
const summary={ref,display_name:'Muse',project_ref:null,agent_family:'muse',node_ref:null,
 node_display_name:null,activity_at:'2026-12-02T00:00:00Z',activity_state:'unknown',capabilities:cap,
 waiting_reason:null,deep_link:'/workbench?kind=muse&ref='+token,source_status:'partial'};
const event={event_ref:'wbr_'+'a'.repeat(64),sequence:'1',role:'assistant',text:'public text',status:'unknown',cards:[]};
const history={schema_version:1,ref,events:[event],older_cursor:null,...status};
const approval={approval_ref:token,summary_code:'muse_permission_request',message_revision:'0',allowed_decisions:['allow_once','deny']};
const approvals={schema_version:1,ref,items:[approval],...status};
const open={schema_version:1,ref,capabilities:cap};
const clone=v=>JSON.parse(JSON.stringify(v));
"""


def test_muse_versioned_dtos_are_exact_deep_frozen_and_typed():
    node(PRELUDE + r"""
assert.deepEqual(c.parseMuseCapabilities({schema_version:1,enabled:true}),{schema_version:1,enabled:true});
assert.deepEqual(c.parseMuseRef(ref),ref);
const accounts=c.parseMuseAccounts({schema_version:1,accounts:[{account_ref:token,label:'My Muse'}],...status});
assert.ok(Object.isFrozen(accounts.accounts[0]));
const page=c.parseMuseCatalog({schema_version:1,items:[summary],next_cursor:null,refreshed_at:null,...status});
assert.ok(Object.isFrozen(page.items[0].capabilities));assert.deepEqual(page.items[0],summary);
assert.deepEqual(c.parseMuseOpen(open),open);
const events=c.parseMuseHistory(history);assert.ok(Object.isFrozen(events.events[0]));assert.deepEqual(events,history);
assert.deepEqual(c.parseMuseApprovals(approvals),approvals);
for(const [parse,value] of [[c.parseMuseCapabilities,{schema_version:1,enabled:true}],
 [c.parseMuseAccounts,{schema_version:1,accounts:[],...status}],
 [c.parseMuseCatalog,{schema_version:1,items:[],next_cursor:null,refreshed_at:null,...status}],
 [c.parseMuseOpen,open],[c.parseMuseHistory,history],[c.parseMuseApprovals,approvals]]) {
 assert.throws(()=>parse({...value,schema_version:2}));assert.throws(()=>parse({...value,schema_version:true}));
 assert.throws(()=>parse({...value,raw_payload:{secret:'never public'}}));
 for(const key of Object.keys(value)){const broken={...value};delete broken[key];assert.throws(()=>parse(broken),key);}
}
for(const bad of [{...ref,kind:'native'},{...ref,id:'raw_session_id'},{...ref,account_id:'private'},{kind:'muse'},null])
 assert.throws(()=>c.parseMuseRef(bad));
""")


def test_muse_catalog_rejects_hidden_ids_wrong_links_and_unbounded_inventory():
    node(PRELUDE + r"""
const envelope={schema_version:1,items:[summary],next_cursor:null,refreshed_at:null,...status};
for(const patch of [{sourceId:'secret'},{account_id:'secret'},{connection_revision:'1'},
 {project_ref:'private'},{node_ref:'private'},{agent_family:'native'},
 {deep_link:'/muse?session=private'},{capabilities:{...cap,auto_approve:true}},
 {capabilities:{read:1,message:false,control:false}},{activity_state:'finished'},
 {activity_at:'2026-13-44T00:00:00Z'},{display_name:'x'.repeat(121)},
 {display_name:'\ud800'},{display_name:'bad\u007f'},{ref:other,deep_link:summary.deep_link}])
 assert.throws(()=>c.parseMuseCatalog({...envelope,items:[{...summary,...patch}]}));
assert.throws(()=>c.parseMuseCatalog({...envelope,items:[summary,summary]}));
assert.throws(()=>c.parseMuseCatalog({...envelope,items:Array(51).fill(summary)}));
assert.throws(()=>c.parseMuseCatalog({...envelope,next_cursor:'wb1_'+'x'.repeat(2045)}));
assert.throws(()=>c.parseMuseCatalog({...envelope,warning_codes:['private-upstream-error']}));
assert.throws(()=>c.parseMuseCatalog({...envelope,warning_codes:Array(11).fill('upstream_pagination_unverified')}));
assert.throws(()=>c.parseMuseCatalog({...envelope,source_status:'ok'}));
assert.throws(()=>c.parseMuseAccounts({schema_version:1,accounts:[{account_ref:token,label:'a',account_id:'secret'}],...status}));
assert.throws(()=>c.parseMuseAccounts({schema_version:1,accounts:Array(101).fill({account_ref:token,label:'a'}),...status}));
""")


def test_muse_history_enforces_event_card_and_page_budgets_without_raw_fallthrough():
    node(PRELUDE + r"""
for(const patch of [{raw:{secret:'hidden'}},{sequence:'01'},{sequence:'9007199254740992'},
 {event_ref:'upstream_id'},{role:'tool'},{status:'accepted'},{text:'\ud800'},
 {text:'\u0000'},{text:'x'.repeat(16385)},{cards:Array(9).fill({})}])
 assert.throws(()=>c.parseMuseHistory({...history,events:[{...event,...patch}]}));
const card={type:'browser_activity',title:'Read page',site_host:'docs.example.test',status:'completed',step_count:1};
assert.deepEqual(c.parseMuseHistory({...history,events:[{...event,cards:[card]}]}).events[0].cards,[card]);
for(const patch of [{type:'image'},{screenshot:'/private/path'},{site_host:'https://example.test/secret'},
 {site_host:'127.0.0.1:8090'},{site_host:'user:pass@example.test'},
 {title:'x'.repeat(161)},{step_count:true},{step_count:-1},{step_count:100001},{status:'confirmed'}])
 assert.throws(()=>c.parseMuseHistory({...history,events:[{...event,cards:[{...card,...patch}]}]}));
assert.throws(()=>c.parseMuseHistory({...history,events:[event,event]}));
assert.throws(()=>c.parseMuseHistory({...history,events:Array.from({length:61},(_,i)=>({...event,event_ref:'wbr_'+i.toString(16).padStart(64,'a'),sequence:String(i)}))}));
assert.throws(()=>c.parseMuseHistory({...history,events:Array.from({length:60},(_,i)=>({...event,event_ref:'wbr_'+i.toString(16).padStart(64,'a'),sequence:String(i),text:'x'.repeat(15000)}))}));
assert.throws(()=>c.parseMuseHistory({...history,older_cursor:'raw-sequence'}));
assert.throws(()=>c.parseMuseApprovals({...approvals,items:[{...approval,session_id:'secret'}]}));
for(const patch of [{message_revision:'-1'},{message_revision:1},{allowed_decisions:['allow_always']},
 {allowed_decisions:['deny','allow_once']},{summary_code:'dynamic upstream body'}])
 assert.throws(()=>c.parseMuseApprovals({...approvals,items:[{...approval,...patch}]}));
""")


def test_muse_operation_proofs_match_python_utf8_sorted_canonical_json():
    vectors = []
    for text in ['  继续🌲\n', '原文\t  é\u2028\u2029', 'a"\\b\r\n']:
        vectors.append({'protocol': 'muse_send_v1', 'request_id': 'req.~_-1',
            'payload': {'text': text}, 'digest': operation_digest(REF, 'muse_send_v1', 'req.~_-1', {'text': text})})
    for protocol, payload in [('muse_cancel_v1', {}), ('muse_decision_v1', {'decision': 'deny', 'approval_ref': REF})]:
        vectors.append({'protocol': protocol, 'request_id': 'req_2', 'payload': payload,
            'digest': operation_digest(REF, protocol, 'req_2', payload)})
    node(PRELUDE + 'const vectors=' + json.dumps(vectors, ensure_ascii=True) + ';\n' + r"""
for(const row of vectors){
 assert.equal(await c.museOperationDigest(ref,row.protocol,row.request_id,row.payload),row.digest);
 assert.notEqual(await c.museOperationDigest(other,row.protocol,row.request_id,row.payload),row.digest);
}
assert.notEqual(await c.museOperationDigest(ref,'muse_send_v1','req.~_-1',{text:'继续🌲'}),vectors[0].digest);
for(const bad of [{text:'\ud800'},{text:'x'.repeat(32769)},{text:'x',sourceId:'private'},{text:'   '},{text:'\u007f'}])
 await assert.rejects(c.museOperationDigest(ref,'muse_send_v1','req',bad));
for(const request of [' leading','../a','a/b','x'.repeat(129),''])
 await assert.rejects(c.museOperationDigest(ref,'muse_cancel_v1',request,{}));
""")


ADAPTER = PRELUDE + r"""
import {createWorkbenchMuseSource} from './frontend/assets/views/workbench/muse-pane.js';
function receipt(protocol,body,proof,{recovery=false,state='confirmed'}={}) {
 return {schema_version:1,ref:token,protocol,token_digest:sha(body.request_id),state,
 proof:{algorithm:'sha256-workbench-muse-operation-v1',digest:proof},...(recovery?{recovery_state:state==='confirmed'?'confirmed':state==='rejected'?'rejected':'unknown'}:{})};
}
const request={protocol:'muse_send_v1',ref,payload:{request_id:'req1',text:'  原文🌲\n'}};
"""


def test_muse_adapter_is_explicit_one_page_and_has_no_own_scheduler():
    node(ADAPTER + r"""
let calls=[];
globalThis.setInterval=()=>assert.fail('adapter must not poll');
const api={async openWorkbenchMuseSession(value,options){calls.push(['open',value,options]);return open;},
 async readWorkbenchMuseHistory(value,options){calls.push(['history',value,options]);return history;},
 async getWorkbenchMuseApprovals(value,options){calls.push(['approvals',value,options]);return approvals;}};
const source=createWorkbenchMuseSource({api,ref});
assert.equal(source.supports('muse_send_v1'),false);assert.equal(source.supports('made_up'),false);
assert.deepEqual(await source.open(),open);assert.equal(calls.length,1);
assert.deepEqual(await source.read({cursor:null}),history);assert.equal(calls.length,2);
assert.deepEqual(await source.approvals(),approvals);assert.equal(calls.length,3);
assert.ok(calls.every(row=>JSON.stringify(row[1])===JSON.stringify(ref)));
assert.deepEqual(Object.keys(calls[1][2]).sort(),['cursor','signal']);
source.dispose();source.dispose();assert.equal(calls.length,3,'close never cancels');
await assert.rejects(source.read());assert.equal(calls.length,3);
""")


def test_muse_adapter_freezes_original_body_and_binds_post_and_get_proofs():
    node(ADAPTER + r"""
let posts=[],gets=[],mode='good',proof;
const api={async openWorkbenchMuseSession(){return open;},
 async sendWorkbenchMuseMessage(value,body,options){posts.push({value,body,options});
  proof=await c.museOperationDigest(ref,'muse_send_v1',body.request_id,{text:body.text});
  const result=receipt('muse_send_v1',body,proof);
  if(mode==='wrong')result.proof.digest='b'.repeat(64);return result;},
 async getWorkbenchMuseReceipt(value,q){gets.push({value,q});
  return receipt(q.protocol,{request_id:'req1'},proof,{recovery:true});}};
const source=createWorkbenchMuseSource({api,ref});await source.open();
assert.equal(source.supports('muse_send_v1'),true);
const sent=source.send(request);request.payload.text='changed after invocation';
const result=await sent;assert.equal(result.accepted,true);assert.equal(result.state,'confirmed');
assert.equal(posts[0].body.text,'  原文🌲\n');assert.ok(Object.isFrozen(posts[0].body));
const op={protocol:'muse_send_v1',ref,payload:{request_id:'req1',text:'  原文🌲\n'},token:'req1',operationId:'muse_send_v1:req1'};
const recovered=await source.lookup(op);assert.equal(recovered.state,'confirmed');
assert.equal(recovered.operationId,op.operationId);assert.deepEqual(recovered.ref,ref);assert.deepEqual(recovered.payload,op.payload);
assert.ok(Object.isFrozen(recovered.payload));assert.equal(posts.length,1);assert.equal(gets.length,1);
assert.deepEqual(Object.keys(gets[0].q).sort(),['payloadDigest','protocol','signal','tokenDigest']);
assert.equal(gets[0].q.payloadDigest,proof);assert.equal(gets[0].q.tokenDigest,sha('req1'));
await assert.rejects(source.lookup({...op,token:'other'}));await assert.rejects(source.lookup({...op,ref:other}));
await assert.rejects(source.lookup({...op,operationId:'muse_send_v1:other'}));assert.equal(gets.length,1);
mode='wrong';await assert.rejects(source.send({...op,payload:{request_id:'req2',text:'new'}}));assert.equal(posts.length,2);
source.dispose();
""")


def test_muse_receipt_strict_identity_and_recovery_state_validation():
    node(ADAPTER + r"""
const proof=await c.museOperationDigest(ref,'muse_send_v1','req1',{text:request.payload.text});
const good=receipt('muse_send_v1',request.payload,proof,{recovery:true});
assert.deepEqual(c.parseMuseReceipt(good),good);
for(const patch of [{ref},{protocol:'native_message'},{token_digest:'x'},
 {proof:{algorithm:'sha256-utf8-text-v1',digest:proof}},{proof:{algorithm:'sha256-workbench-muse-operation-v1',digest:'x'}},
 {recovery_state:'accepted'},{state:'dispatching',recovery_state:'confirmed'},
 {state:'retryable',recovery_state:'confirmed'},{state:'confirmed',recovery_state:'unknown'},
 {source_request_id:'private'},{result:{secret:'private'}}]) assert.throws(()=>c.parseMuseReceipt({...good,...patch}));
let reply=good;
const source=createWorkbenchMuseSource({api:{getWorkbenchMuseReceipt:async()=>reply},ref});
const input={...request,token:'req1',operationId:'muse_send_v1:req1'};
for(const patch of [{ref:other.id},{protocol:'muse_cancel_v1'},{token_digest:sha('other')},
 {proof:{...good.proof,digest:'a'.repeat(64)}}]){reply={...good,...patch};await assert.rejects(source.lookup(input));}
for(const state of ['unknown','dispatching','retryable']){
 reply=receipt('muse_send_v1',request.payload,proof,{recovery:true,state});
 assert.equal((await source.lookup(input)).state,'unknown');
}
reply=receipt('muse_send_v1',request.payload,proof,{recovery:true,state:'rejected'});
assert.equal((await source.lookup(input)).state,'rejected');source.dispose();
""")


def test_muse_identity_abort_during_hash_or_response_drops_late_results():
    node(ADAPTER + r"""
const identity=new AbortController();let resolveDigests=[],posts=0;
const real=globalThis.crypto;
Object.defineProperty(globalThis,'crypto',{configurable:true,value:{subtle:{digest:()=>new Promise(resolve=>{resolveDigests.push(resolve);})}}});
const source=createWorkbenchMuseSource({api:{openWorkbenchMuseSession:async()=>open,
 sendWorkbenchMuseMessage:async()=>{posts++;assert.fail('identity aborted before POST');}},ref,identitySignal:identity.signal});
await source.open();const pending=source.send(request);identity.abort();resolveDigests.forEach(resolve=>resolve(new Uint8Array(32).buffer));
await assert.rejects(pending,error=>error.name==='AbortError');assert.equal(posts,0);source.dispose();
Object.defineProperty(globalThis,'crypto',{configurable:true,value:real});
for(const method of ['read','lookup']) {
 let resolveResponse,signal;
 const id=new AbortController();
 const api={readWorkbenchMuseHistory:async(value,options)=>{signal=options.signal;return new Promise(resolve=>resolveResponse=resolve);},
 getWorkbenchMuseReceipt:async(value,options)=>{signal=options.signal;return new Promise(resolve=>resolveResponse=resolve);}};
 const late=createWorkbenchMuseSource({api,ref,identitySignal:id.signal});
 const proof=await c.museOperationDigest(ref,'muse_send_v1','req1',{text:request.payload.text});
 const call=method==='read'?late.read():late.lookup({...request,token:'req1',operationId:'muse_send_v1:req1'});
 while(!resolveResponse)await new Promise(resolve=>setTimeout(resolve,0));id.abort();assert.equal(signal.aborted,true);
 resolveResponse(method==='read'?history:receipt('muse_send_v1',request.payload,proof,{recovery:true}));
 await assert.rejects(call,error=>error.name==='AbortError');late.dispose();
}
""")


def test_muse_unknown_and_lost_post_never_trigger_retry_or_catalog_refresh():
    node(ADAPTER + r"""
let posts=0,gets=0,stored;
const api={openWorkbenchMuseSession:async()=>open,
 sendWorkbenchMuseMessage:async(value,body)=>{posts++;stored=body;throw {status:0};},
 getWorkbenchMuseReceipt:async(value,q)=>{gets++;return receipt(q.protocol,stored,q.payloadDigest,{recovery:true});},
 refreshWorkbenchMuseCatalog:()=>assert.fail('recovery cannot refresh catalog')};
const source=createWorkbenchMuseSource({api,ref});await source.open();
await assert.rejects(source.send(request));assert.equal(posts,1);assert.equal(gets,0);
const recovered=await source.lookup({...request,token:'req1',operationId:'muse_send_v1:req1'});
assert.equal(recovered.state,'confirmed');assert.equal(posts,1);assert.equal(gets,1);
source.dispose();assert.equal(posts,1);
for(const state of ['unknown','dispatching','retryable']) {
 const partial=createWorkbenchMuseSource({api:{openWorkbenchMuseSession:async()=>open,
 sendWorkbenchMuseMessage:async(value,body)=>{posts++;return receipt('muse_send_v1',body,
  await c.museOperationDigest(ref,'muse_send_v1',body.request_id,{text:body.text}),{state});}},ref});
 await partial.open();const answer=await partial.send(request);assert.equal(answer.accepted,false);assert.equal(answer.state,state);
 partial.dispose();
}
assert.equal(posts,4);assert.equal(gets,1);
""")


def test_muse_cancel_decision_and_permission_changes_use_only_their_original_wrapper():
    node(ADAPTER + r"""
let writes=[],allowed=true;
const api={openWorkbenchMuseSession:async()=>({...open,capabilities:allowed?cap:{read:true,message:false,control:false}}),
 cancelWorkbenchMuseSession:async(value,body)=>{writes.push(['cancel',body]);return receipt('muse_cancel_v1',body,
  await c.museOperationDigest(ref,'muse_cancel_v1',body.request_id,{}));},
 decideWorkbenchMuseApproval:async(value,body)=>{writes.push(['decide',body]);return receipt('muse_decision_v1',body,
  await c.museOperationDigest(ref,'muse_decision_v1',body.request_id,{approval_ref:body.approval_ref,decision:body.decision}));}};
const source=createWorkbenchMuseSource({api,ref});await source.open();
assert.equal((await source.cancel({protocol:'muse_cancel_v1',ref,payload:{request_id:'cancel_1'}})).accepted,true);
assert.equal((await source.decide({protocol:'muse_decision_v1',ref,payload:{request_id:'decide_1',approval_ref:token,decision:'deny'}})).accepted,true);
assert.deepEqual(writes.map(row=>row[0]),['cancel','decide']);
allowed=false;await source.open();
await assert.rejects(source.cancel({protocol:'muse_cancel_v1',ref,payload:{request_id:'cancel_2'}}));
await assert.rejects(source.decide({protocol:'muse_decision_v1',ref,payload:{request_id:'decide_2',approval_ref:token,decision:'allow_once'}}));
assert.equal(writes.length,2);source.dispose();
""")


def test_muse_request_abort_and_dispose_fence_reads_and_recovery_without_cancel():
    node(ADAPTER + r"""
for(const dispose of [false,true]) {
 let release,seenSignal,cancels=0;
 const source=createWorkbenchMuseSource({api:{readWorkbenchMuseHistory:async(value,q)=>{
  seenSignal=q.signal;return new Promise(resolve=>release=resolve);},
  cancelWorkbenchMuseSession:()=>{cancels++;assert.fail('closing cannot cancel');}},ref});
 const caller=new AbortController(),pending=source.read({signal:caller.signal});
 if(dispose)source.dispose();else caller.abort();
 assert.equal(seenSignal.aborted,true);release(history);
 await assert.rejects(pending,error=>error.name==='AbortError');assert.equal(cancels,0);source.dispose();
}
const already=new AbortController();already.abort();let reads=0;
const source=createWorkbenchMuseSource({api:{readWorkbenchMuseHistory:async()=>{reads++;return history;}},ref});
await assert.rejects(source.read({signal:already.signal}),error=>error.name==='AbortError');assert.equal(reads,0);source.dispose();
""")


def test_muse_open_capability_generation_cannot_authorize_stale_pending_post():
    node(ADAPTER + r"""
let resolveOpen,opens=0,posts=0;
const api={openWorkbenchMuseSession:async()=>{opens++;if(opens===1)return new Promise(resolve=>resolveOpen=resolve);
 return {...open,capabilities:{read:true,message:false,control:false}};},
 sendWorkbenchMuseMessage:async()=>{posts++;assert.fail('stale open cannot authorize');}};
const source=createWorkbenchMuseSource({api,ref});
const first=source.open();await source.open();resolveOpen(open);
await assert.rejects(first,error=>error.name==='AbortError');await assert.rejects(source.send(request));assert.equal(posts,0);source.dispose();
const real=globalThis.crypto;let pendingDigests=[];
Object.defineProperty(globalThis,'crypto',{configurable:true,value:{subtle:{digest:()=>new Promise(resolve=>pendingDigests.push(resolve))}}});
let permitted=true;
const changed=createWorkbenchMuseSource({api:{openWorkbenchMuseSession:async()=>({...open,
 capabilities:permitted?cap:{read:true,message:false,control:false}}),sendWorkbenchMuseMessage:async()=>{posts++;}},ref});
await changed.open();const writing=changed.send(request);permitted=false;await changed.open();
pendingDigests.forEach(resolve=>resolve(new Uint8Array(32).buffer));
await assert.rejects(writing,error=>error.name==='AbortError');assert.equal(posts,0);changed.dispose();
Object.defineProperty(globalThis,'crypto',{configurable:true,value:real});
""")


def test_muse_recovery_adapters_require_real_get_wrapper_and_bind_all_protocol_payloads():
    node(ADAPTER + r"""
let reads=0;
const api={getWorkbenchMuseReceipt:async(value,q)=>{reads++;return receipt(q.protocol,
 {request_id:globalThis.expected.request_id},q.payloadDigest,{recovery:true});}};
const source=createWorkbenchMuseSource({api,ref});
for(const [protocol,payload] of [['muse_send_v1',{request_id:'send1',text:'  original🌲\n'}],
 ['muse_cancel_v1',{request_id:'cancel1'}],['muse_decision_v1',{request_id:'decide1',approval_ref:token,decision:'deny'}]]) {
 const adapter=source.receipts[protocol],input={ref,token:payload.request_id,payload,operationId:protocol+':'+payload.request_id};
 assert.equal(adapter.method,'GET');assert.equal(adapter.supports(input),true);globalThis.expected=payload;
 assert.equal((await adapter.read(input)).state,'confirmed');
 assert.equal(adapter.supports({...input,payload:{...payload,sourceId:'secret'}}),false);
 assert.equal(adapter.supports({...input,token:'wrong'}),false);
 assert.equal(adapter.supports({...input,ref:other}),false);
 assert.equal(source.supports(protocol),false,'a receipt wrapper alone does not offer writes');
}
assert.equal(reads,3);source.dispose();
assert.equal(source.receipts.muse_send_v1.supports({}),false);
const absent=createWorkbenchMuseSource({api:{},ref});
assert.equal(absent.receipts.muse_cancel_v1.supports({ref,token:'cancel1',payload:{request_id:'cancel1'},operationId:'muse_cancel_v1:cancel1'}),false);
assert.deepEqual(Object.keys(absent.receipts).sort(),['muse_cancel_v1','muse_decision_v1','muse_send_v1']);absent.dispose();
""")


def test_muse_mutation_and_get_dtos_never_accept_echo_without_valid_proof():
    node(ADAPTER + r"""
let response,posts=0;
const proof=await c.museOperationDigest(ref,'muse_send_v1','req1',{text:request.payload.text});
const good=receipt('muse_send_v1',request.payload,proof);
const api={openWorkbenchMuseSession:async()=>open,sendWorkbenchMuseMessage:async()=>{posts++;return response;}};
const source=createWorkbenchMuseSource({api,ref});await source.open();
for(const patch of [{ref:other.id},{protocol:'muse_cancel_v1'},{token_digest:sha('wrong')},
 {proof:{...good.proof,digest:'a'.repeat(64)}},{state:'accepted'},{request_id:'req1'},
 {payload:{text:request.payload.text}},{schema_version:2}]) {
 response={...good,...patch};await assert.rejects(source.send(request));
}
assert.equal(posts,8);source.dispose();
for(const [method,name,value] of [['open','openWorkbenchMuseSession',open],
 ['read','readWorkbenchMuseHistory',history],['approvals','getWorkbenchMuseApprovals',approvals]]) {
 const wrong=createWorkbenchMuseSource({api:{[name]:async()=>({...value,ref:other})},ref});
 await assert.rejects(wrong[method]());wrong.dispose();
}
""")


def test_muse_frontend_files_are_utf8_and_do_not_introduce_http_or_polling():
    for relative in ['frontend/assets/api/workbench-muse-contracts.js', 'frontend/assets/views/workbench/muse-pane.js']:
        raw = (ROOT / relative).read_bytes()
        assert not raw.startswith(b'\xef\xbb\xbf')
        source = raw.decode('utf-8')
        assert 'fetch(' not in source
        assert 'setInterval(' not in source
        assert 'setTimeout(' not in source
        assert not re.search(r'''["']/api/''', source)
        assert 'mountMuse' not in source


def test_muse_shared_ref_operation_and_reader_integration_remain_explicit():
    node(PRELUDE + r"""
import {parseWorkbenchRef,parseWorkbenchPage} from './frontend/assets/api/workbench-contracts.js';
import {parsePendingOperation} from './frontend/assets/views/workbench/pending-operations.js';
import {createWorkbenchSourceReader} from './frontend/assets/views/workbench/reader.js';
assert.deepEqual(parseWorkbenchRef(ref),ref);
assert.throws(()=>parseWorkbenchPage({items:[],next_cursor:null,source_status:'ok',partial_sources:[]},'muse'));
const op=parsePendingOperation({protocol:'muse_send_v1',ref,payload:{request_id:'req.~1',text:'  original🌲\n'},createdAt:1});
assert.equal(op.payload.text,'  original🌲\n');assert.equal(op.id,'muse_send_v1:req.~1');
let opens=0,reads=0;
const reader=createWorkbenchSourceReader({}, {kind:'muse',ref,capabilities:cap}, {museSource:{
 open:async()=>{opens++;return open;},read:async({cursor})=>{reads++;assert.equal(cursor,token);return history;}}});
const projected=await reader.read({older:true,before:token});assert.equal(reads,1);assert.equal(opens,0);
assert.equal(projected.events[0].cursor,'1');assert.equal(projected.events[0].payload.message_id,event.event_ref);
assert.equal(projected.events[0].payload.text,event.text);assert.equal(projected.state,'unknown');
await reader.read({summary:true});assert.equal(reads,1);assert.equal(opens,1);
""")


def test_muse_composer_preserves_original_bytes_and_journals_all_controls_before_dispatch():
    node(ADAPTER + r"""
import {createWorkbenchComposer} from './frontend/assets/views/workbench/composer.js';
import {createWorkbenchJournal} from './frontend/assets/views/workbench/journal.js';
import {createWorkbenchScope} from './frontend/assets/views/workbench/scope.js';
const journal=createWorkbenchJournal({scope:createWorkbenchScope({apiOrigin:'https://fleet.test/api',accountId:null,ref}),indexedDB:null,storage:null});
let posts=[],gets=0,lose=true;
const source=createWorkbenchMuseSource({api:{openWorkbenchMuseSession:async()=>open,
 sendWorkbenchMuseMessage:async(value,body)=>{posts.push(['send',body]);if(lose)throw {status:0};return receipt('muse_send_v1',body,await c.museOperationDigest(ref,'muse_send_v1',body.request_id,{text:body.text}));},
 cancelWorkbenchMuseSession:async(value,body)=>{posts.push(['cancel',body]);assert.equal((await journal.readOperations()).operations.at(-1).payload.request_id,body.request_id);return receipt('muse_cancel_v1',body,await c.museOperationDigest(ref,'muse_cancel_v1',body.request_id,{}));},
 decideWorkbenchMuseApproval:async(value,body)=>{posts.push(['decide',body]);assert.equal((await journal.readOperations()).operations.at(-1).payload.approval_ref,token);return receipt('muse_decision_v1',body,await c.museOperationDigest(ref,'muse_decision_v1',body.request_id,{approval_ref:body.approval_ref,decision:body.decision}));},
 getWorkbenchMuseReceipt:async(value,q)=>{gets++;const body=posts.find(row=>sha(row[1].request_id)===q.tokenDigest)[1];return receipt(q.protocol,body,q.payloadDigest,{recovery:true});}},ref});
await source.open();const composer=createWorkbenchComposer({ref,journal,receipts:source.receipts,send:(op,options)=>source[op.protocol==='muse_send_v1'?'send':op.protocol==='muse_cancel_v1'?'cancel':'decide'](op,options)});
await composer.mount();composer.updateAuthority({canSend:true,canControl:true});
await composer.setDraft('  original🌲\n');await composer.submit();assert.equal(posts[0][1].text,'  original🌲\n');assert.equal(gets,1);
assert.equal(composer.getState().pendingCount,0);assert.equal(composer.getState().draft,'  original🌲\n');
await composer.cancelMuse();await composer.decideMuse(token,'deny');assert.deepEqual(posts.map(row=>row[0]),['send','cancel','decide']);
assert.equal(composer.getState().draft,'  original🌲\n','controls never clear draft');
composer.suspend();await composer.resume();assert.equal(posts.length,3);assert.equal(gets,1);
composer.updateAuthority({canSend:false,canControl:false});await composer.cancelMuse();await composer.decideMuse(token,'allow_once');assert.equal(posts.length,3);
composer.dispose();source.dispose();journal.dispose();
""")


def test_muse_panes_share_four_slot_owner_and_never_apply_native_cursor_arithmetic():
    node(PRELUDE + r"""
import {createWorkbenchPaneController} from './frontend/assets/views/workbench/panes.js';
const older='wb1_'+'O'.repeat(64), refs=[ref,{kind:'platform',id:'wb1_'+'P'.repeat(64)},other,{kind:'native',id:'wb1_'+'X'.repeat(64)}];
let reads=[],nativeOpens=0,cancels=0,gate=false;
const api={openWorkbenchMuseSession:async value=>({...open,ref:value}),readWorkbenchMuseHistory:async(value,q)=>{reads.push({ref:value,cursor:q.cursor});return {...history,ref:value,older_cursor:q.cursor===null?older:null};},
 cancelWorkbenchMuseSession:async()=>{cancels++;},getWorkbenchMuseReceipt:async()=>{},sendWorkbenchMuseMessage:async()=>{},decideWorkbenchMuseApproval:async()=>{},
 openWorkbenchPane:async value=>{assert.notEqual(value.kind,'muse');nativeOpens++;return {ref:value,kind:value.kind,sourceId:'raw',deepLink:'/source'};},
 readWorkbenchPlatformPane:async()=>({title:'Platform',events:[],canSend:true,history:{hasMore:false,before:null}}),
 getSession:async id=>({session:{session_id:id,allowed_actions:[],control_capability:'unavailable'}}),getSessionEvents:async()=>({events:[],next_cursor:'0',before_cursor:'0',has_more:false}),getStatus:async()=>({features:{append_user_turn:false}})};
const owner=createWorkbenchPaneController({api,apiOrigin:'https://fleet.test/api',account:{id:null},journalOptions:{indexedDB:null,storage:null},museEnabled:()=>gate});
assert.equal((await owner.open(ref)).reason,'source_disabled');assert.equal(reads.length,0);gate=true;
for(const value of refs)assert.equal((await owner.open(value)).ok,true);
assert.equal(owner.getState().panes.length,4);assert.equal(nativeOpens,2);assert.equal((await owner.open({kind:'muse',id:'wb1_'+'Z'.repeat(64)})).reason,'pane_limit');
await owner.activate(ref);await owner.older(ref);assert.equal(reads.at(-1).cursor,older);assert.equal(owner.getState().panes[0].pageCursor,older);
await owner.setPosition(ref,{cursor:'1',offset:12,following:false});assert.equal((await owner.getState().panes[0].journal.readPosition()).position.pageCursor,older);
owner.suspend();await owner.resume();assert.equal(reads.at(-2)?.cursor===older||reads.at(-1)?.cursor===older,true,'restore uses opaque original page cursor');
await owner.close(ref);assert.equal(cancels,0);owner.dispose();
""")


def test_muse_directory_discovers_independently_and_refresh_is_only_explicit():
    node(PRELUDE + r"""
import {createWorkbenchMuseDirectory} from './frontend/assets/views/workbench/muse-directory.js';
let calls=[],release,late=false;
const page={schema_version:1,items:[summary],next_cursor:null,refreshed_at:null,...status};
const api={getWorkbenchMuseCapabilities:async()=>{calls.push('cap');return {schema_version:1,enabled:true};},
 listWorkbenchMuseAccounts:async()=>{calls.push('accounts');return {schema_version:1,accounts:[{account_ref:token,label:'Mine'}],...status};},
 listWorkbenchMuseCatalog:async q=>{calls.push(['catalog',q]);return late?new Promise(resolve=>release=resolve):page;},
 refreshWorkbenchMuseCatalog:async body=>{calls.push(['refresh',body]);return {schema_version:1,request_id_digest:sha(body.request_id),generation:1,state:'partial',catalog:page};}};
const identity=new AbortController(),directory=createWorkbenchMuseDirectory({api,identitySignal:identity.signal});
await directory.mount();assert.equal(directory.getState().enabled,true);assert.equal(directory.getState().items.length,1);
assert.deepEqual(calls.map(row=>Array.isArray(row)?row[0]:row),['cap','accounts','catalog']);
directory.suspend();await directory.resume();assert.equal(calls.filter(row=>Array.isArray(row)&&row[0]==='refresh').length,0);
await directory.refresh();assert.equal(calls.filter(row=>Array.isArray(row)&&row[0]==='refresh').length,1);
late=true;const pending=directory.reload();identity.abort();assert.equal(directory.getState().items.length,0);assert.equal(directory.getState().enabled,false);
release(page);await pending;assert.equal(directory.getState().items.length,0);directory.dispose();
const missing=createWorkbenchMuseDirectory({api:{}});await missing.mount();assert.equal(missing.getState().enabled,false);missing.dispose();
""")


def test_muse_route_is_strict_and_does_not_extend_w1_directory_kinds():
    node(PRELUDE + r"""
globalThis.window={location:new URL('https://fleet.test/')};
const {resolveRoute}=await import('./frontend/assets/shell/navigation.js');
const good='/workbench?kind=muse&ref='+token;
assert.deepEqual(resolveRoute(new URL(good,'https://fleet.test')),{page:'workbench',kind:'muse',ref:token});
for(const suffix of ['&extra=x','&kind=muse','&ref='+token,'#fragment'])assert.equal(resolveRoute(new URL(good+suffix,'https://fleet.test')).page,'invalid');
for(const path of ['/workbench?kind=muse','/workbench?ref='+token+'&kind=muse','/workbench?kind=%6duse&ref='+token])assert.equal(resolveRoute(new URL(path,'https://fleet.test')).page,'invalid');
""")


def test_muse_real_chrome_mixed_layout_lost_post_and_identity(tmp_path):
    import os
    from functools import partial
    from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    import pytest
    if not os.environ.get('FLEET_PLAYWRIGHT_MODULE'):
        pytest.skip('Set FLEET_PLAYWRIGHT_MODULE for installed Chrome Muse acceptance')
    class Handler(SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass
        def do_GET(self):
            if self.path == '/__workbench_muse__':
                content = b'<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><link rel="stylesheet" href="/frontend/assets/styles/app.css"><title>Muse Workbench acceptance</title></head><body></body></html>'
                self.send_response(200)
                self.send_header('Content-Type', 'text/html; charset=utf-8')
                self.send_header('Content-Length', str(len(content)))
                self.end_headers()
                self.wfile.write(content)
            else:
                super().do_GET()
    server = ThreadingHTTPServer(('127.0.0.1', 0), partial(Handler, directory=str(ROOT)))
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        evidence = os.environ.get('FLEET_WORKBENCH_MUSE_EVIDENCE', str(tmp_path))
        result = subprocess.run(['node', str(ROOT / 'tests/fixtures/frontend/workbench_muse_browser.cjs'),
            f'http://127.0.0.1:{server.server_port}'], cwd=ROOT,
            env=dict(os.environ, FLEET_WORKBENCH_MUSE_EVIDENCE=evidence), capture_output=True,
            text=True, timeout=180, check=False)
        assert result.returncode == 0, result.stdout + result.stderr
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
