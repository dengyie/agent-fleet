import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { mergeSessionEvents } from "../src/api/sessionEvents.ts";
import type { TranscriptEvent } from "../src/api/types.ts";

const makeEvent = (id: string, cursor?: string, seq = 1): TranscriptEvent => ({
  event_id: id,
  session_id: "sess-1",
  seq,
  kind: "assistant_message",
  payload: { text: id },
  emitted_at: "2027-01-02T00:00:00Z",
  ...(cursor ? { cursor } : {}),
});

describe("mergeSessionEvents", () => {
  it("returns exact input reference when either slice is empty", () => {
    const first = [makeEvent("e1", "c1", 1)];
    const empty: TranscriptEvent[] = [];
    assert.strictEqual(mergeSessionEvents(first, empty), first);
    assert.strictEqual(mergeSessionEvents(empty, first), first);
  });

  it("replaces duplicate cursors while preserving order and cursorless entries", () => {
    const first = [makeEvent("e1", "c1", 1), makeEvent("u1", undefined, 2)];
    const second = [makeEvent("e1-upd", "c1", 1), makeEvent("e2", "c2", 3)];
    const merged = mergeSessionEvents(first, second);
    assert.equal(merged.length, 3);
    assert.equal(merged[0].event_id, "e1-upd");
    assert.equal(merged[1].event_id, "u1");
    assert.equal(merged[2].event_id, "e2");
  });
});
