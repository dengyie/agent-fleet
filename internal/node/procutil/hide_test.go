package procutil

import (
	"os/exec"
	"testing"
)

func TestHideConsoleWindowCrossPlatform(t *testing.T) {
	// Must safely tolerate nil without panicking on any OS.
	HideConsoleWindow(nil)

	cmd := exec.Command("echo")
	HideConsoleWindow(cmd)
}
