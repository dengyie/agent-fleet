import React, { useEffect, useMemo, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import { subscribeAssistantEvents } from "../../api/sse";
import type {
  AssistantMessage,
  MemoryRecord,
  SessionSummary,
  TranscriptEvent,
} from "../../api/types";
import { AutoScrollAnchor } from "../ui/AutoScrollAnchor";
import { ChatPromptInput, type Attachment } from "../ui/ChatPromptInput";
import { ConfirmDialog } from "../ui/ConfirmDialog";
import { EmptyState } from "../ui/EmptyState";
import MemoryPanel, { type MemoryItem } from "../ui/MemoryPanel";
import { ModelSelector, type ModelOption } from "../ui/ModelSelector";
import { StatusIndicator } from "../ui/StatusIndicator";
import { StreamMarkdown } from "../ui/StreamMarkdown";
import { ThinkingBlock } from "../ui/ThinkingBlock";
import { ToolCallBadge } from "../ui/ToolCallBadge";
import { UiIcon } from "../ui/UiIcon";

export interface HubAssistantPaneProps {
  session: SessionSummary | null;
  onSessionCreated: (session: SessionSummary) => void;
  onOpenMobileList?: () => void;
}

interface LiveToolCall {
  id: string;
  name: string;
  status: "running" | "success" | "error";
  args?: Record<string, unknown> | string;
  output?: unknown;
  error?: string;
}

interface LiveStreamState {
  sessionId: string;
  thinking: string;
  text: string;
  tools: LiveToolCall[];
}

function asRecord(val: unknown): Record<string, unknown> {
  if (val && typeof val === "object" && !Array.isArray(val)) {
    return val as Record<string, unknown>;
  }
  return {};
}

function mergeAssistantMessages(
  existing: AssistantMessage[],
  incoming: AssistantMessage[],
): AssistantMessage[] {
  const byId = new Map(existing.map((message) => [message.id, message]));
  for (const message of incoming) byId.set(message.id, message);
  return Array.from(byId.values()).sort((a, b) =>
    a.created_at.localeCompare(b.created_at),
  );
}

export const HubAssistantPane: React.FC<HubAssistantPaneProps> = ({
  session,
  onSessionCreated,
  onOpenMobileList,
}) => {
  const navigate = useNavigate();
  const location = useLocation();
  const creatingSessionRef = useRef<string | null>(null);
  const queryClient = useQueryClient();
  const sessionId = session?.id ?? null;

  const [promptText, setPromptText] = useState("");
  const [attachments, setAttachments] = useState<Attachment[]>([]);
  const [uploadingAttachment, setUploadingAttachment] = useState(false);
  const [selectedModelId, setSelectedModelId] = useState("");
  const [memoryDrawerOpen, setMemoryDrawerOpen] = useState(false);
  const [clearMemoriesConfirmOpen, setClearMemoriesConfirmOpen] = useState(false);
  const [memoryKeyDraft, setMemoryKeyDraft] = useState("");
  const [composerError, setComposerError] = useState<string | null>(null);
  const [statusNotice, setStatusNotice] = useState<string | null>(null);
  const [liveStream, setLiveStream] = useState<LiveStreamState | null>(null);
  const abortControllerRef = useRef<AbortController | null>(null);
  const [pendingPrompt, setPendingPrompt] = useState<{
    sessionId: string | null;
    text: string;
    delivery: "sending" | "sent" | "failed";
    confirmedMessageId?: string;
  } | null>(null);

  useEffect(() => {
    return () => {
      abortControllerRef.current?.abort();
    };
  }, []);

  const modelsQuery = useQuery({
    queryKey: ["settings-models"],
    queryFn: api.getModels,
  });

  const messagesQuery = useQuery({
    queryKey: ["assistant-messages", sessionId],
    queryFn: () => api.listAssistantMessages(sessionId!, 100),
    enabled: Boolean(sessionId),
  });

  const memoriesQuery = useQuery({
    queryKey: ["memories", "global"],
    queryFn: () => api.listMemories({ scope: "global" }),
    enabled: memoryDrawerOpen,
  });

  const modelProfiles = useMemo(
    () => modelsQuery.data?.models ?? [],
    [modelsQuery.data?.models]
  );

  const modelOptions = useMemo<ModelOption[]>(() => {
    return modelProfiles.map((m) => ({
      id: m.id,
      name: m.name || m.model,
      provider: m.provider,
      description: m.model,
      tags: m.is_default ? ["默认"] : undefined,
      isDefault: m.is_default,
    }));
  }, [modelProfiles]);

  useEffect(() => {
    if (modelProfiles.length === 0) return;
    if (selectedModelId && modelProfiles.some((m) => m.id === selectedModelId)) {
      return;
    }
    const def = modelProfiles.find((m) => m.is_default) ?? modelProfiles[0];
    if (def) setSelectedModelId(def.id);
  }, [modelProfiles, selectedModelId]);

  useEffect(() => {
    if (creatingSessionRef.current && sessionId === creatingSessionRef.current) {
      creatingSessionRef.current = null;
      return;
    }
    setLiveStream(null);
    setComposerError(null);
    setStatusNotice(null);
    setAttachments([]);
    setPendingPrompt((pending) => pending && pending.sessionId && pending.sessionId !== sessionId ? null : pending);
  }, [sessionId]);

  useEffect(() => {
    if (!sessionId) return;
    let pendingThinking = "";
    let pendingText = "";
    let flushTimer: number | null = null;

    const flushDeltas = () => {
      if (flushTimer !== null) {
        window.clearTimeout(flushTimer);
        flushTimer = null;
      }
      if (!pendingThinking && !pendingText) return;
      const addThinking = pendingThinking;
      const addText = pendingText;
      pendingThinking = "";
      pendingText = "";
      setLiveStream((prev) => ({
        sessionId,
        thinking: (prev?.sessionId === sessionId ? prev.thinking : "") + addThinking,
        text: (prev?.sessionId === sessionId ? prev.text : "") + addText,
        tools: prev?.sessionId === sessionId ? prev.tools : [],
      }));
    };

    const scheduleFlush = () => {
      if (flushTimer !== null) return;
      flushTimer = window.setTimeout(flushDeltas, 80);
    };

    const unsubscribe = subscribeAssistantEvents((ev: TranscriptEvent) => {
      if (ev.session_id !== sessionId) return;
      const obj = asRecord(ev.payload);

      if (ev.kind === "assistant_delta") {
        const delta = typeof obj.text === "string" ? obj.text : "";
        if (!delta) return;
        pendingText += delta;
        scheduleFlush();
        return;
      }

      if (ev.kind === "thinking") {
        const delta = typeof obj.text === "string" ? obj.text : "";
        if (!delta) return;
        pendingThinking += delta;
        scheduleFlush();
        return;
      }

      if (ev.kind === "tool_call") {
        flushDeltas();
        const callId =
          (typeof obj.id === "string" && obj.id) ||
          ev.event_id ||
          `tool_${Date.now()}`;
        const name =
          (typeof obj.name === "string" && obj.name) || "assistant_tool";
        const args = (obj.arguments ?? obj.args) as
          | Record<string, unknown>
          | string
          | undefined;
        setLiveStream((prev) => {
          const base: LiveStreamState =
            prev?.sessionId === sessionId
              ? prev
              : { sessionId, thinking: "", text: "", tools: [] };
          return {
            ...base,
            tools: [
              ...base.tools,
              { id: callId, name, status: "running", args },
            ],
          };
        });
        return;
      }

      if (ev.kind === "tool_result") {
        flushDeltas();
        const callId =
          (typeof obj.tool_call_id === "string" && obj.tool_call_id) ||
          (typeof obj.id === "string" && obj.id) ||
          "";
        const isErr = obj.is_error === true;
        const output = obj.output;
        setLiveStream((prev) => {
          if (!prev || prev.sessionId !== sessionId) return prev;
          return {
            ...prev,
            tools: prev.tools.map((t) =>
              t.id === callId
                ? {
                    ...t,
                    status: isErr ? "error" : "success",
                    output,
                    error: isErr ? String(output ?? "Tool error") : undefined,
                  }
                : t
            ),
          };
        });
        return;
      }

      if (ev.kind === "assistant_message" || ev.kind === "error") {
        if (flushTimer !== null) {
          window.clearTimeout(flushTimer);
          flushTimer = null;
        }
        pendingThinking = "";
        pendingText = "";
        setLiveStream(null);
        void queryClient.invalidateQueries({
          queryKey: ["assistant-messages", sessionId],
        });
      }
    });

    return () => {
      if (flushTimer !== null) {
        window.clearTimeout(flushTimer);
        flushTimer = null;
      }
      unsubscribe();
    };
  }, [sessionId, queryClient]);

  const handleAddAttachment = async (file: File) => {
    setUploadingAttachment(true);
    setComposerError(null);
    try {
      const res = await api.uploadArtifact(file, {
        ...(sessionId ? { session_id: sessionId } : {}),
        name: file.name,
      });
      const art = res.artifact;
      setAttachments((prev) => [
        ...prev,
        {
          id: art.id,
          name: art.name,
          url: api.artifactDownloadUrl(art.id),
          type: file.type.startsWith("image/") ? "image" : "file",
        },
      ]);
    } catch (err) {
      setComposerError(err instanceof Error ? err.message : "上传附件失败");
    } finally {
      setUploadingAttachment(false);
    }
  };

  const handleRemoveAttachment = (id: string) => {
    setAttachments((prev) => prev.filter((a) => a.id !== id));
  };

  const sendMutation = useMutation({
    mutationFn: async (prompt: string) => {
      let targetSession = session;
      if (!targetSession) {
        const created = await api.createAssistantSession({
          title: prompt.slice(0, 36),
        });
        targetSession = created.session;
        creatingSessionRef.current = targetSession.id;
        setPendingPrompt((pending) => pending ? { ...pending, sessionId: targetSession!.id } : pending);
        onSessionCreated(targetSession);
        void queryClient.invalidateQueries({ queryKey: ["assistant-sessions"] });
      }
      const controller = new AbortController();
      abortControllerRef.current = controller;
      try {
        return {
          targetId: targetSession.id,
          result: await api.sendAssistantMessage(
            targetSession.id,
            {
              prompt,
              model_id: selectedModelId || undefined,
            },
            controller.signal
          ),
        };
      } finally {
        if (abortControllerRef.current === controller) {
          abortControllerRef.current = null;
        }
      }
    },
    onMutate: (prompt) => {
      setComposerError(null);
      setStatusNotice(null);
      setPendingPrompt({ sessionId, text: prompt, delivery: "sending" });
    },
    onSuccess: async ({ targetId, result }) => {
      setPromptText("");
      setAttachments([]);
      setLiveStream(null);
      queryClient.setQueryData<{ messages: AssistantMessage[] }>(
        ["assistant-messages", targetId],
        (current) => ({
          messages: mergeAssistantMessages(current?.messages ?? [], [
            result.user_message,
            result.assistant_message,
          ]),
        }),
      );
      setPendingPrompt((pending) => pending ? {
        ...pending,
        sessionId: targetId,
        delivery: "sent",
        confirmedMessageId: result.user_message.id,
      } : pending);
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["assistant-messages", targetId] }),
        queryClient.invalidateQueries({ queryKey: ["assistant-sessions"] }),
      ]);
    },
    onError: (err) => {
      setLiveStream(null);
      const isAbort =
        (err instanceof DOMException && err.name === "AbortError") ||
        (err instanceof Error && err.name === "AbortError");
      if (isAbort) {
        setPendingPrompt(null);
        setComposerError(null);
        setStatusNotice("已取消当前主助手请求");
        const activeId = creatingSessionRef.current ?? sessionId;
        if (activeId) {
          void queryClient.invalidateQueries({ queryKey: ["assistant-messages", activeId] });
        }
        void queryClient.invalidateQueries({ queryKey: ["assistant-sessions"] });
        return;
      }
      setPendingPrompt((pending) => pending ? { ...pending, delivery: "failed" } : pending);
      setComposerError(err instanceof Error ? err.message : "主助手请求失败");
    },
  });

  const upsertMemoryMutation = useMutation({
    mutationFn: (body: { key: string; content: string }) =>
      api.upsertMemory({
        scope: "global",
        key: body.key,
        content: body.content,
      }),
    onSuccess: () => {
      setMemoryKeyDraft("");
      void queryClient.invalidateQueries({ queryKey: ["memories", "global"] });
    },
    onError: (err) => {
      setComposerError(err instanceof Error ? err.message : "保存记忆失败");
    },
  });

  const updateMemoryMutation = useMutation({
    mutationFn: (body: { id: string; key: string; content: string }) =>
      api.updateMemory(body.id, {
        scope: "global",
        key: body.key,
        content: body.content,
      }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["memories", "global"] });
    },
    onError: (err) => {
      setComposerError(err instanceof Error ? err.message : "更新记忆失败");
    },
  });

  const deleteMemoryMutation = useMutation({
    mutationFn: (id: string) => api.deleteMemory(id),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["memories", "global"] });
    },
  });

  const messages = useMemo<AssistantMessage[]>(
    () => messagesQuery.data?.messages ?? [],
    [messagesQuery.data?.messages]
  );
  const visiblePendingPrompt = pendingPrompt?.sessionId === sessionId ? pendingPrompt : null;

  useEffect(() => {
    if (
      visiblePendingPrompt?.confirmedMessageId &&
      messages.some((msg) => msg.id === visiblePendingPrompt.confirmedMessageId)
    ) {
      setPendingPrompt(null);
    }
  }, [messages, visiblePendingPrompt]);

  const globalMemories = useMemo<MemoryRecord[]>(
    () => memoriesQuery.data?.memories ?? [],
    [memoriesQuery.data?.memories]
  );

  const memoryById = useMemo(() => {
    const map = new Map<string, MemoryRecord>();
    for (const m of globalMemories) map.set(m.id, m);
    return map;
  }, [globalMemories]);

  const memoryItems = useMemo<MemoryItem[]>(() => {
    return globalMemories.map((m) => ({
      id: m.id,
      text: m.content,
      source: `key: ${m.key}${m.tags?.length ? ` · ${m.tags.join(", ")}` : ""}`,
    }));
  }, [globalMemories]);

  const isStreaming =
    sendMutation.isPending ||
    Boolean(liveStream && liveStream.sessionId === sessionId);

  return (
    <div className="flex flex-1 min-w-0 h-full overflow-hidden bg-white dark:bg-zinc-900">
      <div className="flex flex-1 flex-col min-w-0 h-full">
        {/* Header */}
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-zinc-200 dark:border-zinc-800 px-4 py-2.5 shrink-0 bg-white/95 dark:bg-zinc-900/95">
          <div className="flex items-center gap-2.5 min-w-0">
            {onOpenMobileList && (
              <button
                type="button"
                onClick={onOpenMobileList}
                className="lg:hidden rounded-lg border border-zinc-200 dark:border-zinc-700 p-1.5 text-zinc-500 hover:text-zinc-800 dark:hover:text-zinc-200"
                title="会话列表"
              >
                <UiIcon name="layers" size={15} />
              </button>
            )}
            <div className="rounded-xl bg-indigo-50 dark:bg-indigo-950/60 p-1.5 text-indigo-600 dark:text-indigo-400 shrink-0">
              <UiIcon name="sparkles" size={16} />
            </div>
            <div className="min-w-0">
              <div className="flex items-center gap-2">
                <h1 className="text-sm font-bold text-zinc-900 dark:text-zinc-100 truncate">
                  {session?.title || "主助手 (Hub Assistant)"}
                </h1>
                <StatusIndicator
                  status={isStreaming ? "busy" : "online"}
                  label={isStreaming ? "思考/执行中" : "就绪"}
                />
              </div>
              <p className="text-[11px] text-zinc-500 dark:text-zinc-400 truncate">
                支持集群观测、跨会话检索、记忆读写与一键编排工作流
              </p>
            </div>
          </div>

          <div className="flex items-center gap-2 shrink-0">
            {modelOptions.length > 0 ? (
              <ModelSelector
                models={modelOptions}
                selectedId={selectedModelId}
                onSelect={(m) => setSelectedModelId(m.id)}
                placeholder="选择模型..."
              />
            ) : (
              <button
                type="button"
                onClick={() => navigate("/settings?tab=models", { state: { backgroundLocation: location } })}
                className="inline-flex items-center gap-1.5 rounded-xl border border-amber-300 dark:border-amber-800 bg-amber-50 dark:bg-amber-950/40 px-2.5 py-1.5 text-xs font-medium text-amber-700 dark:text-amber-300 hover:bg-amber-100"
              >
                <UiIcon name="sliders" size={13} />
                <span>配置模型源</span>
              </button>
            )}

            <button
              type="button"
              onClick={() => setMemoryDrawerOpen((v) => !v)}
              className={`inline-flex items-center gap-1.5 rounded-xl border px-2.5 py-1.5 text-xs font-medium transition-colors ${
                memoryDrawerOpen
                  ? "border-indigo-500 bg-indigo-50 dark:bg-indigo-950/50 text-indigo-700 dark:text-indigo-300"
                  : "border-zinc-200 dark:border-zinc-700 text-zinc-600 dark:text-zinc-300 hover:bg-zinc-100 dark:hover:bg-zinc-800"
              }`}
            >
              <UiIcon name="layers" size={13} />
              <span>全局记忆</span>
            </button>
          </div>
        </div>

        {/* Messages Stream */}
        <div className="flex-1 overflow-y-auto px-4 py-5 sm:px-6">
          <div className="mx-auto max-w-4xl space-y-4">
            {messagesQuery.isLoading ? (
              <div className="flex items-center justify-center gap-2 py-12 text-xs text-zinc-400">
                <UiIcon name="loader" size={16} className="animate-spin" />
                <span>加载主助手对话记录...</span>
              </div>
            ) : messages.length === 0 && !isStreaming && !visiblePendingPrompt ? (
              <EmptyState
                icon="sparkles"
                title="Hub 主助手已就绪"
                description="你可以询问节点健康状况、检索历史会话记录、保存全局记忆，或直接发起工作流任务。"
              />
            ) : (
              <>
              {messages.map((msg) => {
                if (msg.role === "user") {
                  return (
                    <div key={msg.id} className="flex justify-end">
                      <div className="max-w-[82%] rounded-2xl rounded-tr-sm bg-indigo-600 px-4 py-2.5 text-sm text-white shadow-sm whitespace-pre-wrap break-words">
                        {msg.content}
                      </div>
                    </div>
                  );
                }

                const thinkingText =
                  typeof msg.metadata?.thinking === "string"
                    ? msg.metadata.thinking
                    : "";
                const persistedToolCalls = Array.isArray(msg.tool_calls)
                  ? msg.tool_calls
                  : [];

                return (
                  <div key={msg.id} className="space-y-2">
                    {thinkingText && <ThinkingBlock content={thinkingText} />}
                    {persistedToolCalls.map((tc, idx) => (
                      <ToolCallBadge
                        key={tc.id || `${msg.id}-tc-${idx}`}
                        name={tc.name}
                        status={tc.error ? "error" : "success"}
                        args={
                          typeof tc.arguments === "string" ||
                          (tc.arguments && typeof tc.arguments === "object")
                            ? (tc.arguments as Record<string, unknown> | string)
                            : undefined
                        }
                        output={tc.result}
                        error={tc.error}
                      />
                    ))}
                    <div className="rounded-2xl border border-zinc-100 dark:border-zinc-800/80 bg-zinc-50/50 dark:bg-zinc-950/30 px-4 py-3">
                      <StreamMarkdown content={msg.content} />
                      {msg.metadata && (
                        <div className="mt-2 flex flex-wrap items-center gap-2 border-t border-zinc-100 dark:border-zinc-800/70 pt-2 text-[10.5px] font-mono text-zinc-400">
                          {msg.metadata.model && <span>{msg.metadata.model}</span>}
                          {(msg.metadata.tokens_in !== undefined ||
                            msg.metadata.tokens_out !== undefined) && (
                            <span>
                              tokens: {msg.metadata.tokens_in ?? 0} in /{" "}
                              {msg.metadata.tokens_out ?? 0} out
                            </span>
                          )}
                          {typeof msg.metadata.tool_calls === "number" &&
                            msg.metadata.tool_calls > 0 && (
                              <span>tools: {msg.metadata.tool_calls}</span>
                            )}
                        </div>
                      )}
                    </div>
                  </div>
                );
              })}
              {visiblePendingPrompt && !messages.some((msg) => msg.id === visiblePendingPrompt.confirmedMessageId) && (
                <div key="optimistic-user-message" className="flex justify-end" aria-live="polite">
                  <div className="max-w-[82%] rounded-2xl rounded-tr-sm border border-[var(--fleet-border)] bg-[var(--fleet-hover)] px-4 py-2.5 text-sm text-[var(--fleet-text)] shadow-sm whitespace-pre-wrap break-words">
                    <p>{visiblePendingPrompt.text}</p>
                    <p className="mt-1.5 text-right text-[10px] text-[var(--fleet-muted)]">
                      {visiblePendingPrompt.delivery === "sending"
                        ? "已发送 · 助手处理中"
                        : visiblePendingPrompt.delivery === "sent"
                          ? "已完成 · 正在同步会话记录"
                          : "发送失败 · 输入仍保留在下方"}
                    </p>
                  </div>
                </div>
              )}
              </>
            )}

            {/* Live Streaming Turn via SSE assistant.event */}
            {isStreaming && (
              <div className="space-y-2">
                {liveStream?.thinking && (
                  <ThinkingBlock
                    content={liveStream.thinking}
                    isThinking={!liveStream.text}
                  />
                )}
                {liveStream?.tools.map((tc) => (
                  <ToolCallBadge
                    key={tc.id}
                    name={tc.name}
                    status={tc.status}
                    args={tc.args}
                    output={tc.output}
                    error={tc.error}
                  />
                ))}
                <div className="rounded-2xl border border-indigo-200/70 dark:border-indigo-900/60 bg-indigo-50/30 dark:bg-indigo-950/20 px-4 py-3">
                  <StreamMarkdown
                    content={liveStream?.text || "正在思考并调用工具..."}
                    isStreaming
                  />
                </div>
              </div>
            )}

            <AutoScrollAnchor
              isStreaming={isStreaming}
              contentKey={`${messages.length}:${liveStream?.text?.length ?? 0}:${liveStream?.thinking?.length ?? 0}`}
            />
          </div>
        </div>

        {/* Composer */}
        <div className="border-t border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 px-4 py-3 shrink-0">
          {statusNotice && (
            <div
              role="status"
              className="mx-auto mb-2 max-w-4xl flex items-center gap-1.5 text-xs text-amber-600 dark:text-amber-400"
            >
              <UiIcon name="info" size={13} />
              <span>{statusNotice}</span>
            </div>
          )}

          {composerError && (
            <div className="mx-auto mb-2 max-w-4xl flex items-center gap-1.5 text-xs text-rose-600 dark:text-rose-400">
              <UiIcon name="alert-triangle" size={13} />
              <span>{composerError}</span>
            </div>
          )}

          <ChatPromptInput
            value={promptText}
            onChange={setPromptText}
            onSubmit={() => {
              const trimmed = promptText.trim();
              if ((!trimmed && attachments.length === 0) || sendMutation.isPending) {
                return;
              }
              const attachmentSuffix =
                attachments.length > 0
                  ? `\n\n[Attached Artifacts]\n${attachments
                      .map(
                        (a) =>
                          `- ${a.name} (artifact:${a.id}${
                            a.url ? `, ${window.location.origin}${a.url}` : ""
                          })`
                      )
                      .join("\n")}`
                  : "";
              sendMutation.mutate(`${trimmed}${attachmentSuffix}`.trim());
            }}
            onStop={() => {
              abortControllerRef.current?.abort();
            }}
            isGenerating={sendMutation.isPending}
            allowAttachments={true}
            attachments={attachments}
            onAddAttachment={(file) => void handleAddAttachment(file)}
            onRemoveAttachment={handleRemoveAttachment}
            disabled={sendMutation.isPending || uploadingAttachment}
            placeholder={
              uploadingAttachment
                ? "正在上传附件产物..."
                : "向 Hub 主助手提问，或下达跨节点调度指令..."
            }
          />
        </div>
      </div>

      {/* Quick Global Memory Drawer */}
      {memoryDrawerOpen && (
        <>
          <div
            className="fixed inset-0 z-30 bg-black/40 xl:hidden"
            onClick={() => setMemoryDrawerOpen(false)}
            aria-hidden="true"
          />
          <aside
            aria-label="全局记忆抽屉"
            className="fixed inset-y-0 right-0 z-40 flex h-full w-80 max-w-[90vw] sm:w-96 shrink-0 flex-col border-l border-zinc-200 dark:border-zinc-800 bg-zinc-50 dark:bg-zinc-950 shadow-2xl xl:static xl:z-auto xl:bg-zinc-50/70 xl:dark:bg-zinc-950/50 xl:shadow-none"
          >
          <div className="flex items-center justify-between border-b border-zinc-200 dark:border-zinc-800 px-4 py-3 shrink-0">
            <div className="flex items-center gap-2">
              <UiIcon name="layers" size={15} className="text-indigo-500" />
              <span className="text-xs font-bold text-zinc-900 dark:text-zinc-100">
                全局记忆 (Global Memories)
              </span>
            </div>
            <button
              type="button"
              onClick={() => setMemoryDrawerOpen(false)}
              aria-label="关闭记忆抽屉"
              className="rounded-lg p-1 text-zinc-400 hover:bg-zinc-200/60 dark:hover:bg-zinc-800 hover:text-zinc-700 dark:hover:text-zinc-200"
            >
              <UiIcon name="x" size={15} />
            </button>
          </div>

          <div className="flex-1 overflow-y-auto p-3 space-y-3">
            <div className="rounded-xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-3 space-y-1.5">
              <label className="block text-[11px] font-medium text-zinc-600 dark:text-zinc-400">
                新增记忆 Key（可选，留空自动生成）
              </label>
              <input
                type="text"
                value={memoryKeyDraft}
                onChange={(e) => setMemoryKeyDraft(e.target.value)}
                placeholder="例如：deploy.env / code.style"
                className="w-full rounded-lg border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-2.5 py-1.5 font-mono text-xs text-zinc-800 dark:text-zinc-100 focus:border-indigo-500 focus:outline-none"
              />
            </div>

            <MemoryPanel
              title="持久化全局记忆"
              note="主助手每次对话都会自动注入此处保存的全局记忆。"
              items={memoryItems}
              addPlaceholder="输入记忆内容后回车保存..."
              addText={upsertMemoryMutation.isPending ? "保存中..." : "保存"}
              onAdd={(text) => {
                const key =
                  memoryKeyDraft.trim() ||
                  `mem_${new Date().toISOString().slice(0, 10)}_${Math.random()
                    .toString(36)
                    .slice(2, 6)}`;
                upsertMemoryMutation.mutate({ key, content: text });
              }}
              onEdit={(id, text) => {
                const orig = memoryById.get(id);
                updateMemoryMutation.mutate({
                  id,
                  key: orig?.key || id,
                  content: text,
                });
              }}
              onDelete={(id) => deleteMemoryMutation.mutate(id)}
              onClearAll={() => {
                if (globalMemories.length > 0) {
                  setClearMemoriesConfirmOpen(true);
                }
              }}
            />
          </div>
        </aside>
        </>
      )}

      <ConfirmDialog
        isOpen={clearMemoriesConfirmOpen}
        tone="danger"
        title="清空全部全局记忆"
        description={`确定要删除全部 ${globalMemories.length} 条全局记忆吗？此操作不可撤销。`}
        confirmText="清空全部"
        cancelText="取消"
        loading={deleteMemoryMutation.isPending}
        onCancel={() => setClearMemoriesConfirmOpen(false)}
        onConfirm={() => {
          for (const m of globalMemories) {
            deleteMemoryMutation.mutate(m.id);
          }
          setClearMemoriesConfirmOpen(false);
        }}
      />
    </div>
  );
};

export default HubAssistantPane;
