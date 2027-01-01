import assert from "node:assert/strict";
import { describe, it } from "node:test";
import type { ArtifactRecord, WorkflowJob, WorkflowStep } from "../src/api/types.ts";
import {
  buildWorkflowCloneDraft,
  extractChangedFiles,
  extractStepLogLines,
  formatDuration,
  inferArtifactLanguage,
  mapJobStatusIndicator,
  mapStepStatus,
  stateTone,
} from "../src/components/workflows/workflowHelpers.ts";

function makeJob(overrides: Partial<WorkflowJob> = {}): WorkflowJob {
  return {
    id: "wf-1",
    title: "Release Job",
    kind: "custom_dag",
    status: "succeeded",
    execution_state: "succeeded",
    validation_state: "passed",
    acceptance_state: "accepted",
    created_at: "2026-12-31T08:00:00Z",
    updated_at: "2026-12-31T08:01:00Z",
    ...overrides,
  };
}

function makeStep(overrides: Partial<WorkflowStep> = {}): WorkflowStep {
  return {
    id: "st-1",
    job_id: "wf-1",
    step_index: 0,
    step_key: "build",
    name: "Build Step",
    status: "succeeded",
    ...overrides,
  };
}

function makeArtifact(name: string, mime_type = "application/octet-stream"): ArtifactRecord {
  return {
    id: "art-1",
    name,
    mime_type,
    size_bytes: 123,
    sha256: "abc",
    storage_path: "artifacts/art-1",
    created_at: "2026-12-31T08:00:00Z",
  };
}

describe("workflow status mappers", () => {
  it("maps stateTone, job status indicator, and step status", () => {
    assert.equal(stateTone("succeeded"), "emerald");
    assert.equal(stateTone("passed"), "emerald");
    assert.equal(stateTone("accepted"), "emerald");
    assert.equal(stateTone("completed"), "emerald");
    assert.equal(stateTone("running"), "indigo");
    assert.equal(stateTone("failed"), "rose");
    assert.equal(stateTone("rejected"), "rose");
    assert.equal(stateTone("cancelled"), "amber");
    assert.equal(stateTone("skipped"), "amber");
    assert.equal(stateTone("other"), "neutral");

    assert.equal(mapJobStatusIndicator("running"), "busy");
    assert.equal(mapJobStatusIndicator("succeeded"), "online");
    assert.equal(mapJobStatusIndicator("completed"), "online");
    assert.equal(mapJobStatusIndicator("failed"), "error");
    assert.equal(mapJobStatusIndicator("rejected"), "error");
    assert.equal(mapJobStatusIndicator("pending"), "connecting");
    assert.equal(mapJobStatusIndicator("unknown"), "offline");

    assert.equal(mapStepStatus("running"), "running");
    assert.equal(mapStepStatus("succeeded"), "done");
    assert.equal(mapStepStatus("completed"), "done");
    assert.equal(mapStepStatus("failed"), "error");
    assert.equal(mapStepStatus("cancelled"), "error");
    assert.equal(mapStepStatus("pending"), "pending");
  });
});

describe("formatDuration", () => {
  it("returns undefined for missing, invalid, or negative intervals", () => {
    assert.equal(formatDuration(undefined, undefined), undefined);
    assert.equal(formatDuration("bad", "2026-12-31T08:00:00Z"), undefined);
    assert.equal(
      formatDuration("2026-12-31T08:01:00Z", "2026-12-31T08:00:00Z"),
      undefined
    );
  });

  it("formats sub-minute and multi-minute durations", () => {
    assert.equal(
      formatDuration("2026-12-31T08:00:00Z", "2026-12-31T08:00:42Z"),
      "42s"
    );
    assert.equal(
      formatDuration("2026-12-31T08:00:00Z", "2026-12-31T08:02:05Z"),
      "2m 5s"
    );
  });
});

describe("extractStepLogLines", () => {
  it("extracts job header, step metadata, string and object outputs, and errors", () => {
    const job = makeJob({ status: "failed", error: "job crashed" });
    const steps = [
      makeStep({
        step_key: "plan",
        name: "Plan",
        status: "succeeded",
        output: "line one\n\nline two",
      }),
      makeStep({
        id: "st-2",
        step_index: 1,
        step_key: "build",
        name: "Build",
        status: "failed",
        depends_on: ["plan"],
        output: {
          logs: ["compiling", { step: 2 }],
          summary: "build summary",
          message: "build msg",
          result: "build res",
        },
        error: "compile failed",
        finished_at: "2026-12-31T08:00:30Z",
      }),
    ];

    const lines = extractStepLogLines(job, steps);
    assert.ok(lines[0].message.includes('Job "Release Job"'));
    assert.equal(lines[0].level, "error");
    assert.ok(lines.some((l) => l.message === "line one" && l.source === "plan"));
    assert.ok(lines.some((l) => l.message === "line two" && l.source === "plan"));
    assert.ok(lines.some((l) => l.message.includes("depends_on=[plan]") && l.source === "build"));
    assert.ok(lines.some((l) => l.message === "compiling"));
    assert.ok(lines.some((l) => l.message === '{"step":2}'));
    assert.ok(lines.some((l) => l.message === "build summary"));
    assert.ok(lines.some((l) => l.message === "build msg"));
    assert.ok(lines.some((l) => l.message === "build res"));
    assert.ok(lines.some((l) => l.message === "compile failed" && l.level === "error"));
    assert.ok(lines.some((l) => l.message === "Job error: job crashed" && l.source === "workflow"));
  });
});

describe("extractChangedFiles", () => {
  it("parses changed_files, diff_stat, and files and deduplicates by path", () => {
    const files = extractChangedFiles([
      makeStep({
        output: {
          changed_files: [
            { path: "a.ts", additions: 10, deletions: 2, status: "added" },
            { filename: "b.ts", status: "created" },
          ],
        },
      }),
      makeStep({
        id: "st-2",
        output: {
          diff_stat: [
            { path: "a.ts", additions: 20, deletions: 5, status: "removed" },
            { path: "c.svg", status: "generated" },
          ],
        },
      }),
      makeStep({
        id: "st-3",
        output: {
          files: [{ path: "d.go", status: "unknown_status" }],
        },
      }),
    ]);

    assert.deepEqual(files, [
      { path: "a.ts", additions: 20, deletions: 5, status: "deleted" },
      { path: "b.ts", additions: 0, deletions: 0, status: "new" },
      { path: "c.svg", additions: 0, deletions: 0, status: "generated" },
      { path: "d.go", additions: 0, deletions: 0, status: "modified" },
    ]);
  });
});

describe("inferArtifactLanguage", () => {
  it("maps known extensions and mime types with fallback", () => {
    assert.equal(inferArtifactLanguage(makeArtifact("diagram.svg")), "svg");
    assert.equal(inferArtifactLanguage(makeArtifact("index.html")), "html");
    assert.equal(inferArtifactLanguage(makeArtifact("notes.md")), "md");
    assert.equal(inferArtifactLanguage(makeArtifact("App.tsx")), "tsx");
    assert.equal(inferArtifactLanguage(makeArtifact("util.ts")), "ts");
    assert.equal(inferArtifactLanguage(makeArtifact("run.mjs")), "javascript");
    assert.equal(inferArtifactLanguage(makeArtifact("main.go")), "go");
    assert.equal(inferArtifactLanguage(makeArtifact("blob", "image/svg+xml")), "svg");
  });
});

describe("buildWorkflowCloneDraft", () => {
  it("sorts DAG steps by step_index, preserves dependencies, and avoids duplicating copy suffix", () => {
    const draft = buildWorkflowCloneDraft(
      makeJob({ id: "wf-dag", kind: "dag", title: "Release DAG (副本)" }),
      [
        makeStep({
          id: "s2",
          step_index: 1,
          step_key: "implement",
          name: "Implement",
          node_id: "n-1",
          engine: "codex",
          project: "agent-fleet",
          prompt: "Write code",
          depends_on: ["plan"],
        }),
        makeStep({
          id: "s1",
          step_index: 0,
          step_key: "plan",
          name: "Plan",
          node_id: "n-1",
          engine: "claude_code",
          project: "agent-fleet",
          prompt: "Design plan",
          depends_on: [],
        }),
      ]
    );

    assert.equal(draft.kind, "dag");
    assert.equal(draft.title, "Release DAG (副本)");
    assert.equal(draft.node_id, "n-1");
    assert.equal(draft.engine, "claude_code");
    assert.equal(draft.project, "agent-fleet");
    assert.equal(draft.prompt, "Design plan");
    assert.deepEqual(
      draft.dagSteps.map((s) => ({
        step_key: s.step_key,
        engine: s.engine,
        depends_on: s.depends_on,
      })),
      [
        { step_key: "plan", engine: "claude_code", depends_on: [] },
        { step_key: "implement", engine: "codex", depends_on: ["plan"] },
      ]
    );
  });

  it("maps task and preset jobs cleanly from first step", () => {
    const draft = buildWorkflowCloneDraft(
      makeJob({ id: "wf-task", kind: "task", title: "Quick Fix" }),
      [
        makeStep({
          step_index: 0,
          node_id: "n-2",
          engine: "agy",
          project: "web-app",
          prompt: "Step 0 prompt",
        }),
      ]
    );

    assert.equal(draft.kind, "task");
    assert.equal(draft.title, "Quick Fix (副本)");
    assert.equal(draft.node_id, "n-2");
    assert.equal(draft.engine, "agy");
    assert.equal(draft.project, "web-app");
    assert.equal(draft.prompt, "Step 0 prompt");
  });
});
