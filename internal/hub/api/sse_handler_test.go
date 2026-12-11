package api

import (
	"bytes"
	"context"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/hub/realtime"
)

type publishOnFirstFlushWriter struct {
	header  http.Header
	body    bytes.Buffer
	once    sync.Once
	publish func()
	cancel  context.CancelFunc
}

func (w *publishOnFirstFlushWriter) Header() http.Header {
	if w.header == nil {
		w.header = make(http.Header)
	}
	return w.header
}

func (w *publishOnFirstFlushWriter) WriteHeader(int) {}

func (w *publishOnFirstFlushWriter) Write(p []byte) (int, error) {
	n, err := w.body.Write(p)
	if strings.Contains(string(p), "event: regression.probe") {
		w.cancel()
	}
	return n, err
}

func (w *publishOnFirstFlushWriter) Flush() {
	w.once.Do(func() {
		// Publish exactly during the initial connected-frame flush. If the
		// handler subscribes afterward, this event falls into the reconnect gap.
		w.publish()
		go func() {
			time.Sleep(time.Second)
			w.cancel()
		}()
	})
}

func TestSSESubscribesBeforeFlushingConnectedFrame(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	broker := realtime.NewBroker()
	w := &publishOnFirstFlushWriter{cancel: cancel}
	w.publish = func() {
		broker.Publish("regression.probe", map[string]string{"state": "received"})
	}
	server := &Server{broker: broker}
	request := httptest.NewRequest(http.MethodGet, "/api/v1/events", nil).WithContext(ctx)

	server.handleStream(w, request)
	if !strings.Contains(w.body.String(), "event: regression.probe") {
		t.Fatalf("event published during the initial flush was lost: %q", w.body.String())
	}
}
