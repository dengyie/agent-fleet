import React, { useEffect, useRef, useState } from "react";
import type { NodeRecord, SessionSummary } from "../../api/types";
import { formatEngine } from "../../utils/format";
import { StatusIndicator, type StatusType } from "../ui/StatusIndicator";
import { Tag } from "../ui/Tag";
import { UiIcon } from "../ui/UiIcon";

export interface SessionHeaderBarProps {
  session: SessionSummary;
  node?: NodeRecord;
  allSessions?: SessionSummary[];
  paneLabel?: string;
  sessionStatusInfo: { indicator: StatusType; label: string };
  isNativeTerminal: boolean;
  modelOverride: string;
  effortOverride: string;
  modeOverride: string;
  runtimePanelOpen: boolean;
  hasRuntimeOverrideChanges: boolean;
  onToggleRuntimePanel: () => void;
  activeColdSource?: string;
  hasTerminalWorkspace: boolean;
  terminalBrokerDisabled: boolean;
  terminalDisabled: boolean;
  terminalOpen: boolean;
  onToggleTerminal: () => void;
  diffDrawerOpen?: boolean;
  onToggleDiffDrawer?: () => void;
  onOpenMobileList?: () => void;
  onSelectPaneSession?: (sessionId: string) => void;
  stopPending: boolean;
  onStop: () => void;
  worktreeCleanupPending?: boolean;
  onOpenWorktreeCleanup?: () => void;
  renamePending?: boolean;
  renameError?: string | null;
  onRenameSession?: (title: string) => Promise<void> | void;
  onClearRenameError?: () => void;
  canExportMarkdown?: boolean;
  onExportMarkdown?: () => void;
  onCloneSession?: () => void;
}

export const SessionHeaderBar: React.FC<SessionHeaderBarProps> = React.memo(({
  session,
  node,
  allSessions,
  paneLabel,
  sessionStatusInfo,
  isNativeTerminal,
  modelOverride,
  effortOverride,
  modeOverride,
  runtimePanelOpen,
  hasRuntimeOverrideChanges,
  onToggleRuntimePanel,
  activeColdSource,
  hasTerminalWorkspace,
  terminalBrokerDisabled,
  terminalDisabled,
  terminalOpen,
  onToggleTerminal,
  diffDrawerOpen,
  onToggleDiffDrawer,
  onOpenMobileList,
  onSelectPaneSession,
  stopPending,
  onStop,
  worktreeCleanupPending,
  onOpenWorktreeCleanup,
  renamePending = false,
  renameError = null,
  onRenameSession,
  onClearRenameError,
  canExportMarkdown = false,
  onExportMarkdown,
  onCloneSession,
}) => {
  const [editingTitle, setEditingTitle] = useState(false);
  const [draftTitle, setDraftTitle] = useState(session.title || "");
  const [localRenameError, setLocalRenameError] = useState<string | null>(null);
  const [copiedNativeId, setCopiedNativeId] = useState(false);
  const titleInputRef = useRef<HTMLInputElement | null>(null);
  const copyTimerRef = useRef<number | null>(null);

  useEffect(() => {
    return () => {
      if (copyTimerRef.current !== null) {
        window.clearTimeout(copyTimerRef.current);
      }
    };
  }, []);

  useEffect(() => {
    if (copyTimerRef.current !== null) {
      window.clearTimeout(copyTimerRef.current);
      copyTimerRef.current = null;
    }
    setCopiedNativeId(false);
  }, [session.id, session.native_id]);

  const handleCopyNativeId = async () => {
    const nativeId = session.native_id?.trim();
    if (!nativeId) return;
    let copied = false;
    try {
      if (typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(nativeId);
        copied = true;
      }
    } catch {
      copied = false;
    }
    if (!copied && typeof document !== "undefined") {
      try {
        const textarea = document.createElement("textarea");
        textarea.value = nativeId;
        textarea.setAttribute("readonly", "");
        textarea.style.position = "fixed";
        textarea.style.opacity = "0";
        textarea.style.pointerEvents = "none";
        document.body.appendChild(textarea);
        textarea.select();
        copied = document.execCommand("copy");
        document.body.removeChild(textarea);
      } catch {
        copied = false;
      }
    }
    if (!copied) return;
    setCopiedNativeId(true);
    if (copyTimerRef.current !== null) {
      window.clearTimeout(copyTimerRef.current);
    }
    copyTimerRef.current = window.setTimeout(() => {
      setCopiedNativeId(false);
      copyTimerRef.current = null;
    }, 1500);
  };

  useEffect(() => {
    setEditingTitle(false);
    setLocalRenameError(null);
    setDraftTitle(session.title || "");
  }, [session.id]);

  useEffect(() => {
    if (!editingTitle) return;
    titleInputRef.current?.focus();
    titleInputRef.current?.select();
  }, [editingTitle]);

  const startEdit = () => {
    onClearRenameError?.();
    setLocalRenameError(null);
    setDraftTitle(session.title || "");
    setEditingTitle(true);
  };

  const cancelEdit = () => {
    onClearRenameError?.();
    setLocalRenameError(null);
    setDraftTitle(session.title || "");
    setEditingTitle(false);
  };

  const submitRename = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!onRenameSession || renamePending) return;
    const trimmed = draftTitle.trim();
    if (!trimmed) {
      setLocalRenameError("会话标题不能为空");
      return;
    }
    if (trimmed === (session.title || "").trim()) {
      cancelEdit();
      return;
    }
    setLocalRenameError(null);
    onClearRenameError?.();
    try {
      await onRenameSession(trimmed);
      setEditingTitle(false);
    } catch {
      // Parent sets renameError; keep inline form open for retry.
    }
  };

  const activeRenameError = localRenameError || renameError;

  return (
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
        <div className="min-w-0">
          <div className="flex items-center gap-2 flex-wrap">
            {paneLabel && (
              <span className="rounded bg-zinc-100 dark:bg-zinc-800 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-zinc-500">
                {paneLabel}
              </span>
            )}
            {editingTitle && onRenameSession ? (
              <form
                onSubmit={(e) => void submitRename(e)}
                onClick={(e) => e.stopPropagation()}
                className="inline-flex items-center gap-1"
              >
                <input
                  ref={titleInputRef}
                  type="text"
                  aria-label="会话标题"
                  maxLength={200}
                  value={draftTitle}
                  disabled={renamePending}
                  onChange={(e) => {
                    setDraftTitle(e.target.value);
                    if (localRenameError) setLocalRenameError(null);
                    if (renameError) onClearRenameError?.();
                  }}
                  onKeyDown={(e) => {
                    if (e.key === "Escape") {
                      e.preventDefault();
                      cancelEdit();
                    }
                  }}
                  className="w-52 sm:w-64 rounded-md border border-indigo-400 bg-white dark:bg-zinc-950 px-2 py-0.5 text-sm font-bold text-zinc-900 dark:text-zinc-100 focus:outline-none focus:ring-2 focus:ring-indigo-500/30 disabled:opacity-60"
                />
                <button
                  type="submit"
                  disabled={renamePending}
                  aria-label="保存会话标题"
                  title="保存 (Enter)"
                  className="inline-flex items-center justify-center rounded border border-indigo-300 dark:border-indigo-700 bg-indigo-50 dark:bg-indigo-950/50 p-1 text-indigo-700 dark:text-indigo-300 hover:bg-indigo-100 dark:hover:bg-indigo-900/60 disabled:opacity-50"
                >
                  <UiIcon
                    name={renamePending ? "loader" : "check"}
                    size={12}
                    className={renamePending ? "animate-spin" : undefined}
                  />
                </button>
                <button
                  type="button"
                  disabled={renamePending}
                  onClick={cancelEdit}
                  aria-label="取消重命名"
                  title="取消 (Esc)"
                  className="inline-flex items-center justify-center rounded border border-zinc-200 dark:border-zinc-700 p-1 text-zinc-500 hover:text-zinc-800 dark:hover:text-zinc-200 disabled:opacity-50"
                >
                  <UiIcon name="x" size={12} />
                </button>
              </form>
            ) : (
              <>
                <h1 className="text-sm font-bold text-zinc-900 dark:text-zinc-100 truncate max-w-md">
                  {session.title || formatEngine(session.engine)}
                </h1>
                {onRenameSession && (
                  <button
                    type="button"
                    onClick={(e) => {
                      e.stopPropagation();
                      startEdit();
                    }}
                    aria-label="重命名会话"
                    title="重命名会话"
                    className="inline-flex items-center justify-center rounded p-0.5 text-zinc-400 hover:text-indigo-600 dark:hover:text-indigo-300 hover:bg-zinc-100 dark:hover:bg-zinc-800 transition-colors"
                  >
                    <UiIcon name="edit" size={12} />
                  </button>
                )}
              </>
            )}
            <StatusIndicator
              status={sessionStatusInfo.indicator}
              label={sessionStatusInfo.label}
            />
            {isNativeTerminal && (
              <Tag label="本地终端 · 可接管" tone="amber" size="sm" icon="terminal" />
            )}
            {session.native_id && (
              <button
                type="button"
                onClick={(e) => {
                  e.stopPropagation();
                  void handleCopyNativeId();
                }}
                aria-label={copiedNativeId ? "已复制原生会话 ID" : "复制原生会话 ID"}
                title={
                  copiedNativeId
                    ? `已复制: ${session.native_id}`
                    : `复制原生会话 ID (${session.native_id})`
                }
                className={`inline-flex items-center gap-1 rounded-full border px-1.5 py-0.5 text-[10px] font-mono transition-colors ${
                  copiedNativeId
                    ? "border-emerald-300 dark:border-emerald-700 bg-emerald-50 dark:bg-emerald-950/40 text-emerald-700 dark:text-emerald-300"
                    : "border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-800/70 text-zinc-500 dark:text-zinc-400 hover:border-indigo-400 hover:text-indigo-600 dark:hover:text-indigo-300"
                }`}
              >
                <UiIcon name={copiedNativeId ? "check" : "copy"} size={10} />
                <span>{copiedNativeId ? "已复制" : "ID"}</span>
              </button>
            )}
          </div>
          {editingTitle && activeRenameError && (
            <p
              role="alert"
              className="mt-0.5 text-[11px] text-rose-600 dark:text-rose-400"
            >
              {activeRenameError}
            </p>
          )}
          <div className="mt-0.5 flex flex-wrap items-center gap-2 text-[11px] text-zinc-500 dark:text-zinc-400">
            <span className="rounded bg-zinc-100 dark:bg-zinc-800 px-1.5 py-0.5 font-mono text-zinc-700 dark:text-zinc-300">
              {formatEngine(session.engine)}
            </span>
            {session.engine === "agy" && session.account_slot ? (
              <span className="rounded bg-indigo-50 dark:bg-indigo-950/50 px-1.5 py-0.5 font-mono text-[10px] text-indigo-600 dark:text-indigo-300">
                Slot #{session.account_slot}
              </span>
            ) : null}
            {session.rotation_group && (
              <span className="rounded bg-indigo-50 dark:bg-indigo-950/50 px-1.5 py-0.5 font-mono text-[10px] text-indigo-600 dark:text-indigo-300">
                Group: {session.rotation_group}
              </span>
            )}
            {(modelOverride || session.model) && (
              <Tag
                size="sm"
                tone="sky"
                label={`Model: ${modelOverride || session.model}`}
              />
            )}
            {(effortOverride || session.effort) && (
              <Tag
                size="sm"
                tone="amber"
                label={`Effort: ${effortOverride || session.effort}`}
              />
            )}
            {(modeOverride || session.mode) && (
              <Tag
                size="sm"
                tone="emerald"
                label={`Mode: ${modeOverride || session.mode}`}
              />
            )}
            <button
              type="button"
              onClick={onToggleRuntimePanel}
              aria-expanded={runtimePanelOpen}
              title={
                hasRuntimeOverrideChanges
                  ? "已修改未保存的运行参数（点击展开配置）"
                  : "调整下一条消息的 Model / Effort / Mode"
              }
              className={`inline-flex items-center gap-1 rounded border px-1.5 py-0.5 text-[10px] font-medium transition-colors ${
                runtimePanelOpen || hasRuntimeOverrideChanges
                  ? "border-indigo-400 bg-indigo-50/70 dark:bg-indigo-950/40 text-indigo-700 dark:text-indigo-300"
                  : "border-zinc-200 dark:border-zinc-700 text-zinc-500 dark:text-zinc-400 hover:border-indigo-400 hover:text-indigo-600 dark:hover:text-indigo-300"
              }`}
            >
              <UiIcon name="sliders" size={10} />
              <span>运行参数</span>
              {hasRuntimeOverrideChanges && (
                <span
                  data-testid="runtime-override-dot"
                  aria-label="存在未保存的运行参数覆盖"
                  className="h-1.5 w-1.5 rounded-full bg-indigo-500"
                />
              )}
            </button>
            {node && (
              <span className="inline-flex items-center gap-1">
                <UiIcon name="cpu" size={11} />
                {node.name}
              </span>
            )}
            {session.project && (
              <span className="font-mono truncate max-w-[220px]" title={session.project}>
                {session.project}
              </span>
            )}
            <span className="inline-flex items-center gap-1">
              <UiIcon name="git-branch" size={11} />
              {session.use_worktree ? "git worktree" : "原目录"}
            </span>
            {session.use_worktree && session.status !== "running" && onOpenWorktreeCleanup && (
              <button
                type="button"
                disabled={worktreeCleanupPending}
                onClick={(e) => {
                  e.stopPropagation();
                  onOpenWorktreeCleanup();
                }}
                aria-label="清理托管 Worktree"
                title="清理该会话关联的托管 Git Worktree 目录与分支（后续继续对话会自动重建）"
                className="inline-flex items-center gap-1 rounded border border-zinc-200 dark:border-zinc-700 px-1.5 py-0.5 text-[10px] font-medium text-zinc-500 dark:text-zinc-400 hover:border-amber-400 hover:text-amber-700 dark:hover:text-amber-300 transition-colors disabled:opacity-50"
              >
                <UiIcon
                  name={worktreeCleanupPending ? "loader" : "trash"}
                  size={10}
                  className={worktreeCleanupPending ? "animate-spin" : undefined}
                />
                <span>清理 Worktree</span>
              </button>
            )}
            {activeColdSource && (
              <span className="rounded bg-amber-50 dark:bg-amber-950/40 px-1.5 py-0.5 text-amber-700 dark:text-amber-300">
                冷源: {activeColdSource}
              </span>
            )}
          </div>
        </div>
      </div>

      <div className="flex items-center gap-1.5 shrink-0">
        {allSessions && allSessions.length > 1 && onSelectPaneSession && (
          <select
            value={session.id}
            onChange={(e) => onSelectPaneSession(e.target.value)}
            aria-label="切换窗格会话"
            className="hidden sm:block max-w-[160px] rounded-lg border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-950 px-2 py-1 text-[11px] text-zinc-700 dark:text-zinc-200 focus:border-indigo-500 focus:outline-none"
          >
            {allSessions.map((s) => (
              <option key={s.id} value={s.id}>
                {s.title || formatEngine(s.engine)}
              </option>
            ))}
          </select>
        )}

        {onExportMarkdown && (
          <button
            type="button"
            disabled={!canExportMarkdown}
            onClick={(e) => {
              e.stopPropagation();
              if (!canExportMarkdown) return;
              onExportMarkdown();
            }}
            aria-label="导出会话 Markdown"
            title="导出当前会话记录为 Markdown"
            className="inline-flex items-center gap-1.5 rounded-xl border border-zinc-200 dark:border-zinc-700 px-2.5 py-1.5 text-xs font-medium text-zinc-600 dark:text-zinc-300 hover:bg-zinc-100 dark:hover:bg-zinc-800 transition-colors disabled:opacity-45 disabled:cursor-not-allowed"
          >
            <UiIcon name="download" size={13} />
            <span className="hidden md:inline">导出 MD</span>
          </button>
        )}

        {onCloneSession && (
          <button
            type="button"
            onClick={(e) => {
              e.stopPropagation();
              onCloneSession();
            }}
            aria-label="基于当前配置新建会话"
            title="复制当前会话配置并新建会话"
            className="inline-flex items-center gap-1.5 rounded-xl border border-zinc-200 dark:border-zinc-700 px-2.5 py-1.5 text-xs font-medium text-zinc-600 dark:text-zinc-300 hover:bg-zinc-100 dark:hover:bg-zinc-800 transition-colors"
          >
            <UiIcon name="copy" size={13} />
            <span className="hidden md:inline">克隆配置</span>
          </button>
        )}

        <button
          type="button"
          disabled={terminalDisabled}
          onClick={(e) => {
            e.stopPropagation();
            if (terminalDisabled) return;
            onToggleTerminal();
          }}
          title={
            !hasTerminalWorkspace
              ? "未绑定节点工作区目录，无法打开终端"
              : terminalBrokerDisabled
                ? "目标节点未启用交互终端 Broker"
                : terminalOpen
                  ? "收起交互终端"
                  : "打开交互终端"
          }
          aria-pressed={terminalOpen}
          className={`inline-flex items-center gap-1.5 rounded-xl border px-2.5 py-1.5 text-xs font-medium transition-colors disabled:opacity-45 disabled:cursor-not-allowed ${
            terminalOpen
              ? "border-indigo-500 bg-indigo-50 dark:bg-indigo-950/50 text-indigo-700 dark:text-indigo-300"
              : "border-zinc-200 dark:border-zinc-700 text-zinc-600 dark:text-zinc-300 hover:bg-zinc-100 dark:hover:bg-zinc-800"
          }`}
        >
          <UiIcon name="terminal" size={13} />
          <span>终端</span>
        </button>

        {onToggleDiffDrawer && (
          <button
            type="button"
            onClick={(e) => {
              e.stopPropagation();
              onToggleDiffDrawer();
            }}
            className={`inline-flex items-center gap-1.5 rounded-xl border px-2.5 py-1.5 text-xs font-medium transition-colors ${
              diffDrawerOpen
                ? "border-indigo-500 bg-indigo-50 dark:bg-indigo-950/50 text-indigo-700 dark:text-indigo-300"
                : "border-zinc-200 dark:border-zinc-700 text-zinc-600 dark:text-zinc-300 hover:bg-zinc-100 dark:hover:bg-zinc-800"
            }`}
          >
            <UiIcon name="git-branch" size={13} />
            <span>Diff & 评审</span>
          </button>
        )}

        {session.status === "running" && session.capabilities?.stop && (
          <button
            type="button"
            disabled={stopPending}
            onClick={onStop}
            className="inline-flex items-center gap-1.5 rounded-xl border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/40 px-3 py-1.5 text-xs font-medium text-rose-700 dark:text-rose-300 hover:bg-rose-100 dark:hover:bg-rose-950/70 transition-colors disabled:opacity-50"
          >
            <UiIcon name="square" size={12} />
            <span>停止任务</span>
          </button>
        )}
      </div>
    </div>
  );
});
SessionHeaderBar.displayName = "SessionHeaderBar";
