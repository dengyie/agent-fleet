package agents

import (
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"time"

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
