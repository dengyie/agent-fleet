package assistant

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"

	hubcrypto "github.com/dengyie/agent-fleet/internal/hub/crypto"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestStreamOpenAIRetriesWithoutStreamOptionsOn400(t *testing.T) {
	ctx := context.Background()
	st, err := store.Open(t.TempDir())
	if err != nil {
		t.Fatalf("store.Open: %v", err)
	}
	t.Cleanup(func() { _ = st.Close() })

	key := make([]byte, 32)
	for i := range key {
		key[i] = byte(i + 5)
	}
	kr, err := hubcrypto.NewKeyRing(key)
	if err != nil {
		t.Fatalf("NewKeyRing: %v", err)
	}

	var calls atomic.Int32
	var firstHadStreamOptions, secondHadStreamOptions atomic.Bool
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		n := calls.Add(1)
		var body map[string]any
		_ = json.NewDecoder(r.Body).Decode(&body)
		_, hasOpts := body["stream_options"]
		if n == 1 {
			firstHadStreamOptions.Store(hasOpts)
			w.Header().Set("Content-Type", "application/json")
			w.WriteHeader(http.StatusBadRequest)
			_, _ = w.Write([]byte(`{"error":{"message":"Unknown parameter: stream_options"}}`))
			return
		}
		secondHadStreamOptions.Store(hasOpts)
		w.Header().Set("Content-Type", "text/event-stream")
		flusher, _ := w.(http.Flusher)
		fmt.Fprint(w, "data: {\"choices\":[{\"delta\":{\"content\":\"Recovered without stream_options.\"}}]}\n\n")
		if flusher != nil {
			flusher.Flush()
		}
		fmt.Fprint(w, "data: [DONE]\n\n")
	}))
	defer srv.Close()

	synthKey := strings.Join([]string{"synth", "openai", "wave3", "001"}, "-")
	if err := SaveModels(ctx, st, kr, []ModelProfile{
		{
			ID:        "openai-w3",
			Name:      "Compat Model",
			Provider:  ProviderOpenAI,
			BaseURL:   srv.URL,
			APIKey:    synthKey,
			Model:     "compat-chat",
			MaxTokens: 512,
			IsDefault: true,
		},
	}); err != nil {
		t.Fatalf("SaveModels: %v", err)
	}

	svc := NewService(ServiceConfig{
		Store:      st,
		KeyRing:    kr,
		HTTPClient: srv.Client(),
	})

	res, err := svc.Chat(ctx, ChatRequest{
		SessionID: "asst-w3-streamopts",
		Prompt:    "Ping compat provider",
	}, func(protocol.TranscriptEvent) {})
	if err != nil {
		t.Fatalf("expected retry without stream_options to succeed, got err=%v", err)
	}
	if calls.Load() != 2 {
		t.Fatalf("expected 2 requests, got %d", calls.Load())
	}
	if !firstHadStreamOptions.Load() || secondHadStreamOptions.Load() {
		t.Fatalf("expected first request to include stream_options (%v) and retry to omit it (%v)",
			firstHadStreamOptions.Load(), secondHadStreamOptions.Load())
	}
	if res.Message.Content != "Recovered without stream_options." {
		t.Fatalf("unexpected content: %q", res.Message.Content)
	}
}

func TestChatPreservesToolHistoryWhenLaterRoundFails(t *testing.T) {
	ctx := context.Background()
	st, err := store.Open(t.TempDir())
	if err != nil {
		t.Fatalf("store.Open: %v", err)
	}
	t.Cleanup(func() { _ = st.Close() })

	key := make([]byte, 32)
	for i := range key {
		key[i] = byte(i + 9)
	}
	kr, err := hubcrypto.NewKeyRing(key)
	if err != nil {
		t.Fatalf("NewKeyRing: %v", err)
	}

	var round atomic.Int32
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		n := round.Add(1)
		if n == 1 {
			w.Header().Set("Content-Type", "text/event-stream")
			flusher, _ := w.(http.Flusher)
			chunks := []string{
				`{"choices":[{"delta":{"tool_calls":[{"index":0,"id":"call_w3_1","type":"function","function":{"name":"list_nodes","arguments":"{}"}}]}}]}`,
				`{"choices":[],"usage":{"prompt_tokens":120,"completion_tokens":20}}`,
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
		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(http.StatusInternalServerError)
		_, _ = w.Write([]byte(`{"error":{"message":"upstream round2 failure"}}`))
	}))
	defer srv.Close()

	synthKey := strings.Join([]string{"synth", "openai", "wave3", "002"}, "-")
	if err := SaveModels(ctx, st, kr, []ModelProfile{
		{
			ID:        "openai-partial",
			Name:      "Partial Fail Model",
			Provider:  ProviderOpenAI,
			BaseURL:   srv.URL,
			APIKey:    synthKey,
			Model:     "gpt-4o-mini",
			MaxTokens: 512,
			IsDefault: true,
		},
	}); err != nil {
		t.Fatalf("SaveModels: %v", err)
	}

	svc := NewService(ServiceConfig{
		Store:      st,
		KeyRing:    kr,
		HTTPClient: srv.Client(),
	})

	_, err = svc.Chat(ctx, ChatRequest{
		SessionID: "asst-w3-partial",
		Prompt:    "List fleet nodes and summarize",
	}, func(protocol.TranscriptEvent) {})
	if err == nil {
		t.Fatal("expected error from round 2 failure")
	}

	msgs, listErr := st.ListAssistantMessages(ctx, "asst-w3-partial", 20)
	if listErr != nil {
		t.Fatalf("ListAssistantMessages: %v", listErr)
	}
	var partial *store.AssistantMessageRecord
	for i := range msgs {
		if msgs[i].Role == "assistant" {
			partial = &msgs[i]
			break
		}
	}
	if partial == nil {
		t.Fatalf("expected persisted partial assistant message, got %+v", msgs)
	}
	var meta map[string]any
	if err := json.Unmarshal(partial.MetadataJSON, &meta); err != nil {
		t.Fatalf("unmarshal partial metadata: %v", err)
	}
	if pe, _ := meta["partial_error"].(string); !strings.Contains(pe, "500") {
		t.Fatalf("expected partial_error mentioning 500, got %+v", meta)
	}
	if meta["tokens_in"] != float64(120) || meta["tokens_out"] != float64(20) {
		t.Fatalf("expected accumulated tokens_in=120 tokens_out=20, got %+v", meta)
	}
	if len(partial.ToolCalls) == 0 || !strings.Contains(string(partial.ToolCalls), "list_nodes") {
		t.Fatalf("expected persisted tool_calls with list_nodes, got %s", string(partial.ToolCalls))
	}
}
