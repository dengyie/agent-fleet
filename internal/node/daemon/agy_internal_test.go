package daemon

import (
	"context"
	"errors"
	"net/http"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	nodecfg "github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/node/updater"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestBackoffConstantsAndWSDialAuthPolicy(t *testing.T) {
	if maxBackoff != 5*time.Minute {
		t.Fatalf("maxBackoff = %v, want 5m", maxBackoff)
	}

	for _, code := range []int{http.StatusUnauthorized, http.StatusForbidden, http.StatusNotFound} {
		err := &wsDialHTTPStatusError{statusCode: code, err: errors.New("handshake failed")}
		got := applyWSDialBackoffPolicy(1*time.Second, err)
		if got != 60*time.Second {
			t.Fatalf("HTTP %d backoff = %v, want 60s", code, got)
		}
	}

	if got := applyWSDialBackoffPolicy(2*time.Second, errors.New("dial ws: bad status 403")); got != 60*time.Second {
		t.Fatalf("bad status backoff = %v, want 60s", got)
	}

	// Already > 60s stays at current backoff.
	if got := applyWSDialBackoffPolicy(2*time.Minute, errors.New("401 unauthorized")); got != 2*time.Minute {
		t.Fatalf("existing 2m backoff = %v, want 2m", got)
	}

	// Transient dial errors keep normal backoff.
	if got := applyWSDialBackoffPolicy(2*time.Second, errors.New("connection refused")); got != 2*time.Second {
		t.Fatalf("connection refused backoff = %v, want 2s", got)
	}
}

func TestTelemetryProbeCacheTTLAndEnvInvalidation(t *testing.T) {
	if ghAuthCacheTTL != 10*time.Minute {
		t.Fatalf("ghAuthCacheTTL = %v, want 10m", ghAuthCacheTTL)
	}
	if enginesCacheTTL != 5*time.Minute {
		t.Fatalf("enginesCacheTTL = %v, want 5m", enginesCacheTTL)
	}

	// Reset cache state for isolated deterministic assertion.
	defaultTelemetryCache = &telemetryProbeCache{}
	t.Cleanup(func() { defaultTelemetryCache = &telemetryProbeCache{} })

	exe := testExePath(t)
	logPath := filepath.Join(t.TempDir(), "gh-calls.log")
	t.Setenv("AGF_SERVICE_TEST_HELPER", "1")
	t.Setenv("AGF_TEST_HELPER_MODE", "gh-logged-in")
	t.Setenv("AGF_GH_BIN", exe)
	t.Setenv("AGF_GH_CALL_LOG", logPath)

	tel1 := CollectTelemetry(context.Background(), nil, "test", time.Now())
	tel2 := CollectTelemetry(context.Background(), nil, "test", time.Now())
	if tel1.GHStatus == nil || !tel1.GHStatus.LoggedIn || tel2.GHStatus == nil || !tel2.GHStatus.LoggedIn {
		t.Fatalf("unexpected GHStatus: %+v / %+v", tel1.GHStatus, tel2.GHStatus)
	}

	data, err := os.ReadFile(logPath)
	if err != nil {
		t.Fatalf("read call log: %v", err)
	}
	calls := strings.Count(string(data), "call\n")
	if calls != 1 {
		t.Fatalf("expected 1 gh subprocess invocation due to 10m TTL cache, got %d", calls)
	}

	// Changing AGF_GH_BIN or AGF_TEST_HELPER_MODE must bypass/invalidate stale cache immediately.
	t.Setenv("AGF_GH_BIN", filepath.Join(t.TempDir(), "missing-gh"))
	tel3 := CollectTelemetry(context.Background(), nil, "test", time.Now())
	if tel3.GHStatus == nil || tel3.GHStatus.Installed {
		t.Fatalf("expected missing binary after AGF_GH_BIN change, got %+v", tel3.GHStatus)
	}
}

func TestScheduleSelfRestartHookAndDisableGuard(t *testing.T) {
	t.Setenv(updater.WindowsSupervisedEnv, "")
	var called atomic.Int32
	d := &Daemon{
		cfg: &nodecfg.NodeConfig{DisableSelfRestart: false},
	}
	d.SetSelfRestartHook(15*time.Millisecond, func(code int) {
		if code == 0 {
			called.Add(1)
		}
	})
	d.scheduleSelfRestart()

	deadline := time.Now().Add(2 * time.Second)
	for called.Load() == 0 && time.Now().Before(deadline) {
		time.Sleep(10 * time.Millisecond)
	}
	if called.Load() != 1 {
		t.Fatalf("expected self-restart hook to fire once with code 0, got %d", called.Load())
	}

	dDisabled := &Daemon{
		cfg: &nodecfg.NodeConfig{DisableSelfRestart: true},
	}
	dDisabled.SetSelfRestartHook(5*time.Millisecond, func(int) {
		called.Add(10)
	})
	dDisabled.scheduleSelfRestart()
	time.Sleep(30 * time.Millisecond)
	if called.Load() != 1 {
		t.Fatalf("expected DisableSelfRestart=true to suppress exit hook, got called=%d", called.Load())
	}
}

func TestScheduleSelfRestartExitCodeBySupervisedEnv(t *testing.T) {
	for _, tc := range []struct {
		name     string
		envVal   string
		wantCode int
	}{
		{name: "unsupervised", envVal: "", wantCode: 0},
		{
			name:   "supervised",
			envVal: "1",
			wantCode: func() int {
				if runtime.GOOS == "windows" {
					return updater.WindowsSupervisedUpgradeExitCode
				}
				return 0
			}(),
		},
	} {
		t.Run(tc.name, func(t *testing.T) {
			t.Setenv(updater.WindowsSupervisedEnv, tc.envVal)
			gotCh := make(chan int, 1)
			d := &Daemon{
				cfg: &nodecfg.NodeConfig{DisableSelfRestart: false},
			}
			d.SetSelfRestartHook(10*time.Millisecond, func(code int) {
				gotCh <- code
			})
			d.scheduleSelfRestart()

			select {
			case got := <-gotCh:
				if got != tc.wantCode {
					t.Fatalf("scheduleSelfRestart exit code = %d, want %d", got, tc.wantCode)
				}
			case <-time.After(2 * time.Second):
				t.Fatal("timed out waiting for scheduleSelfRestart hook")
			}
		})
	}
}

func TestSendActiveOrQueueBoundedEviction(t *testing.T) {
	d := &Daemon{cfg: &nodecfg.NodeConfig{}}

	// Non-durable frame while disconnected is not queued.
	sent, err := d.sendActiveOrQueue(protocol.FrameStreamEvent, "stream-1", map[string]any{"x": 1}, false)
	if sent || err != nil {
		t.Fatalf("expected non-durable offline send = (false, nil), got (%v, %v)", sent, err)
	}
	if len(d.pendingFrames) != 0 {
		t.Fatalf("expected 0 pending frames after non-durable send, got %d", len(d.pendingFrames))
	}

	// Fill queue with 1 CommandResult followed by 255 TurnResults.
	_, _ = d.sendActiveOrQueue(protocol.FrameCommandResult, "cmd-res-keep", map[string]any{"ok": true}, true)
	for i := 0; i < maxPendingOutboundFrames-1; i++ {
		_, _ = d.sendActiveOrQueue(protocol.FrameTurnResult, "turn-"+string(rune('a'+(i%26))), map[string]any{"idx": i}, true)
	}
	if len(d.pendingFrames) != maxPendingOutboundFrames {
		t.Fatalf("expected %d pending frames, got %d", maxPendingOutboundFrames, len(d.pendingFrames))
	}

	// Adding one more durable frame must evict the oldest non-CommandResult (index 1), preserving cmd-res-keep.
	_, _ = d.sendActiveOrQueue(protocol.FrameTurnResult, "turn-newest", map[string]any{"idx": 999}, true)
	if len(d.pendingFrames) != maxPendingOutboundFrames {
		t.Fatalf("expected capped pending frames %d, got %d", maxPendingOutboundFrames, len(d.pendingFrames))
	}
	if d.pendingFrames[0].frameID != "cmd-res-keep" {
		t.Fatalf("expected oldest CommandResult preserved at front, got %+v", d.pendingFrames[0])
	}
	if d.pendingFrames[len(d.pendingFrames)-1].frameID != "turn-newest" {
		t.Fatalf("expected newest frame appended at tail, got %+v", d.pendingFrames[len(d.pendingFrames)-1])
	}

	// When all entries are CommandResult, drop oldest (index 0).
	d.pendingFrames = nil
	for i := 0; i < maxPendingOutboundFrames; i++ {
		_, _ = d.sendActiveOrQueue(protocol.FrameCommandResult, "cmd-"+strings.Repeat("x", 0)+string(rune('0'+(i%10))), i, true)
	}
	d.pendingFrames[0].frameID = "cmd-oldest"
	_, _ = d.sendActiveOrQueue(protocol.FrameCommandResult, "cmd-overflow", "last", true)
	if len(d.pendingFrames) != maxPendingOutboundFrames {
		t.Fatalf("expected capped pending frames %d, got %d", maxPendingOutboundFrames, len(d.pendingFrames))
	}
	if d.pendingFrames[0].frameID == "cmd-oldest" || d.pendingFrames[len(d.pendingFrames)-1].frameID != "cmd-overflow" {
		t.Fatalf("expected oldest CommandResult evicted when queue full of CommandResults; head=%q tail=%q",
			d.pendingFrames[0].frameID, d.pendingFrames[len(d.pendingFrames)-1].frameID)
	}
}
