package assistant

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"strings"

	"github.com/dengyie/agent-fleet/internal/hub/mcp"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

// CommandDispatcher delivers an instruction from the Hub Assistant to an active agent session.
type CommandDispatcher interface {
	DispatchSessionMessage(ctx context.Context, sessionID, text string) (string, error)
}

// WorkflowCreator creates and starts a quick workflow job from the Hub Assistant or Scheduler.
type WorkflowCreator interface {
	CreateQuickJob(ctx context.Context, title, nodeID, engine, project, prompt string) (string, error)
}

// MCPCaller lists healthy external MCP connectors and invokes their tools.
type MCPCaller interface {
	HealthyConnectors(ctx context.Context) ([]mcp.ConnectorSummary, error)
	CallConnectorTool(ctx context.Context, connectorRef, toolName string, args json.RawMessage) (string, error)
}

// ToolDefinition describes an LLM-callable tool using a JSON Schema parameter object.
type ToolDefinition struct {
	Name        string         `json:"name"`
	Description string         `json:"description"`
	Parameters  map[string]any `json:"parameters"`
}

// ToolBroker exposes bounded read and operational tools to the Hub Assistant LLM.
type ToolBroker struct {
	store      *store.Store
	dispatcher CommandDispatcher
	workflows  WorkflowCreator
	mcp        MCPCaller
}

// NewToolBroker creates a ToolBroker backed by store and optional action dispatchers.
func NewToolBroker(st *store.Store, dispatcher CommandDispatcher, workflows WorkflowCreator) *ToolBroker {
	return &ToolBroker{
		store:      st,
		dispatcher: dispatcher,
		workflows:  workflows,
	}
}

// SetMCP configures the external MCP caller used by mcp_call and prompt context discovery.
func (b *ToolBroker) SetMCP(caller MCPCaller) {
	if b == nil {
		return
	}
	b.mcp = caller
}

// Definitions returns the ordered list of tool schemas exposed to the LLM.
func (b *ToolBroker) Definitions() []ToolDefinition {
	defs := []ToolDefinition{
		{
			Name:        "list_nodes",
			Description: "List online and offline fleet nodes along with OS, engines, and discovered projects.",
			Parameters: map[string]any{
				"type": "object",
				"properties": map[string]any{
					"status": map[string]any{
						"type":        "string",
						"description": "Optional status filter: 'online' or 'offline'.",
					},
				},
			},
		},
		{
			Name:        "list_sessions",
			Description: "List active and recent agent sessions across the fleet.",
			Parameters: map[string]any{
				"type": "object",
				"properties": map[string]any{
					"node_id": map[string]any{"type": "string", "description": "Optional node ID filter."},
					"status":  map[string]any{"type": "string", "description": "Optional status filter (idle, running, waiting_approval, error, archived)."},
					"limit":   map[string]any{"type": "integer", "description": "Maximum sessions to return (default 20, max 100)."},
				},
			},
		},
		{
			Name:        "search_transcripts",
			Description: "Full-text search across cached session transcript events.",
			Parameters: map[string]any{
				"type":     "object",
				"required": []string{"query"},
				"properties": map[string]any{
					"query": map[string]any{"type": "string", "description": "Search keywords."},
					"limit": map[string]any{"type": "integer", "description": "Maximum events to return (default 20, max 100)."},
				},
			},
		},
		{
			Name:        "list_memories",
			Description: "Read persistent assistant or project memories.",
			Parameters: map[string]any{
				"type": "object",
				"properties": map[string]any{
					"scope":    map[string]any{"type": "string", "description": "Optional scope filter (e.g. 'global', 'session', 'project', 'node')."},
					"scope_id": map[string]any{"type": "string", "description": "Optional scope target ID."},
					"query":    map[string]any{"type": "string", "description": "Optional substring filter over key, content, or tags."},
				},
			},
		},
		{
			Name:        "save_memory",
			Description: "Save or update a persistent memory entry keyed by (scope, scope_id, key).",
			Parameters: map[string]any{
				"type":     "object",
				"required": []string{"key", "content"},
				"properties": map[string]any{
					"scope":    map[string]any{"type": "string", "description": "Memory scope (defaults to 'global')."},
					"scope_id": map[string]any{"type": "string", "description": "Optional scope ID (e.g. project or session ID)."},
					"key":      map[string]any{"type": "string", "description": "Unique key within the scope."},
					"content":  map[string]any{"type": "string", "description": "Memory content to store."},
					"tags": map[string]any{
						"type":  "array",
						"items": map[string]any{"type": "string"},
					},
				},
			},
		},
		{
			Name:        "list_jobs",
			Description: "List recent workflow jobs and their execution states.",
			Parameters: map[string]any{
				"type": "object",
				"properties": map[string]any{
					"status": map[string]any{"type": "string", "description": "Optional job status filter."},
					"limit":  map[string]any{"type": "integer", "description": "Maximum jobs to return (default 20, max 100)."},
				},
			},
		},
		{
			Name:        "dispatch_agent_message",
			Description: "Send an instruction or message to an existing agent session.",
			Parameters: map[string]any{
				"type":     "object",
				"required": []string{"session_id", "text"},
				"properties": map[string]any{
					"session_id": map[string]any{"type": "string", "description": "Target agent session ID."},
					"text":       map[string]any{"type": "string", "description": "Instruction text to deliver."},
				},
			},
		},
		{
			Name:        "create_workflow",
			Description: "Create and launch a quick workflow job on a fleet node.",
			Parameters: map[string]any{
				"type":     "object",
				"required": []string{"title", "prompt"},
				"properties": map[string]any{
					"title":   map[string]any{"type": "string", "description": "Short workflow job title."},
					"node_id": map[string]any{"type": "string", "description": "Target node ID."},
					"engine":  map[string]any{"type": "string", "description": "Agent engine (e.g. claude_code, codex, zcode)."},
					"project": map[string]any{"type": "string", "description": "Target project name."},
					"prompt":  map[string]any{"type": "string", "description": "Task prompt for the workflow job."},
				},
			},
		},
	}
	if b != nil && b.mcp != nil {
		defs = append(defs, ToolDefinition{
			Name:        "mcp_call",
			Description: "Invoke a tool exposed by a healthy enabled external MCP connector.",
			Parameters: map[string]any{
				"type":     "object",
				"required": []string{"connector", "tool"},
				"properties": map[string]any{
					"connector": map[string]any{"type": "string", "description": "External MCP connector ID or name."},
					"tool":      map[string]any{"type": "string", "description": "Tool name to invoke on the connector."},
					"arguments": map[string]any{"type": "object", "description": "JSON arguments object for the external tool."},
				},
			},
		})
	}
	return defs
}

// Execute runs the named tool with JSON-encoded arguments and returns a JSON-encoded result string.
func (b *ToolBroker) Execute(ctx context.Context, name string, rawArgs string) (string, error) {
	if b == nil || b.store == nil {
		return "", errors.New("tool broker store is not configured")
	}

	argsBytes := []byte(strings.TrimSpace(rawArgs))
	if len(argsBytes) == 0 {
		argsBytes = []byte("{}")
	}

	switch name {
	case "list_nodes":
		return b.execListNodes(ctx, argsBytes)
	case "list_sessions":
		return b.execListSessions(ctx, argsBytes)
	case "search_transcripts":
		return b.execSearchTranscripts(ctx, argsBytes)
	case "list_memories":
		return b.execListMemories(ctx, argsBytes)
	case "save_memory":
		return b.execSaveMemory(ctx, argsBytes)
	case "list_jobs":
		return b.execListJobs(ctx, argsBytes)
	case "dispatch_agent_message":
		return b.execDispatchAgentMessage(ctx, argsBytes)
	case "create_workflow":
		return b.execCreateWorkflow(ctx, argsBytes)
	case "mcp_call":
		return b.execMCPCall(ctx, argsBytes)
	default:
		return "", fmt.Errorf("unknown tool %q", name)
	}
}

func (b *ToolBroker) execListNodes(ctx context.Context, argsBytes []byte) (string, error) {
	var args struct {
		Status string `json:"status"`
	}
	if err := json.Unmarshal(argsBytes, &args); err != nil {
		return "", fmt.Errorf("invalid list_nodes arguments: %w", err)
	}

	nodes, err := b.store.ListNodes(ctx)
	if err != nil {
		return "", err
	}

	type nodeView struct {
		ID         string                   `json:"id"`
		Name       string                   `json:"name"`
		Status     string                   `json:"status"`
		Hostname   string                   `json:"hostname,omitempty"`
		OS         string                   `json:"os,omitempty"`
		Arch       string                   `json:"arch,omitempty"`
		Engines    map[protocol.Engine]bool `json:"engines,omitempty"`
		Projects   []string                 `json:"projects,omitempty"`
		LastSeenAt any                      `json:"last_seen_at,omitempty"`
	}

	statusFilter := strings.ToLower(strings.TrimSpace(args.Status))
	out := make([]nodeView, 0, len(nodes))
	for _, n := range nodes {
		if statusFilter != "" && strings.ToLower(n.Status) != statusFilter {
			continue
		}
		out = append(out, nodeView{
			ID:         n.ID,
			Name:       n.Name,
			Status:     n.Status,
			Hostname:   n.Telemetry.Hostname,
			OS:         n.Telemetry.OS,
			Arch:       n.Telemetry.Arch,
			Engines:    n.Telemetry.Engines,
			Projects:   n.Telemetry.Projects,
			LastSeenAt: n.LastSeenAt,
		})
	}
	return marshalToolResult(map[string]any{"nodes": out, "count": len(out)})
}

func (b *ToolBroker) execListSessions(ctx context.Context, argsBytes []byte) (string, error) {
	var args struct {
		NodeID string `json:"node_id"`
		Status string `json:"status"`
		Limit  int    `json:"limit"`
	}
	if err := json.Unmarshal(argsBytes, &args); err != nil {
		return "", fmt.Errorf("invalid list_sessions arguments: %w", err)
	}

	limit := clampLimit(args.Limit, 20, 100)
	sessions, err := b.store.ListSessions(ctx, store.SessionFilter{
		NodeID: strings.TrimSpace(args.NodeID),
		Status: protocol.SessionStatus(strings.TrimSpace(args.Status)),
		Limit:  limit,
	})
	if err != nil {
		return "", err
	}
	type assistantSessionView struct {
		ID                  string                 `json:"id"`
		NodeID              string                 `json:"node_id,omitempty"`
		Source              protocol.SessionSource `json:"source"`
		Engine              protocol.Engine        `json:"engine"`
		Project             string                 `json:"project,omitempty"`
		NativeID            string                 `json:"native_id,omitempty"`
		Title               string                 `json:"title"`
		Status              protocol.SessionStatus `json:"status"`
		Model               string                 `json:"model,omitempty"`
		Mode                string                 `json:"mode,omitempty"`
		Effort              string                 `json:"effort,omitempty"`
		AccountSlot         int                    `json:"account_slot,omitempty"`
		AccountSlotExplicit bool                   `json:"account_slot_explicit,omitempty"`
		RotationGroup       string                 `json:"rotation_group,omitempty"`
		FileSearchAvailable bool                   `json:"file_search_available"`
		Archived            bool                   `json:"archived,omitempty"`
		UpdatedAt           any                    `json:"updated_at"`
	}
	views := make([]assistantSessionView, 0, len(sessions))
	for _, sess := range sessions {
		proj := strings.TrimSpace(sess.Project)
		if strings.HasPrefix(proj, "/") || strings.HasPrefix(proj, "\\\\") || (len(proj) >= 3 && ((proj[0] >= 'a' && proj[0] <= 'z') || (proj[0] >= 'A' && proj[0] <= 'Z')) && proj[1] == ':' && (proj[2] == '\\' || proj[2] == '/')) {
			clean := strings.TrimRight(strings.ReplaceAll(proj, "\\", "/"), "/")
			if idx := strings.LastIndex(clean, "/"); idx >= 0 && idx+1 < len(clean) {
				proj = clean[idx+1:]
			} else {
				proj = "local project"
			}
		}
		views = append(views, assistantSessionView{
			ID:                  sess.ID,
			NodeID:              sess.NodeID,
			Source:              sess.Source,
			Engine:              sess.Engine,
			Project:             protocol.RedactText(proj),
			NativeID:            protocol.RedactText(sess.NativeID),
			Title:               protocol.RedactText(sess.Title),
			Status:              sess.Status,
			Model:               sess.Model,
			Mode:                sess.Mode,
			Effort:              sess.Effort,
			AccountSlot:         sess.AccountSlot,
			AccountSlotExplicit: sess.AccountSlotExplicit,
			RotationGroup:       sess.RotationGroup,
			FileSearchAvailable: strings.TrimSpace(sess.NodeID) != "" && strings.TrimSpace(sess.WorkDir) != "",
			Archived:            sess.Archived,
			UpdatedAt:           sess.UpdatedAt,
		})
	}
	return marshalToolResult(map[string]any{"sessions": views, "count": len(views)})
}

func (b *ToolBroker) execSearchTranscripts(ctx context.Context, argsBytes []byte) (string, error) {
	var args struct {
		Query string `json:"query"`
		Limit int    `json:"limit"`
	}
	if err := json.Unmarshal(argsBytes, &args); err != nil {
		return "", fmt.Errorf("invalid search_transcripts arguments: %w", err)
	}
	query := strings.TrimSpace(args.Query)
	if query == "" {
		return "", errors.New("search_transcripts requires a non-empty query")
	}

	limit := clampLimit(args.Limit, 20, 100)
	events, err := b.store.SearchCachedEvents(ctx, query, limit)
	if err != nil {
		return "", err
	}
	const maxSearchResultBytes = 16 * 1024
	for len(events) > 0 {
		out, merr := marshalToolResult(map[string]any{"events": events, "count": len(events)})
		if merr != nil {
			return "", merr
		}
		if len(out) <= maxSearchResultBytes || len(events) == 1 {
			if len(out) > maxSearchResultBytes {
				return marshalToolResult(map[string]any{"events": events[:0], "count": 0, "truncated": true})
			}
			return out, nil
		}
		events = events[:len(events)/2]
	}
	return marshalToolResult(map[string]any{"events": events, "count": 0})
}

func (b *ToolBroker) execListMemories(ctx context.Context, argsBytes []byte) (string, error) {
	var args struct {
		Scope   string `json:"scope"`
		ScopeID string `json:"scope_id"`
		Query   string `json:"query"`
	}
	if err := json.Unmarshal(argsBytes, &args); err != nil {
		return "", fmt.Errorf("invalid list_memories arguments: %w", err)
	}

	memories, err := b.store.ListMemories(
		ctx,
		strings.TrimSpace(args.Scope),
		strings.TrimSpace(args.ScopeID),
		strings.TrimSpace(args.Query),
	)
	if err != nil {
		return "", err
	}
	return marshalToolResult(map[string]any{"memories": memories, "count": len(memories)})
}

func (b *ToolBroker) execSaveMemory(ctx context.Context, argsBytes []byte) (string, error) {
	var args struct {
		Scope   string   `json:"scope"`
		ScopeID string   `json:"scope_id"`
		Key     string   `json:"key"`
		Content string   `json:"content"`
		Tags    []string `json:"tags"`
	}
	if err := json.Unmarshal(argsBytes, &args); err != nil {
		return "", fmt.Errorf("invalid save_memory arguments: %w", err)
	}
	key := strings.TrimSpace(args.Key)
	if key == "" {
		return "", errors.New("save_memory requires a non-empty key")
	}
	content := strings.TrimSpace(args.Content)
	if content == "" {
		return "", errors.New("save_memory requires non-empty content")
	}

	scope := strings.TrimSpace(args.Scope)
	if scope == "" {
		scope = "global"
	}

	rec, err := b.store.UpsertMemory(ctx, store.MemoryRecord{
		Scope:   scope,
		ScopeID: strings.TrimSpace(args.ScopeID),
		Key:     key,
		Content: content,
		Tags:    args.Tags,
	})
	if err != nil {
		return "", err
	}
	return marshalToolResult(map[string]any{"saved": true, "memory": rec})
}

func (b *ToolBroker) execListJobs(ctx context.Context, argsBytes []byte) (string, error) {
	var args struct {
		Status string `json:"status"`
		Limit  int    `json:"limit"`
	}
	if err := json.Unmarshal(argsBytes, &args); err != nil {
		return "", fmt.Errorf("invalid list_jobs arguments: %w", err)
	}

	limit := clampLimit(args.Limit, 20, 100)
	jobs, err := b.store.ListJobs(ctx, strings.TrimSpace(args.Status), limit)
	if err != nil {
		return "", err
	}
	return marshalToolResult(map[string]any{"jobs": jobs, "count": len(jobs)})
}

func (b *ToolBroker) execDispatchAgentMessage(ctx context.Context, argsBytes []byte) (string, error) {
	var args struct {
		SessionID string `json:"session_id"`
		Text      string `json:"text"`
	}
	if err := json.Unmarshal(argsBytes, &args); err != nil {
		return "", fmt.Errorf("invalid dispatch_agent_message arguments: %w", err)
	}
	sessionID := strings.TrimSpace(args.SessionID)
	text := strings.TrimSpace(args.Text)
	if sessionID == "" {
		return "", errors.New("dispatch_agent_message requires session_id")
	}
	if text == "" {
		return "", errors.New("dispatch_agent_message requires text")
	}
	if b.dispatcher == nil {
		return "", errors.New("command dispatcher is not configured")
	}

	result, err := b.dispatcher.DispatchSessionMessage(ctx, sessionID, text)
	if err != nil {
		return "", err
	}
	return marshalToolResult(map[string]any{"dispatched": true, "session_id": sessionID, "result": result})
}

func (b *ToolBroker) execCreateWorkflow(ctx context.Context, argsBytes []byte) (string, error) {
	var args struct {
		Title   string `json:"title"`
		NodeID  string `json:"node_id"`
		Engine  string `json:"engine"`
		Project string `json:"project"`
		Prompt  string `json:"prompt"`
	}
	if err := json.Unmarshal(argsBytes, &args); err != nil {
		return "", fmt.Errorf("invalid create_workflow arguments: %w", err)
	}
	title := strings.TrimSpace(args.Title)
	prompt := strings.TrimSpace(args.Prompt)
	if title == "" {
		return "", errors.New("create_workflow requires title")
	}
	if prompt == "" {
		return "", errors.New("create_workflow requires prompt")
	}
	if b.workflows == nil {
		return "", errors.New("workflow creator is not configured")
	}

	jobID, err := b.workflows.CreateQuickJob(
		ctx,
		title,
		strings.TrimSpace(args.NodeID),
		strings.TrimSpace(args.Engine),
		strings.TrimSpace(args.Project),
		prompt,
	)
	if err != nil {
		return "", err
	}
	return marshalToolResult(map[string]any{"created": true, "job_id": jobID, "title": title})
}

func (b *ToolBroker) execMCPCall(ctx context.Context, argsBytes []byte) (string, error) {
	if b.mcp == nil {
		return "", errors.New("external mcp caller is not configured")
	}
	var args struct {
		Connector string          `json:"connector"`
		Tool      string          `json:"tool"`
		Arguments json.RawMessage `json:"arguments"`
	}
	if err := json.Unmarshal(argsBytes, &args); err != nil {
		return "", fmt.Errorf("invalid mcp_call arguments: %w", err)
	}
	connector := strings.TrimSpace(args.Connector)
	tool := strings.TrimSpace(args.Tool)
	if connector == "" {
		return "", errors.New("mcp_call requires connector")
	}
	if tool == "" {
		return "", errors.New("mcp_call requires tool")
	}
	return b.mcp.CallConnectorTool(ctx, connector, tool, args.Arguments)
}

func clampLimit(val, def, max int) int {
	if val <= 0 {
		return def
	}
	if val > max {
		return max
	}
	return val
}

func marshalToolResult(v any) (string, error) {
	raw, err := json.Marshal(v)
	if err != nil {
		return "", fmt.Errorf("marshal tool result: %w", err)
	}
	return string(raw), nil
}
