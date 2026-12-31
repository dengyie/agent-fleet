import type { PendingApproval, SessionSummary, TranscriptEvent } from "../../api/types";
import type { AgentTaskItem } from "../ui/AgentTaskChecklist";
import type { DiffFile, DiffLine } from "../ui/DiffViewer";
import type { StatusType } from "../ui/StatusIndicator";
import type { ToolApprovalStatus } from "../ui/ToolApprovalCard";
import type { DisplayBlock } from "./SessionTranscriptList";

export function asRecord(val: unknown): Record<string, unknown> {
  if (val && typeof val === "object" && !Array.isArray(val)) {
    return val as Record<string, unknown>;
  }
  return {};
}

export function extractText(payload: unknown): string {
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

export function extractPlanPayload(payload: unknown): { title?: string; items: AgentTaskItem[] } {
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

export function buildDisplayBlocks(events: TranscriptEvent[]): DisplayBlock[] {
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
        args: (obj.args ?? obj.arguments ?? obj.input) as
          | Record<string, unknown>
          | string
          | undefined,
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
        rawStatus === "success" || rawStatus === "completed"
          ? "success"
          : rawStatus === "error" || rawStatus === "failed"
            ? "error"
            : "running";
      const existingIndex = callId ? toolIndexByCallId.get(callId) : undefined;
      if (existingIndex !== undefined) {
        const current = blocks[existingIndex];
        if (current.kind === "tool") {
          current.status = status;
          if (name !== "tool") current.name = name;
          current.args = (obj.args ?? obj.arguments ?? obj.input ?? current.args) as
            | Record<string, unknown>
            | string
            | undefined;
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
        args: (obj.args ?? obj.arguments ?? obj.input) as
          | Record<string, unknown>
          | string
          | undefined,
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
      const isError =
        Boolean(errText) ||
        obj.is_error === true ||
        obj.status === "error" ||
        obj.status === "failed";
      const output =
        obj.output ?? obj.result ?? (errText ? undefined : extractText(ev.payload));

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

export function mapSessionStatus(status: SessionSummary["status"]): {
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

export function formatApprovalArgs(
  ap: PendingApproval
): Record<string, unknown> | string | undefined {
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
