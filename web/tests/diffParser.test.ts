import assert from "node:assert/strict";
import test from "node:test";
import { parseUnifiedDiff } from "../src/utils/diffParser.ts";

test("parseUnifiedDiff parses @@ hunk headers and assigns real line numbers", () => {
  const patch = [
    "diff --git a/src/app.ts b/src/app.ts",
    "--- a/src/app.ts",
    "+++ b/src/app.ts",
    "@@ -10,2 +10,2 @@",
    " const keep = 10;",
    "-const oldVal = 11;",
    "+const newVal = 11;",
    "@@ -40,1 +40,2 @@",
    " export const tail = true;",
    "+export const extra = 41;",
    "",
  ].join("\n");

  const files = parseUnifiedDiff(patch);
  assert.equal(files.length, 1);
  assert.equal(files[0].filename, "src/app.ts");
  assert.equal(files[0].language, "typescript");

  const lines = files[0].lines;
  assert.equal(lines.length, 7);
  assert.equal(lines[0].isHunkHeader, true);
  assert.equal(lines[0].content, "@@ -10,2 +10,2 @@");

  assert.deepEqual(
    { type: lines[1].type, oldNo: lines[1].oldNo, newNo: lines[1].newNo },
    { type: "context", oldNo: 10, newNo: 10 }
  );
  assert.deepEqual(
    { type: lines[2].type, oldNo: lines[2].oldNo, newNo: lines[2].newNo },
    { type: "remove", oldNo: 11, newNo: undefined }
  );
  assert.deepEqual(
    { type: lines[3].type, oldNo: lines[3].oldNo, newNo: lines[3].newNo },
    { type: "add", oldNo: undefined, newNo: 11 }
  );
  assert.equal(lines[4].isHunkHeader, true);
  assert.deepEqual(
    { type: lines[5].type, oldNo: lines[5].oldNo, newNo: lines[5].newNo },
    { type: "context", oldNo: 40, newNo: 40 }
  );
  assert.deepEqual(
    { type: lines[6].type, oldNo: lines[6].oldNo, newNo: lines[6].newNo },
    { type: "add", oldNo: undefined, newNo: 41 }
  );
});

test("parseUnifiedDiff handles paths with spaces and drops trailing blank line", () => {
  const patch =
    'diff --git a/my dir/file name.go b/my dir/file name.go\n--- a/my dir/file name.go\n+++ b/my dir/file name.go\n@@ -1,1 +1,1 @@\n-old\n+new\n';
  const files = parseUnifiedDiff(patch);
  assert.equal(files.length, 1);
  assert.equal(files[0].filename, "my dir/file name.go");
  assert.equal(files[0].language, "go");
  assert.equal(files[0].lines.length, 3);
});
