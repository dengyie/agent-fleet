package api_test

import (
	"context"
	"encoding/json"
	"net/http"
	"strings"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

const (
	privateSessionRoot = "/Users/alice/private-agent-project"
	privateMarker      = "sk-" + "proj-abcdefghijklmnopqr"
)

func TestNativeSessionPublicBoundariesRedactPathsAndCommandInternals(t *testing.T) {
	env := newTestEnv(t)
	nodeID, _, sendFrame, sseEvents := setupAdminAndNodeWS(t, env)
	ctx := context.Background()

	sess, err := env.app.Store().UpsertSession(ctx, store.SessionRecord{
		ID:           "safe-session",
		NodeID:       nodeID,
		Source:       protocol.SourceNativeAgent,
		Engine:       protocol.EngineClaudeCode,
		Project:      "agent-fleet",
		NativeID:     "native-safe-session",
		WorkDir:      privateSessionRoot,
		Title:        "Private project conversation",
		Status:       protocol.StatusIdle,
		Capabilities: protocol.SessionCapabilities{Send: true},
	})
	if err != nil {
		t.Fatalf("UpsertSession: %v", err)
	}

	for _, endpoint := range []string{"/api/v1/sessions", "/api/v1/sessions/" + sess.ID} {
		resp, body := doJSONReq(t, env.client, http.MethodGet, env.srv.URL+endpoint, nil, nil)
		if resp.StatusCode != http.StatusOK {
			t.Fatalf("GET %s status=%d body=%s", endpoint, resp.StatusCode, body)
		}
		for _, marker := range []string{privateSessionRoot} {
			if strings.Contains(string(body), marker) {
				t.Errorf("GET %s leaked %q: %s", endpoint, marker, body)
			}
		}
		if strings.Contains(string(body), `"work_dir"`) || !strings.Contains(string(body), `"file_search_available":true`) || !strings.Contains(string(body), `"project":"agent-fleet"`) {
			t.Errorf("GET %s broke safe file-search capability or project fields or emitted retired work_dir: %s", endpoint, body)
		}
	}

	event := protocol.TranscriptEvent{
		EventID:   "safe-event",
		SessionID: sess.ID,
		Seq:       1,
		Kind:      "assistant_message",
		Payload:   json.RawMessage(`{"text":"edited /Users/alice/private-agent-project/src/main.go; blocked /etc/passwd; token ` + privateMarker + `"}`),
		EmittedAt: time.Now().UTC(),
	}
	sendFrame(protocol.FrameStreamEvent, "safe-event-frame", event)
	live := waitForSSE(t, sseEvents, "session.event", "safe-event")
	if strings.Contains(live, privateSessionRoot) || strings.Contains(live, "/etc/passwd") || strings.Contains(live, privateMarker) {
		t.Fatalf("session.event leaked private material: %s", live)
	}
	if !strings.Contains(live, "src/main.go") || !strings.Contains(live, "[local path redacted]") {
		t.Fatalf("session.event lost safe relative path or redaction marker: %s", live)
	}

	resp, body := doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions/"+sess.ID+"/events?limit=10", nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("GET events status=%d body=%s", resp.StatusCode, body)
	}
	if strings.Contains(string(body), privateSessionRoot) || strings.Contains(string(body), "/etc/passwd") || strings.Contains(string(body), privateMarker) {
		t.Fatalf("GET events leaked private material: %s", body)
	}

	resp, body = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/"+sess.ID+"/archive", map[string]bool{"archived": true}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("archive status=%d body=%s", resp.StatusCode, body)
	}
	updated := waitForSSE(t, sseEvents, "session.updated", sess.ID)
	if strings.Contains(updated, privateSessionRoot) || strings.Contains(updated, `"work_dir"`) || !strings.Contains(updated, `"file_search_available":true`) || !strings.Contains(updated, `"project":"agent-fleet"`) {
		t.Fatalf("session.updated leaked local path or emitted retired work_dir: %s", updated)
	}

	// v6.5 added question/answer status transitions after the original DTO audit.
	sendFrame(protocol.FrameQuestionRequest, "safe-question-frame", protocol.QuestionRequestPayload{
		RequestID: "safe-question", SessionID: sess.ID, Prompt: "Choose " + privateSessionRoot + "/file", Options: []protocol.QuestionOption{{ID: "yes", Label: "Yes"}}, CreatedAt: time.Now().UTC(),
	})
	questionUpdate := waitForSSE(t, sseEvents, "session.updated", sess.ID)
	if strings.Contains(questionUpdate, privateSessionRoot) || strings.Contains(questionUpdate, `"work_dir"`) || !strings.Contains(questionUpdate, `"file_search_available":true`) || !strings.Contains(questionUpdate, `"project":"agent-fleet"`) {
		t.Fatalf("question status leaked record or emitted retired work_dir: %s", questionUpdate)
	}
	_, questionBody := doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions/"+sess.ID+"/questions", nil, nil)
	if strings.Contains(string(questionBody), privateSessionRoot) {
		t.Fatalf("question DTO leaked local path: %s", questionBody)
	}
	resp, body = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/"+sess.ID+"/answer", map[string]any{"request_id": "safe-question", "client_token": "safe-answer", "selected_option_ids": []string{"yes"}}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("answer status=%d %s", resp.StatusCode, body)
	}
	answerUpdate := waitForSSE(t, sseEvents, "session.updated", sess.ID)
	if strings.Contains(answerUpdate, privateSessionRoot) || strings.Contains(answerUpdate, `"work_dir"`) || !strings.Contains(answerUpdate, `"file_search_available":true`) || !strings.Contains(answerUpdate, `"project":"agent-fleet"`) {
		t.Fatalf("answer status leaked record or emitted retired work_dir: %s", answerUpdate)
	}

	cmd, _, err := env.app.Store().CreateOrGetCommand(ctx, store.CommandRecord{
		ClientToken: "client-secret-marker-123",
		NodeID:      nodeID,
		SessionID:   sess.ID,
		Action:      "session.send",
		Args:        json.RawMessage(`{"text":"hello","work_dir":"` + privateSessionRoot + `","argv":["agy","--token","private"]}`),
		Status:      "pending",
		Output:      json.RawMessage(`{"native_id":"native-safe-session","work_dir":"` + privateSessionRoot + `","api_token":"` + privateMarker + `"}`),
	})
	if err != nil {
		t.Fatalf("CreateOrGetCommand: %v", err)
	}
	resp, body = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/commands/"+cmd.ID, nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("GET command status=%d body=%s", resp.StatusCode, body)
	}
	for _, marker := range []string{"client-secret-marker-123", privateSessionRoot, privateMarker, `"args"`, `"client_token"`} {
		if strings.Contains(string(body), marker) {
			t.Errorf("GET command leaked %q: %s", marker, body)
		}
	}

	sendFrame(protocol.FrameCommandResult, "safe-command-result", protocol.CommandResult{
		CommandID: cmd.ID, SessionID: sess.ID, Status: "succeeded",
		Message:    "completed in " + privateSessionRoot + " with " + privateMarker,
		Output:     json.RawMessage(`{"native_id":"native-safe-session","work_dir":"` + privateSessionRoot + `","api_token":"` + privateMarker + `"}`),
		FinishedAt: time.Now().UTC(),
	})
	commandEvent := waitForSSE(t, sseEvents, "command.updated", cmd.ID)
	for _, marker := range []string{privateSessionRoot, privateMarker, "client-secret-marker-123", `"args"`, `"client_token"`} {
		if strings.Contains(commandEvent, marker) {
			t.Errorf("command.updated leaked %q: %s", marker, commandEvent)
		}
	}
}

func TestAuthenticatedNodeCannotMutateAnotherNodesCommandsOrSessions(t *testing.T) {
	env := newTestEnv(t)
	nodeA, _, sendFrame, _ := setupAdminAndNodeWS(t, env)
	ctx := context.Background()

	pubB, _, err := protocol.GenerateKeyPair()
	if err != nil {
		t.Fatalf("GenerateKeyPair: %v", err)
	}
	if _, err := env.app.Store().UpsertNode(ctx, store.NodeRecord{
		ID:        "node-b",
		Name:      "other-node",
		PublicKey: protocol.EncodePublicKey(pubB),
		Status:    "offline",
	}); err != nil {
		t.Fatalf("UpsertNode B: %v", err)
	}

	sessionA, err := env.app.Store().UpsertSession(ctx, store.SessionRecord{
		ID: "session-a", NodeID: nodeA, Source: protocol.SourceNativeAgent,
		Engine: protocol.EngineClaudeCode, NativeID: "native-a", Title: "A", Status: protocol.StatusIdle,
	})
	if err != nil {
		t.Fatalf("UpsertSession A: %v", err)
	}
	sessionB, err := env.app.Store().UpsertSession(ctx, store.SessionRecord{
		ID: "session-b", NodeID: "node-b", Source: protocol.SourceNativeAgent,
		Engine: protocol.EngineCodex, NativeID: "native-b", Title: "B", Status: protocol.StatusIdle,
	})
	if err != nil {
		t.Fatalf("UpsertSession B: %v", err)
	}

	commandB, _, err := env.app.Store().CreateOrGetCommand(ctx, store.CommandRecord{
		ClientToken: "node-b-command-token", NodeID: "node-b", SessionID: sessionB.ID,
		Action: "session.send", Status: "pending",
	})
	if err != nil {
		t.Fatalf("Create command B: %v", err)
	}
	commandA, _, err := env.app.Store().CreateOrGetCommand(ctx, store.CommandRecord{
		ClientToken: "node-a-command-token", NodeID: nodeA, SessionID: sessionA.ID,
		Action: "session.send", Status: "pending",
	})
	if err != nil {
		t.Fatalf("Create command A: %v", err)
	}

	sendFrame(protocol.FrameCommandAck, "cross-node-ack", protocol.CommandAck{
		CommandID: commandB.ID, Status: "accepted", At: time.Now().UTC(),
	})
	sendFrame(protocol.FrameCommandAck, "owned-command-barrier", protocol.CommandAck{
		CommandID: commandA.ID, Status: "accepted", At: time.Now().UTC(),
	})
	waitForCommandStatus(t, env, commandA.ID, "running")
	gotB, err := env.app.Store().GetCommand(ctx, commandB.ID)
	if err != nil {
		t.Fatalf("GetCommand B: %v", err)
	}
	if gotB.Status != "pending" {
		t.Fatalf("node A changed node B command status to %q", gotB.Status)
	}

	mismatchCommand, _, err := env.app.Store().CreateOrGetCommand(ctx, store.CommandRecord{
		ClientToken: "node-a-mismatch-command-token", NodeID: nodeA, SessionID: sessionA.ID,
		Action: "session.send", Status: "pending",
	})
	if err != nil {
		t.Fatalf("Create mismatch command: %v", err)
	}
	sendFrame(protocol.FrameCommandResult, "cross-session-result", protocol.CommandResult{
		CommandID: mismatchCommand.ID, SessionID: sessionB.ID, Status: "failed",
		ErrorCode: "agent_failed", Message: "wrong session result", FinishedAt: time.Now().UTC(),
	})
	barrier, _, err := env.app.Store().CreateOrGetCommand(ctx, store.CommandRecord{
		ClientToken: "node-a-result-barrier-token", NodeID: nodeA, SessionID: sessionA.ID,
		Action: "session.send", Status: "pending",
	})
	if err != nil {
		t.Fatalf("Create result barrier: %v", err)
	}
	sendFrame(protocol.FrameCommandAck, "result-barrier", protocol.CommandAck{
		CommandID: barrier.ID, Status: "accepted", At: time.Now().UTC(),
	})
	waitForCommandStatus(t, env, barrier.ID, "running")
	gotMismatch, err := env.app.Store().GetCommand(ctx, mismatchCommand.ID)
	if err != nil {
		t.Fatalf("Get mismatch command: %v", err)
	}
	gotSessionB, err := env.app.Store().GetSession(ctx, sessionB.ID)
	if err != nil {
		t.Fatalf("GetSession B: %v", err)
	}
	if gotMismatch.Status != "pending" || gotSessionB.Status != protocol.StatusIdle {
		t.Fatalf("cross-session result mutated command/session: command=%q session=%q", gotMismatch.Status, gotSessionB.Status)
	}

	sendFrame(protocol.FrameCommandResult, "owned-terminal-result", protocol.CommandResult{
		CommandID: commandA.ID, SessionID: sessionA.ID, Status: "succeeded", FinishedAt: time.Now().UTC(),
	})
	sendFrame(protocol.FrameCommandAck, "late-owned-ack", protocol.CommandAck{
		CommandID: commandA.ID, Status: "accepted", At: time.Now().UTC(),
	})
	terminalBarrier, _, err := env.app.Store().CreateOrGetCommand(ctx, store.CommandRecord{
		ClientToken: "node-a-terminal-barrier-token", NodeID: nodeA, SessionID: sessionA.ID,
		Action: "session.send", Status: "pending",
	})
	if err != nil {
		t.Fatalf("Create terminal barrier: %v", err)
	}
	sendFrame(protocol.FrameCommandAck, "terminal-barrier", protocol.CommandAck{
		CommandID: terminalBarrier.ID, Status: "accepted", At: time.Now().UTC(),
	})
	waitForCommandStatus(t, env, terminalBarrier.ID, "running")
	gotTerminal, err := env.app.Store().GetCommand(ctx, commandA.ID)
	if err != nil || gotTerminal.Status != "succeeded" {
		t.Fatalf("late acknowledgement regressed terminal command: status=%q err=%v", gotTerminal.Status, err)
	}

	sendFrame(protocol.FrameTurnResult, "foreign-turn-result", protocol.TurnDiffPayload{
		TurnID: "foreign-turn", SessionID: sessionB.ID, CommandID: commandA.ID,
		Status: "completed", Summary: "must not persist", CreatedAt: time.Now().UTC(),
	})
	turnBarrier, _, err := env.app.Store().CreateOrGetCommand(ctx, store.CommandRecord{
		ClientToken: "node-a-turn-barrier-token", NodeID: nodeA, SessionID: sessionA.ID,
		Action: "session.send", Status: "pending",
	})
	if err != nil {
		t.Fatalf("Create turn barrier: %v", err)
	}
	sendFrame(protocol.FrameCommandAck, "turn-barrier", protocol.CommandAck{
		CommandID: turnBarrier.ID, Status: "accepted", At: time.Now().UTC(),
	})
	waitForCommandStatus(t, env, turnBarrier.ID, "running")
	foreignTurns, err := env.app.Store().ListTurnResults(ctx, sessionB.ID, 10)
	if err != nil || len(foreignTurns) != 0 {
		t.Fatalf("foreign turn result persisted for node B: turns=%+v err=%v", foreignTurns, err)
	}

	validEvent := protocol.TranscriptEvent{
		EventID: "owned-event", SessionID: sessionA.ID, Seq: 1, Kind: "assistant_message",
		Payload: json.RawMessage(`{"text":"valid"}`), EmittedAt: time.Now().UTC(),
	}
	foreignEvent := protocol.TranscriptEvent{
		EventID: "foreign-event", SessionID: sessionB.ID, Seq: 1, Kind: "assistant_message",
		Payload: json.RawMessage(`{"text":"must not persist"}`), EmittedAt: time.Now().UTC(),
	}
	sendFrame(protocol.FrameStreamEvent, "mixed-event-batch", []protocol.TranscriptEvent{validEvent, foreignEvent})
	barrierEvent := protocol.TranscriptEvent{
		EventID: "stream-barrier", SessionID: sessionA.ID, Seq: 2, Kind: "assistant_message",
		Payload: json.RawMessage(`{"text":"barrier"}`), EmittedAt: time.Now().UTC(),
	}
	sendFrame(protocol.FrameStreamEvent, "stream-barrier-frame", barrierEvent)
	waitForCachedEvent(t, env, sessionA.ID, "stream-barrier")
	assertCachedEventAbsent(t, env, sessionA.ID, "owned-event")
	assertCachedEventAbsent(t, env, sessionB.ID, "foreign-event")

	syncEntry := protocol.SessionSyncEntry{
		NativeID: "node-a-sync", Engine: protocol.EngineClaudeCode, Title: "Node A sync",
		Status: protocol.StatusIdle, RecentEvents: []protocol.TranscriptEvent{{
			EventID: "sync-foreign-event", SessionID: sessionB.ID, Seq: 7,
			Kind: "assistant_message", Payload: json.RawMessage(`{"text":"sync spoof"}`),
		}},
	}
	sendFrame(protocol.FrameSessionSync, "foreign-session-sync", protocol.SessionSyncPayload{Sessions: []protocol.SessionSyncEntry{syncEntry}})
	barrierEvent.EventID = "sync-barrier"
	barrierEvent.Seq = 3
	sendFrame(protocol.FrameStreamEvent, "sync-barrier-frame", barrierEvent)
	waitForCachedEvent(t, env, sessionA.ID, "sync-barrier")
	assertCachedEventAbsent(t, env, sessionB.ID, "sync-foreign-event")
}

func waitForCommandStatus(t *testing.T, env *testEnv, id, status string) {
	t.Helper()
	deadline := time.Now().Add(3 * time.Second)
	for time.Now().Before(deadline) {
		cmd, err := env.app.Store().GetCommand(context.Background(), id)
		if err == nil && cmd.Status == status {
			return
		}
		time.Sleep(10 * time.Millisecond)
	}
	cmd, err := env.app.Store().GetCommand(context.Background(), id)
	t.Fatalf("command %s did not reach %q: status=%q err=%v", id, status, cmd.Status, err)
}

func waitForCachedEvent(t *testing.T, env *testEnv, sessionID, eventID string) {
	t.Helper()
	deadline := time.Now().Add(3 * time.Second)
	for time.Now().Before(deadline) {
		events, _, err := env.app.Store().ListCachedEvents(context.Background(), sessionID, 0, 0, 100)
		if err == nil {
			for _, event := range events {
				if event.EventID == eventID {
					return
				}
			}
		}
		time.Sleep(10 * time.Millisecond)
	}
	t.Fatalf("event %s for session %s was not cached", eventID, sessionID)
}

func assertCachedEventAbsent(t *testing.T, env *testEnv, sessionID, eventID string) {
	t.Helper()
	events, _, err := env.app.Store().ListCachedEvents(context.Background(), sessionID, 0, 0, 100)
	if err != nil {
		t.Fatalf("ListCachedEvents(%s): %v", sessionID, err)
	}
	for _, event := range events {
		if event.EventID == eventID {
			t.Fatalf("unexpected cached event %s for session %s", eventID, sessionID)
		}
	}
}

func TestNodeQuestionRequiresOwnedSessionAndOriginatingCommand(t *testing.T) {
	env := newTestEnv(t)
	node, _, send, events := setupAdminAndNodeWS(t, env)
	ctx := context.Background()
	for _, id := range []string{"question-a", "question-b"} {
		if _, err := env.app.Store().UpsertSession(ctx, store.SessionRecord{ID: id, NodeID: node, Source: protocol.SourceNativeAgent, Engine: protocol.EngineAGY, Status: protocol.StatusRunning}); err != nil {
			t.Fatal(err)
		}
	}
	cmd, _, err := env.app.Store().CreateOrGetCommand(ctx, store.CommandRecord{NodeID: node, SessionID: "question-b", Action: "session.send", ClientToken: "question-binding-command", Status: "running"})
	if err != nil {
		t.Fatal(err)
	}
	send(protocol.FrameQuestionRequest, "unknown-session", protocol.QuestionRequestPayload{SessionID: "unknown", RequestID: "bad-unknown", Prompt: "invalid"})
	send(protocol.FrameQuestionRequest, "mismatched-command", protocol.QuestionRequestPayload{SessionID: "question-a", CommandID: cmd.ID, RequestID: "bad-command", Prompt: "invalid"})
	send(protocol.FrameQuestionRequest, "valid-barrier", protocol.QuestionRequestPayload{SessionID: "question-a", RequestID: "valid", Prompt: "valid"})
	waitForSSE(t, events, "question.requested", "valid")
	resp, body := doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions/question-a/questions", nil, nil)
	if resp.StatusCode != 200 || strings.Contains(string(body), "bad-command") {
		t.Fatalf("cross-command question accepted: %d %s", resp.StatusCode, body)
	}
	// Native permission answers carry the original turn inside a distinct signed
	// answer command; the browser cannot choose that originating command ID.
	send(protocol.FrameQuestionRequest, "native-bound", protocol.QuestionRequestPayload{SessionID: "question-b", CommandID: cmd.ID, RequestID: "native-q", Prompt: "permission", Delivery: "native_permission", Options: []protocol.QuestionOption{{ID: "a", Label: "Allow"}}})
	waitForSSE(t, events, "question.requested", "native-q")
	resp, body = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/question-b/answer", map[string]any{"request_id": "native-q", "client_token": "native-q-answer", "selected_option_ids": []string{"a"}, "answer": "Allow", "command_id": "browser-spoof"}, nil)
	if resp.StatusCode != 200 {
		t.Fatalf("answer: %d %s", resp.StatusCode, body)
	}
	var receipt struct {
		CommandID string `json:"command_id"`
	}
	if err = json.Unmarshal(body, &receipt); err != nil {
		t.Fatal(err)
	}
	answer, err := env.app.Store().GetCommand(ctx, receipt.CommandID)
	if err != nil {
		t.Fatal(err)
	}
	var args protocol.QuestionAnswerArgs
	if err = json.Unmarshal(answer.Args, &args); err != nil {
		t.Fatal(err)
	}
	if args.CommandID != cmd.ID {
		t.Fatalf("originating command not bound: %+v", args)
	}
}

func TestNativeAGYRuntimeAndMessageRejectAccountRebinding(t *testing.T) {
	env := newTestEnv(t)
	node, _, _, _ := setupAdminAndNodeWS(t, env)
	sess, err := env.app.Store().UpsertSession(context.Background(), store.SessionRecord{ID: "agy-account-pinned", NodeID: node, Engine: protocol.EngineAGY, Source: protocol.SourceNativeAgent, NativeID: "native-pinned", AccountSlot: 2, Status: protocol.StatusIdle, Capabilities: protocol.SessionCapabilities{Send: true}})
	if err != nil {
		t.Fatal(err)
	}
	for _, target := range []struct {
		method, path string
		body         map[string]any
	}{
		{http.MethodPatch, "/runtime", map[string]any{"account_slot": 3}},
		{http.MethodPatch, "/runtime", map[string]any{"account_slot": 0}},
		{http.MethodPost, "/messages", map[string]any{"account_slot": 3, "text": "private body", "client_token": "private-rebind-token"}},
	} {
		resp, body := doJSONReq(t, env.client, target.method, env.srv.URL+"/api/v1/sessions/"+sess.ID+target.path, target.body, nil)
		if resp.StatusCode != 409 || !strings.Contains(string(body), "session_account_pinned") {
			t.Fatalf("rebind accepted: %d %s", resp.StatusCode, body)
		}
		for _, secret := range []string{"private body", "private-rebind-token", "native-pinned"} {
			if strings.Contains(string(body), secret) {
				t.Fatalf("rejection leaked %q: %s", secret, body)
			}
		}
	}
}
