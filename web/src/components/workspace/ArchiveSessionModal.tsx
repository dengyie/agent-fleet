import React, { useEffect } from "react";
import type { SessionSummary } from "../../api/types";
import { UiIcon } from "../ui/UiIcon";

export interface ArchiveSessionModalProps {
  session: SessionSummary;
  cleanupWorktree: boolean;
  dirtyPrompt: string | null;
  isPending: boolean;
  onCleanupWorktreeChange: (checked: boolean) => void;
  onConfirmArchive: () => void;
  onForceCleanup: () => void;
  onKeepWorktree: () => void;
  onClose: () => void;
}

export const ArchiveSessionModal: React.FC<ArchiveSessionModalProps> = ({
  session,
  cleanupWorktree,
  dirtyPrompt,
  isPending,
  onCleanupWorktreeChange,
  onConfirmArchive,
  onForceCleanup,
  onKeepWorktree,
  onClose,
}) => {
  const isDirtyStep = Boolean(dirtyPrompt);
  const title = isDirtyStep
    ? "会话已归档，但 Worktree 存在未提交修改"
    : "归档会话并清理 Worktree";

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !isPending) {
        e.preventDefault();
        if (isDirtyStep) onKeepWorktree();
        else onClose();
      }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [isPending, isDirtyStep, onKeepWorktree, onClose]);

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/45 p-4 backdrop-blur-sm"
      role="dialog"
      aria-modal="true"
      aria-label={title}
      onClick={() => {
        if (isPending) return;
        if (isDirtyStep) onKeepWorktree();
        else onClose();
      }}
    >
      <div
        className="w-full max-w-md rounded-2xl border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 p-5 shadow-2xl space-y-4"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-start gap-3">
          <span
            className={`flex h-9 w-9 shrink-0 items-center justify-center rounded-full ${
              isDirtyStep
                ? "bg-red-50 dark:bg-red-950/40 text-red-600 dark:text-red-400"
                : "bg-amber-50 dark:bg-amber-950/40 text-amber-600 dark:text-amber-400"
            }`}
          >
            <UiIcon name={isDirtyStep ? "alert-triangle" : "trash"} size={18} />
          </span>
          <div className="min-w-0 flex-1 pt-0.5 space-y-1">
            <h2 className="text-sm font-semibold text-zinc-900 dark:text-zinc-100">
              {title}
            </h2>
            <p className="text-xs text-zinc-500 dark:text-zinc-400 truncate">
              会话：{session.title || session.id}
            </p>
          </div>
        </div>

        {!isDirtyStep ? (
          <div className="space-y-3">
            <label className="flex items-start gap-2.5 rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50/70 dark:bg-zinc-950/50 p-3 text-xs text-zinc-700 dark:text-zinc-200 cursor-pointer">
              <input
                type="checkbox"
                checked={cleanupWorktree}
                disabled={isPending}
                onChange={(e) => onCleanupWorktreeChange(e.target.checked)}
                className="mt-0.5 h-3.5 w-3.5 rounded border-zinc-300 text-indigo-600"
              />
              <span>同时清理托管 Git Worktree 目录与临时分支</span>
            </label>
            <p className="text-[11px] leading-relaxed text-zinc-500 dark:text-zinc-400">
              若后续恢复归档并继续发送消息，系统会自动从主仓库重建干净的 Worktree。
            </p>
          </div>
        ) : (
          <div className="space-y-2.5">
            <div className="rounded-xl border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 p-3 text-xs text-rose-700 dark:text-rose-300 break-words">
              {dirtyPrompt}
            </div>
            <p className="text-[11px] leading-relaxed text-zinc-500 dark:text-zinc-400">
              强制清理将永久丢弃该 Worktree 中的未提交修改与未跟踪文件并删除临时分支，且不可撤销。
            </p>
          </div>
        )}

        <div className="flex items-center justify-end gap-2 pt-1">
          {!isDirtyStep ? (
            <>
              <button
                type="button"
                disabled={isPending}
                onClick={onClose}
                className="rounded-lg border border-zinc-200 dark:border-zinc-700 px-3 py-1.5 text-xs font-medium text-zinc-600 dark:text-zinc-300 hover:bg-zinc-50 dark:hover:bg-zinc-800 disabled:opacity-50"
              >
                取消
              </button>
              <button
                type="button"
                disabled={isPending}
                onClick={onConfirmArchive}
                className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-500 px-3.5 py-1.5 text-xs font-medium text-white disabled:opacity-50"
              >
                {isPending && <UiIcon name="loader" size={12} className="animate-spin" />}
                <span>确认归档</span>
              </button>
            </>
          ) : (
            <>
              <button
                type="button"
                disabled={isPending}
                onClick={onKeepWorktree}
                className="rounded-lg border border-zinc-200 dark:border-zinc-700 px-3 py-1.5 text-xs font-medium text-zinc-600 dark:text-zinc-300 hover:bg-zinc-50 dark:hover:bg-zinc-800 disabled:opacity-50"
              >
                保留 Worktree
              </button>
              <button
                type="button"
                disabled={isPending}
                onClick={onForceCleanup}
                className="inline-flex items-center gap-1.5 rounded-lg bg-red-600 hover:bg-red-500 px-3.5 py-1.5 text-xs font-medium text-white disabled:opacity-50"
              >
                {isPending && <UiIcon name="loader" size={12} className="animate-spin" />}
                <span>强制清理（丢弃修改）</span>
              </button>
            </>
          )}
        </div>
      </div>
    </div>
  );
};
