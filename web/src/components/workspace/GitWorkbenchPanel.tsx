import React, { useEffect, useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import type { GitBackupRef } from "../../api/types";
import { formatRelativeTime } from "../../utils/format";
import ChangedFilesList, { type ChangedFile } from "../ui/ChangedFilesList";
import { ConfirmDialog } from "../ui/ConfirmDialog";
import { EmptyState } from "../ui/EmptyState";
import { Tag } from "../ui/Tag";
import { UiIcon } from "../ui/UiIcon";

export interface GitWorkbenchPanelProps {
  sessionId: string;
  isActive: boolean;
}

function mapGitStatusToChangedStatus(
  rawStatus: string
): ChangedFile["status"] {
  const s = rawStatus.trim().toUpperCase();
  if (s === "A" || s === "??" || s === "NEW") return "new";
  if (s === "D" || s === "DELETED") return "deleted";
  return "modified";
}

export const GitWorkbenchPanel: React.FC<GitWorkbenchPanelProps> = ({
  sessionId,
  isActive,
}) => {
  const queryClient = useQueryClient();
  const [selectedBranch, setSelectedBranch] = useState("");
  const [newBranchName, setNewBranchName] = useState("");
  const [commitMessage, setCommitMessage] = useState("");
  const [selectedFiles, setSelectedFiles] = useState<string[]>([]);
  const [selectedRemote, setSelectedRemote] = useState("");
  const [pushConfirmOpen, setPushConfirmOpen] = useState(false);
  const [revertBackupTarget, setRevertBackupTarget] =
    useState<GitBackupRef | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const statusQuery = useQuery({
    queryKey: ["session-git-status", sessionId],
    queryFn: () => api.getSessionGitStatus(sessionId),
    enabled: isActive && Boolean(sessionId),
    gcTime: 60_000,
    retry: false,
  });

  const gitStatus = statusQuery.data;

  useEffect(() => {
    setNotice(null);
    setError(null);
    setCommitMessage("");
    setSelectedFiles([]);
    setNewBranchName("");
    setSelectedBranch("");
    setSelectedRemote("");
  }, [sessionId]);

  useEffect(() => {
    if (!gitStatus) return;
    if (gitStatus.branch && !selectedBranch) {
      setSelectedBranch(gitStatus.branch);
    } else if (
      gitStatus.branch &&
      gitStatus.branches?.includes(gitStatus.branch) &&
      !gitStatus.branches.includes(selectedBranch)
    ) {
      setSelectedBranch(gitStatus.branch);
    }
    const remotes = gitStatus.remote_names ?? [];
    if (remotes.length > 0 && (!selectedRemote || !remotes.includes(selectedRemote))) {
      setSelectedRemote(remotes.includes("origin") ? "origin" : remotes[0]);
    }
  }, [gitStatus, selectedBranch, selectedRemote]);

  const refreshGit = () => {
    void queryClient.invalidateQueries({
      queryKey: ["session-git-status", sessionId],
    });
  };

  const checkoutMutation = useMutation({
    mutationFn: (vars: { branch: string; create?: boolean }) =>
      api.checkoutSessionBranch(sessionId, vars),
    onSuccess: (res) => {
      setError(null);
      setNewBranchName("");
      setSelectedBranch(res.branch);
      setNotice(`已切换至分支 ${res.branch} (${res.head_sha.slice(0, 7)})`);
      refreshGit();
    },
    onError: (err) => {
      setError(err instanceof Error ? err.message : "切换分支失败");
    },
  });

  const commitMutation = useMutation({
    mutationFn: (vars: { message: string; files?: string[] }) =>
      api.commitSessionGit(sessionId, {
        message: vars.message,
        ...(vars.files && vars.files.length > 0 ? { files: vars.files } : {}),
      }),
    onSuccess: (res) => {
      setError(null);
      setCommitMessage("");
      setSelectedFiles([]);
      setNotice(
        `已提交 ${res.short_sha} 至 ${res.branch}: ${res.message}`
      );
      refreshGit();
    },
    onError: (err) => {
      setError(err instanceof Error ? err.message : "提交 Commit 失败");
    },
  });

  const pushMutation = useMutation({
    mutationFn: (vars: { remote: string; branch: string }) =>
      api.pushSessionGit(sessionId, {
        remote: vars.remote,
        branch: vars.branch,
        expected_branch: vars.branch,
        confirm_push: true,
      }),
    onSuccess: (res) => {
      setPushConfirmOpen(false);
      setError(null);
      setNotice(
        `已推送至 ${res.remote}/${res.branch}${res.output ? ` (${res.output})` : ""}`
      );
      refreshGit();
    },
    onError: (err) => {
      setPushConfirmOpen(false);
      setError(err instanceof Error ? err.message : "推送失败");
    },
  });

  const revertRefMutation = useMutation({
    mutationFn: (targetRef: string) =>
      api.revertSessionGitRef(sessionId, targetRef, true),
    onSuccess: (res) => {
      setRevertBackupTarget(null);
      setError(null);
      setNotice(
        `已恢复备份 ${res.reverted_to_ref}${
          res.safety_backup_ref ? ` · 新安全备份: ${res.safety_backup_ref}` : ""
        }${typeof res.restored_count === "number" ? ` (${res.restored_count} files)` : ""}`
      );
      refreshGit();
      void queryClient.invalidateQueries({
        queryKey: ["session-turns", sessionId],
      });
    },
    onError: (err) => {
      setRevertBackupTarget(null);
      setError(err instanceof Error ? err.message : "恢复备份失败");
    },
  });

  const changedFiles = useMemo<ChangedFile[]>(() => {
    if (!gitStatus) return [];
    const list: ChangedFile[] = [];
    for (const f of gitStatus.staged ?? []) {
      list.push({
        path: `[staged] ${f.path}`,
        additions: 0,
        deletions: 0,
        status: mapGitStatusToChangedStatus(f.status),
      });
    }
    for (const f of gitStatus.unstaged ?? []) {
      list.push({
        path: `[unstaged] ${f.path}`,
        additions: 0,
        deletions: 0,
        status: mapGitStatusToChangedStatus(f.status),
      });
    }
    for (const p of gitStatus.untracked ?? []) {
      list.push({
        path: `[untracked] ${p}`,
        additions: 0,
        deletions: 0,
        status: "new",
      });
    }
    return list;
  }, [gitStatus]);

  const selectableFiles = useMemo(() => {
    if (!gitStatus) return [];
    const byPath = new Map<string, { path: string; tags: string[] }>();
    const add = (p: string, tag: string) => {
      const existing = byPath.get(p);
      if (existing) {
        if (!existing.tags.includes(tag)) existing.tags.push(tag);
      } else {
        byPath.set(p, { path: p, tags: [tag] });
      }
    };
    for (const f of gitStatus.staged ?? []) add(f.path, "staged");
    for (const f of gitStatus.unstaged ?? []) add(f.path, "unstaged");
    for (const p of gitStatus.untracked ?? []) add(p, "untracked");
    return Array.from(byPath.values());
  }, [gitStatus]);

  const validSelectedFiles = useMemo(() => {
    const valid = new Set(selectableFiles.map((f) => f.path));
    return selectedFiles.filter((p) => valid.has(p));
  }, [selectableFiles, selectedFiles]);

  const toggleFileSelection = (filePath: string) => {
    setSelectedFiles((prev) =>
      prev.includes(filePath)
        ? prev.filter((p) => p !== filePath)
        : [...prev, filePath]
    );
  };

  if (statusQuery.isLoading) {
    return (
      <div className="flex items-center justify-center gap-2 py-10 text-xs text-zinc-400">
        <UiIcon name="loader" size={14} className="animate-spin" />
        <span>正在读取 Git 工作区状态...</span>
      </div>
    );
  }

  if (statusQuery.isError) {
    return (
      <div className="rounded-xl border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 p-4 space-y-2.5 text-xs text-rose-700 dark:text-rose-300">
        <div className="flex items-center gap-2 font-semibold">
          <UiIcon name="alert-triangle" size={14} />
          <span>无法读取 Git 状态</span>
        </div>
        <p className="text-[11px] opacity-90">
          {statusQuery.error instanceof Error
            ? statusQuery.error.message
            : "目标节点离线或会话缺少工作目录"}
        </p>
        <button
          type="button"
          onClick={() => void statusQuery.refetch()}
          className="rounded-lg border border-rose-300 dark:border-rose-800 px-2.5 py-1 text-[11px] font-medium hover:bg-rose-100 dark:hover:bg-rose-900/40"
        >
          重试
        </button>
      </div>
    );
  }

  if (!gitStatus || !gitStatus.is_git_repo) {
    return (
      <EmptyState
        icon="git-branch"
        title="当前工作区非 Git 仓库"
        description="仅在初始化为 Git 仓库的工作目录中支持分支切换、提交、安全备份恢复与远程推送。"
      />
    );
  }

  const currentBranch = gitStatus.branch?.trim() || "";
  const activeRemote =
    selectedRemote || gitStatus.remote_names?.[0] || "origin";
  const branches = gitStatus.branches ?? [];
  const backups = gitStatus.safety_backups ?? [];
  const commits = gitStatus.recent_commits ?? [];
  const totalChanges = changedFiles.length;
  const canPush =
    Boolean(currentBranch) &&
    !gitStatus.detached &&
    Boolean(activeRemote);

  return (
    <div className="space-y-4">
      {notice && (
        <div
          role="status"
          className="flex items-start justify-between gap-2 rounded-xl border border-emerald-200 dark:border-emerald-800/60 bg-emerald-50 dark:bg-emerald-950/30 px-3 py-2 text-[11px] text-emerald-700 dark:text-emerald-300"
        >
          <span className="break-all">{notice}</span>
          <button
            type="button"
            onClick={() => setNotice(null)}
            aria-label="关闭通知"
            className="shrink-0 hover:opacity-75"
          >
            <UiIcon name="x" size={12} />
          </button>
        </div>
      )}

      {error && (
        <div
          role="alert"
          className="flex items-start justify-between gap-2 rounded-xl border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 px-3 py-2 text-[11px] text-rose-700 dark:text-rose-300"
        >
          <span className="break-all">{error}</span>
          <button
            type="button"
            onClick={() => setError(null)}
            aria-label="关闭错误"
            className="shrink-0 hover:opacity-75"
          >
            <UiIcon name="x" size={12} />
          </button>
        </div>
      )}

      {/* Branch & HEAD Overview */}
      <div className="rounded-xl border border-zinc-200 dark:border-zinc-800 bg-zinc-50/70 dark:bg-zinc-950/40 p-3 space-y-2.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-1.5 min-w-0">
            <Tag
              size="sm"
              tone={gitStatus.detached ? "amber" : "indigo"}
              icon="git-branch"
              label={
                gitStatus.detached
                  ? "DETACHED HEAD"
                  : currentBranch || "HEAD"
              }
            />
            {gitStatus.head_sha && (
              <Tag
                size="sm"
                tone="neutral"
                label={gitStatus.head_sha.slice(0, 7)}
              />
            )}
            {gitStatus.detached && (
              <Tag size="sm" tone="amber" label="游离头指针" />
            )}
            {typeof gitStatus.ahead === "number" && gitStatus.ahead > 0 && (
              <Tag
                size="sm"
                tone="emerald"
                icon="arrow-up"
                label={`领先 ${gitStatus.ahead}`}
              />
            )}
            {typeof gitStatus.behind === "number" && gitStatus.behind > 0 && (
              <Tag
                size="sm"
                tone="amber"
                icon="arrow-down"
                label={`落后 ${gitStatus.behind}`}
              />
            )}
          </div>

          <button
            type="button"
            onClick={() => void statusQuery.refetch()}
            disabled={statusQuery.isFetching}
            className="inline-flex items-center gap-1 rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2 py-1 text-[11px] font-medium text-zinc-600 dark:text-zinc-300 hover:bg-zinc-100 dark:hover:bg-zinc-800 disabled:opacity-50"
          >
            <UiIcon
              name="refresh"
              size={11}
              className={statusQuery.isFetching ? "animate-spin" : ""}
            />
            <span>刷新</span>
          </button>
        </div>

        {/* Switch Branch */}
        <div className="flex items-center gap-2">
          <select
            aria-label="选择分支"
            value={selectedBranch}
            onChange={(e) => setSelectedBranch(e.target.value)}
            disabled={branches.length === 0 || checkoutMutation.isPending}
            className="flex-1 min-w-0 rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1.5 font-mono text-[11px] text-zinc-800 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
          >
            {branches.length === 0 ? (
              <option value="">{currentBranch || "暂无本地分支"}</option>
            ) : (
              branches.map((b) => (
                <option key={b} value={b}>
                  {b}
                </option>
              ))
            )}
          </select>
          <button
            type="button"
            disabled={
              !selectedBranch ||
              selectedBranch === currentBranch ||
              checkoutMutation.isPending
            }
            onClick={() =>
              checkoutMutation.mutate({ branch: selectedBranch, create: false })
            }
            className="shrink-0 rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1.5 text-[11px] font-medium text-zinc-700 dark:text-zinc-200 hover:bg-zinc-100 dark:hover:bg-zinc-800 disabled:opacity-45"
          >
            切换分支
          </button>
        </div>

        {/* Create Branch */}
        <form
          onSubmit={(e) => {
            e.preventDefault();
            const trimmed = newBranchName.trim();
            if (!trimmed) return;
            checkoutMutation.mutate({ branch: trimmed, create: true });
          }}
          className="flex items-center gap-2"
        >
          <input
            type="text"
            value={newBranchName}
            onChange={(e) => setNewBranchName(e.target.value)}
            placeholder="新分支名称 (如 feat/fix-issue)"
            aria-label="新分支名称"
            className="flex-1 min-w-0 rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1.5 font-mono text-[11px] text-zinc-800 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
          />
          <button
            type="submit"
            disabled={!newBranchName.trim() || checkoutMutation.isPending}
            className="shrink-0 inline-flex items-center gap-1 rounded-lg bg-indigo-600 hover:bg-indigo-500 px-2.5 py-1.5 text-[11px] font-semibold text-white disabled:opacity-45"
          >
            <UiIcon name="plus" size={11} />
            <span>创建并切换</span>
          </button>
        </form>
      </div>

      {/* Changed Files List */}
      {totalChanges > 0 ? (
        <ChangedFilesList
          title={`工作区变更 (${totalChanges})`}
          files={changedFiles}
          showDiffstat={false}
          defaultExpanded
        />
      ) : (
        <div className="rounded-xl border border-dashed border-zinc-200 dark:border-zinc-800 px-3 py-3 text-center text-[11px] text-zinc-400">
          工作区干净，暂无未提交变更
        </div>
      )}

      {/* Commit & Push */}
      <div className="rounded-xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-3 space-y-2.5">
        <div className="flex items-center justify-between gap-2">
          <h3 className="text-xs font-bold text-zinc-800 dark:text-zinc-200 flex items-center gap-1.5">
            <UiIcon name="check-circle" size={13} className="text-indigo-500" />
            <span>提交与推送</span>
          </h3>
          {activeRemote && (
            <span className="font-mono text-[10.5px] text-zinc-400">
              {activeRemote}/{currentBranch || "HEAD"}
            </span>
          )}
        </div>

        <textarea
          rows={2}
          value={commitMessage}
          onChange={(e) => setCommitMessage(e.target.value)}
          placeholder="输入 Commit Message..."
          aria-label="Commit Message"
          className="w-full rounded-lg border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-2.5 py-1.5 text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none resize-y"
        />

        {selectableFiles.length > 0 && (
          <div className="rounded-lg border border-zinc-200 dark:border-zinc-800 bg-zinc-50/70 dark:bg-zinc-950/40 p-2.5 space-y-2">
            <div className="flex flex-wrap items-center justify-between gap-2 text-[11px]">
              <span className="font-medium text-zinc-600 dark:text-zinc-300">
                {validSelectedFiles.length > 0
                  ? `已选择 ${validSelectedFiles.length} / ${selectableFiles.length} 个文件`
                  : `选择提交文件（未勾选默认提交全部 ${selectableFiles.length} 个变更）`}
              </span>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() =>
                    setSelectedFiles(selectableFiles.map((f) => f.path))
                  }
                  className="text-indigo-600 dark:text-indigo-400 hover:underline font-medium"
                >
                  全选
                </button>
                <button
                  type="button"
                  onClick={() => setSelectedFiles([])}
                  className="text-zinc-500 dark:text-zinc-400 hover:underline"
                >
                  取消全选
                </button>
              </div>
            </div>
            <div className="max-h-36 overflow-y-auto space-y-1 pr-0.5">
              {selectableFiles.map((item) => {
                const checked = validSelectedFiles.includes(item.path);
                return (
                  <label
                    key={item.path}
                    className="flex items-center gap-2 rounded-md px-1.5 py-1 text-[11px] hover:bg-zinc-100 dark:hover:bg-zinc-800/70 cursor-pointer"
                  >
                    <input
                      type="checkbox"
                      checked={checked}
                      onChange={() => toggleFileSelection(item.path)}
                      className="h-3.5 w-3.5 rounded border-zinc-300 text-indigo-600 focus:ring-indigo-500 shrink-0"
                    />
                    <span className="min-w-0 flex-1 truncate font-mono text-zinc-800 dark:text-zinc-200" title={item.path}>
                      {item.path}
                    </span>
                    <span className="shrink-0 flex items-center gap-1">
                      {item.tags.map((t) => (
                        <span
                          key={t}
                          className="rounded bg-zinc-200/70 dark:bg-zinc-800 px-1 py-0.5 font-mono text-[9.5px] text-zinc-500 dark:text-zinc-400"
                        >
                          {t}
                        </span>
                      ))}
                    </span>
                  </label>
                );
              })}
            </div>
          </div>
        )}

        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-1.5">
            {(gitStatus.remote_names ?? []).length > 1 && (
              <select
                aria-label="远程仓库"
                value={activeRemote}
                onChange={(e) => setSelectedRemote(e.target.value)}
                className="rounded-lg border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-2 py-1 font-mono text-[11px] text-zinc-700 dark:text-zinc-200"
              >
                {(gitStatus.remote_names ?? []).map((r) => (
                  <option key={r} value={r}>
                    {r}
                  </option>
                ))}
              </select>
            )}
          </div>

          <div className="flex items-center gap-2">
            <button
              type="button"
              disabled={!commitMessage.trim() || commitMutation.isPending}
              onClick={() => {
                const isSubset =
                  validSelectedFiles.length > 0 &&
                  validSelectedFiles.length < selectableFiles.length;
                commitMutation.mutate({
                  message: commitMessage.trim(),
                  files: isSubset ? validSelectedFiles : undefined,
                });
              }}
              className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-500 px-3 py-1.5 text-[11px] font-semibold text-white disabled:opacity-45"
            >
              {commitMutation.isPending ? (
                <UiIcon name="loader" size={11} className="animate-spin" />
              ) : (
                <UiIcon name="check" size={11} />
              )}
              <span>提交 Commit</span>
            </button>

            <button
              type="button"
              disabled={!canPush || pushMutation.isPending}
              onClick={() => setPushConfirmOpen(true)}
              title={
                gitStatus.detached
                  ? "游离头指针状态无法推送"
                  : !currentBranch
                    ? "无活动分支"
                    : `推送至 ${activeRemote}/${currentBranch}`
              }
              className="inline-flex items-center gap-1.5 rounded-lg border border-amber-300 dark:border-amber-800/70 bg-amber-50 dark:bg-amber-950/40 px-3 py-1.5 text-[11px] font-semibold text-amber-800 dark:text-amber-200 hover:bg-amber-100 dark:hover:bg-amber-900/50 disabled:opacity-45"
            >
              <UiIcon name="upload" size={11} />
              <span>推送 Push</span>
            </button>
          </div>
        </div>
      </div>

      {/* Safety Backups (refs/agf/safety-backups/*) */}
      <div className="rounded-xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-3 space-y-2">
        <div className="flex items-center justify-between gap-2">
          <h3 className="text-xs font-bold text-zinc-800 dark:text-zinc-200 flex items-center gap-1.5">
            <UiIcon name="lock" size={13} className="text-emerald-500" />
            <span>安全备份快照 ({backups.length})</span>
          </h3>
          <span className="font-mono text-[10px] text-zinc-400">
            refs/agf/safety-backups/*
          </span>
        </div>

        {backups.length === 0 ? (
          <p className="text-[11px] text-zinc-400 py-1">
            暂无安全备份快照（执行回滚时会自动生成）
          </p>
        ) : (
          <div className="space-y-1.5 max-h-44 overflow-y-auto">
            {backups.map((b) => (
              <div
                key={b.ref}
                className="flex items-center justify-between gap-2 rounded-lg border border-zinc-100 dark:border-zinc-800 bg-zinc-50/70 dark:bg-zinc-950/40 px-2.5 py-1.5"
              >
                <div className="min-w-0">
                  <div className="truncate font-mono text-[11px] text-zinc-800 dark:text-zinc-200" title={b.ref}>
                    {b.ref}
                  </div>
                  <div className="flex items-center gap-2 text-[10px] text-zinc-400 font-mono">
                    <span>{b.short_commit}</span>
                    {b.created_at && (
                      <span>{formatRelativeTime(b.created_at)}</span>
                    )}
                  </div>
                </div>
                <button
                  type="button"
                  disabled={revertRefMutation.isPending}
                  onClick={() => setRevertBackupTarget(b)}
                  className="shrink-0 rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2 py-1 text-[10.5px] font-medium text-zinc-700 dark:text-zinc-200 hover:border-amber-400 hover:text-amber-700 dark:hover:text-amber-300 disabled:opacity-45"
                >
                  恢复此备份
                </button>
              </div>
            ))}
          </div>
        )}
      </div>

      {/* Recent Commits */}
      {commits.length > 0 && (
        <div className="rounded-xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-3 space-y-2">
          <h3 className="text-xs font-bold text-zinc-800 dark:text-zinc-200 flex items-center gap-1.5">
            <UiIcon name="clock" size={13} className="text-zinc-400" />
            <span>近期提交 ({commits.length})</span>
          </h3>
          <div className="space-y-1.5 max-h-44 overflow-y-auto">
            {commits.map((c) => (
              <div
                key={c.sha}
                className="flex items-start justify-between gap-2 rounded-lg border border-zinc-100 dark:border-zinc-800/70 px-2.5 py-1.5 text-[11px]"
              >
                <div className="min-w-0">
                  <div className="truncate font-medium text-zinc-800 dark:text-zinc-200">
                    {c.subject}
                  </div>
                  <div className="text-[10px] text-zinc-400">
                    {c.author ? `${c.author} · ` : ""}
                    {c.committed_at ? formatRelativeTime(c.committed_at) : ""}
                  </div>
                </div>
                <span className="shrink-0 font-mono text-[10.5px] text-indigo-600 dark:text-indigo-400">
                  {c.short_sha}
                </span>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Push ConfirmDialog */}
      <ConfirmDialog
        isOpen={pushConfirmOpen}
        tone="warning"
        title="确认推送到远程仓库"
        description={`即将把当前分支推送至 ${activeRemote}/${currentBranch}。请确认已完成差异评审并准备同步到远端仓库。`}
        confirmText="确认推送"
        cancelText="取消"
        loading={pushMutation.isPending}
        onCancel={() => setPushConfirmOpen(false)}
        onConfirm={() => {
          if (!currentBranch) return;
          pushMutation.mutate({
            remote: activeRemote,
            branch: currentBranch,
          });
        }}
      />

      {/* Safety Backup Revert ConfirmDialog */}
      <ConfirmDialog
        isOpen={Boolean(revertBackupTarget)}
        tone="warning"
        title="确认恢复安全备份快照"
        description={
          revertBackupTarget
            ? `即将把工作区恢复到安全备份 ${revertBackupTarget.ref} (${revertBackupTarget.short_commit})。恢复前系统会自动为当前状态创建一个新的安全备份引用（safety backup ref）。`
            : ""
        }
        confirmText="确认恢复"
        cancelText="取消"
        loading={revertRefMutation.isPending}
        onCancel={() => setRevertBackupTarget(null)}
        onConfirm={() => {
          if (!revertBackupTarget) return;
          revertRefMutation.mutate(revertBackupTarget.ref);
        }}
      />
    </div>
  );
};

export default GitWorkbenchPanel;
