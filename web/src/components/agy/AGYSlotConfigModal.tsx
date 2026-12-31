import React, { useEffect } from "react";
import { Tag } from "../ui/Tag";
import { UiIcon } from "../ui/UiIcon";

export interface SlotConfigModalState {
  nodeId: string;
  nodeName: string;
  slot: number;
  authMethod: string;
  apiKey: string;
  clearApiKey: boolean;
  hasExistingApiKey: boolean;
  gcpProject: string;
  gcpLocation: string;
  proxyUrl: string;
  clearProxy: boolean;
  existingProxyRedacted: string;
  submitError: string | null;
}

export const AUTH_METHOD_OPTIONS = [
  { value: "oauth-personal", label: "oauth-personal (Google 个人 OAuth)" },
  { value: "oauth-business", label: "oauth-business (Google 企业 OAuth)" },
  { value: "gemini-api-key", label: "gemini-api-key (Gemini API Key)" },
  { value: "agent-platform", label: "agent-platform (Vertex / GCP)" },
] as const;

export interface AGYSlotConfigModalProps {
  modal: SlotConfigModalState;
  isSaving: boolean;
  onUpdate: (updater: (prev: SlotConfigModalState) => SlotConfigModalState) => void;
  onSave: () => void;
  onClose: () => void;
}

export const AGYSlotConfigModal: React.FC<AGYSlotConfigModalProps> = ({
  modal,
  isSaving,
  onUpdate,
  onSave,
  onClose,
}) => {
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !isSaving) {
        e.preventDefault();
        onClose();
      }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [isSaving, onClose]);

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/45 backdrop-blur-xs p-4"
      onClick={() => {
        if (!isSaving) onClose();
      }}
      role="dialog"
      aria-modal="true"
      aria-label="AGY 槽位认证与代理配置"
    >
      <div
        className="w-full max-w-md rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-6 shadow-2xl space-y-4"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2.5">
            <div className="rounded-xl bg-indigo-50 dark:bg-indigo-950/50 p-2 text-indigo-600 dark:text-indigo-400">
              <UiIcon name="sliders" size={18} />
            </div>
            <div>
              <h2 className="text-sm font-bold text-zinc-900 dark:text-zinc-100">
                Slot #{modal.slot} 认证与代理配置
              </h2>
              <p className="text-[11px] text-zinc-500 dark:text-zinc-400">
                节点：{modal.nodeName}
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="关闭认证与代理弹窗"
            className="rounded-lg p-1.5 text-zinc-400 hover:bg-zinc-100 dark:hover:bg-zinc-800 hover:text-zinc-700"
          >
            <UiIcon name="x" size={16} />
          </button>
        </div>

        {modal.submitError && (
          <div className="rounded-xl border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 px-3 py-2 text-xs text-rose-700 dark:text-rose-300">
            {modal.submitError}
          </div>
        )}

        <div className="space-y-3">
          <div>
            <label className="block text-[11px] font-medium text-zinc-600 dark:text-zinc-400 mb-1">
              认证方式 (auth_method)
            </label>
            <select
              aria-label="认证方式"
              value={modal.authMethod}
              onChange={(e) =>
                onUpdate((prev) => ({ ...prev, authMethod: e.target.value }))
              }
              className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-2 text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
            >
              {AUTH_METHOD_OPTIONS.map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>
          </div>

          <div>
            <div className="flex items-center justify-between gap-2 mb-1">
              <label className="text-[11px] font-medium text-zinc-600 dark:text-zinc-400">
                API Key（只写不回显）
              </label>
              {modal.hasExistingApiKey && (
                <Tag size="sm" tone="emerald" label="已配置" />
              )}
            </div>
            <input
              type="password"
              autoComplete="new-password"
              value={modal.apiKey}
              disabled={modal.clearApiKey}
              onChange={(e) =>
                onUpdate((prev) => ({ ...prev, apiKey: e.target.value }))
              }
              placeholder={
                modal.hasExistingApiKey
                  ? "已配置密钥，留空保持不变或输入新密钥"
                  : "输入 Gemini / Platform API Key"
              }
              className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-2 font-mono text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none disabled:opacity-50"
            />
            {modal.hasExistingApiKey && (
              <label className="mt-1.5 inline-flex items-center gap-2 text-[11px] text-rose-600 dark:text-rose-400 cursor-pointer">
                <input
                  type="checkbox"
                  checked={modal.clearApiKey}
                  onChange={(e) =>
                    onUpdate((prev) => ({
                      ...prev,
                      clearApiKey: e.target.checked,
                      apiKey: e.target.checked ? "" : prev.apiKey,
                    }))
                  }
                  className="h-3.5 w-3.5 rounded border-zinc-300 text-rose-600"
                />
                <span>清除 API Key</span>
              </label>
            )}
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
            <div>
              <label className="block text-[11px] font-medium text-zinc-600 dark:text-zinc-400 mb-1">
                GCP Project
              </label>
              <input
                type="text"
                value={modal.gcpProject}
                onChange={(e) =>
                  onUpdate((prev) => ({ ...prev, gcpProject: e.target.value }))
                }
                placeholder="my-gcp-project"
                className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-2 font-mono text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
              />
            </div>
            <div>
              <label className="block text-[11px] font-medium text-zinc-600 dark:text-zinc-400 mb-1">
                GCP Location
              </label>
              <input
                type="text"
                value={modal.gcpLocation}
                onChange={(e) =>
                  onUpdate((prev) => ({ ...prev, gcpLocation: e.target.value }))
                }
                placeholder="us-central1"
                className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-2 font-mono text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
              />
            </div>
          </div>

          <div>
            <div className="flex items-center justify-between gap-2 mb-1">
              <label className="text-[11px] font-medium text-zinc-600 dark:text-zinc-400">
                出口代理 Proxy URL (可选)
              </label>
              {modal.existingProxyRedacted && (
                <Tag
                  size="sm"
                  tone="indigo"
                  label={modal.existingProxyRedacted}
                />
              )}
            </div>
            <input
              type="text"
              value={modal.proxyUrl}
              disabled={modal.clearProxy}
              onChange={(e) =>
                onUpdate((prev) => ({ ...prev, proxyUrl: e.target.value }))
              }
              placeholder="http://127.0.0.1:7890"
              className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-2 font-mono text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none disabled:opacity-50"
            />
            {modal.existingProxyRedacted && (
              <label className="mt-1.5 inline-flex items-center gap-2 text-[11px] text-rose-600 dark:text-rose-400 cursor-pointer">
                <input
                  type="checkbox"
                  checked={modal.clearProxy}
                  onChange={(e) =>
                    onUpdate((prev) => ({
                      ...prev,
                      clearProxy: e.target.checked,
                      proxyUrl: e.target.checked ? "" : prev.proxyUrl,
                    }))
                  }
                  className="h-3.5 w-3.5 rounded border-zinc-300 text-rose-600"
                />
                <span>清除代理</span>
              </label>
            )}
          </div>
        </div>

        <div className="flex items-center justify-end gap-2 pt-2 border-t border-zinc-100 dark:border-zinc-800">
          <button
            type="button"
            onClick={onClose}
            className="rounded-xl border border-zinc-200 dark:border-zinc-700 px-3.5 py-1.5 text-xs font-medium text-zinc-700 dark:text-zinc-200 hover:bg-zinc-100 dark:hover:bg-zinc-800"
          >
            取消
          </button>
          <button
            type="button"
            disabled={isSaving}
            onClick={onSave}
            className="inline-flex items-center gap-1.5 rounded-xl bg-indigo-600 hover:bg-indigo-500 px-4 py-1.5 text-xs font-semibold text-white disabled:opacity-50"
          >
            {isSaving && (
              <UiIcon name="loader" size={12} className="animate-spin" />
            )}
            <span>保存配置</span>
          </button>
        </div>
      </div>
    </div>
  );
};
