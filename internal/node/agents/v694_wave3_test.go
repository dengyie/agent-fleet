package agents

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestZCodePollReceiptToleratesTransientErrors(t *testing.T) {
	var attempts atomic.Int32
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		n := attempts.Add(1)
		if r.URL.Path != "/receipts/req-w3-1" {
			http.NotFound(w, r)
			return
		}
		if n <= 2 {
			// Simulate two transient upstream errors before recovering.
			w.WriteHeader(http.StatusBadGateway)
			_, _ = w.Write([]byte(`{"error":"temporary upstream glitch"}`))
			return
		}
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(map[string]any{"status": "completed", "ok": true})
	}))
	defer srv.Close()

	adapter := NewZCodeAdapter()
	bridge := zcodeBridgeDescriptor{
		Active:   true,
		Protocol: 1,
		URL:      srv.URL,
		Token:    strings.Join([]string{"synth", "bridge", "tok"}, "-"),
	}

	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()

	receipt, err := adapter.pollReceipt(ctx, bridge, "req-w3-1")
	if err != nil {
		t.Fatalf("expected pollReceipt to recover after 2 transient errors, got err=%v", err)
	}
	if receipt["status"] != "completed" {
		t.Fatalf("expected completed receipt, got %+v", receipt)
	}
	if got := attempts.Load(); got != 3 {
		t.Fatalf("expected 3 total attempts, got %d", got)
	}

	// Three consecutive errors must fail fast.
	var failAttempts atomic.Int32
	failSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		failAttempts.Add(1)
		w.WriteHeader(http.StatusInternalServerError)
		_, _ = w.Write([]byte(`{"error":"persistent failure"}`))
	}))
	defer failSrv.Close()

	failBridge := bridge
	failBridge.URL = failSrv.URL
	if _, err := adapter.pollReceipt(ctx, failBridge, "req-w3-fail"); err == nil {
		t.Fatal("expected pollReceipt to fail after 3 consecutive errors")
	}
	if got := failAttempts.Load(); got != 3 {
		t.Fatalf("expected exactly 3 consecutive failing attempts, got %d", got)
	}
}

func TestZCodeCapabilitiesDoNotClaimModelFlag(t *testing.T) {
	zcodeEntry := BuildEngineCapabilityEntry(protocol.EngineZCode, true, "1.0.0")
	zcodeModel, ok := zcodeEntry.Capabilities["model_mode_control"]
	if !ok {
		t.Fatal("missing model_mode_control capability for zcode")
	}
	if strings.Contains(zcodeModel.Reason, "Supports --model flag") {
		t.Fatalf("zcode capability must not claim --model support: %q", zcodeModel.Reason)
	}
	if !strings.Contains(zcodeModel.Reason, "omitted") {
		t.Fatalf("expected zcode capability reason to explain --model omission, got %q", zcodeModel.Reason)
	}

	hermesEntry := BuildEngineCapabilityEntry(protocol.EngineHermes, true, "1.0.0")
	hermesModel, ok := hermesEntry.Capabilities["model_mode_control"]
	if !ok {
		t.Fatal("missing model_mode_control capability for hermes")
	}
	if !strings.Contains(hermesModel.Reason, "Supports --model flag") {
		t.Fatalf("expected hermes capability reason to keep --model flag wording, got %q", hermesModel.Reason)
	}
}
