package cli

import (
	"bytes"
	"encoding/json"
	"path/filepath"
	"strings"
	"testing"

	"github.com/dengyie/agent-fleet/internal/node/agents"
	"github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestAgyAuthShowAndSetCLI(t *testing.T) {
	slotsRoot := filepath.Join(t.TempDir(), "agy-slots")
	t.Setenv("AGF_AGY_SLOTS_DIR", slotsRoot)
	t.Setenv("AGF_AGY_DEFAULT_HOME", t.TempDir())

	const rawAPIKey = "AIzaTestCliSecretKey5678"
	const rawProxyPass = "SuperSecretProxyPass99"
	t.Setenv("TEST_GEMINI_KEY", rawAPIKey)

	// 1. agf agy auth set 2 --method gemini-api-key --api-key-env TEST_GEMINI_KEY --proxy http://user:pass@127.0.0.1:8080 --json
	root := newRootCmd(BuildInfo{Version: "test"})
	var stdout bytes.Buffer
	root.SetOut(&stdout)
	root.SetErr(&stdout)
	root.SetArgs([]string{
		"agy", "auth", "set", "2",
		"--method", "gemini-api-key",
		"--api-key-env", "TEST_GEMINI_KEY",
		"--proxy", "http://alice:" + rawProxyPass + "@127.0.0.1:8080",
		"--json",
	})
	if err := root.Execute(); err != nil {
		t.Fatalf("agy auth set failed: %v", err)
	}
	outStr := stdout.String()
	if strings.Contains(outStr, rawAPIKey) || strings.Contains(outStr, rawProxyPass) {
		t.Fatalf("raw secret leaked in auth set stdout: %s", outStr)
	}
	var setView agyAuthView
	if err := json.Unmarshal(stdout.Bytes(), &setView); err != nil {
		t.Fatalf("unmarshal auth set output: %v (%s)", err, outStr)
	}
	if setView.Slot != 2 || setView.AuthMethod != "gemini-api-key" || !setView.HasAPIKey ||
		setView.APIKeyMasked != "***5678" || !setView.ProxyConfigured ||
		setView.ProxyRedacted != "http://alice:***@127.0.0.1:8080" {
		t.Fatalf("unexpected auth set view: %+v", setView)
	}

	// 2. agf agy auth show 2 --json
	stdout.Reset()
	root = newRootCmd(BuildInfo{Version: "test"})
	root.SetOut(&stdout)
	root.SetErr(&stdout)
	root.SetArgs([]string{"agy", "auth", "show", "2", "--json"})
	if err := root.Execute(); err != nil {
		t.Fatalf("agy auth show 2 failed: %v", err)
	}
	if strings.Contains(stdout.String(), rawAPIKey) || strings.Contains(stdout.String(), rawProxyPass) {
		t.Fatalf("raw secret leaked in auth show stdout: %s", stdout.String())
	}
	var showView agyAuthView
	if err := json.Unmarshal(stdout.Bytes(), &showView); err != nil {
		t.Fatalf("unmarshal auth show 2: %v", err)
	}
	if showView.APIKeyMasked != "***5678" || showView.ProxyRedacted != "http://alice:***@127.0.0.1:8080" {
		t.Fatalf("unexpected auth show 2 view: %+v", showView)
	}

	// 3. agf agy auth show (table for all slots 1..10)
	stdout.Reset()
	root = newRootCmd(BuildInfo{Version: "test"})
	root.SetOut(&stdout)
	root.SetErr(&stdout)
	root.SetArgs([]string{"agy", "auth", "show"})
	if err := root.Execute(); err != nil {
		t.Fatalf("agy auth show table failed: %v", err)
	}
	tableOut := stdout.String()
	if strings.Contains(tableOut, rawAPIKey) || strings.Contains(tableOut, rawProxyPass) {
		t.Fatalf("raw secret leaked in auth show table: %s", tableOut)
	}
	if !strings.Contains(tableOut, "***5678") || !strings.Contains(tableOut, "http://alice:***@127.0.0.1:8080") {
		t.Fatalf("expected redacted credentials in auth show table:\n%s", tableOut)
	}

	// 4. agf agy auth set 2 --clear-api-key --clear-proxy
	stdout.Reset()
	root = newRootCmd(BuildInfo{Version: "test"})
	root.SetOut(&stdout)
	root.SetErr(&stdout)
	root.SetArgs([]string{"agy", "auth", "set", "2", "--clear-api-key", "--clear-proxy", "--json"})
	if err := root.Execute(); err != nil {
		t.Fatalf("agy auth set clear failed: %v", err)
	}
	var clearedView agyAuthView
	if err := json.Unmarshal(stdout.Bytes(), &clearedView); err != nil {
		t.Fatalf("unmarshal cleared auth view: %v", err)
	}
	if clearedView.HasAPIKey || clearedView.ProxyConfigured || clearedView.APIKeyMasked != "" || clearedView.ProxyRedacted != "" {
		t.Fatalf("expected secrets cleared, got %+v", clearedView)
	}
	if got := agents.GetAGYSlotConfig(2); got.APIKey != "" || got.ProxyURL != "" {
		t.Fatalf("expected persisted secrets cleared, got %+v", got)
	}
}

func TestAgyPolicyShowAndSetCLI(t *testing.T) {
	cfgPath := filepath.Join(t.TempDir(), "node.yaml")

	// 1. agf --config <path> agy policy show --json (when file does not exist yet -> defaults)
	root := newRootCmd(BuildInfo{Version: "test"})
	var stdout bytes.Buffer
	root.SetOut(&stdout)
	root.SetErr(&stdout)
	root.SetArgs([]string{"--config", cfgPath, "agy", "policy", "show", "--json"})
	if err := root.Execute(); err != nil {
		t.Fatalf("agy policy show failed: %v", err)
	}
	var got protocol.AGYPolicySummary
	if err := json.Unmarshal(stdout.Bytes(), &got); err != nil {
		t.Fatalf("unmarshal policy show: %v", err)
	}
	if !got.AutoQuotaProbe || got.QuotaProbeIntervalMinutes != 15 || got.QuotaProbeJitterSeconds != 12 || got.MaxConcurrentActiveSlots != 2 {
		t.Fatalf("unexpected default policy: %+v", got)
	}

	// 2. agf agy policy set --config <path> --auto-probe=false --max-concurrent-slots 4 --probe-interval 30 --probe-jitter 5 --json
	stdout.Reset()
	root = newRootCmd(BuildInfo{Version: "test"})
	root.SetOut(&stdout)
	root.SetErr(&stdout)
	root.SetArgs([]string{
		"agy", "policy", "set",
		"--config", cfgPath,
		"--auto-probe=false",
		"--max-concurrent-slots", "4",
		"--probe-interval", "30",
		"--probe-jitter", "5",
		"--json",
	})
	if err := root.Execute(); err != nil {
		t.Fatalf("agy policy set failed: %v", err)
	}
	if err := json.Unmarshal(stdout.Bytes(), &got); err != nil {
		t.Fatalf("unmarshal policy set: %v", err)
	}
	if got.AutoQuotaProbe || got.MaxConcurrentActiveSlots != 4 || got.QuotaProbeIntervalMinutes != 30 || got.QuotaProbeJitterSeconds != 5 {
		t.Fatalf("unexpected updated policy: %+v", got)
	}

	// Verify node.yaml persisted on disk.
	loaded, err := config.Load(cfgPath)
	if err != nil {
		t.Fatalf("config.Load(%s): %v", cfgPath, err)
	}
	loadedPolicy := loaded.GetAGYPolicy()
	if loadedPolicy != got {
		t.Fatalf("persisted policy mismatch: got %+v, want %+v", loadedPolicy, got)
	}
}
