export type Engine =
  | "claude_code"
  | "codex"
  | "zcode"
  | "hermes"
  | "agy"
  | "pi"
  | "generic";

export type SessionSource = "assistant" | "native_agent" | "muse";

export type SessionStatus =
  | "idle"
  | "running"
  | "waiting_approval"
  | "error"
  | "archived";

export interface UserInfo {
  id: string;
  username: string;
  display_name: string;
  role: string;
}

export interface AuthMeResponse {
  authenticated: boolean;
  needs_setup: boolean;
  user?: UserInfo;
}

export interface CliOptionsResponse {
  ok: boolean;
  grant: string;
  accounts: UserInfo[];
}

export interface CliApproveResponse {
  ok: boolean;
  state: string;
}

export interface NodeTelemetry {
  os: string;
  arch: string;
  hostname: string;
  cpu_cores: number;
  mem_total_bytes: number;
  mem_used_bytes: number;
  disk_total_bytes: number;
  disk_used_bytes: number;
  engines: Record<string, boolean>;
  projects: string[];
  agent_version: string;
  uptime_seconds?: number;
  collected_at?: string;
}

export interface NodeRecord {
  id: string;
  name: string;
  status: "online" | "offline";
  last_seen_at: string;
  telemetry?: NodeTelemetry;
}

export interface EnrollTokenResponse {
  token: string;
  expires_at: string;
  command: string;
}

export interface SessionCapabilities {
  send: boolean;
  queue: boolean;
  steer: boolean;
  stop: boolean;
  approve: boolean;
  diff_review: boolean;
  read_only: boolean;
}

export interface SessionSummary {
  id: string;
  node_id?: string;
  source: SessionSource;
  engine: Engine;
  project?: string;
  native_id?: string;
  account_slot?: number;
  title: string;
  status: SessionStatus;
  capabilities: SessionCapabilities;
  use_worktree?: boolean;
  updated_at: string;
}

export interface TranscriptEvent {
  event_id: string;
  session_id: string;
  seq: number;
  kind: string;
  payload: unknown;
  emitted_at: string;
}

export interface SessionEventsResponse {
  events: TranscriptEvent[];
  has_more: boolean;
  cold_source?: string;
}

export interface SendMessageResponse {
  status: string;
  command_id?: string;
  queued_item?: unknown;
}

export interface SystemInfoResponse {
  version: string;
  commit: string;
  cache_stats: {
    event_count: number;
    session_count: number;
    db_bytes: number;
  };
  cache_policy: {
    retention_days: number;
    max_events_per_session: number;
    max_bytes: number;
  };
}
