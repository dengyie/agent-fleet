// Workbench DTOs are source summaries, never a new execution authority.
import {parseMuseRef} from './workbench-muse-contracts.js';
const KINDS = ['platform', 'native'];
const STATUSES = ['ok', 'partial', 'unavailable'];
const object = value => value !== null && typeof value === 'object' && !Array.isArray(value);
function invalid() {
  const error = new Error('工作台响应无效，请重新读取目录');
  error.kind = 'contract'; error.code = 'invalid_workbench';
  throw error;
}
function text(value, maximum, nullable = false) {
  if (nullable && value === null) return null;
  if (typeof value !== 'string' || value.length > maximum || /[\u0000-\u0008\u000b\u000c\u000e-\u001f]/.test(value)) invalid();
  return value;
}
function token(value) {
  if (typeof value !== 'string' || !/^wb1_[A-Za-z0-9_-]{36,2044}$/.test(value)) invalid();
  return value;
}
export function parseWorkbenchRef(value, kind) {
  if (value?.kind === 'muse' && (!kind || kind === 'muse')) return parseMuseRef(value);
  if (!object(value) || !KINDS.includes(value.kind) || kind && value.kind !== kind) invalid();
  return {kind: value.kind, id: token(value.id)};
}
export function parseWorkbenchCapabilities(value) {
  if (!object(value) || value.enabled !== true || !Array.isArray(value.allowed_source_kinds) ||
      value.allowed_source_kinds.some(kind => !KINDS.includes(kind)) ||
      new Set(value.allowed_source_kinds).size !== value.allowed_source_kinds.length ||
      Object.hasOwn(value, 'inbox_enabled') && typeof value.inbox_enabled !== 'boolean') invalid();
  // Older Hubs do not advertise the independent inbox gate. Keep it closed.
  return {enabled: true, allowed_source_kinds: [...value.allowed_source_kinds],
    ...(Object.hasOwn(value, 'inbox_enabled') ? {inbox_enabled: value.inbox_enabled} : {})};
}
function item(value, kind) {
  if (!object(value) || !['running', 'idle', 'unknown'].includes(value.activity_state) ||
      !STATUSES.includes(value.source_status) || !object(value.capabilities)) invalid();
  const ref = parseWorkbenchRef(value.ref, kind);
  const capabilities = {};
  for (const key of Object.keys(value.capabilities)) {
    if (!/^[a-z][a-z_]{0,47}$/.test(key) || typeof value.capabilities[key] !== 'boolean') invalid();
    // Only capabilities understood by this reader can become UI actions.
    if (['read', 'message', 'control'].includes(key)) capabilities[key] = value.capabilities[key];
  }
  if (Object.keys(value.capabilities).length > 16) invalid();
  const expectedLink = '/workbench?kind=' + ref.kind + '&ref=' + encodeURIComponent(ref.id);
  if (value.deep_link !== expectedLink) invalid();
  const activity = text(value.activity_at, 40, true);
  if (activity !== null && !Number.isFinite(Date.parse(activity))) invalid();
  return {ref, display_name: text(value.display_name, 512), project_ref: text(value.project_ref, 2048, true),
    agent_family: text(value.agent_family, 64, true), node_ref: text(value.node_ref, 2048, true),
    node_display_name: text(value.node_display_name, 256, true), activity_at: activity,
    activity_state: value.activity_state, capabilities, waiting_reason: text(value.waiting_reason, 128, true),
    deep_link: expectedLink, source_status: value.source_status};
}
export function parseWorkbenchPage(value, kind) {
  if (!KINDS.includes(kind) || !object(value) || !Array.isArray(value.items) || value.items.length > 100 ||
      !STATUSES.includes(value.source_status) || !Array.isArray(value.partial_sources) ||
      value.partial_sources.some(source => source !== kind) || new Set(value.partial_sources).size !== value.partial_sources.length ||
      value.source_status === 'ok' && value.partial_sources.length ||
      value.source_status !== 'ok' && !value.partial_sources.includes(kind)) invalid();
  const items = value.items.map(row => item(row, kind));
  if (new Set(items.map(row => row.ref.id)).size !== items.length) invalid();
  if (value.source_status === 'unavailable' && items.length) invalid();
  return {items, next_cursor: value.next_cursor === null ? null : token(value.next_cursor),
    source_status: value.source_status, partial_sources: [...value.partial_sources]};
}
export function parseWorkbenchOpen(value, kind) {
  if (!object(value) || !KINDS.includes(kind)) invalid();
  const path = text(value.deep_link, 1024);
  const pattern = kind === 'platform' ? /^\/conversation\/([A-Za-z0-9._~-]{1,128})$/
    : /^\/session\/([A-Za-z0-9._~-]{1,128})\?view=chat$/;
  const match = pattern.exec(path);
  if (!match || ['.', '..'].includes(match[1])) invalid();
  return {deep_link: path};
}
