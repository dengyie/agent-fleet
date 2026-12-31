import React, { useEffect } from "react";
import { UiIcon } from "../ui/UiIcon";

export interface LoginModalState {
  nodeId: string;
  nodeName: string;
  slot: number;
  sessionToken: string | null;
  status: "starting" | "url_ready" | "verifying" | "completed" | "error" | "cancelled";
  mode?: "code" | "loopback" | string;
  url?: string;
  email?: string;
  message?: string;
  codeInput: string;
  submitError?: string | null;
  remainingSec: number;
}

function isSafeHttpUrl(raw?: string): boolean {
  if (!raw) return false;
  return /^https?:\/\//i.test(raw.trim());
}

export interface AGYLoginModalProps {
  modal: LoginModalState;
  copiedKey: string | null;
  onCodeInputChange: (val: string) => void;
  onSubmitCode: () => void;
  onCopyCommand: (key: string, command: string) => void;
  onClose: () => void;
}

export const AGYLoginModal: React.FC<AGYLoginModalProps> = ({
  modal,
  copiedKey,
  onCodeInputChange,
  onSubmitCode,
  onCopyCommand,
  onClose,
}) => {
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        onClose();
      }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [onClose]);

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/45 backdrop-blur-xs p-4"
      onClick={onClose}
      role="dialog"
      aria-modal="true"
      aria-label="AGY 网页授权登录"
    >
      <div
        className="w-full max-w-md rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-6 shadow-2xl space-y-4"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2.5">
            <div className="rounded-xl bg-indigo-50 dark:bg-indigo-950/50 p-2 text-indigo-600 dark:text-indigo-400">
              <UiIcon name="globe" size={18} />
            </div>
            <div>
              <h2 className="text-sm font-bold text-zinc-900 dark:text-zinc-100">
                AGY Slot #{modal.slot} 网页授权登录
              </h2>
              <p className="text-[11px] text-zinc-500 dark:text-zinc-400">
                节点：{modal.nodeName}
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="关闭弹窗"
            className="rounded-lg p-1.5 text-zinc-400 hover:bg-zinc-100 dark:hover:bg-zinc-800 hover:text-zinc-700"
          >
            <UiIcon name="x" size={16} />
          </button>
        </div>

        {modal.status === "starting" && (
          <div className="flex items-center gap-3 rounded-xl border border-zinc-200 dark:border-zinc-800 bg-zinc-50 dark:bg-zinc-950/50 p-4 text-xs text-zinc-600 dark:text-zinc-300">
            <UiIcon name="loader" size={16} className="animate-spin text-indigo-500 shrink-0" />
            <span>正在向节点请求 Google OAuth 授权链接，请稍候...</span>
          </div>
        )}

        {modal.status === "url_ready" && (
          <div className="space-y-3 rounded-xl border border-indigo-200 dark:border-indigo-900/60 bg-indigo-50/60 dark:bg-indigo-950/20 p-4">
            <div className="flex items-center justify-between text-xs">
              <span className="font-semibold text-indigo-800 dark:text-indigo-300">
                请点击下方链接完成 Google 账号授权
              </span>
              <span className="font-mono text-[11px] font-semibold text-amber-600 dark:text-amber-400">
                {modal.remainingSec}s
              </span>
            </div>

            {isSafeHttpUrl(modal.url) ? (
              <a
                href={modal.url}
                target="_blank"
                rel="noopener noreferrer"
                className="flex items-center justify-center gap-2 w-full rounded-xl bg-indigo-600 hover:bg-indigo-500 px-4 py-2.5 text-xs font-semibold text-white transition-colors"
              >
                <UiIcon name="external-link" size={14} />
                <span>打开 Google OAuth 授权页面</span>
              </a>
            ) : (
              <div className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700">
                收到无效的授权链接格式
              </div>
            )}

            {modal.url && (
              <div className="break-all rounded-lg bg-white/80 dark:bg-zinc-950/80 border border-zinc-200 dark:border-zinc-800 px-2.5 py-2 font-mono text-[10.5px] text-zinc-500 dark:text-zinc-400">
                {modal.url}
              </div>
            )}

            <form
              onSubmit={(e) => {
                e.preventDefault();
                onSubmitCode();
              }}
              className="space-y-2 pt-1"
            >
              <label className="block text-[11px] font-medium text-zinc-700 dark:text-zinc-300">
                {modal.mode === "loopback"
                  ? "若是远程设备，请粘贴跳转后的完整回调 URL："
                  : "登录完成后，请粘贴 Antigravity 页面显示的授权码或完整 URL："}
              </label>
              <div className="flex items-center gap-2">
                <input
                  type="text"
                  value={modal.codeInput}
                  onChange={(e) => onCodeInputChange(e.target.value)}
                  placeholder={
                    modal.mode === "loopback"
                      ? "http://127.0.0.1:.../..."
                      : "粘贴授权码或 https://antigravity.google/oauth-callback?..."
                  }
                  className="flex-1 min-w-0 rounded-xl border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-950 px-3 py-2 font-mono text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
                />
                <button
                  type="submit"
                  disabled={!modal.sessionToken || !modal.codeInput.trim()}
                  className="shrink-0 rounded-xl bg-emerald-600 hover:bg-emerald-500 px-3.5 py-2 text-xs font-semibold text-white disabled:opacity-45 transition-colors"
                >
                  提交
                </button>
              </div>
              {modal.submitError && (
                <p className="text-[11px] text-rose-600 dark:text-rose-400">
                  {modal.submitError}
                </p>
              )}
            </form>

            <p className="text-[11px] text-zinc-500 dark:text-zinc-400">
              {modal.mode === "loopback"
                ? "同机浏览器授权后将自动回传；远程设备可粘贴回调 URL 完成登录。"
                : "提交授权码后节点将完成凭证落盘并通过 SSE 自动刷新槽位状态。"}
            </p>
          </div>
        )}

        {modal.status === "verifying" && (
          <div className="flex items-center gap-3 rounded-xl border border-indigo-200 dark:border-indigo-800 bg-indigo-50/50 dark:bg-indigo-950/30 p-4 text-xs text-indigo-700 dark:text-indigo-300">
            <UiIcon name="loader" size={16} className="animate-spin text-indigo-500 shrink-0" />
            <span>已提交授权码，正在验证 Google 账号并刷新槽位额度...</span>
          </div>
        )}

        {modal.status === "completed" && (
          <div className="space-y-2 rounded-xl border border-emerald-200 dark:border-emerald-800/60 bg-emerald-50 dark:bg-emerald-950/30 p-4 text-xs text-emerald-700 dark:text-emerald-300">
            <div className="flex items-center gap-2 font-semibold">
              <UiIcon name="check-circle" size={16} />
              <span>授权登录已完成</span>
            </div>
            {modal.email && (
              <p className="font-mono text-[11px]">
                绑定账号：{modal.email}
              </p>
            )}
          </div>
        )}

        {(modal.status === "error" || modal.status === "cancelled") && (
          <div className="space-y-2 rounded-xl border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 p-4 text-xs text-rose-700 dark:text-rose-300">
            <div className="flex items-center gap-2 font-semibold">
              <UiIcon name="alert-triangle" size={16} />
              <span>
                {modal.status === "cancelled" ? "授权已取消" : "授权失败"}
              </span>
            </div>
            {modal.message && (
              <p className="font-mono text-[11px] break-words">
                {modal.message}
              </p>
            )}
          </div>
        )}

        <div className="flex items-center justify-between gap-2 pt-2 border-t border-zinc-100 dark:border-zinc-800">
          <button
            type="button"
            onClick={() => onCopyCommand(`modal-login-${modal.slot}`, `agf agy login -${modal.slot}`)}
            className="inline-flex items-center gap-1 rounded-lg border border-zinc-200 dark:border-zinc-700 px-2.5 py-1.5 font-mono text-[11px] text-zinc-600 dark:text-zinc-300 hover:bg-zinc-50 dark:hover:bg-zinc-800"
          >
            <UiIcon
              name={copiedKey === `modal-login-${modal.slot}` ? "check" : "terminal"}
              size={12}
            />
            <span>
              {copiedKey === `modal-login-${modal.slot}`
                ? "已复制 CLI 命令"
                : `CLI 兜底: agf agy login -${modal.slot}`}
            </span>
          </button>

          <button
            type="button"
            onClick={onClose}
            className="rounded-xl border border-zinc-200 dark:border-zinc-700 px-3.5 py-1.5 text-xs font-medium text-zinc-700 dark:text-zinc-200 hover:bg-zinc-100 dark:hover:bg-zinc-800"
          >
            {modal.status === "completed" ||
            modal.status === "error" ||
            modal.status === "cancelled"
              ? "完成"
              : "取消授权"}
          </button>
        </div>
      </div>
    </div>
  );
};
