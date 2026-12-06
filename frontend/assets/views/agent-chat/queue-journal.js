// IndexedDB contains only this account's local drafts and immutable request bodies.
// A missing/blocked store keeps a visible in-memory recovery record; it never causes a POST.
const clone = value => JSON.parse(JSON.stringify(value));
const empty = () => ({draft:'',operations:[]});
const accountEpochs = new Map();
const blockedAccountStorage = new Set();
const accountEpoch = key => accountEpochs.get(key) || 0;
const defaultStorage = () => {try {return globalThis.localStorage;} catch (_) {return null;}};
const revocationKey = key => JSON.stringify(['fleet-prompt-queue-lifetime-v1',key]);
const completionKey = (key, token) => JSON.stringify(['fleet-prompt-queue-cleared-v1',key,token]);
const lifetimeToken = () => globalThis.crypto.randomUUID();
function accountLifetime(storage, accountKey, {initialize = false} = {}) {
  try {
    if (!storage) return {token:null,ready:false};
    let token = storage.getItem(revocationKey(accountKey));
    if (!token && initialize) {
      token = lifetimeToken();
      storage.setItem(revocationKey(accountKey),token);
      storage.setItem(completionKey(accountKey,token),'1');
    }
    if (typeof token !== 'string' || !/^[\w-]{16,128}$/.test(token)) return {token:null,ready:false};
    return {token,ready:storage.getItem(revocationKey(accountKey)) === token && storage.getItem(completionKey(accountKey,token)) === '1'};
  } catch (_) {return {token:null,ready:false};}
}
export const queueOperationKey = operation => operation?.body?.client_token || operation?.body?.request_id;
export function queueJournalOrigin(apiOrigin) {
  try {
    const url = new URL(apiOrigin, globalThis.location?.href || 'http://localhost');
    return url.origin + url.pathname.replace(/\/+$/, '');
  } catch (_) {
    return String(apiOrigin || '');
  }
}

function openQueueDatabase(indexedDB) {
  if (!indexedDB) return Promise.reject(new Error('local_storage_unavailable'));
  return new Promise((resolve, reject) => {
    const request = indexedDB.open('fleet-prompt-queue-v1', 1);
    let settled = false;
    const timer = setTimeout(() => { settled = true; reject(new Error('local_storage_blocked')); }, 3000);
    request.onupgradeneeded = () => {
      if (!request.result.objectStoreNames.contains('sessions')) request.result.createObjectStore('sessions');
    };
    request.onsuccess = () => {
      clearTimeout(timer);
      if (settled) request.result.close();
      else resolve(request.result);
    };
    request.onerror = request.onblocked = () => {
      clearTimeout(timer); settled = true; reject(new Error('local_storage_unavailable'));
    };
  });
}

// Account revocation is owned by the shell, rather than by a mounted route.
// This remains reachable after an LRU eviction has disposed the view which
// originally created the journal.
export async function clearQueueJournalAccount({apiOrigin, accountId, indexedDB = globalThis.indexedDB, storage = defaultStorage()} = {}) {
  if (!accountId) return false;
  const accountKey = JSON.stringify([queueJournalOrigin(apiOrigin), accountId]);
  accountEpochs.set(accountKey, accountEpoch(accountKey) + 1);
  const clearingEpoch = accountEpoch(accountKey);
  blockedAccountStorage.add(accountKey);
  let clearingToken;
  try {
    // This durable tombstone is written before any asynchronous database work.
    // Every tab observes it synchronously on its next journal operation. A
    // failed deletion leaves it pending across reloads, keeping recovery closed.
    clearingToken = lifetimeToken();
    storage.setItem(revocationKey(accountKey),clearingToken);
    if (storage.getItem(revocationKey(accountKey)) !== clearingToken) return false;
  } catch (_) {
    // A removable old marker must not authorize old records if storage later
    // recovers. With no writable durable store, remain visibly memory-only.
    try {storage?.removeItem(revocationKey(accountKey));} catch (_) {}
    return false;
  }
  const current = () => accountEpoch(accountKey) === clearingEpoch && accountLifetime(storage,accountKey).token === clearingToken;
  if (!indexedDB) return false;
  const accountScope = accountKey;
  return await new Promise(resolve => {
    let db, tx, settled = false;
    const finish = result => {
      if (settled) return;
      settled = true; clearTimeout(timer);
      if (result && current()) {
        try {
          // Receipts are keyed by their unique token. An older completion can
          // never overwrite or unblock a newer revocation marker.
          storage.setItem(completionKey(accountKey,clearingToken),'1');
          result = current() && accountLifetime(storage,accountKey).ready;
        } catch (_) {result = false;}
      } else result = false;
      if (result) blockedAccountStorage.delete(accountKey);
      try { db?.close(); } catch (_) {}
      resolve(result);
    };
    // A blocked open or stalled transaction must not indefinitely prevent a
    // logout/identity transition. False means durable deletion was unverified;
    // the account epoch remains revoked even when storage is unavailable.
    const timer = setTimeout(() => {
      try { tx?.abort(); } catch (_) {}
      finish(false);
    }, 3000);
    openQueueDatabase(indexedDB).then(database => {
      db = database;
      if (settled) { db.close(); return; }
      if (!current()) {finish(false);return;}
      try {
        tx = db.transaction('sessions', 'readwrite');
        const store = tx.objectStore('sessions');
        tx.oncomplete = () => finish(true);
        tx.onerror = tx.onabort = () => finish(false);
        const request = store.openCursor();
        request.onerror = () => { try { tx.abort(); } catch (_) {} finish(false); };
        request.onsuccess = () => {
          if (settled) return;
          if (!current()) {try {tx.abort();} catch (_) {} finish(false);return;}
          const cursor = request.result;
          if (!cursor) return;
          if (cursor.value?.accountScope === accountScope) cursor.delete();
          cursor.continue();
        };
      } catch (_) { finish(false); }
    }, () => finish(false));
  });
}
function safeOperation(value) {
  const body = value?.body, key = queueOperationKey(value);
  if (!['submission','mutation'].includes(value?.kind) || !body || typeof key !== 'string' || !/^[\w-]{1,128}$/.test(key)) return null;
  if (value.kind === 'submission' && (typeof body.text !== 'string' || [...body.text].length > 2000)) return null;
  if (value.kind === 'mutation' && (!body.action || typeof body.expected_revision !== 'string' ||
      !['edit','move','pause','resume','cancel','acknowledge_failure'].includes(body.action.type))) return null;
  return {kind:value.kind,body:clone(body),...(['conflict','retryable'].includes(value.status) ? {status:value.status} : {})};
}
function safeRecord(value) {
  return {draft:typeof value?.draft === 'string' ? [...value.draft].slice(0,2000).join('') : '',
    operations:Array.isArray(value?.operations) ? value.operations.slice(-10).map(safeOperation).filter(Boolean) : []};
}
export function createQueueJournal({apiOrigin,accountId,sessionId,indexedDB = globalThis.indexedDB,storage = defaultStorage()}) {
  const origin = queueJournalOrigin(apiOrigin);
  const accountScope = JSON.stringify([origin,accountId]);
  const scope = JSON.stringify([origin,accountId,sessionId]);
  // Token-authenticated operators can be authorized without an account.id
  // DTO. Never invent an actor scope from a token or email: keep that view's
  // drafts and frozen operations in memory only. Stable account IDs enable
  // IndexedDB persistence and cross-refresh recovery.
  const lifetime = accountId && indexedDB && sessionId ? accountLifetime(storage,accountScope,{initialize:true}) : {token:null,ready:false};
  let journalAccountToken = lifetime.token;
  let durabilityReason = !accountId ? 'account_identity_unavailable' : !indexedDB || !sessionId || blockedAccountStorage.has(accountScope) || !lifetime.ready ? 'storage_unavailable' : '';
  const accountKey = accountScope;
  let journalAccountEpoch = accountEpoch(accountKey);
  const identityCurrent = () => accountEpoch(accountKey) === journalAccountEpoch && (!journalAccountToken || accountLifetime(storage,accountKey).token === journalAccountToken);
  let memory = empty(), dbPromise, unavailable = !!durabilityReason, revoked = false, epoch = 0, clearPromise = Promise.resolve();
  async function database() {
    if (unavailable || blockedAccountStorage.has(accountKey)) throw new Error('local_storage_unavailable');
    if (!dbPromise) dbPromise = openQueueDatabase(indexedDB);
    return dbPromise;
  }
  async function transaction(change, {read = false} = {}) {
    const version = epoch;
    try {
      const db = await database();
      if (revoked || version !== epoch || !identityCurrent()) return null;
      return await new Promise((resolve,reject) => {
        const tx = db.transaction('sessions',read ? 'readonly' : 'readwrite'), store = tx.objectStore('sessions');
        let result = memory;
        tx.oncomplete = () => resolve(!revoked && version === epoch && identityCurrent() ? result : null);
        tx.onerror = tx.onabort = () => reject(new Error('local_storage_unavailable'));
        const request = store.get(scope);
        request.onsuccess = () => {
          if (revoked || version !== epoch || !identityCurrent()) {result = null;return;}
          result = request.result?.accountToken === journalAccountToken ? safeRecord(request.result) : empty();
          if (!read) {result = change(result);store.put({...result,accountScope,accountToken:journalAccountToken},scope);}
        };
      });
    } catch (_) { unavailable = true;durabilityReason ||= 'storage_unavailable';return null; }
  }
  async function update(change) {
    if (revoked || !identityCurrent()) {memory = empty();return false;}
    const version = epoch;
    // Keep the original frozen request available even when persistence fails.
    memory = change(clone(memory));
    const result = await transaction(change);
    if (result && !revoked && version === epoch && identityCurrent()) memory = result;
    if (!identityCurrent()) memory = empty();
    return result !== null && !revoked && version === epoch && identityCurrent();
  }
  return {
    durabilityReason:() => durabilityReason,
    async read() { if (revoked || !identityCurrent()) return {...empty(),durable:false,durabilityReason};const version = epoch;const result = await transaction(null,{read:true}); if (result && version === epoch && !revoked && identityCurrent()) memory = result; if (!identityCurrent()) memory = empty(); return {...clone(memory),durable:result !== null,durabilityReason}; },
    setDraft(text) { return update(record => ({...record,draft:[...String(text)].slice(0,2000).join('')})); },
    saveOperation(operation) { const saved = safeOperation(operation); if (!saved) return Promise.resolve(false);
      return update(record => ({...record,operations:[...record.operations.filter(op => queueOperationKey(op) !== queueOperationKey(saved)),saved].slice(-10)})); },
    removeOperation(key) { return update(record => ({...record,operations:record.operations.filter(op => queueOperationKey(op) !== key)})); },
    clear() { return update(empty); },
    async clearAccount() {
      if (revoked) return clearPromise;
      const wasCurrent = identityCurrent();revoked = true;epoch++;memory = empty();
      if (!wasCurrent) {clearPromise = Promise.resolve(false);return false;}
      clearPromise = clearQueueJournalAccount({apiOrigin,accountId,indexedDB,storage});
      journalAccountEpoch = accountEpoch(accountKey);
      journalAccountToken = accountLifetime(storage,accountKey).token;
      const cleared = await clearPromise;
      if (!cleared) {unavailable = true;durabilityReason ||= 'storage_unavailable';}
      return cleared;
    },
    async reauthorize() {await clearPromise;epoch++;journalAccountEpoch = accountEpoch(accountKey);journalAccountToken = accountLifetime(storage,accountKey).token;revoked = false;memory = empty();return true;},
  };
}
