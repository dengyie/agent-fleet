import {active, isSafeId} from './model.js';
import {collaborationCreateBody} from '../../api/collaboration-contracts.js';

const clone = value => value === null ? null : structuredClone(value);
const token = () => crypto.randomUUID();
function pendingOperation(value) {
  if (!value || typeof value !== 'object' || !['create', 'control', 'step', 'acceptance'].includes(value.kind) ||
      !value.body || typeof value.body !== 'object' || !/^[A-Za-z0-9_-]{1,128}$/.test(value.body.client_token) ||
      value.kind !== 'create' && !isSafeId(value.workflow_id)) return null;
  if (Object.keys(value).some(key => !['kind', 'body', 'workflow_id', 'step_key', 'action'].includes(key))) return null;
  if (value.kind === 'control' && !['pause', 'resume', 'cancel'].includes(value.action) ||
      value.kind === 'step' && (!isSafeId(value.step_key) || !['retry', 'reconcile', 'invalidate'].includes(value.action))) return null;
  try {
    if (value.kind === 'create') collaborationCreateBody(value.body);
    else {
      const expected = value.kind === 'acceptance' ? ['decision','delivery_digest','expected_revision','client_token'] : value.kind === 'step' ? value.action === 'reconcile' ? ['expected_revision','client_token','mode'] : value.action === 'invalidate' ? ['expected_revision','client_token','expected_generation','reason'] : ['expected_revision','client_token','expected_generation'] : ['expected_revision','client_token'];
      if (Object.keys(value.body).length !== expected.length || Object.keys(value.body).some(key=>!expected.includes(key)) || !Number.isSafeInteger(value.body.expected_revision) || value.body.expected_revision < 1 ||
          value.kind === 'acceptance' && (!['accepted','rejected'].includes(value.body.decision) || !/^[a-f0-9]{64}$/.test(value.body.delivery_digest)) || value.kind === 'step' && (value.action === 'reconcile' ? value.body.mode !== 'inspect' : !Number.isSafeInteger(value.body.expected_generation) || value.body.expected_generation < 1) || value.action === 'invalidate' && value.body.reason !== 'operator_requested_rework') return null;
    }
  } catch (_) {return null;}
  return clone(value);
}
export function createCollaborationController({service, journal, initialWorkflowId = null, onChange = () => {}, onSelect = () => {}, interval = 5000} = {}) {
  let disposed = false, revoked = false, suspended = false, epoch = 0, reading = false, timer = null, activeRead = null;
  const state = {capabilities:null,templates:[],workflows:[],cursor:null,current:null,events:[],selected:isSafeId(initialWorkflowId) ? initialWorkflowId : null,
    busy:false,pending:null,recovery:null,error:'',notice:'',loading:true};
  const valid = stamp => !disposed && !revoked && epoch === stamp;
  function publish() { if (!disposed && !suspended) onChange(clone(state)); }
  function message(error) { return error?.detail || error?.message || error?.code || '暂时无法读取协作流程'; }
  function clearTimer() { if (timer !== null) clearTimeout(timer); timer = null; }
  function schedule(delay = interval) { clearTimer(); if (disposed || revoked || suspended || globalThis.document?.hidden) return; timer = setTimeout(() => { timer = null; refresh(); }, delay); }
  function revoke() {
    if (revoked) return; revoked = true; epoch++; clearTimer(); activeRead?.abort(); journal.revoke?.();
    Object.assign(state, {capabilities:null,templates:[],workflows:[],cursor:null,current:null,events:[],selected:null,pending:null,recovery:null,busy:false,loading:false,error:'当前账号已无法访问协作流程。'});
    publish();
  }
  function handleError(error) {
    if ([401,403].includes(error?.status)) { revoke(); return; }
    state.error = message(error);
  }
  async function detail(stamp, signal) {
    if (!state.selected) { state.current = null; state.events = []; return; }
    const id = state.selected; const response = await service.detail(id, {signal});
    if (!valid(stamp) || id !== state.selected) return;
    state.current = response.workflow;
    const events = await service.events(id, 0, 100, {signal});
    if (!valid(stamp) || id !== state.selected) return;
    state.events = events.events;
  }
  async function refresh({more = false} = {}) {
    if (disposed || revoked || suspended || reading || state.busy) return;
    reading = true; const stamp = epoch; activeRead?.abort(); activeRead = new AbortController(); const signal = activeRead.signal;
    try {
      const caps = await service.getCapabilities({signal}); if (!valid(stamp)) return;
      state.capabilities = caps.capabilities;
      if (!caps.capabilities.enabled) { Object.assign(state,{templates:[],workflows:[],cursor:null,current:null,events:[],loading:false,error:'',notice:'协作工作台尚未启用。'}); return; }
      const [templates, page] = await Promise.all([service.getTemplates(null, {signal}), service.list(50, more ? state.cursor : null, null, {signal})]);
      if (!valid(stamp)) return;
      state.templates = templates.templates; state.workflows = more ? [...state.workflows, ...page.workflows].slice(0,200) : page.workflows; state.cursor = page.next_cursor;
      if (!state.selected && state.workflows.length) { state.selected = state.workflows[0].workflow_id; onSelect(state.selected); }
      await detail(stamp, signal); if (!valid(stamp)) return; state.error = '';
    } catch (error) { if (valid(stamp) && !signal.aborted) handleError(error); }
    finally { reading = false; if (valid(stamp)) { state.loading = false; publish(); schedule(); } }
  }
  async function select(workflowId) {
    if (!isSafeId(workflowId) || disposed || revoked || suspended || state.busy) return;
    state.selected = workflowId; state.current = null; state.events = []; epoch++; activeRead?.abort(); reading = false; publish(); onSelect(workflowId); await refresh();
  }
  function allowed(operation) {
    if (!state.capabilities?.enabled) return false;
    if (operation.kind === 'create') return state.capabilities.can_create === true && state.templates.some(item => item.execution_ready && item.template_id === operation.body.template_id && item.revision === operation.body.revision && item.workspace_id === operation.body.workspace_id);
    return operation.kind === 'acceptance' ? state.capabilities.can_accept === true : state.capabilities.can_control === true;
  }
  async function lookup() {
    if (!state.pending || disposed || revoked || suspended || !state.capabilities?.enabled) return;
    const operation = clone(state.pending), stamp = epoch; state.recovery = 'checking'; state.error = ''; publish();
    try {
      const result = await service.lookup(operation.body.client_token);
      if (!valid(stamp) || state.pending?.body.client_token !== operation.body.client_token) return;
      // A receipt proves only that this operation was recorded. Re-read authority.
      if (result?.ok === true && result.operation === null) { state.recovery = 'not_found'; state.notice = '暂未找到原操作回执；原提交结果仍待确认。'; publish(); return; }
      if (!result || result.ok !== true || result.operation?.operation_type !== operation.kind || result.operation?.client_token !== operation.body.client_token || !isSafeId(result.operation?.workflow_id) || operation.kind !== 'create' && result.operation.workflow_id !== operation.workflow_id) throw new Error('协作回执响应无效');
      state.selected = result.operation.workflow_id; await journal.clear(); if (!valid(stamp)) return;
      state.pending = null; state.recovery = null; state.notice = '已找到原操作回执，正在读取当前 Workflow 状态。'; onSelect(state.selected);
    } catch (error) {
      if (!valid(stamp)) return;
      if (error?.status === 404) { state.recovery = 'not_found'; state.notice = '暂未找到原操作回执；原提交结果仍待确认。'; }
      else { state.recovery = 'unavailable'; handleError(error); }
    }
    if (valid(stamp)) publish();
  }
  async function dispatch(operation, retry = false) {
    if (disposed || revoked || suspended || state.busy || !allowed(operation) || state.pending && !retry) return;
    if (retry && (!state.pending || state.recovery !== 'not_found' || JSON.stringify(state.pending) !== JSON.stringify(operation))) return;
    const stamp = epoch; let saved = false; state.busy = true; state.error = ''; state.notice = '正在记录原操作…'; state.pending=clone(operation); publish();
    try {
      if (!await journal.save(operation)) throw new Error('无法保存恢复记录，本次操作尚未发送。');
      saved = true;
      if (!valid(stamp)) return;
      state.pending = clone(operation); state.recovery = 'unknown'; publish();
      let response;
      if (operation.kind === 'create') response = await service.create(operation.body);
      else if (operation.kind === 'acceptance') response = await service.acceptance(operation.workflow_id, operation.body);
      else if (operation.kind === 'step') response = await service.stepControl(operation.workflow_id, operation.step_key, operation.action, operation.body);
      else response = await service.control(operation.workflow_id, operation.action, operation.body.expected_revision, operation.body.client_token);
      if (!valid(stamp)) return;
      if (operation.kind === 'create') { state.selected = response.workflow.workflow_id; onSelect(state.selected); }
      await journal.clear(); if (!valid(stamp)) return;
      state.pending = null; state.recovery = null; state.notice = '操作已记录，状态以原 Workflow 回执为准。';
    } catch (error) {
      if (!valid(stamp)) return;
      if (!saved) { state.pending=retry?clone(operation):null; state.recovery=retry?'not_found':null; state.error=message(error); state.notice='恢复记录未保存，本次操作尚未发送。'; }
      else if ([401,403].includes(error?.status)) revoke();
      else if (error?.status >= 400 && error.status < 500 && error.status !== 408) { state.recovery = 'rejected'; state.error = message(error); state.notice = '本次操作已被明确拒绝，请保留并核对原请求。'; }
      else if (state.pending) await lookup();
      else state.error = message(error);
    } finally {
      if (valid(stamp)) { state.busy = false; publish(); if (saved && !state.pending) await refresh(); }
    }
  }
  return {
    getState: () => clone(state), refresh, select, revoke,
    async mount() {
      const stamp = epoch;
      try { state.pending = pendingOperation(await journal.read()); } catch (error) { state.error = message(error); }
      if (!valid(stamp)) return;
      await refresh(); if (!valid(stamp)) return;
      if (state.pending) { await lookup(); if (!state.pending) await refresh(); }
    },
    create(template) {
      if (!template?.execution_ready || !template.workspace_id) return Promise.resolve();
      return dispatch({kind:'create',body:{template_id:template.template_id,revision:template.revision,workspace_id:template.workspace_id,input_refs:clone(template.input_refs),client_token:token(),expected_policy_revision:template.policy_revision}});
    },
    control(action) {
      const current = state.current; if (!current || !['pause','resume','cancel'].includes(action) || !active(current.execution_state) && !(action === 'cancel' && current.execution_state === 'unknown')) return Promise.resolve();
      return dispatch({kind:'control',workflow_id:current.workflow_id,action,body:{expected_revision:current.revision,client_token:token()}});
    },
    step(stepKey, action) {
      const current = state.current, step = current?.steps.find(item => item.step_key === stepKey); if (!step) return Promise.resolve();
      if (action === 'reconcile' && step.execution_state !== 'unknown' || action === 'retry' && step.execution_state !== 'failed' || action === 'invalidate' && !['succeeded','failed'].includes(step.execution_state) || !['reconcile','retry','invalidate'].includes(action)) return Promise.resolve();
      const body = {expected_revision:current.revision,client_token:token()};
      if (action === 'reconcile') body.mode = 'inspect'; else body.expected_generation = step.generation;
      if (action === 'invalidate') body.reason = 'operator_requested_rework';
      return dispatch({kind:'step',workflow_id:current.workflow_id,step_key:stepKey,action,body});
    },
    accept(decision) {
      const current = state.current; if (!current || current.delivery_state !== 'awaiting_acceptance' || !['accepted','rejected'].includes(decision)) return Promise.resolve();
      return dispatch({kind:'acceptance',workflow_id:current.workflow_id,body:{decision,delivery_digest:current.delivery_digest,expected_revision:current.revision,client_token:token()}});
    },
    async lookup() { if (state.busy) return; await lookup(); if (!state.pending) await refresh(); },
    retry() { return state.pending ? dispatch(clone(state.pending), true) : Promise.resolve(); },
    async dismissRejected() { if (state.recovery !== 'rejected') return; await journal.clear(); state.pending = null; state.recovery = null; publish(); await refresh(); },
    suspend() { suspended = true; epoch++; reading = false; state.busy = false; activeRead?.abort(); clearTimer(); },
    resume() { if (!suspended || revoked || disposed) return; suspended = false; if(state.pending) lookup().then(()=>refresh()); else refresh(); },
    dispose() { disposed = true; epoch++; activeRead?.abort(); clearTimer(); },
  };
}
