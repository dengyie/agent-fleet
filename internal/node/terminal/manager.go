package terminal

import (
	"context"
	"crypto/rand"
	"encoding/base64"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"os"
	"strings"
	"sync"
	"time"

	"github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

const (
	maxTerminals        = 4
	maxRetainedExited   = 16
	defaultCols         = 100
	minCols             = 20
	maxCols             = 300
	defaultRows         = 30
	minRows             = 5
	maxRows             = 120
	outputBatchWindow   = 16 * time.Millisecond
	outputMaxFrameBytes = 8 * 1024
	scrollbackCapacity  = 64 * 1024
	maxInputBytes       = 16 * 1024
	defaultIdleTimeout  = 30 * time.Minute
)

var (
	ErrTerminalBrokerDisabled = errors.New("terminal_broker_disabled")
	ErrTerminalNotFound       = errors.New("terminal_not_found")
	ErrMaxTerminalsReached    = errors.New("max_terminals_reached")
	ErrTerminalNotRunning     = errors.New("terminal_not_running")
	ErrInputTooLarge          = errors.New("terminal_input_too_large")
)

// CwdValidator validates and resolves a requested working directory against node policy.
type CwdValidator func(cfg *config.NodeConfig, rawDir string) (absDir string, label string, err error)

// OutputCallback receives coalesced PTY output frames.
type OutputCallback func(payload protocol.TerminalOutputPayload)

// ExitCallback receives terminal exit notifications.
type ExitCallback func(payload protocol.TerminalExitPayload)

type ptyProcess interface {
	Read(p []byte) (int, error)
	Write(p []byte) (int, error)
	Resize(cols, rows uint16) error
	Wait() (int, error)
	Close() error
	Shell() string
	Mode() string
}

// Manager manages interactive PTY terminal sessions on a node.
type Manager struct {
	cfg         *config.NodeConfig
	validateCwd CwdValidator
	onOutput    OutputCallback
	onExit      ExitCallback

	mu           sync.Mutex
	terminals    map[string]*termSession
	openingCount int
	closed       bool
	idleTimeout  time.Duration
	maxTerms     int
}

type termSession struct {
	id          string
	sessionID   string
	pty         ptyProcess
	idleTimeout time.Duration
	createdAt   time.Time

	mu          sync.Mutex
	cols        int
	rows        int
	seq         int64
	ring        *ringBuffer
	running     bool
	exitCode    *int
	closeReason string

	resetIdleCh chan struct{}
	doneCh      chan struct{}
}

// NewManager creates a terminal broker manager.
func NewManager(cfg *config.NodeConfig, validateCwd CwdValidator, onOutput OutputCallback, onExit ExitCallback) *Manager {
	return &Manager{
		cfg:         cfg,
		validateCwd: validateCwd,
		onOutput:    onOutput,
		onExit:      onExit,
		terminals:   make(map[string]*termSession),
		idleTimeout: defaultIdleTimeout,
		maxTerms:    maxTerminals,
	}
}

// SetIdleTimeout overrides the idle auto-close timeout for newly opened terminals (primarily for tests).
func (m *Manager) SetIdleTimeout(d time.Duration) {
	if m == nil {
		return
	}
	m.mu.Lock()
	m.idleTimeout = d
	m.mu.Unlock()
}

// Open validates policy and working directory, spawns a PTY shell, and starts output streaming.
func (m *Manager) Open(ctx context.Context, req protocol.TerminalOpenRequest) (protocol.TerminalOpenResponse, error) {
	if m == nil {
		return protocol.TerminalOpenResponse{}, errors.New("terminal manager is nil")
	}
	if ctx != nil {
		if err := ctx.Err(); err != nil {
			return protocol.TerminalOpenResponse{}, err
		}
	}
	if m.cfg != nil && !m.cfg.TerminalBrokerEnabled() {
		return protocol.TerminalOpenResponse{}, ErrTerminalBrokerDisabled
	}
	if m.validateCwd == nil {
		return protocol.TerminalOpenResponse{}, errors.New("working directory validator is required")
	}

	absDir, label, err := m.validateCwd(m.cfg, req.WorkDir)
	if err != nil {
		return protocol.TerminalOpenResponse{}, err
	}
	info, err := os.Stat(absDir)
	if err != nil || !info.IsDir() {
		return protocol.TerminalOpenResponse{}, errors.New("working directory is unavailable")
	}

	cols := clampDimension(req.Cols, defaultCols, minCols, maxCols)
	rows := clampDimension(req.Rows, defaultRows, minRows, maxRows)

	requestedID := strings.TrimSpace(req.TerminalID)
	if requestedID != "" && !isValidTerminalID(requestedID) {
		return protocol.TerminalOpenResponse{}, errors.New("invalid terminal_id")
	}

	m.mu.Lock()
	if m.closed {
		m.mu.Unlock()
		return protocol.TerminalOpenResponse{}, errors.New("terminal manager is closed")
	}
	if requestedID != "" {
		if _, exists := m.terminals[requestedID]; exists {
			m.mu.Unlock()
			return protocol.TerminalOpenResponse{}, errors.New("terminal_id already exists")
		}
	}
	if m.activeCountLocked()+m.openingCount >= m.maxTerms {
		m.mu.Unlock()
		return protocol.TerminalOpenResponse{}, ErrMaxTerminalsReached
	}
	idleTimeout := m.idleTimeout
	m.openingCount++
	m.mu.Unlock()

	proc, err := startPTY(absDir, uint16(cols), uint16(rows))

	m.mu.Lock()
	m.openingCount--
	if err != nil {
		m.mu.Unlock()
		return protocol.TerminalOpenResponse{}, fmt.Errorf("start terminal: %w", err)
	}
	if m.closed {
		m.mu.Unlock()
		_ = proc.Close()
		return protocol.TerminalOpenResponse{}, errors.New("terminal manager is closed")
	}

	id := requestedID
	if id == "" {
		id = newTerminalID()
	} else if _, exists := m.terminals[id]; exists {
		m.mu.Unlock()
		_ = proc.Close()
		return protocol.TerminalOpenResponse{}, errors.New("terminal_id already exists")
	}
	sess := &termSession{
		id:          id,
		sessionID:   strings.TrimSpace(req.SessionID),
		pty:         proc,
		idleTimeout: idleTimeout,
		createdAt:   time.Now(),
		cols:        cols,
		rows:        rows,
		ring:        newRingBuffer(scrollbackCapacity),
		running:     true,
		resetIdleCh: make(chan struct{}, 1),
		doneCh:      make(chan struct{}),
	}
	m.pruneExitedLocked()
	m.terminals[id] = sess
	m.mu.Unlock()

	m.startSessionLoops(sess)

	return protocol.TerminalOpenResponse{
		TerminalID: id,
		SessionID:  sess.sessionID,
		CwdLabel:   label,
		Cols:       cols,
		Rows:       rows,
		Shell:      proc.Shell(),
		PTYMode:    proc.Mode(),
	}, nil
}

// WriteInput decodes base64 input (max 16 KiB decoded), writes to the PTY, and resets the idle timer.
func (m *Manager) WriteInput(terminalID, dataB64 string) error {
	if m == nil {
		return ErrTerminalNotFound
	}
	raw, err := base64.StdEncoding.DecodeString(dataB64)
	if err != nil {
		return fmt.Errorf("invalid base64 input: %w", err)
	}
	if len(raw) > maxInputBytes {
		return ErrInputTooLarge
	}

	sess, err := m.getRunningSession(terminalID)
	if err != nil {
		return err
	}
	if len(raw) == 0 {
		sess.touchIdle()
		return nil
	}
	if err := writeAll(sess.pty, raw); err != nil {
		return fmt.Errorf("write terminal input: %w", err)
	}
	sess.touchIdle()
	return nil
}

// Resize clamps dimensions to safe bounds and resizes the terminal PTY.
func (m *Manager) Resize(terminalID string, cols, rows int) error {
	if m == nil {
		return ErrTerminalNotFound
	}
	sess, err := m.getRunningSession(terminalID)
	if err != nil {
		return err
	}

	clampedCols := clampDimension(cols, defaultCols, minCols, maxCols)
	clampedRows := clampDimension(rows, defaultRows, minRows, maxRows)
	if err := sess.pty.Resize(uint16(clampedCols), uint16(clampedRows)); err != nil {
		return fmt.Errorf("resize terminal: %w", err)
	}

	sess.mu.Lock()
	sess.cols = clampedCols
	sess.rows = clampedRows
	sess.mu.Unlock()
	sess.touchIdle()
	return nil
}

// Snapshot returns the current scrollback ring contents, sequence counter, dimensions, and run state.
func (m *Manager) Snapshot(terminalID string) (protocol.TerminalSnapshotResponse, error) {
	if m == nil {
		return protocol.TerminalSnapshotResponse{}, ErrTerminalNotFound
	}
	m.mu.Lock()
	sess, ok := m.terminals[strings.TrimSpace(terminalID)]
	m.mu.Unlock()
	if !ok {
		return protocol.TerminalSnapshotResponse{}, ErrTerminalNotFound
	}

	sess.mu.Lock()
	data := sess.ring.Bytes()
	seq := sess.seq
	cols := sess.cols
	rows := sess.rows
	running := sess.running
	var exitCopy *int
	if sess.exitCode != nil {
		v := *sess.exitCode
		exitCopy = &v
	}
	sess.mu.Unlock()

	var dataB64 string
	if len(data) > 0 {
		dataB64 = base64.StdEncoding.EncodeToString(data)
	}
	return protocol.TerminalSnapshotResponse{
		TerminalID: sess.id,
		SessionID:  sess.sessionID,
		DataB64:    dataB64,
		Seq:        seq,
		Cols:       cols,
		Rows:       rows,
		Running:    running,
		ExitCode:   exitCopy,
	}, nil
}

// ListRunning returns metadata for all currently running terminal sessions.
func (m *Manager) ListRunning() []protocol.TerminalOpenResponse {
	if m == nil {
		return nil
	}
	m.mu.Lock()
	sessions := make([]*termSession, 0, len(m.terminals))
	for _, sess := range m.terminals {
		sessions = append(sessions, sess)
	}
	m.mu.Unlock()

	var out []protocol.TerminalOpenResponse
	for _, sess := range sessions {
		sess.mu.Lock()
		running := sess.running
		cols := sess.cols
		rows := sess.rows
		sess.mu.Unlock()
		if !running {
			continue
		}
		out = append(out, protocol.TerminalOpenResponse{
			TerminalID: sess.id,
			SessionID:  sess.sessionID,
			Cols:       cols,
			Rows:       rows,
			Shell:      sess.pty.Shell(),
			PTYMode:    sess.pty.Mode(),
		})
	}
	return out
}

// Close terminates a terminal session and waits for output flushing and exit cleanup.
func (m *Manager) Close(terminalID string) error {
	return m.closeTerminal(terminalID, "closed")
}

// CloseAll terminates all active terminal sessions cleanly.
func (m *Manager) CloseAll() {
	if m == nil {
		return
	}
	m.mu.Lock()
	m.closed = true
	sessions := make([]*termSession, 0, len(m.terminals))
	for id, sess := range m.terminals {
		sessions = append(sessions, sess)
		delete(m.terminals, id)
	}
	m.mu.Unlock()

	for _, sess := range sessions {
		sess.setCloseReason("closed")
		_ = sess.pty.Close()
	}
	for _, sess := range sessions {
		<-sess.doneCh
	}
}

func (m *Manager) closeTerminal(terminalID, reason string) error {
	if m == nil {
		return ErrTerminalNotFound
	}
	id := strings.TrimSpace(terminalID)
	m.mu.Lock()
	sess, ok := m.terminals[id]
	if ok {
		delete(m.terminals, id)
	}
	m.mu.Unlock()
	if !ok {
		return ErrTerminalNotFound
	}

	sess.setCloseReason(reason)
	_ = sess.pty.Close()
	<-sess.doneCh
	return nil
}

func (m *Manager) getRunningSession(terminalID string) (*termSession, error) {
	m.mu.Lock()
	sess, ok := m.terminals[strings.TrimSpace(terminalID)]
	m.mu.Unlock()
	if !ok {
		return nil, ErrTerminalNotFound
	}
	sess.mu.Lock()
	running := sess.running
	sess.mu.Unlock()
	if !running {
		return nil, ErrTerminalNotRunning
	}
	return sess, nil
}

func (m *Manager) activeCountLocked() int {
	count := 0
	for _, sess := range m.terminals {
		sess.mu.Lock()
		if sess.running {
			count++
		}
		sess.mu.Unlock()
	}
	return count
}

func (m *Manager) pruneExitedLocked() {
	now := time.Now()
	const exitedTTL = 5 * time.Minute
	var exited []*termSession
	for id, sess := range m.terminals {
		sess.mu.Lock()
		running := sess.running
		sess.mu.Unlock()
		if !running {
			if now.Sub(sess.createdAt) >= exitedTTL {
				delete(m.terminals, id)
				continue
			}
			exited = append(exited, sess)
		}
	}
	if len(exited) < maxRetainedExited {
		return
	}
	// Evict oldest exited entries until under cap.
	for len(exited) >= maxRetainedExited {
		oldestIdx := 0
		for i := 1; i < len(exited); i++ {
			if exited[i].createdAt.Before(exited[oldestIdx].createdAt) {
				oldestIdx = i
			}
		}
		delete(m.terminals, exited[oldestIdx].id)
		exited = append(exited[:oldestIdx], exited[oldestIdx+1:]...)
	}
}

func (m *Manager) startSessionLoops(sess *termSession) {
	chunkCh := make(chan []byte, 64)

	go func() {
		defer close(chunkCh)
		buf := make([]byte, 4096)
		for {
			n, err := sess.pty.Read(buf)
			if n > 0 {
				chunk := make([]byte, n)
				copy(chunk, buf[:n])
				chunkCh <- chunk
			}
			if err != nil {
				return
			}
		}
	}()

	go m.emitLoop(sess, chunkCh)
}

func (m *Manager) emitLoop(sess *termSession, chunkCh <-chan []byte) {
	defer close(sess.doneCh)

	var pending []byte
	batchTimer := time.NewTimer(outputBatchWindow)
	if !batchTimer.Stop() {
		select {
		case <-batchTimer.C:
		default:
		}
	}
	defer batchTimer.Stop()
	var batchCh <-chan time.Time

	var idleTimer *time.Timer
	var idleCh <-chan time.Time
	if sess.idleTimeout > 0 {
		idleTimer = time.NewTimer(sess.idleTimeout)
		idleCh = idleTimer.C
		defer idleTimer.Stop()
	}

	resetIdle := func() {
		if idleTimer == nil {
			return
		}
		if !idleTimer.Stop() {
			select {
			case <-idleTimer.C:
			default:
			}
		}
		idleTimer.Reset(sess.idleTimeout)
	}

	flushFrame := func(frame []byte) {
		if len(frame) == 0 {
			return
		}
		sess.mu.Lock()
		sess.seq++
		seq := sess.seq
		sess.ring.Write(frame)
		sess.mu.Unlock()

		if m.onOutput != nil {
			m.onOutput(protocol.TerminalOutputPayload{
				TerminalID: sess.id,
				SessionID:  sess.sessionID,
				Seq:        seq,
				DataB64:    base64.StdEncoding.EncodeToString(frame),
			})
		}
	}

	flushAllPending := func() {
		for len(pending) > 0 {
			n := len(pending)
			if n > outputMaxFrameBytes {
				n = outputMaxFrameBytes
			}
			frame := append([]byte(nil), pending[:n]...)
			pending = pending[n:]
			flushFrame(frame)
		}
		if len(pending) == 0 {
			pending = nil
		}
		if batchCh != nil {
			if !batchTimer.Stop() {
				select {
				case <-batchTimer.C:
				default:
				}
			}
			batchCh = nil
		}
	}

	idleTriggered := false
	for chunkCh != nil {
		select {
		case chunk, ok := <-chunkCh:
			if !ok {
				chunkCh = nil
				continue
			}
			resetIdle()
			pending = append(pending, chunk...)
			for len(pending) >= outputMaxFrameBytes {
				frame := append([]byte(nil), pending[:outputMaxFrameBytes]...)
				copy(pending, pending[outputMaxFrameBytes:])
				pending = pending[:len(pending)-outputMaxFrameBytes]
				flushFrame(frame)
			}
			if len(pending) == 0 && cap(pending) > 4*outputMaxFrameBytes {
				pending = nil
			}
			if len(pending) > 0 && batchCh == nil {
				batchTimer.Reset(outputBatchWindow)
				batchCh = batchTimer.C
			} else if len(pending) == 0 && batchCh != nil {
				if !batchTimer.Stop() {
					select {
					case <-batchTimer.C:
					default:
					}
				}
				batchCh = nil
			}
		case <-batchCh:
			batchCh = nil
			flushAllPending()
		case <-sess.resetIdleCh:
			resetIdle()
		case <-idleCh:
			idleCh = nil
			if !idleTriggered {
				idleTriggered = true
				sess.setCloseReason("idle_timeout")
				go func() {
					_ = m.closeTerminal(sess.id, "idle_timeout")
				}()
			}
		}
	}

	flushAllPending()

	exitCode, waitErr := sess.pty.Wait()
	_ = sess.pty.Close()
	if waitErr != nil && exitCode == 0 {
		exitCode = -1
	}

	sess.mu.Lock()
	sess.running = false
	sess.exitCode = &exitCode
	reason := sess.closeReason
	sess.mu.Unlock()
	if reason == "" {
		reason = "exited"
	}

	if m.onExit != nil {
		m.onExit(protocol.TerminalExitPayload{
			TerminalID: sess.id,
			SessionID:  sess.sessionID,
			ExitCode:   exitCode,
			Reason:     reason,
		})
	}
}

func (s *termSession) touchIdle() {
	select {
	case s.resetIdleCh <- struct{}{}:
	default:
	}
}

func (s *termSession) setCloseReason(reason string) {
	if reason == "" {
		return
	}
	s.mu.Lock()
	if s.closeReason == "" {
		s.closeReason = reason
	}
	s.mu.Unlock()
}

func clampDimension(val, def, minVal, maxVal int) int {
	if val <= 0 {
		return def
	}
	if val < minVal {
		return minVal
	}
	if val > maxVal {
		return maxVal
	}
	return val
}

func writeAll(w io.Writer, data []byte) error {
	for len(data) > 0 {
		n, err := w.Write(data)
		if n > 0 {
			data = data[n:]
		}
		if err != nil {
			return err
		}
		if n == 0 {
			return io.ErrShortWrite
		}
	}
	return nil
}

func isValidTerminalID(id string) bool {
	if len(id) == 0 || len(id) > 64 {
		return false
	}
	for i := 0; i < len(id); i++ {
		c := id[i]
		if !((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '_' || c == '-') {
			return false
		}
	}
	return true
}

func newTerminalID() string {
	var b [12]byte
	if _, err := rand.Read(b[:]); err == nil {
		return "term-" + hex.EncodeToString(b[:])
	}
	return fmt.Sprintf("term-%d", time.Now().UnixNano())
}

// buildTerminalEnv constructs a clean child environment preserving standard shell/dev vars,
// setting TERM and COLORTERM, and stripping AGF_* and sensitive daemon/hub keys.
func buildTerminalEnv(baseEnv []string) []string {
	out := make([]string, 0, len(baseEnv)+2)
	for _, kv := range baseEnv {
		key, _, hasEq := strings.Cut(kv, "=")
		if !hasEq || key == "" {
			continue
		}
		upper := strings.ToUpper(key)
		if shouldStripTerminalEnvKey(upper) {
			continue
		}
		if upper == "TERM" || upper == "COLORTERM" {
			continue
		}
		out = append(out, kv)
	}
	out = append(out, "TERM=xterm-256color", "COLORTERM=truecolor")
	return out
}

func shouldStripTerminalEnvKey(upperKey string) bool {
	if strings.HasPrefix(upperKey, "AGF_") ||
		strings.HasPrefix(upperKey, "AGENT_FLEET_") ||
		strings.HasPrefix(upperKey, "FLEET_HUB_") ||
		strings.HasPrefix(upperKey, "AGY_ACP_") {
		return true
	}
	switch upperKey {
	case "NODE_PRIVATE_KEY",
		"NODE_PRIVATE_KEY_PATH",
		"NODE_TOKEN",
		"NODE_ENROLL_TOKEN",
		"HUB_PUBLIC_KEY",
		"HUB_PRIVATE_KEY",
		"HUB_SECRET",
		"HUB_TOKEN",
		"HUB_SESSION_SECRET",
		"HUB_ADMIN_TOKEN",
		"HUB_ADMIN_PASSWORD",
		"HUB_ENROLL_TOKEN":
		return true
	}
	return strings.HasPrefix(upperKey, "HUB_ENROLL_") || strings.HasPrefix(upperKey, "HUB_ADMIN_")
}

type ringBuffer struct {
	buf   []byte
	start int
	size  int
}

func newRingBuffer(capacity int) *ringBuffer {
	return &ringBuffer{
		buf: make([]byte, capacity),
	}
}

func (r *ringBuffer) Write(p []byte) {
	if len(p) == 0 || len(r.buf) == 0 {
		return
	}
	capLen := len(r.buf)
	if len(p) >= capLen {
		copy(r.buf, p[len(p)-capLen:])
		r.start = 0
		r.size = capLen
		return
	}
	writePos := (r.start + r.size) % capLen
	first := capLen - writePos
	if first > len(p) {
		first = len(p)
	}
	copy(r.buf[writePos:], p[:first])
	if first < len(p) {
		copy(r.buf[0:], p[first:])
	}
	total := r.size + len(p)
	if total > capLen {
		overflow := total - capLen
		r.start = (r.start + overflow) % capLen
		r.size = capLen
	} else {
		r.size = total
	}
}

func (r *ringBuffer) Bytes() []byte {
	if r.size == 0 {
		return nil
	}
	out := make([]byte, r.size)
	capLen := len(r.buf)
	first := capLen - r.start
	if first > r.size {
		first = r.size
	}
	copy(out, r.buf[r.start:r.start+first])
	if first < r.size {
		copy(out[first:], r.buf[:r.size-first])
	}
	return out
}
