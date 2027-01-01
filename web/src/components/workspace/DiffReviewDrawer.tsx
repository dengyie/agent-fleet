import React, { useEffect, useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import type {
  DiffFileStat,
  ReviewComment,
  TurnPlanItem,
  TurnResult,
  TurnSubagentItem,
  TurnTestSummary,
} from "../../api/types";
import { parseUnifiedDiff } from "../../utils/diffParser";
import { formatRelativeTime } from "../../utils/format";
import { AgentTaskChecklist } from "../ui/AgentTaskChecklist";
import { CommentThread, type CommentItem } from "../ui/CommentThread";
import { ConfirmDialog } from "../ui/ConfirmDialog";
import { DiffViewer } from "../ui/DiffViewer";
import { EmptyState } from "../ui/EmptyState";
import { Tabs } from "../ui/Tabs";
import { Tag, type TagTone } from "../ui/Tag";
import { UiIcon } from "../ui/UiIcon";
import {
  buildDiffPatchFilename,
  normalizeDiffPatchContent,
} from "./diffExport";
import { GitWorkbenchPanel } from "./GitWorkbenchPanel";

export interface DiffReviewDrawerProps {
  sessionId: string;
  currentUsername: string;
  isOpen: boolean;
  onClose: () => void;
}

function parseJsonField<T>(primary: unknown, fallback: unknown): T | null {
  const raw = primary ?? fallback;
  if (raw === undefined || raw === null) return null;
  if (typeof raw === "string") {
    const trimmed = raw.trim();
    if (!trimmed) return null;
    try {
      return JSON.parse(trimmed) as T;
    } catch {
      return null;
    }
  }
  return raw as T;
}

function parseTurnPlan(turn?: TurnResult | null): TurnPlanItem[] {
  if (!turn) return [];
  const parsed = parseJsonField<unknown[]>(turn.plan, turn.plan_json);
  if (!Array.isArray(parsed)) return [];
  return parsed
    .filter((item): item is Record<string, unknown> => Boolean(item) && typeof item === "object")
    .map((item, idx) => ({
      id: typeof item.id === "string" && item.id ? item.id : `plan-${idx + 1}`,
      label: typeof item.label === "string" ? item.label : "",
      status: typeof item.status === "string" && item.status ? item.status : "pending",
    }))
    .filter((item) => item.label.length > 0);
}

function parseTurnTestSummary(turn?: TurnResult | null): TurnTestSummary | null {
  if (!turn) return null;
  const parsed = parseJsonField<Record<string, unknown>>(
    turn.test_summary,
    turn.test_summary_json
  );
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return null;
  const status = typeof parsed.status === "string" ? parsed.status : "";
  const passed = typeof parsed.passed === "number" ? parsed.passed : 0;
  const failed = typeof parsed.failed === "number" ? parsed.failed : 0;
  const skipped = typeof parsed.skipped === "number" ? parsed.skipped : 0;
  const command = typeof parsed.command === "string" ? parsed.command : undefined;
  if (!status && !command && passed === 0 && failed === 0 && skipped === 0) return null;
  return { command, passed, failed, skipped, status: status || "unknown" };
}

function parseTurnSubagents(turn?: TurnResult | null): TurnSubagentItem[] {
  if (!turn) return [];
  const parsed = parseJsonField<unknown[]>(turn.subagents, turn.subagents_json);
  if (!Array.isArray(parsed)) return [];
  return parsed
    .filter((item): item is Record<string, unknown> => Boolean(item) && typeof item === "object")
    .map((item, idx) => ({
      id: typeof item.id === "string" && item.id ? item.id : `sub-${idx + 1}`,
      name: typeof item.name === "string" ? item.name : "",
      role: typeof item.role === "string" ? item.role : undefined,
      status: typeof item.status === "string" && item.status ? item.status : "unknown",
      summary: typeof item.summary === "string" ? item.summary : undefined,
    }))
    .filter((item) => item.name.length > 0);
}

function formatCaptureState(state?: string): { label: string; tone: TagTone } {
  switch ((state || "unknown").toLowerCase()) {
    case "complete":
      return { label: "完整采集", tone: "emerald" };
    case "partial":
      return { label: "部分采集", tone: "amber" };
    case "truncated":
      return { label: "已截断", tone: "amber" };
    case "no_git_repo":
      return { label: "非 Git 目录", tone: "neutral" };
    case "unknown":
    default:
      return { label: "未知", tone: "neutral" };
  }
}

function formatTurnKind(turnIndex: number): string {
  return turnIndex <= 1 ? "初始轮次" : "续聊轮次";
}

function parseDiffStats(turn?: TurnResult | null): DiffFileStat[] {
  if (!turn) return [];
  const raw = turn.diff_stat ?? turn.diff_stat_json;
  if (Array.isArray(raw)) return raw as DiffFileStat[];
  if (typeof raw === "string") {
    try {
      const parsed = JSON.parse(raw);
      return Array.isArray(parsed) ? (parsed as DiffFileStat[]) : [];
    } catch {
      return [];
    }
  }
  return [];
}

export const DiffReviewDrawer: React.FC<DiffReviewDrawerProps> = ({
  sessionId,
  currentUsername,
  isOpen,
  onClose,
}) => {
  const queryClient = useQueryClient();
  const [activeTab, setActiveTab] = useState<"diff" | "git">("diff");
  const [selectedTurnId, setSelectedTurnId] = useState<string>("");
  const [filePath, setFilePath] = useState<string>("");
  const [lineStart, setLineStart] = useState<string>("1");
  const [actionNotice, setActionNotice] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [revertConfirmOpen, setRevertConfirmOpen] = useState(false);
  const [copiedPatch, setCopiedPatch] = useState(false);

  const turnsQuery = useQuery({
    queryKey: ["session-turns", sessionId],
    queryFn: () => api.listTurns(sessionId),
    enabled: isOpen && Boolean(sessionId),
  });

  const commentsQuery = useQuery({
    queryKey: ["session-comments", sessionId],
    queryFn: () => api.listComments(sessionId),
    enabled: isOpen && Boolean(sessionId),
  });

  const turns = useMemo(() => turnsQuery.data?.turns ?? [], [turnsQuery.data?.turns]);
  const comments = useMemo(
    () => commentsQuery.data?.comments ?? [],
    [commentsQuery.data?.comments]
  );

  useEffect(() => {
    setSelectedTurnId("");
    setFilePath("");
    setActionNotice(null);
    setActionError(null);
  }, [sessionId]);

  useEffect(() => {
    if (turns.length === 0) return;
    if (!selectedTurnId || !turns.some((t) => t.id === selectedTurnId)) {
      setSelectedTurnId(turns[0].id);
    }
  }, [turns, selectedTurnId]);

  const activeTurn = useMemo(
    () => turns.find((t) => t.id === selectedTurnId) ?? turns[0] ?? null,
    [turns, selectedTurnId]
  );

  const parsedFiles = useMemo(
    () => parseUnifiedDiff(activeTurn?.diff_patch),
    [activeTurn?.diff_patch]
  );

  const normalizedPatch = useMemo(
    () => normalizeDiffPatchContent(activeTurn?.diff_patch),
    [activeTurn?.diff_patch]
  );

  const handleDownloadPatch = () => {
    if (!normalizedPatch) return;
    const blob = new Blob([normalizedPatch], { type: "text/x-diff;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = buildDiffPatchFilename(sessionId, activeTurn?.turn_index);
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
  };

  const handleCopyPatch = async () => {
    if (!normalizedPatch) return;
    try {
      await navigator.clipboard.writeText(normalizedPatch);
      setCopiedPatch(true);
      window.setTimeout(() => setCopiedPatch(false), 1800);
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "复制补丁失败");
    }
  };

  const diffStats = useMemo(() => parseDiffStats(activeTurn), [activeTurn]);
  const turnPlan = useMemo(() => parseTurnPlan(activeTurn), [activeTurn]);
  const turnTestSummary = useMemo(() => parseTurnTestSummary(activeTurn), [activeTurn]);
  const turnSubagents = useMemo(() => parseTurnSubagents(activeTurn), [activeTurn]);

  const candidateFiles = useMemo(() => {
    const names = new Set<string>();
    for (const f of parsedFiles) {
      if (f.filename) names.add(f.filename);
    }
    for (const s of diffStats) {
      if (s.path) names.add(s.path);
    }
    return Array.from(names);
  }, [parsedFiles, diffStats]);

  useEffect(() => {
    if (candidateFiles.length > 0 && !candidateFiles.includes(filePath)) {
      setFilePath(candidateFiles[0]);
    }
  }, [candidateFiles, filePath]);

  const createCommentMutation = useMutation({
    mutationFn: (text: string) => {
      const parsedLine = Math.max(1, Number.parseInt(lineStart, 10) || 1);
      return api.createComment(sessionId, {
        turn_id: activeTurn?.id,
        file_path: filePath.trim() || "workspace",
        line_start: parsedLine,
        line_end: parsedLine,
        body: text,
      });
    },
    onSuccess: () => {
      setActionError(null);
      void queryClient.invalidateQueries({ queryKey: ["session-comments", sessionId] });
    },
    onError: (err) => {
      setActionError(err instanceof Error ? err.message : "添加评审评论失败");
    },
  });

  const updateCommentMutation = useMutation({
    mutationFn: ({ commentId, status }: { commentId: string; status: string }) =>
      api.updateComment(sessionId, commentId, status),
    onSuccess: () => {
      setActionError(null);
      void queryClient.invalidateQueries({ queryKey: ["session-comments", sessionId] });
    },
    onError: (err) => {
      setActionError(err instanceof Error ? err.message : "更新评论状态失败");
    },
  });

  const sendToQueueMutation = useMutation({
    mutationFn: (openIds: string[]) => api.sendCommentsToQueue(sessionId, openIds),
    onSuccess: () => {
      setActionError(null);
      setActionNotice("已将未解决的评审意见送入 Prompt Queue");
      void queryClient.invalidateQueries({ queryKey: ["session-comments", sessionId] });
      void queryClient.invalidateQueries({ queryKey: ["session-queue", sessionId] });
      void queryClient.invalidateQueries({ queryKey: ["session-directory"] });
      void queryClient.invalidateQueries({ queryKey: ["session-events", sessionId] });
    },
    onError: (err) => {
      setActionError(err instanceof Error ? err.message : "送入队列失败");
    },
  });

  const revertTurnMutation = useMutation({
    mutationFn: (turnId: string) => api.revertSessionTurn(sessionId, turnId, true),
    onSuccess: (res) => {
      setRevertConfirmOpen(false);
      setActionError(null);
      setActionNotice(
        `已回滚工作区至 ${res.reverted_to_ref}${
          res.safety_backup_ref ? ` · 安全备份: ${res.safety_backup_ref}` : ""
        }`
      );
      void queryClient.invalidateQueries({ queryKey: ["session-turns", sessionId] });
      void queryClient.invalidateQueries({ queryKey: ["session-git-status", sessionId] });
    },
    onError: (err) => {
      setRevertConfirmOpen(false);
      setActionError(err instanceof Error ? err.message : "回滚 Checkpoint 失败");
    },
  });

  const openCommentIds = useMemo(
    () =>
      comments
        .filter((c) => c.status === "open" && (!activeTurn || !c.turn_id || c.turn_id === activeTurn.id))
        .map((c) => c.id),
    [comments, activeTurn]
  );

  const commentById = useMemo(() => {
    const map = new Map<string, ReviewComment>();
    for (const c of comments) map.set(c.id, c);
    return map;
  }, [comments]);

  const threadItems = useMemo<CommentItem[]>(() => {
    const filtered = activeTurn
      ? comments.filter((c) => !c.turn_id || c.turn_id === activeTurn.id)
      : comments;
    return filtered.map((c) => ({
      id: c.id,
      author: c.created_by || currentUsername || "Reviewer",
      text: `[${c.file_path}:L${c.line_start}${c.line_end > c.line_start ? `-${c.line_end}` : ""}] ${
        c.status === "sent" ? "(已入队) " : ""
      }${c.body}`,
      time: formatRelativeTime(c.created_at),
      resolved: c.status === "resolved" || c.status === "sent",
    }));
  }, [comments, activeTurn, currentUsername]);

  if (!isOpen) return null;

  return (
    <>
    <div
      className="fixed inset-0 z-30 bg-black/30 xl:hidden"
      onClick={onClose}
      aria-hidden="true"
    />
    <aside
      aria-label="Diff 与代码评审"
      className="fixed inset-y-0 right-0 z-40 flex h-full w-[min(92vw,480px)] shrink-0 flex-col border-l border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 shadow-2xl xl:static xl:z-auto xl:w-[440px] 2xl:w-[480px] xl:shadow-none"
    >
      {/* Header */}
      <div className="flex items-center justify-between gap-2 border-b border-zinc-200 dark:border-zinc-800 px-4 py-3 shrink-0">
        <div className="flex items-center gap-2 min-w-0">
          <UiIcon name="git-branch" size={15} className="text-indigo-500 shrink-0" />
          <h2 className="text-xs font-bold text-zinc-900 dark:text-zinc-100 truncate">
            Turn Diff & 代码评审
          </h2>
          {openCommentIds.length > 0 && (
            <Tag label={`${openCommentIds.length} 待处理`} tone="amber" size="sm" />
          )}
        </div>
        <button
          type="button"
          onClick={onClose}
          aria-label="关闭 Diff 抽屉"
          className="rounded-lg p-1 text-zinc-400 hover:bg-zinc-100 dark:hover:bg-zinc-800 hover:text-zinc-700 dark:hover:text-zinc-200"
        >
          <UiIcon name="x" size={15} />
        </button>
      </div>

      {/* Drawer Tabs: 差异评审 vs Git 工作台 */}
      <div className="border-b border-zinc-200 dark:border-zinc-800 px-4 pt-1 shrink-0 bg-zinc-50/40 dark:bg-zinc-950/30">
        <Tabs
          activeId={activeTab}
          onChange={(id) => setActiveTab(id === "git" ? "git" : "diff")}
          ariaLabel="Diff 与 Git 工作台切换"
          tabs={[
            { id: "diff", label: "差异评审", icon: "code" },
            { id: "git", label: "Git 工作台", icon: "git-branch" },
          ]}
        />
      </div>

      {activeTab === "git" ? (
        <div className="flex-1 overflow-y-auto px-4 py-3">
          <GitWorkbenchPanel
            sessionId={sessionId}
            isActive={isOpen && activeTab === "git"}
          />
        </div>
      ) : (
        <>
      {/* Turn Selector */}
      <div className="border-b border-zinc-100 dark:border-zinc-800 px-4 py-2.5 space-y-2 shrink-0 bg-zinc-50/60 dark:bg-zinc-950/40">
        <div className="flex items-center gap-2">
          <label
            htmlFor="turn-select"
            className="text-[11px] font-medium text-zinc-500 dark:text-zinc-400 shrink-0"
          >
            轮次
          </label>
          <select
            id="turn-select"
            value={activeTurn?.id ?? ""}
            onChange={(e) => setSelectedTurnId(e.target.value)}
            disabled={turns.length === 0}
            className="flex-1 min-w-0 rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1.5 text-xs text-zinc-800 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
          >
            {turns.length === 0 ? (
              <option value="">暂无 Turn 记录</option>
            ) : (
              turns.map((t) => (
                <option key={t.id} value={t.id}>
                  Turn #{t.turn_index} · {formatTurnKind(t.turn_index)} · {t.status}
                  {t.cost_usd > 0 ? ` · $${t.cost_usd.toFixed(4)}` : ""}
                </option>
              ))
            )}
          </select>
        </div>

        {activeTurn && (() => {
          const captureInfo = formatCaptureState(activeTurn.capture_state);
          return (
            <div className="space-y-1.5">
              <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-zinc-500 dark:text-zinc-400">
                <Tag
                  size="sm"
                  tone={activeTurn.turn_index <= 1 ? "indigo" : "sky"}
                  label={`Turn #${activeTurn.turn_index} · ${formatTurnKind(activeTurn.turn_index)}`}
                />
                <Tag size="sm" tone={captureInfo.tone} label={`采集: ${captureInfo.label}`} />
                {activeTurn.model && (
                  <Tag size="sm" tone="sky" icon="cpu" label={activeTurn.model} />
                )}
                {typeof activeTurn.account_slot === "number" && activeTurn.account_slot > 0 && (
                  <Tag size="sm" tone="indigo" label={`#${activeTurn.account_slot}`} />
                )}
                {activeTurn.checkpoint_ref && (
                  <Tag
                    size="sm"
                    tone="emerald"
                    icon="git-branch"
                    label={`Checkpoint: ${activeTurn.checkpoint_ref}`}
                  />
                )}
              </div>
              <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-zinc-500 dark:text-zinc-400">
                <div className="flex flex-wrap items-center gap-2 min-w-0">
                  <span className="font-mono">
                    tokens: {activeTurn.tokens_in} in / {activeTurn.tokens_out} out
                  </span>
                  {activeTurn.cost_usd > 0 && (
                    <span className="font-mono text-emerald-600 dark:text-emerald-400">
                      ${activeTurn.cost_usd.toFixed(4)}
                    </span>
                  )}
                  {activeTurn.summary && (
                    <span className="truncate max-w-full text-zinc-600 dark:text-zinc-300">
                      · {activeTurn.summary}
                    </span>
                  )}
                </div>
                <div className="flex flex-wrap items-center gap-1.5">
                  {normalizedPatch && (
                    <>
                      <button
                        type="button"
                        onClick={() => void handleCopyPatch()}
                        aria-label="复制补丁内容"
                        className="shrink-0 inline-flex items-center gap-1 rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2 py-1 text-[11px] font-medium text-zinc-700 dark:text-zinc-200 hover:bg-zinc-50 dark:hover:bg-zinc-800"
                      >
                        <UiIcon name={copiedPatch ? "check" : "copy"} size={11} />
                        <span>{copiedPatch ? "已复制" : "复制 Patch"}</span>
                      </button>
                      <button
                        type="button"
                        onClick={handleDownloadPatch}
                        aria-label="下载补丁文件"
                        className="shrink-0 inline-flex items-center gap-1 rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2 py-1 text-[11px] font-medium text-zinc-700 dark:text-zinc-200 hover:bg-zinc-50 dark:hover:bg-zinc-800"
                      >
                        <UiIcon name="download" size={11} />
                        <span>下载 .patch</span>
                      </button>
                    </>
                  )}
                  {activeTurn.checkpoint_ref && (
                    <button
                      type="button"
                      disabled={revertTurnMutation.isPending}
                      onClick={() => setRevertConfirmOpen(true)}
                      className="shrink-0 inline-flex items-center gap-1 rounded-lg border border-amber-300 dark:border-amber-800/70 bg-amber-50 dark:bg-amber-950/40 px-2 py-1 text-[11px] font-semibold text-amber-800 dark:text-amber-200 hover:bg-amber-100 dark:hover:bg-amber-900/50 disabled:opacity-45"
                    >
                      <UiIcon name="refresh" size={11} />
                      <span>回滚到此轮</span>
                    </button>
                  )}
                </div>
              </div>
            </div>
          );
        })()}
      </div>

      {/* Scrollable Body: Diff + Comments */}
      <div className="flex-1 overflow-y-auto px-4 py-3 space-y-4">
        {turnsQuery.isLoading ? (
          <div className="flex items-center justify-center gap-2 py-8 text-xs text-zinc-400">
            <UiIcon name="loader" size={14} className="animate-spin" />
            <span>加载 Turn Diff...</span>
          </div>
        ) : !activeTurn ? (
          <EmptyState
            icon="git-branch"
            title="暂无 Turn 变更"
            description="当 Agent 完成一轮任务后，此处将展示该轮次的代码 Diff 与变更统计。"
          />
        ) : parsedFiles.length > 0 ? (
          <DiffViewer
            files={parsedFiles}
            onSelectLine={(file, lineNo) => {
              setFilePath(file);
              setLineStart(String(lineNo));
              setActionNotice(`已定位批注行: ${file}:L${lineNo}`);
            }}
          />
        ) : diffStats.length > 0 ? (
          <div className="rounded-xl border border-zinc-200 dark:border-zinc-800 divide-y divide-zinc-100 dark:divide-zinc-800">
            {diffStats.map((st) => (
              <div
                key={st.path}
                className="flex items-center justify-between gap-2 px-3 py-2 text-xs font-mono"
              >
                <span className="truncate text-zinc-700 dark:text-zinc-300">{st.path}</span>
                <span className="shrink-0 space-x-2">
                  <span className="text-emerald-600 dark:text-emerald-400">+{st.additions}</span>
                  <span className="text-rose-600 dark:text-rose-400">-{st.deletions}</span>
                </span>
              </div>
            ))}
          </div>
        ) : (
          <div className="rounded-xl border border-dashed border-zinc-200 dark:border-zinc-800 p-4 text-center text-xs text-zinc-400">
            Turn #{activeTurn.turn_index} 无代码 Diff 变更
          </div>
        )}

        {/* Turn Plan Checklist (only when present) */}
        {turnPlan.length > 0 && (
          <AgentTaskChecklist title="本轮执行计划" items={turnPlan} />
        )}

        {/* Turn Test Summary (only when present) */}
        {turnTestSummary && (() => {
          const st = turnTestSummary.status.toLowerCase();
          const testTone: TagTone =
            st === "passed" || st === "pass" || st === "succeeded"
              ? "emerald"
              : st === "failed" || st === "fail" || st === "error"
                ? "rose"
                : "amber";
          return (
            <div className="rounded-xl border border-zinc-200 dark:border-zinc-800 bg-zinc-50/70 dark:bg-zinc-950/40 p-3 space-y-1.5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-zinc-800 dark:text-zinc-200">
                  <UiIcon name="terminal" size={13} className="text-indigo-500" />
                  <span>测试验证摘要</span>
                </span>
                <Tag size="sm" tone={testTone} label={turnTestSummary.status} />
              </div>
              <div className="flex flex-wrap items-center gap-1.5">
                <Tag size="sm" tone="emerald" label={`通过 ${turnTestSummary.passed}`} />
                <Tag
                  size="sm"
                  tone={turnTestSummary.failed > 0 ? "rose" : "neutral"}
                  label={`失败 ${turnTestSummary.failed}`}
                />
                {turnTestSummary.skipped > 0 && (
                  <Tag size="sm" tone="amber" label={`跳过 ${turnTestSummary.skipped}`} />
                )}
              </div>
              {turnTestSummary.command && (
                <div className="font-mono text-[10.5px] text-zinc-500 dark:text-zinc-400 truncate" title={turnTestSummary.command}>
                  $ {turnTestSummary.command}
                </div>
              )}
            </div>
          );
        })()}

        {/* Turn Subagents (only when present) */}
        {turnSubagents.length > 0 && (
          <div className="rounded-xl border border-zinc-200 dark:border-zinc-800 bg-zinc-50/70 dark:bg-zinc-950/40 p-3 space-y-2">
            <div className="flex items-center gap-1.5 text-xs font-semibold text-zinc-800 dark:text-zinc-200">
              <UiIcon name="users" size={13} className="text-indigo-500" />
              <span>子任务 / Subagents ({turnSubagents.length})</span>
            </div>
            <div className="flex flex-wrap gap-1.5">
              {turnSubagents.map((sub) => {
                const st = sub.status.toLowerCase();
                const tone: TagTone =
                  st === "completed" || st === "done" || st === "succeeded"
                    ? "emerald"
                    : st === "failed" || st === "error"
                      ? "rose"
                      : st === "running" || st === "active"
                        ? "indigo"
                        : "neutral";
                return (
                  <Tag
                    key={sub.id}
                    size="sm"
                    tone={tone}
                    icon="users"
                    label={`${sub.name}${sub.role ? ` (${sub.role})` : ""} · ${sub.status}`}
                  />
                );
              })}
            </div>
          </div>
        )}

        {/* Review Comments Section */}
        <div className="border-t border-zinc-200 dark:border-zinc-800 pt-3 space-y-2.5">
          <div className="flex items-center justify-between gap-2">
            <h3 className="text-xs font-bold text-zinc-800 dark:text-zinc-200 flex items-center gap-1.5">
              <UiIcon name="code" size={13} className="text-indigo-500" />
              <span>评审批注 ({threadItems.length})</span>
            </h3>
            <button
              type="button"
              disabled={openCommentIds.length === 0 || sendToQueueMutation.isPending}
              onClick={() => sendToQueueMutation.mutate(openCommentIds)}
              className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-500 px-2.5 py-1 text-[11px] font-semibold text-white transition-colors disabled:opacity-40"
            >
              {sendToQueueMutation.isPending ? (
                <UiIcon name="loader" size={11} className="animate-spin" />
              ) : (
                <UiIcon name="send" size={11} />
              )}
              <span>一键送入 Prompt Queue</span>
            </button>
          </div>

          {actionNotice && (
            <div className="rounded-lg border border-emerald-200 dark:border-emerald-800/60 bg-emerald-50 dark:bg-emerald-950/30 px-2.5 py-1.5 text-[11px] text-emerald-700 dark:text-emerald-300">
              {actionNotice}
            </div>
          )}
          {actionError && (
            <div className="rounded-lg border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 px-2.5 py-1.5 text-[11px] text-rose-700 dark:text-rose-300">
              {actionError}
            </div>
          )}

          {/* Target File + Line Inputs for New Comment */}
          <div className="grid grid-cols-3 gap-2">
            <div className="col-span-2">
              {candidateFiles.length > 0 ? (
                <select
                  value={filePath}
                  onChange={(e) => setFilePath(e.target.value)}
                  aria-label="批注文件路径"
                  className="w-full rounded-lg border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-2 py-1.5 text-[11px] font-mono text-zinc-800 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
                >
                  {filePath && !candidateFiles.includes(filePath) && (
                    <option value={filePath}>{filePath}</option>
                  )}
                  {candidateFiles.map((f) => (
                    <option key={f} value={f}>
                      {f}
                    </option>
                  ))}
                </select>
              ) : (
                <input
                  type="text"
                  value={filePath}
                  onChange={(e) => setFilePath(e.target.value)}
                  placeholder="文件路径 (如 src/app.ts)"
                  aria-label="批注文件路径"
                  className="w-full rounded-lg border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-2 py-1.5 text-[11px] font-mono text-zinc-800 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
                />
              )}
            </div>
            <div>
              <input
                type="number"
                min={1}
                value={lineStart}
                onChange={(e) => setLineStart(e.target.value)}
                placeholder="行号"
                aria-label="批注行号"
                className="w-full rounded-lg border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-2 py-1.5 text-[11px] font-mono text-zinc-800 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
              />
            </div>
          </div>

          <CommentThread
            comments={threadItems}
            placeholder="输入针对该文件与行号的修改意见..."
            submitText="添加批注"
            emptyText="暂无评审批注，可在上方选择文件与行号后发表意见。"
            onSubmit={(text) => {
              createCommentMutation.mutate(text);
            }}
            onResolve={(item) => {
              const orig = commentById.get(String(item.id));
              const nextStatus = orig?.status === "resolved" ? "open" : "resolved";
              updateCommentMutation.mutate({
                commentId: String(item.id),
                status: nextStatus,
              });
            }}
          />
        </div>
      </div>

      <ConfirmDialog
        isOpen={revertConfirmOpen}
        tone="warning"
        title="确认回滚到此轮 Checkpoint"
        description={
          activeTurn
            ? `即将把工作区文件恢复到 Turn #${activeTurn.turn_index} 的 Checkpoint (${activeTurn.checkpoint_ref})。恢复前会自动为您创建一个安全备份引用（safety backup ref），确保当前更改不会丢失。`
            : ""
        }
        confirmText="确认回滚"
        cancelText="取消"
        loading={revertTurnMutation.isPending}
        onCancel={() => setRevertConfirmOpen(false)}
        onConfirm={() => {
          if (activeTurn) revertTurnMutation.mutate(activeTurn.id);
        }}
      />
        </>
      )}
    </aside>
    </>
  );
};

export default DiffReviewDrawer;
