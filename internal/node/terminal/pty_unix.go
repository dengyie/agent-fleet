//go:build !windows

package terminal

import (
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
	"syscall"
	"time"

	"github.com/creack/pty"
)

var safeUnixShells = map[string]struct{}{
	"/bin/zsh":               {},
	"/usr/bin/zsh":           {},
	"/opt/homebrew/bin/zsh":  {},
	"/usr/local/bin/zsh":     {},
	"/bin/bash":              {},
	"/usr/bin/bash":          {},
	"/opt/homebrew/bin/bash": {},
	"/usr/local/bin/bash":    {},
	"/bin/sh":                {},
	"/usr/bin/sh":            {},
	"/bin/dash":              {},
	"/usr/bin/dash":          {},
	"/bin/ash":               {},
}

type unixPTY struct {
	ptmx     *os.File
	cmd      *exec.Cmd
	pid      int
	shell    string
	waitDone chan struct{}

	procMu    sync.Mutex
	reaped    bool
	exitCode  int
	waitErr   error
	closeOnce sync.Once
	closeErr  error
}

func startPTY(workDir string, cols, rows uint16) (ptyProcess, error) {
	shellPath, args := resolveUnixShell()
	cmd := exec.Command(shellPath, args...)
	cmd.Dir = workDir
	cmd.Env = buildTerminalEnv(os.Environ())

	ptmx, err := pty.StartWithSize(cmd, &pty.Winsize{
		Rows: rows,
		Cols: cols,
	})
	if err != nil {
		return nil, fmt.Errorf("start pty (%s): %w", filepath.Base(shellPath), err)
	}

	u := &unixPTY{
		ptmx:     ptmx,
		cmd:      cmd,
		pid:      cmd.Process.Pid,
		shell:    filepath.Base(shellPath),
		waitDone: make(chan struct{}),
	}

	go func() {
		waitErr := cmd.Wait()
		code, err := extractUnixExitCode(waitErr)
		u.procMu.Lock()
		u.reaped = true
		u.exitCode = code
		u.waitErr = err
		u.procMu.Unlock()
		close(u.waitDone)
	}()

	return u, nil
}

func resolveUnixShell() (string, []string) {
	if runtime.GOOS == "darwin" && isExecutableFile("/bin/zsh") {
		return "/bin/zsh", []string{"-i"}
	}
	if envShell := strings.TrimSpace(os.Getenv("SHELL")); envShell != "" {
		if _, allowed := safeUnixShells[envShell]; allowed && isExecutableFile(envShell) {
			return envShell, []string{"-i"}
		}
	}
	if isExecutableFile("/bin/bash") {
		return "/bin/bash", []string{"-i"}
	}
	return "/bin/sh", []string{"-i"}
}

func isExecutableFile(path string) bool {
	info, err := os.Stat(path)
	if err != nil || info.IsDir() {
		return false
	}
	return info.Mode()&0o111 != 0
}

func extractUnixExitCode(err error) (int, error) {
	if err == nil {
		return 0, nil
	}
	var exitErr *exec.ExitError
	if errors.As(err, &exitErr) {
		return exitErr.ExitCode(), nil
	}
	return -1, err
}

func (u *unixPTY) Read(p []byte) (int, error) {
	return u.ptmx.Read(p)
}

func (u *unixPTY) Write(p []byte) (int, error) {
	return u.ptmx.Write(p)
}

func (u *unixPTY) Resize(cols, rows uint16) error {
	return pty.Setsize(u.ptmx, &pty.Winsize{
		Cols: cols,
		Rows: rows,
	})
}

func (u *unixPTY) Wait() (int, error) {
	<-u.waitDone
	u.procMu.Lock()
	code, err := u.exitCode, u.waitErr
	u.procMu.Unlock()
	return code, err
}

func (u *unixPTY) Close() error {
	u.closeOnce.Do(func() {
		if u.ptmx != nil {
			u.closeErr = u.ptmx.Close()
		}
		timer := time.NewTimer(100 * time.Millisecond)
		defer timer.Stop()
		select {
		case <-u.waitDone:
			return
		case <-timer.C:
		}
		u.procMu.Lock()
		alreadyReaped := u.reaped
		u.procMu.Unlock()
		if !alreadyReaped && u.pid > 0 {
			_ = syscall.Kill(-u.pid, syscall.SIGKILL)
			_ = syscall.Kill(u.pid, syscall.SIGKILL)
		}
		<-u.waitDone
	})
	return u.closeErr
}

func (u *unixPTY) Shell() string {
	return u.shell
}

func (u *unixPTY) Mode() string {
	return "pty"
}
