import React, { useEffect, useMemo, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import { subscribeCommandUpdates } from "../../api/sse";
import type { NodeRecord, ProjectRoot } from "../../api/types";
import { UiIcon } from "../ui/UiIcon";

export interface NodeProjectsModalProps {
  node: NodeRecord | null;
  isOpen: boolean;
  onClose: () => void;
}

interface ProjectRowDraft {
  uid: string;
  name: string;
  path: string;
}

interface RowValidationError {
  name?: string;
  path?: string;
}

let uidCounter = 0;
function makeUid(): string {
  uidCounter += 1;
  return `proj_${Date.now()}_${uidCounter}`;
}

function isTerminalCommandStatus(status: string): boolean {
  return (
    status === "succeeded" ||
    status === "failed" ||
    status === "cancelled" ||
    status === "rejected"
  );
}

function validateRows(rows: ProjectRowDraft[]): Map<string, RowValidationError> {
  const errors = new Map<string, RowValidationError>();
  const nameCounts = new Map<string, number>();

  for (const row of rows) {
    const name = row.name.trim();
    if (name) {
      nameCounts.set(name, (nameCounts.get(name) ?? 0) + 1);
    }
  }

  for (const row of rows) {
    const err: RowValidationError = {};
    const name = row.name.trim();
    const rootPath = row.path.trim();

    if (!name) {
      err.name = "项目名称不能为空";
    } else if (/[/\\]/.test(name)) {
      err.name = "项目名称不能包含 / 或 \\";
    } else if (name === "." || name === "..") {
      err.name = "项目名称不能为 . 或 ..";
    } else if ((nameCounts.get(name) ?? 0) > 1) {
      err.name = `项目名称 "${name}" 重复`;
    }

    if (!rootPath) {
      err.path = "项目绝对路径不能为空";
    }

    if (err.name || err.path) {
      errors.set(row.uid, err);
    }
  }

  return errors;
}

export const NodeProjectsModal: React.FC<NodeProjectsModalProps> = ({
  node,
  isOpen,
  onClose,
}) => {
  const queryClient = useQueryClient();

  const [rows, setRows] = useState<ProjectRowDraft[]>([]);
  const [showValidation, setShowValidation] = useState(false);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [commandState, setCommandState] = useState<{
    commandId: string;
    status: string;
    message?: string;
  } | null>(null);

  useEffect(() => {
    if (!isOpen || !node) return;
    const roots = node.telemetry?.project_roots;
    if (roots && roots.length > 0) {
      setRows(roots.map((r) => ({ uid: makeUid(), name: r.name, path: r.path })));
    } else {
      const legacyNames = node.telemetry?.projects ?? [];
      setRows(
        legacyNames.map((name) => ({
          uid: makeUid(),
          name,
          path: "",
        }))
      );
    }
    setShowValidation(false);
    setSubmitError(null);
    setCommandState(null);
  }, [isOpen, node]);

  useEffect(() => {
    if (!isOpen) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [isOpen, onClose]);

  useEffect(() => {
    const cmdId = commandState?.commandId;
    if (!cmdId || isTerminalCommandStatus(commandState.status)) return;

    const handleTerminal = (nextStatus: string, message?: string) => {
      setCommandState((prev) => {
        if (!prev || prev.commandId !== cmdId) return prev;
        return {
          ...prev,
          status: nextStatus,
          message: message || prev.message,
        };
      });
      if (nextStatus === "succeeded") {
        void queryClient.invalidateQueries({ queryKey: ["nodes"] });
      }
    };

    const unsub = subscribeCommandUpdates((ev) => {
      if (ev.command_id !== cmdId) return;
      handleTerminal(ev.status, ev.message || ev.reason || ev.error_code);
    });

    let pollCount = 0;
    const timer = window.setInterval(() => {
      if (pollCount >= 25) {
        window.clearInterval(timer);
        return;
      }
      pollCount += 1;
      void api
        .getCommand(cmdId)
        .then((cmd) => {
          if (isTerminalCommandStatus(cmd.status)) {
            handleTerminal(cmd.status, cmd.message || cmd.error_code);
            window.clearInterval(timer);
          } else {
            setCommandState((prev) =>
              prev && prev.commandId === cmdId ? { ...prev, status: cmd.status } : prev
            );
          }
        })
        .catch(() => {
          // Ignore transient polling failures
        });
    }, 1200);

    return () => {
      unsub();
      window.clearInterval(timer);
    };
  }, [commandState?.commandId, commandState?.status, queryClient]);

  const validationErrors = useMemo(() => validateRows(rows), [rows]);

  const saveMutation = useMutation({
    mutationFn: async (projects: ProjectRoot[]) => {
      if (!node) throw new Error("未选择目标节点");
      return api.updateNodeProjects(node.id, projects);
    },
    onSuccess: (res) => {
      setSubmitError(null);
      setCommandState({
        commandId: res.command_id,
        status: res.status || "dispatched",
      });
      void queryClient.invalidateQueries({ queryKey: ["nodes"] });
    },
    onError: (err) => {
      setSubmitError(
        err instanceof Error ? err.message : "下发项目白名单更新指令失败"
      );
    },
  });

  if (!isOpen || !node) return null;

  const handleAddRow = () => {
    setRows((prev) => [...prev, { uid: makeUid(), name: "", path: "" }]);
    setCommandState(null);
  };

  const handleUpdateRow = (
    uid: string,
    field: "name" | "path",
    value: string
  ) => {
    setRows((prev) =>
      prev.map((row) => (row.uid === uid ? { ...row, [field]: value } : row))
    );
    setCommandState(null);
    setSubmitError(null);
  };

  const handleRemoveRow = (uid: string) => {
    setRows((prev) => prev.filter((row) => row.uid !== uid));
    setCommandState(null);
    setSubmitError(null);
  };

  const handleSave = () => {
    setShowValidation(true);
    setSubmitError(null);
    if (validationErrors.size > 0) {
      return;
    }
    const payload: ProjectRoot[] = rows.map((row) => ({
      name: row.name.trim(),
      path: row.path.trim(),
    }));
    saveMutation.mutate(payload);
  };

  const isWaitingCommand =
    Boolean(commandState) && !isTerminalCommandStatus(commandState!.status);

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/45 backdrop-blur-xs p-4"
      onClick={onClose}
      role="dialog"
      aria-modal="true"
      aria-label={`项目白名单 - ${node.name}`}
    >
      <div
        className="w-full max-w-2xl max-h-[90vh] flex flex-col rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 shadow-2xl overflow-hidden"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between gap-3 border-b border-zinc-100 dark:border-zinc-800 px-6 py-4">
          <div className="flex items-center gap-2.5 min-w-0">
            <div className="rounded-xl bg-indigo-50 dark:bg-indigo-950/50 p-2 text-indigo-600 dark:text-indigo-400 shrink-0">
              <UiIcon name="folder" size={18} />
            </div>
            <div className="min-w-0">
              <h2 className="text-sm font-bold text-zinc-900 dark:text-zinc-100 truncate">
                项目白名单配置 · {node.name}
              </h2>
              <p className="text-[11px] text-zinc-500 dark:text-zinc-400">
                动态下发节点允许访问的项目根目录白名单（将校验路径存在性与安全性）
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="关闭弹窗"
            className="rounded-lg p-1.5 text-zinc-400 hover:bg-zinc-100 dark:hover:bg-zinc-800 hover:text-zinc-700 dark:hover:text-zinc-200"
          >
            <UiIcon name="x" size={16} />
          </button>
        </div>

        <div className="flex-1 overflow-y-auto px-6 py-4 space-y-3">
          {submitError && (
            <div className="flex items-start gap-2 rounded-xl border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 px-3 py-2 text-xs text-rose-700 dark:text-rose-300">
              <UiIcon name="alert-triangle" size={14} className="shrink-0 mt-0.5" />
              <span>{submitError}</span>
            </div>
          )}

          {commandState && (
            <div
              className={`flex items-start gap-2 rounded-xl border px-3 py-2.5 text-xs ${
                commandState.status === "succeeded"
                  ? "border-emerald-200 dark:border-emerald-800/60 bg-emerald-50 dark:bg-emerald-950/30 text-emerald-700 dark:text-emerald-300"
                  : commandState.status === "failed" ||
                      commandState.status === "rejected" ||
                      commandState.status === "cancelled"
                    ? "border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 text-rose-700 dark:text-rose-300"
                    : "border-indigo-200 dark:border-indigo-800/60 bg-indigo-50/70 dark:bg-indigo-950/30 text-indigo-700 dark:text-indigo-300"
              }`}
            >
              <UiIcon
                name={
                  commandState.status === "succeeded"
                    ? "check-circle"
                    : commandState.status === "failed" ||
                        commandState.status === "rejected" ||
                        commandState.status === "cancelled"
                      ? "alert-triangle"
                      : "loader"
                }
                size={15}
                className={`shrink-0 mt-0.5 ${isWaitingCommand ? "animate-spin" : ""}`}
              />
              <div className="min-w-0 space-y-0.5">
                <div className="font-semibold">
                  {commandState.status === "succeeded"
                    ? "节点白名单已更新并生效"
                    : commandState.status === "failed" ||
                        commandState.status === "rejected" ||
                        commandState.status === "cancelled"
                      ? `节点执行失败 (${commandState.status})`
                      : `已向节点下发更新指令 (${commandState.status})`}
                </div>
                {commandState.message && (
                  <div className="font-mono text-[11px] break-words">
                    {commandState.message}
                  </div>
                )}
                <div className="font-mono text-[10px] opacity-75">
                  command_id: {commandState.commandId}
                </div>
              </div>
            </div>
          )}

          <div className="flex items-center justify-between">
            <span className="text-xs font-medium text-zinc-700 dark:text-zinc-300">
              授权根目录列表 ({rows.length})
            </span>
            <button
              type="button"
              onClick={handleAddRow}
              className="inline-flex items-center gap-1 rounded-lg border border-indigo-200 dark:border-indigo-800/60 bg-indigo-50/70 dark:bg-indigo-950/40 px-2.5 py-1 text-[11px] font-semibold text-indigo-700 dark:text-indigo-300 hover:bg-indigo-100 dark:hover:bg-indigo-900/50 transition-colors"
            >
              <UiIcon name="plus" size={12} />
              <span>添加项目目录</span>
            </button>
          </div>

          {rows.length === 0 ? (
            <div className="rounded-xl border border-dashed border-zinc-200 dark:border-zinc-800 py-8 text-center text-xs text-zinc-400">
              当前未配置任何项目目录，点击「添加项目目录」新增白名单条目，或保存以清空白名单。
            </div>
          ) : (
            <div className="space-y-2.5">
              {rows.map((row, idx) => {
                const rowErr = showValidation ? validationErrors.get(row.uid) : undefined;
                return (
                  <div
                    key={row.uid}
                    className="rounded-xl border border-zinc-200 dark:border-zinc-800 bg-zinc-50/70 dark:bg-zinc-950/40 p-3 space-y-2"
                  >
                    <div className="grid grid-cols-1 sm:grid-cols-12 gap-2.5 items-start">
                      <div className="sm:col-span-4">
                        <label className="block text-[10.5px] font-medium text-zinc-500 dark:text-zinc-400 mb-1">
                          项目别名 #{idx + 1} *
                        </label>
                        <input
                          type="text"
                          value={row.name}
                          onChange={(e) => handleUpdateRow(row.uid, "name", e.target.value)}
                          placeholder="例如 agent-fleet"
                          className={`w-full rounded-lg border bg-white dark:bg-zinc-900 px-2.5 py-1.5 font-mono text-xs text-zinc-900 dark:text-zinc-100 focus:outline-none ${
                            rowErr?.name
                              ? "border-rose-400 focus:border-rose-500"
                              : "border-zinc-200 dark:border-zinc-700 focus:border-indigo-500"
                          }`}
                        />
                        {rowErr?.name && (
                          <p className="mt-1 text-[10.5px] text-rose-600 dark:text-rose-400">
                            {rowErr.name}
                          </p>
                        )}
                      </div>

                      <div className="sm:col-span-7">
                        <label className="block text-[10.5px] font-medium text-zinc-500 dark:text-zinc-400 mb-1">
                          节点本地绝对路径 *
                        </label>
                        <input
                          type="text"
                          value={row.path}
                          onChange={(e) => handleUpdateRow(row.uid, "path", e.target.value)}
                          placeholder="例如 /workspace/agent-fleet 或 E:\\code\\agent-fleet"
                          className={`w-full rounded-lg border bg-white dark:bg-zinc-900 px-2.5 py-1.5 font-mono text-xs text-zinc-900 dark:text-zinc-100 focus:outline-none ${
                            rowErr?.path
                              ? "border-rose-400 focus:border-rose-500"
                              : "border-zinc-200 dark:border-zinc-700 focus:border-indigo-500"
                          }`}
                        />
                        {rowErr?.path && (
                          <p className="mt-1 text-[10.5px] text-rose-600 dark:text-rose-400">
                            {rowErr.path}
                          </p>
                        )}
                      </div>

                      <div className="sm:col-span-1 flex sm:justify-end sm:pt-5">
                        <button
                          type="button"
                          onClick={() => handleRemoveRow(row.uid)}
                          title="移除该条目"
                          aria-label={`移除项目 ${row.name || idx + 1}`}
                          className="rounded-lg p-1.5 text-zinc-400 hover:bg-rose-50 hover:text-rose-600 dark:hover:bg-rose-950/40 dark:hover:text-rose-400 transition-colors"
                        >
                          <UiIcon name="trash" size={14} />
                        </button>
                      </div>
                    </div>
                  </div>
                );
              })}
            </div>
          )}

          {showValidation && validationErrors.size > 0 && (
            <div className="rounded-xl border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 px-3 py-2 text-[11px] text-rose-700 dark:text-rose-300">
              请先修正上方标红的字段（项目名称需唯一、非空且不含 /、\、.、..；路径不能为空）。
            </div>
          )}
        </div>

        <div className="flex items-center justify-between gap-2 border-t border-zinc-100 dark:border-zinc-800 bg-zinc-50/70 dark:bg-zinc-950/40 px-6 py-3.5">
          <span className="text-[11px] text-zinc-400">
            {node.status === "online"
              ? "节点在线，保存后立即下发并校验"
              : "节点当前离线，指令将排队等待执行"}
          </span>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={onClose}
              className="rounded-xl border border-zinc-200 dark:border-zinc-700 px-3.5 py-2 text-xs font-medium text-zinc-600 dark:text-zinc-300 hover:bg-zinc-100 dark:hover:bg-zinc-800"
            >
              关闭
            </button>
            <button
              type="button"
              disabled={saveMutation.isPending || isWaitingCommand}
              onClick={handleSave}
              className="inline-flex items-center gap-1.5 rounded-xl bg-indigo-600 hover:bg-indigo-500 px-4 py-2 text-xs font-semibold text-white disabled:opacity-50"
            >
              {(saveMutation.isPending || isWaitingCommand) && (
                <UiIcon name="loader" size={13} className="animate-spin" />
              )}
              <span>保存并下发</span>
            </button>
          </div>
        </div>
      </div>
    </div>
  );
};

export default NodeProjectsModal;
