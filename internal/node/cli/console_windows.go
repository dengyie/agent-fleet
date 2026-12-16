//go:build windows

package cli

import (
	"os"
	"sync"

	"golang.org/x/sys/windows"
)

const cpUTF8 uint32 = 65001

var (
	consoleKernel32        = windows.NewLazySystemDLL("kernel32.dll")
	procGetConsoleOutputCP = consoleKernel32.NewProc("GetConsoleOutputCP")
	procSetConsoleOutputCP = consoleKernel32.NewProc("SetConsoleOutputCP")
	procGetConsoleCP       = consoleKernel32.NewProc("GetConsoleCP")
	procSetConsoleCP       = consoleKernel32.NewProc("SetConsoleCP")
)

type savedConsoleHandleMode struct {
	handle windows.Handle
	mode   uint32
}

func getConsoleOutputCP() uint32 {
	r, _, _ := procGetConsoleOutputCP.Call()
	return uint32(r)
}

func setConsoleOutputCP(cp uint32) {
	if cp == 0 {
		return
	}
	_, _, _ = procSetConsoleOutputCP.Call(uintptr(cp))
}

func getConsoleCP() uint32 {
	r, _, _ := procGetConsoleCP.Call()
	return uint32(r)
}

func setConsoleCP(cp uint32) {
	if cp == 0 {
		return
	}
	_, _, _ = procSetConsoleCP.Call(uintptr(cp))
}

func getFileConsoleMode(v any) (windows.Handle, uint32, bool) {
	f, ok := v.(*os.File)
	if !ok || f == nil {
		return 0, 0, false
	}
	fd := f.Fd()
	if fd == 0 || fd == ^uintptr(0) {
		return 0, 0, false
	}
	h := windows.Handle(fd)
	if h == windows.InvalidHandle {
		return 0, 0, false
	}
	var mode uint32
	if err := windows.GetConsoleMode(h, &mode); err != nil {
		return 0, 0, false
	}
	return h, mode, true
}

func isConsoleFile(f *os.File) bool {
	_, _, ok := getFileConsoleMode(f)
	return ok
}

func snapshotConsoleModes(handles ...any) []savedConsoleHandleMode {
	var saved []savedConsoleHandleMode
	for _, item := range handles {
		h, mode, ok := getFileConsoleMode(item)
		if !ok {
			continue
		}
		seen := false
		for _, prev := range saved {
			if prev.handle == h {
				seen = true
				break
			}
		}
		if !seen {
			saved = append(saved, savedConsoleHandleMode{handle: h, mode: mode})
		}
	}
	return saved
}

func restoreConsoleModes(saved []savedConsoleHandleMode) {
	for _, item := range saved {
		if item.handle != 0 && item.handle != windows.InvalidHandle {
			_ = windows.SetConsoleMode(item.handle, item.mode)
		}
	}
}

// ensureWindowsConsoleUTF8 switches non-zero Windows console input/output code pages to
// UTF-8 (65001) and returns an idempotent closure restoring the prior code pages.
func ensureWindowsConsoleUTF8() func() {
	prevOut := getConsoleOutputCP()
	prevIn := getConsoleCP()
	if prevOut != 0 && prevOut != cpUTF8 {
		setConsoleOutputCP(cpUTF8)
	}
	if prevIn != 0 && prevIn != cpUTF8 {
		setConsoleCP(cpUTF8)
	}
	if prevOut == 0 && prevIn == 0 {
		return func() {}
	}
	var once sync.Once
	return func() {
		once.Do(func() {
			if prevOut != 0 && getConsoleOutputCP() != prevOut {
				setConsoleOutputCP(prevOut)
			}
			if prevIn != 0 && getConsoleCP() != prevIn {
				setConsoleCP(prevIn)
			}
		})
	}
}

// initCLIConsole ensures UTF-8 console code pages when stdout or stderr is attached to
// a real Windows console, returning a no-op closure when stdio is piped or redirected.
func initCLIConsole() func() {
	if !isConsoleFile(os.Stdout) && !isConsoleFile(os.Stderr) {
		return func() {}
	}
	return ensureWindowsConsoleUTF8()
}
