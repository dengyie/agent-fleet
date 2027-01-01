import assert from "node:assert/strict";
import { describe, it } from "node:test";

import {
  buildTranscriptExportFilename,
  formatSessionTranscriptMarkdown,
} from "../src/components/workspace/transcriptExport.ts";

describe("buildTranscriptExportFilename", () => {
  it("preserves Chinese characters and sanitizes unsafe filename characters", () => {
    const name = buildTranscriptExportFilename({
      id: "sess-1234567890",
      title: '  Wave 9: 深度迭代 / 导出? "测试"  ',
      engine: "codex",
    });
    assert.equal(name, "Wave-9-深度迭代-导出-测试.md");
  });

  it("falls back to session ID when title is empty or only unsafe characters", () => {
    const name = buildTranscriptExportFilename({
      id: "sess-abcdef1234567890",
      title: '  <>:"/\\|?*  ',
      engine: "codex",
    });
    assert.equal(name, "session-sess-abcdef1.md");
  });
});

describe("formatSessionTranscriptMarkdown", () => {
  it("renders empty placeholder when no blocks exist", () => {
    const md = formatSessionTranscriptMarkdown(
      {
        id: "sess-empty",
        title: "Empty Session",
        engine: "claude_code",
        status: "idle",
        updated_at: "2027-01-01T00:00:00Z",
      },
      [],
      { exportedAt: "2027-01-01T00:00:00Z" }
    );
    assert.match(md, /^# Empty Session/m);
    assert.match(md, /- Session ID: `sess-empty`/);
    assert.match(md, /- Exported At: `2027-01-01T00:00:00Z`/);
    assert.match(md, /_No transcript messages\._/);
  });

  it("formats every display block variant into structured Markdown", () => {
    const md = formatSessionTranscriptMarkdown(
      {
        id: "sess-rich",
        title: "Rich Session",
        engine: "codex",
        project: "agent-fleet",
        model: "gpt-4o",
        effort: "high",
        mode: "auto",
        status: "idle",
        native_id: "nat-42",
        updated_at: "2027-01-01T00:02:00Z",
      },
      [
        { kind: "user", key: "u1", text: "Run tests", emittedAt: "2027-01-01T00:01:00Z" },
        { kind: "steer", key: "s1", text: "Check lint", mode: "live_stdin", emittedAt: "2027-01-01T00:01:10Z" },
        { kind: "thinking", key: "t1", text: "Plan step by step", durationSeconds: 3 },
        {
          kind: "plan",
          key: "p1",
          title: "Checklist",
          items: [
            { id: "1", label: "Build", status: "completed" },
            { id: "2", label: "Test", status: "running" },
          ],
        },
        {
          kind: "tool",
          key: "tool1",
          name: "run_shell",
          status: "success",
          args: { cmd: "go test ./..." },
          output: "ok",
        },
        {
          kind: "approval",
          key: "a1",
          requestId: "req-1",
          toolName: "delete_file",
          risk: "high",
          status: "approved",
          description: "Remove temp file",
        },
        {
          kind: "subagent",
          key: "sub1",
          name: "auditor",
          role: "Reviewer",
          status: "done",
          summary: "No issues found",
        },
        {
          kind: "diff",
          key: "d1",
          filename: "main.go",
          lines: [
            { type: "context", content: "package main" },
            { type: "remove", content: "var a = 1" },
            { type: "add", content: "var a = 2" },
          ],
        },
        { kind: "usage", key: "us1", tokensIn: 100, tokensOut: 50, costUsd: 0.0123 },
        { kind: "status", key: "st1", text: "Completed", isError: false },
        { kind: "assistant", key: "as1", text: "All tests passed.", isDeltaStream: false, emittedAt: "2027-01-01T00:02:00Z" },
      ],
      { nodeName: "alpha-node", exportedAt: "2027-01-01T00:05:00Z" }
    );

    assert.match(md, /- Node: alpha-node/);
    assert.match(md, /- Project: `agent-fleet`/);
    assert.match(md, /- Native ID: `nat-42`/);
    assert.match(md, /## User \(2027-01-01T00:01:00Z\)\n\nRun tests/);
    assert.match(md, /## User \(Steer · live_stdin\)\n\nCheck lint/);
    assert.match(md, /<summary>Reasoning \(3s\)<\/summary>/);
    assert.match(md, /- \[x\] Build/);
    assert.match(md, /- \[ \] Test \(running\)/);
    assert.match(md, /### Tool: run_shell \(success\)/);
    assert.match(md, /"cmd": "go test \.\/\.\.\."/);
    assert.match(md, /> \*\*Approval\*\* `delete_file` \(risk: high, status: approved\) — Remove temp file/);
    assert.match(md, /> \*\*Subagent\*\* `auditor` \(Reviewer\) \[done\]: No issues found/);
    assert.match(md, /### Diff: main\.go\n\n```diff\n package main\n-var a = 1\n\+var a = 2\n```/);
    assert.match(md, /_Usage: in=100, out=50, cost=\$0\.0123_/);
    assert.match(md, /> \*\*Status:\*\* Completed/);
    assert.match(md, /## Assistant\n\nAll tests passed\./);
  });
});
