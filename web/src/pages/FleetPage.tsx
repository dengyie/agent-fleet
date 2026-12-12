import React, { useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import { subscribeCommandUpdates } from "../api/sse";
import type {
  AGYSlotSummary,
  EnrollTokenResponse,
  IncidentRecord,
  NodeRecord,
  ServiceRecord,
  UserInfo,
} from "../api/types";
import { EmptyState } from "../components/ui/EmptyState";
import ServiceStatusList, { type DevService } from "../components/ui/ServiceStatusList";
import { StatusIndicator } from "../components/ui/StatusIndicator";
import { Tabs } from "../components/ui/Tabs";
import { Tag, type TagTone } from "../components/ui/Tag";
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

type FleetTabId = "nodes" | "services";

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

function dimensionTone(status?: string): TagTone {
  switch ((status || "unknown").toLowerCase()) {
    case "healthy":
    case "ok":
    case "online":
      return "emerald";
    case "degraded":
    case "warning":
      return "amber";
    case "unhealthy":
    case "down":
    case "failed":
    case "critical":
      return "rose";
    default:
      return "neutral";
  }
}

function mapServiceStatusToDev(status?: string): DevService["status"] {
  switch ((status || "unknown").toLowerCase()) {
    case "healthy":
    case "running":
    case "ok":
      return "running";
    case "degraded":
    case "starting":
      return "starting";
    case "unhealthy":
    case "down":
    case "failed":
      return "failed";
    default:
      return "stopped";
  }
}

export const FleetPage: React.FC<FleetPageProps> = ({ user }) => {
  const queryClient = useQueryClient();
  const isAdmin = user.role === "admin";
  const [searchParams, setSearchParams] = useSearchParams();

  const initialTab: FleetTabId =
    searchParams.get("tab") === "services" ? "services" : "nodes";
  const [activeTab, setActiveTab] = useState<FleetTabId>(initialTab);

  useEffect(() => {
    const raw = searchParams.get("tab");
    if (raw === "nodes" || raw === "services") {
      setActiveTab(raw);
    }
  }, [searchParams]);

  const handleTabChange = (id: string) => {
    const next = id === "services" ? "services" : "nodes";
    setActiveTab(next);
    setSearchParams({ tab: next }, { replace: true });
  };

  // --- Nodes state ---
  const [enrollOpen, setEnrollOpen] = useState(false);
  const [nodeLabel, setNodeLabel] = useState("");
  const [enrollResult, setEnrollResult] = useState<EnrollTokenResponse | null>(null);
  const [copied, setCopied] = useState(false);
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [actionNotice, setActionNotice] = useState<string | null>(null);
  const [refreshingAgyNodeId, setRefreshingAgyNodeId] = useState<string | null>(null);
  const [projectsModalNode, setProjectsModalNode] = useState<NodeRecord | null>(null);

  // --- Services & Incidents state ---
  const [svcModalOpen, setSvcModalOpen] = useState(false);
  const [editingServiceId, setEditingServiceId] = useState<string | null>(null);
  const [svcNodeId, setSvcNodeId] = useState("");
  const [svcName, setSvcName] = useState("");
  const [svcKind, setSvcKind] = useState<"http" | "https" | "tcp">("http");
  const [svcTarget, setSvcTarget] = useState("");
  const [svcProcessName, setSvcProcessName] = useState("");
  const [svcExternalUrl, setSvcExternalUrl] = useState("");
  const [svcKomariNode, setSvcKomariNode] = useState("");
  const [svcFormError, setSvcFormError] = useState<string | null>(null);
  const [incidentFilter, setIncidentFilter] = useState<"open" | "all">("open");
  const [svcActionResult, setSvcActionResult] = useState<{
    serviceId: string;
    action: string;
    commandId?: string;
    status: string;
    state?: string;
    output?: string;
    error?: string;
  } | null>(null);

  const nodesQuery = useQuery({
    queryKey: ["nodes"],
    queryFn: api.listNodes,
  });

  const servicesQuery = useQuery({
    queryKey: ["services"],
    queryFn: () => api.listServices(),
  });

  const incidentsQuery = useQuery({
    queryKey: ["incidents", incidentFilter],
    queryFn: () =>
      api.listIncidents(incidentFilter === "open" ? "open" : undefined, 50),
  });

  const komariSummaryQuery = useQuery({
    queryKey: ["komari-summary"],
    queryFn: api.getKomariSummary,
    retry: false,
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

  const saveServiceMutation = useMutation({
    mutationFn: async (): Promise<{ ok?: boolean; service?: ServiceRecord }> => {
      if (!svcName.trim()) throw new Error("请输入服务名称");
      if (!svcTarget.trim()) throw new Error("请输入探测目标 URL 或 host:port");
      const meta: Record<string, string> = {};
      if (svcProcessName.trim()) meta.process_name = svcProcessName.trim();
      if (svcExternalUrl.trim()) meta.external_url = svcExternalUrl.trim();
      if (svcKomariNode.trim()) meta.komari_node = svcKomariNode.trim();

      if (editingServiceId) {
        return api.updateService(editingServiceId, {
          name: svcName.trim(),
          kind: svcKind,
          target: svcTarget.trim(),
          meta,
        });
      }

      if (!svcNodeId) throw new Error("请选择所属计算节点");
      return api.createService({
        node_id: svcNodeId,
        name: svcName.trim(),
        kind: svcKind,
        target: svcTarget.trim(),
        meta: Object.keys(meta).length > 0 ? meta : undefined,
      });
    },
    onSuccess: () => {
      setSvcFormError(null);
      setSvcModalOpen(false);
      setEditingServiceId(null);
      setSvcName("");
      setSvcTarget("");
      setSvcProcessName("");
      setSvcExternalUrl("");
      setSvcKomariNode("");
      void queryClient.invalidateQueries({ queryKey: ["services"] });
    },
    onError: (err) => {
      setSvcFormError(
        err instanceof Error
          ? err.message
          : editingServiceId
            ? "更新监控服务失败"
            : "添加监控服务失败"
      );
    },
  });

  const checkServiceMutation = useMutation({
    mutationFn: (id: string) => api.checkService(id),
    onSuccess: () => {
      setActionError(null);
      void queryClient.invalidateQueries({ queryKey: ["services"] });
      void queryClient.invalidateQueries({ queryKey: ["incidents"] });
    },
    onError: (err) => {
      setActionError(err instanceof Error ? err.message : "服务探测失败");
    },
  });

  const serviceActionMutation = useMutation({
    mutationFn: ({
      id,
      action,
      serviceName,
    }: {
      id: string;
      action: "inspect" | "restart";
      serviceName?: string;
    }) => api.serviceAction(id, action, serviceName),
    onSuccess: (res, vars) => {
      setActionError(null);
      const commandId = typeof res.command_id === "string" ? res.command_id : undefined;
      const status = typeof res.status === "string" ? res.status : "dispatched";
      setSvcActionResult({
        serviceId: vars.id,
        action: vars.action,
        commandId,
        status,
        state: typeof res.state === "string" ? res.state : undefined,
        output:
          res.output !== undefined
            ? typeof res.output === "string"
              ? res.output
              : JSON.stringify(res.output, null, 2)
            : undefined,
      });
      void queryClient.invalidateQueries({ queryKey: ["services"] });
    },
    onError: (err) => {
      setActionError(err instanceof Error ? err.message : "执行宿主机服务操作失败");
    },
  });

  useEffect(() => {
    const cmdId = svcActionResult?.commandId;
    if (!cmdId) return;

    const formatCmdOutput = (out: unknown): { state?: string; output?: string } => {
      if (out === undefined || out === null) return {};
      if (typeof out === "string") return { output: out };
      if (typeof out === "object") {
        const obj = out as Record<string, unknown>;
        const state = typeof obj.state === "string" ? obj.state : undefined;
        try {
          return { state, output: JSON.stringify(out, null, 2) };
        } catch {
          return { state, output: String(out) };
        }
      }
      return { output: String(out) };
    };

    const isTerminal = (st: string) =>
      st === "succeeded" || st === "failed" || st === "cancelled" || st === "rejected";

    const unsub = subscribeCommandUpdates((ev) => {
      if (ev.command_id !== cmdId) return;
      const parsed = formatCmdOutput(ev.output);
      setSvcActionResult((prev) => {
        if (!prev || prev.commandId !== cmdId) return prev;
        return {
          ...prev,
          status: ev.status,
          state: parsed.state ?? prev.state,
          output: parsed.output ?? prev.output,
          error: ev.message ?? prev.error,
        };
      });
      if (ev.status === "succeeded") {
        void queryClient.invalidateQueries({ queryKey: ["services"] });
      }
    });

    let pollCount = 0;
    const pollTimer = setInterval(() => {
      if (isTerminal(svcActionResult.status) || pollCount >= 20) {
        clearInterval(pollTimer);
        return;
      }
      pollCount += 1;
      void api
        .getCommand(cmdId)
        .then((cmd) => {
          const parsed = formatCmdOutput(cmd.output);
          setSvcActionResult((prev) => {
            if (!prev || prev.commandId !== cmdId) return prev;
            return {
              ...prev,
              status: cmd.status,
              state: parsed.state ?? prev.state,
              output: parsed.output ?? prev.output,
              error: cmd.message ?? prev.error,
            };
          });
          if (cmd.status === "succeeded") {
            void queryClient.invalidateQueries({ queryKey: ["services"] });
          }
        })
        .catch(() => {
          // Ignore transient polling error
        });
    }, 1500);

    return () => {
      unsub();
      clearInterval(pollTimer);
    };
  }, [svcActionResult?.commandId, svcActionResult?.status, queryClient]);

  const deleteServiceMutation = useMutation({
    mutationFn: (id: string) => api.deleteService(id),
    onSuccess: () => {
      setActionError(null);
      void queryClient.invalidateQueries({ queryKey: ["services"] });
    },
    onError: (err) => {
      setActionError(err instanceof Error ? err.message : "删除监控服务失败");
    },
  });

  const resolveIncidentMutation = useMutation({
    mutationFn: (id: string) => api.resolveIncident(id),
    onSuccess: () => {
      setActionError(null);
      void queryClient.invalidateQueries({ queryKey: ["incidents"] });
    },
    onError: (err) => {
      setActionError(err instanceof Error ? err.message : "标记告警已解决失败");
    },
  });

  const nodes = useMemo(() => nodesQuery.data?.nodes ?? [], [nodesQuery.data?.nodes]);
  const onlineCount = nodes.filter((n) => n.status === "online").length;

  const nodeNameById = useMemo(() => {
    const map = new Map<string, string>();
    for (const n of nodes) map.set(n.id, n.name);
    return map;
  }, [nodes]);

  const servicesList = useMemo<ServiceRecord[]>(
    () => servicesQuery.data?.services ?? [],
    [servicesQuery.data?.services]
  );

  const incidentsList = useMemo<IncidentRecord[]>(
    () => incidentsQuery.data?.incidents ?? [],
    [incidentsQuery.data?.incidents]
  );

  const openIncidentCount = useMemo(
    () => incidentsList.filter((i) => i.status === "open").length,
    [incidentsList]
  );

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

  const monitoredDevServices = useMemo<DevService[]>(() => {
    return servicesList.map((svc) => ({
      name: svc.name,
      command: `${svc.kind.toUpperCase()} · ${nodeNameById.get(svc.node_id) || svc.node_id.slice(0, 8)}`,
      status: mapServiceStatusToDev(svc.status),
      url: svc.target,
    }));
  }, [servicesList, nodeNameById]);

  const healthyServiceCount = servicesList.filter(
    (s) => s.status === "healthy"
  ).length;
  const unhealthyServiceCount = servicesList.filter(
    (s) => s.status === "unhealthy" || s.status === "degraded"
  ).length;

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

  const openAddServiceModal = () => {
    setSvcFormError(null);
    setEditingServiceId(null);
    setSvcNodeId(nodes[0]?.id ?? "");
    setSvcName("");
    setSvcKind("http");
    setSvcTarget("");
    setSvcProcessName("");
    setSvcExternalUrl("");
    setSvcKomariNode("");
    setSvcModalOpen(true);
  };

  const openEditServiceModal = (svc: ServiceRecord) => {
    setSvcFormError(null);
    setEditingServiceId(svc.id);
    setSvcNodeId(svc.node_id);
    setSvcName(svc.name);
    setSvcKind(
      svc.kind === "https" || svc.kind === "tcp" ? svc.kind : "http"
    );
    setSvcTarget(svc.target);
    setSvcProcessName(svc.meta?.process_name ?? "");
    setSvcExternalUrl(svc.meta?.external_url ?? "");
    setSvcKomariNode(svc.meta?.komari_node ?? "");
    setSvcModalOpen(true);
  };

  return (
    <div className="h-full overflow-y-auto p-4 sm:p-6">
      <div className="mx-auto max-w-6xl space-y-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h1 className="text-lg font-bold text-zinc-900 dark:text-zinc-100">
              节点与服务
            </h1>
            <p className="text-xs text-zinc-500 dark:text-zinc-400">
              实时监控计算节点算力、AGY 账号槽位、gh CLI 状态与 4 维服务健康告警（在线{" "}
              {onlineCount} / {nodes.length}）
            </p>
          </div>

          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => {
                void nodesQuery.refetch();
                void servicesQuery.refetch();
                void incidentsQuery.refetch();
                void komariSummaryQuery.refetch();
              }}
              className="inline-flex items-center gap-1.5 rounded-xl border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-2 text-xs font-medium text-zinc-700 dark:text-zinc-300 hover:bg-zinc-50 dark:hover:bg-zinc-800 transition-colors"
            >
              <UiIcon name="refresh" size={14} />
              <span>刷新</span>
            </button>

            {activeTab === "nodes" && isAdmin && (
              <button
                type="button"
                onClick={openEnrollModal}
                className="inline-flex items-center gap-1.5 rounded-xl bg-indigo-600 hover:bg-indigo-500 px-3.5 py-2 text-xs font-semibold text-white shadow-sm transition-colors"
              >
                <UiIcon name="plus" size={14} />
                <span>添加节点</span>
              </button>
            )}

            {activeTab === "services" && (
              <button
                type="button"
                onClick={openAddServiceModal}
                className="inline-flex items-center gap-1.5 rounded-xl bg-indigo-600 hover:bg-indigo-500 px-3.5 py-2 text-xs font-semibold text-white shadow-sm transition-colors"
              >
                <UiIcon name="plus" size={14} />
                <span>添加监控服务</span>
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
              <UiIcon name="check-circle" size={14} />受监控服务
            </div>
            <p className="mt-2 text-xl font-semibold tracking-tight text-[var(--fleet-text)]">
              {servicesQuery.isLoading || servicesQuery.isError ? "—" : `${healthyServiceCount} / ${servicesList.length}`}
            </p>
            <p className="mt-0.5 text-[10px] text-[var(--fleet-muted)]">{servicesQuery.isError ? "服务状态暂不可用" : "健康 / 已登记"}</p>
          </div>
          <div className="rounded-2xl border border-[var(--fleet-border)] bg-[var(--fleet-panel)] px-4 py-3 shadow-sm">
            <div className="flex items-center gap-2 text-[11px] text-[var(--fleet-muted)]">
              <UiIcon name="alert-triangle" size={14} />未关闭告警
            </div>
            <p className="mt-2 text-xl font-semibold tracking-tight text-[var(--fleet-text)]">
              {incidentsQuery.isLoading || incidentsQuery.isError ? "—" : openIncidentCount}
            </p>
            <p className="mt-0.5 text-[10px] text-[var(--fleet-muted)]">{incidentsQuery.isError ? "告警状态暂不可用" : "当前待处理事件"}</p>
          </div>
        </section>

        <Tabs
          activeId={activeTab}
          onChange={handleTabChange}
          tabs={[
            {
              id: "nodes",
              label: "计算节点",
              icon: "cpu",
              badge: nodes.length,
            },
            {
              id: "services",
              label: "服务健康与告警",
              icon: "bell",
              badge:
                openIncidentCount > 0
                  ? `${servicesList.length} · ${openIncidentCount} 告警`
                  : servicesList.length,
            },
          ]}
        />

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

        {/* Tab 1: Compute Nodes */}
        {activeTab === "nodes" && (
          <>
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
                                  onClick={() => upgradeMutation.mutate(node.id)}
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
          </>
        )}

        {/* Tab 2: Service Health & Incidents */}
        {activeTab === "services" && (
          <div className="space-y-5">
            {/* Optional Komari Summary Strip */}
            {komariSummaryQuery.data?.enabled && (
              <div className="rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-4 shadow-sm space-y-2.5">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <UiIcon name="globe" size={15} className="text-sky-500" />
                    <span className="text-xs font-bold text-zinc-900 dark:text-zinc-100">
                      Komari 外部探针概览
                    </span>
                    <Tag
                      size="sm"
                      tone={
                        komariSummaryQuery.data.online_nodes ===
                        komariSummaryQuery.data.total_nodes
                          ? "emerald"
                          : "amber"
                      }
                      label={`在线 ${komariSummaryQuery.data.online_nodes} / ${komariSummaryQuery.data.total_nodes}`}
                    />
                  </div>
                  {komariSummaryQuery.data.fetched_at && (
                    <span className="text-[11px] text-zinc-400">
                      同步于 {formatRelativeTime(komariSummaryQuery.data.fetched_at)}
                    </span>
                  )}
                </div>

                {komariSummaryQuery.data.nodes?.length > 0 && (
                  <div className="flex flex-wrap gap-2">
                    {komariSummaryQuery.data.nodes.map((kn, idx) => (
                      <span
                        key={kn.uuid || `${kn.name}-${idx}`}
                        className={`inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1 text-[11px] ${
                          kn.online
                            ? "border-emerald-200 dark:border-emerald-800/60 bg-emerald-50/70 dark:bg-emerald-950/30 text-emerald-700 dark:text-emerald-300"
                            : "border-rose-200 dark:border-rose-800/60 bg-rose-50/70 dark:bg-rose-950/30 text-rose-700 dark:text-rose-300"
                        }`}
                      >
                        <span
                          className={`h-1.5 w-1.5 rounded-full ${
                            kn.online ? "bg-emerald-500" : "bg-rose-500"
                          }`}
                        />
                        <span className="font-medium">{kn.name}</span>
                        {kn.region && (
                          <span className="text-[10px] opacity-75">
                            ({kn.region})
                          </span>
                        )}
                      </span>
                    ))}
                  </div>
                )}
              </div>
            )}

            {/* 4-Dimension ServiceStatusList Summary */}
            {servicesList.length === 0 ? (
              <div className="rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-6">
                <EmptyState
                  icon="bell"
                  title="暂无受控监控服务"
                  description="添加 HTTP/HTTPS 或 TCP 端点后，Control Plane 将自动执行 4 维健康检查并在连续失败后触发 Incident 告警。"
                  actionLabel="添加监控服务"
                  onAction={openAddServiceModal}
                />
              </div>
            ) : (
              <>
                <ServiceStatusList
                  services={monitoredDevServices}
                  checks={[
                    {
                      label: "4-dimension-probe",
                      passed: unhealthyServiceCount === 0,
                      detail: `健康 ${healthyServiceCount} · 异常/降级 ${unhealthyServiceCount} · 总计 ${servicesList.length}`,
                    },
                    {
                      label: "incident-guard",
                      passed: openIncidentCount === 0,
                      detail:
                        openIncidentCount > 0
                          ? `当前存在 ${openIncidentCount} 个未解决告警`
                          : "无活跃故障事件",
                    },
                  ]}
                  durationLabel="涵盖 host_reachability · process_state · application_health · external_availability"
                />

                {/* Per-service 4-dimension cards with actions */}
                <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
                  {servicesList.map((svc) => {
                    const dims = svc.meta?.dimensions;
                    const processName = svc.meta?.process_name || svc.name;
                    const showActionOut =
                      svcActionResult && svcActionResult.serviceId === svc.id;

                    return (
                      <div
                        key={svc.id}
                        className="rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-4 shadow-sm space-y-3"
                      >
                        <div className="flex items-start justify-between gap-2">
                          <div className="min-w-0">
                            <div className="flex flex-wrap items-center gap-2">
                              <h3 className="text-sm font-bold text-zinc-900 dark:text-zinc-100 truncate">
                                {svc.name}
                              </h3>
                              <Tag
                                size="sm"
                                tone={dimensionTone(svc.status)}
                                label={svc.status}
                              />
                              <Tag
                                size="sm"
                                tone="indigo"
                                label={svc.kind.toUpperCase()}
                              />
                            </div>
                            <div className="mt-1 flex flex-wrap items-center gap-2 text-[11px] text-zinc-500 dark:text-zinc-400">
                              <span>
                                节点: {nodeNameById.get(svc.node_id) || svc.node_id}
                              </span>
                              <span className="font-mono truncate">{svc.target}</span>
                            </div>
                          </div>

                          <div className="flex items-center gap-1 shrink-0">
                            <button
                              type="button"
                              onClick={() => openEditServiceModal(svc)}
                              title="编辑服务"
                              className="rounded-lg p-1.5 text-zinc-400 hover:bg-indigo-50 hover:text-indigo-600 dark:hover:bg-indigo-950/40 dark:hover:text-indigo-400"
                            >
                              <UiIcon name="sliders" size={14} />
                            </button>
                            <button
                              type="button"
                              disabled={deleteServiceMutation.isPending}
                              onClick={() => deleteServiceMutation.mutate(svc.id)}
                              title="删除服务"
                              className="rounded-lg p-1.5 text-zinc-400 hover:bg-rose-50 hover:text-rose-600 dark:hover:bg-rose-950/40 dark:hover:text-rose-400"
                            >
                              <UiIcon name="trash" size={14} />
                            </button>
                          </div>
                        </div>

                        {/* 4 Health Dimensions */}
                        <div className="grid grid-cols-2 gap-2 rounded-xl border border-zinc-100 dark:border-zinc-800 bg-zinc-50/70 dark:bg-zinc-950/40 p-2.5 text-[11px]">
                          <div className="flex items-center justify-between gap-1">
                            <span className="text-zinc-500 dark:text-zinc-400">
                              host_reachability
                            </span>
                            <Tag
                              size="sm"
                              tone={dimensionTone(dims?.host_reachability)}
                              label={dims?.host_reachability || "unknown"}
                            />
                          </div>
                          <div className="flex items-center justify-between gap-1">
                            <span className="text-zinc-500 dark:text-zinc-400">
                              process_state
                            </span>
                            <Tag
                              size="sm"
                              tone={dimensionTone(dims?.process_state)}
                              label={dims?.process_state || "unknown"}
                            />
                          </div>
                          <div className="flex items-center justify-between gap-1">
                            <span className="text-zinc-500 dark:text-zinc-400">
                              application_health
                            </span>
                            <Tag
                              size="sm"
                              tone={dimensionTone(dims?.application_health)}
                              label={dims?.application_health || "unknown"}
                            />
                          </div>
                          <div className="flex items-center justify-between gap-1">
                            <span className="text-zinc-500 dark:text-zinc-400">
                              external_availability
                            </span>
                            <Tag
                              size="sm"
                              tone={dimensionTone(dims?.external_availability)}
                              label={dims?.external_availability || "unknown"}
                            />
                          </div>
                        </div>

                        {/* Probe Telemetry */}
                        <div className="flex flex-wrap items-center gap-3 text-[11px] text-zinc-400">
                          {svc.meta?.http_code ? (
                            <span className="font-mono">
                              HTTP {svc.meta.http_code}
                            </span>
                          ) : null}
                          {typeof svc.meta?.latency_ms === "number" ? (
                            <span className="font-mono">
                              {svc.meta.latency_ms} ms
                            </span>
                          ) : null}
                          {svc.last_checked_at && (
                            <span>
                              探测于 {formatRelativeTime(svc.last_checked_at)}
                            </span>
                          )}
                          {svc.meta?.last_error && (
                            <span className="text-rose-500 truncate max-w-full">
                              {svc.meta.last_error}
                            </span>
                          )}
                        </div>

                        {/* Actions */}
                        <div className="flex flex-wrap items-center gap-2 border-t border-zinc-100 dark:border-zinc-800 pt-2.5">
                          <button
                            type="button"
                            disabled={checkServiceMutation.isPending}
                            onClick={() => checkServiceMutation.mutate(svc.id)}
                            className="inline-flex items-center gap-1 rounded-lg bg-indigo-600 hover:bg-indigo-500 px-2.5 py-1 text-[11px] font-semibold text-white disabled:opacity-50"
                          >
                            <UiIcon name="zap" size={11} />
                            <span>立即探测</span>
                          </button>
                          <button
                            type="button"
                            disabled={serviceActionMutation.isPending}
                            onClick={() =>
                              serviceActionMutation.mutate({
                                id: svc.id,
                                action: "inspect",
                                serviceName: processName,
                              })
                            }
                            className="inline-flex items-center gap-1 rounded-lg border border-zinc-200 dark:border-zinc-700 px-2.5 py-1 text-[11px] font-medium text-zinc-700 dark:text-zinc-300 hover:bg-zinc-50 dark:hover:bg-zinc-800"
                          >
                            <UiIcon name="eye" size={11} />
                            <span>Inspect</span>
                          </button>
                          <button
                            type="button"
                            disabled={serviceActionMutation.isPending}
                            onClick={() =>
                              serviceActionMutation.mutate({
                                id: svc.id,
                                action: "restart",
                                serviceName: processName,
                              })
                            }
                            className="inline-flex items-center gap-1 rounded-lg border border-amber-200 dark:border-amber-800/60 bg-amber-50/70 dark:bg-amber-950/30 px-2.5 py-1 text-[11px] font-medium text-amber-700 dark:text-amber-300 hover:bg-amber-100 dark:hover:bg-amber-900/40"
                          >
                            <UiIcon name="refresh" size={11} />
                            <span>Restart</span>
                          </button>
                        </div>

                        {showActionOut && (
                          <div className="rounded-lg bg-zinc-950 p-2.5 font-mono text-[10.5px] text-zinc-200 space-y-1.5">
                            <div className="flex items-center justify-between text-zinc-400 gap-2">
                              <div className="flex items-center gap-2 min-w-0">
                                {(svcActionResult.status === "pending" ||
                                  svcActionResult.status === "queued" ||
                                  svcActionResult.status === "dispatched" ||
                                  svcActionResult.status === "running") && (
                                  <UiIcon
                                    name="loader"
                                    size={11}
                                    className="animate-spin text-indigo-400 shrink-0"
                                  />
                                )}
                                <span className="truncate">
                                  {svcActionResult.action} · status:{" "}
                                  <span
                                    className={
                                      svcActionResult.status === "succeeded"
                                        ? "text-emerald-400"
                                        : svcActionResult.status === "failed" ||
                                            svcActionResult.status === "rejected"
                                          ? "text-rose-400"
                                          : "text-amber-300"
                                    }
                                  >
                                    {svcActionResult.status}
                                  </span>
                                  {svcActionResult.state
                                    ? ` · state: ${svcActionResult.state}`
                                    : ""}
                                </span>
                              </div>
                              <button
                                type="button"
                                onClick={() => setSvcActionResult(null)}
                                className="hover:text-zinc-200 shrink-0"
                              >
                                关闭
                              </button>
                            </div>
                            {svcActionResult.error && (
                              <div className="text-rose-400 whitespace-pre-wrap">
                                {svcActionResult.error}
                              </div>
                            )}
                            {svcActionResult.output && (
                              <pre className="max-h-32 overflow-auto whitespace-pre-wrap text-zinc-200">
                                {svcActionResult.output}
                              </pre>
                            )}
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              </>
            )}

            {/* Open Incidents Panel */}
            <section className="rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-4 shadow-sm space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <UiIcon
                    name="alert-triangle"
                    size={15}
                    className={
                      openIncidentCount > 0 ? "text-rose-500" : "text-zinc-400"
                    }
                  />
                  <h2 className="text-xs font-bold text-zinc-900 dark:text-zinc-100">
                    Incidents 告警事件 ({incidentsList.length})
                  </h2>
                </div>

                <div className="flex items-center gap-1.5">
                  <button
                    type="button"
                    onClick={() => setIncidentFilter("open")}
                    className={`rounded-lg px-2.5 py-1 text-[11px] font-medium ${
                      incidentFilter === "open"
                        ? "bg-indigo-50 text-indigo-700 dark:bg-indigo-950/60 dark:text-indigo-300"
                        : "text-zinc-500 hover:bg-zinc-100 dark:hover:bg-zinc-800"
                    }`}
                  >
                    未解决 (Open)
                  </button>
                  <button
                    type="button"
                    onClick={() => setIncidentFilter("all")}
                    className={`rounded-lg px-2.5 py-1 text-[11px] font-medium ${
                      incidentFilter === "all"
                        ? "bg-indigo-50 text-indigo-700 dark:bg-indigo-950/60 dark:text-indigo-300"
                        : "text-zinc-500 hover:bg-zinc-100 dark:hover:bg-zinc-800"
                    }`}
                  >
                    全部记录
                  </button>
                </div>
              </div>

              {incidentsList.length === 0 ? (
                <div className="rounded-xl border border-dashed border-zinc-200 dark:border-zinc-800 py-6 text-center text-xs text-zinc-400">
                  {incidentFilter === "open"
                    ? "当前没有未解决的故障告警"
                    : "暂无历史告警记录"}
                </div>
              ) : (
                <div className="space-y-2">
                  {incidentsList.map((inc) => (
                    <div
                      key={inc.id}
                      className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 rounded-xl border border-zinc-200 dark:border-zinc-800 bg-zinc-50/60 dark:bg-zinc-950/40 p-3"
                    >
                      <div className="min-w-0 space-y-1">
                        <div className="flex flex-wrap items-center gap-2">
                          <Tag
                            size="sm"
                            tone={
                              inc.severity === "critical"
                                ? "rose"
                                : inc.severity === "warning"
                                  ? "amber"
                                  : "sky"
                            }
                            label={inc.severity}
                          />
                          <Tag
                            size="sm"
                            tone={inc.status === "open" ? "rose" : "emerald"}
                            label={inc.status}
                          />
                          <span className="text-xs font-bold text-zinc-900 dark:text-zinc-100">
                            {inc.title}
                          </span>
                        </div>
                        {inc.summary && (
                          <p className="text-xs text-zinc-600 dark:text-zinc-300">
                            {inc.summary}
                          </p>
                        )}
                        <div className="flex flex-wrap items-center gap-2 text-[10.5px] text-zinc-400">
                          {inc.node_id && (
                            <span>
                              节点: {nodeNameById.get(inc.node_id) || inc.node_id}
                            </span>
                          )}
                          <span>触发于 {formatRelativeTime(inc.opened_at)}</span>
                          {inc.resolved_at && (
                            <span>
                              · 解决于 {formatRelativeTime(inc.resolved_at)}
                            </span>
                          )}
                        </div>
                      </div>

                      {inc.status === "open" && (
                        <button
                          type="button"
                          disabled={resolveIncidentMutation.isPending}
                          onClick={() => resolveIncidentMutation.mutate(inc.id)}
                          className="shrink-0 inline-flex items-center gap-1 rounded-lg bg-emerald-600 hover:bg-emerald-500 px-3 py-1.5 text-[11px] font-semibold text-white disabled:opacity-50"
                        >
                          <UiIcon name="check" size={12} />
                          <span>标记已解决</span>
                        </button>
                      )}
                    </div>
                  ))}
                </div>
              )}
            </section>
          </div>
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

      {/* Add / Edit Service Modal */}
      {svcModalOpen && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/45 backdrop-blur-xs p-4"
          onClick={() => {
            setSvcModalOpen(false);
            setEditingServiceId(null);
          }}
          role="dialog"
          aria-modal="true"
          aria-label={editingServiceId ? "编辑监控服务" : "添加监控服务"}
        >
          <div
            className="w-full max-w-lg rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-6 shadow-2xl space-y-4"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2.5">
                <div className="rounded-xl bg-indigo-50 dark:bg-indigo-950/50 p-2 text-indigo-600 dark:text-indigo-400">
                  <UiIcon name="bell" size={18} />
                </div>
                <div>
                  <h2 className="text-sm font-bold text-zinc-900 dark:text-zinc-100">
                    {editingServiceId ? "编辑监控服务" : "添加监控服务"}
                  </h2>
                  <p className="text-[11px] text-zinc-500 dark:text-zinc-400">
                    配置 4 维探针监控（主机连通 · 进程状态 · 应用端点 · 外部探针）
                  </p>
                </div>
              </div>
              <button
                type="button"
                onClick={() => {
                  setSvcModalOpen(false);
                  setEditingServiceId(null);
                }}
                className="rounded-lg p-1.5 text-zinc-400 hover:bg-zinc-100 dark:hover:bg-zinc-800"
              >
                <UiIcon name="x" size={16} />
              </button>
            </div>

            {svcFormError && (
              <div className="rounded-xl border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 px-3 py-2 text-xs text-rose-700 dark:text-rose-300">
                {svcFormError}
              </div>
            )}

            <div className="space-y-3">
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <div>
                  <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300 mb-1">
                    所属计算节点 *
                  </label>
                  <select
                    value={svcNodeId}
                    disabled={Boolean(editingServiceId)}
                    onChange={(e) => setSvcNodeId(e.target.value)}
                    className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-2 text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none disabled:opacity-60"
                  >
                    <option value="">请选择节点</option>
                    {nodes.map((n) => (
                      <option key={n.id} value={n.id}>
                        {n.name} ({n.status})
                      </option>
                    ))}
                  </select>
                </div>
                <div>
                  <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300 mb-1">
                    服务名称 *
                  </label>
                  <input
                    type="text"
                    value={svcName}
                    onChange={(e) => setSvcName(e.target.value)}
                    placeholder="例如：api-gateway"
                    className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-2 text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
                  />
                </div>
              </div>

              <div className="grid grid-cols-3 gap-3">
                <div>
                  <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300 mb-1">
                    探测协议
                  </label>
                  <select
                    value={svcKind}
                    onChange={(e) =>
                      setSvcKind(e.target.value as "http" | "https" | "tcp")
                    }
                    className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-2 text-xs text-zinc-900 dark:text-zinc-100"
                  >
                    <option value="http">HTTP</option>
                    <option value="https">HTTPS</option>
                    <option value="tcp">TCP</option>
                  </select>
                </div>
                <div className="col-span-2">
                  <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300 mb-1">
                    Target 地址 *
                  </label>
                  <input
                    type="text"
                    value={svcTarget}
                    onChange={(e) => setSvcTarget(e.target.value)}
                    placeholder="https://example.com/healthz 或 1.2.3.4:6379"
                    className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-2 font-mono text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
                  />
                </div>
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <div>
                  <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300 mb-1">
                    宿主机进程名（可选，用于 Inspect/Restart）
                  </label>
                  <input
                    type="text"
                    value={svcProcessName}
                    onChange={(e) => setSvcProcessName(e.target.value)}
                    placeholder="例如：fleet-hub.service"
                    className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-2 font-mono text-xs text-zinc-900 dark:text-zinc-100"
                  />
                </div>
                <div>
                  <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300 mb-1">
                    Komari 关联节点名（可选）
                  </label>
                  <input
                    type="text"
                    value={svcKomariNode}
                    onChange={(e) => setSvcKomariNode(e.target.value)}
                    placeholder="例如：hk-edge-01"
                    className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-2 font-mono text-xs text-zinc-900 dark:text-zinc-100"
                  />
                </div>
              </div>

              <div>
                <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300 mb-1">
                  外部公网探测 URL（可选，用于 external_availability）
                </label>
                <input
                  type="text"
                  value={svcExternalUrl}
                  onChange={(e) => setSvcExternalUrl(e.target.value)}
                  placeholder="https://public.example.com/healthz"
                  className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-2 font-mono text-xs text-zinc-900 dark:text-zinc-100"
                />
              </div>
            </div>

            <div className="flex items-center justify-end gap-2 pt-2">
              <button
                type="button"
                onClick={() => {
                  setSvcModalOpen(false);
                  setEditingServiceId(null);
                }}
                className="rounded-xl border border-zinc-200 dark:border-zinc-700 px-3.5 py-2 text-xs font-medium text-zinc-600 dark:text-zinc-300 hover:bg-zinc-50 dark:hover:bg-zinc-800"
              >
                取消
              </button>
              <button
                type="button"
                disabled={saveServiceMutation.isPending}
                onClick={() => saveServiceMutation.mutate()}
                className="inline-flex items-center gap-1.5 rounded-xl bg-indigo-600 hover:bg-indigo-500 px-4 py-2 text-xs font-semibold text-white disabled:opacity-50"
              >
                {saveServiceMutation.isPending && (
                  <UiIcon name="loader" size={13} className="animate-spin" />
                )}
                <span>{editingServiceId ? "更新监控服务" : "保存监控服务"}</span>
              </button>
            </div>
          </div>
        </div>
      )}
      {/* Remote Node Allowed Projects Modal */}
      <NodeProjectsModal
        node={projectsModalNode}
        isOpen={Boolean(projectsModalNode)}
        onClose={() => setProjectsModalNode(null)}
      />
    </div>
  );
};

export default FleetPage;
