import {parseRuntimeInputCapabilities, parseRuntimeInputReceipt} from '../../api/contracts.js';
import {parseInputCapabilities} from '../../api/prompt-queue-contracts.js';
import {parseRuntimeInputQueueFallback} from '../../api/runtime-input-fallback-contracts.js';

const frozen = value => Object.freeze({...value, body: Object.freeze({...value.body}),
  ...(value.receipt ? {receipt: Object.freeze({...value.receipt})} : {}), ...(value.result ? {result: value.result} : {})});
const token = () => globalThis.crypto.randomUUID();
const unresolved = value => !value.receipt || ['pending', 'unknown'].includes(value.receipt.state);
const receiptFor = (receipt, operation, sessionId) => parseRuntimeInputReceipt({receipt, request_id: 'runtime_ui'}, {
  session_id: sessionId, operation: operation.operation,
  runtime_generation: operation.body.expected_runtime_generation,
  request_id: operation.receipt?.request_id, command_id: operation.receipt?.command_id,
});
const validText = text => typeof text === 'string' && !!text.trim() && [...text].length <= 2000 &&
  !/[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/.test(text) &&
  new TextEncoder().encode(text).length <= 8000;

export function runtimeInputPresentation(receipt, operation = 'steer') {
  const kind = receipt?.operation || operation;
  if (!receipt || receipt.state === 'unknown') return {label: kind === 'interrupt'
    ? '中断是否送达尚未确认' : '补充是否送达尚未确认', canQueue: false, readOnly: true};
  if (receipt.state === 'pending') return {label: kind === 'interrupt' ? '中断已入队，等待节点确认'
    : '补充已入队，等待节点确认', canQueue: false, readOnly: true};
  if (receipt.state === 'rejected') return {label: kind === 'interrupt' ? '当前轮未接受中断请求'
    : '当前轮未接收这条补充', canQueue: false, readOnly: false};
  if (kind === 'interrupt') return {label: receipt.completion_observed === true && receipt.writer_blocked === false
    ? '已确认中断且写入已释放' : '已请求中断，等待结束确认', canQueue: false, readOnly: true};
  return {label: '当前轮已接受补充', canQueue: false, readOnly: false};
}

// No timer, EventSource or transcript reader. The owning chat/workbench
// reader calls refresh with its existing abort/current-generation boundary.
// Restoring or retrying an operation can only lookup the original token.
export function createRuntimeInputController({sessionId, service, journal, identitySignal,
  onChange = () => {}, newToken = token, isOnline = () => globalThis.navigator?.onLine !== false}) {
  const state = {capability: null, queueCapability: null, operations: [], fallbackOperations: [],
    confirmationToken: null, writing: false, revoked: false, error: '', storageWarning: ''};
  let disposed = false, suspended = false, epoch = 0, authorityVersion = 0, fallbackAuthorityVersion = 0, reading = null;
  const aborters = new Set();
  const current = version => !disposed && !suspended && !state.revoked && !identitySignal?.aborted && version === epoch;
  const publish = () => {if (current(epoch)) onChange(state);};
  const request = () => {const controller = new AbortController(); aborters.add(controller);
    return {signal: controller.signal, done: () => aborters.delete(controller)};};
  const matches = (left, right) => left.operation === right.operation && left.body.client_token === right.body.client_token;
  function stop() {epoch++; for (const controller of aborters) controller.abort(); aborters.clear(); reading = null; state.writing = false;}
  function revoke() {if (state.revoked) return; state.revoked = true; stop(); state.operations = []; state.fallbackOperations = [];
    state.confirmationToken = null; state.capability = null; state.queueCapability = null; state.error = '';}
  const unsubscribe = journal.subscribe?.(revoke);
  identitySignal?.addEventListener('abort', revoke, {once: true});
  if (identitySignal?.aborted) revoke();
  function authority(value, queueCapability) {
    const next = value ? parseRuntimeInputCapabilities(value) : null;
    const nextQueue = queueCapability ? parseInputCapabilities({queue: queueCapability}).queue : null;
    // A routine reader refresh with identical authority cannot invalidate a
    // persisted click. Fallback additionally ignores the current generation.
    if (JSON.stringify(next) !== JSON.stringify(state.capability)) authorityVersion++;
    if (!!next !== !!state.capability || JSON.stringify(nextQueue) !== JSON.stringify(state.queueCapability)) fallbackAuthorityVersion++;
    state.capability = next; state.queueCapability = nextQueue;
    if (!state.capability || !state.queueCapability?.available) state.confirmationToken = null;
  }
  function replace(operation, receipt) {
    const previous = operation.receipt;
    if (previous && (previous.state !== 'pending' && (receipt.state !== previous.state || receipt.reason_code !== previous.reason_code) ||
        previous.writer_blocked === false && receipt.writer_blocked || previous.completion_observed === true && receipt.completion_observed !== true)) {
      throw new Error('runtime_receipt_conflict');
    }
    const updated = frozen({...operation, receipt});
    state.operations = state.operations.map(value => matches(value, operation) ? updated : value);
    return updated;
  }
  async function accept(operation, value, version) {
    if (!current(version)) return;
    const receipt = receiptFor(value, operation, sessionId);
    const previous = operation.receipt;
    if (previous && previous.state !== 'pending' && (receipt.state !== previous.state || receipt.reason_code !== previous.reason_code)) {
      throw new Error('runtime_receipt_conflict');
    }
    const saved = await journal.noteReceipt(operation, receipt);
    if (!current(version)) return;
    if (saved?.ok === false) throw new Error('runtime_receipt_conflict');
    replace(operation, receipt);
  }
  async function lookup(operation, version, signal) {
    if (!current(version) || !state.capability) return;
    const req = request();
    const abort = () => aborters.forEach(controller => controller.abort());
    signal?.addEventListener('abort', abort, {once: true});
    try {
      if (signal?.aborted) return;
      const receipt = await service.lookupRuntimeInput(sessionId, {client_token: operation.body.client_token}, {signal: req.signal});
      if (!signal?.aborted) await accept(operation, receipt, version);
    } catch (error) {
      if (!current(version) || signal?.aborted) return;
      if ([401, 403].includes(error?.status)) revoke();
      else state.error = '原操作暂不可确认，请继续查询；不会重新发送。';
    } finally {signal?.removeEventListener('abort', abort); req.done(); if (current(version)) publish();}
  }
  const canWrite = operation => current(epoch) && !state.writing && isOnline() &&
    state.capability?.available === true && state.capability.capabilities.includes(operation) &&
    !state.fallbackOperations.some(value => !value.result) &&
    !state.operations.some(value => unresolved(value) || value.receipt.writer_blocked);
  const parentFor = fallback => state.operations.find(value => value.operation === 'steer' &&
    value.receipt?.request_id === fallback.body.parent_request_id);
  const queueAuthority = () => current(epoch) && !state.writing && isOnline() && !!state.capability &&
    state.queueCapability?.supported === true && state.queueCapability.available === true && state.queueCapability.schema_version === 1;
  const fallbackFor = operation => state.fallbackOperations.find(value => value.body.parent_request_id === operation?.receipt?.request_id);
  const canQueueFallback = clientToken => {
    const operation = state.operations.find(value => value.body.client_token === clientToken);
    return queueAuthority() && operation?.operation === 'steer' && operation.receipt?.state === 'rejected' &&
      operation.receipt.writer_blocked === true && !fallbackFor(operation) &&
      !state.fallbackOperations.some(value => !value.result) &&
      !state.operations.some(value => value !== operation && (unresolved(value) || value.receipt.writer_blocked));
  };
  const canRetryFallback = clientToken => {
    const operation = state.fallbackOperations.find(value => value.body.client_token === clientToken), parent = parentFor(operation || {body: {}});
    return queueAuthority() && !!parent && parent.receipt.state === 'rejected' && parent.receipt.writer_blocked &&
      operation?.recoveryState === 'not_found' && !operation.result;
  };
  function replaceFallback(operation, changes) {
    const updated = frozen({...operation, ...changes});
    state.fallbackOperations = state.fallbackOperations.map(value => matches(value, operation) ? updated : value);
    return updated;
  }
  async function acceptFallback(operation, value, version) {
    if (!current(version)) return;
    const parent = parentFor(operation);
    if (!parent || parent.receipt?.state !== 'rejected') throw new Error('runtime_fallback_parent_conflict');
    const previous = state.fallbackOperations.find(row => matches(row, operation));
    const result = parseRuntimeInputQueueFallback(value, {receipt: {
      session_id: sessionId, request_id: parent.receipt.request_id, command_id: parent.receipt.command_id,
      runtime_generation: parent.receipt.runtime_generation, reason_code: parent.receipt.reason_code, created_s: parent.receipt.created_s,
      ...(parent.receipt.completion_observed === true ? {completion_observed: true} : {}),
    }, queue: previous?.result?.queue});
    const saved = await journal.noteFallbackReceipt(operation, result);
    if (!current(version)) return;
    if (saved?.ok === false) throw new Error('runtime_fallback_receipt_conflict');
    replace(parent, result.receipt); replaceFallback(operation, {result, recoveryState: 'confirmed'}); state.error = '';
  }
  async function lookupFallback(operation, version, signal) {
    if (!current(version) || !state.capability || signal?.aborted) return;
    const req = request(), abort = () => aborters.forEach(controller => controller.abort());
    signal?.addEventListener('abort', abort, {once: true});
    try {
      const result = await service.lookupRuntimeInputQueueFallback(sessionId, operation.body.parent_request_id,
        {client_token: operation.body.client_token}, {signal: req.signal});
      if (!signal?.aborted) await acceptFallback(operation, result, version);
    } catch (error) {
      if (!current(version) || signal?.aborted) return;
      if ([401, 403].includes(error?.status)) revoke();
      else if (error?.status === 404 && !state.fallbackOperations.find(value => matches(value, operation))?.result) {
        replaceFallback(operation, {recoveryState: 'not_found'});
        state.error = '尚未查到原转队操作。可显式重试同一操作，或继续查询。';
      } else state.error = '转队结果尚未确认，请查询原转队操作。';
    } finally {signal?.removeEventListener('abort', abort); req.done(); if (current(version)) publish();}
  }
  async function writeFallback(parentToken, retryToken) {
    if (retryToken ? !canRetryFallback(retryToken) : !canQueueFallback(parentToken)) return false;
    const version = epoch, authority = fallbackAuthorityVersion;
    const parent = state.operations.find(value => value.body.client_token === parentToken);
    const operation = retryToken ? state.fallbackOperations.find(value => value.body.client_token === retryToken)
      : frozen({operation: 'queue_fallback', body: {client_token: newToken(), parent_request_id: parent.receipt.request_id}, createdAt: Date.now()});
    state.writing = true; state.confirmationToken = null; state.error = '';
    if (!retryToken) state.fallbackOperations = [...state.fallbackOperations, operation];
    publish();
    try {
      const saved = await journal.saveOperation(operation);
      if (!current(version)) return false;
      if (saved?.ok === false) {
        const stored = await journal.read();
        if (current(version)) {state.operations = (stored.operations || []).map(frozen);
          state.fallbackOperations = (stored.fallbackOperations || []).map(frozen);
          state.error = '原转队操作无法冻结，请核对已保存的原操作。';}
        return false;
      }
      if (saved?.durable === false) state.storageWarning = '原操作仅保留在此页面内存；刷新或关闭后无法恢复。';
      if (authority !== fallbackAuthorityVersion || !state.capability || !state.queueCapability?.available) {
        state.error = '当前权限已变化，转队尚未发送；请查询原操作。'; return false;
      }
      replaceFallback(operation, {recoveryState: 'unknown'});
      const req = request();
      try {
        const result = await service.queueRuntimeInputFallback(sessionId, operation.body.parent_request_id,
          {client_token: operation.body.client_token}, {signal: req.signal});
        await acceptFallback(operation, result, version);
      } catch (error) {
        if (!current(version)) return false;
        if ([401, 403].includes(error?.status)) {revoke(); return false;}
        state.error = '转队结果尚未确认，正在查询原操作。'; await lookupFallback(operation, version);
      } finally {req.done();}
      return current(version);
    } finally {if (current(version)) {state.writing = false; publish();}}
  }
  async function write(operation, text) {
    if (!canWrite(operation) || operation === 'steer' && !validText(text)) return false;
    const version = epoch, authority = authorityVersion;
    const body = {client_token: newToken(), expected_runtime_generation: state.capability.runtime_generation,
      ...(operation === 'steer' ? {text} : {})};
    const value = frozen({operation, body, createdAt: Date.now()});
    state.writing = true; state.error = ''; state.operations = [...state.operations, value]; publish();
    try {
      const saved = await journal.saveOperation(value);
      if (!current(version)) return false;
      if (saved?.ok === false) {state.error = '原操作无法冻结，已停止发送。'; return false;}
      if (saved?.durable === false) state.storageWarning = '原操作仅保留在此页面内存；刷新或关闭后无法恢复。';
      if (authority !== authorityVersion || !state.capability?.available || state.capability.runtime_generation !== body.expected_runtime_generation) {
        state.error = '当前轮已变化，原操作未发送；请核对原回执。'; return false;
      }
      const req = request();
      try {
        const receipt = await service[operation](sessionId, value.body, {signal: req.signal});
        await accept(value, receipt, version);
      } catch (error) {
        if (!current(version)) return false;
        if ([401, 403].includes(error?.status)) {revoke(); return false;}
        state.error = '发送结果尚未确认，正在查询原操作。';
        await lookup(value, version);
      } finally {req.done();}
      return current(version);
    } finally {if (current(version)) {state.writing = false; publish();}}
  }
  return {
    getState: () => state,
    canWrite,
    canQueueFallback, canRetryFallback,
    prepareQueueFallback(clientToken) {if (canQueueFallback(clientToken)) {state.confirmationToken = clientToken; publish();}},
    cancelQueueFallback() {state.confirmationToken = null; publish();},
    queueFallback: clientToken => writeFallback(clientToken),
    retryQueueFallback: clientToken => writeFallback(null, clientToken),
    async lookupQueueFallback(clientToken) {
      const operation = state.fallbackOperations.find(value => value.body.client_token === clientToken);
      if (operation) await lookupFallback(operation, epoch);
    },
    async mount(capability, queueCapability) {
      if (!current(epoch)) return;
      authority(capability, queueCapability);
      const version = epoch, stored = await journal.read();
      if (!current(version)) return;
      state.operations = (stored.operations || []).map(frozen);
      state.fallbackOperations = (stored.fallbackOperations || []).map(frozen);
      if (stored.durable === false) state.storageWarning = '原操作仅保留在此页面内存；刷新或关闭后无法恢复。';
      publish(); await this.refresh();
    },
    updateAuthority(capability, queueCapability) {if (!current(epoch)) return; authority(capability, queueCapability); publish();},
    steer: text => write('steer', text),
    interrupt: () => write('interrupt'),
    async lookup(clientToken) {
      const operation = state.operations.find(value => value.body.client_token === clientToken);
      if (operation) await lookup(operation, epoch);
    },
    async refresh({signal, current: readerCurrent = () => true} = {}) {
      if (!current(epoch) || !state.capability || state.writing || !readerCurrent() || reading) return reading;
      const version = epoch;
      const job = (async () => {
        for (const operation of [...state.operations]) {
          if (!current(version) || !readerCurrent() || signal?.aborted) return;
          if (unresolved(operation) || operation.receipt.state === 'accepted' && operation.receipt.writer_blocked) {
            await lookup(operation, version, signal);
          }
        }
        for (const operation of [...state.fallbackOperations]) {
          if (!current(version) || !readerCurrent() || signal?.aborted) return;
          if (!operation.result) await lookupFallback(operation, version, signal);
        }
      })();
      reading = job;
      try {await job;} finally {if (reading === job) reading = null;}
    },
    clearSensitive: revoke,
    suspend() {if (disposed) return; suspended = true; stop();},
    resume() {if (!disposed && !state.revoked) {suspended = false; stop();}},
    dispose() {if (disposed) return; stop(); disposed = true; state.operations = []; state.fallbackOperations = []; state.confirmationToken = null;
      state.capability = null; state.queueCapability = null;
      unsubscribe?.(); journal.dispose?.(); identitySignal?.removeEventListener('abort', revoke);},
  };
}
