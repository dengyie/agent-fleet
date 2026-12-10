package api

import (
	"encoding/json"
	"path"
	"path/filepath"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

const maxPublicTranscriptPayloadBytes = 64 * 1024
const localPathRedacted = "[local path redacted]"

type SessionFieldEvidence = protocol.SessionMetadataEvidence

// SessionDTO is the allowlisted browser representation of a session. It intentionally
// does not embed store.SessionRecord, which contains node-local paths and routing data.
type SessionDTO struct {
	ID                  string                       `json:"id"`
	NodeID              string                       `json:"node_id,omitempty"`
	Source              protocol.SessionSource       `json:"source"`
	Engine              protocol.Engine              `json:"engine"`
	Project             string                       `json:"project,omitempty"`
	NativeID            string                       `json:"native_id,omitempty"`
	Title               string                       `json:"title"`
	Status              protocol.SessionStatus       `json:"status"`
	Model               string                       `json:"model,omitempty"`
	Mode                string                       `json:"mode,omitempty"`
	Effort              string                       `json:"effort,omitempty"`
	AccountSlot         int                          `json:"account_slot,omitempty"`
	RotationGroup       string                       `json:"rotation_group,omitempty"`
	Capabilities        protocol.SessionCapabilities `json:"capabilities"`
	FileSearchAvailable bool                         `json:"file_search_available"`
	// WorkDir is a deprecated, path-free display alias retained while older
	// browser clients still use its presence to enable server-mediated file
	// search. It is never a filesystem argument and never contains a node path.
	WorkDir         string               `json:"work_dir,omitempty"`
	ClientVersion   *string              `json:"client_version"`
	StartedAt       *time.Time           `json:"started_at"`
	EndedAt         *time.Time           `json:"ended_at"`
	DurationSeconds *int64               `json:"duration_seconds"`
	CaptureQuality  string               `json:"capture_quality"`
	CreatedAt       time.Time            `json:"created_at"`
	UpdatedAt       time.Time            `json:"updated_at"`
	LastSeq         int64                `json:"last_seq"`
	UseWorktree     bool                 `json:"use_worktree,omitempty"`
	Archived        bool                 `json:"archived,omitempty"`
	ArchivedAt      *time.Time           `json:"archived_at,omitempty"`
	Evidence        SessionFieldEvidence `json:"evidence"`
}

func toSessionDTO(sess store.SessionRecord) SessionDTO {
	dto := SessionDTO{
		ID:                  sess.ID,
		NodeID:              sess.NodeID,
		Source:              sess.Source,
		Engine:              sess.Engine,
		Project:             publicProjectLabel(sess.Project),
		NativeID:            publicIdentifier(sess.NativeID),
		Title:               sanitizePublicText(sess.Title, sess.WorkDir),
		Status:              sess.Status,
		Model:               sanitizePublicText(sess.Model, sess.WorkDir),
		Mode:                sanitizePublicText(sess.Mode, sess.WorkDir),
		Effort:              sanitizePublicText(sess.Effort, sess.WorkDir),
		AccountSlot:         sess.AccountSlot,
		RotationGroup:       sanitizePublicText(sess.RotationGroup, sess.WorkDir),
		Capabilities:        sess.Capabilities,
		FileSearchAvailable: strings.TrimSpace(sess.NodeID) != "" && strings.TrimSpace(sess.WorkDir) != "",
		ClientVersion:       nil,
		StartedAt:           nil,
		EndedAt:             nil,
		DurationSeconds:     nil,
		CaptureQuality:      "unknown",
		CreatedAt:           sess.CreatedAt,
		UpdatedAt:           sess.UpdatedAt,
		LastSeq:             sess.LastSeq,
		UseWorktree:         sess.UseWorktree,
		Archived:            sess.Archived,
		ArchivedAt:          sess.ArchivedAt,
		Evidence: SessionFieldEvidence{
			Title:         "unknown",
			Project:       "unknown",
			Model:         evidenceForValue(sess.Model),
			Mode:          evidenceForValue(sess.Mode),
			Effort:        evidenceForValue(sess.Effort),
			ClientVersion: "unsupported",
			StartedAt:     "unsupported",
			EndedAt:       "unsupported",
			Duration:      "unknown",
			Capabilities:  "unknown",
			UpdatedAt:     "hub_observed",
		},
	}
	if dto.FileSearchAvailable {
		dto.WorkDir = publicProjectLabel(sess.Project)
		if dto.WorkDir == "" {
			dto.WorkDir = publicProjectLabel(sess.WorkDir)
		}
		if dto.WorkDir == "" {
			dto.WorkDir = "local project"
		}
	}
	dto.Evidence = protocol.NormalizeSessionMetadataEvidence(sess.Evidence)
	dto.Evidence.UpdatedAt = "hub_observed"
	dto.CaptureQuality = sess.CaptureQuality
	if dto.CaptureQuality == "" {
		dto.CaptureQuality = "unknown"
	}
	if value := sanitizePublicText(sess.ClientVersion, sess.WorkDir); value != "" && value != localPathRedacted {
		dto.ClientVersion = &value
	}
	dto.StartedAt, dto.EndedAt = sess.StartedAt, sess.EndedAt
	durationEnd := sess.EndedAt
	if durationEnd == nil && sess.Status == protocol.StatusRunning {
		now := time.Now().UTC()
		durationEnd = &now
	}
	if sess.StartedAt != nil && durationEnd != nil && !durationEnd.Before(*sess.StartedAt) {
		duration := int64(durationEnd.Sub(*sess.StartedAt).Seconds())
		dto.DurationSeconds = &duration
		dto.Evidence.Duration = "computed_from_observed_timestamps"
	}
	return dto
}

func evidenceForValue(value string) string {
	if strings.TrimSpace(value) == "" {
		return "unknown"
	}
	return "unknown"
}

func publicProjectLabel(project string) string {
	project = strings.TrimSpace(project)
	if project == "" {
		return ""
	}
	if !isNodeAbsolutePath(project) {
		return sanitizePublicText(project, "")
	}
	clean := strings.TrimRight(strings.ReplaceAll(project, "\\", "/"), "/")
	label := path.Base(clean)
	if label == "." || label == "/" || label == "" {
		return "local project"
	}
	return sanitizePublicText(label, "")
}

func publicIdentifier(value string) string {
	value = strings.TrimSpace(value)
	if isNodeAbsolutePath(value) {
		return ""
	}
	return protocol.RedactText(value)
}

func sanitizeTranscriptEvent(sess store.SessionRecord, event protocol.TranscriptEvent) (protocol.TranscriptEvent, bool) {
	if event.SessionID != sess.ID {
		return protocol.TranscriptEvent{}, false
	}
	event.EventID = truncatePublicUTF8(sanitizePublicText(event.EventID, sess.WorkDir), 512)
	var input map[string]any
	if len(event.Payload) > 0 && json.Unmarshal(event.Payload, &input) != nil {
		return protocol.TranscriptEvent{}, false
	}
	if input == nil {
		input = map[string]any{}
	}
	allowed := transcriptPayloadFields(event.Kind)
	if len(allowed) == 0 {
		return protocol.TranscriptEvent{}, false
	}
	payload := make(map[string]any, len(allowed)+2)
	truncated := false
	omitted := 0
	for _, key := range allowed {
		value, ok := input[key]
		if !ok {
			continue
		}
		switch v := value.(type) {
		case string:
			clean := sanitizePublicText(v, sess.WorkDir)
			maxBytes := 512
			if key == "text" || key == "arguments" || key == "result" || key == "message" {
				maxBytes = maxPublicTranscriptPayloadBytes - 512
			}
			if len(clean) > maxBytes {
				omitted += len(clean) - maxBytes
				clean = truncatePublicUTF8(clean, maxBytes)
				truncated = true
			}
			payload[key] = clean
		case map[string]any, []any:
			budget := 1024
			clean, changed := sanitizeTranscriptStructured(value, sess.WorkDir, 0, &budget)
			encoded, err := json.Marshal(clean)
			if err != nil {
				continue
			}
			if len(encoded) > maxPublicTranscriptPayloadBytes-1024 {
				payload[key] = truncatePublicUTF8(string(encoded), maxPublicTranscriptPayloadBytes-1024)
				truncated = true
				omitted += len(encoded) - (maxPublicTranscriptPayloadBytes - 1024)
			} else {
				payload[key] = clean
			}
			truncated = truncated || changed
		case bool:
			if key == "is_complete" || key == "truncated" {
				payload[key] = v
			}
		case float64:
			if v >= 0 {
				if key == "omitted_bytes" {
					payload[key] = min(v, float64(maxPublicTranscriptPayloadBytes))
				} else {
					payload[key] = v
				}
			}
		}
	}
	if truncated {
		payload["truncated"] = true
		payload["omitted_bytes"] = min(omitted, maxPublicTranscriptPayloadBytes)
	}
	var cleanBytes []byte
	for attempts := 0; attempts < 8; attempts++ {
		var err error
		cleanBytes, err = json.Marshal(payload)
		if err != nil {
			return protocol.TranscriptEvent{}, false
		}
		if len(cleanBytes) <= maxPublicTranscriptPayloadBytes {
			event.Payload = cleanBytes
			return event, true
		}
		key := largestTranscriptContentField(payload)
		if key == "" {
			return protocol.TranscriptEvent{}, false
		}
		current, ok := payload[key].(string)
		if !ok {
			encoded, err := json.Marshal(payload[key])
			if err != nil {
				return protocol.TranscriptEvent{}, false
			}
			current = string(encoded)
		}
		excess := len(cleanBytes) - maxPublicTranscriptPayloadBytes + 512
		newLength := len(current) - excess
		if newLength < 0 {
			newLength = 0
		}
		omitted += len(current) - newLength
		payload[key] = truncatePublicUTF8(current, newLength)
		truncated = true
		payload["truncated"] = true
		payload["omitted_bytes"] = min(omitted, maxPublicTranscriptPayloadBytes)
	}
	return protocol.TranscriptEvent{}, false
}

func largestTranscriptContentField(payload map[string]any) string {
	largestKey := ""
	largestLength := 0
	for _, key := range []string{"text", "arguments", "result", "message", "entries", "plan", "items", "tasks", "content"} {
		value, present := payload[key]
		if !present {
			continue
		}
		length := 0
		if text, ok := value.(string); ok {
			length = len(text)
		} else {
			encoded, err := json.Marshal(value)
			if err == nil {
				length = len(encoded)
			}
		}
		if length > largestLength {
			largestKey = key
			largestLength = length
		}
	}
	return largestKey
}

func transcriptPayloadFields(kind string) []string {
	switch kind {
	case "user_message", "assistant_message", "assistant_delta", "thinking", "reasoning_delta":
		return []string{"text", "message_id", "content_mode", "is_complete", "truncated", "omitted_bytes"}
	case "tool_call", "tool_update":
		return []string{"call_id", "tool_name", "arguments", "result", "status", "truncated", "omitted_bytes"}
	case "tool_result":
		return []string{"call_id", "tool_name", "result", "status", "truncated", "omitted_bytes"}
	case "status":
		return []string{"status", "model"}
	case "usage":
		return []string{"tokens_in", "tokens_out", "input_tokens", "output_tokens", "cost_usd"}
	case "plan_update":
		return []string{"entries", "plan", "items", "tasks", "content", "text", "status", "source_event"}
	case "subagent_event":
		return []string{"agent_id", "task_id", "id", "parent_id", "event", "status", "title", "text", "summary", "result"}
	case "user_steer":
		return []string{"text", "mode", "status"}
	case "info":
		return []string{"text", "message", "code"}
	case "error":
		return []string{"code", "message"}
	default:
		return nil
	}
}

func sanitizePublicText(value, workDir string) string {
	value = replaceProjectRoot(value, workDir)
	value = protocol.RedactText(value)
	return redactAbsolutePathTokens(value)
}

func replaceProjectRoot(value, workDir string) string {
	root := strings.TrimSpace(workDir)
	if root == "" || value == "" {
		return value
	}
	variants := []string{root, filepath.Clean(root), strings.ReplaceAll(root, "\\", "/"), strings.ReplaceAll(root, "/", "\\")}
	for _, variant := range variants {
		if variant == "" {
			continue
		}
		value = replacePathIgnoreCase(value, variant)
	}
	return value
}

func replacePathIgnoreCase(value, root string) string {
	lowerValue := strings.ToLower(value)
	lowerRoot := strings.ToLower(root)
	var out strings.Builder
	for offset := 0; offset < len(value); {
		rel := strings.Index(lowerValue[offset:], lowerRoot)
		if rel < 0 {
			out.WriteString(value[offset:])
			break
		}
		start := offset + rel
		end := start + len(root)
		if end < len(value) && value[end] != '/' && value[end] != '\\' && value[end] != ' ' && value[end] != '\t' && value[end] != '\r' && value[end] != '\n' && value[end] != ':' && value[end] != ',' && value[end] != ';' && value[end] != ')' && value[end] != ']' && value[end] != '}' && value[end] != '"' && value[end] != '\'' {
			out.WriteString(value[offset : start+1])
			offset = start + 1
			continue
		}
		out.WriteString(value[offset:start])
		child := end
		for child < len(value) && (value[child] == '/' || value[child] == '\\') {
			child++
		}
		if child == end {
			out.WriteString(".")
		} else {
			out.WriteString(value[child:])
			return out.String()
		}
		offset = end
	}
	return out.String()
}

func redactAbsolutePathTokens(value string) string {
	if value == "" {
		return value
	}
	var out strings.Builder
	for i := 0; i < len(value); {
		if isWebURLStart(value, i) {
			end := i
			for end < len(value) && !isPathDelimiter(value[end]) {
				end++
			}
			out.WriteString(value[i:end])
			i = end
			continue
		}
		prefixLen := absolutePathPrefixLen(value, i)
		if prefixLen == 0 || !pathBoundaryBefore(value, i) {
			out.WriteByte(value[i])
			i++
			continue
		}
		if quote := quoteBeforePath(value, i); quote != 0 {
			if end := quotedPathEnd(value, i, quote); end >= 0 {
				out.WriteString(localPathRedacted)
				i = end
				continue
			}
		}
		end := i + prefixLen
		for end < len(value) && !isPathDelimiter(value[end]) {
			end++
		}
		trimEnd := end
		for trimEnd > i && strings.ContainsRune(".,:!?)]}", rune(value[trimEnd-1])) {
			trimEnd--
		}
		if trimEnd <= i+prefixLen {
			out.WriteByte(value[i])
			i++
			continue
		}
		out.WriteString(localPathRedacted)
		i = trimEnd
	}
	return out.String()
}

func quoteBeforePath(value string, index int) byte {
	if index <= 0 {
		return 0
	}
	quote := value[index-1]
	if quote == '"' || quote == '\'' || quote == '`' {
		return quote
	}
	return 0
}

func quotedPathEnd(value string, start int, quote byte) int {
	for i := start; i < len(value); i++ {
		if value[i] == quote {
			return i
		}
	}
	return -1
}

func absolutePathPrefixLen(value string, i int) int {
	if i < 0 || i >= len(value) {
		return 0
	}
	if i+2 < len(value) && ((value[i] >= 'A' && value[i] <= 'Z') || (value[i] >= 'a' && value[i] <= 'z')) && value[i+1] == ':' && (value[i+2] == '/' || value[i+2] == '\\') {
		return 3
	}
	if value[i] == '/' && (i+1 == len(value) || value[i+1] != '/') {
		return 1
	}
	if value[i] == '/' && i+1 < len(value) && value[i+1] == '/' {
		return 2
	}
	if value[i] == '\\' && i+1 < len(value) && value[i+1] == '\\' {
		return 2
	}
	return 0
}

// Node paths must be recognized independently of the Hub's host OS. A Windows
// Hub can serve a macOS node and a Linux Hub can serve Windows drive/UNC paths.
func isNodeAbsolutePath(value string) bool {
	return path.IsAbs(strings.ReplaceAll(value, "\\", "/")) || isWindowsAbsolutePath(value)
}

func pathBoundaryBefore(value string, i int) bool {
	if i == 0 {
		return true
	}
	prev := value[i-1]
	return strings.ContainsRune(" \t\r\n\"'`([{=:,;", rune(prev))
}

func isWebURLStart(value string, i int) bool {
	for _, scheme := range []string{"http://", "https://", "ws://", "wss://"} {
		if len(value)-i >= len(scheme) && strings.EqualFold(value[i:i+len(scheme)], scheme) {
			return true
		}
	}
	return false
}

func isPathDelimiter(b byte) bool {
	return strings.ContainsRune(" \t\r\n\"'`;,)]}>", rune(b))
}

func isWindowsAbsolutePath(value string) bool {
	if len(value) < 3 {
		return false
	}
	return absolutePathPrefixLen(value, 0) == 3
}

func truncatePublicUTF8(value string, maxBytes int) string {
	if maxBytes <= 0 {
		return ""
	}
	if len(value) <= maxBytes {
		return value
	}
	cut := maxBytes
	for cut > 0 && !utf8.RuneStart(value[cut]) {
		cut--
	}
	return value[:cut]
}

// Provider tool arguments/results are structured content, not process output.
// Keep safe nested values while independently bounding depth, nodes and strings.
func sanitizeTranscriptStructured(value any, workDir string, depth int, budget *int) (any, bool) {
	if depth > 16 || *budget <= 0 {
		return "[truncated]", true
	}
	*budget--
	switch v := value.(type) {
	case string:
		clean := sanitizePublicText(v, workDir)
		if len(clean) > maxPublicTranscriptPayloadBytes-1024 {
			return truncatePublicUTF8(clean, maxPublicTranscriptPayloadBytes-1024), true
		}
		return clean, false
	case map[string]any:
		out := make(map[string]any)
		changed := false
		for key, nested := range v {
			if isPrivateOutputField(key) && key != "path" && key != "file_path" {
				continue
			}
			safeKey := truncatePublicUTF8(sanitizePublicText(key, workDir), 256)
			clean, truncated := sanitizeTranscriptStructured(nested, workDir, depth+1, budget)
			out[safeKey] = clean
			changed = changed || truncated
			if *budget <= 0 {
				return out, true
			}
		}
		return out, changed
	case []any:
		out := make([]any, 0, min(len(v), 128))
		changed := false
		for i, nested := range v {
			if i >= 128 || *budget <= 0 {
				return out, true
			}
			clean, truncated := sanitizeTranscriptStructured(nested, workDir, depth+1, budget)
			out = append(out, clean)
			changed = changed || truncated
		}
		return out, changed
	case float64, bool, nil:
		return value, false
	default:
		return nil, true
	}
}
