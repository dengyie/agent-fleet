import React, { useEffect, useMemo, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import type {
  Engine,
  NodeRecord,
  WorkflowKind,
  WorkflowStepSpec,
} from "../../api/types";
import { formatEngine, SELECTABLE_ENGINES } from "../../utils/format";
import { Tabs } from "../ui/Tabs";
import { UiIcon } from "../ui/UiIcon";
import type { WorkflowCloneDraft } from "./workflowHelpers";

export interface CreateWorkflowModalProps {
  isOpen: boolean;
  nodes: NodeRecord[];
  initialDraft?: WorkflowCloneDraft | null;
  onClose: () => void;
  onCreated: (jobId: string) => void;
}

interface DagStepDraft {
  uid: string;
  step_key: string;
  name: string;
  node_id: string;
  engine: Engine;
  project: string;
  prompt: string;
  depends_on: string[];
}

function makeDefaultStep(
  index: number,
  nodeId: string,
  engine: Engine,
  project: string,
  dependsOn: string[] = []
): DagStepDraft {
  const keys = ["plan", "implement", "review", "test", "verify"];
  const names = ["规划方案", "开发实现", "代码评审", "测试验证", "最终检查"];
  const stepKey = keys[index] || `step_${index + 1}`;
  return {
    uid: `dag_${Date.now()}_${index}_${Math.random().toString(36).slice(2, 6)}`,
    step_key: stepKey,
    name: names[index] || `步骤 ${index + 1}`,
    node_id: nodeId,
    engine,
    project,
    prompt: "",
    depends_on: dependsOn,
  };
}

function hasDagCycle(specs: WorkflowStepSpec[]): boolean {
  const keys = new Set(specs.map((s) => s.step_key));
  const inDegree = new Map<string, number>();
  const children = new Map<string, string[]>();
  for (const s of specs) {
    inDegree.set(s.step_key, 0);
    children.set(s.step_key, []);
  }
  for (const s of specs) {
    const seen = new Set<string>();
    for (const dep of s.depends_on ?? []) {
      if (!keys.has(dep) || dep === s.step_key || seen.has(dep)) continue;
      seen.add(dep);
      inDegree.set(s.step_key, (inDegree.get(s.step_key) ?? 0) + 1);
      children.get(dep)?.push(s.step_key);
    }
  }
  const queue: string[] = [];
  for (const [k, deg] of inDegree.entries()) {
    if (deg === 0) queue.push(k);
  }
  let visited = 0;
  while (queue.length > 0) {
    const curr = queue.shift()!;
    visited += 1;
    for (const next of children.get(curr) ?? []) {
      const deg = (inDegree.get(next) ?? 1) - 1;
      inDegree.set(next, deg);
      if (deg === 0) queue.push(next);
    }
  }
  return visited < specs.length;
}

export const CreateWorkflowModal: React.FC<CreateWorkflowModalProps> = ({
  isOpen,
  nodes,
  initialDraft = null,
  onClose,
  onCreated,
}) => {
  const queryClient = useQueryClient();

  const [kind, setKind] = useState<WorkflowKind>("preset");
  const [title, setTitle] = useState("");
  const [nodeId, setNodeId] = useState("");
  const [engine, setEngine] = useState<Engine>("claude_code");
  const [project, setProject] = useState("");
  const [customProject, setCustomProject] = useState("");
  const [prompt, setPrompt] = useState("");
  const [dagSteps, setDagSteps] = useState<DagStepDraft[]>([]);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [draftApplied, setDraftApplied] = useState(false);

  const nodeById = useMemo(() => {
    const map = new Map<string, NodeRecord>();
    for (const n of nodes) map.set(n.id, n);
    return map;
  }, [nodes]);

  useEffect(() => {
    if (!isOpen) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        onClose();
      }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [isOpen, onClose]);

  useEffect(() => {
    if (!isOpen) {
      setDraftApplied(false);
      return;
    }
    if (initialDraft) {
      setKind(initialDraft.kind);
      setTitle(initialDraft.title);
      const targetNode =
        nodeById.get(initialDraft.node_id) ||
        nodes.find((n) => n.status === "online") ||
        nodes[0];
      const nextNodeId =
        initialDraft.node_id && nodeById.has(initialDraft.node_id)
          ? initialDraft.node_id
          : targetNode?.id || "";
      setNodeId(nextNodeId);
      setEngine(initialDraft.engine || "claude_code");
      const knownProjects = nodeById.get(nextNodeId)?.telemetry?.projects ?? [];
      if (
        initialDraft.project &&
        (knownProjects.length === 0 || !knownProjects.includes(initialDraft.project))
      ) {
        setProject("__custom__");
        setCustomProject(initialDraft.project);
      } else {
        setProject(initialDraft.project || knownProjects[0] || "");
        setCustomProject("");
      }
      setPrompt(initialDraft.prompt || "");
      setDagSteps(
        initialDraft.dagSteps.map((s, idx) => ({
          uid: `clone_${Date.now()}_${idx}_${Math.random().toString(36).slice(2, 6)}`,
          step_key: s.step_key,
          name: s.name,
          node_id: s.node_id || nextNodeId,
          engine: s.engine,
          project: s.project,
          prompt: s.prompt,
          depends_on: [...s.depends_on],
        }))
      );
      setErrorMsg(null);
      setDraftApplied(true);
      return;
    }
    setKind("preset");
    setTitle("");
    setProject("");
    setCustomProject("");
    setPrompt("");
    setDagSteps([]);
    setErrorMsg(null);
    setDraftApplied(false);
  }, [isOpen, initialDraft]);

  useEffect(() => {
    if (!isOpen || nodes.length === 0 || draftApplied) return;
    const current = nodeById.get(nodeId);
    const chosen = current || nodes.find((n) => n.status === "online") || nodes[0];
    if (!chosen) return;
    if (chosen.id !== nodeId) {
      setNodeId(chosen.id);
    }
    const projects = chosen.telemetry?.projects ?? [];
    if (projects.length > 0 && !projects.includes(project) && project !== "__custom__") {
      setProject(projects[0]);
    }
    const engines = chosen.telemetry?.engines ?? {};
    if (Object.keys(engines).length > 0 && !engines[engine]) {
      const detected = SELECTABLE_ENGINES.find((e) => engines[e]);
      if (detected) setEngine(detected);
    }
  }, [isOpen, nodes, nodeById, nodeId, project, engine, draftApplied]);

  const resolvedProject = useMemo(() => {
    const projects = nodeById.get(nodeId)?.telemetry?.projects ?? [];
    if (projects.length > 0 && project !== "__custom__") return project;
    return customProject.trim();
  }, [nodeById, nodeId, project, customProject]);

  useEffect(() => {
    if (isOpen && !initialDraft && dagSteps.length === 0 && nodeId) {
      setDagSteps([
        makeDefaultStep(0, nodeId, engine, resolvedProject),
        makeDefaultStep(1, nodeId, engine, resolvedProject, ["plan"]),
      ]);
    }
  }, [isOpen, initialDraft, dagSteps.length, nodeId, engine, resolvedProject]);

  const createMutation = useMutation({
    mutationFn: () => {
      const cleanTitle = title.trim();
      if (!cleanTitle) {
        throw new Error("请输入协作流 / 任务标题");
      }

      if (kind === "task" || kind === "preset") {
        if (!nodeId) throw new Error("请选择目标计算节点");
        if (!prompt.trim()) throw new Error("请输入任务提示词");
        return api.createWorkflow({
          title: cleanTitle,
          kind,
          preset: kind === "preset" ? "dev-review-test-accept" : undefined,
          node_id: nodeId,
          engine,
          project: resolvedProject || undefined,
          prompt: prompt.trim(),
        });
      }

      if (dagSteps.length === 0) {
        throw new Error("DAG 模式至少需要 1 个步骤");
      }

      const seenKeys = new Set<string>();
      const validKeySet = new Set(
        dagSteps.map((s) => s.step_key.trim()).filter(Boolean)
      );
      const specs: WorkflowStepSpec[] = dagSteps.map((s, idx) => {
        const key = s.step_key.trim();
        if (!key) {
          throw new Error(`第 ${idx + 1} 个步骤的 step_key 不能为空`);
        }
        if (seenKeys.has(key)) {
          throw new Error(`step_key "${key}" 重复，请确保每个步骤唯一`);
        }
        seenKeys.add(key);
        if (!s.prompt.trim()) {
          throw new Error(`步骤 "${key}" 的提示词不能为空`);
        }
        const deps = s.depends_on.filter((d) => d !== key && validKeySet.has(d));
        return {
          step_key: key,
          name: s.name.trim() || key,
          node_id: s.node_id || nodeId || undefined,
          engine: s.engine || engine,
          project: s.project.trim() || resolvedProject || undefined,
          prompt: s.prompt.trim(),
          depends_on: deps,
        };
      });

      if (hasDagCycle(specs)) {
        throw new Error("DAG 步骤依赖存在环路，请检查 depends_on 配置");
      }

      return api.createWorkflow({
        title: cleanTitle,
        kind: "dag",
        node_id: nodeId || undefined,
        engine,
        project: resolvedProject || undefined,
        steps: specs,
      });
    },
    onSuccess: (res) => {
      setErrorMsg(null);
      setTitle("");
      setPrompt("");
      setDagSteps([]);
      onClose();
      void queryClient.invalidateQueries({ queryKey: ["workflows"] });
      if (res.job?.id) {
        onCreated(res.job.id);
      }
    },
    onError: (err) => {
      setErrorMsg(err instanceof Error ? err.message : "创建协作流失败");
    },
  });

  if (!isOpen) return null;

  const selectedNodeProjects = nodeById.get(nodeId)?.telemetry?.projects ?? [];

  const updateDagStep = (uid: string, patch: Partial<DagStepDraft>) => {
    setDagSteps((prev) =>
      prev.map((step) => (step.uid === uid ? { ...step, ...patch } : step))
    );
  };

  const renameDagStepKey = (uid: string, nextKey: string) => {
    setDagSteps((prev) => {
      const target = prev.find((s) => s.uid === uid);
      if (!target) return prev;
      const oldKey = target.step_key;
      const oldTrimmed = oldKey.trim();
      const nextTrimmed = nextKey.trim();
      const shouldCascade =
        Boolean(oldTrimmed) &&
        oldTrimmed !== nextTrimmed &&
        !prev.some((s) => s.uid !== uid && s.step_key.trim() === oldTrimmed);

      return prev.map((step) => {
        if (step.uid === uid) {
          return { ...step, step_key: nextKey };
        }
        if (!shouldCascade) return step;
        const hasMatch = step.depends_on.some(
          (d) => d === oldKey || d.trim() === oldTrimmed
        );
        if (!hasMatch) return step;
        const nextDeps = nextTrimmed
          ? Array.from(
              new Set(
                step.depends_on.map((d) =>
                  d === oldKey || d.trim() === oldTrimmed ? nextTrimmed : d
                )
              )
            )
          : step.depends_on.filter(
              (d) => d !== oldKey && d.trim() !== oldTrimmed
            );
        return { ...step, depends_on: nextDeps };
      });
    });
  };

  const toggleDependency = (uid: string, depKey: string) => {
    setDagSteps((prev) =>
      prev.map((step) => {
        if (step.uid !== uid) return step;
        const exists = step.depends_on.includes(depKey);
        return {
          ...step,
          depends_on: exists
            ? step.depends_on.filter((d) => d !== depKey)
            : [...step.depends_on, depKey],
        };
      })
    );
  };

  const removeDagStep = (uid: string, stepKey: string) => {
    setDagSteps((prev) =>
      prev
        .filter((s) => s.uid !== uid)
        .map((s) => ({
          ...s,
          depends_on: s.depends_on.filter((d) => d !== stepKey),
        }))
    );
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/45 backdrop-blur-sm p-4"
      onClick={onClose}
      role="dialog"
      aria-modal="true"
      aria-label="新建协作流"
    >
      <div
        className="w-full max-w-2xl max-h-[90vh] overflow-y-auto rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-6 shadow-2xl space-y-4"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2.5">
            <div className="rounded-xl bg-indigo-50 dark:bg-indigo-950/50 p-2 text-indigo-600 dark:text-indigo-400">
              <UiIcon name="git-branch" size={18} />
            </div>
            <div>
              <h2 className="text-sm font-bold text-zinc-900 dark:text-zinc-100">
                新建协作流 / 任务
              </h2>
              <p className="text-[11px] text-zinc-500 dark:text-zinc-400">
                支持单任务、3 阶段标准流水线及自定义多步骤 DAG 编排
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

        <Tabs
          variant="pills"
          activeId={kind}
          onChange={(id) => {
            setKind(id as WorkflowKind);
            setErrorMsg(null);
          }}
          tabs={[
            { id: "task", label: "单任务 (Task)", icon: "terminal" },
            { id: "preset", label: "流水线 (Dev-Review-Test)", icon: "layers" },
            { id: "dag", label: "自定义 DAG", icon: "git-branch" },
          ]}
        />

        {errorMsg && (
          <div className="flex items-start gap-2 rounded-xl border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 px-3 py-2 text-xs text-rose-700 dark:text-rose-300">
            <UiIcon name="alert-triangle" size={14} className="shrink-0 mt-0.5" />
            <span>{errorMsg}</span>
          </div>
        )}

        <div className="space-y-3.5">
          <div>
            <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300 mb-1">
              任务标题
            </label>
            <input
              type="text"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder="例如：实现用户权限中间件并补全测试"
              className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-2 text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
            />
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
            <div>
              <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300 mb-1">
                默认节点
              </label>
              <select
                value={nodeId}
                onChange={(e) => {
                  const nextId = e.target.value;
                  setNodeId(nextId);
                  const nextProjects = nodeById.get(nextId)?.telemetry?.projects ?? [];
                  setProject(nextProjects[0] || "__custom__");
                }}
                className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-2.5 py-2 text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
              >
                {nodes.length === 0 ? (
                  <option value="">暂无可用节点</option>
                ) : (
                  nodes.map((n) => (
                    <option key={n.id} value={n.id}>
                      {n.name} ({n.status === "online" ? "在线" : "离线"})
                    </option>
                  ))
                )}
              </select>
            </div>

            <div>
              <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300 mb-1">
                默认引擎
              </label>
              <select
                value={engine}
                onChange={(e) => setEngine(e.target.value as Engine)}
                className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-2.5 py-2 text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
              >
                {SELECTABLE_ENGINES.map((eng) => (
                  <option key={eng} value={eng}>
                    {formatEngine(eng)}
                  </option>
                ))}
              </select>
            </div>

            <div>
              <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300 mb-1">
                默认项目目录
              </label>
              {selectedNodeProjects.length > 0 ? (
                <select
                  value={project}
                  onChange={(e) => setProject(e.target.value)}
                  className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-2.5 py-2 text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
                >
                  {selectedNodeProjects.map((p) => (
                    <option key={p} value={p}>
                      {p}
                    </option>
                  ))}
                  <option value="__custom__">自定义路径...</option>
                </select>
              ) : (
                <input
                  type="text"
                  value={customProject}
                  onChange={(e) => setCustomProject(e.target.value)}
                  placeholder="项目名或路径"
                  className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-2.5 py-2 text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
                />
              )}
            </div>
          </div>

          {selectedNodeProjects.length > 0 && project === "__custom__" && (
            <div>
              <input
                type="text"
                value={customProject}
                onChange={(e) => setCustomProject(e.target.value)}
                placeholder="输入授权项目名或路径"
                className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-2 text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
              />
            </div>
          )}

          {kind === "preset" && (
            <div className="rounded-xl border border-indigo-200/70 dark:border-indigo-900/60 bg-indigo-50/60 dark:bg-indigo-950/25 px-3.5 py-2.5 text-[11px] text-indigo-800 dark:text-indigo-300">
              <div className="font-semibold mb-1">
                预设流水线：dev-review-test-accept
              </div>
              <div className="flex flex-wrap items-center gap-1.5 font-mono text-[10.5px]">
                <span className="rounded bg-white/80 dark:bg-zinc-900 px-1.5 py-0.5">
                  1. Develop (dev)
                </span>
                <UiIcon name="arrow-right" size={12} />
                <span className="rounded bg-white/80 dark:bg-zinc-900 px-1.5 py-0.5">
                  2. Review (review)
                </span>
                <UiIcon name="arrow-right" size={12} />
                <span className="rounded bg-white/80 dark:bg-zinc-900 px-1.5 py-0.5">
                  3. Test (test)
                </span>
                <UiIcon name="arrow-right" size={12} />
                <span className="rounded bg-white/80 dark:bg-zinc-900 px-1.5 py-0.5">
                  4. 人工验收
                </span>
              </div>
            </div>
          )}

          {(kind === "task" || kind === "preset") && (
            <div>
              <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300 mb-1">
                任务需求 Prompt
              </label>
              <textarea
                rows={4}
                value={prompt}
                onChange={(e) => setPrompt(e.target.value)}
                placeholder={
                  kind === "preset"
                    ? "描述整体开发目标，系统将自动拆分为 Develop -> Review -> Test 三个串联阶段..."
                    : "输入需要 Agent 执行的单次任务指令..."
                }
                className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-2 text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none resize-y"
              />
            </div>
          )}

          {kind === "dag" && (
            <div className="space-y-2.5">
              <div className="flex items-center justify-between">
                <span className="text-xs font-semibold text-zinc-800 dark:text-zinc-200">
                  DAG 步骤编排 ({dagSteps.length})
                </span>
                <button
                  type="button"
                  onClick={() =>
                    setDagSteps((prev) => [
                      ...prev,
                      makeDefaultStep(
                        prev.length,
                        nodeId,
                        engine,
                        resolvedProject,
                        prev.length > 0 && prev[prev.length - 1].step_key
                          ? [prev[prev.length - 1].step_key]
                          : []
                      ),
                    ])
                  }
                  className="inline-flex items-center gap-1 rounded-lg bg-indigo-50 dark:bg-indigo-950/50 px-2.5 py-1 text-[11px] font-semibold text-indigo-600 dark:text-indigo-300 hover:bg-indigo-100 dark:hover:bg-indigo-950"
                >
                  <UiIcon name="plus" size={12} />
                  <span>添加步骤</span>
                </button>
              </div>

              <div className="space-y-3">
                {dagSteps.map((step, index) => {
                  const otherKeys = dagSteps
                    .filter((s) => s.uid !== step.uid && s.step_key.trim() !== "")
                    .map((s) => s.step_key.trim());
                  const stepNodeProjects =
                    nodeById.get(step.node_id)?.telemetry?.projects ?? [];

                  return (
                    <div
                      key={step.uid}
                      className="rounded-xl border border-zinc-200 dark:border-zinc-800 bg-zinc-50/70 dark:bg-zinc-950/50 p-3 space-y-2.5"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="text-[11px] font-bold text-zinc-600 dark:text-zinc-300">
                          步骤 #{index + 1}
                        </span>
                        {dagSteps.length > 1 && (
                          <button
                            type="button"
                            onClick={() => removeDagStep(step.uid, step.step_key)}
                            className="inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 text-[11px] text-rose-500 hover:bg-rose-50 dark:hover:bg-rose-950/40"
                          >
                            <UiIcon name="trash" size={12} />
                            <span>移除</span>
                          </button>
                        )}
                      </div>

                      <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                        <div>
                          <label className="block text-[10.5px] font-medium text-zinc-500 mb-0.5">
                            Step Key (唯一标识)
                          </label>
                          <input
                            type="text"
                            value={step.step_key}
                            onChange={(e) =>
                              renameDagStepKey(step.uid, e.target.value)
                            }
                            placeholder="如 build / review / test"
                            className="w-full rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1.5 font-mono text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
                          />
                        </div>
                        <div>
                          <label className="block text-[10.5px] font-medium text-zinc-500 mb-0.5">
                            显示名称
                          </label>
                          <input
                            type="text"
                            value={step.name}
                            onChange={(e) =>
                              updateDagStep(step.uid, { name: e.target.value })
                            }
                            placeholder="例如：单元测试"
                            className="w-full rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1.5 text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
                          />
                        </div>
                      </div>

                      <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
                        <div>
                          <label className="block text-[10.5px] font-medium text-zinc-500 mb-0.5">
                            节点
                          </label>
                          <select
                            value={step.node_id}
                            onChange={(e) => {
                              const nextNodeId = e.target.value;
                              const nextNode = nodeById.get(nextNodeId);
                              const nextEngines = nextNode?.telemetry?.engines ?? {};
                              const nextProjects = nextNode?.telemetry?.projects ?? [];
                              const nextEngine =
                                Object.keys(nextEngines).length > 0 &&
                                !nextEngines[step.engine]
                                  ? SELECTABLE_ENGINES.find((eng) => nextEngines[eng]) ??
                                    step.engine
                                  : step.engine;
                              const nextProject =
                                nextProjects.length > 0 &&
                                !nextProjects.includes(step.project)
                                  ? nextProjects[0]
                                  : step.project;
                              updateDagStep(step.uid, {
                                node_id: nextNodeId,
                                engine: nextEngine,
                                project: nextProject,
                              });
                            }}
                            className="w-full rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2 py-1.5 text-[11px] text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
                          >
                            {nodes.map((n) => (
                              <option key={n.id} value={n.id}>
                                {n.name}
                              </option>
                            ))}
                          </select>
                        </div>

                        <div>
                          <label className="block text-[10.5px] font-medium text-zinc-500 mb-0.5">
                            引擎
                          </label>
                          <select
                            value={step.engine}
                            onChange={(e) =>
                              updateDagStep(step.uid, {
                                engine: e.target.value as Engine,
                              })
                            }
                            className="w-full rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2 py-1.5 text-[11px] text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
                          >
                            {SELECTABLE_ENGINES.map((eng) => (
                              <option key={eng} value={eng}>
                                {formatEngine(eng)}
                              </option>
                            ))}
                          </select>
                        </div>

                        <div>
                          <label className="block text-[10.5px] font-medium text-zinc-500 mb-0.5">
                            项目
                          </label>
                          {stepNodeProjects.length > 0 ? (
                            <select
                              value={step.project}
                              onChange={(e) =>
                                updateDagStep(step.uid, { project: e.target.value })
                              }
                              className="w-full rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2 py-1.5 text-[11px] text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
                            >
                              {step.project && !stepNodeProjects.includes(step.project) && (
                                <option value={step.project}>{step.project}</option>
                              )}
                              {stepNodeProjects.map((p) => (
                                <option key={p} value={p}>
                                  {p}
                                </option>
                              ))}
                            </select>
                          ) : (
                            <input
                              type="text"
                              value={step.project}
                              onChange={(e) =>
                                updateDagStep(step.uid, { project: e.target.value })
                              }
                              placeholder="默认项目"
                              className="w-full rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2 py-1.5 text-[11px] text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
                            />
                          )}
                        </div>
                      </div>

                      <div>
                        <label className="block text-[10.5px] font-medium text-zinc-500 mb-1">
                          前置依赖 (depends_on 多选)
                        </label>
                        {otherKeys.length === 0 ? (
                          <span className="text-[11px] text-zinc-400">
                            暂无其他可选步骤
                          </span>
                        ) : (
                          <div className="flex flex-wrap gap-1.5">
                            {otherKeys.map((depKey) => {
                              const checked = step.depends_on.includes(depKey);
                              return (
                                <button
                                  key={depKey}
                                  type="button"
                                  onClick={() => toggleDependency(step.uid, depKey)}
                                  aria-pressed={checked}
                                  className={`inline-flex items-center gap-1 rounded-full border px-2.5 py-0.5 font-mono text-[10.5px] transition-colors ${
                                    checked
                                      ? "border-indigo-500 bg-indigo-600 text-white"
                                      : "border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 text-zinc-600 dark:text-zinc-300 hover:border-indigo-300"
                                  }`}
                                >
                                  {checked && <UiIcon name="check" size={10} />}
                                  <span>{depKey}</span>
                                </button>
                              );
                            })}
                          </div>
                        )}
                      </div>

                      <div>
                        <label className="block text-[10.5px] font-medium text-zinc-500 mb-0.5">
                          步骤指令 Prompt
                        </label>
                        <textarea
                          rows={2}
                          value={step.prompt}
                          onChange={(e) =>
                            updateDagStep(step.uid, { prompt: e.target.value })
                          }
                          placeholder="输入该步骤执行的具体任务说明（上游结果将自动注入）..."
                          className="w-full rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1.5 text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none resize-y"
                        />
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>
          )}
        </div>

        <div className="flex items-center justify-end gap-2 pt-3 border-t border-zinc-100 dark:border-zinc-800">
          <button
            type="button"
            onClick={onClose}
            className="rounded-xl border border-zinc-200 dark:border-zinc-700 px-3.5 py-2 text-xs font-medium text-zinc-600 dark:text-zinc-300 hover:bg-zinc-100 dark:hover:bg-zinc-800"
          >
            取消
          </button>
          <button
            type="button"
            disabled={createMutation.isPending}
            onClick={() => createMutation.mutate()}
            className="inline-flex items-center gap-1.5 rounded-xl bg-indigo-600 hover:bg-indigo-500 px-4 py-2 text-xs font-semibold text-white disabled:opacity-50"
          >
            {createMutation.isPending && (
              <UiIcon name="loader" size={13} className="animate-spin" />
            )}
            <span>创建并启动</span>
          </button>
        </div>
      </div>
    </div>
  );
};

export default CreateWorkflowModal;
