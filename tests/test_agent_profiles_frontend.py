"""Native profile client contracts and explicit-write/recovery invariants."""
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]


def node(script):
    result = subprocess.run(['node', '--input-type=module'], cwd=ROOT, input=FIXTURES + script,
                            text=True, capture_output=True, timeout=25, check=False)
    assert result.returncode == 0, result.stdout + result.stderr


FIXTURES = r"""
import assert from 'node:assert/strict';
const id='ap_'+'a'.repeat(32),projectId='rproj_'+'b'.repeat(64),revision='c'.repeat(64),owner='owner@example.test';
const profile={profile_id:id,owner_id:owner,revision:1,display_name:'Review',machine_id:'node-a',
 registered_project_id:projectId,registered_project_owner_id:owner,registered_project_revision:revision,
 registered_project_name:'project-one',family:'codex',provider_account_id:null,provider_account_revision:null,
 model_profile_id:null,enabled:true,created_at:'2026-12-02T00:00:00Z',updated_at:'2026-12-02T00:00:00Z'};
const definition={display_name:'Review',registered_project_id:projectId,registered_project_revision:revision,
 family:'codex',provider_account_id:null,provider_account_revision:null,model_profile_id:null,enabled:true};
const targets={ok:true,registry_revision:revision,targets:[{registered_project_id:projectId,
 registered_project_revision:revision,registered_project_owner_id:owner,machine_id:'node-a',project_name:'project-one',
 observed_at:'2026-12-02T00:00:00Z',families:{codex:{installed:true,available:true},agy:{installed:true,available:true}}}]};
const snapshot={schema_version:1,execution_mode:'native_only',owner_id:owner,profile_id:id,profile_revision:1,
 machine_id:'node-a',registered_project_id:projectId,registered_project_owner_id:owner,
 registered_project_revision:revision,registered_project_name:'project-one',family:'codex',
 provider_account_id:null,provider_account_revision:null,model_profile_id:null,created_at:'2026-12-02T00:00:00Z'};
const launch={ok:true,created:true,task:{task_id:'t-123456789abc',machine:'node-a',agent_type:'codex',project:'project-one',
 requested_by:owner,state:'queued',instruction:'Inspect',created_at:'2026-12-02T00:00:00Z'},profile_snapshot:snapshot};
const memoryJournal=(operations=[])=>{let value={drafts:{},operations:structuredClone(operations)};return {
 async read(){return structuredClone(value);},async setDraft(key,text){value.drafts[key]=text;return true;},
 async saveOperation(op){value.operations=[...value.operations.filter(item=>(item.body.client_token||item.body.request_id)!==(op.body.client_token||op.body.request_id)),structuredClone(op)];return true;},
 async removeOperation(key){value.operations=value.operations.filter(item=>(item.body.client_token||item.body.request_id)!==key);return true;},
 async clearAccount(){value={drafts:{},operations:[]};return true;}};};
const fakeApi=()=>({async listAgentProfiles(){return {ok:true,profiles:[structuredClone(profile)]};},
 async getRegisteredProfileTargets(){return structuredClone(targets);},async listProviderAccounts(){return {accounts:[]};},
 async createAgentProfile(){throw new Error('unexpected create');},async mutateAgentProfile(){throw new Error('unexpected mutation');},
 async launchAgentProfile(){throw new Error('unexpected launch');},async getProfileLaunchReceipt(){throw {status:404,code:'profile_launch_not_found'};}});
"""


def test_profile_contracts_strict_bounds_and_native_only_binding():
    node(r"""
const c=await import('./frontend/assets/api/profile-contracts.js');
assert.deepEqual(c.parseAgentProfiles({ok:true,profiles:[profile]}).profiles,[profile]);
assert.deepEqual(c.parseRegisteredProfileTargets(targets),targets);
assert.deepEqual(c.parseProfileLaunchResult(launch,{profileId:id,expectedRevision:1,instruction:'Inspect'}),launch);
for(const bad of [{...profile,revision:true},{...profile,revision:2**53},{...profile,path:'/private'},
 {...profile,registered_project_owner_id:'another'},{...profile,family:'agy'},{...profile,model_profile_id:'override'}])
 assert.throws(()=>c.parseAgentProfiles({ok:true,profiles:[bad]}));
assert.throws(()=>c.parseAgentProfiles({ok:true,profiles:[profile,profile]}));
assert.throws(()=>c.parseRegisteredProfileTargets({...targets,targets:[{...targets.targets[0],families:{codex:{installed:null,available:true}}}]}));
assert.throws(()=>c.parseProfileLaunchResult({...launch,task:{...launch.task,machine:'other'}}));
assert.throws(()=>c.parseProfileLaunchResult({...launch,profile_snapshot:{...snapshot,instruction:'secret'}}));
assert.throws(()=>c.profileCreateBody({client_token:'key',profile:{...definition,machine:'override'}}));
assert.throws(()=>c.profileLaunchBody({expected_profile_revision:1,instruction:'x'.repeat(2001),client_token:'key'}));
assert.throws(()=>c.profileMutationBody({request_id:'key',expected_revision:1,patch:{}}));
assert.equal(c.profileCreateBody({client_token:'key',profile:{...definition,display_name:'  Name  '}}).profile.display_name,'Name');
assert.equal(c.profileLaunchBody({expected_profile_revision:Number.MAX_SAFE_INTEGER,instruction:' Inspect ',client_token:'key'}).instruction,' Inspect ');
assert.equal(c.profileLaunchBody({expected_profile_revision:1,instruction:'😀\nInspect',client_token:'key'}).instruction,'😀\nInspect');
for(const token of ['/leading','with/slash','back\\slash','percent%2f','white space','非ASCII','.','..',':colon']) {
 assert.throws(()=>c.profileCreateBody({client_token:token,profile:definition}));
 assert.throws(()=>c.profileLaunchBody({expected_profile_revision:1,instruction:'Inspect',client_token:token}));
}
const accountId='pa_'+'d'.repeat(32),agy={...launch,task:{...launch.task,agent_type:'agy',provider_account_id:accountId},profile_snapshot:{...snapshot,family:'agy',provider_account_id:accountId,provider_account_revision:3}};
assert.equal(c.parseProfileLaunchResult(agy).task.provider_account_id,accountId);
assert.throws(()=>c.parseProfileLaunchResult({...agy,task:{...agy.task,provider_account_id:'pa_'+'e'.repeat(32)}}));
assert.throws(()=>c.parseProfileLaunchResult({...agy,task:{...launch.task,agent_type:'agy'}}));
assert.throws(()=>c.parseProfileLaunchResult({...launch,task:{...launch.task,provider_account_id:accountId}}));
""")


def test_profile_api_wrappers_validate_before_fetch_and_keep_frozen_tokens():
    node(r"""
globalThis.window={location:{href:'https://fleet.test/agent-profiles',origin:'https://fleet.test'},sessionStorage:{getItem(){return null;}}};
const calls=[];let response={ok:true,profiles:[profile]};
globalThis.fetch=async(url,options)=>{calls.push({url,options,body:options.body&&JSON.parse(options.body)});return new Response(JSON.stringify(response),{status:200});};
const api=await import('./frontend/assets/api/client.js');
await api.listAgentProfiles();assert.ok(calls[0].url.endsWith('/workbench/agent-profiles'));
response={enabled:true};assert.deepEqual(await api.getAgentProfileCapabilities(),{enabled:true});
response={enabled:true,profiles:[profile]};await assert.rejects(api.getAgentProfileCapabilities());
response=targets;await api.getRegisteredProfileTargets();
response={ok:true,created:true,replayed:false,profile};await api.createAgentProfile({client_token:'original-create',profile:definition});
assert.equal(calls.at(-1).body.client_token,'original-create');
response=launch;await api.launchAgentProfile(id,{expected_profile_revision:1,instruction:'Inspect',client_token:'original-launch'});
await api.getProfileLaunchReceipt(id,'original-launch',{expectedRevision:1,instruction:'Inspect'});
assert.equal(calls.at(-1).options.method,'GET');assert.ok(calls.at(-1).url.endsWith('/launch-receipts/original-launch'));
const before=calls.length;await assert.rejects(api.launchAgentProfile(id,{expected_profile_revision:1,instruction:'Inspect',client_token:'x',machine:'override'}));
assert.equal(calls.length,before);
""")


def test_profile_controller_mount_resume_recovery_never_posts_and_explicit_retry_keeps_original():
    node(r"""
const {createAgentProfilesController}=await import('./frontend/assets/views/agent-profiles/controller.js');
const op={kind:'launch',profileId:id,body:{expected_profile_revision:1,instruction:'Inspect',client_token:'original'}};
const journal=memoryJournal([op]),api=fakeApi();let lookups=0,writes=[];
api.getProfileLaunchReceipt=async()=>{lookups++;throw {status:404,code:'profile_launch_not_found'};};
api.launchAgentProfile=async(key,body)=>{writes.push(structuredClone(body));return launch;};
const controller=createAgentProfilesController({api,journal});await controller.mount();
assert.equal(writes.length,0);assert.equal(lookups,1);assert.equal(controller.getState().operations[0].status,'not_found');
controller.suspend();await controller.resume();assert.equal(writes.length,0);
await controller.retryOperation('original');assert.deepEqual(writes,[op.body]);assert.equal(controller.getState().operations.length,0);
assert.equal(controller.getState().lastLaunch.task.task_id,'t-123456789abc');controller.dispose();
""")


def test_profile_controller_lost_response_double_click_and_receipt_first():
    node(r"""
const {createAgentProfilesController}=await import('./frontend/assets/views/agent-profiles/controller.js');
const api=fakeApi(),journal=memoryJournal();let writes=0,lookups=0,release;
api.launchAgentProfile=async()=>{writes++;await new Promise(resolve=>release=resolve);throw {status:503};};
api.getProfileLaunchReceipt=async()=>{lookups++;return {...launch,created:false};};
const controller=createAgentProfilesController({api,journal});await controller.mount();
const sending=controller.launch(id,'Inspect');await new Promise(resolve=>setTimeout(resolve,0));
await controller.launch(id,'Inspect');assert.equal(writes,1);release();await sending;
assert.equal(lookups,1);assert.equal(controller.getState().operations.length,0);assert.equal(controller.getState().lastLaunch.created,false);
await controller.refresh();assert.equal(writes,1);controller.dispose();
""")


def test_profile_controller_cas_and_exact_agy_account_revision_no_fallback():
    node(r"""
const {createAgentProfilesController}=await import('./frontend/assets/views/agent-profiles/controller.js');
const api=fakeApi();let writes=[];
api.listProviderAccounts=async()=>({accounts:[{account_id:'pa_'+'d'.repeat(32),machine:'node-a',name:'Work',revision:3,state:'ready',enabled:true,authorization_url:'must-not-retain'}]});
api.createAgentProfile=async body=>{writes.push(body);return {ok:true,created:true,replayed:false,profile:{...profile,revision:2}};};
api.mutateAgentProfile=async()=>{throw {status:409,code:'profile_revision_conflict'};};
const controller=createAgentProfilesController({api,journal:memoryJournal()});await controller.mount();
await controller.loadAccounts('node-a');assert.equal(controller.getState().accounts[0].authorization_url,undefined);
await controller.create({...definition,family:'agy'});assert.equal(writes.length,0,'AGY requires an explicit account pair');
await controller.create({...definition,family:'agy',provider_account_id:'pa_'+'d'.repeat(32),provider_account_revision:2});
assert.equal(writes.length,0,'stale account revision cannot become a new launch preference');
await controller.mutate(id,1,{display_name:'Changed'});
assert.equal(controller.getState().operations[0].status,'conflict');assert.equal(controller.getState().profiles[0].revision,1);
await controller.resume();assert.equal(writes.length,0);controller.dispose();
""")


def test_profile_controller_identity_late_response_and_retry_after_every_get():
    node(r"""
const {createAgentProfilesController}=await import('./frontend/assets/views/agent-profiles/controller.js');
const lifetime=new AbortController(),api=fakeApi();let release,reads=0;
api.listAgentProfiles=()=>new Promise(resolve=>release=resolve);
const controller=createAgentProfilesController({api,journal:memoryJournal(),identitySignal:lifetime.signal});
const mounting=controller.mount();await new Promise(resolve=>setTimeout(resolve,0));lifetime.abort();
release({ok:true,profiles:[profile]});await mounting;assert.equal(controller.getState().profiles.length,0);controller.dispose();
const originalNow=Date.now;let now=1000;Date.now=()=>now;
const limited=fakeApi();limited.listAgentProfiles=async()=>{reads++;throw {status:429,retryAfter:60};};
const paused=createAgentProfilesController({api:limited,journal:memoryJournal()});
try{await paused.mount();const before=reads;await paused.refresh();await paused.loadAccounts('node-a');await paused.recover();paused.suspend();await paused.resume();
 assert.equal(reads,before);assert.equal(paused.getState().retryAt,61000);now=61000;await paused.refresh();assert.equal(reads,before+1);
}finally{paused.dispose();Date.now=originalNow;}
""")


def test_profile_journal_memory_only_without_account_and_storage_failure():
    node(r"""
const {createProfileJournal}=await import('./frontend/assets/views/agent-profiles/journal.js');
globalThis.location={href:'https://fleet.test/agent-profiles'};
const journal=createProfileJournal({apiOrigin:'/api',accountId:null,indexedDB:{open(){throw new Error('must not open');}}});
assert.equal(journal.durabilityReason(),'account_identity_unavailable');
await journal.setDraft(id,'private instruction');
const op={kind:'launch',profileId:id,body:{expected_profile_revision:1,instruction:'Inspect',client_token:'original'}};
await journal.saveOperation(op);assert.equal((await journal.read()).operations[0].body.instruction,'Inspect');
assert.equal((await journal.read()).durable,false);await journal.clearAccount();
assert.deepEqual((await journal.read()).operations,[]);assert.equal((await journal.read()).drafts[id],undefined);
""")


def test_profile_controller_unknown_create_mutation_retries_original_body_and_receipt_versions():
    node(r"""
const {createAgentProfilesController}=await import('./frontend/assets/views/agent-profiles/controller.js');
const api=fakeApi(),journal=memoryJournal();let creates=[],mutations=[],first=true;
api.createAgentProfile=async body=>{creates.push(structuredClone(body));if(first){first=false;throw {status:503};}return {ok:true,created:false,replayed:true,profile};};
const controller=createAgentProfilesController({api,journal});await controller.mount();
await controller.create(definition);assert.equal(controller.getState().operations[0].status,'unknown');
await controller.refresh();controller.suspend();await controller.resume();assert.equal(creates.length,1);
const original=controller.getState().operations[0];await controller.retryOperation(original.body.client_token);
assert.deepEqual(creates,[original.body,original.body]);assert.equal(controller.getState().operations.length,0);
api.mutateAgentProfile=async(key,body)=>{mutations.push(structuredClone(body));if(mutations.length===1)throw {status:503};return {ok:true,created:false,replayed:true,profile:{...profile,revision:2,display_name:'Original change'}};};
await controller.mutate(id,1,{display_name:'Original change'});const mutation=controller.getState().operations[0];
api.listAgentProfiles=async()=>({ok:true,profiles:[{...profile,revision:3,display_name:'Latest'}]});await controller.refresh();
await controller.retryOperation(mutation.body.request_id);assert.deepEqual(mutations,[mutation.body,mutation.body]);
assert.equal(controller.getState().profiles[0].revision,3,'old mutation receipt never rolls back current list');
assert.equal(controller.getState().profiles[0].display_name,'Latest');controller.dispose();
""")


def test_profile_controller_storage_await_double_click_and_late_identity_write_response():
    node(r"""
const {createAgentProfilesController}=await import('./frontend/assets/views/agent-profiles/controller.js');
const api=fakeApi(),journal=memoryJournal();let release,persisted,writes=0;
const saved=journal.saveOperation;journal.saveOperation=async op=>{persisted=op;await new Promise(resolve=>release=resolve);return saved(op);};
api.launchAgentProfile=async()=>{writes++;return launch;};
const controller=createAgentProfilesController({api,journal});await controller.mount();
const pending=controller.launch(id,'Inspect');await new Promise(resolve=>setTimeout(resolve,0));
await controller.launch(id,'Inspect');assert.equal(controller.getState().operations.length,1);assert.equal(writes,0);
release();await pending;assert.equal(writes,1);controller.dispose();
const lifetime=new AbortController(),lateApi=fakeApi();let deliver;
lateApi.launchAgentProfile=async()=>{await new Promise(resolve=>deliver=resolve);return launch;};
const late=createAgentProfilesController({api:lateApi,journal:memoryJournal(),identitySignal:lifetime.signal});await late.mount();
const sending=late.launch(id,'Inspect');await new Promise(resolve=>setTimeout(resolve,0));lifetime.abort();deliver();await sending;
assert.equal(late.getState().lastLaunch,null);assert.deepEqual(late.getState().profiles,[]);assert.deepEqual(late.getState().operations,[]);late.dispose();
""")


def test_profile_controller_terminal_unavailable_and_full_journal_do_not_create_new_requests():
    node(r"""
const {createAgentProfilesController}=await import('./frontend/assets/views/agent-profiles/controller.js');
const operation={kind:'launch',profileId:id,body:{expected_profile_revision:1,instruction:'Inspect',client_token:'expired'}};
const api=fakeApi();let writes=0;api.getProfileLaunchReceipt=async()=>{throw {status:410};};api.launchAgentProfile=async()=>{writes++;return launch;};
const controller=createAgentProfilesController({api,journal:memoryJournal([operation])});await controller.mount();
assert.equal(controller.getState().operations[0].status,'unavailable');await controller.retryOperation('expired');await controller.launch(id,'Inspect');
assert.equal(writes,0,'an unavailable receipt requires explicit acknowledgement before any new launch');
await controller.dismissOperation('expired');await controller.launch(id,'Inspect');assert.equal(writes,1);controller.dispose();
""")


def test_profile_controller_late_lookup_cannot_resurrect_confirmed_operation_or_roll_back_write():
    node(r"""
const {createAgentProfilesController}=await import('./frontend/assets/views/agent-profiles/controller.js');
const operation={kind:'launch',profileId:id,body:{expected_profile_revision:1,instruction:'Inspect',client_token:'race-launch'}};
const api=fakeApi(),journal=memoryJournal([operation]);let rejectLookup,lookupCount=0;
api.getProfileLaunchReceipt=async()=>{lookupCount++;if(lookupCount===1)throw {status:404};return new Promise((resolve,reject)=>rejectLookup=reject);};
api.launchAgentProfile=async()=>launch;
const controller=createAgentProfilesController({api,journal});await controller.mount();
const late=controller.recover();await new Promise(resolve=>setTimeout(resolve,0));await controller.retryOperation('race-launch');
assert.equal(controller.getState().operations.length,0);rejectLookup({status:404});await late;
assert.equal(controller.getState().operations.length,0);assert.equal((await journal.read()).operations.length,0,'late 404 cannot restore successful original operation');
const originalLaunch=controller.getState().lastLaunch;await controller.recover();assert.equal(controller.getState().lastLaunch,originalLaunch);controller.dispose();
const editing=fakeApi();let deliverList;const edit=createAgentProfilesController({api:editing,journal:memoryJournal()});await edit.mount();
editing.listAgentProfiles=async()=>new Promise(resolve=>deliverList=resolve);
editing.mutateAgentProfile=async()=>({ok:true,created:true,replayed:false,profile:{...profile,revision:2,display_name:'Confirmed'}});
const refreshing=edit.refresh();await new Promise(resolve=>setTimeout(resolve,0));await edit.mutate(id,1,{display_name:'Confirmed'});
deliverList({ok:true,profiles:[profile]});await refreshing;assert.equal(edit.getState().profiles[0].revision,2);assert.equal(edit.getState().profiles[0].display_name,'Confirmed');edit.dispose();
""")
