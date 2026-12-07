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
	defaultHistoryLimit    = 50
	maxHistoryLimit        = 200
	maxStderrBytes         = 64 * 1024
	discoveryMaxFiles      = 60
	defaultDiscoveryMaxAge = 14 * 24 * time.Hour
	discoveryHeadBytes     = 64 * 1024
	discoveryTailBytes     = 128 * 1024
	maxTurnCountEntries    = 1024
	defaultApprovalTimeout = 5 * time.Minute
)

var (
	ErrApprovalDenied   = errors.New("tool execution denied by operator")
	ErrApprovalTimedOut = errors.New("tool approval timed out")
)

// EventEmitter receives redacted transcript events produced during a turn.
type EventEmitter func(protocol.TranscriptEvent)

// TurnCallback receives the completed turn metadata and redacted git diff.
type TurnCallback func(protocol.TurnDiffPayload)

// RunOptions describes a single agent turn execution request.
type RunOptions struct {
	SessionID                  string
	NativeID                   string
	Engine                     protocol.Engine
	Project                    string
	ProjectDir                 string
	WorkDir                    string
	Prompt                     string
	UseWorktree                bool
	AccountSlot                int
	RotationGroup              string
	Model                      string
	Effort                     string
	Mode                       string
	StartSeq                   int64
	CommandID                  string
	EnableBidirectionalControl bool
	OnApprovalRequest          func(protocol.ApprovalRequestPayload)
	RequestApproval            func(ctx context.Context, req protocol.ApprovalRequestPayload) (protocol.ApprovalDecisionArgs, error)
}

func (o RunOptions) shouldEnableStreamStdin() bool {
	if o.RequestApproval == nil {
		return false
	}
	if o.EnableBidirectionalControl {
		return true
	}
	envVal := strings.TrimSpace(os.Getenv("AGF_STREAM_STDIN"))
	return envVal == "1" || strings.EqualFold(envVal, "true")
}

// RunResult holds the summary and accounting metrics returned by an adapter turn.
type RunResult struct {
	NativeID    string
	WorkDir     string
	Summary     string
	Model       string
	AccountSlot int
	TokensIn    int64
	TokensOut   int64
	CostUSD     float64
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

// Manager coordinates concurrency, project allowlists, worktrees, diffs, and adapter dispatch.
type Manager struct {
	cfg      *config.NodeConfig
	adapters map[protocol.Engine]Adapter
	sem      chan struct{}

	mu           sync.Mutex
	sessionLocks map[string]*sessionLockEntry
	cancels      map[string]context.CancelFunc
	turnCounts   map[string]turnCountEntry
	approvals    map[string]chan protocol.ApprovalDecisionArgs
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
		cfg:          cfg,
		adapters:     make(map[protocol.Engine]Adapter, 5),
		sem:          make(chan struct{}, maxParallel),
		sessionLocks: make(map[string]*sessionLockEntry),
		cancels:      make(map[string]context.CancelFunc),
		turnCounts:   make(map[string]turnCountEntry),
		approvals:    make(map[string]chan protocol.ApprovalDecisionArgs),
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
	safeEmit := func(ev protocol.TranscriptEvent) {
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
		ev.Payload = protocol.RedactJSON(ev.Payload)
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

	res, runErr := adapter.StartOrSend(runCtx, resolvedOpts, safeEmit)
	if res.WorkDir == "" {
		res.WorkDir = resolvedOpts.WorkDir
	}
	res.Summary = protocol.RedactText(res.Summary)

	if onTurn != nil {
		diffCtx, diffCancel := context.WithTimeout(context.Background(), 15*time.Second)
		files, patch, diffSummary := CaptureTurnDiff(diffCtx, res.WorkDir)
		diffCancel()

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

		onTurn(protocol.TurnDiffPayload{
			TurnID:      uuid.NewString(),
			SessionID:   resolvedOpts.SessionID,
			CommandID:   resolvedOpts.CommandID,
			TurnIndex:   turnIdx,
			Status:      status,
			Summary:     protocol.RedactText(summary),
			Files:       files,
			DiffPatch:   protocol.RedactText(patch),
			TokensIn:    res.TokensIn,
			TokensOut:   res.TokensOut,
			CostUSD:     res.CostUSD,
			Model:       res.Model,
			AccountSlot: res.AccountSlot,
			CreatedAt:   time.Now().UTC(),
		})
	}

	return res, runErr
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
			if !isSubpathOrEqual(projDir, absWork) && !isManagedWorktreeForProject(absWork, opts.Project, projDir) {
				return opts, fmt.Errorf("%w: workdir %q outside allowlisted project %q", config.ErrProjectNotAllowed, opts.WorkDir, opts.Project)
			}
			opts.ProjectDir = projDir
			opts.WorkDir = absWork
			return opts, nil
		}

		for _, p := range m.cfg.GetProjects() {
			projDir, err := m.cfg.ResolveProject(p.Name)
			if err != nil {
				continue
			}
			if isSubpathOrEqual(projDir, absWork) || isManagedWorktreeForProject(absWork, p.Name, projDir) {
				opts.Project = p.Name
				opts.ProjectDir = projDir
				opts.WorkDir = absWork
				return opts, nil
			}
		}

		if isAGYNativeResume && isDefaultOrNativeProj {
			if info, statErr := os.Stat(absWork); statErr == nil && info.IsDir() {
				opts.ProjectDir = absWork
				opts.WorkDir = absWork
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
	if strings.TrimSpace(req.Project) != "" {
		resolved, err := m.cfg.ResolveProject(req.Project)
		if err != nil {
			return protocol.ReadHistoryResponse{}, err
		}
		projectDir = resolved
	} else if strings.TrimSpace(req.WorkDir) != "" {
		absWork, err := filepath.Abs(filepath.Clean(req.WorkDir))
		if err == nil {
			projects := m.cfg.GetProjects()
			for _, p := range projects {
				projDir, rerr := m.cfg.ResolveProject(p.Name)
				if rerr == nil && (isSubpathOrEqual(projDir, absWork) || isManagedWorktreeForProject(absWork, p.Name, projDir)) {
					projectDir = projDir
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
	if !isSubpathOrEqual(root, workDir) {
		return false
	}
	if filepath.Clean(workDir) == filepath.Clean(root) {
		return false
	}
	base := filepath.Base(workDir)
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
		respBytes, merr := json.Marshal(map[string]any{
			"type":       "approval_decision",
			"request_id": req.RequestID,
			"decision":   decision,
			"approved":   approved,
			"reason":     protocol.RedactText(dec.Reason),
		})
		if merr == nil {
			_, _ = stdin.Write(append(respBytes, '\n'))
		}
	}
	return true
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
	cmd := exec.CommandContext(ctx, bin, args...)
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

	reader := bufio.NewReaderSize(stdout, 64*1024)
	for {
		line, readErr := reader.ReadBytes('\n')
		trimmed := bytes.TrimSpace(line)
		if len(trimmed) > 0 && onLine != nil {
			onLine(trimmed, stdinWriter)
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

func tailEvents(events []protocol.TranscriptEvent, n int) []protocol.TranscriptEvent {
	if len(events) <= n {
		return events
	}
	return events[len(events)-n:]
}
