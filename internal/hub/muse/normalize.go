package muse

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"strconv"
	"strings"

	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

func recordToDTO(rec store.MuseAccountRecord) AccountDTO {
	cfg := parseAccountConfig(rec.ConfigJSON)
	return AccountDTO{
		ID:          rec.ID,
		Name:        rec.Name,
		Provider:    rec.Provider,
		Status:      rec.Status,
		AutoApprove: cfg.AutoApprove,
		BaseURL:     cfg.BaseURL,
		UpdatedAt:   rec.UpdatedAt,
	}
}

func parseAccountConfig(raw json.RawMessage) AccountConfig {
	cfg := AccountConfig{BaseURL: DefaultBaseURL}
	if len(raw) == 0 {
		return cfg
	}
	_ = json.Unmarshal(raw, &cfg)
	if strings.TrimSpace(cfg.BaseURL) == "" {
		cfg.BaseURL = DefaultBaseURL
	}
	return cfg
}

func normalizeSession(m map[string]any) MuseSession {
	sid := stringVal(m, "session_id")
	if sid == "" {
		sid = stringVal(m, "id")
	}
	actState := stringVal(m, "activity_state")
	if actState == "" {
		actState = stringVal(m, "status")
	}
	if actState == "" {
		actState = "unknown"
	}
	actAt := stringVal(m, "activity_at")
	updAt := stringVal(m, "updated_at")
	if actAt == "" {
		actAt = updAt
	}

	sess := MuseSession{
		SessionID:     sid,
		Title:         stringVal(m, "title"),
		ActivityState: actState,
		ActivityAt:    actAt,
		UpdatedAt:     updAt,
	}

	rawSide, ok := m["side_chats"].([]any)
	if !ok {
		rawSide, _ = m["peer_sidechats"].([]any)
	}
	if len(rawSide) > 0 {
		sess.SideChats = make([]MuseSideChat, 0, len(rawSide))
		for _, item := range rawSide {
			sm, ok := item.(map[string]any)
			if !ok {
				continue
			}
			sc := MuseSideChat{
				SessionID:     firstNonEmpty(stringVal(sm, "session_id"), stringVal(sm, "id")),
				Title:         stringVal(sm, "title"),
				ActivityState: firstNonEmpty(stringVal(sm, "activity_state"), stringVal(sm, "status")),
				ActivityAt:    firstNonEmpty(stringVal(sm, "activity_at"), stringVal(sm, "updated_at")),
				PeerID:        stringVal(sm, "peer_id"),
			}
			sess.SideChats = append(sess.SideChats, sc)
		}
	}

	bm, ok := m["browser"].(map[string]any)
	if !ok {
		bm, ok = m["browser_info"].(map[string]any)
	}
	if ok && bm != nil {
		active, _ := bm["active"].(bool)
		st := stringVal(bm, "status")
		dst := stringVal(bm, "display_status")
		if !active && st != "" && st != "idle" && st != "stopped" && st != "completed" {
			active = true
		}
		sess.Browser = &MuseBrowserInfo{
			Active:        active,
			Status:        st,
			DisplayStatus: dst,
			URL:           stringVal(bm, "url"),
			Title:         stringVal(bm, "title"),
			ScreenshotURL: stringVal(bm, "screenshot_url"),
		}
	}
	return sess
}

func normalizeApproval(m map[string]any) MuseApproval {
	apID := firstNonEmpty(stringVal(m, "approval_id"), stringVal(m, "id"))
	sessionID := firstNonEmpty(stringVal(m, "session_id"), stringVal(m, "thread_id"))
	if sessionID == "" {
		if scope, ok := m["scope"].(map[string]any); ok {
			sessionID = firstNonEmpty(stringVal(scope, "session_id"), stringVal(scope, "thread_id"))
		}
	}
	var rev int64
	if f, ok := m["message_revision"].(float64); ok {
		rev = int64(f)
	}
	status := stringVal(m, "status")
	if status == "" {
		status = "pending"
	}
	return MuseApproval{
		ApprovalID:      apID,
		SessionID:       sessionID,
		MessageRevision: rev,
		Status:          status,
		ToolName:        firstNonEmpty(stringVal(m, "tool_name"), stringVal(m, "tool")),
		Title:           stringVal(m, "title"),
		Description:     firstNonEmpty(stringVal(m, "description"), stringVal(m, "reason")),
	}
}

func normalizeHistoryMessage(m map[string]any) MuseHistoryMessage {
	msg := MuseHistoryMessage{
		Seq:       extractInt64(m, "seq", "sequence"),
		Role:      extractString(m, "role", "sender"),
		Text:      extractHistoryText(m),
		Status:    extractString(m, "status"),
		Timestamp: extractString(m, "created_at", "timestamp", "emitted_at"),
		Cards:     extractCards(m),
	}
	return msg
}

func extractHistoryText(m map[string]any) string {
	text := extractString(m, "text", "content", "message")
	if text == "" && m != nil {
		if blocks, ok := m["content"].([]any); ok {
			var parts []string
			for _, b := range blocks {
				if bm, ok := b.(map[string]any); ok {
					if t := extractString(bm, "text", "content"); t != "" {
						parts = append(parts, t)
					}
				}
			}
			text = strings.Join(parts, "\n")
		}
	}
	return protocol.RedactText(text)
}

func extractCards(m map[string]any) []map[string]any {
	if m == nil {
		return nil
	}
	rawCards, ok := m["cards"].([]any)
	if !ok || len(rawCards) == 0 {
		return nil
	}
	cards := make([]map[string]any, 0, len(rawCards))
	for _, item := range rawCards {
		cm, ok := item.(map[string]any)
		if !ok {
			continue
		}
		if redacted, ok := redactAnyValue(cm).(map[string]any); ok {
			cards = append(cards, redacted)
		}
	}
	if len(cards) == 0 {
		return nil
	}
	return cards
}

func redactAnyValue(v any) any {
	switch x := v.(type) {
	case string:
		return protocol.RedactText(x)
	case []any:
		out := make([]any, len(x))
		for i, item := range x {
			out[i] = redactAnyValue(item)
		}
		return out
	case map[string]any:
		out := make(map[string]any, len(x))
		for k, val := range x {
			out[k] = redactAnyValue(val)
		}
		return out
	default:
		return v
	}
}

func extractString(m map[string]any, keys ...string) string {
	for _, k := range keys {
		if v := stringVal(m, k); v != "" {
			return v
		}
	}
	return ""
}

func extractInt64(m map[string]any, keys ...string) int64 {
	if m == nil {
		return 0
	}
	for _, k := range keys {
		v, ok := m[k]
		if !ok || v == nil {
			continue
		}
		switch n := v.(type) {
		case float64:
			return int64(n)
		case int64:
			return n
		case int:
			return int64(n)
		case json.Number:
			if parsed, err := n.Int64(); err == nil {
				return parsed
			}
		case string:
			if parsed, err := strconv.ParseInt(strings.TrimSpace(n), 10, 64); err == nil {
				return parsed
			}
		}
	}
	return 0
}

func extractBool(m map[string]any, keys ...string) bool {
	if m == nil {
		return false
	}
	for _, k := range keys {
		if b, ok := m[k].(bool); ok {
			return b
		}
	}
	return false
}

func stringVal(m map[string]any, key string) string {
	if m == nil {
		return ""
	}
	v, ok := m[key]
	if !ok || v == nil {
		return ""
	}
	s, ok := v.(string)
	if !ok {
		return ""
	}
	return s
}

func firstNonEmpty(vals ...string) string {
	for _, v := range vals {
		if v != "" {
			return v
		}
	}
	return ""
}

func hashString(s string) string {
	sum := sha256.Sum256([]byte(s))
	return hex.EncodeToString(sum[:])
}

func cloneMap(src map[string]any) map[string]any {
	if src == nil {
		return nil
	}
	raw, err := json.Marshal(src)
	if err != nil {
		out := make(map[string]any, len(src))
		for k, v := range src {
			out[k] = v
		}
		return out
	}
	var dst map[string]any
	if err := json.Unmarshal(raw, &dst); err != nil {
		return src
	}
	return dst
}
