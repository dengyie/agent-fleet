package agents

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"sync"
	"time"
	"unicode/utf8"

	"github.com/dengyie/agent-fleet/internal/protocol"
)

const (
	agyClientFileMaxBytes  = 8 * 1024 * 1024
	agyToolTextLimit       = 8_000
	agyWarningTextLimit    = 512
	agyQuestionLabelLimit  = 512
	agySecurityWarningKey  = "agy.security.warning"
	agyNoBrowserErrPrefix  = "No browser is available here"
	agyProfileMCPWaitLimit = 10 * time.Second
)

var (
	agyVersionRE     = regexp.MustCompile(`^(?:v|agy_acp_server_)?(\d+)\.(\d+)\.(\d+)`)
	agyAskQuestionRE = regexp.MustCompile(`^q(\d+)$`)
	agyLSPortRE      = regexp.MustCompile(`(?m)^I.* server\.go:\d+\] Language server listening on random port at (\d+) for HTTP\r?$`)

	agyOpenModelAccessRelease = [3]int{1, 5, 1}
	agyPromptSteeringRelease  = [3]int{1, 5, 0}
	agyUsageMinRelease        = [3]int{1, 5, 22}

	agyCommandInputKeys = []string{"CommandLine", "command_line", "commandLine", "command"}
	agyCommandOutKeys   = []string{"commandLine", "command_line"}
	agyCwdInputKeys     = []string{"Cwd", "WorkingDirectory", "working_dir", "workingDir", "cwd"}
	agyEditPathKeys     = []string{"TargetFile", "target_file", "AbsolutePath", "absolute_path", "Path"}
	agyReadPathKeys     = []string{"AbsolutePath", "absolute_path", "Path", "File", "DirectoryPath"}

	agySubagentTitles = map[string]bool{
		"Running start_subagent":  true,
		"Run start_subagent?":     true,
		"Running invoke_subagent": true,
		"Run invoke_subagent?":    true,
		"Run invoke_subagent":     true,
	}
	agyClientReadTitles = map[string]bool{
		"Running client_view_file": true,
		"Run client_view_file?":    true,
	}
	agyScheduleTitles = map[string]bool{
		"Run schedule":     true,
		"Running schedule": true,
	}
	agyTerminalMCPStatuses = map[string]bool{
		"MCP_SERVER_STATUS_READY":             true,
		"MCP_SERVER_STATUS_ERROR":             true,
		"MCP_SERVER_STATUS_DISABLED_BY_ADMIN": true,
	}
)

// parseAntigravityVersion parses semver strings including `v1.5.27` and `agy_acp_server_1.5.1`.
func parseAntigravityVersion(raw string) ([3]int, bool) {
	m := agyVersionRE.FindStringSubmatch(strings.TrimSpace(raw))
	if len(m) != 4 {
		return [3]int{}, false
	}
	maj, err1 := strconv.Atoi(m[1])
	min, err2 := strconv.Atoi(m[2])
	pat, err3 := strconv.Atoi(m[3])
	if err1 != nil || err2 != nil || err3 != nil {
		return [3]int{}, false
	}
	return [3]int{maj, min, pat}, true
}

func compareAntigravityVersions(a, b [3]int) int {
	for i := 0; i < 3; i++ {
		if a[i] != b[i] {
			if a[i] < b[i] {
				return -1
			}
			return 1
		}
	}
	return 0
}

// antigravityServesAllClients returns true when the reported version is >= 1.5.1 (or unversioned).
func antigravityServesAllClients(version string) bool {
	v, ok := parseAntigravityVersion(version)
	if !ok {
		return true
	}
	return compareAntigravityVersions(v, agyOpenModelAccessRelease) >= 0
}

// antigravitySteersWithPrompt mirrors t3code: agy >= 1.5.0 accepts a concurrent session/prompt
// as a live mid-turn steer without cancelling running subagents.
func antigravitySteersWithPrompt(init acpInitializeResult) bool {
	v, ok := parseAntigravityVersion(init.AgentInfo.Version)
	return ok && compareAntigravityVersions(v, agyPromptSteeringRelease) >= 0
}

// antigravityUsageSupported returns true when version is >= 1.5.22 (or unversioned).
func antigravityUsageSupported(version string) bool {
	v, ok := parseAntigravityVersion(version)
	if !ok {
		return true
	}
	return compareAntigravityVersions(v, agyUsageMinRelease) >= 0
}

// antigravityAppendsSystemPrompt checks `_meta.antigravity.systemPrompt.append === true`.
func antigravityAppendsSystemPrompt(init acpInitializeResult) bool {
	if init.AgentCapabilities.Meta == nil {
		return false
	}
	ext, ok := init.AgentCapabilities.Meta["antigravity"].(map[string]any)
	if !ok {
		return false
	}
	sp, ok := ext["systemPrompt"].(map[string]any)
	if !ok {
		return false
	}
	v, _ := sp["append"].(bool)
	return v
}

// isAntigravitySignInRequiredError mirrors t3code's isAntigravitySignInRequiredError().
func isAntigravitySignInRequiredError(err error) bool {
	if err == nil {
		return false
	}
	var rpcErr *acpRPCError
	if errors.As(err, &rpcErr) {
		if rpcErr.Code == -32000 {
			return true
		}
		if rpcErr.Code == -32603 && strings.HasPrefix(rpcErr.Message, agyNoBrowserErrPrefix) {
			return true
		}
	}
	return strings.Contains(err.Error(), AntigravitySignInRequiredMessage)
}

// normalizeAGYRuntimeMode maps AgentFleet/T3 mode aliases into canonical runtime modes.
func normalizeAGYRuntimeMode(mode string) string {
	switch strings.ToLower(strings.TrimSpace(mode)) {
	case "", "yolo", "full-access", "full_access", "bypass":
		return "full-access"
	case "default", "approval-required", "confirm", "ask":
		return "approval-required"
	case "auto-accept-edits", "auto_accept_edits", "accept-edits", "accept_edits", "auto_edit", "code":
		return "auto-accept-edits"
	case "auto":
		return "auto"
	case "plan":
		return "plan"
	default:
		return strings.TrimSpace(mode)
	}
}

// antigravitySessionMode mirrors t3code's antigravitySessionMode():
// agy rejects `yolo` and `auto_edit`, and rejects `auto` when not advertised in availableModes.
// Keeping the ACP session in `default` lets the client enforce live policy via request_permission
// without restarting the session.
func antigravitySessionMode(requestedMode string, availableModes []string) (sessionModeID string, shouldSet bool) {
	raw := strings.TrimSpace(requestedMode)
	if raw == "" {
		return "", false
	}
	hasMode := func(id string) bool {
		for _, m := range availableModes {
			if m == id {
				return true
			}
		}
		return false
	}
	canonical := normalizeAGYRuntimeMode(raw)
	switch canonical {
	case "full-access", "auto-accept-edits":
		// Keep agy in default; enforce policy client-side on session/request_permission.
		if hasMode("default") {
			return "default", true
		}
		return "", false
	case "auto":
		if hasMode("auto") {
			return "auto", true
		}
		if hasMode("default") {
			return "default", true
		}
		return "", false
	case "approval-required":
		if hasMode("default") {
			return "default", true
		}
		return "", false
	case "plan":
		if hasMode("plan") {
			return "plan", true
		}
		return "", false
	default:
		// Pass through literal advertised modes (e.g., custom test fixture modes).
		if hasMode(raw) {
			return raw, true
		}
		return raw, true
	}
}

// antigravityPermissionDisposition decides whether a permission request should be auto-allowed
// or forwarded to the human operator, mirroring t3code's clientPolicy.ts + AntigravityAcpSupport.ts.
// In `auto-accept-edits` mode, edits are ONLY auto-allowed when every changed path is verified
// strictly inside `cwd` after symlink canonicalization (unknown or outside-workspace edits fall back to "ask").
func antigravityPermissionDisposition(runtimeMode, cwd string, req acpRequestPermissionParams) string {
	if isAntigravityUserInputRequest(req) {
		return "ask"
	}
	kind := strings.ToLower(strings.TrimSpace(req.ToolCall.Kind))
	if req.Subject != nil && strings.EqualFold(strings.TrimSpace(req.Subject.Type), "command") {
		kind = "execute"
	}
	switch normalizeAGYRuntimeMode(runtimeMode) {
	case "full-access":
		return "allow"
	case "auto-accept-edits":
		// t3code clientPolicy.ts: read/search/think never ask; file mutations stay
		// in the workspace are auto-accepted; all other kinds fall back to ask.
		if kind == "read" || kind == "search" || kind == "think" {
			return "allow"
		}
		if kind == "edit" || kind == "delete" || kind == "move" {
			if agyToolCallPathsWithinRoot(req.ToolCall, cwd) {
				return "allow"
			}
			return "ask"
		}
		return "ask"
	case "auto":
		// agy's native Auto mode already filtered safe actions; anything it sends asks the user.
		return "ask"
	default:
		return "ask"
	}
}

// agyToolCallPathsWithinRoot mirrors t3code's acpChangedPathsOfToolCall + acpCanonicalPathForContainment:
// returns true ONLY if at least one checkable path is named and EVERY changed path resolves inside cwd.
func agyToolCallPathsWithinRoot(tc acpPermissionToolCall, cwd string) bool {
	if strings.TrimSpace(cwd) == "" {
		return false
	}
	realRoot, ok := agyCanonicalPathForContainment(cwd)
	if !ok {
		return false
	}

	paths := make([]string, 0, len(tc.Locations)+2)
	seen := make(map[string]bool)
	addPath := func(raw string) bool {
		if !agyIsCheckablePath(raw) {
			return false
		}
		if !seen[raw] {
			seen[raw] = true
			paths = append(paths, raw)
		}
		return true
	}

	for _, loc := range tc.Locations {
		if !addPath(loc.Path) {
			return false
		}
	}
	if len(tc.RawInput) > 0 {
		var m map[string]any
		if json.Unmarshal(tc.RawInput, &m) == nil {
			for _, key := range []string{"path", "filePath", "file_path", "TargetFile", "target_file", "AbsolutePath", "absolute_path", "Path"} {
				if val, exists := m[key]; exists && val != nil {
					s, isStr := val.(string)
					if !isStr || !addPath(s) {
						return false
					}
				}
			}
		}
	}
	if len(paths) == 0 || len(paths) > 256 {
		return false
	}

	for _, p := range paths {
		candidate := p
		if !filepath.IsAbs(candidate) {
			candidate = filepath.Join(cwd, candidate)
		}
		resolved, ok := agyCanonicalPathForContainment(candidate)
		if !ok || !isSubpathOrEqual(realRoot, resolved) {
			return false
		}
	}
	return true
}

func agyIsCheckablePath(value string) bool {
	if strings.TrimSpace(value) == "" || strings.ContainsRune(value, 0) {
		return false
	}
	if filepath.IsAbs(value) {
		return true
	}
	if strings.HasPrefix(value, "~") {
		return false
	}
	// Reject URL schemes or drive-relative prefixes when not recognized as absolute.
	if idx := strings.IndexByte(value, ':'); idx > 0 {
		return false
	}
	if filepath.Separator == '/' && strings.ContainsRune(value, '\\') {
		return false
	}
	return true
}

// agyCanonicalPathForContainment mirrors t3code's acpCanonicalPathForContainment():
// canonicalizes the deepest existing ancestor (walking up ONLY past ENOENT, never past dangling
// symlinks or permission errors) so symlinks above non-existent paths cannot escape containment.
func agyCanonicalPathForContainment(target string) (string, bool) {
	if strings.TrimSpace(target) == "" || strings.ContainsRune(target, 0) {
		return "", false
	}
	candidate := filepath.Clean(target)
	var missingSuffix []string
	for {
		real, err := filepath.EvalSymlinks(candidate)
		if err == nil {
			parts := append([]string{filepath.Clean(real)}, missingSuffix...)
			return filepath.Clean(filepath.Join(parts...)), true
		}
		if !os.IsNotExist(err) {
			return "", false
		}
		// Reject dangling symlinks (Lstat succeeds on a dangling symlink whereas EvalSymlinks returns ENOENT).
		if _, lErr := os.Lstat(candidate); lErr == nil || !os.IsNotExist(lErr) {
			return "", false
		}
		parent := filepath.Dir(candidate)
		if parent == candidate {
			return "", false
		}
		missingSuffix = append([]string{filepath.Base(candidate)}, missingSuffix...)
		candidate = parent
	}
}

// safeAGYErrorMessage mirrors t3code's AntigravityAuth.safeAuthFailure & refreshFailureDetail:
// classifies known upstream ACP errors into clean, user-safe messages without leaking raw frames.
func safeAGYErrorMessage(err error) string {
	if err == nil {
		return ""
	}
	if isAntigravitySignInRequiredError(err) {
		return AntigravitySignInRequiredMessage
	}
	var rpcErr *acpRPCError
	if errors.As(err, &rpcErr) {
		if strings.Contains(rpcErr.Message, "SUBSCRIPTION_REQUIRED") {
			return "Google requires an eligible Antigravity subscription for this account."
		}
		lower := strings.ToLower(rpcErr.Message)
		if strings.Contains(lower, "access_denied") || strings.Contains(lower, "denied access") || strings.Contains(lower, "cancelled") {
			return "Google sign-in was not approved. Start sign-in again."
		}
		if rpcErr.Method == "session/new" && rpcErr.Code == -32603 {
			return "Antigravity authenticated, but could not initialize a session or load models."
		}
		if strings.Contains(string(rpcErr.Data), "python-socks is required to use a SOCKS proxy") {
			return "Antigravity reported: python-socks is required to use a SOCKS proxy."
		}
	}
	return ""
}

// antigravityToolOutlivesPrompt mirrors t3code's AntigravityProtocol.ts:
// non-daemon execute commands and `schedule` tools continue running after session/prompt returns.
func antigravityToolOutlivesPrompt(kind, title string, rawInput json.RawMessage) bool {
	if agyScheduleTitles[strings.TrimSpace(title)] {
		return true
	}
	if strings.ToLower(strings.TrimSpace(kind)) != "execute" {
		return false
	}
	if len(rawInput) > 0 {
		var m map[string]any
		if json.Unmarshal(rawInput, &m) == nil {
			if isDaemon, _ := m["IsDaemon"].(bool); isDaemon {
				return false
			}
		}
	}
	return true
}

// sanitizeAGYToolPayload mirrors t3code's sanitizeAntigravityToolPayload():
// recursively bounds nodes (512), text (64 KiB), drops inline data:image/* URIs, and strips toolSummary.
func sanitizeAGYToolPayload(raw json.RawMessage) any {
	if len(raw) == 0 {
		return nil
	}
	clean := protocol.RedactJSON(raw)
	var v any
	if json.Unmarshal(clean, &v) != nil {
		return nil
	}
	budget := agyToolSanitizeBudget{nodes: 512, text: 64_000}
	return sanitizeAGYValue(v, &budget, 0, "")
}

type agyToolSanitizeBudget struct {
	nodes int
	text  int
}

func sanitizeAGYValue(v any, b *agyToolSanitizeBudget, depth int, field string) any {
	if depth > 12 || b.nodes <= 0 {
		return nil
	}
	b.nodes--
	switch val := v.(type) {
	case string:
		if strings.HasPrefix(strings.ToLower(val), "data:image/") || b.text <= 0 {
			return nil
		}
		lim := min(agyToolTextLimit, b.text)
		var out string
		switch field {
		case "CommandLine", "command_line", "commandLine", "command":
			if len(val) > lim {
				out = acpBoundText(val, lim) + "\n\n[Command truncated]"
			} else {
				out = val
			}
		case "aggregatedOutput", "combinedOutput", "combined_output", "output", "text":
			out = boundToolTail(val, lim)
		default:
			out = boundToolTail(val, lim)
		}
		b.text -= len(out)
		return out
	case []any:
		res := make([]any, 0, len(val))
		for _, elem := range val {
			if b.nodes <= 0 {
				break
			}
			if s := sanitizeAGYValue(elem, b, depth+1, ""); s != nil {
				res = append(res, s)
			}
		}
		return res
	case map[string]any:
		res := make(map[string]any, len(val))
		for k, elem := range val {
			if b.nodes <= 0 {
				break
			}
			if k == "toolSummary" {
				continue
			}
			if val["type"] == "image" && (k == "data" || k == "blob") {
				continue
			}
			if (k == "formatted_output" || k == "formattedOutput") && (elem == val["combinedOutput"] || elem == val["combined_output"]) {
				continue
			}
			if s := sanitizeAGYValue(elem, b, depth+1, k); s != nil {
				res[k] = s
			}
		}
		return res
	default:
		return v
	}
}

func normalizeACPPermissionText(s string) string {
	s = strings.ToLower(strings.TrimSpace(s))
	return strings.ReplaceAll(s, "\u2019", "'")
}

func isNegativeACPPermissionKind(kind string) bool {
	k := normalizeACPPermissionText(kind)
	if k == "" {
		return false
	}
	for _, tok := range []string{"reject", "deny", "cancel", "disallow", "decline", "refuse", "block", "forbid"} {
		if strings.Contains(k, tok) {
			return true
		}
	}
	return false
}

func isNegativeACPPermissionName(name string) bool {
	n := normalizeACPPermissionText(name)
	if n == "" {
		return false
	}
	for _, tok := range []string{
		"reject",
		"deny",
		"cancel",
		"disallow",
		"disapprove",
		"don't",
		"dont",
		"do not",
		"never",
		"decline",
		"refuse",
		"block",
		"forbid",
		"not ",
	} {
		if strings.Contains(n, tok) {
			return true
		}
	}
	return strings.HasSuffix(n, " not") || n == "not"
}

// selectAllowOnceOption picks the preferred allow option for client-policy auto-approval.
func selectAllowOnceOption(options []acpPermissionOption) (string, bool) {
	for _, opt := range options {
		if strings.EqualFold(strings.TrimSpace(opt.Kind), "allow_once") && validACPIdentity(opt.OptionID) {
			return opt.OptionID, true
		}
	}
	for _, opt := range options {
		if !validACPIdentity(opt.OptionID) || isNegativeACPPermissionKind(opt.Kind) || isNegativeACPPermissionName(opt.Name) {
			continue
		}
		if strings.EqualFold(strings.TrimSpace(opt.OptionID), "allow_once") || strings.Contains(normalizeACPPermissionText(opt.Name), "allow once") {
			return opt.OptionID, true
		}
	}
	for _, opt := range options {
		if strings.EqualFold(strings.TrimSpace(opt.Kind), "allow_always") && validACPIdentity(opt.OptionID) {
			return opt.OptionID, true
		}
	}
	for _, opt := range options {
		if !validACPIdentity(opt.OptionID) || isNegativeACPPermissionKind(opt.Kind) || isNegativeACPPermissionName(opt.Name) {
			continue
		}
		kind := normalizeACPPermissionText(opt.Kind)
		if strings.HasPrefix(kind, "allow") {
			return opt.OptionID, true
		}
	}
	for _, opt := range options {
		if !validACPIdentity(opt.OptionID) || isNegativeACPPermissionKind(opt.Kind) || isNegativeACPPermissionName(opt.Name) {
			continue
		}
		name := normalizeACPPermissionText(opt.Name)
		if strings.Contains(name, "allow") || strings.Contains(name, "proceed") || strings.Contains(name, "approve") {
			return opt.OptionID, true
		}
	}
	return "", false
}

// isAntigravityUserInputRequest mirrors t3code: native questions share session/request_permission
// with toolCallId prefixed by `interaction_`.
func isAntigravityUserInputRequest(req acpRequestPermissionParams) bool {
	return strings.HasPrefix(req.ToolCall.ToolCallID, "interaction_")
}

func antigravitySecurityWarning(opt acpPermissionOption) string {
	if opt.Meta == nil {
		return ""
	}
	rawWarn, ok := opt.Meta[agySecurityWarningKey].(map[string]any)
	if !ok {
		return ""
	}
	text := strings.TrimSpace(extractString(rawWarn, "message", "title"))
	if text == "" {
		return ""
	}
	if len(text) > agyWarningTextLimit {
		return acpBoundText(text, agyWarningTextLimit-3) + "..."
	}
	return text
}

func firstNonBlankField(raw json.RawMessage, keys []string) string {
	if len(raw) == 0 {
		return ""
	}
	var m map[string]any
	if json.Unmarshal(raw, &m) != nil {
		return ""
	}
	for _, k := range keys {
		if s, ok := m[k].(string); ok && strings.TrimSpace(s) != "" {
			return s
		}
	}
	return ""
}

// antigravityApprovalPrompt mirrors t3code's antigravityApprovalPresentation():
// surfaces verbatim command line or target file path when available.
func antigravityApprovalPrompt(req acpRequestPermissionParams) string {
	if req.Subject != nil && req.Subject.Type == "command" && strings.TrimSpace(req.Subject.Command) != "" {
		return strings.TrimSpace(req.Subject.Command)
	}
	if cmd := firstNonBlankField(req.ToolCall.RawInput, agyCommandInputKeys); cmd != "" {
		return cmd
	}
	if cmd := firstNonBlankField(req.ToolCall.RawOutput, agyCommandOutKeys); cmd != "" {
		return cmd
	}
	kind := strings.ToLower(strings.TrimSpace(req.ToolCall.Kind))
	if len(req.ToolCall.Locations) > 0 && strings.TrimSpace(req.ToolCall.Locations[0].Path) != "" {
		if kind == "read" {
			return "Read " + req.ToolCall.Locations[0].Path
		}
		return req.ToolCall.Locations[0].Path
	}
	if kind == "edit" || kind == "delete" || kind == "move" {
		if p := firstNonBlankField(req.ToolCall.RawInput, agyEditPathKeys); p != "" {
			return p
		}
	}
	if kind == "read" {
		if p := firstNonBlankField(req.ToolCall.RawInput, agyReadPathKeys); p != "" {
			return "Read " + p
		}
	}
	return strings.TrimSpace(req.ToolCall.Title)
}

// extractAntigravityElicitationQuestion parses agy's `ask_question` ACP elicitation form:
// fields are `qN` (lexically ordered as q1, q10, q2 -> numerically sorted) with optional `qN_other`.
type agyElicitationField struct {
	ID          string
	Title       string
	MultiSelect bool
	AllowOther  bool
	Options     []protocol.QuestionOption
}

func extractAntigravityElicitationFields(params acpElicitationParams) ([]agyElicitationField, bool) {
	if params.Mode != "form" || params.RequestedSchema == nil {
		return nil, false
	}
	props, ok := params.RequestedSchema["properties"].(map[string]any)
	if !ok || len(props) == 0 {
		return nil, false
	}

	foldedOther := make(map[string]bool)
	for key, val := range props {
		if !strings.HasSuffix(key, "_other") {
			continue
		}
		fieldMap, ok := val.(map[string]any)
		if !ok {
			continue
		}
		if fieldMap["type"] == "string" && fieldMap["title"] == "Other" {
			baseID := strings.TrimSuffix(key, "_other")
			if _, hasBase := props[baseID]; hasBase {
				foldedOther[baseID] = true
			}
		}
	}

	var keys []string
	allQ := true
	for key := range props {
		if strings.HasSuffix(key, "_other") && foldedOther[strings.TrimSuffix(key, "_other")] {
			continue
		}
		keys = append(keys, key)
		if !agyAskQuestionRE.MatchString(key) {
			allQ = false
		}
	}
	if len(keys) == 0 {
		return nil, false
	}
	if allQ {
		sort.Slice(keys, func(i, j int) bool {
			ni, _ := strconv.Atoi(keys[i][1:])
			nj, _ := strconv.Atoi(keys[j][1:])
			return ni < nj
		})
	} else {
		sort.Strings(keys)
	}

	fields := make([]agyElicitationField, 0, len(keys))
	for _, key := range keys {
		fm, ok := props[key].(map[string]any)
		if !ok {
			continue
		}
		title := strings.TrimSpace(extractString(fm, "description", "title"))
		if title == "" {
			title = key
		}
		f := agyElicitationField{
			ID:         key,
			Title:      title,
			AllowOther: foldedOther[key],
		}
		fType, _ := fm["type"].(string)
		if fType == "array" {
			f.MultiSelect = true
			if items, ok := fm["items"].(map[string]any); ok {
				f.Options = parseSchemaChoices(items)
			}
		} else {
			f.Options = parseSchemaChoices(fm)
			if len(f.Options) == 0 && fType == "string" {
				f.AllowOther = true
			}
		}
		fields = append(fields, f)
	}
	return fields, len(fields) > 0
}

func parseSchemaChoices(schema map[string]any) []protocol.QuestionOption {
	var out []protocol.QuestionOption
	if oneOf, ok := schema["oneOf"].([]any); ok {
		for _, item := range oneOf {
			m, ok := item.(map[string]any)
			if !ok {
				continue
			}
			val, _ := m["const"].(string)
			label, _ := m["title"].(string)
			if val == "" {
				continue
			}
			if label == "" {
				label = val
			}
			out = append(out, protocol.QuestionOption{
				ID:    val,
				Label: protocol.RedactText(acpBoundText(label, agyQuestionLabelLimit)),
			})
		}
		return out
	}
	if enumList, ok := schema["enum"].([]any); ok {
		for _, item := range enumList {
			val, ok := item.(string)
			if !ok || val == "" {
				continue
			}
			out = append(out, protocol.QuestionOption{
				ID:    val,
				Label: protocol.RedactText(acpBoundText(val, agyQuestionLabelLimit)),
			})
		}
	}
	return out
}

// agyUpdateStepsTracker mirrors t3code's makeAntigravityUpdateStepsPlans():
// agy reports its checklist via `Run update_steps` tool calls rather than ACP `plan` updates.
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
