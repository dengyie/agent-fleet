import {el, button} from '../agent-chat/dom.js';
import {createWorkbenchNotificationsController} from './notifications-controller.js';
import '../../ui/StatusIndicator.js';
import '../../ui/EmptyState.js';

const CLASSES = [
  ['native_pending_question', '电脑会话等待回答'], ['native_failed', '电脑会话失败'], ['native_unknown', '电脑会话结果待核实'],
  ['platform_failed', '平台执行失败'], ['platform_unknown', '平台结果待核实'], ['platform_waiting_approval', '平台等待批准'],
  ['queue_unknown', '排队结果待核实'], ['workflow_failed', '协作流程失败'], ['workflow_unknown', '协作结果待核实'],
  ['workflow_waiting_acceptance', '协作交付等待验收'],
];
const clock = value => String(Math.floor(value / 60)).padStart(2, '0') + ':' + String(value % 60).padStart(2, '0');
const minute = value => /^\d{2}:\d{2}$/.test(value) ? Number(value.slice(0, 2)) * 60 + Number(value.slice(3)) : NaN;
function checkbox(label, name) {
  const wrapper = el('label', 'workbench-notifications-check'), input = el('input');
  input.type = 'checkbox'; input.name = name; wrapper.append(input, el('span', null, label)); return {wrapper, input};
}
function field(label, input) {
  const wrapper = el('label', 'workbench-notifications-field'); wrapper.append(el('span', null, label), input); return wrapper;
}

export function mountWorkbenchNotifications(host, options = {}) {
  let disposed = false, suspended = false, dirty = false, draft = null, seededRevision = null, latest = null;
  const root = el('section', 'workbench-notifications'); root.setAttribute('aria-label', '浏览器通知设置');
  const heading = el('div', 'workbench-notifications-heading'), title = el('div');
  title.append(el('p', 'workbench-notifications-eyebrow', '浏览器通知'), el('h2', null, '让需要处理的工作及时可见'));
  const status = el('status-indicator'); status.setAttribute('label', '正在读取'); status.setAttribute('status', 'connecting');
  heading.append(title, status);
  const intro = el('p', 'workbench-notifications-copy', '浏览器权限、当前账号的设备绑定和服务端偏好分别管理。所有启用操作均由你点击发起。');
  const message = el('p', 'workbench-notifications-message'); message.setAttribute('role', 'status'); message.setAttribute('aria-live', 'polite');
  const unavailable = el('empty-state', 'workbench-notifications-empty'); unavailable.setAttribute('icon', 'sliders');
  unavailable.setAttribute('title', '通知设置暂不可用'); unavailable.hidden = true;
  const content = el('div', 'workbench-notifications-content');
  const cards = el('div', 'workbench-notifications-cards');
  const browserCard = el('section', 'workbench-notifications-card'), browserTitle = el('h3', null, '1. 浏览器就绪');
  const browserStatus = el('p', 'workbench-notifications-copy'), browserHint = el('p', 'workbench-notifications-hint', '先授权并注册服务工作线程，再单独点击订阅。权限被拒绝时，请在浏览器站点设置中修改。');
  const prepare = button('授权并注册浏览器通知', () => controller.prepareBrowser());
  browserCard.append(browserTitle, browserStatus, browserHint, prepare);
  const bindingCard = el('section', 'workbench-notifications-card');
  const bindingStatus = el('p', 'workbench-notifications-copy');
  const bindingHint = el('p', 'workbench-notifications-hint', '同一站点的浏览器订阅在账号间共享。若已绑定其他账号，请先登录原账号解除绑定；当前账号不会替其他账号操作。');
  const bindingActions = el('div', 'workbench-notifications-actions');
  const bind = button('订阅并绑定当前账号', () => controller.subscribeAndBind());
  const revoke = button('解除当前账号绑定', () => controller.revoke());
  bindingActions.append(bind, revoke); bindingCard.append(el('h3', null, '2. 当前账号绑定'), bindingStatus, bindingHint, bindingActions);
  cards.append(browserCard, bindingCard);
  const pending = el('section', 'workbench-notifications-pending'); pending.hidden = true;
  const pendingTitle = el('h3'), pendingCopy = el('p', 'workbench-notifications-copy', '原操作标识已持久保留。未核实前暂停新的绑定、解除和偏好保存；刷新和重载只会查证原回执，不会重新提交。');
  const lookup = button('只读查证原操作', () => controller.recover()); pending.append(pendingTitle, pendingCopy, lookup);
  const form = el('form', 'workbench-notifications-preferences');
  const formHeader = el('div', 'workbench-notifications-preferences-heading'), formTitle = el('div');
  formTitle.append(el('h3', null, '3. 通知偏好'), el('p', 'workbench-notifications-hint', '偏好保存在当前账号，绑定成功不会自动启用通知。'));
  const revision = el('span', 'workbench-notifications-hint'); formHeader.append(formTitle, revision);
  const enabled = checkbox('启用服务端通知', 'enabled'), preview = checkbox('允许服务端生成预览摘要', 'preview');
  const toggles = el('div', 'workbench-notifications-toggles'); toggles.append(enabled.wrapper, preview.wrapper);
  const previewHint = el('p', 'workbench-notifications-hint', '当前服务工作线程始终显示通用系统通知正文。预览开关不会改变本浏览器系统通知的正文。');
  const classes = el('fieldset', 'workbench-notifications-classes'); classes.append(el('legend', null, '需要提醒的工作'));
  const classGrid = el('div', 'workbench-notifications-class-grid'), classInputs = new Map();
  for (const [key, label] of CLASSES) {const check = checkbox(label, key); classInputs.set(key, check.input); classGrid.append(check.wrapper);}
  classes.append(classGrid);
  const quiet = checkbox('启用安静时段', 'quiet_enabled'), quietFields = el('div', 'workbench-notifications-quiet');
  const start = el('input'), end = el('input'), timezone = el('input');
  start.type = 'time'; start.required = true; start.name = 'quiet_start'; end.type = 'time'; end.required = true; end.name = 'quiet_end';
  timezone.type = 'text'; timezone.name = 'timezone'; timezone.required = true; timezone.maxLength = 128; timezone.autocomplete = 'off'; timezone.spellcheck = false;
  quietFields.append(field('开始时间', start), field('结束时间', end), field('IANA 时区', timezone));
  const muted = el('p', 'workbench-notifications-hint'), quietHint = el('p', 'workbench-notifications-hint', '安静时段按所选时区计算，可跨越午夜；开始与结束时间不能相同。');
  const validation = el('p', 'workbench-notifications-validation'); validation.setAttribute('role', 'alert'); validation.hidden = true;
  const formActions = el('div', 'workbench-notifications-actions'), save = el('button', 'button-primary', '保存当前账号偏好'); save.type = 'submit';
  const reset = button('还原已保存偏好', () => {dirty = false; seededRevision = null; if (latest) render(latest);});
  formActions.append(save, reset); form.append(formHeader, toggles, previewHint, classes, quiet.wrapper, quietFields, quietHint, muted, validation, formActions);
  form.addEventListener('input', () => {dirty = true; validation.hidden = true;});
  form.addEventListener('submit', event => {
    event.preventDefault(); if (!draft) return;
    const value = {...draft, enabled: enabled.input.checked, preview: preview.input.checked,
      notice_classes: [...classInputs].filter(([, input]) => input.checked).map(([key]) => key), quiet_enabled: quiet.input.checked,
      quiet_start_minute: minute(start.value), quiet_end_minute: minute(end.value), timezone: timezone.value.trim()};
    try {
      new Intl.DateTimeFormat('en', {timeZone: value.timezone});
      if (!Number.isInteger(value.quiet_start_minute) || !Number.isInteger(value.quiet_end_minute) || value.quiet_enabled && value.quiet_start_minute === value.quiet_end_minute) throw Error();
    } catch (_) {validation.textContent = '请填写有效的时间与 IANA 时区；安静时段开始和结束不能相同。'; validation.hidden = false; return;}
    controller.save(value, {expectedRevision: seededRevision}).then(() => {
      const state = controller.getState();
      if (!disposed && !state.pending && !state.error && state.notice) {dirty = false; seededRevision = null; render(state);}
    });
  });
  const footer = el('div', 'workbench-notifications-footer'), refresh = button('刷新通知状态', () => controller.refresh());
  footer.append(el('p', 'workbench-notifications-hint', '系统通知仅引导你登录同一站点的收件箱，不会批准、重试或接受原工作。真实推送送达取决于浏览器、系统权限与服务端配置。'), refresh);
  content.append(cards, pending, form); root.append(heading, intro, message, unavailable, content, footer); host.replaceChildren(root);
  function seed(preferences) {
    const {owner_id, revision: savedRevision, ...body} = preferences; draft = body;
    enabled.input.checked = body.enabled; preview.input.checked = body.preview; quiet.input.checked = body.quiet_enabled;
    for (const [key, input] of classInputs) input.checked = body.notice_classes.includes(key);
    start.value = clock(body.quiet_start_minute); end.value = clock(body.quiet_end_minute); timezone.value = body.timezone;
    seededRevision = savedRevision;
  }
  function render(state) {
    if (disposed || suspended && !state.revoked) return;
    latest = state; root.dataset.state = state.revoked ? 'revoked' : state.pending ? 'pending' : state.loaded ? 'ready' : 'loading';
    status.setAttribute('status', state.revoked || state.error ? 'error' : state.busy || state.writing || state.preparing ? 'busy' : state.loaded && state.enabled ? 'online' : 'offline');
    status.setAttribute('label', state.revoked ? '身份已变化' : state.writing ? '正在保存' : state.preparing ? '等待浏览器' : state.busy ? '正在核对' : state.pending ? '原操作待核实' : state.loaded && state.enabled ? '设置已载入' : '尚未就绪');
    message.textContent = state.error || state.notice || ''; message.dataset.error = String(!!state.error); message.hidden = !message.textContent;
    if (state.revoked) {
      dirty = false; draft = null; seededRevision = null; form.reset(); content.hidden = true;
      unavailable.hidden = false; unavailable.setAttribute('title', '账号身份已变化'); unavailable.setAttribute('description', '旧账号设置已清除，请重新打开此页面。'); refresh.disabled = true; return;
    }
    unavailable.hidden = state.enabled || !state.error; unavailable.setAttribute('description', state.enabled ? '' : '通知接口尚未启用或暂不可访问，可稍后刷新。');
    content.hidden = !state.enabled;
    const locked = state.busy || state.writing || state.preparing, writable = state.loaded && state.enabled && state.durable && !!state.deviceId && !state.pending && !locked;
    browserStatus.textContent = !state.browser.supported ? '此浏览器或连接尚不支持系统通知。'
      : state.browser.permission === 'denied' ? '通知权限：已拒绝' : state.browser.permission === 'granted' ? '通知权限：已允许 · 服务工作线程：' + (state.browser.registered ? '已就绪' : '尚未注册') : '通知权限：尚未询问';
    prepare.disabled = locked || !state.dispatchEnabled || !state.browser.supported || state.browser.permission === 'denied';
    bindingStatus.textContent = state.device ? '当前账号设备：' + (state.device.enabled ? '已绑定' : '已解除') + ' · 版本 ' + state.device.revision : '当前账号尚未确认此设备绑定。';
    bind.textContent = state.device?.enabled ? '重新订阅并更新绑定' : '订阅并绑定当前账号';
    bind.disabled = !writable || !state.dispatchEnabled || state.browser.permission !== 'granted' || !state.browser.registered;
    revoke.disabled = !writable || !state.device?.enabled;
    pending.hidden = !state.pending;
    pendingTitle.textContent = state.pending?.state === 'not_found' ? '暂未找到原操作回执，结果仍待核实' : state.pending?.state === 'unavailable' ? '原操作回执暂不可用' : '原操作结果待核实';
    lookup.disabled = locked; refresh.disabled = locked;
    if (state.preferences && (!dirty || !draft) && seededRevision !== state.preferences.revision) seed(state.preferences);
    revision.textContent = state.preferences ? '已保存版本 ' + state.preferences.revision : '';
    muted.textContent = '已静音来源：' + (draft?.muted_sources.length || 0) + ' 个。保存时保留已有静音来源。';
    for (const input of form.querySelectorAll('input')) input.disabled = !writable;
    save.disabled = !writable || !draft; reset.disabled = locked || !state.preferences;
  }
  const controller = createWorkbenchNotificationsController({...options, onChange: render});
  render(controller.getState()); controller.mount();
  const dispose = () => {if (disposed) return; disposed = true; draft = null; latest = null; controller.dispose(); root.replaceChildren(); root.remove();};
  dispose.suspend = () => {suspended = true; controller.suspend();};
  dispose.resume = () => {if (disposed) return; suspended = false; return controller.resume();};
  dispose.getState = controller.getState;
  return dispose;
}
