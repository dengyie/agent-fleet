import { useEffect, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import type { StatusType } from "../components/ui/StatusIndicator";
import type { TranscriptEvent } from "./types";

export type AssistantEventListener = (event: TranscriptEvent) => void;

const assistantEventListeners = new Set<AssistantEventListener>();

export function subscribeAssistantEvents(listener: AssistantEventListener): () => void {
  assistantEventListeners.add(listener);
  return () => {
    assistantEventListeners.delete(listener);
  };
}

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

    const onSessionUpdated = (ev: MessageEvent<string>) => {
      const sessionId = extractSessionId(ev.data);
      void queryClient.invalidateQueries({ queryKey: ["sessions"] });
      if (sessionId) {
        void queryClient.invalidateQueries({ queryKey: ["session-queue", sessionId] });
        void queryClient.invalidateQueries({ queryKey: ["session-turns", sessionId] });
      } else {
        void queryClient.invalidateQueries({ queryKey: ["session-queue"] });
        void queryClient.invalidateQueries({ queryKey: ["session-turns"] });
      }
    };

    const onQueueUpdated = (ev: MessageEvent<string>) => {
      const sessionId = extractSessionId(ev.data);
      if (sessionId) {
        void queryClient.invalidateQueries({ queryKey: ["session-queue", sessionId] });
      } else {
        void queryClient.invalidateQueries({ queryKey: ["session-queue"] });
      }
      void queryClient.invalidateQueries({ queryKey: ["sessions"] });
    };

    const onTurnUpdated = (ev: MessageEvent<string>) => {
      const sessionId = extractSessionId(ev.data);
      if (sessionId) {
        void queryClient.invalidateQueries({ queryKey: ["session-turns", sessionId] });
        void queryClient.invalidateQueries({ queryKey: ["session-events", sessionId] });
      } else {
        void queryClient.invalidateQueries({ queryKey: ["session-turns"] });
      }
    };

    const onCommentUpdated = (ev: MessageEvent<string>) => {
      const sessionId = extractSessionId(ev.data);
      if (sessionId) {
        void queryClient.invalidateQueries({ queryKey: ["session-comments", sessionId] });
      } else {
        void queryClient.invalidateQueries({ queryKey: ["session-comments"] });
      }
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
        void queryClient.invalidateQueries({ queryKey: ["session-turns", sessionId] });
      }
      void queryClient.invalidateQueries({ queryKey: ["sessions"] });
    };

    const onAssistantEvent = (ev: MessageEvent<string>) => {
      let parsed: Partial<TranscriptEvent> | null = null;
      try {
        parsed = JSON.parse(ev.data) as Partial<TranscriptEvent>;
      } catch {
        parsed = null;
      }

      if (parsed && typeof parsed.session_id === "string" && typeof parsed.kind === "string") {
        const transcriptEv: TranscriptEvent = {
          event_id: parsed.event_id ?? `${parsed.session_id}-${parsed.seq ?? Date.now()}`,
          session_id: parsed.session_id,
          seq: typeof parsed.seq === "number" ? parsed.seq : 0,
          kind: parsed.kind,
          payload: parsed.payload ?? {},
          emitted_at: parsed.emitted_at ?? new Date().toISOString(),
        };
        for (const listener of assistantEventListeners) {
          listener(transcriptEv);
        }
      }

      const sessionId = parsed?.session_id ?? extractSessionId(ev.data);
      const kind = parsed?.kind;
      if (!kind || kind === "assistant_message" || kind === "error") {
        if (sessionId) {
          void queryClient.invalidateQueries({ queryKey: ["assistant-messages", sessionId] });
        } else {
          void queryClient.invalidateQueries({ queryKey: ["assistant-messages"] });
        }
        void queryClient.invalidateQueries({ queryKey: ["assistant-sessions"] });
      }
    };

    const onWorkflowUpdated = (ev: MessageEvent<string>) => {
      let jobId: string | undefined;
      try {
        const parsed = JSON.parse(ev.data) as {
          job?: { id?: string };
          job_id?: string;
          id?: string;
        };
        jobId = parsed.job?.id ?? parsed.job_id ?? parsed.id;
      } catch {
        jobId = undefined;
      }

      void queryClient.invalidateQueries({ queryKey: ["workflows"] });
      if (jobId) {
        void queryClient.invalidateQueries({ queryKey: ["workflow", jobId] });
        void queryClient.invalidateQueries({ queryKey: ["artifacts", jobId] });
      } else {
        void queryClient.invalidateQueries({ queryKey: ["workflow"] });
      }
    };

    const onMuseUpdated = (ev: MessageEvent<string>) => {
      let accountId: string | undefined;
      try {
        const parsed = JSON.parse(ev.data) as { account_id?: string; id?: string };
        accountId = parsed.account_id ?? parsed.id;
      } catch {
        accountId = undefined;
      }
      void queryClient.invalidateQueries({ queryKey: ["muse-accounts"] });
      if (accountId) {
        void queryClient.invalidateQueries({ queryKey: ["muse-sessions", accountId] });
        void queryClient.invalidateQueries({ queryKey: ["muse-approvals", accountId] });
      } else {
        void queryClient.invalidateQueries({ queryKey: ["muse-sessions"] });
        void queryClient.invalidateQueries({ queryKey: ["muse-approvals"] });
      }
    };

    const onServiceUpdated = () => {
      void queryClient.invalidateQueries({ queryKey: ["services"] });
    };

    const onIncidentUpdated = () => {
      void queryClient.invalidateQueries({ queryKey: ["incidents"] });
      void queryClient.invalidateQueries({ queryKey: ["services"] });
    };

    source.addEventListener("open", onOpen);
    source.addEventListener("error", onError);
    source.addEventListener("node.updated", onNodeUpdated as EventListener);
    source.addEventListener("session.updated", onSessionUpdated as EventListener);
    source.addEventListener("queue.updated", onQueueUpdated as EventListener);
    source.addEventListener("turn.updated", onTurnUpdated as EventListener);
    source.addEventListener("turn.completed", onTurnUpdated as EventListener);
    source.addEventListener("comment.updated", onCommentUpdated as EventListener);
    source.addEventListener("session.event", onSessionEvent as EventListener);
    source.addEventListener("command.updated", onCommandUpdated as EventListener);
    source.addEventListener("assistant.event", onAssistantEvent as EventListener);
    source.addEventListener("workflow.updated", onWorkflowUpdated as EventListener);
    source.addEventListener("muse.updated", onMuseUpdated as EventListener);
    source.addEventListener("service.updated", onServiceUpdated as EventListener);
    source.addEventListener("incident.updated", onIncidentUpdated as EventListener);

    return () => {
      source.removeEventListener("open", onOpen);
      source.removeEventListener("error", onError);
      source.removeEventListener("node.updated", onNodeUpdated as EventListener);
      source.removeEventListener("session.updated", onSessionUpdated as EventListener);
      source.removeEventListener("queue.updated", onQueueUpdated as EventListener);
      source.removeEventListener("turn.updated", onTurnUpdated as EventListener);
      source.removeEventListener("turn.completed", onTurnUpdated as EventListener);
      source.removeEventListener("comment.updated", onCommentUpdated as EventListener);
      source.removeEventListener("session.event", onSessionEvent as EventListener);
      source.removeEventListener("command.updated", onCommandUpdated as EventListener);
      source.removeEventListener("assistant.event", onAssistantEvent as EventListener);
      source.removeEventListener("workflow.updated", onWorkflowUpdated as EventListener);
      source.removeEventListener("muse.updated", onMuseUpdated as EventListener);
      source.removeEventListener("service.updated", onServiceUpdated as EventListener);
      source.removeEventListener("incident.updated", onIncidentUpdated as EventListener);
      source.close();
    };
  }, [enabled, queryClient]);

  return status;
}
