package agents

import (
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestAGYSlotConfigPersistenceValidationRedactionAndEnv(t *testing.T) {
	slotsRoot := filepath.Join(t.TempDir(), "agy-slots")
	defaultHome := t.TempDir()
	t.Setenv("AGF_AGY_SLOTS_DIR", slotsRoot)
	t.Setenv("AGF_AGY_DEFAULT_HOME", defaultHome)
	t.Setenv("HTTP_PROXY", "http://ambient:pass@10.0.0.1:8080")
	t.Setenv("HTTPS_PROXY", "http://ambient:pass@10.0.0.1:8080")
	t.Setenv("ALL_PROXY", "socks5://ambient:pass@10.0.0.1:1080")
	t.Setenv("http_proxy", "http://ambient:pass@10.0.0.1:8080")
	t.Setenv("https_proxy", "http://ambient:pass@10.0.0.1:8080")
	t.Setenv("all_proxy", "socks5://ambient:pass@10.0.0.1:1080")

	// Validation errors.
	badCases := []protocol.AGYSetSlotConfigArgs{
		{Slot: 0, AuthMethod: "oauth-personal"},
		{Slot: 11, AuthMethod: "oauth-personal"},
		{Slot: 1, AuthMethod: "unknown-method"},
		{Slot: 1, ProxyURL: "ftp://proxy.example.com:21"},
		{Slot: 1, ProxyURL: "http://:8080"},
		{Slot: 1, ProxyURL: "http://proxy.example.com\n"},
		{Slot: 1, GCPProject: "proj\r\nid"},
		{Slot: 1, GCPLocation: "us-central1\x00"},
	}
	for _, tc := range badCases {
		if err := ApplyAGYSlotConfig(tc); err == nil {
			t.Fatalf("expected ApplyAGYSlotConfig to reject %+v", tc)
		}
	}

	// Set gemini-api-key + proxy on slot 2.
	if err := ApplyAGYSlotConfig(protocol.AGYSetSlotConfigArgs{
		Slot:       2,
		AuthMethod: "gemini-api-key",
		APIKey:     "AIzaSyTestSecretKey9876",
		ProxyURL:   "socks5h://alice:s3cr3tPass@127.0.0.1:1080",
	}); err != nil {
		t.Fatalf("ApplyAGYSlotConfig slot 2 failed: %v", err)
	}

	// Verify file permissions on POSIX.
	settingsFile := filepath.Join(slotsRoot, "slot-settings.json")
	info, err := os.Stat(settingsFile)
	if err != nil {
		t.Fatalf("stat slot-settings.json: %v", err)
	}
	if runtime.GOOS != "windows" && info.Mode().Perm() != 0o600 {
		t.Fatalf("slot-settings.json perm = %o, want 0600", info.Mode().Perm())
	}

	// Partial update of auth_method / gcp_project must preserve existing APIKey & ProxyURL.
	if err := ApplyAGYSlotConfig(protocol.AGYSetSlotConfigArgs{
		Slot:        2,
		AuthMethod:  "agent-platform",
		GCPProject:  "my-gcp-proj",
		GCPLocation: "us-central1",
	}); err != nil {
		t.Fatalf("partial ApplyAGYSlotConfig failed: %v", err)
	}

	cfg2 := GetAGYSlotConfig(2)
	if cfg2.AuthMethod != "agent-platform" || cfg2.APIKey != "AIzaSyTestSecretKey9876" ||
		cfg2.GCPProject != "my-gcp-proj" || cfg2.GCPLocation != "us-central1" ||
		cfg2.ProxyURL != "socks5h://alice:s3cr3tPass@127.0.0.1:1080" {
		t.Fatalf("unexpected slot 2 config after partial update: %+v", cfg2)
	}

	// RedactProxyURL & MaskAPIKey checks.
	if got := RedactProxyURL("socks5h://alice:s3cr3tPass@127.0.0.1:1080"); got != "socks5h://alice:***@127.0.0.1:1080" {
		t.Fatalf("RedactProxyURL = %q, want socks5h://alice:***@127.0.0.1:1080", got)
	}
	if got := RedactProxyURL("http://127.0.0.1:8080"); got != "http://127.0.0.1:8080" {
		t.Fatalf("RedactProxyURL without auth = %q", got)
	}
	if got := MaskAPIKey("AIzaSyTestSecretKey9876"); got != "***9876" {
		t.Fatalf("MaskAPIKey = %q, want ***9876", got)
	}
	if got := MaskAPIKey("abcd"); got != "***" {
		t.Fatalf("MaskAPIKey short = %q, want ***", got)
	}

	// ListAGYSlots exposes redacted metadata and treats API-key/platform slots as logged in.
	slots := ListAGYSlots()
	if !slots[2].LoggedIn || slots[2].AuthMethod != "agent-platform" || !slots[2].HasAPIKey ||
		!slots[2].ProxyConfigured || slots[2].ProxyRedacted != "socks5h://alice:***@127.0.0.1:1080" ||
		slots[2].AccountHint != "Vertex/Platform (my-gcp-proj)" {
		t.Fatalf("unexpected ListAGYSlots[2]: %+v", slots[2])
	}

	// PrepareAGYProfile injects auth env, settings.json, and slot proxy while stripping ambient proxy.
	profile, env, err := PrepareAGYProfile(2)
	if err != nil {
		t.Fatalf("PrepareAGYProfile(2): %v", err)
	}
	if profile.Auth.AuthMethod != AGYAuthAgentPlatform || profile.ProxyURL != "socks5h://alice:s3cr3tPass@127.0.0.1:1080" {
		t.Fatalf("unexpected profile auth/proxy: %+v", profile)
	}
	envMap := envSliceToMap(env)
	if envMap["GOOGLE_API_KEY"] != "AIzaSyTestSecretKey9876" {
		t.Fatalf("expected GOOGLE_API_KEY injected, got %q", envMap["GOOGLE_API_KEY"])
	}
	if envMap["GEMINI_API_KEY"] != "" {
		t.Fatalf("expected GEMINI_API_KEY empty for agent-platform, got %q", envMap["GEMINI_API_KEY"])
	}
	for _, k := range []string{"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"} {
		if envMap[k] != "socks5h://alice:s3cr3tPass@127.0.0.1:1080" {
			t.Fatalf("expected %s overridden to slot proxy, got %q", k, envMap[k])
		}
	}

	settingsRaw, err := os.ReadFile(profile.SettingsPath)
	if err != nil {
		t.Fatalf("read settings.json: %v", err)
	}
	var settingsDoc struct {
		Auth struct {
			Type string `json:"type"`
		} `json:"auth"`
		GCP struct {
			Project  string `json:"project"`
			Location string `json:"location"`
		} `json:"gcp"`
	}
	if err := json.Unmarshal(settingsRaw, &settingsDoc); err != nil {
		t.Fatalf("unmarshal settings.json: %v", err)
	}
	if settingsDoc.Auth.Type != "agent-platform" || settingsDoc.GCP.Project != "my-gcp-proj" || settingsDoc.GCP.Location != "us-central1" {
		t.Fatalf("unexpected settings.json content: %+v", settingsDoc)
	}

	// buildAGYUsageEnvironment also overrides proxy vars cleanly.
	usageEnv := envSliceToMap(buildAGYUsageEnvironment(os.Environ(), t.TempDir(), true, "", "http://u:p@127.0.0.1:8888"))
	if usageEnv["HTTPS_PROXY"] != "http://u:p@127.0.0.1:8888" || usageEnv["all_proxy"] != "http://u:p@127.0.0.1:8888" {
		t.Fatalf("unexpected usage proxy env: %v", usageEnv)
	}

	// gemini-api-key mode sets GEMINI_API_KEY and AccountHint = "API Key (***xxxx)".
	if err := ApplyAGYSlotConfig(protocol.AGYSetSlotConfigArgs{
		Slot:       3,
		AuthMethod: "gemini-api-key",
		APIKey:     "AIzaSlot3SecretValue4321",
	}); err != nil {
		t.Fatalf("ApplyAGYSlotConfig slot 3: %v", err)
	}
	slots = ListAGYSlots()
	if !slots[3].LoggedIn || slots[3].AccountHint != "API Key (***4321)" {
		t.Fatalf("unexpected slot 3 summary: %+v", slots[3])
	}
	_, env3, err := PrepareAGYProfile(3)
	if err != nil {
		t.Fatalf("PrepareAGYProfile(3): %v", err)
	}
	if envSliceToMap(env3)["GEMINI_API_KEY"] != "AIzaSlot3SecretValue4321" {
		t.Fatalf("expected GEMINI_API_KEY on slot 3")
	}

	// ClearAPIKey and ClearProxy remove secrets while preserving other fields.
	if err := ApplyAGYSlotConfig(protocol.AGYSetSlotConfigArgs{
		Slot:        2,
		ClearAPIKey: true,
		ClearProxy:  true,
	}); err != nil {
		t.Fatalf("clear slot 2 secrets: %v", err)
	}
	cfg2Cleared := GetAGYSlotConfig(2)
	if cfg2Cleared.APIKey != "" || cfg2Cleared.ProxyURL != "" || cfg2Cleared.AuthMethod != "agent-platform" {
		t.Fatalf("unexpected cleared config: %+v", cfg2Cleared)
	}
}

func TestAGYActiveSlotConcurrencyGateAndStartOrSend(t *testing.T) {
	slotsRoot := filepath.Join(t.TempDir(), "agy-slots")
	defaultHome := t.TempDir()
	t.Setenv("AGF_AGY_SLOTS_DIR", slotsRoot)
	t.Setenv("AGF_AGY_DEFAULT_HOME", defaultHome)

	prevMax := GetAGYMaxConcurrentActiveSlots()
	t.Cleanup(func() { SetAGYMaxConcurrentActiveSlots(prevMax) })

	SetAGYMaxConcurrentActiveSlots(0)
	if got := GetAGYMaxConcurrentActiveSlots(); got != 2 {
		t.Fatalf("expected default max concurrent slots 2, got %d", got)
	}
	SetAGYMaxConcurrentActiveSlots(99)
	if got := GetAGYMaxConcurrentActiveSlots(); got != 10 {
		t.Fatalf("expected clamped max concurrent slots 10, got %d", got)
	}
	SetAGYMaxConcurrentActiveSlots(2)

	// Acquire slot 0 and slot 1 (2 distinct slots).
	rel0, err := acquireActiveAGYSlot(0)
	if err != nil {
		t.Fatalf("acquire slot 0: %v", err)
	}
	defer rel0()

	rel1a, err := acquireActiveAGYSlot(1)
	if err != nil {
		t.Fatalf("acquire slot 1 (first): %v", err)
	}
	defer rel1a()

	// Acquiring the same already-active slot 1 again succeeds without consuming another distinct slot.
	rel1b, err := acquireActiveAGYSlot(1)
	if err != nil {
		t.Fatalf("acquire slot 1 (second): %v", err)
	}

	// 3rd distinct slot (slot 2) must fail fast.
	if rel2, err := acquireActiveAGYSlot(2); err == nil {
		rel2()
		t.Fatal("expected 3rd distinct active slot to fail")
	} else if !strings.Contains(err.Error(), "agy_concurrent_slot_limit_reached") {
		t.Fatalf("unexpected gate error: %v", err)
	}

	// AGYAdapter.StartOrSend on slot 2 also fails fast with agy_concurrent_slot_limit_reached.
	adapter := NewAGYAdapter()
	defer adapter.Close()
	if _, err := adapter.StartOrSend(context.Background(), RunOptions{
		SessionID:           "sess-gate-3rd",
		AccountSlot:         2,
		AccountSlotExplicit: true,
		Prompt:              "hello",
	}, nil); err == nil || !strings.Contains(err.Error(), "agy_concurrent_slot_limit_reached") {
		t.Fatalf("expected StartOrSend to enforce active slot gate, got err=%v", err)
	}

	// Idempotent release on rel1b must NOT drop slot 1 completely while rel1a is still held.
	rel1b()
	rel1b()
	if rel2, err := acquireActiveAGYSlot(2); err == nil {
		rel2()
		t.Fatal("expected slot 1 to remain active after releasing duplicate refcount")
	}

	// Releasing rel1a frees slot 1 so slot 2 can now acquire.
	rel1a()
	rel2, err := acquireActiveAGYSlot(2)
	if err != nil {
		t.Fatalf("expected slot 2 to succeed after slot 1 released, got %v", err)
	}
	rel2()
}

func TestRefreshAGYQuotaSequentialJitterAndStaleCachePruning(t *testing.T) {
	slotsRoot := filepath.Join(t.TempDir(), "agy-slots")
	defaultHome := t.TempDir()
	t.Setenv("AGF_AGY_SLOTS_DIR", slotsRoot)
	t.Setenv("AGF_AGY_DEFAULT_HOME", defaultHome)
	t.Setenv("AGF_AGY_BIN", filepath.Join(t.TempDir(), "missing-agy"))

	// Mark slots 1, 3, 5 logged in.
	for _, slot := range []int{1, 3, 5} {
		cliDir, _ := AGYSlotCLIDir(slot)
		if err := os.MkdirAll(cliDir, 0o700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(cliDir, "antigravity-oauth-token"), []byte(`{"id_token_email":"u@example.com"}`), 0o600); err != nil {
			t.Fatal(err)
		}
	}

	// Seed stale quota cache entries for logged-out slot 4 and slot 0 (with no default .gemini dir).
	if err := SaveQuotaCache(map[int]*protocol.AGYSlotQuota{
		0: {Status: "ok", Gemini5h: &protocol.AGYQuotaBucket{Pct: 99}},
		4: {Status: "ok", Gemini5h: &protocol.AGYQuotaBucket{Pct: 50}},
	}); err != nil {
		t.Fatal(err)
	}

	// ListAGYSlots must not return stale cached quota for logged-out slot 4 and must prune it from disk.
	listed := ListAGYSlots()
	if listed[4].LoggedIn || listed[4].Quota != nil {
		t.Fatalf("expected logged-out slot 4 to have nil Quota, got %+v", listed[4])
	}
	if cacheAfterList := LoadQuotaCache(); cacheAfterList[4] != nil {
		t.Fatalf("expected stale slot 4 entry pruned from quota-cache.json, got %+v", cacheAfterList[4])
	}

	// Also verify slot 0 cached quota is preserved when default ~/.gemini dir exists.
	if err := os.MkdirAll(filepath.Join(defaultHome, ".gemini"), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := SaveQuotaCache(map[int]*protocol.AGYSlotQuota{
		0: {Status: "ok", Gemini5h: &protocol.AGYQuotaBucket{Pct: 91}},
		4: {Status: "ok", Gemini5h: &protocol.AGYQuotaBucket{Pct: 50}},
	}); err != nil {
		t.Fatal(err)
	}
	listed = ListAGYSlots()
	if listed[0].Quota == nil || listed[0].Quota.Gemini5h == nil || listed[0].Quota.Gemini5h.Pct != 91 {
		t.Fatalf("expected slot 0 quota preserved when native .gemini dir exists, got %+v", listed[0].Quota)
	}
	if listed[4].Quota != nil {
		t.Fatalf("expected logged-out slot 4 quota filtered out, got %+v", listed[4].Quota)
	}

	// Verify sequential execution (maxConcurrent == 1) and jitter hook calls.
	origProbeFn := agyProbeSlotQuotaFn
	origJitterFn := agyQuotaProbeJitterFn
	prevJitterSec := GetAGYQuotaProbeJitterSeconds()
	t.Cleanup(func() {
		agyProbeSlotQuotaFn = origProbeFn
		agyQuotaProbeJitterFn = origJitterFn
		SetAGYQuotaProbeJitterSeconds(prevJitterSec)
	})

	var activeProbes atomic.Int32
	var maxConcurrent atomic.Int32
	var probedOrder []int
	agyProbeSlotQuotaFn = func(_ context.Context, slot int) *protocol.AGYSlotQuota {
		cur := activeProbes.Add(1)
		for {
			prev := maxConcurrent.Load()
			if cur <= prev || maxConcurrent.CompareAndSwap(prev, cur) {
				break
			}
		}
		time.Sleep(15 * time.Millisecond)
		probedOrder = append(probedOrder, slot)
		activeProbes.Add(-1)
		return &protocol.AGYSlotQuota{Status: "ok", Gemini5h: &protocol.AGYQuotaBucket{Pct: 80}}
	}

	var jitterCalls int
	var jitterArgs []int
	agyQuotaProbeJitterFn = func(_ context.Context, sec int) error {
		jitterCalls++
		jitterArgs = append(jitterArgs, sec)
		return nil
	}

	SetAGYQuotaProbeJitterSeconds(8)
	if _, err := RefreshAGYQuota(context.Background(), 0); err != nil {
		t.Fatalf("RefreshAGYQuota(0): %v", err)
	}
	if maxConcurrent.Load() != 1 {
		t.Fatalf("expected strictly sequential quota probing (maxConcurrent=1), got %d", maxConcurrent.Load())
	}
	if len(probedOrder) != 4 || probedOrder[0] != 0 || probedOrder[1] != 1 || probedOrder[2] != 3 || probedOrder[3] != 5 {
		t.Fatalf("unexpected sequential probed order: %v", probedOrder)
	}
	if jitterCalls != 3 || jitterArgs[0] != 8 || jitterArgs[1] != 8 || jitterArgs[2] != 8 {
		t.Fatalf("expected 3 inter-slot jitter calls with 8s, got calls=%d args=%v", jitterCalls, jitterArgs)
	}

	// DeleteSlotQuotaCache removes only the target slot.
	if err := DeleteSlotQuotaCache(3); err != nil {
		t.Fatalf("DeleteSlotQuotaCache(3): %v", err)
	}
	cache := LoadQuotaCache()
	if cache[3] != nil {
		t.Fatalf("expected slot 3 removed from quota cache, got %+v", cache[3])
	}
	if cache[1] == nil || cache[5] == nil {
		t.Fatalf("expected slots 1 and 5 preserved, got %+v", cache)
	}
}

func TestAGYDiscoverSessionsSkipsHistoryJSONLAndSetsSessionID(t *testing.T) {
	slotsRoot := filepath.Join(t.TempDir(), "agy-slots")
	defaultHome := t.TempDir()
	t.Setenv("AGF_AGY_SLOTS_DIR", slotsRoot)
	t.Setenv("AGF_AGY_DEFAULT_HOME", defaultHome)
	t.Setenv("AGF_AGY_NATIVE_HOME", filepath.Join(t.TempDir(), "missing-native"))

	gemini1, err := AGYSlotGeminiDir(1)
	if err != nil {
		t.Fatal(err)
	}
	sessionsDir := filepath.Join(gemini1, "antigravity-cli", "sessions")
	if err := os.MkdirAll(sessionsDir, 0o700); err != nil {
		t.Fatal(err)
	}

	// Write CLI prompt history file (must be skipped).
	historyPath := filepath.Join(gemini1, "antigravity-cli", "history.jsonl")
	if err := os.WriteFile(historyPath, []byte(`{"role":"user","text":"prompt history entry","timestamp":"2026-12-12T10:00:00Z"}`+"\n"), 0o600); err != nil {
		t.Fatal(err)
	}

	// Write an actual session JSONL whose internal session_id differs from the filename stem.
	repoDir := t.TempDir()
	sessPath := filepath.Join(sessionsDir, "file-stem-abc.jsonl")
	lines := strings.Join([]string{
		`{"session_id":"native-real-id-999","cwd":` + mustJSONString(t, repoDir) + `,"title":"Real AGY Session","role":"user","text":"hello agy","timestamp":"2026-12-12T10:01:00Z"}`,
		`{"role":"assistant","text":"hi there","timestamp":"2026-12-12T10:01:05Z"}`,
	}, "\n") + "\n"
	if err := os.WriteFile(sessPath, []byte(lines), 0o600); err != nil {
		t.Fatal(err)
	}

	adapter := NewAGYAdapter()
	defer adapter.Close()
	discovered, err := adapter.DiscoverSessions(context.Background(), []config.ProjectConfig{{Name: "proj", Path: repoDir}})
	if err != nil {
		t.Fatalf("DiscoverSessions: %v", err)
	}
	if len(discovered) != 1 {
		t.Fatalf("expected exactly 1 session (history.jsonl skipped), got %d: %+v", len(discovered), discovered)
	}
	got := discovered[0]
	if got.NativeID != "native-real-id-999" {
		t.Fatalf("NativeID = %q, want native-real-id-999", got.NativeID)
	}
	if len(got.RecentEvents) != 2 {
		t.Fatalf("expected 2 recent events, got %d", len(got.RecentEvents))
	}
	for i, ev := range got.RecentEvents {
		if ev.SessionID != "native-real-id-999" {
			t.Fatalf("RecentEvents[%d].SessionID = %q, want native-real-id-999", i, ev.SessionID)
		}
	}
}

func TestSyncerAGYQuotaPolicyToggleAndJitteredIntervals(t *testing.T) {
	slotsRoot := filepath.Join(t.TempDir(), "agy-slots")
	defaultHome := t.TempDir()
	t.Setenv("AGF_AGY_SLOTS_DIR", slotsRoot)
	t.Setenv("AGF_AGY_DEFAULT_HOME", defaultHome)
	t.Setenv("AGF_CLAUDE_HOME", t.TempDir())
	t.Setenv("AGF_CODEX_HOME", t.TempDir())
	t.Setenv("AGF_HERMES_HOME", t.TempDir())
	t.Setenv("AGF_ZCODE_HOME", t.TempDir())
	t.Setenv("AGF_ZCODE_BRIDGE_FILE", filepath.Join(t.TempDir(), "missing.json"))

	cliDir1, _ := AGYSlotCLIDir(1)
	if err := os.MkdirAll(cliDir1, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(cliDir1, "antigravity-oauth-token"), []byte(`{"id_token_email":"a@example.com"}`), 0o600); err != nil {
		t.Fatal(err)
	}

	autoFalse := false
	cfg := &config.NodeConfig{}
	if err := cfg.SetAGYPolicy(protocol.AGYSetPolicyArgs{AutoQuotaProbe: &autoFalse}); err != nil {
		t.Fatal(err)
	}
	mgr := NewManager(cfg)
	syncer := NewSyncer(mgr, "node-policy-1", func(protocol.SessionSyncPayload) {})

	var calls atomic.Int32
	syncer.agyAvailableFn = func() bool { return true }
	syncer.refreshAGYQuotaFn = func(context.Context, int) ([]protocol.AGYSlotSummary, error) {
		calls.Add(1)
		return ListAGYSlots(), nil
	}

	// AutoQuotaProbe == false must skip refreshPeriodicAGYQuotas cleanly.
	syncer.refreshPeriodicAGYQuotas(context.Background())
	if calls.Load() != 0 {
		t.Fatalf("expected 0 refresh calls when auto_quota_probe=false, got %d", calls.Load())
	}

	// Re-enabling AutoQuotaProbe allows periodic refresh.
	autoTrue := true
	if err := cfg.SetAGYPolicy(protocol.AGYSetPolicyArgs{AutoQuotaProbe: &autoTrue}); err != nil {
		t.Fatal(err)
	}
	syncer.refreshPeriodicAGYQuotas(context.Background())
	if calls.Load() != 1 {
		t.Fatalf("expected 1 refresh call when auto_quota_probe=true, got %d", calls.Load())
	}

	// Verify jitter bounds: initialAGYQuotaDelay in [60s, 120s], jitteredAGYQuotaInterval in +/-20%.
	for i := 0; i < 50; i++ {
		d := initialAGYQuotaDelay()
		if d < 60*time.Second || d > 120*time.Second {
			t.Fatalf("initialAGYQuotaDelay %v out of [60s, 120s]", d)
		}
		j := jitteredAGYQuotaInterval(15 * time.Minute)
		if j < 12*time.Minute || j > 18*time.Minute {
			t.Fatalf("jitteredAGYQuotaInterval(15m) %v out of [12m, 18m]", j)
		}
	}
}

func envSliceToMap(env []string) map[string]string {
	out := make(map[string]string, len(env))
	for _, kv := range env {
		if k, v, ok := strings.Cut(kv, "="); ok {
			out[k] = v
		}
	}
	return out
}

func mustJSONString(t *testing.T, s string) string {
	t.Helper()
	b, err := json.Marshal(s)
	if err != nil {
		t.Fatal(err)
	}
	return string(b)
}
