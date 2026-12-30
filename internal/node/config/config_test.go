package config

import (
	"os"
	"path/filepath"
	"runtime"
	"sync"
	"testing"

	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestSaveLoadAndDefaults(t *testing.T) {
	dir := t.TempDir()
	cfgPath := filepath.Join(dir, "nested", "node.yaml")
	projDir := filepath.Join(dir, "repo-a")

	in := &NodeConfig{
		HubURL:         "https://hub.example.com///",
		NodeID:         "node-123",
		NodeName:       "dev-box",
		PrivateKeyPath: filepath.Join(dir, "node.key"),
		HubPublicKey:   "pub-key-b64",
		Projects: []ProjectConfig{
			{Name: "alpha", Path: projDir},
		},
	}

	if err := Save(cfgPath, in); err != nil {
		t.Fatalf("Save failed: %v", err)
	}

	if runtime.GOOS != "windows" {
		info, err := os.Stat(cfgPath)
		if err != nil {
			t.Fatalf("Stat failed: %v", err)
		}
		if mode := info.Mode().Perm(); mode != 0o600 {
			t.Fatalf("expected 0600 permissions, got %o", mode)
		}
	}

	loaded, err := Load(cfgPath)
	if err != nil {
		t.Fatalf("Load failed: %v", err)
	}

	if loaded.HubURL != "https://hub.example.com" {
		t.Fatalf("expected trimmed HubURL, got %q", loaded.HubURL)
	}
	if loaded.MaxParallelSessions != DefaultMaxParallelSessions {
		t.Fatalf("expected default MaxParallelSessions=%d, got %d", DefaultMaxParallelSessions, loaded.MaxParallelSessions)
	}
	if loaded.ProxyMode != ProxyModeAuto {
		t.Fatalf("expected default ProxyMode=%q, got %q", ProxyModeAuto, loaded.ProxyMode)
	}
	if loaded.NodeID != "node-123" || loaded.NodeName != "dev-box" {
		t.Fatalf("unexpected node identity: %+v", loaded)
	}
	if len(loaded.Projects) != 1 || loaded.Projects[0].Name != "alpha" {
		t.Fatalf("unexpected projects: %+v", loaded.Projects)
	}
}

func TestResolveProjectAllowlist(t *testing.T) {
	base := t.TempDir()
	uncleaned := filepath.Join(base, "sub", "..", "repo-alpha")

	cfg := &NodeConfig{
		HubURL:    "https://hub.example.com",
		ProxyMode: ProxyModeDirect,
		Projects: []ProjectConfig{
			{Name: "alpha", Path: uncleaned},
		},
	}

	got, err := cfg.ResolveProject("alpha")
	if err != nil {
		t.Fatalf("ResolveProject(alpha) failed: %v", err)
	}
	want, err := filepath.Abs(filepath.Join(base, "repo-alpha"))
	if err != nil {
		t.Fatalf("filepath.Abs: %v", err)
	}
	if got != want {
		t.Fatalf("ResolveProject(alpha) = %q, want %q", got, want)
	}

	for _, disallowed := range []string{"", "beta", "../alpha", "alpha/sub", "."} {
		if _, err := cfg.ResolveProject(disallowed); err == nil {
			t.Fatalf("expected ResolveProject(%q) to fail, got nil", disallowed)
		}
	}
}

func TestValidationRejectsBadConfig(t *testing.T) {
	dir := t.TempDir()
	cfgPath := filepath.Join(dir, "bad.yaml")

	badProxy := &NodeConfig{
		HubURL:    "https://hub.example.com",
		ProxyMode: "bogus",
	}
	if err := Save(cfgPath, badProxy); err == nil {
		t.Fatalf("expected Save to reject invalid proxy_mode")
	}

	dupProj := &NodeConfig{
		HubURL:    "https://hub.example.com",
		ProxyMode: ProxyModeSystem,
		Projects: []ProjectConfig{
			{Name: "repo", Path: dir},
			{Name: "repo", Path: dir},
		},
	}
	if err := Save(cfgPath, dupProj); err == nil {
		t.Fatalf("expected Save to reject duplicate project names")
	}
}

func TestGetSetProjectsValidationAndConcurrency(t *testing.T) {
	dir := t.TempDir()
	alphaDir := filepath.Join(dir, "alpha")
	betaDir := filepath.Join(dir, "beta")
	cfgPath := filepath.Join(dir, "node.yaml")

	cfg := &NodeConfig{
		HubURL:         "https://hub.example.com",
		NodeID:         "node-1",
		NodeName:       "box",
		PrivateKeyPath: filepath.Join(dir, "node.key"),
		HubPublicKey:   "pub",
		ProxyMode:      ProxyModeAuto,
		Projects: []ProjectConfig{
			{Name: "alpha", Path: alphaDir},
		},
	}

	// GetProjects returns a defensive copy.
	got := cfg.GetProjects()
	if len(got) != 1 || got[0].Name != "alpha" || got[0].Path != alphaDir {
		t.Fatalf("unexpected GetProjects: %+v", got)
	}
	got[0].Name = "mutated"
	if again := cfg.GetProjects(); again[0].Name != "alpha" {
		t.Fatalf("mutating GetProjects slice leaked into config: %+v", again)
	}

	// SetProjects trims valid entries and updates atomically.
	if err := cfg.SetProjects([]ProjectConfig{
		{Name: " beta ", Path: " " + betaDir + " "},
	}); err != nil {
		t.Fatalf("SetProjects valid failed: %v", err)
	}
	got = cfg.GetProjects()
	if len(got) != 1 || got[0].Name != "beta" || got[0].Path != betaDir {
		t.Fatalf("unexpected cleaned SetProjects result: %+v", got)
	}

	// SetProjects rejects invalid entries without mutating existing projects.
	badCases := [][]ProjectConfig{
		{{Name: "", Path: alphaDir}},
		{{Name: "a/b", Path: alphaDir}},
		{{Name: `a\b`, Path: alphaDir}},
		{{Name: ".", Path: alphaDir}},
		{{Name: "..", Path: alphaDir}},
		{{Name: "ok", Path: "   "}},
		{{Name: "dup", Path: alphaDir}, {Name: "dup", Path: betaDir}},
	}
	for i, tc := range badCases {
		if err := cfg.SetProjects(tc); err == nil {
			t.Fatalf("case %d: expected SetProjects error for %+v", i, tc)
		}
		after := cfg.GetProjects()
		if len(after) != 1 || after[0].Name != "beta" {
			t.Fatalf("case %d: failed SetProjects mutated existing projects: %+v", i, after)
		}
	}

	// Concurrent readers, writers, and Save must be race-free.
	var wg sync.WaitGroup
	for w := 0; w < 4; w++ {
		wg.Add(1)
		go func(idx int) {
			defer wg.Done()
			for i := 0; i < 40; i++ {
				if (i+idx)%2 == 0 {
					_ = cfg.SetProjects([]ProjectConfig{
						{Name: "alpha", Path: alphaDir},
						{Name: "beta", Path: betaDir},
					})
				} else {
					_ = cfg.SetProjects([]ProjectConfig{
						{Name: "beta", Path: betaDir},
					})
				}
			}
		}(w)
	}
	for r := 0; r < 6; r++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			for i := 0; i < 40; i++ {
				_ = cfg.GetProjects()
				_ = cfg.ProjectNames()
				_, _ = cfg.ResolveProject("beta")
				if err := cfg.Validate(); err != nil {
					t.Errorf("concurrent Validate failed: %v", err)
				}
			}
		}()
	}
	wg.Add(1)
	go func() {
		defer wg.Done()
		for i := 0; i < 10; i++ {
			if err := Save(cfgPath, cfg); err != nil {
				t.Errorf("concurrent Save failed: %v", err)
			}
		}
	}()
	wg.Wait()

	loaded, err := Load(cfgPath)
	if err != nil {
		t.Fatalf("Load after concurrent Save failed: %v", err)
	}
	if len(loaded.GetProjects()) == 0 {
		t.Fatalf("expected non-empty saved projects after concurrent Save")
	}
}

func TestAGYPolicyAndTerminalBrokerConfig(t *testing.T) {
	dir := t.TempDir()
	cfgPath := filepath.Join(dir, "node.yaml")

	cfg := &NodeConfig{
		HubURL:    "https://hub.example.com",
		ProxyMode: ProxyModeAuto,
	}
	cfg.ApplyDefaults()

	gotPolicy := cfg.GetAGYPolicy()
	if !gotPolicy.AutoQuotaProbe ||
		gotPolicy.QuotaProbeIntervalMinutes != DefaultQuotaProbeIntervalMinutes ||
		gotPolicy.QuotaProbeJitterSeconds != DefaultQuotaProbeJitterSeconds ||
		gotPolicy.MaxConcurrentActiveSlots != DefaultMaxConcurrentActiveSlots {
		t.Fatalf("unexpected default AGYPolicy: %+v", gotPolicy)
	}
	if !cfg.TerminalBrokerEnabled() {
		t.Fatalf("expected TerminalBrokerEnabled to default to true")
	}

	// Update policy and verify Clone isolates pointer fields.
	falseVal := false
	zeroVal := 0
	thirtyVal := 30
	fourVal := 4
	if err := cfg.SetAGYPolicy(protocol.AGYSetPolicyArgs{
		AutoQuotaProbe:            &falseVal,
		QuotaProbeIntervalMinutes: &thirtyVal,
		QuotaProbeJitterSeconds:   &zeroVal,
		MaxConcurrentActiveSlots:  &fourVal,
	}); err != nil {
		t.Fatalf("SetAGYPolicy valid failed: %v", err)
	}
	cfg.EnableTerminalBroker = &falseVal

	cloned := cfg.Clone()
	trueVal := true
	tenVal := 10
	if err := cloned.SetAGYPolicy(protocol.AGYSetPolicyArgs{
		AutoQuotaProbe:           &trueVal,
		MaxConcurrentActiveSlots: &tenVal,
	}); err != nil {
		t.Fatalf("SetAGYPolicy on clone failed: %v", err)
	}
	cloned.EnableTerminalBroker = &trueVal

	origPolicy := cfg.GetAGYPolicy()
	if origPolicy.AutoQuotaProbe || origPolicy.QuotaProbeIntervalMinutes != 30 || origPolicy.QuotaProbeJitterSeconds != 0 || origPolicy.MaxConcurrentActiveSlots != 4 {
		t.Fatalf("clone mutation leaked into original policy: %+v", origPolicy)
	}
	if cfg.TerminalBrokerEnabled() {
		t.Fatalf("clone mutation leaked into original TerminalBrokerEnabled")
	}

	// Save & Load round-trip preserves explicit false, zero jitter, and custom policy values.
	if err := Save(cfgPath, cfg); err != nil {
		t.Fatalf("Save zero jitter failed: %v", err)
	}
	loadedZero, err := Load(cfgPath)
	if err != nil {
		t.Fatalf("Load zero jitter failed: %v", err)
	}
	if loadedZero.GetAGYPolicy().QuotaProbeJitterSeconds != 0 {
		t.Fatalf("expected round-tripped QuotaProbeJitterSeconds=0, got %d", loadedZero.GetAGYPolicy().QuotaProbeJitterSeconds)
	}

	fifteenVal := 15
	if err := cfg.SetAGYPolicy(protocol.AGYSetPolicyArgs{QuotaProbeJitterSeconds: &fifteenVal}); err != nil {
		t.Fatalf("SetAGYPolicy jitter=15 failed: %v", err)
	}
	if err := Save(cfgPath, cfg); err != nil {
		t.Fatalf("Save failed: %v", err)
	}
	loaded, err := Load(cfgPath)
	if err != nil {
		t.Fatalf("Load failed: %v", err)
	}
	loadedPolicy := loaded.GetAGYPolicy()
	if loadedPolicy.AutoQuotaProbe || loadedPolicy.QuotaProbeIntervalMinutes != 30 || loadedPolicy.QuotaProbeJitterSeconds != 15 || loadedPolicy.MaxConcurrentActiveSlots != 4 {
		t.Fatalf("unexpected round-tripped policy: %+v", loadedPolicy)
	}
	if loaded.TerminalBrokerEnabled() {
		t.Fatalf("expected round-tripped TerminalBrokerEnabled=false")
	}

	// Validation bounds on SetAGYPolicy and Validate/Save.
	for _, bad := range []protocol.AGYSetPolicyArgs{
		{QuotaProbeIntervalMinutes: intPtr(0)},
		{QuotaProbeIntervalMinutes: intPtr(1441)},
		{QuotaProbeJitterSeconds: intPtr(-1)},
		{QuotaProbeJitterSeconds: intPtr(121)},
		{MaxConcurrentActiveSlots: intPtr(0)},
		{MaxConcurrentActiveSlots: intPtr(11)},
	} {
		if err := cfg.SetAGYPolicy(bad); err == nil {
			t.Fatalf("expected SetAGYPolicy error for %+v", bad)
		}
	}

	for _, badCfg := range []*NodeConfig{
		{HubURL: "https://hub.example.com", ProxyMode: ProxyModeAuto, AGYPolicy: AGYPolicyConfig{QuotaProbeJitterSeconds: intPtr(121)}},
		{HubURL: "https://hub.example.com", ProxyMode: ProxyModeAuto, AGYPolicy: AGYPolicyConfig{MaxConcurrentActiveSlots: 11}},
		{HubURL: "https://hub.example.com", ProxyMode: ProxyModeAuto, AGYPolicy: AGYPolicyConfig{QuotaProbeIntervalMinutes: 1441}},
	} {
		if err := Save(filepath.Join(dir, "bad-policy.yaml"), badCfg); err == nil {
			t.Fatalf("expected Save to reject out-of-bounds policy %+v", badCfg.AGYPolicy)
		}
	}
}

func intPtr(v int) *int { return &v }
