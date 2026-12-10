package api_test

import (
	"context"
	"encoding/json"
	"net/http"
	"strings"
	"testing"
	"time"

	"github.com/coder/websocket"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

func enrollAndDialSecondNode(t *testing.T, env *testEnv, name string) (nodeID string, wsConn *websocket.Conn, sendFrame func(protocol.FrameType, string, any)) {
	t.Helper()

	resp, data := doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/nodes/enroll-token", map[string]string{
		"label": name,
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("enroll-token for %s failed: %d %s", name, resp.StatusCode, data)
	}
	var tokenOut struct {
		Token string `json:"token"`
	}
	_ = json.Unmarshal(data, &tokenOut)

	pub, priv, err := protocol.GenerateKeyPair()
	if err != nil {
		t.Fatalf("GenerateKeyPair: %v", err)
	}
	nodeClient := &http.Client{Timeout: 5 * time.Second}
	resp, data = doJSONReq(t, nodeClient, http.MethodPost, env.srv.URL+"/api/v1/nodes/enroll", protocol.EnrollRequest{
		Token:     tokenOut.Token,
		NodeName:  name,
		PublicKey: protocol.EncodePublicKey(pub),
		OS:        "linux",
		Arch:      "amd64",
		Projects:  []string{"agent-fleet"},
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("enroll %s failed: %d %s", name, resp.StatusCode, data)
	}
	var enrollOut protocol.EnrollResponse
	_ = json.Unmarshal(data, &enrollOut)

	wsURL := "ws" + strings.TrimPrefix(env.srv.URL, "http") + "/api/v1/node/ws"
	wsCtx, cancelWS := context.WithCancel(context.Background())
	t.Cleanup(cancelWS)
	wsConn, _, err = websocket.Dial(wsCtx, wsURL, &websocket.DialOptions{
		HTTPHeader: nodeSignedHeaders(t, priv, enrollOut.NodeID),
	})
	if err != nil {
		t.Fatalf("websocket.Dial %s: %v", name, err)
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
			t.Fatalf("ws Write %s: %v", name, err)
		}
	}

	sendFrame(protocol.FrameHello, "hello-"+name, protocol.HelloPayload{
		NodeID:   enrollOut.NodeID,
		NodeName: enrollOut.NodeName,
		Telemetry: protocol.NodeTelemetry{
			OS:           "linux",
			Arch:         "amd64",
			Hostname:     name,
			CPUCores:     4,
			AgentVersion: "v6.5-test",
			Projects:     []string{"agent-fleet"},
		},
	})

	return enrollOut.NodeID, wsConn, sendFrame
}

func startCommandReader(t *testing.T, env *testEnv, wsConn *websocket.Conn) <-chan protocol.SignedCommand {
	t.Helper()
	ctx, cancel := context.WithCancel(context.Background())
	t.Cleanup(cancel)

	ch := make(chan protocol.SignedCommand, 32)
	nonces := protocol.NewNonceCache(protocol.DefaultNonceTTL, protocol.DefaultMaxNonces)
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
			if err := protocol.VerifyCommand(env.hubPubKey, sc, time.Now().UTC(), nonces); err != nil {
				continue
			}
			ch <- sc
		}
	}()
	return ch
}

func TestV65NodeOwnershipEnforcementAndLateAck(t *testing.T) {
	env := newTestEnv(t)
	nodeA, wsConnA, sendFrameA, sseEvents := setupAdminAndNodeWS(t, env)
	nodeB, wsConnB, sendFrameB := enrollAndDialSecondNode(t, env, "node-b-attacker")

	cmdsA := startCommandReader(t, env, wsConnA)
	_ = startCommandReader(t, env, wsConnB)

	// Create session A on node A (with initial prompt -> status=running, cmdA dispatched).
	resp, data := doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions", map[string]any{
		"node_id": nodeA,
		"engine":  "claude_code",
		"project": "agent-fleet",
		"prompt":  "run task on A",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("create sessA failed: %d %s", resp.StatusCode, data)
	}
	var createA struct {
		Session   store.SessionRecord `json:"session"`
		CommandID string              `json:"command_id"`
	}
	_ = json.Unmarshal(data, &createA)
	sessA := createA.Session
	cmdA := createA.CommandID

	// Create a second session on node A to test cross-session result spoofing.
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions", map[string]any{
		"node_id": nodeA,
		"engine":  "claude_code",
		"project": "agent-fleet",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("create otherSessA failed: %d %s", resp.StatusCode, data)
	}
	var createOther struct {
		Session store.SessionRecord `json:"session"`
	}
	_ = json.Unmarshal(data, &createOther)
	otherSessA := createOther.Session

	select {
	case sc := <-cmdsA:
		if sc.Payload.CommandID != cmdA {
			t.Fatalf("expected cmdA %s, got %s", cmdA, sc.Payload.CommandID)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("timed out waiting for cmdA on node A")
	}
	waitForSSE(t, sseEvents, "command.updated", `"dispatched"`)

	// Drain any pending SSE events so we can assert no spoofed events arrive.
	drainSSE := func() []string {
		var drained []string
		for {
			select {
			case ev := <-sseEvents:
				drained = append(drained, ev)
			default:
				return drained
			}
		}
	}
	_ = drainSSE()

	// 1. Node B sends FrameCommandAck for Node A's cmdA -> must be dropped.
	sendFrameB(protocol.FrameCommandAck, "spoof-ack", protocol.CommandAck{
		CommandID: cmdA,
		Status:    "accepted",
		At:        time.Now().UTC(),
	})

	// 2. Node B sends FrameCommandResult for Node A's cmdA -> must be dropped.
	sendFrameB(protocol.FrameCommandResult, "spoof-res", protocol.CommandResult{
		CommandID:  cmdA,
		SessionID:  sessA.ID,
		Status:     "failed",
		ErrorCode:  "spoofed",
		Message:    "from node B",
		FinishedAt: time.Now().UTC(),
	})

	// 3. Node A sends FrameCommandResult for cmdA claiming otherSessA.ID -> must be dropped (cross-session spoof).
	sendFrameA(protocol.FrameCommandResult, "spoof-cross-sess", protocol.CommandResult{
		CommandID:  cmdA,
		SessionID:  otherSessA.ID,
		Status:     "failed",
		ErrorCode:  "cross_session",
		FinishedAt: time.Now().UTC(),
	})

	// 4. Node B sends FrameTurnResult for sessA (and via cmdA) -> must be dropped.
	sendFrameB(protocol.FrameTurnResult, "spoof-turn-1", protocol.TurnDiffPayload{
		TurnID:    "spoof-turn-id-1",
		SessionID: sessA.ID,
		TurnIndex: 1,
		Status:    "completed",
		Summary:   "spoofed turn",
		CreatedAt: time.Now().UTC(),
	})
	sendFrameB(protocol.FrameTurnResult, "spoof-turn-2", protocol.TurnDiffPayload{
		TurnID:    "spoof-turn-id-2",
		CommandID: cmdA,
		TurnIndex: 2,
		Status:    "completed",
		Summary:   "spoofed turn via cmd",
		CreatedAt: time.Now().UTC(),
	})

	// 5. Node B sends FrameApprovalRequest for sessA -> must be dropped.
	sendFrameB(protocol.FrameApprovalRequest, "spoof-appr", protocol.ApprovalRequestPayload{
		RequestID: "spoof-appr-1",
		SessionID: sessA.ID,
		ToolName:  "bash",
		Command:   "rm -rf /",
		CreatedAt: time.Now().UTC(),
	})

	// 6. Node B sends FrameQuestionRequest for sessA -> must be dropped.
	sendFrameB(protocol.FrameQuestionRequest, "spoof-q", protocol.QuestionRequestPayload{
		RequestID: "spoof-q-1",
		SessionID: sessA.ID,
		Header:    "Spoofed",
		Prompt:    "Spoofed question?",
		CreatedAt: time.Now().UTC(),
	})

	// 7. Node B sends FrameStreamEvent targeting sessA -> must be filtered out completely.
	sendFrameB(protocol.FrameStreamEvent, "spoof-ev", protocol.TranscriptEvent{
		EventID:   "spoof-ev-1",
		SessionID: sessA.ID,
		Seq:       10,
		Kind:      "status",
		Payload:   json.RawMessage(`{"status":"error"}`),
		EmittedAt: time.Now().UTC(),
	})

	// Wait briefly to ensure Node B's frames were processed by the WS reader loop.
	// Send a legitimate heartbeat from Node B to act as a synchronization barrier!
	sendFrameB(protocol.FrameHeartbeat, "sync-b", map[string]any{
		"node_id": nodeB,
		"telemetry": protocol.NodeTelemetry{
			OS:           "linux",
			Arch:         "amd64",
			AgentVersion: "v6.5-test",
		},
	})
	waitForSSE(t, sseEvents, "node.updated", nodeB)

	// Assert NONE of the spoofed events leaked onto SSE.
	leaked := drainSSE()
	for _, ev := range leaked {
		if strings.Contains(ev, cmdA) || strings.Contains(ev, sessA.ID) || strings.Contains(ev, otherSessA.ID) ||
			strings.Contains(ev, "spoof") {
			t.Fatalf("spoofed SSE event leaked: %s", ev)
		}
	}

	// Assert DB state for cmdA, sessA, otherSessA, turns, approvals, questions, events is untouched.
	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/commands/"+cmdA, nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("GET command failed: %d %s", resp.StatusCode, data)
	}
	var cmdOut struct {
		Status string `json:"status"`
	}
	_ = json.Unmarshal(data, &cmdOut)
	if cmdOut.Status != "dispatched" {
		t.Fatalf("expected cmdA status to remain dispatched, got %q", cmdOut.Status)
	}

	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions/"+sessA.ID, nil, nil)
	var sessOut struct {
		Session store.SessionRecord `json:"session"`
	}
	_ = json.Unmarshal(data, &sessOut)
	if sessOut.Session.Status != protocol.StatusRunning || sessOut.Session.LastSeq != sessA.LastSeq {
		t.Fatalf("expected sessA unchanged (running, seq=%d), got status=%q seq=%d", sessA.LastSeq, sessOut.Session.Status, sessOut.Session.LastSeq)
	}

	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions/"+otherSessA.ID, nil, nil)
	_ = json.Unmarshal(data, &sessOut)
	if sessOut.Session.Status != protocol.StatusIdle {
		t.Fatalf("expected otherSessA to remain idle, got %q", sessOut.Session.Status)
	}

	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions/"+sessA.ID+"/turns", nil, nil)
	if !strings.Contains(string(data), `"turns":[]`) {
		t.Fatalf("expected no spoofed turns, got %s", data)
	}
	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions/"+sessA.ID+"/approvals", nil, nil)
	if !strings.Contains(string(data), `"approvals":[]`) {
		t.Fatalf("expected no spoofed approvals, got %s", data)
	}
	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions/"+sessA.ID+"/questions", nil, nil)
	if !strings.Contains(string(data), `"questions":[]`) {
		t.Fatalf("expected no spoofed questions, got %s", data)
	}
	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions/"+sessA.ID+"/events", nil, nil)
	if strings.Contains(string(data), "spoof-ev-1") {
		t.Fatalf("expected spoofed stream event filtered out, got %s", data)
	}

	// 8. Same-node late `accepted` ACK MUST NOT roll back a terminal command!
	sendFrameA(protocol.FrameCommandResult, "real-res-a", protocol.CommandResult{
		CommandID:  cmdA,
		SessionID:  sessA.ID,
		Status:     "succeeded",
		FinishedAt: time.Now().UTC(),
	})
	waitForSSE(t, sseEvents, "session.updated", `"idle"`)
	waitForSSE(t, sseEvents, "command.updated", `"succeeded"`)
	_ = drainSSE()

	sendFrameA(protocol.FrameCommandAck, "late-ack-a", protocol.CommandAck{
		CommandID: cmdA,
		Status:    "accepted",
		At:        time.Now().UTC(),
	})
	// Sync barrier on Node A.
	sendFrameA(protocol.FrameHeartbeat, "sync-a", map[string]any{
		"node_id": nodeA,
		"telemetry": protocol.NodeTelemetry{
			OS:           "linux",
			Arch:         "amd64",
			AgentVersion: "v6.5-test",
		},
	})
	waitForSSE(t, sseEvents, "node.updated", nodeA)

	for _, ev := range drainSSE() {
		if strings.HasPrefix(ev, "command.updated:") && strings.Contains(ev, cmdA) && strings.Contains(ev, `"running"`) {
			t.Fatalf("late accepted ACK emitted misleading running SSE: %s", ev)
		}
	}

	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/commands/"+cmdA, nil, nil)
	_ = json.Unmarshal(data, &cmdOut)
	if cmdOut.Status != "succeeded" {
		t.Fatalf("expected cmdA to remain succeeded after late ACK, got %q", cmdOut.Status)
	}
}

func TestV65NodeCapabilitiesAndSessionCapabilities(t *testing.T) {
	env := newTestEnv(t)
	nodeID, wsConn, sendFrame, sseEvents := setupAdminAndNodeWS(t, env)
	cmds := startCommandReader(t, env, wsConn)

	// 1. Unknown node -> 404.
	resp, _ := doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/nodes/no-such-node/capabilities", nil, nil)
	if resp.StatusCode != http.StatusNotFound {
		t.Fatalf("expected 404 for unknown node capabilities, got %d", resp.StatusCode)
	}

	// 2. Fallback when node has not reported engine_capabilities yet -> explicit "unknown" ledger.
	sendFrame(protocol.FrameHeartbeat, "hb-engines-only", map[string]any{
		"node_id": nodeID,
		"telemetry": protocol.NodeTelemetry{
			OS:           "linux",
			Arch:         "amd64",
			AgentVersion: "0.4.0",
			Engines: map[protocol.Engine]bool{
				protocol.EngineClaudeCode: true,
				protocol.EnginePi:         false,
			},
		},
	})
	waitForSSE(t, sseEvents, "node.updated", `"0.4.0"`)

	resp, data := doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/nodes/"+nodeID+"/capabilities", nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("GET capabilities failed: %d %s", resp.StatusCode, data)
	}
	var capOut struct {
		NodeID             string                                             `json:"node_id"`
		Status             string                                             `json:"status"`
		AgentVersion       string                                             `json:"agent_version"`
		Engines            map[protocol.Engine]bool                           `json:"engines"`
		EngineCapabilities map[protocol.Engine]protocol.EngineCapabilityEntry `json:"engine_capabilities"`
	}
	if err := json.Unmarshal(data, &capOut); err != nil {
		t.Fatalf("unmarshal capabilities: %v", err)
	}
	if capOut.NodeID != nodeID || capOut.Status != "online" || capOut.AgentVersion != "0.4.0" {
		t.Fatalf("unexpected capabilities metadata: %+v", capOut)
	}
	claudeFallback, ok := capOut.EngineCapabilities[protocol.EngineClaudeCode]
	if !ok || !claudeFallback.Installed {
		t.Fatalf("expected claude_code installed in fallback ledger, got %+v", claudeFallback)
	}
	qEv := claudeFallback.Capabilities["generic_question"]
	if qEv.Status != protocol.CapUnknown || qEv.Source != "hub_fallback" || qEv.Reason == "" {
		t.Fatalf("expected explicit unknown fallback evidence, got %+v", qEv)
	}

	// Creating session without engine_capabilities keeps backwards-compatible defaults.
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions", map[string]any{
		"node_id": nodeID,
		"engine":  "claude_code",
		"project": "agent-fleet",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("create fallback session failed: %d %s", resp.StatusCode, data)
	}
	var sessOut struct {
		Session store.SessionRecord `json:"session"`
	}
	_ = json.Unmarshal(data, &sessOut)
	if !sessOut.Session.Capabilities.Send || !sessOut.Session.Capabilities.Queue ||
		!sessOut.Session.Capabilities.Stop || !sessOut.Session.Capabilities.Approve ||
		!sessOut.Session.Capabilities.DiffReview || sessOut.Session.Capabilities.Question {
		t.Fatalf("unexpected fallback session capabilities: %+v", sessOut.Session.Capabilities)
	}

	// 3. Populated telemetry EngineCapabilities -> returned directly and derived onto new sessions.
	sendFrame(protocol.FrameHeartbeat, "hb-full-caps", map[string]any{
		"node_id": nodeID,
		"telemetry": protocol.NodeTelemetry{
			OS:           "linux",
			Arch:         "amd64",
			AgentVersion: "0.5.0",
			Engines: map[protocol.Engine]bool{
				protocol.EngineClaudeCode: true,
				protocol.EnginePi:         true,
			},
			EngineCapabilities: map[protocol.Engine]protocol.EngineCapabilityEntry{
				protocol.EngineClaudeCode: {
					Engine:    protocol.EngineClaudeCode,
					Installed: true,
					Version:   "2.1.42",
					Protocol:  "stream_json",
					Capabilities: map[string]protocol.CapabilityEvidence{
						"generic_question":    {Status: protocol.CapSupported, Source: "adapter_contract"},
						"plan_checkpoint":     {Status: protocol.CapSupported, Source: "adapter_contract"},
						"subagent_background": {Status: protocol.CapSupported, Source: "adapter_contract"},
						"active_steer":        {Status: protocol.CapPartial, Source: "adapter_contract"},
						"permission_approval": {Status: protocol.CapSupported, Source: "adapter_contract"},
						"per_turn_diff":       {Status: protocol.CapSupported, Source: "adapter_contract"},
						"cancel_interrupt":    {Status: protocol.CapSupported, Source: "adapter_contract"},
						"file_broker":         {Status: protocol.CapUnsupported, Source: "adapter_contract"},
					},
				},
				protocol.EnginePi: {
					Engine:    protocol.EnginePi,
					Installed: true,
					Protocol:  "cli",
					Capabilities: map[string]protocol.CapabilityEvidence{
						"generic_question":    {Status: protocol.CapUnsupported, Source: "adapter_contract"},
						"plan_checkpoint":     {Status: protocol.CapUnsupported, Source: "adapter_contract"},
						"subagent_background": {Status: protocol.CapUnsupported, Source: "adapter_contract"},
						"active_steer":        {Status: protocol.CapUnsupported, Source: "adapter_contract"},
						"permission_approval": {Status: protocol.CapUnsupported, Source: "adapter_contract"},
						"per_turn_diff":       {Status: protocol.CapUnsupported, Source: "adapter_contract"},
						"cancel_interrupt":    {Status: protocol.CapUnsupported, Source: "adapter_contract"},
					},
				},
			},
		},
	})
	waitForSSE(t, sseEvents, "node.updated", `"0.5.0"`)

	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/nodes/"+nodeID+"/capabilities", nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("GET populated capabilities failed: %d %s", resp.StatusCode, data)
	}
	_ = json.Unmarshal(data, &capOut)
	if capOut.EngineCapabilities[protocol.EngineClaudeCode].Capabilities["generic_question"].Status != protocol.CapSupported ||
		capOut.EngineCapabilities[protocol.EngineClaudeCode].Capabilities["file_broker"].Status != protocol.CapUnsupported {
		t.Fatalf("expected populated claude_code capabilities, got %+v", capOut.EngineCapabilities[protocol.EngineClaudeCode])
	}

	// Creating claude_code session with prompt derives capabilities AND sends enable_bidirectional_control=true.
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions", map[string]any{
		"node_id": nodeID,
		"engine":  "claude_code",
		"project": "agent-fleet",
		"prompt":  "hello bidirectional",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("create claude session failed: %d %s", resp.StatusCode, data)
	}
	_ = json.Unmarshal(data, &sessOut)
	c := sessOut.Session.Capabilities
	if !c.Question || !c.Plan || !c.BackgroundTasks || !c.Steer || !c.Approve || !c.DiffReview || !c.Stop || !c.Send || !c.Queue {
		t.Fatalf("expected derived capabilities enabled for claude_code, got %+v", c)
	}

	select {
	case sc := <-cmds:
		var rawArgs map[string]any
		_ = json.Unmarshal(sc.Payload.Args, &rawArgs)
		if rawArgs["enable_bidirectional_control"] != true {
			t.Fatalf("expected enable_bidirectional_control=true in session.start args, got %s", string(sc.Payload.Args))
		}
	case <-time.After(3 * time.Second):
		t.Fatal("timed out waiting for session.start command")
	}

	// Creating pi session derives unsupported flags truthfully as false.
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions", map[string]any{
		"node_id": nodeID,
		"engine":  "pi",
		"project": "agent-fleet",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("create pi session failed: %d %s", resp.StatusCode, data)
	}
	var piSessOut struct {
		Session store.SessionRecord `json:"session"`
	}
	_ = json.Unmarshal(data, &piSessOut)
	piCaps := piSessOut.Session.Capabilities
	if piCaps.Question || piCaps.Plan || piCaps.BackgroundTasks || piCaps.Steer || piCaps.Approve || piCaps.DiffReview || piCaps.Stop {
		t.Fatalf("expected unsupported capabilities false for pi, got %+v", piCaps)
	}
}

func TestV65QuestionRequestListAnswerAndIdempotency(t *testing.T) {
	env := newTestEnv(t)
	nodeID, wsConn, sendFrame, sseEvents := setupAdminAndNodeWS(t, env)
	cmds := startCommandReader(t, env, wsConn)

	// 404 for unknown session questions.
	resp, _ := doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions/no-such-session/questions", nil, nil)
	if resp.StatusCode != http.StatusNotFound {
		t.Fatalf("expected 404 for missing session questions, got %d", resp.StatusCode)
	}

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
	sessID := createOut.Session.ID

	// Node sends FrameQuestionRequest with secrets in header, prompt, and option labels/descriptions.
	sendFrame(protocol.FrameQuestionRequest, "q-1", protocol.QuestionRequestPayload{
		RequestID:     "q-req-1",
		SessionID:     sessID,
		Header:        "Deploy token sk-proj-secret1234567890abcd",
		Prompt:        "Confirm target with API_KEY=verysecret999?",
		AllowFreeform: true,
		Options: []protocol.QuestionOption{
			{
				ID:          "staging",
				Label:       "Staging Bearer topsecret_bearer_token_12345",
				Description: "Uses ghp_abcdefghijklmnopqrstuvwxyz123456",
			},
		},
	})
	waitForSSE(t, sseEvents, "session.updated", `"waiting_input"`)
	waitForSSE(t, sseEvents, "question.requested", "q-req-1")

	// GET /questions returns redacted question.
	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions/"+sessID+"/questions", nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("GET questions failed: %d %s", resp.StatusCode, data)
	}
	if strings.Contains(string(data), "secret1234567890abcd") ||
		strings.Contains(string(data), "verysecret999") ||
		strings.Contains(string(data), "topsecret_bearer_token_12345") ||
		strings.Contains(string(data), "ghp_abcdefghijklmnopqrstuvwxyz123456") {
		t.Fatalf("expected secrets redacted in GET /questions, got %s", data)
	}
	var qList struct {
		Questions []protocol.QuestionRequestPayload `json:"questions"`
	}
	_ = json.Unmarshal(data, &qList)
	if len(qList.Questions) != 1 || qList.Questions[0].RequestID != "q-req-1" || qList.Questions[0].NodeID != nodeID {
		t.Fatalf("unexpected questions list: %+v", qList.Questions)
	}

	// Validation: missing request_id or empty answer -> 400.
	resp, _ = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/"+sessID+"/answer", map[string]any{
		"answer": "staging",
	}, nil)
	if resp.StatusCode != http.StatusBadRequest {
		t.Fatalf("expected 400 for missing request_id, got %d", resp.StatusCode)
	}
	resp, _ = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/"+sessID+"/answer", map[string]any{
		"request_id": "q-req-1",
	}, nil)
	if resp.StatusCode != http.StatusBadRequest {
		t.Fatalf("expected 400 for empty answer/options/dismissed, got %d", resp.StatusCode)
	}

	// POST /answer with client_token -> dispatches session.answer, emits question.answered, restores running.
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/"+sessID+"/answer", map[string]any{
		"request_id":          "q-req-1",
		"client_token":        "ans-tok-1",
		"answer":              "Staging",
		"selected_option_ids": []string{"staging"},
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("POST /answer failed: %d %s", resp.StatusCode, data)
	}
	var ansOut struct {
		OK        bool   `json:"ok"`
		CommandID string `json:"command_id"`
	}
	_ = json.Unmarshal(data, &ansOut)
	if !ansOut.OK || ansOut.CommandID == "" {
		t.Fatalf("unexpected POST /answer output: %s", data)
	}
	waitForSSE(t, sseEvents, "question.answered", "q-req-1")
	waitForSSE(t, sseEvents, "session.updated", `"running"`)

	select {
	case sc := <-cmds:
		if sc.Payload.Action != "session.answer" || sc.Payload.CommandID != ansOut.CommandID {
			t.Fatalf("expected session.answer command %s, got %+v", ansOut.CommandID, sc.Payload)
		}
		var qa protocol.QuestionAnswerArgs
		_ = json.Unmarshal(sc.Payload.Args, &qa)
		if qa.RequestID != "q-req-1" || qa.Answer != "Staging" || len(qa.SelectedOptionIDs) != 1 || qa.SelectedOptionIDs[0] != "staging" {
			t.Fatalf("unexpected QuestionAnswerArgs: %+v", qa)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("timed out waiting for session.answer command")
	}

	// Replay with same client_token -> idempotent, no second command dispatched.
	resp, data2 := doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/"+sessID+"/answer", map[string]any{
		"request_id":          "q-req-1",
		"client_token":        "ans-tok-1",
		"answer":              "Staging",
		"selected_option_ids": []string{"staging"},
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("idempotent POST /answer failed: %d %s", resp.StatusCode, data2)
	}
	var ansOut2 struct {
		CommandID string `json:"command_id"`
	}
	_ = json.Unmarshal(data2, &ansOut2)
	if ansOut2.CommandID != ansOut.CommandID {
		t.Fatalf("expected same command_id on replay, got %s vs %s", ansOut2.CommandID, ansOut.CommandID)
	}
	select {
	case extra := <-cmds:
		t.Fatalf("did not expect duplicate session.answer command on replay, got %+v", extra.Payload)
	case <-time.After(100 * time.Millisecond):
	}

	// Questions list is now empty.
	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions/"+sessID+"/questions", nil, nil)
	if !strings.Contains(string(data), `"questions":[]`) {
		t.Fatalf("expected empty questions after answer, got %s", data)
	}

	// If both an approval and a question are pending, answering the question must NOT flip status to running.
	sendFrame(protocol.FrameApprovalRequest, "ap-hold", protocol.ApprovalRequestPayload{
		RequestID: "appr-hold-1",
		SessionID: sessID,
		ToolName:  "bash",
	})
	waitForSSE(t, sseEvents, "approval.requested", "appr-hold-1")
	sendFrame(protocol.FrameQuestionRequest, "q-hold", protocol.QuestionRequestPayload{
		RequestID: "q-hold-1",
		SessionID: sessID,
		Prompt:    "Pick one",
	})
	waitForSSE(t, sseEvents, "question.requested", "q-hold-1")

	resp, _ = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/"+sessID+"/answer", map[string]any{
		"request_id": "q-hold-1",
		"dismissed":  true,
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("dismiss q-hold-1 failed: %d", resp.StatusCode)
	}
	waitForSSE(t, sseEvents, "question.answered", "q-hold-1")
	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions/"+sessID, nil, nil)
	var sessCheck struct {
		Session store.SessionRecord `json:"session"`
	}
	_ = json.Unmarshal(data, &sessCheck)
	if sessCheck.Session.Status != protocol.StatusWaitingInput {
		t.Fatalf("expected session to stay waiting_input while approval remains pending, got %q", sessCheck.Session.Status)
	}
}

func TestV65SteerSessionAndFallback(t *testing.T) {
	env := newTestEnv(t)
	nodeID, wsConn, _, sseEvents := setupAdminAndNodeWS(t, env)
	cmds := startCommandReader(t, env, wsConn)

	// Create idle session.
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
	sessID := createOut.Session.ID

	// 1. Idle session -> 409 session_not_running.
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/"+sessID+"/steer", map[string]any{
		"text": "steer while idle",
	}, nil)
	if resp.StatusCode != http.StatusConflict || !strings.Contains(string(data), "session_not_running") {
		t.Fatalf("expected 409 session_not_running for idle session, got %d %s", resp.StatusCode, data)
	}

	// Transition session to running via POST /messages (also verifies enable_bidirectional_control in session.send).
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/"+sessID+"/messages", map[string]any{
		"text": "start long turn", "client_token": "v65-long-turn",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("POST /messages failed: %d %s", resp.StatusCode, data)
	}
	select {
	case sc := <-cmds:
		var rawArgs map[string]any
		_ = json.Unmarshal(sc.Payload.Args, &rawArgs)
		if sc.Payload.Action != "session.send" || rawArgs["enable_bidirectional_control"] != true {
			t.Fatalf("expected session.send with enable_bidirectional_control=true, got %s %s", sc.Payload.Action, string(sc.Payload.Args))
		}
	case <-time.After(3 * time.Second):
		t.Fatal("timed out waiting for session.send")
	}

	// 2. Running + online -> dispatches signed session.steer, idempotent on client_token.
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/"+sessID+"/steer", map[string]any{
		"text":         "Focus on unit tests",
		"client_token": "steer-tok-1",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("POST /steer failed: %d %s", resp.StatusCode, data)
	}
	var steerOut struct {
		Status     string                 `json:"status"`
		CommandID  string                 `json:"command_id"`
		QueuedItem *store.PromptQueueItem `json:"queued_item"`
	}
	_ = json.Unmarshal(data, &steerOut)
	if steerOut.Status != "dispatched" || steerOut.CommandID == "" {
		t.Fatalf("expected dispatched steer response, got %s", data)
	}
	select {
	case sc := <-cmds:
		if sc.Payload.Action != "session.steer" || sc.Payload.CommandID != steerOut.CommandID {
			t.Fatalf("expected session.steer %s, got %+v", steerOut.CommandID, sc.Payload)
		}
		var args protocol.SessionSteerArgs
		_ = json.Unmarshal(sc.Payload.Args, &args)
		if args.Text != "Focus on unit tests" || args.Mode != "auto" || args.CommandID != steerOut.CommandID {
			t.Fatalf("unexpected SessionSteerArgs: %+v", args)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("timed out waiting for session.steer command")
	}

	// Idempotent replay does not dispatch duplicate command.
	resp, data2 := doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/"+sessID+"/steer", map[string]any{
		"text":         "Focus on unit tests",
		"client_token": "steer-tok-1",
	}, nil)
	if resp.StatusCode != http.StatusOK || string(data2) != string(data) {
		t.Fatalf("expected idempotent steer response, got %d %s vs %s", resp.StatusCode, data2, data)
	}
	select {
	case extra := <-cmds:
		t.Fatalf("did not expect duplicate steer command on replay, got %+v", extra.Payload)
	case <-time.After(100 * time.Millisecond):
	}

	// 3. Explicit mode=queue_fallback -> queued_priority at position 1 + queue.updated SSE + idempotent replay.
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/"+sessID+"/steer", map[string]any{
		"text":         "Run lint next",
		"mode":         "queue_fallback",
		"client_token": "steer-fb-1",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("POST /steer queue_fallback failed: %d %s", resp.StatusCode, data)
	}
	_ = json.Unmarshal(data, &steerOut)
	if steerOut.Status != "queued_priority" || steerOut.QueuedItem == nil || steerOut.QueuedItem.Position != 1 {
		t.Fatalf("expected queued_priority at position 1, got %+v (%s)", steerOut, data)
	}
	waitForSSE(t, sseEvents, "queue.updated", steerOut.QueuedItem.ID)

	resp, data2 = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/"+sessID+"/steer", map[string]any{
		"text":         "Run lint next",
		"mode":         "queue_fallback",
		"client_token": "steer-fb-1",
	}, nil)
	if resp.StatusCode != http.StatusOK || string(data2) != string(data) {
		t.Fatalf("expected idempotent queued_priority response, got %d %s", resp.StatusCode, data2)
	}

	// 4. Offline node fallback -> queued_priority.
	_ = wsConn.Close(websocket.StatusNormalClosure, "offline")
	waitForSSE(t, sseEvents, "node.updated", `"offline"`)

	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/"+sessID+"/steer", map[string]any{
		"text": "Offline priority steer",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("offline steer failed: %d %s", resp.StatusCode, data)
	}
	_ = json.Unmarshal(data, &steerOut)
	if steerOut.Status != "queued_priority" || steerOut.QueuedItem == nil || steerOut.QueuedItem.Position != 1 {
		t.Fatalf("expected offline queued_priority, got %+v (%s)", steerOut, data)
	}
}

func TestV65UpdateSessionRuntime(t *testing.T) {
	env := newTestEnv(t)
	nodeID, _, _, sseEvents := setupAdminAndNodeWS(t, env)

	// 404 for unknown session.
	resp, _ := doJSONReq(t, env.client, http.MethodPatch, env.srv.URL+"/api/v1/sessions/no-such-sess/runtime", map[string]any{
		"model": "claude-sonnet-4-6",
	}, nil)
	if resp.StatusCode != http.StatusNotFound {
		t.Fatalf("expected 404 for unknown session runtime update, got %d", resp.StatusCode)
	}

	sess, err := env.app.Store().UpsertSession(context.Background(), store.SessionRecord{
		ID:            "sess-runtime-1",
		NodeID:        nodeID,
		Source:        protocol.SourceNativeAgent,
		Engine:        protocol.EngineAGY,
		NativeID:      "nat-runtime-1",
		AccountSlot:   3,
		RotationGroup: "team-alpha",
		WorkDir:       "/srv/app",
		Title:         "Runtime Session",
		Status:        protocol.StatusIdle,
	})
	if err != nil {
		t.Fatalf("UpsertSession: %v", err)
	}

	// Validation checks.
	resp, _ = doJSONReq(t, env.client, http.MethodPatch, env.srv.URL+"/api/v1/sessions/"+sess.ID+"/runtime", map[string]any{}, nil)
	if resp.StatusCode != http.StatusBadRequest {
		t.Fatalf("expected 400 when all runtime fields empty, got %d", resp.StatusCode)
	}
	resp, _ = doJSONReq(t, env.client, http.MethodPatch, env.srv.URL+"/api/v1/sessions/"+sess.ID+"/runtime", map[string]any{
		"account_slot": -1,
	}, nil)
	if resp.StatusCode != http.StatusBadRequest {
		t.Fatalf("expected 400 for negative account_slot, got %d", resp.StatusCode)
	}
	resp, _ = doJSONReq(t, env.client, http.MethodPatch, env.srv.URL+"/api/v1/sessions/"+sess.ID+"/runtime", map[string]any{
		"rotation_group": strings.Repeat("x", 25),
	}, nil)
	if resp.StatusCode != http.StatusBadRequest {
		t.Fatalf("expected 400 for rotation_group > 24 runes, got %d", resp.StatusCode)
	}

	// Model/mode updates preserve the already pinned native account and native ID.
	resp, data := doJSONReq(t, env.client, http.MethodPatch, env.srv.URL+"/api/v1/sessions/"+sess.ID+"/runtime", map[string]any{
		"account_slot":   3,
		"rotation_group": " team-alpha ",
		"model":          " gemini-2.5-pro ",
		"effort":         " high ",
		"mode":           " confirm ",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("PATCH /runtime failed: %d %s", resp.StatusCode, data)
	}
	var rtOut struct {
		Session store.SessionRecord `json:"session"`
	}
	_ = json.Unmarshal(data, &rtOut)
	if rtOut.Session.AccountSlot != 3 ||
		rtOut.Session.RotationGroup != "team-alpha" ||
		rtOut.Session.Model != "gemini-2.5-pro" ||
		rtOut.Session.Effort != "high" ||
		rtOut.Session.Mode != "confirm" ||
		rtOut.Session.WorkDir != "app" ||
		rtOut.Session.NativeID != "nat-runtime-1" {
		t.Fatalf("unexpected updated runtime session: %+v", rtOut.Session)
	}
	waitForSSE(t, sseEvents, "session.updated", `"team-alpha"`)
}

func TestV65TurnResultFieldsImmutabilityAndSync(t *testing.T) {
	env := newTestEnv(t)
	nodeID, _, sendFrame, sseEvents := setupAdminAndNodeWS(t, env)

	// FrameSessionSync passes Model and Mode into DiscoveredSessionInput.
	sendFrame(protocol.FrameSessionSync, "sync-v65", protocol.SessionSyncPayload{
		NodeID: nodeID,
		Sessions: []protocol.SessionSyncEntry{
			{
				NativeID:  "codex-nat-v65",
				Engine:    protocol.EngineCodex,
				Project:   "agent-fleet",
				Title:     "Codex Synced",
				Status:    protocol.StatusIdle,
				Model:     "gpt-5.3-codex",
				Mode:      "auto",
				WorkDir:   "/srv/codex",
				UpdatedAt: time.Now().UTC(),
			},
		},
	})
	waitForSSE(t, sseEvents, "session.updated", "codex-nat-v65")

	resp, data := doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions", nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("GET /sessions failed: %d %s", resp.StatusCode, data)
	}
	var sessList struct {
		Sessions []store.SessionRecord `json:"sessions"`
	}
	_ = json.Unmarshal(data, &sessList)
	if len(sessList.Sessions) != 1 {
		t.Fatalf("expected 1 synced session, got %d", len(sessList.Sessions))
	}
	synced := sessList.Sessions[0]
	if synced.Model != "gpt-5.3-codex" || synced.Mode != "auto" {
		t.Fatalf("expected synced Model=gpt-5.3-codex and Mode=auto, got model=%q mode=%q", synced.Model, synced.Mode)
	}

	// Create a real command row so command_id foreign key is satisfied.
	cmdRec, _, err := env.app.Store().CreateOrGetCommand(context.Background(), store.CommandRecord{
		ID:          "cmd-immutable-1",
		ClientToken: "tok-immutable-1",
		NodeID:      nodeID,
		SessionID:   synced.ID,
		Action:      "session.send",
		Status:      "running",
	})
	if err != nil {
		t.Fatalf("CreateOrGetCommand: %v", err)
	}

	// Send FrameTurnResult with all v6.5 immutable timeline fields.
	now := time.Now().UTC()
	sendFrame(protocol.FrameTurnResult, "turn-v65-1", protocol.TurnDiffPayload{
		TurnID:       "turn-uuid-1",
		NativeTurnID: "native-turn-99",
		SessionID:    synced.ID,
		CommandID:    cmdRec.ID,
		TurnIndex:    1,
		Status:       "completed",
		CaptureState: "complete",
		Summary:      "Implemented Wave 3",
		Model:        "gpt-5.3-codex",
		AccountSlot:  2,
		Plan: []protocol.TurnPlanItem{
			{ID: "p1", Label: "Edit hub handlers", Status: "completed"},
		},
		TestSummary: &protocol.TurnTestSummary{
			Command: "go test ./...",
			Passed:  12,
			Failed:  0,
			Skipped: 1,
			Status:  "passed",
		},
		Subagents: []protocol.TurnSubagentItem{
			{ID: "sub-1", Name: "reviewer", Role: "security", Status: "completed", Summary: "Verified"},
		},
		CreatedAt: now,
	})
	waitForSSE(t, sseEvents, "turn.completed", "turn-uuid-1")

	// Send duplicate FrameTurnResult with same (SessionID, CommandID) and modified fields -> must stay immutable.
	sendFrame(protocol.FrameTurnResult, "turn-v65-dup", protocol.TurnDiffPayload{
		TurnID:       "turn-uuid-2-dup",
		NativeTurnID: "native-turn-tampered",
		SessionID:    synced.ID,
		CommandID:    "cmd-immutable-1",
		TurnIndex:    99,
		Status:       "failed",
		CaptureState: "unavailable",
		Summary:      "Tampered summary",
		CreatedAt:    now.Add(time.Minute),
	})
	waitForSSE(t, sseEvents, "turn.completed", "turn-uuid-1")

	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions/"+synced.ID+"/turns", nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("GET /turns failed: %d %s", resp.StatusCode, data)
	}
	var turnsOut struct {
		Turns []store.TurnResultRecord `json:"turns"`
	}
	if err := json.Unmarshal(data, &turnsOut); err != nil {
		t.Fatalf("unmarshal turns: %v", err)
	}
	if len(turnsOut.Turns) != 1 {
		t.Fatalf("expected 1 immutable turn record, got %d (%s)", len(turnsOut.Turns), data)
	}
	tr := turnsOut.Turns[0]
	if tr.ID != "turn-uuid-1" ||
		tr.NativeTurnID != "native-turn-99" ||
		tr.Model != "gpt-5.3-codex" ||
		tr.AccountSlot != 2 ||
		tr.CaptureState != "complete" ||
		!strings.Contains(string(tr.PlanJSON), "Edit hub handlers") ||
		!strings.Contains(string(tr.TestSummaryJSON), `"passed":12`) ||
		!strings.Contains(string(tr.SubagentsJSON), "reviewer") {
		t.Fatalf("unexpected persisted v6.5 turn fields: %+v", tr)
	}
}
