import React, { useMemo, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import type { AGYQuotaBucket, AGYSlotSummary, NodeRecord } from "../../api/types";
import { formatRelativeTime } from "../../utils/format";
import { StatusIndicator } from "../ui/StatusIndicator";
import { Tag } from "../ui/Tag";
import { UiIcon } from "../ui/UiIcon";
import {
  AGY_SLOT_NUMBERS,
  PRESET_ROTATION_GROUPS,
  formatResetCountdown,
  getAvailableRotationGroups,
  getBucketPct,
  getSlotStatus,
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

export const AGYControlMatrix: React.FC<AGYControlMatrixProps> = ({ nodes }) => {
  const queryClient = useQueryClient();
  const [refreshingKey, setRefreshingKey] = useState<string | null>(null);
  const [updatingGroupKey, setUpdatingGroupKey] = useState<string | null>(null);
  const [copiedKey, setCopiedKey] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const sortedNodes = useMemo(() => {
    return [...nodes].sort((a, b) => {
      if (a.status === b.status) return a.name.localeCompare(b.name);
      return a.status === "online" ? -1 : 1;
    });
  }, [nodes]);

  const refreshQuotaMutation = useMutation({
    mutationFn: ({ nodeId, slot }: { nodeId: string; slot?: number }) => {
      setRefreshingKey(`${nodeId}:${slot ?? "all"}`);
      return api.refreshNodeAGYQuota(nodeId, slot);
    },
    onSuccess: (_res, vars) => {
      setError(null);
      setNotice(
        vars.slot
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

  const handleCopy = (key: string, command: string) => {
    void navigator.clipboard.writeText(command);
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

      {sortedNodes.map((node) => {
        const isOnline = node.status === "online";
        const slots = node.telemetry?.agy_slots ?? [];
        const slotMap = new Map<number, AGYSlotSummary>();
        for (const s of slots) {
          slotMap.set(s.slot, s);
        }

        const loggedInCount = slots.filter((s) => s.logged_in).length;
        const groupStats = getAvailableRotationGroups(slots);
        const nodeGroupNames = groupStats.map((g) => g.group);
        const isRefreshingAll = refreshingKey === `${node.id}:all`;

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
                  {loggedInCount} / 10 已登录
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
                title={isOnline ? "刷新该节点全部 1–10 账号额度" : "节点离线时无法刷新"}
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

            {/* Slots #1..#10 Matrix */}
            <div className="divide-y divide-zinc-100 dark:divide-zinc-800/80">
              {AGY_SLOT_NUMBERS.map((slotNum) => {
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
                          status.kind === "logged_in"
                            ? "border-emerald-300 dark:border-emerald-800 bg-emerald-50 dark:bg-emerald-950/50 text-emerald-700 dark:text-emerald-300"
                            : status.kind === "ineligible"
                              ? "border-amber-300 dark:border-amber-800 bg-amber-50 dark:bg-amber-950/50 text-amber-700 dark:text-amber-300"
                              : status.kind === "error"
                                ? "border-rose-300 dark:border-rose-800 bg-rose-50 dark:bg-rose-950/50 text-rose-700 dark:text-rose-300"
                                : "border-zinc-200 dark:border-zinc-800 bg-zinc-100 dark:bg-zinc-800/60 text-zinc-500"
                        }`}
                      >
                        #{slotNum}
                      </span>

                      <div className="min-w-0 flex-1 space-y-0.5">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="inline-flex items-center gap-1 text-[11px] font-medium">
                            <span
                              className={`h-2 w-2 rounded-full shrink-0 ${status.dotClass}`}
                            />
                            <span className={status.textClass}>{status.label}</span>
                          </span>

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
                          title={slot?.account_hint || slot?.home_dir || undefined}
                        >
                          {slot?.logged_in
                            ? slot.account_hint || "已绑定原生账号"
                            : "未登录账号"}
                        </div>

                        {quota?.message && (
                          <div
                            className="truncate text-[10px] text-amber-600 dark:text-amber-400"
                            title={quota.message}
                          >
                            {quota.message}
                          </div>
                        )}
                      </div>
                    </div>

                    {/* Column 2: Rotation Group Selector (lg:col-span-2) */}
                    <div className="lg:col-span-2 flex flex-col gap-1">
                      <span className="text-[10px] font-medium text-zinc-400 lg:hidden">
                        轮换分组
                      </span>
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
                    </div>

                    {/* Column 3: 4 Quota Progress Bars (lg:col-span-4) */}
                    <div className="lg:col-span-4 grid grid-cols-2 gap-x-3 gap-y-2">
                      <QuotaMiniBar label="Gemini 5h" bucket={quota?.gemini_5h} />
                      <QuotaMiniBar label="Gemini 周" bucket={quota?.gemini_weekly} />
                      <QuotaMiniBar label="Claude 5h" bucket={quota?.claude_5h} />
                      <QuotaMiniBar label="Claude 周" bucket={quota?.claude_weekly} />
                    </div>

                    {/* Column 4: Per-slot refresh + Copy CLI commands (lg:col-span-3) */}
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
                        title={`复制登录命令: ${loginCmd}`}
                        className="inline-flex items-center gap-1 rounded-lg border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-2 py-1 font-mono text-[10.5px] text-zinc-500 dark:text-zinc-400 hover:border-indigo-300 hover:text-indigo-600 dark:hover:text-indigo-400"
                      >
                        <UiIcon
                          name={copiedKey === loginCopyKey ? "check" : "terminal"}
                          size={10}
                          className={copiedKey === loginCopyKey ? "text-emerald-500" : ""}
                        />
                        <span>{copiedKey === loginCopyKey ? "已复制" : `login -${slotNum}`}</span>
                      </button>
                    </div>
                  </div>
                );
              })}
            </div>
          </div>
        );
      })}
    </div>
  );
};

export default AGYControlMatrix;
