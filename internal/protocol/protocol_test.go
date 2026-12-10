package protocol

import (
	"encoding/json"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
	"time"
)

func TestCommandSignVerifyAndReplay(t *testing.T) {
	pub, priv, err := GenerateKeyPair()
	if err != nil {
		t.Fatalf("GenerateKeyPair: %v", err)
	}
	now := time.Now().UTC().Truncate(time.Second)
	payload := CommandPayload{
		CommandID: "cmd-1",
		NodeID:    "node-1",
		SessionID: "sess-1",
		Action:    "ping",
		Args:      json.RawMessage(`{"x":1}`),
		Nonce:     "nonce-abc",
		IssuedAt:  now,
		ExpiresAt: now.Add(5 * time.Minute),
	}
	signed, err := SignCommand(priv, payload)
	if err != nil {
		t.Fatalf("SignCommand: %v", err)
	}
	nonces := NewNonceCache(time.Minute, 100)
	if err := VerifyCommand(pub, signed, now, nonces); err != nil {
		t.Fatalf("VerifyCommand valid failed: %v", err)
	}
	// Replay rejected
	if err := VerifyCommand(pub, signed, now, nonces); err != ErrNonceReplay {
		t.Fatalf("expected ErrNonceReplay, got %v", err)
	}
	// Tampered payload rejected
	tampered := signed
	tampered.Payload.Action = "rm"
	if err := VerifyCommand(pub, tampered, now, nil); err != ErrInvalidSignature {
		t.Fatalf("expected ErrInvalidSignature, got %v", err)
	}
	// Expired rejected
	if err := VerifyCommand(pub, signed, now.Add(10*time.Minute), nil); err != ErrExpiredCommand {
		t.Fatalf("expected ErrExpiredCommand, got %v", err)
	}
}

func TestHandshakeAndKeyPersistence(t *testing.T) {
	dir := t.TempDir()
	keyPath := filepath.Join(dir, "node.key")
	pub, priv, err := LoadOrCreatePrivateKey(keyPath)
	if err != nil {
		t.Fatalf("LoadOrCreatePrivateKey: %v", err)
	}
	pub2, priv2, err := LoadOrCreatePrivateKey(keyPath)
	if err != nil || string(pub) != string(pub2) || string(priv) != string(priv2) {
		t.Fatalf("key reload mismatch: %v", err)
	}
	now := time.Now().UTC()
	sig, err := SignHandshake(priv, "node-a", now, "n1")
	if err != nil {
		t.Fatalf("SignHandshake: %v", err)
	}
	nonces := NewNonceCache(time.Minute, 100)
	if err := VerifyHandshake(pub, "node-a", now.Unix(), "n1", sig, now, nonces); err != nil {
		t.Fatalf("VerifyHandshake: %v", err)
	}
	if err := VerifyHandshake(pub, "node-a", now.Unix(), "n1", sig, now, nonces); err != ErrNonceReplay {
		t.Fatalf("expected ErrNonceReplay, got %v", err)
	}
}

func TestRedactTextAndJSON(t *testing.T) {
	in := "Authorization: Bearer super_secret_token_value OPENAI_API_KEY=sk-proj-1234567890abcdef123456 ghp_1234567890abcdefghij123456 AKIAIOSFODNN7EXAMPLE"
	out := RedactText(in)
	for _, secret := range []string{"super_secret_token_value", "sk-proj-1234567890abcdef123456", "ghp_1234567890abcdefghij123456", "AKIAIOSFODNN7EXAMPLE"} {
		if strings.Contains(out, secret) {
			t.Fatalf("secret leaked in redacted text: %s -> %s", secret, out)
		}
	}
	raw := json.RawMessage(`{"text":"my token is ghp_1234567890abcdefghij123456"}`)
	redactedJSON := string(RedactJSON(raw))
	if strings.Contains(redactedJSON, "ghp_") {
		t.Fatalf("secret leaked in JSON: %s", redactedJSON)
	}
}

func TestFrameRoundtrip(t *testing.T) {
	f, err := NewFrame(FramePing, "id-1", map[string]string{"ok": "yes"})
	if err != nil {
		t.Fatalf("NewFrame: %v", err)
	}
	b, err := EncodeFrame(f)
	if err != nil {
		t.Fatalf("EncodeFrame: %v", err)
	}
	decoded, err := DecodeFrame(b)
	if err != nil {
		t.Fatalf("DecodeFrame: %v", err)
	}
	if decoded.Type != FramePing || decoded.ID != "id-1" {
		t.Fatalf("unexpected decoded frame: %+v", decoded)
	}
}

func assertJSONRoundtrip[T any](t *testing.T, name string, in T) {
	t.Helper()
	b, err := json.Marshal(in)
	if err != nil {
		t.Fatalf("%s marshal: %v", name, err)
	}
	var out T
	if err := json.Unmarshal(b, &out); err != nil {
		t.Fatalf("%s unmarshal: %v", name, err)
	}
	if !reflect.DeepEqual(in, out) {
		t.Fatalf("%s roundtrip mismatch:\n got: %+v\nwant: %+v", name, out, in)
	}
}

func TestPhase1FrameEncodeDecode(t *testing.T) {
	now := time.Now().UTC().Truncate(time.Millisecond)

	syncPayload := SessionSyncPayload{
		NodeID: "node-1",
		Sessions: []SessionSyncEntry{
			{
				NativeID:    "native-1",
				Engine:      EngineClaudeCode,
				Project:     "proj-a",
				Title:       "Refactor protocol",
				Status:      StatusRunning,
				AccountSlot: 2,
				WorkDir:     "/workspace/proj-a",
				Capabilities: SessionCapabilities{
					Send:       true,
					Stop:       true,
					Approve:    true,
					DiffReview: true,
				},
				UpdatedAt: now,
				RecentEvents: []TranscriptEvent{
					{
						EventID:   "evt-1",
						SessionID: "sess-1",
						Seq:       1,
						Kind:      "user_message",
						Payload:   json.RawMessage(`{"text":"hello"}`),
						EmittedAt: now,
					},
				},
			},
		},
		AGYSlots: []AGYSlotSummary{
			{
				Slot:          1,
				HomeDir:       "/home/user/.agy-1",
				LoggedIn:      true,
				AccountHint:   "user@example.com",
				LastCheckedAt: now,
			},
		},
	}

	turnPayload := TurnDiffPayload{
		TurnID:    "turn-1",
		SessionID: "sess-1",
		CommandID: "cmd-1",
		TurnIndex: 3,
		Status:    "succeeded",
		Summary:   "Updated models",
		Files: []DiffFileStat{
			{Path: "internal/protocol/models.go", Additions: 42, Deletions: 3, Status: "modified"},
		},
		DiffPatch: "@@ -1,1 +1,2 @@\n+added line",
		TokensIn:  1200,
		TokensOut: 350,
		CostUSD:   0.0125,
		Model:     "claude-sonnet-4",
		CreatedAt: now,
	}

	approvalPayload := ApprovalRequestPayload{
		RequestID: "req-1",
		SessionID: "sess-1",
		NodeID:    "node-1",
		ToolName:  "bash",
		Summary:   "Run unit tests",
		Input:     json.RawMessage(`{"command":"go test ./..."}`),
		CreatedAt: now,
	}

	t.Run("FrameSessionSync", func(t *testing.T) {
		f, err := NewFrame(FrameSessionSync, "sync-1", syncPayload)
		if err != nil {
			t.Fatalf("NewFrame: %v", err)
		}
		raw, err := EncodeFrame(f)
		if err != nil {
			t.Fatalf("EncodeFrame: %v", err)
		}
		decoded, err := DecodeFrame(raw)
		if err != nil {
			t.Fatalf("DecodeFrame: %v", err)
		}
		if decoded.Type != FrameSessionSync || decoded.ID != "sync-1" {
			t.Fatalf("unexpected frame header: %+v", decoded)
		}
		got, err := DecodePayload[SessionSyncPayload](decoded)
		if err != nil {
			t.Fatalf("DecodePayload: %v", err)
		}
		if !reflect.DeepEqual(got, syncPayload) {
			t.Fatalf("SessionSyncPayload mismatch:\n got: %+v\nwant: %+v", got, syncPayload)
		}
	})

	t.Run("FrameTurnResult", func(t *testing.T) {
		f, err := NewFrame(FrameTurnResult, "turn-1", turnPayload)
		if err != nil {
			t.Fatalf("NewFrame: %v", err)
		}
		raw, err := EncodeFrame(f)
		if err != nil {
			t.Fatalf("EncodeFrame: %v", err)
		}
		decoded, err := DecodeFrame(raw)
		if err != nil {
			t.Fatalf("DecodeFrame: %v", err)
		}
		if decoded.Type != FrameTurnResult || decoded.ID != "turn-1" {
			t.Fatalf("unexpected frame header: %+v", decoded)
		}
		got, err := DecodePayload[TurnDiffPayload](decoded)
		if err != nil {
			t.Fatalf("DecodePayload: %v", err)
		}
		if !reflect.DeepEqual(got, turnPayload) {
			t.Fatalf("TurnDiffPayload mismatch:\n got: %+v\nwant: %+v", got, turnPayload)
		}
	})

	t.Run("FrameApprovalRequest", func(t *testing.T) {
		f, err := NewFrame(FrameApprovalRequest, "appr-1", approvalPayload)
		if err != nil {
			t.Fatalf("NewFrame: %v", err)
		}
		raw, err := EncodeFrame(f)
		if err != nil {
			t.Fatalf("EncodeFrame: %v", err)
		}
		decoded, err := DecodeFrame(raw)
		if err != nil {
			t.Fatalf("DecodeFrame: %v", err)
		}
		if decoded.Type != FrameApprovalRequest || decoded.ID != "appr-1" {
			t.Fatalf("unexpected frame header: %+v", decoded)
		}
		got, err := DecodePayload[ApprovalRequestPayload](decoded)
		if err != nil {
			t.Fatalf("DecodePayload: %v", err)
		}
		if !reflect.DeepEqual(got, approvalPayload) {
			t.Fatalf("ApprovalRequestPayload mismatch:\n got: %+v\nwant: %+v", got, approvalPayload)
		}
	})
}

func TestPhase1PayloadJSONRoundtrips(t *testing.T) {
	now := time.Now().UTC().Truncate(time.Millisecond)

	assertJSONRoundtrip(t, "SessionStartArgs", SessionStartArgs{
		SessionID:   "sess-start-1",
		Engine:      EngineCodex,
		Project:     "agent-fleet",
		WorkDir:     "/workspace/agent-fleet/selected",
		Prompt:      "Implement protocol types",
		UseWorktree: true,
		AccountSlot: 3,
		Model:       "gpt-5",
		Effort:      "high",
		Mode:        "auto",
	})

	assertJSONRoundtrip(t, "SessionSendArgs", SessionSendArgs{
		SessionID:   "sess-1",
		NativeID:    "nat-1",
		Engine:      EngineAGY,
		Project:     "agent-fleet",
		Text:        "Continue",
		AccountSlot: 2,
		WorkDir:     "/repo/agent-fleet",
	})

	assertJSONRoundtrip(t, "SessionStopArgs", SessionStopArgs{
		SessionID: "sess-1",
		NativeID:  "nat-1",
		Engine:    EngineHermes,
	})

	assertJSONRoundtrip(t, "ApprovalDecisionArgs", ApprovalDecisionArgs{
		SessionID: "sess-1",
		RequestID: "req-42",
		Approved:  true,
		Reason:    "Looks safe",
	})

	assertJSONRoundtrip(t, "SessionSyncEntry", SessionSyncEntry{
		NativeID:     "nat-9",
		Engine:       EngineZCode,
		Project:      "proj-z",
		Title:        "Fix bug",
		Status:       StatusWaitingApproval,
		AccountSlot:  1,
		WorkDir:      "/work/proj-z",
		Capabilities: SessionCapabilities{Send: true, Queue: true, Steer: true, Stop: true, Approve: true, DiffReview: true},
		UpdatedAt:    now,
		RecentEvents: []TranscriptEvent{{EventID: "e1", SessionID: "s1", Seq: 1, Kind: "status", Payload: json.RawMessage(`{"status":"waiting_approval"}`), EmittedAt: now}},
	})

	assertJSONRoundtrip(t, "AGYSlotSummary", AGYSlotSummary{
		Slot:          4,
		HomeDir:       "/home/runner/.agy-4",
		LoggedIn:      false,
		AccountHint:   "slot4@example.org",
		LastCheckedAt: now,
	})

	assertJSONRoundtrip(t, "GHAuthStatus", GHAuthStatus{
		Installed: true,
		LoggedIn:  true,
		Host:      "github.com",
		Username:  "octocat",
		Error:     "",
		CheckedAt: now,
	})

	assertJSONRoundtrip(t, "SessionSyncPayload", SessionSyncPayload{
		NodeID: "node-xyz",
		Sessions: []SessionSyncEntry{
			{NativeID: "n1", Engine: EnginePi, Title: "Pi session", Status: StatusIdle, UpdatedAt: now},
		},
		AGYSlots: []AGYSlotSummary{
			{Slot: 1, LoggedIn: true, LastCheckedAt: now},
		},
	})

	assertJSONRoundtrip(t, "DiffFileStat", DiffFileStat{
		Path:      "main.go",
		Additions: 10,
		Deletions: 2,
		Status:    "modified",
	})

	assertJSONRoundtrip(t, "TurnDiffPayload", TurnDiffPayload{
		TurnID:    "t-100",
		SessionID: "s-100",
		CommandID: "c-100",
		TurnIndex: 1,
		Status:    "succeeded",
		Summary:   "All green",
		Files:     []DiffFileStat{{Path: "a.go", Additions: 5, Deletions: 1, Status: "added"}},
		DiffPatch: "diff --git a/a.go b/a.go",
		TokensIn:  500,
		TokensOut: 250,
		CostUSD:   0.005,
		Model:     "gpt-5",
		CreatedAt: now,
	})

	assertJSONRoundtrip(t, "ApprovalRequestPayload", ApprovalRequestPayload{
		RequestID: "ar-1",
		SessionID: "s-1",
		NodeID:    "n-1",
		ToolName:  "write_file",
		Summary:   "Write config",
		Input:     json.RawMessage(`{"path":"config.yaml"}`),
		CreatedAt: now,
	})

	assertJSONRoundtrip(t, "ReleaseManifest", ReleaseManifest{
		Version:     "v6.1.0",
		Target:      "linux-amd64",
		SHA256:      "deadbeef",
		DownloadURL: "https://example.com/agf-linux-amd64",
		Signature:   "base64sig==",
		SizeBytes:   12345678,
		PublishedAt: now,
	})

	assertJSONRoundtrip(t, "ReadHistoryRequest", ReadHistoryRequest{
		SessionID:   "s-hist",
		NativeID:    "nat-hist",
		Engine:      EngineClaudeCode,
		AccountSlot: 2,
		Project:     "agent-fleet",
		WorkDir:     "/workspace/proj",
		BeforeSeq:   50,
		Limit:       25,
	})

	assertJSONRoundtrip(t, "NodeTelemetry", NodeTelemetry{
		OS:             "linux",
		Arch:           "amd64",
		Hostname:       "builder-1",
		CPUCores:       8,
		MemTotalBytes:  16000000000,
		MemUsedBytes:   4000000000,
		DiskTotalBytes: 100000000000,
		DiskUsedBytes:  25000000000,
		Engines:        map[Engine]bool{EngineClaudeCode: true, EngineCodex: true},
		Projects:       []string{"agent-fleet"},
		AGYSlots: []AGYSlotSummary{
			{Slot: 1, HomeDir: "/home/u/.agy-1", LoggedIn: true, AccountHint: "a@b.com", LastCheckedAt: now},
		},
		GHStatus: &GHAuthStatus{
			Installed: true,
			LoggedIn:  true,
			Host:      "github.com",
			Username:  "fleet-bot",
			CheckedAt: now,
		},
		AgentVersion:  "v6.0.0",
		UptimeSeconds: 3600,
		CollectedAt:   now,
	})
}

func TestPhase1PayloadRedaction(t *testing.T) {
	approval := ApprovalRequestPayload{
		RequestID: "req-sec",
		SessionID: "sess-sec",
		NodeID:    "node-sec",
		ToolName:  "bash",
		Summary:   "curl with Bearer token_secret_value_12345",
		Input: json.RawMessage(`{
			"cmd": "GITHUB_TOKEN=github_pat_1234567890abcdefghij123456 curl -H 'Authorization: Bearer secret_bearer_xyz'",
			"nested": ["OPENAI_API_KEY=sk-proj-1234567890abcdef123456", "-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA\n-----END RSA PRIVATE KEY-----"]
		}`),
		CreatedAt: time.Now().UTC(),
	}

	redactedInput := string(RedactJSON(approval.Input))
	for _, secret := range []string{
		"github_pat_1234567890abcdefghij123456",
		"secret_bearer_xyz",
		"sk-proj-1234567890abcdef123456",
		"MIIEowIBAAKCAQEA",
	} {
		if strings.Contains(redactedInput, secret) {
			t.Fatalf("secret %q leaked in RedactJSON(ApprovalRequestPayload.Input): %s", secret, redactedInput)
		}
	}
	if !strings.Contains(redactedInput, redactedMarker) {
		t.Fatalf("expected redacted marker in output: %s", redactedInput)
	}

	redactedSummary := RedactText(approval.Summary)
	if strings.Contains(redactedSummary, "token_secret_value_12345") {
		t.Fatalf("bearer secret leaked in RedactText: %s", redactedSummary)
	}

	turnDiff := TurnDiffPayload{
		TurnID:    "turn-sec",
		SessionID: "sess-sec",
		Status:    "succeeded",
		DiffPatch: "+AWS_ACCESS_KEY_ID=AKIAIOSFODNN7EXAMPLE\n+SECRET_KEY=super_secret_password_value",
		CreatedAt: time.Now().UTC(),
	}
	redactedPatch := RedactText(turnDiff.DiffPatch)
	for _, secret := range []string{"AKIAIOSFODNN7EXAMPLE", "super_secret_password_value"} {
		if strings.Contains(redactedPatch, secret) {
			t.Fatalf("secret %q leaked in RedactText(TurnDiffPayload.DiffPatch): %s", secret, redactedPatch)
		}
	}

	// Ensure invalid JSON input to RedactJSON still redacts text safely.
	badJSON := json.RawMessage(`{broken "API_KEY=my_very_secret_key_123"`)
	redactedBad := string(RedactJSON(badJSON))
	if strings.Contains(redactedBad, "my_very_secret_key_123") {
		t.Fatalf("secret leaked in malformed JSON redaction: %s", redactedBad)
	}
}

func TestAGYQuotaAndRotationJSONRoundtrips(t *testing.T) {
	now := time.Now().UTC().Truncate(time.Millisecond)

	bucket := AGYQuotaBucket{
		Pct:         75,
		ResetTime:   "2026-12-08T00:00:00Z",
		Description: "Weekly Gemini Pro quota",
	}
	assertJSONRoundtrip(t, "AGYQuotaBucket", bucket)

	quota := AGYSlotQuota{
		Status:   "ok",
		TierID:   "g1-pro-tier",
		TierName: "Google AI Pro",
		GeminiWeekly: &AGYQuotaBucket{
			Pct:         80,
			ResetTime:   "2026-12-10T12:00:00Z",
			Description: "Gemini weekly",
		},
		Gemini5h: &AGYQuotaBucket{
			Pct:         100,
			ResetTime:   "2026-12-07T17:00:00Z",
			Description: "Gemini 5h",
		},
		ClaudeWeekly: &AGYQuotaBucket{
			Pct:         65,
			ResetTime:   "2026-12-10T12:00:00Z",
			Description: "Claude weekly",
		},
		Claude5h: &AGYQuotaBucket{
			Pct:       90,
			ResetTime: "2026-12-07T17:00:00Z",
		},
		Models: map[string][]string{
			"gemini": {"gemini-2.5-pro", "gemini-2.5-flash"},
			"claude": {"claude-sonnet-4"},
		},
		Message:   "quota refreshed",
		UpdatedAt: now,
	}
	assertJSONRoundtrip(t, "AGYSlotQuota", quota)

	slot := AGYSlotSummary{
		Slot:          2,
		HomeDir:       "/home/runner/.agy-2",
		GeminiDir:     "/home/runner/.agy-2/.gemini",
		RotationGroup: "team-alpha",
		LoggedIn:      true,
		AccountHint:   "alpha@example.com",
		Quota:         &quota,
		LastCheckedAt: now,
	}
	assertJSONRoundtrip(t, "AGYSlotSummaryWithQuota", slot)

	assertJSONRoundtrip(t, "SessionStartArgsWithRotationGroup", SessionStartArgs{
		SessionID:     "sess-agy-1",
		Engine:        EngineAGY,
		Project:       "agent-fleet",
		Prompt:        "Check quota",
		AccountSlot:   2,
		RotationGroup: "team-alpha",
		Model:         "gemini-2.5-pro",
	})

	assertJSONRoundtrip(t, "SessionSendArgsWithRotationGroup", SessionSendArgs{
		SessionID:     "sess-agy-1",
		NativeID:      "nat-agy-1",
		Engine:        EngineAGY,
		Project:       "agent-fleet",
		Text:          "Follow up",
		AccountSlot:   2,
		RotationGroup: "team-alpha",
		WorkDir:       "/repo/agent-fleet",
	})

	assertJSONRoundtrip(t, "AGYRefreshQuotaArgsAll", AGYRefreshQuotaArgs{})
	assertJSONRoundtrip(t, "AGYRefreshQuotaArgsSlot", AGYRefreshQuotaArgs{Slot: 3})

	assertJSONRoundtrip(t, "AGYSetGroupArgsSet", AGYSetGroupArgs{Slot: 2, Group: "team-alpha"})
	clearGroup := AGYSetGroupArgs{Slot: 2, Group: ""}
	assertJSONRoundtrip(t, "AGYSetGroupArgsClear", clearGroup)
	clearBytes, err := json.Marshal(clearGroup)
	if err != nil {
		t.Fatalf("marshal AGYSetGroupArgsClear: %v", err)
	}
	if !strings.Contains(string(clearBytes), `"group":""`) {
		t.Fatalf("expected explicit empty group field in JSON, got %s", string(clearBytes))
	}

	assertJSONRoundtrip(t, "NodeTelemetryWithAGYQuota", NodeTelemetry{
		OS:       "linux",
		Arch:     "amd64",
		Hostname: "worker-agy",
		Engines:  map[Engine]bool{EngineAGY: true},
		Projects: []string{"agent-fleet"},
		AGYSlots: []AGYSlotSummary{slot},
	})
}

func TestAGYPayloadRedaction(t *testing.T) {
	quota := AGYSlotQuota{
		Status:  "auth_failed",
		Message: "token refresh failed: Authorization: Bearer agy_oauth_secret_token_999 OPENAI_API_KEY=sk-proj-1234567890abcdef123456",
	}
	redactedMsg := RedactText(quota.Message)
	for _, secret := range []string{"agy_oauth_secret_token_999", "sk-proj-1234567890abcdef123456"} {
		if strings.Contains(redactedMsg, secret) {
			t.Fatalf("secret %q leaked in RedactText(AGYSlotQuota.Message): %s", secret, redactedMsg)
		}
	}

	slot := AGYSlotSummary{
		Slot:          1,
		HomeDir:       "/home/user/.agy-1",
		GeminiDir:     "/home/user/.agy-1/.gemini",
		RotationGroup: "prod",
		LoggedIn:      true,
		Quota:         &quota,
	}
	rawSlot, err := json.Marshal(slot)
	if err != nil {
		t.Fatalf("marshal AGYSlotSummary: %v", err)
	}
	redactedSlot := string(RedactJSON(rawSlot))
	for _, secret := range []string{"agy_oauth_secret_token_999", "sk-proj-1234567890abcdef123456"} {
		if strings.Contains(redactedSlot, secret) {
			t.Fatalf("secret %q leaked in RedactJSON(AGYSlotSummary): %s", secret, redactedSlot)
		}
	}
	if !strings.Contains(redactedSlot, redactedMarker) {
		t.Fatalf("expected redacted marker in AGYSlotSummary JSON: %s", redactedSlot)
	}

	startArgs := SessionStartArgs{
		Engine:        EngineAGY,
		RotationGroup: "prod",
		Prompt:        "Use GITHUB_TOKEN=ghp_1234567890abcdefghij123456 to clone",
	}
	rawStart, err := json.Marshal(startArgs)
	if err != nil {
		t.Fatalf("marshal SessionStartArgs: %v", err)
	}
	redactedStart := string(RedactJSON(rawStart))
	if strings.Contains(redactedStart, "ghp_1234567890abcdefghij123456") {
		t.Fatalf("secret leaked in RedactJSON(SessionStartArgs): %s", redactedStart)
	}
}

func TestV62ProtocolStatusesFramesAndArgs(t *testing.T) {
	now := time.Now().UTC().Truncate(time.Millisecond)

	valid := []SessionStatus{StatusRunning, StatusIdle, StatusWaitingApproval, StatusError, StatusStopped}
	for _, st := range valid {
		if !IsValidSessionStatus(st) {
			t.Fatalf("expected IsValidSessionStatus(%q) == true", st)
		}
		got, ok := NormalizeSessionStatus(st)
		if !ok || got != st {
			t.Fatalf("NormalizeSessionStatus(%q) = (%q, %v), want (%q, true)", st, got, ok, st)
		}
	}

	if got, ok := NormalizeSessionStatus("completed"); !ok || got != StatusIdle {
		t.Fatalf("NormalizeSessionStatus(completed) = (%q, %v), want (%q, true)", got, ok, StatusIdle)
	}

	for _, invalid := range []SessionStatus{"rotating", "queued", "unknown", "", StatusArchived} {
		if IsValidSessionStatus(invalid) {
			t.Fatalf("expected IsValidSessionStatus(%q) == false", invalid)
		}
		if got, ok := NormalizeSessionStatus(invalid); ok || got != "" {
			t.Fatalf("NormalizeSessionStatus(%q) = (%q, %v), want (\"\", false)", invalid, got, ok)
		}
	}

	assertJSONRoundtrip(t, "SessionStartArgsWithStartSeq", SessionStartArgs{
		SessionID:     "s-start",
		Engine:        EngineClaudeCode,
		Project:       "agent-fleet",
		Prompt:        "Go",
		RotationGroup: "grp-a",
		Model:         "claude-sonnet-4",
		Effort:        "high",
		Mode:          "plan",
		StartSeq:      42,
	})

	assertJSONRoundtrip(t, "SessionSendArgsWithMeta", SessionSendArgs{
		SessionID:     "s-send",
		NativeID:      "nat-1",
		Engine:        EngineCodex,
		Project:       "agent-fleet",
		Text:          "Next",
		AccountSlot:   2,
		RotationGroup: "grp-b",
		Model:         "gpt-5",
		Effort:        "medium",
		Mode:          "auto",
		WorkDir:       "/work/repo",
		StartSeq:      100,
	})

	assertJSONRoundtrip(t, "TurnResultPayloadAlias", TurnResultPayload{
		TurnID:      "turn-9",
		SessionID:   "s-1",
		TurnIndex:   2,
		Status:      "completed",
		AccountSlot: 3,
		CreatedAt:   now,
	})

	assertJSONRoundtrip(t, "AGYLoginStartArgs", AGYLoginStartArgs{
		Slot:         2,
		SessionToken: "login-tok-123",
	})
	assertJSONRoundtrip(t, "AGYLoginCancelArgs", AGYLoginCancelArgs{
		Slot:         2,
		SessionToken: "login-tok-123",
	})
	assertJSONRoundtrip(t, "WorkflowCancelStepArgs", WorkflowCancelStepArgs{
		CommandID: "cmd-1",
		JobID:     "job-1",
		StepID:    "step-1",
	})

	loginEv := AGYLoginEventPayload{
		NodeID:       "node-1",
		Slot:         2,
		SessionToken: "login-tok-123",
		Event:        "url",
		URL:          "https://accounts.google.com/o/oauth2/v2/auth",
		Email:        "user@example.com",
		ExpiresIn:    300,
		Message:      "open URL",
		AGYSlots:     []AGYSlotSummary{{Slot: 2, LoggedIn: true, LastCheckedAt: now}},
	}
	f, err := NewFrame(FrameAGYLoginEvent, "agy-login-1", loginEv)
	if err != nil {
		t.Fatalf("NewFrame FrameAGYLoginEvent: %v", err)
	}
	raw, err := EncodeFrame(f)
	if err != nil {
		t.Fatalf("EncodeFrame FrameAGYLoginEvent: %v", err)
	}
	decoded, err := DecodeFrame(raw)
	if err != nil {
		t.Fatalf("DecodeFrame FrameAGYLoginEvent: %v", err)
	}
	if decoded.Type != FrameAGYLoginEvent || decoded.ID != "agy-login-1" {
		t.Fatalf("unexpected decoded frame: %+v", decoded)
	}
	gotEv, err := DecodePayload[AGYLoginEventPayload](decoded)
	if err != nil {
		t.Fatalf("DecodePayload AGYLoginEventPayload: %v", err)
	}
	if !reflect.DeepEqual(gotEv, loginEv) {
		t.Fatalf("AGYLoginEventPayload mismatch:\n got: %+v\nwant: %+v", gotEv, loginEv)
	}
}

func TestWave1ProtocolPayloads(t *testing.T) {
	now := time.Now().UTC().Truncate(time.Millisecond)

	stepLog := WorkflowStepLogPayload{
		JobID:     "job-1",
		StepID:    "step-1",
		StepKey:   "build",
		CommandID: "cmd-1",
		Seq:       42,
		Stream:    "stdout",
		Text:      "building target",
		EmittedAt: now,
	}
	f, err := NewFrame(FrameWorkflowStepLog, "log-1", stepLog)
	if err != nil {
		t.Fatalf("NewFrame FrameWorkflowStepLog: %v", err)
	}
	raw, err := EncodeFrame(f)
	if err != nil {
		t.Fatalf("EncodeFrame FrameWorkflowStepLog: %v", err)
	}
	decoded, err := DecodeFrame(raw)
	if err != nil {
		t.Fatalf("DecodeFrame FrameWorkflowStepLog: %v", err)
	}
	if decoded.Type != FrameWorkflowStepLog || decoded.ID != "log-1" {
		t.Fatalf("unexpected decoded frame: %+v", decoded)
	}
	gotStepLog, err := DecodePayload[WorkflowStepLogPayload](decoded)
	if err != nil {
		t.Fatalf("DecodePayload WorkflowStepLogPayload: %v", err)
	}
	if !reflect.DeepEqual(gotStepLog, stepLog) {
		t.Fatalf("WorkflowStepLogPayload mismatch:\n got: %+v\nwant: %+v", gotStepLog, stepLog)
	}

	assertJSONRoundtrip(t, "ApprovalRequestPayloadExtended", ApprovalRequestPayload{
		RequestID: "req-ext-1",
		SessionID: "sess-1",
		NodeID:    "node-1",
		ToolName:  "bash",
		Tool:      "bash",
		Command:   "rm -rf ./dist",
		Summary:   "Clean dist",
		RiskLevel: "medium",
		Input:     json.RawMessage(`{"command":"rm -rf ./dist"}`),
		Args:      json.RawMessage(`{"dry_run":false}`),
		CreatedAt: now,
	})

	assertJSONRoundtrip(t, "FSListDirRequest", FSListDirRequest{
		Path:         "/workspace",
		IncludeFiles: true,
		Limit:        100,
	})
	assertJSONRoundtrip(t, "FSListDirResponse", FSListDirResponse{
		Path:   "/workspace/repo",
		Parent: "/workspace",
		Roots: []FSRoot{
			{Name: "home", Path: "/home/user", Kind: "home"},
			{Name: "projects", Path: "/workspace", Kind: "projects"},
		},
		Entries: []FSEntry{
			{Name: "cmd", Path: "/workspace/repo/cmd", IsDir: true, Size: 0, ModifiedAt: now},
			{Name: "go.mod", Path: "/workspace/repo/go.mod", IsDir: false, Size: 512, ModifiedAt: now},
		},
		Truncated: true,
	})
	assertJSONRoundtrip(t, "FSSearchFilesRequest", FSSearchFilesRequest{
		WorkDir: "/workspace/repo",
		Query:   "broker",
		Limit:   50,
	})
	assertJSONRoundtrip(t, "FSSearchFilesResponse", FSSearchFilesResponse{
		WorkDir:   "/workspace/repo",
		Files:     []string{"internal/hub/realtime/broker.go", "internal/hub/realtime/broker_test.go"},
		Truncated: false,
	})
}

func TestV64ProtocolTypes(t *testing.T) {
	now := time.Now().UTC().Truncate(time.Millisecond)

	assertJSONRoundtrip(t, "ProjectRoot", ProjectRoot{
		Name: "agent-fleet",
		Path: "/workspace/agent-fleet",
	})

	assertJSONRoundtrip(t, "NodeProjectsUpdateArgs", NodeProjectsUpdateArgs{
		Projects: []ProjectRoot{
			{Name: "agent-fleet", Path: "/workspace/agent-fleet"},
			{Name: "docs", Path: "/workspace/docs"},
		},
	})

	assertJSONRoundtrip(t, "NodeTelemetryWithProjectRoots", NodeTelemetry{
		OS:       "linux",
		Arch:     "amd64",
		Hostname: "worker-1",
		Engines:  map[Engine]bool{EngineClaudeCode: true},
		Projects: []string{"agent-fleet"},
		ProjectRoots: []ProjectRoot{
			{Name: "agent-fleet", Path: "/workspace/agent-fleet"},
		},
		AgentVersion: "v6.4.0",
		CollectedAt:  now,
	})

	assertJSONRoundtrip(t, "SessionSummaryArchived", SessionSummary{
		ID:           "sess-arch-1",
		NodeID:       "node-1",
		Source:       SourceNativeAgent,
		Engine:       EngineCodex,
		Project:      "agent-fleet",
		Title:        "Archived session",
		Status:       StatusIdle,
		Capabilities: SessionCapabilities{Send: true},
		Archived:     true,
		ArchivedAt:   &now,
		UpdatedAt:    now,
	})
}

func TestV65ProtocolTypesAndFrames(t *testing.T) {
	now := time.Now().UTC().Truncate(time.Millisecond)

	if !IsValidSessionStatus(StatusWaitingInput) {
		t.Fatalf("expected IsValidSessionStatus(%q) == true", StatusWaitingInput)
	}
	if got, ok := NormalizeSessionStatus(StatusWaitingInput); !ok || got != StatusWaitingInput {
		t.Fatalf("NormalizeSessionStatus(%q) = (%q, %v), want (%q, true)", StatusWaitingInput, got, ok, StatusWaitingInput)
	}

	questionPayload := QuestionRequestPayload{
		RequestID: "q-1",
		SessionID: "sess-1",
		NodeID:    "node-1",
		TurnID:    "turn-1",
		CommandID: "cmd-1",
		Header:    "Choose target",
		Prompt:    "Which environment should we deploy to?",
		Options: []QuestionOption{
			{ID: "staging", Label: "Staging", Description: "Pre-production validation"},
			{ID: "prod", Label: "Production"},
		},
		MultiSelect:   false,
		AllowFreeform: true,
		TimeoutSec:    120,
		CreatedAt:     now,
	}
	f, err := NewFrame(FrameQuestionRequest, "q-frame-1", questionPayload)
	if err != nil {
		t.Fatalf("NewFrame FrameQuestionRequest: %v", err)
	}
	raw, err := EncodeFrame(f)
	if err != nil {
		t.Fatalf("EncodeFrame FrameQuestionRequest: %v", err)
	}
	decoded, err := DecodeFrame(raw)
	if err != nil {
		t.Fatalf("DecodeFrame FrameQuestionRequest: %v", err)
	}
	if decoded.Type != FrameQuestionRequest || decoded.ID != "q-frame-1" {
		t.Fatalf("unexpected decoded frame header: %+v", decoded)
	}
	gotQuestion, err := DecodePayload[QuestionRequestPayload](decoded)
	if err != nil {
		t.Fatalf("DecodePayload QuestionRequestPayload: %v", err)
	}
	if !reflect.DeepEqual(gotQuestion, questionPayload) {
		t.Fatalf("QuestionRequestPayload mismatch:\n got: %+v\nwant: %+v", gotQuestion, questionPayload)
	}

	assertJSONRoundtrip(t, "QuestionAnswerArgs", QuestionAnswerArgs{
		SessionID:         "sess-1",
		RequestID:         "q-1",
		Answer:            "Staging",
		SelectedOptionIDs: []string{"staging"},
		Dismissed:         false,
	})

	assertJSONRoundtrip(t, "SessionSteerArgs", SessionSteerArgs{
		SessionID: "sess-1",
		CommandID: "cmd-steer-1",
		Text:      "Focus on unit tests first",
		Mode:      "inject",
	})

	assertJSONRoundtrip(t, "NodeTelemetryWithEngineCapabilities", NodeTelemetry{
		OS:       "linux",
		Arch:     "amd64",
		Hostname: "worker-v65",
		Engines:  map[Engine]bool{EngineCodex: true, EngineClaudeCode: true},
		EngineCapabilities: map[Engine]EngineCapabilityEntry{
			EngineCodex: {
				Engine:    EngineCodex,
				Installed: true,
				Version:   "0.98.0",
				Protocol:  "app-server",
				Capabilities: map[string]CapabilityEvidence{
					"steer": {Status: CapSupported, Source: "app-server:steer"},
					"plan":  {Status: CapPartial, Source: "transcript", Reason: "best-effort plan extraction"},
					"voice": {Status: CapUnsupported, Source: "probe"},
					"mcp":   {Status: CapUnknown, Source: "unprobed"},
				},
				CheckedAt: now,
			},
		},
		Projects:     []string{"agent-fleet"},
		AgentVersion: "v6.5.0",
		CollectedAt:  now,
	})

	assertJSONRoundtrip(t, "SessionSyncEntryV65", SessionSyncEntry{
		NativeID:       "nat-v65",
		Engine:         EngineClaudeCode,
		Project:        "agent-fleet",
		Title:          "v6.5 timeline",
		Status:         StatusWaitingInput,
		AccountSlot:    1,
		Model:          "claude-sonnet-4",
		Mode:           "plan",
		CaptureQuality: "native",
		WorkDir:        "/workspace/agent-fleet",
		Capabilities: SessionCapabilities{
			Send:            true,
			Steer:           true,
			Question:        true,
			Plan:            true,
			BackgroundTasks: true,
		},
		UpdatedAt: now,
	})

	assertJSONRoundtrip(t, "TurnDiffPayloadV65", TurnDiffPayload{
		TurnID:       "turn-v65",
		NativeTurnID: "nat-turn-1",
		SessionID:    "sess-1",
		CommandID:    "cmd-1",
		TurnIndex:    4,
		Status:       "succeeded",
		CaptureState: "complete",
		Summary:      "Implemented timeline schema",
		Files:        []DiffFileStat{{Path: "models.go", Additions: 20, Deletions: 2, Status: "modified"}},
		TokensIn:     900,
		TokensOut:    300,
		CostUSD:      0.01,
		Model:        "claude-sonnet-4",
		AccountSlot:  1,
		Plan: []TurnPlanItem{
			{ID: "p1", Label: "Update schema", Status: "completed"},
			{ID: "p2", Label: "Run tests", Status: "in_progress"},
		},
		TestSummary: &TurnTestSummary{
			Command: "go test ./...",
			Passed:  18,
			Failed:  0,
			Skipped: 1,
			Status:  "passed",
		},
		Subagents: []TurnSubagentItem{
			{ID: "sub-1", Name: "schema-engineer", Role: "backend", Status: "completed", Summary: "Added v6 migration"},
		},
		CreatedAt: now,
	})
}
