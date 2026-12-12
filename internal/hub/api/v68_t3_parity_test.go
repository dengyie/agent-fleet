package api_test

import (
	"context"
	"crypto/ed25519"
	"database/sql"
	"encoding/base64"
	"encoding/json"
	"fmt"
	"log/slog"
	"net/http"
	"net/http/cookiejar"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/coder/websocket"
	"github.com/dengyie/agent-fleet/internal/hub"
	"github.com/dengyie/agent-fleet/internal/hub/api"
	"github.com/dengyie/agent-fleet/internal/hub/config"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/node/agents"
	nodeconfig "github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/node/terminal"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

type capturedLogEntry struct {
	Level slog.Level
	Msg   string
	Attrs map[string]string
}

type capturingLogHandler struct {
	mu      *sync.Mutex
	entries *[]capturedLogEntry
	attrs   []slog.Attr
}

func newCapturingLogger() (*slog.Logger, *capturingLogHandler) {
	h := &capturingLogHandler{
		mu:      &sync.Mutex{},
		entries: &[]capturedLogEntry{},
	}
	return slog.New(h), h
}

func (h *capturingLogHandler) Enabled(_ context.Context, _ slog.Level) bool {
	return true
}

func (h *capturingLogHandler) Handle(_ context.Context, r slog.Record) error {
	attrs := make(map[string]string)
	for _, a := range h.attrs {
		attrs[a.Key] = a.Value.String()
	}
	r.Attrs(func(a slog.Attr) bool {
		attrs[a.Key] = a.Value.String()
		return true
	})
	h.mu.Lock()
	*h.entries = append(*h.entries, capturedLogEntry{
		Level: r.Level,
		Msg:   r.Message,
		Attrs: attrs,
	})
	h.mu.Unlock()
	return nil
}

func (h *capturingLogHandler) WithAttrs(attrs []slog.Attr) slog.Handler {
	merged := make([]slog.Attr, len(h.attrs)+len(attrs))
	copy(merged, h.attrs)
	copy(merged[len(h.attrs):], attrs)
	return &capturingLogHandler{mu: h.mu, entries: h.entries, attrs: merged}
}

func (h *capturingLogHandler) WithGroup(_ string) slog.Handler {
	return h
}

func (h *capturingLogHandler) countReason(reason string) int {
	h.mu.Lock()
	defer h.mu.Unlock()
	n := 0
	for _, e := range *h.entries {
		if e.Attrs["reason"] == reason {
			n++
		}
	}
	return n
}

func (h *capturingLogHandler) waitForReason(t *testing.T, reason string, timeout time.Duration) {
	t.Helper()
	deadline := time.Now().Add(timeout)
	for time.Now().Before(deadline) {
		if h.countReason(reason) > 0 {
			return
		}
		time.Sleep(20 * time.Millisecond)
	}
	t.Fatalf("timed out waiting for boundary violation reason=%q", reason)
}

func newTestEnvWithLogger(t *testing.T, logger *slog.Logger) *testEnv {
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
		Version:   "test-v68",
		Commit:    "abc1234",
		BuildDate: "2026-12-12",
	}, logger)
	if err != nil {
		t.Fatalf("NewApp: %v", err)
	}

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

func openTestSQLiteReadOnly(t *testing.T, dbPath string) *sql.DB {
	t.Helper()
	db, err := sql.Open("sqlite", dbPath)
	if err != nil {
		t.Fatalf("open sqlite %s: %v", dbPath, err)
	}
	t.Cleanup(func() { _ = db.Close() })
	return db
}

func runTestGit(t *testing.T, dir string, args ...string) string {
	t.Helper()
	cmd := exec.Command("git", append([]string{"-C", dir}, args...)...)
	out, err := cmd.CombinedOutput()
	if err != nil {
		t.Fatalf("git %v failed: %v\n%s", args, err, string(out))
	}
	return strings.TrimSpace(string(out))
}

func startWSNodeRPCResponder(
	t *testing.T,
	ctx context.Context,
	wsConn *websocket.Conn,
	hubPubKey ed25519.PublicKey,
	sendFrame func(protocol.FrameType, string, any),
	cmdCh chan<- protocol.SignedCommand,
	rpcHandler func(method string, params json.RawMessage) protocol.RPCResponse,
) {
	t.Helper()
	nonces := protocol.NewNonceCache(protocol.DefaultNonceTTL, protocol.DefaultMaxNonces)
	go func() {
		for {
			_, raw, err := wsConn.Read(ctx)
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
				if protocol.VerifyCommand(hubPubKey, sc, time.Now().UTC(), nonces) != nil {
					continue
				}
				if cmdCh != nil {
					cmdCh <- sc
				}
			case protocol.FrameRPCRequest:
				req, err := protocol.DecodePayload[protocol.RPCRequest](frame)
				if err != nil {
					continue
				}
				var resp protocol.RPCResponse
				if rpcHandler != nil {
					resp = rpcHandler(req.Method, req.Params)
				} else {
					resp = protocol.RPCResponse{OK: false, Error: "unhandled rpc"}
				}
				sendFrame(protocol.FrameRPCResponse, frame.ID, resp)
			}
		}
	}()
}

func TestV68CodexRolloutSessionSyncNoBoundaryViolation(t *testing.T) {
	logger, logs := newCapturingLogger()
	env := newTestEnvWithLogger(t, logger)
	nodeID, _, sendFrame, sseEvents := setupAdminAndNodeWS(t, env)

	projDir := t.TempDir()
	codexHome := t.TempDir()
	t.Setenv("AGF_CODEX_HOME", codexHome)

	rolloutDir := filepath.Join(codexHome, "sessions", "2026", "12", "12")
	if err := os.MkdirAll(rolloutDir, 0o755); err != nil {
		t.Fatalf("mkdir rolloutDir: %v", err)
	}
	innerUUID := "019b1234-5678-7abc-def0-123456789abc"
	rolloutFile := filepath.Join(rolloutDir, "rollout-2026-12-12T00-00-00-019b1234.jsonl")
	lines := []string{
		fmt.Sprintf(`{"timestamp":"2026-12-12T10:00:00Z","type":"session_meta","payload":{"id":%q,"cwd":%q,"model":"gpt-5.3-codex"}}`, innerUUID, projDir),
		`{"timestamp":"2026-12-12T10:00:01Z","type":"event_msg","payload":{"type":"user_message","message":"verify codex rollout sync"}}`,
		`{"timestamp":"2026-12-12T10:00:02Z","type":"event_msg","payload":{"type":"agent_message","message":"codex rollout events normalized"}}`,
	}
	if err := os.WriteFile(rolloutFile, []byte(strings.Join(lines, "\n")+"\n"), 0o600); err != nil {
		t.Fatalf("write rollout jsonl: %v", err)
	}

	entries, err := agents.NewCodexAdapter().DiscoverSessions(context.Background(), []nodeconfig.ProjectConfig{
		{Name: "agent-fleet", Path: projDir},
	})
	if err != nil {
		t.Fatalf("DiscoverSessions: %v", err)
	}
	if len(entries) != 1 {
		t.Fatalf("expected 1 codex rollout entry, got %d", len(entries))
	}
	entry := entries[0]
	if entry.NativeID != innerUUID {
		t.Fatalf("expected inner NativeID %q, got %q", innerUUID, entry.NativeID)
	}
	if len(entry.RecentEvents) < 2 {
		t.Fatalf("expected >= 2 recent events, got %d", len(entry.RecentEvents))
	}
	for _, ev := range entry.RecentEvents {
		if ev.SessionID != innerUUID {
			t.Fatalf("expected normalized event SessionID %q, got %q", innerUUID, ev.SessionID)
		}
	}

	sendFrame(protocol.FrameSessionSync, "codex-rollout-sync", protocol.SessionSyncPayload{
		NodeID:   nodeID,
		Sessions: entries,
	})
	waitForSSE(t, sseEvents, "session.updated", innerUUID)

	if count := logs.countReason("session_sync_event_not_owned"); count != 0 {
		t.Fatalf("expected 0 session_sync_event_not_owned violations, got %d", count)
	}

	resp, data := doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions", nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("list sessions failed: %d %s", resp.StatusCode, data)
	}
	var listOut struct {
		Sessions []store.SessionRecord `json:"sessions"`
	}
	if err := json.Unmarshal(data, &listOut); err != nil {
		t.Fatalf("unmarshal sessions: %v", err)
	}
	var syncedID string
	for _, s := range listOut.Sessions {
		if s.NativeID == innerUUID {
			syncedID = s.ID
			break
		}
	}
	if syncedID == "" {
		t.Fatalf("synced codex session %q not found in /api/v1/sessions", innerUUID)
	}

	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions/"+syncedID+"/events", nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("get session events failed: %d %s", resp.StatusCode, data)
	}
	if !strings.Contains(string(data), "verify codex rollout sync") || !strings.Contains(string(data), "codex rollout events normalized") {
		t.Fatalf("expected codex rollout events in /events response, got: %s", data)
	}

	cacheDB := openTestSQLiteReadOnly(t, filepath.Join(env.dataDir, "transcript_cache.db"))
	var cachedCount int
	if err := cacheDB.QueryRow(`SELECT COUNT(*) FROM cached_events WHERE session_id = ?`, syncedID).Scan(&cachedCount); err != nil {
		t.Fatalf("query transcript_cache.db: %v", err)
	}
	if cachedCount < 2 {
		t.Fatalf("expected >= 2 persisted events in transcript_cache.db, got %d", cachedCount)
	}
}

func TestV68TurnCheckpointPersistenceRevertAndPushSafety(t *testing.T) {
	env := newTestEnv(t)
	nodeID, wsConn, sendFrame, sseEvents := setupAdminAndNodeWS(t, env)

	projDir := t.TempDir()
	runTestGit(t, projDir, "init", "-b", "main")
	runTestGit(t, projDir, "config", "core.autocrlf", "false")
	runTestGit(t, projDir, "config", "user.email", "test@example.com")
	runTestGit(t, projDir, "config", "user.name", "Test User")

	appFile := filepath.Join(projDir, "app.txt")
	if err := os.WriteFile(appFile, []byte("base\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	runTestGit(t, projDir, "add", "app.txt")
	runTestGit(t, projDir, "commit", "-m", "initial commit")

	nodeCfg := &nodeconfig.NodeConfig{
		Projects: []nodeconfig.ProjectConfig{
			{Name: "agent-fleet", Path: projDir},
		},
	}

	wsCtx, wsCancel := context.WithCancel(context.Background())
	defer wsCancel()
	startWSNodeRPCResponder(t, wsCtx, wsConn, env.hubPubKey, sendFrame, nil, func(method string, params json.RawMessage) protocol.RPCResponse {
		switch method {
		case "git.status":
			var req protocol.GitStatusRequest
			_ = json.Unmarshal(params, &req)
			res, err := agents.GitStatus(wsCtx, nodeCfg, req)
			if err != nil {
				return protocol.RPCResponse{OK: false, Error: err.Error()}
			}
			b, _ := json.Marshal(res)
			return protocol.RPCResponse{OK: true, Result: b}
		case "git.revert_checkpoint":
			var req protocol.GitRevertRequest
			_ = json.Unmarshal(params, &req)
			res, err := agents.RevertToCheckpoint(wsCtx, nodeCfg, req.WorkDir, req.SessionID, req.TargetRef, req.ConfirmRevert)
			if err != nil {
				return protocol.RPCResponse{OK: false, Error: err.Error()}
			}
			b, _ := json.Marshal(res)
			return protocol.RPCResponse{OK: true, Result: b}
		case "git.push":
			var req protocol.GitPushRequest
			_ = json.Unmarshal(params, &req)
			res, err := agents.GitPush(wsCtx, nodeCfg, req)
			if err != nil {
				return protocol.RPCResponse{OK: false, Error: err.Error()}
			}
			b, _ := json.Marshal(res)
			return protocol.RPCResponse{OK: true, Result: b}
		default:
			return protocol.RPCResponse{OK: false, Error: "unsupported method: " + method}
		}
	})

	resp, data := doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions", map[string]any{
		"node_id":  nodeID,
		"engine":   "claude_code",
		"project":  "agent-fleet",
		"work_dir": projDir,
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("create session failed: %d %s", resp.StatusCode, data)
	}
	var createOut struct {
		Session store.SessionRecord `json:"session"`
	}
	_ = json.Unmarshal(data, &createOut)
	sess := createOut.Session

	// Modify file and capture turn checkpoint.
	if err := os.WriteFile(appFile, []byte("checkpoint-v1\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	cp := agents.CreateTurnCheckpoint(context.Background(), projDir, sess.ID, "turn-cp-1")
	if cp.Ref == "" || cp.Tree == "" || cp.State != "complete" {
		t.Fatalf("unexpected checkpoint result: %+v", cp)
	}

	// Mutate working tree after checkpoint so revert has work to restore.
	if err := os.WriteFile(appFile, []byte("dirty-after-checkpoint\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	extraFile := filepath.Join(projDir, "extra.txt")
	if err := os.WriteFile(extraFile, []byte("remove me\n"), 0o644); err != nil {
		t.Fatal(err)
	}

	sendFrame(protocol.FrameTurnResult, "turn-cp-frame", protocol.TurnDiffPayload{
		TurnID:          "turn-cp-1",
		SessionID:       sess.ID,
		TurnIndex:       1,
		Status:          "completed",
		Summary:         "Created checkpoint",
		CheckpointRef:   cp.Ref,
		CheckpointTree:  cp.Tree,
		CheckpointState: cp.State,
		CreatedAt:       time.Now().UTC(),
	})

	sseEv := waitForSSE(t, sseEvents, "turn.completed", "turn-cp-1")
	if !strings.Contains(sseEv, cp.Ref) || !strings.Contains(sseEv, cp.Tree) || !strings.Contains(sseEv, "complete") {
		t.Fatalf("turn.completed SSE missing checkpoint fields: %s", sseEv)
	}

	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions/"+sess.ID+"/turns", nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("GET /turns failed: %d %s", resp.StatusCode, data)
	}
	if !strings.Contains(string(data), cp.Ref) || !strings.Contains(string(data), cp.Tree) {
		t.Fatalf("GET /turns missing checkpoint fields: %s", data)
	}

	// Revert requires confirm_revert=true.
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/"+sess.ID+"/turns/turn-cp-1/revert", map[string]any{
		"confirm_revert": false,
	}, nil)
	if resp.StatusCode != http.StatusBadRequest {
		t.Fatalf("expected 400 when confirm_revert=false, got %d %s", resp.StatusCode, data)
	}

	// Execute revert.
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/"+sess.ID+"/turns/turn-cp-1/revert", map[string]any{
		"confirm_revert": true,
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("revert turn failed: %d %s", resp.StatusCode, data)
	}
	var revertOut protocol.GitRevertResponse
	if err := json.Unmarshal(data, &revertOut); err != nil {
		t.Fatalf("unmarshal revert response: %v", err)
	}
	if revertOut.RevertedToRef != cp.Ref || revertOut.SafetyBackupRef == "" {
		t.Fatalf("unexpected revert response: %+v", revertOut)
	}

	gotBytes, err := os.ReadFile(appFile)
	if err != nil || string(gotBytes) != "checkpoint-v1\n" {
		t.Fatalf("expected app.txt restored to checkpoint-v1, got %q err=%v", string(gotBytes), err)
	}
	if _, err := os.Stat(extraFile); !os.IsNotExist(err) {
		t.Fatalf("expected extra.txt removed after revert, stat err=%v", err)
	}

	// Git status reflects safety backup and exposes zero raw host work_dir.
	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions/"+sess.ID+"/git/status", nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("git/status failed: %d %s", resp.StatusCode, data)
	}
	if strings.Contains(string(data), projDir) {
		t.Fatalf("git/status leaked raw work_dir %q: %s", projDir, data)
	}
	var statusOut protocol.GitStatusResponse
	_ = json.Unmarshal(data, &statusOut)
	if !statusOut.IsGitRepo || len(statusOut.SafetyBackups) == 0 {
		t.Fatalf("expected git repo with safety backup ref, got %+v", statusOut)
	}

	// Push fails when confirm_push=false or expected_branch mismatches.
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/"+sess.ID+"/git/push", map[string]any{
		"confirm_push":    false,
		"expected_branch": "main",
	}, nil)
	if resp.StatusCode != http.StatusBadRequest {
		t.Fatalf("expected 400 when confirm_push=false, got %d %s", resp.StatusCode, data)
	}

	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/"+sess.ID+"/git/push", map[string]any{
		"confirm_push":    true,
		"expected_branch": "wrong-branch",
	}, nil)
	if resp.StatusCode != http.StatusBadRequest {
		t.Fatalf("expected 400 when expected_branch mismatches, got %d %s", resp.StatusCode, data)
	}

	// Verify audit_log has git.revert_checkpoint entry without raw work_dir.
	coreDB := openTestSQLiteReadOnly(t, filepath.Join(env.dataDir, "fleet.db"))
	var auditDetail string
	if err := coreDB.QueryRow(`SELECT detail_json FROM audit_log WHERE action = 'git.revert_checkpoint' AND target_id = ? ORDER BY id DESC LIMIT 1`, sess.ID).Scan(&auditDetail); err != nil {
		t.Fatalf("query git.revert_checkpoint audit: %v", err)
	}
	if !strings.Contains(auditDetail, cp.Ref) || strings.Contains(auditDetail, projDir) {
		t.Fatalf("unexpected audit detail: %s", auditDetail)
	}
}

func TestV68TerminalBrokerOwnershipSecurityAndLifecycle(t *testing.T) {
	logger, logs := newCapturingLogger()
	env := newTestEnvWithLogger(t, logger)
	nodeA, wsConnA, sendFrameA, sseEvents := setupAdminAndNodeWS(t, env)
	_, wsConnB, sendFrameB := enrollAndDialSecondNode(t, env, "node-b-term-attacker")

	projDir := t.TempDir()
	enabled := true
	nodeCfg := &nodeconfig.NodeConfig{
		EnableTerminalBroker: &enabled,
		Projects: []nodeconfig.ProjectConfig{
			{Name: "agent-fleet", Path: projDir},
		},
	}

	wsCtxA, wsCancelA := context.WithCancel(context.Background())
	defer wsCancelA()

	sendSafeA := func(ft protocol.FrameType, id string, payload any) {
		if wsCtxA.Err() != nil {
			return
		}
		f, err := protocol.NewFrame(ft, id, payload)
		if err != nil {
			return
		}
		b, err := protocol.EncodeFrame(f)
		if err != nil {
			return
		}
		_ = wsConnA.Write(wsCtxA, websocket.MessageText, b)
	}

	termMgr := terminal.NewManager(
		nodeCfg,
		agents.ValidateContainedWorkDir,
		func(payload protocol.TerminalOutputPayload) {
			sendSafeA(protocol.FrameTerminalOutput, "term-out", payload)
		},
		func(payload protocol.TerminalExitPayload) {
			sendSafeA(protocol.FrameTerminalExit, "term-exit", payload)
		},
	)
	t.Cleanup(termMgr.CloseAll)

	startWSNodeRPCResponder(t, wsCtxA, wsConnA, env.hubPubKey, sendFrameA, nil, func(method string, params json.RawMessage) protocol.RPCResponse {
		switch method {
		case "terminal.open":
			var req protocol.TerminalOpenRequest
			_ = json.Unmarshal(params, &req)
			res, err := termMgr.Open(wsCtxA, req)
			if err != nil {
				return protocol.RPCResponse{OK: false, Error: err.Error()}
			}
			b, _ := json.Marshal(res)
			return protocol.RPCResponse{OK: true, Result: b}
		case "terminal.input":
			var req protocol.TerminalInputRequest
			_ = json.Unmarshal(params, &req)
			if err := termMgr.WriteInput(req.TerminalID, req.DataB64); err != nil {
				return protocol.RPCResponse{OK: false, Error: err.Error()}
			}
			return protocol.RPCResponse{OK: true, Result: json.RawMessage(`{"ok":true}`)}
		case "terminal.resize":
			var req protocol.TerminalResizeRequest
			_ = json.Unmarshal(params, &req)
			if err := termMgr.Resize(req.TerminalID, req.Cols, req.Rows); err != nil {
				return protocol.RPCResponse{OK: false, Error: err.Error()}
			}
			return protocol.RPCResponse{OK: true, Result: json.RawMessage(`{"ok":true}`)}
		case "terminal.snapshot":
			var req protocol.TerminalSnapshotRequest
			_ = json.Unmarshal(params, &req)
			res, err := termMgr.Snapshot(req.TerminalID)
			if err != nil {
				return protocol.RPCResponse{OK: false, Error: err.Error()}
			}
			b, _ := json.Marshal(res)
			return protocol.RPCResponse{OK: true, Result: b}
		case "terminal.close":
			var req protocol.TerminalCloseRequest
			_ = json.Unmarshal(params, &req)
			if err := termMgr.Close(req.TerminalID); err != nil {
				return protocol.RPCResponse{OK: false, Error: err.Error()}
			}
			return protocol.RPCResponse{OK: true, Result: json.RawMessage(`{"ok":true}`)}
		default:
			return protocol.RPCResponse{OK: false, Error: "unsupported method: " + method}
		}
	})

	wsCtxB, wsCancelB := context.WithCancel(context.Background())
	defer wsCancelB()
	startWSNodeRPCResponder(t, wsCtxB, wsConnB, env.hubPubKey, sendFrameB, nil, nil)

	resp, data := doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions", map[string]any{
		"node_id":  nodeA,
		"engine":   "claude_code",
		"project":  "agent-fleet",
		"work_dir": projDir,
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("create session failed: %d %s", resp.StatusCode, data)
	}
	var createOut struct {
		Session store.SessionRecord `json:"session"`
	}
	_ = json.Unmarshal(data, &createOut)
	sessID := createOut.Session.ID

	// 1. Open terminal -> safe DTO returned (no raw work_dir).
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/"+sessID+"/terminals", map[string]any{
		"cols": 90,
		"rows": 25,
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("open terminal failed: %d %s", resp.StatusCode, data)
	}
	if strings.Contains(string(data), projDir) {
		t.Fatalf("open terminal response leaked raw work_dir %q: %s", projDir, data)
	}
	var termOut struct {
		TerminalID string `json:"terminal_id"`
		SessionID  string `json:"session_id"`
		NodeID     string `json:"node_id"`
		CwdLabel   string `json:"cwd_label"`
		Cols       int    `json:"cols"`
		Rows       int    `json:"rows"`
	}
	if err := json.Unmarshal(data, &termOut); err != nil || termOut.TerminalID == "" {
		t.Fatalf("invalid open terminal response: %v %s", err, data)
	}

	// List active terminals.
	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions/"+sessID+"/terminals", nil, nil)
	if resp.StatusCode != http.StatusOK || !strings.Contains(string(data), termOut.TerminalID) {
		t.Fatalf("list terminals failed: %d %s", resp.StatusCode, data)
	}

	// 2. Valid FrameTerminalOutput from owning node A reaches broker.
	validB64 := base64.StdEncoding.EncodeToString([]byte("VALID_NODE_A_OUTPUT"))
	sendFrameA(protocol.FrameTerminalOutput, "valid-out-1", protocol.TerminalOutputPayload{
		TerminalID: termOut.TerminalID,
		SessionID:  sessID,
		Seq:        9999,
		DataB64:    validB64,
	})
	waitForSSE(t, sseEvents, "terminal.output", validB64)

	// 3. Spoofed FrameTerminalOutput and FrameTerminalExit from node B must be dropped & trigger terminal_not_owned.
	spoofB64 := base64.StdEncoding.EncodeToString([]byte("SPOOFED_NODE_B_OUTPUT"))
	sendFrameB(protocol.FrameTerminalOutput, "spoof-out-1", protocol.TerminalOutputPayload{
		TerminalID: termOut.TerminalID,
		SessionID:  sessID,
		Seq:        10000,
		DataB64:    spoofB64,
	})
	logs.waitForReason(t, "terminal_not_owned", 3*time.Second)

	sendFrameB(protocol.FrameTerminalExit, "spoof-exit-1", protocol.TerminalExitPayload{
		TerminalID: termOut.TerminalID,
		SessionID:  sessID,
		ExitCode:   0,
		Reason:     "spoofed",
	})

	// Confirm spoofed output was never published to SSE and terminal is still tracked.
	drainDeadline := time.Now().Add(150 * time.Millisecond)
	for time.Now().Before(drainDeadline) {
		select {
		case ev := <-sseEvents:
			if strings.Contains(ev, spoofB64) {
				t.Fatalf("spoofed terminal output reached SSE broker: %s", ev)
			}
			if strings.HasPrefix(ev, "terminal.exit:") && strings.Contains(ev, "spoofed") {
				t.Fatalf("spoofed terminal exit reached SSE broker: %s", ev)
			}
		default:
			time.Sleep(15 * time.Millisecond)
		}
	}

	// Resize + Snapshot + Input RPCs.
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/terminals/"+termOut.TerminalID+"/resize", map[string]any{
		"cols": 120,
		"rows": 40,
	}, nil)
	if resp.StatusCode != http.StatusOK || !strings.Contains(string(data), `"cols":120`) {
		t.Fatalf("resize failed: %d %s", resp.StatusCode, data)
	}

	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/terminals/"+termOut.TerminalID+"/input", map[string]any{
		"data": "echo ok\r\n",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("input failed: %d %s", resp.StatusCode, data)
	}

	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/terminals/"+termOut.TerminalID+"/snapshot", nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("snapshot failed: %d %s", resp.StatusCode, data)
	}
	var snapOut protocol.TerminalSnapshotResponse
	if err := json.Unmarshal(data, &snapOut); err != nil || !snapOut.Running || snapOut.Cols != 120 || snapOut.Rows != 40 {
		t.Fatalf("unexpected snapshot: %+v err=%v", snapOut, err)
	}

	// 4. DELETE /terminals/{tid} closes cleanly.
	resp, data = doJSONReq(t, env.client, http.MethodDelete, env.srv.URL+"/api/v1/terminals/"+termOut.TerminalID, nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("delete terminal failed: %d %s", resp.StatusCode, data)
	}
	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions/"+sessID+"/terminals", nil, nil)
	if resp.StatusCode != http.StatusOK || strings.Contains(string(data), termOut.TerminalID) {
		t.Fatalf("expected closed terminal removed from list: %d %s", resp.StatusCode, data)
	}

	// 5. Open another terminal, disconnect node A -> cleans up tracked terminals & emits terminal.exit.
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/"+sessID+"/terminals", nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("open second terminal failed: %d %s", resp.StatusCode, data)
	}
	var term2 struct {
		TerminalID string `json:"terminal_id"`
	}
	_ = json.Unmarshal(data, &term2)

	wsCancelA()
	_ = wsConnA.Close(websocket.StatusNormalClosure, "test disconnect")

	exitEv := waitForSSE(t, sseEvents, "terminal.exit", term2.TerminalID)
	if !strings.Contains(exitEv, `"node_disconnected"`) {
		t.Fatalf("expected node_disconnected reason in terminal.exit SSE, got: %s", exitEv)
	}
	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions/"+sessID+"/terminals", nil, nil)
	if resp.StatusCode != http.StatusOK || strings.Contains(string(data), term2.TerminalID) {
		t.Fatalf("expected disconnected node terminal cleaned up: %d %s", resp.StatusCode, data)
	}
}

func TestV68AGYSlotConfigAndPolicyAuditPrivacy(t *testing.T) {
	env := newTestEnv(t)
	nodeID, wsConn, sendFrame, _ := setupAdminAndNodeWS(t, env)

	wsCtx, wsCancel := context.WithCancel(context.Background())
	defer wsCancel()
	cmds := make(chan protocol.SignedCommand, 8)
	startWSNodeRPCResponder(t, wsCtx, wsConn, env.hubPubKey, sendFrame, cmds, nil)

	secretAPIKey := "sk-ant-supersecretkey9876"
	secretProxyPass := "secretpass999"
	proxyURL := "http://proxyuser:" + secretProxyPass + "@127.0.0.1:7890"

	resp, data := doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/nodes/"+nodeID+"/agy/slot-config", map[string]any{
		"slot":         3,
		"auth_method":  "gemini-api-key",
		"api_key":      secretAPIKey,
		"gcp_project":  "proj-alpha",
		"gcp_location": "us-central1",
		"proxy_url":    proxyURL,
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("agy slot-config failed: %d %s", resp.StatusCode, data)
	}
	if strings.Contains(string(data), secretAPIKey) || strings.Contains(string(data), secretProxyPass) || strings.Contains(string(data), proxyURL) {
		t.Fatalf("HTTP response leaked secret or proxy_url: %s", data)
	}

	select {
	case sc := <-cmds:
		if sc.Payload.Action != "agy.set_slot_config" {
			t.Fatalf("expected agy.set_slot_config command, got %q", sc.Payload.Action)
		}
		var args protocol.AGYSetSlotConfigArgs
		if err := json.Unmarshal(sc.Payload.Args, &args); err != nil {
			t.Fatalf("unmarshal AGYSetSlotConfigArgs: %v", err)
		}
		if args.Slot != 3 || args.APIKey != secretAPIKey || args.ProxyURL != proxyURL {
			t.Fatalf("unexpected dispatched slot-config args: %+v", args)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("timed out waiting for agy.set_slot_config command")
	}

	coreDB := openTestSQLiteReadOnly(t, filepath.Join(env.dataDir, "fleet.db"))
	var detailRaw string
	if err := coreDB.QueryRow(`SELECT detail_json FROM audit_log WHERE action = 'agy.set_slot_config' AND target_id = ? ORDER BY id DESC LIMIT 1`, nodeID).Scan(&detailRaw); err != nil {
		t.Fatalf("query audit_log for agy.set_slot_config: %v", err)
	}
	if strings.Contains(detailRaw, secretAPIKey) || strings.Contains(detailRaw, secretProxyPass) || strings.Contains(detailRaw, "127.0.0.1:7890") {
		t.Fatalf("audit_log leaked secret or raw proxy_url: %s", detailRaw)
	}
	var detailMap map[string]any
	if err := json.Unmarshal([]byte(detailRaw), &detailMap); err != nil {
		t.Fatalf("unmarshal audit detail: %v", err)
	}
	if detailMap["slot"] != float64(3) ||
		detailMap["auth_method"] != "gemini-api-key" ||
		detailMap["has_api_key"] != true ||
		detailMap["gcp_project"] != "proj-alpha" ||
		detailMap["gcp_location"] != "us-central1" ||
		detailMap["proxy_configured"] != true {
		t.Fatalf("unexpected sanitized audit detail: %+v", detailMap)
	}

	// Policy bounds validation.
	for _, bad := range []map[string]any{
		{"max_concurrent_active_slots": 11},
		{"quota_probe_interval_minutes": 0},
		{"quota_probe_jitter_seconds": 121},
	} {
		r, body := doJSONReq(t, env.client, http.MethodPut, env.srv.URL+"/api/v1/nodes/"+nodeID+"/agy/policy", bad, nil)
		if r.StatusCode != http.StatusBadRequest {
			t.Fatalf("expected 400 for invalid policy %+v, got %d %s", bad, r.StatusCode, body)
		}
	}

	autoFalse := false
	resp, data = doJSONReq(t, env.client, http.MethodPut, env.srv.URL+"/api/v1/nodes/"+nodeID+"/agy/policy", map[string]any{
		"auto_quota_probe":             autoFalse,
		"quota_probe_interval_minutes": 30,
		"quota_probe_jitter_seconds":   10,
		"max_concurrent_active_slots":  4,
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("PUT agy/policy failed: %d %s", resp.StatusCode, data)
	}
	select {
	case sc := <-cmds:
		if sc.Payload.Action != "agy.set_policy" {
			t.Fatalf("expected agy.set_policy command, got %q", sc.Payload.Action)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("timed out waiting for agy.set_policy command")
	}

	var policyAudit string
	if err := coreDB.QueryRow(`SELECT detail_json FROM audit_log WHERE action = 'agy.set_policy' AND target_id = ? ORDER BY id DESC LIMIT 1`, nodeID).Scan(&policyAudit); err != nil {
		t.Fatalf("query audit_log for agy.set_policy: %v", err)
	}
	if !strings.Contains(policyAudit, `"max_concurrent_active_slots":4`) {
		t.Fatalf("unexpected agy.set_policy audit detail: %s", policyAudit)
	}
}

func TestV68UsageSummaryIncludesNodeEngineQuotas(t *testing.T) {
	env := newTestEnv(t)
	nodeID, _, sendFrame, sseEvents := setupAdminAndNodeWS(t, env)

	rem := 75
	used := 25
	sendFrame(protocol.FrameHeartbeat, "hb-quotas", map[string]any{
		"node_id":   nodeID,
		"node_name": "phase1-node",
		"telemetry": protocol.NodeTelemetry{
			OS:           "linux",
			Arch:         "amd64",
			Hostname:     "phase1-node",
			CPUCores:     8,
			AgentVersion: "v68-test",
			EngineQuotas: map[protocol.Engine]protocol.EngineQuotaSummary{
				protocol.EngineCodex: {
					Engine:      protocol.EngineCodex,
					Source:      "local_jsonl",
					Status:      "ok",
					AccountHint: "alice@example.com",
					PrimaryWindow: &protocol.EngineQuotaWindow{
						Label:        "5h",
						RemainingPct: &rem,
						UsedPct:      &used,
					},
					Tokens24h: 1200,
					UpdatedAt: time.Now().UTC(),
				},
			},
			AGYSlots: []protocol.AGYSlotSummary{
				{
					Slot:            1,
					HomeDir:         "/home/node/secret-home",
					GeminiDir:       "/home/node/secret-home/.gemini",
					LoggedIn:        true,
					AccountHint:     "slot1@example.com",
					AuthMethod:      "oauth-personal",
					ProxyConfigured: true,
					ProxyRedacted:   "http://user:***@127.0.0.1:7890",
					LastCheckedAt:   time.Now().UTC(),
				},
			},
			CollectedAt: time.Now().UTC(),
		},
	})
	waitForSSE(t, sseEvents, "node.updated", "local_jsonl")

	resp, data := doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/usage/summary?days=30", nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("GET /usage/summary failed: %d %s", resp.StatusCode, data)
	}
	if strings.Contains(string(data), "/home/node/secret-home") {
		t.Fatalf("/usage/summary leaked node host paths: %s", data)
	}

	var out struct {
		Summary struct {
			Days          int   `json:"days"`
			TotalRequests int64 `json:"total_requests"`
		} `json:"summary"`
		NodeEngineQuotas []struct {
			NodeID       string                                          `json:"node_id"`
			NodeName     string                                          `json:"node_name"`
			Status       string                                          `json:"status"`
			EngineQuotas map[protocol.Engine]protocol.EngineQuotaSummary `json:"engine_quotas"`
			AGYSlots     []map[string]any                                `json:"agy_slots"`
		} `json:"node_engine_quotas"`
	}
	if err := json.Unmarshal(data, &out); err != nil {
		t.Fatalf("unmarshal usage summary: %v", err)
	}
	if out.Summary.Days != 30 {
		t.Fatalf("expected summary.days=30, got %d", out.Summary.Days)
	}
	if len(out.NodeEngineQuotas) != 1 {
		t.Fatalf("expected 1 node in node_engine_quotas, got %d (%s)", len(out.NodeEngineQuotas), data)
	}
	nq := out.NodeEngineQuotas[0]
	if nq.NodeID != nodeID || nq.EngineQuotas[protocol.EngineCodex].Tokens24h != 1200 {
		t.Fatalf("unexpected node_engine_quotas entry: %+v", nq)
	}
	if len(nq.AGYSlots) != 1 || nq.AGYSlots[0]["home_dir"] != nil || nq.AGYSlots[0]["gemini_dir"] != nil {
		t.Fatalf("unexpected agy_slots summary (must omit host dirs): %+v", nq.AGYSlots)
	}
}
