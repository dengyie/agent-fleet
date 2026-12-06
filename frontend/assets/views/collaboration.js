import {el, button} from './agent-chat/dom.js';
import {createCollaborationService} from './collaboration/service.js';
import {createCollaborationController} from './collaboration/controller.js';
import {collaborationJournalKey, createCollaborationJournal} from './collaboration/journal.js';
import {active, isSafeId, REASONS, status, timelineStatus} from './collaboration/model.js';
import {mountEngineHealthExplanation} from './collaboration/engine-health.js';
import '../ui/AgentStepTimeline.js';

const TEMPLATE_NAMES = {'coding-delivery':'编码交付', 'investigation-plan':'调研与方案', 'implementation-test':'实现与测试'};
function label(item) { return (TEMPLATE_NAMES[item.template_id] || item.template_id) + ' · v' + (item.template_revision || item.revision); }
function info(name, value, className = '') { const row = el('div', 'collaboration-info ' + className); row.append(el('dt', null, name), el('dd', null, value === null || value === undefined ? '尚未确认' : String(value))); return row; }
function sectionTitle(title) { return el('h3', 'collaboration-section-title', title); }

export function mountCollaboration(target, {api, account, identitySignal, initialWorkflowId = null, onSelect = () => {}, journal: providedJournal} = {}) {
  const service = createCollaborationService(api);
  let disposed = false, suspended = false, controller = null, latest = null, selectedTemplate = '';
  const root = el('section', 'collaboration-view'); root.setAttribute('aria-label', '协作工作台'); target.replaceChildren(root);
  const header = el('div', 'collaboration-header'), intro = el('div');
  intro.append(el('p', 'collaboration-kicker', 'COLLABORATION WORKBENCH'), el('h2', null, '把协作交给可核对的流程'), el('p', 'meta', '固定模板、版本输入、执行回执与验收。每一步都保留来路。'));
  const refresh = button('刷新协作流程', () => controller?.refresh()); header.append(intro, refresh); root.append(header);
  const notice = el('div', 'collaboration-notice'); notice.setAttribute('role', 'status'); notice.setAttribute('aria-live', 'polite'); root.append(notice);
  const recovery = el('div', 'collaboration-recovery'); root.append(recovery);
  const layout = el('div', 'collaboration-layout'), catalogue = el('section', 'collaboration-catalogue'); catalogue.setAttribute('aria-label', '协作工作流目录');
  const detail = el('section', 'collaboration-detail'); detail.setAttribute('aria-label', '协作工作流详情'); layout.append(catalogue, detail); root.append(layout);
  const healthHost = el('div'); root.append(healthHost);
  const health = mountEngineHealthExplanation(healthHost, {api, identitySignal});
  const createBox = el('section', 'collaboration-create'), select = el('select'); select.setAttribute('aria-label', '协作模板');
  const templateMeta = el('div', 'collaboration-template-meta'), create = button('创建协作流程', () => { const item = latest?.templates.find(value => templateKey(value) === select.value); if (item) controller?.create(item); }, 'button-primary');
  create.hidden = true;
  createBox.append(el('h2', null, '从固定模板开始'), select, templateMeta, create); catalogue.append(createBox);
  const listHeader = el('div', 'collaboration-list-heading'); listHeader.append(el('h2', null, '最近流程')); const count = el('span', 'meta'); listHeader.append(count); catalogue.append(listHeader);
  const list = el('div', 'collaboration-list'); catalogue.append(list); const more = button('加载更多流程', () => controller?.refresh({more:true})); catalogue.append(more);
  select.addEventListener('change', () => { selectedTemplate = select.value; renderTemplate(); });
  function templateKey(item) { return [item.template_id,item.revision,item.workspace_id || ''].join(':'); }
  function reference(parent, ref, workspaceId, prefix = '') {
    const row = el('div', 'collaboration-reference'); row.append(el('strong', null, prefix + ref.ref_key));
    if (ref.kind === 'artifact') {
      const anchor = el('a', null, ref.artifact_id); anchor.href = service.artifactUrl(ref.artifact_id, workspaceId); anchor.download = '';
      row.append(anchor, el('small', null, 'SHA-256 ' + ref.sha256 + ' · ' + ref.size + ' B'));
    } else if (ref.kind === 'code_revision') {
      row.append(el('span', null, '仓库 ' + ref.repository_id), el('small', null, 'base ' + ref.base_commit), el('small', null, 'head ' + ref.head_commit), el('small', null, 'tree ' + ref.tree_id));
      const anchor = el('a', null, '固定源码包 · ' + ref.source_bundle.artifact_id); anchor.href = service.artifactUrl(ref.source_bundle.artifact_id, workspaceId); anchor.download = '';
      row.append(anchor, el('small', null, 'SHA-256 ' + ref.source_bundle.sha256));
    } else row.append(el('span', null, '前序步骤 ' + ref.step_key + ' / ' + ref.output_key));
    parent.append(row);
  }
  function renderTemplate() {
    if (!latest) return;
    create.hidden = latest.capabilities?.enabled !== true || latest.capabilities?.can_create !== true;
    const item = latest.templates.find(value => templateKey(value) === select.value); templateMeta.replaceChildren();
    if (!item) { templateMeta.append(el('p', 'meta', '没有可见模板。')); create.hidden = true; create.disabled = true; return; }
    templateMeta.append(el('p', 'collaboration-template-steps', item.steps.map(step => step.step_key).join(' → ')));
    templateMeta.append(el('p', 'meta', '工作区 ' + (item.workspace_id || '待登记') + ' · 策略 v' + item.policy_revision));
    const readiness = el('p', item.execution_ready ? 'collaboration-ready' : 'collaboration-warning', item.execution_ready ? '执行器与固定版本已就绪' : '暂不可创建：' + status(item.readiness_code)); readiness.dataset.readiness = item.readiness_code || 'ready'; templateMeta.append(readiness);
    const fixed = el('details', 'collaboration-fixed-inputs'); fixed.append(el('summary', null, '查看固定输入与定义摘要'));
    fixed.append(el('small', 'collaboration-digest', item.definition_digest));
    if (!item.input_refs.length) fixed.append(el('p', 'meta', '等待可信注册提供固定输入。'));
    for (const ref of item.input_refs) reference(fixed, ref, item.workspace_id);
    templateMeta.append(fixed);
    create.disabled = latest.busy || !!latest.pending || !item.execution_ready || latest.capabilities?.can_create !== true;
  }
  function action(labelText, callback, key) { const node = button(labelText, callback); node.disabled = !!latest?.busy || !!latest?.pending; if (key) node.dataset.collaborationFocus = key; return node; }
  function renderDetail() {
    const focused = detail.contains(document.activeElement) ? document.activeElement?.dataset.collaborationFocus : null;
    detail.replaceChildren(); const current = latest.current;
    if (!current) { const empty = el('div', 'collaboration-empty'); empty.append(el('h2', null, latest.loading ? '正在核对流程…' : '选择一个流程'), el('p', 'meta', '查看每一步的版本输入、执行结果、校验证据与人工验收。')); detail.append(empty); return; }
    const title = el('div', 'collaboration-detail-heading'); title.append(el('h2', null, label(current)), el('span', 'collaboration-state', status(current.execution_state))); detail.append(title);
    const meta = el('dl', 'collaboration-summary'); meta.append(info('工作流',current.workflow_id), info('工作区',current.workspace_id), info('当前修订','v' + current.revision), info('执行',status(current.execution_state)), info('校验',status(current.validation_state)), info('验收',status(current.acceptance_state))); detail.append(meta);
    if (current.reason_code) detail.append(el('p', 'collaboration-warning', REASONS[current.reason_code] || current.reason_code));
    if (current.execution_state === 'unknown') detail.append(el('p', 'collaboration-warning', '执行结果尚未确认。仅可核对原执行或请求取消，后续步骤保持阻塞。'));
    const actions = el('div', 'collaboration-actions');
    if (latest.capabilities?.can_control) {
      if (active(current.execution_state)) { actions.append(action(current.pause_requested ? '继续流程' : '暂停流程', () => controller.control(current.pause_requested ? 'resume' : 'pause'), 'pause'), action('取消流程', () => controller.control('cancel'), 'cancel')); }
      else if (current.execution_state === 'unknown') actions.append(action('取消流程', () => controller.control('cancel'), 'cancel'));
    }
    if (latest.capabilities?.can_accept && current.delivery_state === 'awaiting_acceptance') actions.append(action('接受交付', () => controller.accept('accepted'), 'accept'), action('退回返工', () => controller.accept('rejected'), 'reject'));
    detail.append(actions);
    const timeline = document.createElement('agent-step-timeline'); timeline.setAttribute('aria-label','流程步骤概览'); timeline.steps = current.steps.map(step => ({status:timelineStatus(step),title:step.step_key + ' · ' + status(step.execution_state),description:(step.node_label || '节点标签未确认') + ' · 第 ' + step.generation + ' 代'})); detail.append(timeline);
    for (const step of current.steps) {
      const card = el('article', 'collaboration-step'); card.dataset.step = step.step_key; const heading = el('div', 'collaboration-step-heading'); heading.append(el('h3', null, step.step_key), el('span', 'collaboration-state', status(step.execution_state))); card.append(heading);
      const facts = el('dl', 'collaboration-step-facts'); facts.append(info('版本','第 ' + step.generation + ' 代'),info('类型',step.kind),info('节点',step.node_label),info('目标引用',step.target_ref),info('执行器',step.executor_ref ? step.executor_ref.id + '@' + step.executor_ref.revision : null),info('来源会话引用',step.source_session_ref)); card.append(facts);
      if (step.reason_code) card.append(el('p', 'collaboration-warning', REASONS[step.reason_code] || step.reason_code));
      const controls = el('div', 'collaboration-actions');
      controls.append(button('查看选机依据', () => health.open(step.step_key)));
      if (latest.capabilities?.can_control) {
        if (step.execution_state === 'unknown') controls.append(action('核对执行', () => controller.step(step.step_key,'reconcile'), step.step_key + ':reconcile'));
        else if (step.execution_state === 'failed') controls.append(action('重试步骤', () => controller.step(step.step_key,'retry'),step.step_key + ':retry'));
        if (['succeeded','failed'].includes(step.execution_state) && !['unknown','cancelling','cancelled'].includes(current.execution_state)) controls.append(action('使此步及后继失效', () => controller.step(step.step_key,'invalidate'),step.step_key + ':invalidate'));
      }
      card.append(controls,sectionTitle('固定输入'));
      card.append(el('p','meta',step.inputs_resolved ? '已解析为以下不可变输入版本。' : '输入尚未完成可信解析，声明的来源不会被视为已消费。'));
      const inputs = el('div','collaboration-refs'); for(const ref of step.input_refs) reference(inputs,ref,current.workspace_id); if(!step.input_refs.length) for(const ref of step.input_sources) reference(inputs,ref,current.workspace_id,'声明 · '); if(!inputs.childNodes.length) inputs.append(el('p','meta','尚无已解析输入。')); card.append(inputs,sectionTitle('产物'));
      if (!step.outputs.length) card.append(el('p','meta','尚无已保存产物。'));
      for(const output of step.outputs) reference(card,{...output,ref_key:output.output_key,kind:'artifact'},current.workspace_id);
      card.append(sectionTitle('校验证据'));
      if(!step.evidence.length) card.append(el('p','meta','尚无校验证据。'));
      for(const evidence of step.evidence) { const item = el('div','collaboration-evidence'); item.append(el('strong',null,evidence.validator_ref + ' · ' + status(evidence.result)),el('small',null,'证据来源 ' + evidence.source + ' · 输入摘要 ' + evidence.subject_digest)); reference(item,{...evidence.report,ref_key:evidence.evidence_key,kind:'artifact'},current.workspace_id); card.append(item); }
      detail.append(card);
    }
    const audit = el('details','collaboration-audit'); audit.append(el('summary',null,'定义、交付摘要与最近事件'),el('p','collaboration-digest','定义 SHA-256 ' + current.definition_digest),el('p','collaboration-digest','交付 SHA-256 ' + current.delivery_digest)); for(const event of latest.events.slice(-20)) audit.append(el('p','meta',event.sequence + ' · ' + event.kind + ' · ' + event.created_at)); detail.append(audit);
    if(focused) detail.querySelector('[data-collaboration-focus="' + CSS.escape(focused) + '"]')?.focus({preventScroll:true});
  }
  function render(state) {
    if(disposed || suspended || identitySignal?.aborted) return; latest = state;
    health.updateWorkflow(state.current);
    refresh.disabled = state.busy; notice.replaceChildren(); if(state.error) notice.append(el('p','collaboration-warning',state.error)); if(state.notice) notice.append(el('p','meta',state.notice));
    recovery.replaceChildren();
    if(state.pending && state.capabilities?.enabled) { const title = state.recovery === 'not_found' ? '暂未找到原操作回执' : state.recovery === 'rejected' ? '原操作已被明确拒绝' : '正在只读核对原操作'; recovery.append(el('strong',null,title),el('p','meta','原 token 与请求版本已保留，刷新和恢复不会重新提交。'));
      const retryPermission = state.pending.kind === 'create' ? state.capabilities.can_create : state.pending.kind === 'acceptance' ? state.capabilities.can_accept : state.capabilities.can_control;
      if(state.recovery === 'not_found' && retryPermission === true) {const retry=button('使用原标识重试此操作',()=>controller.retry());retry.disabled=state.busy;recovery.append(retry);}
      const lookup=button('只读查证原操作',()=>controller.lookup());lookup.disabled=state.busy;recovery.append(lookup);
      if(state.recovery === 'rejected') {const dismiss=button('保留输入并结束失败操作',()=>controller.dismissRejected());dismiss.disabled=state.busy;recovery.append(dismiss);}
    }
    recovery.hidden = !state.pending || !state.capabilities?.enabled;
    const signature = JSON.stringify(state.templates); if(select.dataset.signature !== signature) { select.dataset.signature = signature; select.replaceChildren(...state.templates.map(item => {const option = el('option',null,label(item) + ' · ' + (item.workspace_id || '未登记')); option.value = templateKey(item); return option;})); if(selectedTemplate && [...select.options].some(item=>item.value===selectedTemplate)) select.value=selectedTemplate; else selectedTemplate=select.value; }
    renderTemplate();
    count.textContent = String(state.workflows.length); list.replaceChildren(...(state.workflows.length ? state.workflows.map(item=>{const row=button('',()=>controller.select(item.workflow_id));row.className='collaboration-row';row.setAttribute('aria-pressed',String(item.workflow_id===state.selected));const copy=el('div');copy.append(el('strong',null,label(item)),el('small',null,item.workflow_id));row.append(copy,el('span',null,status(item.execution_state)));return row;}) : [el('p','meta',state.loading?'正在读取目录…':'暂无固定协作流程')])); more.hidden=!state.cursor;more.disabled=state.busy;renderDetail();
  }
  async function start() { const journal = providedJournal || createCollaborationJournal({key:await collaborationJournalKey({accountId:account?.id,apiOrigin:window.FleetConfig?.apiBaseUrl || '/api'})}); if(disposed||identitySignal?.aborted){journal.revoke?.();return;} controller=createCollaborationController({service,journal,initialWorkflowId,onChange:render,onSelect}); render(controller.getState());await controller.mount(); }
  const abort=()=>{controller?.revoke();latest=null;root.replaceChildren(el('p','meta','身份已更新，协作内容已清除。'));};identitySignal?.addEventListener('abort',abort,{once:true});start().catch(error=>{if(!disposed)notice.textContent=error.message;});
  const teardown=()=>{disposed=true;controller?.dispose();health.dispose();identitySignal?.removeEventListener('abort',abort);};teardown.suspend=()=>{suspended=true;controller?.suspend();health.suspend();};teardown.resume=()=>{suspended=false;health.resume();controller?.resume();};teardown.updateRoute=route=>{if(isSafeId(route.id)&&route.id!==latest?.selected)controller?.select(route.id);};return teardown;
}
