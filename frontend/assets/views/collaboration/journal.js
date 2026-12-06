/* One pending original Workflow operation per account/tab. No bearer credentials. */
export async function collaborationJournalKey({accountId, apiOrigin}) {
  if (typeof accountId !== 'string' || !accountId) return null;
  const origin = new URL(apiOrigin || '/api', window.location.href).href;
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(JSON.stringify([origin, accountId])));
  return 'fleet.collaboration.v1.' + [...new Uint8Array(digest)].map(value => value.toString(16).padStart(2, '0')).join('');
}
export function createCollaborationJournal({key, storage = globalThis.sessionStorage} = {}) {
  let memory = null, revoked = false;
  return {
    async read() {
      if (revoked) return null;
      if (!key) return memory;
      const raw = storage.getItem(key); if (!raw) return null;
      if (raw.length > 32768) throw new Error('恢复记录超过读取上限');
      return JSON.parse(raw);
    },
    async save(operation) {
      if (revoked) return false;
      const raw = JSON.stringify(operation); if (raw.length > 32768) return false;
      if (key) storage.setItem(key, raw);
      memory = JSON.parse(raw); return true;
    },
    async clear() { memory = null; if (key) storage.removeItem(key); return true; },
    revoke() { revoked = true; memory = null; if (key) storage.removeItem(key); },
  };
}
export async function clearCollaborationJournalAccount({accountId, apiOrigin, storage = globalThis.sessionStorage} = {}) {
  const key=await collaborationJournalKey({accountId,apiOrigin}); if(key)storage.removeItem(key);
}
