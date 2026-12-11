package api_test

import (
	"context"
	"database/sql"
	"encoding/json"
	"net/http"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/coder/websocket"
	_ "modernc.org/sqlite"

	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestConcurrentSessionMessageHTTPReplayCreatesOneCommandAndEvent(t *testing.T) {
	env := newTestEnv(t)
	nodeID, _, _, _ := setupAdminAndNodeWS(t, env)
	sess, err := env.app.Store().UpsertSession(context.Background(), store.SessionRecord{ID: "parallel-message-session", NodeID: nodeID, Source: protocol.SourceNativeAgent, Engine: protocol.EngineClaudeCode, NativeID: "parallel-native", Title: "Parallel", Status: protocol.StatusIdle})
	if err != nil {
		t.Fatal(err)
	}
	url := env.srv.URL + "/api/v1/sessions/" + sess.ID + "/messages"
	request := map[string]string{"text": "one parallel user turn", "client_token": "parallel-http-token"}
	const attempts = 12
	type result struct {
		status int
		body   []byte
		err    error
	}
	results := make([]result, attempts)
	var wg sync.WaitGroup
	for i := range attempts {
		wg.Add(1)
		go func(i int) {
			defer wg.Done()
			resp, body := doJSONReq(t, env.client, http.MethodPost, url, request, nil)
			results[i] = result{status: resp.StatusCode, body: body}
		}(i)
	}
	wg.Wait()
	var operationID, commandID string
	for i, r := range results {
		if r.err != nil || r.status != http.StatusOK {
			t.Fatalf("parallel response %d status=%d err=%v body=%s", i, r.status, r.err, r.body)
		}
		var receipt struct {
			OperationID string `json:"operation_id"`
			CommandID   string `json:"command_id"`
		}
		if err := json.Unmarshal(r.body, &receipt); err != nil {
			t.Fatal(err)
		}
		if i == 0 {
			operationID, commandID = receipt.OperationID, receipt.CommandID
		}
		if receipt.OperationID != operationID || receipt.CommandID != commandID {
			t.Fatalf("parallel request returned another receipt: %s", r.body)
		}
	}
	if operationID == "" || commandID == "" {
		t.Fatalf("missing operation/command IDs: operation=%q command=%q", operationID, commandID)
	}
	events, _, err := env.app.Store().ListCachedEvents(context.Background(), sess.ID, 0, 0, 10)
	if err != nil {
		t.Fatal(err)
	}
	var userEvents int
	for _, event := range events {
		if event.EventID == "session-op:"+operationID {
			userEvents++
		}
	}
	if userEvents != 1 {
		t.Fatalf("visible user event count=%d events=%+v", userEvents, events)
	}
	snapshot := filepath.Join(t.TempDir(), "parallel-core.db")
	if err := env.app.Store().SnapshotCoreDB(snapshot); err != nil {
		t.Fatal(err)
	}
	db, err := sql.Open("sqlite", "file:"+snapshot)
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	var commandCount int
	if err := db.QueryRow(`SELECT COUNT(*) FROM commands WHERE action='session.send' AND session_id=?`, sess.ID).Scan(&commandCount); err != nil {
		t.Fatal(err)
	}
	if commandCount != 1 {
		t.Fatalf("concurrent HTTP replay created %d commands", commandCount)
	}
}

func TestQueuedSessionMessageDispatchesOnceAfterOwningNodeReconnects(t *testing.T) {
	env := newTestEnv(t)
	nodeID, oldConn, _, _ := setupAdminAndNodeWS(t, env)
	sess, err := env.app.Store().UpsertSession(context.Background(), store.SessionRecord{ID: "reconnect-message-session", NodeID: nodeID, Source: protocol.SourceNativeAgent, Engine: protocol.EngineClaudeCode, NativeID: "reconnect-native", Title: "Reconnect", Status: protocol.StatusIdle})
	if err != nil {
		t.Fatal(err)
	}
	// The WebSocket handler persists the node's online status after the
	// handshake returns. Synchronize on both durable and in-memory liveness
	// before closing the connection so this test cannot mistake the freshly
	// enrolled node's initial offline status for a completed disconnect.
	deadline := time.Now().Add(4 * time.Second)
	for time.Now().Before(deadline) {
		node, getErr := env.app.Store().GetNode(context.Background(), nodeID)
		if getErr == nil && node.Status == "online" && env.app.NodeHub().IsOnline(nodeID) {
			break
		}
		time.Sleep(10 * time.Millisecond)
	}
	node, err := env.app.Store().GetNode(context.Background(), nodeID)
	if err != nil || node.Status != "online" || !env.app.NodeHub().IsOnline(nodeID) {
		t.Fatalf("node did not become online before disconnect: node=%+v err=%v hub_online=%t", node, err, env.app.NodeHub().IsOnline(nodeID))
	}
	_ = oldConn.CloseNow()
	deadline = time.Now().Add(4 * time.Second)
	for time.Now().Before(deadline) {
		node, err := env.app.Store().GetNode(context.Background(), nodeID)
		if err == nil && node.Status == "offline" && !env.app.NodeHub().IsOnline(nodeID) {
			break
		}
		time.Sleep(10 * time.Millisecond)
	}
	node, err = env.app.Store().GetNode(context.Background(), nodeID)
	if err != nil || node.Status != "offline" || env.app.NodeHub().IsOnline(nodeID) {
		t.Fatalf("node did not become offline before message: node=%+v err=%v hub_online=%t", node, err, env.app.NodeHub().IsOnline(nodeID))
	}
	postURL := env.srv.URL + "/api/v1/sessions/" + sess.ID + "/messages"
	resp, body := doJSONReq(t, env.client, http.MethodPost, postURL, map[string]string{"text": "send after reconnect", "client_token": "node-reconnect-token"}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("offline acceptance status=%d body=%s", resp.StatusCode, body)
	}
	var receipt struct {
		CommandID    string `json:"command_id"`
		ReceiptState string `json:"receipt_state"`
	}
	if err := json.Unmarshal(body, &receipt); err != nil {
		t.Fatal(err)
	}
	if receipt.CommandID == "" || receipt.ReceiptState != "queued" {
		t.Fatalf("offline receipt=%s", body)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	wsURL := "ws" + strings.TrimPrefix(env.srv.URL, "http") + "/api/v1/node/ws"
	conn, _, err := websocket.Dial(ctx, wsURL, &websocket.DialOptions{HTTPHeader: nodeSignedHeaders(t, env.nodePriv, nodeID)})
	if err != nil {
		t.Fatalf("reconnect websocket: %v", err)
	}
	t.Cleanup(func() { _ = conn.CloseNow() })
	hello, _ := protocol.NewFrame(protocol.FrameHello, "reconnect-hello", protocol.HelloPayload{NodeID: nodeID})
	helloJSON, _ := protocol.EncodeFrame(hello)
	if err := conn.Write(ctx, websocket.MessageText, helloJSON); err != nil {
		t.Fatalf("send reconnect hello: %v", err)
	}
	_, raw, err := conn.Read(ctx)
	if err != nil {
		t.Fatalf("read reconnect command: %v", err)
	}
	frame, err := protocol.DecodeFrame(raw)
	if err != nil {
		t.Fatal(err)
	}
	if frame.Type != protocol.FrameCommand {
		t.Fatalf("reconnect frame type=%s", frame.Type)
	}
	signed, err := protocol.DecodePayload[protocol.SignedCommand](frame)
	if err != nil {
		t.Fatal(err)
	}
	if signed.Payload.CommandID != receipt.CommandID || signed.Payload.Action != "session.send" {
		t.Fatalf("reconnect dispatched wrong command: %+v", signed.Payload)
	}
	if err := protocol.VerifyCommand(env.hubPubKey, signed, time.Now().UTC(), protocol.NewNonceCache(protocol.DefaultNonceTTL, protocol.DefaultMaxNonces)); err != nil {
		t.Fatalf("verify reconnect command: %v", err)
	}
	ack, _ := protocol.NewFrame(protocol.FrameCommandAck, frame.ID, protocol.CommandAck{CommandID: receipt.CommandID, Status: "accepted", At: time.Now().UTC()})
	encoded, _ := protocol.EncodeFrame(ack)
	if err := conn.Write(ctx, websocket.MessageText, encoded); err != nil {
		t.Fatalf("send command ACK: %v", err)
	}
	deadline = time.Now().Add(2 * time.Second)
	for time.Now().Before(deadline) {
		command, err := env.app.Store().GetCommand(context.Background(), receipt.CommandID)
		current, sessionErr := env.app.Store().GetSession(context.Background(), sess.ID)
		if err == nil && command.Status == "running" && sessionErr == nil && current.Status == protocol.StatusRunning {
			return
		}
		time.Sleep(10 * time.Millisecond)
	}
	command, err := env.app.Store().GetCommand(context.Background(), receipt.CommandID)
	t.Fatalf("reconnected command did not reach running state: command=%+v err=%v", command, err)
}

func TestSessionMessageResponseLossReplayAndConflictArePrivate(t *testing.T) {
	env := newTestEnv(t)
	nodeID, _, _, _ := setupAdminAndNodeWS(t, env)
	sess, err := env.app.Store().UpsertSession(context.Background(), store.SessionRecord{
		ID: "durable-message-session", NodeID: nodeID, Source: protocol.SourceNativeAgent,
		Engine: protocol.EngineClaudeCode, NativeID: "native-durable-session", Title: "Durable message",
		Status: protocol.StatusIdle, Capabilities: protocol.SessionCapabilities{Send: true, Queue: true},
	})
	if err != nil {
		t.Fatalf("UpsertSession: %v", err)
	}
	token := "response-lost-token-01"
	request := map[string]string{"text": "private prompt sentinel", "client_token": token}
	url := env.srv.URL + "/api/v1/sessions/" + sess.ID + "/messages"

	// The first response is deliberately discarded, simulating a connection loss
	// after the durable transaction committed.
	firstResp, firstBody := doJSONReq(t, env.client, http.MethodPost, url, request, nil)
	if firstResp.StatusCode != http.StatusOK {
		t.Fatalf("first POST status=%d body=%s", firstResp.StatusCode, firstBody)
	}
	replayResp, replayBody := doJSONReq(t, env.client, http.MethodPost, url, request, nil)
	if replayResp.StatusCode != http.StatusOK {
		t.Fatalf("replay POST status=%d body=%s", replayResp.StatusCode, replayBody)
	}
	var first, replay struct {
		Status       string `json:"status"`
		OperationID  string `json:"operation_id"`
		ReceiptState string `json:"receipt_state"`
		CommandID    string `json:"command_id"`
	}
	if err := json.Unmarshal(firstBody, &first); err != nil {
		t.Fatalf("decode first receipt: %v", err)
	}
	if err := json.Unmarshal(replayBody, &replay); err != nil {
		t.Fatalf("decode replay receipt: %v", err)
	}
	if first.OperationID == "" || first.OperationID != replay.OperationID || first.CommandID == "" || first.CommandID != replay.CommandID {
		t.Fatalf("response-loss recovery did not restore the original IDs: first=%s replay=%s", firstBody, replayBody)
	}
	if replay.ReceiptState != "queued" && replay.ReceiptState != "dispatched" && replay.ReceiptState != "running" {
		t.Fatalf("replay returned unexpected current receipt state: %s", replayBody)
	}
	snapshotPath := t.TempDir() + "/fleet-snapshot.db"
	if err := env.app.Store().SnapshotCoreDB(snapshotPath); err != nil {
		t.Fatalf("snapshot core DB: %v", err)
	}
	db, err := sql.Open("sqlite", "file:"+snapshotPath)
	if err != nil {
		t.Fatalf("open snapshot: %v", err)
	}
	defer db.Close()
	var commandCount int
	if err := db.QueryRowContext(context.Background(), `SELECT COUNT(*) FROM commands WHERE action = 'session.send' AND session_id = ?`, sess.ID).Scan(&commandCount); err != nil {
		t.Fatalf("count commands: %v", err)
	}
	if commandCount != 1 {
		t.Fatalf("response-loss retry created %d commands, want 1", commandCount)
	}
	var rawCommandToken string
	if err := db.QueryRowContext(context.Background(), `SELECT client_token FROM commands WHERE id = ?`, first.CommandID).Scan(&rawCommandToken); err != nil {
		t.Fatalf("read internal command token: %v", err)
	}
	if rawCommandToken == token || !strings.HasPrefix(rawCommandToken, "session-op:") {
		t.Fatalf("browser token was persisted on command row: %q", rawCommandToken)
	}

	conflictResp, conflictBody := doJSONReq(t, env.client, http.MethodPost, url, map[string]string{
		"text": "different private body sentinel", "client_token": token,
	}, nil)
	if conflictResp.StatusCode != http.StatusConflict || !strings.Contains(string(conflictBody), "idempotency_conflict") {
		t.Fatalf("changed body response status=%d body=%s", conflictResp.StatusCode, conflictBody)
	}
	for _, secret := range []string{"private prompt sentinel", "different private body sentinel", token, first.CommandID, first.OperationID} {
		if secret != "" && strings.Contains(string(conflictBody), secret) {
			t.Errorf("conflict response leaked %q: %s", secret, conflictBody)
		}
	}

	invalidTokenResp, invalidTokenBody := doJSONReq(t, env.client, http.MethodPost, url, map[string]string{
		"text": "hello", "client_token": "bad token",
	}, nil)
	if invalidTokenResp.StatusCode != http.StatusBadRequest || !strings.Contains(string(invalidTokenBody), "invalid_client_token") {
		t.Fatalf("invalid token response status=%d body=%s", invalidTokenResp.StatusCode, invalidTokenBody)
	}

	largeText := strings.Repeat("x", 256*1024+1)
	largeResp, largeBody := doJSONReq(t, env.client, http.MethodPost, url, map[string]string{
		"text": largeText, "client_token": "large-body-token",
	}, nil)
	if largeResp.StatusCode != http.StatusRequestEntityTooLarge || !strings.Contains(string(largeBody), "payload_too_large") {
		t.Fatalf("oversized text response status=%d body=%s", largeResp.StatusCode, largeBody)
	}
}

func TestAcceptedSessionMessageRepairsFailedTranscriptProjectionOnReplay(t *testing.T) {
	env := newTestEnv(t)
	nodeID, _, _, _ := setupAdminAndNodeWS(t, env)
	sess, err := env.app.Store().UpsertSession(context.Background(), store.SessionRecord{
		ID: "projection-repair-session", NodeID: nodeID, Source: protocol.SourceNativeAgent,
		Engine: protocol.EngineClaudeCode, NativeID: "native-projection-session", Title: "Projection recovery",
		Status: protocol.StatusIdle, Capabilities: protocol.SessionCapabilities{Send: true},
	})
	if err != nil {
		t.Fatalf("UpsertSession: %v", err)
	}
	cachePath := filepath.Join(env.dataDir, "transcript_cache.db")
	cacheDB, err := sql.Open("sqlite", "file:"+cachePath)
	if err != nil {
		t.Fatalf("open cache DB: %v", err)
	}
	if _, err := cacheDB.Exec(`CREATE TRIGGER reject_cached_event BEFORE INSERT ON cached_events BEGIN SELECT RAISE(ABORT, 'injected cache failure'); END`); err != nil {
		_ = cacheDB.Close()
		t.Fatalf("install cache failure trigger: %v", err)
	}
	if err := cacheDB.Close(); err != nil {
		t.Fatalf("close cache DB: %v", err)
	}
	token := "projection-repair-token"
	url := env.srv.URL + "/api/v1/sessions/" + sess.ID + "/messages"
	firstResp, firstBody := doJSONReq(t, env.client, http.MethodPost, url, map[string]string{
		"text": "project me once", "client_token": token,
	}, nil)
	if firstResp.StatusCode != http.StatusOK {
		t.Fatalf("accept despite cache failure status=%d body=%s", firstResp.StatusCode, firstBody)
	}
	var first struct {
		OperationID string `json:"operation_id"`
	}
	if err := json.Unmarshal(firstBody, &first); err != nil || first.OperationID == "" {
		t.Fatalf("missing accepted operation id: body=%s err=%v", firstBody, err)
	}

	snapshotPath := filepath.Join(t.TempDir(), "projection-failure-snapshot.db")
	if err := env.app.Store().SnapshotCoreDB(snapshotPath); err != nil {
		t.Fatalf("snapshot pending projection: %v", err)
	}
	snapshotDB, err := sql.Open("sqlite", "file:"+snapshotPath)
	if err != nil {
		t.Fatalf("open pending projection snapshot: %v", err)
	}
	var pending int
	if err := snapshotDB.QueryRow(`SELECT projection_pending FROM session_message_operations WHERE operation_id = ?`, first.OperationID).Scan(&pending); err != nil {
		_ = snapshotDB.Close()
		t.Fatalf("read pending projection marker: %v", err)
	}
	_ = snapshotDB.Close()
	if pending != 1 {
		t.Fatalf("cache failure lost pending projection marker: %d", pending)
	}

	cacheDB, err = sql.Open("sqlite", "file:"+cachePath)
	if err != nil {
		t.Fatalf("reopen cache DB: %v", err)
	}
	if _, err := cacheDB.Exec(`DROP TRIGGER reject_cached_event`); err != nil {
		_ = cacheDB.Close()
		t.Fatalf("remove cache failure trigger: %v", err)
	}
	_ = cacheDB.Close()
	replayResp, replayBody := doJSONReq(t, env.client, http.MethodPost, url, map[string]string{
		"text": "project me once", "client_token": token,
	}, nil)
	if replayResp.StatusCode != http.StatusOK || !strings.Contains(string(replayBody), first.OperationID) {
		t.Fatalf("replay failed to recover accepted operation status=%d body=%s", replayResp.StatusCode, replayBody)
	}
	events, _, err := env.app.Store().ListCachedEvents(context.Background(), sess.ID, 0, 0, 20)
	if err != nil {
		t.Fatalf("list projected events: %v", err)
	}
	count := 0
	for _, event := range events {
		if event.EventID == "session-op:"+first.OperationID {
			count++
		}
	}
	if count != 1 {
		t.Fatalf("stable operation projection count=%d events=%+v", count, events)
	}
}
