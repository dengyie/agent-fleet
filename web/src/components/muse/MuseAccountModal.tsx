import React, { useEffect } from "react";
import { UiIcon } from "../ui/UiIcon";

export interface MuseAccountModalProps {
  formName: string;
  formProvider: string;
  formCookie: string;
  formBaseUrl: string;
  formAutoApprove: boolean;
  formError: string | null;
  isPending: boolean;
  onNameChange: (val: string) => void;
  onProviderChange: (val: string) => void;
  onCookieChange: (val: string) => void;
  onBaseUrlChange: (val: string) => void;
  onAutoApproveChange: (val: boolean) => void;
  onSave: () => void;
  onClose: () => void;
}

export const MuseAccountModal: React.FC<MuseAccountModalProps> = ({
  formName,
  formProvider,
  formCookie,
  formBaseUrl,
  formAutoApprove,
  formError,
  isPending,
  onNameChange,
  onProviderChange,
  onCookieChange,
  onBaseUrlChange,
  onAutoApproveChange,
  onSave,
  onClose,
}) => {
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !isPending) {
        e.preventDefault();
        onClose();
      }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [isPending, onClose]);

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/45 backdrop-blur-xs p-4"
      onClick={() => {
        if (!isPending) onClose();
      }}
      role="dialog"
      aria-modal="true"
      aria-label="导入 Cookie / 添加账号"
    >
      <div
        className="w-full max-w-lg rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-6 shadow-2xl space-y-4"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2.5">
            <div className="rounded-xl bg-indigo-50 dark:bg-indigo-950/50 p-2 text-indigo-600 dark:text-indigo-400">
              <UiIcon name="sparkles" size={18} />
            </div>
            <div>
              <h2 className="text-sm font-bold text-zinc-900 dark:text-zinc-100">
                导入 Cookie / 添加账号
              </h2>
              <p className="text-[11px] text-zinc-500 dark:text-zinc-400">
                凭证经 Hub AEAD 密钥加密存储，支持 JSON Cookie 数组或 Cookie Header
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="关闭弹窗"
            className="rounded-lg p-1.5 text-zinc-400 hover:bg-zinc-100 dark:hover:bg-zinc-800"
          >
            <UiIcon name="x" size={16} />
          </button>
        </div>

        {formError && (
          <div className="rounded-xl border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 px-3 py-2 text-xs text-rose-700 dark:text-rose-300">
            {formError}
          </div>
        )}

        <div className="space-y-3">
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div>
              <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300 mb-1">
                账号名称 *
              </label>
              <input
                type="text"
                value={formName}
                onChange={(e) => onNameChange(e.target.value)}
                placeholder="例如：muse-primary"
                className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-2 text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
              />
            </div>
            <div>
              <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300 mb-1">
                Provider
              </label>
              <input
                type="text"
                value={formProvider}
                onChange={(e) => onProviderChange(e.target.value)}
                placeholder="muse"
                className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-2 text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
              />
            </div>
          </div>

          <div>
            <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300 mb-1">
              Cookie 凭证 *
            </label>
            <textarea
              rows={4}
              value={formCookie}
              onChange={(e) => onCookieChange(e.target.value)}
              placeholder='粘贴浏览器导出的 JSON Cookie 数组、{"cookies":[...]} 或 hatch_sess=...'
              className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-2 font-mono text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none resize-y"
            />
          </div>

          <div>
            <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300 mb-1">
              Base URL（可选，默认 https://muse.ai）
            </label>
            <input
              type="text"
              value={formBaseUrl}
              onChange={(e) => onBaseUrlChange(e.target.value)}
              placeholder="https://muse.ai"
              className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-2 font-mono text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
            />
          </div>

          <label className="inline-flex items-center gap-2 text-xs text-zinc-700 dark:text-zinc-300 cursor-pointer">
            <input
              type="checkbox"
              checked={formAutoApprove}
              onChange={(e) => onAutoApproveChange(e.target.checked)}
              className="h-3.5 w-3.5 rounded border-zinc-300 text-indigo-600"
            />
            <span>开启自动审批 (auto_approve)</span>
          </label>
        </div>

        <div className="flex items-center justify-end gap-2 pt-2">
          <button
            type="button"
            onClick={onClose}
            className="rounded-xl border border-zinc-200 dark:border-zinc-700 px-3.5 py-2 text-xs font-medium text-zinc-600 dark:text-zinc-300 hover:bg-zinc-50 dark:hover:bg-zinc-800"
          >
            取消
          </button>
          <button
            type="button"
            disabled={isPending}
            onClick={onSave}
            className="inline-flex items-center gap-1.5 rounded-xl bg-indigo-600 hover:bg-indigo-500 px-4 py-2 text-xs font-semibold text-white disabled:opacity-50"
          >
            {isPending && (
              <UiIcon name="loader" size={13} className="animate-spin" />
            )}
            <span>保存账号</span>
          </button>
        </div>
      </div>
    </div>
  );
};
