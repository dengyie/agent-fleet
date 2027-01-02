import React, { useEffect, useMemo, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import { subscribeAGYLoginEvents } from "../../api/sse";
import type {
  AGYPolicySummary,
  AGYSetPolicyRequest,
  AGYSetSlotConfigRequest,
  AGYSlotSummary,
  NodeRecord,
} from "../../api/types";
import { copyToClipboard } from "../../utils/clipboard";
import { ConfirmDialog } from "../ui/ConfirmDialog";
import { StatusIndicator } from "../ui/StatusIndicator";
import { Tag } from "../ui/Tag";
import { ToggleSwitch } from "../ui/ToggleSwitch";
import { UiIcon } from "../ui/UiIcon";
import {
  AGY_ALL_SLOTS,
  getAvailableRotationGroups,
  isHealthyAGYSlot,
} from "./agyUtils";
import { AGYLoginModal, type LoginModalState } from "./AGYLoginModal";
import { AGYSlotConfigModal, type SlotConfigModalState } from "./AGYSlotConfigModal";
import { AGYSlotRow } from "./AGYSlotRow";

export interface AGYControlMatrixProps {
  nodes: NodeRecord[];
}

interface NodePolicyDraft {
  auto_quota_probe: boolean;
  max_concurrent_active_slots: number;
  quota_probe_interval_minutes?: number;
  quota_probe_jitter_seconds?: number;
}

function getEffectivePolicy(policy?: AGYPolicySummary): AGYPolicySummary {
  return {
    auto_quota_probe: policy?.auto_quota_probe ?? false,
    quota_probe_interval_minutes: policy?.quota_probe_interval_minutes ?? 30,
    quota_probe_jitter_seconds: policy?.quota_probe_jitter_seconds ?? 15,
    max_concurrent_active_slots:
      policy?.max_concurrent_active_slots && policy.max_concurrent_active_slots > 0
        ? policy.max_concurrent_active_slots
        : 2,
  };
}

export const AGYControlMatrix: React.FC<AGYControlMatrixProps> = ({ nodes }) => {
  const queryClient = useQueryClient();
  const [refreshingKey, setRefreshingKey] = useState<string | null>(null);
  const [updatingGroupKey, setUpdatingGroupKey] = useState<string | null>(null);
  const [loggingOutKey, setLoggingOutKey] = useState<string | null>(null);
  const [copiedKey, setCopiedKey] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loginModal, setLoginModal] = useState<LoginModalState | null>(null);
  const [slotConfigModal, setSlotConfigModal] = useState<SlotConfigModalState | null>(null);
  const [policyDrafts, setPolicyDrafts] = useState<Record<string, NodePolicyDraft>>({});
  const [savingPolicyNodeId, setSavingPolicyNodeId] = useState<string | null>(null);
  const [slotFilter, setSlotFilter] = useState<"all" | "logged_in" | "abnormal">("all");
  const [selectedNodeFilter, setSelectedNodeFilter] = useState<string>("all");
  const [confirmLogoutTarget, setConfirmLogoutTarget] = useState<{
    nodeId: string;
    nodeName: string;
    slot: number;
    accountHint?: string;
  } | null>(null);

  const sortedNodes = useMemo(() => {
    return [...nodes].sort((a, b) => {
      if (a.status === b.status) return a.name.localeCompare(b.name);
      return a.status === "online" ? -1 : 1;
    });
  }, [nodes]);

  const visibleNodes = useMemo(() => {
    if (selectedNodeFilter === "all") return sortedNodes;
    const filtered = sortedNodes.filter((n) => n.id === selectedNodeFilter);
    return filtered.length > 0 ? filtered : sortedNodes;
  }, [sortedNodes, selectedNodeFilter]);

  const refreshQuotaMutation = useMutation({
    mutationFn: ({ nodeId, slot }: { nodeId: string; slot?: number }) => {
      setRefreshingKey(`${nodeId}:${slot ?? "all"}`);
      return api.refreshNodeAGYQuota(nodeId, slot);
    },
    onSuccess: (_res, vars) => {
      setError(null);
      setNotice(
        vars.slot !== undefined
          ? `已派发 Slot #${vars.slot} 额度刷新指令`
          : "已派发全量 AGY 额度刷新指令，节点同步后将自动更新"
      );
      void queryClient.invalidateQueries({ queryKey: ["nodes"] });
    },
    onError: (err) => {
      setError(err instanceof Error ? err.message : "刷新 AGY 额度失败");
    },
    onSettled: () => {
      setRefreshingKey(null);
    },
  });

  const setGroupMutation = useMutation({
    mutationFn: ({
      nodeId,
      slot,
      group,
    }: {
      nodeId: string;
      slot: number;
      group: string;
    }) => {
      setUpdatingGroupKey(`${nodeId}:${slot}`);
      return api.setNodeAGYGroup(nodeId, slot, group);
    },
    onSuccess: (_res, vars) => {
      setError(null);
      setNotice(
        vars.group
          ? `Slot #${vars.slot} 已加入轮换分组「${vars.group}」`
          : `Slot #${vars.slot} 已移出轮换分组（不轮换）`
      );
      void queryClient.invalidateQueries({ queryKey: ["nodes"] });
    },
    onError: (err) => {
      setError(err instanceof Error ? err.message : "更新轮换分组失败");
    },
    onSettled: () => {
      setUpdatingGroupKey(null);
    },
  });

  const logoutMutation = useMutation({
    mutationFn: ({ nodeId, slot }: { nodeId: string; slot: number }) => {
      setLoggingOutKey(`${nodeId}:${slot}`);
      return api.logoutAGY(nodeId, slot);
    },
    onSuccess: (_res, vars) => {
      setError(null);
      setNotice(`已向节点派发 Slot #${vars.slot} ACP 登出指令`);
      void queryClient.invalidateQueries({ queryKey: ["nodes"] });
    },
    onError: (err) => {
      setError(err instanceof Error ? err.message : "AGY 登出失败");
    },
    onSettled: () => {
      setLoggingOutKey(null);
      setConfirmLogoutTarget(null);
    },
  });

  const setPolicyMutation = useMutation({
    mutationFn: ({ nodeId, policy }: { nodeId: string; policy: AGYSetPolicyRequest }) => {
      setSavingPolicyNodeId(nodeId);
      return api.setNodeAGYPolicy(nodeId, policy);
    },
    onSuccess: (_res, vars) => {
      setError(null);
      setNotice("已保存节点防风控与探测策略");
      setPolicyDrafts((prev) => {
        const next = { ...prev };
        delete next[vars.nodeId];
        return next;
      });
      void queryClient.invalidateQueries({ queryKey: ["nodes"] });
    },
    onError: (err) => {
      setError(err instanceof Error ? err.message : "保存 AGY 探测策略失败");
    },
    onSettled: () => {
      setSavingPolicyNodeId(null);
    },
  });

  const setSlotConfigMutation = useMutation({
    mutationFn: ({ nodeId, config }: { nodeId: string; config: AGYSetSlotConfigRequest }) =>
      api.setNodeAGYSlotConfig(nodeId, config),
    onSuccess: (_res, vars) => {
      setError(null);
      setNotice(`已派发 Slot #${vars.config.slot} 认证与代理配置`);
      setSlotConfigModal(null);
      void queryClient.invalidateQueries({ queryKey: ["nodes"] });
    },
    onError: (err) => {
      const msg = err instanceof Error ? err.message : "保存槽位认证与代理配置失败";
      setSlotConfigModal((prev) => (prev ? { ...prev, submitError: msg } : prev));
    },
  });

  useEffect(() => {
    if (!loginModal) return;
    return subscribeAGYLoginEvents((ev) => {
      let completedMsg: string | null = null;
      setLoginModal((prev) => {
        if (!prev) return prev;
        if (ev.slot !== prev.slot) return prev;
        if (ev.node_id && ev.node_id !== prev.nodeId) return prev;
        if (prev.sessionToken && ev.session_token !== prev.sessionToken) return prev;

        if (ev.event === "url") {
          return {
            ...prev,
            status: "url_ready",
            mode: ev.mode || "code",
            url: ev.url,
            remainingSec:
              typeof ev.expires_in === "number" && ev.expires_in > 0
                ? ev.expires_in
                : 300,
          };
        }
        if (ev.event === "completed") {
          completedMsg = `Slot #${prev.slot} 网页授权登录成功${ev.email ? ` (${ev.email})` : ""}`;
          return {
            ...prev,
            status: "completed",
            email: ev.email,
          };
        }
        if (ev.event === "error") {
          return {
            ...prev,
            status: "error",
            message: ev.message || "网页授权登录失败",
          };
        }
        if (ev.event === "cancelled") {
          return {
            ...prev,
            status: "cancelled",
            message: ev.message || "已取消网页授权登录",
          };
        }
        return prev;
      });
      if (completedMsg) {
        setNotice(completedMsg);
        void queryClient.invalidateQueries({ queryKey: ["nodes"] });
      }
    });
  }, [Boolean(loginModal), queryClient]);

  useEffect(() => {
    if (!loginModal || loginModal.status !== "url_ready") {
      return;
    }
    const timer = setInterval(() => {
      setLoginModal((prev) => {
        if (!prev || prev.status !== "url_ready" || prev.remainingSec <= 0) return prev;
        return {
          ...prev,
          remainingSec: Math.max(0, prev.remainingSec - 1),
        };
      });
    }, 1000);
    return () => clearInterval(timer);
  }, [loginModal?.status]);

  const startWebLogin = async (node: NodeRecord, slotNum: number) => {
    setError(null);
    setLoginModal({
      nodeId: node.id,
      nodeName: node.name,
      slot: slotNum,
      sessionToken: null,
      status: "starting",
      codeInput: "",
      submitError: null,
      remainingSec: 300,
    });
    try {
      const res = await api.startAGYLogin(node.id, slotNum);
      setLoginModal((prev) =>
        prev && prev.nodeId === node.id && prev.slot === slotNum
          ? { ...prev, sessionToken: res.session_token }
          : prev
      );
    } catch (err) {
      setLoginModal((prev) =>
        prev && prev.nodeId === node.id && prev.slot === slotNum
          ? {
              ...prev,
              status: "error",
              message: err instanceof Error ? err.message : "启动网页授权登录失败",
            }
          : prev
      );
    }
  };

  const submitLoginResponse = async () => {
    const active = loginModal;
    if (!active || !active.sessionToken) return;
    const value = active.codeInput.trim();
    if (!value) {
      setLoginModal((prev) =>
        prev ? { ...prev, submitError: "请粘贴授权页面显示的授权码或完整回调 URL" } : prev
      );
      return;
    }
    setLoginModal((prev) =>
      prev ? { ...prev, status: "verifying", submitError: null } : prev
    );
    try {
      await api.respondAGYLogin(active.nodeId, active.slot, active.sessionToken, value);
    } catch (err) {
      setLoginModal((prev) =>
        prev
          ? {
              ...prev,
              status: "url_ready",
              submitError: err instanceof Error ? err.message : "提交授权码失败",
            }
          : prev
      );
    }
  };

  const handleCancelOrCloseLoginModal = async () => {
    const active = loginModal;
    if (!active) return;
    if (
      active.sessionToken &&
      (active.status === "starting" ||
        active.status === "url_ready" ||
        active.status === "verifying")
    ) {
      try {
        await api.cancelAGYLogin(active.nodeId, active.slot, active.sessionToken);
      } catch {
        // Best effort cancel
      }
    }
    setLoginModal(null);
  };

  const openSlotConfigModal = (node: NodeRecord, slotNum: number, slot?: AGYSlotSummary) => {
    setSlotConfigModal({
      nodeId: node.id,
      nodeName: node.name,
      slot: slotNum,
      authMethod: slot?.auth_method || "oauth-personal",
      apiKey: "",
      clearApiKey: false,
      hasExistingApiKey: Boolean(slot?.has_api_key),
      gcpProject: slot?.gcp_project || "",
      gcpLocation: slot?.gcp_location || "",
      proxyUrl: "",
      clearProxy: false,
      existingProxyRedacted: slot?.proxy_redacted || "",
      submitError: null,
    });
  };

  const handleSaveSlotConfig = () => {
    const active = slotConfigModal;
    if (!active) return;
    const payload: AGYSetSlotConfigRequest = {
      slot: active.slot,
      auth_method: active.authMethod || undefined,
      gcp_project: active.gcpProject.trim() || undefined,
      gcp_location: active.gcpLocation.trim() || undefined,
    };
    if (active.clearApiKey) {
      payload.clear_api_key = true;
    } else if (active.apiKey.trim()) {
      payload.api_key = active.apiKey.trim();
    }
    if (active.clearProxy) {
      payload.clear_proxy = true;
    } else if (active.proxyUrl.trim()) {
      payload.proxy_url = active.proxyUrl.trim();
    }
    setSlotConfigModal((prev) => (prev ? { ...prev, submitError: null } : prev));
    setSlotConfigMutation.mutate({ nodeId: active.nodeId, config: payload });
  };

  const handleCopy = (key: string, command: string) => {
    void copyToClipboard(command).then((ok) => {
      if (!ok) return;
      setCopiedKey(key);
      setTimeout(() => {
        setCopiedKey((prev) => (prev === key ? null : prev));
      }, 1600);
    });
  };

  if (sortedNodes.length === 0) {
    return (
      <div className="rounded-2xl border border-dashed border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 py-10 text-center text-xs text-zinc-400">
        暂无接入计算节点，请先在「节点与服务」接入节点后管理 AGY 账号槽位
      </div>
    );
  }

  return (
    <div className="space-y-4">
      {error && (
        <div className="flex items-center justify-between gap-2 rounded-xl border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 px-4 py-2.5 text-xs text-rose-700 dark:text-rose-300">
          <div className="flex items-center gap-2">
            <UiIcon name="alert-triangle" size={14} className="shrink-0" />
            <span>{error}</span>
          </div>
          <button
            type="button"
            onClick={() => setError(null)}
            className="text-rose-500 hover:text-rose-700"
          >
            <UiIcon name="x" size={13} />
          </button>
        </div>
      )}

      {notice && (
        <div className="flex items-center justify-between gap-2 rounded-xl border border-emerald-200 dark:border-emerald-800/60 bg-emerald-50 dark:bg-emerald-950/30 px-4 py-2.5 text-xs text-emerald-700 dark:text-emerald-300">
          <div className="flex items-center gap-2">
            <UiIcon name="check-circle" size={14} className="shrink-0" />
            <span>{notice}</span>
          </div>
          <button
            type="button"
            onClick={() => setNotice(null)}
            className="text-emerald-500 hover:text-emerald-700"
          >
            <UiIcon name="x" size={13} />
          </button>
        </div>
      )}

      {/* Slot Status & Node Filters */}
      <div className="flex flex-wrap items-center justify-between gap-2.5 rounded-xl border border-zinc-200 dark:border-zinc-800 bg-zinc-50/70 dark:bg-zinc-950/40 px-3 py-2">
        <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label="槽位状态筛选">
          {(
            [
              { id: "all", label: "全部" },
              { id: "logged_in", label: "已登录" },
              { id: "abnormal", label: "异常" },
            ] as const
          ).map((opt) => (
            <button
              key={opt.id}
              type="button"
              aria-pressed={slotFilter === opt.id}
              onClick={() => setSlotFilter(opt.id)}
              className={`rounded-lg px-2.5 py-1 text-[11px] font-medium transition-colors ${
                slotFilter === opt.id
                  ? "bg-indigo-600 text-white"
                  : "border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 text-zinc-600 dark:text-zinc-300 hover:border-indigo-300"
              }`}
            >
              {opt.label}
            </button>
          ))}
        </div>

        {sortedNodes.length > 1 && (
          <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label="节点筛选">
            <button
              type="button"
              aria-pressed={selectedNodeFilter === "all"}
              onClick={() => setSelectedNodeFilter("all")}
              className={`rounded-full px-2.5 py-0.5 text-[11px] font-medium transition-colors ${
                selectedNodeFilter === "all"
                  ? "bg-zinc-900 dark:bg-zinc-100 text-white dark:text-zinc-900"
                  : "border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 text-zinc-600 dark:text-zinc-300 hover:border-indigo-300"
              }`}
            >
              全部节点
            </button>
            {sortedNodes.map((n) => (
              <button
                key={n.id}
                type="button"
                aria-pressed={selectedNodeFilter === n.id}
                onClick={() => setSelectedNodeFilter(n.id)}
                className={`rounded-full px-2.5 py-0.5 text-[11px] font-medium transition-colors ${
                  selectedNodeFilter === n.id
                    ? "bg-zinc-900 dark:bg-zinc-100 text-white dark:text-zinc-900"
                    : "border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 text-zinc-600 dark:text-zinc-300 hover:border-indigo-300"
                }`}
              >
                {n.name}
              </button>
            ))}
          </div>
        )}
      </div>

      {visibleNodes.map((node) => {
        const isOnline = node.status === "online";
        const slots = node.telemetry?.agy_slots ?? [];
        const slotMap = new Map<number, AGYSlotSummary>();
        for (const s of slots) {
          slotMap.set(s.slot, s);
        }

        const loggedInCount = slots.filter(
          (s) => s.slot >= 1 && isHealthyAGYSlot(s)
        ).length;
        const groupStats = getAvailableRotationGroups(slots);
        const nodeGroupNames = groupStats.map((g) => g.group);
        const isRefreshingAll = refreshingKey === `${node.id}:all`;
        const effectivePolicy = getEffectivePolicy(node.telemetry?.agy_policy);
        const policyDraft: NodePolicyDraft = policyDrafts[node.id] ?? {
          auto_quota_probe: effectivePolicy.auto_quota_probe,
          max_concurrent_active_slots: effectivePolicy.max_concurrent_active_slots,
        };
        const isSavingPolicy = savingPolicyNodeId === node.id;

        return (
          <div
            key={node.id}
            className="rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 shadow-sm overflow-hidden"
          >
            {/* Node Matrix Header */}
            <div className="flex flex-wrap items-center justify-between gap-3 border-b border-zinc-200 dark:border-zinc-800 bg-zinc-50/70 dark:bg-zinc-950/40 px-4 py-3">
              <div className="flex flex-wrap items-center gap-2.5 min-w-0">
                <StatusIndicator
                  status={isOnline ? "online" : "offline"}
                  label={isOnline ? "在线" : "离线"}
                />
                <h3 className="text-sm font-bold text-zinc-900 dark:text-zinc-100 truncate">
                  {node.name}
                </h3>
                <span className="rounded-full border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2 py-0.5 font-mono text-[11px] font-semibold text-zinc-700 dark:text-zinc-300">
                  {loggedInCount} / 10 可用
                </span>
                {node.telemetry?.os && (
                  <span className="text-[11px] font-mono text-zinc-400">
                    {node.telemetry.os}/{node.telemetry.arch}
                  </span>
                )}
                {groupStats.map((g) => (
                  <Tag
                    key={g.group}
                    size="sm"
                    tone="indigo"
                    label={`${g.group} (${g.loggedInCount}/${g.totalCount})`}
                  />
                ))}
              </div>

              <button
                type="button"
                disabled={!isOnline || refreshQuotaMutation.isPending}
                onClick={() => refreshQuotaMutation.mutate({ nodeId: node.id })}
                title={
                  isOnline
                    ? "刷新该节点健康账号额度（自动跳过已熔断/封禁槽位）"
                    : "节点离线时无法刷新"
                }
                className="inline-flex items-center gap-1.5 rounded-xl border border-indigo-200 dark:border-indigo-800/70 bg-indigo-50 dark:bg-indigo-950/40 px-3 py-1.5 text-xs font-semibold text-indigo-700 dark:text-indigo-300 hover:bg-indigo-100 dark:hover:bg-indigo-900/50 disabled:opacity-45 transition-colors"
              >
                <UiIcon
                  name="refresh"
                  size={13}
                  className={isRefreshingAll ? "animate-spin" : ""}
                />
                <span>{isRefreshingAll ? "刷新中..." : "刷新全部额度"}</span>
              </button>
            </div>

            {/* Anti-Ban & Quota Probe Policy Bar */}
            <div className="flex flex-wrap items-center justify-between gap-3 border-b border-zinc-100 dark:border-zinc-800/80 bg-zinc-50/40 dark:bg-zinc-950/25 px-4 py-2.5 text-xs">
              <div className="flex flex-wrap items-center gap-3">
                <span className="inline-flex items-center gap-1.5 font-semibold text-zinc-700 dark:text-zinc-200">
                  <UiIcon name="lock" size={13} className="text-indigo-500" />
                  <span>防风控与探测策略</span>
                </span>
                <ToggleSwitch
                  size="sm"
                  checked={policyDraft.auto_quota_probe}
                  disabled={!isOnline || isSavingPolicy}
                  label="后台自动探测额度"
                  onChange={(nextChecked) =>
                    setPolicyDrafts((prev) => ({
                      ...prev,
                      [node.id]: {
                        ...policyDraft,
                        auto_quota_probe: nextChecked,
                      },
                    }))
                  }
                />
                <label className="inline-flex items-center gap-1.5 text-[11px] text-zinc-600 dark:text-zinc-300">
                  <span>同时活跃槽位上限</span>
                  <input
                    type="number"
                    min={1}
                    max={10}
                    value={policyDraft.max_concurrent_active_slots}
                    disabled={!isOnline || isSavingPolicy}
                    aria-label="同时活跃槽位上限"
                    onChange={(e) => {
                      const raw = Number.parseInt(e.target.value, 10);
                      const clamped = Number.isNaN(raw)
                        ? 2
                        : Math.min(10, Math.max(1, raw));
                      setPolicyDrafts((prev) => ({
                        ...prev,
                        [node.id]: {
                          ...policyDraft,
                          max_concurrent_active_slots: clamped,
                        },
                      }));
                    }}
                    className="w-14 rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2 py-1 text-center font-mono text-[11px] text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none disabled:opacity-50"
                  />
                </label>
                <div className="flex flex-wrap items-center gap-2.5">
                  <label className="inline-flex items-center gap-1.5 text-[11px] text-zinc-600 dark:text-zinc-300">
                    <span>探测间隔 (min)</span>
                    <input
                      type="number"
                      min={1}
                      max={1440}
                      value={policyDraft.quota_probe_interval_minutes ?? effectivePolicy.quota_probe_interval_minutes}
                      disabled={!isOnline || isSavingPolicy}
                      aria-label="探测间隔 (min)"
                      onChange={(e) => {
                        const raw = Number.parseInt(e.target.value, 10);
                        const clamped = Number.isNaN(raw)
                          ? effectivePolicy.quota_probe_interval_minutes
                          : Math.min(1440, Math.max(1, raw));
                        setPolicyDrafts((prev) => ({
                          ...prev,
                          [node.id]: {
                            ...policyDraft,
                            quota_probe_interval_minutes: clamped,
                          },
                        }));
                      }}
                      className="w-16 rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2 py-1 text-center font-mono text-[11px] text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none disabled:opacity-50"
                    />
                  </label>
                  <label className="inline-flex items-center gap-1.5 text-[11px] text-zinc-600 dark:text-zinc-300">
                    <span>随机抖动 (sec)</span>
                    <input
                      type="number"
                      min={0}
                      max={120}
                      value={policyDraft.quota_probe_jitter_seconds ?? effectivePolicy.quota_probe_jitter_seconds}
                      disabled={!isOnline || isSavingPolicy}
                      aria-label="槽位随机抖动 (sec)"
                      onChange={(e) => {
                        const raw = Number.parseInt(e.target.value, 10);
                        const clamped = Number.isNaN(raw)
                          ? effectivePolicy.quota_probe_jitter_seconds
                          : Math.min(120, Math.max(0, raw));
                        setPolicyDrafts((prev) => ({
                          ...prev,
                          [node.id]: {
                            ...policyDraft,
                            quota_probe_jitter_seconds: clamped,
                          },
                        }));
                      }}
                      className="w-16 rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2 py-1 text-center font-mono text-[11px] text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none disabled:opacity-50"
                    />
                  </label>
                </div>
              </div>

              <button
                type="button"
                disabled={!isOnline || isSavingPolicy}
                onClick={() => {
                  const policy: AGYSetPolicyRequest = {
                    auto_quota_probe: policyDraft.auto_quota_probe,
                    max_concurrent_active_slots:
                      policyDraft.max_concurrent_active_slots,
                  };
                  if (policyDraft.quota_probe_interval_minutes !== undefined) {
                    policy.quota_probe_interval_minutes =
                      policyDraft.quota_probe_interval_minutes;
                  }
                  if (policyDraft.quota_probe_jitter_seconds !== undefined) {
                    policy.quota_probe_jitter_seconds =
                      policyDraft.quota_probe_jitter_seconds;
                  }
                  setPolicyMutation.mutate({
                    nodeId: node.id,
                    policy,
                  });
                }}
                className="inline-flex items-center gap-1.5 rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1 text-[11px] font-semibold text-zinc-700 dark:text-zinc-200 hover:border-indigo-400 hover:text-indigo-600 dark:hover:text-indigo-300 disabled:opacity-45"
              >
                {isSavingPolicy ? (
                  <UiIcon name="loader" size={11} className="animate-spin" />
                ) : (
                  <UiIcon name="check" size={11} />
                )}
                <span>保存策略</span>
              </button>
            </div>

            {/* Slots #0 (Default Host) & #1..#10 Matrix */}
            <div className="divide-y divide-zinc-100 dark:divide-zinc-800/80">
              {(() => {
                const filteredSlots = AGY_ALL_SLOTS.filter((slotNum) => {
                  const s = slotMap.get(slotNum);
                  if (slotFilter === "logged_in") {
                    return Boolean(s?.logged_in);
                  }
                  if (slotFilter === "abnormal") {
                    const qst = s?.quota?.status?.trim().toLowerCase() ?? "";
                    return (
                      (Boolean(s?.logged_in) && !isHealthyAGYSlot(s)) ||
                      qst === "ineligible" ||
                      qst === "unsupported_region" ||
                      qst === "auth_failed" ||
                      qst === "unauthorized" ||
                      qst === "error"
                    );
                  }
                  return true;
                });
                if (filteredSlots.length === 0) {
                  return (
                    <div className="px-4 py-6 text-center text-xs text-zinc-400">
                      当前筛选条件下暂无匹配的槽位
                    </div>
                  );
                }
                return filteredSlots.map((slotNum) => {
                  const slotRefreshKey = `${node.id}:${slotNum}`;
                  return (
                    <AGYSlotRow
                      key={slotNum}
                      node={node}
                      slotNum={slotNum}
                      slot={slotMap.get(slotNum)}
                      isOnline={isOnline}
                      nodeGroupNames={nodeGroupNames}
                      isSlotRefreshing={
                        refreshingKey === slotRefreshKey || isRefreshingAll
                      }
                      refreshQuotaPending={refreshQuotaMutation.isPending}
                      isGroupUpdating={updatingGroupKey === slotRefreshKey}
                      isLoggingOut={loggingOutKey === slotRefreshKey}
                      logoutPending={logoutMutation.isPending}
                      copiedKey={copiedKey}
                      onChangeGroup={(nodeId, slot, nextGroup) =>
                        setGroupMutation.mutate({ nodeId, slot, group: nextGroup })
                      }
                      onRefreshQuota={(nodeId, slot) =>
                        refreshQuotaMutation.mutate({ nodeId, slot })
                      }
                      onOpenSlotConfig={openSlotConfigModal}
                      onStartWebLogin={(targetNode, slot) =>
                        void startWebLogin(targetNode, slot)
                      }
                      onRequestLogout={setConfirmLogoutTarget}
                      onCopyCommand={handleCopy}
                    />
                  );
                });
              })()}
            </div>
          </div>
        );
      })}

      {/* Interactive AGY Web OAuth Modal */}
      {loginModal && (
        <AGYLoginModal
          modal={loginModal}
          copiedKey={copiedKey}
          onCodeInputChange={(val) =>
            setLoginModal((prev) =>
              prev ? { ...prev, codeInput: val, submitError: null } : prev
            )
          }
          onSubmitCode={() => void submitLoginResponse()}
          onCopyCommand={handleCopy}
          onClose={() => void handleCancelOrCloseLoginModal()}
        />
      )}

      {/* AGY Slot Auth & Proxy Config Modal */}
      {slotConfigModal && (
        <AGYSlotConfigModal
          modal={slotConfigModal}
          isSaving={setSlotConfigMutation.isPending}
          onUpdate={(updater) =>
            setSlotConfigModal((prev) => (prev ? updater(prev) : prev))
          }
          onSave={handleSaveSlotConfig}
          onClose={() => setSlotConfigModal(null)}
        />
      )}

      <ConfirmDialog
        isOpen={Boolean(confirmLogoutTarget)}
        tone="danger"
        title={
          confirmLogoutTarget
            ? `确认登出 Slot #${confirmLogoutTarget.slot}`
            : "确认登出槽位"
        }
        description={
          confirmLogoutTarget
            ? `确定要登出节点「${confirmLogoutTarget.nodeName}」的 Slot #${confirmLogoutTarget.slot}${
                confirmLogoutTarget.accountHint
                  ? ` (${confirmLogoutTarget.accountHint})`
                  : ""
              } 吗？登出后需重新授权才能继续使用该槽位。`
            : ""
        }
        confirmText="确认登出"
        cancelText="取消"
        loading={logoutMutation.isPending}
        onCancel={() => setConfirmLogoutTarget(null)}
        onConfirm={() => {
          if (!confirmLogoutTarget) return;
          logoutMutation.mutate({
            nodeId: confirmLogoutTarget.nodeId,
            slot: confirmLogoutTarget.slot,
          });
        }}
      />
    </div>
  );
};

export default AGYControlMatrix;
