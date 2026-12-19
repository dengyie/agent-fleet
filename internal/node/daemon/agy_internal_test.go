package daemon

import (
	"context"
	"errors"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/coder/websocket"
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

func TestDaemonWSPingKeepaliveAndTimeoutDetection(t *testing.T) {
	if wsPingInterval != 20*time.Second || wsPingTimeout != 15*time.Second || writeTimeout != 20*time.Second {
		t.Fatalf("unexpected WS keepalive/write defaults: interval=%v timeout=%v write=%v", wsPingInterval, wsPingTimeout, writeTimeout)
	}

	dir := t.TempDir()
	t.Setenv("AGF_CLAUDE_HOME", filepath.Join(dir, "claude-home"))
	t.Setenv("AGF_CODEX_HOME", filepath.Join(dir, "codex-home"))
	t.Setenv("AGF_HERMES_HOME", filepath.Join(dir, "hermes-home"))
	t.Setenv("AGF_ZCODE_HOME", filepath.Join(dir, "zcode-home"))
	t.Setenv("AGF_AGY_SLOTS_DIR", filepath.Join(dir, "agy-slots"))
	t.Setenv("AGF_AGY_DEFAULT_HOME", filepath.Join(dir, "agy-default"))
	t.Setenv("AGF_AGY_NATIVE_HOME", filepath.Join(dir, "agy-native"))

	_, nodePriv, err := protocol.GenerateKeyPair()
	if err != nil {
		t.Fatalf("GenerateKeyPair node: %v", err)
	}
	hubPub, _, err := protocol.GenerateKeyPair()
	if err != nil {
		t.Fatalf("GenerateKeyPair hub: %v", err)
	}
	keyPath := filepath.Join(dir, "node.key")
	if err := protocol.SavePrivateKey(keyPath, nodePriv); err != nil {
		t.Fatalf("SavePrivateKey: %v", err)
	}

	// 1. Healthy server that keeps reading (coder/websocket responds to RFC 6455 Ping automatically):
	// session stays alive across multiple ping intervals.
	var mu sync.Mutex
	var conns []*websocket.Conn
	healthyHandler := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		conn, acceptErr := websocket.Accept(w, r, nil)
		if acceptErr != nil {
			return
		}
		mu.Lock()
		conns = append(conns, conn)
		mu.Unlock()
		defer conn.CloseNow()

		for {
			if _, _, rerr := conn.Read(r.Context()); rerr != nil {
				return
			}
		}
	})
	healthySrv := httptest.NewServer(healthyHandler)
	t.Cleanup(func() {
		mu.Lock()
		for _, c := range conns {
			_ = c.CloseNow()
		}
		mu.Unlock()
		healthySrv.Close()
	})

	cfg := &nodecfg.NodeConfig{
		HubURL:         healthySrv.URL,
		NodeID:         "node-ping-1",
		NodeName:       "ping-box",
		PrivateKeyPath: keyPath,
		HubPublicKey:   protocol.EncodePublicKey(hubPub),
		ProxyMode:      nodecfg.ProxyModeDirect,
	}
	d, err := New(cfg, "0.1.0-test")
	if err != nil {
		t.Fatalf("New daemon: %v", err)
	}
	defer d.Close()
	d.wsPingInterval = 20 * time.Millisecond
	d.wsPingTimeout = 80 * time.Millisecond

	sessCtx, cancelSess := context.WithTimeout(context.Background(), 120*time.Millisecond)
	defer cancelSess()
	if err := d.runSession(sessCtx); !errors.Is(err, context.DeadlineExceeded) && sessCtx.Err() == nil {
		t.Fatalf("expected healthy session to stay connected across multiple pings until ctx deadline, got err=%v", err)
	}

	// 2. Half-open / stalled peer that reads FrameHello and then stops reading (never replies Pong):
	// runSession must return a websocket ping timeout error promptly.
	helloSeen := make(chan struct{}, 1)
	releaseStalled := make(chan struct{})
	stalledSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		conn, acceptErr := websocket.Accept(w, r, nil)
		if acceptErr != nil {
			return
		}
		defer conn.CloseNow()

		// Read FrameHello, then stop reading so RFC 6455 Ping frames go unanswered.
		if _, _, rerr := conn.Read(r.Context()); rerr != nil {
			return
		}
		select {
		case helloSeen <- struct{}{}:
		default:
		}
		<-releaseStalled
	}))
	t.Cleanup(func() {
		close(releaseStalled)
		stalledSrv.Close()
	})

	cfgStalled := &nodecfg.NodeConfig{
		HubURL:         stalledSrv.URL,
		NodeID:         "node-ping-2",
		NodeName:       "ping-box-stalled",
		PrivateKeyPath: keyPath,
		HubPublicKey:   protocol.EncodePublicKey(hubPub),
		ProxyMode:      nodecfg.ProxyModeDirect,
	}
	dStalled, err := New(cfgStalled, "0.1.0-test")
	if err != nil {
		t.Fatalf("New stalled daemon: %v", err)
	}
	defer dStalled.Close()
	dStalled.wsPingInterval = 20 * time.Millisecond
	dStalled.wsPingTimeout = 50 * time.Millisecond

	stalledCtx, cancelStalled := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancelStalled()
	err = dStalled.runSession(stalledCtx)
	if err == nil || !strings.Contains(err.Error(), "websocket ping") {
		t.Fatalf("expected websocket ping error from stalled peer, got %v", err)
	}
	select {
	case <-helloSeen:
	default:
		t.Fatal("expected stalled peer to receive FrameHello before ping timeout")
	}
}

func TestDaemonEmitSessionSyncChunkingAndCancel(t *testing.T) {
	if maxSessionsPerSyncFrame != 25 {
		t.Fatalf("maxSessionsPerSyncFrame = %d, want 25", maxSessionsPerSyncFrame)
	}

	var mu sync.Mutex
	var received []protocol.SessionSyncPayload
	frameCh := make(chan protocol.SessionSyncPayload, 16)

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		conn, err := websocket.Accept(w, r, nil)
		if err != nil {
			return
		}
		defer conn.CloseNow()
		for {
			_, raw, rerr := conn.Read(r.Context())
			if rerr != nil {
				return
			}
			f, ferr := protocol.DecodeFrame(raw)
			if ferr != nil || f.Type != protocol.FrameSessionSync {
				continue
			}
			p, perr := protocol.DecodePayload[protocol.SessionSyncPayload](f)
			if perr != nil {
				continue
			}
			mu.Lock()
			received = append(received, p)
			mu.Unlock()
			frameCh <- p
		}
	}))
	defer srv.Close()

	wsURL := "ws" + strings.TrimPrefix(srv.URL, "http")
	wsCtx, cancelWS := context.WithCancel(context.Background())
	defer cancelWS()
	conn, _, err := websocket.Dial(wsCtx, wsURL, nil)
	if err != nil {
		t.Fatalf("websocket.Dial: %v", err)
	}
	defer conn.CloseNow()

	d := &Daemon{
		cfg: &nodecfg.NodeConfig{NodeID: "node-chunk-1"},
	}
	sessCtx, cancelSess := context.WithCancel(wsCtx)
	defer cancelSess()
	d.setActiveSession(sessCtx, &sessionConn{conn: conn})

	makeEntries := func(n int) []protocol.SessionSyncEntry {
		entries := make([]protocol.SessionSyncEntry, n)
		for i := 0; i < n; i++ {
			entries[i] = protocol.SessionSyncEntry{
				NativeID: fmt.Sprintf("nat-%03d", i),
				Engine:   protocol.EngineClaudeCode,
				Status:   protocol.StatusIdle,
			}
		}
		return entries
	}
	slots := []protocol.AGYSlotSummary{{Slot: 1, LoggedIn: true, AccountHint: "a@example.com"}}

	// 1. <= 25 sessions emits a single frame with AGYSlots intact.
	if err := d.emitSessionSync(protocol.SessionSyncPayload{
		Sessions: makeEntries(10),
		AGYSlots: slots,
	}); err != nil {
		t.Fatalf("single-chunk emitSessionSync returned unexpected error: %v", err)
	}
	select {
	case p := <-frameCh:
		if p.NodeID != "node-chunk-1" || len(p.Sessions) != 10 || len(p.AGYSlots) != 1 {
			t.Fatalf("unexpected single-chunk sync payload: %+v", p)
		}
	case <-time.After(2 * time.Second):
		t.Fatal("timed out waiting for single-chunk session_sync")
	}

	// 2. 55 sessions splits into chunks [25, 25, 5], attaching AGYSlots ONLY on final chunk.
	mu.Lock()
	received = nil
	mu.Unlock()

	if err := d.emitSessionSync(protocol.SessionSyncPayload{
		Sessions: makeEntries(55),
		AGYSlots: slots,
	}); err != nil {
		t.Fatalf("3-chunk emitSessionSync returned unexpected error: %v", err)
	}
	for i := 0; i < 3; i++ {
		select {
		case <-frameCh:
		case <-time.After(2 * time.Second):
			t.Fatalf("timed out waiting for chunk %d", i)
		}
	}

	mu.Lock()
	got := append([]protocol.SessionSyncPayload(nil), received...)
	mu.Unlock()
	if len(got) != 3 {
		t.Fatalf("expected 3 chunked frames for 55 sessions, got %d", len(got))
	}
	wantSizes := []int{25, 25, 5}
	var allIDs []string
	for i, chunk := range got {
		if len(chunk.Sessions) != wantSizes[i] {
			t.Fatalf("chunk %d len(Sessions) = %d, want %d", i, len(chunk.Sessions), wantSizes[i])
		}
		if i < 2 && len(chunk.AGYSlots) != 0 {
			t.Fatalf("chunk %d unexpectedly carried AGYSlots: %+v", i, chunk.AGYSlots)
		}
		if i == 2 && len(chunk.AGYSlots) != 1 {
			t.Fatalf("final chunk missing AGYSlots: %+v", chunk.AGYSlots)
		}
		for _, s := range chunk.Sessions {
			allIDs = append(allIDs, s.NativeID)
		}
	}
	if len(allIDs) != 55 || allIDs[0] != "nat-000" || allIDs[54] != "nat-054" {
		t.Fatalf("chunked session IDs out of order or incomplete: len=%d first=%v last=%v", len(allIDs), allIDs[0], allIDs[len(allIDs)-1])
	}

	// 3. Canceled activeCtx aborts chunk & single-chunk emission and returns an error.
	cancelSess()
	if err := d.emitSessionSync(protocol.SessionSyncPayload{
		Sessions: makeEntries(60),
		AGYSlots: slots,
	}); err == nil {
		t.Fatal("expected non-nil error from multi-chunk emitSessionSync after sessCtx cancel")
	}
	if err := d.emitSessionSync(protocol.SessionSyncPayload{
		Sessions: makeEntries(5),
		AGYSlots: slots,
	}); err == nil {
		t.Fatal("expected non-nil error from single-chunk emitSessionSync after sessCtx cancel")
	}

	// 4. Nil activeConn returns non-nil error for both single-chunk and multi-chunk sends.
	d.setActiveSession(context.Background(), nil)
	if err := d.emitSessionSync(protocol.SessionSyncPayload{
		Sessions: makeEntries(5),
		AGYSlots: slots,
	}); err == nil {
		t.Fatal("expected non-nil error from single-chunk emitSessionSync when activeConn is nil")
	}
	if err := d.emitSessionSync(protocol.SessionSyncPayload{
		Sessions: makeEntries(60),
		AGYSlots: slots,
	}); err == nil {
		t.Fatal("expected non-nil error from multi-chunk emitSessionSync when activeConn is nil")
	}
	select {
	case extra := <-frameCh:
		t.Fatalf("expected no frames emitted after sessCtx cancel / nil activeConn, got %+v", extra)
	case <-time.After(80 * time.Millisecond):
	}
}

func TestDaemonRunResetsSystemPreferenceOnShortLivedError(t *testing.T) {
	dir := t.TempDir()
	t.Setenv("AGF_CLAUDE_HOME", filepath.Join(dir, "claude-home"))
	t.Setenv("AGF_CODEX_HOME", filepath.Join(dir, "codex-home"))
	t.Setenv("AGF_HERMES_HOME", filepath.Join(dir, "hermes-home"))
	t.Setenv("AGF_ZCODE_HOME", filepath.Join(dir, "zcode-home"))
	t.Setenv("AGF_AGY_SLOTS_DIR", filepath.Join(dir, "agy-slots"))
	t.Setenv("AGF_AGY_DEFAULT_HOME", filepath.Join(dir, "agy-default"))
	t.Setenv("AGF_AGY_NATIVE_HOME", filepath.Join(dir, "agy-native"))

	_, nodePriv, err := protocol.GenerateKeyPair()
	if err != nil {
		t.Fatal(err)
	}
	hubPub, _, err := protocol.GenerateKeyPair()
	if err != nil {
		t.Fatal(err)
	}
	keyPath := filepath.Join(dir, "node.key")
	if err := protocol.SavePrivateKey(keyPath, nodePriv); err != nil {
		t.Fatal(err)
	}

	// Server accepts WS, reads Hello, and immediately closes with an abnormal error
	// so runSession fails in < 10m.
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		conn, acceptErr := websocket.Accept(w, r, nil)
		if acceptErr != nil {
			return
		}
		_, _, _ = conn.Read(r.Context())
		_ = conn.Close(websocket.StatusInternalError, "forced short-lived failure")
	}))
	defer srv.Close()

	cfg := &nodecfg.NodeConfig{
		HubURL:         srv.URL,
		NodeID:         "node-reset-pref-1",
		NodeName:       "reset-pref-box",
		PrivateKeyPath: keyPath,
		HubPublicKey:   protocol.EncodePublicKey(hubPub),
		ProxyMode:      nodecfg.ProxyModeAuto,
	}
	d, err := New(cfg, "0.1.0-test")
	if err != nil {
		t.Fatalf("New daemon: %v", err)
	}
	defer d.Close()

	d.transport.remember(nodecfg.ProxyModeSystem)
	if got := d.transport.EffectiveMode(); got != nodecfg.ProxyModeSystem {
		t.Fatalf("EffectiveMode before Run = %q, want %q", got, nodecfg.ProxyModeSystem)
	}

	runCtx, cancelRun := context.WithCancel(context.Background())
	runDone := make(chan error, 1)
	go func() {
		runDone <- d.Run(runCtx)
	}()

	deadline := time.Now().Add(3 * time.Second)
	resetObserved := false
	for time.Now().Before(deadline) {
		if d.transport.EffectiveMode() == nodecfg.ProxyModeAuto {
			resetObserved = true
			break
		}
		time.Sleep(10 * time.Millisecond)
	}
	cancelRun()
	if err := <-runDone; err != nil {
		t.Fatalf("Daemon.Run returned error: %v", err)
	}
	if !resetObserved {
		t.Fatalf("expected Daemon.Run to reset system preference back to auto after short-lived error; got %q", d.transport.EffectiveMode())
	}
}
