package api

import (
	"bytes"
	"compress/gzip"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/hub/realtime"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestSessionSyncTailSeedIdempotentAndZeroSSEStorm(t *testing.T) {
	ctx := context.Background()
	st, err := store.Open(t.TempDir())
	if err != nil {
		t.Fatalf("store.Open: %v", err)
	}
	defer func() { _ = st.Close() }()

	node, err := st.UpsertNode(ctx, store.NodeRecord{
		ID:        "node-perf-1",
		Name:      "node-perf-1",
		PublicKey: "pk-perf-1",
		Status:    "online",
	})
	if err != nil {
		t.Fatalf("UpsertNode: %v", err)
	}

	broker := realtime.NewBroker()
	s := &Server{
		store:                    st,
		broker:                   broker,
		nodeHub:                  realtime.NewNodeHub(),
		logger:                   slog.New(slog.NewTextHandler(io.Discard, nil)),
		pendingApprovals:         make(map[string]map[string]protocol.ApprovalRequestPayload),
		pendingApprovalsHydrated: true,
		pendingQuestions:         make(map[string]map[string]pendingQuestion),
		pendingQuestionsHydrated: true,
	}

	ts := time.Date(2027, 1, 2, 1, 0, 0, 0, time.UTC)
	sessions := make([]protocol.SessionSyncEntry, 0, 300)
	for i := 0; i < 300; i++ {
		sessions = append(sessions, protocol.SessionSyncEntry{
			NativeID:  fmt.Sprintf("native-%03d", i),
			Engine:    protocol.EngineCodex,
			Project:   "agent-fleet",
			Title:     fmt.Sprintf("Session %d", i),
			Status:    protocol.StatusIdle,
			UpdatedAt: ts,
			RecentEvents: []protocol.TranscriptEvent{
				{
					EventID:   fmt.Sprintf("evt-%03d-1", i),
					Seq:       1,
					Kind:      "user_message",
					Payload:   json.RawMessage(`{"text":"hello world"}`),
					EmittedAt: ts,
				},
			},
		})
	}
	nc := s.nodeHub.Register(node.ID, nil, func() {})
	payload := protocol.SessionSyncPayload{NodeID: node.ID, Sessions: sessions}

	// First sync creates 300 sessions and seeds 300 tail_seed events.
	s.processSessionSyncPayload(ctx, node.ID, nc, payload)
	stats1, err := st.CacheStats(ctx)
	if err != nil {
		t.Fatalf("CacheStats 1: %v", err)
	}
	if stats1.EventCount != 300 {
		t.Fatalf("expected 300 cached events after 1st sync, got %d", stats1.EventCount)
	}

	// Subscribe AFTER initial sync; a 2nd unchanged 300-session sync must emit 0 events
	// (neither overflowing the 256-slot SSE buffer nor inserting duplicate tail_seed rows).
	_, ch, cancel := broker.Subscribe()
	defer cancel()

	s.processSessionSyncPayload(ctx, node.ID, nc, payload)

	select {
	case ev, ok := <-ch:
		t.Fatalf("expected 0 SSE events on unchanged sync, got ok=%v ev=%+v", ok, ev)
	default:
	}

	stats2, err := st.CacheStats(ctx)
	if err != nil {
		t.Fatalf("CacheStats 2: %v", err)
	}
	if stats2.EventCount != stats1.EventCount {
		t.Fatalf("duplicate tail_seed inserted: before=%d after=%d", stats1.EventCount, stats2.EventCount)
	}
}

func TestGzipMiddlewareCompressesLargeJSONAndSkipsSmallAndSSE(t *testing.T) {
	largeBody := `{"items":["` + strings.Repeat("agent-fleet-", 200) + `"]}`
	smallBody := `{"ok":true}`
	handler := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/api/v1/sessions":
			w.Header().Set("Content-Type", "application/json")
			_, _ = w.Write([]byte(largeBody))
		case "/healthz":
			w.Header().Set("Content-Type", "application/json")
			_, _ = w.Write([]byte(smallBody))
		case "/api/v1/stream":
			w.Header().Set("Content-Type", "text/event-stream")
			_, _ = w.Write([]byte("data: " + largeBody + "\n\n"))
		}
	})

	// 1. Large JSON gets gzipped.
	req := httptest.NewRequest(http.MethodGet, "/api/v1/sessions", nil)
	req.Header.Set("Accept-Encoding", "gzip")
	rec := httptest.NewRecorder()
	serveWithGzip(rec, req, handler)
	if got := rec.Header().Get("Content-Encoding"); got != "gzip" {
		t.Fatalf("expected Content-Encoding=gzip for large JSON, got %q", got)
	}
	if !strings.Contains(rec.Header().Get("Vary"), "Accept-Encoding") {
		t.Fatalf("expected Vary to contain Accept-Encoding, got %q", rec.Header().Get("Vary"))
	}
	gr, err := gzip.NewReader(bytes.NewReader(rec.Body.Bytes()))
	if err != nil {
		t.Fatalf("gzip.NewReader: %v", err)
	}
	raw, err := io.ReadAll(gr)
	_ = gr.Close()
	if err != nil || string(raw) != largeBody {
		t.Fatalf("gunzipped body mismatch: err=%v len=%d", err, len(raw))
	}

	// 2. Small JSON (<1KB) stays plain.
	reqSmall := httptest.NewRequest(http.MethodGet, "/healthz", nil)
	reqSmall.Header.Set("Accept-Encoding", "gzip")
	recSmall := httptest.NewRecorder()
	serveWithGzip(recSmall, reqSmall, handler)
	if got := recSmall.Header().Get("Content-Encoding"); got != "" {
		t.Fatalf("expected no gzip for small response, got %q", got)
	}
	if recSmall.Body.String() != smallBody {
		t.Fatalf("small body mismatch: %q", recSmall.Body.String())
	}

	// 3. SSE stream is bypassed.
	reqSSE := httptest.NewRequest(http.MethodGet, "/api/v1/stream", nil)
	reqSSE.Header.Set("Accept-Encoding", "gzip")
	recSSE := httptest.NewRecorder()
	serveWithGzip(recSSE, reqSSE, handler)
	if got := recSSE.Header().Get("Content-Encoding"); got != "" {
		t.Fatalf("expected no gzip for SSE stream, got %q", got)
	}
}

func TestBrokerPublishWithMetaSkipReplay(t *testing.T) {
	broker := realtime.NewBroker()
	_, ch, cancel := broker.Subscribe()
	defer cancel()

	broker.PublishWithMeta("session.updated", "s1", "n1", "", map[string]any{"id": "s1"}, false)
	ev1 := <-ch
	broker.PublishWithMeta("terminal.output", "s1", "n1", "", map[string]any{"data_b64": "AAAA"}, true)
	ev2 := <-ch
	if ev2.Type != "terminal.output" || ev2.SessionID != "s1" || ev2.NodeID != "n1" {
		t.Fatalf("unexpected live event metadata: %+v", ev2)
	}
	_, _, replayed, unsub2 := broker.SubscribeWithOptions(realtime.SubscribeFilter{LastEventCursor: ev1.Cursor})
	defer unsub2()
	for _, ev := range replayed {
		if ev.Type == "terminal.output" {
			t.Fatalf("expected terminal.output with skipReplay=true to stay out of replay ring")
		}
	}
}

func BenchmarkProcessSessionSyncUnchanged200(b *testing.B) {
	ctx := context.Background()
	st, err := store.Open(b.TempDir())
	if err != nil {
		b.Fatalf("store.Open: %v", err)
	}
	defer func() { _ = st.Close() }()

	node, err := st.UpsertNode(ctx, store.NodeRecord{
		ID:        "node-bench",
		Name:      "node-bench",
		PublicKey: "pk-bench",
		Status:    "online",
	})
	if err != nil {
		b.Fatalf("UpsertNode: %v", err)
	}

	s := &Server{
		store:                    st,
		broker:                   realtime.NewBroker(),
		nodeHub:                  realtime.NewNodeHub(),
		logger:                   slog.New(slog.NewTextHandler(io.Discard, nil)),
		pendingApprovals:         make(map[string]map[string]protocol.ApprovalRequestPayload),
		pendingApprovalsHydrated: true,
		pendingQuestions:         make(map[string]map[string]pendingQuestion),
		pendingQuestionsHydrated: true,
	}

	ts := time.Date(2027, 1, 2, 1, 0, 0, 0, time.UTC)
	sessions := make([]protocol.SessionSyncEntry, 0, 200)
	for i := 0; i < 200; i++ {
		sessions = append(sessions, protocol.SessionSyncEntry{
			NativeID:  fmt.Sprintf("bench-%03d", i),
			Engine:    protocol.EngineCodex,
			Project:   "agent-fleet",
			Title:     fmt.Sprintf("Bench Session %d", i),
			Status:    protocol.StatusIdle,
			UpdatedAt: ts,
		})
	}
	nc := s.nodeHub.Register(node.ID, nil, func() {})
	payload := protocol.SessionSyncPayload{NodeID: node.ID, Sessions: sessions}
	s.processSessionSyncPayload(ctx, node.ID, nc, payload)

	b.ReportAllocs()
	b.ResetTimer()
	for i := 0; i < b.N; i++ {
		s.processSessionSyncPayload(ctx, node.ID, nc, payload)
	}
}
