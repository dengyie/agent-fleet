import React, { useEffect, useMemo, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import { subscribeAGYLoginEvents } from "../../api/sse";
import type {
  AGYPolicySummary,
  AGYQuotaBucket,
  AGYSetPolicyRequest,
  AGYSetSlotConfigRequest,
  AGYSlotSummary,
  NodeRecord,
} from "../../api/types";
import { copyToClipboard } from "../../utils/clipboard";
import { formatRelativeTime } from "../../utils/format";
import { ConfirmDialog } from "../ui/ConfirmDialog";
import { StatusIndicator } from "../ui/StatusIndicator";
import { Tag } from "../ui/Tag";
import { ToggleSwitch } from "../ui/ToggleSwitch";
import { UiIcon } from "../ui/UiIcon";
import {
  AGY_ALL_SLOTS,
  PRESET_ROTATION_GROUPS,
  formatResetCountdown,
  getAvailableRotationGroups,
  getBucketPct,
  getSlotStatus,
  isHealthyAGYSlot,
  isTOSDisabledSlot,
  isValidationRequiredSlot,
  quotaBarColorClass,
  quotaTextColorClass,
} from "./agyUtils";

export interface AGYControlMatrixProps {
  nodes: NodeRecord[];
}

interface QuotaMiniBarProps {
  label: string;
  bucket?: AGYQuotaBucket;
}

const QuotaMiniBar: React.FC<QuotaMiniBarProps> = ({ label, bucket }) => {
  const pct = getBucketPct(bucket);
  const countdown = formatResetCountdown(bucket?.reset_time);

  return (
    <div
      className="space-y-1 min-w-0"
      title={
        bucket?.description ||
        (pct !== null
          ? `${label}: ${pct}%${countdown ? ` · 重置倒计时 ${countdown}` : ""}`
          : `${label}: 暂无额度数据`)
      }
    >
      <div className="flex items-center justify-between gap-1 text-[10.5px] leading-none">
        <span className="text-zinc-500 dark:text-zinc-400 truncate">{label}</span>
        <span className="flex items-center gap-1 shrink-0 font-mono tabular-nums">
          {countdown && (
            <span className="text-[9.5px] text-zinc-400 dark:text-zinc-500">
              {countdown}
            </span>
          )}
          <span
            className={
              pct !== null
                ? `font-semibold ${quotaTextColorClass(pct)}`
                : "text-zinc-400 dark:text-zinc-600"
            }
          >
            {pct !== null ? `${pct}%` : "--"}
          </span>
        </span>
      </div>
      <div className="h-1.5 w-full overflow-hidden rounded-full bg-zinc-100 dark:bg-zinc-800">
        <div
          className={`h-full rounded-full transition-all duration-300 ${
            pct !== null ? quotaBarColorClass(pct) : "bg-transparent"
          }`}
          style={{ width: `${pct ?? 0}%` }}
        />
      </div>
    </div>
  );
};

interface RotationGroupEditorProps {
  currentGroup: string;
  extraGroups: string[];
  disabled: boolean;
  isUpdating: boolean;
  onChangeGroup: (nextGroup: string) => void;
}

const RotationGroupEditor: React.FC<RotationGroupEditorProps> = ({
  currentGroup,
  extraGroups,
  disabled,
  isUpdating,
  onChangeGroup,
}) => {
  const [editingCustom, setEditingCustom] = useState(false);
  const [customDraft, setCustomDraft] = useState(currentGroup);

  const allOptions = useMemo(() => {
    const set = new Set<string>(PRESET_ROTATION_GROUPS);
    for (const g of extraGroups) {
      if (g.trim()) set.add(g.trim());
    }
    if (currentGroup.trim()) set.add(currentGroup.trim());
    return Array.from(set);
  }, [extraGroups, currentGroup]);

  const commitCustom = () => {
    const trimmed = customDraft.trim();
    setEditingCustom(false);
    if (trimmed !== currentGroup) {
      onChangeGroup(trimmed);
    }
  };

  if (editingCustom) {
    return (
      <div className="flex items-center gap-1">
        <input
          type="text"
          value={customDraft}
          onChange={(e) => setCustomDraft(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") {
              e.preventDefault();
              commitCustom();
            } else if (e.key === "Escape") {
              setEditingCustom(false);
              setCustomDraft(currentGroup);
            }
          }}
          placeholder="输入分组名..."
          autoFocus
          disabled={disabled || isUpdating}
          className="w-24 rounded-lg border border-indigo-400 bg-white dark:bg-zinc-950 px-2 py-1 text-[11px] text-zinc-900 dark:text-zinc-100 focus:outline-none"
        />
        <button
          type="button"
          onClick={commitCustom}
          disabled={disabled || isUpdating}
          title="保存分组"
          className="rounded-lg bg-indigo-600 hover:bg-indigo-500 p-1 text-white disabled:opacity-50"
        >
          <UiIcon name="check" size={12} />
        </button>
        <button
          type="button"
          onClick={() => {
            setEditingCustom(false);
            setCustomDraft(currentGroup);
          }}
          title="取消"
          className="rounded-lg border border-zinc-200 dark:border-zinc-700 p-1 text-zinc-500 hover:bg-zinc-100 dark:hover:bg-zinc-800"
        >
          <UiIcon name="x" size={12} />
        </button>
      </div>
    );
  }

  return (
    <div className="flex items-center gap-1.5">
      <select
        value={currentGroup}
        disabled={disabled || isUpdating}
        aria-label="轮换分组"
        onChange={(e) => {
          const val = e.target.value;
          if (val === "__custom__") {
            setCustomDraft(currentGroup);
            setEditingCustom(true);
            return;
          }
          onChangeGroup(val);
        }}
        className={`rounded-lg border px-2 py-1 text-[11px] font-medium focus:border-indigo-500 focus:outline-none disabled:opacity-50 ${
          currentGroup
            ? "border-indigo-200 dark:border-indigo-800/70 bg-indigo-50/70 dark:bg-indigo-950/40 text-indigo-700 dark:text-indigo-300"
            : "border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 text-zinc-500 dark:text-zinc-400"
        }`}
      >
        <option value="">不轮换</option>
        {allOptions.map((g) => (
          <option key={g} value={g}>
            {g}
          </option>
        ))}
        <option value="__custom__">自定义分组...</option>
      </select>
      {isUpdating && (
        <UiIcon name="loader" size={12} className="animate-spin text-indigo-500 shrink-0" />
      )}
    </div>
  );
};

interface LoginModalState {
  nodeId: string;
  nodeName: string;
  slot: number;
  sessionToken: string | null;
  status: "starting" | "url_ready" | "verifying" | "completed" | "error" | "cancelled";
  mode?: "code" | "loopback" | string;
  url?: string;
  email?: string;
  message?: string;
  codeInput: string;
  submitError?: string | null;
  remainingSec: number;
}

interface SlotConfigModalState {
  nodeId: string;
  nodeName: string;
  slot: number;
  authMethod: string;
  apiKey: string;
  clearApiKey: boolean;
  hasExistingApiKey: boolean;
  gcpProject: string;
  gcpLocation: string;
  proxyUrl: string;
  clearProxy: boolean;
  existingProxyRedacted: string;
  submitError: string | null;
}

const AUTH_METHOD_OPTIONS = [
  { value: "oauth-personal", label: "oauth-personal (Google 个人 OAuth)" },
  { value: "oauth-business", label: "oauth-business (Google 企业 OAuth)" },
  { value: "gemini-api-key", label: "gemini-api-key (Gemini API Key)" },
  { value: "agent-platform", label: "agent-platform (Vertex / GCP)" },
] as const;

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

function isSafeHttpUrl(raw?: string): boolean {
  if (!raw) return false;
  return /^https?:\/\//i.test(raw.trim());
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
    void copyToClipboard(command);
    setCopiedKey(key);
    setTimeout(() => {
      setCopiedKey((prev) => (prev === key ? null : prev));
    }, 1600);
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
                const isDefaultHostSlot = slotNum === 0;
                const slot = slotMap.get(slotNum);
                const status = getSlotStatus(slot);
                const quota = slot?.quota;
                const currentGroup = slot?.rotation_group?.trim() ?? "";
                const slotRefreshKey = `${node.id}:${slotNum}`;
                const isSlotRefreshing =
                  refreshingKey === slotRefreshKey || isRefreshingAll;
                const isGroupUpdating = updatingGroupKey === slotRefreshKey;
                const useCmd = `agf agy -${slotNum}`;
                const loginCmd = `agf agy login -${slotNum}`;
                const useCopyKey = `${slotRefreshKey}:use`;
                const loginCopyKey = `${slotRefreshKey}:login`;

                return (
                  <div
                    key={slotNum}
                    className={`grid grid-cols-1 lg:grid-cols-12 gap-3 px-4 py-3 items-center transition-colors ${
                      slot?.logged_in
                        ? "bg-white dark:bg-zinc-900 hover:bg-zinc-50/70 dark:hover:bg-zinc-800/30"
                        : "bg-zinc-50/40 dark:bg-zinc-950/20"
                    }`}
                  >
                    {/* Column 1: Slot # + Status + Account + Tier (lg:col-span-3) */}
                    <div className="lg:col-span-3 flex items-start gap-2.5 min-w-0">
                      <span
                        className={`mt-0.5 inline-flex h-6 w-8 shrink-0 items-center justify-center rounded-lg border font-mono text-[11px] font-bold ${
                          status.tone === "emerald"
                            ? "border-emerald-300 dark:border-emerald-800 bg-emerald-50 dark:bg-emerald-950/50 text-emerald-700 dark:text-emerald-300"
                            : status.tone === "amber"
                              ? "border-amber-300 dark:border-amber-800 bg-amber-50 dark:bg-amber-950/50 text-amber-700 dark:text-amber-300"
                              : status.tone === "rose"
                                ? "border-rose-300 dark:border-rose-800 bg-rose-50 dark:bg-rose-950/50 text-rose-700 dark:text-rose-300"
                                : "border-zinc-200 dark:border-zinc-800 bg-zinc-100 dark:bg-zinc-800/60 text-zinc-500"
                        }`}
                      >
                        #{slotNum}
                      </span>

                      <div className="min-w-0 flex-1 space-y-0.5">
                        <div className="flex flex-wrap items-center gap-1.5">
                          {isDefaultHostSlot && (
                            <Tag size="sm" tone="neutral" label="默认本机" />
                          )}
                          <span className="inline-flex items-center gap-1 text-[11px] font-medium">
                            <span
                              className={`h-2 w-2 rounded-full shrink-0 ${status.dotClass}`}
                            />
                            <span className={status.textClass}>{status.label}</span>
                          </span>
                          {isTOSDisabledSlot(slot) && (
                            <a
                              href="https://antigravity.google.com/appeal"
                              target="_blank"
                              rel="noopener noreferrer"
                              title="Google ToS 申诉审核通常需 48–72 小时，通过后请登出重登"
                              className="inline-flex items-center gap-0.5 rounded px-1.5 py-0.5 text-[10px] font-medium text-rose-700 dark:text-rose-300 bg-rose-50 dark:bg-rose-950/40 border border-rose-200 dark:border-rose-800/70 hover:bg-rose-100 dark:hover:bg-rose-900/50 transition-colors"
                            >
                              <span>前往申诉</span>
                              <UiIcon name="external-link" size={9} />
                            </a>
                          )}
                          {isValidationRequiredSlot(slot) && (
                            <span className="text-[10px] font-medium text-amber-600 dark:text-amber-400">
                              验证后点刷新
                            </span>
                          )}

                          {quota?.tier_name && (
                            <Tag
                              size="sm"
                              tone={
                                quota.tier_name.toLowerCase().includes("pro") ||
                                quota.tier_name.toLowerCase().includes("ultra")
                                  ? "indigo"
                                  : "sky"
                              }
                              label={quota.tier_name}
                            />
                          )}
                        </div>

                        <div
                          className="truncate font-mono text-[11px] text-zinc-800 dark:text-zinc-200"
                          title={
                            slot?.account_hint ||
                            slot?.gemini_dir ||
                            slot?.home_dir ||
                            undefined
                          }
                        >
                          {isDefaultHostSlot
                            ? slot?.account_hint ||
                              slot?.gemini_dir ||
                              "默认本机 ~/.gemini"
                            : slot?.logged_in
                              ? slot.account_hint || "已绑定原生账号"
                              : "未登录账号"}
                        </div>

                        {quota?.message && (
                          <div
                            className={`truncate text-[10px] ${
                              status.tone === "rose"
                                ? "text-rose-600 dark:text-rose-400"
                                : "text-amber-600 dark:text-amber-400"
                            }`}
                            title={quota.message}
                          >
                            {quota.message}
                          </div>
                        )}

                        {!isDefaultHostSlot &&
                          (slot?.auth_method ||
                            slot?.has_api_key ||
                            slot?.proxy_configured ||
                            slot?.proxy_redacted) && (
                            <div className="flex flex-wrap items-center gap-1 pt-0.5">
                              {slot.auth_method && (
                                <Tag size="sm" tone="sky" label={slot.auth_method} />
                              )}
                              {slot.has_api_key && (
                                <Tag size="sm" tone="emerald" label="API Key 已配置" />
                              )}
                              {(slot.proxy_configured || slot.proxy_redacted) && (
                                <Tag
                                  size="sm"
                                  tone="indigo"
                                  label={slot.proxy_redacted || "代理已配置"}
                                />
                              )}
                            </div>
                          )}
                      </div>
                    </div>

                    {/* Column 2: Rotation Group Selector (lg:col-span-2) */}
                    <div className="lg:col-span-2 flex flex-col gap-1">
                      <span className="text-[10px] font-medium text-zinc-400 lg:hidden">
                        轮换分组
                      </span>
                      {isDefaultHostSlot ? (
                        <span className="text-[11px] text-zinc-400 dark:text-zinc-500">
                          ~/.gemini（不参与轮换）
                        </span>
                      ) : (
                        <RotationGroupEditor
                          currentGroup={currentGroup}
                          extraGroups={nodeGroupNames}
                          disabled={!isOnline}
                          isUpdating={isGroupUpdating}
                          onChangeGroup={(nextGroup) =>
                            setGroupMutation.mutate({
                              nodeId: node.id,
                              slot: slotNum,
                              group: nextGroup,
                            })
                          }
                        />
                      )}
                    </div>

                    {/* Column 3: 4 Quota Progress Bars (lg:col-span-4) */}
                    <div className="lg:col-span-4 grid grid-cols-2 gap-x-3 gap-y-2">
                      <QuotaMiniBar label="Gemini 5h" bucket={quota?.gemini_5h} />
                      <QuotaMiniBar label="Gemini 周" bucket={quota?.gemini_weekly} />
                      <QuotaMiniBar label="Claude 5h" bucket={quota?.claude_5h} />
                      <QuotaMiniBar label="Claude 周" bucket={quota?.claude_weekly} />
                    </div>

                    {/* Column 4: Per-slot refresh + OAuth Web Login + Copy CLI commands (lg:col-span-3) */}
                    <div className="lg:col-span-3 flex flex-wrap items-center lg:justify-end gap-1.5">
                      {quota?.updated_at && (
                        <span
                          className="text-[10px] text-zinc-400 mr-1 hidden xl:inline"
                          title={`额度更新时间: ${quota.updated_at}`}
                        >
                          {formatRelativeTime(quota.updated_at)}
                        </span>
                      )}

                      <button
                        type="button"
                        disabled={!isOnline || refreshQuotaMutation.isPending}
                        onClick={() =>
                          refreshQuotaMutation.mutate({
                            nodeId: node.id,
                            slot: slotNum,
                          })
                        }
                        title={`刷新 Slot #${slotNum} 额度`}
                        className="inline-flex items-center gap-1 rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2 py-1 text-[11px] font-medium text-zinc-700 dark:text-zinc-300 hover:bg-zinc-100 dark:hover:bg-zinc-800 disabled:opacity-40"
                      >
                        <UiIcon
                          name="refresh"
                          size={11}
                          className={isSlotRefreshing ? "animate-spin text-indigo-500" : ""}
                        />
                        <span>刷新</span>
                      </button>

                      {!isDefaultHostSlot && (
                        <>
                          <button
                            type="button"
                            disabled={!isOnline}
                            onClick={() => openSlotConfigModal(node, slotNum, slot)}
                            title={`配置 Slot #${slotNum} 认证方式与出口代理`}
                            className="inline-flex items-center gap-1 rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2 py-1 text-[11px] font-medium text-zinc-700 dark:text-zinc-300 hover:border-indigo-400 hover:text-indigo-600 dark:hover:text-indigo-300 disabled:opacity-40"
                          >
                            <UiIcon name="sliders" size={11} />
                            <span>认证与代理</span>
                          </button>

                          <button
                            type="button"
                            disabled={!isOnline}
                            onClick={() => void startWebLogin(node, slotNum)}
                            title={
                              isOnline
                                ? `为 Slot #${slotNum} 发起 Google 网页授权登录`
                                : "节点离线时无法发起网页授权登录"
                            }
                            className="inline-flex items-center gap-1 rounded-lg border border-indigo-200 dark:border-indigo-800/70 bg-indigo-50/70 dark:bg-indigo-950/40 px-2 py-1 text-[11px] font-medium text-indigo-700 dark:text-indigo-300 hover:bg-indigo-100 dark:hover:bg-indigo-900/50 disabled:opacity-40"
                          >
                            <UiIcon name="globe" size={11} />
                            <span>网页授权登录</span>
                          </button>

                          {slot?.logged_in && (
                            <button
                              type="button"
                              disabled={!isOnline || logoutMutation.isPending}
                              onClick={() =>
                                setConfirmLogoutTarget({
                                  nodeId: node.id,
                                  nodeName: node.name,
                                  slot: slotNum,
                                  accountHint: slot.account_hint,
                                })
                              }
                              title={`登出 Slot #${slotNum} 账号`}
                              className="inline-flex items-center gap-1 rounded-lg border border-rose-200 dark:border-rose-800/60 bg-rose-50/70 dark:bg-rose-950/30 px-2 py-1 text-[11px] font-medium text-rose-700 dark:text-rose-300 hover:bg-rose-100 dark:hover:bg-rose-900/40 disabled:opacity-40"
                            >
                              <UiIcon name="circle-x" size={11} />
                              <span>{loggingOutKey === slotRefreshKey ? "登出中..." : "登出"}</span>
                            </button>
                          )}

                          <button
                            type="button"
                            onClick={() => handleCopy(useCopyKey, useCmd)}
                            title={`复制启动命令: ${useCmd}`}
                            className="inline-flex items-center gap-1 rounded-lg border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-2 py-1 font-mono text-[10.5px] text-zinc-700 dark:text-zinc-300 hover:border-indigo-300 hover:text-indigo-600 dark:hover:text-indigo-400"
                          >
                            <UiIcon
                              name={copiedKey === useCopyKey ? "check" : "copy"}
                              size={10}
                              className={copiedKey === useCopyKey ? "text-emerald-500" : ""}
                            />
                            <span>{copiedKey === useCopyKey ? "已复制" : useCmd}</span>
                          </button>

                          <button
                            type="button"
                            onClick={() => handleCopy(loginCopyKey, loginCmd)}
                            title={`复制 CLI 登录命令: ${loginCmd}`}
                            className="inline-flex items-center gap-1 rounded-lg border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-2 py-1 font-mono text-[10.5px] text-zinc-500 dark:text-zinc-400 hover:border-indigo-300 hover:text-indigo-600 dark:hover:text-indigo-400"
                          >
                            <UiIcon
                              name={copiedKey === loginCopyKey ? "check" : "terminal"}
                              size={10}
                              className={copiedKey === loginCopyKey ? "text-emerald-500" : ""}
                            />
                            <span>{copiedKey === loginCopyKey ? "已复制" : `login -${slotNum}`}</span>
                          </button>
                        </>
                      )}
                    </div>
                  </div>
                );
              });
              })()}
            </div>
          </div>
        );
      })}

      {/* Interactive AGY Web OAuth Modal */}
      {loginModal && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/45 backdrop-blur-xs p-4"
          onClick={() => void handleCancelOrCloseLoginModal()}
          role="dialog"
          aria-modal="true"
          aria-label="AGY 网页授权登录"
        >
          <div
            className="w-full max-w-md rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-6 shadow-2xl space-y-4"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2.5">
                <div className="rounded-xl bg-indigo-50 dark:bg-indigo-950/50 p-2 text-indigo-600 dark:text-indigo-400">
                  <UiIcon name="globe" size={18} />
                </div>
                <div>
                  <h2 className="text-sm font-bold text-zinc-900 dark:text-zinc-100">
                    AGY Slot #{loginModal.slot} 网页授权登录
                  </h2>
                  <p className="text-[11px] text-zinc-500 dark:text-zinc-400">
                    节点：{loginModal.nodeName}
                  </p>
                </div>
              </div>
              <button
                type="button"
                onClick={() => void handleCancelOrCloseLoginModal()}
                aria-label="关闭弹窗"
                className="rounded-lg p-1.5 text-zinc-400 hover:bg-zinc-100 dark:hover:bg-zinc-800 hover:text-zinc-700"
              >
                <UiIcon name="x" size={16} />
              </button>
            </div>

            {loginModal.status === "starting" && (
              <div className="flex items-center gap-3 rounded-xl border border-zinc-200 dark:border-zinc-800 bg-zinc-50 dark:bg-zinc-950/50 p-4 text-xs text-zinc-600 dark:text-zinc-300">
                <UiIcon name="loader" size={16} className="animate-spin text-indigo-500 shrink-0" />
                <span>正在向节点请求 Google OAuth 授权链接，请稍候...</span>
              </div>
            )}

            {loginModal.status === "url_ready" && (
              <div className="space-y-3 rounded-xl border border-indigo-200 dark:border-indigo-900/60 bg-indigo-50/60 dark:bg-indigo-950/20 p-4">
                <div className="flex items-center justify-between text-xs">
                  <span className="font-semibold text-indigo-800 dark:text-indigo-300">
                    请点击下方链接完成 Google 账号授权
                  </span>
                  <span className="font-mono text-[11px] font-semibold text-amber-600 dark:text-amber-400">
                    {loginModal.remainingSec}s
                  </span>
                </div>

                {isSafeHttpUrl(loginModal.url) ? (
                  <a
                    href={loginModal.url}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="flex items-center justify-center gap-2 w-full rounded-xl bg-indigo-600 hover:bg-indigo-500 px-4 py-2.5 text-xs font-semibold text-white transition-colors"
                  >
                    <UiIcon name="external-link" size={14} />
                    <span>打开 Google OAuth 授权页面</span>
                  </a>
                ) : (
                  <div className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700">
                    收到无效的授权链接格式
                  </div>
                )}

                {loginModal.url && (
                  <div className="break-all rounded-lg bg-white/80 dark:bg-zinc-950/80 border border-zinc-200 dark:border-zinc-800 px-2.5 py-2 font-mono text-[10.5px] text-zinc-500 dark:text-zinc-400">
                    {loginModal.url}
                  </div>
                )}

                <form
                  onSubmit={(e) => {
                    e.preventDefault();
                    void submitLoginResponse();
                  }}
                  className="space-y-2 pt-1"
                >
                  <label className="block text-[11px] font-medium text-zinc-700 dark:text-zinc-300">
                    {loginModal.mode === "loopback"
                      ? "若是远程设备，请粘贴跳转后的完整回调 URL："
                      : "登录完成后，请粘贴 Antigravity 页面显示的授权码或完整 URL："}
                  </label>
                  <div className="flex items-center gap-2">
                    <input
                      type="text"
                      value={loginModal.codeInput}
                      onChange={(e) =>
                        setLoginModal((prev) =>
                          prev ? { ...prev, codeInput: e.target.value, submitError: null } : prev
                        )
                      }
                      placeholder={
                        loginModal.mode === "loopback"
                          ? "http://127.0.0.1:.../..."
                          : "粘贴授权码或 https://antigravity.google/oauth-callback?..."
                      }
                      className="flex-1 min-w-0 rounded-xl border border-zinc-300 dark:border-zinc-700 bg-white dark:bg-zinc-950 px-3 py-2 font-mono text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
                    />
                    <button
                      type="submit"
                      disabled={!loginModal.sessionToken || !loginModal.codeInput.trim()}
                      className="shrink-0 rounded-xl bg-emerald-600 hover:bg-emerald-500 px-3.5 py-2 text-xs font-semibold text-white disabled:opacity-45 transition-colors"
                    >
                      提交
                    </button>
                  </div>
                  {loginModal.submitError && (
                    <p className="text-[11px] text-rose-600 dark:text-rose-400">
                      {loginModal.submitError}
                    </p>
                  )}
                </form>

                <p className="text-[11px] text-zinc-500 dark:text-zinc-400">
                  {loginModal.mode === "loopback"
                    ? "同机浏览器授权后将自动回传；远程设备可粘贴回调 URL 完成登录。"
                    : "提交授权码后节点将完成凭证落盘并通过 SSE 自动刷新槽位状态。"}
                </p>
              </div>
            )}

            {loginModal.status === "verifying" && (
              <div className="flex items-center gap-3 rounded-xl border border-indigo-200 dark:border-indigo-800 bg-indigo-50/50 dark:bg-indigo-950/30 p-4 text-xs text-indigo-700 dark:text-indigo-300">
                <UiIcon name="loader" size={16} className="animate-spin text-indigo-500 shrink-0" />
                <span>已提交授权码，正在验证 Google 账号并刷新槽位额度...</span>
              </div>
            )}

            {loginModal.status === "completed" && (
              <div className="space-y-2 rounded-xl border border-emerald-200 dark:border-emerald-800/60 bg-emerald-50 dark:bg-emerald-950/30 p-4 text-xs text-emerald-700 dark:text-emerald-300">
                <div className="flex items-center gap-2 font-semibold">
                  <UiIcon name="check-circle" size={16} />
                  <span>授权登录已完成</span>
                </div>
                {loginModal.email && (
                  <p className="font-mono text-[11px]">
                    绑定账号：{loginModal.email}
                  </p>
                )}
              </div>
            )}

            {(loginModal.status === "error" || loginModal.status === "cancelled") && (
              <div className="space-y-2 rounded-xl border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 p-4 text-xs text-rose-700 dark:text-rose-300">
                <div className="flex items-center gap-2 font-semibold">
                  <UiIcon name="alert-triangle" size={16} />
                  <span>
                    {loginModal.status === "cancelled" ? "授权已取消" : "授权失败"}
                  </span>
                </div>
                {loginModal.message && (
                  <p className="font-mono text-[11px] break-words">
                    {loginModal.message}
                  </p>
                )}
              </div>
            )}

            <div className="flex items-center justify-between gap-2 pt-2 border-t border-zinc-100 dark:border-zinc-800">
              <button
                type="button"
                onClick={() => handleCopy(`modal-login-${loginModal.slot}`, `agf agy login -${loginModal.slot}`)}
                className="inline-flex items-center gap-1 rounded-lg border border-zinc-200 dark:border-zinc-700 px-2.5 py-1.5 font-mono text-[11px] text-zinc-600 dark:text-zinc-300 hover:bg-zinc-50 dark:hover:bg-zinc-800"
              >
                <UiIcon
                  name={copiedKey === `modal-login-${loginModal.slot}` ? "check" : "terminal"}
                  size={12}
                />
                <span>
                  {copiedKey === `modal-login-${loginModal.slot}`
                    ? "已复制 CLI 命令"
                    : `CLI 兜底: agf agy login -${loginModal.slot}`}
                </span>
              </button>

              <button
                type="button"
                onClick={() => void handleCancelOrCloseLoginModal()}
                className="rounded-xl border border-zinc-200 dark:border-zinc-700 px-3.5 py-1.5 text-xs font-medium text-zinc-700 dark:text-zinc-200 hover:bg-zinc-100 dark:hover:bg-zinc-800"
              >
                {loginModal.status === "completed" ||
                loginModal.status === "error" ||
                loginModal.status === "cancelled"
                  ? "完成"
                  : "取消授权"}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* AGY Slot Auth & Proxy Config Modal */}
      {slotConfigModal && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/45 backdrop-blur-xs p-4"
          onClick={() => setSlotConfigModal(null)}
          role="dialog"
          aria-modal="true"
          aria-label="AGY 槽位认证与代理配置"
        >
          <div
            className="w-full max-w-md rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-6 shadow-2xl space-y-4"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2.5">
                <div className="rounded-xl bg-indigo-50 dark:bg-indigo-950/50 p-2 text-indigo-600 dark:text-indigo-400">
                  <UiIcon name="sliders" size={18} />
                </div>
                <div>
                  <h2 className="text-sm font-bold text-zinc-900 dark:text-zinc-100">
                    Slot #{slotConfigModal.slot} 认证与代理配置
                  </h2>
                  <p className="text-[11px] text-zinc-500 dark:text-zinc-400">
                    节点：{slotConfigModal.nodeName}
                  </p>
                </div>
              </div>
              <button
                type="button"
                onClick={() => setSlotConfigModal(null)}
                aria-label="关闭认证与代理弹窗"
                className="rounded-lg p-1.5 text-zinc-400 hover:bg-zinc-100 dark:hover:bg-zinc-800 hover:text-zinc-700"
              >
                <UiIcon name="x" size={16} />
              </button>
            </div>

            {slotConfigModal.submitError && (
              <div className="rounded-xl border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 px-3 py-2 text-xs text-rose-700 dark:text-rose-300">
                {slotConfigModal.submitError}
              </div>
            )}

            <div className="space-y-3">
              <div>
                <label className="block text-[11px] font-medium text-zinc-600 dark:text-zinc-400 mb-1">
                  认证方式 (auth_method)
                </label>
                <select
                  aria-label="认证方式"
                  value={slotConfigModal.authMethod}
                  onChange={(e) =>
                    setSlotConfigModal((prev) =>
                      prev ? { ...prev, authMethod: e.target.value } : prev
                    )
                  }
                  className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-2 text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
                >
                  {AUTH_METHOD_OPTIONS.map((opt) => (
                    <option key={opt.value} value={opt.value}>
                      {opt.label}
                    </option>
                  ))}
                </select>
              </div>

              <div>
                <div className="flex items-center justify-between gap-2 mb-1">
                  <label className="text-[11px] font-medium text-zinc-600 dark:text-zinc-400">
                    API Key（只写不回显）
                  </label>
                  {slotConfigModal.hasExistingApiKey && (
                    <Tag size="sm" tone="emerald" label="已配置" />
                  )}
                </div>
                <input
                  type="password"
                  autoComplete="new-password"
                  value={slotConfigModal.apiKey}
                  disabled={slotConfigModal.clearApiKey}
                  onChange={(e) =>
                    setSlotConfigModal((prev) =>
                      prev ? { ...prev, apiKey: e.target.value } : prev
                    )
                  }
                  placeholder={
                    slotConfigModal.hasExistingApiKey
                      ? "已配置密钥，留空保持不变或输入新密钥"
                      : "输入 Gemini / Platform API Key"
                  }
                  className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-2 font-mono text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none disabled:opacity-50"
                />
                {slotConfigModal.hasExistingApiKey && (
                  <label className="mt-1.5 inline-flex items-center gap-2 text-[11px] text-rose-600 dark:text-rose-400 cursor-pointer">
                    <input
                      type="checkbox"
                      checked={slotConfigModal.clearApiKey}
                      onChange={(e) =>
                        setSlotConfigModal((prev) =>
                          prev
                            ? {
                                ...prev,
                                clearApiKey: e.target.checked,
                                apiKey: e.target.checked ? "" : prev.apiKey,
                              }
                            : prev
                        )
                      }
                      className="h-3.5 w-3.5 rounded border-zinc-300 text-rose-600"
                    />
                    <span>清除 API Key</span>
                  </label>
                )}
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                <div>
                  <label className="block text-[11px] font-medium text-zinc-600 dark:text-zinc-400 mb-1">
                    GCP Project
                  </label>
                  <input
                    type="text"
                    value={slotConfigModal.gcpProject}
                    onChange={(e) =>
                      setSlotConfigModal((prev) =>
                        prev ? { ...prev, gcpProject: e.target.value } : prev
                      )
                    }
                    placeholder="my-gcp-project"
                    className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-2 font-mono text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
                  />
                </div>
                <div>
                  <label className="block text-[11px] font-medium text-zinc-600 dark:text-zinc-400 mb-1">
                    GCP Location
                  </label>
                  <input
                    type="text"
                    value={slotConfigModal.gcpLocation}
                    onChange={(e) =>
                      setSlotConfigModal((prev) =>
                        prev ? { ...prev, gcpLocation: e.target.value } : prev
                      )
                    }
                    placeholder="us-central1"
                    className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-2 font-mono text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
                  />
                </div>
              </div>

              <div>
                <div className="flex items-center justify-between gap-2 mb-1">
                  <label className="text-[11px] font-medium text-zinc-600 dark:text-zinc-400">
                    出口代理 Proxy URL (可选)
                  </label>
                  {slotConfigModal.existingProxyRedacted && (
                    <Tag
                      size="sm"
                      tone="indigo"
                      label={slotConfigModal.existingProxyRedacted}
                    />
                  )}
                </div>
                <input
                  type="text"
                  value={slotConfigModal.proxyUrl}
                  disabled={slotConfigModal.clearProxy}
                  onChange={(e) =>
                    setSlotConfigModal((prev) =>
                      prev ? { ...prev, proxyUrl: e.target.value } : prev
                    )
                  }
                  placeholder="http://127.0.0.1:7890"
                  className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-2 font-mono text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none disabled:opacity-50"
                />
                {slotConfigModal.existingProxyRedacted && (
                  <label className="mt-1.5 inline-flex items-center gap-2 text-[11px] text-rose-600 dark:text-rose-400 cursor-pointer">
                    <input
                      type="checkbox"
                      checked={slotConfigModal.clearProxy}
                      onChange={(e) =>
                        setSlotConfigModal((prev) =>
                          prev
                            ? {
                                ...prev,
                                clearProxy: e.target.checked,
                                proxyUrl: e.target.checked ? "" : prev.proxyUrl,
                              }
                            : prev
                        )
                      }
                      className="h-3.5 w-3.5 rounded border-zinc-300 text-rose-600"
                    />
                    <span>清除代理</span>
                  </label>
                )}
              </div>
            </div>

            <div className="flex items-center justify-end gap-2 pt-2 border-t border-zinc-100 dark:border-zinc-800">
              <button
                type="button"
                onClick={() => setSlotConfigModal(null)}
                className="rounded-xl border border-zinc-200 dark:border-zinc-700 px-3.5 py-1.5 text-xs font-medium text-zinc-700 dark:text-zinc-200 hover:bg-zinc-100 dark:hover:bg-zinc-800"
              >
                取消
              </button>
              <button
                type="button"
                disabled={setSlotConfigMutation.isPending}
                onClick={handleSaveSlotConfig}
                className="inline-flex items-center gap-1.5 rounded-xl bg-indigo-600 hover:bg-indigo-500 px-4 py-1.5 text-xs font-semibold text-white disabled:opacity-50"
              >
                {setSlotConfigMutation.isPending && (
                  <UiIcon name="loader" size={12} className="animate-spin" />
                )}
                <span>保存配置</span>
              </button>
            </div>
          </div>
        </div>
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
