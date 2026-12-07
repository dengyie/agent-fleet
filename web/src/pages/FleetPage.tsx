import React, { useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import type { EnrollTokenResponse, NodeRecord, UserInfo } from "../api/types";
import { EmptyState } from "../components/ui/EmptyState";
import ServiceStatusList, { type DevService } from "../components/ui/ServiceStatusList";
import { StatusIndicator } from "../components/ui/StatusIndicator";
import { UiIcon } from "../components/ui/UiIcon";
import {
  calcPercent,
  formatBytes,
  formatEngine,
  formatRelativeTime,
  formatUptime,
} from "../utils/format";

export interface FleetPageProps {
  user: UserInfo;
}

const ResourceBar: React.FC<{
  label: string;
  valueText: string;
  percent: number;
  tone?: "indigo" | "emerald" | "amber";
}> = ({ label, valueText, percent, tone = "indigo" }) => {
  const barColor =
    percent >= 90
      ? "bg-rose-500"
      : tone === "emerald"
        ? "bg-emerald-500"
        : tone === "amber"
          ? "bg-amber-500"
          : "bg-indigo-500";

  return (
    <div className="space-y-1">
      <div className="flex items-center justify-between text-[11px]">
        <span className="text-zinc-500 dark:text-zinc-400">{label}</span>
        <span className="font-mono text-zinc-700 dark:text-zinc-300">{valueText}</span>
      </div>
      <div className="h-1.5 w-full overflow-hidden rounded-full bg-zinc-100 dark:bg-zinc-800">
        <div
          className={`h-full rounded-full transition-all duration-300 ${barColor}`}
          style={{ width: `${percent}%` }}
        />
      </div>
    </div>
  );
};

export const FleetPage: React.FC<FleetPageProps> = ({ user }) => {
  const queryClient = useQueryClient();
  const isAdmin = user.role === "admin";

  const [enrollOpen, setEnrollOpen] = useState(false);
  const [nodeLabel, setNodeLabel] = useState("");
  const [enrollResult, setEnrollResult] = useState<EnrollTokenResponse | null>(null);
  const [copied, setCopied] = useState(false);
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const nodesQuery = useQuery({
    queryKey: ["nodes"],
    queryFn: api.listNodes,
  });

  const enrollMutation = useMutation({
    mutationFn: (label?: string) => api.createEnrollToken(label),
    onSuccess: (data) => {
      setActionError(null);
      setEnrollResult(data);
    },
    onError: (err) => {
      setActionError(err instanceof Error ? err.message : "生成接入令牌失败");
    },
  });

  const deleteMutation = useMutation({
    mutationFn: (id: string) => api.deleteNode(id),
    onSuccess: () => {
      setConfirmDeleteId(null);
      setActionError(null);
      void queryClient.invalidateQueries({ queryKey: ["nodes"] });
    },
    onError: (err) => {
      setActionError(err instanceof Error ? err.message : "删除节点失败");
    },
  });

  const nodes = nodesQuery.data?.nodes ?? [];
  const onlineCount = nodes.filter((n) => n.status === "online").length;

  const services = useMemo<DevService[]>(() => {
    return nodes.map((node) => {
      const osArch = node.telemetry
        ? `${node.telemetry.os}/${node.telemetry.arch}`
        : "unknown";
      return {
        name: node.name,
        command: node.telemetry?.agent_version
          ? `agf-node ${node.telemetry.agent_version}`
          : osArch,
        status: node.status === "online" ? "running" : "stopped",
        url: node.telemetry?.hostname || node.id.slice(0, 8),
      };
    });
  }, [nodes]);

  const origin = typeof window !== "undefined" ? window.location.origin : "http://127.0.0.1:8790";
  const enrollCommand = enrollResult
    ? enrollResult.command?.trim() ||
      `agf node init --hub ${origin} --token ${enrollResult.token} --name ${
        nodeLabel.trim() || "my-node"
      }`
    : "";

  const handleCopyCommand = async () => {
    if (!enrollCommand) return;
    await navigator.clipboard.writeText(enrollCommand);
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  };

  const openEnrollModal = () => {
    setEnrollResult(null);
    setNodeLabel("");
    setActionError(null);
    setCopied(false);
    setEnrollOpen(true);
  };

  return (
    <div className="h-full overflow-y-auto p-4 sm:p-6">
      <div className="mx-auto max-w-6xl space-y-6">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h1 className="text-lg font-bold text-zinc-900 dark:text-zinc-100">
              节点与服务
            </h1>
            <p className="text-xs text-zinc-500 dark:text-zinc-400">
              实时监控接入节点的算力资源、可用 Agent 引擎与白名单项目目录（在线 {onlineCount} / 总计{" "}
              {nodes.length}）
            </p>
          </div>

          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => void nodesQuery.refetch()}
              className="inline-flex items-center gap-1.5 rounded-xl border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-2 text-xs font-medium text-zinc-700 dark:text-zinc-300 hover:bg-zinc-50 dark:hover:bg-zinc-800 transition-colors"
            >
              <UiIcon name="refresh" size={14} />
              <span>刷新</span>
            </button>

            {isAdmin && (
              <button
                type="button"
                onClick={openEnrollModal}
                className="inline-flex items-center gap-1.5 rounded-xl bg-indigo-600 hover:bg-indigo-500 px-3.5 py-2 text-xs font-semibold text-white shadow-sm transition-colors"
              >
                <UiIcon name="plus" size={14} />
                <span>添加节点</span>
              </button>
            )}
          </div>
        </div>

        {actionError && (
          <div className="flex items-center gap-2 rounded-xl border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 px-4 py-2.5 text-xs text-rose-700 dark:text-rose-300">
            <UiIcon name="alert-triangle" size={15} className="shrink-0" />
            <span>{actionError}</span>
          </div>
        )}

        {nodesQuery.isLoading ? (
          <div className="flex items-center justify-center gap-2 py-16 text-sm text-zinc-500">
            <UiIcon name="loader" size={18} className="animate-spin" />
            <span>正在加载节点列表...</span>
          </div>
        ) : nodes.length === 0 ? (
          <div className="rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-6">
            <EmptyState
              icon="monitor"
              title="暂无接入节点"
              description="通过 agf node init 将开发机或服务器接入控制平面后，即可在工作台发起远程 Agent 会话。"
              actionLabel={isAdmin ? "添加节点" : undefined}
              onAction={isAdmin ? openEnrollModal : undefined}
            />
          </div>
        ) : (
          <>
            <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
              {nodes.map((node: NodeRecord) => {
                const tel = node.telemetry;
                const memPct = calcPercent(tel?.mem_used_bytes, tel?.mem_total_bytes);
                const diskPct = calcPercent(tel?.disk_used_bytes, tel?.disk_total_bytes);
                const engines = Object.entries(tel?.engines ?? {});
                const projects = tel?.projects ?? [];

                return (
                  <div
                    key={node.id}
                    className="flex flex-col justify-between rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-5 shadow-sm"
                  >
                    <div className="space-y-4">
                      <div className="flex items-start justify-between gap-3">
                        <div className="flex items-start gap-3 min-w-0">
                          <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-zinc-100 dark:bg-zinc-800 text-zinc-700 dark:text-zinc-300">
                            <UiIcon name="cpu" size={20} />
                          </div>
                          <div className="min-w-0">
                            <div className="flex items-center gap-2 flex-wrap">
                              <h2 className="text-sm font-bold text-zinc-900 dark:text-zinc-100 truncate">
                                {node.name}
                              </h2>
                              <StatusIndicator
                                status={node.status === "online" ? "online" : "offline"}
                                label={node.status === "online" ? "在线" : "离线"}
                              />
                            </div>
                            <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-zinc-500 dark:text-zinc-400">
                              <span>
                                {tel?.os || "unknown"} / {tel?.arch || "unknown"}
                              </span>
                              {tel?.hostname && (
                                <span className="font-mono">{tel.hostname}</span>
                              )}
                              <span>活跃于 {formatRelativeTime(node.last_seen_at)}</span>
                              {tel?.uptime_seconds ? (
                                <span>运行 {formatUptime(tel.uptime_seconds)}</span>
                              ) : null}
                            </div>
                          </div>
                        </div>

                        <div className="shrink-0">
                          {confirmDeleteId === node.id ? (
                            <div className="flex items-center gap-1.5">
                              <button
                                type="button"
                                disabled={deleteMutation.isPending}
                                onClick={() => deleteMutation.mutate(node.id)}
                                className="rounded-lg bg-rose-600 hover:bg-rose-500 px-2.5 py-1 text-[11px] font-semibold text-white"
                              >
                                确认删除
                              </button>
                              <button
                                type="button"
                                onClick={() => setConfirmDeleteId(null)}
                                className="rounded-lg bg-zinc-100 dark:bg-zinc-800 px-2 py-1 text-[11px] text-zinc-600 dark:text-zinc-300"
                              >
                                取消
                              </button>
                            </div>
                          ) : (
                            <button
                              type="button"
                              onClick={() => setConfirmDeleteId(node.id)}
                              title="移除节点"
                              className="rounded-lg p-1.5 text-zinc-400 hover:bg-rose-50 hover:text-rose-600 dark:hover:bg-rose-950/40 dark:hover:text-rose-400 transition-colors"
                            >
                              <UiIcon name="trash" size={15} />
                            </button>
                          )}
                        </div>
                      </div>

                      {/* CPU / RAM / Disk telemetry */}
                      <div className="space-y-2.5 rounded-xl bg-zinc-50/80 dark:bg-zinc-950/40 border border-zinc-100 dark:border-zinc-800/80 p-3.5">
                        <ResourceBar
                          label="CPU 核心"
                          valueText={`${tel?.cpu_cores ?? 0} Cores`}
                          percent={tel?.cpu_cores ? 100 : 0}
                          tone="emerald"
                        />
                        <ResourceBar
                          label="内存 (RAM)"
                          valueText={`${formatBytes(tel?.mem_used_bytes)} / ${formatBytes(
                            tel?.mem_total_bytes
                          )} (${memPct}%)`}
                          percent={memPct}
                          tone="indigo"
                        />
                        <ResourceBar
                          label="磁盘 (Disk)"
                          valueText={`${formatBytes(tel?.disk_used_bytes)} / ${formatBytes(
                            tel?.disk_total_bytes
                          )} (${diskPct}%)`}
                          percent={diskPct}
                          tone="amber"
                        />
                      </div>

                      {/* Detected Engines */}
                      <div>
                        <div className="mb-1.5 text-[11px] font-semibold text-zinc-500 dark:text-zinc-400">
                          已检测引擎
                        </div>
                        {engines.length === 0 ? (
                          <span className="text-xs text-zinc-400">暂无引擎遥测数据</span>
                        ) : (
                          <div className="flex flex-wrap gap-1.5">
                            {engines.map(([engine, available]) => (
                              <span
                                key={engine}
                                className={`inline-flex items-center gap-1 rounded-full border px-2.5 py-0.5 text-[11px] font-medium ${
                                  available
                                    ? "border-emerald-200 dark:border-emerald-800/60 bg-emerald-50 dark:bg-emerald-950/40 text-emerald-700 dark:text-emerald-300"
                                    : "border-zinc-200 dark:border-zinc-800 bg-zinc-100 dark:bg-zinc-800/60 text-zinc-400 dark:text-zinc-500"
                                }`}
                              >
                                <UiIcon
                                  name={available ? "check-circle" : "minus"}
                                  size={11}
                                />
                                <span>{formatEngine(engine)}</span>
                              </span>
                            ))}
                          </div>
                        )}
                      </div>

                      {/* Allowed Projects */}
                      <div>
                        <div className="mb-1.5 text-[11px] font-semibold text-zinc-500 dark:text-zinc-400">
                          授权项目目录 ({projects.length})
                        </div>
                        {projects.length === 0 ? (
                          <span className="text-xs text-zinc-400">未配置项目路径</span>
                        ) : (
                          <div className="flex flex-wrap gap-1.5">
                            {projects.map((proj) => (
                              <span
                                key={proj}
                                className="rounded-lg border border-zinc-200 dark:border-zinc-800 bg-zinc-50 dark:bg-zinc-800/70 px-2 py-0.5 font-mono text-[11px] text-zinc-700 dark:text-zinc-300"
                              >
                                {proj}
                              </span>
                            ))}
                          </div>
                        )}
                      </div>
                    </div>

                    <div className="mt-4 flex items-center justify-between border-t border-zinc-100 dark:border-zinc-800 pt-3 text-[11px] text-zinc-400 font-mono">
                      <span>ID: {node.id}</span>
                      <span>Agent {tel?.agent_version || "-"}</span>
                    </div>
                  </div>
                );
              })}
            </div>

            <ServiceStatusList
              services={services}
              checks={[
                {
                  label: "hub-control-plane",
                  passed: true,
                  detail: `已注册 ${nodes.length} 个计算节点`,
                },
                {
                  label: "online-nodes",
                  passed: onlineCount > 0,
                  detail: `${onlineCount} 个节点实时心跳正常`,
                },
              ]}
              durationLabel="通过 SSE 事件流实时同步节点心跳"
            />
          </>
        )}
      </div>

      {/* Add Node / Enroll Token Modal */}
      {enrollOpen && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/45 backdrop-blur-xs p-4"
          onClick={() => setEnrollOpen(false)}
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
                onClick={() => setEnrollOpen(false)}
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
                  onClick={() => enrollMutation.mutate(nodeLabel.trim() || undefined)}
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
      )}
    </div>
  );
};

export default FleetPage;
