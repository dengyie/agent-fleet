import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../../api/client";
import type { SessionSummary } from "../../api/types";
import { createClientToken } from "../../utils/format";
import { ChatPromptInput, type Attachment } from "../ui/ChatPromptInput";
import { Tag } from "../ui/Tag";
import { UiIcon } from "../ui/UiIcon";

interface SlashCommandItem {
  command: string;
  label: string;
  description: string;
  icon: "square" | "git-branch" | "cpu" | "sliders" | "lock" | "zap" | "layers" | "x";
}

const SLASH_COMMANDS: SlashCommandItem[] = [
  {
    command: "/stop",
    label: "/stop",
    description: "停止当前运行中的 Turn",
    icon: "square",
  },
  {
    command: "/diff",
    label: "/diff",
    description: "打开 Diff & 评审抽屉",
    icon: "git-branch",
  },
  {
    command: "/model ",
    label: "/model <name>",
    description: "设置下一条消息的 Model 覆盖",
    icon: "cpu",
  },
  {
    command: "/effort ",
    label: "/effort <low|medium|high|xhigh>",
    description: "设置推理深度 Effort 覆盖",
    icon: "sliders",
  },
  {
    command: "/mode full-access",
    label: "/mode full-access",
    description: "切换运行模式为 full-access（完全权限）",
    icon: "zap",
  },
  {
    command: "/mode confirm",
    label: "/mode confirm",
    description: "切换运行模式为 confirm（高风险工具需审批）",
    icon: "lock",
  },
  {
    command: "/mode auto",
    label: "/mode auto",
    description: "切换运行模式为 auto（自动执行）",
    icon: "zap",
  },
  {
    command: "/mode plan",
    label: "/mode plan",
    description: "切换运行模式为 plan（只规划不修改）",
    icon: "sliders",
  },
  {
    command: "/queue",
    label: "/queue",
    description: "切换并聚焦 Prompt Queue 排队输入",
    icon: "layers",
  },
  {
    command: "/clear",
    label: "/clear",
    description: "清空当前输入框内容",
    icon: "x",
  },
];

interface MentionMatch {
  query: string;
  start: number;
  end: number;
}

function detectMentionAtCursor(text: string, cursor: number): MentionMatch | null {
  const safeCursor = Math.max(0, Math.min(cursor, text.length));
  const before = text.slice(0, safeCursor);
  const match = /(?:^|\s)@([^\s@]*)$/.exec(before);
  if (!match) return null;
  const query = match[1] ?? "";
  const atIndex = before.lastIndexOf("@");
  if (atIndex < 0) return null;
  return {
    query,
    start: atIndex,
    end: safeCursor,
  };
}

export function draftStorageKey(operatorId: string, sessionId: string): string {
  return `agf:draft:v1:${operatorId}:${sessionId}`;
}

function readSessionDraft(key: string): string {
  try {
    return sessionStorage.getItem(key) ?? "";
  } catch {
    return "";
  }
}

function writeSessionDraft(key: string, value: string): void {
  try {
    if (value.length > 0) {
      sessionStorage.setItem(key, value);
    } else {
      sessionStorage.removeItem(key);
    }
  } catch {
    // Best-effort draft storage; ignore quota or restricted storage errors.
  }
}

export function removeSessionDraft(key: string): void {
  try {
    sessionStorage.removeItem(key);
  } catch {
    // Ignore storage removal errors.
  }
}

export interface SessionComposerProps {
  session: SessionSummary;
  operatorId: string;
  sendPending: boolean;
  pendingBlocksSend: boolean;
  steerPending: boolean;
  onSendMessage: (text: string, attachments: Attachment[]) => boolean;
  onSteer: (sessionId: string, text: string, clientToken: string) => Promise<boolean>;
  onStop: () => void;
  onToggleDiffDrawer?: () => void;
  onFocusQueue: () => void;
  onSetModelOverride: (val: string) => void;
  onSetEffortOverride: (val: string) => void;
  onSetModeOverride: (val: string) => void;
  onOpenRuntimePanel: () => void;
  onComposerError: (msg: string | null) => void;
}

export const SessionComposer: React.FC<SessionComposerProps> = React.memo(
  ({
    session,
    operatorId,
    sendPending,
    pendingBlocksSend,
    steerPending,
    onSendMessage,
    onSteer,
    onStop,
    onToggleDiffDrawer,
    onFocusQueue,
    onSetModelOverride,
    onSetEffortOverride,
    onSetModeOverride,
    onOpenRuntimePanel,
    onComposerError,
  }) => {
    const sessionId = session.id;
    const composerRef = useRef<HTMLTextAreaElement | null>(null);
    const draftKey = draftStorageKey(operatorId, sessionId);

    const [promptText, setPromptText] = useState(() => readSessionDraft(draftKey));
    const [cursorPos, setCursorPos] = useState(() => readSessionDraft(draftKey).length);
    const [attachments, setAttachments] = useState<Attachment[]>([]);
    const [uploadingAttachment, setUploadingAttachment] = useState(false);
    const [slashDismissed, setSlashDismissed] = useState(false);
    const [slashActiveIndex, setSlashActiveIndex] = useState(0);
    const [mentionDismissedToken, setMentionDismissedToken] = useState<string | null>(null);
    const [debouncedMentionQuery, setDebouncedMentionQuery] = useState("");
    const [mentionActiveIndex, setMentionActiveIndex] = useState(0);

    const steerTokenRef = useRef<{ key: string; token: string } | null>(null);
    const prevDraftKeyRef = useRef<string>(draftKey);
    const sessionIdRef = useRef(sessionId);
    sessionIdRef.current = sessionId;

    useEffect(() => {
      steerTokenRef.current = null;
    }, [sessionId, promptText]);

    const updateDraftText = useCallback(
      (nextText: string) => {
        setPromptText(nextText);
        writeSessionDraft(draftKey, nextText);
      },
      [draftKey]
    );

    useEffect(() => {
      if (prevDraftKeyRef.current === draftKey) return;
      prevDraftKeyRef.current = draftKey;
      const restored = readSessionDraft(draftKey);
      setPromptText(restored);
      setCursorPos(restored.length);
      setSlashDismissed(false);
      setMentionDismissedToken(null);
      onComposerError(null);
    }, [draftKey, onComposerError]);

    const slashMatches = useMemo(() => {
      if (!promptText.startsWith("/") || promptText.includes("\n") || slashDismissed) {
        return [];
      }
      const lower = promptText.toLowerCase();
      return SLASH_COMMANDS.filter((item) => item.command.toLowerCase().startsWith(lower));
    }, [promptText, slashDismissed]);

    const slashPopoverOpen = slashMatches.length > 0;

    useEffect(() => {
      setSlashActiveIndex(0);
    }, [promptText]);

    const hasWorkDir = session.file_search_available === true;
    const mentionMatch = useMemo(() => {
      if (!hasWorkDir || slashPopoverOpen) return null;
      return detectMentionAtCursor(promptText, cursorPos);
    }, [hasWorkDir, slashPopoverOpen, promptText, cursorPos]);

    const mentionToken = mentionMatch ? `${mentionMatch.start}:${mentionMatch.query}` : null;
    const mentionPopoverCandidate =
      Boolean(sessionId) && mentionMatch !== null && mentionToken !== mentionDismissedToken;

    useEffect(() => {
      if (!mentionPopoverCandidate || !mentionMatch) {
        setDebouncedMentionQuery("");
        return;
      }
      const timer = setTimeout(() => {
        setDebouncedMentionQuery(mentionMatch.query);
      }, 200);
      return () => clearTimeout(timer);
    }, [mentionPopoverCandidate, mentionMatch]);

    const fileSearchQuery = useQuery({
      queryKey: ["session-files", sessionId, debouncedMentionQuery],
      queryFn: () => api.searchSessionFiles(sessionId, debouncedMentionQuery, 20),
      enabled: Boolean(sessionId && hasWorkDir && mentionPopoverCandidate),
      staleTime: 10_000,
      retry: false,
    });

    const mentionFiles = useMemo(
      () => fileSearchQuery.data?.files ?? [],
      [fileSearchQuery.data?.files]
    );
    const mentionPopoverOpen = mentionPopoverCandidate;

    useEffect(() => {
      setMentionActiveIndex(0);
    }, [mentionFiles.length, debouncedMentionQuery]);

    const handleAddAttachment = async (file: File) => {
      setUploadingAttachment(true);
      onComposerError(null);
      try {
        const res = await api.uploadArtifact(file, {
          session_id: sessionId,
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
        onComposerError(err instanceof Error ? err.message : "上传附件失败");
      } finally {
        setUploadingAttachment(false);
      }
    };

    const handleRemoveAttachment = (id: string) => {
      setAttachments((prev) => prev.filter((a) => a.id !== id));
    };

    const handleSelectSlashCommand = (cmd: SlashCommandItem) => {
      setSlashDismissed(false);
      switch (cmd.command) {
        case "/stop":
          updateDraftText("");
          if (session.capabilities?.stop && session.status === "running") {
            onStop();
          }
          break;
        case "/diff":
          updateDraftText("");
          onToggleDiffDrawer?.();
          break;
        case "/model ":
          updateDraftText("/model ");
          onOpenRuntimePanel();
          requestAnimationFrame(() => {
            const el = composerRef.current;
            if (el) {
              el.focus();
              el.setSelectionRange(7, 7);
            }
          });
          break;
        case "/effort ":
          updateDraftText("/effort ");
          onOpenRuntimePanel();
          requestAnimationFrame(() => {
            const el = composerRef.current;
            if (el) {
              el.focus();
              el.setSelectionRange(8, 8);
            }
          });
          break;
        case "/mode full-access":
          onSetModeOverride("full-access");
          updateDraftText("");
          break;
        case "/mode confirm":
          onSetModeOverride("confirm");
          updateDraftText("");
          break;
        case "/mode auto":
          onSetModeOverride("auto");
          updateDraftText("");
          break;
        case "/mode plan":
          onSetModeOverride("plan");
          updateDraftText("");
          break;
        case "/queue":
          updateDraftText("");
          onFocusQueue();
          break;
        case "/clear":
          updateDraftText("");
          onComposerError(null);
          break;
        default:
          updateDraftText(cmd.command);
          break;
      }
    };

    const handleSelectMentionFile = (relPath: string) => {
      if (!mentionMatch) return;
      const prefix = promptText.slice(0, mentionMatch.start);
      const suffix = promptText.slice(mentionMatch.end);
      const inserted = `@${relPath} `;
      const nextText = `${prefix}${inserted}${suffix}`;
      const nextCursor = prefix.length + inserted.length;
      updateDraftText(nextText);
      setCursorPos(nextCursor);
      setMentionDismissedToken(null);
      requestAnimationFrame(() => {
        const el = composerRef.current;
        if (el) {
          el.focus();
          el.setSelectionRange(nextCursor, nextCursor);
        }
      });
    };

    const handleSubmitComposer = () => {
      const trimmed = promptText.trim();
      if (!trimmed && attachments.length === 0) return;

      if (trimmed.startsWith("/model ")) {
        const val = trimmed.slice("/model ".length).trim();
        if (val) {
          onSetModelOverride(val);
          updateDraftText("");
          onComposerError(null);
          return;
        }
      }
      if (trimmed.startsWith("/effort ")) {
        const val = trimmed.slice("/effort ".length).trim();
        if (val) {
          onSetEffortOverride(val);
          updateDraftText("");
          onComposerError(null);
          return;
        }
      }
      if (trimmed.startsWith("/mode ")) {
        const val = trimmed.slice("/mode ".length).trim();
        if (val) {
          onSetModeOverride(val);
          updateDraftText("");
          onComposerError(null);
          return;
        }
      }
      if (trimmed === "/clear") {
        updateDraftText("");
        onComposerError(null);
        return;
      }
      if (trimmed === "/stop") {
        updateDraftText("");
        if (session.capabilities?.stop && session.status === "running") {
          onStop();
        }
        return;
      }
      if (trimmed === "/diff") {
        updateDraftText("");
        onToggleDiffDrawer?.();
        return;
      }
      if (trimmed === "/queue") {
        updateDraftText("");
        onFocusQueue();
        return;
      }

      if (pendingBlocksSend || sendPending) return;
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
      const text = `${trimmed}${attachmentSuffix}`.trim();
      const accepted = onSendMessage(text, attachments);
      if (accepted) {
        updateDraftText("");
        setAttachments([]);
        onComposerError(null);
      }
    };

    const handleComposerKeyDown = (
      e: React.KeyboardEvent<HTMLTextAreaElement>
    ): boolean | void => {
      if (slashPopoverOpen && slashMatches.length > 0) {
        if (e.key === "ArrowDown") {
          e.preventDefault();
          setSlashActiveIndex((idx) => (idx + 1) % slashMatches.length);
          return true;
        }
        if (e.key === "ArrowUp") {
          e.preventDefault();
          setSlashActiveIndex(
            (idx) => (idx - 1 + slashMatches.length) % slashMatches.length
          );
          return true;
        }
        if (e.key === "Enter" || e.key === "Tab") {
          if (e.nativeEvent.isComposing) return;
          e.preventDefault();
          const chosen = slashMatches[slashActiveIndex] ?? slashMatches[0];
          if (chosen) handleSelectSlashCommand(chosen);
          return true;
        }
        if (e.key === "Escape") {
          e.preventDefault();
          setSlashDismissed(true);
          return true;
        }
      }

      if (mentionPopoverOpen) {
        if (e.key === "ArrowDown" && mentionFiles.length > 0) {
          e.preventDefault();
          setMentionActiveIndex((idx) => (idx + 1) % mentionFiles.length);
          return true;
        }
        if (e.key === "ArrowUp" && mentionFiles.length > 0) {
          e.preventDefault();
          setMentionActiveIndex(
            (idx) => (idx - 1 + mentionFiles.length) % mentionFiles.length
          );
          return true;
        }
        if ((e.key === "Enter" || e.key === "Tab") && mentionFiles.length > 0) {
          if (e.nativeEvent.isComposing) return;
          e.preventDefault();
          const chosen = mentionFiles[mentionActiveIndex] ?? mentionFiles[0];
          if (chosen) handleSelectMentionFile(chosen);
          return true;
        }
        if (e.key === "Escape") {
          e.preventDefault();
          if (mentionToken) setMentionDismissedToken(mentionToken);
          return true;
        }
      }
    };

    const handleClickSteer = async () => {
      const text = promptText.trim();
      if (!text) return;
      const targetSessionId = sessionId;
      const key = `${targetSessionId}:${text}`;
      let clientToken: string;
      if (steerTokenRef.current?.key === key) {
        clientToken = steerTokenRef.current.token;
      } else {
        clientToken = createClientToken();
        steerTokenRef.current = { key, token: clientToken };
      }
      const ok = await onSteer(targetSessionId, text, clientToken);
      if (ok) {
        removeSessionDraft(draftStorageKey(operatorId, targetSessionId));
        if (steerTokenRef.current?.key === key) {
          steerTokenRef.current = null;
        }
        if (sessionIdRef.current === targetSessionId) {
          setPromptText("");
          onComposerError(null);
        }
      }
    };

    return (
      <>
        {!session.capabilities?.read_only && promptText.trim().length > 0 && (
          <div className="mx-auto mb-1.5 flex max-w-4xl items-center justify-between gap-2">
            <Tag label="草稿已暂存" tone="amber" size="sm" icon="clock" />
          </div>
        )}

        <ChatPromptInput
          inputRef={composerRef}
          value={promptText}
          onChange={(nextVal) => {
            updateDraftText(nextVal);
            setSlashDismissed(false);
          }}
          onSelectionChange={(pos) => setCursorPos(pos)}
          onKeyDown={handleComposerKeyDown}
          onSubmit={handleSubmitComposer}
          onStop={onStop}
          isGenerating={session.status === "running"}
          disabled={
            session.capabilities?.read_only ||
            sendPending ||
            pendingBlocksSend ||
            uploadingAttachment
          }
          allowAttachments={!session.capabilities?.read_only}
          attachments={attachments}
          onAddAttachment={(file) => void handleAddAttachment(file)}
          onRemoveAttachment={handleRemoveAttachment}
          topOverlay={
            slashPopoverOpen ? (
              <div
                role="listbox"
                aria-label="斜杠命令菜单"
                className="rounded-xl border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 shadow-xl overflow-hidden"
              >
                <div className="flex items-center justify-between border-b border-zinc-100 dark:border-zinc-800 px-3 py-1.5 text-[10.5px] font-medium text-zinc-400">
                  <span>斜杠命令 (↑↓ 选择，Enter / Tab 确认，Esc 关闭)</span>
                  <span>{slashMatches.length}</span>
                </div>
                <div className="max-h-56 overflow-y-auto p-1">
                  {slashMatches.map((cmd, idx) => {
                    const active = idx === slashActiveIndex;
                    return (
                      <button
                        key={cmd.command}
                        type="button"
                        onMouseEnter={() => setSlashActiveIndex(idx)}
                        onClick={() => handleSelectSlashCommand(cmd)}
                        className={`w-full flex items-center justify-between gap-3 rounded-lg px-2.5 py-1.5 text-left text-xs transition-colors ${
                          active
                            ? "bg-indigo-50 dark:bg-indigo-950/60 text-indigo-700 dark:text-indigo-200"
                            : "text-zinc-700 dark:text-zinc-300 hover:bg-zinc-50 dark:hover:bg-zinc-800/60"
                        }`}
                      >
                        <span className="flex items-center gap-2 min-w-0">
                          <UiIcon
                            name={cmd.icon}
                            size={13}
                            className={active ? "text-indigo-500" : "text-zinc-400"}
                          />
                          <span className="font-mono font-semibold shrink-0">
                            {cmd.label}
                          </span>
                        </span>
                        <span className="text-[11px] text-zinc-400 truncate">
                          {cmd.description}
                        </span>
                      </button>
                    );
                  })}
                </div>
              </div>
            ) : mentionPopoverOpen ? (
              <div
                role="listbox"
                aria-label="工作区文件提及补全"
                className="rounded-xl border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 shadow-xl overflow-hidden"
              >
                <div className="flex items-center justify-between border-b border-zinc-100 dark:border-zinc-800 px-3 py-1.5 text-[10.5px] font-medium text-zinc-400">
                  <span className="truncate">
                    引用工作区文件 {mentionMatch?.query ? `@${mentionMatch.query}` : "@"}
                  </span>
                  {fileSearchQuery.isFetching ? (
                    <UiIcon name="loader" size={12} className="animate-spin text-indigo-500" />
                  ) : (
                    <span>{mentionFiles.length} 项</span>
                  )}
                </div>
                {fileSearchQuery.isError ? (
                  <div className="px-3 py-2 text-[11px] text-rose-500">
                    搜索文件失败：
                    {fileSearchQuery.error instanceof Error
                      ? fileSearchQuery.error.message
                      : "节点离线或超时"}
                  </div>
                ) : mentionFiles.length === 0 ? (
                  <div className="px-3 py-2.5 text-[11px] text-zinc-400">
                    {fileSearchQuery.isFetching ? "正在搜索文件..." : "未找到匹配的文件"}
                  </div>
                ) : (
                  <div className="max-h-56 overflow-y-auto p-1">
                    {mentionFiles.map((filePath, idx) => {
                      const active = idx === mentionActiveIndex;
                      return (
                        <button
                          key={filePath}
                          type="button"
                          onMouseEnter={() => setMentionActiveIndex(idx)}
                          onClick={() => handleSelectMentionFile(filePath)}
                          className={`w-full flex items-center gap-2 rounded-lg px-2.5 py-1.5 text-left font-mono text-[11.5px] transition-colors ${
                            active
                              ? "bg-indigo-50 dark:bg-indigo-950/60 text-indigo-700 dark:text-indigo-200"
                              : "text-zinc-700 dark:text-zinc-300 hover:bg-zinc-50 dark:hover:bg-zinc-800/60"
                          }`}
                        >
                          <UiIcon
                            name="code"
                            size={12}
                            className={
                              active ? "text-indigo-500 shrink-0" : "text-zinc-400 shrink-0"
                            }
                          />
                          <span className="truncate">{filePath}</span>
                        </button>
                      );
                    })}
                  </div>
                )}
              </div>
            ) : null
          }
          placeholder={
            uploadingAttachment
              ? "正在上传附件产物..."
              : session.capabilities?.read_only
                ? "当前会话为只读模式"
                : session.status === "running"
                  ? "任务运行中，可点击 Steer（插话引导）或加入排队..."
                  : "输入指令（支持 / 命令、@ 引用文件，Enter 发送）"
          }
        />

        {session.status === "running" && !session.capabilities?.read_only && (
          <div className="mx-auto mt-2 max-w-4xl flex flex-wrap items-center justify-between gap-2 text-xs">
            <span className="text-[11px] text-zinc-500 dark:text-zinc-400">
              当前 Turn 运行中：可实时插话引导，或将消息送入普通排队
            </span>
            <div className="flex items-center gap-2">
              {session.capabilities?.steer !== false && (
                <button
                  type="button"
                  disabled={
                    !promptText.trim() ||
                    steerPending ||
                    sendPending ||
                    pendingBlocksSend
                  }
                  onClick={() => void handleClickSteer()}
                  className="inline-flex items-center gap-1.5 rounded-xl bg-indigo-600 hover:bg-indigo-500 px-3 py-1.5 text-[11px] font-semibold text-white shadow-sm transition-colors disabled:opacity-40"
                >
                  {steerPending ? (
                    <UiIcon name="loader" size={12} className="animate-spin" />
                  ) : (
                    <UiIcon name="zap" size={12} />
                  )}
                  <span>Steer（插话引导）</span>
                </button>
              )}
              <button
                type="button"
                disabled={
                  (!promptText.trim() && attachments.length === 0) ||
                  sendPending ||
                  steerPending ||
                  pendingBlocksSend
                }
                onClick={handleSubmitComposer}
                className="inline-flex items-center gap-1.5 rounded-xl border border-zinc-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-1.5 text-[11px] font-medium text-zinc-700 dark:text-zinc-200 hover:bg-zinc-50 dark:hover:bg-zinc-800 transition-colors disabled:opacity-40"
              >
                <UiIcon name="send" size={12} />
                <span>加入排队</span>
              </button>
            </div>
          </div>
        )}
      </>
    );
  }
);
