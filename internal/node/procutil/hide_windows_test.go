//go:build windows

package procutil

import (
	"os/exec"
	"syscall"
	"testing"
)

func TestHideConsoleWindowWindowsFlags(t *testing.T) {
	cmd := exec.Command("cmd.exe")
	HideConsoleWindow(cmd)
	if cmd.SysProcAttr == nil {
		t.Fatal("expected SysProcAttr to be initialized")
	}
	if !cmd.SysProcAttr.HideWindow {
		t.Fatal("expected SysProcAttr.HideWindow to be true")
	}
	if cmd.SysProcAttr.CreationFlags&createNoWindow == 0 {
		t.Fatalf("expected createNoWindow bit in CreationFlags, got %#x", cmd.SysProcAttr.CreationFlags)
	}

	const existingFlag uint32 = 0x00000200 // CREATE_NEW_PROCESS_GROUP
	cmdWithFlags := exec.Command("cmd.exe")
	cmdWithFlags.SysProcAttr = &syscall.SysProcAttr{
		CreationFlags: existingFlag,
	}
	HideConsoleWindow(cmdWithFlags)
	if !cmdWithFlags.SysProcAttr.HideWindow {
		t.Fatal("expected SysProcAttr.HideWindow to be true when SysProcAttr already existed")
	}
	if cmdWithFlags.SysProcAttr.CreationFlags&existingFlag == 0 {
		t.Fatalf("expected existing CreationFlags bit %#x to be preserved, got %#x", existingFlag, cmdWithFlags.SysProcAttr.CreationFlags)
	}
	if cmdWithFlags.SysProcAttr.CreationFlags&createNoWindow == 0 {
		t.Fatalf("expected createNoWindow bit in CreationFlags, got %#x", cmdWithFlags.SysProcAttr.CreationFlags)
	}
}
