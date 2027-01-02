package protocol

import (
	"encoding/json"
	"time"
)

type Engine string

const (
	EngineClaudeCode Engine = "claude_code"
	EngineCodex      Engine = "codex"
	EngineZCode      Engine = "zcode"
	EngineHermes     Engine = "hermes"
	EngineAGY        Engine = "agy"
	EnginePi         Engine = "pi"
	EngineGeneric    Engine = "generic"
)

type SessionSource string

const (
	SourceAssistant   SessionSource = "assistant"
	SourceNativeAgent SessionSource = "native_agent"
	SourceMuse        SessionSource = "muse"
)

type SessionStatus string

const (
	StatusIdle            SessionStatus = "idle"
	StatusRunning         SessionStatus = "running"
	StatusWaitingApproval SessionStatus = "waiting_approval"
	StatusWaitingInput    SessionStatus = "waiting_input"
	StatusError           SessionStatus = "error"
	StatusStopped         SessionStatus = "stopped"
	StatusArchived        SessionStatus = "archived"
)

// IsValidSessionStatus reports whether st is one of the canonical active/terminal session statuses.
func IsValidSessionStatus(st SessionStatus) bool {
	switch st {
	case StatusRunning, StatusIdle, StatusWaitingApproval, StatusWaitingInput, StatusError, StatusStopped:
		return true
	default:
		return false
	}
}

// NormalizeSessionStatus maps transient engine statuses (e.g. "completed" -> StatusIdle)
// and rejects ephemeral/unknown statuses such as "rotating" or "queued".
func NormalizeSessionStatus(st SessionStatus) (SessionStatus, bool) {
	if st == "completed" {
		return StatusIdle, true
	}
	if IsValidSessionStatus(st) {
		return st, true
	}
	return "", false
}

type SessionCapabilities struct {
	Send            bool `json:"send"`
	Queue           bool `json:"queue"`
	Steer           bool `json:"steer"`
	Stop            bool `json:"stop"`
	Approve         bool `json:"approve"`
	DiffReview      bool `json:"diff_review"`
	ReadOnly        bool `json:"read_only"`
	Question        bool `json:"question,omitempty"`
	Plan            bool `json:"plan,omitempty"`
	BackgroundTasks bool `json:"background_tasks,omitempty"`
}

type CapabilityStatus string

const (
	CapSupported   CapabilityStatus = "supported"
	CapPartial     CapabilityStatus = "partial"
	CapUnsupported CapabilityStatus = "unsupported"
	CapUnknown     CapabilityStatus = "unknown"
)

type CapabilityEvidence struct {
	Status CapabilityStatus `json:"status"`
	Source string           `json:"source"`
	Reason string           `json:"reason,omitempty"`
}

type EngineCapabilityEntry struct {
	Engine       Engine                        `json:"engine"`
	Installed    bool                          `json:"installed"`
	Version      string                        `json:"version,omitempty"`
	Protocol     string                        `json:"protocol"`
	Capabilities map[string]CapabilityEvidence `json:"capabilities"`
	CheckedAt    time.Time                     `json:"checked_at"`
}

type ProjectRef struct {
	Name string `json:"name"`
	Path string `json:"path,omitempty"`
}

type ProjectRoot struct {
	Name string `json:"name"`
	Path string `json:"path"`
}

type NodeProjectsUpdateArgs struct {
	Projects []ProjectRoot `json:"projects"`
}

type NodeTelemetry struct {
	OS                    string                           `json:"os"`
	Arch                  string                           `json:"arch"`
	Hostname              string                           `json:"hostname"`
	CPUCores              int                              `json:"cpu_cores"`
	MemTotalBytes         uint64                           `json:"mem_total_bytes"`
	MemUsedBytes          uint64                           `json:"mem_used_bytes"`
	DiskTotalBytes        uint64                           `json:"disk_total_bytes"`
	DiskUsedBytes         uint64                           `json:"disk_used_bytes"`
	Engines               map[Engine]bool                  `json:"engines"`
	EngineCapabilities    map[Engine]EngineCapabilityEntry `json:"engine_capabilities,omitempty"`
	Projects              []string                         `json:"projects"`
	ProjectRoots          []ProjectRoot                    `json:"project_roots,omitempty"`
	AGYSlots              []AGYSlotSummary                 `json:"agy_slots,omitempty"`
	AGYPolicy             *AGYPolicySummary                `json:"agy_policy,omitempty"`
	EngineQuotas          map[Engine]EngineQuotaSummary    `json:"engine_quotas,omitempty"`
	TerminalBrokerEnabled bool                             `json:"terminal_broker_enabled,omitempty"`
	GHStatus              *GHAuthStatus                    `json:"gh_status,omitempty"`
	AgentVersion          string                           `json:"agent_version"`
	UptimeSeconds         int64                            `json:"uptime_seconds"`
	CollectedAt           time.Time                        `json:"collected_at"`
}

type SessionSummary struct {
	ID           string              `json:"id"`
	NodeID       string              `json:"node_id,omitempty"`
	Source       SessionSource       `json:"source"`
	Engine       Engine              `json:"engine"`
	Project      string              `json:"project,omitempty"`
	NativeID     string              `json:"native_id,omitempty"`
	AccountSlot  int                 `json:"account_slot,omitempty"`
	Title        string              `json:"title"`
	Status       SessionStatus       `json:"status"`
	Capabilities SessionCapabilities `json:"capabilities"`
	UseWorktree  bool                `json:"use_worktree,omitempty"`
	Archived     bool                `json:"archived,omitempty"`
	ArchivedAt   *time.Time          `json:"archived_at,omitempty"`
	UpdatedAt    time.Time           `json:"updated_at"`
}

type TranscriptEvent struct {
	EventID      string          `json:"event_id"`
	SessionID    string          `json:"session_id"`
	Seq          int64           `json:"seq"`
	Kind         string          `json:"kind"` // user_message, assistant_message, assistant_delta, thinking, tool_call, tool_result, status, error
	Payload      json.RawMessage `json:"payload"`
	EmittedAt    time.Time       `json:"emitted_at"`
	HubCursor    int64           `json:"-"`
	IngestionKey string          `json:"-"`
	CaptureClass string          `json:"-"`
	Cursor       string          `json:"cursor,omitempty"`
}

type CommandPayload struct {
	CommandID string          `json:"command_id"`
	NodeID    string          `json:"node_id"`
	SessionID string          `json:"session_id,omitempty"`
	Action    string          `json:"action"` // ping, echo, session.start, session.send, session.stop, ...
	Args      json.RawMessage `json:"args,omitempty"`
	Nonce     string          `json:"nonce"`
	IssuedAt  time.Time       `json:"issued_at"`
	ExpiresAt time.Time       `json:"expires_at"`
}

type SignedCommand struct {
	Payload   CommandPayload `json:"payload"`
	Signature string         `json:"signature"` // base64 Ed25519 signature over canonical payload JSON
}

type CommandAck struct {
	CommandID string    `json:"command_id"`
	Status    string    `json:"status"` // accepted, rejected
	Reason    string    `json:"reason,omitempty"`
	At        time.Time `json:"at"`
}

type CommandResult struct {
	CommandID  string          `json:"command_id"`
	SessionID  string          `json:"session_id,omitempty"`
	Status     string          `json:"status"` // succeeded, failed, cancelled, rejected
	ErrorCode  string          `json:"error_code,omitempty"`
	Message    string          `json:"message,omitempty"`
	Output     json.RawMessage `json:"output,omitempty"`
	FinishedAt time.Time       `json:"finished_at"`
}

type EnrollRequest struct {
	Token     string   `json:"token"`
	NodeName  string   `json:"node_name"`
	PublicKey string   `json:"public_key"` // base64 Ed25519 public key
	OS        string   `json:"os"`
	Arch      string   `json:"arch"`
	Projects  []string `json:"projects,omitempty"`
}

type EnrollResponse struct {
	NodeID       string `json:"node_id"`
	NodeName     string `json:"node_name"`
	HubPublicKey string `json:"hub_public_key"` // base64 Ed25519 public key
}

type ReadHistoryRequest struct {
	SessionID          string `json:"session_id"`
	NativeID           string `json:"native_id,omitempty"`
	BeforeEventID      string `json:"before_event_id,omitempty"`
	SourceBeforeCursor string `json:"source_before_cursor,omitempty"`
	Engine             Engine `json:"engine"`
	AccountSlot        int    `json:"account_slot,omitempty"`
	Project            string `json:"project,omitempty"`
	WorkDir            string `json:"work_dir,omitempty"`
	BeforeSeq          int64  `json:"before_seq,omitempty"`
	Limit              int    `json:"limit"`
}

const (
	HistoryQualityComplete    = "complete"
	HistoryQualityExact       = "exact"
	HistoryQualityPartial     = "partial"
	HistoryQualityUnavailable = "unavailable"
	HistoryQualityUnsupported = "unsupported"
)

type ReadHistoryResponse struct {
	SessionID        string            `json:"session_id"`
	Events           []TranscriptEvent `json:"events"`
	HasMore          bool              `json:"has_more"`
	NextSourceCursor string            `json:"next_source_cursor,omitempty"`
	HistoryQuality   string            `json:"history_quality,omitempty"` // one of HistoryQuality*; unknown values are treated as partial
	Error            string            `json:"error,omitempty"`
}

type SessionStartArgs struct {
	SessionID                  string `json:"session_id,omitempty"`
	NativeID                   string `json:"native_id,omitempty"`
	Engine                     Engine `json:"engine"`
	Project                    string `json:"project,omitempty"`
	WorkDir                    string `json:"work_dir,omitempty"`
	Prompt                     string `json:"prompt"`
	UseWorktree                bool   `json:"use_worktree,omitempty"`
	AccountSlot                int    `json:"account_slot,omitempty"`
	AccountSlotExplicit        bool   `json:"account_slot_explicit,omitempty"`
	RotationGroup              string `json:"rotation_group,omitempty"`
	Model                      string `json:"model,omitempty"`
	Effort                     string `json:"effort,omitempty"`
	Mode                       string `json:"mode,omitempty"`
	StartSeq                   int64  `json:"start_seq,omitempty"`
	EnableBidirectionalControl bool   `json:"enable_bidirectional_control,omitempty"`
}

type SessionSendArgs struct {
	SessionID                  string `json:"session_id"`
	NativeID                   string `json:"native_id,omitempty"`
	Engine                     Engine `json:"engine"`
	Project                    string `json:"project,omitempty"`
	Text                       string `json:"text"`
	Prompt                     string `json:"prompt,omitempty"` // legacy session.send alias
	AccountSlot                int    `json:"account_slot,omitempty"`
	AccountSlotExplicit        bool   `json:"account_slot_explicit,omitempty"`
	RotationGroup              string `json:"rotation_group,omitempty"`
	Model                      string `json:"model,omitempty"`
	Effort                     string `json:"effort,omitempty"`
	Mode                       string `json:"mode,omitempty"`
	WorkDir                    string `json:"work_dir,omitempty"`
	StartSeq                   int64  `json:"start_seq,omitempty"`
	EnableBidirectionalControl bool   `json:"enable_bidirectional_control,omitempty"`
}

type SessionStopArgs struct {
	SessionID string `json:"session_id"`
	NativeID  string `json:"native_id,omitempty"`
	Engine    Engine `json:"engine"`
}

type ApprovalDecisionArgs struct {
	SessionID string `json:"session_id"`
	RequestID string `json:"request_id"`
	Approved  bool   `json:"approved"`
	Reason    string `json:"reason,omitempty"`
}

type QuestionOption struct {
	ID          string `json:"id"`
	Label       string `json:"label"`
	Description string `json:"description,omitempty"`
}

type QuestionRequestPayload struct {
	Delivery      string           `json:"delivery,omitempty"` // native_permission is a choice answer, never a prompt
	RequestID     string           `json:"request_id"`
	SessionID     string           `json:"session_id"`
	NodeID        string           `json:"node_id,omitempty"`
	TurnID        string           `json:"turn_id,omitempty"`
	CommandID     string           `json:"command_id,omitempty"`
	Header        string           `json:"header,omitempty"`
	Prompt        string           `json:"prompt"`
	Options       []QuestionOption `json:"options,omitempty"`
	MultiSelect   bool             `json:"multi_select,omitempty"`
	AllowFreeform bool             `json:"allow_freeform,omitempty"`
	TimeoutSec    int              `json:"timeout_sec,omitempty"`
	CreatedAt     time.Time        `json:"created_at"`
}

type QuestionAnswerArgs struct {
	CommandID         string   `json:"command_id,omitempty"` // originating turn, set by Hub from pending native request
	SessionID         string   `json:"session_id"`
	RequestID         string   `json:"request_id"`
	Answer            string   `json:"answer,omitempty"`
	SelectedOptionIDs []string `json:"selected_option_ids,omitempty"`
	Dismissed         bool     `json:"dismissed,omitempty"`
}

type SessionSteerArgs struct {
	SessionID string `json:"session_id"`
	CommandID string `json:"command_id,omitempty"`
	Text      string `json:"text"`
	Mode      string `json:"mode,omitempty"`
}

// SessionMetadataEvidence records only observed provenance, never authority to control.
type SessionMetadataEvidence struct {
	Title         string `json:"title"`
	Project       string `json:"project"`
	Model         string `json:"model"`
	Mode          string `json:"mode"`
	Effort        string `json:"effort"`
	AccountSlot   string `json:"account_slot"`
	RotationGroup string `json:"rotation_group"`
	ClientVersion string `json:"client_version"`
	StartedAt     string `json:"started_at"`
	EndedAt       string `json:"ended_at"`
	Duration      string `json:"duration"`
	Capabilities  string `json:"capabilities"`
	UpdatedAt     string `json:"updated_at"`
}

// NormalizeSessionMetadataEvidence bounds untrusted provenance to the public vocabulary.
func NormalizeSessionMetadataEvidence(e SessionMetadataEvidence) SessionMetadataEvidence {
	for _, field := range []*string{&e.Title, &e.Project, &e.Model, &e.Mode, &e.Effort, &e.AccountSlot, &e.RotationGroup, &e.ClientVersion, &e.StartedAt, &e.EndedAt, &e.Duration, &e.Capabilities, &e.UpdatedAt} {
		switch *field {
		case "native_metadata", "native_transcript", "protocol_negotiation", "hub_observed", "computed_from_observed_timestamps", "unavailable", "unsupported", "unknown":
		default:
			*field = "unknown"
		}
	}
	return e
}

type SessionSyncEntry struct {
	Effort        string                  `json:"effort,omitempty"`
	RotationGroup string                  `json:"rotation_group,omitempty"`
	ClientVersion string                  `json:"client_version,omitempty"`
	StartedAt     *time.Time              `json:"started_at,omitempty"`
	EndedAt       *time.Time              `json:"ended_at,omitempty"`
	Evidence      SessionMetadataEvidence `json:"evidence"`

	NativeID       string              `json:"native_id"`
	Engine         Engine              `json:"engine"`
	Project        string              `json:"project,omitempty"`
	Title          string              `json:"title"`
	Status         SessionStatus       `json:"status"`
	AccountSlot    int                 `json:"account_slot,omitempty"`
	Model          string              `json:"model,omitempty"`
	Mode           string              `json:"mode,omitempty"`
	CaptureQuality string              `json:"capture_quality,omitempty"`
	WorkDir        string              `json:"work_dir,omitempty"`
	Capabilities   SessionCapabilities `json:"capabilities"`
	UpdatedAt      time.Time           `json:"updated_at"`
	RecentEvents   []TranscriptEvent   `json:"recent_events,omitempty"`
	Sanitized      bool                `json:"-"`
	CachedHash     string              `json:"-"`
}

type AGYQuotaBucket struct {
	Pct         int    `json:"pct"`
	ResetTime   string `json:"reset_time,omitempty"`
	Description string `json:"description,omitempty"`
}

type AGYSlotQuota struct {
	Status       string              `json:"status"`
	TierID       string              `json:"tier_id,omitempty"`
	TierName     string              `json:"tier_name,omitempty"`
	GeminiWeekly *AGYQuotaBucket     `json:"gemini_weekly,omitempty"`
	Gemini5h     *AGYQuotaBucket     `json:"gemini_5h,omitempty"`
	ClaudeWeekly *AGYQuotaBucket     `json:"claude_weekly,omitempty"`
	Claude5h     *AGYQuotaBucket     `json:"claude_5h,omitempty"`
	Models       map[string][]string `json:"models,omitempty"`
	Message      string              `json:"message,omitempty"`
	UpdatedAt    time.Time           `json:"updated_at,omitempty"`
}

type AGYRefreshQuotaArgs struct {
	Slot         int  `json:"slot,omitempty"`
	SlotExplicit bool `json:"slot_explicit,omitempty"`
}

type AGYSetGroupArgs struct {
	Slot  int    `json:"slot"`
	Group string `json:"group"`
}

type AGYLoginStartArgs struct {
	Slot         int    `json:"slot"`
	SessionToken string `json:"session_token"`
}

type AGYLoginRespondArgs struct {
	Slot         int    `json:"slot"`
	SessionToken string `json:"session_token"`
	Response     string `json:"response"`
}

type AGYLoginCancelArgs struct {
	Slot         int    `json:"slot"`
	SessionToken string `json:"session_token"`
}

type AGYLogoutArgs struct {
	Slot int `json:"slot"`
}

type AGYPolicySummary struct {
	AutoQuotaProbe            bool `json:"auto_quota_probe"`
	QuotaProbeIntervalMinutes int  `json:"quota_probe_interval_minutes"`
	QuotaProbeJitterSeconds   int  `json:"quota_probe_jitter_seconds"`
	MaxConcurrentActiveSlots  int  `json:"max_concurrent_active_slots"`
}

type AGYSetSlotConfigArgs struct {
	Slot        int    `json:"slot"`
	AuthMethod  string `json:"auth_method,omitempty"`
	APIKey      string `json:"api_key,omitempty"`
	ClearAPIKey bool   `json:"clear_api_key,omitempty"`
	GCPProject  string `json:"gcp_project,omitempty"`
	GCPLocation string `json:"gcp_location,omitempty"`
	ProxyURL    string `json:"proxy_url,omitempty"`
	ClearProxy  bool   `json:"clear_proxy,omitempty"`
}

type AGYSetPolicyArgs struct {
	AutoQuotaProbe            *bool `json:"auto_quota_probe,omitempty"`
	QuotaProbeIntervalMinutes *int  `json:"quota_probe_interval_minutes,omitempty"`
	QuotaProbeJitterSeconds   *int  `json:"quota_probe_jitter_seconds,omitempty"`
	MaxConcurrentActiveSlots  *int  `json:"max_concurrent_active_slots,omitempty"`
}

type EngineQuotaWindow struct {
	Label        string `json:"label"`
	RemainingPct *int   `json:"remaining_pct,omitempty"`
	UsedPct      *int   `json:"used_pct,omitempty"`
	ResetTime    string `json:"reset_time,omitempty"`
}

type EngineQuotaSummary struct {
	Engine          Engine             `json:"engine"`
	Source          string             `json:"source"`
	Status          string             `json:"status"`
	AccountHint     string             `json:"account_hint,omitempty"`
	PrimaryWindow   *EngineQuotaWindow `json:"primary_window,omitempty"`
	SecondaryWindow *EngineQuotaWindow `json:"secondary_window,omitempty"`
	Tokens24h       int64              `json:"tokens_24h,omitempty"`
	Tokens7d        int64              `json:"tokens_7d,omitempty"`
	Requests24h     int                `json:"requests_24h,omitempty"`
	Requests7d      int                `json:"requests_7d,omitempty"`
	Cost7dUSD       float64            `json:"cost_7d_usd,omitempty"`
	Message         string             `json:"message,omitempty"`
	UpdatedAt       time.Time          `json:"updated_at"`
}

type AGYLoginEventPayload struct {
	NodeID       string           `json:"node_id,omitempty"`
	Slot         int              `json:"slot"`
	SessionToken string           `json:"session_token"`
	Event        string           `json:"event"`          // url | completed | error | cancelled
	Mode         string           `json:"mode,omitempty"` // code | loopback
	URL          string           `json:"url,omitempty"`
	Email        string           `json:"email,omitempty"`
	ExpiresIn    int              `json:"expires_in,omitempty"`
	Message      string           `json:"message,omitempty"`
	AGYSlots     []AGYSlotSummary `json:"agy_slots,omitempty"`
}

type WorkflowCancelStepArgs struct {
	CommandID string `json:"command_id"`
	JobID     string `json:"job_id,omitempty"`
	StepID    string `json:"step_id,omitempty"`
}

type WorkflowStepLogPayload struct {
	JobID     string    `json:"job_id"`
	StepID    string    `json:"step_id"`
	StepKey   string    `json:"step_key,omitempty"`
	CommandID string    `json:"command_id,omitempty"`
	Seq       int64     `json:"seq"`
	Stream    string    `json:"stream"` // stdout|stderr|assistant|tool|info
	Text      string    `json:"text"`
	EmittedAt time.Time `json:"emitted_at"`
}

type AGYSlotSummary struct {
	Slot            int           `json:"slot"`
	HomeDir         string        `json:"home_dir,omitempty"`
	GeminiDir       string        `json:"gemini_dir,omitempty"`
	RotationGroup   string        `json:"rotation_group,omitempty"`
	LoggedIn        bool          `json:"logged_in"`
	AccountHint     string        `json:"account_hint,omitempty"`
	AuthMethod      string        `json:"auth_method,omitempty"`
	HasAPIKey       bool          `json:"has_api_key,omitempty"`
	GCPProject      string        `json:"gcp_project,omitempty"`
	GCPLocation     string        `json:"gcp_location,omitempty"`
	ProxyConfigured bool          `json:"proxy_configured,omitempty"`
	ProxyRedacted   string        `json:"proxy_redacted,omitempty"`
	Quota           *AGYSlotQuota `json:"quota,omitempty"`
	LastCheckedAt   time.Time     `json:"last_checked_at"`
}

type GHAuthStatus struct {
	Installed bool      `json:"installed"`
	LoggedIn  bool      `json:"logged_in"`
	Host      string    `json:"host,omitempty"`
	Username  string    `json:"username,omitempty"`
	Error     string    `json:"error,omitempty"`
	CheckedAt time.Time `json:"checked_at"`
}

type SessionSyncPayload struct {
	NodeID   string             `json:"node_id"`
	Sessions []SessionSyncEntry `json:"sessions"`
	AGYSlots []AGYSlotSummary   `json:"agy_slots,omitempty"`
}

type DiffFileStat struct {
	Path      string `json:"path"`
	Additions int    `json:"additions"`
	Deletions int    `json:"deletions"`
	Status    string `json:"status,omitempty"`
}

type TurnPlanItem struct {
	ID     string `json:"id"`
	Label  string `json:"label"`
	Status string `json:"status"`
}

type TurnTestSummary struct {
	Command string `json:"command,omitempty"`
	Passed  int    `json:"passed"`
	Failed  int    `json:"failed"`
	Skipped int    `json:"skipped"`
	Status  string `json:"status"`
}

type TurnSubagentItem struct {
	ID      string `json:"id"`
	Name    string `json:"name"`
	Role    string `json:"role,omitempty"`
	Status  string `json:"status"`
	Summary string `json:"summary,omitempty"`
}

type TurnDiffPayload struct {
	TurnID          string             `json:"turn_id"`
	NativeTurnID    string             `json:"native_turn_id,omitempty"`
	SessionID       string             `json:"session_id"`
	CommandID       string             `json:"command_id,omitempty"`
	TurnIndex       int                `json:"turn_index"`
	Status          string             `json:"status"`
	CaptureState    string             `json:"capture_state,omitempty"`
	Summary         string             `json:"summary,omitempty"`
	Files           []DiffFileStat     `json:"files,omitempty"`
	DiffPatch       string             `json:"diff_patch,omitempty"`
	TokensIn        int64              `json:"tokens_in,omitempty"`
	TokensOut       int64              `json:"tokens_out,omitempty"`
	CostUSD         float64            `json:"cost_usd,omitempty"`
	Model           string             `json:"model,omitempty"`
	AccountSlot     int                `json:"account_slot,omitempty"`
	Plan            []TurnPlanItem     `json:"plan,omitempty"`
	TestSummary     *TurnTestSummary   `json:"test_summary,omitempty"`
	Subagents       []TurnSubagentItem `json:"subagents,omitempty"`
	CheckpointRef   string             `json:"checkpoint_ref,omitempty"`
	CheckpointTree  string             `json:"checkpoint_tree,omitempty"`
	CheckpointState string             `json:"checkpoint_state,omitempty"`
	CreatedAt       time.Time          `json:"created_at"`
}

// TurnResultPayload aliases TurnDiffPayload for FrameTurnResult consumers.
type TurnResultPayload = TurnDiffPayload

type ApprovalRequestPayload struct {
	RequestID string          `json:"request_id"`
	SessionID string          `json:"session_id"`
	NodeID    string          `json:"node_id,omitempty"`
	ToolName  string          `json:"tool_name"`
	Tool      string          `json:"tool,omitempty"`
	Command   string          `json:"command,omitempty"`
	Summary   string          `json:"summary,omitempty"`
	RiskLevel string          `json:"risk_level,omitempty"` // low|medium|high
	Input     json.RawMessage `json:"input,omitempty"`
	Args      json.RawMessage `json:"args,omitempty"`
	CreatedAt time.Time       `json:"created_at"`
}

type FSListDirRequest struct {
	Path         string `json:"path,omitempty"`
	IncludeFiles bool   `json:"include_files,omitempty"`
	Limit        int    `json:"limit,omitempty"`
}

type FSEntry struct {
	Name       string    `json:"name"`
	Path       string    `json:"path"`
	IsDir      bool      `json:"is_dir"`
	Size       int64     `json:"size"`
	ModifiedAt time.Time `json:"modified_at,omitempty"`
}

type FSRoot struct {
	Name string `json:"name"`
	Path string `json:"path"`
	Kind string `json:"kind"`
}

type FSListDirResponse struct {
	Path      string    `json:"path"`
	Parent    string    `json:"parent,omitempty"`
	Roots     []FSRoot  `json:"roots"`
	Entries   []FSEntry `json:"entries"`
	Truncated bool      `json:"truncated,omitempty"`
}

type FSSearchFilesRequest struct {
	WorkDir string `json:"work_dir,omitempty"`
	Query   string `json:"query,omitempty"`
	Limit   int    `json:"limit,omitempty"`
}

type FSSearchFilesResponse struct {
	WorkDir   string   `json:"work_dir"`
	Files     []string `json:"files"`
	Truncated bool     `json:"truncated,omitempty"`
}

type ReleaseManifest struct {
	Version     string    `json:"version"`
	Target      string    `json:"target"`
	SHA256      string    `json:"sha256"`
	DownloadURL string    `json:"download_url"`
	Signature   string    `json:"signature,omitempty"`
	SignatureV2 string    `json:"signature_v2,omitempty"`
	SizeBytes   int64     `json:"size_bytes"`
	PublishedAt time.Time `json:"published_at"`
}

type GitFileChange struct {
	Path   string `json:"path"`
	Status string `json:"status"`
}

type GitCommitInfo struct {
	SHA         string `json:"sha"`
	ShortSHA    string `json:"short_sha"`
	Subject     string `json:"subject"`
	Author      string `json:"author,omitempty"`
	CommittedAt string `json:"committed_at,omitempty"`
}

type GitBackupRef struct {
	Ref         string `json:"ref"`
	ShortCommit string `json:"short_commit"`
	CreatedAt   string `json:"created_at,omitempty"`
}

type GitStatusRequest struct {
	SessionID string `json:"session_id,omitempty"`
	WorkDir   string `json:"work_dir,omitempty"`
}

type GitStatusResponse struct {
	IsGitRepo     bool            `json:"is_git_repo"`
	Branch        string          `json:"branch,omitempty"`
	HeadSHA       string          `json:"head_sha,omitempty"`
	Detached      bool            `json:"detached,omitempty"`
	Ahead         int             `json:"ahead,omitempty"`
	Behind        int             `json:"behind,omitempty"`
	Staged        []GitFileChange `json:"staged,omitempty"`
	Unstaged      []GitFileChange `json:"unstaged,omitempty"`
	Untracked     []string        `json:"untracked,omitempty"`
	RecentCommits []GitCommitInfo `json:"recent_commits,omitempty"`
	SafetyBackups []GitBackupRef  `json:"safety_backups,omitempty"`
	RemoteNames   []string        `json:"remote_names,omitempty"`
	Branches      []string        `json:"branches,omitempty"`
}

type GitCheckoutRequest struct {
	SessionID string `json:"session_id,omitempty"`
	WorkDir   string `json:"work_dir,omitempty"`
	Branch    string `json:"branch"`
	Create    bool   `json:"create,omitempty"`
}

type GitCheckoutResponse struct {
	Branch  string `json:"branch"`
	HeadSHA string `json:"head_sha"`
}

type GitCommitRequest struct {
	SessionID string   `json:"session_id,omitempty"`
	WorkDir   string   `json:"work_dir,omitempty"`
	Message   string   `json:"message"`
	Files     []string `json:"files,omitempty"`
}

type GitCommitResponse struct {
	CommitSHA string `json:"commit_sha"`
	ShortSHA  string `json:"short_sha"`
	Branch    string `json:"branch"`
	Message   string `json:"message"`
}

type GitPushRequest struct {
	SessionID      string `json:"session_id,omitempty"`
	WorkDir        string `json:"work_dir,omitempty"`
	Remote         string `json:"remote,omitempty"`
	Branch         string `json:"branch,omitempty"`
	ExpectedBranch string `json:"expected_branch,omitempty"`
	ConfirmPush    bool   `json:"confirm_push"`
}

type GitPushResponse struct {
	Remote string `json:"remote"`
	Branch string `json:"branch"`
	Output string `json:"output,omitempty"`
}

type GitRevertRequest struct {
	SessionID     string `json:"session_id,omitempty"`
	WorkDir       string `json:"work_dir,omitempty"`
	TargetRef     string `json:"target_ref"`
	ConfirmRevert bool   `json:"confirm_revert"`
}

type GitRevertResponse struct {
	RevertedToRef   string `json:"reverted_to_ref"`
	SafetyBackupRef string `json:"safety_backup_ref,omitempty"`
	RestoredCount   int    `json:"restored_count,omitempty"`
}

type WorktreeCleanupRequest struct {
	SessionID string `json:"session_id"`
	Project   string `json:"project,omitempty"`
	WorkDir   string `json:"work_dir,omitempty"`
	Force     bool   `json:"force,omitempty"`
}

type WorktreeCleanupResponse struct {
	Removed       bool   `json:"removed"`
	AlreadyGone   bool   `json:"already_gone,omitempty"`
	Dirty         bool   `json:"dirty,omitempty"`
	BranchDeleted bool   `json:"branch_deleted,omitempty"`
	Message       string `json:"message,omitempty"`
}

type TerminalOpenRequest struct {
	TerminalID string `json:"terminal_id,omitempty"`
	SessionID  string `json:"session_id,omitempty"`
	WorkDir    string `json:"work_dir,omitempty"`
	Cols       int    `json:"cols,omitempty"`
	Rows       int    `json:"rows,omitempty"`
}

type TerminalOpenResponse struct {
	TerminalID string `json:"terminal_id"`
	SessionID  string `json:"session_id,omitempty"`
	CwdLabel   string `json:"cwd_label,omitempty"`
	Cols       int    `json:"cols"`
	Rows       int    `json:"rows"`
	Shell      string `json:"shell,omitempty"`
	PTYMode    string `json:"pty_mode,omitempty"`
}

type TerminalInputRequest struct {
	TerminalID string `json:"terminal_id"`
	DataB64    string `json:"data_b64"`
}

type TerminalResizeRequest struct {
	TerminalID string `json:"terminal_id"`
	Cols       int    `json:"cols"`
	Rows       int    `json:"rows"`
}

type TerminalCloseRequest struct {
	TerminalID string `json:"terminal_id"`
}

type TerminalSnapshotRequest struct {
	TerminalID string `json:"terminal_id"`
}

type TerminalSnapshotResponse struct {
	TerminalID string `json:"terminal_id"`
	SessionID  string `json:"session_id,omitempty"`
	DataB64    string `json:"data_b64,omitempty"`
	Seq        int64  `json:"seq"`
	Cols       int    `json:"cols"`
	Rows       int    `json:"rows"`
	Running    bool   `json:"running"`
	ExitCode   *int   `json:"exit_code,omitempty"`
}

type TerminalOutputPayload struct {
	TerminalID string `json:"terminal_id"`
	SessionID  string `json:"session_id,omitempty"`
	Seq        int64  `json:"seq"`
	DataB64    string `json:"data_b64"`
}

type TerminalExitPayload struct {
	TerminalID string `json:"terminal_id"`
	SessionID  string `json:"session_id,omitempty"`
	ExitCode   int    `json:"exit_code"`
	Reason     string `json:"reason,omitempty"`
}
