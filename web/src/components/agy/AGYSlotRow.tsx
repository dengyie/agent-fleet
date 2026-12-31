import React, { useMemo, useState } from "react";
import type { AGYQuotaBucket, AGYSlotSummary, NodeRecord } from "../../api/types";
import { formatRelativeTime } from "../../utils/format";
import { Tag } from "../ui/Tag";
import { UiIcon } from "../ui/UiIcon";
import {
  PRESET_ROTATION_GROUPS,
  formatResetCountdown,
  getBucketPct,
  getSlotStatus,
  isTOSDisabledSlot,
  isValidationRequiredSlot,
  quotaBarColorClass,
  quotaTextColorClass,
} from "./agyUtils";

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

export interface AGYSlotRowProps {
  node: NodeRecord;
  slotNum: number;
  slot?: AGYSlotSummary;
  isOnline: boolean;
  nodeGroupNames: string[];
  isSlotRefreshing: boolean;
  refreshQuotaPending: boolean;
  isGroupUpdating: boolean;
  isLoggingOut: boolean;
  logoutPending: boolean;
  copiedKey: string | null;
  onChangeGroup: (nodeId: string, slot: number, nextGroup: string) => void;
  onRefreshQuota: (nodeId: string, slot: number) => void;
  onOpenSlotConfig: (node: NodeRecord, slotNum: number, slot?: AGYSlotSummary) => void;
  onStartWebLogin: (node: NodeRecord, slotNum: number) => void;
  onRequestLogout: (target: {
    nodeId: string;
    nodeName: string;
    slot: number;
    accountHint?: string;
  }) => void;
  onCopyCommand: (key: string, command: string) => void;
}

export const AGYSlotRow: React.FC<AGYSlotRowProps> = React.memo(function AGYSlotRow({
  node,
  slotNum,
  slot,
  isOnline,
  nodeGroupNames,
  isSlotRefreshing,
  refreshQuotaPending,
  isGroupUpdating,
  isLoggingOut,
  logoutPending,
  copiedKey,
  onChangeGroup,
  onRefreshQuota,
  onOpenSlotConfig,
  onStartWebLogin,
  onRequestLogout,
  onCopyCommand,
}) {
  const isDefaultHostSlot = slotNum === 0;
  const status = getSlotStatus(slot);
  const quota = slot?.quota;
  const currentGroup = slot?.rotation_group?.trim() ?? "";
  const slotRefreshKey = `${node.id}:${slotNum}`;
  const useCmd = `agf agy -${slotNum}`;
  const loginCmd = `agf agy login -${slotNum}`;
  const useCopyKey = `${slotRefreshKey}:use`;
  const loginCopyKey = `${slotRefreshKey}:login`;

  return (
    <div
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
            {isDefaultHostSlot && <Tag size="sm" tone="neutral" label="默认本机" />}
            <span className="inline-flex items-center gap-1 text-[11px] font-medium">
              <span className={`h-2 w-2 rounded-full shrink-0 ${status.dotClass}`} />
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
              slot?.account_hint || slot?.gemini_dir || slot?.home_dir || undefined
            }
          >
            {isDefaultHostSlot
              ? slot?.account_hint || slot?.gemini_dir || "默认本机 ~/.gemini"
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
            onChangeGroup={(nextGroup) => onChangeGroup(node.id, slotNum, nextGroup)}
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
          disabled={!isOnline || refreshQuotaPending}
          onClick={() => onRefreshQuota(node.id, slotNum)}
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
              onClick={() => onOpenSlotConfig(node, slotNum, slot)}
              title={`配置 Slot #${slotNum} 认证方式与出口代理`}
              className="inline-flex items-center gap-1 rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2 py-1 text-[11px] font-medium text-zinc-700 dark:text-zinc-300 hover:border-indigo-400 hover:text-indigo-600 dark:hover:text-indigo-300 disabled:opacity-40"
            >
              <UiIcon name="sliders" size={11} />
              <span>认证与代理</span>
            </button>

            <button
              type="button"
              disabled={!isOnline}
              onClick={() => onStartWebLogin(node, slotNum)}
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
                disabled={!isOnline || logoutPending}
                onClick={() =>
                  onRequestLogout({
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
                <span>{isLoggingOut ? "登出中..." : "登出"}</span>
              </button>
            )}

            <button
              type="button"
              onClick={() => onCopyCommand(useCopyKey, useCmd)}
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
              onClick={() => onCopyCommand(loginCopyKey, loginCmd)}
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
