package terminal

import (
	"bytes"
	"context"
	"encoding/base64"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

func testEnabledConfig() *config.NodeConfig {
	enabled := true
	cfg := &config.NodeConfig{
		EnableTerminalBroker: &enabled,
	}
	cfg.ApplyDefaults()
	return cfg
}

func testAllowTempValidator(allowedDir string) CwdValidator {
	return func(_ *config.NodeConfig, rawDir string) (string, string, error) {
		if strings.TrimSpace(rawDir) == "" || rawDir == allowedDir {
			return allowedDir, "workspace", nil
		}
		return "", "", errors.New("workdir_not_allowed")
	}
}

type outputCollector struct {
	mu      sync.Mutex
	buf     bytes.Buffer
	lastSeq int64
	frames  []protocol.TerminalOutputPayload
	notify  chan struct{}
}

func newOutputCollector() *outputCollector {
	return &outputCollector{
		notify: make(chan struct{}, 1),
	}
}

func (c *outputCollector) onOutput(p protocol.TerminalOutputPayload) {
	raw, _ := base64.StdEncoding.DecodeString(p.DataB64)
	c.mu.Lock()
	if p.Seq <= c.lastSeq {
		// Keep track even if sequence anomaly occurs; tests assert monotonic growth.
	}
	c.lastSeq = p.Seq
	c.buf.Write(raw)
	c.frames = append(c.frames, p)
	c.mu.Unlock()
	select {
	case c.notify <- struct{}{}:
	default:
	}
}

func (c *outputCollector) waitContains(substr string, timeout time.Duration) (string, bool) {
	deadline := time.Now().Add(timeout)
	for {
		c.mu.Lock()
		text := c.buf.String()
		c.mu.Unlock()
		if strings.Contains(text, substr) {
			return text, true
		}
		remaining := time.Until(deadline)
		if remaining <= 0 {
			return text, false
		}
		timer := time.NewTimer(remaining)
		select {
		case <-c.notify:
			timer.Stop()
		case <-timer.C:
			c.mu.Lock()
			text = c.buf.String()
			c.mu.Unlock()
			return text, strings.Contains(text, substr)
		}
	}
}

type exitCollector struct {
	mu     sync.Mutex
	events map[string]protocol.TerminalExitPayload
	ch     chan protocol.TerminalExitPayload
}

func newExitCollector() *exitCollector {
	return &exitCollector{
		events: make(map[string]protocol.TerminalExitPayload),
		ch:     make(chan protocol.TerminalExitPayload, 16),
	}
}

func (e *exitCollector) onExit(p protocol.TerminalExitPayload) {
	e.mu.Lock()
	e.events[p.TerminalID] = p
	e.mu.Unlock()
	select {
	case e.ch <- p:
	default:
	}
}

func (e *exitCollector) waitFor(terminalID string, timeout time.Duration) (protocol.TerminalExitPayload, bool) {
	deadline := time.After(timeout)
	for {
		e.mu.Lock()
		ev, ok := e.events[terminalID]
		e.mu.Unlock()
		if ok {
			return ev, true
		}
		select {
		case <-e.ch:
		case <-deadline:
			return protocol.TerminalExitPayload{}, false
		}
	}
}

func TestTerminalLifecycleEchoResizeSnapshotClose(t *testing.T) {
	workDir := t.TempDir()
	cfg := testEnabledConfig()
	out := newOutputCollector()
	exits := newExitCollector()

	mgr := NewManager(cfg, testAllowTempValidator(workDir), out.onOutput, exits.onExit)
	defer mgr.CloseAll()

	resp, err := mgr.Open(context.Background(), protocol.TerminalOpenRequest{
		SessionID: "sess-1",
		WorkDir:   workDir,
		Cols:      80,
		Rows:      24,
	})
	if err != nil {
		t.Fatalf("Open failed: %v", err)
	}
	if resp.TerminalID == "" || resp.Cols != 80 || resp.Rows != 24 {
		t.Fatalf("unexpected Open response: %+v", resp)
	}
	if resp.Shell == "" || resp.PTYMode == "" {
		t.Fatalf("expected shell and pty_mode populated, got %+v", resp)
	}

	if runtime.GOOS == "windows" {
		// Wait best-effort for PowerShell/ConPTY prompt initialization on slower CI VMs.
		_, _ = out.waitContains(">", 20*time.Second)
	}
	// Use \r so interactive ConPTY / PSReadLine and Unix PTY both submit cleanly.
	cmdInput := "echo agf-term-ok\r"
	if err := mgr.WriteInput(resp.TerminalID, base64.StdEncoding.EncodeToString([]byte(cmdInput))); err != nil {
		t.Fatalf("WriteInput failed: %v", err)
	}

	text, ok := out.waitContains("agf-term-ok", 30*time.Second)
	if !ok {
		t.Fatalf("expected output to contain agf-term-ok, got %q", text)
	}

	out.mu.Lock()
	frames := append([]protocol.TerminalOutputPayload(nil), out.frames...)
	out.mu.Unlock()
	var prevSeq int64
	for _, f := range frames {
		if f.Seq <= prevSeq {
			t.Fatalf("expected strictly monotonic seq, got %d after %d", f.Seq, prevSeq)
		}
		prevSeq = f.Seq
	}

	snap, err := mgr.Snapshot(resp.TerminalID)
	if err != nil {
		t.Fatalf("Snapshot failed: %v", err)
	}
	if !snap.Running || snap.Seq == 0 || snap.Cols != 80 || snap.Rows != 24 {
		t.Fatalf("unexpected snapshot: %+v", snap)
	}
	snapRaw, err := base64.StdEncoding.DecodeString(snap.DataB64)
	if err != nil {
		t.Fatalf("decode snapshot DataB64: %v", err)
	}
	if !strings.Contains(string(snapRaw), "agf-term-ok") {
		t.Fatalf("expected snapshot scrollback to contain agf-term-ok, got %q", string(snapRaw))
	}

	if err := mgr.Resize(resp.TerminalID, 120, 40); err != nil {
		t.Fatalf("Resize failed: %v", err)
	}
	snap2, err := mgr.Snapshot(resp.TerminalID)
	if err != nil {
		t.Fatalf("Snapshot after resize failed: %v", err)
	}
	if snap2.Cols != 120 || snap2.Rows != 40 {
		t.Fatalf("expected 120x40 after resize, got %dx%d", snap2.Cols, snap2.Rows)
	}

	if err := mgr.Close(resp.TerminalID); err != nil {
		t.Fatalf("Close failed: %v", err)
	}
	ev, ok := exits.waitFor(resp.TerminalID, 5*time.Second)
	if !ok {
		t.Fatalf("expected exit callback for %s", resp.TerminalID)
	}
	if ev.Reason != "closed" {
		t.Fatalf("expected exit reason closed, got %+v", ev)
	}
	if _, err := mgr.Snapshot(resp.TerminalID); !errors.Is(err, ErrTerminalNotFound) {
		t.Fatalf("expected ErrTerminalNotFound after Close, got %v", err)
	}
}

func TestTerminalMaxConcurrentLimit(t *testing.T) {
	workDir := t.TempDir()
	cfg := testEnabledConfig()
	mgr := NewManager(cfg, testAllowTempValidator(workDir), nil, nil)
	defer mgr.CloseAll()

	var opened []string
	for i := 0; i < maxTerminals; i++ {
		resp, err := mgr.Open(context.Background(), protocol.TerminalOpenRequest{
			WorkDir: workDir,
		})
		if err != nil {
			t.Fatalf("Open #%d failed: %v", i+1, err)
		}
		opened = append(opened, resp.TerminalID)
	}

	if _, err := mgr.Open(context.Background(), protocol.TerminalOpenRequest{WorkDir: workDir}); !errors.Is(err, ErrMaxTerminalsReached) {
		t.Fatalf("expected ErrMaxTerminalsReached for 5th terminal, got %v", err)
	}

	if err := mgr.Close(opened[0]); err != nil {
		t.Fatalf("Close first terminal failed: %v", err)
	}

	resp5, err := mgr.Open(context.Background(), protocol.TerminalOpenRequest{WorkDir: workDir})
	if err != nil {
		t.Fatalf("Open after closing one failed: %v", err)
	}
	if resp5.TerminalID == "" {
		t.Fatalf("expected valid terminal ID")
	}
}

func TestTerminalPolicyAndValidationGuards(t *testing.T) {
	workDir := t.TempDir()

	// 1. Disabled broker rejected.
	disabled := false
	disabledCfg := &config.NodeConfig{EnableTerminalBroker: &disabled}
	disabledCfg.ApplyDefaults()
	mgrDisabled := NewManager(disabledCfg, testAllowTempValidator(workDir), nil, nil)
	if _, err := mgrDisabled.Open(context.Background(), protocol.TerminalOpenRequest{WorkDir: workDir}); !errors.Is(err, ErrTerminalBrokerDisabled) {
		t.Fatalf("expected ErrTerminalBrokerDisabled, got %v", err)
	}

	// 2. Disallowed workdir rejected cleanly without leaking absDir.
	secretDir := filepath.Join(t.TempDir(), "secret-project-xyz")
	if err := os.MkdirAll(secretDir, 0o755); err != nil {
		t.Fatalf("mkdir secretDir: %v", err)
	}
	cfg := testEnabledConfig()
	mgr := NewManager(cfg, testAllowTempValidator(workDir), nil, nil)
	defer mgr.CloseAll()

	_, err := mgr.Open(context.Background(), protocol.TerminalOpenRequest{WorkDir: secretDir})
	if err == nil {
		t.Fatalf("expected disallowed workdir to fail")
	}
	if strings.Contains(err.Error(), secretDir) {
		t.Fatalf("error leaked secret directory path: %v", err)
	}

	// 3. Nil validator rejected.
	mgrNilVal := NewManager(cfg, nil, nil, nil)
	if _, err := mgrNilVal.Open(context.Background(), protocol.TerminalOpenRequest{WorkDir: workDir}); err == nil {
		t.Fatalf("expected nil validator to fail")
	}

	// 4. Dimension clamping and oversized input rejection.
	resp, err := mgr.Open(context.Background(), protocol.TerminalOpenRequest{
		WorkDir: workDir,
		Cols:    5,
		Rows:    2,
	})
	if err != nil {
		t.Fatalf("Open with small dims failed: %v", err)
	}
	if resp.Cols != minCols || resp.Rows != minRows {
		t.Fatalf("expected clamped dims %dx%d, got %dx%d", minCols, minRows, resp.Cols, resp.Rows)
	}

	if err := mgr.Resize(resp.TerminalID, 999, 999); err != nil {
		t.Fatalf("Resize failed: %v", err)
	}
	snap, err := mgr.Snapshot(resp.TerminalID)
	if err != nil {
		t.Fatalf("Snapshot failed: %v", err)
	}
	if snap.Cols != maxCols || snap.Rows != maxRows {
		t.Fatalf("expected clamped resize %dx%d, got %dx%d", maxCols, maxRows, snap.Cols, snap.Rows)
	}

	oversized := bytes.Repeat([]byte("A"), maxInputBytes+1)
	if err := mgr.WriteInput(resp.TerminalID, base64.StdEncoding.EncodeToString(oversized)); !errors.Is(err, ErrInputTooLarge) {
		t.Fatalf("expected ErrInputTooLarge, got %v", err)
	}
}

func TestTerminalIdleTimeout(t *testing.T) {
	workDir := t.TempDir()
	cfg := testEnabledConfig()
	exits := newExitCollector()

	mgr := NewManager(cfg, testAllowTempValidator(workDir), nil, exits.onExit)
	mgr.SetIdleTimeout(150 * time.Millisecond)
	defer mgr.CloseAll()

	resp, err := mgr.Open(context.Background(), protocol.TerminalOpenRequest{WorkDir: workDir})
	if err != nil {
		t.Fatalf("Open failed: %v", err)
	}

	ev, ok := exits.waitFor(resp.TerminalID, 5*time.Second)
	if !ok {
		t.Fatalf("expected idle timeout exit callback")
	}
	if ev.Reason != "idle_timeout" {
		t.Fatalf("expected reason idle_timeout, got %+v", ev)
	}

	// Ensure cleanup removed the session.
	deadline := time.Now().Add(2 * time.Second)
	for time.Now().Before(deadline) {
		if _, err := mgr.Snapshot(resp.TerminalID); errors.Is(err, ErrTerminalNotFound) {
			return
		}
		time.Sleep(20 * time.Millisecond)
	}
	t.Fatalf("expected terminal %s to be cleaned up after idle timeout", resp.TerminalID)
}

func TestTerminalEnvSanitization(t *testing.T) {
	t.Setenv("AGF_LEAK_TEST", "secret-agf-12345")
	t.Setenv("HUB_SECRET", "secret-hub-67890")
	t.Setenv("NODE_PRIVATE_KEY", "secret-node-key")
	t.Setenv("AGF_TERM_KEEP_CHECK", "should-be-stripped")

	workDir := t.TempDir()
	cfg := testEnabledConfig()
	out := newOutputCollector()
	mgr := NewManager(cfg, testAllowTempValidator(workDir), out.onOutput, nil)
	defer mgr.CloseAll()

	resp, err := mgr.Open(context.Background(), protocol.TerminalOpenRequest{WorkDir: workDir})
	if err != nil {
		t.Fatalf("Open failed: %v", err)
	}

	var probeCmd string
	if runtime.GOOS == "windows" {
		// Wait best-effort for PowerShell/ConPTY prompt initialization on slower CI VMs.
		_, _ = out.waitContains(">", 20*time.Second)
		probeCmd = "Write-Output \"ENV_CHECK:$($env:TERM):$($env:AGF_LEAK_TEST):$($env:HUB_SECRET):$($env:NODE_PRIVATE_KEY):DONE\"\r"
	} else {
		probeCmd = "printf 'ENV_CHECK:%s:%s:%s:%s:DONE\\n' \"$TERM\" \"$AGF_LEAK_TEST\" \"$HUB_SECRET\" \"$NODE_PRIVATE_KEY\"\r"
	}
	if err := mgr.WriteInput(resp.TerminalID, base64.StdEncoding.EncodeToString([]byte(probeCmd))); err != nil {
		t.Fatalf("WriteInput failed: %v", err)
	}

	expectedMarker := fmt.Sprintf("ENV_CHECK:%s::::DONE", "xterm-256color")
	text, ok := out.waitContains(expectedMarker, 30*time.Second)
	if !ok {
		t.Fatalf("expected sanitized env output %q, got %q", expectedMarker, text)
	}
	for _, secret := range []string{"secret-agf-12345", "secret-hub-67890", "secret-node-key"} {
		if strings.Contains(text, secret) {
			t.Fatalf("secret env value %q leaked into terminal output", secret)
		}
	}
}

func TestRingBufferWrapAround(t *testing.T) {
	rb := newRingBuffer(8)
	rb.Write([]byte("12345"))
	if got := string(rb.Bytes()); got != "12345" {
		t.Fatalf("got %q, want 12345", got)
	}
	rb.Write([]byte("67890"))
	if got := string(rb.Bytes()); got != "34567890" {
		t.Fatalf("got %q, want 34567890", got)
	}
	rb.Write([]byte("abcdefghij"))
	if got := string(rb.Bytes()); got != "cdefghij" {
		t.Fatalf("got %q, want cdefghij", got)
	}
}
