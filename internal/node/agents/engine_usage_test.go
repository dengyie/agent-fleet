package agents

import (
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestSessionSyncRecentEventsMatchNativeIDAcrossJSONLParsers(t *testing.T) {
	t.Run("codex_rollout_filename_differs_from_inner_uuid", func(t *testing.T) {
		codexHome := t.TempDir()
		t.Setenv("AGF_CODEX_HOME", codexHome)
		repoDir := t.TempDir()

		innerID := "01a25c47-1102-7a83-ae52-c787b0573d58"
		sessDir := filepath.Join(codexHome, "sessions", "2026", "12", "12")
		if err := os.MkdirAll(sessDir, 0o755); err != nil {
			t.Fatal(err)
		}
		filePath := filepath.Join(sessDir, "rollout-2026-12-12T10-00-00-"+innerID+".jsonl")
		lines := []string{
			mustJSONLine(map[string]any{
				"timestamp": "2026-12-12T10:00:00Z",
				"type":      "session_meta",
				"payload": map[string]any{
					"id":  innerID,
					"cwd": repoDir,
				},
			}),
			mustJSONLine(map[string]any{
				"timestamp": "2026-12-12T10:00:01Z",
				"type":      "event_msg",
				"payload": map[string]any{
					"type":    "user_message",
					"message": "fix sync event ownership",
				},
			}),
			mustJSONLine(map[string]any{
				"timestamp": "2026-12-12T10:00:02Z",
				"type":      "event_msg",
				"payload": map[string]any{
					"type":    "agent_message",
					"message": "working on it",
				},
			}),
		}
		if err := os.WriteFile(filePath, []byte(lines[0]+"\n"+lines[1]+"\n"+lines[2]+"\n"), 0o644); err != nil {
			t.Fatal(err)
		}

		projects := []config.ProjectConfig{{Name: "proj", Path: repoDir}}
		entries, err := NewCodexAdapter().DiscoverSessions(context.Background(), projects)
		if err != nil {
			t.Fatalf("DiscoverSessions: %v", err)
		}
		if len(entries) != 1 {
			t.Fatalf("expected 1 codex entry, got %d", len(entries))
		}
		entry := entries[0]
		if entry.NativeID != innerID {
			t.Fatalf("expected NativeID=%q, got %q", innerID, entry.NativeID)
		}
		if len(entry.RecentEvents) != 2 {
			t.Fatalf("expected 2 RecentEvents, got %d", len(entry.RecentEvents))
		}
		for i, ev := range entry.RecentEvents {
			if ev.SessionID != entry.NativeID {
				t.Fatalf("RecentEvents[%d].SessionID = %q, want %q", i, ev.SessionID, entry.NativeID)
			}
		}
	})

	t.Run("claude_hermes_zcode_normalize_event_session_ids", func(t *testing.T) {
		repoDir := t.TempDir()
		projects := []config.ProjectConfig{{Name: "proj", Path: repoDir}}

		// Claude
		claudeHome := t.TempDir()
		t.Setenv("AGF_CLAUDE_HOME", claudeHome)
		claudeDir := filepath.Join(claudeHome, "projects", "demo")
		if err := os.MkdirAll(claudeDir, 0o755); err != nil {
			t.Fatal(err)
		}
		claudeInner := "claude-uuid-1111"
		claudePath := filepath.Join(claudeDir, "different-stem-name.jsonl")
		if err := os.WriteFile(claudePath, []byte(
			mustJSONLine(map[string]any{
				"sessionId": claudeInner,
				"cwd":       repoDir,
				"timestamp": "2026-12-12T10:00:00Z",
				"type":      "user",
				"message":   map[string]any{"role": "user", "content": "hello claude"},
			})+"\n",
		), 0o644); err != nil {
			t.Fatal(err)
		}
		claudeEntries, err := NewClaudeAdapter().DiscoverSessions(context.Background(), projects)
		if err != nil || len(claudeEntries) != 1 {
			t.Fatalf("Claude DiscoverSessions: len=%d err=%v", len(claudeEntries), err)
		}
		for i, ev := range claudeEntries[0].RecentEvents {
			if ev.SessionID != claudeInner {
				t.Fatalf("Claude RecentEvents[%d].SessionID = %q, want %q", i, ev.SessionID, claudeInner)
			}
		}

		// Hermes
		hermesHome := t.TempDir()
		t.Setenv("AGF_HERMES_HOME", hermesHome)
		hermesDir := filepath.Join(hermesHome, "sessions")
		if err := os.MkdirAll(hermesDir, 0o755); err != nil {
			t.Fatal(err)
		}
		hermesInner := "hermes-uuid-2222"
		if err := os.WriteFile(filepath.Join(hermesDir, "rollout-hermes-stem.jsonl"), []byte(
			mustJSONLine(map[string]any{
				"session_id": hermesInner,
				"cwd":        repoDir,
				"timestamp":  "2026-12-12T10:00:00Z",
				"kind":       "user_message",
				"text":       "hello hermes",
			})+"\n",
		), 0o644); err != nil {
			t.Fatal(err)
		}
		hermesEntries, err := NewHermesAdapter().DiscoverSessions(context.Background(), projects)
		if err != nil || len(hermesEntries) != 1 {
			t.Fatalf("Hermes DiscoverSessions: len=%d err=%v", len(hermesEntries), err)
		}
		for i, ev := range hermesEntries[0].RecentEvents {
			if ev.SessionID != hermesInner {
				t.Fatalf("Hermes RecentEvents[%d].SessionID = %q, want %q", i, ev.SessionID, hermesInner)
			}
		}

		// ZCode
		zcodeHome := t.TempDir()
		t.Setenv("AGF_ZCODE_HOME", zcodeHome)
		t.Setenv("AGF_ZCODE_BRIDGE_FILE", filepath.Join(t.TempDir(), "missing.json"))
		zcodeDir := filepath.Join(zcodeHome, "cli", "rollout")
		if err := os.MkdirAll(zcodeDir, 0o755); err != nil {
			t.Fatal(err)
		}
		zcodeInner := "zcode-uuid-3333"
		if err := os.WriteFile(filepath.Join(zcodeDir, "rollout-zcode-stem.jsonl"), []byte(
			mustJSONLine(map[string]any{
				"session_id": zcodeInner,
				"cwd":        repoDir,
				"timestamp":  "2026-12-12T10:00:00Z",
				"kind":       "user_message",
				"text":       "hello zcode",
			})+"\n",
		), 0o644); err != nil {
			t.Fatal(err)
		}
		zcodeEntries, err := NewZCodeAdapter().DiscoverSessions(context.Background(), projects)
		if err != nil || len(zcodeEntries) != 1 {
			t.Fatalf("ZCode DiscoverSessions: len=%d err=%v", len(zcodeEntries), err)
		}
		for i, ev := range zcodeEntries[0].RecentEvents {
			if ev.SessionID != zcodeInner {
				t.Fatalf("ZCode RecentEvents[%d].SessionID = %q, want %q", i, ev.SessionID, zcodeInner)
			}
		}
	})
}

func TestCollectEngineUsageSummariesAndCache(t *testing.T) {
	InvalidateEngineUsageCache()
	t.Cleanup(InvalidateEngineUsageCache)

	slotsRoot := filepath.Join(t.TempDir(), "agy-slots")
	defaultAGYHome := t.TempDir()
	codexHome := t.TempDir()
	claudeParent := t.TempDir()
	claudeHome := filepath.Join(claudeParent, ".claude")

	t.Setenv("AGF_AGY_SLOTS_DIR", slotsRoot)
	t.Setenv("AGF_AGY_DEFAULT_HOME", defaultAGYHome)
	t.Setenv("AGF_CODEX_HOME", codexHome)
	t.Setenv("AGF_CLAUDE_HOME", claudeHome)

	// 1. Setup AGY slots (slot 1 & 2 healthy, slot 3 unhealthy auth_failed).
	for _, slot := range []int{1, 2, 3} {
		acpDir, err := AGYSlotACPDir(slot)
		if err != nil {
			t.Fatal(err)
		}
		if err := os.MkdirAll(acpDir, 0o700); err != nil {
			t.Fatal(err)
		}
		tok := mustJSONLine(map[string]any{"id_token_email": "user@example.com"})
		if err := os.WriteFile(filepath.Join(acpDir, "antigravity-oauth-token"), []byte(tok), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	now := time.Now().UTC()
	if err := SaveQuotaCache(map[int]*protocol.AGYSlotQuota{
		1: {
			Status:       "ok",
			Gemini5h:     &protocol.AGYQuotaBucket{Pct: 80, ResetTime: "2026-12-12T22:00:00Z"},
			ClaudeWeekly: &protocol.AGYQuotaBucket{Pct: 92, ResetTime: "2026-12-18T00:00:00Z"},
			UpdatedAt:    now,
		},
		2: {
			Status:       "ok",
			Gemini5h:     &protocol.AGYQuotaBucket{Pct: 96, ResetTime: "2026-12-12T23:00:00Z"},
			GeminiWeekly: &protocol.AGYQuotaBucket{Pct: 75, ResetTime: "2026-12-18T00:00:00Z"},
			UpdatedAt:    now,
		},
		3: {
			Status:   "auth_failed",
			Gemini5h: &protocol.AGYQuotaBucket{Pct: 100},
		},
	}); err != nil {
		t.Fatal(err)
	}

	// 2. Setup Codex JSONL with token_count + rate_limits + duplicate total_token_usage + 3d event.
	codexSessDir := filepath.Join(codexHome, "sessions", "2026", "12", "12")
	if err := os.MkdirAll(codexSessDir, 0o755); err != nil {
		t.Fatal(err)
	}
	recentTS := now.Add(-2 * time.Hour).Format(time.RFC3339)
	older3dTS := now.Add(-72 * time.Hour).Format(time.RFC3339)
	resetEpoch := now.Add(3 * time.Hour).Unix()
	codexLines := []string{
		mustJSONLine(map[string]any{
			"timestamp": older3dTS,
			"type":      "event_msg",
			"payload": map[string]any{
				"type": "token_count",
				"info": map[string]any{
					"last_token_usage":  map[string]any{"input_tokens": 300, "output_tokens": 100, "total_tokens": 400},
					"total_token_usage": map[string]any{"total_tokens": 400},
				},
				"rate_limits": map[string]any{
					"primary":   map[string]any{"used_percent": 5.0, "window_minutes": 300, "resets_at": resetEpoch - 3600},
					"secondary": map[string]any{"used_percent": 2.0, "window_minutes": 10080},
				},
			},
		}),
		mustJSONLine(map[string]any{
			"timestamp": recentTS,
			"type":      "event_msg",
			"payload": map[string]any{
				"type": "token_count",
				"info": map[string]any{
					"last_token_usage":  map[string]any{"input_tokens": 700, "output_tokens": 300, "total_tokens": 1000},
					"total_token_usage": map[string]any{"total_tokens": 1400},
				},
				"rate_limits": map[string]any{
					"primary":   map[string]any{"used_percent": 24.0, "window_minutes": 300, "resets_at": resetEpoch},
					"secondary": map[string]any{"used_percent": 12.0, "window_minutes": 10080},
				},
			},
		}),
		// Duplicate cumulative total_tokens must not double-count Tokens24h/Requests24h.
		mustJSONLine(map[string]any{
			"timestamp": recentTS,
			"type":      "event_msg",
			"payload": map[string]any{
				"type": "token_count",
				"info": map[string]any{
					"last_token_usage":  map[string]any{"input_tokens": 700, "output_tokens": 300, "total_tokens": 1000},
					"total_token_usage": map[string]any{"total_tokens": 1400},
				},
			},
		}),
	}
	if err := os.WriteFile(filepath.Join(codexSessDir, "rollout-cx.jsonl"), []byte(codexLines[0]+"\n"+codexLines[1]+"\n"+codexLines[2]+"\n"), 0o644); err != nil {
		t.Fatal(err)
	}

	// 3. Setup Claude Code JSONL + ~/.claude.json (with sensitive secret inside that must NEVER be read/exposed).
	claudeProjDir := filepath.Join(claudeHome, "projects", "demo")
	if err := os.MkdirAll(claudeProjDir, 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(claudeParent, ".claude.json"), []byte(`{"oauthAccount":"sk-ant-secret-never-read-me"}`), 0o600); err != nil {
		t.Fatal(err)
	}
	claudeLines := []string{
		mustJSONLine(map[string]any{
			"timestamp": older3dTS,
			"type":      "assistant",
			"costUSD":   0.025,
			"message": map[string]any{
				"id": "msg-3d",
				"usage": map[string]any{
					"input_tokens":                100,
					"cache_creation_input_tokens": 50,
					"cache_read_input_tokens":     25,
					"output_tokens":               25,
				},
			},
		}),
		// Two chunks for same msg-24h: second has final higher token count and should deduplicate by message.id.
		mustJSONLine(map[string]any{
			"timestamp": recentTS,
			"type":      "assistant",
			"message": map[string]any{
				"id":    "msg-24h",
				"usage": map[string]any{"input_tokens": 100, "output_tokens": 10},
			},
		}),
		mustJSONLine(map[string]any{
			"timestamp": recentTS,
			"type":      "assistant",
			"costUSD":   0.05,
			"message": map[string]any{
				"id": "msg-24h",
				"usage": map[string]any{
					"input_tokens":            200,
					"cache_read_input_tokens": 300,
					"output_tokens":           100,
				},
			},
		}),
	}
	if err := os.WriteFile(filepath.Join(claudeProjDir, "sess-1.jsonl"), []byte(claudeLines[0]+"\n"+claudeLines[1]+"\n"+claudeLines[2]+"\n"), 0o644); err != nil {
		t.Fatal(err)
	}

	summaries := CollectEngineUsageSummaries(context.Background())

	// Assert AGY
	agy := summaries[protocol.EngineAGY]
	if agy.Source != "agy_usage_cli" || agy.Status != "ok" {
		t.Fatalf("unexpected AGY summary: %+v", agy)
	}
	if agy.PrimaryWindow == nil || *agy.PrimaryWindow.RemainingPct != 96 || agy.PrimaryWindow.Label != "5h (Gemini)" {
		t.Fatalf("unexpected AGY PrimaryWindow: %+v", agy.PrimaryWindow)
	}
	if agy.SecondaryWindow == nil || *agy.SecondaryWindow.RemainingPct != 92 || agy.SecondaryWindow.Label != "Weekly (Claude)" {
		t.Fatalf("unexpected AGY SecondaryWindow: %+v", agy.SecondaryWindow)
	}

	// Assert Codex
	cx := summaries[protocol.EngineCodex]
	if cx.Source != "codex_local_jsonl" || cx.Status != "ok" {
		t.Fatalf("unexpected Codex summary: %+v", cx)
	}
	if cx.PrimaryWindow == nil || *cx.PrimaryWindow.UsedPct != 24 || *cx.PrimaryWindow.RemainingPct != 76 || cx.PrimaryWindow.Label != "5h" {
		t.Fatalf("unexpected Codex PrimaryWindow: %+v", cx.PrimaryWindow)
	}
	if cx.SecondaryWindow == nil || *cx.SecondaryWindow.UsedPct != 12 || *cx.SecondaryWindow.RemainingPct != 88 || cx.SecondaryWindow.Label != "Weekly" {
		t.Fatalf("unexpected Codex SecondaryWindow: %+v", cx.SecondaryWindow)
	}
	if cx.Tokens24h != 1000 || cx.Requests24h != 1 {
		t.Fatalf("unexpected Codex 24h usage: tokens=%d reqs=%d", cx.Tokens24h, cx.Requests24h)
	}
	if cx.Tokens7d != 1400 || cx.Requests7d != 2 {
		t.Fatalf("unexpected Codex 7d usage: tokens=%d reqs=%d", cx.Tokens7d, cx.Requests7d)
	}

	// Assert Claude
	cl := summaries[protocol.EngineClaudeCode]
	if cl.Source != "claude_local_jsonl" || cl.Status != "ok" {
		t.Fatalf("unexpected Claude summary: %+v", cl)
	}
	if cl.PrimaryWindow != nil || cl.SecondaryWindow != nil {
		t.Fatalf("Claude must never fabricate quota windows: primary=%+v secondary=%+v", cl.PrimaryWindow, cl.SecondaryWindow)
	}
	if cl.Tokens24h != 600 || cl.Requests24h != 1 {
		t.Fatalf("unexpected Claude 24h usage: tokens=%d reqs=%d", cl.Tokens24h, cl.Requests24h)
	}
	if cl.Tokens7d != 800 || cl.Requests7d != 2 {
		t.Fatalf("unexpected Claude 7d usage: tokens=%d reqs=%d", cl.Tokens7d, cl.Requests7d)
	}
	if cl.Cost7dUSD != 0.075 {
		t.Fatalf("unexpected Claude Cost7dUSD=%v, want 0.075", cl.Cost7dUSD)
	}
	rawJSON, _ := json.Marshal(cl)
	if string(rawJSON) == "" || containsAny(string(rawJSON), "sk-ant-secret") {
		t.Fatalf("Claude summary leaked .claude.json secret: %s", string(rawJSON))
	}

	// Verify 5-minute cache hit & invalidation.
	_ = os.Remove(filepath.Join(codexSessDir, "rollout-cx.jsonl"))
	cached := CollectEngineUsageSummaries(context.Background())
	if cached[protocol.EngineCodex].Tokens7d != 1400 {
		t.Fatalf("expected cached Codex usage before invalidation, got %+v", cached[protocol.EngineCodex])
	}
	InvalidateEngineUsageCache()
	refreshed := CollectEngineUsageSummaries(context.Background())
	if refreshed[protocol.EngineCodex].Status != "unobserved" || refreshed[protocol.EngineCodex].Tokens7d != 0 {
		t.Fatalf("expected unobserved Codex usage after invalidation, got %+v", refreshed[protocol.EngineCodex])
	}
}

func TestBuildEngineCapabilityEntryWithBroker(t *testing.T) {
	enabled := BuildEngineCapabilityEntryWithBroker(protocol.EngineCodex, true, "0.99.0", true)
	tbEnabled := enabled.Capabilities["terminal_broker"]
	if tbEnabled.Status != protocol.CapSupported || tbEnabled.Reason != brokerEnabledReason {
		t.Fatalf("expected terminal_broker supported with broker enabled, got %+v", tbEnabled)
	}

	disabled := BuildEngineCapabilityEntryWithBroker(protocol.EngineCodex, true, "0.99.0", false)
	tbDisabled := disabled.Capabilities["terminal_broker"]
	if tbDisabled.Status != protocol.CapUnsupported {
		t.Fatalf("expected terminal_broker unsupported with broker disabled, got %+v", tbDisabled)
	}

	notInstalled := BuildEngineCapabilityEntryWithBroker(protocol.EngineCodex, false, "", true)
	tbMissing := notInstalled.Capabilities["terminal_broker"]
	if tbMissing.Status != protocol.CapUnsupported {
		t.Fatalf("expected terminal_broker unsupported when binary not installed, got %+v", tbMissing)
	}

	compat := BuildEngineCapabilityEntry(protocol.EngineAGY, true, "1.5.27")
	if compat.Capabilities["terminal_broker"].Status != protocol.CapUnsupported {
		t.Fatalf("expected BuildEngineCapabilityEntry default terminal_broker unsupported, got %+v", compat.Capabilities["terminal_broker"])
	}
}

func containsAny(s string, subs ...string) bool {
	for _, sub := range subs {
		if sub != "" && len(s) >= len(sub) {
			for i := 0; i <= len(s)-len(sub); i++ {
				if s[i:i+len(sub)] == sub {
					return true
				}
			}
		}
	}
	return false
}
