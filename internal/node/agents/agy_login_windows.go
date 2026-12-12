//go:build windows

package agents

import (
	"os/exec"
	"strconv"

	"github.com/dengyie/agent-fleet/internal/node/procutil"
)

func setLoginProcessGroup(_ *exec.Cmd) {}

func killLoginProcessTree(cmd *exec.Cmd) {
	if cmd == nil || cmd.Process == nil {
		return
	}
	pid := cmd.Process.Pid
	if pid > 0 {
		killCmd := exec.Command("taskkill", "/T", "/F", "/PID", strconv.Itoa(pid))
		procutil.HideConsoleWindow(killCmd)
		_ = killCmd.Run()
	}
	_ = cmd.Process.Kill()
}
