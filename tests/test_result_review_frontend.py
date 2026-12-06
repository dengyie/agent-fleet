"""Immutable result review uses trusted coordinates and original operations."""
from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def node(script):
    result = subprocess.run(['node', '--input-type=module'], check=False, cwd=ROOT,
                            text=True, input=script, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr


COMMON = r"""
import assert from 'node:assert/strict';
const digest='a'.repeat(64),hunkDigest='b'.repeat(64),fileKey='rf_'+'c'.repeat(32),commentId='rc_'+'d'.repeat(32);
const projection=()=>({result_digest:digest,read_only_reason:null,request_id:'trace',files:[{file_key:fileKey,path:'src/a.js',old_path:'src/a.js',status:'modified',
 commentable:true,reason_code:null,hunks:[{hunk_digest:hunkDigest,old_start:1,old_count:2,new_start:1,new_count:2,commentable:true,reason_code:null,
 lines:[{side:'old',number:1,text:'keep',no_newline:false},{side:'new',number:1,text:'keep',no_newline:false},
 {side:'old',number:2,text:'before',no_newline:true},{side:'new',number:2,text:'<img src=x onerror=alert(1)>',no_newline:true}]}]}]});
const comment=(changes={})=>({comment_id:commentId,owner_id:'account-a',session_id:'s',command_id:'cmd',result_digest:digest,file_key:fileKey,hunk_digest:hunkDigest,
 side:'new',start_line:2,end_line:2,quoted_text_digest:'e'.repeat(64),quoted_text:'<img src=x onerror=alert(1)>',body:'修复这里',revision:'1',state:'draft',
 delivery_item_id:null,created_s:1796200000,updated_s:1796200000,reason_code:'',...changes});
const createBody={client_token:'original-create',result_digest:digest,file_key:fileKey,hunk_digest:hunkDigest,side:'new',start_line:2,end_line:2,body:'修复这里'};
"""


def test_review_projection_strictly_binds_trusted_side_coordinates_and_limits():
    node(COMMON + r"""
import {parseResultReviewFiles,selectReviewLines} from './frontend/assets/api/result-review-contracts.js';
const parsed=parseResultReviewFiles(projection());assert.ok(Object.isFrozen(parsed.files[0].hunks[0].lines[0]));
const selection=selectReviewLines(parsed,{file_key:fileKey,hunk_digest:hunkDigest,side:'new',start_line:2,end_line:2});
assert.equal(selection.quote,'<img src=x onerror=alert(1)>');assert.equal(selection.result_digest,digest);
assert.throws(()=>parseResultReviewFiles({...projection(),schema_version:1}));
const bad=projection();bad.files[0].hunks[0].lines[3].number=3;assert.throws(()=>parseResultReviewFiles(bad));
for(const value of [{side:'foreign'}, {start_line:1,end_line:51},{hunk_digest:'f'.repeat(64)},{file_key:'../live.txt'}])
 assert.throws(()=>selectReviewLines(parsed,{file_key:fileKey,hunk_digest:hunkDigest,side:'new',start_line:2,end_line:2,...value}));
const readonly=projection();readonly.files[0].commentable=false;readonly.files[0].reason_code='binary';
assert.throws(()=>selectReviewLines(parseResultReviewFiles(readonly),{file_key:fileKey,hunk_digest:hunkDigest,side:'new',start_line:2,end_line:2}));
""")


def test_review_comment_and_lookup_are_exact_scoped_and_metadata_only():
    node(COMMON + r"""
import {parseReviewComment,parseReviewCommentLookup} from './frontend/assets/api/result-review-contracts.js';
const parsed=parseReviewComment(comment(),{session_id:'s',command_id:'cmd',result_digest:digest,owner_id:'account-a'});
assert.ok(Object.isFrozen(parsed));assert.equal(parsed.body,'修复这里');
for(const value of [comment({session_id:'foreign'}),comment({owner_id:'other'}),comment({body:null}),comment({revision:'01'}),comment({native_thread_id:'hidden'})])
 assert.throws(()=>parseReviewComment(value,{session_id:'s',command_id:'cmd',owner_id:'account-a'}));
assert.equal(parseReviewComment(comment({state:'body_unavailable',body:null,quoted_text:null,reason_code:'review_body_expired'})).body,null);
const lookup={operation:{kind:'create',comment_id:commentId,revision:'1',created_s:1796200000},replayed:true,request_id:'trace'};
assert.equal(parseReviewCommentLookup(lookup,{kind:'create'}).operation.comment_id,commentId);
assert.throws(()=>parseReviewCommentLookup({...lookup,operation:{...lookup.operation,body:'private'}}));
assert.throws(()=>parseReviewCommentLookup({...lookup,replayed:false}));
assert.throws(()=>parseReviewCommentLookup(lookup,{kind:'edit'}));
""")


def test_review_client_exact_routes_and_body_before_any_request():
    node(COMMON + r"""
globalThis.window={location:{href:'https://fleet.test/',origin:'https://fleet.test'},sessionStorage:{getItem(){return '';}}};
const api=await import('./frontend/assets/api/client.js');const calls=[];
globalThis.fetch=async(url,options)=>{calls.push({url,...options,body:options.body?JSON.parse(options.body):undefined});
 const value=url.endsWith('/files')?projection():url.endsWith('/lookup')?{operation:{kind:'create',comment_id:commentId,revision:'1',created_s:1796200000},replayed:true,request_id:'trace'}
 :options.method==='POST'?{comment:comment(url.endsWith('/'+commentId)?{body:JSON.parse(options.body).body,revision:'2'}:{}),replayed:false,request_id:'trace'}:{comments:[comment()],has_more:false,request_id:'trace'};
 return new Response(JSON.stringify(value),{status:200});};
await api.getResultReviewFiles('s','cmd');await api.getResultReviewComments('s','cmd');await api.createResultReviewComment('s','cmd',createBody);
await api.editResultReviewComment('s','cmd',commentId,{client_token:'original-edit',expected_revision:'1',body:'新版本'});
await api.lookupResultReviewOperation('s','cmd',{client_token:'original-create'});
assert.deepEqual(calls.map(value=>value.url),['/api/sessions/s/results/cmd/files','/api/sessions/s/results/cmd/comments','/api/sessions/s/results/cmd/comments',
 '/api/sessions/s/results/cmd/comments/'+commentId,'/api/sessions/s/results/cmd/comments/operations/lookup']);
assert.ok(calls.every(value=>value.cache==='no-store'));assert.deepEqual(calls[2].body,createBody);
await assert.rejects(api.createResultReviewComment('s','cmd',{...createBody,quote:'untrusted'}));
await assert.rejects(api.editResultReviewComment('s','cmd',commentId,{client_token:'edit',expected_revision:'01',body:'x'}));assert.equal(calls.length,5);
""")


def test_review_journal_freezes_original_payload_and_blocks_parallel_mutations():
    node(COMMON + r"""
import {createResultReviewJournal} from './frontend/assets/views/agent-chat/result-review-journal.js';
const journal=createResultReviewJournal({apiOrigin:'/api',accountId:'account-a',sessionId:'s',commandId:'cmd',resultDigest:digest,indexedDB:null,storage:null});
const op={kind:'create',body:createBody,createdAt:1};
await journal.setDraft({body:'未提交正文',selection:{file_key:fileKey,hunk_digest:hunkDigest,side:'new',start_line:2,end_line:2}});
assert.equal((await journal.reserve(op)).ok,true);
assert.equal((await journal.reserve({...op,body:{...createBody,body:'changed'}})).ok,false);
assert.equal((await journal.reserve({...op,body:{...createBody,client_token:'new-token'}})).ok,false);
assert.equal((await journal.read()).operation.body.body,'修复这里');
await journal.resolve(createBody.client_token,{operation:{kind:'create',comment_id:commentId,revision:'1',created_s:1796200000},replayed:true,request_id:'trace'});
assert.equal((await journal.read()).operation.status,'resolved');
assert.equal((await journal.reserve({...op,body:{...createBody,client_token:'next-token'}})).ok,true);
journal.dispose();assert.equal((await journal.read()).draft.body,'');
""")


def test_review_controller_journals_before_post_and_recovers_by_original_token_only():
    node(COMMON + r"""
import {createResultReviewController} from './frontend/assets/views/agent-chat/result-review.js';
import {createResultReviewJournal} from './frontend/assets/views/agent-chat/result-review-journal.js';
const base=createResultReviewJournal({apiOrigin:'/api',accountId:'account-a',sessionId:'s',commandId:'cmd',resultDigest:digest,indexedDB:null,storage:null});
const order=[],lookups=[],writes=[];let accepted=false,saved=false;
const service={readResultReviewComments:async()=>({comments:accepted?[comment()]:[],has_more:false,request_id:'trace'}),
 createResultReviewComment:async(_s,_c,body)=>{assert.ok(saved,'POST before freeze');order.push('post');writes.push(body);throw {kind:'timeout'};},
 lookupResultReviewOperation:async(_s,_c,body)=>{lookups.push(body);if(!accepted)throw {status:404};return {operation:{kind:'create',comment_id:commentId,revision:'1',created_s:1796200000},replayed:true,request_id:'trace'};}};
const journal={...base,reserve:async(op)=>{order.push('journal');const result=await base.reserve(op);saved=true;return result;}};
const controller=createResultReviewController({sessionId:'s',commandId:'cmd',accountId:'account-a',review:parse(),service,journal,newToken:()=> 'original-create'});
function parse(){return projection();}
await controller.mount();controller.select({file_key:fileKey,hunk_digest:hunkDigest,side:'new',start_line:2,end_line:2});await controller.setDraft('修复这里');await controller.save();
assert.deepEqual(order,['journal','post']);assert.equal(writes.length,1);assert.deepEqual(lookups,[{client_token:'original-create'}]);
assert.equal(controller.snapshot().operation.status,'not_found');await controller.refresh();assert.equal(writes.length,1);
accepted=true;await controller.refresh();assert.equal(controller.snapshot().comments[0].body,'修复这里');assert.equal(controller.snapshot().operation.status,'resolved');
assert.equal(writes.length,1);assert.equal(controller.snapshot().draft.body,'');controller.dispose();
""")


def test_review_contract_rejects_cross_delivery_proof_and_unbounded_values():
    node(COMMON + r"""
import {parseResultReviewFiles,parseReviewCommentDelivery,parseReviewCommentLookup,createReviewCommentBody,editReviewCommentBody} from './frontend/assets/api/result-review-contracts.js';
const delivery={delivery_id:'rcd_'+'f'.repeat(32),item_id:'pqi_one',comments:[{comment_id:commentId,revision:'1'}],created_s:1};
const value={delivery,queue:{item_id:'pqi_one',state:'pending',command_id:null,revision:'9223372036854775807'},replayed:false,request_id:'trace'};
assert.equal(parseReviewCommentDelivery(value,{comments:delivery.comments}).queue.revision,'9223372036854775807');
for(const bad of [{...value,queue:{...value.queue,item_id:'other'}},{...value,queue:{...value.queue,revision:'9223372036854775808'}},{...value,delivery:{...delivery,comments:[...delivery.comments,...delivery.comments]}}]) assert.throws(()=>parseReviewCommentDelivery(bad));
assert.throws(()=>parseReviewCommentDelivery(value,{comments:[{comment_id:commentId,revision:'2'}]}));
assert.throws(()=>parseReviewCommentLookup({operation:{kind:'create',comment_id:commentId,revision:'1',created_s:1},queue:value.queue,replayed:true,request_id:'trace'}));
for(const body of ['','   ','x\rhidden','bad\u0080','\uD800','x'.repeat(2001)])assert.throws(()=>createReviewCommentBody({...createBody,body}));
assert.equal(createReviewCommentBody({...createBody,body:'中文\n\t🌿'}).body,'中文\n\t🌿');
const large=projection();large.files[0].hunks[0].lines[3].text='x'.repeat(10000);assert.equal(parseResultReviewFiles(large).files.length,1);
const duplicate=projection();duplicate.files.push(duplicate.files[0]);assert.throws(()=>parseResultReviewFiles(duplicate));
const actor=comment({owner_id:'维护者@example.test'});const {parseReviewComment}=await import('./frontend/assets/api/result-review-contracts.js');assert.equal(parseReviewComment(actor).owner_id,actor.owner_id);
""")


def test_review_lookup_metadata_cannot_falsely_clear_edited_or_foreign_draft():
    node(COMMON + r"""
import {createResultReviewController} from './frontend/assets/views/agent-chat/result-review.js';
import {createResultReviewJournal} from './frontend/assets/views/agent-chat/result-review-journal.js';
const journal=createResultReviewJournal({apiOrigin:'/api',accountId:'account-a',sessionId:'s',commandId:'cmd',resultDigest:digest,indexedDB:null,storage:null});
const op={kind:'create',body:createBody,createdAt:1};await journal.setDraft({body:'修复这里',selection:{result_digest:digest,file_key:fileKey,hunk_digest:hunkDigest,side:'new',start_line:2,end_line:2}});await journal.reserve(op);
let posts=0;const service={async lookupResultReviewOperation(){return {operation:{kind:'create',comment_id:commentId,revision:'1',created_s:1},replayed:true,request_id:'trace'};},async readResultReviewComments(){return {comments:[comment({body:'other'})],has_more:false,request_id:'trace'};},async createResultReviewComment(){posts++;}};
const controller=createResultReviewController({sessionId:'s',commandId:'cmd',accountId:'account-a',review:projection(),journal,service});await controller.mount();
assert.equal(posts,0);assert.equal(controller.snapshot().draft.body,'修复这里');assert.match(controller.snapshot().lookupError,/元数据/);controller.dispose();
""")


def test_review_identity_revocation_fences_late_receipts_and_clears_sensitive_state():
    node(COMMON + r"""
import {createResultReviewController} from './frontend/assets/views/agent-chat/result-review.js';
import {createResultReviewJournal} from './frontend/assets/views/agent-chat/result-review-journal.js';
const identity=new AbortController();let resolve,proofs=0,lookups=0;
const held=new Promise(done=>resolve=done),base=createResultReviewJournal({apiOrigin:'/api',accountId:'account-a',sessionId:'s',commandId:'cmd',resultDigest:digest,indexedDB:null,storage:null,identitySignal:identity.signal});
const journal={...base,resolve(...args){proofs++;return base.resolve(...args);}};
const controller=createResultReviewController({sessionId:'s',commandId:'cmd',accountId:'account-a',review:projection(),journal,identitySignal:identity.signal,service:{async readResultReviewComments(){return {comments:[],has_more:false,request_id:'trace'};},createResultReviewComment(){return held;},async lookupResultReviewOperation(){lookups++;}}});
await controller.mount();controller.select({file_key:fileKey,hunk_digest:hunkDigest,side:'new',start_line:2,end_line:2});await controller.setDraft('修复这里');const writing=controller.save();
await new Promise(done=>setTimeout(done,0));identity.abort();resolve({comment:comment(),replayed:false,request_id:'trace'});await writing;
assert.equal(proofs,0);assert.equal(lookups,0);assert.equal(controller.snapshot().draft.body,'');assert.equal(controller.snapshot().comments.length,0);assert.equal(controller.snapshot().revoked,true);controller.dispose();
""")


def test_review_target_unverified_can_save_but_never_upgrades_or_delivers():
    node(COMMON + r"""
import {createResultReviewController} from './frontend/assets/views/agent-chat/result-review.js';
import {createResultReviewJournal} from './frontend/assets/views/agent-chat/result-review-journal.js';
let creates=0,deliveries=0,launches=0;const rows=[];
const service={async readResultReviewComments(){return {comments:rows,has_more:false,request_id:'trace'};},async createResultReviewComment(){creates++;rows.push(comment({reason_code:'review_target_unverified'}));return {comment:rows[0],replayed:false,request_id:'trace'};},async lookupResultReviewOperation(){return {operation:{kind:'create',comment_id:commentId,revision:'1',created_s:1},replayed:true,request_id:'trace'};},async deliverResultReviewComments(){deliveries++;},async create(){launches++;}};
const journal=createResultReviewJournal({apiOrigin:'/api',accountId:'account-a',sessionId:'s',commandId:'cmd',resultDigest:digest,indexedDB:null,storage:null});
const controller=createResultReviewController({sessionId:'s',commandId:'cmd',accountId:'account-a',review:projection(),journal,service});await controller.mount();
controller.select({file_key:fileKey,hunk_digest:hunkDigest,side:'new',start_line:2,end_line:2});await controller.setDraft('修复这里');await controller.save();
assert.equal(creates,1);assert.equal(controller.snapshot().comments[0].reason_code,'review_target_unverified');await controller.deliver([{comment_id:commentId,revision:'1'}]);assert.equal(deliveries,0);assert.equal(launches,0);controller.dispose();
""")


def test_review_delivery_requires_the_exact_frozen_comment_revision():
    node(COMMON + r"""
import {createResultReviewController} from './frontend/assets/views/agent-chat/result-review.js';
import {createResultReviewJournal} from './frontend/assets/views/agent-chat/result-review-journal.js';
const staleRows=[comment({revision:'2',body:'newer revision'})],stalePosts=[];
const staleJournal=createResultReviewJournal({apiOrigin:'/api',accountId:'account-a',sessionId:'s',commandId:'cmd',resultDigest:digest,indexedDB:null,storage:null});
const stale=createResultReviewController({sessionId:'s',commandId:'cmd',accountId:'account-a',review:projection(),journal:staleJournal,
 service:{async readResultReviewComments(){return {comments:staleRows,has_more:false,request_id:'trace'};},async deliverResultReviewComments(_s,_c,body){stalePosts.push(body);}}});
await stale.mount();assert.equal(await stale.deliver([{comment_id:commentId,revision:'1'}]),false);
assert.equal(stalePosts.length,0,'a selected old revision cannot upgrade to the latest revision');stale.dispose();

const frozenRows=[comment()],posts=[];
const queue={item_id:'pqi_one',state:'pending',command_id:null,revision:'3'};
const delivery={delivery_id:'rcd_'+'f'.repeat(32),item_id:'pqi_one',comments:[{comment_id:commentId,revision:'1'}],created_s:10};
const journal=createResultReviewJournal({apiOrigin:'/api',accountId:'account-a',sessionId:'s',commandId:'cmd',resultDigest:digest,indexedDB:null,storage:null});
const controller=createResultReviewController({sessionId:'s',commandId:'cmd',accountId:'account-a',review:projection(),journal,service:{
 async readResultReviewComments(){return {comments:frozenRows,has_more:false,request_id:'trace'};},
 async deliverResultReviewComments(_s,_c,body){posts.push(body);frozenRows[0]=comment({state:'delivered',delivery_item_id:'pqi_one'});return {delivery,queue,replayed:false,request_id:'trace'};},
 async lookupResultReviewOperation(){return {operation:{kind:'deliver',...delivery},queue,replayed:true,request_id:'trace'};}}});
await controller.mount();assert.equal(await controller.deliver([{comment_id:commentId,revision:'1'}]),true);
assert.deepEqual(posts[0].comments,[{comment_id:commentId,revision:'1'}]);
assert.equal(controller.snapshot().operation.proof.queue.item_id,'pqi_one');controller.dispose();
""")


def test_result_review_real_chrome():
    import os
    from functools import partial
    from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread
    import pytest
    if not os.environ.get('FLEET_PLAYWRIGHT_MODULE'):
        pytest.skip('Set FLEET_PLAYWRIGHT_MODULE for immutable result review browser acceptance')
    handler = partial(SimpleHTTPRequestHandler, directory=str(ROOT / 'frontend'))
    server = ThreadingHTTPServer(('127.0.0.1', 0), handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        result = subprocess.run(['node', str(ROOT / 'tests/fixtures/frontend/result_review_browser.cjs'),
                                 f'http://127.0.0.1:{server.server_port}'], check=False, cwd=ROOT,
                                text=True, capture_output=True, timeout=150)
        assert result.returncode == 0, result.stdout + result.stderr
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


def test_review_concrete_cas_rejection_preserves_input_and_requires_explicit_completion():
    node(COMMON + r"""
import {createResultReviewController} from './frontend/assets/views/agent-chat/result-review.js';
import {createResultReviewJournal} from './frontend/assets/views/agent-chat/result-review-journal.js';
let writes=0,lookups=0;const journal=createResultReviewJournal({apiOrigin:'/api',accountId:'account-a',sessionId:'s',commandId:'cmd',resultDigest:digest,indexedDB:null,storage:null});
const controller=createResultReviewController({sessionId:'s',commandId:'cmd',accountId:'account-a',review:projection(),journal,service:{async readResultReviewComments(){return {comments:[comment()],has_more:false,request_id:'trace'};},async editResultReviewComment(){writes++;throw {status:409,code:'review_changed'};},async lookupResultReviewOperation(){lookups++;throw {status:404};}}});
await controller.mount();controller.beginEdit(commentId);await controller.setDraft('保留此修改');await controller.save();assert.equal(writes,1);assert.equal(lookups,0);
assert.equal(controller.snapshot().operation.status,'rejected');assert.equal(controller.snapshot().draft.body,'保留此修改');await controller.save();assert.equal(writes,1);
await controller.finishRejected();assert.equal(controller.snapshot().operation.acknowledged,true);assert.equal(controller.snapshot().draft.body,'保留此修改');assert.equal(writes,1);controller.dispose();
""")


def test_review_forbidden_response_revokes_durable_account_and_fences_late_write():
    node(COMMON + r"""
import {createResultReviewController} from './frontend/assets/views/agent-chat/result-review.js';
import {createResultReviewJournal} from './frontend/assets/views/agent-chat/result-review-journal.js';
let clears=0,lookups=0;const base=createResultReviewJournal({apiOrigin:'/api',accountId:'account-a',sessionId:'s',commandId:'cmd',resultDigest:digest,indexedDB:null,storage:null});
const journal={...base,clearAccount(){clears++;return base.clearAccount();}};
const controller=createResultReviewController({sessionId:'s',commandId:'cmd',accountId:'account-a',review:projection(),journal,service:{async readResultReviewComments(){return {comments:[],has_more:false,request_id:'trace'};},async createResultReviewComment(){throw {status:403};},async lookupResultReviewOperation(){lookups++;}}});
await controller.mount();controller.select({file_key:fileKey,hunk_digest:hunkDigest,side:'new',start_line:2,end_line:2});await controller.setDraft('private');await controller.save();
assert.equal(clears,1);assert.equal(lookups,0);assert.equal(controller.snapshot().review,null);assert.equal(controller.snapshot().operation,null);assert.equal((await base.read()).draft.body,'');controller.dispose();
""")
