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
} from './contracts.js';
import {parseContinuationResults} from './continuation-results.js';
import {parseProviderAccounts} from './provider-account-contracts.js';
import {parsePromptQueueSnapshot, parsePromptQueueSubmission, parsePromptQueueMutation, parsePromptQueueLookup, parsePromptQueueHistory} from './prompt-queue-contracts.js';
import {parseWorkbenchCapabilities, parseWorkbenchPage, parseWorkbenchOpen, parseWorkbenchRef} from './workbench-contracts.js';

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
  return parseWorkbenchOpen(await request('/workbench/sessions/' + encodeURIComponent(ref.id) + '/open' +
    queryString({kind: ref.kind}), options), ref.kind);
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
