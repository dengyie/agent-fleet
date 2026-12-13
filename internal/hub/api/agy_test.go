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
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestCreateSessionForwardsRotationGroupInSignedStartCommand(t *testing.T) {
	env := newTestEnv(t)
	nodeID, wsConn, _, _ := setupAdminAndNodeWS(t, env)

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	receivedCmds := make(chan protocol.SignedCommand, 4)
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
			receivedCmds <- sc
		}
	}()

	// Reject rotation_group > 24 runes (using multi-byte runes to verify rune count).
	tooLongGroup := strings.Repeat("组", 25)
	resp, data := doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions", map[string]any{
		"node_id":        nodeID,
		"engine":         "agy",
		"project":        "agent-fleet",
		"prompt":         "hello",
		"rotation_group": tooLongGroup,
	}, nil)
	if resp.StatusCode != http.StatusBadRequest {
		t.Fatalf("expected 400 for >24 rune rotation_group, got %d: %s", resp.StatusCode, data)
	}

	// Accept valid rotation_group (24 runes max, trimmed) and forward in signed session.start args.
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions", map[string]any{
		"node_id":        nodeID,
		"engine":         "agy",
		"project":        "agent-fleet",
		"prompt":         "start with group",
		"account_slot":   2,
		"rotation_group": "  team-alpha  ",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("create session failed: %d %s", resp.StatusCode, data)
	}
	var createOut struct {
		Session   store.SessionRecord `json:"session"`
		CommandID string              `json:"command_id"`
	}
	if err := json.Unmarshal(data, &createOut); err != nil {
		t.Fatalf("decode create session response: %v", err)
	}
	if createOut.CommandID == "" {
		t.Fatalf("expected command_id in create session response: %s", data)
	}

	select {
	case sc := <-receivedCmds:
		if sc.Payload.CommandID != createOut.CommandID {
			t.Fatalf("unexpected command_id %q != %q", sc.Payload.CommandID, createOut.CommandID)
		}
		if sc.Payload.Action != "session.start" {
			t.Fatalf("expected action session.start, got %q", sc.Payload.Action)
		}
		var args protocol.SessionStartArgs
		if err := json.Unmarshal(sc.Payload.Args, &args); err != nil {
			t.Fatalf("unmarshal SessionStartArgs: %v", err)
		}
		if args.RotationGroup != "team-alpha" {
			t.Fatalf("expected rotation_group %q, got %q", "team-alpha", args.RotationGroup)
		}
		if args.AccountSlot != 2 {
			t.Fatalf("expected account_slot 2, got %d", args.AccountSlot)
		}
	case <-time.After(4 * time.Second):
		t.Fatal("timed out waiting for signed session.start command")
	}
}

func TestSessionAccountSlotPresenceSurvivesHubCommands(t *testing.T) {
	env := newTestEnv(t)
	nodeID, wsConn, sendFrame, events := setupAdminAndNodeWSWithCapabilities(t, env, map[string]protocol.CapabilityEvidence{
		protocol.CapabilitySessionAccountSlotPresence: {Status: protocol.CapSupported, Source: "protocol_contract"},
	})
	waitForSSE(t, events, "node.updated", "v6-test")

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	commands := make(chan protocol.SignedCommand, 4)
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
			if err != nil || protocol.VerifyCommand(env.hubPubKey, sc, time.Now().UTC(), nonceCache) != nil {
				continue
			}
			commands <- sc
		}
	}()

	// Explicit slot zero is the shared/default AGY profile and must remain
	// present on the wire even though zero is the Go value's zero value.
	resp, data := doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions", map[string]any{
		"node_id": nodeID, "engine": "agy", "project": "fleet", "account_slot": 0, "prompt": "explicit default",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("create explicit slot zero failed: %d %s", resp.StatusCode, data)
	}
	var created struct {
		Session store.SessionRecord `json:"session"`
	}
	if err := json.Unmarshal(data, &created); err != nil {
		t.Fatal(err)
	}
	select {
	case sc := <-commands:
		var args protocol.SessionStartArgs
		if err := json.Unmarshal(sc.Payload.Args, &args); err != nil {
			t.Fatal(err)
		}
		if args.AccountSlot != 0 || !args.AccountSlotExplicit {
			t.Fatalf("explicit slot zero was not preserved: %+v", args)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("timed out waiting for explicit slot-zero session.start")
	}

	// An omitted slot remains the legacy default and must not acquire the
	// explicit marker.
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions", map[string]any{
		"node_id": nodeID, "engine": "agy", "project": "fleet", "prompt": "implicit default",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("create implicit slot failed: %d %s", resp.StatusCode, data)
	}
	select {
	case sc := <-commands:
		var args protocol.SessionStartArgs
		if err := json.Unmarshal(sc.Payload.Args, &args); err != nil {
			t.Fatal(err)
		}
		if args.AccountSlotExplicit {
			t.Fatalf("omitted slot unexpectedly marked explicit: %+v", args)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("timed out waiting for implicit session.start")
	}

	// Create an idle explicit-slot session so a direct message exercises the
	// command acceptance path rather than the running-session queue path.
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions", map[string]any{
		"node_id": nodeID, "engine": "agy", "project": "fleet", "account_slot": 0,
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("create idle explicit slot zero failed: %d %s", resp.StatusCode, data)
	}
	var idleExplicit struct {
		Session store.SessionRecord `json:"session"`
	}
	if err := json.Unmarshal(data, &idleExplicit); err != nil {
		t.Fatal(err)
	}

	// The persisted slot choice must survive when a later message omits it.
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/"+idleExplicit.Session.ID+"/messages", map[string]any{
		"text": "explicit follow-up", "client_token": "explicit-slot-zero-message",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("send explicit slot zero failed: %d %s", resp.StatusCode, data)
	}
	select {
	case sc := <-commands:
		var args protocol.SessionSendArgs
		if err := json.Unmarshal(sc.Payload.Args, &args); err != nil {
			t.Fatal(err)
		}
		if args.AccountSlot != 0 || !args.AccountSlotExplicit {
			t.Fatalf("explicit slot zero send was not preserved: %+v", args)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("timed out waiting for explicit slot-zero session.send")
	}

	// The first send marks this session running. A later omitted-slot send is
	// accepted into the durable queue, then drained with its frozen slot choice.
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/"+idleExplicit.Session.ID+"/messages", map[string]any{
		"text": "omitted queued follow-up", "client_token": "omitted-slot-zero-queue",
	}, nil)
	if resp.StatusCode != http.StatusOK || !strings.Contains(string(data), `"queued"`) {
		t.Fatalf("queue omitted slot failed: %d %s", resp.StatusCode, data)
	}
	sendFrame(protocol.FrameStreamEvent, "slot-zero-idle", protocol.TranscriptEvent{
		EventID: "slot-zero-idle", SessionID: idleExplicit.Session.ID, Seq: 20,
		Kind: "status", Payload: json.RawMessage(`{"status":"idle"}`), EmittedAt: time.Now().UTC(),
	})
	select {
	case sc := <-commands:
		var args protocol.SessionSendArgs
		if err := json.Unmarshal(sc.Payload.Args, &args); err != nil {
			t.Fatal(err)
		}
		if args.AccountSlot != 0 || !args.AccountSlotExplicit || args.Text != "omitted queued follow-up" || !args.EnableBidirectionalControl {
			t.Fatalf("queue drain lost default profile: %+v", args)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("timed out waiting for omitted-slot queue drain")
	}

	// Assistant dispatch has its own direct and legacy-queue construction
	// paths. Both must read the persisted choice rather than re-infer from zero.
	if err := env.app.Store().UpdateSessionStatus(ctx, idleExplicit.Session.ID, protocol.StatusIdle, 20); err != nil {
		t.Fatal(err)
	}
	if _, err := env.app.Server().DispatchSessionMessage(ctx, idleExplicit.Session.ID, "assistant direct"); err != nil {
		t.Fatal(err)
	}
	select {
	case sc := <-commands:
		var args protocol.SessionSendArgs
		if err := json.Unmarshal(sc.Payload.Args, &args); err != nil || args.AccountSlot != 0 || !args.AccountSlotExplicit || !args.EnableBidirectionalControl || args.Text != "assistant direct" {
			t.Fatalf("assistant dispatch lost runtime fields: %+v err=%v", args, err)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("timed out waiting for assistant direct command")
	}
	if _, err := env.app.Server().DispatchSessionMessage(ctx, idleExplicit.Session.ID, "assistant queued"); err != nil {
		t.Fatal(err)
	}
	sendFrame(protocol.FrameStreamEvent, "slot-zero-idle-2", protocol.TranscriptEvent{
		EventID: "slot-zero-idle-2", SessionID: idleExplicit.Session.ID, Seq: 30,
		Kind: "status", Payload: json.RawMessage(`{"status":"idle"}`), EmittedAt: time.Now().UTC(),
	})
	select {
	case sc := <-commands:
		var args protocol.SessionSendArgs
		if err := json.Unmarshal(sc.Payload.Args, &args); err != nil || args.AccountSlot != 0 || !args.AccountSlotExplicit || !args.EnableBidirectionalControl || args.Text != "assistant queued" {
			t.Fatalf("assistant queue drain lost runtime fields: %+v err=%v", args, err)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("timed out waiting for assistant queued command")
	}
}

func TestSessionMessageReplayRejectsImplicitToExplicitZero(t *testing.T) {
	env := newTestEnv(t)
	nodeID, _, _, _ := setupAdminAndNodeWS(t, env)
	resp, data := doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions", map[string]any{
		"node_id": nodeID, "engine": "agy", "project": "fleet",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("create failed: %d %s", resp.StatusCode, data)
	}
	var created struct {
		Session store.SessionRecord `json:"session"`
	}
	if err := json.Unmarshal(data, &created); err != nil {
		t.Fatal(err)
	}
	url := env.srv.URL + "/api/v1/sessions/" + created.Session.ID + "/messages"
	body := map[string]any{"text": "same prompt", "client_token": "slot-presence-http-conflict"}
	resp, data = doJSONReq(t, env.client, http.MethodPost, url, body, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("implicit send failed: %d %s", resp.StatusCode, data)
	}
	body["account_slot"] = 0
	resp, data = doJSONReq(t, env.client, http.MethodPost, url, body, nil)
	if resp.StatusCode != http.StatusConflict {
		t.Fatalf("changed slot intent reused previous receipt: %d %s", resp.StatusCode, data)
	}
}

func TestAGYRefreshQuotaAndSetGroupLifecycle(t *testing.T) {
	env := newTestEnv(t)
	nodeID, wsConn, _, sseEvents := setupAdminAndNodeWS(t, env)

	// Wait for initial hello telemetry to be stored before testing preservation.
	waitForSSE(t, sseEvents, "node.updated", "v6-test")

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	receivedCmds := make(chan protocol.SignedCommand, 8)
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
			receivedCmds <- sc

			ack, _ := protocol.NewFrame(protocol.FrameCommandAck, frame.ID, protocol.CommandAck{
				CommandID: sc.Payload.CommandID,
				Status:    "accepted",
				At:        time.Now().UTC(),
			})
			ackBytes, _ := protocol.EncodeFrame(ack)
			_ = wsConn.Write(ctx, websocket.MessageText, ackBytes)

			var resPayload protocol.CommandResult
			switch sc.Payload.Action {
			case "agy.refresh_quota":
				var args protocol.AGYRefreshQuotaArgs
				_ = json.Unmarshal(sc.Payload.Args, &args)
				if args.Slot == 9 {
					resPayload = protocol.CommandResult{
						CommandID:  sc.Payload.CommandID,
						Status:     "failed",
						ErrorCode:  "quota_error",
						Message:    "simulated failure",
						Output:     json.RawMessage(`{"agy_slots":[{"slot":9,"logged_in":false}]}`),
						FinishedAt: time.Now().UTC(),
					}
				} else {
					outBytes, _ := json.Marshal(map[string]any{
						"agy_slots": []protocol.AGYSlotSummary{
							{
								Slot:          1,
								RotationGroup: "default",
								LoggedIn:      true,
								AccountHint:   "slot1@example.com",
								Quota: &protocol.AGYSlotQuota{
									Status:   "ok",
									TierName: "Pro",
									Gemini5h: &protocol.AGYQuotaBucket{Pct: 92},
								},
								LastCheckedAt: time.Now().UTC(),
							},
						},
					})
					resPayload = protocol.CommandResult{
						CommandID:  sc.Payload.CommandID,
						Status:     "succeeded",
						Output:     outBytes,
						FinishedAt: time.Now().UTC(),
					}
				}
			case "agy.set_group":
				var args protocol.AGYSetGroupArgs
				_ = json.Unmarshal(sc.Payload.Args, &args)
				outBytes, _ := json.Marshal(map[string]any{
					"agy_slots": []protocol.AGYSlotSummary{
						{
							Slot:          args.Slot,
							RotationGroup: args.Group,
							LoggedIn:      true,
							AccountHint:   "slot1@example.com",
							Quota: &protocol.AGYSlotQuota{
								Status:   "ok",
								TierName: "Pro",
								Gemini5h: &protocol.AGYQuotaBucket{Pct: 92},
							},
							LastCheckedAt: time.Now().UTC(),
						},
					},
				})
				resPayload = protocol.CommandResult{
					CommandID:  sc.Payload.CommandID,
					Status:     "succeeded",
					Output:     outBytes,
					FinishedAt: time.Now().UTC(),
				}
			}
			resFrame, _ := protocol.NewFrame(protocol.FrameCommandResult, frame.ID, resPayload)
			resBytes, _ := protocol.EncodeFrame(resFrame)
			_ = wsConn.Write(ctx, websocket.MessageText, resBytes)
		}
	}()

	// Create an operator user and verify authWrap permits operator access.
	opHash, err := auth.HashPassword("op-password123")
	if err != nil {
		t.Fatalf("HashPassword: %v", err)
	}
	if _, err := env.app.Store().CreateUser(context.Background(), store.User{
		Username:     "operator1",
		PasswordHash: opHash,
		Role:         "operator",
	}); err != nil {
		t.Fatalf("CreateUser: %v", err)
	}
	opJar, _ := cookiejar.New(nil)
	opClient := &http.Client{Jar: opJar, Timeout: 5 * time.Second}
	resp, data := doJSONReq(t, opClient, http.MethodPost, env.srv.URL+"/api/v1/auth/login", map[string]string{
		"username": "operator1",
		"password": "op-password123",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("operator login failed: %d %s", resp.StatusCode, data)
	}

	// Unauthenticated request should fail with 401.
	anonClient := &http.Client{Timeout: 5 * time.Second}
	resp, _ = doJSONReq(t, anonClient, http.MethodPost, env.srv.URL+"/api/v1/nodes/"+nodeID+"/agy/refresh-quota", map[string]any{}, nil)
	if resp.StatusCode != http.StatusUnauthorized {
		t.Fatalf("expected 401 for unauthenticated refresh-quota, got %d", resp.StatusCode)
	}

	// Validation checks.
	for _, badSlot := range []int{-1, 11} {
		resp, data = doJSONReq(t, opClient, http.MethodPost, env.srv.URL+"/api/v1/nodes/"+nodeID+"/agy/refresh-quota", map[string]any{
			"slot": badSlot,
		}, nil)
		if resp.StatusCode != http.StatusBadRequest {
			t.Fatalf("expected 400 for refresh-quota slot=%d, got %d: %s", badSlot, resp.StatusCode, data)
		}
	}
	for _, badBody := range []map[string]any{
		{"slot": 0, "group": "alpha"},
		{"slot": 11, "group": "alpha"},
		{"slot": 1, "group": strings.Repeat("x", 25)},
	} {
		resp, data = doJSONReq(t, opClient, http.MethodPost, env.srv.URL+"/api/v1/nodes/"+nodeID+"/agy/group", badBody, nil)
		if resp.StatusCode != http.StatusBadRequest {
			t.Fatalf("expected 400 for bad group body %v, got %d: %s", badBody, resp.StatusCode, data)
		}
	}

	// Unknown node -> 404.
	resp, _ = doJSONReq(t, opClient, http.MethodPost, env.srv.URL+"/api/v1/nodes/nonexistent-node/agy/refresh-quota", map[string]any{"slot": 1}, nil)
	if resp.StatusCode != http.StatusNotFound {
		t.Fatalf("expected 404 for unknown node, got %d", resp.StatusCode)
	}

	// 1. Trigger refresh-quota with empty body (slot defaults to 0 = all slots).
	resp, data = doJSONReq(t, opClient, http.MethodPost, env.srv.URL+"/api/v1/nodes/"+nodeID+"/agy/refresh-quota", nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("refresh-quota failed: %d %s", resp.StatusCode, data)
	}
	var cmdResp struct {
		CommandID string `json:"command_id"`
		Status    string `json:"status"`
	}
	if err := json.Unmarshal(data, &cmdResp); err != nil {
		t.Fatalf("decode refresh-quota response: %v", err)
	}
	if cmdResp.CommandID == "" || cmdResp.Status != "dispatched" {
		t.Fatalf("unexpected refresh-quota response: %+v", cmdResp)
	}

	select {
	case sc := <-receivedCmds:
		if sc.Payload.Action != "agy.refresh_quota" {
			t.Fatalf("expected agy.refresh_quota, got %q", sc.Payload.Action)
		}
		var args protocol.AGYRefreshQuotaArgs
		if err := json.Unmarshal(sc.Payload.Args, &args); err != nil {
			t.Fatalf("unmarshal AGYRefreshQuotaArgs: %v", err)
		}
		if args.Slot != 0 || args.SlotExplicit {
			t.Fatalf("expected default slot 0 with SlotExplicit=false, got %+v", args)
		}
	case <-time.After(4 * time.Second):
		t.Fatal("timed out waiting for agy.refresh_quota command")
	}

	waitForSSE(t, sseEvents, "node.updated", "slot1@example.com")

	// Verify node telemetry updated & existing fields preserved.
	resp, data = doJSONReq(t, opClient, http.MethodGet, env.srv.URL+"/api/v1/nodes/"+nodeID, nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("get node failed: %d %s", resp.StatusCode, data)
	}
	var nodeOut struct {
		Status    string                 `json:"status"`
		Telemetry protocol.NodeTelemetry `json:"telemetry"`
	}
	if err := json.Unmarshal(data, &nodeOut); err != nil {
		t.Fatalf("decode nodeOut: %v", err)
	}
	if nodeOut.Status != "online" || nodeOut.Telemetry.OS != "linux" || nodeOut.Telemetry.CPUCores != 8 {
		t.Fatalf("existing node telemetry/status not preserved: %+v", nodeOut)
	}
	if len(nodeOut.Telemetry.AGYSlots) != 1 || nodeOut.Telemetry.AGYSlots[0].Quota == nil || nodeOut.Telemetry.AGYSlots[0].Quota.Gemini5h.Pct != 92 {
		t.Fatalf("expected refreshed AGYSlots in node telemetry, got %+v", nodeOut.Telemetry.AGYSlots)
	}

	// 2. Failed refresh-quota should NOT overwrite existing AGYSlots.
	resp, data = doJSONReq(t, opClient, http.MethodPost, env.srv.URL+"/api/v1/nodes/"+nodeID+"/agy/refresh-quota", map[string]any{
		"slot": 9,
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("refresh-quota slot 9 failed: %d %s", resp.StatusCode, data)
	}
	select {
	case <-receivedCmds:
	case <-time.After(4 * time.Second):
		t.Fatal("timed out waiting for agy.refresh_quota slot 9 command")
	}
	waitForSSE(t, sseEvents, "command.updated", `"status":"failed"`)

	// 3. Set rotation group on slot 1 -> "canary".
	resp, data = doJSONReq(t, opClient, http.MethodPost, env.srv.URL+"/api/v1/nodes/"+nodeID+"/agy/group", map[string]any{
		"slot":  1,
		"group": "  canary  ",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("set group failed: %d %s", resp.StatusCode, data)
	}
	if err := json.Unmarshal(data, &cmdResp); err != nil {
		t.Fatalf("decode set group response: %v", err)
	}
	if cmdResp.CommandID == "" || cmdResp.Status != "dispatched" {
		t.Fatalf("unexpected set group response: %+v", cmdResp)
	}

	select {
	case sc := <-receivedCmds:
		if sc.Payload.Action != "agy.set_group" {
			t.Fatalf("expected agy.set_group, got %q", sc.Payload.Action)
		}
		var args protocol.AGYSetGroupArgs
		if err := json.Unmarshal(sc.Payload.Args, &args); err != nil {
			t.Fatalf("unmarshal AGYSetGroupArgs: %v", err)
		}
		if args.Slot != 1 || args.Group != "canary" {
			t.Fatalf("unexpected AGYSetGroupArgs: %+v", args)
		}
	case <-time.After(4 * time.Second):
		t.Fatal("timed out waiting for agy.set_group command")
	}

	waitForSSE(t, sseEvents, "node.updated", `"rotation_group":"canary"`)

	resp, data = doJSONReq(t, opClient, http.MethodGet, env.srv.URL+"/api/v1/nodes/"+nodeID, nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("get node after set group failed: %d %s", resp.StatusCode, data)
	}
	if err := json.Unmarshal(data, &nodeOut); err != nil {
		t.Fatalf("decode nodeOut: %v", err)
	}
	if len(nodeOut.Telemetry.AGYSlots) != 1 || nodeOut.Telemetry.AGYSlots[0].RotationGroup != "canary" {
		t.Fatalf("expected slot 1 rotation_group=canary, got %+v", nodeOut.Telemetry.AGYSlots)
	}
	if nodeOut.Telemetry.Hostname != "phase1-node" || nodeOut.Telemetry.AgentVersion != "v6-test" {
		t.Fatalf("expected existing telemetry fields preserved, got %+v", nodeOut.Telemetry)
	}
}

func TestAGYRefreshQuotaSlotExplicitAndZeroDisambiguation(t *testing.T) {
	env := newTestEnv(t)
	nodeID, wsConn, _, sseEvents := setupAdminAndNodeWS(t, env)
	waitForSSE(t, sseEvents, "node.updated", "v6-test")

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	receivedArgs := make(chan protocol.AGYRefreshQuotaArgs, 8)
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
			if err != nil || protocol.VerifyCommand(env.hubPubKey, sc, time.Now().UTC(), nonceCache) != nil {
				continue
			}
			if sc.Payload.Action != "agy.refresh_quota" {
				continue
			}
			var args protocol.AGYRefreshQuotaArgs
			if err := json.Unmarshal(sc.Payload.Args, &args); err == nil {
				receivedArgs <- args
			}
		}
	}()

	cases := []struct {
		name             string
		body             map[string]any
		wantSlot         int
		wantSlotExplicit bool
	}{
		{
			name:             "omitted slot triggers refresh-all",
			body:             map[string]any{},
			wantSlot:         0,
			wantSlotExplicit: false,
		},
		{
			name:             "explicit slot 0 targets slot 0 only",
			body:             map[string]any{"slot": 0},
			wantSlot:         0,
			wantSlotExplicit: true,
		},
		{
			name:             "explicit slot 3 targets slot 3 only",
			body:             map[string]any{"slot": 3},
			wantSlot:         3,
			wantSlotExplicit: true,
		},
	}

	for _, tc := range cases {
		resp, data := doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/nodes/"+nodeID+"/agy/refresh-quota", tc.body, nil)
		if resp.StatusCode != http.StatusOK {
			t.Fatalf("%s: status=%d body=%s", tc.name, resp.StatusCode, data)
		}
		var httpResp struct {
			CommandID    string `json:"command_id"`
			Status       string `json:"status"`
			Slot         int    `json:"slot"`
			SlotExplicit bool   `json:"slot_explicit"`
		}
		if err := json.Unmarshal(data, &httpResp); err != nil {
			t.Fatalf("%s: decode response: %v", tc.name, err)
		}
		if httpResp.CommandID == "" || httpResp.Status != "dispatched" {
			t.Fatalf("%s: unexpected command response: %+v", tc.name, httpResp)
		}
		if httpResp.Slot != tc.wantSlot || httpResp.SlotExplicit != tc.wantSlotExplicit {
			t.Fatalf("%s: response slot/slot_explicit = (%d, %v), want (%d, %v)",
				tc.name, httpResp.Slot, httpResp.SlotExplicit, tc.wantSlot, tc.wantSlotExplicit)
		}

		select {
		case got := <-receivedArgs:
			if got.Slot != tc.wantSlot || got.SlotExplicit != tc.wantSlotExplicit {
				t.Fatalf("%s: dispatched args = %+v, want {Slot:%d SlotExplicit:%v}",
					tc.name, got, tc.wantSlot, tc.wantSlotExplicit)
			}
		case <-time.After(4 * time.Second):
			t.Fatalf("%s: timed out waiting for agy.refresh_quota command", tc.name)
		}
	}
}
