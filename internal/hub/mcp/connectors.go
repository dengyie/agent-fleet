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
	"time"

	"github.com/dengyie/agent-fleet/internal/hub/monitor"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/google/uuid"
)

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
