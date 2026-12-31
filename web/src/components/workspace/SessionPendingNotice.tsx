import React from "react";
import { UiIcon } from "../ui/UiIcon";
import { receiptLabel, type PendingSessionMessage } from "./sessionMessage";

export interface SessionPendingNoticeProps {
  eventsIsError: boolean;
  hasEventsData: boolean;
  eventsErrorMessage?: string;
  eventsIsFetching: boolean;
  onRetryEvents: () => void;
  showHistoryGapNotice: boolean;
  historyGapText: string;
  coldSourceUnavailable: boolean;
  commandQueryIsError: boolean;
  pendingUser: PendingSessionMessage | null;
  sendPending: boolean;
  onRetryPending: () => void;
  onDismissPending: () => void;
  canLoadOlder: boolean;
  loadingOlder: boolean;
  onLoadOlder: () => void;
}

export const SessionPendingNotice: React.FC<SessionPendingNoticeProps> = ({
  eventsIsError,
  hasEventsData,
  eventsErrorMessage,
  eventsIsFetching,
  onRetryEvents,
  showHistoryGapNotice,
  historyGapText,
  coldSourceUnavailable,
  commandQueryIsError,
  pendingUser,
  sendPending,
  onRetryPending,
  onDismissPending,
  canLoadOlder,
  loadingOlder,
  onLoadOlder,
}) => {
  return (
    <>
      {eventsIsError && (
        <div
          role="alert"
          className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-rose-200 dark:border-rose-900/70 bg-rose-50 dark:bg-rose-950/30 px-3.5 py-2.5 text-xs text-rose-800 dark:text-rose-200"
        >
          <span>
            {hasEventsData
              ? "刷新对话历史失败，当前已加载的内容仍然保留。"
              : "对话历史加载失败，暂时无法判断该会话是否已有消息。"}
            {eventsErrorMessage ? ` ${eventsErrorMessage}` : ""}
          </span>
          <button
            type="button"
            disabled={eventsIsFetching}
            onClick={onRetryEvents}
            className="shrink-0 rounded-lg border border-rose-300 dark:border-rose-800 px-2.5 py-1 font-medium hover:bg-rose-100 dark:hover:bg-rose-900/50 disabled:opacity-50"
          >
            {eventsIsFetching ? "重试中…" : "重新加载"}
          </button>
        </div>
      )}

      {showHistoryGapNotice && (
        <div
          role="status"
          className="rounded-xl border border-amber-200 bg-amber-50/50 p-3 text-xs text-amber-800 dark:bg-amber-950/30 dark:text-amber-200"
        >
          {historyGapText}
          {coldSourceUnavailable && (
            <button
              type="button"
              disabled={eventsIsFetching}
              onClick={onRetryEvents}
              className="ml-3 underline disabled:opacity-50"
            >
              {eventsIsFetching ? "读取中…" : "重新读取原生历史"}
            </button>
          )}
        </div>
      )}

      {commandQueryIsError && pendingUser?.receipt && (
        <p role="status" className="text-xs text-amber-700">
          回执状态刷新失败，保留上次确认状态；可查询原请求回执。
        </p>
      )}

      {pendingUser && (
        <div role="status" className="rounded-xl border border-zinc-300 p-3 text-xs space-y-2">
          <p>
            {pendingUser.receipt
              ? receiptLabel(pendingUser.receipt)
              : pendingUser.delivery === "sending"
                ? "正在发送到节点…"
                : "请求结果待确认 · 原消息和参数已保留"}
          </p>
          {pendingUser.delivery !== "sending" && (
            <button
              type="button"
              disabled={sendPending}
              onClick={onRetryPending}
              className="mr-4 underline"
            >
              {pendingUser.receipt ? "查询原请求回执" : "使用相同请求重试"}
            </button>
          )}
          {pendingUser.delivery !== "sending" && (
            <button
              type="button"
              onClick={onDismissPending}
              className="underline"
            >
              关闭恢复记录并开始新消息
            </button>
          )}
        </div>
      )}

      {canLoadOlder && (
        <div className="flex justify-center pb-2">
          <button
            type="button"
            disabled={loadingOlder}
            onClick={onLoadOlder}
            className="inline-flex items-center gap-1.5 rounded-full border border-zinc-200 dark:border-zinc-700 bg-zinc-50 dark:bg-zinc-800/80 px-4 py-1.5 text-xs font-medium text-zinc-600 dark:text-zinc-300 hover:bg-zinc-100 dark:hover:bg-zinc-800 transition-colors disabled:opacity-50"
          >
            {loadingOlder ? (
              <UiIcon name="loader" size={13} className="animate-spin" />
            ) : (
              <UiIcon name="chevron-up" size={13} />
            )}
            <span>{loadingOlder ? "加载中..." : "加载更早历史"}</span>
          </button>
        </div>
      )}
    </>
  );
};
