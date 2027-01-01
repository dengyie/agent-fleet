import type { WorkflowJob } from "../../api/types";

function extractPayloadText(payload: unknown): string {
  if (typeof payload === "string") return payload;
  if (!payload || typeof payload !== "object") return "";
  try {
    return JSON.stringify(payload);
  } catch {
    return "";
  }
}

export function filterWorkflowJobs(
  jobs: WorkflowJob[],
  rawQuery: string
): WorkflowJob[] {
  const q = rawQuery.trim().toLowerCase();
  if (!q) return jobs;
  return jobs.filter((job) => {
    const haystack = [
      job.id,
      job.title ?? "",
      job.kind ?? "",
      job.status ?? "",
      job.error ?? "",
      job.created_by ?? "",
      extractPayloadText(job.payload),
    ]
      .join(" ")
      .toLowerCase();
    return haystack.includes(q);
  });
}
