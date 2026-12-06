"""W4b bounded panes, scoped composers and real installed-Chrome acceptance."""
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import subprocess
from threading import Thread

import pytest


ROOT = Path(__file__).resolve().parents[1]


def node(source):
    result = subprocess.run(['node', '--input-type=module'], input=source,
        cwd=ROOT, text=True, capture_output=True, timeout=30, check=False)
    assert result.returncode == 0, result.stdout + result.stderr


def test_workbench_buffer_is_bounded_in_both_history_directions():
    node(r"""
import assert from 'node:assert/strict';
import {boundWorkbenchEvents,mergeWorkbenchEvents} from './frontend/assets/views/workbench/reader.js';
const event=n=>({cursor:String(n),session_id:'s',kind:'user_message',payload:{text:'x'.repeat(100)}});
const all=Array.from({length:1500},(_,i)=>event(i+1));
const tail=boundWorkbenchEvents(all);assert.equal(tail.events.length,500);assert.equal(tail.events[0].cursor,'1001');assert.equal(tail.trimmed,true);
const older=mergeWorkbenchEvents(tail.events,all.slice(900,1001),{older:true});
assert.equal(older.events.length,500);assert.equal(older.events[0].cursor,'901');assert.equal(older.events.at(-1).cursor,'1400');
const huge=boundWorkbenchEvents(Array.from({length:100},(_,i)=>({...event(i+1),payload:{text:'😀'.repeat(40000)}})));
assert.ok(huge.bytes<=1048576);assert.ok(huge.events.length<100);assert.equal(huge.trimmed,true);
const overwrite=mergeWorkbenchEvents([event(1)],[{...event(1),payload:{text:'new'}}]);
assert.equal(overwrite.events.length,1);assert.equal(overwrite.events[0].payload.text,'new');
""")


def test_workbench_composer_freezes_and_never_replays_unknown_operations():
    node(r"""
import assert from 'node:assert/strict';
import {createWorkbenchComposer} from './frontend/assets/views/workbench/composer.js';
import {createWorkbenchJournal} from './frontend/assets/views/workbench/journal.js';
import {createWorkbenchScope} from './frontend/assets/views/workbench/scope.js';
const ref={kind:'native',id:'wb1_'+'N'.repeat(64)};
const journal=createWorkbenchJournal({scope:createWorkbenchScope({apiOrigin:'https://fleet.test/api',accountId:null,ref}),indexedDB:null,storage:null});
let posts=[],release;const composer=createWorkbenchComposer({ref,journal,send:async operation=>{posts.push(operation);throw {status:0,code:'network_error'};}});
await composer.mount();composer.updateAuthority({canSend:true});await composer.setDraft('Original');
await composer.submit();assert.equal(posts.length,1);assert.equal(posts[0].payload.text,'Original');
const first=posts[0];assert.ok(Object.isFrozen(first.payload));assert.equal(composer.getState().operations[0].recoveryState,'unknown_unsupported');
await composer.setDraft('Later draft');await composer.submit();composer.suspend();await composer.resume();
assert.equal(posts.length,1,'reload/resume/changed draft never repost unknown');
assert.equal((await journal.readOperations()).operations[0].payload.client_token,first.payload.client_token);
assert.equal((await journal.readOperations()).operations[0].payload.text,'Original');
assert.equal((await journal.readDraft()).text,'Later draft');composer.dispose();journal.dispose();

const j2=createWorkbenchJournal({scope:createWorkbenchScope({apiOrigin:'https://fleet.test/api',accountId:null,ref}),indexedDB:null,storage:null});
const identity=new AbortController();const delayed=createWorkbenchComposer({ref,journal:j2,identitySignal:identity.signal,send:()=>new Promise(resolve=>{release=resolve;})});
await delayed.mount();delayed.updateAuthority({canSend:true});await delayed.setDraft('Sensitive');const sending=delayed.submit();
while(!release)await new Promise(resolve=>setTimeout(resolve,0));identity.abort();
assert.equal(delayed.getState().draft,'');assert.equal(delayed.getState().operations.length,0);
release({accepted:true});await sending;assert.equal(delayed.getState().draft,'');delayed.dispose();j2.dispose();

const j3=createWorkbenchJournal({scope:createWorkbenchScope({apiOrigin:'https://fleet.test/api',accountId:null,ref}),indexedDB:null,storage:null});
let attempted=0;const invalid=createWorkbenchComposer({ref,journal:j3,send:async()=>{attempted++;return {accepted:true};}});
await invalid.mount();invalid.updateAuthority({canSend:true});await invalid.setDraft('Invalid\0message');await invalid.submit();
assert.equal(attempted,0);assert.equal(invalid.getState().writing,false);assert.equal(invalid.getState().draft,'Invalid\0message');invalid.dispose();
const unavailable=createWorkbenchComposer({ref,journal:{...j3,beginOperation:async()=>{throw new Error('database unavailable');}},send:async()=>{attempted++;}});
await unavailable.mount();unavailable.updateAuthority({canSend:true});await unavailable.setDraft('Keep this draft');await unavailable.submit();
assert.equal(attempted,0);assert.equal(unavailable.getState().writing,false);assert.equal(unavailable.getState().draft,'Keep this draft');unavailable.dispose();j3.dispose();
""")


def test_workbench_pane_owner_caps_layout_and_close_is_read_only():
    node(r"""
import assert from 'node:assert/strict';
import {createWorkbenchPaneController} from './frontend/assets/views/workbench/panes.js';
const ref=n=>({kind:n%2?'platform':'native',id:'wb1_'+String(n).padStart(64,'A')});
let opens=0,reads=0,posts=0;
const api={async openWorkbenchPane(value){opens++;return {ref:value,kind:value.kind,sourceId:'raw-'+opens,deepLink:'/conversation/source'};},
 async readWorkbenchPlatformPane(){reads++;return {title:'Platform',events:[],canSend:true,history:{hasMore:false,before:null}};},
 async getSession(id){reads++;return {session:{session_id:id,allowed_actions:[],control_capability:'unavailable'}};},
 async getSessionEvents(){return {events:[],next_cursor:'0',before_cursor:'0',has_more:false};},
 async getStatus(){return {features:{append_user_turn:false}};},async submitWorkbenchPane(){posts++;}};
const owner=createWorkbenchPaneController({api,apiOrigin:'https://fleet.test/api',account:{id:null},journalOptions:{indexedDB:null,storage:null}});
await owner.bootstrap(ref(1));for(let n=1;n<=4;n++)await owner.open(ref(n));
assert.equal(owner.getState().panes.length,4);assert.equal((await owner.open(ref(5))).reason,'pane_limit');assert.equal(opens,4);
await owner.activate(ref(2));assert.equal(owner.getState().activeRef.id,ref(2).id);
await owner.close(ref(2));assert.equal(owner.getState().panes.length,3);assert.equal(posts,0);
owner.suspend();const before=reads;await new Promise(resolve=>setTimeout(resolve,30));assert.equal(reads,before);
owner.dispose();assert.equal(owner.getState().panes.length,0);

let unavailable=true,reopens=0;
const retryOwner=createWorkbenchPaneController({api:{...api,async openWorkbenchPane(value){reopens++;if(unavailable)throw {status:503};return {ref:value,kind:value.kind,sourceId:'raw-retried',deepLink:'/conversation/retried'};}},
 apiOrigin:'https://fleet.test/api',account:{id:null},journalOptions:{indexedDB:null,storage:null}});
await retryOwner.bootstrap(ref(1));assert.equal((await retryOwner.open(ref(1))).ok,false);
unavailable=false;await retryOwner.retry(ref(1));assert.equal(reopens,2);assert.equal(retryOwner.getState().panes[0].loaded,true);retryOwner.dispose();
""")


def test_workbench_pane_authorization_shares_directory_retry_after_without_retry_bypass():
    node(r"""
import assert from 'node:assert/strict';
import {createWorkbenchPaneController} from './frontend/assets/views/workbench/panes.js';
import {createWorkbenchDirectoryController} from './frontend/assets/views/workbench/directory.js';
const ref=n=>({kind:'platform',id:'wb1_'+String(n).padStart(64,'A')});
const page={items:[],next_cursor:'wb1_'+'B'.repeat(64),source_status:'ok',partial_sources:[]};
let now=1000,reads=0,opens=0,release,hold=false,limited=true;
const originalNow=Date.now;Date.now=()=>now;
const api={async getWorkbenchCapabilities(){reads++;return {enabled:true,allowed_source_kinds:['platform']};},
 async listWorkbenchSessions(){reads++;return hold?new Promise(resolve=>{release=resolve;}):page;},
 async openWorkbenchSession(){opens++;return {deep_link:'/conversation/original'};},
 async openWorkbenchPane(value){opens++;if(limited)throw {status:429,retryAfter:60};return {ref:value,kind:'platform',sourceId:'original',deepLink:'/conversation/original'};},
 async readWorkbenchPlatformPane(){reads++;return {title:'Original',events:[],canSend:true,history:{hasMore:false,before:null}};}};
const directory=createWorkbenchDirectoryController({api});
const panes=createWorkbenchPaneController({api,apiOrigin:'https://fleet.test/api',account:{id:null},journalOptions:{indexedDB:null,storage:null},
 readGate:{retryAt:()=>directory.getState().retryAt,deferReads:error=>directory.deferReads(error)}});
try {
 await directory.mount();await panes.bootstrap(ref(1));hold=true;const older=directory.refresh();
 await panes.open(ref(1));assert.equal(directory.getState().retryAt,61000);
 release(page);await older;hold=false;assert.equal(directory.getState().retryAt,61000,'older success cannot erase pane throttle');
 directory.deferReads({status:429,retryAfter:1});assert.equal(directory.getState().retryAt,61000,'shorter cooldown cannot move shared deadline backwards');
 const before=[reads,opens];await directory.refresh();await directory.more();await directory.open(ref(1));
 await panes.retry(ref(1));await panes.open(ref(2));panes.suspend();await panes.resume();
 assert.deepEqual([reads,opens],before,'pane retry/open/resume and directory reads cannot bypass shared cooldown');
 now=61000;limited=false;await panes.retry(ref(1));assert.equal(opens,2);assert.equal(panes.getState().panes[0].loaded,true);
 panes.suspend();limited=true;await panes.resume();assert.equal(directory.getState().retryAt,121000,'resume authorization GET defers the same shared reads');
 const resumed=[reads,opens];await panes.retry(ref(1));assert.deepEqual([reads,opens],resumed);
} finally {panes.dispose();directory.dispose();Date.now=originalNow;}
""")


class Handler(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == '/__workbench_panes__':
            content = b'<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><link rel="stylesheet" href="/frontend/assets/styles/app.css"><title>Workbench pane acceptance</title></head><body></body></html>'
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Content-Length', str(len(content)))
            self.end_headers()
            self.wfile.write(content)
        else:
            super().do_GET()


@pytest.mark.parametrize('scenario', ['layout', 'lifecycle', 'unknown', 'stream', 'http', 'queue'])
def test_workbench_panes_real_chrome(tmp_path, scenario):
    if not os.environ.get('FLEET_PLAYWRIGHT_MODULE'):
        pytest.skip('Set FLEET_PLAYWRIGHT_MODULE for installed Chrome pane acceptance')
    server = ThreadingHTTPServer(('127.0.0.1', 0), partial(Handler, directory=str(ROOT)))
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        evidence = os.environ.get('FLEET_WORKBENCH_PANES_EVIDENCE', str(tmp_path))
        env = dict(os.environ, FLEET_WORKBENCH_PANES_EVIDENCE=evidence)
        result = subprocess.run(['node', str(ROOT / 'tests/fixtures/frontend/workbench_panes_browser.cjs'),
            f'http://127.0.0.1:{server.server_port}', scenario], cwd=ROOT, env=env,
            capture_output=True, text=True, timeout=180, check=False)
        assert result.returncode == 0, result.stdout + result.stderr
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
