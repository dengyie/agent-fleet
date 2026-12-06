"""Account recovery bodies follow identity lifetime, including after route eviction."""
import os
import subprocess
from pathlib import Path
from threading import Thread

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_native_recovery_account_cleanup_fences_old_writers():
    script = r"""
import assert from 'node:assert/strict';
globalThis.location = {href:'https://fleet.test/assistant'};
const {clearNativeRecoveryJournals,createMessageJournal,createTaskJournal} =
  await import('./frontend/assets/views/agent-chat/service.js');
const values = new Map();
const storage = {get length(){return values.size;},key:index=>[...values.keys()][index],
  getItem:key=>values.get(key) ?? null,setItem:(key,value)=>values.set(key,value),removeItem:key=>values.delete(key)};
const messageKey = JSON.stringify(['fleet-native-message','/api','a','session-a']);
const taskKey = JSON.stringify(['fleet-native-task','https://fleet.test/api/','a']);
const otherKey = JSON.stringify(['fleet-native-message','/api','b','session-a']);
const foreignKey = JSON.stringify(['fleet-native-task','https://other.test/api','a']);
const message = createMessageJournal(storage,messageKey),task = createTaskJournal(storage,taskKey);
const original = {text:'private original',client_token:'token'};
message.write(original);task.write({machine:'m',project:'p',agent_type:'codex',instruction:'private task',client_token:'task'});
storage.setItem(otherKey,'other-account');storage.setItem(foreignKey,'other-origin');storage.setItem('unrelated','keep');
assert.equal(clearNativeRecoveryJournals({apiOrigin:'/api',accountId:'a',storage}),2);
assert.equal(message.read(),null);assert.equal(task.read(),null);
message.write(original);task.write({instruction:'late private task'});
assert.equal(storage.getItem(messageKey),null,'old message callback cannot restore cleared text');
assert.equal(storage.getItem(taskKey),null,'old task callback cannot restore cleared text');
assert.equal(storage.getItem(otherKey),'other-account');assert.equal(storage.getItem(foreignKey),'other-origin');
assert.equal(storage.getItem('unrelated'),'keep');
const fresh = createMessageJournal(storage,messageKey);fresh.write(original);
assert.equal(fresh.read().text,'private original','a fresh identity lifetime can create a new journal');
message.clear();assert.equal(fresh.read().text,'private original','a stale callback cannot remove a fresh lifetime journal');
"""
    result = subprocess.run(['node', '--input-type=module'], cwd=ROOT, input=script,
                            text=True, capture_output=True, timeout=20, check=False)
    assert result.returncode == 0, result.stdout + result.stderr


def test_queue_account_cleanup_bounds_stalled_transaction():
    script = r"""
import assert from 'node:assert/strict';
import {clearQueueJournalAccount,createQueueJournal} from './frontend/assets/views/agent-chat/queue-journal.js';
globalThis.location = {href:'https://fleet.test/assistant'};
const originalSetTimeout=globalThis.setTimeout,originalClearTimeout=globalThis.clearTimeout;
let next=0,aborts=0,closed=0;const timers=new Map();
globalThis.setTimeout=(fn,delay)=>{const id=++next;timers.set(id,{fn,delay});return id;};
globalThis.clearTimeout=id=>timers.delete(id);
const tx={objectStore(){return {openCursor(){return {};}};},abort(){aborts++;this.onabort?.();}};
const db={transaction(){return tx;},close(){closed++;}};
const indexedDB={open(){const request={result:db};queueMicrotask(()=>request.onsuccess());return request;}};
const values=new Map();const storage={getItem:key=>values.get(key)??null,setItem:(key,value)=>values.set(key,value),removeItem:key=>values.delete(key)};
try {
  const clearing=clearQueueJournalAccount({apiOrigin:'/api',accountId:'stall-account',indexedDB,storage});
  await new Promise(resolve=>queueMicrotask(resolve));await new Promise(resolve=>queueMicrotask(resolve));
  const timer=[...timers.values()][0];assert.equal(timer.delay,3000);timer.fn();
  assert.equal(await clearing,false,'stalled durable deletion must not claim success');
  assert.equal(aborts,1);assert.equal(closed,1);
  const options={apiOrigin:'/api',accountId:'stall-account',sessionId:'stale',indexedDB,storage};
  const blocked=createQueueJournal(options);
  assert.equal(blocked.durabilityReason(),'storage_unavailable','fresh journals fail closed after an unverified cleanup');
  assert.equal((await blocked.read()).draft,'');
  const retry=clearQueueJournalAccount(options);
  await new Promise(resolve=>queueMicrotask(resolve));await new Promise(resolve=>queueMicrotask(resolve));
  tx.oncomplete();assert.equal(await retry,true,'a later confirmed cleanup can recover durable storage');
  assert.equal(createQueueJournal(options).durabilityReason(),'');
} finally {globalThis.setTimeout=originalSetTimeout;globalThis.clearTimeout=originalClearTimeout;}
"""
    result = subprocess.run(['node', '--input-type=module'], cwd=ROOT, input=script,
                            text=True, capture_output=True, timeout=20, check=False)
    assert result.returncode == 0, result.stdout + result.stderr


def test_queue_persistence_requires_a_readable_writable_lifetime_marker():
    script = r"""
import assert from 'node:assert/strict';
import {createQueueJournal,clearQueueJournalAccount} from './frontend/assets/views/agent-chat/queue-journal.js';
globalThis.location={href:'https://fleet.test/assistant'};
for (const mode of ['unreadable','unwritable','receipt-failure']) {
  let opens=0;const values=new Map();
  const storage={getItem(key){if(mode==='unreadable')throw new Error('denied');return values.get(key)??null;},
    setItem(key,value){if(mode==='unwritable'||mode==='receipt-failure'&&key.includes('cleared-v1'))throw new Error('full');values.set(key,value);},
    removeItem:key=>values.delete(key)};
  const options={apiOrigin:'/api',accountId:mode,sessionId:'s',storage,indexedDB:{open(){opens++;throw new Error('must stay memory-only');}}};
  const journal=createQueueJournal(options);
  assert.equal(journal.durabilityReason(),'storage_unavailable');
  assert.equal(await journal.setDraft('visible memory draft'),false);
  assert.equal((await journal.read()).draft,'visible memory draft');
  assert.equal((await journal.read()).durable,false);assert.equal(opens,0);
  assert.equal(await clearQueueJournalAccount(options),false);
}
"""
    result = subprocess.run(['node', '--input-type=module'], cwd=ROOT, input=script,
                            text=True, capture_output=True, timeout=20, check=False)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize('risk_scenario', [None, 'cross-tab', 'failed-cleanup-reload', 'overlapping-clear'])
def test_prompt_queue_identity_lifetime_real_browser(tmp_path, risk_scenario):
    if not os.environ.get('FLEET_PLAYWRIGHT_MODULE'):
        pytest.skip('Set FLEET_PLAYWRIGHT_MODULE for identity lifecycle browser acceptance')
    from werkzeug.serving import make_server

    from hub.bootstrap import create_app
    from hub.config import FleetConfig
    from tests.test_prompt_queue_service import OWNER, SID, observation

    app = create_app(FleetConfig.from_root(tmp_path, dev_operator=OWNER,
        frontend_dir=ROOT / 'frontend', session_repositories_enabled=True,
        supervisor_enabled=True, supervisor_signing_raw=bytes(range(32)),
        session_encryption_raw=bytes(range(32)), supervisor_credentials={'m1': 'test-secret'},
        prompt_queue_enabled=True))
    services = app.extensions['fleet']['services']
    services['sessions'].account_admission = lambda session, actor: {
        'machine_id': session['machine_id'], 'session_id': session['session_id'],
        'attempt_id': session['attempt_id'], 'owner_id': actor,
        'provider_account_id': 'pa_' + 'c' * 32,
    }
    repo = services['sessions'].session_repo
    repo.upsert_session({'session_id': SID, 'machine_id': 'm1', 'attempt_id': 'a1',
        'process_group_id': 'g1', 'managed': True, 'agent_family': 'agy', 'capture_quality': 'structured'})
    repo.update_session_metadata(SID, 1, {'runtime_protocol': 'acp', 'native_identity_state': 'verified'})
    repo.set_capabilities(SID, ['native_resume'])
    services['prompt_queue'].ingest_observations('m1', [observation('busy')])
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        command = ['node', str(ROOT / 'tests/fixtures/frontend/prompt_queue_identity_browser.cjs'),
            f'http://127.0.0.1:{server.server_port}', SID]
        if risk_scenario:
            command.append(risk_scenario)
        result = subprocess.run(command, cwd=ROOT,
            text=True, capture_output=True, timeout=90, check=False)
        assert result.returncode == 0, result.stdout + result.stderr
        assert not services['supervisor'].poll('m1'), 'identity verification must never dispatch a real Agent'
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)
