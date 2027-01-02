import React, { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../../api/client";
import type { AuditLogEntry } from "../../api/types";
import { formatRelativeTime } from "../../utils/format";
import { downloadBlob } from "../../utils/download";
import { EmptyState } from "../ui/EmptyState";
import { UiIcon } from "../ui/UiIcon";
import { buildAuditExportFilename, formatAuditLogsCSV } from "./auditExport";

export interface AuditLogTabProps {
  isAdmin: boolean;
}

const PAGE_SIZE = 25;

const TARGET_TYPE_OPTIONS = [
  { value: "", label: "全部对象类型" },
  { value: "session", label: "会话 (session)" },
  { value: "node", label: "节点 (node)" },
  { value: "user", label: "用户 (user)" },
  { value: "job", label: "工作流 (job)" },
  { value: "provider_account", label: "账号池 (provider_account)" },
  { value: "mcp_connector", label: "MCP 连接器 (mcp_connector)" },
  { value: "settings", label: "系统设置 (settings)" },
];

export const AuditLogTab: React.FC<AuditLogTabProps> = ({ isAdmin }) => {
  const [queryInput, setQueryInput] = useState("");
  const [actionFilter, setActionFilter] = useState("");
  const [targetTypeFilter, setTargetTypeFilter] = useState("");
  const [debouncedQ, setDebouncedQ] = useState("");
  const [debouncedAction, setDebouncedAction] = useState("");
  const [offset, setOffset] = useState(0);
  const [expandedId, setExpandedId] = useState<number | null>(null);

  useEffect(() => {
    const trimmed = queryInput.trim();
    if (!trimmed) {
      setDebouncedQ("");
      return;
    }
    const timer = window.setTimeout(() => setDebouncedQ(trimmed), 250);
    return () => window.clearTimeout(timer);
  }, [queryInput]);

  useEffect(() => {
    const trimmed = actionFilter.trim();
    if (!trimmed) {
      setDebouncedAction("");
      return;
    }
    const timer = window.setTimeout(() => setDebouncedAction(trimmed), 250);
    return () => window.clearTimeout(timer);
  }, [actionFilter]);

  const q = debouncedQ;
  const action = debouncedAction;
  const targetType = targetTypeFilter.trim();

  const auditQuery = useQuery({
    queryKey: ["audit-logs", { q, action, targetType, offset }],
    queryFn: () =>
      api.listAuditLogs({
        q: q || undefined,
        action: action || undefined,
        target_type: targetType || undefined,
        limit: PAGE_SIZE,
        offset,
      }),
    enabled: isAdmin,
  });

  if (!isAdmin) {
    return (
      <div className="rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-8 text-center">
        <div className="mx-auto mb-3 inline-flex rounded-xl bg-zinc-100 dark:bg-zinc-800 p-3 text-zinc-500">
          <UiIcon name="lock" size={20} />
        </div>
        <h2 className="text-sm font-bold text-zinc-900 dark:text-zinc-100">
          仅管理员可查看系统审计日志
        </h2>
        <p className="mt-1 text-xs text-zinc-500 dark:text-zinc-400">
          审计记录包含控制平面操作轨迹，请联系管理员账号访问。
        </p>
      </div>
    );
  }

  const entries: AuditLogEntry[] = auditQuery.data?.entries ?? [];
  const total = auditQuery.data?.total ?? 0;
  const hasMore = Boolean(auditQuery.data?.has_more);

  const resetAndSet = (setter: (value: string) => void) => (value: string) => {
    setOffset(0);
    setExpandedId(null);
    setter(value);
  };

  return (
    <div className="space-y-4">
      <div className="rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-4 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-sm font-bold text-zinc-900 dark:text-zinc-100">
              系统审计日志
            </h2>
            <p className="text-xs text-zinc-500 dark:text-zinc-400">
              查询控制平面关键操作（支持前缀通配如 session.*，详情已自动脱敏）
            </p>
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              aria-label="导出审计日志 CSV"
              disabled={entries.length === 0}
              onClick={() => {
                const csv = "\uFEFF" + formatAuditLogsCSV(entries);
                const blob = new Blob([csv], { type: "text/csv;charset=utf-8" });
                downloadBlob(blob, buildAuditExportFilename());
              }}
              className="inline-flex items-center gap-1.5 rounded-xl border border-zinc-200 dark:border-zinc-700 px-3 py-1.5 text-xs font-medium text-zinc-700 dark:text-zinc-200 hover:bg-zinc-100 dark:hover:bg-zinc-800 disabled:opacity-45"
            >
              <UiIcon name="download" size={13} />
              <span>导出 CSV</span>
            </button>
            <button
              type="button"
              aria-label="刷新审计日志"
              disabled={auditQuery.isFetching}
              onClick={() => void auditQuery.refetch()}
              className="inline-flex items-center gap-1.5 rounded-xl border border-zinc-200 dark:border-zinc-700 px-3 py-1.5 text-xs font-medium text-zinc-700 dark:text-zinc-200 hover:bg-zinc-100 dark:hover:bg-zinc-800 disabled:opacity-50"
            >
              <UiIcon
                name={auditQuery.isFetching ? "loader" : "refresh"}
                size={13}
                className={auditQuery.isFetching ? "animate-spin" : undefined}
              />
              <span>刷新</span>
            </button>
          </div>
        </div>

        <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
          <input
            type="text"
            aria-label="搜索审计日志"
            value={queryInput}
            onChange={(e) => resetAndSet(setQueryInput)(e.target.value)}
            placeholder="搜索操作人、对象 ID 或详情关键词"
            className="rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-2 text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
          />
          <select
            aria-label="对象类型过滤"
            value={targetTypeFilter}
            onChange={(e) => resetAndSet(setTargetTypeFilter)(e.target.value)}
            className="rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-2 text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
          >
            {(() => {
              const seen = new Set(TARGET_TYPE_OPTIONS.map((opt) => opt.value));
              const merged = [...TARGET_TYPE_OPTIONS];
              for (const t of auditQuery.data?.facets?.target_types ?? []) {
                if (t && !seen.has(t)) {
                  seen.add(t);
                  merged.push({ value: t, label: t });
                }
              }
              return merged.map((opt) => (
                <option key={opt.value || "all"} value={opt.value}>
                  {opt.label}
                </option>
              ));
            })()}
          </select>
          <input
            type="text"
            aria-label="操作过滤"
            list="audit-action-facets"
            value={actionFilter}
            onChange={(e) => resetAndSet(setActionFilter)(e.target.value)}
            placeholder="如 session.* 或 session.rename"
            className="rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-2 font-mono text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
          />
          <datalist id="audit-action-facets">
            {(auditQuery.data?.facets?.actions ?? []).map((act) => (
              <option key={act} value={act} />
            ))}
          </datalist>
        </div>
      </div>

      {auditQuery.isError && (
        <div
          role="alert"
          className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 px-3.5 py-2.5 text-xs text-rose-700 dark:text-rose-300"
        >
          <span>
            加载审计日志失败：
            {auditQuery.error instanceof Error
              ? auditQuery.error.message
              : "未知错误"}
          </span>
          <button
            type="button"
            onClick={() => void auditQuery.refetch()}
            className="rounded-lg border border-rose-300 dark:border-rose-800 px-2.5 py-1 text-[11px] font-medium hover:bg-rose-100 dark:hover:bg-rose-900/40"
          >
            重试
          </button>
        </div>
      )}

      {auditQuery.isLoading ? (
        <div className="flex items-center justify-center gap-2 rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 py-12 text-xs text-zinc-500">
          <UiIcon name="loader" size={14} className="animate-spin text-indigo-500" />
          <span>正在加载审计日志...</span>
        </div>
      ) : entries.length === 0 ? (
        <div className="rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 py-8">
          <EmptyState
            icon="lock"
            title="暂无匹配的审计记录"
            description="尝试调整过滤条件，或等待新的控制平面操作产生记录。"
          />
        </div>
      ) : (
        <div className="overflow-hidden rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900">
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-zinc-200 dark:border-zinc-800 bg-zinc-50/80 dark:bg-zinc-950/60 text-[11px] font-semibold text-zinc-500 dark:text-zinc-400">
                <tr>
                  <th className="px-4 py-2.5 whitespace-nowrap">时间</th>
                  <th className="px-4 py-2.5 whitespace-nowrap">操作</th>
                  <th className="px-4 py-2.5 whitespace-nowrap">操作人 / IP</th>
                  <th className="px-4 py-2.5 whitespace-nowrap">目标对象</th>
                  <th className="px-4 py-2.5 text-right whitespace-nowrap">详情</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-zinc-100 dark:divide-zinc-800/80">
                {entries.map((entry) => {
                  const expanded = expandedId === entry.id;
                  return (
                    <React.Fragment key={entry.id}>
                      <tr className="hover:bg-zinc-50/70 dark:hover:bg-zinc-800/40">
                        <td
                          className="px-4 py-2.5 whitespace-nowrap text-zinc-500 dark:text-zinc-400"
                          title={entry.created_at}
                        >
                          {formatRelativeTime(entry.created_at)}
                        </td>
                        <td className="px-4 py-2.5 whitespace-nowrap">
                          <span className="rounded-md border border-indigo-200/80 dark:border-indigo-800/60 bg-indigo-50/70 dark:bg-indigo-950/40 px-2 py-0.5 font-mono text-[11px] text-indigo-700 dark:text-indigo-300">
                            {entry.action}
                          </span>
                        </td>
                        <td className="px-4 py-2.5 whitespace-nowrap text-zinc-700 dark:text-zinc-200">
                          <span className="font-medium">
                            {entry.actor_name || "system"}
                          </span>
                          {entry.remote_addr && (
                            <span className="ml-1.5 font-mono text-[10.5px] text-zinc-400">
                              {entry.remote_addr}
                            </span>
                          )}
                        </td>
                        <td className="px-4 py-2.5 font-mono text-[11px] text-zinc-600 dark:text-zinc-300">
                          <span>{entry.target_type || "-"}</span>
                          {entry.target_id && (
                            <span className="text-zinc-400"> / {entry.target_id}</span>
                          )}
                        </td>
                        <td className="px-4 py-2.5 text-right whitespace-nowrap">
                          <button
                            type="button"
                            aria-label="查看审计详情"
                            aria-expanded={expanded}
                            onClick={() =>
                              setExpandedId(expanded ? null : entry.id)
                            }
                            className="inline-flex items-center gap-1 rounded-lg border border-zinc-200 dark:border-zinc-700 px-2 py-1 text-[11px] font-medium text-zinc-600 dark:text-zinc-300 hover:bg-zinc-100 dark:hover:bg-zinc-800"
                          >
                            <UiIcon
                              name={expanded ? "chevron-up" : "chevron-down"}
                              size={12}
                            />
                            <span>{expanded ? "收起" : "详情"}</span>
                          </button>
                        </td>
                      </tr>
                      {expanded && (
                        <tr className="bg-zinc-50/70 dark:bg-zinc-950/50">
                          <td colSpan={5} className="px-4 py-3">
                            <pre className="max-h-64 overflow-auto rounded-xl bg-zinc-900 p-3 font-mono text-[11px] leading-relaxed text-zinc-100">
                              {JSON.stringify(entry.detail ?? {}, null, 2)}
                            </pre>
                          </td>
                        </tr>
                      )}
                    </React.Fragment>
                  );
                })}
              </tbody>
            </table>
          </div>

          <div className="flex items-center justify-between border-t border-zinc-200 dark:border-zinc-800 px-4 py-2.5 text-xs text-zinc-500 dark:text-zinc-400">
            <span>共 {total} 条</span>
            <div className="flex items-center gap-2">
              <button
                type="button"
                disabled={offset === 0 || auditQuery.isFetching}
                onClick={() => {
                  setExpandedId(null);
                  setOffset((prev) => Math.max(0, prev - PAGE_SIZE));
                }}
                className="rounded-lg border border-zinc-200 dark:border-zinc-700 px-2.5 py-1 font-medium text-zinc-700 dark:text-zinc-200 hover:bg-zinc-100 dark:hover:bg-zinc-800 disabled:opacity-45"
              >
                上一页
              </button>
              <button
                type="button"
                disabled={!hasMore || auditQuery.isFetching}
                onClick={() => {
                  setExpandedId(null);
                  setOffset((prev) => prev + PAGE_SIZE);
                }}
                className="rounded-lg border border-zinc-200 dark:border-zinc-700 px-2.5 py-1 font-medium text-zinc-700 dark:text-zinc-200 hover:bg-zinc-100 dark:hover:bg-zinc-800 disabled:opacity-45"
              >
                下一页
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
