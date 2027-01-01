import assert from "node:assert/strict";
import { describe, it } from "node:test";
import type { WorkflowJob } from "../src/api/types.ts";
import { filterWorkflowJobs } from "../src/components/workflows/workflowFilter.ts";

const sampleJobs: WorkflowJob[] = [
  {
    id: "job-101",
    title: "Refactor Auth Flow",
    kind: "dag",
    status: "running",
    execution_state: "running",
    validation_state: "pending",
    acceptance_state: "pending",
    payload: { prompt: "Add JWT unit tests" },
    created_at: "2027-01-02T00:00:00Z",
    updated_at: "2027-01-02T00:00:00Z",
  },
  {
    id: "job-202",
    title: "Docs Polish",
    kind: "preset",
    status: "succeeded",
    execution_state: "succeeded",
    validation_state: "passed",
    acceptance_state: "accepted",
    payload: { template: "review", prompt: "Update README" },
    created_by: "alice",
    created_at: "2027-01-01T00:00:00Z",
    updated_at: "2027-01-01T00:00:00Z",
  },
];

describe("filterWorkflowJobs", () => {
  it("returns all jobs for empty query and matches title, id, kind, created_by, and payload", () => {
    assert.equal(filterWorkflowJobs(sampleJobs, "   ").length, 2);
    assert.deepEqual(filterWorkflowJobs(sampleJobs, "job-202").map((j) => j.id), ["job-202"]);
    assert.deepEqual(filterWorkflowJobs(sampleJobs, "dag").map((j) => j.id), ["job-101"]);
    assert.deepEqual(filterWorkflowJobs(sampleJobs, "jwt").map((j) => j.id), ["job-101"]);
    assert.deepEqual(filterWorkflowJobs(sampleJobs, "alice").map((j) => j.id), ["job-202"]);
    assert.deepEqual(filterWorkflowJobs(sampleJobs, "README").map((j) => j.id), ["job-202"]);
    assert.equal(filterWorkflowJobs(sampleJobs, "nonexistent").length, 0);
  });
});
