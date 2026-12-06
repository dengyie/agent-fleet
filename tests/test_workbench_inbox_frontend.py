"""W3 browser projection reads and fresh opens never replay source work."""
import json
import os
import subprocess
from pathlib import Path
from threading import Thread

import pytest
from flask import send_from_directory
from werkzeug.serving import make_server

from hub.bootstrap import create_app
from hub.config import FleetConfig

ROOT = Path(__file__).resolve().parents[1]
MODULE = './frontend/assets/views/workbench/inbox.js'
PASSWORD = 'Inbox-browser-fixture-123!'


def node(source):
    result = subprocess.run(['node', '--input-type=module'], cwd=ROOT,
        input="globalThis.HTMLElement = class {};\n" + source, capture_output=True,
        text=True, timeout=25, check=False)
    assert result.returncode == 0, result.stdout + result.stderr


COMMON = r"""
import assert from 'node:assert/strict';
const {createWorkbenchInboxController,parseInboxItem,parseInboxPage,parseInboxCapabilities,parseInboxOpenLink}=await import('./frontend/assets/views/workbench/inbox.js');
const id='wbi_'+'a'.repeat(32), otherId='wbi_'+'b'.repeat(32), token='wb1_'+'A'.repeat(64);
const stamp='2026-12-02T00:00:00Z';
const row={item_id:id,source_kind:'platform',source_ref:token,occurrence_revision:token,source_revision:token,
 notice_class:'platform_failed',summary:'平台执行失败',deep_link:'/workbench?inbox='+id,state:'unread',resolved:false,
 occurred_at:stamp,read_at:null,resolved_at:null,source_status:'ok'};
const page={items:[row],next_cursor:null,source_status:'ok',partial_sources:[],warning_codes:[]};
const capabilities={enabled:true,allowed_source_kinds:['platform']};
const identity=()=>({accountId:'owner-one',signal:new AbortController().signal});
"""


def test_strict_dto_parsers_use_real_metadata_and_source_allowlists():
    node(COMMON + r"""
assert.deepEqual(parseInboxItem(row),row);assert.deepEqual(parseInboxPage(page),page);
assert.deepEqual(parseInboxCapabilities(capabilities),capabilities);
for(const patch of [{owner_id:'private'},{source_id:'private'},{body:'private'},{summary:'<img src=x>'},
 {source_kind:'muse'},{item_id:'private'},{source_ref:'raw'},{occurrence_revision:'raw'},
 {source_revision:'raw'},{deep_link:'/conversation/private'},{state:'read'},
 {resolved:true},{source_status:'success'},{occurred_at:'yesterday'},{read_at:stamp},
 {item_id:id+'\n',deep_link:'/workbench?inbox='+id+'\n'},
 {source_ref:token+'\n'}])
 assert.throws(()=>parseInboxItem({...row,...patch}),JSON.stringify(patch));
for(const patch of [{items:[row,row]},{items:[{...row,source_kind:'native'}]},
 {next_cursor:'raw'},{source_status:'ok',partial_sources:['platform']},
 {warning_codes:['made_up']},{warning_codes:['scan_incomplete','scan_incomplete']},
 {unexpected:'private'}])assert.throws(()=>parseInboxPage({...page,...patch}));
assert.throws(()=>parseInboxPage(page,{allowedKinds:['native']}));
assert.throws(()=>parseInboxCapabilities({...capabilities,allowed_source_kinds:['platform','platform']}));
assert.throws(()=>parseInboxCapabilities({...capabilities,enabled:'true'}));
""")


def test_open_links_match_server_canonical_routes_and_source_kind():
    node(COMMON + r"""
const pairs=[['platform','/conversation/conv_1'],['native','/session/native-one?view=chat'],
 ['queue','/session/native-one'],['workflow','/assistant?workflow=wf%3Aone']];
for(const [kind,link] of pairs)assert.equal(parseInboxOpenLink({deep_link:link},kind),link);
for(const link of ['https://evil.test/session/x','//evil.test/session/x','javascript:alert(1)',
 '/session/a#x','/session/a?view=chat&extra=1','/session/a?view=%63hat',
 '/session/a?view=other','/session/a%2Fb','/session/a\\b','/session/..',
 '/session/.','/session/a\n','/session/a?','/conversation/a?view=chat',
 '/assistant?workflow=a:b','/assistant?workflow=%77f','/assistant?workflow=a%3ab',
 '/assistant?workflow=a&workflow=b','/assistant?workflow=a&extra=b',
 '/assistant?workflow=a#x','/assistant?workflow=bad%2Fpath','/assistant',
 '/conversation/a\u2028','/session/a\u2029'])
 assert.throws(()=>parseInboxOpenLink({deep_link:link},['platform','native','queue','workflow']),link);
assert.throws(()=>parseInboxOpenLink({deep_link:'/assistant?workflow=wf'},'platform'));
assert.throws(()=>parseInboxOpenLink({deep_link:'/session/runner',extra:'private'},'native'));
""")


def test_gate_off_identity_isolation_and_late_results_are_dropped():
    node(COMMON + r"""
let calls=[],release;
const api={getWorkbenchInboxCapabilities:async()=>{calls.push('cap');return capabilities;},
 listWorkbenchInbox:async()=>{calls.push('list');return page;},
 markWorkbenchInboxRead:()=>assert.fail('no automatic POST'),openWorkbenchInboxItem:()=>assert.fail('no automatic open')};
const first=identity(),states=[];
const controller=createWorkbenchInboxController({api,identity:first,enabled:false,onChange:s=>states.push(s)});
await controller.mount();await controller.refresh();await controller.resume();assert.deepEqual(calls,[]);
await controller.update({enabled:true});assert.deepEqual(calls,['cap','list']);
assert.equal(controller.getState().items.length,1);assert.equal(controller.getState().selectedId,null);
api.listWorkbenchInbox=()=>new Promise(resolve=>{release=resolve;});
const loading=controller.refresh();while(!release)await new Promise(resolve=>setTimeout(resolve,0));
await controller.update({enabled:false,identity:{accountId:'owner-two',signal:new AbortController().signal}});
assert.equal(controller.getState().items.length,0);release(page);await loading;
assert.equal(controller.getState().items.length,0);assert.equal(controller.getState().identityKey,'owner-two');
api.listWorkbenchInbox=async()=>page;await controller.update({enabled:true});
const active=controller.getState().items;assert.equal(active.length,1);
const revocable=new AbortController();await controller.update({identity:{accountId:'owner-three',signal:revocable.signal}});
revocable.abort();assert.equal(controller.getState().items.length,0);assert.equal(controller.getState().revoked,true);
controller.dispose();
""")


def test_read_marker_and_fresh_open_are_explicit_and_fail_closed():
    node(COMMON + r"""
let calls=[],readError,openError,opened=[],readRow={...row,state:'read',read_at:stamp};
const api={getWorkbenchInboxCapabilities:async()=>capabilities,listWorkbenchInbox:async()=>page,
 async markWorkbenchInboxRead(item,payload,options){calls.push({type:'read',item,payload,options});if(readError)throw readError;return readRow;},
 async openWorkbenchInboxItem(item,options){calls.push({type:'open',item,options});if(openError)throw openError;return {deep_link:'/conversation/source-one'};}};
const controller=createWorkbenchInboxController({api,identity:identity(),enabled:true,onOpen:(...args)=>opened.push(args)});
await controller.mount();controller.select(id);assert.equal(calls.length,0);
await controller.markRead(id);assert.equal(calls.length,1);assert.equal(calls[0].type,'read');
assert.deepEqual(Object.keys(calls[0].payload),['request_id']);assert.match(calls[0].payload.request_id,/^[A-Za-z0-9][A-Za-z0-9._~-]{0,127}$/);
assert.equal(controller.getState().items[0].state,'read');assert.equal(controller.getState().items[0].resolved,false);
await controller.open(id);assert.equal(calls.at(-1).type,'open');assert.equal(opened[0][0],'/conversation/source-one');
openError={status:503};await controller.open(id);assert.equal(opened.length,1);
assert.equal(controller.getState().items[0].resolved,false);assert.equal(controller.getState().selectedId,id);
assert.match(controller.getState().error,/核实|不可用/);
openError={status:404};await controller.open(id);assert.equal(controller.getState().items.length,0);assert.equal(controller.getState().selectedId,null);
await controller.refresh();controller.select(id);readError={status:503};await controller.markRead(id);
const firstToken=calls.at(-1).payload.request_id;await controller.markRead(id);assert.equal(calls.at(-1).payload.request_id,firstToken);
readError={status:404};await controller.markRead(id);assert.equal(controller.getState().selectedId,null);
assert.equal(controller.getState().items.length,0);controller.dispose();
""")


def test_bounded_pagination_partial_and_lifecycle_are_read_only():
    node(COMMON + r"""
let queries=[],caps=0,opens=0,posts=0,release;
const partial={...page,source_status:'partial',partial_sources:['platform'],warning_codes:['scan_incomplete'],next_cursor:token};
const api={async getWorkbenchInboxCapabilities(){caps++;return capabilities;},async listWorkbenchInbox(query){queries.push(query);return queries.length===1?partial:{...page,items:[{...row,item_id:otherId,deep_link:'/workbench?inbox='+otherId}]};},
 markWorkbenchInboxRead(){posts++;},openWorkbenchInboxItem(){opens++;}};
const c=createWorkbenchInboxController({api,identity:identity(),enabled:true});await c.mount();
assert.equal(queries[0].limit,16);assert.equal(queries[0].cursor,null);assert.equal(c.getState().sourceStatus,'partial');
await c.more();assert.equal(queries[1].cursor,token);assert.equal(c.getState().items.length,2);
assert.equal(c.getState().sourceStatus,'partial','tail success cannot erase first-page uncertainty');
assert.deepEqual(c.getState().partialSources,['platform']);assert.equal(posts,0);assert.equal(opens,0);
c.suspend();await c.refresh();assert.equal(queries.length,2);await c.resume();assert.equal(caps,2);
api.listWorkbenchInbox=async()=>{throw {status:503};};await c.refresh();assert.equal(c.getState().sourceStatus,'unavailable');
assert.equal(c.getState().items[0].resolved,false);assert.equal(posts,0);assert.equal(opens,0);
api.listWorkbenchInbox=()=>new Promise(resolve=>{release=resolve;});const loading=c.refresh();
while(!release)await new Promise(resolve=>setTimeout(resolve,0));c.dispose();release(page);await loading;
assert.equal(c.getState().items.length,0);
""")


def test_outside_page_link_is_explicit_and_late_open_cannot_cross_identity():
    node(COMMON + r"""
let gets=0,opened=[],error,release;
const api={getWorkbenchInboxCapabilities:async()=>capabilities,listWorkbenchInbox:async()=>page,
 markWorkbenchInboxRead:()=>assert.fail('unloaded metadata must not POST read'),
 async openWorkbenchInboxItem(value){gets++;assert.equal(value,otherId);if(error)throw error;return {deep_link:'/conversation/outside-first-page'};}};
const c=createWorkbenchInboxController({api,identity:identity(),enabled:true,initialItemId:otherId,onOpen:link=>opened.push(link)});
await c.mount();assert.equal(c.getState().selectedId,otherId);assert.equal(gets,0);
await c.markRead(otherId);assert.equal(gets,0);await c.open(otherId);assert.equal(gets,1);assert.equal(opened.length,1);
error={status:503};await c.open(otherId);assert.equal(c.getState().selectedId,otherId);assert.equal(opened.length,1);
error={status:404};await c.open(otherId);assert.equal(c.getState().selectedId,null);assert.equal(c.getState().items.length,1);
error=null;c.select(otherId);api.openWorkbenchInboxItem=()=>new Promise(resolve=>{release=resolve;});
const opening=c.open(otherId);while(!release)await new Promise(resolve=>setTimeout(resolve,0));
await c.update({identity:{accountId:'other-owner',signal:new AbortController().signal}});
release({deep_link:'/conversation/outside-first-page'});await opening;assert.equal(opened.length,1);
assert.equal(c.getState().selectedId,null);c.dispose();
""")


def test_route_intent_fences_open_and_partial_pagination_cannot_hide_unavailability():
    node(COMMON + r"""
let release,opened=[],calls=0;
const api={getWorkbenchInboxCapabilities:async()=>capabilities,
 async listWorkbenchInbox(){calls++;return calls===1?{...page,next_cursor:token,source_status:'partial',partial_sources:['platform']}
  :{...page,items:[],source_status:'unavailable',partial_sources:['platform'],warning_codes:['source_unavailable']};},
 openWorkbenchInboxItem:()=>new Promise(resolve=>{release=resolve;})};
const c=createWorkbenchInboxController({api,identity:identity(),enabled:true,initialItemId:id,onOpen:link=>opened.push(link)});
await c.mount();const opening=c.open(id);while(!release)await new Promise(resolve=>setTimeout(resolve,0));
await c.update({initialItemId:otherId});release({deep_link:'/conversation/stale-target'});await opening;
assert.equal(opened.length,0);assert.equal(c.getState().selectedId,otherId);
await c.more();assert.equal(c.getState().sourceStatus,'unavailable');assert.equal(c.getState().items[0].resolved,false);c.dispose();
""")


def test_refresh_may_reuse_snapshot_cursor_but_pagination_must_not_loop():
    node(COMMON + r"""
let queries=[],reply={...page,next_cursor:token};
const api={getWorkbenchInboxCapabilities:async()=>capabilities,async listWorkbenchInbox(query){queries.push(query);return reply;}};
const c=createWorkbenchInboxController({api,identity:identity(),enabled:true});await c.mount();
await c.refresh();assert.equal(c.getState().error,'','refresh can reuse the same immutable snapshot cursor');
assert.equal(c.getState().sourceStatus,'ok');assert.equal(c.getState().cursor,token);
await c.more();assert.match(c.getState().error,/核实|不可用/);assert.equal(c.getState().items.length,1);
assert.equal(queries.length,3);assert.equal(queries[2].cursor,token);c.dispose();
""")


def test_inbox_real_chrome_flask_owner_read_open_and_no_business_post(tmp_path):
    if not os.environ.get('FLEET_PLAYWRIGHT_MODULE'):
        pytest.skip('Set FLEET_PLAYWRIGHT_MODULE for installed Chrome inbox acceptance')
    app = create_app(FleetConfig.from_root(tmp_path / 'on', frontend_dir=ROOT / 'frontend',
        platform_enabled=True, workbench_inbox_enabled=True, workbench_inbox_migrations_enabled=True,
        session_encryption_raw=b'i' * 32,
        accounts={'enabled': True, 'origin': 'http://127.0.0.1', 'registration': 'open'}))
    app.config['ACCOUNT_COOKIE_SECURE'] = False
    accounts = app.extensions['accounts']
    accounts.bootstrap_admin('inbox-browser-admin@example.test', PASSWORD)
    admin_token, admin = accounts.login('inbox-browser-admin@example.test', PASSWORD)
    mail = []
    accounts.issue_code('inbox-browser-user@example.test', 'register', 'open', lambda *args: mail.append(args))
    accounts.complete_code('inbox-browser-user@example.test', 'register', mail[-1][2], PASSWORD, registration='open')
    user_token, user = accounts.login('inbox-browser-user@example.test', PASSWORD)
    repository = app.extensions['fleet']['platform_repository']
    for owner, prefix in ((admin['id'], 'admin'), (user['id'], 'user')):
        for width in (1440, 390):
            sid = f'{prefix}_{width}'
            repository.create_conversation(owner, 'inbox_conv_' + sid, title='PRIVATE TITLE', workspace_id=None)
            repository.append_turn(owner, 'inbox_conv_' + sid, 'msg_' + sid, 'run_' + sid,
                text='PRIVATE BODY', client_token='private_token_' + sid, config_snapshot={}, now=1)
            repository.set_run_state(owner, 'run_' + sid, 'failed', now=2)

    @app.get('/__workbench_inbox__')
    def fixture_page():
        return '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><link rel="stylesheet" href="/assets/styles/app.css"><link rel="stylesheet" href="/__inbox_modules__/assets/views/workbench/inbox.css"><title>Inbox acceptance</title><body><main id="fixture" style="max-width:960px;margin:20px auto;padding:12px"></main></body></html>'

    @app.get('/__inbox_modules__/<path:filename>')
    def fixture_module(filename):
        return send_from_directory(ROOT / 'frontend', filename)

    @app.get('/__inbox_fixture__/revoke/<int:width>')
    def revoke(width):
        with repository._connect() as connection:
            connection.execute('UPDATE conversations SET owner_id=? WHERE conversation_id=?',
                (admin['id'], 'inbox_conv_user_' + str(width)))
        return {'ok': True}

    from test_workflow_coordinator import make_setup
    from test_workflow_repository import OWNER as WORKFLOW_OWNER
    from test_workflow_repository import WORKSPACE

    workflow_setup = make_setup(tmp_path / 'workflow')
    workflow_app = create_app(FleetConfig.from_root(tmp_path / 'workflow', frontend_dir=ROOT / 'frontend',
        platform_enabled=True, platform_db=workflow_setup.repository.db_path, dev_operator=WORKFLOW_OWNER,
        platform_workflows_enabled=True, workbench_inbox_enabled=True, workbench_inbox_migrations_enabled=True,
        session_encryption_raw=b'w' * 32))
    workflow_setup.platform.upsert_model(WORKFLOW_OWNER, {'profile_id': 'fixture', 'provider': 'deterministic', 'model': 'Inbox workflow fixture'})
    workflow_setup.platform.update_defaults(WORKFLOW_OWNER, {'model_profile_id': 'fixture', 'workspace_id': WORKSPACE}, 0)
    for _ in range(3):
        workflow_setup.tick()
    workflow_setup.platform.set_run_state(WORKFLOW_OWNER, workflow_setup.run_id(), 'unknown', now=workflow_setup.clock())
    workflow_setup.tick()
    workflow_app.add_url_rule('/__workbench_inbox__', 'fixture_page', fixture_page)
    workflow_app.add_url_rule('/__inbox_modules__/<path:filename>', 'fixture_module', fixture_module)
    server = make_server('127.0.0.1', 0, app, threaded=True)
    workflow_server = make_server('127.0.0.1', 0, workflow_app, threaded=True)
    app.config['ACCOUNT_ORIGIN'] = f'http://127.0.0.1:{server.server_port}'
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    workflow_thread = Thread(target=workflow_server.serve_forever, daemon=True)
    workflow_thread.start()
    settings = {'admin_token': admin_token, 'user_token': user_token,
        'admin_id': admin['id'], 'user_id': user['id'],
        'workflow_origin': f'http://127.0.0.1:{workflow_server.server_port}',
        'evidence': os.environ.get('FLEET_WORKBENCH_INBOX_EVIDENCE', str(tmp_path / 'evidence'))}
    try:
        result = subprocess.run(['node', str(ROOT / 'tests/fixtures/frontend/workbench_inbox_browser.cjs'),
            f'http://127.0.0.1:{server.server_port}'], cwd=ROOT,
            env={**os.environ, 'FLEET_WORKBENCH_INBOX_FIXTURE': json.dumps(settings)},
            text=True, capture_output=True, timeout=110, check=False)
        assert result.returncode == 0, result.stdout + result.stderr
        with repository._connect() as connection:
            assert connection.execute('SELECT COUNT(*) FROM runs').fetchone()[0] == 4
            assert connection.execute("SELECT COUNT(*) FROM runs WHERE state='failed'").fetchone()[0] == 4
            assert connection.execute('SELECT COUNT(*) FROM workbench_inbox_read_receipts').fetchone()[0] == 2
        assert workflow_setup.platform.get_run(WORKFLOW_OWNER, workflow_setup.run_id())['state'] == 'unknown'
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)
        workflow_server.shutdown()
        workflow_server.server_close()
        workflow_thread.join(5)
