// 已查 awesome-ui v3.19.0 registry 无对应整表复合组件，复用 Tag / UiIcon / StatusIndicator 组装节点 T3 能力账本
import React, { useState } from "react";
import { api } from "../../api/client";
import type {
  CapabilityEvidence,
  CapabilityStatus,
  EngineCapabilityEntry,
  NodeCapabilitiesResponse,
  NodeRecord,
} from "../../api/types";
import { formatEngine } from "../../utils/format";
import { StatusIndicator } from "../ui/StatusIndicator";
import { Tag, type TagTone } from "../ui/Tag";
import { UiIcon } from "../ui/UiIcon";

export interface NodeCapabilityMatrixProps {
  nodes: NodeRecord[];
  defaultExpanded?: boolean;
}

const CAPABILITY_DIMENSIONS: Array<{ key: string; label: string }> = [
  { key: "generic_question", label: "提问澄清" },
  { key: "plan_checkpoint", label: "计划节点" },
  { key: "subagent_background", label: "子任务" },
  { key: "active_steer", label: "实时 Steer" },
  { key: "permission_approval", label: "工具审批" },
  { key: "per_turn_diff", label: "Turn Diff" },
  { key: "cancel_interrupt", label: "中断停止" },
  { key: "model_mode_control", label: "模型/模式" },
  { key: "usage_cost", label: "用量计费" },
  { key: "capture_quality", label: "采集状态" },
  { key: "native_terminal", label: "本地终端" },
  { key: "slot_isolation", label: "槽位隔离" },
  { key: "exact_resume", label: "精确续聊" },
  { key: "streaming_text", label: "流式输出" },
  { key: "tool_timeline", label: "工具时间线" },
  { key: "file_broker", label: "File Broker" },
  { key: "terminal_broker", label: "Term Broker" },
];

function effectiveCapabilityEvidence(
  dim: string,
  ev?: CapabilityEvidence
): CapabilityEvidence {
  if (!ev) {
    return {
      status: "unknown",
      source: "not_reported",
      reason: "未上报该维度能力",
    };
  }
  if ((dim === "file_broker" || dim === "terminal_broker") && ev.status === "supported") {
    return {
      status: "unsupported",
      source: ev.source || "guard",
      reason: ev.reason || "Broker 能力尚未启用",
    };
  }
  return ev;
}

function capabilityBadgeMeta(status: CapabilityStatus): {
  label: string;
  tone: TagTone;
} {
  switch (status) {
    case "supported":
      return { label: "支持", tone: "emerald" };
    case "partial":
      return { label: "部分", tone: "amber" };
    case "unsupported":
      return { label: "不支持", tone: "rose" };
    case "unknown":
    default:
      return { label: "未知", tone: "neutral" };
  }
}

export const NodeCapabilityMatrix: React.FC<NodeCapabilityMatrixProps> = ({
  nodes,
  defaultExpanded = false,
}) => {
  const [expanded, setExpanded] = useState(defaultExpanded);
  const [fetchedByNode, setFetchedByNode] = useState<Record<string, NodeCapabilitiesResponse>>({});
  const [loadingNodeId, setLoadingNodeId] = useState<string | null>(null);
  const [fetchErrorByNode, setFetchErrorByNode] = useState<Record<string, string>>({});

  const handleInspectNode = async (nodeId: string) => {
    setLoadingNodeId(nodeId);
    setFetchErrorByNode((prev) => {
      const next = { ...prev };
      delete next[nodeId];
      return next;
    });
    try {
      const res = await api.getNodeCapabilities(nodeId);
      setFetchedByNode((prev) => ({ ...prev, [nodeId]: res }));
    } catch (err) {
      setFetchErrorByNode((prev) => ({
        ...prev,
        [nodeId]: err instanceof Error ? err.message : "加载能力账本失败",
      }));
    } finally {
      setLoadingNodeId(null);
    }
  };

  return (
    <section
      aria-label="节点 T3 能力账本"
      className="rounded-2xl border border-[var(--fleet-border)] bg-[var(--fleet-panel)] shadow-sm overflow-hidden"
    >
      <div className="flex flex-wrap items-center justify-between gap-2 px-4 py-3">
        <button
          type="button"
          aria-expanded={expanded}
          onClick={() => setExpanded((v) => !v)}
          className="flex flex-1 items-center gap-2 text-left min-w-0"
        >
          <UiIcon name="sliders" size={15} className="text-[var(--fleet-accent)] shrink-0" />
          <div className="min-w-0">
            <div className="flex items-center gap-2 flex-wrap">
              <span className="text-xs font-bold text-[var(--fleet-text)]">
                T3 引擎能力账本 (Capability Matrix)
              </span>
              <Tag size="sm" tone="neutral" label={`${nodes.length} 节点`} />
            </div>
            <p className="text-[11px] text-[var(--fleet-muted)] truncate">
              按节点与引擎真实探测状态展示协议、二进制版本与 T3 交互维度支持度
            </p>
          </div>
          <UiIcon
            name={expanded ? "chevron-up" : "chevron-down"}
            size={15}
            className="ml-auto text-[var(--fleet-muted)] shrink-0"
          />
        </button>
      </div>

      {expanded && (
        <div className="border-t border-[var(--fleet-border)] px-4 py-3 space-y-4">
          {nodes.length === 0 ? (
            <div className="rounded-xl border border-dashed border-zinc-200 dark:border-zinc-800 py-5 text-center text-xs text-[var(--fleet-muted)]">
              暂无已接入节点，节点上线并上报心跳后将在此展示能力账本
            </div>
          ) : (
            nodes.map((node) => {
              const fetched = fetchedByNode[node.id];
              const tel = node.telemetry;
              const os = fetched?.os || tel?.os || "unknown";
              const arch = fetched?.arch || tel?.arch || "unknown";
              const telemetryCaps = tel?.engine_capabilities;
              const effectiveCaps: Record<string, EngineCapabilityEntry> | undefined =
                fetched?.engine_capabilities && Object.keys(fetched.engine_capabilities).length > 0
                  ? fetched.engine_capabilities
                  : telemetryCaps && Object.keys(telemetryCaps).length > 0
                    ? telemetryCaps
                    : undefined;

              const entries = effectiveCaps ? Object.entries(effectiveCaps) : [];
              const fetchErr = fetchErrorByNode[node.id];

              return (
                <div
                  key={node.id}
                  className="rounded-xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-3.5 space-y-3"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-2 min-w-0">
                      <UiIcon name="cpu" size={14} className="text-zinc-500 shrink-0" />
                      <span className="text-xs font-bold text-zinc-900 dark:text-zinc-100">
                        {node.name}
                      </span>
                      <StatusIndicator
                        status={node.status === "online" ? "online" : "offline"}
                        label={node.status === "online" ? "在线" : "离线"}
                      />
                      <span className="font-mono text-[11px] text-zinc-500 dark:text-zinc-400">
                        {os} / {arch}
                      </span>
                    </div>

                    <button
                      type="button"
                      disabled={loadingNodeId === node.id}
                      onClick={() => void handleInspectNode(node.id)}
                      className="inline-flex items-center gap-1 rounded-lg border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-2.5 py-1 text-[11px] font-medium text-zinc-700 dark:text-zinc-300 hover:border-indigo-400 hover:text-indigo-600 dark:hover:text-indigo-400 disabled:opacity-50"
                    >
                      <UiIcon
                        name="refresh"
                        size={11}
                        className={loadingNodeId === node.id ? "animate-spin" : ""}
                      />
                      <span>{loadingNodeId === node.id ? "核验中..." : "核验实时账本"}</span>
                    </button>
                  </div>

                  {fetchErr && (
                    <div className="rounded-lg border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 px-2.5 py-1.5 text-[11px] text-rose-700 dark:text-rose-300">
                      {fetchErr}
                    </div>
                  )}

                  {entries.length === 0 ? (
                    <div className="flex flex-wrap items-center gap-2 rounded-lg border border-dashed border-zinc-200 dark:border-zinc-800 bg-zinc-50/70 dark:bg-zinc-950/40 px-3 py-2.5 text-xs text-zinc-500 dark:text-zinc-400">
                      <Tag size="sm" tone="neutral" icon="info" label="未上报能力账本 (unknown)" />
                      <span>
                        该节点心跳暂未包含 engine_capabilities 字段，可点击右侧「核验实时账本」向控制平面获取回退评估。
                      </span>
                    </div>
                  ) : (
                    <div className="overflow-x-auto">
                      <table className="w-full text-left border-collapse text-[11px]">
                        <thead>
                          <tr className="border-b border-zinc-200 dark:border-zinc-800 text-zinc-500 dark:text-zinc-400">
                            <th className="py-1.5 pr-3 font-semibold whitespace-nowrap">引擎</th>
                            <th className="py-1.5 pr-3 font-semibold whitespace-nowrap">版本</th>
                            <th className="py-1.5 pr-3 font-semibold whitespace-nowrap">协议</th>
                            <th className="py-1.5 font-semibold">T3 能力维度</th>
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-zinc-100 dark:divide-zinc-800/80">
                          {entries.map(([engKey, entry]) => (
                            <tr key={engKey} className="align-top">
                              <td className="py-2 pr-3 whitespace-nowrap">
                                <div className="flex items-center gap-1.5">
                                  <span className="font-semibold text-zinc-800 dark:text-zinc-200">
                                    {formatEngine(entry.engine || engKey)}
                                  </span>
                                  <Tag
                                    size="sm"
                                    tone={entry.installed ? "emerald" : "neutral"}
                                    label={entry.installed ? "已安装" : "未安装"}
                                  />
                                </div>
                              </td>
                              <td className="py-2 pr-3 font-mono whitespace-nowrap text-zinc-600 dark:text-zinc-300">
                                {entry.version || "—"}
                              </td>
                              <td className="py-2 pr-3 font-mono whitespace-nowrap text-zinc-600 dark:text-zinc-300">
                                {entry.protocol || "unknown"}
                              </td>
                              <td className="py-2">
                                <div className="flex flex-wrap gap-1">
                                  {CAPABILITY_DIMENSIONS.map((dim) => {
                                    const ev = effectiveCapabilityEvidence(
                                      dim.key,
                                      entry.capabilities?.[dim.key]
                                    );
                                    const meta = capabilityBadgeMeta(ev.status);
                                    const tip = [
                                      `${dim.key}: ${ev.status}`,
                                      ev.source ? `来源: ${ev.source}` : null,
                                      ev.reason ? `原因: ${ev.reason}` : null,
                                    ]
                                      .filter(Boolean)
                                      .join(" · ");
                                    return (
                                      <span key={dim.key} title={tip} className="inline-flex">
                                        <Tag
                                          size="sm"
                                          tone={meta.tone}
                                          label={`${dim.label}: ${meta.label}`}
                                        />
                                      </span>
                                    );
                                  })}
                                </div>
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                </div>
              );
            })
          )}
        </div>
      )}
    </section>
  );
};

export default NodeCapabilityMatrix;
