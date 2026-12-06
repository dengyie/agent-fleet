"""Strict contracts and disposable lifecycle for the engine explanation UI."""
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def node(script):
    result = subprocess.run(['node', '--input-type=module'], cwd=ROOT, text=True,
        input=script, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr


def test_engine_health_explanation_contract_is_strict_and_bounded():
    node(r'''
import assert from 'node:assert/strict';
import {engineHealthQuery, parseEngineHealthExplanation} from './frontend/assets/api/engine-health-contracts.js';
const digest='a'.repeat(64);
const proposal={node_id:'node-a',account_ref:'pa_123',family:'agy',observation_revision:'3',observation_digest:digest,
  policy_priority:4,held_slots:0,capacity:2,received_s:100,quota_state:'unknown',unknown_quota_acknowledged:true};
const exclusion={node_id:'node-b',account_ref:'pa_456',reason_code:'engine_quota_unknown'};
const parsed=parseEngineHealthExplanation({ok:true,explanation:{selected:proposal,proposals:[proposal],exclusions:[exclusion]}});
assert.equal(parsed.selected.node_id,'node-a');assert.equal(parsed.proposals[0].unknown_quota_acknowledged,true);
assert.equal(parsed.exclusions[0].reason_code,'engine_quota_unknown');
for (const node_id of ['节点'.repeat(128), '😀'.repeat(256)]) {
  const candidate={...proposal,node_id};
  assert.equal(parseEngineHealthExplanation({ok:true,explanation:{selected:candidate,proposals:[candidate],
    exclusions:[{node_id,account_ref:null,reason_code:'engine_health_missing'}]}}).selected.node_id,node_id);
}
for (const node_id of ['n'.repeat(257), '😀'.repeat(257), 'node\u0085bad', 'node\ud800bad']) {
  const candidate={...proposal,node_id};
  assert.throws(()=>parseEngineHealthExplanation({ok:true,explanation:{selected:candidate,proposals:[candidate],exclusions:[]}}),/invalid_engine_health/);
  assert.throws(()=>parseEngineHealthExplanation({ok:true,explanation:{selected:null,proposals:[],
    exclusions:[{node_id,account_ref:null,reason_code:'engine_health_missing'}]}}),/invalid_engine_health/);
}
assert.deepEqual(engineHealthQuery({workspace_id:'ws',definition_digest:digest,step_key:'review'}),
  {workspace_id:'ws',definition_digest:digest,step_key:'review'});
for(const query of [
  {workspace_id:'ws',definition_digest:digest,step_key:'review',owner_id:'other'},
  {workspace_id:'ws',definition_digest:'bad',step_key:'review'},
  {workspace_id:'ws',definition_digest:digest,step_key:'review\nsecret'},
  {workspace_id:'ws',definition_digest:digest,step_key:'review',family:'agy'},
]) assert.throws(()=>engineHealthQuery(query),/invalid_engine_health/);
for(const bad of [
  {selected:proposal,proposals:[{...proposal,private:'secret'}],exclusions:[]},
  {selected:{...proposal,node_id:'other'},proposals:[proposal],exclusions:[]},
  {selected:null,proposals:[proposal],exclusions:[]},
  {selected:null,proposals:[],exclusions:[{...exclusion,reason_code:'private text'}]},
  {selected:null,proposals:[],exclusions:[{node_id:null,account_ref:'pa_1',reason_code:'owner_forbidden'}]},
  {selected:null,proposals:[],exclusions:[{...exclusion,node_id:'node-b',account_ref:'pa_456',secret:'leak'}]},
  {selected:null,proposals:[],exclusions:Array(257).fill(exclusion)},
  {selected:{...proposal,capacity:Number.MAX_SAFE_INTEGER+1},proposals:[{...proposal,capacity:Number.MAX_SAFE_INTEGER+1}],exclusions:[]},
  {selected:{...proposal,quota_state:'ok',unknown_quota_acknowledged:true},proposals:[{...proposal,quota_state:'ok',unknown_quota_acknowledged:true}],exclusions:[]},
]) assert.throws(()=>parseEngineHealthExplanation({ok:true,explanation:bad}),/invalid_engine_health/);
assert.throws(()=>parseEngineHealthExplanation({ok:true,explanation:{selected:null,proposals:[],exclusions:[],owner_id:'secret'}}),/invalid_engine_health/);
''')


def test_engine_health_client_is_get_only_and_uses_original_platform_request():
    node(r'''
import assert from 'node:assert/strict';
globalThis.window={FleetConfig:{apiBaseUrl:'/api'},sessionStorage:{getItem(){return null;}}};
let observed;
globalThis.fetch=async(url,options)=>{observed={url,options};return new Response(JSON.stringify({ok:true,explanation:{selected:null,proposals:[],exclusions:[]}}),{status:200,headers:{'Content-Type':'application/json'}})};
const {getEngineHealthExplanation}=await import('./frontend/assets/api/client.js');
const value=await getEngineHealthExplanation({workspace_id:'ws',definition_digest:'a'.repeat(64),step_key:'review'});
assert.equal(value.selected,null);assert.equal(observed.options.method,'GET');assert.equal(observed.options.cache,'no-store');
assert.equal(observed.url,'/api/platform/v1/engine-health/explain?workspace_id=ws&definition_digest='+'a'.repeat(64)+'&step_key=review');
let called=false;globalThis.fetch=async()=>{called=true;};
await assert.rejects(()=>getEngineHealthExplanation({workspace_id:'ws',definition_digest:'a'.repeat(64),step_key:'review',candidates:[]}),/invalid_engine_health/);
assert.equal(called,false,'invalid query never reaches the network');
''')


def test_engine_health_panel_controller_requires_explicit_open_and_fences_old_responses():
    node(r'''
import assert from 'node:assert/strict';
import {createEngineHealthController} from './frontend/assets/views/collaboration/engine-health.js';
const empty={selected:null,proposals:[],exclusions:[]}, proposal={node_id:'node-a',account_ref:'pa_123',family:'agy',observation_revision:'1',observation_digest:'a'.repeat(64),policy_priority:1,held_slots:0,capacity:1,received_s:100,quota_state:'ok',unknown_quota_acknowledged:false};
let calls=[], release=[];const controller=createEngineHealthController({read:(query,{signal}={})=>{calls.push({query,signal});return new Promise(resolve=>release.push(resolve));}});
controller.updateWorkflow({workflow_id:'wf',revision:4,workspace_id:'ws',definition_digest:'b'.repeat(64),steps:[{step_key:'review',generation:2}]});
assert.equal(calls.length,0,'mount/update cannot read health');
const first=controller.open('review');assert.equal(calls.length,1);
await controller.close();release.shift()({selected:proposal,proposals:[proposal],exclusions:[]});await first;
assert.equal(controller.getState().status,'closed','late closed response is discarded');
const second=controller.open('review');assert.equal(calls.length,2);
controller.suspend();release.shift()(empty);await second;
assert.equal(controller.getState().status,'closed','suspend erases an in-flight explanation');
controller.resume();assert.equal(calls.length,2,'resume never automatically requests');
const third=controller.open('review');assert.equal(calls.length,3);
controller.updateWorkflow({workflow_id:'wf',revision:5,workspace_id:'ws',definition_digest:'b'.repeat(64),steps:[{step_key:'review',generation:3}]});
release.shift()({selected:proposal,proposals:[proposal],exclusions:[]});await third;
assert.equal(controller.getState().status,'closed','workflow revision/generation change fences results');
const fourth=controller.open('review');assert.equal(calls.length,4);release.shift()({selected:null,proposals:[],exclusions:[{node_id:null,account_ref:null,reason_code:'owner_forbidden'}]});await fourth;
assert.equal(controller.getState().status,'ready');assert.equal(controller.getState().explanation.exclusions.length,1);
controller.dispose();assert.equal(controller.getState().explanation,null);
''')


def test_engine_health_real_chrome_panel_and_mobile_layout():
    import os
    from functools import partial
    from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    if not os.environ.get('FLEET_PLAYWRIGHT_MODULE'):
        pytest.skip('Set FLEET_PLAYWRIGHT_MODULE for engine health Chrome acceptance')
    handler = partial(SimpleHTTPRequestHandler, directory=str(ROOT / 'frontend'))
    server = ThreadingHTTPServer(('127.0.0.1', 0), handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        result = subprocess.run(['node', str(ROOT / 'tests/fixtures/frontend/engine_health_browser.cjs'),
            f'http://127.0.0.1:{server.server_port}'], cwd=ROOT,
            env={**os.environ, 'FLEET_BROWSER_CHANNEL': os.environ.get('FLEET_BROWSER_CHANNEL', 'chrome')},
            text=True, capture_output=True, timeout=150, check=False)
        assert result.returncode == 0, result.stdout + result.stderr
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)
