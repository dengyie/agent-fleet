//go:build windows

package cli

import (
	"context"
	"fmt"
	"io"
	"os"
	"os/exec"
	"os/signal"
	"sync"
	"syscall"
	"unsafe"

	"golang.org/x/sys/windows"
)

func runInteractiveProcess(
	parentCtx context.Context,
	bin string,
	args []string,
	env []string,
	stdin io.Reader,
	stdout io.Writer,
	stderr io.Writer,
) error {
	if parentCtx == nil {
		parentCtx = context.Background()
	}
	if err := parentCtx.Err(); err != nil {
		return err
	}

	restoreConsole := prepareInteractiveConsole(stdin, stdout, stderr)
	defer restoreConsole()

	job := createKillOnCloseJob()
	var closeJobOnce sync.Once
	closeJob := func() {
		closeJobOnce.Do(func() {
			if job != 0 {
				_ = windows.CloseHandle(job)
			}
		})
	}
	defer closeJob()

	cmd := exec.Command(bin, args...)
	cmd.Stdin = stdin
	cmd.Stdout = stdout
	cmd.Stderr = stderr
	if len(env) > 0 {
		cmd.Env = env
	}
	if wd, err := os.Getwd(); err == nil && wd != "" {
		cmd.Dir = wd
	}

	sigCh := make(chan os.Signal, 2)
	signal.Notify(sigCh, os.Interrupt, syscall.SIGTERM)
	defer signal.Stop(sigCh)

	if err := cmd.Start(); err != nil {
		return err
	}

	jobAssigned := false
	if cmd.Process != nil && job != 0 {
		jobAssigned = assignProcessToJob(job, cmd.Process.Pid)
		if !jobAssigned {
			closeJob()
		}
	}

	waitDone := make(chan error, 1)
	go func() {
		waitDone <- cmd.Wait()
	}()

	for {
		select {
		case waitErr := <-waitDone:
			return waitErr
		case sig := <-sigCh:
			if sig == os.Interrupt {
				// Ctrl+C is delivered natively to the foreground child TUI in the shared console.
				continue
			}
			terminateInteractiveWindowsChild(job, jobAssigned, cmd)
			<-waitDone
			return fmt.Errorf("interactive process terminated by signal %s", sig)
		case <-parentCtx.Done():
			terminateInteractiveWindowsChild(job, jobAssigned, cmd)
			<-waitDone
			return parentCtx.Err()
		}
	}
}

func prepareInteractiveConsole(stdin io.Reader, stdout, stderr io.Writer) func() {
	savedModes := snapshotConsoleModes(stdin, stdout, stderr)
	if len(savedModes) == 0 {
		return func() {}
	}
	restoreCP := ensureWindowsConsoleUTF8()
	var once sync.Once
	return func() {
		once.Do(func() {
			restoreConsoleModes(savedModes)
			restoreCP()
		})
	}
}

func createKillOnCloseJob() windows.Handle {
	job, err := windows.CreateJobObject(nil, nil)
	if err != nil {
		return 0
	}
	var info windows.JOBOBJECT_EXTENDED_LIMIT_INFORMATION
	info.BasicLimitInformation.LimitFlags = windows.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
	if _, err := windows.SetInformationJobObject(
		job,
		windows.JobObjectExtendedLimitInformation,
		uintptr(unsafe.Pointer(&info)),
		uint32(unsafe.Sizeof(info)),
	); err != nil {
		_ = windows.CloseHandle(job)
		return 0
	}
	return job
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

func assignProcessToKillOnCloseJob(pid int) (windows.Handle, bool) {
	if pid <= 0 {
		return 0, false
	}
	job := createKillOnCloseJob()
	if job == 0 {
		return 0, false
	}
	if !assignProcessToJob(job, pid) {
		_ = windows.CloseHandle(job)
		return 0, false
	}
	return job, true
}

func terminateInteractiveWindowsChild(job windows.Handle, jobAssigned bool, cmd *exec.Cmd) {
	if jobAssigned && job != 0 {
		if err := windows.TerminateJobObject(job, 1); err == nil {
			return
		}
	}
	if cmd != nil && cmd.Process != nil {
		_ = cmd.Process.Kill()
	}
}
