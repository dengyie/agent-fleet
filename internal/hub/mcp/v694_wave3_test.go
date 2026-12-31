package mcp

import (
	"context"
	"encoding/json"
	"net/http"
	"testing"

	hubcrypto "github.com/dengyie/agent-fleet/internal/hub/crypto"
	"github.com/dengyie/agent-fleet/internal/hub/store"
)

func TestMCPHandlePingAndNotifications(t *testing.T) {
	st, err := store.Open(t.TempDir())
	if err != nil {
		t.Fatalf("store.Open: %v", err)
	}
	t.Cleanup(func() { _ = st.Close() })

	key := make([]byte, 32)
	for i := range key {
		key[i] = byte(i + 1)
	}
	kr, err := hubcrypto.NewKeyRing(key)
	if err != nil {
		t.Fatalf("NewKeyRing: %v", err)
	}
	svc := NewService(st, kr)

	// Any notifications/* method must return 204 No Content with nil body.
	for _, method := range []string{"notifications/initialized", "notifications/cancelled", "notifications/progress"} {
		body, _ := json.Marshal(map[string]any{
			"jsonrpc": "2.0",
			"method":  method,
		})
		status, resp := svc.HandleJSONRPC(context.Background(), body)
		if status != http.StatusNoContent {
			t.Fatalf("%s: expected 204, got %d (%+v)", method, status, resp)
		}
		if resp != nil {
			t.Fatalf("%s: expected nil body, got %+v", method, resp)
		}
	}

	// ping must return 200 with empty object result and matching id.
	pingBody := []byte(`{"jsonrpc":"2.0","id":7,"method":"ping"}`)
	status, resp := svc.HandleJSONRPC(context.Background(), pingBody)
	if status != http.StatusOK {
		t.Fatalf("ping: expected 200, got %d", status)
	}
	rpcResp, ok := resp.(JSONRPCResponse)
	if !ok {
		t.Fatalf("ping: unexpected response type %T", resp)
	}
	if string(rpcResp.ID) != "7" {
		t.Fatalf("ping: expected id 7, got %s", string(rpcResp.ID))
	}
	if rpcResp.Error != nil {
		t.Fatalf("ping: unexpected error %+v", rpcResp.Error)
	}
	resMap, ok := rpcResp.Result.(map[string]any)
	if !ok || len(resMap) != 0 {
		t.Fatalf("ping: expected empty object result, got %#v", rpcResp.Result)
	}
}

func TestExtractJSONRPCBodyMultiEventSSE(t *testing.T) {
	// Multi-event SSE with CRLF and multi-line data payload; the last event holding result/error wins.
	sse := "event: message\r\n" +
		"data: {\"jsonrpc\":\"2.0\",\"method\":\"notifications/progress\",\"params\":{\"progress\":1}}\r\n" +
		"\r\n" +
		"event: message\r\n" +
		"data: {\"jsonrpc\":\"2.0\",\"id\":1,\r\n" +
		"data: \"result\":{\"tools\":[{\"name\":\"ok\"}]}}\r\n" +
		"\r\n" +
		"event: ping\r\n" +
		"data: {\"keepalive\":true}\r\n\r\n"

	got := extractJSONRPCBody("text/event-stream; charset=utf-8", []byte(sse))
	var parsed JSONRPCResponse
	if err := json.Unmarshal(got, &parsed); err != nil {
		t.Fatalf("extractJSONRPCBody returned invalid JSON %q: %v", string(got), err)
	}
	if parsed.Result == nil || string(parsed.ID) != "1" {
		t.Fatalf("expected final result event with id=1, got %s", string(got))
	}

	// Fallback: no result/error object -> return last non-empty JSON payload.
	sseFallback := "data: {\"step\":1}\n\ndata: {\"step\":2}\n\n"
	gotFallback := extractJSONRPCBody("text/event-stream", []byte(sseFallback))
	var fb map[string]any
	if err := json.Unmarshal(gotFallback, &fb); err != nil || fb["step"] != float64(2) {
		t.Fatalf("expected fallback last JSON event {step:2}, got %q (err=%v)", string(gotFallback), err)
	}
}
