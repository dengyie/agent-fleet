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
	if len(got.Args) != 2 || got.Args[0] != "--model" || got.Args[1] != "gemini-2.5-pro" {
		t.Fatalf("unexpected passthrough args: %v", got.Args)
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
	if len(got.Args) != 1 || got.Args[0] != "login" {
		t.Fatalf("expected [login] args, got %v", got.Args)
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
	if len(slots) != 10 {
		t.Fatalf("expected 10 slots, got %d", len(slots))
	}
	if !slots[1].LoggedIn || slots[1].AccountHint != "user2@example.com" {
		t.Fatalf("expected slot 2 logged in as user2@example.com, got %+v", slots[1])
	}

	// 5. agf agy accounts (table)
	stdout.Reset()
	root = newRootCmd(BuildInfo{Version: "test"})
	root.SetOut(&stdout)
	root.SetArgs([]string{"agy", "accounts"})
	if err := root.Execute(); err != nil {
		t.Fatalf("agy accounts table: %v", err)
	}
	if !strings.Contains(stdout.String(), "SLOT") || !strings.Contains(stdout.String(), "user2@example.com") {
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
