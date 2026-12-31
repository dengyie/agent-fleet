package api_test

import (
	"context"
	"encoding/json"
	"net/http"
	"path/filepath"
	"strings"
	"testing"

	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestRenameSessionEndpoint(t *testing.T) {
	env := newTestEnv(t)
	nodeID, _, _, sseEvents := setupAdminAndNodeWS(t, env)
	ctx := context.Background()

	orig, err := env.app.Store().UpsertSession(ctx, store.SessionRecord{
		ID:      "sess-w8-api-rename",
		NodeID:  nodeID,
		Source:  protocol.SourceNativeAgent,
		Engine:  protocol.EngineCodex,
		Project: "agent-fleet",
		Title:   "Old Session Title",
		Status:  protocol.StatusIdle,
	})
	if err != nil {
		t.Fatalf("UpsertSession: %v", err)
	}

	// Happy path: trims whitespace, broadcasts session.updated SSE, records audit.
	resp, data := doJSONReq(t, env.client, http.MethodPatch, env.srv.URL+"/api/v1/sessions/"+orig.ID, map[string]any{
		"title": "  Wave 8 Renamed Session  ",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("PATCH /sessions/{id} expected 200, got %d: %s", resp.StatusCode, data)
	}
	var renameOut struct {
		Session struct {
			ID    string `json:"id"`
			Title string `json:"title"`
		} `json:"session"`
	}
	if err := json.Unmarshal(data, &renameOut); err != nil {
		t.Fatalf("unmarshal rename response: %v", err)
	}
	if renameOut.Session.ID != orig.ID || renameOut.Session.Title != "Wave 8 Renamed Session" {
		t.Fatalf("unexpected rename response: %+v", renameOut)
	}

	waitForSSE(t, sseEvents, "session.updated", "Wave 8 Renamed Session")

	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions/"+orig.ID, nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("GET /sessions/{id} expected 200, got %d: %s", resp.StatusCode, data)
	}
	if !strings.Contains(string(data), "Wave 8 Renamed Session") {
		t.Fatalf("GET /sessions/{id} did not reflect renamed title: %s", data)
	}

	coreDB := openTestSQLiteReadOnly(t, filepath.Join(env.dataDir, "fleet.db"))
	var auditDetail string
	if err := coreDB.QueryRow(
		`SELECT detail_json FROM audit_log WHERE action = 'session.rename' AND target_id = ? ORDER BY id DESC LIMIT 1`,
		orig.ID,
	).Scan(&auditDetail); err != nil {
		t.Fatalf("query session.rename audit: %v", err)
	}
	if !strings.Contains(auditDetail, "Old Session Title") || !strings.Contains(auditDetail, "Wave 8 Renamed Session") {
		t.Fatalf("unexpected session.rename audit detail: %s", auditDetail)
	}

	// Validation cases.
	badCases := []struct {
		name string
		body any
		code string
	}{
		{"whitespace_only", map[string]any{"title": "   \t  "}, "invalid_request"},
		{"too_long", map[string]any{"title": strings.Repeat("a", 201)}, "invalid_request"},
		{"control_char", map[string]any{"title": "bad\ntitle"}, "invalid_request"},
	}
	for _, tc := range badCases {
		resp, data = doJSONReq(t, env.client, http.MethodPatch, env.srv.URL+"/api/v1/sessions/"+orig.ID, tc.body, nil)
		if resp.StatusCode != http.StatusBadRequest || !strings.Contains(string(data), tc.code) {
			t.Fatalf("%s: expected 400 %s, got %d: %s", tc.name, tc.code, resp.StatusCode, data)
		}
	}

	// Invalid JSON.
	req, err := http.NewRequest(http.MethodPatch, env.srv.URL+"/api/v1/sessions/"+orig.ID, strings.NewReader("{bad json"))
	if err != nil {
		t.Fatalf("NewRequest: %v", err)
	}
	req.Header.Set("Content-Type", "application/json")
	resp, err = env.client.Do(req)
	if err != nil {
		t.Fatalf("Do invalid JSON: %v", err)
	}
	_ = resp.Body.Close()
	if resp.StatusCode != http.StatusBadRequest {
		t.Fatalf("invalid_json: expected 400, got %d", resp.StatusCode)
	}

	// Missing session -> 404.
	resp, data = doJSONReq(t, env.client, http.MethodPatch, env.srv.URL+"/api/v1/sessions/does-not-exist", map[string]any{
		"title": "Valid Title",
	}, nil)
	if resp.StatusCode != http.StatusNotFound || !strings.Contains(string(data), "not_found") {
		t.Fatalf("missing session: expected 404 not_found, got %d: %s", resp.StatusCode, data)
	}
}

func TestDispatchSessionCommandMarksRunningWhenClaimLost(t *testing.T) {
	env := newTestEnv(t)
	nodeID, _, _, sseEvents := setupAdminAndNodeWS(t, env)
	ctx := context.Background()

	sess, err := env.app.Store().UpsertSession(ctx, store.SessionRecord{
		ID:      "sess-w8-claim-lost",
		NodeID:  nodeID,
		Source:  protocol.SourceNativeAgent,
		Engine:  protocol.EngineClaudeCode,
		Project: "agent-fleet",
		Title:   "Claim Lost Test",
		Status:  protocol.StatusIdle,
	})
	if err != nil {
		t.Fatalf("UpsertSession: %v", err)
	}

	if _, err := env.app.Store().CreateUser(ctx, store.User{
		ID:           "op-w8-claim-lost",
		Username:     "op-w8-claim-lost",
		PasswordHash: "test-hash",
	}); err != nil {
		t.Fatalf("CreateUser: %v", err)
	}

	op, err := store.AcceptSessionMessageOperation(ctx, env.app.Store(), store.AcceptSessionMessageInput{
		OperatorID:  "op-w8-claim-lost",
		SessionID:   sess.ID,
		ClientToken: "w8-claim-lost-tok",
		Text:        "hello",
	})
	if err != nil {
		t.Fatalf("AcceptSessionMessageOperation: %v", err)
	}
	if op.Command == nil {
		t.Fatalf("expected accepted operation to create a command, got %+v", op)
	}
	claimed, err := env.app.Store().ClaimSessionMessageDispatch(ctx, op.Command.ID)
	if err != nil || !claimed {
		t.Fatalf("ClaimSessionMessageDispatch: claimed=%v err=%v", claimed, err)
	}
	if err := env.app.Store().UpdateCommandStatus(ctx, op.Command.ID, "dispatched", "", "", nil, nil); err != nil {
		t.Fatalf("UpdateCommandStatus dispatched: %v", err)
	}

	// Simulate reconnect replay having already won ClaimSessionMessageDispatch and
	// marked the command dispatched before MarkSessionRunningForCommand ran.
	dispatched, err := env.app.Server().DispatchSessionCommand(ctx, *op.Command)
	if err != nil {
		t.Fatalf("DispatchSessionCommand returned unexpected err: %v", err)
	}
	if dispatched {
		t.Fatalf("expected dispatched=false when claim was already won")
	}

	updated, err := env.app.Store().GetSession(ctx, sess.ID)
	if err != nil {
		t.Fatalf("GetSession: %v", err)
	}
	if updated.Status != protocol.StatusRunning {
		t.Fatalf("expected session status=%q after lost-claim sync, got %q", protocol.StatusRunning, updated.Status)
	}
	waitForSSE(t, sseEvents, "session.updated", `"running"`)
}
