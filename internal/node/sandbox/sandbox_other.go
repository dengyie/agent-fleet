//go:build !linux && !windows

package sandbox

import (
	"context"
	"os/exec"
	"syscall"
)

func runOS(ctx context.Context, opts Options) (Result, error) {
	cmd := exec.Command(opts.Command, opts.Args...)
	cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}

	return executeCmd(ctx, cmd, opts, func(pid int) (string, func(), func()) {
		kill := func() {
			if pid > 0 {
				_ = syscall.Kill(-pid, syscall.SIGKILL)
			}
		}
		return "pgid", nil, kill
	})
}
