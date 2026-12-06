"""Explicit notification setup, durable write barriers, and owner lifecycle."""
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
from threading import Thread

import pytest

ROOT = Path(__file__).resolve().parents[1]


def node(source):
    result = subprocess.run(['node', '--input-type=module'], input=source, cwd=ROOT,
        text=True, capture_output=True, timeout=30, check=False)
    assert result.returncode == 0, result.stdout + result.stderr


COMMON = r"""
import assert from 'node:assert/strict';
import {createWorkbenchNotificationsController} from './frontend/assets/views/workbench/notifications-controller.js';
const owner='owner@example.test', id='nd_'+'1'.repeat(32);
const point=Buffer.from('046b17d1f2e12c4247f8bce6e563a440f277037d812deb33a0f4a13945d898c2964fe342e2fe1a7f9b8ee7eb4a7c0f9e162bce33576b315ececbb6406837bf51f5','hex').toString('base64url');
const secret={endpoint:'https://push.example.test/PRIVATE-ENDPOINT',keys:{p256dh:point,auth:Buffer.alloc(16,97).toString('base64url')}};
const prefs={enabled:false,preview:false,notice_classes:['platform_failed'],muted_sources:[],quiet_enabled:false,
 quiet_start_minute:1320,quiet_end_minute:480,timezone:'UTC'};
function setup({fail,existing=false,heldSubscription=false,initial=null,durable=true}={}) {
 let pending=initial, metadata=existing?{device_id:id,revision:'1',enabled:true,created_s:1,updated_s:1}:null;
 let revision='0', release; const calls=[], browserCalls=[],identity=new AbortController();
 const journal={status:()=>({durable,revoked:false}),subscribe(){return()=>{};},
   async readPending(){return {ok:true,operation:pending,durable};},async reserve(intent){if(pending&&pending.state!=='confirmed')return {ok:false,dispatch:false,operation:pending};pending={...intent,state:'pending',proof:null};return {ok:true,dispatch:true,operation:pending};},
   async recordLookup(token,state,proof=null){if(pending?.clientToken!==token)return {ok:false};pending={...pending,state,proof};return {ok:true,operation:pending};},suspend(){},resume(){},dispose(){},clearAccount(){}};
 const browser={snapshot:()=>({supported:true,permission:'granted',registered:true}),async prepare(){browserCalls.push('prepare');return this.snapshot();},subscribe(){browserCalls.push('subscribe');return heldSubscription?new Promise(resolve=>{release=resolve;}):Promise.resolve(secret);}};
 const check=(kind,options)=>{assert.equal(options.accountId,owner);assert.ok(options.signal);calls.push({kind});};
 const api={async getWorkbenchNotificationCapabilities(options){check('caps',options);return {enabled:true,dispatch_enabled:true,public_key:point};},
   async getWorkbenchNotificationPreferences(options){check('prefs',options);return {owner_id:owner,revision,...prefs};},
   async listWorkbenchNotificationDevices(options){check('devices',options);return {devices:metadata?[metadata]:[]};},
   async bindWorkbenchNotificationDevice(device,body,options){check('bind',options);assert.equal(device,id);assert.equal(body.subscription.endpoint,secret.endpoint);if(fail)throw Object.assign(new Error('PRIVATE PROVIDER TEXT'),{status:fail,code:fail===409?'notification_subscription_conflict':'unavailable'});metadata={device_id:id,revision:String(BigInt(body.expected_revision||'0')+1n),enabled:true,created_s:1,updated_s:2};return {device:metadata,replayed:false};},
   async revokeWorkbenchNotificationDevice(device,body,options){check('revoke',options);metadata={...metadata,revision:String(BigInt(body.expected_revision)+1n),enabled:false,updated_s:3};return {device:metadata,replayed:false};},
   async saveWorkbenchNotificationPreferences(body,options){check('save',options);revision=String(BigInt(body.expected_revision)+1n);Object.assign(prefs,body.preferences);return {preferences:{owner_id:owner,revision,...body.preferences},replayed:false};},
   async lookupWorkbenchNotificationOperation(token,options){check('lookup',options);assert.equal(token,pending.clientToken);throw Object.assign(new Error('PRIVATE LOOKUP'),{status:404});}};
 const controller=createWorkbenchNotificationsController({api,identity:{accountId:owner,signal:identity.signal},journal,browser,
   deviceStore:{async resolve(){return id;},dispose(){}}});
 return {controller,calls,browserCalls,identity,journal,get pending(){return pending;},release(){release(secret);}};
}
"""


def test_browser_permission_and_subscription_start_synchronously_and_never_unsubscribe():
    node(r"""
import assert from 'node:assert/strict';
import {createWorkbenchNotificationsBrowser} from './frontend/assets/views/workbench/notifications-browser.js';
const calls=[];let grant, activate;
const worker={state:'activated'},registration={active:worker,pushManager:{subscribe(options){calls.push(['subscribe',options]);return Promise.resolve({toJSON:()=>({endpoint:'private',keys:{}})});}}};
const Notification={permission:'default',requestPermission(){calls.push(['permission']);return new Promise(resolve=>{grant=()=>{this.permission='granted';resolve('granted');};});}};
const browser=createWorkbenchNotificationsBrowser({Notification,navigator:{serviceWorker:{register(url,options){calls.push(['register',url,options]);return Promise.resolve(registration);}}},isSecureContext:true,PushManager:function(){}});
assert.equal(browser.snapshot().registered,false);assert.deepEqual(calls,[]);
const preparing=browser.prepare();assert.deepEqual(calls,[['permission']],'permission starts in the caller turn');
grant();await preparing;assert.deepEqual(calls[1],['register','/workbench-notification-sw.js',{scope:'/workbench',type:'module',updateViaCache:'none'}]);
const pending=browser.subscribe('BAE');assert.equal(calls.at(-1)[0],'subscribe','subscribe starts before the first await');await pending;
assert.equal(calls.at(-1)[1].userVisibleOnly,true);assert.deepEqual([...calls.at(-1)[1].applicationServerKey],[4,1]);
await browser.prepare();assert.equal(calls.filter(c=>c[0]==='register').length,1,'duplicate click reuses the explicit registration');
const denied=createWorkbenchNotificationsBrowser({Notification:{permission:'denied',requestPermission(){throw Error('must not ask again');}},navigator:{serviceWorker:{register(){throw Error('must not register');}}},isSecureContext:true,PushManager:function(){}});
await denied.prepare();assert.equal(denied.snapshot().permission,'denied');assert.equal(denied.snapshot().registered,false);
const revoke=new AbortController();let approve,registrations=0;
const stale=createWorkbenchNotificationsBrowser({Notification:{permission:'default',requestPermission(){return new Promise(resolve=>{approve=resolve;});}},navigator:{serviceWorker:{register(){registrations++;}}},isSecureContext:true,PushManager:function(){}});
const late=stale.prepare({signal:revoke.signal});revoke.abort();approve('granted');await assert.rejects(()=>late);assert.equal(registrations,0,'late permission must not register after identity loss');
""")


def test_mount_and_resume_are_read_only_and_explicit_bind_does_not_save_preferences():
    node(COMMON + r"""
const x=setup();await x.controller.mount();
assert.deepEqual(x.calls.map(c=>c.kind),['caps','prefs','devices']);assert.deepEqual(x.browserCalls,[]);
const promise=x.controller.subscribeAndBind();assert.deepEqual(x.browserCalls,['subscribe'],'subscribe occurs directly in user handler');await promise;
assert.equal(x.calls.filter(c=>c.kind==='bind').length,1);assert.equal(x.calls.filter(c=>c.kind==='save').length,0);
assert.equal(x.controller.getState().device.revision,'1');assert.equal(x.pending.state,'confirmed');
assert.ok(!JSON.stringify(x.controller.getState()).includes('PRIVATE-ENDPOINT'));
assert.ok(!JSON.stringify(x.pending).includes('PRIVATE-ENDPOINT'));assert.ok(!JSON.stringify(x.pending).includes('p256dh'));
x.controller.suspend();await x.controller.resume();assert.equal(x.calls.filter(c=>c.kind==='bind').length,1);assert.deepEqual(x.browserCalls,['subscribe']);
await x.controller.revoke();assert.equal(x.controller.getState().device.enabled,false);assert.deepEqual(x.browserCalls,['subscribe']);x.controller.dispose();
""")


@pytest.mark.parametrize('status', [409, 503])
def test_failed_bind_keeps_original_token_barrier_and_never_retries_or_discards(status):
    node(COMMON + f'const x=setup({{fail:{status}}});' + r"""
await x.controller.mount();await x.controller.subscribeAndBind();
const token=x.pending.clientToken;assert.equal(x.pending.state,'pending');
await x.controller.recover();assert.equal(x.pending.state,'not_found');assert.equal(x.pending.clientToken,token);
await x.controller.subscribeAndBind();await x.controller.save(prefs);await x.controller.revoke();
assert.equal(x.calls.filter(c=>['bind','save','revoke'].includes(c.kind)).length,1);
assert.equal(x.browserCalls.filter(c=>c==='subscribe').length,1,'barrier precedes browser subscription');
assert.ok(!JSON.stringify(x.controller.getState()).includes('PRIVATE'));assert.equal(x.controller.discard,undefined);x.controller.dispose();
""")


def test_late_subscription_and_identity_replacement_never_dispatch_or_keep_owner_data():
    node(COMMON + r"""
const x=setup({heldSubscription:true});await x.controller.mount();
const late=x.controller.subscribeAndBind();assert.deepEqual(x.browserCalls,['subscribe']);x.identity.abort();x.release();await late;
assert.equal(x.calls.filter(c=>c.kind==='bind').length,0);assert.equal(x.pending,null);
assert.equal(x.controller.getState().preferences,null);assert.equal(x.controller.getState().device,null);
assert.equal(x.controller.getState().revoked,true);assert.ok(!JSON.stringify(x.controller.getState()).includes(owner));x.controller.dispose();
""")


def test_storage_unavailable_blocks_browser_subscription_and_all_server_mutations():
    node(COMMON + r"""
const x=setup({durable:false});await x.controller.mount();await x.controller.subscribeAndBind();await x.controller.save(prefs);
assert.deepEqual(x.browserCalls,[]);assert.ok(x.calls.every(c=>['caps','prefs','devices'].includes(c.kind)));x.controller.dispose();
""")


def test_owner_precondition_failure_revokes_visible_state_and_never_shows_raw_error():
    node(COMMON + r"""
const x=setup();await x.controller.mount();
x.controller.dispose();
const identity=new AbortController();let cleared=0;
const journal={status:()=>({durable:true,revoked:false}),subscribe(){return()=>{};},readPending:async()=>({ok:true,operation:null}),clearAccount(){cleared++;},dispose(){}};
const controller=createWorkbenchNotificationsController({identity:{accountId:owner,signal:identity.signal},journal,
 deviceStore:{dispose(){}},browser:{snapshot:()=>({supported:true,permission:'granted',registered:true})},api:{getWorkbenchNotificationCapabilities(){throw Object.assign(Error('PRIVATE OPERATOR'),{status:409,code:'notification_identity_changed'});}}});
await controller.mount();assert.equal(controller.getState().revoked,true);assert.equal(controller.getState().preferences,null);assert.equal(cleared,1);
assert.ok(!JSON.stringify(controller.getState()).includes('PRIVATE'));controller.dispose();
""")


def test_identity_abort_while_suspended_clears_public_state_immediately():
    node(COMMON + r"""
const x=setup();await x.controller.mount();x.controller.suspend();x.identity.abort();
assert.equal(x.controller.getState().revoked,true);assert.equal(x.controller.getState().preferences,null);assert.equal(x.controller.getState().deviceId,null);
await x.controller.resume();assert.equal(x.calls.filter(c=>c.kind==='caps').length,1);x.controller.dispose();
""")


def test_preference_edit_revision_conflict_never_overwrites_new_server_snapshot():
    node(COMMON + r"""
const x=setup();await x.controller.mount();await x.controller.save({...prefs,preview:true},{expectedRevision:'2'});
assert.equal(x.calls.filter(c=>c.kind==='save').length,0);assert.equal(x.pending,null);
assert.match(x.controller.getState().error,/编辑期间/);x.controller.dispose();
""")


def test_device_nonce_timeout_blocked_and_late_open_close_without_dispatch():
    node(r"""
import assert from 'node:assert/strict';
import {createWorkbenchNotificationDeviceStore as create} from './frontend/assets/views/workbench/notifications-device.js';
for(const mode of ['timeout','blocked']){
 let open,closed=0;
 const indexedDB={open(){open={};return open;}};
 const store=create({apiOrigin:'https://fleet.test/api/',accountId:'owner',indexedDB,timeoutMs:10});
 const result=store.resolve();if(mode==='blocked')open.onblocked();
 await assert.rejects(()=>result,/notification_device_storage_unavailable/);
 open.result={close(){closed++;}};open.onsuccess();assert.equal(closed,1,'late successful DB open is always closed');store.dispose();
}
let call=0;const unavailable=create({apiOrigin:'https://fleet.test/api',accountId:'owner',indexedDB:{open(){call++;throw Error('PRIVATE STORAGE');}}});
await assert.rejects(()=>unavailable.resolve(),/notification_device_storage_unavailable/);assert.equal(call,1);unavailable.dispose();
""")


class Handler(SimpleHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_GET(self):
        if self.path.startswith('/__notifications_ui__'):
            content = b'<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Notification UI acceptance</title><body><main id="target"></main></body></html>'
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Content-Length', str(len(content)))
            self.end_headers()
            self.wfile.write(content)
            return
        super().do_GET()


def test_notification_settings_real_chrome_identity_barrier_and_mobile_layout(tmp_path):
    if not os.environ.get('FLEET_PLAYWRIGHT_MODULE'):
        pytest.skip('Set FLEET_PLAYWRIGHT_MODULE for real Chrome notification settings acceptance')
    server = ThreadingHTTPServer(('127.0.0.1', 0), partial(Handler, directory=str(ROOT / 'frontend')))
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        result = subprocess.run(['node', str(ROOT / 'tests/fixtures/frontend/workbench_notifications_ui.cjs'),
            f'http://127.0.0.1:{server.server_port}'], cwd=ROOT,
            env={**os.environ, 'FLEET_NOTIFICATION_UI_EVIDENCE': str(tmp_path / 'notifications-ui')},
            text=True, capture_output=True, timeout=120, check=False)
        assert result.returncode == 0, result.stdout + result.stderr
        report = json.loads(result.stdout.strip().splitlines()[-1])
        assert report['browser'] == 'chrome'
        assert report['automatic_posts'] == 0
        assert report['viewport_widths'] == [1440, 390]
        assert report['nonce_cas'] is True
        assert report['module_worker_activated'] is True
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
