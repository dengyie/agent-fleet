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
  | "waiting_input"
  | "error"
  | "stopped"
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

export interface AGYQuotaBucket {
  pct: number;
  reset_time?: string;
  description?: string;
}

export interface AGYSlotQuota {
  status: string;
  tier_id?: string;
  tier_name?: string;
  gemini_weekly?: AGYQuotaBucket;
  gemini_5h?: AGYQuotaBucket;
  claude_weekly?: AGYQuotaBucket;
  claude_5h?: AGYQuotaBucket;
  models?: Record<string, string[]>;
  message?: string;
  updated_at?: string;
}

export interface AGYSlotSummary {
  slot: number;
  home_dir?: string;
  gemini_dir?: string;
  rotation_group?: string;
  logged_in: boolean;
  account_hint?: string;
  auth_method?: string;
  has_api_key?: boolean;
  gcp_project?: string;
  gcp_location?: string;
  proxy_configured?: boolean;
  proxy_redacted?: string;
  quota?: AGYSlotQuota;
  last_checked_at: string;
}

export interface AGYPolicySummary {
  auto_quota_probe: boolean;
  quota_probe_interval_minutes: number;
  quota_probe_jitter_seconds: number;
  max_concurrent_active_slots: number;
}

export interface AGYSetSlotConfigRequest {
  slot: number;
  auth_method?: string;
  api_key?: string;
  clear_api_key?: boolean;
  gcp_project?: string;
  gcp_location?: string;
  proxy_url?: string;
  clear_proxy?: boolean;
}

export interface AGYSetPolicyRequest {
  auto_quota_probe?: boolean;
  quota_probe_interval_minutes?: number;
  quota_probe_jitter_seconds?: number;
  max_concurrent_active_slots?: number;
}

export interface EngineQuotaWindow {
  label: string;
  remaining_pct?: number;
  used_pct?: number;
  reset_time?: string;
}

export interface EngineQuotaSummary {
  engine: Engine | string;
  source: string;
  status: string;
  account_hint?: string;
  primary_window?: EngineQuotaWindow;
  secondary_window?: EngineQuotaWindow;
  tokens_24h?: number;
  tokens_7d?: number;
  requests_24h?: number;
  requests_7d?: number;
  cost_7d_usd?: number;
  message?: string;
  updated_at: string;
}

export interface NodeEngineQuotaRecord {
  node_id: string;
  node_name: string;
  status: string;
  engine_quotas?: Record<string, EngineQuotaSummary>;
  agy_slots?: AGYSlotSummary[];
}

export interface GHAuthStatus {
  installed: boolean;
  logged_in: boolean;
  host?: string;
  username?: string;
  error?: string;
  checked_at: string;
}

export interface ProjectRoot {
  name: string;
  path: string;
}

export type CapabilityStatus = "supported" | "partial" | "unsupported" | "unknown";

export interface CapabilityEvidence {
  status: CapabilityStatus;
  source: string;
  reason?: string;
}

export interface EngineCapabilityEntry {
  engine: Engine | string;
  installed: boolean;
  version?: string;
  protocol: string;
  capabilities: Record<string, CapabilityEvidence>;
  checked_at: string;
}

export interface NodeCapabilitiesResponse {
  node_id: string;
  status: "online" | "offline" | string;
  os?: string;
  arch?: string;
  agent_version?: string;
  engines: Record<string, boolean>;
  engine_capabilities: Record<string, EngineCapabilityEntry>;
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
  engine_capabilities?: Record<string, EngineCapabilityEntry>;
  projects: string[];
  project_roots?: ProjectRoot[];
  agy_slots?: AGYSlotSummary[];
  agy_policy?: AGYPolicySummary;
  engine_quotas?: Record<string, EngineQuotaSummary>;
  terminal_broker_enabled?: boolean;
  gh_status?: GHAuthStatus;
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
  question?: boolean;
  plan?: boolean;
  background_tasks?: boolean;
}

export interface SessionSummary {
  id: string;
  node_id?: string;
  source: SessionSource;
  engine: Engine;
  project?: string;
  native_id?: string;
  file_search_available?: boolean;
  client_version?: string | null;
  started_at?: string | null;
  ended_at?: string | null;
  duration_seconds?: number | null;
  capture_quality?: string;
  evidence?: Record<string, string>;
  created_at?: string;
  last_seq?: number;
  account_slot?: number;
  account_slot_explicit?: boolean;
  rotation_group?: string;
  model?: string;
  effort?: string;
  mode?: string;
  title: string;
  status: SessionStatus;
  capabilities: SessionCapabilities;
  use_worktree?: boolean;
  archived?: boolean;
  archived_at?: string | null;
  pinned?: boolean;
  updated_at: string;
}

export interface SessionDirectoryPage {
  sessions: SessionSummary[];
  archived_count?: number;
  has_more: boolean;
  next_cursor: string;
}

export interface TranscriptEvent {
  cursor?: string;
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
  before_cursor?: string;
  live_cursor?: string;
  next_after_cursor?: string;
  earliest_cursor?: string;
  history_gap?: boolean;
  recovery_notice?: string;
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

export interface QuestionOption {
  id: string;
  label: string;
  description?: string;
}

export interface QuestionRequest {
  request_id: string;
  session_id: string;
  node_id?: string;
  turn_id?: string;
  command_id?: string;
  header?: string;
  prompt: string;
  options?: QuestionOption[];
  multi_select?: boolean;
  allow_freeform?: boolean;
  timeout_sec?: number;
  created_at: string;
}

export interface TurnPlanItem {
  id: string;
  label: string;
  status: string;
}

export interface TurnTestSummary {
  command?: string;
  passed: number;
  failed: number;
  skipped: number;
  status: string;
}

export interface TurnSubagentItem {
  id: string;
  name: string;
  role?: string;
  status: string;
  summary?: string;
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
  native_turn_id?: string;
  model?: string;
  account_slot?: number;
  capture_state?: string;
  plan?: TurnPlanItem[];
  plan_json?: unknown;
  test_summary?: TurnTestSummary;
  test_summary_json?: unknown;
  subagents?: TurnSubagentItem[];
  subagents_json?: unknown;
  checkpoint_ref?: string;
  checkpoint_tree?: string;
  checkpoint_state?: string;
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

export interface SessionRuntimeOptions {
  account_slot?: number;
  rotation_group?: string;
  model?: string;
  effort?: string;
  mode?: string;
}

export interface SendMessageResponse {
  status: string;
  operation_id?: string;
  receipt_state?: string;
  queue_item_id?: string;
  command_id?: string;
  queued_item?: PromptQueueItem;
}

export interface SystemInfoResponse {
  version: string;
  commit: string;
  build_date?: string;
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
  runtime?: {
    uptime_seconds: number;
    goroutines: number;
    heap_alloc_bytes: number;
    go_version: string;
    online_nodes: number;
    active_terminals: number;
    sse_subscribers: number;
  };
}

// --- Phase 2: Hub Assistant, Memories, Schedules, Models, Workflows, Artifacts ---

export interface ExecutedToolCall {
  id?: string;
  name: string;
  arguments?: unknown;
  result?: string;
  error?: string;
  duration_ms?: number;
}

export interface AssistantMessage {
  id: string;
  session_id: string;
  role: "user" | "assistant" | "system" | "tool" | string;
  content: string;
  metadata?: {
    provider?: string;
    model?: string;
    tokens_in?: number;
    tokens_out?: number;
    tool_calls?: number;
    thinking?: string;
    [key: string]: unknown;
  };
  tool_calls?: ExecutedToolCall[];
  created_at: string;
}

export interface AssistantChatResult {
  user_message: AssistantMessage;
  assistant_message: AssistantMessage;
  usage: {
    tokens_in: number;
    tokens_out: number;
    tool_calls: number;
  };
}

export interface MemoryRecord {
  id: string;
  scope: string;
  scope_id?: string;
  key: string;
  content: string;
  tags?: string[];
  created_at: string;
  updated_at: string;
}

export type ScheduleAction = "assistant_prompt" | "workflow" | "node_command" | string;

export interface ScheduleRecord {
  id: string;
  name: string;
  cron_expr: string;
  action: ScheduleAction;
  payload?: Record<string, unknown>;
  node_id?: string;
  enabled: boolean;
  last_run_at?: string;
  next_run_at?: string;
  created_at: string;
  updated_at: string;
}

export type ModelProvider = "openai" | "anthropic";

export interface ModelProfile {
  id: string;
  name: string;
  provider: ModelProvider | string;
  base_url: string;
  api_key: string;
  model: string;
  max_tokens: number;
  is_default: boolean;
}

export type WorkflowKind = "task" | "preset" | "dag";

export interface WorkflowJob {
  id: string;
  title: string;
  kind: WorkflowKind | string;
  status: string;
  execution_state: string;
  validation_state: string;
  acceptance_state: string;
  node_id?: string;
  session_id?: string;
  payload?: unknown;
  error?: string;
  created_by?: string;
  created_at: string;
  updated_at: string;
  finished_at?: string;
}

export interface WorkflowStep {
  id: string;
  job_id: string;
  step_index: number;
  step_key?: string;
  name: string;
  status: string;
  node_id?: string;
  engine?: string;
  project?: string;
  prompt?: string;
  depends_on?: string[];
  command_id?: string;
  output?: unknown;
  artifact_ids?: string[];
  error?: string;
  started_at?: string;
  finished_at?: string;
}

export interface WorkflowStepSpec {
  step_key: string;
  name: string;
  node_id?: string;
  engine?: string;
  project?: string;
  prompt: string;
  depends_on?: string[];
}

export interface CreateWorkflowRequest {
  title: string;
  kind: WorkflowKind;
  preset?: string;
  node_id?: string;
  engine?: string;
  project?: string;
  prompt?: string;
  steps?: WorkflowStepSpec[];
}

export interface ArtifactRecord {
  id: string;
  session_id?: string;
  job_id?: string;
  name: string;
  mime_type: string;
  size_bytes: number;
  storage_path: string;
  sha256: string;
  created_at: string;
  expires_at?: string;
}

export interface ArtifactPreviewResponse {
  artifact: ArtifactRecord;
  content: string;
  truncated: boolean;
}

// --- Phase 3: Muse, Service Health & Incidents, Notifications, Komari, MCP, Usage ---

export interface NodeUpgradeResponse {
  ok: boolean;
  command_id: string;
  dispatched: boolean;
  target: string;
  manifest_url: string;
}

export interface MuseAccount {
  id: string;
  name: string;
  provider: string;
  status: string;
  auto_approve: boolean;
  base_url: string;
  updated_at: string;
}

export interface MuseSideChat {
  session_id: string;
  title?: string;
  activity_state?: string;
  activity_at?: string;
  peer_id?: string;
}

export interface MuseBrowserInfo {
  active: boolean;
  status?: string;
  display_status?: string;
  url?: string;
  title?: string;
  screenshot_url?: string;
}

export interface MuseSession {
  session_id: string;
  title: string;
  activity_state: string;
  activity_at?: string;
  updated_at?: string;
  side_chats?: MuseSideChat[];
  browser?: MuseBrowserInfo;
}

export interface MuseApproval {
  approval_id: string;
  session_id?: string;
  message_revision: number;
  status: string;
  tool_name?: string;
  title?: string;
  description?: string;
}

export interface ServiceDimensions {
  host_reachability: string;
  process_state: string;
  application_health: string;
  external_availability: string;
  overall_status: string;
}

export interface ServiceMeta {
  dimensions?: ServiceDimensions;
  http_code?: number;
  latency_ms?: number;
  last_error?: string;
  external_url?: string;
  process_name?: string;
  process_state?: string;
  komari_node?: string;
  checked_at?: string;
}

export interface ServiceRecord {
  id: string;
  node_id: string;
  name: string;
  kind: string;
  target: string;
  status: string;
  meta?: ServiceMeta;
  last_checked_at?: string;
  created_at: string;
  updated_at: string;
}

export interface IncidentRecord {
  id: string;
  service_id?: string;
  node_id?: string;
  severity: string;
  title: string;
  summary?: string;
  status: string;
  opened_at: string;
  resolved_at?: string;
}

export interface NotificationSettings {
  telegram_bot_token: string;
  telegram_chat_id: string;
  webhook_url: string;
  notify_on_incident: boolean;
  notify_on_resolve: boolean;
  notify_on_node_offline: boolean;
  notify_on_approval?: boolean;
  notify_on_workflow?: boolean;
}

export interface KomariConfig {
  enabled: boolean;
  base_url: string;
  api_token: string;
}

export interface KomariNode {
  uuid?: string;
  name: string;
  region?: string;
  os?: string;
  online: boolean;
  cpu_usage?: number;
  mem_used_bytes?: number;
  mem_total_bytes?: number;
  updated_at?: string;
}

export interface KomariSummary {
  enabled: boolean;
  total_nodes: number;
  online_nodes: number;
  nodes: KomariNode[];
  fetched_at?: string;
}

export interface MCPConnector {
  id: string;
  name: string;
  url: string;
  headers?: Record<string, string>;
  enabled: boolean;
  last_status?: string;
  last_tools_count: number;
  last_checked_at?: string;
}

export interface UsageBucket {
  key: string;
  requests: number;
  tokens_in: number;
  tokens_out: number;
  cost_usd: number;
}

export interface UsageSummaryReport {
  days: number;
  total_requests: number;
  total_tokens_in: number;
  total_tokens_out: number;
  total_cost_usd: number;
  by_date: UsageBucket[];
  by_node: UsageBucket[];
  by_provider: UsageBucket[];
  by_model: UsageBucket[];
}

export interface UsageSummaryResponse {
  summary: UsageSummaryReport;
  node_engine_quotas?: NodeEngineQuotaRecord[];
}

export interface APIKeyInfo {
  id: string;
  user_id: string;
  name: string;
  prefix: string;
  scopes: string[];
  last_used_at?: string;
  created_at: string;
  revoked_at?: string;
}

export interface AGYLoginEvent {
  node_id?: string;
  slot: number;
  session_token: string;
  event: "url" | "completed" | "error" | "cancelled" | string;
  mode?: "code" | "loopback" | string;
  url?: string;
  email?: string;
  expires_in?: number;
  message?: string;
  agy_slots?: AGYSlotSummary[];
}

export interface CommandUpdateEvent {
  command_id: string;
  session_id?: string;
  node_id?: string;
  status: string;
  reason?: string;
  error_code?: string;
  message?: string;
  output?: unknown;
}

export interface CommandStatusResponse {
  id: string;
  node_id: string;
  session_id?: string;
  action: string;
  status: string;
  error_code?: string;
  message?: string;
  output?: unknown;
}

// --- Wave 3: Approvals, Remote FS, Workflow Step Logs, Muse History, Provider Accounts ---

export interface PendingApproval {
  request_id: string;
  session_id: string;
  node_id?: string;
  tool_name: string;
  tool?: string;
  command?: string;
  summary?: string;
  risk_level?: "low" | "medium" | "high" | string;
  input?: unknown;
  args?: unknown;
  created_at: string;
}

export interface FSEntry {
  name: string;
  path: string;
  is_dir: boolean;
  size: number;
  modified_at?: string;
}

export interface FSRoot {
  name: string;
  path: string;
  kind: string;
}

export interface FSListDirResponse {
  path: string;
  parent?: string;
  roots: FSRoot[];
  entries: FSEntry[];
  truncated?: boolean;
}

export interface FSSearchFilesResponse {
  files: string[];
  truncated?: boolean;
}

export interface WorkflowStepLog {
  job_id: string;
  step_id: string;
  step_key?: string;
  command_id?: string;
  seq: number;
  stream: "stdout" | "stderr" | "assistant" | "tool" | "info" | string;
  text: string;
  emitted_at: string;
}

export interface MuseHistoryMessage {
  seq: number;
  role: string;
  text: string;
  status?: string;
  timestamp?: string;
  cards?: Record<string, unknown>[];
}

export interface MuseHistoryPage {
  messages: MuseHistoryMessage[];
  has_more: boolean;
  before_seq?: number;
}

export interface ProviderAccountRecord {
  id: string;
  provider: string;
  label: string;
  slot: number;
  metadata?: Record<string, unknown> | unknown;
  status: string;
  created_at: string;
  updated_at: string;
}

// --- Wave 4: Git Workbench, Checkpoint Revert & Interactive Terminal Broker ---

export interface GitFileChange {
  path: string;
  status: string;
}

export interface GitCommitInfo {
  sha: string;
  short_sha: string;
  subject: string;
  author?: string;
  committed_at?: string;
}

export interface GitBackupRef {
  ref: string;
  short_commit: string;
  created_at?: string;
}

export interface GitStatusResponse {
  is_git_repo: boolean;
  branch?: string;
  head_sha?: string;
  detached?: boolean;
  ahead?: number;
  behind?: number;
  staged?: GitFileChange[];
  unstaged?: GitFileChange[];
  untracked?: string[];
  recent_commits?: GitCommitInfo[];
  safety_backups?: GitBackupRef[];
  remote_names?: string[];
  branches?: string[];
}

export interface GitCheckoutResponse {
  branch: string;
  head_sha: string;
}

export interface GitCommitResponse {
  commit_sha: string;
  short_sha: string;
  branch: string;
  message: string;
}

export interface GitPushResponse {
  remote: string;
  branch: string;
  output?: string;
}

export interface GitRevertResponse {
  reverted_to_ref: string;
  safety_backup_ref?: string;
  restored_count?: number;
}

export interface TerminalOpenResponse {
  terminal_id: string;
  node_id?: string;
  session_id?: string;
  operator_id?: string;
  cwd_label?: string;
  cols: number;
  rows: number;
  shell?: string;
  pty_mode?: string;
  created_at?: string;
}

export interface TerminalSnapshotResponse {
  terminal_id: string;
  session_id?: string;
  data_b64?: string;
  seq: number;
  cols: number;
  rows: number;
  running: boolean;
  exit_code?: number;
}

export interface TerminalOutputEvent {
  terminal_id: string;
  session_id?: string;
  node_id?: string;
  seq: number;
  data_b64: string;
}

export interface TerminalExitEvent {
  terminal_id: string;
  session_id?: string;
  node_id?: string;
  exit_code: number;
  reason?: string;
}

export interface AuditLogEntry {
  id: number;
  actor_id?: string;
  actor_name?: string;
  action: string;
  target_type?: string;
  target_id?: string;
  detail?: Record<string, unknown> | unknown;
  remote_addr?: string;
  created_at: string;
}

export interface AuditLogListResponse {
  entries: AuditLogEntry[];
  total: number;
  limit: number;
  offset: number;
  has_more: boolean;
  facets?: {
    actions: string[];
    target_types: string[];
    actors: string[];
  };
}
