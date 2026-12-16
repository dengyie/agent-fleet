package api

import (
	"encoding/json"
	"strings"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

// Keep the redaction-shaped fixture split in source so secret scanners do not
// mistake a test marker for a credential. Runtime behavior still receives the
// same provider-shaped value and exercises the production redactor.
const credentialFixtureMarker = "sk-" + "proj-abcdefghijklmnopqr"

func TestSessionDTOIsAllowlistedAndPathFree(t *testing.T) {
	sess := store.SessionRecord{
		ID: "session-1", NodeID: "node-1", Source: protocol.SourceNativeAgent,
		Engine: protocol.EngineClaudeCode, Project: "/Users/alice/private-project",
		NativeID: "native-session-1", WorkDir: "/Users/alice/private-project",
		RotationGroup: "personal-slot", Title: "Open private project", Status: protocol.StatusIdle,
		Capabilities: protocol.SessionCapabilities{Send: true}, CreatedAt: time.Now().UTC(), UpdatedAt: time.Now().UTC(),
	}
	encoded, err := json.Marshal(toSessionDTO(sess))
	if err != nil {
		t.Fatalf("marshal SessionDTO: %v", err)
	}
	for _, marker := range []string{"/Users/alice/private-project", `"work_dir"`} {
		if strings.Contains(string(encoded), marker) {
			t.Fatalf("SessionDTO leaked %q: %s", marker, encoded)
		}
	}
	var dto SessionDTO
	if err := json.Unmarshal(encoded, &dto); err != nil {
		t.Fatalf("unmarshal SessionDTO: %v", err)
	}
	if dto.Project != "private-project" || dto.RotationGroup != "personal-slot" || !dto.FileSearchAvailable {
		t.Fatalf("unexpected safe session projection: %+v", dto)
	}
	if dto.ClientVersion != nil || dto.StartedAt != nil || dto.DurationSeconds != nil || dto.CaptureQuality != "unknown" {
		t.Fatalf("unobserved metadata was inferred: %+v", dto)
	}
}

func TestSessionDTOOmitsWorkDirAliasWhenFileSearchIsUnavailable(t *testing.T) {
	dto := toSessionDTO(store.SessionRecord{ID: "offline-session", Project: "/Users/alice/private-project", WorkDir: "/Users/alice/private-project"})
	if dto.FileSearchAvailable || dto.Project != "private-project" {
		t.Fatalf("unavailable file search produced unexpected DTO: %+v", dto)
	}
	raw, err := json.Marshal(dto)
	if err != nil {
		t.Fatalf("marshal SessionDTO: %v", err)
	}
	if strings.Contains(string(raw), `"work_dir"`) {
		t.Fatalf("retired work_dir alias emitted: %s", raw)
	}
}

func TestSessionDTOOmitsRetiredWorkDirAndPreservesFileSearchCapability(t *testing.T) {
	sess := store.SessionRecord{
		ID: "session-file-search", NodeID: "node-1",
		WorkDir: "/Users/alice/private-project", Status: protocol.StatusIdle,
		CreatedAt: time.Now().UTC(), UpdatedAt: time.Now().UTC(),
	}
	dto := toSessionDTO(sess)
	if !dto.FileSearchAvailable {
		t.Fatal("file search capability unexpectedly disabled")
	}
	if dto.Project != "private-project" {
		t.Fatalf("project=%q, want private-project", dto.Project)
	}
	raw, err := json.Marshal(dto)
	if err != nil {
		t.Fatalf("marshal SessionDTO: %v", err)
	}
	if strings.Contains(string(raw), sess.WorkDir) || strings.Contains(string(raw), `"work_dir"`) {
		t.Fatalf("SessionDTO emitted retired work_dir or leaked node path: %s", raw)
	}
	if !strings.Contains(string(raw), `"file_search_available":true`) || !strings.Contains(string(raw), `"project":"private-project"`) {
		t.Fatalf("SessionDTO missing expected capability or project fields: %s", raw)
	}
}

func TestNodePathProjectionIsIndependentOfHubOS(t *testing.T) {
	for _, tt := range []struct{ value, label string }{
		{"/Users/alice/private-project", "private-project"},
		{`C:\Users\alice\private-project`, "private-project"},
		{`C:/Users/alice/private-project`, "private-project"},
		{`\\server\share\private-project`, "private-project"},
		{"//server/share/private-project", "private-project"},
	} {
		t.Run(tt.value, func(t *testing.T) {
			if got := publicProjectLabel(tt.value); got != tt.label {
				t.Fatalf("project label=%q want=%q", got, tt.label)
			}
			if got := publicIdentifier(tt.value); got != "" {
				t.Fatalf("node path exposed as native identity: %q", got)
			}
			if got := sanitizePublicText("read "+tt.value, ""); got != "read "+localPathRedacted {
				t.Fatalf("node path exposed in transcript text: %q", got)
			}
		})
	}
}

func TestTranscriptProjectionRedactsPathsCredentialsAndBoundsPayload(t *testing.T) {
	sess := store.SessionRecord{ID: "session-1", WorkDir: "/Users/alice/project"}
	event := protocol.TranscriptEvent{
		EventID: "event-1", SessionID: sess.ID, Seq: 1, Kind: "assistant_message",
		Payload:   json.RawMessage(`{"text":"read /Users/alice/project/src/main.go; denied \"/Users/alice/Other Project/private.md\" and /etc/passwd with ` + credentialFixtureMarker + `","stderr":"private stderr"}`),
		EmittedAt: time.Now().UTC(),
	}
	clean, keep := sanitizeTranscriptEvent(sess, event)
	if !keep {
		t.Fatal("safe assistant event was rejected")
	}
	if len(clean.Payload) > maxPublicTranscriptPayloadBytes {
		t.Fatalf("payload exceeded byte cap: %d", len(clean.Payload))
	}
	for _, marker := range []string{"/Users/alice", "/etc/passwd", credentialFixtureMarker, "private stderr"} {
		if strings.Contains(string(clean.Payload), marker) {
			t.Errorf("transcript projection leaked %q: %s", marker, clean.Payload)
		}
	}
	if !strings.Contains(string(clean.Payload), "src/main.go") || !strings.Contains(string(clean.Payload), localPathRedacted) {
		t.Fatalf("transcript projection lost relative path or redaction: %s", clean.Payload)
	}

	largeText, _ := json.Marshal(map[string]string{"text": strings.Repeat(`"`, 90*1024)})
	large := protocol.TranscriptEvent{
		EventID: "large-event", SessionID: sess.ID, Seq: 2, Kind: "assistant_delta",
		Payload:   largeText,
		EmittedAt: time.Now().UTC(),
	}
	bounded, keep := sanitizeTranscriptEvent(sess, large)
	if !keep {
		t.Fatal("oversized text event was dropped instead of truncated")
	}
	if len(bounded.Payload) > maxPublicTranscriptPayloadBytes || !strings.Contains(string(bounded.Payload), `"truncated":true`) || !strings.Contains(string(bounded.Payload), `"omitted_bytes":`) {
		t.Fatalf("oversized event did not carry bounded truncation metadata: size=%d payload_prefix=%q", len(bounded.Payload), string(bounded.Payload[:min(len(bounded.Payload), 256)]))
	}
}

func TestTranscriptProjectionRedactsEventIdentity(t *testing.T) {
	sess := store.SessionRecord{ID: "session-1", WorkDir: "/Users/alice/project"}
	event := protocol.TranscriptEvent{
		EventID:   "source:/Users/alice/project/private/event " + credentialFixtureMarker,
		SessionID: sess.ID,
		Kind:      "assistant_message",
		Payload:   json.RawMessage(`{"text":"safe"}`),
	}
	clean, keep := sanitizeTranscriptEvent(sess, event)
	if !keep {
		t.Fatal("safe event with sensitive source identity was rejected")
	}
	for _, marker := range []string{"/Users/alice", credentialFixtureMarker} {
		if strings.Contains(clean.EventID, marker) {
			t.Errorf("event identity leaked %q: %q", marker, clean.EventID)
		}
	}
}

func TestPublicTurnResultBoundsEncodedPayloadWithEscapedControlBytes(t *testing.T) {
	sess := store.SessionRecord{ID: "session-bounded-turn", WorkDir: "/Users/alice/project"}
	rec := store.TurnResultRecord{
		ID:        "turn-bounded-payload",
		SessionID: sess.ID,
		Status:    "completed",
		Summary:   "safe summary",
		// JSON expands each control byte to six encoded bytes. Bounding only
		// the source string length does not bound the public JSON event size.
		DiffPatch: strings.Repeat("\x00", 24*1024),
		CreatedAt: time.Now().UTC(),
	}
	encoded, err := json.Marshal(publicTurnResult(sess, rec))
	if err != nil {
		t.Fatalf("marshal projected turn result: %v", err)
	}
	if len(encoded) > maxPublicTranscriptPayloadBytes {
		t.Fatalf("encoded turn result exceeded %d bytes: %d", maxPublicTranscriptPayloadBytes, len(encoded))
	}
}

func TestCommandOutputProjectionFiltersCredentialFieldsAndBoundsBeforeDecode(t *testing.T) {
	output := json.RawMessage(`{"api_token":"plain-secret-value","refresh_token":"refresh-secret","nested":{"oauth_access_token":"oauth-secret","tokens_in":12,"summary":"safe"},"native_db_path":"/Users/alice/private.db"}`)
	projected := sanitizePublicCommandOutput(output, "")
	encoded, err := json.Marshal(projected)
	if err != nil {
		t.Fatalf("marshal projected command output: %v", err)
	}
	for _, marker := range []string{"plain-secret-value", "refresh-secret", "oauth-secret", "private.db", `"api_token"`, `"refresh_token"`, `"oauth_access_token"`} {
		if strings.Contains(string(encoded), marker) {
			t.Errorf("command output leaked %q: %s", marker, encoded)
		}
	}
	if !strings.Contains(string(encoded), `"tokens_in":12`) || !strings.Contains(string(encoded), `"summary":"safe"`) {
		t.Fatalf("safe usage/result fields were removed: %s", encoded)
	}

	large := json.RawMessage(`{"summary":"` + strings.Repeat("x", 32*1024*1024) + `"}`)
	largeResult, ok := sanitizePublicCommandOutput(large, "").(map[string]any)
	if !ok || largeResult["truncated"] != true || largeResult["omitted_bytes"] != len(large)-maxPublicCommandOutputBytes {
		t.Fatalf("oversized command output was not bounded before decoding: %#v", largeResult)
	}
	sseResult, ok := sanitizeSSECommandOutput(large, "").(string)
	if !ok || len(sseResult) > 256 || !strings.Contains(sseResult, "truncated") {
		t.Fatalf("oversized SSE command output was not represented by a bounded marker: %T %q", sseResult, sseResult)
	}
}

func TestObservedSessionDTOComputesDurationAndRedactsMetadata(t *testing.T) {
	start := time.Date(2026, 12, 9, 1, 0, 0, 0, time.UTC)
	end := start.Add(5 * time.Minute)
	dto := toSessionDTO(store.SessionRecord{ID: "s", WorkDir: "/Users/alice/project", ClientVersion: "cli-1.2 /Users/alice/private " + credentialFixtureMarker, StartedAt: &start, EndedAt: &end, CaptureQuality: "bounded_recent", Evidence: protocol.SessionMetadataEvidence{ClientVersion: "native_metadata", StartedAt: "native_metadata", EndedAt: "native_metadata", Model: "/Users/alice/private"}})
	if dto.DurationSeconds == nil || *dto.DurationSeconds != 300 || dto.Evidence.Duration != "computed_from_observed_timestamps" || dto.Evidence.Model != "unknown" || dto.CaptureQuality != "bounded_recent" {
		t.Fatalf("observed DTO=%+v", dto)
	}
	raw, _ := json.Marshal(dto)
	for _, marker := range []string{"/Users/alice", credentialFixtureMarker} {
		if strings.Contains(string(raw), marker) {
			t.Fatalf("metadata leaked %q: %s", marker, raw)
		}
	}
}

func TestRunningSessionDTODurationRequiresObservedStart(t *testing.T) {
	now := time.Now().UTC()
	start := now.Add(-5 * time.Minute)
	future := now.Add(time.Hour)
	for _, tt := range []struct {
		name   string
		status protocol.SessionStatus
		start  *time.Time
		want   bool
	}{
		{"running", protocol.StatusRunning, &start, true},
		{"unobserved", protocol.StatusRunning, nil, false},
		{"future", protocol.StatusRunning, &future, false},
		{"idle-without-end", protocol.StatusIdle, &start, false},
		{"stopped-without-end", protocol.StatusStopped, &start, false},
	} {
		t.Run(tt.name, func(t *testing.T) {
			dto := toSessionDTO(store.SessionRecord{ID: "s", Status: tt.status, StartedAt: tt.start, CreatedAt: start})
			if !tt.want {
				if dto.DurationSeconds != nil {
					t.Fatalf("unobserved duration inferred: %+v", dto)
				}
				return
			}
			max := int64(time.Since(start).Seconds())
			if dto.DurationSeconds == nil || *dto.DurationSeconds < 300 || *dto.DurationSeconds > max || dto.Evidence.Duration != "computed_from_observed_timestamps" || dto.EndedAt != nil {
				t.Fatalf("running observed duration missing or inaccurate: %+v", dto)
			}
		})
	}
}

func TestTranscriptProjectionPreservesStructuredToolAndTimelineFields(t *testing.T) {
	sess := store.SessionRecord{ID: "s", WorkDir: "/Users/alice/project"}
	cases := []struct{ kind, body, want string }{
		{"tool_call", `{"call_id":"c","tool_name":"read","arguments":{"path":"/Users/alice/project/main.go","api_key":"private-key","nested":[{"text":"safe","token":"private-token"}]}}`, "main.go"},
		{"tool_result", `{"call_id":"c","result":{"output":"safe output","stderr":"private stderr","files":["/Users/alice/other"]}}`, "safe output"},
		{"plan_update", `{"entries":[{"content":"ship change","status":"in_progress"}],"raw_argv":"private argv"}`, "ship change"},
		{"reasoning_delta", `{"text":"observed reasoning"}`, "observed reasoning"},
		{"tool_update", `{"call_id":"c","arguments":{"file":"README.md"},"status":"in_progress"}`, "README.md"},
		{"usage", `{"input_tokens":42,"output_tokens":24,"cost_usd":0.1,"raw_argv":"private argv"}`, "42"},
	}
	for _, tt := range cases {
		t.Run(tt.kind, func(t *testing.T) {
			clean, ok := sanitizeTranscriptEvent(sess, protocol.TranscriptEvent{SessionID: "s", Kind: tt.kind, Payload: json.RawMessage(tt.body)})
			if !ok || !strings.Contains(string(clean.Payload), tt.want) {
				t.Fatalf("lost structured event %s: keep=%v payload=%s", tt.kind, ok, clean.Payload)
			}
			for _, marker := range []string{"/Users/alice", "private-key", "private-token", "private stderr", "private argv"} {
				if strings.Contains(string(clean.Payload), marker) {
					t.Fatalf("event leaked %q: %s", marker, clean.Payload)
				}
			}
		})
	}
}

func TestTranscriptProjectionBoundsCombinedStructuredFieldsWithoutDroppingEvent(t *testing.T) {
	raw, _ := json.Marshal(map[string]any{"plan": map[string]string{"content": strings.Repeat("a", 40000)}, "entries": []any{map[string]string{"content": strings.Repeat("b", 40000)}}})
	event, keep := sanitizeTranscriptEvent(store.SessionRecord{ID: "s"}, protocol.TranscriptEvent{SessionID: "s", Kind: "plan_update", Payload: raw})
	if !keep || len(event.Payload) > maxPublicTranscriptPayloadBytes || !strings.Contains(string(event.Payload), `"truncated":true`) {
		t.Fatalf("combined structured event dropped or unbounded: keep=%v bytes=%d", keep, len(event.Payload))
	}
}
