package api

import (
	"context"
	"crypto/ed25519"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/coder/websocket"
	"github.com/dengyie/agent-fleet/internal/hub/config"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

type syncLogEntry struct {
	Level slog.Level
	Msg   string
	Attrs map[string]string
}

type syncLogCapture struct {
	mu      sync.Mutex
	entries []syncLogEntry
}

func (h *syncLogCapture) Enabled(_ context.Context, _ slog.Level) bool { return true }

func (h *syncLogCapture) Handle(_ context.Context, r slog.Record) error {
	attrs := make(map[string]string)
	r.Attrs(func(a slog.Attr) bool {
		attrs[a.Key] = a.Value.String()
		return true
	})
	h.mu.Lock()
	h.entries = append(h.entries, syncLogEntry{
		Level: r.Level,
		Msg:   r.Message,
		Attrs: attrs,
	})
	h.mu.Unlock()
	return nil
}

func (h *syncLogCapture) WithAttrs([]slog.Attr) slog.Handler { return h }
func (h *syncLogCapture) WithGroup(string) slog.Handler      { return h }

func (h *syncLogCapture) snapshot() []syncLogEntry {
	h.mu.Lock()
	defer h.mu.Unlock()
	out := make([]syncLogEntry, len(h.entries))
	copy(out, h.entries)
	return out
}

func newNodeWSTestServer(t *testing.T, logger *slog.Logger) (*Server, *store.Store, *httptest.Server) {
	t.Helper()

	dataDir := t.TempDir()
	st, err := store.Open(dataDir)
	if err != nil {
		t.Fatalf("store.Open: %v", err)
	}
	hubPub, hubPriv, err := protocol.GenerateKeyPair()
	if err != nil {
		_ = st.Close()
		t.Fatalf("GenerateKeyPair: %v", err)
	}
	cfg := config.Default()
	cfg.DataDir = dataDir
	cfg.CookieSecure = false

	srv, err := NewServer(ServerDependencies{
		Config:     cfg,
		Store:      st,
		HubPrivKey: hubPriv,
		HubPubKey:  hubPub,
		Logger:     logger,
	})
	if err != nil {
		_ = st.Close()
		t.Fatalf("NewServer: %v", err)
	}

	var handlers sync.WaitGroup
	ts := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		handlers.Add(1)
		defer handlers.Done()
		srv.ServeHTTP(w, r)
	}))

	t.Cleanup(func() {
		ts.Close()
		srv.BeginShutdown()
		srv.nodeHub.CloseAll()
		waitCtx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer cancel()
		if err := srv.WaitNodeWS(waitCtx); err != nil {
			t.Errorf("WaitNodeWS: %v", err)
		}
		done := make(chan struct{})
		go func() {
			handlers.Wait()
			close(done)
		}()
		select {
		case <-done:
		case <-time.After(5 * time.Second):
			t.Error("http handlers did not drain")
		}
		_ = st.Close()
	})

	return srv, st, ts
}

func signedWSHeaders(t *testing.T, priv ed25519.PrivateKey, nodeID string) http.Header {
	t.Helper()
	nonceBytes := make([]byte, 16)
	if _, err := rand.Read(nonceBytes); err != nil {
		t.Fatalf("rand.Read: %v", err)
	}
	nonce := hex.EncodeToString(nonceBytes)
	ts := time.Now().UTC()
	sig, err := protocol.SignHandshake(priv, nodeID, ts, nonce)
	if err != nil {
		t.Fatalf("SignHandshake: %v", err)
	}
	h := make(http.Header)
	h.Set("X-Node-ID", nodeID)
	h.Set("X-Node-Timestamp", strconv.FormatInt(ts.Unix(), 10))
	h.Set("X-Node-Nonce", nonce)
	h.Set("X-Node-Signature", sig)
	return h
}

func dialTestNodeWS(t *testing.T, st *store.Store, baseURL, nodeID string) (*websocket.Conn, context.CancelFunc) {
	t.Helper()
	pub, priv, err := protocol.GenerateKeyPair()
	if err != nil {
		t.Fatalf("GenerateKeyPair: %v", err)
	}
	if _, err := st.UpsertNode(context.Background(), store.NodeRecord{
		ID:        nodeID,
		Name:      nodeID,
		PublicKey: protocol.EncodePublicKey(pub),
		Status:    "offline",
	}); err != nil {
		t.Fatalf("UpsertNode: %v", err)
	}

	wsURL := "ws" + strings.TrimPrefix(baseURL, "http") + "/api/v1/node/ws"
	wsCtx, cancelWS := context.WithCancel(context.Background())
	conn, _, err := websocket.Dial(wsCtx, wsURL, &websocket.DialOptions{
		HTTPHeader: signedWSHeaders(t, priv, nodeID),
	})
	if err != nil {
		cancelWS()
		t.Fatalf("websocket.Dial: %v", err)
	}
	readDone := make(chan struct{})
	go func() {
		defer close(readDone)
		for {
			if _, _, rerr := conn.Read(wsCtx); rerr != nil {
				return
			}
		}
	}()
	t.Cleanup(func() {
		cancelWS()
		_ = conn.CloseNow()
		<-readDone
	})
	return conn, cancelWS
}

func sendTestWSFrame(t *testing.T, ctx context.Context, conn *websocket.Conn, ft protocol.FrameType, id string, payload any) {
	t.Helper()
	f, err := protocol.NewFrame(ft, id, payload)
	if err != nil {
		t.Fatalf("NewFrame: %v", err)
	}
	b, err := protocol.EncodeFrame(f)
	if err != nil {
		t.Fatalf("EncodeFrame: %v", err)
	}
	if err := conn.Write(ctx, websocket.MessageText, b); err != nil {
		t.Fatalf("conn.Write: %v", err)
	}
}

func makeTestSyncEntries(prefix string, count int) []protocol.SessionSyncEntry {
	now := time.Now().UTC()
	entries := make([]protocol.SessionSyncEntry, 0, count)
	for i := 0; i < count; i++ {
		entries = append(entries, protocol.SessionSyncEntry{
			NativeID:  fmt.Sprintf("%s-nat-%03d", prefix, i),
			Engine:    protocol.EngineClaudeCode,
			Project:   "fleet",
			Title:     fmt.Sprintf("Session %d", i),
			Status:    protocol.StatusIdle,
			WorkDir:   "/repo/demo",
			UpdatedAt: now,
			RecentEvents: []protocol.TranscriptEvent{
				{
					EventID:   fmt.Sprintf("%s-ev-%03d", prefix, i),
					Seq:       1,
					Kind:      "assistant_message",
					Payload:   json.RawMessage(`{"text":"hello"}`),
					EmittedAt: now,
				},
			},
		})
	}
	return entries
}

func TestNodeWSSessionSyncDoesNotBlockPingAndCancelsCleanly(t *testing.T) {
	t.Run("ping responds immediately while slow session_sync runs", func(t *testing.T) {
		srv, st, ts := newNodeWSTestServer(t, nil)

		batchStarted := make(chan struct{})
		releaseBatch := make(chan struct{})
		var once sync.Once
		srv.sessionSyncEntryHook = func(ctx context.Context, _ string, index int) {
			if index == 0 {
				once.Do(func() { close(batchStarted) })
				select {
				case <-releaseBatch:
				case <-ctx.Done():
				}
			}
		}

		conn, _ := dialTestNodeWS(t, st, ts.URL, "node-ping-sync-1")
		sendCtx, cancelSend := context.WithTimeout(context.Background(), 5*time.Second)
		defer cancelSend()

		sendTestWSFrame(t, sendCtx, conn, protocol.FrameHello, "hello-1", protocol.HelloPayload{
			NodeID:   "node-ping-sync-1",
			NodeName: "node-ping-sync-1",
		})
		sendTestWSFrame(t, sendCtx, conn, protocol.FrameSessionSync, "sync-slow-1", protocol.SessionSyncPayload{
			NodeID:   "node-ping-sync-1",
			Sessions: makeTestSyncEntries("slow", 25),
			AGYSlots: []protocol.AGYSlotSummary{{Slot: 1, LoggedIn: true, AccountHint: "u@example.com"}},
		})

		select {
		case <-batchStarted:
		case <-time.After(3 * time.Second):
			t.Fatal("timed out waiting for background session_sync worker to start")
		}

		// While the background session_sync worker is blocked on entry 0, conn.Read on the Hub
		// must remain unblocked and answer RFC 6455 Ping frames well under 1s.
		pingCtx, cancelPing := context.WithTimeout(context.Background(), 1*time.Second)
		pingStart := time.Now()
		err := conn.Ping(pingCtx)
		pingElapsed := time.Since(pingStart)
		cancelPing()
		if err != nil {
			close(releaseBatch)
			t.Fatalf("conn.Ping failed during blocked session_sync: %v", err)
		}
		if pingElapsed >= 1*time.Second {
			close(releaseBatch)
			t.Fatalf("conn.Ping took %v, expected < 1s", pingElapsed)
		}

		close(releaseBatch)

		deadline := time.Now().Add(5 * time.Second)
		for time.Now().Before(deadline) {
			list, err := st.ListSessions(context.Background(), store.SessionFilter{NodeID: "node-ping-sync-1", Limit: 50})
			if err == nil && len(list) == 25 {
				node, nerr := st.GetNode(context.Background(), "node-ping-sync-1")
				if nerr == nil && len(node.Telemetry.AGYSlots) == 1 {
					return
				}
			}
			time.Sleep(15 * time.Millisecond)
		}
		t.Fatal("timed out waiting for released session_sync batch to persist all 25 sessions and AGYSlots")
	})

	t.Run("canceling ws mid-batch terminates cleanly with single summary warn", func(t *testing.T) {
		capture := &syncLogCapture{}
		srv, st, ts := newNodeWSTestServer(t, slog.New(capture))

		midBatchReached := make(chan struct{})
		var once sync.Once
		srv.sessionSyncEntryHook = func(ctx context.Context, _ string, index int) {
			if index == 2 {
				once.Do(func() { close(midBatchReached) })
				<-ctx.Done()
			}
		}

		conn, cancelWS := dialTestNodeWS(t, st, ts.URL, "node-cancel-sync-1")
		sendCtx, cancelSend := context.WithTimeout(context.Background(), 5*time.Second)
		defer cancelSend()

		sendTestWSFrame(t, sendCtx, conn, protocol.FrameHello, "hello-cancel", protocol.HelloPayload{
			NodeID:   "node-cancel-sync-1",
			NodeName: "node-cancel-sync-1",
		})
		sendTestWSFrame(t, sendCtx, conn, protocol.FrameSessionSync, "sync-cancel-1", protocol.SessionSyncPayload{
			NodeID:   "node-cancel-sync-1",
			Sessions: makeTestSyncEntries("cancel", 100),
			AGYSlots: []protocol.AGYSlotSummary{{Slot: 1, LoggedIn: true, AccountHint: "u@example.com"}},
		})

		select {
		case <-midBatchReached:
		case <-time.After(3 * time.Second):
			t.Fatal("timed out waiting for session_sync worker to reach index 2")
		}

		// Close WS mid-batch and cancel client context.
		cancelWS()
		_ = conn.Close(websocket.StatusNormalClosure, "client disconnect")

		waitCtx, cancelWait := context.WithTimeout(context.Background(), 3*time.Second)
		defer cancelWait()
		if err := srv.WaitNodeWS(waitCtx); err != nil {
			t.Fatalf("WaitNodeWS hung after mid-batch WS cancel: %v", err)
		}

		list, err := st.ListSessions(context.Background(), store.SessionFilter{NodeID: "node-cancel-sync-1", Limit: 200})
		if err != nil {
			t.Fatalf("ListSessions: %v", err)
		}
		if len(list) != 2 {
			t.Fatalf("expected exactly 2 sessions persisted before cancel, got %d", len(list))
		}
		node, err := st.GetNode(context.Background(), "node-cancel-sync-1")
		if err != nil {
			t.Fatalf("GetNode: %v", err)
		}
		if len(node.Telemetry.AGYSlots) != 0 {
			t.Fatalf("expected AGYSlots update skipped after cancel, got %+v", node.Telemetry.AGYSlots)
		}

		entries := capture.snapshot()
		var interruptedCount, upsertWarnCount int
		for _, e := range entries {
			if e.Msg == "session_sync interrupted before completion" {
				interruptedCount++
				if e.Attrs["processed"] != "2" || e.Attrs["total"] != "100" {
					t.Fatalf("unexpected interrupted log attrs: %+v", e.Attrs)
				}
			}
			if e.Msg == "failed to upsert discovered session" {
				upsertWarnCount++
			}
		}
		if interruptedCount != 1 {
			t.Fatalf("expected exactly 1 interrupted summary WARN, got %d (entries=%+v)", interruptedCount, entries)
		}
		if upsertWarnCount != 0 {
			t.Fatalf("expected 0 per-session upsert WARN spam on cancel, got %d", upsertWarnCount)
		}
	})

	t.Run("superseded connection stops processing without mutating node slots", func(t *testing.T) {
		capture := &syncLogCapture{}
		srv, st, _ := newNodeWSTestServer(t, slog.New(capture))

		nodeID := "node-superseded-1"
		pub, _, err := protocol.GenerateKeyPair()
		if err != nil {
			t.Fatal(err)
		}
		if _, err := st.UpsertNode(context.Background(), store.NodeRecord{
			ID:        nodeID,
			Name:      nodeID,
			PublicKey: protocol.EncodePublicKey(pub),
			Status:    "online",
		}); err != nil {
			t.Fatal(err)
		}

		oldNC := srv.nodeHub.Register(nodeID, nil, func() {})
		newNC := srv.nodeHub.Register(nodeID, nil, func() {})
		if !srv.nodeHub.IsCurrent(nodeID, newNC) || srv.nodeHub.IsCurrent(nodeID, oldNC) {
			t.Fatal("unexpected NodeHub current connection state")
		}

		srv.processSessionSyncPayload(context.Background(), nodeID, oldNC, protocol.SessionSyncPayload{
			NodeID:   nodeID,
			Sessions: makeTestSyncEntries("stale", 10),
			AGYSlots: []protocol.AGYSlotSummary{{Slot: 2, LoggedIn: true, AccountHint: "stale@example.com"}},
		})

		list, err := st.ListSessions(context.Background(), store.SessionFilter{NodeID: nodeID, Limit: 20})
		if err != nil {
			t.Fatal(err)
		}
		if len(list) != 0 {
			t.Fatalf("expected 0 sessions persisted by superseded conn, got %d", len(list))
		}
		node, err := st.GetNode(context.Background(), nodeID)
		if err != nil {
			t.Fatal(err)
		}
		if len(node.Telemetry.AGYSlots) != 0 {
			t.Fatalf("expected AGYSlots untouched by superseded conn, got %+v", node.Telemetry.AGYSlots)
		}
		entries := capture.snapshot()
		if len(entries) != 1 || entries[0].Msg != "session_sync interrupted before completion" {
			t.Fatalf("expected single interrupted summary WARN for superseded conn, got %+v", entries)
		}
	})
}
