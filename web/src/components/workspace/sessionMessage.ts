import type { Attachment } from "../ui/ChatPromptInput";
import type { SendMessageResponse, SessionRuntimeOptions } from "../../api/types";

export interface PendingSessionMessage {
  text: string;
  token: string;
  options: SessionRuntimeOptions;
  createdAt: string;
  attachments: Attachment[];
  delivery: "sending" | "queued" | "failed";
  receipt?: SendMessageResponse;
  confirmed?: boolean;
}

export function pendingMessageKey(operatorId: string, sessionId: string) {
  return `agf:pending-message:${encodeURIComponent(operatorId)}:${encodeURIComponent(sessionId)}`;
}

export function readPendingMessage(key: string): PendingSessionMessage | null {
  try {
    const raw = sessionStorage.getItem(key);
    if (!raw) return null;
    const value = JSON.parse(raw) as PendingSessionMessage;
    if (typeof value.text !== "string" || typeof value.token !== "string" || !value.options || !Array.isArray(value.attachments)) return null;
    // A page reload cannot establish whether an in-flight POST was accepted.
    return { ...value, delivery: value.delivery === "sending" ? "failed" : value.delivery };
  } catch { return null; }
}

export const terminalReceiptStates = new Set(["succeeded", "failed", "cancelled", "rejected", "timed_out"]);
export function receiptLabel(receipt: SendMessageResponse): string {
  const state = receipt.receipt_state || receipt.status;
  return ({ queued: "已排队", dispatched: "已派发 · 等待节点确认", running: "节点执行中", dispatch_unknown: "派发结果待确认", succeeded: "执行完成", failed: "执行失败", cancelled: "已取消", rejected: "已拒绝", timed_out: "执行超时" } as Record<string, string>)[state] || `状态：${state}`;
}
