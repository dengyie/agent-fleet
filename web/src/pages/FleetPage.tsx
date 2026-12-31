import React, { useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import type {
  AGYSlotSummary,
  EnrollTokenResponse,
  NodeRecord,
  UserInfo,
} from "../api/types";
import { ConfirmDialog } from "../components/ui/ConfirmDialog";
import { EmptyState } from "../components/ui/EmptyState";
import ServiceStatusList, { type DevService } from "../components/ui/ServiceStatusList";
import { StatusIndicator } from "../components/ui/StatusIndicator";
import { Tag } from "../components/ui/Tag";
import { UiIcon } from "../components/ui/UiIcon";
import {
  AGY_SLOT_NUMBERS,
  formatResetCountdown,
  getSlotQuotaSummary,
  getSlotStatus,
  isHealthyAGYSlot,
  quotaTextColorClass,
} from "../components/agy/agyUtils";
import { NodeCapabilityMatrix } from "../components/fleet/NodeCapabilityMatrix";
import { NodeProjectsModal } from "../components/fleet/NodeProjectsModal";
import { NodeEngineQuotaBoard } from "../components/usage/NodeEngineQuotaBoard";
import { copyToClipboard } from "../utils/clipboard";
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

const MANGOHUB_URL = "https://vps.mangoqwq.com";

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
  const [searchParams] = useSearchParams();
  const highlightedNodeId = searchParams.get("node");
  const isAdmin = user.role === "admin";

  // --- Nodes state ---
  const [enrollOpen, setEnrollOpen] = useState(false);
  const [nodeLabel, setNodeLabel] = useState("");
  const [enrollResult, setEnrollResult] = useState<EnrollTokenResponse | null>(null);
  const [copied, setCopied] = useState(false);
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [confirmUpgradeNode, setConfirmUpgradeNode] = useState<NodeRecord | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [actionNotice, setActionNotice] = useState<string | null>(null);
  const [refreshingAgyNodeId, setRefreshingAgyNodeId] = useState<string | null>(null);
  const [projectsModalNode, setProjectsModalNode] = useState<NodeRecord | null>(null);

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

  const upgradeMutation = useMutation({
    mutationFn: (nodeId: string) => api.upgradeNode(nodeId),
    onSuccess: (res, nodeId) => {
      setActionError(null);
      setActionNotice(
        `已向节点 ${nodeId.slice(0, 8)} 派发 agf 升级指令 (${res.target}, command_id=${res.command_id.slice(0, 8)})`
      );
    },
    onError: (err) => {
      setActionError(err instanceof Error ? err.message : "派发远程升级失败");
    },
    onSettled: () => {
      setConfirmUpgradeNode(null);
    },
  });

  const refreshAGYQuotaMutation = useMutation({
    mutationFn: (nodeId: string) => {
      setRefreshingAgyNodeId(nodeId);
      return api.refreshNodeAGYQuota(nodeId);
    },
    onSuccess: (_res, nodeId) => {
      setActionError(null);
      const name = nodeNameById.get(nodeId) || nodeId.slice(0, 8);
      setActionNotice(`已向节点 ${name} 派发 AGY 额度刷新指令`);
      void queryClient.invalidateQueries({ queryKey: ["nodes"] });
    },
    onError: (err) => {
      setActionError(err instanceof Error ? err.message : "刷新 AGY 额度失败");
    },
    onSettled: () => {
      setRefreshingAgyNodeId(null);
    },
  });

  const nodes = useMemo(() => nodesQuery.data?.nodes ?? [], [nodesQuery.data?.nodes]);
  const onlineCount = nodes.filter((n) => n.status === "online").length;

  useEffect(() => {
    if (!highlightedNodeId || nodes.length === 0) return;
    const match = Array.from(document.querySelectorAll("[data-node-id]")).find(
      (el) => el.getAttribute("data-node-id") === highlightedNodeId
    );
    if (match instanceof HTMLElement) {
      match.scrollIntoView({ behavior: "smooth", block: "center" });
    }
  }, [highlightedNodeId, nodes]);

  const nodeNameById = useMemo(() => {
    const map = new Map<string, string>();
    for (const n of nodes) map.set(n.id, n.name);
    return map;
  }, [nodes]);

  const agySlotStats = useMemo(() => {
    let healthy = 0;
    let total = 0;
    for (const node of nodes) {
      for (const slot of node.telemetry?.agy_slots ?? []) {
        if (slot.slot < 1) continue;
        total += 1;
        if (isHealthyAGYSlot(slot)) healthy += 1;
      }
    }
    return { healthy, total };
  }, [nodes]);

  const totalProjectRoots = useMemo(() => {
    let count = 0;
    for (const node of nodes) {
      const roots = node.telemetry?.project_roots ?? [];
      count += roots.length > 0 ? roots.length : (node.telemetry?.projects ?? []).length;
    }
    return count;
  }, [nodes]);

  const nodeDevServices = useMemo<DevService[]>(() => {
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

  const origin =
    typeof window !== "undefined" ? window.location.origin : "http://127.0.0.1:8790";
  const enrollCommand = enrollResult
    ? enrollResult.command?.trim() ||
      `agf node init --hub ${origin} --token ${enrollResult.token} --name ${
        nodeLabel.trim() || "my-node"
      }`
    : "";

  const handleCopyCommand = async () => {
    if (!enrollCommand) return;
    const ok = await copyToClipboard(enrollCommand);
    if (!ok) return;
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

  useEffect(() => {
    if (!enrollOpen) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      e.preventDefault();
      setEnrollOpen(false);
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [enrollOpen]);

  return (
    <div className="h-full overflow-y-auto p-4 sm:p-6">
      <div className="mx-auto max-w-6xl space-y-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h1 className="text-lg font-bold text-zinc-900 dark:text-zinc-100">
              计算节点
            </h1>
            <p className="text-xs text-zinc-500 dark:text-zinc-400">
              实时监控计算节点算力、AGY 账号槽位、gh CLI 与托管项目目录状态（在线{" "}
              {onlineCount} / {nodes.length}）
            </p>
          </div>

          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => {
                void nodesQuery.refetch();
              }}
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

        <section aria-label="系统运行概览" className="grid grid-cols-1 gap-3 sm:grid-cols-3">
          <div className="rounded-2xl border border-[var(--fleet-border)] bg-[var(--fleet-panel)] px-4 py-3 shadow-sm">
            <div className="flex items-center gap-2 text-[11px] text-[var(--fleet-muted)]">
              <UiIcon name="cpu" size={14} />计算节点
            </div>
            <p className="mt-2 text-xl font-semibold tracking-tight text-[var(--fleet-text)]">
              {nodesQuery.isLoading || nodesQuery.isError ? "—" : `${onlineCount} / ${nodes.length}`}
            </p>
            <p className="mt-0.5 text-[10px] text-[var(--fleet-muted)]">{nodesQuery.isError ? "节点状态暂不可用" : "在线 / 已接入"}</p>
          </div>
          <div className="rounded-2xl border border-[var(--fleet-border)] bg-[var(--fleet-panel)] px-4 py-3 shadow-sm">
            <div className="flex items-center gap-2 text-[11px] text-[var(--fleet-muted)]">
              <UiIcon name="check-circle" size={14} />AGY 账号槽位
            </div>
            <p className="mt-2 text-xl font-semibold tracking-tight text-[var(--fleet-text)]">
              {nodesQuery.isLoading || nodesQuery.isError ? "—" : `${agySlotStats.healthy} / ${agySlotStats.total}`}
            </p>
            <p className="mt-0.5 text-[10px] text-[var(--fleet-muted)]">{nodesQuery.isError ? "槽位状态暂不可用" : "可用 / 已登记"}</p>
          </div>
          <div className="rounded-2xl border border-[var(--fleet-border)] bg-[var(--fleet-panel)] px-4 py-3 shadow-sm">
            <div className="flex items-center gap-2 text-[11px] text-[var(--fleet-muted)]">
              <UiIcon name="folder" size={14} />托管项目目录
            </div>
            <p className="mt-2 text-xl font-semibold tracking-tight text-[var(--fleet-text)]">
              {nodesQuery.isLoading || nodesQuery.isError ? "—" : totalProjectRoots}
            </p>
            <p className="mt-0.5 text-[10px] text-[var(--fleet-muted)]">{nodesQuery.isError ? "项目目录暂不可用" : "跨节点白名单总数"}</p>
          </div>
        </section>

        <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-zinc-50/80 dark:bg-zinc-900/70 px-4 py-3 text-xs">
          <div className="flex items-start gap-2.5 text-zinc-600 dark:text-zinc-300">
            <UiIcon name="globe" size={15} className="mt-0.5 shrink-0 text-indigo-500" />
            <span>
              4 维服务探测与 Komari 主机监控已收敛至 <strong className="text-zinc-900 dark:text-zinc-100">MangoHub</strong>；此处仅聚焦计算节点算力、AGY 槽位与执行能力矩阵。
            </span>
          </div>
          <a
            href={MANGOHUB_URL}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex shrink-0 items-center gap-1 rounded-lg border border-indigo-200 dark:border-indigo-800/60 bg-white dark:bg-zinc-950 px-2.5 py-1 text-[11px] font-medium text-indigo-600 dark:text-indigo-400 hover:bg-indigo-50 dark:hover:bg-indigo-950/50 transition-colors"
          >
            <span>打开 MangoHub</span>
            <UiIcon name="external-link" size={11} />
          </a>
        </div>

        {actionError && (
          <div className="flex items-center justify-between gap-2 rounded-xl border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 px-4 py-2.5 text-xs text-rose-700 dark:text-rose-300">
            <div className="flex items-center gap-2">
              <UiIcon name="alert-triangle" size={15} className="shrink-0" />
              <span>{actionError}</span>
            </div>
            <button
              type="button"
              onClick={() => setActionError(null)}
              className="text-rose-500 hover:text-rose-700"
            >
              <UiIcon name="x" size={13} />
            </button>
          </div>
        )}

        {actionNotice && (
          <div className="flex items-center justify-between gap-2 rounded-xl border border-emerald-200 dark:border-emerald-800/60 bg-emerald-50 dark:bg-emerald-950/30 px-4 py-2.5 text-xs text-emerald-700 dark:text-emerald-300">
            <div className="flex items-center gap-2">
              <UiIcon name="check-circle" size={15} className="shrink-0" />
              <span>{actionNotice}</span>
            </div>
            <button
              type="button"
              onClick={() => setActionNotice(null)}
              className="text-emerald-500 hover:text-emerald-700"
            >
              <UiIcon name="x" size={13} />
            </button>
          </div>
        )}

        {/* Compute Nodes */}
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
                    const memPct = calcPercent(
                      tel?.mem_used_bytes,
                      tel?.mem_total_bytes
                    );
                    const diskPct = calcPercent(
                      tel?.disk_used_bytes,
                      tel?.disk_total_bytes
                    );
                    const engines = Object.entries(tel?.engines ?? {});
                    const projectRoots = tel?.project_roots ?? [];
                    const projects =
                      projectRoots.length > 0
                        ? projectRoots.map((r) => r.name)
                        : (tel?.projects ?? []);
                    const rootPathByName = new Map<string, string>();
                    for (const r of projectRoots) {
                      rootPathByName.set(r.name, r.path);
                    }
                    const slotMap = new Map<number, AGYSlotSummary>();
                    for (const slot of tel?.agy_slots ?? []) {
                      slotMap.set(slot.slot, slot);
                    }
                    const gh = tel?.gh_status;

                    return (
                      <div
                        key={node.id}
                        data-node-id={node.id}
                        className={`flex flex-col justify-between rounded-2xl border bg-white dark:bg-zinc-900 p-5 shadow-sm transition-shadow ${
                          highlightedNodeId === node.id
                            ? "border-indigo-500 ring-2 ring-indigo-500/60"
                            : "border-zinc-200 dark:border-zinc-800"
                        }`}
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
                                    status={
                                      node.status === "online" ? "online" : "offline"
                                    }
                                    label={node.status === "online" ? "在线" : "离线"}
                                  />
                                  {/* gh CLI Auth Status Badge */}
                                  {gh ? (
                                    gh.installed && gh.logged_in ? (
                                      <Tag
                                        size="sm"
                                        tone="emerald"
                                        icon="git-branch"
                                        label={`gh: ${gh.username || "已登录"}`}
                                      />
                                    ) : gh.installed ? (
                                      <Tag
                                        size="sm"
                                        tone="amber"
                                        icon="git-branch"
                                        label="gh: 未登录"
                                      />
                                    ) : (
                                      <Tag
                                        size="sm"
                                        tone="neutral"
                                        icon="git-branch"
                                        label="gh: 未安装"
                                      />
                                    )
                                  ) : (
                                    <Tag
                                      size="sm"
                                      tone="neutral"
                                      icon="git-branch"
                                      label="gh: 未上报"
                                    />
                                  )}
                                </div>
                                <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-zinc-500 dark:text-zinc-400">
                                  <span>
                                    {tel?.os || "unknown"} / {tel?.arch || "unknown"}
                                  </span>
                                  {tel?.hostname && (
                                    <span className="font-mono">{tel.hostname}</span>
                                  )}
                                  <span>
                                    活跃于 {formatRelativeTime(node.last_seen_at)}
                                  </span>
                                  {tel?.uptime_seconds ? (
                                    <span>运行 {formatUptime(tel.uptime_seconds)}</span>
                                  ) : null}
                                </div>
                              </div>
                            </div>

                            <div className="flex items-center gap-1.5 shrink-0">
                              {isAdmin && (
                                <button
                                  type="button"
                                  disabled={
                                    node.status !== "online" ||
                                    upgradeMutation.isPending
                                  }
                                  onClick={() => setConfirmUpgradeNode(node)}
                                  title={
                                    node.status === "online"
                                      ? "通过签名 Release Manifest 远程升级 agf"
                                      : "节点离线时无法远程升级"
                                  }
                                  className="inline-flex items-center gap-1 rounded-lg border border-indigo-200 dark:border-indigo-800/60 bg-indigo-50/70 dark:bg-indigo-950/40 px-2.5 py-1 text-[11px] font-medium text-indigo-700 dark:text-indigo-300 hover:bg-indigo-100 dark:hover:bg-indigo-900/50 disabled:opacity-45"
                                >
                                  <UiIcon name="upload" size={11} />
                                  <span>升级 agf</span>
                                </button>
                              )}

                              {isAdmin &&
                                (confirmDeleteId === node.id ? (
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
                                ))}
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

                          {/* Native AGY 1-10 Slot Status Chips & Compact Quota Summary */}
                          <div>
                            <div className="mb-1.5 flex flex-wrap items-center justify-between gap-2 text-[11px] font-semibold text-zinc-500 dark:text-zinc-400">
                              <div className="flex items-center gap-2">
                                <span>AGY 原生账号槽位 (1–10)</span>
                                <span className="font-mono text-[10.5px] font-normal">
                                  可用{" "}
                                  {(tel?.agy_slots ?? []).filter(
                                    (s) => s.slot >= 1 && isHealthyAGYSlot(s)
                                  ).length}{" "}
                                  / 10
                                </span>
                              </div>
                              {(tel?.agy_slots ?? []).length > 0 && (
                                <button
                                  type="button"
                                  disabled={
                                    node.status !== "online" ||
                                    refreshAGYQuotaMutation.isPending
                                  }
                                  onClick={() => refreshAGYQuotaMutation.mutate(node.id)}
                                  title={
                                    node.status === "online"
                                      ? "刷新该节点 AGY 1–10 账号实时额度"
                                      : "节点离线时无法刷新 AGY 额度"
                                  }
                                  className="inline-flex items-center gap-1 rounded-lg border border-indigo-200 dark:border-indigo-800/60 bg-indigo-50/70 dark:bg-indigo-950/40 px-2 py-0.5 text-[10.5px] font-medium text-indigo-700 dark:text-indigo-300 hover:bg-indigo-100 dark:hover:bg-indigo-900/50 disabled:opacity-45 transition-colors"
                                >
                                  <UiIcon
                                    name="refresh"
                                    size={10}
                                    className={
                                      refreshingAgyNodeId === node.id
                                        ? "animate-spin"
                                        : ""
                                    }
                                  />
                                  <span>
                                    {refreshingAgyNodeId === node.id
                                      ? "刷新中..."
                                      : "刷新 AGY 额度"}
                                  </span>
                                </button>
                              )}
                            </div>

                            <div className="grid grid-cols-5 sm:grid-cols-10 gap-1.5">
                              {AGY_SLOT_NUMBERS.map((slotNum) => {
                                const info = slotMap.get(slotNum);
                                const slotStatus = getSlotStatus(info);
                                const quotaSummary = getSlotQuotaSummary(info);
                                const gReset = formatResetCountdown(
                                  info?.quota?.gemini_5h?.reset_time
                                );
                                const cReset = formatResetCountdown(
                                  info?.quota?.claude_5h?.reset_time
                                );
                                const tooltipParts = [
                                  `Slot #${slotNum}: ${slotStatus.label}`,
                                  info?.account_hint ? info.account_hint : null,
                                  info?.rotation_group
                                    ? `分组: ${info.rotation_group}`
                                    : null,
                                  info?.quota?.tier_name
                                    ? `Tier: ${info.quota.tier_name}`
                                    : null,
                                  quotaSummary.gemini5h !== null
                                    ? `Gemini 5h: ${quotaSummary.gemini5h}%${gReset ? ` (${gReset})` : ""}`
                                    : null,
                                  quotaSummary.claude5h !== null
                                    ? `Claude 5h: ${quotaSummary.claude5h}%${cReset ? ` (${cReset})` : ""}`
                                    : null,
                                ].filter(Boolean);

                                return (
                                  <span
                                    key={slotNum}
                                    title={tooltipParts.join(" · ")}
                                      className={`inline-flex items-center justify-center gap-0.5 rounded-lg border px-1.5 py-1 font-mono text-[10.5px] font-semibold ${
                                        slotStatus.tone === "emerald"
                                          ? "border-emerald-300 dark:border-emerald-800 bg-emerald-50 dark:bg-emerald-950/50 text-emerald-700 dark:text-emerald-300"
                                          : slotStatus.tone === "amber"
                                            ? "border-amber-300 dark:border-amber-800 bg-amber-50 dark:bg-amber-950/50 text-amber-700 dark:text-amber-300"
                                            : slotStatus.tone === "rose"
                                              ? "border-rose-300 dark:border-rose-800 bg-rose-50 dark:bg-rose-950/50 text-rose-700 dark:text-rose-300"
                                              : "border-zinc-200 dark:border-zinc-800 bg-zinc-50 dark:bg-zinc-900 text-zinc-400 dark:text-zinc-600"
                                      }`}
                                  >
                                    <span>#{slotNum}</span>
                                  </span>
                                );
                              })}
                            </div>

                            {/* Compact AGY Quota Summary Pills */}
                            {(() => {
                              const activeSlots = (tel?.agy_slots ?? [])
                                .filter((s) => s.logged_in || Boolean(s.rotation_group))
                                .sort((a, b) => a.slot - b.slot);
                              if (activeSlots.length === 0) return null;
                              return (
                                <div className="mt-2 flex flex-wrap gap-1.5">
                                  {activeSlots.map((s) => {
                                    const st = getSlotStatus(s);
                                    const qs = getSlotQuotaSummary(s);
                                    return (
                                      <span
                                        key={s.slot}
                                        title={`${s.account_hint || `Slot #${s.slot}`}${
                                          s.quota?.tier_name ? ` (${s.quota.tier_name})` : ""
                                        }`}
                                        className="inline-flex items-center gap-1 rounded-full border border-zinc-200 dark:border-zinc-800 bg-zinc-50 dark:bg-zinc-950/60 px-2 py-0.5 font-mono text-[10px] text-zinc-700 dark:text-zinc-300"
                                      >
                                        <span
                                          className={`h-1.5 w-1.5 rounded-full shrink-0 ${st.dotClass}`}
                                        />
                                        <span className="font-semibold">#{s.slot}</span>
                                        {s.rotation_group && (
                                          <span className="rounded bg-indigo-50 dark:bg-indigo-950/60 px-1 text-[9.5px] font-sans font-medium text-indigo-600 dark:text-indigo-300">
                                            {s.rotation_group}
                                          </span>
                                        )}
                                        {st.kind === "ineligible" ? (
                                          <span className="text-amber-600 dark:text-amber-400">
                                            ineligible
                                          </span>
                                        ) : qs.gemini5h !== null || qs.claude5h !== null ? (
                                          <span className="flex items-center gap-1">
                                            {qs.gemini5h !== null && (
                                              <span className={quotaTextColorClass(qs.gemini5h)}>
                                                G:{qs.gemini5h}%
                                              </span>
                                            )}
                                            {qs.claude5h !== null && (
                                              <span className={quotaTextColorClass(qs.claude5h)}>
                                                C:{qs.claude5h}%
                                              </span>
                                            )}
                                          </span>
                                        ) : (
                                          <span className="text-zinc-400">待刷新</span>
                                        )}
                                      </span>
                                    );
                                  })}
                                </div>
                              );
                            })()}
                          </div>

                          {/* Detected Engines */}
                          <div>
                            <div className="mb-1.5 text-[11px] font-semibold text-zinc-500 dark:text-zinc-400">
                              已检测引擎
                            </div>
                            {engines.length === 0 ? (
                              <span className="text-xs text-zinc-400">
                                暂无引擎遥测数据
                              </span>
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
                            <div className="mb-1.5 flex items-center justify-between gap-2">
                              <span className="text-[11px] font-semibold text-zinc-500 dark:text-zinc-400">
                                授权项目目录 ({projects.length})
                              </span>
                              {isAdmin && (
                                <button
                                  type="button"
                                  onClick={() => setProjectsModalNode(node)}
                                  className="inline-flex items-center gap-1 rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2 py-0.5 text-[10.5px] font-medium text-zinc-700 dark:text-zinc-300 hover:border-indigo-400 hover:text-indigo-600 dark:hover:text-indigo-400 transition-colors"
                                >
                                  <UiIcon name="folder" size={11} />
                                  <span>项目白名单</span>
                                </button>
                              )}
                            </div>
                            {projects.length === 0 ? (
                              <span className="text-xs text-zinc-400">
                                未配置项目路径
                              </span>
                            ) : (
                              <div className="flex flex-wrap gap-1.5">
                                {projects.map((proj) => (
                                  <span
                                    key={proj}
                                    title={rootPathByName.get(proj) || proj}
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
                  services={nodeDevServices}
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

                {nodes.some(
                  (n) =>
                    n.telemetry?.engine_quotas &&
                    Object.keys(n.telemetry.engine_quotas).length > 0
                ) && (
                  <NodeEngineQuotaBoard
                    nodeQuotas={nodes.map((n) => ({
                      node_id: n.id,
                      node_name: n.name,
                      status: n.status,
                      engine_quotas: n.telemetry?.engine_quotas,
                      agy_slots: n.telemetry?.agy_slots,
                    }))}
                  />
                )}
              </>
            )}

            <NodeCapabilityMatrix nodes={nodes} />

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
                  onClick={() =>
                    enrollMutation.mutate(nodeLabel.trim() || undefined)
                  }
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

      {/* Remote Node Allowed Projects Modal */}
      <NodeProjectsModal
        node={projectsModalNode}
        isOpen={Boolean(projectsModalNode)}
        onClose={() => setProjectsModalNode(null)}
      />

      <ConfirmDialog
        isOpen={Boolean(confirmUpgradeNode)}
        tone="warning"
        title={
          confirmUpgradeNode
            ? `确认升级节点 ${confirmUpgradeNode.name}`
            : "确认远程升级节点"
        }
        description={
          confirmUpgradeNode
            ? `即将向节点「${confirmUpgradeNode.name}」派发远程 agf 升级指令（基于签名 Release Manifest）。升级过程中节点守护进程会短暂重启。`
            : ""
        }
        confirmText="确认升级"
        cancelText="取消"
        loading={upgradeMutation.isPending}
        onCancel={() => setConfirmUpgradeNode(null)}
        onConfirm={() => {
          if (!confirmUpgradeNode) return;
          upgradeMutation.mutate(confirmUpgradeNode.id);
        }}
      />
    </div>
  );
};

export default FleetPage;
