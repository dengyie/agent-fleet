//go:build windows

package terminal

import (
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"unicode/utf16"
	"unsafe"

	"github.com/dengyie/agent-fleet/internal/node/procutil"
	"golang.org/x/sys/windows"
)

var (
	kernel32DLL                  = windows.NewLazySystemDLL("kernel32.dll")
	procCreatePseudoConsole      = kernel32DLL.NewProc("CreatePseudoConsole")
	procResizePseudoConsole      = kernel32DLL.NewProc("ResizePseudoConsole")
	procClosePseudoConsole       = kernel32DLL.NewProc("ClosePseudoConsole")
	procInitProcThreadAttrList   = kernel32DLL.NewProc("InitializeProcThreadAttributeList")
	procUpdateProcThreadAttr     = kernel32DLL.NewProc("UpdateProcThreadAttribute")
	procDeleteProcThreadAttrList = kernel32DLL.NewProc("DeleteProcThreadAttributeList")
)

func conptySupported() bool {
	for _, proc := range []*windows.LazyProc{
		procCreatePseudoConsole,
		procResizePseudoConsole,
		procClosePseudoConsole,
		procInitProcThreadAttrList,
		procUpdateProcThreadAttr,
		procDeleteProcThreadAttrList,
	} {
		if err := proc.Find(); err != nil {
			return false
		}
	}
	return true
}

func startPTY(workDir string, cols, rows uint16) (ptyProcess, error) {
	shellName, shellPath := resolveWindowsShell()
	if conptySupported() {
		proc, err := startConPTY(workDir, shellName, shellPath, cols, rows)
		if err == nil {
			return proc, nil
		}
	}
	return startPipePTY(workDir, shellName, shellPath)
}

func resolveWindowsShell() (string, string) {
	if p, err := exec.LookPath("powershell.exe"); err == nil && p != "" {
		return "powershell.exe", p
	}
	if sysRoot := strings.TrimSpace(os.Getenv("SystemRoot")); sysRoot != "" {
		candidate := filepath.Join(sysRoot, "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
		if info, err := os.Stat(candidate); err == nil && !info.IsDir() {
			return "powershell.exe", candidate
		}
	}
	if comspec := strings.TrimSpace(os.Getenv("COMSPEC")); comspec != "" {
		if info, err := os.Stat(comspec); err == nil && !info.IsDir() {
			return filepath.Base(comspec), comspec
		}
	}
	if p, err := exec.LookPath("cmd.exe"); err == nil && p != "" {
		return "cmd.exe", p
	}
	return "cmd.exe", "cmd.exe"
}

type conptyProcess struct {
	shell string

	pcMu     sync.Mutex
	hPC      windows.Handle
	pcClosed bool

	inMu     sync.Mutex
	inWrite  windows.Handle
	inClosed bool

	outRead windows.Handle

	procMu sync.Mutex
	procH  windows.Handle
	jobH   windows.Handle

	waitDone    chan struct{}
	exitCode    int
	waitErr     error
	closeOnce   sync.Once
	cleanupOnce sync.Once
}

func startConPTY(workDir, shellName, shellPath string, cols, rows uint16) (ptyProcess, error) {
	var inRead, inWrite, outRead, outWrite windows.Handle
	if err := windows.CreatePipe(&inRead, &inWrite, nil, 0); err != nil {
		return nil, fmt.Errorf("create input pipe: %w", err)
	}
	if err := windows.CreatePipe(&outRead, &outWrite, nil, 0); err != nil {
		_ = windows.CloseHandle(inRead)
		_ = windows.CloseHandle(inWrite)
		return nil, fmt.Errorf("create output pipe: %w", err)
	}

	coord := uint32(cols) | (uint32(rows) << 16)
	var hPC windows.Handle
	r0, _, _ := procCreatePseudoConsole.Call(
		uintptr(coord),
		uintptr(inRead),
		uintptr(outWrite),
		0,
		uintptr(unsafe.Pointer(&hPC)),
	)
	if r0 != 0 || hPC == 0 {
		_ = windows.CloseHandle(inRead)
		_ = windows.CloseHandle(inWrite)
		_ = windows.CloseHandle(outRead)
		_ = windows.CloseHandle(outWrite)
		return nil, fmt.Errorf("CreatePseudoConsole failed: 0x%x", uint32(r0))
	}

	attrList, err := windows.NewProcThreadAttributeList(1)
	if err != nil {
		_, _, _ = procClosePseudoConsole.Call(uintptr(hPC))
		_ = windows.CloseHandle(inRead)
		_ = windows.CloseHandle(inWrite)
		_ = windows.CloseHandle(outRead)
		_ = windows.CloseHandle(outWrite)
		return nil, fmt.Errorf("NewProcThreadAttributeList: %w", err)
	}
	defer attrList.Delete()

	r1, _, e1 := procUpdateProcThreadAttr.Call(
		uintptr(unsafe.Pointer(attrList.List())),
		0,
		windows.PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE,
		uintptr(hPC),
		unsafe.Sizeof(hPC),
		0,
		0,
	)
	if r1 == 0 {
		_, _, _ = procClosePseudoConsole.Call(uintptr(hPC))
		_ = windows.CloseHandle(inRead)
		_ = windows.CloseHandle(inWrite)
		_ = windows.CloseHandle(outRead)
		_ = windows.CloseHandle(outWrite)
		return nil, fmt.Errorf("UpdateProcThreadAttribute: %w", e1)
	}

	var siEx windows.StartupInfoEx
	siEx.StartupInfo.Cb = uint32(unsafe.Sizeof(siEx))
	// Clear inherited redirected stdio handles (e.g. when node daemon or `go test` runs with piped stdio)
	// so the child attaches its std handles to the ConPTY console instead of parent pipes.
	siEx.StartupInfo.Flags = windows.STARTF_USESTDHANDLES
	siEx.ProcThreadAttributeList = attrList.List()

	cmdLine := fmt.Sprintf("%q", shellPath)
	if strings.EqualFold(shellName, "powershell.exe") {
		cmdLine = fmt.Sprintf("%q -NoLogo", shellPath)
	}
	cmdLinePtr, err := windows.UTF16PtrFromString(cmdLine)
	if err != nil {
		_, _, _ = procClosePseudoConsole.Call(uintptr(hPC))
		_ = windows.CloseHandle(inRead)
		_ = windows.CloseHandle(inWrite)
		_ = windows.CloseHandle(outRead)
		_ = windows.CloseHandle(outWrite)
		return nil, err
	}

	var workDirPtr *uint16
	if workDir != "" {
		workDirPtr, err = windows.UTF16PtrFromString(workDir)
		if err != nil {
			_, _, _ = procClosePseudoConsole.Call(uintptr(hPC))
			_ = windows.CloseHandle(inRead)
			_ = windows.CloseHandle(inWrite)
			_ = windows.CloseHandle(outRead)
			_ = windows.CloseHandle(outWrite)
			return nil, err
		}
	}

	envBlock := buildWindowsEnvBlock(buildTerminalEnv(os.Environ()))
	var pi windows.ProcessInformation
	err = windows.CreateProcess(
		nil,
		cmdLinePtr,
		nil,
		nil,
		false,
		windows.EXTENDED_STARTUPINFO_PRESENT|windows.CREATE_UNICODE_ENVIRONMENT,
		&envBlock[0],
		workDirPtr,
		&siEx.StartupInfo,
		&pi,
	)
	// ConPTY already holds its own reference to inRead/outWrite; close parent copies now
	// so outRead sees EOF once conhost tears down.
	_ = windows.CloseHandle(inRead)
	_ = windows.CloseHandle(outWrite)

	if err != nil {
		_, _, _ = procClosePseudoConsole.Call(uintptr(hPC))
		_ = windows.CloseHandle(inWrite)
		_ = windows.CloseHandle(outRead)
		return nil, fmt.Errorf("CreateProcess: %w", err)
	}
	_ = windows.CloseHandle(pi.Thread)

	jobH := createKillOnCloseJob(pi.Process)

	p := &conptyProcess{
		shell:    shellName,
		hPC:      hPC,
		inWrite:  inWrite,
		outRead:  outRead,
		procH:    pi.Process,
		jobH:     jobH,
		waitDone: make(chan struct{}),
	}

	go func() {
		_, waitErr := windows.WaitForSingleObject(pi.Process, windows.INFINITE)
		var code uint32
		if gerr := windows.GetExitCodeProcess(pi.Process, &code); gerr != nil {
			p.exitCode = -1
			p.waitErr = gerr
		} else {
			p.exitCode = int(code)
			p.waitErr = waitErr
		}
		p.closePseudoConsoleOnce()
		close(p.waitDone)
	}()

	return p, nil
}

func createKillOnCloseJob(proc windows.Handle) windows.Handle {
	job, err := windows.CreateJobObject(nil, nil)
	if err != nil {
		return 0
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
		return 0
	}
	if err := windows.AssignProcessToJobObject(job, proc); err != nil {
		_ = windows.CloseHandle(job)
		return 0
	}
	return job
}

func buildWindowsEnvBlock(env []string) []uint16 {
	if len(env) == 0 {
		return []uint16{0, 0}
	}
	var block []uint16
	for _, entry := range env {
		if strings.ContainsRune(entry, 0) {
			continue
		}
		u := utf16.Encode([]rune(entry))
		block = append(block, u...)
		block = append(block, 0)
	}
	block = append(block, 0)
	if len(block) < 2 {
		return []uint16{0, 0}
	}
	return block
}

func (p *conptyProcess) closePseudoConsoleOnce() {
	p.pcMu.Lock()
	hPC := p.hPC
	alreadyClosed := p.pcClosed
	p.pcClosed = true
	p.hPC = 0
	p.pcMu.Unlock()
	if !alreadyClosed && hPC != 0 {
		_, _, _ = procClosePseudoConsole.Call(uintptr(hPC))
	}
}

func (p *conptyProcess) closeInputOnce() {
	p.inMu.Lock()
	h := p.inWrite
	alreadyClosed := p.inClosed
	p.inClosed = true
	p.inWrite = 0
	p.inMu.Unlock()
	if !alreadyClosed && h != 0 {
		_ = windows.CloseHandle(h)
	}
}

func (p *conptyProcess) Read(buf []byte) (int, error) {
	if len(buf) == 0 {
		return 0, nil
	}
	var n uint32
	err := windows.ReadFile(p.outRead, buf, &n, nil)
	if err != nil {
		if errors.Is(err, windows.ERROR_BROKEN_PIPE) ||
			errors.Is(err, windows.ERROR_HANDLE_EOF) ||
			errors.Is(err, windows.ERROR_OPERATION_ABORTED) {
			if n > 0 {
				return int(n), io.EOF
			}
			return 0, io.EOF
		}
		return int(n), err
	}
	if n == 0 {
		return 0, io.EOF
	}
	return int(n), nil
}

func (p *conptyProcess) Write(buf []byte) (int, error) {
	if len(buf) == 0 {
		return 0, nil
	}
	p.inMu.Lock()
	defer p.inMu.Unlock()
	if p.inClosed || p.inWrite == 0 {
		return 0, io.ErrClosedPipe
	}
	var n uint32
	if err := windows.WriteFile(p.inWrite, buf, &n, nil); err != nil {
		return int(n), err
	}
	return int(n), nil
}

func (p *conptyProcess) Resize(cols, rows uint16) error {
	p.pcMu.Lock()
	hPC := p.hPC
	closed := p.pcClosed
	p.pcMu.Unlock()
	if closed || hPC == 0 {
		return errors.New("pseudoconsole closed")
	}
	coord := uint32(cols) | (uint32(rows) << 16)
	r0, _, _ := procResizePseudoConsole.Call(uintptr(hPC), uintptr(coord))
	if r0 != 0 {
		return fmt.Errorf("ResizePseudoConsole failed: 0x%x", uint32(r0))
	}
	return nil
}

func (p *conptyProcess) Wait() (int, error) {
	<-p.waitDone
	p.cleanupOnce.Do(func() {
		p.closeInputOnce()
		p.procMu.Lock()
		if p.outRead != 0 {
			_ = windows.CloseHandle(p.outRead)
			p.outRead = 0
		}
		if p.jobH != 0 {
			_ = windows.CloseHandle(p.jobH)
			p.jobH = 0
		}
		if p.procH != 0 {
			_ = windows.CloseHandle(p.procH)
			p.procH = 0
		}
		p.procMu.Unlock()
	})
	return p.exitCode, p.waitErr
}

func (p *conptyProcess) Close() error {
	p.closeOnce.Do(func() {
		p.closeInputOnce()
		p.procMu.Lock()
		if p.jobH != 0 {
			_ = windows.TerminateJobObject(p.jobH, 1)
			_ = windows.CloseHandle(p.jobH)
			p.jobH = 0
		}
		if p.procH != 0 {
			_ = windows.TerminateProcess(p.procH, 1)
		}
		p.procMu.Unlock()
		p.closePseudoConsoleOnce()
		<-p.waitDone
	})
	return nil
}

func (p *conptyProcess) Shell() string {
	return p.shell
}

func (p *conptyProcess) Mode() string {
	return "conpty"
}

// pipeProcess is the graceful fallback when ConPTY is unavailable.
type pipeProcess struct {
	shell     string
	cmd       *exec.Cmd
	stdin     io.WriteCloser
	stdout    *os.File
	waitDone  chan struct{}
	procMu    sync.Mutex
	exitCode  int
	waitErr   error
	closeOnce sync.Once
}

func startPipePTY(workDir, shellName, shellPath string) (ptyProcess, error) {
	var args []string
	if strings.EqualFold(shellName, "powershell.exe") {
		args = []string{"-NoLogo", "-NoExit", "-Command", "-"}
	}
	cmd := exec.Command(shellPath, args...)
	procutil.HideConsoleWindow(cmd)
	cmd.Dir = workDir
	cmd.Env = buildTerminalEnv(os.Environ())

	stdin, err := cmd.StdinPipe()
	if err != nil {
		return nil, fmt.Errorf("pipe stdin: %w", err)
	}
	pr, pw, err := os.Pipe()
	if err != nil {
		_ = stdin.Close()
		return nil, fmt.Errorf("pipe stdout: %w", err)
	}
	cmd.Stdout = pw
	cmd.Stderr = pw

	if err := cmd.Start(); err != nil {
		_ = stdin.Close()
		_ = pr.Close()
		_ = pw.Close()
		return nil, fmt.Errorf("start pipe shell: %w", err)
	}
	_ = pw.Close()

	pp := &pipeProcess{
		shell:    shellName,
		cmd:      cmd,
		stdin:    stdin,
		stdout:   pr,
		waitDone: make(chan struct{}),
	}
	go func() {
		err := cmd.Wait()
		code := 0
		if err != nil {
			var exitErr *exec.ExitError
			if errors.As(err, &exitErr) {
				code = exitErr.ExitCode()
				err = nil
			} else {
				code = -1
			}
		}
		pp.procMu.Lock()
		pp.exitCode = code
		pp.waitErr = err
		pp.procMu.Unlock()
		close(pp.waitDone)
	}()

	return pp, nil
}

func (p *pipeProcess) Read(buf []byte) (int, error) {
	return p.stdout.Read(buf)
}

func (p *pipeProcess) Write(buf []byte) (int, error) {
	return p.stdin.Write(buf)
}

func (p *pipeProcess) Resize(cols, rows uint16) error {
	return nil
}

func (p *pipeProcess) Wait() (int, error) {
	<-p.waitDone
	if p.stdin != nil {
		_ = p.stdin.Close()
	}
	if p.stdout != nil {
		_ = p.stdout.Close()
	}
	p.procMu.Lock()
	code, err := p.exitCode, p.waitErr
	p.procMu.Unlock()
	return code, err
}

func (p *pipeProcess) Close() error {
	p.closeOnce.Do(func() {
		if p.stdin != nil {
			_ = p.stdin.Close()
		}
		if p.cmd != nil && p.cmd.Process != nil {
			_ = p.cmd.Process.Kill()
		}
		if p.stdout != nil {
			_ = p.stdout.Close()
		}
		<-p.waitDone
	})
	return nil
}

func (p *pipeProcess) Shell() string {
	return p.shell
}

func (p *pipeProcess) Mode() string {
	return "pipe"
}
