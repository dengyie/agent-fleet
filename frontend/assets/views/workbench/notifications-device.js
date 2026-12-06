import {workbenchJournalOrigin} from './scope.js';

const failure = () => Object.assign(new Error('notification_device_storage_unavailable'), {code: 'notification_device_storage_unavailable'});
const noncePattern = /^[a-f0-9]{64}$/;
const randomNonce = () => [...crypto.getRandomValues(new Uint8Array(32))].map(byte => byte.toString(16).padStart(2, '0')).join('');

// One atomic random installation nonce per API base in this browser origin.
// Account IDs are inputs to the digest only; they never enter this database.
export function createWorkbenchNotificationDeviceStore({apiOrigin, accountId, indexedDB = globalThis.indexedDB, timeoutMs = 3000} = {}) {
  const origin = workbenchJournalOrigin(apiOrigin);
  if (typeof accountId !== 'string' || !accountId.trim() || accountId !== accountId.trim() || [...accountId].length > 254 || /[\u0000-\u001f\u007f]/.test(accountId)) throw failure();
  let disposed = false, database = null, resolving = null;
  function installation() {
    return new Promise((resolve, reject) => {
      if (!indexedDB || disposed) {reject(failure()); return;}
      let request, transaction, settled = false;
      const finish = (error, value) => {
        if (settled) return; settled = true; clearTimeout(timer);
        if (error) {try {transaction?.abort();} catch (_) {} database?.close(); database = null; reject(failure());} else resolve(value);
      };
      const timer = setTimeout(() => finish(failure()), timeoutMs);
      try {request = indexedDB.open('fleet-workbench-notification-installation-v1', 1);} catch (_) {finish(failure()); return;}
      request.onupgradeneeded = () => {
        try {
          if (settled || disposed) {request.transaction.abort(); request.result.close(); return;}
          if (!request.result.objectStoreNames.contains('installations')) request.result.createObjectStore('installations', {keyPath: 'origin'});
        }
        catch (_) {finish(failure());}
      };
      request.onerror = request.onblocked = () => finish(failure());
      request.onsuccess = () => {
        const db = request.result;
        if (settled || disposed) {db.close(); finish(failure()); return;}
        database = db; db.onversionchange = () => db.close();
        let nonce;
        try {
          transaction = db.transaction('installations', 'readwrite');
          transaction.oncomplete = () => {db.close(); if (database === db) database = null; finish(disposed ? failure() : null, nonce);};
          transaction.onerror = transaction.onabort = () => {db.close(); if (database === db) database = null; finish(failure());};
          const store = transaction.objectStore('installations'), read = store.get(origin);
          read.onerror = () => finish(failure());
          read.onsuccess = () => {
            try {
              if (disposed) {finish(failure()); return;}
              const row = read.result;
              if (row === undefined) {nonce = randomNonce(); store.add({origin, nonce});}
              else if (row && Object.keys(row).length === 2 && row.origin === origin && typeof row.nonce === 'string' && noncePattern.test(row.nonce)) nonce = row.nonce;
              else finish(failure());
            } catch (_) {finish(failure());}
          };
        } catch (_) {db.close(); finish(failure());}
      };
    });
  }
  return {
    resolve() {
      if (disposed) return Promise.reject(failure());
      resolving ??= installation().then(async nonce => {
        const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(JSON.stringify([origin, accountId, nonce])));
        if (disposed) throw failure();
        return 'nd_' + [...new Uint8Array(digest)].map(byte => byte.toString(16).padStart(2, '0')).join('').slice(0, 32);
      });
      return resolving;
    },
    dispose() {disposed = true; database?.close(); database = null;},
  };
}
