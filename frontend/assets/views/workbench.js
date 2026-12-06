import {uiIcon} from '../routes.js';
import {el, button, link} from './agent-chat/dom.js';
import {createWorkbenchDirectoryController} from './workbench/directory.js';
import {createWorkbenchPaneController} from './workbench/panes.js';
import {createWorkbenchMuseDirectory} from './workbench/muse-directory.js';
import {mountWorkbenchInbox} from './workbench/inbox.js';
import {mountWorkbenchNotifications} from './workbench/notifications.js';
import {workbenchRefKey, sameWorkbenchRef} from './workbench/refs.js';
import {createNativeMessages} from './agent-chat/messages.js';
import {nativeTranscript} from './agent-chat/state.js';
import {runtimeInputPresentation} from './agent-chat/runtime-input.js';
import {appendRuntimeFallback} from './agent-chat/runtime-input-view.js';
import '../ui/EmptyState.js';
import '../ui/ChatPromptInput.js';
import '../ui/StreamMarkdown.js';
import '../ui/AutoScrollAnchor.js';
import '../ui/ToolCallBadge.js';
import '../ui/ThinkingBlock.js';

const SOURCE_LABELS = {platform: '平台对话', native: '电脑会话', muse: 'Muse 会话'};
const ACTIVITY_LABELS = {running: '运行中', idle: '空闲', unknown: '活动待确认'};
const RECOVERY_COPY = {
  unknown: ['等待只读查证', '正在通过来源回执核对原提交。原消息与原标识已保留，重载和恢复不会重新提交。'],
  unknown_unsupported: ['暂不支持查证', '此操作尚无可验证的只读回执。原消息与原标识已保留，重载和恢复不会重新提交。'],
  not_found: ['暂未找到回执', '来源尚未返回匹配回执，原提交结果仍未知。原消息与原标识已保留，恢复不会重新提交。'],
  unavailable: ['回执暂时不可用', '来源暂时无法核对原提交，请稍后重新连接。原消息与原标识已保留，恢复不会重新提交。'],
  rejected: ['来源已拒绝', '已核对来源保存的拒绝回执。原操作仍保留，修改草稿后可显式提交新操作。'],
};

export function mountWorkbench(target, {api, account, apiOrigin = window.FleetConfig?.apiBaseUrl || '/api',
  identitySignal, kind = 'platform', ref = null, inboxId = null, onInboxOpen = () => {}, onFilterChange = () => {}, journalOptions} = {}) {
  let disposed = false, suspended = false, revoked = false, retryTimer = null, routeIntent = 0;
  const root = el('div', 'workbench-view'); target.replaceChildren(root);
  const toolbar = el('div', 'workbench-toolbar'), count = el('span', 'meta', '0 / 4 个窗格');
  const catalogueToggle = button('显示会话目录', () => {
    const shown = root.dataset.catalogue !== 'open'; root.dataset.catalogue = shown ? 'open' : 'closed';
    catalogueToggle.setAttribute('aria-expanded', String(shown));
    if (shown) source.focus();
  });
  catalogueToggle.setAttribute('aria-expanded', 'true'); catalogueToggle.setAttribute('aria-controls', 'workbench-catalogue');
  const workspaceStatus = el('p', 'workbench-workspace-status meta'); workspaceStatus.setAttribute('role', 'status');
  toolbar.append(catalogueToggle, count); root.append(toolbar, workspaceStatus);
  const layout = el('div', 'workbench-layout'), directory = el('section', 'native-directory workbench-directory');
  directory.id = 'workbench-catalogue'; root.dataset.catalogue = 'open';
  directory.setAttribute('aria-label', '可打开的会话目录');
  const workspace = el('section', 'workbench-workspace'); workspace.setAttribute('aria-label', '会话工作区');
  const tabs = el('div', 'workbench-pane-tabs'); tabs.setAttribute('role', 'toolbar'); tabs.setAttribute('aria-label', '已打开的窗格，方向键切换');
  const paneHost = el('div', 'workbench-panes'); workspace.append(tabs, paneHost); layout.append(directory, workspace); root.append(layout);
  const inboxHost = el('div', 'workbench-inbox-host'); root.append(inboxHost);
  const inbox = mountWorkbenchInbox(inboxHost, {api, identity: {accountId: account?.id || null, signal: identitySignal},
    enabled: false, initialItemId: inboxId,
    onOpen: (deepLink, item) => {if (!disposed && !suspended && !revoked && !identitySignal?.aborted) onInboxOpen(deepLink, item);}});
  const notificationsHost = el('div', 'workbench-notifications-host'); root.append(notificationsHost);
  const notifications = mountWorkbenchNotifications(notificationsHost, {api, apiOrigin, journalOptions,
    identity: {accountId: account?.id || null, signal: identitySignal}});
  const paneNodes = new Map(); let paneSerial = 0, directoryState = null;
  const panes = createWorkbenchPaneController({api, account, apiOrigin, identitySignal, journalOptions, onChange: renderPanes,
    museEnabled: () => museDirectory.getState().enabled === true,
    readGate: {retryAt: () => directoryState?.retryAt || 0, deferReads: error => controller.deferReads(error)}});
  const filters = el('div', 'native-directory-filters'), source = el('select');
  source.setAttribute('aria-label', '工作台会话来源');
  const refresh = button('刷新目录', () => controller.refresh()); refresh.prepend(uiIcon('refresh', {size: 14}));
  filters.append(source, refresh); directory.append(filters);
  const summary = el('p', 'native-directory-scope meta');
  const status = el('p', 'native-directory-status meta'); status.setAttribute('role', 'status');
  const list = el('div', 'native-session-list'); list.setAttribute('aria-label', '工作台会话目录');
  const more = button('加载更多会话', () => controller.more()); more.hidden = true;
  directory.append(summary, status, list, more);
  const museSection = el('section', 'workbench-muse-directory'); museSection.hidden = true;
  museSection.setAttribute('aria-label', 'Muse 会话目录');
  const museHeading = el('h3', null, 'Muse 会话'), museFilters = el('div', 'native-directory-filters');
  const museAccount = el('select'); museAccount.setAttribute('aria-label', 'Muse 账号');
  const museReload = button('读取本地目录', () => museDirectory.reload());
  const museRefresh = button('从 Muse 刷新', () => museDirectory.refresh());
  const museStatus = el('p', 'meta'); museStatus.setAttribute('role', 'status');
  const museList = el('div', 'native-session-list'); museList.setAttribute('aria-label', 'Muse 有界会话目录');
  const museMore = button('读取更多 Muse 会话', () => museDirectory.more());
  museFilters.append(museAccount, museReload, museRefresh); museSection.append(museHeading, museFilters, museStatus, museList, museMore); directory.append(museSection);
  const museDirectory = createWorkbenchMuseDirectory({api, identitySignal, onChange: renderMuse});
  museAccount.addEventListener('change', () => museDirectory.setAccount(museAccount.value));
  let discoveryReady = Promise.resolve();
  function renderMuse(state) {
    if (disposed || suspended || revoked) return;
    museSection.hidden = !state.enabled && !state.error;
    const signature = JSON.stringify(state.accounts);
    if (museAccount.dataset.signature !== signature) {
      museAccount.replaceChildren(...state.accounts.map(row => {const option = el('option', null, row.label); option.value = row.account_ref; return option;}));
      museAccount.dataset.signature = signature;
    }
    museAccount.value = state.accountRef || ''; museAccount.disabled = state.busy || !state.accounts.length;
    museReload.disabled = state.busy; museRefresh.disabled = state.busy || !state.accountRef;
    museStatus.textContent = state.error || (state.busy ? '正在核对 Muse 目录…' : !state.accounts.length ? '没有可见的 Muse 账号。'
      : '已载入 ' + state.items.length + ' 条本地摘要；从 Muse 刷新会发出显式请求。来源未确认完整分页。');
    museList.replaceChildren(...state.items.map(row => {
      const card = link('', row.deep_link, 'native-session-card workbench-session-card');
      const glyph = el('span', 'native-session-glyph'); glyph.append(uiIcon('sparkles', {size: 18}));
        const copy = el('div', 'native-session-copy'); copy.append(el('strong', null, row.display_name), el('span', 'meta', 'Muse · 来源状态待确认'));
      card.append(glyph, copy);
      card.addEventListener('click', event => {
        if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        event.preventDefault(); openPane(row.ref);
      }); return card;
    }));
    museMore.hidden = !state.cursor || state.items.length >= 200; museMore.disabled = state.busy;
  }
  async function openPane(value, {updateRoute = true, focus = true} = {}) {
    await discoveryReady;
    if (disposed || suspended || revoked) return;
    await panes.bootstrap(value);
    if (disposed || suspended || revoked) return;
    const result = await panes.open(value);
    if (disposed || suspended || revoked) return;
    if (result?.reason === 'pane_limit') workspaceStatus.textContent = '最多同时打开 4 个窗格，请先关闭一个；关闭窗格不会取消任务。';
    else if (result?.reason === 'source_disabled') workspaceStatus.textContent = 'Muse 来源尚未通过当前身份的独立发现检查。';
    else if (result?.ok) {
      root.dataset.catalogue = 'closed'; catalogueToggle.setAttribute('aria-expanded', 'false');
      if (updateRoute) onFilterChange({kind: value.kind, ref: value.id});
      if (focus) paneNodes.get(workbenchRefKey(value))?.tab.focus({preventScroll: true});
    }
  }
  function makePane(pane) {
    const number = ++paneSerial, panel = el('article', 'workbench-pane'), heading = el('h2');
    panel.id = 'workbench-pane-' + number; heading.id = panel.id + '-title'; panel.setAttribute('role', 'region'); panel.setAttribute('aria-labelledby', heading.id);
    panel.dataset.paneKey = pane.key;
    const tab = button(pane.title, () => panes.activate(pane.ref), 'workbench-pane-tab');
    tab.setAttribute('aria-controls', panel.id);
    const header = el('header', 'workbench-pane-header'), label = el('div', 'workbench-pane-heading');
    const activity = el('span', 'meta'); label.append(heading, activity);
    const close = button('', async () => {
      capturePosition(pane);
      await panes.close(pane.ref);
      if (disposed || revoked) return;
      const active = panes.getState().activeRef;
      (active ? paneNodes.get(workbenchRefKey(active))?.tab : source)?.focus({preventScroll: true});
      if (!active) {root.dataset.catalogue = 'open'; catalogueToggle.setAttribute('aria-expanded', 'true');}
      onFilterChange({kind: active?.kind || source.value || 'platform', ref: active?.id || null});
    }, 'workbench-pane-close');
    close.title = '关闭此窗格，任务继续运行'; close.prepend(uiIcon('x', {size: 14}));
    header.append(label, close);
    const thread = el('div', 'workbench-pane-thread'); thread.dataset.chatScroll = ''; thread.tabIndex = 0;
    thread.setAttribute('aria-label', '窗格 ' + number + ' 的会话记录');
    const notices = el('div', 'workbench-pane-notices'), readStatus = el('p', 'meta'); readStatus.setAttribute('role', 'status');
    const history = el('div', 'workbench-history-actions');
    const older = button('加载更早记录', () => panes.older(pane.ref));
    const latest = button('返回最新记录', () => {const entry = paneNodes.get(pane.key); if (entry) entry.restore = {cursor: null, offset: 0, following: true}; panes.latest(pane.ref);});
    const retry = button('重新连接', () => panes.retry(pane.ref)); history.append(older, latest, retry);
    const capture = el('p', 'workbench-capture meta'), messages = el('div', 'assistant-messages'), anchor = el('auto-scroll-anchor');
    const pending = el('div', 'workbench-pending');
    notices.append(readStatus, capture, history); thread.append(notices, messages, anchor);
    const footer = el('div', 'workbench-pane-footer'), composerNotice = el('p', 'workbench-composer-notice meta'); composerNotice.setAttribute('role', 'status');
    const form = el('form', 'assistant-composer workbench-composer'), prompt = el('chat-prompt-input'), input = el('textarea'); input.rows = 2;
    input.maxLength = pane.ref.kind === 'native' ? 4000 : 65536; input.setAttribute('aria-label', '窗格 ' + number + ' 的消息草稿');
    input.placeholder = pane.ref.kind === 'muse' ? '发送到 Muse 原会话…' : pane.ref.kind === 'native' ? '发送到原生会话（执行中请等待）…' : '给平台助手的下一条消息…';
    const tools = el('div', 'composer-tools'), sourceLink = link('在原页面查看', '#', 'workbench-source-link');
    const send = el('button', 'button-primary', '发送'); send.type = 'submit'; send.setAttribute('aria-label', '发送窗格 ' + number + ' 的消息');
    tools.append(sourceLink, send); prompt.append(input, tools); form.append(prompt); footer.append(pending, composerNotice, form);
    const runtimeControls = el('div', 'workbench-history-actions'), runtimeModeLabel = el('label', 'meta', '输入模式 '), runtimeMode = el('select');
    runtimeMode.setAttribute('aria-label', '窗格 ' + number + ' 的输入模式');
    const nextMode = el('option', null, '直接发送'); nextMode.value = 'next';
    const queueMode = el('option', null, '加入下一轮待发队列'); queueMode.value = 'queue';
    const steerMode = el('option', null, '补充当前轮'); steerMode.value = 'steer'; runtimeMode.append(nextMode, queueMode, steerMode); runtimeModeLabel.append(runtimeMode);
    const runtimeInterrupt = button('请求中断当前轮', () => pane.runtime?.interrupt());
    const runtimeCards = el('div', 'workbench-runtime-receipts'); runtimeCards.setAttribute('aria-live', 'polite');
    runtimeControls.append(runtimeModeLabel, runtimeInterrupt); runtimeControls.hidden = true;
    runtimeMode.addEventListener('change', () => renderPanes(panes.getState()));
    notices.append(runtimeCards); tools.prepend(runtimeControls); tools.style.flexWrap = 'wrap';
    form.addEventListener('submit', async event => {
      event.preventDefault();
      if (runtimeMode.value === 'queue') {pane.composer?.enqueue();return;}
      if (runtimeMode.value !== 'steer') {pane.composer?.submit();return;}
      const original = pane.composer?.getState().draft;
      await pane.runtime?.steer(original);
      if (!disposed && pane.authorized && pane.composer?.getState().draft === original &&
          pane.runtime?.getState().operations.some(operation => operation.body.text === original && operation.receipt?.state === 'accepted')) {
        await pane.composer.setDraft('');
      }
    });
    input.addEventListener('input', () => pane.composer?.setDraft(input.value));
    input.addEventListener('compositionstart', () => {entry.composing = true;});
    input.addEventListener('compositionend', () => {entry.composing = false; pane.composer?.setDraft(input.value);});
    panel.addEventListener('focusin', () => {
      if (!disposed && !suspended && !revoked && panes.getState().activeRef && !sameWorkbenchRef(pane.ref, panes.getState().activeRef)) panes.activate(pane.ref);
    });
    let positionTimer;
    thread.addEventListener('scroll', () => {
      if (entry.restoring || disposed || revoked || suspended) return;
      clearTimeout(positionTimer); positionTimer = setTimeout(() => capturePosition(pane), 180);
    }, {passive: true});
    const museControls = el('div', 'workbench-history-actions'); museControls.hidden = pane.ref.kind !== 'muse';
    const museCancel = button('请求取消当前执行', () => pane.composer?.cancelMuse());
    const museApprovals = button('核对待审批事项', () => panes.approvals(pane.ref));
    const approvalStatus = el('p', 'meta'), approvalList = el('div', 'workbench-approval-list'); approvalStatus.setAttribute('role', 'status');
    museControls.append(museCancel, museApprovals); footer.prepend(museControls, approvalStatus, approvalList);
    panel.append(header, thread, footer);
    const entry = {pane, panel, tab, heading, activity, close, thread, readStatus, older, latest, retry, capture,
      messages, anchor, pending, composerNotice, form, input, sourceLink, send,
      museControls, museCancel, museApprovals, approvalStatus, approvalList,
      runtimeControls, runtimeMode, queueMode, steerMode, runtimeInterrupt, runtimeCards,
      draw: createNativeMessages(messages), eventVersion: -1, restore: undefined, restored: false,
      clearTimer: () => clearTimeout(positionTimer)};
    return entry;
  }
  function capturePosition(pane) {
    const entry = paneNodes.get(pane.key);
    if (!entry || !pane.loaded || disposed || revoked || suspended || entry.panel.hidden || !entry.thread.clientHeight) return;
    const following = entry.thread.scrollHeight - entry.thread.scrollTop - entry.thread.clientHeight < 72;
    const row = [...entry.messages.children].find(node => node.offsetTop + node.offsetHeight > entry.thread.scrollTop);
    panes.setPosition(pane.ref, {cursor: row?.dataset.cursor || null,
      offset: row ? entry.thread.scrollTop - row.offsetTop : entry.thread.scrollTop, following});
  }
  function restorePosition(entry, position) {
    if (!position) return true;
    if (!entry.thread.clientHeight) {entry.restore = position; return false;}
    entry.restoring = true;
    if (position.following) entry.thread.scrollTop = entry.thread.scrollHeight;
    else {
      const row = [...entry.messages.children].find(node => node.dataset.cursor === position.cursor);
      entry.thread.scrollTop = row ? row.offsetTop + position.offset : Math.max(0, position.offset);
    }
    entry.thread.dispatchEvent(new Event('scroll')); entry.restoring = false; return true;
  }
  function renderPanes(state) {
    if (disposed) return;
    if (state.revoked) {
      revoked = true; routeIntent++; clearTimeout(retryTimer); inbox(); notifications();
      for (const entry of paneNodes.values()) entry.clearTimer();
      paneNodes.clear(); root.replaceChildren(); return;
    }
    if (suspended) return;
    const keys = new Set(state.panes.map(pane => pane.key));
    for (const [key, entry] of paneNodes) if (!keys.has(key)) {entry.clearTimer(); entry.panel.remove(); entry.tab.remove(); paneNodes.delete(key);}
    count.textContent = state.panes.length + ' / 4 个窗格';
    workspaceStatus.textContent = state.layoutNotice;
    paneHost.dataset.count = state.panes.length;
    for (const pane of state.panes) {
      let entry = paneNodes.get(pane.key);
      if (!entry) {entry = makePane(pane); paneNodes.set(pane.key, entry); tabs.append(entry.tab); paneHost.append(entry.panel);}
      const active = !!state.activeRef && sameWorkbenchRef(pane.ref, state.activeRef);
      entry.panel.dataset.active = String(active); entry.tab.setAttribute('aria-pressed', String(active)); entry.tab.tabIndex = active ? 0 : -1;
      entry.panel.dataset.eventCount = pane.events.length; entry.panel.dataset.bufferBytes = pane.bytes;
      entry.panel.setAttribute('aria-busy', String(pane.opening));
      entry.heading.textContent = pane.title; entry.tab.textContent = pane.title; entry.close.setAttribute('aria-label', '关闭窗格：' + pane.title);
      entry.activity.textContent = SOURCE_LABELS[pane.ref.kind] + ' · ' +
        (active ? pane.browsingHistory ? '正在阅读历史' : '实时读取' : '后台摘要 · 30 秒') + (pane.activityState === 'running' ? ' · 运行中' : '');
      entry.readStatus.textContent = pane.error || (pane.opening ? '正在重新核对来源访问权限…' : pane.trimmed ? '当前为有界记录窗口（最多 500 条 / 1 MiB），可按需读取更早页。' : pane.loaded && !pane.events.length ? '来源尚未同步消息。' : '');
      entry.readStatus.hidden = !entry.readStatus.textContent;
      entry.capture.textContent = pane.captureNotice || ''; entry.capture.hidden = !pane.captureNotice;
      entry.older.hidden = !pane.hasOlder; entry.older.disabled = pane.reading || !active;
      entry.latest.hidden = !pane.browsingHistory; entry.latest.disabled = pane.reading || !active;
      entry.retry.hidden = !pane.error; entry.retry.disabled = pane.opening || pane.reading || !active || Date.now() < (directoryState?.retryAt || 0);
      if (entry.eventVersion !== pane.eventVersion) {
        const position = entry.restore ?? (!entry.restored ? pane.position : null);
        const following = entry.anchor.isAtBottom === true;
        const oldTop = entry.thread.scrollTop, oldHeight = entry.thread.scrollHeight;
        entry.draw(pane.events);
        const rows = nativeTranscript(pane.events);
        [...entry.messages.children].forEach((node, index) => {node.dataset.cursor = rows[index]?.key || '';});
        entry.eventVersion = pane.eventVersion; entry.restored = pane.loaded;
        entry.anchor.toggleAttribute('is-streaming', active && !pane.browsingHistory);
        if (position) {if (restorePosition(entry, position)) entry.restore = undefined;}
        else if (pane.browsingHistory) entry.thread.scrollTop = Math.max(0, oldTop + entry.thread.scrollHeight - oldHeight);
        else if (following) entry.thread.scrollTop = entry.thread.scrollHeight;
      }
      if (active && entry.restore && restorePosition(entry, entry.restore)) entry.restore = undefined;
      const composer = pane.composer?.getState();
      if (composer) {
        const runtime = pane.runtime?.getState(), steering = entry.runtimeMode.value === 'steer', queued = entry.runtimeMode.value === 'queue';
        const runtimeBusy = runtime?.writing || runtime?.fallbackOperations.some(operation => !operation.result) || runtime?.operations.some(operation => !operation.receipt ||
          ['pending', 'unknown'].includes(operation.receipt.state) || operation.receipt.writer_blocked);
        entry.runtimeControls.hidden = !pane.authorized || !composer.queueSupported && !runtime?.capability && !runtime?.operations.length;
        entry.queueMode.disabled = !composer.canEnqueue;
        entry.steerMode.disabled = !runtime?.capability?.available || !runtime.capability.capabilities.includes('steer');
        entry.runtimeInterrupt.hidden = !runtime?.capability && !runtime?.operations.length;
        entry.runtimeInterrupt.disabled = !active || !pane.authorized || !pane.runtime?.canWrite('interrupt');
        entry.runtimeCards.hidden = !pane.authorized;
        const runtimeSignature = JSON.stringify([runtime?.operations, runtime?.fallbackOperations, runtime?.confirmationToken,
          runtime?.writing, runtime?.queueCapability, runtime?.capability, runtime?.error, runtime?.storageWarning, active]);
        if (entry.runtimeSignature !== runtimeSignature) {
          entry.runtimeCards.replaceChildren();
          for (const operation of runtime?.operations.slice(-5) || []) {
            const card = el('article', 'workbench-pending-card'), presentation = runtimeInputPresentation(operation.receipt, operation.operation);
            card.append(el('strong', null, presentation.label));
            if (operation.body.text) card.append(el('p', null, operation.body.text));
            if (presentation.readOnly) card.append(button('查询原操作', () => pane.runtime.lookup(operation.body.client_token)));
            appendRuntimeFallback(card, pane.runtime, operation, {enabled: active && pane.authorized});
            entry.runtimeCards.append(card);
          }
          for (const text of [runtime?.error, runtime?.storageWarning].filter(Boolean)) entry.runtimeCards.append(el('p', 'meta', text));
          entry.runtimeSignature = runtimeSignature;
        }
        const visibleDraft = pane.authorized ? composer.draft : '';
        if (!entry.composing && entry.input.value !== visibleDraft) entry.input.value = visibleDraft;
        entry.input.disabled = !pane.authorized || !composer.loaded || composer.revoked;
        entry.send.disabled = steering ? !active || !pane.authorized || !pane.runtime?.canWrite('steer') || !composer.draft.trim()
          : !active || !(queued ? composer.canEnqueue : composer.canSend) || composer.writing || composer.pendingCount > 0 || composer.conflict || !composer.draft.trim() || runtimeBusy;
        entry.send.textContent = runtime?.writing || composer.writing ? '正在提交…' : steering ? '补充当前轮' : queued ? '加入待发' : '发送';
        entry.input.placeholder = queued ? '写下下一条消息，确认后加入原会话待发队列…' : steering ? '补充当前轮的要求…'
          : pane.ref.kind === 'muse' ? '发送到 Muse 原会话…' : pane.ref.kind === 'native' ? '发送到原生会话（执行中请等待）…' : '给平台助手的下一条消息…';
        const canControl = active && pane.authorized && composer.canControl && !composer.writing && !composer.pendingCount && !composer.conflict;
        entry.museCancel.disabled = !canControl;
        entry.museApprovals.disabled = !active || !pane.authorized || !!pane.controlReadController;
        entry.approvalStatus.textContent = pane.authorized ? pane.approvalNotice || '' : '';
        entry.approvalList.replaceChildren(...(pane.authorized ? pane.approvals || [] : []).map(approval => {
          const card = el('div', 'workbench-pending-card'); card.append(el('p', 'meta', 'Muse 请求本次操作许可 · 消息修订 ' + approval.message_revision));
          for (const [decision, title] of [['allow_once', '允许本次'], ['deny', '拒绝']]) {
            const action = button(title, async () => {
              await pane.composer?.decideMuse(approval.approval_ref, decision);
              if (!disposed && !suspended && pane.authorized && !pane.composer?.getState().pendingCount) {
                pane.approvals = pane.approvals.filter(item => item.approval_ref !== approval.approval_ref);
                renderPanes(panes.getState());
              }
            }); action.disabled = !canControl; card.append(action);
          } return card;
        }));
        entry.composerNotice.textContent = pane.authorized ? composer.error || composer.notice || (queued
          ? '确认后仅保存待发消息，原会话空闲且状态明确时才发送；可在原页面管理队列。' : composer.deliveryLabel) || 'Enter 发送 · Shift + Enter 换行' : '来源未确认访问权限，草稿暂时隐藏。';
        entry.pending.hidden = !pane.authorized;
        const signature = JSON.stringify(composer.operations);
        if (entry.pendingSignature !== signature) {
          entry.pending.replaceChildren(...composer.operations.map(operation => {
            const card = el('details', 'workbench-pending-card');
            const [label, explanation] = RECOVERY_COPY[operation.recoveryState] || RECOVERY_COPY.unknown;
            card.append(el('summary', null, (operation.recoveryState === 'rejected' ? '原提交已拒绝 · ' : '原提交结果未知 · ') + label),
              el('p', 'meta', explanation),
              el('pre', null, operation.payload.text?.slice(0, 1000) || '原操作内容已保留'));
            return card;
          })); entry.pendingSignature = signature;
        }
      } else {entry.input.disabled = true; entry.send.disabled = true;}
      entry.sourceLink.hidden = !pane.handle; if (pane.handle) entry.sourceLink.href = pane.handle.deepLink;
    }
    if (!state.panes.length && !paneHost.querySelector('empty-state')) {
      const empty = el('empty-state', 'workbench-empty'); empty.setAttribute('icon', 'layers'); empty.setAttribute('title', '选择会话，开始并行工作');
      empty.setAttribute('description', '最多打开 4 个独立窗格。草稿分别保存，关闭窗格后任务继续运行。'); paneHost.append(empty);
    } else if (state.panes.length) paneHost.querySelector('empty-state')?.remove();
  }
  tabs.addEventListener('keydown', event => {
    if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
    const items = [...tabs.querySelectorAll('button')], index = items.indexOf(event.target); if (index < 0 || !items.length) return;
    event.preventDefault();
    const next = event.key === 'Home' ? 0 : event.key === 'End' ? items.length - 1 : (index + (event.key === 'ArrowRight' ? 1 : -1) + items.length) % items.length;
    items[next].click(); items[next].focus({preventScroll: true});
  });
  function render(state) {
    if (disposed || suspended || revoked) return;
    clearTimeout(retryTimer);
    // Re-enable controls when the server's cooldown expires even if the page
    // receives no other events. This timer never sends another request.
    if (state.retryAt > Date.now()) retryTimer = setTimeout(() => render(controller.getState()), state.retryAt - Date.now() + 1);
    const existing = [...source.options].map(option => option.value);
    if (existing.join(',') !== state.kinds.join(',')) source.replaceChildren(...state.kinds.map(kind => {
      const option = el('option', null, SOURCE_LABELS[kind]); option.value = kind; return option;
    }));
    source.value = state.kind; source.disabled = state.busy || !state.kinds.length;
    refresh.disabled = state.busy || Date.now() < state.retryAt;
    filters.hidden = false;
    source.hidden = !state.kinds.length;
    summary.textContent = '当前已载入 ' + state.items.length + ' 条摘要 · 按创建目录分页，最近活动不改变排序';
    summary.hidden = !state.items.length;
    status.textContent = state.error || (state.busy ? '正在读取会话目录…' : state.opening ? '正在核对会话访问权限…'
      : state.sourceStatus === 'partial' ? '来源仅返回部分摘要，以下内容不是完整目录。'
        : state.sourceStatus === 'unavailable' ? '当前来源暂时不可用，请稍后重试。'
          : state.windowFull ? '已达到本页 500 条摘要上限；刷新可建立新目录快照。' : '');
    if (!state.items.length) {
      list.replaceChildren();
      if (!state.busy) {
        const empty = el('empty-state', 'native-directory-empty');
        empty.setAttribute('icon', 'layers');
        empty.setAttribute('title', state.enabled === false ? '工作台尚未启用' : state.sourceStatus === 'unavailable' ? '来源暂时不可用' : state.error ? '目录暂时不可用' : '暂无可见会话');
        empty.setAttribute('description', state.enabled === false ? '你可以继续使用当前对话页面。' : state.error ? '可以稍后重试；来源不可用不会被当作空目录。' : '会话可见范围由当前账号和来源权限决定。');
        list.append(empty);
      }
    } else {
      list.replaceChildren(...state.items.map(row => {
        const card = link('', row.deep_link, 'native-session-card workbench-session-card');
        const glyph = el('span', 'native-session-glyph'); glyph.append(uiIcon(row.ref.kind === 'native' ? 'code' : 'sparkles', {size: 18}));
        const text = el('div', 'native-session-copy');
        text.append(el('strong', null, row.display_name || '未命名会话'), el('span', 'meta',
          [SOURCE_LABELS[row.ref.kind], row.node_display_name, row.agent_family].filter(Boolean).join(' · ')));
        const activity = el('span', 'session-status', ACTIVITY_LABELS[row.activity_state]);
        activity.dataset.state = row.activity_state;
        card.append(glyph, text, activity);
        card.addEventListener('click', event => {
          if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
          event.preventDefault(); openPane(row.ref);
        });
        return card;
      }));
    }
    more.hidden = !state.cursor || state.windowFull || state.sourceStatus === 'unavailable';
    more.disabled = state.busy || Date.now() < state.retryAt;
    directoryState = state;
    inbox.update({enabled: state.inboxEnabled === true});
    renderPanes(panes.getState());
  }
  const controller = createWorkbenchDirectoryController({api, identitySignal, initialKind: kind, onChange: render});
  source.addEventListener('change', () => {
    const nextKind = source.value;
    controller.setKind(nextKind);
    if (!disposed && !suspended) onFilterChange({kind: nextKind, ref: panes.getState().activeRef?.kind === nextKind ? panes.getState().activeRef.id : null});
  });
  function pause() {
    for (const pane of panes.getState().panes) capturePosition(pane);
    suspended = true; routeIntent++; clearTimeout(retryTimer); controller.suspend(); museDirectory.suspend(); panes.suspend(); inbox.suspend(); notifications.suspend();
  }
  async function resume() {
    if (disposed || revoked || identitySignal?.aborted) return;
    suspended = false; if (document.hidden || !navigator.onLine) {pause(); return;}
    panes.invalidateAuthority();
    // Resume discovery with the gate closed until the fresh W1 capability
    // response advertises an installed inbox service for this identity.
    await inbox.update({enabled: false});
    await inbox.resume();
    // Notification reads have their own identity/generation fences. A slow
    // optional service must not delay recovery of the original session panes.
    notifications.resume().catch(() => {});
    discoveryReady = Promise.all([controller.resume(), museDirectory.resume()]);
    await discoveryReady;
    await panes.resume();
    if (!disposed && !suspended) {renderPanes(panes.getState()); for (const entry of paneNodes.values()) restorePosition(entry, entry.pane.position);}
  }
  discoveryReady = Promise.all([controller.mount(), museDirectory.mount()]);
  discoveryReady.then(() => {
    if (disposed || suspended || revoked) return;
    if (ref) openPane({kind, id: ref}, {updateRoute: false, focus: false});
    else {
      const seed = controller.getState().items[0]?.ref || museDirectory.getState().items[0]?.ref;
      if (seed) panes.bootstrap(seed);
    }
  });
  renderPanes(panes.getState());
  const visibility = () => {
    if (disposed || revoked) return;
    if (document.hidden) pause(); else if (suspended && root.isConnected && !root.closest('[hidden], [inert]')) resume();
  };
  const offline = () => {if (!disposed) pause();};
  const online = () => {if (!disposed && root.isConnected && !root.closest('[hidden], [inert]') && !document.hidden) resume();};
  document.addEventListener('visibilitychange', visibility);
  window.addEventListener('offline', offline); window.addEventListener('online', online);
  const resize = () => {if (!disposed && !suspended) for (const entry of paneNodes.values()) restorePosition(entry, entry.pane.position);};
  window.addEventListener('resize', resize);
  const dispose = () => {
    if (disposed) return;
    for (const pane of panes.getState().panes) capturePosition(pane);
    disposed = true; routeIntent++; clearTimeout(retryTimer); controller.dispose(); museDirectory.dispose(); panes.dispose(); inbox(); notifications();
    for (const entry of paneNodes.values()) entry.clearTimer(); paneNodes.clear(); root.replaceChildren();
    document.removeEventListener('visibilitychange', visibility); window.removeEventListener('offline', offline); window.removeEventListener('online', online); window.removeEventListener('resize', resize);
  };
  dispose.suspend = pause;
  dispose.resume = resume;
  dispose.updateRoute = async next => {
    if (disposed || revoked) return;
    const intent = ++routeIntent;
    kind = next.kind || 'platform'; ref = next.ref || null;
    inboxId = next.inbox || null;
    await inbox.update({initialItemId: inboxId});
    if (intent !== routeIntent || disposed || revoked || suspended) return;
    if (directoryState?.kinds.includes(kind)) await controller.setKind(kind);
    if (intent !== routeIntent || disposed || suspended) return;
    if (ref) await openPane({kind, id: ref}, {updateRoute: false, focus: false});
  };
  return dispose;
}
