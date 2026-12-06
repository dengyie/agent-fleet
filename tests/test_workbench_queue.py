"""Q/W seam: explicit next-turn submission, source proof and no replay."""
from pathlib import Path
import subprocess


ROOT = Path(__file__).resolve().parents[1]


def node(source):
    result = subprocess.run(['node', '--input-type=module'], input=source,
        cwd=ROOT, text=True, capture_output=True, timeout=30, check=False)
    assert result.returncode == 0, result.stdout + result.stderr


def test_busy_native_composer_explicit_queue_uses_original_get_proof_and_never_replays():
    node(r"""
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {createWorkbenchComposer} from './frontend/assets/views/workbench/composer.js';
import {createWorkbenchJournal} from './frontend/assets/views/workbench/journal.js';
import {createWorkbenchScope} from './frontend/assets/views/workbench/scope.js';
import {createWorkbenchReceiptAdapters} from './frontend/assets/api/workbench-receipts.js';
const ref={kind:'native',id:'wb1_'+'N'.repeat(64)},handle={kind:'native',ref,sourceId:'runner_queue'};
const journal=createWorkbenchJournal({scope:createWorkbenchScope({apiOrigin:'https://fleet.test/api',accountId:null,ref}),indexedDB:null,storage:null});
let posts=[],gets=[],lookupState='confirmed';
const api={async getWorkbenchReceipt(value,query){gets.push(query);if(lookupState!=='confirmed')throw {status:404};
 return {state:'confirmed',accepted:true,kind:'native',protocol:'native_queue_submission',ref,token_digest:query.tokenDigest,
 proof:{algorithm:'sha256-utf8-text-v1',digest:createHash('sha256').update(posts.at(-1).payload.text).digest('hex')},execution_state:'pending'};}};
const receipts=createWorkbenchReceiptAdapters({api,getHandle:()=>handle});
const composer=createWorkbenchComposer({ref,journal,receipts,send:async operation=>{posts.push(operation);throw {status:0};}});
await composer.mount();composer.updateAuthority({canSend:false,queueInput:{supported:true,available:true,schema_version:1}});
await composer.setDraft('  下一轮 😀  ');await composer.submit();assert.equal(posts.length,0,'direct busy remains forbidden');
await composer.enqueue();assert.equal(posts.length,1);assert.equal(posts[0].protocol,'native_queue_submission');assert.equal(posts[0].payload.text,'下一轮 😀');
assert.equal(gets.length,1);assert.equal(gets[0].protocol,'native_queue_submission');assert.equal(composer.getState().pendingCount,0);
assert.match(composer.getState().notice,/队列/);assert.ok(Object.isFrozen(posts[0].payload));
lookupState='not_found';await composer.setDraft('Unconfirmed next turn');await composer.enqueue();assert.equal(posts.length,2);
await composer.setDraft('Independent later draft');await composer.enqueue();assert.equal(posts.length,2,'unknown submission fences new operations');
composer.suspend();await composer.resume();assert.equal(posts.length,2,'resume only GETs');assert.equal(composer.getState().draft,'Independent later draft');
assert.equal((await journal.readOperations()).operations.at(-1).payload.text,'Unconfirmed next turn');composer.dispose();journal.dispose();
""")


def test_queue_composer_requires_explicit_current_capability_and_preserves_offline_draft():
    node(r"""
import assert from 'node:assert/strict';
import {createWorkbenchComposer} from './frontend/assets/views/workbench/composer.js';
import {createWorkbenchJournal} from './frontend/assets/views/workbench/journal.js';
import {createWorkbenchScope} from './frontend/assets/views/workbench/scope.js';
const ref={kind:'native',id:'wb1_'+'N'.repeat(64)};
const journal=createWorkbenchJournal({scope:createWorkbenchScope({apiOrigin:'https://fleet.test/api',accountId:null,ref}),indexedDB:null,storage:null});
let posts=0;Object.defineProperty(globalThis,'navigator',{value:{onLine:true},configurable:true});
const composer=createWorkbenchComposer({ref,journal,send:async()=>{posts++;return {accepted:true};}});
await composer.mount();await composer.setDraft('Retained draft');
for(const queueInput of [null,{supported:false,available:true},{supported:true,available:false},{supported:true,available:true,schema_version:2}]){
 composer.updateAuthority({canSend:false,queueInput});await composer.enqueue();assert.equal(posts,0);
}
composer.updateAuthority({canSend:false,queueInput:{supported:true,available:true,schema_version:1}});navigator.onLine=false;
await composer.enqueue();assert.equal(posts,0);assert.equal((await journal.readOperations()).operations.length,0);assert.equal(composer.getState().draft,'Retained draft');
navigator.onLine=true;await composer.setDraft('x'.repeat(2001));await composer.enqueue();assert.equal(posts,0);
await composer.setDraft('Valid');composer.suspend();await composer.enqueue();assert.equal(posts,0);await composer.resume();
composer.updateAuthority({canSend:false,queueInput:null});await composer.enqueue();assert.equal(posts,0,'authority loss fences the queue path');
composer.dispose();journal.dispose();
""")


def test_client_queue_submission_uses_original_q_api_and_rejects_confused_handles():
    node(r"""
import assert from 'node:assert/strict';
globalThis.window={FleetConfig:{apiBaseUrl:'/api'},sessionStorage:{getItem(){return null;}},location:{href:'https://fleet.test/workbench',origin:'https://fleet.test'}};
let requests=[];
globalThis.fetch=async(path,options)=>{requests.push({path,options});return {ok:true,status:200,json:async()=>path.includes('/open?')?
 {deep_link:'/session/runner_queue?view=chat'}:{replayed:false,revision:'9007199254740993',item:{item_id:'pqi_item',state:'pending',text:'Exact next turn',body_revision:1,allowed_actions:['cancel']}}};};
const api=await import('./frontend/assets/api/client.js'),ref={kind:'native',id:'wb1_'+'N'.repeat(64)};
const handle=await api.openWorkbenchPane(ref),operation={ref,protocol:'native_queue_submission',payload:{text:'Exact next turn',client_token:'queue_original'}};
assert.equal((await api.submitWorkbenchPane(handle,operation)).accepted,true);
const request=requests.at(-1);assert.equal(request.path,'/api/sessions/runner_queue/prompt-queue/items');assert.equal(request.options.method,'POST');
assert.deepEqual(JSON.parse(request.options.body),operation.payload);assert.equal(request.options.cache,'no-store');
await assert.rejects(api.submitWorkbenchPane({...handle},operation));await assert.rejects(api.submitWorkbenchPane(handle,{...operation,ref:{...ref,id:'wb1_'+'X'.repeat(64)}}));
assert.equal(requests.filter(r=>r.options.method==='POST').length,1);assert.equal(requests.some(r=>r.path.endsWith('/messages')),false);
""")
