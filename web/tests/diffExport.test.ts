import assert from "node:assert/strict";
import { describe, it } from "node:test";
import {
  buildDiffPatchFilename,
  normalizeDiffPatchContent,
} from "../src/components/workspace/diffExport.ts";

describe("buildDiffPatchFilename", () => {
  it("sanitizes unsafe characters and appends turn index when positive", () => {
    assert.equal(buildDiffPatchFilename("sess/123:abc", 2), "session-sess-123-abc-turn-2.patch");
    assert.equal(buildDiffPatchFilename("  ", 0), "session-session.patch");
    assert.equal(buildDiffPatchFilename("clean_id-1"), "session-clean_id-1.patch");
  });
});

describe("normalizeDiffPatchContent", () => {
  it("preserves blank context lines and trailing spaces while normalizing trailing newlines", () => {
    assert.equal(normalizeDiffPatchContent(undefined), "");
    assert.equal(normalizeDiffPatchContent("   \n\t  "), "");
    assert.equal(
      normalizeDiffPatchContent("diff --git a/x b/x\n+hello   \n\n"),
      "diff --git a/x b/x\n+hello   \n"
    );
    assert.equal(
      normalizeDiffPatchContent("@@ -1,2 +1,2 @@\n+a\n \r\n"),
      "@@ -1,2 +1,2 @@\n+a\n \n"
    );
  });
});
