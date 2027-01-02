import { useCallback, useEffect } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import { subscribeCommandUpdates } from "../../api/sse";
import {
  advanceReceipt,
  pendingMessageKey,
  readPendingMessage,
  terminalReceiptStates,
  type PendingSessionMessage,
} from "./sessionMessage";

const PENDING_PREFIX = "agf:pending-message:";

function pruneOldPendingMessages(keepKey: string, maxKeys: number) {
  try {
    const entries: Array<{ key: string; ts: number }> = [];
    for (let i = 0; i < sessionStorage.length; i += 1) {
      const key = sessionStorage.key(i);
      if (!key || !key.startsWith(PENDING_PREFIX) || key === keepKey) continue;
      let ts = 0;
      try {
        const parsed = JSON.parse(sessionStorage.getItem(key) || "{}") as { createdAt?: string };
        const parsedTs = parsed.createdAt ? Date.parse(parsed.createdAt) : 0;
        if (Number.isFinite(parsedTs)) ts = parsedTs;
      } catch {
        ts = 0;
      }
      entries.push({ key, ts });
    }
    const maxOthers = Math.max(0, maxKeys - 1);
    if (entries.length <= maxOthers) return;
    entries.sort((a, b) => a.ts - b.ts);
    const removeCount = entries.length - maxOthers;
    for (let i = 0; i < removeCount; i += 1) {
      sessionStorage.removeItem(entries[i].key);
    }
  } catch {
    // Best-effort pruning
  }
}

export interface UsePendingSessionMessageOptions {
  operatorId: string;
  sessionId: string | null;
  onStorageError: (msg: string) => void;
}

export function usePendingSessionMessage({
  operatorId,
  sessionId,
  onStorageError,
}: UsePendingSessionMessageOptions) {
  const queryClient = useQueryClient();
  const storageKey = pendingMessageKey(operatorId, sessionId ?? "");
  // The recovery slot belongs to the operator/session, not to a visual pane.
  // Reuse the shared query cache so split panes observe one synchronous source.
  const pendingKey = ["pending-session-message", storageKey] as const;

  const { data: pendingUser = null } = useQuery({
    queryKey: pendingKey,
    queryFn: () => readPendingMessage(storageKey),
    initialData: () => readPendingMessage(storageKey),
    enabled: false,
  });

  const currentPending = useCallback(
    () =>
      queryClient.getQueryData<PendingSessionMessage | null>([
        "pending-session-message",
        storageKey,
      ]) ?? null,
    [queryClient, storageKey]
  );

  const savePending = useCallback(
    (
      value: PendingSessionMessage | null,
      requireStorage = false,
      expectedToken?: string
    ) => {
      const current = queryClient.getQueryData<PendingSessionMessage | null>([
        "pending-session-message",
        storageKey,
      ]);
      // Late responses and effects must never replace a newer recovery record.
      if (expectedToken && current?.token !== expectedToken) return false;
      if (
        value &&
        current &&
        current.token !== value.token &&
        (!current.confirmed || current.delivery === "sending")
      ) {
        return false;
      }
      try {
        if (value) {
          sessionStorage.setItem(storageKey, JSON.stringify(value));
          pruneOldPendingMessages(storageKey, 20);
        } else sessionStorage.removeItem(storageKey);
      } catch {
        onStorageError(
          "浏览器无法保存请求恢复信息；请保留当前页面并开启站点存储。"
        );
        if (requireStorage) return false;
      }
      queryClient.setQueryData(["pending-session-message", storageKey], value);
      return true;
    },
    [queryClient, storageKey, onStorageError]
  );

  const receiptCommandId = pendingUser?.receipt?.command_id;
  const receiptTerminal = Boolean(
    pendingUser?.receipt &&
      terminalReceiptStates.has(
        pendingUser.receipt.receipt_state || pendingUser.receipt.status
      )
  );
  const commandQuery = useQuery({
    queryKey: ["session-message-command", sessionId, receiptCommandId],
    queryFn: () => api.getCommand(receiptCommandId!),
    enabled: Boolean(receiptCommandId && !receiptTerminal),
    refetchInterval: receiptTerminal ? false : 5000,
    retry: false,
  });

  const applyCommandStatus = useCallback(
    (commandId: string, status: string) => {
      const current = currentPending();
      if (!current?.receipt || current.receipt.command_id !== commandId) return;
      if (
        ![
          "queued",
          "dispatched",
          "running",
          "dispatch_unknown",
          ...terminalReceiptStates,
        ].includes(status)
      ) {
        return;
      }
      const receipt = advanceReceipt(current.receipt, {
        ...current.receipt,
        receipt_state: status,
      });
      if (
        receipt.receipt_state ===
        (current.receipt.receipt_state || current.receipt.status)
      ) {
        return;
      }
      savePending({ ...current, receipt }, false, current.token);
    },
    [currentPending, savePending]
  );

  useEffect(() => {
    if (commandQuery.data) {
      applyCommandStatus(commandQuery.data.id, commandQuery.data.status);
    }
  }, [commandQuery.data, applyCommandStatus]);

  useEffect(
    () =>
      subscribeCommandUpdates((event) =>
        applyCommandStatus(event.command_id, event.status)
      ),
    [applyCommandStatus]
  );

  return {
    pendingUser,
    currentPending,
    savePending,
    commandQuery,
  };
}
