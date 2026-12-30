//go:build !windows

package procutil

import (
	"os/exec"
	"syscall"
	"time"
)

// PrepareProcessGroup puts the child process in its own process group so
// cancelling cmd.Context terminates the entire descendant process tree.
func PrepareProcessGroup(cmd *exec.Cmd) {
	if cmd == nil {
		return
	}
	if cmd.SysProcAttr == nil {
		cmd.SysProcAttr = &syscall.SysProcAttr{}
	}
	cmd.SysProcAttr.Setpgid = true
	cmd.WaitDelay = 2 * time.Second
	cmd.Cancel = func() error {
		if cmd.Process == nil {
			return nil
		}
		err := syscall.Kill(-cmd.Process.Pid, syscall.SIGKILL)
		if err == syscall.ESRCH {
			return nil
		}
		return err
	}
}

// AttachProcessTree returns a cleanup callback that terminates any surviving
// descendants in the child's process group after the parent exits or stops.
func AttachProcessTree(cmd *exec.Cmd) func() {
	if cmd == nil || cmd.Process == nil {
		return func() {}
	}
	pgid := cmd.Process.Pid
	return func() {
		if pgid > 0 {
			_ = syscall.Kill(-pgid, syscall.SIGKILL)
		}
	}
}
