// A directory snapshot is a bounded read projection. Opening a card rechecks
// source authority; recovery and lifecycle changes never submit business work.
const KINDS = ['platform', 'native'];
const emptyPage = () => ({items: [], cursor: null, loaded: false, sourceStatus: 'unknown', partialSources: [], windowFull: false});
export function createWorkbenchDirectoryController({api, initialKind = 'platform', identitySignal,
  onChange = () => {}, onOpen = () => {}}) {
  const pages = new Map();
  const state = {enabled: null, inboxEnabled: false, kinds: [], kind: KINDS.includes(initialKind) ? initialKind : 'platform',
    ...emptyPage(), busy: false, opening: false, error: '', retryAt: 0};
  const aborters = new Set();
  let disposed = false, suspended = false, generation = 0;
  const current = version => !disposed && !suspended && generation === version && !identitySignal?.aborted;
  const publish = () => { if (!disposed && !suspended) onChange(state); };
  function stop() { generation++; aborters.forEach(controller => controller.abort()); aborters.clear(); state.busy = false; state.opening = false; }
  function request() { const controller = new AbortController(); aborters.add(controller); return controller; }
  function page() { if (!pages.has(state.kind)) pages.set(state.kind, emptyPage()); return pages.get(state.kind); }
  function display() { Object.assign(state, page()); }
  function failure(error) {
    if (error?.status === 429) state.retryAt = Math.max(state.retryAt, Date.now() + (error.retryAfter || 5) * 1000);
    if ([401, 403].includes(error?.status)) { pages.clear(); Object.assign(state, emptyPage()); state.inboxEnabled = false; }
    state.error = error?.status === 404 ? '工作台尚未启用。' : error?.status === 403
      ? '当前账号已无法访问此来源，请重新验证账号。' : error?.status === 429
        ? '读取过于频繁，请稍后重试。' : '工作台暂时无法读取，请重试原目录。';
  }
  async function load(append = false) {
    if (disposed || suspended || state.busy || !state.kinds.includes(state.kind) || Date.now() < state.retryAt) return;
    const cached = page();
    if (append && (!cached.cursor || cached.windowFull)) return;
    const version = generation, kind = state.kind, controller = request();
    const cursor = append ? cached.cursor : null;
    state.busy = true; state.error = ''; publish();
    try {
      const result = await api.listWorkbenchSessions({kind, limit: 50, cursor, signal: controller.signal});
      if (!current(version) || state.kind !== kind) return;
      if (result.items.length > 50 || cursor && result.next_cursor === cursor) throw new Error('invalid_directory_page');
      const items = append ? [...cached.items, ...result.items] : result.items;
      if (items.length > 500 || new Set(items.map(row => row.ref.id)).size !== items.length) throw new Error('invalid_directory_page');
      Object.assign(cached, {items, cursor: result.next_cursor, loaded: true, sourceStatus: result.source_status,
        partialSources: result.partial_sources, windowFull: items.length >= 500 && result.next_cursor !== null});
      display();
      // A successful list can have started before a concurrent open was
      // throttled. Only time, not that older response, expires its deadline.
      if (state.retryAt <= Date.now()) state.retryAt = 0;
    } catch (error) { if (current(version)) failure(error); }
    finally { aborters.delete(controller); if (current(version)) {state.busy = false; publish();} }
  }
  async function discover() {
    if (disposed || suspended || state.busy || Date.now() < state.retryAt) return;
    const version = generation, controller = request(); state.busy = true; state.inboxEnabled = false; publish();
    try {
      const result = await api.getWorkbenchCapabilities({signal: controller.signal});
      if (!current(version)) return;
      state.enabled = result.enabled; state.inboxEnabled = result.inbox_enabled === true; state.kinds = result.allowed_source_kinds;
      for (const kind of pages.keys()) if (!state.kinds.includes(kind)) pages.delete(kind);
      if (!state.kinds.includes(state.kind)) state.kind = state.kinds[0] || 'platform';
      display(); state.error = '';
    } catch (error) {
      if (!current(version)) return;
      state.inboxEnabled = false;
      if (error?.status === 404) {state.enabled = false; state.kinds = []; pages.clear(); Object.assign(state, emptyPage());}
      failure(error);
    } finally { aborters.delete(controller); if (current(version)) {state.busy = false; publish();} }
    if (current(version) && state.kinds.includes(state.kind) && !page().loaded) await load();
  }
  const revoke = () => {stop(); pages.clear(); Object.assign(state, emptyPage(), {enabled: false, inboxEnabled: false, kinds: [], error: ''}); publish(); disposed = true;};
  identitySignal?.addEventListener('abort', revoke, {once: true});
  return {
    getState: () => state,
    // Pane source authorization shares this directory's monotonic cooldown.
    // Its late success cannot clear a newer source's Retry-After deadline.
    deferReads(error) {
      if (disposed || identitySignal?.aborted || error?.status !== 429) return state.retryAt;
      failure(error); publish(); return state.retryAt;
    },
    mount: discover,
    more: () => load(true),
    async refresh() { if (disposed || suspended) return; stop(); if (state.enabled === null || state.enabled === false || !state.kinds.length) await discover(); else await load(); },
    async setKind(kind) {
      if (disposed || suspended || !state.kinds.includes(kind) || kind === state.kind) return;
      stop(); state.kind = kind; state.error = ''; display(); publish(); if (!page().loaded) await load();
    },
    async open(ref) {
      if (disposed || suspended || state.opening || !ref || !state.kinds.includes(ref.kind) || Date.now() < state.retryAt) return;
      const version = generation, controller = request(); state.opening = true; state.error = ''; publish();
      try {const result = await api.openWorkbenchSession(ref, {signal: controller.signal}); if (current(version)) onOpen(result.deep_link);}
      catch (error) {if (current(version)) failure(error);}
      finally {aborters.delete(controller); if (current(version)) {state.opening = false; publish();}}
    },
    suspend() {if (disposed) return; suspended = true; stop();},
    async resume() {if (disposed || identitySignal?.aborted) return; suspended = false; await discover();},
    dispose() {if (disposed) return; stop(); disposed = true; pages.clear(); identitySignal?.removeEventListener('abort', revoke);},
  };
}
