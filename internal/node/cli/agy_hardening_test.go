package cli

import (
	"bytes"
	"context"
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"runtime"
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

func TestAgyChatDefaultModeAndPermissionsCLIAndNativeTrustedWorkspace(t *testing.T) {
	// 1. parseAGYChatArgs defaults to full-access while preserving explicit --mode.
	optsDefault, err := parseAGYChatArgs([]string{"hello"})
	if err != nil {
		t.Fatalf("parseAGYChatArgs default: %v", err)
	}
	if optsDefault.mode != "full-access" {
		t.Fatalf("default agy chat mode = %q, want full-access", optsDefault.mode)
	}
	optsExplicit, err := parseAGYChatArgs([]string{"--mode", "approval-required", "hello"})
	if err != nil {
		t.Fatalf("parseAGYChatArgs explicit: %v", err)
	}
	if optsExplicit.mode != "approval-required" {
		t.Fatalf("explicit agy chat mode = %q, want approval-required", optsExplicit.mode)
	}

	// 2. agy permissions show / apply 2 / apply all
	slotsRoot := filepath.Join(t.TempDir(), "agy-slots")
	defaultHome := t.TempDir()
	t.Setenv("AGF_AGY_SLOTS_DIR", slotsRoot)
	t.Setenv("AGF_AGY_DEFAULT_HOME", defaultHome)

	// Pre-populate slot 5 with custom settings to verify apply all preserves custom keys.
	cliDir5, err := agents.AGYSlotCLIDir(5)
	if err != nil {
		t.Fatal(err)
	}
	if err := os.MkdirAll(cliDir5, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(cliDir5, "settings.json"), []byte(`{"model":"gemini-3.8-pro","toolPermission":"ask"}`), 0o600); err != nil {
		t.Fatal(err)
	}

	// show --json returns 11 entries (0..10), all initially non-full.
	root := newRootCmd(BuildInfo{Version: "test"})
	var stdout bytes.Buffer
	root.SetOut(&stdout)
	root.SetErr(&stdout)
	root.SetArgs([]string{"agy", "permissions", "show", "--json"})
	if err := root.Execute(); err != nil {
		t.Fatalf("agy permissions show --json: %v", err)
	}
	var shown []agents.AGYSlotPermissionsStatus
	if err := json.Unmarshal(stdout.Bytes(), &shown); err != nil {
		t.Fatalf("unmarshal permissions show: %v", err)
	}
	if len(shown) != 11 {
		t.Fatalf("expected 11 slots in permissions show, got %d", len(shown))
	}

	// apply 2 --json applies slot 2 only.
	stdout.Reset()
	root = newRootCmd(BuildInfo{Version: "test"})
	root.SetOut(&stdout)
	root.SetErr(&stdout)
	root.SetArgs([]string{"agy", "permissions", "apply", "2", "--json"})
	if err := root.Execute(); err != nil {
		t.Fatalf("agy permissions apply 2 --json: %v", err)
	}
	var applied2 agents.AGYSlotPermissionsStatus
	if err := json.Unmarshal(stdout.Bytes(), &applied2); err != nil {
		t.Fatalf("unmarshal apply 2: %v", err)
	}
	if applied2.Slot != 2 || !applied2.FullPermissions || !applied2.InputConfigured ||
		applied2.AltScreenMode != "always" || len(applied2.AllowRules) != 7 {
		t.Fatalf("expected slot 2 FullPermissions=true & InputConfigured=true & 7 allow rules, got %+v", applied2)
	}

	// apply all --json touches 1..10, preserves custom keys, and leaves slot 0 untouched.
	stdout.Reset()
	root = newRootCmd(BuildInfo{Version: "test"})
	root.SetOut(&stdout)
	root.SetErr(&stdout)
	root.SetArgs([]string{"agy", "permissions", "apply", "all", "--json"})
	if err := root.Execute(); err != nil {
		t.Fatalf("agy permissions apply all --json: %v", err)
	}
	var appliedAll []agents.AGYSlotPermissionsStatus
	if err := json.Unmarshal(stdout.Bytes(), &appliedAll); err != nil {
		t.Fatalf("unmarshal apply all: %v", err)
	}
	if len(appliedAll) != 10 {
		t.Fatalf("expected 10 slots from apply all, got %d", len(appliedAll))
	}
	for i, s := range appliedAll {
		if s.Slot != i+1 || !s.FullPermissions || !s.InputConfigured || s.AltScreenMode != "always" || len(s.AllowRules) != 7 {
			t.Fatalf("slot %d not full permissions + input configured after apply all: %+v", i+1, s)
		}
	}
	raw5, err := os.ReadFile(filepath.Join(cliDir5, "settings.json"))
	if err != nil {
		t.Fatal(err)
	}
	var doc5 map[string]any
	if err := json.Unmarshal(raw5, &doc5); err != nil {
		t.Fatal(err)
	}
	if doc5["model"] != "gemini-3.8-pro" || doc5["toolPermission"] != "always-proceed" || doc5["altScreenMode"] != "always" {
		t.Fatalf("unexpected slot 5 settings after apply all: %+v", doc5)
	}
	slot0Settings := filepath.Join(defaultHome, ".gemini", "antigravity-cli", "settings.json")
	if _, err := os.Stat(slot0Settings); !os.IsNotExist(err) {
		t.Fatalf("apply all must NEVER touch slot 0 settings (%q), err=%v", slot0Settings, err)
	}
	slot0Keybindings := filepath.Join(defaultHome, ".gemini", "antigravity-cli", "keybindings.json")
	if _, err := os.Stat(slot0Keybindings); !os.IsNotExist(err) {
		t.Fatalf("apply all must NEVER touch slot 0 keybindings (%q), err=%v", slot0Keybindings, err)
	}

	// 3. launchNativeAGY for slot 3 adds cwd to trustedWorkspaces while preserving exact --gemini_dir args.
	workDir := t.TempDir()
	origWd, err := os.Getwd()
	if err != nil {
		t.Fatal(err)
	}
	if err := os.Chdir(workDir); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.Chdir(origWd) })

	t.Setenv("GO_WANT_CLI_HELPER_PROCESS", "1")
	t.Setenv("AGF_CLI_TEST_NAME", "agy")
	t.Setenv("AGF_AGY_BIN", os.Args[0])

	stdout.Reset()
	root = newRootCmd(BuildInfo{Version: "test"})
	root.SetOut(&stdout)
	root.SetErr(&stdout)
	root.SetArgs([]string{"agy", "-3", "--model", "gemini-2.5-pro"})
	if err := root.Execute(); err != nil {
		t.Fatalf("agy -3 launchNativeAGY: %v", err)
	}
	var launched struct {
		Args []string `json:"args"`
	}
	if err := json.Unmarshal(stdout.Bytes(), &launched); err != nil {
		t.Fatalf("unmarshal launch output %q: %v", stdout.String(), err)
	}
	wantGemini3, _ := agents.AGYSlotGeminiDir(3)
	wantArgs := []string{"--gemini_dir", wantGemini3, "--model", "gemini-2.5-pro"}
	if !reflect.DeepEqual(launched.Args, wantArgs) {
		t.Fatalf("launchNativeAGY args = %v, want %v", launched.Args, wantArgs)
	}

	cliDir3, _ := agents.AGYSlotCLIDir(3)
	raw3, err := os.ReadFile(filepath.Join(cliDir3, "settings.json"))
	if err != nil {
		t.Fatal(err)
	}
	var doc3 map[string]any
	if err := json.Unmarshal(raw3, &doc3); err != nil {
		t.Fatal(err)
	}
	canonicalPath := func(p string) string {
		if resolved, err := filepath.EvalSymlinks(p); err == nil {
			return filepath.Clean(resolved)
		}
		return filepath.Clean(p)
	}
	twRaw, _ := doc3["trustedWorkspaces"].([]any)
	if len(twRaw) != 1 {
		t.Fatalf("expected %q in slot 3 trustedWorkspaces, got %v", workDir, doc3["trustedWorkspaces"])
	}
	gotWorkspace, ok := twRaw[0].(string)
	if !ok {
		t.Fatalf("expected string in slot 3 trustedWorkspaces, got %T (%v)", twRaw[0], doc3["trustedWorkspaces"])
	}
	gotPath := canonicalPath(gotWorkspace)
	wantPath := canonicalPath(workDir)
	if gotPath != wantPath {
		// Compare case-insensitively on Windows in case TempDir casing differs from Getwd().
		if runtime.GOOS != "windows" || !strings.EqualFold(gotPath, wantPath) {
			t.Fatalf("expected %q in slot 3 trustedWorkspaces, got %v", workDir, doc3["trustedWorkspaces"])
		}
	}
}

func TestAgyQuotaSlot0FilteringAndRefreshIsolation(t *testing.T) {
	slotsRoot := filepath.Join(t.TempDir(), "agy-slots")
	defaultHome := t.TempDir()
	t.Setenv("AGF_AGY_SLOTS_DIR", slotsRoot)
	t.Setenv("AGF_AGY_DEFAULT_HOME", defaultHome)
	t.Setenv("GO_WANT_CLI_HELPER_PROCESS", "1")
	t.Setenv("AGF_CLI_TEST_NAME", "agy")
	t.Setenv("AGF_AGY_BIN", os.Args[0])

	if err := os.MkdirAll(filepath.Join(defaultHome, ".gemini", "antigravity-cli"), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(defaultHome, ".gemini", "antigravity-cli", "antigravity-oauth-token"), []byte(`{"id_token_email":"slot0@example.com"}`), 0o600); err != nil {
		t.Fatal(err)
	}
	for _, slot := range []int{1, 2} {
		cliDir, _ := agents.AGYSlotCLIDir(slot)
		if err := os.MkdirAll(cliDir, 0o700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(cliDir, "antigravity-oauth-token"), []byte(`{"id_token_email":"slot`+string(rune('0'+slot))+`@example.com"}`), 0o600); err != nil {
			t.Fatal(err)
		}
	}

	seedCache := func() {
		if err := agents.SaveQuotaCache(map[int]*protocol.AGYSlotQuota{
			0: {Status: "ok", Gemini5h: &protocol.AGYQuotaBucket{Pct: 22}},
			1: {Status: "ok", Gemini5h: &protocol.AGYQuotaBucket{Pct: 11}},
			2: {Status: "ineligible", Message: "TOS_DISABLED"},
		}); err != nil {
			t.Fatal(err)
		}
	}

	// 1. `agf agy quota --slot 0 --json` and `agf agy quota -0 --json` filter output to Slot 0 only.
	seedCache()
	for _, args := range [][]string{
		{"agy", "quota", "--slot", "0", "--json"},
		{"agy", "quota", "-0", "--json"},
	} {
		var stdout bytes.Buffer
		root := newRootCmd(BuildInfo{Version: "test"})
		root.SetOut(&stdout)
		root.SetErr(&stdout)
		root.SetArgs(args)
		if err := root.Execute(); err != nil {
			t.Fatalf("%v failed: %v", args, err)
		}
		var out []protocol.AGYSlotSummary
		if err := json.Unmarshal(stdout.Bytes(), &out); err != nil {
			t.Fatalf("%v unmarshal failed: %v (%s)", args, err, stdout.String())
		}
		if len(out) != 1 || out[0].Slot != 0 || out[0].Quota == nil || out[0].Quota.Gemini5h == nil || out[0].Quota.Gemini5h.Pct != 22 {
			t.Fatalf("%v unexpected filtered output: %+v", args, out)
		}
	}

	// 2. `agf agy quota --refresh --slot 0 --json` and `-0` refresh ONLY Slot 0,
	// leaving Slot 1 at 11% and Slot 2 ineligible, and filtering output to Slot 0 only.
	for _, args := range [][]string{
		{"agy", "quota", "--refresh", "--slot", "0", "--json"},
		{"agy", "quota", "--refresh", "-0", "--json"},
	} {
		seedCache()
		var stdout bytes.Buffer
		root := newRootCmd(BuildInfo{Version: "test"})
		root.SetOut(&stdout)
		root.SetErr(&stdout)
		root.SetArgs(args)
		if err := root.Execute(); err != nil {
			t.Fatalf("%v failed: %v", args, err)
		}
		var out []protocol.AGYSlotSummary
		if err := json.Unmarshal(stdout.Bytes(), &out); err != nil {
			t.Fatalf("%v unmarshal failed: %v (%s)", args, err, stdout.String())
		}
		if len(out) != 1 || out[0].Slot != 0 {
			t.Fatalf("%v expected 1 output entry for slot 0, got %+v", args, out)
		}
		if out[0].Quota == nil || out[0].Quota.Gemini5h == nil || out[0].Quota.Gemini5h.Pct != 95 {
			t.Fatalf("%v expected refreshed slot 0 quota 95%%, got %+v", args, out[0].Quota)
		}
		cache := agents.LoadQuotaCache()
		if cache[1] == nil || cache[1].Gemini5h == nil || cache[1].Gemini5h.Pct != 11 {
			t.Fatalf("%v unexpectedly probed slot 1: %+v", args, cache[1])
		}
		if cache[2] == nil || cache[2].Status != "ineligible" {
			t.Fatalf("%v unexpectedly altered slot 2: %+v", args, cache[2])
		}
	}

	// 3. `agf agy quota --refresh --json` (no slot) refreshes healthy slots via RefreshAGYQuotaAuto,
	// skipping paused ineligible Slot 2 while updating Slots 0 and 1, and returns all 11 slots.
	seedCache()
	prevJitter := agents.GetAGYQuotaProbeJitterSeconds()
	agents.SetAGYQuotaProbeJitterSeconds(0)
	t.Cleanup(func() { agents.SetAGYQuotaProbeJitterSeconds(prevJitter) })

	var stdout bytes.Buffer
	root := newRootCmd(BuildInfo{Version: "test"})
	root.SetOut(&stdout)
	root.SetErr(&stdout)
	root.SetArgs([]string{"agy", "quota", "--refresh", "--json"})
	if err := root.Execute(); err != nil {
		t.Fatalf("agy quota --refresh failed: %v", err)
	}
	var all []protocol.AGYSlotSummary
	if err := json.Unmarshal(stdout.Bytes(), &all); err != nil {
		t.Fatalf("unmarshal refresh all output: %v", err)
	}
	if len(all) != 11 {
		t.Fatalf("expected 11 slots from refresh all, got %d", len(all))
	}
	cache := agents.LoadQuotaCache()
	if cache[0] == nil || cache[0].Gemini5h.Pct != 95 || cache[1] == nil || cache[1].Gemini5h.Pct != 95 {
		t.Fatalf("expected slots 0 and 1 refreshed to 95%%, got slot0=%+v slot1=%+v", cache[0], cache[1])
	}
	if cache[2] == nil || cache[2].Status != "ineligible" {
		t.Fatalf("expected paused ineligible slot 2 skipped by refresh-all, got %+v", cache[2])
	}
}

type agyEnvProbeResult struct {
	Args           []string `json:"args"`
	SSHSet         bool     `json:"ssh_set"`
	SSHVal         string   `json:"ssh_val"`
	ForceFile      string   `json:"force_file"`
	ACPForceFile   string   `json:"acp_force_file"`
	Term           string   `json:"term"`
	TermProgram    string   `json:"term_program"`
	LCTerminal     string   `json:"lc_terminal"`
	DisplaySet     bool     `json:"display_set"`
	Display        string   `json:"display"`
	WaylandDisplay string   `json:"wayland_display"`
	AGYCLIGraphics string   `json:"agy_cli_graphics"`
}

func buildAGYEnvProbeBinary(t *testing.T) string {
	t.Helper()
	srcDir := t.TempDir()
	if err := os.WriteFile(filepath.Join(srcDir, "go.mod"), []byte("module agyenvprobe\n\ngo 1.21\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	src := `package main

import (
	"encoding/json"
	"os"
)

func main() {
	sshVal, sshSet := os.LookupEnv("SSH_CONNECTION")
	dispVal, dispSet := os.LookupEnv("DISPLAY")
	out := map[string]any{
		"args":             os.Args[1:],
		"ssh_set":          sshSet,
		"ssh_val":          sshVal,
		"force_file":       os.Getenv("AGY_CLI_FORCE_FILE_TOKEN_STORAGE"),
		"acp_force_file":   os.Getenv("AGY_ACP_FORCE_FILE_STORAGE"),
		"term":             os.Getenv("TERM"),
		"term_program":     os.Getenv("TERM_PROGRAM"),
		"lc_terminal":      os.Getenv("LC_TERMINAL"),
		"display_set":      dispSet,
		"display":          dispVal,
		"wayland_display":  os.Getenv("WAYLAND_DISPLAY"),
		"agy_cli_graphics": os.Getenv("AGY_CLI_GRAPHICS"),
	}
	b, _ := json.Marshal(out)
	_, _ = os.Stdout.Write(append(b, '\n'))
}
`
	if err := os.WriteFile(filepath.Join(srcDir, "main.go"), []byte(src), 0o600); err != nil {
		t.Fatal(err)
	}
	binName := "agyenvprobe"
	if runtime.GOOS == "windows" {
		binName += ".exe"
	}
	binPath := filepath.Join(srcDir, binName)
	cmd := exec.Command("go", "build", "-o", binPath, ".")
	cmd.Dir = srcDir
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("build agy env probe: %v\n%s", err, string(out))
	}
	return binPath
}

func TestAgyLaunchAndLoginEnvPreservesTerminalAndRealSSH(t *testing.T) {
	probeBin := buildAGYEnvProbeBinary(t)

	workDir := t.TempDir()
	origWd, err := os.Getwd()
	if err != nil {
		t.Fatal(err)
	}
	if err := os.Chdir(workDir); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.Chdir(origWd) })

	runProbe := func(t *testing.T, fn func(stdout, stderr *bytes.Buffer) error) agyEnvProbeResult {
		t.Helper()
		var stdout, stderr bytes.Buffer
		if err := fn(&stdout, &stderr); err != nil {
			t.Fatalf("command failed: %v (stderr=%q)", err, stderr.String())
		}
		var res agyEnvProbeResult
		if err := json.Unmarshal(stdout.Bytes(), &res); err != nil {
			t.Fatalf("unmarshal probe output %q: %v", stdout.String(), err)
		}
		return res
	}

	setupEnv := func(t *testing.T) {
		t.Helper()
		t.Setenv("AGF_AGY_SLOTS_DIR", filepath.Join(t.TempDir(), "agy-slots"))
		t.Setenv("AGF_AGY_DEFAULT_HOME", t.TempDir())
		t.Setenv("AGF_AGY_BIN", probeBin)
		t.Setenv("TERM", "xterm-256color")
		t.Setenv("TERM_PROGRAM", "WezTerm")
		t.Setenv("LC_TERMINAL", "iTerm2")
		t.Setenv("DISPLAY", ":0")
		t.Setenv("WAYLAND_DISPLAY", "wayland-0")
		t.Setenv("AGY_CLI_GRAPHICS", "kitty")
	}

	assertTerminalAndStorage := func(t *testing.T, label string, res agyEnvProbeResult, expectDisplay bool) {
		t.Helper()
		if res.ForceFile != "1" || res.ACPForceFile != "1" {
			t.Fatalf("%s expected force file storage env=1, got force_file=%q acp=%q", label, res.ForceFile, res.ACPForceFile)
		}
		if res.Term != "xterm-256color" || res.TermProgram != "WezTerm" || res.LCTerminal != "iTerm2" || res.AGYCLIGraphics != "kitty" {
			t.Fatalf("%s altered terminal env: %+v", label, res)
		}
		if expectDisplay {
			if !res.DisplaySet || res.Display != ":0" || res.WaylandDisplay != "wayland-0" {
				t.Fatalf("%s expected DISPLAY=:0 and WAYLAND_DISPLAY=wayland-0 preserved, got %+v", label, res)
			}
		} else if res.DisplaySet || res.WaylandDisplay != "" {
			t.Fatalf("%s headless login should strip DISPLAY/WAYLAND_DISPLAY, got %+v", label, res)
		}
	}

	t.Run("local_terminal", func(t *testing.T) {
		setupEnv(t)
		t.Setenv("SSH_CONNECTION", "")
		_ = os.Unsetenv("SSH_CONNECTION")

		tuiRes := runProbe(t, func(stdout, stderr *bytes.Buffer) error {
			return launchNativeAGY(context.Background(), 1, []string{"--model", "gemini-2.5-pro"}, strings.NewReader(""), stdout, stderr)
		})
		assertTerminalAndStorage(t, "launchNativeAGY", tuiRes, true)
		if tuiRes.SSHSet || tuiRes.SSHVal != "" {
			t.Fatalf("launchNativeAGY must not inject SSH_CONNECTION, got set=%v val=%q", tuiRes.SSHSet, tuiRes.SSHVal)
		}

		loginRes := runProbe(t, func(stdout, stderr *bytes.Buffer) error {
			return runAGYLoginInteractive(context.Background(), 1, false, nil, strings.NewReader(""), stdout, stderr)
		})
		assertTerminalAndStorage(t, "runAGYLoginInteractive", loginRes, true)
		if loginRes.SSHSet || loginRes.SSHVal != "" {
			t.Fatalf("runAGYLoginInteractive must not inject SSH_CONNECTION, got set=%v val=%q", loginRes.SSHSet, loginRes.SSHVal)
		}

		headlessRes := runProbe(t, func(stdout, stderr *bytes.Buffer) error {
			return runAGYLoginInteractive(context.Background(), 1, true, nil, strings.NewReader(""), stdout, stderr)
		})
		assertTerminalAndStorage(t, "runAGYLoginInteractive(headless)", headlessRes, false)
		if headlessRes.SSHSet || headlessRes.SSHVal != "" {
			t.Fatalf("runAGYLoginInteractive(headless) must not inject SSH_CONNECTION, got set=%v val=%q", headlessRes.SSHSet, headlessRes.SSHVal)
		}
	})

	t.Run("real_ssh_session", func(t *testing.T) {
		const realSSH = "10.0.0.2 51234 10.0.0.1 22"
		setupEnv(t)
		t.Setenv("SSH_CONNECTION", realSSH)

		tuiRes := runProbe(t, func(stdout, stderr *bytes.Buffer) error {
			return launchNativeAGY(context.Background(), 1, nil, strings.NewReader(""), stdout, stderr)
		})
		assertTerminalAndStorage(t, "launchNativeAGY(ssh)", tuiRes, true)
		if !tuiRes.SSHSet || tuiRes.SSHVal != realSSH {
			t.Fatalf("launchNativeAGY(ssh) expected SSH_CONNECTION=%q, got set=%v val=%q", realSSH, tuiRes.SSHSet, tuiRes.SSHVal)
		}

		loginRes := runProbe(t, func(stdout, stderr *bytes.Buffer) error {
			return runAGYLoginInteractive(context.Background(), 1, false, nil, strings.NewReader(""), stdout, stderr)
		})
		assertTerminalAndStorage(t, "runAGYLoginInteractive(ssh)", loginRes, true)
		if !loginRes.SSHSet || loginRes.SSHVal != realSSH {
			t.Fatalf("runAGYLoginInteractive(ssh) expected SSH_CONNECTION=%q, got set=%v val=%q", realSSH, loginRes.SSHSet, loginRes.SSHVal)
		}
	})
}
