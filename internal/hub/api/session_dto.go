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
	AccountSlotExplicit bool                         `json:"account_slot_explicit,omitempty"`
	RotationGroup       string                       `json:"rotation_group,omitempty"`
	Capabilities        protocol.SessionCapabilities `json:"capabilities"`
	FileSearchAvailable bool                         `json:"file_search_available"`
	ClientVersion       *string                      `json:"client_version"`
	StartedAt           *time.Time                   `json:"started_at"`
	EndedAt             *time.Time                   `json:"ended_at"`
	DurationSeconds     *int64                       `json:"duration_seconds"`
	CaptureQuality      string                       `json:"capture_quality"`
	CreatedAt           time.Time                    `json:"created_at"`
	UpdatedAt           time.Time                    `json:"updated_at"`
	LastSeq             int64                        `json:"last_seq"`
	UseWorktree         bool                         `json:"use_worktree,omitempty"`
	Archived            bool                         `json:"archived,omitempty"`
	ArchivedAt          *time.Time                   `json:"archived_at,omitempty"`
	Pinned              bool                         `json:"pinned,omitempty"`
	Evidence            SessionFieldEvidence         `json:"evidence"`
}

func toSessionDTO(sess store.SessionRecord) SessionDTO {
	project := publicProjectLabel(sess.Project)
	if project == "" {
		project = publicProjectLabel(sess.WorkDir)
	}
	dto := SessionDTO{
		ID:                  sess.ID,
		NodeID:              sess.NodeID,
		Source:              sess.Source,
		Engine:              sess.Engine,
		Project:             project,
		NativeID:            publicIdentifier(sess.NativeID),
		Title:               sanitizePublicText(sess.Title, sess.WorkDir),
		Status:              sess.Status,
		Model:               sanitizePublicText(sess.Model, sess.WorkDir),
		Mode:                sanitizePublicText(sess.Mode, sess.WorkDir),
		Effort:              sanitizePublicText(sess.Effort, sess.WorkDir),
		AccountSlot:         sess.AccountSlot,
		AccountSlotExplicit: sess.AccountSlotExplicit,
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
		Pinned:              sess.Pinned,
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

// publicTurnResult projects the durable node receipt before it reaches either
// REST or SSE. Turn receipts contain provider controlled diff, plan, test and
// subagent fields; treating the store record as a public DTO would leak paths,
// credentials and unbounded output after an outbox replay.
func publicTurnResult(sess store.SessionRecord, rec store.TurnResultRecord) map[string]any {
	rec = sanitizeTurnResult(sess, rec)
	payload := turnResultPublicMap(rec)
	encoded, err := json.Marshal(payload)
	if err == nil && len(encoded) <= maxPublicTranscriptPayloadBytes {
		return payload
	}

	// Source string limits do not bound JSON size: a control byte expands to
	// six bytes when encoded. Shrink the largest provider-controlled fields and
	// remove optional structured data before either REST or SSE can serialize it.
	rec.ID = truncatePublicUTF8(rec.ID, 128)
	rec.SessionID = truncatePublicUTF8(rec.SessionID, 128)
	rec.CommandID = truncatePublicUTF8(rec.CommandID, 128)
	rec.Status = truncatePublicUTF8(rec.Status, 64)
	rec.Summary = truncatePublicUTF8(rec.Summary, 2048)
	rec.DiffPatch = truncatePublicUTF8(rec.DiffPatch, 4096)
	rec.NativeTurnID = truncatePublicUTF8(rec.NativeTurnID, 128)
	rec.Model = truncatePublicUTF8(rec.Model, 128)
	rec.CaptureState = truncatePublicUTF8(rec.CaptureState, 64)
	rec.CheckpointRef = truncatePublicUTF8(rec.CheckpointRef, 256)
	rec.CheckpointTree = truncatePublicUTF8(rec.CheckpointTree, 128)
	rec.CheckpointState = truncatePublicUTF8(rec.CheckpointState, 64)
	rec.DiffStatJSON = json.RawMessage(`null`)
	rec.PlanJSON = json.RawMessage(`null`)
	rec.TestSummaryJSON = json.RawMessage(`null`)
	rec.SubagentsJSON = json.RawMessage(`null`)
	payload = turnResultPublicMap(rec)
	payload["truncated"] = true
	encoded, err = json.Marshal(payload)
	if err == nil && len(encoded) <= maxPublicTranscriptPayloadBytes {
		return payload
	}

	// Keep a final constant-size representation even if a future field is added
	// to the full projection without a corresponding budget.
	return map[string]any{
		"id":         truncatePublicUTF8(rec.ID, 128),
		"turn_id":    truncatePublicUTF8(rec.ID, 128),
		"session_id": truncatePublicUTF8(rec.SessionID, 128),
		"status":     truncatePublicUTF8(rec.Status, 64),
		"created_at": rec.CreatedAt,
		"truncated":  true,
	}
}

func turnResultPublicMap(rec store.TurnResultRecord) map[string]any {
	out := map[string]any{
		"id":                rec.ID,
		"turn_id":           rec.ID,
		"session_id":        rec.SessionID,
		"command_id":        rec.CommandID,
		"turn_index":        rec.TurnIndex,
		"status":            rec.Status,
		"summary":           rec.Summary,
		"diff_stat":         rec.DiffStatJSON,
		"diff_patch":        rec.DiffPatch,
		"tokens_in":         rec.TokensIn,
		"tokens_out":        rec.TokensOut,
		"cost_usd":          rec.CostUSD,
		"native_turn_id":    rec.NativeTurnID,
		"model":             rec.Model,
		"account_slot":      rec.AccountSlot,
		"capture_state":     rec.CaptureState,
		"plan_json":         rec.PlanJSON,
		"test_summary_json": rec.TestSummaryJSON,
		"subagents_json":    rec.SubagentsJSON,
		"created_at":        rec.CreatedAt,
	}
	if rec.CheckpointRef != "" {
		out["checkpoint_ref"] = rec.CheckpointRef
	}
	if rec.CheckpointTree != "" {
		out["checkpoint_tree"] = rec.CheckpointTree
	}
	if rec.CheckpointState != "" {
		out["checkpoint_state"] = rec.CheckpointState
	}
	return out
}

func sanitizeTurnResult(sess store.SessionRecord, rec store.TurnResultRecord) store.TurnResultRecord {
	clean := func(value string, maxBytes int) string {
		return truncatePublicUTF8(sanitizePublicText(value, sess.WorkDir), maxBytes)
	}
	rec.ID = clean(rec.ID, 256)
	rec.SessionID = clean(rec.SessionID, 256)
	rec.CommandID = clean(rec.CommandID, 256)
	rec.Status = clean(rec.Status, 64)
	rec.Summary = clean(rec.Summary, 4096)
	rec.DiffPatch = clean(rec.DiffPatch, 24*1024)
	rec.NativeTurnID = clean(publicIdentifier(rec.NativeTurnID), 256)
	rec.Model = clean(rec.Model, 512)
	rec.CaptureState = clean(rec.CaptureState, 128)
	rec.CheckpointRef = clean(rec.CheckpointRef, 256)
	rec.CheckpointTree = clean(rec.CheckpointTree, 128)
	rec.CheckpointState = clean(rec.CheckpointState, 64)

	encode := func(value any, maxBytes int) json.RawMessage {
		data, err := json.Marshal(value)
		if err != nil || len(data) > maxBytes {
			return json.RawMessage(`null`)
		}
		return data
	}
	var files []protocol.DiffFileStat
	if json.Unmarshal(rec.DiffStatJSON, &files) == nil {
		if len(files) > 128 {
			files = files[:128]
		}
		for i := range files {
			files[i].Path = clean(files[i].Path, 512)
			files[i].Status = clean(files[i].Status, 64)
		}
		rec.DiffStatJSON = encode(files, 8*1024)
	} else {
		rec.DiffStatJSON = json.RawMessage(`null`)
	}
	var plan []protocol.TurnPlanItem
	if json.Unmarshal(rec.PlanJSON, &plan) == nil {
		if len(plan) > 64 {
			plan = plan[:64]
		}
		for i := range plan {
			plan[i].ID = clean(plan[i].ID, 128)
			plan[i].Label = clean(plan[i].Label, 512)
			plan[i].Status = clean(plan[i].Status, 64)
		}
		rec.PlanJSON = encode(plan, 8*1024)
	} else {
		rec.PlanJSON = json.RawMessage(`null`)
	}
	var testSummary protocol.TurnTestSummary
	if json.Unmarshal(rec.TestSummaryJSON, &testSummary) == nil {
		testSummary.Command = clean(testSummary.Command, 1024)
		testSummary.Status = clean(testSummary.Status, 64)
		rec.TestSummaryJSON = encode(testSummary, 8*1024)
	} else {
		rec.TestSummaryJSON = json.RawMessage(`null`)
	}
	var subagents []protocol.TurnSubagentItem
	if json.Unmarshal(rec.SubagentsJSON, &subagents) == nil {
		if len(subagents) > 64 {
			subagents = subagents[:64]
		}
		for i := range subagents {
			subagents[i].ID = clean(subagents[i].ID, 128)
			subagents[i].Name = clean(subagents[i].Name, 256)
			subagents[i].Role = clean(subagents[i].Role, 128)
			subagents[i].Status = clean(subagents[i].Status, 64)
			subagents[i].Summary = clean(subagents[i].Summary, 1024)
		}
		rec.SubagentsJSON = encode(subagents, 8*1024)
	} else {
		rec.SubagentsJSON = json.RawMessage(`null`)
	}
	return rec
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
	raw := [4]string{root, filepath.Clean(root), strings.ReplaceAll(root, "\\", "/"), strings.ReplaceAll(root, "/", "\\")}
	var seen [4]string
	seenCount := 0
	for _, variant := range raw {
		if variant == "" || len(value) < len(variant) {
			continue
		}
		dup := false
		for i := 0; i < seenCount; i++ {
			if seen[i] == variant {
				dup = true
				break
			}
		}
		if dup {
			continue
		}
		seen[seenCount] = variant
		seenCount++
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
	return strings.ContainsRune(" \t\r\n\"'`([{=:,;+-", rune(prev))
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
