import type {
  ArtifactRecord,
  Engine,
  WorkflowJob,
  WorkflowKind,
  WorkflowStep,
} from "../../api/types";
import type { AgentStep } from "../ui/AgentStepTimeline";
import type { ChangedFile } from "../ui/ChangedFilesList";
import type { TailLogLine } from "../ui/LiveTailLogConsole";
import type { StatusType } from "../ui/StatusIndicator";
import type { TagTone } from "../ui/Tag";

export type JobFilterTab = "all" | "running" | "pending_accept" | "failed";

export function stateTone(state: string): TagTone {
  switch (state) {
    case "succeeded":
    case "passed":
    case "accepted":
    case "completed":
      return "emerald";
    case "running":
      return "indigo";
    case "failed":
    case "rejected":
      return "rose";
    case "cancelled":
    case "skipped":
      return "amber";
    default:
      return "neutral";
  }
}

export function mapJobStatusIndicator(status: string): StatusType {
  switch (status) {
    case "running":
      return "busy";
    case "succeeded":
    case "completed":
      return "online";
    case "failed":
    case "rejected":
      return "error";
    case "pending":
      return "connecting";
    default:
      return "offline";
  }
}

export function formatDuration(startedAt?: string, finishedAt?: string): string | undefined {
  if (!startedAt) return undefined;
  const start = Date.parse(startedAt);
  const end = finishedAt ? Date.parse(finishedAt) : Date.now();
  if (Number.isNaN(start) || Number.isNaN(end) || end < start) return undefined;
  const sec = Math.floor((end - start) / 1000);
  if (sec < 60) return `${sec}s`;
  const min = Math.floor(sec / 60);
  return `${min}m ${sec % 60}s`;
}

export function mapStepStatus(status: string): AgentStep["status"] {
  switch (status) {
    case "running":
      return "running";
    case "succeeded":
    case "completed":
      return "done";
    case "failed":
    case "cancelled":
      return "error";
    default:
      return "pending";
  }
}

export function extractStepLogLines(job: WorkflowJob, steps: WorkflowStep[]): TailLogLine[] {
  const lines: TailLogLine[] = [];
  lines.push({
    ts: job.created_at ? new Date(job.created_at).toLocaleTimeString() : undefined,
    level: job.status === "failed" || job.status === "rejected" ? "error" : "info",
    message: `Job "${job.title}" [${job.kind}] status=${job.status} (exec=${job.execution_state}, val=${job.validation_state}, acc=${job.acceptance_state})`,
    source: "workflow",
  });

  for (const step of steps) {
    const src = step.step_key || step.name;
    const ts = step.started_at
      ? new Date(step.started_at).toLocaleTimeString()
      : undefined;
    const depText =
      step.depends_on && step.depends_on.length > 0
        ? ` depends_on=[${step.depends_on.join(", ")}]`
        : "";

    lines.push({
      ts,
      level:
        step.status === "succeeded"
          ? "success"
          : step.status === "failed" || step.status === "cancelled"
            ? "error"
            : step.status === "running"
              ? "info"
              : "warn",
      message: `Step "${step.name}" status=${step.status}${depText}`,
      source: src,
    });

    if (step.output !== undefined && step.output !== null) {
      if (typeof step.output === "string") {
        for (const row of step.output.split(/\r?\n/)) {
          if (row.trim()) lines.push({ ts, level: "info", message: row, source: src });
        }
      } else if (typeof step.output === "object") {
        const obj = step.output as Record<string, unknown>;
        if (Array.isArray(obj.logs)) {
          for (const item of obj.logs) {
            lines.push({
              ts,
              level: "info",
              message: typeof item === "string" ? item : JSON.stringify(item),
              source: src,
            });
          }
        }
        for (const key of ["summary", "message", "result"]) {
          if (typeof obj[key] === "string" && (obj[key] as string).trim()) {
            lines.push({
              ts,
              level: step.status === "succeeded" ? "success" : "info",
              message: obj[key] as string,
              source: src,
            });
          }
        }
      }
    }

    if (step.error) {
      lines.push({
        ts: step.finished_at
          ? new Date(step.finished_at).toLocaleTimeString()
          : ts,
        level: "error",
        message: step.error,
        source: src,
      });
    }
  }

  if (job.error) {
    lines.push({
      ts: job.updated_at ? new Date(job.updated_at).toLocaleTimeString() : undefined,
      level: "error",
      message: `Job error: ${job.error}`,
      source: "workflow",
    });
  }

  return lines;
}

export function extractChangedFiles(steps: WorkflowStep[]): ChangedFile[] {
  const map = new Map<string, ChangedFile>();
  for (const step of steps) {
    if (!step.output || typeof step.output !== "object") continue;
    const obj = step.output as Record<string, unknown>;
    const rawList = obj.changed_files ?? obj.diff_stat ?? obj.files;
    if (!Array.isArray(rawList)) continue;
    for (const item of rawList) {
      if (!item || typeof item !== "object") continue;
      const rec = item as Record<string, unknown>;
      const filePath =
        typeof rec.path === "string"
          ? rec.path
          : typeof rec.filename === "string"
            ? rec.filename
            : "";
      if (!filePath) continue;
      const rawStatus = typeof rec.status === "string" ? rec.status : "modified";
      const status: ChangedFile["status"] =
        rawStatus === "new" ||
        rawStatus === "added" ||
        rawStatus === "created"
          ? "new"
          : rawStatus === "deleted" || rawStatus === "removed"
            ? "deleted"
            : rawStatus === "generated"
              ? "generated"
              : "modified";
      map.set(filePath, {
        path: filePath,
        additions: typeof rec.additions === "number" ? rec.additions : 0,
        deletions: typeof rec.deletions === "number" ? rec.deletions : 0,
        status,
      });
    }
  }
  return Array.from(map.values());
}

export function inferArtifactLanguage(artifact: ArtifactRecord): string {
  const name = artifact.name.toLowerCase();
  const mime = artifact.mime_type.toLowerCase();
  if (name.endsWith(".svg") || mime.includes("svg")) return "svg";
  if (name.endsWith(".html") || name.endsWith(".htm") || mime.includes("html")) {
    return "html";
  }
  if (name.endsWith(".md") || name.endsWith(".markdown") || mime.includes("markdown")) {
    return "md";
  }
  if (name.endsWith(".tsx") || name.endsWith(".jsx")) return "tsx";
  if (name.endsWith(".ts")) return "ts";
  if (name.endsWith(".js") || name.endsWith(".mjs")) return "javascript";
  return name.split(".").pop() || "text";
}

export interface WorkflowCloneStepDraft {
  step_key: string;
  name: string;
  node_id: string;
  engine: Engine;
  project: string;
  prompt: string;
  depends_on: string[];
}

export interface WorkflowCloneDraft {
  kind: WorkflowKind;
  title: string;
  node_id: string;
  engine: Engine;
  project: string;
  prompt: string;
  dagSteps: WorkflowCloneStepDraft[];
}

export function buildWorkflowCloneDraft(
  job: WorkflowJob,
  steps: WorkflowStep[]
): WorkflowCloneDraft {
  const rawTitle = (job.title || "").trim();
  const baseTitle = rawTitle.endsWith(" (副本)")
    ? rawTitle.slice(0, -" (副本)".length).trim()
    : rawTitle;
  const title = baseTitle ? `${baseTitle} (副本)` : "克隆协作流 (副本)";

  const sortedSteps = [...steps].sort((a, b) => a.step_index - b.step_index);
  const kind: WorkflowKind =
    job.kind === "dag" ? "dag" : job.kind === "preset" ? "preset" : "task";

  const dagSteps: WorkflowCloneStepDraft[] = sortedSteps.map((step, idx) => ({
    step_key: (step.step_key || `step_${idx + 1}`).trim(),
    name: step.name || `步骤 ${idx + 1}`,
    node_id: step.node_id || "",
    engine: (step.engine || "claude_code") as Engine,
    project: step.project || "",
    prompt: step.prompt || "",
    depends_on: [...(step.depends_on ?? [])],
  }));

  const first = dagSteps[0];
  return {
    kind,
    title,
    node_id: first?.node_id || job.node_id || "",
    engine: first?.engine || "claude_code",
    project: first?.project || "",
    prompt: first?.prompt || "",
    dagSteps,
  };
}
