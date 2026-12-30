import React, { useEffect, useMemo, useState } from "react";
import { useLocation, useNavigate, useSearchParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import type { NodeRecord, SessionSummary, UserInfo } from "../api/types";
import { useSessionDirectory } from "../hooks/useSessionDirectory";
import { UiIcon } from "../components/ui/UiIcon";
import { DiffReviewDrawer } from "../components/workspace/DiffReviewDrawer";
import { HubAssistantPane } from "../components/workspace/HubAssistantPane";
import { NewSessionModal } from "../components/workspace/NewSessionModal";
import { SessionPane } from "../components/workspace/SessionPane";
import { SessionSidebar } from "../components/workspace/SessionSidebar";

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
  const [splitMode, setSplitMode] = useState(false);
  const [focusedPane, setFocusedPane] = useState<0 | 1>(0);
  const [secondarySessionId, setSecondarySessionId] = useState<string | null>(null);
  const [diffDrawerOpen, setDiffDrawerOpen] = useState(false);
  const [showArchived, setShowArchived] = useState(false);
  const [justCreatedSession, setJustCreatedSession] = useState<SessionSummary | null>(null);

  const directory = useSessionDirectory();

  const archiveMutation = useMutation({
    mutationFn: ({
      sessionId,
      archived,
    }: {
      sessionId: string;
      archived: boolean;
    }) => api.archiveSession(sessionId, archived),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["session-directory"] });
    },
  });

  const batchArchiveMutation = useMutation({
    mutationFn: (req: {
      session_ids?: string[];
      older_than_days?: number;
      engine?: string;
      status?: string;
      archived?: boolean;
    }) => api.batchArchiveSessions(req),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["session-directory"] });
    },
  });

  const assistantSessionsQuery = useQuery({
    queryKey: ["assistant-sessions"],
    queryFn: () => api.listAssistantSessions(50),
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
        listed.some((session) => session.id === justCreatedSession.id) ||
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

  const sidebarNode = (
    <SessionSidebar
      directoryLoading={directory.isPending}
      directoryError={directory.error?.message}
      hasMore={Boolean(directory.hasNextPage)}
      loadingMore={directory.isFetchingNextPage}
      onLoadMore={() => void directory.fetchNextPage()}
      onRefresh={() => void directory.reset()}
      sessions={sessions}
      nodes={nodes}
      activeSessionId={activePaneSession?.id ?? null}
      user={user}
      mode={sidebarMode}
      onModeChange={(nextMode) => setSidebarMode(nextMode)}
      assistantSessions={assistantSessions}
      activeAssistantSessionId={activeAssistantSession?.id ?? null}
      onSelectAssistantSession={(id) => {
        setSidebarMode("assistant");
        setActiveAssistantId(id);
        setMobileListOpen(false);
      }}
      onNewAssistantSession={() => createAssistantMutation.mutate()}
      onSelectSession={handleSelectSession}
      onNewSession={() => {
        setSidebarMode("sessions");
        setNewModalOpen(true);
      }}
      onOpenSettings={() => navigate("/settings", { state: { backgroundLocation: location } })}
      showArchived={showArchived}
      archivedCount={archivedCount}
      onToggleShowArchived={() => setShowArchived((prev) => !prev)}
      onArchiveSession={(sessionId, archived) =>
        archiveMutation.mutate({ sessionId, archived })
      }
      archivingSessionId={
        archiveMutation.isPending ? archiveMutation.variables?.sessionId ?? null : null
      }
      onBatchArchive={(req) => batchArchiveMutation.mutateAsync(req)}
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
        <HubAssistantPane
          session={activeAssistantSession}
          onSessionCreated={(created) => setActiveAssistantId(created.id)}
          onOpenMobileList={() => setMobileListOpen(true)}
        />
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
              onToggleDiffDrawer={() => {
                setFocusedPane(0);
                setDiffDrawerOpen((v) => !v);
              }}
              onOpenMobileList={() => setMobileListOpen(true)}
              onNewSession={() => setNewModalOpen(true)}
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
                onToggleDiffDrawer={() => {
                  setFocusedPane(1);
                  setDiffDrawerOpen((v) => !v);
                }}
                onNewSession={() => setNewModalOpen(true)}
              />
            )}
          </div>

          {activePaneSession && (
            <DiffReviewDrawer
              sessionId={activePaneSession.id}
              currentUsername={user.display_name || user.username}
              isOpen={diffDrawerOpen}
              onClose={() => setDiffDrawerOpen(false)}
            />
          )}
        </div>
        </div>
      )}

      {/* New Session Modal */}
      <NewSessionModal
        isOpen={newModalOpen}
        nodes={nodes}
        onClose={() => setNewModalOpen(false)}
        onCreated={(created) => {
          setJustCreatedSession(created);
          void directory.reset();
          setShowArchived(false);
          queryClient.setQueryData(["session-detail", created.id], { session: created });
          handleSelectSession(created.id);
        }}
      />
    </div>
  );
};

export default WorkspacePage;
