package mcp

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"strings"
	"sync"
	"time"

	hubcrypto "github.com/dengyie/agent-fleet/internal/hub/crypto"
	"github.com/dengyie/agent-fleet/internal/hub/monitor"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

const (
	// MCPProtocolVersion is the MCP protocol version advertised by the read-only Hub MCP server.
	MCPProtocolVersion = "2024-11-05"

	// ServerName is the MCP serverInfo.name value.
	ServerName = "agent-fleet-mcp"

	// ServerVersion is the MCP serverInfo.version value.
	ServerVersion = "6.0.0"

	// SettingsKeyConnectors is the encrypted store settings key for external MCP connectors.
	SettingsKeyConnectors = "mcp.connectors"

	defaultListLimit = 50
	maxListLimit     = 200
	probeTimeout     = 5 * time.Second
	maxProbeBodySize = 2 << 20 // 2 MiB
)

// JSON-RPC 2.0 standard error codes.
const (
	codeParseError     = -32700
	codeInvalidRequest = -32600
	codeMethodNotFound = -32601
	codeInvalidParams  = -32602
	codeInternalError  = -32603
)

// JSONRPCRequest represents an incoming JSON-RPC 2.0 request or notification.
type JSONRPCRequest struct {
	JSONRPC string          `json:"jsonrpc"`
	ID      json.RawMessage `json:"id,omitempty"`
	Method  string          `json:"method"`
	Params  json.RawMessage `json:"params,omitempty"`
}

// JSONRPCResponse represents a JSON-RPC 2.0 response envelope.
type JSONRPCResponse struct {
	JSONRPC string          `json:"jsonrpc"`
	ID      json.RawMessage `json:"id,omitempty"`
	Result  any             `json:"result,omitempty"`
	Error   *JSONRPCError   `json:"error,omitempty"`
}

// JSONRPCError represents a structured JSON-RPC 2.0 error object.
type JSONRPCError struct {
	Code    int    `json:"code"`
	Message string `json:"message"`
	Data    any    `json:"data,omitempty"`
}

// ToolDefinition describes an MCP tool returned by tools/list.
type ToolDefinition struct {
	Name        string         `json:"name"`
	Description string         `json:"description"`
	InputSchema map[string]any `json:"inputSchema"`
}

// ToolContent represents a single MCP content item returned by tools/call.
type ToolContent struct {
	Type string `json:"type"`
	Text string `json:"text"`
}

// ToolCallResult represents the MCP tools/call result object.
type ToolCallResult struct {
	Content []ToolContent `json:"content"`
	IsError bool          `json:"isError,omitempty"`
}

// ConnectorConfig describes an external MCP HTTP connector stored encrypted in settings.
type ConnectorConfig struct {
	ID             string            `json:"id"`
	Name           string            `json:"name"`
	URL            string            `json:"url"`
	Headers        map[string]string `json:"headers,omitempty"`
	Enabled        bool              `json:"enabled"`
	LastStatus     string            `json:"last_status,omitempty"`
	LastToolsCount int               `json:"last_tools_count"`
	LastTools      []ToolDefinition  `json:"last_tools,omitempty"`
	LastCheckedAt  *time.Time        `json:"last_checked_at,omitempty"`
}

// ConnectorSummary describes a healthy external MCP connector and its discovered tool names.
type ConnectorSummary struct {
	ID    string   `json:"id"`
	Name  string   `json:"name"`
	Tools []string `json:"tools,omitempty"`
}

type encryptedConnectorsEnvelope struct {
	Version    int    `json:"v"`
	Ciphertext string `json:"ciphertext"`
}

// Service implements the read-only Hub MCP JSON-RPC 2.0 server and encrypted external connector registry.
type Service struct {
	store        *store.Store
	keyRing      *hubcrypto.KeyRing
	httpClient   *http.Client
	allowPrivate bool
	mu           sync.Mutex
}

// NewService constructs a new MCP Service backed by store and KeyRing.
func NewService(st *store.Store, kr *hubcrypto.KeyRing) *Service {
	return &Service{
		store:      st,
		keyRing:    kr,
		httpClient: monitor.SafeHTTPClient(15*time.Second, false),
	}
}

func (s *Service) clientAndPrivacy() (*http.Client, bool) {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.httpClient, s.allowPrivate
}

// SetAllowPrivateForTest toggles private/loopback URL validation for unit tests using httptest servers.
func (s *Service) SetAllowPrivateForTest(allow bool) {
	if s == nil {
		return
	}
	s.mu.Lock()
	s.allowPrivate = allow
	s.httpClient = monitor.SafeHTTPClient(15*time.Second, allow)
	s.mu.Unlock()
}

// HandleJSONRPC processes a single MCP HTTP JSON-RPC 2.0 payload and returns the HTTP status code and response body.
func (s *Service) HandleJSONRPC(ctx context.Context, rawBody []byte) (int, any) {
	if s == nil || s.store == nil {
		return http.StatusInternalServerError, rpcErrorResp(nil, codeInternalError, "mcp service is not configured")
	}

	trimmed := bytes.TrimSpace(rawBody)
	if len(trimmed) == 0 {
		return http.StatusBadRequest, rpcErrorResp(nil, codeParseError, "empty request body")
	}

	var req JSONRPCRequest
	if err := json.Unmarshal(trimmed, &req); err != nil {
		return http.StatusBadRequest, rpcErrorResp(nil, codeParseError, fmt.Sprintf("parse error: %v", err))
	}

	reqID := normalizeRPCID(req.ID)
	if req.JSONRPC != "2.0" || strings.TrimSpace(req.Method) == "" {
		return http.StatusBadRequest, rpcErrorResp(reqID, codeInvalidRequest, "invalid JSON-RPC 2.0 request")
	}

	switch {
	case strings.HasPrefix(req.Method, "notifications/"):
		return http.StatusNoContent, nil

	case req.Method == "ping":
		return http.StatusOK, JSONRPCResponse{
			JSONRPC: "2.0",
			ID:      reqID,
			Result:  map[string]any{},
		}

	case req.Method == "initialize":
		return http.StatusOK, JSONRPCResponse{
			JSONRPC: "2.0",
			ID:      reqID,
			Result: map[string]any{
				"protocolVersion": MCPProtocolVersion,
				"capabilities": map[string]any{
					"tools": map[string]any{},
				},
				"serverInfo": map[string]any{
					"name":    ServerName,
					"version": ServerVersion,
				},
			},
		}

	case req.Method == "tools/list":
		return http.StatusOK, JSONRPCResponse{
			JSONRPC: "2.0",
			ID:      reqID,
			Result: map[string]any{
				"tools": readOnlyToolDefinitions(),
			},
		}

	case req.Method == "tools/call":
		return s.handleToolsCall(ctx, reqID, req.Params)

	default:
		return http.StatusOK, rpcErrorResp(reqID, codeMethodNotFound, fmt.Sprintf("method not found: %s", req.Method))
	}
}

func (s *Service) handleToolsCall(ctx context.Context, reqID json.RawMessage, rawParams json.RawMessage) (int, any) {
	if len(bytes.TrimSpace(rawParams)) == 0 {
		return http.StatusOK, rpcErrorResp(reqID, codeInvalidParams, "missing params for tools/call")
	}

	var params struct {
		Name      string          `json:"name"`
		Arguments json.RawMessage `json:"arguments,omitempty"`
	}
	if err := json.Unmarshal(rawParams, &params); err != nil {
		return http.StatusOK, rpcErrorResp(reqID, codeInvalidParams, fmt.Sprintf("invalid tools/call params: %v", err))
	}

	toolName := strings.TrimSpace(params.Name)
	if toolName == "" {
		return http.StatusOK, rpcErrorResp(reqID, codeInvalidParams, "tool name must not be empty")
	}

	argsBytes := bytes.TrimSpace(params.Arguments)
	if len(argsBytes) == 0 || bytes.Equal(argsBytes, []byte("null")) {
		argsBytes = []byte("{}")
	}

	var resultText string
	var err error
	switch toolName {
	case "fleet_list_nodes":
		resultText, err = s.toolListNodes(ctx, argsBytes)
	case "fleet_list_sessions":
		resultText, err = s.toolListSessions(ctx, argsBytes)
	case "fleet_list_services":
		resultText, err = s.toolListServices(ctx, argsBytes)
	case "fleet_list_incidents":
		resultText, err = s.toolListIncidents(ctx, argsBytes)
	default:
		return http.StatusOK, rpcErrorResp(reqID, codeInvalidParams, fmt.Sprintf("unknown or disallowed read-only tool %q", toolName))
	}

	if err != nil {
		var argErr *invalidArgsError
		if errors.As(err, &argErr) {
			return http.StatusOK, rpcErrorResp(reqID, codeInvalidParams, argErr.Error())
		}
		return http.StatusOK, rpcErrorResp(reqID, codeInternalError, err.Error())
	}

	return http.StatusOK, JSONRPCResponse{
		JSONRPC: "2.0",
		ID:      reqID,
		Result: ToolCallResult{
			Content: []ToolContent{
				{
					Type: "text",
					Text: resultText,
				},
			},
		},
	}
}

type invalidArgsError struct {
	msg string
}

func (e *invalidArgsError) Error() string {
	return e.msg
}

func (s *Service) toolListNodes(ctx context.Context, argsBytes []byte) (string, error) {
	var args struct {
		Status string `json:"status"`
	}
	if err := json.Unmarshal(argsBytes, &args); err != nil {
		return "", &invalidArgsError{msg: fmt.Sprintf("invalid fleet_list_nodes arguments: %v", err)}
	}

	nodes, err := s.store.ListNodes(ctx)
	if err != nil {
		return "", err
	}

	type nodeSummary struct {
		ID         string                 `json:"id"`
		Name       string                 `json:"name"`
		Status     string                 `json:"status"`
		Telemetry  protocol.NodeTelemetry `json:"telemetry"`
		LastSeenAt *time.Time             `json:"last_seen_at,omitempty"`
		CreatedAt  time.Time              `json:"created_at"`
		UpdatedAt  time.Time              `json:"updated_at"`
	}

	statusFilter := strings.ToLower(strings.TrimSpace(args.Status))
	out := make([]nodeSummary, 0, len(nodes))
	for _, n := range nodes {
		if statusFilter != "" && strings.ToLower(n.Status) != statusFilter {
			continue
		}
		out = append(out, nodeSummary{
			ID:         n.ID,
			Name:       n.Name,
			Status:     n.Status,
			Telemetry:  n.Telemetry,
			LastSeenAt: n.LastSeenAt,
			CreatedAt:  n.CreatedAt,
			UpdatedAt:  n.UpdatedAt,
		})
	}
	return marshalJSONText(map[string]any{"nodes": out, "count": len(out)})
}

func (s *Service) toolListSessions(ctx context.Context, argsBytes []byte) (string, error) {
	var args struct {
		NodeID string `json:"node_id"`
		Source string `json:"source"`
		Engine string `json:"engine"`
		Status string `json:"status"`
		Limit  int    `json:"limit"`
	}
	if err := json.Unmarshal(argsBytes, &args); err != nil {
		return "", &invalidArgsError{msg: fmt.Sprintf("invalid fleet_list_sessions arguments: %v", err)}
	}

	sessions, err := s.store.ListSessions(ctx, store.SessionFilter{
		NodeID: strings.TrimSpace(args.NodeID),
		Source: protocol.SessionSource(strings.TrimSpace(args.Source)),
		Engine: protocol.Engine(strings.TrimSpace(args.Engine)),
		Status: protocol.SessionStatus(strings.TrimSpace(args.Status)),
		Limit:  clampLimit(args.Limit, defaultListLimit, maxListLimit),
	})
	if err != nil {
		return "", err
	}
	type mcpSessionView struct {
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
		CreatedAt           time.Time              `json:"created_at"`
		UpdatedAt           time.Time              `json:"updated_at"`
	}
	views := make([]mcpSessionView, 0, len(sessions))
	for _, sess := range sessions {
		views = append(views, mcpSessionView{
			ID:                  sess.ID,
			NodeID:              sess.NodeID,
			Source:              sess.Source,
			Engine:              sess.Engine,
			Project:             sanitizeMCPLabel(sess.Project),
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
			CreatedAt:           sess.CreatedAt,
			UpdatedAt:           sess.UpdatedAt,
		})
	}
	return marshalJSONText(map[string]any{"sessions": views, "count": len(views)})
}

func sanitizeMCPLabel(raw string) string {
	s := strings.TrimSpace(raw)
	if s == "" {
		return ""
	}
	if strings.HasPrefix(s, "/") || strings.HasPrefix(s, "\\\\") || (len(s) >= 3 && ((s[0] >= 'a' && s[0] <= 'z') || (s[0] >= 'A' && s[0] <= 'Z')) && s[1] == ':' && (s[2] == '\\' || s[2] == '/')) {
		clean := strings.TrimRight(strings.ReplaceAll(s, "\\", "/"), "/")
		if idx := strings.LastIndex(clean, "/"); idx >= 0 && idx+1 < len(clean) {
			return protocol.RedactText(clean[idx+1:])
		}
		return "local project"
	}
	return protocol.RedactText(s)
}

func (s *Service) toolListServices(ctx context.Context, argsBytes []byte) (string, error) {
	var args struct {
		NodeID string `json:"node_id"`
	}
	if err := json.Unmarshal(argsBytes, &args); err != nil {
		return "", &invalidArgsError{msg: fmt.Sprintf("invalid fleet_list_services arguments: %v", err)}
	}

	services, err := s.store.ListServices(ctx, strings.TrimSpace(args.NodeID))
	if err != nil {
		return "", err
	}
	if services == nil {
		services = []store.ServiceRecord{}
	}
	return marshalJSONText(map[string]any{"services": services, "count": len(services)})
}

func (s *Service) toolListIncidents(ctx context.Context, argsBytes []byte) (string, error) {
	var args struct {
		Status string `json:"status"`
		Limit  int    `json:"limit"`
	}
	if err := json.Unmarshal(argsBytes, &args); err != nil {
		return "", &invalidArgsError{msg: fmt.Sprintf("invalid fleet_list_incidents arguments: %v", err)}
	}

	incidents, err := s.store.ListIncidents(
		ctx,
		strings.TrimSpace(args.Status),
		clampLimit(args.Limit, defaultListLimit, maxListLimit),
	)
	if err != nil {
		return "", err
	}
	if incidents == nil {
		incidents = []store.IncidentRecord{}
	}
	return marshalJSONText(map[string]any{"incidents": incidents, "count": len(incidents)})
}
