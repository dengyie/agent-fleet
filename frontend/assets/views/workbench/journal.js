import {createWorkbenchLifetime, createWorkbenchScope, createNativeSessionScope, revokeWorkbenchAccount} from './scope.js';
import {parseWorkbenchRef, sameWorkbenchRef, workbenchRefKey} from './refs.js';
import {parsePendingOperation, parseNativeSessionPendingOperation, workbenchOperationIdentity, WORKBENCH_RECOVERY_STATES} from './pending-operations.js';
import {parseRuntimeInputReceipt} from '../../api/contracts.js';
import {parseRuntimeInputQueueFallback} from '../../api/runtime-input-fallback-contracts.js';

const STORES = ['drafts', 'pending_operations', 'pane_layouts', 'read_positions'];
const clone = value => value === undefined ? undefined : JSON.parse(JSON.stringify(value));
const bytes = value => new TextEncoder().encode(value).length;
const defaultStorage = () => {try {return globalThis.localStorage;} catch (_) {return null;}};
const object = value => value !== null && typeof value === 'object' && !Array.isArray(value);
const keys = (value, allowed) => object(value) && Object.keys(value).every(key => allowed.includes(key));
function invalid(code = 'invalid_workbench_journal') {const error = new Error(code); error.code = code; throw error;}
const version = value => Number.isSafeInteger(value) && value >= 0;
const requestValue = request => new Promise((resolve, reject) => {
  request.onsuccess = () => resolve(request.result);
  request.onerror = () => reject(request.error || new Error('storage_unavailable'));
});

function openDatabase(indexedDB, timeoutMs) {
  if (!indexedDB) return Promise.reject(new Error('storage_unavailable'));
  return new Promise((resolve, reject) => {
    let request, settled = false;
    const finish = error => {if (settled) return; settled = true; clearTimeout(timer); reject(error);};
    const timer = setTimeout(() => finish(new Error('storage_blocked')), timeoutMs);
    try {request = indexedDB.open('fleet-workbench-v1', 1);} catch (error) {finish(error); return;}
    request.onupgradeneeded = () => {
      for (const name of STORES) {
        const store = request.result.objectStoreNames.contains(name)
          ? request.transaction.objectStore(name) : request.result.createObjectStore(name, {keyPath: 'key'});
        for (const index of ['accountScope', 'sourceScope']) if (!store.indexNames.contains(index)) store.createIndex(index, index);
      }
    };
    request.onsuccess = () => {
      if (settled) {request.result.close(); return;}
      settled = true; clearTimeout(timer);
      const db = request.result; db.onversionchange = () => db.close(); resolve(db);
    };
    request.onerror = request.onblocked = () => finish(request.error || new Error('storage_unavailable'));
  });
}

export async function clearWorkbenchJournalAccount({apiOrigin, accountId, indexedDB = globalThis.indexedDB, storage = defaultStorage(), timeoutMs = 3000} = {}) {
  const revocation = revokeWorkbenchAccount({apiOrigin, accountId, storage});
  if (!revocation?.current() || !indexedDB) return false;
  let db;
  try {db = await openDatabase(indexedDB, timeoutMs);} catch (_) {return false;}
  if (!revocation.current()) {db.close(); return false;}
  return new Promise(resolve => {
    let tx, settled = false;
    const finish = result => {
      if (settled) return;
      settled = true; clearTimeout(timer); db.close();
      resolve(result && revocation.current() ? revocation.complete() : false);
    };
    const timer = setTimeout(() => {try {tx?.abort();} catch (_) {} finish(false);}, timeoutMs);
    try {
      tx = db.transaction(STORES, 'readwrite');
      tx.oncomplete = () => finish(true);
      tx.onerror = tx.onabort = () => finish(false);
      for (const name of STORES) {
        const request = tx.objectStore(name).index('accountScope').openKeyCursor(revocation.accountKey);
        request.onerror = () => {try {tx.abort();} catch (_) {} finish(false);};
        request.onsuccess = () => {
          if (settled) return;
          if (!revocation.current()) {try {tx.abort();} catch (_) {} finish(false); return;}
          const cursor = request.result;
          if (!cursor) return;
          tx.objectStore(name).delete(cursor.primaryKey); cursor.continue();
        };
      }
    } catch (_) {try {tx?.abort();} catch (_) {} finish(false);}
  });
}

function validText(value) {if (typeof value !== 'string' || value.includes('\0')) invalid(); return value;}
function validLayout(value) {
  if (!keys(value, ['refs', 'activeRef']) || !Array.isArray(value.refs) || value.refs.length > 4) invalid();
  const refs = value.refs.map(ref => parseWorkbenchRef(ref));
  if (new Set(refs.map(workbenchRefKey)).size !== refs.length) invalid();
  const activeRef = value.activeRef === null ? null : parseWorkbenchRef(value.activeRef);
  if (activeRef && !refs.some(ref => sameWorkbenchRef(ref, activeRef)) || refs.length && !activeRef) invalid();
  return {refs, activeRef};
}
function validPosition(value, ref) {
  if (!keys(value, ref.kind === 'muse' ? ['cursor', 'offset', 'following', 'pageCursor'] : ['cursor', 'offset', 'following']) || value.cursor !== null && (typeof value.cursor !== 'string' || !/^(0|[1-9]\d{0,39})$/.test(value.cursor)) ||
      typeof value.following !== 'boolean' || !Number.isFinite(value.offset) || Math.abs(value.offset) > 10000000) invalid();
  if (Object.hasOwn(value, 'pageCursor') && value.pageCursor !== null &&
      (typeof value.pageCursor !== 'string' || !/^wb1_[A-Za-z0-9_-]{36,2044}$/.test(value.pageCursor))) invalid();
  return clone(value);
}

export function createWorkbenchJournal(options) {return createJournal(options);}

export function createNativeSessionJournal({apiOrigin, accountId, sessionId, ...options}) {
  return createJournal({...options, scope: createNativeSessionScope({apiOrigin, accountId, sessionId})}, sessionId);
}

function createJournal({scope: suppliedScope, indexedDB = globalThis.indexedDB, storage = defaultStorage(), identitySignal, onRevoke = () => {}, timeoutMs = 3000}, nativeSessionId) {
  // Rebuild public scopes so a hand-constructed key cannot escape its account.
  const scope = nativeSessionId === undefined
    ? createWorkbenchScope({apiOrigin: suppliedScope.origin, accountId: suppliedScope.accountId, ref: suppliedScope.ref})
    : createNativeSessionScope({apiOrigin: suppliedScope.origin, accountId: suppliedScope.accountId, sessionId: nativeSessionId});
  const parseOperation = value => nativeSessionId === undefined ? parsePendingOperation(value)
    : parseNativeSessionPendingOperation(value, nativeSessionId);
  const sameRef = (left, right) => nativeSessionId === undefined ? sameWorkbenchRef(left, right)
    : left?.kind === 'native_session' && right?.kind === 'native_session' && left.id === nativeSessionId && right.id === nativeSessionId;
  const layoutKey = JSON.stringify([scope.accountKey, 'workspace-layout']);
  const quotaKey = JSON.stringify([scope.accountKey, 'draft-quota']);
  const memory = Object.fromEntries(STORES.map(name => [name, new Map()]));
  const callbacks = new Set([onRevoke]);
  let disposed = false, revoked = false, failed = false, reason = '', dbPromise, sequence = Promise.resolve();
  let localDraft = null, localLayout = null, localPosition = null;
  function clearMemory() {localDraft = null; localLayout = null; localPosition = null; for (const values of Object.values(memory)) values.clear();}
  function revoke() {
    if (revoked || disposed) return;
    revoked = true; reason = 'identity_revoked'; clearMemory();
    for (const callback of [...callbacks]) {try {callback();} catch (_) {}}
  }
  const lifetime = createWorkbenchLifetime({scope, storage, onRevoke: revoke});
  reason = lifetime.reason || (!indexedDB ? 'storage_unavailable' : '');
  const onIdentity = () => revoke();
  identitySignal?.addEventListener('abort', onIdentity, {once: true});
  if (identitySignal?.aborted) revoke();
  const current = () => !disposed && !revoked && lifetime.current();
  const durable = () => current() && !failed && !!indexedDB && lifetime.persistentCurrent();
  const status = () => ({durable: durable(), revoked: revoked || disposed, reason: revoked || disposed ? 'identity_revoked' : reason});
  const result = value => ({...clone(value), durable: durable(), reason: reason || ''});
  const rejected = () => ({ok: false, durable: false, reason: 'identity_revoked'});
  const serial = action => {const task = sequence.then(action); sequence = task.catch(() => {}); return task;};
  const envelope = (key, value, sourceScope = scope.key) => ({...value, key, sourceScope, accountScope: scope.accountKey, lifetime: lifetime.token});
  function accepted(record, sourceScope = scope.key) {
    if (record === undefined || record.lifetime !== lifetime.token) return undefined;
    if (record.accountScope !== scope.accountKey || record.sourceScope !== sourceScope) invalid();
    return record;
  }
  async function database() {
    if (!dbPromise) dbPromise = openDatabase(indexedDB, timeoutMs);
    return dbPromise;
  }
  async function diskTransaction(names, mode, action) {
    const db = await database();
    if (!durable()) throw new Error('identity_revoked');
    return new Promise((resolve, reject) => {
      let tx, value, failure, settled = false;
      const changes = [];
      const timer = setTimeout(() => {settled = true; failure = new Error('storage_blocked'); try {tx?.abort();} catch (_) {} reject(failure);}, timeoutMs);
      try {
        tx = db.transaction(names, mode);
        tx.oncomplete = () => {
          if (settled) return;
          settled = true;
          clearTimeout(timer);
          if (!current()) {reject(new Error('identity_revoked')); return;}
          for (const [name, key, record] of changes) memory[name].set(key, clone(record));
          resolve(value);
        };
        tx.onerror = tx.onabort = () => {if (settled) return; settled = true; clearTimeout(timer); reject(failure || tx.error || new Error('storage_unavailable'));};
        const check = () => {if (!durable()) throw new Error('identity_revoked');};
        const io = {
          async get(name, key) {check(); const record = await requestValue(tx.objectStore(name).get(key)); check(); if (record !== undefined) changes.push([name, key, record]); return record;},
          async all(name, sourceScope) {check(); const records = await requestValue(tx.objectStore(name).index('sourceScope').getAll(sourceScope)); check(); for (const record of records) changes.push([name, record.key, record]); return records;},
          async put(name, record) {check(); await requestValue(tx.objectStore(name).put(record)); check(); changes.push([name, record.key, record]);},
        };
        Promise.resolve(action(io)).then(answer => {value = answer;}, error => {failure = error; try {tx.abort();} catch (_) {clearTimeout(timer); reject(error);}});
      } catch (error) {settled = true; clearTimeout(timer); try {tx?.abort();} catch (_) {} reject(error);}
    });
  }
  async function memoryTransaction(action) {
    const copy = Object.fromEntries(STORES.map(name => [name, new Map([...memory[name]].map(([key, value]) => [key, clone(value)]))]));
    const answer = await action({
      async get(name, key) {return clone(copy[name].get(key));},
      async all(name, sourceScope) {return [...copy[name].values()].filter(record => record.sourceScope === sourceScope).map(clone);},
      async put(name, record) {copy[name].set(record.key, clone(record));},
    });
    if (!current()) return null;
    for (const name of STORES) memory[name] = copy[name];
    return answer;
  }
  async function transaction(names, mode, action) {
    if (!current()) return null;
    if (durable()) {
      try {return await diskTransaction(names, mode, action);} catch (error) {
        if (!current()) return null;
        failed = true; reason = error.code === 'invalid_workbench_journal' ? 'journal_invalid' : 'storage_unavailable';
      }
    }
    return await memoryTransaction(action);
  }
  function draftRecord(raw) {
    const record = accepted(raw);
    if (!record) return {text: '', revision: 0};
    if (!version(record.revision) || record.revision < 1) invalid();
    return {text: validText(record.text), revision: record.revision};
  }
  async function writeDraftIn(io, text, expectedRevision) {
    const previous = draftRecord(await io.get('drafts', scope.key));
    if (previous.revision === Number.MAX_SAFE_INTEGER) invalid();
    if (previous.revision !== expectedRevision) return {ok: false, reason: 'revision_conflict', ...previous};
    const rawQuota = accepted(await io.get('drafts', quotaKey), scope.accountKey);
    if (rawQuota && (!version(rawQuota.count) || rawQuota.count > 100 || !version(rawQuota.bytes) || rawQuota.bytes > 2097152)) invalid();
    const count = (rawQuota?.count || 0) + (text ? 1 : 0) - (previous.text ? 1 : 0);
    const size = (rawQuota?.bytes || 0) + bytes(text) - bytes(previous.text);
    if (count > 100 || size > 2097152) return {ok: false, reason: 'draft_quota', ...previous};
    if (count < 0 || size < 0) invalid();
    const record = {text, revision: previous.revision + 1};
    await io.put('drafts', envelope(scope.key, {...record, ref: scope.ref}));
    await io.put('drafts', envelope(quotaKey, {count, bytes: size}, scope.accountKey));
    return {ok: true, ...record};
  }
  function pendingRecord(raw) {
    const record = accepted(raw);
    if (!record) return null;
    const operation = parseOperation({protocol: record.protocol, ref: record.ref, payload: record.payload, createdAt: record.createdAt});
    if (!sameRef(operation.ref, scope.ref) || operation.id !== record.id || !WORKBENCH_RECOVERY_STATES.includes(record.recoveryState) || !version(record.revision) || record.revision < 1) invalid();
    const fallback = operation.protocol === 'native_runtime_queue_fallback';
    if (fallback && record.receipt !== undefined || !fallback && record.result !== undefined) invalid();
    const receipt = nativeSessionId !== undefined && !fallback && record.receipt !== undefined
      ? parseRuntimeInputReceipt({receipt: record.receipt, request_id: 'journal'}, {
        session_id: nativeSessionId, operation: operation.protocol === 'native_runtime_steer' ? 'steer' : 'interrupt',
        runtime_generation: operation.payload.expected_runtime_generation}) : undefined;
    const fallbackResult = fallback && record.result !== undefined ? parseRuntimeInputQueueFallback(record.result, {
      receipt: {session_id: nativeSessionId, request_id: operation.payload.parent_request_id}}) : undefined;
    return {...operation, recoveryState: record.recoveryState, revision: record.revision,
      ...(receipt ? {receipt} : {}), ...(fallbackResult ? {result: fallbackResult} : {})};
  }
  function parentBoundFallback(value, parent, queue) {
    if (!parent || parent.receipt?.state !== 'rejected') invalid();
    return parseRuntimeInputQueueFallback(value, {receipt: {
      session_id: nativeSessionId, request_id: parent.receipt.request_id, command_id: parent.receipt.command_id,
      runtime_generation: parent.receipt.runtime_generation, reason_code: parent.receipt.reason_code,
      created_s: parent.receipt.created_s, ...(parent.receipt.completion_observed === true ? {completion_observed: true} : {}),
    }, queue});
  }
  const operationKey = id => JSON.stringify([scope.key, id]);
  async function saveOperationIn(io, operation) {
    const key = operationKey(operation.id), previous = pendingRecord(await io.get('pending_operations', key));
    if (previous) return workbenchOperationIdentity(previous) === workbenchOperationIdentity(operation)
      ? {ok: true, operation: previous} : {ok: false, reason: 'operation_identity_conflict', operation: previous};
    if (nativeSessionId !== undefined) {
      const operations = (await io.all('pending_operations', scope.key)).map(pendingRecord).filter(Boolean);
      const fallback = operation.protocol === 'native_runtime_queue_fallback';
      const parent = fallback && operations.find(value => value.protocol === 'native_runtime_steer' &&
        value.receipt?.request_id === operation.payload.parent_request_id);
      if (fallback && (!parent || parent.receipt.state !== 'rejected' || !parent.receipt.writer_blocked ||
          operations.some(value => value.payload.client_token === operation.payload.client_token ||
            value.protocol === 'native_runtime_queue_fallback' && value.payload.parent_request_id === operation.payload.parent_request_id))) {
        return {ok: false, reason: 'operation_parent_conflict'};
      }
      if (operations.some(value => value !== parent && (value.protocol === 'native_runtime_queue_fallback'
        ? !value.result : !value.receipt || ['pending', 'unknown'].includes(value.receipt.state) || value.receipt.writer_blocked))) {
        return {ok: false, reason: 'operation_pending'};
      }
    }
    const record = {...operation, revision: 1};
    await io.put('pending_operations', envelope(key, record));
    return {ok: true, operation: record};
  }
  function savedResult(answer, attemptedText) {
    if (!answer || !current()) return rejected();
    if (attemptedText !== undefined) localDraft = answer.ok ? null : {text: attemptedText, revision: answer.revision, storedText: answer.text, conflict: answer.reason === 'revision_conflict', reason: answer.reason};
    return {...result(answer), ...(!answer.ok ? {reason: answer.reason, durable: false} : {})};
  }
  const journal = {
    scope, status,
    subscribe(callback) {callbacks.add(callback); if (revoked) callback(); return () => callbacks.delete(callback);},
    readDraft() {return serial(async () => {
      if (!current()) return {...rejected(), text: '', revision: 0};
      const answer = await transaction(['drafts'], 'readonly', async io => draftRecord(await io.get('drafts', scope.key)));
      if (!answer || !current()) return {...rejected(), text: '', revision: 0};
      return localDraft ? {...result(answer), ...clone(localDraft), durable: false} : result(answer);
    });},
    writeDraft(text, {expectedRevision} = {}) {
      validText(text); if (!version(expectedRevision)) invalid();
      return serial(async () => savedResult(await transaction(['drafts'], 'readwrite', io => writeDraftIn(io, text, expectedRevision)), text));
    },
    readLayout() {return serial(async () => {
      const answer = await transaction(['pane_layouts'], 'readonly', async io => {
        const record = accepted(await io.get('pane_layouts', layoutKey), scope.accountKey);
        if (!record) return {refs: [], activeRef: null, revision: 0};
        if (!version(record.revision) || record.revision < 1) invalid();
        return {...validLayout({refs: record.refs, activeRef: record.activeRef}), revision: record.revision};
      });
      if (!answer || !current()) return {...rejected(), refs: [], activeRef: null, revision: 0};
      return localLayout ? {...result(answer), ...clone(localLayout), durable: false} : result(answer);
    });},
    writeLayout(value, {expectedRevision} = {}) {
      const layout = validLayout(value); if (!version(expectedRevision)) invalid();
      return serial(async () => {
        const answer = savedResult(await transaction(['pane_layouts'], 'readwrite', async io => {
          const old = accepted(await io.get('pane_layouts', layoutKey), scope.accountKey), revision = old?.revision || 0;
          if (!version(revision) || revision === Number.MAX_SAFE_INTEGER) invalid();
          if (revision !== expectedRevision) return {ok: false, reason: 'revision_conflict', revision};
          await io.put('pane_layouts', envelope(layoutKey, {...layout, revision: revision + 1}, scope.accountKey));
          return {ok: true, ...layout, revision: revision + 1};
        }));
        if (current()) localLayout = answer.ok ? null : {...layout, revision: answer.revision, conflict: true, reason: answer.reason};
        return answer;
      });
    },
    readPosition() {return serial(async () => {
      const answer = await transaction(['read_positions'], 'readonly', async io => {
        const record = accepted(await io.get('read_positions', scope.key));
        if (!record) return {position: null, revision: 0};
        if (!version(record.revision) || record.revision < 1) invalid();
        return {position: validPosition(record.position, scope.ref), revision: record.revision};
      });
      if (!answer || !current()) return {...rejected(), position: null, revision: 0};
      return localPosition ? {...result(answer), ...clone(localPosition), durable: false} : result(answer);
    });},
    writePosition(value, {expectedRevision} = {}) {
      const position = validPosition(value, scope.ref); if (!version(expectedRevision)) invalid();
      return serial(async () => {
        const answer = savedResult(await transaction(['read_positions'], 'readwrite', async io => {
          const old = accepted(await io.get('read_positions', scope.key)), revision = old?.revision || 0;
          if (!version(revision) || revision === Number.MAX_SAFE_INTEGER) invalid();
          if (revision !== expectedRevision) return {ok: false, reason: 'revision_conflict', revision};
          await io.put('read_positions', envelope(scope.key, {position, ref: scope.ref, revision: revision + 1}));
          return {ok: true, position, revision: revision + 1};
        }));
        if (current()) localPosition = answer.ok ? null : {position, revision: answer.revision, conflict: true, reason: answer.reason};
        return answer;
      });
    },
    readOperations() {return serial(async () => {
      const answer = await transaction(['pending_operations'], 'readonly', async io => {
        const operations = (await io.all('pending_operations', scope.key)).map(pendingRecord).filter(Boolean);
        for (const operation of operations.filter(value => value.protocol === 'native_runtime_queue_fallback' && value.result)) {
          const parent = operations.find(value => value.protocol === 'native_runtime_steer' &&
            value.receipt?.request_id === operation.payload.parent_request_id);
          parentBoundFallback(operation.result, parent);
          if (parent.receipt.writer_blocked) invalid();
        }
        return {operations: operations.sort((a, b) => a.createdAt - b.createdAt || a.id.localeCompare(b.id))};
      });
      return answer ? result(answer) : {...rejected(), operations: []};
    });},
    saveOperation(value) {
      const operation = parseOperation(value); if (!sameRef(operation.ref, scope.ref)) invalid();
      return serial(async () => savedResult(await transaction(['pending_operations'], 'readwrite', io => saveOperationIn(io, operation))));
    },
    beginOperation(value, {draftText, expectedDraftRevision} = {}) {
      const operation = parseOperation(value); validText(draftText);
      if (!sameRef(operation.ref, scope.ref) || !version(expectedDraftRevision)) invalid();
      return serial(async () => savedResult(await transaction(['drafts', 'pending_operations'], 'readwrite', async io => {
        const previous = pendingRecord(await io.get('pending_operations', operationKey(operation.id)));
        if (previous && workbenchOperationIdentity(previous) !== workbenchOperationIdentity(operation)) return {ok: false, reason: 'operation_identity_conflict'};
        const draft = await writeDraftIn(io, draftText, expectedDraftRevision);
        if (!draft.ok) return draft;
        const saved = await saveOperationIn(io, operation);
        return {...draft, operation: saved.operation};
      }), draftText));
    },
    setOperationRecovery(id, state) {
      if (typeof id !== 'string' || !WORKBENCH_RECOVERY_STATES.includes(state)) invalid();
      return serial(async () => savedResult(await transaction(['pending_operations'], 'readwrite', async io => {
        const key = operationKey(id), previous = pendingRecord(await io.get('pending_operations', key));
        if (!previous) return {ok: false, reason: 'operation_not_found'};
        if (previous.recoveryState === 'confirmed') return {ok: true, operation: previous};
        if (previous.revision === Number.MAX_SAFE_INTEGER) invalid();
        const record = {...previous, recoveryState: state, revision: previous.revision + 1};
        await io.put('pending_operations', envelope(key, record)); return {ok: true, operation: record};
      })));
    },
    confirmOperation(id) {return this.setOperationRecovery(id, 'confirmed');},
    clearAccount() {return clearWorkbenchJournalAccount({apiOrigin: scope.origin, accountId: scope.accountId, indexedDB, storage, timeoutMs});},
    dispose() {
      if (disposed) return;
      disposed = true; clearMemory(); lifetime.dispose(); callbacks.clear(); identitySignal?.removeEventListener('abort', onIdentity);
      dbPromise?.then(db => db.close(), () => {});
    },
  };
  if (nativeSessionId !== undefined) {
    // Only pending runtime operations use the source-session namespace. Do
    // not expose draft/layout/position writers accepting an internal ref.
    return {
      scope, status, subscribe: journal.subscribe, readOperations: journal.readOperations,
      saveOperation: journal.saveOperation, setOperationRecovery: journal.setOperationRecovery,
      confirmOperation: journal.confirmOperation, clearAccount: journal.clearAccount, dispose: journal.dispose,
      noteReceipt(id, value) {
        return serial(async () => savedResult(await transaction(['pending_operations'], 'readwrite', async io => {
          const key = operationKey(id), previous = pendingRecord(await io.get('pending_operations', key));
          if (!previous || previous.protocol === 'native_runtime_queue_fallback') return {ok: false, reason: 'operation_not_found'};
          const receipt = parseRuntimeInputReceipt({receipt: value, request_id: 'journal'}, {
            session_id: nativeSessionId, operation: previous.protocol === 'native_runtime_steer' ? 'steer' : 'interrupt',
            runtime_generation: previous.payload.expected_runtime_generation,
            request_id: previous.receipt?.request_id, command_id: previous.receipt?.command_id});
          const old = previous.receipt;
          if (old && (old.state !== 'pending' && (old.state !== receipt.state || old.reason_code !== receipt.reason_code) ||
              old.writer_blocked === false && receipt.writer_blocked || old.completion_observed === true && receipt.completion_observed !== true)) {
            return {ok: false, reason: 'operation_receipt_conflict', operation: previous};
          }
          if (previous.revision === Number.MAX_SAFE_INTEGER) invalid();
          const record = {...previous, receipt, revision: previous.revision + 1};
          await io.put('pending_operations', envelope(key, record));
          return {ok: true, operation: record};
        })));
      },
      noteFallbackReceipt(id, value) {
        return serial(async () => savedResult(await transaction(['pending_operations'], 'readwrite', async io => {
          const key = operationKey(id), previous = pendingRecord(await io.get('pending_operations', key));
          if (!previous || previous.protocol !== 'native_runtime_queue_fallback') return {ok: false, reason: 'operation_not_found'};
          const operations = (await io.all('pending_operations', scope.key)).map(pendingRecord).filter(Boolean);
          const parent = operations.find(row => row.protocol === 'native_runtime_steer' &&
            row.receipt?.request_id === previous.payload.parent_request_id);
          if (!parent || parent.receipt.state !== 'rejected') return {ok: false, reason: 'operation_parent_conflict'};
          const result = parentBoundFallback(value, parent, previous.result?.queue);
          if (previous.revision === Number.MAX_SAFE_INTEGER || parent.revision === Number.MAX_SAFE_INTEGER) invalid();
          // Parent release and child proof are committed together so a reload
          // cannot retain a blocked parent after observing a queue association.
          const record = {...previous, result, revision: previous.revision + 1};
          await io.put('pending_operations', envelope(key, record));
          await io.put('pending_operations', envelope(operationKey(parent.id), {
            ...parent, receipt: result.receipt, revision: parent.revision + 1,
          }));
          return {ok: true, operation: record};
        })));
      },
    };
  }
  return journal;
}
