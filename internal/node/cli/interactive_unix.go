//go:build !windows

package cli

import (
	"context"
	"fmt"
	"io"
	"os"
	"os/exec"
	"os/signal"
	"syscall"
	"time"
)

func runInteractiveProcess(
	parentCtx context.Context,
	bin string,
	args []string,
	env []string,
	stdin io.Reader,
	stdout io.Writer,
	stderr io.Writer,
) error {
	if parentCtx == nil {
		parentCtx = context.Background()
	}
	if err := parentCtx.Err(); err != nil {
		return err
	}

	cmd := exec.Command(bin, args...)
	cmd.Stdin = stdin
	cmd.Stdout = stdout
	cmd.Stderr = stderr
	if len(env) > 0 {
		cmd.Env = env
	}
	if wd, err := os.Getwd(); err == nil && wd != "" {
		cmd.Dir = wd
	}

	sigCh := make(chan os.Signal, 2)
	signal.Notify(sigCh, os.Interrupt, syscall.SIGTERM)
	defer signal.Stop(sigCh)

	if err := cmd.Start(); err != nil {
		return err
	}

	waitDone := make(chan error, 1)
	go func() {
		waitDone <- cmd.Wait()
	}()

	for {
		select {
		case waitErr := <-waitDone:
			return waitErr
		case sig := <-sigCh:
			if sig == os.Interrupt {
				// Let the foreground child TUI handle Ctrl+C natively.
				continue
			}
			terminateInteractiveUnixChild(cmd, waitDone)
			if err := parentCtx.Err(); err != nil {
				return err
			}
			return fmt.Errorf("interactive process terminated by signal %s", sig)
		case <-parentCtx.Done():
			terminateInteractiveUnixChild(cmd, waitDone)
			return parentCtx.Err()
		}
	}
}

func terminateInteractiveUnixChild(cmd *exec.Cmd, waitDone <-chan error) {
	if cmd != nil && cmd.Process != nil {
		_ = cmd.Process.Signal(syscall.SIGTERM)
	}
	timer := time.NewTimer(500 * time.Millisecond)
	defer timer.Stop()
	select {
	case <-waitDone:
		return
	case <-timer.C:
		if cmd != nil && cmd.Process != nil {
			_ = cmd.Process.Kill()
		}
		<-waitDone
	}
}
