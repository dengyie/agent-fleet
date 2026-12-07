import React, { useEffect, useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import type {
  MuseAccount,
  MuseApproval,
  MuseHistoryMessage,
  MuseSession,
} from "../api/types";
import ApprovalCard from "../components/ui/ApprovalCard";
import { EmptyState } from "../components/ui/EmptyState";
import { StatusIndicator } from "../components/ui/StatusIndicator";
import { StreamMarkdown } from "../components/ui/StreamMarkdown";
import { Tag, type TagTone } from "../components/ui/Tag";
import { UiIcon } from "../components/ui/UiIcon";
import { createClientToken, formatRelativeTime } from "../utils/format";

interface OptimisticMuseMessage {
  id: string;
  sessionId: string;
  text: string;
  status: "sending" | "dispatched";
  at: string;
  baselineMatchCount: number;
}

function mergeMuseMessages(
  older: MuseHistoryMessage[],
  latest: MuseHistoryMessage[]
): MuseHistoryMessage[] {
  const bySeq = new Map<number, MuseHistoryMessage>();
  for (const m of [...older, ...latest]) {
    bySeq.set(m.seq, m);
  }
  return Array.from(bySeq.values()).sort((a, b) => a.seq - b.seq);
}

function roleTone(role: string): TagTone {
  switch (role.toLowerCase()) {
    case "user":
      return "indigo";
    case "assistant":
      return "emerald";
    case "tool":
      return "amber";
    default:
      return "neutral";
  }
}

function renderCardSummary(card: Record<string, unknown>, idx: number): React.ReactNode {
  const title =
    (typeof card.title === "string" && card.title) ||
    (typeof card.name === "string" && card.name) ||
    (typeof card.type === "string" && card.type) ||
    (typeof card.kind === "string" && card.kind) ||
    `Activity #${idx + 1}`;
  const status = typeof card.status === "string" ? card.status : undefined;
  const summary =
    (typeof card.summary === "string" && card.summary) ||
    (typeof card.description === "string" && card.description) ||
    (typeof card.message === "string" && card.message) ||
    (typeof card.url === "string" && card.url) ||
    "";

  const extraEntries = Object.entries(card).filter(
    ([k, v]) =>
      !["title", "name", "type", "kind", "status", "summary", "description", "message"].includes(k) &&
      v !== undefined &&
      v !== null &&
      v !== ""
  );

  return (
    <div
      key={idx}
      className="rounded-lg border border-zinc-200 dark:border-zinc-800 bg-zinc-50 dark:bg-zinc-950/70 px-3 py-2 text-[11px] space-y-1"
    >
      <div className="flex items-center justify-between gap-2">
        <span className="font-semibold text-zinc-800 dark:text-zinc-200 flex items-center gap-1.5 min-w-0 truncate">
          <UiIcon name="zap" size={11} className="text-amber-500 shrink-0" />
          <span className="truncate">{title}</span>
        </span>
        {status && <Tag size="sm" tone="sky" label={status} />}
      </div>
      {summary && (
        <div className="text-zinc-600 dark:text-zinc-400 break-words">{summary}</div>
      )}
      {extraEntries.length > 0 && (
        <div className="flex flex-wrap gap-x-3 gap-y-0.5 font-mono text-[10px] text-zinc-500 dark:text-zinc-400">
          {extraEntries.slice(0, 4).map(([k, v]) => (
            <span key={k} className="truncate max-w-xs">
              {k}: {typeof v === "string" ? v : JSON.stringify(v)}
            </span>
          ))}
        </div>
      )}
    </div>
  );
}

export const MusePage: React.FC = () => {
  const queryClient = useQueryClient();

  const [selectedAccountId, setSelectedAccountId] = useState<string>("");
  const [selectedSessionId, setSelectedSessionId] = useState<string>("");
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  // Add/Import Cookie modal state
  const [modalOpen, setModalOpen] = useState(false);
  const [formName, setFormName] = useState("");
  const [formProvider, setFormProvider] = useState("muse");
  const [formCookie, setFormCookie] = useState("");
  const [formBaseUrl, setFormBaseUrl] = useState("");
  const [formAutoApprove, setFormAutoApprove] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);

  // Composer, remote history & browser preview state
  const [messageText, setMessageText] = useState("");
  const [optimisticMsgs, setOptimisticMsgs] = useState<OptimisticMuseMessage[]>([]);
  const [olderMessages, setOlderMessages] = useState<MuseHistoryMessage[]>([]);
  const [olderHasMore, setOlderHasMore] = useState<boolean | null>(null);
  const [loadingOlder, setLoadingOlder] = useState(false);
  const [screenshotTs, setScreenshotTs] = useState<number>(() => Date.now());
  const [screenshotError, setScreenshotError] = useState(false);

  const accountsQuery = useQuery({
    queryKey: ["muse-accounts"],
    queryFn: api.listMuseAccounts,
  });

  const accounts = useMemo<MuseAccount[]>(
    () => accountsQuery.data?.accounts ?? [],
    [accountsQuery.data?.accounts]
  );

  useEffect(() => {
    if (accounts.length === 0) {
      setSelectedAccountId("");
      return;
    }
    if (!selectedAccountId || !accounts.some((a) => a.id === selectedAccountId)) {
      setSelectedAccountId(accounts[0].id);
    }
  }, [accounts, selectedAccountId]);

  const selectedAccount = useMemo(
    () => accounts.find((a) => a.id === selectedAccountId) ?? null,
    [accounts, selectedAccountId]
  );

  const sessionsQuery = useQuery({
    queryKey: ["muse-sessions", selectedAccountId],
    queryFn: () => api.listMuseSessions(selectedAccountId),
    enabled: Boolean(selectedAccountId),
  });

  const approvalsQuery = useQuery({
    queryKey: ["muse-approvals", selectedAccountId],
    queryFn: () => api.listMuseApprovals(selectedAccountId),
    enabled: Boolean(selectedAccountId),
  });

  const historyQuery = useQuery({
    queryKey: ["muse-messages", selectedAccountId, selectedSessionId],
    queryFn: () =>
      api.getMuseSessionMessages(selectedAccountId, selectedSessionId, {
        limit: 30,
      }),
    enabled: Boolean(selectedAccountId && selectedSessionId),
  });

  useEffect(() => {
    setOlderMessages([]);
    setOlderHasMore(null);
  }, [selectedAccountId, selectedSessionId]);

  const mergedHistoryMessages = useMemo(
    () => mergeMuseMessages(olderMessages, historyQuery.data?.messages ?? []),
    [olderMessages, historyQuery.data?.messages]
  );

  const hasMoreHistory =
    olderHasMore !== null ? olderHasMore : (historyQuery.data?.has_more ?? false);

  const activeOptimisticMessages = useMemo(() => {
    const forSession = optimisticMsgs.filter((m) => m.sessionId === selectedSessionId);
    if (forSession.length === 0) return [];
    const countByText = new Map<string, number>();
    for (const remote of mergedHistoryMessages) {
      if (remote.role.toLowerCase() === "user") {
        const key = remote.text.trim();
        countByText.set(key, (countByText.get(key) ?? 0) + 1);
      }
    }
    return forSession.filter((opt) => {
      const currentMatches = countByText.get(opt.text.trim()) ?? 0;
      return currentMatches <= opt.baselineMatchCount;
    });
  }, [optimisticMsgs, selectedSessionId, mergedHistoryMessages]);

  const handleLoadOlderHistory = async () => {
    if (!selectedAccountId || !selectedSessionId || loadingOlder || mergedHistoryMessages.length === 0) {
      return;
    }
    const beforeSeq =
      historyQuery.data?.before_seq && historyQuery.data.before_seq > 0 && olderMessages.length === 0
        ? historyQuery.data.before_seq
        : mergedHistoryMessages[0].seq;
    setLoadingOlder(true);
    setActionError(null);
    try {
      const page = await api.getMuseSessionMessages(selectedAccountId, selectedSessionId, {
        before_seq: beforeSeq,
        limit: 30,
      });
      setOlderMessages((prev) => mergeMuseMessages(page.messages ?? [], prev));
      setOlderHasMore(page.has_more);
    } catch (err) {
      setActionError(err instanceof Error ? err.message : "加载更早消息失败");
    } finally {
      setLoadingOlder(false);
    }
  };

  const sessions = useMemo<MuseSession[]>(
    () => sessionsQuery.data?.sessions ?? [],
    [sessionsQuery.data?.sessions]
  );

  const approvals = useMemo<MuseApproval[]>(
    () => approvalsQuery.data?.approvals ?? [],
    [approvalsQuery.data?.approvals]
  );

  const allSessionIds = useMemo(() => {
    const ids: string[] = [];
    for (const s of sessions) {
      ids.push(s.session_id);
      for (const sc of s.side_chats ?? []) {
        ids.push(sc.session_id);
      }
    }
    return ids;
  }, [sessions]);

  useEffect(() => {
    if (allSessionIds.length === 0) {
      setSelectedSessionId("");
      return;
    }
    if (!selectedSessionId || !allSessionIds.includes(selectedSessionId)) {
      setSelectedSessionId(allSessionIds[0]);
    }
  }, [allSessionIds, selectedSessionId]);

  const selectedSessionMeta = useMemo(() => {
    for (const s of sessions) {
      if (s.session_id === selectedSessionId) {
        return {
          id: s.session_id,
          title: s.title || s.session_id,
          state: s.activity_state || "idle",
          isSideChat: false,
          parentTitle: undefined as string | undefined,
          browser: s.browser,
        };
      }
      for (const sc of s.side_chats ?? []) {
        if (sc.session_id === selectedSessionId) {
          return {
            id: sc.session_id,
            title: sc.title || sc.session_id,
            state: sc.activity_state || "idle",
            isSideChat: true,
            parentTitle: s.title || s.session_id,
            browser: s.browser,
          };
        }
      }
    }
    return null;
  }, [sessions, selectedSessionId]);

  const browserInfo = useMemo(() => {
    if (selectedSessionMeta?.browser) return selectedSessionMeta.browser;
    return sessions.find((s) => s.browser?.active)?.browser ?? sessions[0]?.browser;
  }, [selectedSessionMeta, sessions]);

  const upsertAccountMutation = useMutation({
    mutationFn: () => {
      if (!formName.trim()) throw new Error("请输入账号名称");
      if (!formCookie.trim()) throw new Error("请粘贴 Cookie JSON 或 Cookie 头字符串");
      return api.upsertMuseAccount({
        name: formName.trim(),
        provider: formProvider.trim() || "muse",
        cookie: formCookie.trim(),
        auto_approve: formAutoApprove,
        base_url: formBaseUrl.trim() || undefined,
      });
    },
    onSuccess: (res) => {
      setFormError(null);
      setModalOpen(false);
      setFormName("");
      setFormCookie("");
      setFormBaseUrl("");
      setFormAutoApprove(false);
      void queryClient.invalidateQueries({ queryKey: ["muse-accounts"] });
      if (res.account?.id) {
        setSelectedAccountId(res.account.id);
      }
    },
    onError: (err) => {
      setFormError(err instanceof Error ? err.message : "导入 Muse 账号失败");
    },
  });

  const updateAccountMutation = useMutation({
    mutationFn: ({
      id,
      patch,
    }: {
      id: string;
      patch: { auto_approve?: boolean; status?: string };
    }) => api.updateMuseAccount(id, patch),
    onSuccess: () => {
      setActionError(null);
      void queryClient.invalidateQueries({ queryKey: ["muse-accounts"] });
    },
    onError: (err) => {
      setActionError(err instanceof Error ? err.message : "更新账号配置失败");
    },
  });

  const deleteAccountMutation = useMutation({
    mutationFn: (id: string) => api.deleteMuseAccount(id),
    onSuccess: () => {
      setConfirmDeleteId(null);
      setActionError(null);
      void queryClient.invalidateQueries({ queryKey: ["muse-accounts"] });
    },
    onError: (err) => {
      setActionError(err instanceof Error ? err.message : "删除账号失败");
    },
  });

  const sendMessageMutation = useMutation({
    mutationFn: () => {
      if (!selectedAccountId || !selectedSessionId) {
        throw new Error("请先选择 Muse 账号与会话");
      }
      const trimmed = messageText.trim();
      if (!trimmed) throw new Error("消息内容不能为空");
      return api.sendMuseMessage(
        selectedAccountId,
        selectedSessionId,
        trimmed,
        createClientToken()
      );
    },
    onMutate: () => {
      const trimmed = messageText.trim();
      if (!trimmed || !selectedSessionId) return undefined;
      const optId = createClientToken();
      const baselineMatchCount = mergedHistoryMessages.filter(
        (m) => m.role.toLowerCase() === "user" && m.text.trim() === trimmed
      ).length;
      setOptimisticMsgs((prev) => [
        ...prev.slice(-19),
        {
          id: optId,
          sessionId: selectedSessionId,
          text: trimmed,
          status: "sending",
          at: new Date().toISOString(),
          baselineMatchCount,
        },
      ]);
      return { optId };
    },
    onSuccess: (_res, _vars, ctx) => {
      setActionError(null);
      setMessageText("");
      if (ctx?.optId) {
        setOptimisticMsgs((prev) =>
          prev.map((m) => (m.id === ctx.optId ? { ...m, status: "dispatched" } : m))
        );
      }
      void queryClient.invalidateQueries({
        queryKey: ["muse-sessions", selectedAccountId],
      });
      void queryClient.invalidateQueries({
        queryKey: ["muse-messages", selectedAccountId, selectedSessionId],
      });
    },
    onError: (err, _vars, ctx) => {
      if (ctx?.optId) {
        setOptimisticMsgs((prev) => prev.filter((m) => m.id !== ctx.optId));
      }
      setActionError(err instanceof Error ? err.message : "发送 Muse 消息失败");
    },
  });

  const stopSessionMutation = useMutation({
    mutationFn: () => {
      if (!selectedAccountId || !selectedSessionId) {
        throw new Error("请先选择 Muse 会话");
      }
      return api.stopMuseSession(selectedAccountId, selectedSessionId);
    },
    onSuccess: () => {
      setActionError(null);
      void queryClient.invalidateQueries({
        queryKey: ["muse-sessions", selectedAccountId],
      });
    },
    onError: (err) => {
      setActionError(err instanceof Error ? err.message : "停止 Muse 会话失败");
    },
  });

  const decideApprovalMutation = useMutation({
    mutationFn: ({
      approvalId,
      approved,
    }: {
      approvalId: string;
      approved: boolean;
    }) => api.decideMuseApproval(selectedAccountId, approvalId, approved),
    onSuccess: () => {
      setActionError(null);
      void queryClient.invalidateQueries({
        queryKey: ["muse-approvals", selectedAccountId],
      });
    },
    onError: (err) => {
      setActionError(err instanceof Error ? err.message : "审批操作失败");
    },
  });

  const refreshScreenshot = () => {
    setScreenshotError(false);
    setScreenshotTs(Date.now());
  };

  const openAddModal = () => {
    setFormError(null);
    setFormName("");
    setFormProvider("muse");
    setFormCookie("");
    setFormBaseUrl("");
    setFormAutoApprove(false);
    setModalOpen(true);
  };

  const pendingApprovals = approvals.filter(
    (a) => !a.status || a.status.toLowerCase() === "pending"
  );

  return (
    <div className="flex h-full flex-col md:flex-row overflow-hidden bg-zinc-50 dark:bg-zinc-950">
      {/* Left Account Switcher */}
      <aside className="w-full md:w-72 shrink-0 border-b md:border-b-0 md:border-r border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 flex flex-col max-h-64 md:max-h-none">
        <div className="flex items-center justify-between gap-2 px-4 py-3 border-b border-zinc-100 dark:border-zinc-800 shrink-0">
          <div>
            <h1 className="text-sm font-bold text-zinc-900 dark:text-zinc-100">
              Muse 控制台
            </h1>
            <p className="text-[11px] text-zinc-500 dark:text-zinc-400">
              账号池 ({accounts.length})
            </p>
          </div>
          <button
            type="button"
            onClick={openAddModal}
            className="inline-flex items-center gap-1 rounded-xl bg-indigo-600 hover:bg-indigo-500 px-2.5 py-1.5 text-[11px] font-semibold text-white transition-colors"
          >
            <UiIcon name="plus" size={12} />
            <span>导入 Cookie</span>
          </button>
        </div>

        <div className="flex-1 overflow-y-auto p-2.5 space-y-2">
          {accountsQuery.isLoading ? (
            <div className="flex items-center justify-center gap-2 py-8 text-xs text-zinc-400">
              <UiIcon name="loader" size={14} className="animate-spin" />
              <span>加载账号中...</span>
            </div>
          ) : accounts.length === 0 ? (
            <div className="rounded-xl border border-dashed border-zinc-200 dark:border-zinc-800 p-4 text-center space-y-2">
              <p className="text-xs text-zinc-500 dark:text-zinc-400">
                暂未接入 Muse 账号
              </p>
              <button
                type="button"
                onClick={openAddModal}
                className="inline-flex items-center gap-1 rounded-lg bg-indigo-50 dark:bg-indigo-950/50 px-2.5 py-1 text-[11px] font-medium text-indigo-600 dark:text-indigo-300 hover:bg-indigo-100"
              >
                <UiIcon name="plus" size={11} />
                <span>导入 Cookie / 添加账号</span>
              </button>
            </div>
          ) : (
            accounts.map((acc) => {
              const active = acc.id === selectedAccountId;
              return (
                <div
                  key={acc.id}
                  onClick={() => {
                    setSelectedAccountId(acc.id);
                    setScreenshotError(false);
                    setScreenshotTs(Date.now());
                  }}
                  role="button"
                  tabIndex={0}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" || e.key === " ") {
                      e.preventDefault();
                      setSelectedAccountId(acc.id);
                    }
                  }}
                  className={`rounded-xl border p-3 cursor-pointer transition-colors space-y-2 ${
                    active
                      ? "border-indigo-500 bg-indigo-50/70 dark:border-indigo-500/70 dark:bg-indigo-950/30"
                      : "border-zinc-200 dark:border-zinc-800 bg-zinc-50/60 dark:bg-zinc-950/40 hover:border-zinc-300 dark:hover:border-zinc-700"
                  }`}
                >
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0">
                      <div className="flex items-center gap-1.5">
                        <span className="truncate text-xs font-bold text-zinc-900 dark:text-zinc-100">
                          {acc.name}
                        </span>
                        <Tag
                          size="sm"
                          tone={acc.status === "active" ? "emerald" : "neutral"}
                          label={acc.status}
                        />
                      </div>
                      <div className="mt-0.5 text-[10.5px] font-mono text-zinc-400 truncate">
                        {acc.base_url || "https://muse.ai"}
                      </div>
                    </div>

                    <div
                      className="shrink-0"
                      onClick={(e) => e.stopPropagation()}
                    >
                      {confirmDeleteId === acc.id ? (
                        <div className="flex items-center gap-1">
                          <button
                            type="button"
                            disabled={deleteAccountMutation.isPending}
                            onClick={() => deleteAccountMutation.mutate(acc.id)}
                            className="rounded bg-rose-600 px-1.5 py-0.5 text-[10px] font-semibold text-white"
                          >
                            确认
                          </button>
                          <button
                            type="button"
                            onClick={() => setConfirmDeleteId(null)}
                            className="rounded bg-zinc-200 dark:bg-zinc-800 px-1.5 py-0.5 text-[10px] text-zinc-600 dark:text-zinc-300"
                          >
                            取消
                          </button>
                        </div>
                      ) : (
                        <button
                          type="button"
                          onClick={() => setConfirmDeleteId(acc.id)}
                          aria-label={`删除账号 ${acc.name}`}
                          title="删除账号"
                          className="rounded p-1 text-zinc-400 hover:bg-rose-50 hover:text-rose-600 dark:hover:bg-rose-950/40 dark:hover:text-rose-400"
                        >
                          <UiIcon name="trash" size={13} />
                        </button>
                      )}
                    </div>
                  </div>

                  <div
                    className="flex items-center justify-between border-t border-zinc-200/70 dark:border-zinc-800/80 pt-2"
                    onClick={(e) => e.stopPropagation()}
                  >
                    <label className="inline-flex items-center gap-1.5 text-[11px] text-zinc-600 dark:text-zinc-300 cursor-pointer">
                      <input
                        type="checkbox"
                        checked={acc.auto_approve}
                        disabled={updateAccountMutation.isPending}
                        onChange={(e) =>
                          updateAccountMutation.mutate({
                            id: acc.id,
                            patch: { auto_approve: e.target.checked },
                          })
                        }
                        className="h-3.5 w-3.5 rounded border-zinc-300 text-indigo-600"
                      />
                      <span>自动审批 (auto_approve)</span>
                    </label>
                    <span className="text-[10px] text-zinc-400">
                      {formatRelativeTime(acc.updated_at)}
                    </span>
                  </div>
                </div>
              );
            })
          )}
        </div>
      </aside>

      {/* Main Split Area */}
      <div className="flex-1 min-w-0 overflow-y-auto p-4 sm:p-6 space-y-5">
        {!selectedAccount ? (
          <div className="flex h-full items-center justify-center">
            <div className="max-w-md rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-6 shadow-sm">
              <EmptyState
                icon="sparkles"
                title="连接 Muse 云端工作空间"
                description="点击左侧“导入 Cookie”添加 Muse 账号，即可统一管理 Muse 会话、Side-Chats、云端浏览器画面与权限审批。"
                actionLabel="导入 Cookie / 添加账号"
                onAction={openAddModal}
              />
            </div>
          </div>
        ) : (
          <>
            {/* Selected Account Header */}
            <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 px-4 py-3 shadow-sm">
              <div className="flex items-center gap-3 min-w-0">
                <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-indigo-50 dark:bg-indigo-950/50 text-indigo-600 dark:text-indigo-400">
                  <UiIcon name="sparkles" size={18} />
                </div>
                <div className="min-w-0">
                  <div className="flex items-center gap-2">
                    <h2 className="text-sm font-bold text-zinc-900 dark:text-zinc-100 truncate">
                      {selectedAccount.name}
                    </h2>
                    <StatusIndicator
                      status={
                        selectedAccount.status === "active" ? "online" : "offline"
                      }
                      label={selectedAccount.status}
                    />
                    {selectedAccount.auto_approve && (
                      <Tag size="sm" tone="emerald" label="自动审批已开启" />
                    )}
                  </div>
                  <p className="text-[11px] font-mono text-zinc-400 truncate">
                    {selectedAccount.base_url || "https://muse.ai"} · Provider:{" "}
                    {selectedAccount.provider}
                  </p>
                </div>
              </div>

              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => {
                    void sessionsQuery.refetch();
                    void approvalsQuery.refetch();
                    refreshScreenshot();
                  }}
                  className="inline-flex items-center gap-1.5 rounded-xl border border-zinc-200 dark:border-zinc-700 px-3 py-1.5 text-xs font-medium text-zinc-700 dark:text-zinc-300 hover:bg-zinc-50 dark:hover:bg-zinc-800"
                >
                  <UiIcon name="refresh" size={13} />
                  <span>刷新状态</span>
                </button>
              </div>
            </div>

            {actionError && (
              <div className="flex items-center gap-2 rounded-xl border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 px-4 py-2.5 text-xs text-rose-700 dark:text-rose-300">
                <UiIcon name="alert-triangle" size={14} className="shrink-0" />
                <span>{actionError}</span>
              </div>
            )}

            <div className="grid grid-cols-1 xl:grid-cols-12 gap-5">
              {/* Left Column: Sessions, Side-Chats & Message Composer */}
              <div className="xl:col-span-7 space-y-5">
                {/* Sessions & Side-Chats */}
                <section className="rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-4 shadow-sm space-y-3">
                  <div className="flex items-center justify-between">
                    <h3 className="text-xs font-bold text-zinc-900 dark:text-zinc-100">
                      Muse 会话与 Side-Chats ({sessions.length})
                    </h3>
                    {sessionsQuery.isFetching && (
                      <UiIcon
                        name="loader"
                        size={13}
                        className="animate-spin text-zinc-400"
                      />
                    )}
                  </div>

                  {sessionsQuery.isError ? (
                    <div className="rounded-xl border border-rose-200 dark:border-rose-900/50 bg-rose-50/70 dark:bg-rose-950/20 p-3 text-xs text-rose-700 dark:text-rose-300">
                      拉取 Muse 会话失败：
                      {sessionsQuery.error instanceof Error
                        ? sessionsQuery.error.message
                        : "未知错误"}
                    </div>
                  ) : sessions.length === 0 ? (
                    <div className="rounded-xl border border-dashed border-zinc-200 dark:border-zinc-800 py-8 text-center text-xs text-zinc-400">
                      当前账号暂无活跃 Muse 会话
                    </div>
                  ) : (
                    <div className="max-h-72 overflow-y-auto space-y-2 pr-1">
                      {sessions.map((sess) => {
                        const isSelected = selectedSessionId === sess.session_id;
                        const isRunning =
                          sess.activity_state === "running" ||
                          sess.activity_state === "busy" ||
                          sess.activity_state === "streaming";
                        return (
                          <div
                            key={sess.session_id}
                            className="rounded-xl border border-zinc-200 dark:border-zinc-800 overflow-hidden"
                          >
                            <button
                              type="button"
                              onClick={() => setSelectedSessionId(sess.session_id)}
                              className={`w-full flex items-center justify-between gap-2 px-3 py-2.5 text-left transition-colors ${
                                isSelected
                                  ? "bg-indigo-50 dark:bg-indigo-950/40"
                                  : "bg-white dark:bg-zinc-900 hover:bg-zinc-50 dark:hover:bg-zinc-800/60"
                              }`}
                            >
                              <div className="min-w-0">
                                <div className="flex items-center gap-2">
                                  <span className="truncate text-xs font-semibold text-zinc-900 dark:text-zinc-100">
                                    {sess.title || sess.session_id}
                                  </span>
                                  {sess.browser?.active && (
                                    <Tag size="sm" tone="sky" label="Browser" />
                                  )}
                                </div>
                                <div className="mt-0.5 font-mono text-[10.5px] text-zinc-400 truncate">
                                  {sess.session_id}
                                  {sess.updated_at
                                    ? ` · ${formatRelativeTime(sess.updated_at)}`
                                    : ""}
                                </div>
                              </div>
                              <StatusIndicator
                                status={
                                  isRunning
                                    ? "busy"
                                    : sess.activity_state === "error"
                                      ? "error"
                                      : "online"
                                }
                                label={sess.activity_state || "idle"}
                              />
                            </button>

                            {sess.side_chats && sess.side_chats.length > 0 && (
                              <div className="border-t border-zinc-100 dark:border-zinc-800 bg-zinc-50/70 dark:bg-zinc-950/40 px-3 py-2 space-y-1">
                                <div className="text-[10px] font-semibold uppercase tracking-wider text-zinc-400">
                                  Side-Chats ({sess.side_chats.length})
                                </div>
                                {sess.side_chats.map((sc) => {
                                  const scSelected =
                                    selectedSessionId === sc.session_id;
                                  return (
                                    <button
                                      key={sc.session_id}
                                      type="button"
                                      onClick={() =>
                                        setSelectedSessionId(sc.session_id)
                                      }
                                      className={`w-full flex items-center justify-between gap-2 rounded-lg px-2 py-1.5 text-left text-xs transition-colors ${
                                        scSelected
                                          ? "bg-indigo-100/80 dark:bg-indigo-950/60 text-indigo-800 dark:text-indigo-200"
                                          : "hover:bg-zinc-100 dark:hover:bg-zinc-800/70 text-zinc-700 dark:text-zinc-300"
                                      }`}
                                    >
                                      <span className="truncate">
                                        ↳ {sc.title || sc.peer_id || sc.session_id}
                                      </span>
                                      <span className="shrink-0 font-mono text-[10px] text-zinc-400">
                                        {sc.activity_state || "idle"}
                                      </span>
                                    </button>
                                  );
                                })}
                              </div>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  )}
                </section>

                {/* Active Message Composer + Stop */}
                <section className="rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-4 shadow-sm space-y-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="min-w-0">
                      <h3 className="text-xs font-bold text-zinc-900 dark:text-zinc-100">
                        消息指令派发
                      </h3>
                      <p className="text-[11px] text-zinc-500 dark:text-zinc-400 truncate">
                        {selectedSessionMeta
                          ? `目标会话: ${selectedSessionMeta.title} (${selectedSessionMeta.id})`
                          : "请先在上方选择一个 Muse 会话或 Side-Chat"}
                      </p>
                    </div>
                    <button
                      type="button"
                      disabled={
                        !selectedSessionId || stopSessionMutation.isPending
                      }
                      onClick={() => stopSessionMutation.mutate()}
                      className="inline-flex items-center gap-1.5 rounded-xl border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/40 px-3 py-1.5 text-xs font-semibold text-rose-700 dark:text-rose-300 hover:bg-rose-100 dark:hover:bg-rose-900/50 disabled:opacity-50"
                    >
                      <UiIcon name="square" size={12} />
                      <span>停止生成 (Stop)</span>
                    </button>
                  </div>

                  <textarea
                    rows={3}
                    value={messageText}
                    onChange={(e) => setMessageText(e.target.value)}
                    disabled={!selectedSessionId}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) {
                        e.preventDefault();
                        sendMessageMutation.mutate();
                      }
                    }}
                    placeholder="输入发送给 Muse 会话的指令 (Ctrl/Cmd + Enter 发送)..."
                    className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-2 text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none resize-y"
                  />

                  <div className="flex items-center justify-between">
                    <span className="text-[11px] text-zinc-400">
                      内置幂等 client_token 去重保护
                    </span>
                    <button
                      type="button"
                      disabled={
                        !selectedSessionId ||
                        !messageText.trim() ||
                        sendMessageMutation.isPending
                      }
                      onClick={() => sendMessageMutation.mutate()}
                      className="inline-flex items-center gap-1.5 rounded-xl bg-indigo-600 hover:bg-indigo-500 px-4 py-1.5 text-xs font-semibold text-white disabled:opacity-50"
                    >
                      {sendMessageMutation.isPending ? (
                        <UiIcon name="loader" size={13} className="animate-spin" />
                      ) : (
                        <UiIcon name="send" size={13} />
                      )}
                      <span>发送指令</span>
                    </button>
                  </div>
                </section>

                {/* Remote Conversation Timeline */}
                <section className="rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-4 shadow-sm space-y-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2 min-w-0">
                      <h3 className="text-xs font-bold text-zinc-900 dark:text-zinc-100">
                        远端会话消息记录 ({mergedHistoryMessages.length + activeOptimisticMessages.length})
                      </h3>
                      {historyQuery.isFetching && (
                        <UiIcon
                          name="loader"
                          size={12}
                          className="animate-spin text-zinc-400"
                        />
                      )}
                    </div>
                    <div className="flex items-center gap-2">
                      {hasMoreHistory && (
                        <button
                          type="button"
                          disabled={loadingOlder || !selectedSessionId}
                          onClick={() => void handleLoadOlderHistory()}
                          className="inline-flex items-center gap-1 rounded-lg border border-zinc-200 dark:border-zinc-700 px-2.5 py-1 text-[11px] font-medium text-zinc-600 dark:text-zinc-300 hover:bg-zinc-50 dark:hover:bg-zinc-800 disabled:opacity-50"
                        >
                          {loadingOlder ? (
                            <UiIcon name="loader" size={11} className="animate-spin" />
                          ) : (
                            <UiIcon name="chevron-up" size={11} />
                          )}
                          <span>{loadingOlder ? "加载中..." : "加载更早消息"}</span>
                        </button>
                      )}
                      <button
                        type="button"
                        disabled={!selectedSessionId || historyQuery.isFetching}
                        onClick={() => void historyQuery.refetch()}
                        className="inline-flex items-center gap-1 rounded-lg border border-zinc-200 dark:border-zinc-700 px-2.5 py-1 text-[11px] font-medium text-zinc-600 dark:text-zinc-300 hover:bg-zinc-50 dark:hover:bg-zinc-800 disabled:opacity-50"
                      >
                        <UiIcon name="refresh" size={11} />
                        <span>刷新消息</span>
                      </button>
                    </div>
                  </div>

                  {!selectedSessionId ? (
                    <div className="rounded-xl border border-dashed border-zinc-200 dark:border-zinc-800 py-8 text-center text-xs text-zinc-400">
                      请先选择一个 Muse 会话查看远端历史消息
                    </div>
                  ) : historyQuery.isLoading ? (
                    <div className="flex items-center justify-center gap-2 py-8 text-xs text-zinc-400">
                      <UiIcon name="loader" size={14} className="animate-spin" />
                      <span>正在同步远端会话历史...</span>
                    </div>
                  ) : historyQuery.isError ? (
                    <div className="rounded-xl border border-rose-200 dark:border-rose-900/50 bg-rose-50/70 dark:bg-rose-950/20 p-3 text-xs text-rose-700 dark:text-rose-300">
                      加载远端历史失败：
                      {historyQuery.error instanceof Error
                        ? historyQuery.error.message
                        : "未知错误"}
                    </div>
                  ) : mergedHistoryMessages.length === 0 && activeOptimisticMessages.length === 0 ? (
                    <div className="rounded-xl border border-dashed border-zinc-200 dark:border-zinc-800 py-8 text-center text-xs text-zinc-400">
                      当前 Muse 会话暂无消息记录
                    </div>
                  ) : (
                    <div className="max-h-[460px] overflow-y-auto space-y-3 pr-1">
                      {mergedHistoryMessages.map((msg) => {
                        const isUser = msg.role.toLowerCase() === "user";
                        return (
                          <div
                            key={`seq-${msg.seq}`}
                            className={`rounded-xl border p-3 space-y-2 ${
                              isUser
                                ? "border-indigo-200/80 dark:border-indigo-900/60 bg-indigo-50/50 dark:bg-indigo-950/25"
                                : "border-zinc-200 dark:border-zinc-800 bg-zinc-50/50 dark:bg-zinc-950/40"
                            }`}
                          >
                            <div className="flex flex-wrap items-center justify-between gap-2">
                              <div className="flex items-center gap-1.5">
                                <Tag
                                  size="sm"
                                  tone={roleTone(msg.role)}
                                  label={msg.role}
                                />
                                {msg.status && (
                                  <Tag size="sm" tone="neutral" label={msg.status} />
                                )}
                                <span className="font-mono text-[10px] text-zinc-400">
                                  #{msg.seq}
                                </span>
                              </div>
                              {msg.timestamp && (
                                <span className="text-[10.5px] text-zinc-400">
                                  {formatRelativeTime(msg.timestamp)}
                                </span>
                              )}
                            </div>

                            {msg.text && (
                              isUser ? (
                                <div className="text-xs text-zinc-800 dark:text-zinc-200 whitespace-pre-wrap break-words leading-relaxed">
                                  {msg.text}
                                </div>
                              ) : (
                                <StreamMarkdown
                                  content={msg.text}
                                  isStreaming={msg.status === "streaming" || msg.status === "running"}
                                />
                              )
                            )}

                            {msg.cards && msg.cards.length > 0 && (
                              <div className="space-y-1.5 pt-1">
                                {msg.cards.map((card, idx) => renderCardSummary(card, idx))}
                              </div>
                            )}
                          </div>
                        );
                      })}

                      {activeOptimisticMessages.map((opt) => (
                        <div
                          key={opt.id}
                          className="rounded-xl border border-indigo-300/80 dark:border-indigo-800/70 bg-indigo-50/70 dark:bg-indigo-950/35 p-3 space-y-1.5"
                        >
                          <div className="flex items-center justify-between gap-2">
                            <div className="flex items-center gap-1.5">
                              <Tag size="sm" tone="indigo" label="user" />
                              <Tag
                                size="sm"
                                tone={opt.status === "sending" ? "amber" : "emerald"}
                                label={opt.status === "sending" ? "发送中..." : "已派发 · 等待同步"}
                              />
                            </div>
                            <span className="text-[10.5px] text-zinc-400">
                              {formatRelativeTime(opt.at)}
                            </span>
                          </div>
                          <div className="text-xs text-zinc-800 dark:text-zinc-200 whitespace-pre-wrap break-words">
                            {opt.text}
                          </div>
                        </div>
                      ))}
                    </div>
                  )}
                </section>
              </div>

              {/* Right Column: Cloud Browser Screenshot + Pending Approvals */}
              <div className="xl:col-span-5 space-y-5">
                {/* Cloud Browser Card */}
                <section className="rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-4 shadow-sm space-y-3">
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-2 min-w-0">
                      <UiIcon
                        name="globe"
                        size={15}
                        className="shrink-0 text-sky-500"
                      />
                      <div className="min-w-0">
                        <h3 className="text-xs font-bold text-zinc-900 dark:text-zinc-100">
                          Cloud Browser 实时画面
                        </h3>
                        <p className="text-[11px] text-zinc-500 dark:text-zinc-400 truncate">
                          {browserInfo?.display_status ||
                            browserInfo?.status ||
                            (browserInfo?.active ? "运行中" : "空闲")}
                          {browserInfo?.url ? ` · ${browserInfo.url}` : ""}
                        </p>
                      </div>
                    </div>
                    <button
                      type="button"
                      onClick={refreshScreenshot}
                      className="inline-flex items-center gap-1 rounded-lg border border-zinc-200 dark:border-zinc-700 px-2.5 py-1 text-[11px] font-medium text-zinc-600 dark:text-zinc-300 hover:bg-zinc-50 dark:hover:bg-zinc-800"
                    >
                      <UiIcon name="refresh" size={12} />
                      <span>刷新截图</span>
                    </button>
                  </div>

                  {browserInfo?.title && (
                    <div className="rounded-lg bg-zinc-50 dark:bg-zinc-950/60 px-2.5 py-1.5 text-[11px] text-zinc-600 dark:text-zinc-300 truncate">
                      页面标题: {browserInfo.title}
                    </div>
                  )}

                  <div className="overflow-hidden rounded-xl border border-zinc-200 dark:border-zinc-800 bg-zinc-100 dark:bg-zinc-950 flex items-center justify-center min-h-[200px]">
                    {screenshotError ? (
                      <div className="p-6 text-center space-y-1.5">
                        <UiIcon
                          name="image"
                          size={22}
                          className="mx-auto text-zinc-400"
                        />
                        <p className="text-xs text-zinc-500 dark:text-zinc-400">
                          暂无可用浏览器截图
                        </p>
                        <p className="text-[11px] text-zinc-400">
                          当 Muse 会话启动 Cloud Browser 后，点击右上角刷新即可预览
                        </p>
                      </div>
                    ) : (
                      <img
                        src={api.museScreenshotUrl(
                          selectedAccountId,
                          screenshotTs
                        )}
                        alt="Muse Cloud Browser Screenshot"
                        onError={() => setScreenshotError(true)}
                        className="w-full max-h-72 object-contain"
                      />
                    )}
                  </div>
                </section>

                {/* Pending Approvals */}
                <section className="rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-4 shadow-sm space-y-3">
                  <div className="flex items-center justify-between">
                    <div className="flex items-center gap-2">
                      <h3 className="text-xs font-bold text-zinc-900 dark:text-zinc-100">
                        待审批请求 ({pendingApprovals.length})
                      </h3>
                      {approvalsQuery.isFetching && (
                        <UiIcon
                          name="loader"
                          size={12}
                          className="animate-spin text-zinc-400"
                        />
                      )}
                    </div>
                    <button
                      type="button"
                      onClick={() => void approvalsQuery.refetch()}
                      className="text-[11px] text-indigo-600 dark:text-indigo-400 hover:underline"
                    >
                      刷新列表
                    </button>
                  </div>

                  {approvals.length === 0 ? (
                    <div className="rounded-xl border border-dashed border-zinc-200 dark:border-zinc-800 py-6 text-center text-xs text-zinc-400">
                      当前没有待审批的工具调用请求
                    </div>
                  ) : (
                    <div className="space-y-3">
                      {approvals.map((ap) => {
                        const rawStatus = (ap.status || "pending").toLowerCase();
                        const decision: "approved" | "rejected" | "pending" =
                          rawStatus === "approved" || rawStatus === "allow_once"
                            ? "approved"
                            : rawStatus === "denied" || rawStatus === "rejected"
                              ? "rejected"
                              : "pending";
                        const noteParts = [
                          ap.tool_name ? `Tool: ${ap.tool_name}` : "",
                          ap.session_id ? `Session: ${ap.session_id}` : "",
                          ap.description || "",
                        ].filter(Boolean);

                        return (
                          <div key={ap.approval_id} className="space-y-1.5">
                            <ApprovalCard
                              title={ap.title || ap.tool_name || ap.approval_id}
                              approvers={[
                                {
                                  initials: selectedAccount.name
                                    .slice(0, 2)
                                    .toUpperCase(),
                                  tone: "indigo",
                                },
                              ]}
                              approvedCount={decision === "approved" ? 1 : 0}
                              decision={decision}
                              note={noteParts.join(" · ") || undefined}
                              onApprove={
                                decision === "pending"
                                  ? () =>
                                      decideApprovalMutation.mutate({
                                        approvalId: ap.approval_id,
                                        approved: true,
                                      })
                                  : undefined
                              }
                              onReject={
                                decision === "pending"
                                  ? () =>
                                      decideApprovalMutation.mutate({
                                        approvalId: ap.approval_id,
                                        approved: false,
                                      })
                                  : undefined
                              }
                            />
                            {decision === "pending" && (
                              <div className="flex items-center justify-end gap-2 px-1">
                                <button
                                  type="button"
                                  disabled={decideApprovalMutation.isPending}
                                  onClick={() =>
                                    decideApprovalMutation.mutate({
                                      approvalId: ap.approval_id,
                                      approved: false,
                                    })
                                  }
                                  className="rounded-lg border border-rose-200 dark:border-rose-900/60 px-2.5 py-1 text-[11px] font-medium text-rose-600 dark:text-rose-400 hover:bg-rose-50 dark:hover:bg-rose-950/40"
                                >
                                  Deny (拒绝)
                                </button>
                                <button
                                  type="button"
                                  disabled={decideApprovalMutation.isPending}
                                  onClick={() =>
                                    decideApprovalMutation.mutate({
                                      approvalId: ap.approval_id,
                                      approved: true,
                                    })
                                  }
                                  className="rounded-lg bg-emerald-600 hover:bg-emerald-500 px-2.5 py-1 text-[11px] font-semibold text-white"
                                >
                                  Approve (同意)
                                </button>
                              </div>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  )}
                </section>
              </div>
            </div>
          </>
        )}
      </div>

      {/* Add / Import Cookie Modal */}
      {modalOpen && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/45 backdrop-blur-xs p-4"
          onClick={() => setModalOpen(false)}
          role="dialog"
          aria-modal="true"
          aria-label="导入 Cookie / 添加账号"
        >
          <div
            className="w-full max-w-lg rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-6 shadow-2xl space-y-4"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2.5">
                <div className="rounded-xl bg-indigo-50 dark:bg-indigo-950/50 p-2 text-indigo-600 dark:text-indigo-400">
                  <UiIcon name="sparkles" size={18} />
                </div>
                <div>
                  <h2 className="text-sm font-bold text-zinc-900 dark:text-zinc-100">
                    导入 Cookie / 添加账号
                  </h2>
                  <p className="text-[11px] text-zinc-500 dark:text-zinc-400">
                    凭证经 Hub AEAD 密钥加密存储，支持 JSON Cookie 数组或 Cookie Header
                  </p>
                </div>
              </div>
              <button
                type="button"
                onClick={() => setModalOpen(false)}
                className="rounded-lg p-1.5 text-zinc-400 hover:bg-zinc-100 dark:hover:bg-zinc-800"
              >
                <UiIcon name="x" size={16} />
              </button>
            </div>

            {formError && (
              <div className="rounded-xl border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 px-3 py-2 text-xs text-rose-700 dark:text-rose-300">
                {formError}
              </div>
            )}

            <div className="space-y-3">
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <div>
                  <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300 mb-1">
                    账号名称 *
                  </label>
                  <input
                    type="text"
                    value={formName}
                    onChange={(e) => setFormName(e.target.value)}
                    placeholder="例如：muse-primary"
                    className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-2 text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
                  />
                </div>
                <div>
                  <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300 mb-1">
                    Provider
                  </label>
                  <input
                    type="text"
                    value={formProvider}
                    onChange={(e) => setFormProvider(e.target.value)}
                    placeholder="muse"
                    className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-2 text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
                  />
                </div>
              </div>

              <div>
                <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300 mb-1">
                  Cookie 凭证 *
                </label>
                <textarea
                  rows={4}
                  value={formCookie}
                  onChange={(e) => setFormCookie(e.target.value)}
                  placeholder='粘贴浏览器导出的 JSON Cookie 数组、{"cookies":[...]} 或 hatch_sess=...'
                  className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-2 font-mono text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none resize-y"
                />
              </div>

              <div>
                <label className="block text-xs font-medium text-zinc-700 dark:text-zinc-300 mb-1">
                  Base URL（可选，默认 https://muse.ai）
                </label>
                <input
                  type="text"
                  value={formBaseUrl}
                  onChange={(e) => setFormBaseUrl(e.target.value)}
                  placeholder="https://muse.ai"
                  className="w-full rounded-xl border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-3 py-2 font-mono text-xs text-zinc-900 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
                />
              </div>

              <label className="inline-flex items-center gap-2 text-xs text-zinc-700 dark:text-zinc-300 cursor-pointer">
                <input
                  type="checkbox"
                  checked={formAutoApprove}
                  onChange={(e) => setFormAutoApprove(e.target.checked)}
                  className="h-3.5 w-3.5 rounded border-zinc-300 text-indigo-600"
                />
                <span>开启自动审批 (auto_approve)</span>
              </label>
            </div>

            <div className="flex items-center justify-end gap-2 pt-2">
              <button
                type="button"
                onClick={() => setModalOpen(false)}
                className="rounded-xl border border-zinc-200 dark:border-zinc-700 px-3.5 py-2 text-xs font-medium text-zinc-600 dark:text-zinc-300 hover:bg-zinc-50 dark:hover:bg-zinc-800"
              >
                取消
              </button>
              <button
                type="button"
                disabled={upsertAccountMutation.isPending}
                onClick={() => upsertAccountMutation.mutate()}
                className="inline-flex items-center gap-1.5 rounded-xl bg-indigo-600 hover:bg-indigo-500 px-4 py-2 text-xs font-semibold text-white disabled:opacity-50"
              >
                {upsertAccountMutation.isPending && (
                  <UiIcon name="loader" size={13} className="animate-spin" />
                )}
                <span>保存账号</span>
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};

export default MusePage;
