import React, { useEffect, useMemo, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import type {
  Engine,
  NodeRecord,
  SessionSummary,
  TranscriptEvent,
  UserInfo,
} from "../api/types";
import { AutoScrollAnchor } from "../components/ui/AutoScrollAnchor";
import { ChatPromptInput } from "../components/ui/ChatPromptInput";
import { ChatSessionList, type ChatSessionItem } from "../components/ui/ChatSessionList";
import { DiffViewer, type DiffFile, type DiffLine } from "../components/ui/DiffViewer";
import { EmptyState } from "../components/ui/EmptyState";
import StatusCountTabs from "../components/ui/StatusCountTabs";
import { StatusIndicator, type StatusType } from "../components/ui/StatusIndicator";
import { StreamMarkdown } from "../components/ui/StreamMarkdown";
import { ThinkingBlock } from "../components/ui/ThinkingBlock";
import { ToolApprovalCard, type ToolApprovalStatus } from "../components/ui/ToolApprovalCard";
import { ToolCallBadge } from "../components/ui/ToolCallBadge";
import { UiIcon } from "../components/ui/UiIcon";
import {
  createClientToken,
  formatEngine,
  formatRelativeTime,
  SELECTABLE_ENGINES,
} from "../utils/format";

export interface WorkspacePageProps {
  user: UserInfo;
}

type FilterTab = "all" | "running" | "pending";

function asRecord(val: unknown): Record<string, unknown> {
  if (val && typeof val === "object" && !Array.isArray(val)) {
    return val as Record<string, unknown>;
  }
  return {};
}

function extractText(payload: unknown): string {
  if (typeof payload === "string") return payload;
  const obj = asRecord(payload);
  for (const key of ["text", "content", "delta", "message", "summary"]) {
    if (typeof obj[key] === "string") return obj[key] as string;
  }
  if (Object.keys(obj).length > 0) {
    try {
      return JSON.stringify(obj, null, 2);
    } catch {
      return "";
    }
  }
  return "";
}

function mergeEvents(older: TranscriptEvent[], latest: TranscriptEvent[]): TranscriptEvent[] {
  const byKey = new Map<string, TranscriptEvent>();
  for (const ev of [...older, ...latest]) {
    const key = ev.event_id || `seq:${ev.seq}`;
    byKey.set(key, ev);
  }
  return Array.from(byKey.values()).sort((a, b) => a.seq - b.seq);
}

type DisplayBlock =
  | { kind: "user"; key: string; text: string; emittedAt: string }
  | { kind: "assistant"; key: string; text: string; isDeltaStream: boolean; emittedAt: string }
  | { kind: "thinking"; key: string; text: string; durationSeconds?: number }
  | {
      kind: "tool";
      key: string;
      name: string;
      status: "running" | "success" | "error";
      args?: Record<string, unknown> | string;
      output?: unknown;
      error?: string;
    }
  | {
      kind: "approval";
      key: string;
      toolName: string;
      description?: string;
      args?: Record<string, unknown> | string;
      risk: "low" | "high";
      status: ToolApprovalStatus;
    }
  | { kind: "diff"; key: string; filename?: string; lines?: DiffLine[]; files?: DiffFile[] }
  | { kind: "status"; key: string; text: string; isError: boolean };

function buildDisplayBlocks(events: TranscriptEvent[]): DisplayBlock[] {
  const blocks: DisplayBlock[] = [];
  const toolIndexByCallId = new Map<string, number>();

  for (const ev of events) {
    const obj = asRecord(ev.payload);
    const key = ev.event_id || `seq-${ev.seq}`;

    if (ev.kind === "user_message") {
      blocks.push({
        kind: "user",
        key,
        text: extractText(ev.payload),
        emittedAt: ev.emitted_at,
      });
      continue;
    }

    if (ev.kind === "assistant_delta") {
      const deltaText = extractText(ev.payload);
      const prev = blocks[blocks.length - 1];
      if (prev && prev.kind === "assistant" && prev.isDeltaStream) {
        prev.text += deltaText;
      } else {
        blocks.push({
          kind: "assistant",
          key,
          text: deltaText,
          isDeltaStream: true,
          emittedAt: ev.emitted_at,
        });
      }
      continue;
    }

    if (ev.kind === "assistant_message") {
      const fullText = extractText(ev.payload);
      const prev = blocks[blocks.length - 1];
      if (prev && prev.kind === "assistant" && prev.isDeltaStream) {
        prev.text = fullText || prev.text;
        prev.isDeltaStream = false;
      } else {
        blocks.push({
          kind: "assistant",
          key,
          text: fullText,
          isDeltaStream: false,
          emittedAt: ev.emitted_at,
        });
      }
      continue;
    }

    if (ev.kind === "thinking" || ev.kind === "reasoning") {
      const durationSeconds =
        typeof obj.duration_seconds === "number" ? obj.duration_seconds : undefined;
      blocks.push({
        kind: "thinking",
        key,
        text: extractText(ev.payload),
        durationSeconds,
      });
      continue;
    }

    if (ev.kind === "approval_request" || ev.kind === "tool_approval") {
      const toolName =
        (typeof obj.tool_name === "string" && obj.tool_name) ||
        (typeof obj.name === "string" && obj.name) ||
        "tool";
      const risk = obj.risk === "high" ? "high" : "low";
      const status: ToolApprovalStatus =
        obj.status === "approved" || obj.status === "rejected" ? obj.status : "pending";
      blocks.push({
        kind: "approval",
        key,
        toolName,
        description: typeof obj.description === "string" ? obj.description : undefined,
        args: (obj.args ?? obj.arguments ?? obj.input) as Record<string, unknown> | string | undefined,
        risk,
        status,
      });
      continue;
    }

    if (ev.kind === "tool_call") {
      const callId =
        (typeof obj.call_id === "string" && obj.call_id) ||
        (typeof obj.tool_call_id === "string" && obj.tool_call_id) ||
        (typeof obj.id === "string" && obj.id) ||
        "";
      const name =
        (typeof obj.name === "string" && obj.name) ||
        (typeof obj.tool_name === "string" && obj.tool_name) ||
        (typeof obj.tool === "string" && obj.tool) ||
        "tool";
      const rawStatus = obj.status;
      const status: "running" | "success" | "error" =
        rawStatus === "success" || rawStatus === "error" ? rawStatus : "running";
      const idx = blocks.length;
      if (callId) {
        toolIndexByCallId.set(callId, idx);
      }
      blocks.push({
        kind: "tool",
        key,
        name,
        status,
        args: (obj.args ?? obj.arguments ?? obj.input) as Record<string, unknown> | string | undefined,
        output: obj.output ?? obj.result,
        error: typeof obj.error === "string" ? obj.error : undefined,
      });
      continue;
    }

    if (ev.kind === "tool_result") {
      const callId =
        (typeof obj.call_id === "string" && obj.call_id) ||
        (typeof obj.tool_call_id === "string" && obj.tool_call_id) ||
        (typeof obj.id === "string" && obj.id) ||
        "";
      const errText = typeof obj.error === "string" ? obj.error : undefined;
      const isError = Boolean(errText) || obj.is_error === true || obj.status === "error";
      const output = obj.output ?? obj.result ?? (errText ? undefined : extractText(ev.payload));

      if (callId && toolIndexByCallId.has(callId)) {
        const target = blocks[toolIndexByCallId.get(callId)!];
        if (target && target.kind === "tool") {
          target.status = isError ? "error" : "success";
          target.output = output;
          if (errText) target.error = errText;
          continue;
        }
      }

      blocks.push({
        kind: "tool",
        key,
        name:
          (typeof obj.name === "string" && obj.name) ||
          (typeof obj.tool_name === "string" && obj.tool_name) ||
          "tool_result",
        status: isError ? "error" : "success",
        output,
        error: errText,
      });
      continue;
    }

    if (ev.kind === "diff" && (Array.isArray(obj.files) || Array.isArray(obj.lines))) {
      blocks.push({
        kind: "diff",
        key,
        filename: typeof obj.filename === "string" ? obj.filename : undefined,
        lines: Array.isArray(obj.lines) ? (obj.lines as DiffLine[]) : undefined,
        files: Array.isArray(obj.files) ? (obj.files as DiffFile[]) : undefined,
      });
      continue;
    }

    if (ev.kind === "error" || ev.kind === "status") {
      blocks.push({
        kind: "status",
        key,
        text: extractText(ev.payload) || ev.kind,
        isError: ev.kind === "error",
      });
      continue;
    }

    blocks.push({
      kind: "status",
      key,
      text: `${ev.kind}: ${extractText(ev.payload)}`,
      isError: false,
    });
  }

  return blocks;
}

function mapSessionStatus(status: SessionSummary["status"]): {
  indicator: StatusType;
  label: string;
} {
  switch (status) {
    case "running":
      return { indicator: "busy", label: "运行中" };
    case "waiting_approval":
      return { indicator: "connecting", label: "待审批" };
    case "error":
      return { indicator: "error", label: "异常" };
    case "archived":
      return { indicator: "offline", label: "已归档" };
    case "idle":
    default:
      return { indicator: "online", label: "就绪" };
  }
}

export const WorkspacePage: React.FC<WorkspacePageProps> = ({ user }) => {
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const queryClient = useQueryClient();

  const [activeTab, setActiveTab] = useState<FilterTab>("all");
  const [mobileListOpen, setMobileListOpen] = useState(false);
  const [promptText, setPromptText] = useState("");
  const [composerError, setComposerError] = useState<string | null>(null);
  const [approvalOverrides, setApprovalOverrides] = useState<
    Record<string, ToolApprovalStatus>
  >({});

  // Older history pagination state per active session
  const [olderEvents, setOlderEvents] = useState<TranscriptEvent[]>([]);
  const [olderHasMore, setOlderHasMore] = useState<boolean | null>(null);
  const [coldSourceNote, setColdSourceNote] = useState<string | undefined>(undefined);
  const [loadingOlder, setLoadingOlder] = useState(false);

  // New session modal state
  const [newModalOpen, setNewModalOpen] = useState(false);
  const [selectedNodeId, setSelectedNodeId] = useState("");
  const [selectedEngine, setSelectedEngine] = useState<Engine>("claude_code");
  const [selectedProject, setSelectedProject] = useState("");
  const [customProject, setCustomProject] = useState("");
  const [sessionTitle, setSessionTitle] = useState("");
  const [initialPrompt, setInitialPrompt] = useState("");
  const [useWorktree, setUseWorktree] = useState(false);
  const [createError, setCreateError] = useState<string | null>(null);

  const sessionsQuery = useQuery({
    queryKey: ["sessions"],
    queryFn: api.listSessions,
  });

  const nodesQuery = useQuery({
    queryKey: ["nodes"],
    queryFn: api.listNodes,
  });

  const sessions = sessionsQuery.data?.sessions ?? [];
  const nodes = nodesQuery.data?.nodes ?? [];

  const nodeById = useMemo(() => {
    const map = new Map<string, NodeRecord>();
    for (const n of nodes) map.set(n.id, n);
    return map;
  }, [nodes]);

  // Open new session modal if ?new=1
  useEffect(() => {
    if (searchParams.get("new") === "1") {
      setNewModalOpen(true);
      const next = new URLSearchParams(searchParams);
      next.delete("new");
      setSearchParams(next, { replace: true });
    }
  }, [searchParams, setSearchParams]);

  // Sync default node/project/engine when modal opens or nodes load
  useEffect(() => {
    if (!newModalOpen || nodes.length === 0) return;
    const current = nodeById.get(selectedNodeId);
    const chosen =
      current || nodes.find((n) => n.status === "online") || nodes[0];
    if (!chosen) return;
    if (chosen.id !== selectedNodeId) {
      setSelectedNodeId(chosen.id);
    }
    const projects = chosen.telemetry?.projects ?? [];
    if (projects.length > 0 && !projects.includes(selectedProject)) {
      setSelectedProject(projects[0]);
    }
    const engines = chosen.telemetry?.engines ?? {};
    if (!engines[selectedEngine]) {
      const detected = SELECTABLE_ENGINES.find((e) => engines[e]);
      if (detected) setSelectedEngine(detected);
    }
  }, [newModalOpen, nodes, nodeById, selectedNodeId, selectedProject, selectedEngine]);

  const paramSessionId = searchParams.get("session");
  const activeSession = useMemo(() => {
    if (sessions.length === 0) return null;
    if (paramSessionId) {
      const found = sessions.find((s) => s.id === paramSessionId);
      if (found) return found;
    }
    return sessions[0];
  }, [sessions, paramSessionId]);

  const activeSessionId = activeSession?.id ?? null;

  // Reset pagination when switching sessions
  useEffect(() => {
    setOlderEvents([]);
    setOlderHasMore(null);
    setColdSourceNote(undefined);
    setComposerError(null);
    setApprovalOverrides({});
  }, [activeSessionId]);

  const eventsQuery = useQuery({
    queryKey: ["session-events", activeSessionId],
    queryFn: () => api.getSessionEvents(activeSessionId!, { limit: 100 }),
    enabled: Boolean(activeSessionId),
  });

  const mergedEvents = useMemo(
    () => mergeEvents(olderEvents, eventsQuery.data?.events ?? []),
    [olderEvents, eventsQuery.data?.events]
  );

  const displayBlocks = useMemo(
    () => buildDisplayBlocks(mergedEvents),
    [mergedEvents]
  );

  const hasMoreHistory =
    olderHasMore !== null ? olderHasMore : (eventsQuery.data?.has_more ?? false);
  const activeColdSource = coldSourceNote || eventsQuery.data?.cold_source;

  const handleLoadOlder = async () => {
    if (!activeSessionId || loadingOlder || mergedEvents.length === 0) return;
    const earliestSeq = mergedEvents[0].seq;
    setLoadingOlder(true);
    try {
      const res = await api.getSessionEvents(activeSessionId, {
        limit: 100,
        before_seq: earliestSeq,
      });
      setOlderEvents((prev) => mergeEvents(res.events, prev));
      setOlderHasMore(res.has_more);
      if (res.cold_source) setColdSourceNote(res.cold_source);
    } catch (err) {
      setComposerError(
        err instanceof Error ? err.message : "加载更早历史失败"
      );
    } finally {
      setLoadingOlder(false);
    }
  };

  const sendMutation = useMutation({
    mutationFn: ({ sessionId, text }: { sessionId: string; text: string }) =>
      api.sendSessionMessage(sessionId, text, createClientToken()),
    onSuccess: () => {
      setPromptText("");
      setComposerError(null);
      if (activeSessionId) {
        void queryClient.invalidateQueries({
          queryKey: ["session-events", activeSessionId],
        });
      }
      void queryClient.invalidateQueries({ queryKey: ["sessions"] });
    },
    onError: (err) => {
      setComposerError(err instanceof Error ? err.message : "发送消息失败");
    },
  });

  const stopMutation = useMutation({
    mutationFn: (sessionId: string) => api.stopSession(sessionId),
    onSuccess: () => {
      if (activeSessionId) {
        void queryClient.invalidateQueries({
          queryKey: ["session-events", activeSessionId],
        });
      }
      void queryClient.invalidateQueries({ queryKey: ["sessions"] });
    },
    onError: (err) => {
      setComposerError(err instanceof Error ? err.message : "停止会话失败");
    },
  });

  const createSessionMutation = useMutation({
    mutationFn: () => {
      const chosenNode = nodeById.get(selectedNodeId);
      const projects = chosenNode?.telemetry?.projects ?? [];
      const finalProject =
        projects.length > 0 && selectedProject !== "__custom__"
          ? selectedProject
          : customProject.trim();

      if (!selectedNodeId) throw new Error("请选择目标计算节点");
      if (!finalProject) throw new Error("请选择或输入项目目录");

      return api.createSession({
        node_id: selectedNodeId,
        engine: selectedEngine,
        project: finalProject,
        title: sessionTitle.trim() || undefined,
        prompt: initialPrompt.trim() || undefined,
        use_worktree: useWorktree,
      });
    },
    onSuccess: (res) => {
      setCreateError(null);
      setNewModalOpen(false);
      setSessionTitle("");
      setInitialPrompt("");
      setUseWorktree(false);
      void queryClient.invalidateQueries({ queryKey: ["sessions"] });
      if (res.session?.id) {
        setSearchParams({ session: res.session.id });
        void queryClient.invalidateQueries({
          queryKey: ["session-events", res.session.id],
        });
      }
    },
    onError: (err) => {
      setCreateError(err instanceof Error ? err.message : "创建对话失败");
    },
  });

  const runningCount = sessions.filter((s) => s.status === "running").length;
  const pendingCount = sessions.filter(
    (s) => s.status === "waiting_approval" || s.status === "error"
  ).length;

  const filteredSessions = useMemo(() => {
    if (activeTab === "running") {
      return sessions.filter((s) => s.status === "running");
    }
    if (activeTab === "pending") {
      return sessions.filter(
        (s) => s.status === "waiting_approval" || s.status === "error"
      );
    }
    return sessions;
  }, [sessions, activeTab]);

  const chatSessionItems = useMemo<ChatSessionItem[]>(() => {
    return filteredSessions.map((s) => {
      const nodeName = s.node_id ? nodeById.get(s.node_id)?.name : undefined;
      const group =
        s.status === "running"
          ? "运行中"
          : s.status === "waiting_approval"
            ? "待审批"
            : "最近会话";
      return {
        id: s.id,
        title: s.title || `${formatEngine(s.engine)} · ${s.project || s.id.slice(0, 8)}`,
        timeLabel: `${formatEngine(s.engine)}${nodeName ? ` · ${nodeName}` : ""} · ${formatRelativeTime(
          s.updated_at
        )}`,
        group,
      };
    });
  }, [filteredSessions, nodeById]);

  const handleSelectSession = (item: ChatSessionItem) => {
    setSearchParams({ session: String(item.id) });
    setMobileListOpen(false);
  };

  const handleApprovalDecision = (
    blockKey: string,
    toolName: string,
    decision: "approved" | "rejected"
  ) => {
    if (!activeSessionId) return;
    setApprovalOverrides((prev) => ({ ...prev, [blockKey]: decision }));
    const replyText =
      decision === "approved"
        ? `Approve tool execution: ${toolName}`
        : `Reject tool execution: ${toolName}`;
    sendMutation.mutate({ sessionId: activeSessionId, text: replyText });
  };

  const sessionStatusInfo = activeSession
    ? mapSessionStatus(activeSession.status)
    : null;
  const activeNode = activeSession?.node_id
    ? nodeById.get(activeSession.node_id)
    : undefined;

  const selectedModalNode = nodeById.get(selectedNodeId);
  const modalProjects = selectedModalNode?.telemetry?.projects ?? [];

  const sessionSidebar = (
    <div className="flex h-full flex-col gap-2 p-3 bg-zinc-50/70 dark:bg-zinc-950/60 border-r border-zinc-200 dark:border-zinc-800">
      <button
        type="button"
        onClick={() => {
          setCreateError(null);
          setNewModalOpen(true);
        }}
        className="flex items-center justify-center gap-2 rounded-xl bg-indigo-600 hover:bg-indigo-500 px-3 py-2 text-xs font-semibold text-white shadow-sm transition-colors"
      >
        <UiIcon name="plus" size={14} />
        <span>新建对话</span>
      </button>

      <StatusCountTabs
        size="sm"
        fullWidth
        value={activeTab}
        onChange={(id) => setActiveTab(id as FilterTab)}
        tabs={[
          { id: "all", label: "全部", count: sessions.length },
          { id: "running", label: "运行中", count: runningCount },
          { id: "pending", label: "待处理", count: pendingCount },
        ]}
      />

      <ChatSessionList
        sessions={chatSessionItems}
        activeId={activeSessionId}
        onSelect={handleSelectSession}
        title="会话列表"
        emptyText="暂无符合条件的会话"
        user={{
          name: user.display_name || user.username,
          email: `@${user.username}`,
        }}
        onUserClick={() => navigate("/settings")}
        className="flex-1 !w-full min-h-0"
      />
    </div>
  );

  return (
    <div className="relative flex h-full w-full overflow-hidden">
      {/* Desktop Session Sidebar */}
      <div className="hidden lg:block w-72 shrink-0 h-full">{sessionSidebar}</div>

      {/* Mobile Session Drawer */}
      {mobileListOpen && (
        <div className="fixed inset-0 z-40 flex lg:hidden">
          <div
            className="fixed inset-0 bg-black/40"
            onClick={() => setMobileListOpen(false)}
          />
          <div className="relative z-10 w-72 h-full bg-white dark:bg-zinc-950 shadow-2xl">
            {sessionSidebar}
          </div>
        </div>
      )}

      {/* Center Conversation Stream */}
      <div className="flex flex-1 flex-col min-w-0 h-full bg-white dark:bg-zinc-900">
        {!activeSession ? (
          <div className="flex flex-1 flex-col items-center justify-center p-6">
            <div className="lg:hidden mb-4">
              <button
                type="button"
                onClick={() => setMobileListOpen(true)}
                className="inline-flex items-center gap-1.5 rounded-xl border border-zinc-200 dark:border-zinc-700 px-3 py-1.5 text-xs font-medium"
              >
                <UiIcon name="layers" size={14} />
                <span>打开会话列表</span>
              </button>
            </div>
            <EmptyState
              icon="terminal"
              title="尚未选择工作台会话"
              description="在左侧选择一个现有会话，或点击下方按钮在任意在线节点上启动新的 Agent 对话。"
              actionLabel="新建对话"
              onAction={() => {
                setCreateError(null);
                setNewModalOpen(true);
              }}
            />
          </div>
        ) : (
          <>
            {/* Active Session Header */}
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-zinc-200 dark:border-zinc-800 px-4 py-3 shrink-0 bg-white/95 dark:bg-zinc-900/95">
              <div className="flex items-center gap-2.5 min-w-0">
                <button
                  type="button"
                  onClick={() => setMobileListOpen(true)}
                  className="lg:hidden rounded-lg border border-zinc-200 dark:border-zinc-700 p-1.5 text-zinc-500 hover:text-zinc-800 dark:hover:text-zinc-200"
                  title="会话列表"
                >
                  <UiIcon name="layers" size={15} />
                </button>
                <div className="min-w-0">
                  <div className="flex items-center gap-2 flex-wrap">
                    <h1 className="text-sm font-bold text-zinc-900 dark:text-zinc-100 truncate max-w-md">
                      {activeSession.title || formatEngine(activeSession.engine)}
                    </h1>
                    {sessionStatusInfo && (
                      <StatusIndicator
                        status={sessionStatusInfo.indicator}
                        label={sessionStatusInfo.label}
                      />
                    )}
                  </div>
                  <div className="mt-0.5 flex flex-wrap items-center gap-2 text-[11px] text-zinc-500 dark:text-zinc-400">
                    <span className="rounded bg-zinc-100 dark:bg-zinc-800 px-1.5 py-0.5 font-mono text-zinc-700 dark:text-zinc-300">
                      {formatEngine(activeSession.engine)}
                    </span>
                    {activeNode && (
                      <span className="inline-flex items-center gap-1">
                        <UiIcon name="cpu" size={11} />
                        {activeNode.name}
                      </span>
                    )}
                    {activeSession.project && (
                      <span className="font-mono truncate max-w-[220px]">
                        {activeSession.project}
                      </span>
                    )}
                    <span className="inline-flex items-center gap-1">
                      <UiIcon name="git-branch" size={11} />
                      {activeSession.use_worktree ? "git worktree" : "原目录"}
                    </span>
                    {activeColdSource && (
                      <span className="rounded bg-amber-50 dark:bg-amber-950/40 px-1.5 py-0.5 text-amber-700 dark:text-amber-300">
                        冷源: {activeColdSource}
                      </span>
                    )}
                  </div>
                </div>
              </div>

              <div className="flex items-center gap-2 shrink-0">
                {activeSession.status === "running" && activeSession.capabilities?.stop && (
                  <button
                    type="button"
                    disabled={stopMutation.isPending}
                    onClick={() => stopMutation.mutate(activeSession.id)}
                    className="inline-flex items-center gap-1.5 rounded-xl border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/40 px-3 py-1.5 text-xs font-medium text-rose-700 dark:text-rose-300 hover:bg-rose-100 dark:hover:bg-rose-950/70 transition-colors disabled:opacity-50"
                  >
                    <UiIcon name="square" size={12} />
                    <span>停止任务</span>
                  </button>
                )}
              </div>
            </div>

            {/* Transcript Stream */}
            <div className="flex-1 overflow-y-auto px-4 py-5 sm:px-6">
              <div className="mx-auto max-w-4xl space-y-4">
                {hasMoreHistory && (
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
                ) : displayBlocks.length === 0 ? (
                  <EmptyState
                    icon="sparkles"
                    title="对话已就绪"
                    description="在下方输入指令，消息将通过签名命令通道派发至目标节点。"
                  />
                ) : (
                  displayBlocks.map((block, idx) => {
                    const isLast = idx === displayBlocks.length - 1;
                    const isRunning = activeSession.status === "running";

                    if (block.kind === "user") {
                      return (
                        <div key={block.key} className="flex justify-end">
                          <div className="max-w-[82%] rounded-2xl rounded-tr-sm bg-indigo-600 px-4 py-2.5 text-sm text-white shadow-sm whitespace-pre-wrap break-words">
                            {block.text}
                          </div>
                        </div>
                      );
                    }

                    if (block.kind === "assistant") {
                      return (
                        <div
                          key={block.key}
                          className="rounded-2xl border border-zinc-100 dark:border-zinc-800/80 bg-zinc-50/50 dark:bg-zinc-950/30 px-4 py-3"
                        >
                          <StreamMarkdown
                            content={block.text}
                            isStreaming={isLast && isRunning && block.isDeltaStream}
                          />
                        </div>
                      );
                    }

                    if (block.kind === "thinking") {
                      return (
                        <ThinkingBlock
                          key={block.key}
                          content={block.text}
                          isThinking={isLast && isRunning}
                          durationSeconds={block.durationSeconds}
                        />
                      );
                    }

                    if (block.kind === "tool") {
                      return (
                        <ToolCallBadge
                          key={block.key}
                          name={block.name}
                          status={block.status}
                          args={block.args}
                          output={block.output}
                          error={block.error}
                        />
                      );
                    }

                    if (block.kind === "approval") {
                      const effectiveStatus =
                        approvalOverrides[block.key] ?? block.status;
                      return (
                        <ToolApprovalCard
                          key={block.key}
                          toolName={block.toolName}
                          description={block.description}
                          args={block.args}
                          risk={block.risk}
                          status={effectiveStatus}
                          onApprove={() =>
                            handleApprovalDecision(block.key, block.toolName, "approved")
                          }
                          onReject={() =>
                            handleApprovalDecision(block.key, block.toolName, "rejected")
                          }
                        />
                      );
                    }

                    if (block.kind === "diff") {
                      return (
                        <DiffViewer
                          key={block.key}
                          filename={block.filename}
                          lines={block.lines}
                          files={block.files}
                        />
                      );
                    }

                    return (
                      <div
                        key={block.key}
                        className={`flex items-start gap-2 rounded-xl border px-3.5 py-2 text-xs ${
                          block.isError
                            ? "border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 text-rose-700 dark:text-rose-300"
                            : "border-zinc-200/80 dark:border-zinc-800 bg-zinc-50 dark:bg-zinc-900/60 text-zinc-500 dark:text-zinc-400"
                        }`}
                      >
                        <UiIcon
                          name={block.isError ? "alert-triangle" : "info"}
                          size={14}
                          className="shrink-0 mt-0.5"
                        />
                        <span className="whitespace-pre-wrap break-words">{block.text}</span>
                      </div>
                    );
                  })
                )}

                <AutoScrollAnchor isStreaming={activeSession.status === "running"} />
              </div>
            </div>

            {/* Composer */}
            <div className="border-t border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 px-4 py-3 shrink-0">
              {composerError && (
                <div className="mx-auto mb-2 max-w-4xl flex items-center gap-1.5 text-xs text-rose-600 dark:text-rose-400">
                  <UiIcon name="alert-triangle" size={13} />
                  <span>{composerError}</span>
                </div>
              )}

              <ChatPromptInput
                value={promptText}
                onChange={setPromptText}
                onSubmit={() => {
                  const trimmed = promptText.trim();
                  if (!trimmed || !activeSessionId) return;
                  sendMutation.mutate({ sessionId: activeSessionId, text: trimmed });
                }}
                onStop={() => {
                  if (activeSessionId) stopMutation.mutate(activeSessionId);
                }}
                isGenerating={activeSession.status === "running"}
                disabled={
                  activeSession.capabilities?.read_only || sendMutation.isPending
                }
                allowAttachments={false}
                placeholder={
                  activeSession.capabilities?.read_only
                    ? "当前会话为只读模式"
                    : "输入指令发送给 Agent... (Enter 发送，Shift+Enter 换行)"
                }
              />
            </div>
          </>
        )}
      </div>

      {/* New Session Modal */}
      {newModalOpen && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/45 backdrop-blur-xs p-4"
          onClick={() => setNewModalOpen(false)}
          role="dialog"
          aria-modal="true"
          aria-label="新建对话"
        >
          <div
            className="w-full max-w-lg rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-6 shadow-2xl space-y-4"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2.5">
                <div className="rounded-xl bg-indigo-50 dark:bg-indigo-950/50 p-2 text-indigo-600 dark:text-indigo-400">
                  <UiIcon name="sparkles" size={18} />
                </div>
                <div>
                  <h2 className="text-sm font-bold text-zinc-900 dark:text-zinc-100">
                    新建 Agent 对话
                  </h2>
                  <p className="text-[11px] text-zinc-500 dark:text-zinc-400">
                    选择计算节点、白名单项目目录与执行引擎
                  </p>
                </div>
              </div>
              <button
                type="button"
                onClick={() => setNewModalOpen(false)}
                className="rounded-lg p-1.5 text-zinc-400 hover:bg-zinc-100 dark:hover:bg-zinc-800 hover:text-zinc-700 dark:hover:text-zinc-200"
              >
                <UiIcon name="x" size={16} />
              </button>
            </div>

            {createError && (
              <div className="flex items-start gap-2 rounded-xl border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 px-3 py-2 text-xs text-rose-700 dark:text-rose-300">
                <UiIcon name="alert-triangle" size={14} className="shrink-0 mt-0.5" />
                <span>{createError}</span>
              </div>
            )}

            <div className="space-y-3.5">
              {/* Node Selector */}
              <div>
                <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300 mb-1">
                  目标节点
                </label>
                <select
                  value={selectedNodeId}
                  onChange={(e) => {
                    const nextId = e.target.value;
                    setSelectedNodeId(nextId);
                    const nextNode = nodeById.get(nextId);
                    const nextProjects = nextNode?.telemetry?.projects ?? [];
                    setSelectedProject(nextProjects[0] || "__custom__");
                  }}
                  className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-2 text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
                >
                  {nodes.length === 0 ? (
                    <option value="">暂无可用节点</option>
                  ) : (
                    nodes.map((node) => (
                      <option key={node.id} value={node.id}>
                        {node.name} ({node.status === "online" ? "在线" : "离线"} ·{" "}
                        {node.telemetry?.os || "unknown"})
                      </option>
                    ))
                  )}
                </select>
              </div>

              {/* Project Selector */}
              <div>
                <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300 mb-1">
                  项目目录
                </label>
                {modalProjects.length > 0 && (
                  <select
                    value={selectedProject}
                    onChange={(e) => setSelectedProject(e.target.value)}
                    className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-2 text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
                  >
                    {modalProjects.map((proj) => (
                      <option key={proj} value={proj}>
                        {proj}
                      </option>
                    ))}
                    <option value="__custom__">自定义项目路径...</option>
                  </select>
                )}
                {(modalProjects.length === 0 || selectedProject === "__custom__") && (
                  <input
                    type="text"
                    value={customProject}
                    onChange={(e) => setCustomProject(e.target.value)}
                    placeholder="输入授权项目名或路径"
                    className="mt-2 w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-2 text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
                  />
                )}
              </div>

              {/* Engine Selector */}
              <div>
                <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300 mb-1.5">
                  Agent 引擎
                </label>
                <div className="grid grid-cols-3 gap-2 sm:grid-cols-5">
                  {SELECTABLE_ENGINES.map((engine) => {
                    const detected = selectedModalNode?.telemetry?.engines?.[engine];
                    const active = selectedEngine === engine;
                    return (
                      <button
                        key={engine}
                        type="button"
                        onClick={() => setSelectedEngine(engine)}
                        className={`flex flex-col items-center justify-center rounded-xl border px-2 py-2 text-[11px] font-medium transition-all ${
                          active
                            ? "border-indigo-500 bg-indigo-50 dark:bg-indigo-950/50 text-indigo-700 dark:text-indigo-300"
                            : "border-zinc-200 dark:border-zinc-800 bg-zinc-50 dark:bg-zinc-950 text-zinc-600 dark:text-zinc-400 hover:border-zinc-300 dark:hover:border-zinc-700"
                        }`}
                      >
                        <span>{formatEngine(engine)}</span>
                        <span
                          className={`mt-0.5 text-[9px] ${
                            detected
                              ? "text-emerald-600 dark:text-emerald-400"
                              : "text-zinc-400"
                          }`}
                        >
                          {detected ? "已就绪" : "未探测"}
                        </span>
                      </button>
                    );
                  })}
                </div>
              </div>

              {/* Directory Mode: default original project dir + optional git worktree */}
              <label className="flex items-start gap-2.5 rounded-xl border border-zinc-200 dark:border-zinc-800 bg-zinc-50/70 dark:bg-zinc-950/50 px-3.5 py-2.5 cursor-pointer">
                <input
                  type="checkbox"
                  checked={useWorktree}
                  onChange={(e) => setUseWorktree(e.target.checked)}
                  className="mt-0.5 h-4 w-4 rounded border-zinc-300 text-indigo-600 focus:ring-indigo-500"
                />
                <div className="text-xs">
                  <div className="font-medium text-zinc-800 dark:text-zinc-200 flex items-center gap-1.5">
                    <UiIcon name="git-branch" size={13} className="text-indigo-500" />
                    <span>使用独立 git worktree 隔离分支</span>
                  </div>
                  <div className="text-[11px] text-zinc-500 dark:text-zinc-400 mt-0.5">
                    默认直接在原项目目录执行；勾选后将为本会话创建独立 worktree。
                  </div>
                </div>
              </label>

              {/* Optional Title */}
              <div>
                <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300 mb-1">
                  会话标题（可选）
                </label>
                <input
                  type="text"
                  value={sessionTitle}
                  onChange={(e) => setSessionTitle(e.target.value)}
                  placeholder="留空则由系统自动生成"
                  className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-2 text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
                />
              </div>

              {/* Optional Initial Prompt */}
              <div>
                <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300 mb-1">
                  初始提示词（可选）
                </label>
                <textarea
                  rows={3}
                  value={initialPrompt}
                  onChange={(e) => setInitialPrompt(e.target.value)}
                  placeholder="输入启动后立即发送的首条任务指令..."
                  className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-2 text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none resize-none"
                />
              </div>
            </div>

            <div className="flex items-center justify-end gap-2 pt-2 border-t border-zinc-100 dark:border-zinc-800">
              <button
                type="button"
                onClick={() => setNewModalOpen(false)}
                className="rounded-xl border border-zinc-200 dark:border-zinc-700 px-3.5 py-2 text-xs font-medium text-zinc-600 dark:text-zinc-300 hover:bg-zinc-100 dark:hover:bg-zinc-800"
              >
                取消
              </button>
              <button
                type="button"
                disabled={createSessionMutation.isPending || nodes.length === 0}
                onClick={() => createSessionMutation.mutate()}
                className="inline-flex items-center gap-1.5 rounded-xl bg-indigo-600 hover:bg-indigo-500 px-4 py-2 text-xs font-semibold text-white disabled:opacity-50"
              >
                {createSessionMutation.isPending && (
                  <UiIcon name="loader" size={13} className="animate-spin" />
                )}
                <span>启动对话</span>
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};

export default WorkspacePage;
