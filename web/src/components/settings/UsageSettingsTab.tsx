import React, { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../../api/client";
import type { UsageBucket } from "../../api/types";
import { DataTable, type DataTableColumn } from "../ui/DataTable";
import StatCard from "../ui/StatCard";
import TokenCostBreakdown, {
  type TokenCostSegment,
  type TokenUsageRow,
} from "../ui/TokenCostBreakdown";
import { UiIcon } from "../ui/UiIcon";
import { NodeEngineQuotaBoard } from "../usage/NodeEngineQuotaBoard";
import {
  buildUsageExportFilename,
  formatUsageBucketsCSV,
} from "./usageExport";

const USAGE_COLUMNS: DataTableColumn[] = [
  { key: "key", label: "维度标识", align: "left" },
  { key: "requests", label: "请求次数", align: "right" },
  { key: "tokens_in", label: "输入 Tokens", align: "right" },
  { key: "tokens_out", label: "输出 Tokens", align: "right" },
  { key: "cost_usd", label: "费用 (USD)", align: "right" },
];

function formatUsd(val: number): string {
  if (val >= 100) return `$${val.toFixed(0)}`;
  if (val >= 1) return `$${val.toFixed(2)}`;
  return `$${val.toFixed(4)}`;
}

export const UsageSettingsTab: React.FC = () => {
  const [usageDays, setUsageDays] = useState<number>(30);
  const [usageDim, setUsageDim] = useState<
    "by_model" | "by_provider" | "by_node" | "by_date"
  >("by_model");

  const usageQuery = useQuery({
    queryKey: ["usage-summary", usageDays],
    queryFn: () => api.getUsageSummary(usageDays),
  });

  const usageReport = usageQuery.data?.summary;
  const nodeEngineQuotas = useMemo(
    () => usageQuery.data?.node_engine_quotas ?? [],
    [usageQuery.data?.node_engine_quotas]
  );

  const costSegments = useMemo<TokenCostSegment[]>(() => {
    if (!usageReport) return [];
    const byProvider = usageReport.by_provider ?? [];
    const byModel = usageReport.by_model ?? [];
    const source = byProvider.length > 0 ? byProvider : byModel;
    return source.map((b) => ({
      id: b.key || "unknown",
      label: b.key || "(unknown)",
      amountUsd: b.cost_usd ?? 0,
    }));
  }, [usageReport]);

  const tokenUsageRows = useMemo<TokenUsageRow[]>(() => {
    if (!usageReport) return [];
    const totalTokens =
      (usageReport.total_tokens_in ?? 0) + (usageReport.total_tokens_out ?? 0);
    return (usageReport.by_model ?? []).slice(0, 8).map((b) => {
      const tokens = (b.tokens_in ?? 0) + (b.tokens_out ?? 0);
      const percent =
        totalTokens > 0 ? Math.round((tokens / totalTokens) * 100) : 0;
      return {
        id: b.key || "unknown",
        label: b.key || "(unknown)",
        tokens,
        percent,
      };
    });
  }, [usageReport]);

  const activeUsageBuckets = useMemo<UsageBucket[]>(() => {
    if (!usageReport) return [];
    return usageReport[usageDim] ?? [];
  }, [usageReport, usageDim]);

  const handleExportCSV = () => {
    if (activeUsageBuckets.length === 0) return;
    const csv = formatUsageBucketsCSV(activeUsageBuckets, usageDim);
    const blob = new Blob(["\uFEFF", csv], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = buildUsageExportFilename(usageDays, usageDim);
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
  };

  const usageTableRows = useMemo(
    () =>
      activeUsageBuckets.map((b) => ({
        key: b.key || "(hub / local)",
        requests: b.requests.toLocaleString("en-US"),
        tokens_in: b.tokens_in.toLocaleString("en-US"),
        tokens_out: b.tokens_out.toLocaleString("en-US"),
        cost_usd: formatUsd(b.cost_usd),
      })),
    [activeUsageBuckets]
  );

  const dailyCostTrend = useMemo(
    () => (usageReport?.by_date ?? []).map((b) => b.cost_usd),
    [usageReport]
  );
  const dailyReqTrend = useMemo(
    () => (usageReport?.by_date ?? []).map((b) => b.requests),
    [usageReport]
  );

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-xs font-bold text-zinc-900 dark:text-zinc-100">
            Token 与费用统计报表
          </h2>
          <p className="text-[11px] text-zinc-500 dark:text-zinc-400">
            聚合统计 Hub 主助手、工作流及节点 Turn 的模型消耗
          </p>
        </div>

        <div className="flex items-center gap-1.5">
          {[7, 30, 90].map((d) => (
            <button
              key={d}
              type="button"
              onClick={() => setUsageDays(d)}
              className={`rounded-lg px-2.5 py-1 text-xs font-medium ${
                usageDays === d
                  ? "bg-indigo-600 text-white"
                  : "border border-zinc-200 dark:border-zinc-700 text-zinc-600 dark:text-zinc-300 hover:bg-zinc-50 dark:hover:bg-zinc-800"
              }`}
            >
              近 {d} 天
            </button>
          ))}
        </div>
      </div>

      {usageQuery.isError && (
        <div
          role="alert"
          className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 px-3.5 py-2.5 text-xs text-rose-700 dark:text-rose-300"
        >
          <span>
            加载用量统计失败：
            {usageQuery.error instanceof Error ? usageQuery.error.message : "未知错误"}
          </span>
          <button
            type="button"
            onClick={() => void usageQuery.refetch()}
            className="rounded-lg border border-rose-300 dark:border-rose-800 px-2.5 py-1 text-[11px] font-medium hover:bg-rose-100 dark:hover:bg-rose-900/40"
          >
            重试
          </button>
        </div>
      )}

      {/* StatCards */}
      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
        <StatCard
          label={`总请求数 (${usageDays}d)`}
          value={
            usageReport
              ? (usageReport.total_requests ?? 0).toLocaleString("en-US")
              : "-"
          }
          icon="zap"
          trend={dailyReqTrend.length > 1 ? dailyReqTrend : undefined}
        />
        <StatCard
          label={`输入 Tokens (${usageDays}d)`}
          value={
            usageReport
              ? (usageReport.total_tokens_in ?? 0).toLocaleString("en-US")
              : "-"
          }
          icon="arrow-up"
        />
        <StatCard
          label={`输出 Tokens (${usageDays}d)`}
          value={
            usageReport
              ? (usageReport.total_tokens_out ?? 0).toLocaleString("en-US")
              : "-"
          }
          icon="arrow-down"
        />
        <StatCard
          label={`总估算费用 (${usageDays}d)`}
          value={
            usageReport ? formatUsd(usageReport.total_cost_usd ?? 0) : "-"
          }
          icon="credit-card"
          trend={dailyCostTrend.length > 1 ? dailyCostTrend : undefined}
        />
      </div>

      {/* Multi-Engine Local Quotas & Usage */}
      <NodeEngineQuotaBoard nodeQuotas={nodeEngineQuotas} />

      {/* TokenCostBreakdown */}
      <TokenCostBreakdown
        title={`费用与模型 Token 分布（近 ${usageDays} 天）`}
        segments={costSegments}
        usageRows={tokenUsageRows}
        spendUsed={usageReport?.total_cost_usd ?? 0}
      />

      {/* Dimensional DataTable */}
      <div className="rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-4 shadow-sm space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-xs font-bold text-zinc-900 dark:text-zinc-100">
            明细统计表
          </h3>
          <div className="flex flex-wrap items-center gap-1.5">
            {(
              [
                ["by_model", "按模型"],
                ["by_provider", "按服务商"],
                ["by_node", "按节点"],
                ["by_date", "按日期"],
              ] as const
            ).map(([dim, label]) => (
              <button
                key={dim}
                type="button"
                onClick={() => setUsageDim(dim)}
                className={`rounded-lg px-2.5 py-1 text-[11px] font-medium ${
                  usageDim === dim
                    ? "bg-indigo-50 text-indigo-700 dark:bg-indigo-950/60 dark:text-indigo-300"
                    : "text-zinc-500 hover:bg-zinc-100 dark:hover:bg-zinc-800"
                }`}
              >
                {label}
              </button>
            ))}
            <button
              type="button"
              disabled={activeUsageBuckets.length === 0}
              onClick={handleExportCSV}
              aria-label="导出用量报表 CSV"
              className="ml-1 inline-flex items-center gap-1 rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1 text-[11px] font-medium text-zinc-700 dark:text-zinc-200 hover:bg-zinc-50 dark:hover:bg-zinc-800 disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
            >
              <UiIcon name="download" size={12} />
              <span>导出 CSV</span>
            </button>
          </div>
        </div>

        <DataTable
          columns={USAGE_COLUMNS}
          rows={usageTableRows}
          emptyText="当前时间窗口内暂无用量记录"
        />
      </div>
    </div>
  );
};

export default UsageSettingsTab;
