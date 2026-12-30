package cli

import (
	"bytes"
	"context"
	"crypto/ed25519"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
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
	if os.Getenv("AGF_CLI_TEST_NAME") == "agy_acp_chat" {
		dec := json.NewDecoder(os.Stdin)
		for {
			var req map[string]any
			if dec.Decode(&req) != nil {
				os.Exit(0)
			}
			method, _ := req["method"].(string)
			result := `{}`
			switch method {
			case "initialize":
				result = `{"protocolVersion":2,"agentInfo":{"name":"antigravity-acp","version":"1.5.27"},"agentCapabilities":{"sessionCapabilities":{"resume":{}}}}`
			case "session/new", "session/resume":
				result = `{"sessionId":"cli-chat-native-1"}`
			case "session/prompt":
				_, _ = os.Stdout.WriteString(`{"jsonrpc":"2.0","method":"session/update","params":{"sessionId":"cli-chat-native-1","update":{"sessionUpdate":"tool_call","toolCallId":"t1","title":"Run update_steps","status":"completed","rawInput":{"steps":[{"title":"Step 1","status":"done"}]}}}}` + "\n")
				_, _ = os.Stdout.WriteString(`{"jsonrpc":"2.0","method":"session/update","params":{"sessionId":"cli-chat-native-1","update":{"sessionUpdate":"tool_call","toolCallId":"t2","kind":"execute","title":"Run go test","status":"completed","rawInput":{"CommandLine":"go test ./..."},"rawOutput":{"exitCode":0}}}}` + "\n")
				_, _ = os.Stdout.WriteString(`{"jsonrpc":"2.0","method":"session/update","params":{"sessionId":"cli-chat-native-1","update":{"sessionUpdate":"agent_message_chunk","content":{"type":"text","text":"cli-acp-ok"}}}}` + "\n")
				result = `{"stopReason":"end_turn"}`
			}
			if req["id"] != nil {
				b, _ := json.Marshal(map[string]any{"jsonrpc": "2.0", "id": req["id"], "result": json.RawMessage(result)})
				_, _ = os.Stdout.Write(append(b, '\n'))
			}
		}
	}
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
		if uk == "GEMINI_HOME" {
			continue // t3code contract explicitly sets isolated GEMINI_HOME
		}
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

	// 2. agf agy login -10 (runs official `agy acp --gemini-dir <dir> --app-data-dir antigravity-acp --login`)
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
	wantLoginArgs := []string{"acp", "--gemini-dir", wantGemini10, "--app-data-dir", agents.AntigravityAppDataDirName, "--login"}
	if strings.Join(got.Args, "\x00") != strings.Join(wantLoginArgs, "\x00") {
		t.Fatalf("expected %v args, got %v", wantLoginArgs, got.Args)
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
	downloadURL := "/api/v1/releases/agf/" + target + "/binary"
	canonical := fmt.Sprintf("%s|%s|%s|%d|%s", "2.0.0", target, shaHex, len(binBytes), downloadURL)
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
			SignatureV2: sig,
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

	// Mark slots 2, 3, and 5 logged in via antigravity-oauth-token.
	// Slot 3 remains untouched in the default "default" rotation group.
	for slot, email := range map[int]string{2: "two@example.com", 3: "three@example.com", 5: "five@example.com"} {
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

	// 0. agf agy accounts --json shows slot 0 has empty rotation group and untouched slots 1..10 default to "default".
	var accountsOut bytes.Buffer
	root := newRootCmd(BuildInfo{Version: "test"})
	root.SetOut(&accountsOut)
	root.SetArgs([]string{"agy", "accounts", "--json"})
	if err := root.Execute(); err != nil {
		t.Fatalf("agy accounts --json: %v", err)
	}
	var acctSlots []protocol.AGYSlotSummary
	if err := json.Unmarshal(accountsOut.Bytes(), &acctSlots); err != nil || len(acctSlots) != 11 {
		t.Fatalf("expected 11 slots from agy accounts --json, got %d (err=%v)", len(acctSlots), err)
	}
	if acctSlots[0].RotationGroup != "" {
		t.Fatalf("expected slot 0 RotationGroup empty, got %q", acctSlots[0].RotationGroup)
	}
	for i := 1; i <= 10; i++ {
		if acctSlots[i].RotationGroup != agents.DefaultAGYRotationGroup {
			t.Fatalf("expected untouched slot %d RotationGroup=%q, got %q", i, agents.DefaultAGYRotationGroup, acctSlots[i].RotationGroup)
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
	root = newRootCmd(BuildInfo{Version: "test"})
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
	if err := json.Unmarshal(groupsOut.Bytes(), &grouped); err != nil || len(grouped) != 10 {
		t.Fatalf("expected 10 grouped slots in json (2 team-alpha + 8 default), got %d (err=%v): %+v", len(grouped), err, grouped)
	}
	groupBySlot := make(map[int]string, len(grouped))
	for _, s := range grouped {
		groupBySlot[s.Slot] = s.RotationGroup
	}
	for slot := 1; slot <= 10; slot++ {
		wantGrp := agents.DefaultAGYRotationGroup
		if slot == 2 || slot == 5 {
			wantGrp = "team-alpha"
		}
		if groupBySlot[slot] != wantGrp {
			t.Fatalf("slot %d group = %q, want %q", slot, groupBySlot[slot], wantGrp)
		}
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

	// 4b. agf agy auto WITHOUT --group defaults to "default" and launches untouched logged-in slot 3.
	autoOut.Reset()
	root = newRootCmd(BuildInfo{Version: "test"})
	root.SetOut(&autoOut)
	root.SetErr(&autoOut)
	root.SetArgs([]string{"agy", "auto", "--model", "gemini-2.5-pro", "-p", "hello-default"})
	if err := root.Execute(); err != nil {
		t.Fatalf("agy auto (without --group) execute: %v", err)
	}
	var launchedDefault struct {
		Args []string `json:"args"`
		Home string   `json:"home"`
	}
	if err := json.Unmarshal(autoOut.Bytes(), &launchedDefault); err != nil {
		t.Fatalf("unmarshal agy auto default output %q: %v", autoOut.String(), err)
	}
	if !strings.Contains(launchedDefault.Home, filepath.Join("slot-3", "native-home")) {
		t.Fatalf("expected agy auto without --group to pick untouched slot 3 in default group, got home=%q", launchedDefault.Home)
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
	g := agents.LoadRotationGroups()
	if g[5] != "" || g[2] != "team-alpha" || g[1] != agents.DefaultAGYRotationGroup {
		t.Fatalf("unexpected rotation groups after clear: %+v", g)
	}

	groupsOut.Reset()
	root = newRootCmd(BuildInfo{Version: "test"})
	root.SetOut(&groupsOut)
	root.SetArgs([]string{"agy", "groups", "--json"})
	if err := root.Execute(); err != nil {
		t.Fatalf("agy groups --json after clear: %v", err)
	}
	grouped = nil
	if err := json.Unmarshal(groupsOut.Bytes(), &grouped); err != nil || len(grouped) != 9 {
		t.Fatalf("expected 9 grouped slots after clearing slot 5, got %d (err=%v): %+v", len(grouped), err, grouped)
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
	if _, err := f1.Write([]byte("line-1\n")); err != nil {
		t.Fatal(err)
	}
	_ = f1.Close()

	// 2. Re-opening under size limit appends rather than truncating.
	f2, err := openDaemonLogFile(logPath)
	if err != nil {
		t.Fatalf("openDaemonLogFile second open: %v", err)
	}
	if _, err := f2.Write([]byte("line-2\n")); err != nil {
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
	if _, err := f3.Write([]byte("fresh-after-rotate\n")); err != nil {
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

func TestAgyACPSubcommandHeadlessLoginAndChat(t *testing.T) {
	slotsRoot := filepath.Join(t.TempDir(), "agy-slots")
	t.Setenv("AGF_AGY_SLOTS_DIR", slotsRoot)
	t.Setenv("GO_WANT_CLI_HELPER_PROCESS", "1")
	t.Setenv("AGF_AGY_BIN", os.Args[0])
	t.Setenv("AGF_CLI_TEST_NAME", "agy")

	// 1. agf agy acp -4 passes canonical t3code args.
	root := newRootCmd(BuildInfo{Version: "test"})
	var stdout bytes.Buffer
	root.SetOut(&stdout)
	root.SetErr(&stdout)
	root.SetArgs([]string{"agy", "acp", "-4", "--sandbox"})
	if err := root.Execute(); err != nil {
		t.Fatalf("agy acp -4 execute: %v", err)
	}
	var got struct {
		Args []string `json:"args"`
		Home string   `json:"home"`
	}
	if err := json.Unmarshal(stdout.Bytes(), &got); err != nil {
		t.Fatalf("unmarshal agy acp output %q: %v", stdout.String(), err)
	}
	wantGemini4, _ := agents.AGYSlotGeminiDir(4)
	wantArgs := []string{"acp", "--gemini-dir", wantGemini4, "--app-data-dir", agents.AntigravityAppDataDirName, "--sandbox"}
	if strings.Join(got.Args, "\x00") != strings.Join(wantArgs, "\x00") {
		t.Fatalf("unexpected agy acp args: got %v want %v", got.Args, wantArgs)
	}

	// 2. agf agy chat --slot 2 --json "hello" runs through the t3code ACP adapter.
	acpDir2, err := agents.AGYSlotACPDir(2)
	if err != nil {
		t.Fatal(err)
	}
	if err := os.MkdirAll(acpDir2, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(acpDir2, "antigravity-oauth-token"), []byte(`{"id_token_email":"chat2@example.com"}`), 0o600); err != nil {
		t.Fatal(err)
	}
	t.Setenv("AGF_CLI_TEST_NAME", "agy_acp_chat")
	stdout.Reset()
	root = newRootCmd(BuildInfo{Version: "test"})
	root.SetOut(&stdout)
	root.SetErr(&stdout)
	root.SetArgs([]string{"agy", "chat", "--slot", "2", "--json", "hello"})
	if err := root.Execute(); err != nil {
		t.Fatalf("agy chat execute: %v", err)
	}
	var res agents.RunResult
	if err := json.Unmarshal(stdout.Bytes(), &res); err != nil {
		t.Fatalf("unmarshal agy chat result %q: %v", stdout.String(), err)
	}
	if res.NativeID != "cli-chat-native-1" || res.Summary != "cli-acp-ok" || res.AccountSlot != 2 {
		t.Fatalf("unexpected agy chat RunResult: %+v", res)
	}

	// Explicit --slot 0 means the shared/default AGY profile. It must not be
	// silently rewritten to isolated slot 1, which remains the default only
	// when --slot is omitted.
	defaultHome := t.TempDir()
	t.Setenv("AGF_AGY_DEFAULT_HOME", defaultHome)
	slot1ACPDir, err := agents.AGYSlotACPDir(1)
	if err != nil {
		t.Fatal(err)
	}
	if err := os.MkdirAll(slot1ACPDir, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(slot1ACPDir, "antigravity-oauth-token"), []byte(`{"id_token_email":"slot1@example.com"}`), 0o600); err != nil {
		t.Fatal(err)
	}
	stdout.Reset()
	root = newRootCmd(BuildInfo{Version: "test"})
	root.SetOut(&stdout)
	root.SetErr(&stdout)
	root.SetArgs([]string{"agy", "chat", "--slot", "0", "--json", "hello"})
	if err := root.Execute(); err != nil {
		t.Fatalf("agy chat explicit default slot execute: %v", err)
	}
	var defaultRes agents.RunResult
	if err := json.Unmarshal(stdout.Bytes(), &defaultRes); err != nil {
		t.Fatalf("unmarshal explicit default slot result %q: %v", stdout.String(), err)
	}
	if defaultRes.AccountSlot != 0 {
		t.Fatalf("explicit --slot 0 was remapped to isolated slot: %+v", defaultRes)
	}

	// Omitting --slot keeps the existing new-session default of isolated slot 1.
	stdout.Reset()
	root = newRootCmd(BuildInfo{Version: "test"})
	root.SetOut(&stdout)
	root.SetErr(&stdout)
	root.SetArgs([]string{"agy", "chat", "--json", "hello"})
	if err := root.Execute(); err != nil {
		t.Fatalf("agy chat implicit default slot execute: %v", err)
	}
	var implicitRes agents.RunResult
	if err := json.Unmarshal(stdout.Bytes(), &implicitRes); err != nil {
		t.Fatalf("unmarshal implicit default slot result %q: %v", stdout.String(), err)
	}
	if implicitRes.AccountSlot != 1 {
		t.Fatalf("omitted --slot changed new-session default: %+v", implicitRes)
	}
}

func TestAgyCLIHardeningSevenFixes(t *testing.T) {
	slotsRoot := filepath.Join(t.TempDir(), "agy-slots")
	defaultHome := t.TempDir()
	t.Setenv("AGF_AGY_SLOTS_DIR", slotsRoot)
	t.Setenv("AGF_AGY_DEFAULT_HOME", defaultHome)
	t.Setenv("GO_WANT_CLI_HELPER_PROCESS", "1")
	t.Setenv("AGF_AGY_BIN", os.Args[0])
	t.Setenv("AGF_CLI_TEST_NAME", "agy")

	// Fix 1: newTerminalQuestionPrompter handles sequential questions + cancel cleanly without racing bufio.Reader.
	pr, pw := io.Pipe()
	var promptOut bytes.Buffer
	prompter := newTerminalQuestionPrompter(pr, &promptOut)

	cancelCtx, cancel := context.WithCancel(context.Background())
	cancel()
	ansCancel, err := prompter(cancelCtx, protocol.QuestionRequestPayload{
		SessionID: "s1", RequestID: "r0", Header: "Approval", Prompt: "Run?",
		Options: []protocol.QuestionOption{{ID: "a", Label: "Allow"}},
	})
	if err == nil || !ansCancel.Dismissed {
		t.Fatalf("expected canceled prompt to dismiss with error, got ans=%+v err=%v", ansCancel, err)
	}

	go func() {
		_, _ = io.WriteString(pw, "1\ncustom answer\n")
		_ = pw.Close()
	}()
	ans1, err := prompter(context.Background(), protocol.QuestionRequestPayload{
		SessionID: "s1", RequestID: "r1", Header: "Approval", Prompt: "Read file?",
		Options: []protocol.QuestionOption{{ID: "opt1", Label: "Allow once", Description: "Safe"}},
	})
	if err != nil || len(ans1.SelectedOptionIDs) != 1 || ans1.SelectedOptionIDs[0] != "opt1" {
		t.Fatalf("unexpected first prompt answer: %+v err=%v", ans1, err)
	}
	ans2, err := prompter(context.Background(), protocol.QuestionRequestPayload{
		SessionID: "s1", RequestID: "r2", Header: "Question", Prompt: "Framework?",
		AllowFreeform: true,
		Options:       []protocol.QuestionOption{{ID: "go", Label: "Go"}},
	})
	if err != nil || ans2.Answer != "custom answer" {
		t.Fatalf("unexpected second freeform answer: %+v err=%v", ans2, err)
	}

	// Fix 2: hasGeminiDirArg detects both --gemini_dir and --gemini-dir (and = forms).
	for _, args := range [][]string{
		{"--gemini_dir", "/a"},
		{"--gemini_dir=/a"},
		{"--gemini-dir", "/a"},
		{"--gemini-dir=/a"},
	} {
		if !hasGeminiDirArg(args) {
			t.Fatalf("expected hasGeminiDirArg(%v) == true", args)
		}
	}
	var stdout, stderr bytes.Buffer
	root := newRootCmd(BuildInfo{Version: "test"})
	root.SetOut(&stdout)
	root.SetErr(&stderr)
	root.SetArgs([]string{"agy", "-2", "--gemini-dir", "/custom/hyphen"})
	if err := root.Execute(); err != nil {
		t.Fatalf("agy -2 --gemini-dir execute: %v", err)
	}
	var got struct {
		Args []string `json:"args"`
	}
	if err := json.Unmarshal(stdout.Bytes(), &got); err != nil {
		t.Fatalf("unmarshal: %v", err)
	}
	if strings.Join(got.Args, " ") != "--gemini-dir /custom/hyphen" {
		t.Fatalf("expected --gemini-dir not duplicated, got %v", got.Args)
	}

	// Fix 3: Slot 0 works in `agf agy -0`, `agf agy acp -0`, `agf agy chat -0`, and shorthand `-2` works in `agf agy quota -2 --refresh`.
	stdout.Reset()
	root = newRootCmd(BuildInfo{Version: "test"})
	root.SetOut(&stdout)
	root.SetErr(&stderr)
	root.SetArgs([]string{"agy", "-0"})
	if err := root.Execute(); err != nil {
		t.Fatalf("agy -0 execute: %v", err)
	}
	if err := json.Unmarshal(stdout.Bytes(), &got); err != nil {
		t.Fatalf("unmarshal agy -0: %v", err)
	}
	wantDefaultGemini := filepath.Join(defaultHome, ".gemini")
	if len(got.Args) != 2 || got.Args[0] != "--gemini_dir" || got.Args[1] != wantDefaultGemini {
		t.Fatalf("expected default gemini dir for -0, got %v", got.Args)
	}

	stdout.Reset()
	root = newRootCmd(BuildInfo{Version: "test"})
	root.SetOut(&stdout)
	root.SetErr(&stderr)
	root.SetArgs([]string{"agy", "acp", "-0"})
	if err := root.Execute(); err != nil {
		t.Fatalf("agy acp -0 execute: %v", err)
	}
	if err := json.Unmarshal(stdout.Bytes(), &got); err != nil {
		t.Fatalf("unmarshal agy acp -0: %v", err)
	}
	if len(got.Args) < 5 || got.Args[0] != "acp" || got.Args[2] != wantDefaultGemini {
		t.Fatalf("unexpected agy acp -0 args: %v", got.Args)
	}

	stdout.Reset()
	root = newRootCmd(BuildInfo{Version: "test"})
	root.SetOut(&stdout)
	root.SetErr(&stderr)
	root.SetArgs([]string{"agy", "quota", "-2", "--refresh", "--json"})
	if err := root.Execute(); err != nil {
		t.Fatalf("agy quota -2 --refresh --json: %v", err)
	}
	var qSlots []protocol.AGYSlotSummary
	if err := json.Unmarshal(stdout.Bytes(), &qSlots); err != nil || len(qSlots) != 1 || qSlots[0].Slot != 2 {
		t.Fatalf("expected single slot 2 from agy quota -2, got %+v err=%v", qSlots, err)
	}

	// Fix 4: `agf agy chat -2 "hello"` shorthand + human-mode stderr tool/plan/session output + clean stdout; plus `-0` explicit default slot.
	acpDir2, _ := agents.AGYSlotACPDir(2)
	_ = os.MkdirAll(acpDir2, 0o700)
	_ = os.WriteFile(filepath.Join(acpDir2, "antigravity-oauth-token"), []byte(`{"id_token_email":"chat2@example.com"}`), 0o600)
	t.Setenv("AGF_CLI_TEST_NAME", "agy_acp_chat")
	stdout.Reset()
	stderr.Reset()
	root = newRootCmd(BuildInfo{Version: "test"})
	root.SetOut(&stdout)
	root.SetErr(&stderr)
	root.SetArgs([]string{"agy", "chat", "-2", "hello"})
	if err := root.Execute(); err != nil {
		t.Fatalf("agy chat -2 execute: %v", err)
	}
	if strings.TrimSpace(stdout.String()) != "cli-acp-ok" {
		t.Fatalf("expected pure assistant stdout 'cli-acp-ok', got %q", stdout.String())
	}
	errOut := stderr.String()
	if !strings.Contains(errOut, "[plan] 1/1 completed") ||
		!strings.Contains(errOut, "[tool] Run go test") ||
		!strings.Contains(errOut, "[session: cli-chat-native-1 | slot: 2]") {
		t.Fatalf("expected plan/tool/session diagnostics on stderr, got %q", errOut)
	}

	stdout.Reset()
	root = newRootCmd(BuildInfo{Version: "test"})
	root.SetOut(&stdout)
	root.SetErr(&stderr)
	root.SetArgs([]string{"agy", "chat", "-0", "--json", "hello"})
	if err := root.Execute(); err != nil {
		t.Fatalf("agy chat -0 execute: %v", err)
	}
	var chat0Res agents.RunResult
	if err := json.Unmarshal(stdout.Bytes(), &chat0Res); err != nil || chat0Res.AccountSlot != 0 {
		t.Fatalf("expected explicit -0 to stay on slot 0, got %+v err=%v", chat0Res, err)
	}

	// Fix 6: `agf agy logout -1 unexpected` rejects trailing arguments.
	root = newRootCmd(BuildInfo{Version: "test"})
	root.SetOut(&stdout)
	root.SetErr(&stderr)
	root.SetArgs([]string{"agy", "logout", "-1", "extra-arg"})
	if err := root.Execute(); err == nil || !strings.Contains(err.Error(), "unexpected arguments") {
		t.Fatalf("expected unexpected arguments error on agy logout, got %v", err)
	}

	// Fix 7: Interactive menu accepts slot 0 cleanly.
	t.Setenv("AGF_CLI_TEST_NAME", "agy")
	stdout.Reset()
	var menuOut bytes.Buffer
	menuCmd := newRootCmd(BuildInfo{Version: "test"})
	menuCmd.SetIn(strings.NewReader("1\n0\n"))
	menuCmd.SetOut(&stdout)
	menuCmd.SetErr(&stderr)
	if err := runInteractiveMenu(menuCmd, strings.NewReader("1\n0\n"), &menuOut, filepath.Join(t.TempDir(), "node.yaml"), filepath.Join(t.TempDir(), "auth.json"), "auto", BuildInfo{Version: "test"}); err != nil {
		t.Fatalf("runInteractiveMenu slot 0 failed: %v", err)
	}
	if err := json.Unmarshal(stdout.Bytes(), &got); err != nil {
		t.Fatalf("unmarshal menu slot 0 output %q: %v", stdout.String(), err)
	}
	if len(got.Args) != 2 || got.Args[0] != "--gemini_dir" || got.Args[1] != wantDefaultGemini {
		t.Fatalf("expected menu slot 0 to launch default gemini dir %q, got %v", wantDefaultGemini, got.Args)
	}
}

type notifyingReader struct {
	reader  io.Reader
	started chan struct{}
	once    sync.Once
}

func (r *notifyingReader) Read(p []byte) (int, error) {
	r.once.Do(func() { close(r.started) })
	return r.reader.Read(p)
}

func TestTerminalQuestionPromptDropsInputAfterCancellation(t *testing.T) {
	pipeReader, writer := io.Pipe()
	defer pipeReader.Close()
	defer writer.Close()
	reader := &notifyingReader{reader: pipeReader, started: make(chan struct{})}

	prompt := newTerminalQuestionPrompter(reader, io.Discard)
	cancelCtx, cancel := context.WithCancel(context.Background())
	firstCh := make(chan struct {
		answer protocol.QuestionAnswerArgs
		err    error
	}, 1)
	go func() {
		answer, err := prompt(cancelCtx, protocol.QuestionRequestPayload{
			SessionID: "session", RequestID: "old-question", CommandID: "command",
			Options: []protocol.QuestionOption{{ID: "old-allow", Label: "Allow old read"}},
		})
		firstCh <- struct {
			answer protocol.QuestionAnswerArgs
			err    error
		}{answer, err}
	}()
	<-reader.started
	cancel()

	// Input that was typed after the cancelled prompt must not be carried over
	// as the answer to a later, unrelated question.
	writeDone := make(chan error, 1)
	go func() {
		_, writeErr := io.WriteString(writer, "1\n")
		writeDone <- writeErr
	}()
	select {
	case writeErr := <-writeDone:
		if writeErr != nil {
			t.Fatal(writeErr)
		}
	case <-time.After(time.Second):
		t.Fatal("cancelled prompt input was not consumed by the reader")
	}
	first := <-firstCh
	if first.err == nil || !first.answer.Dismissed {
		t.Fatalf("cancelled prompt = %+v, err=%v; want dismissed cancellation", first.answer, first.err)
	}

	nextCtx, nextCancel := context.WithTimeout(context.Background(), 50*time.Millisecond)
	defer nextCancel()
	next, err := prompt(nextCtx, protocol.QuestionRequestPayload{
		SessionID: "session", RequestID: "new-question", CommandID: "command",
		Options: []protocol.QuestionOption{{ID: "new-allow", Label: "Allow different write"}},
	})
	if err == nil && !next.Dismissed {
		t.Fatalf("stale cancelled-prompt input authorized a later question: %+v", next)
	}
}

func TestTerminalQuestionPromptConsumesPrefilledInput(t *testing.T) {
	prompt := newTerminalQuestionPrompter(strings.NewReader("1"), io.Discard)
	ctx, cancel := context.WithTimeout(context.Background(), time.Second)
	defer cancel()

	answer, err := prompt(ctx, protocol.QuestionRequestPayload{
		SessionID: "session", RequestID: "prefilled-question", CommandID: "command",
		Options: []protocol.QuestionOption{{ID: "allow", Label: "Allow"}},
	})
	if err != nil {
		t.Fatalf("prefilled prompt returned error: %v", err)
	}
	if answer.Dismissed || len(answer.SelectedOptionIDs) != 1 || answer.SelectedOptionIDs[0] != "allow" {
		t.Fatalf("prefilled prompt answer = %+v; want selected allow", answer)
	}
}

func TestAGYChatPromptParsingDashPrefixedText(t *testing.T) {
	// A leading single-dash token that is not a known flag must remain prompt text
	// (e.g. asking math " -1 plus 1"), while unknown long flags still fail fast.
	// Numeric -N remains slot shorthand; other single-dash tokens are prompt text.
	opts, err := parseAGYChatArgs([]string{"-2", "-minus", "one"})
	if err != nil {
		t.Fatalf("dash-prefixed prompt text rejected: %v", err)
	}
	if opts.prompt != "-minus one" || opts.slot != 2 {
		t.Fatalf("unexpected chat opts: %+v", opts)
	}
	if _, err := parseAGYChatArgs([]string{"--invented-flag", "hi"}); err == nil {
		t.Fatal("expected unknown long flag to be rejected")
	}
}

func TestTerminalQuestionPromptCanceledWaitDoesNotBlockAdmission(t *testing.T) {
	// Hold the single reader busy with a blocked pipe read.
	pipeReader, writer := io.Pipe()
	defer pipeReader.Close()
	defer writer.Close()
	prompt := newTerminalQuestionPrompter(pipeReader, io.Discard)

	firstCtx, firstCancel := context.WithCancel(context.Background())
	firstDone := make(chan struct{})
	go func() {
		defer close(firstDone)
		_, _ = prompt(firstCtx, protocol.QuestionRequestPayload{
			SessionID: "s", RequestID: "first", Options: []protocol.QuestionOption{{ID: "a", Label: "A"}},
		})
	}()
	time.Sleep(20 * time.Millisecond) // ensure first owns admission and is blocked reading

	// A second prompt with its own already-expired context must return immediately
	// instead of blocking behind uncancelable sync.Mutex admission.
	secondCtx, secondCancel := context.WithCancel(context.Background())
	secondCancel()
	secondDone := make(chan struct{})
	go func() {
		defer close(secondDone)
		_, _ = prompt(secondCtx, protocol.QuestionRequestPayload{
			SessionID: "s", RequestID: "second", Options: []protocol.QuestionOption{{ID: "b", Label: "B"}},
		})
	}()
	select {
	case <-secondDone:
	case <-time.After(300 * time.Millisecond):
		t.Fatal("second prompt blocked behind canceled first prompt (uncancelable admission)")
	}
	firstCancel()
	select {
	case <-firstDone:
	case <-time.After(time.Second):
		t.Fatal("first prompt did not release after cancellation")
	}
}
