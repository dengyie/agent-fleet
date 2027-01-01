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
	"runtime"
	"strconv"
	"strings"
	"time"
)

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
