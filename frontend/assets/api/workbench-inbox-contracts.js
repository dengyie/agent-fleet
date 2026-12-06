// Bounded inbox metadata and canonical source links; no UI or network effects.
const KINDS = ['platform', 'native', 'queue', 'workflow'];
const SUMMARIES = Object.freeze({
  native_pending_question: '原生会话有待处理的问题', native_failed: '原生会话执行失败', native_unknown: '原生会话结果待核实',
  platform_failed: '平台执行失败', platform_unknown: '平台执行结果待核实', platform_waiting_approval: '平台执行正在等待批准',
  queue_unknown: '排队消息的执行结果待核实', workflow_failed: '协作步骤执行失败', workflow_unknown: '协作步骤结果待核实',
  workflow_waiting_acceptance: '协作交付正在等待验收',
});
const WARNINGS = ['source_partial', 'source_unavailable', 'scan_incomplete', 'evidence_unavailable', 'source_changed', 'authorization_unavailable'];
const ITEM_KEYS = ['item_id', 'source_kind', 'source_ref', 'occurrence_revision', 'source_revision', 'notice_class', 'summary',
  'deep_link', 'state', 'resolved', 'occurred_at', 'read_at', 'resolved_at', 'source_status'];
const TOKEN = /^wb1_[A-Za-z0-9_-]{36,2044}$/;
const ITEM = /^wbi_[a-f0-9]{32}$/;
const SOURCE_STATUS = ['ok', 'partial', 'unavailable'];
function invalid() { throw new TypeError('invalid_inbox_response'); }
function exact(value, keys) {
  if (!value || typeof value !== 'object' || Array.isArray(value) || Object.keys(value).length !== keys.length || keys.some(key => !Object.hasOwn(value, key))) invalid();
}
function matches(pattern, value) { return typeof value === 'string' && pattern.exec(value)?.[0] === value; }
function uniqueSubset(value, values) { return Array.isArray(value) && value.length <= values.length && new Set(value).size === value.length && value.every(item => values.includes(item)); }
function timestamp(value) {
  if (!matches(/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z$/, value)) return false;
  const milliseconds = Date.parse(value);
  return Number.isFinite(milliseconds) && new Date(milliseconds).toISOString().slice(0, 19) === value.slice(0, 19);
}
export function inboxItemId(value) { return matches(ITEM, value) ? value : null; }
export function parseInboxCapabilities(value) {
  exact(value, ['enabled', 'allowed_source_kinds']);
  if (typeof value.enabled !== 'boolean' || !uniqueSubset(value.allowed_source_kinds, KINDS) || !value.enabled && value.allowed_source_kinds.length) invalid();
  return Object.freeze({enabled: value.enabled, allowed_source_kinds: Object.freeze([...value.allowed_source_kinds])});
}
export function parseInboxItem(value) {
  exact(value, ITEM_KEYS);
  if (!inboxItemId(value.item_id) || !KINDS.includes(value.source_kind) || !Object.hasOwn(SUMMARIES, value.notice_class)
    || !value.notice_class.startsWith(value.source_kind + '_') || value.summary !== SUMMARIES[value.notice_class]
    || ![value.source_ref, value.occurrence_revision, value.source_revision].every(token => matches(TOKEN, token))
    || value.deep_link !== '/workbench?inbox=' + value.item_id || !timestamp(value.occurred_at)
    || !SOURCE_STATUS.includes(value.source_status) || typeof value.resolved !== 'boolean'
    || value.read_at !== null && !timestamp(value.read_at) || value.resolved_at !== null && !timestamp(value.resolved_at)
    || value.state !== (value.read_at === null ? 'unread' : 'read') || value.resolved !== (value.resolved_at !== null)) invalid();
  return Object.freeze({...value});
}
export function parseInboxPage(value, {allowedKinds = KINDS} = {}) {
  exact(value, ['items', 'next_cursor', 'source_status', 'partial_sources', 'warning_codes']);
  if (!Array.isArray(value.items) || value.items.length > 100 || value.next_cursor !== null && !matches(TOKEN, value.next_cursor)
    || !SOURCE_STATUS.includes(value.source_status) || !uniqueSubset(value.partial_sources, allowedKinds)
    || !uniqueSubset(value.warning_codes, WARNINGS) || value.source_status === 'ok' && value.partial_sources.length) invalid();
  const items = value.items.map(parseInboxItem);
  if (new Set(items.map(row => row.item_id)).size !== items.length || items.some(row => !allowedKinds.includes(row.source_kind))) invalid();
  return Object.freeze({...value, items: Object.freeze(items), partial_sources: Object.freeze([...value.partial_sources]), warning_codes: Object.freeze([...value.warning_codes])});
}
export function parseInboxOpenLink(value, sourceKinds = KINDS) {
  exact(value, ['deep_link']);
  const kinds = typeof sourceKinds === 'string' ? [sourceKinds] : sourceKinds;
  if (!uniqueSubset(kinds, KINDS) || typeof value.deep_link !== 'string' || value.deep_link.length > 512) invalid();
  const link = value.deep_link;
  if (/[^\x21-\x7e]|[\\#]/.test(link)) invalid();
  if (kinds.includes('platform') && /^\/conversation\/[A-Za-z0-9._~-]{1,128}$/.test(link) && !['.', '..'].includes(link.split('/').at(-1))) return link;
  const native = /^\/session\/([A-Za-z0-9._~-]{1,128})(?:\?view=chat)?$/.exec(link);
  if ((kinds.includes('native') || kinds.includes('queue')) && native && !['.', '..'].includes(native[1])) return link;
  if (kinds.includes('workflow') && link.startsWith('/assistant?workflow=')) {
    const encoded = link.slice('/assistant?workflow='.length);
    let decoded;
    try { decoded = decodeURIComponent(encoded); } catch (error) { invalid(); }
    if (matches(/^[A-Za-z0-9][A-Za-z0-9._:~-]{0,127}$/, decoded) && encoded === encodeURIComponent(decoded)) return link;
  }
  invalid();
}
