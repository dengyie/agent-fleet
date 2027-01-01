package agents

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"time"
	"unicode/utf8"

	"github.com/dengyie/agent-fleet/internal/node/procutil"
	"github.com/dengyie/agent-fleet/internal/protocol"
	"github.com/google/uuid"
)

const (
	// agyACPStartupTimeout matches t3code's 90s handshake timeout (Windows one-file runtime unpack takes ~60s).
	agyACPStartupTimeout = 90 * time.Second
	agyACPSetupTimeout   = 30 * time.Second
	agyACPCancelGrace    = 5 * time.Second
	agyACPIdleTTL        = 20 * time.Minute
	agyACPPromptTimeout  = 30 * time.Minute
)

// agyACPPromptInactivityTimeout matches t3code's 15-minute inactivity watchdog
// (paused while awaiting human permission/question or active tool execution).
var agyACPPromptInactivityTimeout = 15 * time.Minute

var agyACPAccountLeases [agyMaxSlot + 1]sync.Mutex

// agyACPPreviewEnabled is kept for compatibility; the t3code ACP engine is now the default AGY runtime.
func agyACPPreviewEnabled() bool { return true }

// agyRuntimePool holds persistent, per-session `agy acp` child processes so multi-turn
// conversations reuse warm LanguageServer/ACP processes (mirroring t3code's AcpSessionRuntime).
type agyRuntimePool struct {
	mu       sync.Mutex
	sessions map[string]*agySessionRuntime
	idleTTL  time.Duration
}

func newAGYRuntimePool() *agyRuntimePool {
	return &agyRuntimePool{
		sessions: make(map[string]*agySessionRuntime),
		idleTTL:  agyACPIdleTTL,
	}
}

func agyPoolKey(sessionID string, slot int) string {
	return fmt.Sprintf("%d:%s", slot, strings.TrimSpace(sessionID))
}

func (p *agyRuntimePool) Get(sessionID string, slot int) *agySessionRuntime {
	if p == nil || strings.TrimSpace(sessionID) == "" {
		return nil
	}
	key := agyPoolKey(sessionID, slot)
	p.mu.Lock()
	defer p.mu.Unlock()
	rt := p.sessions[key]
	if rt == nil {
		return nil
	}
	if !rt.IsAlive() {
		delete(p.sessions, key)
		return nil
	}
	return rt
}

func (p *agyRuntimePool) Put(sessionID string, slot int, rt *agySessionRuntime) {
	if p == nil || rt == nil || strings.TrimSpace(sessionID) == "" {
		return
	}
	key := agyPoolKey(sessionID, slot)
	p.mu.Lock()
	old := p.sessions[key]
	if old != nil && old != rt {
		go old.Close()
	}
	p.sessions[key] = rt
	p.mu.Unlock()
}

func (p *agyRuntimePool) Evict(sessionID string, slot int) {
	if p == nil || strings.TrimSpace(sessionID) == "" {
		return
	}
	key := agyPoolKey(sessionID, slot)
	p.mu.Lock()
	rt := p.sessions[key]
	delete(p.sessions, key)
	p.mu.Unlock()
	if rt != nil {
		rt.Close()
	}
}

func (p *agyRuntimePool) EvictIfIdle(sessionID string, slot int, expected *agySessionRuntime) bool {
	if p == nil || expected == nil || strings.TrimSpace(sessionID) == "" {
		return false
	}
	key := agyPoolKey(sessionID, slot)
	p.mu.Lock()
	rt := p.sessions[key]
	if rt != expected {
		p.mu.Unlock()
		return false
	}
	expected.mu.Lock()
	busy := expected.activeTurn != nil || expected.inUse || expected.closed
	if !busy {
		expected.closed = true
		if expected.idleTimer != nil {
			expected.idleTimer.Stop()
			expected.idleTimer = nil
		}
	}
	expected.mu.Unlock()
	if busy {
		p.mu.Unlock()
		return false
	}
	delete(p.sessions, key)
	p.mu.Unlock()
	expected.Close()
	return true
}

func (p *agyRuntimePool) Acquire(sessionID string, slot int, match func(*agySessionRuntime) bool) *agySessionRuntime {
	if p == nil || strings.TrimSpace(sessionID) == "" {
		return nil
	}
	key := agyPoolKey(sessionID, slot)
	p.mu.Lock()
	rt := p.sessions[key]
	if rt == nil {
		p.mu.Unlock()
		return nil
	}
	if match != nil && !match(rt) {
		delete(p.sessions, key)
		p.mu.Unlock()
		rt.Close()
		return nil
	}
	rt.mu.Lock()
	if rt.closed {
		rt.mu.Unlock()
		delete(p.sessions, key)
		p.mu.Unlock()
		return nil
	}
	if !rt.isConnAlive() {
		rt.closed = true
		rt.mu.Unlock()
		delete(p.sessions, key)
		p.mu.Unlock()
		rt.Close()
		return nil
	}
	rt.inUse = true
	if rt.idleTimer != nil {
		rt.idleTimer.Stop()
		rt.idleTimer = nil
	}
	rt.mu.Unlock()
	p.mu.Unlock()
	return rt
}

// EvictSlot closes every cached ACP runtime belonging to the given slot (used on logout/re-auth).
func (p *agyRuntimePool) EvictSlot(slot int) {
	if p == nil {
		return
	}
	prefix := fmt.Sprintf("%d:", slot)
	p.mu.Lock()
	var victims []*agySessionRuntime
	for k, rt := range p.sessions {
		if strings.HasPrefix(k, prefix) {
			victims = append(victims, rt)
			delete(p.sessions, k)
		}
	}
	p.mu.Unlock()
	for _, rt := range victims {
		rt.Close()
	}
}

// Close shuts down all cached AGY ACP runtimes cleanly.
func (p *agyRuntimePool) Close() {
	if p == nil {
		return
	}
	p.mu.Lock()
	victims := make([]*agySessionRuntime, 0, len(p.sessions))
	for k, rt := range p.sessions {
		victims = append(victims, rt)
		delete(p.sessions, k)
	}
	p.mu.Unlock()
	for _, rt := range victims {
		rt.Close()
	}
}

// agySessionRuntime owns one long-lived `agy acp` process + full-duplex `acpConn`.
type agySessionRuntime struct {
	slot       int
	workDir    string
	geminiHome string
	logFile    string
	binary     string

	cmd     *exec.Cmd
	cleanup func()
	conn    *acpConn

	initResult acpInitializeResult
	setup      acpSessionSetup
	nativeID   string

	mu            sync.Mutex
	activeTurn    *agyActiveTurnState
	inUse         bool
	currentModel  string
	currentMode   string
	configOptions []acpConfigOption
	mcpWaited     bool
	idleTimer     *time.Timer
	closeOnce     sync.Once
	closed        bool
	onIdleExpire  func()
}

type agyActiveTurnState struct {
	opts           RunOptions
	emit           EventEmitter
	runtimeMode    string
	seq            int64
	summary        string
	tokensIn       int64
	tokensOut      int64
	costUSD        float64
	tools          map[string]string
	toolStates     map[string]string
	nativeRequests map[string]bool
	updateSteps    *agyUpdateStepsTracker
	readRepair     *agyReadRepair
	lastActivity   atomic.Int64
	awaitingHuman  atomic.Int32
	steerMu        sync.Mutex
	steerWG        sync.WaitGroup
	steerClosed    bool
	mu             sync.Mutex
}

func (s *agyActiveTurnState) touch() {
	if s != nil {
		s.lastActivity.Store(time.Now().UnixNano())
	}
}

func (s *agyActiveTurnState) hasRunningTool() bool {
	if s == nil {
		return false
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	for _, st := range s.toolStates {
		if st == "pending" || st == "in_progress" {
			return true
		}
	}
	return false
}

// beginSteer admits one asynchronous steer reply before the final drain
// closes admission. Keeping the admission transition separate from the
// WaitGroup prevents Add from racing with Wait when the prompt returns while
// a concurrent steer request is still entering the callback.
func (s *agyActiveTurnState) beginSteer() bool {
	if s == nil {
		return false
	}
	s.steerMu.Lock()
	defer s.steerMu.Unlock()
	if s.steerClosed {
		return false
	}
	s.steerWG.Add(1)
	return true
}

func (s *agyActiveTurnState) closeSteersAndWait() {
	if s == nil {
		return
	}
	s.steerMu.Lock()
	s.steerClosed = true
	s.steerMu.Unlock()
	s.steerWG.Wait()
}

func (s *agyActiveTurnState) nextEvent(kind string, payload map[string]any) {
	if s == nil || s.emit == nil {
		return
	}
	s.mu.Lock()
	s.seq++
	seq := s.seq
	s.mu.Unlock()
	s.emit(newTranscriptEvent(s.opts.SessionID, seq, kind, payload, time.Now().UTC()))
}

func (s *agyActiveTurnState) emitText(kind, text string) {
	text = protocol.RedactText(text)
	for len(text) > 0 {
		n := min(len(text), 8192)
		for n < len(text) && !utf8.RuneStart(text[n]) {
			n--
		}
		if n == 0 {
			n = len(text)
		}
		part := text[:n]
		text = text[n:]
		s.nextEvent(kind, map[string]any{"text": part})
		if kind == "assistant_delta" {
			s.mu.Lock()
			if len(s.summary) < 16*1024 {
				s.summary = acpBoundText(s.summary+part, 16*1024)
			}
			s.mu.Unlock()
		}
	}
}

func (rt *agySessionRuntime) isConnAlive() bool {
	if rt == nil || rt.conn == nil {
		return false
	}
	select {
	case <-rt.conn.Closed():
		return false
	default:
		return true
	}
}

func (rt *agySessionRuntime) IsAlive() bool {
	if rt == nil || rt.conn == nil {
		return false
	}
	rt.mu.Lock()
	closed := rt.closed
	rt.mu.Unlock()
	if closed {
		return false
	}
	return rt.isConnAlive()
}

func (rt *agySessionRuntime) Close() {
	if rt == nil {
		return
	}
	rt.closeOnce.Do(func() {
		rt.mu.Lock()
		rt.closed = true
		if rt.idleTimer != nil {
			rt.idleTimer.Stop()
			rt.idleTimer = nil
		}
		rt.mu.Unlock()

		if rt.conn != nil {
			rt.conn.Close()
		}
		if rt.cleanup != nil {
			rt.cleanup()
		}
		if rt.cmd != nil {
			_ = rt.cmd.Wait()
		}
		if rt.logFile != "" {
			_ = os.Remove(rt.logFile)
		}
	})
}

func (rt *agySessionRuntime) stopIdleTimer() {
	rt.mu.Lock()
	if rt.idleTimer != nil {
		rt.idleTimer.Stop()
		rt.idleTimer = nil
	}
	rt.mu.Unlock()
}

func (rt *agySessionRuntime) resetIdleTimer(ttl time.Duration, onExpire func()) {
	if ttl <= 0 {
		return
	}
	rt.mu.Lock()
	defer rt.mu.Unlock()
	if rt.closed {
		return
	}
	if rt.idleTimer != nil {
		rt.idleTimer.Stop()
	}
	rt.onIdleExpire = onExpire
	rt.idleTimer = time.AfterFunc(ttl, func() {
		rt.mu.Lock()
		busy := rt.activeTurn != nil || rt.inUse || rt.closed
		cb := rt.onIdleExpire
		rt.mu.Unlock()
		if busy {
			return
		}
		// Keep warm if background subagents or unread wakes are still active.
		if rt.nativeID != "" && (readAntigravityPendingReply(rt.geminiHome, rt.nativeID) || hasAntigravityChildrenAtWork(rt.geminiHome, rt.nativeID)) {
			rt.resetIdleTimer(ttl, cb)
			return
		}
		if cb != nil {
			cb()
		} else {
			rt.Close()
		}
	})
}

// spawnAGYSessionRuntime starts a new `agy acp` process, performs `initialize`,
// eager `authenticate` (when advertised), and `session/new` or exact `session/resume`.
func spawnAGYSessionRuntime(ctx context.Context, slot int, opts RunOptions) (*agySessionRuntime, error) {
	if opts.NativeID != "" && !validACPIdentity(opts.NativeID) {
		return nil, acpError("invalid_session_identity")
	}

	profile, env, err := PrepareAGYProfile(slot)
	if err != nil {
		return nil, acpError("profile_unavailable")
	}

	// Missing/unknown native authentication is a user action; fail closed before spawning when no token exists
	// on isolated slots (slot 0 may rely on OS keyring when no isolated token file is present).
	if slot > 0 {
		if logged, _ := inspectAGYSlotAuth(profile.HomeDir); !logged {
			return nil, acpError("native_auth_required")
		}
	}

	var logFile string
	if len(readAntigravityProfileMCPNames(profile.GeminiHome)) > 0 {
		logDir := filepath.Join(profile.ACPDir, "log")
		if os.MkdirAll(logDir, 0o700) == nil {
			logFile = filepath.Join(logDir, fmt.Sprintf("acp-server-agf-%s.log", uuid.NewString()))
		}
	}

	bin := ResolveAGYBinary()
	args := BuildAGYACPSpawnArgs(profile.GeminiHome, logFile)
	cmd := exec.Command(bin, args...)
	procutil.HideConsoleWindow(cmd)
	cmd.WaitDelay = time.Second
	if strings.TrimSpace(opts.WorkDir) != "" {
		cmd.Dir = opts.WorkDir
	}
	cmd.Env = env
	prepareACPProcess(cmd)

	stdout, err := cmd.StdoutPipe()
	if err != nil {
		return nil, acpError("start_failed")
	}
	stdin, err := cmd.StdinPipe()
	if err != nil {
		_ = stdout.Close()
		return nil, acpError("start_failed")
	}
	stderr, err := cmd.StderrPipe()
	if err != nil {
		_ = stdout.Close()
		_ = stdin.Close()
		return nil, acpError("start_failed")
	}

	if err = cmd.Start(); err != nil {
		_ = stdout.Close()
		_ = stdin.Close()
		_ = stderr.Close()
		return nil, acpError("start_failed")
	}

	cleanup, err := ownACPProcess(cmd)
	if err != nil {
		_ = cmd.Process.Kill()
		_ = cmd.Wait()
		return nil, acpError("process_ownership_failed")
	}

	rt := &agySessionRuntime{
		slot:       slot,
		workDir:    opts.WorkDir,
		geminiHome: profile.GeminiHome,
		logFile:    logFile,
		binary:     bin,
		cmd:        cmd,
		cleanup:    cleanup,
	}

	var earlyMu sync.Mutex
	var earlyUpdates []acpFrame
	var sessionReady bool

	rt.conn = newACPConn(stdout, stdin, stderr, acpConnOptions{
		OnNotification: func(f acpFrame) {
			earlyMu.Lock()
			ready := sessionReady
			if !ready && f.Method == "session/update" {
				if len(earlyUpdates) < 32 {
					earlyUpdates = append(earlyUpdates, f)
				}
				earlyMu.Unlock()
				return
			}
			earlyMu.Unlock()
			rt.handleNotification(f)
		},
		OnRequest: func(reqCtx context.Context, f acpFrame) (any, error) {
			return rt.handleServerRequest(reqCtx, f)
		},
	})

	// 1. Handshake: initialize (90s timeout for Windows one-file unpack).
	initCtx, initCancel := context.WithTimeout(ctx, agyACPStartupTimeout)
	defer initCancel()

	initRaw, err := rt.conn.Call(initCtx, "initialize", map[string]any{
		"protocolVersion": 1,
		"clientInfo": map[string]string{
			"name":    "agent-fleet",
			"title":   "Agent Fleet",
			"version": "6",
		},
		"clientCapabilities": map[string]any{
			// Advertising readTextFile=true, writeTextFile=false preserves native diff edits (t3code pattern).
			"fs": map[string]bool{
				"readTextFile":  true,
				"writeTextFile": false,
			},
			"terminal": false,
		},
	})
	if err != nil {
		rt.Close()
		if isAntigravitySignInRequiredError(err) {
			return nil, acpError("native_auth_required")
		}
		return nil, err
	}
	if json.Unmarshal(initRaw, &rt.initResult) != nil || rt.initResult.ProtocolVersion < 1 {
		rt.Close()
		return nil, acpError("protocol_version_unsupported")
	}
	if !antigravityServesAllClients(rt.initResult.AgentInfo.Version) {
		rt.Close()
		return nil, fmt.Errorf("agy_acp_runtime_unsupported: Antigravity %s requires 1.5.1 or newer", rt.initResult.AgentInfo.Version)
	}

	// 2. Eager authenticate (t3code pattern: agy selects its credential source from the auth method).
	// Only invoked when the agent advertises authMethods so lightweight test peers without authMethods work cleanly.
	if len(rt.initResult.AuthMethods) > 0 {
		authMethod := string(profile.Auth.AuthMethod)
		if authMethod == "" {
			authMethod = string(AGYAuthOAuthPersonal)
		}
		advertised := false
		for _, m := range rt.initResult.AuthMethods {
			if m.ID == authMethod {
				advertised = true
				break
			}
		}
		if advertised {
			authCtx, authCancel := context.WithTimeout(ctx, agyACPSetupTimeout)
			_, authErr := rt.conn.Call(authCtx, "authenticate", map[string]any{
				"methodId": authMethod,
			})
			authCancel()
			if authErr != nil {
				rt.Close()
				if isAntigravitySignInRequiredError(authErr) {
					return nil, acpError("native_auth_required")
				}
				return nil, authErr
			}
		}
	}

	// 3. Open session: session/new or exact session/resume (never falls back to session/new on resume error).
	setupCtx, setupCancel := context.WithTimeout(ctx, agyACPSetupTimeout)
	defer setupCancel()

	sessionParams := map[string]any{
		"cwd":        opts.WorkDir,
		"mcpServers": []any{},
	}
	method := "session/new"
	if opts.NativeID != "" {
		if !acpObject(rt.initResult.AgentCapabilities.SessionCapabilities.Resume) {
			rt.Close()
			return nil, acpError("resume_unsupported")
		}
		method = "session/resume"
		sessionParams["sessionId"] = opts.NativeID
	}

	setupRaw, err := rt.conn.Call(setupCtx, method, sessionParams)
	if err != nil {
		rt.Close()
		if isAntigravitySignInRequiredError(err) {
			return nil, acpError("native_auth_required")
		}
		return nil, err
	}
	if json.Unmarshal(setupRaw, &rt.setup) != nil {
		rt.Close()
		return nil, acpError("invalid_session")
	}
	if opts.NativeID != "" {
		if rt.setup.SessionID != "" && rt.setup.SessionID != opts.NativeID {
			rt.Close()
			return nil, acpError("session_mismatch")
		}
		rt.setup.SessionID = opts.NativeID
	}
	if !validACPIdentity(rt.setup.SessionID) {
		rt.Close()
		return nil, acpError("invalid_session_identity")
	}

	rt.nativeID = rt.setup.SessionID
	rt.currentModel = rt.setup.Models.Current
	if rt.currentModel == "" {
		for _, opt := range rt.setup.ConfigOptions {
			if (opt.ID == "model" || opt.Category == "model") && opt.CurrentValue != "" {
				rt.currentModel = opt.CurrentValue
				break
			}
		}
	}
	rt.currentMode = rt.setup.Modes.Current
	rt.configOptions = rt.setup.ConfigOptions

	earlyMu.Lock()
	sessionReady = true
	queued := earlyUpdates
	earlyUpdates = nil
	earlyMu.Unlock()
	for _, f := range queued {
		rt.handleNotification(f)
	}

	return rt, nil
}

// RunTurn executes one turn against the live persistent ACP session, applying any
// updated model/mode/effort settings and supporting mid-turn prompt steering.
