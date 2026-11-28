// Public directory traversal only. Authorization and identity stay server-owned.
export async function readSessionDirectory(api, {machine, capability, cursor = null, signal}, onProgress) {
  const visited = new Set();
  const maxPages = capability ? 5 : 1;
  let next = cursor;
  for (let page = 0; page < maxPages; page++) {
    signal?.throwIfAborted();
    visited.add(next);
    const result = await api.listSessions({machine, limit: capability ? 1000 : 100, cursor: next,
      ...(capability ? {capability} : {})}, {signal});
    signal?.throwIfAborted();
    if (result.has_more && (!result.next_cursor || visited.has(result.next_cursor))) {
      throw new Error('会话目录游标未推进，请刷新重试');
    }
    onProgress?.(page + 1);
    if (result.sessions.length || !result.has_more || page + 1 === maxPages) return result;
    next = result.next_cursor;
  }
}
