/* frontend/assets/api/client.js — 前端唯一 HTTP 入口（Task 13）
 *
 * view / state 层不得直接调用 fetch，也不得自行拼接 /api 路径。本模块：
 *   - 解析 window.FleetConfig.apiBaseUrl（默认同源 /api）；
 *   - 对动态路径段做 percent-encoding（机器名、任务 id 等）；
 *   - cache: "no-store"，mutation 请求带 JSON Content-Type；
 *   - JSON 只解析一次；非 2xx 与网络/超时失败统一转 ApiError；
 *   - 响应经过 api/contracts.js 的公开 DTO 校验；
 *   - 操作员令牌仅发送给同源 API，由部署边缘校验并授予身份；
 *   - 请求超时使用有界默认值（AbortController）。
 *
 * client_token 仅在创建任务时作为浏览器幂等值生成；它绝不是凭据，也不会被
 * 当作认证 header 发送。
 */
import {
  parseError,
  parseStatus,
  parseMachine,
  parseEvents,
  parseTask,
  parseTaskList,
  parseSession,
  parseSessionList,
  parseSessionEvents,
  parseSessionSignals,
  parseHandoffPreview,
  parseHandoffReceipt,
  parseSessionSearch,
  parseUsageSummary,
  parseAgentTypes,
  parseAdoption,
  parseAdoptionList,
  parseControlEnqueue,
  parseControlReceipt,
  parseTaskFile,
  parseTaskFileList,
  parseTaskDiff,
  parseTaskTargets,
  parseRuntimeInputReceipt,
} from './contracts.js';
import {parseContinuationResults} from './continuation-results.js';
import {parseRuntimeInputQueueFallback} from './runtime-input-fallback-contracts.js';
import {parseResultReviewFiles, parseReviewCommentList, parseReviewCommentMutation, parseReviewCommentDelivery, parseReviewCommentLookup,
  createReviewCommentBody, editReviewCommentBody, deliverReviewCommentsBody, lookupReviewCommentBody, reviewSourcePathId, reviewCommentPathId} from './result-review-contracts.js';
import {parseProviderAccounts} from './provider-account-contracts.js';
import {parsePromptQueueSnapshot, parsePromptQueueSubmission, parsePromptQueueMutation, parsePromptQueueLookup, parsePromptQueueHistory} from './prompt-queue-contracts.js';
import {parseWorkbenchCapabilities, parseWorkbenchPage, parseWorkbenchOpen, parseWorkbenchRef} from './workbench-contracts.js';
import {parseInboxCapabilities, parseInboxPage, parseInboxItem, parseInboxOpenLink} from './workbench-inbox-contracts.js';
import {parseNotificationCapabilities, parseNotificationPreferences, parseNotificationDevices, parseNotificationReceipt,
  parseNotificationIntent, verifyNotificationReceipt,
  notificationAccountId, notificationDeviceId, notificationClientToken, notificationBindBody, notificationRevokeBody,
  notificationSavePreferencesBody, notificationRequestDigest} from './workbench-notification-contracts.js';
import {MUSE_PROTOCOLS, parseMuseRef, parseMuseCapabilities, parseMuseAccounts, parseMuseCatalog,
  parseMuseRefresh, parseMuseOpen, parseMuseHistory, parseMuseApprovals, parseMuseMutation,
  parseMuseReceipt, museOperationBody} from './workbench-muse-contracts.js';
import {parseAgentProfiles, parseRegisteredProfileTargets, profileCreateBody, profileMutationBody, profileLaunchBody,
  parseProfileCreateResult, parseProfileMutationResult, parseProfileLaunchResult, parseProfileLaunchReceipt,
  PROFILE_ID, TOKEN} from './profile-contracts.js';
import {parseCollaborationCapabilities, parseCollaborationTemplates, parseCollaborationPage, parseCollaborationDetail, parseCollaborationCreate, parseCollaborationLookup, collaborationCreateBody} from './collaboration-contracts.js';
import {engineHealthQuery, parseEngineHealthExplanation} from './engine-health-contracts.js';

/* 公开 API 路径的唯一来源；动态段由 encodeURIComponent 编码。
 * 保持字面量 "/status" "/machines/" "/tasks" "/events" 便于 source 契约校验。 */
var API = {
  status: '/status',
  machines: '/machines/',
  events: '/events',
  tasks: '/tasks',
  sessions: '/sessions',
  agentTypes: '/agent-types',
  adoptions: '/adoptions',
  supervisorReceipts: '/supervisor/receipts',
};

var DEFAULT_TIMEOUT_MS = 15000;
var MAX_TIMEOUT_MS = 60000;
var JSON_HEADERS = { 'Content-Type': 'application/json' };

// The production edge validates this token; its presence is not proof of auth.
let operatorToken = '';
try { operatorToken = window.sessionStorage.getItem('fleet_operator_token') || ''; } catch (_) {}
export function setOperatorToken(value) {
  operatorToken = value;
  try {
    if (value) window.sessionStorage.setItem('fleet_operator_token', value);
    else window.sessionStorage.removeItem('fleet_operator_token');
  } catch (_) {}
}

/* -- ApiError ------------------------------------------------------------ */

export function ApiError(kind, status, code, detail, requestId) {
  this.name = 'ApiError';
  this.kind = kind;        // 'http' | 'network' | 'timeout' | 'parse' | 'contract'
  this.status = status;    // HTTP status（网络/超时为 0）
  this.code = code;        // 公开错误码
  this.detail = detail || '';
  this.requestId = requestId || null;
  this.message = this.detail || this.code || this.kind;
  if (Error.captureStackTrace) {
    Error.captureStackTrace(this, ApiError);
  } else {
    this.stack = (new Error(this.message)).stack;
  }
}
ApiError.prototype = Object.create(Error.prototype);
ApiError.prototype.constructor = ApiError;

/* -- 内部工具 ------------------------------------------------------------ */

/**
 * 解析 API 基址（同源 /api 缺省）。导出供 realtime/sse.js 复用，
 * 保证「前端唯一 HTTP 入口」对 apiBaseUrl 有单一事实来源。
 */
export function resolveApiBaseUrl() {
  var cfg = (typeof window !== 'undefined' && window.FleetConfig) ?
    window.FleetConfig : {};
  var base = (typeof cfg.apiBaseUrl === 'string' && cfg.apiBaseUrl) ?
    cfg.apiBaseUrl : '/api';
  return base.replace(/\/+$/, '');
}

function queryString(params) {
  var keys = params ? Object.keys(params) : [];
  var parts = [];
  for (var i = 0; i < keys.length; i += 1) {
    var value = params[keys[i]];
    if (value === undefined || value === null || value === '') {
      continue;
    }
    parts.push(encodeURIComponent(keys[i]) + '=' +
      encodeURIComponent(String(value)));
  }
  return parts.length ? '?' + parts.join('&') : '';
}

function boundedTimeout(timeoutMs) {
  if (typeof timeoutMs === 'number' && timeoutMs > 0) {
    return Math.min(timeoutMs, MAX_TIMEOUT_MS);
  }
  return DEFAULT_TIMEOUT_MS;
}

function attachRetryAfter(failure, response, data) {
  const retryAfter = response.headers?.get('Retry-After');
  if (retryAfter && /^\d{1,6}$/.test(retryAfter)) failure.retryAfter = Number(retryAfter);
  else if (Number.isInteger(data?.retry_after) && data.retry_after > 0 && data.retry_after <= 86400) failure.retryAfter = data.retry_after;
  return failure;
}

function makeClientToken() {
  // 浏览器幂等值（防重复提交），不是凭据。secure context 用 crypto.randomUUID，
  // 其余环境退化为随机串。
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID();
  }
  return 'ct-' + Date.now().toString(36) + '-' +
    Math.random().toString(36).slice(2, 12);
}

/**
 * 读取 JSON 响应体，并保证 abort 后一定结束：部分运行时（如 Windows 上的
 * Node/undici）在 body 读取阶段不会可靠地响应 signal，单靠 fetch 的 signal
 * 无法兑现 deadline。落败的 json() promise 被吞掉，避免 unhandled rejection。
 */
function readJsonBeforeAbort(response, signal) {
  var body = response.json();
  if (signal.aborted) {
    body.catch(function () {});
    return Promise.reject(new DOMException('Aborted', 'AbortError'));
  }
  return new Promise(function (resolve, reject) {
    function onAbort() {
      body.catch(function () {});
      reject(new DOMException('Aborted', 'AbortError'));
    }
    signal.addEventListener('abort', onAbort, { once: true });
    body.then(function (value) {
      signal.removeEventListener('abort', onAbort);
      resolve(value);
    }, function (err) {
      signal.removeEventListener('abort', onAbort);
      reject(err);
    });
  });
}

/**
 * 唯一 request 通道：解析 apiBaseUrl、编码路径、no-store、JSON 解析一次、
 * 非 2xx / 网络 / 超时统一 ApiError。options.body 会被 JSON.stringify；
 * options.method 缺省为 GET；mutation 调用方应传 JSON_HEADERS。
 */
async function request(path, options) {
  options = options || {};
  var controller = new AbortController();
  var externalSignal = options.signal;
  var onAbort = function () { controller.abort(); };
  if (externalSignal) {
    if (externalSignal.aborted) controller.abort();
    else externalSignal.addEventListener('abort', onAbort, { once: true });
  }
  function cleanup() {
    clearTimeout(timer);
    if (externalSignal) externalSignal.removeEventListener('abort', onAbort);
  }
  var timer = setTimeout(function () {
    controller.abort();
  }, boundedTimeout(options.timeoutMs));

  var headers = Object.assign({}, options.headers || {});

  var target = resolveApiBaseUrl() + path;
  if (operatorToken && new URL(target, window.location.href).origin === window.location.origin) {
    headers['X-Access-Token'] = operatorToken;
  }
  var response;
  try {
    response = await fetch(target, {
      method: options.method || 'GET',
      headers: headers,
      body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
      cache: 'no-store',
      signal: controller.signal,
    });
  } catch (err) {
    cleanup();
    var aborted = controller.signal.aborted || (err && (err.name === 'AbortError' || err.code === 20));
    var failure = aborted
      ? new ApiError('timeout', 0, 'request_timeout', '请求超时，请稍后重试', null)
      : new ApiError('network', 0, 'network_error', '网络错误，无法连接服务', null);
    failure.cause = err;
    throw failure;
  }

  // Every feature uses this boundary, including non-JSON edge rejections.
  if (response.status === 401 && !controller.signal.aborted && !options.deferUnauthorized && typeof window.dispatchEvent === 'function') {
    window.dispatchEvent(new Event('fleet-auth-required'));
  }
  var data = null;
  try {
    data = await readJsonBeforeAbort(response, controller.signal);
  } catch (e) {
    var failure;
    if (controller.signal.aborted || (e && (e.name === 'AbortError' || e.code === 20))) {
      failure = new ApiError('timeout', 0, 'request_timeout',
        '请求超时，请稍后重试', null);
    } else if (!response.ok) {
      failure = attachRetryAfter(new ApiError('http', response.status, 'http_error',
        '服务返回异常，请稍后重试', null), response, null);
    } else {
      failure = new ApiError('parse', response.status, 'invalid_json', '响应不是合法 JSON', null);
    }
    failure.cause = e;
    throw failure;
  } finally {
    cleanup();
  }

  if (!response.ok) {
    // 统一错误契约只保留 ok/error/detail/request_id；非对象错误体也收敛为 ApiError。
    var errBody;
    try {
      errBody = parseError(data);
    } catch (e) {
      errBody = { ok: false, error: 'http_error',
                  detail: '服务返回异常，请稍后重试', request_id: null };
    }
    throw attachRetryAfter(new ApiError('http', response.status, errBody.error, errBody.detail, errBody.request_id), response, data);
  }
  return data;
}

// Platform modules share this bounded HTTP/error boundary.
export async function platformRequest(path, options) {
  // Platform modules build paths through apiPath(), which includes the
  // configured API base.  Normalize that absolute same-origin prefix before
  // entering the single request boundary; otherwise /api becomes /api/api.
  var base = resolveApiBaseUrl();
  if (typeof path === 'string' && (path === base || path.indexOf(base + '/') === 0)) {
    path = path.slice(base.length) || '/';
  }
  return request(path, options);
}

/* Collaboration workbench — strict read models over the original Workflow authority. */
const collaborationPath = (parts) => '/platform/v1/collaboration/' + parts.map(value => encodeURIComponent(String(value))).join('/');
function collaborationJson(method, body, options = {}) { return {...options, method, headers: JSON_HEADERS, body}; }
export async function getCollaborationCapabilities(options) {
  return parseCollaborationCapabilities(await platformRequest(collaborationPath(['capabilities']), options));
}
export async function getCollaborationTemplates(workspaceId, options = {}) {
  return parseCollaborationTemplates(await platformRequest(collaborationPath(['templates']) + queryString({workspace_id: workspaceId}), options));
}
export async function listCollaborationWorkflows(limit = 50, cursor = null, workspaceId = null, options = {}) {
  if (!Number.isInteger(limit) || limit < 1 || limit > 50) throw new ApiError('contract', 0, 'invalid_collaboration_query', '协作工作流读取上限无效', null);
  return parseCollaborationPage(await platformRequest(collaborationPath(['workflows']) + queryString({limit, cursor, workspace_id: workspaceId}), options));
}
export async function getCollaborationWorkflow(workflowId, options = {}) {
  return parseCollaborationDetail(await platformRequest(collaborationPath(['workflows', workflowId]), options));
}
export async function createCollaborationWorkflow(payload, options = {}) {
  return parseCollaborationCreate(await platformRequest(collaborationPath(['workflows']), collaborationJson('POST', collaborationCreateBody(payload), options)));
}
export async function lookupCollaborationOperation(clientToken, options = {}) {
  if (typeof clientToken !== 'string' || !/^[A-Za-z0-9_-]{1,128}$/.test(clientToken)) throw new ApiError('contract', 0, 'invalid_collaboration_token', '协作操作标识无效', null);
  return parseCollaborationLookup(await platformRequest(collaborationPath(['operations', 'lookup']) + queryString({client_token: clientToken}), options), clientToken);
}

/* Read-only selection explanation over the original registered Workflow step. */
export async function getEngineHealthExplanation(query, options = {}) {
  const exact = engineHealthQuery(query);
  return parseEngineHealthExplanation(await platformRequest(
    '/platform/v1/engine-health/explain' + queryString(exact), {method: 'GET', signal: options.signal}));
}

export async function getWorkbenchCapabilities(options) {
  return parseWorkbenchCapabilities(await request('/workbench/capabilities', options));
}

export async function listWorkbenchSessions({kind, limit = 50, cursor = null, signal} = {}) {
  if (!['platform', 'native'].includes(kind) || !Number.isInteger(limit) || limit < 1 || limit > 100) {
    throw new ApiError('contract', 0, 'invalid_workbench_query', '目录来源或读取上限无效', null);
  }
  return parseWorkbenchPage(await request('/workbench/sessions' + queryString({kind, limit, cursor}), {signal}), kind);
}

export async function openWorkbenchSession(value, options) {
  const ref = parseWorkbenchRef(value);
  if (ref.kind === 'muse') workbenchContract();
  return parseWorkbenchOpen(await request('/workbench/sessions/' + encodeURIComponent(ref.id) + '/open' +
    queryString({kind: ref.kind}), options), ref.kind);
}

// A resolved source handle lives only in this module/view lifetime. It is not
// a durable identity and is never accepted from a route, journal or storage.
const workbenchHandles = new WeakSet();
const workbenchId = value => typeof value === 'string' && /^[A-Za-z0-9._~-]{1,128}$/.test(value) && !['.', '..'].includes(value);
function workbenchContract() {throw new ApiError('contract', 0, 'invalid_workbench_pane', '会话响应无效，请重新打开此窗格', null);}
function workbenchHandle(value, kind) {
  if (!value || !workbenchHandles.has(value) || kind && value.kind !== kind) workbenchContract();
  return value;
}
export async function openWorkbenchPane(value, options = {}) {
  const ref = Object.freeze(parseWorkbenchRef(value));
  if (ref.kind === 'muse') workbenchContract();
  const result = await openWorkbenchSession(ref, {method: 'GET', signal: options.signal});
  if (options.signal?.aborted) throw new ApiError('aborted', 0, 'request_aborted', '', null);
  const match = (ref.kind === 'platform' ? /^\/conversation\/([A-Za-z0-9._~-]{1,128})$/
    : /^\/session\/([A-Za-z0-9._~-]{1,128})\?view=chat$/).exec(result.deep_link);
  if (!match || !workbenchId(match[1])) workbenchContract();
  const handle = Object.freeze({ref, kind: ref.kind, sourceId: match[1], deepLink: result.deep_link});
  workbenchHandles.add(handle);
  return handle;
}

// Platform pages are finite source-owned snapshots. The pane stores only this
// transcript projection, rather than retaining all Run/events/request payloads.
export async function readWorkbenchPlatformPane(value, {beforeSequence = null, summary = false, signal} = {}) {
  const handle = workbenchHandle(value, 'platform');
  if (beforeSequence !== null && (typeof beforeSequence !== 'string' || !/^[1-9]\d{0,15}$/.test(beforeSequence) || !Number.isSafeInteger(Number(beforeSequence)))) workbenchContract();
  const path = '/platform/v1/conversations/' + encodeURIComponent(handle.sourceId) +
    queryString({limit: summary ? 1 : 50, before_sequence: beforeSequence});
  const result = await request(path, {method: 'GET', signal});
  const row = result?.conversation;
  if (result?.ok !== true || !row || row.conversation_id !== handle.sourceId ||
      !Array.isArray(row.messages) || row.messages.length > (summary ? 2 : 100) ||
      !Array.isArray(row.runs) || row.runs.length > (summary ? 1 : 50) ||
      !row.history || typeof row.history.has_more !== 'boolean') workbenchContract();
  const before = row.history.before_sequence;
  if (row.history.has_more && (!Number.isSafeInteger(before) || before < 1)) workbenchContract();
  const messages = new Map();
  for (const message of row.messages) {
    if (!message || !workbenchId(message.message_id) || message.conversation_id !== handle.sourceId ||
        !['user', 'assistant'].includes(message.role) || typeof message.content !== 'string' ||
        !Number.isSafeInteger(message.turn_sequence) || message.turn_sequence < 1 || messages.has(message.message_id)) workbenchContract();
    messages.set(message.message_id, message);
  }
  const runs = new Map(), terminal = ['succeeded', 'failed', 'unknown', 'cancelled'];
  for (const run of row.runs) {
    if (!run || !workbenchId(run.run_id) || run.conversation_id !== handle.sourceId ||
        !messages.has(run.trigger_message_id) || messages.get(run.trigger_message_id).role !== 'user' ||
        !['queued', 'running', 'waiting_node', 'waiting_approval', 'waiting_task', 'paused', 'cancelling', ...terminal].includes(run.state) ||
        typeof run.result_text !== 'string' || runs.has(run.trigger_message_id)) workbenchContract();
    runs.set(run.trigger_message_id, run);
  }
  const events = [];
  for (const message of row.messages) {
    if (message.role !== 'user') continue; // Replies below retain their trigger's stable cursor.
    const cursor = BigInt(message.turn_sequence) * 2n;
    events.push({cursor: String(cursor - 1n), stream_id: 'platform', kind: 'user_message',
      payload: {text: message.content, content_mode: 'snapshot', is_complete: true, message_id: message.message_id}});
    const run = runs.get(message.message_id);
    const reply = run && messages.get('reply_' + run.run_id);
    if (run) events.push({cursor: String(cursor), stream_id: 'platform', kind: 'assistant_message',
      payload: {text: reply?.content || run.result_text, content_mode: 'snapshot', is_complete: terminal.includes(run.state), message_id: 'reply_' + run.run_id}});
  }
  const activeRun = [...runs.values()].find(run => !terminal.includes(run.state));
  const archived = row.archived_at != null;
  return {title: typeof row.title === 'string' ? row.title.slice(0, 512) : '',
    state: activeRun?.state || 'idle', canSend: !archived,
    deliveryLabel: archived ? '已归档对话只可阅读，请在原页面恢复后继续。' : '',
    events: summary ? [] : events, history: {hasMore: row.history.has_more, before: row.history.has_more ? String(before) : null}};
}

// Source recovery carries only an opaque ref and token digest over GET. The
// receipt adapter independently verifies proof before confirming any body.
export async function getWorkbenchReceipt(value, {protocol, tokenDigest, signal} = {}) {
  const handle = workbenchHandle(value);
  const kind = {platform_turn: 'platform', native_message: 'native', native_queue_submission: 'native', native_queue_mutation: 'native'};
  if (!Object.hasOwn(kind, protocol) || kind[protocol] !== handle.kind ||
      typeof tokenDigest !== 'string' || !/^[a-f0-9]{64}$/.test(tokenDigest)) workbenchContract();
  return request('/workbench/sessions/' + encodeURIComponent(handle.ref.id) + '/receipt' +
    queryString({kind: handle.kind, protocol, token_digest: tokenDigest}), {method: 'GET', signal});
}

// Independent W5 transport. Only opaque account/session tokens cross this
// boundary; opening a Muse ref never resolves a raw upstream source handle.
const museToken = value => typeof value === 'string' && /^wb1_[A-Za-z0-9_-]{36,2044}$/.test(value);
const museDigest = value => typeof value === 'string' && /^[a-f0-9]{64}$/.test(value);
function museSessionPath(value, action) {
  const ref = parseMuseRef(value);
  return '/workbench/muse/sessions/' + encodeURIComponent(ref.id) + '/' + action;
}
export async function getWorkbenchMuseCapabilities({signal} = {}) {
  return parseMuseCapabilities(await request('/workbench/muse/capabilities', {method: 'GET', signal}));
}
export async function listWorkbenchMuseAccounts({signal} = {}) {
  return parseMuseAccounts(await request('/workbench/muse/accounts', {method: 'GET', signal}));
}
export async function listWorkbenchMuseCatalog({accountRef, limit = 16, cursor = null, signal} = {}) {
  if (!museToken(accountRef) || !Number.isSafeInteger(limit) || limit < 1 || limit > 50 || cursor !== null && !museToken(cursor)) workbenchContract();
  return parseMuseCatalog(await request('/workbench/muse/catalog' + queryString({account_ref: accountRef, limit, cursor}), {method: 'GET', signal}));
}
export async function refreshWorkbenchMuseCatalog(body, {signal} = {}) {
  if (!body || Object.keys(body).length !== 3 || body.schema_version !== 1 || !museToken(body.account_ref)) workbenchContract();
  museOperationBody('muse_cancel_v1', {request_id: body.request_id});
  return parseMuseRefresh(await request('/workbench/muse/catalog/refresh', {method: 'POST', headers: JSON_HEADERS, body, signal}));
}
export async function openWorkbenchMuseSession(ref, {signal} = {}) {
  return parseMuseOpen(await request(museSessionPath(ref, 'open'), {method: 'GET', signal}));
}
export async function readWorkbenchMuseHistory(ref, {cursor = null, signal} = {}) {
  if (cursor !== null && !museToken(cursor)) workbenchContract();
  return parseMuseHistory(await request(museSessionPath(ref, 'history') + queryString({cursor}), {method: 'GET', signal}));
}
export async function getWorkbenchMuseApprovals(ref, {signal} = {}) {
  return parseMuseApprovals(await request(museSessionPath(ref, 'approvals'), {method: 'GET', signal}));
}
async function museWrite(ref, action, protocol, suppliedBody, {signal} = {}) {
  if (!suppliedBody || suppliedBody.schema_version !== 1) workbenchContract();
  const {schema_version, ...payload} = suppliedBody, body = museOperationBody(protocol, payload);
  return parseMuseMutation(await request(museSessionPath(ref, action), {method: 'POST', headers: JSON_HEADERS, body, signal}));
}
export const sendWorkbenchMuseMessage = (ref, body, options) => museWrite(ref, 'messages', 'muse_send_v1', body, options);
export const cancelWorkbenchMuseSession = (ref, body, options) => museWrite(ref, 'cancel', 'muse_cancel_v1', body, options);
export const decideWorkbenchMuseApproval = (ref, body, options) => museWrite(ref, 'decisions', 'muse_decision_v1', body, options);
export async function getWorkbenchMuseReceipt(ref, {protocol, tokenDigest, payloadDigest, signal} = {}) {
  if (!MUSE_PROTOCOLS.includes(protocol) || !museDigest(tokenDigest) || !museDigest(payloadDigest)) workbenchContract();
  return parseMuseReceipt(await request(museSessionPath(ref, 'receipt') + queryString({protocol,
    token_digest: tokenDigest, payload_digest: payloadDigest}), {method: 'GET', signal}));
}

function inboxPath(id) {
  if (typeof id !== 'string' || !/^wbi_[a-f0-9]{32}$/.test(id) || id.length !== 36) workbenchContract();
  return '/workbench/inbox/' + encodeURIComponent(id);
}
export async function getWorkbenchInboxCapabilities({signal} = {}) {
  return parseInboxCapabilities(await request('/workbench/inbox-capabilities', {method: 'GET', signal}));
}
export async function listWorkbenchInbox({limit = 16, cursor = null, signal} = {}) {
  if (!Number.isInteger(limit) || limit < 1 || limit > 100 || cursor !== null &&
      (typeof cursor !== 'string' || !/^wb1_[A-Za-z0-9_-]{36,2044}$/.test(cursor) || /\s/.test(cursor))) workbenchContract();
  return parseInboxPage(await request('/workbench/inbox' + queryString({limit, cursor}), {method: 'GET', signal}));
}
export async function markWorkbenchInboxRead(id, body, {signal} = {}) {
  if (!body || Object.keys(body).length !== 1 || typeof body.request_id !== 'string' ||
      !/^[A-Za-z0-9_-]{1,128}$/.test(body.request_id) || /\s/.test(body.request_id)) workbenchContract();
  return parseInboxItem(await request(inboxPath(id) + '/read', {method: 'POST', headers: JSON_HEADERS, body, signal}));
}
export async function openWorkbenchInboxItem(id, {signal} = {}) {
  const response = await request(inboxPath(id) + '/open', {method: 'GET', signal});
  return {deep_link: parseInboxOpenLink(response)};
}

function notificationHeaders(accountId, json = false) {
  return {...(json ? JSON_HEADERS : {}), 'X-Expected-Operator': notificationAccountId(accountId)};
}
export async function getWorkbenchNotificationCapabilities({accountId, signal} = {}) {
  return parseNotificationCapabilities(await request('/workbench/notification-capabilities', {method: 'GET', headers: notificationHeaders(accountId), signal}));
}
export async function getWorkbenchNotificationPreferences({accountId, signal} = {}) {
  return parseNotificationPreferences(await request('/workbench/notification-preferences', {method: 'GET', headers: notificationHeaders(accountId), signal}), accountId);
}
export async function listWorkbenchNotificationDevices({accountId, signal} = {}) {
  return parseNotificationDevices(await request('/workbench/notification-devices', {method: 'GET', headers: notificationHeaders(accountId), signal}));
}
export async function bindWorkbenchNotificationDevice(id, value, {accountId, signal} = {}) {
  notificationDeviceId(id); const body = notificationBindBody(value);
  const intent = {kind: 'bind', deviceId: id, clientToken: body.client_token, expectedRevision: body.expected_revision, requestDigest: '0'.repeat(64), createdAt: 0};
  return parseNotificationReceipt(await request('/workbench/notification-devices/' + encodeURIComponent(id) + '/bind',
    {method: 'POST', headers: notificationHeaders(accountId, true), body, signal}), intent);
}
export async function revokeWorkbenchNotificationDevice(id, value, {accountId, signal} = {}) {
  notificationDeviceId(id); const body = notificationRevokeBody(value);
  const intent = {kind: 'revoke', deviceId: id, clientToken: body.client_token, expectedRevision: body.expected_revision, requestDigest: '0'.repeat(64), createdAt: 0};
  return parseNotificationReceipt(await request('/workbench/notification-devices/' + encodeURIComponent(id) + '/revoke',
    {method: 'POST', headers: notificationHeaders(accountId, true), body, signal}), intent);
}
export async function saveWorkbenchNotificationPreferences(value, {accountId, signal} = {}) {
  const body = notificationSavePreferencesBody(value);
  const requestDigest = await notificationRequestDigest('preferences', body);
  const intent = {kind: 'preferences', deviceId: null, clientToken: body.client_token, expectedRevision: body.expected_revision, requestDigest, createdAt: 0};
  return verifyNotificationReceipt(await request('/workbench/notification-preferences',
    {method: 'POST', headers: notificationHeaders(accountId, true), body, signal}), intent, accountId);
}
export async function lookupWorkbenchNotificationOperation(token, {intent, accountId, signal} = {}) {
  notificationClientToken(token);
  if (!intent || intent.clientToken !== token) workbenchContract();
  const frozen = parseNotificationIntent(intent);
  return verifyNotificationReceipt(await request('/workbench/notification-operations' + queryString({client_token: token}),
    {method: 'GET', headers: notificationHeaders(accountId), signal}), frozen, accountId);
}

// This is an explicit user submission only. Reopening/resuming must never
// enter this mutation boundary, including after a missing submission reply.
export async function submitWorkbenchPane(value, operation, {signal} = {}) {
  const handle = workbenchHandle(value);
  const payload = operation?.payload;
  const queued = handle.kind === 'native' && operation?.protocol === 'native_queue_submission';
  if (!operation || operation.ref?.kind !== handle.ref.kind || operation.ref?.id !== handle.ref.id ||
      (!queued && operation.protocol !== (handle.kind === 'platform' ? 'platform_turn' : 'native_message')) ||
      !payload || Object.keys(payload).some(key => !['text', 'client_token'].includes(key)) ||
      typeof payload.text !== 'string' || !payload.text.trim() || !/^[A-Za-z0-9_-]{1,128}$/.test(payload.client_token) ||
      handle.kind === 'native' && [...payload.text].length > 2000) workbenchContract();
  if (queued) {
    // The original Q writer retains admission, lane and token authority. W
    // stores its opaque operation and verifies recovery through its GET proof.
    await submitPromptQueue(handle.sourceId, payload, {signal});
    return {accepted: true};
  }
  const path = handle.kind === 'native' ? '/sessions/' + encodeURIComponent(handle.sourceId) + '/messages'
    : '/platform/v1/conversations/' + encodeURIComponent(handle.sourceId) + '/turns';
  const result = await request(path, {method: 'POST', headers: JSON_HEADERS, body: payload, signal});
  if (handle.kind === 'native') {
    const receipt = parseControlEnqueue(result);
    if (receipt.session_id !== handle.sourceId || !workbenchId(receipt.command_id)) workbenchContract();
  } else if (result?.ok !== true || result.conversation_id !== handle.sourceId ||
      !workbenchId(result.message_id) || result.message?.message_id !== result.message_id ||
      result.message?.client_token !== payload.client_token || result.message?.content !== payload.text ||
      result.run?.conversation_id !== handle.sourceId || result.run?.trigger_message_id !== result.message_id ||
      !workbenchId(result.run?.run_id)) workbenchContract();
  return {accepted: true};
}

function profilePath(id) {
  if (typeof id !== 'string' || !PROFILE_ID.test(id)) throw new ApiError('contract', 0, 'invalid_profile_id', '配置标识无效', null);
  return encodeURIComponent(id);
}
function profileToken(token) {
  if (typeof token !== 'string' || !TOKEN.test(token)) throw new ApiError('contract', 0, 'invalid_profile_token', '回执标识无效', null);
  return encodeURIComponent(token);
}
export async function listAgentProfiles(options = {}) {
  return parseAgentProfiles(await request('/workbench/agent-profiles', {method: 'GET', signal: options.signal}));
}
export async function getAgentProfileCapabilities(options = {}) {
  const value = await request('/workbench/agent-profile-capabilities', {method: 'GET', signal: options.signal});
  if (!value || value.enabled !== true || Object.keys(value).length !== 1) throw new ApiError('contract', 200, 'invalid_profile_capabilities', '配置能力响应无效', null);
  return {enabled: true};
}
export async function getRegisteredProfileTargets(options = {}) {
  return parseRegisteredProfileTargets(await request('/workbench/registered-targets', {method: 'GET', signal: options.signal}));
}
export async function createAgentProfile(body, options = {}) {
  const value = profileCreateBody(body);
  return parseProfileCreateResult(await request('/workbench/agent-profiles', {method: 'POST', headers: JSON_HEADERS, body: value, signal: options.signal}));
}
export async function mutateAgentProfile(id, body, options = {}) {
  const value = profileMutationBody(body);
  return parseProfileMutationResult(await request('/workbench/agent-profiles/' + profilePath(id) + '/mutations', {method: 'POST', headers: JSON_HEADERS, body: value, signal: options.signal}));
}
export async function launchAgentProfile(id, body, options = {}) {
  const value = profileLaunchBody(body);
  return parseProfileLaunchResult(await request('/workbench/agent-profiles/' + profilePath(id) + '/launch', {method: 'POST', headers: JSON_HEADERS, body: value, signal: options.signal}), {profileId: id, expectedRevision: value.expected_profile_revision, instruction: value.instruction});
}
export async function getProfileLaunchReceipt(id, token, options = {}) {
  const expected = {profileId: id};
  if (options.expectedRevision !== undefined) expected.expectedRevision = options.expectedRevision;
  if (options.instruction !== undefined) expected.instruction = options.instruction;
  return parseProfileLaunchReceipt(await request('/workbench/agent-profiles/' + profilePath(id) + '/launch-receipts/' + profileToken(token), {method: 'GET', signal: options.signal}), expected);
}

// Finite authenticated SSE. Views receive DTO snapshots and own only the abort
// lifecycle; token routing and all HTTP operations stay at this boundary.
export async function platformStream(path, {signal, onRun} = {}) {
  const headers = {Accept: 'text/event-stream'};
  const target = new URL(path, window.location.href);
  if (operatorToken && target.origin === window.location.origin) headers['X-Access-Token'] = operatorToken;
  const controller = new AbortController();
  const abort = () => controller.abort();
  if (signal?.aborted) abort();
  else signal?.addEventListener('abort', abort, {once:true});
  const timer = setTimeout(abort, 35000);
  let reader;
  try {
    const response = await fetch(target.href, {headers, signal:controller.signal, cache:'no-store'});
    if (response.status === 401 && !controller.signal.aborted) window.dispatchEvent(new Event('fleet-auth-required'));
    if (!response.ok || !response.headers.get('content-type')?.includes('text/event-stream')) throw new ApiError('http', response.status, 'stream_unavailable');
    reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';
    while (true) {
      const {done, value} = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, {stream:true}).replace(/\r/g, '');
      if (buffer.length > 524288) throw new ApiError('contract', 200, 'stream_too_large');
      let end;
      while ((end = buffer.indexOf('\n\n')) !== -1) {
        const frame = buffer.slice(0,end); buffer = buffer.slice(end + 2);
        const lines = frame.split('\n');
        if (!lines.includes('event: run')) continue;
        const data = lines.filter(line => line.startsWith('data: ')).map(line => line.slice(6)).join('\n');
        const run = JSON.parse(data);
        if (!run || typeof run.run_id !== 'string' || typeof run.state !== 'string') throw new ApiError('contract', 200, 'invalid_run');
        onRun?.(run);
      }
    }
  } finally {
    clearTimeout(timer); signal?.removeEventListener('abort', abort);
    controller.abort();
    if (reader) { try { await reader.cancel(); } catch (_) {} reader.releaseLock(); }
  }
}

/* -- 对外异步接口 --------------------------------------------------------- */

export async function getOperatorSession({deferUnauthorized = false} = {}) {
  // The shell may have a newer session check queued behind this response.
  // Let that caller adjudicate stale 401s; other callers keep the global event.
  var data = await request('/operator/session', {deferUnauthorized});
  var hasContext = typeof data?.auth_context === 'string' && /^oc1_[a-f0-9]{64}$/.test(data.auth_context);
  if (!data || data.authenticated !== true || (!data.user && !hasContext) ||
      (data.auth_context !== undefined && !hasContext)) {
    throw new ApiError('contract', 200, 'invalid_session', '登录状态响应无效', null);
  }
  return data;
}

export async function getUsageSummary(filters) {
  return parseUsageSummary(await request('/platform/v1/usage' + queryString(filters || {})));
}

export async function getStatus(options) {
  return parseStatus(await request(API.status, {signal: options?.signal}));
}

export async function getMachine(name, options) {
  return parseMachine(await request(API.machines + encodeURIComponent(name), options));
}

export async function getEvents(limit) {
  return parseEvents(await request(API.events + queryString({
    limit: limit || 50,
  })));
}

export async function listTasks(filters) {
  return parseTaskList(await request(API.tasks + queryString(filters || {})));
}

export async function getTask(taskId, options) {
  return parseTask(await request(API.tasks + '/' + encodeURIComponent(taskId), options));
}

export async function createTask(input) {
  var payload = Object.assign({}, input || {});
  if (!payload.client_token) {
    // 浏览器幂等值，仅用于服务端去重；绝不作为凭据或 header 发送。
    payload.client_token = makeClientToken();
  }
  return parseTask(await request(API.tasks, {
    method: 'POST',
    headers: JSON_HEADERS,
    body: payload,
  }));
}

export async function listProviderAccounts(machine, options) {
  return parseProviderAccounts(await request(API.machines + encodeURIComponent(machine) + '/provider-accounts', options), {machine});
}
export async function getProviderAccount(accountId, options) {
  return parseProviderAccounts(await request('/provider-accounts/' + encodeURIComponent(accountId), options), {accountId});
}
export async function createProviderAccount(machine, body) {
  return parseProviderAccounts(await request(API.machines + encodeURIComponent(machine) + '/provider-accounts',
    {method: 'POST', headers: JSON_HEADERS, body}), {machine, mutation: true});
}
export async function operateProviderAccount(accountId, body) {
  return parseProviderAccounts(await request('/provider-accounts/' + encodeURIComponent(accountId) + '/operations',
    {method: 'POST', headers: JSON_HEADERS, body}), {accountId, mutation: true});
}
export async function getProviderAccountOperation(accountId, command, options) {
  return parseProviderAccounts(await request('/provider-accounts/' + encodeURIComponent(accountId) + '/operations/' + encodeURIComponent(command), options), {accountId, command});
}

export async function cancelTask(taskId) {
  return parseTask(await request(
    API.tasks + '/' + encodeURIComponent(taskId) + '/cancel', {
      method: 'POST',
      headers: JSON_HEADERS,
    }));
}

export async function retryTask(taskId) {
  return parseTask(await request(
    API.tasks + '/' + encodeURIComponent(taskId) + '/retry', {
      method: 'POST',
      headers: JSON_HEADERS,
    }));
}

export async function pauseTask(taskId) {
  return parseTask(await request(
    API.tasks + '/' + encodeURIComponent(taskId) + '/pause', {
      method: 'POST',
      headers: JSON_HEADERS,
    }));
}

export async function continueTask(taskId) {
  return parseTask(await request(
    API.tasks + '/' + encodeURIComponent(taskId) + '/continue', {
      method: 'POST',
      headers: JSON_HEADERS,
    }));
}

export async function confirmTask(taskId) {
  return parseTask(await request(
    API.tasks + '/' + encodeURIComponent(taskId) + '/confirm', {
      method: 'POST',
      headers: JSON_HEADERS,
    }));
}

export async function rejectTask(taskId) {
  return parseTask(await request(
    API.tasks + '/' + encodeURIComponent(taskId) + '/reject', {
      method: 'POST',
      headers: JSON_HEADERS,
    }));
}

export async function getTaskDiff(taskId, options = {}) {
  return parseTaskDiff(await request(
    API.tasks + '/' + encodeURIComponent(taskId) + '/diff', {signal: options.signal}));
}

export async function listTaskFiles(taskId, options = {}) {
  return parseTaskFileList(await request(
    API.tasks + '/' + encodeURIComponent(taskId) + '/files', {signal: options.signal}));
}

export async function getTaskFile(taskId, relpath, options = {}) {
  var parts = String(relpath || '').split('/');
  var encoded = parts.map(encodeURIComponent).join('/');
  return parseTaskFile(await request(
    API.tasks + '/' + encodeURIComponent(taskId) + '/files/' + encoded, {signal: options.signal}));
}

/**
 * 可下发 agent 类型（GET /agent-types，从 agent_profiles 注册表派生）。
 * 用于任务创建表单的下拉填充；失败时由调用方回退到内置清单。
 */
export async function listAgentTypes() {
  return parseAgentTypes(await request(API.agentTypes));
}

// TaskService.targets is the authority for registered projects and installation.
// An absent endpoint is surfaced by the picker; no handwritten project fallback.
export async function getTaskTargets(machine, options) {
  return parseTaskTargets(await request(API.machines + encodeURIComponent(machine) + '/task-targets', options));
}

/* -- session query surface（Task 11：有界会话数据面，纯 operator 只读）------ */

export async function listSessions(filters, options) {
  filters = filters || {};
  return parseSessionList(await request(API.sessions + queryString(filters), options), {liveSlice: filters.active === true});
}

export async function searchSessions(filters) {
  return parseSessionSearch(await request('/session-search' + queryString(filters || {})));
}

export async function getSession(sessionId, options) {
  return parseSession(await request(
    API.sessions + '/' + encodeURIComponent(sessionId), options));
}

export async function getContinuationResults(sessionId, {before, signal} = {}) {
  return parseContinuationResults(await request(API.sessions + '/' + encodeURIComponent(sessionId) + '/results' + queryString({limit: 20, before}), {signal}));
}

export async function getContinuationResult(sessionId, commandId, {signal} = {}) {
  return parseContinuationResults(await request(API.sessions + '/' + encodeURIComponent(sessionId) + '/results/' + encodeURIComponent(commandId), {signal}), {detail: true});
}

// Result review uses only immutable continuation-result identities and exact POST bodies.
function resultReviewPath(sessionId, commandId) {
  return API.sessions + '/' + encodeURIComponent(reviewSourcePathId(sessionId)) + '/results/' + encodeURIComponent(reviewSourcePathId(commandId));
}
export async function getResultReviewFiles(sessionId, commandId, options) {
  return parseResultReviewFiles(await request(resultReviewPath(sessionId, commandId) + '/files', options));
}
export async function getResultReviewComments(sessionId, commandId, options) {
  return parseReviewCommentList(await request(resultReviewPath(sessionId, commandId) + '/comments', options), {session_id:sessionId,command_id:commandId});
}
export async function createResultReviewComment(sessionId, commandId, body, options) {
  const frozen = createReviewCommentBody(body);
  return parseReviewCommentMutation(await request(resultReviewPath(sessionId, commandId) + '/comments', {...options,method:'POST',headers:JSON_HEADERS,body:frozen}), {session_id:sessionId,command_id:commandId,revision:'1',...Object.fromEntries(['result_digest','file_key','hunk_digest','side','start_line','end_line','body'].map(key=>[key,frozen[key]]))});
}
export async function editResultReviewComment(sessionId, commandId, commentId, body, options) {
  const frozen = editReviewCommentBody(body), comment = reviewCommentPathId(commentId);
  return parseReviewCommentMutation(await request(resultReviewPath(sessionId, commandId) + '/comments/' + encodeURIComponent(comment), {...options,method:'POST',headers:JSON_HEADERS,body:frozen}), {session_id:sessionId,command_id:commandId,comment_id:comment,revision:String(BigInt(frozen.expected_revision)+1n),body:frozen.body});
}
export async function deliverResultReviewComments(sessionId, commandId, body, options) {
  const frozen = deliverReviewCommentsBody(body);
  return parseReviewCommentDelivery(await request(resultReviewPath(sessionId, commandId) + '/comments/deliver', {...options,method:'POST',headers:JSON_HEADERS,body:frozen}), {comments:frozen.comments});
}
export async function lookupResultReviewOperation(sessionId, commandId, body, options) {
  return parseReviewCommentLookup(await request(resultReviewPath(sessionId, commandId) + '/comments/operations/lookup', {...options,method:'POST',headers:JSON_HEADERS,body:lookupReviewCommentBody(body)}));
}

export async function getSessionEvents(sessionId, {limit = 100, afterCursor, beforeCursor, tail, atSequence, includeSource, signal} = {}) {
  return parseSessionEvents(await request(
    API.sessions + '/' + encodeURIComponent(sessionId) + '/events' +
    queryString({limit, after_cursor: atSequence == null && beforeCursor == null && !tail ? afterCursor || '0' : undefined,
      before_cursor: beforeCursor, tail: tail ? 1 : undefined, at_sequence: atSequence,
      include_source: includeSource === false ? 0 : undefined}), {signal}));
}

export async function sendSessionMessage(sessionId, text, clientToken) {
  return parseControlEnqueue(await request(API.sessions + '/' + encodeURIComponent(sessionId) + '/messages', {
    method: 'POST', headers: JSON_HEADERS, body: {text, ...(clientToken ? {client_token: clientToken} : {})}
  }));
}

function runtimeInputBody(value, operation) {
  const fields = operation === 'steer' ? ['client_token', 'expected_runtime_generation', 'text']
    : operation === 'interrupt' ? ['client_token', 'expected_runtime_generation'] : ['client_token'];
  if (!value || typeof value !== 'object' || Array.isArray(value) ||
      Object.keys(value).length !== fields.length || Object.keys(value).some(key => !fields.includes(key)) ||
      typeof value.client_token !== 'string' || !/^[A-Za-z0-9_-]{1,128}$/.test(value.client_token) ||
      operation !== 'lookup' && (typeof value.expected_runtime_generation !== 'string' || !/^rig_[a-f0-9]{64}$/.test(value.expected_runtime_generation)) ||
      operation === 'steer' && (typeof value.text !== 'string' || !value.text.trim() || [...value.text].length > 2000 ||
        /[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/.test(value.text) || new TextEncoder().encode(value.text).length > 8000)) {
    throw new ApiError('contract', 0, 'invalid_runtime_input', '原生输入请求无效', null);
  }
  return {...value};
}
function runtimeSessionPath(sessionId) {
  if (typeof sessionId !== 'string' || !/^[A-Za-z0-9][A-Za-z0-9._:-]{0,255}$/.test(sessionId)) {
    throw new ApiError('contract', 0, 'invalid_runtime_input', '原生输入会话无效', null);
  }
  return API.sessions + '/' + encodeURIComponent(sessionId);
}
export async function steerSession(sessionId, body, {signal} = {}) {
  const payload = runtimeInputBody(body, 'steer');
  return parseRuntimeInputReceipt(await request(runtimeSessionPath(sessionId) + '/steering', {
    method: 'POST', headers: JSON_HEADERS, body: payload, signal,
  }), {session_id: sessionId, operation: 'steer', runtime_generation: payload.expected_runtime_generation});
}
export async function interruptSession(sessionId, body, {signal} = {}) {
  const payload = runtimeInputBody(body, 'interrupt');
  return parseRuntimeInputReceipt(await request(runtimeSessionPath(sessionId) + '/interrupt', {
    method: 'POST', headers: JSON_HEADERS, body: payload, signal,
  }), {session_id: sessionId, operation: 'interrupt', runtime_generation: payload.expected_runtime_generation});
}
export async function lookupRuntimeInput(sessionId, body, {signal} = {}) {
  return parseRuntimeInputReceipt(await request(runtimeSessionPath(sessionId) + '/runtime-input/operations/lookup', {
    method: 'POST', headers: JSON_HEADERS, body: runtimeInputBody(body, 'lookup'), signal,
  }), {session_id: sessionId});
}

function runtimeFallbackPath(sessionId, requestId) {
  if (typeof requestId !== 'string' || !/^ri_[a-f0-9]{32}$/.test(requestId)) {
    throw new ApiError('contract', 0, 'invalid_runtime_input', '原生输入操作无效', null);
  }
  return runtimeSessionPath(sessionId) + '/runtime-input/' + encodeURIComponent(requestId) + '/queue-fallback';
}
export async function queueRuntimeInputFallback(sessionId, requestId, body, {signal} = {}) {
  return parseRuntimeInputQueueFallback(await request(runtimeFallbackPath(sessionId, requestId), {
    method: 'POST', headers: JSON_HEADERS, body: runtimeInputBody(body, 'lookup'), signal,
  }), {receipt: {session_id: sessionId, request_id: requestId}});
}
export async function lookupRuntimeInputQueueFallback(sessionId, requestId, body, {signal} = {}) {
  return parseRuntimeInputQueueFallback(await request(runtimeFallbackPath(sessionId, requestId) + '/lookup', {
    method: 'POST', headers: JSON_HEADERS, body: runtimeInputBody(body, 'lookup'), signal,
  }), {receipt: {session_id: sessionId, request_id: requestId}});
}

export async function answerSessionQuestion(sessionId, answer) {
  return parseControlEnqueue(await request(API.sessions + '/' + encodeURIComponent(sessionId) + '/messages', {
    method: 'POST', headers: JSON_HEADERS, body: answer
  }));
}

export async function getSessionSignals(sessionId) {
  return parseSessionSignals(await request(
    API.sessions + '/' + encodeURIComponent(sessionId) + '/policy-signals'));
}

export async function getSessionHandoff(sessionId, options) {
  return parseHandoffPreview(await request(
    API.sessions + '/' + encodeURIComponent(sessionId) + '/handoff', options));
}

export async function createSessionHandoff(sessionId, input) {
  // The panel owns its token across retries, including lost responses.
  return parseHandoffReceipt(await request(
    API.sessions + '/' + encodeURIComponent(sessionId) + '/handoff', {
      method: 'POST', headers: JSON_HEADERS, body: input,
    }));
}

/* -- adoption + source control（Phase 2：纳管座位与五动作；路径只在本模块） */

export async function listAdoptions(machineId) {
  return parseAdoptionList(await request(
    API.adoptions + queryString({ machine_id: machineId })));
}

export async function adoptInstance(machineId, pid, startedAt) {
  return parseAdoption(await request(API.adoptions, {
    method: 'POST',
    headers: JSON_HEADERS,
    body: {
      machine_id: machineId,
      pid: pid,
      started_at: startedAt,
    },
  }));
}

export async function revokeAdoption(sessionId) {
  return parseAdoption(await request(
    API.adoptions + '/' + encodeURIComponent(sessionId), {
      method: 'DELETE',
    }));
}

export async function retryAdoption(sessionId) {
  return parseAdoption(await request(
    API.adoptions + '/' + encodeURIComponent(sessionId) + '/retry', {
      method: 'POST',
      headers: JSON_HEADERS,
    }));
}

export async function controlSession(sessionId, action, reasonCode, payload) {
  var body = {
    action: action,
    reason_code: reasonCode || 'operator_requested',
  };
  if (payload && typeof payload === 'object') {
    if (action === 'append_user_turn' && typeof payload.text === 'string') {
      body.payload = { text: payload.text };
    } else if (action === 'apply_local_profile' &&
               typeof payload.profile_id === 'string') {
      body.payload = { profile_id: payload.profile_id };
    }
  }
  var path = String(sessionId).startsWith('adopt_')
    ? API.adoptions + '/' + encodeURIComponent(sessionId) + '/source/control'
    : API.sessions + '/' + encodeURIComponent(sessionId) + '/control';
  return parseControlEnqueue(await request(path, {
      method: 'POST',
      headers: JSON_HEADERS,
      body: body,
    }));
}

export async function getControlReceipt(commandId, options) {
  return parseControlReceipt(await request(
    API.supervisorReceipts + '/' + encodeURIComponent(commandId), options));
}

// Queue writes never fall back to /messages. Operation lookup is a read-only POST.
const promptQueuePath = sessionId => API.sessions + '/' + encodeURIComponent(sessionId) + '/prompt-queue';
export async function getPromptQueue(sessionId, options) {
  return parsePromptQueueSnapshot(await request(promptQueuePath(sessionId), options));
}
export async function submitPromptQueue(sessionId, body, options = {}) {
  return parsePromptQueueSubmission(await request(promptQueuePath(sessionId) + '/items', {...options, method:'POST',headers:JSON_HEADERS,body}));
}
export async function mutatePromptQueue(sessionId, body, options = {}) {
  return parsePromptQueueMutation(await request(promptQueuePath(sessionId) + '/mutations', {...options,method:'POST',headers:JSON_HEADERS,body}));
}
export async function lookupPromptQueueOperation(sessionId, body, options = {}) {
  return parsePromptQueueLookup(await request(promptQueuePath(sessionId) + '/operations/lookup', {...options,method:'POST',headers:JSON_HEADERS,body}));
}
export async function getPromptQueueHistory(sessionId, {before, signal} = {}) {
  return parsePromptQueueHistory(await request(promptQueuePath(sessionId) + '/history' + queryString({limit:20,before}), {signal}));
}
