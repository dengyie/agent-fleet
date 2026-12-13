package agents

import (
	"database/sql"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"time"
)

const (
	agyStepTypeErrorMessage    = 17 // CORTEX_STEP_TYPE_ERROR_MESSAGE
	agyStepTypePlannerResponse = 15 // CORTEX_STEP_TYPE_PLANNER_RESPONSE
	agyStepStatusDone          = 3  // CORTEX_STEP_STATUS_DONE
	agyMaxErrorPayloadBytes    = 16_384
)

var (
	agyNativeSessionIDRE = regexp.MustCompile(`^[\w-]+$`)
	agyAPIErrorRE        = regexp.MustCompile(`(?s)Error (\d{3}), Message: (.+?), Status: ([A-Z_]+|\d{3}[^,\n]*)`)
	agyStatusErrorRE     = regexp.MustCompile(`([A-Z_]+) \(code (\d{3})\): ([^\x00-\x1f]+)`)
	agyQuotaExhaustedRE  = regexp.MustCompile(`\breason"?\s*:\s*"?QUOTA_EXHAUSTED\b`)
	agyInvalidThinkingRE = regexp.MustCompile(`\bmessages\.\d+\.content\.\d+(?:\.thinking\.signature: Field required|: Invalid ` + "`signature`" + ` in ` + "`thinking`" + ` block)`)
	agyResetTimestampRE  = regexp.MustCompile(`\bquotaResetTimeStamp"?\s*:\s*"?([^\s\]",}]+)`)
	agyResetDelayRE      = regexp.MustCompile(`\bquotaResetDelay"?\s*:\s*"?((?:\d+(?:\.\d+)?(?:ns|us|µs|μs|ms|h|m|s))+)`)
	agyRetryDelayRE      = regexp.MustCompile(`\bretryDelay"?\s*:\s*"?((?:\d+(?:\.\d+)?(?:ns|us|µs|μs|ms|h|m|s))+)`)
	agyResetsInRE        = regexp.MustCompile(`\bResets in ((?:\d+(?:\.\d+)?(?:ns|us|µs|μs|ms|h|m|s))+)`)
	agyGoDurationPartRE  = regexp.MustCompile(`(\d+(?:\.\d+)?)(ns|us|µs|μs|ms|h|m|s)`)
	agyErrorJSONStartRE  = regexp.MustCompile(`\{\s*"error"\s*:`)
)

// AGYTurnFailure classifies silent upstream API failures that `agy acp` disguises as `end_turn`
// (1:1 port of t3code's AntigravityTurnOutcome.ts).
type AGYTurnFailure struct {
	Class           string // "usage_limit" | "permission_error" | "provider_error"
	Code            string
	Message         string
	Retryable       bool
	ThreadBroken    bool
	ResetAt         string
	VerificationURL string
}

func (f *AGYTurnFailure) Error() string {
	if f == nil {
		return ""
	}
	if f.Code != "" {
		return fmt.Sprintf("agy_%s(%s): %s", f.Class, f.Code, f.Message)
	}
	return fmt.Sprintf("agy_%s: %s", f.Class, f.Message)
}

type agyTurnOutcomeWatcher struct {
	dbPath     string
	startIndex int64
}

// watchAGYPromptOutcome snapshots the highest `steps.idx` before `session/prompt` runs so
// post-prompt checks inspect only steps added by the current turn.
func watchAGYPromptOutcome(geminiHome, sessionID string) *agyTurnOutcomeWatcher {
	w := &agyTurnOutcomeWatcher{startIndex: -1}
	if !agyNativeSessionIDRE.MatchString(sessionID) || strings.TrimSpace(geminiHome) == "" {
		return w
	}
	dbPath := resolveAGYConversationDB(geminiHome, sessionID)
	w.dbPath = dbPath
	if dbPath == "" {
		return w
	}
	if idx, ok := readAGYLastStepIndex(dbPath); ok {
		w.startIndex = idx
	}
	return w
}

func resolveAGYConversationDB(geminiHome, sessionID string) string {
	candidates := []string{
		filepath.Join(geminiHome, AntigravityAppDataDirName, "conversations", sessionID+".db"),
		filepath.Join(geminiHome, "antigravity-cli", "conversations", sessionID+".db"),
	}
	for _, p := range candidates {
		if info, err := os.Lstat(p); err == nil && info.Mode().IsRegular() && info.Mode()&os.ModeSymlink == 0 {
			return p
		}
	}
	// Default path where a newly created ACP session will write its DB during this prompt.
	return candidates[0]
}

// Check inspects the session SQLite log after `session/prompt` returns and detects errors
// even when agy returned `stopReason == "end_turn"`.
func (w *agyTurnOutcomeWatcher) Check(stopReason string, now time.Time) *AGYTurnFailure {
	var step *agyLastStep
	if w != nil && w.dbPath != "" {
		if info, err := os.Lstat(w.dbPath); err == nil && info.Mode().IsRegular() && info.Mode()&os.ModeSymlink == 0 {
			step = readAGYLastStepAfter(w.dbPath, w.startIndex)
		}
	}
	return classifyAGYTurnFailure(stopReason, step, now)
}

type agyLastStep struct {
	stepType     int
	status       int
	payload      []byte
	reachedModel bool
}

func readAGYLastStepIndex(dbPath string) (int64, bool) {
	db, err := sql.Open("sqlite", sqliteReadOnlyURI(dbPath))
	if err != nil {
		return -1, false
	}
	defer db.Close()
	_, _ = db.Exec("PRAGMA busy_timeout = 100")
	_, _ = db.Exec("PRAGMA query_only = ON")

	var exists int
	if err := db.QueryRow("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'steps'").Scan(&exists); err != nil {
		return -1, false
	}
	var maxIdx sql.NullInt64
	if err := db.QueryRow("SELECT MAX(idx) FROM steps").Scan(&maxIdx); err != nil {
		return -1, false
	}
	if !maxIdx.Valid {
		return -1, true
	}
	return maxIdx.Int64, true
}

func readAGYLastStepAfter(dbPath string, startIdx int64) *agyLastStep {
	db, err := sql.Open("sqlite", sqliteReadOnlyURI(dbPath))
	if err != nil {
		return nil
	}
	defer db.Close()
	_, _ = db.Exec("PRAGMA busy_timeout = 100")
	_, _ = db.Exec("PRAGMA query_only = ON")

	var exists int
	if err := db.QueryRow("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'steps'").Scan(&exists); err != nil {
		return nil
	}

	var stepType int
	var status sql.NullInt64
	var payload []byte
	err = db.QueryRow(
		"SELECT step_type, status, substr(step_payload, 1, ?) FROM steps WHERE idx > ? ORDER BY idx DESC LIMIT 1",
		agyMaxErrorPayloadBytes, startIdx,
	).Scan(&stepType, &status, &payload)
	if err != nil {
		return nil
	}

	var reached int
	reachedModel := db.QueryRow(
		"SELECT 1 FROM steps WHERE idx > ? AND step_type = ? LIMIT 1",
		startIdx, agyStepTypePlannerResponse,
	).Scan(&reached) == nil

	st := 0
	if status.Valid {
		st = int(status.Int64)
	}
	return &agyLastStep{
		stepType:     stepType,
		status:       st,
		payload:      payload,
		reachedModel: reachedModel,
	}
}

func classifyAGYTurnFailure(stopReason string, step *agyLastStep, now time.Time) *AGYTurnFailure {
	hasErrorStep := step != nil && step.stepType == agyStepTypeErrorMessage
	if !hasErrorStep && stopReason != "refusal" {
		return nil
	}
	text := ""
	if hasErrorStep && len(step.payload) > 0 {
		text = string(step.payload)
	}

	httpStatus, apiMessage, apiStatus, hasAPI := parseAGYAPIError(text)

	if stopReason == "refusal" || agyQuotaExhaustedRE.MatchString(text) {
		code := "QUOTA_EXHAUSTED"
		if hasAPI && apiStatus != "" {
			code = apiStatus
		}
		return &AGYTurnFailure{
			Class:     "usage_limit",
			Code:      code,
			Message:   "You have reached your Antigravity quota for this period.",
			Retryable: true,
			ResetAt:   extractAGYResetAt(text, now),
		}
	}

	if agyInvalidThinkingRE.MatchString(text) {
		return &AGYTurnFailure{
			Class:        "provider_error",
			Code:         "INVALID_THINKING_SIGNATURE",
			Message:      "Antigravity's saved conversation can no longer be sent to the model. Start a fresh session.",
			Retryable:    true,
			ThreadBroken: true,
		}
	}

	if verifyURL, ok := extractAGYVerificationURL(text); ok {
		return &AGYTurnFailure{
			Class:           "permission_error",
			Code:            "VALIDATION_REQUIRED",
			Message:         "Verify your Google account, then retry this turn.",
			Retryable:       false,
			VerificationURL: verifyURL,
		}
	}

	if isAGYToSDisabledError(text) {
		return &AGYTurnFailure{
			Class:     "permission_error",
			Code:      "TOS_DISABLED",
			Message:   "Antigravity service is disabled on this Google account (Terms of Service). Submit an appeal or switch slots.",
			Retryable: false,
		}
	}

	if !hasAPI {
		return &AGYTurnFailure{
			Class:   "provider_error",
			Message: "Antigravity stopped this turn because of an error.",
		}
	}

	statusCode, _ := strconv.Atoi(httpStatus)
	rateLimited := httpStatus == "429" || apiStatus == "RESOURCE_EXHAUSTED"
	transientNotFound := httpStatus == "404" && step != nil && step.reachedModel
	cls := "provider_error"
	if rateLimited {
		cls = "usage_limit"
	}
	return &AGYTurnFailure{
		Class:     cls,
		Code:      apiStatus,
		Message:   strings.TrimSpace(apiMessage),
		Retryable: rateLimited || transientNotFound || statusCode >= 500,
		ResetAt:   extractAGYResetAt(text, now),
	}
}

func isAGYToSDisabledError(text string) bool {
	lower := strings.ToLower(text)
	return strings.Contains(lower, "violation of terms of service") ||
		strings.Contains(lower, "disabled in this account") ||
		strings.Contains(lower, "account_suspended") ||
		strings.Contains(lower, "account_disabled")
}

func parseAGYAPIError(text string) (httpStatus, message, status string, ok bool) {
	if m := agyAPIErrorRE.FindStringSubmatch(text); len(m) == 4 {
		return m[1], strings.TrimSpace(m[2]), strings.TrimSpace(m[3]), true
	}
	if m := agyStatusErrorRE.FindStringSubmatch(text); len(m) == 4 {
		return m[2], strings.TrimSpace(m[3]), strings.TrimSpace(m[1]), true
	}
	return "", "", "", false
}

func extractAGYResetAt(text string, now time.Time) string {
	if m := agyResetTimestampRE.FindStringSubmatch(text); len(m) == 2 {
		if t, err := time.Parse(time.RFC3339, m[1]); err == nil {
			return t.UTC().Format(time.RFC3339)
		}
	}
	var rawDelay string
	for _, re := range []*regexp.Regexp{agyResetDelayRE, agyRetryDelayRE, agyResetsInRE} {
		if m := re.FindStringSubmatch(text); len(m) == 2 {
			rawDelay = m[1]
			break
		}
	}
	if rawDelay == "" || now.IsZero() {
		return ""
	}
	var delayMs float64
	for _, part := range agyGoDurationPartRE.FindAllStringSubmatch(rawDelay, -1) {
		if len(part) != 3 {
			continue
		}
		amt, err := strconv.ParseFloat(part[1], 64)
		if err != nil {
			continue
		}
		switch part[2] {
		case "ns":
			delayMs += amt * 1e-6
		case "us", "µs", "μs":
			delayMs += amt * 1e-3
		case "ms":
			delayMs += amt
		case "s":
			delayMs += amt * 1_000
		case "m":
			delayMs += amt * 60_000
		case "h":
			delayMs += amt * 3_600_000
		}
	}
	if delayMs <= 0 {
		return ""
	}
	return now.UTC().Add(time.Duration(delayMs) * time.Millisecond).Format(time.RFC3339)
}

func extractAGYVerificationURL(text string) (string, bool) {
	locs := agyErrorJSONStartRE.FindAllStringIndex(text, -1)
	for _, loc := range locs {
		objStr := extractBalancedJSONObject(text, loc[0])
		if objStr == "" {
			continue
		}
		var env struct {
			Error struct {
				Code    int              `json:"code"`
				Status  string           `json:"status"`
				Details []map[string]any `json:"details"`
			} `json:"error"`
		}
		if json.Unmarshal([]byte(objStr), &env) != nil {
			continue
		}
		if env.Error.Code != 403 || env.Error.Status != "PERMISSION_DENIED" {
			continue
		}
		for _, detail := range env.Error.Details {
			if detail["@type"] == "type.googleapis.com/google.rpc.ErrorInfo" &&
				detail["domain"] == "cloudcode-pa.googleapis.com" &&
				detail["reason"] == "VALIDATION_REQUIRED" {
				var vURL string
				if meta, ok := detail["metadata"].(map[string]any); ok {
					vURL, _ = meta["validation_url"].(string)
				}
				return strings.TrimSpace(vURL), true
			}
		}
	}
	return "", false
}

func extractBalancedJSONObject(text string, start int) string {
	depth := 0
	inString := false
	escaped := false
	for i := start; i < len(text); i++ {
		ch := text[i]
		if inString {
			if escaped {
				escaped = false
			} else if ch == '\\' {
				escaped = true
			} else if ch == '"' {
				inString = false
			}
			continue
		}
		switch ch {
		case '"':
			inString = true
		case '{':
			depth++
		case '}':
			depth--
			if depth == 0 {
				return text[start : i+1]
			}
		}
	}
	return ""
}
