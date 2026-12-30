package mcp

import (
	"bytes"
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"maps"
	"net/http"
	"strings"
	"sync"
	"time"

	hubcrypto "github.com/dengyie/agent-fleet/internal/hub/crypto"
	"github.com/dengyie/agent-fleet/internal/hub/monitor"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
	"github.com/google/uuid"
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

// ListConnectors loads configured external MCP connectors from encrypted settings.
// When masked is true, header values are redacted for safe API presentation.
func (s *Service) ListConnectors(ctx context.Context, masked bool) ([]ConnectorConfig, error) {
	if s == nil || s.store == nil {
		return nil, errors.New("mcp service store is not configured")
	}

	s.mu.Lock()
	defer s.mu.Unlock()

	connectors, err := s.loadConnectorsLocked(ctx)
	if err != nil {
		return nil, err
	}

	out := make([]ConnectorConfig, len(connectors))
	for i, c := range connectors {
		if masked {
			out[i] = MaskConnector(c)
		} else {
			out[i] = cloneConnector(c)
		}
	}
	return out, nil
}

// UpsertConnector validates, encrypts, and persists an external MCP connector under settings key "mcp.connectors".
// On update, nil headers or masked header values preserve existing secret header values.
func (s *Service) UpsertConnector(ctx context.Context, cfg ConnectorConfig) (ConnectorConfig, error) {
	if s == nil || s.store == nil {
		return ConnectorConfig{}, errors.New("mcp service store is not configured")
	}
	if s.keyRing == nil {
		return ConnectorConfig{}, errors.New("encryption keyring is not configured")
	}

	cfg.ID = strings.TrimSpace(cfg.ID)
	cfg.Name = strings.TrimSpace(cfg.Name)
	cfg.URL = strings.TrimSpace(cfg.URL)

	if cfg.Name == "" {
		return ConnectorConfig{}, errors.New("connector name must not be empty")
	}
	_, allowPrivate := s.clientAndPrivacy()
	if _, err := monitor.ValidateProbeURL(cfg.URL, allowPrivate); err != nil {
		return ConnectorConfig{}, err
	}
	if cfg.ID == "" {
		cfg.ID = uuid.NewString()
	}

	s.mu.Lock()
	defer s.mu.Unlock()

	connectors, err := s.loadConnectorsLocked(ctx)
	if err != nil {
		return ConnectorConfig{}, err
	}

	idx := -1
	for i := range connectors {
		if connectors[i].ID == cfg.ID {
			idx = i
			break
		}
	}

	if idx >= 0 {
		existing := connectors[idx]
		cfg.Headers = mergeUpdatedHeaders(cfg.Headers, existing.Headers)
		if cfg.URL == existing.URL && cfg.LastStatus == "" && cfg.LastCheckedAt == nil {
			cfg.LastStatus = existing.LastStatus
			cfg.LastToolsCount = existing.LastToolsCount
			if len(existing.LastTools) > 0 {
				cfg.LastTools = append([]ToolDefinition(nil), existing.LastTools...)
			}
			if existing.LastCheckedAt != nil {
				ts := *existing.LastCheckedAt
				cfg.LastCheckedAt = &ts
			}
		}
		connectors[idx] = cloneConnector(cfg)
	} else {
		cfg.Headers = normalizeHeaders(cfg.Headers)
		connectors = append(connectors, cloneConnector(cfg))
	}

	if err := s.saveConnectorsLocked(ctx, connectors); err != nil {
		return ConnectorConfig{}, err
	}
	return cloneConnector(cfg), nil
}

// DeleteConnector removes an external MCP connector by ID from encrypted settings.
func (s *Service) DeleteConnector(ctx context.Context, id string) error {
	if s == nil || s.store == nil {
		return errors.New("mcp service store is not configured")
	}
	if s.keyRing == nil {
		return errors.New("encryption keyring is not configured")
	}
	id = strings.TrimSpace(id)
	if id == "" {
		return errors.New("connector id must not be empty")
	}

	s.mu.Lock()
	defer s.mu.Unlock()

	connectors, err := s.loadConnectorsLocked(ctx)
	if err != nil {
		return err
	}

	filtered := make([]ConnectorConfig, 0, len(connectors))
	found := false
	for _, c := range connectors {
		if c.ID == id {
			found = true
			continue
		}
		filtered = append(filtered, c)
	}
	if !found {
		return fmt.Errorf("%w: mcp connector %q", store.ErrNotFound, id)
	}
	return s.saveConnectorsLocked(ctx, filtered)
}

// ProbeConnector sends JSON-RPC initialize and tools/list requests to the configured HTTP/HTTPS endpoint
// with a 5-second timeout and persists LastStatus, LastToolsCount, and LastCheckedAt.
func (s *Service) ProbeConnector(ctx context.Context, id string) (ConnectorConfig, error) {
	if s == nil || s.store == nil {
		return ConnectorConfig{}, errors.New("mcp service store is not configured")
	}
	if s.keyRing == nil {
		return ConnectorConfig{}, errors.New("encryption keyring is not configured")
	}
	id = strings.TrimSpace(id)
	if id == "" {
		return ConnectorConfig{}, errors.New("connector id must not be empty")
	}

	s.mu.Lock()
	connectors, err := s.loadConnectorsLocked(ctx)
	if err != nil {
		s.mu.Unlock()
		return ConnectorConfig{}, err
	}
	var target ConnectorConfig
	found := false
	for _, c := range connectors {
		if c.ID == id {
			target = cloneConnector(c)
			found = true
			break
		}
	}
	s.mu.Unlock()

	if !found {
		return ConnectorConfig{}, fmt.Errorf("%w: mcp connector %q", store.ErrNotFound, id)
	}

	tools, probeErr := s.executeProbe(ctx, target)
	now := time.Now().UTC()

	s.mu.Lock()
	defer s.mu.Unlock()

	latest, err := s.loadConnectorsLocked(ctx)
	if err != nil {
		return ConnectorConfig{}, err
	}
	idx := -1
	for i := range latest {
		if latest[i].ID == id {
			idx = i
			break
		}
	}
	if idx < 0 {
		return ConnectorConfig{}, fmt.Errorf("%w: mcp connector %q", store.ErrNotFound, id)
	}

	latest[idx].LastCheckedAt = &now
	if probeErr != nil {
		latest[idx].LastStatus = "error: " + probeErr.Error()
		latest[idx].LastToolsCount = 0
		latest[idx].LastTools = nil
	} else {
		latest[idx].LastStatus = "ok"
		latest[idx].LastToolsCount = len(tools)
		latest[idx].LastTools = tools
	}

	if err := s.saveConnectorsLocked(ctx, latest); err != nil {
		return ConnectorConfig{}, err
	}
	return cloneConnector(latest[idx]), probeErr
}

func (s *Service) executeProbe(ctx context.Context, cfg ConnectorConfig) ([]ToolDefinition, error) {
	_, allowPrivate := s.clientAndPrivacy()
	if _, err := monitor.ValidateProbeURL(cfg.URL, allowPrivate); err != nil {
		return nil, err
	}

	probeCtx, cancel := context.WithTimeout(ctx, probeTimeout)
	defer cancel()

	initPayload := map[string]any{
		"jsonrpc": "2.0",
		"id":      1,
		"method":  "initialize",
		"params": map[string]any{
			"protocolVersion": MCPProtocolVersion,
			"capabilities":    map[string]any{},
			"clientInfo": map[string]any{
				"name":    "agent-fleet-hub",
				"version": ServerVersion,
			},
		},
	}
	_, sessionID, err := s.postProbeJSONRPC(probeCtx, cfg, "", initPayload)
	if err != nil {
		return nil, fmt.Errorf("initialize: %w", err)
	}

	listPayload := map[string]any{
		"jsonrpc": "2.0",
		"id":      2,
		"method":  "tools/list",
		"params":  map[string]any{},
	}
	listResult, _, err := s.postProbeJSONRPC(probeCtx, cfg, sessionID, listPayload)
	if err != nil {
		return nil, fmt.Errorf("tools/list: %w", err)
	}

	var parsed struct {
		Tools []ToolDefinition `json:"tools"`
	}
	if len(listResult) > 0 {
		if err := json.Unmarshal(listResult, &parsed); err != nil {
			return nil, fmt.Errorf("decode tools/list result: %w", err)
		}
	}
	return parsed.Tools, nil
}

// HealthyConnectors returns enabled connectors whose last probe status is "ok".
func (s *Service) HealthyConnectors(ctx context.Context) ([]ConnectorSummary, error) {
	connectors, err := s.ListConnectors(ctx, true)
	if err != nil {
		return nil, err
	}
	var out []ConnectorSummary
	for _, c := range connectors {
		if !c.Enabled || c.LastStatus != "ok" {
			continue
		}
		toolNames := make([]string, 0, len(c.LastTools))
		for _, t := range c.LastTools {
			if strings.TrimSpace(t.Name) != "" {
				toolNames = append(toolNames, t.Name)
			}
		}
		out = append(out, ConnectorSummary{
			ID:    c.ID,
			Name:  c.Name,
			Tools: toolNames,
		})
	}
	return out, nil
}

// CallConnectorTool initializes an MCP session with the target enabled connector and executes tools/call.
func (s *Service) CallConnectorTool(ctx context.Context, connectorRef, toolName string, args json.RawMessage) (string, error) {
	if s == nil || s.store == nil {
		return "", errors.New("mcp service store is not configured")
	}
	connectorRef = strings.TrimSpace(connectorRef)
	toolName = strings.TrimSpace(toolName)
	if connectorRef == "" {
		return "", errors.New("connector id or name is required")
	}
	if toolName == "" {
		return "", errors.New("tool name is required")
	}

	connectors, err := s.ListConnectors(ctx, false)
	if err != nil {
		return "", err
	}
	var target *ConnectorConfig
	for i := range connectors {
		if connectors[i].ID == connectorRef || strings.EqualFold(connectors[i].Name, connectorRef) {
			c := connectors[i]
			target = &c
			break
		}
	}
	if target == nil {
		return "", fmt.Errorf("%w: mcp connector %q", store.ErrNotFound, connectorRef)
	}
	if !target.Enabled {
		return "", fmt.Errorf("mcp connector %q is disabled", target.Name)
	}
	_, allowPrivate := s.clientAndPrivacy()
	if _, err := monitor.ValidateProbeURL(target.URL, allowPrivate); err != nil {
		return "", err
	}

	callCtx, cancel := context.WithTimeout(ctx, 15*time.Second)
	defer cancel()

	initPayload := map[string]any{
		"jsonrpc": "2.0",
		"id":      1,
		"method":  "initialize",
		"params": map[string]any{
			"protocolVersion": MCPProtocolVersion,
			"capabilities":    map[string]any{},
			"clientInfo": map[string]any{
				"name":    "agent-fleet-hub",
				"version": ServerVersion,
			},
		},
	}
	_, sessionID, err := s.postProbeJSONRPC(callCtx, *target, "", initPayload)
	if err != nil {
		return "", fmt.Errorf("initialize connector %q: %w", target.Name, err)
	}

	var parsedArgs any = map[string]any{}
	if trimmed := bytes.TrimSpace(args); len(trimmed) > 0 && !bytes.Equal(trimmed, []byte("null")) {
		if err := json.Unmarshal(trimmed, &parsedArgs); err != nil {
			return "", fmt.Errorf("invalid tool arguments json: %w", err)
		}
	}

	callPayload := map[string]any{
		"jsonrpc": "2.0",
		"id":      2,
		"method":  "tools/call",
		"params": map[string]any{
			"name":      toolName,
			"arguments": parsedArgs,
		},
	}
	result, _, err := s.postProbeJSONRPC(callCtx, *target, sessionID, callPayload)
	if err != nil {
		return "", fmt.Errorf("tools/call %q on %q: %w", toolName, target.Name, err)
	}
	if len(bytes.TrimSpace(result)) == 0 {
		return "{}", nil
	}
	return string(result), nil
}

func (s *Service) postProbeJSONRPC(ctx context.Context, cfg ConnectorConfig, sessionID string, payload any) (json.RawMessage, string, error) {
	bodyBytes, err := json.Marshal(payload)
	if err != nil {
		return nil, "", fmt.Errorf("marshal request: %w", err)
	}

	req, err := http.NewRequestWithContext(ctx, http.MethodPost, cfg.URL, bytes.NewReader(bodyBytes))
	if err != nil {
		return nil, "", fmt.Errorf("build request: %w", err)
	}
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Accept", "application/json, text/event-stream")
	for k, v := range cfg.Headers {
		if strings.TrimSpace(k) != "" {
			req.Header.Set(k, v)
		}
	}
	if sessionID != "" {
		req.Header.Set("Mcp-Session-Id", sessionID)
	}

	httpClient, _ := s.clientAndPrivacy()
	resp, err := httpClient.Do(req)
	if err != nil {
		return nil, "", err
	}
	defer resp.Body.Close()

	respBytes, err := io.ReadAll(io.LimitReader(resp.Body, maxProbeBodySize))
	if err != nil {
		return nil, "", fmt.Errorf("read response: %w", err)
	}
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return nil, "", fmt.Errorf("HTTP %d: %s", resp.StatusCode, strings.TrimSpace(string(respBytes)))
	}

	jsonBytes := extractJSONRPCBody(resp.Header.Get("Content-Type"), respBytes)
	var rpcResp struct {
		JSONRPC string          `json:"jsonrpc"`
		Result  json.RawMessage `json:"result"`
		Error   *JSONRPCError   `json:"error"`
	}
	if err := json.Unmarshal(jsonBytes, &rpcResp); err != nil {
		return nil, "", fmt.Errorf("decode JSON-RPC response: %w", err)
	}
	if rpcResp.Error != nil {
		return nil, "", fmt.Errorf("RPC error %d: %s", rpcResp.Error.Code, rpcResp.Error.Message)
	}
	return rpcResp.Result, resp.Header.Get("Mcp-Session-Id"), nil
}

func (s *Service) loadConnectorsLocked(ctx context.Context) ([]ConnectorConfig, error) {
	rec, err := s.store.GetSetting(ctx, SettingsKeyConnectors)
	if err != nil {
		if errors.Is(err, store.ErrNotFound) {
			return []ConnectorConfig{}, nil
		}
		return nil, err
	}

	var rawJSON []byte
	if rec.Encrypted {
		if s.keyRing == nil {
			return nil, errors.New("encryption keyring is required to decrypt mcp connectors")
		}
		var env encryptedConnectorsEnvelope
		if err := json.Unmarshal(rec.ValueJSON, &env); err != nil {
			return nil, fmt.Errorf("unmarshal encrypted connectors envelope: %w", err)
		}
		ciphertext, err := base64.StdEncoding.DecodeString(env.Ciphertext)
		if err != nil {
			return nil, fmt.Errorf("decode encrypted connectors base64: %w", err)
		}
		rawJSON, err = s.keyRing.Decrypt(ciphertext, SettingsKeyConnectors)
		if err != nil {
			return nil, fmt.Errorf("decrypt mcp connectors: %w", err)
		}
	} else {
		rawJSON = rec.ValueJSON
	}

	trimmed := bytes.TrimSpace(rawJSON)
	if len(trimmed) == 0 || bytes.Equal(trimmed, []byte("{}")) {
		return []ConnectorConfig{}, nil
	}

	var connectors []ConnectorConfig
	if err := json.Unmarshal(trimmed, &connectors); err != nil {
		return nil, fmt.Errorf("unmarshal mcp connectors: %w", err)
	}
	if connectors == nil {
		connectors = []ConnectorConfig{}
	}
	return connectors, nil
}

func (s *Service) saveConnectorsLocked(ctx context.Context, connectors []ConnectorConfig) error {
	if connectors == nil {
		connectors = []ConnectorConfig{}
	}
	plaintext, err := json.Marshal(connectors)
	if err != nil {
		return fmt.Errorf("marshal mcp connectors: %w", err)
	}
	ciphertext, err := s.keyRing.Encrypt(plaintext, SettingsKeyConnectors)
	if err != nil {
		return fmt.Errorf("encrypt mcp connectors: %w", err)
	}

	envBytes, err := json.Marshal(encryptedConnectorsEnvelope{
		Version:    1,
		Ciphertext: base64.StdEncoding.EncodeToString(ciphertext),
	})
	if err != nil {
		return fmt.Errorf("marshal encrypted connectors envelope: %w", err)
	}
	return s.store.SetSetting(ctx, SettingsKeyConnectors, envBytes, true)
}

// MaskConnector returns a copy of cfg with all header values masked.
func MaskConnector(cfg ConnectorConfig) ConnectorConfig {
	out := cloneConnector(cfg)
	if len(out.Headers) > 0 {
		masked := make(map[string]string, len(out.Headers))
		for k, v := range out.Headers {
			masked[k] = maskSecret(v)
		}
		out.Headers = masked
	}
	return out
}

func readOnlyToolDefinitions() []ToolDefinition {
	return []ToolDefinition{
		{
			Name:        "fleet_list_nodes",
			Description: "Read-only listing of fleet nodes with status, telemetry, and last seen timestamp.",
			InputSchema: map[string]any{
				"type": "object",
				"properties": map[string]any{
					"status": map[string]any{
						"type":        "string",
						"description": "Optional node status filter ('online' or 'offline').",
					},
				},
				"additionalProperties": false,
			},
		},
		{
			Name:        "fleet_list_sessions",
			Description: "Read-only listing of agent sessions across fleet nodes.",
			InputSchema: map[string]any{
				"type": "object",
				"properties": map[string]any{
					"node_id": map[string]any{"type": "string", "description": "Optional node ID filter."},
					"source":  map[string]any{"type": "string", "description": "Optional session source filter."},
					"engine":  map[string]any{"type": "string", "description": "Optional engine filter."},
					"status":  map[string]any{"type": "string", "description": "Optional session status filter."},
					"limit":   map[string]any{"type": "integer", "description": "Maximum sessions to return (default 50, max 200)."},
				},
				"additionalProperties": false,
			},
		},
		{
			Name:        "fleet_list_services",
			Description: "Read-only listing of monitored services attached to fleet nodes.",
			InputSchema: map[string]any{
				"type": "object",
				"properties": map[string]any{
					"node_id": map[string]any{"type": "string", "description": "Optional node ID filter."},
				},
				"additionalProperties": false,
			},
		},
		{
			Name:        "fleet_list_incidents",
			Description: "Read-only listing of service and node monitoring incidents.",
			InputSchema: map[string]any{
				"type": "object",
				"properties": map[string]any{
					"status": map[string]any{"type": "string", "description": "Optional incident status filter ('open' or 'resolved')."},
					"limit":  map[string]any{"type": "integer", "description": "Maximum incidents to return (default 50, max 200)."},
				},
				"additionalProperties": false,
			},
		},
	}
}

func normalizeHeaders(headers map[string]string) map[string]string {
	if headers == nil {
		return nil
	}
	out := make(map[string]string, len(headers))
	for k, v := range headers {
		trimmedKey := strings.TrimSpace(k)
		if trimmedKey == "" {
			continue
		}
		out[trimmedKey] = v
	}
	return out
}

func mergeUpdatedHeaders(incoming, existing map[string]string) map[string]string {
	if incoming == nil {
		if existing == nil {
			return nil
		}
		return maps.Clone(existing)
	}
	out := make(map[string]string, len(incoming))
	for k, v := range incoming {
		trimmedKey := strings.TrimSpace(k)
		if trimmedKey == "" {
			continue
		}
		if existingVal, ok := existing[trimmedKey]; ok && isMaskedHeaderValue(v, existingVal) {
			out[trimmedKey] = existingVal
			continue
		}
		out[trimmedKey] = v
	}
	return out
}

func isMaskedHeaderValue(incoming, existing string) bool {
	if incoming == "" {
		return false
	}
	return incoming == maskSecret(existing) || strings.HasPrefix(incoming, "***")
}

func maskSecret(val string) string {
	if val == "" {
		return ""
	}
	if len(val) <= 4 {
		return "***"
	}
	return "***" + val[len(val)-4:]
}

func cloneConnector(c ConnectorConfig) ConnectorConfig {
	out := c
	if c.Headers != nil {
		out.Headers = maps.Clone(c.Headers)
	}
	if len(c.LastTools) > 0 {
		out.LastTools = append([]ToolDefinition(nil), c.LastTools...)
	}
	if c.LastCheckedAt != nil {
		ts := *c.LastCheckedAt
		out.LastCheckedAt = &ts
	}
	return out
}

func extractJSONRPCBody(contentType string, raw []byte) []byte {
	if !strings.Contains(strings.ToLower(contentType), "text/event-stream") {
		return raw
	}
	normalized := strings.ReplaceAll(string(raw), "\r\n", "\n")
	var (
		dataLines []string
		lastRPC   []byte
		lastAny   []byte
	)
	flush := func() {
		if len(dataLines) == 0 {
			return
		}
		payload := strings.TrimSpace(strings.Join(dataLines, "\n"))
		dataLines = dataLines[:0]
		if payload == "" || payload == "[DONE]" {
			return
		}
		b := []byte(payload)
		var obj map[string]json.RawMessage
		if err := json.Unmarshal(b, &obj); err == nil {
			lastAny = b
			if _, hasResult := obj["result"]; hasResult {
				lastRPC = b
			} else if _, hasErr := obj["error"]; hasErr {
				lastRPC = b
			}
		} else if len(lastAny) == 0 {
			lastAny = b
		}
	}
	for _, line := range strings.Split(normalized, "\n") {
		trimmed := strings.TrimSpace(line)
		if trimmed == "" {
			flush()
			continue
		}
		if strings.HasPrefix(trimmed, "data:") {
			dataLines = append(dataLines, strings.TrimSpace(strings.TrimPrefix(trimmed, "data:")))
		}
	}
	flush()
	if len(lastRPC) > 0 {
		return lastRPC
	}
	if len(lastAny) > 0 {
		return lastAny
	}
	return raw
}

func normalizeRPCID(id json.RawMessage) json.RawMessage {
	trimmed := bytes.TrimSpace(id)
	if len(trimmed) == 0 {
		return json.RawMessage("null")
	}
	return trimmed
}

func rpcErrorResp(id json.RawMessage, code int, message string) JSONRPCResponse {
	return JSONRPCResponse{
		JSONRPC: "2.0",
		ID:      normalizeRPCID(id),
		Error: &JSONRPCError{
			Code:    code,
			Message: message,
		},
	}
}

func clampLimit(limit, def, max int) int {
	if limit <= 0 {
		return def
	}
	if limit > max {
		return max
	}
	return limit
}

func marshalJSONText(v any) (string, error) {
	b, err := json.Marshal(v)
	if err != nil {
		return "", fmt.Errorf("marshal tool result: %w", err)
	}
	return string(b), nil
}
