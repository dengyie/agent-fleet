import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { mergeSessionEvents } from "../src/api/sessionEvents.ts";
import type { TranscriptEvent } from "../src/api/types.ts";

function makeEvent(
  seq: number,
  cursor: string | undefined,
  text: string
): TranscriptEvent {
  return {
    event_id: `ev-${seq}-${text}`,
    session_id: "sess-1",
    seq,
    kind: "assistant_message",
    payload: { text },
    emitted_at: "2026-12-31T08:00:00Z",
    cursor,
  };
}

describe("mergeSessionEvents", () => {
  it("handles empty arrays cleanly", () => {
    assert.deepEqual(mergeSessionEvents([], []), []);
    const one = [makeEvent(1, "c1", "hello")];
    assert.deepEqual(mergeSessionEvents(one, []), one);
    assert.deepEqual(mergeSessionEvents([], one), one);
  });

  it("preserves server order across pages", () => {
    const first = [makeEvent(1, "c1", "a"), makeEvent(2, "c2", "b")];
    const second = [makeEvent(3, "c3", "c"), makeEvent(4, "c4", "d")];
    const merged = mergeSessionEvents(first, second);
    assert.deepEqual(
      merged.map((e) => e.cursor),
      ["c1", "c2", "c3", "c4"]
    );
  });

  it("updates matching cursor in place without appending duplicates", () => {
    const first = [makeEvent(1, "c1", "old-a"), makeEvent(2, "c2", "b")];
    const second = [makeEvent(1, "c1", "new-a"), makeEvent(3, "c3", "c")];
    const merged = mergeSessionEvents(first, second);
    assert.equal(merged.length, 3);
    assert.deepEqual(
      merged.map((e) => [e.cursor, (e.payload as { text: string }).text]),
      [
        ["c1", "new-a"],
        ["c2", "b"],
        ["c3", "c"],
      ]
    );
  });

  it("preserves cursorless events without collapsing them", () => {
    const first = [makeEvent(1, undefined, "no-cursor-1")];
    const second = [makeEvent(1, undefined, "no-cursor-2")];
    const merged = mergeSessionEvents(first, second);
    assert.equal(merged.length, 2);
    assert.deepEqual(
      merged.map((e) => (e.payload as { text: string }).text),
      ["no-cursor-1", "no-cursor-2"]
    );
  });
});
