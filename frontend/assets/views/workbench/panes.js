import {parseWorkbenchRef, sameWorkbenchRef, workbenchRefKey} from './refs.js';
import {createWorkbenchScope} from './scope.js';
import {createWorkbenchJournal} from './journal.js';
import {createWorkbenchComposer} from './composer.js';
import {createWorkbenchReceiptAdapters} from '../../api/workbench-receipts.js';
import {createWorkbenchSourceReader, mergeWorkbenchEvents} from './reader.js';
import {createNativeReader} from '../agent-chat/live.js';
import {createWorkbenchMuseSource} from './muse-pane.js';
import {MUSE_PROTOCOLS} from '../../api/workbench-muse-contracts.js';
import {createNativeChatService} from '../agent-chat/service.js';
import {createRuntimeInputController} from '../agent-chat/runtime-input.js';
import {createRuntimeInputJournal} from '../agent-chat/runtime-input-journal.js';

const sourceTitle = ref => ref.kind === 'muse' ? 'Muse 会话' : ref.kind === 'native' ? '电脑会话' : '平台对话';

// One instance belongs to the account's one cached Workbench route. Neither a
// source switch nor a route ref creates another pane owner or layout record.
export function createWorkbenchPaneController({api, apiOrigin, account = {}, identitySignal,
  onChange = () => {}, journalOptions = {}, readGate, museEnabled = () => false, activeInterval = 4000, summaryInterval = 30000} = {}) {
  const state = {panes: [], activeRef: null, revoked: false, layoutNotice: '', layoutRevision: 0};
  let disposed = false, suspended = false, generation = 0, bootstrapTask, workspaceJournal,
    activeReader, activeKey = null, layoutWrites = Promise.resolve(), layoutConflict = false;
  const alive = () => !disposed && !state.revoked && !identitySignal?.aborted;
  const current = version => alive() && !suspended && generation === version;
  const publish = () => {if (alive() && !suspended) onChange(state);};
  const paneFor = ref => state.panes.find(pane => sameWorkbenchRef(pane.ref, ref));
  const readsDeferred = ref => ref?.kind !== 'muse' && Date.now() < (readGate?.retryAt?.() || 0);
  function deferAuthorization(error, pane) {
    if (error?.status !== 429) return false;
    readGate?.deferReads?.(error); pane.error = '读取过于频繁，请稍后重试。'; return true;
  }
  const makeJournal = ref => createWorkbenchJournal({...journalOptions,
    scope: createWorkbenchScope({apiOrigin, accountId: account.id || null, ref}), identitySignal, onRevoke: revoke});
  function stopPaneRead(pane) {pane.readTask?.controller.abort(); pane.readTask = null; pane.reading = false;}
  function stopReaders() {
    activeReader?.dispose(); activeReader = null; activeKey = null; backgroundReader.stop();
    for (const pane of state.panes) stopPaneRead(pane);
  }
  function disposePane(pane) {
    pane.closed = true; pane.openController?.abort(); pane.controlReadController?.abort(); stopPaneRead(pane);
    pane.runtime?.dispose(); pane.runtime = null;
    pane.museSource?.dispose(); pane.museSource = null; pane.composer?.dispose(); pane.journal?.dispose();
    pane.handle = null; pane.source = null; pane.events = []; pane.title = ''; pane.position = null; pane.composer = null;
    pane.approvals = []; pane.approvalNotice = '';
  }
  async function authorizePane(pane) {
    if (pane.ref.kind === 'muse') {
      if (museEnabled() !== true) throw Object.assign(new Error('Muse unavailable'), {status: 404});
      pane.museSource?.dispose();
      pane.museSource = createWorkbenchMuseSource({api, ref: pane.ref, identitySignal});
      const opened = await pane.museSource.open({signal: pane.openController.signal});
      return {kind: 'muse', ref: pane.ref, capabilities: opened.capabilities, deepLink: '/muse'};
    }
    return api.openWorkbenchPane(pane.ref, {signal: pane.openController.signal});
  }
  function receiptAdapters(pane) {
    if (pane.ref.kind !== 'muse') return createWorkbenchReceiptAdapters({api, getHandle: () => pane.handle, accountId: account.id, identitySignal});
    // Recovery follows the current authority generation after resume/retry.
    return Object.fromEntries(MUSE_PROTOCOLS.map(protocol => [protocol, {method: 'GET',
      supports: input => pane.museSource?.receipts[protocol].supports(input) === true,
      read: input => pane.museSource.receipts[protocol].read(input)}]));
  }
  function submitPane(pane, operation, options) {
    if (pane.ref.kind !== 'muse') return api.submitWorkbenchPane(pane.handle, operation, options);
    const method = {muse_send_v1: 'send', muse_cancel_v1: 'cancel', muse_decision_v1: 'decide'}[operation.protocol];
    if (!method || !pane.museSource || museEnabled() !== true) throw new Error('Muse unavailable');
    return pane.museSource[method](operation, options);
  }
  async function restorePaneJournal(pane) {
    if (pane.journal && pane.composer) return;
    pane.journal = makeJournal(pane.ref);
    pane.composer = createWorkbenchComposer({ref: pane.ref, journal: pane.journal, identitySignal,
      receipts: receiptAdapters(pane),
      send: (operation, options) => submitPane(pane, operation, options),
      onChange: publish, onAccepted: () => activeReader?.wake({immediate: true})});
    const [position] = await Promise.all([pane.journal.readPosition(), pane.composer.mount()]);
    if (!alive() || pane.closed) return;
    pane.position = position.position; pane.positionRevision = position.revision;
  }
  async function initialRead(pane) {
    if (pane.ref.kind === 'muse') {
      const saved = pane.position?.following === false ? pane.position.pageCursor : null;
      pane.browsingHistory = pane.position?.following === false;
      pane.before = saved || null;
      return readPane(pane, {older: !!saved, reset: true});
    }
    if (pane.position?.following === false && pane.position.cursor && pane.position.cursor !== '0') {
      const cursor = BigInt(pane.position.cursor);
      pane.browsingHistory = true;
      if (pane.ref.kind === 'native') await readPane(pane, {anchorCursor: pane.position.cursor, reset: true});
      else {
        pane.before = String(((cursor + 1n) / 2n + 50n) > BigInt(Number.MAX_SAFE_INTEGER)
          ? BigInt(Number.MAX_SAFE_INTEGER) : (cursor + 1n) / 2n + 50n);
        await readPane(pane, {older: true, reset: true});
      }
    } else await readPane(pane, {reset: true});
  }
  function revoke() {
    if (disposed || state.revoked) return;
    state.revoked = true; generation++; stopReaders();
    const panes = state.panes; state.panes = []; state.activeRef = null; state.layoutNotice = '';
    for (const pane of panes) disposePane(pane);
    workspaceJournal?.dispose(); workspaceJournal = null; onChange(state);
  }
  identitySignal?.addEventListener('abort', revoke, {once: true});
  function persistLayout() {
    layoutWrites = layoutWrites.then(async () => {
      if (!alive() || !workspaceJournal || layoutConflict) return;
      const result = await workspaceJournal.writeLayout({refs: state.panes.map(pane => pane.ref), activeRef: state.activeRef},
        {expectedRevision: state.layoutRevision});
      if (!alive()) return;
      if (Number.isSafeInteger(result.revision)) state.layoutRevision = result.revision;
      if (!result.ok) {
        layoutConflict = result.reason === 'revision_conflict';
        state.layoutNotice = layoutConflict ? '另一标签页已更改布局。本页布局暂存于内存，请重新打开工作台核对。' : '布局仅保留在本页，请在离开前记录需要的会话。';
      } else if (!result.durable) state.layoutNotice = '布局仅保留在本页；浏览器存储不可用或缺少稳定账号标识。';
      else state.layoutNotice = '';
      publish();
    }).catch(() => {if (alive()) {state.layoutNotice = '布局暂时无法保存，本页仍可继续使用。'; publish();}});
    return layoutWrites;
  }
  async function readPane(pane, {summary = false, older = false, reset = false, anchorCursor = null, signal, isCurrent = () => true} = {}) {
    if (!alive() || suspended || pane.closed || !pane.source || pane.readTask) return;
    const version = generation, task = {controller: new AbortController()}; pane.readTask = task;
    const abort = () => task.controller.abort();
    if (signal?.aborted) abort(); else signal?.addEventListener('abort', abort, {once: true});
    const valid = () => current(version) && !pane.closed && pane.readTask === task && !task.controller.signal.aborted && isCurrent();
    pane.reading = !summary; publish();
    try {
      const result = await pane.source.read({summary, older, anchorCursor, cursor: reset ? null : pane.cursor,
        before: older ? pane.before : null, signal: task.controller.signal});
      if (!valid()) return;
      if (pane.ref.kind === 'muse') {
        result.canSend = result.canSend === true && pane.museSource.supports('muse_send_v1');
        result.canControl = result.canControl === true && pane.museSource.supports('muse_cancel_v1') && pane.museSource.supports('muse_decision_v1');
      }
      pane.authorized = true; pane.error = ''; pane.title = result.title || pane.title;
      pane.activityState = result.state; pane.captureNotice = result.captureNotice || '';
      pane.composer?.updateAuthority(pane.browsingHistory ? {canSend: false, deliveryLabel: '正在阅读历史，请返回最新记录后发送。'} : result);
      if (pane.ref.kind === 'native') {
        const capability = pane.browsingHistory ? null : result.runtimeInput;
        if (!pane.runtime) {
          pane.runtime = createRuntimeInputController({sessionId: pane.handle.sourceId, service: createNativeChatService(api), identitySignal,
            journal: createRuntimeInputJournal({...journalOptions, apiOrigin, accountId: account.id || null, sessionId: pane.handle.sourceId, identitySignal}),
            onChange: publish});
          await pane.runtime.mount(capability, result.queueInput);
        } else {pane.runtime.updateAuthority(capability, result.queueInput); await pane.runtime.refresh({signal: task.controller.signal, current: valid});}
        if (!valid()) return;
      }
      if (!summary) {
        const merged = mergeWorkbenchEvents(reset ? [] : pane.events, result.events, {older});
        pane.events = merged.events; pane.bytes = merged.bytes; pane.trimmed ||= merged.trimmed;
        if (!older) pane.cursor = result.cursor ?? pane.events.at(-1)?.cursor ?? pane.cursor;
        if (result.history && (older || reset || pane.before === null)) {
          pane.hasOlder = result.history.hasMore; pane.before = result.history.before;
          if (pane.ref.kind === 'muse') pane.pageCursor = result.pageCursor;
        }
        if (merged.trimmed && !older && pane.events.length && pane.ref.kind !== 'muse') {
          pane.hasOlder = true;
          pane.before = pane.ref.kind === 'native' ? pane.events[0].cursor : String((BigInt(pane.events[0].cursor) + 1n) / 2n);
        }
        pane.loaded = true; pane.eventVersion++;
      }
    } catch (error) {
      if (!valid()) return;
      pane.error = error?.status === 429 ? '读取过于频繁，稍后自动重试。' : '来源暂时无法读取，可重新连接。';
      pane.composer?.updateAuthority({canSend: false});
      pane.runtime?.updateAuthority(null);
      if ([401, 403, 404].includes(error?.status)) {
        pane.runtime?.clearSensitive();
        pane.events = []; pane.eventVersion++; pane.authorized = false;
        pane.title = sourceTitle(pane.ref); pane.captureNotice = ''; pane.activityState = 'unknown';
        pane.error = '来源已无法确认访问权限。请关闭此窗格并从目录重新打开。';
        // Do not replace a failed source with another endpoint or infer write
        // authority from a cached directory capability hint.
      }
      throw error;
    } finally {
      signal?.removeEventListener('abort', abort);
      if (pane.readTask === task) {pane.readTask = null; pane.reading = false; publish();}
    }
  }
  const backgroundReader = createNativeReader({interval: summaryInterval, onError: () => {}, read: async (signal, valid) => {
    for (const pane of [...state.panes]) {
      if (!valid() || !alive() || suspended) return;
      if (!pane.closed && pane.loaded && !sameWorkbenchRef(pane.ref, state.activeRef))
        await readPane(pane, {summary: true, signal, isCurrent: valid});
    }
  }});
  function schedule() {
    if (!alive() || suspended) return;
    backgroundReader.start();
    const pane = state.activeRef && paneFor(state.activeRef), key = pane?.key;
    if (activeKey === key && activeReader && !pane.browsingHistory) return;
    activeReader?.dispose(); activeReader = null; activeKey = null;
    if (!pane?.loaded || pane.closed || pane.browsingHistory) return;
    stopPaneRead(pane); activeKey = key;
    activeReader = createNativeReader({interval: activeInterval, onError: () => {}, read: (signal, valid) =>
      readPane(pane, {summary: pane.browsingHistory, signal, isCurrent: valid})});
    activeReader.start();
  }
  function hideSnapshots() {
    for (const pane of state.panes) {
      if (pane.closed) continue;
      pane.opening = true; pane.authorized = false; pane.error = '';
      pane.museSource?.dispose(); pane.museSource = null; pane.approvals = []; pane.approvalNotice = '';
      pane.handle = null; pane.source = null; pane.events = []; pane.loaded = false; pane.eventVersion++;
      pane.title = sourceTitle(pane.ref); pane.captureNotice = ''; pane.activityState = 'unknown';
      pane.cursor = null; pane.before = null; pane.pageCursor = null; pane.hasOlder = false; pane.browsingHistory = false;
      pane.composer?.updateAuthority({canSend: false});
      pane.runtime?.updateAuthority(null);
    }
  }
  async function open(value, {activate = true, persist = true} = {}) {
    const ref = parseWorkbenchRef(value);
    if (!alive() || suspended) return {ok: false, reason: 'inactive'};
    if (ref.kind === 'muse' && museEnabled() !== true) return {ok: false, reason: 'source_disabled'};
    if (readsDeferred(ref)) return {ok: false, reason: 'cooldown'};
    const existing = paneFor(ref);
    if (existing) {if (activate) await controller.activate(ref); return {ok: true, pane: existing};}
    if (state.panes.length >= 4) return {ok: false, reason: 'pane_limit'};
    const version = generation;
    const pane = {ref, key: workbenchRefKey(ref), title: sourceTitle(ref),
      events: [], bytes: 0, eventVersion: 0, cursor: null, before: null, pageCursor: null, hasOlder: false, approvals: [],
      loaded: false, opening: true, authorized: false, reading: false, browsingHistory: false,
      error: '', trimmed: false, position: null, positionRevision: 0, positionWrites: Promise.resolve(),
      closed: false, openController: new AbortController()};
    state.panes.push(pane);
    if (activate || !state.activeRef) state.activeRef = ref;
    publish();
    try {
      const handle = await authorizePane(pane);
      if (!current(version) || pane.closed) return {ok: false, reason: 'inactive'};
      pane.handle = handle; pane.source = createWorkbenchSourceReader(api, handle, {museSource: pane.museSource});
      await restorePaneJournal(pane);
      if (!current(version) || pane.closed) return {ok: false, reason: 'inactive'};
      await initialRead(pane);
      if (!current(version) || pane.closed) return {ok: false, reason: 'inactive'};
      pane.opening = false;
      if (persist) await persistLayout();
      schedule(); publish(); return {ok: true, pane};
    } catch (error) {
      if (!current(version) || pane.closed) return {ok: false, reason: 'inactive'};
      pane.opening = false; pane.authorized = false;
      deferAuthorization(error, pane);
      pane.error ||= '暂时无法打开来源，请关闭后从目录重试。';
      if (persist) await persistLayout(); publish(); return {ok: false, reason: 'source_unavailable'};
    }
  }
  const controller = {
    getState: () => state,
    bootstrap(value) {
      if (bootstrapTask) return bootstrapTask;
      const ref = parseWorkbenchRef(value);
      bootstrapTask = (async () => {
        if (!alive()) return;
        workspaceJournal = makeJournal(ref);
        const layout = await workspaceJournal.readLayout();
        if (!alive()) return;
        state.layoutRevision = layout.revision;
        if (!layout.durable) state.layoutNotice = '布局仅保留在本页；浏览器存储不可用或缺少稳定账号标识。';
        // The journal's layout key is account-only. The seed ref is merely a
        // validated way to acquire that journal and never creates a new key.
        for (const saved of layout.refs) {
          if (!alive() || suspended) return;
          await open(saved, {activate: false, persist: false});
        }
        if (layout.activeRef && paneFor(layout.activeRef)) state.activeRef = layout.activeRef;
        schedule(); publish();
      })();
      return bootstrapTask;
    },
    open,
    async activate(value) {
      if (!alive() || suspended) return;
      const pane = paneFor(parseWorkbenchRef(value)); if (!pane) return;
      state.activeRef = pane.ref; schedule(); publish(); await persistLayout();
    },
    async close(value) {
      if (!alive()) return;
      const pane = paneFor(parseWorkbenchRef(value)); if (!pane) return;
      const index = state.panes.indexOf(pane); state.panes.splice(index, 1);
      if (state.activeRef && sameWorkbenchRef(state.activeRef, pane.ref)) state.activeRef = state.panes[Math.min(index, state.panes.length - 1)]?.ref || null;
      disposePane(pane); schedule(); publish(); await persistLayout();
    },
    async older(value) {
      const pane = paneFor(parseWorkbenchRef(value));
      if (!alive() || suspended || !pane?.loaded || !pane.hasOlder || pane.reading || !sameWorkbenchRef(pane.ref, state.activeRef)) return;
      activeReader?.dispose(); activeReader = null; activeKey = null; stopPaneRead(pane); pane.browsingHistory = true;
      pane.composer?.updateAuthority({canSend: false, deliveryLabel: '正在阅读历史，请返回最新记录后发送。'});
      pane.runtime?.updateAuthority(null);
      try {await readPane(pane, {older: true});} catch (_) {} finally {schedule(); publish();}
    },
    async latest(value) {
      const pane = paneFor(parseWorkbenchRef(value));
      if (!alive() || suspended || !pane?.source || !sameWorkbenchRef(pane.ref, state.activeRef)) return;
      activeReader?.dispose(); activeReader = null; activeKey = null; stopPaneRead(pane); pane.browsingHistory = false;
      try {await readPane(pane, {reset: true});} catch (_) {} finally {schedule(); publish();}
    },
    async retry(value) {
      const pane = paneFor(parseWorkbenchRef(value));
      if (!alive() || suspended || readsDeferred(pane?.ref) || !pane || pane.opening || pane.reading || !sameWorkbenchRef(pane.ref, state.activeRef)) return;
      if (pane.loaded && pane.authorized && activeReader) {activeReader.wake({immediate: true}); return;}
      const version = generation;
      pane.opening = true; pane.authorized = false; pane.error = ''; pane.openController = new AbortController();
      pane.composer?.updateAuthority({canSend: false}); publish();
      try {
        const handle = await authorizePane(pane);
        if (!current(version) || pane.closed) return;
        pane.handle = handle; pane.source = createWorkbenchSourceReader(api, handle, {museSource: pane.museSource});
        await restorePaneJournal(pane); await pane.composer?.resume(); await initialRead(pane);
      } catch (error) {
        if (current(version) && !pane.closed && !deferAuthorization(error, pane)) pane.error = '暂时无法重新核对来源，请稍后重试。';
      } finally {
        if (current(version) && !pane.closed) {pane.opening = false; schedule(); publish();}
      }
    },
    async approvals(value) {
      const pane = paneFor(parseWorkbenchRef(value));
      if (!alive() || suspended || pane?.ref.kind !== 'muse' || !pane.authorized || !pane.museSource ||
          !sameWorkbenchRef(pane.ref, state.activeRef) || pane.controlReadController || museEnabled() !== true) return;
      const version = generation, task = new AbortController(); pane.controlReadController = task;
      pane.approvalNotice = '正在只读核对待审批事项…'; publish();
      try {
        const result = await pane.museSource.approvals({signal: task.signal});
        if (!current(version) || pane.closed || task.signal.aborted) return;
        pane.approvals = result.items;
        pane.approvalNotice = result.items.length ? '仅显示来源公开的待审批事项。每次决定均需显式点击。' : '来源当前未返回待审批事项。';
      } catch (_) {
        if (current(version) && !pane.closed && !task.signal.aborted) {pane.approvals = []; pane.approvalNotice = '审批事项暂时无法核对，请稍后重试。';}
      } finally {
        if (pane.controlReadController === task) {pane.controlReadController = null; publish();}
      }
    },
    setPosition(value, position) {
      const pane = paneFor(parseWorkbenchRef(value)); if (!alive() || !pane?.journal || pane.closed) return Promise.resolve();
      if (pane.ref.kind === 'muse') position = {...position, pageCursor: pane.pageCursor};
      pane.position = {...position};
      pane.positionWrites = pane.positionWrites.then(async () => {
        if (!alive() || pane.closed || pane.positionConflict) return;
        const result = await pane.journal.writePosition(position, {expectedRevision: pane.positionRevision});
        if (!alive() || pane.closed) return;
        if (Number.isSafeInteger(result.revision)) pane.positionRevision = result.revision;
        if (result.reason === 'revision_conflict') pane.positionConflict = true;
      }).catch(() => {});
      return pane.positionWrites;
    },
    suspend() {
      if (disposed || suspended) return;
      suspended = true; generation++; stopReaders();
      for (const pane of state.panes) {pane.runtime?.suspend();pane.openController?.abort(); pane.controlReadController?.abort(); pane.museSource?.dispose(); pane.museSource = null; pane.composer?.suspend();}
    },
    // The cached page may be made visible before independent discoveries finish.
    // Clear the old identity's visible authority synchronously, without reads.
    invalidateAuthority() {if (!alive()) return; hideSnapshots(); onChange(state);},
    async resume() {
      if (!alive()) return;
      suspended = false;
      const version = generation;
      // The cached route is visible again before asynchronous source checks
      // finish. Hide every stale snapshot and composer synchronously, rather
      // than leaving later panes readable while the first source reopens.
      hideSnapshots();
      publish();
      for (const pane of state.panes) {
        if (pane.closed) continue;
        if (readsDeferred(pane.ref)) {pane.opening = false; pane.error = '读取过于频繁，请稍后重试。'; continue;}
        pane.openController = new AbortController(); pane.opening = true; pane.error = '';
        try {
          const handle = await authorizePane(pane);
          if (!current(version) || pane.closed) return;
          pane.handle = handle; pane.source = createWorkbenchSourceReader(api, handle, {museSource: pane.museSource});
          await restorePaneJournal(pane);
          pane.runtime?.resume(); await pane.composer?.resume();
          await initialRead(pane);
        } catch (error) {
          if (!current(version) || pane.closed) return;
          pane.authorized = false; pane.events = []; pane.eventVersion++;
          pane.error = [401, 403, 404].includes(error?.status)
            ? '来源已无法确认访问权限。请关闭此窗格并从目录重新打开。'
            : '重新核对来源失败，记录已隐藏。可重新连接。';
          deferAuthorization(error, pane);
          pane.composer?.updateAuthority({canSend: false});
        } finally {if (current(version)) pane.opening = false;}
      }
      schedule(); publish();
    },
    dispose() {
      if (disposed) return;
      disposed = true; generation++; stopReaders(); backgroundReader.dispose();
      for (const pane of state.panes) disposePane(pane);
      state.panes = []; state.activeRef = null; workspaceJournal?.dispose(); workspaceJournal = null;
      identitySignal?.removeEventListener('abort', revoke);
    },
  };
  if (identitySignal?.aborted) revoke();
  return controller;
}
