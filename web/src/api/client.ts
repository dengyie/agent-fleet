import type {
  AGYSetPolicyRequest,
  AGYSetSlotConfigRequest,
  AGYSlotSummary,
  APIKeyInfo,
  ArtifactPreviewResponse,
  ArtifactRecord,
  AuditLogListResponse,
  AssistantChatResult,
  AssistantMessage,
  AuthMeResponse,
  CliApproveResponse,
  CliOptionsResponse,
  CommandStatusResponse,
  CreateWorkflowRequest,
  Engine,
  EnrollTokenResponse,
  FSListDirResponse,
  FSSearchFilesResponse,
  GitCheckoutResponse,
  GitCommitResponse,
  GitPushResponse,
  GitRevertResponse,
  GitStatusResponse,
  IncidentRecord,
  KomariConfig,
  KomariSummary,
  MCPConnector,
  MemoryRecord,
  ModelProfile,
  MuseAccount,
  MuseApproval,
  MuseHistoryPage,
  MuseSession,
  NodeCapabilitiesResponse,
  NodeEngineQuotaRecord,
  NodeRecord,
  NodeUpgradeResponse,
  NotificationSettings,
  PendingApproval,
  ProjectRoot,
  PromptQueueItem,
  ProviderAccountRecord,
  QuestionRequest,
  ReviewComment,
  ScheduleRecord,
  SearchSessionsResponse,
  SendMessageResponse,
  SessionRuntimeOptions,
  ServiceMeta,
  ServiceRecord,
  SessionEventsResponse,
  SessionDirectoryPage,
  SessionSummary,
  SystemInfoResponse,
  TerminalOpenResponse,
  TerminalSnapshotResponse,
  TurnResult,
  UsageSummaryReport,
  UsageSummaryResponse,
  UserInfo,
  WorkflowJob,
  WorkflowStep,
  WorkflowStepLog,
} from "./types";

export class ApiError extends Error {
  status: number;
  code?: string;

  constructor(status: number, message: string, code?: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
  }
}

async function apiFetch<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  if (
    init.body !== undefined &&
    !(init.body instanceof FormData) &&
    !headers.has("Content-Type")
  ) {
    headers.set("Content-Type", "application/json");
  }

  const res = await fetch(path, {
    ...init,
    headers,
    credentials: "include",
  });

  const text = await res.text();
  let data: unknown = undefined;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = text;
    }
  }

  if (!res.ok) {
    const obj = typeof data === "object" && data !== null ? (data as Record<string, unknown>) : {};
    const message =
      (typeof obj.message === "string" && obj.message) ||
      (typeof obj.error === "string" && obj.error) ||
      (typeof data === "string" && data) ||
      `Request failed (${res.status})`;
    const code = typeof obj.error === "string" ? obj.error : undefined;
    throw new ApiError(res.status, message, code);
  }

  return data as T;
}

export const api = {
  authMe: () => apiFetch<AuthMeResponse>("/api/v1/auth/me"),

  authSetup: (body: { username: string; password: string; display_name: string }) =>
    apiFetch<{ user: UserInfo }>("/api/v1/auth/setup", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  authLogin: (body: { username: string; password: string }) =>
    apiFetch<{ user: UserInfo }>("/api/v1/auth/login", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  authLogout: () =>
    apiFetch<{ ok: boolean }>("/api/v1/auth/logout", {
      method: "POST",
      body: JSON.stringify({}),
    }),

  authCliOptions: (grant: string) =>
    apiFetch<CliOptionsResponse>(
      `/api/v1/auth/cli/options?grant=${encodeURIComponent(grant)}`
    ),

  authCliApprove: (grant: string, userId: string) =>
    apiFetch<CliApproveResponse>("/api/v1/auth/cli/approve", {
      method: "POST",
      body: JSON.stringify({ grant, user_id: userId }),
    }),

  listNodes: () => apiFetch<{ nodes: NodeRecord[] }>("/api/v1/nodes"),

  getNodeCapabilities: (nodeId: string) =>
    apiFetch<NodeCapabilitiesResponse>(
      `/api/v1/nodes/${encodeURIComponent(nodeId)}/capabilities`
    ),

  createEnrollToken: (label?: string) =>
    apiFetch<EnrollTokenResponse>("/api/v1/nodes/enroll-token", {
      method: "POST",
      body: JSON.stringify(label ? { label } : {}),
    }),

  deleteNode: (id: string) =>
    apiFetch<{ ok: boolean }>(`/api/v1/nodes/${encodeURIComponent(id)}`, {
      method: "DELETE",
    }),

  listNodeFS: (
    nodeId: string,
    params?: { path?: string; include_files?: boolean; limit?: number }
  ) => {
    const qs = new URLSearchParams();
    if (params?.path) qs.set("path", params.path);
    if (params?.include_files !== undefined) {
      qs.set("include_files", params.include_files ? "1" : "0");
    }
    if (params?.limit !== undefined) qs.set("limit", String(params.limit));
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return apiFetch<FSListDirResponse>(
      `/api/v1/nodes/${encodeURIComponent(nodeId)}/fs${suffix}`
    );
  },

  upgradeNode: (nodeId: string, target?: string) =>
    apiFetch<NodeUpgradeResponse>(
      `/api/v1/nodes/${encodeURIComponent(nodeId)}/upgrade`,
      {
        method: "POST",
        body: JSON.stringify(target ? { target } : {}),
      }
    ),

  updateNodeProjects: (nodeId: string, projects: ProjectRoot[]) =>
    apiFetch<{ command_id: string; status: string }>(
      `/api/v1/nodes/${encodeURIComponent(nodeId)}/projects`,
      {
        method: "PUT",
        body: JSON.stringify({ projects }),
      }
    ),

  refreshNodeAGYQuota: (nodeId: string, slot?: number) =>
    apiFetch<{
      ok?: boolean;
      command_id?: string;
      dispatched?: boolean;
      agy_slots?: AGYSlotSummary[];
      [key: string]: unknown;
    }>(`/api/v1/nodes/${encodeURIComponent(nodeId)}/agy/refresh-quota`, {
      method: "POST",
      body: JSON.stringify(slot !== undefined && slot >= 0 ? { slot } : {}),
    }),

  setNodeAGYGroup: (nodeId: string, slot: number, group: string) =>
    apiFetch<{
      ok?: boolean;
      command_id?: string;
      dispatched?: boolean;
      slot?: number;
      group?: string;
      agy_slots?: AGYSlotSummary[];
      [key: string]: unknown;
    }>(`/api/v1/nodes/${encodeURIComponent(nodeId)}/agy/group`, {
      method: "POST",
      body: JSON.stringify({ slot, group }),
    }),

  startAGYLogin: (nodeId: string, slot: number) =>
    apiFetch<{
      command_id: string;
      status: string;
      session_token: string;
    }>(`/api/v1/nodes/${encodeURIComponent(nodeId)}/agy/login/start`, {
      method: "POST",
      body: JSON.stringify({ slot }),
    }),

  respondAGYLogin: (nodeId: string, slot: number, sessionToken: string, response: string) =>
    apiFetch<{
      command_id: string;
      status: string;
      session_token: string;
    }>(`/api/v1/nodes/${encodeURIComponent(nodeId)}/agy/login/respond`, {
      method: "POST",
      body: JSON.stringify({ slot, session_token: sessionToken, response }),
    }),

  cancelAGYLogin: (nodeId: string, slot: number, sessionToken: string) =>
    apiFetch<{
      command_id: string;
      status: string;
      session_token: string;
    }>(`/api/v1/nodes/${encodeURIComponent(nodeId)}/agy/login/cancel`, {
      method: "POST",
      body: JSON.stringify({ slot, session_token: sessionToken }),
    }),

  logoutAGY: (nodeId: string, slot: number) =>
    apiFetch<{
      command_id: string;
      status: string;
    }>(`/api/v1/nodes/${encodeURIComponent(nodeId)}/agy/logout`, {
      method: "POST",
      body: JSON.stringify({ slot }),
    }),

  setNodeAGYSlotConfig: (nodeId: string, body: AGYSetSlotConfigRequest) =>
    apiFetch<{
      command_id: string;
      status: string;
    }>(`/api/v1/nodes/${encodeURIComponent(nodeId)}/agy/slot-config`, {
      method: "POST",
      body: JSON.stringify(body),
    }),

  setNodeAGYPolicy: (nodeId: string, body: AGYSetPolicyRequest) =>
    apiFetch<{
      command_id: string;
      status: string;
    }>(`/api/v1/nodes/${encodeURIComponent(nodeId)}/agy/policy`, {
      method: "PUT",
      body: JSON.stringify(body),
    }),

  getCommand: (id: string) =>
    apiFetch<CommandStatusResponse>(
      `/api/v1/commands/${encodeURIComponent(id)}`
    ),

  listSessionPage: (cursor?: string, signal?: AbortSignal) => {
    const qs = new URLSearchParams({ pagination: "cursor", limit: "50" });
    if (cursor) qs.set("cursor", cursor);
    return apiFetch<SessionDirectoryPage>(`/api/v1/sessions?${qs}`, { signal });
  },

  getSession: (id: string, signal?: AbortSignal) =>
    apiFetch<{ session: SessionSummary }>(`/api/v1/sessions/${encodeURIComponent(id)}`, { signal }),

  archiveSession: (
    sessionId: string,
    archived: boolean,
    opts?: { cleanup_worktree?: boolean; force_cleanup?: boolean }
  ) =>
    apiFetch<{
      session: SessionSummary;
      worktree_cleanup?: {
        removed: boolean;
        already_gone?: boolean;
        dirty?: boolean;
        branch_deleted?: boolean;
        message?: string;
      };
    }>(`/api/v1/sessions/${encodeURIComponent(sessionId)}/archive`, {
      method: "POST",
      body: JSON.stringify({ archived, ...opts }),
    }),

  cleanupSessionWorktree: (
    sessionId: string,
    body?: { force?: boolean }
  ) =>
    apiFetch<{
      worktree_cleanup: {
        removed: boolean;
        already_gone?: boolean;
        dirty?: boolean;
        branch_deleted?: boolean;
        message?: string;
      };
    }>(`/api/v1/sessions/${encodeURIComponent(sessionId)}/worktree/cleanup`, {
      method: "POST",
      body: JSON.stringify(body ?? {}),
    }),

  batchArchiveSessions: (req: {
    session_ids?: string[];
    older_than_days?: number;
    engine?: string;
    status?: string;
    archived?: boolean;
    cleanup_worktree?: boolean;
  }) =>
    apiFetch<{
      affected: number;
      worktrees_cleaned?: number;
      worktrees_already_gone?: number;
      worktrees_skipped_dirty?: number;
      worktrees_failed?: number;
    }>("/api/v1/sessions/archive-batch", {
      method: "POST",
      body: JSON.stringify(req),
    }),

  searchSessions: (q: string, limit?: number) => {
    const qs = new URLSearchParams();
    qs.set("q", q);
    if (limit !== undefined) qs.set("limit", String(limit));
    return apiFetch<SearchSessionsResponse>(`/api/v1/sessions/search?${qs.toString()}`);
  },

  createSession: (body: {
    node_id: string;
    engine: Engine;
    project: string;
    work_dir?: string;
    title?: string;
    prompt?: string;
    use_worktree?: boolean;
    account_slot?: number;
    rotation_group?: string;
    model?: string;
    effort?: string;
    mode?: string;
  }) =>
    apiFetch<{ session: SessionSummary; command_id?: string }>("/api/v1/sessions", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  searchSessionFiles: (sessionId: string, query: string, limit?: number) => {
    const qs = new URLSearchParams();
    if (query) qs.set("q", query);
    if (limit !== undefined) qs.set("limit", String(limit));
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return apiFetch<FSSearchFilesResponse>(
      `/api/v1/sessions/${encodeURIComponent(sessionId)}/files${suffix}`
    );
  },

  getSessionEvents: (
    id: string,
    params?: { limit?: number; before_cursor?: string; after_cursor?: string },
    signal?: AbortSignal
  ) => {
    const qs = new URLSearchParams();
    qs.set("limit", String(params?.limit ?? 100));
    if (params?.before_cursor) qs.set("before_cursor", params.before_cursor);
    if (params?.after_cursor) qs.set("after_cursor", params.after_cursor);
    return apiFetch<SessionEventsResponse>(
      `/api/v1/sessions/${encodeURIComponent(id)}/events?${qs.toString()}`, { signal }
    );
  },

  sendSessionMessage: (
    id: string,
    text: string,
    clientToken: string,
    opts?: SessionRuntimeOptions
  ) =>
    apiFetch<SendMessageResponse>(
      `/api/v1/sessions/${encodeURIComponent(id)}/messages`,
      {
        method: "POST",
        body: JSON.stringify({
          text,
          client_token: clientToken,
          ...(opts?.account_slot !== undefined ? { account_slot: opts.account_slot } : {}),
          ...(opts?.rotation_group ? { rotation_group: opts.rotation_group } : {}),
          ...(opts?.model ? { model: opts.model } : {}),
          ...(opts?.effort ? { effort: opts.effort } : {}),
          ...(opts?.mode ? { mode: opts.mode } : {}),
        }),
      }
    ),

  stopSession: (id: string) =>
    apiFetch<{ ok: boolean; command_id?: string }>(
      `/api/v1/sessions/${encodeURIComponent(id)}/stop`,
      {
        method: "POST",
        body: JSON.stringify({}),
      }
    ),

  listSessionQuestions: (sessionId: string) =>
    apiFetch<{ questions: QuestionRequest[] }>(
      `/api/v1/sessions/${encodeURIComponent(sessionId)}/questions`
    ),

  answerSessionQuestion: (
    sessionId: string,
    body: {
      request_id: string;
      client_token?: string;
      answer?: string;
      selected_option_ids?: string[];
      dismissed?: boolean;
    }
  ) =>
    apiFetch<{ ok: boolean; command_id?: string; status?: string }>(
      `/api/v1/sessions/${encodeURIComponent(sessionId)}/answer`,
      {
        method: "POST",
        body: JSON.stringify(body),
      }
    ),

  steerSession: (
    sessionId: string,
    body: { text: string; client_token?: string; mode?: string }
  ) =>
    apiFetch<{ status: string; command_id?: string; queued_item?: PromptQueueItem }>(
      `/api/v1/sessions/${encodeURIComponent(sessionId)}/steer`,
      {
        method: "POST",
        body: JSON.stringify(body),
      }
    ),

  renameSession: (id: string, title: string) =>
    apiFetch<{ session: SessionSummary }>(
      `/api/v1/sessions/${encodeURIComponent(id)}`,
      {
        method: "PATCH",
        body: JSON.stringify({ title }),
      }
    ),

  updateSessionRuntime: (
    sessionId: string,
    body: {
      account_slot?: number;
      rotation_group?: string;
      model?: string;
      effort?: string;
      mode?: string;
    }
  ) =>
    apiFetch<{ session: SessionSummary }>(
      `/api/v1/sessions/${encodeURIComponent(sessionId)}/runtime`,
      {
        method: "PATCH",
        body: JSON.stringify(body),
      }
    ),

  listQueue: (id: string) =>
    apiFetch<{ items: PromptQueueItem[] }>(
      `/api/v1/sessions/${encodeURIComponent(id)}/queue`
    ),

  enqueuePrompt: (id: string, prompt: string, position?: number) =>
    apiFetch<{ item: PromptQueueItem }>(
      `/api/v1/sessions/${encodeURIComponent(id)}/queue`,
      {
        method: "POST",
        body: JSON.stringify(
          position !== undefined ? { prompt, position } : { prompt }
        ),
      }
    ),

  updateQueueItem: (
    id: string,
    itemId: string,
    patch: { status?: string; prompt?: string; position?: number }
  ) =>
    apiFetch<{ ok: boolean }>(
      `/api/v1/sessions/${encodeURIComponent(id)}/queue/${encodeURIComponent(itemId)}`,
      {
        method: "PATCH",
        body: JSON.stringify(patch),
      }
    ),

  deleteQueueItem: (id: string, itemId: string) =>
    apiFetch<{ ok: boolean }>(
      `/api/v1/sessions/${encodeURIComponent(id)}/queue/${encodeURIComponent(itemId)}`,
      {
        method: "DELETE",
      }
    ),

  listTurns: (id: string) =>
    apiFetch<{ turns: TurnResult[] }>(
      `/api/v1/sessions/${encodeURIComponent(id)}/turns`
    ),

  // --- Session Git Workbench & Checkpoint Revert ---
  getSessionGitStatus: (sessionId: string) =>
    apiFetch<GitStatusResponse>(
      `/api/v1/sessions/${encodeURIComponent(sessionId)}/git/status`
    ),

  checkoutSessionBranch: (
    sessionId: string,
    body: { branch: string; create?: boolean }
  ) =>
    apiFetch<GitCheckoutResponse>(
      `/api/v1/sessions/${encodeURIComponent(sessionId)}/git/checkout`,
      {
        method: "POST",
        body: JSON.stringify(body),
      }
    ),

  commitSessionGit: (
    sessionId: string,
    body: { message: string; files?: string[] }
  ) =>
    apiFetch<GitCommitResponse>(
      `/api/v1/sessions/${encodeURIComponent(sessionId)}/git/commit`,
      {
        method: "POST",
        body: JSON.stringify(body),
      }
    ),

  pushSessionGit: (
    sessionId: string,
    body: {
      remote?: string;
      branch?: string;
      expected_branch: string;
      confirm_push: boolean;
    }
  ) =>
    apiFetch<GitPushResponse>(
      `/api/v1/sessions/${encodeURIComponent(sessionId)}/git/push`,
      {
        method: "POST",
        body: JSON.stringify(body),
      }
    ),

  revertSessionTurn: (
    sessionId: string,
    turnId: string,
    confirmRevert = true
  ) =>
    apiFetch<GitRevertResponse>(
      `/api/v1/sessions/${encodeURIComponent(sessionId)}/turns/${encodeURIComponent(turnId)}/revert`,
      {
        method: "POST",
        body: JSON.stringify({ confirm_revert: confirmRevert }),
      }
    ),

  revertSessionGitRef: (
    sessionId: string,
    targetRef: string,
    confirmRevert = true
  ) =>
    apiFetch<GitRevertResponse>(
      `/api/v1/sessions/${encodeURIComponent(sessionId)}/git/revert-ref`,
      {
        method: "POST",
        body: JSON.stringify({
          target_ref: targetRef,
          confirm_revert: confirmRevert,
        }),
      }
    ),

  // --- Session Interactive Terminal Broker ---
  openSessionTerminal: (
    sessionId: string,
    body?: { cols?: number; rows?: number }
  ) =>
    apiFetch<TerminalOpenResponse>(
      `/api/v1/sessions/${encodeURIComponent(sessionId)}/terminals`,
      {
        method: "POST",
        body: JSON.stringify(body ?? {}),
      }
    ),

  listSessionTerminals: (sessionId: string) =>
    apiFetch<{ terminals: TerminalOpenResponse[] }>(
      `/api/v1/sessions/${encodeURIComponent(sessionId)}/terminals`
    ),

  getTerminalSnapshot: (terminalId: string) =>
    apiFetch<TerminalSnapshotResponse>(
      `/api/v1/terminals/${encodeURIComponent(terminalId)}/snapshot`
    ),

  sendTerminalInput: (
    terminalId: string,
    body: { data_b64?: string; data?: string }
  ) =>
    apiFetch<{ ok: boolean }>(
      `/api/v1/terminals/${encodeURIComponent(terminalId)}/input`,
      {
        method: "POST",
        body: JSON.stringify(body),
      }
    ),

  resizeTerminal: (terminalId: string, cols: number, rows: number) =>
    apiFetch<{ ok: boolean; cols: number; rows: number }>(
      `/api/v1/terminals/${encodeURIComponent(terminalId)}/resize`,
      {
        method: "POST",
        body: JSON.stringify({ cols, rows }),
      }
    ),

  closeTerminal: (terminalId: string) =>
    apiFetch<{ ok: boolean }>(
      `/api/v1/terminals/${encodeURIComponent(terminalId)}`,
      {
        method: "DELETE",
      }
    ),

  listComments: (id: string, status?: string) => {
    const qs = new URLSearchParams();
    if (status) qs.set("status", status);
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return apiFetch<{ comments: ReviewComment[] }>(
      `/api/v1/sessions/${encodeURIComponent(id)}/comments${suffix}`
    );
  },

  createComment: (
    id: string,
    body: {
      turn_id?: string;
      file_path: string;
      line_start?: number;
      line_end?: number;
      body: string;
    }
  ) =>
    apiFetch<{ comment: ReviewComment }>(
      `/api/v1/sessions/${encodeURIComponent(id)}/comments`,
      {
        method: "POST",
        body: JSON.stringify(body),
      }
    ),

  updateComment: (id: string, commentId: string, status: string) =>
    apiFetch<{ ok: boolean; comment?: ReviewComment }>(
      `/api/v1/sessions/${encodeURIComponent(id)}/comments/${encodeURIComponent(commentId)}`,
      {
        method: "PATCH",
        body: JSON.stringify({ status }),
      }
    ),

  sendCommentsToQueue: (id: string, commentIds?: string[]) =>
    apiFetch<{
      ok?: boolean;
      item?: PromptQueueItem;
      queued_item?: PromptQueueItem;
      count?: number;
    }>(`/api/v1/sessions/${encodeURIComponent(id)}/comments/send-to-queue`, {
      method: "POST",
      body: JSON.stringify(
        commentIds && commentIds.length > 0 ? { comment_ids: commentIds } : {}
      ),
    }),

  getSessionApprovals: (sessionId: string) =>
    apiFetch<{ approvals: PendingApproval[] }>(
      `/api/v1/sessions/${encodeURIComponent(sessionId)}/approvals`
    ),

  approveSession: (
    id: string,
    reqOrRequestId:
      | {
          request_id: string;
          decision?: "approve" | "deny" | string;
          approved?: boolean;
          reason?: string;
        }
      | string,
    approvedLegacy?: boolean,
    reasonLegacy?: string
  ) => {
    const payload =
      typeof reqOrRequestId === "string"
        ? {
            request_id: reqOrRequestId,
            approved: Boolean(approvedLegacy),
            decision: approvedLegacy ? "approve" : "deny",
            ...(reasonLegacy ? { reason: reasonLegacy } : {}),
          }
        : {
            request_id: reqOrRequestId.request_id,
            ...(reqOrRequestId.decision !== undefined
              ? { decision: reqOrRequestId.decision }
              : {}),
            ...(reqOrRequestId.approved !== undefined
              ? { approved: reqOrRequestId.approved }
              : {}),
            ...(reqOrRequestId.reason ? { reason: reqOrRequestId.reason } : {}),
          };
    return apiFetch<{ ok: boolean; command_id?: string }>(
      `/api/v1/sessions/${encodeURIComponent(id)}/approve`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      }
    );
  },

  getSystemInfo: () => apiFetch<SystemInfoResponse>("/api/v1/system/info"),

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

  // --- Services & Incidents ---
  listServices: (nodeId?: string) => {
    const qs = new URLSearchParams();
    if (nodeId) qs.set("node_id", nodeId);
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return apiFetch<{ services: ServiceRecord[] }>(`/api/v1/services${suffix}`);
  },

  createService: (body: {
    node_id: string;
    name: string;
    kind: string;
    target: string;
    meta?: Partial<ServiceMeta>;
  }) =>
    apiFetch<{ service: ServiceRecord }>("/api/v1/services", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  updateService: (
    id: string,
    patch: {
      node_id?: string;
      name?: string;
      kind?: string;
      target?: string;
      meta?: Partial<ServiceMeta>;
    }
  ) =>
    apiFetch<{ ok?: boolean; service?: ServiceRecord }>(
      `/api/v1/services/${encodeURIComponent(id)}`,
      {
        method: "PATCH",
        body: JSON.stringify(patch),
      }
    ),

  deleteService: (id: string) =>
    apiFetch<{ ok: boolean }>(`/api/v1/services/${encodeURIComponent(id)}`, {
      method: "DELETE",
    }),

  checkService: (id: string) =>
    apiFetch<{ service: ServiceRecord }>(
      `/api/v1/services/${encodeURIComponent(id)}/check`,
      {
        method: "POST",
        body: JSON.stringify({}),
      }
    ),

  serviceAction: (
    id: string,
    action: "inspect" | "restart",
    serviceName?: string,
    scope?: string
  ) =>
    apiFetch<{
      ok?: boolean;
      command_id?: string;
      state?: string;
      output?: string;
      [key: string]: unknown;
    }>(`/api/v1/services/${encodeURIComponent(id)}/action`, {
      method: "POST",
      body: JSON.stringify({
        action,
        ...(serviceName ? { service_name: serviceName } : {}),
        ...(scope ? { scope } : {}),
      }),
    }),

  listIncidents: (status?: string, limit?: number) => {
    const qs = new URLSearchParams();
    if (status) qs.set("status", status);
    if (limit !== undefined) qs.set("limit", String(limit));
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return apiFetch<{ incidents: IncidentRecord[] }>(`/api/v1/incidents${suffix}`);
  },

  resolveIncident: (id: string) =>
    apiFetch<{ ok: boolean; incident?: IncidentRecord }>(
      `/api/v1/incidents/${encodeURIComponent(id)}/resolve`,
      {
        method: "POST",
        body: JSON.stringify({}),
      }
    ),

  // --- Notifications & Komari ---
  getNotifications: async (): Promise<NotificationSettings> => {
    const res = await apiFetch<
      | NotificationSettings
      | { notifications?: NotificationSettings; settings?: NotificationSettings }
    >("/api/v1/settings/notifications");
    if ("notifications" in res && res.notifications) return res.notifications;
    if ("settings" in res && res.settings) return res.settings;
    return res as NotificationSettings;
  },

  saveNotifications: async (
    cfg: NotificationSettings & {
      clear_telegram_bot_token?: boolean;
      clear_webhook_secret?: boolean;
    }
  ): Promise<NotificationSettings> => {
    const res = await apiFetch<
      | NotificationSettings
      | { notifications?: NotificationSettings; settings?: NotificationSettings }
    >("/api/v1/settings/notifications", {
      method: "PUT",
      body: JSON.stringify(cfg),
    });
    if ("notifications" in res && res.notifications) return res.notifications;
    if ("settings" in res && res.settings) return res.settings;
    return res as NotificationSettings;
  },

  testNotifications: () =>
    apiFetch<{ ok: boolean; message?: string }>(
      "/api/v1/settings/notifications/test",
      {
        method: "POST",
        body: JSON.stringify({}),
      }
    ),

  getKomari: async (): Promise<KomariConfig> => {
    const res = await apiFetch<KomariConfig | { komari?: KomariConfig; config?: KomariConfig }>(
      "/api/v1/settings/komari"
    );
    if ("komari" in res && res.komari) return res.komari;
    if ("config" in res && res.config) return res.config;
    return res as KomariConfig;
  },

  saveKomari: async (cfg: KomariConfig): Promise<KomariConfig> => {
    const res = await apiFetch<KomariConfig | { komari?: KomariConfig; config?: KomariConfig }>(
      "/api/v1/settings/komari",
      {
        method: "PUT",
        body: JSON.stringify(cfg),
      }
    );
    if ("komari" in res && res.komari) return res.komari;
    if ("config" in res && res.config) return res.config;
    return res as KomariConfig;
  },

  getKomariSummary: async (): Promise<KomariSummary> => {
    const res = await apiFetch<KomariSummary | { summary: KomariSummary }>(
      "/api/v1/monitor/komari/summary"
    );
    return "summary" in res && res.summary ? res.summary : (res as KomariSummary);
  },

  // --- MCP & Usage ---
  listMCPConnectors: () =>
    apiFetch<{ connectors: MCPConnector[] }>("/api/v1/mcp/connectors"),

  upsertMCPConnector: (body: {
    id?: string;
    name: string;
    url: string;
    headers?: Record<string, string>;
    enabled: boolean;
  }) =>
    apiFetch<{ connector: MCPConnector }>("/api/v1/mcp/connectors", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  deleteMCPConnector: (id: string) =>
    apiFetch<{ ok: boolean }>(
      `/api/v1/mcp/connectors/${encodeURIComponent(id)}`,
      {
        method: "DELETE",
      }
    ),

  probeMCPConnector: (id: string) =>
    apiFetch<{ connector: MCPConnector; probe_error?: string }>(
      `/api/v1/mcp/connectors/${encodeURIComponent(id)}/probe`,
      {
        method: "POST",
        body: JSON.stringify({}),
      }
    ),

  // --- API Keys ---
  listAPIKeys: () =>
    apiFetch<{ api_keys: APIKeyInfo[] }>("/api/v1/api-keys"),

  createAPIKey: (req: { name: string; scopes?: string[] }) =>
    apiFetch<{ api_key: APIKeyInfo; key: string }>("/api/v1/api-keys", {
      method: "POST",
      body: JSON.stringify(req),
    }),

  revokeAPIKey: (id: string) =>
    apiFetch<{ ok: boolean }>(
      `/api/v1/api-keys/${encodeURIComponent(id)}`,
      {
        method: "DELETE",
      }
    ),

  getUsageSummary: async (days = 30): Promise<UsageSummaryResponse> => {
    const res = await apiFetch<
      | UsageSummaryResponse
      | {
          summary?: UsageSummaryReport;
          report?: UsageSummaryReport;
          node_engine_quotas?: NodeEngineQuotaRecord[];
        }
      | UsageSummaryReport
    >(`/api/v1/usage/summary?days=${encodeURIComponent(String(days))}`);
    if ("summary" in res && res.summary) {
      return {
        summary: res.summary,
        node_engine_quotas: res.node_engine_quotas ?? [],
      };
    }
    if ("report" in res && res.report) {
      return {
        summary: res.report,
        node_engine_quotas: res.node_engine_quotas ?? [],
      };
    }
    return {
      summary: res as UsageSummaryReport,
      node_engine_quotas: [],
    };
  },

  // --- Provider Accounts (Admin) ---
  listProviderAccounts: (provider?: string) => {
    const qs = new URLSearchParams();
    if (provider) qs.set("provider", provider);
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return apiFetch<{ accounts: ProviderAccountRecord[] }>(
      `/api/v1/provider-accounts${suffix}`
    );
  },

  upsertProviderAccount: (req: {
    id?: string;
    provider: string;
    label?: string;
    slot: number;
    credentials?: Record<string, unknown>;
    metadata?: Record<string, unknown> | unknown;
    status?: string;
  }) =>
    apiFetch<{ account: ProviderAccountRecord }>("/api/v1/provider-accounts", {
      method: "POST",
      body: JSON.stringify(req),
    }),

  deleteProviderAccount: (id: string) =>
    apiFetch<{ ok: boolean }>(
      `/api/v1/provider-accounts/${encodeURIComponent(id)}`,
      {
        method: "DELETE",
      }
    ),

  // --- Audit Log (Admin) ---
  listAuditLogs: (params?: {
    action?: string;
    actor?: string;
    target_type?: string;
    target_id?: string;
    q?: string;
    limit?: number;
    offset?: number;
  }) => {
    const qs = new URLSearchParams();
    if (params?.action) qs.set("action", params.action);
    if (params?.actor) qs.set("actor", params.actor);
    if (params?.target_type) qs.set("target_type", params.target_type);
    if (params?.target_id) qs.set("target_id", params.target_id);
    if (params?.q) qs.set("q", params.q);
    if (params?.limit !== undefined) qs.set("limit", String(params.limit));
    if (params?.offset !== undefined) qs.set("offset", String(params.offset));
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return apiFetch<AuditLogListResponse>(`/api/v1/audit${suffix}`);
  },
};
