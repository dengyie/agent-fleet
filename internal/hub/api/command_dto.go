package api

import (
	"encoding/json"
	"strconv"
	"strings"
	"time"

	"github.com/dengyie/agent-fleet/internal/hub/store"
)

const maxPublicCommandOutputBytes = 8 * 1024

type CommandDTO struct {
	ID         string     `json:"id"`
	NodeID     string     `json:"node_id"`
	SessionID  string     `json:"session_id,omitempty"`
	Action     string     `json:"action"`
	Status     string     `json:"status"`
	ErrorCode  string     `json:"error_code,omitempty"`
	Message    string     `json:"message,omitempty"`
	Output     any        `json:"output,omitempty"`
	CreatedAt  time.Time  `json:"created_at"`
	UpdatedAt  time.Time  `json:"updated_at"`
	FinishedAt *time.Time `json:"finished_at,omitempty"`
}

func toCommandDTO(cmd store.CommandRecord, session *store.SessionRecord) CommandDTO {
	workDir := ""
	if session != nil {
		workDir = session.WorkDir
	}
	return CommandDTO{
		ID:         cmd.ID,
		NodeID:     cmd.NodeID,
		SessionID:  cmd.SessionID,
		Action:     cmd.Action,
		Status:     cmd.Status,
		ErrorCode:  sanitizePublicText(cmd.ErrorCode, workDir),
		Message:    sanitizePublicText(cmd.Message, workDir),
		Output:     sanitizePublicCommandOutput(cmd.Output, workDir),
		CreatedAt:  cmd.CreatedAt,
		UpdatedAt:  cmd.UpdatedAt,
		FinishedAt: cmd.FinishedAt,
	}
}

func commandUpdatePayload(commandID, nodeID, sessionID, status, errorCode, message string, output json.RawMessage, workDir string) map[string]any {
	payload := map[string]any{
		"command_id": commandID,
		"node_id":    nodeID,
		"status":     status,
	}
	if sessionID != "" {
		payload["session_id"] = sessionID
	}
	if errorCode != "" {
		payload["error_code"] = sanitizePublicText(errorCode, workDir)
	}
	if message != "" {
		payload["message"] = sanitizePublicText(message, workDir)
	}
	if value := sanitizeSSECommandOutput(output, workDir); value != nil {
		payload["output"] = value
	}
	return payload
}

func sanitizeSSECommandOutput(raw json.RawMessage, workDir string) any {
	trimmed := strings.TrimSpace(string(raw))
	if trimmed == "" || trimmed == "null" || trimmed == "{}" {
		return nil
	}
	if len(raw) > maxPublicCommandOutputBytes {
		return commandOutputTruncationMessage(len(raw) - maxPublicCommandOutputBytes)
	}
	var value any
	if json.Unmarshal([]byte(trimmed), &value) != nil {
		clean := sanitizePublicText(trimmed, workDir)
		if len(clean) > maxPublicCommandOutputBytes {
			clean = truncatePublicUTF8(clean, maxPublicCommandOutputBytes)
		}
		return clean
	}
	projected, keep := sanitizePublicJSONValue(value, workDir)
	if !keep {
		return nil
	}
	encoded, err := json.Marshal(projected)
	if err != nil {
		return nil
	}
	if len(encoded) > maxPublicCommandOutputBytes {
		return commandOutputTruncationMessage(len(encoded) - maxPublicCommandOutputBytes)
	}
	return projected
}

func sanitizePublicCommandOutput(raw json.RawMessage, workDir string) any {
	trimmed := strings.TrimSpace(string(raw))
	if trimmed == "" || trimmed == "null" || trimmed == "{}" {
		return nil
	}
	if len(raw) > maxPublicCommandOutputBytes {
		return map[string]any{
			"truncated":     true,
			"omitted_bytes": len(raw) - maxPublicCommandOutputBytes,
		}
	}
	var value any
	if json.Unmarshal([]byte(trimmed), &value) != nil {
		clean := sanitizePublicText(trimmed, workDir)
		if len(clean) > maxPublicCommandOutputBytes {
			return map[string]any{"truncated": true}
		}
		return clean
	}
	projected, keep := sanitizePublicJSONValue(value, workDir)
	if !keep {
		return nil
	}
	encoded, err := json.Marshal(projected)
	if err != nil || len(encoded) > maxPublicCommandOutputBytes {
		return map[string]any{"truncated": true}
	}
	return projected
}

func sanitizePublicJSONValue(value any, workDir string) (any, bool) {
	switch item := value.(type) {
	case map[string]any:
		out := make(map[string]any, len(item))
		for key, nested := range item {
			if isPrivateOutputField(key) {
				continue
			}
			cleaned, ok := sanitizePublicJSONValue(nested, workDir)
			if ok {
				out[key] = cleaned
			}
		}
		return out, true
	case []any:
		out := make([]any, 0, len(item))
		for _, nested := range item {
			cleaned, ok := sanitizePublicJSONValue(nested, workDir)
			if ok {
				out = append(out, cleaned)
			}
		}
		return out, true
	case string:
		return sanitizePublicText(item, workDir), true
	default:
		return value, true
	}
}

func isPrivateOutputField(key string) bool {
	normalized := strings.ToLower(strings.TrimSpace(key))
	compact := strings.NewReplacer("_", "", "-", "", ".", "").Replace(normalized)
	switch normalized {
	case "args", "argv", "client_token", "token", "secret", "password", "credential", "credentials",
		"work_dir", "cwd", "path", "file_path", "db_path", "database_path", "native_db_path",
		"stderr", "raw", "raw_frame", "environment", "env", "home_dir", "gemini_dir",
		"authorization", "cookie", "command", "cmd", "command_line", "command_args", "invocation":
		return true
	}
	if strings.Contains(compact, "token") && !isPublicUsageTokenField(compact) {
		return true
	}
	for _, marker := range []string{"secret", "password", "credential", "privatekey", "apikey", "authorization", "cookie"} {
		if strings.Contains(compact, marker) {
			return true
		}
	}
	if strings.HasPrefix(compact, "raw") || strings.Contains(compact, "stderr") || strings.Contains(compact, "environment") || strings.HasPrefix(compact, "env") {
		return true
	}
	if strings.HasSuffix(compact, "path") || strings.Contains(compact, "workdir") || strings.Contains(compact, "cwd") || strings.Contains(compact, "database") || strings.Contains(compact, "nativedb") {
		return true
	}
	return false
}

func isPublicUsageTokenField(key string) bool {
	switch key {
	case "tokensin", "tokensout", "tokencount", "totaltokens", "tokenusage", "inputtokens", "outputtokens":
		return true
	default:
		return false
	}
}

func commandOutputTruncationMessage(omittedBytes int) string {
	if omittedBytes < 0 {
		omittedBytes = 0
	}
	return "[command output truncated; omitted_bytes=" + strconv.Itoa(omittedBytes) + "]"
}
