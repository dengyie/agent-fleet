package api_test

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/cookiejar"
	"strings"
	"testing"
	"time"

	"github.com/coder/websocket"
	"github.com/dengyie/agent-fleet/internal/hub/auth"
	"github.com/dengyie/agent-fleet/internal/hub/monitor"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestWave2AMultiTurnSeqUserPromptStatusSlotAndCommands(t *testing.T) {
	env := newTestEnv(t)
	nodeID, wsConn, sendFrame, sseEvents := setupAdminAndNodeWS(t, env)

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	receivedCmds := make(chan protocol.SignedCommand, 16)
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

	// 1. Create session with model/effort/mode/rotation_group and initial prompt.
	resp, data := doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions", map[string]any{
		"node_id":        nodeID,
		"engine":         "agy",
		"project":        "agent-fleet",
		"account_slot":   1,
		"rotation_group": "pool-a",
		"model":          "gemini-2.5-pro",
		"effort":         "high",
		"mode":           "auto",
		"prompt":         "turn 1 prompt",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("create session failed: %d %s", resp.StatusCode, data)
	}
	var createOut struct {
		Session   store.SessionRecord `json:"session"`
		CommandID string              `json:"command_id"`
	}
	if err := json.Unmarshal(data, &createOut); err != nil {
		t.Fatalf("unmarshal create session: %v", err)
	}
	if createOut.Session.Model != "gemini-2.5-pro" || createOut.Session.Effort != "high" ||
		createOut.Session.Mode != "auto" || createOut.Session.RotationGroup != "pool-a" ||
		createOut.Session.LastSeq != 1 {
		t.Fatalf("unexpected persisted session runtime metadata: %+v", createOut.Session)
	}

	select {
	case sc := <-receivedCmds:
		var startArgs protocol.SessionStartArgs
		if err := json.Unmarshal(sc.Payload.Args, &startArgs); err != nil {
			t.Fatalf("unmarshal SessionStartArgs: %v", err)
		}
		if startArgs.Model != "gemini-2.5-pro" || startArgs.Effort != "high" ||
			startArgs.Mode != "auto" || startArgs.RotationGroup != "pool-a" || startArgs.StartSeq != 1 {
			t.Fatalf("unexpected SessionStartArgs: %+v", startArgs)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("timed out waiting for session.start")
	}

	// 2. Send FrameStreamEvent batch with colliding seq=1 + transient status="rotating".
	// Server must assign monotonic seq=2,3 and ignore "rotating" so session stays "running".
	sendFrame(protocol.FrameStreamEvent, "batch-1", []protocol.TranscriptEvent{
		{
			EventID:   "node-ev-collide-1",
			SessionID: createOut.Session.ID,
			Seq:       1,
			Kind:      "assistant_delta",
			Payload:   json.RawMessage(`{"text":"working..."}`),
			EmittedAt: time.Now().UTC(),
		},
		{
			EventID:   "node-ev-rotating",
			SessionID: createOut.Session.ID,
			Seq:       1,
			Kind:      "status",
			Payload:   json.RawMessage(`{"status":"rotating"}`),
			EmittedAt: time.Now().UTC(),
		},
	})
	waitForSSE(t, sseEvents, "session.event", "node-ev-rotating")

	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions/"+createOut.Session.ID, nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("get session failed: %d %s", resp.StatusCode, data)
	}
	var sessGet struct {
		Session store.SessionRecord `json:"session"`
	}
	_ = json.Unmarshal(data, &sessGet)
	if sessGet.Session.Status != protocol.StatusRunning || sessGet.Session.LastSeq != 3 {
		t.Fatalf("expected status=running and last_seq=3 after rotating event, got %+v", sessGet.Session)
	}

	// 3. FrameTurnResult updates owning AccountSlot=4.
	sendFrame(protocol.FrameTurnResult, "turn-rot-1", protocol.TurnDiffPayload{
		TurnID:      "turn-rot-1",
		SessionID:   createOut.Session.ID,
		CommandID:   createOut.CommandID,
		TurnIndex:   1,
		Status:      "completed",
		Summary:     "Rotated to slot 4",
		AccountSlot: 4,
		CreatedAt:   time.Now().UTC(),
	})
	waitForSSE(t, sseEvents, "turn.completed", "turn-rot-1")

	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions/"+createOut.Session.ID, nil, nil)
	_ = json.Unmarshal(data, &sessGet)
	if sessGet.Session.AccountSlot != 4 {
		t.Fatalf("expected account_slot persisted to 4, got %d", sessGet.Session.AccountSlot)
	}

	// 4. Enqueue follow-up prompt while running, then emit status="completed" -> normalized to "idle" -> drains queue!
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/"+createOut.Session.ID+"/queue", map[string]any{
		"prompt": "turn 2 queued prompt",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("enqueue prompt failed: %d %s", resp.StatusCode, data)
	}

	sendFrame(protocol.FrameStreamEvent, "ev-completed", protocol.TranscriptEvent{
		EventID:   "node-ev-completed",
		SessionID: createOut.Session.ID,
		Seq:       2, // deliberately stale seq -> server must bump to 4
		Kind:      "status",
		Payload:   json.RawMessage(`{"status":"completed"}`),
		EmittedAt: time.Now().UTC(),
	})

	select {
	case sc := <-receivedCmds:
		if sc.Payload.Action != "session.send" {
			t.Fatalf("expected drained session.send, got %s", sc.Payload.Action)
		}
		var sendArgs protocol.SessionSendArgs
		if err := json.Unmarshal(sc.Payload.Args, &sendArgs); err != nil {
			t.Fatalf("unmarshal drained SessionSendArgs: %v", err)
		}
		if sendArgs.Text != "turn 2 queued prompt" || sendArgs.AccountSlot != 4 ||
			sendArgs.Model != "gemini-2.5-pro" || sendArgs.StartSeq != 5 {
			t.Fatalf("unexpected drained SessionSendArgs: %+v", sendArgs)
		}

		// Finish Turn 2 with large output (> 8 KiB) to verify SSE truncation + GET /api/v1/commands/{id}.
		largeText := strings.Repeat("Z", 12*1024)
		outBytes, _ := json.Marshal(map[string]string{"summary": largeText})
		sendFrame(protocol.FrameCommandResult, "res-turn-2", protocol.CommandResult{
			CommandID:  sc.Payload.CommandID,
			SessionID:  createOut.Session.ID,
			Status:     "succeeded",
			Output:     outBytes,
			FinishedAt: time.Now().UTC(),
		})

		cmdSSE := waitForSSE(t, sseEvents, "command.updated", `"succeeded"`)
		dataJSON := strings.TrimPrefix(cmdSSE, "command.updated:")
		var ssePayload struct {
			CommandID string `json:"command_id"`
			Output    string `json:"output"`
		}
		if err := json.Unmarshal([]byte(dataJSON), &ssePayload); err != nil {
			t.Fatalf("unmarshal command.updated SSE: %v", err)
		}
		if ssePayload.CommandID != sc.Payload.CommandID || len(ssePayload.Output) == 0 || len(ssePayload.Output) > 8*1024 {
			t.Fatalf("expected truncated output <= 8 KiB for %s in command.updated SSE, got id=%s len=%d", sc.Payload.CommandID, ssePayload.CommandID, len(ssePayload.Output))
		}

		resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/commands/"+sc.Payload.CommandID, nil, nil)
		if resp.StatusCode != http.StatusOK || !strings.Contains(string(data), `"succeeded"`) {
			t.Fatalf("GET /commands/{id} failed: %d %s", resp.StatusCode, data)
		}
	case <-time.After(4 * time.Second):
		t.Fatal("timed out waiting for drained session.send")
	}

	// 5. Turn 3 via POST /messages with runtime overrides persists and forwards them.
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/"+createOut.Session.ID+"/messages", map[string]any{
		"text":           "turn 3 override",
		"client_token":   "tok-override-3",
		"model":          "claude-sonnet-4",
		"effort":         "medium",
		"mode":           "plan",
		"rotation_group": "pool-b",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("send message with overrides failed: %d %s", resp.StatusCode, data)
	}
	select {
	case sc := <-receivedCmds:
		var sendArgs protocol.SessionSendArgs
		_ = json.Unmarshal(sc.Payload.Args, &sendArgs)
		if sendArgs.Model != "claude-sonnet-4" || sendArgs.Effort != "medium" ||
			sendArgs.Mode != "plan" || sendArgs.RotationGroup != "pool-b" {
			t.Fatalf("unexpected override SessionSendArgs: %+v", sendArgs)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("timed out waiting for turn 3 session.send")
	}

	// Verify monotonic events in transcript cache (1..6) with both user_messages cached.
	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions/"+createOut.Session.ID+"/events", nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("GET events failed: %d %s", resp.StatusCode, data)
	}
	var evOut struct {
		Events []protocol.TranscriptEvent `json:"events"`
	}
	_ = json.Unmarshal(data, &evOut)
	if len(evOut.Events) < 6 {
		t.Fatalf("expected >= 6 cached events, got %d (%s)", len(evOut.Events), data)
	}
	for i := 1; i < len(evOut.Events); i++ {
		if evOut.Events[i].Seq <= evOut.Events[i-1].Seq {
			t.Fatalf("non-monotonic seq at index %d: %d <= %d", i, evOut.Events[i].Seq, evOut.Events[i-1].Seq)
		}
	}
}

func TestWave2AColdHistoryReplaceQueueSwapIDORAndCommentSSE(t *testing.T) {
	env := newTestEnv(t)
	nodeID, wsConn, _, sseEvents := setupAdminAndNodeWS(t, env)

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	go func() {
		for {
			_, raw, err := wsConn.Read(ctx)
			if err != nil {
				return
			}
			frame, err := protocol.DecodeFrame(raw)
			if err != nil || frame.Type != protocol.FrameRPCRequest {
				continue
			}
			req, err := protocol.DecodePayload[protocol.RPCRequest](frame)
			if err != nil || req.Method != "session.read_history" {
				continue
			}
			var hr protocol.ReadHistoryRequest
			_ = json.Unmarshal(req.Params, &hr)
			respFrame, _ := protocol.NewFrame(protocol.FrameRPCResponse, frame.ID, protocol.RPCResponse{
				OK: true,
				Result: mustJSON(protocol.ReadHistoryResponse{
					SessionID: hr.SessionID,
					HasMore:   false,
					Events: []protocol.TranscriptEvent{
						{
							EventID:   "cold-full-1",
							Seq:       1,
							Kind:      "user_message",
							Payload:   json.RawMessage(`{"text":"hydrated turn 1"}`),
							EmittedAt: time.Now().UTC().Add(-time.Minute),
						},
						{
							EventID:   "cold-full-2",
							Seq:       2,
							Kind:      "assistant_message",
							Payload:   json.RawMessage(`{"text":"hydrated reply 1"}`),
							EmittedAt: time.Now().UTC(),
						},
					},
				}),
			})
			b, _ := protocol.EncodeFrame(respFrame)
			_ = wsConn.Write(ctx, websocket.MessageText, b)
		}
	}()

	// Create two sessions.
	s1, err := env.app.Store().UpsertSession(ctx, store.SessionRecord{
		ID:       "sess-cold-replace",
		NodeID:   nodeID,
		NativeID: "nat-cold-replace",
		Source:   protocol.SourceNativeAgent,
		Engine:   protocol.EngineClaudeCode,
		Title:    "Cold Replace",
		Status:   protocol.StatusIdle,
	})
	if err != nil {
		t.Fatalf("UpsertSession s1: %v", err)
	}
	s2, err := env.app.Store().UpsertSession(ctx, store.SessionRecord{
		ID:     "sess-other",
		NodeID: nodeID,
		Source: protocol.SourceNativeAgent,
		Engine: protocol.EngineClaudeCode,
		Title:  "Other Session",
		Status: protocol.StatusIdle,
	})
	if err != nil {
		t.Fatalf("UpsertSession s2: %v", err)
	}

	// Offset 0 cold history load replaces/hydrates cache and reads back cleanly.
	resp, data := doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions/"+s1.ID+"/events", nil, nil)
	if resp.StatusCode != http.StatusOK || !strings.Contains(string(data), "cold-full-1") || !strings.Contains(string(data), `"cold_source":"node"`) {
		t.Fatalf("cold history hydration failed: %d %s", resp.StatusCode, data)
	}

	// Comment create & update emit "comment.updated" SSE; cross-session PATCH returns 404 (IDOR).
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/"+s1.ID+"/comments", map[string]any{
		"file_path":  "main.go",
		"line_start": 10,
		"body":       "Check error",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("create comment failed: %d %s", resp.StatusCode, data)
	}
	var commentOut struct {
		Comment store.ReviewCommentRecord `json:"comment"`
	}
	_ = json.Unmarshal(data, &commentOut)
	waitForSSE(t, sseEvents, "comment.updated", commentOut.Comment.ID)

	resp, _ = doJSONReq(t, env.client, http.MethodPatch, env.srv.URL+"/api/v1/sessions/"+s2.ID+"/comments/"+commentOut.Comment.ID, map[string]string{
		"status": "resolved",
	}, nil)
	if resp.StatusCode != http.StatusNotFound {
		t.Fatalf("expected 404 on cross-session comment IDOR, got %d", resp.StatusCode)
	}

	resp, _ = doJSONReq(t, env.client, http.MethodPatch, env.srv.URL+"/api/v1/sessions/"+s1.ID+"/comments/"+commentOut.Comment.ID, map[string]string{
		"status": "resolved",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("resolve comment failed: %d", resp.StatusCode)
	}
	waitForSSE(t, sseEvents, "comment.updated", `"resolved"`)

	// Queue position swap + cross-session IDOR (404).
	var qIDs []string
	for _, pText := range []string{"first", "second", "third"} {
		resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/"+s1.ID+"/queue", map[string]any{
			"prompt": pText,
		}, nil)
		if resp.StatusCode != http.StatusOK {
			t.Fatalf("enqueue %s failed: %d %s", pText, resp.StatusCode, data)
		}
		var qOut struct {
			Item store.PromptQueueItem `json:"item"`
		}
		_ = json.Unmarshal(data, &qOut)
		qIDs = append(qIDs, qOut.Item.ID)
	}

	// IDOR: s2 trying to update/delete s1's queue item -> 404.
	resp, _ = doJSONReq(t, env.client, http.MethodPatch, env.srv.URL+"/api/v1/sessions/"+s2.ID+"/queue/"+qIDs[0], map[string]any{
		"position": 2,
	}, nil)
	if resp.StatusCode != http.StatusNotFound {
		t.Fatalf("expected 404 on cross-session queue PATCH IDOR, got %d", resp.StatusCode)
	}
	resp, _ = doJSONReq(t, env.client, http.MethodDelete, env.srv.URL+"/api/v1/sessions/"+s2.ID+"/queue/"+qIDs[0], nil, nil)
	if resp.StatusCode != http.StatusNotFound {
		t.Fatalf("expected 404 on cross-session queue DELETE IDOR, got %d", resp.StatusCode)
	}

	// Move "third" (pos 3) to pos 1 -> order becomes [third, first, second].
	resp, _ = doJSONReq(t, env.client, http.MethodPatch, env.srv.URL+"/api/v1/sessions/"+s1.ID+"/queue/"+qIDs[2], map[string]any{
		"position": 1,
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("queue position swap failed: %d", resp.StatusCode)
	}
	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions/"+s1.ID+"/queue", nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("list queue failed: %d %s", resp.StatusCode, data)
	}
	var qList struct {
		Items []store.PromptQueueItem `json:"items"`
	}
	_ = json.Unmarshal(data, &qList)
	if len(qList.Items) != 3 || qList.Items[0].Prompt != "third" || qList.Items[1].Prompt != "first" || qList.Items[2].Prompt != "second" {
		t.Fatalf("unexpected queue order after swap: %+v", qList.Items)
	}
}

func TestWave2ASecurityHeadersCSRFTraversalAPIKeysSSRFAndSecrets(t *testing.T) {
	env := newTestEnv(t)

	// 1. Setup admin with display_name and verify persisted in /auth/me + security headers.
	resp, data := doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/auth/setup", map[string]string{
		"username":     "admin",
		"password":     "secure-pass-123",
		"display_name": "Fleet Admin",
	}, nil)
	if resp.StatusCode != http.StatusOK || !strings.Contains(string(data), `"display_name":"Fleet Admin"`) {
		t.Fatalf("auth setup display_name failed: %d %s", resp.StatusCode, data)
	}
	if resp.Header.Get("X-Content-Type-Options") != "nosniff" ||
		resp.Header.Get("X-Frame-Options") != "DENY" ||
		resp.Header.Get("Referrer-Policy") != "same-origin" ||
		!strings.Contains(resp.Header.Get("Content-Security-Policy"), "frame-ancestors 'none'") {
		t.Fatalf("missing security headers: %v", resp.Header)
	}

	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/auth/me", nil, nil)
	if resp.StatusCode != http.StatusOK || !strings.Contains(string(data), `"display_name":"Fleet Admin"`) {
		t.Fatalf("auth/me display_name missing: %d %s", resp.StatusCode, data)
	}

	// 2. Windows backslash SPA path traversal blocked (404).
	for _, travPath := range []string{`/\..\secret.txt`, `/%5c..%5csecret.txt`, `/assets/..%5cindex.html`} {
		r, _ := doJSONReq(t, env.client, http.MethodGet, env.srv.URL+travPath, nil, nil)
		if r.StatusCode != http.StatusNotFound {
			t.Fatalf("expected 404 for traversal path %q, got %d", travPath, r.StatusCode)
		}
	}

	// 3. Origin CSRF check: mismatched Origin on mutating /api/ returns 403 csrf_origin_mismatch.
	evilHeaders := http.Header{"Origin": []string{"https://evil.example"}}
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/memories", map[string]string{
		"key": "k", "content": "v",
	}, evilHeaders)
	if resp.StatusCode != http.StatusForbidden || !strings.Contains(string(data), "csrf_origin_mismatch") {
		t.Fatalf("expected 403 csrf_origin_mismatch, got %d %s", resp.StatusCode, data)
	}
	// Matching Origin succeeds.
	okHeaders := http.Header{"Origin": []string{env.srv.URL}}
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/memories", map[string]string{
		"key": "k-ok", "content": "v-ok",
	}, okHeaders)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("expected 200 with matching Origin, got %d %s", resp.StatusCode, data)
	}

	// 4. API key CRUD + Bearer af_... auth on /api/v1/mcp + scope enforcement (403 on non-MCP).
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/api-keys", map[string]any{
		"name":   "mcp-client-1",
		"scopes": []string{"mcp"},
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("POST /api-keys failed: %d %s", resp.StatusCode, data)
	}
	var keyOut struct {
		APIKey store.APIKeyRecord `json:"api_key"`
		Key    string             `json:"key"`
	}
	if err := json.Unmarshal(data, &keyOut); err != nil {
		t.Fatalf("unmarshal api key: %v", err)
	}
	if !strings.HasPrefix(keyOut.Key, "af_") || keyOut.APIKey.ID == "" {
		t.Fatalf("unexpected api key response: %+v", keyOut)
	}

	bearerClient := &http.Client{Timeout: 5 * time.Second}
	bearerHdr := http.Header{"Authorization": []string{"Bearer " + keyOut.Key}}
	// Allowed on /api/v1/mcp (even if Origin header were sent, Bearer bypasses Origin CSRF).
	resp, data = doJSONReq(t, bearerClient, http.MethodPost, env.srv.URL+"/api/v1/mcp", map[string]any{
		"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": map[string]any{},
	}, bearerHdr)
	if resp.StatusCode != http.StatusOK || !strings.Contains(string(data), "agent-fleet-mcp") {
		t.Fatalf("Bearer API key /api/v1/mcp failed: %d %s", resp.StatusCode, data)
	}
	// Forbidden (403 insufficient_scope) on non-MCP endpoint.
	resp, data = doJSONReq(t, bearerClient, http.MethodGet, env.srv.URL+"/api/v1/nodes", nil, bearerHdr)
	if resp.StatusCode != http.StatusForbidden || !strings.Contains(string(data), "insufficient_scope") {
		t.Fatalf("expected 403 insufficient_scope on /nodes with mcp-only key, got %d %s", resp.StatusCode, data)
	}

	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/api-keys", nil, nil)
	if resp.StatusCode != http.StatusOK || !strings.Contains(string(data), keyOut.APIKey.ID) {
		t.Fatalf("GET /api-keys failed: %d %s", resp.StatusCode, data)
	}
	resp, _ = doJSONReq(t, env.client, http.MethodDelete, env.srv.URL+"/api/v1/api-keys/"+keyOut.APIKey.ID, nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("DELETE /api-keys/{id} failed: %d", resp.StatusCode)
	}
	resp, _ = doJSONReq(t, bearerClient, http.MethodPost, env.srv.URL+"/api/v1/mcp", map[string]any{
		"jsonrpc": "2.0", "id": 2, "method": "tools/list",
	}, bearerHdr)
	if resp.StatusCode != http.StatusUnauthorized {
		t.Fatalf("expected 401 for revoked API key, got %d", resp.StatusCode)
	}

	// 5. PUT /api/v1/settings/models is admin-only (403 for operator) and blocks 169.254.169.254.
	opHash, _ := auth.HashPassword("op-pass-123")
	_, err := env.app.Store().CreateUser(context.Background(), store.User{
		Username: "op-sec", PasswordHash: opHash, Role: "operator",
	})
	if err != nil {
		t.Fatalf("CreateUser: %v", err)
	}
	opJar, _ := cookiejar.New(nil)
	opClient := &http.Client{Jar: opJar, Timeout: 5 * time.Second}
	resp, _ = doJSONReq(t, opClient, http.MethodPost, env.srv.URL+"/api/v1/auth/login", map[string]string{
		"username": "op-sec", "password": "op-pass-123",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("operator login failed: %d", resp.StatusCode)
	}
	resp, _ = doJSONReq(t, opClient, http.MethodPut, env.srv.URL+"/api/v1/settings/models", map[string]any{
		"models": []any{},
	}, nil)
	if resp.StatusCode != http.StatusForbidden {
		t.Fatalf("expected 403 for operator PUT /settings/models, got %d", resp.StatusCode)
	}

	// SSRF rejection in Models, MCP, and Muse.
	resp, data = doJSONReq(t, env.client, http.MethodPut, env.srv.URL+"/api/v1/settings/models", map[string]any{
		"models": []map[string]any{
			{"provider": "openai", "model": "gpt-4o", "base_url": "http://169.254.169.254/latest"},
		},
	}, nil)
	if resp.StatusCode != http.StatusBadRequest || !strings.Contains(string(data), "ssrf_blocked") {
		t.Fatalf("expected 400 ssrf_blocked for model 169.254.169.254, got %d %s", resp.StatusCode, data)
	}
	resp, _ = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/mcp/connectors", map[string]any{
		"name": "evil", "url": "http://169.254.169.254/mcp", "enabled": true,
	}, nil)
	if resp.StatusCode != http.StatusBadRequest {
		t.Fatalf("expected 400 for SSRF MCP connector, got %d", resp.StatusCode)
	}
	resp, _ = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/muse/accounts", map[string]any{
		"name": "evil-muse", "cookie": "hatch_sess=abc", "base_url": "http://169.254.169.254",
	}, nil)
	if resp.StatusCode != http.StatusBadRequest {
		t.Fatalf("expected 400 for SSRF Muse account, got %d", resp.StatusCode)
	}

	// 6. Notification secret clearing booleans.
	resp, _ = doJSONReq(t, env.client, http.MethodPut, env.srv.URL+"/api/v1/settings/notifications", map[string]any{
		"telegram_bot_token": "123:secret-tok-9999",
		"telegram_chat_id":   "100",
		"webhook_url":        "https://hooks.example.com/abc",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("PUT notifications failed: %d", resp.StatusCode)
	}
	resp, data = doJSONReq(t, env.client, http.MethodPut, env.srv.URL+"/api/v1/settings/notifications", map[string]any{
		"telegram_chat_id":         "100",
		"clear_telegram_bot_token": true,
		"clear_webhook_secret":     true,
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("PUT notifications clear failed: %d %s", resp.StatusCode, data)
	}
	var notifOut struct {
		Notifications monitor.NotificationSettings `json:"notifications"`
	}
	_ = json.Unmarshal(data, &notifOut)
	if notifOut.Notifications.TelegramBotToken != "" || notifOut.Notifications.WebhookURL != "" {
		t.Fatalf("expected cleared notification secrets, got %+v", notifOut.Notifications)
	}
}

func TestWave2AAGYLoginStartCancelAndEvent(t *testing.T) {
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

	// Validation: slot outside 1..10 returns 400.
	resp, _ := doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/nodes/"+nodeID+"/agy/login/start", map[string]any{
		"slot": 0,
	}, nil)
	if resp.StatusCode != http.StatusBadRequest {
		t.Fatalf("expected 400 for slot=0, got %d", resp.StatusCode)
	}

	// Start AGY OAuth login.
	resp, data := doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/nodes/"+nodeID+"/agy/login/start", map[string]any{
		"slot": 2,
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("agy login start failed: %d %s", resp.StatusCode, data)
	}
	var startOut struct {
		CommandID    string `json:"command_id"`
		SessionToken string `json:"session_token"`
		Status       string `json:"status"`
	}
	if err := json.Unmarshal(data, &startOut); err != nil {
		t.Fatalf("unmarshal startOut: %v", err)
	}
	if startOut.CommandID == "" || startOut.SessionToken == "" || startOut.Status != "dispatched" {
		t.Fatalf("unexpected login start response: %+v", startOut)
	}

	select {
	case sc := <-receivedCmds:
		if sc.Payload.Action != "agy.login.start" {
			t.Fatalf("expected agy.login.start, got %s", sc.Payload.Action)
		}
		var args protocol.AGYLoginStartArgs
		_ = json.Unmarshal(sc.Payload.Args, &args)
		if args.Slot != 2 || args.SessionToken != startOut.SessionToken {
			t.Fatalf("unexpected AGYLoginStartArgs: %+v", args)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("timed out waiting for agy.login.start command")
	}

	// Node sends FrameAGYLoginEvent with updated AGYSlots -> updates telemetry + emits SSE.
	sendFrame(protocol.FrameAGYLoginEvent, "agy-ev-1", protocol.AGYLoginEventPayload{
		Slot:         2,
		SessionToken: startOut.SessionToken,
		Event:        "completed",
		Email:        "slot2@example.com",
		AGYSlots: []protocol.AGYSlotSummary{
			{Slot: 2, LoggedIn: true, AccountHint: "slot2@example.com", LastCheckedAt: time.Now().UTC()},
		},
	})
	waitForSSE(t, sseEvents, "node.updated", "slot2@example.com")
	waitForSSE(t, sseEvents, "agy.login.event", "slot2@example.com")

	// Cancel AGY OAuth login.
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/nodes/"+nodeID+"/agy/login/cancel", map[string]any{
		"slot":          2,
		"session_token": startOut.SessionToken,
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("agy login cancel failed: %d %s", resp.StatusCode, data)
	}
	select {
	case sc := <-receivedCmds:
		if sc.Payload.Action != "agy.login.cancel" {
			t.Fatalf("expected agy.login.cancel, got %s", sc.Payload.Action)
		}
		var args protocol.AGYLoginCancelArgs
		_ = json.Unmarshal(sc.Payload.Args, &args)
		if args.Slot != 2 || args.SessionToken != startOut.SessionToken {
			t.Fatalf("unexpected AGYLoginCancelArgs: %+v", args)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("timed out waiting for agy.login.cancel command")
	}
}

func mustJSON(v any) json.RawMessage {
	b, _ := json.Marshal(v)
	return b
}
