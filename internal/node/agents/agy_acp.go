package agents

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"time"
	"unicode"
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
func (rt *agySessionRuntime) RunTurn(ctx context.Context, opts RunOptions, emit EventEmitter) (RunResult, *AGYTurnFailure, error) {
	rt.stopIdleTimer()

	res := RunResult{
		NativeID:    rt.nativeID,
		WorkDir:     opts.WorkDir,
		AccountSlot: rt.slot,
		Model:       rt.currentModel,
	}

	// Wait once for profile MCP servers on the first turn (cancellable).
	rt.mu.Lock()
	needMCPWait := !rt.mcpWaited && rt.logFile != ""
	rt.mu.Unlock()
	if needMCPWait {
		waitForAntigravityProfileMCPServers(ctx, rt.geminiHome, rt.logFile)
		if ctx.Err() != nil {
			return res, nil, ctx.Err()
		}
		rt.mu.Lock()
		rt.mcpWaited = true
		rt.mu.Unlock()
	}

	// Apply live model / mode / thought_level selection without restarting the process.
	if err := rt.applyTurnConfiguration(ctx, opts); err != nil {
		return res, nil, err
	}
	rt.mu.Lock()
	res.Model = rt.currentModel
	rt.mu.Unlock()

	turnState := &agyActiveTurnState{
		opts:           opts,
		emit:           emit,
		runtimeMode:    normalizeAGYRuntimeMode(opts.Mode),
		seq:            opts.StartSeq,
		tools:          make(map[string]string),
		toolStates:     make(map[string]string),
		nativeRequests: make(map[string]bool),
		updateSteps:    newAGYUpdateStepsTracker(),
		readRepair:     newAGYReadRepair(),
	}
	turnState.touch()

	rt.mu.Lock()
	rt.activeTurn = turnState
	rt.mu.Unlock()
	defer func() {
		rt.mu.Lock()
		if rt.activeTurn == turnState {
			rt.activeTurn = nil
		}
		rt.mu.Unlock()
	}()

	// Wire real mid-turn ACP active steer (agy >= 1.5.0 accepts concurrent session/prompt as steer).
	// Uses CallAsync so SteerSession proves wire delivery immediately without blocking on full turn completion.
	if opts.onLiveSteer != nil && antigravitySteersWithPrompt(rt.initResult) {
		opts.onLiveSteer(func(_ context.Context, steerText string) error {
			if !rt.IsAlive() {
				return acpError("transport_closed")
			}
			if !turnState.beginSteer() {
				return acpError("turn_complete")
			}
			turnState.touch()
			replyCh, steerErr := rt.conn.CallAsync("session/prompt", map[string]any{
				"sessionId": rt.nativeID,
				"prompt": []any{
					map[string]string{"type": "text", "text": steerText},
				},
			})
			if steerErr != nil {
				turnState.steerWG.Done()
				return steerErr
			}
			go func() {
				defer turnState.steerWG.Done()
				select {
				case <-replyCh:
					turnState.touch()
				case <-rt.conn.Closed():
				}
			}()
			return nil
		})
	}

	// Snapshot SQLite step baseline before prompt to detect silent upstream API failures (t3code TurnOutcome).
	outcomeWatcher := watchAGYPromptOutcome(rt.geminiHome, rt.nativeID)

	turnState.nextEvent("status", map[string]any{
		"status":     "running",
		"session_id": rt.nativeID,
		"model":      res.Model,
	})

	promptCtx, promptCancel := context.WithTimeout(context.WithoutCancel(ctx), agyACPPromptTimeout)
	defer promptCancel()

	promptDone := make(chan struct{})
	var inactivityTimedOut atomic.Bool
	go func() {
		select {
		case <-ctx.Done():
			notifyCtx, stopNotify := context.WithTimeout(context.Background(), 500*time.Millisecond)
			_ = rt.conn.Notify(notifyCtx, "session/cancel", map[string]string{"sessionId": rt.nativeID})
			stopNotify()
			// Give agy graceful time to answer the prompt with `cancelled` (t3code cancelBehavior: "wait-for-prompt").
			select {
			case <-promptDone:
			case <-time.After(agyACPCancelGrace):
				promptCancel()
				rt.Close()
			}
		case <-promptDone:
		}
	}()

	// Activity-aware 15-minute inactivity watchdog (mirrors t3code promptInactivityTimeout: "15 minutes").
	if inactivityLimit := agyACPPromptInactivityTimeout; inactivityLimit > 0 {
		go func() {
			checkInterval := min(inactivityLimit/4, 30*time.Second)
			if checkInterval < 10*time.Millisecond {
				checkInterval = 10 * time.Millisecond
			}
			ticker := time.NewTicker(checkInterval)
			defer ticker.Stop()
			for {
				select {
				case <-promptDone:
					return
				case <-ticker.C:
					if turnState.awaitingHuman.Load() > 0 || turnState.hasRunningTool() {
						turnState.touch()
						continue
					}
					last := time.Unix(0, turnState.lastActivity.Load())
					if time.Since(last) >= inactivityLimit {
						inactivityTimedOut.Store(true)
						notifyCtx, stopNotify := context.WithTimeout(context.Background(), 500*time.Millisecond)
						_ = rt.conn.Notify(notifyCtx, "session/cancel", map[string]string{"sessionId": rt.nativeID})
						stopNotify()
						promptCancel()
						rt.Close()
						return
					}
				}
			}
		}()
	}

	raw, callErr := rt.conn.Call(promptCtx, "session/prompt", map[string]any{
		"sessionId": rt.nativeID,
		"prompt": []any{
			map[string]string{"type": "text", "text": opts.Prompt},
		},
	})
	close(promptDone)

	// Wait briefly for any concurrent mid-turn steer prompts to settle before draining notifications.
	steerDone := make(chan struct{})
	go func() { turnState.closeSteersAndWait(); close(steerDone) }()
	select {
	case <-steerDone:
	case <-time.After(5 * time.Second):
	}

	// Drain any notifications queued before the prompt response so all deltas/tool results are emitted.
	drainCtx, drainCancel := context.WithTimeout(context.Background(), 2*time.Second)
	rt.conn.DrainNotifications(drainCtx)
	drainCancel()

	turnState.mu.Lock()
	res.Summary = protocol.RedactText(turnState.summary)
	res.TokensIn = turnState.tokensIn
	res.TokensOut = turnState.tokensOut
	res.CostUSD = turnState.costUSD
	turnState.mu.Unlock()

	if executedModel := readAntigravityExecutedModel(rt.geminiHome, rt.nativeID); executedModel != "" {
		res.Model = executedModel
	}

	if inactivityTimedOut.Load() {
		return res, nil, acpError("prompt_inactivity_timeout")
	}
	if ctx.Err() != nil {
		return res, nil, ctx.Err()
	}
	if callErr != nil {
		if isAntigravitySignInRequiredError(callErr) {
			return res, nil, acpError("native_auth_required")
		}
		if safeMsg := safeAGYErrorMessage(callErr); safeMsg != "" {
			return res, nil, errors.New(safeMsg)
		}
		return res, nil, callErr
	}

	var promptRes struct {
		StopReason string `json:"stopReason"`
	}
	if json.Unmarshal(raw, &promptRes) != nil {
		return res, nil, acpError("turn_incomplete")
	}

	// Mirror t3code's AntigravityTurnOutcome.ts: catch silent 429/QUOTA_EXHAUSTED/403/5xx disguised as end_turn.
	if failure := outcomeWatcher.Check(promptRes.StopReason, time.Now().UTC()); failure != nil {
		turnState.nextEvent("error", map[string]any{
			"class":            failure.Class,
			"code":             failure.Code,
			"message":          protocol.RedactText(failure.Message),
			"retryable":        failure.Retryable,
			"thread_broken":    failure.ThreadBroken,
			"reset_at":         failure.ResetAt,
			"verification_url": failure.VerificationURL,
		})
		return res, failure, failure
	}

	if promptRes.StopReason != "end_turn" && promptRes.StopReason != "" {
		if promptRes.StopReason == "cancelled" {
			return res, nil, context.Canceled
		}
		return res, nil, acpError("turn_incomplete")
	}

	turnState.nextEvent("status", map[string]any{
		"status":     string(protocol.StatusIdle),
		"session_id": rt.nativeID,
		"model":      res.Model,
	})
	return res, nil, nil
}

func (rt *agySessionRuntime) applyTurnConfiguration(ctx context.Context, opts RunOptions) error {
	rt.mu.Lock()
	cfgOpts := append([]acpConfigOption(nil), rt.configOptions...)
	curModel := rt.currentModel
	curMode := rt.currentMode
	availModels := rt.setup.Models.Available
	availModes := make([]string, 0, len(rt.setup.Modes.Available))
	for _, m := range rt.setup.Modes.Available {
		availModes = append(availModes, m.ID)
	}
	rt.mu.Unlock()

	callSetup := func(method string, params map[string]any) error {
		cCtx, cancel := context.WithTimeout(ctx, agyACPSetupTimeout)
		defer cancel()
		_, err := rt.conn.Call(cCtx, method, params)
		return err
	}

	// 1. Model selection (supports 1.4/1.5 configOptions, legacy 1.3 model IDs, and set_model fallback).
	if targetModel := strings.TrimSpace(opts.Model); targetModel != "" && !strings.EqualFold(targetModel, curModel) {
		applied := false
		for _, opt := range cfgOpts {
			if opt.ID != "model" && opt.Category != "model" {
				continue
			}
			choices := flattenACPConfigOptions(opt)
			listed := make([]string, 0, len(choices))
			matchedValue := ""
			for _, c := range choices {
				listed = append(listed, c.Value)
				if c.Value == targetModel {
					matchedValue = c.Value
					break
				}
			}
			if matchedValue == "" {
				for _, c := range choices {
					if strings.EqualFold(c.Value, targetModel) || strings.EqualFold(strings.TrimSpace(c.Name), targetModel) {
						matchedValue = c.Value
						break
					}
				}
			}
			if matchedValue == "" && legacyAntigravityFamily(listed, targetModel) != "" {
				matchedValue = targetModel
			}
			if matchedValue != "" {
				if !strings.EqualFold(matchedValue, curModel) {
					if err := callSetup("session/set_config_option", map[string]any{
						"sessionId": rt.nativeID,
						"configId":  opt.ID,
						"value":     matchedValue,
					}); err != nil {
						return err
					}
				}
				rt.mu.Lock()
				rt.currentModel = matchedValue
				rt.mu.Unlock()
				applied = true
				break
			}
		}
		if !applied && len(availModels) > 0 {
			matchedID := ""
			for _, m := range availModels {
				if m.ID == targetModel {
					matchedID = m.ID
					break
				}
			}
			if matchedID == "" {
				for _, m := range availModels {
					if strings.EqualFold(m.ID, targetModel) || strings.EqualFold(strings.TrimSpace(m.Name), targetModel) {
						matchedID = m.ID
						break
					}
				}
			}
			if matchedID != "" {
				if !strings.EqualFold(matchedID, curModel) {
					if err := callSetup("session/set_model", map[string]any{
						"sessionId": rt.nativeID,
						"modelId":   matchedID,
					}); err != nil {
						return err
					}
				}
				rt.mu.Lock()
				rt.currentModel = matchedID
				rt.mu.Unlock()
				applied = true
			}
		}
		if !applied && (len(cfgOpts) > 0 || len(availModels) > 0) {
			return acpError("configuration_unavailable")
		}
	}

	// 2. Session Mode selection (t3code rule: never send `yolo`/`auto_edit` directly to agy; keep in `default` and enforce client-side).
	if strings.TrimSpace(opts.Mode) != "" {
		// Collect available modes from configOptions or modes.availableModes.
		for _, opt := range cfgOpts {
			if opt.Category == "mode" {
				for _, c := range flattenACPConfigOptions(opt) {
					availModes = append(availModes, c.Value)
				}
			}
		}
		if sessionMode, shouldSet := antigravitySessionMode(opts.Mode, availModes); shouldSet && sessionMode != "" && sessionMode != curMode {
			applied := false
			for _, opt := range cfgOpts {
				if opt.Category != "mode" {
					continue
				}
				for _, c := range flattenACPConfigOptions(opt) {
					if c.Value == sessionMode && validACPIdentity(opt.ID) {
						if err := callSetup("session/set_config_option", map[string]any{
							"sessionId": rt.nativeID,
							"configId":  opt.ID,
							"value":     sessionMode,
						}); err != nil {
							return err
						}
						rt.mu.Lock()
						rt.currentMode = sessionMode
						rt.mu.Unlock()
						applied = true
						break
					}
				}
			}
			if !applied {
				for _, id := range availModes {
					if id == sessionMode {
						if err := callSetup("session/set_mode", map[string]any{
							"sessionId": rt.nativeID,
							"modeId":    sessionMode,
						}); err != nil {
							return err
						}
						rt.mu.Lock()
						rt.currentMode = sessionMode
						rt.mu.Unlock()
						applied = true
						break
					}
				}
			}
			if !applied && len(availModes) > 0 {
				return acpError("configuration_unavailable")
			}
		}
	}

	// 3. Effort / thought_level selection.
	if targetEffort := strings.TrimSpace(opts.Effort); targetEffort != "" {
		for _, opt := range cfgOpts {
			if opt.Category != "thought_level" {
				continue
			}
			for _, c := range flattenACPConfigOptions(opt) {
				if strings.EqualFold(c.Value, targetEffort) && validACPIdentity(opt.ID) {
					if err := callSetup("session/set_config_option", map[string]any{
						"sessionId": rt.nativeID,
						"configId":  opt.ID,
						"value":     c.Value,
					}); err != nil {
						return err
					}
					break
				}
			}
		}
	}
	return nil
}

func (rt *agySessionRuntime) handleNotification(f acpFrame) {
	if f.Method != "session/update" {
		return
	}
	var p acpSessionUpdateParams
	if json.Unmarshal(f.Params, &p) != nil || (rt.nativeID != "" && p.SessionID != rt.nativeID) {
		return
	}
	var u acpSessionUpdate
	if json.Unmarshal(p.Update, &u) != nil {
		return
	}

	// Keep live config/mode state updated even between turns.
	if u.Kind == "config_options_update" && len(u.ConfigOptions) > 0 {
		rt.mu.Lock()
		rt.configOptions = u.ConfigOptions
		for _, opt := range u.ConfigOptions {
			if (opt.ID == "model" || opt.Category == "model") && opt.CurrentValue != "" {
				rt.currentModel = opt.CurrentValue
			}
		}
		rt.mu.Unlock()
		return
	}
	if u.Kind == "current_mode_update" && u.CurrentModeID != "" {
		rt.mu.Lock()
		rt.currentMode = u.CurrentModeID
		rt.mu.Unlock()
		return
	}

	rt.mu.Lock()
	turn := rt.activeTurn
	rt.mu.Unlock()
	if turn == nil {
		return
	}

	rt.dispatchSessionUpdate(turn, p.SessionID, u)
}

func (rt *agySessionRuntime) dispatchSessionUpdate(turn *agyActiveTurnState, sessionID string, u acpSessionUpdate) {
	turn.touch()
	switch u.Kind {
	case "agent_message_chunk", "agent_thought_chunk", "user_message_chunk":
		var c struct {
			Type string `json:"type"`
			Text string `json:"text"`
		}
		if json.Unmarshal(u.Content, &c) != nil || c.Type != "text" {
			return
		}
		kind := "assistant_delta"
		if u.Kind == "agent_thought_chunk" {
			kind = "thinking"
		} else if u.Kind == "user_message_chunk" {
			kind = "user_message"
		}
		turn.emitText(kind, c.Text)

	case "tool_call", "tool_call_update":
		if !validACPIdentity(u.CallID) {
			return
		}
		// 1. Repair agy's subagent `client_view_file` bug.
		u = turn.readRepair.Repair(sessionID, u)

		// 2. Convert agy's `Run update_steps` tool calls into standard `plan_update` events.
		if intercepted, entries := turn.updateSteps.Intercept(sessionID, u); intercepted {
			if len(entries) > 0 {
				turn.nextEvent("plan_update", map[string]any{"plan": entries})
			}
			return
		}

		// 3. Normalize tool call fields (fix non-zero exitCode, extract command/cwd/subagent).
		norm := normalizeAntigravityToolCall(u)

		turn.mu.Lock()
		id, known := turn.tools[u.CallID]
		if !known {
			if len(turn.tools) >= 256 {
				turn.mu.Unlock()
				return
			}
			id = uuid.NewString()
			turn.tools[u.CallID] = id
		}
		if norm.Status != "" {
			turn.toolStates[u.CallID] = norm.Status
		} else if !known {
			turn.toolStates[u.CallID] = "pending"
		}
		turn.mu.Unlock()

		kind := "tool_call"
		if u.Kind == "tool_call_update" && known {
			kind = "tool_update"
		}
		if norm.Status == "completed" || norm.Status == "failed" {
			kind = "tool_result"
		}

		payload := map[string]any{
			"call_id":   id,
			"tool_name": norm.Title,
			"status":    norm.Status,
		}
		if norm.Kind != "" {
			payload["kind"] = norm.Kind
		}
		if norm.Command != "" {
			payload["command"] = norm.Command
		}
		if norm.Cwd != "" {
			payload["cwd"] = norm.Cwd
		}
		if norm.ExitCode != nil {
			payload["exit_code"] = *norm.ExitCode
		}
		if len(u.RawInput) > 0 {
			payload["arguments"] = sanitizeAGYToolPayload(u.RawInput)
		}
		if norm.Output != "" {
			payload["result"] = norm.Output
		} else if len(u.RawOutput) > 0 {
			payload["result"] = sanitizeAGYToolPayload(u.RawOutput)
		} else if len(u.Content) > 0 {
			payload["result"] = sanitizeAGYToolPayload(u.Content)
		}
		turn.nextEvent(kind, payload)

		if norm.IsSubagent && norm.Subagent != nil {
			turn.nextEvent("subagent", norm.Subagent)
		}

	case "plan":
		turn.nextEvent("plan_update", map[string]any{"plan": acpVisibleValue(u.Entries)})

	case "usage_update":
		var inTok, outTok int64
		var cost float64
		if u.InputTokens != nil {
			inTok = *u.InputTokens
		} else if u.PromptTokens != nil {
			inTok = *u.PromptTokens
		}
		if u.OutputTokens != nil {
			outTok = *u.OutputTokens
		} else if u.ResponseTokens != nil {
			outTok = *u.ResponseTokens
		}
		if len(u.Usage) > 0 {
			var um map[string]any
			if json.Unmarshal(u.Usage, &um) == nil {
				if inTok == 0 {
					inTok = extractInt64Any(um, "inputTokens", "input_tokens", "promptTokens", "prompt_tokens")
				}
				if outTok == 0 {
					outTok = extractInt64Any(um, "outputTokens", "output_tokens", "responseTokens", "response_tokens")
				}
			}
		}
		if len(u.Cost) > 0 {
			var cm struct {
				Amount float64 `json:"amount"`
			}
			if json.Unmarshal(u.Cost, &cm) == nil && cm.Amount > 0 {
				cost = cm.Amount
			}
		}
		if inTok > 0 || outTok > 0 || cost > 0 {
			turn.mu.Lock()
			turn.tokensIn += inTok
			turn.tokensOut += outTok
			turn.costUSD += cost
			turn.mu.Unlock()
			turn.nextEvent("usage", map[string]any{
				"tokens_in":  inTok,
				"tokens_out": outTok,
				"cost_usd":   cost,
			})
		}
	}
}

func (rt *agySessionRuntime) handleServerRequest(ctx context.Context, f acpFrame) (any, error) {
	rt.mu.Lock()
	turn := rt.activeTurn
	rt.mu.Unlock()

	switch f.Method {
	case "fs/read_text_file":
		var req acpReadTextFileParams
		if json.Unmarshal(f.Params, &req) != nil {
			return nil, &acpRPCError{Code: -32602, Message: "invalid fs/read_text_file params"}
		}
		allowedRoots := []string{rt.workDir}
		content, err := readAntigravityClientTextFile(rt.workDir, allowedRoots, req)
		if turn != nil {
			if sid, callID, completed := turn.readRepair.Attempted(req.Path, err == nil); completed {
				rt.dispatchSessionUpdate(turn, sid, acpSessionUpdate{
					Kind:   "tool_call_update",
					CallID: callID,
					Status: "completed",
				})
			}
		}
		if err != nil {
			return nil, err
		}
		return map[string]any{"content": content}, nil

	case "session/request_permission":
		return rt.handlePermissionRequest(ctx, turn, f)

	case "elicitation/create":
		return rt.handleElicitationRequest(ctx, turn, f)

	default:
		return nil, nil
	}
}

func (rt *agySessionRuntime) handlePermissionRequest(ctx context.Context, turn *agyActiveTurnState, f acpFrame) (any, error) {
	cancelled := map[string]any{"outcome": map[string]any{"outcome": "cancelled"}}
	var p acpRequestPermissionParams
	if json.Unmarshal(f.Params, &p) != nil || (rt.nativeID != "" && p.SessionID != rt.nativeID) {
		return nil, &acpRPCError{Code: -32602, Message: "session_mismatch"}
	}
	if turn == nil {
		return cancelled, nil
	}

	reqKey := string(f.ID)
	turn.mu.Lock()
	if len(f.ID) == 0 || len(f.ID) > 258 || turn.nativeRequests[reqKey] || len(turn.nativeRequests) >= 256 {
		turn.mu.Unlock()
		return nil, &acpRPCError{Code: -32602, Message: "invalid_permission"}
	}
	turn.nativeRequests[reqKey] = true
	turn.mu.Unlock()

	// Enforce live client permission policy (t3code pattern: yolo/auto-accept-edits with workspace containment).
	if antigravityPermissionDisposition(turn.runtimeMode, rt.workDir, p) == "allow" {
		if optID, ok := selectAllowOnceOption(p.Options); ok {
			return map[string]any{"outcome": map[string]any{"outcome": "selected", "optionId": optID}}, nil
		}
	}

	if turn.opts.RequestQuestion == nil || len(p.Options) == 0 || len(p.Options) > 16 {
		return cancelled, nil
	}

	isUserInput := isAntigravityUserInputRequest(p)
	header := "Agent permission"
	delivery := "native_permission"
	prompt := antigravityApprovalPrompt(p)
	if isUserInput {
		header = "Question"
		delivery = "native_question"
		prompt = strings.TrimSpace(p.ToolCall.Title)
		if prompt == "" {
			prompt = "Choose an option."
		}
	} else if prompt == "" {
		prompt = "Agent requests permission"
	}

	req := protocol.QuestionRequestPayload{
		RequestID:  uuid.NewString(),
		SessionID:  turn.opts.SessionID,
		CommandID:  turn.opts.CommandID,
		Header:     header,
		Prompt:     protocol.RedactText(acpBoundText(prompt, 512)),
		TimeoutSec: 300,
		CreatedAt:  time.Now().UTC(),
		Delivery:   delivery,
	}

	native := make(map[string]string, len(p.Options))
	seenOptions := make(map[string]bool, len(p.Options))
	for i, o := range p.Options {
		if !validACPIdentity(o.OptionID) || strings.TrimSpace(o.Name) == "" || seenOptions[o.OptionID] {
			return nil, &acpRPCError{Code: -32602, Message: "invalid_permission"}
		}
		seenOptions[o.OptionID] = true
		id := string(rune('a' + i))
		native[id] = o.OptionID
		qOpt := protocol.QuestionOption{
			ID:    id,
			Label: protocol.RedactText(acpBoundText(o.Name, 160)),
		}
		if warn := antigravitySecurityWarning(o); warn != "" {
			qOpt.Description = protocol.RedactText(warn)
		}
		req.Options = append(req.Options, qOpt)
	}

	answerCtx, cancel := context.WithTimeout(ctx, 5*time.Minute)
	defer cancel()
	turn.awaitingHuman.Add(1)
	ans, err := turn.opts.RequestQuestion(answerCtx, req)
	turn.awaitingHuman.Add(-1)
	turn.touch()
	if err != nil || answerCtx.Err() != nil || ans.Dismissed ||
		ans.SessionID != req.SessionID || ans.RequestID != req.RequestID || ans.CommandID != req.CommandID ||
		len(ans.SelectedOptionIDs) != 1 {
		return cancelled, nil
	}
	if ans.Answer != "" {
		allowedLabel := ""
		for _, o := range req.Options {
			if o.ID == ans.SelectedOptionIDs[0] {
				allowedLabel = o.Label
			}
		}
		if ans.Answer != allowedLabel {
			return cancelled, nil
		}
	}
	selected, ok := native[ans.SelectedOptionIDs[0]]
	if !ok {
		return cancelled, nil
	}
	return map[string]any{"outcome": map[string]any{"outcome": "selected", "optionId": selected}}, nil
}

func (rt *agySessionRuntime) handleElicitationRequest(ctx context.Context, turn *agyActiveTurnState, f acpFrame) (any, error) {
	declined := map[string]any{"action": "cancel"}
	var params acpElicitationParams
	if json.Unmarshal(f.Params, &params) != nil {
		return declined, nil
	}
	if turn == nil || turn.opts.RequestQuestion == nil {
		return declined, nil
	}
	fields, ok := extractAntigravityElicitationFields(params)
	if !ok {
		return declined, nil
	}

	content := make(map[string]any, len(fields))
	for i, field := range fields {
		req := protocol.QuestionRequestPayload{
			RequestID:     uuid.NewString(),
			SessionID:     turn.opts.SessionID,
			CommandID:     turn.opts.CommandID,
			Header:        fmt.Sprintf("Question %d", i+1),
			Prompt:        protocol.RedactText(acpBoundText(field.Title, 512)),
			Options:       field.Options,
			AllowFreeform: field.AllowOther,
			TimeoutSec:    300,
			CreatedAt:     time.Now().UTC(),
			Delivery:      "native_question",
		}
		answerCtx, cancel := context.WithTimeout(ctx, 5*time.Minute)
		turn.awaitingHuman.Add(1)
		ans, err := turn.opts.RequestQuestion(answerCtx, req)
		turn.awaitingHuman.Add(-1)
		turn.touch()
		ctxErr := answerCtx.Err()
		cancel()
		if err != nil || ctxErr != nil || ans.Dismissed ||
			ans.SessionID != req.SessionID || ans.RequestID != req.RequestID {
			return declined, nil
		}
		if field.MultiSelect {
			knownVals := make(map[string]bool, len(field.Options))
			for _, o := range field.Options {
				knownVals[o.ID] = true
			}
			var selected, extra []string
			for _, id := range ans.SelectedOptionIDs {
				if knownVals[id] {
					selected = append(selected, id)
				} else if strings.TrimSpace(id) != "" {
					extra = append(extra, id)
				}
			}
			if strings.TrimSpace(ans.Answer) != "" && !knownVals[ans.Answer] {
				extra = append(extra, strings.TrimSpace(ans.Answer))
			}
			if len(selected) > 0 {
				content[field.ID] = selected
			}
			if len(extra) > 0 && field.AllowOther {
				content[field.ID+"_other"] = strings.Join(extra, "\n")
			}
		} else {
			if len(ans.SelectedOptionIDs) > 0 {
				content[field.ID] = ans.SelectedOptionIDs[0]
			} else if strings.TrimSpace(ans.Answer) != "" {
				if field.AllowOther && len(field.Options) > 0 {
					content[field.ID+"_other"] = strings.TrimSpace(ans.Answer)
				} else {
					content[field.ID] = strings.TrimSpace(ans.Answer)
				}
			}
		}
	}
	if len(content) == 0 {
		return declined, nil
	}
	return map[string]any{"action": "accept", "content": content}, nil
}

func extractInt64Any(m map[string]any, keys ...string) int64 {
	for _, k := range keys {
		if v, ok := m[k]; ok && v != nil {
			switch n := v.(type) {
			case float64:
				return int64(n)
			case int64:
				return n
			case int:
				return int64(n)
			}
		}
	}
	return 0
}

// runAGYACP executes a turn via the persistent t3code-mode AGY ACP runtime pool.
// Used directly by AGYAdapter.StartOrSend (default path).
func runAGYACPWithPool(ctx context.Context, pool *agyRuntimePool, slot int, opts RunOptions, emit EventEmitter) (RunResult, *AGYTurnFailure, error) {
	res := RunResult{NativeID: opts.NativeID, WorkDir: opts.WorkDir, AccountSlot: slot}
	if slot < 0 || slot > agyMaxSlot {
		return res, nil, acpError("account_binding_required")
	}
	if ctx.Err() != nil {
		return res, nil, ctx.Err()
	}

	// Acquire per-slot execution lease (exclusive per account slot while turn runs).
	if !agyACPAccountLeases[slot].TryLock() {
		return res, nil, acpError("account_busy")
	}
	defer agyACPAccountLeases[slot].Unlock()

	poolSessionKey := strings.TrimSpace(opts.SessionID)
	var rt *agySessionRuntime
	if pool != nil && poolSessionKey != "" {
		rt = pool.Acquire(poolSessionKey, slot, func(candidate *agySessionRuntime) bool {
			// Verify the pooled runtime matches the requested nativeID and workDir.
			sameNative := opts.NativeID == "" || candidate.nativeID == opts.NativeID
			sameDir := opts.WorkDir == "" || candidate.workDir == "" || pathsEquivalent(candidate.workDir, opts.WorkDir)
			sameBin := candidate.binary == ResolveAGYBinary()
			return sameNative && sameDir && sameBin
		})
	}

	var err error
	if rt == nil {
		rt, err = spawnAGYSessionRuntime(ctx, slot, opts)
		if err != nil {
			return res, nil, err
		}
		rt.mu.Lock()
		rt.inUse = true
		rt.mu.Unlock()
		if pool != nil && poolSessionKey != "" {
			pool.Put(poolSessionKey, slot, rt)
		}
	}

	released := false
	releaseInUse := func() {
		if released {
			return
		}
		released = true
		rt.mu.Lock()
		rt.inUse = false
		rt.mu.Unlock()
	}
	defer releaseInUse()

	turnRes, failure, runErr := rt.RunTurn(ctx, opts, emit)
	if runErr != nil {
		releaseInUse()
		if failure != nil && failure.ThreadBroken {
			if pool != nil && poolSessionKey != "" {
				pool.Evict(poolSessionKey, slot)
			} else {
				rt.Close()
			}
		} else if !rt.IsAlive() || errors.Is(runErr, context.Canceled) || errors.Is(runErr, context.DeadlineExceeded) {
			if pool != nil && poolSessionKey != "" {
				pool.Evict(poolSessionKey, slot)
			} else {
				rt.Close()
			}
		} else if pool == nil || poolSessionKey == "" {
			rt.Close()
		}
		return turnRes, failure, runErr
	}

	releaseInUse()
	if pool != nil && poolSessionKey != "" {
		rtRef := rt
		rt.resetIdleTimer(pool.idleTTL, func() {
			pool.EvictIfIdle(poolSessionKey, slot, rtRef)
		})
	} else {
		rt.Close()
	}
	return turnRes, nil, nil
}

// runAGYACP preserves the standalone function entry point for tests calling runAGYACP directly.
func runAGYACP(ctx context.Context, opts RunOptions, emit EventEmitter) (RunResult, error) {
	if opts.AccountSlot < 0 || opts.AccountSlot > agyMaxSlot || strings.TrimSpace(opts.RotationGroup) != "" {
		return RunResult{NativeID: opts.NativeID, WorkDir: opts.WorkDir, AccountSlot: opts.AccountSlot}, acpError("account_binding_required")
	}
	res, _, err := runAGYACPWithPool(ctx, nil, opts.AccountSlot, opts, emit)
	return res, err
}

func acpObject(raw json.RawMessage) bool {
	var v map[string]json.RawMessage
	return json.Unmarshal(raw, &v) == nil && v != nil
}

func validACPIdentity(id string) bool {
	if len(id) == 0 || len(id) > 256 || !utf8.ValidString(id) {
		return false
	}
	for _, r := range id {
		if unicode.IsSpace(r) || unicode.IsControl(r) {
			return false
		}
	}
	return true
}

func acpBoundText(value string, limit int) string {
	if len(value) <= limit {
		return value
	}
	for limit > 0 && !utf8.RuneStart(value[limit]) {
		limit--
	}
	return value[:limit]
}

func acpVisibleValue(raw json.RawMessage) any {
	if len(raw) == 0 {
		return nil
	}
	clean := protocol.RedactJSON(raw)
	if len(clean) > 32*1024 {
		return map[string]any{"text": acpBoundText(string(clean), 8192), "truncated": true, "omitted_bytes": len(clean) - 8192}
	}
	var v any
	if json.Unmarshal(clean, &v) != nil {
		return nil
	}
	return v
}

// --- Direct acpTransport turn runner (used by unit tests with synthetic io.Pipe peers) ---

type agyACPTurn struct {
	opts           RunOptions
	emit           EventEmitter
	sessionID      string
	seq            int64
	summary        string
	tools          map[string]string
	toolStates     map[string]string
	nativeRequests map[string]bool
	updateSteps    *agyUpdateStepsTracker
}

func (t *agyACPTurn) event(kind string, payload map[string]any) {
	if t.emit == nil {
		return
	}
	t.seq++
	t.emit(newTranscriptEvent(t.opts.SessionID, t.seq, kind, payload, time.Now().UTC()))
}

func (t *agyACPTurn) text(kind, text string) {
	text = protocol.RedactText(text)
	for len(text) > 0 {
		n := min(len(text), 8192)
		for n < len(text) && !utf8.RuneStart(text[n]) {
			n--
		}
		part := text[:n]
		text = text[n:]
		t.event(kind, map[string]any{"text": part})
		if kind == "assistant_delta" && len(t.summary) < 16*1024 {
			t.summary += part
			t.summary = acpBoundText(t.summary, 16*1024)
		}
	}
}

func (t *agyACPTurn) handle(ctx context.Context, f acpFrame) (any, error) {
	if f.Method != "session/update" && f.Method != "session/request_permission" {
		return nil, nil
	}
	var p struct {
		SessionID string                `json:"sessionId"`
		Update    json.RawMessage       `json:"update"`
		Options   []acpPermissionOption `json:"options"`
		ToolCall  acpPermissionToolCall `json:"toolCall"`
	}
	if json.Unmarshal(f.Params, &p) != nil || p.SessionID != t.sessionID || t.sessionID == "" {
		return nil, acpError("session_mismatch")
	}
	if f.Method == "session/request_permission" {
		if len(f.ID) == 0 || len(f.ID) > 258 || t.nativeRequests[string(f.ID)] || len(t.nativeRequests) >= 256 {
			return nil, acpError("invalid_permission")
		}
		t.nativeRequests[string(f.ID)] = true
		cancelled := map[string]any{"outcome": map[string]any{"outcome": "cancelled"}}
		if t.opts.RequestQuestion == nil || len(p.Options) == 0 || len(p.Options) > 16 {
			return cancelled, nil
		}
		req := protocol.QuestionRequestPayload{
			RequestID:  uuid.NewString(),
			SessionID:  t.opts.SessionID,
			CommandID:  t.opts.CommandID,
			Header:     "Agent permission",
			Prompt:     protocol.RedactText(acpBoundText(p.ToolCall.Title, 512)),
			TimeoutSec: 300,
			CreatedAt:  time.Now().UTC(),
			Delivery:   "native_permission",
		}
		if req.Prompt == "" {
			req.Prompt = "Agent requests permission"
		}
		native := make(map[string]string)
		seenOptions := make(map[string]bool)
		for i, o := range p.Options {
			if !validACPIdentity(o.OptionID) || o.Name == "" || seenOptions[o.OptionID] {
				return nil, acpError("invalid_permission")
			}
			seenOptions[o.OptionID] = true
			id := string(rune('a' + i))
			native[id] = o.OptionID
			req.Options = append(req.Options, protocol.QuestionOption{ID: id, Label: protocol.RedactText(acpBoundText(o.Name, 160))})
		}
		answerCtx, cancel := context.WithTimeout(ctx, 5*time.Minute)
		defer cancel()
		ans, err := t.opts.RequestQuestion(answerCtx, req)
		if err != nil || answerCtx.Err() != nil || ans.Dismissed || ans.SessionID != req.SessionID || ans.RequestID != req.RequestID || ans.CommandID != req.CommandID || len(ans.SelectedOptionIDs) != 1 {
			return cancelled, nil
		}
		if ans.Answer != "" {
			allowedLabel := ""
			for _, o := range req.Options {
				if o.ID == ans.SelectedOptionIDs[0] {
					allowedLabel = o.Label
				}
			}
			if ans.Answer != allowedLabel {
				return cancelled, nil
			}
		}
		selected, ok := native[ans.SelectedOptionIDs[0]]
		if !ok {
			return cancelled, nil
		}
		return map[string]any{"outcome": map[string]any{"outcome": "selected", "optionId": selected}}, nil
	}
	if len(f.ID) > 0 {
		return nil, acpError("invalid_update")
	}
	var u acpSessionUpdate
	if json.Unmarshal(p.Update, &u) != nil {
		return nil, acpError("invalid_update")
	}
	switch u.Kind {
	case "agent_message_chunk", "agent_thought_chunk", "user_message_chunk":
		var c struct {
			Type string `json:"type"`
			Text string `json:"text"`
		}
		if json.Unmarshal(u.Content, &c) != nil {
			return nil, acpError("invalid_content")
		}
		if c.Type != "text" {
			return nil, nil
		}
		kind := "assistant_delta"
		if u.Kind == "agent_thought_chunk" {
			kind = "thinking"
		}
		if u.Kind == "user_message_chunk" {
			kind = "user_message"
		}
		t.text(kind, c.Text)
	case "tool_call", "tool_call_update":
		if !validACPIdentity(u.CallID) {
			return nil, acpError("invalid_tool")
		}
		if t.updateSteps != nil {
			if intercepted, entries := t.updateSteps.Intercept(p.SessionID, u); intercepted {
				if len(entries) > 0 {
					t.event("plan_update", map[string]any{"plan": entries})
				}
				return nil, nil
			}
		}
		id, known := t.tools[u.CallID]
		if !known {
			if u.Kind != "tool_call" || len(t.tools) >= 256 {
				return nil, acpError("unknown_tool")
			}
			id = uuid.NewString()
			t.tools[u.CallID] = id
		}
		switch u.Status {
		case "", "pending", "in_progress", "completed", "failed":
		default:
			return nil, acpError("invalid_tool_status")
		}
		norm := normalizeAntigravityToolCall(u)
		if norm.Status != "" {
			t.toolStates[u.CallID] = norm.Status
		} else if !known {
			t.toolStates[u.CallID] = "pending"
		}
		kind := "tool_call"
		if u.Kind == "tool_call_update" {
			kind = "tool_update"
		}
		if norm.Status == "completed" || norm.Status == "failed" {
			kind = "tool_result"
		}
		payload := map[string]any{"call_id": id, "tool_name": norm.Title, "status": norm.Status}
		if len(u.RawInput) > 0 {
			payload["arguments"] = acpVisibleValue(u.RawInput)
		}
		if len(u.RawOutput) > 0 {
			payload["result"] = acpVisibleValue(u.RawOutput)
		} else if len(u.Content) > 0 {
			payload["result"] = acpVisibleValue(u.Content)
		}
		t.event(kind, payload)
	case "plan":
		t.event("plan_update", map[string]any{"plan": acpVisibleValue(u.Entries)})
	}
	return nil, nil
}

func runAGYACPTurn(ctx context.Context, tr *acpTransport, opts RunOptions, emit EventEmitter) (res RunResult, err error) {
	defer func() {
		if err != nil && ctx.Err() != nil {
			err = ctx.Err()
		}
	}()
	res = RunResult{NativeID: opts.NativeID, WorkDir: opts.WorkDir, AccountSlot: opts.AccountSlot}
	if opts.AccountSlot < 0 || opts.AccountSlot > agyMaxSlot || strings.TrimSpace(opts.RotationGroup) != "" {
		return res, acpError("account_binding_required")
	}
	if opts.NativeID != "" && !validACPIdentity(opts.NativeID) {
		return res, acpError("invalid_session_identity")
	}
	turn := &agyACPTurn{
		opts:           opts,
		emit:           emit,
		sessionID:      opts.NativeID,
		seq:            opts.StartSeq,
		tools:          make(map[string]string),
		toolStates:     make(map[string]string),
		nativeRequests: make(map[string]bool),
		updateSteps:    newAGYUpdateStepsTracker(),
	}
	runCtx, cancel := context.WithTimeout(context.WithoutCancel(ctx), agyACPPromptTimeout)
	defer cancel()
	stopped := make(chan struct{})
	defer close(stopped)
	nativeID := make(chan string, 1)
	if opts.NativeID != "" {
		nativeID <- opts.NativeID
	}
	go func() {
		select {
		case <-ctx.Done():
			cancelCtx, stop := context.WithTimeout(context.Background(), 250*time.Millisecond)
			defer stop()
			select {
			case id := <-nativeID:
				_ = tr.Notify(cancelCtx, "session/cancel", map[string]string{"sessionId": id})
			default:
			}
			cancel()
			tr.Close()
		case <-stopped:
		}
	}()

	var earlyUpdates []acpFrame
	call := func(method string, params any, setup bool) (json.RawMessage, error) {
		callCtx := runCtx
		stop := func() {}
		if setup {
			callCtx, stop = context.WithTimeout(runCtx, agyACPSetupTimeout)
		}
		defer stop()
		return tr.Request(callCtx, method, params, func(f acpFrame) (any, error) {
			if method == "session/new" && turn.sessionID == "" && f.Method == "session/update" && len(f.ID) == 0 {
				if len(earlyUpdates) >= 8 {
					return nil, acpError("early_update_limit")
				}
				earlyUpdates = append(earlyUpdates, f)
				return nil, nil
			}
			return turn.handle(runCtx, f)
		})
	}
	raw, err := call("initialize", map[string]any{
		"protocolVersion":    1,
		"clientInfo":         map[string]string{"name": "agent-fleet", "version": "6"},
		"clientCapabilities": map[string]any{"fs": map[string]bool{"readTextFile": false, "writeTextFile": false}, "terminal": false},
	}, true)
	if err != nil {
		return res, err
	}
	var init acpInitializeResult
	if json.Unmarshal(raw, &init) != nil || init.ProtocolVersion < 1 {
		return res, acpError("protocol_version_unsupported")
	}
	params := map[string]any{"cwd": opts.WorkDir, "mcpServers": []any{}}
	method := "session/new"
	if opts.NativeID != "" {
		if !acpObject(init.AgentCapabilities.SessionCapabilities.Resume) {
			return res, acpError("resume_unsupported")
		}
		method = "session/resume"
		params["sessionId"] = opts.NativeID
	}
	raw, err = call(method, params, true)
	if err != nil {
		return res, err
	}
	var setup acpSessionSetup
	if json.Unmarshal(raw, &setup) != nil {
		return res, acpError("invalid_session")
	}
	if opts.NativeID != "" {
		if setup.SessionID != "" && setup.SessionID != opts.NativeID {
			return res, acpError("session_mismatch")
		}
		setup.SessionID = opts.NativeID
	}
	if !validACPIdentity(setup.SessionID) {
		return res, acpError("invalid_session_identity")
	}
	turn.sessionID = setup.SessionID
	for _, f := range earlyUpdates {
		if _, err = turn.handle(runCtx, f); err != nil {
			return res, err
		}
	}
	res.NativeID = setup.SessionID
	res.Model = setup.Models.Current
	if opts.NativeID == "" {
		nativeID <- setup.SessionID
	}
	for _, config := range []struct{ category, value string }{{"model", opts.Model}, {"mode", opts.Mode}, {"thought_level", opts.Effort}} {
		if config.value == "" {
			continue
		}
		method := ""
		params := map[string]any{"sessionId": turn.sessionID}
		matched := false
		for _, option := range setup.ConfigOptions {
			if option.Category != config.category || option.Type != "select" {
				continue
			}
			for _, v := range flattenACPConfigOptions(option) {
				if v.Value == config.value && validACPIdentity(option.ID) {
					matched = true
					method = "session/set_config_option"
					params["configId"] = option.ID
					params["value"] = config.value
					break
				}
			}
		}
		if !matched && config.category == "model" {
			for _, v := range setup.Models.Available {
				if v.ID == config.value {
					matched = true
					method = "session/set_model"
					params["modelId"] = config.value
				}
			}
		}
		if !matched && config.category == "mode" {
			for _, v := range setup.Modes.Available {
				if v.ID == config.value {
					matched = true
					method = "session/set_mode"
					params["modeId"] = config.value
				}
			}
		}
		if !matched {
			return res, acpError("configuration_unavailable")
		}
		if _, err = call(method, params, true); err != nil {
			return res, err
		}
		if config.category == "model" {
			res.Model = config.value
		}
	}
	turn.event("status", map[string]any{"status": "running", "model": res.Model})
	raw, err = call("session/prompt", map[string]any{"sessionId": turn.sessionID, "prompt": []any{map[string]string{"type": "text", "text": opts.Prompt}}}, false)
	res.Summary = protocol.RedactText(turn.summary)
	if ctx.Err() != nil {
		return res, ctx.Err()
	}
	if err != nil {
		return res, err
	}
	var result struct {
		StopReason string `json:"stopReason"`
	}
	if json.Unmarshal(raw, &result) != nil || result.StopReason != "end_turn" {
		return res, acpError("turn_incomplete")
	}
	settleCtx, stopSettle := context.WithTimeout(runCtx, 5*time.Minute)
	defer stopSettle()
	for {
		busy := false
		for _, state := range turn.toolStates {
			if state != "completed" && state != "failed" {
				busy = true
				break
			}
		}
		receiveCtx := settleCtx
		stopReceive := func() {}
		if !busy {
			receiveCtx, stopReceive = context.WithTimeout(settleCtx, 100*time.Millisecond)
		}
		receiveErr := tr.Receive(receiveCtx, func(f acpFrame) (any, error) { return turn.handle(settleCtx, f) })
		quietElapsed := errors.Is(receiveErr, context.DeadlineExceeded) && !busy && receiveCtx.Err() != nil && settleCtx.Err() == nil
		stopReceive()
		if receiveErr != nil {
			if ctx.Err() != nil {
				return res, ctx.Err()
			}
			if quietElapsed {
				break
			}
			return res, acpError("background_unsettled")
		}
	}
	res.Summary = protocol.RedactText(turn.summary)
	turn.event("status", map[string]any{"status": "idle"})
	return res, nil
}
