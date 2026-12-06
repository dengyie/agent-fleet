import {parseTask} from './contracts.js';

// Native profile DTOs are independent of platform models and queue inputs.
const MAX_SAFE = Number.MAX_SAFE_INTEGER;
const PROFILE_ID = /^ap_[a-f0-9]{32}$/;
const PROJECT_ID = /^rproj_[a-f0-9]{64}$/;
const DIGEST = /^[a-f0-9]{64}$/;
const ACCOUNT_ID = /^pa_[a-f0-9]{32}$/;
const MACHINE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;
const FAMILY = /^(codex|claude_code|hermes|pi|zcode|agy)$/;
const TOKEN = /^[A-Za-z0-9][A-Za-z0-9._~-]{0,127}$/;
const object = value => value !== null && typeof value === 'object' && !Array.isArray(value);
const id = (value, pattern) => typeof value === 'string' && pattern.test(value);
const revision = value => Number.isSafeInteger(value) && value >= 1 && value <= MAX_SAFE;
const loneSurrogate = value => [...value].some(char => {const point = char.codePointAt(0); return point >= 0xd800 && point <= 0xdfff;});
const text = (value, max) => typeof value === 'string' && [...value].length >= 1 && [...value].length <= max && !/[\u0000-\u001f\u007f]/.test(value) && !loneSurrogate(value);
const instructionText = value => typeof value === 'string' && [...value].length >= 1 && [...value].length <= 2000 && value.trim().length > 0 && !value.includes('\0') && !loneSurrogate(value);
const timestamp = value => typeof value === 'string' && /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|\+00:00)$/.test(value) && Number.isFinite(Date.parse(value));
const exact = (value, keys) => object(value) && Object.keys(value).length === keys.length && Object.keys(value).every(key => keys.includes(key));
function fail() {const error = new Error('原生配置响应无效，请检查原操作回执'); error.kind = 'contract'; error.code = 'invalid_agent_profile'; throw error;}
function accountPair(value) {
  return value.family === 'agy' ? id(value.provider_account_id, ACCOUNT_ID) && revision(value.provider_account_revision)
    : value.provider_account_id === null && value.provider_account_revision === null;
}
const PROFILE_FIELDS = ['profile_id','owner_id','revision','display_name','machine_id','registered_project_id','registered_project_owner_id','registered_project_revision','registered_project_name','family','provider_account_id','provider_account_revision','model_profile_id','enabled','created_at','updated_at'];
function parseProfile(value) {
  if (!exact(value, PROFILE_FIELDS) || !id(value.profile_id, PROFILE_ID) || !text(value.owner_id,320) || !value.owner_id.trim() || !revision(value.revision)
      || !text(value.display_name,80) || value.display_name.trim() !== value.display_name || !id(value.machine_id,MACHINE)
      || !id(value.registered_project_id,PROJECT_ID) || value.registered_project_owner_id !== value.owner_id
      || !id(value.registered_project_revision,DIGEST) || !id(value.registered_project_name,MACHINE) || !id(value.family,FAMILY)
      || !accountPair(value) || value.model_profile_id !== null || typeof value.enabled !== 'boolean' || !timestamp(value.created_at) || !timestamp(value.updated_at)) fail();
  return {...value};
}
export function parseAgentProfiles(value) {
  if (!object(value) || value.ok !== true || !Array.isArray(value.profiles) || value.profiles.length > 100) fail();
  const profiles = value.profiles.map(parseProfile);
  if (new Set(profiles.map(profile => profile.profile_id)).size !== profiles.length) fail();
  return {ok:true,profiles};
}
const TARGET_FIELDS = ['registered_project_id','registered_project_revision','registered_project_owner_id','machine_id','project_name','observed_at','families'];
function parseTarget(value) {
  if (!exact(value,TARGET_FIELDS) || !id(value.registered_project_id,PROJECT_ID) || !id(value.registered_project_revision,DIGEST)
      || !text(value.registered_project_owner_id,320) || !value.registered_project_owner_id.trim() || !id(value.machine_id,MACHINE) || !id(value.project_name,MACHINE)
      || value.observed_at !== null && !timestamp(value.observed_at) || !object(value.families) || Object.keys(value.families).length > 6) fail();
  const families = {};
  for (const [family,facts] of Object.entries(value.families)) {
    if (!id(family,FAMILY) || !exact(facts,['installed','available']) || typeof facts.installed !== 'boolean' && facts.installed !== null
        || typeof facts.available !== 'boolean' || facts.available !== (facts.installed === true) || value.observed_at === null && facts.installed !== null) fail();
    families[family] = {installed:facts.installed,available:facts.available};
  }
  return {...value,families};
}
export function parseRegisteredProfileTargets(value) {
  if (!object(value) || value.ok !== true || !id(value.registry_revision,DIGEST) || !Array.isArray(value.targets) || value.targets.length > 200) fail();
  const targets = value.targets.map(parseTarget);
  if (new Set(targets.map(target => target.registered_project_id)).size !== targets.length) fail();
  return {ok:true,registry_revision:value.registry_revision,targets};
}
const DEFINITION_FIELDS = ['display_name','registered_project_id','registered_project_revision','family','provider_account_id','provider_account_revision','model_profile_id','enabled'];
function validateDefinition(value,{partial=false}={}) {
  if (!object(value) || Object.keys(value).some(key => !DEFINITION_FIELDS.includes(key))
      || !partial && !['display_name','registered_project_id','registered_project_revision','family'].every(key => Object.hasOwn(value,key))) fail();
  if (Object.hasOwn(value,'display_name') && (!text(value.display_name,256) || !text(value.display_name.trim(),80))) fail();
  if (Object.hasOwn(value,'registered_project_id') && !id(value.registered_project_id,PROJECT_ID)) fail();
  if (Object.hasOwn(value,'registered_project_revision') && !id(value.registered_project_revision,DIGEST)) fail();
  if (Object.hasOwn(value,'family') && !id(value.family,FAMILY)) fail();
  if (Object.hasOwn(value,'enabled') && typeof value.enabled !== 'boolean') fail();
  if (Object.hasOwn(value,'model_profile_id') && value.model_profile_id !== null) fail();
  if (Object.hasOwn(value,'provider_account_id') && value.provider_account_id !== null && !id(value.provider_account_id,ACCOUNT_ID)) fail();
  if (Object.hasOwn(value,'provider_account_revision') && value.provider_account_revision !== null && !revision(value.provider_account_revision)) fail();
  if (!partial && !accountPair({...value,provider_account_id:value.provider_account_id ?? null,provider_account_revision:value.provider_account_revision ?? null})) fail();
  return {...value};
}
export function profileCreateBody(value) {
  if (!exact(value,['client_token','profile']) || !id(value.client_token,TOKEN)) fail();
  const profile = validateDefinition(value.profile); profile.display_name = profile.display_name.trim();
  if (profile.enabled === undefined) profile.enabled = true;
  if (profile.provider_account_id === undefined) profile.provider_account_id = null;
  if (profile.provider_account_revision === undefined) profile.provider_account_revision = null;
  if (profile.model_profile_id === undefined) profile.model_profile_id = null;
  return {client_token:value.client_token,profile};
}
export function profileMutationBody(value) {
  if (!exact(value,['request_id','expected_revision','patch']) || !id(value.request_id,TOKEN) || !revision(value.expected_revision) || !object(value.patch) || !Object.keys(value.patch).length) fail();
  return {request_id:value.request_id,expected_revision:value.expected_revision,patch:validateDefinition(value.patch,{partial:true})};
}
export function profileLaunchBody(value) {
  if (!(exact(value,['expected_profile_revision','instruction','client_token']) || exact(value,['expected_profile_revision','instruction','client_token','model_profile_id']))
      || !revision(value.expected_profile_revision) || !id(value.client_token,TOKEN) || !instructionText(value.instruction) || Object.hasOwn(value,'model_profile_id') && value.model_profile_id !== null) fail();
  return {expected_profile_revision:value.expected_profile_revision,instruction:value.instruction,client_token:value.client_token};
}
const SNAPSHOT_FIELDS = ['schema_version','execution_mode','owner_id','profile_id','profile_revision','machine_id','registered_project_id','registered_project_owner_id','registered_project_revision','registered_project_name','family','provider_account_id','provider_account_revision','model_profile_id','created_at'];
function parseSnapshot(value) {
  if (!exact(value,SNAPSHOT_FIELDS) || value.schema_version !== 1 || value.execution_mode !== 'native_only'
      || !text(value.owner_id,320) || !value.owner_id.trim() || !id(value.profile_id,PROFILE_ID) || !revision(value.profile_revision)
      || !id(value.machine_id,MACHINE) || !id(value.registered_project_id,PROJECT_ID) || value.registered_project_owner_id !== value.owner_id
      || !id(value.registered_project_revision,DIGEST) || !id(value.registered_project_name,MACHINE) || !id(value.family,FAMILY)
      || !accountPair(value) || value.model_profile_id !== null || !timestamp(value.created_at)) fail();
  return {...value};
}
const TASK_FIELDS = ['task_id','machine','agent_type','project','state','requested_by','created_at','expires_at','instruction','session_id','provider_account_id','result','gate'];
function parseTaskSafe(value) {
  if (!object(value) || Object.keys(value).some(key => !TASK_FIELDS.includes(key)) || !id(value.task_id,/^t-[a-f0-9]{12}$/)
      || !id(value.machine,MACHINE) || !id(value.agent_type,FAMILY) || !id(value.project,MACHINE)
      || !['queued','leased','running','succeeded','failed','cancelled','expired','paused'].includes(value.state)
      || !text(value.requested_by,320) || !timestamp(value.created_at) || !instructionText(value.instruction)
      || value.expires_at !== undefined && value.expires_at !== null && !timestamp(value.expires_at)
      || value.session_id !== undefined && !text(value.session_id,128)
      || value.provider_account_id !== undefined && !id(value.provider_account_id,ACCOUNT_ID)) fail();
  return parseTask({ok:true,task:value}).task;
}
export function parseProfileLaunchResult(value,expected={}) {
  if (!exact(value,['ok','created','task','profile_snapshot']) || value.ok !== true || typeof value.created !== 'boolean') fail();
  const task = parseTaskSafe(value.task), snapshot = parseSnapshot(value.profile_snapshot);
  if (expected.profileId && snapshot.profile_id !== expected.profileId || expected.expectedRevision !== undefined && snapshot.profile_revision !== expected.expectedRevision
      || expected.instruction !== undefined && task.instruction !== expected.instruction || snapshot.machine_id !== task.machine
      || snapshot.registered_project_name !== task.project || snapshot.family !== task.agent_type || snapshot.owner_id !== task.requested_by
      || (task.provider_account_id ?? null) !== snapshot.provider_account_id) fail();
  return {ok:true,created:value.created,task,profile_snapshot:snapshot};
}
export function parseProfileMutationResult(value) {
  if (!exact(value,['ok','created','replayed','profile']) || value.ok !== true || typeof value.created !== 'boolean' || typeof value.replayed !== 'boolean' || value.replayed === value.created) fail();
  return {ok:true,created:value.created,replayed:value.replayed,profile:parseProfile(value.profile)};
}
export const parseProfileCreateResult = parseProfileMutationResult;
export const parseProfileLaunchReceipt = parseProfileLaunchResult;
export {PROFILE_ID,PROJECT_ID,TOKEN,MAX_SAFE};
