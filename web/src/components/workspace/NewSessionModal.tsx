import React, { useEffect, useMemo, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import type { AGYSlotSummary, Engine, NodeRecord } from "../../api/types";
import { formatEngine, SELECTABLE_ENGINES } from "../../utils/format";
import { UiIcon } from "../ui/UiIcon";

export interface NewSessionModalProps {
  isOpen: boolean;
  nodes: NodeRecord[];
  onClose: () => void;
  onCreated: (sessionId: string) => void;
}

const AGY_SLOT_NUMBERS = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10] as const;

export const NewSessionModal: React.FC<NewSessionModalProps> = ({
  isOpen,
  nodes,
  onClose,
  onCreated,
}) => {
  const queryClient = useQueryClient();

  const [selectedNodeId, setSelectedNodeId] = useState("");
  const [selectedEngine, setSelectedEngine] = useState<Engine>("claude_code");
  const [selectedProject, setSelectedProject] = useState("");
  const [customProject, setCustomProject] = useState("");
  const [accountSlot, setAccountSlot] = useState<number | undefined>(undefined);
  const [sessionTitle, setSessionTitle] = useState("");
  const [initialPrompt, setInitialPrompt] = useState("");
  const [useWorktree, setUseWorktree] = useState(false);
  const [createError, setCreateError] = useState<string | null>(null);

  const nodeById = useMemo(() => {
    const map = new Map<string, NodeRecord>();
    for (const n of nodes) map.set(n.id, n);
    return map;
  }, [nodes]);

  useEffect(() => {
    if (!isOpen || nodes.length === 0) return;
    const current = nodeById.get(selectedNodeId);
    const chosen = current || nodes.find((n) => n.status === "online") || nodes[0];
    if (!chosen) return;
    if (chosen.id !== selectedNodeId) {
      setSelectedNodeId(chosen.id);
    }
    const projects = chosen.telemetry?.projects ?? [];
    if (projects.length > 0 && !projects.includes(selectedProject) && selectedProject !== "__custom__") {
      setSelectedProject(projects[0]);
    }
    const engines = chosen.telemetry?.engines ?? {};
    if (!engines[selectedEngine]) {
      const detected = SELECTABLE_ENGINES.find((e) => engines[e]);
      if (detected) setSelectedEngine(detected);
    }
  }, [isOpen, nodes, nodeById, selectedNodeId, selectedProject, selectedEngine]);

  const selectedModalNode = nodeById.get(selectedNodeId);
  const modalProjects = selectedModalNode?.telemetry?.projects ?? [];

  const agySlotMap = useMemo(() => {
    const map = new Map<number, AGYSlotSummary>();
    for (const s of selectedModalNode?.telemetry?.agy_slots ?? []) {
      map.set(s.slot, s);
    }
    return map;
  }, [selectedModalNode]);

  // Pre-select first logged-in AGY slot if none chosen yet when switching to agy
  useEffect(() => {
    if (selectedEngine !== "agy") return;
    if (accountSlot !== undefined) return;
    const slots = selectedModalNode?.telemetry?.agy_slots ?? [];
    const firstLoggedIn = slots.find((s) => s.logged_in);
    if (firstLoggedIn) {
      setAccountSlot(firstLoggedIn.slot);
    }
  }, [selectedEngine, accountSlot, selectedModalNode]);

  const createSessionMutation = useMutation({
    mutationFn: () => {
      const projects = selectedModalNode?.telemetry?.projects ?? [];
      const finalProject =
        projects.length > 0 && selectedProject !== "__custom__"
          ? selectedProject
          : customProject.trim();

      if (!selectedNodeId) throw new Error("请选择目标计算节点");
      if (!finalProject) throw new Error("请选择或输入项目目录");

      return api.createSession({
        node_id: selectedNodeId,
        engine: selectedEngine,
        project: finalProject,
        title: sessionTitle.trim() || undefined,
        prompt: initialPrompt.trim() || undefined,
        use_worktree: useWorktree,
        account_slot: selectedEngine === "agy" ? accountSlot : undefined,
      });
    },
    onSuccess: (res) => {
      setCreateError(null);
      setSessionTitle("");
      setInitialPrompt("");
      setUseWorktree(false);
      onClose();
      void queryClient.invalidateQueries({ queryKey: ["sessions"] });
      if (res.session?.id) {
        onCreated(res.session.id);
        void queryClient.invalidateQueries({
          queryKey: ["session-events", res.session.id],
        });
      }
    },
    onError: (err) => {
      setCreateError(err instanceof Error ? err.message : "创建对话失败");
    },
  });

  if (!isOpen) return null;

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/45 backdrop-blur-xs p-4"
      onClick={onClose}
      role="dialog"
      aria-modal="true"
      aria-label="新建对话"
    >
      <div
        className="w-full max-w-lg max-h-[90vh] overflow-y-auto rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-6 shadow-2xl space-y-4"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2.5">
            <div className="rounded-xl bg-indigo-50 dark:bg-indigo-950/50 p-2 text-indigo-600 dark:text-indigo-400">
              <UiIcon name="sparkles" size={18} />
            </div>
            <div>
              <h2 className="text-sm font-bold text-zinc-900 dark:text-zinc-100">
                新建 Agent 对话
              </h2>
              <p className="text-[11px] text-zinc-500 dark:text-zinc-400">
                选择计算节点、白名单项目目录与执行引擎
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

        {createError && (
          <div className="flex items-start gap-2 rounded-xl border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 px-3 py-2 text-xs text-rose-700 dark:text-rose-300">
            <UiIcon name="alert-triangle" size={14} className="shrink-0 mt-0.5" />
            <span>{createError}</span>
          </div>
        )}

        <div className="space-y-3.5">
          {/* Node Selector */}
          <div>
            <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300 mb-1">
              目标节点
            </label>
            <select
              value={selectedNodeId}
              onChange={(e) => {
                const nextId = e.target.value;
                setSelectedNodeId(nextId);
                const nextNode = nodeById.get(nextId);
                const nextProjects = nextNode?.telemetry?.projects ?? [];
                setSelectedProject(nextProjects[0] || "__custom__");
                setAccountSlot(undefined);
              }}
              className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-2 text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
            >
              {nodes.length === 0 ? (
                <option value="">暂无可用节点</option>
              ) : (
                nodes.map((node) => (
                  <option key={node.id} value={node.id}>
                    {node.name} ({node.status === "online" ? "在线" : "离线"} ·{" "}
                    {node.telemetry?.os || "unknown"})
                  </option>
                ))
              )}
            </select>
          </div>

          {/* Project Selector */}
          <div>
            <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300 mb-1">
              项目目录
            </label>
            {modalProjects.length > 0 && (
              <select
                value={selectedProject}
                onChange={(e) => setSelectedProject(e.target.value)}
                className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-2 text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
              >
                {modalProjects.map((proj) => (
                  <option key={proj} value={proj}>
                    {proj}
                  </option>
                ))}
                <option value="__custom__">自定义项目路径...</option>
              </select>
            )}
            {(modalProjects.length === 0 || selectedProject === "__custom__") && (
              <input
                type="text"
                value={customProject}
                onChange={(e) => setCustomProject(e.target.value)}
                placeholder="输入授权项目名或路径"
                className="mt-2 w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-2 text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
              />
            )}
          </div>

          {/* Engine Selector */}
          <div>
            <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300 mb-1.5">
              Agent 引擎
            </label>
            <div className="grid grid-cols-3 gap-2 sm:grid-cols-5">
              {SELECTABLE_ENGINES.map((engine) => {
                const detected = selectedModalNode?.telemetry?.engines?.[engine];
                const active = selectedEngine === engine;
                return (
                  <button
                    key={engine}
                    type="button"
                    onClick={() => setSelectedEngine(engine)}
                    className={`flex flex-col items-center justify-center rounded-xl border px-2 py-2 text-[11px] font-medium transition-all ${
                      active
                        ? "border-indigo-500 bg-indigo-50 dark:bg-indigo-950/50 text-indigo-700 dark:text-indigo-300"
                        : "border-zinc-200 dark:border-zinc-800 bg-zinc-50 dark:bg-zinc-950 text-zinc-600 dark:text-zinc-400 hover:border-zinc-300 dark:hover:border-zinc-700"
                    }`}
                  >
                    <span>{formatEngine(engine)}</span>
                    <span
                      className={`mt-0.5 text-[9px] ${
                        detected
                          ? "text-emerald-600 dark:text-emerald-400"
                          : "text-zinc-400"
                      }`}
                    >
                      {detected ? "已就绪" : "未探测"}
                    </span>
                  </button>
                );
              })}
            </div>
          </div>

          {/* Native AGY 1-10 Account Slot Selector */}
          {selectedEngine === "agy" && (
            <div className="rounded-xl border border-zinc-200 dark:border-zinc-800 bg-zinc-50/70 dark:bg-zinc-950/60 p-3 space-y-2">
              <div className="flex items-center justify-between">
                <span className="text-xs font-medium text-zinc-800 dark:text-zinc-200 flex items-center gap-1.5">
                  <UiIcon name="users" size={13} className="text-indigo-500" />
                  <span>Native AGY 账号槽位 (1–10)</span>
                </span>
                {accountSlot !== undefined && (
                  <button
                    type="button"
                    onClick={() => setAccountSlot(undefined)}
                    className="text-[11px] text-zinc-500 hover:text-zinc-700 dark:hover:text-zinc-300"
                  >
                    清除槽位选择
                  </button>
                )}
              </div>
              <div className="grid grid-cols-5 gap-1.5">
                {AGY_SLOT_NUMBERS.map((slotNum) => {
                  const info = agySlotMap.get(slotNum);
                  const loggedIn = info?.logged_in ?? false;
                  const active = accountSlot === slotNum;
                  return (
                    <button
                      key={slotNum}
                      type="button"
                      title={
                        info?.account_hint
                          ? `Slot ${slotNum}: ${info.account_hint}`
                          : `Slot ${slotNum}`
                      }
                      onClick={() =>
                        setAccountSlot(active ? undefined : slotNum)
                      }
                      className={`flex flex-col items-center rounded-lg border px-1.5 py-1.5 text-[10px] transition-all ${
                        active
                          ? "border-indigo-500 bg-indigo-50 dark:bg-indigo-950/50 text-indigo-700 dark:text-indigo-300"
                          : "border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 text-zinc-600 dark:text-zinc-400 hover:border-zinc-300 dark:hover:border-zinc-700"
                      }`}
                    >
                      <span className="font-mono font-semibold">#{slotNum}</span>
                      <span
                        className={`mt-0.5 inline-flex items-center gap-1 text-[9px] truncate max-w-full ${
                          loggedIn
                            ? "text-emerald-600 dark:text-emerald-400"
                            : "text-zinc-400"
                        }`}
                      >
                        <span
                          className={`h-1.5 w-1.5 rounded-full shrink-0 ${
                            loggedIn ? "bg-emerald-500" : "bg-zinc-300 dark:bg-zinc-700"
                          }`}
                        />
                        <span className="truncate">
                          {loggedIn ? info?.account_hint || "已登录" : "未登录"}
                        </span>
                      </span>
                    </button>
                  );
                })}
              </div>
            </div>
          )}

          {/* Directory Mode: default original project dir + optional git worktree */}
          <label className="flex items-start gap-2.5 rounded-xl border border-zinc-200 dark:border-zinc-800 bg-zinc-50/70 dark:bg-zinc-950/50 px-3.5 py-2.5 cursor-pointer">
            <input
              type="checkbox"
              checked={useWorktree}
              onChange={(e) => setUseWorktree(e.target.checked)}
              className="mt-0.5 h-4 w-4 rounded border-zinc-300 text-indigo-600 focus:ring-indigo-500"
            />
            <div className="text-xs">
              <div className="font-medium text-zinc-800 dark:text-zinc-200 flex items-center gap-1.5">
                <UiIcon name="git-branch" size={13} className="text-indigo-500" />
                <span>使用 git worktree 隔离</span>
              </div>
              <div className="text-[11px] text-zinc-500 dark:text-zinc-400 mt-0.5">
                默认直接在原项目目录执行；勾选后将为本会话创建独立 worktree。
              </div>
            </div>
          </label>

          {/* Optional Title */}
          <div>
            <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300 mb-1">
              会话标题（可选）
            </label>
            <input
              type="text"
              value={sessionTitle}
              onChange={(e) => setSessionTitle(e.target.value)}
              placeholder="留空则由系统自动生成"
              className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-2 text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
            />
          </div>

          {/* Optional Initial Prompt */}
          <div>
            <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300 mb-1">
              初始提示词（可选）
            </label>
            <textarea
              rows={3}
              value={initialPrompt}
              onChange={(e) => setInitialPrompt(e.target.value)}
              placeholder="输入启动后立即发送的首条任务指令..."
              className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-2 text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none resize-none"
            />
          </div>
        </div>

        <div className="flex items-center justify-end gap-2 pt-2 border-t border-zinc-100 dark:border-zinc-800">
          <button
            type="button"
            onClick={onClose}
            className="rounded-xl border border-zinc-200 dark:border-zinc-700 px-3.5 py-2 text-xs font-medium text-zinc-600 dark:text-zinc-300 hover:bg-zinc-100 dark:hover:bg-zinc-800"
          >
            取消
          </button>
          <button
            type="button"
            disabled={createSessionMutation.isPending || nodes.length === 0}
            onClick={() => createSessionMutation.mutate()}
            className="inline-flex items-center gap-1.5 rounded-xl bg-indigo-600 hover:bg-indigo-500 px-4 py-2 text-xs font-semibold text-white disabled:opacity-50"
          >
            {createSessionMutation.isPending && (
              <UiIcon name="loader" size={13} className="animate-spin" />
            )}
            <span>启动对话</span>
          </button>
        </div>
      </div>
    </div>
  );
};

export default NewSessionModal;
