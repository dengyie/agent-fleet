package mcp

import (
	"context"
	"crypto/rand"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	hubcrypto "github.com/dengyie/agent-fleet/internal/hub/crypto"
	"github.com/dengyie/agent-fleet/internal/hub/monitor"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

func openMCPTestEnv(t *testing.T) (*store.Store, *hubcrypto.KeyRing, *Service) {
	t.Helper()
	st, err := store.Open(t.TempDir())
	if err != nil {
		t.Fatalf("store.Open: %v", err)
	}
	t.Cleanup(func() {
		if err := st.Close(); err != nil {
			t.Errorf("store.Close: %v", err)
		}
	})

	key := make([]byte, hubcrypto.KeySize)
	if _, err := io.ReadFull(rand.Reader, key); err != nil {
		t.Fatalf("rand key: %v", err)
	}
	kr, err := hubcrypto.NewKeyRing(key)
	if err != nil {
		t.Fatalf("NewKeyRing: %v", err)
	}
	svc := NewService(st, kr)
	svc.SetAllowPrivateForTest(true)
	return st, kr, svc
}

func decodeRPCResponse(t *testing.T, payload any) JSONRPCResponse {
	t.Helper()
	raw, err := json.Marshal(payload)
	if err != nil {
		t.Fatalf("marshal rpc response: %v", err)
	}
	var resp JSONRPCResponse
	if err := json.Unmarshal(raw, &resp); err != nil {
		t.Fatalf("unmarshal rpc response: %v", err)
	}
	return resp
}

func TestJSONRPCInitializeAndToolsList(t *testing.T) {
	_, _, svc := openMCPTestEnv(t)
	ctx := context.Background()

	// initialize
	status, payload := svc.HandleJSONRPC(ctx, []byte(`{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}`))
	if status != http.StatusOK {
		t.Fatalf("initialize status = %d, want %d", status, http.StatusOK)
	}
	resp := decodeRPCResponse(t, payload)
	if resp.Error != nil {
		t.Fatalf("unexpected initialize error: %+v", resp.Error)
	}
	if string(resp.ID) != "1" {
		t.Fatalf("initialize id = %s, want 1", string(resp.ID))
	}

	rawResult, err := json.Marshal(resp.Result)
	if err != nil {
		t.Fatalf("marshal result: %v", err)
	}
	var initRes struct {
		ProtocolVersion string `json:"protocolVersion"`
		Capabilities    struct {
			Tools map[string]any `json:"tools"`
		} `json:"capabilities"`
		ServerInfo struct {
			Name    string `json:"name"`
			Version string `json:"version"`
		} `json:"serverInfo"`
	}
	if err := json.Unmarshal(rawResult, &initRes); err != nil {
		t.Fatalf("unmarshal init result: %v", err)
	}
	if initRes.ProtocolVersion != MCPProtocolVersion {
		t.Fatalf("protocolVersion = %q, want %q", initRes.ProtocolVersion, MCPProtocolVersion)
	}
	if initRes.Capabilities.Tools == nil {
		t.Fatalf("expected capabilities.tools object, got nil")
	}
	if initRes.ServerInfo.Name != "agent-fleet-mcp" || initRes.ServerInfo.Version != "6.0.0" {
		t.Fatalf("serverInfo = %+v", initRes.ServerInfo)
	}

	// notifications/initialized
	status, payload = svc.HandleJSONRPC(ctx, []byte(`{"jsonrpc":"2.0","method":"notifications/initialized"}`))
	if status != http.StatusNoContent {
		t.Fatalf("notifications/initialized status = %d, want %d", status, http.StatusNoContent)
	}
	if payload != nil {
		t.Fatalf("notifications/initialized payload = %#v, want nil", payload)
	}

	// tools/list
	status, payload = svc.HandleJSONRPC(ctx, []byte(`{"jsonrpc":"2.0","id":"list-1","method":"tools/list"}`))
	if status != http.StatusOK {
		t.Fatalf("tools/list status = %d, want %d", status, http.StatusOK)
	}
	resp = decodeRPCResponse(t, payload)
	if resp.Error != nil {
		t.Fatalf("unexpected tools/list error: %+v", resp.Error)
	}

	rawTools, _ := json.Marshal(resp.Result)
	var listRes struct {
		Tools []ToolDefinition `json:"tools"`
	}
	if err := json.Unmarshal(rawTools, &listRes); err != nil {
		t.Fatalf("unmarshal tools/list result: %v", err)
	}
	wantNames := map[string]bool{
		"fleet_list_nodes":     true,
		"fleet_list_sessions":  true,
		"fleet_list_services":  true,
		"fleet_list_incidents": true,
	}
	if len(listRes.Tools) != len(wantNames) {
		t.Fatalf("tools/list count = %d, want %d", len(listRes.Tools), len(wantNames))
	}
	for _, tool := range listRes.Tools {
		if !wantNames[tool.Name] {
			t.Fatalf("unexpected tool in tools/list: %q", tool.Name)
		}
		if tool.InputSchema == nil {
			t.Fatalf("tool %q missing inputSchema", tool.Name)
		}
	}
}

func TestJSONRPCToolsCallReadOnlyAndErrors(t *testing.T) {
	st, _, svc := openMCPTestEnv(t)
	ctx := context.Background()

	now := time.Now().UTC()
	if _, err := st.UpsertNode(ctx, store.NodeRecord{
		ID:        "node-1",
		Name:      "alpha",
		PublicKey: "super-secret-public-key",
		Status:    "online",
		Telemetry: protocol.NodeTelemetry{
			Hostname: "alpha.local",
			OS:       "linux",
			Arch:     "amd64",
		},
		LastSeenAt: &now,
	}); err != nil {
		t.Fatalf("UpsertNode 1: %v", err)
	}
	if _, err := st.UpsertNode(ctx, store.NodeRecord{
		ID:        "node-2",
		Name:      "beta",
		PublicKey: "pub-2",
		Status:    "offline",
	}); err != nil {
		t.Fatalf("UpsertNode 2: %v", err)
	}

	if _, err := st.UpsertSession(ctx, store.SessionRecord{
		ID:      "sess-1",
		NodeID:  "node-1",
		Source:  protocol.SourceNativeAgent,
		Engine:  protocol.EngineClaudeCode,
		WorkDir: "/secret/host/repo",
		Title:   "Refactor MCP",
		Status:  protocol.StatusRunning,
	}); err != nil {
		t.Fatalf("UpsertSession: %v", err)
	}

	svcRec, err := st.UpsertService(ctx, store.ServiceRecord{
		ID:     "svc-1",
		NodeID: "node-1",
		Name:   "api-health",
		Kind:   "http",
		Target: "http://127.0.0.1:8080/healthz",
		Status: "down",
	})
	if err != nil {
		t.Fatalf("UpsertService: %v", err)
	}

	if _, err := st.CreateIncident(ctx, store.IncidentRecord{
		ID:        "inc-1",
		ServiceID: svcRec.ID,
		NodeID:    "node-1",
		Severity:  "critical",
		Title:     "api-health down",
		Summary:   "503 response",
		Status:    "open",
	}); err != nil {
		t.Fatalf("CreateIncident: %v", err)
	}

	callTool := func(id int, name string, args string) string {
		t.Helper()
		reqBody, err := json.Marshal(map[string]any{
			"jsonrpc": "2.0",
			"id":      id,
			"method":  "tools/call",
			"params": map[string]any{
				"name":      name,
				"arguments": json.RawMessage(args),
			},
		})
		if err != nil {
			t.Fatalf("marshal request: %v", err)
		}
		status, payload := svc.HandleJSONRPC(ctx, reqBody)
		if status != http.StatusOK {
			t.Fatalf("%s HTTP status = %d, want 200", name, status)
		}
		resp := decodeRPCResponse(t, payload)
		if resp.Error != nil {
			t.Fatalf("%s unexpected RPC error: %+v", name, resp.Error)
		}
		rawRes, _ := json.Marshal(resp.Result)
		var callRes ToolCallResult
		if err := json.Unmarshal(rawRes, &callRes); err != nil {
			t.Fatalf("%s unmarshal ToolCallResult: %v", name, err)
		}
		if len(callRes.Content) != 1 || callRes.Content[0].Type != "text" {
			t.Fatalf("%s unexpected content: %+v", name, callRes.Content)
		}
		return callRes.Content[0].Text
	}

	// fleet_list_nodes with status filter
	nodesText := callTool(10, "fleet_list_nodes", `{"status":"online"}`)
	if strings.Contains(nodesText, "super-secret-public-key") {
		t.Fatalf("fleet_list_nodes leaked public_key")
	}
	var nodesOut struct {
		Count int              `json:"count"`
		Nodes []map[string]any `json:"nodes"`
	}
	if err := json.Unmarshal([]byte(nodesText), &nodesOut); err != nil {
		t.Fatalf("decode nodes output: %v", err)
	}
	if nodesOut.Count != 1 || nodesOut.Nodes[0]["id"] != "node-1" {
		t.Fatalf("unexpected nodes output: %+v", nodesOut)
	}

	// fleet_list_sessions
	sessionsText := callTool(11, "fleet_list_sessions", `{"node_id":"node-1"}`)
	if strings.Contains(sessionsText, "work_dir") || strings.Contains(sessionsText, "/secret/host/repo") {
		t.Fatalf("fleet_list_sessions leaked work_dir: %s", sessionsText)
	}
	var sessOut struct {
		Count    int                   `json:"count"`
		Sessions []store.SessionRecord `json:"sessions"`
	}
	if err := json.Unmarshal([]byte(sessionsText), &sessOut); err != nil {
		t.Fatalf("decode sessions output: %v", err)
	}
	if sessOut.Count != 1 || sessOut.Sessions[0].ID != "sess-1" {
		t.Fatalf("unexpected sessions output: %+v", sessOut)
	}

	// fleet_list_services
	servicesText := callTool(12, "fleet_list_services", `{}`)
	var svcOut struct {
		Count    int                   `json:"count"`
		Services []store.ServiceRecord `json:"services"`
	}
	if err := json.Unmarshal([]byte(servicesText), &svcOut); err != nil {
		t.Fatalf("decode services output: %v", err)
	}
	if svcOut.Count != 1 || svcOut.Services[0].Name != "api-health" {
		t.Fatalf("unexpected services output: %+v", svcOut)
	}

	// fleet_list_incidents
	incText := callTool(13, "fleet_list_incidents", `{"status":"open"}`)
	var incOut struct {
		Count     int                    `json:"count"`
		Incidents []store.IncidentRecord `json:"incidents"`
	}
	if err := json.Unmarshal([]byte(incText), &incOut); err != nil {
		t.Fatalf("decode incidents output: %v", err)
	}
	if incOut.Count != 1 || incOut.Incidents[0].Title != "api-health down" {
		t.Fatalf("unexpected incidents output: %+v", incOut)
	}

	// Error handling: unknown method
	status, payload := svc.HandleJSONRPC(ctx, []byte(`{"jsonrpc":"2.0","id":20,"method":"tools/write"}`))
	if status != http.StatusOK {
		t.Fatalf("unknown method status = %d, want 200", status)
	}
	errResp := decodeRPCResponse(t, payload)
	if errResp.Error == nil || errResp.Error.Code != codeMethodNotFound {
		t.Fatalf("expected method not found (-32601), got %+v", errResp.Error)
	}

	// Error handling: unknown or write tool
	for _, disallowed := range []string{"fleet_delete_node", "dispatch_agent_message", "unknown_tool"} {
		body, _ := json.Marshal(map[string]any{
			"jsonrpc": "2.0",
			"id":      21,
			"method":  "tools/call",
			"params": map[string]any{
				"name":      disallowed,
				"arguments": map[string]any{},
			},
		})
		_, payload = svc.HandleJSONRPC(ctx, body)
		errResp = decodeRPCResponse(t, payload)
		if errResp.Error == nil || errResp.Error.Code != codeInvalidParams {
			t.Fatalf("tool %q expected invalid params (-32602), got %+v", disallowed, errResp.Error)
		}
	}

	// Error handling: malformed JSON
	status, payload = svc.HandleJSONRPC(ctx, []byte(`{invalid-json`))
	if status != http.StatusBadRequest {
		t.Fatalf("parse error HTTP status = %d, want 400", status)
	}
	errResp = decodeRPCResponse(t, payload)
	if errResp.Error == nil || errResp.Error.Code != codeParseError {
		t.Fatalf("expected parse error (-32700), got %+v", errResp.Error)
	}
}

func TestEncryptedConnectorCRUDAndProbe(t *testing.T) {
	st, _, svc := openMCPTestEnv(t)
	ctx := context.Background()

	// Reject non-http/https schemes.
	if _, err := svc.UpsertConnector(ctx, ConnectorConfig{
		Name: "bad-scheme",
		URL:  "file:///etc/passwd",
	}); err == nil {
		t.Fatalf("expected error for non-http/https URL scheme")
	}

	var initCount atomic.Int32
	var listCount atomic.Int32
	mockMCP := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost {
			http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
			return
		}
		if gotAuth := r.Header.Get("Authorization"); gotAuth != "Bearer secret-token-7890" {
			http.Error(w, "unauthorized: "+gotAuth, http.StatusUnauthorized)
			return
		}
		if gotCustom := r.Header.Get("X-Tenant"); gotCustom != "acme" {
			http.Error(w, "missing tenant header", http.StatusBadRequest)
			return
		}

		var req JSONRPCRequest
		if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
			http.Error(w, err.Error(), http.StatusBadRequest)
			return
		}

		w.Header().Set("Content-Type", "application/json")
		switch req.Method {
		case "initialize":
			initCount.Add(1)
			w.Header().Set("Mcp-Session-Id", "sess-ext-42")
			_ = json.NewEncoder(w).Encode(JSONRPCResponse{
				JSONRPC: "2.0",
				ID:      req.ID,
				Result: map[string]any{
					"protocolVersion": MCPProtocolVersion,
					"capabilities":    map[string]any{"tools": map[string]any{}},
					"serverInfo":      map[string]any{"name": "mock-external", "version": "1.0.0"},
				},
			})
		case "tools/list":
			if r.Header.Get("Mcp-Session-Id") != "sess-ext-42" {
				http.Error(w, "missing Mcp-Session-Id", http.StatusBadRequest)
				return
			}
			listCount.Add(1)
			_ = json.NewEncoder(w).Encode(JSONRPCResponse{
				JSONRPC: "2.0",
				ID:      req.ID,
				Result: map[string]any{
					"tools": []map[string]any{
						{"name": "ext_one", "description": "first", "inputSchema": map[string]any{"type": "object"}},
						{"name": "ext_two", "description": "second", "inputSchema": map[string]any{"type": "object"}},
					},
				},
			})
		default:
			http.Error(w, "unexpected method "+req.Method, http.StatusBadRequest)
		}
	}))
	defer mockMCP.Close()

	// Create connector.
	created, err := svc.UpsertConnector(ctx, ConnectorConfig{
		Name:    "External GitHub MCP",
		URL:     mockMCP.URL + "/mcp",
		Enabled: true,
		Headers: map[string]string{
			"Authorization": "Bearer secret-token-7890",
			"X-Tenant":      "acme",
		},
	})
	if err != nil {
		t.Fatalf("UpsertConnector create: %v", err)
	}
	if created.ID == "" {
		t.Fatalf("expected generated connector ID")
	}

	// Verify setting is stored encrypted and does not leak secrets in plaintext.
	rawSetting, err := st.GetSetting(ctx, SettingsKeyConnectors)
	if err != nil {
		t.Fatalf("GetSetting: %v", err)
	}
	if !rawSetting.Encrypted {
		t.Fatalf("expected %s to be marked encrypted", SettingsKeyConnectors)
	}
	if strings.Contains(string(rawSetting.ValueJSON), "secret-token-7890") {
		t.Fatalf("encrypted setting leaked plaintext token: %s", string(rawSetting.ValueJSON))
	}

	// Verify masked GET hides secrets while unmasked returns full secrets.
	maskedList, err := svc.ListConnectors(ctx, true)
	if err != nil {
		t.Fatalf("ListConnectors masked: %v", err)
	}
	if len(maskedList) != 1 {
		t.Fatalf("maskedList len = %d, want 1", len(maskedList))
	}
	if maskedList[0].Headers["Authorization"] != "***7890" {
		t.Fatalf("masked Authorization = %q, want ***7890", maskedList[0].Headers["Authorization"])
	}
	if maskedList[0].Headers["X-Tenant"] != "***" {
		t.Fatalf("masked X-Tenant = %q, want ***", maskedList[0].Headers["X-Tenant"])
	}

	// Update connector submitting masked headers + renamed Name -> secret headers must be preserved!
	updated, err := svc.UpsertConnector(ctx, ConnectorConfig{
		ID:      created.ID,
		Name:    "External GitHub MCP v2",
		URL:     created.URL,
		Enabled: true,
		Headers: maskedList[0].Headers,
	})
	if err != nil {
		t.Fatalf("UpsertConnector update with masked headers: %v", err)
	}
	if updated.Headers["Authorization"] != "Bearer secret-token-7890" || updated.Headers["X-Tenant"] != "acme" {
		t.Fatalf("expected preserved headers on update, got %+v", updated.Headers)
	}

	// Update connector with nil headers -> also preserves existing headers.
	if _, err := svc.UpsertConnector(ctx, ConnectorConfig{
		ID:      created.ID,
		Name:    "External GitHub MCP v3",
		URL:     created.URL,
		Enabled: true,
	}); err != nil {
		t.Fatalf("UpsertConnector update with nil headers: %v", err)
	}

	unmaskedList, err := svc.ListConnectors(ctx, false)
	if err != nil {
		t.Fatalf("ListConnectors unmasked: %v", err)
	}
	if unmaskedList[0].Name != "External GitHub MCP v3" {
		t.Fatalf("name = %q, want External GitHub MCP v3", unmaskedList[0].Name)
	}
	if unmaskedList[0].Headers["Authorization"] != "Bearer secret-token-7890" {
		t.Fatalf("unmasked Authorization = %q", unmaskedList[0].Headers["Authorization"])
	}

	// Live ProbeConnector against mock httptest.NewServer.
	probed, err := svc.ProbeConnector(ctx, created.ID)
	if err != nil {
		t.Fatalf("ProbeConnector: %v", err)
	}
	if initCount.Load() != 1 || listCount.Load() != 1 {
		t.Fatalf("expected 1 initialize and 1 tools/list call, got %d / %d", initCount.Load(), listCount.Load())
	}
	if probed.LastStatus != "ok" || probed.LastToolsCount != 2 || probed.LastCheckedAt == nil {
		t.Fatalf("unexpected probed state: %+v", probed)
	}

	// Verify probe status persisted in store.
	persisted, err := svc.ListConnectors(ctx, true)
	if err != nil {
		t.Fatalf("ListConnectors after probe: %v", err)
	}
	if persisted[0].LastStatus != "ok" || persisted[0].LastToolsCount != 2 {
		t.Fatalf("probe state not persisted: %+v", persisted[0])
	}

	// Failing probe persists error status and resets LastToolsCount.
	failingServer := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		http.Error(w, "backend down", http.StatusServiceUnavailable)
	}))
	defer failingServer.Close()

	badConn, err := svc.UpsertConnector(ctx, ConnectorConfig{
		Name:    "Failing MCP",
		URL:     failingServer.URL,
		Enabled: true,
	})
	if err != nil {
		t.Fatalf("UpsertConnector failing: %v", err)
	}
	failedProbe, probeErr := svc.ProbeConnector(ctx, badConn.ID)
	if probeErr == nil {
		t.Fatalf("expected ProbeConnector error for 503 endpoint")
	}
	if !strings.HasPrefix(failedProbe.LastStatus, "error:") || failedProbe.LastToolsCount != 0 || failedProbe.LastCheckedAt == nil {
		t.Fatalf("unexpected failed probe state: %+v", failedProbe)
	}

	// Delete connector.
	if err := svc.DeleteConnector(ctx, created.ID); err != nil {
		t.Fatalf("DeleteConnector: %v", err)
	}
	if err := svc.DeleteConnector(ctx, created.ID); !errors.Is(err, store.ErrNotFound) {
		t.Fatalf("expected store.ErrNotFound deleting missing connector, got %v", err)
	}
}

func TestMCPConnectorSSRFBlocked(t *testing.T) {
	st, kr, _ := openMCPTestEnv(t)
	prodSvc := NewService(st, kr) // allowPrivate == false
	ctx := context.Background()

	for _, badURL := range []string{
		"http://169.254.169.254/latest/meta-data/",
		"http://127.0.0.1:8080/mcp",
		"http://10.0.0.1/mcp",
	} {
		_, err := prodSvc.UpsertConnector(ctx, ConnectorConfig{
			Name:    "ssrf-test",
			URL:     badURL,
			Enabled: true,
		})
		if !errors.Is(err, monitor.ErrSSRFBlocked) {
			t.Fatalf("expected ErrSSRFBlocked for %q, got %v", badURL, err)
		}
	}
}
