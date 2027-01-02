import { useEffect, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import type { StatusType } from "../components/ui/StatusIndicator";
import type {
  AGYLoginEvent,
  CommandUpdateEvent,
  QuestionRequest,
  SessionEventsResponse,
  TerminalExitEvent,
  TerminalOutputEvent,
  TranscriptEvent,
  WorkflowStepLog,
} from "./types";

export type AssistantEventListener = (event: TranscriptEvent) => void;
export type AGYLoginEventListener = (event: AGYLoginEvent) => void;
export type CommandUpdateListener = (event: CommandUpdateEvent) => void;
export type WorkflowStepLogListener = (log: WorkflowStepLog) => void;
export type TerminalStreamEvent =
  | { type: "output"; event: TerminalOutputEvent }
  | { type: "exit"; event: TerminalExitEvent };
export type TerminalEventListener = (ev: TerminalStreamEvent) => void;

const assistantEventListeners = new Set<AssistantEventListener>();
const agyLoginListeners = new Set<AGYLoginEventListener>();
const commandUpdateListeners = new Set<CommandUpdateListener>();
const workflowStepLogListeners = new Set<WorkflowStepLogListener>();
const terminalEventListeners = new Set<TerminalEventListener>();

export function subscribeAssistantEvents(listener: AssistantEventListener): () => void {
  assistantEventListeners.add(listener);
  return () => {
    assistantEventListeners.delete(listener);
  };
}

export function subscribeAGYLoginEvents(listener: AGYLoginEventListener): () => void {
  agyLoginListeners.add(listener);
  return () => {
    agyLoginListeners.delete(listener);
  };
}

export function subscribeCommandUpdates(listener: CommandUpdateListener): () => void {
  commandUpdateListeners.add(listener);
  return () => {
    commandUpdateListeners.delete(listener);
  };
}

export function subscribeWorkflowStepLogs(listener: WorkflowStepLogListener): () => void {
  workflowStepLogListeners.add(listener);
  return () => {
    workflowStepLogListeners.delete(listener);
  };
}

export function subscribeTerminalEvents(listener: TerminalEventListener): () => void {
  terminalEventListeners.add(listener);
  return () => {
    terminalEventListeners.delete(listener);
  };
}

function extractSessionId(raw: string): string | undefined {
  if (!raw) return undefined;
  try {
    const parsed = JSON.parse(raw) as Record<string, unknown>;
    if (typeof parsed.session_id === "string" && parsed.session_id) return parsed.session_id;
    if (typeof parsed.id === "string" && parsed.id) return parsed.id;
    const evt = parsed.event as Record<string, unknown> | undefined;
    if (evt && typeof evt.session_id === "string" && evt.session_id) return evt.session_id;
    const sess = parsed.session as Record<string, unknown> | undefined;
    if (sess && typeof sess.id === "string" && sess.id) return sess.id;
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
    let source: EventSource | null = null;
    let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
    let reconnectAttempt = 0;
    let hasOpenedOnce = false;
    const eventTimers = new Map<string, ReturnType<typeof setTimeout>>();
    const refreshingSessions = new Set<string>();
    const dirtySessions = new Set<string>();
    let closed = false;
    const hiddenDirtySessions = new Set<string>();
    let hiddenDirtyDirectory = false;
    const isPageHidden = () =>
      typeof document !== "undefined" && document.visibilityState === "hidden";

    const scheduleHistoryRefresh = (sessionId: string) => {
      // Skip fetching events for sessions that have no mounted UI observer.
      const existingQuery = queryClient.getQueryCache().find({
        queryKey: ["session-events", sessionId],
        exact: true,
      });
      if (!existingQuery || existingQuery.getObserversCount() === 0) return;
      if (isPageHidden()) {
        hiddenDirtySessions.add(sessionId);
        return;
      }
      dirtySessions.add(sessionId);
      if (eventTimers.has(sessionId) || refreshingSessions.has(sessionId)) return;
      eventTimers.set(sessionId, setTimeout(async () => {
        eventTimers.delete(sessionId);
        dirtySessions.delete(sessionId);
        refreshingSessions.add(sessionId);
        try {
          const key = ["session-events", sessionId];
          const joinedExistingRead = queryClient.getQueryState(key)?.fetchStatus === "fetching";
          await queryClient.invalidateQueries({ queryKey: key }, { cancelRefetch: false });
          // The request we joined may have taken its snapshot before this event.
          if (joinedExistingRead) dirtySessions.add(sessionId);
        } finally {
          refreshingSessions.delete(sessionId);
          if (!closed && dirtySessions.has(sessionId)) scheduleHistoryRefresh(sessionId);
        }
      }, 100));
    };
    let sessionsInvalidateTimer: ReturnType<typeof setTimeout> | null = null;

    const scheduleSessionsInvalidate = () => {
      if (isPageHidden()) {
        hiddenDirtyDirectory = true;
        return;
      }
      if (sessionsInvalidateTimer !== null) return;
      sessionsInvalidateTimer = setTimeout(() => {
        sessionsInvalidateTimer = null;
        void queryClient.invalidateQueries({ queryKey: ["session-directory"] });
      }, 250);
    };

    const onVisibilityChange = () => {
      if (closed || isPageHidden()) return;
      if (hiddenDirtyDirectory) {
        hiddenDirtyDirectory = false;
        scheduleSessionsInvalidate();
      }
      if (hiddenDirtySessions.size > 0) {
        const pending = Array.from(hiddenDirtySessions);
        hiddenDirtySessions.clear();
        for (const sid of pending) {
          scheduleHistoryRefresh(sid);
        }
      }
    };
    if (typeof document !== "undefined") {
      document.addEventListener("visibilitychange", onVisibilityChange);
    }

    const onOpen = () => {
      setStatus("online");
      reconnectAttempt = 0;
      if (!hasOpenedOnce) {
        hasOpenedOnce = true;
        return;
      }
      void queryClient.invalidateQueries({ queryKey: ["session-events"] });
      void queryClient.invalidateQueries({ queryKey: ["session-detail"] });
      void queryClient.invalidateQueries({ queryKey: ["session-directory"] });
      void queryClient.invalidateQueries({ queryKey: ["session-turns"] });
      void queryClient.invalidateQueries({ queryKey: ["session-questions"] });
      void queryClient.invalidateQueries({ queryKey: ["session-approvals"] });
      void queryClient.invalidateQueries({ queryKey: ["session-queue"] });
      void queryClient.invalidateQueries({ queryKey: ["nodes"] });
      void queryClient.invalidateQueries({ queryKey: ["workflows"] });
      void queryClient.invalidateQueries({ queryKey: ["workflow"] });
      void queryClient.invalidateQueries({ queryKey: ["muse-sessions"] });
    };

    const onError = () => {
      if (closed) return;
      hasOpenedOnce = true;
      if (source && source.readyState === EventSource.CONNECTING) {
        setStatus("connecting");
        return;
      }
      setStatus("offline");
      if (source && source.readyState === EventSource.CLOSED) {
        void queryClient.invalidateQueries({ queryKey: ["auth-me"] });
        if (reconnectTimer === null) {
          const delay = Math.min(30_000, 1000 * 2 ** reconnectAttempt);
          reconnectAttempt = Math.min(reconnectAttempt + 1, 5);
          reconnectTimer = setTimeout(() => {
            reconnectTimer = null;
            if (!closed) connect();
          }, delay);
        }
      }
    };

    const onNodeUpdated = () => {
      void queryClient.invalidateQueries({ queryKey: ["nodes"] });
      // A node transition can make a previously unavailable native history
      // readable. The history hook will choose a tail re-anchor for that gap.
      void queryClient.invalidateQueries({
        queryKey: ["session-events"],
        predicate: query => {
          const history = query.state.data as SessionEventsResponse | undefined;
          return Boolean(history?.cold_source === "unavailable" && !history.events.some(e => e.kind !== "user_message"));
        },
      });
    };

    const onSessionUpdated = (ev: MessageEvent<string>) => {
      const sessionId = extractSessionId(ev.data);
      scheduleSessionsInvalidate();
      if (sessionId) {
        void queryClient.invalidateQueries({ queryKey: ["session-detail", sessionId] });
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
      scheduleSessionsInvalidate();
    };

    const onTurnUpdated = (ev: MessageEvent<string>) => {
      const sessionId = extractSessionId(ev.data);
      if (sessionId) {
        void queryClient.invalidateQueries({ queryKey: ["session-turns", sessionId] });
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

    const onApprovalEvent = (ev: MessageEvent<string>) => {
      const sessionId = extractSessionId(ev.data);
      if (sessionId) {
        void queryClient.invalidateQueries({ queryKey: ["session-approvals", sessionId] });
      } else {
        void queryClient.invalidateQueries({ queryKey: ["session-approvals"] });
      }
      scheduleSessionsInvalidate();
    };

    const onQuestionRequested = (ev: MessageEvent<string>) => {
      let parsed: Partial<QuestionRequest> | null = null;
      try {
        parsed = JSON.parse(ev.data) as Partial<QuestionRequest>;
      } catch {
        parsed = null;
      }
      const sessionId =
        (parsed && typeof parsed.session_id === "string" && parsed.session_id) ||
        extractSessionId(ev.data);
      if (sessionId) {
        if (parsed && typeof parsed.request_id === "string" && typeof parsed.prompt === "string") {
          const reqItem: QuestionRequest = {
            request_id: parsed.request_id,
            session_id: sessionId,
            node_id: typeof parsed.node_id === "string" ? parsed.node_id : undefined,
            turn_id: typeof parsed.turn_id === "string" ? parsed.turn_id : undefined,
            command_id: typeof parsed.command_id === "string" ? parsed.command_id : undefined,
            header: typeof parsed.header === "string" ? parsed.header : undefined,
            prompt: parsed.prompt,
            options: Array.isArray(parsed.options) ? parsed.options : undefined,
            multi_select: Boolean(parsed.multi_select),
            allow_freeform: parsed.allow_freeform,
            timeout_sec: typeof parsed.timeout_sec === "number" ? parsed.timeout_sec : undefined,
            created_at:
              typeof parsed.created_at === "string" && parsed.created_at
                ? parsed.created_at
                : new Date().toISOString(),
          };
          queryClient.setQueryData<{ questions: QuestionRequest[] }>(
            ["session-questions", sessionId],
            (old) => {
              const list = old?.questions ?? [];
              const filtered = list.filter((q) => q.request_id !== reqItem.request_id);
              return { questions: [...filtered, reqItem] };
            }
          );
        }
        void queryClient.invalidateQueries({ queryKey: ["session-questions", sessionId] });
        void queryClient.invalidateQueries({ queryKey: ["session-detail", sessionId] });
      } else {
        void queryClient.invalidateQueries({ queryKey: ["session-questions"] });
      }
      scheduleSessionsInvalidate();
    };

    const onQuestionAnswered = (ev: MessageEvent<string>) => {
      let parsed: { session_id?: string; request_id?: string } | null = null;
      try {
        parsed = JSON.parse(ev.data) as { session_id?: string; request_id?: string };
      } catch {
        parsed = null;
      }
      const sessionId =
        (parsed && typeof parsed.session_id === "string" && parsed.session_id) ||
        extractSessionId(ev.data);
      const requestId =
        parsed && typeof parsed.request_id === "string" ? parsed.request_id : undefined;
      if (sessionId) {
        if (requestId) {
          queryClient.setQueryData<{ questions: QuestionRequest[] }>(
            ["session-questions", sessionId],
            (old) => {
              if (!old) return old;
              return {
                questions: (old.questions ?? []).filter((q) => q.request_id !== requestId),
              };
            }
          );
        }
        void queryClient.invalidateQueries({ queryKey: ["session-questions", sessionId] });
      } else {
        void queryClient.invalidateQueries({ queryKey: ["session-questions"] });
      }
      scheduleSessionsInvalidate();
    };

    const onSessionEvent = (ev: MessageEvent<string>) => {
      let parsed: Record<string, unknown> | null = null;
      try {
        parsed = JSON.parse(ev.data) as Record<string, unknown>;
      } catch {
        parsed = null;
      }

      const inner = (
        parsed && parsed.event && typeof parsed.event === "object"
          ? parsed.event
          : parsed
      ) as Partial<TranscriptEvent> | null;

      const sessionId =
        (inner && typeof inner.session_id === "string" && inner.session_id) ||
        (parsed && typeof parsed.session_id === "string" && parsed.session_id) ||
        extractSessionId(ev.data);

      const kind = inner && typeof inner.kind === "string" ? inner.kind : undefined;

      if (sessionId && inner && kind) {
        scheduleHistoryRefresh(sessionId);

        if (kind === "status") {
          scheduleSessionsInvalidate();
        }
        return;
      }

      if (sessionId) {
        void queryClient.invalidateQueries({ queryKey: ["session-events", sessionId] });
      } else {
        void queryClient.invalidateQueries({ queryKey: ["session-events"] });
      }
      scheduleSessionsInvalidate();
    };

    const onCommandUpdated = (ev: MessageEvent<string>) => {
      let parsed: Partial<CommandUpdateEvent> | null = null;
      try {
        parsed = JSON.parse(ev.data) as Partial<CommandUpdateEvent>;
      } catch {
        parsed = null;
      }

      if (parsed && typeof parsed.command_id === "string" && typeof parsed.status === "string") {
        const cmdEv: CommandUpdateEvent = {
          command_id: parsed.command_id,
          session_id: typeof parsed.session_id === "string" ? parsed.session_id : undefined,
          node_id: typeof parsed.node_id === "string" ? parsed.node_id : undefined,
          status: parsed.status,
          reason: typeof parsed.reason === "string" ? parsed.reason : undefined,
          error_code: typeof parsed.error_code === "string" ? parsed.error_code : undefined,
          message: typeof parsed.message === "string" ? parsed.message : undefined,
          output: parsed.output,
        };
        for (const listener of commandUpdateListeners) {
          listener(cmdEv);
        }
      }

      const sessionId =
        (parsed && typeof parsed.session_id === "string" && parsed.session_id) ||
        extractSessionId(ev.data);
      const st = parsed?.status;
      if (
        sessionId &&
        (st === "succeeded" || st === "failed" || st === "cancelled" || st === "rejected")
      ) {
        void queryClient.invalidateQueries({ queryKey: ["session-turns", sessionId] });
        scheduleSessionsInvalidate();
      }
    };

    const onAssistantEvent = (ev: MessageEvent<string>) => {
      let payload: Record<string, unknown> | null = null;
      try {
        payload = JSON.parse(ev.data) as Record<string, unknown>;
      } catch {
        payload = null;
      }

      const inner = (
        payload && payload.event && typeof payload.event === "object"
          ? payload.event
          : payload
      ) as Partial<TranscriptEvent> | null;

      const sessionId =
        (inner && typeof inner.session_id === "string" && inner.session_id) ||
        (payload && typeof payload.session_id === "string" && payload.session_id) ||
        extractSessionId(ev.data);

      const kind = inner && typeof inner.kind === "string" ? inner.kind : undefined;

      if (inner && sessionId && kind) {
        const transcriptEv: TranscriptEvent = {
          cursor: typeof inner.cursor === "string" ? inner.cursor : undefined,
          event_id: inner.event_id ?? `${sessionId}-${inner.seq ?? Date.now()}`,
          session_id: sessionId,
          seq: typeof inner.seq === "number" ? inner.seq : 0,
          kind,
          payload: inner.payload ?? {},
          emitted_at: inner.emitted_at ?? new Date().toISOString(),
        };
        for (const listener of assistantEventListeners) {
          listener(transcriptEv);
        }
      }

      if (!kind || kind === "assistant_message" || kind === "error") {
        if (sessionId) {
          void queryClient.invalidateQueries({ queryKey: ["assistant-messages", sessionId] });
        } else {
          void queryClient.invalidateQueries({ queryKey: ["assistant-messages"] });
        }
        void queryClient.invalidateQueries({ queryKey: ["assistant-sessions"] });
      }
    };

    const onAGYLoginEvent = (ev: MessageEvent<string>) => {
      let parsed: Partial<AGYLoginEvent> | null = null;
      try {
        parsed = JSON.parse(ev.data) as Partial<AGYLoginEvent>;
      } catch {
        parsed = null;
      }
      if (!parsed || typeof parsed.event !== "string" || typeof parsed.session_token !== "string") {
        return;
      }
      const loginEv: AGYLoginEvent = {
        node_id: typeof parsed.node_id === "string" ? parsed.node_id : undefined,
        slot: typeof parsed.slot === "number" ? parsed.slot : 0,
        session_token: parsed.session_token,
        event: parsed.event,
        mode: typeof parsed.mode === "string" ? parsed.mode : undefined,
        url: typeof parsed.url === "string" ? parsed.url : undefined,
        email: typeof parsed.email === "string" ? parsed.email : undefined,
        expires_in: typeof parsed.expires_in === "number" ? parsed.expires_in : undefined,
        message: typeof parsed.message === "string" ? parsed.message : undefined,
        agy_slots: Array.isArray(parsed.agy_slots) ? parsed.agy_slots : undefined,
      };
      for (const listener of agyLoginListeners) {
        listener(loginEv);
      }
      if (loginEv.event === "completed") {
        void queryClient.invalidateQueries({ queryKey: ["nodes"] });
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
        void queryClient.invalidateQueries({ queryKey: ["workflow-logs", jobId] });
        void queryClient.invalidateQueries({ queryKey: ["artifacts", jobId] });
      } else {
        void queryClient.invalidateQueries({ queryKey: ["workflow"] });
        void queryClient.invalidateQueries({ queryKey: ["workflow-logs"] });
      }
    };

    const onWorkflowStepLog = (ev: MessageEvent<string>) => {
      let parsed: Partial<WorkflowStepLog> | null = null;
      try {
        parsed = JSON.parse(ev.data) as Partial<WorkflowStepLog>;
      } catch {
        parsed = null;
      }
      if (!parsed || typeof parsed.job_id !== "string" || !parsed.job_id) {
        return;
      }
      const log: WorkflowStepLog = {
        job_id: parsed.job_id,
        step_id: typeof parsed.step_id === "string" ? parsed.step_id : "",
        step_key: typeof parsed.step_key === "string" ? parsed.step_key : undefined,
        command_id: typeof parsed.command_id === "string" ? parsed.command_id : undefined,
        seq: typeof parsed.seq === "number" ? parsed.seq : 0,
        stream: typeof parsed.stream === "string" ? parsed.stream : "info",
        text: typeof parsed.text === "string" ? parsed.text : "",
        emitted_at:
          typeof parsed.emitted_at === "string" && parsed.emitted_at
            ? parsed.emitted_at
            : new Date().toISOString(),
      };
      for (const listener of workflowStepLogListeners) {
        listener(log);
      }
      queryClient.setQueryData<{ job_id: string; logs: WorkflowStepLog[] }>(
        ["workflow-logs", log.job_id],
        (old) => {
          if (!old) return old;
          const existing = old.logs ?? [];
          const dup = existing.some(
            (item) =>
              item.step_id === log.step_id &&
              item.seq === log.seq &&
              item.stream === log.stream &&
              item.text === log.text
          );
          if (dup) return old;
          return {
            ...old,
            logs: [...existing, log].slice(-1000),
          };
        }
      );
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
        void queryClient.invalidateQueries({ queryKey: ["muse-messages", accountId] });
      } else {
        void queryClient.invalidateQueries({ queryKey: ["muse-sessions"] });
        void queryClient.invalidateQueries({ queryKey: ["muse-approvals"] });
        void queryClient.invalidateQueries({ queryKey: ["muse-messages"] });
      }
    };

    const onServiceUpdated = () => {
      void queryClient.invalidateQueries({ queryKey: ["services"] });
    };

    const onIncidentUpdated = () => {
      void queryClient.invalidateQueries({ queryKey: ["incidents"] });
      void queryClient.invalidateQueries({ queryKey: ["services"] });
    };

    const onTerminalOutput = (ev: MessageEvent<string>) => {
      let parsed: Partial<TerminalOutputEvent> | null = null;
      try {
        parsed = JSON.parse(ev.data) as Partial<TerminalOutputEvent>;
      } catch {
        parsed = null;
      }
      if (!parsed || typeof parsed.terminal_id !== "string" || typeof parsed.data_b64 !== "string") {
        return;
      }
      const outEv: TerminalOutputEvent = {
        terminal_id: parsed.terminal_id,
        session_id: typeof parsed.session_id === "string" ? parsed.session_id : undefined,
        node_id: typeof parsed.node_id === "string" ? parsed.node_id : undefined,
        seq: typeof parsed.seq === "number" ? parsed.seq : 0,
        data_b64: parsed.data_b64,
      };
      for (const listener of terminalEventListeners) {
        listener({ type: "output", event: outEv });
      }
    };

    const onTerminalExit = (ev: MessageEvent<string>) => {
      let parsed: Partial<TerminalExitEvent> | null = null;
      try {
        parsed = JSON.parse(ev.data) as Partial<TerminalExitEvent>;
      } catch {
        parsed = null;
      }
      if (!parsed || typeof parsed.terminal_id !== "string") {
        return;
      }
      const exitEv: TerminalExitEvent = {
        terminal_id: parsed.terminal_id,
        session_id: typeof parsed.session_id === "string" ? parsed.session_id : undefined,
        node_id: typeof parsed.node_id === "string" ? parsed.node_id : undefined,
        exit_code: typeof parsed.exit_code === "number" ? parsed.exit_code : -1,
        reason: typeof parsed.reason === "string" ? parsed.reason : undefined,
      };
      for (const listener of terminalEventListeners) {
        listener({ type: "exit", event: exitEv });
      }
    };

    const attachListeners = (es: EventSource) => {
      es.addEventListener("open", onOpen);
      es.addEventListener("error", onError);
      es.addEventListener("node.updated", onNodeUpdated as EventListener);
      es.addEventListener("session.updated", onSessionUpdated as EventListener);
      es.addEventListener("queue.updated", onQueueUpdated as EventListener);
      es.addEventListener("turn.completed", onTurnUpdated as EventListener);
      es.addEventListener("comment.updated", onCommentUpdated as EventListener);
      es.addEventListener("approval.requested", onApprovalEvent as EventListener);
      es.addEventListener("approval.decided", onApprovalEvent as EventListener);
      es.addEventListener("question.requested", onQuestionRequested as EventListener);
      es.addEventListener("question.answered", onQuestionAnswered as EventListener);
      es.addEventListener("session.event", onSessionEvent as EventListener);
      es.addEventListener("command.updated", onCommandUpdated as EventListener);
      es.addEventListener("assistant.event", onAssistantEvent as EventListener);
      es.addEventListener("agy.login.event", onAGYLoginEvent as EventListener);
      es.addEventListener("workflow.updated", onWorkflowUpdated as EventListener);
      es.addEventListener("workflow.step_log", onWorkflowStepLog as EventListener);
      es.addEventListener("muse.updated", onMuseUpdated as EventListener);
      es.addEventListener("service.updated", onServiceUpdated as EventListener);
      es.addEventListener("incident.updated", onIncidentUpdated as EventListener);
      es.addEventListener("terminal.output", onTerminalOutput as EventListener);
      es.addEventListener("terminal.exit", onTerminalExit as EventListener);
    };

    const detachListeners = (es: EventSource) => {
      es.removeEventListener("open", onOpen);
      es.removeEventListener("error", onError);
      es.removeEventListener("node.updated", onNodeUpdated as EventListener);
      es.removeEventListener("session.updated", onSessionUpdated as EventListener);
      es.removeEventListener("queue.updated", onQueueUpdated as EventListener);
      es.removeEventListener("turn.completed", onTurnUpdated as EventListener);
      es.removeEventListener("comment.updated", onCommentUpdated as EventListener);
      es.removeEventListener("approval.requested", onApprovalEvent as EventListener);
      es.removeEventListener("approval.decided", onApprovalEvent as EventListener);
      es.removeEventListener("question.requested", onQuestionRequested as EventListener);
      es.removeEventListener("question.answered", onQuestionAnswered as EventListener);
      es.removeEventListener("session.event", onSessionEvent as EventListener);
      es.removeEventListener("command.updated", onCommandUpdated as EventListener);
      es.removeEventListener("assistant.event", onAssistantEvent as EventListener);
      es.removeEventListener("agy.login.event", onAGYLoginEvent as EventListener);
      es.removeEventListener("workflow.updated", onWorkflowUpdated as EventListener);
      es.removeEventListener("workflow.step_log", onWorkflowStepLog as EventListener);
      es.removeEventListener("muse.updated", onMuseUpdated as EventListener);
      es.removeEventListener("service.updated", onServiceUpdated as EventListener);
      es.removeEventListener("incident.updated", onIncidentUpdated as EventListener);
      es.removeEventListener("terminal.output", onTerminalOutput as EventListener);
      es.removeEventListener("terminal.exit", onTerminalExit as EventListener);
    };

    const connect = () => {
      if (source) {
        detachListeners(source);
        source.close();
      }
      source = new EventSource("/api/v1/stream", { withCredentials: true });
      attachListeners(source);
      if (!hasOpenedOnce && source.readyState === EventSource.OPEN) {
        // Mock/controlled EventSources that start already OPEN emit "open" only on reconnect.
        hasOpenedOnce = true;
        setStatus("online");
      }
    };

    connect();

    return () => {
      closed = true;
      if (typeof document !== "undefined") {
        document.removeEventListener("visibilitychange", onVisibilityChange);
      }
      if (reconnectTimer !== null) clearTimeout(reconnectTimer);
      for (const timer of eventTimers.values()) clearTimeout(timer);
      if (sessionsInvalidateTimer !== null) {
        clearTimeout(sessionsInvalidateTimer);
      }
      if (source) {
        detachListeners(source);
        source.close();
      }
    };
  }, [enabled, queryClient]);

  return status;
}
