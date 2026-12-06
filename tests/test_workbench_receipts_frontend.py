"""W4c independently verified GET receipts, never implicit business replay."""
import hashlib
import json
from pathlib import Path
import subprocess

from fleet_core.control import canonical_json_bytes, validated_control_payload
from fleet_core.prompt_queue import canonical_bytes


ROOT = Path(__file__).resolve().parents[1]


def node(source):
    result = subprocess.run(['node', '--input-type=module'], input=source,
        cwd=ROOT, text=True, capture_output=True, timeout=30, check=False)
    assert result.returncode == 0, result.stdout + result.stderr


def test_receipt_proofs_match_python_canonical_bytes_and_preserve_whitespace():
    texts = ['  中文 😀\n原文\t  ', '\u007f\u0085\u2028\u2029é\\"', 'ASCII\b\f\r\n\t']
    vectors = []
    for text in texts:
        assert validated_control_payload('append_user_turn', {'text': text}) == {'text': text}
        vectors.append({'text': text,
            'ascii': hashlib.sha256(canonical_json_bytes({'text': text})).hexdigest(),
            'utf8': hashlib.sha256(text.encode('utf-8')).hexdigest()})
    mutation = {'request_id': 'mut_1', 'expected_revision': '9223372036854775807',
        'action': {'type': 'edit', 'item_id': 'item_1', 'text': texts[0]}}
    queue_body = {'actor': '操作员@example.test', 'session_id': 'runner_1', **mutation}
    expected = hashlib.sha256(canonical_bytes(queue_body)).hexdigest()
    node("const vectors=" + json.dumps(vectors, ensure_ascii=True) + ";\n" +
         "const mutation=" + json.dumps(mutation, ensure_ascii=True) + ";\n" +
         "const expected=" + json.dumps(expected) + ";\n" + r"""
import assert from 'node:assert/strict';
import {createWorkbenchReceiptAdapters} from './frontend/assets/api/workbench-receipts.js';
const ref={kind:'native',id:'wb1_'+'N'.repeat(64)}, handle={kind:'native',ref,sourceId:'runner_1'};
let seen=[];
const api={async getWorkbenchReceipt(value,query){
  assert.equal(value,handle);assert.deepEqual(Object.keys(query).sort(),['protocol','signal','tokenDigest']);
  seen.push(query);
  const proof=query.protocol==='native_message'?{algorithm:'sha256-ascii-json-text-v1',digest:globalThis.proof}
    :query.protocol==='native_queue_submission'?{algorithm:'sha256-utf8-text-v1',digest:globalThis.proof}
    :{algorithm:'sha256-utf8-json-queue-mutation-v1',digest:expected};
  return {state:'confirmed',accepted:true,kind:'native',protocol:query.protocol,ref,token_digest:query.tokenDigest,
    proof,execution_state:query.protocol==='native_queue_mutation'?null:query.protocol==='native_queue_submission'?'pending':'queued'};
}};
const adapters=createWorkbenchReceiptAdapters({api,getHandle:()=>handle,accountId:'操作员@example.test'});
for(const vector of vectors) {
  for(const protocol of ['native_message','native_queue_submission']) {
    globalThis.proof=protocol==='native_message'?vector.ascii:vector.utf8;
    const payload={client_token:'token_1',text:vector.text};
    const result=await adapters[protocol].read({ref,token:'token_1',payload,operationId:protocol+':token_1'});
    assert.equal(result.state,'confirmed');assert.deepEqual(result.payload,payload);assert.ok(Object.isFrozen(result.payload));
  }
}
const result=await adapters.native_queue_mutation.read({ref,token:mutation.request_id,payload:mutation,operationId:'native_queue_mutation:mut_1'});
assert.equal(result.state,'confirmed');assert.ok(Object.isFrozen(result.payload.action));
assert.equal(seen.length,7);assert.ok(seen.every(query=>/^[a-f0-9]{64}$/.test(query.tokenDigest)));
""")


def test_receipt_adapters_reject_tampered_proof_and_bind_every_identity():
    node(r"""
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {createWorkbenchReceiptAdapters} from './frontend/assets/api/workbench-receipts.js';
const sha=text=>createHash('sha256').update(text).digest('hex');
const ref={kind:'platform',id:'wb1_'+'P'.repeat(64)}, handle={kind:'platform',ref,sourceId:'conv_1'};
const input={ref,token:'token_1',payload:{text:'消息',client_token:'token_1'},operationId:'platform_turn:token_1'};
const good={state:'confirmed',accepted:true,kind:'platform',protocol:'platform_turn',ref,token_digest:sha(input.token),
  proof:{algorithm:'sha256-utf8-text-v1',digest:sha(input.payload.text)},proof_scope:'text_and_token_v1',execution_state:'queued'};
let response=good,calls=0;
const adapters=createWorkbenchReceiptAdapters({api:{async getWorkbenchReceipt(){calls++;return response;}},getHandle:()=>handle,accountId:'owner'});
assert.equal((await adapters.platform_turn.read(input)).state,'confirmed');
for(const patch of [
 {proof:{...good.proof,digest:'a'.repeat(64)}},{proof:{...good.proof,algorithm:'sha256-ascii-json-text-v1'}},
 {ref:{kind:'native',id:ref.id}},{ref:{...ref,id:'wb1_'+'Q'.repeat(64)}},
 {kind:'native'},{protocol:'native_message'},{token_digest:sha('other')},
 {accepted:false},{state:'rejected'},{proof_scope:'full_payload'},
 {execution_state:'made_up'},{unexpected:'plaintext'}
]) {response={...good,...patch};await assert.rejects(adapters.platform_turn.read(input));}
response=good;
await assert.rejects(adapters.platform_turn.read({...input,operationId:'platform_turn:other'}));
await assert.rejects(adapters.platform_turn.read({...input,token:'other'}));
let activeHandle=handle,release;
const delayed=createWorkbenchReceiptAdapters({api:{getWorkbenchReceipt:()=>new Promise(resolve=>{release=resolve;})},getHandle:()=>activeHandle,accountId:'owner'});
const reading=delayed.platform_turn.read(input);while(!release)await new Promise(resolve=>setTimeout(resolve,0));
activeHandle={...handle};release(good);await assert.rejects(reading,'late source handle cannot confirm');
assert.ok(calls>=13);
""")


def test_dynamic_unsupported_does_not_get_and_rejected_mutation_requires_proof():
    node(r"""
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {createWorkbenchReceiptAdapters} from './frontend/assets/api/workbench-receipts.js';
import {createWorkbenchRecovery} from './frontend/assets/views/workbench/pending-operations.js';
const sha=text=>createHash('sha256').update(text).digest('hex');
const ref={kind:'platform',id:'wb1_'+'P'.repeat(64)}, handle={kind:'platform',ref,sourceId:'conv_1'};
let gets=0,states=[];
const api={async getWorkbenchReceipt(){gets++;throw Error('unsupported must not read');}};
const rich={protocol:'platform_turn',ref,payload:{text:'a',client_token:'ct',overrides:{model_profile_id:'profile_1'}},createdAt:1,id:'platform_turn:ct',recoveryState:'unknown'};
const journal={status:()=>({revoked:false}),readOperations:async()=>({operations:[rich]}),setOperationRecovery:async(id,state)=>states.push(state)};
const adapters=createWorkbenchReceiptAdapters({api,getHandle:()=>handle,accountId:'owner'});
const recovery=createWorkbenchRecovery({journal,receipts:adapters});await recovery.recover();
assert.deepEqual(states,['unknown_unsupported']);assert.equal(gets,0);recovery.dispose();
const native={kind:'native',id:'wb1_'+'N'.repeat(64)}, nhandle={kind:'native',ref:native,sourceId:'runner_1'};
const mutation={request_id:'m1',expected_revision:'1',action:{type:'cancel',item_id:'item_1'}};
const missing=createWorkbenchReceiptAdapters({api,getHandle:()=>nhandle,accountId:null});
assert.equal(missing.native_queue_mutation.supports({ref:native,payload:mutation}),false);
const proof=sha('{"action":{"item_id":"item_1","type":"cancel"},"actor":"owner","expected_revision":"1","request_id":"m1","session_id":"runner_1"}');
let digest=proof;
const rejected=createWorkbenchReceiptAdapters({api:{async getWorkbenchReceipt(value,q){return {state:'rejected',accepted:false,kind:'native',ref:native,
 protocol:'native_queue_mutation',token_digest:q.tokenDigest,proof:{algorithm:'sha256-utf8-json-queue-mutation-v1',digest},execution_state:null,http_status:409,error_code:'queue_changed'};}},getHandle:()=>nhandle,accountId:'owner'});
const input={ref:native,token:'m1',payload:mutation,operationId:'native_queue_mutation:m1'};
assert.equal((await rejected.native_queue_mutation.read(input)).state,'rejected');
digest='a'.repeat(64);await assert.rejects(rejected.native_queue_mutation.read(input));
""")


def test_lost_post_recovers_via_get_without_replaying_and_late_identity_cannot_confirm():
    node(r"""
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {createWorkbenchReceiptAdapters} from './frontend/assets/api/workbench-receipts.js';
import {createWorkbenchComposer} from './frontend/assets/views/workbench/composer.js';
import {createWorkbenchJournal} from './frontend/assets/views/workbench/journal.js';
import {createWorkbenchScope} from './frontend/assets/views/workbench/scope.js';
const sha=text=>createHash('sha256').update(text).digest('hex');
const ref={kind:'native',id:'wb1_'+'N'.repeat(64)}, handle={kind:'native',ref,sourceId:'runner_1'};
const makeJournal=()=>createWorkbenchJournal({scope:createWorkbenchScope({apiOrigin:'https://fleet.test/api',accountId:null,ref}),indexedDB:null,storage:null});
let posts=[],gets=[],stored;
const api={async getWorkbenchReceipt(value,query){gets.push(query);return {state:'confirmed',accepted:true,kind:'native',protocol:'native_message',ref,
 token_digest:query.tokenDigest,proof:{algorithm:'sha256-ascii-json-text-v1',digest:sha(JSON.stringify({text:stored.payload.text}))},execution_state:'queued'};}};
const receipts=createWorkbenchReceiptAdapters({api,getHandle:()=>handle});
const journal=makeJournal(),composer=createWorkbenchComposer({ref,journal,receipts,send:async operation=>{posts.push(operation);stored=operation;throw {status:0};}});
await composer.mount();composer.updateAuthority({canSend:true});await composer.setDraft('Original');await composer.submit();
assert.equal(posts.length,1);assert.equal(gets.length,1);assert.equal(composer.getState().pendingCount,0);
assert.equal((await journal.readOperations()).operations[0].recoveryState,'confirmed');
assert.equal(composer.getState().error,'','a verified receipt must replace the unknown-result error');
assert.match(composer.getState().notice,/回执确认/);
composer.suspend();await composer.resume();assert.equal(posts.length,1);assert.equal(gets.length,1);composer.dispose();journal.dispose();
for(const status of [404,503]) {
 const j=makeJournal();await j.saveOperation({protocol:'native_message',ref,payload:{text:'a',client_token:'ct'},createdAt:1});
 const failures=createWorkbenchReceiptAdapters({api:{async getWorkbenchReceipt(){throw {status};}},getHandle:()=>handle});
 const c=createWorkbenchComposer({ref,journal:j,receipts:failures,send:()=>assert.fail('recovery cannot POST')});await c.mount();
 assert.equal((await j.readOperations()).operations[0].recoveryState,status===404?'not_found':'unavailable');c.dispose();j.dispose();
}
const j=makeJournal(),identity=new AbortController();await j.saveOperation({protocol:'native_message',ref,payload:{text:'a',client_token:'ct'},createdAt:1});
let release;
const delayed=createWorkbenchReceiptAdapters({api:{getWorkbenchReceipt:()=>new Promise(resolve=>{release=resolve;})},getHandle:()=>handle,identitySignal:identity.signal});
const c=createWorkbenchComposer({ref,journal:j,receipts:delayed,identitySignal:identity.signal,send:()=>assert.fail('recovery cannot POST')});
const mounting=c.mount();while(!release)await new Promise(resolve=>setTimeout(resolve,0));identity.abort();
release({state:'confirmed',accepted:true,kind:'native',protocol:'native_message',ref,token_digest:sha('ct'),proof:{algorithm:'sha256-ascii-json-text-v1',digest:sha('{"text":"a"}')},execution_state:'queued'});
await mounting;assert.equal(c.getState().draft,'');assert.equal(c.getState().operations.length,0);
assert.notEqual((await j.readOperations()).operations[0].recoveryState,'confirmed');c.dispose();j.dispose();
""")


def test_client_receipt_transport_is_get_digest_only_and_rejects_forged_handles():
    node(r"""
import assert from 'node:assert/strict';
globalThis.window={FleetConfig:{apiBaseUrl:'/api'},sessionStorage:{getItem(){return null;}},location:{href:'https://fleet.test/workbench',origin:'https://fleet.test'}};
let requests=[];const ref={kind:'native',id:'wb1_'+'N'.repeat(64)};
globalThis.fetch=async(path,options)=>{requests.push({path,options});return {ok:true,status:200,json:async()=>path.includes('/open?')?{deep_link:'/session/runner_private?view=chat'}:{state:'confirmed'}};};
const api=await import('./frontend/assets/api/client.js');
const handle=await api.openWorkbenchPane(ref);const tokenDigest='a'.repeat(64);
await api.getWorkbenchReceipt(handle,{protocol:'native_message',tokenDigest});
const last=requests.at(-1),url=new URL(last.path,'https://fleet.test');
assert.equal(last.options.method,'GET');assert.equal(last.options.body,undefined);assert.equal(last.options.cache,'no-store');
assert.equal(url.pathname,'/api/workbench/sessions/'+ref.id+'/receipt');
assert.deepEqual([...url.searchParams.keys()].sort(),['kind','protocol','token_digest']);
assert.equal(url.searchParams.get('token_digest'),tokenDigest);assert.ok(!last.path.includes('runner_private'));
await assert.rejects(api.getWorkbenchReceipt({...handle},{protocol:'native_message',tokenDigest}));
await assert.rejects(api.getWorkbenchReceipt(handle,{protocol:'platform_turn',tokenDigest}));
await assert.rejects(api.getWorkbenchReceipt(handle,{protocol:'native_message',tokenDigest:'raw_token'}));
assert.equal(requests.length,2);
""")


def test_receipt_recovery_real_chrome_and_flask_after_lost_post(tmp_path):
    """Real POST commits once; Chromium drops its response and recovers by GET."""
    import os
    import sqlite3
    from threading import Thread

    import pytest
    from flask import send_from_directory
    from werkzeug.serving import make_server

    from hub.bootstrap import create_app
    from hub.config import FleetConfig

    if not os.environ.get('FLEET_PLAYWRIGHT_MODULE'):
        pytest.skip('Set FLEET_PLAYWRIGHT_MODULE for installed Chrome receipt acceptance')
    app = create_app(FleetConfig.from_root(tmp_path / 'app', frontend_dir=ROOT / 'frontend',
        platform_enabled=True, workbench_enabled=True, workbench_migrations_enabled=True,
        session_encryption_raw=b'r' * 32,
        accounts={'enabled': True, 'origin': 'http://127.0.0.1', 'registration': 'open'}))
    app.config['ACCOUNT_COOKIE_SECURE'] = False
    accounts = app.extensions['accounts']
    accounts.bootstrap_admin('receipt-browser@example.test', 'Receipt-browser-fixture-123!')
    cookie, account = accounts.login('receipt-browser@example.test', 'Receipt-browser-fixture-123!')
    fleet = app.extensions['fleet']
    assert 'workbench_receipts' in fleet['services'], 'production composition must own the receipt service'
    assert 'workbench_receipts' in app.blueprints, 'production composition must register the GET route'

    @app.get('/__workbench_receipts__')
    def fixture_page():
        return '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><link rel="stylesheet" href="/assets/styles/app.css"><title>Receipt acceptance</title><body><main id="fixture"></main></body></html>'

    @app.get('/__receipt_modules__/<path:filename>')
    def fixture_module(filename):
        return send_from_directory(ROOT / 'frontend', filename)

    repository = fleet['platform_repository']
    for width in (1440, 390):
        repository.create_conversation(account['id'], 'receipt_conv_' + str(width),
            title='Receipt ' + str(width), workspace_id=None)
    server = make_server('127.0.0.1', 0, app, threaded=True)
    app.config['ACCOUNT_ORIGIN'] = f'http://127.0.0.1:{server.server_port}'
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    settings = {'cookie': cookie, 'account_id': account['id'],
        'evidence': os.environ.get('FLEET_WORKBENCH_RECEIPTS_EVIDENCE', str(tmp_path / 'evidence'))}
    try:
        result = subprocess.run(['node', str(ROOT / 'tests/fixtures/frontend/workbench_receipts_browser.cjs'),
            f'http://127.0.0.1:{server.server_port}'], cwd=ROOT,
            env={**os.environ, 'FLEET_WORKBENCH_RECEIPTS_FIXTURE': json.dumps(settings)},
            text=True, capture_output=True, timeout=100, check=False)
        assert result.returncode == 0, result.stdout + result.stderr
        with sqlite3.connect(repository.db_path) as connection:
            assert connection.execute('SELECT COUNT(*) FROM runs').fetchone()[0] == 2
            assert connection.execute("SELECT COUNT(*) FROM messages WHERE role='user'").fetchone()[0] == 2
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)
