package agents

import (
	"encoding/json"
	"fmt"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/dengyie/agent-fleet/internal/protocol"
)

// normalizeStatusEventPayload normalizes status strings in adapter status events:
// "completed" maps to protocol.StatusIdle ("idle"), and non-canonical statuses
// like "rotating" or "queued" are demoted to kind "info".
func normalizeStatusEventPayload(obj map[string]any) (string, map[string]any) {
	rawStatus := strings.ToLower(strings.TrimSpace(extractString(obj, "status")))
	if rawStatus == "" {
		return "status", obj
	}
	norm, ok := protocol.NormalizeSessionStatus(protocol.SessionStatus(rawStatus))
	if !ok {
		return "info", obj
	}
	cloned := make(map[string]any, len(obj))
	for k, v := range obj {
		cloned[k] = v
	}
	cloned["status"] = string(norm)
	return "status", cloned
}

func extractString(m map[string]any, keys ...string) string {
	for _, k := range keys {
		if v, ok := m[k]; ok {
			if s, ok := v.(string); ok && strings.TrimSpace(s) != "" {
				return s
			}
		}
	}
	return ""
}

func extractInt64(m map[string]any, keys ...string) int64 {
	for _, k := range keys {
		if v, ok := m[k]; ok {
			switch n := v.(type) {
			case float64:
				return int64(n)
			case int64:
				return n
			case int:
				return int64(n)
			case json.Number:
				if iv, err := n.Int64(); err == nil {
					return iv
				}
			}
		}
	}
	return 0
}

func extractFloat64(m map[string]any, keys ...string) float64 {
	for _, k := range keys {
		if v, ok := m[k]; ok {
			switch n := v.(type) {
			case float64:
				return n
			case int64:
				return float64(n)
			case int:
				return float64(n)
			case json.Number:
				if fv, err := n.Float64(); err == nil {
					return fv
				}
			}
		}
	}
	return 0
}

func parseTimestampAny(v any) time.Time {
	switch x := v.(type) {
	case string:
		s := strings.TrimSpace(x)
		if s == "" {
			return time.Time{}
		}
		for _, layout := range []string{time.RFC3339Nano, time.RFC3339, "2006-01-02 15:04:05"} {
			if t, err := time.Parse(layout, s); err == nil {
				return t.UTC()
			}
		}
	case float64:
		if x > 1e12 {
			return time.UnixMilli(int64(x)).UTC()
		}
		if x > 0 {
			return time.Unix(int64(x), 0).UTC()
		}
	case int64:
		if x > 1e12 {
			return time.UnixMilli(x).UTC()
		}
		if x > 0 {
			return time.Unix(x, 0).UTC()
		}
	}
	return time.Time{}
}

func truncateTitle(s string, maxLen int) string {
	s = strings.TrimSpace(strings.ReplaceAll(strings.ReplaceAll(s, "\r\n", " "), "\n", " "))
	if maxLen <= 0 || len(s) <= maxLen {
		return s
	}
	runes := []rune(s)
	if len(runes) <= maxLen {
		return s
	}
	if maxLen <= 3 {
		return string(runes[:maxLen])
	}
	return string(runes[:maxLen-3]) + "..."
}

func normalizeSyncedEventSessionIDs(events []protocol.TranscriptEvent, nativeID string) {
	if nativeID == "" || len(events) == 0 {
		return
	}
	for i := range events {
		events[i].SessionID = nativeID
	}
}

func tailEvents(events []protocol.TranscriptEvent, n int) []protocol.TranscriptEvent {
	if len(events) <= n {
		return events
	}
	return events[len(events)-n:]
}

func extractAndEmitUsage(
	sessionID string,
	obj map[string]any,
	ts time.Time,
	res *RunResult,
	nextSeq func() int64,
	emit EventEmitter,
	accumulate bool,
) {
	if len(obj) == 0 {
		return
	}
	usageMap, _ := obj["usage"].(map[string]any)
	var in, out int64
	if usageMap != nil {
		in = extractInt64(usageMap, "input_tokens", "tokens_in", "prompt_tokens") +
			extractInt64(usageMap, "cache_read_input_tokens") +
			extractInt64(usageMap, "cache_creation_input_tokens")
		out = extractInt64(usageMap, "output_tokens", "tokens_out", "completion_tokens")
	}
	if in == 0 {
		in = extractInt64(obj, "input_tokens", "tokens_in", "prompt_tokens")
	}
	if out == 0 {
		out = extractInt64(obj, "output_tokens", "tokens_out", "completion_tokens")
	}
	cost := extractFloat64(obj, "cost_usd", "total_cost_usd")
	if cost == 0 && usageMap != nil {
		cost = extractFloat64(usageMap, "cost_usd", "total_cost_usd")
	}

	if res != nil {
		if accumulate {
			if in > 0 {
				res.TokensIn += in
			}
			if out > 0 {
				res.TokensOut += out
			}
		} else {
			if in > 0 {
				res.TokensIn = in
			}
			if out > 0 {
				res.TokensOut = out
			}
		}
		if cost > 0 {
			res.CostUSD = cost
		}
	}

	if (in > 0 || out > 0 || cost > 0) && emit != nil {
		payload := map[string]any{
			"tokens_in":  in,
			"tokens_out": out,
		}
		if cost > 0 {
			payload["cost_usd"] = cost
		}
		emit(newTranscriptEvent(sessionID, nextSeq(), "usage", payload, ts))
	}
}

func maybeEmitPlanOrSubagentEvent(
	sessionID string,
	evType string,
	obj map[string]any,
	ts time.Time,
	nextSeq func() int64,
	emit EventEmitter,
) bool {
	norm := strings.ToLower(strings.TrimSpace(evType))
	switch norm {
	case "plan", "plan_update", "todo", "checkpoint":
		if emit != nil {
			cloned := cloneAnyMap(obj)
			if _, exists := cloned["source_event"]; !exists {
				cloned["source_event"] = norm
			}
			emit(newTranscriptEvent(sessionID, nextSeq(), "plan_update", cloned, ts))
		}
		return true
	case "subagent_start", "subagent_update", "subagent_result", "background_task", "subagent_event":
		if emit != nil {
			cloned := cloneAnyMap(obj)
			if extractString(cloned, "event") == "" {
				cloned["event"] = norm
			}
			if extractString(cloned, "status", "state") == "" {
				switch norm {
				case "subagent_start":
					cloned["status"] = "running"
				case "subagent_result":
					cloned["status"] = "completed"
				}
			}
			emit(newTranscriptEvent(sessionID, nextSeq(), "subagent_event", cloned, ts))
		}
		return true
	default:
		return false
	}
}

func cloneAnyMap(src map[string]any) map[string]any {
	if src == nil {
		return map[string]any{}
	}
	dst := make(map[string]any, len(src))
	for k, v := range src {
		dst[k] = v
	}
	return dst
}

type turnTimelineSnapshot struct {
	nativeTurnID string
	plan         []protocol.TurnPlanItem
	testSummary  *protocol.TurnTestSummary
	subagents    []protocol.TurnSubagentItem
}

type turnTimelineCollector struct {
	mu           sync.Mutex
	nativeTurnID string
	plan         []protocol.TurnPlanItem
	planIdx      map[string]int
	subagents    []protocol.TurnSubagentItem
	subagentIdx  map[string]int
	toolCalls    map[string]string
	testSummary  *protocol.TurnTestSummary
}

func newTurnTimelineCollector() *turnTimelineCollector {
	return &turnTimelineCollector{
		planIdx:     make(map[string]int),
		subagentIdx: make(map[string]int),
		toolCalls:   make(map[string]string),
	}
}

func (c *turnTimelineCollector) observe(ev protocol.TranscriptEvent) {
	if len(ev.Payload) == 0 {
		return
	}
	var obj map[string]any
	if err := json.Unmarshal(ev.Payload, &obj); err != nil || obj == nil {
		return
	}

	c.mu.Lock()
	defer c.mu.Unlock()

	switch ev.Kind {
	case "turn", "turn.started", "turn.completed", "turn_result", "status", "result":
		if ntid := extractString(obj, "native_turn_id", "turn_id"); ntid != "" {
			c.nativeTurnID = ntid
		}
	}

	switch ev.Kind {
	case "plan_update":
		c.observePlan(obj)
	case "subagent_event":
		c.observeSubagent(obj)
	case "tool_call":
		c.observeToolCall(obj)
	case "tool_result", "status":
		c.observeTestSummary(obj)
	}
}

func (c *turnTimelineCollector) observePlan(obj map[string]any) {
	var rawItems []any
	for _, key := range []string{"items", "plan", "steps", "todos"} {
		if list, ok := obj[key].([]any); ok && len(list) > 0 {
			rawItems = list
			break
		}
	}
	if len(rawItems) == 0 {
		if label := extractString(obj, "label", "title", "content", "text", "step", "description"); label != "" || extractString(obj, "id") != "" {
			rawItems = []any{obj}
		}
	}
	for _, raw := range rawItems {
		m, ok := raw.(map[string]any)
		if !ok || m == nil {
			continue
		}
		label := extractString(m, "label", "title", "content", "text", "step", "description")
		id := extractString(m, "id", "step_id")
		status := strings.ToLower(strings.TrimSpace(extractString(m, "status", "state")))
		if status == "" {
			status = "pending"
		}
		if id == "" && label == "" {
			continue
		}
		key := id
		if key == "" {
			key = "label:" + strings.ToLower(label)
		}
		if id == "" {
			id = fmt.Sprintf("plan-%d", len(c.plan)+1)
		}
		if idx, exists := c.planIdx[key]; exists {
			if label != "" {
				c.plan[idx].Label = label
			}
			if status != "" {
				c.plan[idx].Status = status
			}
		} else {
			c.planIdx[key] = len(c.plan)
			c.plan = append(c.plan, protocol.TurnPlanItem{
				ID:     id,
				Label:  label,
				Status: status,
			})
		}
	}
}

func (c *turnTimelineCollector) observeSubagent(obj map[string]any) {
	id := extractString(obj, "subagent_id", "task_id", "id", "call_id")
	name := extractString(obj, "name", "agent", "subagent", "title")
	role := extractString(obj, "role", "subagent_type", "agent_type")
	status := strings.ToLower(strings.TrimSpace(extractString(obj, "status", "state")))
	if status == "" {
		switch strings.ToLower(extractString(obj, "event")) {
		case "subagent_start":
			status = "running"
		case "subagent_result":
			status = "completed"
		default:
			status = "running"
		}
	}
	summary := extractString(obj, "summary", "result", "text", "message")
	if id == "" && name == "" {
		return
	}
	key := id
	if key == "" {
		key = "name:" + strings.ToLower(name)
	}
	if id == "" {
		id = fmt.Sprintf("subagent-%d", len(c.subagents)+1)
	}
	if name == "" {
		name = id
	}
	if idx, exists := c.subagentIdx[key]; exists {
		if name != "" {
			c.subagents[idx].Name = name
		}
		if role != "" {
			c.subagents[idx].Role = role
		}
		if status != "" {
			c.subagents[idx].Status = status
		}
		if summary != "" {
			c.subagents[idx].Summary = truncateTitle(summary, 240)
		}
		return
	}
	c.subagentIdx[key] = len(c.subagents)
	c.subagents = append(c.subagents, protocol.TurnSubagentItem{
		ID:      id,
		Name:    name,
		Role:    role,
		Status:  status,
		Summary: truncateTitle(summary, 240),
	})
}

func (c *turnTimelineCollector) observeToolCall(obj map[string]any) {
	callID := extractString(obj, "call_id", "id")
	if callID == "" {
		return
	}
	cmd := extractString(obj, "command", "cmd")
	if cmd == "" {
		for _, argKey := range []string{"arguments", "input", "args"} {
			if m := coerceObjectMap(obj[argKey]); m != nil {
				if cstr := extractString(m, "command", "cmd"); cstr != "" {
					cmd = cstr
					break
				}
			} else if s, ok := obj[argKey].(string); ok && strings.TrimSpace(s) != "" {
				cmd = strings.TrimSpace(s)
				break
			}
		}
	}
	if cmd == "" {
		cmd = extractString(obj, "tool_name", "name", "tool")
	}
	if cmd != "" {
		c.toolCalls[callID] = cmd
	}
}

func (c *turnTimelineCollector) observeTestSummary(obj map[string]any) {
	if tsObj, ok := obj["test_summary"].(map[string]any); ok && tsObj != nil {
		status := strings.ToLower(strings.TrimSpace(extractString(tsObj, "status")))
		passed := int(extractInt64(tsObj, "passed"))
		failed := int(extractInt64(tsObj, "failed"))
		skipped := int(extractInt64(tsObj, "skipped"))
		cmd := extractString(tsObj, "command")
		if status != "" || passed > 0 || failed > 0 || skipped > 0 {
			if status == "" {
				if failed > 0 {
					status = "failed"
				} else {
					status = "passed"
				}
			}
			c.testSummary = &protocol.TurnTestSummary{
				Command: truncateTitle(cmd, 160),
				Passed:  passed,
				Failed:  failed,
				Skipped: skipped,
				Status:  status,
			}
			return
		}
	}

	command := extractString(obj, "command", "cmd")
	if command == "" {
		if callID := extractString(obj, "call_id", "id"); callID != "" {
			command = c.toolCalls[callID]
		}
	}
	if command == "" {
		command = extractString(obj, "tool_name", "tool")
	}
	if !isTestRunnerCommand(command) {
		return
	}

	outText := extractAnyText(obj["result"])
	if outText == "" {
		outText = extractAnyText(obj["output"])
	}
	if outText == "" {
		outText = extractAnyText(obj["aggregated_output"])
	}
	if outText == "" {
		outText = extractString(obj, "summary", "text", "message")
	}

	hasExitCode := false
	exitCode := int64(0)
	if _, ok := obj["exit_code"]; ok {
		hasExitCode = true
		exitCode = extractInt64(obj, "exit_code")
	}
	isErr, _ := obj["is_error"].(bool)
	statusVal := strings.ToLower(strings.TrimSpace(extractString(obj, "status")))

	summary := parseTestRunnerSummary(command, outText, hasExitCode, exitCode, isErr, statusVal)
	if summary != nil {
		c.testSummary = summary
	}
}

func (c *turnTimelineCollector) snapshot(fallbackNativeTurnID string) turnTimelineSnapshot {
	c.mu.Lock()
	defer c.mu.Unlock()

	ntid := strings.TrimSpace(c.nativeTurnID)
	if ntid == "" {
		ntid = strings.TrimSpace(fallbackNativeTurnID)
	}

	var planCopy []protocol.TurnPlanItem
	if len(c.plan) > 0 {
		planCopy = make([]protocol.TurnPlanItem, len(c.plan))
		copy(planCopy, c.plan)
	}

	var subagentsCopy []protocol.TurnSubagentItem
	if len(c.subagents) > 0 {
		subagentsCopy = make([]protocol.TurnSubagentItem, len(c.subagents))
		copy(subagentsCopy, c.subagents)
	}

	var testCopy *protocol.TurnTestSummary
	if c.testSummary != nil {
		cp := *c.testSummary
		testCopy = &cp
	}

	return turnTimelineSnapshot{
		nativeTurnID: ntid,
		plan:         planCopy,
		testSummary:  testCopy,
		subagents:    subagentsCopy,
	}
}

var (
	rePassedCount  = regexp.MustCompile(`(?i)\b(\d+)\s+passed\b`)
	reFailedCount  = regexp.MustCompile(`(?i)\b(\d+)\s+failed\b`)
	reSkippedCount = regexp.MustCompile(`(?i)\b(\d+)\s+skipped\b`)
	reGoPassLine   = regexp.MustCompile(`(?m)^---\s+PASS:\s`)
	reGoFailLine   = regexp.MustCompile(`(?m)^---\s+FAIL:\s`)
	reGoSkipLine   = regexp.MustCompile(`(?m)^---\s+SKIP:\s`)
	reGoOkPkg      = regexp.MustCompile(`(?m)^ok\s+\S+`)
	reGoFailPkg    = regexp.MustCompile(`(?m)^FAIL\s+\S+`)
)

func isTestRunnerCommand(cmd string) bool {
	lower := strings.ToLower(strings.TrimSpace(cmd))
	if lower == "" {
		return false
	}
	for _, needle := range []string{
		"go test",
		"pytest",
		"py.test",
		"vitest",
		"playwright",
		"npm test",
		"npm run test",
		"pnpm test",
		"yarn test",
		"jest",
		"cargo test",
		"bun test",
	} {
		if strings.Contains(lower, needle) {
			return true
		}
	}
	return false
}

func extractAnyText(v any) string {
	switch x := v.(type) {
	case string:
		return x
	case []any:
		var parts []string
		for _, item := range x {
			if s := extractAnyText(item); s != "" {
				parts = append(parts, s)
			}
		}
		return strings.Join(parts, "\n")
	case map[string]any:
		return extractString(x, "text", "content", "output", "stdout", "stderr", "message")
	default:
		return ""
	}
}

func parseTestRunnerSummary(
	command, output string,
	hasExitCode bool,
	exitCode int64,
	isErr bool,
	statusVal string,
) *protocol.TurnTestSummary {
	passed := 0
	failed := 0
	skipped := 0

	if m := rePassedCount.FindStringSubmatch(output); len(m) == 2 {
		passed, _ = strconv.Atoi(m[1])
	}
	if m := reFailedCount.FindStringSubmatch(output); len(m) == 2 {
		failed, _ = strconv.Atoi(m[1])
	}
	if m := reSkippedCount.FindStringSubmatch(output); len(m) == 2 {
		skipped, _ = strconv.Atoi(m[1])
	}

	if passed == 0 && failed == 0 && skipped == 0 {
		goPass := len(reGoPassLine.FindAllStringIndex(output, -1))
		goFail := len(reGoFailLine.FindAllStringIndex(output, -1))
		goSkip := len(reGoSkipLine.FindAllStringIndex(output, -1))
		if goPass > 0 || goFail > 0 || goSkip > 0 {
			passed, failed, skipped = goPass, goFail, goSkip
		} else {
			pkgOk := len(reGoOkPkg.FindAllStringIndex(output, -1))
			pkgFail := len(reGoFailPkg.FindAllStringIndex(output, -1))
			if pkgOk > 0 || pkgFail > 0 {
				passed, failed = pkgOk, pkgFail
			}
		}
	}

	failedExec := isErr || (hasExitCode && exitCode != 0) || statusVal == "error" || statusVal == "failed"
	trimmedOut := strings.TrimSpace(output)
	if passed == 0 && failed == 0 && skipped == 0 {
		if strings.EqualFold(trimmedOut, "PASS") || strings.Contains(trimmedOut, "\nPASS") {
			passed = 1
		} else if strings.EqualFold(trimmedOut, "FAIL") || strings.Contains(trimmedOut, "\nFAIL") || failedExec {
			failed = 1
		} else if hasExitCode && exitCode == 0 && trimmedOut != "" {
			passed = 1
		} else {
			return nil
		}
	}

	status := "passed"
	if failed > 0 || failedExec {
		status = "failed"
	}
	return &protocol.TurnTestSummary{
		Command: truncateTitle(command, 160),
		Passed:  passed,
		Failed:  failed,
		Skipped: skipped,
		Status:  status,
	}
}
