"""Notification browser contracts, secret-free intent recovery and pure SW events."""
from pathlib import Path
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import subprocess
from threading import Thread

import pytest

ROOT = Path(__file__).resolve().parents[1]


def node(source):
    result = subprocess.run(['node', '--input-type=module'], input=source, cwd=ROOT,
        text=True, capture_output=True, timeout=25, check=False)
    assert result.returncode == 0, result.stdout + result.stderr


COMMON = r"""
import assert from 'node:assert/strict';
const owner='owner@example.test',device='nd_'+'1'.repeat(32),digest='a'.repeat(64);
const prefs={enabled:true,preview:false,notice_classes:['platform_failed'],muted_sources:[],
  quiet_enabled:false,quiet_start_minute:1320,quiet_end_minute:480,timezone:'UTC'};
const metadata={device_id:device,revision:'1',enabled:true,created_s:1,updated_s:2};
const encode=value=>Buffer.from(value).toString('base64url');
const point=Buffer.from('046b17d1f2e12c4247f8bce6e563a440f277037d812deb33a0f4a13945d898c2964fe342e2fe1a7f9b8ee7eb4a7c0f9e162bce33576b315ececbb6406837bf51f5','hex');
const subscription={endpoint:'https://push.example.test/PRIVATE-ENDPOINT',keys:{p256dh:encode(point),auth:encode(Buffer.alloc(16,97))}};
const intent={kind:'bind',deviceId:device,clientToken:'原操作 / token?%',expectedRevision:null,requestDigest:digest,createdAt:2000};
"""


def test_notification_contracts_reject_extra_secrets_confused_types_and_receipts():
    node(COMMON + r"""
const c=await import('./frontend/assets/api/workbench-notification-contracts.js');
assert.equal(c.parseNotificationCapabilities({enabled:true,dispatch_enabled:true,public_key:encode(point)}).public_key,encode(point));
assert.equal(c.parseNotificationPreferences({owner_id:owner,revision:'0',...prefs},owner).owner_id,owner);
assert.equal(c.parseNotificationDevices({devices:[metadata]}).devices.length,1);
assert.equal(c.parseNotificationReceipt({device:metadata,replayed:true},intent).device.device_id,device);
assert.equal(c.notificationBindBody({client_token:intent.clientToken,expected_revision:null,subscription}).subscription.endpoint,subscription.endpoint);
for(const value of [{enabled:true,dispatch_enabled:false,public_key:encode(point)},
  {enabled:1,dispatch_enabled:false,public_key:null},{enabled:true,dispatch_enabled:true,public_key:'bad'},
  {enabled:true,dispatch_enabled:false,public_key:null,endpoint:'PRIVATE'}])assert.throws(()=>c.parseNotificationCapabilities(value));
for(const value of [{owner_id:'foreign',revision:'0',...prefs},{owner_id:owner,revision:0,...prefs},
  {owner_id:owner,revision:'0',...prefs,auth:'PRIVATE'},{owner_id:owner,revision:'0',...prefs,enabled:'true'},
  {owner_id:owner,revision:'0',...prefs,notice_classes:['platform_failed','platform_failed']},
  {owner_id:owner,revision:'0',...prefs,muted_sources:['source-id']},
  {owner_id:owner,revision:'0',...prefs,timezone:'PRIVATE/MISSING'}])assert.throws(()=>c.parseNotificationPreferences(value,owner));
for(const value of [{devices:[{...metadata,endpoint:'PRIVATE'}]}, {devices:[metadata,metadata]},
  {devices:Array(17).fill(metadata)},{devices:[{...metadata,revision:'9007199254740992'}]}])assert.throws(()=>c.parseNotificationDevices(value));
for(const value of [{device:{...metadata,device_id:'nd_'+'2'.repeat(32)},replayed:true},
  {device:{...metadata,revision:'2'},replayed:true},{device:{...metadata,enabled:false},replayed:true},
  {device:metadata,replayed:1},{device:metadata,subscription}])assert.throws(()=>c.parseNotificationReceipt(value,intent));
assert.throws(()=>c.notificationRevokeBody({client_token:'token',expected_revision:'0'}));
assert.throws(()=>c.notificationBindBody({client_token:' token',expected_revision:null,subscription}));
assert.throws(()=>c.notificationBindBody({client_token:'token',expected_revision:null,subscription:{...subscription,expirationTime:null}}));
const a=await c.notificationRequestDigest('bind',{client_token:'token',expected_revision:null,subscription});
const b=await c.notificationRequestDigest('bind',{subscription:{keys:{auth:subscription.keys.auth,p256dh:subscription.keys.p256dh},endpoint:subscription.endpoint},expected_revision:null,client_token:'token'});
assert.equal(a,b);assert.match(a,/^[a-f0-9]{64}$/);
assert.notEqual(a,await c.notificationRequestDigest('bind',{client_token:'new',expected_revision:null,subscription}));
""")


def test_notification_client_uses_original_request_channel_and_get_only_lookup():
    node(COMMON + r"""
globalThis.window={FleetConfig:{apiBaseUrl:'/api'},location:{href:'https://fleet.test/workbench',origin:'https://fleet.test'},sessionStorage:{getItem(){return 'fixture-access';}}};
const calls=[];let response={enabled:true,dispatch_enabled:false,public_key:null};
globalThis.fetch=async(url,options)=>{calls.push({url,options});return {ok:true,status:200,headers:{get(){return null;}},json:async()=>response};};
    const api=await import('./frontend/assets/api/client.js');
await api.getWorkbenchNotificationCapabilities({accountId:owner});
response={owner_id:owner,revision:'0',...prefs};await api.getWorkbenchNotificationPreferences({accountId:owner});
response={devices:[metadata]};await api.listWorkbenchNotificationDevices({accountId:owner});
response={device:metadata,replayed:false};await api.bindWorkbenchNotificationDevice(device,{client_token:intent.clientToken,expected_revision:null,subscription},{accountId:owner});
response={device:metadata,replayed:true};await api.lookupWorkbenchNotificationOperation(intent.clientToken,{intent,accountId:owner});
assert.equal(calls[0].url,'/api/workbench/notification-capabilities');
assert.equal(calls[3].options.method,'POST');assert.deepEqual(JSON.parse(calls[3].options.body),{client_token:intent.clientToken,expected_revision:null,subscription});
assert.equal(calls[4].options.method,'GET');assert.equal(new URL(calls[4].url,window.location.href).searchParams.get('client_token'),intent.clientToken);
assert.equal(calls.filter(x=>x.options.method==='POST').length,1);
assert.ok(calls.every(x=>x.options.cache==='no-store'&&x.options.headers['X-Access-Token']==='fixture-access'&&x.options.headers['X-Expected-Operator']===owner));
const before=calls.length;await assert.rejects(()=>api.bindWorkbenchNotificationDevice('../PRIVATE',{}));assert.equal(calls.length,before);
""")


def test_notification_intents_never_accept_secret_or_restore_payloads():
    node(COMMON + r"""
const c=await import('./frontend/assets/api/workbench-notification-contracts.js');
const j=await import('./frontend/assets/views/workbench/notification-journal.js');
assert.deepEqual(c.parseNotificationIntent(intent),intent);
for(const extra of [{subscription},{endpoint:'PRIVATE'},{keys:subscription.keys},{preferences:prefs},{auth:'PRIVATE'},{owner_id:owner}])
  assert.throws(()=>c.parseNotificationIntent({...intent,...extra}));
assert.throws(()=>c.parseNotificationIntent({...intent,kind:'approve'}));
assert.throws(()=>c.parseNotificationIntent({...intent,requestDigest:'endpoint'}));
const journal=j.createWorkbenchNotificationJournal({apiOrigin:'https://fleet.test/api',accountId:owner,indexedDB:null,storage:null});
const reserved=await journal.reserve(intent);assert.equal(reserved.dispatch,false);assert.equal(reserved.durable,false);
assert.equal(journal.status().durable,false);journal.dispose();
""")


def test_notification_recovery_is_get_only_and_fences_revoked_late_results():
    node(COMMON + r"""
const {createWorkbenchNotificationRecovery}=await import('./frontend/assets/views/workbench/notification-journal.js');
let calls=0,recorded=[],release,revoked=false;
const journal={status:()=>({revoked}),readPending:async()=>({operation:intent}),recordLookup:async(...args)=>recorded.push(args),subscribe(){return()=>{};}};
const identity=new AbortController();
const api={lookupWorkbenchNotificationOperation:async(token,options)=>{calls++;assert.equal(token,intent.clientToken);assert.deepEqual(options.intent,intent);return new Promise(resolve=>release=resolve);},bindWorkbenchNotificationDevice(){throw Error('business POST');}};
const recovery=createWorkbenchNotificationRecovery({api,journal,accountId:owner,identitySignal:identity.signal});
const pending=recovery.recover();while(!release)await new Promise(resolve=>setTimeout(resolve,0));identity.abort();release({device:metadata,replayed:true});await pending;
assert.equal(calls,1);assert.deepEqual(recorded,[]);await recovery.resume();assert.equal(calls,1);recovery.dispose();
const errors=createWorkbenchNotificationRecovery({api:{async lookupWorkbenchNotificationOperation(){throw {status:404};}},journal,accountId:owner});
await errors.recover();assert.equal(recorded[0][1],'not_found');errors.dispose();
""")


def test_notification_service_worker_only_shows_fixed_generic_and_same_origin_inbox():
    node(COMMON + r"""
const listeners={},shown=[],opened=[],navigated=[];
const client={url:'https://fleet.test/workbench',async focus(){return this;},async navigate(url){navigated.push(url);return this;}};
globalThis.self={location:{origin:'https://fleet.test'},registration:{async showNotification(title,options){shown.push({title,options});}},
  clients:{async matchAll(){return [client];},async openWindow(url){opened.push(url);}},addEventListener(name,fn){listeners[name]=fn;}};
globalThis.fetch=()=>{throw Error('SW network');};
await import('./frontend/workbench-notification-sw.js');
const payload={schema_version:1,notification_id:'ntf_'+'1'.repeat(32),item_id:'wbi_'+'2'.repeat(32),title:'Agent Fleet',body:'平台执行失败',url:'/workbench?inbox=wbi_'+'2'.repeat(32)};
async function push(data){let task;listeners.push({data:{text:()=>JSON.stringify(data)},waitUntil(value){task=value;}});await task;}
await push(payload);await push(payload);assert.equal(shown.length,2);assert.equal(shown[0].options.tag,shown[1].options.tag);
assert.equal(shown[0].options.renotify,false);assert.equal(shown[0].options.body,'有一项工作需要处理，登录后查看最新状态。');
assert.deepEqual(shown[0].options.data,{url:payload.url});assert.equal(shown[0].options.actions,undefined);
for(const bad of [{...payload,url:'https://evil.test/'},{...payload,url:'//evil.test/workbench'},
  {...payload,url:payload.url+'&approve=1'},{...payload,title:'PRIVATE'},{...payload,body:'PRIVATE PROMPT'},
  {...payload,auth:'PRIVATE'},{...payload,schema_version:'1'}])await push(bad);
assert.equal(shown.length,2);
let task,closed=false;listeners.notificationclick({notification:{data:{url:payload.url},close(){closed=true;}},waitUntil(value){task=value;}});await task;
assert.equal(closed,true);assert.deepEqual(navigated,['https://fleet.test'+payload.url]);assert.deepEqual(opened,[]);
listeners.notificationclick({notification:{data:{url:'https://evil.test/'},close(){}},waitUntil(value){task=value;}});await task;assert.equal(navigated.length,1);
""")


def test_notification_client_all_mutations_check_original_shapes_and_expected_owner():
    node(COMMON + r"""
globalThis.window={FleetConfig:{apiBaseUrl:'/api'},location:{href:'https://fleet.test/workbench',origin:'https://fleet.test'},sessionStorage:{getItem(){return null;}}};
let calls=[],reply={device:{...metadata,revision:'2',enabled:false},replayed:false};
globalThis.fetch=async(url,options)=>{calls.push({url,options});return {ok:true,status:200,headers:{get(){return null;}},json:async()=>reply};};
const api=await import('./frontend/assets/api/client.js');
await api.revokeWorkbenchNotificationDevice(device,{client_token:'revoke',expected_revision:'1'},{accountId:owner});
assert.equal(calls[0].url,'/api/workbench/notification-devices/'+device+'/revoke');
reply={preferences:{owner_id:owner,revision:'1',...prefs},replayed:false};
await api.saveWorkbenchNotificationPreferences({client_token:'save',expected_revision:'0',preferences:prefs},{accountId:owner});
assert.equal(calls[1].url,'/api/workbench/notification-preferences');
assert.deepEqual(JSON.parse(calls[1].options.body),{client_token:'save',expected_revision:'0',preferences:prefs});
reply={preferences:{owner_id:owner,revision:'1',...prefs,preview:true},replayed:false};
await assert.rejects(()=>api.saveWorkbenchNotificationPreferences({client_token:'save',expected_revision:'0',preferences:prefs},{accountId:owner}));
reply={preferences:{owner_id:'foreign',revision:'1',...prefs},replayed:true};
await assert.rejects(()=>api.lookupWorkbenchNotificationOperation('save',{accountId:owner,intent:{...intent,kind:'preferences',deviceId:null,clientToken:'save',expectedRevision:'0'}}));
const count=calls.length;
for(const body of [{client_token:'save',expected_revision:'0',preferences:{...prefs,owner_id:owner}},
  {client_token:'save',expected_revision:'0',preferences:{...prefs,quiet_enabled:true,quiet_start_minute:0,quiet_end_minute:0}}])
  await assert.rejects(()=>api.saveWorkbenchNotificationPreferences(body,{accountId:owner}));
assert.equal(calls.length,count);
""")


def test_notification_client_requires_expected_owner_before_fetch_for_every_route():
    node(COMMON + r"""
globalThis.window={FleetConfig:{apiBaseUrl:'/api'},location:{href:'https://fleet.test/workbench',origin:'https://fleet.test'},sessionStorage:{getItem(){return null;}}};
let calls=0;globalThis.fetch=async()=>{calls++;throw Error('unexpected fetch');};
const api=await import('./frontend/assets/api/client.js');
for(const accountId of [undefined,null,'','\nowner',42]) {
 const options={accountId};
 for(const run of [()=>api.getWorkbenchNotificationCapabilities(options),()=>api.getWorkbenchNotificationPreferences(options),
  ()=>api.listWorkbenchNotificationDevices(options),()=>api.bindWorkbenchNotificationDevice(device,{client_token:'bind',expected_revision:null,subscription},options),
  ()=>api.revokeWorkbenchNotificationDevice(device,{client_token:'revoke',expected_revision:'1'},options),
  ()=>api.saveWorkbenchNotificationPreferences({client_token:'save',expected_revision:'0',preferences:prefs},options),
  ()=>api.lookupWorkbenchNotificationOperation(intent.clientToken,{...options,intent})])await assert.rejects(run);
}
assert.equal(calls,0);
""")


def test_notification_preference_recovery_binds_stored_digest_to_original_receipt():
    node(COMMON + r"""
const c=await import('./frontend/assets/api/workbench-notification-contracts.js');
const {createWorkbenchNotificationRecovery}=await import('./frontend/assets/views/workbench/notification-journal.js');
const frozen={kind:'preferences',deviceId:null,clientToken:'frozen',expectedRevision:'0',
 requestDigest:await c.notificationRequestDigest('preferences',{client_token:'frozen',expected_revision:'0',preferences:prefs}),createdAt:1000};
let records=[];
const journal={status:()=>({revoked:false}),readPending:async()=>({operation:frozen}),subscribe(){return()=>{};},recordLookup:async(...args)=>records.push(args)};
const recovery=createWorkbenchNotificationRecovery({journal,accountId:owner,api:{async lookupWorkbenchNotificationOperation(){
 return {preferences:{owner_id:owner,revision:'1',...prefs,preview:true},replayed:true};}}});
await recovery.recover();assert.equal(records[0][1],'unavailable','a different preference snapshot cannot confirm a frozen digest');recovery.dispose();
""")


def test_notification_recovery_does_not_publish_a_failed_journal_confirmation():
    node(COMMON + r"""
const {createWorkbenchNotificationRecovery}=await import('./frontend/assets/views/workbench/notification-journal.js');
let changes=[];
const journal={status:()=>({revoked:false}),readPending:async()=>({operation:intent}),subscribe(){return()=>{};},recordLookup:async()=>({ok:false,durable:false})};
const recovery=createWorkbenchNotificationRecovery({journal,accountId:owner,onChange:value=>changes.push(value),
 api:{async lookupWorkbenchNotificationOperation(){return {device:metadata,replayed:true};}}});
await recovery.recover();assert.deepEqual(changes,[]);recovery.dispose();
""")


class Handler(SimpleHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_GET(self):
        if self.path.startswith('/__notification_journal__'):
            content = b'<!doctype html><meta charset="utf-8"><title>Notification journal</title><main></main>'
        elif self.path.startswith('/__notification_receipt__?'):
            content = json.dumps({'device': {'device_id': 'nd_' + '1' * 32, 'revision': '1',
                'enabled': True, 'created_s': 1, 'updated_s': 2}, 'replayed': True}).encode('utf-8')
        else:
            return super().do_GET()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json' if 'receipt' in self.path else 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(content)))
        self.end_headers()
        self.wfile.write(content)


def test_notification_journal_real_chrome_reload_cas_purge_and_fail_closed(tmp_path):
    if not os.environ.get('FLEET_PLAYWRIGHT_MODULE'):
        pytest.skip('Set FLEET_PLAYWRIGHT_MODULE for real Chrome notification IndexedDB acceptance')
    server = ThreadingHTTPServer(('127.0.0.1', 0), partial(Handler, directory=str(ROOT)))
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        result = subprocess.run(['node', str(ROOT / 'tests/fixtures/frontend/workbench_notifications_journal.cjs'),
            f'http://127.0.0.1:{server.server_port}'], cwd=ROOT, env={**os.environ,
                'FLEET_NOTIFICATION_EVIDENCE': str(tmp_path / 'notification-evidence')},
            text=True, capture_output=True, timeout=90, check=False)
        assert result.returncode == 0, result.stdout + result.stderr
        report = json.loads(result.stdout.strip().splitlines()[-1])
        assert report['business_posts'] == 0 and report['receipt_gets'] == 1
        assert report['purged'] is True and report['browser'] == 'chrome'
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
