"""C3 collaboration workbench frontend contracts and browser acceptance."""
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

CONTROLLER_FIXTURE = r'''
import assert from 'node:assert/strict';
import {createCollaborationController} from './frontend/assets/views/collaboration/controller.js';
const digest='a'.repeat(64), template={template_id:'coding-delivery',revision:1,workspace_id:'ws',definition_digest:digest,policy_revision:2,input_refs:[],execution_ready:true};
const workflow={workflow_id:'wf',workspace_id:'ws',revision:7,execution_state:'unknown',delivery_state:'needs_reconciliation',delivery_digest:digest,steps:[{step_key:'review',generation:3,execution_state:'unknown'}]};
const original={kind:'step',workflow_id:'wf',step_key:'review',action:'reconcile',body:{expected_revision:7,client_token:'original-token',mode:'inspect'}};
const tick=()=>new Promise(done=>setTimeout(done,0));
function fixture({pending=null,enabled=true}={}) {
 const calls=[],journal={value:pending,async read(){return structuredClone(this.value)},async save(v){this.value=structuredClone(v);return true},async clear(){calls.push('clear');this.value=null},revoke(){calls.push('revoke');this.value=null}};
 const service={async getCapabilities(){calls.push('caps');return {capabilities:{enabled,can_create:true,can_control:true,can_accept:true}}},async getTemplates(){calls.push('templates');return {templates:[template]}},async list(){calls.push('list');return {workflows:[workflow],next_cursor:null}},async detail(){calls.push('detail');return {workflow}},async events(){return {events:[]}},async lookup(token){calls.push(['lookup',token]);return {ok:true,operation:null}},async stepControl(...args){calls.push(['post',...args]);return {operation:{}}}};
 return {calls,journal,service};
}
'''


def node(script):
    result = subprocess.run(['node', '--input-type=module'], cwd=ROOT, text=True,
                            input=script, capture_output=True, timeout=25)
    assert result.returncode == 0, result.stdout + result.stderr


def test_collaboration_contract_rejects_unknown_or_unready_shapes_and_preserves_versions():
    node(r'''
import assert from 'node:assert/strict';
import {parseCollaborationTemplates, parseCollaborationDetail, collaborationCreateBody, parseCollaborationLookup} from './frontend/assets/api/collaboration-contracts.js';
const digest = 'a'.repeat(64);
const base = {template_id:'coding-delivery', revision:1, workspace_id:'ws', definition_digest:digest, policy_revision:1,
  input_refs:[], steps:[{step_key:'develop',kind:'coding_task'}], execution_ready:false, readiness_code:'registration_required'};
const parsed = parseCollaborationTemplates({ok:true,templates:[base]});
assert.equal(parsed.templates[0].execution_ready,false);
assert.equal(parsed.templates[0].readiness_code,'registration_required');
assert.throws(() => parseCollaborationTemplates({ok:true,templates:[{...base,extra:'secret'}]}), /invalid_collaboration_dto/);
const step = {step_key:'develop',generation:1,kind:'coding_task',execution_state:'unknown',validation_state:'inconclusive',subject_digest:digest,
  reason_code:'external_status_unconfirmed',outputs:[],evidence:[],target_ref:'opaque-target',node_label:null,executor_ref:null,source_session_ref:null,input_refs:[],input_sources:[],inputs_resolved:false};
const detail = {workflow_id:'wf',workspace_id:'ws',template_id:'coding-delivery',template_revision:1,execution_state:'unknown',validation_state:'inconclusive',acceptance_state:'not_requested',revision:2,reason_code:'external_status_unconfirmed',created_at:'2026-12-02T00:00:00.000Z',updated_at:'2026-12-02T00:00:01.000Z',delivery_state:'needs_reconciliation',delivery_digest:digest,budget:[],cancel_requested:false,pause_requested:false,admission_mode:'open',definition_digest:digest,source_session_ref:null,input_refs:[],steps:[step],execution_ready:false,readiness_code:'registration_required'};
assert.equal(parseCollaborationDetail({ok:true,workflow:detail}).workflow.steps[0].execution_state,'unknown');
const budget={step_key:'develop',reserved_tokens:0,reserved_requests:0,charged_tokens:null,charged_requests:null,settlement:'unknown',cost:null,cost_state:'unknown'};
const parseBudget=changes=>parseCollaborationDetail({ok:true,workflow:{...detail,budget:[{...budget,...changes}]}}).workflow.budget[0];
for(const key of ['reserved_tokens','reserved_requests','charged_tokens','charged_requests']) {
 for(const value of [0,Number.MAX_SAFE_INTEGER,'9007199254740992','99999999999999999999'])assert.equal(parseBudget({[key]:value})[key],value);
 for(const value of [{tokens:1},[],true,-1,1.5,Number.MAX_SAFE_INTEGER+1,'0','42','01','1e12','-1','9'.repeat(21)])assert.throws(()=>parseBudget({[key]:value}),/invalid_collaboration_dto/);
}
assert.equal(parseBudget({charged_tokens:null}).charged_tokens,null);
assert.throws(()=>parseBudget({reserved_tokens:null}),/invalid_collaboration_dto/);
assert.throws(()=>parseBudget({settlement:{secret:true}}),/invalid_collaboration_dto/);
assert.throws(()=>parseBudget({cost:{secret:true}}),/invalid_collaboration_dto/);
assert.throws(()=>parseBudget({cost_state:'guessed'}),/invalid_collaboration_dto/);
assert.throws(() => parseCollaborationDetail({ok:true,workflow:{...detail,extra:'private'}}), /invalid_collaboration_dto/);
assert.throws(() => collaborationCreateBody({template_id:'x',revision:1,workspace_id:'ws',input_refs:[],client_token:'t',expected_policy_revision:1,shell:'rm'}), /invalid_collaboration_dto/);
assert.equal(parseCollaborationLookup({ok:true,operation:null},'original').operation,null);
assert.throws(() => parseCollaborationLookup({ok:true,operation:{operation_type:'create',workflow_id:'wf',client_token:'other',request_digest:digest}},'original'), /invalid_collaboration_dto/);
''')


def test_collaboration_client_and_mount_exports_are_present():
    node(r'''
import assert from 'node:assert/strict';
globalThis.window = {FleetConfig:{apiBaseUrl:'/api'}, sessionStorage:{getItem(){return null;}}};
const client = await import('./frontend/assets/api/client.js');
for (const name of ['getCollaborationCapabilities','getCollaborationTemplates','listCollaborationWorkflows','getCollaborationWorkflow','createCollaborationWorkflow']) assert.equal(typeof client[name], 'function', name);
const view = await import('./frontend/assets/views/collaboration.js');
assert.equal(typeof view.mountCollaboration, 'function');
''')


def test_collaboration_controller_never_reposts_lost_operation_on_mount():
    node(r'''
import assert from 'node:assert/strict';
import {createCollaborationController} from './frontend/assets/views/collaboration/controller.js';
const digest='a'.repeat(64);
const template={template_id:'coding-delivery',revision:1,workspace_id:'ws',definition_digest:digest,policy_revision:1,input_refs:[],steps:[{step_key:'develop',kind:'coding_task'}],execution_ready:true,readiness_code:null};
const summary={workflow_id:'wf',workspace_id:'ws',template_id:'coding-delivery',template_revision:1,execution_state:'queued',validation_state:'pending',acceptance_state:'not_requested',revision:1,reason_code:null,created_at:'2026-12-02T00:00:00.000Z',updated_at:'2026-12-02T00:00:00.000Z'};
const detail={workflow:{...summary,delivery_state:'in_progress',delivery_digest:digest,budget:[],cancel_requested:false,pause_requested:false,admission_mode:'open',definition_digest:digest,source_session_ref:null,input_refs:[],steps:[{step_key:'develop',generation:1,kind:'coding_task',execution_state:'queued',validation_state:'pending',subject_digest:null,reason_code:null,outputs:[],evidence:[],target_ref:'target',node_label:null,executor_ref:null,source_session_ref:null,input_refs:[],input_sources:[],inputs_resolved:false}],execution_ready:true,readiness_code:null}};
let writes=0,lookups=0; const journal={value:{kind:'create',body:{template_id:'coding-delivery',revision:1,workspace_id:'ws',input_refs:[],client_token:'original-token',expected_policy_revision:1}},async read(){return this.value},async clear(){this.value=null},async save(v){this.value=v;return true},revoke(){this.value=null}};
const service={async getCapabilities(){return {capabilities:{enabled:true,can_create:true,can_control:true,can_accept:true}}},async getTemplates(){return {templates:[template]}},async list(){return {workflows:[summary],next_cursor:null}},async detail(){return detail},async events(){return {events:[],next_cursor:null}},async lookup(){lookups++;throw {status:404}},async create(){writes++;return {workflow:summary}},};
const controller=createCollaborationController({service,journal,interval:100000}); await controller.mount();
assert.equal(writes,0,'mount recovery must never repost'); assert.equal(lookups,1); assert.equal(controller.getState().recovery,'not_found');
await controller.retry(); assert.equal(writes,1,'retry is explicit'); controller.dispose();
''')


def test_collaboration_gate_off_stops_after_discovery_even_with_recovery():
    node(CONTROLLER_FIXTURE + r'''
const f=fixture({pending:original,enabled:false}),c=createCollaborationController({...f,initialWorkflowId:'wf',interval:100000});
try {await c.mount();assert.deepEqual(f.calls,['caps'],'disabled discovery cannot read templates, detail or pending operation');await c.lookup();assert.deepEqual(f.calls,['caps']);}
finally {c.dispose();}
''')


def test_collaboration_lookup_cannot_adopt_another_workflow_receipt():
    node(CONTROLLER_FIXTURE + r'''
const f=fixture({pending:original}),c=createCollaborationController({...f,initialWorkflowId:'wf',interval:100000});
try {
 await c.mount();assert.equal(c.getState().recovery,'not_found');
 for(const changes of [{workflow_id:'other'},{operation_type:'control'},{client_token:'other-token'}]) {
  f.service.lookup=async()=>({ok:true,operation:{operation_type:'step',workflow_id:'wf',client_token:'original-token',request_digest:digest,...changes}});
  await c.lookup();assert.deepEqual(c.getState().pending,original);assert.equal(c.getState().selected,'wf');assert.equal(f.calls.includes('clear'),false);
 }
 f.service.lookup=async()=>({ok:true,operation:{operation_type:'step',workflow_id:'wf',client_token:'original-token',request_digest:digest}});
 await c.lookup();assert.equal(c.getState().pending,null);assert.equal(f.journal.value,null);
} finally {c.dispose();}
''')


def test_collaboration_suspend_fences_late_post_and_resumes_by_original_lookup():
    node(CONTROLLER_FIXTURE + r'''
const f=fixture();let release;const held=new Promise(done=>release=done);let posts=0,lookups=[];
f.service.stepControl=()=>{posts++;return held};f.service.lookup=async token=>{lookups.push(token);return {ok:true,operation:null}};
const c=createCollaborationController({...f,initialWorkflowId:'wf',interval:100000});
try {
 await c.mount();const sending=c.step('review','reconcile');await tick();const pending=c.getState().pending;assert.equal(posts,1);assert.equal(pending.body.expected_revision,7);
 c.suspend();release({operation:{revision:8}});await sending;assert.deepEqual(c.getState().pending,pending,'late POST cannot clear pending');assert.equal(f.calls.includes('clear'),false);
 await c.retry();assert.equal(posts,1,'suspended controller cannot write');c.resume();await tick();
 assert.deepEqual(lookups,[pending.body.client_token]);assert.equal(c.getState().recovery,'not_found');assert.equal(c.getState().busy,false);assert.equal(posts,1);
 await c.retry();assert.equal(posts,2,'only explicit retry resends');assert.equal(c.getState().pending,null);
} finally {c.dispose();}
''')


def test_collaboration_failed_journal_save_does_not_post_or_lookup():
    node(CONTROLLER_FIXTURE + r'''
const f=fixture();f.journal.save=async()=>{throw new Error('storage unavailable')};
const c=createCollaborationController({...f,initialWorkflowId:'wf',interval:100000});
try {await c.mount();await c.step('review','reconcile');assert.equal(f.calls.some(x=>Array.isArray(x)),false,'unsaved operation never reaches network');assert.equal(c.getState().pending,null);assert.match(c.getState().error,/storage unavailable/);}
finally {c.dispose();}
''')


def test_collaboration_journal_account_isolation_and_revocation():
    node(r'''
import assert from 'node:assert/strict';
import {collaborationJournalKey,createCollaborationJournal,clearCollaborationJournalAccount} from './frontend/assets/views/collaboration/journal.js';
globalThis.window={location:{href:'https://fleet.test/collaboration'}};
const rows=new Map(),storage={getItem:k=>rows.get(k),setItem:(k,v)=>rows.set(k,v),removeItem:k=>rows.delete(k)};
const keyA=await collaborationJournalKey({accountId:'a',apiOrigin:'/api'}),keyB=await collaborationJournalKey({accountId:'b',apiOrigin:'/api'});
assert.notEqual(keyA,keyB);const a=createCollaborationJournal({key:keyA,storage}),b=createCollaborationJournal({key:keyB,storage});
await a.save({private:'original-a'});assert.equal(await b.read(),null);await b.save({private:'original-b'});
await clearCollaborationJournalAccount({accountId:'a',apiOrigin:'/api',storage});assert.equal(await a.read(),null);assert.deepEqual(await b.read(),{private:'original-b'});
b.revoke();assert.equal(rows.size,0);assert.equal(await b.save({private:'late'}),false);
''')


def test_collaboration_route_is_exact_and_role_aware():
    node(r'''
import assert from 'node:assert/strict';
globalThis.window={FleetConfig:{apiBaseUrl:'/api'},sessionStorage:{getItem(){return null;}}};
const {resolveRoute,isPageAllowedForAccount}=await import('./frontend/assets/shell/navigation.js');
assert.deepEqual(resolveRoute(new URL('https://fleet.test/collaboration')),{page:'collaboration',id:null});
assert.deepEqual(resolveRoute(new URL('https://fleet.test/collaboration/wf-1')),{page:'collaboration',id:'wf-1'});
for(const suffix of ['/collaboration/wf/extra','/collaboration/wf?control=cancel','/collaboration/wf#hidden','/collaboration/a%2Fb','/collaboration/%01secret'])assert.equal(resolveRoute(new URL('https://fleet.test'+suffix)).page,'invalid');
assert.equal(isPageAllowedForAccount('collaboration',{id:'u',role:'user'}),true);
''')


def test_collaboration_real_shell_page_gate(tmp_path):
    from hub.bootstrap import create_app
    from hub.config import FleetConfig
    common = dict(frontend_dir=ROOT / 'frontend', platform_enabled=True,
                  platform_workflows_enabled=True, dev_operator='owner@example.test')
    off = create_app(FleetConfig.from_root(tmp_path / 'off', **common))
    for path in ('/collaboration', '/collaboration/wf-1'):
        assert off.test_client().get(path).status_code == 404
    on = create_app(FleetConfig.from_root(tmp_path / 'on', platform_collaboration_enabled=True, **common))
    for path in ('/collaboration', '/collaboration/wf-1'):
        response = on.test_client().get(path)
        assert response.status_code == 200
        assert b'id="page-title"' in response.data
    on.config['SERVE_FRONTEND'] = False
    assert on.test_client().get('/collaboration/wf-1').status_code == 404


def test_collaboration_real_shell_chrome(tmp_path):
    import json
    import os
    from threading import Thread
    from werkzeug.serving import make_server
    from hub.bootstrap import create_app
    from hub.config import FleetConfig
    if not os.environ.get('FLEET_PLAYWRIGHT_MODULE'):
        pytest.skip('Set FLEET_PLAYWRIGHT_MODULE for production shell collaboration acceptance')
    app = create_app(FleetConfig.from_root(tmp_path, frontend_dir=ROOT / 'frontend',
        platform_enabled=True, platform_workflows_enabled=True, platform_collaboration_enabled=True,
        session_encryption_raw=b'c' * 32,
        accounts={'enabled': True, 'origin': 'http://127.0.0.1', 'registration': 'invite'}))
    app.config['ACCOUNT_COOKIE_SECURE'] = False
    accounts = app.extensions['accounts']
    password = 'Collaboration-browser-fixture-123!'
    accounts.bootstrap_admin('collaboration-a@example.test', password)
    cookie_a, account_a = accounts.login('collaboration-a@example.test', password)
    mail = []
    accounts.invite('collaboration-b@example.test')
    accounts.issue_code('collaboration-b@example.test', 'register', 'invite', lambda *args: mail.append(args))
    accounts.complete_code('collaboration-b@example.test', 'register', mail[-1][2], password)
    account_b = next(user for user in accounts.users() if user['email'] == 'collaboration-b@example.test')
    accounts.manage(account_a['id'], account_b['id'], changes={'role': 'admin'}, expected_revision=account_b['revision'])
    cookie_b, _ = accounts.login('collaboration-b@example.test', password)
    server = make_server('127.0.0.1', 0, app, threaded=True)
    app.config['ACCOUNT_ORIGIN'] = f'http://127.0.0.1:{server.server_port}'
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        result = subprocess.run(['node', str(ROOT / 'tests/fixtures/frontend/collaboration_shell_browser.cjs'),
            f'http://127.0.0.1:{server.server_port}'], cwd=ROOT,
            env={**os.environ, 'FLEET_COLLABORATION_SHELL_FIXTURE': json.dumps({'cookie_a': cookie_a,
                 'cookie_b': cookie_b, 'account_a': account_a['id']})},
            text=True, capture_output=True, timeout=150, check=False)
        assert result.returncode == 0, result.stdout + result.stderr
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)




def test_collaboration_real_chrome():
    import os
    from functools import partial
    from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread
    if not os.environ.get('FLEET_PLAYWRIGHT_MODULE'):
        pytest.skip('Set FLEET_PLAYWRIGHT_MODULE for collaboration browser acceptance')
    handler = partial(SimpleHTTPRequestHandler, directory=str(ROOT / 'frontend'))
    server = ThreadingHTTPServer(('127.0.0.1', 0), handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        result = subprocess.run(['node', str(ROOT / 'tests/fixtures/frontend/collaboration_browser.cjs'),
                                 f'http://127.0.0.1:{server.server_port}'], check=False, cwd=ROOT,
                                text=True, capture_output=True, timeout=150)
        assert result.returncode == 0, result.stdout + result.stderr
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)
