import {parseWorkbenchRef} from './refs.js';

const listeners = new Map();
const markerKey = key => JSON.stringify(['fleet-workbench-lifetime-v1', key]);
const defaultStorage = () => {try {return globalThis.localStorage;} catch (_) {return null;}};
const uuid = () => globalThis.crypto.randomUUID();
const object = value => value !== null && typeof value === 'object' && !Array.isArray(value);
function invalid() {const error = new Error('invalid_workbench_scope'); error.code = 'invalid_workbench_scope'; throw error;}

export function workbenchJournalOrigin(apiOrigin) {
  if (typeof apiOrigin !== 'string' || !apiOrigin || apiOrigin.includes('\\')) invalid();
  let url;
  try {url = new URL(apiOrigin, globalThis.location?.href || 'http://localhost/');} catch (_) {invalid();}
  if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password || url.search || url.hash || /%2f|%5c/i.test(url.pathname)) invalid();
  let path;
  try {
    path = url.pathname.split('/').map(segment => encodeURIComponent(decodeURIComponent(segment))
      .replace(/%[0-9a-f]{2}/gi, value => value.toUpperCase())).join('/').replace(/\/+$/, '');
  } catch (_) {invalid();}
  return url.origin + path;
}

function accountIdentity(accountId) {
  if (accountId == null || accountId === '') return null;
  if (typeof accountId !== 'string' || accountId.length > 256 || accountId.trim() !== accountId || /[\u0000-\u001f\u007f]/.test(accountId)) invalid();
  return accountId;
}
export function createWorkbenchScope({apiOrigin, accountId, ref}) {
  const origin = workbenchJournalOrigin(apiOrigin), account = accountIdentity(accountId);
  const typedRef = Object.freeze(parseWorkbenchRef(ref));
  return Object.freeze({origin, accountId: account, ref: typedRef, persistent: account !== null,
    accountKey: JSON.stringify([origin, account]), key: JSON.stringify([origin, account, typedRef.kind, typedRef.id])});
}

// Internal journal namespace for an already resolved source session. It is
// never accepted by public Workbench refs/catalog/open/panes or draft APIs.
export function createNativeSessionScope({apiOrigin, accountId, sessionId}) {
  if (typeof sessionId !== 'string' || !/^[A-Za-z0-9][A-Za-z0-9._:-]{0,255}$/.test(sessionId)) invalid();
  const origin = workbenchJournalOrigin(apiOrigin), account = accountIdentity(accountId);
  const ref = Object.freeze({kind: 'native_session', id: sessionId});
  return Object.freeze({origin, accountId: account, ref, persistent: account !== null,
    accountKey: JSON.stringify([origin, account]), key: JSON.stringify([origin, account, ref.kind, ref.id])});
}

function readMarker(storage, accountKey) {
  try {
    const raw = storage?.getItem(markerKey(accountKey));
    if (!raw) return null;
    const value = JSON.parse(raw);
    if (!object(value) || !/^[A-Za-z0-9_-]{16,128}$/.test(value.token) || !['ready', 'clearing'].includes(value.state)) return null;
    return value;
  } catch (_) {return null;}
}
function notify(accountKey, token) {
  for (const listener of [...(listeners.get(accountKey) || [])]) listener(token);
}
function broadcast(accountKey, token) {
  // Storage events are the durable cross-tab signal. BroadcastChannel shortens
  // delivery, but correctness never depends on a broadcast being delivered.
  if (!globalThis.window || typeof globalThis.BroadcastChannel !== 'function') return;
  try {const channel = new BroadcastChannel('fleet-workbench-revocations-v1'); channel.postMessage({accountKey, token}); channel.close();} catch (_) {}
}

export function createWorkbenchLifetime({scope, storage = defaultStorage(), eventTarget = globalThis.window, onRevoke = () => {}}) {
  let marker = scope.persistent ? readMarker(storage, scope.accountKey) : null;
  if (scope.persistent && storage && !marker) {
    try {
      const initial = {token: uuid(), state: 'ready'};
      storage.setItem(markerKey(scope.accountKey), JSON.stringify(initial));
      marker = readMarker(storage, scope.accountKey);
    } catch (_) {}
  }
  const token = marker?.token || null;
  const ready = !!(scope.persistent && token && marker.state === 'ready');
  const reason = !scope.persistent ? 'account_identity_unavailable' : !marker ? 'storage_unavailable' : !ready ? 'cleanup_incomplete' : '';
  let revoked = false, disposed = false, channel;
  const callbacks = new Set([onRevoke]);
  function revoke() {
    if (revoked || disposed) return;
    revoked = true;
    for (const callback of [...callbacks]) {try {callback();} catch (_) {}}
  }
  const receive = next => {if (next !== token) revoke();};
  if (!listeners.has(scope.accountKey)) listeners.set(scope.accountKey, new Set());
  listeners.get(scope.accountKey).add(receive);
  const storageEvent = event => {if (event.key === null || event.key === markerKey(scope.accountKey)) current();};
  eventTarget?.addEventListener?.('storage', storageEvent);
  if (globalThis.window && typeof globalThis.BroadcastChannel === 'function') {
    try {
      channel = new BroadcastChannel('fleet-workbench-revocations-v1');
      channel.onmessage = event => {if (event.data?.accountKey === scope.accountKey) current();};
    } catch (_) {}
  }
  function current() {
    if (disposed || revoked) return false;
    if (token && readMarker(storage, scope.accountKey)?.token !== token) revoke();
    return !revoked;
  }
  return {
    token, ready, reason, current,
    persistentCurrent() {return current() && ready && readMarker(storage, scope.accountKey)?.state === 'ready';},
    subscribe(callback) {callbacks.add(callback); if (revoked) callback(); return () => callbacks.delete(callback);},
    dispose() {
      if (disposed) return;
      disposed = true; callbacks.clear(); eventTarget?.removeEventListener?.('storage', storageEvent); channel?.close();
      const group = listeners.get(scope.accountKey); group?.delete(receive); if (!group?.size) listeners.delete(scope.accountKey);
    },
  };
}

// Called synchronously before clearWorkbenchJournalAccount opens IndexedDB.
// A completion may change only its own token, never a newer revocation.
export function revokeWorkbenchAccount({apiOrigin, accountId, storage = defaultStorage()}) {
  const account = accountIdentity(accountId);
  if (!account) return null;
  const accountKey = JSON.stringify([workbenchJournalOrigin(apiOrigin), account]), token = uuid();
  let written = false;
  try {
    storage?.setItem(markerKey(accountKey), JSON.stringify({token, state: 'clearing'}));
    written = readMarker(storage, accountKey)?.token === token;
  } catch (_) {try {storage?.removeItem(markerKey(accountKey));} catch (_) {}}
  notify(accountKey, token); broadcast(accountKey, token);
  const current = () => written && readMarker(storage, accountKey)?.token === token;
  return {accountKey, token, current,
    complete() {
      if (!current()) return false;
      try {
        storage.setItem(markerKey(accountKey), JSON.stringify({token, state: 'ready'}));
        return current() && readMarker(storage, accountKey)?.state === 'ready';
      } catch (_) {return false;}
    },
  };
}
