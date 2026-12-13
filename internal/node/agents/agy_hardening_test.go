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

func TestAGYInstallationIDUnificationPrepareAndProbe(t *testing.T) {
	slotsRoot := filepath.Join(t.TempDir(), "agy-slots")
	defaultHome := t.TempDir()
	t.Setenv("AGF_AGY_SLOTS_DIR", slotsRoot)
	t.Setenv("AGF_AGY_DEFAULT_HOME", defaultHome)
	t.Setenv("AGF_AGY_USER_HOME", t.TempDir())
	t.Setenv("GO_WANT_HELPER_PROCESS", "1")
	t.Setenv("AGF_AGY_BIN", os.Args[0])

	// 1. Priority order in PrepareAGYProfile: cliDir > acpDir > usageHome.
	cliDir1, err := AGYSlotCLIDir(1)
	if err != nil {
		t.Fatal(err)
	}
	acpDir1, err := AGYSlotACPDir(1)
	if err != nil {
		t.Fatal(err)
	}
	usageHome1, err := AGYSlotUsageHome(1)
	if err != nil {
		t.Fatal(err)
	}
	usageCli1 := filepath.Join(usageHome1, ".gemini", "antigravity-cli")
	for _, d := range []string{cliDir1, acpDir1, usageCli1} {
		if mkErr := os.MkdirAll(d, 0o700); mkErr != nil {
			t.Fatal(mkErr)
		}
	}
	if err := os.WriteFile(filepath.Join(cliDir1, "installation_id"), []byte("cli-canonical-id\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(acpDir1, "installation_id"), []byte("stale-acp-id"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(usageCli1, "installation_id"), []byte("stale-usage-id"), 0o600); err != nil {
		t.Fatal(err)
	}

	if _, _, err := PrepareAGYProfile(1); err != nil {
		t.Fatalf("PrepareAGYProfile(1): %v", err)
	}
	for _, p := range []string{
		filepath.Join(cliDir1, "installation_id"),
		filepath.Join(acpDir1, "installation_id"),
		filepath.Join(usageCli1, "installation_id"),
	} {
		raw, rerr := os.ReadFile(p)
		if rerr != nil {
			t.Fatalf("read %q: %v", p, rerr)
		}
		if strings.TrimSpace(string(raw)) != "cli-canonical-id" {
			t.Fatalf("%q = %q, want cli-canonical-id", p, string(raw))
		}
		if runtime.GOOS != "windows" {
			if info, serr := os.Stat(p); serr != nil || info.Mode().Perm() != 0o600 {
				t.Fatalf("expected 0600 on %q, got info=%v err=%v", p, info, serr)
			}
		}
	}

	// 2. Slot 2: cliDir missing, invalid multiline usageHome, valid acpDir -> acpDir wins and repairs cliDir + usageHome.
	cliDir2, _ := AGYSlotCLIDir(2)
	acpDir2, _ := AGYSlotACPDir(2)
	usageHome2, _ := AGYSlotUsageHome(2)
	usageCli2 := filepath.Join(usageHome2, ".gemini", "antigravity-cli")
	for _, d := range []string{cliDir2, acpDir2, usageCli2} {
		if mkErr := os.MkdirAll(d, 0o700); mkErr != nil {
			t.Fatal(mkErr)
		}
	}
	if err := os.WriteFile(filepath.Join(acpDir2, "installation_id"), []byte("acp-fallback-id"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(usageCli2, "installation_id"), []byte("bad\nmultiline"), 0o600); err != nil {
		t.Fatal(err)
	}
	if _, _, err := PrepareAGYProfile(2); err != nil {
		t.Fatalf("PrepareAGYProfile(2): %v", err)
	}
	for _, p := range []string{
		filepath.Join(cliDir2, "installation_id"),
		filepath.Join(acpDir2, "installation_id"),
		filepath.Join(usageCli2, "installation_id"),
	} {
		raw, rerr := os.ReadFile(p)
		if rerr != nil || strings.TrimSpace(string(raw)) != "acp-fallback-id" {
			t.Fatalf("%q = %q err=%v, want acp-fallback-id", p, string(raw), rerr)
		}
	}

	// 3. Slot 3: invalid oversized cliDir (>128) & empty acpDir -> usageHome wins; ProbeAGYSlotQuota also unifies.
	cliDir3, _ := AGYSlotCLIDir(3)
	acpDir3, _ := AGYSlotACPDir(3)
	usageHome3, _ := AGYSlotUsageHome(3)
	usageCli3 := filepath.Join(usageHome3, ".gemini", "antigravity-cli")
	for _, d := range []string{cliDir3, acpDir3, usageCli3} {
		if mkErr := os.MkdirAll(d, 0o700); mkErr != nil {
			t.Fatal(mkErr)
		}
	}
	if err := os.WriteFile(filepath.Join(cliDir3, "antigravity-oauth-token"), []byte(`{"id_token_email":"slot3@example.com"}`), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(cliDir3, "installation_id"), []byte(strings.Repeat("x", 129)), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(acpDir3, "installation_id"), []byte("   \n"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(usageCli3, "installation_id"), []byte("usage-only-id"), 0o600); err != nil {
		t.Fatal(err)
	}

	t.Setenv("AGF_TEST_MODE", "agy_usage_hang")
	q3 := ProbeAGYSlotQuota(context.Background(), 3)
	if q3 == nil || q3.Status != "ok" {
		t.Fatalf("ProbeAGYSlotQuota(3) = %+v, want status=ok", q3)
	}
	for _, p := range []string{
		filepath.Join(cliDir3, "installation_id"),
		filepath.Join(acpDir3, "installation_id"),
		filepath.Join(usageCli3, "installation_id"),
	} {
		raw, rerr := os.ReadFile(p)
		if rerr != nil || strings.TrimSpace(string(raw)) != "usage-only-id" {
			t.Fatalf("after ProbeAGYSlotQuota(3), %q = %q err=%v, want usage-only-id", p, string(raw), rerr)
		}
	}

	// 4. Symlink rejection in syncAGYInstallationIDFile.
	symDir := t.TempDir()
	srcValid := filepath.Join(symDir, "src-id")
	targetReal := filepath.Join(symDir, "outside-real")
	dstLink := filepath.Join(symDir, "dst-link")
	if err := os.WriteFile(srcValid, []byte("safe-id"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(targetReal, []byte("untouched"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(targetReal, dstLink); err == nil {
		if syncErr := syncAGYInstallationIDFile(srcValid, dstLink); syncErr == nil {
			t.Fatalf("expected syncAGYInstallationIDFile to reject symlink destination %q", dstLink)
		}
		if raw, _ := os.ReadFile(targetReal); string(raw) != "untouched" {
			t.Fatalf("symlink target was modified: %q", string(raw))
		}
	}

	// 5. Slot 0 with AGF_AGY_DEFAULT_HOME preserves valid default installation_id during ProbeAGYSlotQuota(0),
	// and syncAGYInstallationIDFile mirrors valid default installation_id into an alternate usageHome.
	cliDir0 := filepath.Join(defaultHome, ".gemini", "antigravity-cli")
	if err := os.MkdirAll(cliDir0, 0o700); err != nil {
		t.Fatal(err)
	}
	defaultIDPath := filepath.Join(cliDir0, "installation_id")
	if err := os.WriteFile(defaultIDPath, []byte("slot0-canonical-id"), 0o600); err != nil {
		t.Fatal(err)
	}
	t.Setenv("AGF_TEST_MODE", "agy_slot0_usage")
	q0 := ProbeAGYSlotQuota(context.Background(), 0)
	if q0 == nil || q0.Status != "ok" {
		t.Fatalf("ProbeAGYSlotQuota(0) = %+v, want status=ok", q0)
	}
	if raw, rerr := os.ReadFile(defaultIDPath); rerr != nil || strings.TrimSpace(string(raw)) != "slot0-canonical-id" {
		t.Fatalf("slot 0 installation_id altered: %q err=%v", string(raw), rerr)
	}
	altUsageID := filepath.Join(t.TempDir(), ".gemini", "antigravity-cli", "installation_id")
	if err := syncAGYInstallationIDFile(defaultIDPath, altUsageID); err != nil {
		t.Fatalf("syncAGYInstallationIDFile to alternate usageHome failed: %v", err)
	}
	if raw, rerr := os.ReadFile(altUsageID); rerr != nil || strings.TrimSpace(string(raw)) != "slot0-canonical-id" {
		t.Fatalf("alternate usageHome installation_id = %q err=%v, want slot0-canonical-id", string(raw), rerr)
	}
}

func TestClassifyAGYQuotaErrorHardenedPatterns(t *testing.T) {
	cases := []struct {
		name string
		msg  string
		want string
	}{
		{"validation_required", "403 PERMISSION_DENIED: VALIDATION_REQUIRED", "ineligible"},
		{"verify_your_account", "Please Verify your account to continue using Gemini", "ineligible"},
		{"terms_of_service", "Violation of Terms of Service detected", "ineligible"},
		{"disabled_in_this_account", "This service has been disabled in this account", "ineligible"},
		{"account_suspended", "Error: ACCOUNT_SUSPENDED", "ineligible"},
		{"account_disabled", "Error: account_disabled by admin", "ineligible"},
		{"submit_an_appeal", "If you believe this is an error, submit an appeal.", "ineligible"},
		{"generic_not_eligible", "This account is not eligible for Antigravity", "ineligible"},
		{"location_not_eligible_code", "403 PERMISSION_DENIED: LOCATION_NOT_ELIGIBLE", "unsupported_region"},
		{"location_is_not_eligible_phrase", "Your location is not eligible for this service", "unsupported_region"},
		{"user_location_not_supported", "User location is not supported for the API use.", "unsupported_region"},
		{"not_currently_available_location", "Antigravity is not currently available in your location.", "unsupported_region"},
		{"auth_failed", "invalid_grant: token expired", "auth_failed"},
		{"empty", "", ""},
		{"unknown", "temporary upstream 502 bad gateway", ""},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			if got := classifyAGYQuotaError(tc.msg); got != tc.want {
				t.Fatalf("classifyAGYQuotaError(%q) = %q, want %q", tc.msg, got, tc.want)
			}
		})
	}
}

func TestRefreshAGYQuotaAutoCircuitBreakerAndManualOverride(t *testing.T) {
	slotsRoot := filepath.Join(t.TempDir(), "agy-slots")
	defaultHome := t.TempDir()
	t.Setenv("AGF_AGY_SLOTS_DIR", slotsRoot)
	t.Setenv("AGF_AGY_DEFAULT_HOME", defaultHome)
	t.Setenv("AGF_AGY_BIN", filepath.Join(t.TempDir(), "missing-agy"))

	for _, slot := range []int{1, 2, 3, 4} {
		cliDir, _ := AGYSlotCLIDir(slot)
		if err := os.MkdirAll(cliDir, 0o700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(cliDir, "antigravity-oauth-token"), []byte(`{"id_token_email":"u@example.com"}`), 0o600); err != nil {
			t.Fatal(err)
		}
	}

	if err := SaveQuotaCache(map[int]*protocol.AGYSlotQuota{
		1: {Status: "ok", Gemini5h: &protocol.AGYQuotaBucket{Pct: 90}},
		2: {Status: "ineligible", Message: "TOS disabled"},
		3: {Status: "auth_failed", Message: "invalid_grant"},
		4: {Status: "unsupported_region", Message: "region unsupported"},
	}); err != nil {
		t.Fatal(err)
	}

	origProbeFn := agyProbeSlotQuotaFn
	origJitterFn := agyQuotaProbeJitterFn
	t.Cleanup(func() {
		agyProbeSlotQuotaFn = origProbeFn
		agyQuotaProbeJitterFn = origJitterFn
	})

	var probed []int
	agyProbeSlotQuotaFn = func(_ context.Context, slot int) *protocol.AGYSlotQuota {
		probed = append(probed, slot)
		return &protocol.AGYSlotQuota{Status: "ok", Gemini5h: &protocol.AGYQuotaBucket{Pct: 85}}
	}
	agyQuotaProbeJitterFn = func(context.Context, int) error { return nil }

	// Auto refresh skips slots 2 (ineligible) and 3 (auth_failed), while probing 1 (ok) and 4 (unsupported_region).
	if _, err := RefreshAGYQuotaAuto(context.Background(), 0); err != nil {
		t.Fatalf("RefreshAGYQuotaAuto: %v", err)
	}
	if len(probed) != 2 || probed[0] != 1 || probed[1] != 4 {
		t.Fatalf("RefreshAGYQuotaAuto probed %v, want [1 4]", probed)
	}
	cache := LoadQuotaCache()
	if cache[2] == nil || cache[2].Status != "ineligible" {
		t.Fatalf("expected slot 2 ineligible cache preserved, got %+v", cache[2])
	}
	if cache[3] == nil || cache[3].Status != "auth_failed" {
		t.Fatalf("expected slot 3 auth_failed cache preserved, got %+v", cache[3])
	}

	// Syncer.refreshPeriodicAGYQuotas production path (refreshAGYQuotaFn == nil) calls RefreshAGYQuotaAuto,
	// skipping paused slots 2 and 3 while probing non-paused slots 1 and 4.
	probed = nil
	mgr := NewManager(&config.NodeConfig{})
	syncer := NewSyncer(mgr, "node-cb-1", func(protocol.SessionSyncPayload) {})
	syncer.agyAvailableFn = func() bool { return true }
	syncer.refreshPeriodicAGYQuotas(context.Background())
	if len(probed) != 2 || probed[0] != 1 || probed[1] != 4 {
		t.Fatalf("default Syncer.refreshPeriodicAGYQuotas probed %v, want [1 4]", probed)
	}

	// Syncer.refreshPeriodicAGYQuotas skips completely when ALL logged-in slots are paused.
	if err := SaveQuotaCache(map[int]*protocol.AGYSlotQuota{
		1: {Status: "ineligible", Message: "verify account"},
		2: {Status: "ineligible", Message: "TOS disabled"},
		3: {Status: "auth_failed", Message: "invalid_grant"},
		4: {Status: "auth_failed", Message: "not logged in"},
	}); err != nil {
		t.Fatal(err)
	}
	probed = nil
	var periodicCalls atomic.Int32
	syncer.refreshPeriodicAGYQuotaFn = func(ctx context.Context) ([]protocol.AGYSlotSummary, error) {
		periodicCalls.Add(1)
		return RefreshAGYQuotaAuto(ctx, 0)
	}
	syncer.refreshPeriodicAGYQuotas(context.Background())
	if periodicCalls.Load() != 0 || len(probed) != 0 {
		t.Fatalf("expected refreshPeriodicAGYQuotas to skip when all logged-in slots paused, got calls=%d probed=%v", periodicCalls.Load(), probed)
	}

	// Manual RefreshAGYQuota always probes even paused slots.
	probed = nil
	if _, err := RefreshAGYQuota(context.Background(), 2); err != nil {
		t.Fatalf("manual RefreshAGYQuota(2): %v", err)
	}
	if len(probed) != 1 || probed[0] != 2 {
		t.Fatalf("manual RefreshAGYQuota(2) probed %v, want [2]", probed)
	}
	if got := LoadQuotaCache()[2]; got == nil || got.Status != "ok" {
		t.Fatalf("expected manual RefreshAGYQuota(2) to update slot 2 to ok, got %+v", got)
	}
}

func TestTriggerPostTurnAGYQuotaRefreshSkipsPausedSlots(t *testing.T) {
	slotsRoot := filepath.Join(t.TempDir(), "agy-slots")
	t.Setenv("AGF_AGY_SLOTS_DIR", slotsRoot)
	t.Setenv("AGF_AGY_DEFAULT_HOME", t.TempDir())
	t.Setenv("AGF_CLAUDE_HOME", t.TempDir())
	t.Setenv("AGF_CODEX_HOME", t.TempDir())
	t.Setenv("AGF_HERMES_HOME", t.TempDir())
	t.Setenv("AGF_ZCODE_HOME", t.TempDir())
	t.Setenv("AGF_ZCODE_BRIDGE_FILE", filepath.Join(t.TempDir(), "missing.json"))

	if err := SaveQuotaCache(map[int]*protocol.AGYSlotQuota{
		1: {Status: "ineligible", Message: "TOS disabled"},
		2: {Status: "auth_failed", Message: "invalid_grant"},
		3: {Status: "ok", Gemini5h: &protocol.AGYQuotaBucket{Pct: 95}},
	}); err != nil {
		t.Fatal(err)
	}

	mgr := NewManager(&config.NodeConfig{})
	syncer := NewSyncer(mgr, "node-post-turn", func(protocol.SessionSyncPayload) {})
	syncer.agyAvailableFn = func() bool { return true }
	var calls atomic.Int32
	var lastSlot atomic.Int32
	syncer.refreshAGYQuotaFn = func(_ context.Context, slot int) ([]protocol.AGYSlotSummary, error) {
		calls.Add(1)
		lastSlot.Store(int32(slot))
		return ListAGYSlots(), nil
	}

	syncer.TriggerPostTurnAGYQuotaRefresh(1)
	syncer.TriggerPostTurnAGYQuotaRefresh(2)
	time.Sleep(40 * time.Millisecond)
	if calls.Load() != 0 {
		t.Fatalf("expected TriggerPostTurnAGYQuotaRefresh to skip paused slots 1 and 2, got %d calls", calls.Load())
	}

	syncer.TriggerPostTurnAGYQuotaRefresh(3)
	deadline := time.Now().Add(2 * time.Second)
	for calls.Load() == 0 && time.Now().Before(deadline) {
		time.Sleep(10 * time.Millisecond)
	}
	if calls.Load() != 1 || lastSlot.Load() != 3 {
		t.Fatalf("expected TriggerPostTurnAGYQuotaRefresh(3) to run once for slot 3, got calls=%d lastSlot=%d", calls.Load(), lastSlot.Load())
	}
}

func TestClassifyAGYTurnFailureToSDisabledAndMarkSlotIneligible(t *testing.T) {
	slotsRoot := filepath.Join(t.TempDir(), "agy-slots")
	t.Setenv("AGF_AGY_SLOTS_DIR", slotsRoot)

	now := time.Date(2026, 12, 13, 12, 0, 0, 0, time.UTC)
	inputs := []string{
		`Error 403, Message: This service has been disabled in this account for violation of Terms of Service. Submit an appeal., Status: PERMISSION_DENIED`,
		`PERMISSION_DENIED (code 403): account_suspended`,
		`{"error":{"code":403,"status":"PERMISSION_DENIED","message":"ACCOUNT_DISABLED for violation of Terms of Service"}}`,
	}
	for _, payload := range inputs {
		f := classifyAGYTurnFailure("end_turn", &agyLastStep{
			stepType: agyStepTypeErrorMessage,
			status:   agyStepStatusDone,
			payload:  []byte(payload),
		}, now)
		if f == nil || f.Class != "permission_error" || f.Code != "TOS_DISABLED" || f.Retryable {
			t.Fatalf("classifyAGYTurnFailure(%q) = %+v, want permission_error/TOS_DISABLED/non-retryable", payload, f)
		}
		if f.Message != "Antigravity service is disabled on this Google account (Terms of Service). Submit an appeal or switch slots." {
			t.Fatalf("unexpected TOS_DISABLED message: %q", f.Message)
		}
	}

	// markAGYSlotIneligible preserves existing quota buckets and redacts secret material.
	if err := SaveQuotaCache(map[int]*protocol.AGYSlotQuota{
		2: {
			Status:   "ok",
			TierID:   "g1-pro",
			Gemini5h: &protocol.AGYQuotaBucket{Pct: 72, ResetTime: "2026-12-13T17:00:00Z"},
		},
	}); err != nil {
		t.Fatal(err)
	}
	markAGYSlotIneligible(2, "Authorization: Bearer secret_token_abc123 disabled")
	got := LoadQuotaCache()[2]
	if got == nil || got.Status != "ineligible" || got.Gemini5h == nil || got.Gemini5h.Pct != 72 || got.TierID != "g1-pro" {
		t.Fatalf("unexpected markAGYSlotIneligible cache entry: %+v", got)
	}
	if strings.Contains(got.Message, "secret_token_abc123") {
		t.Fatalf("secret leaked in markAGYSlotIneligible message: %q", got.Message)
	}
	if got.UpdatedAt.IsZero() {
		t.Fatal("expected markAGYSlotIneligible to set UpdatedAt")
	}
}

func TestAGYLoginCompletionClearsStaleIneligibleCache(t *testing.T) {
	slotsRoot := filepath.Join(t.TempDir(), "agy-slots")
	t.Setenv("AGF_AGY_SLOTS_DIR", slotsRoot)
	t.Setenv("AGF_AGY_DEFAULT_HOME", t.TempDir())
	t.Setenv("GO_WANT_HELPER_PROCESS", "1")
	t.Setenv("AGF_AGY_LOGIN_BIN", os.Args[0])
	t.Setenv("AGF_AGY_BIN", os.Args[0])
	t.Setenv("AGF_TEST_MODE", "agy_login_mock")

	if err := SaveQuotaCache(map[int]*protocol.AGYSlotQuota{
		2: {Status: "ineligible", Message: "stale TOS error"},
	}); err != nil {
		t.Fatal(err)
	}

	origProbeFn := agyProbeSlotQuotaFn
	var sawDeletedBeforeProbe atomic.Bool
	agyProbeSlotQuotaFn = func(_ context.Context, slot int) *protocol.AGYSlotQuota {
		if slot == 2 && LoadQuotaCache()[2] == nil {
			sawDeletedBeforeProbe.Store(true)
		}
		return &protocol.AGYSlotQuota{Status: "ok", Gemini5h: &protocol.AGYQuotaBucket{Pct: 100}}
	}
	t.Cleanup(func() { agyProbeSlotQuotaFn = origProbeFn })

	mgr := NewAGYLoginManager()
	urlCh := make(chan struct{}, 1)
	doneCh := make(chan protocol.AGYLoginEventPayload, 1)
	if err := mgr.Start(context.Background(), 2, "tok-reauth-clear", func(ev protocol.AGYLoginEventPayload) {
		switch ev.Event {
		case "url":
			select {
			case urlCh <- struct{}{}:
			default:
			}
		case "completed", "cancelled", "error":
			select {
			case doneCh <- ev:
			default:
			}
		}
	}); err != nil {
		t.Fatalf("AGYLoginManager.Start: %v", err)
	}

	select {
	case <-urlCh:
	case <-time.After(4 * time.Second):
		t.Fatal("timed out waiting for OAuth URL")
	}

	cliDir2, _ := AGYSlotCLIDir(2)
	if err := os.WriteFile(filepath.Join(cliDir2, "antigravity-oauth-token"), []byte(`{"id_token_email":"reauth@example.com","access_token":"tok"}`), 0o600); err != nil {
		t.Fatal(err)
	}

	select {
	case ev := <-doneCh:
		if ev.Event != "completed" {
			t.Fatalf("expected completed event, got %+v", ev)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("timed out waiting for login completion")
	}
	if !sawDeletedBeforeProbe.Load() {
		t.Fatal("expected DeleteSlotQuotaCache(2) to clear stale ineligible state before RefreshAGYQuota")
	}
	if got := LoadQuotaCache()[2]; got == nil || got.Status != "ok" {
		t.Fatalf("expected fresh ok quota after login completion, got %+v", got)
	}
}

func TestRefreshAGYQuotaSlot0IsolationTOSQuarantineAndSuccessClear(t *testing.T) {
	slotsRoot := filepath.Join(t.TempDir(), "agy-slots")
	defaultHome := t.TempDir()
	t.Setenv("AGF_AGY_SLOTS_DIR", slotsRoot)
	t.Setenv("AGF_AGY_DEFAULT_HOME", defaultHome)
	t.Setenv("AGF_AGY_BIN", filepath.Join(t.TempDir(), "missing-agy"))

	// Create default .gemini dir for Slot 0 and login tokens for Slots 1 and 2.
	if err := os.MkdirAll(filepath.Join(defaultHome, ".gemini", "antigravity-cli"), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(defaultHome, ".gemini", "antigravity-cli", "antigravity-oauth-token"), []byte(`{"id_token_email":"slot0@example.com"}`), 0o600); err != nil {
		t.Fatal(err)
	}
	for _, slot := range []int{1, 2} {
		cliDir, _ := AGYSlotCLIDir(slot)
		if err := os.MkdirAll(cliDir, 0o700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(cliDir, "antigravity-oauth-token"), []byte(`{"id_token_email":"u@example.com"}`), 0o600); err != nil {
			t.Fatal(err)
		}
	}

	origProbeFn := agyProbeSlotQuotaFn
	origJitterFn := agyQuotaProbeJitterFn
	t.Cleanup(func() {
		agyProbeSlotQuotaFn = origProbeFn
		agyQuotaProbeJitterFn = origJitterFn
	})

	var probed []int
	agyProbeSlotQuotaFn = func(_ context.Context, slot int) *protocol.AGYSlotQuota {
		probed = append(probed, slot)
		return &protocol.AGYSlotQuota{
			Status:    "ok",
			Gemini5h:  &protocol.AGYQuotaBucket{Pct: 91},
			UpdatedAt: time.Now().UTC(),
		}
	}
	agyQuotaProbeJitterFn = func(context.Context, int) error { return nil }

	// 1. Validation bounds for RefreshAGYQuotaSlot.
	for _, badSlot := range []int{-1, 11} {
		if _, err := RefreshAGYQuotaSlot(context.Background(), badSlot); err == nil {
			t.Fatalf("expected RefreshAGYQuotaSlot(%d) to fail", badSlot)
		}
	}

	// 2. RefreshAGYQuotaSlot(ctx, 0) probes Slot 0 ONLY (leaving Slots 1 and 2 untouched),
	// even if Slot 0 previously had an ineligible status like VALIDATION_REQUIRED.
	if err := SaveQuotaCache(map[int]*protocol.AGYSlotQuota{
		0: {Status: "ineligible", Message: "Verify your Google account, then retry this turn."},
		1: {Status: "ok", Gemini5h: &protocol.AGYQuotaBucket{Pct: 12}},
		2: {Status: "ineligible", Message: "Antigravity service is disabled on this Google account (Terms of Service). Submit an appeal or switch slots."},
	}); err != nil {
		t.Fatal(err)
	}

	probed = nil
	if _, err := RefreshAGYQuotaSlot(context.Background(), 0); err != nil {
		t.Fatalf("RefreshAGYQuotaSlot(0): %v", err)
	}
	if len(probed) != 1 || probed[0] != 0 {
		t.Fatalf("RefreshAGYQuotaSlot(0) probed %v, want [0]", probed)
	}
	cache := LoadQuotaCache()
	if cache[0] == nil || cache[0].Status != "ok" || cache[0].Gemini5h == nil || cache[0].Gemini5h.Pct != 91 {
		t.Fatalf("expected Slot 0 updated to ok/91 after RefreshAGYQuotaSlot(0), got %+v", cache[0])
	}
	if cache[1] == nil || cache[1].Gemini5h == nil || cache[1].Gemini5h.Pct != 12 {
		t.Fatalf("expected Slot 1 cache untouched at 12%%, got %+v", cache[1])
	}

	// 3. RefreshAGYQuotaAuto skips ineligible Slot 2 while probing Slots 0 and 1.
	probed = nil
	if _, err := RefreshAGYQuotaAuto(context.Background(), 0); err != nil {
		t.Fatalf("RefreshAGYQuotaAuto: %v", err)
	}
	if len(probed) != 2 || probed[0] != 0 || probed[1] != 1 {
		t.Fatalf("RefreshAGYQuotaAuto probed %v, want [0 1]", probed)
	}

	// 4. TOS_DISABLED quarantine is preserved even when `agy usage --json` returns Status="ok".
	if !isAGYSlotTOSDisabled(&protocol.AGYSlotQuota{
		Status:  "ineligible",
		Message: "Antigravity service is disabled on this Google account (Terms of Service). Submit an appeal or switch slots.",
	}) {
		t.Fatal("expected isAGYSlotTOSDisabled true for Terms of Service message")
	}
	if !isAGYSlotTOSDisabled(&protocol.AGYSlotQuota{
		Status:  "INELIGIBLE",
		Message: "TOS_DISABLED",
	}) {
		t.Fatal("expected isAGYSlotTOSDisabled true for TOS_DISABLED message")
	}
	if isAGYSlotTOSDisabled(&protocol.AGYSlotQuota{
		Status:  "ineligible",
		Message: "Verify your Google account, then retry this turn.",
	}) {
		t.Fatal("did not expect isAGYSlotTOSDisabled true for VALIDATION_REQUIRED message")
	}

	probed = nil
	if _, err := RefreshAGYQuotaSlot(context.Background(), 2); err != nil {
		t.Fatalf("RefreshAGYQuotaSlot(2): %v", err)
	}
	if len(probed) != 1 || probed[0] != 2 {
		t.Fatalf("RefreshAGYQuotaSlot(2) probed %v, want [2]", probed)
	}
	cache = LoadQuotaCache()
	if cache[2] == nil || cache[2].Status != "ineligible" || !strings.Contains(cache[2].Message, "Terms of Service") {
		t.Fatalf("expected TOS_DISABLED status/message preserved across ok usage probe, got %+v", cache[2])
	}
	if cache[2].Gemini5h == nil || cache[2].Gemini5h.Pct != 91 {
		t.Fatalf("expected fresh quota buckets preserved under TOS quarantine, got %+v", cache[2])
	}

	// 5. clearAGYSlotIneligibleOnSuccess clears ineligible, unsupported_region, and auth_failed,
	// while leaving ok entries untouched.
	if err := SaveQuotaCache(map[int]*protocol.AGYSlotQuota{
		0: {Status: "ineligible", Message: "TOS_DISABLED"},
		1: {Status: "unsupported_region", Message: "region blocked"},
		2: {Status: "auth_failed", Message: "invalid_grant"},
		3: {Status: "ok", Gemini5h: &protocol.AGYQuotaBucket{Pct: 77}},
	}); err != nil {
		t.Fatal(err)
	}
	clearAGYSlotIneligibleOnSuccess(-1)
	clearAGYSlotIneligibleOnSuccess(11)
	clearAGYSlotIneligibleOnSuccess(0)
	clearAGYSlotIneligibleOnSuccess(1)
	clearAGYSlotIneligibleOnSuccess(2)
	clearAGYSlotIneligibleOnSuccess(3)
	cache = LoadQuotaCache()
	if cache[0] != nil || cache[1] != nil || cache[2] != nil {
		t.Fatalf("expected ineligible/unsupported_region/auth_failed entries cleared, got %+v", cache)
	}
	if cache[3] == nil || cache[3].Status != "ok" || cache[3].Gemini5h.Pct != 77 {
		t.Fatalf("expected ok slot 3 preserved, got %+v", cache[3])
	}

	// 6. AGYAdapter.StartOrSend clears ineligible status on a successful generation turn.
	if err := SaveQuotaCache(map[int]*protocol.AGYSlotQuota{
		2: {Status: "ineligible", Message: "Antigravity service is disabled on this Google account (Terms of Service). Submit an appeal or switch slots."},
	}); err != nil {
		t.Fatal(err)
	}
	t.Setenv("GO_WANT_HELPER_PROCESS", "1")
	t.Setenv("AGF_AGY_BIN", os.Args[0])
	t.Setenv("AGF_TEST_MODE", "flag_check_agy")

	adapter := NewAGYAdapter()
	defer adapter.Close()
	if _, err := adapter.StartOrSend(context.Background(), RunOptions{
		SessionID:           "sess-clear-tos-on-success",
		AccountSlot:         2,
		AccountSlotExplicit: true,
		WorkDir:             t.TempDir(),
		Prompt:              "hello after appeal",
	}, nil); err != nil {
		t.Fatalf("StartOrSend on slot 2 failed: %v", err)
	}
	if got := LoadQuotaCache()[2]; got != nil {
		t.Fatalf("expected StartOrSend success to clear ineligible cache on slot 2, got %+v", got)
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
