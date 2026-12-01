import {uiIcon, navigatePage} from '../routes.js';
import {el, button, link} from './agent-chat/dom.js';
import {createWorkbenchDirectoryController} from './workbench/directory.js';
import '../ui/EmptyState.js';

const SOURCE_LABELS = {platform: '平台对话', native: '电脑会话'};
const ACTIVITY_LABELS = {running: '运行中', idle: '空闲', unknown: '活动待确认'};

export function mountWorkbench(target, {api, identitySignal, kind = 'platform', ref = null, onFilterChange = () => {}}) {
  let disposed = false, suspended = false, retryTimer = null;
  const root = el('div', 'native-directory workbench-directory'); target.replaceChildren(root);
  const filters = el('div', 'native-directory-filters'), source = el('select');
  source.setAttribute('aria-label', '工作台会话来源');
  const refresh = button('刷新目录', () => controller.refresh()); refresh.prepend(uiIcon('refresh', {size: 14}));
  filters.append(source, refresh); root.append(filters);
  const summary = el('p', 'native-directory-scope meta');
  const status = el('p', 'native-directory-status meta'); status.setAttribute('role', 'status');
  const list = el('div', 'native-session-list'); list.setAttribute('aria-label', '工作台会话目录');
  const more = button('加载更多会话', () => controller.more()); more.hidden = true;
  root.append(summary, status, list, more);
  function render(state) {
    if (disposed || suspended) return;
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
          event.preventDefault(); controller.open(row.ref);
        });
        return card;
      }));
    }
    more.hidden = !state.cursor || state.windowFull || state.sourceStatus === 'unavailable';
    more.disabled = state.busy || Date.now() < state.retryAt;
  }
  const controller = createWorkbenchDirectoryController({api, identitySignal, initialKind: kind,
    onChange: render, onOpen: path => navigatePage(path)});
  source.addEventListener('change', () => {
    const nextKind = source.value;
    controller.setKind(nextKind);
    if (!disposed && !suspended) onFilterChange({kind: nextKind, ref: null});
  });
  controller.mount().then(() => {if (!disposed && ref) controller.open({kind, id: ref});});
  const visibility = () => {
    if (disposed || suspended) return;
    if (document.hidden) controller.suspend(); else controller.resume();
  };
  document.addEventListener('visibilitychange', visibility);
  const dispose = () => {if (disposed) return; disposed = true; clearTimeout(retryTimer); controller.dispose(); document.removeEventListener('visibilitychange', visibility);};
  dispose.suspend = () => {suspended = true; clearTimeout(retryTimer); controller.suspend();};
  dispose.resume = () => {suspended = false; if (!document.hidden) controller.resume();};
  return dispose;
}
