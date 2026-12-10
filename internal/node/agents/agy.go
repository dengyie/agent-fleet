package agents

import (
	"context"
	"database/sql"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/protocol"
	_ "modernc.org/sqlite"
)

const (
	agyMinSlot                 = 1
	agyMaxSlot                 = 10
	agyMaxBlobBytes            = 2 << 20
	agyMaxSummaryPayloadBytes  = 256 << 10
	agyMaxSummaryMetadataBytes = 64 << 10
	agyMaxSummarySteps         = 12
	agyMaxProtoField           = 65536
)

var agyUUIDPattern = regexp.MustCompile(`^[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$`)

var agyTerminalStatuses = map[uint64]bool{
	3: true, 4: true, 5: true, 6: true, 7: true, 12: true,
}

var agyValidStatuses = map[uint64]bool{
	1: true, 2: true, 3: true, 4: true, 5: true, 6: true,
	7: true, 8: true, 9: true, 11: true, 12: true,
}

var agySkipDirs = map[string]bool{
	"brain":        true,
	"builtin":      true,
	"implicit":     true,
	"code_tracker": true,
	"cache":        true,
	"mcp":          true,
	"log":          true,
	"logs":         true,
	"annotations":  true,
	"presence":     true,
	"updater":      true,
	"bin":          true,
	"crashes":      true,
}

// AGYSlotsRoot returns the base directory holding isolated AGY account slot homes.
func AGYSlotsRoot() string {
	if v := strings.TrimSpace(os.Getenv("AGF_AGY_SLOTS_DIR")); v != "" {
		return filepath.Clean(v)
	}
	home, err := os.UserHomeDir()
	if err != nil || strings.TrimSpace(home) == "" {
		return filepath.Join(os.TempDir(), "agent-fleet-agy-slots")
	}
	return filepath.Join(home, ".local", "share", "agent-fleet", "agy-slots")
}

func agySlotHomeDir(slot int) (string, error) {
	if slot < agyMinSlot || slot > agyMaxSlot {
		return "", fmt.Errorf("agy account slot %d out of range [%d, %d]", slot, agyMinSlot, agyMaxSlot)
	}
	return filepath.Join(AGYSlotsRoot(), fmt.Sprintf("slot-%d", slot), "native-home"), nil
}

// AGYSlotGeminiDir returns the isolated .gemini directory passed to agy --gemini_dir for AGY slot 1..10.
func AGYSlotGeminiDir(slot int) (string, error) {
	homeDir, err := agySlotHomeDir(slot)
	if err != nil {
		return "", err
	}
	return filepath.Join(homeDir, ".gemini"), nil
}

// AGYSlotCLIDir returns the isolated .gemini/antigravity-cli directory for AGY slot 1..10.
func AGYSlotCLIDir(slot int) (string, error) {
	homeDir, err := agySlotHomeDir(slot)
	if err != nil {
		return "", err
	}
	return filepath.Join(homeDir, ".gemini", "antigravity-cli"), nil
}

var agySlotEnvLocks [agyMaxSlot + 1]sync.Mutex

func agyIsolationPathSteps(targetPath string) []string {
	target := filepath.Clean(strings.TrimSpace(targetPath))
	if target == "" {
		return nil
	}
	root := filepath.Clean(AGYSlotsRoot())
	if !isSubpathOrEqual(root, target) {
		return []string{target}
	}
	rel, err := filepath.Rel(root, target)
	if err != nil {
		return []string{target}
	}
	steps := []string{root}
	if rel != "." && rel != "" {
		cur := root
		for _, part := range strings.Split(rel, string(filepath.Separator)) {
			if part == "" || part == "." {
				continue
			}
			cur = filepath.Join(cur, part)
			steps = append(steps, cur)
		}
	}
	return steps
}

// BuildAGYSlotEnv prepares an isolated process environment and native-home directory for AGY slot 1..10.
func BuildAGYSlotEnv(slot int) ([]string, string, error) {
	homeDir, err := agySlotHomeDir(slot)
	if err != nil {
		return nil, "", err
	}
	geminiDir, err := AGYSlotGeminiDir(slot)
	if err != nil {
		return nil, "", err
	}
	cliDir, err := AGYSlotCLIDir(slot)
	if err != nil {
		return nil, "", err
	}

	agySlotEnvLocks[slot].Lock()
	defer agySlotEnvLocks[slot].Unlock()

	slotRoot := filepath.Join(AGYSlotsRoot(), fmt.Sprintf("slot-%d", slot))
	xdgConfig := filepath.Join(homeDir, ".config")
	xdgData := filepath.Join(homeDir, ".local", "share")
	xdgCache := filepath.Join(homeDir, ".cache")
	xdgState := filepath.Join(homeDir, ".local", "state")
	cliCache := filepath.Join(cliDir, "cache")

	for _, dir := range []string{homeDir, xdgConfig, xdgData, xdgCache, xdgState, geminiDir, cliDir, cliCache} {
		if vErr := verifyNotReparseOrSymlink(dir); vErr != nil {
			return nil, "", vErr
		}
		if mkErr := os.MkdirAll(dir, 0o700); mkErr != nil {
			return nil, "", fmt.Errorf("create agy slot %d dir %q: %w", slot, dir, mkErr)
		}
	}

	if hErr := hardenAGYSlotDirPermissions(slotRoot); hErr != nil {
		return nil, "", hErr
	}

	keyringMarker := filepath.Join(cliCache, "antigravity-keyring-unavailable")
	if vErr := verifyNotReparseOrSymlink(keyringMarker); vErr != nil {
		return nil, "", vErr
	}
	now := time.Now()
	if info, statErr := os.Stat(keyringMarker); statErr != nil || info.ModTime().Before(now.Add(365*24*time.Hour)) {
		if wErr := os.WriteFile(keyringMarker, []byte{}, 0o600); wErr != nil {
			return nil, "", fmt.Errorf("create agy slot %d keyring marker %q: %w", slot, keyringMarker, wErr)
		}
		future := now.Add(10 * 365 * 24 * time.Hour)
		if chErr := os.Chtimes(keyringMarker, future, future); chErr != nil {
			return nil, "", fmt.Errorf("set agy slot %d keyring marker mtime %q: %w", slot, keyringMarker, chErr)
		}
	}

	env := make([]string, 0, len(os.Environ())+8)
	for _, kv := range os.Environ() {
		key, _, hasEq := strings.Cut(kv, "=")
		if !hasEq {
			continue
		}
		upper := strings.ToUpper(key)
		if strings.HasPrefix(upper, "GOOGLE_") ||
			strings.HasPrefix(upper, "GEMINI_") ||
			strings.HasPrefix(upper, "ANTIGRAVITY_") {
			continue
		}
		switch upper {
		case "HOME", "USERPROFILE", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME",
			"AGY_CLI_FORCE_FILE_TOKEN_STORAGE", "AGY_CLI_DISABLE_AUTO_UPDATE":
			continue
		}
		env = append(env, kv)
	}

	env = append(env,
		"HOME="+homeDir,
		"USERPROFILE="+homeDir,
		"XDG_CONFIG_HOME="+xdgConfig,
		"XDG_DATA_HOME="+xdgData,
		"XDG_CACHE_HOME="+xdgCache,
		"XDG_STATE_HOME="+xdgState,
		"AGY_CLI_FORCE_FILE_TOKEN_STORAGE=1",
		"AGY_CLI_DISABLE_AUTO_UPDATE=true",
	)
	return env, homeDir, nil
}

func agyDefaultUserHome() string {
	if v := strings.TrimSpace(os.Getenv("AGF_AGY_DEFAULT_HOME")); v != "" {
		return filepath.Clean(v)
	}
	home, err := os.UserHomeDir()
	if err != nil || strings.TrimSpace(home) == "" {
		return ""
	}
	return filepath.Clean(home)
}

func agyDefaultGeminiDir() (string, error) {
	homeDir := agyDefaultUserHome()
	if homeDir == "" {
		return "", errors.New("unable to resolve default user home directory for agy slot 0")
	}
	return filepath.Join(homeDir, ".gemini"), nil
}

// buildAGYDefaultSlotEnv prepares the environment for default Slot 0 (~/.gemini)
// WITHOUT AGY_CLI_FORCE_FILE_TOKEN_STORAGE=1 so native OS keyring remains available.
func buildAGYDefaultSlotEnv() ([]string, string, error) {
	homeDir := agyDefaultUserHome()
	if homeDir == "" {
		return nil, "", errors.New("unable to resolve default user home directory for agy slot 0")
	}
	overrideHome := strings.TrimSpace(os.Getenv("AGF_AGY_DEFAULT_HOME")) != ""

	env := make([]string, 0, len(os.Environ())+4)
	for _, kv := range os.Environ() {
		key, _, hasEq := strings.Cut(kv, "=")
		if !hasEq {
			continue
		}
		upper := strings.ToUpper(key)
		if strings.HasPrefix(upper, "GOOGLE_") ||
			strings.HasPrefix(upper, "GEMINI_") ||
			strings.HasPrefix(upper, "ANTIGRAVITY_") {
			continue
		}
		switch upper {
		case "AGY_CLI_FORCE_FILE_TOKEN_STORAGE", "AGY_CLI_DISABLE_AUTO_UPDATE":
			continue
		case "HOME", "USERPROFILE":
			if overrideHome {
				continue
			}
		}
		env = append(env, kv)
	}
	if overrideHome {
		env = append(env, "HOME="+homeDir, "USERPROFILE="+homeDir)
	}
	env = append(env, "AGY_CLI_DISABLE_AUTO_UPDATE=true")
	return env, homeDir, nil
}

// ListAGYSlots inspects default Slot 0 (~/.gemini) and isolated native AGY slots 1..10,
// reporting login status, rotation group, and cached quota.
func ListAGYSlots() []protocol.AGYSlotSummary {
	now := time.Now().UTC()
	groups := LoadRotationGroups()
	quotas := LoadQuotaCache()
	out := make([]protocol.AGYSlotSummary, 0, agyMaxSlot+1)

	defaultHome := agyDefaultUserHome()
	defaultGemini := ""
	if defaultHome != "" {
		defaultGemini = filepath.Join(defaultHome, ".gemini")
	}
	logged0, hint0 := inspectAGYSlot0Auth(defaultHome, quotas[0])
	out = append(out, protocol.AGYSlotSummary{
		Slot:          0,
		HomeDir:       defaultHome,
		GeminiDir:     defaultGemini,
		RotationGroup: "",
		LoggedIn:      logged0,
		AccountHint:   protocol.RedactText(hint0),
		Quota:         quotas[0],
		LastCheckedAt: now,
	})

	for slot := agyMinSlot; slot <= agyMaxSlot; slot++ {
		homeDir, err := agySlotHomeDir(slot)
		if err != nil {
			continue
		}
		geminiDir, _ := AGYSlotGeminiDir(slot)
		loggedIn, hint := inspectAGYSlotAuth(homeDir)
		out = append(out, protocol.AGYSlotSummary{
			Slot:          slot,
			HomeDir:       homeDir,
			GeminiDir:     geminiDir,
			RotationGroup: groups[slot],
			LoggedIn:      loggedIn,
			AccountHint:   protocol.RedactText(hint),
			Quota:         quotas[slot],
			LastCheckedAt: now,
		})
	}
	return out
}

func inspectAGYSlot0Auth(userHomeDir string, quota0 *protocol.AGYSlotQuota) (bool, string) {
	const defaultSlotHint = "默认本机 (~/.gemini)"
	loggedIn, hint := inspectAGYSlotAuth(userHomeDir)
	if !loggedIn && userHomeDir != "" {
		cliDir := filepath.Join(userHomeDir, ".gemini", "antigravity-cli")
		for _, fname := range []string{"antigravity-oauth-token", "conversation_summaries.db", "settings.json"} {
			if info, err := os.Stat(filepath.Join(cliDir, fname)); err == nil && !info.IsDir() {
				loggedIn = true
				break
			}
		}
	}
	if quota0 != nil && quota0.Status != "" && quota0.Status != "auth_failed" && quota0.Status != "error" {
		loggedIn = true
	}
	if loggedIn && hint == "" {
		hint = defaultSlotHint
	}
	return loggedIn, hint
}

func inspectAGYSlotAuth(homeDir string) (bool, string) {
	if _, err := os.Stat(homeDir); err != nil {
		return false, ""
	}
	accountFiles := []string{
		filepath.Join(homeDir, ".gemini", "antigravity-cli", "antigravity-oauth-token"),
		filepath.Join(homeDir, ".gemini", "google_accounts.json"),
		filepath.Join(homeDir, ".gemini", "antigravity", "accounts.json"),
		filepath.Join(homeDir, ".gemini", "antigravity-cli", "accounts.json"),
		filepath.Join(homeDir, ".config", "antigravity", "auth.json"),
	}
	for _, p := range accountFiles {
		data, err := os.ReadFile(p)
		if err != nil {
			continue
		}
		if obj := decodeAGYAuthPayload(data); obj != nil {
			if hint := extractString(obj, "id_token_email", "active", "email", "account", "user", "account_email"); hint != "" {
				return true, hint
			}
		}
	}

	credFiles := []string{
		filepath.Join(homeDir, ".gemini", "antigravity-cli", "antigravity-oauth-token"),
		filepath.Join(homeDir, ".gemini", "oauth_creds.json"),
		filepath.Join(homeDir, ".gemini", "antigravity", "oauth_creds.json"),
		filepath.Join(homeDir, ".gemini", "antigravity-cli", "oauth_creds.json"),
		filepath.Join(homeDir, ".config", "antigravity", "credentials.json"),
		filepath.Join(homeDir, ".config", "antigravity", "oauth_creds.json"),
	}
	for _, p := range credFiles {
		if info, err := os.Stat(p); err == nil && !info.IsDir() && info.Size() > 2 {
			return true, ""
		}
	}
	return false, ""
}

func decodeAGYAuthPayload(data []byte) map[string]any {
	raw := strings.TrimSpace(string(data))
	if raw == "" {
		return nil
	}
	const keyringPrefix = "go-keyring-base64:"
	if strings.HasPrefix(raw, keyringPrefix) {
		encoded := strings.TrimSpace(strings.TrimPrefix(raw, keyringPrefix))
		decoded, err := base64.StdEncoding.DecodeString(encoded)
		if err != nil {
			decoded, err = base64.RawStdEncoding.DecodeString(encoded)
		}
		if err != nil {
			decoded, err = base64.URLEncoding.DecodeString(encoded)
		}
		if err != nil {
			decoded, err = base64.RawURLEncoding.DecodeString(encoded)
		}
		if err != nil {
			return nil
		}
		raw = strings.TrimSpace(string(decoded))
	}
	var obj map[string]any
	if json.Unmarshal([]byte(raw), &obj) != nil {
		return nil
	}
	return obj
}

// ResolveAGYBinary resolves the agy CLI executable path, checking AGF_AGY_BIN, PATH,
// and well-known installation locations for restricted-PATH daemon environments.
func ResolveAGYBinary() string {
	if v := strings.TrimSpace(os.Getenv("AGF_AGY_BIN")); v != "" {
		return v
	}
	if p, err := exec.LookPath("agy"); err == nil && p != "" {
		return p
	}

	home, homeErr := os.UserHomeDir()
	if homeErr != nil {
		home = ""
	}
	home = strings.TrimSpace(home)

	var candidates []string
	if runtime.GOOS == "windows" {
		if localAppData := strings.TrimSpace(os.Getenv("LOCALAPPDATA")); localAppData != "" {
			candidates = append(candidates, filepath.Join(localAppData, "agy", "bin", "agy.exe"))
		}
		if home != "" {
			candidates = append(candidates, filepath.Join(home, "AppData", "Local", "agy", "bin", "agy.exe"))
		}
	} else {
		candidates = append(candidates, "/opt/homebrew/bin/agy", "/usr/local/bin/agy")
		if home != "" {
			candidates = append(candidates, filepath.Join(home, ".local", "bin", "agy"))
		}
	}

	for _, candidate := range candidates {
		if info, statErr := os.Stat(candidate); statErr == nil && !info.IsDir() {
			return candidate
		}
	}
	return "agy"
}

// AGYAdapter executes and inspects native-only Antigravity CLI sessions.
type AGYAdapter struct{}

// NewAGYAdapter constructs a native-only AGYAdapter.
func NewAGYAdapter() *AGYAdapter {
	return &AGYAdapter{}
}

func (a *AGYAdapter) Engine() protocol.Engine {
	return protocol.EngineAGY
}

func (a *AGYAdapter) Available() bool {
	return commandAvailable(ResolveAGYBinary())
}

func (a *AGYAdapter) StartOrSend(ctx context.Context, opts RunOptions, emit EventEmitter) (RunResult, error) {
	if agyACPPreviewEnabled() {
		return runAGYACP(ctx, opts, emit)
	}
	const maxFailoverAttempts = 2
	canRotate := opts.AccountSlot == 0 && strings.TrimSpace(opts.RotationGroup) != ""
	resumingSlot0 := opts.AccountSlot == 0 && strings.TrimSpace(opts.RotationGroup) == "" && strings.TrimSpace(opts.NativeID) != ""

	slot := opts.AccountSlot
	if canRotate {
		selected, err := SelectBestAGYSlot(opts.RotationGroup, opts.Model)
		if err != nil {
			return RunResult{}, err
		}
		slot = selected
	} else if slot == 0 && !resumingSlot0 {
		// New unslotted AGY sessions without a RotationGroup default to isolated Slot 1.
		slot = 1
	}

	seq := opts.StartSeq
	nextSeq := func() int64 {
		seq++
		return seq
	}

	currentOpts := opts
	var excluded []int
	failovers := 0

	for {
		res, errDetail, runErr := a.runSingleAGYAttempt(ctx, slot, currentOpts, nextSeq, emit)
		res.AccountSlot = slot
		if runErr == nil {
			return res, nil
		}
		if !canRotate || ctx.Err() != nil || failovers >= maxFailoverAttempts {
			return res, runErr
		}
		if !isAGYQuotaExhaustedError(runErr, errDetail) {
			return res, runErr
		}

		failovers++
		excluded = append(excluded, slot)
		markAGYSlotExhausted(slot, opts.Model)

		nextSlot, selErr := SelectBestAGYSlot(opts.RotationGroup, opts.Model, excluded...)
		if selErr != nil {
			return res, runErr
		}

		if emit != nil {
			emit(newTranscriptEvent(opts.SessionID, nextSeq(), "info", map[string]any{
				"event":          "slot_rotated",
				"status":         "rotating",
				"from_slot":      slot,
				"to_slot":        nextSlot,
				"rotation_group": opts.RotationGroup,
				"reason":         "quota_exhausted",
			}, time.Now().UTC()))
		}

		prevSlot := slot
		prevNativeID := strings.TrimSpace(res.NativeID)
		if prevNativeID == "" {
			prevNativeID = strings.TrimSpace(currentOpts.NativeID)
		}
		slot = nextSlot
		currentOpts.NativeID = ""
		if prevNativeID != "" || failovers > 0 {
			currentOpts.Prompt = fmt.Sprintf(
				"[Context handoff: continuing conversation after AGY slot %d quota exhaustion -> switched to slot %d]\n\n%s",
				prevSlot,
				nextSlot,
				opts.Prompt,
			)
		}
	}
}

func (a *AGYAdapter) runSingleAGYAttempt(
	ctx context.Context,
	slot int,
	opts RunOptions,
	nextSeq func() int64,
	emit EventEmitter,
) (RunResult, string, error) {
	var env []string
	var geminiDir string
	var err error
	if slot == 0 {
		env, _, err = buildAGYDefaultSlotEnv()
		if err != nil {
			return RunResult{}, "", err
		}
		geminiDir, err = agyDefaultGeminiDir()
		if err != nil {
			return RunResult{}, "", err
		}
	} else {
		env, _, err = BuildAGYSlotEnv(slot)
		if err != nil {
			return RunResult{}, "", err
		}
		geminiDir, err = AGYSlotGeminiDir(slot)
		if err != nil {
			return RunResult{}, "", err
		}
	}

	bin := ResolveAGYBinary()
	args := []string{"-p", "--output-format", "stream-json"}
	if strings.TrimSpace(opts.NativeID) != "" {
		args = append(args, "--resume", opts.NativeID)
	}
	if strings.TrimSpace(opts.Model) != "" {
		args = append(args, "--model", opts.Model)
	}
	if strings.TrimSpace(opts.Effort) != "" {
		args = append(args, "--effort", opts.Effort)
	}
	if strings.TrimSpace(opts.Mode) != "" {
		args = append(args, "--mode", opts.Mode)
	}
	args = append(args, "--", opts.Prompt)
	args = append([]string{"--gemini_dir", geminiDir}, args...)

	res := RunResult{
		NativeID:    opts.NativeID,
		WorkDir:     opts.WorkDir,
		Model:       opts.Model,
		AccountSlot: slot,
	}
	var errDetail strings.Builder

	_, runErr := streamCLIWithLiveStdin(ctx, bin, args, opts.WorkDir, env, opts.shouldEnableStreamStdin(), opts.onLiveStdin, func(line []byte, stdin io.Writer) {
		var obj map[string]any
		if uerr := json.Unmarshal(line, &obj); uerr != nil {
			return
		}
		if sid := extractString(obj, "session_id", "sessionId", "cascade_id"); sid != "" {
			res.NativeID = sid
		}
		if ntid := extractString(obj, "native_turn_id", "turn_id"); ntid != "" {
			res.NativeTurnID = ntid
		}
		if model := extractString(obj, "model"); model != "" {
			res.Model = model
		}
		if maybeHandleStreamApproval(ctx, opts, stdin, obj) {
			return
		}
		if maybeHandleStreamQuestion(ctx, opts, stdin, obj) {
			return
		}

		evType := extractString(obj, "type", "kind")
		ts := parseTimestampAny(obj["timestamp"])
		if evType != "assistant" {
			extractAndEmitUsage(opts.SessionID, obj, ts, &res, nextSeq, emit, false)
		}
		if maybeEmitPlanOrSubagentEvent(opts.SessionID, evType, obj, ts, nextSeq, emit) {
			return
		}

		switch evType {
		case "assistant_delta":
			if emit != nil {
				emit(newTranscriptEvent(opts.SessionID, nextSeq(), "assistant_delta", map[string]any{
					"text": extractString(obj, "text", "delta"),
				}, ts))
			}
		case "assistant_message", "message":
			txt := extractString(obj, "text", "content")
			if txt != "" {
				res.Summary = txt
			}
			if emit != nil && txt != "" {
				emit(newTranscriptEvent(opts.SessionID, nextSeq(), "assistant_message", map[string]any{
					"text": txt,
				}, ts))
			}
		case "thinking":
			if emit != nil {
				emit(newTranscriptEvent(opts.SessionID, nextSeq(), "thinking", map[string]any{
					"text": extractString(obj, "text", "thinking"),
				}, ts))
			}
		case "error":
			if msg := extractString(obj, "message", "error", "text", "code"); msg != "" {
				errDetail.WriteString(msg)
				errDetail.WriteByte('\n')
			}
			if emit != nil {
				emit(newTranscriptEvent(opts.SessionID, nextSeq(), evType, obj, ts))
			}
		case "tool_call", "tool_result", "status":
			if emit != nil {
				kind := evType
				payloadObj := obj
				if evType == "status" {
					kind, payloadObj = normalizeStatusEventPayload(obj)
				}
				emit(newTranscriptEvent(opts.SessionID, nextSeq(), kind, payloadObj, ts))
			}
		case "result":
			if summary := extractString(obj, "result", "summary", "text"); summary != "" {
				res.Summary = summary
			}
			if emit != nil {
				emit(newTranscriptEvent(opts.SessionID, nextSeq(), "status", map[string]any{
					"status":     string(protocol.StatusIdle),
					"session_id": res.NativeID,
				}, ts))
			}
		case "system":
			if emit != nil {
				emit(newTranscriptEvent(opts.SessionID, nextSeq(), "status", map[string]any{
					"status":     "running",
					"session_id": res.NativeID,
					"model":      res.Model,
				}, ts))
			}
		case "assistant":
			(&ClaudeAdapter{}).handleAssistantMessageWithControl(ctx, opts, stdin, obj, ts, &res, nextSeq, emit)
		case "user":
			(&ClaudeAdapter{}).handleUserMessage(opts.SessionID, obj, ts, nextSeq, emit)
		}
	})

	return res, errDetail.String(), runErr
}

func isAGYQuotaExhaustedError(runErr error, detail string) bool {
	var combined strings.Builder
	if runErr != nil {
		combined.WriteString(runErr.Error())
		combined.WriteByte('\n')
	}
	combined.WriteString(detail)
	lower := strings.ToLower(combined.String())
	return strings.Contains(lower, "resource_exhausted") ||
		strings.Contains(lower, "quota") ||
		strings.Contains(lower, "429") ||
		strings.Contains(lower, "rate_limit") ||
		strings.Contains(lower, "rate limit")
}

type agySearchRoot struct {
	slot int
	dir  string
}

func agyStorageRoots(preferredSlot int) []agySearchRoot {
	var roots []agySearchRoot
	seen := make(map[string]struct{})
	addRoot := func(slot int, dir string) {
		clean := filepath.Clean(dir)
		if _, dup := seen[clean]; dup {
			return
		}
		if info, err := os.Stat(clean); err == nil && info.IsDir() {
			seen[clean] = struct{}{}
			roots = append(roots, agySearchRoot{slot: slot, dir: clean})
		}
	}

	if preferredSlot >= agyMinSlot && preferredSlot <= agyMaxSlot {
		if homeDir, err := agySlotHomeDir(preferredSlot); err == nil {
			addRoot(preferredSlot, homeDir)
		}
	}

	nativeHome := resolveHomeDir("AGF_AGY_NATIVE_HOME", ".gemini", "antigravity-cli")
	addRoot(0, nativeHome)
	if v := strings.TrimSpace(os.Getenv("AGF_AGY_NATIVE_HOME")); v == "" {
		if home, err := os.UserHomeDir(); err == nil && strings.TrimSpace(home) != "" {
			addRoot(0, filepath.Join(home, ".gemini", "antigravity"))
		}
	}

	for slot := agyMinSlot; slot <= agyMaxSlot; slot++ {
		if homeDir, err := agySlotHomeDir(slot); err == nil {
			addRoot(slot, homeDir)
		}
	}
	return roots
}

func (a *AGYAdapter) DiscoverSessions(ctx context.Context, projects []config.ProjectConfig) ([]protocol.SessionSyncEntry, error) {
	byID := make(map[string]protocol.SessionSyncEntry)
	maxAge := discoveryMaxAge()

	for _, root := range agyStorageRoots(0) {
		if ctx.Err() != nil {
			break
		}
		files := collectRecentFiles(ctx, root.dir, []string{".db", ".jsonl"}, agySkipDirs, discoveryMaxFiles, maxAge)
		for _, path := range files {
			if ctx.Err() != nil {
				break
			}
			base := filepath.Base(path)
			ext := strings.ToLower(filepath.Ext(base))
			stem := strings.TrimSuffix(base, filepath.Ext(base))

			switch ext {
			case ".db":
				if !agyUUIDPattern.MatchString(stem) {
					continue
				}
				entry, ok := cachedSessionParse(path, root.slot, projects, func() (protocol.SessionSyncEntry, bool) {
					return projectAGYSQLiteSummary(path, root.slot, projects)
				})
				if !ok {
					continue
				}
				if _, exists := byID[entry.NativeID]; !exists {
					byID[entry.NativeID] = entry
				}
			case ".jsonl":
				entry, ok := cachedSessionParse(path, root.slot, projects, func() (protocol.SessionSyncEntry, bool) {
					return parseAGYJSONLSummary(path, root.slot, projects)
				})
				if !ok {
					continue
				}
				if _, exists := byID[entry.NativeID]; !exists {
					byID[entry.NativeID] = entry
				}
			}
		}
	}

	out := make([]protocol.SessionSyncEntry, 0, len(byID))
	for _, e := range byID {
		out = append(out, e)
	}
	return out, nil
}

func (a *AGYAdapter) ReadHistory(ctx context.Context, req protocol.ReadHistoryRequest, projectDir string) (protocol.ReadHistoryResponse, error) {
	if strings.TrimSpace(req.NativeID) == "" {
		return protocol.ReadHistoryResponse{SessionID: req.SessionID, Events: []protocol.TranscriptEvent{}}, nil
	}
	sessionID := req.SessionID
	if sessionID == "" {
		sessionID = req.NativeID
	}

	for _, root := range agyStorageRoots(req.AccountSlot) {
		if ctx.Err() != nil {
			return protocol.ReadHistoryResponse{}, ctx.Err()
		}
		var dbMatch, jsonlMatch string
		visited := 0
		candidateFiles := 0
		cleanRoot := filepath.Clean(root.dir)
		_ = filepath.WalkDir(cleanRoot, func(path string, d fs.DirEntry, err error) error {
			if err != nil {
				return nil
			}
			visited++
			if visited > maxHistoryLookupEntries || candidateFiles >= maxHistoryLookupFiles {
				return fs.SkipAll
			}
			if ctx.Err() != nil {
				return fs.SkipAll
			}
			if d.IsDir() {
				if path != cleanRoot {
					base := strings.ToLower(d.Name())
					if base == ".git" || base == "node_modules" || agySkipDirs[base] {
						return filepath.SkipDir
					}
				}
				return nil
			}
			ext := filepath.Ext(d.Name())
			if ext != ".db" && ext != ".jsonl" {
				return nil
			}
			candidateFiles++
			stem := strings.TrimSuffix(d.Name(), ext)
			if ext == ".db" && stem == req.NativeID && agyUUIDPattern.MatchString(stem) {
				dbMatch = path
				return fs.SkipAll
			}
			if ext == ".jsonl" && (stem == req.NativeID || strings.Contains(stem, req.NativeID)) && jsonlMatch == "" {
				jsonlMatch = path
			}
			return nil
		})

		if dbMatch != "" {
			if req.SourceBeforeCursor == "" && (req.BeforeSeq > 0 || req.BeforeEventID != "") {
				return protocol.ReadHistoryResponse{SessionID: sessionID, Events: []protocol.TranscriptEvent{}, HistoryQuality: protocol.HistoryQualityPartial}, nil
			}
			return readAGYSQLiteHistoryPage(dbMatch, sessionID, req)
		}
		if jsonlMatch != "" {
			return readJSONLHistoryPage(jsonlMatch, sessionID, req, func(p, s string, readFn func(string, func(int, map[string]any)) error) parsedSessionMeta {
				return parseGenericJSONLEventsWithReader(p, s, readFn)
			})
		}
	}

	return protocol.ReadHistoryResponse{}, fmt.Errorf("agy session %q not found", req.NativeID)
}

func parseAGYJSONLSummary(path string, slot int, projects []config.ProjectConfig) (protocol.SessionSyncEntry, bool) {
	stem := strings.TrimSuffix(filepath.Base(path), ".jsonl")
	meta := parseGenericJSONLEventsMetaBounded(path, stem)
	nativeID, workDir, title, events := meta.nativeID, meta.workDir, meta.title, meta.events
	if nativeID == "" {
		nativeID = stem
	}
	if nativeID == "" || (len(events) == 0 && title == "") {
		return protocol.SessionSyncEntry{}, false
	}
	var updatedAt time.Time
	if len(events) > 0 {
		updatedAt = events[len(events)-1].EmittedAt
	}
	if updatedAt.IsZero() {
		if info, err := os.Stat(path); err == nil {
			updatedAt = info.ModTime().UTC()
		}
	}
	if title == "" {
		title = "AGY session " + nativeID
	}
	return protocol.SessionSyncEntry{
		NativeID:       nativeID,
		Engine:         protocol.EngineAGY,
		Project:        matchProjectForWorkDir(workDir, projects),
		Title:          truncateTitle(protocol.RedactText(title), 120),
		Status:         protocol.StatusIdle,
		AccountSlot:    slot,
		Model:          meta.model,
		Mode:           meta.mode,
		CaptureQuality: "bounded_recent",
		ClientVersion:  meta.clientVersion, StartedAt: meta.startedAt, EndedAt: meta.endedAt, Effort: meta.effort, RotationGroup: meta.rotationGroup, Evidence: meta.observationEvidence(),
		WorkDir: workDir,
		Capabilities: protocol.SessionCapabilities{
			Send:       true,
			Stop:       true,
			DiffReview: true,
		},
		UpdatedAt:    updatedAt,
		RecentEvents: tailEvents(events, 10),
	}, true
}

// --- Read-only native AGY SQLite + bounded protobuf varint decoder (mirrors agy_storage.py) ---

func sqliteReadOnlyURI(path string) string {
	abs, err := filepath.Abs(filepath.Clean(path))
	if err != nil {
		abs = path
	}
	slashed := filepath.ToSlash(abs)
	if !strings.HasPrefix(slashed, "/") {
		slashed = "/" + slashed
	}
	u := url.URL{
		Scheme:   "file",
		Path:     slashed,
		RawQuery: "mode=ro",
	}
	return u.String()
}

func projectAGYSQLiteSummary(path string, slot int, projects []config.ProjectConfig) (protocol.SessionSyncEntry, bool) {
	stem := strings.TrimSuffix(filepath.Base(path), ".db")
	title, workDir, status, events, err := readAGYSQLiteSummary(path, stem, projects)
	if err != nil {
		return protocol.SessionSyncEntry{}, false
	}
	if title == "" {
		for _, ev := range events {
			if ev.Kind == "user_message" {
				var m map[string]any
				if json.Unmarshal(ev.Payload, &m) == nil {
					if txt := extractString(m, "text"); txt != "" {
						title = txt
						break
					}
				}
			}
		}
	}
	if title == "" {
		title = "AGY session " + stem
	}

	fileInfo, serr := os.Stat(path)
	var updatedAt time.Time
	if len(events) > 0 {
		updatedAt = events[len(events)-1].EmittedAt
	}
	if updatedAt.IsZero() && serr == nil {
		updatedAt = fileInfo.ModTime().UTC()
	}
	if status == protocol.StatusRunning && ((serr == nil && time.Since(fileInfo.ModTime()) > 10*time.Minute) || (!updatedAt.IsZero() && time.Since(updatedAt) > 10*time.Minute)) {
		status = protocol.StatusIdle
	}

	proj := matchProjectForWorkDir(workDir, projects)
	if proj == "" {
		proj = "agy-native"
	}

	var model string
	for i := len(events) - 1; i >= 0; i-- {
		if events[i].Kind == "status" {
			var m map[string]any
			if json.Unmarshal(events[i].Payload, &m) == nil {
				if mv := extractString(m, "model"); mv != "" {
					model = mv
					break
				}
			}
		}
	}

	return protocol.SessionSyncEntry{
		NativeID:       stem,
		Engine:         protocol.EngineAGY,
		Project:        proj,
		Title:          truncateTitle(protocol.RedactText(title), 120),
		Status:         status,
		AccountSlot:    slot,
		Model:          model,
		CaptureQuality: "bounded_recent",
		Evidence:       protocol.SessionMetadataEvidence{Title: "native_metadata", Model: observedModelEvidence(model), AccountSlot: "hub_observed", UpdatedAt: "hub_observed"},
		WorkDir:        workDir,
		Capabilities: protocol.SessionCapabilities{
			Send:       true,
			Stop:       true,
			DiffReview: true,
		},
		UpdatedAt:    updatedAt,
		RecentEvents: tailEvents(events, 10),
	}, true
}

func openValidatedAGYSQLite(path string) (*sql.DB, string, error) {
	stem := strings.TrimSuffix(filepath.Base(path), ".db")
	if !agyUUIDPattern.MatchString(stem) {
		return nil, "", errors.New("agy_identity_invalid")
	}

	db, err := sql.Open("sqlite", sqliteReadOnlyURI(path))
	if err != nil {
		return nil, "", err
	}
	_, _ = db.Exec("PRAGMA query_only = ON")

	metaRows, err := db.Query("SELECT cascade_id FROM trajectory_meta LIMIT 2")
	if err != nil {
		db.Close()
		return nil, "", fmt.Errorf("agy_schema_unsupported: %w", err)
	}
	var ids []string
	for metaRows.Next() {
		var cid string
		if scanErr := metaRows.Scan(&cid); scanErr != nil {
			metaRows.Close()
			db.Close()
			return nil, "", scanErr
		}
		ids = append(ids, cid)
	}
	if err := metaRows.Err(); err != nil {
		metaRows.Close()
		db.Close()
		return nil, "", err
	}
	metaRows.Close()
	if len(ids) != 1 || ids[0] != stem {
		db.Close()
		return nil, "", errors.New("agy_identity_invalid")
	}

	schemaRows, err := db.Query("PRAGMA table_info(steps)")
	if err != nil {
		db.Close()
		return nil, "", fmt.Errorf("agy_schema_unsupported: %w", err)
	}
	hasIdxPK := false
	colCount := 0
	for schemaRows.Next() {
		colCount++
		var cid int
		var name, colType string
		var notNull int
		var dflt sql.NullString
		var pk int
		if scanErr := schemaRows.Scan(&cid, &name, &colType, &notNull, &dflt, &pk); scanErr == nil {
			if name == "idx" && strings.EqualFold(colType, "INTEGER") && pk == 1 {
				hasIdxPK = true
			}
		}
	}
	if err := schemaRows.Err(); err != nil {
		schemaRows.Close()
		db.Close()
		return nil, "", err
	}
	schemaRows.Close()
	if colCount > 128 || !hasIdxPK {
		db.Close()
		return nil, "", errors.New("agy_schema_unsupported")
	}

	return db, stem, nil
}

type agySQLiteStepRow struct {
	idx      int64
	stepType uint64
	status   uint64
	payload  []byte
	metadata []byte
}

func readAGYSQLiteSummary(path, sessionID string, projects []config.ProjectConfig) (string, string, protocol.SessionStatus, []protocol.TranscriptEvent, error) {
	db, stem, err := openValidatedAGYSQLite(path)
	if err != nil {
		return "", "", protocol.StatusIdle, nil, err
	}
	defer db.Close()

	var hasActive int
	if err := db.QueryRow("SELECT EXISTS(SELECT 1 FROM steps WHERE status NOT IN (3,4,5,6,7,12))").Scan(&hasActive); err != nil {
		return "", "", protocol.StatusIdle, nil, err
	}
	sessionStatus := protocol.StatusIdle
	if hasActive != 0 {
		sessionStatus = protocol.StatusRunning
	}

	rows, err := db.Query(
		"SELECT idx, step_type, status, CASE WHEN length(step_payload) <= ? THEN step_payload ELSE NULL END, CASE WHEN length(metadata) <= ? THEN metadata ELSE NULL END, step_format FROM steps ORDER BY idx DESC LIMIT ?",
		agyMaxSummaryPayloadBytes, agyMaxSummaryMetadataBytes, agyMaxSummarySteps,
	)
	if err != nil {
		return "", "", protocol.StatusIdle, nil, err
	}
	defer rows.Close()

	tail := make([]agySQLiteStepRow, 0, agyMaxSummarySteps)
	for rows.Next() {
		var row agySQLiteStepRow
		var stepFormat int64
		if scanErr := rows.Scan(&row.idx, &row.stepType, &row.status, &row.payload, &row.metadata, &stepFormat); scanErr != nil {
			return "", "", protocol.StatusIdle, nil, scanErr
		}
		if row.idx < 0 || stepFormat != 0 {
			return "", "", protocol.StatusIdle, nil, errors.New("agy_step_invalid")
		}
		tail = append(tail, row)
	}
	if err := rows.Err(); err != nil {
		return "", "", protocol.StatusIdle, nil, err
	}

	for l, r := 0, len(tail)-1; l < r; l, r = l+1, r-1 {
		tail[l], tail[r] = tail[r], tail[l]
	}

	var events []protocol.TranscriptEvent
	for _, row := range tail {
		if row.payload == nil {
			continue
		}
		projected, projErr := projectAGYStep(sessionID, stem, row.idx, row.stepType, row.status, row.payload, row.metadata)
		if projErr != nil {
			return "", "", protocol.StatusIdle, nil, projErr
		}
		for offset, ev := range projected {
			ev.Seq = row.idx*1000 + int64(offset) + 1
			events = append(events, ev)
		}
	}

	workDir := extractAGYWorkDirFromRows(tail, projects)
	if workDir == "" {
		headRows, herr := db.Query(
			"SELECT idx, step_type, status, CASE WHEN length(step_payload) <= ? THEN step_payload ELSE NULL END, CASE WHEN length(metadata) <= ? THEN metadata ELSE NULL END FROM steps ORDER BY idx ASC LIMIT 5",
			agyMaxSummaryPayloadBytes, agyMaxSummaryMetadataBytes,
		)
		if herr == nil {
			var head []agySQLiteStepRow
			for headRows.Next() {
				var row agySQLiteStepRow
				if headRows.Scan(&row.idx, &row.stepType, &row.status, &row.payload, &row.metadata) == nil {
					head = append(head, row)
				}
			}
			headRows.Close()
			workDir = extractAGYWorkDirFromRows(head, projects)
		}
	}

	title := readAGYSummaryTitle(path, stem)
	return title, workDir, sessionStatus, events, nil
}

func readAGYSQLiteEvents(path, sessionID string) (string, protocol.SessionStatus, []protocol.TranscriptEvent, error) {
	db, stem, err := openValidatedAGYSQLite(path)
	if err != nil {
		return "", protocol.StatusIdle, nil, err
	}
	defer db.Close()

	rows, err := db.Query(
		"SELECT idx, step_type, status, substr(step_payload, 1, ?), substr(metadata, 1, ?), step_format FROM steps ORDER BY idx",
		agyMaxBlobBytes+1, agyMaxBlobBytes+1,
	)
	if err != nil {
		return "", protocol.StatusIdle, nil, err
	}
	defer rows.Close()

	var events []protocol.TranscriptEvent
	sessionStatus := protocol.StatusIdle

	for rows.Next() {
		var idx int64
		var stepType, status uint64
		var stepFormat int64
		var payload, metadata []byte
		if scanErr := rows.Scan(&idx, &stepType, &status, &payload, &metadata, &stepFormat); scanErr != nil {
			return "", protocol.StatusIdle, nil, scanErr
		}
		if idx < 0 || stepFormat != 0 {
			return "", protocol.StatusIdle, nil, errors.New("agy_step_invalid")
		}
		if !agyTerminalStatuses[status] {
			sessionStatus = protocol.StatusRunning
		}
		projected, projErr := projectAGYStep(sessionID, stem, idx, stepType, status, payload, metadata)
		if projErr != nil {
			return "", protocol.StatusIdle, nil, projErr
		}
		for offset, ev := range projected {
			ev.Seq = idx*1000 + int64(offset) + 1
			events = append(events, ev)
		}
	}
	if err := rows.Err(); err != nil {
		return "", protocol.StatusIdle, nil, err
	}

	title := readAGYSummaryTitle(path, stem)
	return title, sessionStatus, events, nil
}

type agyHistoryPosition struct {
	idx     int64
	ordinal int64
}

func readAGYSQLiteHistoryPage(path, sessionID string, req protocol.ReadHistoryRequest) (protocol.ReadHistoryResponse, error) {
	db, stem, err := openValidatedAGYSQLite(path)
	if err != nil {
		return protocol.ReadHistoryResponse{}, err
	}
	defer db.Close()

	limit := req.Limit
	if limit < 1 {
		limit = defaultHistoryLimit
	}
	if limit > maxHistoryLimit {
		limit = maxHistoryLimit
	}
	var boundary *agyHistoryPosition
	if req.SourceBeforeCursor != "" {
		parsed, parseErr := decodeAGYHistoryCursor(req.SourceBeforeCursor)
		if parseErr != nil {
			return protocol.ReadHistoryResponse{}, parseErr
		}
		var exists int
		if err := db.QueryRow("SELECT EXISTS(SELECT 1 FROM steps WHERE idx = ?)", parsed.idx).Scan(&exists); err != nil {
			return protocol.ReadHistoryResponse{}, err
		}
		if exists == 0 {
			return protocol.ReadHistoryResponse{}, errors.New("agy_history_cursor_expired")
		}
		boundary = &parsed
	}
	query := "SELECT idx FROM steps ORDER BY idx DESC LIMIT ?"
	args := []any{100}
	if boundary != nil {
		query = "SELECT idx FROM steps WHERE idx <= ? ORDER BY idx DESC LIMIT ?"
		args = []any{boundary.idx, 100}
	}
	rows, err := db.Query(query, args...)
	if err != nil {
		return protocol.ReadHistoryResponse{}, err
	}
	var indexes []int64
	for rows.Next() {
		var idx int64
		if err := rows.Scan(&idx); err != nil {
			rows.Close()
			return protocol.ReadHistoryResponse{}, err
		}
		if idx < 0 {
			rows.Close()
			return protocol.ReadHistoryResponse{}, errors.New("agy_step_invalid")
		}
		indexes = append(indexes, idx)
	}
	if err := rows.Err(); err != nil {
		rows.Close()
		return protocol.ReadHistoryResponse{}, err
	}
	rows.Close()

	type indexedEvents struct {
		idx    int64
		events []protocol.TranscriptEvent
	}
	byStep := make([]indexedEvents, 0, len(indexes))
	bytesRead := int64(0)
	for _, idx := range indexes {
		var row agySQLiteStepRow
		var stepType, status uint64
		var stepFormat int64
		if err := db.QueryRow(
			"SELECT idx, step_type, status, substr(step_payload, 1, ?), substr(metadata, 1, ?), step_format FROM steps WHERE idx = ?",
			agyMaxBlobBytes+1, agyMaxBlobBytes+1, idx,
		).Scan(&row.idx, &stepType, &status, &row.payload, &row.metadata, &stepFormat); err != nil {
			return protocol.ReadHistoryResponse{}, err
		}
		if row.idx != idx || stepFormat != 0 || len(row.payload) > agyMaxBlobBytes || len(row.metadata) > agyMaxBlobBytes {
			return protocol.ReadHistoryResponse{}, errors.New("agy_step_invalid")
		}
		row.stepType, row.status = stepType, status
		rowBytes := int64(len(row.payload) + len(row.metadata))
		if rowBytes+bytesRead > maxHistoryPageBytes {
			break
		}
		bytesRead += rowBytes
		projected, projectErr := projectAGYStep(sessionID, stem, row.idx, row.stepType, row.status, row.payload, row.metadata)
		if projectErr != nil {
			return protocol.ReadHistoryResponse{}, projectErr
		}
		stepEvents := make([]protocol.TranscriptEvent, 0, len(projected))
		for ordinal, event := range projected {
			event.Seq = idx*1000 + int64(ordinal) + 1
			if boundary != nil && idx == boundary.idx && int64(ordinal+1) >= boundary.ordinal {
				continue
			}
			stepEvents = append(stepEvents, event)
		}
		byStep = append(byStep, indexedEvents{idx: idx, events: stepEvents})
	}

	var all []protocol.TranscriptEvent
	for i := len(byStep) - 1; i >= 0; i-- {
		all = append(all, byStep[i].events...)
	}
	if all == nil {
		all = []protocol.TranscriptEvent{}
	}
	truncated := len(all) > limit
	if truncated {
		all = all[len(all)-limit:]
	}
	more := truncated
	var next string
	if len(all) > 0 {
		oldest := all[0].Seq
		oldestIdx, oldestOrdinal := oldest/1000, oldest%1000
		if !more {
			var exists int
			if err := db.QueryRow("SELECT EXISTS(SELECT 1 FROM steps WHERE idx < ?)", oldestIdx).Scan(&exists); err != nil {
				return protocol.ReadHistoryResponse{}, err
			}
			more = exists != 0
		}
		if more {
			next = encodeAGYHistoryCursor(agyHistoryPosition{idx: oldestIdx, ordinal: oldestOrdinal})
		}
	} else if len(byStep) > 0 {
		oldestIdx := byStep[len(byStep)-1].idx
		var exists int
		if err := db.QueryRow("SELECT EXISTS(SELECT 1 FROM steps WHERE idx < ?)", oldestIdx).Scan(&exists); err != nil {
			return protocol.ReadHistoryResponse{}, err
		}
		more = exists != 0
		if more {
			next = encodeAGYHistoryCursor(agyHistoryPosition{idx: oldestIdx, ordinal: 1 << 30})
		}
	} else if len(indexes) > 0 {
		return protocol.ReadHistoryResponse{SessionID: sessionID, Events: []protocol.TranscriptEvent{}, HasMore: true, HistoryQuality: protocol.HistoryQualityPartial}, nil
	}
	quality := protocol.HistoryQualityComplete
	if more {
		quality = protocol.HistoryQualityExact
	}
	return protocol.ReadHistoryResponse{SessionID: sessionID, Events: all, HasMore: more, NextSourceCursor: next, HistoryQuality: quality}, nil
}

func encodeAGYHistoryCursor(position agyHistoryPosition) string {
	return "a1." + strconv.FormatInt(position.idx, 36) + "." + strconv.FormatInt(position.ordinal, 36)
}

func decodeAGYHistoryCursor(cursor string) (agyHistoryPosition, error) {
	parts := strings.Split(cursor, ".")
	if len(parts) != 3 || parts[0] != "a1" || len(cursor) > 64 {
		return agyHistoryPosition{}, errors.New("agy_history_cursor_invalid")
	}
	idx, idxErr := strconv.ParseInt(parts[1], 36, 64)
	ordinal, ordErr := strconv.ParseInt(parts[2], 36, 64)
	if idxErr != nil || ordErr != nil || idx < 0 || ordinal < 0 || ordinal > 1<<30 {
		return agyHistoryPosition{}, errors.New("agy_history_cursor_invalid")
	}
	return agyHistoryPosition{idx: idx, ordinal: ordinal}, nil
}

func extractAGYWorkDirFromRows(rows []agySQLiteStepRow, projects []config.ProjectConfig) string {
	var fallback string
	recordCandidate := func(raw string) string {
		cand := normalizeAGYPathCandidate(raw)
		if cand == "" || isAGYInternalPath(cand) {
			return ""
		}
		if matchProjectForWorkDir(cand, projects) != "" {
			if info, err := os.Stat(cand); err == nil && !info.IsDir() {
				return filepath.Dir(cand)
			}
			return cand
		}
		if fallback == "" {
			if info, err := os.Stat(cand); err == nil {
				if info.IsDir() {
					fallback = cand
				} else {
					fallback = filepath.Dir(cand)
				}
			}
		}
		return ""
	}

	pathKeys := []string{
		"cwd", "work_dir", "workDir", "workspace", "workspace_path", "workspacePath",
		"repo_path", "repoPath", "project_path", "projectPath",
		"directory_path", "DirectoryPath", "SearchPath", "TargetFile", "AbsolutePath", "file_path", "path",
	}

	for _, row := range rows {
		if len(row.metadata) > 0 {
			if meta, err := parseProtoFields(row.metadata); err == nil {
				if call, cerr := protoSubmessage(meta, 4); cerr == nil {
					if rawArgs, _ := protoText(call, 3); rawArgs != "" {
						var argsObj map[string]any
						if json.Unmarshal([]byte(rawArgs), &argsObj) == nil && argsObj != nil {
							for _, k := range pathKeys {
								if val := extractString(argsObj, k); val != "" {
									if matched := recordCandidate(val); matched != "" {
										return matched
									}
								}
							}
						}
					}
				}
				for _, s := range collectProtoPathStrings(meta, 0, 3) {
					if matched := recordCandidate(s); matched != "" {
						return matched
					}
				}
			}
		}
		if len(row.payload) > 0 {
			if step, err := parseProtoFields(row.payload); err == nil {
				for _, s := range collectProtoPathStrings(step, 0, 3) {
					if matched := recordCandidate(s); matched != "" {
						return matched
					}
				}
			}
		}
	}
	return fallback
}

func collectProtoPathStrings(fields map[protoKey][]protoValue, depth, maxDepth int) []string {
	if depth > maxDepth || len(fields) == 0 {
		return nil
	}
	var out []string
	for k, vals := range fields {
		if k.wire != 2 {
			continue
		}
		for _, v := range vals {
			if len(v.bytes) == 0 || len(v.bytes) > 1024 {
				continue
			}
			s := string(v.bytes)
			if looksLikeAGYPathOrURI(s) {
				out = append(out, s)
			} else if depth < maxDepth {
				if sub, err := parseProtoFields(v.bytes); err == nil && len(sub) > 0 {
					out = append(out, collectProtoPathStrings(sub, depth+1, maxDepth)...)
				}
			}
			if len(out) >= 32 {
				return out
			}
		}
	}
	return out
}

func looksLikeAGYPathOrURI(s string) bool {
	s = strings.TrimSpace(s)
	if len(s) < 3 || strings.ContainsAny(s, "\r\n\x00") {
		return false
	}
	if strings.HasPrefix(s, "file://") {
		return true
	}
	if strings.HasPrefix(s, "/") && !strings.HasPrefix(s, "//") {
		return !strings.ContainsAny(s, " \t{}[]\"")
	}
	if len(s) >= 3 && ((s[0] >= 'A' && s[0] <= 'Z') || (s[0] >= 'a' && s[0] <= 'z')) && s[1] == ':' && (s[2] == '\\' || s[2] == '/') {
		return !strings.ContainsAny(s, "{}[]\"")
	}
	return false
}

func normalizeAGYPathCandidate(raw string) string {
	s := strings.TrimSpace(raw)
	if s == "" {
		return ""
	}
	if strings.HasPrefix(s, "file://") {
		u, err := url.Parse(s)
		if err != nil {
			return ""
		}
		p := u.Path
		if runtime.GOOS == "windows" && len(p) >= 3 && p[0] == '/' && p[2] == ':' {
			p = p[1:]
		}
		s = p
	}
	if !filepath.IsAbs(s) {
		return ""
	}
	return filepath.Clean(s)
}

func isAGYInternalPath(p string) bool {
	lower := strings.ToLower(filepath.ToSlash(p))
	return strings.Contains(lower, "/.gemini/antigravity") || strings.Contains(lower, "/agy-slots/")
}

func readAGYSummaryTitle(dbPath, conversationID string) string {
	candidates := []string{
		filepath.Join(filepath.Dir(filepath.Dir(dbPath)), "conversation_summaries.db"),
		filepath.Join(filepath.Dir(dbPath), "conversation_summaries.db"),
	}
	for _, sumPath := range candidates {
		if _, err := os.Stat(sumPath); err != nil {
			continue
		}
		db, err := sql.Open("sqlite", sqliteReadOnlyURI(sumPath))
		if err != nil {
			continue
		}
		_, _ = db.Exec("PRAGMA query_only = ON")
		rows, qerr := db.Query(
			"SELECT substr(title, 1, 161), substr(preview, 1, 161) FROM conversation_summaries WHERE conversation_id = ? LIMIT 2",
			conversationID,
		)
		if qerr != nil {
			db.Close()
			continue
		}
		var titles []string
		for rows.Next() {
			var t, p sql.NullString
			if rows.Scan(&t, &p) == nil {
				val := strings.TrimSpace(t.String)
				if val == "" {
					val = strings.TrimSpace(p.String)
				}
				titles = append(titles, val)
			}
		}
		rows.Close()
		db.Close()
		if len(titles) == 1 && titles[0] != "" {
			return truncateTitle(titles[0], 160)
		}
	}
	return ""
}

type protoKey struct {
	number uint64
	wire   uint8
}

type protoValue struct {
	varint uint64
	bytes  []byte
}

func parseProtoVarint(data []byte, pos int) (uint64, int, error) {
	var val uint64
	for shift := uint(0); shift < 70; shift += 7 {
		if pos >= len(data) {
			return 0, 0, errors.New("agy_proto_invalid")
		}
		b := data[pos]
		pos++
		if shift == 63 && b > 1 {
			return 0, 0, errors.New("agy_proto_invalid")
		}
		val |= uint64(b&0x7f) << shift
		if b < 0x80 {
			return val, pos, nil
		}
	}
	return 0, 0, errors.New("agy_proto_invalid")
}

func parseProtoFields(data []byte) (map[protoKey][]protoValue, error) {
	if len(data) > agyMaxBlobBytes {
		return nil, errors.New("agy_blob_invalid")
	}
	res := make(map[protoKey][]protoValue)
	pos := 0
	count := 0
	for pos < len(data) {
		tag, nextPos, err := parseProtoVarint(data, pos)
		if err != nil {
			return nil, err
		}
		pos = nextPos
		number := tag >> 3
		wire := uint8(tag & 7)
		count++
		if number < 1 || number >= (1<<29) || count > agyMaxProtoField {
			return nil, errors.New("agy_proto_invalid")
		}

		var pv protoValue
		switch wire {
		case 0:
			v, np, verr := parseProtoVarint(data, pos)
			if verr != nil {
				return nil, verr
			}
			pv.varint = v
			pos = np
		case 1:
			if 8 > len(data)-pos {
				return nil, errors.New("agy_proto_invalid")
			}
			pv.bytes = data[pos : pos+8]
			pos += 8
		case 2:
			size, np, serr := parseProtoVarint(data, pos)
			if serr != nil {
				return nil, serr
			}
			pos = np
			if size > uint64(len(data)-pos) {
				return nil, errors.New("agy_proto_invalid")
			}
			pv.bytes = data[pos : pos+int(size)]
			pos += int(size)
		case 5:
			if 4 > len(data)-pos {
				return nil, errors.New("agy_proto_invalid")
			}
			pv.bytes = data[pos : pos+4]
			pos += 4
		default:
			return nil, errors.New("agy_proto_invalid")
		}

		k := protoKey{number: number, wire: wire}
		res[k] = append(res[k], pv)
	}
	return res, nil
}

func protoOneVarint(msg map[protoKey][]protoValue, number uint64) (uint64, error) {
	vals := msg[protoKey{number: number, wire: 0}]
	if len(vals) > 1 {
		return 0, errors.New("agy_proto_ambiguous")
	}
	if len(vals) == 0 {
		return 0, nil
	}
	return vals[0].varint, nil
}

func protoOneBytes(msg map[protoKey][]protoValue, number uint64) ([]byte, error) {
	vals := msg[protoKey{number: number, wire: 2}]
	if len(vals) > 1 {
		return nil, errors.New("agy_proto_ambiguous")
	}
	if len(vals) == 0 {
		return nil, nil
	}
	return vals[0].bytes, nil
}

func protoText(msg map[protoKey][]protoValue, number uint64) (string, error) {
	b, err := protoOneBytes(msg, number)
	if err != nil {
		return "", err
	}
	return string(b), nil
}

func protoSubmessage(msg map[protoKey][]protoValue, number uint64) (map[protoKey][]protoValue, error) {
	b, err := protoOneBytes(msg, number)
	if err != nil {
		return nil, err
	}
	return parseProtoFields(b)
}

func protoTimestamp(meta map[protoKey][]protoValue) (time.Time, error) {
	stamp, err := protoSubmessage(meta, 1)
	if err != nil {
		return time.Time{}, err
	}
	secs, err := protoOneVarint(stamp, 1)
	if err != nil {
		return time.Time{}, err
	}
	nanos, err := protoOneVarint(stamp, 2)
	if err != nil {
		return time.Time{}, err
	}
	if secs == 0 {
		return time.Time{}, nil
	}
	if nanos >= 1_000_000_000 {
		return time.Time{}, errors.New("agy_timestamp_invalid")
	}
	return time.Unix(int64(secs), int64(nanos)).UTC(), nil
}

func projectAGYStep(sessionID, token string, index int64, kind, status uint64, payload, metadata []byte) ([]protocol.TranscriptEvent, error) {
	step, err := parseProtoFields(payload)
	if err != nil {
		return nil, err
	}
	meta, err := parseProtoFields(metadata)
	if err != nil {
		return nil, err
	}

	stepKind, err := protoOneVarint(step, 1)
	if err != nil || stepKind != kind {
		return nil, errors.New("agy_step_invalid")
	}
	stepStatus, err := protoOneVarint(step, 4)
	if err != nil || stepStatus != status || !agyValidStatuses[status] {
		return nil, errors.New("agy_step_invalid")
	}

	emittedAt, err := protoTimestamp(meta)
	if err != nil {
		return nil, err
	}

	var events []protocol.TranscriptEvent

	if modelMsg, merr := protoSubmessage(meta, 24); merr == nil {
		model, _ := protoText(modelMsg, 8)
		if model == "" {
			model, _ = protoText(modelMsg, 20)
		}
		if model != "" {
			if len(model) > 160 {
				model = model[:160]
			}
			events = append(events, protocol.TranscriptEvent{
				Kind:    "status",
				Payload: mustJSON(map[string]any{"model": model}),
			})
		}
	}

	switch kind {
	case 14, 15:
		bodyField := uint64(20)
		if kind == 14 {
			bodyField = 19
		}
		body, berr := protoSubmessage(step, bodyField)
		if berr != nil {
			return nil, berr
		}
		var text string
		if kind == 14 {
			text, _ = protoText(body, 2)
			if text == "" {
				text, _ = protoText(body, 1)
			}
			if text == "" {
				var parts []string
				for _, item := range body[protoKey{number: 3, wire: 2}] {
					if sub, serr := parseProtoFields(item.bytes); serr == nil {
						if t, _ := protoText(sub, 1); t != "" {
							parts = append(parts, t)
						}
					}
				}
				text = strings.Join(parts, "\n")
			}
		} else {
			text, _ = protoText(body, 8)
			if text == "" {
				text, _ = protoText(body, 1)
			}
		}
		text = protocol.RedactText(text)
		msgKind := "assistant_message"
		if kind == 14 {
			msgKind = "user_message"
		}
		for block, start := 0, 0; start < len(text); block, start = block+1, start+4000 {
			end := start + 4000
			if end > len(text) {
				end = len(text)
			}
			events = append(events, protocol.TranscriptEvent{
				Kind: msgKind,
				Payload: mustJSON(map[string]any{
					"text":         text[start:end],
					"message_id":   deterministicEventID(token, fmt.Sprintf("%d", index), fmt.Sprintf("message:%d", block)),
					"content_mode": "snapshot",
					"is_complete":  agyTerminalStatuses[status],
				}),
			})
		}

	case 5, 7, 8, 9, 21, 33, 132:
		call, cerr := protoSubmessage(meta, 4)
		if cerr != nil {
			return nil, cerr
		}
		name, _ := protoText(call, 2)
		if name == "" {
			name = agyFallbackToolName(kind)
		}
		if len(name) > 128 {
			name = name[:128]
		}
		rawArgs, _ := protoText(call, 3)
		callID := deterministicEventID(token, fmt.Sprintf("%d", index), "tool")
		callStatus := "running"
		if agyTerminalStatuses[status] {
			callStatus = "completed"
		}
		events = append(events, protocol.TranscriptEvent{
			Kind: "tool_call",
			Payload: mustJSON(map[string]any{
				"call_id":   callID,
				"tool_name": name,
				"arguments": protocol.RedactText(rawArgs),
				"status":    callStatus,
			}),
		})
		if agyTerminalStatuses[status] {
			resText, rerr := extractAGYToolResult(kind, step)
			if rerr != nil {
				return nil, rerr
			}
			resStatus := "error"
			if status == 3 {
				resStatus = "ok"
			}
			events = append(events, protocol.TranscriptEvent{
				Kind: "tool_result",
				Payload: mustJSON(map[string]any{
					"call_id":   callID,
					"tool_name": name,
					"result":    protocol.RedactText(resText),
					"status":    resStatus,
				}),
			})
		}

	case 17:
		body, berr := protoSubmessage(step, 24)
		if berr != nil {
			return nil, berr
		}
		if flag, _ := protoOneVarint(body, 5); flag != 0 {
			errMsg, _ := protoSubmessage(body, 3)
			if text, _ := protoText(errMsg, 1); text != "" {
				text = protocol.RedactText(text)
				if len(text) > 4000 {
					text = text[:4000]
				}
				events = append(events, protocol.TranscriptEvent{
					Kind: "assistant_message",
					Payload: mustJSON(map[string]any{
						"text":         text,
						"message_id":   deterministicEventID(token, fmt.Sprintf("%d", index), "error"),
						"content_mode": "snapshot",
						"is_complete":  true,
					}),
				})
			}
		}

	case 1, 2, 23, 98, 101:
		// Known internal/metadata step kinds with no user-visible events.

	default:
		// Unknown/newer protobuf step kinds are skipped cleanly so a single new step never aborts DB parsing.
		return nil, nil
	}

	for offset := range events {
		events[offset].SessionID = sessionID
		events[offset].EventID = deterministicEventID(token, fmt.Sprintf("%d", index), fmt.Sprintf("%d", offset), events[offset].Kind)
		events[offset].Payload = protocol.RedactJSON(events[offset].Payload)
		if !emittedAt.IsZero() {
			events[offset].EmittedAt = emittedAt
		}
	}

	return events, nil
}

func agyFallbackToolName(kind uint64) string {
	switch kind {
	case 5:
		return "code_action"
	case 7:
		return "grep_search"
	case 8:
		return "view_file"
	case 9:
		return "list_directory"
	case 21:
		return "run_command"
	case 33:
		return "search_web"
	default:
		return "tool"
	}
}

func extractAGYToolResult(kind uint64, step map[protoKey][]protoValue) (string, error) {
	if kind == 132 {
		outer, err := protoSubmessage(step, 140)
		if err != nil {
			return "", err
		}
		inner, err := protoSubmessage(outer, 2)
		if err != nil {
			return "", err
		}
		return protoText(inner, 1)
	}

	fieldMap := map[uint64]uint64{
		5: 10, 7: 13, 8: 14, 9: 15, 21: 28, 33: 42,
	}
	body, err := protoSubmessage(step, fieldMap[kind])
	if err != nil {
		return "", err
	}

	switch kind {
	case 8:
		return protoText(body, 4)
	case 7:
		return protoText(body, 3)
	case 9:
		var lines []string
		for _, row := range body[protoKey{number: 3, wire: 2}] {
			sub, serr := parseProtoFields(row.bytes)
			if serr != nil {
				return "", serr
			}
			if t, _ := protoText(sub, 1); t != "" {
				lines = append(lines, t)
			}
		}
		return strings.Join(lines, "\n"), nil
	case 21:
		if sub, serr := protoSubmessage(body, 26); serr == nil {
			if t, _ := protoText(sub, 1); t != "" {
				return t, nil
			}
		}
		if sub, serr := protoSubmessage(body, 21); serr == nil {
			if t, _ := protoText(sub, 1); t != "" {
				return t, nil
			}
		}
		var parts []string
		if s4, _ := protoText(body, 4); s4 != "" {
			parts = append(parts, s4)
		}
		if s5, _ := protoText(body, 5); s5 != "" {
			parts = append(parts, s5)
		}
		return strings.Join(parts, "\n"), nil
	case 33:
		return protoText(body, 5)
	default:
		return protoText(body, 26)
	}
}

func mustJSON(v any) json.RawMessage {
	b, err := json.Marshal(v)
	if err != nil {
		return json.RawMessage(`{}`)
	}
	return b
}
