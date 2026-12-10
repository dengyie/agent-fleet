package agents

import "github.com/dengyie/agent-fleet/internal/protocol"

// Only explicit native metadata is observed. First-event timestamps and engine
// names are deliberately not treated as native start time or client version.
func observeNativeMetadata(out *parsedSessionMeta, obj map[string]any) {
	if version := extractString(obj, "client_version", "cli_version"); version != "" && len(version) <= 160 {
		out.clientVersion = protocol.RedactText(version)
	}
	if value := parseTimestampAny(obj["started_at"]); !value.IsZero() {
		out.startedAt = &value
	}
	if value := parseTimestampAny(obj["ended_at"]); !value.IsZero() {
		out.endedAt = &value
	}
	if effort := extractString(obj, "effort", "reasoning_effort"); effort != "" {
		out.effort = effort
	}
	if group := extractString(obj, "rotation_group"); group != "" {
		out.rotationGroup = group
	}
}

func (m parsedSessionMeta) observationEvidence() protocol.SessionMetadataEvidence {
	e := protocol.SessionMetadataEvidence{UpdatedAt: "hub_observed"}
	if m.title != "" {
		e.Title = "native_transcript"
	}
	if m.workDir != "" {
		e.Project = "hub_observed"
	}
	if m.model != "" {
		e.Model = "native_transcript"
	}
	if m.mode != "" {
		e.Mode = "native_metadata"
	}
	if m.effort != "" {
		e.Effort = "native_metadata"
	}
	if m.rotationGroup != "" {
		e.RotationGroup = "native_metadata"
	}
	if m.clientVersion != "" {
		e.ClientVersion = "native_metadata"
	}
	if m.startedAt != nil {
		e.StartedAt = "native_metadata"
	}
	if m.endedAt != nil {
		e.EndedAt = "native_metadata"
	}
	return protocol.NormalizeSessionMetadataEvidence(e)
}

func observedModelEvidence(model string) string {
	if model != "" {
		return "native_metadata"
	}
	return "unknown"
}
