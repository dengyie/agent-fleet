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
	StatusError           SessionStatus = "error"
	StatusArchived        SessionStatus = "archived"
)

type SessionCapabilities struct {
	Send       bool `json:"send"`
	Queue      bool `json:"queue"`
	Steer      bool `json:"steer"`
	Stop       bool `json:"stop"`
	Approve    bool `json:"approve"`
	DiffReview bool `json:"diff_review"`
	ReadOnly   bool `json:"read_only"`
}

type ProjectRef struct {
	Name string `json:"name"`
	Path string `json:"path,omitempty"`
}

type NodeTelemetry struct {
	OS            string          `json:"os"`
	Arch          string          `json:"arch"`
	Hostname      string          `json:"hostname"`
	CPUCores      int             `json:"cpu_cores"`
	MemTotalBytes uint64          `json:"mem_total_bytes"`
	MemUsedBytes  uint64          `json:"mem_used_bytes"`
	DiskTotalBytes uint64         `json:"disk_total_bytes"`
	DiskUsedBytes uint64          `json:"disk_used_bytes"`
	Engines       map[Engine]bool `json:"engines"`
	Projects      []string        `json:"projects"`
	AgentVersion  string          `json:"agent_version"`
	UptimeSeconds int64           `json:"uptime_seconds"`
	CollectedAt   time.Time       `json:"collected_at"`
}

type SessionSummary struct {
	ID            string              `json:"id"`
	NodeID        string              `json:"node_id,omitempty"`
	Source        SessionSource       `json:"source"`
	Engine        Engine              `json:"engine"`
	Project       string              `json:"project,omitempty"`
	NativeID      string              `json:"native_id,omitempty"`
	AccountSlot   int                 `json:"account_slot,omitempty"`
	Title         string              `json:"title"`
	Status        SessionStatus       `json:"status"`
	Capabilities  SessionCapabilities `json:"capabilities"`
	UseWorktree   bool                `json:"use_worktree,omitempty"`
	UpdatedAt     time.Time           `json:"updated_at"`
}

type TranscriptEvent struct {
	EventID   string          `json:"event_id"`
	SessionID string          `json:"session_id"`
	Seq       int64           `json:"seq"`
	Kind      string          `json:"kind"` // user_message, assistant_message, assistant_delta, thinking, tool_call, tool_result, status, error
	Payload   json.RawMessage `json:"payload"`
	EmittedAt time.Time       `json:"emitted_at"`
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
	CommandID string          `json:"command_id"`
	SessionID string          `json:"session_id,omitempty"`
	Status    string          `json:"status"` // succeeded, failed, cancelled, rejected
	ErrorCode string          `json:"error_code,omitempty"`
	Message   string          `json:"message,omitempty"`
	Output    json.RawMessage `json:"output,omitempty"`
	FinishedAt time.Time      `json:"finished_at"`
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
	SessionID string `json:"session_id"`
	NativeID  string `json:"native_id,omitempty"`
	Engine    Engine `json:"engine"`
	BeforeSeq int64  `json:"before_seq,omitempty"`
	Limit     int    `json:"limit"`
}

type ReadHistoryResponse struct {
	SessionID string            `json:"session_id"`
	Events    []TranscriptEvent `json:"events"`
	HasMore   bool              `json:"has_more"`
	Error     string            `json:"error,omitempty"`
}
