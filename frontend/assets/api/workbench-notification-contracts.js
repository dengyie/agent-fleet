// Exact notification DTOs and secret-free browser intents. No network or UI.
const NOTICE_CLASSES = Object.freeze(['native_pending_question', 'native_failed', 'native_unknown', 'platform_failed',
  'platform_unknown', 'platform_waiting_approval', 'queue_unknown', 'workflow_failed', 'workflow_unknown', 'workflow_waiting_acceptance']);
const PREVIEW_SUMMARIES = Object.freeze(['原生会话有待处理的问题', '原生会话执行失败', '原生会话结果待核实', '平台执行失败',
  '平台执行结果待核实', '平台执行正在等待批准', '排队消息的执行结果待核实', '协作步骤执行失败', '协作步骤结果待核实', '协作交付正在等待验收']);
export const NOTIFICATION_GENERIC_BODY = '有一项工作需要处理，登录后查看最新状态。';
export const NOTIFICATION_PREFERENCE_FIELDS = Object.freeze(['enabled', 'preview', 'notice_classes', 'muted_sources',
  'quiet_enabled', 'quiet_start_minute', 'quiet_end_minute', 'timezone']);
const DEVICE_FIELDS = ['device_id', 'revision', 'enabled', 'created_s', 'updated_s'];
const INTENT_FIELDS = ['kind', 'deviceId', 'clientToken', 'expectedRevision', 'requestDigest', 'createdAt'];
const DEVICE = /^nd_[a-f0-9]{32}$/;
const DIGEST = /^[a-f0-9]{64}$/;
const object = value => value !== null && typeof value === 'object' && !Array.isArray(value);
const bytes = value => new TextEncoder().encode(value).length;
const matches = (pattern, value) => typeof value === 'string' && pattern.exec(value)?.[0] === value;
const integer = (value, min, max) => Number.isSafeInteger(value) && value >= min && value <= max;
function invalid() {const error = new TypeError('invalid_notification_contract'); error.code = 'invalid_notification_contract'; error.kind = 'contract'; throw error;}
function exact(value, keys) {if (!object(value) || Object.keys(value).length !== keys.length || keys.some(key => !Object.hasOwn(value, key))) invalid();}
function freeze(value) {if (value && typeof value === 'object') {Object.values(value).forEach(freeze); Object.freeze(value);} return value;}
function copy(value) {return JSON.parse(JSON.stringify(value));}
const validUnicode = value => !/[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/.test(value);
function account(value) {if (typeof value !== 'string' || !value.trim() || [...value].length > 254 || /[\u0000-\u001f\u007f]/.test(value) || !validUnicode(value)) invalid(); return value;}
export function notificationAccountId(value) {return account(value);}
export function notificationDeviceId(value) {if (!matches(DEVICE, value)) invalid(); return value;}
export function notificationClientToken(value) {if (typeof value !== 'string' || [...value].length < 1 || [...value].length > 128 || value.trim() !== value || /[\u0000-\u001f\u007f]/.test(value) || !validUnicode(value)) invalid(); return value;}
function revision(value, zero = false) {if (!matches(zero ? /^(0|[1-9]\d{0,15})$/ : /^[1-9]\d{0,15}$/, value) || BigInt(value) > BigInt(Number.MAX_SAFE_INTEGER)) invalid(); return value;}
function base64url(value, length) {
  if (!matches(/^[A-Za-z0-9_-]+$/, value) || value.length > 128) invalid();
  let decoded;
  try {decoded = Uint8Array.from(atob(value.replace(/-/g, '+').replace(/_/g, '/') + '='.repeat((4 - value.length % 4) % 4)), ch => ch.charCodeAt(0));} catch (_) {invalid();}
  const encoded = btoa(String.fromCharCode(...decoded)).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  if (decoded.length !== length || encoded !== value || length === 65 && decoded[0] !== 4) invalid();
  return value;
}
export function parseNotificationCapabilities(value) {
  exact(value, ['enabled', 'dispatch_enabled', 'public_key']);
  if (typeof value.enabled !== 'boolean' || typeof value.dispatch_enabled !== 'boolean' || value.dispatch_enabled && !value.enabled) invalid();
  if (value.dispatch_enabled) base64url(value.public_key, 65); else if (value.public_key !== null) invalid();
  return freeze({...value});
}
export function notificationPreferencesBody(value) {
  exact(value, NOTIFICATION_PREFERENCE_FIELDS);
  for (const key of ['enabled', 'preview', 'quiet_enabled']) if (typeof value[key] !== 'boolean') invalid();
  if (!Array.isArray(value.notice_classes) || value.notice_classes.length > NOTICE_CLASSES.length ||
      new Set(value.notice_classes).size !== value.notice_classes.length || value.notice_classes.some(item => !NOTICE_CLASSES.includes(item))) invalid();
  if (!Array.isArray(value.muted_sources) || value.muted_sources.length > 256 || new Set(value.muted_sources).size !== value.muted_sources.length || value.muted_sources.some(item => !matches(DIGEST, item))) invalid();
  if (!integer(value.quiet_start_minute, 0, 1439) || !integer(value.quiet_end_minute, 0, 1439) || value.quiet_enabled && value.quiet_start_minute === value.quiet_end_minute) invalid();
  if (typeof value.timezone !== 'string' || value.timezone.length > 128 || !matches(/^[A-Za-z0-9_+-]+(?:\/[A-Za-z0-9_+-]+){0,3}$/, value.timezone)) invalid();
  // Server ZoneInfo is authoritative. The browser rejects names it cannot
  // interpret, instead of pretending that its local fixed offset is that zone.
  try {new Intl.DateTimeFormat('en', {timeZone: value.timezone});} catch (_) {invalid();}
  return freeze(copy(value));
}
export function parseNotificationPreferences(value, accountId) {
  exact(value, ['owner_id', 'revision', ...NOTIFICATION_PREFERENCE_FIELDS]);
  account(value.owner_id); if (accountId !== undefined && value.owner_id !== account(accountId)) invalid();
  revision(value.revision, true);
  return freeze({owner_id: value.owner_id, revision: value.revision,
    ...notificationPreferencesBody(Object.fromEntries(NOTIFICATION_PREFERENCE_FIELDS.map(key => [key, value[key]])))});
}
function device(value) {
  exact(value, DEVICE_FIELDS); notificationDeviceId(value.device_id); revision(value.revision);
  if (typeof value.enabled !== 'boolean' || ![value.created_s, value.updated_s].every(number => typeof number === 'number' && Number.isFinite(number) && number >= 0 && number <= 253402300799) || value.updated_s < value.created_s) invalid();
  return freeze({...value});
}
export function parseNotificationDevices(value) {
  exact(value, ['devices']); if (!Array.isArray(value.devices) || value.devices.length > 16) invalid();
  const devices = value.devices.map(device); if (new Set(devices.map(item => item.device_id)).size !== devices.length) invalid();
  return freeze({devices});
}
export function notificationSubscription(value) {
  exact(value, ['endpoint', 'keys']); exact(value.keys, ['p256dh', 'auth']);
  if (typeof value.endpoint !== 'string' || bytes(value.endpoint) > 2048 || /[^\x21-\x7e]|\\/.test(value.endpoint)) invalid();
  let url; try {url = new URL(value.endpoint);} catch (_) {invalid();}
  if (url.protocol !== 'https:' || url.username || url.password || url.hash || url.port && url.port !== '443' || !url.hostname || !url.pathname.startsWith('/')) invalid();
  base64url(value.keys.p256dh, 65); base64url(value.keys.auth, 16);
  return freeze(copy(value));
}
export function notificationBindBody(value) {
  exact(value, ['client_token', 'expected_revision', 'subscription']); notificationClientToken(value.client_token);
  if (value.expected_revision !== null) revision(value.expected_revision, true);
  return freeze({client_token: value.client_token, expected_revision: value.expected_revision, subscription: notificationSubscription(value.subscription)});
}
export function notificationRevokeBody(value) {
  exact(value, ['client_token', 'expected_revision']); notificationClientToken(value.client_token); revision(value.expected_revision);
  return freeze({...value});
}
export function notificationSavePreferencesBody(value) {
  exact(value, ['client_token', 'expected_revision', 'preferences']); notificationClientToken(value.client_token); revision(value.expected_revision, true);
  return freeze({client_token: value.client_token, expected_revision: value.expected_revision, preferences: notificationPreferencesBody(value.preferences)});
}
export function parseNotificationIntent(value) {
  exact(value, INTENT_FIELDS); if (!['bind', 'revoke', 'preferences'].includes(value.kind)) invalid();
  notificationClientToken(value.clientToken); if (!matches(DIGEST, value.requestDigest) || !integer(value.createdAt, 0, Number.MAX_SAFE_INTEGER)) invalid();
  if (value.kind === 'preferences') {if (value.deviceId !== null) invalid(); revision(value.expectedRevision, true);}
  else {notificationDeviceId(value.deviceId); if (value.kind === 'bind' && value.expectedRevision === null) {} else revision(value.expectedRevision, value.kind === 'bind');}
  return freeze(copy(value));
}
export function parseNotificationReceipt(value, suppliedIntent, accountId) {
  const intent = parseNotificationIntent(suppliedIntent), key = intent.kind === 'preferences' ? 'preferences' : 'device';
  exact(value, Object.hasOwn(value || {}, 'replayed') ? [key, 'replayed'] : [key]);
  if (Object.hasOwn(value, 'replayed') && typeof value.replayed !== 'boolean') invalid();
  const expected = String(BigInt(intent.expectedRevision || '0') + 1n);
  const result = key === 'device' ? device(value.device) : parseNotificationPreferences(value.preferences, accountId);
  if (result.revision !== expected || key === 'device' && (result.device_id !== intent.deviceId || result.enabled !== (intent.kind === 'bind'))) invalid();
  return freeze({[key]: result, ...(Object.hasOwn(value, 'replayed') ? {replayed: value.replayed} : {})});
}
function stable(value) {return Array.isArray(value) ? value.map(stable) : object(value) ? Object.fromEntries(Object.keys(value).sort().map(key => [key, stable(value[key])])) : value;}
export async function notificationRequestDigest(kind, value) {
  const body = kind === 'bind' ? notificationBindBody(value) : kind === 'revoke' ? notificationRevokeBody(value)
    : kind === 'preferences' ? notificationSavePreferencesBody(value) : invalid();
  const raw = new TextEncoder().encode(JSON.stringify(stable({kind, body})));
  if (raw.length > 32768) invalid();
  const result = await globalThis.crypto.subtle.digest('SHA-256', raw);
  return [...new Uint8Array(result)].map(byte => byte.toString(16).padStart(2, '0')).join('');
}
export async function verifyNotificationReceipt(value, suppliedIntent, accountId) {
  const intent = parseNotificationIntent(suppliedIntent), receipt = parseNotificationReceipt(value, intent, accountId);
  // A preference receipt contains its complete public snapshot, so prove it
  // matches the original intent without persisting the user's editing body.
  // Device receipts intentionally omit subscription material: their original
  // token lookup, device ID and exact next revision are the available proof.
  if (intent.kind === 'preferences') {
    const preferences = Object.fromEntries(NOTIFICATION_PREFERENCE_FIELDS.map(key => [key, receipt.preferences[key]]));
    const digest = await notificationRequestDigest('preferences', {client_token: intent.clientToken,
      expected_revision: intent.expectedRevision, preferences});
    if (digest !== intent.requestDigest) invalid();
  }
  return receipt;
}
export function notificationInboxUrl(value) {
  if (!matches(/^\/workbench\?inbox=wbi_[a-f0-9]{32}$/, value)) invalid(); return value;
}
export function parseNotificationPushPayload(value) {
  exact(value, ['schema_version', 'notification_id', 'item_id', 'title', 'body', 'url']);
  if (value.schema_version !== 1 || !matches(/^ntf_[a-f0-9]{32}$/, value.notification_id) ||
      !matches(/^wbi_[a-f0-9]{32}$/, value.item_id) || value.title !== 'Agent Fleet' ||
      ![NOTIFICATION_GENERIC_BODY, ...PREVIEW_SUMMARIES].includes(value.body) || value.url !== '/workbench?inbox=' + value.item_id || bytes(JSON.stringify(value)) > 4096) invalid();
  notificationInboxUrl(value.url); return freeze({...value});
}
