import { apiFetch } from "./http";
import type {
  APIKeyInfo,
  AuditLogListResponse,
  IncidentRecord,
  KomariConfig,
  KomariSummary,
  MCPConnector,
  NodeEngineQuotaRecord,
  NotificationSettings,
  ProviderAccountRecord,
  ServiceMeta,
  ServiceRecord,
  SystemInfoResponse,
  UsageSummaryReport,
  UsageSummaryResponse,
} from "./types";

export const settingsApi = {
  getSystemInfo: () => apiFetch<SystemInfoResponse>("/api/v1/system/info"),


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
