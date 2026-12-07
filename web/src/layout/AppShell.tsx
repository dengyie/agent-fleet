import React, { useEffect, useMemo, useState } from "react";
import { NavLink, useLocation, useNavigate } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import { useFleetSSE } from "../api/sse";
import type { UserInfo } from "../api/types";
import { CommandPalette, type CommandItem } from "../components/ui/CommandPalette";
import { StatusIndicator } from "../components/ui/StatusIndicator";
import { ThemeToggle } from "../components/ui/ThemeToggle";
import { UiIcon, type UiIconName } from "../components/ui/UiIcon";
import { formatEngine } from "../utils/format";

interface NavItem {
  to: string;
  label: string;
  icon: UiIconName;
}

const NAV_ITEMS: NavItem[] = [
  { to: "/workspace", label: "工作台", icon: "terminal" },
  { to: "/workflows", label: "协作流", icon: "git-branch" },
  { to: "/fleet", label: "节点与服务", icon: "monitor" },
  { to: "/muse", label: "Muse", icon: "sparkles" },
  { to: "/settings", label: "设置", icon: "settings" },
];

export interface AppShellProps {
  user: UserInfo;
  children: React.ReactNode;
}

export const AppShell: React.FC<AppShellProps> = ({ user, children }) => {
  const [collapsed, setCollapsed] = useState(false);
  const [mobileOpen, setMobileOpen] = useState(false);
  const [paletteOpen, setPaletteOpen] = useState(false);

  const navigate = useNavigate();
  const location = useLocation();
  const queryClient = useQueryClient();
  const sseStatus = useFleetSSE(true);

  const { data: sessionsData } = useQuery({
    queryKey: ["sessions"],
    queryFn: () => api.listSessions(),
  });

  const { data: nodesData } = useQuery({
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

  useEffect(() => {
    setMobileOpen(false);
  }, [location.pathname, location.search]);

  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setPaletteOpen((prev) => !prev);
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, []);

  const commandItems = useMemo<CommandItem[]>(() => {
    const items: CommandItem[] = [
      ...NAV_ITEMS.map((item) => ({
        id: `nav:${item.to}`,
        label: item.label,
        hint: `前往 ${item.label}`,
        icon: item.icon,
        group: "导航",
      })),
      {
        id: "action:new-session",
        label: "新建对话",
        hint: "在工作台启动新的 Agent 会话",
        icon: "plus",
        group: "快捷操作",
      },
    ];

    for (const s of sessionsData?.sessions ?? []) {
      items.push({
        id: `session:${s.id}`,
        label: s.title || s.id,
        hint: `${formatEngine(s.engine)}${s.project ? ` · ${s.project}` : ""}`,
        icon: "terminal",
        group: "会话",
      });
    }

    for (const n of nodesData?.nodes ?? []) {
      items.push({
        id: `node:${n.id}`,
        label: n.name,
        hint: `${n.status === "online" ? "在线" : "离线"} · ${n.telemetry?.os || "unknown"}`,
        icon: "cpu",
        group: "节点",
      });
    }

    return items;
  }, [sessionsData, nodesData]);

  const handlePaletteSelect = (item: CommandItem) => {
    if (item.id.startsWith("nav:")) {
      navigate(item.id.slice(4));
      return;
    }
    if (item.id === "action:new-session") {
      navigate("/workspace?new=1");
      return;
    }
    if (item.id.startsWith("session:")) {
      navigate(`/workspace?session=${encodeURIComponent(item.id.slice(8))}`);
      return;
    }
    if (item.id.startsWith("node:")) {
      navigate("/fleet");
    }
  };

  const sseLabel =
    sseStatus === "online"
      ? "实时连接"
      : sseStatus === "connecting"
        ? "连接中"
        : "已断开";

  const sidebarContent = (isMobile: boolean) => (
    <div className="flex h-full flex-col bg-white dark:bg-zinc-900 border-r border-zinc-200 dark:border-zinc-800">
      <div className="flex h-14 items-center justify-between px-3 border-b border-zinc-100 dark:border-zinc-800 shrink-0">
        <button
          type="button"
          onClick={() => navigate("/workspace")}
          className="flex items-center gap-2.5 min-w-0 text-left"
        >
          <img
            src="/logo.png"
            alt="Agent Fleet"
            className="h-8 w-8 rounded-lg object-contain shrink-0"
          />
          {(!collapsed || isMobile) && (
            <div className="min-w-0">
              <div className="truncate text-sm font-bold tracking-tight text-zinc-900 dark:text-zinc-100">
                Agent Fleet
              </div>
              <div className="truncate text-[10px] font-medium text-zinc-400 dark:text-zinc-500">
                Control Plane
              </div>
            </div>
          )}
        </button>

        {isMobile ? (
          <button
            type="button"
            onClick={() => setMobileOpen(false)}
            aria-label="关闭侧边栏"
            className="p-1.5 rounded-lg text-zinc-400 hover:text-zinc-700 dark:hover:text-zinc-200 hover:bg-zinc-100 dark:hover:bg-zinc-800"
          >
            <UiIcon name="x" size={16} />
          </button>
        ) : (
          <button
            type="button"
            onClick={() => setCollapsed((v) => !v)}
            aria-label={collapsed ? "展开侧边栏" : "收起侧边栏"}
            className="hidden lg:inline-flex p-1.5 rounded-lg text-zinc-400 hover:text-zinc-700 dark:hover:text-zinc-200 hover:bg-zinc-100 dark:hover:bg-zinc-800"
          >
            <UiIcon name={collapsed ? "chevron-right" : "chevron-left"} size={15} />
          </button>
        )}
      </div>

      <nav className="flex-1 space-y-1 p-2.5 overflow-y-auto">
        {NAV_ITEMS.map((item) => (
          <NavLink
            key={item.to}
            to={item.to}
            title={collapsed && !isMobile ? item.label : undefined}
            className={({ isActive }) =>
              `flex items-center gap-3 rounded-xl px-3 py-2.5 text-sm font-medium transition-colors ${
                isActive
                  ? "bg-indigo-50 text-indigo-700 dark:bg-indigo-950/50 dark:text-indigo-300"
                  : "text-zinc-600 hover:bg-zinc-100 hover:text-zinc-900 dark:text-zinc-400 dark:hover:bg-zinc-800/70 dark:hover:text-zinc-100"
              } ${collapsed && !isMobile ? "justify-center px-2" : ""}`
            }
          >
            <UiIcon name={item.icon} size={18} className="shrink-0" />
            {(!collapsed || isMobile) && <span className="truncate">{item.label}</span>}
          </NavLink>
        ))}
      </nav>

      <div className="border-t border-zinc-100 dark:border-zinc-800 p-3 text-[11px] text-zinc-400 dark:text-zinc-500">
        {(!collapsed || isMobile) ? (
          <div className="flex items-center justify-between">
            <span>节点在线</span>
            <span className="font-mono font-semibold text-zinc-600 dark:text-zinc-300">
              {(nodesData?.nodes ?? []).filter((n) => n.status === "online").length} /{" "}
              {(nodesData?.nodes ?? []).length}
            </span>
          </div>
        ) : (
          <div className="text-center font-mono">
            {(nodesData?.nodes ?? []).filter((n) => n.status === "online").length}
          </div>
        )}
      </div>
    </div>
  );

  return (
    <div className="flex h-screen w-screen overflow-hidden bg-zinc-50 dark:bg-zinc-950 text-zinc-900 dark:text-zinc-100">
      {/* Desktop Sidebar */}
      <aside
        className={`hidden md:block shrink-0 transition-all duration-200 ${
          collapsed ? "w-16" : "w-60"
        }`}
      >
        {sidebarContent(false)}
      </aside>

      {/* Mobile Drawer */}
      {mobileOpen && (
        <div className="fixed inset-0 z-40 flex md:hidden">
          <div
            className="fixed inset-0 bg-black/40 backdrop-blur-xs"
            onClick={() => setMobileOpen(false)}
          />
          <aside className="relative z-10 w-64 h-full shadow-2xl">
            {sidebarContent(true)}
          </aside>
        </div>
      )}

      {/* Main Content Column */}
      <div className="flex flex-1 flex-col min-w-0 overflow-hidden">
        <header className="flex h-14 shrink-0 items-center justify-between gap-3 border-b border-zinc-200 dark:border-zinc-800 bg-white/90 dark:bg-zinc-900/90 backdrop-blur px-4">
          <div className="flex items-center gap-2 min-w-0">
            <button
              type="button"
              onClick={() => setMobileOpen(true)}
              aria-label="打开菜单"
              className="md:hidden p-2 rounded-lg text-zinc-500 hover:text-zinc-800 dark:hover:text-zinc-200 hover:bg-zinc-100 dark:hover:bg-zinc-800"
            >
              <UiIcon name="sliders" size={18} />
            </button>

            <button
              type="button"
              onClick={() => setPaletteOpen(true)}
              className="flex items-center gap-2.5 rounded-xl border border-zinc-200 dark:border-zinc-700/80 bg-zinc-50 dark:bg-zinc-800/70 px-3 py-1.5 text-xs text-zinc-500 dark:text-zinc-400 hover:border-zinc-300 dark:hover:border-zinc-600 hover:text-zinc-700 dark:hover:text-zinc-200 transition-colors w-44 sm:w-64"
            >
              <UiIcon name="search" size={14} className="shrink-0" />
              <span className="truncate flex-1 text-left">搜索会话、节点或页面...</span>
              <kbd className="hidden sm:inline-flex items-center rounded border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-1.5 py-0.5 font-mono text-[10px] text-zinc-400">
                ⌘K
              </kbd>
            </button>
          </div>

          <div className="flex items-center gap-2.5 shrink-0">
            <StatusIndicator status={sseStatus} label={sseLabel} className="hidden sm:inline-flex" />

            <ThemeToggle storageKey="agent-fleet-theme" className="hidden sm:inline-flex" />

            <div className="flex items-center gap-2 pl-2 border-l border-zinc-200 dark:border-zinc-800">
              <div className="hidden sm:flex items-center gap-2 rounded-xl bg-zinc-100 dark:bg-zinc-800/80 px-2.5 py-1">
                <UiIcon name="user" size={13} className="text-indigo-500" />
                <span className="text-xs font-medium text-zinc-800 dark:text-zinc-200 max-w-[110px] truncate">
                  {user.display_name || user.username}
                </span>
                <span className="rounded bg-zinc-200/80 dark:bg-zinc-700 px-1.5 py-0.5 text-[10px] font-mono uppercase text-zinc-600 dark:text-zinc-300">
                  {user.role}
                </span>
              </div>

              <button
                type="button"
                onClick={() => logoutMutation.mutate()}
                disabled={logoutMutation.isPending}
                title="退出登录"
                className="inline-flex items-center gap-1.5 rounded-xl border border-zinc-200 dark:border-zinc-700 px-2.5 py-1.5 text-xs font-medium text-zinc-600 dark:text-zinc-300 hover:bg-zinc-100 dark:hover:bg-zinc-800 hover:text-zinc-900 dark:hover:text-zinc-100 transition-colors disabled:opacity-50"
              >
                <UiIcon name="arrow-right" size={13} />
                <span className="hidden sm:inline">退出</span>
              </button>
            </div>
          </div>
        </header>

        <main className="flex-1 min-h-0 overflow-hidden">{children}</main>
      </div>

      <CommandPalette
        isOpen={paletteOpen}
        onClose={() => setPaletteOpen(false)}
        items={commandItems}
        onSelect={handlePaletteSelect}
        placeholder="输入页面、会话名称或节点名..."
      />
    </div>
  );
};
