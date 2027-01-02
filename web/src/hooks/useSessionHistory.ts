import { useEffect, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api, ApiError } from "../api/client";
import { mergeSessionEvents } from "../api/sessionEvents";
import type { SessionEventsResponse, TranscriptEvent } from "../api/types";

export function useSessionHistory(sessionId: string | null, sessionStatus?: string) {
  const client = useQueryClient();
  const key = ["session-events", sessionId] as const;
  const isActive =
    !sessionStatus ||
    sessionStatus === "running" ||
    sessionStatus === "waiting_approval" ||
    sessionStatus === "waiting_input";
  const olderRequest = useRef<{ controller: AbortController; done: Promise<void> } | null>(null);
  const [loadingOlder, setLoadingOlder] = useState(false);
  const [historyError, setHistoryError] = useState<string | null>(null);
  useEffect(() => {
    setLoadingOlder(false);
    setHistoryError(null);
    return () => {
      olderRequest.current?.controller.abort();
      olderRequest.current = null;
    };
  }, [sessionId]);
  const query = useQuery({
    queryKey: key,
    enabled: Boolean(sessionId),
    retry: false,
    queryFn: async ({ signal }) => {
      // Serialize live reads behind a cold-page write, so a stale snapshot cannot
      // overwrite the history that the user just loaded.
      await olderRequest.current?.done;
      signal.throwIfAborted();
      const previous = client.getQueryData<SessionEventsResponse>(key);
      // A cold native source can return a live cursor while unavailable. Keep
      // that cursor for incremental reads, but re-anchor from tail once the
      // node comes back so native history is seeded without a full reload.
      const needsColdReanchor = Boolean(
        previous?.cold_source === "unavailable" &&
        previous.history_gap &&
        !previous.events.some(e => e.kind !== "user_message")
      );
      if (!previous?.live_cursor || needsColdReanchor) return api.getSessionEvents(sessionId!, undefined, signal);
      let cursor = previous.live_cursor;
      let fetchedEvents: TranscriptEvent[] = [];
      let historyGap = previous.history_gap;
      try {
        while (true) {
          const page = await api.getSessionEvents(sessionId!, { after_cursor: cursor }, signal);
          fetchedEvents = mergeSessionEvents(fetchedEvents, page.events);
          historyGap = historyGap || page.history_gap;
          const next = page.next_after_cursor || page.live_cursor;
          if (page.has_more && (!next || next === cursor)) throw new Error("实时分页未返回新的位置，请重新加载历史");
          cursor = next || cursor;
          if (!page.has_more) {
            // Another pane can load this session's older page while we await I/O.
            const current = client.getQueryData<SessionEventsResponse>(key) ?? previous;
            if (
              fetchedEvents.length === 0 &&
              cursor === current.live_cursor &&
              (current.history_gap || !historyGap)
            ) {
              return current;
            }
            return { ...current, events: mergeSessionEvents(current.events, fetchedEvents), live_cursor: cursor, history_gap: current.history_gap || historyGap };
          }
        }
      } catch (error) {
        if (!(error instanceof ApiError && error.status === 410)) throw error;
        const tail = await api.getSessionEvents(sessionId!, undefined, signal);
        return { ...tail, recovery_notice: "实时位置已过期，已重新加载最近历史；较早内容可重新加载。" };
      }
    },
    gcTime: 60_000,
    // Poll active sessions tightly; relax polling for settled sessions since SSE covers live updates.
    refetchInterval: isActive ? 10_000 : 60_000,
  });
  const loadOlder = async () => {
    const before = client.getQueryData<SessionEventsResponse>(key)?.before_cursor;
    if (!sessionId || !before || olderRequest.current) return;
    const controller = new AbortController();
    let finish!: () => void;
    const done = new Promise<void>(resolve => { finish = resolve; });
    olderRequest.current = { controller, done };
    setLoadingOlder(true);
    setHistoryError(null);
    try {
      await client.cancelQueries({ queryKey: key, exact: true });
      const page = await api.getSessionEvents(sessionId, { before_cursor: before }, controller.signal);
      client.setQueryData<SessionEventsResponse>(key, current => current ? {
        ...current,
        events: mergeSessionEvents(page.events, current.events),
        before_cursor: page.before_cursor,
        has_more: page.has_more,
        history_gap: current.history_gap || page.history_gap,
        cold_source: page.cold_source,
      } : page);
    } catch (error) {
      if (controller.signal.aborted) return;
      if (error instanceof ApiError && error.status === 410) {
        try {
          const tail = await api.getSessionEvents(sessionId, undefined, controller.signal);
          client.setQueryData(key, { ...tail, recovery_notice: "历史位置已过期，已重新加载最近历史。" });
        } catch (recoveryError) {
          if (!controller.signal.aborted) setHistoryError(recoveryError instanceof Error ? recoveryError.message : "重新加载历史失败");
        }
      } else setHistoryError(error instanceof Error ? error.message : "加载更早历史失败");
    } finally {
      if (olderRequest.current?.controller === controller) {
        olderRequest.current = null;
        setLoadingOlder(false);
      }
      finish();
    }
  };
  return { query, loadOlder, loadingOlder, historyError };
}
