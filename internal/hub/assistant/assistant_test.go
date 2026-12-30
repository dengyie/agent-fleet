package assistant

import (
	"context"
	"crypto/rand"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	hubcrypto "github.com/dengyie/agent-fleet/internal/hub/crypto"
	"github.com/dengyie/agent-fleet/internal/hub/mcp"
	"github.com/dengyie/agent-fleet/internal/hub/monitor"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
	_ "modernc.org/sqlite"
)

func openAssistantTestEnv(t *testing.T) (string, *store.Store, *hubcrypto.KeyRing) {
	t.Helper()
	dir := t.TempDir()
	st, err := store.Open(dir)
	if err != nil {
		t.Fatalf("store.Open: %v", err)
	}
	t.Cleanup(func() {
		if err := st.Close(); err != nil {
			t.Errorf("store.Close: %v", err)
		}
	})

	key := make([]byte, hubcrypto.KeySize)
	if _, err := io.ReadFull(rand.Reader, key); err != nil {
		t.Fatalf("rand key: %v", err)
	}
	kr, err := hubcrypto.NewKeyRing(key)
	if err != nil {
		t.Fatalf("NewKeyRing: %v", err)
	}
	return dir, st, kr
}

type mockDispatcher struct {
	calls []string
}

func (m *mockDispatcher) DispatchSessionMessage(_ context.Context, sessionID, text string) (string, error) {
	m.calls = append(m.calls, sessionID+":"+text)
	return "cmd-dispatched-1", nil
}

type mockWorkflowCreator struct {
	mu    sync.Mutex
	calls int32
	last  string
}

func (m *mockWorkflowCreator) CreateQuickJob(_ context.Context, title, nodeID, engine, project, prompt string) (string, error) {
	atomic.AddInt32(&m.calls, 1)
	m.mu.Lock()
	m.last = fmt.Sprintf("%s|%s|%s|%s|%s", title, nodeID, engine, project, prompt)
	m.mu.Unlock()
	return "job-quick-1", nil
}

type mockNodeCommander struct {
	calls   int32
	gate    chan struct{}
	entered chan struct{}
}

func (m *mockNodeCommander) DispatchNodeCommand(ctx context.Context, nodeID string, payload json.RawMessage) error {
	atomic.AddInt32(&m.calls, 1)
	if m.entered != nil {
		select {
		case m.entered <- struct{}{}:
		default:
		}
	}
	if m.gate != nil {
		select {
		case <-m.gate:
		case <-ctx.Done():
			return ctx.Err()
		}
	}
	return nil
}

func TestOpenAISSEToolLoopMemoryAndUsage(t *testing.T) {
	dir, st, kr := openAssistantTestEnv(t)
	ctx := context.Background()

	// Seed fleet state for tool broker verification.
	if _, err := st.UpsertNode(ctx, store.NodeRecord{
		ID:        "node-1",
		Name:      "build-box",
		PublicKey: "pk-1",
		Status:    "online",
		Telemetry: protocol.NodeTelemetry{
			OS:       "linux",
			Arch:     "amd64",
			Hostname: "build-box.local",
			Projects: []string{"agent-fleet"},
		},
	}); err != nil {
		t.Fatalf("UpsertNode: %v", err)
	}

	var turnCount int32
	var seenToolResult bool

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/v1/chat/completions" {
			http.Error(w, "unexpected path: "+r.URL.Path, http.StatusNotFound)
			return
		}
		if got := r.Header.Get("Authorization"); got != "Bearer sk-openai-test-9876" {
			http.Error(w, "bad auth: "+got, http.StatusUnauthorized)
			return
		}

		bodyBytes, err := io.ReadAll(r.Body)
		if err != nil {
			http.Error(w, err.Error(), http.StatusBadRequest)
			return
		}
		var reqBody struct {
			Stream   bool `json:"stream"`
			Messages []struct {
				Role       string `json:"role"`
				Content    string `json:"content"`
				ToolCallID string `json:"tool_call_id"`
			} `json:"messages"`
		}
		if err := json.Unmarshal(bodyBytes, &reqBody); err != nil {
			http.Error(w, err.Error(), http.StatusBadRequest)
			return
		}
		if !reqBody.Stream {
			http.Error(w, "expected stream=true", http.StatusBadRequest)
			return
		}

		n := atomic.AddInt32(&turnCount, 1)
		w.Header().Set("Content-Type", "text/event-stream")
		flusher, _ := w.(http.Flusher)

		if n == 1 {
			// Turn 1: stream reasoning + chunked save_memory tool call + usage
			chunks := []string{
				`{"choices":[{"delta":{"reasoning_content":"Checking fleet memory request."}}]}`,
				`{"choices":[{"delta":{"tool_calls":[{"index":0,"id":"call_mem_1","type":"function","function":{"name":"save_memory","arguments":"{\"scope\":\"global\",\"key\":\"deploy_branch\","}}]}}]}`,
				`{"choices":[{"delta":{"tool_calls":[{"index":0,"function":{"arguments":"\"content\":\"Always deploy from main\",\"tags\":[\"ops\"]}"}}]}}]}`,
				`{"choices":[],"usage":{"prompt_tokens":120,"completion_tokens":35}}`,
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

		// Turn 2: verify tool result message is present in conversation
		for _, m := range reqBody.Messages {
			if m.Role == "tool" && m.ToolCallID == "call_mem_1" && strings.Contains(m.Content, "deploy_branch") {
				seenToolResult = true
			}
		}

		chunks := []string{
			`{"choices":[{"delta":{"content":"Saved your "}}]}`,
			`{"choices":[{"delta":{"content":"deployment memory."}}]}`,
			`{"choices":[],"usage":{"prompt_tokens":200,"completion_tokens":18}}`,
		}
		for _, c := range chunks {
			fmt.Fprintf(w, "data: %s\n\n", c)
			if flusher != nil {
				flusher.Flush()
			}
		}
		fmt.Fprint(w, "data: [DONE]\n\n")
	}))
	defer srv.Close()

	if err := SaveModels(ctx, st, kr, []ModelProfile{
		{
			ID:        "openai-default",
			Name:      "GPT Test",
			Provider:  ProviderOpenAI,
			BaseURL:   srv.URL,
			APIKey:    "sk-openai-test-9876",
			Model:     "gpt-4o-mini",
			MaxTokens: 1024,
			IsDefault: true,
		},
	}); err != nil {
		t.Fatalf("SaveModels: %v", err)
	}

	disp := &mockDispatcher{}
	wf := &mockWorkflowCreator{}
	svc := NewService(ServiceConfig{
		Store:      st,
		KeyRing:    kr,
		Dispatcher: disp,
		Workflows:  wf,
		HTTPClient: srv.Client(),
	})

	var events []protocol.TranscriptEvent
	res, err := svc.Chat(ctx, ChatRequest{
		SessionID: "asst-openai-1",
		Prompt:    "Remember that we always deploy from main.",
	}, func(ev protocol.TranscriptEvent) {
		events = append(events, ev)
	})
	if err != nil {
		t.Fatalf("svc.Chat: %v", err)
	}

	if !seenToolResult {
		t.Fatalf("expected second LLM call to include tool result for call_mem_1")
	}
	if res.Message.Content != "Saved your deployment memory." {
		t.Fatalf("unexpected final assistant content: %q", res.Message.Content)
	}
	if res.TokensIn != 320 || res.TokensOut != 53 || res.ToolCalls != 1 {
		t.Fatalf("unexpected ChatResult metrics: %+v", res)
	}

	// Verify memory persisted in store.
	mems, err := st.ListMemories(ctx, "global", "", "deploy_branch")
	if err != nil || len(mems) != 1 || mems[0].Content != "Always deploy from main" {
		t.Fatalf("expected saved memory in store, got %+v (%v)", mems, err)
	}

	// Verify assistant_messages persisted user + assistant turns and tool_calls metadata.
	msgs, err := st.ListAssistantMessages(ctx, "asst-openai-1", 10)
	if err != nil || len(msgs) != 2 || msgs[0].Role != "user" || msgs[1].Role != "assistant" {
		t.Fatalf("unexpected assistant_messages: %+v (%v)", msgs, err)
	}
	var savedCalls []ExecutedToolCall
	if err := json.Unmarshal(msgs[1].ToolCalls, &savedCalls); err != nil || len(savedCalls) != 1 {
		t.Fatalf("expected 1 persisted ExecutedToolCall, got %s (%v)", string(msgs[1].ToolCalls), err)
	}
	if savedCalls[0].Name != "save_memory" || !strings.Contains(savedCalls[0].Result, "deploy_branch") || savedCalls[0].DurationMs < 0 {
		t.Fatalf("unexpected persisted tool call metadata: %+v", savedCalls[0])
	}

	// Verify emitted TranscriptEvent kinds.
	kinds := make([]string, 0, len(events))
	for _, ev := range events {
		kinds = append(kinds, ev.Kind)
	}
	joinedKinds := strings.Join(kinds, ",")
	for _, want := range []string{"thinking", "tool_call", "tool_result", "assistant_delta", "assistant_message"} {
		if !strings.Contains(joinedKinds, want) {
			t.Fatalf("expected event kind %q in %v", want, kinds)
		}
	}

	// Verify usage_ledger recorded tokens.
	dbPath := filepath.Join(dir, "fleet.db")
	db, err := sql.Open("sqlite", "file:"+filepath.ToSlash(dbPath)+"?mode=ro")
	if err != nil {
		t.Fatalf("open fleet.db ro: %v", err)
	}
	var recIn, recOut int64
	var recModel string
	err = db.QueryRowContext(ctx,
		`SELECT model, tokens_in, tokens_out FROM usage_ledger WHERE session_id = ?`,
		"asst-openai-1",
	).Scan(&recModel, &recIn, &recOut)
	_ = db.Close()
	if err != nil {
		t.Fatalf("query usage_ledger: %v", err)
	}
	if recModel != "gpt-4o-mini" || recIn != 320 || recOut != 53 {
		t.Fatalf("unexpected usage_ledger row: model=%s in=%d out=%d", recModel, recIn, recOut)
	}

	// Verify remaining ToolBroker actions directly.
	if out, err := svc.Tools().Execute(ctx, "list_nodes", `{"status":"online"}`); err != nil || !strings.Contains(out, "build-box") {
		t.Fatalf("list_nodes failed: %s (%v)", out, err)
	}
	if out, err := svc.Tools().Execute(ctx, "dispatch_agent_message", `{"session_id":"sess-x","text":"status?"}`); err != nil || !strings.Contains(out, "cmd-dispatched-1") {
		t.Fatalf("dispatch_agent_message failed: %s (%v)", out, err)
	}
	if out, err := svc.Tools().Execute(ctx, "create_workflow", `{"title":"Check","node_id":"node-1","engine":"codex","project":"agent-fleet","prompt":"run test"}`); err != nil || !strings.Contains(out, "job-quick-1") {
		t.Fatalf("create_workflow failed: %s (%v)", out, err)
	}
	noDispBroker := NewToolBroker(st, nil, nil)
	if _, err := noDispBroker.Execute(ctx, "dispatch_agent_message", `{"session_id":"s1","text":"hi"}`); err == nil {
		t.Fatalf("expected error when CommandDispatcher is nil")
	}
}

func TestAnthropicSSEThinkingAndEncryptedModelSettings(t *testing.T) {
	_, st, kr := openAssistantTestEnv(t)
	ctx := context.Background()

	// Verify encrypted SaveModels, LoadModels, and MaskedModels.
	inputModels := []ModelProfile{
		{
			ID:        "anth-1",
			Name:      "Claude Sonnet",
			Provider:  ProviderAnthropic,
			BaseURL:   "https://api.anthropic.com",
			APIKey:    "sk-ant-api03-supersecret-4321",
			Model:     "claude-sonnet-4-20250514",
			MaxTokens: 2048,
			IsDefault: true,
		},
		{
			ID:       "short-1",
			Name:     "Short",
			Provider: ProviderOpenAI,
			APIKey:   "abcd",
			Model:    "gpt-4o",
		},
	}
	if err := SaveModels(ctx, st, kr, inputModels); err != nil {
		t.Fatalf("SaveModels: %v", err)
	}

	rawSetting, err := st.GetSetting(ctx, SettingsKeyModels)
	if err != nil {
		t.Fatalf("GetSetting: %v", err)
	}
	if !rawSetting.Encrypted {
		t.Fatalf("expected llm.models setting to be marked encrypted")
	}
	if strings.Contains(string(rawSetting.ValueJSON), "supersecret") {
		t.Fatalf("encrypted setting leaked plaintext API key: %s", string(rawSetting.ValueJSON))
	}

	loaded, err := LoadModels(ctx, st, kr)
	if err != nil {
		t.Fatalf("LoadModels: %v", err)
	}
	if len(loaded) != 2 || loaded[0].APIKey != "sk-ant-api03-supersecret-4321" {
		t.Fatalf("LoadModels mismatch: %+v", loaded)
	}

	masked := MaskedModels(loaded)
	if masked[0].APIKey != "***4321" {
		t.Fatalf("expected masked key '***4321', got %q", masked[0].APIKey)
	}
	if masked[1].APIKey != "***" {
		t.Fatalf("expected short key masked as '***', got %q", masked[1].APIKey)
	}
	if loaded[0].APIKey != "sk-ant-api03-supersecret-4321" {
		t.Fatalf("MaskedModels mutated original slice")
	}

	// Mock Anthropic SSE endpoint with thinking_delta + text_delta + usage.
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/v1/messages" {
			http.Error(w, "unexpected path: "+r.URL.Path, http.StatusNotFound)
			return
		}
		if got := r.Header.Get("x-api-key"); got != "sk-ant-api03-supersecret-4321" {
			http.Error(w, "bad x-api-key: "+got, http.StatusUnauthorized)
			return
		}
		if r.Header.Get("anthropic-version") == "" {
			http.Error(w, "missing anthropic-version", http.StatusBadRequest)
			return
		}

		w.Header().Set("Content-Type", "text/event-stream")
		flusher, _ := w.(http.Flusher)

		sseEvents := []struct {
			event string
			data  string
		}{
			{"message_start", `{"type":"message_start","message":{"id":"msg_1","usage":{"input_tokens":88,"output_tokens":1}}}`},
			{"content_block_start", `{"type":"content_block_start","index":0,"content_block":{"type":"thinking","thinking":""}}`},
			{"content_block_delta", `{"type":"content_block_delta","index":0,"delta":{"type":"thinking_delta","thinking":"Analyzing nodes..."}}`},
			{"content_block_stop", `{"type":"content_block_stop","index":0}`},
			{"content_block_start", `{"type":"content_block_start","index":1,"content_block":{"type":"text","text":""}}`},
			{"content_block_delta", `{"type":"content_block_delta","index":1,"delta":{"type":"text_delta","text":"All nodes "}}`},
			{"content_block_delta", `{"type":"content_block_delta","index":1,"delta":{"type":"text_delta","text":"are healthy."}}`},
			{"content_block_stop", `{"type":"content_block_stop","index":1}`},
			{"message_delta", `{"type":"message_delta","delta":{"stop_reason":"end_turn"},"usage":{"output_tokens":42}}`},
			{"message_stop", `{"type":"message_stop"}`},
		}
		for _, ev := range sseEvents {
			fmt.Fprintf(w, "event: %s\ndata: %s\n\n", ev.event, ev.data)
			if flusher != nil {
				flusher.Flush()
			}
		}
	}))
	defer srv.Close()

	// Update BaseURL in encrypted settings to point to mock server.
	loaded[0].BaseURL = srv.URL
	if err := SaveModels(ctx, st, kr, loaded); err != nil {
		t.Fatalf("SaveModels update: %v", err)
	}

	svc := NewService(ServiceConfig{
		Store:      st,
		KeyRing:    kr,
		HTTPClient: srv.Client(),
	})

	var gotThinking []string
	var gotDeltas []string
	res, err := svc.Chat(ctx, ChatRequest{
		SessionID: "asst-anth-1",
		Prompt:    "Check fleet health.",
	}, func(ev protocol.TranscriptEvent) {
		var p struct {
			Text string `json:"text"`
		}
		_ = json.Unmarshal(ev.Payload, &p)
		switch ev.Kind {
		case "thinking":
			gotThinking = append(gotThinking, p.Text)
		case "assistant_delta":
			gotDeltas = append(gotDeltas, p.Text)
		}
	})
	if err != nil {
		t.Fatalf("Anthropic Chat: %v", err)
	}

	if strings.Join(gotThinking, "") != "Analyzing nodes..." {
		t.Fatalf("unexpected thinking deltas: %v", gotThinking)
	}
	if strings.Join(gotDeltas, "") != "All nodes are healthy." {
		t.Fatalf("unexpected text deltas: %v", gotDeltas)
	}
	if res.Message.Content != "All nodes are healthy." {
		t.Fatalf("unexpected persisted message: %q", res.Message.Content)
	}
	if res.TokensIn != 88 || res.TokensOut != 42 {
		t.Fatalf("unexpected Anthropic usage: in=%d out=%d", res.TokensIn, res.TokensOut)
	}
}

func TestCronParserAndSchedulerOverlapGuard(t *testing.T) {
	// 1. Cron parser unit checks
	cronEvery15, err := ParseCron("*/15 9-17 * * 1-5")
	if err != nil {
		t.Fatalf("ParseCron: %v", err)
	}
	// Friday 2026-04-10 08:50 UTC -> 09:00 UTC
	after := time.Date(2026, 4, 10, 8, 50, 0, 0, time.UTC)
	next, err := cronEvery15.NextRun(after)
	if err != nil {
		t.Fatalf("NextRun: %v", err)
	}
	want := time.Date(2026, 4, 10, 9, 0, 0, 0, time.UTC)
	if !next.Equal(want) {
		t.Fatalf("NextRun mismatch: got %v, want %v", next, want)
	}
	// Friday 2026-04-10 17:45 UTC -> skips weekend to Monday 2026-04-13 09:00 UTC
	afterFriEvening := time.Date(2026, 4, 10, 17, 45, 0, 0, time.UTC)
	nextMon, err := cronEvery15.NextRun(afterFriEvening)
	if err != nil {
		t.Fatalf("NextRun Monday: %v", err)
	}
	wantMon := time.Date(2026, 4, 13, 9, 0, 0, 0, time.UTC)
	if !nextMon.Equal(wantMon) {
		t.Fatalf("NextRun Monday mismatch: got %v, want %v", nextMon, wantMon)
	}

	// Sunday alias 7 -> 0 and comma list
	cronSun, err := ParseCron("30 2 * * 7")
	if err != nil {
		t.Fatalf("ParseCron Sunday 7: %v", err)
	}
	nextSun, err := cronSun.NextRun(time.Date(2026, 4, 10, 12, 0, 0, 0, time.UTC))
	if err != nil || nextSun.Weekday() != time.Sunday || nextSun.Hour() != 2 || nextSun.Minute() != 30 {
		t.Fatalf("expected Sunday 02:30, got %v (%v)", nextSun, err)
	}
	if _, err := ParseCron("* * *"); err == nil {
		t.Fatalf("expected error for 3-field cron")
	}
	if _, err := ParseCron("*/0 * * * *"); err == nil {
		t.Fatalf("expected error for */0 step")
	}

	// 2. Scheduler execution + overlap guard
	_, st, _ := openAssistantTestEnv(t)
	ctx := context.Background()

	if _, err := st.UpsertNode(ctx, store.NodeRecord{
		ID:        "node-sched-1",
		Name:      "sched-node",
		PublicKey: "pk-sched",
		Status:    "online",
	}); err != nil {
		t.Fatalf("UpsertNode: %v", err)
	}

	now := time.Date(2026, 4, 10, 10, 0, 0, 0, time.UTC)
	dueAt := now.Add(-time.Minute)

	// Slow node_command schedule to verify overlap guard.
	schSlow, err := st.CreateSchedule(ctx, store.ScheduleRecord{
		Name:      "slow-health-cmd",
		CronExpr:  "*/5 * * * *",
		Action:    "node_command",
		NodeID:    "node-sched-1",
		Payload:   json.RawMessage(`{"action":"echo","text":"ping"}`),
		Enabled:   true,
		NextRunAt: &dueAt,
	})
	if err != nil {
		t.Fatalf("CreateSchedule slow: %v", err)
	}

	// Fast workflow schedule to verify MarkScheduleRun + workflow creation.
	schWF, err := st.CreateSchedule(ctx, store.ScheduleRecord{
		Name:      "hourly-audit",
		CronExpr:  "0 * * * *",
		Action:    "workflow",
		NodeID:    "node-sched-1",
		Payload:   json.RawMessage(`{"engine":"codex","project":"agent-fleet","prompt":"audit"}`),
		Enabled:   true,
		NextRunAt: &dueAt,
	})
	if err != nil {
		t.Fatalf("CreateSchedule workflow: %v", err)
	}

	cmdMock := &mockNodeCommander{
		gate:    make(chan struct{}),
		entered: make(chan struct{}, 1),
	}
	wfMock := &mockWorkflowCreator{}

	sched := NewScheduler(SchedulerConfig{
		Store:       st,
		Workflows:   wfMock,
		NodeCommand: cmdMock,
		Interval:    10 * time.Millisecond,
	})

	tickDone := make(chan error, 1)
	go func() {
		tickDone <- sched.Tick(ctx, now)
	}()

	// Wait until slow node_command is actively executing.
	select {
	case <-cmdMock.entered:
	case <-time.After(3 * time.Second):
		t.Fatalf("timed out waiting for slow schedule to enter execution")
	}

	if !sched.IsActive(schSlow.ID) {
		t.Fatalf("expected slow schedule %s to be marked active", schSlow.ID)
	}

	// Second tick while first is blocked must skip schSlow via overlap guard!
	if err := sched.Tick(ctx, now.Add(30*time.Second)); err != nil {
		t.Fatalf("second Tick failed: %v", err)
	}
	if got := atomic.LoadInt32(&cmdMock.calls); got != 1 {
		t.Fatalf("overlap guard failed: expected 1 node_command call while active, got %d", got)
	}

	// Unblock first tick and wait for completion.
	close(cmdMock.gate)
	select {
	case err := <-tickDone:
		if err != nil {
			t.Fatalf("first Tick returned error: %v", err)
		}
	case <-time.After(3 * time.Second):
		t.Fatalf("timed out waiting for first Tick to finish")
	}

	if sched.IsActive(schSlow.ID) || sched.IsActive(schWF.ID) {
		t.Fatalf("expected schedules to be inactive after completion")
	}
	if got := atomic.LoadInt32(&wfMock.calls); got != 1 {
		t.Fatalf("expected 1 workflow execution, got %d", got)
	}

	// Verify MarkScheduleRun advanced last_run_at and next_run_at.
	updatedSlow, err := st.GetSchedule(ctx, schSlow.ID)
	if err != nil {
		t.Fatalf("GetSchedule slow: %v", err)
	}
	if updatedSlow.LastRunAt == nil || !updatedSlow.LastRunAt.Equal(now) {
		t.Fatalf("expected slow LastRunAt=%v, got %v", now, updatedSlow.LastRunAt)
	}
	wantSlowNext := time.Date(2026, 4, 10, 10, 5, 0, 0, time.UTC)
	if updatedSlow.NextRunAt == nil || !updatedSlow.NextRunAt.Equal(wantSlowNext) {
		t.Fatalf("expected slow NextRunAt=%v, got %v", wantSlowNext, updatedSlow.NextRunAt)
	}

	updatedWF, err := st.GetSchedule(ctx, schWF.ID)
	if err != nil {
		t.Fatalf("GetSchedule wf: %v", err)
	}
	wantWFNext := time.Date(2026, 4, 10, 11, 0, 0, 0, time.UTC)
	if updatedWF.NextRunAt == nil || !updatedWF.NextRunAt.Equal(wantWFNext) {
		t.Fatalf("expected wf NextRunAt=%v, got %v", wantWFNext, updatedWF.NextRunAt)
	}
}

type mockMCPCaller struct {
	connectors []mcp.ConnectorSummary
	callResp   string
	lastConn   string
	lastTool   string
	lastArgs   string
}

func (m *mockMCPCaller) HealthyConnectors(_ context.Context) ([]mcp.ConnectorSummary, error) {
	return m.connectors, nil
}

func (m *mockMCPCaller) CallConnectorTool(_ context.Context, connectorRef, toolName string, args json.RawMessage) (string, error) {
	m.lastConn = connectorRef
	m.lastTool = toolName
	m.lastArgs = string(args)
	return m.callResp, nil
}

func TestAssistantExternalMCPToolAndPromptContext(t *testing.T) {
	_, st, kr := openAssistantTestEnv(t)
	ctx := context.Background()

	mcpMock := &mockMCPCaller{
		connectors: []mcp.ConnectorSummary{
			{ID: "conn-gh", Name: "github-mcp", Tools: []string{"search_issues", "get_pr"}},
		},
		callResp: `{"content":[{"type":"text","text":"issue #42 open"}]}`,
	}

	var sawMCPContext bool
	var sawMCPToolDef bool
	var turn int32
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		bodyBytes, _ := io.ReadAll(r.Body)
		bodyStr := string(bodyBytes)
		if strings.Contains(bodyStr, "github-mcp") && strings.Contains(bodyStr, "search_issues") {
			sawMCPContext = true
		}
		if strings.Contains(bodyStr, `"mcp_call"`) {
			sawMCPToolDef = true
		}
		w.Header().Set("Content-Type", "text/event-stream")
		if atomic.AddInt32(&turn, 1) == 1 {
			fmt.Fprint(w, `data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"call_mcp_1","type":"function","function":{"name":"mcp_call","arguments":"{\"connector\":\"github-mcp\",\"tool\":\"search_issues\",\"arguments\":{\"q\":\"bug\"}}"}}]}}]}`+"\n\n")
			fmt.Fprint(w, "data: [DONE]\n\n")
			return
		}
		fmt.Fprint(w, `data: {"choices":[{"delta":{"content":"Found issue #42."}}]}`+"\n\n")
		fmt.Fprint(w, "data: [DONE]\n\n")
	}))
	defer srv.Close()

	svc := NewService(ServiceConfig{
		Store:      st,
		KeyRing:    kr,
		MCP:        mcpMock,
		HTTPClient: srv.Client(),
	})

	res, err := svc.Chat(ctx, ChatRequest{
		SessionID: "asst-mcp-1",
		Prompt:    "Search github issues for bugs",
		Profile: &ModelProfile{
			Provider: ProviderOpenAI,
			BaseURL:  srv.URL,
			APIKey:   "sk-test",
			Model:    "gpt-4o-mini",
		},
	}, nil)
	if err != nil {
		t.Fatalf("svc.Chat with MCP: %v", err)
	}
	if !sawMCPContext || !sawMCPToolDef {
		t.Fatalf("expected MCP context (%v) and mcp_call tool def (%v) in LLM request", sawMCPContext, sawMCPToolDef)
	}
	if mcpMock.lastConn != "github-mcp" || mcpMock.lastTool != "search_issues" || !strings.Contains(mcpMock.lastArgs, "bug") {
		t.Fatalf("unexpected mcp_call invocation: conn=%q tool=%q args=%q", mcpMock.lastConn, mcpMock.lastTool, mcpMock.lastArgs)
	}
	if res.Message.Content != "Found issue #42." || res.ToolCalls != 1 {
		t.Fatalf("unexpected ChatResult: %+v", res)
	}

	// Verify ValidateModelBaseURL blocks metadata/link-local/unspecified unconditionally while allowing localhost.
	for _, bad := range []string{
		"http://169.254.169.254/latest/meta-data",
		"http://0.0.0.0:8080",
		"http://[fd00:ec2::254]/",
		"http://[fe80::1]/",
		"http://metadata.google.internal/",
		"file:///etc/passwd",
	} {
		if err := ValidateModelBaseURL(bad); !errors.Is(err, monitor.ErrSSRFBlocked) {
			t.Fatalf("expected ErrSSRFBlocked for %q, got %v", bad, err)
		}
	}
	if err := ValidateModelBaseURL("http://127.0.0.1:11434"); err != nil {
		t.Fatalf("expected localhost Ollama URL allowed, got %v", err)
	}
}

func TestListSessionsOmitsWorkDir(t *testing.T) {
	_, st, _ := openAssistantTestEnv(t)
	ctx := context.Background()

	if _, err := st.UpsertNode(ctx, store.NodeRecord{
		ID:        "node-sec-1",
		Name:      "sec-node",
		PublicKey: "pk-sec",
		Status:    "online",
	}); err != nil {
		t.Fatalf("UpsertNode: %v", err)
	}
	if _, err := st.UpsertSession(ctx, store.SessionRecord{
		ID:      "sess-sec-1",
		NodeID:  "node-sec-1",
		Source:  protocol.SourceNativeAgent,
		Engine:  protocol.EngineCodex,
		WorkDir: "/secret/host/workspace",
		Title:   "Security Check",
		Status:  protocol.StatusIdle,
	}); err != nil {
		t.Fatalf("UpsertSession: %v", err)
	}

	broker := NewToolBroker(st, nil, nil)
	out, err := broker.Execute(ctx, "list_sessions", `{"node_id":"node-sec-1"}`)
	if err != nil {
		t.Fatalf("Execute list_sessions: %v", err)
	}
	if strings.Contains(out, "work_dir") || strings.Contains(out, "/secret/host/workspace") {
		t.Fatalf("list_sessions leaked work_dir: %s", out)
	}
	if !strings.Contains(out, "sess-sec-1") {
		t.Fatalf("expected sess-sec-1 in output: %s", out)
	}
}
