package api_test

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/cookiejar"
	"net/http/httptest"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/hub"
	"github.com/dengyie/agent-fleet/internal/hub/api"
	"github.com/dengyie/agent-fleet/internal/hub/auth"
	"github.com/dengyie/agent-fleet/internal/hub/config"
	hubcrypto "github.com/dengyie/agent-fleet/internal/hub/crypto"
	"github.com/dengyie/agent-fleet/internal/hub/monitor"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestWave64SessionArchiveAndBatchCleanup(t *testing.T) {
	env := newTestEnv(t)
	nodeID, wsConn, _, sseEvents := setupAdminAndNodeWS(t, env)

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	receivedCmds := make(chan protocol.SignedCommand, 8)
	nodeNonceCache := protocol.NewNonceCache(protocol.DefaultNonceTTL, protocol.DefaultMaxNonces)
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
			if err := protocol.VerifyCommand(env.hubPubKey, sc, time.Now().UTC(), nodeNonceCache); err != nil {
				continue
			}
			receivedCmds <- sc
		}
	}()

	createSess := func(engine, project string) store.SessionRecord {
		resp, data := doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions", map[string]any{
			"node_id": nodeID,
			"engine":  engine,
			"project": project,
		}, nil)
		if resp.StatusCode != http.StatusOK {
			t.Fatalf("create session failed: %d %s", resp.StatusCode, data)
		}
		var out struct {
			Session store.SessionRecord `json:"session"`
		}
		if err := json.Unmarshal(data, &out); err != nil {
			t.Fatalf("unmarshal session: %v", err)
		}
		return out.Session
	}

	s1 := createSess("codex", "proj-1")
	s2 := createSess("codex", "proj-2")
	s3 := createSess("claude_code", "proj-3")

	// Create an old idle codex session and an old running codex session directly via store.
	oldTime := time.Now().UTC().Add(-10 * 24 * time.Hour)
	oldIdle, err := env.app.Store().UpsertSession(ctx, store.SessionRecord{
		ID:        "sess-old-idle",
		NodeID:    nodeID,
		Source:    protocol.SourceNativeAgent,
		Engine:    protocol.EngineCodex,
		Project:   "proj-old",
		Title:     "Old Idle",
		Status:    protocol.StatusIdle,
		CreatedAt: oldTime,
		UpdatedAt: oldTime,
	})
	if err != nil {
		t.Fatalf("UpsertSession oldIdle: %v", err)
	}
	oldRunning, err := env.app.Store().UpsertSession(ctx, store.SessionRecord{
		ID:        "sess-old-running",
		NodeID:    nodeID,
		Source:    protocol.SourceNativeAgent,
		Engine:    protocol.EngineCodex,
		Project:   "proj-old-run",
		Title:     "Old Running",
		Status:    protocol.StatusRunning,
		CreatedAt: oldTime,
		UpdatedAt: oldTime,
	})
	if err != nil {
		t.Fatalf("UpsertSession oldRunning: %v", err)
	}

	// 1. Archive missing session -> 404.
	resp, _ := doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/no-such-session/archive", map[string]any{
		"archived": true,
	}, nil)
	if resp.StatusCode != http.StatusNotFound {
		t.Fatalf("expected 404 for missing session archive, got %d", resp.StatusCode)
	}

	// 2. Archive s1 -> 200, archived=true, archived_at set, SSE session.updated published.
	resp, data := doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/"+s1.ID+"/archive", map[string]any{
		"archived": true,
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("archive s1 failed: %d %s", resp.StatusCode, data)
	}
	var archOut struct {
		Session protocol.SessionSummary `json:"session"`
	}
	if err := json.Unmarshal(data, &archOut); err != nil {
		t.Fatalf("unmarshal archive response: %v", err)
	}
	if !archOut.Session.Archived || archOut.Session.ArchivedAt == nil {
		t.Fatalf("expected archived=true with archived_at, got %+v", archOut.Session)
	}
	waitForSSE(t, sseEvents, "session.updated", `"archived":true`)

	// 3. Default GET /sessions hides s1 and reports archived_count=1.
	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions", nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("GET /sessions failed: %d %s", resp.StatusCode, data)
	}
	var listOut struct {
		Sessions      []protocol.SessionSummary `json:"sessions"`
		ArchivedCount int                       `json:"archived_count"`
	}
	if err := json.Unmarshal(data, &listOut); err != nil {
		t.Fatalf("unmarshal list sessions: %v", err)
	}
	if listOut.ArchivedCount != 1 {
		t.Fatalf("expected archived_count=1, got %d", listOut.ArchivedCount)
	}
	for _, sess := range listOut.Sessions {
		if sess.ID == s1.ID {
			t.Fatalf("did not expect archived session %s in default list", s1.ID)
		}
	}

	// 4. GET /sessions?include_archived=true includes s1.
	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions?include_archived=true", nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("GET /sessions?include_archived=true failed: %d %s", resp.StatusCode, data)
	}
	var incListOut struct {
		Sessions      []protocol.SessionSummary `json:"sessions"`
		ArchivedCount int                       `json:"archived_count"`
	}
	if err := json.Unmarshal(data, &incListOut); err != nil {
		t.Fatalf("unmarshal include_archived list: %v", err)
	}
	if incListOut.ArchivedCount != 1 || len(incListOut.Sessions) != 5 {
		t.Fatalf("expected 5 sessions and archived_count=1, got len=%d archived=%d", len(incListOut.Sessions), incListOut.ArchivedCount)
	}

	// 5. Unarchive s1 -> archived=false.
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/"+s1.ID+"/archive", map[string]any{
		"archived": false,
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("unarchive s1 failed: %d %s", resp.StatusCode, data)
	}
	var unarchOut struct {
		Session protocol.SessionSummary `json:"session"`
	}
	if err := json.Unmarshal(data, &unarchOut); err != nil {
		t.Fatalf("unmarshal unarchive response: %v", err)
	}
	if unarchOut.Session.Archived || unarchOut.Session.ArchivedAt != nil {
		t.Fatalf("expected archived=false and nil archived_at, got %+v", unarchOut.Session)
	}

	// 6. Batch archive validation: empty request -> 400 invalid_request.
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/archive-batch", map[string]any{
		"session_ids":     []string{"  "},
		"older_than_days": 0,
	}, nil)
	if resp.StatusCode != http.StatusBadRequest || !strings.Contains(string(data), "invalid_request") {
		t.Fatalf("expected 400 invalid_request for empty batch request, got %d %s", resp.StatusCode, data)
	}

	// 7. Batch archive by older_than_days=5 & engine=codex -> archives oldIdle only (never running).
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/archive-batch", map[string]any{
		"older_than_days": 5,
		"engine":          "codex",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("batch archive older_than_days failed: %d %s", resp.StatusCode, data)
	}
	var batchOut struct {
		Affected int64 `json:"affected"`
	}
	_ = json.Unmarshal(data, &batchOut)
	if batchOut.Affected != 1 {
		t.Fatalf("expected affected=1 (oldIdle only), got %d (%s)", batchOut.Affected, data)
	}
	waitForSSE(t, sseEvents, "session.updated", `"batch_archived":1`)

	gotOldIdle, _ := env.app.Store().GetSession(ctx, oldIdle.ID)
	gotOldRunning, _ := env.app.Store().GetSession(ctx, oldRunning.ID)
	if !gotOldIdle.Archived || gotOldRunning.Archived {
		t.Fatalf("expected oldIdle archived and oldRunning unarchived, got idle=%v running=%v", gotOldIdle.Archived, gotOldRunning.Archived)
	}

	// 8. Batch archive explicit session_ids [s1, s2], then batch unarchive [s2].
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/archive-batch", map[string]any{
		"session_ids": []string{s1.ID, s2.ID},
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("batch archive by ids failed: %d %s", resp.StatusCode, data)
	}
	_ = json.Unmarshal(data, &batchOut)
	if batchOut.Affected != 2 {
		t.Fatalf("expected affected=2, got %d", batchOut.Affected)
	}

	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/archive-batch", map[string]any{
		"session_ids": []string{s2.ID},
		"archived":    false,
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("batch unarchive failed: %d %s", resp.StatusCode, data)
	}
	_ = json.Unmarshal(data, &batchOut)
	if batchOut.Affected != 1 {
		t.Fatalf("expected affected=1 on batch unarchive, got %d", batchOut.Affected)
	}

	// 9. Sending a message to archived s1 automatically unarchives it before dispatching.
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/"+s1.ID+"/messages", map[string]any{
		"text":         "wake up archived session",
		"client_token": "wake-s1-tok",
	}, nil)
	if resp.StatusCode != http.StatusOK || !strings.Contains(string(data), `"dispatched"`) {
		t.Fatalf("send message to archived session failed: %d %s", resp.StatusCode, data)
	}

	select {
	case cmd := <-receivedCmds:
		if cmd.Payload.Action != "session.send" || cmd.Payload.SessionID != s1.ID {
			t.Fatalf("unexpected dispatched command: %+v", cmd.Payload)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("timed out waiting for session.send command")
	}

	refetchedS1, err := env.app.Store().GetSession(ctx, s1.ID)
	if err != nil {
		t.Fatalf("GetSession s1: %v", err)
	}
	if refetchedS1.Archived || refetchedS1.ArchivedAt != nil {
		t.Fatalf("expected s1 auto-unarchived after sending message, got %+v", refetchedS1)
	}
	_ = s3
}

func TestWave64RemoteNodeProjectsAPI(t *testing.T) {
	env := newTestEnv(t)
	nodeID, wsConn, sendFrame, sseEvents := setupAdminAndNodeWS(t, env)

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	receivedCmds := make(chan protocol.SignedCommand, 4)
	nodeNonceCache := protocol.NewNonceCache(protocol.DefaultNonceTTL, protocol.DefaultMaxNonces)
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
			if err := protocol.VerifyCommand(env.hubPubKey, sc, time.Now().UTC(), nodeNonceCache); err != nil {
				continue
			}
			receivedCmds <- sc
		}
	}()

	// 1. Non-admin operator gets 403 Forbidden.
	opHash, _ := auth.HashPassword("op-pass-123")
	if _, err := env.app.Store().CreateUser(ctx, store.User{
		Username: "op-proj", PasswordHash: opHash, Role: "operator",
	}); err != nil {
		t.Fatalf("CreateUser operator: %v", err)
	}
	opJar, _ := cookiejar.New(nil)
	opClient := &http.Client{Jar: opJar, Timeout: 5 * time.Second}
	resp, _ := doJSONReq(t, opClient, http.MethodPost, env.srv.URL+"/api/v1/auth/login", map[string]string{
		"username": "op-proj", "password": "op-pass-123",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("operator login failed: %d", resp.StatusCode)
	}

	resp, _ = doJSONReq(t, opClient, http.MethodPut, env.srv.URL+"/api/v1/nodes/"+nodeID+"/projects", map[string]any{
		"projects": []map[string]string{{"name": "fleet", "path": "/srv/fleet"}},
	}, nil)
	if resp.StatusCode != http.StatusForbidden {
		t.Fatalf("expected 403 for operator PUT /nodes/{id}/projects, got %d", resp.StatusCode)
	}

	// 2. Missing node -> 404.
	resp, _ = doJSONReq(t, env.client, http.MethodPut, env.srv.URL+"/api/v1/nodes/missing-node/projects", map[string]any{
		"projects": []map[string]string{},
	}, nil)
	if resp.StatusCode != http.StatusNotFound {
		t.Fatalf("expected 404 for unknown node, got %d", resp.StatusCode)
	}

	// 3. Invalid project entries -> 400 invalid_request.
	invalidBodies := []map[string]any{
		{"projects": []map[string]string{{"name": "", "path": "/srv/a"}}},
		{"projects": []map[string]string{{"name": "a/b", "path": "/srv/a"}}},
		{"projects": []map[string]string{{"name": `a\b`, "path": "/srv/a"}}},
		{"projects": []map[string]string{{"name": ".", "path": "/srv/a"}}},
		{"projects": []map[string]string{{"name": "..", "path": "/srv/a"}}},
		{"projects": []map[string]string{{"name": "ok", "path": "   "}}},
		{"projects": []map[string]string{{"name": "dup", "path": "/srv/1"}, {"name": "dup", "path": "/srv/2"}}},
	}
	for i, body := range invalidBodies {
		resp, data := doJSONReq(t, env.client, http.MethodPut, env.srv.URL+"/api/v1/nodes/"+nodeID+"/projects", body, nil)
		if resp.StatusCode != http.StatusBadRequest || !strings.Contains(string(data), "invalid_request") {
			t.Fatalf("case %d: expected 400 invalid_request, got %d %s", i, resp.StatusCode, data)
		}
	}

	// 4. Valid admin request -> persists & dispatches signed node.update_projects command.
	resp, data := doJSONReq(t, env.client, http.MethodPut, env.srv.URL+"/api/v1/nodes/"+nodeID+"/projects", map[string]any{
		"projects": []map[string]string{
			{"name": " fleet ", "path": " /srv/fleet "},
			{"name": "docs", "path": "/srv/docs"},
		},
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("PUT /nodes/{id}/projects failed: %d %s", resp.StatusCode, data)
	}
	var putOut struct {
		CommandID string `json:"command_id"`
		Status    string `json:"status"`
	}
	if err := json.Unmarshal(data, &putOut); err != nil {
		t.Fatalf("unmarshal put response: %v", err)
	}
	if putOut.CommandID == "" || putOut.Status != "dispatched" {
		t.Fatalf("expected dispatched command, got %+v", putOut)
	}

	var dispatchedCmd protocol.SignedCommand
	select {
	case dispatchedCmd = <-receivedCmds:
		if dispatchedCmd.Payload.Action != "node.update_projects" || dispatchedCmd.Payload.CommandID != putOut.CommandID {
			t.Fatalf("unexpected command: %+v", dispatchedCmd.Payload)
		}
		var args protocol.NodeProjectsUpdateArgs
		if err := json.Unmarshal(dispatchedCmd.Payload.Args, &args); err != nil {
			t.Fatalf("unmarshal NodeProjectsUpdateArgs: %v", err)
		}
		if len(args.Projects) != 2 || args.Projects[0].Name != "fleet" || args.Projects[0].Path != "/srv/fleet" {
			t.Fatalf("unexpected normalized project args: %+v", args.Projects)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("timed out waiting for signed node.update_projects command")
	}

	// 5. Node sends FrameCommandResult with updated projects & project_roots -> updates telemetry & publishes node.updated.
	outBytes, _ := json.Marshal(map[string]any{
		"projects": []string{"fleet", "docs"},
		"project_roots": []protocol.ProjectRoot{
			{Name: "fleet", Path: "/srv/fleet"},
			{Name: "docs", Path: "/srv/docs"},
		},
	})
	sendFrame(protocol.FrameCommandResult, "cmd-res-proj", protocol.CommandResult{
		CommandID:  dispatchedCmd.Payload.CommandID,
		Status:     "succeeded",
		Output:     outBytes,
		FinishedAt: time.Now().UTC(),
	})

	waitForSSE(t, sseEvents, "node.updated", `"project_roots"`)

	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/nodes/"+nodeID, nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("GET /nodes/{id} failed: %d %s", resp.StatusCode, data)
	}
	var nodeOut struct {
		Status    string                 `json:"status"`
		Telemetry protocol.NodeTelemetry `json:"telemetry"`
	}
	if err := json.Unmarshal(data, &nodeOut); err != nil {
		t.Fatalf("unmarshal node: %v", err)
	}
	if nodeOut.Status != "online" {
		t.Fatalf("expected node status preserved as online, got %q", nodeOut.Status)
	}
	if len(nodeOut.Telemetry.Projects) != 2 || len(nodeOut.Telemetry.ProjectRoots) != 2 || nodeOut.Telemetry.ProjectRoots[1].Path != "/srv/docs" {
		t.Fatalf("expected updated telemetry projects/project_roots, got %+v", nodeOut.Telemetry)
	}
}

func TestWave64NotificationSettingsAndLiveDispatch(t *testing.T) {
	// Custom testEnv with PublicURL configured so LinkURL assertions are exact too.
	dataDir := t.TempDir()
	cfg := config.Default()
	cfg.DataDir = dataDir
	cfg.CookieSecure = false
	cfg.PublicURL = "https://fleet.example.com/"

	app, err := hub.NewApp(cfg, api.BuildInfo{Version: "test-v6"}, nil)
	if err != nil {
		t.Fatalf("NewApp: %v", err)
	}
	kr, err := hubcrypto.LoadOrCreateKeyRing(filepath.Join(dataDir, "hub_aead.key"))
	if err != nil {
		t.Fatalf("LoadOrCreateKeyRing: %v", err)
	}
	app.Server().SetNotifier(monitor.NewNotifier(monitor.NotifierConfig{
		Store:        app.Store(),
		KeyRing:      kr,
		AllowPrivate: true,
	}))

	ts := httptest.NewServer(app.Server())
	jar, _ := cookiejar.New(nil)
	client := &http.Client{Jar: jar, Timeout: 10 * time.Second}
	env := &testEnv{
		app:       app,
		srv:       ts,
		client:    client,
		dataDir:   dataDir,
		hubPubKey: app.HubPublicKey(),
	}
	t.Cleanup(func() {
		ts.Close()
		_ = app.Close()
	})

	var webhookMu sync.Mutex
	var events []monitor.AlertEvent
	eventCh := make(chan monitor.AlertEvent, 16)
	webhookSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var ev monitor.AlertEvent
		if err := json.NewDecoder(r.Body).Decode(&ev); err == nil {
			webhookMu.Lock()
			events = append(events, ev)
			webhookMu.Unlock()
			eventCh <- ev
		}
		w.WriteHeader(http.StatusOK)
	}))
	defer webhookSrv.Close()

	nodeID, wsConn, sendFrame, sseEvents := setupAdminAndNodeWS(t, env)

	// Drain WS commands for workflow steps and capture command IDs.
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	dispatchedCmds := make(chan protocol.SignedCommand, 8)
	nodeNonceCache := protocol.NewNonceCache(protocol.DefaultNonceTTL, protocol.DefaultMaxNonces)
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
			if err := protocol.VerifyCommand(env.hubPubKey, sc, time.Now().UTC(), nodeNonceCache); err != nil {
				continue
			}
			dispatchedCmds <- sc
		}
	}()

	// 1. PUT & GET /api/v1/settings/notifications persist notify_on_approval & notify_on_workflow.
	resp, data := doJSONReq(t, env.client, http.MethodPut, env.srv.URL+"/api/v1/settings/notifications", map[string]any{
		"webhook_url":        webhookSrv.URL,
		"notify_on_approval": true,
		"notify_on_workflow": true,
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("PUT /settings/notifications failed: %d %s", resp.StatusCode, data)
	}
	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/settings/notifications", nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("GET /settings/notifications failed: %d %s", resp.StatusCode, data)
	}
	var getNotif struct {
		Notifications monitor.NotificationSettings `json:"notifications"`
	}
	if err := json.Unmarshal(data, &getNotif); err != nil {
		t.Fatalf("unmarshal notifications: %v", err)
	}
	if !getNotif.Notifications.NotifyOnApproval || !getNotif.Notifications.NotifyOnWorkflow || !strings.HasPrefix(getNotif.Notifications.WebhookURL, "***") || getNotif.Notifications.WebhookURL == webhookSrv.URL {
		t.Fatalf("unexpected notification settings: %+v", getNotif.Notifications)
	}

	// 2. Create session and emit FrameApprovalRequest -> webhook receives approval.requested.
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions", map[string]any{
		"node_id": nodeID,
		"engine":  "codex",
		"project": "fleet",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("create session failed: %d %s", resp.StatusCode, data)
	}
	var sessOut struct {
		Session store.SessionRecord `json:"session"`
	}
	_ = json.Unmarshal(data, &sessOut)

	sendFrame(protocol.FrameApprovalRequest, "appr-live-1", protocol.ApprovalRequestPayload{
		RequestID: "req-live-1",
		SessionID: sessOut.Session.ID,
		NodeID:    nodeID,
		ToolName:  "bash",
		Command:   "curl -H 'Authorization: Bearer sk-proj-secret1234567890abcd' https://api.example.com",
		Summary:   "Run network command with token=sk-proj-secret1234567890abcd",
	})
	waitForSSE(t, sseEvents, "approval.requested", "req-live-1")

	waitEvent := func(expectedKind string) monitor.AlertEvent {
		t.Helper()
		deadline := time.After(4 * time.Second)
		for {
			select {
			case ev := <-eventCh:
				if ev.Kind == expectedKind {
					return ev
				}
			case <-deadline:
				t.Fatalf("timed out waiting for webhook event %q", expectedKind)
				return monitor.AlertEvent{}
			}
		}
	}

	apprEv := waitEvent("approval.requested")
	if apprEv.Severity != "warning" || apprEv.NodeID != nodeID || apprEv.SessionID != sessOut.Session.ID {
		t.Fatalf("unexpected approval event metadata: %+v", apprEv)
	}
	if !strings.Contains(apprEv.Title, "bash") || strings.Contains(apprEv.Summary, "secret1234567890abcd") {
		t.Fatalf("expected title with bash and redacted summary, got title=%q summary=%q", apprEv.Title, apprEv.Summary)
	}
	if apprEv.LinkURL != "https://fleet.example.com/workspace?session="+sessOut.Session.ID {
		t.Fatalf("unexpected approval LinkURL: %q", apprEv.LinkURL)
	}

	// 3. Create workflow job 1 and succeed -> webhook receives workflow.succeeded.
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/workflows", map[string]any{
		"title":   "Build Release",
		"kind":    "task",
		"node_id": nodeID,
		"engine":  "codex",
		"project": "fleet",
		"prompt":  "build binary",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("create workflow 1 failed: %d %s", resp.StatusCode, data)
	}
	var wf1Out struct {
		Job store.JobRecord `json:"job"`
	}
	_ = json.Unmarshal(data, &wf1Out)

	var wf1Cmd protocol.SignedCommand
	select {
	case wf1Cmd = <-dispatchedCmds:
	case <-time.After(3 * time.Second):
		t.Fatal("timed out waiting for workflow 1 command")
	}
	sendFrame(protocol.FrameCommandResult, "wf1-res", protocol.CommandResult{
		CommandID:  wf1Cmd.Payload.CommandID,
		Status:     "succeeded",
		Output:     json.RawMessage(`{"summary":"build ok"}`),
		FinishedAt: time.Now().UTC(),
	})

	wfSuccEv := waitEvent("workflow.succeeded")
	if wfSuccEv.JobID != wf1Out.Job.ID || wfSuccEv.NodeID != nodeID || wfSuccEv.LinkURL != "https://fleet.example.com/workflows" {
		t.Fatalf("unexpected workflow.succeeded event: %+v", wfSuccEv)
	}
	if !strings.Contains(wfSuccEv.Title, "Build Release") {
		t.Fatalf("expected workflow title in alert title, got %q", wfSuccEv.Title)
	}

	// 4. Create workflow job 2 and fail -> webhook receives workflow.failed.
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/workflows", map[string]any{
		"title":   "Deploy Canary",
		"kind":    "task",
		"node_id": nodeID,
		"engine":  "codex",
		"project": "fleet",
		"prompt":  "deploy canary",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("create workflow 2 failed: %d %s", resp.StatusCode, data)
	}
	var wf2Out struct {
		Job store.JobRecord `json:"job"`
	}
	_ = json.Unmarshal(data, &wf2Out)

	var wf2Cmd protocol.SignedCommand
	select {
	case wf2Cmd = <-dispatchedCmds:
	case <-time.After(3 * time.Second):
		t.Fatal("timed out waiting for workflow 2 command")
	}
	sendFrame(protocol.FrameCommandResult, "wf2-res", protocol.CommandResult{
		CommandID:  wf2Cmd.Payload.CommandID,
		Status:     "failed",
		Message:    "deploy failed with token=sk-proj-secret1234567890abcd",
		FinishedAt: time.Now().UTC(),
	})

	wfFailEv := waitEvent("workflow.failed")
	if wfFailEv.Severity != "error" || wfFailEv.JobID != wf2Out.Job.ID || wfFailEv.LinkURL != "https://fleet.example.com/workflows" {
		t.Fatalf("unexpected workflow.failed event: %+v", wfFailEv)
	}
	if !strings.Contains(wfFailEv.Title, "Deploy Canary") || strings.Contains(wfFailEv.Summary, "secret1234567890abcd") {
		t.Fatalf("expected redacted summary and title with Deploy Canary, got title=%q summary=%q", wfFailEv.Title, wfFailEv.Summary)
	}
}
