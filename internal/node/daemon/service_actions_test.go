package daemon

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"reflect"
	"runtime"
	"strings"
	"testing"
	"time"
)

func init() {
	if os.Getenv("AGF_SERVICE_TEST_HELPER") == "1" {
		runServiceActionTestHelper()
	}
}

func TestHelperProcess(t *testing.T) {
	if os.Getenv("AGF_SERVICE_TEST_HELPER") != "1" {
		return
	}
	runServiceActionTestHelper()
}

func runServiceActionTestHelper() {
	mode := os.Getenv("AGF_TEST_HELPER_MODE")
	args := os.Args[1:]

	switch mode {
	case "gh-logged-in":
		if logPath := os.Getenv("AGF_GH_CALL_LOG"); logPath != "" {
			if f, err := os.OpenFile(logPath, os.O_CREATE|os.O_WRONLY|os.O_APPEND, 0o600); err == nil {
				_, _ = f.WriteString("call\n")
				_ = f.Close()
			}
		}
		if os.Getenv("GH_PROMPT_DISABLED") != "1" {
			fmt.Fprintln(os.Stderr, "expected GH_PROMPT_DISABLED=1")
			os.Exit(2)
		}
		if !reflect.DeepEqual(args, []string{"auth", "status"}) {
			fmt.Fprintf(os.Stderr, "unexpected gh args: %v\n", args)
			os.Exit(2)
		}
		fmt.Fprintln(os.Stderr, "github.com")
		fmt.Fprintln(os.Stderr, "  ✓ Logged in to github.com account octocat (keyring)")
		fmt.Fprintln(os.Stderr, "  - Active account: true")
		fmt.Fprintln(os.Stderr, "  - Git operations protocol: https")
		fmt.Fprintln(os.Stderr, "  - Token: gho_1234567890abcdefghijklmnopqrstuvwx")
		os.Exit(0)

	case "gh-multi-account":
		fmt.Fprintln(os.Stdout, "github.com")
		fmt.Fprintln(os.Stdout, "  ✓ Logged in to github.com account olduser (keyring)")
		fmt.Fprintln(os.Stdout, "  - Active account: false")
		fmt.Fprintln(os.Stdout, "  ✓ Logged in to enterprise.internal as activeuser (/home/u/.config/gh/hosts.yml)")
		fmt.Fprintln(os.Stdout, "  - Active account: true")
		os.Exit(0)

	case "gh-not-logged-in":
		fmt.Fprintln(os.Stderr, "You are not logged into any GitHub hosts; leaked token ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ123456")
		os.Exit(1)

	case "svc-inspect":
		switch runtime.GOOS {
		case "linux":
			if !reflect.DeepEqual(args, []string{"--user", "status", "agent-fleet"}) {
				fmt.Fprintf(os.Stderr, "unexpected linux inspect args: %v\n", args)
				os.Exit(2)
			}
			fmt.Fprintln(os.Stdout, "● agent-fleet.service - AgentFleet Daemon")
			fmt.Fprintln(os.Stdout, "   Active: active (running) since Mon 2026-12-07")
			fmt.Fprintln(os.Stdout, "   Env: API_KEY=supersecretvalue123")
		case "darwin":
			expectedTarget := fmt.Sprintf("gui/%d/agent-fleet", os.Getuid())
			if !reflect.DeepEqual(args, []string{"print", expectedTarget}) {
				fmt.Fprintf(os.Stderr, "unexpected darwin inspect args: %v\n", args)
				os.Exit(2)
			}
			fmt.Fprintln(os.Stdout, "state = running")
			fmt.Fprintln(os.Stdout, "env = API_KEY=supersecretvalue123")
		case "windows":
			if !reflect.DeepEqual(args, []string{"query", "agent-fleet"}) {
				fmt.Fprintf(os.Stderr, "unexpected windows inspect args: %v\n", args)
				os.Exit(2)
			}
			fmt.Fprintln(os.Stdout, "SERVICE_NAME: agent-fleet")
			fmt.Fprintln(os.Stdout, "        STATE              : 4  RUNNING")
			fmt.Fprintln(os.Stdout, "        TOKEN_INFO         : API_KEY=supersecretvalue123")
		}
		os.Exit(0)

	case "svc-restart":
		switch runtime.GOOS {
		case "linux":
			if !reflect.DeepEqual(args, []string{"restart", "agent-fleet"}) {
				fmt.Fprintf(os.Stderr, "unexpected linux restart args: %v\n", args)
				os.Exit(2)
			}
			fmt.Fprintln(os.Stdout, "restarted agent-fleet; token=ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ123456")
		case "darwin":
			if !reflect.DeepEqual(args, []string{"kickstart", "-k", "system/agent-fleet"}) {
				fmt.Fprintf(os.Stderr, "unexpected darwin restart args: %v\n", args)
				os.Exit(2)
			}
			fmt.Fprintln(os.Stdout, "kickstarted system/agent-fleet; ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ123456")
		case "windows":
			if !reflect.DeepEqual(args, []string{"query", "agent-fleet"}) {
				fmt.Fprintf(os.Stderr, "unexpected windows restart args: %v\n", args)
				os.Exit(2)
			}
			fmt.Fprintln(os.Stdout, "SERVICE_NAME: agent-fleet")
			fmt.Fprintln(os.Stdout, "        STATE              : 4  RUNNING")
			fmt.Fprintln(os.Stdout, "        NOTE               : ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ123456")
		}
		os.Exit(0)

	case "linux-inactive":
		if !reflect.DeepEqual(args, []string{"--user", "status", "agent-fleet"}) {
			fmt.Fprintf(os.Stderr, "unexpected linux inactive args: %v\n", args)
			os.Exit(2)
		}
		fmt.Fprintln(os.Stdout, "○ agent-fleet.service - AgentFleet Daemon")
		fmt.Fprintln(os.Stdout, "   Active: inactive (dead)")
		os.Exit(3)

	default:
		fmt.Fprintf(os.Stderr, "unknown helper mode: %q\n", mode)
		os.Exit(2)
	}
}

func testExePath(t *testing.T) string {
	t.Helper()
	exe, err := os.Executable()
	if err != nil {
		t.Fatalf("os.Executable: %v", err)
	}
	return exe
}

func TestProbeGHAuthStatusLoggedInAndRedacted(t *testing.T) {
	exe := testExePath(t)
	t.Setenv("AGF_SERVICE_TEST_HELPER", "1")
	t.Setenv("AGF_TEST_HELPER_MODE", "gh-logged-in")
	t.Setenv("AGF_GH_BIN", exe)

	st := ProbeGHAuthStatus(context.Background())
	if !st.Installed {
		t.Fatalf("expected Installed=true, got false (error=%q)", st.Error)
	}
	if !st.LoggedIn {
		t.Fatalf("expected LoggedIn=true, got false (error=%q)", st.Error)
	}
	if st.Host != "github.com" {
		t.Fatalf("Host = %q, want %q", st.Host, "github.com")
	}
	if st.Username != "octocat" {
		t.Fatalf("Username = %q, want %q", st.Username, "octocat")
	}
	if st.Error != "" {
		t.Fatalf("expected empty Error, got %q", st.Error)
	}
	if st.CheckedAt.IsZero() {
		t.Fatalf("expected non-zero CheckedAt")
	}
}

func TestProbeGHAuthStatusMultiAccountActive(t *testing.T) {
	exe := testExePath(t)
	t.Setenv("AGF_SERVICE_TEST_HELPER", "1")
	t.Setenv("AGF_TEST_HELPER_MODE", "gh-multi-account")
	t.Setenv("AGF_GH_BIN", exe)

	st := ProbeGHAuthStatus(context.Background())
	if !st.Installed || !st.LoggedIn {
		t.Fatalf("expected Installed=true LoggedIn=true, got %+v", st)
	}
	if st.Host != "enterprise.internal" || st.Username != "activeuser" {
		t.Fatalf("expected active enterprise.internal/activeuser, got host=%q user=%q", st.Host, st.Username)
	}
}

func TestProbeGHAuthStatusNotLoggedInRedactsToken(t *testing.T) {
	exe := testExePath(t)
	t.Setenv("AGF_SERVICE_TEST_HELPER", "1")
	t.Setenv("AGF_TEST_HELPER_MODE", "gh-not-logged-in")
	t.Setenv("AGF_GH_BIN", exe)

	st := ProbeGHAuthStatus(context.Background())
	if !st.Installed {
		t.Fatalf("expected Installed=true, got false")
	}
	if st.LoggedIn {
		t.Fatalf("expected LoggedIn=false, got true")
	}
	if strings.Contains(st.Error, "ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ123456") {
		t.Fatalf("token was not redacted from Error: %q", st.Error)
	}
	if !strings.Contains(st.Error, "[REDACTED]") {
		t.Fatalf("expected [REDACTED] in Error, got %q", st.Error)
	}
}

func TestProbeGHAuthStatusMissingBinary(t *testing.T) {
	missing := filepath.Join(t.TempDir(), "missing-gh-binary")
	t.Setenv("AGF_GH_BIN", missing)

	st := ProbeGHAuthStatus(context.Background())
	if st.Installed || st.LoggedIn {
		t.Fatalf("expected Installed=false LoggedIn=false, got %+v", st)
	}
	if st.Host != "" || st.Username != "" {
		t.Fatalf("expected empty Host/Username, got %+v", st)
	}
	if st.CheckedAt.IsZero() {
		t.Fatalf("expected non-zero CheckedAt")
	}
}

func TestServiceActionsRejectInvalidServiceNames(t *testing.T) {
	invalidNames := []string{
		"",
		"foo;rm -rf /",
		"../etc",
		"..",
		".",
		"foo..bar",
		"foo bar",
		" leading",
		"trailing ",
		"foo/bar",
		"--host=evil",
		"-f",
		`foo\bar`,
		"foo&bar",
		"foo|bar",
		"foo$(id)",
		strings.Repeat("a", 65),
	}

	for _, name := range invalidNames {
		if _, err := InspectService(context.Background(), ServiceActionArgs{ServiceName: name}); err == nil {
			t.Fatalf("InspectService(%q) expected error, got nil", name)
		}
		if _, err := RestartService(context.Background(), ServiceActionArgs{ServiceName: name}); err == nil {
			t.Fatalf("RestartService(%q) expected error, got nil", name)
		}
	}

	if _, err := InspectService(context.Background(), ServiceActionArgs{ServiceName: "agent-fleet", Scope: "global"}); err == nil {
		t.Fatalf("expected invalid scope error, got nil")
	}
}

func TestInspectAndRestartServiceMockCLI(t *testing.T) {
	exe := testExePath(t)
	t.Setenv("AGF_SERVICE_TEST_HELPER", "1")
	t.Setenv("AGF_SYSTEMCTL_BIN", exe)
	t.Setenv("AGF_LAUNCHCTL_BIN", exe)
	t.Setenv("AGF_SC_BIN", exe)

	t.Setenv("AGF_TEST_HELPER_MODE", "svc-inspect")
	rawInspect, err := InspectService(context.Background(), ServiceActionArgs{
		ServiceName: "agent-fleet",
		Scope:       "user",
	})
	if err != nil {
		t.Fatalf("InspectService failed: %v", err)
	}

	var inspectSummary serviceActionSummary
	if err := json.Unmarshal(rawInspect, &inspectSummary); err != nil {
		t.Fatalf("unmarshal inspect summary: %v", err)
	}
	if inspectSummary.ServiceName != "agent-fleet" || inspectSummary.Action != "inspect" {
		t.Fatalf("unexpected inspect summary: %+v", inspectSummary)
	}
	expectedState := "running"
	if runtime.GOOS == "linux" {
		expectedState = "active"
	}
	if inspectSummary.State != expectedState {
		t.Fatalf("inspect state = %q, want %q", inspectSummary.State, expectedState)
	}
	if strings.Contains(inspectSummary.Output, "supersecretvalue123") {
		t.Fatalf("secret leaked in inspect output: %q", inspectSummary.Output)
	}
	if !strings.Contains(inspectSummary.Output, "[REDACTED]") {
		t.Fatalf("expected [REDACTED] in inspect output: %q", inspectSummary.Output)
	}

	t.Setenv("AGF_TEST_HELPER_MODE", "svc-restart")
	rawRestart, err := RestartService(context.Background(), ServiceActionArgs{
		ServiceName: "agent-fleet",
		Scope:       "system",
	})
	if err != nil {
		t.Fatalf("RestartService failed: %v", err)
	}

	var restartSummary serviceActionSummary
	if err := json.Unmarshal(rawRestart, &restartSummary); err != nil {
		t.Fatalf("unmarshal restart summary: %v", err)
	}
	if restartSummary.ServiceName != "agent-fleet" || restartSummary.Action != "restart" {
		t.Fatalf("unexpected restart summary: %+v", restartSummary)
	}
	if strings.Contains(restartSummary.Output, "ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ123456") {
		t.Fatalf("token leaked in restart output: %q", restartSummary.Output)
	}
	if !strings.Contains(restartSummary.Output, "[REDACTED]") {
		t.Fatalf("expected [REDACTED] in restart output: %q", restartSummary.Output)
	}
}

func TestLinuxInactiveExitCodeAndCrossPlatformBuilders(t *testing.T) {
	exe := testExePath(t)
	t.Setenv("AGF_SERVICE_TEST_HELPER", "1")
	t.Setenv("AGF_SYSTEMCTL_BIN", exe)
	t.Setenv("AGF_TEST_HELPER_MODE", "linux-inactive")

	raw, err := runServiceAction(context.Background(), "linux", "inspect", ServiceActionArgs{
		ServiceName: "agent-fleet",
		Scope:       "user",
	})
	if err != nil {
		t.Fatalf("runServiceAction(linux, inspect) inactive failed: %v", err)
	}
	var summary serviceActionSummary
	if err := json.Unmarshal(raw, &summary); err != nil {
		t.Fatalf("unmarshal summary: %v", err)
	}
	if summary.State != "inactive" {
		t.Fatalf("State = %q, want %q", summary.State, "inactive")
	}

	bin, envVar, args, _, err := buildServiceCommand("linux", "restart", "my_svc@1.service", "system")
	if err != nil || bin != "systemctl" || envVar != "AGF_SYSTEMCTL_BIN" || !reflect.DeepEqual(args, []string{"restart", "my_svc@1.service"}) {
		t.Fatalf("unexpected linux buildServiceCommand: bin=%q env=%q args=%v err=%v", bin, envVar, args, err)
	}

	bin, envVar, args, _, err = buildServiceCommand("darwin", "restart", "com.example.svc", "system")
	if err != nil || bin != "launchctl" || envVar != "AGF_LAUNCHCTL_BIN" || !reflect.DeepEqual(args, []string{"kickstart", "-k", "system/com.example.svc"}) {
		t.Fatalf("unexpected darwin buildServiceCommand: bin=%q env=%q args=%v err=%v", bin, envVar, args, err)
	}

	bin, envVar, args, _, err = buildServiceCommand("windows", "inspect", "AgentFleetSvc", "user")
	if err != nil || bin != "sc" || envVar != "AGF_SC_BIN" || !reflect.DeepEqual(args, []string{"query", "AgentFleetSvc"}) {
		t.Fatalf("unexpected windows buildServiceCommand: bin=%q env=%q args=%v err=%v", bin, envVar, args, err)
	}

	capped := capServiceOutput(strings.Repeat("a", 5000), maxServiceOutputBytes)
	if !strings.HasSuffix(capped, "\n...[truncated]") {
		t.Fatalf("expected truncated suffix, got len=%d", len(capped))
	}
}

func TestCollectTelemetryIncludesGHStatus(t *testing.T) {
	exe := testExePath(t)
	t.Setenv("AGF_SERVICE_TEST_HELPER", "1")
	t.Setenv("AGF_TEST_HELPER_MODE", "gh-logged-in")
	t.Setenv("AGF_GH_BIN", exe)

	tel := CollectTelemetry(context.Background(), nil, "0.1.0-test", time.Now().Add(-2*time.Second))
	if tel.GHStatus == nil {
		t.Fatalf("expected non-nil GHStatus in telemetry")
	}
	if !tel.GHStatus.Installed || !tel.GHStatus.LoggedIn || tel.GHStatus.Username != "octocat" {
		t.Fatalf("unexpected GHStatus in telemetry: %+v", tel.GHStatus)
	}
}
