package agents

import (
	"bytes"
	"encoding/json"
	"io"
	"os"
	"path/filepath"
	"strings"
)

const (
	agyTranscriptTailBytes = 256 * 1024
	agyChildMaxFileBytes   = 512 * 1024
	agyChildMaxFiles       = 128
	agyHighPriorityMsg     = "MESSAGE_PRIORITY_HIGH"
	agyLowPriorityMsg      = "MESSAGE_PRIORITY_LOW"
)

type agyTranscriptLine struct {
	Type    string `json:"type"`
	Status  string `json:"status,omitempty"`
	Model   string `json:"model,omitempty"`
	Content string `json:"content,omitempty"`
}

// readAntigravityExecutedModel mirrors t3code's readAntigravityExecutedModel():
// agy records the actual executed model on trailing `PLANNER_RESPONSE` steps in `transcript.jsonl`,
// not on ACP prompt responses.
func readAntigravityExecutedModel(geminiHome, sessionID string) string {
	if !agyNativeSessionIDRE.MatchString(sessionID) || strings.TrimSpace(geminiHome) == "" {
		return ""
	}
	transcriptPath := resolveAGYBrainFile(geminiHome, sessionID, "logs", "transcript.jsonl")
	if transcriptPath == "" {
		return ""
	}
	tail, ok := readBoundedRegularTail(transcriptPath, agyTranscriptTailBytes)
	if !ok || len(tail) == 0 {
		return ""
	}
	lines := strings.Split(string(tail), "\n")
	for i := len(lines) - 1; i >= 0; i-- {
		line := strings.TrimSpace(lines[i])
		if line == "" {
			continue
		}
		var step agyTranscriptLine
		if json.Unmarshal([]byte(line), &step) != nil {
			continue
		}
		if step.Type == "USER_INPUT" {
			return ""
		}
		if step.Type == "PLANNER_RESPONSE" && strings.TrimSpace(step.Model) != "" {
			return strings.TrimSpace(step.Model)
		}
	}
	return ""
}

// readAntigravityPendingReply mirrors t3code's readAntigravityPendingReply():
// returns true when agy has an unread high-priority wake queued in the session's inbox or
// already dequeued as the trailing `SYSTEM_MESSAGE` with no `PLANNER_RESPONSE` yet.
func readAntigravityPendingReply(geminiHome, sessionID string) bool {
	if !agyNativeSessionIDRE.MatchString(sessionID) || strings.TrimSpace(geminiHome) == "" {
		return false
	}
	if hasUnreadHighPriorityInboxMessage(geminiHome, sessionID) {
		return true
	}
	transcriptPath := resolveAGYBrainFile(geminiHome, sessionID, "logs", "transcript.jsonl")
	if transcriptPath == "" {
		return false
	}
	tail, ok := readBoundedRegularTail(transcriptPath, 64*1024)
	if !ok || len(tail) == 0 {
		return false
	}
	trimmed := bytes.TrimRight(tail, "\r\n")
	if len(trimmed) == 0 {
		return false
	}
	lastNL := bytes.LastIndexByte(trimmed, '\n')
	lastLine := trimmed
	if lastNL >= 0 {
		lastLine = trimmed[lastNL+1:]
	}
	var step agyTranscriptLine
	if json.Unmarshal(lastLine, &step) != nil || step.Type != "SYSTEM_MESSAGE" {
		return false
	}
	if step.Content == "" {
		return true
	}
	return strings.Contains(step.Content, "priority="+agyHighPriorityMsg) ||
		!strings.Contains(step.Content, "priority="+agyLowPriorityMsg)
}

// hasAntigravityChildrenAtWork mirrors t3code's readAntigravityChildrenAtWork() check:
// returns true if any detached subagent or swarm worker under the session is still active.
func hasAntigravityChildrenAtWork(geminiHome, rootSessionID string) bool {
	if !agyNativeSessionIDRE.MatchString(rootSessionID) || strings.TrimSpace(geminiHome) == "" {
		return false
	}
	// 1. Check live swarm roster in swarm/members.json.
	if membersPath := resolveAGYBrainFile(geminiHome, rootSessionID, "swarm", "members.json"); membersPath != "" {
		if raw, err := readBoundedRegularFile(membersPath, agyChildMaxFileBytes); err == nil {
			var roster struct {
				Members map[string]struct {
					ConversationID string `json:"conversation_id"`
					Role           string `json:"role"`
					Killed         bool   `json:"killed"`
					DesiredState   string `json:"desired_state"`
					Phase          string `json:"phase"`
					WakeMode       string `json:"wake_mode"`
				} `json:"members"`
			}
			if json.Unmarshal(raw, &roster) == nil {
				for _, m := range roster.Members {
					if m.Role == "coordinator" || !agyNativeSessionIDRE.MatchString(m.ConversationID) {
						continue
					}
					killed := m.Killed || m.DesiredState == "KILLED" || m.Phase == "KILLED"
					stopped := m.DesiredState == "STOPPED" || m.Phase == "STOPPED"
					parked := m.WakeMode == "mentions" || m.WakeMode == "anything"
					if !killed && !stopped && !parked {
						return true
					}
				}
			}
		}
	}

	// 2. Check detached subagent descriptors under subagents/*.json.
	subDir := resolveAGYBrainDir(geminiHome, rootSessionID, "subagents")
	if subDir == "" {
		return false
	}
	entries, err := os.ReadDir(subDir)
	if err != nil || len(entries) == 0 || len(entries) > agyChildMaxFiles {
		return false
	}
	for _, entry := range entries {
		if entry.IsDir() || !strings.HasSuffix(entry.Name(), ".json") {
			continue
		}
		raw, rErr := readBoundedRegularFile(filepath.Join(subDir, entry.Name()), agyChildMaxFileBytes)
		if rErr != nil {
			continue
		}
		var desc struct {
			State string `json:"state"`
		}
		if json.Unmarshal(raw, &desc) == nil && desc.State != "" && desc.State != "SUBAGENT_STATE_KILLED" && desc.State != "SUBAGENT_STATE_IDLE" && desc.State != "SUBAGENT_STATE_COMPLETED" {
			return true
		}
	}
	return false
}

func hasUnreadHighPriorityInboxMessage(geminiHome, sessionID string) bool {
	inboxDir := resolveAGYBrainDir(geminiHome, sessionID, "messages")
	if inboxDir == "" {
		return false
	}
	entries, err := os.ReadDir(inboxDir)
	if err != nil || len(entries) == 0 || len(entries) > agyChildMaxFiles {
		return false
	}
	receipts := make(map[string]bool)
	if raw, rErr := readBoundedRegularFile(filepath.Join(inboxDir, "read.json"), agyChildMaxFileBytes); rErr == nil {
		_ = json.Unmarshal(raw, &receipts)
	}
	for _, entry := range entries {
		name := entry.Name()
		if entry.IsDir() || !strings.HasSuffix(name, ".json") || name == "read.json" {
			continue
		}
		stem := strings.TrimSuffix(name, ".json")
		if receipts[stem] {
			continue
		}
		raw, rErr := readBoundedRegularFile(filepath.Join(inboxDir, name), agyChildMaxFileBytes)
		if rErr != nil {
			continue
		}
		var msg struct {
			ID       string `json:"id"`
			Priority string `json:"priority"`
		}
		if json.Unmarshal(raw, &msg) != nil {
			continue
		}
		if msg.ID != "" && receipts[msg.ID] {
			continue
		}
		if msg.Priority == agyHighPriorityMsg {
			return true
		}
	}
	return false
}

func resolveAGYBrainFile(geminiHome, sessionID string, relParts ...string) string {
	for _, appDir := range []string{AntigravityAppDataDirName, "antigravity-cli"} {
		parts := append([]string{geminiHome, appDir, "brain", sessionID, ".system_generated"}, relParts...)
		p := filepath.Join(parts...)
		if info, err := os.Lstat(p); err == nil && info.Mode().IsRegular() && info.Mode()&os.ModeSymlink == 0 {
			return p
		}
	}
	return ""
}

func resolveAGYBrainDir(geminiHome, sessionID string, relParts ...string) string {
	for _, appDir := range []string{AntigravityAppDataDirName, "antigravity-cli"} {
		parts := append([]string{geminiHome, appDir, "brain", sessionID, ".system_generated"}, relParts...)
		p := filepath.Join(parts...)
		if info, err := os.Lstat(p); err == nil && info.IsDir() && info.Mode()&os.ModeSymlink == 0 {
			return p
		}
	}
	return ""
}

func readBoundedRegularFile(path string, maxBytes int64) ([]byte, error) {
	info, err := os.Lstat(path)
	if err != nil {
		return nil, err
	}
	if !info.Mode().IsRegular() || info.Mode()&os.ModeSymlink != 0 || info.Size() > maxBytes {
		return nil, os.ErrInvalid
	}
	return os.ReadFile(path)
}

func readBoundedRegularTail(path string, maxBytes int64) ([]byte, bool) {
	info, err := os.Lstat(path)
	if err != nil || !info.Mode().IsRegular() || info.Mode()&os.ModeSymlink != 0 {
		return nil, false
	}
	f, err := os.Open(path)
	if err != nil {
		return nil, false
	}
	defer f.Close()
	size := info.Size()
	if size == 0 {
		return nil, true
	}
	start := size - maxBytes
	if start < 0 {
		start = 0
	}
	if _, err := f.Seek(start, io.SeekStart); err != nil {
		return nil, false
	}
	data, err := io.ReadAll(io.LimitReader(f, maxBytes))
	if err != nil {
		return nil, false
	}
	return data, true
}
