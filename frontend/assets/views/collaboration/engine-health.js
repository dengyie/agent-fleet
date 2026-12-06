import {engineHealthQuery, parseEngineHealthExplanation} from '../../api/engine-health-contracts.js';
import {el, button} from '../agent-chat/dom.js';
import '../../ui/StatusIndicator.js';

export const ENGINE_HEALTH_REASONS = Object.freeze({
  owner_forbidden: '当前账号没有此候选的访问权限', node_disabled: '节点已停用',
  workspace_forbidden: '节点未获工作区授权', template_forbidden: '模板不允许此节点',
  offer_missing: '尚无能力报告', platform_mismatch: '平台不匹配', software_mismatch: '软件条件不匹配',
  capability_unavailable: '所需能力不可用', revision_mismatch: '注册版本不匹配',
  input_unreachable: '固定输入不可达', residency_forbidden: '数据驻留策略不允许',
  offer_stale: '能力报告已过期', node_unhealthy: '节点健康状况不满足要求',
  policy_forbidden: '执行策略不允许', capacity_exhausted: '节点执行槽已用尽',
  resource_evidence_missing: '尚无可信资源证据', memory_insufficient: '内存不足', disk_insufficient: '磁盘空间不足',
  engine_family_mismatch: '引擎类型不匹配', engine_manual_target_mismatch: '与固定目标不一致',
  engine_account_not_ready: '原账号授权尚未就绪', engine_health_missing: '尚无引擎健康报告',
  engine_account_mismatch: '报告账号与固定账号不一致', engine_health_boot_mismatch: '报告来自旧节点启动',
  engine_health_stale: '引擎健康报告已过期', engine_auth_expired: '引擎登录已过期',
  engine_auth_unavailable: '引擎登录状态尚未确认', engine_unhealthy: '引擎健康状况未知或不满足要求',
  engine_quota_blocked: '额度不可用', engine_quota_unknown: '额度未知，无法自动选择',
  engine_capacity_exhausted: '引擎执行槽已用尽',
});
const QUOTA = Object.freeze({ok: '额度可用', warning: '额度接近上限', unknown: '额度未知'});
const clone = value => structuredClone(value);

export function createEngineHealthController({read, onChange = () => {}} = {}) {
  let workflow = null, signature = '', epoch = 0, inflight = null, disposed = false, suspended = false;
  let state = {status: 'closed', step_key: null, explanation: null};
  const publish = () => onChange(clone(state));
  function close() {
    epoch++; inflight?.abort(); inflight = null;
    state = {status: 'closed', step_key: null, explanation: null}; publish();
  }
  function updateWorkflow(value) {
    let next = null;
    try {
      if (value) {
        engineHealthQuery({workspace_id: value.workspace_id, definition_digest: value.definition_digest,
          step_key: value.steps?.[0]?.step_key});
        if (!Number.isSafeInteger(value.revision) || value.revision < 1 || !Array.isArray(value.steps) ||
            !value.steps.length || value.steps.length > 32 || typeof value.workflow_id !== 'string') throw new Error();
        const steps = value.steps.map(step => {
          engineHealthQuery({workspace_id: value.workspace_id, definition_digest: value.definition_digest, step_key: step.step_key});
          if (!Number.isSafeInteger(step.generation) || step.generation < 1) throw new Error();
          return {step_key: step.step_key, generation: step.generation};
        });
        next = {workflow_id: value.workflow_id, revision: value.revision, workspace_id: value.workspace_id,
          definition_digest: value.definition_digest, steps};
      }
    } catch (_) { next = null; }
    const nextSignature = JSON.stringify(next);
    if (signature !== nextSignature) { signature = nextSignature; close(); }
    workflow = next;
  }
  async function open(stepKey) {
    if (disposed || suspended || !workflow || !workflow.steps.some(step => step.step_key === stepKey) || typeof read !== 'function') return;
    close(); const stamp = epoch; inflight = new AbortController();
    const signal = inflight.signal;
    state = {status: 'loading', step_key: stepKey, explanation: null}; publish();
    try {
      const value = await read(engineHealthQuery({workspace_id: workflow.workspace_id,
        definition_digest: workflow.definition_digest, step_key: stepKey}), {signal});
      if (disposed || suspended || epoch !== stamp || signal.aborted) return;
      const explanation = parseEngineHealthExplanation({ok: true, explanation: value});
      state = {status: 'ready', step_key: stepKey, explanation};
    } catch (error) {
      if (disposed || suspended || epoch !== stamp || signal.aborted) return;
      state = {status: [401, 403].includes(error?.status) ? 'forbidden' : error?.status === 404 ? 'disabled' : 'unavailable',
        step_key: stepKey, explanation: null};
    } finally {
      if (!disposed && !suspended && epoch === stamp && !signal.aborted) { inflight = null; publish(); }
    }
  }
  return {
    getState: () => clone(state), open, close, updateWorkflow,
    suspend() { suspended = true; close(); },
    resume() { suspended = false; },
    dispose() { disposed = true; workflow = null; signature = ''; close(); },
  };
}

export function mountEngineHealthExplanation(host, {api, identitySignal} = {}) {
  const root = el('section', 'engine-health-panel');
  root.setAttribute('aria-label', '步骤选机依据'); root.hidden = true; host.append(root);
  const controller = createEngineHealthController({read: (query, options) => api.getEngineHealthExplanation(query, options), onChange: render});
  function indicator(status, label) {
    const node = el('status-indicator'); node.setAttribute('status', status); node.setAttribute('label', label); return node;
  }
  function render(state) {
    root.replaceChildren(); root.hidden = state.status === 'closed';
    if (root.hidden) return;
    const heading = el('div', 'engine-health-heading');
    heading.append(el('h3', null, '选机依据 · ' + state.step_key), button('关闭选机依据', () => controller.close()));
    root.append(heading, el('p', 'meta', '这是当前注册条件下的只读快照。实际执行会重新核对权限、账号和容量。'));
    if (state.status === 'loading') { root.append(indicator('connecting', '正在核对')); return; }
    if (state.status !== 'ready') {
      const message = state.status === 'forbidden' ? '当前账号无法读取此步骤的选机依据。' :
        state.status === 'disabled' ? '选机解释尚未启用，或此步骤没有可信注册。' : '暂时无法核对选机依据，请稍后重新打开。';
      root.append(indicator('offline', '尚未确认'), el('p', 'engine-health-notice', message)); return;
    }
    const {selected, proposals, exclusions} = state.explanation;
    root.append(indicator(selected ? 'online' : 'offline', selected ? '存在符合条件的候选' : '暂无可自动选择的候选'));
    root.append(el('p', 'meta', proposals.length + ' 个可用候选 · ' + exclusions.length + ' 个排除项'));
    if (!proposals.length && !exclusions.length) {
      const empty = el('empty-state', 'engine-health-empty'); empty.setAttribute('icon', 'layers');
      empty.setAttribute('title', '暂无候选事实'); empty.setAttribute('description', '原注册与健康报告尚未提供可解释的候选。'); root.append(empty);
    }
    const list = el('div', 'engine-health-candidates'); root.append(list);
    for (const [index, item] of proposals.entries()) {
      const card = el('article', 'engine-health-candidate');
      card.append(el('h4', null, (index === 0 ? '首位候选 · ' : '候选 · ') + item.node_id));
      card.append(el('p', null, '账号引用 ' + item.account_ref + ' · ' + item.family));
      card.append(indicator(item.quota_state === 'unknown' ? 'busy' : 'online', QUOTA[item.quota_state]));
      card.append(el('p', 'meta', '原预留 ' + item.held_slots + ' / ' + item.capacity + ' · 报告修订 ' + item.observation_revision));
      card.append(el('p', 'meta', 'Hub 收到报告：' + new Date(item.received_s * 1000).toISOString()));
      if (item.unknown_quota_acknowledged) card.append(el('p', 'engine-health-notice', '额度未知；此快照保留了原有的明确确认。本页不发起选机。'));
      list.append(card);
    }
    if (exclusions.length) root.append(el('h4', null, '未满足条件的候选'));
    const excluded = el('ul', 'engine-health-exclusions'); root.append(excluded);
    for (const item of exclusions) {
      const row = el('li');
      if (item.node_id !== null) row.append(el('strong', null, item.node_id), el('small', null, item.account_ref ? '账号引用 ' + item.account_ref : '账号尚未核对'));
      row.append(el('span', null, ENGINE_HEALTH_REASONS[item.reason_code])); excluded.append(row);
    }
  }
  const abort = () => controller.dispose();
  identitySignal?.addEventListener('abort', abort, {once: true});
  if (identitySignal?.aborted) abort();
  return {open: step => { if (!identitySignal?.aborted) return controller.open(step); }, updateWorkflow: controller.updateWorkflow,
    suspend: controller.suspend, resume: controller.resume,
    dispose() { identitySignal?.removeEventListener('abort', abort); controller.dispose(); root.remove(); }};
}
