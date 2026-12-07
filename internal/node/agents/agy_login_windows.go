//go:build windows

package agents

import (
	"os/exec"
	"strconv"
)

func setLoginProcessGroup(_ *exec.Cmd) {}

func killLoginProcessTree(cmd *exec.Cmd) {
	if cmd == nil || cmd.Process == nil {
		return
	}
	pid := cmd.Process.Pid
	if pid > 0 {
		_ = exec.Command("taskkill", "/T", "/F", "/PID", strconv.Itoa(pid)).Run()
	}
	_ = cmd.Process.Kill()
}
