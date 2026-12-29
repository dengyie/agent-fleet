package api_test

import (
	"context"
	"crypto/sha256"
	"database/sql"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/cookiejar"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/coder/websocket"
	"github.com/dengyie/agent-fleet/internal/hub"
	"github.com/dengyie/agent-fleet/internal/hub/api"
	"github.com/dengyie/agent-fleet/internal/hub/auth"
	"github.com/dengyie/agent-fleet/internal/hub/config"
	hubcrypto "github.com/dengyie/agent-fleet/internal/hub/crypto"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
	_ "modernc.org/sqlite"
)

func waitForSSEEvent(t *testing.T, ch <-chan string, want string, timeout time.Duration) string {
	t.Helper()
	deadline := time.After(timeout)
	for {
		select {
		case raw := <-ch:
			if strings.HasPrefix(raw, want+":") || raw == want {
				return raw
			}
		case <-deadline:
			t.Fatalf("timed out waiting for SSE event %q", want)
			return ""
		}
	}
}

func TestFrameCommandResultTerminalTransitions(t *testing.T) {
	env := newTestEnv(t)
	nodeID, _, sendFrame, _ := setupAdminAndNodeWS(t, env)
	ctx := context.Background()

	cases := []struct {
		name       string
		result     string
		wantStatus protocol.SessionStatus
	}{
		{name: "cancelled", result: "cancelled", wantStatus: protocol.StatusIdle},
		{name: "rejected", result: "rejected", wantStatus: protocol.StatusIdle},
		{name: "timed_out", result: "timed_out", wantStatus: protocol.StatusError},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			sessID := "sess-res-" + tc.name
			cmdID := "cmd-res-" + tc.name
			if _, err := env.app.Store().UpsertSession(ctx, store.SessionRecord{
				ID:        sessID,
				NodeID:    nodeID,
				Source:    protocol.SourceNativeAgent,
				Engine:    protocol.EngineCodex,
				Project:   "proj",
				Title:     tc.name,
				Status:    protocol.StatusRunning,
				UpdatedAt: time.Now().UTC(),
			}); err != nil {
				t.Fatalf("UpsertSession: %v", err)
			}
			if _, _, err := env.app.Store().CreateOrGetCommand(ctx, store.CommandRecord{
				ID:          cmdID,
				ClientToken: cmdID,
				NodeID:      nodeID,
				SessionID:   sessID,
				Action:      "session.send",
				Status:      "running",
			}); err != nil {
				t.Fatalf("CreateOrGetCommand: %v", err)
			}

			sendFrame(protocol.FrameCommandResult, "f-"+tc.name, protocol.CommandResult{
				CommandID:  cmdID,
				SessionID:  sessID,
				Status:     tc.result,
				Message:    tc.name + " message",
				FinishedAt: time.Now().UTC(),
			})

			deadline := time.Now().Add(3 * time.Second)
			for time.Now().Before(deadline) {
				got, err := env.app.Store().GetSession(ctx, sessID)
				if err == nil && got.Status == tc.wantStatus {
					return
				}
				time.Sleep(15 * time.Millisecond)
			}
			got, _ := env.app.Store().GetSession(ctx, sessID)
			t.Fatalf("session status = %q, want %q", got.Status, tc.wantStatus)
		})
	}
}

func TestCrossNodeSpoofingRejectedForWorkflowLogAndAGYLogin(t *testing.T) {
	env := newTestEnv(t)
	nodeA, _, sendFrameA, sseEvents := setupAdminAndNodeWS(t, env)
	ctx := context.Background()

	// Seed a workflow job owned by a DIFFERENT node.
	otherNode := "node-owner-other"
	if _, err := env.app.Store().UpsertNode(ctx, store.NodeRecord{
		ID:        otherNode,
		Name:      "other-node",
		PublicKey: "pub-other",
		Status:    "online",
	}); err != nil {
		t.Fatalf("UpsertNode other: %v", err)
	}
	job, steps, err := env.app.Store().CreateJobWithSteps(ctx, store.JobRecord{
		ID:     "job-other-owned",
		Title:  "Other Node Job",
		Kind:   "task",
		NodeID: otherNode,
		Status: "running",
	}, []store.JobStepRecord{
		{ID: "step-other-1", StepIndex: 0, StepKey: "s1", Name: "S1", NodeID: otherNode, Status: "running"},
	})
	if err != nil {
		t.Fatalf("CreateJobWithSteps: %v", err)
	}

	// Spoofed workflow.step_log from nodeA must be dropped (not published on SSE).
	sendFrameA(protocol.FrameWorkflowStepLog, "f-spoof-wf", protocol.WorkflowStepLogPayload{
		JobID:  job.ID,
		StepID: steps[0].ID,
		Text:   "spoofed log line",
	})
	// Spoofed agy.login.event claiming otherNode must be dropped.
	sendFrameA(protocol.FrameAGYLoginEvent, "f-spoof-agy", protocol.AGYLoginEventPayload{
		NodeID:       otherNode,
		Slot:         1,
		SessionToken: "tok-spoof",
		Event:        "error",
	})
	// Legitimate agy.login.event from nodeA must be delivered with nodeA ID.
	sendFrameA(protocol.FrameAGYLoginEvent, "f-ok-agy", protocol.AGYLoginEventPayload{
		NodeID:       nodeA,
		Slot:         1,
		SessionToken: "tok-ok",
		Event:        "url",
	})

	got := waitForSSEEvent(t, sseEvents, "agy.login.event", 3*time.Second)
	if strings.Contains(got, otherNode) {
		t.Fatalf("spoofed agy.login.event for %s leaked to SSE: %s", otherNode, got)
	}
	if !strings.Contains(got, nodeA) {
		t.Fatalf("expected legitimate agy.login.event for %s, got: %s", nodeA, got)
	}

	// Ensure no spoofed workflow.step_log leaked into SSE queue.
	for {
		select {
		case ev := <-sseEvents:
			if strings.HasPrefix(ev, "workflow.step_log") && strings.Contains(ev, "spoofed log line") {
				t.Fatalf("spoofed workflow.step_log leaked to SSE: %s", ev)
			}
		default:
			return
		}
	}
}

func TestDrainPromptQueueOnceDoesNotClobberAlreadyClaimedCommand(t *testing.T) {
	env := newTestEnv(t)
	nodeID, _, sendFrame, _ := setupAdminAndNodeWS(t, env)
	ctx := context.Background()

	sessID := "sess-drain-race"
	if _, err := env.app.Store().UpsertSession(ctx, store.SessionRecord{
		ID:        sessID,
		NodeID:    nodeID,
		Source:    protocol.SourceNativeAgent,
		Engine:    protocol.EngineCodex,
		Project:   "proj",
		Title:     "Drain Race",
		Status:    protocol.StatusRunning,
		UpdatedAt: time.Now().UTC(),
	}); err != nil {
		t.Fatalf("UpsertSession: %v", err)
	}
	if _, _, err := env.app.Store().CreateOrGetCommand(ctx, store.CommandRecord{
		ID:          "cmd-first",
		ClientToken: "cmd-first",
		NodeID:      nodeID,
		SessionID:   sessID,
		Action:      "session.send",
		Status:      "running",
	}); err != nil {
		t.Fatalf("CreateOrGetCommand first: %v", err)
	}

	// Queue a follow-up prompt via API.
	resp, data := doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/"+sessID+"/queue", map[string]any{
		"prompt": "next turn prompt",
	}, nil)
	if resp.StatusCode != http.StatusOK && resp.StatusCode != http.StatusCreated {
		t.Fatalf("enqueue prompt failed: %d %s", resp.StatusCode, data)
	}

	rawDB, err := sql.Open("sqlite", filepath.Join(env.dataDir, "fleet.db"))
	if err != nil {
		t.Fatalf("sql.Open fleet.db: %v", err)
	}
	defer rawDB.Close()

	// Deterministically simulate a concurrent caller claiming the newly inserted session.send
	// command before ClaimSessionMessageDispatch executes inside tryDispatchCommandDetailed.
	if _, err := rawDB.ExecContext(ctx, `
		CREATE TRIGGER test_claim_next_send
		AFTER INSERT ON commands
		WHEN NEW.action = 'session.send' AND NEW.status = 'pending'
		BEGIN
			UPDATE commands SET status = 'running' WHERE id = NEW.id;
		END;
	`); err != nil {
		t.Fatalf("create test trigger: %v", err)
	}

	// Finishing cmd-first triggers drainPromptQueueOnce -> ClaimSessionMessageDispatch returns false.
	sendFrame(protocol.FrameCommandResult, "f-finish-first", protocol.CommandResult{
		CommandID:  "cmd-first",
		SessionID:  sessID,
		Status:     "succeeded",
		FinishedAt: time.Now().UTC(),
	})

	// Wait briefly for drainPromptQueueOnce to execute.
	deadline := time.Now().Add(3 * time.Second)
	for time.Now().Before(deadline) {
		var count int
		if err := rawDB.QueryRowContext(ctx, `SELECT COUNT(*) FROM commands WHERE session_id = ?`, sessID).Scan(&count); err == nil && count >= 2 {
			break
		}
		time.Sleep(20 * time.Millisecond)
	}

	// Session must remain running (not clobbered back to idle).
	got, err := env.app.Store().GetSession(ctx, sessID)
	if err != nil {
		t.Fatalf("GetSession: %v", err)
	}
	if got.Status != protocol.StatusRunning {
		t.Fatalf("session status was clobbered to %q, want %q", got.Status, protocol.StatusRunning)
	}
}

func TestOpenSessionTerminalDeliversEarlyOutputBeforeRPCReply(t *testing.T) {
	env := newTestEnv(t)
	nodeID, wsConn, sendFrame, sseEvents := setupAdminAndNodeWS(t, env)
	ctx := context.Background()

	sessID := "sess-term-early"
	if _, err := env.app.Store().UpsertSession(ctx, store.SessionRecord{
		ID:        sessID,
		NodeID:    nodeID,
		Source:    protocol.SourceNativeAgent,
		Engine:    protocol.EngineCodex,
		Project:   "proj",
		WorkDir:   t.TempDir(),
		Title:     "Early Terminal Output",
		Status:    protocol.StatusIdle,
		UpdatedAt: time.Now().UTC(),
	}); err != nil {
		t.Fatalf("UpsertSession: %v", err)
	}

	wsCtx, wsCancel := context.WithCancel(ctx)
	defer wsCancel()
	startWSNodeRPCResponder(t, wsCtx, wsConn, env.hubPubKey, sendFrame, nil, func(method string, params json.RawMessage) protocol.RPCResponse {
		if method != "terminal.open" {
			return protocol.RPCResponse{OK: false, Error: "unexpected method"}
		}
		var req protocol.TerminalOpenRequest
		_ = json.Unmarshal(params, &req)
		// Emit output BEFORE returning the terminal.open RPC response.
		sendFrame(protocol.FrameTerminalOutput, "term-early-out", protocol.TerminalOutputPayload{
			TerminalID: req.TerminalID,
			SessionID:  req.SessionID,
			Seq:        1,
			DataB64:    base64.StdEncoding.EncodeToString([]byte("early-banner\r\n")),
		})
		time.Sleep(40 * time.Millisecond)
		resBytes, _ := json.Marshal(protocol.TerminalOpenResponse{
			TerminalID: req.TerminalID,
			SessionID:  req.SessionID,
			Cols:       80,
			Rows:       24,
			Shell:      "bash",
			PTYMode:    "pty",
		})
		return protocol.RPCResponse{OK: true, Result: resBytes}
	})

	resp, data := doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/"+sessID+"/terminals", map[string]any{
		"cols": 80,
		"rows": 24,
	}, nil)
	if resp.StatusCode != http.StatusOK && resp.StatusCode != http.StatusCreated {
		t.Fatalf("open terminal failed: %d %s", resp.StatusCode, data)
	}

	ev := waitForSSEEvent(t, sseEvents, "terminal.output", 3*time.Second)
	wantB64 := base64.StdEncoding.EncodeToString([]byte("early-banner\r\n"))
	if !strings.Contains(ev, wantB64) {
		t.Fatalf("expected early terminal output %q in SSE event, got %s", wantB64, ev)
	}
	_ = wsConn.Close(websocket.StatusNormalClosure, "done")
}

func TestUpsertProviderAccountEmptyCredentialsPreservesSecret(t *testing.T) {
	env := newTestEnv(t)
	setupAdminAndNodeWS(t, env)
	ctx := context.Background()

	// 1. Create provider account with secret.
	resp, data := doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/provider-accounts", map[string]any{
		"provider":    "anthropic",
		"slot":        0,
		"label":       "Primary",
		"status":      "active",
		"credentials": map[string]any{"api_key": "sk-secret-preserve-1"},
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("create provider account failed: %d %s", resp.StatusCode, data)
	}
	var out struct {
		Account store.ProviderAccountRecord `json:"account"`
	}
	if err := json.Unmarshal(data, &out); err != nil {
		t.Fatalf("unmarshal create: %v", err)
	}

	// 2. Update label with empty/omitted credentials (same provider & slot).
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/provider-accounts", map[string]any{
		"id":       out.Account.ID,
		"provider": "anthropic",
		"slot":     0,
		"label":    "Primary Renamed",
		"status":   "active",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("update label failed: %d %s", resp.StatusCode, data)
	}

	kr, err := hubcrypto.LoadOrCreateKeyRing(filepath.Join(env.dataDir, "hub_aead.key"))
	if err != nil {
		t.Fatalf("LoadOrCreateKeyRing: %v", err)
	}

	rec1, err := env.app.Store().GetProviderAccount(ctx, out.Account.ID)
	if err != nil {
		t.Fatalf("GetProviderAccount 1: %v", err)
	}
	plain1, err := kr.Decrypt(rec1.CredentialsEnc, "provider_account:anthropic:0")
	if err != nil {
		t.Fatalf("Decrypt 1: %v", err)
	}
	if !strings.Contains(string(plain1), "sk-secret-preserve-1") {
		t.Fatalf("credentials wiped on same-slot empty update: %s", string(plain1))
	}

	// 3. Change slot (0 -> 2) with empty credentials -> must re-encrypt under new AAD.
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/provider-accounts", map[string]any{
		"id":       out.Account.ID,
		"provider": "anthropic",
		"slot":     2,
		"label":    "Moved Slot",
		"status":   "active",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("update slot failed: %d %s", resp.StatusCode, data)
	}
	rec2, err := env.app.Store().GetProviderAccount(ctx, out.Account.ID)
	if err != nil {
		t.Fatalf("GetProviderAccount 2: %v", err)
	}
	plain2, err := kr.Decrypt(rec2.CredentialsEnc, fmt.Sprintf("provider_account:%s:%d", rec2.Provider, rec2.Slot))
	if err != nil {
		t.Fatalf("Decrypt 2 with new AAD: %v", err)
	}
	if !strings.Contains(string(plain2), "sk-secret-preserve-1") {
		t.Fatalf("credentials lost on slot change re-encrypt: %s", string(plain2))
	}
}

func TestScheduleAndServiceRestartRBACAndCSRFBearerHardening(t *testing.T) {
	env := newTestEnv(t)
	nodeID, _, _, _ := setupAdminAndNodeWS(t, env)
	ctx := context.Background()

	svc, err := env.app.Store().UpsertService(ctx, store.ServiceRecord{
		ID:     "svc-rbac-1",
		NodeID: nodeID,
		Name:   "agent-fleet",
		Kind:   "http",
		Target: "http://127.0.0.1:8790/healthz",
		Status: "healthy",
	})
	if err != nil {
		t.Fatal(err)
	}

	// Create non-admin operator and sign in.
	opHash, err := auth.HashPassword("op-password-123!")
	if err != nil {
		t.Fatal(err)
	}
	if _, err := env.app.Store().CreateUser(ctx, store.User{
		Username:     "op-rbac",
		PasswordHash: opHash,
		Role:         "operator",
	}); err != nil {
		t.Fatal(err)
	}
	opJar, _ := cookiejar.New(nil)
	opClient := &http.Client{Jar: opJar, Timeout: 5 * time.Second}
	resp, data := doJSONReq(t, opClient, http.MethodPost, env.srv.URL+"/api/v1/auth/login", map[string]string{
		"username": "op-rbac",
		"password": "op-password-123!",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("operator login failed: %d %s", resp.StatusCode, data)
	}

	// 1. Operator forbidden from creating node_command schedule.
	resp, data = doJSONReq(t, opClient, http.MethodPost, env.srv.URL+"/api/v1/schedules", map[string]any{
		"name":      "evil-upgrade",
		"cron_expr": "0 * * * *",
		"action":    "node_command",
		"node_id":   nodeID,
	}, nil)
	if resp.StatusCode != http.StatusForbidden {
		t.Fatalf("operator node_command schedule = %d %s, want 403", resp.StatusCode, data)
	}

	// 2. Operator forbidden from restarting host services.
	resp, data = doJSONReq(t, opClient, http.MethodPost, env.srv.URL+"/api/v1/services/"+svc.ID+"/action", map[string]any{
		"action": "restart",
	}, nil)
	if resp.StatusCode != http.StatusForbidden {
		t.Fatalf("operator service.restart = %d %s, want 403", resp.StatusCode, data)
	}

	// 3. Non-af_ Bearer header must NOT bypass CSRF Origin check.
	csrfHeaders := http.Header{}
	csrfHeaders.Set("Authorization", "Bearer not-an-af-key")
	csrfHeaders.Set("Origin", "https://evil.example.com")
	resp, data = doJSONReq(t, opClient, http.MethodPost, env.srv.URL+"/api/v1/services/"+svc.ID+"/action", map[string]any{
		"action": "inspect",
	}, csrfHeaders)
	if resp.StatusCode != http.StatusForbidden || !strings.Contains(string(data), "csrf_origin_mismatch") {
		t.Fatalf("expected CSRF block for non-af_ bearer, got %d %s", resp.StatusCode, data)
	}

	// 4. Admin can create node_command schedule and invoke service.restart.
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/schedules", map[string]any{
		"name":      "admin-cmd",
		"cron_expr": "0 * * * *",
		"action":    "node_command",
		"node_id":   nodeID,
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("admin node_command schedule failed: %d %s", resp.StatusCode, data)
	}
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/services/"+svc.ID+"/action", map[string]any{
		"action": "restart",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("admin service.restart failed: %d %s", resp.StatusCode, data)
	}
}

func TestReleaseManifestCachesAndInvalidatesSHA256(t *testing.T) {
	dataDir := t.TempDir()
	releasesDir := filepath.Join(dataDir, "releases")
	if err := os.MkdirAll(releasesDir, 0o755); err != nil {
		t.Fatal(err)
	}
	binPath := filepath.Join(releasesDir, "agf-linux-amd64")
	v1 := []byte("binary-v1-payload")
	if err := os.WriteFile(binPath, v1, 0o755); err != nil {
		t.Fatal(err)
	}

	cfg := config.Default()
	cfg.DataDir = dataDir
	cfg.ReleasesDir = releasesDir
	cfg.CookieSecure = false
	app, err := hub.NewApp(cfg, api.BuildInfo{Version: "test-cache"}, nil)
	if err != nil {
		t.Fatalf("NewApp: %v", err)
	}
	defer func() { _ = app.Close() }()

	ts := httptest.NewServer(app.Server())
	defer ts.Close()

	fetchSHA := func() string {
		t.Helper()
		resp, err := http.Get(ts.URL + "/api/v1/releases/agf/linux-amd64/manifest.json")
		if err != nil {
			t.Fatalf("GET manifest: %v", err)
		}
		defer resp.Body.Close()
		if resp.StatusCode != http.StatusOK {
			t.Fatalf("manifest status = %d", resp.StatusCode)
		}
		var m protocol.ReleaseManifest
		if err := json.NewDecoder(resp.Body).Decode(&m); err != nil {
			t.Fatalf("decode manifest: %v", err)
		}
		return m.SHA256
	}

	sumV1 := sha256.Sum256(v1)
	if got1, got2 := fetchSHA(), fetchSHA(); got1 != hex.EncodeToString(sumV1[:]) || got2 != got1 {
		t.Fatalf("unexpected v1 cached SHA: got1=%s got2=%s want=%x", got1, got2, sumV1)
	}

	v2 := []byte("binary-v2-longer-payload-changed")
	if err := os.WriteFile(binPath, v2, 0o755); err != nil {
		t.Fatal(err)
	}
	futureMod := time.Now().Add(2 * time.Second)
	_ = os.Chtimes(binPath, futureMod, futureMod)

	sumV2 := sha256.Sum256(v2)
	if got := fetchSHA(); got != hex.EncodeToString(sumV2[:]) {
		t.Fatalf("expected invalidated v2 SHA %x, got %s", sumV2, got)
	}
}
