package agents

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"strings"
	"sync"
	"time"

	"github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

const (
	agyMinSlot                 = 1
	agyMaxSlot                 = 10
	agyMaxBlobBytes            = 2 << 20
	agyMaxSummaryPayloadBytes  = 256 << 10
	agyMaxSummaryMetadataBytes = 64 << 10
	agyMaxSummarySteps         = 12
	agyMaxProtoField           = 65536
	agyStaleActiveCutoff       = 3 * time.Minute
	agyChildWorkCutoff         = 10 * time.Minute

	agyStepStatusUnspecified uint64 = 0
	agyStepStatusPending     uint64 = 1
	agyStepStatusRunning     uint64 = 2
	// agyStepStatusDone = 3 is declared in agy_turn_outcome.go.
	agyStepStatusInvalid     uint64 = 4
	agyStepStatusCleared     uint64 = 5
	agyStepStatusCanceled    uint64 = 6
	agyStepStatusError       uint64 = 7
	agyStepStatusGenerating  uint64 = 8
	agyStepStatusWaiting     uint64 = 9
	agyStepStatusQueued      uint64 = 11
	agyStepStatusInterrupted uint64 = 12
)

var agyUUIDPattern = regexp.MustCompile(`^[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$`)

var agyTerminalStatuses = map[uint64]bool{
	agyStepStatusDone:        true,
	agyStepStatusInvalid:     true,
	agyStepStatusCleared:     true,
	agyStepStatusCanceled:    true,
	agyStepStatusError:       true,
	agyStepStatusInterrupted: true,
}

var agyActiveStatuses = map[uint64]bool{
	agyStepStatusPending:    true,
	agyStepStatusRunning:    true,
	agyStepStatusGenerating: true,
	agyStepStatusQueued:     true,
}

var agyValidStatuses = map[uint64]bool{
	agyStepStatusPending:     true,
	agyStepStatusRunning:     true,
	agyStepStatusDone:        true,
	agyStepStatusInvalid:     true,
	agyStepStatusCleared:     true,
	agyStepStatusCanceled:    true,
	agyStepStatusError:       true,
	agyStepStatusGenerating:  true,
	agyStepStatusWaiting:     true,
	agyStepStatusQueued:      true,
	agyStepStatusInterrupted: true,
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

// BuildAGYSlotEnv prepares an isolated process environment and native-home directory for AGY slot 1..10
// using the t3code Antigravity profile contract (GEMINI_HOME, AGY_CLI_FORCE_FILE_TOKEN_STORAGE=1,
// antigravity-keyring-unavailable, antigravity-acp/settings.json, user config sync, and Windows/Unix isolation hardening).
func BuildAGYSlotEnv(slot int) ([]string, string, error) {
	if slot < agyMinSlot || slot > agyMaxSlot {
		return nil, "", fmt.Errorf("agy account slot %d out of range [%d, %d]", slot, agyMinSlot, agyMaxSlot)
	}
	profile, env, err := PrepareAGYProfile(slot)
	if err != nil {
		return nil, "", err
	}
	return env, profile.HomeDir, nil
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
	profile, env, err := PrepareAGYProfile(0)
	if err != nil {
		return nil, "", err
	}
	return env, profile.HomeDir, nil
}

// ListAGYSlots inspects default Slot 0 (~/.gemini) and isolated native AGY slots 1..10,
// reporting login status, auth/proxy config (redacted), rotation group, and cached quota.
func ListAGYSlots() []protocol.AGYSlotSummary {
	now := time.Now().UTC()
	groups := LoadRotationGroups()
	quotas := LoadQuotaCache()
	slotCfgs := LoadAGYSlotConfigs()
	out := make([]protocol.AGYSlotSummary, 0, agyMaxSlot+1)

	defaultHome := agyDefaultUserHome()
	defaultGemini := ""
	defaultGeminiExists := false
	if defaultHome != "" {
		defaultGemini = filepath.Join(defaultHome, ".gemini")
		if info, err := os.Stat(defaultGemini); err == nil && info.IsDir() {
			defaultGeminiExists = true
		}
	}
	logged0, hint0 := inspectAGYSlot0Auth(defaultHome, quotas[0])
	var quota0 *protocol.AGYSlotQuota
	if logged0 || defaultGeminiExists {
		quota0 = quotas[0]
	}
	out = append(out, protocol.AGYSlotSummary{
		Slot:          0,
		HomeDir:       defaultHome,
		GeminiDir:     defaultGemini,
		RotationGroup: "",
		LoggedIn:      logged0,
		AccountHint:   protocol.RedactText(hint0),
		AuthMethod:    string(AGYAuthOAuthPersonal),
		Quota:         quota0,
		LastCheckedAt: now,
	})

	var staleLoggedOutSlots []int
	for slot := agyMinSlot; slot <= agyMaxSlot; slot++ {
		homeDir, err := agySlotHomeDir(slot)
		if err != nil {
			continue
		}
		geminiDir, _ := AGYSlotGeminiDir(slot)
		cfg, ok := slotCfgs[slot]
		if !ok || cfg.AuthMethod == "" {
			cfg.AuthMethod = string(AGYAuthOAuthPersonal)
		}

		var loggedIn bool
		var hint string
		if cfg.AuthMethod == string(AGYAuthGeminiAPIKey) || cfg.AuthMethod == string(AGYAuthAgentPlatform) {
			if cfg.APIKey != "" {
				loggedIn = true
				hint = formatAGYConfigAccountHint(cfg)
			}
		} else {
			loggedIn, hint = inspectAGYSlotAuthWithConfig(homeDir, &cfg)
		}

		var slotQuota *protocol.AGYSlotQuota
		if loggedIn {
			slotQuota = quotas[slot]
		} else if quotas[slot] != nil {
			staleLoggedOutSlots = append(staleLoggedOutSlots, slot)
		}

		out = append(out, protocol.AGYSlotSummary{
			Slot:            slot,
			HomeDir:         homeDir,
			GeminiDir:       geminiDir,
			RotationGroup:   groups[slot],
			LoggedIn:        loggedIn,
			AccountHint:     protocol.RedactText(hint),
			AuthMethod:      cfg.AuthMethod,
			HasAPIKey:       cfg.APIKey != "",
			GCPProject:      cfg.GCPProject,
			GCPLocation:     cfg.GCPLocation,
			ProxyConfigured: cfg.ProxyURL != "",
			ProxyRedacted:   RedactProxyURL(cfg.ProxyURL),
			Quota:           slotQuota,
			LastCheckedAt:   now,
		})
	}
	if len(staleLoggedOutSlots) > 0 {
		agyQuotaCacheMu.Lock()
		cache := loadQuotaCacheLocked()
		if pruneQuotaCacheSlotsLocked(cache, staleLoggedOutSlots) {
			_ = saveQuotaCacheLocked(cache)
		}
		agyQuotaCacheMu.Unlock()
	}
	return out
}

func slotFromAGYHomeDir(homeDir string) int {
	if strings.TrimSpace(homeDir) == "" {
		return 0
	}
	for slot := agyMinSlot; slot <= agyMaxSlot; slot++ {
		expected, err := agySlotHomeDir(slot)
		if err == nil && pathsEquivalent(homeDir, expected) {
			return slot
		}
	}
	return 0
}

func inspectAGYSlot0Auth(userHomeDir string, quota0 *protocol.AGYSlotQuota) (bool, string) {
	const defaultSlotHint = "默认本机 (~/.gemini)"
	loggedIn, hint := inspectAGYSlotAuthWithConfig(userHomeDir, &AGYSlotConfig{AuthMethod: string(AGYAuthOAuthPersonal)})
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
	return inspectAGYSlotAuthWithConfig(homeDir, nil)
}

func inspectAGYSlotAuthWithConfig(homeDir string, preloaded *AGYSlotConfig) (bool, string) {
	if preloaded != nil {
		if preloaded.AuthMethod == string(AGYAuthGeminiAPIKey) || preloaded.AuthMethod == string(AGYAuthAgentPlatform) {
			if preloaded.APIKey != "" {
				return true, formatAGYConfigAccountHint(*preloaded)
			}
			return false, ""
		}
	} else if slot := slotFromAGYHomeDir(homeDir); slot > 0 {
		cfg := GetAGYSlotConfig(slot)
		if cfg.AuthMethod == string(AGYAuthGeminiAPIKey) || cfg.AuthMethod == string(AGYAuthAgentPlatform) {
			if cfg.APIKey != "" {
				return true, formatAGYConfigAccountHint(cfg)
			}
			return false, ""
		}
	}
	if _, err := os.Stat(homeDir); err != nil {
		return false, ""
	}
	accountFiles := []string{
		filepath.Join(homeDir, ".gemini", AntigravityAppDataDirName, "antigravity-oauth-token"),
		filepath.Join(homeDir, ".gemini", AntigravityAppDataDirName, "acp_token.json"),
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
		filepath.Join(homeDir, ".gemini", AntigravityAppDataDirName, "antigravity-oauth-token"),
		filepath.Join(homeDir, ".gemini", AntigravityAppDataDirName, "acp_token.json"),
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

// AGYAdapter executes Antigravity sessions via the persistent t3code-mode `agy acp` runtime pool.
type AGYAdapter struct {
	pool *agyRuntimePool
}

// NewAGYAdapter constructs an AGYAdapter backed by the persistent t3code-mode ACP runtime pool.
func NewAGYAdapter() *AGYAdapter {
	return &AGYAdapter{
		pool: newAGYRuntimePool(),
	}
}

// Close terminates all pooled `agy acp` processes cleanly.
func (a *AGYAdapter) Close() {
	if a != nil && a.pool != nil {
		a.pool.Close()
	}
}

// EvictSlot closes all pooled `agy acp` processes bound to the specified slot.
func (a *AGYAdapter) EvictSlot(slot int) {
	if a != nil && a.pool != nil {
		a.pool.EvictSlot(slot)
	}
}

func (a *AGYAdapter) Engine() protocol.Engine {
	return protocol.EngineAGY
}

func (a *AGYAdapter) Available() bool {
	return commandAvailable(ResolveAGYBinary())
}

func (a *AGYAdapter) StartOrSend(ctx context.Context, opts RunOptions, emit EventEmitter) (RunResult, error) {
	rotationGroup := strings.TrimSpace(opts.RotationGroup)
	resumingSlot0 := opts.AccountSlot == 0 && rotationGroup == "" && strings.TrimSpace(opts.NativeID) != ""
	explicitSlot0 := opts.AccountSlot == 0 && opts.AccountSlotExplicit

	slot := opts.AccountSlot
	if opts.AccountSlot == 0 && rotationGroup != "" && !opts.AccountSlotExplicit {
		if strings.TrimSpace(opts.NativeID) != "" {
			// A rotation group can select a profile for a new session, but cannot
			// recover the profile of an existing native session. Never guess it.
			return RunResult{NativeID: opts.NativeID, WorkDir: opts.WorkDir}, acpError("account_binding_required")
		}
		selected, err := SelectBestAGYSlot(rotationGroup, opts.Model)
		if err != nil {
			return RunResult{}, err
		}
		slot = selected
	} else if slot == 0 && !resumingSlot0 && !explicitSlot0 {
		// New unslotted AGY sessions without a RotationGroup default to isolated Slot 1.
		slot = 1
	}

	releaseSlot, err := acquireActiveAGYSlot(slot)
	if err != nil {
		return RunResult{AccountSlot: slot}, err
	}
	defer releaseSlot()

	currentOpts := opts
	// Persist the resolved profile into the turn options. The rotation group is
	// only an initial selector; it must never be consulted after this ACP turn
	// begins or cause an uncertain user prompt to be replayed on another account.
	currentOpts.AccountSlot = slot
	currentOpts.RotationGroup = ""
	res, failure, runErr := runAGYACPWithPool(ctx, a.pool, slot, currentOpts, emit)
	res.AccountSlot = slot
	if (failure != nil && failure.Class == "usage_limit") || isAGYQuotaExhaustedError(runErr, "") {
		resetAt := ""
		if failure != nil {
			resetAt = failure.ResetAt
		}
		markAGYSlotExhaustedWithReset(slot, opts.Model, resetAt)
	}
	if failure != nil && (failure.Code == "VALIDATION_REQUIRED" || failure.Code == "TOS_DISABLED") {
		markAGYSlotIneligible(slot, failure.Message)
	} else if runErr == nil && failure == nil {
		clearAGYSlotIneligibleOnSuccess(slot)
	}
	return res, runErr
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

// agyHistoryStorageRoots returns only the node-owned storage roots bound to an
// account slot. Discovery intentionally scans every configured slot, but a
// history read must never use another account's transcript as a fallback when
// the selected slot does not contain the requested native session.
func agyHistoryStorageRoots(accountSlot int) []agySearchRoot {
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

	if accountSlot >= agyMinSlot && accountSlot <= agyMaxSlot {
		if homeDir, err := agySlotHomeDir(accountSlot); err == nil {
			addRoot(accountSlot, homeDir)
		}
		return roots
	}
	if accountSlot != 0 {
		return roots
	}

	// Slot 0 is the shared native profile. Preserve both supported legacy
	// native-home locations when the override is absent, but never add isolated
	// numbered slot homes to this route.
	nativeHome := resolveHomeDir("AGF_AGY_NATIVE_HOME", ".gemini", "antigravity-cli")
	addRoot(0, nativeHome)
	if v := strings.TrimSpace(os.Getenv("AGF_AGY_NATIVE_HOME")); v == "" {
		if home, err := os.UserHomeDir(); err == nil && strings.TrimSpace(home) != "" {
			addRoot(0, filepath.Join(home, ".gemini", "antigravity"))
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
			if strings.EqualFold(base, "history.jsonl") {
				continue
			}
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

	for _, root := range agyHistoryStorageRoots(req.AccountSlot) {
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
			if ext == ".jsonl" && stem == req.NativeID && jsonlMatch == "" {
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
	recent := tailEvents(events, 10)
	for i := range recent {
		recent[i].SessionID = nativeID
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
		RecentEvents: recent,
	}, true
}

// --- Read-only native AGY SQLite + bounded protobuf varint decoder (mirrors agy_storage.py) ---
