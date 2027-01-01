import { apiFetch } from "./http";
import type {
  ArtifactPreviewResponse,
  ArtifactRecord,
  AssistantChatResult,
  AssistantMessage,
  CreateWorkflowRequest,
  MemoryRecord,
  ModelProfile,
  MuseAccount,
  MuseApproval,
  MuseHistoryPage,
  MuseSession,
  ScheduleRecord,
  SessionSummary,
  WorkflowJob,
  WorkflowStep,
  WorkflowStepLog,
} from "./types";

export const workflowsApi = {
  // --- Hub Assistant ---
  listAssistantSessions: (limit?: number) => {
    const qs = new URLSearchParams();
    if (limit !== undefined) qs.set("limit", String(limit));
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return apiFetch<{ sessions: SessionSummary[] }>(`/api/v1/assistant/sessions${suffix}`);
  },

  createAssistantSession: (body?: { title?: string }) =>
    apiFetch<{ session: SessionSummary }>("/api/v1/assistant/sessions", {
      method: "POST",
      body: JSON.stringify(body ?? {}),
    }),

  listAssistantMessages: (id: string, limit?: number) => {
    const qs = new URLSearchParams();
    if (limit !== undefined) qs.set("limit", String(limit));
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return apiFetch<{ messages: AssistantMessage[] }>(
      `/api/v1/assistant/sessions/${encodeURIComponent(id)}/messages${suffix}`
    );
  },

  sendAssistantMessage: (
    id: string,
    body: { prompt: string; model_id?: string },
    signal?: AbortSignal
  ) =>
    apiFetch<AssistantChatResult>(
      `/api/v1/assistant/sessions/${encodeURIComponent(id)}/messages`,
      {
        method: "POST",
        body: JSON.stringify(body),
        signal,
      }
    ),

  // --- Memories ---
  listMemories: (params?: { scope?: string; scope_id?: string; q?: string }) => {
    const qs = new URLSearchParams();
    if (params?.scope) qs.set("scope", params.scope);
    if (params?.scope_id) qs.set("scope_id", params.scope_id);
    if (params?.q) qs.set("q", params.q);
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return apiFetch<{ memories: MemoryRecord[] }>(`/api/v1/memories${suffix}`);
  },

  upsertMemory: (body: {
    id?: string;
    scope?: string;
    scope_id?: string;
    key: string;
    content: string;
    tags?: string[];
  }) =>
    apiFetch<{ memory: MemoryRecord }>("/api/v1/memories", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  updateMemory: (
    id: string,
    body: {
      scope?: string;
      scope_id?: string;
      key?: string;
      content: string;
      tags?: string[];
    }
  ) =>
    apiFetch<{ memory: MemoryRecord }>(
      `/api/v1/memories/${encodeURIComponent(id)}`,
      {
        method: "PUT",
        body: JSON.stringify(body),
      }
    ),

  deleteMemory: (id: string) =>
    apiFetch<{ ok: boolean }>(`/api/v1/memories/${encodeURIComponent(id)}`, {
      method: "DELETE",
    }),

  // --- Schedules ---
  listSchedules: () =>
    apiFetch<{ schedules: ScheduleRecord[] }>("/api/v1/schedules"),

  createSchedule: (body: {
    name: string;
    cron_expr: string;
    action: string;
    payload?: unknown;
    node_id?: string;
    enabled?: boolean;
  }) =>
    apiFetch<{ schedule: ScheduleRecord }>("/api/v1/schedules", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  updateSchedule: (
    id: string,
    patch: {
      name?: string;
      cron_expr?: string;
      action?: string;
      payload?: unknown;
      node_id?: string;
      enabled?: boolean;
    }
  ) =>
    apiFetch<{ ok?: boolean; schedule?: ScheduleRecord }>(
      `/api/v1/schedules/${encodeURIComponent(id)}`,
      {
        method: "PATCH",
        body: JSON.stringify(patch),
      }
    ),

  deleteSchedule: (id: string) =>
    apiFetch<{ ok: boolean }>(`/api/v1/schedules/${encodeURIComponent(id)}`, {
      method: "DELETE",
    }),

  // --- Models ---
  getModels: () => apiFetch<{ models: ModelProfile[] }>("/api/v1/settings/models"),

  saveModels: (models: ModelProfile[]) =>
    apiFetch<{ models?: ModelProfile[]; ok?: boolean }>("/api/v1/settings/models", {
      method: "PUT",
      body: JSON.stringify({ models }),
    }),

  // --- Workflows ---
  listWorkflows: (params?: { status?: string; limit?: number }) => {
    const qs = new URLSearchParams();
    if (params?.status) qs.set("status", params.status);
    if (params?.limit !== undefined) qs.set("limit", String(params.limit));
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return apiFetch<{ jobs: WorkflowJob[] }>(`/api/v1/workflows${suffix}`);
  },

  createWorkflow: (body: CreateWorkflowRequest) =>
    apiFetch<{ job: WorkflowJob; steps: WorkflowStep[] }>("/api/v1/workflows", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  getWorkflow: (id: string) =>
    apiFetch<{
      job: WorkflowJob;
      steps: WorkflowStep[];
      artifacts?: ArtifactRecord[];
    }>(`/api/v1/workflows/${encodeURIComponent(id)}`),

  acceptWorkflow: (id: string) =>
    apiFetch<{ job: WorkflowJob }>(
      `/api/v1/workflows/${encodeURIComponent(id)}/accept`,
      {
        method: "POST",
        body: JSON.stringify({}),
      }
    ),

  rejectWorkflow: (id: string, reason?: string) =>
    apiFetch<{ job: WorkflowJob }>(
      `/api/v1/workflows/${encodeURIComponent(id)}/reject`,
      {
        method: "POST",
        body: JSON.stringify(reason ? { reason } : {}),
      }
    ),

  cancelWorkflow: (id: string) =>
    apiFetch<{ job: WorkflowJob }>(
      `/api/v1/workflows/${encodeURIComponent(id)}/cancel`,
      {
        method: "POST",
        body: JSON.stringify({}),
      }
    ),

  retryWorkflow: (id: string) =>
    apiFetch<{ job: WorkflowJob; steps?: WorkflowStep[] }>(
      `/api/v1/workflows/${encodeURIComponent(id)}/retry`,
      {
        method: "POST",
        body: JSON.stringify({}),
      }
    ),

  getWorkflowLogs: (jobId: string) =>
    apiFetch<{ job_id: string; logs: WorkflowStepLog[] }>(
      `/api/v1/workflows/${encodeURIComponent(jobId)}/logs`
    ),

  // --- Artifacts ---
  listArtifacts: (params?: { job_id?: string; session_id?: string }) => {
    const qs = new URLSearchParams();
    if (params?.job_id) qs.set("job_id", params.job_id);
    if (params?.session_id) qs.set("session_id", params.session_id);
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return apiFetch<{ artifacts: ArtifactRecord[] }>(`/api/v1/artifacts${suffix}`);
  },

  uploadArtifact: (
    file: File,
    opts?: { job_id?: string; session_id?: string; name?: string }
  ) => {
    const form = new FormData();
    form.append("file", file);
    if (opts?.name) form.append("name", opts.name);
    if (opts?.job_id) form.append("job_id", opts.job_id);
    if (opts?.session_id) form.append("session_id", opts.session_id);
    return apiFetch<{ artifact: ArtifactRecord }>("/api/v1/artifacts", {
      method: "POST",
      body: form,
    });
  },

  previewArtifact: (id: string, maxBytes?: number) => {
    const qs = new URLSearchParams();
    if (maxBytes !== undefined) qs.set("max_bytes", String(maxBytes));
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return apiFetch<ArtifactPreviewResponse>(
      `/api/v1/artifacts/${encodeURIComponent(id)}/preview${suffix}`
    );
  },

  artifactDownloadUrl: (id: string) =>
    `/api/v1/artifacts/${encodeURIComponent(id)}/download`,

  // --- Muse ---
  listMuseAccounts: () =>
    apiFetch<{ accounts: MuseAccount[] }>("/api/v1/muse/accounts"),

  upsertMuseAccount: (body: {
    name: string;
    provider?: string;
    cookie: string;
    auto_approve?: boolean;
    base_url?: string;
  }) =>
    apiFetch<{ account: MuseAccount }>("/api/v1/muse/accounts", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  updateMuseAccount: (
    id: string,
    patch: { auto_approve?: boolean; base_url?: string; status?: string }
  ) =>
    apiFetch<{ ok?: boolean; account?: MuseAccount }>(
      `/api/v1/muse/accounts/${encodeURIComponent(id)}`,
      {
        method: "PATCH",
        body: JSON.stringify(patch),
      }
    ),

  deleteMuseAccount: (id: string) =>
    apiFetch<{ ok: boolean }>(
      `/api/v1/muse/accounts/${encodeURIComponent(id)}`,
      {
        method: "DELETE",
      }
    ),

  listMuseSessions: (accountId: string) =>
    apiFetch<{ sessions: MuseSession[] }>(
      `/api/v1/muse/accounts/${encodeURIComponent(accountId)}/sessions`
    ),

  getMuseSessionMessages: (
    accountId: string,
    sessionId: string,
    params?: { before_seq?: number; limit?: number }
  ) => {
    const qs = new URLSearchParams();
    if (params?.before_seq !== undefined && params.before_seq > 0) {
      qs.set("before_seq", String(params.before_seq));
    }
    if (params?.limit !== undefined) qs.set("limit", String(params.limit));
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return apiFetch<MuseHistoryPage>(
      `/api/v1/muse/accounts/${encodeURIComponent(accountId)}/sessions/${encodeURIComponent(sessionId)}/messages${suffix}`
    );
  },

  sendMuseMessage: (
    accountId: string,
    sessionId: string,
    text: string,
    clientToken?: string
  ) =>
    apiFetch<Record<string, unknown>>(
      `/api/v1/muse/accounts/${encodeURIComponent(accountId)}/sessions/${encodeURIComponent(sessionId)}/messages`,
      {
        method: "POST",
        body: JSON.stringify(
          clientToken ? { text, client_token: clientToken } : { text }
        ),
      }
    ),

  stopMuseSession: (accountId: string, sessionId: string) =>
    apiFetch<{ ok: boolean }>(
      `/api/v1/muse/accounts/${encodeURIComponent(accountId)}/sessions/${encodeURIComponent(sessionId)}/stop`,
      {
        method: "POST",
        body: JSON.stringify({}),
      }
    ),

  listMuseApprovals: (accountId: string) =>
    apiFetch<{ approvals: MuseApproval[] }>(
      `/api/v1/muse/accounts/${encodeURIComponent(accountId)}/approvals`
    ),

  decideMuseApproval: (
    accountId: string,
    approvalId: string,
    approved: boolean
  ) =>
    apiFetch<{ ok: boolean }>(
      `/api/v1/muse/accounts/${encodeURIComponent(accountId)}/approvals/${encodeURIComponent(approvalId)}`,
      {
        method: "POST",
        body: JSON.stringify({ approved }),
      }
    ),

  museScreenshotUrl: (accountId: string, cacheBust?: number) =>
    `/api/v1/muse/accounts/${encodeURIComponent(accountId)}/browser/screenshot${
      cacheBust !== undefined ? `?t=${cacheBust}` : ""
    }`,
};
