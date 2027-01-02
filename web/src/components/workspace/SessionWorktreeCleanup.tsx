import React, { useEffect, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api, ApiError } from "../../api/client";
import { ConfirmDialog } from "../ui/ConfirmDialog";
import { UiIcon } from "../ui/UiIcon";

export interface WorktreeFeedbackState {
  text: string;
  isError?: boolean;
}

export function useWorktreeCleanup(sessionId: string | null) {
  const queryClient = useQueryClient();
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [dirtyPrompt, setDirtyPrompt] = useState<string | null>(null);
  const [feedback, setFeedback] = useState<WorktreeFeedbackState | null>(null);

  useEffect(() => {
    setConfirmOpen(false);
    setDirtyPrompt(null);
    setFeedback(null);
  }, [sessionId]);

  const mutation = useMutation({
    mutationFn: ({ id, force }: { id: string; force: boolean }) =>
      api.cleanupSessionWorktree(id, { force }),
    onSuccess: (res, vars) => {
      void queryClient.invalidateQueries({ queryKey: ["session-detail", vars.id] });
      void queryClient.invalidateQueries({ queryKey: ["session-directory"] });
      void queryClient.invalidateQueries({ queryKey: ["session-git-status", vars.id] });
      if (vars.id !== sessionId) return;
      setConfirmOpen(false);
      setDirtyPrompt(null);
      const out = res?.worktree_cleanup;
      const text = out?.already_gone
        ? "托管 Worktree 目录已不存在（无需清理）"
        : out?.message?.trim()
          ? out.message.trim()
          : out?.branch_deleted
            ? "已清理托管 Worktree 并删除临时分支"
            : "已清理托管 Worktree";
      setFeedback({ text });
    },
    onError: (err, vars) => {
      if (vars.id !== sessionId) return;
      if (err instanceof ApiError && err.status === 409 && err.code === "worktree_dirty") {
        setDirtyPrompt(
          err.message || "托管 Worktree 中存在未提交修改或未跟踪文件。"
        );
        return;
      }
      setConfirmOpen(false);
      setDirtyPrompt(null);
      setFeedback({
        text: err instanceof Error ? err.message : "清理托管 Worktree 失败",
        isError: true,
      });
    },
  });

  const open = () => {
    setDirtyPrompt(null);
    setFeedback(null);
    setConfirmOpen(true);
  };

  const cancel = () => {
    if (mutation.isPending) return;
    setConfirmOpen(false);
    setDirtyPrompt(null);
  };

  const confirm = () => {
    if (!sessionId) return;
    mutation.mutate({
      id: sessionId,
      force: Boolean(dirtyPrompt),
    });
  };

  const dismissFeedback = () => setFeedback(null);

  return {
    confirmOpen,
    dirtyPrompt,
    feedback,
    isPending: mutation.isPending,
    open,
    cancel,
    confirm,
    dismissFeedback,
  };
}

export const WorktreeCleanupBanner: React.FC<{
  feedback: WorktreeFeedbackState | null;
  onDismiss: () => void;
}> = ({ feedback, onDismiss }) => {
  if (!feedback) return null;
  return (
    <div
      role={feedback.isError ? "alert" : "status"}
      className={`flex items-center justify-between gap-2 border-b px-4 py-2 text-xs shrink-0 ${
        feedback.isError
          ? "border-rose-200/80 dark:border-rose-800/60 bg-rose-50/80 dark:bg-rose-950/30 text-rose-700 dark:text-rose-300"
          : "border-emerald-200/80 dark:border-emerald-800/60 bg-emerald-50/80 dark:bg-emerald-950/30 text-emerald-700 dark:text-emerald-300"
      }`}
    >
      <div className="flex items-center gap-2 min-w-0">
        <UiIcon
          name={feedback.isError ? "alert-triangle" : "check-circle"}
          size={13}
          className="shrink-0"
        />
        <span className="truncate">{feedback.text}</span>
      </div>
      <button
        type="button"
        onClick={onDismiss}
        aria-label="关闭 Worktree 提示"
        className="rounded p-0.5 hover:bg-black/5 dark:hover:bg-white/10"
      >
        <UiIcon name="x" size={12} />
      </button>
    </div>
  );
};

export const WorktreeCleanupDialog: React.FC<{
  isOpen: boolean;
  dirtyPrompt: string | null;
  loading: boolean;
  onCancel: () => void;
  onConfirm: () => void;
}> = ({ isOpen, dirtyPrompt, loading, onCancel, onConfirm }) => (
  <ConfirmDialog
    isOpen={isOpen}
    tone={dirtyPrompt ? "danger" : "warning"}
    title={
      dirtyPrompt
        ? "检测到未提交修改 — 确认强制清理 Worktree？"
        : "清理托管 Worktree"
    }
    description={
      dirtyPrompt
        ? `${dirtyPrompt} 强制清理将永久丢弃该 Worktree 中的未提交修改并删除临时分支，且不可撤销。`
        : "将移除该会话关联的托管 Git Worktree 工作目录与临时分支。若后续继续向此会话发送消息，系统会自动从主仓库重建干净的 Worktree。"
    }
    confirmText={dirtyPrompt ? "强制清理（丢弃修改）" : "确认清理"}
    cancelText="取消"
    loading={loading}
    onCancel={onCancel}
    onConfirm={onConfirm}
  />
);
