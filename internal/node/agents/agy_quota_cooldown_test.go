package agents

import (
	"context"
	"os"
	"path/filepath"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

func setupLoggedInAGYTestSlots(t *testing.T, slots ...int) string {
	t.Helper()
	slotsRoot := filepath.Join(t.TempDir(), "agy-slots")
	defaultHome := t.TempDir()
	t.Setenv("AGF_AGY_SLOTS_DIR", slotsRoot)
	t.Setenv("AGF_AGY_DEFAULT_HOME", defaultHome)
	t.Setenv("AGF_AGY_BIN", filepath.Join(t.TempDir(), "missing-agy"))
	t.Setenv("AGF_CLAUDE_HOME", t.TempDir())
	t.Setenv("AGF_CODEX_HOME", t.TempDir())
	t.Setenv("AGF_HERMES_HOME", t.TempDir())
	t.Setenv("AGF_ZCODE_HOME", t.TempDir())
	t.Setenv("AGF_ZCODE_BRIDGE_FILE", filepath.Join(t.TempDir(), "missing.json"))

	for _, slot := range slots {
		var cliDir string
		if slot == 0 {
			cliDir = filepath.Join(defaultHome, ".gemini", "antigravity-cli")
		} else {
			var err error
			cliDir, err = AGYSlotCLIDir(slot)
			if err != nil {
				t.Fatalf("AGYSlotCLIDir(%d): %v", slot, err)
			}
		}
		if err := os.MkdirAll(cliDir, 0o700); err != nil {
			t.Fatalf("mkdir slot %d cli dir: %v", slot, err)
		}
		if err := os.WriteFile(filepath.Join(cliDir, "antigravity-oauth-token"), []byte(`{"id_token_email":"u@example.com"}`), 0o600); err != nil {
			t.Fatalf("write slot %d token: %v", slot, err)
		}
	}
	return defaultHome
}

func TestIsAGYQuotaFreshEdgeCases(t *testing.T) {
	now := time.Date(2026, 12, 16, 12, 0, 0, 0, time.UTC)
	cooldown := 12 * time.Minute

	if isAGYQuotaFresh(nil, now, cooldown) {
		t.Fatal("nil quota must not be fresh")
	}
	if isAGYQuotaFresh(&protocol.AGYSlotQuota{UpdatedAt: now.Add(-time.Minute)}, now, 0) {
		t.Fatal("zero cooldown must return false")
	}
	if isAGYQuotaFresh(&protocol.AGYSlotQuota{UpdatedAt: now.Add(-time.Minute)}, now, -time.Second) {
		t.Fatal("negative cooldown must return false")
	}
	if isAGYQuotaFresh(&protocol.AGYSlotQuota{}, now, cooldown) {
		t.Fatal("zero UpdatedAt must not be fresh")
	}
	// Clock skew safeguard: >2m in the future is treated as stale/untrusted.
	if isAGYQuotaFresh(&protocol.AGYSlotQuota{UpdatedAt: now.Add(2*time.Minute + time.Second)}, now, cooldown) {
		t.Fatal("UpdatedAt > now+2m must return false (clock skew safeguard)")
	}
	// Small forward skew within 2m remains fresh.
	if !isAGYQuotaFresh(&protocol.AGYSlotQuota{UpdatedAt: now.Add(90 * time.Second)}, now, cooldown) {
		t.Fatal("UpdatedAt within +2m skew should remain fresh")
	}
	// Non-UTC timezone conversion.
	locPlus8 := time.FixedZone("UTC+8", 8*3600)
	updatedPlus8 := now.Add(-5 * time.Minute).In(locPlus8)
	if !isAGYQuotaFresh(&protocol.AGYSlotQuota{UpdatedAt: updatedPlus8}, now, cooldown) {
		t.Fatal("5m old timestamp in UTC+8 must be fresh")
	}
	// Exact cooldown boundary is stale (not strictly less than cooldown).
	if isAGYQuotaFresh(&protocol.AGYSlotQuota{UpdatedAt: now.Add(-cooldown)}, now, cooldown) {
		t.Fatal("UpdatedAt exactly at cooldown boundary must be stale")
	}
	if isAGYQuotaFresh(&protocol.AGYSlotQuota{UpdatedAt: now.Add(-cooldown - time.Second)}, now, cooldown) {
		t.Fatal("UpdatedAt older than cooldown must be stale")
	}
}

func TestRefreshAGYQuotaAutoWithCooldownAndManualOverride(t *testing.T) {
	setupLoggedInAGYTestSlots(t, 0, 1, 2, 3, 4, 5)

	fixedNow := time.Date(2026, 12, 16, 12, 30, 0, 0, time.UTC)
	origNowFn := agyQuotaNowFn
	origProbeFn := agyProbeSlotQuotaFn
	origJitterFn := agyQuotaProbeJitterFn
	t.Cleanup(func() {
		agyQuotaNowFn = origNowFn
		agyProbeSlotQuotaFn = origProbeFn
		agyQuotaProbeJitterFn = origJitterFn
	})

	agyQuotaNowFn = func() time.Time { return fixedNow }
	agyQuotaProbeJitterFn = func(context.Context, int) error { return nil }

	// Slot 0: fresh (5m ago) -> skip
	// Slot 1: fresh (11m59s ago) -> skip
	// Slot 2: paused (ineligible, 30m ago) -> skip
	// Slot 3: paused (auth_failed, 30m ago) -> skip
	// Slot 4: stale (12m ago) -> probe
	// Slot 5: missing from cache -> probe
	if err := SaveQuotaCache(map[int]*protocol.AGYSlotQuota{
		0: {Status: "ok", Gemini5h: &protocol.AGYQuotaBucket{Pct: 90}, UpdatedAt: fixedNow.Add(-5 * time.Minute)},
		1: {Status: "ok", Gemini5h: &protocol.AGYQuotaBucket{Pct: 80}, UpdatedAt: fixedNow.Add(-11*time.Minute - 59*time.Second)},
		2: {Status: "ineligible", Message: "TOS disabled", UpdatedAt: fixedNow.Add(-30 * time.Minute)},
		3: {Status: "auth_failed", Message: "invalid_grant", UpdatedAt: fixedNow.Add(-30 * time.Minute)},
		4: {Status: "ok", Gemini5h: &protocol.AGYQuotaBucket{Pct: 50}, UpdatedAt: fixedNow.Add(-12 * time.Minute)},
	}); err != nil {
		t.Fatalf("SaveQuotaCache: %v", err)
	}

	var mu sync.Mutex
	var probed []int
	agyProbeSlotQuotaFn = func(_ context.Context, slot int) *protocol.AGYSlotQuota {
		mu.Lock()
		probed = append(probed, slot)
		mu.Unlock()
		return &protocol.AGYSlotQuota{
			Status:    "ok",
			Gemini5h:  &protocol.AGYQuotaBucket{Pct: 95},
			UpdatedAt: fixedNow,
		}
	}

	if _, err := RefreshAGYQuotaAutoWithCooldown(context.Background(), 0, 12*time.Minute); err != nil {
		t.Fatalf("RefreshAGYQuotaAutoWithCooldown: %v", err)
	}
	if len(probed) != 2 || probed[0] != 4 || probed[1] != 5 {
		t.Fatalf("RefreshAGYQuotaAutoWithCooldown probed %v, want [4 5]", probed)
	}

	// Verify fresh slots retained their cached values and newly probed slots updated.
	cache := LoadQuotaCache()
	if cache[0] == nil || cache[0].Gemini5h == nil || cache[0].Gemini5h.Pct != 90 {
		t.Fatalf("slot 0 cache unexpectedly altered: %+v", cache[0])
	}
	if cache[1] == nil || cache[1].Gemini5h == nil || cache[1].Gemini5h.Pct != 80 {
		t.Fatalf("slot 1 cache unexpectedly altered: %+v", cache[1])
	}
	if cache[4] == nil || cache[4].Gemini5h == nil || cache[4].Gemini5h.Pct != 95 {
		t.Fatalf("slot 4 should be refreshed to 95%%, got %+v", cache[4])
	}
	if cache[5] == nil || cache[5].Gemini5h == nil || cache[5].Gemini5h.Pct != 95 {
		t.Fatalf("slot 5 should be refreshed to 95%%, got %+v", cache[5])
	}

	// Manual RefreshAGYQuota / RefreshAGYQuotaSlot / RefreshAGYQuotaAuto ignore cooldown and probe anyway.
	probed = nil
	if _, err := RefreshAGYQuota(context.Background(), 1); err != nil {
		t.Fatalf("manual RefreshAGYQuota(1): %v", err)
	}
	if len(probed) != 1 || probed[0] != 1 {
		t.Fatalf("manual RefreshAGYQuota(1) probed %v, want [1]", probed)
	}

	probed = nil
	if _, err := RefreshAGYQuotaSlot(context.Background(), 0); err != nil {
		t.Fatalf("manual RefreshAGYQuotaSlot(0): %v", err)
	}
	if len(probed) != 1 || probed[0] != 0 {
		t.Fatalf("manual RefreshAGYQuotaSlot(0) probed %v, want [0]", probed)
	}

	probed = nil
	if _, err := RefreshAGYQuotaAuto(context.Background(), 0); err != nil {
		t.Fatalf("RefreshAGYQuotaAuto(0): %v", err)
	}
	if len(probed) != 4 || probed[0] != 0 || probed[1] != 1 || probed[2] != 4 || probed[3] != 5 {
		t.Fatalf("RefreshAGYQuotaAuto (no cooldown) probed %v, want [0 1 4 5]", probed)
	}
}

func TestSyncerPeriodicAGYQuotaCooldownAcrossReconnectsAndRestarts(t *testing.T) {
	setupLoggedInAGYTestSlots(t, 1)

	var clockMu sync.Mutex
	curNow := time.Date(2026, 12, 16, 13, 0, 0, 0, time.UTC)
	getNow := func() time.Time {
		clockMu.Lock()
		defer clockMu.Unlock()
		return curNow
	}
	setNow := func(next time.Time) {
		clockMu.Lock()
		curNow = next
		clockMu.Unlock()
	}

	origNowFn := agyQuotaNowFn
	origProbeFn := agyProbeSlotQuotaFn
	origJitterFn := agyQuotaProbeJitterFn
	origInitDelayFn := initialAGYQuotaDelayFn
	t.Cleanup(func() {
		agyQuotaNowFn = origNowFn
		agyProbeSlotQuotaFn = origProbeFn
		agyQuotaProbeJitterFn = origJitterFn
		initialAGYQuotaDelayFn = origInitDelayFn
	})

	agyQuotaNowFn = getNow
	agyQuotaProbeJitterFn = func(context.Context, int) error { return nil }
	initialAGYQuotaDelayFn = func() time.Duration { return 10 * time.Millisecond }

	var probeCount atomic.Int32
	agyProbeSlotQuotaFn = func(_ context.Context, slot int) *protocol.AGYSlotQuota {
		probeCount.Add(1)
		return &protocol.AGYSlotQuota{
			Status:    "ok",
			Gemini5h:  &protocol.AGYQuotaBucket{Pct: 77},
			UpdatedAt: getNow(),
		}
	}

	cfg := &config.NodeConfig{}
	cfg.ApplyDefaults()
	mgr := NewManager(cfg)
	syncer := NewSyncer(mgr, "node-cooldown-1", func(protocol.SessionSyncPayload) {})
	syncer.SetInterval(time.Hour)
	syncer.agyAvailableFn = func() bool { return true }

	if got := syncer.periodicAGYQuotaCooldown(); got != 12*time.Minute {
		t.Fatalf("default periodicAGYQuotaCooldown() = %v, want 12m", got)
	}

	// Session 1: initial delay triggers probe once and writes disk quota-cache.json with UpdatedAt = curNow.
	ctx1, cancel1 := context.WithCancel(context.Background())
	done1 := make(chan error, 1)
	go func() { done1 <- syncer.Run(ctx1) }()

	deadline := time.Now().Add(2 * time.Second)
	for probeCount.Load() < 1 && time.Now().Before(deadline) {
		time.Sleep(5 * time.Millisecond)
	}
	cancel1()
	if err := <-done1; err != nil {
		t.Fatalf("Syncer.Run session 1 error: %v", err)
	}
	if probeCount.Load() != 1 {
		t.Fatalf("expected 1 probe in session 1, got %d", probeCount.Load())
	}

	// Simulate WS reconnect 90s later (< 12m cooldown): Session 2 must NOT re-probe slot 1.
	setNow(getNow().Add(90 * time.Second))
	ctx2, cancel2 := context.WithCancel(context.Background())
	done2 := make(chan error, 1)
	go func() { done2 <- syncer.Run(ctx2) }()
	time.Sleep(60 * time.Millisecond)
	cancel2()
	if err := <-done2; err != nil {
		t.Fatalf("Syncer.Run session 2 error: %v", err)
	}
	if probeCount.Load() != 1 {
		t.Fatalf("expected reconnect within cooldown not to re-probe, got probeCount=%d", probeCount.Load())
	}

	// Simulate daemon process restart (fresh Syncer instance) 5m after original probe: still skips via disk quota-cache.json.
	setNow(getNow().Add(3*time.Minute + 30*time.Second))
	restartedSyncer := NewSyncer(mgr, "node-cooldown-1", func(protocol.SessionSyncPayload) {})
	restartedSyncer.SetInterval(time.Hour)
	restartedSyncer.agyAvailableFn = func() bool { return true }
	ctx3, cancel3 := context.WithCancel(context.Background())
	done3 := make(chan error, 1)
	go func() { done3 <- restartedSyncer.Run(ctx3) }()
	time.Sleep(60 * time.Millisecond)
	cancel3()
	if err := <-done3; err != nil {
		t.Fatalf("Syncer.Run session 3 (restarted) error: %v", err)
	}
	if probeCount.Load() != 1 {
		t.Fatalf("expected process restart within cooldown not to re-probe, got probeCount=%d", probeCount.Load())
	}

	// Advance clock past 12m cooldown (total elapsed 12m01s): next Run probes once.
	setNow(getNow().Add(7*time.Minute + 1*time.Second))
	ctx4, cancel4 := context.WithCancel(context.Background())
	done4 := make(chan error, 1)
	go func() { done4 <- restartedSyncer.Run(ctx4) }()
	deadline = time.Now().Add(2 * time.Second)
	for probeCount.Load() < 2 && time.Now().Before(deadline) {
		time.Sleep(5 * time.Millisecond)
	}
	cancel4()
	if err := <-done4; err != nil {
		t.Fatalf("Syncer.Run session 4 error: %v", err)
	}
	if probeCount.Load() != 2 {
		t.Fatalf("expected probe after cooldown elapsed, got probeCount=%d", probeCount.Load())
	}

	// Verify test hooks (refreshPeriodicAGYQuotaFn / refreshAGYQuotaFn) still run even when cache is fresh.
	var customPeriodicCalls atomic.Int32
	hookSyncer := NewSyncer(mgr, "node-hook-1", func(protocol.SessionSyncPayload) {})
	hookSyncer.agyAvailableFn = func() bool { return true }
	hookSyncer.refreshPeriodicAGYQuotaFn = func(context.Context) ([]protocol.AGYSlotSummary, error) {
		customPeriodicCalls.Add(1)
		return ListAGYSlots(), nil
	}
	hookSyncer.refreshPeriodicAGYQuotas(context.Background())
	if customPeriodicCalls.Load() != 1 {
		t.Fatalf("expected custom refreshPeriodicAGYQuotaFn hook to execute even with fresh cache, got %d", customPeriodicCalls.Load())
	}

	var customRefreshCalls atomic.Int32
	hookSyncer.refreshPeriodicAGYQuotaFn = nil
	hookSyncer.refreshAGYQuotaFn = func(context.Context, int) ([]protocol.AGYSlotSummary, error) {
		customRefreshCalls.Add(1)
		return ListAGYSlots(), nil
	}
	hookSyncer.refreshPeriodicAGYQuotas(context.Background())
	if customRefreshCalls.Load() != 1 {
		t.Fatalf("expected custom refreshAGYQuotaFn hook to execute even with fresh cache, got %d", customRefreshCalls.Load())
	}

	// Sub-minute custom quotaInterval disables cooldown for fast unit tests.
	fastSyncer := NewSyncer(mgr, "node-fast", func(protocol.SessionSyncPayload) {})
	fastSyncer.mu.Lock()
	fastSyncer.quotaInterval = 50 * time.Millisecond
	fastSyncer.mu.Unlock()
	if got := fastSyncer.periodicAGYQuotaCooldown(); got != 0 {
		t.Fatalf("expected periodicAGYQuotaCooldown() == 0 for sub-minute quotaInterval, got %v", got)
	}
}
