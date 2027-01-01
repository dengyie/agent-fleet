import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { buildSessionCloneDraft } from "../src/components/workspace/sessionClone.ts";

describe("buildSessionCloneDraft", () => {
  it("copies session runtime config and appends copy suffix idempotently", () => {
    const draft = buildSessionCloneDraft({
      node_id: "node-1",
      engine: "codex",
      project: "agent-fleet",
      use_worktree: true,
      account_slot: 0,
      rotation_group: "",
      model: "gpt-4o",
      effort: "high",
      mode: "auto",
      title: "Origin Session (副本)",
    });

    assert.deepEqual(draft, {
      node_id: "node-1",
      engine: "codex",
      project: "agent-fleet",
      use_worktree: true,
      agy_mode: "slot",
      account_slot: undefined,
      rotation_group: "",
      model: "gpt-4o",
      effort: "high",
      mode: "auto",
      title: "Origin Session (副本)",
    });
  });

  it("selects group mode when rotation_group is set and leaves empty title empty", () => {
    const draft = buildSessionCloneDraft({
      node_id: "node-2",
      engine: "agy",
      project: "web",
      use_worktree: false,
      account_slot: 3,
      rotation_group: "team-a",
      model: "",
      effort: "",
      mode: "",
      title: "   ",
    });

    assert.equal(draft.agy_mode, "group");
    assert.equal(draft.account_slot, 3);
    assert.equal(draft.rotation_group, "team-a");
    assert.equal(draft.title, "");
  });
});
