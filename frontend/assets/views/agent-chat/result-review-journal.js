import {createWorkbenchLifetime, createNativeSessionScope} from '../workbench/scope.js';
import {clearWorkbenchJournalAccount} from '../workbench/journal.js';
import {createReviewCommentBody, editReviewCommentBody, deliverReviewCommentsBody,
  parseReviewCommentLookup, reviewSourcePathId, reviewCommentPathId} from '../../api/result-review-contracts.js';

// Private result namespace in the existing Workbench database. Account cleanup
// removes these records with the same accountScope index and lifetime tombstone.
const stores = ['drafts', 'pending_operations', 'pane_layouts', 'read_positions'];
const clone = value => value === undefined ? undefined : JSON.parse(JSON.stringify(value));
const emptyDraft = () => ({body: '', selection: null, commentId: null, revision: null});
const empty = () => ({draft: emptyDraft(), draftRevision: 0, operation: null});
const defaultStorage = () => {try {return globalThis.localStorage;} catch (_) {return null;}};
const integer = value => Number.isSafeInteger(value) && value >= 0;
function invalid() {const error = new Error('invalid_result_review_journal'); error.code = 'invalid_result_review_journal'; throw error;}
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
function draftValue(value) {
  if (!value || typeof value.body !== 'string' || [...value.body].length > 2000 || new TextEncoder().encode(value.body).length > 8000 || value.body.includes('\0')) invalid();
  const result = {body: value.body, selection: value.selection || null, commentId: value.commentId || null, revision: value.revision || null};
  if (result.selection) {
    const source = result.selection;
    createReviewCommentBody({client_token: 'journal', body: 'selection', result_digest: source.result_digest || 'a'.repeat(64),
      ...Object.fromEntries(['file_key', 'hunk_digest', 'side', 'start_line', 'end_line'].map(key => [key, source[key]]))});
    result.selection = Object.fromEntries(['result_digest','file_key','hunk_digest','side','start_line','end_line','quote'].filter(key => Object.hasOwn(source,key)).map(key => [key,source[key]]));
    if (source.quote !== undefined && (typeof source.quote !== 'string' || new TextEncoder().encode(source.quote).length > 102400)) invalid();
  }
  if (result.commentId) {reviewCommentPathId(result.commentId); editReviewCommentBody({client_token: 'journal', expected_revision: result.revision, body: 'revision'});}
  else if (result.revision !== null) invalid();
  return result;
}
function operationValue(value, resultDigest) {
  if (value === null) return null;
  if (!value || !['create','edit','deliver'].includes(value.kind) || !integer(value.createdAt) || !['pending','not_found','resolved','rejected',undefined].includes(value.status)) invalid();
  const body = value.kind === 'create' ? createReviewCommentBody(value.body) : value.kind === 'edit' ? editReviewCommentBody(value.body) : deliverReviewCommentsBody(value.body);
  if (value.kind === 'create' && body.result_digest !== resultDigest || value.clientToken !== undefined && value.clientToken !== body.client_token) invalid();
  const result = {kind: value.kind, clientToken: body.client_token, body: clone(body), createdAt: value.createdAt, status: value.status || 'pending'};
  if (value.kind === 'edit') {result.commentId = reviewCommentPathId(value.commentId); if (value.target) result.target = draftValue({body: '', selection: value.target}).selection;}
  if (value.proof) result.proof = parseReviewCommentLookup(value.proof, {kind: result.kind, ...(result.kind === 'create' ? {revision: '1'} : {}),
    ...(result.kind === 'edit' ? {comment_id: result.commentId, revision: String(BigInt(body.expected_revision) + 1n)} : {}),
    ...(result.kind === 'deliver' ? {comments: body.comments} : {})});
  if (result.status === 'resolved' && !result.proof || result.status !== 'resolved' && result.proof) invalid();
  if (result.status === 'rejected') {result.acknowledged = value.acknowledged === true; if (typeof value.reason !== 'string' || !/^[a-z][a-z0-9_]{0,127}$/.test(value.reason)) invalid(); result.reason = value.reason;}
  return result;
}
const identity = value => JSON.stringify([value.kind, value.commentId || null, value.body, value.target || null]);

export function createResultReviewJournal({apiOrigin, accountId, sessionId, commandId, resultDigest,
  indexedDB = globalThis.indexedDB, storage = defaultStorage(), identitySignal, timeoutMs = 3000} = {}) {
  reviewSourcePathId(commandId);
  if (typeof resultDigest !== 'string' || !/^[a-f0-9]{64}$/.test(resultDigest)) invalid();
  const scope = createNativeSessionScope({apiOrigin, accountId, sessionId});
  const sourceScope = JSON.stringify([scope.key, 'result_review', commandId, resultDigest]), key = sourceScope;
  const callbacks = new Set();
  let clearing, disposed = false, revoked = false, failed = false, dbPromise, memory = empty(), sequence = Promise.resolve(), draftRevision = 0;
  let reason = '';
  function revoke() {if (revoked) return; revoked = true; memory = empty(); for (const callback of [...callbacks]) callback();}
  const lifetime = createWorkbenchLifetime({scope, storage, onRevoke: revoke});
  reason = lifetime.reason || (!indexedDB ? 'storage_unavailable' : '');
  const current = () => !disposed && !revoked && !identitySignal?.aborted && lifetime.current();
  const durable = () => current() && !failed && !!indexedDB && lifetime.persistentCurrent();
  const status = () => ({durable: durable(), revoked: !current(), reason: !current() ? 'identity_revoked' : reason});
  const onIdentity = () => clearAccount(); identitySignal?.addEventListener('abort', onIdentity, {once: true}); if (identitySignal?.aborted) clearAccount();
  const serial = action => {const result = sequence.then(action); sequence = result.catch(() => {}); return result;};
  function recordValue(raw) {
    if (raw === undefined || raw.lifetime !== lifetime.token) return empty();
    if (raw.accountScope !== scope.accountKey || raw.sourceScope !== sourceScope || raw.key !== key || !integer(raw.draftRevision)) invalid();
    const draft = draftValue(raw.draft);
    if (draft.selection?.result_digest && draft.selection.result_digest !== resultDigest) invalid();
    return {draft, draftRevision: raw.draftRevision, operation: operationValue(raw.operation, resultDigest)};
  }
  async function transact(change) {
    if (!current() || failed) return null;
    if (!durable()) {
      const outcome = change(clone(memory));
      if (!current()) return null;
      memory = outcome.record; return {...clone(outcome), ...status()};
    }
    try {
      dbPromise ??= openDatabase(indexedDB, timeoutMs);
      const db = await dbPromise;
      if (!current()) return null;
      return await new Promise((resolve, reject) => {
        let tx, outcome, settled = false;
        const fail = error => {if (settled) return; settled = true; clearTimeout(timer); try {tx?.abort();} catch (_) {} reject(error);};
        const timer = setTimeout(() => fail(new Error('storage_blocked')), timeoutMs);
        try {
          tx = db.transaction('pending_operations', 'readwrite');
          tx.oncomplete = () => {if (settled) return; settled = true; clearTimeout(timer); if (!current()) {resolve(null); return;}
            memory = clone(outcome.record); resolve({...clone(outcome), ...status()});};
          tx.onerror = tx.onabort = () => fail(tx.error || new Error('storage_unavailable'));
          const store = tx.objectStore('pending_operations'), request = store.get(key);
          request.onsuccess = () => {
            try {
              if (!current()) {tx.abort(); return;}
              outcome = change(recordValue(request.result));
              if (outcome.write !== false) store.put({...outcome.record, key, sourceScope, accountScope: scope.accountKey, lifetime: lifetime.token});
            } catch (error) {fail(error);}
          };
        } catch (error) {fail(error);}
      });
    } catch (error) {
      if (current()) {failed = true; reason = error.code === 'invalid_result_review_journal' ? 'journal_invalid' : 'storage_unavailable';}
      // A failed/uncertain durable transaction must never authorize a POST.
      return null;
    }
  }
  const wrap = answer => answer ? {...answer, ...clone(answer.record), record: undefined} : {ok: false, ...empty(), ...status()};
  function clearAccount() {
    if (clearing) return clearing;
    clearing = clearWorkbenchJournalAccount({apiOrigin: scope.origin, accountId: scope.accountId, indexedDB, storage, timeoutMs});
    revoke(); return clearing;
  }
  const journal = {
    scope, status,
    subscribe(callback) {callbacks.add(callback); if (revoked) callback(); return () => callbacks.delete(callback);},
    read() {return serial(async () => {
      const answer = wrap(await transact(record => ({record, ok: true, write: false})));
      if (answer.ok) draftRevision = answer.draftRevision;
      return answer;
    });},
    setDraft(value) {
      const draft = draftValue(value);
      return serial(async () => {
        const expectedRevision = draftRevision;
        const answer = wrap(await transact(record => {
          if (record.draftRevision !== expectedRevision) return {record, ok: false, reason: 'draft_conflict', write: false};
          return {record: {...record, draft, draftRevision: record.draftRevision + 1}, ok: true};
        }));
        if (answer.ok) draftRevision = answer.draftRevision;
        return answer;
      });
    },
    reserve(value) {
      const operation = operationValue(value, resultDigest);
      if (!operation || operation.status !== 'pending') invalid();
      return serial(async () => wrap(await transact(record => {
        const previous = record.operation;
        if (previous && previous.status !== 'resolved' && !(previous.status === 'rejected' && previous.acknowledged)) return {record, ok: previous.clientToken === operation.clientToken && identity(previous) === identity(operation), dispatch: false, write: false};
        if (previous?.clientToken === operation.clientToken) return {record, ok: false, dispatch: false, write: false};
        return {record: {...record, operation}, ok: true, dispatch: true};
      })));
    },
    claimRetry(clientToken) {return serial(async () => wrap(await transact(record => {
      if (record.operation?.clientToken !== clientToken || record.operation.status !== 'not_found') return {record, ok: false, dispatch: false, write: false};
      return {record: {...record, operation: {...record.operation, status: 'pending'}}, ok: true, dispatch: true};
    })));},
    reject(clientToken, reason) {return serial(async () => wrap(await transact(record => {
      if (record.operation?.clientToken !== clientToken || record.operation.status === 'resolved' || !/^[a-z][a-z0-9_]{0,127}$/.test(reason)) return {record, ok: false, write: false};
      return {record: {...record, operation: {...record.operation, status: 'rejected', reason, acknowledged: false}}, ok: true};
    })));},
    acknowledgeRejected(clientToken) {return serial(async () => wrap(await transact(record => {
      if (record.operation?.clientToken !== clientToken || record.operation.status !== 'rejected') return {record, ok: false, write: false};
      return {record: {...record, operation: {...record.operation, acknowledged: true}}, ok: true};
    })));},
    noteNotFound(clientToken) {return serial(async () => wrap(await transact(record => {
      if (record.operation?.clientToken !== clientToken || record.operation.status === 'resolved') return {record, ok: false, write: false};
      return {record: {...record, operation: {...record.operation, status: 'not_found'}}, ok: true};
    })));},
    resolve(clientToken, value) {return serial(async () => wrap(await transact(record => {
      const operation = record.operation;
      if (operation?.clientToken !== clientToken) return {record, ok: false, write: false};
      const expected = {kind: operation.kind, ...(operation.kind === 'create' ? {revision: '1'} : {}), ...(operation.commentId ? {comment_id: operation.commentId, revision: String(BigInt(operation.body.expected_revision) + 1n)} : {}),
        ...(operation.kind === 'deliver' ? {comments: operation.body.comments, queue: operation.proof?.queue,
          delivery_id: operation.proof?.operation.delivery_id, item_id: operation.proof?.operation.item_id} : {})};
      const proof = parseReviewCommentLookup(value, expected);
      if (operation.proof && operation.kind !== 'deliver' && JSON.stringify(operation.proof.operation) !== JSON.stringify(proof.operation)) invalid();
      return {record: {...record, operation: {...operation, status: 'resolved', proof}}, ok: true};
    })));},
    clearDraft() {return journal.setDraft(emptyDraft());},
    clearAccount,
    dispose() {if (disposed) return; disposed = true; memory = empty(); callbacks.clear(); lifetime.dispose(); identitySignal?.removeEventListener('abort', onIdentity); dbPromise?.then(db => db.close()).catch(() => {});},
  };
  return journal;
}
