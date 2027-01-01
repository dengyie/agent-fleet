package agents

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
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
