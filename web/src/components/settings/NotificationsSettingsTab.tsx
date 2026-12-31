import React, { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import type { NotificationSettings } from "../../api/types";
import { UiIcon } from "../ui/UiIcon";

export interface NotificationsSettingsTabProps {
  isAdmin: boolean;
  userRole: string;
}

export const NotificationsSettingsTab: React.FC<NotificationsSettingsTabProps> = ({
  isAdmin,
  userRole,
}) => {
  const queryClient = useQueryClient();

  const notificationsQuery = useQuery({
    queryKey: ["settings-notifications"],
    queryFn: api.getNotifications,
    enabled: isAdmin,
  });

  const [notifForm, setNotifForm] = useState<NotificationSettings>({
    telegram_bot_token: "",
    telegram_chat_id: "",
    webhook_url: "",
    notify_on_incident: true,
    notify_on_resolve: true,
    notify_on_node_offline: true,
    notify_on_approval: false,
    notify_on_workflow: false,
  });
  const [clearTgToken, setClearTgToken] = useState(false);
  const [clearWebhookSecret, setClearWebhookSecret] = useState(false);
  const [showTgToken, setShowTgToken] = useState(false);
  const [notifNotice, setNotifNotice] = useState<string | null>(null);
  const [notifError, setNotifError] = useState<string | null>(null);

  useEffect(() => {
    if (!notificationsQuery.data) return;
    setNotifForm({
      telegram_bot_token: notificationsQuery.data.telegram_bot_token ?? "",
      telegram_chat_id: notificationsQuery.data.telegram_chat_id ?? "",
      webhook_url: notificationsQuery.data.webhook_url ?? "",
      notify_on_incident: notificationsQuery.data.notify_on_incident ?? true,
      notify_on_resolve: notificationsQuery.data.notify_on_resolve ?? true,
      notify_on_node_offline:
        notificationsQuery.data.notify_on_node_offline ?? true,
      notify_on_approval: notificationsQuery.data.notify_on_approval ?? false,
      notify_on_workflow: notificationsQuery.data.notify_on_workflow ?? false,
    });
    setClearTgToken(false);
    setClearWebhookSecret(false);
  }, [notificationsQuery.data]);

  const saveNotifMutation = useMutation({
    mutationFn: () =>
      api.saveNotifications({
        ...notifForm,
        ...(clearTgToken ? { clear_telegram_bot_token: true } : {}),
        ...(clearWebhookSecret ? { clear_webhook_secret: true } : {}),
      }),
    onSuccess: () => {
      setNotifError(null);
      setClearTgToken(false);
      setClearWebhookSecret(false);
      setNotifNotice("告警通知配置已加密保存");
      void queryClient.invalidateQueries({ queryKey: ["settings-notifications"] });
    },
    onError: (err) => {
      setNotifError(err instanceof Error ? err.message : "保存告警通知失败");
    },
  });

  const testNotifMutation = useMutation({
    mutationFn: api.testNotifications,
    onSuccess: (res) => {
      setNotifError(null);
      setNotifNotice(res.message || "测试通知已发送，请检查 Telegram / Webhook 接收端");
    },
    onError: (err) => {
      setNotifError(err instanceof Error ? err.message : "发送测试通知失败");
    },
  });

  if (!isAdmin) {
    return (
      <div className="rounded-2xl border border-amber-200 dark:border-amber-800/60 bg-amber-50/80 dark:bg-amber-950/30 p-6 flex items-center gap-3 text-xs text-amber-800 dark:text-amber-300">
        <UiIcon name="lock" size={18} className="shrink-0" />
        <div>
          <div className="font-bold">仅管理员可访问告警通知设置</div>
          <p className="mt-1 text-[11px] opacity-85">
            当前登录角色为 {userRole}，涉及加密存储的 Telegram Bot Token 与 Webhook 仅限 admin 角色查看和修改。
          </p>
        </div>
      </div>
    );
  }

  return (
    <div className="grid grid-cols-1 lg:grid-cols-2 gap-5">
      {/* Telegram & Webhook Notification Settings */}
      <div className="rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-4 shadow-sm space-y-4">
        <div>
          <h2 className="text-xs font-bold text-zinc-900 dark:text-zinc-100">
            告警通知渠道 (Telegram & Webhook)
          </h2>
          <p className="text-[11px] text-zinc-500 dark:text-zinc-400">
            凭据采用 Hub AEAD 密钥加密落盘，支持故障触发、恢复与节点离线推送
          </p>
        </div>

        {notificationsQuery.isError && (
          <div
            role="alert"
            className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 px-3 py-2 text-xs text-rose-700 dark:text-rose-300"
          >
            <span>
              加载告警通知配置失败：
              {notificationsQuery.error instanceof Error
                ? notificationsQuery.error.message
                : "未知错误"}
            </span>
            <button
              type="button"
              onClick={() => void notificationsQuery.refetch()}
              className="rounded-lg border border-rose-300 dark:border-rose-800 px-2.5 py-0.5 text-[11px] font-medium hover:bg-rose-100 dark:hover:bg-rose-900/40"
            >
              重试
            </button>
          </div>
        )}
        {notifError && (
          <div className="rounded-xl border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 px-3 py-2 text-xs text-rose-700 dark:text-rose-300">
            {notifError}
          </div>
        )}
        {notifNotice && (
          <div className="rounded-xl border border-emerald-200 dark:border-emerald-800/60 bg-emerald-50 dark:bg-emerald-950/30 px-3 py-2 text-xs text-emerald-700 dark:text-emerald-300">
            {notifNotice}
          </div>
        )}

        <div className="space-y-3">
          <div>
            <div className="flex items-center justify-between mb-1">
              <label className="text-[11px] font-medium text-zinc-600 dark:text-zinc-400">
                Telegram Bot Token
              </label>
              <div className="flex items-center gap-2.5">
                <button
                  type="button"
                  onClick={() => setShowTgToken((v) => !v)}
                  className="text-[10.5px] text-indigo-500 hover:underline"
                >
                  {showTgToken ? "隐藏" : "显示"}
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setClearTgToken(true);
                    setNotifForm((p) => ({ ...p, telegram_bot_token: "" }));
                  }}
                  className="text-[10.5px] text-rose-500 hover:underline"
                >
                  清除密钥
                </button>
              </div>
            </div>
            <input
              type={showTgToken ? "text" : "password"}
              value={notifForm.telegram_bot_token}
              onChange={(e) => {
                const val = e.target.value;
                if (val.trim()) setClearTgToken(false);
                setNotifForm((p) => ({
                  ...p,
                  telegram_bot_token: val,
                }));
              }}
              placeholder={
                clearTgToken ? "已标记清除（点击保存后生效）" : "123456:ABC-DEF..."
              }
              className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-2 font-mono text-xs text-zinc-900 dark:text-zinc-100"
            />
          </div>

          <div>
            <label className="block text-[11px] font-medium text-zinc-600 dark:text-zinc-400 mb-1">
              Telegram Chat ID
            </label>
            <input
              type="text"
              value={notifForm.telegram_chat_id}
              onChange={(e) =>
                setNotifForm((p) => ({
                  ...p,
                  telegram_chat_id: e.target.value,
                }))
              }
              placeholder="-1001234567890"
              className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-2 font-mono text-xs text-zinc-900 dark:text-zinc-100"
            />
          </div>

          <div>
            <div className="flex items-center justify-between mb-1">
              <label className="text-[11px] font-medium text-zinc-600 dark:text-zinc-400">
                Webhook URL (可选，接收 AlertEvent JSON POST)
              </label>
              <button
                type="button"
                onClick={() => {
                  setClearWebhookSecret(true);
                  setNotifForm((p) => ({ ...p, webhook_url: "" }));
                }}
                className="text-[10.5px] text-rose-500 hover:underline"
              >
                清除密钥
              </button>
            </div>
            <input
              type="text"
              value={notifForm.webhook_url}
              onChange={(e) => {
                const val = e.target.value;
                if (val.trim()) setClearWebhookSecret(false);
                setNotifForm((p) => ({ ...p, webhook_url: val }));
              }}
              placeholder={
                clearWebhookSecret
                  ? "已标记清除（点击保存后生效）"
                  : "https://hooks.example.com/alerts"
              }
              className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-2 font-mono text-xs text-zinc-900 dark:text-zinc-100"
            />
          </div>

          <div className="space-y-2 rounded-xl border border-zinc-200 dark:border-zinc-800 bg-zinc-50/70 dark:bg-zinc-950/40 p-3">
            <label className="flex items-center gap-2 text-xs text-zinc-700 dark:text-zinc-300 cursor-pointer">
              <input
                type="checkbox"
                checked={notifForm.notify_on_node_offline}
                onChange={(e) =>
                  setNotifForm((p) => ({
                    ...p,
                    notify_on_node_offline: e.target.checked,
                  }))
                }
                className="h-3.5 w-3.5 rounded border-zinc-300 text-indigo-600"
              />
              <span>计算节点离线时通知 (notify_on_node_offline)</span>
            </label>
            <label className="flex items-start gap-2 text-xs text-zinc-700 dark:text-zinc-300 cursor-pointer">
              <input
                type="checkbox"
                checked={Boolean(notifForm.notify_on_approval)}
                onChange={(e) =>
                  setNotifForm((p) => ({
                    ...p,
                    notify_on_approval: e.target.checked,
                  }))
                }
                className="mt-0.5 h-3.5 w-3.5 rounded border-zinc-300 text-indigo-600"
              />
              <span>
                工具审批提醒 (notify_on_approval) — 节点触发高危操作/confirm 审批时推送 Telegram / Webhook（附工作台链接）
              </span>
            </label>
            <label className="flex items-start gap-2 text-xs text-zinc-700 dark:text-zinc-300 cursor-pointer">
              <input
                type="checkbox"
                checked={Boolean(notifForm.notify_on_workflow)}
                onChange={(e) =>
                  setNotifForm((p) => ({
                    ...p,
                    notify_on_workflow: e.target.checked,
                  }))
                }
                className="mt-0.5 h-3.5 w-3.5 rounded border-zinc-300 text-indigo-600"
              />
              <span>
                工作流终态通知 (notify_on_workflow) — DAG 工作流执行成功、失败或取消时推送通知
              </span>
            </label>
          </div>

          <div className="flex flex-wrap items-center gap-2 pt-1">
            <button
              type="button"
              disabled={saveNotifMutation.isPending}
              onClick={() => saveNotifMutation.mutate()}
              className="inline-flex items-center gap-1.5 rounded-xl bg-indigo-600 hover:bg-indigo-500 px-4 py-2 text-xs font-semibold text-white disabled:opacity-50"
            >
              {saveNotifMutation.isPending && (
                <UiIcon name="loader" size={13} className="animate-spin" />
              )}
              <span>保存通知配置</span>
            </button>
            <button
              type="button"
              disabled={testNotifMutation.isPending}
              onClick={() => testNotifMutation.mutate()}
              className="inline-flex items-center gap-1.5 rounded-xl border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3.5 py-2 text-xs font-medium text-zinc-700 dark:text-zinc-300 hover:bg-zinc-50 dark:hover:bg-zinc-800 disabled:opacity-50"
            >
              <UiIcon name="send" size={13} />
              <span>发送测试通知</span>
            </button>
          </div>
        </div>
      </div>

      {/* Monitoring Boundary Notice */}
      <div className="rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-4 shadow-sm space-y-3">
        <div className="flex items-center gap-2">
          <UiIcon name="globe" size={15} className="text-sky-500" />
          <h2 className="text-xs font-bold text-zinc-900 dark:text-zinc-100">
            主机与服务 4D 监控已归口 MangoHub
          </h2>
        </div>
        <p className="text-xs text-zinc-600 dark:text-zinc-400 leading-relaxed">
          Komari 外部探针同步、主机指标与 4 维服务告警规则已统一在 MangoHub 管理，AgentFleet 仅保留计算节点离线、工具审批提问与工作流终态通知。
        </p>
        <a
          href="https://vps.mangoqwq.com"
          target="_blank"
          rel="noopener noreferrer"
          className="inline-flex items-center gap-1.5 rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3.5 py-2 text-xs font-semibold text-indigo-600 dark:text-indigo-400 hover:bg-indigo-50 dark:hover:bg-indigo-950/40"
        >
          <span>前往 MangoHub (vps.mangoqwq.com)</span>
          <UiIcon name="external-link" size={12} />
        </a>
      </div>
    </div>
  );
};

export default NotificationsSettingsTab;
