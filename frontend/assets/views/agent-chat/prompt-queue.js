import {validPromptText} from '../../api/prompt-queue-contracts.js';
import {queueOperationKey} from './queue-journal.js';

const newToken = () => globalThis.crypto?.randomUUID?.() || 'pq-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2);
const clone = value => JSON.parse(JSON.stringify(value));
const freeze = value => {for (const nested of Object.values(value)) if (nested && typeof nested === 'object') freeze(nested); return Object.freeze(value);};
const errorLabels = {queue_changed:'队列已变化，请核对最新内容后重新操作。',queue_already_committed:'消息已生成原命令，无法再取消或编辑，请查看原命令。',
  idempotency_conflict:'原操作标识与内容冲突，已停止发送，请核对原操作。',queue_unsupported:'当前会话不支持待发队列。',queue_target_changed:'会话运行目标已变化，请核对原会话。',
  queue_full:'待发队列已满，请保留草稿并稍后重试。',rate_limited:'操作过于频繁，请保留草稿并稍后重试。'};
const uncertain = error => !error?.status || error.status >= 500 || ['timeout','network','parse','contract'].includes(error.kind);
export const queueItemLabel = item => item?.state === 'committed' && ['delivered','accepted'].includes(item.receipt_status) ? '节点已接收，等待执行'
  : item?.state === 'committed' && item.receipt_status === 'succeeded' ? '已交付原会话，等待本回合结束证据'
  : ({pending:'待发送',paused:'已暂停',blocked:'已阻塞',committed:'命令已创建，等待节点回执',received:'节点已接收，等待执行',
  running:'正在执行',unknown:'结果未知，后续消息已阻塞',succeeded:'本回合已完成',failed:'本回合失败',cancelled:'已取消',expired:'已过期',rejected:'节点拒绝执行'}[item?.state] || '状态待确认');

// Mount/resume only read snapshots and operation lookup. Every business POST
// originates in an explicit enqueue/mutation/retry user action.
export function createPromptQueueController({sessionId,service,journal,onChange = () => {},interval = 4000,isOnline = () => globalThis.navigator?.onLine !== false}) {
  const state = {snapshot:null,draft:'',operations:[],history:[],historyCursor:null,hasMoreHistory:false,historyLoaded:false,historyLoading:false,
    error:'',readError:'',storageWarning:'',loading:false,writing:false,supported:false,available:false,revoked:false,retryAt:0};
  let disposed = false, suspended = false, mounted = false, generation = 0, timer, reading = null,authorityVersion = 0,readFailureCount = 0,readRetryAt = 0;
  const aborters = new Set();
  const current = version => !disposed && !suspended && version === generation;
  const readPaused = () => Date.now() < Math.max(state.retryAt, readRetryAt);
  const publish = () => {if (!disposed && !suspended) onChange(state);};
  function request() {const controller = new AbortController();aborters.add(controller);return {signal:controller.signal,done:() => aborters.delete(controller)};}
  function authority(capability) {
    state.supported = capability?.supported === true && (capability?.schema_version === undefined || capability?.schema_version === 1);
    state.available = state.supported && capability?.available === true && !state.revoked;
  }
  function storageNotice(reason = journal.durabilityReason?.()) {
    return reason === 'account_identity_unavailable'
      ? '当前操作员没有稳定账号 ID，草稿与原操作仅保存在此页面内存；刷新或关闭页面后无法找回。'
      : '浏览器存储不可用，当前草稿与原操作仅保存在此页面内存；刷新或关闭页面后无法找回。';
  }
  async function stored(method,...args) {
    try { const durable = await journal[method](...args); if (durable === false) state.storageWarning = storageNotice(); return durable; }
    catch (_) {state.storageWarning = storageNotice();return false;}
  }
  function apply(snapshot) {
    if (!snapshot || snapshot.session_id !== sessionId) throw new Error('队列不属于当前会话');
    if (state.snapshot && BigInt(snapshot.revision) < BigInt(state.snapshot.revision)) return;
    state.snapshot = snapshot;
  }
  async function loseAccess(error) {
    authorityVersion++;state.revoked = true;state.available = false;state.snapshot = null;state.history = [];state.operations = [];state.draft = '';
    state.historyCursor = null;state.hasMoreHistory = false;state.historyLoaded = false;
    state.loading = false;state.writing = false;state.historyLoading = false;state.retryAt = 0;state.readError = '';readFailureCount = 0;readRetryAt = 0;reading = null;
    state.error = '当前账号已无法访问此会话，已清除本地草稿与待核对正文。';
    generation++;aborters.forEach(value => value.abort());aborters.clear();clearTimeout(timer);
    await stored(typeof journal.clearAccount === 'function' ? 'clearAccount' : 'clear');publish();
  }
  function explain(error, {setRetry = true} = {}) {
    let text = errorLabels[error?.code] || error?.detail || error?.message || '连接暂不可用，请查询原操作。';
    if (error?.status === 429) {if (setRetry) state.retryAt = Math.max(state.retryAt, Date.now() + (error.retryAfter || 5) * 1000);text += ' 请等待 ' + (error.retryAfter || 5) + ' 秒后再操作。';}
    return text;
  }
  function noteReadRetry(error) {
    if (error?.status === 429) readRetryAt = Math.max(readRetryAt, Date.now() + (error.retryAfter || 5) * 1000);
    else backoffRead(error);
  }
  function backoffRead(error) {
    if (error?.status === 429) return;
    const delay = Math.min(15000, 1000 * (2 ** Math.min(readFailureCount, 4)));
    readFailureCount = Math.min(readFailureCount + 1, 4);
    readRetryAt = Date.now() + delay;
  }
  async function accepted(op,result,version) {
    if (!current(version)) return;
    if (op.kind === 'mutation' && result.receipt?.request_id !== op.body.request_id) throw new Error('原操作回执标识不一致');
    if (op.kind === 'submission' && !result.item) throw new Error('原提交回执缺少消息');
    if (result.snapshot) apply(result.snapshot);
    state.operations = state.operations.filter(value => queueOperationKey(value) !== queueOperationKey(op));
    await stored('removeOperation',queueOperationKey(op));
    if (!current(version)) return;
    if (op.kind === 'submission' && state.draft.trim() === op.body.text.trim()) {state.draft = '';await stored('setDraft','');}
    if (result.receipt && result.receipt.outcome === 'rejected') state.error = explain({code:result.receipt.error?.code || result.receipt.outcome});
  }
  async function recover(op,version) {
    if (!current(version) || readPaused()) return;
    const req = request();
    try {
      const result = await service.lookup(op.kind === 'submission' ? {client_token:op.body.client_token} : {request_id:op.body.request_id},{signal:req.signal});
      await accepted(op,result,version);
    } catch (error) {
      if (!current(version)) return;
      if ([401,403].includes(error.status)) {await loseAccess(error);return;}
      op.status = error.status === 404 ? 'not_found' : 'unknown';
      op.error = error.status === 404 ? '尚未查到原操作。可继续查询，或显式重试相同的原请求。' : explain(error,{setRetry:false});
      if (error.status !== 404) noteReadRetry(error);
    } finally {req.done();if (current(version)) publish();}
  }
  async function refresh() {
    if (!mounted || disposed || suspended || state.revoked || !state.supported) return;
    if (reading) return reading;
    if (readPaused()) {schedule();return;}
    const version = generation, req = request();state.loading = !state.snapshot;publish();
    const job = (async () => {
      try {
        // Original operation lookup precedes snapshot reads during recovery.
        // An unrelated snapshot outage must not prevent finding a lost receipt.
        for (const op of [...state.operations]) {
          if (!current(version) || readPaused()) return;
          if (op.status !== 'conflict') await recover(op,version);
        }
        if (!current(version) || readPaused()) return;
        const snapshot = await service.read({signal:req.signal});
        if (!current(version)) return;
        apply(snapshot);state.readError = '';readFailureCount = 0;readRetryAt = 0;
      } catch (error) {
        if (!current(version)) return;
        if ([401,403,404].includes(error.status)) await loseAccess(error);
        else {state.readError = explain(error,{setRetry:false});noteReadRetry(error);}
      } finally {
        req.done();if (version === generation) reading = null;
        if (current(version)) {state.loading = false;publish();schedule();}
      }
    })();
    reading = job;return job;
  }
  function schedule() {
    clearTimeout(timer);
    if (!disposed && !suspended && state.supported && !state.revoked) {
      const wait = Math.max(interval, state.retryAt - Date.now(), readRetryAt - Date.now(), 0);
      timer = setTimeout(refresh,wait);timer.unref?.();
    }
  }
  async function load() {
    const version = generation;
    const saved = await journal.read().catch(() => ({draft:'',operations:[],durable:false}));
    if (!current(version)) return;
    state.draft = saved.draft || '';state.operations = (saved.operations || []).map(op => ({...op,body:freeze(clone(op.body)),status:['conflict','retryable'].includes(op.status) ? op.status : 'unknown'}));
    if (saved.durable === false) state.storageWarning = storageNotice(saved.durabilityReason);
    publish();await refresh();
  }
  const canWrite = (requireNativeUse = true) => mounted && !disposed && !suspended && !state.writing && state.supported &&
    (!requireNativeUse || state.available) && !state.revoked && !!state.snapshot && Date.now() >= state.retryAt;
  const canCancel = () => canWrite(false) && state.snapshot.capabilities.cancel === true;
  async function write(op) {
    const version = generation;
    state.writing = true;state.error = '';op.status = 'submitting';
    if (!state.operations.includes(op)) state.operations.push(op);
    await stored('saveOperation',op);publish();
    if (!current(version)) return false;
    const req = request();
    try {
      const result = await (op.kind === 'submission' ? service.submit : service.mutate)(op.body,{signal:req.signal});
      await accepted(op,result,version);
    } catch (error) {
      if (!current(version)) return false;
      if ([401,403,404].includes(error.status)) {await loseAccess(error);return false;}
      op.error = state.error = explain(error);
      if (uncertain(error)) {op.status = 'unknown';await recover(op,version);}
      else if (error.status === 429 && op.kind === 'submission') {op.status = 'retryable';await stored('saveOperation',op);}
      else if (error.code === 'idempotency_conflict') {op.status = 'conflict';await stored('saveOperation',op);}
      else {
        state.operations = state.operations.filter(value => value !== op);
        await stored('removeOperation',queueOperationKey(op));
      }
    } finally {
      req.done();if (current(version)) {state.writing = false;publish();await refresh();}
    }
    return current(version);
  }
  return {
    getState:() => state,
    async mount(capability) {if (mounted || disposed) return;mounted = true;authority(capability);await load();},
    async updateAuthority(capability) {
      if (disposed) return;const before = state.supported,wasRevoked = state.revoked,version = ++authorityVersion;
      if (wasRevoked && capability?.supported === true && capability.available === true) {
        if (typeof journal.reauthorize === 'function') await journal.reauthorize();
        if (disposed || suspended || version !== authorityVersion) return;
        state.revoked = false;state.error = '';
      }
      authority(capability);publish();if ((!before || wasRevoked) && state.supported && mounted) refresh();
    },
    async setDraft(text) {if (disposed || suspended || state.revoked) return;state.draft = String(text);await stored('setDraft',state.draft);publish();},
    async enqueue(text) {
      if (!canWrite() || state.snapshot.capabilities.enqueue !== true || state.operations.length) return false;
      if (!validPromptText(text)) {state.error = '消息不能为空，且不得超过 2000 个字符。';publish();return false;}
      if (!isOnline()) {await this.setDraft(text);state.error = '当前离线，草稿已保留。联网后请确认入队。';publish();return false;}
      return write({kind:'submission',body:freeze({client_token:newToken(),text:text.trim()})});
    },
    async mutate(action) {
      if (!(action.type === 'cancel' ? canCancel() : canWrite()) || state.operations.length) return false;
      const item = [...state.snapshot.items,state.snapshot.active].filter(Boolean).find(row => row.item_id === action.item_id);
      if (action.type === 'acknowledge_failure' ? !(state.snapshot.barrier?.code === 'review_required' &&
          state.snapshot.barrier.command_id === action.command_id && state.snapshot.capabilities.acknowledge_failure) : !item?.allowed_actions.includes(action.type)) return false;
      if (action.type === 'edit' && !validPromptText(action.text)) {state.error = '消息不能为空，且不得超过 2000 个字符。';publish();return false;}
      if (!isOnline()) {state.error = '当前离线，请联网后核对最新队列再操作。';publish();return false;}
      return write({kind:'mutation',body:freeze({request_id:newToken(),expected_revision:state.snapshot.revision,action:clone(action)})});
    },
    async lookup(key) {const op = state.operations.find(row => queueOperationKey(row) === key);if (!op || suspended || disposed || readPaused()) return;await recover(op,generation);await refresh();},
    async retry(key) {const op = state.operations.find(row => queueOperationKey(row) === key);
      if (!op || !['not_found','retryable'].includes(op.status) ||
          !(op.kind === 'mutation' && op.body.action.type === 'cancel' ? canCancel() : canWrite())) return;
      await write(op);},
    async loadHistory() {
      if (disposed || suspended || !state.supported || state.revoked || !service.history || state.historyLoading || readPaused()) return;
      const version = generation,req = request();state.historyLoading = true;publish();
      try {const page = await service.history({before:state.historyCursor,signal:req.signal});if (!current(version)) return;
        if (page.session_id !== sessionId) throw new Error('历史不属于当前会话');
        state.history = [...new Map([...state.history,...page.items].map(row => [row.item_id,row])).values()].slice(0,100);state.historyCursor = page.next_cursor;
        state.hasMoreHistory = page.next_cursor !== null && state.history.length < 100;state.historyLoaded = true;
      } catch (error) {if (current(version)) {if ([401,403,404].includes(error.status)) await loseAccess(error);else {state.error = explain(error,{setRetry:false});noteReadRetry(error);schedule();}}}
      finally {req.done();if (current(version)) {state.historyLoading = false;publish();}}
    },
    refresh,
    async clearSensitive() {await loseAccess();},
    suspend() {if (disposed) return;suspended = true;generation++;authorityVersion++;clearTimeout(timer);aborters.forEach(value => value.abort());aborters.clear();reading = null;state.writing = false;state.historyLoading = false;state.available = false;},
    async resume(capability) {if (disposed) return;suspended = false;generation++;authority(capability);await load();},
    dispose() {if (disposed) return;this.suspend();disposed = true;},
  };
}
