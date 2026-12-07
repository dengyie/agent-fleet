import type {
  AuthMeResponse,
  CliApproveResponse,
  CliOptionsResponse,
  Engine,
  EnrollTokenResponse,
  NodeRecord,
  SendMessageResponse,
  SessionEventsResponse,
  SessionSummary,
  SystemInfoResponse,
  UserInfo,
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
  if (init.body !== undefined && !headers.has("Content-Type")) {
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

  createEnrollToken: (label?: string) =>
    apiFetch<EnrollTokenResponse>("/api/v1/nodes/enroll-token", {
      method: "POST",
      body: JSON.stringify(label ? { label } : {}),
    }),

  deleteNode: (id: string) =>
    apiFetch<{ ok: boolean }>(`/api/v1/nodes/${encodeURIComponent(id)}`, {
      method: "DELETE",
    }),

  listSessions: () => apiFetch<{ sessions: SessionSummary[] }>("/api/v1/sessions"),

  createSession: (body: {
    node_id: string;
    engine: Engine;
    project: string;
    title?: string;
    prompt?: string;
    use_worktree?: boolean;
  }) =>
    apiFetch<{ session: SessionSummary; command_id?: string }>("/api/v1/sessions", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  getSessionEvents: (
    id: string,
    params?: { limit?: number; before_seq?: number; after_seq?: number }
  ) => {
    const qs = new URLSearchParams();
    qs.set("limit", String(params?.limit ?? 100));
    if (params?.before_seq !== undefined) qs.set("before_seq", String(params.before_seq));
    if (params?.after_seq !== undefined) qs.set("after_seq", String(params.after_seq));
    return apiFetch<SessionEventsResponse>(
      `/api/v1/sessions/${encodeURIComponent(id)}/events?${qs.toString()}`
    );
  },

  sendSessionMessage: (id: string, text: string, clientToken: string) =>
    apiFetch<SendMessageResponse>(
      `/api/v1/sessions/${encodeURIComponent(id)}/messages`,
      {
        method: "POST",
        body: JSON.stringify({ text, client_token: clientToken }),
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

  getSystemInfo: () => apiFetch<SystemInfoResponse>("/api/v1/system/info"),
};
