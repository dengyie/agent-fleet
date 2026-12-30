import React, { useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import { subscribeWorkflowStepLogs } from "../api/sse";
import type {
  ArtifactRecord,
  NodeRecord,
  WorkflowJob,
  WorkflowStep,
  WorkflowStepLog,
} from "../api/types";
import { AgentStepTimeline, type AgentStep } from "../components/ui/AgentStepTimeline";
import { ArtifactCanvas } from "../components/ui/ArtifactCanvas";
import ChangedFilesList, { type ChangedFile } from "../components/ui/ChangedFilesList";
import { EmptyState } from "../components/ui/EmptyState";
import LiveTailLogConsole, { type TailLogLine } from "../components/ui/LiveTailLogConsole";
import StatusCountTabs from "../components/ui/StatusCountTabs";
import { StatusIndicator, type StatusType } from "../components/ui/StatusIndicator";
import { Tag, type TagTone } from "../components/ui/Tag";
import { UiIcon } from "../components/ui/UiIcon";
import { CreateWorkflowModal } from "../components/workflows/CreateWorkflowModal";
import { WorkflowDagGraph } from "../components/workflows/WorkflowDagGraph";
import { formatBytes, formatEngine, formatRelativeTime } from "../utils/format";

type JobFilterTab = "all" | "running" | "pending_accept" | "failed";

function stateTone(state: string): TagTone {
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

function mapJobStatusIndicator(status: string): StatusType {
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

function formatDuration(startedAt?: string, finishedAt?: string): string | undefined {
  if (!startedAt) return undefined;
  const start = Date.parse(startedAt);
  const end = finishedAt ? Date.parse(finishedAt) : Date.now();
  if (Number.isNaN(start) || Number.isNaN(end) || end < start) return undefined;
  const sec = Math.floor((end - start) / 1000);
  if (sec < 60) return `${sec}s`;
  const min = Math.floor(sec / 60);
  return `${min}m ${sec % 60}s`;
}

function mapStepStatus(status: string): AgentStep["status"] {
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

function extractStepLogLines(job: WorkflowJob, steps: WorkflowStep[]): TailLogLine[] {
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

function extractChangedFiles(steps: WorkflowStep[]): ChangedFile[] {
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

function inferArtifactLanguage(artifact: ArtifactRecord): string {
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

export const WorkflowsPage: React.FC = () => {
  const queryClient = useQueryClient();
  const fileInputRef = useRef<HTMLInputElement>(null);

  const [filterTab, setFilterTab] = useState<JobFilterTab>("all");
  const [selectedJobId, setSelectedJobId] = useState<string | null>(null);
  const [stepViewMode, setStepViewMode] = useState<"dag" | "timeline">("dag");
  const [selectedStepId, setSelectedStepId] = useState<string | null>(null);
  const [liveStepLogs, setLiveStepLogs] = useState<WorkflowStepLog[]>([]);
  const [mobileListOpen, setMobileListOpen] = useState(false);
  const [createOpen, setCreateOpen] = useState(false);
  const [rejectOpen, setRejectOpen] = useState(false);
  const [rejectReason, setRejectReason] = useState("");
  const [actionError, setActionError] = useState<string | null>(null);
  const [previewCanvas, setPreviewCanvas] = useState<{
    title: string;
    code: string;
    language: string;
  } | null>(null);

  const workflowsQuery = useQuery({
    queryKey: ["workflows"],
    queryFn: () => api.listWorkflows({ limit: 100 }),
  });

  const nodesQuery = useQuery({
    queryKey: ["nodes"],
    queryFn: api.listNodes,
  });

  const jobs = useMemo(
    () => workflowsQuery.data?.jobs ?? [],
    [workflowsQuery.data?.jobs]
  );
  const nodes = useMemo(
    () => nodesQuery.data?.nodes ?? [],
    [nodesQuery.data?.nodes]
  );

  const nodeById = useMemo(() => {
    const map = new Map<string, NodeRecord>();
    for (const n of nodes) map.set(n.id, n);
    return map;
  }, [nodes]);

  const filteredJobs = useMemo(() => {
    if (filterTab === "running") {
      return jobs.filter((j) => j.status === "running" || j.status === "pending");
    }
    if (filterTab === "pending_accept") {
      return jobs.filter(
        (j) =>
          j.execution_state === "succeeded" && j.acceptance_state === "pending"
      );
    }
    if (filterTab === "failed") {
      return jobs.filter(
        (j) =>
          j.status === "failed" ||
          j.status === "rejected" ||
          j.status === "cancelled"
      );
    }
    return jobs;
  }, [jobs, filterTab]);

  useEffect(() => {
    if (jobs.length === 0) {
      setSelectedJobId(null);
      return;
    }
    if (!selectedJobId || !jobs.some((j) => j.id === selectedJobId)) {
      setSelectedJobId(jobs[0].id);
    }
  }, [jobs, selectedJobId]);

  const detailQuery = useQuery({
    queryKey: ["workflow", selectedJobId],
    queryFn: () => api.getWorkflow(selectedJobId!),
    enabled: Boolean(selectedJobId),
  });

  const logsQuery = useQuery({
    queryKey: ["workflow-logs", selectedJobId],
    queryFn: () => api.getWorkflowLogs(selectedJobId!),
    enabled: Boolean(selectedJobId),
  });

  const artifactsQuery = useQuery({
    queryKey: ["artifacts", selectedJobId],
    queryFn: () => api.listArtifacts({ job_id: selectedJobId! }),
    enabled: Boolean(selectedJobId),
  });

  useEffect(() => {
    setSelectedStepId(null);
    setLiveStepLogs([]);
  }, [selectedJobId]);

  useEffect(() => {
    if (!selectedJobId) return;
    return subscribeWorkflowStepLogs((log) => {
      if (log.job_id !== selectedJobId) return;
      setLiveStepLogs((prev) => {
        const dup = prev.some(
          (item) =>
            item.step_id === log.step_id &&
            item.seq === log.seq &&
            item.stream === log.stream &&
            item.text === log.text
        );
        if (dup) return prev;
        return [...prev, log].slice(-1000);
      });
    });
  }, [selectedJobId]);

  const activeJob = detailQuery.data?.job ?? jobs.find((j) => j.id === selectedJobId) ?? null;
  const activeSteps = useMemo(
    () => detailQuery.data?.steps ?? [],
    [detailQuery.data?.steps]
  );

  useEffect(() => {
    if (activeSteps.length > 0) {
      setStepViewMode((prev) => (prev === "timeline" ? "timeline" : "dag"));
    }
  }, [selectedJobId, activeSteps.length]);

  const stepById = useMemo(() => {
    const map = new Map<string, WorkflowStep>();
    for (const s of activeSteps) map.set(s.id, s);
    return map;
  }, [activeSteps]);

  const selectedStep = selectedStepId ? stepById.get(selectedStepId) ?? null : null;
  const jobArtifacts = useMemo(() => {
    const fromArtifacts = artifactsQuery.data?.artifacts ?? [];
    if (fromArtifacts.length > 0) return fromArtifacts;
    return detailQuery.data?.artifacts ?? [];
  }, [artifactsQuery.data?.artifacts, detailQuery.data?.artifacts]);

  const timelineSteps = useMemo<AgentStep[]>(() => {
    return activeSteps.map((st) => {
      const nodeName = st.node_id ? nodeById.get(st.node_id)?.name || st.node_id : "";
      const metaParts: string[] = [];
      if (nodeName) metaParts.push(nodeName);
      if (st.engine) metaParts.push(formatEngine(st.engine));
      if (st.project) metaParts.push(st.project);
      if (st.depends_on && st.depends_on.length > 0) {
        metaParts.push(`依赖: ${st.depends_on.join(", ")}`);
      }
      if (st.error) {
        metaParts.push(`错误: ${st.error}`);
      }
      return {
        id: st.id,
        title:
          st.step_key && st.name && st.name !== st.step_key
            ? `${st.step_key} · ${st.name}`
            : st.name || st.step_key || `Step #${st.step_index + 1}`,
        description: metaParts.join(" · ") || st.prompt,
        status: mapStepStatus(st.status),
        duration: formatDuration(st.started_at, st.finished_at),
      };
    });
  }, [activeSteps, nodeById]);

  const mergedStepLogs = useMemo(() => {
    const fetched = logsQuery.data?.logs ?? [];
    const seen = new Set<string>();
    const combined: WorkflowStepLog[] = [];
    for (const entry of [...fetched, ...liveStepLogs]) {
      const k = `${entry.step_id}:${entry.seq}:${entry.stream}:${entry.text}`;
      if (seen.has(k)) continue;
      seen.add(k);
      combined.push(entry);
    }
    return combined.sort((a, b) => {
      const tA = Date.parse(a.emitted_at || "");
      const tB = Date.parse(b.emitted_at || "");
      if (Number.isFinite(tA) && Number.isFinite(tB) && tA !== tB) {
        return tA - tB;
      }
      if (a.emitted_at !== b.emitted_at) {
        return (a.emitted_at || "").localeCompare(b.emitted_at || "");
      }
      return a.seq - b.seq;
    });
  }, [logsQuery.data?.logs, liveStepLogs]);

  const logLines = useMemo<TailLogLine[]>(() => {
    if (!activeJob) return [];
    const filteredStepLogs = selectedStepId
      ? mergedStepLogs.filter(
          (l) =>
            l.step_id === selectedStepId ||
            (selectedStep?.step_key && l.step_key === selectedStep.step_key)
        )
      : mergedStepLogs;

    if (filteredStepLogs.length > 0) {
      return filteredStepLogs.map((l) => {
        const matchedStep = stepById.get(l.step_id);
        const src = l.step_key || matchedStep?.step_key || matchedStep?.name || l.step_id || "workflow";
        const level: TailLogLine["level"] =
          l.stream === "stderr"
            ? "error"
            : l.stream === "tool"
              ? "warn"
              : l.stream === "assistant"
                ? "success"
                : "info";
        return {
          ts: l.emitted_at ? new Date(l.emitted_at).toLocaleTimeString() : undefined,
          level,
          message: l.text,
          source: src,
        };
      });
    }

    const fallbackSteps = selectedStepId
      ? activeSteps.filter((s) => s.id === selectedStepId)
      : activeSteps;
    return extractStepLogLines(activeJob, fallbackSteps);
  }, [activeJob, activeSteps, mergedStepLogs, selectedStepId, selectedStep, stepById]);

  const logSources = useMemo(() => {
    const set = new Set<string>(["workflow"]);
    for (const s of activeSteps) {
      set.add(s.step_key || s.name);
    }
    for (const l of mergedStepLogs) {
      if (l.step_key) set.add(l.step_key);
    }
    return Array.from(set);
  }, [activeSteps, mergedStepLogs]);

  const changedFiles = useMemo(() => {
    const parsed = extractChangedFiles(activeSteps);
    if (parsed.length > 0) return parsed;
    return jobArtifacts.map((a) => ({
      path: a.name,
      additions: 0,
      deletions: 0,
      status: "generated" as const,
    }));
  }, [activeSteps, jobArtifacts]);

  const refreshJob = (jobId: string) => {
    void queryClient.invalidateQueries({ queryKey: ["workflows"] });
    void queryClient.invalidateQueries({ queryKey: ["workflow", jobId] });
    void queryClient.invalidateQueries({ queryKey: ["workflow-logs", jobId] });
    void queryClient.invalidateQueries({ queryKey: ["artifacts", jobId] });
  };

  const acceptMutation = useMutation({
    mutationFn: (id: string) => api.acceptWorkflow(id),
    onSuccess: (_, id) => {
      setActionError(null);
      refreshJob(id);
    },
    onError: (err) => {
      setActionError(err instanceof Error ? err.message : "验收操作失败");
    },
  });

  const rejectMutation = useMutation({
    mutationFn: ({ id, reason }: { id: string; reason?: string }) =>
      api.rejectWorkflow(id, reason),
    onSuccess: (_, vars) => {
      setActionError(null);
      setRejectOpen(false);
      setRejectReason("");
      refreshJob(vars.id);
    },
    onError: (err) => {
      setActionError(err instanceof Error ? err.message : "打回操作失败");
    },
  });

  const cancelMutation = useMutation({
    mutationFn: (id: string) => api.cancelWorkflow(id),
    onSuccess: (_, id) => {
      setActionError(null);
      refreshJob(id);
    },
    onError: (err) => {
      setActionError(err instanceof Error ? err.message : "取消任务失败");
    },
  });

  const retryMutation = useMutation({
    mutationFn: (id: string) => api.retryWorkflow(id),
    onSuccess: (_, id) => {
      setActionError(null);
      refreshJob(id);
    },
    onError: (err) => {
      setActionError(err instanceof Error ? err.message : "重试任务失败");
    },
  });

  const uploadMutation = useMutation({
    mutationFn: ({ file, jobId }: { file: File; jobId: string }) =>
      api.uploadArtifact(file, { job_id: jobId, name: file.name }),
    onSuccess: (_, vars) => {
      setActionError(null);
      void queryClient.invalidateQueries({ queryKey: ["artifacts", vars.jobId] });
      void queryClient.invalidateQueries({ queryKey: ["workflow", vars.jobId] });
    },
    onError: (err) => {
      setActionError(err instanceof Error ? err.message : "上传产物失败");
    },
  });

  const previewMutation = useMutation({
    mutationFn: (artifact: ArtifactRecord) => api.previewArtifact(artifact.id),
    onSuccess: (res) => {
      setActionError(null);
      setPreviewCanvas({
        title: `${res.artifact.name}${res.truncated ? " (已截断预览)" : ""}`,
        code: res.content,
        language: inferArtifactLanguage(res.artifact),
      });
    },
    onError: (err) => {
      setActionError(err instanceof Error ? err.message : "预览产物失败");
    },
  });

  const handleFileInput = (e: React.ChangeEvent<HTMLInputElement>) => {
    const files = e.target.files;
    if (!files || files.length === 0 || !activeJob) return;
    uploadMutation.mutate({ file: files[0], jobId: activeJob.id });
    e.target.value = "";
  };

  const canAccept =
    activeJob?.execution_state === "succeeded" &&
    activeJob.acceptance_state !== "accepted" &&
    activeJob.acceptance_state !== "rejected";
  const canReject =
    Boolean(activeJob) &&
    activeJob!.acceptance_state !== "accepted" &&
    activeJob!.status !== "cancelled" &&
    activeJob!.status !== "running";
  const canCancel =
    activeJob?.status === "pending" || activeJob?.status === "running";
  const canRetry =
    activeJob?.status === "failed" ||
    activeJob?.status === "cancelled" ||
    activeJob?.status === "rejected";

  const jobListSidebar = (
    <aside className="flex w-80 lg:w-96 h-full shrink-0 flex-col border-r border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900">
      <div className="flex items-center justify-between gap-2 border-b border-zinc-200 dark:border-zinc-800 px-4 py-3 shrink-0">
        <div>
          <h1 className="text-sm font-bold text-zinc-900 dark:text-zinc-100">
            协作流与任务编排
          </h1>
          <p className="text-[11px] text-zinc-500 dark:text-zinc-400">
            Task / Preset / DAG 全生命周期控制台
          </p>
        </div>
        <div className="flex items-center gap-1.5 shrink-0">
          <button
            type="button"
            onClick={() => setCreateOpen(true)}
            className="inline-flex items-center gap-1 rounded-xl bg-indigo-600 hover:bg-indigo-500 px-3 py-1.5 text-xs font-semibold text-white shadow-sm transition-colors"
          >
            <UiIcon name="plus" size={14} />
            <span>新建</span>
          </button>
          <button
            type="button"
            onClick={() => setMobileListOpen(false)}
            aria-label="关闭任务列表"
            className="lg:hidden rounded-lg p-1.5 text-zinc-400 hover:bg-zinc-100 dark:hover:bg-zinc-800"
          >
            <UiIcon name="x" size={15} />
          </button>
        </div>
      </div>

      <div className="px-3 py-2 border-b border-zinc-100 dark:border-zinc-800 shrink-0">
        <StatusCountTabs
          size="sm"
          fullWidth
          value={filterTab}
          onChange={(id) => setFilterTab(id as JobFilterTab)}
          tabs={[
            { id: "all", label: "全部", count: jobs.length },
            {
              id: "running",
              label: "执行中",
              count: jobs.filter(
                (j) => j.status === "running" || j.status === "pending"
              ).length,
            },
            {
              id: "pending_accept",
              label: "待验收",
              count: jobs.filter(
                (j) =>
                  j.execution_state === "succeeded" &&
                  j.acceptance_state === "pending"
              ).length,
            },
            {
              id: "failed",
              label: "异常",
              count: jobs.filter(
                (j) =>
                  j.status === "failed" ||
                  j.status === "rejected" ||
                  j.status === "cancelled"
              ).length,
            },
          ]}
        />
      </div>

      <div className="flex-1 overflow-y-auto p-2.5 space-y-2">
        {workflowsQuery.isLoading ? (
          <div className="flex items-center justify-center gap-2 py-10 text-xs text-zinc-400">
            <UiIcon name="loader" size={15} className="animate-spin" />
            <span>正在加载协作流列表...</span>
          </div>
        ) : filteredJobs.length === 0 ? (
          <div className="rounded-xl border border-dashed border-zinc-200 dark:border-zinc-800 p-6 text-center text-xs text-zinc-400">
            暂无符合条件的协作流任务
          </div>
        ) : (
          filteredJobs.map((job) => {
            const selected = job.id === selectedJobId;
            return (
              <button
                key={job.id}
                type="button"
                onClick={() => {
                  setSelectedJobId(job.id);
                  setRejectOpen(false);
                  setActionError(null);
                  setMobileListOpen(false);
                }}
                className={`w-full rounded-xl border p-3 text-left transition-all ${
                  selected
                    ? "border-indigo-500 bg-indigo-50/70 dark:bg-indigo-950/40 shadow-sm"
                    : "border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 hover:border-zinc-300 dark:hover:border-zinc-700"
                }`}
              >
                <div className="flex items-start justify-between gap-2">
                  <span className="text-xs font-semibold text-zinc-900 dark:text-zinc-100 line-clamp-2">
                    {job.title}
                  </span>
                  <StatusIndicator
                    status={mapJobStatusIndicator(job.status)}
                    label={job.status}
                  />
                </div>

                <div className="mt-1.5 flex items-center justify-between text-[10.5px] text-zinc-500 dark:text-zinc-400">
                  <span className="font-mono uppercase">{job.kind}</span>
                  <span>{formatRelativeTime(job.updated_at || job.created_at)}</span>
                </div>

                {/* 3-State Badges */}
                <div className="mt-2 flex flex-wrap gap-1">
                  <Tag
                    size="sm"
                    tone={stateTone(job.execution_state)}
                    label={`执行: ${job.execution_state}`}
                  />
                  <Tag
                    size="sm"
                    tone={stateTone(job.validation_state)}
                    label={`验证: ${job.validation_state}`}
                  />
                  <Tag
                    size="sm"
                    tone={stateTone(job.acceptance_state)}
                    label={`验收: ${job.acceptance_state}`}
                  />
                </div>
              </button>
            );
          })
        )}
      </div>
    </aside>
  );

  return (
    <div className="relative flex h-full w-full overflow-hidden bg-zinc-50 dark:bg-zinc-950">
      {/* Desktop Left Job List */}
      <div className="hidden lg:flex h-full shrink-0">{jobListSidebar}</div>

      {/* Mobile Job List Drawer */}
      {mobileListOpen && (
        <div className="fixed inset-0 z-40 flex lg:hidden">
          <div
            className="fixed inset-0 bg-black/40"
            onClick={() => setMobileListOpen(false)}
          />
          <div className="relative z-10 h-full bg-white dark:bg-zinc-900 shadow-2xl">
            {jobListSidebar}
          </div>
        </div>
      )}

      {/* Right Job Detail View */}
      <section className="flex-1 min-w-0 h-full overflow-y-auto flex flex-col">
        {/* Mobile Top Bar */}
        <div className="lg:hidden flex items-center justify-between gap-2 border-b border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 px-3 py-2 shrink-0">
          <button
            type="button"
            onClick={() => setMobileListOpen(true)}
            className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-2.5 py-1 text-xs font-medium text-zinc-700 dark:text-zinc-200"
          >
            <UiIcon name="layers" size={13} />
            <span>任务列表 ({filteredJobs.length})</span>
          </button>
          <button
            type="button"
            onClick={() => setCreateOpen(true)}
            className="inline-flex items-center gap-1 rounded-lg bg-indigo-600 hover:bg-indigo-500 px-2.5 py-1 text-xs font-semibold text-white"
          >
            <UiIcon name="plus" size={13} />
            <span>新建</span>
          </button>
        </div>

        <div className="flex-1 overflow-y-auto p-4 sm:p-6">
        {!activeJob ? (
          <div className="flex h-full items-center justify-center">
            <div className="max-w-md w-full rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-4 shadow-sm">
              <EmptyState
                icon="git-branch"
                title="暂无选中的协作流"
                description="点击左上角「新建」创建单任务、Dev-Review-Test 流水线或自定义 DAG 多节点编排任务。"
                actionLabel="新建协作流"
                onAction={() => setCreateOpen(true)}
              />
            </div>
          </div>
        ) : (
          <div className="mx-auto max-w-5xl space-y-5">
            {/* Header & Operator Controls */}
            <div className="rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-4 sm:p-5 shadow-sm space-y-4">
              <div className="flex flex-wrap items-start justify-between gap-3">
                <div className="min-w-0 space-y-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <h2 className="text-base font-bold text-zinc-900 dark:text-zinc-100">
                      {activeJob.title}
                    </h2>
                    <StatusIndicator
                      status={mapJobStatusIndicator(activeJob.status)}
                      label={activeJob.status}
                    />
                  </div>
                  <div className="flex flex-wrap items-center gap-2 text-[11px] text-zinc-500 dark:text-zinc-400">
                    <span className="font-mono">ID: {activeJob.id}</span>
                    <span>·</span>
                    <span className="font-mono uppercase">{activeJob.kind}</span>
                    {activeJob.node_id && (
                      <>
                        <span>·</span>
                        <span>
                          节点:{" "}
                          {nodeById.get(activeJob.node_id)?.name || activeJob.node_id}
                        </span>
                      </>
                    )}
                    <span>·</span>
                    <span>更新于 {formatRelativeTime(activeJob.updated_at)}</span>
                  </div>
                </div>

                {/* Operator Buttons */}
                <div className="flex flex-wrap items-center gap-2 shrink-0">
                  {activeJob.session_id && (
                    <Link
                      to={`/workspace?session=${encodeURIComponent(activeJob.session_id)}`}
                      className="inline-flex items-center gap-1.5 rounded-xl border border-indigo-200 dark:border-indigo-800/70 bg-indigo-50/70 dark:bg-indigo-950/40 px-3 py-1.5 text-xs font-semibold text-indigo-700 dark:text-indigo-300 hover:bg-indigo-100 dark:hover:bg-indigo-950/70 transition-colors"
                    >
                      <UiIcon name="external-link" size={13} />
                      <span>前往关联会话</span>
                    </Link>
                  )}

                  <button
                    type="button"
                    disabled={!canAccept || acceptMutation.isPending}
                    onClick={() => acceptMutation.mutate(activeJob.id)}
                    className="inline-flex items-center gap-1.5 rounded-xl bg-emerald-600 hover:bg-emerald-500 px-3 py-1.5 text-xs font-semibold text-white transition-colors disabled:opacity-40 disabled:pointer-events-none"
                  >
                    <UiIcon name="check-circle" size={14} />
                    <span>验收通过</span>
                  </button>

                  <button
                    type="button"
                    disabled={!canReject || rejectMutation.isPending}
                    onClick={() => setRejectOpen((v) => !v)}
                    className="inline-flex items-center gap-1.5 rounded-xl border border-rose-200 dark:border-rose-800/70 bg-rose-50 dark:bg-rose-950/40 px-3 py-1.5 text-xs font-semibold text-rose-700 dark:text-rose-300 hover:bg-rose-100 dark:hover:bg-rose-950/70 transition-colors disabled:opacity-40 disabled:pointer-events-none"
                  >
                    <UiIcon name="circle-x" size={14} />
                    <span>打回</span>
                  </button>

                  <button
                    type="button"
                    disabled={!canCancel || cancelMutation.isPending}
                    onClick={() => cancelMutation.mutate(activeJob.id)}
                    className="inline-flex items-center gap-1.5 rounded-xl border border-amber-200 dark:border-amber-800/70 bg-amber-50 dark:bg-amber-950/40 px-3 py-1.5 text-xs font-semibold text-amber-700 dark:text-amber-300 hover:bg-amber-100 dark:hover:bg-amber-950/70 transition-colors disabled:opacity-40 disabled:pointer-events-none"
                  >
                    <UiIcon name="square" size={13} />
                    <span>取消</span>
                  </button>

                  <button
                    type="button"
                    disabled={!canRetry || retryMutation.isPending}
                    onClick={() => retryMutation.mutate(activeJob.id)}
                    className="inline-flex items-center gap-1.5 rounded-xl border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-1.5 text-xs font-semibold text-zinc-700 dark:text-zinc-200 hover:bg-zinc-100 dark:hover:bg-zinc-800 transition-colors disabled:opacity-40 disabled:pointer-events-none"
                  >
                    <UiIcon name="refresh" size={13} />
                    <span>重试</span>
                  </button>
                </div>
              </div>

              <div className="flex flex-wrap gap-2">
                <Tag
                  tone={stateTone(activeJob.execution_state)}
                  label={`执行状态: ${activeJob.execution_state}`}
                />
                <Tag
                  tone={stateTone(activeJob.validation_state)}
                  label={`验证状态: ${activeJob.validation_state}`}
                />
                <Tag
                  tone={stateTone(activeJob.acceptance_state)}
                  label={`验收状态: ${activeJob.acceptance_state}`}
                />
              </div>

              {rejectOpen && (
                <div className="flex flex-col sm:flex-row items-stretch sm:items-center gap-2 rounded-xl border border-rose-200 dark:border-rose-800/60 bg-rose-50/70 dark:bg-rose-950/20 p-3">
                  <input
                    type="text"
                    value={rejectReason}
                    onChange={(e) => setRejectReason(e.target.value)}
                    placeholder="输入打回原因（可选）..."
                    className="flex-1 rounded-lg border border-rose-200 dark:border-rose-800 bg-white dark:bg-zinc-900 px-3 py-1.5 text-xs text-zinc-900 dark:text-zinc-100 focus:outline-none"
                  />
                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      disabled={rejectMutation.isPending}
                      onClick={() =>
                        rejectMutation.mutate({
                          id: activeJob.id,
                          reason: rejectReason.trim() || undefined,
                        })
                      }
                      className="rounded-lg bg-rose-600 hover:bg-rose-500 px-3 py-1.5 text-xs font-semibold text-white"
                    >
                      确认打回
                    </button>
                    <button
                      type="button"
                      onClick={() => setRejectOpen(false)}
                      className="rounded-lg border border-zinc-200 dark:border-zinc-700 px-3 py-1.5 text-xs text-zinc-600 dark:text-zinc-300"
                    >
                      取消
                    </button>
                  </div>
                </div>
              )}

              {actionError && (
                <div className="flex items-start gap-2 rounded-xl border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 px-3 py-2 text-xs text-rose-700 dark:text-rose-300">
                  <UiIcon name="alert-triangle" size={14} className="shrink-0 mt-0.5" />
                  <span>{actionError}</span>
                </div>
              )}

              {activeJob.error && (
                <div className="rounded-xl border border-rose-200 dark:border-rose-800/60 bg-rose-50/70 dark:bg-rose-950/25 px-3.5 py-2.5 text-xs text-rose-700 dark:text-rose-300 font-mono">
                  {activeJob.error}
                </div>
              )}
            </div>

            {/* Steps Timeline & Dependency Graph */}
            <div className="rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-4 sm:p-5 shadow-sm space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h3 className="text-xs font-bold text-zinc-900 dark:text-zinc-100 flex items-center gap-1.5">
                  <UiIcon name="git-branch" size={14} className="text-indigo-500" />
                  <span>执行步骤与依赖编排 ({activeSteps.length})</span>
                </h3>
                <div className="flex items-center gap-2">
                  {detailQuery.isFetching && (
                    <UiIcon
                      name="loader"
                      size={13}
                      className="animate-spin text-zinc-400"
                    />
                  )}
                  {activeSteps.length > 0 && (
                    <div className="inline-flex rounded-lg border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 p-0.5 text-[11px]">
                      <button
                        type="button"
                        onClick={() => setStepViewMode("dag")}
                        className={`inline-flex items-center gap-1 rounded-md px-2.5 py-1 font-medium transition-colors ${
                          stepViewMode === "dag"
                            ? "bg-indigo-600 text-white"
                            : "text-zinc-600 dark:text-zinc-400 hover:text-zinc-900 dark:hover:text-zinc-200"
                        }`}
                      >
                        <UiIcon name="git-branch" size={11} />
                        <span>DAG 拓扑图</span>
                      </button>
                      <button
                        type="button"
                        onClick={() => setStepViewMode("timeline")}
                        className={`inline-flex items-center gap-1 rounded-md px-2.5 py-1 font-medium transition-colors ${
                          stepViewMode === "timeline"
                            ? "bg-indigo-600 text-white"
                            : "text-zinc-600 dark:text-zinc-400 hover:text-zinc-900 dark:hover:text-zinc-200"
                        }`}
                      >
                        <UiIcon name="layers" size={11} />
                        <span>时间轴</span>
                      </button>
                    </div>
                  )}
                </div>
              </div>

              {activeSteps.length === 0 ? (
                <p className="text-xs text-zinc-400">暂无步骤记录</p>
              ) : stepViewMode === "dag" ? (
                <WorkflowDagGraph
                  steps={activeSteps}
                  nodes={nodes}
                  selectedStepId={selectedStepId}
                  onSelectStep={setSelectedStepId}
                />
              ) : (
                <AgentStepTimeline steps={timelineSteps} />
              )}

              {selectedStep && (
                <div
                  role="region"
                  aria-label="步骤详情"
                  className="rounded-xl border border-indigo-200 dark:border-indigo-800/70 bg-indigo-50/35 dark:bg-indigo-950/20 p-4 space-y-3"
                >
                  <div className="flex flex-wrap items-start justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-2 min-w-0">
                      <span className="text-xs font-bold text-zinc-900 dark:text-zinc-100">
                        {selectedStep.step_key && selectedStep.name && selectedStep.name !== selectedStep.step_key
                          ? `${selectedStep.step_key} · ${selectedStep.name}`
                          : selectedStep.name || selectedStep.step_key || `Step #${selectedStep.step_index + 1}`}
                      </span>
                      <Tag size="sm" tone={stateTone(selectedStep.status)} label={selectedStep.status} />
                      {selectedStep.engine && (
                        <Tag size="sm" tone="sky" label={formatEngine(selectedStep.engine)} />
                      )}
                    </div>
                    <button
                      type="button"
                      onClick={() => setSelectedStepId(null)}
                      aria-label="关闭步骤详情"
                      className="rounded-lg p-1 text-zinc-400 hover:bg-zinc-200/70 dark:hover:bg-zinc-800 hover:text-zinc-700 dark:hover:text-zinc-200"
                    >
                      <UiIcon name="x" size={14} />
                    </button>
                  </div>

                  <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px] text-zinc-600 dark:text-zinc-300 font-mono">
                    <span>
                      节点:{" "}
                      {selectedStep.node_id
                        ? nodeById.get(selectedStep.node_id)?.name || selectedStep.node_id
                        : "默认"}
                    </span>
                    {selectedStep.command_id && (
                      <span>command_id: {selectedStep.command_id}</span>
                    )}
                    {formatDuration(selectedStep.started_at, selectedStep.finished_at) && (
                      <span>
                        耗时: {formatDuration(selectedStep.started_at, selectedStep.finished_at)}
                      </span>
                    )}
                  </div>

                  {selectedStep.prompt && (
                    <div className="space-y-1">
                      <div className="text-[11px] font-semibold text-zinc-500 dark:text-zinc-400">
                        Prompt
                      </div>
                      <pre className="max-h-36 overflow-auto whitespace-pre-wrap break-words rounded-lg border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-2.5 font-mono text-[11px] text-zinc-800 dark:text-zinc-200">
                        {selectedStep.prompt}
                      </pre>
                    </div>
                  )}

                  {selectedStep.output !== undefined && selectedStep.output !== null && (
                    <div className="space-y-1">
                      <div className="text-[11px] font-semibold text-zinc-500 dark:text-zinc-400">
                        Output
                      </div>
                      <pre className="max-h-48 overflow-auto whitespace-pre-wrap break-words rounded-lg border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-2.5 font-mono text-[11px] text-zinc-800 dark:text-zinc-200">
                        {typeof selectedStep.output === "string"
                          ? selectedStep.output
                          : JSON.stringify(selectedStep.output, null, 2)}
                      </pre>
                    </div>
                  )}

                  {selectedStep.error && (
                    <div className="space-y-1">
                      <div className="text-[11px] font-semibold text-rose-600 dark:text-rose-400">
                        Error
                      </div>
                      <pre className="max-h-36 overflow-auto whitespace-pre-wrap break-words rounded-lg border border-rose-200 dark:border-rose-800/70 bg-rose-50 dark:bg-rose-950/40 p-2.5 font-mono text-[11px] text-rose-700 dark:text-rose-300">
                        {selectedStep.error}
                      </pre>
                    </div>
                  )}
                </div>
              )}
            </div>

            {/* Live Execution Log Console */}
            <div className="space-y-2">
              <div className="flex flex-wrap items-center justify-between gap-2 px-1">
                <div className="flex items-center gap-2">
                  <h3 className="text-xs font-bold text-zinc-900 dark:text-zinc-100 flex items-center gap-1.5">
                    <UiIcon name="terminal" size={14} className="text-indigo-500" />
                    <span>实时步骤执行日志</span>
                  </h3>
                  {logsQuery.isFetching && (
                    <UiIcon name="loader" size={12} className="animate-spin text-zinc-400" />
                  )}
                </div>
                <div className="flex flex-wrap items-center gap-1.5">
                  <button
                    type="button"
                    onClick={() => setSelectedStepId(null)}
                    className={`rounded-full px-2.5 py-0.5 text-[11px] font-medium border transition-colors ${
                      !selectedStepId
                        ? "border-indigo-500 bg-indigo-50 dark:bg-indigo-950/50 text-indigo-700 dark:text-indigo-300"
                        : "border-zinc-200 dark:border-zinc-700 text-zinc-500 dark:text-zinc-400 hover:border-zinc-300"
                    }`}
                  >
                    全部步骤
                  </button>
                  {selectedStep && (
                    <span className="inline-flex items-center gap-1 rounded-full border border-indigo-500 bg-indigo-600 px-2.5 py-0.5 text-[11px] font-medium text-white">
                      <span>
                        仅看:{" "}
                        {selectedStep.step_key ||
                          selectedStep.name ||
                          `Step #${selectedStep.step_index + 1}`}
                      </span>
                      <button
                        type="button"
                        onClick={() => setSelectedStepId(null)}
                        aria-label="显示全部步骤日志"
                        className="rounded-full hover:bg-indigo-500 p-0.5"
                      >
                        <UiIcon name="x" size={10} />
                      </button>
                    </span>
                  )}
                </div>
              </div>
              <LiveTailLogConsole
                lines={logLines}
                sources={logSources}
                liveTail={activeJob.status === "running"}
                searchPlaceholder="搜索步骤输出或错误日志..."
              />
            </div>

            {/* Changed Files & Artifacts */}
            <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
              <ChangedFilesList
                title="变更文件与产物列表"
                files={changedFiles}
                onFileClick={(file) => {
                  const matched = jobArtifacts.find((a) => a.name === file.path);
                  if (matched) {
                    previewMutation.mutate(matched);
                  }
                }}
              />

              <div className="rounded-xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-4 space-y-3">
                <div className="flex items-center justify-between gap-2">
                  <h3 className="text-sm font-bold text-zinc-900 dark:text-zinc-50 flex items-center gap-1.5">
                    <UiIcon name="paperclip" size={14} className="text-indigo-500" />
                    <span>工作流产物 ({jobArtifacts.length})</span>
                  </h3>
                  <input
                    ref={fileInputRef}
                    type="file"
                    className="hidden"
                    onChange={handleFileInput}
                  />
                  <button
                    type="button"
                    disabled={uploadMutation.isPending}
                    onClick={() => fileInputRef.current?.click()}
                    className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-800 px-2.5 py-1 text-xs font-medium text-zinc-700 dark:text-zinc-200 hover:bg-zinc-100 dark:hover:bg-zinc-700 disabled:opacity-50"
                  >
                    {uploadMutation.isPending ? (
                      <UiIcon name="loader" size={12} className="animate-spin" />
                    ) : (
                      <UiIcon name="upload" size={12} />
                    )}
                    <span>上传产物</span>
                  </button>
                </div>

                {jobArtifacts.length === 0 ? (
                  <div className="rounded-lg border border-dashed border-zinc-200 dark:border-zinc-800 py-6 text-center text-xs text-zinc-400">
                    暂无关联产物，可点击右上角上传或等待步骤产出
                  </div>
                ) : (
                  <ul className="divide-y divide-zinc-100 dark:divide-zinc-800">
                    {jobArtifacts.map((art) => (
                      <li
                        key={art.id}
                        className="flex items-center justify-between gap-2 py-2"
                      >
                        <div className="min-w-0">
                          <div className="truncate text-xs font-medium text-zinc-800 dark:text-zinc-200 font-mono">
                            {art.name}
                          </div>
                          <div className="text-[10.5px] text-zinc-400">
                            {art.mime_type} · {formatBytes(art.size_bytes)}
                          </div>
                        </div>
                        <div className="flex items-center gap-1.5 shrink-0">
                          <button
                            type="button"
                            onClick={() => previewMutation.mutate(art)}
                            disabled={previewMutation.isPending}
                            className="inline-flex items-center gap-1 rounded-md border border-zinc-200 dark:border-zinc-700 px-2 py-1 text-[11px] font-medium text-zinc-700 dark:text-zinc-200 hover:bg-zinc-100 dark:hover:bg-zinc-800"
                          >
                            <UiIcon name="eye" size={12} />
                            <span>预览</span>
                          </button>
                          <a
                            href={api.artifactDownloadUrl(art.id)}
                            download={art.name}
                            className="inline-flex items-center gap-1 rounded-md border border-zinc-200 dark:border-zinc-700 px-2 py-1 text-[11px] font-medium text-indigo-600 dark:text-indigo-400 hover:bg-indigo-50 dark:hover:bg-indigo-950/40"
                          >
                            <UiIcon name="external-link" size={12} />
                            <span>下载</span>
                          </a>
                        </div>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            </div>
          </div>
        )}
        </div>
      </section>

      <CreateWorkflowModal
        isOpen={createOpen}
        nodes={nodes}
        onClose={() => setCreateOpen(false)}
        onCreated={(id) => {
          setSelectedJobId(id);
          refreshJob(id);
        }}
      />

      <ArtifactCanvas
        isOpen={Boolean(previewCanvas)}
        title={previewCanvas?.title}
        code={previewCanvas?.code ?? ""}
        language={previewCanvas?.language}
        onClose={() => setPreviewCanvas(null)}
      />
    </div>
  );
};

export default WorkflowsPage;
