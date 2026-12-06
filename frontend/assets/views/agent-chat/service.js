import {parseResultReviewFiles, parseReviewCommentList, parseReviewCommentMutation, parseReviewCommentDelivery, parseReviewCommentLookup} from '../../api/result-review-contracts.js';
import {parseRuntimeInputQueueFallback} from '../../api/runtime-input-fallback-contracts.js';

// Native use cases consume the public HTTP client. No platform Run/conversation
// copies, machine localhost access, CLI arguments or capability inference.
const recoveryEpochs = new Map();
const recoveryEpoch = scope => recoveryEpochs.get(scope) || 0;
export function nativeJournalOrigin(apiOrigin) {
  try {
    const url = new URL(apiOrigin, globalThis.location?.href || 'http://localhost');
    return url.origin + url.pathname.replace(/\/+$/, '');
  } catch (_) {
    return String(apiOrigin || '');
  }
}

// Message/task recovery is sessionStorage-backed, but its keys are account
// scoped. Keep the cleanup at the shell boundary so an evicted route cannot
// leave the old account's plaintext behind until the next reload.
export function clearNativeRecoveryJournals({apiOrigin, accountId, storage} = {}) {
  if (!accountId) return 0;
  const origin = nativeJournalOrigin(apiOrigin);
  const scope = JSON.stringify([origin, accountId]);
  recoveryEpochs.set(scope, recoveryEpoch(scope) + 1);
  const keys = [];
  try {
    storage ??= globalThis.sessionStorage;
    if (!storage) return 0;
    for (let index = 0; index < storage.length; index++) {
      const key = storage.key(index);
      if (!key) continue;
      let value;
      try { value = JSON.parse(key); } catch (_) { continue; }
      if (!Array.isArray(value) || nativeJournalOrigin(value[1]) !== origin || value[2] !== accountId ||
          !['fleet-native-message', 'fleet-native-task'].includes(value[0])) continue;
      keys.push(key);
    }
    for (const key of keys) storage.removeItem(key);
  } catch (_) {
    // sessionStorage may be disabled or throw on a cross-document teardown;
    // mounted views still retain their in-memory recovery state until dispose.
  }
  return keys.length;
}

function recoveryCurrent(key) {
  let value;
  try { value = JSON.parse(key); } catch (_) { return () => true; }
  if (!Array.isArray(value) || !value[2]) return () => true;
  const scope = JSON.stringify([nativeJournalOrigin(value[1]), value[2]]);
  const epoch = recoveryEpoch(scope);
  return () => epoch === recoveryEpoch(scope);
}

export function createNativeChatService(api) {
  function runtimeReceipt(value, id, operation, generation) {
    if (value?.session_id !== id || operation && value.operation !== operation ||
        generation && value.runtime_generation !== generation) throw new Error('原生输入回执与当前会话不一致');
    return value;
  }
  async function readBoundTask(id, sessionId, signal) {
    const {task} = await api.getTask(id, {signal});
    if (task.task_id !== id || sessionId && task.session_id !== sessionId) throw new Error('任务结果与当前会话不一致');
    return task;
  }
  return {
    async readSession(id, {position = {tail: true}, signal} = {}) {
      const detailJob = api.getSession(id, {signal});
      // AGF terminals publish source_record, not synthetic assistant messages.
      // Decide before advancing the shared cursor, including on the first read.
      // Unknown provenance stays on the ordinary bounded event contract.
      const transcriptJob = detailJob.then(async value => ({cursorSafe:true, page:await api.getSessionEvents(id, {...position,
        limit:100, includeSource:value.session.launch_origin === 'agf', signal})}), async () =>
        ({cursorSafe:false, page:await api.getSessionEvents(id, {...position, limit:100, includeSource:false, signal})}));
      const [detail, transcript] = await Promise.allSettled([detailJob, transcriptJob]);
      const session = detail.status === 'fulfilled' ? detail.value.session : null;
      const page = transcript?.status === 'fulfilled' ? transcript.value.page : null;
      if (session && session.session_id !== id) throw new Error('会话响应与请求标识不一致');
      if (page?.events?.some(event => event.session_id !== id)) throw new Error('事件不属于当前会话');
      return {session, page, cursorSafe:transcript?.status === 'fulfilled' && transcript.value.cursorSafe,
        authorityVerified: detail.status === 'fulfilled',
        error: detail.status === 'rejected' ? detail.reason : transcript?.status === 'rejected' ? transcript.reason : null};
    },
    async readTask(id, signal) {
      const {task} = await api.getTask(id, {signal});
      if (task.task_id !== id) throw new Error('任务响应与请求标识不一致');
      return task;
    },
    async readResults(id, sessionId, signal) {
      const task = await readBoundTask(id, sessionId, signal);
      const [diff, files] = await Promise.allSettled([
        task.result?.has_diff_patch ? api.getTaskDiff(id, {signal}) : Promise.resolve(null),
        api.listTaskFiles(id, {signal}),
      ]);
      if ((diff.status === 'fulfilled' && diff.value && diff.value.task_id !== id) ||
          (files.status === 'fulfilled' && files.value.task_id !== id)) throw new Error('任务快照标识不一致');
      // A task may be retried while its snapshots are loading. Do not publish
      // snapshots from a newer attempt bound to a different conversation.
      await readBoundTask(id, sessionId, signal);
      return {task, diff:diff.status === 'fulfilled' ? diff.value : null,
        files:files.status === 'fulfilled' ? files.value.files : null,
        diffError:diff.status === 'rejected' ? diff.reason : null,
        filesError:files.status === 'rejected' ? files.reason : null};
    },
    async readResultFile(id, sessionId, path, signal) {
      await readBoundTask(id, sessionId, signal);
      const file = await api.getTaskFile(id, path, {signal});
      if (file.path !== path) throw new Error('文件快照路径不一致');
      await readBoundTask(id, sessionId, signal);
      return file;
    },
    async readContinuationResults(sessionId, {before, signal} = {}) {
      const page = await api.getContinuationResults(sessionId, {before, signal});
      if (page.session_id !== sessionId || page.results.some(row => row.session_id !== sessionId)) throw new Error('续聊成果与当前会话不一致');
      return page;
    },
    async readContinuationResult(sessionId, commandId, signal) {
      const value = await api.getContinuationResult(sessionId, commandId, {signal});
      if (value.session_id !== sessionId || value.result.session_id !== sessionId || value.result.command_id !== commandId) throw new Error('续聊成果与当前操作不一致');
      return value.result;
    },
    async readResultReviewFiles(sessionId, commandId, options) {
      return parseResultReviewFiles(await api.getResultReviewFiles(sessionId, commandId, options));
    },
    async readResultReviewComments(sessionId, commandId, expected = {}, options) {
      return parseReviewCommentList(await api.getResultReviewComments(sessionId, commandId, options), {...expected,session_id:sessionId,command_id:commandId});
    },
    async createResultReviewComment(sessionId, commandId, body, expected = {}, options) {
      return parseReviewCommentMutation(await api.createResultReviewComment(sessionId, commandId, body, options), {...expected,session_id:sessionId,command_id:commandId,
        ...Object.fromEntries(['result_digest','file_key','hunk_digest','side','start_line','end_line','body'].map(key=>[key,body[key]]))});
    },
    async editResultReviewComment(sessionId, commandId, commentId, body, expected = {}, options) {
      return parseReviewCommentMutation(await api.editResultReviewComment(sessionId, commandId, commentId, body, options), {...expected,session_id:sessionId,command_id:commandId,
        comment_id:commentId,revision:String(BigInt(body.expected_revision)+1n),body:body.body});
    },
    async deliverResultReviewComments(sessionId, commandId, body, expected = {}, options) {
      return parseReviewCommentDelivery(await api.deliverResultReviewComments(sessionId, commandId, body, options), {...expected,comments:body.comments});
    },
    async lookupResultReviewOperation(sessionId, commandId, body, expected = {}, options) {
      return parseReviewCommentLookup(await api.lookupResultReviewOperation(sessionId, commandId, body, options), expected);
    },
    create: input => api.createTask(input),
    send: (id, operation) => api.sendSessionMessage(id, operation.text, operation.client_token),
    async steer(id, body, options) {
      return runtimeReceipt(await api.steerSession(id, body, options), id, 'steer', body.expected_runtime_generation);
    },
    async interrupt(id, body, options) {
      return runtimeReceipt(await api.interruptSession(id, body, options), id, 'interrupt', body.expected_runtime_generation);
    },
    async lookupRuntimeInput(id, body, options) {
      return runtimeReceipt(await api.lookupRuntimeInput(id, body, options), id);
    },
    async queueRuntimeInputFallback(id, requestId, body, options) {
      return parseRuntimeInputQueueFallback(await api.queueRuntimeInputFallback(id, requestId, body, options),
        {receipt: {session_id: id, request_id: requestId}});
    },
    async lookupRuntimeInputQueueFallback(id, requestId, body, options) {
      return parseRuntimeInputQueueFallback(await api.lookupRuntimeInputQueueFallback(id, requestId, body, options),
        {receipt: {session_id: id, request_id: requestId}});
    },
    control: (id, action, payload) => api.controlSession(id, action, 'operator_requested', payload),
    async receipt(id, sessionId, signal) {
      const receipt = await api.getControlReceipt(id, {signal});
      if (receipt.command_id !== id || receipt.session_id !== sessionId) throw new Error('命令回执与当前会话不一致');
      return receipt;
    },
  };
}

// Per-tab recovery journal. It is scoped to the API and authenticated account;
// restoration only renders a card. A user action is required to replay a POST.
export function createMessageJournal(storage, key) {
  const current = recoveryCurrent(key);
  return {
    read() {
      if (!current()) return null;
      try {
        const value = JSON.parse(storage?.getItem(key) || 'null');
        if (typeof value?.text !== 'string' || !value.text.trim() || [...value.text].length > 2000 ||
            typeof value.client_token !== 'string' || !/^[\w-]{1,128}$/.test(value.client_token)) return null;
        return {text: value.text, client_token: value.client_token,
          ...(typeof value.command_id === 'string' && value.command_id ? {command_id: value.command_id} : {})};
      } catch (_) { return null; }
    },
    write(operation) {
      if (!current()) return;
      try { storage?.setItem(key, JSON.stringify({text: operation.text, client_token: operation.client_token, command_id: operation.command_id})); }
      catch (_) { /* The in-memory operation remains recoverable in this view. */ }
    },
    clear() { if (!current()) return; try { storage?.removeItem(key); } catch (_) {} },
  };
}

export function createTaskJournal(storage, key) {
  const current = recoveryCurrent(key);
  return {
    read() {
      if (!current()) return null;
      try {
        const value = JSON.parse(storage?.getItem(key) || 'null');
        if (!value || !['machine', 'project', 'agent_type', 'instruction', 'client_token'].every(field => typeof value[field] === 'string' && value[field].trim()) ||
            [...value.instruction].length > 2000 || !/^[\w-]{1,128}$/.test(value.client_token)) return null;
        if (value.provider_account_id !== undefined && (value.agent_type !== 'agy' || !/^pa_[a-f0-9]{32}$/.test(value.provider_account_id))) return null;
        return Object.freeze({machine:value.machine, project:value.project, agent_type:value.agent_type,
          instruction:value.instruction, client_token:value.client_token,
          ...(value.provider_account_id ? {provider_account_id:value.provider_account_id} : {})});
      } catch (_) { return null; }
    },
    write(operation) { if (!current()) return; try { storage?.setItem(key, JSON.stringify(operation)); } catch (_) {} },
    clear() { if (!current()) return; try { storage?.removeItem(key); } catch (_) {} },
  };
}

// Session and account binding are retained by this view-specific adapter.
export function createPromptQueueService(api,sessionId) {
  return {
    read: options => api.getPromptQueue(sessionId,options),
    submit:(body,options) => api.submitPromptQueue(sessionId,body,options),
    mutate:(body,options) => api.mutatePromptQueue(sessionId,body,options),
    lookup:(body,options) => api.lookupPromptQueueOperation(sessionId,body,options),
    history:options => api.getPromptQueueHistory(sessionId,options),
  };
}
