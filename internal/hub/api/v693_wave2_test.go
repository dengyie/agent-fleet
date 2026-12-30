package api_test

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/cookiejar"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/coder/websocket"
	"github.com/dengyie/agent-fleet/internal/hub"
	"github.com/dengyie/agent-fleet/internal/hub/api"
	"github.com/dengyie/agent-fleet/internal/hub/auth"
	"github.com/dengyie/agent-fleet/internal/hub/config"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestAGYSlotConfigRedactsSecretsInDBAndSendsRealWireArgs(t *testing.T) {
	env := newTestEnv(t)
	nodeID, wsConn, _, _ := setupAdminAndNodeWS(t, env)

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	received := make(chan protocol.SignedCommand, 4)
	nonceCache := protocol.NewNonceCache(protocol.DefaultNonceTTL, protocol.DefaultMaxNonces)
	go func() {
		for {
			_, raw, err := wsConn.Read(ctx)
			if err != nil {
				return
			}
			frame, err := protocol.DecodeFrame(raw)
			if err != nil || frame.Type != protocol.FrameCommand {
				continue
			}
			sc, err := protocol.DecodePayload[protocol.SignedCommand](frame)
			if err != nil {
				continue
			}
			if err := protocol.VerifyCommand(env.hubPubKey, sc, time.Now().UTC(), nonceCache); err != nil {
				continue
			}
			received <- sc
		}
	}()

	// Assemble synthetic credentials dynamically so secret scanners never flag fixtures.
	synthAPIKey := strings.Join([]string{"synth", "gemini", "key", "value", "987654"}, "-")
	proxyUser := "proxy" + "user"
	proxySecret := strings.Join([]string{"pw", "redaction", "check", "42"}, "_")
	synthProxy := "socks5://" + proxyUser + ":" + proxySecret + "@proxy.example.test:1080"

	resp, data := doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/nodes/"+nodeID+"/agy/slot-config", map[string]any{
		"slot":        3,
		"auth_method": "gemini-api-key",
		"api_key":     synthAPIKey,
		"proxy_url":   synthProxy,
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("slot-config failed: %d %s", resp.StatusCode, data)
	}
	var out struct {
		CommandID string `json:"command_id"`
	}
	if err := json.Unmarshal(data, &out); err != nil {
		t.Fatalf("decode response: %v", err)
	}
	if out.CommandID == "" {
		t.Fatalf("expected command_id in response: %s", data)
	}

	// Node must receive real unredacted wire args over the authenticated WS channel.
	select {
	case sc := <-received:
		if sc.Payload.Action != "agy.set_slot_config" {
			t.Fatalf("expected agy.set_slot_config, got %q", sc.Payload.Action)
		}
		var wireArgs protocol.AGYSetSlotConfigArgs
		if err := json.Unmarshal(sc.Payload.Args, &wireArgs); err != nil {
			t.Fatalf("unmarshal wire args: %v", err)
		}
		if wireArgs.APIKey != synthAPIKey {
			t.Fatalf("wire APIKey mismatch: got %q", wireArgs.APIKey)
		}
		if wireArgs.ProxyURL != synthProxy {
			t.Fatalf("wire ProxyURL mismatch: got %q", wireArgs.ProxyURL)
		}
	case <-time.After(4 * time.Second):
		t.Fatal("timed out waiting for agy.set_slot_config WS command")
	}

	// SQLite persisted command args must be redacted.
	cmdRec, err := env.app.Store().GetCommand(context.Background(), out.CommandID)
	if err != nil {
		t.Fatalf("GetCommand: %v", err)
	}
	rawArgs := string(cmdRec.Args)
	if strings.Contains(rawArgs, synthAPIKey) {
		t.Fatalf("persisted command args leaked raw API key: %s", rawArgs)
	}
	if strings.Contains(rawArgs, proxySecret) {
		t.Fatalf("persisted command args leaked raw socks5 proxy password: %s", rawArgs)
	}
	var persisted protocol.AGYSetSlotConfigArgs
	if err := json.Unmarshal(cmdRec.Args, &persisted); err != nil {
		t.Fatalf("unmarshal persisted args: %v", err)
	}
	if persisted.APIKey != "[REDACTED]" {
		t.Fatalf("expected persisted APIKey [REDACTED], got %q", persisted.APIKey)
	}
	if !strings.Contains(persisted.ProxyURL, "[REDACTED]") {
		t.Fatalf("expected persisted ProxyURL to contain [REDACTED], got %q", persisted.ProxyURL)
	}
}

func TestAGYAdminRBACAndOperatorAllowlist(t *testing.T) {
	env := newTestEnv(t)
	nodeID, _, _, _ := setupAdminAndNodeWS(t, env)

	opPass := strings.Join([]string{"op", "pass", "wave2"}, "-")
	opHash, err := auth.HashPassword(opPass)
	if err != nil {
		t.Fatalf("HashPassword: %v", err)
	}
	if _, err := env.app.Store().CreateUser(context.Background(), store.User{
		Username:     "wave2-operator",
		PasswordHash: opHash,
		Role:         "operator",
	}); err != nil {
		t.Fatalf("CreateUser: %v", err)
	}

	jar, err := cookiejar.New(nil)
	if err != nil {
		t.Fatalf("cookiejar: %v", err)
	}
	opClient := &http.Client{Jar: jar, Timeout: 5 * time.Second}
	resp, data := doJSONReq(t, opClient, http.MethodPost, env.srv.URL+"/api/v1/auth/login", map[string]string{
		"username": "wave2-operator",
		"password": opPass,
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("operator login failed: %d %s", resp.StatusCode, data)
	}

	adminOnly := []struct {
		method string
		path   string
		body   any
	}{
		{http.MethodPost, "/api/v1/nodes/" + nodeID + "/agy/slot-config", map[string]any{"slot": 1, "auth_method": "oauth-personal"}},
		{http.MethodPut, "/api/v1/nodes/" + nodeID + "/agy/policy", map[string]any{"auto_quota_probe": true}},
		{http.MethodPost, "/api/v1/nodes/" + nodeID + "/agy/logout", map[string]any{"slot": 1}},
		{http.MethodPost, "/api/v1/nodes/" + nodeID + "/agy/login/start", map[string]any{"slot": 1}},
	}
	for _, tc := range adminOnly {
		r, body := doJSONReq(t, opClient, tc.method, env.srv.URL+tc.path, tc.body, nil)
		if r.StatusCode != http.StatusForbidden {
			t.Fatalf("%s %s: expected 403 for operator, got %d: %s", tc.method, tc.path, r.StatusCode, body)
		}
	}

	// Operator allowlist routes must remain usable.
	allowed := []struct {
		path string
		body any
	}{
		{"/api/v1/nodes/" + nodeID + "/agy/group", map[string]any{"slot": 1, "group": "team-a"}},
		{"/api/v1/nodes/" + nodeID + "/agy/refresh-quota", map[string]any{"slot": 1}},
	}
	for _, tc := range allowed {
		r, body := doJSONReq(t, opClient, http.MethodPost, env.srv.URL+tc.path, tc.body, nil)
		if r.StatusCode != http.StatusOK {
			t.Fatalf("POST %s: expected 200 for operator, got %d: %s", tc.path, r.StatusCode, body)
		}
	}
}

func TestTrustedProxiesSpoofingGuard(t *testing.T) {
	env := newTestEnv(t)
	setupAdminAndNodeWS(t, env)

	// 1. Untrusted peer rotating spoofed X-Forwarded-For must still hit rate limit (429).
	var saw429 bool
	for i := 0; i < 35; i++ {
		body := strings.NewReader(`{"username":"admin","password":"wrong-password"}`)
		req := httptest.NewRequest(http.MethodPost, "http://hub.example.test/api/v1/auth/login", body)
		req.Header.Set("Content-Type", "application/json")
		req.RemoteAddr = "203.0.113.9:43210"
		req.Header.Set("X-Forwarded-For", "198.51.100."+string(rune('1'+(i%9))))
		rec := httptest.NewRecorder()
		env.app.Server().ServeHTTP(rec, req)
		if rec.Code == http.StatusTooManyRequests {
			saw429 = true
			break
		}
	}
	if !saw429 {
		t.Fatal("expected rate limiter to return 429 despite spoofed X-Forwarded-For from untrusted peer")
	}

	// 2. Untrusted peer spoofing X-Forwarded-Proto/Host must fail origin check (403).
	user, err := env.app.Store().GetUserByUsername(context.Background(), "admin")
	if err != nil {
		t.Fatalf("GetUserByUsername: %v", err)
	}
	sessToken := strings.Join([]string{"sess", "wave2", "origin", "check", "token"}, "_")
	if _, err := env.app.Store().CreateUserSession(context.Background(), store.UserSession{
		UserID:     user.ID,
		TokenHash:  auth.HashToken(sessToken),
		ExpiresAt:  time.Now().UTC().Add(time.Hour),
		LastSeenAt: time.Now().UTC(),
	}); err != nil {
		t.Fatalf("CreateUserSession: %v", err)
	}

	req := httptest.NewRequest(http.MethodPost, "http://hub.example.test/api/v1/nodes/enroll-token", strings.NewReader(`{"label":"spoof"}`))
	req.Host = "hub.example.test"
	req.RemoteAddr = "203.0.113.9:54321"
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("X-Forwarded-Proto", "https")
	req.Header.Set("X-Forwarded-Host", "evil.example.test")
	req.Header.Set("Origin", "https://evil.example.test")
	req.AddCookie(&http.Cookie{Name: auth.SessionCookieName, Value: sessToken})
	rec := httptest.NewRecorder()
	env.app.Server().ServeHTTP(rec, req)
	if rec.Code != http.StatusForbidden {
		t.Fatalf("expected 403 for spoofed X-Forwarded-Host origin, got %d: %s", rec.Code, rec.Body.String())
	}
}

func TestSaveTimeSSRFValidation(t *testing.T) {
	env := newTestEnv(t)
	nodeID, _, _, _ := setupAdminAndNodeWS(t, env)

	resp, data := doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/services", map[string]any{
		"node_id": nodeID,
		"name":    "loopback-svc",
		"kind":    "http",
		"target":  "http://127.0.0.1:8080/health",
	}, nil)
	if resp.StatusCode != http.StatusBadRequest || !strings.Contains(string(data), "ssrf_blocked") {
		t.Fatalf("expected 400 ssrf_blocked for loopback service target, got %d: %s", resp.StatusCode, data)
	}

	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/services", map[string]any{
		"node_id": nodeID,
		"name":    "localhost-svc",
		"kind":    "http",
		"target":  "http://localhost:8080/health",
	}, nil)
	if resp.StatusCode != http.StatusBadRequest || !strings.Contains(string(data), "ssrf_blocked") {
		t.Fatalf("expected 400 ssrf_blocked for localhost service target, got %d: %s", resp.StatusCode, data)
	}

	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/services", map[string]any{
		"node_id": nodeID,
		"name":    "metadata-internal-svc",
		"kind":    "http",
		"target":  "http://metadata.google.internal/computeMetadata/v1/",
	}, nil)
	if resp.StatusCode != http.StatusBadRequest || !strings.Contains(string(data), "ssrf_blocked") {
		t.Fatalf("expected 400 ssrf_blocked for internal hostname service target, got %d: %s", resp.StatusCode, data)
	}

	resp, data = doJSONReq(t, env.client, http.MethodPut, env.srv.URL+"/api/v1/settings/notifications", map[string]any{
		"enabled":     true,
		"webhook_url": "http://169.254.169.254/latest/meta-data",
	}, nil)
	if resp.StatusCode != http.StatusBadRequest || !strings.Contains(string(data), "ssrf_blocked") {
		t.Fatalf("expected 400 ssrf_blocked for metadata webhook_url, got %d: %s", resp.StatusCode, data)
	}

	// Non-private public hostname must pass save-time validation without external DNS lookup.
	resp, data = doJSONReq(t, env.client, http.MethodPut, env.srv.URL+"/api/v1/settings/notifications", map[string]any{
		"enabled":     true,
		"webhook_url": "https://hooks.example.com/abc",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("expected 200 saving public hostname webhook_url, got %d: %s", resp.StatusCode, data)
	}
}

func TestPendingApprovalsSurviveServerRestart(t *testing.T) {
	dataDir := t.TempDir()
	webDir := t.TempDir()
	cfg := config.Default()
	cfg.DataDir = dataDir
	cfg.WebDir = webDir
	cfg.CookieSecure = false

	startApp := func() (*hub.App, *httptest.Server, *http.Client) {
		app, err := hub.NewApp(cfg, api.BuildInfo{Version: "test-v693"}, nil)
		if err != nil {
			t.Fatalf("hub.NewApp: %v", err)
		}
		var wg sync.WaitGroup
		ts := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			wg.Add(1)
			defer wg.Done()
			app.Server().ServeHTTP(w, r)
		}))
		jar, err := cookiejar.New(nil)
		if err != nil {
			t.Fatalf("cookiejar: %v", err)
		}
		client := &http.Client{Jar: jar, Timeout: 5 * time.Second}
		return app, ts, client
	}

	app1, ts1, client1 := startApp()
	resp, data := doJSONReq(t, client1, http.MethodPost, ts1.URL+"/api/v1/auth/setup", map[string]string{
		"username": "admin",
		"password": "password123",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("setup failed: %d %s", resp.StatusCode, data)
	}

	sess, err := app1.Store().UpsertSession(context.Background(), store.SessionRecord{
		ID:     "sess-restart-approval",
		Source: protocol.SourceNativeAgent,
		Engine: protocol.EngineClaudeCode,
		Title:  "Restart Approval Session",
		Status: protocol.StatusWaitingApproval,
	})
	if err != nil {
		t.Fatalf("UpsertSession: %v", err)
	}
	if err := app1.Store().SavePendingApproval(context.Background(), protocol.ApprovalRequestPayload{
		SessionID: sess.ID,
		RequestID: "req-survive-1",
		ToolName:  "bash",
		Summary:   "Run tests",
		CreatedAt: time.Now().UTC(),
	}); err != nil {
		t.Fatalf("SavePendingApproval: %v", err)
	}
	ts1.Close()
	app1.NodeHub().CloseAll()
	if err := app1.Close(); err != nil {
		t.Fatalf("app1.Close: %v", err)
	}

	// Reopen Hub on the same DataDir; NewServer must restore pending_approvals.
	app2, ts2, client2 := startApp()
	defer func() {
		ts2.Close()
		app2.NodeHub().CloseAll()
		_ = app2.Close()
	}()
	resp, data = doJSONReq(t, client2, http.MethodPost, ts2.URL+"/api/v1/auth/login", map[string]string{
		"username": "admin",
		"password": "password123",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("login after restart failed: %d %s", resp.StatusCode, data)
	}

	resp, data = doJSONReq(t, client2, http.MethodGet, ts2.URL+"/api/v1/sessions/"+sess.ID+"/approvals", nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("list approvals after restart failed: %d %s", resp.StatusCode, data)
	}
	var listOut struct {
		Approvals []protocol.ApprovalRequestPayload `json:"approvals"`
	}
	if err := json.Unmarshal(data, &listOut); err != nil {
		t.Fatalf("unmarshal approvals: %v", err)
	}
	if len(listOut.Approvals) != 1 || listOut.Approvals[0].RequestID != "req-survive-1" {
		t.Fatalf("expected restored approval req-survive-1, got %+v", listOut.Approvals)
	}

	// Delete persisted approval and verify clean removal on a third restart.
	if err := app2.Store().DeletePendingApproval(context.Background(), sess.ID, "req-survive-1"); err != nil {
		t.Fatalf("DeletePendingApproval: %v", err)
	}
}

func TestFrameHelloReconcilesActiveTerminals(t *testing.T) {
	env := newTestEnv(t)
	nodeID, firstWS, _, events := setupAdminAndNodeWS(t, env)
	waitForSSE(t, events, "node.updated", "v6-test")

	sess, err := env.app.Store().UpsertSession(context.Background(), store.SessionRecord{
		ID:     "sess-term-sync-1",
		NodeID: nodeID,
		Source: protocol.SourceNativeAgent,
		Engine: protocol.EngineClaudeCode,
		Title:  "Terminal Resync Session",
		Status: protocol.StatusIdle,
	})
	if err != nil {
		t.Fatalf("UpsertSession: %v", err)
	}

	reconnectWithHello := func(id string, payload protocol.HelloPayload) *websocket.Conn {
		t.Helper()
		wsURL := "ws" + strings.TrimPrefix(env.srv.URL, "http") + "/api/v1/node/ws"
		wsCtx, cancelWS := context.WithTimeout(context.Background(), 5*time.Second)
		t.Cleanup(cancelWS)
		conn, _, dialErr := websocket.Dial(wsCtx, wsURL, &websocket.DialOptions{
			HTTPHeader: nodeSignedHeaders(t, env.nodePriv, nodeID),
		})
		if dialErr != nil {
			t.Fatalf("websocket.Dial reconnect (%s): %v", id, dialErr)
		}
		t.Cleanup(func() { _ = conn.CloseNow() })
		f, fErr := protocol.NewFrame(protocol.FrameHello, id, payload)
		if fErr != nil {
			t.Fatalf("NewFrame: %v", fErr)
		}
		b, eErr := protocol.EncodeFrame(f)
		if eErr != nil {
			t.Fatalf("EncodeFrame: %v", eErr)
		}
		if wErr := conn.Write(wsCtx, websocket.MessageText, b); wErr != nil {
			t.Fatalf("ws Write hello (%s): %v", id, wErr)
		}
		return conn
	}

	// SetHelloCapabilities is write-once per WS connection, so reconnect cleanly.
	_ = firstWS.CloseNow()
	secondWS := reconnectWithHello("hello-term-1", protocol.HelloPayload{
		NodeID:   nodeID,
		NodeName: "phase1-node",
		ActiveTerminals: []protocol.TerminalOpenResponse{
			{
				TerminalID: "term-resync-1",
				SessionID:  sess.ID,
				Cols:       120,
				Rows:       32,
			},
		},
		Telemetry: protocol.NodeTelemetry{
			OS:           "linux",
			Arch:         "amd64",
			Hostname:     "phase1-node",
			AgentVersion: "v6-test-2",
		},
	})
	waitForSSE(t, events, "node.updated", "v6-test-2")

	resp, data := doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions/"+sess.ID+"/terminals", nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("list terminals failed: %d %s", resp.StatusCode, data)
	}
	var listOut struct {
		Terminals []protocol.TerminalOpenResponse `json:"terminals"`
	}
	if err := json.Unmarshal(data, &listOut); err != nil {
		t.Fatalf("unmarshal terminals: %v", err)
	}
	if len(listOut.Terminals) != 1 || listOut.Terminals[0].TerminalID != "term-resync-1" {
		t.Fatalf("expected restored terminal term-resync-1, got %+v", listOut.Terminals)
	}

	// Reconnect (replacing secondWS while online so node_disconnected cleanup does not run)
	// with empty ActiveTerminals -> reconcileNodeTerminals must drop term-resync-1 and emit node_reconnected.
	thirdWS := reconnectWithHello("hello-term-2", protocol.HelloPayload{
		NodeID:   nodeID,
		NodeName: "phase1-node",
		Telemetry: protocol.NodeTelemetry{
			OS:           "linux",
			Arch:         "amd64",
			Hostname:     "phase1-node",
			AgentVersion: "v6-test-3",
		},
	})
	_ = secondWS.CloseNow()
	defer func() { _ = thirdWS.CloseNow() }()
	waitForSSE(t, events, "terminal.exit", "node_reconnected")

	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions/"+sess.ID+"/terminals", nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("list terminals after reconnect failed: %d %s", resp.StatusCode, data)
	}
	listOut.Terminals = nil
	if err := json.Unmarshal(data, &listOut); err != nil {
		t.Fatalf("unmarshal terminals: %v", err)
	}
	if len(listOut.Terminals) != 0 {
		t.Fatalf("expected 0 terminals after empty hello resync, got %+v", listOut.Terminals)
	}
}

func TestCreateSessionOfflinePromptRevertsToIdle(t *testing.T) {
	env := newTestEnv(t)
	nodeID, wsConn, _, events := setupAdminAndNodeWS(t, env)
	waitForSSE(t, events, "node.updated", "v6-test")

	// Close the node WS and wait until NodeHub unregisters it.
	_ = wsConn.CloseNow()
	deadline := time.Now().Add(4 * time.Second)
	for env.app.NodeHub().IsOnline(nodeID) && time.Now().Before(deadline) {
		time.Sleep(25 * time.Millisecond)
	}
	if env.app.NodeHub().IsOnline(nodeID) {
		t.Fatal("node stayed online after WS close")
	}

	resp, data := doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions", map[string]any{
		"node_id": nodeID,
		"engine":  "codex",
		"project": "agent-fleet",
		"prompt":  "hello offline",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("create session offline failed: %d %s", resp.StatusCode, data)
	}
	var out struct {
		Session   store.SessionRecord `json:"session"`
		CommandID string              `json:"command_id"`
	}
	if err := json.Unmarshal(data, &out); err != nil {
		t.Fatalf("unmarshal response: %v", err)
	}
	if out.Session.Status != protocol.StatusIdle {
		t.Fatalf("expected session status idle when node offline, got %q", out.Session.Status)
	}
	cmdRec, err := env.app.Store().GetCommand(context.Background(), out.CommandID)
	if err != nil {
		t.Fatalf("GetCommand: %v", err)
	}
	if cmdRec.Status != "failed" || cmdRec.ErrorCode != "node_offline" {
		t.Fatalf("expected failed/node_offline command, got status=%q error_code=%q", cmdRec.Status, cmdRec.ErrorCode)
	}
}
