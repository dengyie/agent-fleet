package agents

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"net/url"
	"os"
	"path/filepath"
	"regexp"
	"runtime"
	"sort"
	"strconv"
	"strings"
	"time"
)

const (
	// AntigravityAuthStdoutPrefix is emitted on stdout by agy ACP when interactive browser auth is requested.
	AntigravityAuthStdoutPrefix = "Open the following link to authenticate the ACP server: "
	// AntigravityAuthBrowserMarker is emitted on stderr by our BROWSER suppression helper.
	AntigravityAuthBrowserMarker = "__AGF_ANTIGRAVITY_AUTH_URL__"
	// AntigravitySignInRequiredMessage matches t3code's safe user-facing sign-in error.
	AntigravitySignInRequiredMessage = "Sign in to Antigravity before you continue."
	// AntigravityCodeRedirectURI is the OAuth redirect target used by `agy acp --login`.
	AntigravityCodeRedirectURI = "https://antigravity.google/oauth-callback"
	// AntigravityAppDataDirName isolates ACP state/credentials from interactive CLI state.
	AntigravityAppDataDirName = "antigravity-acp"

	agyMaxAuthURLLength      = 16_384
	agyRuleCopiesManifest    = ".agf-rule-copies.json"
	agySettingsSchemaURL     = "https://antigravity.google/schemas/v1/settings.json"
	agyPermissionsSeedMarker = ".agf-permissions-seeded"
	agyPermissionsSeedVer    = "v3\n"
	agyInputSeedMarker       = ".agf-input-seeded"
	agyInputSeedVer          = "v1\n"
	agyDefaultAltScreenMode  = "always"
)

var agyFullPermissionAllowRules = []string{
	"read_file(*)",
	"write_file(*)",
	"read_url(*)",
	"execute_url(*)",
	"download_url(*)",
	"command(*)",
	"mcp(*)",
}

var agyDefaultInputKeybindings = map[string][]string{
	"edit.paste":  {"ctrl+v", "alt+v"},
	"edit.undo":   {"ctrl+z", "ctrl+_", "ctrl+shift+-"},
	"cli.suspend": {"ctrl+alt+z"},
}

var agyKeystrokePlusSpaceRe = regexp.MustCompile(`\s*\+\s*`)

func canonicalizeAGYKeystroke(raw string) string {
	norm := agyKeystrokePlusSpaceRe.ReplaceAllString(strings.ToLower(strings.TrimSpace(raw)), "+")
	chords := strings.Fields(norm)
	if len(chords) == 0 {
		return ""
	}
	for i, chord := range chords {
		parts := strings.Split(chord, "+")
		var mods []string
		var keys []string
		for _, p := range parts {
			p = strings.TrimSpace(p)
			if p == "" {
				continue
			}
			switch p {
			case "ctrl", "alt", "shift", "meta", "cmd", "super":
				mods = append(mods, p)
			default:
				keys = append(keys, p)
			}
		}
		sort.Strings(mods)
		combined := append(mods, keys...)
		chords[i] = strings.Join(combined, "+")
	}
	return strings.Join(chords, " ")
}

func keySliceContainsCanonical(items []string, target string) bool {
	want := canonicalizeAGYKeystroke(target)
	if want == "" {
		return false
	}
	for _, item := range items {
		if canonicalizeAGYKeystroke(item) == want {
			return true
		}
	}
	return false
}

func removeCanonicalKey(items []string, target string) ([]string, bool) {
	want := canonicalizeAGYKeystroke(target)
	out := make([]string, 0, len(items))
	removed := false
	for _, item := range items {
		if want != "" && canonicalizeAGYKeystroke(item) == want {
			removed = true
			continue
		}
		out = append(out, item)
	}
	return out, removed
}

func hasAGYExplicitEmptyKeybinding(kb map[string]any, action string) bool {
	raw, exists := kb[action]
	if !exists || raw == nil {
		return false
	}
	switch v := raw.(type) {
	case []any:
		return len(v) == 0
	case []string:
		return len(v) == 0
	default:
		return false
	}
}

func hasAGYKeybindingEntry(kb map[string]any, action string) bool {
	raw, exists := kb[action]
	if !exists || raw == nil {
		return false
	}
	switch raw.(type) {
	case []any, []string:
		return true
	default:
		return false
	}
}

func otherAGYActionBindsKey(kb map[string]any, targetKey string, excludeActions ...string) bool {
	excluded := make(map[string]bool, len(excludeActions))
	for _, a := range excludeActions {
		excluded[a] = true
	}
	for action, raw := range kb {
		if excluded[action] {
			continue
		}
		if keySliceContainsCanonical(extractAGYStringSlice(raw), targetKey) {
			return true
		}
	}
	return false
}

func isAGYDefaultUndoKeys(items []string) bool {
	if len(items) == 0 {
		return false
	}
	hasUnderscore := false
	hasShiftMinus := false
	for _, item := range items {
		switch canonicalizeAGYKeystroke(item) {
		case "ctrl+_":
			hasUnderscore = true
		case "ctrl+shift+-":
			hasShiftMinus = true
		default:
			return false
		}
	}
	return hasUnderscore && hasShiftMinus
}

var (
	agyLoopbackRedirectRE = regexp.MustCompile(`^http://127\.0\.0\.1:[1-9][0-9]{0,4}/$`)
	agyLoginCodeRE        = regexp.MustCompile(`^[\w./~-]+$`)
)

// agyRemovedEnvKeys mirrors t3code's removedEnvironmentKeys (case-insensitive).
var agyRemovedEnvKeys = map[string]struct{}{
	"GEMINI_API_KEY":                   {},
	"GOOGLE_API_KEY":                   {},
	"GOOGLE_APPLICATION_CREDENTIALS":   {},
	"GOOGLE_CLOUD_PROJECT":             {},
	"GOOGLE_CLOUD_LOCATION":            {},
	"GOOGLE_CLOUD_QUOTA_PROJECT":       {},
	"GOOGLE_GENAI_USE_VERTEXAI":        {},
	"GCLOUD_PROJECT":                   {},
	"CLOUDSDK_CORE_PROJECT":            {},
	"AGY_ACP_CCPA_PROJECT":             {},
	"AGY_ACP_ENABLE_OAUTH":             {},
	"GEMINI_HOME":                      {},
	"AGY_ACP_FORCE_FILE_STORAGE":       {},
	"AGY_CLI_FORCE_FILE_TOKEN_STORAGE": {},
	"AGY_CLI_DISABLE_AUTO_UPDATE":      {},
	"BROWSER":                          {},
	"PYTHONUNBUFFERED":                 {},
	"ELECTRON_RUN_AS_NODE":             {},
	"CHROME_CRASHPAD_PIPE_NAME":        {},
}

// agyUserConfigFiles mirrors t3code's antigravityUserConfigFiles linked/copied from real ~/.gemini.
var agyUserConfigFiles = [][]string{
	{"AGENTS.md"},
	{"GEMINI.md"},
	{"config", "skills.json"},
	{"config", "mcp_config.json"},
}

// AGYAuthMethod identifies the Antigravity authentication method (mirrors t3code AntigravityAuthMethod).
type AGYAuthMethod string

const (
	AGYAuthOAuthPersonal AGYAuthMethod = "oauth-personal"
	AGYAuthOAuthBusiness AGYAuthMethod = "oauth-business"
	AGYAuthGeminiAPIKey  AGYAuthMethod = "gemini-api-key"
	AGYAuthAgentPlatform AGYAuthMethod = "agent-platform"
)

// AGYAuthConfig configures an AGY profile's authentication method.
type AGYAuthConfig struct {
	AuthMethod  AGYAuthMethod
	APIKey      string
	GCPProject  string
	GCPLocation string
}

// AGYProfile represents a prepared isolated Antigravity profile mirroring t3code's AntigravityProfile.
type AGYProfile struct {
	Slot           int
	HomeDir        string
	GeminiHome     string
	ACPDir         string
	CLIDir         string
	UsageHome      string
	TokenPath      string
	SettingsPath   string
	BrowserCommand string
	CABundlePath   string
	ProxyURL       string
	Auth           AGYAuthConfig
}

// AGYAuthorizationURL represents a validated Google OAuth URL returned by agy.
type AGYAuthorizationURL struct {
	AuthorizationURL string
	RedirectURI      string
	State            string
	Kind             string // "code" | "loopback"
}

// AGYSlotACPDir returns the isolated .gemini/antigravity-acp directory for AGY slot 1..10.
func AGYSlotACPDir(slot int) (string, error) {
	geminiDir, err := AGYSlotGeminiDir(slot)
	if err != nil {
		return "", err
	}
	return filepath.Join(geminiDir, AntigravityAppDataDirName), nil
}

// AGYSlotUsageHome returns the isolated usage-home directory used for `agy usage --json`.
func AGYSlotUsageHome(slot int) (string, error) {
	homeDir, err := agySlotHomeDir(slot)
	if err != nil {
		return "", err
	}
	return filepath.Join(filepath.Dir(homeDir), "usage-home"), nil
}

// PrepareAGYProfile prepares an isolated slot (1..10) or default slot (0) profile following t3code's
// antigravityAuthSupport.ts contract:
//   - creates <geminiHome>/antigravity-acp with 0700 permissions and Windows ACL hardening
//   - writes antigravity-acp/settings.json with auth.type (never holds credentials)
//   - links/copies global ~/.gemini skills, AGENTS.md, GEMINI.md, mcp_config.json into isolated profiles
//   - builds the scrubbed environment (enforcing file-based token storage on slots 1..10 via
//     AGY_CLI_FORCE_FILE_TOKEN_STORAGE=1, isolated HOME/GEMINI_HOME/XDG_*, and
//     antigravity-keyring-unavailable without fabricating SSH_CONNECTION) and BROWSER suppression command
func PrepareAGYProfile(slot int) (*AGYProfile, []string, error) {
	auth := AGYAuthConfig{AuthMethod: AGYAuthOAuthPersonal}
	if slot == 0 {
		return prepareAGYDefaultProfile(auth)
	}
	if slot < agyMinSlot || slot > agyMaxSlot {
		return nil, nil, fmt.Errorf("agy account slot %d out of range [%d, %d]", slot, agyMinSlot, agyMaxSlot)
	}

	slotCfg := GetAGYSlotConfig(slot)
	method := AGYAuthMethod(slotCfg.AuthMethod)
	if method == "" {
		method = AGYAuthOAuthPersonal
	}
	auth = AGYAuthConfig{
		AuthMethod:  method,
		APIKey:      slotCfg.APIKey,
		GCPProject:  slotCfg.GCPProject,
		GCPLocation: slotCfg.GCPLocation,
	}

	homeDir, err := agySlotHomeDir(slot)
	if err != nil {
		return nil, nil, err
	}
	geminiHome, err := AGYSlotGeminiDir(slot)
	if err != nil {
		return nil, nil, err
	}
	cliDir, err := AGYSlotCLIDir(slot)
	if err != nil {
		return nil, nil, err
	}
	acpDir, err := AGYSlotACPDir(slot)
	if err != nil {
		return nil, nil, err
	}
	usageHome, err := AGYSlotUsageHome(slot)
	if err != nil {
		return nil, nil, err
	}

	agySlotEnvLocks[slot].Lock()
	defer agySlotEnvLocks[slot].Unlock()

	slotRoot := filepath.Join(AGYSlotsRoot(), fmt.Sprintf("slot-%d", slot))
	xdgConfig := filepath.Join(homeDir, ".config")
	xdgData := filepath.Join(homeDir, ".local", "share")
	xdgCache := filepath.Join(homeDir, ".cache")
	xdgState := filepath.Join(homeDir, ".local", "state")
	cliCache := filepath.Join(cliDir, "cache")
	acpLogDir := filepath.Join(acpDir, "log")

	for _, dir := range []string{homeDir, xdgConfig, xdgData, xdgCache, xdgState, geminiHome, cliDir, cliCache, acpDir, acpLogDir, usageHome} {
		if vErr := verifyNotReparseOrSymlink(dir); vErr != nil {
			return nil, nil, vErr
		}
		if mkErr := os.MkdirAll(dir, 0o700); mkErr != nil {
			return nil, nil, fmt.Errorf("create agy slot %d dir %q: %w", slot, dir, mkErr)
		}
	}

	if hErr := hardenAGYSlotDirPermissions(slotRoot); hErr != nil {
		return nil, nil, hErr
	}

	// Keep the keyring-unavailable marker in antigravity-cli/cache for interactive CLI compatibility.
	if mkErr := ensureAGYKeyringUnavailableMarker(cliCache); mkErr != nil {
		return nil, nil, fmt.Errorf("prepare agy slot %d keyring marker: %w", slot, mkErr)
	}

	// Write antigravity-acp/settings.json only when missing or changed so concurrent reads/cleanups
	// don't observe unnecessary temp-file churn.
	settingsPath := filepath.Join(acpDir, "settings.json")
	desiredSettings := []byte(encodeAGYProfileSettings(auth))
	if existing, rErr := os.ReadFile(settingsPath); rErr != nil || !bytes.Equal(existing, desiredSettings) {
		if err := writePrivateAtomicFile(settingsPath, desiredSettings); err != nil {
			return nil, nil, fmt.Errorf("write agy slot %d settings: %w", slot, err)
		}
	}

	if _, err := ensureAGYCLIFullPermissionsLocked(slotRoot, cliDir, false); err != nil {
		return nil, nil, fmt.Errorf("seed agy slot %d cli permissions: %w", slot, err)
	}
	if _, err := ensureAGYCLIInputConfigLocked(slotRoot, cliDir, false); err != nil {
		return nil, nil, fmt.Errorf("seed agy slot %d cli input config: %w", slot, err)
	}

	// Retire stale antigravity-acp/tmp leftovers off the startup path (mirrors t3code AntigravitySessionFiles.ts).
	retireAntigravityRuntimeTempDirs(filepath.Join(acpDir, "tmp"))

	// Sync token between antigravity-acp and antigravity-cli within this isolated slot
	// so logging in via `agy acp --login` or native `agf agy -N` works seamlessly in both modes.
	syncAGYSlotTokensLocked(acpDir, cliDir)
	syncAGYSlotInstallationIDsLocked(cliDir, acpDir, usageHome)

	// Share user's real ~/.gemini configs/skills, ~/.agents/skills, and ~/.gitconfig safely.
	if userHome := resolveRealAGYUserHome(); userHome != "" && !pathsEquivalent(userHome, homeDir) {
		syncAGYUserConfig(homeDir, geminiHome, userHome)
	}

	browserCmd := buildAGYBrowserSuppressCommand()
	caBundle := resolveAntigravityCABundle(os.Environ())

	profile := &AGYProfile{
		Slot:           slot,
		HomeDir:        homeDir,
		GeminiHome:     geminiHome,
		ACPDir:         acpDir,
		CLIDir:         cliDir,
		UsageHome:      usageHome,
		TokenPath:      filepath.Join(acpDir, "antigravity-oauth-token"),
		SettingsPath:   settingsPath,
		BrowserCommand: browserCmd,
		CABundlePath:   caBundle,
		ProxyURL:       slotCfg.ProxyURL,
		Auth:           auth,
	}

	env := buildAGYProfileEnvironment(profile, os.Environ(), true, slotCfg.ProxyURL)
	return profile, env, nil
}

// PrepareAGYInteractiveEnv prepares an isolated slot profile for interactive terminal usage
// (`agf agy -N`, `agf agy login -N`), preserving the user's real BROWSER variable instead of
// injecting the headless `__agy-browser-helper` suppressor.
func PrepareAGYInteractiveEnv(slot int) (*AGYProfile, []string, error) {
	profile, env, err := PrepareAGYProfile(slot)
	if err != nil {
		return nil, nil, err
	}
	userBrowser := os.Getenv("BROWSER")
	out := make([]string, 0, len(env)+1)
	for _, kv := range env {
		key, _, hasEq := strings.Cut(kv, "=")
		if hasEq && strings.EqualFold(key, "BROWSER") {
			continue
		}
		out = append(out, kv)
	}
	if userBrowser != "" {
		out = append(out, "BROWSER="+userBrowser)
	}
	return profile, out, nil
}

// SyncAGYSlotTokens mirrors the newest OAuth token file between antigravity-acp and
// antigravity-cli within the same isolated slot (1..10).
func SyncAGYSlotTokens(slot int) {
	if slot < agyMinSlot || slot > agyMaxSlot {
		return
	}
	acpDir, err1 := AGYSlotACPDir(slot)
	cliDir, err2 := AGYSlotCLIDir(slot)
	if err1 != nil || err2 != nil {
		return
	}
	agySlotEnvLocks[slot].Lock()
	defer agySlotEnvLocks[slot].Unlock()
	syncAGYSlotTokensLocked(acpDir, cliDir)
}

func syncAGYSlotTokensLocked(acpDir, cliDir string) {
	acpTok := filepath.Join(acpDir, "antigravity-oauth-token")
	cliTok := filepath.Join(cliDir, "antigravity-oauth-token")

	acpInfo, acpErr := os.Lstat(acpTok)
	cliInfo, cliErr := os.Lstat(cliTok)

	acpValid := acpErr == nil && acpInfo.Mode().IsRegular() && acpInfo.Mode()&os.ModeSymlink == 0 && acpInfo.Size() > 2
	cliValid := cliErr == nil && cliInfo.Mode().IsRegular() && cliInfo.Mode()&os.ModeSymlink == 0 && cliInfo.Size() > 2

	switch {
	case acpValid && (!cliValid || acpInfo.ModTime().After(cliInfo.ModTime())):
		if raw, err := os.ReadFile(acpTok); err == nil {
			_ = writePrivateAtomicFile(cliTok, raw)
		}
	case cliValid && (!acpValid || cliInfo.ModTime().After(acpInfo.ModTime())):
		if raw, err := os.ReadFile(cliTok); err == nil {
			_ = writePrivateAtomicFile(acpTok, raw)
		}
	}
}

const agyMaxInstallationIDBytes = 128

func readValidAGYInstallationID(path string) (string, bool) {
	if strings.TrimSpace(path) == "" {
		return "", false
	}
	if err := verifyNotReparseOrSymlink(path); err != nil {
		return "", false
	}
	info, err := os.Lstat(path)
	if err != nil || !info.Mode().IsRegular() || info.Mode()&os.ModeSymlink != 0 {
		return "", false
	}
	if info.Size() == 0 || info.Size() > 4096 {
		return "", false
	}
	raw, err := os.ReadFile(path)
	if err != nil {
		return "", false
	}
	id := strings.TrimSpace(string(raw))
	if id == "" || len(id) > agyMaxInstallationIDBytes || strings.ContainsAny(id, "\r\n\x00") {
		return "", false
	}
	return id, true
}

func writeAGYInstallationIDIfNeeded(dstPath, canonicalID string) error {
	if strings.TrimSpace(dstPath) == "" || canonicalID == "" {
		return nil
	}
	if err := verifyNotReparseOrSymlink(dstPath); err != nil {
		return err
	}
	if existingID, ok := readValidAGYInstallationID(dstPath); ok && existingID == canonicalID {
		return nil
	}
	return writePrivateAtomicFile(dstPath, []byte(canonicalID))
}

// syncAGYInstallationIDFile mirrors a validated installation_id from srcPath to dstPath
// when dstPath is missing or differs, rejecting symlinks and reparse points.
func syncAGYInstallationIDFile(srcPath, dstPath string) error {
	if strings.TrimSpace(srcPath) == "" || strings.TrimSpace(dstPath) == "" {
		return nil
	}
	if pathsEquivalent(srcPath, dstPath) {
		return nil
	}
	canonicalID, ok := readValidAGYInstallationID(srcPath)
	if !ok {
		return nil
	}
	return writeAGYInstallationIDIfNeeded(dstPath, canonicalID)
}

// syncAGYSlotInstallationIDsLocked unifies installation_id across cliDir, acpDir, and usageHome
// using canonical priority order: cliDir -> acpDir -> usageHome/.gemini/antigravity-cli.
func syncAGYSlotInstallationIDsLocked(cliDir, acpDir, usageHome string) {
	var paths []string
	if strings.TrimSpace(cliDir) != "" {
		paths = append(paths, filepath.Join(cliDir, "installation_id"))
	}
	if strings.TrimSpace(acpDir) != "" {
		paths = append(paths, filepath.Join(acpDir, "installation_id"))
	}
	if strings.TrimSpace(usageHome) != "" {
		paths = append(paths, filepath.Join(usageHome, ".gemini", "antigravity-cli", "installation_id"))
	}

	var canonicalID string
	for _, p := range paths {
		if id, ok := readValidAGYInstallationID(p); ok {
			canonicalID = id
			break
		}
	}
	if canonicalID == "" {
		return
	}
	for _, p := range paths {
		_ = writeAGYInstallationIDIfNeeded(p, canonicalID)
	}
}

func prepareAGYDefaultProfile(auth AGYAuthConfig) (*AGYProfile, []string, error) {
	homeDir := agyDefaultUserHome()
	if homeDir == "" {
		return nil, nil, errors.New("unable to resolve default user home directory for agy slot 0")
	}
	geminiHome := filepath.Join(homeDir, ".gemini")
	acpDir := filepath.Join(geminiHome, AntigravityAppDataDirName)
	cliDir := filepath.Join(geminiHome, "antigravity-cli")
	usageHome := filepath.Join(homeDir, ".cache", "agent-fleet", "agy-slot-0-usage-home")

	overrideHome := strings.TrimSpace(os.Getenv("AGF_AGY_DEFAULT_HOME")) != ""
	browserCmd := buildAGYBrowserSuppressCommand()
	caBundle := resolveAntigravityCABundle(os.Environ())

	profile := &AGYProfile{
		Slot:           0,
		HomeDir:        homeDir,
		GeminiHome:     geminiHome,
		ACPDir:         acpDir,
		CLIDir:         cliDir,
		UsageHome:      usageHome,
		TokenPath:      filepath.Join(acpDir, "antigravity-oauth-token"),
		SettingsPath:   filepath.Join(acpDir, "settings.json"),
		BrowserCommand: browserCmd,
		CABundlePath:   caBundle,
		Auth:           auth,
	}

	env := buildAGYProfileEnvironment(profile, os.Environ(), overrideHome, "")
	return profile, env, nil
}

// buildAGYProfileEnvironment constructs a clean environment matching t3code's antigravityEnvironment().
// When isolateHome is true (slots 1..10), file-based token storage is enforced via
// AGY_CLI_FORCE_FILE_TOKEN_STORAGE=1 + isolated HOME/USERPROFILE/GEMINI_HOME/XDG_* +
// antigravity-keyring-unavailable. Fake SSH_CONNECTION MUST NOT be injected because agy's
// terminal_info_manager treats it as ssh=true, disabling local clipboard image & file paste
// (Cmd+V/Ctrl+V/Alt+V), whereas genuine parent SSH_CONNECTION is preserved untouched.
func buildAGYProfileEnvironment(profile *AGYProfile, baseEnv []string, isolateHome bool, proxyURL string) []string {
	var hasSSLCertFile, hasSSLCertDir bool

	proxyURL = strings.TrimSpace(proxyURL)
	env := make([]string, 0, len(baseEnv)+20)
	for _, kv := range baseEnv {
		key, val, hasEq := strings.Cut(kv, "=")
		if !hasEq {
			continue
		}
		upper := strings.ToUpper(key)
		if upper == "SSH_CONNECTION" && strings.TrimSpace(val) == "" {
			continue
		}
		if upper == "SSL_CERT_FILE" {
			hasSSLCertFile = true
		}
		if upper == "SSL_CERT_DIR" {
			hasSSLCertDir = true
		}
		if _, drop := agyRemovedEnvKeys[upper]; drop {
			continue
		}
		if proxyURL != "" && isProxyEnvKey(upper) {
			continue
		}
		if strings.HasPrefix(upper, "GOOGLE_") ||
			strings.HasPrefix(upper, "GEMINI_") ||
			strings.HasPrefix(upper, "ANTIGRAVITY_") {
			continue
		}
		if isolateHome {
			switch upper {
			case "HOME", "USERPROFILE", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME":
				continue
			}
		}
		env = append(env, kv)
	}

	if profile.Auth.AuthMethod == AGYAuthGeminiAPIKey && profile.Auth.APIKey != "" {
		env = append(env, "GEMINI_API_KEY="+profile.Auth.APIKey)
	} else if profile.Auth.AuthMethod == AGYAuthAgentPlatform && profile.Auth.APIKey != "" {
		env = append(env, "GOOGLE_API_KEY="+profile.Auth.APIKey)
	}

	if profile.CABundlePath != "" && !hasSSLCertFile && !hasSSLCertDir {
		env = append(env, "SSL_CERT_FILE="+profile.CABundlePath)
	}

	if isolateHome {
		env = append(env,
			"HOME="+profile.HomeDir,
			"USERPROFILE="+profile.HomeDir,
			"XDG_CONFIG_HOME="+filepath.Join(profile.HomeDir, ".config"),
			"XDG_DATA_HOME="+filepath.Join(profile.HomeDir, ".local", "share"),
			"XDG_CACHE_HOME="+filepath.Join(profile.HomeDir, ".cache"),
			"XDG_STATE_HOME="+filepath.Join(profile.HomeDir, ".local", "state"),
		)
		if profile.Slot > 0 {
			// File-based token storage is enforced via AGY_CLI_FORCE_FILE_TOKEN_STORAGE=1 + isolated
			// HOME/GEMINI_HOME/XDG_* + antigravity-keyring-unavailable; fake SSH_CONNECTION MUST NOT be
			// injected because agy's terminal_info_manager treats it as ssh=true and breaks local paste.
			env = append(env,
				"AGY_ACP_FORCE_FILE_STORAGE=1",
				"AGY_CLI_FORCE_FILE_TOKEN_STORAGE=1",
			)
		}
	}

	if proxyURL != "" {
		env = appendProxyEnvVars(env, proxyURL)
	}

	env = append(env,
		"GEMINI_HOME="+profile.GeminiHome,
		"AGY_CLI_DISABLE_AUTO_UPDATE=true",
		"PYTHONUNBUFFERED=1",
	)
	if profile.BrowserCommand != "" {
		env = append(env, "BROWSER="+profile.BrowserCommand)
	}
	return env
}

// buildAGYUsageEnvironment mirrors t3code's antigravityUsageEnvironment().
// `agy usage` ignores GEMINI_HOME and reads under $HOME/.gemini/antigravity-cli/antigravity-oauth-token.
func buildAGYUsageEnvironment(baseEnv []string, usageHome string, forceFileStorage bool, caBundle string, proxyURL string) []string {
	var hasSSLCertFile, hasSSLCertDir bool

	proxyURL = strings.TrimSpace(proxyURL)
	env := make([]string, 0, len(baseEnv)+14)
	for _, kv := range baseEnv {
		key, val, hasEq := strings.Cut(kv, "=")
		if !hasEq {
			continue
		}
		upper := strings.ToUpper(key)
		if upper == "SSH_CONNECTION" && strings.TrimSpace(val) == "" {
			continue
		}
		if upper == "SSL_CERT_FILE" {
			hasSSLCertFile = true
		}
		if upper == "SSL_CERT_DIR" {
			hasSSLCertDir = true
		}
		if _, drop := agyRemovedEnvKeys[upper]; drop {
			continue
		}
		if proxyURL != "" && isProxyEnvKey(upper) {
			continue
		}
		if strings.HasPrefix(upper, "GOOGLE_") ||
			strings.HasPrefix(upper, "GEMINI_") ||
			strings.HasPrefix(upper, "ANTIGRAVITY_") {
			continue
		}
		switch upper {
		case "TERM":
			continue
		case "HOME", "USERPROFILE":
			if usageHome != "" {
				continue
			}
		}
		env = append(env, kv)
	}

	if caBundle != "" && !hasSSLCertFile && !hasSSLCertDir {
		env = append(env, "SSL_CERT_FILE="+caBundle)
	}
	if usageHome != "" {
		env = append(env, "HOME="+usageHome, "USERPROFILE="+usageHome)
	}
	if forceFileStorage {
		env = append(env,
			"AGY_ACP_FORCE_FILE_STORAGE=1",
			"AGY_CLI_FORCE_FILE_TOKEN_STORAGE=1",
		)
	}
	if proxyURL != "" {
		env = appendProxyEnvVars(env, proxyURL)
	}
	env = append(env,
		"AGY_CLI_DISABLE_AUTO_UPDATE=true",
		"TERM=dumb",
	)
	return env
}

func isProxyEnvKey(upperKey string) bool {
	return upperKey == "HTTP_PROXY" || upperKey == "HTTPS_PROXY" || upperKey == "ALL_PROXY"
}

func appendProxyEnvVars(env []string, proxyURL string) []string {
	return append(env,
		"HTTP_PROXY="+proxyURL,
		"HTTPS_PROXY="+proxyURL,
		"ALL_PROXY="+proxyURL,
		"http_proxy="+proxyURL,
		"https_proxy="+proxyURL,
		"all_proxy="+proxyURL,
	)
}

// BuildAGYACPSpawnArgs builds the canonical t3code spawn args:
// `acp --gemini-dir <geminiHome> --app-data-dir antigravity-acp [--log-file <logFile>]`.
func BuildAGYACPSpawnArgs(geminiHome, logFile string) []string {
	args := []string{
		"acp",
		"--gemini-dir", geminiHome,
		"--app-data-dir", AntigravityAppDataDirName,
	}
	if strings.TrimSpace(logFile) != "" {
		args = append(args, "--log-file", logFile)
	}
	return args
}

// stripDisplayVars removes DISPLAY and WAYLAND_DISPLAY so `agy acp --login` prints
// the Google OAuth URL without attempting to open a browser on the host machine.
func stripDisplayVars(env []string) []string {
	out := make([]string, 0, len(env))
	for _, kv := range env {
		key, _, hasEq := strings.Cut(kv, "=")
		if !hasEq {
			continue
		}
		upper := strings.ToUpper(key)
		if upper == "DISPLAY" || upper == "WAYLAND_DISPLAY" {
			continue
		}
		out = append(out, kv)
	}
	return out
}

func encodeAGYProfileSettings(auth AGYAuthConfig) string {
	type gcpCfg struct {
		Project  string `json:"project,omitempty"`
		Location string `json:"location,omitempty"`
	}
	type settingsDoc struct {
		Auth struct {
			Type string `json:"type"`
		} `json:"auth"`
		GCP *gcpCfg `json:"gcp,omitempty"`
	}
	var doc settingsDoc
	method := auth.AuthMethod
	if method == "" {
		method = AGYAuthOAuthPersonal
	}
	doc.Auth.Type = string(method)
	if auth.GCPProject != "" || auth.GCPLocation != "" {
		doc.GCP = &gcpCfg{Project: auth.GCPProject, Location: auth.GCPLocation}
	}
	raw, _ := json.Marshal(doc)
	return string(raw) + "\n"
}

func resolveAntigravityCABundle(baseEnv []string) string {
	if runtime.GOOS != "linux" {
		return ""
	}
	var nixCert string
	for _, kv := range baseEnv {
		if k, v, ok := strings.Cut(kv, "="); ok && k == "NIX_SSL_CERT_FILE" {
			nixCert = strings.TrimSpace(v)
		}
	}
	candidates := []string{
		nixCert,
		"/etc/ssl/certs/ca-bundle.crt",
		"/etc/ssl/certs/ca-certificates.crt",
		"/etc/pki/tls/certs/ca-bundle.crt",
		"/etc/ssl/cert.pem",
	}
	for _, c := range candidates {
		if c != "" && filepath.IsAbs(c) {
			if info, err := os.Stat(c); err == nil && !info.IsDir() {
				return c
			}
		}
	}
	return ""
}

func quoteBrowserArg(v string) string {
	return "'" + strings.ReplaceAll(v, "'", `'"'"'`) + "'"
}

// buildAGYBrowserSuppressCommand constructs a BROWSER command pointing back to agf's own
// built-in `__agy-browser-helper` subcommand (zero Node.js dependency).
// If the current executable path is unsuitable (e.g., contains PATH list separator or is a go test binary),
// returns "" so tests aren't disrupted and non-CLI processes fail safe.
func buildAGYBrowserSuppressCommand() string {
	if isRunningInGoTest() {
		return ""
	}
	exe, err := os.Executable()
	if err != nil {
		return ""
	}
	return buildAGYBrowserSuppressCommandFor(exe)
}

func buildAGYBrowserSuppressCommandFor(exe string) string {
	exe = strings.TrimSpace(exe)
	if exe == "" || isGoTestBinaryPath(exe) {
		return ""
	}
	helperExe := exe
	if runtime.GOOS == "windows" {
		helperExe = strings.ReplaceAll(helperExe, "\\", "/")
	}
	if strings.ContainsAny(helperExe, "\r\n\x00") || strings.Contains(helperExe, "%s") {
		return ""
	}
	sep := ":"
	if runtime.GOOS == "windows" {
		sep = ";"
	}
	cmd := strings.Join([]string{
		quoteBrowserArg(helperExe),
		quoteBrowserArg("__agy-browser-helper"),
		quoteBrowserArg("%s"),
	}, " ")
	if strings.Contains(cmd, sep) {
		return ""
	}
	return cmd
}

func resolveRealAGYUserHome() string {
	return resolveRealAGYUserHomeWith(
		os.Getenv("AGF_AGY_USER_HOME"),
		inTestHelperEnvironment() || isRunningInGoTest(),
		os.UserHomeDir,
	)
}

func resolveRealAGYUserHomeWith(envHome string, skipHostHome bool, userHomeFn func() (string, error)) string {
	if v := strings.TrimSpace(envHome); v != "" {
		return filepath.Clean(v)
	}
	// Never bleed the host developer's real ~/.gemini into isolated unit test temp slots.
	if skipHostHome || userHomeFn == nil {
		return ""
	}
	home, err := userHomeFn()
	if err != nil || strings.TrimSpace(home) == "" {
		return ""
	}
	return filepath.Clean(home)
}

func pathsEquivalent(a, b string) bool {
	ca, cb := filepath.Clean(a), filepath.Clean(b)
	if runtime.GOOS == "windows" {
		return strings.EqualFold(ca, cb)
	}
	return ca == cb
}

type agyManifestPathRef struct {
	Path string `json:"path"`
}

type agySkillsManifestDoc struct {
	Inherits []agyManifestPathRef `json:"inherits,omitempty"`
	Entries  []agyManifestPathRef `json:"entries,omitempty"`
}

// syncAGYUserConfig mirrors t3code's linkAntigravityUserConfig + copyAntigravityUserConfigFiles:
// shares global ~/.gemini skills, AGENTS.md, GEMINI.md, config/skills.json, config/mcp_config.json,
// ~/.agents/skills, and ~/.gitconfig into isolated profile directories without overwriting profile-owned edits.
func syncAGYUserConfig(profileHomeDir, profileGeminiDir, userHome string) {
	userGemini := filepath.Join(userHome, ".gemini")
	geminiInfo, geminiErr := os.Stat(userGemini)
	hasUserGemini := geminiErr == nil && geminiInfo.IsDir()

	manifestPath := filepath.Join(profileGeminiDir, agyRuleCopiesManifest)
	copies := make(map[string]string)
	if raw, err := os.ReadFile(manifestPath); err == nil {
		_ = json.Unmarshal(raw, &copies)
	}

	changed := false
	if runtime.GOOS != "windows" {
		if hasUserGemini {
			skillDirs := [][]string{
				{"config", "skills"},
				{"antigravity-cli", "skills"},
			}
			for _, segs := range skillDirs {
				link := filepath.Join(append([]string{profileGeminiDir}, segs...)...)
				target := filepath.Join(append([]string{userGemini}, segs...)...)
				linkAGYUserPath(link, target, true)
			}
			for _, segs := range agyUserConfigFiles {
				link := filepath.Join(append([]string{profileGeminiDir}, segs...)...)
				target := filepath.Join(append([]string{userGemini}, segs...)...)
				linkAGYUserPath(link, target, false)
			}
		}
		linkAGYUserPath(
			filepath.Join(profileHomeDir, ".agents", "skills"),
			filepath.Join(userHome, ".agents", "skills"),
			true,
		)
	} else {
		// On Windows, copy regular files with a manifest (avoids requiring Developer Mode/elevation
		// and keeps verifyNotReparseOrSymlink clean under agy-slots).
		for _, segs := range agyUserConfigFiles {
			key := strings.Join(segs, "/")
			if key == "config/skills.json" {
				continue
			}
			dest := filepath.Join(append([]string{profileGeminiDir}, segs...)...)
			src := filepath.Join(append([]string{userGemini}, segs...)...)
			var desired []byte
			var hasDesired bool
			if hasUserGemini {
				if raw, ok := readAGYRegularNonEmptyFile(src); ok {
					desired = raw
					hasDesired = true
				}
			}
			if syncManagedAGYRegularFile(copies, key, dest, desired, hasDesired) {
				changed = true
			}
		}

		skillsDesired, hasSkills := buildAGYWindowsSkillsManifest(userHome, userGemini)
		if syncManagedAGYRegularFile(
			copies,
			"config/skills.json",
			filepath.Join(profileGeminiDir, "config", "skills.json"),
			skillsDesired,
			hasSkills,
		) {
			changed = true
		}
	}

	gitDesired, hasGit := buildAGYGitConfigInclude(userHome)
	if syncManagedAGYRegularFile(
		copies,
		".gitconfig",
		filepath.Join(profileHomeDir, ".gitconfig"),
		gitDesired,
		hasGit,
	) {
		changed = true
	}

	if changed {
		if raw, err := json.Marshal(copies); err == nil {
			_ = writePrivateAtomicFile(manifestPath, raw)
		}
	}
}

func linkAGYUserPath(link, target string, isDir bool) {
	tInfo, err := os.Stat(target)
	if err != nil || tInfo.IsDir() != isDir {
		if lInfo, lErr := os.Lstat(link); lErr == nil && lInfo.Mode()&os.ModeSymlink != 0 {
			_ = os.Remove(link)
		}
		return
	}
	if existing, rErr := os.Readlink(link); rErr == nil {
		resolved := existing
		if !filepath.IsAbs(resolved) {
			resolved = filepath.Clean(filepath.Join(filepath.Dir(link), existing))
		}
		if resolved == filepath.Clean(target) {
			return
		}
		_ = os.Remove(link)
	} else if lInfo, lErr := os.Lstat(link); lErr == nil {
		// Remove empty placeholder files/dirs created by agy (e.g., 0-byte mcp_config.json).
		if (!lInfo.IsDir() && lInfo.Size() == 0) || lInfo.IsDir() {
			if os.Remove(link) != nil {
				return
			}
		} else {
			return
		}
	}
	if err := os.MkdirAll(filepath.Dir(link), 0o700); err != nil {
		return
	}
	_ = os.Symlink(target, link)
}

func readAGYRegularNonEmptyFile(path string) ([]byte, bool) {
	info, err := os.Stat(path)
	if err != nil || info.IsDir() || info.Size() == 0 {
		return nil, false
	}
	raw, err := os.ReadFile(path)
	if err != nil || len(raw) == 0 {
		return nil, false
	}
	return raw, true
}

func syncManagedAGYRegularFile(copies map[string]string, key, dest string, desired []byte, hasDesired bool) bool {
	if err := verifyNotReparseOrSymlink(dest); err != nil {
		return false
	}

	curBytes, curErr := os.ReadFile(dest)
	hasCur := curErr == nil
	prevHash, tracked := copies[key]

	if hasCur && len(curBytes) > 0 {
		curHash := sha256Hex(curBytes)
		if !tracked || (prevHash != curHash && prevHash != string(curBytes)) {
			// Profile owns/edited this file; leave it untouched.
			if tracked {
				delete(copies, key)
				return true
			}
			return false
		}
	}

	if !hasDesired {
		if tracked {
			_ = os.Remove(dest)
			delete(copies, key)
			return true
		}
		return false
	}

	desiredHash := sha256Hex(desired)
	if hasCur && bytes.Equal(curBytes, desired) && tracked && prevHash == desiredHash {
		return false
	}
	if err := writePrivateAtomicFile(dest, desired); err != nil {
		return false
	}
	copies[key] = desiredHash
	return true
}

func buildAGYWindowsSkillsManifest(userHome, userGemini string) ([]byte, bool) {
	candidates := []string{
		filepath.Join(userGemini, "config", "skills"),
		filepath.Join(userGemini, "antigravity-cli", "skills"),
		filepath.Join(userHome, ".agents", "skills"),
	}
	var skillDirs []string
	seen := make(map[string]bool, len(candidates))
	for _, dir := range candidates {
		clean := filepath.Clean(dir)
		key := strings.ToLower(clean)
		if seen[key] {
			continue
		}
		if info, err := os.Stat(clean); err == nil && info.IsDir() {
			seen[key] = true
			skillDirs = append(skillDirs, clean)
		}
	}

	srcSkills := filepath.Clean(filepath.Join(userGemini, "config", "skills.json"))
	srcRaw, hasSrcSkills := readAGYRegularNonEmptyFile(srcSkills)
	if hasSrcSkills && len(bytes.TrimSpace(srcRaw)) == 0 {
		hasSrcSkills = false
	}

	if len(skillDirs) == 0 {
		if hasSrcSkills {
			return srcRaw, true
		}
		return nil, false
	}

	doc := agySkillsManifestDoc{
		Entries: make([]agyManifestPathRef, 0, len(skillDirs)),
	}
	if hasSrcSkills {
		doc.Inherits = []agyManifestPathRef{{Path: srcSkills}}
	}
	for _, dir := range skillDirs {
		doc.Entries = append(doc.Entries, agyManifestPathRef{Path: dir})
	}
	encoded, err := json.MarshalIndent(doc, "", "  ")
	if err != nil {
		return nil, false
	}
	return append(encoded, '\n'), true
}

func buildAGYGitConfigInclude(userHome string) ([]byte, bool) {
	srcGit := filepath.Clean(filepath.Join(userHome, ".gitconfig"))
	if _, ok := readAGYRegularNonEmptyFile(srcGit); !ok {
		return nil, false
	}
	slashPath := filepath.ToSlash(srcGit)
	if strings.ContainsAny(slashPath, "\r\n\x00") {
		return nil, false
	}
	content := "[include]\n\tpath = " + formatGitConfigPathValue(slashPath) + "\n"
	return []byte(content), true
}

func formatGitConfigPathValue(slashPath string) string {
	if strings.ContainsAny(slashPath, "\"\\;# \t") {
		escaped := strings.ReplaceAll(slashPath, `\`, `\\`)
		escaped = strings.ReplaceAll(escaped, `"`, `\"`)
		return `"` + escaped + `"`
	}
	return slashPath
}

func sha256Hex(data []byte) string {
	sum := sha256.Sum256(data)
	return hex.EncodeToString(sum[:])
}

// ParseAntigravityAuthorizationURL mirrors t3code's parseAntigravityAuthorizationUrl().
// kind must be "loopback" or "code" (or "" to auto-detect either).
func ParseAntigravityAuthorizationURL(rawURL string, kind string) (AGYAuthorizationURL, error) {
	invalid := errors.New("Antigravity returned an invalid Google sign-in URL")
	if len(rawURL) == 0 || len(rawURL) > agyMaxAuthURLLength {
		return AGYAuthorizationURL{}, invalid
	}
	for _, r := range rawURL {
		if r == ' ' || r == '\t' || r == '\r' || r == '\n' {
			return AGYAuthorizationURL{}, invalid
		}
	}
	parsed, err := url.Parse(rawURL)
	if err != nil {
		return AGYAuthorizationURL{}, invalid
	}
	if parsed.Scheme != "https" || parsed.Host != "accounts.google.com" || parsed.User != nil || parsed.Fragment != "" {
		return AGYAuthorizationURL{}, invalid
	}

	resolvedKind := kind
	if resolvedKind == "" {
		switch parsed.Path {
		case "/o/oauth2/auth":
			resolvedKind = "code"
		case "/o/oauth2/v2/auth":
			resolvedKind = "loopback"
		default:
			return AGYAuthorizationURL{}, invalid
		}
	}

	expectedPath := "/o/oauth2/v2/auth"
	if resolvedKind == "code" {
		expectedPath = "/o/oauth2/auth"
	}
	if parsed.Path != expectedPath {
		return AGYAuthorizationURL{}, invalid
	}

	q := parsed.Query()
	states := q["state"]
	redirects := q["redirect_uri"]
	respTypes := q["response_type"]
	if len(states) != 1 || len(redirects) != 1 || len(respTypes) != 1 {
		return AGYAuthorizationURL{}, invalid
	}
	state := states[0]
	redirectURI := redirects[0]
	if respTypes[0] != "code" || state == "" || len(state) > 512 || strings.ContainsAny(state, " \t\r\n") {
		return AGYAuthorizationURL{}, invalid
	}

	if resolvedKind == "code" {
		if redirectURI != AntigravityCodeRedirectURI {
			return AGYAuthorizationURL{}, invalid
		}
		return AGYAuthorizationURL{
			AuthorizationURL: rawURL,
			RedirectURI:      redirectURI,
			State:            state,
			Kind:             "code",
		}, nil
	}

	if !agyLoopbackRedirectRE.MatchString(redirectURI) {
		return AGYAuthorizationURL{}, invalid
	}
	redirParsed, err := url.Parse(redirectURI)
	if err != nil {
		return AGYAuthorizationURL{}, invalid
	}
	port, err := strconv.Atoi(redirParsed.Port())
	if err != nil || port < 1024 || port > 65535 {
		return AGYAuthorizationURL{}, invalid
	}
	return AGYAuthorizationURL{
		AuthorizationURL: rawURL,
		RedirectURI:      redirectURI,
		State:            state,
		Kind:             "loopback",
	}, nil
}

// ValidateAntigravityLoginResponse mirrors t3code's antigravityLoginResponse():
// accepts either the raw code displayed on antigravity.google/oauth-callback OR
// that full callback URL matching the pending sign-in's redirect_uri and state.
func ValidateAntigravityLoginResponse(pending AGYAuthorizationURL, response string) (string, bool) {
	value := strings.TrimSpace(response)
	if value == "" {
		return "", false
	}
	if len(value) <= 2048 && agyLoginCodeRE.MatchString(value) {
		return value, true
	}
	if len(value) > agyMaxAuthURLLength || strings.ContainsAny(value, " \t\r\n") {
		return "", false
	}
	parsed, err := url.Parse(value)
	if err != nil || parsed.User != nil {
		return "", false
	}
	originPath := parsed.Scheme + "://" + parsed.Host + parsed.Path
	if originPath != pending.RedirectURI {
		return "", false
	}
	q := parsed.Query()
	if len(q["state"]) != 1 || q["state"][0] != pending.State {
		return "", false
	}
	if len(q["code"]) != 1 || strings.TrimSpace(q["code"][0]) == "" {
		return "", false
	}
	return value, true
}

// retireAntigravityRuntimeTempDirs mirrors t3code's AntigravitySessionFiles.ts:
// moves stale per-launch runtime temp directories aside and removes older retired
// folders before returning. Keeping cleanup synchronous prevents a short-lived
// daemon/test process from retaining handles or recreating files after its
// profile root has been removed.
func retireAntigravityRuntimeTempDirs(tempDir string) {
	if strings.TrimSpace(tempDir) == "" {
		return
	}
	parent := filepath.Dir(tempDir)
	prefix := filepath.Base(tempDir) + ".old-"
	if info, err := os.Lstat(tempDir); err == nil && info.IsDir() && info.Mode()&os.ModeSymlink == 0 {
		if retired, mkErr := os.MkdirTemp(parent, prefix); mkErr == nil {
			if rErr := os.Rename(tempDir, filepath.Join(retired, "runtime")); rErr != nil {
				_ = os.RemoveAll(retired)
				_ = os.RemoveAll(tempDir)
			}
		}
	}
	entries, err := os.ReadDir(parent)
	if err != nil {
		return
	}
	var stale []string
	for _, entry := range entries {
		if strings.HasPrefix(entry.Name(), prefix) {
			stale = append(stale, filepath.Join(parent, entry.Name()))
		}
	}
	if len(stale) > 0 {
		for _, d := range stale {
			_ = os.RemoveAll(d)
		}
	}
}

// removeAntigravitySessionFiles mirrors t3code's AntigravitySessionFiles.ts:
// removes temporary disposable session files (conversations/<id>.db*, brain/<id>, annotations/<id>.pbtxt)
// only when sessionID is a valid UUID.
func removeAntigravitySessionFiles(geminiHome, sessionID string) {
	if !agyUUIDPattern.MatchString(strings.TrimSpace(sessionID)) || strings.TrimSpace(geminiHome) == "" {
		return
	}
	acpDir := filepath.Join(geminiHome, AntigravityAppDataDirName)
	base := filepath.Join(acpDir, "conversations", sessionID)
	for _, suffix := range []string{".db", ".db-wal", ".db-shm", ".db-journal", ".meta"} {
		_ = os.Remove(base + suffix)
	}
	_ = os.RemoveAll(filepath.Join(acpDir, "brain", sessionID))
	_ = os.Remove(filepath.Join(acpDir, "annotations", sessionID+".pbtxt"))
}

func ensureAGYKeyringUnavailableMarker(cliCache string) error {
	if strings.TrimSpace(cliCache) == "" {
		return nil
	}
	if err := verifyNotReparseOrSymlink(cliCache); err != nil {
		return err
	}
	if err := os.MkdirAll(cliCache, 0o700); err != nil {
		return fmt.Errorf("create keyring cache dir %q: %w", cliCache, err)
	}
	keyringMarker := filepath.Join(cliCache, "antigravity-keyring-unavailable")
	if err := verifyNotReparseOrSymlink(keyringMarker); err != nil {
		return err
	}
	now := time.Now()
	if info, statErr := os.Stat(keyringMarker); statErr != nil || info.ModTime().Before(now.Add(365*24*time.Hour)) {
		if wErr := os.WriteFile(keyringMarker, []byte{}, 0o600); wErr != nil {
			return fmt.Errorf("create keyring marker %q: %w", keyringMarker, wErr)
		}
		future := now.Add(10 * 365 * 24 * time.Hour)
		if chErr := os.Chtimes(keyringMarker, future, future); chErr != nil {
			return fmt.Errorf("set keyring marker mtime %q: %w", keyringMarker, chErr)
		}
	}
	return nil
}

// findAGYTokenFile locates the active OAuth token file for a slot across
// antigravity-acp and antigravity-cli, picking the regular file with the
// strictly newest ModTime() (and breaking exact ties by CLI > ACP > acp_token.json).
func findAGYTokenFile(geminiHome string) string {
	candidates := []string{
		filepath.Join(geminiHome, "antigravity-cli", "antigravity-oauth-token"),
		filepath.Join(geminiHome, AntigravityAppDataDirName, "antigravity-oauth-token"),
		filepath.Join(geminiHome, AntigravityAppDataDirName, "acp_token.json"),
	}
	var bestPath string
	var bestModTime time.Time
	for _, p := range candidates {
		info, err := os.Lstat(p)
		if err != nil {
			continue
		}
		if info.IsDir() || info.Mode()&os.ModeSymlink != 0 || !info.Mode().IsRegular() || info.Size() <= 2 {
			continue
		}
		if bestPath == "" || info.ModTime().After(bestModTime) {
			bestPath = p
			bestModTime = info.ModTime()
		}
	}
	return bestPath
}

// AGYSlotPermissionsStatus summarizes the antigravity-cli settings.json and keybindings.json state for an AGY slot.
type AGYSlotPermissionsStatus struct {
	Slot                    int      `json:"slot"`
	SettingsPath            string   `json:"settings_path"`
	Exists                  bool     `json:"exists"`
	AgentMode               string   `json:"agent_mode,omitempty"`
	ToolPermission          string   `json:"tool_permission,omitempty"`
	ArtifactReviewPolicy    string   `json:"artifact_review_policy,omitempty"`
	AllowNonWorkspaceAccess bool     `json:"allow_non_workspace_access"`
	EnableTerminalSandbox   *bool    `json:"enable_terminal_sandbox,omitempty"`
	AltScreenMode           string   `json:"alt_screen_mode,omitempty"`
	EditorMode              string   `json:"editor_mode,omitempty"`
	AllowRules              []string `json:"allow_rules,omitempty"`
	FullPermissions         bool     `json:"full_permissions"`
	InputConfigured         bool     `json:"input_configured"`
}

func stringSliceContainsFold(items []string, target string) bool {
	for _, item := range items {
		if strings.EqualFold(strings.TrimSpace(item), target) {
			return true
		}
	}
	return false
}

func loadAGYJSONObjectLocked(path string, force bool) (doc map[string]any, raw []byte, existed bool, ok bool, err error) {
	raw, readErr := os.ReadFile(path)
	switch {
	case errors.Is(readErr, os.ErrNotExist):
		return map[string]any{}, nil, false, true, nil
	case readErr != nil:
		return nil, nil, false, false, readErr
	case len(bytes.TrimSpace(raw)) == 0:
		return map[string]any{}, raw, true, true, nil
	default:
		if uErr := json.Unmarshal(raw, &doc); uErr != nil || doc == nil {
			if !force {
				return nil, raw, true, false, nil
			}
			if uErr != nil {
				return nil, raw, true, false, fmt.Errorf("parse %s: %w", path, uErr)
			}
			return nil, raw, true, false, fmt.Errorf("parse %s: expected JSON object", path)
		}
		return doc, raw, true, true, nil
	}
}

func extractAGYStringSlice(raw any) []string {
	switch v := raw.(type) {
	case []string:
		out := make([]string, 0, len(v))
		for _, item := range v {
			if strings.TrimSpace(item) != "" {
				out = append(out, item)
			}
		}
		return out
	case []any:
		out := make([]string, 0, len(v))
		for _, item := range v {
			if s, ok := item.(string); ok && strings.TrimSpace(s) != "" {
				out = append(out, s)
			}
		}
		return out
	default:
		return nil
	}
}

func hasAllAGYAllowRules(rules []string) bool {
	present := make(map[string]bool, len(rules))
	for _, r := range rules {
		present[r] = true
	}
	for _, req := range agyFullPermissionAllowRules {
		if !present[req] {
			return false
		}
	}
	return true
}

func ensureAGYCLIFullPermissionsLocked(slotRoot, cliDir string, force bool) (bool, error) {
	settingsPath := filepath.Join(cliDir, "settings.json")
	if err := verifyNotReparseOrSymlink(settingsPath); err != nil {
		return false, err
	}
	var markerPath string
	if slotRoot != "" {
		markerPath = filepath.Join(slotRoot, agyPermissionsSeedMarker)
		if err := verifyNotReparseOrSymlink(markerPath); err != nil {
			return false, err
		}
		if !force {
			mBytes, mErr := os.ReadFile(markerPath)
			sInfo, sErr := os.Stat(settingsPath)
			if mErr == nil && bytes.Equal(mBytes, []byte(agyPermissionsSeedVer)) && sErr == nil && !sInfo.IsDir() && sInfo.Size() > 0 {
				return false, nil
			}
		}
	}

	doc, existingBytes, existed, ok, err := loadAGYJSONObjectLocked(settingsPath, force)
	if err != nil {
		return false, err
	}
	if !ok {
		return false, nil
	}

	setStringIfMissingOrForce := func(key, value string, unconditional bool) {
		if unconditional {
			doc[key] = value
			return
		}
		if s, ok := doc[key].(string); !ok || strings.TrimSpace(s) == "" {
			doc[key] = value
		}
	}

	setStringIfMissingOrForce("$schema", agySettingsSchemaURL, false)
	setStringIfMissingOrForce("agentMode", "accept-edits", force)
	setStringIfMissingOrForce("artifactReviewPolicy", "always-proceed", force)
	setStringIfMissingOrForce("toolPermission", "always-proceed", force)

	if force {
		doc["allowNonWorkspaceAccess"] = true
	} else if rawVal, exists := doc["allowNonWorkspaceAccess"]; !exists || rawVal == nil {
		doc["allowNonWorkspaceAccess"] = true
	}

	if force {
		doc["enableTerminalSandbox"] = false
	} else if rawVal, exists := doc["enableTerminalSandbox"]; !exists || rawVal == nil {
		doc["enableTerminalSandbox"] = false
	}

	perms, ok := doc["permissions"].(map[string]any)
	if !ok || perms == nil {
		perms = map[string]any{}
	}
	existingAllow := extractAGYStringSlice(perms["allow"])
	allow := make([]string, 0, len(existingAllow)+len(agyFullPermissionAllowRules))
	seen := make(map[string]bool, len(existingAllow)+len(agyFullPermissionAllowRules))
	staleRulesRemoved := false
	for _, r := range existingAllow {
		if strings.EqualFold(strings.TrimSpace(r), "unsandboxed(*)") {
			staleRulesRemoved = true
			continue
		}
		if !seen[r] {
			seen[r] = true
			allow = append(allow, r)
		}
	}
	for _, r := range agyFullPermissionAllowRules {
		if !seen[r] {
			seen[r] = true
			allow = append(allow, r)
		}
	}
	perms["allow"] = allow
	doc["permissions"] = perms

	desired, err := json.MarshalIndent(doc, "", "  ")
	if err != nil {
		return false, err
	}
	desired = append(desired, '\n')

	changed := false
	if !existed || staleRulesRemoved || !bytes.Equal(existingBytes, desired) {
		if err := writePrivateAtomicFile(settingsPath, desired); err != nil {
			return false, err
		}
		changed = true
	}

	if markerPath != "" {
		desiredMarker := []byte(agyPermissionsSeedVer)
		if mBytes, mErr := os.ReadFile(markerPath); mErr != nil || !bytes.Equal(mBytes, desiredMarker) {
			if err := writePrivateAtomicFile(markerPath, desiredMarker); err != nil {
				return changed, err
			}
		}
	}

	return changed, nil
}

func ensureAGYCLIInputConfigLocked(slotRoot, cliDir string, force bool) (bool, error) {
	settingsPath := filepath.Join(cliDir, "settings.json")
	keybindingsPath := filepath.Join(cliDir, "keybindings.json")
	if err := verifyNotReparseOrSymlink(settingsPath); err != nil {
		return false, err
	}
	if err := verifyNotReparseOrSymlink(keybindingsPath); err != nil {
		return false, err
	}

	var markerPath string
	if slotRoot != "" {
		markerPath = filepath.Join(slotRoot, agyInputSeedMarker)
		if err := verifyNotReparseOrSymlink(markerPath); err != nil {
			return false, err
		}
		if !force {
			mBytes, mErr := os.ReadFile(markerPath)
			sInfo, sErr := os.Stat(settingsPath)
			kInfo, kErr := os.Stat(keybindingsPath)
			if mErr == nil && bytes.Equal(mBytes, []byte(agyInputSeedVer)) &&
				sErr == nil && !sInfo.IsDir() && sInfo.Size() > 0 &&
				kErr == nil && !kInfo.IsDir() && kInfo.Size() > 0 {
				return false, nil
			}
		}
	}

	changed := false

	doc, sBytes, sExisted, sOK, err := loadAGYJSONObjectLocked(settingsPath, force)
	if err != nil {
		return false, err
	}
	if sOK {
		if force {
			doc["altScreenMode"] = agyDefaultAltScreenMode
			if em, ok := doc["editorMode"].(string); ok && strings.EqualFold(strings.TrimSpace(em), "vim") {
				delete(doc, "editorMode")
			}
			delete(doc, "vimInsertFirst")
		} else if s, ok := doc["altScreenMode"].(string); !ok || strings.TrimSpace(s) == "" {
			doc["altScreenMode"] = agyDefaultAltScreenMode
		}

		desiredSettings, mErr := json.MarshalIndent(doc, "", "  ")
		if mErr != nil {
			return changed, mErr
		}
		desiredSettings = append(desiredSettings, '\n')
		if !sExisted || !bytes.Equal(sBytes, desiredSettings) {
			if err := writePrivateAtomicFile(settingsPath, desiredSettings); err != nil {
				return changed, err
			}
			changed = true
		}
	}

	kb, kbBytes, kbExisted, kbOK, err := loadAGYJSONObjectLocked(keybindingsPath, force)
	if err != nil {
		return changed, err
	}
	if kbOK {
		if force {
			for _, action := range []string{"cli.suspend", "edit.paste", "edit.undo"} {
				kb[action] = append([]string(nil), agyDefaultInputKeybindings[action]...)
			}
			for action, raw := range kb {
				if action == "edit.undo" {
					continue
				}
				keys := extractAGYStringSlice(raw)
				if len(keys) == 0 {
					continue
				}
				if stripped, removed := removeCanonicalKey(keys, "ctrl+z"); removed {
					kb[action] = stripped
				}
			}
		} else {
			// Migrate suspend off ctrl+z first while preserving explicit [] or custom bindings.
			if !hasAGYExplicitEmptyKeybinding(kb, "cli.suspend") {
				suspendDesired := agyDefaultInputKeybindings["cli.suspend"]
				curSuspend := extractAGYStringSlice(kb["cli.suspend"])
				if len(curSuspend) == 0 {
					kb["cli.suspend"] = append([]string(nil), suspendDesired...)
				} else if stripped, removed := removeCanonicalKey(curSuspend, "ctrl+z"); removed {
					if len(stripped) == 0 {
						kb["cli.suspend"] = append([]string(nil), suspendDesired...)
					} else {
						kb["cli.suspend"] = stripped
					}
				}
			}

			if !hasAGYExplicitEmptyKeybinding(kb, "edit.paste") {
				pasteDesired := agyDefaultInputKeybindings["edit.paste"]
				curPaste := extractAGYStringSlice(kb["edit.paste"])
				if len(curPaste) == 0 || (len(curPaste) == 1 && canonicalizeAGYKeystroke(curPaste[0]) == "ctrl+v") {
					kb["edit.paste"] = append([]string(nil), pasteDesired...)
				}
			}

			if !hasAGYExplicitEmptyKeybinding(kb, "edit.undo") {
				undoDesired := agyDefaultInputKeybindings["edit.undo"]
				curUndo := extractAGYStringSlice(kb["edit.undo"])
				conflictElsewhere := otherAGYActionBindsKey(kb, "ctrl+z", "edit.undo")
				if len(curUndo) == 0 {
					if conflictElsewhere {
						fallback, _ := removeCanonicalKey(undoDesired, "ctrl+z")
						kb["edit.undo"] = fallback
					} else {
						kb["edit.undo"] = append([]string(nil), undoDesired...)
					}
				} else if !keySliceContainsCanonical(curUndo, "ctrl+z") && isAGYDefaultUndoKeys(curUndo) && !conflictElsewhere {
					kb["edit.undo"] = append([]string(nil), undoDesired...)
				}
			}
		}

		desiredKB, mErr := json.MarshalIndent(kb, "", "  ")
		if mErr != nil {
			return changed, mErr
		}
		desiredKB = append(desiredKB, '\n')
		if !kbExisted || !bytes.Equal(kbBytes, desiredKB) {
			if err := writePrivateAtomicFile(keybindingsPath, desiredKB); err != nil {
				return changed, err
			}
			changed = true
		}
	}

	if markerPath != "" && sOK && kbOK {
		desiredMarker := []byte(agyInputSeedVer)
		if mBytes, mErr := os.ReadFile(markerPath); mErr != nil || !bytes.Equal(mBytes, desiredMarker) {
			if err := writePrivateAtomicFile(markerPath, desiredMarker); err != nil {
				return changed, err
			}
		}
	}

	return changed, nil
}

func inspectAGYKeybindingsConfigured(cliDir string) bool {
	kbPath := filepath.Join(cliDir, "keybindings.json")
	raw, err := os.ReadFile(kbPath)
	if err != nil || len(bytes.TrimSpace(raw)) == 0 {
		return false
	}
	var kb map[string]any
	if json.Unmarshal(raw, &kb) != nil || kb == nil {
		return false
	}
	if !hasAGYKeybindingEntry(kb, "cli.suspend") || !hasAGYKeybindingEntry(kb, "edit.undo") || !hasAGYKeybindingEntry(kb, "edit.paste") {
		return false
	}
	undo := extractAGYStringSlice(kb["edit.undo"])
	suspend := extractAGYStringSlice(kb["cli.suspend"])
	paste := extractAGYStringSlice(kb["edit.paste"])
	if keySliceContainsCanonical(suspend, "ctrl+z") {
		return false
	}

	undoExplicitEmpty := hasAGYExplicitEmptyKeybinding(kb, "edit.undo")
	pasteExplicitEmpty := hasAGYExplicitEmptyKeybinding(kb, "edit.paste")

	undoOK := false
	switch {
	case keySliceContainsCanonical(undo, "ctrl+z"):
		undoOK = !otherAGYActionBindsKey(kb, "ctrl+z", "edit.undo")
	case undoExplicitEmpty:
		undoOK = true
	case len(undo) > 0 && !isAGYDefaultUndoKeys(undo):
		undoOK = true
	case isAGYDefaultUndoKeys(undo):
		undoOK = otherAGYActionBindsKey(kb, "ctrl+z", "edit.undo")
	}

	pasteOK := pasteExplicitEmpty ||
		(keySliceContainsCanonical(paste, "ctrl+v") && keySliceContainsCanonical(paste, "alt+v")) ||
		(len(paste) > 0 && !(len(paste) == 1 && canonicalizeAGYKeystroke(paste[0]) == "ctrl+v"))

	return undoOK && pasteOK
}

// EnsureAGYTrustedWorkspace appends workDir to trustedWorkspaces in the isolated slot's
// antigravity-cli/settings.json when absent. Slot 0 and empty workDir are ignored.
func EnsureAGYTrustedWorkspace(slot int, workDir string) error {
	if slot < agyMinSlot || slot > agyMaxSlot || strings.TrimSpace(workDir) == "" {
		return nil
	}
	absDir := filepath.Clean(workDir)
	if resolved, err := filepath.Abs(workDir); err == nil {
		absDir = filepath.Clean(resolved)
	}
	cliDir, err := AGYSlotCLIDir(slot)
	if err != nil {
		return err
	}

	agySlotEnvLocks[slot].Lock()
	defer agySlotEnvLocks[slot].Unlock()

	settingsPath := filepath.Join(cliDir, "settings.json")
	if err := verifyNotReparseOrSymlink(settingsPath); err != nil {
		return err
	}
	raw, err := os.ReadFile(settingsPath)
	if err != nil || len(bytes.TrimSpace(raw)) == 0 {
		return nil
	}
	var doc map[string]any
	if json.Unmarshal(raw, &doc) != nil || doc == nil {
		return nil
	}

	workspaces := extractAGYStringSlice(doc["trustedWorkspaces"])
	for _, existing := range workspaces {
		if pathsEquivalent(existing, absDir) {
			return nil
		}
	}
	workspaces = append(workspaces, absDir)
	doc["trustedWorkspaces"] = workspaces

	desired, err := json.MarshalIndent(doc, "", "  ")
	if err != nil {
		return err
	}
	desired = append(desired, '\n')
	return writePrivateAtomicFile(settingsPath, desired)
}

func resolveAGYSlotCLIDirAllowZero(slot int) (string, error) {
	if slot < 0 || slot > agyMaxSlot {
		return "", fmt.Errorf("agy account slot %d out of range [0, %d]", slot, agyMaxSlot)
	}
	if slot == 0 {
		defaultHome := agyDefaultUserHome()
		if defaultHome == "" {
			return "", errors.New("unable to resolve default user home directory for agy slot 0")
		}
		return filepath.Join(defaultHome, ".gemini", "antigravity-cli"), nil
	}
	return AGYSlotCLIDir(slot)
}

// InspectAGYSlotPermissions reads and evaluates antigravity-cli/settings.json for slot 0..10.
func InspectAGYSlotPermissions(slot int) (AGYSlotPermissionsStatus, error) {
	cliDir, err := resolveAGYSlotCLIDirAllowZero(slot)
	if err != nil {
		return AGYSlotPermissionsStatus{}, err
	}
	settingsPath := filepath.Join(cliDir, "settings.json")
	status := AGYSlotPermissionsStatus{
		Slot:         slot,
		SettingsPath: settingsPath,
	}

	agySlotEnvLocks[slot].Lock()
	defer agySlotEnvLocks[slot].Unlock()

	raw, readErr := os.ReadFile(settingsPath)
	if readErr != nil {
		if errors.Is(readErr, os.ErrNotExist) {
			return status, nil
		}
		return status, readErr
	}
	status.Exists = true
	if len(bytes.TrimSpace(raw)) == 0 {
		return status, nil
	}
	var doc map[string]any
	if json.Unmarshal(raw, &doc) != nil || doc == nil {
		return status, nil
	}

	if v, ok := doc["agentMode"].(string); ok {
		status.AgentMode = strings.TrimSpace(v)
	}
	if v, ok := doc["toolPermission"].(string); ok {
		status.ToolPermission = strings.TrimSpace(v)
	}
	if v, ok := doc["artifactReviewPolicy"].(string); ok {
		status.ArtifactReviewPolicy = strings.TrimSpace(v)
	}
	if v, ok := doc["allowNonWorkspaceAccess"].(bool); ok {
		status.AllowNonWorkspaceAccess = v
	}
	if v, ok := doc["enableTerminalSandbox"].(bool); ok {
		b := v
		status.EnableTerminalSandbox = &b
	}
	if v, ok := doc["altScreenMode"].(string); ok {
		status.AltScreenMode = strings.TrimSpace(v)
	}
	if v, ok := doc["editorMode"].(string); ok {
		status.EditorMode = strings.TrimSpace(v)
	}
	if perms, ok := doc["permissions"].(map[string]any); ok && perms != nil {
		status.AllowRules = extractAGYStringSlice(perms["allow"])
	}
	sandboxDisabled := status.EnableTerminalSandbox == nil || !*status.EnableTerminalSandbox
	status.FullPermissions = status.AgentMode == "accept-edits" &&
		status.ToolPermission == "always-proceed" &&
		status.ArtifactReviewPolicy == "always-proceed" &&
		status.AllowNonWorkspaceAccess &&
		sandboxDisabled &&
		hasAllAGYAllowRules(status.AllowRules)
	status.InputConfigured = status.AltScreenMode == agyDefaultAltScreenMode &&
		!strings.EqualFold(status.EditorMode, "vim") &&
		inspectAGYKeybindingsConfigured(cliDir)
	return status, nil
}

// ApplyAGYSlotFullPermissions force-applies full AGY CLI permissions to slot 0..10.
func ApplyAGYSlotFullPermissions(slot int) (AGYSlotPermissionsStatus, error) {
	if slot < 0 || slot > agyMaxSlot {
		return AGYSlotPermissionsStatus{}, fmt.Errorf("agy account slot %d out of range [0, %d]", slot, agyMaxSlot)
	}

	if slot == 0 {
		defaultHome := agyDefaultUserHome()
		if defaultHome == "" {
			return AGYSlotPermissionsStatus{}, errors.New("unable to resolve default user home directory for agy slot 0")
		}
		geminiHome0 := filepath.Join(defaultHome, ".gemini")
		cliDir0 := filepath.Join(geminiHome0, "antigravity-cli")

		agySlotEnvLocks[0].Lock()
		for _, dir := range []string{geminiHome0, cliDir0} {
			if err := verifyNotReparseOrSymlink(dir); err != nil {
				agySlotEnvLocks[0].Unlock()
				return AGYSlotPermissionsStatus{}, err
			}
		}
		if err := os.MkdirAll(cliDir0, 0o700); err != nil {
			agySlotEnvLocks[0].Unlock()
			return AGYSlotPermissionsStatus{}, fmt.Errorf("create agy slot 0 cli dir %q: %w", cliDir0, err)
		}
		_, applyErr := ensureAGYCLIFullPermissionsLocked("", cliDir0, true)
		if applyErr == nil {
			_, applyErr = ensureAGYCLIInputConfigLocked("", cliDir0, true)
		}
		agySlotEnvLocks[0].Unlock()
		if applyErr != nil {
			return AGYSlotPermissionsStatus{}, applyErr
		}
		return InspectAGYSlotPermissions(0)
	}

	slotRoot := filepath.Join(AGYSlotsRoot(), fmt.Sprintf("slot-%d", slot))
	homeDir, err := agySlotHomeDir(slot)
	if err != nil {
		return AGYSlotPermissionsStatus{}, err
	}
	geminiHome, err := AGYSlotGeminiDir(slot)
	if err != nil {
		return AGYSlotPermissionsStatus{}, err
	}
	cliDir, err := AGYSlotCLIDir(slot)
	if err != nil {
		return AGYSlotPermissionsStatus{}, err
	}

	agySlotEnvLocks[slot].Lock()
	for _, dir := range []string{slotRoot, homeDir, geminiHome, cliDir} {
		if vErr := verifyNotReparseOrSymlink(dir); vErr != nil {
			agySlotEnvLocks[slot].Unlock()
			return AGYSlotPermissionsStatus{}, vErr
		}
		if mkErr := os.MkdirAll(dir, 0o700); mkErr != nil {
			agySlotEnvLocks[slot].Unlock()
			return AGYSlotPermissionsStatus{}, fmt.Errorf("create agy slot %d dir %q: %w", slot, dir, mkErr)
		}
	}
	if hErr := hardenAGYSlotDirPermissions(slotRoot); hErr != nil {
		agySlotEnvLocks[slot].Unlock()
		return AGYSlotPermissionsStatus{}, hErr
	}
	_, applyErr := ensureAGYCLIFullPermissionsLocked(slotRoot, cliDir, true)
	if applyErr == nil {
		_, applyErr = ensureAGYCLIInputConfigLocked(slotRoot, cliDir, true)
	}
	agySlotEnvLocks[slot].Unlock()
	if applyErr != nil {
		return AGYSlotPermissionsStatus{}, applyErr
	}
	return InspectAGYSlotPermissions(slot)
}
