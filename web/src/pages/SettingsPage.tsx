import React, { useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import type { UserInfo } from "../api/types";
import { SettingsPanel, type SettingsItem, type SettingsSection } from "../components/ui/SettingsPanel";
import { UiIcon } from "../components/ui/UiIcon";
import { formatBytes, formatEngine } from "../utils/format";

export interface SettingsPageProps {
  user: UserInfo;
}

export const SettingsPage: React.FC<SettingsPageProps> = ({ user }) => {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const [activeSection, setActiveSection] = useState("account");

  const systemQuery = useQuery({
    queryKey: ["system-info"],
    queryFn: api.getSystemInfo,
  });

  const nodesQuery = useQuery({
    queryKey: ["nodes"],
    queryFn: api.listNodes,
  });

  const logoutMutation = useMutation({
    mutationFn: api.authLogout,
    onSuccess: () => {
      queryClient.clear();
      void queryClient.invalidateQueries({ queryKey: ["auth-me"] });
    },
  });

  const sections = useMemo<SettingsSection[]>(() => {
    const sys = systemQuery.data;
    const nodes = nodesQuery.data?.nodes ?? [];
    const onlineNodes = nodes.filter((n) => n.status === "online");
    const totalCores = nodes.reduce((acc, n) => acc + (n.telemetry?.cpu_cores ?? 0), 0);
    const engineSet = new Set<string>();
    for (const node of nodes) {
      for (const [eng, ok] of Object.entries(node.telemetry?.engines ?? {})) {
        if (ok) engineSet.add(formatEngine(eng));
      }
    }

    return [
      {
        id: "account",
        title: "账户信息",
        icon: "user",
        description: "当前控制平面登录凭证与权限角色",
        items: [
          {
            id: "display-name",
            label: "显示名称",
            description: "用于会话列表与团队协作标识",
            value: user.display_name || user.username,
          },
          {
            id: "username",
            label: "用户名",
            value: `@${user.username}`,
          },
          {
            id: "role",
            label: "角色权限",
            description: user.role === "admin" ? "具备节点令牌签发与管理权限" : "标准工作台操作权限",
            value: user.role,
          },
          {
            id: "logout",
            label: "当前会话",
            description: "清除本地 Cookie 会话并退出控制台",
            actionText: logoutMutation.isPending ? "退出中..." : "退出登录",
          },
        ],
      },
      {
        id: "cache",
        title: "缓存策略与统计",
        icon: "layers",
        description: "Hub 本地热缓存状态与事件保留上限（/api/v1/system/info）",
        items: [
          {
            id: "hub-version",
            label: "Hub 版本",
            description: sys ? `Commit ${sys.commit || "dev"}` : "正在获取版本信息...",
            value: sys ? `${sys.version}` : "-",
            actionText: "刷新",
          },
          {
            id: "session-count",
            label: "已缓存会话数",
            value: sys ? `${sys.cache_stats.session_count}` : "-",
          },
          {
            id: "event-count",
            label: "已缓存事件条数",
            value: sys ? `${sys.cache_stats.event_count.toLocaleString()}` : "-",
          },
          {
            id: "db-bytes",
            label: "热缓存数据库占用",
            description: sys
              ? `配额上限 ${formatBytes(sys.cache_policy.max_bytes)}`
              : undefined,
            value: sys ? formatBytes(sys.cache_stats.db_bytes) : "-",
          },
          {
            id: "retention-days",
            label: "热缓存保留周期",
            description: "超过保留天数的历史事件将按需从节点冷源拉取",
            value: sys ? `${sys.cache_policy.retention_days} 天` : "-",
          },
          {
            id: "max-events",
            label: "单会话热事件上限",
            value: sys ? `${sys.cache_policy.max_events_per_session} 条` : "-",
          },
        ],
      },
      {
        id: "nodes",
        title: "节点概览",
        icon: "monitor",
        description: "已接入控制平面的计算节点汇总",
        items: [
          {
            id: "node-online",
            label: "在线 / 总节点数",
            value: `${onlineNodes.length} / ${nodes.length}`,
            actionText: "管理节点",
          },
          {
            id: "total-cores",
            label: "集群总 CPU 核心",
            value: `${totalCores} Cores`,
          },
          {
            id: "engines",
            label: "可用 Agent 引擎",
            value: engineSet.size > 0 ? Array.from(engineSet).join(", ") : "暂无",
          },
        ],
      },
    ];
  }, [systemQuery.data, nodesQuery.data, user, logoutMutation.isPending]);

  const handleItemAction = (sectionId: string, item: SettingsItem) => {
    if (sectionId === "account" && item.id === "logout") {
      logoutMutation.mutate();
      return;
    }
    if (sectionId === "cache" && item.id === "hub-version") {
      void systemQuery.refetch();
      return;
    }
    if (sectionId === "nodes" && item.id === "node-online") {
      navigate("/fleet");
    }
  };

  return (
    <div className="h-full overflow-y-auto p-4 sm:p-6">
      <div className="mx-auto max-w-4xl space-y-6">
        <div className="flex items-center justify-between">
          <div>
            <h1 className="text-lg font-bold text-zinc-900 dark:text-zinc-100">设置</h1>
            <p className="text-xs text-zinc-500 dark:text-zinc-400">
              账户资料、Hub 缓存策略与集群节点概览
            </p>
          </div>
          {systemQuery.isFetching && (
            <span className="inline-flex items-center gap-1.5 text-xs text-zinc-400">
              <UiIcon name="loader" size={14} className="animate-spin" />
              同步中
            </span>
          )}
        </div>

        <SettingsPanel
          sections={sections}
          activeId={activeSection}
          onSectionChange={setActiveSection}
          onItemAction={handleItemAction}
        />
      </div>
    </div>
  );
};

export default SettingsPage;
