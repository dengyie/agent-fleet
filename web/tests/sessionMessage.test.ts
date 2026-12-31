import assert from "node:assert/strict";
import { describe, it } from "node:test";
import type { SendMessageResponse } from "../src/api/types.ts";
import {
  advanceReceipt,
  pendingMessageKey,
  receiptLabel,
  terminalReceiptStates,
} from "../src/components/workspace/sessionMessage.ts";

function makeReceipt(
  status: string,
  receiptState?: string
): SendMessageResponse {
  return {
    operation_id: "op-1",
    command_id: "cmd-1",
    status,
    receipt_state: receiptState,
  };
}

describe("pendingMessageKey", () => {
  it("encodes reserved characters in operator and session IDs", () => {
    const key = pendingMessageKey("admin:ops / 1", "sess/a b:2");
    assert.equal(key, "agf:pending-message:admin%3Aops%20%2F%201:sess%2Fa%20b%3A2");
  });
});

describe("terminalReceiptStates", () => {
  it("contains only final command states", () => {
    for (const s of ["succeeded", "failed", "cancelled", "rejected", "timed_out"]) {
      assert.equal(terminalReceiptStates.has(s), true, `expected ${s} to be terminal`);
    }
    for (const s of ["queued", "dispatched", "dispatch_unknown", "running"]) {
      assert.equal(terminalReceiptStates.has(s), false, `expected ${s} to be non-terminal`);
    }
  });
});

describe("advanceReceipt", () => {
  it("returns next when previous is undefined", () => {
    const next = makeReceipt("queued");
    assert.deepEqual(advanceReceipt(undefined, next), next);
  });

  it("advances monotonically across non-terminal and terminal states", () => {
    let cur = advanceReceipt(undefined, makeReceipt("queued"));
    assert.equal(cur.receipt_state || cur.status, "queued");

    cur = advanceReceipt(cur, makeReceipt("dispatched"));
    assert.equal(cur.receipt_state || cur.status, "dispatched");

    cur = advanceReceipt(cur, makeReceipt("dispatch_unknown"));
    assert.equal(cur.receipt_state || cur.status, "dispatch_unknown");

    cur = advanceReceipt(cur, makeReceipt("running"));
    assert.equal(cur.receipt_state || cur.status, "running");

    cur = advanceReceipt(cur, makeReceipt("succeeded"));
    assert.equal(cur.receipt_state || cur.status, "succeeded");
  });

  it("prevents regression from higher non-terminal state to lower snapshot", () => {
    const running = makeReceipt("running", "running");
    const staleQueued = makeReceipt("queued", "queued");
    const staleDispatched = makeReceipt("dispatched", "dispatched");

    assert.equal(advanceReceipt(running, staleQueued).receipt_state, "running");
    assert.equal(advanceReceipt(running, staleDispatched).receipt_state, "running");
  });

  it("locks terminal states against late non-terminal or competing terminal states", () => {
    const succeeded = makeReceipt("succeeded", "succeeded");
    assert.equal(advanceReceipt(succeeded, makeReceipt("running")).receipt_state, "succeeded");
    assert.equal(advanceReceipt(succeeded, makeReceipt("failed")).receipt_state, "succeeded");

    const timedOut = makeReceipt("timed_out");
    assert.equal(advanceReceipt(timedOut, makeReceipt("running")).receipt_state, "timed_out");
  });
});

describe("receiptLabel", () => {
  it("returns localized labels for known states and fallback for unknown", () => {
    assert.equal(receiptLabel(makeReceipt("queued")), "已排队");
    assert.equal(receiptLabel(makeReceipt("dispatched")), "已派发 · 等待节点确认");
    assert.equal(receiptLabel(makeReceipt("running")), "节点执行中");
    assert.equal(receiptLabel(makeReceipt("dispatch_unknown")), "派发结果待确认");
    assert.equal(receiptLabel(makeReceipt("succeeded")), "执行完成");
    assert.equal(receiptLabel(makeReceipt("failed")), "执行失败");
    assert.equal(receiptLabel(makeReceipt("cancelled")), "已取消");
    assert.equal(receiptLabel(makeReceipt("rejected")), "已拒绝");
    assert.equal(receiptLabel(makeReceipt("timed_out")), "执行超时");
    assert.equal(receiptLabel(makeReceipt("queued", "succeeded")), "执行完成");
    assert.equal(receiptLabel(makeReceipt("custom_x")), "状态：custom_x");
  });
});
