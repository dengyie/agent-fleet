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

export interface AGYSlotSummary {
  slot: number;
  home_dir?: string;
  logged_in: boolean;
  account_hint?: string;
  last_checked_at: string;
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
  agy_slots?: AGYSlotSummary[];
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
  work_dir?: string;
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

export interface PromptQueueItem {
  id: string;
  session_id: string;
  position: number;
  prompt: string;
  status: string;
  created_by?: string;
  created_at: string;
  updated_at: string;
}

export interface DiffFileStat {
  path: string;
  additions: number;
  deletions: number;
  status?: string;
}

export interface TurnResult {
  id: string;
  session_id: string;
  command_id?: string;
  turn_index: number;
  status: string;
  summary: string;
  diff_stat_json?: DiffFileStat[] | unknown;
  diff_stat?: DiffFileStat[] | unknown;
  diff_patch?: string;
  tokens_in: number;
  tokens_out: number;
  cost_usd: number;
  created_at: string;
}

export interface ReviewComment {
  id: string;
  session_id: string;
  turn_id?: string;
  file_path: string;
  line_start: number;
  line_end: number;
  body: string;
  status: string;
  sent_queue_id?: string;
  created_by?: string;
  created_at: string;
  updated_at: string;
}

export interface SearchSessionsResponse {
  events: TranscriptEvent[];
  sessions?: SessionSummary[];
}

export interface SendMessageResponse {
  status: string;
  command_id?: string;
  queued_item?: PromptQueueItem;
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
