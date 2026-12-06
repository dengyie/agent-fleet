import {el, button} from '../agent-chat/dom.js';
import '../../ui/EmptyState.js';

import {parseInboxCapabilities, parseInboxItem, parseInboxPage, parseInboxOpenLink, inboxItemId as itemId} from '../../api/workbench-inbox-contracts.js';
export {parseInboxCapabilities, parseInboxItem, parseInboxPage, parseInboxOpenLink} from '../../api/workbench-inbox-contracts.js';
const SOURCE_LABELS = {platform: '平台对话', native: '电脑会话', queue: '排队消息', workflow: '协作流程'};
const PAGE_LIMIT = 16, WINDOW_LIMIT = 256;
function invalid() { throw new TypeError('invalid_inbox_response'); }

// Owner-scoped metadata lives only in this controller's memory. Every identity
// replacement clears it and invalidates all in-flight response generations.
export function createWorkbenchInboxController({api, identity = {}, enabled = false, initialItemId = null,
  onChange = () => {}, onOpen = () => {}} = {}) {
  let currentIdentity = identity, gate = enabled === true, mounted = false, disposed = false, suspended = false, generation = 0, actionIntent = 0, actionAbort = null;
  const aborters = new Set(), readTokens = new Map(), seenCursors = new Set();
  const empty = () => ({items: [], cursor: null, loaded: false, sourceStatus: 'unknown', partialSources: [], warningCodes: [],
    selectedId: null, busy: false, opening: false, writing: false, error: '', notice: '', windowFull: false, retryAt: 0});
  const state = {...empty(), enabled: false, kinds: [], identityKey: identity.accountId || null, revoked: false};
  const snapshot = () => Object.freeze({...state, items: Object.freeze([...state.items]), kinds: Object.freeze([...state.kinds]),
    partialSources: Object.freeze([...state.partialSources]), warningCodes: Object.freeze([...state.warningCodes])});
  const active = version => !disposed && !suspended && gate && !state.revoked && !currentIdentity.signal?.aborted && version === generation;
  const publish = () => { if (!disposed && !suspended) onChange(snapshot()); };
  const selection = () => {state.selectedId = itemId(initialItemId);};
  function cancelAction() {actionIntent++; actionAbort?.abort(); actionAbort = null; state.opening = false; state.writing = false;}
  function stop() {
    generation++; cancelAction(); for (const controller of aborters) controller.abort(); aborters.clear();
    state.busy = false; state.opening = false; state.writing = false;
  }
  function clear() {
    readTokens.clear(); seenCursors.clear(); Object.assign(state, empty(), {enabled: false, kinds: []});
  }
  function revoke() { stop(); clear(); state.revoked = true; publish(); }
  currentIdentity.signal?.addEventListener('abort', revoke, {once: true});
  if (currentIdentity.signal?.aborted) state.revoked = true;
  function request() { const controller = new AbortController(); aborters.add(controller); return controller; }
  function remove(id) {
    state.items = state.items.filter(row => row.item_id !== id); readTokens.delete(id);
    if (state.selectedId === id) state.selectedId = null;
    if (initialItemId === id) initialItemId = null;
  }
  function failure(error, {item = null, capability = false} = {}) {
    state.notice = '';
    if ([401, 403].includes(error?.status)) {
      stop(); clear(); state.revoked = true; state.error = '当前账号已无法访问收件箱，请重新验证身份。'; publish(); return;
    }
    if (error?.status === 404) {
      if (capability || !item) {clear(); state.error = '收件箱尚未启用。';}
      else {remove(item); state.error = '通知来源已不可访问，已清除旧摘要。';}
      return;
    }
    if (error?.status === 429) state.retryAt = Math.max(state.retryAt, Date.now() + (Number.isFinite(error.retryAfter) ? Math.max(1, Math.min(3600, error.retryAfter)) : 5) * 1000);
    state.sourceStatus = 'unavailable';
    state.error = error?.status === 429 ? '读取过于频繁，请稍后重试。' : '来源暂时不可用，当前结果仍待核实；已读与来源解决状态分别记录。';
  }
  const canRequest = () => mounted && !disposed && !suspended && gate && !state.revoked && !currentIdentity.signal?.aborted && Date.now() >= state.retryAt;
  const idle = () => !state.busy && !state.opening && !state.writing;
  async function load(append = false) {
    if (!canRequest() || !state.enabled || !idle() || append && (!state.cursor || state.windowFull)) return;
    const version = generation, controller = request(), cursor = append ? state.cursor : null;
    state.busy = true; state.error = ''; state.notice = ''; publish();
    try {
      const result = parseInboxPage(await api.listWorkbenchInbox({limit: PAGE_LIMIT, cursor, signal: controller.signal}), {allowedKinds: state.kinds});
      if (!active(version)) return;
      if (result.items.length > PAGE_LIMIT || append && result.next_cursor && (result.next_cursor === cursor || seenCursors.has(result.next_cursor))) invalid();
      const items = append ? [...state.items, ...result.items] : [...result.items];
      if (items.length > WINDOW_LIMIT || new Set(items.map(row => row.item_id)).size !== items.length) invalid();
      if (!append) seenCursors.clear();
      if (result.next_cursor) seenCursors.add(result.next_cursor);
      const partial = append ? [...new Set([...state.partialSources, ...result.partial_sources])] : [...result.partial_sources];
      const warningCodes = append ? [...new Set([...state.warningCodes, ...result.warning_codes])] : [...result.warning_codes];
      const rank = {ok: 0, partial: 1, unavailable: 2};
      const status = append && rank[state.sourceStatus] > rank[result.source_status] ? state.sourceStatus : result.source_status;
      Object.assign(state, {items, cursor: result.next_cursor, loaded: true, sourceStatus: status, partialSources: partial, warningCodes,
        windowFull: items.length >= WINDOW_LIMIT && result.next_cursor !== null});
      for (const id of readTokens.keys()) if (!items.some(row => row.item_id === id)) readTokens.delete(id);
      state.error = '';
    } catch (error) {if (active(version)) failure(error);}
    finally {aborters.delete(controller); if (active(version)) {state.busy = false; publish();}}
  }
  async function discover() {
    if (!canRequest() || !idle()) return;
    const version = generation, controller = request(); state.busy = true; state.error = ''; publish();
    try {
      const result = parseInboxCapabilities(await api.getWorkbenchInboxCapabilities({signal: controller.signal}));
      if (!active(version)) return;
      state.enabled = result.enabled; state.kinds = [...result.allowed_source_kinds];
      state.items = state.items.filter(row => state.kinds.includes(row.source_kind));
      if (!state.enabled) clear();
    } catch (error) {if (active(version)) failure(error, {capability: true});}
    finally {aborters.delete(controller); if (active(version)) {state.busy = false; publish();}}
    if (active(version) && state.enabled) await load();
  }
  async function action(id, type) {
    if (!canRequest() || !state.enabled || !idle() || !itemId(id)) return;
    const row = state.items.find(item => item.item_id === id);
    if (type === 'read' && (!row || row.state === 'read')) return;
    if (type === 'open' && !row && state.selectedId !== id) return;
    const version = generation, controller = request(), intent = ++actionIntent;
    actionAbort = controller;
    const currentAction = () => active(version) && actionIntent === intent;
    state[type === 'read' ? 'writing' : 'opening'] = true; state.error = ''; state.notice = ''; publish();
    try {
      if (type === 'read') {
        if (!readTokens.has(id)) readTokens.set(id, crypto.randomUUID());
        const updated = parseInboxItem(await api.markWorkbenchInboxRead(id, {request_id: readTokens.get(id)}, {signal: controller.signal}));
        if (!currentAction()) return;
        if (updated.item_id !== id || updated.source_kind !== row.source_kind || updated.source_ref !== row.source_ref || updated.occurrence_revision !== row.occurrence_revision || updated.state !== 'read') invalid();
        state.items = state.items.map(item => item.item_id === id ? updated : item); readTokens.delete(id);
        state.notice = '已标为已读；来源是否解决由原服务核实。';
      } else {
        const response = await api.openWorkbenchInboxItem(id, {signal: controller.signal});
        if (!currentAction()) return;
        const link = parseInboxOpenLink(response, row ? row.source_kind : state.kinds);
        onOpen(link, row || null);
      }
    } catch (error) {if (currentAction()) failure(error, {item: id});}
    finally {aborters.delete(controller); if (currentAction()) {actionAbort = null; state.opening = false; state.writing = false; publish();}}
  }
  return {
    getState: snapshot,
    async mount() {if (mounted || disposed) return; mounted = true; selection(); publish(); if (gate) await discover();},
    select(id) {if (!disposed && !state.revoked && itemId(id)) {if (state.selectedId !== id) cancelAction(); state.selectedId = id; state.error = ''; state.notice = ''; publish();}},
    open: id => action(id || state.selectedId, 'open'),
    markRead: id => action(id || state.selectedId, 'read'),
    more: () => load(true),
    async refresh() {if (!canRequest() || !idle()) return; await discover();},
    async update(next = {}) {
      if (disposed) return;
      let changed = false;
      if (Object.hasOwn(next, 'identity') && (next.identity?.accountId !== currentIdentity.accountId || next.identity?.signal !== currentIdentity.signal)) {
        currentIdentity.signal?.removeEventListener('abort', revoke); stop(); clear(); currentIdentity = next.identity || {};
        state.identityKey = currentIdentity.accountId || null; state.revoked = !!currentIdentity.signal?.aborted;
        if (!Object.hasOwn(next, 'initialItemId')) initialItemId = null;
        currentIdentity.signal?.addEventListener('abort', revoke, {once: true}); changed = true;
      }
      if (Object.hasOwn(next, 'enabled') && (next.enabled === true) !== gate) {stop(); clear(); gate = next.enabled === true; changed = true;}
      if (Object.hasOwn(next, 'initialItemId')) {if (state.selectedId !== itemId(next.initialItemId)) cancelAction(); initialItemId = itemId(next.initialItemId); selection();}
      else if (changed) selection();
      publish(); if (changed && mounted && gate) await discover();
    },
    suspend() {if (disposed) return; suspended = true; stop();},
    async resume() {if (disposed || currentIdentity.signal?.aborted) return; suspended = false; if (gate) await discover();},
    dispose() {if (disposed) return; stop(); clear(); disposed = true; currentIdentity.signal?.removeEventListener('abort', revoke);},
  };
}

export function mountWorkbenchInbox(target, options = {}) {
  const root = el('section', 'workbench-inbox'); root.setAttribute('aria-label', '工作台收件箱');
  const header = el('div', 'workbench-inbox-header'), title = el('h2', null, '收件箱');
  const refresh = button('刷新收件箱', () => controller.refresh()); header.append(title, refresh);
  const explanation = el('p', 'meta', '通知只保存来源摘要。已读和已解决分别记录；打开来源时会重新核对访问权限。');
  const status = el('p', 'workbench-inbox-status meta'); status.setAttribute('role', 'status');
  const coverage = el('p', 'workbench-inbox-coverage meta'); coverage.setAttribute('role', 'status');
  const list = el('div', 'workbench-inbox-list'); list.setAttribute('aria-label', '通知摘要列表');
  const detail = el('section', 'workbench-inbox-detail'); detail.setAttribute('aria-label', '通知详情');
  const more = button('加载更多通知', () => controller.more());
  root.append(header, explanation, status, coverage, list, detail, more); target.replaceChildren(root);
  let disposed = false, cooldown = null, signature = '';
  function render(state) {
    if (disposed) return;
    clearTimeout(cooldown);
    if (state.revoked) {root.replaceChildren(el('p', 'meta', '当前账号已无法访问收件箱，请重新验证身份。')); return;}
    if (!root.contains(header)) {root.replaceChildren(header, explanation, status, coverage, list, detail, more); signature = '';}
    const waiting = state.busy || state.opening || state.writing || state.retryAt > Date.now();
    if (state.retryAt > Date.now()) cooldown = setTimeout(() => render(controller.getState()), state.retryAt - Date.now() + 1);
    refresh.disabled = waiting || options.enabled !== true;
    root.setAttribute('aria-busy', String(state.busy || state.opening || state.writing));
    status.textContent = state.error || state.notice || (state.busy ? '正在读取通知摘要…' : state.opening ? '正在重新核对来源访问权限…' : state.writing ? '正在保存已读标记…' : state.windowFull ? '已达到 256 条通知窗口上限，可刷新建立新快照。' : '');
    status.hidden = !status.textContent;
    const sources = state.partialSources.map(kind => SOURCE_LABELS[kind]).join('、');
    coverage.textContent = state.sourceStatus === 'unavailable' ? '来源暂时不可用：当前解决状态待核实，已有通知不会因此被标为解决。'
      : state.sourceStatus === 'partial' ? '来源只返回部分摘要' + (sources ? '（' + sources + '）' : '') + '，当前列表不是完整快照。' : '';
    coverage.hidden = !coverage.textContent;
    const nextSignature = JSON.stringify([state.items, state.selectedId, waiting, state.enabled, state.loaded]);
    if (signature !== nextSignature) {
      const focused = root.contains(document.activeElement) ? document.activeElement.dataset.inboxFocus : null;
      signature = nextSignature;
      list.replaceChildren(...state.items.map(item => {
        const card = el('article', 'workbench-inbox-card'); card.dataset.inboxId = item.item_id;
        const select = button(item.summary, () => controller.select(item.item_id), 'workbench-inbox-select');
        select.dataset.inboxFocus = item.item_id; select.setAttribute('aria-pressed', String(state.selectedId === item.item_id));
        const meta = el('p', 'workbench-inbox-meta meta', SOURCE_LABELS[item.source_kind] + ' · ' + item.occurred_at);
        const badges = el('div', 'workbench-inbox-badges');
        badges.append(el('span', 'workbench-inbox-read', item.state === 'read' ? '已读' : '未读'),
          el('span', 'workbench-inbox-resolution', item.resolved ? '来源已解决' : '来源未解决'));
        if (item.source_status !== 'ok') badges.append(el('span', 'workbench-inbox-uncertain', item.source_status === 'partial' ? '来源摘要不完整' : '来源状态待核实'));
        card.append(select, meta, badges); return card;
      }));
      if (!state.items.length && !state.busy) {
        const empty = el('empty-state', 'workbench-inbox-empty'); empty.setAttribute('icon', 'layers');
        empty.setAttribute('title', !state.enabled ? '收件箱尚未启用' : state.sourceStatus === 'unavailable' ? '来源暂时不可用' : '当前页没有通知');
        empty.setAttribute('description', '通知范围由当前账号与来源权限决定，空页不代表所有来源都已扫描完成。'); list.append(empty);
      }
      detail.replaceChildren(); detail.hidden = !state.selectedId || !state.enabled;
      if (state.selectedId && state.enabled) {
        const item = state.items.find(row => row.item_id === state.selectedId);
        detail.append(el('h3', null, item ? item.summary : '通知摘要尚未载入'),
          el('p', 'meta', item ? (item.resolved ? '来源已提供解决证据。' : '来源仍未提供解决证据。') + ' 已读标记不会改变此状态。'
            : '此通知不在当前有界页中。打开来源时将重新核对访问权限；可按需加载更多通知。'));
        const actions = el('div', 'workbench-inbox-actions');
        const open = button('打开来源', () => controller.open(state.selectedId)); open.disabled = waiting; open.dataset.inboxFocus = 'open'; actions.append(open);
        if (item && item.state === 'unread') {
          const read = button('标为已读', () => controller.markRead(item.item_id)); read.disabled = waiting; read.dataset.inboxFocus = 'read'; actions.append(read);
        }
        detail.append(actions);
      }
      if (focused) [...root.querySelectorAll('[data-inbox-focus]')].find(node => node.dataset.inboxFocus === focused && !node.disabled)?.focus({preventScroll: true});
    }
    more.hidden = !state.cursor || state.windowFull || !state.enabled || state.sourceStatus === 'unavailable'; more.disabled = waiting;
    options.onChange?.(state);
  }
  const controller = createWorkbenchInboxController({...options, onChange: render});
  const dispose = () => {if (disposed) return; disposed = true; clearTimeout(cooldown); controller.dispose(); root.remove();};
  dispose.mount = () => controller.mount();
  dispose.getState = () => controller.getState();
  dispose.refresh = () => controller.refresh();
  dispose.suspend = () => {clearTimeout(cooldown); controller.suspend();};
  dispose.resume = () => controller.resume();
  dispose.update = next => {options = {...options, ...next}; return controller.update(next);};
  controller.mount();
  return dispose;
}
