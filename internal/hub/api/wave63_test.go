package api_test

import (
	"bufio"
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/coder/websocket"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

type rawSSEFrame struct {
	ID    string
	Event string
	Data  string
}

func openFilteredSSE(t *testing.T, env *testEnv, query string, lastEventID string) (<-chan rawSSEFrame, context.CancelFunc) {
	t.Helper()
	ctx, cancel := context.WithCancel(context.Background())
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, env.srv.URL+"/api/v1/stream"+query, nil)
	if err != nil {
		cancel()
		t.Fatalf("NewRequest SSE: %v", err)
	}
	if lastEventID != "" {
		req.Header.Set("Last-Event-ID", lastEventID)
	}
	streamClient := &http.Client{Jar: env.client.Jar}
	resp, err := streamClient.Do(req)
	if err != nil {
		cancel()
		t.Fatalf("open SSE: %v", err)
	}
	if resp.StatusCode != http.StatusOK {
		_ = resp.Body.Close()
		cancel()
		t.Fatalf("SSE status=%d", resp.StatusCode)
	}

	ch := make(chan rawSSEFrame, 64)
	go func() {
		defer close(ch)
		defer resp.Body.Close()
		scanner := bufio.NewScanner(resp.Body)
		var cur rawSSEFrame
		var dataLines []string
		for scanner.Scan() {
			line := scanner.Text()
			if line == "" {
				if cur.Event != "" || len(dataLines) > 0 {
					cur.Data = strings.Join(dataLines, "\n")
					select {
					case ch <- cur:
					case <-ctx.Done():
						return
					}
					cur = rawSSEFrame{}
					dataLines = nil
				}
				continue
			}
			if strings.HasPrefix(line, ":") {
				continue
			}
			if strings.HasPrefix(line, "id: ") {
				cur.ID = strings.TrimPrefix(line, "id: ")
			} else if strings.HasPrefix(line, "event: ") {
				cur.Event = strings.TrimPrefix(line, "event: ")
			} else if strings.HasPrefix(line, "data: ") {
				dataLines = append(dataLines, strings.TrimPrefix(line, "data: "))
			}
		}
	}()
	return ch, cancel
}

func sseCursorSequence(cursor string) (uint64, bool) {
	sequence := cursor
	if separator := strings.LastIndexByte(cursor, ':'); separator >= 0 {
		sequence = cursor[separator+1:]
	}
	id, err := strconv.ParseUint(sequence, 10, 64)
	return id, err == nil
}

func TestWave63SSEReplayAndFiltering(t *testing.T) {
	env := newTestEnv(t)
	nodeID, _, sendFrame, _ := setupAdminAndNodeWS(t, env)

	// Open an initial unfiltered stream to capture baseline event IDs.
	baseCh, cancelBase := openFilteredSSE(t, env, "", "")
	defer cancelBase()

	resp, data := doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions", map[string]any{
		"node_id": nodeID,
		"engine":  "codex",
		"project": "fleet",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("create sessA failed: %d %s", resp.StatusCode, data)
	}
	var outA struct {
		Session store.SessionRecord `json:"session"`
	}
	_ = json.Unmarshal(data, &outA)

	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions", map[string]any{
		"node_id": nodeID,
		"engine":  "codex",
		"project": "fleet",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("create sessB failed: %d %s", resp.StatusCode, data)
	}
	var outB struct {
		Session store.SessionRecord `json:"session"`
	}
	_ = json.Unmarshal(data, &outB)

	// Wait until session.updated events are observed on baseCh and record the first event ID.
	var firstSessAID string
	deadline := time.After(4 * time.Second)
	for firstSessAID == "" {
		select {
		case f := <-baseCh:
			if f.ID == "" {
				t.Fatalf("expected non-zero id: on SSE frame %+v", f)
			}
			if f.Event == "session.updated" && strings.Contains(f.Data, outA.Session.ID) {
				firstSessAID = f.ID
			}
		case <-deadline:
			t.Fatal("timed out waiting for baseline session.updated")
		}
	}

	// Emit events on both sessions while filtered client is disconnected.
	sendFrame(protocol.FrameStreamEvent, "ev-a1", protocol.TranscriptEvent{
		EventID:   "replay-a-1",
		SessionID: outA.Session.ID,
		Seq:       1,
		Kind:      "assistant_message",
		Payload:   json.RawMessage(`{"text":"hello A"}`),
		EmittedAt: time.Now().UTC(),
	})
	sendFrame(protocol.FrameStreamEvent, "ev-b1", protocol.TranscriptEvent{
		EventID:   "replay-b-1",
		SessionID: outB.Session.ID,
		Seq:       1,
		Kind:      "assistant_message",
		Payload:   json.RawMessage(`{"text":"hello B"}`),
		EmittedAt: time.Now().UTC(),
	})
	// Wait for ev-b1 on baseCh so both events are definitely in the broker ring buffer.
	deadline = time.After(4 * time.Second)
	for {
		select {
		case f := <-baseCh:
			if f.Event == "session.event" && strings.Contains(f.Data, "replay-b-1") {
				goto ringReady
			}
		case <-deadline:
			t.Fatal("timed out waiting for replay-b-1 on baseCh")
		}
	}

ringReady:
	// Connect with Last-Event-ID header + ?session_id=outA&topics=session.event.
	filteredCh, cancelFiltered := openFilteredSSE(
		t,
		env,
		"?session_id="+outA.Session.ID+"&topics=session.event",
		firstSessAID,
	)
	defer cancelFiltered()

	// Also emit one live event for session A after reconnecting.
	sendFrame(protocol.FrameStreamEvent, "ev-a2", protocol.TranscriptEvent{
		EventID:   "live-a-2",
		SessionID: outA.Session.ID,
		Seq:       2,
		Kind:      "assistant_message",
		Payload:   json.RawMessage(`{"text":"live A"}`),
		EmittedAt: time.Now().UTC(),
	})

	var gotReplayA1, gotLiveA2 bool
	prevID, ok := sseCursorSequence(firstSessAID)
	if !ok {
		t.Fatalf("invalid initial SSE cursor %q", firstSessAID)
	}
	deadline = time.After(4 * time.Second)
	for !(gotReplayA1 && gotLiveA2) {
		select {
		case f := <-filteredCh:
			sequence, ok := sseCursorSequence(f.ID)
			if !ok || sequence <= prevID {
				t.Fatalf("expected strictly increasing SSE sequence > %d, got %q (%+v)", prevID, f.ID, f)
			}
			prevID = sequence
			if f.Event != "session.event" || strings.Contains(f.Data, outB.Session.ID) {
				t.Fatalf("unexpected unfiltered frame delivered: %+v", f)
			}
			if strings.Contains(f.Data, "replay-a-1") {
				gotReplayA1 = true
			}
			if strings.Contains(f.Data, "live-a-2") {
				gotLiveA2 = true
			}
		case <-deadline:
			t.Fatalf("timed out waiting for replay-a-1 (%v) and live-a-2 (%v)", gotReplayA1, gotLiveA2)
		}
	}

	// Verify ?last_event_id= query param fallback also replays properly.
	qCh, cancelQ := openFilteredSSE(t, env, "?session_id="+outA.Session.ID+"&topics=session.event&last_event_id="+url.QueryEscape(firstSessAID), "")
	defer cancelQ()
	select {
	case f := <-qCh:
		sequence, ok := sseCursorSequence(f.ID)
		firstSequence, firstOK := sseCursorSequence(firstSessAID)
		if !ok || !firstOK || sequence <= firstSequence || !strings.Contains(f.Data, "replay-a-1") {
			t.Fatalf("expected query param last_event_id replay of replay-a-1, got %+v", f)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("timed out waiting for ?last_event_id= replay")
	}
}

func TestWave63SSEReplaysCurrentGenerationForStaleCursor(t *testing.T) {
	env := newTestEnv(t)
	_, _, _, _ = setupAdminAndNodeWS(t, env)

	env.app.Broker().Publish("turn.completed", map[string]any{"session_id": "restart-session", "turn_id": "turn-after-restart"})
	env.app.Broker().Publish("turn.completed", map[string]any{"session_id": "restart-session", "turn_id": "turn-after-restart-2"})

	frames, cancel := openFilteredSSE(t, env, "?session_id=restart-session&topics=turn.completed", "500")
	defer cancel()
	for _, turnID := range []string{"turn-after-restart", "turn-after-restart-2"} {
		select {
		case frame := <-frames:
			if frame.Event != "turn.completed" || !strings.Contains(frame.Data, turnID) {
				t.Fatalf("replayed frame = %+v, want turn %q", frame, turnID)
			}
		case <-time.After(2 * time.Second):
			t.Fatalf("timed out waiting for %s from current Hub generation", turnID)
		}
	}
}

func TestWave63ApprovalTrackingRecoveryAndDecision(t *testing.T) {
	env := newTestEnv(t)
	nodeID, wsConn, sendFrame, sseEvents := setupAdminAndNodeWS(t, env)

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	go func() {
		for {
			if _, _, err := wsConn.Read(ctx); err != nil {
				return
			}
		}
	}()

	// Unknown session approvals returns 404.
	resp, _ := doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions/no-such-sess/approvals", nil, nil)
	if resp.StatusCode != http.StatusNotFound {
		t.Fatalf("expected 404 for unknown session approvals, got %d", resp.StatusCode)
	}

	resp, data := doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions", map[string]any{
		"node_id": nodeID,
		"engine":  "claude_code",
		"project": "fleet",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("create session failed: %d %s", resp.StatusCode, data)
	}
	var createOut struct {
		Session store.SessionRecord `json:"session"`
	}
	_ = json.Unmarshal(data, &createOut)
	sessID := createOut.Session.ID

	t1 := time.Now().UTC().Add(-2 * time.Second)
	t2 := time.Now().UTC().Add(-1 * time.Second)
	sendFrame(protocol.FrameApprovalRequest, "ap-2", protocol.ApprovalRequestPayload{
		RequestID: "req-2",
		SessionID: sessID,
		ToolName:  "write_file",
		Summary:   "Write config",
		CreatedAt: t2,
	})
	sendFrame(protocol.FrameApprovalRequest, "ap-1", protocol.ApprovalRequestPayload{
		RequestID: "req-1",
		SessionID: sessID,
		ToolName:  "bash",
		Command:   "curl -H 'Authorization: Bearer secret_abc_123456' https://example.com",
		Summary:   "Fetch API_KEY=verysecret99",
		CreatedAt: t1,
	})
	waitForSSE(t, sseEvents, "approval.requested", "req-2")
	waitForSSE(t, sseEvents, "approval.requested", "req-1")

	// GET /approvals returns both sorted by created_at ascending, with secrets redacted.
	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions/"+sessID+"/approvals", nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("GET approvals failed: %d %s", resp.StatusCode, data)
	}
	var listOut struct {
		Approvals []protocol.ApprovalRequestPayload `json:"approvals"`
	}
	if err := json.Unmarshal(data, &listOut); err != nil {
		t.Fatalf("unmarshal approvals: %v", err)
	}
	if len(listOut.Approvals) != 2 || listOut.Approvals[0].RequestID != "req-1" || listOut.Approvals[1].RequestID != "req-2" {
		t.Fatalf("unexpected approval order/count: %+v", listOut.Approvals)
	}
	if strings.Contains(listOut.Approvals[0].Command, "secret_abc_123456") || strings.Contains(listOut.Approvals[0].Summary, "verysecret99") {
		t.Fatalf("expected approval command/summary redacted, got %+v", listOut.Approvals[0])
	}

	// Approve req-1 -> 1 remaining -> session stays waiting_approval.
	resp, _ = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/"+sessID+"/approve", map[string]any{
		"request_id": "req-1",
		"approved":   true,
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("approve req-1 failed: %d", resp.StatusCode)
	}
	waitForSSE(t, sseEvents, "approval.decided", "req-1")

	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions/"+sessID, nil, nil)
	var sessOut struct {
		Session store.SessionRecord `json:"session"`
	}
	_ = json.Unmarshal(data, &sessOut)
	if sessOut.Session.Status != protocol.StatusWaitingApproval {
		t.Fatalf("expected waiting_approval while req-2 still pending, got %s", sessOut.Session.Status)
	}

	// Approve req-2 using decision="approve" -> 0 remaining -> session transitions back to running.
	resp, _ = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/"+sessID+"/approve", map[string]any{
		"request_id": "req-2",
		"decision":   "approve",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("approve req-2 failed: %d", resp.StatusCode)
	}
	waitForSSE(t, sseEvents, "approval.decided", "req-2")
	waitForSSE(t, sseEvents, "session.updated", `"status":"running"`)

	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions/"+sessID+"/approvals", nil, nil)
	_ = json.Unmarshal(data, &listOut)
	if len(listOut.Approvals) != 0 {
		t.Fatalf("expected 0 pending approvals after deciding all, got %+v", listOut.Approvals)
	}

	// Stale approvals cleared on FrameTurnResult and on handleStopSession.
	sendFrame(protocol.FrameApprovalRequest, "ap-stale", protocol.ApprovalRequestPayload{
		RequestID: "req-stale",
		SessionID: sessID,
		ToolName:  "bash",
	})
	waitForSSE(t, sseEvents, "approval.requested", "req-stale")

	sendFrame(protocol.FrameTurnResult, "turn-clear", protocol.TurnDiffPayload{
		TurnID:    "turn-clear-1",
		SessionID: sessID,
		TurnIndex: 1,
		Status:    "completed",
		CreatedAt: time.Now().UTC(),
	})
	waitForSSE(t, sseEvents, "turn.completed", "turn-clear-1")

	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions/"+sessID+"/approvals", nil, nil)
	_ = json.Unmarshal(data, &listOut)
	if len(listOut.Approvals) != 0 {
		t.Fatalf("expected stale approvals cleared on FrameTurnResult, got %+v", listOut.Approvals)
	}

	sendFrame(protocol.FrameApprovalRequest, "ap-stop", protocol.ApprovalRequestPayload{
		RequestID: "req-stop",
		SessionID: sessID,
		ToolName:  "bash",
	})
	waitForSSE(t, sseEvents, "approval.requested", "req-stop")

	resp, _ = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/"+sessID+"/stop", map[string]any{}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("stop session failed: %d", resp.StatusCode)
	}
	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions/"+sessID+"/approvals", nil, nil)
	_ = json.Unmarshal(data, &listOut)
	if len(listOut.Approvals) != 0 {
		t.Fatalf("expected stale approvals cleared on stop, got %+v", listOut.Approvals)
	}
}

func TestWave63NodeFSAndSessionFilesRPCProxy(t *testing.T) {
	env := newTestEnv(t)
	nodeID, wsConn, _, _ := setupAdminAndNodeWS(t, env)

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	var lastListReq protocol.FSListDirRequest
	var lastSearchReq protocol.FSSearchFilesRequest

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
			rpcReq, err := protocol.DecodePayload[protocol.RPCRequest](frame)
			if err != nil {
				continue
			}
			switch rpcReq.Method {
			case "fs.list_dir":
				_ = json.Unmarshal(rpcReq.Params, &lastListReq)
				if lastListReq.Path == "/bad" {
					rf, _ := protocol.NewFrame(protocol.FrameRPCResponse, frame.ID, protocol.RPCResponse{
						OK:    false,
						Error: "directory not found",
					})
					b, _ := protocol.EncodeFrame(rf)
					_ = wsConn.Write(ctx, websocket.MessageText, b)
					continue
				}
				rf, _ := protocol.NewFrame(protocol.FrameRPCResponse, frame.ID, protocol.RPCResponse{
					OK: true,
					Result: mustJSON(protocol.FSListDirResponse{
						Path:   lastListReq.Path,
						Parent: "/",
						Roots:  []protocol.FSRoot{{Name: "root", Path: "/", Kind: "root"}},
						Entries: []protocol.FSEntry{
							{Name: "repo", Path: "/workspace/repo", IsDir: true},
						},
					}),
				})
				b, _ := protocol.EncodeFrame(rf)
				_ = wsConn.Write(ctx, websocket.MessageText, b)

			case "fs.search_files":
				_ = json.Unmarshal(rpcReq.Params, &lastSearchReq)
				if lastSearchReq.Query == "bad" {
					rf, _ := protocol.NewFrame(protocol.FrameRPCResponse, frame.ID, protocol.RPCResponse{
						OK: false, Error: "failed to read /Users/private/secret-project with token " + "sk-" + "proj-abcdefghijklmnopqr",
					})
					b, _ := protocol.EncodeFrame(rf)
					_ = wsConn.Write(ctx, websocket.MessageText, b)
					continue
				}
				rf, _ := protocol.NewFrame(protocol.FrameRPCResponse, frame.ID, protocol.RPCResponse{
					OK: true,
					Result: mustJSON(protocol.FSSearchFilesResponse{
						WorkDir: lastSearchReq.WorkDir,
						Files:   []string{"cmd/main.go", "internal/hub/api/server.go"},
					}),
				})
				b, _ := protocol.EncodeFrame(rf)
				_ = wsConn.Write(ctx, websocket.MessageText, b)
			}
		}
	}()

	// 1. GET /nodes/{id}/fs proxies params with clamping (limit 999 -> 300).
	resp, data := doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/nodes/"+nodeID+"/fs?path=/workspace&include_files=1&limit=999", nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("GET /nodes/{id}/fs failed: %d %s", resp.StatusCode, data)
	}
	if lastListReq.Path != "/workspace" || !lastListReq.IncludeFiles || lastListReq.Limit != 300 {
		t.Fatalf("unexpected fs.list_dir RPC params: %+v", lastListReq)
	}
	var fsOut protocol.FSListDirResponse
	_ = json.Unmarshal(data, &fsOut)
	if len(fsOut.Entries) != 1 || fsOut.Entries[0].Name != "repo" {
		t.Fatalf("unexpected FSListDirResponse: %+v", fsOut)
	}

	// RPC error (!OK) -> 400.
	resp, _ = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/nodes/"+nodeID+"/fs?path=/bad", nil, nil)
	if resp.StatusCode != http.StatusBadRequest {
		t.Fatalf("expected 400 on !resp.OK, got %d", resp.StatusCode)
	}

	// 2. Session with empty WorkDir returns empty files without RPC.
	emptySess, err := env.app.Store().UpsertSession(ctx, store.SessionRecord{
		ID:     "sess-empty-workdir",
		NodeID: nodeID,
		Source: protocol.SourceNativeAgent,
		Engine: protocol.EngineCodex,
		Title:  "Empty WorkDir",
		Status: protocol.StatusIdle,
	})
	if err != nil {
		t.Fatalf("UpsertSession empty: %v", err)
	}
	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions/"+emptySess.ID+"/files?q=main", nil, nil)
	if resp.StatusCode != http.StatusOK || !strings.Contains(string(data), `"files":[]`) {
		t.Fatalf("expected empty files response for empty work_dir, got %d %s", resp.StatusCode, data)
	}

	// 3. Session with WorkDir calls fs.search_files with clamped limit (250 -> 100).
	workSess, err := env.app.Store().UpsertSession(ctx, store.SessionRecord{
		ID:      "sess-with-workdir",
		NodeID:  nodeID,
		Source:  protocol.SourceNativeAgent,
		Engine:  protocol.EngineCodex,
		WorkDir: "/workspace/repo",
		Title:   "With WorkDir",
		Status:  protocol.StatusIdle,
	})
	if err != nil {
		t.Fatalf("UpsertSession work: %v", err)
	}
	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions/"+workSess.ID+"/files?q=main&limit=250", nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("GET /sessions/{id}/files failed: %d %s", resp.StatusCode, data)
	}
	if lastSearchReq.WorkDir != "/workspace/repo" || lastSearchReq.Query != "main" || lastSearchReq.Limit != 100 {
		t.Fatalf("unexpected fs.search_files RPC params: %+v", lastSearchReq)
	}
	if !strings.Contains(string(data), "cmd/main.go") {
		t.Fatalf("expected search files output, got %s", data)
	}
	if strings.Contains(string(data), `"work_dir"`) || strings.Contains(string(data), "/workspace/repo") {
		t.Fatalf("session file-search response exposed node root: %s", data)
	}
	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions/"+workSess.ID+"/files?q=bad", nil, nil)
	if resp.StatusCode != http.StatusBadGateway || strings.Contains(string(data), "/Users/private/secret-project") || strings.Contains(string(data), "sk-"+"proj-abcdefghijklmnopqr") {
		t.Fatalf("session file-search error was not fixed and redacted: status=%d body=%s", resp.StatusCode, data)
	}

	// 4. Offline node returns 503 node_offline.
	_ = wsConn.Close(websocket.StatusNormalClosure, "bye")
	deadline := time.Now().Add(2 * time.Second)
	for time.Now().Before(deadline) {
		resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/nodes/"+nodeID+"/fs", nil, nil)
		if resp.StatusCode == http.StatusServiceUnavailable {
			break
		}
		time.Sleep(25 * time.Millisecond)
	}
	if resp.StatusCode != http.StatusServiceUnavailable || !strings.Contains(string(data), "node_offline") {
		t.Fatalf("expected 503 node_offline after disconnect, got %d %s", resp.StatusCode, data)
	}
	resp, _ = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions/"+workSess.ID+"/files?q=main", nil, nil)
	if resp.StatusCode != http.StatusServiceUnavailable {
		t.Fatalf("expected 503 for offline session files search, got %d", resp.StatusCode)
	}
}

func TestWave63WorkflowStepLogsLiveAndGET(t *testing.T) {
	env := newTestEnv(t)
	nodeID, _, sendFrame, _ := setupAdminAndNodeWS(t, env)

	// 404 for unknown workflow job.
	resp, _ := doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/workflows/missing-job/logs", nil, nil)
	if resp.StatusCode != http.StatusNotFound {
		t.Fatalf("expected 404 for missing workflow logs, got %d", resp.StatusCode)
	}

	resp, data := doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/workflows", map[string]any{
		"title":   "Live Log Job",
		"kind":    "task",
		"node_id": nodeID,
		"engine":  "codex",
		"prompt":  "build project",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("create workflow failed: %d %s", resp.StatusCode, data)
	}
	var wfOut struct {
		Job   store.JobRecord       `json:"job"`
		Steps []store.JobStepRecord `json:"steps"`
	}
	_ = json.Unmarshal(data, &wfOut)

	// Subscribe to SSE filtered by job_id & topic workflow.step_log.
	sseCh, cancelSSE := openFilteredSSE(t, env, "?job_id="+wfOut.Job.ID+"&topics=workflow.step_log", "")
	defer cancelSSE()

	sendFrame(protocol.FrameWorkflowStepLog, "wf-log-1", protocol.WorkflowStepLogPayload{
		JobID:   wfOut.Job.ID,
		StepID:  wfOut.Steps[0].ID,
		StepKey: wfOut.Steps[0].StepKey,
		Seq:     1,
		Stream:  "stdout",
		Text:    "Running tests with token=sk-proj-secretkey1234567890abcd",
	})

	select {
	case f := <-sseCh:
		if f.Event != "workflow.step_log" || !strings.Contains(f.Data, wfOut.Job.ID) {
			t.Fatalf("unexpected workflow SSE frame: %+v", f)
		}
		if strings.Contains(f.Data, "secretkey1234567890abcd") || !strings.Contains(f.Data, "[REDACTED]") {
			t.Fatalf("expected secret redacted in workflow.step_log SSE: %s", f.Data)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("timed out waiting for workflow.step_log SSE")
	}

	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/workflows/"+wfOut.Job.ID+"/logs", nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("GET /workflows/{id}/logs failed: %d %s", resp.StatusCode, data)
	}
	var logsOut struct {
		JobID string                            `json:"job_id"`
		Logs  []protocol.WorkflowStepLogPayload `json:"logs"`
	}
	if err := json.Unmarshal(data, &logsOut); err != nil {
		t.Fatalf("unmarshal workflow logs: %v", err)
	}
	if logsOut.JobID != wfOut.Job.ID || len(logsOut.Logs) != 1 || logsOut.Logs[0].Seq != 1 {
		t.Fatalf("unexpected workflow logs output: %+v", logsOut)
	}
	if strings.Contains(logsOut.Logs[0].Text, "secretkey1234567890abcd") {
		t.Fatalf("expected secret redacted in GET /logs: %+v", logsOut.Logs[0])
	}
}

func TestWave63MuseHistoryHTTPHandler(t *testing.T) {
	env := newTestEnv(t)
	env.app.Muse().SetAllowPrivateForTest(true)

	resp, _ := doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/auth/setup", map[string]string{
		"username": "admin",
		"password": "password123",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("setup failed: %d", resp.StatusCode)
	}

	mux := http.NewServeMux()
	mux.HandleFunc("/chat/history", func(w http.ResponseWriter, r *http.Request) {
		q := r.URL.Query()
		if q.Get("session_id") != "muse-s1" || q.Get("before_seq") != "50" || q.Get("limit") != "25" {
			http.Error(w, "unexpected query", http.StatusBadRequest)
			return
		}
		_ = json.NewEncoder(w).Encode(map[string]any{
			"ok": true,
			"result": map[string]any{
				"chat_events": []any{
					map[string]any{
						"seq":        float64(42),
						"role":       "assistant",
						"text":       "Muse reply with API_KEY=topsecret12345",
						"created_at": "2026-12-07T10:00:00Z",
					},
				},
				"has_more":        true,
				"next_before_seq": float64(42),
			},
		})
	})
	ts := httptest.NewServer(mux)
	defer ts.Close()

	resp, data := doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/muse/accounts", map[string]any{
		"name":     "muse-hist",
		"cookie":   "hatch_sess=cookie-1",
		"base_url": ts.URL,
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("create muse account failed: %d %s", resp.StatusCode, data)
	}
	var accOut struct {
		Account struct {
			ID string `json:"id"`
		} `json:"account"`
	}
	_ = json.Unmarshal(data, &accOut)

	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/muse/accounts/"+accOut.Account.ID+"/sessions/muse-s1/messages?before_seq=50&limit=25", nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("GET muse messages failed: %d %s", resp.StatusCode, data)
	}
	if strings.Contains(string(data), "topsecret12345") || !strings.Contains(string(data), "[REDACTED]") {
		t.Fatalf("expected secret redacted in muse history response: %s", data)
	}
	if !strings.Contains(string(data), `"has_more":true`) || !strings.Contains(string(data), `"before_seq":42`) {
		t.Fatalf("unexpected muse history pagination JSON: %s", data)
	}
}
