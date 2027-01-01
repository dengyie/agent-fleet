package agents

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"sync"
	"time"
	"unicode/utf8"

	"github.com/dengyie/agent-fleet/internal/protocol"
)

type agyUpdateStepsTracker struct {
	mu    sync.Mutex
	calls map[string]bool
}

func newAGYUpdateStepsTracker() *agyUpdateStepsTracker {
	return &agyUpdateStepsTracker{calls: make(map[string]bool)}
}

// Intercept checks whether u is an `update_steps` tool call.
// If intercepted is true, callers should emit planEntries (when non-nil) as a plan_update and drop the raw tool call.
func (t *agyUpdateStepsTracker) Intercept(sessionID string, u acpSessionUpdate) (intercepted bool, planEntries []map[string]any) {
	if u.Kind != "tool_call" && u.Kind != "tool_call_update" {
		return false, nil
	}
	key := sessionID + "\x00" + u.CallID
	t.mu.Lock()
	if u.Title == "Run update_steps" && (u.ToolKind == "" || u.ToolKind == "other") {
		t.calls[key] = true
	}
	tracked := t.calls[key]
	if tracked && (u.Status == "completed" || u.Status == "failed") {
		delete(t.calls, key)
	}
	t.mu.Unlock()

	if !tracked {
		return false, nil
	}
	return true, extractAGYUpdateSteps(u.RawInput)
}

func extractAGYUpdateSteps(rawInput json.RawMessage) []map[string]any {
	if len(rawInput) == 0 {
		return nil
	}
	var obj struct {
		Steps []struct {
			Title  string `json:"title"`
			Status string `json:"status"`
		} `json:"steps"`
	}
	if json.Unmarshal(rawInput, &obj) != nil || len(obj.Steps) == 0 {
		return nil
	}
	entries := make([]map[string]any, 0, len(obj.Steps))
	for _, s := range obj.Steps {
		if strings.TrimSpace(s.Title) == "" {
			continue
		}
		st := strings.TrimSpace(s.Status)
		switch strings.ToLower(st) {
		case "done", "completed":
			st = "completed"
		case "in_progress", "running":
			st = "in_progress"
		case "":
			st = "pending"
		}
		entries = append(entries, map[string]any{
			"content":  protocol.RedactText(acpBoundText(s.Title, 512)),
			"priority": "medium",
			"status":   st,
		})
	}
	return entries
}

// normalizedAGYToolCall captures t3code's normalizeAntigravityToolCall fields.
type normalizedAGYToolCall struct {
	Kind       string
	Status     string
	Title      string
	Command    string
	Cwd        string
	Output     string
	ExitCode   *int
	IsSubagent bool
	Subagent   map[string]any
}

func normalizeAntigravityToolCall(u acpSessionUpdate) normalizedAGYToolCall {
	out := normalizedAGYToolCall{
		Kind:   strings.TrimSpace(u.ToolKind),
		Status: strings.TrimSpace(u.Status),
		Title:  protocol.RedactText(acpBoundText(strings.TrimSpace(u.Title), 256)),
	}

	var inMap, outMap map[string]any
	if len(u.RawInput) > 0 {
		_ = json.Unmarshal(u.RawInput, &inMap)
	}
	if len(u.RawOutput) > 0 {
		_ = json.Unmarshal(u.RawOutput, &outMap)
	}

	if cmd := firstNonBlankField(u.RawInput, agyCommandInputKeys); cmd != "" {
		out.Command = protocol.RedactText(acpBoundText(strings.TrimSpace(cmd), agyToolTextLimit))
	} else if cmd := firstNonBlankField(u.RawOutput, agyCommandOutKeys); cmd != "" {
		out.Command = protocol.RedactText(acpBoundText(strings.TrimSpace(cmd), agyToolTextLimit))
	}
	if out.Kind == "" && out.Command != "" {
		out.Kind = "execute"
	}

	if cwd := firstNonBlankField(u.RawInput, agyCwdInputKeys); cwd != "" {
		out.Cwd = protocol.RedactText(acpBoundText(strings.TrimSpace(cwd), 512))
	} else if cwd := firstNonBlankField(u.RawOutput, agyCwdInputKeys); cwd != "" {
		out.Cwd = protocol.RedactText(acpBoundText(strings.TrimSpace(cwd), 512))
	}

	if outMap != nil {
		if combined := extractString(outMap, "combinedOutput", "combined_output"); combined != "" {
			out.Output = protocol.RedactText(boundToolTail(combined, agyToolTextLimit))
		}
		if ec, ok := extractIntField(outMap, "exitCode", "exit_code"); ok {
			out.ExitCode = &ec
		}
	}

	// Mirror t3code: agy reports run_command as `completed` even when the shell exits non-zero.
	if out.Kind == "execute" && out.Status == "completed" && out.ExitCode != nil && *out.ExitCode != 0 {
		out.Status = "failed"
	}

	// Format native swarm tool titles cleanly (mirrors t3code normalizeAntigravitySwarmToolPresentation).
	formatAGYSwarmTitle(&out, inMap)

	// Classify native subagent / swarm add launches.
	if classifyAGYSubagent(u, inMap, outMap) {
		out.IsSubagent = true
		subStatus := "running"
		switch out.Status {
		case "failed":
			subStatus = "failed"
		case "pending":
			subStatus = "pending"
		case "completed":
			subStatus = "completed"
		}
		out.Subagent = map[string]any{
			"native_task_id": u.CallID,
			"title":          out.Title,
			"status":         subStatus,
		}
		if outMap != nil {
			if cid := strings.TrimSpace(extractString(outMap, "conversation_id")); cid != "" {
				out.Subagent["child_session_id"] = cid
			}
			if m := strings.TrimSpace(extractString(outMap, "model")); m != "" {
				out.Subagent["model"] = m
			}
		}
		if inMap != nil {
			if m := strings.TrimSpace(extractString(inMap, "model")); m != "" && out.Subagent["model"] == nil {
				out.Subagent["model"] = m
			}
		}
	}

	return out
}

func formatAGYSwarmTitle(out *normalizedAGYToolCall, inMap map[string]any) {
	t := strings.TrimSpace(out.Title)
	cleanHandle := func(k string) string {
		if inMap == nil {
			return ""
		}
		return strings.TrimPrefix(strings.TrimSpace(extractString(inMap, k)), "@")
	}
	cleanChan := func(k string) string {
		if inMap == nil {
			return ""
		}
		return strings.TrimPrefix(strings.TrimSpace(extractString(inMap, k)), "#")
	}
	switch t {
	case "Running swarm", "Run swarm?", "Run swarm":
		action := strings.ToLower(strings.TrimSpace(extractString(inMap, "action")))
		name := cleanHandle("name")
		switch action {
		case "add":
			if name != "" {
				out.Title = "Add swarm worker @" + name
			} else {
				out.Title = "Add swarm worker"
			}
		case "kill":
			if name != "" {
				out.Title = "Stop swarm worker @" + name
			} else {
				out.Title = "Stop swarm worker"
			}
		case "status":
			out.Title = "Check swarm status"
		case "models":
			out.Title = "List swarm models"
		case "model":
			model := strings.TrimSpace(extractString(inMap, "model"))
			if name != "" && model != "" {
				out.Title = fmt.Sprintf("Switch @%s model to %s", name, model)
			} else {
				out.Title = "Switch swarm model"
			}
		case "title":
			title := strings.TrimSpace(extractString(inMap, "title"))
			if title != "" {
				out.Title = fmt.Sprintf(`Set swarm title "%s"`, title)
			} else {
				out.Title = "Set swarm title"
			}
		case "join":
			if sw := strings.TrimSpace(extractString(inMap, "swarm")); sw != "" {
				out.Title = "Join swarm " + sw
			} else {
				out.Title = "Join swarm"
			}
		}
	case "Running post_message", "Run post_message?", "Run post_message":
		if ch := cleanChan("channel"); ch != "" && ch != "main" {
			out.Title = "Post to #" + ch
		} else {
			out.Title = "Post to swarm board"
		}
	case "Running read_board", "Run read_board?", "Run read_board":
		if ch := cleanChan("channel"); ch != "" && ch != "main" && ch != "*" {
			out.Title = "Read #" + ch
		} else {
			out.Title = "Read swarm board"
		}
	case "Running swarm_wait", "Run swarm_wait?", "Run swarm_wait":
		out.Kind = "think"
		out.Title = "Wait for swarm board"
	}
}

func classifyAGYSubagent(u acpSessionUpdate, inMap, _ map[string]any) bool {
	if u.ToolKind != "" && u.ToolKind != "other" {
		return false
	}
	if u.Meta != nil {
		if isMCP, _ := u.Meta["is_mcp_tool_call"].(bool); isMCP {
			return false
		}
	}
	if agySubagentTitles[strings.TrimSpace(u.Title)] {
		return true
	}
	title := strings.TrimSpace(u.Title)
	if title == "Running swarm" || title == "Run swarm?" || title == "Run swarm" {
		if inMap != nil && strings.EqualFold(strings.TrimSpace(extractString(inMap, "action")), "add") {
			return true
		}
	}
	return false
}

func extractIntField(m map[string]any, keys ...string) (int, bool) {
	for _, k := range keys {
		v, exists := m[k]
		if !exists || v == nil {
			continue
		}
		switch n := v.(type) {
		case float64:
			return int(n), true
		case int:
			return n, true
		case int64:
			return int(n), true
		case json.Number:
			if i, err := n.Int64(); err == nil {
				return int(i), true
			}
		}
	}
	return 0, false
}

func boundToolTail(text string, limit int) string {
	if len(text) <= limit {
		return text
	}
	start := len(text) - limit
	for start < len(text) && !utf8.RuneStart(text[start]) {
		start++
	}
	return "[Earlier output truncated]\n\n" + text[start:]
}

// agyReadRepair mirrors t3code's makeAntigravityReadRepair():
// agy never completes a subagent's `client_view_file` call and later fails open calls on unrelated errors.
type agyReadRepair struct {
	mu            sync.Mutex
	openReads     map[string]*agyOpenRead
	earlyOutcomes []agyEarlyReadOutcome
}

type agyOpenRead struct {
	path      string
	sessionID string
	outcome   string // "" | "served" | "refused"
}

type agyEarlyReadOutcome struct {
	path    string
	outcome string
}

func newAGYReadRepair() *agyReadRepair {
	return &agyReadRepair{openReads: make(map[string]*agyOpenRead)}
}

func (r *agyReadRepair) Reset() {
	r.mu.Lock()
	r.openReads = make(map[string]*agyOpenRead)
	r.earlyOutcomes = nil
	r.mu.Unlock()
}

func (r *agyReadRepair) Attempted(path string, served bool) (sessionID, toolCallID string, completed bool) {
	outcome := "refused"
	if served {
		outcome = "served"
	}
	r.mu.Lock()
	defer r.mu.Unlock()
	for id, open := range r.openReads {
		if open.path != path || open.outcome != "" {
			continue
		}
		open.outcome = outcome
		if served {
			return open.sessionID, id, true
		}
		return "", "", false
	}
	r.earlyOutcomes = append(r.earlyOutcomes, agyEarlyReadOutcome{path: path, outcome: outcome})
	return "", "", false
}

func (r *agyReadRepair) Repair(sessionID string, u acpSessionUpdate) acpSessionUpdate {
	if u.Kind != "tool_call" && u.Kind != "tool_call_update" {
		return u
	}
	r.mu.Lock()
	defer r.mu.Unlock()

	if agyClientReadTitles[strings.TrimSpace(u.Title)] {
		var targetPath string
		if len(u.Locations) > 0 && u.Locations[0].Path != "" {
			targetPath = u.Locations[0].Path
		} else {
			targetPath = firstNonBlankField(u.RawInput, []string{"absolute_path", "AbsolutePath", "path"})
		}
		if targetPath != "" {
			if _, exists := r.openReads[u.CallID]; !exists {
				var earlyOutcome string
				for i, eo := range r.earlyOutcomes {
					if eo.path == targetPath {
						earlyOutcome = eo.outcome
						r.earlyOutcomes = append(r.earlyOutcomes[:i], r.earlyOutcomes[i+1:]...)
						break
					}
				}
				r.openReads[u.CallID] = &agyOpenRead{
					path:      targetPath,
					sessionID: sessionID,
					outcome:   earlyOutcome,
				}
			}
		}
	}

	read, tracked := r.openReads[u.CallID]
	if !tracked {
		return u
	}
	if u.Status == "pending" || u.Status == "in_progress" {
		if read.outcome == "served" {
			u.Status = "completed"
		}
		return u
	}
	if u.Status == "completed" || u.Status == "failed" {
		delete(r.openReads, u.CallID)
		if u.Status == "failed" && read.outcome == "served" {
			u.Status = "completed"
			u.RawOutput = nil
		}
	}
	return u
}

// readAntigravityClientTextFile mirrors t3code's AntigravityClientFiles.ts:
// resolves all symlinks before verifying workspace containment, rejects >8MiB or binary files,
// and applies 1-indexed line/limit slicing.
func readAntigravityClientTextFile(cwd string, allowedRoots []string, req acpReadTextFileParams) (string, error) {
	resolved, err := resolveClientFilePath(cwd, allowedRoots, req.Path)
	if err != nil {
		return "", err
	}
	info, err := os.Stat(resolved)
	if err != nil {
		return "", &acpRPCError{Code: -32002, Message: fmt.Sprintf("File '%s' not found.", req.Path)}
	}
	if !info.Mode().IsRegular() || info.Size() > agyClientFileMaxBytes {
		return "", &acpRPCError{Code: -32602, Message: fmt.Sprintf("File '%s' is not a readable text file under %d bytes.", req.Path, agyClientFileMaxBytes)}
	}
	data, err := os.ReadFile(resolved)
	if err != nil {
		return "", &acpRPCError{Code: -32603, Message: fmt.Sprintf("Could not read '%s'.", req.Path)}
	}
	if !utf8.Valid(data) {
		return "", &acpRPCError{Code: -32602, Message: fmt.Sprintf("File '%s' is not a UTF-8 text file.", req.Path)}
	}
	if bytes.IndexByte(data, 0) >= 0 {
		return "", &acpRPCError{Code: -32602, Message: fmt.Sprintf("File '%s' contains binary data.", req.Path)}
	}
	text := string(data)
	if req.Line == nil && req.Limit == nil {
		return text, nil
	}
	lines := strings.Split(text, "\n")
	start := 0
	if req.Line != nil && *req.Line > 1 {
		start = *req.Line - 1
	}
	if start > len(lines) {
		start = len(lines)
	}
	end := len(lines)
	if req.Limit != nil {
		lim := *req.Limit
		if lim < 0 {
			lim = 0
		}
		if start+lim < end {
			end = start + lim
		}
	}
	return strings.Join(lines[start:end], "\n"), nil
}

func resolveClientFilePath(cwd string, allowedRoots []string, requestPath string) (string, error) {
	outside := &acpRPCError{Code: -32602, Message: fmt.Sprintf("Path '%s' is outside the session workspace.", requestPath)}
	reqPath := strings.TrimSpace(requestPath)
	if reqPath == "" || strings.ContainsRune(reqPath, 0) {
		return "", outside
	}
	var candidate string
	if filepath.IsAbs(reqPath) {
		candidate = filepath.Clean(reqPath)
	} else if strings.TrimSpace(cwd) != "" {
		candidate = filepath.Clean(filepath.Join(cwd, reqPath))
	} else {
		return "", outside
	}

	real, ok := agyCanonicalPathForContainment(candidate)
	if !ok {
		return "", outside
	}

	for _, root := range allowedRoots {
		if strings.TrimSpace(root) == "" {
			continue
		}
		realRoot, rOk := agyCanonicalPathForContainment(root)
		if !rOk {
			continue
		}
		if isSubpathOrEqual(realRoot, real) {
			return real, nil
		}
	}
	return "", outside
}

// legacyAntigravityFamily mirrors t3code's legacyAntigravityFamily():
// maps a runtime 1.3 model ID (e.g. `gemini-3.8-flash-high`) to the longest matching listed 1.4+ family.
func legacyAntigravityFamily(listed []string, model string) string {
	best := ""
	for _, family := range listed {
		if strings.HasPrefix(model, family+"-") && len(family) > len(best) {
			best = family
		}
	}
	return best
}

// readAntigravityProfileMCPNames mirrors t3code's readAntigravityProfileMcpNames():
// lists enabled MCP server names declared in <geminiHome>/config/mcp_config.json.
func readAntigravityProfileMCPNames(geminiHome string) []string {
	cfgPath := filepath.Join(geminiHome, "config", "mcp_config.json")
	raw, err := os.ReadFile(cfgPath)
	if err != nil {
		return nil
	}
	var cfg struct {
		MCPServers map[string]struct {
			Disabled bool `json:"disabled"`
		} `json:"mcpServers"`
	}
	if json.Unmarshal(raw, &cfg) != nil {
		return nil
	}
	var names []string
	for name, srv := range cfg.MCPServers {
		if !srv.Disabled && strings.TrimSpace(name) != "" {
			names = append(names, name)
		}
	}
	sort.Strings(names)
	return names
}

// waitForAntigravityProfileMCPServers mirrors t3code's waitForAntigravityProfileMcpServers():
// agy registers profile MCP tools asynchronously; reads the LS HTTP port from `--log-file`
// and polls GetMcpServerStates until all enabled profile MCP servers settle (up to 10s).
func waitForAntigravityProfileMCPServers(ctx context.Context, geminiHome, logFile string) {
	if strings.TrimSpace(logFile) == "" {
		return
	}
	names := readAntigravityProfileMCPNames(geminiHome)
	if len(names) == 0 {
		return
	}

	waitCtx, cancel := context.WithTimeout(ctx, agyProfileMCPWaitLimit)
	defer cancel()

	client := &http.Client{
		Timeout: 2 * time.Second,
		CheckRedirect: func(*http.Request, []*http.Request) error {
			return http.ErrUseLastResponse
		},
	}

	ticker := time.NewTicker(250 * time.Millisecond)
	defer ticker.Stop()

	for {
		port := extractAGYLSPortFromLog(logFile)
		if port > 0 && checkAGYMCPStatesSettled(waitCtx, client, port, names) {
			return
		}
		select {
		case <-waitCtx.Done():
			return
		case <-ticker.C:
		}
	}
}

func extractAGYLSPortFromLog(logFile string) int {
	data, err := os.ReadFile(logFile)
	if err != nil {
		return 0
	}
	m := agyLSPortRE.FindSubmatch(data)
	if len(m) != 2 {
		return 0
	}
	port, err := strconv.Atoi(string(m[1]))
	if err != nil || port < 1 || port > 65535 {
		return 0
	}
	return port
}

func checkAGYMCPStatesSettled(ctx context.Context, client *http.Client, port int, expected []string) bool {
	endpoint := fmt.Sprintf("http://127.0.0.1:%d/exa.language_server_pb.LanguageServerService/GetMcpServerStates", port)
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, endpoint, strings.NewReader("{}"))
	if err != nil {
		return true
	}
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Connect-Protocol-Version", "1")
	resp, err := client.Do(req)
	if err != nil {
		return false
	}
	defer resp.Body.Close()
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return false
	}
	body, err := io.ReadAll(io.LimitReader(resp.Body, 256*1024))
	if err != nil {
		return true
	}
	var parsed struct {
		States []struct {
			Spec struct {
				ServerName string `json:"serverName"`
			} `json:"spec"`
			Status string `json:"status"`
		} `json:"states"`
	}
	if json.Unmarshal(body, &parsed) != nil {
		return true
	}
	settled := make(map[string]bool, len(parsed.States))
	for _, st := range parsed.States {
		if agyTerminalMCPStatuses[st.Status] {
			settled[st.Spec.ServerName] = true
		}
	}
	for _, name := range expected {
		if !settled[name] {
			return false
		}
	}
	return true
}
