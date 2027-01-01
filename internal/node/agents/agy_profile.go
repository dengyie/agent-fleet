package agents

import (
	"bytes"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strings"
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
