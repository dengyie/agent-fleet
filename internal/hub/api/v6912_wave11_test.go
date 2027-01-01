package api_test

import (
	"encoding/json"
	"net/http"
	"strings"
	"testing"
)

func TestSystemInfoIncludesRuntimeDiagnostics(t *testing.T) {
	env := newTestEnv(t)
	setupAdminAndNodeWS(t, env)

	resp, data := doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/system/info", nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("GET /api/v1/system/info expected 200, got %d: %s", resp.StatusCode, data)
	}

	var out struct {
		Version   string `json:"version"`
		Commit    string `json:"commit"`
		BuildDate string `json:"build_date"`
		Runtime   struct {
			UptimeSeconds   int64  `json:"uptime_seconds"`
			Goroutines      int    `json:"goroutines"`
			HeapAllocBytes  uint64 `json:"heap_alloc_bytes"`
			GoVersion       string `json:"go_version"`
			OnlineNodes     int    `json:"online_nodes"`
			ActiveTerminals int    `json:"active_terminals"`
			SSESubscribers  int    `json:"sse_subscribers"`
		} `json:"runtime"`
	}
	if err := json.Unmarshal(data, &out); err != nil {
		t.Fatalf("unmarshal /system/info: %v (%s)", err, data)
	}
	if out.BuildDate != "2026-12-07" {
		t.Fatalf("expected build_date=2026-12-07, got %q", out.BuildDate)
	}
	if out.Runtime.UptimeSeconds < 0 {
		t.Fatalf("expected uptime_seconds >= 0, got %d", out.Runtime.UptimeSeconds)
	}
	if out.Runtime.Goroutines <= 0 {
		t.Fatalf("expected goroutines > 0, got %d", out.Runtime.Goroutines)
	}
	if out.Runtime.HeapAllocBytes == 0 {
		t.Fatalf("expected heap_alloc_bytes > 0")
	}
	if !strings.HasPrefix(out.Runtime.GoVersion, "go") {
		t.Fatalf("expected go_version to start with 'go', got %q", out.Runtime.GoVersion)
	}
	if out.Runtime.OnlineNodes != 1 {
		t.Fatalf("expected online_nodes=1, got %d", out.Runtime.OnlineNodes)
	}
	if out.Runtime.SSESubscribers < 1 {
		t.Fatalf("expected sse_subscribers >= 1, got %d", out.Runtime.SSESubscribers)
	}
	if out.Runtime.ActiveTerminals != 0 {
		t.Fatalf("expected active_terminals=0, got %d", out.Runtime.ActiveTerminals)
	}
}
