import assert from "node:assert/strict";
import test from "node:test";
import {
  buildDisplayBlocks,
  extractPlanPayload,
  mapSessionStatus,
} from "../src/components/workspace/sessionBlocks.ts";

test("buildDisplayBlocks coalesces assistant_delta and reasoning_delta streams", () => {
  const blocks = buildDisplayBlocks([
    {
      event_id: "e1",
      session_id: "s1",
      seq: 1,
      kind: "reasoning_delta",
      payload: { text: "Think " },
      emitted_at: "2026-12-31T00:00:00Z",
    },
    {
      event_id: "e2",
      session_id: "s1",
      seq: 2,
      kind: "reasoning_delta",
      payload: { text: "step 2", duration_seconds: 1.5 },
      emitted_at: "2026-12-31T00:00:01Z",
    },
    {
      event_id: "e3",
      session_id: "s1",
      seq: 3,
      kind: "assistant_delta",
      payload: { text: "Hel" },
      emitted_at: "2026-12-31T00:00:02Z",
    },
    {
      event_id: "e4",
      session_id: "s1",
      seq: 4,
      kind: "assistant_delta",
      payload: { text: "lo!" },
      emitted_at: "2026-12-31T00:00:03Z",
    },
    {
      event_id: "e5",
      session_id: "s1",
      seq: 5,
      kind: "assistant_message",
      payload: { text: "Hello!" },
      emitted_at: "2026-12-31T00:00:04Z",
    },
  ]);

  assert.equal(blocks.length, 2);
  assert.equal(blocks[0].kind, "thinking");
  if (blocks[0].kind === "thinking") {
    assert.equal(blocks[0].text, "Think step 2");
    assert.equal(blocks[0].durationSeconds, 1.5);
  }
  assert.equal(blocks[1].kind, "assistant");
  if (blocks[1].kind === "assistant") {
    assert.equal(blocks[1].text, "Hello!");
    assert.equal(blocks[1].isDeltaStream, false);
  }
});

test("extractPlanPayload supports entries and buildDisplayBlocks merges tool_result", () => {
  const plan = extractPlanPayload({
    title: "Plan",
    entries: [{ id: "p1", content: "Run tests", status: "completed" }],
  });
  assert.equal(plan.title, "Plan");
  assert.deepEqual(plan.items, [
    { id: "p1", label: "Run tests", status: "completed" },
  ]);

  const blocks = buildDisplayBlocks([
    {
      event_id: "t1",
      session_id: "s1",
      seq: 1,
      kind: "tool_call",
      payload: { call_id: "c1", name: "shell", args: { cmd: "ls" } },
      emitted_at: "2026-12-31T00:00:00Z",
    },
    {
      event_id: "t2",
      session_id: "s1",
      seq: 2,
      kind: "tool_result",
      payload: { call_id: "c1", output: "ok", status: "success" },
      emitted_at: "2026-12-31T00:00:01Z",
    },
  ]);
  assert.equal(blocks.length, 1);
  assert.equal(blocks[0].kind, "tool");
  if (blocks[0].kind === "tool") {
    assert.equal(blocks[0].status, "success");
    assert.equal(blocks[0].output, "ok");
  }
  assert.deepEqual(mapSessionStatus("running"), {
    indicator: "busy",
    label: "运行中",
  });
});
