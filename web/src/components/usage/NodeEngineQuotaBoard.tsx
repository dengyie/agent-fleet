import React from "react";
import type {
  EngineQuotaSummary,
  EngineQuotaWindow,
  NodeEngineQuotaRecord,
} from "../../api/types";
import { formatEngine, formatRelativeTime } from "../../utils/format";
import { formatResetCountdown } from "../agy/agyUtils";
import { EmptyState } from "../ui/EmptyState";
import { StatusIndicator } from "../ui/StatusIndicator";
import { Tag, type TagTone } from "../ui/Tag";
import { UiIcon } from "../ui/UiIcon";
import { UsageMeter, type UsageMeterTone } from "../ui/UsageMeter";

export interface NodeEngineQuotaBoardProps {
  nodeQuotas: NodeEngineQuotaRecord[];
}

const ENGINE_ORDER = ["agy", "codex", "claude_code"] as const;

function sortEngineEntries(
  quotas?: Record<string, EngineQuotaSummary>
): [string, EngineQuotaSummary][] {
  if (!quotas) return [];
  return Object.entries(quotas).sort(([a], [b]) => {
    const idxA = ENGINE_ORDER.indexOf(a as (typeof ENGINE_ORDER)[number]);
    const idxB = ENGINE_ORDER.indexOf(b as (typeof ENGINE_ORDER)[number]);
    const rankA = idxA >= 0 ? idxA : 99;
    const rankB = idxB >= 0 ? idxB : 99;
    if (rankA !== rankB) return rankA - rankB;
    return a.localeCompare(b);
  });
}

function resolveRemainingPct(win?: EngineQuotaWindow): number | null {
  if (!win) return null;
  if (typeof win.remaining_pct === "number" && !Number.isNaN(win.remaining_pct)) {
    return Math.min(100, Math.max(0, Math.round(win.remaining_pct)));
  }
  if (typeof win.used_pct === "number" && !Number.isNaN(win.used_pct)) {
    return Math.min(100, Math.max(0, Math.round(100 - win.used_pct)));
  }
  return null;
}

function remainingTone(remainingPct: number): UsageMeterTone {
  if (remainingPct <= 10) return "danger";
  if (remainingPct <= 30) return "warning";
  return "ok";
}

function quotaStatusTone(status?: string): TagTone {
  switch ((status || "").toLowerCase()) {
    case "ok":
    case "healthy":
    case "available":
      return "emerald";
    case "warning":
    case "degraded":
    case "rate_limited":
      return "amber";
    case "error":
    case "auth_failed":
    case "exhausted":
      return "rose";
    default:
      return "neutral";
  }
}

function formatTokenCount(val?: number): string {
  if (typeof val !== "number" || Number.isNaN(val)) return "--";
  if (val >= 1_000_000) return `${(val / 1_000_000).toFixed(2)}M`;
  if (val >= 1_000) return `${(val / 1_000).toFixed(1)}K`;
  return val.toLocaleString("en-US");
}

function formatCostUsd(val?: number): string {
  if (typeof val !== "number" || Number.isNaN(val)) return "--";
  if (val >= 100) return `$${val.toFixed(0)}`;
  if (val >= 1) return `$${val.toFixed(2)}`;
  return `$${val.toFixed(4)}`;
}

const WindowMeterOrEmpty: React.FC<{
  fallbackLabel: string;
  windowData?: EngineQuotaWindow;
}> = ({ fallbackLabel, windowData }) => {
  const remaining = resolveRemainingPct(windowData);
  const label = windowData?.label || fallbackLabel;

  if (remaining === null) {
    return (
      <div className="rounded-xl border border-dashed border-zinc-200 dark:border-zinc-800 bg-zinc-50/60 dark:bg-zinc-950/30 p-3 flex items-center justify-between gap-2">
        <span className="text-xs font-medium text-zinc-600 dark:text-zinc-300">
          {label}
        </span>
        <Tag size="sm" tone="neutral" label="暂未观测" />
      </div>
    );
  }

  const resetLabel = formatResetCountdown(windowData?.reset_time);

  return (
    <UsageMeter
      label={label}
      used={100 - remaining}
      limit={100}
      unit="%"
      percentOverride={remaining}
      tone={remainingTone(remaining)}
      summaryLeft={`剩余 ${remaining}%`}
      summaryRight={resetLabel ? `重置 ${resetLabel}` : "已观测"}
    />
  );
};

export const NodeEngineQuotaBoard: React.FC<NodeEngineQuotaBoardProps> = ({
  nodeQuotas,
}) => {
  const nodesWithQuotas = nodeQuotas.filter(
    (n) => n.engine_quotas && Object.keys(n.engine_quotas).length > 0
  );

  return (
    <section
      aria-label="多引擎本地限额与用量概览"
      className="rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-4 shadow-sm space-y-4"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="text-xs font-bold text-zinc-900 dark:text-zinc-100 flex items-center gap-1.5">
            <UiIcon name="cpu" size={14} className="text-indigo-500" />
            <span>多引擎本地限额与用量概览</span>
          </h3>
          <p className="text-[11px] text-zinc-500 dark:text-zinc-400">
            如实展示各节点上报的 AGY CLI 限额、Codex 本地速率窗口与 Claude Code 本地 JSONL 统计（无虚假估算）
          </p>
        </div>
      </div>

      {nodesWithQuotas.length === 0 ? (
        <EmptyState
          icon="trending-up"
          title="暂未观测到多引擎本地限额数据"
          description="当计算节点上报 agy_usage_cli、codex_local_jsonl 或 claude_local_jsonl 遥测后，将在此显示各引擎真实窗口与用量。"
        />
      ) : (
        <div className="space-y-4">
          {nodesWithQuotas.map((node) => {
            const entries = sortEngineEntries(node.engine_quotas);
            return (
              <div
                key={node.node_id}
                className="rounded-xl border border-zinc-200 dark:border-zinc-800 bg-zinc-50/50 dark:bg-zinc-950/30 p-3.5 space-y-3"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <StatusIndicator
                      status={node.status === "online" ? "online" : "offline"}
                      label={node.status === "online" ? "在线" : "离线"}
                    />
                    <span className="text-xs font-bold text-zinc-900 dark:text-zinc-100">
                      {node.node_name}
                    </span>
                  </div>
                  <span className="font-mono text-[10.5px] text-zinc-400">
                    {entries.length} 个引擎数据源
                  </span>
                </div>

                <div className="grid grid-cols-1 lg:grid-cols-3 gap-3">
                  {entries.map(([engineKey, quota]) => {
                    const isAGY =
                      engineKey === "agy" || quota.source === "agy_usage_cli";
                    const isCodex =
                      engineKey === "codex" ||
                      quota.source === "codex_local_jsonl";
                    const isClaude =
                      engineKey === "claude_code" ||
                      quota.source === "claude_local_jsonl";

                    return (
                      <div
                        key={engineKey}
                        className="rounded-xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-3.5 space-y-3 flex flex-col justify-between"
                      >
                        <div className="space-y-2.5">
                          <div className="flex flex-wrap items-center justify-between gap-1.5">
                            <span className="text-xs font-bold text-zinc-900 dark:text-zinc-100">
                              {formatEngine(quota.engine || engineKey)}
                            </span>
                            <div className="flex flex-wrap items-center gap-1">
                              <Tag
                                size="sm"
                                tone="sky"
                                label={quota.source || "unknown"}
                              />
                              <Tag
                                size="sm"
                                tone={quotaStatusTone(quota.status)}
                                label={quota.status || "unknown"}
                              />
                            </div>
                          </div>

                          {quota.account_hint && (
                            <div className="truncate font-mono text-[10.5px] text-zinc-500 dark:text-zinc-400">
                              {quota.account_hint}
                            </div>
                          )}

                          {/* AGY & Codex: primary 5h / secondary Weekly rate limit windows */}
                          {(isAGY || isCodex) && (
                            <div className="space-y-2">
                              <WindowMeterOrEmpty
                                fallbackLabel="5h 窗口剩余"
                                windowData={quota.primary_window}
                              />
                              <WindowMeterOrEmpty
                                fallbackLabel="Weekly 窗口剩余"
                                windowData={quota.secondary_window}
                              />
                            </div>
                          )}

                          {/* Codex & Claude Code: truthful 24h / 7d local JSONL counters */}
                          {(isCodex || isClaude || (!isAGY && (quota.tokens_24h !== undefined || quota.tokens_7d !== undefined))) && (
                            <div className="grid grid-cols-2 gap-2 pt-0.5">
                              <div className="rounded-lg border border-zinc-100 dark:border-zinc-800 bg-zinc-50/70 dark:bg-zinc-950/40 px-2.5 py-2">
                                <div className="text-[10px] text-zinc-500 dark:text-zinc-400">
                                  24h Tokens / 请求
                                </div>
                                <div className="mt-0.5 font-mono text-xs font-bold text-zinc-900 dark:text-zinc-100">
                                  {formatTokenCount(quota.tokens_24h)}
                                </div>
                                <div className="font-mono text-[10px] text-zinc-400">
                                  {typeof quota.requests_24h === "number"
                                    ? `${quota.requests_24h.toLocaleString("en-US")} req`
                                    : "-- req"}
                                </div>
                              </div>

                              <div className="rounded-lg border border-zinc-100 dark:border-zinc-800 bg-zinc-50/70 dark:bg-zinc-950/40 px-2.5 py-2">
                                <div className="text-[10px] text-zinc-500 dark:text-zinc-400">
                                  7d Tokens / 请求
                                </div>
                                <div className="mt-0.5 font-mono text-xs font-bold text-zinc-900 dark:text-zinc-100">
                                  {formatTokenCount(quota.tokens_7d)}
                                </div>
                                <div className="font-mono text-[10px] text-zinc-400">
                                  {typeof quota.requests_7d === "number"
                                    ? `${quota.requests_7d.toLocaleString("en-US")} req`
                                    : "-- req"}
                                </div>
                              </div>
                            </div>
                          )}

                          {isClaude && (
                            <div className="flex items-center justify-between rounded-lg border border-zinc-100 dark:border-zinc-800 bg-zinc-50/70 dark:bg-zinc-950/40 px-2.5 py-2 text-[11px]">
                              <span className="text-zinc-500 dark:text-zinc-400">
                                7d 估算费用 (本地 JSONL)
                              </span>
                              <span className="font-mono font-bold text-emerald-600 dark:text-emerald-400">
                                {formatCostUsd(quota.cost_7d_usd)}
                              </span>
                            </div>
                          )}

                          {quota.message && (
                            <p className="text-[10.5px] text-zinc-500 dark:text-zinc-400 break-words">
                              {quota.message}
                            </p>
                          )}
                        </div>

                        {quota.updated_at && (
                          <div className="pt-1 border-t border-zinc-100 dark:border-zinc-800 text-[10px] text-zinc-400 flex items-center justify-between">
                            <span>采集更新</span>
                            <span>{formatRelativeTime(quota.updated_at)}</span>
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              </div>
            );
          })}
        </div>
      )}
    </section>
  );
};

export default NodeEngineQuotaBoard;
