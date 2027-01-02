import React, { useEffect, useMemo, useRef, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import type { AGYSlotSummary, Engine, NodeRecord, SessionSummary } from "../../api/types";
import { formatEngine, SELECTABLE_ENGINES } from "../../utils/format";
import {
  AGY_SLOT_NUMBERS,
  getAvailableRotationGroups,
  getSlotQuotaSummary,
  getSlotStatus,
  isHealthyAGYSlot,
  quotaTextColorClass,
} from "../agy/agyUtils";
import { Tag } from "../ui/Tag";
import { UiIcon } from "../ui/UiIcon";
import { RemoteDirBrowser } from "./RemoteDirBrowser";
import type { SessionCloneDraft } from "./sessionClone";

export interface NewSessionModalProps {
  isOpen: boolean;
  nodes: NodeRecord[];
  initialDraft?: SessionCloneDraft | null;
  onClose: () => void;
  onCreated: (session: SessionSummary) => void;
}

export const NewSessionModal: React.FC<NewSessionModalProps> = ({
  isOpen,
  nodes,
  initialDraft = null,
  onClose,
  onCreated,
}) => {
  const queryClient = useQueryClient();

  const [selectedNodeId, setSelectedNodeId] = useState("");
  const [selectedEngine, setSelectedEngine] = useState<Engine>("claude_code");
  const [selectedProject, setSelectedProject] = useState("");
  const [customProject, setCustomProject] = useState("");
  const [workDir, setWorkDir] = useState("");
  const [showDirBrowser, setShowDirBrowser] = useState(false);
  const [accountSlot, setAccountSlot] = useState<number | undefined>(undefined);
  const [agyMode, setAgyMode] = useState<"slot" | "group">("slot");
  const [rotationGroup, setRotationGroup] = useState("");
  const [modelName, setModelName] = useState("");
  const [effortLevel, setEffortLevel] = useState("");
  const [runMode, setRunMode] = useState("");
  const [sessionTitle, setSessionTitle] = useState("");
  const [initialPrompt, setInitialPrompt] = useState("");
  const [useWorktree, setUseWorktree] = useState(false);
  const [createError, setCreateError] = useState<string | null>(null);
  const userPickedEngineRef = useRef(false);

  const nodeById = useMemo(() => {
    const map = new Map<string, NodeRecord>();
    for (const n of nodes) map.set(n.id, n);
    return map;
  }, [nodes]);

  useEffect(() => {
    if (!isOpen) {
      userPickedEngineRef.current = false;
      return;
    }
    if (initialDraft) {
      userPickedEngineRef.current = true;
      const targetNodeId =
        initialDraft.node_id && nodeById.has(initialDraft.node_id)
          ? initialDraft.node_id
          : nodes.find((n) => n.status === "online")?.id ||
            nodes[0]?.id ||
            "";
      setSelectedNodeId(targetNodeId);
      setSelectedEngine(initialDraft.engine);
      const knownProjects = nodeById.get(targetNodeId)?.telemetry?.projects ?? [];
      if (
        initialDraft.project &&
        (knownProjects.length === 0 || !knownProjects.includes(initialDraft.project))
      ) {
        setSelectedProject("__custom__");
        setCustomProject(initialDraft.project);
      } else {
        setSelectedProject(initialDraft.project || knownProjects[0] || "");
        setCustomProject("");
      }
      setUseWorktree(initialDraft.use_worktree);
      setAgyMode(initialDraft.agy_mode);
      setAccountSlot(initialDraft.account_slot);
      setRotationGroup(initialDraft.rotation_group);
      setModelName(initialDraft.model);
      setEffortLevel(initialDraft.effort);
      setRunMode(initialDraft.mode);
      setSessionTitle(initialDraft.title);
      setWorkDir("");
      setInitialPrompt("");
      setShowDirBrowser(false);
      setCreateError(null);
      return;
    }
    const defaultNode = nodes.find((n) => n.status === "online") || nodes[0];
    const defaultProjects = defaultNode?.telemetry?.projects ?? [];
    setSelectedNodeId(defaultNode?.id || "");
    setSelectedProject(defaultProjects[0] || "");
    setCustomProject("");
    setUseWorktree(false);
    setAgyMode("slot");
    setAccountSlot(undefined);
    setRotationGroup("");
    setModelName("");
    setEffortLevel("");
    setRunMode("");
    setSessionTitle("");
    setInitialPrompt("");
    setWorkDir("");
    setShowDirBrowser(false);
    setCreateError(null);
  }, [isOpen, initialDraft]);

  useEffect(() => {
    if (!isOpen || initialDraft || nodes.length === 0) return;
    const current = nodeById.get(selectedNodeId);
    const chosen = current || nodes.find((n) => n.status === "online") || nodes[0];
    if (!chosen) return;
    if (chosen.id !== selectedNodeId) {
      userPickedEngineRef.current = false;
      setSelectedNodeId(chosen.id);
    }
    const projects = chosen.telemetry?.projects ?? [];
    if (
      projects.length > 0 &&
      selectedProject !== "__custom__" &&
      (!selectedProject || !projects.includes(selectedProject))
    ) {
      setSelectedProject(projects[0]);
    }
    if (!userPickedEngineRef.current) {
      const engines = chosen.telemetry?.engines ?? {};
      if (!engines[selectedEngine]) {
        const detected = SELECTABLE_ENGINES.find((e) => engines[e]);
        if (detected) {
          if ((selectedEngine === "agy") !== (detected === "agy")) {
            setRunMode("");
          }
          setSelectedEngine(detected);
        }
      }
    }
  }, [isOpen, nodes, nodeById, selectedNodeId, selectedProject, selectedEngine]);

  const selectedModalNode = nodeById.get(selectedNodeId);
  const modalProjects = selectedModalNode?.telemetry?.projects ?? [];

  const rawAgySlots = selectedModalNode?.telemetry?.agy_slots;
  const reportedAgySlots = useMemo(
    () =>
      (rawAgySlots ?? [])
        .filter((s) => s.slot >= 1)
        .slice()
        .sort((a, b) => a.slot - b.slot),
    [rawAgySlots]
  );

  const agySlotMap = useMemo(() => {
    const map = new Map<number, AGYSlotSummary>();
    for (const s of reportedAgySlots) {
      map.set(s.slot, s);
    }
    return map;
  }, [reportedAgySlots]);

  const availableRotationGroups = useMemo(
    () => getAvailableRotationGroups(selectedModalNode?.telemetry?.agy_slots),
    [selectedModalNode]
  );

  // Pre-select first logged-in AGY slot or rotation group when switching to agy,
  // preserving the operator's current selection unless it disappears from telemetry.
  useEffect(() => {
    if (selectedEngine !== "agy") return;
    if (agyMode === "slot") {
      if (reportedAgySlots.length === 0) {
        if (accountSlot !== undefined) {
          setAccountSlot(undefined);
        }
        return;
      }
      if (accountSlot !== undefined && agySlotMap.has(accountSlot)) {
        return;
      }
      const firstLoggedIn =
        reportedAgySlots.find((s) => isHealthyAGYSlot(s)) ??
        reportedAgySlots.find((s) => s.logged_in);
      setAccountSlot(firstLoggedIn?.slot);
    } else if (agyMode === "group") {
      if (rotationGroup && availableRotationGroups.some((g) => g.group === rotationGroup)) {
        return;
      }
      setRotationGroup(availableRotationGroups[0]?.group ?? "");
    }
  }, [
    selectedEngine,
    agyMode,
    accountSlot,
    rotationGroup,
    reportedAgySlots,
    agySlotMap,
    availableRotationGroups,
  ]);

  const createSessionMutation = useMutation({
    mutationFn: () => {
      const projects = selectedModalNode?.telemetry?.projects ?? [];
      const finalProject =
        projects.length > 0 && selectedProject !== "__custom__"
          ? selectedProject
          : customProject.trim();

      if (!selectedNodeId) throw new Error("请选择目标计算节点");
      if (!finalProject) throw new Error("请选择或输入项目目录");
      if (selectedEngine === "agy" && agyMode === "group" && !rotationGroup.trim()) {
        throw new Error("请选择一个自动轮换分组");
      }

      const agyPayload =
        selectedEngine === "agy"
          ? agyMode === "group"
            ? { rotation_group: rotationGroup.trim() }
            : accountSlot !== undefined
              ? { account_slot: accountSlot }
              : {}
          : {};

      return api.createSession({
        node_id: selectedNodeId,
        engine: selectedEngine,
        project: finalProject,
        work_dir: workDir.trim() || undefined,
        title: sessionTitle.trim() || undefined,
        prompt: initialPrompt.trim() || undefined,
        use_worktree: workDir.trim() ? false : useWorktree,
        model: modelName.trim() || undefined,
        effort: effortLevel || undefined,
        mode: runMode || undefined,
        ...agyPayload,
      });
    },
    onSuccess: (res) => {
      setCreateError(null);
      setSessionTitle("");
      setInitialPrompt("");
      setWorkDir("");
      setShowDirBrowser(false);
      setModelName("");
      setEffortLevel("");
      setRunMode("");
      setUseWorktree(false);
      if (res.session?.id) {
        onCreated(res.session);
        void queryClient.invalidateQueries({
          queryKey: ["session-events", res.session.id],
        });
      }
      onClose();
    },
    onError: (err) => {
      setCreateError(err instanceof Error ? err.message : "创建对话失败");
    },
  });

  useEffect(() => {
    if (!isOpen) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      if (showDirBrowser || createSessionMutation.isPending) return;
      e.preventDefault();
      onClose();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [isOpen, showDirBrowser, createSessionMutation.isPending, onClose]);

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
        className={`w-full ${
          selectedEngine === "agy" ? "max-w-xl" : "max-w-lg"
        } max-h-[90vh] overflow-y-auto rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-6 shadow-2xl space-y-4`}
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
                userPickedEngineRef.current = false;
                setSelectedNodeId(nextId);
                const nextNode = nodeById.get(nextId);
                const nextProjects = nextNode?.telemetry?.projects ?? [];
                setSelectedProject(nextProjects[0] || "__custom__");
                setWorkDir("");
                setShowDirBrowser(false);
                setAccountSlot(undefined);
                setRotationGroup("");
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

          {/* Project & Remote Dir Browser Selector */}
          <div className="space-y-2">
            <div className="flex items-center justify-between gap-2">
              <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300">
                项目目录 / 工作路径
              </label>
              <button
                type="button"
                disabled={!selectedNodeId}
                onClick={() => setShowDirBrowser((v) => !v)}
                className={`inline-flex items-center gap-1 rounded-lg border px-2.5 py-1 text-[11px] font-medium transition-colors disabled:opacity-40 ${
                  showDirBrowser
                    ? "border-indigo-500 bg-indigo-50 dark:bg-indigo-950/50 text-indigo-700 dark:text-indigo-300"
                    : "border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 text-zinc-600 dark:text-zinc-300 hover:border-indigo-400 hover:text-indigo-600 dark:hover:text-indigo-400"
                }`}
              >
                <UiIcon name="folder" size={12} />
                <span>{showDirBrowser ? "收起远端目录" : "浏览远端目录"}</span>
              </button>
            </div>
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
                className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-2 text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
              />
            )}
            {workDir && (
              <div className="flex items-center justify-between gap-2 rounded-lg border border-indigo-200/80 dark:border-indigo-900/60 bg-indigo-50/50 dark:bg-indigo-950/30 px-2.5 py-1.5 text-[11px]">
                <div className="flex items-center gap-1.5 min-w-0">
                  <UiIcon name="folder" size={12} className="shrink-0 text-indigo-500" />
                  <span className="text-zinc-500 dark:text-zinc-400 shrink-0">work_dir:</span>
                  <span className="font-mono text-zinc-800 dark:text-zinc-200 truncate" title={workDir}>
                    {workDir}
                  </span>
                </div>
                <button
                  type="button"
                  onClick={() => setWorkDir("")}
                  title="清除 work_dir"
                  className="rounded p-0.5 text-zinc-400 hover:text-zinc-700 dark:hover:text-zinc-200"
                >
                  <UiIcon name="x" size={12} />
                </button>
              </div>
            )}
            {showDirBrowser && selectedNodeId && (
              <RemoteDirBrowser
                nodeId={selectedNodeId}
                initialPath={workDir}
                onClose={() => setShowDirBrowser(false)}
                onSelect={(selectedPath, rootName) => {
                  setWorkDir(selectedPath);
                  if (selectedPath.trim()) {
                    setUseWorktree(false);
                  }
                  const matched = rootName
                    ? modalProjects.find(
                        (p) => p === rootName || p.toLowerCase() === rootName.toLowerCase()
                      )
                    : undefined;
                  if (matched) {
                    setSelectedProject(matched);
                  } else if (modalProjects.includes(selectedPath)) {
                    setSelectedProject(selectedPath);
                  } else if (modalProjects.length > 0) {
                    setSelectedProject("__custom__");
                    setCustomProject(rootName || selectedPath);
                  } else {
                    setCustomProject(rootName || selectedPath);
                  }
                  setShowDirBrowser(false);
                }}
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
                    onClick={() => {
                      userPickedEngineRef.current = true;
                      if ((selectedEngine === "agy") !== (engine === "agy")) {
                        setRunMode("");
                      }
                      setSelectedEngine(engine);
                    }}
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

          {/* Native AGY 1-10 Account Slot / Rotation Group Selector */}
          {selectedEngine === "agy" && (
            <div className="rounded-xl border border-zinc-200 dark:border-zinc-800 bg-zinc-50/70 dark:bg-zinc-950/60 p-3 space-y-2.5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="text-xs font-medium text-zinc-800 dark:text-zinc-200 flex items-center gap-1.5">
                  <UiIcon name="users" size={13} className="text-indigo-500" />
                  <span>Native AGY 账号调度</span>
                </span>

                <div className="inline-flex rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 p-0.5 text-[11px]">
                  <button
                    type="button"
                    onClick={() => setAgyMode("slot")}
                    className={`rounded-md px-2.5 py-1 font-medium transition-colors ${
                      agyMode === "slot"
                        ? "bg-indigo-600 text-white"
                        : "text-zinc-600 dark:text-zinc-400 hover:text-zinc-900 dark:hover:text-zinc-200"
                    }`}
                  >
                    指定账号位 (#1–#10)
                  </button>
                  <button
                    type="button"
                    onClick={() => setAgyMode("group")}
                    className={`rounded-md px-2.5 py-1 font-medium transition-colors ${
                      agyMode === "group"
                        ? "bg-indigo-600 text-white"
                        : "text-zinc-600 dark:text-zinc-400 hover:text-zinc-900 dark:hover:text-zinc-200"
                    }`}
                  >
                    自动轮换分组
                    {availableRotationGroups.length > 0
                      ? ` (${availableRotationGroups.length})`
                      : ""}
                  </button>
                </div>
              </div>

              {agyMode === "slot" ? (
                reportedAgySlots.length === 0 ? (
                  <div className="flex items-start gap-2 rounded-lg border border-dashed border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-3 text-[11px] text-zinc-500 dark:text-zinc-400">
                    <UiIcon name="info" size={14} className="shrink-0 mt-0.5 text-amber-500" />
                    <span>
                      {selectedModalNode?.telemetry
                        ? "该节点暂未上报 AGY 账号槽位遥测（未知 / 未配置）。请先在「控制平面设置 → AGY 1–10 账号位」中检查登录状态，或稍候等待节点心跳同步。"
                        : "正在等待节点遥测上报 AGY 账号槽位状态…"}
                    </span>
                  </div>
                ) : (
                <>
                  <div className="flex items-center justify-between text-[11px] text-zinc-500 dark:text-zinc-400">
                    <span>点击选择指定槽位，查看各账号实时额度与轮换分组</span>
                    {accountSlot !== undefined && (
                      <button
                        type="button"
                        onClick={() => setAccountSlot(undefined)}
                        className="text-indigo-600 dark:text-indigo-400 hover:underline"
                      >
                        清除槽位选择
                      </button>
                    )}
                  </div>
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-1.5 max-h-60 overflow-y-auto pr-0.5">
                    {reportedAgySlots.map((info) => {
                      const slotNum = info.slot;
                      const status = getSlotStatus(info);
                      const quotaSummary = getSlotQuotaSummary(info);
                      const active = accountSlot === slotNum;
                      const group = info.rotation_group?.trim();
                      const tierName = info.quota?.tier_name;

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
                          className={`flex flex-col gap-1 rounded-lg border px-2.5 py-2 text-left transition-all ${
                            active
                              ? "border-indigo-500 bg-indigo-50/90 dark:bg-indigo-950/50 text-indigo-900 dark:text-indigo-100 ring-1 ring-indigo-500/40"
                              : "border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 text-zinc-700 dark:text-zinc-300 hover:border-zinc-300 dark:hover:border-zinc-700"
                          }`}
                        >
                          <div className="flex items-center justify-between gap-1.5">
                            <div className="flex items-center gap-1.5 min-w-0">
                              <span className="font-mono text-[11px] font-bold">
                                #{slotNum}
                              </span>
                              <span
                                className={`h-1.5 w-1.5 rounded-full shrink-0 ${status.dotClass}`}
                              />
                              <span className={`text-[10px] font-medium ${status.textClass}`}>
                                {status.label}
                              </span>
                            </div>
                            <div className="flex items-center gap-1 shrink-0">
                              {group && (
                                <Tag size="sm" tone="indigo" label={group} />
                              )}
                              {tierName && (
                                <Tag size="sm" tone="sky" label={tierName} />
                              )}
                            </div>
                          </div>

                          <div className="flex items-center justify-between gap-2 text-[10px]">
                            <span className="font-mono truncate text-zinc-500 dark:text-zinc-400">
                              {info?.logged_in
                                ? info.account_hint || "已绑定原生账号"
                                : "未登录"}
                            </span>
                            {info?.logged_in &&
                              (quotaSummary.gemini5h !== null ||
                                quotaSummary.claude5h !== null) && (
                                <span className="font-mono shrink-0 flex items-center gap-1.5">
                                  <span>
                                    G:{" "}
                                    <span
                                      className={
                                        quotaSummary.gemini5h !== null
                                          ? `font-semibold ${quotaTextColorClass(
                                              quotaSummary.gemini5h
                                            )}`
                                          : "text-zinc-400"
                                      }
                                    >
                                      {quotaSummary.gemini5h !== null
                                        ? `${quotaSummary.gemini5h}%`
                                        : "--"}
                                    </span>
                                    {quotaSummary.geminiWeekly !== null && (
                                      <span className="text-zinc-400">
                                        /{quotaSummary.geminiWeekly}%
                                      </span>
                                    )}
                                  </span>
                                  <span>
                                    C:{" "}
                                    <span
                                      className={
                                        quotaSummary.claude5h !== null
                                          ? `font-semibold ${quotaTextColorClass(
                                              quotaSummary.claude5h
                                            )}`
                                          : "text-zinc-400"
                                      }
                                    >
                                      {quotaSummary.claude5h !== null
                                        ? `${quotaSummary.claude5h}%`
                                        : "--"}
                                    </span>
                                    {quotaSummary.claudeWeekly !== null && (
                                      <span className="text-zinc-400">
                                        /{quotaSummary.claudeWeekly}%
                                      </span>
                                    )}
                                  </span>
                                </span>
                              )}
                          </div>
                        </button>
                      );
                    })}
                  </div>
                </>
                )
              ) : (
                <div className="space-y-2">
                  {availableRotationGroups.length === 0 ? (
                    <div className="rounded-lg border border-dashed border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-3 text-[11px] text-zinc-500 dark:text-zinc-400">
                      该节点暂未配置轮换分组。请先在「控制平面设置 → AGY 1–10 账号位」为槽位分配分组（默认均为 default，也可自定义如 Pro / Free），或切换回「指定账号位」。
                    </div>
                  ) : (
                    <>
                      <label className="block text-[11px] font-medium text-zinc-600 dark:text-zinc-300">
                        选择轮换分组（将自动从该组高额度可用账号中调度，account_slot=0）
                      </label>
                      <select
                        value={rotationGroup}
                        onChange={(e) => setRotationGroup(e.target.value)}
                        className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-2 text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
                      >
                        {availableRotationGroups.map((g) => (
                          <option key={g.group} value={g.group}>
                            {g.group}（{g.loggedInCount}/{g.totalCount} 槽位可用
                            {g.bestMinPct !== null
                              ? ` · 最高剩余 ${g.bestMinPct}%`
                              : ""}
                            ）
                          </option>
                        ))}
                      </select>

                      {rotationGroup && (
                        <div className="flex flex-wrap items-center gap-1.5 pt-0.5">
                          <span className="text-[10.5px] text-zinc-500 dark:text-zinc-400">
                            组内槽位:
                          </span>
                          {AGY_SLOT_NUMBERS.map((slotNum) => {
                            const s = agySlotMap.get(slotNum);
                            if (s?.rotation_group?.trim() !== rotationGroup) {
                              return null;
                            }
                            const { minPct } = getSlotQuotaSummary(s);
                            return (
                              <span
                                key={slotNum}
                                className="inline-flex items-center gap-1 rounded-md border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2 py-0.5 font-mono text-[10.5px] text-zinc-700 dark:text-zinc-300"
                              >
                                <span>#{slotNum}</span>
                                <span
                                  className={
                                    s.logged_in
                                      ? "text-emerald-600 dark:text-emerald-400"
                                      : "text-zinc-400"
                                  }
                                >
                                  {s.logged_in ? s.account_hint || "已登录" : "未登录"}
                                </span>
                                {minPct !== null && (
                                  <span className={quotaTextColorClass(minPct)}>
                                    {minPct}%
                                  </span>
                                )}
                              </span>
                            );
                          })}
                        </div>
                      )}
                    </>
                  )}
                </div>
              )}
            </div>
          )}

          {/* Model / Effort / Mode Runtime Options */}
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-2.5">
            <div>
              <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300 mb-1">
                Model（可选）
              </label>
              <input
                type="text"
                list="session-model-suggestions"
                value={modelName}
                onChange={(e) => setModelName(e.target.value)}
                placeholder="默认引擎模型"
                className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-1.5 font-mono text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
              />
              <datalist id="session-model-suggestions">
                <option value="claude-sonnet-4-5" />
                <option value="claude-opus-4-5" />
                <option value="gemini-2.5-pro" />
                <option value="gemini-2.5-flash" />
                <option value="gpt-5" />
                <option value="o3" />
              </datalist>
            </div>
            <div>
              <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300 mb-1">
                Effort（推理深度）
              </label>
              <select
                value={effortLevel}
                onChange={(e) => setEffortLevel(e.target.value)}
                className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-1.5 text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
              >
                <option value="">默认</option>
                <option value="low">low</option>
                <option value="medium">medium</option>
                <option value="high">high</option>
                <option value="xhigh">xhigh</option>
              </select>
            </div>
            <div>
              <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300 mb-1">
                Mode（运行模式）
              </label>
              <select
                value={runMode}
                onChange={(e) => setRunMode(e.target.value)}
                className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-1.5 text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
              >
                {selectedEngine === "agy" ? (
                  <>
                    <option value="">默认（完全权限 full-access）</option>
                    <option value="full-access">full-access（完全权限）</option>
                    <option value="auto-accept-edits">auto-accept-edits（工作区内自动编辑）</option>
                    <option value="approval-required">approval-required（工具需人工审批）</option>
                    <option value="plan">plan（仅规划）</option>
                    <option value="auto">auto（AGY 原生自动）</option>
                  </>
                ) : (
                  <>
                    <option value="">默认</option>
                    <option value="code">code</option>
                    <option value="plan">plan</option>
                    <option value="ask">ask</option>
                    <option value="auto">auto</option>
                  </>
                )}
              </select>
            </div>
          </div>

          {/* Directory Mode: default original project dir + optional git worktree */}
          <label className={`flex items-start gap-2.5 rounded-xl border border-zinc-200 dark:border-zinc-800 bg-zinc-50/70 dark:bg-zinc-950/50 px-3.5 py-2.5 ${workDir.trim() ? "opacity-60 cursor-not-allowed" : "cursor-pointer"}`}>
            <input
              type="checkbox"
              checked={workDir.trim() ? false : useWorktree}
              disabled={Boolean(workDir.trim())}
              onChange={(e) => setUseWorktree(e.target.checked)}
              className="mt-0.5 h-4 w-4 rounded border-zinc-300 text-indigo-600 focus:ring-indigo-500 disabled:opacity-50"
            />
            <div className="text-xs">
              <div className="font-medium text-zinc-800 dark:text-zinc-200 flex items-center gap-1.5">
                <UiIcon name="git-branch" size={13} className="text-indigo-500" />
                <span>使用 git worktree 隔离</span>
              </div>
              <div className="text-[11px] text-zinc-500 dark:text-zinc-400 mt-0.5">
                {workDir.trim()
                  ? "指定工作目录时不可与 Worktree 隔离同时启用。"
                  : "默认直接在原项目目录执行；勾选后将为本会话创建独立 worktree。"}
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
