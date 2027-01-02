import React, { Suspense, useEffect, useMemo, useRef, useState } from "react";
import { NavLink, useLocation, useNavigate } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import { useFleetSSE } from "../api/sse";
import type { UserInfo } from "../api/types";
import type { CommandItem } from "../components/ui/CommandPalette";
import { shouldOpenShortcutsModal } from "../components/ui/keyboardShortcuts";

const CommandPalette = React.lazy(() =>
  import("../components/ui/CommandPalette").then((m) => ({
    default: m.CommandPalette,
  }))
);
const KeyboardShortcutsModal = React.lazy(() =>
  import("../components/ui/KeyboardShortcutsModal").then((m) => ({
    default: m.KeyboardShortcutsModal,
  }))
);
import { StatusIndicator } from "../components/ui/StatusIndicator";
import { ThemeToggle } from "../components/ui/ThemeToggle";
import { UiIcon, type UiIconName } from "../components/ui/UiIcon";
import { useSessionDirectory } from "../hooks/useSessionDirectory";
import { formatEngine } from "../utils/format";

interface NavItem {
  to: string;
  label: string;
  icon: UiIconName;
}

const NAV_ITEMS: NavItem[] = [
  { to: "/workspace", label: "工作台", icon: "terminal" },
  { to: "/workflows", label: "协作流", icon: "git-branch" },
  { to: "/fleet", label: "计算节点", icon: "monitor" },
  { to: "/muse", label: "Muse", icon: "sparkles" },
];

export interface AppShellProps {
  user: UserInfo;
  children: React.ReactNode;
}

export const AppShell: React.FC<AppShellProps> = ({ user, children }) => {
  const [collapsed, setCollapsed] = useState(false);
  const [mobileOpen, setMobileOpen] = useState(false);
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [shortcutsOpen, setShortcutsOpen] = useState(false);
  const [paletteQuery, setPaletteQuery] = useState("");
  const [debouncedPaletteQuery, setDebouncedPaletteQuery] = useState("");
  const [accountMenuOpen, setAccountMenuOpen] = useState(false);
  const accountMenuRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const trimmed = paletteQuery.trim();
    const timer = setTimeout(() => setDebouncedPaletteQuery(trimmed), 250);
    return () => clearTimeout(timer);
  }, [paletteQuery]);

  const paletteSearchQuery = useQuery({
    queryKey: ["palette-session-search", debouncedPaletteQuery],
    queryFn: () => api.searchSessions(debouncedPaletteQuery, 8),
    enabled: paletteOpen && debouncedPaletteQuery.length >= 2,
    staleTime: 10_000,
  });

  const navigate = useNavigate();
  const location = useLocation();
  const queryClient = useQueryClient();
  const sseStatus = useFleetSSE(true);

  const directory = useSessionDirectory();
  const activeSessions = useMemo(
    () => directory.sessions.filter((session) => !session.archived),
    [directory.sessions]
  );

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
    setAccountMenuOpen(false);
  }, [location.pathname, location.search]);

  useEffect(() => {
    if (!accountMenuOpen) return;
    const closeOutside = (event: PointerEvent) => {
      if (accountMenuRef.current && !accountMenuRef.current.contains(event.target as Node)) {
        setAccountMenuOpen(false);
      }
    };
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape") setAccountMenuOpen(false);
    };
    document.addEventListener("pointerdown", closeOutside);
    document.addEventListener("keydown", closeOnEscape);
    return () => {
      document.removeEventListener("pointerdown", closeOutside);
      document.removeEventListener("keydown", closeOnEscape);
    };
  }, [accountMenuOpen]);

  useEffect(() => {
    if (!mobileOpen) return;
    const closeOnEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape") setMobileOpen(false);
    };
    document.addEventListener("keydown", closeOnEscape);
    return () => document.removeEventListener("keydown", closeOnEscape);
  }, [mobileOpen]);

  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setShortcutsOpen(false);
        setPaletteOpen((prev) => !prev);
        return;
      }
      if (!paletteOpen && shouldOpenShortcutsModal(e)) {
        e.preventDefault();
        setShortcutsOpen((prev) => !prev);
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [paletteOpen]);

  const commandItems = useMemo<CommandItem[]>(() => {
    if (!paletteOpen) return [];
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
      {
        id: "action:shortcuts",
        label: "快捷键帮助",
        hint: "查看全局与工作台键盘快捷键",
        icon: "info",
        group: "快捷操作",
        shortcut: "?",
      },
    ];

    const seenSessionIds = new Set<string>();
    for (const s of activeSessions) {
      seenSessionIds.add(s.id);
      items.push({
        id: `session:${s.id}`,
        label: s.title || s.id,
        hint: `${formatEngine(s.engine)}${s.project ? ` · ${s.project}` : ""}`,
        icon: "terminal",
        group: "会话",
      });
    }

    const extractSnippet = (payload: unknown): string => {
      let raw = "";
      if (typeof payload === "string") {
        raw = payload;
      } else if (payload && typeof payload === "object" && !Array.isArray(payload)) {
        const rec = payload as Record<string, unknown>;
        for (const k of ["text", "content", "message", "summary"]) {
          if (typeof rec[k] === "string" && (rec[k] as string).trim()) {
            raw = rec[k] as string;
            break;
          }
        }
        if (!raw) {
          try {
            raw = JSON.stringify(rec);
          } catch {
            raw = "";
          }
        }
      }
      const normalized = raw.replace(/\s+/g, " ").trim();
      if (normalized.length > 80) {
        return `${normalized.slice(0, 77)}...`;
      }
      return normalized;
    };

    const searchSessionsById = new Map(
      (paletteSearchQuery.data?.sessions ?? []).map((s) => [s.id, s])
    );

    for (const ev of paletteSearchQuery.data?.events ?? []) {
      if (seenSessionIds.has(ev.session_id)) continue;
      seenSessionIds.add(ev.session_id);
      const matchedSession = searchSessionsById.get(ev.session_id);
      const snippet = extractSnippet(ev.payload);
      items.push({
        id: `session:${ev.session_id}`,
        label: matchedSession?.title || snippet || ev.session_id.slice(0, 8),
        hint: snippet || `${ev.kind} · ${ev.session_id.slice(0, 8)}`,
        icon: "search",
        group: "全文检索结果",
        alwaysInclude: true,
      });
    }

    for (const s of paletteSearchQuery.data?.sessions ?? []) {
      if (seenSessionIds.has(s.id)) continue;
      seenSessionIds.add(s.id);
      items.push({
        id: `session:${s.id}`,
        label: s.title || s.id,
        hint: `${formatEngine(s.engine)}${s.project ? ` · ${s.project}` : ""}`,
        icon: "search",
        group: "全文检索结果",
        alwaysInclude: true,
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

    const settingsShortcuts: Array<{ tab: string; label: string; hint: string }> = [
      { tab: "models", label: "设置 · 模型源", hint: "LLM 模型与供应商凭据" },
      { tab: "agy", label: "设置 · AGY 1–10 账号位", hint: "槽位轮换与探测策略" },
      { tab: "automation", label: "设置 · 记忆与定时", hint: "全局记忆与定时任务" },
      { tab: "mcp", label: "设置 · MCP 与 GitHub", hint: "API Key、连接器与 gh" },
      { tab: "notifications", label: "设置 · 告警通知", hint: "审批、工作流与离线提醒" },
      { tab: "usage", label: "设置 · 用量统计", hint: "Token 与多引擎额度" },
      { tab: "system", label: "设置 · 系统与缓存", hint: "版本与缓存策略" },
    ];
    for (const sc of settingsShortcuts) {
      items.push({
        id: `settings:${sc.tab}`,
        label: sc.label,
        hint: sc.hint,
        icon: "sliders",
        group: "设置",
      });
    }

    return items;
  }, [paletteOpen, activeSessions, nodesData, paletteSearchQuery.data]);

  const handlePaletteSelect = (item: CommandItem) => {
    if (item.id.startsWith("nav:")) {
      navigate(item.id.slice(4));
      return;
    }
    if (item.id === "action:new-session") {
      navigate("/workspace?new=1");
      return;
    }
    if (item.id === "action:shortcuts") {
      setShortcutsOpen(true);
      return;
    }
    if (item.id.startsWith("session:")) {
      navigate(`/workspace?session=${encodeURIComponent(item.id.slice(8))}`);
      return;
    }
    if (item.id.startsWith("settings:")) {
      navigate(`/settings?tab=${encodeURIComponent(item.id.slice(9))}`, {
        state: { backgroundLocation: location },
      });
      return;
    }
    if (item.id.startsWith("node:")) {
      navigate(`/fleet?node=${encodeURIComponent(item.id.slice(5))}`);
    }
  };

  const openSettings = () => {
    navigate("/settings", { state: { backgroundLocation: location } });
  };

  const sseLabel =
    sseStatus === "online"
      ? "实时连接"
      : sseStatus === "connecting"
        ? "连接中"
        : "已断开";

  const sidebarContent = (isMobile: boolean) => (
    <div className="flex h-full flex-col border-r border-[var(--fleet-border)] bg-[var(--fleet-sidebar)] text-[var(--fleet-text)]">
      <div className={`relative flex h-14 items-center border-b border-zinc-100 dark:border-zinc-800 shrink-0 ${isMobile ? "justify-between px-3" : "pl-12 pr-3"}`}>
        <button
          type="button"
          onClick={() => navigate("/workspace")}
          className={`${collapsed && !isMobile ? "hidden" : "flex"} items-center gap-2.5 min-w-0 text-left`}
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
            className="absolute left-3 top-1/2 -translate-y-1/2 hidden lg:inline-flex p-1.5 rounded-lg text-zinc-400 hover:text-zinc-700 dark:hover:text-zinc-200 hover:bg-zinc-100 dark:hover:bg-zinc-800"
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
                  ? "bg-[var(--fleet-hover)] text-[var(--fleet-text)] shadow-[inset_3px_0_0_var(--fleet-accent)]"
                  : "text-[var(--fleet-muted)] hover:bg-[var(--fleet-hover)] hover:text-[var(--fleet-text)]"
              } ${collapsed && !isMobile ? "justify-center px-2" : ""}`
            }
          >
            <UiIcon name={item.icon} size={18} className="shrink-0" />
            {(!collapsed || isMobile) && <span className="truncate">{item.label}</span>}
          </NavLink>
        ))}
      </nav>

      <div className="border-t border-[var(--fleet-border)] p-3 text-[11px] text-[var(--fleet-muted)]">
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
      <div ref={accountMenuRef} className={`relative flex items-center gap-1 border-t border-[var(--fleet-border)] p-2 ${collapsed && !isMobile ? "flex-col" : ""}`}>
        <button type="button" aria-label="设置" title="设置" onClick={openSettings} className="grid h-9 w-9 shrink-0 place-items-center rounded-xl text-[var(--fleet-muted)] transition-colors hover:bg-[var(--fleet-hover)] hover:text-[var(--fleet-text)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-[var(--fleet-accent)]">
          <UiIcon name="settings" size={17} />
        </button>
        <button type="button" aria-label="账号菜单" aria-expanded={accountMenuOpen} title={user.display_name || user.username} onClick={() => setAccountMenuOpen((open) => !open)} className="grid h-9 w-9 shrink-0 place-items-center rounded-xl border border-[var(--fleet-border)] bg-[var(--fleet-panel)] text-[var(--fleet-link)] transition-colors hover:bg-[var(--fleet-hover)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-[var(--fleet-accent)]">
          <UiIcon name="user" size={16} />
        </button>
        {accountMenuOpen && (
          <div role="menu" className={`absolute bottom-12 z-40 w-56 rounded-2xl border border-[var(--fleet-border)] bg-[var(--fleet-panel)] p-2 shadow-xl ${collapsed && !isMobile ? "left-12" : "left-2"}`}>
            <div className="border-b border-[var(--fleet-border)] px-2 py-2">
              <p className="truncate text-xs font-semibold text-[var(--fleet-text)]">{user.display_name || user.username}</p>
              <p className="mt-0.5 text-[10px] uppercase text-[var(--fleet-muted)]">{user.role}</p>
            </div>
            <button type="button" role="menuitem" onClick={() => logoutMutation.mutate()} disabled={logoutMutation.isPending} className="mt-1 flex min-h-9 w-full items-center gap-2 rounded-xl px-2 text-left text-xs text-[var(--fleet-muted)] hover:bg-[var(--fleet-hover)] hover:text-[var(--fleet-text)] disabled:opacity-50">
              <UiIcon name="arrow-right" size={14} />退出登录
            </button>
          </div>
        )}
      </div>
    </div>
  );

  return (
    <div className="flex h-screen w-screen overflow-hidden bg-[var(--fleet-canvas)] text-[var(--fleet-text)]">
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
        <header className="relative z-30 flex h-14 shrink-0 items-center justify-between gap-3 border-b border-[var(--fleet-border)] bg-[var(--fleet-panel)]/85 backdrop-blur-xl px-4">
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

            <ThemeToggle storageKey="agent-fleet-theme" variant="menu" />

            <button
              type="button"
              onClick={() => setShortcutsOpen(true)}
              aria-label="查看快捷键"
              title="快捷键一览 (?)"
              className="hidden sm:inline-flex h-8 w-8 items-center justify-center rounded-lg border border-zinc-200 dark:border-zinc-700/80 bg-zinc-50 dark:bg-zinc-800/70 font-mono text-xs font-semibold text-zinc-500 dark:text-zinc-400 hover:border-zinc-300 dark:hover:border-zinc-600 hover:text-zinc-800 dark:hover:text-zinc-200 transition-colors"
            >
              ?
            </button>

            <div className="hidden sm:flex items-center gap-2 pl-2 border-l border-[var(--fleet-border)]">
              <div className="hidden sm:flex items-center gap-2 rounded-xl bg-zinc-100 dark:bg-zinc-800/80 px-2.5 py-1">
                <UiIcon name="user" size={13} className="text-indigo-500" />
                <span className="text-xs font-medium text-zinc-800 dark:text-zinc-200 max-w-[110px] truncate">
                  {user.display_name || user.username}
                </span>
                <span className="rounded bg-zinc-200/80 dark:bg-zinc-700 px-1.5 py-0.5 text-[10px] font-mono uppercase text-zinc-600 dark:text-zinc-300">
                  {user.role}
                </span>
              </div>

            </div>
          </div>
        </header>

        <main className="flex-1 min-h-0 overflow-hidden">{children}</main>
      </div>

      {paletteOpen && (
        <Suspense fallback={null}>
          <CommandPalette
            isOpen={paletteOpen}
            onClose={() => setPaletteOpen(false)}
            items={commandItems}
            onSelect={handlePaletteSelect}
            onQueryChange={setPaletteQuery}
            placeholder="输入页面、会话名称或节点名..."
          />
        </Suspense>
      )}

      {shortcutsOpen && (
        <Suspense fallback={null}>
          <KeyboardShortcutsModal
            isOpen={shortcutsOpen}
            onClose={() => setShortcutsOpen(false)}
          />
        </Suspense>
      )}
    </div>
  );
};
