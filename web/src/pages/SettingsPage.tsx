import React, { Suspense, useEffect, useMemo, useState } from "react";
import { useLocation, useSearchParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import { copyToClipboard } from "../utils/clipboard";
import type { UserInfo } from "../api/types";
import { Tabs } from "../components/ui/Tabs";
import { UiIcon } from "../components/ui/UiIcon";
import { ModelsSettingsTab } from "../components/settings/ModelsSettingsTab";

const AGYControlMatrix = React.lazy(() =>
  import("../components/agy/AGYControlMatrix").then((m) => ({
    default: m.AGYControlMatrix,
  }))
);
const AuditLogTab = React.lazy(() =>
  import("../components/settings/AuditLogTab").then((m) => ({
    default: m.AuditLogTab,
  }))
);
const AutomationSettingsTab = React.lazy(() =>
  import("../components/settings/AutomationSettingsTab").then((m) => ({
    default: m.AutomationSettingsTab,
  }))
);
const McpSettingsTab = React.lazy(() =>
  import("../components/settings/McpSettingsTab").then((m) => ({
    default: m.McpSettingsTab,
  }))
);
const NotificationsSettingsTab = React.lazy(() =>
  import("../components/settings/NotificationsSettingsTab").then((m) => ({
    default: m.NotificationsSettingsTab,
  }))
);
const SystemSettingsTab = React.lazy(() =>
  import("../components/settings/SystemSettingsTab").then((m) => ({
    default: m.SystemSettingsTab,
  }))
);
const UsageSettingsTab = React.lazy(() =>
  import("../components/settings/UsageSettingsTab").then((m) => ({
    default: m.UsageSettingsTab,
  }))
);

export interface SettingsPageProps {
  user: UserInfo;
}

type SettingsTabId =
  | "models"
  | "agy"
  | "automation"
  | "mcp"
  | "notifications"
  | "usage"
  | "system"
  | "audit";

const VALID_TABS: SettingsTabId[] = [
  "models",
  "agy",
  "automation",
  "mcp",
  "notifications",
  "usage",
  "system",
  "audit",
];

export const SettingsPage: React.FC<SettingsPageProps> = ({ user }) => {
  const location = useLocation();
  const isAdmin = user.role === "admin";
  const [searchParams, setSearchParams] = useSearchParams();

  const initialTab = ((): SettingsTabId => {
    const raw = searchParams.get("tab") as SettingsTabId | null;
    if (raw && VALID_TABS.includes(raw)) return raw;
    return "models";
  })();

  const [activeTab, setActiveTab] = useState<SettingsTabId>(initialTab);
  const [systemFetching, setSystemFetching] = useState(false);
  const [modelsCount, setModelsCount] = useState(0);
  const [automationCount, setAutomationCount] = useState(0);
  const [connectorsCount, setConnectorsCount] = useState(0);
  const [agyHintCopied, setAgyHintCopied] = useState(false);

  useEffect(() => {
    const raw = searchParams.get("tab") as SettingsTabId | null;
    if (raw && VALID_TABS.includes(raw)) {
      setActiveTab(raw);
    }
  }, [searchParams]);

  const handleTabChange = (id: string) => {
    const next = id as SettingsTabId;
    setActiveTab(next);
    setSearchParams({ tab: next }, { replace: true, state: location.state });
  };

  // Shared Nodes Query (AGY Slots, MCP/GH table, Schedules, System)
  const nodesQuery = useQuery({
    queryKey: ["nodes"],
    queryFn: api.listNodes,
    enabled:
      activeTab === "agy" ||
      activeTab === "automation" ||
      activeTab === "mcp" ||
      activeTab === "system",
  });

  const nodes = useMemo(
    () => nodesQuery.data?.nodes ?? [],
    [nodesQuery.data?.nodes]
  );

  return (
    <div className="h-full overflow-y-auto p-4 sm:p-6">
      <div className="mx-auto max-w-6xl space-y-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h1 className="text-lg font-bold text-zinc-900 dark:text-zinc-100">
              控制平面设置
            </h1>
            <p className="text-xs text-zinc-500 dark:text-zinc-400">
              统一管理主助手模型源、AGY 账号槽位、记忆定时、MCP/GitHub、告警通知、用量账单与系统缓存
            </p>
          </div>
          {systemFetching && (
            <span className="mr-12 inline-flex items-center gap-1.5 text-xs text-zinc-400">
              <UiIcon name="loader" size={14} className="animate-spin" />
              同步中
            </span>
          )}
        </div>

        <Tabs
          activeId={activeTab}
          onChange={handleTabChange}
          tabs={[
            {
              id: "models",
              label: "模型源 (Models)",
              icon: "sparkles",
              badge: modelsCount,
            },
            {
              id: "agy",
              label: "AGY 1–10 账号位",
              icon: "users",
            },
            {
              id: "automation",
              label: "记忆与定时 (Memories & Schedules)",
              icon: "calendar",
              badge: automationCount,
            },
            {
              id: "mcp",
              label: "MCP 与 GitHub",
              icon: "git-branch",
              badge: connectorsCount,
            },
            {
              id: "notifications",
              label: "告警通知 (Notifications)",
              icon: "bell",
            },
            {
              id: "usage",
              label: "用量统计 (Usage Analytics)",
              icon: "trending-up",
            },
            {
              id: "system",
              label: "系统与缓存 (System & Cache)",
              icon: "sliders",
            },
            {
              id: "audit",
              label: "审计日志 (Audit)",
              icon: "lock",
            },
          ]}
        />

        {nodesQuery.isError &&
          (activeTab === "agy" ||
            activeTab === "automation" ||
            activeTab === "mcp" ||
            activeTab === "system") && (
            <div
              role="alert"
              className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 px-3.5 py-2.5 text-xs text-rose-700 dark:text-rose-300"
            >
              <span>
                加载节点列表失败：
                {nodesQuery.error instanceof Error
                  ? nodesQuery.error.message
                  : "未知错误"}
              </span>
              <button
                type="button"
                onClick={() => void nodesQuery.refetch()}
                className="rounded-lg border border-rose-300 dark:border-rose-800 px-2.5 py-1 text-[11px] font-medium hover:bg-rose-100 dark:hover:bg-rose-900/40"
              >
                重试
              </button>
            </div>
          )}

        {/* Tab 1: Models */}
        {activeTab === "models" && (
          <ModelsSettingsTab isAdmin={isAdmin} onCountChange={setModelsCount} />
        )}

        {/* Tab 2: AGY 1-10 Slots */}
        <Suspense
          fallback={
            <div className="flex items-center justify-center py-12 text-xs text-zinc-400">
              <UiIcon name="loader" size={16} className="mr-2 animate-spin text-indigo-500" />
              正在加载设置模块...
            </div>
          }
        >
        {activeTab === "agy" && (
          <div className="space-y-5">
            <div className="rounded-2xl border border-indigo-200 dark:border-indigo-900/60 bg-indigo-50/60 dark:bg-indigo-950/20 p-4 flex flex-col sm:flex-row sm:items-center justify-between gap-3">
              <div className="space-y-1">
                <div className="flex items-center gap-2">
                  <UiIcon
                    name="terminal"
                    size={15}
                    className="text-indigo-600 dark:text-indigo-400"
                  />
                  <h2 className="text-xs font-bold text-zinc-900 dark:text-zinc-100">
                    AGY 原生账号槽位登录指引
                  </h2>
                </div>
                <p className="text-xs text-zinc-600 dark:text-zinc-300">
                  在目标节点终端执行{" "}
                  <code className="rounded bg-zinc-900 px-1.5 py-0.5 font-mono text-[11px] text-zinc-100">
                    agf agy login -N
                  </code>{" "}
                  （N 为 1–10 槽位号）完成独立 HOME 登录，节点心跳将自动同步各槽位在线状态。
                </p>
              </div>
              <button
                type="button"
                onClick={() => {
                  void copyToClipboard("agf agy login -N").then((ok) => {
                    if (!ok) return;
                    setAgyHintCopied(true);
                    setTimeout(() => setAgyHintCopied(false), 1800);
                  });
                }}
                className="shrink-0 inline-flex items-center gap-1.5 rounded-xl border border-indigo-200 dark:border-indigo-800 bg-white dark:bg-zinc-900 px-3 py-1.5 text-xs font-medium text-indigo-700 dark:text-indigo-300 hover:bg-indigo-50"
              >
                <UiIcon name={agyHintCopied ? "check" : "copy"} size={13} />
                <span>{agyHintCopied ? "已复制命令" : "复制 agf agy login -N"}</span>
              </button>
            </div>

            <AGYControlMatrix nodes={nodes} />
          </div>
        )}

        {/* Tab 3: Memories & Schedules */}
        {activeTab === "automation" && (
          <AutomationSettingsTab
            nodes={nodes}
            onCountChange={setAutomationCount}
          />
        )}

        {/* Tab 4: MCP & GitHub */}
        {activeTab === "mcp" && (
          <McpSettingsTab
            nodes={nodes}
            isAdmin={isAdmin}
            onCountChange={setConnectorsCount}
          />
        )}

        {/* Tab 5: Notifications */}
        {activeTab === "notifications" && (
          <NotificationsSettingsTab isAdmin={isAdmin} userRole={user.role} />
        )}

        {/* Tab 6: Usage Analytics */}
        {activeTab === "usage" && <UsageSettingsTab />}

        {/* Tab 7: System & Cache */}
        {activeTab === "system" && (
          <SystemSettingsTab
            user={user}
            nodes={nodes}
            onFetchingChange={setSystemFetching}
          />
        )}

        {/* Tab 8: Audit Log */}
        {activeTab === "audit" && <AuditLogTab isAdmin={isAdmin} />}
        </Suspense>
      </div>
    </div>
  );
};

export default SettingsPage;
