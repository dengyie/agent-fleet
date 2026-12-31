import React from "react";
import type { MuseHistoryMessage } from "../../api/types";
import { formatRelativeTime } from "../../utils/format";
import { StreamMarkdown } from "../ui/StreamMarkdown";
import { Tag, type TagTone } from "../ui/Tag";
import { UiIcon } from "../ui/UiIcon";

export interface OptimisticMuseMessage {
  id: string;
  sessionId: string;
  text: string;
  status: "sending" | "dispatched";
  at: string;
  baselineMatchCount: number;
}

export function mergeMuseMessages(
  older: MuseHistoryMessage[],
  latest: MuseHistoryMessage[]
): MuseHistoryMessage[] {
  const bySeq = new Map<number, MuseHistoryMessage>();
  for (const m of [...older, ...latest]) {
    bySeq.set(m.seq, m);
  }
  return Array.from(bySeq.values()).sort((a, b) => a.seq - b.seq);
}

export function roleTone(role: string): TagTone {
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

export interface MuseTranscriptCardProps {
  selectedSessionId: string;
  mergedHistoryMessages: MuseHistoryMessage[];
  activeOptimisticMessages: OptimisticMuseMessage[];
  hasMoreHistory: boolean;
  loadingOlder: boolean;
  isFetching: boolean;
  isLoading: boolean;
  isError: boolean;
  errorMessage?: string;
  onLoadOlder: () => void;
  onRefresh: () => void;
}

export const MuseTranscriptCard: React.FC<MuseTranscriptCardProps> = ({
  selectedSessionId,
  mergedHistoryMessages,
  activeOptimisticMessages,
  hasMoreHistory,
  loadingOlder,
  isFetching,
  isLoading,
  isError,
  errorMessage,
  onLoadOlder,
  onRefresh,
}) => {
  return (
    <section className="rounded-2xl border border-zinc-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 p-4 shadow-sm space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2 min-w-0">
          <h3 className="text-xs font-bold text-zinc-900 dark:text-zinc-100">
            远端会话消息记录 ({mergedHistoryMessages.length + activeOptimisticMessages.length})
          </h3>
          {isFetching && (
            <UiIcon name="loader" size={12} className="animate-spin text-zinc-400" />
          )}
        </div>
        <div className="flex items-center gap-2">
          {hasMoreHistory && (
            <button
              type="button"
              disabled={loadingOlder || !selectedSessionId}
              onClick={onLoadOlder}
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
            disabled={!selectedSessionId || isFetching}
            onClick={onRefresh}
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
      ) : isLoading ? (
        <div className="flex items-center justify-center gap-2 py-8 text-xs text-zinc-400">
          <UiIcon name="loader" size={14} className="animate-spin" />
          <span>正在同步远端会话历史...</span>
        </div>
      ) : isError ? (
        <div className="rounded-xl border border-rose-200 dark:border-rose-900/50 bg-rose-50/70 dark:bg-rose-950/20 p-3 text-xs text-rose-700 dark:text-rose-300">
          加载远端历史失败：{errorMessage || "未知错误"}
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
                    <Tag size="sm" tone={roleTone(msg.role)} label={msg.role} />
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

                {msg.text &&
                  (isUser ? (
                    <div className="text-xs text-zinc-800 dark:text-zinc-200 whitespace-pre-wrap break-words leading-relaxed">
                      {msg.text}
                    </div>
                  ) : (
                    <StreamMarkdown
                      content={msg.text}
                      isStreaming={msg.status === "streaming" || msg.status === "running"}
                    />
                  ))}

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
  );
};
