import React, { useEffect, useMemo, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import type {
  NodeRecord,
  PendingApproval,
  SessionSummary,
  TranscriptEvent,
} from "../../api/types";
import { createClientToken, formatEngine } from "../../utils/format";
import { AutoScrollAnchor } from "../ui/AutoScrollAnchor";
import { ChatPromptInput, type Attachment } from "../ui/ChatPromptInput";
import { DiffViewer, type DiffFile, type DiffLine } from "../ui/DiffViewer";
import { EmptyState } from "../ui/EmptyState";
import { StatusIndicator, type StatusType } from "../ui/StatusIndicator";
import { StreamMarkdown } from "../ui/StreamMarkdown";
import { Tag } from "../ui/Tag";
import { ThinkingBlock } from "../ui/ThinkingBlock";
import { ToolApprovalCard, type ToolApprovalStatus } from "../ui/ToolApprovalCard";
import { ToolCallBadge } from "../ui/ToolCallBadge";
import { UiIcon } from "../ui/UiIcon";
import { PromptQueueBar } from "./PromptQueueBar";

export interface SessionPaneProps {
  session: SessionSummary | null;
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
  | { kind: "user"; key: string; text: string; emittedAt: string; delivery?: "sending" | "queued" | "failed"; retryToken?: string }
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
      requestId: string;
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
      const requestId =
        (typeof obj.request_id === "string" && obj.request_id) ||
        (typeof obj.id === "string" && obj.id) ||
        key;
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
        requestId,
        toolName,
        description:
          (typeof obj.description === "string" && obj.description) ||
          (typeof obj.summary === "string" ? obj.summary : undefined),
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

interface SlashCommandItem {
  command: string;
  label: string;
  description: string;
  icon: "square" | "git-branch" | "cpu" | "sliders" | "lock" | "zap" | "layers" | "x";
}

const SLASH_COMMANDS: SlashCommandItem[] = [
  {
    command: "/stop",
    label: "/stop",
    description: "停止当前运行中的 Turn",
    icon: "square",
  },
  {
    command: "/diff",
    label: "/diff",
    description: "打开 Diff & 评审抽屉",
    icon: "git-branch",
  },
  {
    command: "/model ",
    label: "/model <name>",
    description: "设置下一条消息的 Model 覆盖",
    icon: "cpu",
  },
  {
    command: "/effort ",
    label: "/effort <low|medium|high>",
    description: "设置推理深度 Effort 覆盖",
    icon: "sliders",
  },
  {
    command: "/mode confirm",
    label: "/mode confirm",
    description: "切换运行模式为 confirm（高风险工具需审批）",
    icon: "lock",
  },
  {
    command: "/mode auto",
    label: "/mode auto",
    description: "切换运行模式为 auto（自动执行）",
    icon: "zap",
  },
  {
    command: "/mode plan",
    label: "/mode plan",
    description: "切换运行模式为 plan（只规划不修改）",
    icon: "sliders",
  },
  {
    command: "/queue",
    label: "/queue",
    description: "切换并聚焦 Prompt Queue 排队输入",
    icon: "layers",
  },
  {
    command: "/clear",
    label: "/clear",
    description: "清空当前输入框内容",
    icon: "x",
  },
];

interface MentionMatch {
  query: string;
  start: number;
  end: number;
}

function detectMentionAtCursor(text: string, cursor: number): MentionMatch | null {
  const safeCursor = Math.max(0, Math.min(cursor, text.length));
  const before = text.slice(0, safeCursor);
  const match = /(?:^|\s)@([^\s@]*)$/.exec(before);
  if (!match) return null;
  const query = match[1] ?? "";
  const atIndex = before.lastIndexOf("@");
  if (atIndex < 0) return null;
  return {
    query,
    start: atIndex,
    end: safeCursor,
  };
}

function formatApprovalArgs(ap: PendingApproval): Record<string, unknown> | string | undefined {
  const raw = ap.input ?? ap.args;
  if (raw === undefined || raw === null) return undefined;
  if (typeof raw === "string") return raw.trim() || undefined;
  if (typeof raw === "object" && !Array.isArray(raw)) {
    const obj = raw as Record<string, unknown>;
    return Object.keys(obj).length > 0 ? obj : undefined;
  }
  try {
    return JSON.stringify(raw, null, 2);
  } catch {
    return String(raw);
  }
}

export const SessionPane: React.FC<SessionPaneProps> = ({
  session,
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
  const composerRef = useRef<HTMLTextAreaElement | null>(null);

  const [promptText, setPromptText] = useState("");
  const [cursorPos, setCursorPos] = useState(0);
  const [attachments, setAttachments] = useState<Attachment[]>([]);
  const [uploadingAttachment, setUploadingAttachment] = useState(false);
  const [modelOverride, setModelOverride] = useState("");
  const [effortOverride, setEffortOverride] = useState("");
  const [modeOverride, setModeOverride] = useState("");
  const [runtimePanelOpen, setRuntimePanelOpen] = useState(false);
  const [composerError, setComposerError] = useState<string | null>(null);
  const [pendingUser, setPendingUser] = useState<{
    text: string;
    token: string;
    baseSeq: number;
    delivery: "sending" | "queued" | "failed";
  } | null>(null);
  const [approvalError, setApprovalError] = useState<string | null>(null);
  const [pendingApprovalReqId, setPendingApprovalReqId] = useState<string | null>(null);
  const [approvalOverrides, setApprovalOverrides] = useState<Record<string, ToolApprovalStatus>>({});
  const [queueFocusSignal, setQueueFocusSignal] = useState(0);
  const [slashDismissed, setSlashDismissed] = useState(false);
  const [slashActiveIndex, setSlashActiveIndex] = useState(0);
  const [mentionDismissedToken, setMentionDismissedToken] = useState<string | null>(null);
  const [debouncedMentionQuery, setDebouncedMentionQuery] = useState("");
  const [mentionActiveIndex, setMentionActiveIndex] = useState(0);
  const [olderEvents, setOlderEvents] = useState<TranscriptEvent[]>([]);
  const [olderHasMore, setOlderHasMore] = useState<boolean | null>(null);
  const [noMoreColdHistory, setNoMoreColdHistory] = useState(false);
  const [coldSourceNote, setColdSourceNote] = useState<string | undefined>(undefined);
  const [loadingOlder, setLoadingOlder] = useState(false);

  useEffect(() => {
    setOlderEvents([]);
    setOlderHasMore(null);
    setNoMoreColdHistory(false);
    setColdSourceNote(undefined);
    setComposerError(null);
    setPendingUser(null);
    setApprovalError(null);
    setPendingApprovalReqId(null);
    setApprovalOverrides({});
    setAttachments([]);
    setRuntimePanelOpen(false);
    setSlashDismissed(false);
    setMentionDismissedToken(null);
  }, [sessionId]);

  useEffect(() => {
    setModelOverride(session?.model ?? "");
    setEffortOverride(session?.effort ?? "");
    setModeOverride(session?.mode ?? "");
  }, [sessionId, session?.model, session?.effort, session?.mode]);

  const eventsQuery = useQuery({
    queryKey: ["session-events", sessionId],
    queryFn: () => api.getSessionEvents(sessionId!, { limit: 100 }),
    enabled: Boolean(sessionId),
  });

  const approvalsQuery = useQuery({
    queryKey: ["session-approvals", sessionId],
    queryFn: () => api.getSessionApprovals(sessionId!),
    enabled: Boolean(sessionId),
  });

  const pendingApprovals = useMemo(
    () => approvalsQuery.data?.approvals ?? [],
    [approvalsQuery.data?.approvals]
  );

  // /slash command matching
  const slashMatches = useMemo(() => {
    if (!promptText.startsWith("/") || promptText.includes("\n") || slashDismissed) {
      return [];
    }
    const lower = promptText.toLowerCase();
    return SLASH_COMMANDS.filter((item) => item.command.toLowerCase().startsWith(lower));
  }, [promptText, slashDismissed]);

  const slashPopoverOpen = slashMatches.length > 0;

  useEffect(() => {
    setSlashActiveIndex(0);
  }, [promptText]);

  // @file mention matching & 200ms debounce
  const hasWorkDir = Boolean(session?.work_dir?.trim());
  const mentionMatch = useMemo(() => {
    if (!hasWorkDir || slashPopoverOpen) return null;
    return detectMentionAtCursor(promptText, cursorPos);
  }, [hasWorkDir, slashPopoverOpen, promptText, cursorPos]);

  const mentionToken = mentionMatch ? `${mentionMatch.start}:${mentionMatch.query}` : null;
  const mentionPopoverCandidate =
    Boolean(sessionId) &&
    mentionMatch !== null &&
    mentionToken !== mentionDismissedToken;

  useEffect(() => {
    if (!mentionPopoverCandidate || !mentionMatch) {
      setDebouncedMentionQuery("");
      return;
    }
    const timer = setTimeout(() => {
      setDebouncedMentionQuery(mentionMatch.query);
    }, 200);
    return () => clearTimeout(timer);
  }, [mentionPopoverCandidate, mentionMatch]);

  const fileSearchQuery = useQuery({
    queryKey: ["session-files", sessionId, debouncedMentionQuery],
    queryFn: () => api.searchSessionFiles(sessionId!, debouncedMentionQuery, 20),
    enabled: Boolean(sessionId && hasWorkDir && mentionPopoverCandidate),
    staleTime: 10_000,
    retry: false,
  });

  const mentionFiles = useMemo(
    () => fileSearchQuery.data?.files ?? [],
    [fileSearchQuery.data?.files]
  );
  const mentionPopoverOpen = mentionPopoverCandidate;

  useEffect(() => {
    setMentionActiveIndex(0);
  }, [mentionFiles.length, debouncedMentionQuery]);

  const mergedEvents = useMemo(
    () => mergeEvents(olderEvents, eventsQuery.data?.events ?? []),
    [olderEvents, eventsQuery.data?.events]
  );

  useEffect(() => {
    if (!pendingUser) return;
    const confirmed = mergedEvents.some((event) =>
      event.kind === "user_message" && event.seq > pendingUser.baseSeq &&
      extractText(event.payload) === pendingUser.text
    );
    if (confirmed) setPendingUser(null);
  }, [mergedEvents, pendingUser]);

  const displayBlocks = useMemo(() => {
    const blocks = buildDisplayBlocks(mergedEvents);
    if (!pendingUser) return blocks;
    const alreadyInHistory = mergedEvents.some((event) =>
      event.kind === "user_message" && event.seq > pendingUser.baseSeq &&
      extractText(event.payload) === pendingUser.text
    );
    if (!alreadyInHistory) blocks.push({
      kind: "user",
      key: `pending:${pendingUser.token}`,
      text: pendingUser.text,
      emittedAt: new Date().toISOString(),
      delivery: pendingUser.delivery,
      retryToken: pendingUser.delivery === "failed" ? pendingUser.token : undefined,
    });
    return blocks;
  }, [mergedEvents, pendingUser]);

  const hasMoreHistory =
    olderHasMore !== null ? olderHasMore : (eventsQuery.data?.has_more ?? false);
  const canLoadOlder =
    mergedEvents.length > 0 && (hasMoreHistory || !noMoreColdHistory);
  const activeColdSource = coldSourceNote || eventsQuery.data?.cold_source;

  const handleLoadOlder = async () => {
    if (!sessionId || loadingOlder || mergedEvents.length === 0) return;
    const earliestSeq = mergedEvents[0].seq;
    setLoadingOlder(true);
    try {
      const res = await api.getSessionEvents(sessionId, {
        limit: 100,
        before_seq: earliestSeq,
      });
      const existingIds = new Set(mergedEvents.map((e) => e.event_id || `seq:${e.seq}`));
      const newlyFetched = res.events.filter(
        (e) => !existingIds.has(e.event_id || `seq:${e.seq}`)
      );
      setOlderEvents((prev) => mergeEvents(res.events, prev));
      setOlderHasMore(res.has_more);
      if (!res.has_more && newlyFetched.length === 0) {
        setNoMoreColdHistory(true);
      }
      if (res.cold_source) setColdSourceNote(res.cold_source);
    } catch (err) {
      setComposerError(err instanceof Error ? err.message : "加载更早历史失败");
    } finally {
      setLoadingOlder(false);
    }
  };

  const handleAddAttachment = async (file: File) => {
    if (!sessionId) return;
    setUploadingAttachment(true);
    setComposerError(null);
    try {
      const res = await api.uploadArtifact(file, {
        session_id: sessionId,
        name: file.name,
      });
      const art = res.artifact;
      setAttachments((prev) => [
        ...prev,
        {
          id: art.id,
          name: art.name,
          url: api.artifactDownloadUrl(art.id),
          type: file.type.startsWith("image/") ? "image" : "file",
        },
      ]);
    } catch (err) {
      setComposerError(err instanceof Error ? err.message : "上传附件失败");
    } finally {
      setUploadingAttachment(false);
    }
  };

  const handleRemoveAttachment = (id: string) => {
    setAttachments((prev) => prev.filter((a) => a.id !== id));
  };

  const sendMutation = useMutation({
    mutationFn: ({ id, text, token }: { id: string; text: string; token: string }) => {
      const trimmedModel = modelOverride.trim();
      const trimmedEffort = effortOverride.trim();
      const trimmedMode = modeOverride.trim();
      const hasRuntimeOpts =
        Boolean(trimmedModel) || Boolean(trimmedEffort) || Boolean(trimmedMode);
      return api.sendSessionMessage(
        id,
        text,
        token,
        hasRuntimeOpts
          ? {
              model: trimmedModel || undefined,
              effort: trimmedEffort || undefined,
              mode: trimmedMode || undefined,
            }
          : undefined
      );
    },
    onSuccess: (_result, variables) => {
      setPendingUser((current) => current?.token === variables.token ? { ...current, delivery: "queued" } : current);
      setPromptText("");
      setAttachments([]);
      setComposerError(null);
      if (sessionId) {
        void queryClient.invalidateQueries({ queryKey: ["session-events", sessionId] });
        void queryClient.invalidateQueries({ queryKey: ["session-queue", sessionId] });
      }
      void queryClient.invalidateQueries({ queryKey: ["sessions"] });
    },
    onError: (err, variables) => {
      setPendingUser((current) => current?.token === variables.token ? { ...current, delivery: "failed" } : current);
      setComposerError(err instanceof Error ? err.message : "发送消息失败");
    },
  });

  const stopMutation = useMutation({
    mutationFn: (id: string) => api.stopSession(id),
    onSuccess: () => {
      if (sessionId) {
        void queryClient.invalidateQueries({ queryKey: ["session-events", sessionId] });
      }
      void queryClient.invalidateQueries({ queryKey: ["sessions"] });
    },
    onError: (err) => {
      setComposerError(err instanceof Error ? err.message : "停止会话失败");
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
      void queryClient.invalidateQueries({ queryKey: ["sessions"] });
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

  const handleApprovalDecision = (
    blockKey: string,
    requestId: string,
    decision: "approved" | "rejected"
  ) => {
    if (!sessionId) return;
    setApprovalError(null);
    setApprovalOverrides((prev) => ({ ...prev, [blockKey]: decision }));
    approveMutation.mutate({
      id: sessionId,
      requestId,
      approved: decision === "approved",
    });
  };

  const handleSelectSlashCommand = (cmd: SlashCommandItem) => {
    if (!session) return;
    setSlashDismissed(false);
    switch (cmd.command) {
      case "/stop":
        setPromptText("");
        if (session.capabilities?.stop && session.status === "running") {
          stopMutation.mutate(session.id);
        }
        break;
      case "/diff":
        setPromptText("");
        if (onToggleDiffDrawer && !diffDrawerOpen) {
          onToggleDiffDrawer();
        } else if (onToggleDiffDrawer) {
          onToggleDiffDrawer();
        }
        break;
      case "/model ":
        setPromptText("/model ");
        setRuntimePanelOpen(true);
        requestAnimationFrame(() => {
          const el = composerRef.current;
          if (el) {
            el.focus();
            el.setSelectionRange(7, 7);
          }
        });
        break;
      case "/effort ":
        setPromptText("/effort ");
        setRuntimePanelOpen(true);
        requestAnimationFrame(() => {
          const el = composerRef.current;
          if (el) {
            el.focus();
            el.setSelectionRange(8, 8);
          }
        });
        break;
      case "/mode confirm":
        setModeOverride("confirm");
        setPromptText("");
        break;
      case "/mode auto":
        setModeOverride("auto");
        setPromptText("");
        break;
      case "/mode plan":
        setModeOverride("plan");
        setPromptText("");
        break;
      case "/queue":
        setPromptText("");
        setQueueFocusSignal((n) => n + 1);
        break;
      case "/clear":
        setPromptText("");
        setComposerError(null);
        break;
      default:
        setPromptText(cmd.command);
        break;
    }
  };

  const handleSelectMentionFile = (relPath: string) => {
    if (!mentionMatch) return;
    const prefix = promptText.slice(0, mentionMatch.start);
    const suffix = promptText.slice(mentionMatch.end);
    const inserted = `@${relPath} `;
    const nextText = `${prefix}${inserted}${suffix}`;
    const nextCursor = prefix.length + inserted.length;
    setPromptText(nextText);
    setCursorPos(nextCursor);
    setMentionDismissedToken(null);
    requestAnimationFrame(() => {
      const el = composerRef.current;
      if (el) {
        el.focus();
        el.setSelectionRange(nextCursor, nextCursor);
      }
    });
  };

  const handleSubmitComposer = () => {
    const trimmed = promptText.trim();
    if ((!trimmed && attachments.length === 0) || !sessionId) return;

    // Handle inline slash arguments if submitted directly (e.g., `/model claude-sonnet-4-5`)
    if (trimmed.startsWith("/model ")) {
      const val = trimmed.slice("/model ".length).trim();
      if (val) {
        setModelOverride(val);
        setPromptText("");
        setComposerError(null);
        return;
      }
    }
    if (trimmed.startsWith("/effort ")) {
      const val = trimmed.slice("/effort ".length).trim();
      if (val) {
        setEffortOverride(val);
        setPromptText("");
        setComposerError(null);
        return;
      }
    }
    if (trimmed.startsWith("/mode ")) {
      const val = trimmed.slice("/mode ".length).trim();
      if (val) {
        setModeOverride(val);
        setPromptText("");
        setComposerError(null);
        return;
      }
    }
    if (trimmed === "/clear") {
      setPromptText("");
      setComposerError(null);
      return;
    }
    if (trimmed === "/stop") {
      setPromptText("");
      if (session?.capabilities?.stop && session.status === "running") {
        stopMutation.mutate(sessionId);
      }
      return;
    }
    if (trimmed === "/diff") {
      setPromptText("");
      onToggleDiffDrawer?.();
      return;
    }
    if (trimmed === "/queue") {
      setPromptText("");
      setQueueFocusSignal((n) => n + 1);
      return;
    }

    if (pendingUser) return;
    const attachmentSuffix =
      attachments.length > 0
        ? `\n\n[Attached Artifacts]\n${attachments
            .map(
              (a) =>
                `- ${a.name} (artifact:${a.id}${
                  a.url ? `, ${window.location.origin}${a.url}` : ""
                })`
            )
            .join("\n")}`
        : "";
    const text = `${trimmed}${attachmentSuffix}`.trim();
    const token = createClientToken();
    setPendingUser({
      text,
      token,
      baseSeq: mergedEvents.reduce((max, event) => Math.max(max, event.seq), 0),
      delivery: "sending",
    });
    sendMutation.mutate({
      id: sessionId,
      text,
      token,
    });
  };

  const handleComposerKeyDown = (
    e: React.KeyboardEvent<HTMLTextAreaElement>
  ): boolean | void => {
    if (slashPopoverOpen && slashMatches.length > 0) {
      if (e.key === "ArrowDown") {
        e.preventDefault();
        setSlashActiveIndex((idx) => (idx + 1) % slashMatches.length);
        return true;
      }
      if (e.key === "ArrowUp") {
        e.preventDefault();
        setSlashActiveIndex(
          (idx) => (idx - 1 + slashMatches.length) % slashMatches.length
        );
        return true;
      }
      if (e.key === "Enter" || e.key === "Tab") {
        if (e.nativeEvent.isComposing) return;
        e.preventDefault();
        const chosen = slashMatches[slashActiveIndex] ?? slashMatches[0];
        if (chosen) handleSelectSlashCommand(chosen);
        return true;
      }
      if (e.key === "Escape") {
        e.preventDefault();
        setSlashDismissed(true);
        return true;
      }
    }

    if (mentionPopoverOpen) {
      if (e.key === "ArrowDown" && mentionFiles.length > 0) {
        e.preventDefault();
        setMentionActiveIndex((idx) => (idx + 1) % mentionFiles.length);
        return true;
      }
      if (e.key === "ArrowUp" && mentionFiles.length > 0) {
        e.preventDefault();
        setMentionActiveIndex(
          (idx) => (idx - 1 + mentionFiles.length) % mentionFiles.length
        );
        return true;
      }
      if ((e.key === "Enter" || e.key === "Tab") && mentionFiles.length > 0) {
        if (e.nativeEvent.isComposing) return;
        e.preventDefault();
        const chosen = mentionFiles[mentionActiveIndex] ?? mentionFiles[0];
        if (chosen) handleSelectMentionFile(chosen);
        return true;
      }
      if (e.key === "Escape") {
        e.preventDefault();
        if (mentionToken) setMentionDismissedToken(mentionToken);
        return true;
      }
    }
  };

  const hasPendingApprovalBlock =
    pendingApprovals.length > 0 ||
    displayBlocks.some(
      (b) => b.kind === "approval" && (approvalOverrides[b.key] ?? b.status) === "pending"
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
  const isNativeTerminal = session.source === "native_agent" && Boolean(session.native_id);

  return (
    <div
      onClick={onFocus}
      className={`flex flex-1 flex-col min-w-0 h-full bg-white dark:bg-zinc-900 ${
        showFocusRing && isFocused ? "ring-2 ring-inset ring-indigo-500/35" : ""
      }`}
    >
      {/* Active Session Header */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-zinc-200 dark:border-zinc-800 px-4 py-2.5 shrink-0 bg-white/95 dark:bg-zinc-900/95">
        <div className="flex items-center gap-2.5 min-w-0">
          {onOpenMobileList && (
            <button
              type="button"
              onClick={onOpenMobileList}
              className="lg:hidden rounded-lg border border-zinc-200 dark:border-zinc-700 p-1.5 text-zinc-500 hover:text-zinc-800 dark:hover:text-zinc-200"
              title="会话列表"
            >
              <UiIcon name="layers" size={15} />
            </button>
          )}
          <div className="min-w-0">
            <div className="flex items-center gap-2 flex-wrap">
              {paneLabel && (
                <span className="rounded bg-zinc-100 dark:bg-zinc-800 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-zinc-500">
                  {paneLabel}
                </span>
              )}
              <h1 className="text-sm font-bold text-zinc-900 dark:text-zinc-100 truncate max-w-md">
                {session.title || formatEngine(session.engine)}
              </h1>
              <StatusIndicator
                status={sessionStatusInfo.indicator}
                label={sessionStatusInfo.label}
              />
              {isNativeTerminal && (
                <Tag label="本地终端 · 可接管" tone="amber" size="sm" icon="terminal" />
              )}
            </div>
            <div className="mt-0.5 flex flex-wrap items-center gap-2 text-[11px] text-zinc-500 dark:text-zinc-400">
              <span className="rounded bg-zinc-100 dark:bg-zinc-800 px-1.5 py-0.5 font-mono text-zinc-700 dark:text-zinc-300">
                {formatEngine(session.engine)}
              </span>
              {session.engine === "agy" && session.account_slot ? (
                <span className="rounded bg-indigo-50 dark:bg-indigo-950/50 px-1.5 py-0.5 font-mono text-[10px] text-indigo-600 dark:text-indigo-300">
                  Slot #{session.account_slot}
                </span>
              ) : null}
              {session.rotation_group && (
                <span className="rounded bg-indigo-50 dark:bg-indigo-950/50 px-1.5 py-0.5 font-mono text-[10px] text-indigo-600 dark:text-indigo-300">
                  Group: {session.rotation_group}
                </span>
              )}
              {(modelOverride || session.model) && (
                <Tag
                  size="sm"
                  tone="sky"
                  label={`Model: ${modelOverride || session.model}`}
                />
              )}
              {(effortOverride || session.effort) && (
                <Tag
                  size="sm"
                  tone="amber"
                  label={`Effort: ${effortOverride || session.effort}`}
                />
              )}
              {(modeOverride || session.mode) && (
                <Tag
                  size="sm"
                  tone="emerald"
                  label={`Mode: ${modeOverride || session.mode}`}
                />
              )}
              <button
                type="button"
                onClick={() => setRuntimePanelOpen((v) => !v)}
                title="调整下一条消息的 Model / Effort / Mode"
                className="inline-flex items-center gap-1 rounded border border-zinc-200 dark:border-zinc-700 px-1.5 py-0.5 text-[10px] font-medium text-zinc-500 dark:text-zinc-400 hover:border-indigo-400 hover:text-indigo-600 dark:hover:text-indigo-300"
              >
                <UiIcon name="sliders" size={10} />
                <span>运行参数</span>
              </button>
              {node && (
                <span className="inline-flex items-center gap-1">
                  <UiIcon name="cpu" size={11} />
                  {node.name}
                </span>
              )}
              {(session.work_dir || session.project) && (
                <span className="font-mono truncate max-w-[220px]" title={session.work_dir || session.project}>
                  {session.work_dir || session.project}
                </span>
              )}
              <span className="inline-flex items-center gap-1">
                <UiIcon name="git-branch" size={11} />
                {session.use_worktree ? "git worktree" : "原目录"}
              </span>
              {activeColdSource && (
                <span className="rounded bg-amber-50 dark:bg-amber-950/40 px-1.5 py-0.5 text-amber-700 dark:text-amber-300">
                  冷源: {activeColdSource}
                </span>
              )}
            </div>
          </div>
        </div>

        <div className="flex items-center gap-1.5 shrink-0">
          {allSessions && allSessions.length > 1 && onSelectPaneSession && (
            <select
              value={session.id}
              onChange={(e) => onSelectPaneSession(e.target.value)}
              aria-label="切换窗格会话"
              className="hidden sm:block max-w-[160px] rounded-lg border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-2 py-1 text-[11px] text-zinc-700 dark:text-zinc-200 focus:border-indigo-500 focus:outline-none"
            >
              {allSessions.map((s) => (
                <option key={s.id} value={s.id}>
                  {s.title || formatEngine(s.engine)}
                </option>
              ))}
            </select>
          )}

          {onToggleDiffDrawer && (
            <button
              type="button"
              onClick={(e) => {
                e.stopPropagation();
                onToggleDiffDrawer();
              }}
              className={`inline-flex items-center gap-1.5 rounded-xl border px-2.5 py-1.5 text-xs font-medium transition-colors ${
                diffDrawerOpen
                  ? "border-indigo-500 bg-indigo-50 dark:bg-indigo-950/50 text-indigo-700 dark:text-indigo-300"
                  : "border-zinc-200 dark:border-zinc-700 text-zinc-600 dark:text-zinc-300 hover:bg-zinc-100 dark:hover:bg-zinc-800"
              }`}
            >
              <UiIcon name="git-branch" size={13} />
              <span>Diff & 评审</span>
            </button>
          )}

          {session.status === "running" && session.capabilities?.stop && (
            <button
              type="button"
              disabled={stopMutation.isPending}
              onClick={() => stopMutation.mutate(session.id)}
              className="inline-flex items-center gap-1.5 rounded-xl border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/40 px-3 py-1.5 text-xs font-medium text-rose-700 dark:text-rose-300 hover:bg-rose-100 dark:hover:bg-rose-950/70 transition-colors disabled:opacity-50"
            >
              <UiIcon name="square" size={12} />
              <span>停止任务</span>
            </button>
          )}
        </div>
      </div>

      {/* Native Local Terminal Takeover Banner */}
      {isNativeTerminal && (
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-amber-200/70 dark:border-amber-800/50 bg-amber-50/70 dark:bg-amber-950/25 px-4 py-2 text-xs text-amber-800 dark:text-amber-300 shrink-0">
          <div className="flex items-center gap-2 min-w-0">
            <UiIcon name="terminal" size={14} className="shrink-0 text-amber-600 dark:text-amber-400" />
            <span className="truncate">
              正在接管本地终端会话 — 在此发送消息将直接续写该原生终端会话（Native ID:{" "}
              <code className="font-mono text-[11px]">{session.native_id}</code>
              {session.work_dir ? ` · ${session.work_dir}` : ""}）
            </span>
          </div>
        </div>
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
          ) : eventsQuery.isError && !eventsQuery.data ? null : displayBlocks.length === 0 ? (
            <EmptyState
              icon="sparkles"
              title="对话已就绪"
              description="在下方输入指令，消息将通过签名命令通道派发至目标节点。"
            />
          ) : (
            displayBlocks.map((block, idx) => {
              const isLast = idx === displayBlocks.length - 1;
              const isRunning = session.status === "running";

              if (block.kind === "user") {
                return (
                  <div key={block.key} className="flex justify-end">
                    <div className={`max-w-[82%] rounded-2xl rounded-tr-sm px-4 py-2.5 text-sm shadow-sm whitespace-pre-wrap break-words ${block.delivery === "failed" ? "border border-rose-300 bg-rose-50 text-rose-900 dark:border-rose-900 dark:bg-rose-950/40 dark:text-rose-100" : "bg-[var(--fleet-accent)] text-white"}`}>
                      {block.text}
                      {block.delivery && (
                        <div className="mt-1.5 flex items-center justify-between gap-4 text-[10px] opacity-80" aria-live="polite">
                          <span>{block.delivery === "sending" ? "正在发送到节点…" : block.delivery === "queued" ? "已接收 · 等待节点反馈" : "发送失败 · 原消息已保留"}</span>
                          {block.retryToken && (
                            <button type="button" onClick={() => sendMutation.mutate({ id: sessionId!, text: block.text, token: block.retryToken! })} className="underline underline-offset-2">
                              使用相同请求重试
                            </button>
                          )}
                        </div>
                      )}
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
                const effectiveStatus = approvalOverrides[block.key] ?? block.status;
                return (
                  <ToolApprovalCard
                    key={block.key}
                    toolName={block.toolName}
                    description={block.description}
                    args={block.args}
                    risk={block.risk}
                    status={effectiveStatus}
                    onApprove={() =>
                      handleApprovalDecision(block.key, block.requestId, "approved")
                    }
                    onReject={() =>
                      handleApprovalDecision(block.key, block.requestId, "rejected")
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

          {session.status === "waiting_approval" && !hasPendingApprovalBlock && (
            <ToolApprovalCard
              toolName="待人工审批的操作"
              description="当前会话处于 waiting_approval 状态，请确认是否批准继续执行。"
              risk="high"
              status={approvalOverrides["__session_pending__"] ?? "pending"}
              onApprove={() =>
                handleApprovalDecision("__session_pending__", "latest", "approved")
              }
              onReject={() =>
                handleApprovalDecision("__session_pending__", "latest", "rejected")
              }
            />
          )}

          <AutoScrollAnchor isStreaming={session.status === "running"} />
        </div>
      </div>

      {/* Composer & Prompt Queue Bar */}
      <div className="border-t border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 px-4 py-3 shrink-0">
        {/* Real-Time Pending Tool Approvals */}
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
          <div className="mx-auto mb-2 max-w-4xl grid grid-cols-1 sm:grid-cols-3 gap-2 rounded-xl border border-zinc-200 dark:border-zinc-800 bg-zinc-50/80 dark:bg-zinc-950/60 p-2.5 text-xs">
            <div>
              <label className="block text-[10.5px] font-medium text-zinc-500 dark:text-zinc-400 mb-1">
                Model 覆盖
              </label>
              <input
                type="text"
                value={modelOverride}
                onChange={(e) => setModelOverride(e.target.value)}
                placeholder="默认模型"
                className="w-full rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1 font-mono text-[11px] text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
              />
            </div>
            <div>
              <label className="block text-[10.5px] font-medium text-zinc-500 dark:text-zinc-400 mb-1">
                Effort 覆盖
              </label>
              <select
                value={effortOverride}
                onChange={(e) => setEffortOverride(e.target.value)}
                className="w-full rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1 text-[11px] text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
              >
                <option value="">默认</option>
                <option value="low">low</option>
                <option value="medium">medium</option>
                <option value="high">high</option>
              </select>
            </div>
            <div>
              <label className="block text-[10.5px] font-medium text-zinc-500 dark:text-zinc-400 mb-1">
                Mode 覆盖
              </label>
              <select
                value={modeOverride}
                onChange={(e) => setModeOverride(e.target.value)}
                className="w-full rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1 text-[11px] text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
              >
                <option value="">默认</option>
                <option value="code">code</option>
                <option value="plan">plan</option>
                <option value="ask">ask</option>
                <option value="auto">auto</option>
              </select>
            </div>
          </div>
        )}

        <ChatPromptInput
          inputRef={composerRef}
          value={promptText}
          onChange={(nextVal) => {
            setPromptText(nextVal);
            setSlashDismissed(false);
          }}
          onSelectionChange={(pos) => setCursorPos(pos)}
          onKeyDown={handleComposerKeyDown}
          onSubmit={handleSubmitComposer}
          onStop={() => {
            if (sessionId) stopMutation.mutate(sessionId);
          }}
          isGenerating={session.status === "running"}
          disabled={
            session.capabilities?.read_only ||
            sendMutation.isPending ||
            Boolean(pendingUser) ||
            uploadingAttachment
          }
          allowAttachments={!session.capabilities?.read_only}
          attachments={attachments}
          onAddAttachment={(file) => void handleAddAttachment(file)}
          onRemoveAttachment={handleRemoveAttachment}
          topOverlay={
            slashPopoverOpen ? (
              <div
                role="listbox"
                aria-label="斜杠命令菜单"
                className="rounded-xl border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 shadow-xl overflow-hidden"
              >
                <div className="flex items-center justify-between border-b border-zinc-100 dark:border-zinc-800 px-3 py-1.5 text-[10.5px] font-medium text-zinc-400">
                  <span>斜杠命令 (↑↓ 选择，Enter / Tab 确认，Esc 关闭)</span>
                  <span>{slashMatches.length}</span>
                </div>
                <div className="max-h-56 overflow-y-auto p-1">
                  {slashMatches.map((cmd, idx) => {
                    const active = idx === slashActiveIndex;
                    return (
                      <button
                        key={cmd.command}
                        type="button"
                        onMouseEnter={() => setSlashActiveIndex(idx)}
                        onClick={() => handleSelectSlashCommand(cmd)}
                        className={`w-full flex items-center justify-between gap-3 rounded-lg px-2.5 py-1.5 text-left text-xs transition-colors ${
                          active
                            ? "bg-indigo-50 dark:bg-indigo-950/60 text-indigo-700 dark:text-indigo-200"
                            : "text-zinc-700 dark:text-zinc-300 hover:bg-zinc-50 dark:hover:bg-zinc-800/60"
                        }`}
                      >
                        <span className="flex items-center gap-2 min-w-0">
                          <UiIcon
                            name={cmd.icon}
                            size={13}
                            className={active ? "text-indigo-500" : "text-zinc-400"}
                          />
                          <span className="font-mono font-semibold shrink-0">
                            {cmd.label}
                          </span>
                        </span>
                        <span className="text-[11px] text-zinc-400 truncate">
                          {cmd.description}
                        </span>
                      </button>
                    );
                  })}
                </div>
              </div>
            ) : mentionPopoverOpen ? (
              <div
                role="listbox"
                aria-label="工作区文件提及补全"
                className="rounded-xl border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 shadow-xl overflow-hidden"
              >
                <div className="flex items-center justify-between border-b border-zinc-100 dark:border-zinc-800 px-3 py-1.5 text-[10.5px] font-medium text-zinc-400">
                  <span className="truncate">
                    引用工作区文件 {mentionMatch?.query ? `@${mentionMatch.query}` : "@"}
                  </span>
                  {fileSearchQuery.isFetching ? (
                    <UiIcon name="loader" size={12} className="animate-spin text-indigo-500" />
                  ) : (
                    <span>{mentionFiles.length} 项</span>
                  )}
                </div>
                {fileSearchQuery.isError ? (
                  <div className="px-3 py-2 text-[11px] text-rose-500">
                    搜索文件失败：
                    {fileSearchQuery.error instanceof Error
                      ? fileSearchQuery.error.message
                      : "节点离线或超时"}
                  </div>
                ) : mentionFiles.length === 0 ? (
                  <div className="px-3 py-2.5 text-[11px] text-zinc-400">
                    {fileSearchQuery.isFetching ? "正在搜索文件..." : "未找到匹配的文件"}
                  </div>
                ) : (
                  <div className="max-h-56 overflow-y-auto p-1">
                    {mentionFiles.map((filePath, idx) => {
                      const active = idx === mentionActiveIndex;
                      return (
                        <button
                          key={filePath}
                          type="button"
                          onMouseEnter={() => setMentionActiveIndex(idx)}
                          onClick={() => handleSelectMentionFile(filePath)}
                          className={`w-full flex items-center gap-2 rounded-lg px-2.5 py-1.5 text-left font-mono text-[11.5px] transition-colors ${
                            active
                              ? "bg-indigo-50 dark:bg-indigo-950/60 text-indigo-700 dark:text-indigo-200"
                              : "text-zinc-700 dark:text-zinc-300 hover:bg-zinc-50 dark:hover:bg-zinc-800/60"
                          }`}
                        >
                          <UiIcon
                            name="code"
                            size={12}
                            className={active ? "text-indigo-500 shrink-0" : "text-zinc-400 shrink-0"}
                          />
                          <span className="truncate">{filePath}</span>
                        </button>
                      );
                    })}
                  </div>
                )}
              </div>
            ) : null
          }
          placeholder={
            uploadingAttachment
              ? "正在上传附件产物..."
              : session.capabilities?.read_only
                ? "当前会话为只读模式"
                : session.status === "running"
                  ? "任务运行中，输入指令将自动加入 Prompt Queue..."
                  : "输入指令（支持 / 命令、@ 引用文件，Enter 发送）"
          }
        />
      </div>
    </div>
  );
};

export default SessionPane;
