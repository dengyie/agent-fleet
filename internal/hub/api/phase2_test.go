package api_test

import (
	"bufio"
	"bytes"
	"context"
	"crypto/ed25519"
	"encoding/json"
	"fmt"
	"io"
	"mime/multipart"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/coder/websocket"
	"github.com/dengyie/agent-fleet/internal/hub/artifacts"
	"github.com/dengyie/agent-fleet/internal/hub/assistant"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/hub/workflow"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

func setupAuthenticatedAdmin(t *testing.T, env *testEnv) {
	t.Helper()
	resp, data := doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/auth/setup", map[string]string{
		"username": "admin",
		"password": "phase2-password-123",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("auth setup failed: status=%d body=%s", resp.StatusCode, data)
	}
}

func enrollAndConnectWSNode(t *testing.T, env *testEnv, nodeName string) (string, ed25519.PrivateKey, *websocket.Conn, context.CancelFunc) {
	t.Helper()
	resp, data := doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/nodes/enroll-token", map[string]string{
		"label": nodeName,
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("create enroll token: status=%d body=%s", resp.StatusCode, data)
	}
	var tokOut struct {
		Token string `json:"token"`
	}
	if err := json.Unmarshal(data, &tokOut); err != nil {
		t.Fatalf("unmarshal enroll token: %v", err)
	}

	nodePub, nodePriv, err := protocol.GenerateKeyPair()
	if err != nil {
		t.Fatalf("GenerateKeyPair: %v", err)
	}
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/nodes/enroll", protocol.EnrollRequest{
		Token:     tokOut.Token,
		NodeName:  nodeName,
		PublicKey: protocol.EncodePublicKey(nodePub),
		OS:        "linux",
		Arch:      "amd64",
		Projects:  []string{"agent-fleet"},
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("enroll node: status=%d body=%s", resp.StatusCode, data)
	}
	var enrollOut protocol.EnrollResponse
	if err := json.Unmarshal(data, &enrollOut); err != nil {
		t.Fatalf("unmarshal enroll response: %v", err)
	}

	wsURL := "ws" + strings.TrimPrefix(env.srv.URL, "http") + "/api/v1/node/ws"
	ctx, cancel := context.WithCancel(context.Background())
	conn, _, err := websocket.Dial(ctx, wsURL, &websocket.DialOptions{
		HTTPHeader: nodeSignedHeaders(t, nodePriv, enrollOut.NodeID),
	})
	if err != nil {
		cancel()
		t.Fatalf("dial node ws: %v", err)
	}

	helloFrame, err := protocol.NewFrame(protocol.FrameHello, "hello-1", protocol.HelloPayload{
		NodeID:   enrollOut.NodeID,
		NodeName: nodeName,
		Telemetry: protocol.NodeTelemetry{
			OS:       "linux",
			Arch:     "amd64",
			Hostname: nodeName + ".local",
			Projects: []string{"agent-fleet"},
		},
	})
	if err != nil {
		cancel()
		_ = conn.CloseNow()
		t.Fatalf("build hello frame: %v", err)
	}
	helloBytes, _ := protocol.EncodeFrame(helloFrame)
	if err := conn.Write(ctx, websocket.MessageText, helloBytes); err != nil {
		cancel()
		_ = conn.CloseNow()
		t.Fatalf("send hello frame: %v", err)
	}

	deadline := time.Now().Add(3 * time.Second)
	for time.Now().Before(deadline) {
		n, err := env.app.Store().GetNode(context.Background(), enrollOut.NodeID)
		if err == nil && n.Status == "online" {
			break
		}
		time.Sleep(15 * time.Millisecond)
	}

	t.Cleanup(func() {
		cancel()
		_ = conn.CloseNow()
	})
	return enrollOut.NodeID, nodePriv, conn, cancel
}

type sseMessage struct {
	Event string
	Data  string
}

func openSSEStream(t *testing.T, env *testEnv) (<-chan sseMessage, context.CancelFunc) {
	t.Helper()
	ctx, cancel := context.WithCancel(context.Background())
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, env.srv.URL+"/api/v1/stream", nil)
	if err != nil {
		cancel()
		t.Fatalf("new sse request: %v", err)
	}
	streamClient := &http.Client{Jar: env.client.Jar}
	resp, err := streamClient.Do(req)
	if err != nil {
		cancel()
		t.Fatalf("open sse stream: %v", err)
	}
	if resp.StatusCode != http.StatusOK {
		_ = resp.Body.Close()
		cancel()
		t.Fatalf("sse stream status=%d", resp.StatusCode)
	}

	ch := make(chan sseMessage, 64)
	go func() {
		defer resp.Body.Close()
		defer close(ch)
		scanner := bufio.NewScanner(resp.Body)
		scanner.Buffer(make([]byte, 0, 64*1024), 1024*1024)
		var curEvent string
		var curData []string
		for scanner.Scan() {
			line := scanner.Text()
			if line == "" {
				if curEvent != "" || len(curData) > 0 {
					select {
					case ch <- sseMessage{Event: curEvent, Data: strings.Join(curData, "\n")}:
					case <-ctx.Done():
						return
					}
				}
				curEvent = ""
				curData = nil
				continue
			}
			if strings.HasPrefix(line, ":") {
				continue
			}
			if strings.HasPrefix(line, "event:") {
				curEvent = strings.TrimSpace(strings.TrimPrefix(line, "event:"))
			} else if strings.HasPrefix(line, "data:") {
				curData = append(curData, strings.TrimSpace(strings.TrimPrefix(line, "data:")))
			}
		}
	}()

	t.Cleanup(cancel)
	return ch, cancel
}

func TestPhase2AssistantMemoryModelsAndSchedules(t *testing.T) {
	env := newTestEnv(t)
	setupAuthenticatedAdmin(t, env)

	// 1. Mock OpenAI SSE server with tool call + final text response.
	var llmCalls int32
	mockOpenAI := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/v1/chat/completions" {
			http.Error(w, "unexpected path", http.StatusNotFound)
			return
		}
		if got := r.Header.Get("Authorization"); got != "Bearer sk-real-openai-secret-9999" {
			http.Error(w, "unauthorized: "+got, http.StatusUnauthorized)
			return
		}
		n := atomic.AddInt32(&llmCalls, 1)
		w.Header().Set("Content-Type", "text/event-stream")
		flusher, _ := w.(http.Flusher)

		if n == 1 {
			chunks := []string{
				`{"choices":[{"delta":{"tool_calls":[{"index":0,"id":"tc-1","type":"function","function":{"name":"save_memory","arguments":"{\"scope\":\"global\",\"key\":\"api_style\",\"content\":\"REST JSON\"}"}}]}}]}`,
				`{"choices":[],"usage":{"prompt_tokens":50,"completion_tokens":20}}`,
			}
			for _, c := range chunks {
				fmt.Fprintf(w, "data: %s\n\n", c)
				if flusher != nil {
					flusher.Flush()
				}
			}
			fmt.Fprint(w, "data: [DONE]\n\n")
			return
		}

		chunks := []string{
			`{"choices":[{"delta":{"content":"Remembered "}}]}`,
			`{"choices":[{"delta":{"content":"REST JSON."}}]}`,
			`{"choices":[],"usage":{"prompt_tokens":80,"completion_tokens":15}}`,
		}
		for _, c := range chunks {
			fmt.Fprintf(w, "data: %s\n\n", c)
			if flusher != nil {
				flusher.Flush()
			}
		}
		fmt.Fprint(w, "data: [DONE]\n\n")
	}))
	defer mockOpenAI.Close()

	// 2. Model Settings PUT -> GET masking -> PUT key preservation.
	resp, data := doJSONReq(t, env.client, http.MethodPut, env.srv.URL+"/api/v1/settings/models", map[string]any{
		"models": []assistant.ModelProfile{
			{
				ID:        "prof-1",
				Name:      "Mock OpenAI",
				Provider:  assistant.ProviderOpenAI,
				BaseURL:   mockOpenAI.URL,
				APIKey:    "sk-real-openai-secret-9999",
				Model:     "gpt-4o-mini",
				MaxTokens: 512,
				IsDefault: true,
			},
		},
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("PUT models failed: %d %s", resp.StatusCode, data)
	}
	var modelsResp struct {
		Models []assistant.ModelProfile `json:"models"`
	}
	if err := json.Unmarshal(data, &modelsResp); err != nil || len(modelsResp.Models) != 1 {
		t.Fatalf("unexpected PUT models body: %s (%v)", data, err)
	}
	if modelsResp.Models[0].APIKey != "***9999" {
		t.Fatalf("expected masked key '***9999', got %q", modelsResp.Models[0].APIKey)
	}

	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/settings/models", nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("GET models failed: %d %s", resp.StatusCode, data)
	}
	if err := json.Unmarshal(data, &modelsResp); err != nil || modelsResp.Models[0].APIKey != "***9999" {
		t.Fatalf("GET models did not mask API key: %s", data)
	}

	// Update name while submitting masked key and empty key -> must preserve real key!
	resp, data = doJSONReq(t, env.client, http.MethodPut, env.srv.URL+"/api/v1/settings/models", map[string]any{
		"models": []assistant.ModelProfile{
			{
				ID:        "prof-1",
				Name:      "Mock OpenAI Updated",
				Provider:  assistant.ProviderOpenAI,
				BaseURL:   mockOpenAI.URL,
				APIKey:    "***9999",
				Model:     "gpt-4o-mini",
				MaxTokens: 1024,
				IsDefault: true,
			},
		},
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("PUT models preserve masked failed: %d %s", resp.StatusCode, data)
	}
	resp, _ = doJSONReq(t, env.client, http.MethodPut, env.srv.URL+"/api/v1/settings/models", map[string]any{
		"models": []assistant.ModelProfile{
			{
				ID:        "prof-1",
				Name:      "Mock OpenAI Updated 2",
				Provider:  assistant.ProviderOpenAI,
				BaseURL:   mockOpenAI.URL,
				APIKey:    "",
				Model:     "gpt-4o-mini",
				MaxTokens: 1024,
				IsDefault: true,
			},
		},
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("PUT models preserve empty failed: %d", resp.StatusCode)
	}

	// 3. Create assistant session + subscribe SSE + send chat message.
	sseCh, cancelSSE := openSSEStream(t, env)
	defer cancelSSE()

	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/assistant/sessions", map[string]string{
		"title": "Ops Helper",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("create assistant session: %d %s", resp.StatusCode, data)
	}
	var createSessOut struct {
		Session store.SessionRecord `json:"session"`
	}
	if err := json.Unmarshal(data, &createSessOut); err != nil {
		t.Fatalf("unmarshal create assistant session: %v", err)
	}
	sessID := createSessOut.Session.ID
	if createSessOut.Session.Source != protocol.SourceAssistant || createSessOut.Session.Engine != protocol.EngineGeneric {
		t.Fatalf("unexpected session metadata: %+v", createSessOut.Session)
	}

	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/assistant/sessions", nil, nil)
	if resp.StatusCode != http.StatusOK || !strings.Contains(string(data), sessID) {
		t.Fatalf("list assistant sessions: %d %s", resp.StatusCode, data)
	}

	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/assistant/sessions/"+sessID+"/messages", map[string]string{
		"text": "Remember we use REST JSON.",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("send assistant message failed: %d %s", resp.StatusCode, data)
	}
	var chatOut struct {
		UserMessage      store.AssistantMessageRecord `json:"user_message"`
		AssistantMessage store.AssistantMessageRecord `json:"assistant_message"`
		Usage            struct {
			TokensIn  int64 `json:"tokens_in"`
			TokensOut int64 `json:"tokens_out"`
			ToolCalls int   `json:"tool_calls"`
		} `json:"usage"`
	}
	if err := json.Unmarshal(data, &chatOut); err != nil {
		t.Fatalf("unmarshal chatOut: %v", err)
	}
	if chatOut.UserMessage.Role != "user" || chatOut.AssistantMessage.Content != "Remembered REST JSON." {
		t.Fatalf("unexpected chatOut messages: %+v", chatOut)
	}
	if chatOut.Usage.TokensIn != 130 || chatOut.Usage.TokensOut != 35 || chatOut.Usage.ToolCalls != 1 {
		t.Fatalf("unexpected chatOut usage: %+v", chatOut.Usage)
	}

	// Verify SSE emitted assistant.event frames.
	sawAssistantSSE := false
	deadline := time.Now().Add(2 * time.Second)
	for !sawAssistantSSE && time.Now().Before(deadline) {
		select {
		case msg := <-sseCh:
			if msg.Event == "assistant.event" && strings.Contains(msg.Data, sessID) {
				sawAssistantSSE = true
			}
		case <-time.After(100 * time.Millisecond):
		}
	}
	if !sawAssistantSSE {
		t.Fatalf("expected SSE assistant.event for session %s", sessID)
	}

	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/assistant/sessions/"+sessID+"/messages", nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("GET assistant messages failed: %d %s", resp.StatusCode, data)
	}
	var msgsOut struct {
		Messages []store.AssistantMessageRecord `json:"messages"`
	}
	if err := json.Unmarshal(data, &msgsOut); err != nil || len(msgsOut.Messages) != 2 {
		t.Fatalf("expected 2 assistant messages, got %s (%v)", data, err)
	}

	// 4. Memory CRUD.
	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/memories", nil, nil)
	if resp.StatusCode != http.StatusOK || !strings.Contains(string(data), "api_style") {
		t.Fatalf("expected tool-saved memory in GET /memories, got %d %s", resp.StatusCode, data)
	}

	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/memories", map[string]any{
		"scope":   "global",
		"key":     "release_branch",
		"content": "main",
		"tags":    []string{"git"},
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("POST /memories failed: %d %s", resp.StatusCode, data)
	}
	var memOut struct {
		Memory store.MemoryRecord `json:"memory"`
	}
	if err := json.Unmarshal(data, &memOut); err != nil || memOut.Memory.ID == "" {
		t.Fatalf("unmarshal POST memory: %s (%v)", data, err)
	}

	resp, data = doJSONReq(t, env.client, http.MethodPut, env.srv.URL+"/api/v1/memories/"+memOut.Memory.ID, map[string]any{
		"content": "release/v6",
		"tags":    []string{"git", "v6"},
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("PUT /memories/{id} failed: %d %s", resp.StatusCode, data)
	}
	if err := json.Unmarshal(data, &memOut); err != nil || memOut.Memory.Content != "release/v6" {
		t.Fatalf("unexpected updated memory: %s", data)
	}

	resp, data = doJSONReq(t, env.client, http.MethodDelete, env.srv.URL+"/api/v1/memories/"+memOut.Memory.ID, nil, nil)
	if resp.StatusCode != http.StatusOK || !strings.Contains(string(data), `"ok":true`) {
		t.Fatalf("DELETE /memories/{id} failed: %d %s", resp.StatusCode, data)
	}

	// 5. Schedules CRUD + cron validation.
	resp, _ = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/schedules", map[string]any{
		"name":      "bad-cron",
		"cron_expr": "not a cron",
		"action":    "assistant_prompt",
		"payload":   map[string]string{"prompt": "hi"},
	}, nil)
	if resp.StatusCode != http.StatusBadRequest {
		t.Fatalf("expected 400 for invalid cron_expr, got %d", resp.StatusCode)
	}

	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/schedules", map[string]any{
		"name":      "daily-digest",
		"cron_expr": "*/15 * * * *",
		"action":    "assistant_prompt",
		"payload":   map[string]string{"prompt": "summarize fleet"},
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("POST /schedules failed: %d %s", resp.StatusCode, data)
	}
	var schOut struct {
		Schedule store.ScheduleRecord `json:"schedule"`
	}
	if err := json.Unmarshal(data, &schOut); err != nil || schOut.Schedule.NextRunAt == nil {
		t.Fatalf("expected initial next_run_at on schedule, got %s (%v)", data, err)
	}

	resp, data = doJSONReq(t, env.client, http.MethodPatch, env.srv.URL+"/api/v1/schedules/"+schOut.Schedule.ID, map[string]any{
		"cron_expr": "0 * * * *",
		"enabled":   false,
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("PATCH /schedules/{id} failed: %d %s", resp.StatusCode, data)
	}
	if err := json.Unmarshal(data, &schOut); err != nil || schOut.Schedule.Enabled || schOut.Schedule.CronExpr != "0 * * * *" {
		t.Fatalf("unexpected patched schedule: %s", data)
	}

	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/schedules", nil, nil)
	if resp.StatusCode != http.StatusOK || !strings.Contains(string(data), schOut.Schedule.ID) {
		t.Fatalf("GET /schedules failed: %d %s", resp.StatusCode, data)
	}

	resp, data = doJSONReq(t, env.client, http.MethodDelete, env.srv.URL+"/api/v1/schedules/"+schOut.Schedule.ID, nil, nil)
	if resp.StatusCode != http.StatusOK || !strings.Contains(string(data), `"ok":true`) {
		t.Fatalf("DELETE /schedules/{id} failed: %d %s", resp.StatusCode, data)
	}
}

func TestPhase2WorkflowDAGPresetProgressionAndLifecycle(t *testing.T) {
	env := newTestEnv(t)
	setupAuthenticatedAdmin(t, env)

	nodeID, _, wsConn, cancelWS := enrollAndConnectWSNode(t, env, "wf-node-1")
	defer cancelWS()

	// Helper to read next workflow.run_step command from WS and respond with FrameCommandResult.
	type receivedCmd struct {
		CommandID string
		StepKey   string
		Prompt    string
	}
	recvCh := make(chan receivedCmd, 16)
	readCtx, cancelRead := context.WithCancel(context.Background())
	defer cancelRead()
	go func() {
		for {
			_, raw, err := wsConn.Read(readCtx)
			if err != nil {
				return
			}
			f, err := protocol.DecodeFrame(raw)
			if err != nil || f.Type != protocol.FrameCommand {
				continue
			}
			signed, err := protocol.DecodePayload[protocol.SignedCommand](f)
			if err != nil {
				continue
			}
			if err := protocol.VerifyCommand(env.hubPubKey, signed, time.Now().UTC(), protocol.NewNonceCache(time.Minute, 100)); err != nil {
				continue
			}
			var stepArgs struct {
				StepKey string `json:"step_key"`
				Prompt  string `json:"prompt"`
			}
			_ = json.Unmarshal(signed.Payload.Args, &stepArgs)
			recvCh <- receivedCmd{
				CommandID: signed.Payload.CommandID,
				StepKey:   stepArgs.StepKey,
				Prompt:    stepArgs.Prompt,
			}
		}
	}()

	sendResult := func(cmdID, status, summary, errMsg string) {
		t.Helper()
		outBytes, _ := json.Marshal(map[string]string{"summary": summary})
		f, err := protocol.NewFrame(protocol.FrameCommandResult, "res-"+cmdID, protocol.CommandResult{
			CommandID: cmdID,
			Status:    status,
			Message:   errMsg,
			Output:    outBytes,
		})
		if err != nil {
			t.Fatalf("NewFrame CommandResult: %v", err)
		}
		raw, _ := protocol.EncodeFrame(f)
		if err := wsConn.Write(context.Background(), websocket.MessageText, raw); err != nil {
			t.Fatalf("ws write CommandResult: %v", err)
		}
	}

	sseCh, cancelSSE := openSSEStream(t, env)
	defer cancelSSE()

	// 1. Diamond DAG: root -> (left, right) -> join -> test.
	resp, data := doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/workflows", workflow.CreateJobRequest{
		Title:   "Diamond Build",
		Kind:    workflow.KindDAG,
		NodeID:  nodeID,
		Engine:  "codex",
		Project: "agent-fleet",
		Steps: []workflow.StepSpec{
			{StepKey: "root", Name: "Plan", Prompt: "plan work"},
			{StepKey: "left", Name: "Frontend", Prompt: "build ui", DependsOn: []string{"root"}},
			{StepKey: "right", Name: "Backend", Prompt: "build api", DependsOn: []string{"root"}},
			{StepKey: "join", Name: "Integrate", Prompt: "merge", DependsOn: []string{"left", "right"}},
			{StepKey: "test", Name: "Validate", Prompt: "run tests", DependsOn: []string{"join"}},
		},
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("POST /workflows diamond failed: %d %s", resp.StatusCode, data)
	}
	var wfResp struct {
		Job   store.JobRecord       `json:"job"`
		Steps []store.JobStepRecord `json:"steps"`
	}
	if err := json.Unmarshal(data, &wfResp); err != nil {
		t.Fatalf("unmarshal workflow response: %v", err)
	}
	jobID := wfResp.Job.ID

	// Expect root command over WS.
	var cmdRoot receivedCmd
	select {
	case cmdRoot = <-recvCh:
	case <-time.After(3 * time.Second):
		t.Fatalf("timed out waiting for root command")
	}
	if cmdRoot.StepKey != "root" {
		t.Fatalf("expected root step first, got %q", cmdRoot.StepKey)
	}

	// Complete root -> left & right dispatch in parallel.
	sendResult(cmdRoot.CommandID, "succeeded", "plan ready", "")
	parallel := make(map[string]receivedCmd)
	for len(parallel) < 2 {
		select {
		case c := <-recvCh:
			parallel[c.StepKey] = c
		case <-time.After(3 * time.Second):
			t.Fatalf("timed out waiting for left/right parallel commands (got %v)", parallel)
		}
	}
	if parallel["left"].CommandID == "" || parallel["right"].CommandID == "" {
		t.Fatalf("expected left and right commands, got %+v", parallel)
	}

	// Complete left & right -> join dispatches with upstream summaries.
	sendResult(parallel["left"].CommandID, "succeeded", "ui built", "")
	sendResult(parallel["right"].CommandID, "succeeded", "api built", "")

	var cmdJoin receivedCmd
	select {
	case cmdJoin = <-recvCh:
	case <-time.After(3 * time.Second):
		t.Fatalf("timed out waiting for join command")
	}
	if cmdJoin.StepKey != "join" || !strings.Contains(cmdJoin.Prompt, "ui built") || !strings.Contains(cmdJoin.Prompt, "api built") {
		t.Fatalf("unexpected join command: %+v", cmdJoin)
	}

	// Complete join -> test dispatches.
	sendResult(cmdJoin.CommandID, "succeeded", "merged", "")
	var cmdTest receivedCmd
	select {
	case cmdTest = <-recvCh:
	case <-time.After(3 * time.Second):
		t.Fatalf("timed out waiting for test command")
	}
	if cmdTest.StepKey != "test" {
		t.Fatalf("expected test command, got %+v", cmdTest)
	}

	// Fail test first -> test & job fail, then retry -> test re-dispatches -> succeed -> accept.
	sendResult(cmdTest.CommandID, "failed", "", "1 test failed")
	deadline := time.Now().Add(3 * time.Second)
	for time.Now().Before(deadline) {
		resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/workflows/"+jobID, nil, nil)
		_ = json.Unmarshal(data, &wfResp)
		if wfResp.Job.Status == "failed" {
			break
		}
		time.Sleep(20 * time.Millisecond)
	}
	if wfResp.Job.Status != "failed" || wfResp.Job.ValidationState != "failed" {
		t.Fatalf("expected failed job + validation_state=failed, got %+v", wfResp.Job)
	}

	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/workflows/"+jobID+"/retry", map[string]any{}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("POST /workflows/{id}/retry failed: %d %s", resp.StatusCode, data)
	}

	var cmdTestRetry receivedCmd
	select {
	case cmdTestRetry = <-recvCh:
	case <-time.After(3 * time.Second):
		t.Fatalf("timed out waiting for retried test command")
	}
	sendResult(cmdTestRetry.CommandID, "succeeded", "all tests passed", "")

	deadline = time.Now().Add(3 * time.Second)
	for time.Now().Before(deadline) {
		resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/workflows/"+jobID, nil, nil)
		_ = json.Unmarshal(data, &wfResp)
		if wfResp.Job.Status == "succeeded" {
			break
		}
		time.Sleep(20 * time.Millisecond)
	}
	if wfResp.Job.Status != "succeeded" || wfResp.Job.ValidationState != "passed" {
		t.Fatalf("expected succeeded job + validation_state=passed, got %+v", wfResp.Job)
	}

	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/workflows/"+jobID+"/accept", map[string]any{}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("POST /workflows/{id}/accept failed: %d %s", resp.StatusCode, data)
	}
	_ = json.Unmarshal(data, &wfResp)
	if wfResp.Job.Status != "completed" || wfResp.Job.AcceptanceState != "accepted" {
		t.Fatalf("expected completed/accepted job, got %+v", wfResp.Job)
	}

	// Verify SSE workflow.updated events arrived.
	sawWFEvent := false
	sseDeadline := time.Now().Add(2 * time.Second)
	for !sawWFEvent && time.Now().Before(sseDeadline) {
		select {
		case ev := <-sseCh:
			if ev.Event == "workflow.updated" && strings.Contains(ev.Data, jobID) {
				sawWFEvent = true
			}
		case <-time.After(50 * time.Millisecond):
		}
	}
	if !sawWFEvent {
		t.Fatalf("expected workflow.updated SSE event for job %s", jobID)
	}

	// 2. Preset workflow -> dev -> review -> test -> Reject.
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/workflows", workflow.CreateJobRequest{
		Title:   "Preset Run",
		Kind:    workflow.KindPreset,
		Preset:  workflow.PresetDevReviewTestAccept,
		NodeID:  nodeID,
		Engine:  "claude_code",
		Project: "agent-fleet",
		Prompt:  "Implement feature X",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("POST /workflows preset failed: %d %s", resp.StatusCode, data)
	}
	var presetResp struct {
		Job   store.JobRecord       `json:"job"`
		Steps []store.JobStepRecord `json:"steps"`
	}
	if err := json.Unmarshal(data, &presetResp); err != nil || len(presetResp.Steps) != 3 {
		t.Fatalf("expected 3 preset steps, got %s (%v)", data, err)
	}

	for _, expectedKey := range []string{"dev", "review", "test"} {
		select {
		case c := <-recvCh:
			if c.StepKey != expectedKey {
				t.Fatalf("expected preset step %q, got %q", expectedKey, c.StepKey)
			}
			sendResult(c.CommandID, "succeeded", expectedKey+" ok", "")
		case <-time.After(3 * time.Second):
			t.Fatalf("timed out waiting for preset step %q", expectedKey)
		}
	}

	deadline = time.Now().Add(3 * time.Second)
	for time.Now().Before(deadline) {
		_, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/workflows/"+presetResp.Job.ID, nil, nil)
		_ = json.Unmarshal(data, &presetResp)
		if presetResp.Job.Status == "succeeded" {
			break
		}
		time.Sleep(20 * time.Millisecond)
	}

	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/workflows/"+presetResp.Job.ID+"/reject", map[string]string{
		"reason": "needs better edge coverage",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("POST /workflows/{id}/reject failed: %d %s", resp.StatusCode, data)
	}
	_ = json.Unmarshal(data, &presetResp)
	if presetResp.Job.Status != "rejected" || presetResp.Job.AcceptanceState != "rejected" {
		t.Fatalf("expected rejected preset job, got %+v", presetResp.Job)
	}

	// List workflows includes both jobs.
	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/workflows", nil, nil)
	if resp.StatusCode != http.StatusOK || !strings.Contains(string(data), jobID) || !strings.Contains(string(data), presetResp.Job.ID) {
		t.Fatalf("GET /workflows missing jobs: %d %s", resp.StatusCode, data)
	}
}

func TestPhase2ArtifactsUploadPreviewDownloadAndSizeLimit(t *testing.T) {
	env := newTestEnv(t)
	setupAuthenticatedAdmin(t, env)

	uploadMultipart := func(name, jobID, sessionID string, content []byte) (*http.Response, []byte) {
		var body bytes.Buffer
		mw := multipart.NewWriter(&body)
		if jobID != "" {
			_ = mw.WriteField("job_id", jobID)
		}
		if sessionID != "" {
			_ = mw.WriteField("session_id", sessionID)
		}
		if name != "" {
			_ = mw.WriteField("name", name)
		}
		fw, err := mw.CreateFormFile("file", "uploaded.txt")
		if err != nil {
			t.Fatalf("CreateFormFile: %v", err)
		}
		if _, err := fw.Write(content); err != nil {
			t.Fatalf("write form file: %v", err)
		}
		_ = mw.Close()

		req, err := http.NewRequest(http.MethodPost, env.srv.URL+"/api/v1/artifacts", &body)
		if err != nil {
			t.Fatalf("NewRequest upload: %v", err)
		}
		req.Header.Set("Content-Type", mw.FormDataContentType())
		resp, err := env.client.Do(req)
		if err != nil {
			t.Fatalf("POST /api/v1/artifacts: %v", err)
		}
		defer resp.Body.Close()
		respBytes, _ := io.ReadAll(resp.Body)
		return resp, respBytes
	}

	// Seed real job and session so foreign keys on artifacts are satisfied.
	sess, err := env.app.Store().UpsertSession(context.Background(), store.SessionRecord{
		Source: protocol.SourceAssistant,
		Engine: protocol.EngineGeneric,
		Title:  "Artifact Session",
		Status: protocol.StatusIdle,
	})
	if err != nil {
		t.Fatalf("UpsertSession: %v", err)
	}
	job, _, err := env.app.Store().CreateJobWithSteps(context.Background(), store.JobRecord{
		Title: "Artifact Job",
		Kind:  workflow.KindTask,
	}, []store.JobStepRecord{{StepIndex: 0, StepKey: "run", Name: "Run"}})
	if err != nil {
		t.Fatalf("CreateJobWithSteps: %v", err)
	}

	// 1. Upload artifact linked to job_id & session_id.
	payload := []byte("hello artifact phase2\nline2\n")
	resp, data := uploadMultipart("build.log", job.ID, sess.ID, payload)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("POST /artifacts failed: %d %s", resp.StatusCode, data)
	}
	var artOut struct {
		Artifact store.ArtifactRecord `json:"artifact"`
	}
	if err := json.Unmarshal(data, &artOut); err != nil || artOut.Artifact.ID == "" {
		t.Fatalf("unmarshal artifact: %s (%v)", data, err)
	}
	artID := artOut.Artifact.ID

	// 2. List artifacts by job_id.
	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/artifacts?job_id="+job.ID, nil, nil)
	if resp.StatusCode != http.StatusOK || !strings.Contains(string(data), artID) {
		t.Fatalf("GET /artifacts?job_id=%s failed: %d %s", job.ID, resp.StatusCode, data)
	}

	// 3. Preview full and truncated.
	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/artifacts/"+artID+"/preview", nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("GET /artifacts/{id}/preview failed: %d %s", resp.StatusCode, data)
	}
	var prevOut struct {
		Artifact  store.ArtifactRecord `json:"artifact"`
		Content   string               `json:"content"`
		Truncated bool                 `json:"truncated"`
	}
	if err := json.Unmarshal(data, &prevOut); err != nil || prevOut.Content != string(payload) || prevOut.Truncated {
		t.Fatalf("unexpected preview: %s (%v)", data, err)
	}

	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/artifacts/"+artID+"/preview?max_bytes=5", nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("GET /artifacts/{id}/preview?max_bytes=5 failed: %d %s", resp.StatusCode, data)
	}
	if err := json.Unmarshal(data, &prevOut); err != nil || prevOut.Content != "hello" || !prevOut.Truncated {
		t.Fatalf("unexpected truncated preview: %s (%v)", data, err)
	}

	// 4. Download artifact and verify headers + bytes.
	req, _ := http.NewRequest(http.MethodGet, env.srv.URL+"/api/v1/artifacts/"+artID+"/download", nil)
	dlResp, err := env.client.Do(req)
	if err != nil {
		t.Fatalf("GET download: %v", err)
	}
	dlBytes, _ := io.ReadAll(dlResp.Body)
	_ = dlResp.Body.Close()
	if dlResp.StatusCode != http.StatusOK || !bytes.Equal(dlBytes, payload) {
		t.Fatalf("download mismatch: status=%d body=%q", dlResp.StatusCode, string(dlBytes))
	}
	cd := dlResp.Header.Get("Content-Disposition")
	if !strings.Contains(cd, "attachment") || !strings.Contains(cd, "build.log") {
		t.Fatalf("unexpected Content-Disposition: %q", cd)
	}

	// 5. Enforce size limit -> 413 Request Entity Too Large.
	smallStore := artifacts.NewStore(t.TempDir(), env.app.Store(), 16)
	env.app.Server().SetArtifacts(smallStore)
	resp, data = uploadMultipart("too-big.txt", "", "", []byte(strings.Repeat("x", 64)))
	if resp.StatusCode != http.StatusRequestEntityTooLarge {
		t.Fatalf("expected 413 for oversized artifact, got %d body=%s", resp.StatusCode, data)
	}
}
