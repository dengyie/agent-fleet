package sandbox

import (
	"context"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"time"

	"github.com/dengyie/agent-fleet/internal/protocol"
)

const (
	// DefaultTimeout is applied when Options.Timeout is zero or negative.
	DefaultTimeout = 5 * time.Minute
	// DefaultMaxOutputBytes is applied when Options.MaxOutputBytes is zero or negative.
	DefaultMaxOutputBytes = 256 * 1024

	waitGracePeriod = 3 * time.Second
)

// Options configures a single sandboxed process invocation.
type Options struct {
	WorkDir        string
	Command        string
	Args           []string
	Env            []string
	Timeout        time.Duration
	MemoryLimitMB  int
	UseBwrap       bool
	MaxOutputBytes int
}

// Result captures the outcome and redacted outputs of a sandboxed process run.
type Result struct {
	ExitCode      int
	Stdout        string
	Stderr        string
	TimedOut      bool
	Duration      time.Duration
	SandboxedWith string
}

// Run validates options, enforces timeout and output limits, and executes the command
// inside the strongest available OS process sandbox.
func Run(ctx context.Context, opts Options) (Result, error) {
	if ctx == nil {
		ctx = context.Background()
	}
	if strings.TrimSpace(opts.Command) == "" {
		return Result{}, errors.New("sandbox: command is required")
	}
	if strings.TrimSpace(opts.WorkDir) == "" {
		return Result{}, errors.New("sandbox: workdir is required")
	}

	absWorkDir, err := filepath.Abs(opts.WorkDir)
	if err != nil {
		return Result{}, fmt.Errorf("sandbox: resolve workdir: %w", err)
	}
	info, err := os.Stat(absWorkDir)
	if err != nil {
		return Result{}, fmt.Errorf("sandbox: stat workdir: %w", err)
	}
	if !info.IsDir() {
		return Result{}, fmt.Errorf("sandbox: workdir %q is not a directory", absWorkDir)
	}
	opts.WorkDir = absWorkDir

	if opts.Timeout <= 0 {
		opts.Timeout = DefaultTimeout
	}
	if opts.MaxOutputBytes <= 0 {
		opts.MaxOutputBytes = DefaultMaxOutputBytes
	}

	runCtx, cancel := context.WithTimeout(ctx, opts.Timeout)
	defer cancel()

	res, err := runOS(runCtx, opts)
	res.Stdout = protocol.RedactText(res.Stdout)
	res.Stderr = protocol.RedactText(res.Stderr)
	return res, err
}

type startHook func(pid int) (sandboxedWith string, cleanup func(), kill func())

func executeCmd(ctx context.Context, cmd *exec.Cmd, opts Options, hook startHook) (Result, error) {
	cmd.Dir = opts.WorkDir
	if len(opts.Env) > 0 {
		cmd.Env = append(os.Environ(), opts.Env...)
	}

	stdout := newCappedWriter(opts.MaxOutputBytes)
	stderr := newCappedWriter(opts.MaxOutputBytes)
	cmd.Stdout = stdout
	cmd.Stderr = stderr

	start := time.Now()
	if err := cmd.Start(); err != nil {
		return Result{Duration: time.Since(start)}, err
	}

	sandboxedWith, cleanup, kill := hook(cmd.Process.Pid)
	if cleanup != nil {
		defer cleanup()
	}

	waitCh := make(chan error, 1)
	go func() {
		waitCh <- cmd.Wait()
	}()

	var waitErr error
	var timedOut bool
	var canceled bool

	select {
	case waitErr = <-waitCh:
	case <-ctx.Done():
		timedOut = errors.Is(ctx.Err(), context.DeadlineExceeded)
		canceled = errors.Is(ctx.Err(), context.Canceled)
		if kill != nil {
			kill()
		}
		select {
		case waitErr = <-waitCh:
		case <-time.After(waitGracePeriod):
			_ = cmd.Process.Kill()
			waitErr = ctx.Err()
		}
	}

	exitCode := extractExitCode(waitErr, timedOut || canceled)
	res := Result{
		ExitCode:      exitCode,
		Stdout:        stdout.String(),
		Stderr:        stderr.String(),
		TimedOut:      timedOut,
		Duration:      time.Since(start),
		SandboxedWith: sandboxedWith,
	}

	if canceled {
		return res, ctx.Err()
	}
	if timedOut {
		return res, nil
	}
	if waitErr != nil {
		var exitErr *exec.ExitError
		if !errors.As(waitErr, &exitErr) {
			return res, waitErr
		}
	}
	return res, nil
}

func extractExitCode(waitErr error, interrupted bool) int {
	if waitErr == nil {
		if interrupted {
			return -1
		}
		return 0
	}
	var exitErr *exec.ExitError
	if errors.As(waitErr, &exitErr) {
		code := exitErr.ExitCode()
		if interrupted && code == 0 {
			return -1
		}
		return code
	}
	return -1
}

type cappedWriter struct {
	mu    sync.Mutex
	limit int
	buf   []byte
}

func newCappedWriter(limit int) *cappedWriter {
	if limit < 0 {
		limit = 0
	}
	return &cappedWriter{limit: limit}
}

func (w *cappedWriter) Write(p []byte) (int, error) {
	w.mu.Lock()
	defer w.mu.Unlock()

	if len(w.buf) < w.limit {
		remaining := w.limit - len(w.buf)
		if len(p) <= remaining {
			w.buf = append(w.buf, p...)
		} else {
			w.buf = append(w.buf, p[:remaining]...)
		}
	}
	return len(p), nil
}

func (w *cappedWriter) String() string {
	w.mu.Lock()
	defer w.mu.Unlock()
	return string(w.buf)
}
