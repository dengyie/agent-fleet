//go:build windows

package procutil

import (
	"os/exec"
	"time"
	"unsafe"

	"golang.org/x/sys/windows"
)

// PrepareProcessGroup hides the console window and bounds Wait teardown delay
// for background CLI processes on Windows.
func PrepareProcessGroup(cmd *exec.Cmd) {
	if cmd == nil {
		return
	}
	HideConsoleWindow(cmd)
	cmd.WaitDelay = 2 * time.Second
}

// AttachProcessTree assigns the started child process to an anonymous
// kill-on-close Windows Job Object so closing the returned cleanup terminates
// all surviving descendant processes.
func AttachProcessTree(cmd *exec.Cmd) func() {
	if cmd == nil || cmd.Process == nil || cmd.Process.Pid <= 0 {
		return func() {}
	}
	proc, err := windows.OpenProcess(windows.PROCESS_SET_QUOTA|windows.PROCESS_TERMINATE, false, uint32(cmd.Process.Pid))
	if err != nil {
		return func() {}
	}
	defer windows.CloseHandle(proc)

	job, err := windows.CreateJobObject(nil, nil)
	if err != nil {
		return func() {}
	}
	var info windows.JOBOBJECT_EXTENDED_LIMIT_INFORMATION
	info.BasicLimitInformation.LimitFlags = windows.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
	_, err = windows.SetInformationJobObject(
		job,
		windows.JobObjectExtendedLimitInformation,
		uintptr(unsafe.Pointer(&info)),
		uint32(unsafe.Sizeof(info)),
	)
	if err != nil {
		_ = windows.CloseHandle(job)
		return func() {}
	}
	if err := windows.AssignProcessToJobObject(job, proc); err != nil {
		_ = windows.CloseHandle(job)
		return func() {}
	}
	return func() {
		_ = windows.CloseHandle(job)
	}
}
