import React, { useEffect, useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { api } from "../../api/client";
import type { EnrollTokenResponse } from "../../api/types";
import { copyToClipboard } from "../../utils/clipboard";
import { UiIcon } from "../ui/UiIcon";

export interface NodeEnrollModalProps {
  isOpen: boolean;
  onClose: () => void;
  onError?: (message: string) => void;
}

export const NodeEnrollModal: React.FC<NodeEnrollModalProps> = ({
  isOpen,
  onClose,
  onError,
}) => {
  const [nodeLabel, setNodeLabel] = useState("");
  const [enrollResult, setEnrollResult] = useState<EnrollTokenResponse | null>(null);
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    if (!isOpen) return;
    setNodeLabel("");
    setEnrollResult(null);
    setCopied(false);
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      e.preventDefault();
      onClose();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [isOpen, onClose]);

  const enrollMutation = useMutation({
    mutationFn: (label?: string) => api.createEnrollToken(label),
    onSuccess: (data) => {
      setEnrollResult(data);
    },
    onError: (err) => {
      onError?.(err instanceof Error ? err.message : "生成接入令牌失败");
    },
  });

  if (!isOpen) return null;

  const origin =
    typeof window !== "undefined" ? window.location.origin : "http://127.0.0.1:8790";
  const enrollCommand = enrollResult
    ? enrollResult.command?.trim() ||
      `agf node init --hub ${origin} --token ${enrollResult.token} --name ${
        nodeLabel.trim() || "my-node"
      }`
    : "";

  const handleCopyCommand = async () => {
    if (!enrollCommand) return;
    const ok = await copyToClipboard(enrollCommand);
    if (!ok) return;
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/45 backdrop-blur-xs p-4"
      onClick={onClose}
      role="dialog"
      aria-modal="true"
      aria-label="添加节点"
    >
      <div
        className="w-full max-w-lg rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-6 shadow-2xl space-y-4"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2.5">
            <div className="rounded-xl bg-indigo-50 dark:bg-indigo-950/50 p-2 text-indigo-600 dark:text-indigo-400">
              <UiIcon name="terminal" size={18} />
            </div>
            <div>
              <h2 className="text-sm font-bold text-zinc-900 dark:text-zinc-100">
                添加计算节点
              </h2>
              <p className="text-[11px] text-zinc-500 dark:text-zinc-400">
                生成一次性接入令牌并在目标机器上运行初始化命令
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="关闭添加节点弹窗"
            className="rounded-lg p-1.5 text-zinc-400 hover:bg-zinc-100 dark:hover:bg-zinc-800 hover:text-zinc-700 dark:hover:text-zinc-200"
          >
            <UiIcon name="x" size={16} />
          </button>
        </div>

        <div>
          <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300 mb-1.5">
            节点名称（可选标签）
          </label>
          <div className="flex gap-2">
            <input
              type="text"
              value={nodeLabel}
              onChange={(e) => setNodeLabel(e.target.value)}
              placeholder="例如 mac-studio 或 gpu-worker-01"
              className="flex-1 rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-2 text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
            />
            <button
              type="button"
              disabled={enrollMutation.isPending}
              onClick={() =>
                enrollMutation.mutate(nodeLabel.trim() || undefined)
              }
              className="inline-flex items-center gap-1.5 rounded-xl bg-indigo-600 hover:bg-indigo-500 px-3.5 py-2 text-xs font-semibold text-white disabled:opacity-60"
            >
              {enrollMutation.isPending && (
                <UiIcon name="loader" size={13} className="animate-spin" />
              )}
              <span>{enrollResult ? "重新生成" : "生成命令"}</span>
            </button>
          </div>
        </div>

        {enrollResult && (
          <div className="space-y-2.5 rounded-xl border border-zinc-200 dark:border-zinc-800 bg-zinc-50 dark:bg-zinc-950 p-4">
            <div className="flex items-center justify-between text-[11px] text-zinc-500 dark:text-zinc-400">
              <span>在目标节点终端执行以下命令：</span>
              <span className="font-mono">
                过期时间：{new Date(enrollResult.expires_at).toLocaleString()}
              </span>
            </div>

            <pre className="overflow-x-auto rounded-lg bg-zinc-900 text-zinc-100 p-3 font-mono text-xs leading-relaxed">
              {enrollCommand}
            </pre>

            <div className="flex items-center justify-between pt-1">
              <span className="text-[11px] font-mono text-zinc-400 truncate max-w-[260px]">
                Token: {enrollResult.token}
              </span>
              <button
                type="button"
                onClick={() => void handleCopyCommand()}
                className="inline-flex items-center gap-1.5 rounded-lg bg-zinc-200/80 dark:bg-zinc-800 hover:bg-zinc-300/80 dark:hover:bg-zinc-700 px-3 py-1.5 text-xs font-medium text-zinc-800 dark:text-zinc-200 transition-colors"
              >
                <UiIcon name={copied ? "check" : "copy"} size={13} />
                <span>{copied ? "已复制" : "复制命令"}</span>
              </button>
            </div>
          </div>
        )}
      </div>
    </div>
  );
};
