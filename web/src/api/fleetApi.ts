import { apiFetch } from "./http";
import type {
  AGYSetPolicyRequest,
  AGYSetSlotConfigRequest,
  AGYSlotSummary,
  AuthMeResponse,
  CliApproveResponse,
  CliOptionsResponse,
  CommandStatusResponse,
  EnrollTokenResponse,
  FSListDirResponse,
  NodeCapabilitiesResponse,
  NodeRecord,
  NodeUpgradeResponse,
  ProjectRoot,
  UserInfo,
} from "./types";

export const fleetApi = {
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
};
