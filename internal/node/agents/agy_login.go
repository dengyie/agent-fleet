package agents

import (
	"bytes"
	"context"
	"crypto/sha256"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strings"
	"sync"
	"time"

	"github.com/dengyie/agent-fleet/internal/protocol"
)

const (
	agyLoginPollInterval = 500 * time.Millisecond
	agyLoginMaxWait      = 75 * time.Second
	agyLoginURLTTL       = 60
)

var (
	ansiEscapeRE    = regexp.MustCompile("\x1b\\[[0-9;?]*[a-zA-Z]|\x1b\\][^\x07\x1b]*(?:\x07|\x1b\\\\)|\x1b[@-Z\\\\-_]")
	googleOAuthRE   = regexp.MustCompile(`https://accounts\.google\.com/\S+`)
)

type agyLoginAttempt struct {
	slot         int
	sessionToken string
	cancel       context.CancelFunc
	done         chan struct{}
}

// AGYLoginManager manages headless OAuth login sessions for isolated AGY slots 1..10.
type AGYLoginManager struct {
	mu      sync.Mutex
	byToken map[string]*agyLoginAttempt
	bySlot  map[int]*agyLoginAttempt
}

// NewAGYLoginManager constructs an AGYLoginManager.
func NewAGYLoginManager() *AGYLoginManager {
	return &AGYLoginManager{
		byToken: make(map[string]*agyLoginAttempt),
		bySlot:  make(map[int]*agyLoginAttempt),
	}
}

func resolveAGYLoginBinary() string {
	if v := strings.TrimSpace(os.Getenv("AGF_AGY_LOGIN_BIN")); v != "" {
		return v
	}
	return ResolveAGYBinary()
}

// Start initiates a headless OAuth login attempt for AGY slot (1..10).
// It cancels any existing attempt for the same slot or sessionToken, spawns
// `agy --gemini_dir <dir> -p /usage`, emits the discovered Google OAuth URL,
// polls for antigravity-oauth-token completion, refreshes slot quota, and emits
// the terminal "completed", "cancelled", or "error" event.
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

	env, _, err := BuildAGYSlotEnv(slot)
	if err != nil {
		return err
	}
	geminiDir, err := AGYSlotGeminiDir(slot)
	if err != nil {
		return err
	}
	cliDir, err := AGYSlotCLIDir(slot)
	if err != nil {
		return err
	}

	tokenPath := filepath.Join(cliDir, "antigravity-oauth-token")
	var initialHash [32]byte
	var hadInitial bool
	if raw, rerr := os.ReadFile(tokenPath); rerr == nil && decodeAGYAuthPayload(raw) != nil {
		initialHash = sha256.Sum256(raw)
		hadInitial = true
	}

	runEnv := make([]string, 0, len(env)+1)
	for _, kv := range env {
		key, _, hasEq := strings.Cut(kv, "=")
		if hasEq && strings.EqualFold(key, "TERM") {
			continue
		}
		runEnv = append(runEnv, kv)
	}
	runEnv = append(runEnv, "TERM=dumb")

	attemptCtx, cancel := context.WithTimeout(ctx, agyLoginMaxWait)
	bin := resolveAGYLoginBinary()
	cmd := exec.Command(bin, "--gemini_dir", geminiDir, "-p", "/usage")
	cmd.Env = runEnv
	setLoginProcessGroup(cmd)

	stdout, err := cmd.StdoutPipe()
	if err != nil {
		cancel()
		return fmt.Errorf("agy login stdout pipe: %w", err)
	}
	stderr, err := cmd.StderrPipe()
	if err != nil {
		cancel()
		return fmt.Errorf("agy login stderr pipe: %w", err)
	}

	if err := cmd.Start(); err != nil {
		cancel()
		return fmt.Errorf("start %s: %w", bin, err)
	}

	attempt := &agyLoginAttempt{
		slot:         slot,
		sessionToken: token,
		cancel:       cancel,
		done:         make(chan struct{}),
	}
	m.mu.Lock()
	m.byToken[token] = attempt
	m.bySlot[slot] = attempt
	m.mu.Unlock()

	go m.monitorAttempt(attemptCtx, attempt, cmd, stdout, stderr, tokenPath, hadInitial, initialHash, emit)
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

func (m *AGYLoginManager) cancelExisting(slot int, sessionToken string) {
	m.mu.Lock()
	var prev []*agyLoginAttempt
	if a, ok := m.bySlot[slot]; ok && a != nil {
		prev = append(prev, a)
	}
	if a, ok := m.byToken[sessionToken]; ok && a != nil && (len(prev) == 0 || prev[0] != a) {
		prev = append(prev, a)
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
	stdout io.ReadCloser,
	stderr io.ReadCloser,
	tokenPath string,
	hadInitial bool,
	initialHash [32]byte,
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
		for {
			n, rerr := r.Read(buf)
			if n > 0 {
				outMu.Lock()
				if combinedBuf.Len() < maxStderrBytes {
					combinedBuf.Write(buf[:n])
				}
				if !urlSent {
					if foundURL := extractGoogleOAuthURL(combinedBuf.String()); foundURL != "" {
						urlSent = true
						if emit != nil {
							emit(protocol.AGYLoginEventPayload{
								Slot:         attempt.slot,
								SessionToken: attempt.sessionToken,
								Event:        "url",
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
		raw, err := os.ReadFile(tokenPath)
		if err != nil {
			return nil, false
		}
		obj := decodeAGYAuthPayload(raw)
		if obj == nil {
			return nil, false
		}
		if hadInitial && sha256.Sum256(raw) == initialHash {
			return nil, false
		}
		return obj, true
	}

	stopChild := func() {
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
		email := extractString(obj, "id_token_email", "email", "active", "account", "user", "account_email")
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
						Message:      "AGY login timed out waiting for OAuth callback",
					})
				}
			}
			return

		case waitErr := <-waitCh:
			if obj, ok := checkToken(); ok {
				completeWithToken(obj)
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

func extractGoogleOAuthURL(raw string) string {
	clean := stripANSI(raw)
	match := googleOAuthRE.FindString(clean)
	if match == "" {
		return ""
	}
	return strings.TrimRight(match, `"'<>.,);`)
}
