import { apiFetch } from "./http";
import type {
  Engine,
  FSSearchFilesResponse,
  GitCheckoutResponse,
  GitCommitResponse,
  GitPushResponse,
  GitRevertResponse,
  GitStatusResponse,
  PendingApproval,
  PromptQueueItem,
  QuestionRequest,
  ReviewComment,
  SearchSessionsResponse,
  SendMessageResponse,
  SessionRuntimeOptions,
  SessionEventsResponse,
  SessionDirectoryPage,
  SessionSummary,
  TerminalOpenResponse,
  TerminalSnapshotResponse,
  TurnResult,
} from "./types";

export const sessionsApi = {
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

  pinSession: (sessionId: string, pinned: boolean) =>
    apiFetch<{ session: SessionSummary }>(
      `/api/v1/sessions/${encodeURIComponent(sessionId)}/pin`,
      {
        method: "POST",
        body: JSON.stringify({ pinned }),
      }
    ),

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
};
