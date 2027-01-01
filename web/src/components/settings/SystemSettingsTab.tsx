import React, { useEffect, useMemo, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import type { NodeRecord, UserInfo } from "../../api/types";
import {
  SettingsPanel,
  type SettingsItem,
  type SettingsSection,
} from "../ui/SettingsPanel";
import { formatBytes, formatEngine, formatUptime } from "../../utils/format";

export interface SystemSettingsTabProps {
  user: UserInfo;
  nodes: NodeRecord[];
  onFetchingChange?: (fetching: boolean) => void;
}

export const SystemSettingsTab: React.FC<SystemSettingsTabProps> = ({
  user,
  nodes,
  onFetchingChange,
}) => {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const [activeSection, setActiveSection] = useState("account");

  const systemQuery = useQuery({
    queryKey: ["system-info"],
    queryFn: api.getSystemInfo,
  });

  useEffect(() => {
    onFetchingChange?.(systemQuery.isFetching);
  }, [onFetchingChange, systemQuery.isFetching]);

  useEffect(() => {
    return () => {
      onFetchingChange?.(false);
    };
  }, [onFetchingChange]);

  const logoutMutation = useMutation({
    mutationFn: api.authLogout,
    onSuccess: () => {
      queryClient.clear();
      void queryClient.invalidateQueries({ queryKey: ["auth-me"] });
    },
  });

  const sections = useMemo<SettingsSection[]>(() => {
    const sys = systemQuery.data;
    const onlineNodes = nodes.filter((n) => n.status === "online");
    const totalCores = nodes.reduce(
      (acc, n) => acc + (n.telemetry?.cpu_cores ?? 0),
      0
    );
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
            description:
              user.role === "admin"
                ? "具备节点令牌签发与管理权限"
                : "标准工作台操作权限",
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
            value: sys?.version ? `${sys.version}` : "-",
            actionText: "刷新",
          },
          {
            id: "session-count",
            label: "已缓存会话数",
            value: sys?.cache_stats ? `${sys.cache_stats.session_count}` : "-",
          },
          {
            id: "event-count",
            label: "已缓存事件条数",
            value: sys?.cache_stats ? `${sys.cache_stats.event_count.toLocaleString()}` : "-",
          },
          {
            id: "db-bytes",
            label: "热缓存数据库占用",
            description: sys?.cache_policy
              ? `配额上限 ${formatBytes(sys.cache_policy.max_bytes)}`
              : undefined,
            value: sys?.cache_stats ? formatBytes(sys.cache_stats.db_bytes) : "-",
          },
          {
            id: "retention-days",
            label: "热缓存保留周期",
            description: "超过保留天数的历史事件将按需从节点冷源拉取",
            value: sys?.cache_policy ? `${sys.cache_policy.retention_days} 天` : "-",
          },
          {
            id: "max-events",
            label: "单会话热事件上限",
            value: sys?.cache_policy ? `${sys.cache_policy.max_events_per_session} 条` : "-",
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
      {
        id: "runtime",
        title: "运行时诊断",
        icon: "cpu",
        description: "Hub 进程运行状态与实时连接指标（/api/v1/system/info）",
        items: [
          {
            id: "uptime",
            label: "Hub 运行时长",
            value: sys?.runtime ? formatUptime(sys.runtime.uptime_seconds) : "-",
            actionText: "刷新",
          },
          {
            id: "online-nodes",
            label: "在线节点 WS 连接",
            value: sys?.runtime ? String(sys.runtime.online_nodes) : "-",
          },
          {
            id: "sse-subscribers",
            label: "SSE 实时订阅数",
            value: sys?.runtime ? String(sys.runtime.sse_subscribers) : "-",
          },
          {
            id: "active-terminals",
            label: "活跃交互终端",
            value: sys?.runtime ? String(sys.runtime.active_terminals) : "-",
          },
          {
            id: "go-runtime",
            label: "Go 运行时",
            value: sys?.runtime
              ? `${sys.runtime.go_version} · ${sys.runtime.goroutines} goroutines`
              : "-",
          },
          {
            id: "heap-alloc",
            label: "堆内存占用",
            value: sys?.runtime ? formatBytes(sys.runtime.heap_alloc_bytes) : "-",
          },
          {
            id: "build-date",
            label: "构建日期",
            value: sys?.build_date || "-",
          },
        ],
      },
    ];
  }, [systemQuery.data, nodes, user, logoutMutation.isPending]);

  const handleItemAction = (sectionId: string, item: SettingsItem) => {
    if (sectionId === "account" && item.id === "logout") {
      logoutMutation.mutate();
      return;
    }
    if (sectionId === "cache" && item.id === "hub-version") {
      void systemQuery.refetch();
      return;
    }
    if (sectionId === "runtime" && item.id === "uptime") {
      void systemQuery.refetch();
      return;
    }
    if (sectionId === "nodes" && item.id === "node-online") {
      navigate("/fleet");
    }
  };

  return (
    <div className="space-y-4">
      {systemQuery.isError && (
        <div
          role="alert"
          className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 px-3.5 py-2.5 text-xs text-rose-700 dark:text-rose-300"
        >
          <span>
            加载系统状态失败：
            {systemQuery.error instanceof Error ? systemQuery.error.message : "未知错误"}
          </span>
          <button
            type="button"
            onClick={() => void systemQuery.refetch()}
            className="rounded-lg border border-rose-300 dark:border-rose-800 px-2.5 py-1 text-[11px] font-medium hover:bg-rose-100 dark:hover:bg-rose-900/40"
          >
            重试
          </button>
        </div>
      )}
      <SettingsPanel
        sections={sections}
        activeId={activeSection}
        onSectionChange={setActiveSection}
        onItemAction={handleItemAction}
      />
    </div>
  );
};

export default SystemSettingsTab;
