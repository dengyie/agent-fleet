"""AGF public provenance and terminal records survive the browser boundary."""
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]


def test_native_reader_outage_backoff_survives_notifications():
    result = subprocess.run(['node', '--input-type=module'], cwd=ROOT, text=True,
        capture_output=True, input=r"""
import assert from 'node:assert/strict';
import {createNativeReader} from './frontend/assets/views/agent-chat/live.js';
let reads = 0, errors = 0;
const reader = createNativeReader({interval:100000, read:async()=>{
  reads++; reader.wake(); throw new Error('metadata unavailable');
},onError:()=>{errors++;}});
try {
  reader.start();
  await new Promise(resolve=>setTimeout(resolve,50));
  assert.equal(reads,1,'coalesced notifications cannot bypass a failed read backoff');
  for (let n=0;n<3;n++) reader.wake();
  await new Promise(resolve=>setTimeout(resolve,50));
  assert.equal(reads,1,'later SSE/focus notifications respect the outage cooldown');
  reader.wake({immediate:true});
  await new Promise(resolve=>setTimeout(resolve,50));
  assert.equal(reads,2,'explicit reconnect can retry immediately');
  assert.equal(errors,2);
} finally {reader.dispose();}
""")
    assert result.returncode == 0, result.stdout + result.stderr


def test_agf_contract_projection_and_terminal_reading():
    result = subprocess.run(['node', '--input-type=module'], cwd=ROOT, text=True,
        capture_output=True, input=r"""
import assert from 'node:assert/strict';
import {parseSession, parseSessionEvents} from './frontend/assets/api/contracts.js';
import {sessionControls} from './frontend/assets/ui/session-capabilities.js';
import {nativeTranscript, nativeCaptureNotice} from './frontend/assets/views/agent-chat/state.js';
import {createNativeChatService} from './frontend/assets/views/agent-chat/service.js';
const base = {session_id:'runner_fixture',machine_id:'mac',managed:true,
  control_capability:'available',allowed_actions:['terminate_session'],launch_origin:'agf',
  terminal_kind:'pty',native_identity_state:'unbound',capture_quality:'best_effort',
  message_delivery:{available:false,reason:'native_session_unbound',mechanism:'unavailable'}};
const session = parseSession({session:base}).session;
assert.equal(session.launch_origin,'agf');
assert.equal(session.terminal_kind,'pty');
assert.equal(session.native_identity_state,'unbound');
assert.deepEqual(sessionControls(session,{append_user_turn:true}).actions,['terminate_session']);
assert.equal(sessionControls(session,{append_user_turn:true}).appendUserTurn,false);
for (const field of ['launch_origin','terminal_kind','native_identity_state']) {
  assert.equal(parseSession({session:{...base,[field]:'invented'}}).session[field],undefined);
  assert.equal(parseSession({session:{...base,managed:false}}).session[field],undefined);
}
assert.match(nativeCaptureNotice(session),/终端记录/);
const calls=[];
const api={getSession:async()=>({session}),getSessionEvents:async(id,options)=>{calls.push(options);return {events:[]};}};
const service=createNativeChatService(api);
await service.readSession(base.session_id);
await service.readSession(base.session_id,{position:{afterCursor:'19'}});
assert.ok(calls.every(call=>call.includeSource===true));
assert.equal(calls[1].afterCursor,'19');
calls.length=0;
const unknown = await createNativeChatService({...api,getSession:async()=>{throw new Error('metadata offline')}}).readSession(base.session_id);
assert.equal(calls[0].includeSource,false);
assert.equal(unknown.cursorSafe,false,'unknown provenance cannot safely advance the shared cursor');
const events = parseSessionEvents({after_cursor:'0',before_cursor:'0',next_cursor:'2',events:[1,2].map(cursor=>({
  cursor:String(cursor),sequence:cursor,session_id:base.session_id,stream_id:'terminal',
  kind:'source_record',capture_quality:'best_effort',payload:{text:'<script>literal</script>\n',is_complete:true}
})),has_more:false}).events;
const rows=nativeTranscript([...events,{cursor:'3',stream_id:'canonical',kind:'assistant_message',payload:{text:'canonical',is_complete:true}}]);
assert.deepEqual(rows.map(row=>row.kind),['source_record','source_record','assistant_message']);
assert.deepEqual(rows.slice(0,2).map(row=>row.text),['<script>literal</script>\n','<script>literal</script>\n']);
assert.deepEqual(rows.map(row=>row.key),['1','2','3']);
""")
    assert result.returncode == 0, result.stdout + result.stderr
