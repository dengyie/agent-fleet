import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useSessionHistory } from "../../hooks/useSessionHistory";
import {
  pendingMessageKey,
  readPendingMessage,
  advanceReceipt,
  receiptLabel,
  terminalReceiptStates,
  type PendingSessionMessage,
} from "./sessionMessage";
import { api, ApiError } from "../../api/client";
import { subscribeCommandUpdates } from "../../api/sse";
import type {
  NodeRecord,
  QuestionRequest,
  SessionSummary,
} from "../../api/types";
import { createClientToken } from "../../utils/format";
import { AutoScrollAnchor } from "../ui/AutoScrollAnchor";
import type { Attachment } from "../ui/ChatPromptInput";
import { ClarifyQuestionCard } from "../ui/ClarifyQuestionCard";
import { ConfirmDialog } from "../ui/ConfirmDialog";
import { EmptyState } from "../ui/EmptyState";
import { ToolApprovalCard, type ToolApprovalStatus } from "../ui/ToolApprovalCard";
import { UiIcon } from "../ui/UiIcon";
import { PromptQueueBar } from "./PromptQueueBar";
import { SessionComposer } from "./SessionComposer";
import { SessionHeaderBar } from "./SessionHeaderBar";
import { SessionRuntimePanel } from "./SessionRuntimePanel";
import { SessionTranscriptList } from "./SessionTranscriptList";
import {
  asRecord,
  buildDisplayBlocks,
  formatApprovalArgs,
  mapSessionStatus,
} from "./sessionBlocks";

const SessionTerminalPane = React.lazy(() => import("./SessionTerminalPane"));

export interface SessionPaneProps {
  session: SessionSummary | null;
  operatorId: string;
  node?: NodeRecord;
  allSessions?: SessionSummary[];
  paneLabel?: string;
  isFocused?: boolean;
  showFocusRing?: boolean;
  diffDrawerOpen?: boolean;
  onFocus?: () => void;
  onSelectPaneSession?: (sessionId: string) => void;
  onToggleDiffDrawer?: () => void;
  onOpenMobileList?: () => void;
  onNewSession: () => void;
}

export const SessionPane: React.FC<SessionPaneProps> = ({
  session,
  operatorId,
  node,
  allSessions,
  paneLabel,
  isFocused = false,
  showFocusRing = false,
  diffDrawerOpen = false,
  onFocus,
  onSelectPaneSession,
  onToggleDiffDrawer,
  onOpenMobileList,
  onNewSession,
}) => {
  const queryClient = useQueryClient();
  const sessionId = session?.id ?? null;

  const [modelOverride, setModelOverride] = useState("");
  const [effortOverride, setEffortOverride] = useState("");
  const [modeOverride, setModeOverride] = useState("");
  const [runtimePanelOpen, setRuntimePanelOpen] = useState(false);
  const [runtimeFeedback, setRuntimeFeedback] = useState<{
    text: string;
    isError?: boolean;
  } | null>(null);
  const [worktreeConfirmOpen, setWorktreeConfirmOpen] = useState(false);
  const [worktreeDirtyPrompt, setWorktreeDirtyPrompt] = useState<string | null>(null);
  const [worktreeFeedback, setWorktreeFeedback] = useState<{
    text: string;
    isError?: boolean;
  } | null>(null);
  const [copiedNativeId, setCopiedNativeId] = useState(false);
  const [terminalOpen, setTerminalOpen] = useState(false);
  const [composerError, setComposerError] = useState<string | null>(null);
  const runtimeFeedbackTimerRef = useRef<number | null>(null);
  const copyTimerRef = useRef<number | null>(null);
  const questionTokensRef = useRef<Map<string, string>>(new Map());

  useEffect(() => {
    return () => {
      if (runtimeFeedbackTimerRef.current !== null) {
        window.clearTimeout(runtimeFeedbackTimerRef.current);
      }
      if (copyTimerRef.current !== null) {
        window.clearTimeout(copyTimerRef.current);
      }
    };
  }, []);

  const storageKey = pendingMessageKey(operatorId, sessionId ?? "");
  // The recovery slot belongs to the operator/session, not to a visual pane.
  // Reuse the shared query cache so split panes observe one synchronous source.
  const pendingKey = ["pending-session-message", storageKey] as const;
  const { data: pendingUser = null } = useQuery({
    queryKey: pendingKey,
    queryFn: () => readPendingMessage(storageKey),
    initialData: () => readPendingMessage(storageKey),
    enabled: false,
  });
  const currentPending = useCallback(
    () =>
      queryClient.getQueryData<PendingSessionMessage | null>([
        "pending-session-message",
        storageKey,
      ]) ?? null,
    [queryClient, storageKey]
  );
  const savePending = useCallback(
    (
      value: PendingSessionMessage | null,
      requireStorage = false,
      expectedToken?: string
    ) => {
      const current = queryClient.getQueryData<PendingSessionMessage | null>([
        "pending-session-message",
        storageKey,
      ]);
      // Late responses and effects must never replace a newer recovery record.
      if (expectedToken && current?.token !== expectedToken) return false;
      if (
        value &&
        current &&
        current.token !== value.token &&
        (!current.confirmed || current.delivery === "sending")
      ) {
        return false;
      }
      try {
        if (value) sessionStorage.setItem(storageKey, JSON.stringify(value));
        else sessionStorage.removeItem(storageKey);
      } catch {
        setComposerError(
          "浏览器无法保存请求恢复信息；请保留当前页面并开启站点存储。"
        );
        if (requireStorage) return false;
      }
      queryClient.setQueryData(["pending-session-message", storageKey], value);
      return true;
    },
    [queryClient, storageKey]
  );

  const receiptCommandId = pendingUser?.receipt?.command_id;
  const receiptTerminal = Boolean(
    pendingUser?.receipt &&
      terminalReceiptStates.has(
        pendingUser.receipt.receipt_state || pendingUser.receipt.status
      )
  );
  const commandQuery = useQuery({
    queryKey: ["session-message-command", sessionId, receiptCommandId],
    queryFn: () => api.getCommand(receiptCommandId!),
    enabled: Boolean(receiptCommandId && !receiptTerminal),
    refetchInterval: receiptTerminal ? false : 5000,
    retry: false,
  });
  const applyCommandStatus = useCallback(
    (commandId: string, status: string) => {
      const current = currentPending();
      if (!current?.receipt || current.receipt.command_id !== commandId) return;
      if (
        ![
          "queued",
          "dispatched",
          "running",
          "dispatch_unknown",
          ...terminalReceiptStates,
        ].includes(status)
      ) {
        return;
      }
      const receipt = advanceReceipt(current.receipt, {
        ...current.receipt,
        receipt_state: status,
      });
      if (
        receipt.receipt_state ===
        (current.receipt.receipt_state || current.receipt.status)
      ) {
        return;
      }
      savePending({ ...current, receipt }, false, current.token);
    },
    [currentPending, savePending]
  );
  useEffect(() => {
    if (commandQuery.data) {
      applyCommandStatus(commandQuery.data.id, commandQuery.data.status);
    }
  }, [commandQuery.data, applyCommandStatus]);
  useEffect(
    () =>
      subscribeCommandUpdates((event) =>
        applyCommandStatus(event.command_id, event.status)
      ),
    [applyCommandStatus]
  );

  const [approvalError, setApprovalError] = useState<string | null>(null);
  const [pendingApprovalReqId, setPendingApprovalReqId] = useState<string | null>(null);
  const [approvalOverrides, setApprovalOverrides] = useState<
    Record<string, ToolApprovalStatus>
  >({});
  const [questionIndex, setQuestionIndex] = useState(0);
  const [questionError, setQuestionError] = useState<string | null>(null);
  const [steerFeedback, setSteerFeedback] = useState<{
    text: string;
    tone: "emerald" | "amber" | "indigo" | "rose";
  } | null>(null);
  const [pendingSteerCmdId, setPendingSteerCmdId] = useState<string | null>(null);
  const [queueFocusSignal, setQueueFocusSignal] = useState(0);

  useEffect(() => {
    setModelOverride(session?.model ?? "");
    setEffortOverride(session?.effort ?? "");
    setModeOverride(session?.mode ?? "");
  }, [sessionId, session?.model, session?.effort, session?.mode]);

  useEffect(() => {
    setTerminalOpen(false);
    if (runtimeFeedbackTimerRef.current !== null) {
      window.clearTimeout(runtimeFeedbackTimerRef.current);
      runtimeFeedbackTimerRef.current = null;
    }
    setRuntimeFeedback(null);
    setWorktreeConfirmOpen(false);
    setWorktreeDirtyPrompt(null);
    setWorktreeFeedback(null);
  }, [sessionId]);

  useEffect(() => {
    if (copyTimerRef.current !== null) {
      window.clearTimeout(copyTimerRef.current);
      copyTimerRef.current = null;
    }
    setCopiedNativeId(false);
  }, [sessionId, session?.native_id]);

  const history = useSessionHistory(sessionId);
  const eventsQuery = history.query;
  const approvalsQuery = useQuery({
    queryKey: ["session-approvals", sessionId],
    queryFn: () => api.getSessionApprovals(sessionId!),
    enabled: Boolean(sessionId),
  });
  const questionsQuery = useQuery({
    queryKey: ["session-questions", sessionId],
    queryFn: () => api.listSessionQuestions(sessionId!),
    enabled: Boolean(
      sessionId &&
        (session?.status === "waiting_input" || session?.capabilities?.question === true)
    ),
  });

  const pendingApprovals = useMemo(
    () => approvalsQuery.data?.approvals ?? [],
    [approvalsQuery.data?.approvals]
  );
  const pendingQuestions = useMemo<QuestionRequest[]>(
    () => questionsQuery.data?.questions ?? [],
    [questionsQuery.data?.questions]
  );

  const safeQuestionIndex =
    pendingQuestions.length > 0
      ? Math.min(questionIndex, pendingQuestions.length - 1)
      : 0;
  const activeQuestion = pendingQuestions[safeQuestionIndex] ?? null;

  useEffect(() => {
    if (!pendingSteerCmdId || !sessionId) return;
    return subscribeCommandUpdates((ev) => {
      if (ev.command_id !== pendingSteerCmdId) return;
      if (ev.status === "succeeded") {
        const out = asRecord(ev.output);
        const mode = typeof out.mode === "string" ? out.mode : "";
        const delivered = out.delivered === true;
        if (mode === "live_stdin" || delivered) {
          setSteerFeedback({
            text: "已实时注入运行中 Turn (live_stdin)",
            tone: "emerald",
          });
        } else {
          setSteerFeedback({
            text: "已插入优先队列 (queued_priority)",
            tone: "amber",
          });
        }
        setPendingSteerCmdId(null);
        void queryClient.invalidateQueries({ queryKey: ["session-events", sessionId] });
        void queryClient.invalidateQueries({ queryKey: ["session-queue", sessionId] });
      } else if (
        ev.status === "failed" ||
        ev.status === "rejected" ||
        ev.status === "cancelled"
      ) {
        setSteerFeedback({
          text: ev.message || `Steer 执行状态: ${ev.status}`,
          tone: "rose",
        });
        setPendingSteerCmdId(null);
      }
    });
  }, [pendingSteerCmdId, sessionId, queryClient]);

  const mergedEvents = eventsQuery.data?.events ?? [];
  const pendingInHistory = Boolean(
    pendingUser?.receipt?.operation_id &&
      mergedEvents.some(
        (event) => event.event_id === `session-op:${pendingUser.receipt!.operation_id}`
      )
  );
  useEffect(() => {
    const current = currentPending();
    if (
      current &&
      current.token === pendingUser?.token &&
      pendingInHistory &&
      !current.confirmed
    ) {
      savePending({ ...current, confirmed: true }, false, current.token);
    }
  }, [pendingUser, pendingInHistory, currentPending, savePending]);
  const pendingBlocksSend = Boolean(
    pendingUser &&
      (pendingUser.delivery === "sending" ||
        (!pendingUser.confirmed && !pendingInHistory))
  );

  const displayBlocks = useMemo(() => {
    const blocks = buildDisplayBlocks(mergedEvents);
    if (pendingUser && !pendingUser.confirmed && !pendingInHistory) {
      blocks.push({
        kind: "user",
        key: `pending:${pendingUser.token}`,
        text: pendingUser.text,
        emittedAt: pendingUser.createdAt,
        delivery: pendingUser.delivery,
      });
    }
    return blocks;
  }, [mergedEvents, pendingUser, pendingInHistory]);

  const canLoadOlder = Boolean(
    eventsQuery.data?.has_more && eventsQuery.data.before_cursor
  );
  const activeColdSource = eventsQuery.data?.cold_source;
  const loadingOlder = history.loadingOlder;
  const handleLoadOlder = history.loadOlder;

  const sendMutation = useMutation({
    mutationFn: ({ id, message }: { id: string; message: PendingSessionMessage }) =>
      api.sendSessionMessage(id, message.text, message.token, message.options),
    onSuccess: (receipt, { id, message }) => {
      const current = currentPending();
      if (current?.token === message.token) {
        savePending(
          {
            ...current,
            receipt: advanceReceipt(current.receipt, receipt),
            delivery: "queued",
          },
          false,
          message.token
        );
      }
      void queryClient.invalidateQueries({ queryKey: ["session-events", id] });
      void queryClient.invalidateQueries({ queryKey: ["session-queue", id] });
      void queryClient.invalidateQueries({ queryKey: ["session-directory"] });
    },
    onError: (err, { message }) => {
      const current = currentPending();
      if (current?.token === message.token) {
        savePending({ ...current, delivery: "failed" }, false, message.token);
      }
      setComposerError(err instanceof Error ? err.message : "请求结果待确认");
    },
  });

  const stopMutation = useMutation({
    mutationFn: (id: string) => api.stopSession(id),
    onSuccess: () => {
      if (sessionId) {
        void queryClient.invalidateQueries({ queryKey: ["session-events", sessionId] });
      }
      void queryClient.invalidateQueries({ queryKey: ["session-directory"] });
      void queryClient.invalidateQueries({ queryKey: ["session-detail", sessionId] });
    },
    onError: (err) => {
      setComposerError(err instanceof Error ? err.message : "停止会话失败");
    },
  });

  const answerQuestionMutation = useMutation({
    mutationFn: ({
      id,
      requestId,
      answer,
      selectedOptionIds,
      dismissed,
    }: {
      id: string;
      requestId: string;
      answer?: string;
      selectedOptionIds?: string[];
      dismissed?: boolean;
    }) => {
      const tokenKey = `${id}:${requestId}`;
      let clientToken = questionTokensRef.current.get(tokenKey);
      if (!clientToken) {
        clientToken = createClientToken();
        questionTokensRef.current.set(tokenKey, clientToken);
      }
      return api.answerSessionQuestion(id, {
        request_id: requestId,
        client_token: clientToken,
        answer,
        selected_option_ids: selectedOptionIds,
        dismissed,
      });
    },
    onSuccess: (_res, vars) => {
      questionTokensRef.current.delete(`${vars.id}:${vars.requestId}`);
      setQuestionError(null);
      if (sessionId) {
        void queryClient.invalidateQueries({ queryKey: ["session-questions", sessionId] });
        void queryClient.invalidateQueries({ queryKey: ["session-events", sessionId] });
      }
      void queryClient.invalidateQueries({ queryKey: ["session-directory"] });
      void queryClient.invalidateQueries({ queryKey: ["session-detail", sessionId] });
    },
    onError: (err) => {
      setQuestionError(err instanceof Error ? err.message : "提交问题回复失败");
    },
  });

  const steerMutation = useMutation({
    mutationFn: ({
      id,
      text,
      clientToken,
    }: {
      id: string;
      text: string;
      clientToken: string;
    }) =>
      api.steerSession(id, {
        text,
        client_token: clientToken,
        mode: "auto",
      }),
    onSuccess: (res, vars) => {
      if (res.status === "live_stdin") {
        setPendingSteerCmdId(null);
        setSteerFeedback({
          text: "已实时注入运行中 Turn (live_stdin)",
          tone: "emerald",
        });
      } else if (res.status === "queued_priority" || res.status === "queued") {
        setPendingSteerCmdId(null);
        setSteerFeedback({
          text: "已插入优先队列 (queued_priority)",
          tone: "amber",
        });
      } else if (res.status === "dispatched") {
        setPendingSteerCmdId(res.command_id ?? null);
        setSteerFeedback({
          text: "Steer 指令已下发节点，等待确认 (dispatched)…",
          tone: "indigo",
        });
      } else {
        setPendingSteerCmdId(null);
        setSteerFeedback({
          text: `Steer 状态: ${res.status}`,
          tone: "indigo",
        });
      }
      if (vars.id) {
        void queryClient.invalidateQueries({ queryKey: ["session-events", vars.id] });
        void queryClient.invalidateQueries({ queryKey: ["session-queue", vars.id] });
      }
    },
    onError: (err) => {
      setPendingSteerCmdId(null);
      setSteerFeedback({
        text: err instanceof Error ? err.message : "Steer 插话失败",
        tone: "rose",
      });
    },
  });

  const approveMutation = useMutation({
    mutationFn: ({
      id,
      requestId,
      approved,
      reason,
    }: {
      id: string;
      requestId: string;
      approved: boolean;
      reason?: string;
    }) => {
      setPendingApprovalReqId(requestId);
      return api.approveSession(id, {
        request_id: requestId,
        decision: approved ? "approve" : "deny",
        approved,
        reason,
      });
    },
    onSuccess: () => {
      setApprovalError(null);
      setComposerError(null);
      setPendingApprovalReqId(null);
      if (sessionId) {
        void queryClient.invalidateQueries({ queryKey: ["session-approvals", sessionId] });
        void queryClient.invalidateQueries({ queryKey: ["session-events", sessionId] });
      }
      void queryClient.invalidateQueries({ queryKey: ["session-directory"] });
      void queryClient.invalidateQueries({ queryKey: ["session-detail", sessionId] });
    },
    onError: (err, vars) => {
      setPendingApprovalReqId(null);
      setApprovalError(err instanceof Error ? err.message : "提交审批结果失败");
      setApprovalOverrides((prev) => {
        const next = { ...prev };
        for (const k of Object.keys(next)) {
          if (k === vars.requestId || k.includes(vars.requestId)) {
            delete next[k];
          }
        }
        return next;
      });
    },
  });

  const runtimeMutation = useMutation({
    mutationFn: ({
      id,
      body,
    }: {
      id: string;
      body: { model?: string; effort?: string; mode?: string };
    }) => api.updateSessionRuntime(id, body),
    onSuccess: (res, vars) => {
      if (res?.session) {
        queryClient.setQueryData(["session-detail", vars.id], { session: res.session });
      }
      void queryClient.invalidateQueries({ queryKey: ["session-detail", vars.id] });
      void queryClient.invalidateQueries({ queryKey: ["session-directory"] });
      if (vars.id !== sessionId) return;
      setRuntimeFeedback({ text: "已保存运行参数" });
      if (runtimeFeedbackTimerRef.current !== null) {
        window.clearTimeout(runtimeFeedbackTimerRef.current);
      }
      runtimeFeedbackTimerRef.current = window.setTimeout(() => {
        setRuntimeFeedback(null);
        runtimeFeedbackTimerRef.current = null;
      }, 2500);
    },
    onError: (err, vars) => {
      if (vars.id !== sessionId) return;
      if (runtimeFeedbackTimerRef.current !== null) {
        window.clearTimeout(runtimeFeedbackTimerRef.current);
        runtimeFeedbackTimerRef.current = null;
      }
      setRuntimeFeedback({
        text: err instanceof Error ? err.message : "保存运行参数失败",
        isError: true,
      });
    },
  });

  const cleanupWorktreeMutation = useMutation({
    mutationFn: ({ id, force }: { id: string; force: boolean }) =>
      api.cleanupSessionWorktree(id, { force }),
    onSuccess: (res, vars) => {
      void queryClient.invalidateQueries({ queryKey: ["session-detail", vars.id] });
      void queryClient.invalidateQueries({ queryKey: ["session-directory"] });
      if (vars.id !== sessionId) return;
      setWorktreeConfirmOpen(false);
      setWorktreeDirtyPrompt(null);
      const out = res?.worktree_cleanup;
      const text = out?.already_gone
        ? "托管 Worktree 目录已不存在（无需清理）"
        : out?.message?.trim()
          ? out.message.trim()
          : out?.branch_deleted
            ? "已清理托管 Worktree 并删除临时分支"
            : "已清理托管 Worktree";
      setWorktreeFeedback({ text });
    },
    onError: (err, vars) => {
      if (vars.id !== sessionId) return;
      if (err instanceof ApiError && err.status === 409 && err.code === "worktree_dirty") {
        setWorktreeDirtyPrompt(
          err.message || "托管 Worktree 中存在未提交修改或未跟踪文件。"
        );
        return;
      }
      setWorktreeConfirmOpen(false);
      setWorktreeDirtyPrompt(null);
      setWorktreeFeedback({
        text: err instanceof Error ? err.message : "清理托管 Worktree 失败",
        isError: true,
      });
    },
  });

  const handleCopyNativeId = async () => {
    const nativeId = session?.native_id?.trim();
    if (!nativeId) return;
    let copied = false;
    try {
      if (typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(nativeId);
        copied = true;
      }
    } catch {
      copied = false;
    }
    if (!copied && typeof document !== "undefined") {
      try {
        const textarea = document.createElement("textarea");
        textarea.value = nativeId;
        textarea.setAttribute("readonly", "");
        textarea.style.position = "fixed";
        textarea.style.opacity = "0";
        textarea.style.pointerEvents = "none";
        document.body.appendChild(textarea);
        textarea.select();
        copied = document.execCommand("copy");
        document.body.removeChild(textarea);
      } catch {
        copied = false;
      }
    }
    if (!copied) return;
    setCopiedNativeId(true);
    if (copyTimerRef.current !== null) {
      window.clearTimeout(copyTimerRef.current);
    }
    copyTimerRef.current = window.setTimeout(() => {
      setCopiedNativeId(false);
      copyTimerRef.current = null;
    }, 1500);
  };

  const approveMutateRef = useRef(approveMutation.mutate);
  approveMutateRef.current = approveMutation.mutate;
  const handleApprovalDecision = useCallback(
    (blockKey: string, requestId: string, decision: "approved" | "rejected") => {
      if (!sessionId) return;
      setApprovalError(null);
      setApprovalOverrides((prev) => ({ ...prev, [blockKey]: decision }));
      approveMutateRef.current({
        id: sessionId,
        requestId,
        approved: decision === "approved",
      });
    },
    [sessionId]
  );

  const sessionRef = useRef(session);
  sessionRef.current = session;
  const overridesRef = useRef({ modelOverride, effortOverride, modeOverride });
  overridesRef.current = { modelOverride, effortOverride, modeOverride };
  const sendMutateRef = useRef(sendMutation.mutate);
  sendMutateRef.current = sendMutation.mutate;
  const stopMutateRef = useRef(stopMutation.mutate);
  stopMutateRef.current = stopMutation.mutate;
  const steerMutateAsyncRef = useRef(steerMutation.mutateAsync);
  steerMutateAsyncRef.current = steerMutation.mutateAsync;

  const handleSendMessage = useCallback(
    (text: string, attachments: Attachment[]): boolean => {
      const currentSession = sessionRef.current;
      if (!currentSession) return false;
      const { modelOverride: m, effortOverride: ef, modeOverride: md } =
        overridesRef.current;
      const token = createClientToken();
      const message: PendingSessionMessage = {
        text,
        token,
        createdAt: new Date().toISOString(),
        attachments,
        options: {
          model: m.trim() || currentSession.model || undefined,
          effort: ef.trim() || currentSession.effort || undefined,
          mode: md.trim() || currentSession.mode || undefined,
          account_slot:
            currentSession.account_slot_explicit ||
            (typeof currentSession.account_slot === "number" &&
              currentSession.account_slot > 0)
              ? (currentSession.account_slot ?? 0)
              : undefined,
          rotation_group: currentSession.rotation_group || undefined,
        },
        delivery: "sending",
      };
      if (savePending(message, true)) {
        sendMutateRef.current({ id: currentSession.id, message });
        return true;
      }
      return false;
    },
    [savePending]
  );

  const handleSteer = useCallback(
    async (targetSessionId: string, text: string, clientToken: string): Promise<boolean> => {
      setSteerFeedback(null);
      try {
        await steerMutateAsyncRef.current({ id: targetSessionId, text, clientToken });
        return true;
      } catch {
        return false;
      }
    },
    []
  );

  const handleStopComposer = useCallback(() => {
    const id = sessionRef.current?.id;
    if (id) stopMutateRef.current(id);
  }, []);

  const handleFocusQueue = useCallback(() => {
    setQueueFocusSignal((n) => n + 1);
  }, []);

  const handleOpenRuntimePanel = useCallback(() => {
    setRuntimePanelOpen(true);
  }, []);

  const hasPendingApprovalBlock =
    pendingApprovals.length > 0 ||
    displayBlocks.some(
      (b) =>
        b.kind === "approval" && (approvalOverrides[b.key] ?? b.status) === "pending"
    );

  if (!session) {
    return (
      <div
        onClick={onFocus}
        className={`flex flex-1 flex-col items-center justify-center p-6 min-w-0 h-full bg-white dark:bg-zinc-900 ${
          showFocusRing && isFocused ? "ring-2 ring-inset ring-indigo-500/40" : ""
        }`}
      >
        {onOpenMobileList && (
          <div className="lg:hidden mb-4">
            <button
              type="button"
              onClick={onOpenMobileList}
              className="inline-flex items-center gap-1.5 rounded-xl border border-zinc-200 dark:border-zinc-700 px-3 py-1.5 text-xs font-medium"
            >
              <UiIcon name="layers" size={14} />
              <span>打开会话列表</span>
            </button>
          </div>
        )}
        <EmptyState
          icon="terminal"
          title={paneLabel ? `${paneLabel} · 未选择会话` : "尚未选择工作台会话"}
          description="在左侧选择一个现有会话，或点击下方按钮在任意在线节点上启动新的 Agent 对话。"
          actionLabel="新建对话"
          onAction={onNewSession}
        />
      </div>
    );
  }

  const sessionStatusInfo = mapSessionStatus(session.status);
  const isNativeTerminal =
    session.source === "native_agent" && Boolean(session.native_id);
  const hasTerminalWorkspace = Boolean(
    session.node_id && session.file_search_available
  );
  const terminalBrokerDisabled =
    node?.telemetry?.terminal_broker_enabled === false;
  const terminalDisabled = !hasTerminalWorkspace || terminalBrokerDisabled;
  const hasRuntimeOverrideChanges =
    modelOverride.trim() !== (session.model ?? "").trim() ||
    effortOverride.trim() !== (session.effort ?? "").trim() ||
    modeOverride.trim() !== (session.mode ?? "").trim();

  return (
    <div
      onClick={onFocus}
      className={`flex flex-1 flex-col min-w-0 h-full bg-white dark:bg-zinc-900 ${
        showFocusRing && isFocused ? "ring-2 ring-inset ring-indigo-500/35" : ""
      }`}
    >
      {/* Active Session Header */}
      <SessionHeaderBar
        session={session}
        node={node}
        allSessions={allSessions}
        paneLabel={paneLabel}
        sessionStatusInfo={sessionStatusInfo}
        isNativeTerminal={isNativeTerminal}
        copiedNativeId={copiedNativeId}
        onCopyNativeId={() => void handleCopyNativeId()}
        modelOverride={modelOverride}
        effortOverride={effortOverride}
        modeOverride={modeOverride}
        runtimePanelOpen={runtimePanelOpen}
        hasRuntimeOverrideChanges={hasRuntimeOverrideChanges}
        onToggleRuntimePanel={() => setRuntimePanelOpen((v) => !v)}
        activeColdSource={activeColdSource}
        hasTerminalWorkspace={hasTerminalWorkspace}
        terminalBrokerDisabled={terminalBrokerDisabled}
        terminalDisabled={terminalDisabled}
        terminalOpen={terminalOpen}
        onToggleTerminal={() => setTerminalOpen((v) => !v)}
        diffDrawerOpen={diffDrawerOpen}
        onToggleDiffDrawer={onToggleDiffDrawer}
        onOpenMobileList={onOpenMobileList}
        onSelectPaneSession={onSelectPaneSession}
        stopPending={stopMutation.isPending}
        onStop={() => stopMutation.mutate(session.id)}
        worktreeCleanupPending={cleanupWorktreeMutation.isPending}
        onOpenWorktreeCleanup={() => {
          setWorktreeDirtyPrompt(null);
          setWorktreeFeedback(null);
          setWorktreeConfirmOpen(true);
        }}
      />

      {/* Native Local Terminal Takeover Banner */}
      {isNativeTerminal && (
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-amber-200/70 dark:border-amber-800/50 bg-amber-50/70 dark:bg-amber-950/25 px-4 py-2 text-xs text-amber-800 dark:text-amber-300 shrink-0">
          <div className="flex items-center gap-2 min-w-0">
            <UiIcon
              name="terminal"
              size={14}
              className="shrink-0 text-amber-600 dark:text-amber-400"
            />
            <span className="truncate">
              正在接管本地终端会话 — 在此发送消息将直接续写该原生终端会话（Native ID:{" "}
              <code className="font-mono text-[11px]">{session.native_id}</code>
              {session.project ? ` · ${session.project}` : ""}）
            </span>
          </div>
        </div>
      )}

      {worktreeFeedback && (
        <div
          role={worktreeFeedback.isError ? "alert" : "status"}
          className={`flex items-center justify-between gap-2 border-b px-4 py-2 text-xs shrink-0 ${
            worktreeFeedback.isError
              ? "border-rose-200/80 dark:border-rose-800/60 bg-rose-50/80 dark:bg-rose-950/30 text-rose-700 dark:text-rose-300"
              : "border-emerald-200/80 dark:border-emerald-800/60 bg-emerald-50/80 dark:bg-emerald-950/30 text-emerald-700 dark:text-emerald-300"
          }`}
        >
          <div className="flex items-center gap-2 min-w-0">
            <UiIcon
              name={worktreeFeedback.isError ? "alert-triangle" : "check-circle"}
              size={13}
              className="shrink-0"
            />
            <span className="truncate">{worktreeFeedback.text}</span>
          </div>
          <button
            type="button"
            onClick={() => setWorktreeFeedback(null)}
            aria-label="关闭 Worktree 提示"
            className="rounded p-0.5 hover:bg-black/5 dark:hover:bg-white/10"
          >
            <UiIcon name="x" size={12} />
          </button>
        </div>
      )}

      {/* Lazy Interactive Terminal Pane (loads @xterm/xterm chunk on demand) */}
      {terminalOpen && hasTerminalWorkspace && !terminalBrokerDisabled && (
        <React.Suspense
          fallback={
            <div className="flex h-56 items-center justify-center gap-2 border-b border-zinc-200 dark:border-zinc-800 bg-zinc-950 text-xs text-zinc-400 shrink-0">
              <UiIcon name="loader" size={14} className="animate-spin text-indigo-400" />
              <span>正在加载交互终端...</span>
            </div>
          }
        >
          <SessionTerminalPane
            sessionId={session.id}
            onClose={() => setTerminalOpen(false)}
          />
        </React.Suspense>
      )}

      {/* Transcript Stream */}
      <div className="flex-1 overflow-y-auto px-4 py-5 sm:px-6">
        <div className="mx-auto max-w-4xl space-y-4">
          {eventsQuery.isError && (
            <div
              role="alert"
              className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-rose-200 dark:border-rose-900/70 bg-rose-50 dark:bg-rose-950/30 px-3.5 py-2.5 text-xs text-rose-800 dark:text-rose-200"
            >
              <span>
                {eventsQuery.data
                  ? "刷新对话历史失败，当前已加载的内容仍然保留。"
                  : "对话历史加载失败，暂时无法判断该会话是否已有消息。"}
                {eventsQuery.error instanceof Error ? ` ${eventsQuery.error.message}` : ""}
              </span>
              <button
                type="button"
                disabled={eventsQuery.isFetching}
                onClick={() => void eventsQuery.refetch()}
                className="shrink-0 rounded-lg border border-rose-300 dark:border-rose-800 px-2.5 py-1 font-medium hover:bg-rose-100 dark:hover:bg-rose-900/50 disabled:opacity-50"
              >
                {eventsQuery.isFetching ? "重试中…" : "重新加载"}
              </button>
            </div>
          )}

          {(eventsQuery.data?.history_gap ||
            eventsQuery.data?.recovery_notice ||
            history.historyError) && (
            <div
              role="status"
              className="rounded-xl border border-amber-200 bg-amber-50/50 p-3 text-xs text-amber-800 dark:bg-amber-950/30 dark:text-amber-200"
            >
              {history.historyError ||
                eventsQuery.data?.recovery_notice ||
                "历史来源不完整或暂时不可用，当前内容不代表完整会话。"}
              {eventsQuery.data?.cold_source === "unavailable" && (
                <button
                  type="button"
                  disabled={eventsQuery.isFetching}
                  onClick={() => void eventsQuery.refetch()}
                  className="ml-3 underline disabled:opacity-50"
                >
                  {eventsQuery.isFetching ? "读取中…" : "重新读取原生历史"}
                </button>
              )}
            </div>
          )}
          {commandQuery.isError && pendingUser?.receipt && (
            <p role="status" className="text-xs text-amber-700">
              回执状态刷新失败，保留上次确认状态；可查询原请求回执。
            </p>
          )}
          {pendingUser && (
            <div role="status" className="rounded-xl border border-zinc-300 p-3 text-xs space-y-2">
              <p>
                {pendingUser.receipt
                  ? receiptLabel(pendingUser.receipt)
                  : pendingUser.delivery === "sending"
                    ? "正在发送到节点…"
                    : "请求结果待确认 · 原消息和参数已保留"}
              </p>
              {pendingUser.delivery !== "sending" && (
                <button
                  type="button"
                  disabled={sendMutation.isPending}
                  onClick={() => {
                    const current = currentPending();
                    if (
                      !current ||
                      current.token !== pendingUser.token ||
                      current.delivery === "sending"
                    ) {
                      return;
                    }
                    if (
                      savePending(
                        { ...current, delivery: "sending" },
                        false,
                        current.token
                      )
                    ) {
                      setComposerError(null);
                      sendMutation.mutate({ id: sessionId!, message: current });
                    }
                  }}
                  className="mr-4 underline"
                >
                  {pendingUser.receipt ? "查询原请求回执" : "使用相同请求重试"}
                </button>
              )}
              {pendingUser.delivery !== "sending" && (
                <button
                  type="button"
                  onClick={() => {
                    savePending(null, false, pendingUser.token);
                    setComposerError(null);
                  }}
                  className="underline"
                >
                  关闭恢复记录并开始新消息
                </button>
              )}
            </div>
          )}
          {canLoadOlder && (
            <div className="flex justify-center pb-2">
              <button
                type="button"
                disabled={loadingOlder}
                onClick={() => void handleLoadOlder()}
                className="inline-flex items-center gap-1.5 rounded-full border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-800/80 px-4 py-1.5 text-xs font-medium text-zinc-600 dark:text-zinc-300 hover:bg-zinc-100 dark:hover:bg-zinc-800 transition-colors disabled:opacity-50"
              >
                {loadingOlder ? (
                  <UiIcon name="loader" size={13} className="animate-spin" />
                ) : (
                  <UiIcon name="chevron-up" size={13} />
                )}
                <span>{loadingOlder ? "加载中..." : "加载更早历史"}</span>
              </button>
            </div>
          )}

          {eventsQuery.isLoading ? (
            <div className="flex items-center justify-center gap-2 py-12 text-xs text-zinc-400">
              <UiIcon name="loader" size={16} className="animate-spin" />
              <span>正在加载对话事件流...</span>
            </div>
          ) : eventsQuery.isError && !eventsQuery.data ? null : (
            <SessionTranscriptList
              displayBlocks={displayBlocks}
              isRunning={session.status === "running"}
              waitingApproval={session.status === "waiting_approval"}
              hasPendingApprovalBlock={hasPendingApprovalBlock}
              approvalOverrides={approvalOverrides}
              onApprovalDecision={handleApprovalDecision}
            />
          )}

          <AutoScrollAnchor
            isStreaming={session.status === "running"}
            contentKey={`${displayBlocks.length}:${(() => {
              const last = displayBlocks[displayBlocks.length - 1];
              return last && "text" in last && typeof last.text === "string"
                ? last.text.length
                : 0;
            })()}`}
          />
        </div>
      </div>

      {/* Composer & Prompt Queue Bar */}
      <div className="border-t border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 px-4 py-3 shrink-0">
        {(activeQuestion || questionError) && (
          <div className="mx-auto mb-2.5 max-w-4xl space-y-2">
            {questionError && (
              <div className="flex items-center justify-between gap-2 rounded-xl border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 px-3 py-2 text-xs text-rose-700 dark:text-rose-300">
                <div className="flex items-center gap-1.5 min-w-0">
                  <UiIcon name="alert-triangle" size={13} className="shrink-0" />
                  <span className="truncate">{questionError}</span>
                </div>
                <button
                  type="button"
                  onClick={() => setQuestionError(null)}
                  className="rounded p-0.5 hover:bg-rose-100 dark:hover:bg-rose-900/40"
                >
                  <UiIcon name="x" size={12} />
                </button>
              </div>
            )}

            {activeQuestion && (
              <ClarifyQuestionCard
                header={activeQuestion.header || "Agent 请求澄清 / 确认"}
                question={activeQuestion.prompt}
                options={activeQuestion.options}
                multiSelect={activeQuestion.multi_select}
                allowFreeform={activeQuestion.allow_freeform !== false}
                index={safeQuestionIndex + 1}
                total={pendingQuestions.length}
                busy={answerQuestionMutation.isPending}
                stepLabel="回答后将立即注入当前 Agent 会话"
                onPrev={() =>
                  setQuestionIndex((idx) =>
                    idx > 0 ? idx - 1 : Math.max(0, pendingQuestions.length - 1)
                  )
                }
                onNext={() =>
                  setQuestionIndex((idx) =>
                    pendingQuestions.length > 0 ? (idx + 1) % pendingQuestions.length : 0
                  )
                }
                onAnswer={(answerText, selectedOptionIds) => {
                  setQuestionError(null);
                  answerQuestionMutation.mutate({
                    id: session.id,
                    requestId: activeQuestion.request_id,
                    answer: answerText || undefined,
                    selectedOptionIds,
                  });
                }}
                onDismiss={() => {
                  setQuestionError(null);
                  answerQuestionMutation.mutate({
                    id: session.id,
                    requestId: activeQuestion.request_id,
                    dismissed: true,
                  });
                }}
              />
            )}
          </div>
        )}

        {(pendingApprovals.length > 0 || approvalError) && (
          <div className="mx-auto mb-2.5 max-w-4xl space-y-2">
            {approvalError && (
              <div className="flex items-center justify-between gap-2 rounded-xl border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 px-3 py-2 text-xs text-rose-700 dark:text-rose-300">
                <div className="flex items-center gap-1.5 min-w-0">
                  <UiIcon name="alert-triangle" size={13} className="shrink-0" />
                  <span className="truncate">{approvalError}</span>
                </div>
                <button
                  type="button"
                  onClick={() => setApprovalError(null)}
                  className="rounded p-0.5 hover:bg-rose-100 dark:hover:bg-rose-900/40"
                >
                  <UiIcon name="x" size={12} />
                </button>
              </div>
            )}

            {pendingApprovals.length > 0 && (
              <div className="max-h-72 overflow-y-auto space-y-2">
                {pendingApprovals.map((ap) => {
                  const descParts = [
                    ap.risk_level === "medium" ? "[中等风险]" : "",
                    ap.command ? `命令: ${ap.command}` : "",
                    ap.summary || "",
                  ].filter(Boolean);
                  const isBusy =
                    approveMutation.isPending && pendingApprovalReqId === ap.request_id;
                  return (
                    <ToolApprovalCard
                      key={ap.request_id}
                      toolName={ap.tool_name || ap.tool || "tool"}
                      description={descParts.join(" · ") || "等待人工审批"}
                      args={formatApprovalArgs(ap)}
                      risk={ap.risk_level === "high" ? "high" : "low"}
                      status="pending"
                      approveLabel="批准"
                      rejectLabel="拒绝"
                      disabled={isBusy}
                      onApprove={() => {
                        setApprovalError(null);
                        approveMutation.mutate({
                          id: session.id,
                          requestId: ap.request_id,
                          approved: true,
                        });
                      }}
                      onReject={() => {
                        setApprovalError(null);
                        approveMutation.mutate({
                          id: session.id,
                          requestId: ap.request_id,
                          approved: false,
                        });
                      }}
                    />
                  );
                })}
              </div>
            )}
          </div>
        )}

        {steerFeedback && (
          <div
            role="status"
            className={`mx-auto mb-2 max-w-4xl flex items-center justify-between gap-2 rounded-xl border px-3 py-1.5 text-xs ${
              steerFeedback.tone === "emerald"
                ? "border-emerald-200 dark:border-emerald-800/60 bg-emerald-50 dark:bg-emerald-950/30 text-emerald-700 dark:text-emerald-300"
                : steerFeedback.tone === "amber"
                  ? "border-amber-200 dark:border-amber-800/60 bg-amber-50 dark:bg-amber-950/30 text-amber-700 dark:text-amber-300"
                  : steerFeedback.tone === "rose"
                    ? "border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 text-rose-700 dark:text-rose-300"
                    : "border-indigo-200 dark:border-indigo-800/60 bg-indigo-50 dark:bg-indigo-950/30 text-indigo-700 dark:text-indigo-300"
            }`}
          >
            <div className="flex items-center gap-1.5 min-w-0">
              <UiIcon name="zap" size={13} className="shrink-0" />
              <span className="truncate">{steerFeedback.text}</span>
            </div>
            <button
              type="button"
              onClick={() => setSteerFeedback(null)}
              aria-label="关闭 Steer 提示"
              className="rounded p-0.5 hover:bg-black/5 dark:hover:bg-white/10"
            >
              <UiIcon name="x" size={12} />
            </button>
          </div>
        )}

        {composerError && (
          <div className="mx-auto mb-2 max-w-4xl flex items-center gap-1.5 text-xs text-rose-600 dark:text-rose-400">
            <UiIcon name="alert-triangle" size={13} />
            <span>{composerError}</span>
          </div>
        )}

        <PromptQueueBar
          sessionId={session.id}
          sessionStatus={session.status}
          readOnly={session.capabilities?.read_only}
          focusAddSignal={queueFocusSignal}
        />

        {runtimePanelOpen && !session.capabilities?.read_only && (
          <SessionRuntimePanel
            sessionModel={session.model}
            sessionEffort={session.effort}
            sessionMode={session.mode}
            modelOverride={modelOverride}
            effortOverride={effortOverride}
            modeOverride={modeOverride}
            hasChanges={hasRuntimeOverrideChanges}
            isSaving={runtimeMutation.isPending}
            feedback={runtimeFeedback}
            onModelChange={setModelOverride}
            onEffortChange={setEffortOverride}
            onModeChange={setModeOverride}
            onReset={() => {
              setModelOverride(session.model ?? "");
              setEffortOverride(session.effort ?? "");
              setModeOverride(session.mode ?? "");
              setRuntimeFeedback(null);
            }}
            onSave={(body) => {
              if (!sessionId) return;
              setRuntimeFeedback(null);
              runtimeMutation.mutate({ id: sessionId, body });
            }}
          />
        )}

        <SessionComposer
          session={session}
          operatorId={operatorId}
          sendPending={sendMutation.isPending}
          pendingBlocksSend={pendingBlocksSend}
          steerPending={steerMutation.isPending}
          onSendMessage={handleSendMessage}
          onSteer={handleSteer}
          onStop={handleStopComposer}
          onToggleDiffDrawer={onToggleDiffDrawer}
          onFocusQueue={handleFocusQueue}
          onSetModelOverride={setModelOverride}
          onSetEffortOverride={setEffortOverride}
          onSetModeOverride={setModeOverride}
          onOpenRuntimePanel={handleOpenRuntimePanel}
          onComposerError={setComposerError}
        />
      </div>

      <ConfirmDialog
        isOpen={worktreeConfirmOpen}
        tone={worktreeDirtyPrompt ? "danger" : "warning"}
        title={
          worktreeDirtyPrompt
            ? "检测到未提交修改 — 确认强制清理 Worktree？"
            : "清理托管 Worktree"
        }
        description={
          worktreeDirtyPrompt
            ? `${worktreeDirtyPrompt} 强制清理将永久丢弃该 Worktree 中的未提交修改并删除临时分支，且不可撤销。`
            : "将移除该会话关联的托管 Git Worktree 工作目录与临时分支。若后续继续向此会话发送消息，系统会自动从主仓库重建干净的 Worktree。"
        }
        confirmText={worktreeDirtyPrompt ? "强制清理（丢弃修改）" : "确认清理"}
        cancelText="取消"
        loading={cleanupWorktreeMutation.isPending}
        onCancel={() => {
          if (cleanupWorktreeMutation.isPending) return;
          setWorktreeConfirmOpen(false);
          setWorktreeDirtyPrompt(null);
        }}
        onConfirm={() => {
          if (!sessionId) return;
          cleanupWorktreeMutation.mutate({
            id: sessionId,
            force: Boolean(worktreeDirtyPrompt),
          });
        }}
      />
    </div>
  );
};

export default SessionPane;
