package api_test

import (
	"bufio"
	"context"
	"crypto/ed25519"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/cookiejar"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/coder/websocket"
	"github.com/dengyie/agent-fleet/internal/hub/auth"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

func setupAdminAndNodeWS(t *testing.T, env *testEnv) (nodeID string, wsConn *websocket.Conn, sendFrame func(protocol.FrameType, string, any), sseEvents chan string) {
	return setupAdminAndNodeWSWithCapabilities(t, env, nil)
}

func setupAdminAndNodeWSWithCapabilities(t *testing.T, env *testEnv, capabilities map[string]protocol.CapabilityEvidence) (nodeID string, wsConn *websocket.Conn, sendFrame func(protocol.FrameType, string, any), sseEvents chan string) {
	t.Helper()

	resp, data := doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/auth/setup", map[string]string{
		"username": "admin",
		"password": "password123",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("setup failed: %d %s", resp.StatusCode, data)
	}

	sseCtx, cancelSSE := context.WithCancel(context.Background())
	t.Cleanup(cancelSSE)
	sseReq, err := http.NewRequestWithContext(sseCtx, http.MethodGet, env.srv.URL+"/api/v1/stream", nil)
	if err != nil {
		t.Fatalf("sse NewRequest: %v", err)
	}
	sseResp, err := env.client.Do(sseReq)
	if err != nil {
		t.Fatalf("connect sse: %v", err)
	}
	t.Cleanup(func() { _ = sseResp.Body.Close() })

	sseEvents = make(chan string, 128)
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

	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/nodes/enroll-token", map[string]string{
		"label": "phase1-box",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("enroll-token status=%d body=%s", resp.StatusCode, data)
	}
	var tokenOut struct {
		Token string `json:"token"`
	}
	_ = json.Unmarshal(data, &tokenOut)

	nodePub, nodePriv, err := protocol.GenerateKeyPair()
	if err != nil {
		t.Fatalf("GenerateKeyPair: %v", err)
	}
	nodeClient := &http.Client{Timeout: 5 * time.Second}
	resp, data = doJSONReq(t, nodeClient, http.MethodPost, env.srv.URL+"/api/v1/nodes/enroll", protocol.EnrollRequest{
		Token:     tokenOut.Token,
		NodeName:  "phase1-node",
		PublicKey: protocol.EncodePublicKey(nodePub),
		OS:        "linux",
		Arch:      "amd64",
		Projects:  []string{"agent-fleet"},
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("enroll status=%d body=%s", resp.StatusCode, data)
	}
	var enrollOut protocol.EnrollResponse
	_ = json.Unmarshal(data, &enrollOut)
	env.nodePriv = nodePriv

	wsURL := "ws" + strings.TrimPrefix(env.srv.URL, "http") + "/api/v1/node/ws"
	wsCtx, cancelWS := context.WithCancel(context.Background())
	t.Cleanup(cancelWS)
	wsConn, _, err = websocket.Dial(wsCtx, wsURL, &websocket.DialOptions{
		HTTPHeader: nodeSignedHeaders(t, nodePriv, enrollOut.NodeID),
	})
	if err != nil {
		t.Fatalf("websocket.Dial: %v", err)
	}
	t.Cleanup(func() { _ = wsConn.CloseNow() })

	sendFrame = func(ft protocol.FrameType, id string, payload any) {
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

	sendFrame(protocol.FrameHello, "hello-1", protocol.HelloPayload{
		NodeID:               enrollOut.NodeID,
		NodeName:             enrollOut.NodeName,
		ProtocolCapabilities: capabilities,
		Telemetry: protocol.NodeTelemetry{
			OS:           "linux",
			Arch:         "amd64",
			Hostname:     "phase1-node",
			CPUCores:     8,
			AgentVersion: "v6-test",
			Projects:     []string{"agent-fleet"},
		},
	})

	return enrollOut.NodeID, wsConn, sendFrame, sseEvents
}

func waitForSSE(t *testing.T, ch <-chan string, prefix, substr string) string {
	t.Helper()
	deadline := time.After(4 * time.Second)
	for {
		select {
		case ev := <-ch:
			if strings.HasPrefix(ev, prefix+":") && (substr == "" || strings.Contains(ev, substr)) {
				return ev
			}
		case <-deadline:
			t.Fatalf("timed out waiting for SSE event prefix=%q substr=%q", prefix, substr)
			return ""
		}
	}
}

func TestPhase1SessionSyncDedupeColdHistoryAndTakeover(t *testing.T) {
	env := newTestEnv(t)
	nodeID, wsConn, sendFrame, sseEvents := setupAdminAndNodeWS(t, env)

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	receivedCmds := make(chan protocol.SignedCommand, 8)
	var rpcCalls atomic.Int32
	lastHistoryReq := make(chan protocol.ReadHistoryRequest, 4)
	nodeNonceCache := protocol.NewNonceCache(protocol.DefaultNonceTTL, protocol.DefaultMaxNonces)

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
				if err := protocol.VerifyCommand(env.hubPubKey, sc, time.Now().UTC(), nodeNonceCache); err != nil {
					continue
				}
				receivedCmds <- sc
				ack, _ := protocol.NewFrame(protocol.FrameCommandAck, frame.ID, protocol.CommandAck{
					CommandID: sc.Payload.CommandID,
					Status:    "accepted",
					At:        time.Now().UTC(),
				})
				b, _ := protocol.EncodeFrame(ack)
				_ = wsConn.Write(ctx, websocket.MessageText, b)

				res, _ := protocol.NewFrame(protocol.FrameCommandResult, frame.ID, protocol.CommandResult{
					CommandID:  sc.Payload.CommandID,
					SessionID:  sc.Payload.SessionID,
					Status:     "succeeded",
					Output:     json.RawMessage(`{"native_id":"nat-updated-1","work_dir":"/repo/wt-1"}`),
					FinishedAt: time.Now().UTC(),
				})
				rb, _ := protocol.EncodeFrame(res)
				_ = wsConn.Write(ctx, websocket.MessageText, rb)

			case protocol.FrameRPCRequest:
				req, err := protocol.DecodePayload[protocol.RPCRequest](frame)
				if err != nil {
					continue
				}
				if req.Method == "session.read_history" {
					rpcCalls.Add(1)
					var hr protocol.ReadHistoryRequest
					_ = json.Unmarshal(req.Params, &hr)
					lastHistoryReq <- hr
					histResp := protocol.ReadHistoryResponse{
						SessionID: hr.SessionID,
						HasMore:   false,
						Events: []protocol.TranscriptEvent{
							{
								EventID:   "native-cold-1",
								Seq:       1,
								Kind:      "user_message",
								Payload:   json.RawMessage(`{"text":"hello from native cli"}`),
								EmittedAt: time.Now().UTC().Add(-10 * time.Minute),
							},
						},
					}
					resBytes, _ := json.Marshal(histResp)
					respFrame, _ := protocol.NewFrame(protocol.FrameRPCResponse, frame.ID, protocol.RPCResponse{
						OK:     true,
						Result: resBytes,
					})
					b, _ := protocol.EncodeFrame(respFrame)
					_ = wsConn.Write(ctx, websocket.MessageText, b)
				}
			}
		}
	}()

	// 1. Send FrameSessionSync with 1 session with recent_events (missing SessionID) and 1 cold-only session + AGYSlots.
	sendFrame(protocol.FrameSessionSync, "sync-1", protocol.SessionSyncPayload{
		NodeID: nodeID,
		Sessions: []protocol.SessionSyncEntry{
			{
				NativeID:    "claude-nat-1",
				Engine:      protocol.EngineClaudeCode,
				Project:     "fleet",
				Title:       "Discovered Session 1",
				Status:      protocol.StatusIdle,
				AccountSlot: 2,
				WorkDir:     "/repo/a",
				Capabilities: protocol.SessionCapabilities{
					Send: true, Queue: true, DiffReview: true,
				},
				UpdatedAt: time.Now().UTC(),
				RecentEvents: []protocol.TranscriptEvent{
					{
						EventID:   "sync-ev-1",
						Seq:       1,
						Kind:      "assistant_message",
						Payload:   json.RawMessage(`{"text":"synced greeting"}`),
						EmittedAt: time.Now().UTC(),
					},
				},
			},
			{
				NativeID:    "agy-nat-cold",
				Engine:      protocol.EngineAGY,
				Project:     "proj-cold",
				Title:       "Cold AGY Session",
				Status:      protocol.StatusIdle,
				AccountSlot: 1,
				WorkDir:     "/repo/cold",
				Capabilities: protocol.SessionCapabilities{
					Send: true,
				},
				UpdatedAt: time.Now().UTC(),
			},
		},
		AGYSlots: []protocol.AGYSlotSummary{
			{Slot: 1, LoggedIn: true, AccountHint: "a***@example.com", LastCheckedAt: time.Now().UTC()},
		},
	})

	waitForSSE(t, sseEvents, "session.updated", "Discovered Session 1")
	waitForSSE(t, sseEvents, "node.updated", "a***@example.com")

	// 2. Re-send FrameSessionSync with updated title for claude-nat-1 -> must deduplicate and preserve existing non-empty title.
	sendFrame(protocol.FrameSessionSync, "sync-2", protocol.SessionSyncPayload{
		NodeID: nodeID,
		Sessions: []protocol.SessionSyncEntry{
			{
				NativeID:    "claude-nat-1",
				Engine:      protocol.EngineClaudeCode,
				Project:     "fleet",
				Title:       "Discovered Session 1 Updated",
				Status:      protocol.StatusIdle,
				AccountSlot: 2,
				WorkDir:     "/repo/a",
				Capabilities: protocol.SessionCapabilities{
					Send: true, Queue: true, DiffReview: true,
				},
				UpdatedAt: time.Now().UTC(),
			},
		},
	})
	waitForSSE(t, sseEvents, "session.updated", "claude-nat-1")

	resp, data := doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions", nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("list sessions status=%d body=%s", resp.StatusCode, data)
	}
	if strings.Contains(string(data), `"work_dir"`) {
		t.Fatalf("list sessions unexpectedly emitted retired work_dir: %s", data)
	}
	var listOut struct {
		Sessions []struct {
			ID                  string `json:"id"`
			NativeID            string `json:"native_id"`
			Title               string `json:"title"`
			Project             string `json:"project"`
			AccountSlot         int    `json:"account_slot"`
			FileSearchAvailable bool   `json:"file_search_available"`
		} `json:"sessions"`
	}
	_ = json.Unmarshal(data, &listOut)
	if len(listOut.Sessions) != 2 {
		t.Fatalf("expected 2 deduplicated sessions, got %d (%s)", len(listOut.Sessions), data)
	}

	var claudeSess, agySess struct {
		ID                  string `json:"id"`
		NativeID            string `json:"native_id"`
		Title               string `json:"title"`
		Project             string `json:"project"`
		AccountSlot         int    `json:"account_slot"`
		FileSearchAvailable bool   `json:"file_search_available"`
	}
	for _, s := range listOut.Sessions {
		switch s.NativeID {
		case "claude-nat-1":
			claudeSess = s
		case "agy-nat-cold":
			agySess = s
		}
	}
	if claudeSess.Title != "Discovered Session 1" || claudeSess.Project != "fleet" || !claudeSess.FileSearchAvailable || claudeSess.AccountSlot != 2 {
		t.Fatalf("unexpected claude discovered session: %+v", claudeSess)
	}
	internalClaude, err := env.app.Store().GetSession(context.Background(), claudeSess.ID)
	if err != nil || internalClaude.WorkDir != "/repo/a" {
		t.Fatalf("node-local work dir was not retained internally: session=%+v err=%v", internalClaude, err)
	}

	// RecentEvents from FrameSessionSync were stamped with SessionID and cached.
	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions/"+claudeSess.ID+"/events", nil, nil)
	if resp.StatusCode != http.StatusOK || !strings.Contains(string(data), "sync-ev-1") {
		t.Fatalf("expected synced event cached, got %d %s", resp.StatusCode, data)
	}

	// 3. Initial load of agySess with before_seq=0&after_seq=0 triggers cold RPC with AccountSlot/Project/WorkDir and caches result.
	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions/"+agySess.ID+"/events", nil, nil)
	if resp.StatusCode != http.StatusOK || !strings.Contains(string(data), "native-cold-1") || !strings.Contains(string(data), `"cold_source":"node"`) {
		t.Fatalf("expected cold history load on initial empty cache, got %d %s", resp.StatusCode, data)
	}
	select {
	case hr := <-lastHistoryReq:
		if hr.NativeID != "agy-nat-cold" || hr.AccountSlot != 1 || hr.Project != "proj-cold" || hr.WorkDir != "/repo/cold" {
			t.Fatalf("unexpected ReadHistoryRequest fields: %+v", hr)
		}
	case <-time.After(2 * time.Second):
		t.Fatal("timed out waiting for ReadHistoryRequest")
	}

	// Second load hits cache (no additional RPC).
	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions/"+agySess.ID+"/events", nil, nil)
	if resp.StatusCode != http.StatusOK || !strings.Contains(string(data), "native-cold-1") || strings.Contains(string(data), `"cold_source"`) {
		t.Fatalf("expected second load from cache without cold_source, got %d %s", resp.StatusCode, data)
	}
	if rpcCalls.Load() != 1 {
		t.Fatalf("expected exactly 1 cold history RPC call, got %d", rpcCalls.Load())
	}

	// 4. Local session takeover: send message includes account_slot and work_dir in SessionSendArgs.
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/"+claudeSess.ID+"/messages", map[string]string{
		"text":         "take over session",
		"client_token": "tok-takeover-1",
	}, nil)
	if resp.StatusCode != http.StatusOK || !strings.Contains(string(data), `"dispatched"`) {
		t.Fatalf("takeover send failed: %d %s", resp.StatusCode, data)
	}
	select {
	case cmd := <-receivedCmds:
		var args protocol.SessionSendArgs
		if err := json.Unmarshal(cmd.Payload.Args, &args); err != nil {
			t.Fatalf("unmarshal SessionSendArgs: %v", err)
		}
		if args.NativeID != "claude-nat-1" || args.AccountSlot != 2 || args.WorkDir != "/repo/a" {
			t.Fatalf("unexpected SessionSendArgs on takeover: %+v", args)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("timed out waiting for takeover session.send")
	}

	// Wait for CommandResult output to update native_id and internal work_dir.
	waitForSSE(t, sseEvents, "session.updated", "nat-updated-1")
	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions/"+claudeSess.ID, nil, nil)
	if resp.StatusCode != http.StatusOK || !strings.Contains(string(data), `"nat-updated-1"`) || !strings.Contains(string(data), `"project":"fleet"`) || !strings.Contains(string(data), `"file_search_available":true`) || strings.Contains(string(data), `"work_dir"`) || strings.Contains(string(data), `"/repo/wt-1"`) {
		t.Fatalf("expected updated native_id with project & file_search_available and no work_dir, got %d %s", resp.StatusCode, data)
	}
	internalClaude, err = env.app.Store().GetSession(context.Background(), claudeSess.ID)
	if err != nil || internalClaude.WorkDir != "/repo/wt-1" {
		t.Fatalf("node-local work dir was not updated internally: session=%+v err=%v", internalClaude, err)
	}

	// 5. Create session with explicit account_slot persists and sends account_slot in session.start.
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions", map[string]any{
		"node_id":      nodeID,
		"engine":       "agy",
		"project":      "fleet",
		"account_slot": 3,
		"prompt":       "start in slot 3",
	}, nil)
	if resp.StatusCode != http.StatusOK || !strings.Contains(string(data), `"account_slot":3`) {
		t.Fatalf("create session with account_slot=3 failed: %d %s", resp.StatusCode, data)
	}
	select {
	case cmd := <-receivedCmds:
		var startArgs protocol.SessionStartArgs
		if err := json.Unmarshal(cmd.Payload.Args, &startArgs); err != nil {
			t.Fatalf("unmarshal SessionStartArgs: %v", err)
		}
		if startArgs.AccountSlot != 3 {
			t.Fatalf("expected SessionStartArgs.AccountSlot=3, got %+v", startArgs)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("timed out waiting for session.start with account_slot")
	}
}

func TestPhase1TurnResultReviewCommentsAndAutoDrain(t *testing.T) {
	env := newTestEnv(t)
	nodeID, wsConn, sendFrame, sseEvents := setupAdminAndNodeWS(t, env)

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
			if err != nil {
				continue
			}
			if frame.Type == protocol.FrameCommand {
				sc, err := protocol.DecodePayload[protocol.SignedCommand](frame)
				if err != nil {
					continue
				}
				if err := protocol.VerifyCommand(env.hubPubKey, sc, time.Now().UTC(), nodeNonceCache); err != nil {
					continue
				}
				receivedCmds <- sc
				ack, _ := protocol.NewFrame(protocol.FrameCommandAck, frame.ID, protocol.CommandAck{
					CommandID: sc.Payload.CommandID,
					Status:    "accepted",
					At:        time.Now().UTC(),
				})
				b, _ := protocol.EncodeFrame(ack)
				_ = wsConn.Write(ctx, websocket.MessageText, b)
			}
		}
	}()

	// Create running session.
	resp, data := doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions", map[string]any{
		"node_id": nodeID,
		"engine":  "codex",
		"project": "agent-fleet",
		"prompt":  "implement feature x",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("create session failed: %d %s", resp.StatusCode, data)
	}
	var createOut struct {
		Session   store.SessionRecord `json:"session"`
		CommandID string              `json:"command_id"`
	}
	_ = json.Unmarshal(data, &createOut)

	select {
	case cmd := <-receivedCmds:
		if cmd.Payload.Action != "session.start" {
			t.Fatalf("expected session.start, got %s", cmd.Payload.Action)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("timed out waiting for session.start")
	}

	// Node sends FrameTurnResult.
	sendFrame(protocol.FrameTurnResult, "turn-1", protocol.TurnDiffPayload{
		TurnID:    "turn-rec-1",
		SessionID: createOut.Session.ID,
		CommandID: createOut.CommandID,
		TurnIndex: 1,
		Status:    "completed",
		Summary:   "Added handler",
		Files: []protocol.DiffFileStat{
			{Path: "internal/hub/api/turn_handlers.go", Additions: 20, Deletions: 2, Status: "modified"},
		},
		DiffPatch: "--- a/turn_handlers.go\n+++ b/turn_handlers.go\n+ok\n",
		TokensIn:  500,
		TokensOut: 120,
		CostUSD:   0.01,
	})
	waitForSSE(t, sseEvents, "turn.completed", "turn-rec-1")

	// GET /turns returns the persisted turn.
	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions/"+createOut.Session.ID+"/turns", nil, nil)
	if resp.StatusCode != http.StatusOK || !strings.Contains(string(data), "turn-rec-1") || !strings.Contains(string(data), "Added handler") {
		t.Fatalf("GET /turns unexpected: %d %s", resp.StatusCode, data)
	}

	// Create two comments, resolve one.
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/"+createOut.Session.ID+"/comments", map[string]any{
		"turn_id":    "turn-rec-1",
		"file_path":  "internal/hub/api/turn_handlers.go",
		"line_start": 42,
		"line_end":   45,
		"body":       "Handle nil slice cleanly",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("create comment 1 failed: %d %s", resp.StatusCode, data)
	}
	var c1Out struct {
		Comment store.ReviewCommentRecord `json:"comment"`
	}
	_ = json.Unmarshal(data, &c1Out)

	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/"+createOut.Session.ID+"/comments", map[string]any{
		"turn_id":    "turn-rec-1",
		"file_path":  "internal/hub/api/turn_handlers.go",
		"line_start": 10,
		"body":       "Already fixed",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("create comment 2 failed: %d %s", resp.StatusCode, data)
	}
	var c2Out struct {
		Comment store.ReviewCommentRecord `json:"comment"`
	}
	_ = json.Unmarshal(data, &c2Out)

	resp, _ = doJSONReq(t, env.client, http.MethodPatch, env.srv.URL+"/api/v1/sessions/"+createOut.Session.ID+"/comments/"+c2Out.Comment.ID, map[string]string{
		"status": "resolved",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("resolve comment 2 failed: %d", resp.StatusCode)
	}

	// Send open comments to queue while session is running.
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/"+createOut.Session.ID+"/comments/send-to-queue", map[string]any{}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("send-to-queue failed: %d %s", resp.StatusCode, data)
	}
	var stqOut struct {
		Status string                `json:"status"`
		Item   store.PromptQueueItem `json:"item"`
		Prompt string                `json:"prompt"`
	}
	_ = json.Unmarshal(data, &stqOut)
	if stqOut.Status != "queued" || !strings.Contains(stqOut.Prompt, "Handle nil slice cleanly") || strings.Contains(stqOut.Prompt, "Already fixed") {
		t.Fatalf("unexpected send-to-queue output: %+v", stqOut)
	}
	waitForSSE(t, sseEvents, "queue.updated", stqOut.Item.ID)

	// Comment is marked sent with sent_queue_id.
	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions/"+createOut.Session.ID+"/comments?status=sent", nil, nil)
	if resp.StatusCode != http.StatusOK || !strings.Contains(string(data), stqOut.Item.ID) {
		t.Fatalf("expected sent comment linked to %s, got %d %s", stqOut.Item.ID, resp.StatusCode, data)
	}

	// Finish session.start command -> transitions session to idle -> auto-drains prompt_queue!
	sendFrame(protocol.FrameCommandResult, "res-start", protocol.CommandResult{
		CommandID:  createOut.CommandID,
		SessionID:  createOut.Session.ID,
		Status:     "succeeded",
		FinishedAt: time.Now().UTC(),
	})

	select {
	case cmd := <-receivedCmds:
		if cmd.Payload.Action != "session.send" {
			t.Fatalf("expected auto-drained session.send, got %s", cmd.Payload.Action)
		}
		var args protocol.SessionSendArgs
		_ = json.Unmarshal(cmd.Payload.Args, &args)
		if !strings.Contains(args.Text, "Handle nil slice cleanly") || !strings.Contains(args.Text, "42-45") {
			t.Fatalf("unexpected auto-drained prompt text: %+v", args)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("timed out waiting for auto-drained session.send command")
	}

	waitForSSE(t, sseEvents, "queue.updated", "dispatched")

	// Also verify FrameStreamEvent status=idle transitions running->idle and drains prompt_queue.
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/"+createOut.Session.ID+"/queue", map[string]any{
		"prompt": "queued after stream idle",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("enqueue second prompt failed: %d %s", resp.StatusCode, data)
	}
	sendFrame(protocol.FrameStreamEvent, "ev-status-idle", protocol.TranscriptEvent{
		EventID:   "ev-status-idle-1",
		SessionID: createOut.Session.ID,
		Seq:       10,
		Kind:      "status",
		Payload:   json.RawMessage(`{"status":"idle"}`),
		EmittedAt: time.Now().UTC(),
	})
	select {
	case cmd := <-receivedCmds:
		if cmd.Payload.Action != "session.send" {
			t.Fatalf("expected stream-idle drained session.send, got %s", cmd.Payload.Action)
		}
		var args protocol.SessionSendArgs
		_ = json.Unmarshal(cmd.Payload.Args, &args)
		if args.Text != "queued after stream idle" {
			t.Fatalf("unexpected stream-idle drained text: %+v", args)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("timed out waiting for stream-idle drained session.send command")
	}
}

func TestPhase1ApprovalProviderAccountsAndReleases(t *testing.T) {
	env := newTestEnv(t)
	nodeID, wsConn, sendFrame, sseEvents := setupAdminAndNodeWS(t, env)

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
			if err != nil {
				continue
			}
			if frame.Type == protocol.FrameCommand {
				sc, err := protocol.DecodePayload[protocol.SignedCommand](frame)
				if err != nil {
					continue
				}
				if err := protocol.VerifyCommand(env.hubPubKey, sc, time.Now().UTC(), nodeNonceCache); err != nil {
					continue
				}
				receivedCmds <- sc
			}
		}
	}()

	// Create session.
	resp, data := doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions", map[string]any{
		"node_id": nodeID,
		"engine":  "claude_code",
		"project": "agent-fleet",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("create session failed: %d %s", resp.StatusCode, data)
	}
	var createOut struct {
		Session store.SessionRecord `json:"session"`
	}
	_ = json.Unmarshal(data, &createOut)

	// 1. Approval request -> status waiting_approval + SSE -> POST /approve dispatches session.approve.
	sendFrame(protocol.FrameApprovalRequest, "appr-1", protocol.ApprovalRequestPayload{
		RequestID: "req-bash-1",
		SessionID: createOut.Session.ID,
		ToolName:  "bash",
		Summary:   "Run go test",
		CreatedAt: time.Now().UTC(),
	})
	waitForSSE(t, sseEvents, "session.updated", string(protocol.StatusWaitingApproval))
	waitForSSE(t, sseEvents, "approval.requested", "req-bash-1")

	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/"+createOut.Session.ID+"/approve", map[string]any{
		"request_id": "req-bash-1",
		"approved":   true,
		"reason":     "safe test command",
	}, nil)
	if resp.StatusCode != http.StatusOK || !strings.Contains(string(data), `"command_id"`) {
		t.Fatalf("POST /approve failed: %d %s", resp.StatusCode, data)
	}
	select {
	case cmd := <-receivedCmds:
		if cmd.Payload.Action != "session.approve" {
			t.Fatalf("expected session.approve, got %s", cmd.Payload.Action)
		}
		var dec protocol.ApprovalDecisionArgs
		_ = json.Unmarshal(cmd.Payload.Args, &dec)
		if dec.RequestID != "req-bash-1" || !dec.Approved || dec.Reason != "safe test command" {
			t.Fatalf("unexpected ApprovalDecisionArgs: %+v", dec)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("timed out waiting for session.approve")
	}

	// 2. Non-admin RBAC on provider-accounts and node upgrade.
	opHash, _ := auth.HashPassword("operator-pass")
	_, err := env.app.Store().CreateUser(context.Background(), store.User{
		Username:     "op-phase1",
		PasswordHash: opHash,
		Role:         "operator",
	})
	if err != nil {
		t.Fatalf("CreateUser: %v", err)
	}
	opJar, _ := cookiejar.New(nil)
	opClient := &http.Client{Jar: opJar, Timeout: 5 * time.Second}
	resp, _ = doJSONReq(t, opClient, http.MethodPost, env.srv.URL+"/api/v1/auth/login", map[string]string{
		"username": "op-phase1",
		"password": "operator-pass",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("operator login failed: %d", resp.StatusCode)
	}
	for _, tc := range []struct {
		method string
		path   string
		body   any
	}{
		{http.MethodGet, "/api/v1/provider-accounts", nil},
		{http.MethodPost, "/api/v1/provider-accounts", map[string]any{"provider": "anthropic", "slot": 0}},
		{http.MethodPost, "/api/v1/nodes/" + nodeID + "/upgrade", map[string]any{"target": "linux-amd64"}},
	} {
		r, _ := doJSONReq(t, opClient, tc.method, env.srv.URL+tc.path, tc.body, nil)
		if r.StatusCode != http.StatusForbidden {
			t.Fatalf("expected 403 for operator on %s %s, got %d", tc.method, tc.path, r.StatusCode)
		}
	}

	// Admin CRUD for provider-accounts (credentials encrypted and never echoed).
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/provider-accounts", map[string]any{
		"provider":    "anthropic",
		"label":       "Primary Anthropic",
		"slot":        1,
		"credentials": map[string]string{"api_key": "sk-ant-secret-123"},
		"metadata":    map[string]string{"tier": "max"},
	}, nil)
	if resp.StatusCode != http.StatusOK || strings.Contains(string(data), "sk-ant-secret-123") {
		t.Fatalf("upsert provider account failed or leaked secret: %d %s", resp.StatusCode, data)
	}
	var accOut struct {
		Account store.ProviderAccountRecord `json:"account"`
	}
	_ = json.Unmarshal(data, &accOut)
	storedAcc, err := env.app.Store().GetProviderAccount(context.Background(), accOut.Account.ID)
	if err != nil || len(storedAcc.CredentialsEnc) == 0 {
		t.Fatalf("expected encrypted credentials in store, got %+v err=%v", storedAcc, err)
	}

	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/provider-accounts?provider=anthropic", nil, nil)
	if resp.StatusCode != http.StatusOK || !strings.Contains(string(data), accOut.Account.ID) || strings.Contains(string(data), "sk-ant-secret-123") {
		t.Fatalf("list provider accounts unexpected: %d %s", resp.StatusCode, data)
	}

	resp, _ = doJSONReq(t, env.client, http.MethodDelete, env.srv.URL+"/api/v1/provider-accounts/"+accOut.Account.ID, nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("delete provider account failed: %d", resp.StatusCode)
	}

	// 3. Releases manifest signature verification + binary download + node upgrade dispatch.
	resp, _ = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/releases/agf/linux-amd64/manifest.json", nil, nil)
	if resp.StatusCode != http.StatusNotFound {
		t.Fatalf("expected 404 when binary not staged, got %d", resp.StatusCode)
	}
	resp, _ = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/releases/agf/solaris-sparc/manifest.json", nil, nil)
	if resp.StatusCode != http.StatusBadRequest {
		t.Fatalf("expected 400 for invalid target, got %d", resp.StatusCode)
	}

	releasesDir := filepath.Join(env.dataDir, "releases")
	if err := os.MkdirAll(releasesDir, 0o755); err != nil {
		t.Fatalf("mkdir releases: %v", err)
	}
	fakeBin := []byte("fake-agf-linux-amd64-binary-payload-v6")
	if err := os.WriteFile(filepath.Join(releasesDir, "agf-linux-amd64"), fakeBin, 0o755); err != nil {
		t.Fatalf("write fake release binary: %v", err)
	}

	rawClient := &http.Client{Timeout: 5 * time.Second}
	resp, data = doJSONReq(t, rawClient, http.MethodGet, env.srv.URL+"/api/v1/releases/agf/linux-amd64/manifest.json", nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("manifest status=%d body=%s", resp.StatusCode, data)
	}
	var manifest protocol.ReleaseManifest
	if err := json.Unmarshal(data, &manifest); err != nil {
		t.Fatalf("unmarshal manifest: %v", err)
	}
	sum := sha256.Sum256(fakeBin)
	expectedHex := hex.EncodeToString(sum[:])
	if manifest.SHA256 != expectedHex || manifest.SizeBytes != int64(len(fakeBin)) || manifest.Target != "linux-amd64" {
		t.Fatalf("unexpected manifest fields: %+v", manifest)
	}
	sigBytes, err := base64.StdEncoding.DecodeString(manifest.Signature)
	if err != nil {
		t.Fatalf("decode manifest signature: %v", err)
	}
	canonical := fmt.Sprintf("%s|%s|%s|%d", manifest.Version, manifest.Target, manifest.SHA256, manifest.SizeBytes)
	if !ed25519.Verify(env.hubPubKey, []byte(canonical), sigBytes) {
		t.Fatalf("manifest Ed25519 signature verification failed")
	}
	v2SigBytes, err := base64.StdEncoding.DecodeString(manifest.SignatureV2)
	if err != nil {
		t.Fatalf("decode manifest v2 signature: %v", err)
	}
	v2Canonical := canonical + "|" + manifest.DownloadURL
	if !ed25519.Verify(env.hubPubKey, []byte(v2Canonical), v2SigBytes) {
		t.Fatalf("manifest Ed25519 v2 signature verification failed")
	}

	baseURL, err := url.Parse(env.srv.URL)
	if err != nil {
		t.Fatalf("parse test server URL: %v", err)
	}
	downloadRef, err := url.Parse(manifest.DownloadURL)
	if err != nil {
		t.Fatalf("parse manifest download URL: %v", err)
	}
	downloadURL := baseURL.ResolveReference(downloadRef)
	resp, binData := doJSONReq(t, rawClient, http.MethodGet, downloadURL.String(), nil, nil)
	if resp.StatusCode != http.StatusOK || string(binData) != string(fakeBin) || resp.Header.Get("X-Checksum-SHA256") != expectedHex {
		t.Fatalf("binary download mismatch: status=%d checksum=%s len=%d", resp.StatusCode, resp.Header.Get("X-Checksum-SHA256"), len(binData))
	}

	// Admin triggers node upgrade.
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/nodes/"+nodeID+"/upgrade", map[string]string{
		"target": "linux-amd64",
	}, nil)
	if resp.StatusCode != http.StatusOK || !strings.Contains(string(data), `"dispatched":true`) {
		t.Fatalf("node upgrade failed: %d %s", resp.StatusCode, data)
	}
	select {
	case cmd := <-receivedCmds:
		if cmd.Payload.Action != "node.upgrade" {
			t.Fatalf("expected node.upgrade command, got %s", cmd.Payload.Action)
		}
		var upArgs struct {
			Target      string `json:"target"`
			ManifestURL string `json:"manifest_url"`
		}
		_ = json.Unmarshal(cmd.Payload.Args, &upArgs)
		if upArgs.Target != "linux-amd64" || !strings.HasSuffix(upArgs.ManifestURL, "/api/v1/releases/agf/linux-amd64/manifest.json") {
			t.Fatalf("unexpected node.upgrade args: %+v", upArgs)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("timed out waiting for node.upgrade command")
	}
}
