package cli

import (
	"bytes"
	"crypto/ed25519"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/node/agents"
	"github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/node/updater"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestMain(m *testing.M) {
	if os.Getenv("GO_WANT_CLI_HELPER_PROCESS") == "1" {
		runCLIHelperProcess()
		return
	}
	os.Exit(m.Run())
}

func runCLIHelperProcess() {
	if os.Getenv("AGF_CLI_TEST_NAME") == "agy" && len(os.Args) > 1 {
		for i := 1; i < len(os.Args)-1; i++ {
			if os.Args[i] == "usage" && os.Args[i+1] == "--json" {
				_, _ = os.Stdout.WriteString(`{"conversation_id":"","status":"SUCCESS","command":{"name":"usage","data":{"groups":[{"name":"Gemini Models","description":"Models within this group: Gemini 4 Neon, Gemini 2.5 Pro","buckets":[{"id":"gemini-weekly","window":"weekly","remaining_fraction":0.70,"reset_time":"2026-12-12T21:54:13Z"},{"id":"gemini-5h","window":"5h","remaining_fraction":0.95,"reset_time":"2026-12-07T16:57:22Z"}]},{"name":"Claude and GPT models","description":"Models within this group: Claude Opus 5.5","buckets":[{"id":"3p-weekly","window":"weekly","remaining_fraction":0.56,"reset_time":"2026-12-09T00:53:56Z"},{"id":"3p-5h","window":"5h","remaining_fraction":1,"reset_time":"1970-01-01T00:00:00Z"}]}]}}}` + "\n")
				os.Exit(0)
			}
		}
	}
	wd, _ := os.Getwd()
	out := struct {
		Name   string   `json:"name"`
		Args   []string `json:"args"`
		Home   string   `json:"home"`
		Cwd    string   `json:"cwd"`
		Leaked []string `json:"leaked"`
	}{
		Name: os.Getenv("AGF_CLI_TEST_NAME"),
		Args: os.Args[1:],
		Home: os.Getenv("HOME"),
		Cwd:  wd,
	}
	for _, kv := range os.Environ() {
		k, _, _ := strings.Cut(kv, "=")
		uk := strings.ToUpper(k)
		if strings.HasPrefix(uk, "GOOGLE_") || strings.HasPrefix(uk, "GEMINI_") || strings.HasPrefix(uk, "ANTIGRAVITY_") {
			out.Leaked = append(out.Leaked, k)
		}
	}
	b, _ := json.Marshal(out)
	_, _ = os.Stdout.Write(append(b, '\n'))
	os.Exit(0)
}

func TestAgySlotShorthandAndLoginAndAccounts(t *testing.T) {
	slotsRoot := filepath.Join(t.TempDir(), "agy-slots")
	t.Setenv("AGF_AGY_SLOTS_DIR", slotsRoot)
	t.Setenv("GO_WANT_CLI_HELPER_PROCESS", "1")
	t.Setenv("AGF_AGY_BIN", os.Args[0])
	t.Setenv("AGF_CLI_TEST_NAME", "agy")
	t.Setenv("GOOGLE_API_KEY", "secret-should-be-stripped")
	t.Setenv("GEMINI_API_KEY", "secret-should-be-stripped")
	t.Setenv("ANTIGRAVITY_TOKEN", "secret-should-be-stripped")

	// 1. agf agy -3 --model gemini-2.5-pro
	root := newRootCmd(BuildInfo{Version: "test"})
	var stdout bytes.Buffer
	root.SetOut(&stdout)
	root.SetErr(&stdout)
	root.SetArgs([]string{"agy", "-3", "--model", "gemini-2.5-pro"})
	if err := root.Execute(); err != nil {
		t.Fatalf("agy -3 execute: %v", err)
	}

	var got struct {
		Args   []string `json:"args"`
		Home   string   `json:"home"`
		Leaked []string `json:"leaked"`
	}
	if err := json.Unmarshal(stdout.Bytes(), &got); err != nil {
		t.Fatalf("unmarshal helper output %q: %v", stdout.String(), err)
	}
	if len(got.Leaked) != 0 {
		t.Fatalf("expected GOOGLE/GEMINI/ANTIGRAVITY env stripped, leaked=%v", got.Leaked)
	}
	if !strings.Contains(got.Home, filepath.Join("slot-3", "native-home")) {
		t.Fatalf("expected slot-3 home, got %q", got.Home)
	}
	wantGemini3, _ := agents.AGYSlotGeminiDir(3)
	if len(got.Args) != 4 || got.Args[0] != "--gemini_dir" || got.Args[1] != wantGemini3 || got.Args[2] != "--model" || got.Args[3] != "gemini-2.5-pro" {
		t.Fatalf("unexpected passthrough args: %v (want --gemini_dir %q --model gemini-2.5-pro)", got.Args, wantGemini3)
	}

	// 2. agf agy login -10
	stdout.Reset()
	root = newRootCmd(BuildInfo{Version: "test"})
	root.SetOut(&stdout)
	root.SetErr(&stdout)
	root.SetArgs([]string{"agy", "login", "-10"})
	if err := root.Execute(); err != nil {
		t.Fatalf("agy login -10 execute: %v", err)
	}
	if err := json.Unmarshal(stdout.Bytes(), &got); err != nil {
		t.Fatalf("unmarshal login helper output %q: %v", stdout.String(), err)
	}
	if !strings.Contains(got.Home, filepath.Join("slot-10", "native-home")) {
		t.Fatalf("expected slot-10 home, got %q", got.Home)
	}
	wantGemini10, _ := agents.AGYSlotGeminiDir(10)
	if len(got.Args) != 2 || got.Args[0] != "--gemini_dir" || got.Args[1] != wantGemini10 {
		t.Fatalf("expected [--gemini_dir %q] args, got %v", wantGemini10, got.Args)
	}

	// 2b. --gemini_dir already supplied is not duplicated
	stdout.Reset()
	root = newRootCmd(BuildInfo{Version: "test"})
	root.SetOut(&stdout)
	root.SetErr(&stdout)
	root.SetArgs([]string{"agy", "-3", "--gemini_dir", "/custom/dir", "-p", "hi"})
	if err := root.Execute(); err != nil {
		t.Fatalf("agy -3 custom gemini_dir execute: %v", err)
	}
	if err := json.Unmarshal(stdout.Bytes(), &got); err != nil {
		t.Fatalf("unmarshal helper output %q: %v", stdout.String(), err)
	}
	if len(got.Args) != 4 || got.Args[0] != "--gemini_dir" || got.Args[1] != "/custom/dir" {
		t.Fatalf("expected custom --gemini_dir preserved without duplicate, got %v", got.Args)
	}

	// 3. Invalid slot -11 rejected
	root = newRootCmd(BuildInfo{Version: "test"})
	root.SetArgs([]string{"agy", "-11"})
	if err := root.Execute(); err == nil {
		t.Fatal("expected error for slot -11, got nil")
	}

	// 4. agf agy accounts --json
	slot2Cred := filepath.Join(slotsRoot, "slot-2", "native-home", ".gemini", "google_accounts.json")
	if err := os.MkdirAll(filepath.Dir(slot2Cred), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(slot2Cred, []byte(`{"active":"user2@example.com"}`), 0o600); err != nil {
		t.Fatal(err)
	}

	stdout.Reset()
	root = newRootCmd(BuildInfo{Version: "test"})
	root.SetOut(&stdout)
	root.SetArgs([]string{"agy", "accounts", "--json"})
	if err := root.Execute(); err != nil {
		t.Fatalf("agy accounts --json: %v", err)
	}
	var slots []protocol.AGYSlotSummary
	if err := json.Unmarshal(stdout.Bytes(), &slots); err != nil {
		t.Fatalf("unmarshal accounts json: %v", err)
	}
	if len(slots) != 11 {
		t.Fatalf("expected 11 slots (0..10), got %d", len(slots))
	}
	if slots[0].Slot != 0 {
		t.Fatalf("expected first slot to be 0, got %+v", slots[0])
	}
	if slots[2].Slot != 2 || !slots[2].LoggedIn || slots[2].AccountHint != "user2@example.com" {
		t.Fatalf("expected slot 2 logged in as user2@example.com, got %+v", slots[2])
	}

	// 5. agf agy accounts (table)
	stdout.Reset()
	root = newRootCmd(BuildInfo{Version: "test"})
	root.SetOut(&stdout)
	root.SetArgs([]string{"agy", "accounts"})
	if err := root.Execute(); err != nil {
		t.Fatalf("agy accounts table: %v", err)
	}
	if !strings.Contains(stdout.String(), "SLOT") || !strings.Contains(stdout.String(), "0 (default)") || !strings.Contains(stdout.String(), "user2@example.com") {
		t.Fatalf("unexpected table output:\n%s", stdout.String())
	}
}

func TestPassthroughAgentLaunchers(t *testing.T) {
	t.Setenv("GO_WANT_CLI_HELPER_PROCESS", "1")
	t.Setenv("AGF_CLAUDE_BIN", os.Args[0])
	t.Setenv("AGF_CODEX_BIN", os.Args[0])
	t.Setenv("AGF_ZCODE_BIN", os.Args[0])
	t.Setenv("AGF_HERMES_BIN", os.Args[0])

	for _, name := range []string{"claude", "codex", "zcode", "hermes"} {
		t.Run(name, func(t *testing.T) {
			t.Setenv("AGF_CLI_TEST_NAME", name)
			var stdout bytes.Buffer
			root := newRootCmd(BuildInfo{Version: "test"})
			root.SetOut(&stdout)
			root.SetErr(&stdout)
			root.SetArgs([]string{name, "--resume", "sess-123", "--custom-flag", "val"})
			if err := root.Execute(); err != nil {
				t.Fatalf("%s execute: %v", name, err)
			}

			var got struct {
				Name string   `json:"name"`
				Args []string `json:"args"`
			}
			if err := json.Unmarshal(stdout.Bytes(), &got); err != nil {
				t.Fatalf("unmarshal helper output %q: %v", stdout.String(), err)
			}
			if got.Name != name {
				t.Fatalf("helper name = %q, want %q", got.Name, name)
			}
			wantArgs := []string{"--resume", "sess-123", "--custom-flag", "val"}
			if strings.Join(got.Args, "|") != strings.Join(wantArgs, "|") {
				t.Fatalf("passthrough args = %v, want %v", got.Args, wantArgs)
			}
		})
	}
}

func TestUpgradeCheckCommand(t *testing.T) {
	hubPub, hubPriv, err := protocol.GenerateKeyPair()
	if err != nil {
		t.Fatalf("GenerateKeyPair: %v", err)
	}

	dir := t.TempDir()
	keyPath := filepath.Join(dir, "node.key")
	_, nodePriv, _ := protocol.GenerateKeyPair()
	if err := protocol.SavePrivateKey(keyPath, nodePriv); err != nil {
		t.Fatal(err)
	}

	binBytes := []byte("fake-agf-v2")
	sum := sha256.Sum256(binBytes)
	shaHex := hex.EncodeToString(sum[:])
	target := updater.DefaultTarget()
	canonical := fmt.Sprintf("%s|%s|%s|%d", "2.0.0", target, shaHex, len(binBytes))
	sig := base64.StdEncoding.EncodeToString(ed25519.Sign(hubPriv, []byte(canonical)))

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/api/v1/releases/agf/"+target+"/manifest.json" {
			http.NotFound(w, r)
			return
		}
		_ = json.NewEncoder(w).Encode(protocol.ReleaseManifest{
			Version:     "2.0.0",
			Target:      target,
			SHA256:      shaHex,
			DownloadURL: "/api/v1/releases/agf/" + target + "/binary",
			Signature:   sig,
			SizeBytes:   int64(len(binBytes)),
			PublishedAt: time.Now().UTC(),
		})
	}))
	defer srv.Close()

	cfgPath := filepath.Join(dir, "node.yaml")
	if err := config.Save(cfgPath, &config.NodeConfig{
		HubURL:         srv.URL,
		NodeID:         "node-up-1",
		NodeName:       "up-box",
		PrivateKeyPath: keyPath,
		HubPublicKey:   protocol.EncodePublicKey(hubPub),
		ProxyMode:      config.ProxyModeDirect,
	}); err != nil {
		t.Fatalf("save config: %v", err)
	}

	var stdout bytes.Buffer
	root := newRootCmd(BuildInfo{Version: "1.0.0"})
	root.SetOut(&stdout)
	root.SetErr(&stdout)
	root.SetArgs([]string{"--config", cfgPath, "upgrade", "--check"})
	if err := root.Execute(); err != nil {
		t.Fatalf("upgrade --check failed: %v", err)
	}
	if !strings.Contains(stdout.String(), "Update available: 1.0.0 -> 2.0.0") {
		t.Fatalf("unexpected upgrade --check output: %q", stdout.String())
	}
}

func TestRootNonTTYShowsHelpAndInteractiveMenu(t *testing.T) {
	// Non-TTY root command shows help without waiting on stdin.
	var helpOut bytes.Buffer
	root := newRootCmd(BuildInfo{Version: "test-ver"})
	root.SetOut(&helpOut)
	root.SetErr(&helpOut)
	root.SetArgs(nil)
	if err := root.Execute(); err != nil {
		t.Fatalf("root non-TTY execute: %v", err)
	}
	if !strings.Contains(helpOut.String(), "Agent Fleet unified node daemon and CLI") {
		t.Fatalf("expected root help output, got:\n%s", helpOut.String())
	}

	// Interactive menu prints Chinese options and exits cleanly on 0.
	var menuOut bytes.Buffer
	err := runInteractiveMenu(
		root,
		strings.NewReader("0\n"),
		&menuOut,
		filepath.Join(t.TempDir(), "missing-node.yaml"),
		filepath.Join(t.TempDir(), "missing-auth.json"),
		config.ProxyModeDirect,
		BuildInfo{Version: "v6-test"},
	)
	if err != nil {
		t.Fatalf("runInteractiveMenu exit: %v", err)
	}
	if !strings.Contains(menuOut.String(), "Agent Fleet 控制台") || !strings.Contains(menuOut.String(), "已退出") {
		t.Fatalf("unexpected interactive menu output:\n%s", menuOut.String())
	}
	_ = runtime.GOOS
}

func TestAgyQuotaGroupsAndAutoCLI(t *testing.T) {
	slotsRoot := filepath.Join(t.TempDir(), "agy-slots")
	t.Setenv("AGF_AGY_SLOTS_DIR", slotsRoot)
	t.Setenv("GO_WANT_CLI_HELPER_PROCESS", "1")
	t.Setenv("AGF_AGY_BIN", os.Args[0])
	t.Setenv("AGF_CLI_TEST_NAME", "agy")

	// Mark slots 2 and 5 logged in via antigravity-oauth-token.
	for slot, email := range map[int]string{2: "two@example.com", 5: "five@example.com"} {
		cdir, err := agents.AGYSlotCLIDir(slot)
		if err != nil {
			t.Fatal(err)
		}
		if err := os.MkdirAll(cdir, 0o700); err != nil {
			t.Fatal(err)
		}
		tokBytes, _ := json.Marshal(map[string]string{"id_token_email": email, "access_token": "tok"})
		if err := os.WriteFile(filepath.Join(cdir, "antigravity-oauth-token"), tokBytes, 0o600); err != nil {
			t.Fatal(err)
		}
	}

	// 1. agf agy group set 2 team-alpha && agf agy group set 5 team-alpha
	for _, slotStr := range []string{"2", "5"} {
		var out bytes.Buffer
		root := newRootCmd(BuildInfo{Version: "test"})
		root.SetOut(&out)
		root.SetArgs([]string{"agy", "group", "set", slotStr, "team-alpha"})
		if err := root.Execute(); err != nil {
			t.Fatalf("agy group set %s: %v", slotStr, err)
		}
		if !strings.Contains(out.String(), "assigned to rotation group") {
			t.Fatalf("unexpected group set output: %q", out.String())
		}
	}

	// 2. agf agy groups (table & --json)
	var groupsOut bytes.Buffer
	root := newRootCmd(BuildInfo{Version: "test"})
	root.SetOut(&groupsOut)
	root.SetArgs([]string{"agy", "groups"})
	if err := root.Execute(); err != nil {
		t.Fatalf("agy groups: %v", err)
	}
	if !strings.Contains(groupsOut.String(), "team-alpha") || !strings.Contains(groupsOut.String(), "two@example.com") {
		t.Fatalf("unexpected agy groups table:\n%s", groupsOut.String())
	}

	groupsOut.Reset()
	root = newRootCmd(BuildInfo{Version: "test"})
	root.SetOut(&groupsOut)
	root.SetArgs([]string{"agy", "groups", "--json"})
	if err := root.Execute(); err != nil {
		t.Fatalf("agy groups --json: %v", err)
	}
	var grouped []protocol.AGYSlotSummary
	if err := json.Unmarshal(groupsOut.Bytes(), &grouped); err != nil || len(grouped) != 2 {
		t.Fatalf("expected 2 grouped slots in json, got %+v (err=%v)", grouped, err)
	}

	// 3. agf agy quota --refresh --slot 2 && agf agy quota
	var quotaOut bytes.Buffer
	root = newRootCmd(BuildInfo{Version: "test"})
	root.SetOut(&quotaOut)
	root.SetArgs([]string{"agy", "quota", "--refresh", "--slot", "2"})
	if err := root.Execute(); err != nil {
		t.Fatalf("agy quota --refresh --slot 2: %v", err)
	}
	if !strings.Contains(quotaOut.String(), "95%/70%") || !strings.Contains(quotaOut.String(), "100%/56%") {
		t.Fatalf("unexpected quota table output:\n%s", quotaOut.String())
	}

	// Seed slot 5 with higher Claude quota (100/90) vs slot 2 (100/56), then verify auto picks slot 5 for Claude.
	cache := agents.LoadQuotaCache()
	cache[5] = &protocol.AGYSlotQuota{
		Status:       "ok",
		Gemini5h:     &protocol.AGYQuotaBucket{Pct: 10},
		GeminiWeekly: &protocol.AGYQuotaBucket{Pct: 10},
		Claude5h:     &protocol.AGYQuotaBucket{Pct: 100},
		ClaudeWeekly: &protocol.AGYQuotaBucket{Pct: 90},
	}
	if err := agents.SaveQuotaCache(cache); err != nil {
		t.Fatal(err)
	}

	// 4. agf agy auto --group team-alpha --model claude-opus-4-5 -p hello
	var autoOut bytes.Buffer
	root = newRootCmd(BuildInfo{Version: "test"})
	root.SetOut(&autoOut)
	root.SetErr(&autoOut)
	root.SetArgs([]string{"agy", "auto", "--group", "team-alpha", "--model", "claude-opus-4-5", "-p", "hello"})
	if err := root.Execute(); err != nil {
		t.Fatalf("agy auto execute: %v", err)
	}
	var launched struct {
		Args []string `json:"args"`
		Home string   `json:"home"`
	}
	if err := json.Unmarshal(autoOut.Bytes(), &launched); err != nil {
		t.Fatalf("unmarshal agy auto output %q: %v", autoOut.String(), err)
	}
	if !strings.Contains(launched.Home, filepath.Join("slot-5", "native-home")) {
		t.Fatalf("expected agy auto to pick slot 5 for claude, got home=%q", launched.Home)
	}
	wantGDir5, _ := agents.AGYSlotGeminiDir(5)
	if len(launched.Args) < 4 || launched.Args[0] != "--gemini_dir" || launched.Args[1] != wantGDir5 {
		t.Fatalf("expected --gemini_dir %q in auto launch args, got %v", wantGDir5, launched.Args)
	}

	// 5. agf agy group clear 5
	var clearOut bytes.Buffer
	root = newRootCmd(BuildInfo{Version: "test"})
	root.SetOut(&clearOut)
	root.SetArgs([]string{"agy", "group", "clear", "5"})
	if err := root.Execute(); err != nil {
		t.Fatalf("agy group clear 5: %v", err)
	}
	if !strings.Contains(clearOut.String(), "Cleared rotation group for slot 5") {
		t.Fatalf("unexpected group clear output: %q", clearOut.String())
	}
	if g := agents.LoadRotationGroups(); g[5] != "" || g[2] != "team-alpha" {
		t.Fatalf("unexpected rotation groups after clear: %+v", g)
	}
}

func TestOpenDaemonLogFileCreateAppendAndRotate(t *testing.T) {
	if _, err := openDaemonLogFile(""); err == nil {
		t.Fatal("expected error for empty log path")
	}

	logPath := filepath.Join(t.TempDir(), "nested", "logs", "daemon.log")

	// 1. Creates parent dir and writes initial line.
	f1, err := openDaemonLogFile(logPath)
	if err != nil {
		t.Fatalf("openDaemonLogFile first open: %v", err)
	}
	if _, err := f1.WriteString("line-1\n"); err != nil {
		t.Fatal(err)
	}
	_ = f1.Close()

	// 2. Re-opening under size limit appends rather than truncating.
	f2, err := openDaemonLogFile(logPath)
	if err != nil {
		t.Fatalf("openDaemonLogFile second open: %v", err)
	}
	if _, err := f2.WriteString("line-2\n"); err != nil {
		t.Fatal(err)
	}
	_ = f2.Close()

	content, err := os.ReadFile(logPath)
	if err != nil {
		t.Fatal(err)
	}
	if string(content) != "line-1\nline-2\n" {
		t.Fatalf("expected appended log lines, got %q", string(content))
	}

	// 3. Growing past 10 MiB rotates daemon.log -> daemon.log.1 (replacing any older .1).
	backupPath := logPath + ".1"
	if err := os.WriteFile(backupPath, []byte("stale-backup\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	if err := os.Truncate(logPath, daemonLogMaxBytes+1); err != nil {
		t.Fatal(err)
	}

	f3, err := openDaemonLogFile(logPath)
	if err != nil {
		t.Fatalf("openDaemonLogFile after overshoot: %v", err)
	}
	if _, err := f3.WriteString("fresh-after-rotate\n"); err != nil {
		t.Fatal(err)
	}
	_ = f3.Close()

	rotatedInfo, err := os.Stat(backupPath)
	if err != nil {
		t.Fatalf("expected rotated backup %s: %v", backupPath, err)
	}
	if rotatedInfo.Size() != daemonLogMaxBytes+1 {
		t.Fatalf("rotated backup size = %d, want %d", rotatedInfo.Size(), daemonLogMaxBytes+1)
	}
	freshContent, err := os.ReadFile(logPath)
	if err != nil {
		t.Fatal(err)
	}
	if string(freshContent) != "fresh-after-rotate\n" {
		t.Fatalf("expected fresh log file after rotation, got %q", string(freshContent))
	}
}
