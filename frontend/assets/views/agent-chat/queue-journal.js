// IndexedDB contains only this account's local drafts and immutable request bodies.
// A missing/blocked store keeps a visible in-memory recovery record; it never causes a POST.
const clone = value => JSON.parse(JSON.stringify(value));
const empty = () => ({draft:'',operations:[]});
export const queueOperationKey = operation => operation?.body?.client_token || operation?.body?.request_id;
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
export function createQueueJournal({apiOrigin,accountId,sessionId,indexedDB = globalThis.indexedDB}) {
  let origin;
  try { const url = new URL(apiOrigin, globalThis.location?.href || 'http://localhost'); origin = url.origin + url.pathname.replace(/\/+$/, ''); }
  catch (_) { origin = String(apiOrigin || ''); }
  const accountScope = JSON.stringify([origin,accountId]);
  const scope = JSON.stringify([origin,accountId,sessionId]);
  // Token-authenticated operators can be authorized without an account.id
  // DTO. Never invent an actor scope from a token or email: keep that view's
  // drafts and frozen operations in memory only. Stable account IDs enable
  // IndexedDB persistence and cross-refresh recovery.
  let durabilityReason = !accountId ? 'account_identity_unavailable' : !indexedDB || !sessionId ? 'storage_unavailable' : '';
  let memory = empty(), dbPromise, unavailable = !!durabilityReason, revoked = false, epoch = 0, clearPromise = Promise.resolve();
  async function database() {
    if (unavailable) throw new Error('local_storage_unavailable');
    if (!dbPromise) dbPromise = new Promise((resolve,reject) => {
      const request = indexedDB.open('fleet-prompt-queue-v1',1);
      let settled = false;
      const timer = setTimeout(() => {settled = true; reject(new Error('local_storage_blocked'));},3000);
      request.onupgradeneeded = () => { if (!request.result.objectStoreNames.contains('sessions')) request.result.createObjectStore('sessions'); };
      request.onsuccess = () => {clearTimeout(timer); if (settled) request.result.close(); else resolve(request.result);};
      request.onerror = request.onblocked = () => {clearTimeout(timer);settled = true;reject(new Error('local_storage_unavailable'));};
    });
    return dbPromise;
  }
  async function transaction(change, {read = false, account = false} = {}) {
    const version = epoch;
    try {
      const db = await database();
      if (!account && (revoked || version !== epoch)) return null;
      return await new Promise((resolve,reject) => {
        const tx = db.transaction('sessions',read ? 'readonly' : 'readwrite'), store = tx.objectStore('sessions');
        let result = memory;
        tx.oncomplete = () => resolve(account || !revoked && version === epoch ? result : null);
        tx.onerror = tx.onabort = () => reject(new Error('local_storage_unavailable'));
        if (account) {
          const request = store.openCursor();
          request.onsuccess = () => { const cursor = request.result; if (!cursor) return;
            if (cursor.value?.accountScope === accountScope) cursor.delete(); cursor.continue(); };
          result = empty(); return;
        }
        const request = store.get(scope);
        request.onsuccess = () => {
          if (revoked || version !== epoch) {result = null;return;}
          result = safeRecord(request.result);
          if (!read) {result = change(result);store.put({...result,accountScope},scope);}
        };
      });
    } catch (_) { unavailable = true;durabilityReason ||= 'storage_unavailable';return null; }
  }
  async function update(change) {
    if (revoked) return false;
    const version = epoch;
    // Keep the original frozen request available even when persistence fails.
    memory = change(clone(memory));
    const result = await transaction(change);
    if (result && !revoked && version === epoch) memory = result;
    return result !== null && !revoked && version === epoch;
  }
  return {
    durabilityReason:() => durabilityReason,
    async read() { if (revoked) return {...empty(),durable:false,durabilityReason};const version = epoch;const result = await transaction(null,{read:true}); if (result && version === epoch && !revoked) memory = result; return {...clone(memory),durable:result !== null,durabilityReason}; },
    setDraft(text) { return update(record => ({...record,draft:[...String(text)].slice(0,2000).join('')})); },
    saveOperation(operation) { const saved = safeOperation(operation); if (!saved) return Promise.resolve(false);
      return update(record => ({...record,operations:[...record.operations.filter(op => queueOperationKey(op) !== queueOperationKey(saved)),saved].slice(-10)})); },
    removeOperation(key) { return update(record => ({...record,operations:record.operations.filter(op => queueOperationKey(op) !== key)})); },
    clear() { return update(empty); },
    async clearAccount() {revoked = true;epoch++;memory = empty();clearPromise = transaction(null,{account:true});return await clearPromise !== null;},
    async reauthorize() {await clearPromise;epoch++;revoked = false;memory = empty();return true;},
  };
}
