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

func TestAGYAdapterFailoverAndPinnedNoRotate(t *testing.T) {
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

	// Slots 1 and 2 fail with RESOURCE_EXHAUSTED; slot 3 succeeds (2 failovers).
	traceFile := filepath.Join(t.TempDir(), "trace.log")
	t.Setenv("AGF_TEST_TRACE_FILE", traceFile)
	t.Setenv("AGF_TEST_FAIL_SLOTS", "1,2")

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
	if err != nil {
		t.Fatalf("expected failover to slot 3 to succeed, got err=%v", err)
	}
	if res.NativeID != "agy-sess-ok-3" || res.AccountSlot != 3 {
		t.Fatalf("expected agy-sess-ok-3 with AccountSlot=3, got %+v", res)
	}

	traceBytes, _ := os.ReadFile(traceFile)
	trace := string(traceBytes)
	if !strings.Contains(trace, "slot=1 ") || !strings.Contains(trace, "slot=2 ") || !strings.Contains(trace, "slot=3 ") {
		t.Fatalf("unexpected failover trace:\n%s", trace)
	}
	if !strings.Contains(trace, "slot=2 args=acp --gemini-dir ") || strings.Contains(trace, "--resume agy-sess-1") {
		t.Fatalf("expected t3code ACP args without --resume agy-sess-1 on failover, trace:\n%s", trace)
	}
	if !strings.Contains(trace, "switched to slot 2") {
		t.Fatalf("expected handoff context line in failover prompt, trace:\n%s", trace)
	}

	// Verify rotating info events emitted (never status="rotating") and slots 1 & 2 marked exhausted (pct=0).
	rotEvents := 0
	for _, ev := range events {
		if ev.Kind == "status" {
			var p map[string]any
			if json.Unmarshal(ev.Payload, &p) == nil && p["status"] == "rotating" {
				t.Fatalf("unexpected kind=status with rotating payload: %s", string(ev.Payload))
			}
		}
		if ev.Kind == "info" {
			var p map[string]any
			if json.Unmarshal(ev.Payload, &p) == nil && p["status"] == "rotating" {
				rotEvents++
			}
		}
	}
	if rotEvents != 2 {
		t.Fatalf("expected 2 rotating info events, got %d", rotEvents)
	}
	cache := LoadQuotaCache()
	if cache[1].Gemini5h.Pct != 0 || cache[2].Gemini5h.Pct != 0 {
		t.Fatalf("expected failed slots 1 and 2 marked pct=0, got slot1=%+v slot2=%+v", cache[1].Gemini5h, cache[2].Gemini5h)
	}

	// Verify failover cap at 2 attempts (if slots 1,2,3 all fail, slot 4 is NOT tried -> returns error).
	// Reset cache first.
	_ = SaveQuotaCache(map[int]*protocol.AGYSlotQuota{
		1: {Status: "ok", Gemini5h: &protocol.AGYQuotaBucket{Pct: 90}},
		2: {Status: "ok", Gemini5h: &protocol.AGYQuotaBucket{Pct: 80}},
		3: {Status: "ok", Gemini5h: &protocol.AGYQuotaBucket{Pct: 70}},
		4: {Status: "ok", Gemini5h: &protocol.AGYQuotaBucket{Pct: 60}},
	})
	t.Setenv("AGF_TEST_FAIL_SLOTS", "1,2,3")
	_, err = adapter.StartOrSend(context.Background(), RunOptions{
		SessionID:     "sess-cap",
		RotationGroup: "rot-grp",
		Prompt:        "cap test",
	}, nil)
	if err == nil {
		t.Fatal("expected error when >2 failovers would be needed")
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
