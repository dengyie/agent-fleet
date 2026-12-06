"""W4a scoped recovery: pure contracts plus real Chrome IndexedDB/tab races."""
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
    result = subprocess.run(['node', '--input-type=module'], input=source,
        cwd=ROOT, text=True, capture_output=True, timeout=25, check=False)
    assert result.returncode == 0, result.stdout + result.stderr


def test_workbench_scope_and_pending_contracts_are_strict():
    node(r"""
import assert from 'node:assert/strict';
import {parseWorkbenchRef} from './frontend/assets/views/workbench/refs.js';
import {createWorkbenchScope,workbenchJournalOrigin} from './frontend/assets/views/workbench/scope.js';
import {parsePendingOperation} from './frontend/assets/views/workbench/pending-operations.js';
const ref={kind:'native',id:'wb1_'+'A'.repeat(64)};
assert.deepEqual(parseWorkbenchRef(ref),ref);
for(const bad of [{...ref,path:'/private'},{...ref,kind:'unsupported'},{...ref,id:'../../private'},null]) assert.throws(()=>parseWorkbenchRef(bad));
assert.equal(workbenchJournalOrigin('https://FLEET.test:443/fleet/api///'),'https://fleet.test/fleet/api');
assert.equal(workbenchJournalOrigin('https://fleet.test/%61pi'),'https://fleet.test/api');
for(const bad of ['file:///private/api','https://u:p@fleet.test/api','https://fleet.test/api?token=secret','https://fleet.test/api#x','https://fleet.test/api%2Fprivate']) assert.throws(()=>workbenchJournalOrigin(bad));
const scope=createWorkbenchScope({apiOrigin:'https://fleet.test/api',accountId:'stable-user',ref});
assert.equal(scope.origin,'https://fleet.test/api');assert.equal(scope.accountId,'stable-user');assert.ok(scope.persistent);
assert.notEqual(scope.accountKey,createWorkbenchScope({apiOrigin:'https://fleet.test/other/api',accountId:'stable-user',ref}).accountKey);
assert.equal(createWorkbenchScope({apiOrigin:'https://fleet.test/api',accountId:null,ref}).persistent,false);
const operation={protocol:'platform_turn',ref:{...ref,kind:'platform'},payload:{text:'Original',client_token:'original-token'},createdAt:1796169600000};
const parsed=parsePendingOperation(operation);assert.equal(parsed.id,'platform_turn:original-token');assert.equal(parsed.recoveryState,'unknown');
operation.payload.text='Mutated';assert.equal(parsed.payload.text,'Original');assert.ok(Object.isFrozen(parsed.payload));
for(const bad of [{...operation,url:'/send'},{...operation,protocol:'arbitrary_post'},{...operation,payload:{...operation.payload,session_id:'raw-session'}},{...operation,payload:{...operation.payload,client_token:'path/token'}},{...operation,ref:{kind:'native',id:ref.id}}]) assert.throws(()=>parsePendingOperation(bad));
const mutation={protocol:'native_queue_mutation',ref,createdAt:1,payload:{request_id:'move-original',expected_revision:'1',action:{type:'move',item_id:'item-a',before_id:null}}};
assert.equal(parsePendingOperation(mutation).payload.action.before_id,null);
for(const action of [{type:'edit',text:'Missing item'},{type:'pause'},{type:'cancel',item_id:'item-a',text:'extra'},{type:'move',item_id:'item-a',before_item_id:'item-b'}]) assert.throws(()=>parsePendingOperation({...mutation,payload:{...mutation.payload,action}}));
""")


def test_workbench_memory_only_preserves_unknown_and_frozen_payloads():
    node(r"""
import assert from 'node:assert/strict';
import {createWorkbenchScope} from './frontend/assets/views/workbench/scope.js';
import {createWorkbenchJournal} from './frontend/assets/views/workbench/journal.js';
import {createWorkbenchRecovery} from './frontend/assets/views/workbench/pending-operations.js';
const ref={kind:'platform',id:'wb1_'+'A'.repeat(64)},scope=createWorkbenchScope({apiOrigin:'https://fleet.test/api',accountId:null,ref});
const journal=createWorkbenchJournal({scope,indexedDB:null,storage:null});
assert.equal((await journal.writeDraft('Unsent',{expectedRevision:0})).durable,false);
assert.equal((await journal.readDraft()).text,'Unsent');
const op={protocol:'platform_turn',ref,payload:{text:'Unsent',client_token:'original-token'},createdAt:1796169600000};
assert.equal((await journal.saveOperation(op)).ok,true);
assert.equal((await journal.saveOperation({...op,payload:{...op.payload,text:'different'}})).reason,'operation_identity_conflict');
let calls=0;const recovery=createWorkbenchRecovery({journal,receipts:{platform_turn:{method:'POST',read(){calls++;}}}});
await recovery.recover();assert.equal(calls,0);assert.equal((await journal.readOperations()).operations[0].recoveryState,'unknown_unsupported');
await journal.confirmOperation('platform_turn:original-token');
await journal.setOperationRecovery('platform_turn:original-token','not_found');
assert.equal((await journal.readOperations()).operations[0].recoveryState,'confirmed');
recovery.dispose();journal.dispose();
""")


def test_workbench_recovery_restart_ignores_late_transport_and_forged_receipt():
    node(r"""
import assert from 'node:assert/strict';
import {createWorkbenchScope} from './frontend/assets/views/workbench/scope.js';
import {createWorkbenchJournal} from './frontend/assets/views/workbench/journal.js';
import {createWorkbenchRecovery} from './frontend/assets/views/workbench/pending-operations.js';
const ref={kind:'platform',id:'wb1_'+'A'.repeat(64)};
const journal=createWorkbenchJournal({scope:createWorkbenchScope({apiOrigin:'https://fleet.test/api',accountId:null,ref}),indexedDB:null,storage:null});
await journal.saveOperation({protocol:'platform_turn',ref,payload:{text:'Frozen',client_token:'original'},createdAt:1});
let reads=0,release;const recovery=createWorkbenchRecovery({journal,receipts:{platform_turn:{method:'GET',read:async()=>{
  reads++;if(reads===1)return new Promise(resolve=>{release=resolve;});
  return {state:'confirmed',operationId:'platform_turn:original',ref,payload:{text:'Frozen',client_token:'original'}};
}}}});
const old=recovery.recover();while(!release)await new Promise(resolve=>setTimeout(resolve,0));
recovery.suspend();await recovery.resume();assert.equal(reads,2,'ignored-abort old GET must not block new generation');
release({state:'not_found'});await old;assert.equal((await journal.readOperations()).operations[0].recoveryState,'confirmed');
await journal.saveOperation({protocol:'platform_turn',ref,payload:{text:'Second',client_token:'second'},createdAt:2});
recovery.dispose();const forged=createWorkbenchRecovery({journal,receipts:{platform_turn:{method:'GET',read:async()=>({state:'confirmed',operationId:'platform_turn:second',ref})}}});
await forged.recover();assert.equal((await journal.readOperations()).operations[1].recoveryState,'unavailable','confirmed receipt must bind exact frozen payload as well as token/ref');
forged.dispose();journal.dispose();
""")


class Handler(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == '/__workbench_receipt__?token=real-get':
            content = json.dumps({'state': 'confirmed', 'operationId': 'platform_turn:real-get',
                'ref': {'kind': 'platform', 'id': 'wb1_' + '1'.rjust(64, 'A')},
                'payload': {'text': 'Frozen', 'client_token': 'real-get'}}).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(content)))
            self.end_headers()
            self.wfile.write(content)
        elif self.path == '/__workbench_journal__':
            content = b'<!doctype html><meta charset="utf-8"><title>Workbench journal acceptance</title><main>Workbench journal acceptance</main>'
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Content-Length', str(len(content)))
            self.end_headers()
            self.wfile.write(content)
        else:
            super().do_GET()


@pytest.mark.parametrize('scenario', ['isolation', 'cas', 'quota', 'pending', 'revocation', 'failed-cleanup', 'cleanup-race', 'atomic'])
def test_workbench_journal_real_chrome(tmp_path, scenario):
    if not os.environ.get('FLEET_PLAYWRIGHT_MODULE'):
        pytest.skip('Set FLEET_PLAYWRIGHT_MODULE for real Chrome journal acceptance')
    server = ThreadingHTTPServer(('127.0.0.1', 0), partial(Handler, directory=str(ROOT)))
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        evidence = os.environ.get('FLEET_WORKBENCH_JOURNAL_EVIDENCE', str(tmp_path / 'evidence'))
        result = subprocess.run(['node', str(ROOT / 'tests/fixtures/frontend/workbench_journal_browser.cjs'),
            f'http://127.0.0.1:{server.server_port}', scenario], cwd=ROOT,
            env={**os.environ, 'FLEET_WORKBENCH_JOURNAL_EVIDENCE': evidence},
            text=True, capture_output=True, timeout=90, check=False)
        assert result.returncode == 0, result.stdout + result.stderr
        report = json.loads(result.stdout.strip().splitlines()[-1])
        assert report['scenario'] == scenario
        assert report['business_posts'] == 0
        assert report['browser'] == 'chrome'
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
