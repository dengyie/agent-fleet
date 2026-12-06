// W5 alone accepts Muse refs. The generic platform/native parser stays closed.
const encoder = new TextEncoder();
const warnings = new Set(['upstream_pagination_unverified', 'catalog_stale', 'upstream_response_bounded',
  'upstream_items_bounded', 'upstream_item_invalid', 'upstream_unavailable', 'catalog_capacity_reached',
  'refresh_failed', 'refresh_interrupted', 'account_inventory_bounded']);
export const MUSE_PROTOCOLS = Object.freeze(['muse_send_v1', 'muse_cancel_v1', 'muse_decision_v1']);
export const MUSE_PROOF_ALGORITHM = 'sha256-workbench-muse-operation-v1';
const sourceStates = ['ok', 'partial', 'unavailable'];
const receiptStates = ['confirmed', 'rejected', 'unknown', 'dispatching', 'retryable'];
const object = value => value !== null && typeof value === 'object' && !Array.isArray(value);
const exact = (value, keys) => object(value) && Object.keys(value).length === keys.length && keys.every(key => Object.hasOwn(value, key));
export function freezeMuse(value) {
  if (object(value) || Array.isArray(value)) {Object.values(value).forEach(freezeMuse); Object.freeze(value);}
  return value;
}
export function invalidMuse() {
  const error = new Error('invalid_workbench_muse'); error.code = 'invalid_workbench_muse'; error.kind = 'contract'; throw error;
}
function text(value, maximum, bytes, {empty = false, whitespace = false} = {}) {
  if (typeof value !== 'string' || !empty && !value || [...value].length > maximum ||
      /[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/u.test(value) ||
      (whitespace ? /[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/ : /[\u0000-\u001f\u007f]/).test(value) ||
      encoder.encode(value).length > bytes) invalidMuse();
  return value;
}
function token(value) {
  if (typeof value !== 'string' || !/^wb1_[A-Za-z0-9_-]{36,2044}$/.test(value)) invalidMuse();
  return value;
}
function digest(value) {
  if (typeof value !== 'string' || !/^[a-f0-9]{64}$/.test(value)) invalidMuse();
  return value;
}
function decimal(value) {
  if (typeof value !== 'string' || !/^(0|[1-9][0-9]{0,15})$/.test(value) || BigInt(value) > 9007199254740991n) invalidMuse();
  return value;
}
function timestamp(value) {
  if (value === null) return null;
  text(value, 40, 40);
  const match = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})$/.exec(value);
  if (!match || !Number.isFinite(Date.parse(value))) invalidMuse();
  const [, year, month, day, hour, minute, second] = match.map(Number);
  const days = new Date(Date.UTC(year, month, 0)).getUTCDate();
  if (year < 1 || month < 1 || month > 12 || day < 1 || day > days || hour > 23 || minute > 59 || second > 59) invalidMuse();
  return value;
}
function schema(value, keys) {
  if (!exact(value, ['schema_version', ...keys]) || value.schema_version !== 1) invalidMuse();
}
function state(value, catalog = false) {
  if (!(catalog ? ['partial', 'unavailable'] : sourceStates).includes(value.source_status) ||
      !Array.isArray(value.warning_codes) || value.warning_codes.length > 10 ||
      value.warning_codes.some(code => !warnings.has(code)) || new Set(value.warning_codes).size !== value.warning_codes.length) invalidMuse();
  return {source_status: value.source_status, warning_codes: [...value.warning_codes]};
}
function capabilities(value) {
  if (!exact(value, ['read', 'message', 'control']) || Object.values(value).some(entry => typeof entry !== 'boolean')) invalidMuse();
  return {...value};
}
export function parseMuseRef(value) {
  if (!exact(value, ['kind', 'id']) || value.kind !== 'muse') invalidMuse();
  return freezeMuse({kind: 'muse', id: token(value.id)});
}
export const sameMuseRef = (left, right) => parseMuseRef(left).id === parseMuseRef(right).id;

export function parseMuseCapabilities(value) {
  schema(value, ['enabled']);
  if (typeof value.enabled !== 'boolean') invalidMuse();
  return freezeMuse({schema_version: 1, enabled: value.enabled});
}
export function parseMuseAccounts(value) {
  schema(value, ['accounts', 'source_status', 'warning_codes']);
  if (!Array.isArray(value.accounts) || value.accounts.length > 100) invalidMuse();
  const accounts = value.accounts.map(account => {
    if (!exact(account, ['account_ref', 'label'])) invalidMuse();
    return {account_ref: token(account.account_ref), label: text(account.label, 120, 512)};
  });
  if (new Set(accounts.map(account => account.account_ref)).size !== accounts.length) invalidMuse();
  return freezeMuse({schema_version: 1, accounts, ...state(value)});
}
function summary(value) {
  if (!exact(value, ['ref', 'display_name', 'project_ref', 'agent_family', 'node_ref', 'node_display_name',
    'activity_at', 'activity_state', 'capabilities', 'waiting_reason', 'deep_link', 'source_status']) ||
    value.project_ref !== null || value.agent_family !== 'muse' || value.node_ref !== null ||
    value.node_display_name !== null || value.waiting_reason !== null ||
    !['running', 'idle', 'unknown'].includes(value.activity_state) || !['partial', 'unavailable'].includes(value.source_status)) invalidMuse();
  const ref = parseMuseRef(value.ref), deep_link = '/workbench?kind=muse&ref=' + ref.id;
  if (value.deep_link !== deep_link) invalidMuse();
  return {ref, display_name: text(value.display_name, 120, 512), project_ref: null, agent_family: 'muse', node_ref: null,
    node_display_name: null, activity_at: timestamp(value.activity_at), activity_state: value.activity_state,
    capabilities: capabilities(value.capabilities), waiting_reason: null, deep_link, source_status: value.source_status};
}
export function parseMuseCatalog(value) {
  schema(value, ['items', 'next_cursor', 'source_status', 'warning_codes', 'refreshed_at']);
  if (!Array.isArray(value.items) || value.items.length > 50) invalidMuse();
  const items = value.items.map(summary);
  if (new Set(items.map(item => item.ref.id)).size !== items.length) invalidMuse();
  return freezeMuse({schema_version: 1, items, next_cursor: value.next_cursor === null ? null : token(value.next_cursor),
    ...state(value, true), refreshed_at: timestamp(value.refreshed_at)});
}
export function parseMuseRefresh(value) {
  schema(value, ['request_id_digest', 'generation', 'state', 'catalog']);
  if (!Number.isSafeInteger(value.generation) || value.generation < 1 ||
      !['refreshing', 'partial', 'unavailable'].includes(value.state)) invalidMuse();
  return freezeMuse({schema_version: 1, request_id_digest: digest(value.request_id_digest),
    generation: value.generation, state: value.state, catalog: parseMuseCatalog(value.catalog)});
}
export function parseMuseOpen(value) {
  schema(value, ['ref', 'capabilities']);
  return freezeMuse({schema_version: 1, ref: parseMuseRef(value.ref), capabilities: capabilities(value.capabilities)});
}
function hostname(value) {
  if (value === null) return null;
  text(value, 253, 253);
  if (!/^[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?$/.test(value) ||
      value.split('.').some(label => !label || label.length > 63 || label.startsWith('-') || label.endsWith('-'))) invalidMuse();
  return value;
}
function card(value) {
  if (!exact(value, ['type', 'title', 'site_host', 'status', 'step_count']) || value.type !== 'browser_activity' ||
      !['unknown', 'running', 'completed', 'failed'].includes(value.status) ||
      value.step_count !== null && (!Number.isSafeInteger(value.step_count) || value.step_count < 0 || value.step_count > 100000)) invalidMuse();
  return {type: 'browser_activity', title: text(value.title, 160, 640), site_host: hostname(value.site_host),
    status: value.status, step_count: value.step_count};
}
function event(value) {
  if (!exact(value, ['event_ref', 'sequence', 'role', 'text', 'status', 'cards']) ||
      typeof value.event_ref !== 'string' || !/^wbr_[a-f0-9]{64}$/.test(value.event_ref) ||
      !['user', 'assistant', 'system'].includes(value.role) || !['unknown', 'running', 'completed'].includes(value.status) ||
      !Array.isArray(value.cards) || value.cards.length > 8) invalidMuse();
  const result = {event_ref: value.event_ref, sequence: decimal(value.sequence), role: value.role,
    text: text(value.text, 16384, 16384, {empty: true, whitespace: true}), status: value.status, cards: value.cards.map(card)};
  if (encoder.encode(JSON.stringify(result)).length > 16384) invalidMuse();
  return result;
}
export function parseMuseHistory(value) {
  schema(value, ['ref', 'events', 'older_cursor', 'source_status', 'warning_codes']);
  if (!Array.isArray(value.events) || value.events.length > 60) invalidMuse();
  const events = value.events.map(event);
  if (new Set(events.map(row => row.event_ref)).size !== events.length ||
      new Set(events.map(row => row.sequence)).size !== events.length) invalidMuse();
  const result = {schema_version: 1, ref: parseMuseRef(value.ref), events,
    older_cursor: value.older_cursor === null ? null : token(value.older_cursor), ...state(value)};
  if (encoder.encode(JSON.stringify(result)).length > 524288) invalidMuse();
  return freezeMuse(result);
}
export function parseMuseApprovals(value) {
  schema(value, ['ref', 'items', 'source_status', 'warning_codes']);
  if (!Array.isArray(value.items) || value.items.length > 100) invalidMuse();
  const items = value.items.map(item => {
    if (!exact(item, ['approval_ref', 'summary_code', 'message_revision', 'allowed_decisions']) ||
        item.summary_code !== 'muse_permission_request' || !Array.isArray(item.allowed_decisions) ||
        item.allowed_decisions.length !== 2 || item.allowed_decisions[0] !== 'allow_once' || item.allowed_decisions[1] !== 'deny') invalidMuse();
    return {approval_ref: token(item.approval_ref), summary_code: 'muse_permission_request',
      message_revision: decimal(item.message_revision), allowed_decisions: ['allow_once', 'deny']};
  });
  if (new Set(items.map(item => item.approval_ref)).size !== items.length) invalidMuse();
  const result = {schema_version: 1, ref: parseMuseRef(value.ref), items, ...state(value)};
  if (encoder.encode(JSON.stringify(result)).length > 262144) invalidMuse();
  return freezeMuse(result);
}
function mutation(value, recovery) {
  schema(value, ['ref', 'protocol', 'token_digest', 'state', 'proof', ...(recovery ? ['recovery_state'] : [])]);
  if (!MUSE_PROTOCOLS.includes(value.protocol) || !receiptStates.includes(value.state) ||
      !exact(value.proof, ['algorithm', 'digest']) || value.proof.algorithm !== MUSE_PROOF_ALGORITHM) invalidMuse();
  const result = {schema_version: 1, ref: token(value.ref), protocol: value.protocol, token_digest: digest(value.token_digest),
    state: value.state, proof: {algorithm: MUSE_PROOF_ALGORITHM, digest: digest(value.proof.digest)}};
  if (recovery) {
    const expected = value.state === 'confirmed' ? 'confirmed' : value.state === 'rejected' ? 'rejected' : 'unknown';
    if (value.recovery_state !== expected && !(value.recovery_state === 'unavailable' && expected === 'unknown')) invalidMuse();
    result.recovery_state = value.recovery_state;
  }
  return freezeMuse(result);
}
export const parseMuseMutation = value => mutation(value, false);
export const parseMuseReceipt = value => mutation(value, true);

export function museOperationBody(protocol, payload) {
  if (!MUSE_PROTOCOLS.includes(protocol)) invalidMuse();
  const keys = protocol === 'muse_send_v1' ? ['request_id', 'text']
    : protocol === 'muse_decision_v1' ? ['request_id', 'approval_ref', 'decision'] : ['request_id'];
  if (!exact(payload, keys) || typeof payload.request_id !== 'string' ||
      !/^[A-Za-z0-9][A-Za-z0-9._~-]{0,127}$/.test(payload.request_id)) invalidMuse();
  const body = {schema_version: 1, request_id: payload.request_id};
  if (protocol === 'muse_send_v1') {
    body.text = text(payload.text, 30000, 32768, {whitespace: true});
    if (!body.text.trim()) invalidMuse();
  } else if (protocol === 'muse_decision_v1') {
    body.approval_ref = token(payload.approval_ref);
    if (!['allow_once', 'deny'].includes(payload.decision)) invalidMuse();
    body.decision = payload.decision;
  }
  if (encoder.encode(JSON.stringify(body)).length > 40960) invalidMuse();
  return freezeMuse(body);
}
function canonical(value) {
  if (!object(value)) return value;
  return Object.fromEntries(Object.keys(value).sort().map(key => [key, canonical(value[key])]));
}
async function sha256(value) {
  if (typeof globalThis.crypto?.subtle?.digest !== 'function') invalidMuse();
  const hash = await globalThis.crypto.subtle.digest('SHA-256', encoder.encode(value));
  return Array.from(new Uint8Array(hash), byte => byte.toString(16).padStart(2, '0')).join('');
}
export async function museTokenDigest(value) {
  // Request identifiers have the same grammar as an operation body.
  museOperationBody('muse_cancel_v1', {request_id: value});
  return sha256(value);
}
export async function museOperationDigest(ref, protocol, requestId, payload) {
  const identity = parseMuseRef(ref);
  if (!object(payload)) invalidMuse();
  const body = museOperationBody(protocol, {...payload, request_id: requestId});
  if (Object.hasOwn(payload, 'request_id') || Object.hasOwn(payload, 'schema_version')) invalidMuse();
  const operation = {schema_version: 1, ref: identity.id, protocol, request_id: body.request_id,
    payload: Object.fromEntries(Object.entries(body).filter(([key]) => !['schema_version', 'request_id'].includes(key)))};
  return sha256(JSON.stringify(canonical(operation)));
}
