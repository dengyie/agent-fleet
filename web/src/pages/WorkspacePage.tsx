import React, { Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useLocation, useNavigate, useSearchParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import type { NodeRecord, SessionSummary, UserInfo } from "../api/types";
import { useSessionDirectory } from "../hooks/useSessionDirectory";
import { UiIcon } from "../components/ui/UiIcon";
import {
  buildSessionCloneDraft,
  type SessionCloneDraft,
} from "../components/workspace/sessionClone";
import { SessionPane } from "../components/workspace/SessionPane";
import { SessionSidebar } from "../components/workspace/SessionSidebar";

const ArchiveSessionModal = React.lazy(() =>
  import("../components/workspace/ArchiveSessionModal").then((m) => ({
    default: m.ArchiveSessionModal,
  }))
);
const DiffReviewDrawer = React.lazy(() =>
  import("../components/workspace/DiffReviewDrawer").then((m) => ({
    default: m.DiffReviewDrawer,
  }))
);
const HubAssistantPane = React.lazy(() =>
  import("../components/workspace/HubAssistantPane").then((m) => ({
    default: m.HubAssistantPane,
  }))
);
const NewSessionModal = React.lazy(() =>
  import("../components/workspace/NewSessionModal").then((m) => ({
    default: m.NewSessionModal,
  }))
);

export interface WorkspacePageProps {
  user: UserInfo;
}

export const WorkspacePage: React.FC<WorkspacePageProps> = ({ user }) => {
  const navigate = useNavigate();
  const location = useLocation();
  const queryClient = useQueryClient();
  const [searchParams, setSearchParams] = useSearchParams();

  const [sidebarMode, setSidebarMode] = useState<"sessions" | "assistant">(
    searchParams.get("mode") === "assistant" ? "assistant" : "sessions"
  );
  const [activeAssistantId, setActiveAssistantId] = useState<string | null>(
    searchParams.get("assistant")
  );
  const [mobileListOpen, setMobileListOpen] = useState(false);
  const [newModalOpen, setNewModalOpen] = useState(false);
  const [cloneDraft, setCloneDraft] = useState<SessionCloneDraft | null>(null);
  const [splitMode, setSplitMode] = useState(false);
  const [focusedPane, setFocusedPane] = useState<0 | 1>(0);
  const [secondarySessionId, setSecondarySessionId] = useState<string | null>(null);
  const [diffDrawerOpen, setDiffDrawerOpen] = useState(false);
  const [showArchived, setShowArchived] = useState(false);
  const [justCreatedSession, setJustCreatedSession] = useState<SessionSummary | null>(null);
  const [archiveTarget, setArchiveTarget] = useState<SessionSummary | null>(null);
  const [archiveCleanupWorktree, setArchiveCleanupWorktree] = useState(true);
  const [archiveDirtyPrompt, setArchiveDirtyPrompt] = useState<string | null>(null);
  const [archiveFeedback, setArchiveFeedback] = useState<{
    text: string;
    isError?: boolean;
  } | null>(null);

  const directory = useSessionDirectory();

  const archiveMutation = useMutation({
    mutationFn: ({
      sessionId,
      archived,
      cleanupWorktree,
    }: {
      sessionId: string;
      archived: boolean;
      cleanupWorktree?: boolean;
    }) =>
      api.archiveSession(
        sessionId,
        archived,
        cleanupWorktree ? { cleanup_worktree: true } : undefined
      ),
    onSuccess: (res, vars) => {
      void queryClient.invalidateQueries({ queryKey: ["session-directory"] });
      void queryClient.invalidateQueries({ queryKey: ["session-detail", vars.sessionId] });
      if (vars.archived && vars.cleanupWorktree) {
        const out = res?.worktree_cleanup;
        if (out?.dirty && !out.removed) {
          setArchiveDirtyPrompt(
            out.message || "托管 Worktree 中存在未提交修改或未跟踪文件。"
          );
          return;
        }
        setArchiveTarget(null);
        setArchiveDirtyPrompt(null);
        if (out?.removed) {
          setArchiveFeedback({ text: "已归档会话并清理托管 Worktree" });
        } else if (out?.already_gone) {
          setArchiveFeedback({ text: "已归档会话（托管 Worktree 目录已不存在）" });
        } else if (out?.message?.trim()) {
          setArchiveFeedback({
            text: `已归档会话（Worktree 清理提示：${out.message.trim()}）`,
          });
        } else {
          setArchiveFeedback({ text: "已归档会话" });
        }
      } else if (archiveTarget?.id === vars.sessionId) {
        setArchiveTarget(null);
        setArchiveDirtyPrompt(null);
        setArchiveFeedback({ text: "已归档会话" });
      }
    },
    onError: (err) => {
      setArchiveTarget(null);
      setArchiveDirtyPrompt(null);
      setArchiveFeedback({
        text: err instanceof Error ? err.message : "归档会话失败",
        isError: true,
      });
    },
  });

  const forceWorktreeCleanupMutation = useMutation({
    mutationFn: (sessionId: string) =>
      api.cleanupSessionWorktree(sessionId, { force: true }),
    onSuccess: (_res, sessionId) => {
      void queryClient.invalidateQueries({ queryKey: ["session-directory"] });
      void queryClient.invalidateQueries({ queryKey: ["session-detail", sessionId] });
      setArchiveTarget(null);
      setArchiveDirtyPrompt(null);
      setArchiveFeedback({ text: "已归档会话并强制清理托管 Worktree" });
    },
    onError: (err) => {
      setArchiveTarget(null);
      setArchiveDirtyPrompt(null);
      setArchiveFeedback({
        text: err instanceof Error ? err.message : "强制清理托管 Worktree 失败",
        isError: true,
      });
    },
  });

  const pinMutation = useMutation({
    mutationFn: ({ sessionId, pinned }: { sessionId: string; pinned: boolean }) =>
      api.pinSession(sessionId, pinned),
    onSuccess: (_res, vars) => {
      void queryClient.invalidateQueries({ queryKey: ["session-directory"] });
      void queryClient.invalidateQueries({ queryKey: ["session-detail", vars.sessionId] });
    },
    onError: (err) => {
      setArchiveFeedback({
        text: err instanceof Error ? err.message : "更新置顶状态失败",
        isError: true,
      });
    },
  });

  const batchArchiveMutation = useMutation({
    mutationFn: (req: {
      session_ids?: string[];
      older_than_days?: number;
      engine?: string;
      status?: string;
      archived?: boolean;
      cleanup_worktree?: boolean;
    }) => api.batchArchiveSessions(req),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["session-directory"] });
    },
  });

  const assistantSessionsQuery = useQuery({
    queryKey: ["assistant-sessions"],
    queryFn: () => api.listAssistantSessions(50),
    enabled: sidebarMode === "assistant",
  });

  const nodesQuery = useQuery({
    queryKey: ["nodes"],
    queryFn: api.listNodes,
  });

  const createAssistantMutation = useMutation({
    mutationFn: () => api.createAssistantSession({ title: "Hub 主助手对话" }),
    onSuccess: (res) => {
      void queryClient.invalidateQueries({ queryKey: ["assistant-sessions"] });
      if (res.session?.id) {
        setActiveAssistantId(res.session.id);
        setSidebarMode("assistant");
        setMobileListOpen(false);
      }
    },
  });

  const sessions = useMemo(
    () => {
      const listed = directory.sessions.filter(
        (s) => s.source !== "assistant" && Boolean(s.archived) === showArchived
      );
      if (
        !justCreatedSession ||
        directory.sessions.some((session) => session.id === justCreatedSession.id) ||
        Boolean(justCreatedSession.archived) !== showArchived
      ) {
        return listed;
      }
      return [justCreatedSession, ...listed];
    },
    [directory.sessions, justCreatedSession, showArchived]
  );
  const archivedCount = directory.sessions.filter(session => session.archived).length;
  const assistantSessions = useMemo(
    () => assistantSessionsQuery.data?.sessions ?? [],
    [assistantSessionsQuery.data?.sessions]
  );
  const nodes = useMemo(
    () => nodesQuery.data?.nodes ?? [],
    [nodesQuery.data?.nodes]
  );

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

  // Open new session modal if ?new=1
  useEffect(() => {
    if (searchParams.get("new") === "1") {
      setCloneDraft(null);
      setNewModalOpen(true);
      const next = new URLSearchParams(searchParams);
      next.delete("new");
      setSearchParams(next, { replace: true });
    }
  }, [searchParams, setSearchParams]);

  const paramSessionId = searchParams.get("session");
  const selectedQuery = useQuery({
    queryKey: ["session-detail", paramSessionId],
    queryFn: ({ signal }) => api.getSession(paramSessionId!, signal),
    enabled: Boolean(paramSessionId && !directory.isPending && !sessionById.has(paramSessionId)),
    retry: false,
  });
  const primarySession = useMemo(() => {
    if (paramSessionId && sessionById.has(paramSessionId)) {
      return sessionById.get(paramSessionId)!;
    }
    if (paramSessionId) return selectedQuery.data?.session ?? null;
    if (justCreatedSession && (!paramSessionId || justCreatedSession.id === paramSessionId)) {
      return justCreatedSession;
    }
    if (sessions.length === 0) return null;
    return sessions[0];
  }, [sessions, paramSessionId, sessionById, justCreatedSession, selectedQuery.data]);

  const secondarySelectedQuery = useQuery({
    queryKey: ["session-detail", secondarySessionId],
    queryFn: ({ signal }) => api.getSession(secondarySessionId!, signal),
    enabled: Boolean(
      splitMode &&
        secondarySessionId &&
        !directory.isPending &&
        !sessionById.has(secondarySessionId)
    ),
    retry: false,
  });

  const secondarySession = useMemo(() => {
    if (!splitMode) return null;
    if (secondarySessionId && sessionById.has(secondarySessionId)) {
      return sessionById.get(secondarySessionId)!;
    }
    if (secondarySessionId && secondarySelectedQuery.data?.session) {
      return secondarySelectedQuery.data.session;
    }
    if (sessions.length === 0) return null;
    return (
      sessions.find((s) => s.id !== primarySession?.id) ??
      sessions[0] ??
      null
    );
  }, [
    splitMode,
    sessions,
    secondarySessionId,
    sessionById,
    secondarySelectedQuery.data,
    primarySession,
  ]);

  const activeAssistantSession = useMemo(() => {
    if (assistantSessions.length === 0) return null;
    if (activeAssistantId) {
      const found = assistantSessions.find((s) => s.id === activeAssistantId);
      if (found) return found;
    }
    return assistantSessions[0];
  }, [assistantSessions, activeAssistantId]);

  const activePaneSession =
    splitMode && focusedPane === 1 ? secondarySession : primarySession;

  const handleSelectSession = (sessionId: string) => {
    setSidebarMode("sessions");
    if (splitMode && focusedPane === 1) {
      setSecondarySessionId(sessionId);
    } else {
      setSearchParams({ session: sessionId });
    }
    setMobileListOpen(false);
  };

  const handleToggleSplit = () => {
    setSplitMode((prev) => {
      const next = !prev;
      if (!next) setFocusedPane(0);
      return next;
    });
  };

  const directorySessionsRef = useRef(directory.sessions);
  directorySessionsRef.current = directory.sessions;
  const justCreatedSessionRef = useRef(justCreatedSession);
  justCreatedSessionRef.current = justCreatedSession;

  const handleLoadMore = useCallback(() => {
    void directory.fetchNextPage();
  }, [directory]);
  const handleRefreshDirectory = useCallback(() => {
    void directory.reset();
  }, [directory]);
  const handleModeChange = useCallback((nextMode: "sessions" | "assistant") => {
    setSidebarMode(nextMode);
  }, []);
  const handleSelectAssistantSession = useCallback((id: string) => {
    setSidebarMode("assistant");
    setActiveAssistantId(id);
    setMobileListOpen(false);
  }, []);
  const handleNewAssistantSession = useCallback(() => {
    createAssistantMutation.mutate();
  }, [createAssistantMutation]);
  const handleOpenNewSession = useCallback(() => {
    setSidebarMode("sessions");
    setCloneDraft(null);
    setNewModalOpen(true);
  }, []);
  const handleOpenSettings = useCallback(() => {
    navigate("/settings", { state: { backgroundLocation: location } });
  }, [navigate, location]);
  const handleToggleShowArchived = useCallback(() => {
    setShowArchived((prev) => !prev);
  }, []);
  const handleArchiveSession = useCallback(
    (sessionId: string, archived: boolean) => {
      const target =
        directorySessionsRef.current.find((s) => s.id === sessionId) ??
        (justCreatedSessionRef.current?.id === sessionId
          ? justCreatedSessionRef.current
          : undefined);
      if (archived && target?.use_worktree && target.status !== "running") {
        setArchiveFeedback(null);
        setArchiveDirtyPrompt(null);
        setArchiveCleanupWorktree(true);
        setArchiveTarget(target);
        return;
      }
      archiveMutation.mutate({ sessionId, archived });
    },
    [archiveMutation]
  );
  const handlePinSession = useCallback(
    (sessionId: string, pinned: boolean) => {
      pinMutation.mutate({ sessionId, pinned });
    },
    [pinMutation]
  );
  const handleBatchArchive = useCallback(
    (req: {
      node_id?: string;
      engine?: string;
      project?: string;
      older_than_days?: number;
      archived?: boolean;
      cleanup_worktree?: boolean;
    }) => batchArchiveMutation.mutateAsync(req),
    [batchArchiveMutation]
  );
  const handleTogglePrimaryDiff = useCallback(() => {
    setFocusedPane(0);
    setDiffDrawerOpen((v) => !v);
  }, []);
  const handleToggleSecondaryDiff = useCallback(() => {
    setFocusedPane(1);
    setDiffDrawerOpen((v) => !v);
  }, []);
  const handlePaneNewSession = useCallback(() => {
    setCloneDraft(null);
    setNewModalOpen(true);
  }, []);
  const handleCloneSession = useCallback((sess: SessionSummary) => {
    setCloneDraft(buildSessionCloneDraft(sess));
    setNewModalOpen(true);
  }, []);

  const sidebarNode = (
    <SessionSidebar
      directoryLoading={directory.isPending}
      directoryError={directory.error?.message}
      hasMore={Boolean(directory.hasNextPage)}
      loadingMore={directory.isFetchingNextPage}
      onLoadMore={handleLoadMore}
      onRefresh={handleRefreshDirectory}
      sessions={sessions}
      nodes={nodes}
      activeSessionId={activePaneSession?.id ?? null}
      user={user}
      mode={sidebarMode}
      onModeChange={handleModeChange}
      assistantSessions={assistantSessions}
      activeAssistantSessionId={activeAssistantSession?.id ?? null}
      onSelectAssistantSession={handleSelectAssistantSession}
      onNewAssistantSession={handleNewAssistantSession}
      onSelectSession={handleSelectSession}
      onNewSession={handleOpenNewSession}
      onOpenSettings={handleOpenSettings}
      showArchived={showArchived}
      archivedCount={archivedCount}
      onToggleShowArchived={handleToggleShowArchived}
      onArchiveSession={handleArchiveSession}
      archivingSessionId={
        archiveMutation.isPending ? archiveMutation.variables?.sessionId ?? null : null
      }
      onPinSession={handlePinSession}
      pinningSessionId={
        pinMutation.isPending ? pinMutation.variables?.sessionId ?? null : null
      }
      onBatchArchive={handleBatchArchive}
      batchArchiving={batchArchiveMutation.isPending}
    />
  );

  return (
    <div className="relative flex h-full w-full overflow-hidden">
      {/* Desktop Session Sidebar */}
      <div className="hidden lg:block w-72 shrink-0 h-full">{sidebarNode}</div>

      {/* Mobile Session Drawer */}
      {mobileListOpen && (
        <div className="fixed inset-0 z-40 flex lg:hidden">
          <div
            className="fixed inset-0 bg-black/40"
            onClick={() => setMobileListOpen(false)}
          />
          <div className="relative z-10 w-72 h-full bg-white dark:bg-zinc-950 shadow-2xl">
            {sidebarNode}
          </div>
        </div>
      )}

      {/* Main Workspace Area: Hub Assistant OR Multi-Pane Agent Sessions */}
      {sidebarMode === "assistant" ? (
        <Suspense
          fallback={
            <div className="flex flex-1 items-center justify-center text-xs text-zinc-400">
              <UiIcon name="loader" size={16} className="mr-2 animate-spin text-indigo-500" />
              正在加载 Hub 主助手...
            </div>
          }
        >
          <HubAssistantPane
            session={activeAssistantSession}
            onSessionCreated={(created) => setActiveAssistantId(created.id)}
            onOpenMobileList={() => setMobileListOpen(true)}
          />
        </Suspense>
      ) : (
        <div className="flex flex-1 flex-col min-w-0 h-full overflow-hidden">
        {paramSessionId && !sessionById.has(paramSessionId) && selectedQuery.isError && <div role="alert" className="p-3 text-sm text-rose-600">无法打开所选会话：{selectedQuery.error.message}<button type="button" onClick={() => void selectedQuery.refetch()} className="ml-3 underline">重试</button></div>}
        {/* Workspace Multi-Pane Control Bar */}
        <div className="flex items-center justify-between gap-2 border-b border-zinc-200 dark:border-zinc-800 bg-zinc-50/80 dark:bg-zinc-950/70 px-3 py-1.5 shrink-0">
          <div className="flex items-center gap-2 text-[11px] text-zinc-500 dark:text-zinc-400 min-w-0">
            <button
              type="button"
              onClick={() => setMobileListOpen(true)}
              className="lg:hidden inline-flex items-center gap-1 rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2 py-1 text-[11px] font-medium text-zinc-700 dark:text-zinc-200"
            >
              <UiIcon name="layers" size={12} />
              <span>会话</span>
            </button>
            <span className="hidden sm:inline truncate">
              {splitMode
                ? `双栏分屏 · 当前焦点: 窗格 ${focusedPane + 1}`
                : "单栏工作台"}
            </span>
          </div>

          <div className="flex items-center gap-1.5 shrink-0">
            <div
              role="group"
              aria-label="分屏视图切换"
              className="inline-flex rounded-lg border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 p-0.5"
            >
              <button
                type="button"
                onClick={() => {
                  if (splitMode) handleToggleSplit();
                }}
                aria-pressed={!splitMode}
                className={`inline-flex items-center gap-1 rounded-md px-2 py-0.5 text-[11px] font-medium transition-colors ${
                  !splitMode
                    ? "bg-indigo-600 text-white"
                    : "text-zinc-600 dark:text-zinc-300 hover:text-zinc-900 dark:hover:text-zinc-100"
                }`}
              >
                <UiIcon name="square" size={11} />
                <span>单栏</span>
              </button>
              <button
                type="button"
                onClick={() => {
                  if (!splitMode) handleToggleSplit();
                }}
                aria-pressed={splitMode}
                className={`inline-flex items-center gap-1 rounded-md px-2 py-0.5 text-[11px] font-medium transition-colors ${
                  splitMode
                    ? "bg-indigo-600 text-white"
                    : "text-zinc-600 dark:text-zinc-300 hover:text-zinc-900 dark:hover:text-zinc-100"
                }`}
              >
                <UiIcon name="layers" size={11} />
                <span>双栏分屏</span>
              </button>
            </div>

            {activePaneSession && (
              <button
                type="button"
                onClick={() => setDiffDrawerOpen((v) => !v)}
                className={`inline-flex items-center gap-1 rounded-lg border px-2.5 py-1 text-[11px] font-medium transition-colors ${
                  diffDrawerOpen
                    ? "border-indigo-500 bg-indigo-50 dark:bg-indigo-950/50 text-indigo-700 dark:text-indigo-300"
                    : "border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 text-zinc-600 dark:text-zinc-300 hover:bg-zinc-100 dark:hover:bg-zinc-800"
                }`}
              >
                <UiIcon name="git-branch" size={12} />
                <span>{diffDrawerOpen ? "收起 Diff" : "Diff & 评审"}</span>
              </button>
            )}
          </div>
        </div>

        {archiveFeedback && (
          <div
            role={archiveFeedback.isError ? "alert" : "status"}
            className={`flex items-center justify-between gap-2 border-b px-3 py-1.5 text-xs shrink-0 ${
              archiveFeedback.isError
                ? "border-rose-200/80 dark:border-rose-800/60 bg-rose-50/80 dark:bg-rose-950/30 text-rose-700 dark:text-rose-300"
                : "border-emerald-200/80 dark:border-emerald-800/60 bg-emerald-50/80 dark:bg-emerald-950/30 text-emerald-700 dark:text-emerald-300"
            }`}
          >
            <div className="flex items-center gap-1.5 min-w-0">
              <UiIcon
                name={archiveFeedback.isError ? "alert-triangle" : "check-circle"}
                size={13}
                className="shrink-0"
              />
              <span className="truncate">{archiveFeedback.text}</span>
            </div>
            <button
              type="button"
              onClick={() => setArchiveFeedback(null)}
              aria-label="关闭归档提示"
              className="rounded p-0.5 hover:bg-black/5 dark:hover:bg-white/10"
            >
              <UiIcon name="x" size={12} />
            </button>
          </div>
        )}

        {/* Panes + Collapsible Right Diff Drawer */}
        <div className="flex flex-1 min-h-0 overflow-hidden">
          <div
            className={`flex flex-1 min-w-0 h-full ${
              splitMode ? "grid grid-cols-1 xl:grid-cols-2 divide-y xl:divide-y-0 xl:divide-x divide-zinc-200 dark:divide-zinc-800" : ""
            }`}
          >
            {paramSessionId && !primarySession ? (
              <div role="status" className="flex flex-1 items-center justify-center p-8 text-sm text-zinc-500">
                {selectedQuery.isError ? "所选会话暂时不可用，请重试或选择其他会话。" : "正在加载所选会话…"}
              </div>
            ) : <SessionPane
              key={`primary:${user.id}:${primarySession?.id ?? "empty"}`}
              operatorId={user.id}
              session={primarySession}
              node={primarySession?.node_id ? nodeById.get(primarySession.node_id) : undefined}
              allSessions={sessions}
              paneLabel={splitMode ? "窗格 1" : undefined}
              isFocused={focusedPane === 0}
              showFocusRing={splitMode}
              diffDrawerOpen={diffDrawerOpen && (!splitMode || focusedPane === 0)}
              onFocus={() => setFocusedPane(0)}
              onSelectPaneSession={(id) => setSearchParams({ session: id })}
              onToggleDiffDrawer={handleTogglePrimaryDiff}
              onOpenMobileList={() => setMobileListOpen(true)}
              onNewSession={handlePaneNewSession}
              onCloneSession={handleCloneSession}
            />}

            {splitMode && (
              <SessionPane
                key={`secondary:${user.id}:${secondarySession?.id ?? "empty"}`}
                operatorId={user.id}
                session={secondarySession}
                node={
                  secondarySession?.node_id
                    ? nodeById.get(secondarySession.node_id)
                    : undefined
                }
                allSessions={sessions}
                paneLabel="窗格 2"
                isFocused={focusedPane === 1}
                showFocusRing
                diffDrawerOpen={diffDrawerOpen && focusedPane === 1}
                onFocus={() => setFocusedPane(1)}
                onSelectPaneSession={(id) => setSecondarySessionId(id)}
                onToggleDiffDrawer={handleToggleSecondaryDiff}
                onNewSession={handlePaneNewSession}
                onCloneSession={handleCloneSession}
              />
            )}
          </div>

          {diffDrawerOpen && activePaneSession && (
            <Suspense fallback={null}>
              <DiffReviewDrawer
                sessionId={activePaneSession.id}
                currentUsername={user.display_name || user.username}
                isOpen={diffDrawerOpen}
                onClose={() => setDiffDrawerOpen(false)}
              />
            </Suspense>
          )}
        </div>
        </div>
      )}

      {/* New Session Modal */}
      {newModalOpen && (
        <Suspense fallback={null}>
          <NewSessionModal
            isOpen={newModalOpen}
            nodes={nodes}
            initialDraft={cloneDraft}
            onClose={() => {
              setNewModalOpen(false);
              setCloneDraft(null);
            }}
            onCreated={(created) => {
              setCloneDraft(null);
              setJustCreatedSession(created);
              void directory.reset();
              setShowArchived(false);
              queryClient.setQueryData(["session-detail", created.id], { session: created });
              handleSelectSession(created.id);
            }}
          />
        </Suspense>
      )}

      {archiveTarget && (
        <Suspense fallback={null}>
          <ArchiveSessionModal
            session={archiveTarget}
            cleanupWorktree={archiveCleanupWorktree}
            dirtyPrompt={archiveDirtyPrompt}
            isPending={archiveMutation.isPending || forceWorktreeCleanupMutation.isPending}
            onCleanupWorktreeChange={setArchiveCleanupWorktree}
            onConfirmArchive={() =>
              archiveMutation.mutate({
                sessionId: archiveTarget.id,
                archived: true,
                cleanupWorktree: archiveCleanupWorktree,
              })
            }
            onForceCleanup={() => forceWorktreeCleanupMutation.mutate(archiveTarget.id)}
            onKeepWorktree={() => {
              setArchiveTarget(null);
              setArchiveDirtyPrompt(null);
              setArchiveFeedback({ text: "已归档会话（已保留托管 Worktree）" });
            }}
            onClose={() => {
              setArchiveTarget(null);
              setArchiveDirtyPrompt(null);
            }}
          />
        </Suspense>
      )}
    </div>
  );
};

export default WorkspacePage;
