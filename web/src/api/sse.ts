import { useEffect, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import type { StatusType } from "../components/ui/StatusIndicator";

function extractSessionId(raw: string): string | undefined {
  if (!raw) return undefined;
  try {
    const parsed = JSON.parse(raw) as Record<string, unknown>;
    if (typeof parsed.session_id === "string") return parsed.session_id;
    if (typeof parsed.id === "string") return parsed.id;
    const evt = parsed.event as Record<string, unknown> | undefined;
    if (evt && typeof evt.session_id === "string") return evt.session_id;
    const sess = parsed.session as Record<string, unknown> | undefined;
    if (sess && typeof sess.id === "string") return sess.id;
  } catch {
    return undefined;
  }
  return undefined;
}

export function useFleetSSE(enabled: boolean): StatusType {
  const queryClient = useQueryClient();
  const [status, setStatus] = useState<StatusType>(enabled ? "connecting" : "offline");

  useEffect(() => {
    if (!enabled) {
      setStatus("offline");
      return;
    }

    setStatus("connecting");
    const source = new EventSource("/api/v1/stream", { withCredentials: true });

    const onOpen = () => setStatus("online");

    const onError = () => {
      if (source.readyState === EventSource.CONNECTING) {
        setStatus("connecting");
      } else {
        setStatus("offline");
      }
    };

    const onNodeUpdated = () => {
      void queryClient.invalidateQueries({ queryKey: ["nodes"] });
    };

    const onSessionUpdated = () => {
      void queryClient.invalidateQueries({ queryKey: ["sessions"] });
    };

    const onSessionEvent = (ev: MessageEvent<string>) => {
      const sessionId = extractSessionId(ev.data);
      if (sessionId) {
        void queryClient.invalidateQueries({ queryKey: ["session-events", sessionId] });
      } else {
        void queryClient.invalidateQueries({ queryKey: ["session-events"] });
      }
      void queryClient.invalidateQueries({ queryKey: ["sessions"] });
    };

    const onCommandUpdated = (ev: MessageEvent<string>) => {
      const sessionId = extractSessionId(ev.data);
      if (sessionId) {
        void queryClient.invalidateQueries({ queryKey: ["session-events", sessionId] });
      }
      void queryClient.invalidateQueries({ queryKey: ["sessions"] });
    };

    source.addEventListener("open", onOpen);
    source.addEventListener("error", onError);
    source.addEventListener("node.updated", onNodeUpdated as EventListener);
    source.addEventListener("session.updated", onSessionUpdated as EventListener);
    source.addEventListener("session.event", onSessionEvent as EventListener);
    source.addEventListener("command.updated", onCommandUpdated as EventListener);

    return () => {
      source.removeEventListener("open", onOpen);
      source.removeEventListener("error", onError);
      source.removeEventListener("node.updated", onNodeUpdated as EventListener);
      source.removeEventListener("session.updated", onSessionUpdated as EventListener);
      source.removeEventListener("session.event", onSessionEvent as EventListener);
      source.removeEventListener("command.updated", onCommandUpdated as EventListener);
      source.close();
    };
  }, [enabled, queryClient]);

  return status;
}
