//go:build linux

package sandbox

import (
	"context"
	"os"
	"os/exec"
	"syscall"
)

var bwrapReadOnlyDirs = []string{"/usr", "/bin", "/lib", "/lib64", "/etc"}

func runOS(ctx context.Context, opts Options) (Result, error) {
	cmd, sandboxedWith := buildLinuxCommand(opts)
	cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}

	return executeCmd(ctx, cmd, opts, func(pid int) (string, func(), func()) {
		kill := func() {
			if pid > 0 {
				_ = syscall.Kill(-pid, syscall.SIGKILL)
			}
		}
		return sandboxedWith, nil, kill
	})
}

func buildLinuxCommand(opts Options) (*exec.Cmd, string) {
	if opts.UseBwrap {
		if bwrapPath, err := exec.LookPath("bwrap"); err == nil {
			args := make([]string, 0, 24+len(opts.Args))
			for _, dir := range bwrapReadOnlyDirs {
				if info, statErr := os.Stat(dir); statErr == nil && info.IsDir() {
					args = append(args, "--ro-bind", dir, dir)
				}
			}
			args = append(args,
				"--proc", "/proc",
				"--dev", "/dev",
				"--tmpfs", "/tmp",
				"--bind", opts.WorkDir, opts.WorkDir,
				"--chdir", opts.WorkDir,
				"--unshare-pid",
				"--die-with-parent",
				"--",
				opts.Command,
			)
			args = append(args, opts.Args...)
			return exec.Command(bwrapPath, args...), "bwrap"
		}
	}
	return exec.Command(opts.Command, opts.Args...), "pgid"
}
