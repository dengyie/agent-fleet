//go:build !windows

package agents

import "os/exec"

func prepareACPProcess(cmd *exec.Cmd) { setLoginProcessGroup(cmd) }
func ownACPProcess(cmd *exec.Cmd) (func(), error) {
	return func() { killLoginProcessTree(cmd) }, nil
}
