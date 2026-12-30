package agents

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strings"
	"sync"
	"time"

	"github.com/dengyie/agent-fleet/internal/node/procutil"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

const (
	agyLoginPollInterval = 500 * time.Millisecond
	agyLoginMaxWait      = 300 * time.Second // Matches t3code AUTH_TIMEOUT_MS (5 minutes).
	agyLoginURLTTL       = 300
	agyLogoutTimeout     = 90 * time.Second
)

var (
	ansiEscapeRE  = regexp.MustCompile("\x1b\\[[0-9;?]*[a-zA-Z]|\x1b\\][^\x07\x1b]*(?:\x07|\x1b\\\\)|\x1b[@-Z\\\\-_]")
	googleOAuthRE = regexp.MustCompile(`https://accounts\.google\.com/\S+`)
)

type agyLoginAttempt struct {
	slot         int
	sessionToken string
	cancel       context.CancelFunc
	done         chan struct{}

	mu       sync.Mutex
	pending  *AGYAuthorizationURL
	stdin    io.WriteCloser
	codeSent bool
}

// AGYLoginManager manages headless OAuth login and ACP logout for isolated AGY slots 1..10,
// mirroring t3code's AntigravityAuth.ts + AntigravityDriver.codeLogin (`agy acp --login`).
type AGYLoginManager struct {
	mu          sync.Mutex
	byToken     map[string]*agyLoginAttempt
	bySlot      map[int]*agyLoginAttempt
	onEvictSlot func(slot int)
}

// NewAGYLoginManager constructs an AGYLoginManager.
func NewAGYLoginManager() *AGYLoginManager {
	return &AGYLoginManager{
		byToken: make(map[string]*agyLoginAttempt),
		bySlot:  make(map[int]*agyLoginAttempt),
	}
}

// SetSlotEvictor registers a callback invoked before login/logout to tear down active ACP runtimes for a slot.
func (m *AGYLoginManager) SetSlotEvictor(fn func(slot int)) {
	m.mu.Lock()
	m.onEvictSlot = fn
	m.mu.Unlock()
}

func resolveAGYLoginBinary() string {
	if v := strings.TrimSpace(os.Getenv("AGF_AGY_LOGIN_BIN")); v != "" {
		return v
	}
	return ResolveAGYBinary()
}

// Start initiates a remote-friendly OAuth login attempt for AGY slot (1..10) using t3code's
// official `agy acp --gemini-dir <geminiHome> --app-data-dir antigravity-acp --login` flow.
// DISPLAY / WAYLAND_DISPLAY are stripped so the CLI prints the Google URL without opening a host browser.
// Callers complete code-redirect logins via Respond(sessionToken, codeOrCallbackURL), while loopback
// redirects continue to auto-complete when the token file is written.
func (m *AGYLoginManager) Start(
	ctx context.Context,
	slot int,
	sessionToken string,
	emit func(protocol.AGYLoginEventPayload),
) error {
	if slot < agyMinSlot || slot > agyMaxSlot {
		return fmt.Errorf("agy account slot %d out of range [%d, %d]", slot, agyMinSlot, agyMaxSlot)
	}
	token := strings.TrimSpace(sessionToken)
	if token == "" {
		return errors.New("session_token is required")
	}
	if ctx == nil {
		ctx = context.Background()
	}

	m.cancelExisting(slot, token)
	m.evictSlot(slot)

	profile, env, err := PrepareAGYProfile(slot)
	if err != nil {
		return err
	}

	tokenPaths := []string{
		filepath.Join(profile.ACPDir, "antigravity-oauth-token"),
		filepath.Join(profile.ACPDir, "acp_token.json"),
		filepath.Join(profile.CLIDir, "antigravity-oauth-token"),
	}
	initialHashes := make(map[string][32]byte, len(tokenPaths))
	for _, p := range tokenPaths {
		if raw, rerr := os.ReadFile(p); rerr == nil && decodeAGYAuthPayload(raw) != nil {
			initialHashes[p] = sha256.Sum256(raw)
		}
	}

	// Strip DISPLAY/WAYLAND_DISPLAY (t3code pattern) so `agy acp --login` prints the OAuth URL only.
	runEnv := stripDisplayVars(env)
	filteredEnv := make([]string, 0, len(runEnv)+1)
	for _, kv := range runEnv {
		key, _, hasEq := strings.Cut(kv, "=")
		if hasEq && strings.EqualFold(key, "TERM") {
			continue
		}
		filteredEnv = append(filteredEnv, kv)
	}
	filteredEnv = append(filteredEnv, "TERM=dumb")

	attemptCtx, cancel := context.WithTimeout(ctx, agyLoginMaxWait)
	bin := resolveAGYLoginBinary()
	loginArgs := append(BuildAGYACPSpawnArgs(profile.GeminiHome, ""), "--login")
	cmd := exec.Command(bin, loginArgs...)
	procutil.HideConsoleWindow(cmd)
	cmd.Env = filteredEnv
	setLoginProcessGroup(cmd)

	stdin, err := cmd.StdinPipe()
	if err != nil {
		cancel()
		return fmt.Errorf("agy login stdin pipe: %w", err)
	}
	stdout, err := cmd.StdoutPipe()
	if err != nil {
		_ = stdin.Close()
		cancel()
		return fmt.Errorf("agy login stdout pipe: %w", err)
	}
	stderr, err := cmd.StderrPipe()
	if err != nil {
		_ = stdin.Close()
		_ = stdout.Close()
		cancel()
		return fmt.Errorf("agy login stderr pipe: %w", err)
	}

	if err := cmd.Start(); err != nil {
		_ = stdin.Close()
		_ = stdout.Close()
		_ = stderr.Close()
		cancel()
		return fmt.Errorf("start %s: %w", bin, err)
	}

	attempt := &agyLoginAttempt{
		slot:         slot,
		sessionToken: token,
		cancel:       cancel,
		done:         make(chan struct{}),
		stdin:        stdin,
	}
	m.mu.Lock()
	m.byToken[token] = attempt
	m.bySlot[slot] = attempt
	m.mu.Unlock()

	go m.monitorAttempt(attemptCtx, attempt, cmd, stdin, stdout, stderr, tokenPaths, initialHashes, emit)
	return nil
}

// Respond delivers either:
//   - the authorization code / callback URL for `code` mode (`agy acp --login` stdin), OR
//   - a validated remote loopback callback URL (`http://127.0.0.1:<port>/?state=...&code=...`)
//     forwarded directly to localhost with no proxy or redirects (mirrors t3code antigravityCallback.ts).
func (m *AGYLoginManager) Respond(sessionToken, response string) error {
	token := strings.TrimSpace(sessionToken)
	if token == "" {
		return errors.New("session_token is required")
	}
	m.mu.Lock()
	attempt, ok := m.byToken[token]
	m.mu.Unlock()
	if !ok || attempt == nil {
		return errors.New("this sign-in is no longer active")
	}

	attempt.mu.Lock()
	if attempt.codeSent {
		attempt.mu.Unlock()
		return errors.New("the sign-in response was already sent")
	}
	if attempt.pending == nil {
		attempt.mu.Unlock()
		return errors.New("wait for the Google sign-in link before submitting a code")
	}
	pending := *attempt.pending
	if pending.Kind == "loopback" {
		callbackURL, err := validateAntigravityCallbackURL(pending, response)
		if err != nil {
			attempt.mu.Unlock()
			return err
		}
		attempt.codeSent = true
		attempt.mu.Unlock()
		if err := forwardAntigravityCallback(context.Background(), callbackURL); err != nil {
			attempt.mu.Lock()
			attempt.codeSent = false
			attempt.mu.Unlock()
			return err
		}
		return nil
	}

	validated, ok := ValidateAntigravityLoginResponse(pending, response)
	if !ok {
		attempt.mu.Unlock()
		return errors.New("paste the code from the Antigravity page, or that page's full URL")
	}
	if attempt.stdin == nil {
		attempt.mu.Unlock()
		return errors.New("login input stream is closed")
	}
	if _, err := io.WriteString(attempt.stdin, validated+"\n"); err != nil {
		attempt.mu.Unlock()
		return fmt.Errorf("submit agy login code: %w", err)
	}
	attempt.codeSent = true
	attempt.mu.Unlock()
	return nil
}

// validateAntigravityCallbackURL mirrors t3code's antigravityCallback.ts:
// validates a pasted loopback redirect URL against the pending OAuth request's origin, path, state,
// single code/error parameter, and optional Google issuer.
func validateAntigravityCallbackURL(pending AGYAuthorizationURL, rawCallback string) (*url.URL, error) {
	trimmed := strings.TrimSpace(rawCallback)
	if len(trimmed) == 0 || len(trimmed) > agyMaxAuthURLLength {
		return nil, errors.New("the sign-in response URL is invalid or too long")
	}
	cb, err := url.Parse(trimmed)
	if err != nil {
		return nil, errors.New("paste the complete redirect URL from the Google sign-in page")
	}
	expected, err := url.Parse(pending.RedirectURI)
	if err != nil {
		return nil, errors.New("pending redirect URI is invalid")
	}
	if cb.Scheme != "http" || cb.Hostname() != "127.0.0.1" ||
		cb.Host != expected.Host || cb.Path != expected.Path ||
		cb.User != nil || cb.Fragment != "" {
		return nil, errors.New("this redirect URL does not belong to the current sign-in")
	}
	q := cb.Query()
	if len(q["state"]) != 1 || q["state"][0] != pending.State {
		return nil, errors.New("this redirect URL does not belong to the current sign-in")
	}
	codes := q["code"]
	errs := q["error"]
	validCode := len(codes) == 1 && strings.TrimSpace(codes[0]) != "" && len(errs) == 0
	validErr := len(errs) == 1 && strings.TrimSpace(errs[0]) != "" && len(codes) == 0
	if !validCode && !validErr {
		return nil, errors.New("the redirect URL must contain one Google sign-in response")
	}
	issuers := q["iss"]
	if len(issuers) > 1 || (len(issuers) == 1 && issuers[0] != "https://accounts.google.com") {
		return nil, errors.New("the redirect URL is not a Google sign-in response")
	}
	return cb, nil
}

// forwardAntigravityCallback mirrors t3code's forwardAntigravityCallback():
// sends a one-shot HTTP GET directly to 127.0.0.1 with no proxy, no redirect following, and 10s timeout.
func forwardAntigravityCallback(ctx context.Context, callback *url.URL) error {
	fwdCtx, cancel := context.WithTimeout(ctx, 10*time.Second)
	defer cancel()
	client := &http.Client{
		Transport: &http.Transport{
			Proxy: nil,
		},
		CheckRedirect: func(*http.Request, []*http.Request) error {
			return http.ErrUseLastResponse
		},
	}
	req, err := http.NewRequestWithContext(fwdCtx, http.MethodGet, callback.String(), nil)
	if err != nil {
		return errors.New("could not deliver the sign-in response")
	}
	resp, err := client.Do(req)
	if err != nil {
		return errors.New("could not deliver the sign-in response; start sign-in again")
	}
	defer resp.Body.Close()
	_, _ = io.Copy(io.Discard, io.LimitReader(resp.Body, 4096))
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return errors.New("could not deliver the sign-in response; start sign-in again")
	}
	return nil
}

// Logout signs out an isolated AGY slot via standard ACP `logout` RPC (mirroring t3code's
// AntigravityAuth.logout) and removes any cached usage-home token copy.
func (m *AGYLoginManager) Logout(ctx context.Context, slot int) error {
	if slot < agyMinSlot || slot > agyMaxSlot {
		return fmt.Errorf("agy account slot %d out of range [%d, %d]", slot, agyMinSlot, agyMaxSlot)
	}
	if ctx == nil {
		ctx = context.Background()
	}

	m.cancelExisting(slot, "")
	m.evictSlot(slot)

	profile, env, err := PrepareAGYProfile(slot)
	if err != nil {
		return err
	}

	// Always clear usage-home token copy on sign-out (t3code antigravityUsageLimits.clear).
	usageToken := filepath.Join(profile.UsageHome, ".gemini", "antigravity-cli", "antigravity-oauth-token")
	_ = os.Remove(usageToken)

	logoutCtx, cancel := context.WithTimeout(ctx, agyLogoutTimeout)
	defer cancel()

	bin := ResolveAGYBinary()
	args := BuildAGYACPSpawnArgs(profile.GeminiHome, "")
	cmd := exec.Command(bin, args...)
	procutil.HideConsoleWindow(cmd)
	cmd.WaitDelay = time.Second
	cmd.Env = env
	prepareACPProcess(cmd)

	stdout, err := cmd.StdoutPipe()
	if err != nil {
		return fmt.Errorf("agy logout stdout pipe: %w", err)
	}
	stdin, err := cmd.StdinPipe()
	if err != nil {
		_ = stdout.Close()
		return fmt.Errorf("agy logout stdin pipe: %w", err)
	}
	stderr, err := cmd.StderrPipe()
	if err != nil {
		_ = stdout.Close()
		_ = stdin.Close()
		return fmt.Errorf("agy logout stderr pipe: %w", err)
	}
	if err := cmd.Start(); err != nil {
		_ = stdout.Close()
		_ = stdin.Close()
		_ = stderr.Close()
		return fmt.Errorf("start agy logout: %w", err)
	}
	cleanup, ownErr := ownACPProcess(cmd)
	if ownErr != nil {
		_ = cmd.Process.Kill()
		_ = cmd.Wait()
		return fmt.Errorf("own agy logout process: %w", ownErr)
	}

	conn := newACPConn(stdout, stdin, stderr, acpConnOptions{})
	defer func() {
		conn.Close()
		cleanup()
		_ = cmd.Wait()
	}()

	initRaw, err := conn.Call(logoutCtx, "initialize", map[string]any{
		"protocolVersion":    1,
		"clientInfo":         map[string]string{"name": "agent-fleet", "title": "Agent Fleet", "version": "6"},
		"clientCapabilities": map[string]any{"fs": map[string]bool{"readTextFile": false, "writeTextFile": false}, "terminal": false},
	})
	if err != nil {
		return fmt.Errorf("agy logout initialize: %w", err)
	}
	var init acpInitializeResult
	if json.Unmarshal(initRaw, &init) != nil {
		return errors.New("agy logout invalid initialize response")
	}
	if !acpObject(init.AgentCapabilities.Auth.Logout) {
		return errors.New("this Antigravity version does not support ACP logout")
	}
	if _, err := conn.Call(logoutCtx, "logout", map[string]any{}); err != nil {
		return fmt.Errorf("agy logout rpc: %w", err)
	}

	// Remove all isolated slot token copies so ListAGYSlots immediately reflects signed-out state.
	for _, p := range []string{
		filepath.Join(profile.ACPDir, "antigravity-oauth-token"),
		filepath.Join(profile.ACPDir, "acp_token.json"),
		filepath.Join(profile.CLIDir, "antigravity-oauth-token"),
		usageToken,
	} {
		_ = os.Remove(p)
	}

	// Remove cached quota for the signed-out slot.
	_ = DeleteSlotQuotaCache(slot)
	return nil
}

// Cancel aborts an active login attempt identified by sessionToken, returning true if one was active.
func (m *AGYLoginManager) Cancel(sessionToken string) bool {
	token := strings.TrimSpace(sessionToken)
	if token == "" {
		return false
	}
	m.mu.Lock()
	attempt, ok := m.byToken[token]
	m.mu.Unlock()
	if !ok || attempt == nil {
		return false
	}
	attempt.cancel()
	return true
}

func (m *AGYLoginManager) evictSlot(slot int) {
	m.mu.Lock()
	fn := m.onEvictSlot
	m.mu.Unlock()
	if fn != nil {
		fn(slot)
	}
}

func (m *AGYLoginManager) cancelExisting(slot int, sessionToken string) {
	m.mu.Lock()
	var prev []*agyLoginAttempt
	if a, ok := m.bySlot[slot]; ok && a != nil {
		prev = append(prev, a)
	}
	if sessionToken != "" {
		if a, ok := m.byToken[sessionToken]; ok && a != nil && (len(prev) == 0 || prev[0] != a) {
			prev = append(prev, a)
		}
	}
	m.mu.Unlock()

	for _, a := range prev {
		a.cancel()
		select {
		case <-a.done:
		case <-time.After(1 * time.Second):
		}
	}
}

func (m *AGYLoginManager) unregister(attempt *agyLoginAttempt) {
	m.mu.Lock()
	if m.byToken[attempt.sessionToken] == attempt {
		delete(m.byToken, attempt.sessionToken)
	}
	if m.bySlot[attempt.slot] == attempt {
		delete(m.bySlot, attempt.slot)
	}
	m.mu.Unlock()
}

func (m *AGYLoginManager) monitorAttempt(
	ctx context.Context,
	attempt *agyLoginAttempt,
	cmd *exec.Cmd,
	stdin io.WriteCloser,
	stdout io.ReadCloser,
	stderr io.ReadCloser,
	tokenPaths []string,
	initialHashes map[string][32]byte,
	emit func(protocol.AGYLoginEventPayload),
) {
	defer close(attempt.done)
	defer attempt.cancel()
	defer m.unregister(attempt)

	var outMu sync.Mutex
	var combinedBuf bytes.Buffer
	urlSent := false

	scanPipe := func(r io.Reader) {
		buf := make([]byte, 4096)
		var streamBuf bytes.Buffer
		for {
			n, rerr := r.Read(buf)
			if n > 0 {
				outMu.Lock()
				if combinedBuf.Len() < maxStderrBytes {
					combinedBuf.Write(buf[:n])
				}
				if streamBuf.Len() < maxStderrBytes {
					streamBuf.Write(buf[:n])
				}
				if !urlSent {
					if foundURL := extractCompleteGoogleOAuthURL(streamBuf.String(), rerr != nil); foundURL != "" {
						urlSent = true
						mode := "loopback"
						if parsed, pErr := ParseAntigravityAuthorizationURL(foundURL, ""); pErr == nil {
							mode = parsed.Kind
							attempt.mu.Lock()
							attempt.pending = &parsed
							attempt.mu.Unlock()
						} else {
							// Preserve compatibility with relaxed test mock URLs that omit redirect_uri.
							fallback := AGYAuthorizationURL{
								AuthorizationURL: foundURL,
								RedirectURI:      AntigravityCodeRedirectURI,
								Kind:             "code",
							}
							attempt.mu.Lock()
							attempt.pending = &fallback
							attempt.mu.Unlock()
						}
						if emit != nil {
							emit(protocol.AGYLoginEventPayload{
								Slot:         attempt.slot,
								SessionToken: attempt.sessionToken,
								Event:        "url",
								Mode:         mode,
								URL:          foundURL,
								ExpiresIn:    agyLoginURLTTL,
							})
						}
					}
				}
				outMu.Unlock()
			} else if rerr != nil && !urlSent {
				outMu.Lock()
				if !urlSent {
					if foundURL := extractCompleteGoogleOAuthURL(streamBuf.String(), true); foundURL != "" {
						urlSent = true
						mode := "loopback"
						if parsed, pErr := ParseAntigravityAuthorizationURL(foundURL, ""); pErr == nil {
							mode = parsed.Kind
							attempt.mu.Lock()
							attempt.pending = &parsed
							attempt.mu.Unlock()
						} else {
							fallback := AGYAuthorizationURL{
								AuthorizationURL: foundURL,
								RedirectURI:      AntigravityCodeRedirectURI,
								Kind:             "code",
							}
							attempt.mu.Lock()
							attempt.pending = &fallback
							attempt.mu.Unlock()
						}
						if emit != nil {
							emit(protocol.AGYLoginEventPayload{
								Slot:         attempt.slot,
								SessionToken: attempt.sessionToken,
								Event:        "url",
								Mode:         mode,
								URL:          foundURL,
								ExpiresIn:    agyLoginURLTTL,
							})
						}
					}
				}
				outMu.Unlock()
			}
			if rerr != nil {
				return
			}
		}
	}

	var pipeWG sync.WaitGroup
	pipeWG.Add(2)
	go func() {
		defer pipeWG.Done()
		scanPipe(stdout)
	}()
	go func() {
		defer pipeWG.Done()
		scanPipe(stderr)
	}()

	waitCh := make(chan error, 1)
	go func() {
		pipeWG.Wait()
		waitCh <- cmd.Wait()
	}()

	ticker := time.NewTicker(agyLoginPollInterval)
	defer ticker.Stop()

	checkToken := func() (map[string]any, bool) {
		for _, tokenPath := range tokenPaths {
			raw, err := os.ReadFile(tokenPath)
			if err != nil {
				continue
			}
			obj := decodeAGYAuthPayload(raw)
			if obj == nil {
				continue
			}
			if prev, had := initialHashes[tokenPath]; had && sha256.Sum256(raw) == prev {
				continue
			}
			return obj, true
		}
		return nil, false
	}

	stopChild := func() {
		attempt.mu.Lock()
		attempt.stdin = nil
		attempt.mu.Unlock()
		_ = stdin.Close()
		killLoginProcessTree(cmd)
		_ = stdout.Close()
		_ = stderr.Close()
		select {
		case <-waitCh:
		case <-time.After(1 * time.Second):
		}
	}

	completeWithToken := func(obj map[string]any) {
		stopChild()
		SyncAGYSlotTokens(attempt.slot)
		_ = DeleteSlotQuotaCache(attempt.slot)
		email := ""
		if obj != nil {
			email = extractString(obj, "id_token_email", "email", "active", "account", "user", "account_email")
		}
		refreshCtx, refreshCancel := context.WithTimeout(context.Background(), agyQuotaProbeTimeout)
		slots, rerr := RefreshAGYQuota(refreshCtx, attempt.slot)
		refreshCancel()
		if rerr != nil || len(slots) == 0 {
			slots = ListAGYSlots()
		}
		if emit != nil {
			emit(protocol.AGYLoginEventPayload{
				Slot:         attempt.slot,
				SessionToken: attempt.sessionToken,
				Event:        "completed",
				Email:        protocol.RedactText(email),
				AGYSlots:     slots,
			})
		}
	}

	for {
		if obj, ok := checkToken(); ok {
			completeWithToken(obj)
			return
		}

		select {
		case <-ctx.Done():
			stopChild()
			if emit != nil {
				if errors.Is(ctx.Err(), context.Canceled) {
					emit(protocol.AGYLoginEventPayload{
						Slot:         attempt.slot,
						SessionToken: attempt.sessionToken,
						Event:        "cancelled",
					})
				} else {
					emit(protocol.AGYLoginEventPayload{
						Slot:         attempt.slot,
						SessionToken: attempt.sessionToken,
						Event:        "error",
						Message:      "AGY login timed out waiting for OAuth completion",
					})
				}
			}
			return

		case waitErr := <-waitCh:
			if obj, ok := checkToken(); ok {
				completeWithToken(obj)
				return
			}
			// If `agy acp --login` exited cleanly after receiving the pasted code, treat as success.
			attempt.mu.Lock()
			submitted := attempt.codeSent
			attempt.mu.Unlock()
			if waitErr == nil && submitted {
				completeWithToken(nil)
				return
			}
			outMu.Lock()
			outputText := stripANSI(combinedBuf.String())
			outMu.Unlock()
			errMsg := strings.TrimSpace(outputText)
			if errMsg == "" && waitErr != nil {
				errMsg = waitErr.Error()
			}
			if errMsg == "" {
				errMsg = "agy login process exited without completing authentication"
			}
			if len(errMsg) > 512 {
				errMsg = errMsg[len(errMsg)-512:]
			}
			if emit != nil {
				emit(protocol.AGYLoginEventPayload{
					Slot:         attempt.slot,
					SessionToken: attempt.sessionToken,
					Event:        "error",
					Message:      protocol.RedactText(errMsg),
				})
			}
			return

		case <-ticker.C:
		}
	}
}

func stripANSI(s string) string {
	return ansiEscapeRE.ReplaceAllString(s, "")
}

func extractCompleteGoogleOAuthURL(raw string, atEOF bool) string {
	clean := stripANSI(raw)
	loc := googleOAuthRE.FindStringIndex(clean)
	if loc == nil {
		return ""
	}
	if !atEOF && loc[1] == len(clean) {
		// Wait for delimiter (whitespace/newline/quote) or EOF so chunked URLs are not truncated.
		return ""
	}
	return strings.TrimRight(clean[loc[0]:loc[1]], `"'<>.,);`)
}

func extractGoogleOAuthURL(raw string) string {
	return extractCompleteGoogleOAuthURL(raw, true)
}
