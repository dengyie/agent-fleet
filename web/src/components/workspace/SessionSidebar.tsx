import React, { useEffect, useMemo, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../../api/client";
import type { Engine, NodeRecord, SessionSummary, TranscriptEvent, UserInfo } from "../../api/types";
import { formatEngine, formatRelativeTime } from "../../utils/format";
import { ChatSessionList, type ChatSessionItem } from "../ui/ChatSessionList";
import { SearchInput } from "../ui/SearchInput";
import StatusCountTabs from "../ui/StatusCountTabs";
import { Tag } from "../ui/Tag";
import { UiIcon } from "../ui/UiIcon";

export type FilterTab = "all" | "running" | "pending";
export type EngineFilter = "all" | Engine;

const ENGINE_PILLS: Array<{ id: EngineFilter; label: string }> = [
  { id: "all", label: "全部" },
  { id: "claude_code", label: "Claude" },
  { id: "codex", label: "Codex" },
  { id: "zcode", label: "ZCode" },
  { id: "hermes", label: "Hermes" },
  { id: "agy", label: "Native AGY" },
];

export interface SessionSidebarProps {
  sessions: SessionSummary[];
  directoryLoading?: boolean;
  directoryError?: string;
  hasMore?: boolean;
  loadingMore?: boolean;
  onLoadMore?: () => void;
  onRefresh?: () => void;
  nodes: NodeRecord[];
  activeSessionId: string | null;
  user: UserInfo;
  mode?: "sessions" | "assistant";
  onModeChange?: (mode: "sessions" | "assistant") => void;
  assistantSessions?: SessionSummary[];
  activeAssistantSessionId?: string | null;
  onSelectAssistantSession?: (sessionId: string) => void;
  onNewAssistantSession?: () => void;
  onSelectSession: (sessionId: string) => void;
  onNewSession: () => void;
  onOpenSettings: () => void;
  showArchived?: boolean;
  archivedCount?: number;
  onToggleShowArchived?: () => void;
  onArchiveSession?: (sessionId: string, archived: boolean) => void;
  archivingSessionId?: string | null;
  onPinSession?: (sessionId: string, pinned: boolean) => void;
  pinningSessionId?: string | null;
  onBatchArchive?: (req: {
    session_ids?: string[];
    older_than_days?: number;
    engine?: string;
    status?: string;
    archived?: boolean;
    cleanup_worktree?: boolean;
  }) => Promise<{
    affected: number;
    worktrees_cleaned?: number;
    worktrees_already_gone?: number;
    worktrees_skipped_dirty?: number;
    worktrees_failed?: number;
  }>;
  batchArchiving?: boolean;
}

function extractSnippet(payload: unknown): string {
  if (typeof payload === "string") return payload;
  if (payload && typeof payload === "object") {
    const obj = payload as Record<string, unknown>;
    for (const key of ["text", "content", "delta", "message", "summary"]) {
      if (typeof obj[key] === "string") return obj[key] as string;
    }
  }
  return "";
}

export const SessionSidebar: React.FC<SessionSidebarProps> = React.memo(({
  sessions,
  directoryLoading, directoryError, hasMore, loadingMore, onLoadMore, onRefresh,
  nodes,
  activeSessionId,
  user,
  mode = "sessions",
  onModeChange,
  assistantSessions = [],
  activeAssistantSessionId = null,
  onSelectAssistantSession,
  onNewAssistantSession,
  onSelectSession,
  onNewSession,
  onOpenSettings,
  showArchived = false,
  archivedCount = 0,
  onToggleShowArchived,
  onArchiveSession,
  archivingSessionId = null,
  onPinSession,
  pinningSessionId = null,
  onBatchArchive,
  batchArchiving = false,
}) => {
  const [activeTab, setActiveTab] = useState<FilterTab>("all");
  const [nodeFilter, setNodeFilter] = useState<string>("all");
  const [engineFilter, setEngineFilter] = useState<EngineFilter>("all");
  const [searchInput, setSearchInput] = useState("");
  const [debouncedQuery, setDebouncedQuery] = useState("");
  const [cleanupOpen, setCleanupOpen] = useState(false);
  const [batchCleanupWorktree, setBatchCleanupWorktree] = useState(true);
  const [batchFeedback, setBatchFeedback] = useState<{
    text: string;
    error?: boolean;
  } | null>(null);
  const cleanupRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!cleanupOpen) return;
    const handleOutside = (e: MouseEvent) => {
      if (cleanupRef.current && !cleanupRef.current.contains(e.target as Node)) {
        setCleanupOpen(false);
      }
    };
    const handleEscape = (e: KeyboardEvent) => {
      if (e.key === "Escape") setCleanupOpen(false);
    };
    document.addEventListener("mousedown", handleOutside);
    document.addEventListener("keydown", handleEscape);
    return () => {
      document.removeEventListener("mousedown", handleOutside);
      document.removeEventListener("keydown", handleEscape);
    };
  }, [cleanupOpen]);

  const handleBatchPreset = async (days: number) => {
    if (!onBatchArchive || batchArchiving) return;
    setBatchFeedback(null);
    try {
      const res = await onBatchArchive({
        older_than_days: days,
        archived: true,
        cleanup_worktree: batchCleanupWorktree,
      });
      const count = res?.affected ?? 0;
      const cleaned = res?.worktrees_cleaned ?? 0;
      const skippedDirty = res?.worktrees_skipped_dirty ?? 0;
      const failed = res?.worktrees_failed ?? 0;
      const wtParts: string[] = [];
      if (cleaned > 0) wtParts.push(`清理 ${cleaned} 个 Worktree`);
      if (skippedDirty > 0) wtParts.push(`跳过 ${skippedDirty} 个未提交修改`);
      if (failed > 0) wtParts.push(`${failed} 个清理失败`);
      const wtSuffix = wtParts.length > 0 ? `（${wtParts.join("，")}）` : "";
      setBatchFeedback({
        text:
          count > 0
            ? `已归档 ${count} 个 ${days} 天前空闲会话${wtSuffix}`
            : `暂无超过 ${days} 天的空闲会话可归档`,
      });
    } catch (err) {
      setBatchFeedback({
        text: err instanceof Error ? err.message : "批量归档失败",
        error: true,
      });
    }
  };

  useEffect(() => {
    const trimmed = searchInput.trim();
    if (!trimmed) {
      setDebouncedQuery("");
      return;
    }
    const timer = window.setTimeout(() => {
      setDebouncedQuery(trimmed);
    }, 250);
    return () => window.clearTimeout(timer);
  }, [searchInput]);

  const searchQuery = useQuery({
    queryKey: ["sessions-search", debouncedQuery],
    queryFn: () => api.searchSessions(debouncedQuery, 20),
    enabled: debouncedQuery.length > 0,
  });

  const nodeById = useMemo(() => {
    const map = new Map<string, NodeRecord>();
    for (const n of nodes) map.set(n.id, n);
    return map;
  }, [nodes]);

  const sessionById = useMemo(() => {
    const map = new Map<string, SessionSummary>();
    for (const s of sessions) map.set(s.id, s);
    return map;
  }, [sessions]);

  const searchHits = useMemo(() => {
    if (!debouncedQuery || !searchQuery.data) return [];
    const seen = new Set<string>();
    const hits: Array<{
      sessionId: string;
      title: string;
      engine?: Engine;
      snippet: string;
    }> = [];

    for (const s of searchQuery.data.sessions ?? []) {
      if (seen.has(s.id)) continue;
      seen.add(s.id);
      hits.push({
        sessionId: s.id,
        title: s.title || formatEngine(s.engine),
        engine: s.engine,
        snippet: s.project || "",
      });
    }

    for (const ev of searchQuery.data.events ?? ([] as TranscriptEvent[])) {
      if (!ev.session_id || seen.has(ev.session_id)) continue;
      seen.add(ev.session_id);
      const sess = sessionById.get(ev.session_id);
      hits.push({
        sessionId: ev.session_id,
        title: sess?.title || (sess ? formatEngine(sess.engine) : ev.session_id.slice(0, 8)),
        engine: sess?.engine,
        snippet: extractSnippet(ev.payload).slice(0, 90),
      });
    }

    return hits;
  }, [debouncedQuery, searchQuery.data, sessionById]);

  // Apply node and engine filters before computing status tab counts
  const scopedSessions = useMemo(() => {
    return sessions.filter((s) => {
      if (nodeFilter !== "all" && s.node_id !== nodeFilter) return false;
      if (engineFilter !== "all" && s.engine !== engineFilter) return false;
      return true;
    });
  }, [sessions, nodeFilter, engineFilter]);

  const { runningCount, pendingCount } = useMemo(() => {
    let running = 0;
    let pending = 0;
    for (const s of scopedSessions) {
      if (s.status === "running") {
        running += 1;
      } else if (
        s.status === "waiting_approval" ||
        s.status === "waiting_input" ||
        s.status === "error"
      ) {
        pending += 1;
      }
    }
    return { runningCount: running, pendingCount: pending };
  }, [scopedSessions]);

  const filteredSessions = useMemo(() => {
    const base =
      activeTab === "running"
        ? scopedSessions.filter((s) => s.status === "running")
        : activeTab === "pending"
          ? scopedSessions.filter(
              (s) =>
                s.status === "waiting_approval" ||
                s.status === "waiting_input" ||
                s.status === "error"
            )
          : scopedSessions;
    const pinned: SessionSummary[] = [];
    const others: SessionSummary[] = [];
    for (const s of base) {
      if (!s.archived && s.pinned) {
        pinned.push(s);
      } else {
        others.push(s);
      }
    }
    return [...pinned, ...others];
  }, [scopedSessions, activeTab]);

  const chatSessionItems = useMemo<ChatSessionItem[]>(() => {
    return filteredSessions.map((s) => {
      const nodeName = s.node_id ? nodeById.get(s.node_id)?.name : undefined;
      const isNativeTerminal = s.source === "native_agent" && Boolean(s.native_id);
      const isArchived = Boolean(s.archived);
      const isPinned = Boolean(s.pinned);
      const group = isArchived
        ? "已归档"
        : isPinned
          ? "已置顶"
          : s.status === "running"
            ? "运行中"
            : s.status === "waiting_approval"
              ? "待审批"
              : s.status === "waiting_input"
                ? "等待回复"
                : "最近会话";

      const actionButtons: React.ReactNode[] = [];
      if (!isArchived && onPinSession) {
        actionButtons.push(
          <button
            key="pin"
            type="button"
            disabled={pinningSessionId === s.id}
            onClick={(e) => {
              e.stopPropagation();
              onPinSession(s.id, !isPinned);
            }}
            aria-label={isPinned ? "取消置顶" : "置顶会话"}
            aria-pressed={isPinned}
            title={isPinned ? "取消置顶" : "置顶会话"}
            className={`rounded-md border px-1 py-0.5 transition-all shrink-0 disabled:opacity-40 ${
              isPinned
                ? "border-amber-300/80 dark:border-amber-700/80 bg-amber-50/90 dark:bg-amber-950/50 text-amber-500 opacity-100"
                : "opacity-70 group-hover:opacity-100 focus:opacity-100 border-zinc-200/80 dark:border-zinc-700/80 bg-white/80 dark:bg-zinc-900/80 text-zinc-400 hover:border-amber-400 hover:text-amber-500 dark:text-zinc-500 dark:hover:text-amber-400"
            }`}
          >
            <UiIcon name="star" size={11} />
          </button>
        );
      }
      if (onArchiveSession) {
        actionButtons.push(
          <button
            key="archive"
            type="button"
            disabled={archivingSessionId === s.id}
            onClick={(e) => {
              e.stopPropagation();
              onArchiveSession(s.id, !isArchived);
            }}
            title={isArchived ? "恢复该会话" : "归档该会话"}
            className="opacity-70 group-hover:opacity-100 focus:opacity-100 rounded-md border border-zinc-200/80 dark:border-zinc-700/80 bg-white/80 dark:bg-zinc-900/80 px-1.5 py-0.5 text-[10px] font-medium text-zinc-500 hover:border-indigo-400 hover:text-indigo-600 dark:text-zinc-400 dark:hover:text-indigo-300 transition-all shrink-0 disabled:opacity-40"
          >
            {isArchived ? "恢复" : "归档"}
          </button>
        );
      }

      return {
        id: s.id,
        title: s.title || `${formatEngine(s.engine)} · ${s.project || s.id.slice(0, 8)}`,
        timeLabel: `${formatEngine(s.engine)}${nodeName ? ` · ${nodeName}` : ""} · ${formatRelativeTime(
          s.updated_at
        )}`,
        group,
        badge: (
          <>
            {isNativeTerminal ? (
              <Tag label="本地终端 · 可接管" tone="amber" size="sm" icon="terminal" />
            ) : (
              <Tag
                label={s.source === "muse" ? "Muse" : "Web 会话"}
                tone={s.source === "muse" ? "sky" : "indigo"}
                size="sm"
                icon="globe"
              />
            )}
            {s.use_worktree && (
              <Tag label="worktree" tone="neutral" size="sm" icon="git-branch" />
            )}
            {isArchived && <Tag label="已归档" tone="neutral" size="sm" />}
          </>
        ),
        actions:
          actionButtons.length > 0 ? (
            <div className="flex items-center gap-1">{actionButtons}</div>
          ) : undefined,
      };
    });
  }, [filteredSessions, nodeById, onArchiveSession, archivingSessionId, onPinSession, pinningSessionId]);

  const assistantSessionItems = useMemo<ChatSessionItem[]>(() => {
    return assistantSessions.map((s) => ({
      id: s.id,
      title: s.title || "Hub Assistant",
      timeLabel: formatRelativeTime(s.updated_at),
      group: "主助手对话",
      badge: <Tag label="Hub 主助手" tone="indigo" size="sm" icon="sparkles" />,
    }));
  }, [assistantSessions]);

  return (
    <div className="flex h-full flex-col gap-2 p-3 bg-[var(--fleet-sidebar)] border-r border-[var(--fleet-border)]">
      {onModeChange && (
        <div
          role="tablist"
          aria-label="工作台模式切换"
          className="grid grid-cols-2 gap-1 rounded-xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-1"
        >
          <button
            type="button"
            role="tab"
            aria-selected={mode === "sessions"}
            onClick={() => onModeChange("sessions")}
            className={`inline-flex items-center justify-center gap-1.5 rounded-lg px-2 py-1.5 text-[11px] font-semibold transition-colors ${
              mode === "sessions"
                ? "bg-zinc-900 dark:bg-zinc-100 text-white dark:text-zinc-900 shadow-sm"
                : "text-zinc-600 dark:text-zinc-400 hover:text-zinc-900 dark:hover:text-zinc-100"
            }`}
          >
            <UiIcon name="terminal" size={12} />
            <span>节点会话</span>
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={mode === "assistant"}
            onClick={() => onModeChange("assistant")}
            className={`inline-flex items-center justify-center gap-1.5 rounded-lg px-2 py-1.5 text-[11px] font-semibold transition-colors ${
              mode === "assistant"
                ? "bg-indigo-600 text-white shadow-sm"
                : "text-zinc-600 dark:text-zinc-400 hover:text-zinc-900 dark:hover:text-zinc-100"
            }`}
          >
            <UiIcon name="sparkles" size={12} />
            <span>主助手</span>
          </button>
        </div>
      )}

      {mode === "assistant" ? (
        <>
          <button
            type="button"
            onClick={onNewAssistantSession}
            className="flex items-center justify-center gap-2 rounded-xl bg-indigo-600 hover:bg-indigo-500 px-3 py-2 text-xs font-semibold text-white shadow-sm transition-colors"
          >
            <UiIcon name="plus" size={14} />
            <span>新建主助手对话</span>
          </button>

          <ChatSessionList
            sessions={assistantSessionItems}
            activeId={activeAssistantSessionId}
            onSelect={(item) => onSelectAssistantSession?.(String(item.id))}
            title="主助手会话"
            emptyText="暂无主助手对话，点击上方按钮新建"
            user={{
              name: user.display_name || user.username,
              email: `@${user.username}`,
            }}
            onUserClick={onOpenSettings}
            className="flex-1 !w-full min-h-0"
          />
        </>
      ) : (
        <>
          <button
            type="button"
            onClick={onNewSession}
            className="flex items-center justify-center gap-2 rounded-xl bg-indigo-600 hover:bg-indigo-500 px-3 py-2 text-xs font-semibold text-white shadow-sm transition-colors"
          >
            <UiIcon name="plus" size={14} />
            <span>新建对话</span>
          </button>

      {/* FTS5 Search Input + Quick Jump */}
      <div className="relative">
        <SearchInput
          value={searchInput}
          onChange={setSearchInput}
          onSearch={(val) => setDebouncedQuery(val.trim())}
          onClear={() => setDebouncedQuery("")}
          loading={searchQuery.isFetching}
          placeholder="FTS5 全文检索会话..."
        />
        {debouncedQuery.length > 0 && (
          <div className="absolute left-0 right-0 top-full z-20 mt-1 max-h-56 overflow-y-auto rounded-xl border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 shadow-xl">
            <div className="flex items-center justify-between border-b border-zinc-100 dark:border-zinc-800 px-2.5 py-1.5 text-[10px] text-zinc-400">
              <span>检索结果 ({searchHits.length})</span>
              <button
                type="button"
                onClick={() => {
                  setSearchInput("");
                  setDebouncedQuery("");
                }}
                className="hover:text-zinc-600 dark:hover:text-zinc-200"
              >
                收起
              </button>
            </div>
            {searchHits.length === 0 ? (
              <div className="px-3 py-4 text-center text-[11px] text-zinc-400">
                {searchQuery.isFetching ? "检索中..." : "未找到匹配的会话记录"}
              </div>
            ) : (
              <ul className="divide-y divide-zinc-100 dark:divide-zinc-800">
                {searchHits.map((hit) => (
                  <li key={hit.sessionId}>
                    <button
                      type="button"
                      onClick={() => {
                        onSelectSession(hit.sessionId);
                        setSearchInput("");
                        setDebouncedQuery("");
                      }}
                      className="flex w-full flex-col gap-0.5 px-2.5 py-2 text-left hover:bg-indigo-50/70 dark:hover:bg-indigo-950/40 transition-colors"
                    >
                      <div className="flex items-center justify-between gap-1.5">
                        <span className="truncate text-xs font-medium text-zinc-800 dark:text-zinc-100">
                          {hit.title}
                        </span>
                        {hit.engine && (
                          <span className="shrink-0 rounded bg-zinc-100 dark:bg-zinc-800 px-1 py-0.5 font-mono text-[9px] text-zinc-500">
                            {formatEngine(hit.engine)}
                          </span>
                        )}
                      </div>
                      {hit.snippet && (
                        <span className="truncate text-[10.5px] text-zinc-500 dark:text-zinc-400">
                          {hit.snippet}
                        </span>
                      )}
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}
      </div>

      {/* Node Filter Dropdown */}
      <select
        value={nodeFilter}
        onChange={(e) => setNodeFilter(e.target.value)}
        aria-label="按节点筛选"
        className="w-full rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1.5 text-xs text-zinc-700 dark:text-zinc-200 focus:border-indigo-500 focus:outline-none"
      >
        <option value="all">全部节点 ({nodes.length})</option>
        {nodes.map((n) => (
          <option key={n.id} value={n.id}>
            {n.name} ({n.status === "online" ? "在线" : "离线"})
          </option>
        ))}
      </select>

      {/* Engine Filter Pills */}
      <div className="flex flex-wrap gap-1" role="group" aria-label="按引擎筛选">
        {ENGINE_PILLS.map((pill) => {
          const active = engineFilter === pill.id;
          return (
            <button
              key={pill.id}
              type="button"
              onClick={() => setEngineFilter(pill.id)}
              aria-pressed={active}
              className={`rounded-full px-2 py-0.5 text-[10.5px] font-medium transition-colors ${
                active
                  ? "bg-indigo-600 text-white"
                  : "bg-zinc-200/70 dark:bg-zinc-800 text-zinc-600 dark:text-zinc-300 hover:bg-zinc-300/70 dark:hover:bg-zinc-700"
              }`}
            >
              {pill.label}
            </button>
          );
        })}
      </div>

      <StatusCountTabs
        size="sm"
        fullWidth
        value={activeTab}
        onChange={(id) => setActiveTab(id as FilterTab)}
        tabs={[
          { id: "all", label: "全部", count: scopedSessions.length },
          { id: "running", label: "运行中", count: runningCount },
          { id: "pending", label: "待处理", count: pendingCount },
        ]}
      />

      {/* Archive filter toggle & Batch cleanup popover */}
      {(onToggleShowArchived || onBatchArchive) && (
        <div className="flex items-center justify-between gap-1.5">
          {onToggleShowArchived ? (
            <button
              type="button"
              onClick={onToggleShowArchived}
              aria-pressed={showArchived}
              className={`inline-flex items-center gap-1 rounded-lg border px-2 py-1 text-[10.5px] font-medium transition-colors ${
                showArchived
                  ? "border-indigo-500 bg-indigo-50 dark:bg-indigo-950/50 text-indigo-700 dark:text-indigo-300"
                  : "border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 text-zinc-600 dark:text-zinc-300 hover:bg-zinc-100 dark:hover:bg-zinc-800"
              }`}
            >
              <UiIcon name="layers" size={11} />
              <span>已归档 ({archivedCount})</span>
            </button>
          ) : (
            <span />
          )}

          {onBatchArchive && (
            <div className="relative" ref={cleanupRef}>
              <button
                type="button"
                onClick={() => {
                  setBatchFeedback(null);
                  setCleanupOpen((v) => !v);
                }}
                aria-expanded={cleanupOpen}
                className="inline-flex items-center gap-1 rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2 py-1 text-[10.5px] font-medium text-zinc-600 dark:text-zinc-300 hover:bg-zinc-100 dark:hover:bg-zinc-800 transition-colors"
              >
                <UiIcon name="trash" size={11} />
                <span>批量清理</span>
              </button>

              {cleanupOpen && (
                <div
                  role="dialog"
                  aria-label="批量清理空闲会话"
                  className="absolute right-0 top-full z-30 mt-1 w-56 rounded-xl border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 p-2.5 shadow-xl space-y-2"
                >
                  <div className="flex items-center justify-between border-b border-zinc-100 dark:border-zinc-800 pb-1.5">
                    <span className="text-[11px] font-semibold text-zinc-800 dark:text-zinc-100">
                      批量归档空闲会话
                    </span>
                    <button
                      type="button"
                      onClick={() => setCleanupOpen(false)}
                      aria-label="关闭批量清理"
                      className="rounded p-0.5 text-zinc-400 hover:text-zinc-600 dark:hover:text-zinc-200"
                    >
                      <UiIcon name="x" size={12} />
                    </button>
                  </div>

                  <label className="flex items-start gap-2 rounded-lg border border-zinc-200/80 dark:border-zinc-800 bg-zinc-50/70 dark:bg-zinc-950/60 px-2 py-1.5 text-[10.5px] text-zinc-700 dark:text-zinc-300 cursor-pointer">
                    <input
                      type="checkbox"
                      checked={batchCleanupWorktree}
                      disabled={batchArchiving}
                      onChange={(e) => setBatchCleanupWorktree(e.target.checked)}
                      className="mt-0.5 h-3 w-3 rounded border-zinc-300 text-indigo-600"
                    />
                    <span>同时清理干净的托管 Worktree</span>
                  </label>

                  <div className="space-y-1">
                    {[7, 14, 30].map((days) => (
                      <button
                        key={days}
                        type="button"
                        disabled={batchArchiving}
                        onClick={() => void handleBatchPreset(days)}
                        className="flex w-full items-center justify-between rounded-lg border border-zinc-200/80 dark:border-zinc-800 bg-zinc-50/70 dark:bg-zinc-950/60 px-2.5 py-1.5 text-left text-[11px] font-medium text-zinc-700 dark:text-zinc-200 hover:border-indigo-400 hover:bg-indigo-50/60 dark:hover:bg-indigo-950/40 disabled:opacity-50 transition-colors"
                      >
                        <span>归档 {days} 天前空闲会话</span>
                        <UiIcon name="chevron-right" size={12} className="text-zinc-400" />
                      </button>
                    ))}
                  </div>

                  {batchFeedback && (
                    <div
                      className={`rounded-lg px-2 py-1.5 text-[10.5px] ${
                        batchFeedback.error
                          ? "bg-rose-50 dark:bg-rose-950/40 text-rose-600 dark:text-rose-300"
                          : "bg-emerald-50 dark:bg-emerald-950/40 text-emerald-700 dark:text-emerald-300"
                      }`}
                    >
                      {batchFeedback.text}
                    </div>
                  )}
                </div>
              )}
            </div>
          )}
        </div>
      )}

      <div className="space-y-1 text-[11px] text-zinc-500" aria-live="polite">
        <div className="flex justify-between"><span>{directoryLoading ? "正在加载会话…" : "统计与筛选基于已加载会话"}</span><button type="button" onClick={onRefresh} className="underline">刷新目录</button></div>
        {directoryError && <p role="alert">目录加载失败：{directoryError}。请刷新目录重试。</p>}
        {hasMore && <button type="button" disabled={loadingMore} onClick={onLoadMore} className="w-full rounded-lg border border-zinc-300 dark:border-zinc-700 p-2 disabled:opacity-50">{loadingMore ? "正在加载…" : "加载更多会话"}</button>}
      </div>
      <ChatSessionList
        sessions={chatSessionItems}
        activeId={activeSessionId}
        onSelect={(item) => onSelectSession(String(item.id))}
        title="会话列表"
        emptyText="暂无符合条件的会话"
        user={{
          name: user.display_name || user.username,
          email: `@${user.username}`,
        }}
        onUserClick={onOpenSettings}
        className="flex-1 !w-full min-h-0"
      />
        </>
      )}
    </div>
  );
});
SessionSidebar.displayName = "SessionSidebar";

export default SessionSidebar;
