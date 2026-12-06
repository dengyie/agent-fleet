import {createWorkbenchLifetime, workbenchJournalOrigin} from './scope.js';
import {clearWorkbenchJournalAccount} from './journal.js';
import {parseNotificationIntent, parseNotificationReceipt, verifyNotificationReceipt} from '../../api/workbench-notification-contracts.js';

// Existing v1 database and account indexes let the original account purge
// remove these records too. One uncertain intent blocks another dispatch;
// neither subscription secrets nor preference editing text enter this store.
const stores = ['drafts', 'pending_operations', 'pane_layouts', 'read_positions'];
const states = ['pending', 'not_found', 'unavailable', 'confirmed'];
const clone = value => value === undefined ? undefined : JSON.parse(JSON.stringify(value));
const object = value => value !== null && typeof value === 'object' && !Array.isArray(value);
const exact = (value, fields) => object(value) && Object.keys(value).length === fields.length && fields.every(key => Object.hasOwn(value, key));
const intentFields = ['kind', 'deviceId', 'clientToken', 'expectedRevision', 'requestDigest', 'createdAt'];
const defaultStorage = () => {try {return globalThis.localStorage;} catch (_) {return null;}};
function invalid() {const error = new Error('invalid_notification_journal'); error.code = 'invalid_notification_journal'; throw error;}
function openDatabase(indexedDB, timeoutMs) {
  return new Promise((resolve, reject) => {
    let request, settled = false;
    const finish = (error, db) => {if (settled) {db?.close(); return;} settled = true; clearTimeout(timer); error ? reject(error) : resolve(db);};
    const timer = setTimeout(() => finish(new Error('storage_blocked')), timeoutMs);
    try {request = indexedDB.open('fleet-workbench-v1', 1);} catch (error) {finish(error); return;}
    request.onupgradeneeded = () => {
      for (const name of stores) {
        const store = request.result.objectStoreNames.contains(name) ? request.transaction.objectStore(name)
          : request.result.createObjectStore(name, {keyPath: 'key'});
        for (const index of ['accountScope', 'sourceScope']) if (!store.indexNames.contains(index)) store.createIndex(index, index);
      }
    };
    request.onsuccess = () => {const db = request.result; db.onversionchange = () => db.close(); finish(null, db);};
    request.onerror = request.onblocked = () => finish(request.error || new Error('storage_unavailable'));
  });
}
const intentOf = operation => Object.fromEntries(intentFields.map(key => [key, operation[key]]));
const sameIntent = (left, right) => JSON.stringify(intentOf(left)) === JSON.stringify(intentOf(right));

export function createWorkbenchNotificationJournal({apiOrigin, accountId, indexedDB = globalThis.indexedDB,
  storage = defaultStorage(), identitySignal, timeoutMs = 3000} = {}) {
  const origin = workbenchJournalOrigin(apiOrigin);
  if (accountId !== null && accountId !== undefined && (typeof accountId !== 'string' || !accountId || accountId.length > 254 || accountId.trim() !== accountId || /[\u0000-\u001f\u007f]/.test(accountId))) invalid();
  const account = accountId || null;
  const scope = Object.freeze({origin, accountId: account, persistent: account !== null, accountKey: JSON.stringify([origin, account])});
  const sourceScope = JSON.stringify([scope.accountKey, 'notification_intent_v1']), key = sourceScope;
  let disposed = false, revoked = false, suspended = false, failed = false, generation = 0, sequence = Promise.resolve(), dbPromise, clearing;
  const callbacks = new Set();
  function revoke() {if (revoked || disposed) return; revoked = true; generation++; for (const callback of [...callbacks]) {try {callback();} catch (_) {}}}
  const lifetime = createWorkbenchLifetime({scope, storage, onRevoke: revoke});
  let reason = lifetime.reason || (!indexedDB ? 'storage_unavailable' : '');
  const current = () => !disposed && !revoked && !identitySignal?.aborted && lifetime.current();
  const active = version => current() && !suspended && version === generation;
  const durable = () => current() && !failed && !!indexedDB && lifetime.persistentCurrent();
  const status = () => ({durable: durable(), revoked: !current(), reason: !current() ? 'identity_revoked' : reason});
  const onIdentity = () => {clearAccount();};
  identitySignal?.addEventListener('abort', onIdentity, {once: true}); if (identitySignal?.aborted) clearAccount();
  const serial = action => {const version = generation, task = sequence.then(() => action(version)); sequence = task.catch(() => {}); return task;};
  function operationValue(raw) {
    if (raw === null) return null;
    const fields = [...intentFields, 'state', 'proof'];
    if (!exact(raw, fields) || !states.includes(raw.state)) invalid();
    const intent = parseNotificationIntent(intentOf(raw));
    const proof = raw.state === 'confirmed' ? parseNotificationReceipt(raw.proof, intent, account) : null;
    if (raw.state !== 'confirmed' && raw.proof !== null) invalid();
    return {...intent, state: raw.state, proof};
  }
  function recordValue(raw) {
    if (raw === undefined || raw.lifetime !== lifetime.token) return null;
    if (!exact(raw, ['key', 'sourceScope', 'accountScope', 'lifetime', 'schemaVersion', 'operation']) || raw.schemaVersion !== 1 ||
        raw.key !== key || raw.sourceScope !== sourceScope || raw.accountScope !== scope.accountKey) invalid();
    return operationValue(raw.operation);
  }
  async function transact(change, version) {
    if (!active(version) || !durable()) return {ok: false, dispatch: false, operation: null, ...status()};
    try {
      dbPromise ??= openDatabase(indexedDB, timeoutMs);
      const db = await dbPromise;
      if (!active(version) || !durable()) return {ok: false, dispatch: false, operation: null, ...status()};
      return await new Promise((resolve, reject) => {
        let tx, outcome, settled = false;
        const fail = error => {if (settled) return; settled = true; clearTimeout(timer); try {tx?.abort();} catch (_) {} reject(error);};
        const timer = setTimeout(() => fail(new Error('storage_blocked')), timeoutMs);
        try {
          tx = db.transaction('pending_operations', 'readwrite');
          tx.oncomplete = () => {
            if (settled) return; settled = true; clearTimeout(timer);
            if (!active(version)) {resolve({ok: false, dispatch: false, operation: null, ...status()}); return;}
            resolve({...clone(outcome), ...status()});
          };
          tx.onerror = tx.onabort = () => fail(tx.error || new Error('storage_unavailable'));
          const store = tx.objectStore('pending_operations'), request = store.get(key);
          request.onsuccess = () => {
            try {
              if (!active(version) || !durable()) {fail(new Error('identity_revoked')); return;}
              outcome = change(recordValue(request.result));
              if (outcome.write !== false) store.put({key, sourceScope, accountScope: scope.accountKey, lifetime: lifetime.token, schemaVersion: 1, operation: outcome.operation});
            } catch (error) {fail(error);}
          };
          request.onerror = () => fail(request.error || new Error('storage_unavailable'));
        } catch (error) {fail(error);}
      });
    } catch (error) {
      if (active(version)) {failed = true; reason = ['invalid_notification_journal', 'invalid_notification_contract'].includes(error.code) ? 'journal_invalid' : 'storage_unavailable';}
      return {ok: false, dispatch: false, operation: null, ...status()};
    }
  }
  function clearAccount() {
    if (clearing) return clearing;
    clearing = clearWorkbenchJournalAccount({apiOrigin: origin, accountId: account, indexedDB, storage, timeoutMs});
    revoke(); return clearing;
  }
  async function readVerified(version) {
    const answer = await transact(operation => ({ok: true, operation, write: false}), version);
    if (answer.operation?.state === 'confirmed') {
      try {await verifyNotificationReceipt(answer.operation.proof, intentOf(answer.operation), account);}
      catch (_) {if (active(version)) {failed = true; reason = 'journal_invalid';} return {ok: false, dispatch: false, operation: null, ...status()};}
    }
    return active(version) ? answer : {ok: false, dispatch: false, operation: null, ...status()};
  }
  return {
    scope, status,
    subscribe(callback) {callbacks.add(callback); if (revoked) callback(); return () => callbacks.delete(callback);},
    reserve(value) {
      const intent = parseNotificationIntent(value);
      return serial(async version => {
        const before = await readVerified(version);
        if (!before.ok) return {...before, dispatch: false};
        return transact(previous => {
        if (previous?.state !== 'confirmed' && previous !== null) return {ok: sameIntent(previous, intent), dispatch: false, operation: previous, write: false};
        if (previous?.clientToken === intent.clientToken) return {ok: false, dispatch: false, operation: previous, write: false};
        // Digest verification is asynchronous and must stay outside the IDB
        // transaction. Compare the complete verified row again before release.
        if (JSON.stringify(previous) !== JSON.stringify(before.operation)) return {ok: false, dispatch: false, operation: previous, write: false};
        return {ok: true, dispatch: true, operation: {...intent, state: 'pending', proof: null}};
        }, version);
      });
    },
    readPending() {return serial(readVerified);},
    recordLookup(clientToken, state, value = null) {
      if (!states.includes(state)) invalid();
      return serial(async version => {
        const before = await readVerified(version);
        if (!before.ok || !before.operation || before.operation.clientToken !== clientToken) return {...before, ok: false};
        let verified = null;
        if (state === 'confirmed') {
          try {verified = await verifyNotificationReceipt(value, intentOf(before.operation), account);}
          catch (_) {return {ok: false, dispatch: false, operation: before.operation, ...status()};}
        }
        return transact(operation => {
        if (!operation || operation.clientToken !== clientToken) return {ok: false, operation, write: false};
        if (JSON.stringify(before.operation) !== JSON.stringify(operation)) return {ok: false, operation, write: false};
        if (operation.state === 'confirmed') return {ok: true, operation, write: false};
        const proof = state === 'confirmed' ? verified : null;
        return {ok: true, operation: {...operation, state, proof}};
        }, version);
      });
    },
    clearAccount,
    suspend() {suspended = true; generation++;},
    resume() {if (!disposed && !revoked) suspended = false;},
    dispose() {if (disposed) return; disposed = true; generation++; callbacks.clear(); lifetime.dispose(); identitySignal?.removeEventListener('abort', onIdentity); dbPromise?.then(db => db.close()).catch(() => {});},
  };
}

export function createWorkbenchNotificationRecovery({api, journal, accountId, identitySignal, onChange = () => {}} = {}) {
  let disposed = false, suspended = false, generation = 0, running = null;
  const controllers = new Set();
  function stop() {generation++; for (const controller of controllers) controller.abort(); controllers.clear(); running = null;}
  const unsubscribe = journal.subscribe?.(stop), onIdentity = () => {suspended = true; stop();};
  identitySignal?.addEventListener('abort', onIdentity, {once: true}); if (identitySignal?.aborted) onIdentity();
  const current = version => !disposed && !suspended && version === generation && !identitySignal?.aborted && !journal.status().revoked;
  async function recover() {
    const version = generation;
    if (!current(version)) return;
    if (running) return running;
    const task = (async () => {
      const result = await journal.readPending();
      if (!current(version) || !result.operation || result.operation.state === 'confirmed') return;
      const intent = parseNotificationIntent(intentOf(result.operation));
      const controller = new AbortController(); controllers.add(controller);
      try {
        const receipt = await api.lookupWorkbenchNotificationOperation(intent.clientToken, {intent, accountId, signal: controller.signal});
        if (!current(version) || controller.signal.aborted) return;
        // API calls use the exact parser; validate again for injected adapters.
        const proof = await verifyNotificationReceipt(receipt, intent, accountId);
        if (!current(version) || controller.signal.aborted) return;
        const saved = await journal.recordLookup(intent.clientToken, 'confirmed', proof);
        if (current(version) && saved?.ok === true) onChange({state: 'confirmed', clientToken: intent.clientToken});
      } catch (error) {
        if (!current(version) || controller.signal.aborted) return;
        const state = error?.status === 404 ? 'not_found' : 'unavailable';
        const saved = await journal.recordLookup(intent.clientToken, state);
        if (current(version) && saved?.ok === true) onChange({state, clientToken: intent.clientToken});
      } finally {controllers.delete(controller);}
    })();
    running = task;
    try {return await task;} finally {if (running === task) running = null;}
  }
  return {recover,
    suspend() {suspended = true; stop();},
    resume() {if (disposed || identitySignal?.aborted) return; suspended = false; return recover();},
    dispose() {if (disposed) return; disposed = true; stop(); unsubscribe?.(); identitySignal?.removeEventListener('abort', onIdentity);},
  };
}
