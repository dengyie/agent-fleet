//go:build windows

package sandbox

import (
	"context"
	"os/exec"
	"strconv"
	"sync"
	"unsafe"

	"github.com/dengyie/agent-fleet/internal/node/procutil"
	"golang.org/x/sys/windows"
)

func runOS(ctx context.Context, opts Options) (Result, error) {
	job, _ := createSandboxJob(opts.MemoryLimitMB)
	var closeOnce sync.Once
	closeJob := func() {
		closeOnce.Do(func() {
			if job != 0 {
				_ = windows.CloseHandle(job)
			}
		})
	}
	defer closeJob()

	cmd := exec.Command(opts.Command, opts.Args...)
	procutil.HideConsoleWindow(cmd)
	return executeCmd(ctx, cmd, opts, func(pid int) (string, func(), func()) {
		if assignProcessToJob(job, pid) {
			kill := func() {
				_ = windows.TerminateJobObject(job, 1)
				closeJob()
			}
			return "job_object", closeJob, kill
		}

		closeJob()
		kill := func() {
			killTreeTaskkill(pid)
		}
		return "taskkill", nil, kill
	})
}

func createSandboxJob(memoryLimitMB int) (windows.Handle, error) {
	job, err := windows.CreateJobObject(nil, nil)
	if err != nil {
		return 0, err
	}

	var info windows.JOBOBJECT_EXTENDED_LIMIT_INFORMATION
	info.BasicLimitInformation.LimitFlags = windows.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
	if memoryLimitMB > 0 {
		info.BasicLimitInformation.LimitFlags |= windows.JOB_OBJECT_LIMIT_JOB_MEMORY
		info.JobMemoryLimit = uintptr(memoryLimitMB) * 1024 * 1024
	}

	_, err = windows.SetInformationJobObject(
		job,
		windows.JobObjectExtendedLimitInformation,
		uintptr(unsafe.Pointer(&info)),
		uint32(unsafe.Sizeof(info)),
	)
	if err != nil {
		_ = windows.CloseHandle(job)
		return 0, err
	}
	return job, nil
}

func assignProcessToJob(job windows.Handle, pid int) bool {
	if job == 0 || pid <= 0 {
		return false
	}
	proc, err := windows.OpenProcess(windows.PROCESS_SET_QUOTA|windows.PROCESS_TERMINATE, false, uint32(pid))
	if err != nil {
		return false
	}
	defer windows.CloseHandle(proc)

	return windows.AssignProcessToJobObject(job, proc) == nil
}

func killTreeTaskkill(pid int) {
	if pid <= 0 {
		return
	}
	killCmd := exec.Command("taskkill", "/T", "/F", "/PID", strconv.Itoa(pid))
	procutil.HideConsoleWindow(killCmd)
	_ = killCmd.Run()
}
