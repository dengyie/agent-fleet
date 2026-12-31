package agents

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"sort"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/protocol"
	"github.com/google/uuid"
)

const (
	defaultHistoryLimit     = 50
	maxHistoryLimit         = 200
	maxStderrBytes          = 64 * 1024
	discoveryMaxFiles       = 60
	defaultDiscoveryMaxAge  = 14 * 24 * time.Hour
	discoveryHeadBytes      = 64 * 1024
	discoveryTailBytes      = 128 * 1024
	maxHistoryPageBytes     = int64(4 * 1024 * 1024)
	maxHistorySourceLines   = 100
	maxHistoryLookupEntries = 20_000
	maxHistoryLookupFiles   = 512
	maxTurnCountEntries     = 1024
	defaultApprovalTimeout  = 5 * time.Minute
	turnGitTimeout          = 45 * time.Second
	recentTurnEndedTTL      = 5 * time.Minute
)

var (
	ErrApprovalDenied    = errors.New("tool execution denied by operator")
	ErrApprovalTimedOut  = errors.New("tool approval timed out")
	ErrQuestionDismissed = errors.New("user question dismissed by operator")
	ErrQuestionTimedOut  = errors.New("user question timed out")
)

// SteerResult reports how a session steer request was handled for an active turn.
type SteerResult struct {
	Delivered bool   `json:"delivered"`
	Mode      string `json:"mode"` // live_stdin | queue_fallback | not_running
	Reason    string `json:"reason,omitempty"`
}

// EventEmitter receives redacted transcript events produced during a turn.
type EventEmitter func(protocol.TranscriptEvent)

// TurnCallback receives the completed turn metadata and redacted git diff.
type TurnCallback func(protocol.TurnDiffPayload)

// RunOptions describes a single agent turn execution request.
type RunOptions struct {
	SessionID   string
	NativeID    string
	Engine      protocol.Engine
	Project     string
	ProjectDir  string
	WorkDir     string
	Prompt      string
	UseWorktree bool
	AccountSlot int
	// AccountSlotExplicit distinguishes an explicit default slot (0) from an
	// omitted slot. Callers that expose slot 0 as a user-selectable profile
	// should set this when the user supplied the slot flag.
	AccountSlotExplicit        bool
	RotationGroup              string
	Model                      string
	Effort                     string
	Mode                       string
	StartSeq                   int64
	CommandID                  string
	EnableBidirectionalControl bool
	OnApprovalRequest          func(protocol.ApprovalRequestPayload)
	RequestApproval            func(ctx context.Context, req protocol.ApprovalRequestPayload) (protocol.ApprovalDecisionArgs, error)
	OnQuestionRequest          func(protocol.QuestionRequestPayload)
	RequestQuestion            func(ctx context.Context, req protocol.QuestionRequestPayload) (protocol.QuestionAnswerArgs, error)
	onLiveStdin                func(io.Writer)
	onLiveSteer                func(func(ctx context.Context, text string) error)
}

func (o RunOptions) shouldEnableStreamStdin() bool {
	// Codex exec --json consumes piped stdin as additional prompt text and does
	// not expose the stream-json input protocol used by the other adapters.
	// Hermes chat -Q --oneshot and ZCode CLI do not consume stream-json stdin either.
	if o.Engine == protocol.EngineCodex || o.Engine == protocol.EngineHermes || o.Engine == protocol.EngineZCode {
		return false
	}
	if o.EnableBidirectionalControl {
		return true
	}
	if o.RequestApproval == nil && o.RequestQuestion == nil && o.onLiveStdin == nil {
		return false
	}
	envVal := strings.TrimSpace(os.Getenv("AGF_STREAM_STDIN"))
	return envVal == "1" || strings.EqualFold(envVal, "true")
}

// RunResult holds the summary and accounting metrics returned by an adapter turn.
type RunResult struct {
	NativeID     string
	NativeTurnID string
	WorkDir      string
	Summary      string
	Model        string
	AccountSlot  int
	TokensIn     int64
	TokensOut    int64
	CostUSD      float64
}

// Adapter abstracts a single local coding agent CLI or native runtime.
type Adapter interface {
	Engine() protocol.Engine
	Available() bool
	StartOrSend(ctx context.Context, opts RunOptions, emit EventEmitter) (RunResult, error)
	DiscoverSessions(ctx context.Context, projects []config.ProjectConfig) ([]protocol.SessionSyncEntry, error)
	ReadHistory(ctx context.Context, req protocol.ReadHistoryRequest, projectDir string) (protocol.ReadHistoryResponse, error)
}

type sessionLockEntry struct {
	mu   sync.Mutex
	refs int
}

type turnCountEntry struct {
	count    int
	lastUsed time.Time
}

type activeTurnHandle struct {
	commandID string
	engine    protocol.Engine
	mu        sync.Mutex
	stdin     io.Writer
	steerFn   func(ctx context.Context, text string) error
	emit      func(protocol.TranscriptEvent)
	closing   bool
	steerWG   sync.WaitGroup
}

type activeWorkDirEntry struct {
	engine  protocol.Engine
	workDir string
	refs    int
}

type activeWorkDirKey struct {
	engine  protocol.Engine
	workDir string
}

// Manager coordinates concurrency, project allowlists, worktrees, diffs, and adapter dispatch.
type Manager struct {
	cfg      *config.NodeConfig
	adapters map[protocol.Engine]Adapter
	sem      chan struct{}

	mu                 sync.Mutex
	sessionLocks       map[string]*sessionLockEntry
	cancels            map[string]context.CancelFunc
	turnCounts         map[string]turnCountEntry
	approvals          map[string]chan protocol.ApprovalDecisionArgs
	questions          map[string]chan protocol.QuestionAnswerArgs
	activeTurns        map[string]*activeTurnHandle
	activeWorkDirs     map[string]activeWorkDirEntry
	recentTurnEnded    map[activeWorkDirKey]time.Time
	recentTurnEndedSeq map[activeWorkDirKey]uint64
	turnEndSeq         uint64
}

// NewManager creates a Manager registering adapters for claude_code, codex, zcode, hermes, and agy.
// It stores the shared cfg pointer directly so live allowlist updates take effect immediately.
func NewManager(cfg *config.NodeConfig) *Manager {
	if cfg == nil {
		cfg = &config.NodeConfig{}
	}

	maxParallel := cfg.MaxParallelSessions
	if maxParallel <= 0 {
		maxParallel = config.DefaultMaxParallelSessions
	}

	m := &Manager{
		cfg:                cfg,
		adapters:           make(map[protocol.Engine]Adapter, 5),
		sem:                make(chan struct{}, maxParallel),
		sessionLocks:       make(map[string]*sessionLockEntry),
		cancels:            make(map[string]context.CancelFunc),
		turnCounts:         make(map[string]turnCountEntry),
		approvals:          make(map[string]chan protocol.ApprovalDecisionArgs),
		questions:          make(map[string]chan protocol.QuestionAnswerArgs),
		activeTurns:        make(map[string]*activeTurnHandle),
		activeWorkDirs:     make(map[string]activeWorkDirEntry),
		recentTurnEnded:    make(map[activeWorkDirKey]time.Time),
		recentTurnEndedSeq: make(map[activeWorkDirKey]uint64),
	}

	for _, a := range []Adapter{
		NewClaudeAdapter(),
		NewCodexAdapter(),
		NewZCodeAdapter(),
		NewHermesAdapter(),
		NewAGYAdapter(),
	} {
		m.adapters[a.Engine()] = a
	}

	return m
}

// Close shuts down any persistent adapter runtimes (such as pooled AGY ACP processes).
func (m *Manager) Close() {
	if m == nil {
		return
	}
	if agy, ok := m.adapters[protocol.EngineAGY].(*AGYAdapter); ok && agy != nil {
		agy.Close()
	}
}

// EvictAGYSlot closes any pooled AGY ACP runtimes bound to the given slot.
func (m *Manager) EvictAGYSlot(slot int) {
	if m == nil {
		return
	}
	if agy, ok := m.adapters[protocol.EngineAGY].(*AGYAdapter); ok && agy != nil {
		agy.EvictSlot(slot)
	}
}

// AvailableEngines reports which registered agent engines are available on this node.
func (m *Manager) AvailableEngines() map[protocol.Engine]bool {
	out := make(map[protocol.Engine]bool, len(m.adapters))
	for eng, adapter := range m.adapters {
		out[eng] = adapter.Available()
	}
	return out
}

// StopSession cancels an actively running turn for sessionID, returning true if one was active.
func (m *Manager) StopSession(sessionID string) bool {
	m.mu.Lock()
	cancel, ok := m.cancels[sessionID]
	m.mu.Unlock()
	if !ok || cancel == nil {
		return false
	}
	cancel()
	return true
}

// RegisterPendingApproval registers a one-shot approval channel for a running session turn.
func (m *Manager) RegisterPendingApproval(sessionID, requestID string) (<-chan protocol.ApprovalDecisionArgs, func()) {
	key := approvalKey(sessionID, requestID)
	ch := make(chan protocol.ApprovalDecisionArgs, 1)
	m.mu.Lock()
	m.approvals[key] = ch
	m.mu.Unlock()
	cleanup := func() {
		m.mu.Lock()
		delete(m.approvals, key)
		m.mu.Unlock()
	}
	return ch, cleanup
}

// ApproveSession delivers an approval decision to an active pending request, or returns a clear error.
func (m *Manager) ApproveSession(ctx context.Context, req protocol.ApprovalDecisionArgs) error {
	if strings.TrimSpace(req.SessionID) == "" {
		return errors.New("session_id is required for approval")
	}
	if strings.TrimSpace(req.RequestID) == "" {
		return errors.New("request_id is required for approval")
	}
	key := approvalKey(req.SessionID, req.RequestID)

	m.mu.Lock()
	ch, ok := m.approvals[key]
	m.mu.Unlock()
	if !ok {
		return fmt.Errorf("no pending approval for session %q request %q", req.SessionID, req.RequestID)
	}

	select {
	case ch <- req:
		return nil
	case <-ctx.Done():
		return ctx.Err()
	default:
		return fmt.Errorf("approval for session %q request %q already decided", req.SessionID, req.RequestID)
	}
}

func approvalKey(sessionID, requestID string) string {
	return sessionID + "\x00" + requestID
}

// RegisterPendingQuestion registers a one-shot question answer channel for a running session turn.
func (m *Manager) RegisterPendingQuestion(sessionID, requestID string) (<-chan protocol.QuestionAnswerArgs, func()) {
	key := approvalKey(sessionID, requestID)
	ch := make(chan protocol.QuestionAnswerArgs, 1)
	m.mu.Lock()
	m.questions[key] = ch
	m.mu.Unlock()
	cleanup := func() {
		m.mu.Lock()
		delete(m.questions, key)
		m.mu.Unlock()
	}
	return ch, cleanup
}

// AnswerQuestion delivers an operator answer or dismissal to an active pending question.
func (m *Manager) AnswerQuestion(ctx context.Context, req protocol.QuestionAnswerArgs) error {
	if strings.TrimSpace(req.SessionID) == "" {
		return errors.New("session_id is required for question answer")
	}
	if strings.TrimSpace(req.RequestID) == "" {
		return errors.New("request_id is required for question answer")
	}
	key := approvalKey(req.SessionID, req.RequestID)

	m.mu.Lock()
	ch, ok := m.questions[key]
	m.mu.Unlock()
	if !ok {
		return fmt.Errorf("no pending question for session %q request %q", req.SessionID, req.RequestID)
	}

	select {
	case ch <- req:
		return nil
	case <-ctx.Done():
		return ctx.Err()
	default:
		return fmt.Errorf("question for session %q request %q already answered", req.SessionID, req.RequestID)
	}
}

// SteerSession attempts to inject live steering text into an active session turn's stdin pipe,
// or honestly reports queue_fallback / not_running without faking live delivery.
func (m *Manager) SteerSession(_ context.Context, req protocol.SessionSteerArgs) (SteerResult, error) {
	sessionID := strings.TrimSpace(req.SessionID)
	if sessionID == "" {
		return SteerResult{}, errors.New("session_id is required for steer")
	}
	text := strings.TrimSpace(req.Text)
	if text == "" {
		return SteerResult{}, errors.New("steer text is required")
	}

	m.mu.Lock()
	handle := m.activeTurns[sessionID]
	m.mu.Unlock()
	if handle == nil {
		return SteerResult{
			Delivered: false,
			Mode:      "not_running",
			Reason:    "no active turn running for session",
		}, nil
	}

	redactedText := protocol.RedactText(text)
	requestedMode := strings.ToLower(strings.TrimSpace(req.Mode))

	handle.mu.Lock()
	if handle.closing {
		handle.mu.Unlock()
		return SteerResult{
			Delivered: false,
			Mode:      "not_running",
			Reason:    "active turn is closing",
		}, nil
	}
	handle.steerWG.Add(1)
	defer handle.steerWG.Done()
	stdin := handle.stdin
	steerFn := handle.steerFn
	emit := handle.emit
	if requestedMode == "queue_fallback" {
		handle.mu.Unlock()
		return SteerResult{
			Delivered: false,
			Mode:      "queue_fallback",
			Reason:    "steer mode requested queue_fallback",
		}, nil
	}
	if steerFn != nil {
		handle.mu.Unlock()
		steerCtx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
		steerErr := steerFn(steerCtx, redactedText)
		cancel()
		if steerErr != nil {
			return SteerResult{Delivered: false, Mode: "queue_fallback", Reason: fmt.Sprintf("live ACP steer failed: %v", steerErr)}, nil
		}
		if emit != nil {
			emit(newTranscriptEvent(sessionID, 0, "user_steer", map[string]any{"text": redactedText, "mode": "live_acp_prompt", "command_id": req.CommandID}, time.Now().UTC()))
		}
		return SteerResult{Delivered: true, Mode: "live_acp_prompt"}, nil
	}
	if stdin == nil {
		handle.mu.Unlock()
		return SteerResult{Delivered: false, Mode: "queue_fallback", Reason: "active turn does not expose a live stdin pipe"}, nil
	}
	var payloadBytes []byte
	var err error
	if handle.engine == protocol.EngineClaudeCode || handle.engine == protocol.EngineAGY {
		payloadBytes = streamJSONUserPrompt(redactedText)
	} else {
		payloadBytes, err = json.Marshal(map[string]any{
			"type":       "user_steer",
			"session_id": sessionID,
			"text":       redactedText,
		})
	}
	if err != nil {
		handle.mu.Unlock()
		return SteerResult{}, fmt.Errorf("marshal steer payload: %w", err)
	}
	_, writeErr := stdin.Write(append(payloadBytes, '\n'))
	handle.mu.Unlock()

	if writeErr != nil {
		return SteerResult{
			Delivered: false,
			Mode:      "queue_fallback",
			Reason:    fmt.Sprintf("live stdin write failed: %v", writeErr),
		}, nil
	}
	if emit != nil {
		emit(newTranscriptEvent(sessionID, 0, "user_steer", map[string]any{
			"text":       redactedText,
			"mode":       "live_stdin",
			"command_id": req.CommandID,
		}, time.Now().UTC()))
	}

	return SteerResult{
		Delivered: true,
		Mode:      "live_stdin",
	}, nil
}

// RunTurn resolves workdirs, enforces concurrency limits, executes the adapter turn, and emits redacted turn diff.
func (m *Manager) RunTurn(ctx context.Context, opts RunOptions, emit EventEmitter, onTurn TurnCallback) (RunResult, error) {
	adapter, ok := m.adapters[opts.Engine]
	if !ok {
		return RunResult{}, fmt.Errorf("unsupported engine %q", opts.Engine)
	}

	if strings.TrimSpace(opts.SessionID) == "" {
		opts.SessionID = uuid.NewString()
	}

	resolvedOpts, err := m.resolveRunWorkDir(ctx, opts)
	if err != nil {
		return RunResult{}, err
	}

	if strings.TrimSpace(resolvedOpts.WorkDir) != "" {
		m.registerActiveWorkDir(resolvedOpts.SessionID, resolvedOpts.Engine, resolvedOpts.WorkDir)
		defer m.unregisterActiveWorkDir(resolvedOpts.SessionID)
	}

	lockEntry := m.acquireSessionLock(resolvedOpts.SessionID)
	lockEntry.mu.Lock()
	defer func() {
		lockEntry.mu.Unlock()
		m.releaseSessionLock(resolvedOpts.SessionID, lockEntry)
	}()

	select {
	case m.sem <- struct{}{}:
		defer func() { <-m.sem }()
	case <-ctx.Done():
		return RunResult{}, ctx.Err()
	}

	runCtx, cancel := context.WithCancel(ctx)
	m.mu.Lock()
	m.cancels[resolvedOpts.SessionID] = cancel
	tc := m.turnCounts[resolvedOpts.SessionID]
	tc.count++
	tc.lastUsed = time.Now()
	m.turnCounts[resolvedOpts.SessionID] = tc
	turnIdx := tc.count
	m.evictIdleTurnCountsLocked(maxTurnCountEntries)
	m.mu.Unlock()

	defer func() {
		cancel()
		m.mu.Lock()
		delete(m.cancels, resolvedOpts.SessionID)
		m.mu.Unlock()
	}()

	var seqMu sync.Mutex
	seqCounter := resolvedOpts.StartSeq
	collector := newTurnTimelineCollector()
	safeEmit := func(ev protocol.TranscriptEvent) {
		ev.Payload = protocol.RedactJSON(ev.Payload)
		collector.observe(ev)
		if emit == nil {
			return
		}
		seqMu.Lock()
		if ev.Seq <= 0 || ev.Seq <= seqCounter {
			seqCounter++
			ev.Seq = seqCounter
		} else {
			seqCounter = ev.Seq
		}
		seqMu.Unlock()

		if ev.SessionID == "" {
			ev.SessionID = resolvedOpts.SessionID
		}
		if ev.EventID == "" {
			ev.EventID = uuid.NewString()
		}
		if ev.EmittedAt.IsZero() {
			ev.EmittedAt = time.Now().UTC()
		}
		emit(ev)
	}

	if resolvedOpts.RequestApproval == nil && opts.OnApprovalRequest != nil {
		onReq := opts.OnApprovalRequest
		resolvedOpts.RequestApproval = func(reqCtx context.Context, req protocol.ApprovalRequestPayload) (protocol.ApprovalDecisionArgs, error) {
			if strings.TrimSpace(req.RequestID) == "" {
				req.RequestID = uuid.NewString()
			}
			req.SessionID = resolvedOpts.SessionID
			if req.ToolName == "" && req.Tool != "" {
				req.ToolName = req.Tool
			}
			if req.Tool == "" && req.ToolName != "" {
				req.Tool = req.ToolName
			}
			req.Command = protocol.RedactText(req.Command)
			req.Summary = protocol.RedactText(req.Summary)
			if len(req.Input) > 0 {
				req.Input = protocol.RedactJSON(req.Input)
			}
			if len(req.Args) > 0 {
				req.Args = protocol.RedactJSON(req.Args)
			}
			if req.CreatedAt.IsZero() {
				req.CreatedAt = time.Now().UTC()
			}

			ch, cleanup := m.RegisterPendingApproval(resolvedOpts.SessionID, req.RequestID)
			defer cleanup()

			onReq(req)

			timer := time.NewTimer(defaultApprovalTimeout)
			defer timer.Stop()

			var reqDone <-chan struct{}
			if reqCtx != nil {
				reqDone = reqCtx.Done()
			}

			select {
			case dec := <-ch:
				return dec, nil
			case <-reqDone:
				return protocol.ApprovalDecisionArgs{}, reqCtx.Err()
			case <-runCtx.Done():
				return protocol.ApprovalDecisionArgs{}, runCtx.Err()
			case <-timer.C:
				return protocol.ApprovalDecisionArgs{}, ErrApprovalTimedOut
			}
		}
	}

	if resolvedOpts.RequestQuestion == nil && opts.OnQuestionRequest != nil {
		onQuestion := opts.OnQuestionRequest
		resolvedOpts.RequestQuestion = func(reqCtx context.Context, req protocol.QuestionRequestPayload) (protocol.QuestionAnswerArgs, error) {
			if strings.TrimSpace(req.RequestID) == "" {
				req.RequestID = uuid.NewString()
			}
			req.SessionID = resolvedOpts.SessionID
			if strings.TrimSpace(req.CommandID) == "" {
				req.CommandID = resolvedOpts.CommandID
			}
			req.Header = protocol.RedactText(req.Header)
			req.Prompt = protocol.RedactText(req.Prompt)
			if len(req.Options) > 0 {
				cleanOpts := make([]protocol.QuestionOption, len(req.Options))
				for i, opt := range req.Options {
					opt.Label = protocol.RedactText(opt.Label)
					opt.Description = protocol.RedactText(opt.Description)
					cleanOpts[i] = opt
				}
				req.Options = cleanOpts
			}
			if req.TimeoutSec <= 0 {
				req.TimeoutSec = int(defaultApprovalTimeout.Seconds())
			}
			if req.CreatedAt.IsZero() {
				req.CreatedAt = time.Now().UTC()
			}

			ch, cleanup := m.RegisterPendingQuestion(resolvedOpts.SessionID, req.RequestID)
			defer cleanup()

			onQuestion(req)

			timeout := defaultApprovalTimeout
			if req.TimeoutSec > 0 {
				timeout = time.Duration(req.TimeoutSec) * time.Second
			}
			timer := time.NewTimer(timeout)
			defer timer.Stop()

			var reqDone <-chan struct{}
			if reqCtx != nil {
				reqDone = reqCtx.Done()
			}

			select {
			case ans := <-ch:
				if ans.Dismissed {
					return ans, ErrQuestionDismissed
				}
				return ans, nil
			case <-reqDone:
				return protocol.QuestionAnswerArgs{}, reqCtx.Err()
			case <-runCtx.Done():
				return protocol.QuestionAnswerArgs{}, runCtx.Err()
			case <-timer.C:
				return protocol.QuestionAnswerArgs{
					SessionID: req.SessionID,
					RequestID: req.RequestID,
					Dismissed: true,
				}, ErrQuestionTimedOut
			}
		}
	}

	if (strings.EqualFold(strings.TrimSpace(resolvedOpts.Mode), "confirm") ||
		strings.EqualFold(strings.TrimSpace(resolvedOpts.Mode), "ask")) &&
		resolvedOpts.RequestApproval != nil {
		dec, appErr := resolvedOpts.RequestApproval(runCtx, protocol.ApprovalRequestPayload{
			ToolName:  string(resolvedOpts.Engine),
			Tool:      string(resolvedOpts.Engine),
			Command:   truncateTitle(resolvedOpts.Prompt, 240),
			RiskLevel: "medium",
			Summary:   "Confirm mode: approve prompt execution",
		})
		if appErr != nil || !isApprovalApproved(dec) {
			reason := strings.TrimSpace(dec.Reason)
			if appErr != nil {
				reason = appErr.Error()
			} else if reason == "" {
				reason = ErrApprovalDenied.Error()
			}
			safeEmit(newTranscriptEvent(resolvedOpts.SessionID, 0, "info", map[string]any{
				"message": protocol.RedactText(reason),
				"status":  "denied",
			}, time.Now().UTC()))
			safeEmit(newTranscriptEvent(resolvedOpts.SessionID, 0, "status", map[string]any{
				"status": string(protocol.StatusIdle),
			}, time.Now().UTC()))
			if appErr != nil {
				return RunResult{WorkDir: resolvedOpts.WorkDir}, appErr
			}
			return RunResult{WorkDir: resolvedOpts.WorkDir}, ErrApprovalDenied
		}
	}

	handle := &activeTurnHandle{
		commandID: resolvedOpts.CommandID,
		engine:    resolvedOpts.Engine,
		emit:      safeEmit,
	}
	m.mu.Lock()
	m.activeTurns[resolvedOpts.SessionID] = handle
	m.mu.Unlock()
	var closeActiveTurnOnce sync.Once
	closeActiveTurn := func() {
		closeActiveTurnOnce.Do(func() {
			handle.mu.Lock()
			handle.closing = true
			handle.mu.Unlock()
			handle.steerWG.Wait()
			m.mu.Lock()
			if m.activeTurns[resolvedOpts.SessionID] == handle {
				delete(m.activeTurns, resolvedOpts.SessionID)
			}
			m.mu.Unlock()
		})
	}
	defer closeActiveTurn()

	prevOnLiveStdin := resolvedOpts.onLiveStdin
	resolvedOpts.onLiveStdin = func(w io.Writer) {
		handle.mu.Lock()
		handle.stdin = w
		handle.mu.Unlock()
		if prevOnLiveStdin != nil {
			prevOnLiveStdin(w)
		}
	}
	prevOnLiveSteer := resolvedOpts.onLiveSteer
	resolvedOpts.onLiveSteer = func(fn func(ctx context.Context, text string) error) {
		handle.mu.Lock()
		handle.steerFn = fn
		handle.mu.Unlock()
		if prevOnLiveSteer != nil {
			prevOnLiveSteer(fn)
		}
	}

	res, runErr := adapter.StartOrSend(runCtx, resolvedOpts, safeEmit)
	if res.WorkDir == "" {
		res.WorkDir = resolvedOpts.WorkDir
	}
	res.Summary = protocol.RedactText(res.Summary)
	// A live steer is accepted before its transcript event is emitted. Close
	// admission and drain accepted steer calls before publishing the final turn,
	// otherwise a caller can observe a completed turn before its own steer event.
	closeActiveTurn()

	if onTurn != nil {
		diffCtx, diffCancel := context.WithTimeout(context.Background(), turnGitTimeout)
		files, patch, diffSummary, captureState := CaptureTurnDiffWithState(diffCtx, res.WorkDir)
		diffCancel()

		turnID := uuid.NewString()
		ckptCtx, ckptCancel := context.WithTimeout(context.Background(), turnGitTimeout)
		ckpt := CreateTurnCheckpoint(ckptCtx, res.WorkDir, resolvedOpts.SessionID, turnID)
		ckptCancel()

		summary := res.Summary
		if summary == "" {
			summary = diffSummary
		}

		status := "succeeded"
		if runErr != nil {
			if errors.Is(runErr, context.Canceled) || errors.Is(runCtx.Err(), context.Canceled) {
				status = "cancelled"
			} else {
				status = "failed"
			}
		}

		snap := collector.snapshot(res.NativeTurnID)
		onTurn(protocol.TurnDiffPayload{
			TurnID:          turnID,
			NativeTurnID:    snap.nativeTurnID,
			SessionID:       resolvedOpts.SessionID,
			CommandID:       resolvedOpts.CommandID,
			TurnIndex:       turnIdx,
			Status:          status,
			CaptureState:    captureState,
			Summary:         protocol.RedactText(summary),
			Files:           files,
			DiffPatch:       protocol.RedactText(patch),
			TokensIn:        res.TokensIn,
			TokensOut:       res.TokensOut,
			CostUSD:         res.CostUSD,
			Model:           res.Model,
			AccountSlot:     res.AccountSlot,
			Plan:            snap.plan,
			TestSummary:     snap.testSummary,
			Subagents:       snap.subagents,
			CheckpointRef:   ckpt.Ref,
			CheckpointTree:  ckpt.Tree,
			CheckpointState: ckpt.State,
			CreatedAt:       time.Now().UTC(),
		})
	}

	return res, runErr
}

func (m *Manager) registerActiveWorkDir(sessionID string, engine protocol.Engine, workDir string) {
	cleaned := normalizeActiveWorkDir(workDir)
	if m == nil || sessionID == "" || cleaned == "" {
		return
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	if m.activeWorkDirs == nil {
		m.activeWorkDirs = make(map[string]activeWorkDirEntry)
	}
	entry := m.activeWorkDirs[sessionID]
	entry.engine = engine
	entry.workDir = cleaned
	entry.refs++
	m.activeWorkDirs[sessionID] = entry
}

func (m *Manager) unregisterActiveWorkDir(sessionID string) {
	if m == nil || sessionID == "" {
		return
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	entry, ok := m.activeWorkDirs[sessionID]
	if !ok {
		return
	}
	entry.refs--
	if entry.refs <= 0 {
		delete(m.activeWorkDirs, sessionID)
		now := time.Now()
		if m.recentTurnEnded == nil {
			m.recentTurnEnded = make(map[activeWorkDirKey]time.Time)
		}
		if m.recentTurnEndedSeq == nil {
			m.recentTurnEndedSeq = make(map[activeWorkDirKey]uint64)
		}
		cutoff := now.Add(-recentTurnEndedTTL)
		for k, endedAt := range m.recentTurnEnded {
			if endedAt.Before(cutoff) {
				delete(m.recentTurnEnded, k)
				delete(m.recentTurnEndedSeq, k)
			}
		}
		if entry.workDir != "" {
			keyDir := entry.workDir
			if runtime.GOOS == "windows" {
				keyDir = strings.ToLower(keyDir)
			}
			key := activeWorkDirKey{
				engine:  entry.engine,
				workDir: keyDir,
			}
			m.turnEndSeq++
			m.recentTurnEnded[key] = now
			m.recentTurnEndedSeq[key] = m.turnEndSeq
		}
		return
	}
	m.activeWorkDirs[sessionID] = entry
}

// IsActiveTurnWorkDir reports whether any currently executing turn on engine uses workDir.
func (m *Manager) IsActiveTurnWorkDir(engine protocol.Engine, workDir string) bool {
	return m.wasWorkDirActive(engine, workDir, time.Time{}, false, 0, false)
}

// WasWorkDirActiveSince reports whether engine currently has an active turn on workDir
// or finished one at or after since within the recent-turn retention window.
func (m *Manager) WasWorkDirActiveSince(engine protocol.Engine, workDir string, since time.Time) bool {
	return m.wasWorkDirActive(engine, workDir, since, true, 0, false)
}

func (m *Manager) beginSyncScan() (time.Time, uint64) {
	if m == nil {
		return time.Now(), 0
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	return time.Now(), m.turnEndSeq
}

func (m *Manager) wasWorkDirActiveSinceScan(engine protocol.Engine, workDir string, since time.Time, scanSeq uint64) bool {
	return m.wasWorkDirActive(engine, workDir, since, true, scanSeq, true)
}

func (m *Manager) wasWorkDirActive(engine protocol.Engine, workDir string, since time.Time, includeRecent bool, scanSeq uint64, useScanSeq bool) bool {
	if m == nil || strings.TrimSpace(workDir) == "" {
		return false
	}
	m.mu.Lock()
	candidates := make([]string, 0, len(m.activeWorkDirs))
	for _, entry := range m.activeWorkDirs {
		if entry.engine == engine && entry.workDir != "" {
			candidates = append(candidates, entry.workDir)
		}
	}
	if includeRecent {
		for key, endedAt := range m.recentTurnEnded {
			if key.engine != engine || key.workDir == "" || endedAt.IsZero() {
				continue
			}
			if useScanSeq {
				if seq, hasSeq := m.recentTurnEndedSeq[key]; hasSeq {
					if seq <= scanSeq {
						continue
					}
				} else if endedAt.Before(since) {
					continue
				}
			} else if endedAt.Before(since) {
				continue
			}
			candidates = append(candidates, key.workDir)
		}
	}
	m.mu.Unlock()

	for _, activeDir := range candidates {
		if sameActiveWorkDir(activeDir, workDir) {
			return true
		}
	}
	return false
}

func normalizeActiveWorkDir(workDir string) string {
	trimmed := strings.TrimSpace(workDir)
	if trimmed == "" {
		return ""
	}
	cleaned := filepath.Clean(trimmed)
	if abs, err := filepath.Abs(cleaned); err == nil {
		cleaned = abs
	}
	return cleaned
}

func sameActiveWorkDir(a, b string) bool {
	ca := normalizeActiveWorkDir(a)
	cb := normalizeActiveWorkDir(b)
	if ca == "" || cb == "" {
		return false
	}
	if equalCleanPath(ca, cb) {
		return true
	}
	if ra, errA := filepath.EvalSymlinks(ca); errA == nil {
		if rb, errB := filepath.EvalSymlinks(cb); errB == nil {
			return equalCleanPath(filepath.Clean(ra), filepath.Clean(rb))
		}
	}
	return false
}

func equalCleanPath(a, b string) bool {
	if runtime.GOOS == "windows" {
		return strings.EqualFold(a, b)
	}
	return a == b
}

func (m *Manager) acquireSessionLock(sessionID string) *sessionLockEntry {
	m.mu.Lock()
	defer m.mu.Unlock()
	entry, ok := m.sessionLocks[sessionID]
	if !ok {
		entry = &sessionLockEntry{}
		m.sessionLocks[sessionID] = entry
	}
	entry.refs++
	return entry
}

func (m *Manager) releaseSessionLock(sessionID string, entry *sessionLockEntry) {
	m.mu.Lock()
	defer m.mu.Unlock()
	entry.refs--
	if entry.refs <= 0 && m.sessionLocks[sessionID] == entry {
		delete(m.sessionLocks, sessionID)
	}
	if tc, ok := m.turnCounts[sessionID]; ok {
		tc.lastUsed = time.Now()
		m.turnCounts[sessionID] = tc
	}
	m.evictIdleTurnCountsLocked(maxTurnCountEntries)
}

func (m *Manager) evictIdleTurnCountsLocked(limit int) {
	if limit <= 0 || len(m.turnCounts) <= limit {
		return
	}
	type idleTurn struct {
		id       string
		lastUsed time.Time
	}
	var idle []idleTurn
	for id, tc := range m.turnCounts {
		if _, active := m.sessionLocks[id]; active {
			continue
		}
		idle = append(idle, idleTurn{id: id, lastUsed: tc.lastUsed})
	}
	if len(idle) == 0 {
		return
	}
	sort.Slice(idle, func(i, j int) bool {
		if idle[i].lastUsed.Equal(idle[j].lastUsed) {
			return idle[i].id < idle[j].id
		}
		return idle[i].lastUsed.Before(idle[j].lastUsed)
	})
	excess := len(m.turnCounts) - limit
	if excess > len(idle) {
		excess = len(idle)
	}
	for i := 0; i < excess; i++ {
		delete(m.turnCounts, idle[i].id)
	}
}

func (m *Manager) resolveRunWorkDir(ctx context.Context, opts RunOptions) (RunOptions, error) {
	isAGYNativeResume := opts.Engine == protocol.EngineAGY && strings.TrimSpace(opts.NativeID) != ""
	projTrimmed := strings.TrimSpace(opts.Project)
	isDefaultOrNativeProj := projTrimmed == "" || projTrimmed == "agy-native"

	if strings.TrimSpace(opts.WorkDir) != "" {
		absWork, err := filepath.Abs(filepath.Clean(opts.WorkDir))
		if err != nil {
			return opts, fmt.Errorf("resolve workdir %q: %w", opts.WorkDir, err)
		}

		if projTrimmed != "" && !(isAGYNativeResume && projTrimmed == "agy-native") {
			projDir, err := m.cfg.ResolveProject(opts.Project)
			if err != nil {
				return opts, err
			}
			canonicalProj, canonicalErr := CanonicalExistingDirectory(projDir)
			if canonicalErr != nil {
				return opts, fmt.Errorf("%w: project root is not a resolvable directory", config.ErrProjectNotAllowed)
			}
			resolvedWork, resolveErr := ResolveWorkspaceWithinRoot(canonicalProj, absWork)
			managed := isManagedWorktreeForProject(absWork, opts.Project, projDir)
			if resolveErr != nil && !managed {
				return opts, fmt.Errorf("%w: workdir %q outside allowlisted project %q", config.ErrProjectNotAllowed, opts.WorkDir, opts.Project)
			}
			if managed {
				resolvedWork, resolveErr = CanonicalExistingDirectory(absWork)
				if resolveErr != nil {
					return opts, fmt.Errorf("%w: invalid managed worktree %q", config.ErrProjectNotAllowed, opts.WorkDir)
				}
			}
			opts.ProjectDir = canonicalProj
			opts.WorkDir = resolvedWork
			return opts, nil
		}

		for _, p := range m.cfg.GetProjects() {
			projDir, err := m.cfg.ResolveProject(p.Name)
			if err != nil {
				continue
			}
			canonicalProj, canonicalErr := CanonicalExistingDirectory(projDir)
			if canonicalErr != nil {
				continue
			}
			resolvedWork, resolveErr := ResolveWorkspaceWithinRoot(canonicalProj, absWork)
			managed := isManagedWorktreeForProject(absWork, p.Name, projDir)
			if resolveErr == nil || managed {
				if managed {
					resolvedWork, resolveErr = CanonicalExistingDirectory(absWork)
				}
				if resolveErr != nil {
					continue
				}
				opts.Project = p.Name
				opts.ProjectDir = canonicalProj
				opts.WorkDir = resolvedWork
				return opts, nil
			}
		}

		if isAGYNativeResume && isDefaultOrNativeProj {
			if resolvedWork, resolveErr := CanonicalExistingDirectory(absWork); resolveErr == nil {
				opts.ProjectDir = resolvedWork
				opts.WorkDir = resolvedWork
				return opts, nil
			}
		}

		return opts, fmt.Errorf("%w: workdir %q does not match any allowlisted project", config.ErrProjectNotAllowed, opts.WorkDir)
	}

	if isAGYNativeResume && isDefaultOrNativeProj {
		projects := m.cfg.GetProjects()
		if len(projects) > 0 {
			for _, p := range projects {
				if projDir, rerr := m.cfg.ResolveProject(p.Name); rerr == nil {
					opts.Project = p.Name
					opts.ProjectDir = projDir
					opts.WorkDir = projDir
					return opts, nil
				}
			}
		}
		if home := agyDefaultUserHome(); home != "" {
			opts.ProjectDir = home
			opts.WorkDir = home
			return opts, nil
		}
		if wd, werr := os.Getwd(); werr == nil && wd != "" {
			opts.ProjectDir = wd
			opts.WorkDir = wd
			return opts, nil
		}
	}

	projDir, err := m.cfg.ResolveProject(opts.Project)
	if err != nil {
		return opts, err
	}
	opts.ProjectDir = projDir
	opts.WorkDir = projDir

	if opts.UseWorktree {
		wtDir, err := EnsureWorktree(ctx, projDir, opts.SessionID)
		if err != nil {
			return opts, err
		}
		opts.WorkDir = wtDir
	}

	return opts, nil
}

// DiscoverSessions collects and redacts native session metadata across all registered adapters.
func (m *Manager) DiscoverSessions(ctx context.Context) []protocol.SessionSyncEntry {
	projects := m.cfg.GetProjects()
	var all []protocol.SessionSyncEntry
	for _, adapter := range m.adapters {
		if ctx.Err() != nil {
			break
		}
		entries, err := adapter.DiscoverSessions(ctx, projects)
		if err != nil {
			continue
		}
		for i := range entries {
			entries[i].Title = protocol.RedactText(entries[i].Title)
			for j := range entries[i].RecentEvents {
				entries[i].RecentEvents[j].Payload = protocol.RedactJSON(entries[i].RecentEvents[j].Payload)
			}
			all = append(all, entries[i])
		}
	}

	sort.Slice(all, func(i, j int) bool {
		if all[i].UpdatedAt.Equal(all[j].UpdatedAt) {
			if all[i].Engine == all[j].Engine {
				return all[i].NativeID < all[j].NativeID
			}
			return all[i].Engine < all[j].Engine
		}
		return all[i].UpdatedAt.After(all[j].UpdatedAt)
	})
	return all
}

// ReadHistory delegates cold session history pagination to the requested engine adapter and redacts payloads.
func (m *Manager) ReadHistory(ctx context.Context, req protocol.ReadHistoryRequest) (protocol.ReadHistoryResponse, error) {
	adapter, ok := m.adapters[req.Engine]
	if !ok {
		return protocol.ReadHistoryResponse{}, fmt.Errorf("unsupported engine %q", req.Engine)
	}

	if req.Limit <= 0 {
		req.Limit = defaultHistoryLimit
	}
	if req.Limit > maxHistoryLimit {
		req.Limit = maxHistoryLimit
	}

	var projectDir string
	project := strings.TrimSpace(req.Project)
	isAGYNativeHistory := req.Engine == protocol.EngineAGY && strings.TrimSpace(req.NativeID) != "" && (project == "" || project == "agy-native")
	if isAGYNativeHistory {
		// AGY history is resolved by native identity inside node-owned storage,
		// never from a workspace path. The discovery marker is not an allowlist
		// project, and an old workspace may have moved or no longer exist.
		req.Project = ""
		req.WorkDir = ""
	} else if project != "" {
		resolved, err := m.cfg.ResolveProject(req.Project)
		if err != nil {
			return protocol.ReadHistoryResponse{}, err
		}
		canonical, err := CanonicalExistingDirectory(resolved)
		if err != nil {
			return protocol.ReadHistoryResponse{}, fmt.Errorf("%w: project root is not a resolvable directory", config.ErrProjectNotAllowed)
		}
		projectDir = canonical
	} else if strings.TrimSpace(req.WorkDir) != "" {
		absWork, err := filepath.Abs(filepath.Clean(req.WorkDir))
		if err == nil {
			projects := m.cfg.GetProjects()
			for _, p := range projects {
				projDir, rerr := m.cfg.ResolveProject(p.Name)
				if rerr == nil {
					resolvedWork, resolveErr := ResolveWorkspaceWithinRoot(projDir, absWork)
					if resolveErr != nil && !isManagedWorktreeForProject(absWork, p.Name, projDir) {
						continue
					}
					if resolveErr != nil {
						resolvedWork, resolveErr = CanonicalExistingDirectory(absWork)
						if resolveErr != nil {
							continue
						}
					}
					canonicalRoot, rootErr := CanonicalExistingDirectory(projDir)
					if rootErr != nil {
						continue
					}
					projectDir = canonicalRoot
					req.WorkDir = resolvedWork
					break
				}
			}
			if projectDir == "" && len(projects) > 0 {
				return protocol.ReadHistoryResponse{}, fmt.Errorf("%w: workdir %q does not match any allowlisted project", config.ErrProjectNotAllowed, req.WorkDir)
			}
			if projectDir == "" {
				projectDir = absWork
			}
		}
	}

	resp, err := adapter.ReadHistory(ctx, req, projectDir)
	if err != nil {
		return resp, err
	}
	if resp.SessionID == "" {
		resp.SessionID = req.SessionID
	}
	for i := range resp.Events {
		resp.Events[i].Payload = protocol.RedactJSON(resp.Events[i].Payload)
	}
	return resp, nil
}

// --- Shared cross-adapter helpers ---

func resolveBinary(envVar, defaultName string) string {
	if v := strings.TrimSpace(os.Getenv(envVar)); v != "" {
		return v
	}
	return defaultName
}

func commandAvailable(bin string) bool {
	if strings.TrimSpace(bin) == "" {
		return false
	}
	_, err := exec.LookPath(bin)
	return err == nil
}

func resolveHomeDir(envVar string, defaultSubdirs ...string) string {
	if v := strings.TrimSpace(os.Getenv(envVar)); v != "" {
		return filepath.Clean(v)
	}
	home, err := os.UserHomeDir()
	if err != nil || strings.TrimSpace(home) == "" {
		home = os.TempDir()
	}
	parts := append([]string{home}, defaultSubdirs...)
	return filepath.Join(parts...)
}

func isSubpathOrEqual(base, target string) bool {
	absBase, err1 := filepath.Abs(filepath.Clean(base))
	absTarget, err2 := filepath.Abs(filepath.Clean(target))
	if err1 != nil || err2 != nil {
		return false
	}
	if runtime.GOOS == "windows" {
		absBase = strings.ToLower(absBase)
		absTarget = strings.ToLower(absTarget)
	}
	rel, err := filepath.Rel(absBase, absTarget)
	if err != nil {
		return false
	}
	if rel == "." {
		return true
	}
	return rel != ".." && !strings.HasPrefix(rel, ".."+string(filepath.Separator)) && !filepath.IsAbs(rel)
}

func isManagedWorktreeForProject(workDir, projectName, projDir string) bool {
	root := WorktreesRoot()
	canonicalRoot, rootErr := CanonicalExistingDirectory(root)
	canonicalWork, workErr := CanonicalExistingDirectory(workDir)
	if rootErr != nil || workErr != nil || !isSubpathOrEqual(canonicalRoot, canonicalWork) {
		return false
	}
	if filepath.Clean(canonicalWork) == filepath.Clean(canonicalRoot) {
		return false
	}
	base := filepath.Base(canonicalWork)
	for _, candidate := range []string{sanitizeSlug(projectName), sanitizeSlug(filepath.Base(projDir))} {
		if candidate != "" && strings.HasPrefix(strings.ToLower(base), strings.ToLower(candidate)+"-") {
			return true
		}
	}
	return false
}

func newTranscriptEvent(sessionID string, seq int64, kind string, payload any, emittedAt time.Time) protocol.TranscriptEvent {
	raw, err := json.Marshal(payload)
	if err != nil {
		raw = json.RawMessage(`{}`)
	}
	if emittedAt.IsZero() {
		emittedAt = time.Now().UTC()
	}
	return protocol.TranscriptEvent{
		EventID:   uuid.NewString(),
		SessionID: sessionID,
		Seq:       seq,
		Kind:      kind,
		Payload:   protocol.RedactJSON(raw),
		EmittedAt: emittedAt.UTC(),
	}
}

func newHistoricalEvent(sessionID string, seq int64, kind string, payload any, emittedAt time.Time) protocol.TranscriptEvent {
	raw, err := json.Marshal(payload)
	if err != nil {
		raw = json.RawMessage(`{}`)
	}
	var ts time.Time
	if !emittedAt.IsZero() {
		ts = emittedAt.UTC()
	}
	return protocol.TranscriptEvent{
		EventID:   deterministicEventID(sessionID, strconv.FormatInt(seq, 10), kind),
		SessionID: sessionID,
		Seq:       seq,
		Kind:      kind,
		Payload:   protocol.RedactJSON(raw),
		EmittedAt: ts,
	}
}

func deterministicEventID(parts ...string) string {
	h := sha256.New()
	for _, p := range parts {
		_, _ = h.Write([]byte(p))
		_, _ = h.Write([]byte{0})
	}
	return "evt_" + hex.EncodeToString(h.Sum(nil))[:32]
}

func paginateEvents(sessionID string, events []protocol.TranscriptEvent, beforeSeq int64, limit int) protocol.ReadHistoryResponse {
	if limit <= 0 {
		limit = defaultHistoryLimit
	}
	if limit > maxHistoryLimit {
		limit = maxHistoryLimit
	}

	normalized := make([]protocol.TranscriptEvent, 0, len(events))
	for i, ev := range events {
		if ev.Seq <= 0 {
			ev.Seq = int64(i + 1)
		}
		if ev.SessionID == "" {
			ev.SessionID = sessionID
		}
		if ev.EventID == "" {
			ev.EventID = deterministicEventID(sessionID, strconv.FormatInt(ev.Seq, 10), ev.Kind)
		}
		ev.Payload = protocol.RedactJSON(ev.Payload)
		if beforeSeq > 0 && ev.Seq >= beforeSeq {
			continue
		}
		normalized = append(normalized, ev)
	}

	hasMore := false
	if len(normalized) > limit {
		hasMore = true
		normalized = normalized[len(normalized)-limit:]
	}
	if normalized == nil {
		normalized = []protocol.TranscriptEvent{}
	}
	return protocol.ReadHistoryResponse{
		SessionID: sessionID,
		Events:    normalized,
		HasMore:   hasMore,
	}
}

func matchProjectForWorkDir(workDir string, projects []config.ProjectConfig) string {
	if strings.TrimSpace(workDir) == "" {
		return ""
	}
	for _, p := range projects {
		if strings.TrimSpace(p.Path) == "" {
			continue
		}
		cfg := &config.NodeConfig{Projects: []config.ProjectConfig{p}}
		projDir, err := cfg.ResolveProject(p.Name)
		if err != nil {
			continue
		}
		if isSubpathOrEqual(projDir, workDir) || isManagedWorktreeForProject(workDir, p.Name, projDir) {
			return p.Name
		}
	}
	return ""
}

func discoveryMaxAge() time.Duration {
	if raw := strings.TrimSpace(os.Getenv("AGF_DISCOVERY_MAX_AGE_DAYS")); raw != "" {
		if days, err := strconv.Atoi(raw); err == nil && days > 0 {
			return time.Duration(days) * 24 * time.Hour
		}
	}
	return defaultDiscoveryMaxAge
}

func collectRecentFiles(
	ctx context.Context,
	root string,
	exts []string,
	skipDirs map[string]bool,
	maxFiles int,
	maxAge time.Duration,
) []string {
	if strings.TrimSpace(root) == "" {
		return nil
	}
	if _, err := os.Stat(root); err != nil {
		return nil
	}

	extSet := make(map[string]bool, len(exts))
	for _, ext := range exts {
		extSet[strings.ToLower(ext)] = true
	}

	type candidate struct {
		path    string
		modTime time.Time
	}

	now := time.Now()
	cleanRoot := filepath.Clean(root)
	var candidates []candidate

	_ = filepath.WalkDir(cleanRoot, func(path string, d fs.DirEntry, err error) error {
		if ctx != nil && ctx.Err() != nil {
			return fs.SkipAll
		}
		if err != nil {
			return nil
		}
		if d.IsDir() {
			if path != cleanRoot {
				base := strings.ToLower(d.Name())
				if base == ".git" || base == "node_modules" || skipDirs[base] {
					return filepath.SkipDir
				}
			}
			return nil
		}
		if len(extSet) > 0 && !extSet[strings.ToLower(filepath.Ext(d.Name()))] {
			return nil
		}
		info, ierr := d.Info()
		if ierr != nil || info.IsDir() {
			return nil
		}
		modTime := info.ModTime()
		if maxAge > 0 && now.Sub(modTime) > maxAge {
			return nil
		}
		candidates = append(candidates, candidate{path: path, modTime: modTime})
		return nil
	})

	sort.Slice(candidates, func(i, j int) bool {
		if candidates[i].modTime.Equal(candidates[j].modTime) {
			return candidates[i].path < candidates[j].path
		}
		return candidates[i].modTime.After(candidates[j].modTime)
	})

	if maxFiles > 0 && len(candidates) > maxFiles {
		candidates = candidates[:maxFiles]
	}

	out := make([]string, len(candidates))
	for i, c := range candidates {
		out[i] = c.path
	}
	return out
}
