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

func TestOldNodeRejectsExplicitDefaultSlotBeforeWrite(t *testing.T) {
	env := newTestEnv(t)
	nodeID, conn, _, events := setupAdminAndNodeWS(t, env)
	waitForSSE(t, events, "node.updated", "v6-test")
	ctx := context.Background()
	resp, body := doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions", map[string]any{
		"node_id": nodeID, "engine": "agy", "account_slot": 0, "prompt": "never use slot one",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("create session: %d %s", resp.StatusCode, body)
	}
	var created struct {
		Session   store.SessionRecord `json:"session"`
		CommandID string              `json:"command_id"`
	}
	if err := json.Unmarshal(body, &created); err != nil {
		t.Fatal(err)
	}
	if created.Session.Status != protocol.StatusIdle {
		t.Fatalf("create response retained speculative session status=%q, want idle", created.Session.Status)
	}
	command, err := env.app.Store().GetCommand(ctx, created.CommandID)
	if err != nil || command.Status != "rejected" || command.ErrorCode != "node_capability_required" || !strings.Contains(command.Message, protocol.CapabilitySessionAccountSlotPresence) {
		t.Fatalf("old node start rejection=%+v err=%v", command, err)
	}
	sessionAfterReject, err := env.app.Store().GetSession(ctx, created.Session.ID)
	if err != nil {
		t.Fatal(err)
	}
	if sessionAfterReject.Status != protocol.StatusIdle {
		t.Fatalf("deterministic pre-send rejection left session status=%q, want idle", sessionAfterReject.Status)
	}
	messageURL := env.srv.URL + "/api/v1/sessions/" + created.Session.ID + "/messages"
	message := map[string]any{"text": "default slot follow-up", "client_token": "old-node-rejected-turn"}
	var first struct {
		CommandID    string `json:"command_id"`
		ReceiptState string `json:"receipt_state"`
	}
	for i := 0; i < 2; i++ {
		resp, body = doJSONReq(t, env.client, http.MethodPost, messageURL, message, nil)
		if resp.StatusCode != http.StatusOK {
			t.Fatalf("send message: %d %s", resp.StatusCode, body)
		}
		var receipt struct {
			CommandID    string `json:"command_id"`
			ReceiptState string `json:"receipt_state"`
		}
		if err := json.Unmarshal(body, &receipt); err != nil {
			t.Fatal(err)
		}
		if receipt.ReceiptState != "rejected" || receipt.CommandID == "" {
			t.Fatalf("rejection receipt=%s", body)
		}
		if i == 0 {
			first = receipt
		} else if first.CommandID != receipt.CommandID {
			t.Fatal("replay replaced rejected command")
		}
	}
	command, err = env.app.Store().GetCommand(ctx, first.CommandID)
	if err != nil || command.Status != "rejected" || command.ErrorCode != "node_capability_required" {
		t.Fatalf("old node send rejection=%+v err=%v", command, err)
	}

	// A supported legacy command is the wire barrier: neither rejected command
	// may have preceded it on this old daemon connection.
	resp, body = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions", map[string]any{
		"node_id": nodeID, "engine": "agy", "prompt": "legacy default remains unchanged",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("create legacy session: %d %s", resp.StatusCode, body)
	}
	var legacy struct {
		CommandID string `json:"command_id"`
	}
	if err := json.Unmarshal(body, &legacy); err != nil {
		t.Fatal(err)
	}
	readCtx, cancel := context.WithTimeout(ctx, 3*time.Second)
	defer cancel()
	_, raw, err := conn.Read(readCtx)
	if err != nil {
		t.Fatal(err)
	}
	frame, err := protocol.DecodeFrame(raw)
	if err != nil {
		t.Fatal(err)
	}
	signed, err := protocol.DecodePayload[protocol.SignedCommand](frame)
	if err != nil || signed.Payload.CommandID != legacy.CommandID {
		t.Fatalf("old connection received rejected command: %+v err=%v", signed, err)
	}
}

func TestReconnectReplayContinuesAfterCapabilityRejectedCommand(t *testing.T) {
	env := newTestEnv(t)
	nodeID, oldConn, _, _ := setupAdminAndNodeWS(t, env)
	ctx := context.Background()

	createSession := func(slot int) store.SessionRecord {
		t.Helper()
		resp, body := doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions", map[string]any{
			"node_id": nodeID, "engine": "agy", "account_slot": slot,
		}, nil)
		if resp.StatusCode != http.StatusOK {
			t.Fatalf("create slot %d session: %d %s", slot, resp.StatusCode, body)
		}
		var out struct {
			Session store.SessionRecord `json:"session"`
		}
		if err := json.Unmarshal(body, &out); err != nil {
			t.Fatalf("decode slot %d session: %v", slot, err)
		}
		return out.Session
	}

	defaultSession := createSession(0)
	numberedSession := createSession(2)
	_ = oldConn.CloseNow()
	deadline := time.Now().Add(4 * time.Second)
	for time.Now().Before(deadline) && env.app.NodeHub().IsOnline(nodeID) {
		time.Sleep(10 * time.Millisecond)
	}
	if env.app.NodeHub().IsOnline(nodeID) {
		t.Fatal("node remained online after disconnect")
	}
	postMessage := func(sessionID, token string, slot int) string {
		t.Helper()
		resp, body := doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/"+sessionID+"/messages", map[string]any{
			"text": "replay-" + token, "client_token": token, "account_slot": slot,
		}, nil)
		if resp.StatusCode != http.StatusOK {
			t.Fatalf("post %s: %d %s", token, resp.StatusCode, body)
		}
		var receipt struct {
			CommandID string `json:"command_id"`
		}
		if err := json.Unmarshal(body, &receipt); err != nil || receipt.CommandID == "" {
			t.Fatalf("decode %s receipt: %s err=%v", token, body, err)
		}
		return receipt.CommandID
	}

	defaultCommandID := postMessage(defaultSession.ID, "replay-explicit-zero", 0)
	numberedCommandID := postMessage(numberedSession.ID, "replay-numbered-slot", 2)

	wsURL := "ws" + strings.TrimPrefix(env.srv.URL, "http") + "/api/v1/node/ws"
	wsCtx, cancel := context.WithTimeout(ctx, 5*time.Second)
	defer cancel()
	conn, _, err := websocket.Dial(wsCtx, wsURL, &websocket.DialOptions{HTTPHeader: nodeSignedHeaders(t, env.nodePriv, nodeID)})
	if err != nil {
		t.Fatalf("reconnect websocket: %v", err)
	}
	t.Cleanup(func() { _ = conn.CloseNow() })
	hello, err := protocol.NewFrame(protocol.FrameHello, "replay-hello", protocol.HelloPayload{NodeID: nodeID})
	if err != nil {
		t.Fatal(err)
	}
	helloBytes, err := protocol.EncodeFrame(hello)
	if err != nil {
		t.Fatal(err)
	}
	if err := conn.Write(wsCtx, websocket.MessageText, helloBytes); err != nil {
		t.Fatalf("send reconnect hello: %v", err)
	}

	_, raw, err := conn.Read(wsCtx)
	if err != nil {
		t.Fatalf("read command after rejected replay item: %v", err)
	}
	frame, err := protocol.DecodeFrame(raw)
	if err != nil {
		t.Fatal(err)
	}
	if frame.Type != protocol.FrameCommand {
		t.Fatalf("replay frame type=%s, want command", frame.Type)
	}
	signed, err := protocol.DecodePayload[protocol.SignedCommand](frame)
	if err != nil {
		t.Fatal(err)
	}
	if signed.Payload.CommandID != numberedCommandID {
		t.Fatalf("replay stopped before later command: got=%s want=%s", signed.Payload.CommandID, numberedCommandID)
	}
	if signed.Payload.CommandID == defaultCommandID {
		t.Fatal("capability-rejected command was written to old node")
	}
	var defaultCommand store.CommandRecord
	rejectDeadline := time.Now().Add(3 * time.Second)
	for {
		defaultCommand, err = env.app.Store().GetCommand(ctx, defaultCommandID)
		if err == nil && defaultCommand.Status == "rejected" && defaultCommand.ErrorCode == "node_capability_required" {
			break
		}
		if time.Now().After(rejectDeadline) {
			t.Fatalf("explicit slot-zero command did not converge to rejection: %+v err=%v", defaultCommand, err)
		}
		time.Sleep(20 * time.Millisecond)
	}
}

func TestDurableQueuedNumberedSlotUsesFrozenOptionsAfterSessionSlotChanges(t *testing.T) {
	env := newTestEnv(t)
	nodeID, wsConn, sendFrame, _ := setupAdminAndNodeWS(t, env)
	ctx := context.Background()
	sess, err := env.app.Store().UpsertSession(ctx, store.SessionRecord{
		ID: "queued-numbered-slot-session", NodeID: nodeID, Source: protocol.SourceNativeAgent,
		Engine: protocol.EngineAGY, AccountSlot: 2, AccountSlotExplicit: true,
		Title: "queued numbered slot", Status: protocol.StatusRunning,
	})
	if err != nil {
		t.Fatal(err)
	}
	postURL := env.srv.URL + "/api/v1/sessions/" + sess.ID + "/messages"
	resp, body := doJSONReq(t, env.client, http.MethodPost, postURL, map[string]any{
		"text": "frozen numbered slot", "client_token": "frozen-numbered-slot", "account_slot": 2,
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("queue numbered slot message: %d %s", resp.StatusCode, body)
	}
	var receipt struct {
		ReceiptState string `json:"receipt_state"`
	}
	if err := json.Unmarshal(body, &receipt); err != nil || receipt.ReceiptState != "queued" {
		t.Fatalf("unexpected queued receipt=%s err=%v", body, err)
	}
	// Change only the mutable session runtime to explicit slot zero after the
	// operation is accepted. The durable operation must still dispatch its
	// frozen slot-two command to an old daemon without slot-presence support.
	if err := env.app.Store().UpdateSessionRuntimeMetaWithPresence(ctx, sess.ID, 0, true, "", "", "", ""); err != nil {
		t.Fatalf("change current session slot: %v", err)
	}
	sendFrame(protocol.FrameStreamEvent, "queued-numbered-slot-idle", protocol.TranscriptEvent{
		EventID: "queued-numbered-slot-idle", SessionID: sess.ID, Seq: 1,
		Kind: "status", Payload: json.RawMessage(`{"status":"idle"}`), EmittedAt: time.Now().UTC(),
	})
	readCtx, cancel := context.WithTimeout(ctx, 4*time.Second)
	defer cancel()
	_, raw, err := wsConn.Read(readCtx)
	if err != nil {
		t.Fatalf("read frozen numbered-slot command: %v", err)
	}
	frame, err := protocol.DecodeFrame(raw)
	if err != nil {
		t.Fatal(err)
	}
	if frame.Type != protocol.FrameCommand {
		t.Fatalf("queued frame type=%s, want command", frame.Type)
	}
	signed, err := protocol.DecodePayload[protocol.SignedCommand](frame)
	if err != nil {
		t.Fatal(err)
	}
	var args protocol.SessionSendArgs
	if err := json.Unmarshal(signed.Payload.Args, &args); err != nil {
		t.Fatal(err)
	}
	if args.AccountSlot != 2 || !args.AccountSlotExplicit || args.Text != "frozen numbered slot" {
		t.Fatalf("queued command lost frozen numbered options: %+v", args)
	}
}

func TestDurableQueueContinuesAfterCapabilityRejectedCommand(t *testing.T) {
	env := newTestEnv(t)
	nodeID, conn, sendFrame, events := setupAdminAndNodeWS(t, env)
	waitForSSE(t, events, "node.updated", "v6-test")
	ctx := context.Background()
	sess, err := env.app.Store().UpsertSession(ctx, store.SessionRecord{
		ID: "capability-rejected-queue-session", NodeID: nodeID, Source: protocol.SourceNativeAgent,
		Engine: protocol.EngineAGY, Title: "continue after rejected queue entry", Status: protocol.StatusRunning,
	})
	if err != nil {
		t.Fatal(err)
	}
	messageURL := env.srv.URL + "/api/v1/sessions/" + sess.ID + "/messages"
	type messageReceipt struct {
		OperationID  string `json:"operation_id"`
		CommandID    string `json:"command_id"`
		QueueItemID  string `json:"queue_item_id"`
		ReceiptState string `json:"receipt_state"`
	}
	postMessage := func(token string, slot int) messageReceipt {
		t.Helper()
		resp, body := doJSONReq(t, env.client, http.MethodPost, messageURL, map[string]any{
			"text": token, "client_token": token, "account_slot": slot,
		}, nil)
		if resp.StatusCode != http.StatusOK {
			t.Fatalf("post %s: %d %s", token, resp.StatusCode, body)
		}
		var receipt messageReceipt
		if err := json.Unmarshal(body, &receipt); err != nil {
			t.Fatalf("decode %s receipt: %s err=%v", token, body, err)
		}
		return receipt
	}
	first := postMessage("queue-explicit-zero", 0)
	second := postMessage("queue-numbered-slot", 2)
	for _, receipt := range []messageReceipt{first, second} {
		if receipt.OperationID == "" || receipt.QueueItemID == "" || receipt.CommandID != "" || receipt.ReceiptState != "queued" {
			t.Fatalf("expected durable queued receipt before drain: %+v", receipt)
		}
	}

	// This single transition must drain past the rejected entry. The Hub cannot
	// rely on a node result for a command it deliberately never wrote.
	sendFrame(protocol.FrameStreamEvent, "capability-queue-idle", protocol.TranscriptEvent{
		EventID: "capability-queue-idle", SessionID: sess.ID, Seq: 1,
		Kind: "status", Payload: json.RawMessage(`{"status":"idle"}`), EmittedAt: time.Now().UTC(),
	})
	readCtx, cancel := context.WithTimeout(ctx, 4*time.Second)
	defer cancel()
	_, raw, err := conn.Read(readCtx)
	if err != nil {
		t.Fatalf("later queue entry was not dispatched after capability rejection: %v", err)
	}
	frame, err := protocol.DecodeFrame(raw)
	if err != nil {
		t.Fatal(err)
	}
	if frame.Type != protocol.FrameCommand {
		t.Fatalf("queue frame type=%s, want command", frame.Type)
	}
	signed, err := protocol.DecodePayload[protocol.SignedCommand](frame)
	if err != nil {
		t.Fatal(err)
	}
	var args protocol.SessionSendArgs
	if err := json.Unmarshal(signed.Payload.Args, &args); err != nil {
		t.Fatal(err)
	}
	if args.Text != "queue-numbered-slot" || args.AccountSlot != 2 || !args.AccountSlotExplicit {
		t.Fatalf("old node received rejected entry or lost frozen options: %+v", args)
	}
	firstReplay := postMessage("queue-explicit-zero", 0)
	if firstReplay.OperationID != first.OperationID || firstReplay.QueueItemID != first.QueueItemID || firstReplay.ReceiptState != "rejected" || firstReplay.CommandID == "" {
		t.Fatalf("rejected durable receipt did not converge: %+v", firstReplay)
	}
	command, err := env.app.Store().GetCommand(ctx, firstReplay.CommandID)
	if err != nil || command.Status != "rejected" || command.ErrorCode != "node_capability_required" {
		t.Fatalf("rejected command did not converge: %+v err=%v", command, err)
	}
	if signed.Payload.CommandID == firstReplay.CommandID {
		t.Fatal("capability-rejected command was written to old node")
	}

	// Consumers must observe the restored idle lifecycle before the next
	// operation moves it back to running; otherwise the rejected turn appears
	// to be stuck even when it was the last item in the queue.
	waitForSSE(t, events, "command.updated", firstReplay.CommandID)
	idleEvent := waitForSSE(t, events, "session.updated", sess.ID)
	var restored struct {
		Status protocol.SessionStatus `json:"status"`
	}
	if err := json.Unmarshal([]byte(strings.TrimPrefix(idleEvent, "session.updated:")), &restored); err != nil || restored.Status != protocol.StatusIdle {
		t.Fatalf("missing idle update after rejected entry: %s err=%v", idleEvent, err)
	}
	waitForSSE(t, events, "command.updated", signed.Payload.CommandID)
	secondReplay := postMessage("queue-numbered-slot", 2)
	if secondReplay.OperationID != second.OperationID || secondReplay.CommandID != signed.Payload.CommandID || secondReplay.ReceiptState != "dispatched" {
		t.Fatalf("later durable receipt did not dispatch: %+v", secondReplay)
	}
}

func TestDisabledQueuedOperatorPublishesRejectedQueueUpdate(t *testing.T) {
	env := newTestEnv(t)
	nodeID, _, sendFrame, events := setupAdminAndNodeWS(t, env)
	ctx := context.Background()
	sess, err := env.app.Store().UpsertSession(ctx, store.SessionRecord{
		ID: "disabled-queue-sse-session", NodeID: nodeID, Source: protocol.SourceNativeAgent,
		Engine: protocol.EngineClaudeCode, Title: "disabled queue sse", Status: protocol.StatusRunning,
	})
	if err != nil {
		t.Fatal(err)
	}
	messageURL := env.srv.URL + "/api/v1/sessions/" + sess.ID + "/messages"
	resp, body := doJSONReq(t, env.client, http.MethodPost, messageURL, map[string]any{
		"text": "queued before disable", "client_token": "disabled-queue-sse-token",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("queue message: %d %s", resp.StatusCode, body)
	}
	admin, err := env.app.Store().GetUserByUsername(ctx, "admin")
	if err != nil {
		t.Fatal(err)
	}
	if err := env.app.Store().SetUserDisabled(ctx, admin.ID, true); err != nil {
		t.Fatal(err)
	}

	sendFrame(protocol.FrameStreamEvent, "disabled-queue-idle", protocol.TranscriptEvent{
		EventID: "disabled-queue-idle", SessionID: sess.ID, Seq: 1,
		Kind: "status", Payload: json.RawMessage(`{"status":"idle"}`), EmittedAt: time.Now().UTC(),
	})
	event := waitForSSE(t, events, "queue.updated", `"status":"rejected"`)
	if !strings.Contains(event, "queued before disable") {
		t.Fatalf("rejected queue update did not identify the queue item: %s", event)
	}
}
