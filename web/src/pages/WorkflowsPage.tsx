import React, { useEffect, useMemo, useState } from "react";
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
import { EmptyState } from "../components/ui/EmptyState";
import LiveTailLogConsole, { type TailLogLine } from "../components/ui/LiveTailLogConsole";
import { SearchInput } from "../components/ui/SearchInput";
import StatusCountTabs from "../components/ui/StatusCountTabs";
import { StatusIndicator } from "../components/ui/StatusIndicator";
import { Tag } from "../components/ui/Tag";
import { UiIcon } from "../components/ui/UiIcon";
import { CreateWorkflowModal } from "../components/workflows/CreateWorkflowModal";
import { WorkflowArtifactsSection } from "../components/workflows/WorkflowArtifactsSection";
import { WorkflowDagGraph } from "../components/workflows/WorkflowDagGraph";
import { filterWorkflowJobs } from "../components/workflows/workflowFilter";
import { WorkflowStepInspector } from "../components/workflows/WorkflowStepInspector";
import {
  buildWorkflowCloneDraft,
  extractChangedFiles,
  extractStepLogLines,
  formatDuration,
  inferArtifactLanguage,
  mapJobStatusIndicator,
  mapStepStatus,
  stateTone,
  type JobFilterTab,
  type WorkflowCloneDraft,
} from "../components/workflows/workflowHelpers";
import { formatEngine, formatRelativeTime } from "../utils/format";

export const WorkflowsPage: React.FC = () => {
  const queryClient = useQueryClient();

  const [filterTab, setFilterTab] = useState<JobFilterTab>("all");
  const [jobQuery, setJobQuery] = useState("");
  const [selectedJobId, setSelectedJobId] = useState<string | null>(null);
  const [stepViewMode, setStepViewMode] = useState<"dag" | "timeline">("dag");
  const [selectedStepId, setSelectedStepId] = useState<string | null>(null);
  const [liveStepLogs, setLiveStepLogs] = useState<WorkflowStepLog[]>([]);
  const [mobileListOpen, setMobileListOpen] = useState(false);
  const [createOpen, setCreateOpen] = useState(false);
  const [cloneDraft, setCloneDraft] = useState<WorkflowCloneDraft | null>(null);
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
    const byTab =
      filterTab === "running"
        ? jobs.filter((j) => j.status === "running" || j.status === "pending")
        : filterTab === "pending_accept"
          ? jobs.filter(
              (j) =>
                j.execution_state === "succeeded" &&
                j.acceptance_state === "pending"
            )
          : filterTab === "failed"
            ? jobs.filter(
                (j) =>
                  j.status === "failed" ||
                  j.status === "rejected" ||
                  j.status === "cancelled"
              )
            : jobs;
    return filterWorkflowJobs(byTab, jobQuery);
  }, [jobs, filterTab, jobQuery]);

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
            onClick={() => {
              setCloneDraft(null);
              setCreateOpen(true);
            }}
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

      <div className="px-3 py-2 space-y-2 border-b border-zinc-100 dark:border-zinc-800 shrink-0">
        <SearchInput
          value={jobQuery}
          onChange={setJobQuery}
          onClear={() => setJobQuery("")}
          placeholder="搜索任务标题、ID 或步骤..."
        />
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

                  <button
                    type="button"
                    disabled={detailQuery.isLoading}
                    aria-label="克隆工作流任务"
                    title="基于此任务配置克隆并编辑后重新运行"
                    onClick={() => {
                      setCloneDraft(buildWorkflowCloneDraft(activeJob, activeSteps));
                      setCreateOpen(true);
                    }}
                    className="inline-flex items-center gap-1.5 rounded-xl border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-1.5 text-xs font-semibold text-zinc-700 dark:text-zinc-200 hover:bg-zinc-100 dark:hover:bg-zinc-800 disabled:opacity-45 transition-colors"
                  >
                    <UiIcon name="copy" size={13} />
                    <span>克隆重建</span>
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
                <WorkflowStepInspector
                  step={selectedStep}
                  statusTone={stateTone(selectedStep.status)}
                  nodeName={
                    selectedStep.node_id
                      ? nodeById.get(selectedStep.node_id)?.name || selectedStep.node_id
                      : "默认"
                  }
                  duration={formatDuration(selectedStep.started_at, selectedStep.finished_at)}
                  onClose={() => setSelectedStepId(null)}
                />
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
            <WorkflowArtifactsSection
              changedFiles={changedFiles}
              artifacts={jobArtifacts}
              uploadPending={uploadMutation.isPending}
              previewPending={previewMutation.isPending}
              onUploadFile={(file) => {
                if (!activeJob) return;
                uploadMutation.mutate({ file, jobId: activeJob.id });
              }}
              onPreviewArtifact={(art) => previewMutation.mutate(art)}
            />
          </div>
        )}
        </div>
      </section>

      <CreateWorkflowModal
        isOpen={createOpen}
        nodes={nodes}
        initialDraft={cloneDraft}
        onClose={() => {
          setCreateOpen(false);
          setCloneDraft(null);
        }}
        onCreated={(id) => {
          setCloneDraft(null);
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
