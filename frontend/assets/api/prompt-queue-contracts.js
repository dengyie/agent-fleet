// Public queue schema v1. Revisions stay decimal strings across the HTTP boundary.
const STATES = ['pending','paused','blocked','committed','received','running','unknown','succeeded','failed','cancelled','expired','rejected'];
const ACTIONS = ['edit','move','cancel','pause','resume'];
const object = value => value && typeof value === 'object' && !Array.isArray(value);
const id = value => typeof value === 'string' && /^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/.test(value);
function invalid() { const error = new Error('待发队列响应无效，请重新读取原操作'); error.kind = 'contract'; error.code = 'invalid_prompt_queue'; throw error; }
function revision(value) { if (typeof value !== 'string' || !/^(0|[1-9]\d{0,18})$/.test(value) || BigInt(value) > 9223372036854775807n) invalid(); return value; }
function identity(value) { if (!id(value)) invalid(); return value; }
export function validPromptText(value) { return typeof value === 'string' && !!value.trim() && [...value].length <= 2000 && new TextEncoder().encode(value).length <= 8000; }
export function parseInputCapabilities(value) {
  if (!object(value)) invalid();
  const result = {};
  for (const key of ['queue','steer']) if (value[key] !== undefined) {
    const row = value[key]; if (!object(row)) invalid();
    result[key] = {supported: row.supported === true, available: row.supported === true && row.available === true,
      reason_code: typeof row.reason_code === 'string' ? row.reason_code.slice(0,96) : '',
      ...(Number.isSafeInteger(row.schema_version) ? {schema_version:row.schema_version} : {})};
    if (key === 'queue' && row.schema_version !== undefined && row.schema_version !== 1) result[key].available = false;
  }
  return result;
}
function item(value) {
  if (!object(value) || !STATES.includes(value.state) || value.text !== null && typeof value.text !== 'string' ||
      value.text !== null && ([...value.text].length > 2000 || new TextEncoder().encode(value.text).length > 8000) ||
      !Number.isSafeInteger(value.body_revision) || value.body_revision < 1 ||
      !Array.isArray(value.allowed_actions) || value.allowed_actions.some(action => !ACTIONS.includes(action))) invalid();
  const result = {item_id:identity(value.item_id),state:value.state,text:value.text,body_revision:value.body_revision,
    command_id:value.command_id == null ? null : identity(value.command_id),allowed_actions:[...new Set(value.allowed_actions)]};
  for (const key of ['created_at','expires_at','updated_at','terminal_at']) if (value[key] != null) {
    if (typeof value[key] !== 'string' || value[key].length > 40 || !Number.isFinite(Date.parse(value[key]))) invalid();
    result[key] = value[key];
  }
  for (const key of ['reason_code']) if (value[key] != null) {
    if (typeof value[key] !== 'string' || value[key].length > 96) invalid(); result[key] = value[key];
  }
  if (value.receipt_status !== undefined) {
    if (!['','pending','queued','delivered','accepted','executing','succeeded','failed','expired','rejected','cancelled','already_finished'].includes(value.receipt_status)) invalid();
    result.receipt_status = value.receipt_status;
  }
  if (value.submitted_by !== undefined) {
    if (typeof value.submitted_by !== 'string' || !value.submitted_by || value.submitted_by.length > 256) invalid();
    result.submitted_by = value.submitted_by;
  }
  return result;
}
export function parsePromptQueueSnapshot(data) {
  if (!object(data) || data.schema_version !== 1 || !Array.isArray(data.items) || data.items.length > 50 || !object(data.capabilities)) invalid();
  const result = {schema_version:1,session_id:identity(data.session_id),revision:revision(data.revision),capabilities:{},
    active:data.active == null ? null : item(data.active),items:data.items.map(item),barrier:null};
  for (const action of ['enqueue',...ACTIONS,'acknowledge_failure']) result.capabilities[action] = data.capabilities[action] === true;
  if (data.barrier != null) {
    if (!object(data.barrier) || typeof data.barrier.code !== 'string' || data.barrier.code.length > 96) invalid();
    result.barrier = {code:data.barrier.code,command_id:data.barrier.command_id == null ? null : identity(data.barrier.command_id)};
  }
  if (new Set(result.items.map(row => row.item_id)).size !== result.items.length) invalid();
  return result;
}
export function parsePromptQueueSubmission(data) {
  if (!object(data) || typeof data.replayed !== 'boolean') invalid();
  return {item:item(data.item),revision:revision(data.revision),replayed:data.replayed};
}
export function parsePromptQueueMutation(data) {
  if (!object(data) || !object(data.receipt) || !['accepted','rejected'].includes(data.receipt.outcome)) invalid();
  const receipt = {request_id:identity(data.receipt.request_id),outcome:data.receipt.outcome,
    applied_revision:data.receipt.applied_revision == null ? null : revision(data.receipt.applied_revision)};
  if (data.receipt.error != null) {
    if (!object(data.receipt.error) || typeof data.receipt.error.code !== 'string' || data.receipt.error.code.length > 96 || !Number.isInteger(data.receipt.error.status)) invalid();
    receipt.error = {code:data.receipt.error.code,status:data.receipt.error.status};
  }
  return {receipt,snapshot:parsePromptQueueSnapshot(data.snapshot)};
}
export function parsePromptQueueLookup(data) { return data?.receipt ? parsePromptQueueMutation(data) : parsePromptQueueSubmission(data); }
export function parsePromptQueueHistory(data) {
  if (!object(data) || data.schema_version !== 1 || !Array.isArray(data.items) || data.items.length > 50 ||
      data.next_cursor != null && (typeof data.next_cursor !== 'string' || data.next_cursor.length > 1024)) invalid();
  return {schema_version:1,session_id:identity(data.session_id),items:data.items.map(item),next_cursor:data.next_cursor ?? null};
}
