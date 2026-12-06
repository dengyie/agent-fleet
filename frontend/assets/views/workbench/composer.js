import {parseWorkbenchRef} from './refs.js';
import {parsePendingOperation, createWorkbenchRecovery} from './pending-operations.js';

const reasonText = reason => reason === 'revision_conflict' ? '另一标签页已更改草稿。本页内容保留在内存，请复制后重新打开以核对。'
  : reason === 'draft_quota' ? '草稿额度已满。本页内容保留在内存，请先复制保存。'
    : '本页内容仅保留在内存，请在离开前复制保存。';

export function createWorkbenchComposer({ref: suppliedRef, journal, send, receipts = {}, identitySignal, onChange = () => {}, onAccepted = () => {}}) {
  const ref = parseWorkbenchRef(suppliedRef);
  const state = {draft: '', revision: 0, durable: false, loaded: false, canSend: false, canControl: false, writing: false,
    queueSupported: false, canEnqueue: false, operations: [], pendingCount: 0, notice: '', error: '', revoked: false, conflict: false};
  let disposed = false, suspended = false, generation = 0, inputVersion = 0, writes = Promise.resolve(), sendController;
  const alive = () => !disposed && !state.revoked && !identitySignal?.aborted;
  const publish = () => {if (alive() && !suspended) onChange(state);};
  const recovery = createWorkbenchRecovery({journal, receipts, identitySignal, onChange: async result => {
    await refreshOperations();
    if (!alive() || !['confirmed', 'rejected'].includes(result?.state)) return;
    state.error = '';
    const queued = result.operationId?.startsWith('native_queue_submission:');
    state.notice = result.state === 'confirmed' && queued
      ? '来源 GET 回执已确认保存到待发队列；尚不代表 Agent 已收到或开始执行。'
      : result.state === 'confirmed'
      ? '来源 GET 回执确认已核对原操作与原标识；来源已确认接受，执行结果以原会话为准。'
      : '来源 GET 回执确认原操作已被拒绝；需要重试时请检查草稿后另行发送。';
    if (result.state === 'confirmed') onAccepted();
    publish();
  }});
  async function refreshOperations() {
    if (!alive()) return;
    const result = await journal.readOperations();
    if (!alive()) return;
    const pending = result.operations.filter(operation => !['confirmed', 'rejected'].includes(operation.recoveryState));
    state.pendingCount = pending.length;
    state.operations = pending.slice(-5); publish();
  }
  function revoke() {
    if (state.revoked || disposed) return;
    generation++; inputVersion++; sendController?.abort(); recovery.suspend();
    Object.assign(state, {draft: '', revision: 0, canSend: false, canControl: false, queueSupported: false, canEnqueue: false, operations: [], pendingCount: 0, writing: false, notice: '', error: '', revoked: true});
    onChange(state);
  }
  const unsubscribe = journal.subscribe(revoke);
  identitySignal?.addEventListener('abort', revoke, {once: true});
  if (identitySignal?.aborted) revoke();
  function persist(text, version) {
    const task = writes.then(async () => {
      if (!alive() || state.conflict) return false;
      const result = await journal.writeDraft(text, {expectedRevision: state.revision});
      if (!alive()) return false;
      if (Number.isSafeInteger(result.revision)) state.revision = result.revision;
      state.durable = result.durable === true;
      if (!result.ok) {
        state.conflict = result.reason === 'revision_conflict';
        state.notice = reasonText(result.reason);
      } else if (version === inputVersion) state.notice = result.durable ? '' : reasonText(result.reason);
      publish(); return result.ok;
    }).catch(() => {if (alive()) {state.notice = reasonText('storage_unavailable'); publish();} return false;});
    writes = task; return task;
  }
  const authorized = (control, queued) => queued ? state.canEnqueue : control ? state.canControl : state.canSend;
  const available = (control, queued = false) => alive() && !suspended && state.loaded && !state.writing &&
    authorized(control, queued) && !state.pendingCount && !state.conflict;
  async function dispatch(protocol, payload, {usesDraft = false} = {}) {
    const queued = protocol === 'native_queue_submission';
    if (!available(!usesDraft, queued)) return;
    const version = generation, submittedInput = inputVersion;
    state.writing = true; state.error = ''; publish();
    await writes;
    if (!alive()) return;
    if (state.conflict || suspended || version !== generation) {state.writing = false; publish(); return;}
    let operation, begun;
    try {
      const operationInput = {ref, protocol, payload, createdAt: Date.now()};
      operation = parsePendingOperation(operationInput);
      // The source identity is the opaque ref. No native/session path enters
      // the frozen payload; resolution happens only at the explicit send call.
      begun = usesDraft
        ? await journal.beginOperation(operationInput, {draftText: state.draft, expectedDraftRevision: state.revision})
        : await journal.saveOperation(operationInput);
    } catch (_) {
      if (alive()) {
        state.writing = false; state.error = '尚未提交到来源，草稿已保留。请核对浏览器存储后重试。';
        await refreshOperations(); publish();
      }
      return;
    }
    if (!alive()) return;
    if (Number.isSafeInteger(begun.revision)) state.revision = begun.revision;
    if (!begun.ok) {
      state.writing = false; state.conflict = begun.reason === 'revision_conflict'; state.notice = reasonText(begun.reason); publish(); return;
    }
    await refreshOperations();
    if (!alive() || suspended || version !== generation || !authorized(!usesDraft, queued)) {state.writing = false; publish(); return;}
    sendController = new AbortController();
    try {
      const result = await send(operation, {signal: sendController.signal});
      if (!alive() || suspended || version !== generation) return;
      if (result?.accepted !== true) throw new Error('来源尚未确认提交');
      await journal.confirmOperation(operation.id);
      if (!alive()) return;
      if (usesDraft && submittedInput === inputVersion) {
        state.draft = ''; const input = ++inputVersion; await persist('', input);
      }
      state.notice = queued ? '已保存到待发队列；尚不代表 Agent 已收到或开始执行。可在原页面管理待发消息。'
        : protocol === 'muse_cancel_v1' ? '来源已接受取消请求；是否停止以原会话为准。'
        : protocol === 'muse_decision_v1' ? '来源已接受本次审批决定；执行结果以原会话为准。'
          : '来源已接受提交；执行和投递结果以原会话为准。'; onAccepted();
    } catch (error) {
      if (!alive() || suspended || version !== generation) return;
      // Even a parsed 409 can be an idempotency mismatch. Keep the original
      // token/body; recovery is GET-only and cannot silently create new work.
      state.error = '操作结果待确认，已保留原操作和标识。';
      await recovery.recover(operation.id);
    } finally {
      if (alive()) {state.writing = false; sendController = null; await refreshOperations(); publish();}
    }
  }
  return {
    getState: () => state,
    async mount() {
      const version = inputVersion, draft = await journal.readDraft();
      if (!alive()) return;
      if (version === inputVersion) state.draft = draft.text;
      state.revision = draft.revision; state.durable = draft.durable; state.loaded = true;
      state.conflict = draft.conflict === true;
      state.notice = draft.conflict || !draft.durable ? reasonText(draft.reason) : '';
      await refreshOperations(); if (!alive()) return;
      await recovery.recover(); publish();
    },
    setDraft(text) {
      if (!alive() || !state.loaded || typeof text !== 'string') return Promise.resolve(false);
      state.draft = text; const version = ++inputVersion; publish(); return persist(text, version);
    },
    updateAuthority({canSend, canControl = false, deliveryLabel = '', queueInput = null}) {
      if (!alive()) return;
      state.canSend = canSend === true; state.canControl = ref.kind === 'muse' && canControl === true; state.deliveryLabel = deliveryLabel;
      state.queueSupported = ref.kind === 'native' && queueInput?.supported === true &&
        (queueInput.schema_version === undefined || queueInput.schema_version === 1);
      state.canEnqueue = state.queueSupported && queueInput.available === true; publish();
    },
    async enqueue() {
      if (!available(false, true)) return;
      if (globalThis.navigator?.onLine === false) {state.error = '当前离线，草稿已保留。联网后请确认入队。'; publish(); return;}
      const text = state.draft.trim();
      if (!text || text.includes('\0') || [...text].length > 2000 || new TextEncoder().encode(text).length > 8000) {
        state.error = '待发消息须为 1–2000 个字符，且不能包含空字符。'; publish(); return;
      }
      return dispatch('native_queue_submission', {text, client_token: globalThis.crypto.randomUUID()}, {usesDraft: true});
    },
    async submit() {
      if (!available(false)) return;
      const text = ref.kind === 'muse' ? state.draft : state.draft.trim();
      if (!text.trim() || text.includes('\0') || (ref.kind === 'native' && [...text].length > 2000) ||
          (ref.kind === 'muse' && [...text].length > 30000) ||
          new TextEncoder().encode(text).length > (ref.kind === 'native' ? 8000 : ref.kind === 'muse' ? 32768 : 65536)) {
        state.error = text.includes('\0') ? '消息不能包含空字符，请修改后发送。'
          : ref.kind === 'native' ? '消息须为 1–2000 个字符。'
            : ref.kind === 'muse' ? 'Muse 消息须为 1–30000 个字符，且不超过 32 KiB。' : '消息不能为空或超过 64 KiB。'; publish(); return;
      }
      const protocol = ref.kind === 'muse' ? 'muse_send_v1' : ref.kind === 'platform' ? 'platform_turn' : 'native_message';
      return dispatch(protocol, {text, [ref.kind === 'muse' ? 'request_id' : 'client_token']: globalThis.crypto.randomUUID()}, {usesDraft: true});
    },
    cancelMuse() {
      if (ref.kind !== 'muse') return Promise.resolve();
      return dispatch('muse_cancel_v1', {request_id: globalThis.crypto.randomUUID()});
    },
    decideMuse(approvalRef, decision) {
      if (ref.kind !== 'muse') return Promise.resolve();
      return dispatch('muse_decision_v1', {request_id: globalThis.crypto.randomUUID(), approval_ref: approvalRef, decision});
    },
    suspend() {if (disposed || suspended) return; suspended = true; generation++; sendController?.abort(); state.writing = false; recovery.suspend();},
    async resume() {if (!alive()) return; suspended = false; await recovery.resume(); publish();},
    dispose() {
      if (disposed) return;
      disposed = true; generation++; inputVersion++; sendController?.abort(); recovery.dispose(); unsubscribe();
      identitySignal?.removeEventListener('abort', revoke);
      Object.assign(state, {draft: '', operations: [], pendingCount: 0, canSend: false, canControl: false, queueSupported: false, canEnqueue: false, writing: false});
    },
  };
}
