import {parseMuseCapabilities, parseMuseAccounts, parseMuseCatalog, parseMuseRefresh, museTokenDigest} from '../../api/workbench-muse-contracts.js';

// W5 discovers independently from W1. Lifecycle reads only the local catalog;
// upstream refresh is a separate, explicit user action and has no timer.
export function createWorkbenchMuseDirectory({api, identitySignal, onChange = () => {}} = {}) {
  const state = {enabled: false, accounts: [], accountRef: null, items: [], cursor: null,
    sourceStatus: 'unknown', refreshedAt: null, busy: false, error: '', retryAt: 0};
  let disposed = false, suspended = false, generation = 0, requestController;
  const alive = () => !disposed && !suspended && !identitySignal?.aborted;
  const current = version => alive() && version === generation;
  const publish = () => {if (alive()) onChange(state);};
  function clear() {Object.assign(state, {enabled: false, accounts: [], accountRef: null, items: [], cursor: null, sourceStatus: 'unknown', refreshedAt: null});}
  function stop() {generation++; requestController?.abort(); requestController = null; state.busy = false;}
  function fail(error) {
    if ([401, 403, 404].includes(error?.status)) clear();
    if (error?.status === 429) state.retryAt = Math.max(state.retryAt, Date.now() + (error.retryAfter || 5) * 1000);
    state.error = error?.status === 429 ? 'Muse 读取过于频繁，请稍后重试。' : 'Muse 目录暂时无法核对，可重新读取本地目录。';
  }
  function show(page, append = false) {
    const items = append ? [...state.items, ...page.items] : page.items;
    if (items.length > 200 || new Set(items.map(row => row.ref.id)).size !== items.length) throw new Error('invalid_muse_catalog');
    Object.assign(state, {items, cursor: page.next_cursor, sourceStatus: page.source_status, refreshedAt: page.refreshed_at});
  }
  async function task(action) {
    if (!alive() || state.busy || Date.now() < state.retryAt) return;
    const version = generation, controller = new AbortController(); requestController = controller;
    state.busy = true; state.error = ''; publish();
    try {await action(controller.signal, () => current(version));}
    catch (error) {if (current(version)) fail(error);}
    finally {if (current(version)) {requestController = null; state.busy = false; publish();}}
  }
  async function catalog(signal, valid, append = false) {
    const cursor = append ? state.cursor : null;
    const page = parseMuseCatalog(await api.listWorkbenchMuseCatalog({accountRef: state.accountRef, limit: 16, cursor, signal}));
    if (!valid()) return;
    if (cursor !== null && page.next_cursor === cursor) throw new Error('invalid_muse_catalog_cursor');
    show(page, append);
  }
  const discover = () => task(async (signal, valid) => {
    clear();
    if (typeof api?.getWorkbenchMuseCapabilities !== 'function') return;
    const capability = parseMuseCapabilities(await api.getWorkbenchMuseCapabilities({signal}));
    if (!valid() || !capability.enabled) return;
    const result = parseMuseAccounts(await api.listWorkbenchMuseAccounts({signal}));
    if (!valid()) return;
    Object.assign(state, {enabled: true, accounts: result.accounts, accountRef: result.accounts[0]?.account_ref || null});
    if (state.accountRef) await catalog(signal, valid);
  });
  const revoke = () => {stop(); clear(); state.error = ''; onChange(state);};
  identitySignal?.addEventListener('abort', revoke, {once: true});
  return {
    getState: () => state,
    mount: discover,
    reload: () => state.enabled && state.accountRef ? task((signal, valid) => catalog(signal, valid)) : discover(),
    more: () => state.enabled && state.accountRef && state.cursor && state.items.length < 200
      ? task((signal, valid) => catalog(signal, valid, true)) : Promise.resolve(),
    async setAccount(accountRef) {
      if (!alive() || !state.accounts.some(row => row.account_ref === accountRef) || accountRef === state.accountRef) return;
      stop(); Object.assign(state, {accountRef, items: [], cursor: null, sourceStatus: 'unknown', refreshedAt: null});
      return task((signal, valid) => catalog(signal, valid));
    },
    refresh: () => state.enabled && state.accountRef ? task(async (signal, valid) => {
      const body = Object.freeze({schema_version: 1, account_ref: state.accountRef, request_id: globalThis.crypto.randomUUID()});
      const expected = await museTokenDigest(body.request_id);
      if (!valid()) return;
      const result = parseMuseRefresh(await api.refreshWorkbenchMuseCatalog(body, {signal}));
      if (!valid()) return;
      if (result.request_id_digest !== expected) throw new Error('mismatched_muse_refresh');
      show(result.catalog);
    }) : Promise.resolve(),
    suspend() {if (disposed) return; suspended = true; stop(); state.enabled = false;},
    async resume() {if (disposed || identitySignal?.aborted) return; suspended = false; return discover();},
    dispose() {if (disposed) return; stop(); clear(); disposed = true; identitySignal?.removeEventListener('abort', revoke);},
  };
}
