package agents

import (
	"context"
	"database/sql"
	"encoding/base64"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/protocol"
	"github.com/google/uuid"
)

func runAGYControlHelper(mode string, args []string) {
	switch mode {
	case "agy_usage_hang":
		// Emit non-JSON prefix, then real agy 1.5.25 JSON, then hang for 15s
		// so tests verify ProbeAGYSlotQuota kills the child immediately on complete JSON.
		fmt.Fprintln(os.Stdout, "Initializing antigravity runtime...")
		fmt.Fprintln(os.Stdout, `{"conversation_id":"","status":"SUCCESS","command":{"name":"usage","data":{"groups":[{"name":"Gemini Models","description":"Models within this group: Gemini 4 Neon, Gemini 2.5 Pro","buckets":[{"id":"gemini-weekly","window":"weekly","remaining_fraction":0.6882,"reset_time":"2026-12-12T21:54:13Z"},{"id":"gemini-5h","window":"5h","remaining_fraction":0.9564,"reset_time":"2026-12-07T16:57:22Z"}]},{"name":"Claude and GPT models","description":"Models within this group: Claude Opus 5.5, GPT-5","buckets":[{"id":"3p-weekly","window":"weekly","remaining_fraction":0.5612,"reset_time":"2026-12-09T00:53:56Z"},{"id":"3p-5h","window":"5h","remaining_fraction":1,"reset_time":"1970-01-01T00:00:00Z"}]}]}}}`)
		time.Sleep(15 * time.Second)

	case "agy_usage_auth_err":
		fmt.Fprintln(os.Stderr, "Error: unauthorized / not logged in")
		os.Exit(1)

	case "agy_rotate_failover":
		// Identify slot by HOME path (contains slot-N).
		home := os.Getenv("HOME")
		failSlots := os.Getenv("AGF_TEST_FAIL_SLOTS")
		slotTag := ""
		for n := 1; n <= 10; n++ {
			if strings.Contains(home, fmt.Sprintf("slot-%d", n)) {
				slotTag = fmt.Sprintf("%d", n)
				break
			}
		}
		traceFile := os.Getenv("AGF_TEST_TRACE_FILE")
		writeTrace := func(line string) {
			if traceFile == "" {
				return
			}
			if f, err := os.OpenFile(traceFile, os.O_CREATE|os.O_WRONLY|os.O_APPEND, 0o600); err == nil {
				_, _ = fmt.Fprintln(f, line)
				_ = f.Close()
			}
		}
		isFailSlot := false
		for _, bad := range strings.Split(failSlots, ",") {
			if strings.TrimSpace(bad) == slotTag && slotTag != "" {
				isFailSlot = true
				break
			}
		}
		dec := json.NewDecoder(os.Stdin)
		sid := "agy-sess-ok-" + slotTag
		for {
			var req map[string]any
			if dec.Decode(&req) != nil {
				return
			}
			method, _ := req["method"].(string)
			result := `{}`
			switch method {
			case "initialize":
				result = `{"protocolVersion":1,"agentInfo":{"name":"antigravity-acp","version":"1.5.27"},"agentCapabilities":{"sessionCapabilities":{"resume":{}}}}`
			case "session/new", "session/resume":
				result = fmt.Sprintf(`{"sessionId":%q,"models":{"currentModelId":"gemini-2.5-pro","availableModels":[{"modelId":"gemini-2.5-pro"}]}}`, sid)
			case "session/prompt":
				promptText := ""
				if p, ok := req["params"].(map[string]any); ok {
					if blocks, ok := p["prompt"].([]any); ok && len(blocks) > 0 {
						if b0, ok := blocks[0].(map[string]any); ok {
							promptText, _ = b0["text"].(string)
						}
					}
				}
				writeTrace(fmt.Sprintf("slot=%s args=%s prompt=%s", slotTag, strings.Join(args, " "), promptText))
				if isFailSlot {
					result = `{"stopReason":"refusal"}`
				} else {
					fmtJSONLine(map[string]any{
						"jsonrpc": "2.0",
						"method":  "session/update",
						"params": map[string]any{
							"sessionId": sid,
							"update": map[string]any{
								"sessionUpdate": "agent_message_chunk",
								"content":       map[string]any{"type": "text", "text": "succeeded on slot-" + slotTag},
							},
						},
					})
					result = `{"stopReason":"end_turn"}`
				}
			}
			if req["id"] != nil {
				fmtJSONLine(map[string]any{"jsonrpc": "2.0", "id": req["id"], "result": json.RawMessage(result)})
			}
		}

	case "flag_check_agy":
		// Verify dash-prefixed prompts NEVER leak onto argv (ACP carries prompts over JSON-RPC stdin).
		for _, a := range args {
			if a == "-help" || a == "--version" || a == "-h" {
				fmt.Fprintf(os.Stderr, "flag %q leaked onto ACP argv!\n", a)
				os.Exit(2)
			}
		}
		dec := json.NewDecoder(os.Stdin)
		sid := "flag-ok-1"
		for {
			var req map[string]any
			if dec.Decode(&req) != nil {
				return
			}
			method, _ := req["method"].(string)
			result := `{}`
			switch method {
			case "initialize":
				result = `{"protocolVersion":1,"agentInfo":{"name":"antigravity-acp","version":"1.5.27"},"agentCapabilities":{"sessionCapabilities":{"resume":{}}}}`
			case "session/new", "session/resume":
				result = fmt.Sprintf(`{"sessionId":%q}`, sid)
			case "session/prompt":
				promptText := ""
				if p, ok := req["params"].(map[string]any); ok {
					if blocks, ok := p["prompt"].([]any); ok && len(blocks) > 0 {
						if b0, ok := blocks[0].(map[string]any); ok {
							promptText, _ = b0["text"].(string)
						}
					}
				}
				fmtJSONLine(map[string]any{
					"jsonrpc": "2.0",
					"method":  "session/update",
					"params": map[string]any{
						"sessionId": sid,
						"update": map[string]any{
							"sessionUpdate": "agent_message_chunk",
							"content":       map[string]any{"type": "text", "text": "acp_prompt=-- " + promptText},
						},
					},
				})
				result = `{"stopReason":"end_turn"}`
			}
			if req["id"] != nil {
				fmtJSONLine(map[string]any{"jsonrpc": "2.0", "id": req["id"], "result": json.RawMessage(result)})
			}
		}

	case "flag_check_claude", "flag_check_codex":
		seenDashDash := false
		seenIncludePartial := false
		for _, a := range args {
			if a == "--" {
				seenDashDash = true
				continue
			}
			if !seenDashDash {
				if a == "--include-partial-messages" {
					seenIncludePartial = true
				}
				if a == "-help" || a == "--version" || a == "-h" {
					fmt.Fprintf(os.Stderr, "flag %q parsed before --!\n", a)
					os.Exit(2)
				}
			}
		}
		if !seenDashDash {
			fmt.Fprintln(os.Stderr, "missing -- separator before prompt")
			os.Exit(2)
		}
		if mode == "flag_check_claude" && !seenIncludePartial {
			fmt.Fprintln(os.Stderr, "missing --include-partial-messages")
			os.Exit(2)
		}
		if mode == "flag_check_codex" {
			fmtJSONLine(map[string]any{
				"type": "item.completed",
				"item": map[string]any{
					"id":   "item-1",
					"type": "agent_message",
					"text": "args=" + strings.Join(args, " "),
				},
			})
			fmtJSONLine(map[string]any{
				"type": "turn.completed",
			})
		} else {
			fmtJSONLine(map[string]any{
				"type":       "assistant_message",
				"session_id": "flag-ok-1",
				"text":       "args=" + strings.Join(args, " "),
			})
			fmtJSONLine(map[string]any{
				"type":       "result",
				"session_id": "flag-ok-1",
				"result":     "args=" + strings.Join(args, " "),
			})
		}

	case "agy_slot0_check":
		forceStorage := os.Getenv("AGY_CLI_FORCE_FILE_TOKEN_STORAGE")
		summary := "force_file=" + forceStorage + " args=" + strings.Join(args, " ")
		dec := json.NewDecoder(os.Stdin)
		sid := "slot0-native"
		for {
			var req map[string]any
			if dec.Decode(&req) != nil {
				return
			}
			method, _ := req["method"].(string)
			result := `{}`
			switch method {
			case "initialize":
				result = `{"protocolVersion":1,"agentInfo":{"name":"antigravity-acp","version":"1.5.27"},"agentCapabilities":{"sessionCapabilities":{"resume":{}}}}`
			case "session/new", "session/resume":
				result = fmt.Sprintf(`{"sessionId":%q}`, sid)
			case "session/prompt":
				fmtJSONLine(map[string]any{
					"jsonrpc": "2.0",
					"method":  "session/update",
					"params": map[string]any{
						"sessionId": sid,
						"update": map[string]any{
							"sessionUpdate": "agent_message_chunk",
							"content":       map[string]any{"type": "text", "text": summary},
						},
					},
				})
				result = `{"stopReason":"end_turn"}`
			}
			if req["id"] != nil {
				fmtJSONLine(map[string]any{"jsonrpc": "2.0", "id": req["id"], "result": json.RawMessage(result)})
			}
		}

	case "agy_slot0_usage":
		forceStorage := os.Getenv("AGY_CLI_FORCE_FILE_TOKEN_STORAGE")
		if forceStorage == "1" {
			fmt.Fprintln(os.Stderr, "unexpected AGY_CLI_FORCE_FILE_TOKEN_STORAGE=1 for slot 0")
			os.Exit(1)
		}
		fmt.Fprintln(os.Stdout, `{"conversation_id":"","status":"SUCCESS","command":{"name":"usage","data":{"groups":[{"name":"Gemini Models","description":"Models within this group: Gemini 4 Neon","buckets":[{"id":"gemini-weekly","window":"weekly","remaining_fraction":0.85,"reset_time":"2026-12-12T21:54:13Z"},{"id":"gemini-5h","window":"5h","remaining_fraction":0.92,"reset_time":"2026-12-07T16:57:22Z"}]}]}}}`)

	case "agy_probe_env_cwd_check":
		if traceFile := os.Getenv("AGF_TEST_PROBE_TRACE_FILE"); traceFile != "" {
			cwd, _ := os.Getwd()
			line := fmt.Sprintf("cwd=%s\nforce=%s\nhome=%s\n", cwd, os.Getenv("AGY_CLI_FORCE_FILE_TOKEN_STORAGE"), os.Getenv("HOME"))
			_ = os.WriteFile(traceFile, []byte(line), 0o600)
		}
		fmt.Fprintln(os.Stdout, `{"conversation_id":"","status":"SUCCESS","command":{"name":"usage","data":{"groups":[{"name":"Gemini Models","description":"Models within this group: Gemini 4 Neon","buckets":[{"id":"gemini-weekly","window":"weekly","remaining_fraction":0.80,"reset_time":"2026-12-12T21:54:13Z"},{"id":"gemini-5h","window":"5h","remaining_fraction":0.90,"reset_time":"2026-12-07T16:57:22Z"}]}]}}}`)

	case "agy_login_mock":
		fmt.Fprintln(os.Stdout, "\x1b[36mPlease visit https://accounts.google.com/o/oauth2/v2/auth?client_id=test-client&state=abc123\x1b[0m")
		time.Sleep(15 * time.Second)
	}
}

func TestAGYSlotGeminiDirEnvMarkersAndOAuthTokenAuth(t *testing.T) {
	slotsRoot := filepath.Join(t.TempDir(), "agy-slots")
	t.Setenv("AGF_AGY_SLOTS_DIR", slotsRoot)

	if _, err := AGYSlotGeminiDir(0); err == nil {
		t.Fatal("expected AGYSlotGeminiDir(0) to error")
	}
	if _, err := AGYSlotCLIDir(0); err == nil {
		t.Fatal("expected AGYSlotCLIDir(0) to error")
	}
	geminiDir, err := AGYSlotGeminiDir(4)
	if err != nil {
		t.Fatalf("AGYSlotGeminiDir(4): %v", err)
	}
	wantGeminiSuffix := filepath.Join("slot-4", "native-home", ".gemini")
	if !strings.HasSuffix(geminiDir, wantGeminiSuffix) {
		t.Fatalf("AGYSlotGeminiDir(4) = %q, want suffix %q", geminiDir, wantGeminiSuffix)
	}

	cliDir4, err := AGYSlotCLIDir(4)
	if err != nil {
		t.Fatalf("AGYSlotCLIDir(4): %v", err)
	}
	wantCLISuffix := filepath.Join("slot-4", "native-home", ".gemini", "antigravity-cli")
	if !strings.HasSuffix(cliDir4, wantCLISuffix) {
		t.Fatalf("AGYSlotCLIDir(4) = %q, want suffix %q", cliDir4, wantCLISuffix)
	}

	env, _, err := BuildAGYSlotEnv(4)
	if err != nil {
		t.Fatalf("BuildAGYSlotEnv(4): %v", err)
	}
	marker := filepath.Join(cliDir4, "cache", "antigravity-keyring-unavailable")
	info, err := os.Stat(marker)
	if err != nil {
		t.Fatalf("expected keyring unavailable marker at %q: %v", marker, err)
	}
	if !info.ModTime().After(time.Now().Add(365 * 24 * time.Hour)) {
		t.Fatalf("expected keyring marker mtime > 1y in future, got %v", info.ModTime())
	}
	// Stale/expired marker mtime should also be refreshed into the future by BuildAGYSlotEnv.
	past := time.Now().Add(-24 * time.Hour)
	if err := os.Chtimes(marker, past, past); err != nil {
		t.Fatalf("Chtimes past: %v", err)
	}
	if _, _, err := BuildAGYSlotEnv(4); err != nil {
		t.Fatalf("BuildAGYSlotEnv(4) refresh: %v", err)
	}
	if refreshed, err := os.Stat(marker); err != nil || !refreshed.ModTime().After(time.Now().Add(365*24*time.Hour)) {
		t.Fatalf("expected BuildAGYSlotEnv to refresh stale marker mtime, got %v (err=%v)", refreshed, err)
	}

	envMap := make(map[string]string)
	for _, kv := range env {
		k, v, _ := strings.Cut(kv, "=")
		envMap[k] = v
	}
	if envMap["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"] != "1" {
		t.Fatalf("AGY_CLI_FORCE_FILE_TOKEN_STORAGE = %q, want 1", envMap["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"])
	}
	if envMap["AGY_CLI_DISABLE_AUTO_UPDATE"] != "true" {
		t.Fatalf("AGY_CLI_DISABLE_AUTO_UPDATE = %q, want true", envMap["AGY_CLI_DISABLE_AUTO_UPDATE"])
	}

	// Verify antigravity-oauth-token detection:
	// - raw JSON with id_token_email (slot 4)
	// - opaque JSON without email (slot 5)
	// - go-keyring-base64:... wrapped JSON with id_token_email (slot 6)
	if err := os.WriteFile(filepath.Join(cliDir4, "antigravity-oauth-token"), []byte(`{"id_token_email":"u@example.com","token":"secret"}`), 0o600); err != nil {
		t.Fatal(err)
	}
	cliDir5, _ := AGYSlotCLIDir(5)
	if err := os.MkdirAll(cliDir5, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(cliDir5, "antigravity-oauth-token"), []byte(`{"access_token":"opaque"}`), 0o600); err != nil {
		t.Fatal(err)
	}
	cliDir6, _ := AGYSlotCLIDir(6)
	if err := os.MkdirAll(cliDir6, 0o700); err != nil {
		t.Fatal(err)
	}
	b64Payload := "go-keyring-base64:" + base64.StdEncoding.EncodeToString([]byte(`{"id_token_email":"slot6@example.com","refresh_token":"tok"}`))
	if err := os.WriteFile(filepath.Join(cliDir6, "antigravity-oauth-token"), []byte(b64Payload), 0o600); err != nil {
		t.Fatal(err)
	}

	// Ensure ListAGYSlots attaches GeminiDir, RotationGroup, and Quota without spawning subprocesses.
	t.Setenv("AGF_AGY_DEFAULT_HOME", t.TempDir())
	t.Setenv("AGF_AGY_BIN", filepath.Join(t.TempDir(), "nonexistent-agy"))
	if err := SetSlotRotationGroup(4, "prod"); err != nil {
		t.Fatalf("SetSlotRotationGroup: %v", err)
	}
	if err := SaveQuotaCache(map[int]*protocol.AGYSlotQuota{
		4: {Status: "ok", Gemini5h: &protocol.AGYQuotaBucket{Pct: 88}},
	}); err != nil {
		t.Fatalf("SaveQuotaCache: %v", err)
	}

	slots := ListAGYSlots()
	if len(slots) != 11 {
		t.Fatalf("expected 11 slots (0..10), got %d", len(slots))
	}
	if slots[0].RotationGroup != "" {
		t.Fatalf("expected slot 0 RotationGroup empty, got %q", slots[0].RotationGroup)
	}
	s4 := slots[4]
	if s4.Slot != 4 || !s4.LoggedIn || s4.AccountHint != "u@example.com" || s4.GeminiDir != geminiDir || s4.RotationGroup != "prod" {
		t.Fatalf("unexpected slot 4 summary: %+v", s4)
	}
	if s4.Quota == nil || s4.Quota.Gemini5h == nil || s4.Quota.Gemini5h.Pct != 88 {
		t.Fatalf("expected cached quota on slot 4, got %+v", s4.Quota)
	}
	s5 := slots[5]
	if s5.Slot != 5 || !s5.LoggedIn || s5.RotationGroup != DefaultAGYRotationGroup {
		t.Fatalf("expected slot 5 logged in with default rotation group via opaque antigravity-oauth-token, got %+v", s5)
	}
	s6 := slots[6]
	if s6.Slot != 6 || !s6.LoggedIn || s6.AccountHint != "slot6@example.com" {
		t.Fatalf("expected slot 6 logged in via go-keyring-base64 antigravity-oauth-token, got %+v", s6)
	}
}

func TestResolveAGYBinary(t *testing.T) {
	customBin := filepath.Join(t.TempDir(), "custom-agy")
	t.Setenv("AGF_AGY_BIN", "  "+customBin+"  ")
	if got := ResolveAGYBinary(); got != customBin {
		t.Fatalf("ResolveAGYBinary() with AGF_AGY_BIN = %q, want %q", got, customBin)
	}

	// Verify restricted-PATH resolution falls back to well-known location or "agy".
	t.Setenv("AGF_AGY_BIN", "")
	t.Setenv("PATH", t.TempDir())
	if runtime.GOOS == "windows" {
		localApp := t.TempDir()
		t.Setenv("LOCALAPPDATA", localApp)
		wellKnown := filepath.Join(localApp, "agy", "bin", "agy.exe")
		if err := os.MkdirAll(filepath.Dir(wellKnown), 0o700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(wellKnown, []byte("stub"), 0o700); err != nil {
			t.Fatal(err)
		}
		if got := ResolveAGYBinary(); got != wellKnown {
			t.Fatalf("ResolveAGYBinary() well-known windows path = %q, want %q", got, wellKnown)
		}
	} else {
		homeDir := t.TempDir()
		t.Setenv("HOME", homeDir)
		wellKnown := filepath.Join(homeDir, ".local", "bin", "agy")
		if err := os.MkdirAll(filepath.Dir(wellKnown), 0o700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(wellKnown, []byte("#!/bin/sh\n"), 0o700); err != nil {
			t.Fatal(err)
		}
		got := ResolveAGYBinary()
		// Accept wellKnown or /opt/homebrew/bin/agy or /usr/local/bin/agy if installed on host.
		if got != wellKnown && got != "/opt/homebrew/bin/agy" && got != "/usr/local/bin/agy" {
			t.Fatalf("ResolveAGYBinary() with restricted PATH = %q, want %q or system well-known path", got, wellKnown)
		}
	}
}

func TestParseAGYUsageJSONAndErrors(t *testing.T) {
	raw := []byte("Warning: keyring disabled\n" +
		`{"conversation_id":"","status":"SUCCESS","command":{"name":"usage","data":{"groups":[{"name":"Gemini Models","description":"Models within this group: Gemini 4 Neon, Gemini 2.5 Pro","buckets":[{"id":"gemini-weekly","window":"weekly","remaining_fraction":0.6882,"reset_time":"2026-12-12T21:54:13Z"},{"id":"gemini-5h","window":"5h","remaining_fraction":0.9564,"reset_time":"2026-12-07T16:57:22Z"}]},{"name":"Claude and GPT models","description":"Models within this group: Claude Opus 5.5, GPT-5","buckets":[{"id":"3p-weekly","window":"weekly","remaining_fraction":0.5612,"reset_time":"2026-12-09T00:53:56Z"},{"id":"3p-5h","window":"5h","remaining_fraction":1,"reset_time":"1970-01-01T00:00:00Z"}]}]}}}` +
		"\nTrailing diagnostic line\n")

	q, err := ParseAGYUsageJSON(raw)
	if err != nil {
		t.Fatalf("ParseAGYUsageJSON: %v", err)
	}
	if q.Status != "ok" {
		t.Fatalf("Status = %q, want ok", q.Status)
	}
	if q.GeminiWeekly == nil || q.GeminiWeekly.Pct != 69 {
		t.Fatalf("GeminiWeekly = %+v, want Pct=69", q.GeminiWeekly)
	}
	if q.Gemini5h == nil || q.Gemini5h.Pct != 96 {
		t.Fatalf("Gemini5h = %+v, want Pct=96", q.Gemini5h)
	}
	if q.ClaudeWeekly == nil || q.ClaudeWeekly.Pct != 56 {
		t.Fatalf("ClaudeWeekly = %+v, want Pct=56", q.ClaudeWeekly)
	}
	if q.Claude5h == nil || q.Claude5h.Pct != 100 {
		t.Fatalf("Claude5h = %+v, want Pct=100", q.Claude5h)
	}
	if len(q.Models["gemini"]) != 2 || q.Models["gemini"][0] != "Gemini 4 Neon" {
		t.Fatalf("unexpected gemini models: %+v", q.Models)
	}
	if len(q.Models["claude"]) != 2 || q.Models["claude"][0] != "Claude Opus 5.5" {
		t.Fatalf("unexpected claude models: %+v", q.Models)
	}

	for _, tc := range []struct {
		name string
		raw  string
		want string
	}{
		{"ineligible", `{"status":"ERROR","message":"Account is ineligible for Gemini Code Assist"}`, "ineligible"},
		{"unsupported_region", `{"status":"ERROR","message":"Service is in unsupported region"}`, "unsupported_region"},
		{"auth_failed", `Error: authentication failed, not logged in`, "auth_failed"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			eq, err := ParseAGYUsageJSON([]byte(tc.raw))
			if err != nil || eq.Status != tc.want {
				t.Fatalf("ParseAGYUsageJSON(%s) = %+v, err=%v; want status=%q", tc.name, eq, err, tc.want)
			}
		})
	}
}

func TestProbeAGYSlotQuotaKillsHangingChildAndRefreshCache(t *testing.T) {
	slotsRoot := filepath.Join(t.TempDir(), "agy-slots")
	t.Setenv("AGF_AGY_SLOTS_DIR", slotsRoot)
	t.Setenv("AGF_AGY_DEFAULT_HOME", t.TempDir())
	t.Setenv("GO_WANT_HELPER_PROCESS", "1")
	t.Setenv("AGF_AGY_BIN", os.Args[0])
	t.Setenv("AGF_TEST_MODE", "agy_usage_hang")

	// Mark slot 1 and slot 3 logged in.
	for _, slot := range []int{1, 3} {
		cdir, _ := AGYSlotCLIDir(slot)
		if err := os.MkdirAll(cdir, 0o700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(cdir, "antigravity-oauth-token"), []byte(`{"id_token_email":"u@example.com"}`), 0o600); err != nil {
			t.Fatal(err)
		}
	}

	start := time.Now()
	q := ProbeAGYSlotQuota(context.Background(), 1)
	elapsed := time.Since(start)
	if q.Status != "ok" || q.Gemini5h == nil || q.Gemini5h.Pct != 96 {
		t.Fatalf("unexpected ProbeAGYSlotQuota result: %+v", q)
	}
	if elapsed > 3*time.Second {
		t.Fatalf("ProbeAGYSlotQuota took %v; expected fast kill on complete JSON", elapsed)
	}

	slots, err := RefreshAGYQuota(context.Background(), 0)
	if err != nil {
		t.Fatalf("RefreshAGYQuota(0): %v", err)
	}
	bySlot := make(map[int]protocol.AGYSlotSummary, len(slots))
	for _, s := range slots {
		bySlot[s.Slot] = s
	}
	if bySlot[1].Quota == nil || bySlot[1].Quota.Status != "ok" || bySlot[3].Quota == nil || bySlot[3].Quota.Status != "ok" {
		t.Fatalf("expected slots 1 and 3 refreshed, got slot1=%+v slot3=%+v", bySlot[1].Quota, bySlot[3].Quota)
	}
	if bySlot[2].Quota != nil {
		t.Fatalf("expected unauthenticated slot 2 not probed on slot=0 refresh, got %+v", bySlot[2].Quota)
	}

	// Verify quota-cache.json permissions on Unix.
	cachePath := filepath.Join(slotsRoot, "quota-cache.json")
	info, err := os.Stat(cachePath)
	if err != nil {
		t.Fatalf("stat quota-cache.json: %v", err)
	}
	if runtime.GOOS != "windows" && info.Mode().Perm() != 0o600 {
		t.Fatalf("quota-cache.json perm = %o, want 0600", info.Mode().Perm())
	}
}

func TestAGYRotationGroupsAndSelectBestSlot(t *testing.T) {
	slotsRoot := filepath.Join(t.TempDir(), "agy-slots")
	t.Setenv("AGF_AGY_SLOTS_DIR", slotsRoot)

	if err := SetSlotRotationGroup(1, ""); err == nil {
		t.Fatal("expected empty group error")
	}
	if err := SetSlotRotationGroup(1, strings.Repeat("a", 25)); err == nil {
		t.Fatal("expected >24 rune group error")
	}
	if err := SetSlotRotationGroup(1, "团队一组"); err != nil {
		t.Fatalf("SetSlotRotationGroup unicode: %v", err)
	}

	// Setup slots 1..5 logged in, all in "pool-a" except slot 5 in "pool-b".
	for _, slot := range []int{1, 2, 3, 4, 5} {
		cdir, _ := AGYSlotCLIDir(slot)
		if err := os.MkdirAll(cdir, 0o700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(cdir, "antigravity-oauth-token"), []byte(`{"id_token_email":"u@example.com"}`), 0o600); err != nil {
			t.Fatal(err)
		}
		grp := "pool-a"
		if slot == 5 {
			grp = "pool-b"
		}
		if err := SetSlotRotationGroup(slot, grp); err != nil {
			t.Fatal(err)
		}
	}

	// Unprobed fallback when no cache yet.
	best, err := SelectBestAGYSlot("pool-a", "gemini-2.5-pro")
	if err != nil || best != 1 {
		t.Fatalf("expected unprobed slot 1, got %d (err=%v)", best, err)
	}

	// Populate cache:
	// slot 1: ineligible
	// slot 2: Gemini 0% / 80%, Claude 90% / 90% -> rejected for Gemini, best for Claude!
	// slot 3: Gemini 40% / 70%, Claude 10% / 10%
	// slot 4: Gemini 60% / 50% (min=50), Claude 20% / 20% -> best for Gemini!
	// slot 5: Gemini 99% / 99% but in pool-b -> excluded from pool-a
	if err := SaveQuotaCache(map[int]*protocol.AGYSlotQuota{
		1: {Status: "ineligible", Gemini5h: &protocol.AGYQuotaBucket{Pct: 100}, GeminiWeekly: &protocol.AGYQuotaBucket{Pct: 100}},
		2: {Status: "ok", Gemini5h: &protocol.AGYQuotaBucket{Pct: 0}, GeminiWeekly: &protocol.AGYQuotaBucket{Pct: 80}, Claude5h: &protocol.AGYQuotaBucket{Pct: 90}, ClaudeWeekly: &protocol.AGYQuotaBucket{Pct: 90}},
		3: {Status: "ok", Gemini5h: &protocol.AGYQuotaBucket{Pct: 40}, GeminiWeekly: &protocol.AGYQuotaBucket{Pct: 70}, Claude5h: &protocol.AGYQuotaBucket{Pct: 10}, ClaudeWeekly: &protocol.AGYQuotaBucket{Pct: 10}},
		4: {Status: "ok", Gemini5h: &protocol.AGYQuotaBucket{Pct: 60}, GeminiWeekly: &protocol.AGYQuotaBucket{Pct: 50}, Claude5h: &protocol.AGYQuotaBucket{Pct: 20}, ClaudeWeekly: &protocol.AGYQuotaBucket{Pct: 20}},
		5: {Status: "ok", Gemini5h: &protocol.AGYQuotaBucket{Pct: 99}, GeminiWeekly: &protocol.AGYQuotaBucket{Pct: 99}},
	}); err != nil {
		t.Fatal(err)
	}

	bestGem, err := SelectBestAGYSlot("pool-a", "gemini-2.5-pro")
	if err != nil || bestGem != 4 {
		t.Fatalf("expected slot 4 for gemini, got %d (err=%v)", bestGem, err)
	}
	for _, claudeModel := range []string{"claude-opus-4-5", "sonnet-4", "gpt-5"} {
		bestClaude, err := SelectBestAGYSlot("pool-a", claudeModel)
		if err != nil || bestClaude != 2 {
			t.Fatalf("expected slot 2 for %s, got %d (err=%v)", claudeModel, bestClaude, err)
		}
	}
	// Excluding slot 4 selects slot 3.
	bestGemExcl, err := SelectBestAGYSlot("pool-a", "gemini-2.5-pro", 4)
	if err != nil || bestGemExcl != 3 {
		t.Fatalf("expected slot 3 when excluding slot 4, got %d (err=%v)", bestGemExcl, err)
	}

	if err := ClearSlotRotationGroup(3); err != nil {
		t.Fatal(err)
	}
	if _, err := SelectBestAGYSlot("pool-a", "gemini-2.5-pro", 4); err == nil {
		t.Fatal("expected error when no healthy slots remain in pool-a")
	}
}

func TestAGYDefaultRotationGroupAndPersistentOptOut(t *testing.T) {
	slotsRoot := filepath.Join(t.TempDir(), "agy-slots")
	defaultHome := t.TempDir()
	t.Setenv("AGF_AGY_SLOTS_DIR", slotsRoot)
	t.Setenv("AGF_AGY_DEFAULT_HOME", defaultHome)

	// Mark slot 0 logged in as well to prove it still stays ungrouped and never participates in rotation.
	slot0CLIDir := filepath.Join(defaultHome, ".gemini", "antigravity-cli")
	if err := os.MkdirAll(slot0CLIDir, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(slot0CLIDir, "antigravity-oauth-token"), []byte(`{"id_token_email":"slot0@example.com"}`), 0o600); err != nil {
		t.Fatal(err)
	}

	// 1. Fresh AGF_AGY_SLOTS_DIR (no rotation-groups.json): LoadRotationGroups returns "default" for 1..10;
	// ListAGYSlots returns "" for slot 0 and "default" for slots 1..10.
	groups := LoadRotationGroups()
	for slot := 1; slot <= 10; slot++ {
		if groups[slot] != DefaultAGYRotationGroup {
			t.Fatalf("LoadRotationGroups()[%d] = %q, want %q", slot, groups[slot], DefaultAGYRotationGroup)
		}
	}
	slots := ListAGYSlots()
	if len(slots) != 11 {
		t.Fatalf("expected 11 slots, got %d", len(slots))
	}
	if slots[0].RotationGroup != "" {
		t.Fatalf("slot 0 RotationGroup = %q, want empty", slots[0].RotationGroup)
	}
	for slot := 1; slot <= 10; slot++ {
		if slots[slot].RotationGroup != DefaultAGYRotationGroup {
			t.Fatalf("slots[%d].RotationGroup = %q, want %q", slot, slots[slot].RotationGroup, DefaultAGYRotationGroup)
		}
	}

	// 2. Logged-in slots 2 and 4 (without SetSlotRotationGroup) are immediately selectable under "default".
	for _, slot := range []int{2, 4} {
		cdir, err := AGYSlotCLIDir(slot)
		if err != nil {
			t.Fatal(err)
		}
		if err := os.MkdirAll(cdir, 0o700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(cdir, "antigravity-oauth-token"), []byte(`{"id_token_email":"u@example.com"}`), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	if err := SaveQuotaCache(map[int]*protocol.AGYSlotQuota{
		0: {Status: "ok", Gemini5h: &protocol.AGYQuotaBucket{Pct: 100}, GeminiWeekly: &protocol.AGYQuotaBucket{Pct: 100}},
		2: {Status: "ok", Gemini5h: &protocol.AGYQuotaBucket{Pct: 45}, GeminiWeekly: &protocol.AGYQuotaBucket{Pct: 60}},
		4: {Status: "ok", Gemini5h: &protocol.AGYQuotaBucket{Pct: 85}, GeminiWeekly: &protocol.AGYQuotaBucket{Pct: 80}},
	}); err != nil {
		t.Fatal(err)
	}

	best, err := SelectBestAGYSlot(DefaultAGYRotationGroup, "gemini-2.5-pro")
	if err != nil || best != 4 {
		t.Fatalf("SelectBestAGYSlot(default) = %d (err=%v), want 4", best, err)
	}
	bestExcl4, err := SelectBestAGYSlot(DefaultAGYRotationGroup, "gemini-2.5-pro", 4)
	if err != nil || bestExcl4 != 2 {
		t.Fatalf("SelectBestAGYSlot(default, exclude 4) = %d (err=%v), want 2", bestExcl4, err)
	}

	// 5. Slot 0 is never returned by SelectBestAGYSlot even when all default slots are excluded or empty group is passed.
	if _, err := SelectBestAGYSlot(DefaultAGYRotationGroup, "gemini-2.5-pro", 2, 4); err == nil {
		t.Fatal("expected error when all logged-in default slots are excluded; slot 0 must not be selected")
	}
	if _, err := SelectBestAGYSlot("", "gemini-2.5-pro", 2, 4); err == nil {
		t.Fatal("expected error when all logged-in isolated slots are excluded; slot 0 must not be selected")
	}

	// 3. ClearSlotRotationGroup(3) persists {"3": ""} in rotation-groups.json and keeps slot 3 opted-out across reloads.
	if err := ClearSlotRotationGroup(3); err != nil {
		t.Fatalf("ClearSlotRotationGroup(3): %v", err)
	}
	rawBytes, err := os.ReadFile(filepath.Join(slotsRoot, agyRotationGroupsFileName))
	if err != nil {
		t.Fatalf("read rotation-groups.json: %v", err)
	}
	var persisted map[string]string
	if err := json.Unmarshal(rawBytes, &persisted); err != nil {
		t.Fatalf("unmarshal rotation-groups.json: %v", err)
	}
	if val, ok := persisted["3"]; !ok || val != "" {
		t.Fatalf("expected persisted {\"3\": \"\"} in rotation-groups.json, got %+v", persisted)
	}

	reloaded := LoadRotationGroups()
	if reloaded[3] != "" {
		t.Fatalf("reloaded[3] = %q, want empty (persistent opt-out)", reloaded[3])
	}
	for slot := 1; slot <= 10; slot++ {
		if slot == 3 {
			continue
		}
		if reloaded[slot] != DefaultAGYRotationGroup {
			t.Fatalf("reloaded[%d] = %q, want %q", slot, reloaded[slot], DefaultAGYRotationGroup)
		}
	}
	reloadedSlots := ListAGYSlots()
	if reloadedSlots[0].RotationGroup != "" {
		t.Fatalf("reloadedSlots[0].RotationGroup = %q, want empty", reloadedSlots[0].RotationGroup)
	}
	if reloadedSlots[3].RotationGroup != "" {
		t.Fatalf("reloadedSlots[3].RotationGroup = %q, want empty", reloadedSlots[3].RotationGroup)
	}
	for slot := 1; slot <= 10; slot++ {
		if slot == 3 {
			continue
		}
		if reloadedSlots[slot].RotationGroup != DefaultAGYRotationGroup {
			t.Fatalf("reloadedSlots[%d].RotationGroup = %q, want %q", slot, reloadedSlots[slot].RotationGroup, DefaultAGYRotationGroup)
		}
	}

	// 4. SetSlotRotationGroup(3, "custom") overrides opt-out; SetSlotRotationGroup(3, "default") rejoins "default".
	if err := SetSlotRotationGroup(3, "custom"); err != nil {
		t.Fatalf("SetSlotRotationGroup(3, custom): %v", err)
	}
	if g := LoadRotationGroups(); g[3] != "custom" {
		t.Fatalf("expected slot 3 group custom, got %q", g[3])
	}
	if err := SetSlotRotationGroup(3, DefaultAGYRotationGroup); err != nil {
		t.Fatalf("SetSlotRotationGroup(3, default): %v", err)
	}
	if g := LoadRotationGroups(); g[3] != DefaultAGYRotationGroup {
		t.Fatalf("expected slot 3 group default, got %q", g[3])
	}
}

func TestAGYAdapterPinsSelectedAccountWithoutPromptFailover(t *testing.T) {
	slotsRoot := filepath.Join(t.TempDir(), "agy-slots")
	t.Setenv("AGF_AGY_SLOTS_DIR", slotsRoot)
	t.Setenv("GO_WANT_HELPER_PROCESS", "1")
	t.Setenv("AGF_AGY_BIN", os.Args[0])
	t.Setenv("AGF_TEST_MODE", "agy_rotate_failover")

	for _, slot := range []int{1, 2, 3, 4} {
		cdir, _ := AGYSlotCLIDir(slot)
		if err := os.MkdirAll(cdir, 0o700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(cdir, "antigravity-oauth-token"), []byte(`{"id_token_email":"u@example.com"}`), 0o600); err != nil {
			t.Fatal(err)
		}
		if err := SetSlotRotationGroup(slot, "rot-grp"); err != nil {
			t.Fatal(err)
		}
	}

	// Order by Gemini score: slot 1 (90%) -> slot 2 (80%) -> slot 3 (70%) -> slot 4 (60%)
	if err := SaveQuotaCache(map[int]*protocol.AGYSlotQuota{
		1: {Status: "ok", Gemini5h: &protocol.AGYQuotaBucket{Pct: 90}, GeminiWeekly: &protocol.AGYQuotaBucket{Pct: 90}},
		2: {Status: "ok", Gemini5h: &protocol.AGYQuotaBucket{Pct: 80}, GeminiWeekly: &protocol.AGYQuotaBucket{Pct: 80}},
		3: {Status: "ok", Gemini5h: &protocol.AGYQuotaBucket{Pct: 70}, GeminiWeekly: &protocol.AGYQuotaBucket{Pct: 70}},
		4: {Status: "ok", Gemini5h: &protocol.AGYQuotaBucket{Pct: 60}, GeminiWeekly: &protocol.AGYQuotaBucket{Pct: 60}},
	}); err != nil {
		t.Fatal(err)
	}

	// A new ACP session may resolve the selected group once to slot 1, but a
	// quota failure must not replay the prompt against another account.
	traceFile := filepath.Join(t.TempDir(), "trace.log")
	t.Setenv("AGF_TEST_TRACE_FILE", traceFile)
	t.Setenv("AGF_TEST_FAIL_SLOTS", "1,2,3,4")

	adapter := NewAGYAdapter()
	defer adapter.Close()
	var events []protocol.TranscriptEvent
	res, err := adapter.StartOrSend(context.Background(), RunOptions{
		SessionID:     "sess-rot",
		RotationGroup: "rot-grp",
		Model:         "gemini-2.5-pro",
		Prompt:        "do work",
	}, func(ev protocol.TranscriptEvent) {
		events = append(events, ev)
	})
	if err == nil {
		t.Fatalf("expected quota failure on the selected account, got result=%+v", res)
	}
	if res.AccountSlot != 1 {
		t.Fatalf("expected the selected account slot 1 to remain pinned, got %+v", res)
	}

	traceBytes, _ := os.ReadFile(traceFile)
	trace := string(traceBytes)
	if strings.Count(trace, "slot=") != 1 || !strings.Contains(trace, "slot=1 ") || strings.Contains(trace, "slot=2 ") || strings.Contains(trace, "slot=3 ") || strings.Contains(trace, "slot=4 ") {
		t.Fatalf("quota failure replayed the prompt against another account:\n%s", trace)
	}

	// A single attempt must not publish rotation events or mutate other slots' quota state.
	for _, ev := range events {
		var p map[string]any
		if ev.Kind == "info" && json.Unmarshal(ev.Payload, &p) == nil && p["status"] == "rotating" {
			t.Fatalf("unexpected account rotation event: %s", string(ev.Payload))
		}
	}
	cache := LoadQuotaCache()
	if cache[1].Gemini5h.Pct != 0 || cache[2].Gemini5h.Pct == 0 || cache[3].Gemini5h.Pct == 0 {
		t.Fatalf("expected only selected slot 1 marked exhausted, got slot1=%+v slot2=%+v slot3=%+v", cache[1].Gemini5h, cache[2].Gemini5h, cache[3].Gemini5h)
	}

	// A legacy native ID with no persisted slot cannot be rebound by guessing a
	// member of its former rotation group.
	resumeTrace := filepath.Join(t.TempDir(), "resume-trace.log")
	t.Setenv("AGF_TEST_TRACE_FILE", resumeTrace)
	_, err = adapter.StartOrSend(context.Background(), RunOptions{
		SessionID:     "sess-unbound-resume",
		NativeID:      "agy-sess-legacy",
		RotationGroup: "rot-grp",
		Prompt:        "resume this exact session",
	}, nil)
	if err == nil || !strings.Contains(err.Error(), "account_binding_required") {
		t.Fatalf("expected an unbound native session to fail closed, got err=%v", err)
	}
	if traceBytes, readErr := os.ReadFile(resumeTrace); readErr == nil && len(traceBytes) > 0 {
		t.Fatalf("unbound native resume reached an ACP account: %s", traceBytes)
	}

	// Verify pinned AccountSlot NEVER rotates even when RotationGroup is set.
	trace2 := filepath.Join(t.TempDir(), "trace2.log")
	t.Setenv("AGF_TEST_TRACE_FILE", trace2)
	t.Setenv("AGF_TEST_FAIL_SLOTS", "2")
	_, err = adapter.StartOrSend(context.Background(), RunOptions{
		SessionID:     "sess-pinned",
		AccountSlot:   2,
		RotationGroup: "rot-grp",
		Prompt:        "pinned test",
	}, nil)
	if err == nil {
		t.Fatal("expected pinned failing slot 2 to return error without rotating")
	}
	t2Bytes, _ := os.ReadFile(trace2)
	if strings.Contains(string(t2Bytes), "slot=3") || strings.Contains(string(t2Bytes), "slot=1") {
		t.Fatalf("pinned slot rotated unexpectedly:\n%s", string(t2Bytes))
	}
}

func TestProjectAGYSQLiteSummaryStaleRunningDemoted(t *testing.T) {
	writeActiveAGYDB := func(t *testing.T, eventTime time.Time) string {
		t.Helper()
		convID := uuid.NewString()
		dbPath := filepath.Join(t.TempDir(), convID+".db")
		db, err := sql.Open("sqlite", dbPath)
		if err != nil {
			t.Fatal(err)
		}
		defer db.Close()
		_, err = db.Exec(`
			CREATE TABLE trajectory_meta (cascade_id TEXT PRIMARY KEY);
			CREATE TABLE steps (
				idx INTEGER PRIMARY KEY,
				step_type INTEGER NOT NULL,
				status INTEGER NOT NULL,
				step_payload BLOB NOT NULL,
				metadata BLOB NOT NULL,
				step_format INTEGER NOT NULL
			);
		`)
		if err != nil {
			t.Fatal(err)
		}
		if _, err := db.Exec(`INSERT INTO trajectory_meta (cascade_id) VALUES (?)`, convID); err != nil {
			t.Fatal(err)
		}
		tsMeta := pbBytesField(1, pbJoin(pbVarintField(1, uint64(eventTime.Unix())), pbVarintField(2, 0)))
		payload := pbJoin(
			pbVarintField(1, 14),
			pbVarintField(4, 2), // active/non-terminal step status
			pbBytesField(19, pbBytesField(2, []byte("still running?"))),
		)
		if _, err := db.Exec(
			`INSERT INTO steps (idx, step_type, status, step_payload, metadata, step_format) VALUES (0, 14, 2, ?, ?, 0)`,
			payload, tsMeta,
		); err != nil {
			t.Fatal(err)
		}
		return dbPath
	}

	// 1. Fresh (<10m) active .db stays StatusRunning.
	freshPath := writeActiveAGYDB(t, time.Now().UTC().Add(-1*time.Minute))
	freshEntry, ok := projectAGYSQLiteSummary(freshPath, 0, nil)
	if !ok {
		t.Fatal("expected fresh projectAGYSQLiteSummary to succeed")
	}
	if freshEntry.Status != protocol.StatusRunning {
		t.Fatalf("fresh active .db status = %q, want %q", freshEntry.Status, protocol.StatusRunning)
	}

	// 2. Active .db with file mtime >10m old is demoted to StatusIdle even if step event timestamp is recent.
	staleMtimePath := writeActiveAGYDB(t, time.Now().UTC().Add(-1*time.Minute))
	oldMtime := time.Now().Add(-15 * time.Minute)
	if err := os.Chtimes(staleMtimePath, oldMtime, oldMtime); err != nil {
		t.Fatalf("Chtimes staleMtimePath: %v", err)
	}
	staleMtimeEntry, ok := projectAGYSQLiteSummary(staleMtimePath, 0, nil)
	if !ok {
		t.Fatal("expected stale mtime projectAGYSQLiteSummary to succeed")
	}
	if staleMtimeEntry.Status != protocol.StatusIdle {
		t.Fatalf("stale mtime active .db status = %q, want %q", staleMtimeEntry.Status, protocol.StatusIdle)
	}

	// 3. Active .db with event updatedAt >10m old is demoted to StatusIdle even if file mtime is fresh.
	staleEventPath := writeActiveAGYDB(t, time.Now().UTC().Add(-15*time.Minute))
	staleEventEntry, ok := projectAGYSQLiteSummary(staleEventPath, 0, nil)
	if !ok {
		t.Fatal("expected stale event projectAGYSQLiteSummary to succeed")
	}
	if staleEventEntry.Status != protocol.StatusIdle {
		t.Fatalf("stale event active .db status = %q, want %q", staleEventEntry.Status, protocol.StatusIdle)
	}
}

func TestProjectAGYSQLiteSummaryTurnScopedStatusWaitingAndWAL(t *testing.T) {
	tsMetaFor := func(ts time.Time) []byte {
		return pbBytesField(1, pbJoin(pbVarintField(1, uint64(ts.Unix())), pbVarintField(2, 0)))
	}
	userPayload := func(status uint64, text string) []byte {
		return pbJoin(pbVarintField(1, 14), pbVarintField(4, status), pbBytesField(19, pbBytesField(2, []byte(text))))
	}
	plannerPayload := func(status uint64, text string) []byte {
		return pbJoin(pbVarintField(1, 15), pbVarintField(4, status), pbBytesField(20, pbBytesField(8, []byte(text))))
	}
	toolPayload := func(status uint64) []byte {
		return pbJoin(pbVarintField(1, 132), pbVarintField(4, status))
	}

	initDB := func(t *testing.T, dbPath, convID string) *sql.DB {
		t.Helper()
		if err := os.MkdirAll(filepath.Dir(dbPath), 0o755); err != nil {
			t.Fatal(err)
		}
		db, err := sql.Open("sqlite", dbPath)
		if err != nil {
			t.Fatal(err)
		}
		_, err = db.Exec(`
			CREATE TABLE trajectory_meta (cascade_id TEXT PRIMARY KEY);
			CREATE TABLE steps (
				idx INTEGER PRIMARY KEY,
				step_type INTEGER NOT NULL,
				status INTEGER NOT NULL,
				step_payload BLOB NOT NULL,
				metadata BLOB NOT NULL,
				step_format INTEGER NOT NULL
			);
		`)
		if err != nil {
			db.Close()
			t.Fatal(err)
		}
		if _, err := db.Exec(`INSERT INTO trajectory_meta (cascade_id) VALUES (?)`, convID); err != nil {
			db.Close()
			t.Fatal(err)
		}
		return db
	}

	// 1. Turn-scoped status checks: orphaned historical active step -> StatusIdle;
	// trailing status=8 / status=1 / status=2 -> StatusRunning; trailing status=9 -> StatusWaitingInput.
	convID := uuid.NewString()
	dbPath := filepath.Join(t.TempDir(), convID+".db")
	db := initDB(t, dbPath, convID)
	recent := time.Now().UTC().Add(-15 * time.Second)
	tsMeta := tsMetaFor(recent)
	toolMeta := pbJoin(tsMeta, pbBytesField(4, pbBytesField(2, []byte("run_command"))))

	mustExec := func(query string, args ...any) {
		t.Helper()
		if _, err := db.Exec(query, args...); err != nil {
			t.Fatal(err)
		}
	}
	mustExec(`INSERT INTO steps (idx, step_type, status, step_payload, metadata, step_format) VALUES (0, 14, 3, ?, ?, 0)`, userPayload(3, "turn 1"), tsMeta)
	// Orphaned active tool step before terminal planner response at idx=2.
	mustExec(`INSERT INTO steps (idx, step_type, status, step_payload, metadata, step_format) VALUES (1, 132, 2, ?, ?, 0)`, toolPayload(2), toolMeta)
	mustExec(`INSERT INTO steps (idx, step_type, status, step_payload, metadata, step_format) VALUES (2, 15, 3, ?, ?, 0)`, plannerPayload(3, "done"), tsMeta)
	db.Close()

	assertBothStatuses := func(want protocol.SessionStatus, label string) {
		t.Helper()
		sumEntry, ok := projectAGYSQLiteSummary(dbPath, 0, nil)
		if !ok {
			t.Fatalf("%s: projectAGYSQLiteSummary failed", label)
		}
		if sumEntry.Status != want {
			t.Fatalf("%s: summary status = %q, want %q", label, sumEntry.Status, want)
		}
		_, evStatus, _, err := readAGYSQLiteEvents(dbPath, convID)
		if err != nil {
			t.Fatalf("%s: readAGYSQLiteEvents failed: %v", label, err)
		}
		if evStatus != want {
			t.Fatalf("%s: events status = %q, want %q", label, evStatus, want)
		}
	}

	assertBothStatuses(protocol.StatusIdle, "orphaned historical status=2")

	db, err := sql.Open("sqlite", dbPath)
	if err != nil {
		t.Fatal(err)
	}
	mustExec(`UPDATE steps SET status = 8, step_payload = ? WHERE idx = 2`, plannerPayload(8, "generating"))
	db.Close()
	assertBothStatuses(protocol.StatusRunning, "generating planner status=8")

	db, err = sql.Open("sqlite", dbPath)
	if err != nil {
		t.Fatal(err)
	}
	mustExec(`UPDATE steps SET status = 3, step_payload = ? WHERE idx = 2`, plannerPayload(3, "done"))
	mustExec(`INSERT INTO steps (idx, step_type, status, step_payload, metadata, step_format) VALUES (3, 132, 1, ?, ?, 0)`, toolPayload(1), toolMeta)
	db.Close()
	assertBothStatuses(protocol.StatusRunning, "trailing status=1 pending")

	db, err = sql.Open("sqlite", dbPath)
	if err != nil {
		t.Fatal(err)
	}
	mustExec(`UPDATE steps SET status = 2, step_payload = ? WHERE idx = 3`, toolPayload(2))
	db.Close()
	assertBothStatuses(protocol.StatusRunning, "trailing status=2 running")

	db, err = sql.Open("sqlite", dbPath)
	if err != nil {
		t.Fatal(err)
	}
	mustExec(`UPDATE steps SET status = 9, step_payload = ? WHERE idx = 3`, toolPayload(9))
	db.Close()
	assertBothStatuses(protocol.StatusWaitingInput, "trailing status=9 waiting")

	// 4m-old .db demotes StatusWaitingInput to StatusIdle.
	fourMinAgo := time.Now().Add(-4 * time.Minute)
	if err := os.Chtimes(dbPath, fourMinAgo, fourMinAgo); err != nil {
		t.Fatal(err)
	}
	demotedWaiting, ok := projectAGYSQLiteSummary(dbPath, 0, nil)
	if !ok || demotedWaiting.Status != protocol.StatusIdle {
		t.Fatalf("4m-old waiting .db status = %q (ok=%v), want idle", demotedWaiting.Status, ok)
	}

	// 2. 4m-old .db demotes StatusRunning to StatusIdle, while a fresh .db-wal (10s) keeps StatusRunning.
	walConvID := uuid.NewString()
	walDBPath := filepath.Join(t.TempDir(), walConvID+".db")
	walDB := initDB(t, walDBPath, walConvID)
	tenSecAgo := time.Now().UTC().Add(-10 * time.Second)
	walMeta := tsMetaFor(tenSecAgo)
	walToolMeta := pbJoin(walMeta, pbBytesField(4, pbBytesField(2, []byte("run_command"))))
	if _, err := walDB.Exec(`PRAGMA journal_mode=WAL;`); err != nil {
		walDB.Close()
		t.Fatal(err)
	}
	if _, err := walDB.Exec(`INSERT INTO steps (idx, step_type, status, step_payload, metadata, step_format) VALUES (0, 14, 3, ?, ?, 0)`, userPayload(3, "hello"), walMeta); err != nil {
		walDB.Close()
		t.Fatal(err)
	}
	if _, err := walDB.Exec(`INSERT INTO steps (idx, step_type, status, step_payload, metadata, step_format) VALUES (1, 132, 2, ?, ?, 0)`, toolPayload(2), walToolMeta); err != nil {
		walDB.Close()
		t.Fatal(err)
	}
	// Checkpoint initial base DB then write a fresh WAL step while holding writer open so -wal persists.
	if _, err := walDB.Exec(`PRAGMA wal_checkpoint(TRUNCATE);`); err != nil {
		walDB.Close()
		t.Fatal(err)
	}
	if _, err := walDB.Exec(`INSERT INTO steps (idx, step_type, status, step_payload, metadata, step_format) VALUES (2, 132, 2, ?, ?, 0)`, toolPayload(2), walToolMeta); err != nil {
		walDB.Close()
		t.Fatal(err)
	}
	if err := os.Chtimes(walDBPath, fourMinAgo, fourMinAgo); err != nil {
		walDB.Close()
		t.Fatal(err)
	}
	if err := os.Chtimes(walDBPath+"-wal", tenSecAgo, tenSecAgo); err != nil {
		walDB.Close()
		t.Fatal(err)
	}
	walRunning, ok := projectAGYSQLiteSummary(walDBPath, 0, nil)
	if !ok || walRunning.Status != protocol.StatusRunning {
		walDB.Close()
		t.Fatalf("fresh .db-wal with 4m-old .db status = %q (ok=%v), want running", walRunning.Status, ok)
	}
	walDB.Close()

	// After closing & checkpointing (-wal removed), 4m-old .db alone demotes to StatusIdle.
	if err := os.Chtimes(walDBPath, fourMinAgo, fourMinAgo); err != nil {
		t.Fatal(err)
	}
	demotedRunning, ok := projectAGYSQLiteSummary(walDBPath, 0, nil)
	if !ok || demotedRunning.Status != protocol.StatusIdle {
		t.Fatalf("4m-old .db without -wal status = %q (ok=%v), want idle", demotedRunning.Status, ok)
	}

	// 3. cachedSessionParse invalidates on .db-wal changes and never serves cached active entries.
	cacheConvID := uuid.NewString()
	cacheDBPath := filepath.Join(t.TempDir(), cacheConvID+".db")
	cacheDB := initDB(t, cacheDBPath, cacheConvID)
	if _, err := cacheDB.Exec(`INSERT INTO steps (idx, step_type, status, step_payload, metadata, step_format) VALUES (0, 14, 3, ?, ?, 0)`, userPayload(3, "cached"), walMeta); err != nil {
		cacheDB.Close()
		t.Fatal(err)
	}
	cacheDB.Close()

	parseCalls := 0
	mockStatus := protocol.StatusIdle
	parseMock := func() (protocol.SessionSyncEntry, bool) {
		parseCalls++
		return protocol.SessionSyncEntry{NativeID: cacheConvID, Engine: protocol.EngineAGY, Status: mockStatus}, true
	}
	// First call populates idle cache; second call with unchanged .db and absent -wal hits cache.
	if e, ok := cachedSessionParse(cacheDBPath, 0, nil, parseMock); !ok || e.Status != protocol.StatusIdle || parseCalls != 1 {
		t.Fatalf("first cachedSessionParse = %+v ok=%v calls=%d", e, ok, parseCalls)
	}
	if e, ok := cachedSessionParse(cacheDBPath, 0, nil, parseMock); !ok || e.Status != protocol.StatusIdle || parseCalls != 1 {
		t.Fatalf("unchanged idle .db should hit cache: %+v ok=%v calls=%d", e, ok, parseCalls)
	}
	// Creating/modifying .db-wal invalidates cache even though .db is unchanged.
	mockStatus = protocol.StatusRunning
	if err := os.WriteFile(cacheDBPath+"-wal", []byte("wal-frame-1"), 0o600); err != nil {
		t.Fatal(err)
	}
	if e, ok := cachedSessionParse(cacheDBPath, 0, nil, parseMock); !ok || e.Status != protocol.StatusRunning || parseCalls != 2 {
		t.Fatalf(".db-wal change must invalidate cache: %+v ok=%v calls=%d", e, ok, parseCalls)
	}
	// Active entries (StatusRunning and StatusWaitingInput) must bypass cache and re-invoke parseFn.
	mockStatus = protocol.StatusWaitingInput
	if e, ok := cachedSessionParse(cacheDBPath, 0, nil, parseMock); !ok || e.Status != protocol.StatusWaitingInput || parseCalls != 3 {
		t.Fatalf("cached StatusRunning must re-evaluate parseFn: %+v ok=%v calls=%d", e, ok, parseCalls)
	}
	mockStatus = protocol.StatusIdle
	if e, ok := cachedSessionParse(cacheDBPath, 0, nil, parseMock); !ok || e.Status != protocol.StatusIdle || parseCalls != 4 {
		t.Fatalf("cached StatusWaitingInput must re-evaluate parseFn: %+v ok=%v calls=%d", e, ok, parseCalls)
	}
	// Now settled at StatusIdle, unchanged files hit cache again.
	if e, ok := cachedSessionParse(cacheDBPath, 0, nil, parseMock); !ok || e.Status != protocol.StatusIdle || parseCalls != 4 {
		t.Fatalf("settled StatusIdle should hit cache again: %+v ok=%v calls=%d", e, ok, parseCalls)
	}

	// 4. Child work & pending reply promote idle SQLite within 10m to StatusRunning.
	geminiHome := t.TempDir()
	childConvID := uuid.NewString()
	childDBPath := filepath.Join(geminiHome, AntigravityAppDataDirName, "conversations", childConvID+".db")
	childDB := initDB(t, childDBPath, childConvID)
	oneMinAgo := time.Now().UTC().Add(-1 * time.Minute)
	childMeta := tsMetaFor(oneMinAgo)
	if _, err := childDB.Exec(`INSERT INTO steps (idx, step_type, status, step_payload, metadata, step_format) VALUES (0, 14, 3, ?, ?, 0)`, userPayload(3, "delegate"), childMeta); err != nil {
		childDB.Close()
		t.Fatal(err)
	}
	if _, err := childDB.Exec(`INSERT INTO steps (idx, step_type, status, step_payload, metadata, step_format) VALUES (1, 15, 3, ?, ?, 0)`, plannerPayload(3, "spawned"), childMeta); err != nil {
		childDB.Close()
		t.Fatal(err)
	}
	childDB.Close()

	idleChildEntry, ok := projectAGYSQLiteSummary(childDBPath, 0, nil)
	if !ok || idleChildEntry.Status != protocol.StatusIdle {
		t.Fatalf("baseline child db status = %q (ok=%v), want idle", idleChildEntry.Status, ok)
	}

	sysDir := filepath.Join(geminiHome, AntigravityAppDataDirName, "brain", childConvID, ".system_generated")
	if err := os.MkdirAll(filepath.Join(sysDir, "swarm"), 0o755); err != nil {
		t.Fatal(err)
	}
	membersPath := filepath.Join(sysDir, "swarm", "members.json")
	if err := os.WriteFile(membersPath, []byte(`{"members":{"worker1":{"conversation_id":"child-worker-1","role":"worker","phase":"RUNNING"}}}`), 0o600); err != nil {
		t.Fatal(err)
	}
	promotedSwarm, ok := projectAGYSQLiteSummary(childDBPath, 0, nil)
	if !ok || promotedSwarm.Status != protocol.StatusRunning {
		t.Fatalf("active swarm child within 10m status = %q (ok=%v), want running", promotedSwarm.Status, ok)
	}
	_ = os.Remove(membersPath)

	if err := os.MkdirAll(filepath.Join(sysDir, "logs"), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(sysDir, "logs", "transcript.jsonl"), []byte(`{"type":"SYSTEM_MESSAGE","content":"wake priority=MESSAGE_PRIORITY_HIGH"}`+"\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	promotedReply, ok := projectAGYSQLiteSummary(childDBPath, 0, nil)
	if !ok || promotedReply.Status != protocol.StatusRunning {
		t.Fatalf("pending reply within 10m status = %q (ok=%v), want running", promotedReply.Status, ok)
	}

	elevenMinAgo := time.Now().Add(-11 * time.Minute)
	if err := os.Chtimes(childDBPath, elevenMinAgo, elevenMinAgo); err != nil {
		t.Fatal(err)
	}
	staleChild, ok := projectAGYSQLiteSummary(childDBPath, 0, nil)
	if !ok || staleChild.Status != protocol.StatusIdle {
		t.Fatalf("child work >10m old status = %q (ok=%v), want idle", staleChild.Status, ok)
	}
}

func TestSyncIntervalAndDiscoverStatCache(t *testing.T) {
	if defaultSyncInterval != 60*time.Second {
		t.Fatalf("defaultSyncInterval = %v, want 60s", defaultSyncInterval)
	}

	claudeHome := t.TempDir()
	t.Setenv("AGF_CLAUDE_HOME", claudeHome)
	t.Setenv("AGF_CODEX_HOME", t.TempDir())
	t.Setenv("AGF_HERMES_HOME", t.TempDir())
	t.Setenv("AGF_AGY_NATIVE_HOME", t.TempDir())
	t.Setenv("AGF_AGY_SLOTS_DIR", t.TempDir())
	t.Setenv("AGF_ZCODE_HOME", t.TempDir())
	t.Setenv("AGF_ZCODE_BRIDGE_FILE", filepath.Join(t.TempDir(), "no-bridge.json"))

	projDir := filepath.Join(claudeHome, "projects", "p1")
	if err := os.MkdirAll(projDir, 0o755); err != nil {
		t.Fatal(err)
	}
	jsonlPath := filepath.Join(projDir, "cached-1.jsonl")
	line1 := mustJSONLine(map[string]any{"sessionId": "cached-1", "timestamp": "2026-12-07T08:00:00Z", "type": "user", "message": map[string]any{"role": "user", "content": "first"}}) + "\n"
	if err := os.WriteFile(jsonlPath, []byte(line1), 0o644); err != nil {
		t.Fatal(err)
	}

	mgr := NewManager(&config.NodeConfig{})
	entries1, err := (&ClaudeAdapter{}).DiscoverSessions(context.Background(), nil)
	if err != nil || len(entries1) != 1 || entries1[0].Title != "first" {
		t.Fatalf("first DiscoverSessions: %+v (err=%v)", entries1, err)
	}

	// Calling cachedSessionParse with a panicking parseFn proves unchanged files skip re-parsing!
	entryCached, ok := cachedSessionParse(jsonlPath, 0, nil, func() (protocol.SessionSyncEntry, bool) {
		t.Fatal("parseFn should not be called for unchanged file")
		return protocol.SessionSyncEntry{}, false
	})
	if !ok || entryCached.Title != "first" {
		t.Fatalf("unexpected cached entry: %+v ok=%v", entryCached, ok)
	}

	// Append to file -> size changes -> cache invalidates and re-parses.
	line2 := mustJSONLine(map[string]any{"sessionId": "cached-1", "timestamp": "2026-12-07T08:01:00Z", "type": "assistant", "message": map[string]any{"role": "assistant", "content": "second"}}) + "\n"
	if err := os.WriteFile(jsonlPath, []byte(line1+line2), 0o644); err != nil {
		t.Fatal(err)
	}
	entries2 := mgr.DiscoverSessions(context.Background())
	if len(entries2) != 1 || len(entries2[0].RecentEvents) != 2 {
		t.Fatalf("expected updated 2 events after file change, got %+v", entries2)
	}
}

func TestFindAGYTokenFileNewestAndSymlinkRejection(t *testing.T) {
	geminiHome := filepath.Join(t.TempDir(), ".gemini")
	acpDir := filepath.Join(geminiHome, AntigravityAppDataDirName)
	cliDir := filepath.Join(geminiHome, "antigravity-cli")
	if err := os.MkdirAll(acpDir, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.MkdirAll(cliDir, 0o700); err != nil {
		t.Fatal(err)
	}

	cliTok := filepath.Join(cliDir, "antigravity-oauth-token")
	acpTok := filepath.Join(acpDir, "antigravity-oauth-token")
	acpJSON := filepath.Join(acpDir, "acp_token.json")

	base := time.Date(2026, 12, 17, 10, 0, 0, 0, time.UTC)
	writeTok := func(path, body string, mtime time.Time) {
		t.Helper()
		if err := os.WriteFile(path, []byte(body), 0o600); err != nil {
			t.Fatal(err)
		}
		if err := os.Chtimes(path, mtime, mtime); err != nil {
			t.Fatal(err)
		}
	}

	// 1. CLI newer than ACP -> picks CLI.
	writeTok(acpTok, `{"access_token":"acp-old"}`, base)
	writeTok(acpJSON, `{"access_token":"json-old"}`, base.Add(time.Second))
	writeTok(cliTok, `{"access_token":"cli-new"}`, base.Add(2*time.Minute))
	if got := findAGYTokenFile(geminiHome); got != cliTok {
		t.Fatalf("CLI newer: findAGYTokenFile = %q, want %q", got, cliTok)
	}

	// 2. ACP newer than CLI -> picks ACP.
	writeTok(acpTok, `{"access_token":"acp-newest"}`, base.Add(5*time.Minute))
	if got := findAGYTokenFile(geminiHome); got != acpTok {
		t.Fatalf("ACP newer: findAGYTokenFile = %q, want %q", got, acpTok)
	}

	// 3. acp_token.json newer than both -> picks acp_token.json.
	writeTok(acpJSON, `{"access_token":"json-newest"}`, base.Add(10*time.Minute))
	if got := findAGYTokenFile(geminiHome); got != acpJSON {
		t.Fatalf("acp_token.json newer: findAGYTokenFile = %q, want %q", got, acpJSON)
	}

	// 4. Exact timestamp tie prefers cli > acp > acp_token.json.
	tie := base.Add(20 * time.Minute)
	writeTok(cliTok, `{"access_token":"cli-tie"}`, tie)
	writeTok(acpTok, `{"access_token":"acp-tie"}`, tie)
	writeTok(acpJSON, `{"access_token":"json-tie"}`, tie)
	if got := findAGYTokenFile(geminiHome); got != cliTok {
		t.Fatalf("tie all 3: findAGYTokenFile = %q, want %q", got, cliTok)
	}
	_ = os.Remove(cliTok)
	if got := findAGYTokenFile(geminiHome); got != acpTok {
		t.Fatalf("tie acp vs acp_token.json: findAGYTokenFile = %q, want %q", got, acpTok)
	}

	// 5. Reject <=2 byte files, directories, and symlinks even when newer.
	_ = os.Remove(acpTok)
	_ = os.Remove(acpJSON)
	writeTok(cliTok, `{}`, base.Add(30*time.Minute)) // size 2 <= 2
	if err := os.MkdirAll(acpTok, 0o700); err != nil {
		t.Fatal(err)
	}
	targetFile := filepath.Join(t.TempDir(), "real-token")
	writeTok(targetFile, `{"access_token":"symlinked"}`, base.Add(40*time.Minute))
	if symErr := os.Symlink(targetFile, acpJSON); symErr == nil {
		_ = os.Chtimes(acpJSON, base.Add(40*time.Minute), base.Add(40*time.Minute))
		if got := findAGYTokenFile(geminiHome); got != "" {
			t.Fatalf("expected <=2B, dir, and symlink candidates rejected, got %q", got)
		}
	} else if got := findAGYTokenFile(geminiHome); got != "" {
		t.Fatalf("expected <=2B and dir candidates rejected, got %q", got)
	}
}

func TestProbeAGYSlotQuotaTokenSyncMarkerLogPruningAndSlot0CWD(t *testing.T) {
	slotsRoot := filepath.Join(t.TempDir(), "agy-slots")
	t.Setenv("AGF_AGY_SLOTS_DIR", slotsRoot)
	t.Setenv("AGF_AGY_DEFAULT_HOME", t.TempDir())
	t.Setenv("GO_WANT_HELPER_PROCESS", "1")
	t.Setenv("AGF_AGY_BIN", os.Args[0])
	t.Setenv("AGF_TEST_MODE", "agy_usage_hang")

	// Slot 1: ACP has older token, CLI has newer token -> ProbeAGYSlotQuota must sync CLI -> ACP & usageHome.
	acpDir1, err := AGYSlotACPDir(1)
	if err != nil {
		t.Fatal(err)
	}
	cliDir1, err := AGYSlotCLIDir(1)
	if err != nil {
		t.Fatal(err)
	}
	usageHome1, err := AGYSlotUsageHome(1)
	if err != nil {
		t.Fatal(err)
	}
	if err := os.MkdirAll(acpDir1, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.MkdirAll(cliDir1, 0o700); err != nil {
		t.Fatal(err)
	}

	oldTime := time.Now().Add(-2 * time.Hour)
	newTime := time.Now().Add(-5 * time.Minute)
	acpTokPath := filepath.Join(acpDir1, "antigravity-oauth-token")
	cliTokPath := filepath.Join(cliDir1, "antigravity-oauth-token")
	if err := os.WriteFile(acpTokPath, []byte(`{"id_token_email":"stale@example.com"}`), 0o600); err != nil {
		t.Fatal(err)
	}
	_ = os.Chtimes(acpTokPath, oldTime, oldTime)
	newestToken := `{"id_token_email":"fresh@example.com"}`
	if err := os.WriteFile(cliTokPath, []byte(newestToken), 0o600); err != nil {
		t.Fatal(err)
	}
	_ = os.Chtimes(cliTokPath, newTime, newTime)

	// Populate 14 log files + subdir and 8 crash files + subdir in usageHome.
	usageCLIDir := filepath.Join(usageHome1, ".gemini", "antigravity-cli")
	logDir := filepath.Join(usageCLIDir, "log")
	crashDir := filepath.Join(usageCLIDir, "crashes")
	if err := os.MkdirAll(filepath.Join(logDir, "keep-subdir"), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.MkdirAll(filepath.Join(crashDir, "keep-crash-subdir"), 0o700); err != nil {
		t.Fatal(err)
	}
	baseLogTime := time.Date(2026, 12, 17, 1, 0, 0, 0, time.UTC)
	for i := 0; i < 14; i++ {
		p := filepath.Join(logDir, fmt.Sprintf("run-%02d.log", i))
		if err := os.WriteFile(p, []byte("log"), 0o600); err != nil {
			t.Fatal(err)
		}
		ts := baseLogTime.Add(time.Duration(i) * time.Minute)
		_ = os.Chtimes(p, ts, ts)
	}
	for i := 0; i < 8; i++ {
		p := filepath.Join(crashDir, fmt.Sprintf("crash-%02d.dmp", i))
		if err := os.WriteFile(p, []byte("crash"), 0o600); err != nil {
			t.Fatal(err)
		}
		ts := baseLogTime.Add(time.Duration(i) * time.Minute)
		_ = os.Chtimes(p, ts, ts)
	}

	q1 := ProbeAGYSlotQuota(context.Background(), 1)
	if q1 == nil || q1.Status != "ok" {
		t.Fatalf("ProbeAGYSlotQuota(1) = %+v, want status=ok", q1)
	}

	// Verify SyncAGYSlotTokens ran before copying to usageHome.
	if gotACP, err := os.ReadFile(acpTokPath); err != nil || string(gotACP) != newestToken {
		t.Fatalf("expected SyncAGYSlotTokens to update ACP token to %q, got %q (err=%v)", newestToken, string(gotACP), err)
	}
	usageTokPath := filepath.Join(usageCLIDir, "antigravity-oauth-token")
	if gotUsage, err := os.ReadFile(usageTokPath); err != nil || string(gotUsage) != newestToken {
		t.Fatalf("expected usageHome token = %q, got %q (err=%v)", newestToken, string(gotUsage), err)
	}

	// Verify keyring marker created in usageHome.
	markerPath := filepath.Join(usageCLIDir, "cache", "antigravity-keyring-unavailable")
	if markerInfo, err := os.Stat(markerPath); err != nil || markerInfo.IsDir() || !markerInfo.ModTime().After(time.Now().Add(365*24*time.Hour)) {
		t.Fatalf("expected future keyring marker at %q, info=%v err=%v", markerPath, markerInfo, err)
	}

	// Verify pruning kept newest 10 logs and newest 5 crashes while preserving subdirectories.
	logEntries, err := os.ReadDir(logDir)
	if err != nil {
		t.Fatal(err)
	}
	var keptLogs []string
	var sawLogSubdir bool
	for _, e := range logEntries {
		if e.Name() == "keep-subdir" && e.IsDir() {
			sawLogSubdir = true
			continue
		}
		keptLogs = append(keptLogs, e.Name())
	}
	if !sawLogSubdir || len(keptLogs) != 10 {
		t.Fatalf("expected 10 pruned logs + keep-subdir, got logs=%v sawSubdir=%v", keptLogs, sawLogSubdir)
	}
	for _, unwanted := range []string{"run-00.log", "run-01.log", "run-02.log", "run-03.log"} {
		for _, kept := range keptLogs {
			if kept == unwanted {
				t.Fatalf("expected old log %s pruned, still present in %v", unwanted, keptLogs)
			}
		}
	}

	crashEntries, err := os.ReadDir(crashDir)
	if err != nil {
		t.Fatal(err)
	}
	var keptCrashes []string
	var sawCrashSubdir bool
	for _, e := range crashEntries {
		if e.Name() == "keep-crash-subdir" && e.IsDir() {
			sawCrashSubdir = true
			continue
		}
		keptCrashes = append(keptCrashes, e.Name())
	}
	if !sawCrashSubdir || len(keptCrashes) != 5 {
		t.Fatalf("expected 5 pruned crashes + keep-crash-subdir, got crashes=%v sawSubdir=%v", keptCrashes, sawCrashSubdir)
	}
	for _, unwanted := range []string{"crash-00.dmp", "crash-01.dmp", "crash-02.dmp"} {
		for _, kept := range keptCrashes {
			if kept == unwanted {
				t.Fatalf("expected old crash %s pruned, still present in %v", unwanted, keptCrashes)
			}
		}
	}

	// Verify Slot 0 sets cmd.Dir to agyDefaultUserHome() when AGF_AGY_DEFAULT_HOME is empty (usageHome == "").
	defaultHome := t.TempDir()
	traceFile := filepath.Join(t.TempDir(), "slot0-probe.trace")
	t.Setenv("AGF_AGY_DEFAULT_HOME", "")
	t.Setenv("HOME", defaultHome)
	t.Setenv("USERPROFILE", defaultHome)
	t.Setenv("AGF_TEST_MODE", "agy_probe_env_cwd_check")
	t.Setenv("AGF_TEST_PROBE_TRACE_FILE", traceFile)

	q0 := ProbeAGYSlotQuota(context.Background(), 0)
	if q0 == nil || q0.Status != "ok" {
		t.Fatalf("ProbeAGYSlotQuota(0) with empty AGF_AGY_DEFAULT_HOME = %+v, want status=ok", q0)
	}
	traceRaw, err := os.ReadFile(traceFile)
	if err != nil {
		t.Fatalf("read slot 0 probe trace: %v", err)
	}
	var gotCWD string
	for _, line := range strings.Split(string(traceRaw), "\n") {
		if strings.HasPrefix(line, "cwd=") {
			gotCWD = strings.TrimSpace(strings.TrimPrefix(line, "cwd="))
		}
	}
	wantHomeResolved, _ := filepath.EvalSymlinks(defaultHome)
	gotCWDResolved, _ := filepath.EvalSymlinks(gotCWD)
	if !pathsEquivalent(gotCWDResolved, wantHomeResolved) {
		t.Fatalf("Slot 0 probe cwd = %q (resolved %q), want %q (resolved %q)", gotCWD, gotCWDResolved, defaultHome, wantHomeResolved)
	}
}

func TestSyncerDeltaSyncFullSyncIntervalAndReconnectSlotsOnly(t *testing.T) {
	claudeHome := t.TempDir()
	t.Setenv("AGF_CLAUDE_HOME", claudeHome)
	t.Setenv("AGF_CODEX_HOME", t.TempDir())
	t.Setenv("AGF_HERMES_HOME", t.TempDir())
	t.Setenv("AGF_AGY_NATIVE_HOME", t.TempDir())
	t.Setenv("AGF_AGY_SLOTS_DIR", t.TempDir())
	t.Setenv("AGF_AGY_DEFAULT_HOME", t.TempDir())
	t.Setenv("AGF_ZCODE_HOME", t.TempDir())
	t.Setenv("AGF_ZCODE_BRIDGE_FILE", filepath.Join(t.TempDir(), "no-bridge.json"))

	projDir := filepath.Join(claudeHome, "projects", "delta")
	if err := os.MkdirAll(projDir, 0o755); err != nil {
		t.Fatal(err)
	}
	s1Path := filepath.Join(projDir, "delta-s1.jsonl")
	s2Path := filepath.Join(projDir, "delta-s2.jsonl")
	s1Line1 := mustJSONLine(map[string]any{"sessionId": "delta-s1", "cwd": projDir, "timestamp": "2026-12-17T08:00:00Z", "type": "user", "message": map[string]any{"role": "user", "content": "one"}}) + "\n"
	s2Line1 := mustJSONLine(map[string]any{"sessionId": "delta-s2", "cwd": projDir, "timestamp": "2026-12-17T08:00:00Z", "type": "user", "message": map[string]any{"role": "user", "content": "two"}}) + "\n"
	if err := os.WriteFile(s1Path, []byte(s1Line1), 0o644); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(s2Path, []byte(s2Line1), 0o644); err != nil {
		t.Fatal(err)
	}

	curNow := time.Date(2026, 12, 17, 9, 0, 0, 0, time.UTC)
	mgr := NewManager(&config.NodeConfig{})
	emitCh := make(chan protocol.SessionSyncPayload, 8)
	syncer := NewSyncer(mgr, "node-delta-1", func(p protocol.SessionSyncPayload) {
		emitCh <- p
	})
	syncer.nowFn = func() time.Time { return curNow }
	syncer.SetInterval(time.Hour)

	// 1. Initial SyncOnce performs full sync (both sessions + AGYSlots).
	if !syncer.SyncOnce(context.Background()) {
		t.Fatal("expected initial full sync to emit")
	}
	p0 := <-emitCh
	if len(p0.Sessions) != 2 || len(p0.AGYSlots) != 11 {
		t.Fatalf("expected 2 sessions and 11 AGYSlots on initial full sync, got sessions=%d slots=%d", len(p0.Sessions), len(p0.AGYSlots))
	}

	// 2. Unchanged SyncOnce returns false and emits nothing.
	curNow = curNow.Add(time.Minute)
	if syncer.SyncOnce(context.Background()) {
		t.Fatal("expected unchanged SyncOnce to return false")
	}

	// 3. Mutate only delta-s1 -> delta sync emits ONLY delta-s1 and omits AGYSlots.
	s1Line2 := mustJSONLine(map[string]any{"sessionId": "delta-s1", "cwd": projDir, "timestamp": "2026-12-17T08:01:00Z", "type": "assistant", "message": map[string]any{"role": "assistant", "content": "one-reply"}}) + "\n"
	if err := os.WriteFile(s1Path, []byte(s1Line1+s1Line2), 0o644); err != nil {
		t.Fatal(err)
	}
	curNow = curNow.Add(time.Minute)
	if !syncer.SyncOnce(context.Background()) {
		t.Fatal("expected SyncOnce after single session mutation to emit")
	}
	p1 := <-emitCh
	if len(p1.Sessions) != 1 || p1.Sessions[0].NativeID != "delta-s1" || len(p1.AGYSlots) != 0 {
		t.Fatalf("expected delta-s1 only with empty AGYSlots, got %+v", p1)
	}

	// 4. Remove delta-s2 with no other changes -> prunes stale hash without emitting; re-adding delta-s2 emits only delta-s2.
	if err := os.Remove(s2Path); err != nil {
		t.Fatal(err)
	}
	curNow = curNow.Add(time.Minute)
	if syncer.SyncOnce(context.Background()) {
		t.Fatal("expected removal-only scan with unchanged remaining sessions to prune without emitting")
	}
	if err := os.WriteFile(s2Path, []byte(s2Line1), 0o644); err != nil {
		t.Fatal(err)
	}
	curNow = curNow.Add(time.Minute)
	if !syncer.SyncOnce(context.Background()) {
		t.Fatal("expected SyncOnce after re-adding delta-s2 to emit delta-s2")
	}
	p2 := <-emitCh
	if len(p2.Sessions) != 1 || p2.Sessions[0].NativeID != "delta-s2" || len(p2.AGYSlots) != 0 {
		t.Fatalf("expected re-added delta-s2 only, got %+v", p2)
	}

	// 5. After fullSyncInterval (15m), SyncOnce triggers a full sync again.
	curNow = curNow.Add(defaultFullSyncInterval)
	if !syncer.SyncOnce(context.Background()) {
		t.Fatal("expected full sync after fullSyncInterval elapsed")
	}
	p3 := <-emitCh
	if len(p3.Sessions) != 2 || len(p3.AGYSlots) != 11 {
		t.Fatalf("expected 2 sessions and 11 AGYSlots on periodic full sync, got sessions=%d slots=%d", len(p3.Sessions), len(p3.AGYSlots))
	}

	// 6. On Syncer.Run() reconnect within fullSyncInterval, only lastSlotsHash resets -> slots-only FrameSessionSync.
	curNow = curNow.Add(time.Minute)
	runCtx, cancelRun := context.WithCancel(context.Background())
	runDone := make(chan error, 1)
	go func() { runDone <- syncer.Run(runCtx) }()

	select {
	case p4 := <-emitCh:
		if len(p4.Sessions) != 0 || len(p4.AGYSlots) != 11 {
			cancelRun()
			t.Fatalf("expected reconnect Run() to emit lightweight slots-only sync, got sessions=%d slots=%d", len(p4.Sessions), len(p4.AGYSlots))
		}
	case <-time.After(2 * time.Second):
		cancelRun()
		t.Fatal("timed out waiting for reconnect sync in Syncer.Run")
	}
	cancelRun()
	if err := <-runDone; err != nil {
		t.Fatalf("Syncer.Run error: %v", err)
	}
}
