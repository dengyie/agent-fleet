import {uiIcon, pagePath} from '../routes.js';
import {conversationTargets} from './conversation-target.js';
import {nativeChatPath} from './agent-chat/paths.js';
import {el, button, link, errorText} from './agent-chat/dom.js';
import {sessionTitle, agentName, AGENT_LABELS} from './agent-chat/state.js';
import {sessionControls, sessionProvenance} from '../ui/session-capabilities.js';
import {readSessionDirectory} from './agent-chat/directory.js';
import {createLaunchGuide} from './agent-chat/launch-guide.js';

export function mountSessions(target, {api, store, machine: initialMachine, capability: initialCapability = '', identitySignal, onFilterChange}) {
  let disposed = false, suspended = false, generation = 0, controller, rows = [];
  const metadataController = new AbortController();
  let cursor = null, hasMore = false, busy = true, interrupted = false, readError = null, retryAppend = false;
  const root = el('div', 'native-directory'); target.replaceChildren(root);
  root.append(conversationTargets('sessions'));
  const heading = el('header', 'native-directory-heading'), copy = el('div');
  copy.append(el('h1', null, '电脑上的 Agent 会话'), el('p', 'meta', '从已同步的会话中查看记录，按当前权限继续工作。'));
  heading.append(copy, link('新建电脑对话', nativeChatPath(), 'button-primary')); root.append(heading);
  const overview = el('section', 'native-directory-overview');
  const overviewHeading = el('div', 'native-directory-overview-heading');
  const overviewCopy = el('div');
  overviewCopy.append(el('strong', null, '会话概览'), el('span', 'meta', '按节点和状态查看当前已载入记录'));
  overviewHeading.append(overviewCopy);
  const overviewMachines = el('div', 'native-directory-machine-list');
  overview.append(overviewHeading, el('div', 'native-directory-summary'), overviewMachines);
  root.append(overview);
  root.append(createLaunchGuide());
  const filters = el('div', 'native-directory-filters');
  const machine = el('select'), family = el('select'), capability = el('status-count-tabs', 'native-capability-tabs'), search = el('input');
  machine.setAttribute('aria-label', '筛选电脑'); family.setAttribute('aria-label', '筛选 Agent');
  search.type = 'search'; search.placeholder = '筛选会话名、节点、Agent 或模型'; search.setAttribute('aria-label', '筛选已载入会话');
  function option(select, value, text) { const row = el('option', null, text); row.value = value; select.append(row); }
  option(machine, '', '全部电脑'); option(family, '', '全部 Agent');
  if (initialMachine) { option(machine, initialMachine, initialMachine); machine.value = initialMachine; }
  capability.setAttribute('aria-label', '筛选会话能力');
  capability.tabs = [{id:'all',label:'全部会话'}, {id:'message',label:'可继续对话'}, {id:'control',label:'可控制'}, {id:'read',label:'仅可阅读'}];
  capability.value = ['message','control','read'].includes(initialCapability) ? initialCapability : 'all';
  const currentCapability = () => capability.value === 'all' ? '' : capability.value;
  root.append(capability);
  const scope = el('p', 'native-directory-scope meta');
  root.append(scope);
  const refresh = button('刷新', load); refresh.prepend(uiIcon('refresh', {size: 14}));
  const node = link('节点与活动实例', '#'); node.hidden = true;
  filters.append(machine, family, search, refresh, link('搜索消息正文', pagePath('session-search')), node); root.append(filters);
  const status = el('p', 'native-directory-status meta'); status.setAttribute('role', 'status');
  const list = el('div', 'native-session-list'); list.setAttribute('aria-label', '电脑会话列表'); root.append(status, list);
  const more = button('加载更多会话', () => load(true)); more.hidden = true; root.append(more);
  function paintOverview() {
    const summary = overview.querySelector('.native-directory-summary');
    const active = rows.filter(row => ['running', 'starting', 'queued', 'busy'].includes(row.current_state)).length;
    const actionable = rows.filter(row => row.message_delivery?.available === true).length;
    const machines = new Map();
    for (const row of rows) {
      const key = row.machine_id || '未命名节点';
      const entry = machines.get(key) || {count: 0, active: 0};
      entry.count += 1;
      if (['running', 'starting', 'queued', 'busy'].includes(row.current_state)) entry.active += 1;
      machines.set(key, entry);
    }
    const metric = (label, value, tone = '') => {
      const card = el('div', 'native-directory-metric' + (tone ? ' ' + tone : ''));
      card.append(el('span', 'meta', label), el('strong', null, String(value)));
      return card;
    };
    summary.replaceChildren(metric('已载入', rows.length), metric('运行中', active, active ? 'is-active' : ''), metric('可继续', actionable, actionable ? 'is-actionable' : ''), metric('节点', machines.size));
    overviewMachines.replaceChildren();
    [...machines.entries()].sort((a, b) => b[1].active - a[1].active || a[0].localeCompare(b[0])).slice(0, 8).forEach(([name, value]) => {
      const chip = el('span', 'native-directory-machine');
      chip.append(el('span', 'native-directory-machine-dot' + (value.active ? ' is-active' : '')), el('strong', null, name), el('small', null, `${value.count} 个会话`));
      overviewMachines.append(chip);
    });
    overview.hidden = !rows.length && !busy;
  }
  function paint() {
    if (disposed) return;
    paintOverview();
    more.hidden = !hasMore || !!readError || !rows.length; more.disabled = busy;
    more.textContent = busy ? '正在加载…' : '加载更多会话';
    scope.textContent = currentCapability() === 'message' ? '查找当前可发送消息的原会话。只读历史副本不会替代原会话。'
      : currentCapability() === 'control' ? '查找当前有可用控制操作的会话。具体操作以打开后的工作面板为准。'
      : currentCapability() === 'read' ? '查看当前仅可阅读的记录，包括从电脑同步的原生历史。'
      : '从所有已同步记录中选择，或切换到可继续对话查找原会话。';
    if (busy && !rows.length) {
      list.replaceChildren(...Array.from({length:4}, () => el('div', 'native-session-skeleton'))); return;
    }
    list.replaceChildren();
    const query = search.value.trim().toLocaleLowerCase();
    // The server already filtered by current authority. Telemetry may arrive
    // later and must never hide an authoritative match from the directory.
    const visible = rows.filter(row => (!family.value || row.agent_family === family.value) &&
      [row.machine_id, row.agent_family, row.session_id, row.native_title,
        row.title_preview, row.provider, row.model].join(' ').toLocaleLowerCase().includes(query));
    for (const row of visible) {
      const card = link('', nativeChatPath({sessionId: row.session_id}), 'native-session-card');
      const glyph = el('span', 'native-session-glyph'); glyph.append(uiIcon('code', {size: 18}));
      const text = el('div', 'native-session-copy');
      text.append(el('strong', null, sessionTitle(row)), el('span', 'meta',
        (row.native_title ? '原生会话名' : row.title_preview ? '首条用户消息' : '未提供会话名') + ' · ' + row.session_id));
      const client = [row.machine_id, agentName(row.agent_family), row.adapter, row.client_version].filter(Boolean).join(' · ');
      const model = [row.provider, row.model].filter(Boolean).join(' / ');
      if (client || model) text.append(el('span', 'meta', [client, model].filter(Boolean).join(' · ')));
      const provenance = sessionProvenance(row);
      if (provenance.origin) text.append(el('span', 'native-session-provenance meta',
        [provenance.origin, provenance.identity].filter(Boolean).join(' · ')));
      const time = row.updated_at || row.started_at;
      if (time && Number.isFinite(Date.parse(time))) text.append(el('time', 'meta', '最近同步 ' + new Date(time).toLocaleString()));
      const state = el('div', 'native-session-state');
      state.append(el('span', 'native-session-state-label', AGENT_LABELS[row.current_state] || '历史记录'));
      const controls = sessionControls(row), canSend = row.message_delivery?.available === true;
      const access = el('span', 'native-session-access', canSend ? '继续对话' : controls.canControl ? '阅读与控制' : '仅可阅读');
      access.dataset.capability = canSend ? 'message' : controls.canControl ? 'control' : 'read';
      state.append(access, uiIcon('chevron-right', {size: 15}));
      if (controls.deliveryLabel) state.append(el('span', 'native-session-delivery meta', controls.deliveryLabel));
      card.append(glyph, text, state); list.append(card);
    }
    if (readError || !visible.length) {
      const empty = el('empty-state', 'native-directory-empty');
      let title, description, action, recover;
      if (readError) {
        title = '会话读取失败'; description = errorText(readError) + (rows.length ? ' 已载入的会话已保留。' : ' 请重试读取原目录。');
        action = '重试读取'; recover = () => load(retryAppend);
      } else if (rows.length) {
        title = '没有匹配的已载入会话'; description = 'Agent 和关键词只筛选已载入记录。' + (hasMore ? '可以继续加载后续目录，或清除筛选。' : '试试清除筛选条件。');
        action = '清除本地筛选'; recover = () => { search.value = ''; family.value = ''; paint(); search.focus(); };
      } else if (hasMore) {
        title = '还有会话等待查找'; description = '本批目录暂未匹配到当前能力。后面还有记录，可以继续查找原会话。';
        action = '继续查找会话'; recover = () => load(true);
      } else if (currentCapability()) {
        title = '没有符合当前能力的会话'; description = '已查到目录末尾。可查看全部记录，或在节点恢复后刷新当前权限。';
        action = '查看全部会话'; recover = () => { capability.value = 'all'; resetDirectory(); };
      } else {
        title = '尚未同步到可读会话'; description = '连接电脑并开启会话采集后，记录会出现在这里。';
        action = '刷新会话'; recover = () => load();
      }
      empty.setAttribute('icon', readError ? 'circle-x' : 'layers');
      empty.setAttribute('title', title); empty.setAttribute('description', description); empty.setAttribute('action-label', action);
      empty.addEventListener('action', recover); list.append(empty);
      if (machine.value && !readError && !visible.length) list.append(link('查看节点连接与活动实例', pagePath('machine', machine.value), 'native-directory-node-link'));
    }
  }
  async function load(append = false) {
    if (disposed || suspended) return;
    append = append === true;
    if (append && (busy || !hasMore)) return;
    const request = ++generation; controller?.abort(); controller = new AbortController();
    const requestedCursor = append ? cursor : null;
    const requestedCapability = currentCapability(), requestedMachine = machine.value;
    busy = true; readError = null; retryAppend = append; more.disabled = true;
    refresh.disabled = true; list.setAttribute('aria-busy', 'true'); status.textContent = '正在读取已同步会话…';
    node.hidden = !machine.value; if (machine.value) node.href = pagePath('machine', machine.value);
    paint();
    try {
      const result = await readSessionDirectory(api, {machine: requestedMachine, capability: requestedCapability,
        cursor: requestedCursor, signal: controller.signal}, pages => {
        if (!disposed && !suspended && request === generation && requestedCapability) status.textContent = '正在查找符合当前能力的会话… 已读取 ' + pages + ' 批目录。';
      });
      if (disposed || suspended || request !== generation) return;
      rows = [...new Map([...(append ? rows : []), ...result.sessions].map(row => [row.session_id, row])).values()];
      cursor = result.next_cursor; hasMore = result.has_more;
      const selected = family.value; family.replaceChildren(); option(family, '', '全部 Agent');
      for (const value of [...new Set(rows.map(row => row.agent_family).filter(Boolean))].sort()) option(family, value, value);
      family.value = [...family.options].some(row => row.value === selected) ? selected : '';
      status.textContent = '已载入 ' + rows.length + ' 条会话' + (hasMore ? '，可继续加载。' : '，已到目录末尾。') + '能力筛选会查询后续目录；Agent 和文本筛选仅作用于已载入记录。刷新可查看新同步会话。';
      paint();
    } catch (error) {
      if (disposed || suspended || request !== generation) return;
      readError = error; status.textContent = '读取失败：' + errorText(error);
    } finally {
      if (!disposed && request === generation) { busy = false; refresh.disabled = false; list.setAttribute('aria-busy', 'false'); paint(); }
    }
  }
  async function initialize() {
    try {
      const result = store.getState().status || await api.getStatus({signal: metadataController.signal});
      if (disposed) return;
      for (const row of result.machines) {
        const existing = [...machine.options].find(item => item.value === row.machine);
        const label = [row.machine, row.system?.platform].filter(Boolean).join(' · ');
        if (existing) existing.textContent = label; else option(machine, row.machine, label);
      }
      paint();
    } catch (_) { /* Directory is independently available when telemetry fails. */ }
  }
  function resetDirectory() {
    onFilterChange?.({machine: machine.value, capability: currentCapability()});
    rows = []; cursor = null; hasMore = false; more.hidden = true; load();
  }
  machine.addEventListener('change', resetDirectory); family.addEventListener('change', paint); capability.addEventListener('change', resetDirectory); search.addEventListener('input', paint);
  const dispose = () => { if (disposed) return; disposed = true; generation++; controller?.abort(); metadataController.abort(); identitySignal?.removeEventListener('abort', dispose); };
  dispose.suspend = () => {
    suspended = true; interrupted = busy; generation++; controller?.abort(); busy = false;
    refresh.disabled = false; list.setAttribute('aria-busy', 'false');
  };
  dispose.resume = () => {
    suspended = false;
    // Loaded pages form one server snapshot. Returning or focusing must not
    // discard later-page matches; only an explicit refresh starts over.
    if (interrupted) { interrupted = false; load(retryAppend); }
    else paint();
  };
  identitySignal?.addEventListener('abort', dispose, {once: true}); initialize(); load(); return dispose;
}
