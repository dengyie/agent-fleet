"""Workbench readers keep typed authority and bounded, read-only recovery."""
from pathlib import Path
import subprocess


ROOT = Path(__file__).resolve().parents[1]


def run_node(script):
    result = subprocess.run(['node', '--input-type=module'], input=script,
                            cwd=ROOT, text=True, capture_output=True, timeout=25,
                            check=False)
    assert result.returncode == 0, result.stdout + result.stderr


def test_workbench_frontend_contract_rejects_confused_refs_and_unsafe_links():
    run_node(r"""
import assert from 'node:assert/strict';
import {parseWorkbenchCapabilities,parseWorkbenchPage,parseWorkbenchOpen} from './frontend/assets/api/workbench-contracts.js';
const ref={kind:'platform',id:'wb1_'+'A'.repeat(64)};
const row={ref,display_name:'<img onerror=alert(1)>',project_ref:null,agent_family:null,node_ref:null,
  node_display_name:null,activity_at:null,activity_state:'unknown',capabilities:{read:true,message:false,control:false},
  waiting_reason:null,deep_link:'/workbench?kind=platform&ref='+ref.id,source_status:'ok'};
const page={items:[row],next_cursor:null,source_status:'ok',partial_sources:[]};
assert.deepEqual(parseWorkbenchCapabilities({enabled:true,allowed_source_kinds:['platform']}),
  {enabled:true,allowed_source_kinds:['platform']});
assert.equal(parseWorkbenchCapabilities({enabled:true,allowed_source_kinds:['platform'],inbox_enabled:true}).inbox_enabled,true);
assert.equal(parseWorkbenchCapabilities({enabled:true,allowed_source_kinds:['platform'],inbox_enabled:false}).inbox_enabled,false);
for (const inbox_enabled of ['true', 1, null, {}, []])
  assert.throws(()=>parseWorkbenchCapabilities({enabled:true,allowed_source_kinds:['platform'],inbox_enabled}));
assert.equal(parseWorkbenchPage(page,'platform').items[0].display_name,row.display_name);
assert.equal(parseWorkbenchOpen({deep_link:'/conversation/conv_1'},'platform').deep_link,'/conversation/conv_1');
assert.equal(parseWorkbenchOpen({deep_link:'/session/sess_1?view=chat'},'native').deep_link,'/session/sess_1?view=chat');
for(const bad of [
  {...page,items:[{...row,ref:{...ref,kind:'native'}}]},
  {...page,items:[{...row,deep_link:'javascript:alert(1)'}]},
  {...page,items:[{...row,deep_link:'//evil.test/workbench'}]},
  {...page,items:[{...row,capabilities:{read:'yes'}}]},
  {...page,items:[row,row]},
  {...page,items:Array(101).fill(row)},
  {...page,source_status:'ok',partial_sources:['platform']},
  {...page,next_cursor:'../../private'},
]) assert.throws(()=>parseWorkbenchPage(bad,'platform'),error=>error.kind==='contract');
for(const path of ['/session/s?view=chat','https://evil.test/','/conversation/../settings','/conversation/a%2Fb','/conversation/c?execute=true'])
  assert.throws(()=>parseWorkbenchOpen({deep_link:path},'platform'));
assert.throws(()=>parseWorkbenchCapabilities({enabled:true,allowed_source_kinds:['platform','workflow']}));
assert.throws(()=>parseWorkbenchOpen({deep_link:'/conversation/c'},'native'));
""")


def test_workbench_controller_bounded_pages_lifetimes_and_no_writes():
    run_node(r"""
import assert from 'node:assert/strict';
import {createWorkbenchDirectoryController} from './frontend/assets/views/workbench/directory.js';
const ref=n=>({kind:'platform',id:'wb1_'+String(n).padStart(64,'A')});
const item=n=>({ref:ref(n),display_name:'session '+n,source_status:'ok'});
let reads=[],opens=[],navigate=[],changes=0,release;
const api={async getWorkbenchCapabilities(){return {enabled:true,allowed_source_kinds:['platform']};},
  async listWorkbenchSessions(options){reads.push({...options});return {items:Array.from({length:50},(_,i)=>item(reads.length*50+i)),
    next_cursor:'wb1_'+String(reads.length).padStart(64,'B'),source_status:'ok',partial_sources:[]};},
  async openWorkbenchSession(value,options){opens.push(value);return {deep_link:'/conversation/conv_1'};}};
const identity=new AbortController();
const controller=createWorkbenchDirectoryController({api,identitySignal:identity.signal,onChange(){changes++;},onOpen:path=>navigate.push(path)});
await controller.mount();
assert.equal(reads.length,1);assert.equal(reads[0].limit,50);assert.equal(reads[0].kind,'platform');
assert.equal(controller.getState().items.length,50);
await controller.open(ref(50));assert.deepEqual(navigate,['/conversation/conv_1']);
await controller.more();assert.equal(reads.length,2);assert.ok(reads[1].cursor);
for(let i=0;i<12;i++)await controller.more();
assert.equal(reads.length,10);assert.equal(controller.getState().items.length,500,'loaded directory window is bounded');
assert.equal(controller.getState().windowFull,true);
controller.suspend();const before=reads.length;await controller.more();assert.equal(reads.length,before);
await controller.resume();assert.equal(reads.length,before,'resuming loaded directory does not reset its snapshot');
await controller.setKind('native');assert.equal(reads.length,before,'UI cannot acquire a source absent from capabilities');
identity.abort();assert.equal(controller.getState().items.length,0);
await controller.open(ref(50));assert.equal(opens.length,1,'revoked identity cannot resolve another ref');
controller.dispose();

const delayed=createWorkbenchDirectoryController({api:{...api,listWorkbenchSessions:()=>new Promise(resolve=>{release=resolve;})},
  onChange(){changes++;}});
const mounting=delayed.mount();await new Promise(resolve=>setTimeout(resolve,0));
delayed.suspend();const published=changes;release({items:[item(1)],next_cursor:null,source_status:'ok',partial_sources:[]});await mounting;
assert.equal(changes,published);assert.equal(delayed.getState().items.length,0,'late detached read cannot populate the next view');
delayed.dispose();
""")


def test_workbench_open_rate_limit_fences_every_read_entry():
    run_node(r"""
import assert from 'node:assert/strict';
import {createWorkbenchDirectoryController} from './frontend/assets/views/workbench/directory.js';
let opens=0,reads=0,now=1000;
const originalNow=Date.now;Date.now=()=>now;
const api={async getWorkbenchCapabilities(){reads++;return {enabled:true,allowed_source_kinds:['platform']};},
  async listWorkbenchSessions(){reads++;return {items:[],next_cursor:'wb1_'+'A'.repeat(64),source_status:'ok',partial_sources:[]};},
  async openWorkbenchSession(){opens++;throw {status:429,retryAfter:60};}};
const controller=createWorkbenchDirectoryController({api});
try {
  await controller.mount();const before=reads;
  const ref={kind:'platform',id:'wb1_'+'B'.repeat(64)};
  await controller.open(ref);await controller.open(ref);await controller.refresh();await controller.more();
  controller.suspend();await controller.resume();
  assert.equal(opens,1);assert.equal(reads,before);
  now+=60000;await controller.open(ref);assert.equal(opens,2);
} finally {controller.dispose();Date.now=originalNow;}
""")


def test_workbench_late_success_cannot_erase_concurrent_retry_after():
    run_node(r"""
import assert from 'node:assert/strict';
import {createWorkbenchDirectoryController} from './frontend/assets/views/workbench/directory.js';
let reads=0,release,now=1000;
const originalNow=Date.now;Date.now=()=>now;
const page={items:[],next_cursor:null,source_status:'ok',partial_sources:[]};
const api={async getWorkbenchCapabilities(){return {enabled:true,allowed_source_kinds:['platform']};},
  async listWorkbenchSessions(){reads++;return reads===1?page:new Promise(resolve=>{release=resolve;});},
  async openWorkbenchSession(){throw {status:429,retryAfter:60};}};
const controller=createWorkbenchDirectoryController({api});
try {
  await controller.mount();const pending=controller.refresh();
  await controller.open({kind:'platform',id:'wb1_'+'A'.repeat(64)});
  assert.equal(controller.getState().retryAt,61000);
  release(page);await pending;
  assert.equal(controller.getState().retryAt,61000,'an older 200 cannot discard the active read cooldown');
  await controller.refresh();assert.equal(reads,2);
} finally {controller.dispose();Date.now=originalNow;}
""")


def test_workbench_route_keeps_typed_source_and_opaque_ref():
    run_node(r"""
import assert from 'node:assert/strict';
globalThis.window={FleetConfig:{apiBaseUrl:'/api'},sessionStorage:{getItem(){return null;}}};
const {resolveRoute,isPageAllowedForAccount}=await import('./frontend/assets/shell/navigation.js');
const id='wb1_'+'A'.repeat(64);
assert.deepEqual(resolveRoute(new URL('https://fleet.test/workbench?kind=native&ref='+id)),
  {page:'workbench',kind:'native',ref:id});
assert.deepEqual(resolveRoute(new URL('https://fleet.test/workbench')),
  {page:'workbench',kind:'platform',ref:null});
for(const suffix of ['/workbench/private','/workbench?kind=workflow','/workbench?kind=native&ref=../../private',
  '/workbench?kind=native&kind=platform','/workbench?ref=wb1_A&ref=wb1_B'])
  assert.equal(resolveRoute(new URL('https://fleet.test'+suffix)).page,'invalid');
assert.equal(isPageAllowedForAccount('workbench',{id:'u',role:'user'}),true);
assert.equal(isPageAllowedForAccount('agent-chat',{id:'u',role:'user'}),false);
""")


def test_workbench_frontend_page_route_respects_feature_gate(tmp_path):
    from hub.bootstrap import create_app
    from hub.config import FleetConfig

    common = dict(frontend_dir=ROOT / 'frontend', dev_operator='owner@example.test',
                  session_encryption_raw=b'w' * 32)
    disabled = create_app(FleetConfig.from_root(tmp_path / 'off', **common))
    assert disabled.test_client().get('/workbench').status_code == 404
    enabled = create_app(FleetConfig.from_root(tmp_path / 'on', workbench_enabled=True, **common))
    response = enabled.test_client().get('/workbench?kind=platform')
    assert response.status_code == 200
    assert b'Agent Fleet' in response.data
    enabled.config['SERVE_FRONTEND'] = False
    assert enabled.test_client().get('/workbench').status_code == 404
