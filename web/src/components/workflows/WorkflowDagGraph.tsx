import React, { useEffect, useMemo, useState } from "react";
import type { NodeRecord, WorkflowStep } from "../../api/types";
import { formatEngine } from "../../utils/format";
import { Tag, type TagTone } from "../ui/Tag";
import { UiIcon, type UiIconName } from "../ui/UiIcon";

export interface WorkflowDagGraphProps {
  steps: WorkflowStep[];
  nodes?: NodeRecord[];
  selectedStepId?: string | null;
  onSelectStep?: (stepId: string | null) => void;
}

const CARD_W = 244;
const CARD_H = 104;
const COL_GAP = 72;
const ROW_GAP = 22;
const PAD_X = 20;
const PAD_Y = 20;

interface PositionedNode {
  step: WorkflowStep;
  layer: number;
  row: number;
  x: number;
  y: number;
  parentIds: string[];
}

interface DagEdge {
  id: string;
  from: PositionedNode;
  to: PositionedNode;
  status: "running" | "succeeded" | "failed" | "pending";
}

function formatStepDuration(
  startedAt?: string,
  finishedAt?: string,
  nowMs: number = Date.now()
): string | undefined {
  if (!startedAt) return undefined;
  const start = Date.parse(startedAt);
  const end = finishedAt ? Date.parse(finishedAt) : nowMs;
  if (Number.isNaN(start) || Number.isNaN(end) || end < start) return undefined;
  const sec = Math.floor((end - start) / 1000);
  if (sec < 60) return `${sec}s`;
  const min = Math.floor(sec / 60);
  return `${min}m ${sec % 60}s`;
}

function statusMeta(status: string): {
  label: string;
  tone: TagTone;
  icon: UiIconName;
  borderCls: string;
  dotCls: string;
  pulse?: boolean;
} {
  switch (status) {
    case "running":
      return {
        label: "running",
        tone: "indigo",
        icon: "loader",
        borderCls: "border-indigo-400 dark:border-indigo-500/80 bg-indigo-50/40 dark:bg-indigo-950/30",
        dotCls: "bg-indigo-500",
        pulse: true,
      };
    case "succeeded":
    case "completed":
      return {
        label: status,
        tone: "emerald",
        icon: "check-circle",
        borderCls: "border-emerald-300 dark:border-emerald-800/70 bg-emerald-50/30 dark:bg-emerald-950/20",
        dotCls: "bg-emerald-500",
      };
    case "failed":
      return {
        label: "failed",
        tone: "rose",
        icon: "circle-x",
        borderCls: "border-rose-300 dark:border-rose-800/70 bg-rose-50/40 dark:bg-rose-950/25",
        dotCls: "bg-rose-500",
      };
    case "cancelled":
      return {
        label: "cancelled",
        tone: "amber",
        icon: "alert-triangle",
        borderCls: "border-amber-300 dark:border-amber-800/70 bg-amber-50/30 dark:bg-amber-950/20",
        dotCls: "bg-amber-500",
      };
    default:
      return {
        label: status || "pending",
        tone: "neutral",
        icon: "clock",
        borderCls: "border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900",
        dotCls: "bg-zinc-400",
      };
  }
}

function computeDagLayout(steps: WorkflowStep[]): {
  positioned: PositionedNode[];
  edges: DagEdge[];
  width: number;
  height: number;
} {
  if (steps.length === 0) {
    return { positioned: [], edges: [], width: 0, height: 0 };
  }

  const ordered = [...steps].sort((a, b) => a.step_index - b.step_index);
  const idByKey = new Map<string, string>();
  const stepById = new Map<string, WorkflowStep>();

  for (const s of ordered) {
    stepById.set(s.id, s);
    idByKey.set(s.id, s.id);
    if (s.step_key) idByKey.set(s.step_key, s.id);
    if (s.name && !idByKey.has(s.name)) idByKey.set(s.name, s.id);
  }

  // Resolve parent IDs safely without self-loops
  const parentsMap = new Map<string, string[]>();
  const childrenMap = new Map<string, string[]>();
  const inDegree = new Map<string, number>();

  for (const s of ordered) {
    parentsMap.set(s.id, []);
    childrenMap.set(s.id, []);
    inDegree.set(s.id, 0);
  }

  for (const s of ordered) {
    const seen = new Set<string>();
    const resolved: string[] = [];
    for (const dep of s.depends_on ?? []) {
      const targetId = idByKey.get(dep);
      if (!targetId || targetId === s.id || seen.has(targetId)) continue;
      seen.add(targetId);
      resolved.push(targetId);
    }
    parentsMap.set(s.id, resolved);
    inDegree.set(s.id, resolved.length);
    for (const pid of resolved) {
      childrenMap.get(pid)?.push(s.id);
    }
  }

  // Kahn's topological sort for layer depth with cycle-safe fallback
  const layerById = new Map<string, number>();
  const queue: string[] = [];
  for (const s of ordered) {
    if ((inDegree.get(s.id) ?? 0) === 0) {
      layerById.set(s.id, 0);
      queue.push(s.id);
    }
  }

  let visitedCount = 0;
  while (queue.length > 0) {
    const curr = queue.shift()!;
    visitedCount += 1;
    const currLayer = layerById.get(curr) ?? 0;
    for (const childId of childrenMap.get(curr) ?? []) {
      const nextLayer = Math.max(layerById.get(childId) ?? 0, currLayer + 1);
      layerById.set(childId, nextLayer);
      const nextDeg = (inDegree.get(childId) ?? 1) - 1;
      inDegree.set(childId, nextDeg);
      if (nextDeg === 0) {
        queue.push(childId);
      }
    }
  }

  // Fallback for cyclic or unresolved dependencies
  if (visitedCount < ordered.length) {
    for (const s of ordered) {
      if (!layerById.has(s.id)) {
        const parentLayers = (parentsMap.get(s.id) ?? [])
          .map((pid) => layerById.get(pid))
          .filter((v): v is number => v !== undefined);
        const fallbackLayer =
          parentLayers.length > 0 ? Math.max(...parentLayers) + 1 : 0;
        layerById.set(s.id, Math.min(fallbackLayer, ordered.length));
      }
    }
  }

  const columns = new Map<number, WorkflowStep[]>();
  let maxLayer = 0;
  for (const s of ordered) {
    const layer = layerById.get(s.id) ?? 0;
    maxLayer = Math.max(maxLayer, layer);
    const list = columns.get(layer) ?? [];
    list.push(s);
    columns.set(layer, list);
  }

  let maxRows = 1;
  const nodeById = new Map<string, PositionedNode>();
  const positioned: PositionedNode[] = [];

  for (let col = 0; col <= maxLayer; col++) {
    const colSteps = columns.get(col) ?? [];
    maxRows = Math.max(maxRows, colSteps.length);
    colSteps.forEach((step, row) => {
      const x = PAD_X + col * (CARD_W + COL_GAP);
      const y = PAD_Y + row * (CARD_H + ROW_GAP);
      const node: PositionedNode = {
        step,
        layer: col,
        row,
        x,
        y,
        parentIds: parentsMap.get(step.id) ?? [],
      };
      nodeById.set(step.id, node);
      positioned.push(node);
    });
  }

  const edges: DagEdge[] = [];
  for (const node of positioned) {
    for (const pid of node.parentIds) {
      const parent = nodeById.get(pid);
      if (!parent) continue;
      let edgeStatus: DagEdge["status"] = "pending";
      if (node.step.status === "running") {
        edgeStatus = "running";
      } else if (
        node.step.status === "failed" ||
        node.step.status === "cancelled" ||
        parent.step.status === "failed" ||
        parent.step.status === "cancelled"
      ) {
        edgeStatus = "failed";
      } else if (
        parent.step.status === "succeeded" ||
        parent.step.status === "completed"
      ) {
        edgeStatus = "succeeded";
      }
      edges.push({
        id: `${parent.step.id}->${node.step.id}`,
        from: parent,
        to: node,
        status: edgeStatus,
      });
    }
  }

  const numCols = maxLayer + 1;
  const width = PAD_X * 2 + numCols * CARD_W + Math.max(0, numCols - 1) * COL_GAP;
  const height = PAD_Y * 2 + maxRows * CARD_H + Math.max(0, maxRows - 1) * ROW_GAP;

  return { positioned, edges, width, height };
}

export const WorkflowDagGraph: React.FC<WorkflowDagGraphProps> = ({
  steps,
  nodes = [],
  selectedStepId = null,
  onSelectStep,
}) => {
  const nodeNameById = useMemo(() => {
    const map = new Map<string, string>();
    for (const n of nodes) map.set(n.id, n.name);
    return map;
  }, [nodes]);

  const layout = useMemo(() => computeDagLayout(steps), [steps]);
  const hasRunningStep = useMemo(
    () => steps.some((s) => s.status === "running"),
    [steps]
  );
  const [nowMs, setNowMs] = useState(() => Date.now());

  useEffect(() => {
    if (!hasRunningStep) return;
    setNowMs(Date.now());
    const timer = window.setInterval(() => {
      if (typeof document !== "undefined" && document.hidden) return;
      setNowMs(Date.now());
    }, 1000);
    return () => window.clearInterval(timer);
  }, [hasRunningStep]);

  if (steps.length === 0) {
    return (
      <div className="rounded-xl border border-dashed border-zinc-200 dark:border-zinc-800 py-8 text-center text-xs text-zinc-400">
        暂无步骤可用于生成 DAG 拓扑图
      </div>
    );
  }

  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-zinc-500 dark:text-zinc-400">
        <span>点击节点卡片可筛选下方对应步骤日志；再次点击取消筛选。</span>
        {selectedStepId && (
          <button
            type="button"
            onClick={() => onSelectStep?.(null)}
            className="inline-flex items-center gap-1 rounded-md border border-indigo-200 dark:border-indigo-800 bg-indigo-50 dark:bg-indigo-950/40 px-2 py-0.5 text-[11px] font-medium text-indigo-600 dark:text-indigo-300 hover:bg-indigo-100"
          >
            <UiIcon name="x" size={11} />
            <span>清除步骤筛选</span>
          </button>
        )}
      </div>

      <div className="overflow-auto rounded-xl border border-zinc-200 dark:border-zinc-800 bg-zinc-50/60 dark:bg-zinc-950/50">
        <div
          className="relative"
          style={{
            width: `${layout.width}px`,
            height: `${layout.height}px`,
            minWidth: "100%",
          }}
        >
          {/* Dependency Edges SVG Layer */}
          <svg
            width={layout.width}
            height={layout.height}
            className="pointer-events-none absolute inset-0"
            aria-hidden="true"
          >
            <defs>
              <marker
                id="dag-arrow-pending"
                markerWidth="8"
                markerHeight="8"
                refX="7"
                refY="4"
                orient="auto"
              >
                <path d="M 0 1 L 7 4 L 0 7 z" fill="#a1a1aa" />
              </marker>
              <marker
                id="dag-arrow-running"
                markerWidth="8"
                markerHeight="8"
                refX="7"
                refY="4"
                orient="auto"
              >
                <path d="M 0 1 L 7 4 L 0 7 z" fill="#6366f1" />
              </marker>
              <marker
                id="dag-arrow-succeeded"
                markerWidth="8"
                markerHeight="8"
                refX="7"
                refY="4"
                orient="auto"
              >
                <path d="M 0 1 L 7 4 L 0 7 z" fill="#10b981" />
              </marker>
              <marker
                id="dag-arrow-failed"
                markerWidth="8"
                markerHeight="8"
                refX="7"
                refY="4"
                orient="auto"
              >
                <path d="M 0 1 L 7 4 L 0 7 z" fill="#f43f5e" />
              </marker>
            </defs>

            {layout.edges.map((edge) => {
              const x1 = edge.from.x + CARD_W;
              const y1 = edge.from.y + CARD_H / 2;
              const x2 = edge.to.x;
              const y2 = edge.to.y + CARD_H / 2;
              const dx = Math.max(36, Math.abs(x2 - x1) * 0.5);
              const d = `M ${x1} ${y1} C ${x1 + dx} ${y1}, ${x2 - dx} ${y2}, ${x2} ${y2}`;

              const stroke =
                edge.status === "running"
                  ? "#6366f1"
                  : edge.status === "succeeded"
                    ? "#10b981"
                    : edge.status === "failed"
                      ? "#f43f5e"
                      : "#a1a1aa";

              const isHighlighted =
                selectedStepId === edge.from.step.id ||
                selectedStepId === edge.to.step.id;

              return (
                <path
                  key={edge.id}
                  d={d}
                  fill="none"
                  stroke={stroke}
                  strokeWidth={isHighlighted ? 2.5 : 1.75}
                  strokeOpacity={
                    selectedStepId && !isHighlighted ? 0.35 : 0.9
                  }
                  strokeDasharray={edge.status === "running" ? "6 4" : undefined}
                  markerEnd={`url(#dag-arrow-${edge.status})`}
                >
                  {edge.status === "running" && (
                    <animate
                      attributeName="stroke-dashoffset"
                      from="20"
                      to="0"
                      dur="0.9s"
                      repeatCount="indefinite"
                    />
                  )}
                </path>
              );
            })}
          </svg>

          {/* Step Node Cards */}
          {layout.positioned.map((node) => {
            const { step } = node;
            const meta = statusMeta(step.status);
            const selected = selectedStepId === step.id;
            const duration = formatStepDuration(
              step.started_at,
              step.finished_at,
              nowMs
            );
            const nodeName = step.node_id
              ? nodeNameById.get(step.node_id) || step.node_id
              : "";
            const title =
              step.step_key && step.name && step.name !== step.step_key
                ? `${step.step_key} · ${step.name}`
                : step.name || step.step_key || `Step #${step.step_index + 1}`;

            return (
              <button
                key={step.id}
                type="button"
                onClick={() =>
                  onSelectStep?.(selected ? null : step.id)
                }
                style={{
                  left: `${node.x}px`,
                  top: `${node.y}px`,
                  width: `${CARD_W}px`,
                  height: `${CARD_H}px`,
                }}
                className={`absolute flex flex-col justify-between rounded-xl border p-3 text-left transition-all shadow-xs ${
                  meta.borderCls
                } ${
                  selected
                    ? "ring-2 ring-indigo-500 border-indigo-500 shadow-md"
                    : "hover:border-indigo-300 dark:hover:border-indigo-700"
                }`}
              >
                <div className="flex items-start justify-between gap-2">
                  <div className="flex items-center gap-1.5 min-w-0">
                    <span
                      className={`h-2 w-2 rounded-full shrink-0 ${meta.dotCls} ${
                        meta.pulse ? "animate-pulse" : ""
                      }`}
                    />
                    <span className="truncate text-xs font-bold text-zinc-900 dark:text-zinc-100">
                      {title}
                    </span>
                  </div>
                  <UiIcon
                    name={meta.icon}
                    size={13}
                    className={`shrink-0 ${
                      meta.pulse ? "animate-spin text-indigo-500" : "text-zinc-400"
                    }`}
                  />
                </div>

                <div className="flex flex-wrap items-center gap-1">
                  <Tag size="sm" tone={meta.tone} label={meta.label} />
                  {step.engine && (
                    <Tag
                      size="sm"
                      tone="sky"
                      label={formatEngine(step.engine)}
                    />
                  )}
                  {duration && (
                    <span className="ml-auto font-mono text-[10px] text-zinc-500 dark:text-zinc-400">
                      {duration}
                    </span>
                  )}
                </div>

                <div className="flex items-center justify-between gap-2 text-[10.5px] text-zinc-500 dark:text-zinc-400">
                  <span className="truncate font-mono">
                    {nodeName || step.project || `Layer ${node.layer + 1}`}
                  </span>
                  {step.depends_on && step.depends_on.length > 0 && (
                    <span className="shrink-0 font-mono text-[10px] text-zinc-400">
                      deps:{step.depends_on.length}
                    </span>
                  )}
                </div>
              </button>
            );
          })}
        </div>
      </div>
    </div>
  );
};

export default WorkflowDagGraph;
