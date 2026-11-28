"""Frontend traversal respects bounded, current-authority directory pages."""
import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_directory_traversal_and_route_contracts():
    result = subprocess.run(['node', '--input-type=module'], cwd=ROOT, text=True, capture_output=True, input=r"""
import assert from 'node:assert/strict';
import {readSessionDirectory} from './frontend/assets/views/agent-chat/directory.js';
import {nativeDirectoryPath} from './frontend/assets/views/agent-chat/paths.js';
import {resolveRoute} from './frontend/assets/shell/navigation.js';
const calls = [], signal = new AbortController().signal;
let results = [];
const api = {async listSessions(filters, options) { calls.push({filters:{...filters}, signal:options.signal}); return results.shift(); }};
const empty = (cursor, more=true) => ({sessions:[], has_more:more, next_cursor:cursor});
results = [empty('a'), empty('b'), empty('c'), empty('d'), empty('e')];
const progress = [];
const page = await readSessionDirectory(api,{machine:'mac',capability:'message',signal}, n=>progress.push(n));
assert.equal(page.has_more,true); assert.equal(page.next_cursor,'e');
assert.equal(calls.length,5); assert.deepEqual(progress,[1,2,3,4,5]);
assert.deepEqual(calls.map(c=>c.filters.cursor),[null,'a','b','c','d']);
assert.ok(calls.every(c=>c.filters.machine==='mac' && c.filters.capability==='message' && c.filters.limit===1000 && c.signal===signal));
calls.length=0; results=[{sessions:[{session_id:'original'}],has_more:true,next_cursor:'f'}];
assert.equal((await readSessionDirectory(api,{machine:'mac',capability:'message',cursor:'e'})).sessions[0].session_id,'original');
assert.equal(calls.length,1); assert.equal(calls[0].filters.cursor,'e');
calls.length=0;results=[empty('1')];
const unfiltered=await readSessionDirectory(api,{});assert.equal(unfiltered.next_cursor,'1');assert.equal(unfiltered.has_more,true);
assert.equal(calls.length,1);assert.equal(calls[0].filters.limit,100);assert.equal('capability' in calls[0].filters,false);
results=[empty('a'),empty('b'),empty('a')];
await assert.rejects(readSessionDirectory(api,{capability:'message'}),/游标未推进/);
results=[empty(null,false)];assert.equal((await readSessionDirectory(api,{capability:'control'})).has_more,false);
const abort = new AbortController();abort.abort();calls.length=0;
await assert.rejects(readSessionDirectory(api,{signal:abort.signal}),{name:'AbortError'});assert.equal(calls.length,0);
const nextAbort=new AbortController();
await assert.rejects(readSessionDirectory({async listSessions(){nextAbort.abort();return empty('next')}},{signal:nextAbort.signal}),{name:'AbortError'});
assert.equal(nativeDirectoryPath('mac & win','message'),'/assistant?view=sessions&machine=mac+%26+win&capability=message');
assert.equal(nativeDirectoryPath(null,'unsupported'),'/assistant?view=sessions');
const route=resolveRoute(new URL('https://fleet.test/assistant?view=sessions&machine=mac&capability=message'));
assert.deepEqual(route,{page:'sessions',machine:'mac',capability:'message'});
assert.equal(resolveRoute(new URL('https://fleet.test/assistant?view=sessions&capability=unknown')).capability,'');
""")
    assert result.returncode == 0, result.stdout + result.stderr
