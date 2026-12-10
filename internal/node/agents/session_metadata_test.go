package agents

import (
	"encoding/json"
	"github.com/dengyie/agent-fleet/internal/protocol"
	"os"
	"path/filepath"
	"testing"
	"time"
)

func TestNativeMetadataOnlyExplicitValuesAndBoundedQuality(t *testing.T) {
	for _, engine := range []string{"claude", "codex", "hermes", "zcode", "agy"} {
		t.Run(engine, func(t *testing.T) {
			path := filepath.Join(t.TempDir(), "native.jsonl")
			obj := map[string]any{"session_id": "native", "sessionId": "native", "type": "user", "message": map[string]any{"content": "native question"}, "role": "user", "text": "native question", "client_version": "1.2.3", "model": "observed-model", "mode": "plan", "effort": "high", "rotation_group": "pinned", "started_at": "2026-12-09T01:00:00Z", "ended_at": "2026-12-09T01:05:00Z"}
			if engine == "codex" {
				obj["type"] = "session_meta"
				obj["payload"] = map[string]any{"id": "native", "model": "observed-model"}
				obj["summary"] = "Native title"
			}
			raw, _ := json.Marshal(obj)
			raw = append(raw, '\n')
			if engine == "codex" {
				raw = append(raw, []byte("{\"type\":\"event_msg\",\"payload\":{\"type\":\"user_message\",\"message\":\"native question\"}}\n")...)
			}
			if err := os.WriteFile(path, raw, 0600); err != nil {
				t.Fatal(err)
			}
			var entry protocol.SessionSyncEntry
			var ok bool
			switch engine {
			case "claude":
				entry, ok = parseClaudeSessionFile(path, nil)
			case "codex":
				entry, ok = parseCodexSessionFile(path, nil)
			case "hermes":
				entry, ok = parseHermesSessionFile(path, nil)
			case "zcode":
				entry, ok = parseZCodeRolloutFile(path, nil)
			case "agy":
				entry, ok = parseAGYJSONLSummary(path, 2, nil)
			}
			if !ok || entry.ClientVersion != "1.2.3" || entry.StartedAt == nil || entry.EndedAt == nil || entry.Effort != "high" || entry.RotationGroup != "pinned" || entry.CaptureQuality != "bounded_recent" || entry.Evidence.StartedAt != "native_metadata" {
				t.Fatalf("metadata lost: %+v ok=%v", entry, ok)
			}
		})
	}
	var m parsedSessionMeta
	observeNativeMetadata(&m, map[string]any{"timestamp": "2026-12-09T01:00:00Z", "version": "arbitrary event version"})
	if m.startedAt != nil || m.endedAt != nil || m.clientVersion != "" {
		t.Fatalf("inferred native lifecycle/version: %+v", m)
	}
	e := m.observationEvidence()
	if e.Model != "unknown" || e.StartedAt != "unknown" {
		t.Fatalf("missing evidence inferred: %+v", e)
	}
}

func TestObservationSyncFingerprintAndClone(t *testing.T) {
	started := time.Now().UTC()
	entry := protocol.SessionSyncEntry{NativeID: "native", StartedAt: &started}
	before := fingerprintSyncState("node", []protocol.SessionSyncEntry{entry}, nil)
	cloned := cloneSyncEntry(entry)
	*cloned.StartedAt = cloned.StartedAt.Add(time.Hour)
	if !entry.StartedAt.Equal(started) {
		t.Fatal("cached metadata timestamp mutated by clone")
	}
	entry.ClientVersion = "observed-version"
	if before == fingerprintSyncState("node", []protocol.SessionSyncEntry{entry}, nil) {
		t.Fatal("metadata-only change not synced")
	}
}
