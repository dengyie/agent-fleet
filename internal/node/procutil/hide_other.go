//go:build !windows

package procutil

import "os/exec"

// HideConsoleWindow is a no-op on non-Windows platforms.
func HideConsoleWindow(_ *exec.Cmd) {}
