import React, { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useSessionHistory } from "../../hooks/useSessionHistory";
import { pendingMessageKey, readPendingMessage, advanceReceipt, receiptLabel, terminalReceiptStates, type PendingSessionMessage } from "./sessionMessage";
import { api } from "../../api/client";
import { subscribeCommandUpdates } from "../../api/sse";
import type {
  NodeRecord,
  PendingApproval,
  QuestionRequest,
  SessionSummary,
  TranscriptEvent,
} from "../../api/types";
import { createClientToken, formatEngine } from "../../utils/format";
import { AgentTaskChecklist, type AgentTaskItem } from "../ui/AgentTaskChecklist";
import { AutoScrollAnchor } from "../ui/AutoScrollAnchor";
import { ChatPromptInput, type Attachment } from "../ui/ChatPromptInput";
import { ClarifyQuestionCard } from "../ui/ClarifyQuestionCard";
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

function extractPlanPayload(payload: unknown): { title?: string; items: AgentTaskItem[] } {
  const obj = asRecord(payload);
  let rawList: unknown[] = [];
  for (const key of ["entries", "items", "plan", "tasks", "steps", "todos"]) {
    if (Array.isArray(obj[key]) && (obj[key] as unknown[]).length > 0) {
      rawList = obj[key] as unknown[];
      break;
    }
  }
  const hasList = rawList.length > 0;
  if (!hasList) {
    const singleLabel =
      (typeof obj.label === "string" && obj.label) ||
      (typeof obj.title === "string" && obj.title) ||
      (typeof obj.content === "string" && obj.content) ||
      (typeof obj.text === "string" && obj.text) ||
      (typeof obj.step === "string" && obj.step) ||
      (typeof obj.description === "string" && obj.description);
    if (singleLabel) rawList = [obj];
  }
  const items: AgentTaskItem[] = [];
  rawList.forEach((raw, idx) => {
    const m = asRecord(raw);
    const label =
      (typeof m.label === "string" && m.label) ||
      (typeof m.title === "string" && m.title) ||
      (typeof m.content === "string" && m.content) ||
      (typeof m.text === "string" && m.text) ||
      (typeof m.step === "string" && m.step) ||
      (typeof m.description === "string" && m.description) ||
      "";
    if (!label) return;
    const id =
      (typeof m.id === "string" && m.id) ||
      (typeof m.step_id === "string" && m.step_id) ||
      `plan-${idx + 1}`;
    const status =
      (typeof m.status === "string" && m.status) ||
      (typeof m.state === "string" && m.state) ||
      "pending";
    items.push({ id, label, status });
  });
  const title =
    hasList && typeof obj.title === "string" && obj.title
      ? obj.title
      : typeof obj.header === "string" && obj.header
        ? obj.header
        : undefined;
  return { title, items };
}

type DisplayBlock =
  | { kind: "user"; key: string; text: string; emittedAt: string; delivery?: "sending" | "queued" | "failed" }
  | { kind: "steer"; key: string; text: string; mode?: string; emittedAt: string }
  | { kind: "assistant"; key: string; text: string; isDeltaStream: boolean; emittedAt: string }
  | { kind: "thinking"; key: string; text: string; durationSeconds?: number }
  | { kind: "plan"; key: string; title?: string; items: AgentTaskItem[] }
  | { kind: "subagent"; key: string; name: string; role?: string; status: string; summary?: string }
  | { kind: "usage"; key: string; tokensIn?: number; tokensOut?: number; costUsd?: number }
  | {
      kind: "tool";
      key: string;
      name: string;
      status: "running" | "success" | "error";
      args?: Record<string, unknown> | string;
      output?: unknown;
      error?: string;
      truncated?: boolean;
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
    const key = ev.cursor || `uncursored-${blocks.length}-${ev.event_id}`;

    if (ev.kind === "user_message") {
      blocks.push({
        kind: "user",
        key,
        text: extractText(ev.payload),
        emittedAt: ev.emitted_at,
      });
      continue;
    }

    if (ev.kind === "user_steer") {
      blocks.push({
        kind: "steer",
        key,
        text: extractText(ev.payload),
        mode: typeof obj.mode === "string" ? obj.mode : undefined,
        emittedAt: ev.emitted_at,
      });
      continue;
    }

    if (ev.kind === "plan_update") {
      const parsedPlan = extractPlanPayload(ev.payload);
      if (parsedPlan.items.length > 0) {
        blocks.push({
          kind: "plan",
          key,
          title: parsedPlan.title,
          items: parsedPlan.items,
        });
        continue;
      }
    }

    if (ev.kind === "subagent_event") {
      const name =
        (typeof obj.title === "string" && obj.title) ||
        (typeof obj.name === "string" && obj.name) ||
        (typeof obj.agent === "string" && obj.agent) ||
        (typeof obj.subagent === "string" && obj.subagent) ||
        (typeof obj.agent_id === "string" && obj.agent_id) ||
        (typeof obj.task_id === "string" && obj.task_id) ||
        (typeof obj.id === "string" && obj.id) ||
        "Subagent";
      const role =
        (typeof obj.role === "string" && obj.role) ||
        (typeof obj.subagent_type === "string" && obj.subagent_type) ||
        (typeof obj.agent_type === "string" && obj.agent_type) ||
        undefined;
      let status =
        (typeof obj.status === "string" && obj.status) ||
        (typeof obj.state === "string" && obj.state) ||
        "";
      if (!status) {
        const evName = typeof obj.event === "string" ? obj.event.toLowerCase() : "";
        status = evName === "subagent_result" ? "completed" : "running";
      }
      const summary =
        (typeof obj.summary === "string" && obj.summary) ||
        (typeof obj.result === "string" && obj.result) ||
        (typeof obj.text === "string" && obj.text) ||
        (typeof obj.message === "string" && obj.message) ||
        undefined;
      blocks.push({
        kind: "subagent",
        key,
        name,
        role,
        status,
        summary,
      });
      continue;
    }

    if (ev.kind === "usage") {
      const tokensIn =
        typeof obj.tokens_in === "number"
          ? obj.tokens_in
          : typeof obj.input_tokens === "number"
            ? obj.input_tokens
            : undefined;
      const tokensOut =
        typeof obj.tokens_out === "number"
          ? obj.tokens_out
          : typeof obj.output_tokens === "number"
            ? obj.output_tokens
            : undefined;
      const costUsd = typeof obj.cost_usd === "number" ? obj.cost_usd : undefined;
      if (tokensIn !== undefined || tokensOut !== undefined || costUsd !== undefined) {
        blocks.push({
          kind: "usage",
          key,
          tokensIn,
          tokensOut,
          costUsd,
        });
        continue;
      }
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

    if (ev.kind === "thinking" || ev.kind === "reasoning" || ev.kind === "reasoning_delta") {
      const text = extractText(ev.payload);
      const durationSeconds =
        typeof obj.duration_seconds === "number" ? obj.duration_seconds : undefined;
      const prev = blocks[blocks.length - 1];
      if (ev.kind === "reasoning_delta" && prev && prev.kind === "thinking") {
        prev.text += text;
        if (durationSeconds !== undefined) {
          prev.durationSeconds = durationSeconds;
        }
      } else {
        blocks.push({
          kind: "thinking",
          key,
          text,
          durationSeconds,
        });
      }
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

    if (ev.kind === "tool_call" || ev.kind === "tool_update") {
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
        rawStatus === "success" || rawStatus === "completed" ? "success" : rawStatus === "error" || rawStatus === "failed" ? "error" : "running";
      const existingIndex = callId ? toolIndexByCallId.get(callId) : undefined;
      if (existingIndex !== undefined) {
        const current = blocks[existingIndex];
        if (current.kind === "tool") {
          current.status = status;
          if (name !== "tool") current.name = name;
          current.args = (obj.args ?? obj.arguments ?? obj.input ?? current.args) as Record<string, unknown> | string | undefined;
          current.output = obj.output ?? obj.result ?? current.output;
          if (obj.truncated === true) current.truncated = true;
          if (typeof obj.error === "string") current.error = obj.error;
          continue;
        }
      }
      const idx = blocks.length;
      if (callId) {
        toolIndexByCallId.set(callId, idx);
      }
      blocks.push({
        kind: "tool",
        key,
        name,
        status,
        truncated: obj.truncated === true,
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
      const isError = Boolean(errText) || obj.is_error === true || (obj.status === "error" || obj.status === "failed");
      const output = obj.output ?? obj.result ?? (errText ? undefined : extractText(ev.payload));

      if (callId && toolIndexByCallId.has(callId)) {
        const target = blocks[toolIndexByCallId.get(callId)!];
        if (target && target.kind === "tool") {
          target.status = isError ? "error" : "success";
          target.output = output;
          if (obj.truncated === true) target.truncated = true;
          if (errText) target.error = errText;
          continue;
        }
      }

      if (callId) toolIndexByCallId.set(callId, blocks.length);
      blocks.push({
        kind: "tool",
        key,
        truncated: obj.truncated === true,
        args: obj.arguments as Record<string, unknown> | string | undefined,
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
    case "waiting_input":
      return { indicator: "connecting", label: "等待回复" };
    case "error":
      return { indicator: "error", label: "异常" };
    case "archived":
      return { indicator: "offline", label: "已归档" };
    case "stopped":
      return { indicator: "offline", label: "已停止" };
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
    label: "/effort <low|medium|high|xhigh>",
    description: "设置推理深度 Effort 覆盖",
    icon: "sliders",
  },
  {
    command: "/mode full-access",
    label: "/mode full-access",
    description: "切换运行模式为 full-access（完全权限）",
    icon: "zap",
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

const BASE_EFFORT_OPTIONS = ["low", "medium", "high", "xhigh"] as const;
const BASE_MODE_OPTIONS = [
  "full-access",
  "auto",
  "confirm",
  "code",
  "plan",
  "ask",
] as const;

function draftStorageKey(operatorId: string, sessionId: string): string {
  return `agf:draft:v1:${operatorId}:${sessionId}`;
}

function readSessionDraft(key: string): string {
  try {
    return sessionStorage.getItem(key) ?? "";
  } catch {
    return "";
  }
}

function writeSessionDraft(key: string, value: string): void {
  try {
    if (value.length > 0) {
      sessionStorage.setItem(key, value);
    } else {
      sessionStorage.removeItem(key);
    }
  } catch {
    // Best-effort draft storage; ignore quota or restricted storage errors.
  }
}

function removeSessionDraft(key: string): void {
  try {
    sessionStorage.removeItem(key);
  } catch {
    // Ignore storage removal errors.
  }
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
  const runtimeFieldBaseId = useId();
  const sessionId = session?.id ?? null;
  const composerRef = useRef<HTMLTextAreaElement | null>(null);
  const draftKey = sessionId ? draftStorageKey(operatorId, sessionId) : null;

  const [promptText, setPromptText] = useState(() =>
    draftKey ? readSessionDraft(draftKey) : ""
  );
  const [cursorPos, setCursorPos] = useState(() =>
    draftKey ? readSessionDraft(draftKey).length : 0
  );
  const [attachments, setAttachments] = useState<Attachment[]>([]);
  const [uploadingAttachment, setUploadingAttachment] = useState(false);
  const [modelOverride, setModelOverride] = useState("");
  const [effortOverride, setEffortOverride] = useState("");
  const [modeOverride, setModeOverride] = useState("");
  const [runtimePanelOpen, setRuntimePanelOpen] = useState(false);
  const [runtimeFeedback, setRuntimeFeedback] = useState<{
    text: string;
    isError?: boolean;
  } | null>(null);
  const [copiedNativeId, setCopiedNativeId] = useState(false);
  const [terminalOpen, setTerminalOpen] = useState(false);
  const [composerError, setComposerError] = useState<string | null>(null);
  const runtimeFeedbackTimerRef = useRef<number | null>(null);
  const copyTimerRef = useRef<number | null>(null);
  const prevDraftKeyRef = useRef<string | null>(draftKey);
  const updateDraftText = useCallback(
    (nextText: string) => {
      setPromptText(nextText);
      if (draftKey) {
        writeSessionDraft(draftKey, nextText);
      }
    },
    [draftKey]
  );
  useEffect(() => {
    if (prevDraftKeyRef.current === draftKey) return;
    prevDraftKeyRef.current = draftKey;
    const restored = draftKey ? readSessionDraft(draftKey) : "";
    setPromptText(restored);
    setCursorPos(restored.length);
    setSlashDismissed(false);
    setMentionDismissedToken(null);
    setComposerError(null);
  }, [draftKey]);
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
  const currentPending = useCallback(() => queryClient.getQueryData<PendingSessionMessage | null>(["pending-session-message", storageKey]) ?? null, [queryClient, storageKey]);
  const savePending = useCallback((value: PendingSessionMessage | null, requireStorage = false, expectedToken?: string) => {
    const current = queryClient.getQueryData<PendingSessionMessage | null>(["pending-session-message", storageKey]);
    // Late responses and effects must never replace a newer recovery record.
    if (expectedToken && current?.token !== expectedToken) return false;
    if (value && current && current.token !== value.token && (!current.confirmed || current.delivery === "sending")) return false;
    try {
      if (value) sessionStorage.setItem(storageKey, JSON.stringify(value));
      else sessionStorage.removeItem(storageKey);
    } catch {
      setComposerError("浏览器无法保存请求恢复信息；请保留当前页面并开启站点存储。");
      if (requireStorage) return false;
    }
    queryClient.setQueryData(["pending-session-message", storageKey], value);
    return true;
  }, [queryClient, storageKey]);
  const receiptCommandId = pendingUser?.receipt?.command_id;
  const receiptTerminal = Boolean(pendingUser?.receipt && terminalReceiptStates.has(pendingUser.receipt.receipt_state || pendingUser.receipt.status));
  const commandQuery = useQuery({
    queryKey: ["session-message-command", sessionId, receiptCommandId],
    queryFn: () => api.getCommand(receiptCommandId!),
    enabled: Boolean(receiptCommandId && !receiptTerminal),
    refetchInterval: receiptTerminal ? false : 5000,
    retry: false,
  });
  const applyCommandStatus = useCallback((commandId: string, status: string) => {
    const current = currentPending();
    if (!current?.receipt || current.receipt.command_id !== commandId) return;
    if (!["queued", "dispatched", "running", "dispatch_unknown", ...terminalReceiptStates].includes(status)) return;
    const receipt = advanceReceipt(current.receipt, { ...current.receipt, receipt_state: status });
    if (receipt.receipt_state === (current.receipt.receipt_state || current.receipt.status)) return;
    savePending({ ...current, receipt }, false, current.token);
  }, [currentPending, savePending]);
  useEffect(() => {
    if (commandQuery.data) applyCommandStatus(commandQuery.data.id, commandQuery.data.status);
  }, [commandQuery.data, applyCommandStatus]);
  useEffect(() => subscribeCommandUpdates(event => applyCommandStatus(event.command_id, event.status)), [applyCommandStatus]);
  const [approvalError, setApprovalError] = useState<string | null>(null);
  const [pendingApprovalReqId, setPendingApprovalReqId] = useState<string | null>(null);
  const [approvalOverrides, setApprovalOverrides] = useState<Record<string, ToolApprovalStatus>>({});
  const [questionIndex, setQuestionIndex] = useState(0);
  const [questionError, setQuestionError] = useState<string | null>(null);
  const [steerFeedback, setSteerFeedback] = useState<{
    text: string;
    tone: "emerald" | "amber" | "indigo" | "rose";
  } | null>(null);
  const [pendingSteerCmdId, setPendingSteerCmdId] = useState<string | null>(null);
  const [queueFocusSignal, setQueueFocusSignal] = useState(0);
  const [slashDismissed, setSlashDismissed] = useState(false);
  const [slashActiveIndex, setSlashActiveIndex] = useState(0);
  const [mentionDismissedToken, setMentionDismissedToken] = useState<string | null>(null);
  const [debouncedMentionQuery, setDebouncedMentionQuery] = useState("");
  const [mentionActiveIndex, setMentionActiveIndex] = useState(0);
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
  const hasWorkDir = session?.file_search_available === true;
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

  const mergedEvents = eventsQuery.data?.events ?? [];
  // event_id correlates the receipt; only cursor determines event identity.
  const pendingInHistory = Boolean(pendingUser?.receipt?.operation_id && mergedEvents.some(
    event => event.event_id === `session-op:${pendingUser.receipt!.operation_id}`
  ));
  // Keep the receipt visible after transcript confirmation, while allowing the
  // next message. Only a deliberate new send replaces this recoverable record.
  useEffect(() => {
    const current = currentPending();
    if (current && current.token === pendingUser?.token && pendingInHistory && !current.confirmed) savePending({ ...current, confirmed: true }, false, current.token);
  }, [pendingUser, pendingInHistory, currentPending, savePending]);
  const pendingBlocksSend = Boolean(pendingUser && (pendingUser.delivery === "sending" || (!pendingUser.confirmed && !pendingInHistory)));

  const displayBlocks = useMemo(() => {
    const blocks = buildDisplayBlocks(mergedEvents);
    if (pendingUser && !pendingUser.confirmed && !pendingInHistory) blocks.push({
      kind: "user", key: `pending:${pendingUser.token}`, text: pendingUser.text,
      emittedAt: pendingUser.createdAt, delivery: pendingUser.delivery,
    });
    return blocks;
  }, [mergedEvents, pendingUser, pendingInHistory]);
  const canLoadOlder = Boolean(eventsQuery.data?.has_more && eventsQuery.data.before_cursor);
  const activeColdSource = eventsQuery.data?.cold_source;
  const loadingOlder = history.loadingOlder;
  const handleLoadOlder = history.loadOlder;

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
    mutationFn: ({ id, message }: { id: string; message: PendingSessionMessage }) =>
      api.sendSessionMessage(id, message.text, message.token, message.options),
    onSuccess: (receipt, { id, message }) => {
      const current = currentPending();
      if (current?.token === message.token) savePending({ ...current, receipt: advanceReceipt(current.receipt, receipt), delivery: "queued" }, false, message.token);
      void queryClient.invalidateQueries({ queryKey: ["session-events", id] });
      void queryClient.invalidateQueries({ queryKey: ["session-queue", id] });
      void queryClient.invalidateQueries({ queryKey: ["session-directory"] });
    },
    onError: (err, { message }) => {
      const current = currentPending();
      if (current?.token === message.token) savePending({ ...current, delivery: "failed" }, false, message.token);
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
    }) =>
      api.answerSessionQuestion(id, {
        request_id: requestId,
        client_token: createClientToken(),
        answer,
        selected_option_ids: selectedOptionIds,
        dismissed,
      }),
    onSuccess: () => {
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
    mutationFn: ({ id, text }: { id: string; text: string }) =>
      api.steerSession(id, {
        text,
        client_token: createClientToken(),
        mode: "auto",
      }),
    onSuccess: (res, vars) => {
      removeSessionDraft(draftStorageKey(operatorId, vars.id));
      if (vars.id === sessionId) {
        setPromptText("");
        setComposerError(null);
      }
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
      if (sessionId) {
        void queryClient.invalidateQueries({ queryKey: ["session-events", sessionId] });
        void queryClient.invalidateQueries({ queryKey: ["session-queue", sessionId] });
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
        updateDraftText("");
        if (session.capabilities?.stop && session.status === "running") {
          stopMutation.mutate(session.id);
        }
        break;
      case "/diff":
        updateDraftText("");
        if (onToggleDiffDrawer && !diffDrawerOpen) {
          onToggleDiffDrawer();
        } else if (onToggleDiffDrawer) {
          onToggleDiffDrawer();
        }
        break;
      case "/model ":
        updateDraftText("/model ");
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
        updateDraftText("/effort ");
        setRuntimePanelOpen(true);
        requestAnimationFrame(() => {
          const el = composerRef.current;
          if (el) {
            el.focus();
            el.setSelectionRange(8, 8);
          }
        });
        break;
      case "/mode full-access":
        setModeOverride("full-access");
        updateDraftText("");
        break;
      case "/mode confirm":
        setModeOverride("confirm");
        updateDraftText("");
        break;
      case "/mode auto":
        setModeOverride("auto");
        updateDraftText("");
        break;
      case "/mode plan":
        setModeOverride("plan");
        updateDraftText("");
        break;
      case "/queue":
        updateDraftText("");
        setQueueFocusSignal((n) => n + 1);
        break;
      case "/clear":
        updateDraftText("");
        setComposerError(null);
        break;
      default:
        updateDraftText(cmd.command);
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
    updateDraftText(nextText);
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
        updateDraftText("");
        setComposerError(null);
        return;
      }
    }
    if (trimmed.startsWith("/effort ")) {
      const val = trimmed.slice("/effort ".length).trim();
      if (val) {
        setEffortOverride(val);
        updateDraftText("");
        setComposerError(null);
        return;
      }
    }
    if (trimmed.startsWith("/mode ")) {
      const val = trimmed.slice("/mode ".length).trim();
      if (val) {
        setModeOverride(val);
        updateDraftText("");
        setComposerError(null);
        return;
      }
    }
    if (trimmed === "/clear") {
      updateDraftText("");
      setComposerError(null);
      return;
    }
    if (trimmed === "/stop") {
      updateDraftText("");
      if (session?.capabilities?.stop && session.status === "running") {
        stopMutation.mutate(sessionId);
      }
      return;
    }
    if (trimmed === "/diff") {
      updateDraftText("");
      onToggleDiffDrawer?.();
      return;
    }
    if (trimmed === "/queue") {
      updateDraftText("");
      setQueueFocusSignal((n) => n + 1);
      return;
    }

    if (pendingBlocksSend || sendMutation.isPending) return;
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
    const message: PendingSessionMessage = {
      text, token, createdAt: new Date().toISOString(), attachments,
      options: {
        model: modelOverride.trim() || session?.model || undefined,
        effort: effortOverride.trim() || session?.effort || undefined,
        mode: modeOverride.trim() || session?.mode || undefined,
        account_slot:
          session?.account_slot_explicit ||
          (typeof session?.account_slot === "number" && session.account_slot > 0)
            ? (session.account_slot ?? 0)
            : undefined,
        rotation_group: session?.rotation_group || undefined,
      },
      delivery: "sending",
    };
    if (savePending(message, true)) {
      // Ownership moves to the durable recovery record before dispatch. Retry
      // and receipt refresh never touch a later draft or its attachments.
      updateDraftText("");
      setAttachments([]);
      setComposerError(null);
      sendMutation.mutate({ id: sessionId, message });
    }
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
  const hasTerminalWorkspace = Boolean(
    session.node_id && session.file_search_available
  );
  const terminalBrokerDisabled =
    node?.telemetry?.terminal_broker_enabled === false;
  const terminalDisabled = !hasTerminalWorkspace || terminalBrokerDisabled;
  const trimmedModelOverride = modelOverride.trim();
  const trimmedEffortOverride = effortOverride.trim();
  const trimmedModeOverride = modeOverride.trim();
  const hasRuntimeOverrideChanges =
    modelOverride !== (session.model ?? "") ||
    effortOverride !== (session.effort ?? "") ||
    modeOverride !== (session.mode ?? "");
  const effortOptions: string[] = [...BASE_EFFORT_OPTIONS];
  if (trimmedEffortOverride && !effortOptions.includes(trimmedEffortOverride)) {
    effortOptions.push(trimmedEffortOverride);
  }
  const modeOptions: string[] = [...BASE_MODE_OPTIONS];
  if (session.mode?.trim() && !modeOptions.includes(session.mode.trim())) {
    modeOptions.push(session.mode.trim());
  }
  if (trimmedModeOverride && !modeOptions.includes(trimmedModeOverride)) {
    modeOptions.push(trimmedModeOverride);
  }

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
              {session.native_id && (
                <button
                  type="button"
                  onClick={(e) => {
                    e.stopPropagation();
                    void handleCopyNativeId();
                  }}
                  aria-label={copiedNativeId ? "已复制原生会话 ID" : "复制原生会话 ID"}
                  title={
                    copiedNativeId
                      ? `已复制: ${session.native_id}`
                      : `复制原生会话 ID (${session.native_id})`
                  }
                  className={`inline-flex items-center gap-1 rounded-full border px-1.5 py-0.5 text-[10px] font-mono transition-colors ${
                    copiedNativeId
                      ? "border-emerald-300 dark:border-emerald-700 bg-emerald-50 dark:bg-emerald-950/40 text-emerald-700 dark:text-emerald-300"
                      : "border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-800/70 text-zinc-500 dark:text-zinc-400 hover:border-indigo-400 hover:text-indigo-600 dark:hover:text-indigo-300"
                  }`}
                >
                  <UiIcon name={copiedNativeId ? "check" : "copy"} size={10} />
                  <span>{copiedNativeId ? "已复制" : "ID"}</span>
                </button>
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
                aria-expanded={runtimePanelOpen}
                title={
                  hasRuntimeOverrideChanges
                    ? "已修改未保存的运行参数（点击展开配置）"
                    : "调整下一条消息的 Model / Effort / Mode"
                }
                className={`inline-flex items-center gap-1 rounded border px-1.5 py-0.5 text-[10px] font-medium transition-colors ${
                  runtimePanelOpen || hasRuntimeOverrideChanges
                    ? "border-indigo-400 bg-indigo-50/70 dark:bg-indigo-950/40 text-indigo-700 dark:text-indigo-300"
                    : "border-zinc-200 dark:border-zinc-700 text-zinc-500 dark:text-zinc-400 hover:border-indigo-400 hover:text-indigo-600 dark:hover:text-indigo-300"
                }`}
              >
                <UiIcon name="sliders" size={10} />
                <span>运行参数</span>
                {hasRuntimeOverrideChanges && (
                  <span
                    data-testid="runtime-override-dot"
                    aria-label="存在未保存的运行参数覆盖"
                    className="h-1.5 w-1.5 rounded-full bg-indigo-500"
                  />
                )}
              </button>
              {node && (
                <span className="inline-flex items-center gap-1">
                  <UiIcon name="cpu" size={11} />
                  {node.name}
                </span>
              )}
              {session.project && (
                <span className="font-mono truncate max-w-[220px]" title={session.project}>
                  {session.project}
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

          <button
            type="button"
            disabled={terminalDisabled}
            onClick={(e) => {
              e.stopPropagation();
              if (terminalDisabled) return;
              setTerminalOpen((v) => !v);
            }}
            title={
              !hasTerminalWorkspace
                ? "未绑定节点工作区目录，无法打开终端"
                : terminalBrokerDisabled
                  ? "目标节点未启用交互终端 Broker"
                  : terminalOpen
                    ? "收起交互终端"
                    : "打开交互终端"
            }
            aria-pressed={terminalOpen}
            className={`inline-flex items-center gap-1.5 rounded-xl border px-2.5 py-1.5 text-xs font-medium transition-colors disabled:opacity-45 disabled:cursor-not-allowed ${
              terminalOpen
                ? "border-indigo-500 bg-indigo-50 dark:bg-indigo-950/50 text-indigo-700 dark:text-indigo-300"
                : "border-zinc-200 dark:border-zinc-700 text-zinc-600 dark:text-zinc-300 hover:bg-zinc-100 dark:hover:bg-zinc-800"
            }`}
          >
            <UiIcon name="terminal" size={13} />
            <span>终端</span>
          </button>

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
              {session.project ? ` · ${session.project}` : ""}）
            </span>
          </div>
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

          {(eventsQuery.data?.history_gap || eventsQuery.data?.recovery_notice || history.historyError) && <div role="status" className="rounded-xl border border-amber-200 bg-amber-50/50 p-3 text-xs text-amber-800 dark:bg-amber-950/30 dark:text-amber-200">
            {history.historyError || eventsQuery.data?.recovery_notice || "历史来源不完整或暂时不可用，当前内容不代表完整会话。"}
            {eventsQuery.data?.cold_source === "unavailable" && <button type="button" disabled={eventsQuery.isFetching} onClick={() => void eventsQuery.refetch()} className="ml-3 underline disabled:opacity-50">{eventsQuery.isFetching ? "读取中…" : "重新读取原生历史"}</button>}
          </div>}
          {commandQuery.isError && pendingUser?.receipt && <p role="status" className="text-xs text-amber-700">回执状态刷新失败，保留上次确认状态；可查询原请求回执。</p>}
          {pendingUser && <div role="status" className="rounded-xl border border-zinc-300 p-3 text-xs space-y-2">
            <p>{pendingUser.receipt ? receiptLabel(pendingUser.receipt) : pendingUser.delivery === "sending" ? "正在发送到节点…" : "请求结果待确认 · 原消息和参数已保留"}</p>
            {pendingUser.delivery !== "sending" && <button type="button" disabled={sendMutation.isPending} onClick={() => {
              const current = currentPending();
              if (!current || current.token !== pendingUser.token || current.delivery === "sending") return;
              if (savePending({ ...current, delivery: "sending" }, false, current.token)) {
                setComposerError(null);
                sendMutation.mutate({ id: sessionId!, message: current });
              }
            }} className="mr-4 underline">{pendingUser.receipt ? "查询原请求回执" : "使用相同请求重试"}</button>}
            {pendingUser.delivery !== "sending" && <button type="button" onClick={() => { savePending(null, false, pendingUser.token); setComposerError(null); }} className="underline">关闭恢复记录并开始新消息</button>}
          </div>}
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
                          <span>{block.delivery === "sending" ? "正在发送到节点…" : block.delivery === "queued" ? "已接收 · 等待节点反馈" : "发送结果待确认 · 原消息已保留"}</span>

                        </div>
                      )}
                    </div>
                  </div>
                );
              }

              if (block.kind === "steer") {
                return (
                  <div key={block.key} className="flex justify-end">
                    <div className="max-w-[82%] rounded-2xl rounded-tr-sm border border-indigo-200 dark:border-indigo-800/70 bg-indigo-50/80 dark:bg-indigo-950/40 px-4 py-2.5 text-sm text-indigo-950 dark:text-indigo-100 shadow-sm space-y-1">
                      <div className="flex items-center gap-1.5">
                        <UiIcon name="zap" size={12} className="text-indigo-600 dark:text-indigo-400" />
                        <Tag
                          size="sm"
                          tone="indigo"
                          label={
                            block.mode === "live_stdin"
                              ? "Steer · live_stdin"
                              : block.mode
                                ? `Steer · ${block.mode}`
                                : "Steer 插话引导"
                          }
                        />
                      </div>
                      <div className="whitespace-pre-wrap break-words">{block.text}</div>
                    </div>
                  </div>
                );
              }

              if (block.kind === "plan") {
                return (
                  <AgentTaskChecklist
                    key={block.key}
                    title={block.title || "执行计划"}
                    items={block.items}
                  />
                );
              }

              if (block.kind === "subagent") {
                const subTone =
                  block.status === "completed" || block.status === "done" || block.status === "succeeded"
                    ? "emerald"
                    : block.status === "failed" || block.status === "error"
                      ? "rose"
                      : block.status === "running" || block.status === "active"
                        ? "indigo"
                        : "neutral";
                return (
                  <div
                    key={block.key}
                    className="rounded-xl border border-zinc-200 dark:border-zinc-800 bg-zinc-50/70 dark:bg-zinc-900/70 px-3.5 py-2.5 text-xs space-y-1"
                  >
                    <div className="flex flex-wrap items-center gap-2">
                      <UiIcon name="users" size={13} className="text-indigo-500 shrink-0" />
                      <span className="font-semibold text-zinc-800 dark:text-zinc-200">
                        {block.name}
                      </span>
                      {block.role && <Tag size="sm" tone="sky" label={block.role} />}
                      <Tag size="sm" tone={subTone} label={block.status} />
                    </div>
                    {block.summary && (
                      <p className="text-[11.5px] text-zinc-600 dark:text-zinc-300 whitespace-pre-wrap break-words">
                        {block.summary}
                      </p>
                    )}
                  </div>
                );
              }

              if (block.kind === "usage") {
                return (
                  <div
                    key={block.key}
                    className="flex flex-wrap items-center gap-1.5 text-[11px] text-zinc-500 dark:text-zinc-400"
                  >
                    <UiIcon name="trending-up" size={12} className="text-emerald-500 shrink-0" />
                    <span>本轮用量</span>
                    {typeof block.tokensIn === "number" && (
                      <Tag size="sm" tone="neutral" label={`In ${block.tokensIn}`} />
                    )}
                    {typeof block.tokensOut === "number" && (
                      <Tag size="sm" tone="neutral" label={`Out ${block.tokensOut}`} />
                    )}
                    {typeof block.costUsd === "number" && block.costUsd > 0 && (
                      <Tag size="sm" tone="emerald" label={`$${block.costUsd.toFixed(4)}`} />
                    )}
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
                    truncated={block.truncated}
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

          <AutoScrollAnchor
            isStreaming={session.status === "running"}
            contentKey={`${displayBlocks.length}:${(() => {
              const last = displayBlocks[displayBlocks.length - 1];
              return last && "text" in last && typeof last.text === "string" ? last.text.length : 0;
            })()}`}
          />
        </div>
      </div>

      {/* Composer & Prompt Queue Bar */}
      <div className="border-t border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 px-4 py-3 shrink-0">
        {/* Real-Time Pending Clarify Questions (Distinct from Tool Approval & Prompt Composer) */}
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
          <div className="mx-auto mb-2 max-w-4xl rounded-xl border border-zinc-200 dark:border-zinc-800 bg-zinc-50/80 dark:bg-zinc-950/60 p-2.5 text-xs space-y-2">
            <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
              <div>
                <label
                  htmlFor={`${runtimeFieldBaseId}-model`}
                  className="block text-[10.5px] font-medium text-zinc-500 dark:text-zinc-400 mb-1"
                >
                  Model 覆盖
                </label>
                <input
                  id={`${runtimeFieldBaseId}-model`}
                  type="text"
                  value={modelOverride}
                  onChange={(e) => setModelOverride(e.target.value)}
                  placeholder="默认模型"
                  className="w-full rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1 font-mono text-[11px] text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
                />
              </div>
              <div>
                <label
                  htmlFor={`${runtimeFieldBaseId}-effort`}
                  className="block text-[10.5px] font-medium text-zinc-500 dark:text-zinc-400 mb-1"
                >
                  Effort 覆盖
                </label>
                <select
                  id={`${runtimeFieldBaseId}-effort`}
                  value={effortOverride}
                  onChange={(e) => setEffortOverride(e.target.value)}
                  className="w-full rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1 text-[11px] text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
                >
                  <option value="">默认</option>
                  {effortOptions.map((opt) => (
                    <option key={opt} value={opt}>
                      {opt}
                    </option>
                  ))}
                </select>
              </div>
              <div>
                <label
                  htmlFor={`${runtimeFieldBaseId}-mode`}
                  className="block text-[10.5px] font-medium text-zinc-500 dark:text-zinc-400 mb-1"
                >
                  Mode 覆盖
                </label>
                <select
                  id={`${runtimeFieldBaseId}-mode`}
                  value={modeOverride}
                  onChange={(e) => setModeOverride(e.target.value)}
                  className="w-full rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1 text-[11px] text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
                >
                  <option value="">默认</option>
                  {modeOptions.map((opt) => (
                    <option key={opt} value={opt}>
                      {opt}
                    </option>
                  ))}
                </select>
              </div>
            </div>

            <div className="flex flex-wrap items-center justify-between gap-2 pt-1.5 border-t border-zinc-200/70 dark:border-zinc-800/70">
              <div className="min-h-[18px] flex items-center gap-1.5 text-[11px]">
                {runtimeFeedback && (
                  <span
                    role={runtimeFeedback.isError ? "alert" : "status"}
                    className={`inline-flex items-center gap-1 ${
                      runtimeFeedback.isError
                        ? "text-rose-600 dark:text-rose-400"
                        : "text-emerald-600 dark:text-emerald-400"
                    }`}
                  >
                    <UiIcon
                      name={runtimeFeedback.isError ? "alert-triangle" : "check-circle"}
                      size={12}
                    />
                    <span>{runtimeFeedback.text}</span>
                  </span>
                )}
              </div>
              <div className="flex items-center gap-1.5">
                <button
                  type="button"
                  disabled={!hasRuntimeOverrideChanges || runtimeMutation.isPending}
                  onClick={() => {
                    setModelOverride(session.model ?? "");
                    setEffortOverride(session.effort ?? "");
                    setModeOverride(session.mode ?? "");
                    setRuntimeFeedback(null);
                  }}
                  className="inline-flex items-center gap-1 rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1 text-[11px] font-medium text-zinc-600 dark:text-zinc-300 hover:bg-zinc-100 dark:hover:bg-zinc-800 disabled:opacity-45 disabled:pointer-events-none"
                >
                  <UiIcon name="refresh" size={11} />
                  <span>重置</span>
                </button>
                <button
                  type="button"
                  disabled={
                    (!trimmedModelOverride &&
                      !trimmedEffortOverride &&
                      !trimmedModeOverride) ||
                    runtimeMutation.isPending
                  }
                  onClick={() => {
                    if (!sessionId) return;
                    setRuntimeFeedback(null);
                    runtimeMutation.mutate({
                      id: sessionId,
                      body: {
                        ...(trimmedModelOverride ? { model: trimmedModelOverride } : {}),
                        ...(trimmedEffortOverride ? { effort: trimmedEffortOverride } : {}),
                        ...(trimmedModeOverride ? { mode: trimmedModeOverride } : {}),
                      },
                    });
                  }}
                  className="inline-flex items-center gap-1 rounded-lg bg-indigo-600 hover:bg-indigo-500 px-2.5 py-1 text-[11px] font-semibold text-white transition-colors disabled:opacity-45 disabled:pointer-events-none"
                >
                  {runtimeMutation.isPending ? (
                    <UiIcon name="loader" size={11} className="animate-spin" />
                  ) : (
                    <UiIcon name="check" size={11} />
                  )}
                  <span>保存参数</span>
                </button>
              </div>
            </div>
          </div>
        )}

        {!session.capabilities?.read_only && promptText.trim().length > 0 && (
          <div className="mx-auto mb-1.5 flex max-w-4xl items-center justify-between gap-2">
            <Tag label="草稿已暂存" tone="amber" size="sm" icon="clock" />
          </div>
        )}

        <ChatPromptInput
          inputRef={composerRef}
          value={promptText}
          onChange={(nextVal) => {
            updateDraftText(nextVal);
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
            pendingBlocksSend ||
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
                  ? "任务运行中，可点击 Steer（插话引导）或加入排队..."
                  : "输入指令（支持 / 命令、@ 引用文件，Enter 发送）"
          }
        />

        {session.status === "running" && !session.capabilities?.read_only && (
          <div className="mx-auto mt-2 max-w-4xl flex flex-wrap items-center justify-between gap-2 text-xs">
            <span className="text-[11px] text-zinc-500 dark:text-zinc-400">
              当前 Turn 运行中：可实时插话引导，或将消息送入普通排队
            </span>
            <div className="flex items-center gap-2">
              {session.capabilities?.steer !== false && (
                <button
                  type="button"
                  disabled={
                    !promptText.trim() ||
                    steerMutation.isPending ||
                    sendMutation.isPending ||
                    pendingBlocksSend
                  }
                  onClick={() => {
                    const text = promptText.trim();
                    if (!text || !sessionId) return;
                    setSteerFeedback(null);
                    steerMutation.mutate({ id: sessionId, text });
                  }}
                  className="inline-flex items-center gap-1.5 rounded-xl bg-indigo-600 hover:bg-indigo-500 px-3 py-1.5 text-[11px] font-semibold text-white shadow-sm transition-colors disabled:opacity-40"
                >
                  {steerMutation.isPending ? (
                    <UiIcon name="loader" size={12} className="animate-spin" />
                  ) : (
                    <UiIcon name="zap" size={12} />
                  )}
                  <span>Steer（插话引导）</span>
                </button>
              )}
              <button
                type="button"
                disabled={
                  (!promptText.trim() && attachments.length === 0) ||
                  sendMutation.isPending ||
                  steerMutation.isPending ||
                  pendingBlocksSend
                }
                onClick={handleSubmitComposer}
                className="inline-flex items-center gap-1.5 rounded-xl border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-1.5 text-[11px] font-medium text-zinc-700 dark:text-zinc-200 hover:bg-zinc-50 dark:hover:bg-zinc-800 transition-colors disabled:opacity-40"
              >
                <UiIcon name="send" size={12} />
                <span>加入排队</span>
              </button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
};

export default SessionPane;
