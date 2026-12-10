package api_test

import (
	"bufio"
	"bytes"
	"context"
	"crypto/ed25519"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"io"
	"net/http"
	"net/http/cookiejar"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strconv"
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

type testEnv struct {
	app       *hub.App
	srv       *httptest.Server
	client    *http.Client
	dataDir   string
	webDir    string
	hubPubKey ed25519.PublicKey
	nodePriv  ed25519.PrivateKey
}

func newTestEnv(t *testing.T) *testEnv {
	t.Helper()

	dataDir := t.TempDir()
	webDir := filepath.Join(t.TempDir(), "dist")
	if err := os.MkdirAll(filepath.Join(webDir, "assets"), 0o755); err != nil {
		t.Fatalf("mkdir webDir: %v", err)
	}
	if err := os.WriteFile(filepath.Join(webDir, "index.html"), []byte("<!doctype html><html><body>SPA</body></html>"), 0o644); err != nil {
		t.Fatalf("write index.html: %v", err)
	}
	if err := os.WriteFile(filepath.Join(webDir, "assets", "app.js"), []byte("console.log('ok');"), 0o644); err != nil {
		t.Fatalf("write app.js: %v", err)
	}

	cfg := config.Default()
	cfg.DataDir = dataDir
	cfg.WebDir = webDir
	cfg.CookieSecure = false

	app, err := hub.NewApp(cfg, api.BuildInfo{
		Version:   "test-v6",
		Commit:    "abc1234",
		BuildDate: "2026-12-07",
	}, nil)
	if err != nil {
		t.Fatalf("NewApp: %v", err)
	}

	// net/http and httptest do not wait for hijacked WebSocket handlers. Track
	// their return explicitly so Windows never removes an open SQLite handle.
	var handlers sync.WaitGroup
	ts := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		handlers.Add(1)
		defer handlers.Done()
		app.Server().ServeHTTP(w, r)
	}))
	jar, err := cookiejar.New(nil)
	if err != nil {
		t.Fatalf("cookiejar: %v", err)
	}
	client := &http.Client{
		Jar:     jar,
		Timeout: 10 * time.Second,
	}

	t.Cleanup(func() {
		ts.Close()
		app.NodeHub().CloseAll()
		drained := make(chan struct{})
		go func() { handlers.Wait(); close(drained) }()
		select {
		case <-drained:
		case <-time.After(5 * time.Second):
			t.Error("Hub request handlers did not drain before store cleanup")
		}
		_ = app.Close()
	})

	return &testEnv{
		app:       app,
		srv:       ts,
		client:    client,
		dataDir:   dataDir,
		webDir:    webDir,
		hubPubKey: app.HubPublicKey(),
	}
}

func doJSONReq(t *testing.T, client *http.Client, method, url string, body any, headers http.Header) (*http.Response, []byte) {
	t.Helper()
	var reader io.Reader
	if body != nil {
		raw, err := json.Marshal(body)
		if err != nil {
			t.Fatalf("marshal body: %v", err)
		}
		reader = bytes.NewReader(raw)
	}
	req, err := http.NewRequest(method, url, reader)
	if err != nil {
		t.Fatalf("NewRequest: %v", err)
	}
	if body != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	for k, vals := range headers {
		for _, v := range vals {
			req.Header.Add(k, v)
		}
	}
	resp, err := client.Do(req)
	if err != nil {
		t.Fatalf("%s %s: %v", method, url, err)
	}
	defer resp.Body.Close()
	data, err := io.ReadAll(resp.Body)
	if err != nil {
		t.Fatalf("read body: %v", err)
	}
	return resp, data
}

func nodeSignedHeaders(t *testing.T, priv ed25519.PrivateKey, nodeID string) http.Header {
	t.Helper()
	buf := make([]byte, 16)
	if _, err := rand.Read(buf); err != nil {
		t.Fatalf("rand nonce: %v", err)
	}
	nonce := hex.EncodeToString(buf)
	ts := time.Now().UTC()
	sig, err := protocol.SignHandshake(priv, nodeID, ts, nonce)
	if err != nil {
		t.Fatalf("SignHandshake: %v", err)
	}
	h := make(http.Header)
	h.Set("X-Node-ID", nodeID)
	h.Set("X-Node-Timestamp", strconv.FormatInt(ts.Unix(), 10))
	h.Set("X-Node-Nonce", nonce)
	h.Set("X-Node-Signature", sig)
	return h
}

func TestAuthLifecycleAndRBAC(t *testing.T) {
	env := newTestEnv(t)

	// Health check.
	resp, data := doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/healthz", nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("healthz status=%d body=%s", resp.StatusCode, data)
	}
	var health map[string]any
	if err := json.Unmarshal(data, &health); err != nil || health["ok"] != true || health["version"] != "test-v6" {
		t.Fatalf("unexpected healthz response: %s", data)
	}

	// Unauthenticated protected endpoints must return 401.
	for _, ep := range []string{"/api/v1/nodes", "/api/v1/sessions", "/api/v1/system/info", "/api/v1/stream"} {
		r, _ := doJSONReq(t, env.client, http.MethodGet, env.srv.URL+ep, nil, nil)
		if r.StatusCode != http.StatusUnauthorized {
			t.Fatalf("expected 401 for %s, got %d", ep, r.StatusCode)
		}
	}

	// Initially needs_setup=true, authenticated=false.
	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/auth/me", nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("auth/me status=%d", resp.StatusCode)
	}
	if resp.Header.Get("Cache-Control") != "no-store" {
		t.Fatalf("expected Cache-Control: no-store on auth/me, got %q", resp.Header.Get("Cache-Control"))
	}
	var me struct {
		Authenticated bool `json:"authenticated"`
		NeedsSetup    bool `json:"needs_setup"`
		User          *struct {
			ID          string `json:"id"`
			Username    string `json:"username"`
			DisplayName string `json:"display_name"`
			Role        string `json:"role"`
		} `json:"user"`
	}
	if err := json.Unmarshal(data, &me); err != nil {
		t.Fatalf("unmarshal auth/me: %v", err)
	}
	if me.Authenticated || !me.NeedsSetup {
		t.Fatalf("expected authenticated=false needs_setup=true, got %+v", me)
	}

	// Setup creates admin and sets af_session cookie.
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/auth/setup", map[string]string{
		"username": "admin",
		"password": "super-secret-password",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("setup status=%d body=%s", resp.StatusCode, data)
	}
	var setupResp struct {
		User struct {
			ID          string `json:"id"`
			Username    string `json:"username"`
			DisplayName string `json:"display_name"`
			Role        string `json:"role"`
		} `json:"user"`
	}
	if err := json.Unmarshal(data, &setupResp); err != nil {
		t.Fatalf("unmarshal setup: %v", err)
	}
	if setupResp.User.Username != "admin" || setupResp.User.DisplayName != "admin" || setupResp.User.Role != "admin" {
		t.Fatalf("unexpected setup user: %+v", setupResp.User)
	}

	// Second setup must fail with 409 Conflict.
	resp, _ = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/auth/setup", map[string]string{
		"username": "admin2",
		"password": "password2",
	}, nil)
	if resp.StatusCode != http.StatusConflict {
		t.Fatalf("expected 409 on second setup, got %d", resp.StatusCode)
	}

	// Authenticated /auth/me works with cookie from setup.
	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/auth/me", nil, nil)
	if err := json.Unmarshal(data, &me); err != nil || !me.Authenticated || me.NeedsSetup || me.User == nil || me.User.DisplayName != "admin" {
		t.Fatalf("unexpected auth/me after setup: %s", data)
	}

	// Logout clears session.
	resp, _ = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/auth/logout", map[string]any{}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("logout status=%d", resp.StatusCode)
	}
	resp, _ = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/nodes", nil, nil)
	if resp.StatusCode != http.StatusUnauthorized {
		t.Fatalf("expected 401 after logout, got %d", resp.StatusCode)
	}

	// Wrong password fails with 401.
	resp, _ = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/auth/login", map[string]string{
		"username": "admin",
		"password": "wrong-password",
	}, nil)
	if resp.StatusCode != http.StatusUnauthorized {
		t.Fatalf("expected 401 for wrong password, got %d", resp.StatusCode)
	}

	// Valid login succeeds.
	resp, _ = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/auth/login", map[string]string{
		"username": "admin",
		"password": "super-secret-password",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("login status=%d", resp.StatusCode)
	}

	// Non-admin user gets 403 on admin-only endpoint.
	opHash, err := auth.HashPassword("operator-pass")
	if err != nil {
		t.Fatalf("HashPassword: %v", err)
	}
	_, err = env.app.Store().CreateUser(context.Background(), store.User{
		Username:     "operator",
		PasswordHash: opHash,
		Role:         "operator",
	})
	if err != nil {
		t.Fatalf("CreateUser operator: %v", err)
	}
	opJar, _ := cookiejar.New(nil)
	opClient := &http.Client{Jar: opJar, Timeout: 5 * time.Second}
	resp, _ = doJSONReq(t, opClient, http.MethodPost, env.srv.URL+"/api/v1/auth/login", map[string]string{
		"username": "operator",
		"password": "operator-pass",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("operator login status=%d", resp.StatusCode)
	}
	resp, _ = doJSONReq(t, opClient, http.MethodPost, env.srv.URL+"/api/v1/nodes/enroll-token", map[string]string{}, nil)
	if resp.StatusCode != http.StatusForbidden {
		t.Fatalf("expected 403 for non-admin enroll-token, got %d", resp.StatusCode)
	}
}

func TestCLIDeviceFlowAndCookieAuth(t *testing.T) {
	env := newTestEnv(t)

	// Setup admin session in browser client.
	resp, data := doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/auth/setup", map[string]string{
		"username": "admin",
		"password": "password123",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("setup failed: %d %s", resp.StatusCode, data)
	}
	var setupOut struct {
		User struct {
			ID string `json:"id"`
		} `json:"user"`
	}
	_ = json.Unmarshal(data, &setupOut)

	// CLI starts device flow using unauthenticated client.
	cliClient := &http.Client{Timeout: 5 * time.Second}
	deviceSecret := "cli-secret-abcdef1234567890"
	resp, data = doJSONReq(t, cliClient, http.MethodPost, env.srv.URL+"/api/v1/auth/cli/start", map[string]string{
		"device_secret": deviceSecret,
		"label":         "dev-laptop",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("cli/start status=%d body=%s", resp.StatusCode, data)
	}
	var startOut struct {
		OK              bool   `json:"ok"`
		ExpiresIn       int    `json:"expires_in"`
		Interval        int    `json:"interval"`
		VerificationURI string `json:"verification_uri"`
	}
	if err := json.Unmarshal(data, &startOut); err != nil {
		t.Fatalf("unmarshal cli/start: %v", err)
	}
	if !startOut.OK || startOut.ExpiresIn != 300 || startOut.Interval != 2 || !strings.Contains(startOut.VerificationURI, "/cli-authorize?grant=") {
		t.Fatalf("unexpected cli/start output: %+v", startOut)
	}
	parts := strings.Split(startOut.VerificationURI, "grant=")
	grantID := parts[len(parts)-1]

	// Poll while pending.
	resp, data = doJSONReq(t, cliClient, http.MethodPost, env.srv.URL+"/api/v1/auth/cli/poll", map[string]string{
		"device_secret": deviceSecret,
	}, nil)
	if resp.StatusCode != http.StatusOK || !strings.Contains(string(data), `"pending"`) {
		t.Fatalf("expected pending poll, got %d %s", resp.StatusCode, data)
	}

	// Browser fetches options (requires cookie).
	resp, data = doJSONReq(t, cliClient, http.MethodGet, env.srv.URL+"/api/v1/auth/cli/options?grant="+grantID, nil, nil)
	if resp.StatusCode != http.StatusUnauthorized {
		t.Fatalf("expected 401 without cookie on cli/options, got %d", resp.StatusCode)
	}
	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/auth/cli/options?grant="+grantID, nil, nil)
	if resp.StatusCode != http.StatusOK || !strings.Contains(string(data), setupOut.User.ID) {
		t.Fatalf("unexpected cli/options response: %d %s", resp.StatusCode, data)
	}

	// Browser approves grant.
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/auth/cli/approve", map[string]string{
		"grant":   grantID,
		"user_id": setupOut.User.ID,
	}, nil)
	if resp.StatusCode != http.StatusOK || !strings.Contains(string(data), `"authorized"`) {
		t.Fatalf("unexpected cli/approve response: %d %s", resp.StatusCode, data)
	}

	// CLI polls and receives authorized + user.
	resp, data = doJSONReq(t, cliClient, http.MethodPost, env.srv.URL+"/api/v1/auth/cli/poll", map[string]string{
		"device_secret": deviceSecret,
	}, nil)
	if resp.StatusCode != http.StatusOK || !strings.Contains(string(data), `"authorized"`) || !strings.Contains(string(data), `"admin"`) {
		t.Fatalf("unexpected cli/poll after approve: %d %s", resp.StatusCode, data)
	}

	// CLI device_secret immediately works as Cookie: af_session=<device_secret>.
	cliCookie := http.Header{"Cookie": []string{"af_session=" + deviceSecret}}
	resp, data = doJSONReq(t, cliClient, http.MethodGet, env.srv.URL+"/api/v1/auth/me", nil, cliCookie)
	if resp.StatusCode != http.StatusOK || !strings.Contains(string(data), `"authenticated":true`) {
		t.Fatalf("device_secret cookie auth failed: %d %s", resp.StatusCode, data)
	}
	resp, _ = doJSONReq(t, cliClient, http.MethodGet, env.srv.URL+"/api/v1/nodes", nil, cliCookie)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("expected 200 on /nodes with device_secret cookie, got %d", resp.StatusCode)
	}

	// CLI cancel revokes the active CLI session too (used by `agf logout`).
	resp, data = doJSONReq(t, cliClient, http.MethodPost, env.srv.URL+"/api/v1/auth/cli/cancel", map[string]string{
		"device_secret": deviceSecret,
	}, cliCookie)
	if resp.StatusCode != http.StatusOK || !strings.Contains(string(data), `"revoked"`) {
		t.Fatalf("cli/cancel failed: %d %s", resp.StatusCode, data)
	}
	resp, _ = doJSONReq(t, cliClient, http.MethodGet, env.srv.URL+"/api/v1/nodes", nil, cliCookie)
	if resp.StatusCode != http.StatusUnauthorized {
		t.Fatalf("expected 401 after cli/cancel revocation, got %d", resp.StatusCode)
	}
}

func TestNodeEnrollWSSignedCommandsColdHistoryAndSSE(t *testing.T) {
	env := newTestEnv(t)

	// Setup admin.
	resp, data := doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/auth/setup", map[string]string{
		"username": "admin",
		"password": "password123",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("setup failed: %d %s", resp.StatusCode, data)
	}

	// Start authenticated SSE stream.
	sseCtx, cancelSSE := context.WithCancel(context.Background())
	defer cancelSSE()
	sseReq, err := http.NewRequestWithContext(sseCtx, http.MethodGet, env.srv.URL+"/api/v1/stream", nil)
	if err != nil {
		t.Fatalf("sse NewRequest: %v", err)
	}
	sseResp, err := env.client.Do(sseReq)
	if err != nil {
		t.Fatalf("connect sse: %v", err)
	}
	defer sseResp.Body.Close()
	if sseResp.StatusCode != http.StatusOK || !strings.HasPrefix(sseResp.Header.Get("Content-Type"), "text/event-stream") {
		t.Fatalf("unexpected SSE response: status=%d ct=%s", sseResp.StatusCode, sseResp.Header.Get("Content-Type"))
	}

	sseEvents := make(chan string, 64)
	go func() {
		scanner := bufio.NewScanner(sseResp.Body)
		var curEvent string
		for scanner.Scan() {
			line := scanner.Text()
			if strings.HasPrefix(line, "event: ") {
				curEvent = strings.TrimPrefix(line, "event: ")
			} else if strings.HasPrefix(line, "data: ") && curEvent != "" {
				sseEvents <- curEvent + ":" + strings.TrimPrefix(line, "data: ")
				curEvent = ""
			}
		}
	}()

	// Create enroll token.
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/nodes/enroll-token", map[string]string{
		"label": "gpu-box",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("enroll-token status=%d body=%s", resp.StatusCode, data)
	}
	var tokenOut struct {
		Token   string `json:"token"`
		Command string `json:"command"`
	}
	_ = json.Unmarshal(data, &tokenOut)
	if tokenOut.Token == "" || !strings.Contains(tokenOut.Command, "agf node init --hub ") {
		t.Fatalf("unexpected enroll-token response: %s", data)
	}

	// Generate node Ed25519 keypair and enroll.
	nodePub, nodePriv, err := protocol.GenerateKeyPair()
	if err != nil {
		t.Fatalf("GenerateKeyPair: %v", err)
	}
	nodeClient := &http.Client{Timeout: 5 * time.Second}
	enrollBody := protocol.EnrollRequest{
		Token:     tokenOut.Token,
		NodeName:  "gpu-box-1",
		PublicKey: protocol.EncodePublicKey(nodePub),
		OS:        "linux",
		Arch:      "amd64",
		Projects:  []string{"agent-fleet"},
	}
	resp, data = doJSONReq(t, nodeClient, http.MethodPost, env.srv.URL+"/api/v1/nodes/enroll", enrollBody, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("enroll status=%d body=%s", resp.StatusCode, data)
	}
	var enrollOut protocol.EnrollResponse
	if err := json.Unmarshal(data, &enrollOut); err != nil {
		t.Fatalf("unmarshal enrollOut: %v", err)
	}
	if enrollOut.NodeID == "" || enrollOut.NodeName != "gpu-box-1" || enrollOut.HubPublicKey != protocol.EncodePublicKey(env.hubPubKey) {
		t.Fatalf("unexpected enroll response: %+v", enrollOut)
	}

	// Reusing the same enroll token must fail with 401.
	resp, _ = doJSONReq(t, nodeClient, http.MethodPost, env.srv.URL+"/api/v1/nodes/enroll", enrollBody, nil)
	if resp.StatusCode != http.StatusUnauthorized {
		t.Fatalf("expected 401 on reused enroll token, got %d", resp.StatusCode)
	}

	// Signed HTTP heartbeat works; replaying exact headers fails.
	hbHeaders := nodeSignedHeaders(t, nodePriv, enrollOut.NodeID)
	hbBody := map[string]any{
		"node_id":   enrollOut.NodeID,
		"node_name": enrollOut.NodeName,
		"telemetry": protocol.NodeTelemetry{
			OS:       "linux",
			Arch:     "amd64",
			Hostname: "gpu-box-1",
			CPUCores: 16,
			Projects: []string{"agent-fleet"},
		},
	}
	resp, data = doJSONReq(t, nodeClient, http.MethodPost, env.srv.URL+"/api/v1/node/heartbeat", hbBody, hbHeaders)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("heartbeat status=%d body=%s", resp.StatusCode, data)
	}
	resp, _ = doJSONReq(t, nodeClient, http.MethodPost, env.srv.URL+"/api/v1/node/heartbeat", hbBody, hbHeaders)
	if resp.StatusCode != http.StatusUnauthorized {
		t.Fatalf("expected 401 on replayed heartbeat nonce, got %d", resp.StatusCode)
	}

	// Connect Node WebSocket with signed handshake headers.
	wsURL := "ws" + strings.TrimPrefix(env.srv.URL, "http") + "/api/v1/node/ws"
	wsCtx, cancelWS := context.WithCancel(context.Background())
	defer cancelWS()

	wsConn, _, err := websocket.Dial(wsCtx, wsURL, &websocket.DialOptions{
		HTTPHeader: nodeSignedHeaders(t, nodePriv, enrollOut.NodeID),
	})
	if err != nil {
		t.Fatalf("websocket.Dial: %v", err)
	}
	defer wsConn.CloseNow()

	sendNodeFrame := func(ft protocol.FrameType, id string, payload any) {
		t.Helper()
		f, err := protocol.NewFrame(ft, id, payload)
		if err != nil {
			t.Fatalf("NewFrame: %v", err)
		}
		b, err := protocol.EncodeFrame(f)
		if err != nil {
			t.Fatalf("EncodeFrame: %v", err)
		}
		if err := wsConn.Write(wsCtx, websocket.MessageText, b); err != nil {
			t.Fatalf("ws Write: %v", err)
		}
	}

	// Send hello frame.
	sendNodeFrame(protocol.FrameHello, "hello-1", protocol.HelloPayload{
		NodeID:   enrollOut.NodeID,
		NodeName: enrollOut.NodeName,
		Telemetry: protocol.NodeTelemetry{
			OS:           "linux",
			Arch:         "amd64",
			Hostname:     "gpu-box-1",
			CPUCores:     16,
			AgentVersion: "v6-test",
			Projects:     []string{"agent-fleet"},
		},
	})

	// Background mock node frame handler (verifies signed commands and answers RPCs).
	receivedCmds := make(chan protocol.SignedCommand, 8)
	nodeNonceCache := protocol.NewNonceCache(protocol.DefaultNonceTTL, protocol.DefaultMaxNonces)
	go func() {
		for {
			_, raw, err := wsConn.Read(wsCtx)
			if err != nil {
				return
			}
			frame, err := protocol.DecodeFrame(raw)
			if err != nil {
				continue
			}
			switch frame.Type {
			case protocol.FrameCommand:
				sc, err := protocol.DecodePayload[protocol.SignedCommand](frame)
				if err != nil {
					continue
				}
				if err := protocol.VerifyCommand(env.hubPubKey, sc, time.Now().UTC(), nodeNonceCache); err != nil {
					continue
				}
				receivedCmds <- sc
				ackFrame, _ := protocol.NewFrame(protocol.FrameCommandAck, frame.ID, protocol.CommandAck{
					CommandID: sc.Payload.CommandID,
					Status:    "accepted",
					At:        time.Now().UTC(),
				})
				b, _ := protocol.EncodeFrame(ackFrame)
				_ = wsConn.Write(wsCtx, websocket.MessageText, b)

				// Keep session.start and session.send running until stopped/finished; session.stop completes immediately.
				if sc.Payload.Action == "session.stop" {
					resFrame, _ := protocol.NewFrame(protocol.FrameCommandResult, frame.ID, protocol.CommandResult{
						CommandID:  sc.Payload.CommandID,
						SessionID:  sc.Payload.SessionID,
						Status:     "succeeded",
						FinishedAt: time.Now().UTC(),
					})
					rb, _ := protocol.EncodeFrame(resFrame)
					_ = wsConn.Write(wsCtx, websocket.MessageText, rb)
				}

			case protocol.FrameRPCRequest:
				req, err := protocol.DecodePayload[protocol.RPCRequest](frame)
				if err != nil {
					continue
				}
				if req.Method == "session.read_history" {
					var hr protocol.ReadHistoryRequest
					_ = json.Unmarshal(req.Params, &hr)
					histResp := protocol.ReadHistoryResponse{
						SessionID: hr.SessionID,
						HasMore:   false,
						Events: []protocol.TranscriptEvent{
							{
								EventID:   "cold-ev-1",
								SessionID: hr.SessionID,
								Seq:       1,
								Kind:      "user_message",
								Payload:   json.RawMessage(`{"text":"archived cold prompt"}`),
								EmittedAt: time.Now().UTC().Add(-2 * time.Hour),
							},
						},
					}
					resBytes, _ := json.Marshal(histResp)
					respFrame, _ := protocol.NewFrame(protocol.FrameRPCResponse, frame.ID, protocol.RPCResponse{
						OK:     true,
						Result: resBytes,
					})
					b, _ := protocol.EncodeFrame(respFrame)
					_ = wsConn.Write(wsCtx, websocket.MessageText, b)
				}
			}
		}
	}()

	// Verify node appears online in GET /api/v1/nodes and GET /api/v1/nodes/{id}.
	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/nodes/"+enrollOut.NodeID, nil, nil)
	if resp.StatusCode != http.StatusOK || !strings.Contains(string(data), `"online"`) {
		t.Fatalf("expected online node record, got %d %s", resp.StatusCode, data)
	}

	// Create a session with an initial prompt -> dispatches signed `session.start`.
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions", map[string]any{
		"node_id": enrollOut.NodeID,
		"engine":  "claude_code",
		"project": "agent-fleet",
		"prompt":  "hello fleet",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("create session status=%d body=%s", resp.StatusCode, data)
	}
	var createSessOut struct {
		Session   store.SessionRecord `json:"session"`
		CommandID string              `json:"command_id"`
	}
	if err := json.Unmarshal(data, &createSessOut); err != nil {
		t.Fatalf("unmarshal create session: %v", err)
	}
	if createSessOut.Session.ID == "" || createSessOut.CommandID == "" {
		t.Fatalf("missing session or command_id: %s", data)
	}

	select {
	case cmd := <-receivedCmds:
		if cmd.Payload.Action != "session.start" || cmd.Payload.CommandID != createSessOut.CommandID {
			t.Fatalf("unexpected dispatched command: %+v", cmd.Payload)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("timed out waiting for signed session.start command on node WS")
	}

	// Session is currently running -> POST /messages enqueues to prompt_queue and is idempotent on client_token.
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/"+createSessOut.Session.ID+"/messages", map[string]string{
		"text":         "follow up prompt",
		"client_token": "tok-queue-1",
	}, nil)
	if resp.StatusCode != http.StatusOK || !strings.Contains(string(data), `"queued"`) {
		t.Fatalf("expected queued response when running, got %d %s", resp.StatusCode, data)
	}
	resp, data2 := doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/"+createSessOut.Session.ID+"/messages", map[string]string{
		"text":         "follow up prompt",
		"client_token": "tok-queue-1",
	}, nil)
	if resp.StatusCode != http.StatusOK || string(data2) != string(data) {
		t.Fatalf("expected idempotent queued response, got %s vs %s", data2, data)
	}

	// Node sends a hot stream_event at seq=5.
	sendNodeFrame(protocol.FrameStreamEvent, "ev-5", protocol.TranscriptEvent{
		EventID:   "hot-ev-5",
		SessionID: createSessOut.Session.ID,
		Seq:       5,
		Kind:      "assistant_message",
		Payload:   json.RawMessage(`{"text":"hot cached response needleXYZ"}`),
		EmittedAt: time.Now().UTC(),
	})

	// Wait for SSE session.event & hot cache write.
	deadline := time.After(3 * time.Second)
	sawSessionEvent := false
	for !sawSessionEvent {
		select {
		case ev := <-sseEvents:
			if strings.HasPrefix(ev, "session.event:") && strings.Contains(ev, "hot-ev-5") {
				sawSessionEvent = true
			}
		case <-deadline:
			t.Fatal("timed out waiting for session.event over SSE")
		}
	}

	// FTS5 search finds the cached event.
	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions/search?q=needleXYZ", nil, nil)
	if resp.StatusCode != http.StatusOK || !strings.Contains(string(data), "hot-ev-5") {
		t.Fatalf("expected search match for needleXYZ, got %d %s", resp.StatusCode, data)
	}

	// Cold-history fallback: request before_seq=5&limit=10 -> hot cache has 1 event (< 10) -> calls node RPC and merges!
	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions/"+createSessOut.Session.ID+"/events?before_seq=5&limit=10", nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("cold history events status=%d body=%s", resp.StatusCode, data)
	}
	var eventsOut struct {
		Events     []protocol.TranscriptEvent `json:"events"`
		HasMore    bool                       `json:"has_more"`
		ColdSource string                     `json:"cold_source"`
	}
	if err := json.Unmarshal(data, &eventsOut); err != nil {
		t.Fatalf("unmarshal eventsOut: %v", err)
	}
	if eventsOut.ColdSource != "node" || len(eventsOut.Events) != 3 || eventsOut.Events[0].EventID != "cold-ev-1" || eventsOut.Events[1].Kind != "user_message" || eventsOut.Events[2].Kind != "user_message" {
		t.Fatalf("unexpected cold history response: %+v", eventsOut)
	}

	// Stop session dispatches signed session.stop command.
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/"+createSessOut.Session.ID+"/stop", map[string]any{}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("stop status=%d body=%s", resp.StatusCode, data)
	}
	select {
	case cmd := <-receivedCmds:
		if cmd.Payload.Action != "session.stop" {
			t.Fatalf("expected session.stop command, got %s", cmd.Payload.Action)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("timed out waiting for session.stop command")
	}

	// Poll until the async command_result handler transitions session status back to idle.
	idleDeadline := time.After(3 * time.Second)
	idleTicker := time.NewTicker(20 * time.Millisecond)
	defer idleTicker.Stop()
	var lastStatus protocol.SessionStatus
	for {
		resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions/"+createSessOut.Session.ID, nil, nil)
		if resp.StatusCode != http.StatusOK {
			t.Fatalf("get session status=%d body=%s", resp.StatusCode, data)
		}
		var sessOut struct {
			Session store.SessionRecord `json:"session"`
		}
		if err := json.Unmarshal(data, &sessOut); err != nil {
			t.Fatalf("unmarshal session: %v", err)
		}
		lastStatus = sessOut.Session.Status
		if lastStatus == protocol.StatusIdle {
			break
		}
		select {
		case <-idleDeadline:
			t.Fatalf("timed out waiting for session status to reach idle; last status=%q", lastStatus)
		case <-idleTicker.C:
		}
	}

	// Now session is idle -> POST /messages dispatches signed session.send and is idempotent on client_token.
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/"+createSessOut.Session.ID+"/messages", map[string]string{
		"text":         "direct send prompt",
		"client_token": "tok-send-1",
	}, nil)
	if resp.StatusCode != http.StatusOK || !strings.Contains(string(data), `"dispatched"`) {
		t.Fatalf("expected dispatched response, got %d %s", resp.StatusCode, data)
	}
	select {
	case cmd := <-receivedCmds:
		if cmd.Payload.Action != "session.send" {
			t.Fatalf("expected session.send command, got %s", cmd.Payload.Action)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("timed out waiting for session.send command")
	}

	// Idempotent retry does not send a second command.
	resp, data2 = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/"+createSessOut.Session.ID+"/messages", map[string]string{
		"text":         "direct send prompt",
		"client_token": "tok-send-1",
	}, nil)
	var firstReceipt, replayReceipt struct {
		OperationID  string `json:"operation_id"`
		CommandID    string `json:"command_id"`
		ReceiptState string `json:"receipt_state"`
	}
	if err := json.Unmarshal(data, &firstReceipt); err != nil {
		t.Fatalf("decode first receipt: %v", err)
	}
	if err := json.Unmarshal(data2, &replayReceipt); err != nil {
		t.Fatalf("decode replay receipt: %v", err)
	}
	if resp.StatusCode != http.StatusOK || firstReceipt.OperationID == "" || firstReceipt.OperationID != replayReceipt.OperationID || firstReceipt.CommandID == "" || firstReceipt.CommandID != replayReceipt.CommandID {
		t.Fatalf("idempotent replay changed operation or command: first=%s replay=%s", data, data2)
	}
	if replayReceipt.ReceiptState != "dispatched" && replayReceipt.ReceiptState != "running" {
		t.Fatalf("retry did not return current receipt state: %s", data2)
	}
	select {
	case extra := <-receivedCmds:
		t.Fatalf("unexpected duplicate command dispatched on retry: %+v", extra.Payload)
	case <-time.After(100 * time.Millisecond):
	}

	// Queue CRUD endpoints work.
	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions/"+createSessOut.Session.ID+"/queue", nil, nil)
	if resp.StatusCode != http.StatusOK || !strings.Contains(string(data), "follow up prompt") {
		t.Fatalf("unexpected queue list: %d %s", resp.StatusCode, data)
	}

	// System info endpoint returns cache stats and policy.
	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/system/info", nil, nil)
	if resp.StatusCode != http.StatusOK || !strings.Contains(string(data), `"cache_stats"`) || !strings.Contains(string(data), `"cache_policy"`) {
		t.Fatalf("unexpected system/info response: %d %s", resp.StatusCode, data)
	}

	// Static SPA serving checks.
	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/assets/app.js", nil, nil)
	if resp.StatusCode != http.StatusOK || !strings.Contains(resp.Header.Get("Cache-Control"), "immutable") {
		t.Fatalf("unexpected asset response: status=%d cc=%s body=%s", resp.StatusCode, resp.Header.Get("Cache-Control"), data)
	}
	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/workspace", nil, nil)
	if resp.StatusCode != http.StatusOK || resp.Header.Get("Cache-Control") != "no-cache" || !strings.Contains(string(data), "SPA") {
		t.Fatalf("unexpected SPA fallback response: status=%d cc=%s body=%s", resp.StatusCode, resp.Header.Get("Cache-Control"), data)
	}
	resp, _ = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/unknown-route", nil, nil)
	if resp.StatusCode != http.StatusNotFound {
		t.Fatalf("expected 404 for unknown /api/ route, got %d", resp.StatusCode)
	}

	// Delete node disconnects WS and removes node.
	resp, _ = doJSONReq(t, env.client, http.MethodDelete, env.srv.URL+"/api/v1/nodes/"+enrollOut.NodeID, nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("delete node status=%d", resp.StatusCode)
	}
	resp, _ = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/nodes/"+enrollOut.NodeID, nil, nil)
	if resp.StatusCode != http.StatusNotFound {
		t.Fatalf("expected 404 after deleting node, got %d", resp.StatusCode)
	}
}
