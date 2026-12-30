package agents

import (
	"bufio"
	"bytes"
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
	"regexp"
	"runtime"
	"sort"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/node/procutil"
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

type jsonlHistoryParser func(string, string, func(string, func(int, map[string]any)) error) parsedSessionMeta

// readJSONLHistoryPage reads only a bounded byte window from an append-only native
// JSONL transcript. Its continuation is a byte boundary plus a short content
// fingerprint; it never includes a local path or a vendor event/sequence value.
func readJSONLHistoryPage(path, sessionID string, req protocol.ReadHistoryRequest, parse jsonlHistoryParser) (protocol.ReadHistoryResponse, error) {

	f, err := os.Open(path)
	if err != nil {
		return protocol.ReadHistoryResponse{}, err
	}
	defer f.Close()
	info, err := f.Stat()
	if err != nil {
		return protocol.ReadHistoryResponse{}, err
	}
	if !info.Mode().IsRegular() {
		return protocol.ReadHistoryResponse{}, fmt.Errorf("native history source is not a regular file")
	}
	size := info.Size()
	prefixLength := min(int64(256), size)
	fingerprint, err := jsonlSourceFingerprint(f, prefixLength)
	if err != nil {
		return protocol.ReadHistoryResponse{}, err
	}
	end := size
	boundaryOffset := int64(0)
	boundaryOrdinal := int64(0)
	if req.SourceBeforeCursor != "" {
		cursorFingerprint, cursorPrefixLength, offset, ordinal, decodeErr := decodeJSONLSourceCursor(req.SourceBeforeCursor)
		if decodeErr != nil || cursorPrefixLength > size || offset > size {
			return protocol.ReadHistoryResponse{}, fmt.Errorf("native history continuation is invalid")
		}
		fingerprint, err = jsonlSourceFingerprint(f, cursorPrefixLength)
		if err != nil || cursorFingerprint != fingerprint {
			return protocol.ReadHistoryResponse{}, fmt.Errorf("native history continuation is invalid")
		}
		prefixLength = cursorPrefixLength
		boundaryOffset, boundaryOrdinal = offset, ordinal
		end = offset
		if ordinal > 0 {
			if offset > 0 {
				var previous [1]byte
				if _, err := f.ReadAt(previous[:], offset-1); err != nil || previous[0] != '\n' {
					return protocol.ReadHistoryResponse{}, fmt.Errorf("native history continuation boundary is invalid")
				}
			}
			reader := bufio.NewReaderSize(io.NewSectionReader(f, offset, min(size-offset, maxHistoryPageBytes)), 32*1024)
			line, readErr := reader.ReadBytes('\n')
			if readErr != nil && !errors.Is(readErr, io.EOF) {
				return protocol.ReadHistoryResponse{}, readErr
			}
			end = offset + int64(len(line))
			if int64(len(line)) == maxHistoryPageBytes && line[len(line)-1] != '\n' {
				return protocol.ReadHistoryResponse{}, fmt.Errorf("native history continuation line exceeds byte bound")
			}

		}
	}
	start := end - maxHistoryPageBytes
	if start < 0 {
		start = 0
	}
	window := make([]byte, int(end-start))
	if _, err := f.ReadAt(window, start); err != nil {
		return protocol.ReadHistoryResponse{}, fmt.Errorf("native history source changed during read")
	}
	if start > 0 {
		var previous [1]byte
		if _, err := f.ReadAt(previous[:], start-1); err != nil {
			return protocol.ReadHistoryResponse{}, err
		}
		if previous[0] != '\n' {
			aligned := bytes.IndexByte(window, '\n')
			if aligned < 0 {
				return protocol.ReadHistoryResponse{SessionID: sessionID, Events: []protocol.TranscriptEvent{}, HistoryQuality: protocol.HistoryQualityPartial}, nil
			}
			start += int64(aligned + 1)
			window = window[aligned+1:]
		}
	}
	legacyBoundary := req.SourceBeforeCursor == "" && (req.BeforeSeq > 0 || req.BeforeEventID != "")
	// Global legacy line numbers can only be recovered within this byte budget.
	if legacyBoundary && start > 0 {
		return protocol.ReadHistoryResponse{SessionID: sessionID, Events: []protocol.TranscriptEvent{}, HistoryQuality: protocol.HistoryQualityPartial}, nil
	}

	lineStart := jsonlLastLinesStart(window, maxHistorySourceLines)
	if legacyBoundary {
		lineStart = 0
	}
	windowStart := start + int64(lineStart)
	window = window[lineStart:]
	lineOffsets := make(map[int]int64)
	lineNum := 0
	for pos := 0; pos < len(window); {
		lineNum++
		lineOffsets[lineNum] = windowStart + int64(pos)
		next := bytes.IndexByte(window[pos:], '\n')
		if next < 0 {
			break
		}
		pos += next + 1
	}
	readFn := func(_ string, fn func(int, map[string]any)) error {
		localLine := 0
		return decodeJSONLFromReader(bufio.NewReaderSize(bytes.NewReader(window), 64*1024), &localLine, fn)
	}
	events := parse(path, sessionID, readFn).events
	if legacyBoundary {
		eligible := events[:0]
		for _, ev := range events {
			if req.BeforeEventID == "" && ev.Seq < req.BeforeSeq {
				eligible = append(eligible, ev)
			}
		}
		events = eligible
	}
	eventOffsets := make([]int64, len(events))
	eventOrdinals := make([]int64, len(events))
	filtered := make([]protocol.TranscriptEvent, 0, len(events))
	filteredOffsets := make([]int64, 0, len(events))
	filteredOrdinals := make([]int64, 0, len(events))
	for i := range events {
		line := int(events[i].Seq / 1000)
		ordinal := events[i].Seq % 1000
		if offset, ok := lineOffsets[line]; ok {
			eventOffsets[i] = offset
			eventOrdinals[i] = ordinal
			events[i].EventID = deterministicEventID(sessionID, strconv.FormatInt(offset, 10), strconv.FormatInt(ordinal, 10), events[i].Kind)
			if req.SourceBeforeCursor != "" && offset == boundaryOffset && boundaryOrdinal > 0 && ordinal >= boundaryOrdinal {
				continue
			}
			filtered = append(filtered, events[i])
			filteredOffsets = append(filteredOffsets, offset)
			filteredOrdinals = append(filteredOrdinals, ordinal)
		}
	}
	events, eventOffsets, eventOrdinals = filtered, filteredOffsets, filteredOrdinals
	limit := req.Limit
	if limit < 1 {
		limit = defaultHistoryLimit
	}
	if limit > maxHistoryLimit {
		limit = maxHistoryLimit
	}
	truncated := len(events) > limit
	if truncated {
		events = events[len(events)-limit:]
		eventOffsets = eventOffsets[len(eventOffsets)-limit:]
		eventOrdinals = eventOrdinals[len(eventOrdinals)-limit:]
	}
	if events == nil {
		events = []protocol.TranscriptEvent{}
	}
	more := false
	continuationOffset := windowStart
	continuationOrdinal := int64(0)
	if len(events) > 0 {
		continuationOffset = eventOffsets[0]
		continuationOrdinal = eventOrdinals[0]
		more = truncated || windowStart > 0
	} else {
		more = windowStart > 0
	}
	quality := protocol.HistoryQualityComplete
	next := ""
	if more {
		quality = protocol.HistoryQualityExact
		next = encodeJSONLSourceCursor(fingerprint, prefixLength, continuationOffset, continuationOrdinal)
	}
	if legacyBoundary {
		quality = protocol.HistoryQualityPartial
		next = ""
	}
	return protocol.ReadHistoryResponse{
		SessionID:        sessionID,
		Events:           events,
		HasMore:          more,
		NextSourceCursor: next,
		HistoryQuality:   quality,
	}, nil
}

func jsonlSourceFingerprint(f *os.File, prefixLength int64) (string, error) {
	buf := make([]byte, int(prefixLength))
	if prefixLength > 0 {
		if _, err := f.ReadAt(buf, 0); err != nil && !errors.Is(err, io.EOF) {
			return "", err
		}
	}
	digest := sha256.Sum256(buf)
	return hex.EncodeToString(digest[:8]), nil
}

func jsonlLastLinesStart(data []byte, maxLines int) int {
	if maxLines <= 0 || len(data) == 0 {
		return 0
	}
	end := len(data)
	if data[end-1] == '\n' {
		end--
	}
	lineCount := 1
	for i := end - 1; i >= 0; i-- {
		if data[i] != '\n' {
			continue
		}
		lineCount++
		if lineCount > maxLines {
			return i + 1
		}
	}
	return 0
}

func encodeJSONLSourceCursor(fingerprint string, prefixLength, offset, ordinal int64) string {
	return "j1." + fingerprint + "." + strconv.FormatInt(prefixLength, 36) + "." + strconv.FormatInt(offset, 36) + "." + strconv.FormatInt(ordinal, 36)
}

func decodeJSONLSourceCursor(cursor string) (string, int64, int64, int64, error) {
	parts := strings.Split(cursor, ".")
	if len(parts) != 5 || parts[0] != "j1" || len(parts[1]) != 16 || len(parts[2]) == 0 || len(parts[3]) == 0 || len(parts[4]) == 0 || len(cursor) > 64 {
		return "", 0, 0, 0, fmt.Errorf("invalid native history cursor")
	}
	if _, err := hex.DecodeString(parts[1]); err != nil {
		return "", 0, 0, 0, fmt.Errorf("invalid native history fingerprint")
	}
	prefixLength, prefixErr := strconv.ParseInt(parts[2], 36, 64)
	offset, offsetErr := strconv.ParseInt(parts[3], 36, 64)
	ordinal, ordinalErr := strconv.ParseInt(parts[4], 36, 64)
	if prefixErr != nil || offsetErr != nil || ordinalErr != nil || prefixLength < 0 || prefixLength > 256 || offset < 0 || ordinal < 0 || ordinal > 999 {
		return "", 0, 0, 0, fmt.Errorf("invalid native history offset")
	}
	return parts[1], prefixLength, offset, ordinal, nil
}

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

func isApprovalApproved(dec protocol.ApprovalDecisionArgs) bool {
	if dec.Approved {
		return true
	}
	switch strings.ToLower(strings.TrimSpace(dec.Reason)) {
	case "approve", "approved", "allow", "allow_once", "yes":
		return true
	case "deny", "denied", "reject", "no":
		return false
	default:
		return false
	}
}

func maybeHandleStreamApproval(ctx context.Context, opts RunOptions, stdin io.Writer, rawObj map[string]any) bool {
	if len(rawObj) == 0 {
		return false
	}
	evType := strings.ToLower(strings.TrimSpace(extractString(rawObj, "type", "event")))
	switch evType {
	case "permission_request", "approval_request", "control_request", "exec_approval_request", "approval_required":
	default:
		return false
	}
	if opts.Engine == protocol.EngineAGY {
		return false
	}
	if opts.Engine == protocol.EngineClaudeCode && evType == "control_request" {
		reqObj, _ := rawObj["request"].(map[string]any)
		subtype := strings.ToLower(strings.TrimSpace(extractString(reqObj, "subtype")))
		if subtype == "request_user_dialog" {
			// Claude Code uses this control request for AskUserQuestion. Leave it
			// to maybeHandleStreamQuestion below instead of rejecting it as an
			// unsupported permission-control subtype.
			return false
		}
		if subtype != "can_use_tool" {
			if requestID := extractString(rawObj, "request_id", "requestId", "id"); requestID != "" && stdin != nil {
				writeClaudeControlResponse(stdin, requestID, nil, fmt.Sprintf("unsupported control request subtype %q", subtype))
				return true
			}
			return false
		}
	}
	if opts.Engine == protocol.EngineClaudeCode && evType == "control_request" && opts.RequestApproval == nil {
		reqObj, _ := rawObj["request"].(map[string]any)
		requestID := extractString(rawObj, "request_id", "requestId", "id")
		permission := map[string]any{
			"behavior": "deny", "message": ErrApprovalDenied.Error(),
			"toolUseID": extractString(reqObj, "tool_use_id", "toolUseID"),
		}
		if requestID != "" && stdin != nil {
			writeClaudeControlResponse(stdin, requestID, permission, "")
			return true
		}
		return false
	}
	if opts.RequestApproval == nil {
		return false
	}

	reqObj := rawObj
	if nested, ok := rawObj["request"].(map[string]any); ok && nested != nil {
		reqObj = nested
	} else if nested, ok := rawObj["payload"].(map[string]any); ok && nested != nil {
		reqObj = nested
	}

	requestID := extractString(rawObj, "request_id", "requestId", "id", "call_id")
	if requestID == "" {
		requestID = extractString(reqObj, "request_id", "requestId", "id", "call_id")
	}
	if requestID == "" {
		requestID = uuid.NewString()
	}

	tool := extractString(reqObj, "tool", "tool_name", "name")
	if tool == "" {
		tool = extractString(rawObj, "tool", "tool_name", "name")
	}
	if tool == "" {
		tool = string(opts.Engine)
	}

	command := extractString(reqObj, "command", "cmd")
	if command == "" {
		command = extractString(rawObj, "command", "cmd")
	}

	var argsRaw json.RawMessage
	for _, candidate := range []any{reqObj["args"], reqObj["input"], reqObj["arguments"], rawObj["args"], rawObj["input"], rawObj["arguments"]} {
		if candidate == nil {
			continue
		}
		if raw, merr := json.Marshal(candidate); merr == nil && len(raw) > 0 && string(raw) != "null" {
			argsRaw = protocol.RedactJSON(raw)
			if command == "" {
				if argMap, ok := candidate.(map[string]any); ok {
					command = extractString(argMap, "command", "cmd", "path", "file_path")
				}
			}
			break
		}
	}

	summary := extractString(reqObj, "summary", "message", "description", "reason")
	if summary == "" {
		summary = extractString(rawObj, "summary", "message", "description", "reason")
	}
	if summary == "" {
		if command != "" {
			summary = fmt.Sprintf("Approve %s: %s", tool, truncateTitle(command, 160))
		} else {
			summary = fmt.Sprintf("Approve %s tool execution", tool)
		}
	}

	riskLevel := strings.ToLower(strings.TrimSpace(extractString(reqObj, "risk_level", "riskLevel", "risk")))
	if riskLevel == "" {
		riskLevel = strings.ToLower(strings.TrimSpace(extractString(rawObj, "risk_level", "riskLevel", "risk")))
	}
	switch riskLevel {
	case "low", "medium", "high":
	default:
		riskLevel = "medium"
	}

	req := protocol.ApprovalRequestPayload{
		RequestID: requestID,
		SessionID: opts.SessionID,
		ToolName:  tool,
		Tool:      tool,
		Command:   protocol.RedactText(command),
		Summary:   protocol.RedactText(summary),
		RiskLevel: riskLevel,
		Input:     argsRaw,
		Args:      argsRaw,
	}

	dec, err := opts.RequestApproval(ctx, req)
	approved := err == nil && isApprovalApproved(dec)
	decision := "deny"
	if approved {
		decision = "allow"
	}

	if stdin != nil {
		var response any
		if opts.Engine == protocol.EngineClaudeCode && evType == "control_request" &&
			strings.EqualFold(extractString(reqObj, "subtype"), "can_use_tool") {
			toolUseID := extractString(reqObj, "tool_use_id", "toolUseID")
			permission := map[string]any{"behavior": "allow", "toolUseID": toolUseID}
			if !approved {
				message := strings.TrimSpace(dec.Reason)
				if err != nil {
					message = err.Error()
				}
				if message == "" {
					message = ErrApprovalDenied.Error()
				}
				permission = map[string]any{
					"behavior":  "deny",
					"message":   protocol.RedactText(message),
					"toolUseID": toolUseID,
				}
			}
			writeClaudeControlResponse(stdin, req.RequestID, permission, "")
			return true
		} else {
			response = map[string]any{
				"type":       "approval_decision",
				"request_id": req.RequestID,
				"decision":   decision,
				"approved":   approved,
				"reason":     protocol.RedactText(dec.Reason),
			}
		}
		respBytes, merr := json.Marshal(response)
		if merr == nil {
			_, _ = stdin.Write(append(respBytes, '\n'))
		}
	}
	return true
}

func writeClaudeControlResponse(stdin io.Writer, requestID string, result map[string]any, errorMessage string) {
	var response any
	if errorMessage != "" {
		response = map[string]any{
			"type": "control_response",
			"response": map[string]any{
				"subtype": "error", "request_id": requestID,
				"error": protocol.RedactText(errorMessage),
			},
		}
	} else {
		if result == nil {
			result = map[string]any{}
		}
		response = map[string]any{
			"type": "control_response",
			"response": map[string]any{
				"subtype": "success", "request_id": requestID, "response": result,
			},
		}
	}
	respBytes, err := json.Marshal(response)
	if err == nil {
		_, _ = stdin.Write(append(respBytes, '\n'))
	}
}

func maybeHandleStreamQuestion(ctx context.Context, opts RunOptions, stdin io.Writer, rawObj map[string]any) bool {
	if len(rawObj) == 0 {
		return false
	}

	evType := strings.ToLower(strings.TrimSpace(extractString(rawObj, "type", "event", "kind")))
	if opts.Engine == protocol.EngineAGY {
		return false
	}
	if opts.Engine == protocol.EngineClaudeCode {
		return maybeHandleClaudeUserDialog(ctx, opts, stdin, rawObj, evType)
	}
	isToolQuestion := false
	switch evType {
	case "question_request", "user_question", "ask_user_question", "input_request":
	case "tool_call", "tool_use":
		toolName := extractString(rawObj, "tool_name", "tool", "name")
		if !strings.EqualFold(toolName, "AskUserQuestion") && !strings.EqualFold(toolName, "ask_user_question") {
			return false
		}
		isToolQuestion = true
	default:
		return false
	}

	reqObj := rawObj
	for _, key := range []string{"request", "payload", "question", "input", "arguments"} {
		if m := coerceObjectMap(rawObj[key]); m != nil {
			reqObj = m
			break
		}
	}

	qItem := reqObj
	if questions, ok := reqObj["questions"].([]any); ok && len(questions) > 0 {
		if first, ok := questions[0].(map[string]any); ok && first != nil {
			qItem = first
		}
	}

	requestID := extractString(rawObj, "request_id", "requestId", "id", "call_id")
	if requestID == "" {
		requestID = extractString(reqObj, "request_id", "requestId", "id", "call_id")
	}
	if requestID == "" {
		requestID = extractString(qItem, "request_id", "requestId", "id", "call_id")
	}
	if requestID == "" {
		requestID = uuid.NewString()
	}

	prompt := extractString(qItem, "prompt", "question", "text", "message")
	if prompt == "" {
		prompt = extractString(reqObj, "prompt", "question", "text", "message")
	}
	if prompt == "" {
		prompt = extractString(rawObj, "prompt", "question", "text", "message")
	}
	if isToolQuestion && prompt == "" {
		return false
	}

	header := extractString(qItem, "header", "title", "label")
	if header == "" {
		header = extractString(reqObj, "header", "title", "label")
	}
	if header == "" {
		header = extractString(rawObj, "header", "title", "label")
	}
	if prompt == "" {
		prompt = header
		if prompt == "" {
			prompt = "Input requested"
		}
	}

	options := extractQuestionOptions(qItem, reqObj, rawObj)
	multiSelect := extractBoolDefault(false, qItem, reqObj, rawObj, "multi_select", "multiSelect")
	allowFreeform, hasAllowFreeform := extractOptionalBool(qItem, reqObj, rawObj, "allow_freeform", "allowFreeform")
	if !hasAllowFreeform && len(options) == 0 {
		allowFreeform = true
	}

	req := protocol.QuestionRequestPayload{
		RequestID:     requestID,
		SessionID:     opts.SessionID,
		CommandID:     opts.CommandID,
		Header:        protocol.RedactText(header),
		Prompt:        protocol.RedactText(prompt),
		Options:       options,
		MultiSelect:   multiSelect,
		AllowFreeform: allowFreeform,
		CreatedAt:     time.Now().UTC(),
	}

	var ans protocol.QuestionAnswerArgs
	var err error
	if opts.RequestQuestion == nil {
		ans = protocol.QuestionAnswerArgs{Dismissed: true}
		err = ErrQuestionDismissed
	} else {
		ans, err = opts.RequestQuestion(ctx, req)
	}
	dismissed := ans.Dismissed || errors.Is(err, ErrQuestionDismissed) || errors.Is(err, ErrQuestionTimedOut)
	if err != nil && !errors.Is(err, ErrQuestionDismissed) && !errors.Is(err, ErrQuestionTimedOut) {
		return true
	}

	if stdin != nil {
		selected := ans.SelectedOptionIDs
		if selected == nil {
			selected = []string{}
		}
		respBytes, merr := json.Marshal(map[string]any{
			"type":                "question_answer",
			"request_id":          req.RequestID,
			"answer":              protocol.RedactText(ans.Answer),
			"selected_option_ids": selected,
			"dismissed":           dismissed,
		})
		if merr == nil {
			_, _ = stdin.Write(append(respBytes, '\n'))
		}
	}
	return true
}

func maybeHandleClaudeUserDialog(ctx context.Context, opts RunOptions, stdin io.Writer, rawObj map[string]any, evType string) bool {
	if evType != "control_request" {
		return false
	}
	reqObj, _ := rawObj["request"].(map[string]any)
	if reqObj == nil || !strings.EqualFold(extractString(reqObj, "subtype"), "request_user_dialog") {
		return false
	}
	requestID := extractString(rawObj, "request_id", "requestId", "id")
	if requestID == "" || stdin == nil {
		return true
	}
	cancel := func() {
		writeClaudeControlResponse(stdin, requestID, map[string]any{"behavior": "cancelled"}, "")
	}
	if !strings.EqualFold(extractString(reqObj, "dialog_kind"), "AskUserQuestionPermissionDialog") {
		cancel()
		return true
	}
	if opts.RequestQuestion == nil {
		cancel()
		return true
	}
	payload, _ := reqObj["payload"].(map[string]any)
	questions, _ := payload["questions"].([]any)
	if len(questions) != 1 {
		cancel()
		return true
	}
	question, _ := questions[0].(map[string]any)
	if question == nil {
		cancel()
		return true
	}
	prompt := strings.TrimSpace(extractString(question, "question"))
	header := strings.TrimSpace(extractString(question, "header"))
	if prompt == "" {
		cancel()
		return true
	}
	options := extractQuestionOptions(question)
	if len(options) == 0 || len(options) > 4 {
		cancel()
		return true
	}
	request := protocol.QuestionRequestPayload{
		RequestID:     requestID,
		SessionID:     opts.SessionID,
		CommandID:     opts.CommandID,
		Header:        protocol.RedactText(header),
		Prompt:        protocol.RedactText(prompt),
		Options:       options,
		AllowFreeform: true,
		CreatedAt:     time.Now().UTC(),
	}
	answer, err := opts.RequestQuestion(ctx, request)
	if err != nil || answer.Dismissed || ctx.Err() != nil {
		cancel()
		return true
	}
	selected := make(map[string]struct{}, len(answer.SelectedOptionIDs))
	for _, id := range answer.SelectedOptionIDs {
		selected[id] = struct{}{}
	}
	answerText := strings.TrimSpace(answer.Answer)
	if answerText == "" {
		for _, option := range options {
			if _, ok := selected[option.ID]; ok {
				answerText = option.Label
				break
			}
		}
	}
	if answerText == "" {
		cancel()
		return true
	}
	result := map[string]any{
		"behavior": "completed",
		"result": map[string]any{
			"questions": []any{map[string]any{
				"question": request.Prompt,
				"header":   request.Header,
				"options":  options,
			}},
			"answers": map[string]string{request.Prompt: protocol.RedactText(answerText)},
		},
	}
	writeClaudeControlResponse(stdin, requestID, result, "")
	return true
}

func coerceObjectMap(v any) map[string]any {
	switch x := v.(type) {
	case map[string]any:
		return x
	case string:
		trimmed := strings.TrimSpace(x)
		if strings.HasPrefix(trimmed, "{") {
			var out map[string]any
			if json.Unmarshal([]byte(trimmed), &out) == nil {
				return out
			}
		}
	}
	return nil
}

func extractQuestionOptions(sources ...map[string]any) []protocol.QuestionOption {
	var rawList []any
	for _, src := range sources {
		if src == nil {
			continue
		}
		for _, key := range []string{"options", "choices"} {
			if list, ok := src[key].([]any); ok && len(list) > 0 {
				rawList = list
				break
			}
		}
		if len(rawList) > 0 {
			break
		}
	}
	if len(rawList) == 0 {
		return nil
	}
	out := make([]protocol.QuestionOption, 0, len(rawList))
	for i, item := range rawList {
		switch x := item.(type) {
		case string:
			label := protocol.RedactText(strings.TrimSpace(x))
			if label == "" {
				continue
			}
			out = append(out, protocol.QuestionOption{
				ID:    label,
				Label: label,
			})
		case map[string]any:
			label := extractString(x, "label", "title", "name", "text", "value")
			id := extractString(x, "id", "value", "key")
			desc := extractString(x, "description", "detail", "hint")
			if label == "" && id == "" {
				continue
			}
			if label == "" {
				label = id
			}
			if id == "" {
				id = label
				if id == "" {
					id = fmt.Sprintf("opt-%d", i+1)
				}
			}
			out = append(out, protocol.QuestionOption{
				ID:          id,
				Label:       protocol.RedactText(label),
				Description: protocol.RedactText(desc),
			})
		}
	}
	return out
}

func extractOptionalBool(m1, m2, m3 map[string]any, keys ...string) (bool, bool) {
	for _, m := range []map[string]any{m1, m2, m3} {
		if m == nil {
			continue
		}
		for _, k := range keys {
			if v, ok := m[k]; ok {
				if b, isBool := v.(bool); isBool {
					return b, true
				}
			}
		}
	}
	return false, false
}

func extractBoolDefault(def bool, m1, m2, m3 map[string]any, keys ...string) bool {
	if b, ok := extractOptionalBool(m1, m2, m3, keys...); ok {
		return b
	}
	return def
}

type lockedWriter struct {
	mu sync.Mutex
	w  io.Writer
}

func (lw *lockedWriter) Write(p []byte) (int, error) {
	lw.mu.Lock()
	defer lw.mu.Unlock()
	return lw.w.Write(p)
}

// streamCLI executes a CLI binary, feeding each trimmed non-empty stdout line to onLine.
// Uses bufio.Reader so arbitrarily large JSON lines never trigger bufio.ErrTooLong.
func streamCLI(ctx context.Context, bin string, args []string, workDir string, env []string, onLine func(line []byte)) (string, error) {
	return streamCLIWithStdin(ctx, bin, args, workDir, env, false, func(line []byte, _ io.Writer) {
		if onLine != nil {
			onLine(line)
		}
	})
}

func streamCLIWithStdin(ctx context.Context, bin string, args []string, workDir string, env []string, enableStdin bool, onLine func(line []byte, stdin io.Writer)) (string, error) {
	return streamCLIWithLiveStdin(ctx, bin, args, workDir, env, enableStdin, nil, onLine)
}

func streamCLIWithLiveStdin(
	ctx context.Context,
	bin string,
	args []string,
	workDir string,
	env []string,
	enableStdin bool,
	onLiveStdin func(io.Writer),
	onLine func(line []byte, stdin io.Writer),
) (string, error) {
	return streamCLIWithLiveStdinInput(ctx, bin, args, workDir, env, enableStdin, nil, false, onLiveStdin, onLine)
}

func streamCLIWithLiveStdinInput(
	ctx context.Context,
	bin string,
	args []string,
	workDir string,
	env []string,
	enableStdin bool,
	initialInput []byte,
	closeStdinOnResult bool,
	onLiveStdin func(io.Writer),
	onLine func(line []byte, stdin io.Writer),
) (string, error) {
	cmd := exec.CommandContext(ctx, bin, args...)
	procutil.PrepareProcessGroup(cmd)
	procutil.HideConsoleWindow(cmd)
	if workDir != "" {
		cmd.Dir = workDir
	}
	if len(env) > 0 {
		cmd.Env = env
	}

	var stdinPipe io.WriteCloser
	var stdinWriter io.Writer
	if enableStdin {
		sp, err := cmd.StdinPipe()
		if err != nil {
			return "", fmt.Errorf("stdin pipe: %w", err)
		}
		stdinPipe = sp
		stdinWriter = &lockedWriter{w: sp}
	}

	stdout, err := cmd.StdoutPipe()
	if err != nil {
		if stdinPipe != nil {
			_ = stdinPipe.Close()
		}
		return "", fmt.Errorf("stdout pipe: %w", err)
	}
	var stderrBuf cappedBuffer
	stderrBuf.limit = maxStderrBytes
	cmd.Stderr = &stderrBuf

	if err := cmd.Start(); err != nil {
		if stdinPipe != nil {
			_ = stdinPipe.Close()
		}
		return "", fmt.Errorf("start %s: %w", bin, err)
	}
	cleanupTree := procutil.AttachProcessTree(cmd)
	defer cleanupTree()

	if stdinWriter != nil && len(initialInput) > 0 {
		if _, err := stdinWriter.Write(initialInput); err != nil {
			_ = stdinPipe.Close()
			_ = cmd.Wait()
			return stderrBuf.String(), fmt.Errorf("write %s initial stdin: %w", bin, err)
		}
	}

	if stdinWriter != nil && onLiveStdin != nil {
		onLiveStdin(stdinWriter)
		defer onLiveStdin(nil)
	}

	const maxCLILineBytes = 4 << 20
	reader := bufio.NewReaderSize(stdout, 64*1024)
	for {
		var lineBuf []byte
		truncated := false
		var readErr error
		for {
			fragment, ferr := reader.ReadSlice('\n')
			if errors.Is(ferr, bufio.ErrBufferFull) {
				if len(lineBuf) < maxCLILineBytes {
					remaining := maxCLILineBytes - len(lineBuf)
					if len(fragment) > remaining {
						lineBuf = append(lineBuf, fragment[:remaining]...)
						truncated = true
					} else {
						lineBuf = append(lineBuf, fragment...)
					}
				} else {
					truncated = true
				}
				continue
			}
			if len(lineBuf) < maxCLILineBytes {
				remaining := maxCLILineBytes - len(lineBuf)
				if len(fragment) > remaining {
					lineBuf = append(lineBuf, fragment[:remaining]...)
					truncated = true
				} else {
					lineBuf = append(lineBuf, fragment...)
				}
			} else {
				truncated = true
			}
			readErr = ferr
			break
		}
		trimmed := bytes.TrimSpace(lineBuf)
		if !truncated && len(trimmed) > 0 && onLine != nil {
			onLine(trimmed, stdinWriter)
		}
		if stdinPipe != nil && closeStdinOnResult && isCLIStreamResult(trimmed) {
			// Stream-json CLIs can stay open for another stdin message after
			// emitting the completed turn. This adapter owns one Hub turn per
			// process, so close the input side at the terminal result to let the
			// CLI exit and release the active-turn handle.
			_ = stdinPipe.Close()
			stdinPipe = nil
			stdinWriter = nil
			if onLiveStdin != nil {
				onLiveStdin(nil)
			}
		}
		if readErr != nil {
			if stdinPipe != nil {
				_ = stdinPipe.Close()
			}
			if !errors.Is(readErr, io.EOF) {
				_ = cmd.Wait()
				return stderrBuf.String(), fmt.Errorf("read %s stdout: %w", bin, readErr)
			}
			break
		}
	}

	if stdinPipe != nil {
		_ = stdinPipe.Close()
	}
	if err := cmd.Wait(); err != nil {
		errText := strings.TrimSpace(stderrBuf.String())
		if errText != "" {
			return errText, fmt.Errorf("%s failed: %w: %s", bin, err, protocol.RedactText(errText))
		}
		return "", fmt.Errorf("%s failed: %w", bin, err)
	}
	return strings.TrimSpace(stderrBuf.String()), nil
}

func isCLIStreamResult(line []byte) bool {
	var event struct {
		Type string `json:"type"`
		Kind string `json:"kind"`
	}
	if json.Unmarshal(line, &event) != nil {
		return false
	}
	for _, value := range []string{event.Type, event.Kind} {
		switch strings.ToLower(strings.TrimSpace(value)) {
		case "result", "turn.completed", "turn_result":
			return true
		}
	}
	return false
}

func streamJSONUserPrompt(prompt string) []byte {
	message := map[string]any{
		"type":       "user",
		"session_id": "",
		"message": map[string]any{
			"role":    "user",
			"content": []any{map[string]any{"type": "text", "text": prompt}},
		},
		"parent_tool_use_id": nil,
	}
	data, _ := json.Marshal(message)
	return data
}

type cappedBuffer struct {
	buf   bytes.Buffer
	limit int
}

func (b *cappedBuffer) Write(p []byte) (int, error) {
	if b.limit > 0 && b.buf.Len() < b.limit {
		rem := b.limit - b.buf.Len()
		if len(p) > rem {
			b.buf.Write(p[:rem])
		} else {
			b.buf.Write(p)
		}
	}
	return len(p), nil
}

func (b *cappedBuffer) String() string {
	return b.buf.String()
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

func decodeJSONLFromReader(reader *bufio.Reader, lineNum *int, fn func(lineNum int, obj map[string]any)) error {
	for {
		line, readErr := reader.ReadBytes('\n')
		if len(line) > 0 {
			*lineNum++
			trimmed := bytes.TrimSpace(line)
			if len(trimmed) > 0 {
				var obj map[string]any
				if err := json.Unmarshal(trimmed, &obj); err == nil && obj != nil {
					fn(*lineNum, obj)
				}
			}
		}
		if readErr != nil {
			if errors.Is(readErr, io.EOF) {
				return nil
			}
			return readErr
		}
	}
}

func readJSONLPrefix(path string, maxBytes int64, fn func(int, map[string]any)) error {
	f, err := os.Open(path)
	if err != nil {
		return err
	}
	defer f.Close()
	line := 0
	return decodeJSONLFromReader(bufio.NewReaderSize(io.LimitReader(f, maxBytes), 32*1024), &line, fn)
}

func readJSONLLines(path string, fn func(lineNum int, obj map[string]any)) error {
	f, err := os.Open(path)
	if err != nil {
		return err
	}
	defer f.Close()

	reader := bufio.NewReaderSize(f, 64*1024)
	lineNum := 0
	return decodeJSONLFromReader(reader, &lineNum, fn)
}

func countNewlinesInRange(f *os.File, startOffset, endOffset int64) (int, error) {
	if endOffset <= startOffset {
		return 0, nil
	}
	if _, err := f.Seek(startOffset, io.SeekStart); err != nil {
		return 0, err
	}
	buf := make([]byte, 32*1024)
	remaining := endOffset - startOffset
	count := 0
	for remaining > 0 {
		toRead := int64(len(buf))
		if remaining < toRead {
			toRead = remaining
		}
		n, err := f.Read(buf[:toRead])
		if n > 0 {
			count += bytes.Count(buf[:n], []byte{'\n'})
			remaining -= int64(n)
		}
		if err != nil {
			if errors.Is(err, io.EOF) {
				break
			}
			return count, err
		}
		if n == 0 {
			break
		}
	}
	return count, nil
}

func readJSONLHeadTail(path string, headBytes, tailBytes int64, onLine func(idx int, obj map[string]any)) error {
	if onLine == nil {
		return nil
	}
	if headBytes < 0 {
		headBytes = 0
	}
	if tailBytes < 0 {
		tailBytes = 0
	}

	f, err := os.Open(path)
	if err != nil {
		return err
	}
	info, statErr := f.Stat()
	if statErr != nil {
		_ = f.Close()
		return statErr
	}
	size := info.Size()
	if size <= headBytes+tailBytes {
		_ = f.Close()
		return readJSONLLines(path, onLine)
	}
	defer f.Close()

	lineNum := 0
	var headEnd int64
	if headBytes > 0 {
		headBuf := make([]byte, headBytes)
		n, readErr := io.ReadFull(f, headBuf)
		if readErr != nil && !errors.Is(readErr, io.EOF) && !errors.Is(readErr, io.ErrUnexpectedEOF) {
			return readErr
		}
		headBuf = headBuf[:n]
		if lastNL := bytes.LastIndexByte(headBuf, '\n'); lastNL >= 0 {
			headEnd = int64(lastNL + 1)
			headSlice := headBuf[:headEnd]
			if err := decodeJSONLFromReader(bufio.NewReaderSize(bytes.NewReader(headSlice), 64*1024), &lineNum, onLine); err != nil {
				return err
			}
		}
	}

	if tailBytes > 0 {
		tailStart := size - tailBytes
		if tailStart <= headEnd {
			if _, err := f.Seek(headEnd, io.SeekStart); err != nil {
				return err
			}
			return decodeJSONLFromReader(bufio.NewReaderSize(f, 64*1024), &lineNum, onLine)
		}

		skippedNewlines, cerr := countNewlinesInRange(f, headEnd, tailStart)
		if cerr != nil {
			return cerr
		}
		lineNum += skippedNewlines

		if _, err := f.Seek(tailStart, io.SeekStart); err != nil {
			return err
		}
		tailReader := bufio.NewReaderSize(f, 64*1024)
		// Skip through the first newline so a partial leading line is not decoded.
		skippedLine, err := tailReader.ReadBytes('\n')
		if len(skippedLine) > 0 && skippedLine[len(skippedLine)-1] == '\n' {
			lineNum++
		}
		if err != nil {
			if errors.Is(err, io.EOF) {
				return nil
			}
			return err
		}
		if err := decodeJSONLFromReader(tailReader, &lineNum, onLine); err != nil {
			return err
		}
	}

	return nil
}

// normalizeStatusEventPayload normalizes status strings in adapter status events:
// "completed" maps to protocol.StatusIdle ("idle"), and non-canonical statuses
// like "rotating" or "queued" are demoted to kind "info".
func normalizeStatusEventPayload(obj map[string]any) (string, map[string]any) {
	rawStatus := strings.ToLower(strings.TrimSpace(extractString(obj, "status")))
	if rawStatus == "" {
		return "status", obj
	}
	norm, ok := protocol.NormalizeSessionStatus(protocol.SessionStatus(rawStatus))
	if !ok {
		return "info", obj
	}
	cloned := make(map[string]any, len(obj))
	for k, v := range obj {
		cloned[k] = v
	}
	cloned["status"] = string(norm)
	return "status", cloned
}

func extractString(m map[string]any, keys ...string) string {
	for _, k := range keys {
		if v, ok := m[k]; ok {
			if s, ok := v.(string); ok && strings.TrimSpace(s) != "" {
				return s
			}
		}
	}
	return ""
}

func extractInt64(m map[string]any, keys ...string) int64 {
	for _, k := range keys {
		if v, ok := m[k]; ok {
			switch n := v.(type) {
			case float64:
				return int64(n)
			case int64:
				return n
			case int:
				return int64(n)
			case json.Number:
				if iv, err := n.Int64(); err == nil {
					return iv
				}
			}
		}
	}
	return 0
}

func extractFloat64(m map[string]any, keys ...string) float64 {
	for _, k := range keys {
		if v, ok := m[k]; ok {
			switch n := v.(type) {
			case float64:
				return n
			case int64:
				return float64(n)
			case int:
				return float64(n)
			case json.Number:
				if fv, err := n.Float64(); err == nil {
					return fv
				}
			}
		}
	}
	return 0
}

func parseTimestampAny(v any) time.Time {
	switch x := v.(type) {
	case string:
		s := strings.TrimSpace(x)
		if s == "" {
			return time.Time{}
		}
		for _, layout := range []string{time.RFC3339Nano, time.RFC3339, "2006-01-02 15:04:05"} {
			if t, err := time.Parse(layout, s); err == nil {
				return t.UTC()
			}
		}
	case float64:
		if x > 1e12 {
			return time.UnixMilli(int64(x)).UTC()
		}
		if x > 0 {
			return time.Unix(int64(x), 0).UTC()
		}
	case int64:
		if x > 1e12 {
			return time.UnixMilli(x).UTC()
		}
		if x > 0 {
			return time.Unix(x, 0).UTC()
		}
	}
	return time.Time{}
}

func truncateTitle(s string, maxLen int) string {
	s = strings.TrimSpace(strings.ReplaceAll(strings.ReplaceAll(s, "\r\n", " "), "\n", " "))
	if maxLen <= 0 || len(s) <= maxLen {
		return s
	}
	runes := []rune(s)
	if len(runes) <= maxLen {
		return s
	}
	if maxLen <= 3 {
		return string(runes[:maxLen])
	}
	return string(runes[:maxLen-3]) + "..."
}

func normalizeSyncedEventSessionIDs(events []protocol.TranscriptEvent, nativeID string) {
	if nativeID == "" || len(events) == 0 {
		return
	}
	for i := range events {
		events[i].SessionID = nativeID
	}
}

func tailEvents(events []protocol.TranscriptEvent, n int) []protocol.TranscriptEvent {
	if len(events) <= n {
		return events
	}
	return events[len(events)-n:]
}

func extractAndEmitUsage(
	sessionID string,
	obj map[string]any,
	ts time.Time,
	res *RunResult,
	nextSeq func() int64,
	emit EventEmitter,
	accumulate bool,
) {
	if len(obj) == 0 {
		return
	}
	usageMap, _ := obj["usage"].(map[string]any)
	var in, out int64
	if usageMap != nil {
		in = extractInt64(usageMap, "input_tokens", "tokens_in", "prompt_tokens") +
			extractInt64(usageMap, "cache_read_input_tokens") +
			extractInt64(usageMap, "cache_creation_input_tokens")
		out = extractInt64(usageMap, "output_tokens", "tokens_out", "completion_tokens")
	}
	if in == 0 {
		in = extractInt64(obj, "input_tokens", "tokens_in", "prompt_tokens")
	}
	if out == 0 {
		out = extractInt64(obj, "output_tokens", "tokens_out", "completion_tokens")
	}
	cost := extractFloat64(obj, "cost_usd", "total_cost_usd")
	if cost == 0 && usageMap != nil {
		cost = extractFloat64(usageMap, "cost_usd", "total_cost_usd")
	}

	if res != nil {
		if accumulate {
			if in > 0 {
				res.TokensIn += in
			}
			if out > 0 {
				res.TokensOut += out
			}
		} else {
			if in > 0 {
				res.TokensIn = in
			}
			if out > 0 {
				res.TokensOut = out
			}
		}
		if cost > 0 {
			res.CostUSD = cost
		}
	}

	if (in > 0 || out > 0 || cost > 0) && emit != nil {
		payload := map[string]any{
			"tokens_in":  in,
			"tokens_out": out,
		}
		if cost > 0 {
			payload["cost_usd"] = cost
		}
		emit(newTranscriptEvent(sessionID, nextSeq(), "usage", payload, ts))
	}
}

func maybeEmitPlanOrSubagentEvent(
	sessionID string,
	evType string,
	obj map[string]any,
	ts time.Time,
	nextSeq func() int64,
	emit EventEmitter,
) bool {
	norm := strings.ToLower(strings.TrimSpace(evType))
	switch norm {
	case "plan", "plan_update", "todo", "checkpoint":
		if emit != nil {
			cloned := cloneAnyMap(obj)
			if _, exists := cloned["source_event"]; !exists {
				cloned["source_event"] = norm
			}
			emit(newTranscriptEvent(sessionID, nextSeq(), "plan_update", cloned, ts))
		}
		return true
	case "subagent_start", "subagent_update", "subagent_result", "background_task", "subagent_event":
		if emit != nil {
			cloned := cloneAnyMap(obj)
			if extractString(cloned, "event") == "" {
				cloned["event"] = norm
			}
			if extractString(cloned, "status", "state") == "" {
				switch norm {
				case "subagent_start":
					cloned["status"] = "running"
				case "subagent_result":
					cloned["status"] = "completed"
				}
			}
			emit(newTranscriptEvent(sessionID, nextSeq(), "subagent_event", cloned, ts))
		}
		return true
	default:
		return false
	}
}

func cloneAnyMap(src map[string]any) map[string]any {
	if src == nil {
		return map[string]any{}
	}
	dst := make(map[string]any, len(src))
	for k, v := range src {
		dst[k] = v
	}
	return dst
}

type turnTimelineSnapshot struct {
	nativeTurnID string
	plan         []protocol.TurnPlanItem
	testSummary  *protocol.TurnTestSummary
	subagents    []protocol.TurnSubagentItem
}

type turnTimelineCollector struct {
	mu           sync.Mutex
	nativeTurnID string
	plan         []protocol.TurnPlanItem
	planIdx      map[string]int
	subagents    []protocol.TurnSubagentItem
	subagentIdx  map[string]int
	toolCalls    map[string]string
	testSummary  *protocol.TurnTestSummary
}

func newTurnTimelineCollector() *turnTimelineCollector {
	return &turnTimelineCollector{
		planIdx:     make(map[string]int),
		subagentIdx: make(map[string]int),
		toolCalls:   make(map[string]string),
	}
}

func (c *turnTimelineCollector) observe(ev protocol.TranscriptEvent) {
	if len(ev.Payload) == 0 {
		return
	}
	var obj map[string]any
	if err := json.Unmarshal(ev.Payload, &obj); err != nil || obj == nil {
		return
	}

	c.mu.Lock()
	defer c.mu.Unlock()

	switch ev.Kind {
	case "turn", "turn.started", "turn.completed", "turn_result", "status", "result":
		if ntid := extractString(obj, "native_turn_id", "turn_id"); ntid != "" {
			c.nativeTurnID = ntid
		}
	}

	switch ev.Kind {
	case "plan_update":
		c.observePlan(obj)
	case "subagent_event":
		c.observeSubagent(obj)
	case "tool_call":
		c.observeToolCall(obj)
	case "tool_result", "status":
		c.observeTestSummary(obj)
	}
}

func (c *turnTimelineCollector) observePlan(obj map[string]any) {
	var rawItems []any
	for _, key := range []string{"items", "plan", "steps", "todos"} {
		if list, ok := obj[key].([]any); ok && len(list) > 0 {
			rawItems = list
			break
		}
	}
	if len(rawItems) == 0 {
		if label := extractString(obj, "label", "title", "content", "text", "step", "description"); label != "" || extractString(obj, "id") != "" {
			rawItems = []any{obj}
		}
	}
	for _, raw := range rawItems {
		m, ok := raw.(map[string]any)
		if !ok || m == nil {
			continue
		}
		label := extractString(m, "label", "title", "content", "text", "step", "description")
		id := extractString(m, "id", "step_id")
		status := strings.ToLower(strings.TrimSpace(extractString(m, "status", "state")))
		if status == "" {
			status = "pending"
		}
		if id == "" && label == "" {
			continue
		}
		key := id
		if key == "" {
			key = "label:" + strings.ToLower(label)
		}
		if id == "" {
			id = fmt.Sprintf("plan-%d", len(c.plan)+1)
		}
		if idx, exists := c.planIdx[key]; exists {
			if label != "" {
				c.plan[idx].Label = label
			}
			if status != "" {
				c.plan[idx].Status = status
			}
		} else {
			c.planIdx[key] = len(c.plan)
			c.plan = append(c.plan, protocol.TurnPlanItem{
				ID:     id,
				Label:  label,
				Status: status,
			})
		}
	}
}

func (c *turnTimelineCollector) observeSubagent(obj map[string]any) {
	id := extractString(obj, "subagent_id", "task_id", "id", "call_id")
	name := extractString(obj, "name", "agent", "subagent", "title")
	role := extractString(obj, "role", "subagent_type", "agent_type")
	status := strings.ToLower(strings.TrimSpace(extractString(obj, "status", "state")))
	if status == "" {
		switch strings.ToLower(extractString(obj, "event")) {
		case "subagent_start":
			status = "running"
		case "subagent_result":
			status = "completed"
		default:
			status = "running"
		}
	}
	summary := extractString(obj, "summary", "result", "text", "message")
	if id == "" && name == "" {
		return
	}
	key := id
	if key == "" {
		key = "name:" + strings.ToLower(name)
	}
	if id == "" {
		id = fmt.Sprintf("subagent-%d", len(c.subagents)+1)
	}
	if name == "" {
		name = id
	}
	if idx, exists := c.subagentIdx[key]; exists {
		if name != "" {
			c.subagents[idx].Name = name
		}
		if role != "" {
			c.subagents[idx].Role = role
		}
		if status != "" {
			c.subagents[idx].Status = status
		}
		if summary != "" {
			c.subagents[idx].Summary = truncateTitle(summary, 240)
		}
		return
	}
	c.subagentIdx[key] = len(c.subagents)
	c.subagents = append(c.subagents, protocol.TurnSubagentItem{
		ID:      id,
		Name:    name,
		Role:    role,
		Status:  status,
		Summary: truncateTitle(summary, 240),
	})
}

func (c *turnTimelineCollector) observeToolCall(obj map[string]any) {
	callID := extractString(obj, "call_id", "id")
	if callID == "" {
		return
	}
	cmd := extractString(obj, "command", "cmd")
	if cmd == "" {
		for _, argKey := range []string{"arguments", "input", "args"} {
			if m := coerceObjectMap(obj[argKey]); m != nil {
				if cstr := extractString(m, "command", "cmd"); cstr != "" {
					cmd = cstr
					break
				}
			} else if s, ok := obj[argKey].(string); ok && strings.TrimSpace(s) != "" {
				cmd = strings.TrimSpace(s)
				break
			}
		}
	}
	if cmd == "" {
		cmd = extractString(obj, "tool_name", "name", "tool")
	}
	if cmd != "" {
		c.toolCalls[callID] = cmd
	}
}

func (c *turnTimelineCollector) observeTestSummary(obj map[string]any) {
	if tsObj, ok := obj["test_summary"].(map[string]any); ok && tsObj != nil {
		status := strings.ToLower(strings.TrimSpace(extractString(tsObj, "status")))
		passed := int(extractInt64(tsObj, "passed"))
		failed := int(extractInt64(tsObj, "failed"))
		skipped := int(extractInt64(tsObj, "skipped"))
		cmd := extractString(tsObj, "command")
		if status != "" || passed > 0 || failed > 0 || skipped > 0 {
			if status == "" {
				if failed > 0 {
					status = "failed"
				} else {
					status = "passed"
				}
			}
			c.testSummary = &protocol.TurnTestSummary{
				Command: truncateTitle(cmd, 160),
				Passed:  passed,
				Failed:  failed,
				Skipped: skipped,
				Status:  status,
			}
			return
		}
	}

	command := extractString(obj, "command", "cmd")
	if command == "" {
		if callID := extractString(obj, "call_id", "id"); callID != "" {
			command = c.toolCalls[callID]
		}
	}
	if command == "" {
		command = extractString(obj, "tool_name", "tool")
	}
	if !isTestRunnerCommand(command) {
		return
	}

	outText := extractAnyText(obj["result"])
	if outText == "" {
		outText = extractAnyText(obj["output"])
	}
	if outText == "" {
		outText = extractAnyText(obj["aggregated_output"])
	}
	if outText == "" {
		outText = extractString(obj, "summary", "text", "message")
	}

	hasExitCode := false
	exitCode := int64(0)
	if _, ok := obj["exit_code"]; ok {
		hasExitCode = true
		exitCode = extractInt64(obj, "exit_code")
	}
	isErr, _ := obj["is_error"].(bool)
	statusVal := strings.ToLower(strings.TrimSpace(extractString(obj, "status")))

	summary := parseTestRunnerSummary(command, outText, hasExitCode, exitCode, isErr, statusVal)
	if summary != nil {
		c.testSummary = summary
	}
}

func (c *turnTimelineCollector) snapshot(fallbackNativeTurnID string) turnTimelineSnapshot {
	c.mu.Lock()
	defer c.mu.Unlock()

	ntid := strings.TrimSpace(c.nativeTurnID)
	if ntid == "" {
		ntid = strings.TrimSpace(fallbackNativeTurnID)
	}

	var planCopy []protocol.TurnPlanItem
	if len(c.plan) > 0 {
		planCopy = make([]protocol.TurnPlanItem, len(c.plan))
		copy(planCopy, c.plan)
	}

	var subagentsCopy []protocol.TurnSubagentItem
	if len(c.subagents) > 0 {
		subagentsCopy = make([]protocol.TurnSubagentItem, len(c.subagents))
		copy(subagentsCopy, c.subagents)
	}

	var testCopy *protocol.TurnTestSummary
	if c.testSummary != nil {
		cp := *c.testSummary
		testCopy = &cp
	}

	return turnTimelineSnapshot{
		nativeTurnID: ntid,
		plan:         planCopy,
		testSummary:  testCopy,
		subagents:    subagentsCopy,
	}
}

var (
	rePassedCount  = regexp.MustCompile(`(?i)\b(\d+)\s+passed\b`)
	reFailedCount  = regexp.MustCompile(`(?i)\b(\d+)\s+failed\b`)
	reSkippedCount = regexp.MustCompile(`(?i)\b(\d+)\s+skipped\b`)
	reGoPassLine   = regexp.MustCompile(`(?m)^---\s+PASS:\s`)
	reGoFailLine   = regexp.MustCompile(`(?m)^---\s+FAIL:\s`)
	reGoSkipLine   = regexp.MustCompile(`(?m)^---\s+SKIP:\s`)
	reGoOkPkg      = regexp.MustCompile(`(?m)^ok\s+\S+`)
	reGoFailPkg    = regexp.MustCompile(`(?m)^FAIL\s+\S+`)
)

func isTestRunnerCommand(cmd string) bool {
	lower := strings.ToLower(strings.TrimSpace(cmd))
	if lower == "" {
		return false
	}
	for _, needle := range []string{
		"go test",
		"pytest",
		"py.test",
		"vitest",
		"playwright",
		"npm test",
		"npm run test",
		"pnpm test",
		"yarn test",
		"jest",
		"cargo test",
		"bun test",
	} {
		if strings.Contains(lower, needle) {
			return true
		}
	}
	return false
}

func extractAnyText(v any) string {
	switch x := v.(type) {
	case string:
		return x
	case []any:
		var parts []string
		for _, item := range x {
			if s := extractAnyText(item); s != "" {
				parts = append(parts, s)
			}
		}
		return strings.Join(parts, "\n")
	case map[string]any:
		return extractString(x, "text", "content", "output", "stdout", "stderr", "message")
	default:
		return ""
	}
}

func parseTestRunnerSummary(
	command, output string,
	hasExitCode bool,
	exitCode int64,
	isErr bool,
	statusVal string,
) *protocol.TurnTestSummary {
	passed := 0
	failed := 0
	skipped := 0

	if m := rePassedCount.FindStringSubmatch(output); len(m) == 2 {
		passed, _ = strconv.Atoi(m[1])
	}
	if m := reFailedCount.FindStringSubmatch(output); len(m) == 2 {
		failed, _ = strconv.Atoi(m[1])
	}
	if m := reSkippedCount.FindStringSubmatch(output); len(m) == 2 {
		skipped, _ = strconv.Atoi(m[1])
	}

	if passed == 0 && failed == 0 && skipped == 0 {
		goPass := len(reGoPassLine.FindAllStringIndex(output, -1))
		goFail := len(reGoFailLine.FindAllStringIndex(output, -1))
		goSkip := len(reGoSkipLine.FindAllStringIndex(output, -1))
		if goPass > 0 || goFail > 0 || goSkip > 0 {
			passed, failed, skipped = goPass, goFail, goSkip
		} else {
			pkgOk := len(reGoOkPkg.FindAllStringIndex(output, -1))
			pkgFail := len(reGoFailPkg.FindAllStringIndex(output, -1))
			if pkgOk > 0 || pkgFail > 0 {
				passed, failed = pkgOk, pkgFail
			}
		}
	}

	failedExec := isErr || (hasExitCode && exitCode != 0) || statusVal == "error" || statusVal == "failed"
	trimmedOut := strings.TrimSpace(output)
	if passed == 0 && failed == 0 && skipped == 0 {
		if strings.EqualFold(trimmedOut, "PASS") || strings.Contains(trimmedOut, "\nPASS") {
			passed = 1
		} else if strings.EqualFold(trimmedOut, "FAIL") || strings.Contains(trimmedOut, "\nFAIL") || failedExec {
			failed = 1
		} else if hasExitCode && exitCode == 0 && trimmedOut != "" {
			passed = 1
		} else {
			return nil
		}
	}

	status := "passed"
	if failed > 0 || failedExec {
		status = "failed"
	}
	return &protocol.TurnTestSummary{
		Command: truncateTitle(command, 160),
		Passed:  passed,
		Failed:  failed,
		Skipped: skipped,
		Status:  status,
	}
}
