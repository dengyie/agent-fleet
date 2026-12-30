package daemon

import (
	"context"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/coder/websocket"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestDurableFrameEnqueuedDuringReconnectIsFlushed(t *testing.T) {
	received := make(chan string, 8)
	wsDone := make(chan struct{})
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		conn, err := websocket.Accept(w, r, nil)
		if err != nil {
			close(wsDone)
			return
		}
		defer conn.CloseNow()
		defer close(wsDone)
		for {
			_, raw, err := conn.Read(r.Context())
			if err != nil {
				return
			}
			f, err := protocol.DecodeFrame(raw)
			if err != nil {
				continue
			}
			received <- f.ID
		}
	}))
	defer srv.Close()

	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()

	wsURL := "ws" + strings.TrimPrefix(srv.URL, "http")
	clientConn, _, err := websocket.Dial(ctx, wsURL, nil)
	if err != nil {
		t.Fatalf("websocket.Dial: %v", err)
	}
	defer clientConn.CloseNow()

	d := &Daemon{
		activeCtx:  ctx,
		activeConn: &sessionConn{conn: clientConn},
		pendingFrames: []pendingOutboundFrame{
			{
				frameType: protocol.FrameHeartbeat,
				frameID:   "frame-queued-1",
				payload:   map[string]any{"ok": true},
			},
		},
	}

	// Enqueue a second durable frame while activeConn is live and flushing=false.
	// triggerPendingFlush must drain both frames without waiting for a reconnect.
	sentNow, err := d.sendActiveOrQueueWithHook(
		protocol.FrameHeartbeat,
		"frame-queued-2",
		map[string]any{"ok": true},
		true,
		nil,
	)
	if err != nil {
		t.Fatalf("sendActiveOrQueueWithHook: %v", err)
	}
	if sentNow {
		t.Fatalf("expected sentNow=false when enqueueing behind existing pending frame")
	}

	got := make([]string, 0, 2)
	for len(got) < 2 {
		select {
		case id := <-received:
			got = append(got, id)
		case <-time.After(3 * time.Second):
			t.Fatalf("timed out waiting for flushed frames; got %v", got)
		}
	}
	if got[0] != "frame-queued-1" || got[1] != "frame-queued-2" {
		t.Fatalf("unexpected frame flush order: %v", got)
	}
	_ = clientConn.CloseNow()
	cancel()
	<-wsDone
}
