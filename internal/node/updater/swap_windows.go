//go:build windows

package updater

import (
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"time"

	"github.com/dengyie/agent-fleet/internal/node/procutil"
	"golang.org/x/sys/windows"
)

// SwapExecutable hands the staged binary to a detached copy of agf. Windows
// keeps the running executable image open, so the parent must exit before the
// helper performs the rename. The helper then starts the replacement with the
// original command line.
func SwapExecutable(exePath, newBinPath string) error {
	if strings.TrimSpace(exePath) == "" {
		return errors.New("executable path is required")
	}
	if strings.TrimSpace(newBinPath) == "" {
		return errors.New("new binary path is required")
	}
	sourcePath, err := os.Executable()
	if err != nil {
		return fmt.Errorf("resolve upgrade helper executable: %w", err)
	}
	absExe, err := filepath.Abs(filepath.Clean(exePath))
	if err != nil {
		return fmt.Errorf("resolve executable path: %w", err)
	}
	absNew, err := filepath.Abs(filepath.Clean(newBinPath))
	if err != nil {
		return fmt.Errorf("resolve staged binary path: %w", err)
	}
	helperPath, err := stageHelperExecutable(filepath.Dir(absExe), sourcePath)
	if err != nil {
		return err
	}
	doneFile, helperRestartArgs := resolveWindowsUpgradeRestart(absExe, os.Args[1:], os.Getenv(WindowsSupervisedEnv))
	if doneFile != "" {
		if err := os.WriteFile(doneFile, []byte("upgrading\n"), 0o600); err != nil {
			_ = os.Remove(helperPath)
			return fmt.Errorf("write upgrade flag %s: %w", doneFile, err)
		}
	}
	args := windowsUpgradeHelperArgs(os.Getpid(), absExe, absNew, helperPath, doneFile, helperRestartArgs)
	cmd := exec.Command(helperPath, args...)
	procutil.HideConsoleWindow(cmd)
	if err := cmd.Start(); err != nil {
		_ = os.Remove(helperPath)
		if doneFile != "" {
			_ = os.Remove(doneFile)
		}
		return fmt.Errorf("start upgrade helper: %w", err)
	}
	return nil
}

func resolveWindowsUpgradeRestart(absExe string, processArgs []string, supervisedEnv string) (doneFile string, restartArgs []string) {
	restartArgs = restartArgsForProcess(processArgs)
	if len(restartArgs) > 0 && supervisedEnv == "1" {
		return WindowsUpgradeFlagPath(absExe), nil
	}
	return "", restartArgs
}

// restartArgsForProcess returns the original command line only for a daemon
// upgrade. A one-shot `agf upgrade` must exit after installing the new binary;
// restarting it would immediately re-enter the upgrade command and can rotate
// the .prev backup a second time. The daemon's supervisor owns its lifecycle,
// so it is the only command that needs to be relaunched here.
func restartArgsForProcess(args []string) []string {
	for i := 0; i < len(args); i++ {
		arg := args[i]
		if arg == "--" {
			if i+1 < len(args) && args[i+1] == "daemon" {
				return append([]string(nil), args...)
			}
			return nil
		}
		if strings.HasPrefix(arg, "--") {
			if strings.Contains(arg, "=") {
				continue
			}
			// These persistent flags consume the following token. Do not
			// mistake a value equal to "daemon" for the subcommand.
			switch arg {
			case "--config", "--auth-file", "--proxy-mode":
				i++
			}
			continue
		}
		if arg == "daemon" {
			return append([]string(nil), args...)
		}
		return nil
	}
	return nil
}

func stageHelperExecutable(dir, sourcePath string) (string, error) {
	src, err := os.Open(sourcePath)
	if err != nil {
		return "", fmt.Errorf("open upgrade helper source: %w", err)
	}
	defer src.Close()
	dst, err := os.CreateTemp(dir, ".agf-updater-*.exe")
	if err != nil {
		return "", fmt.Errorf("create upgrade helper: %w", err)
	}
	path := dst.Name()
	cleanup := func() {
		_ = dst.Close()
		_ = os.Remove(path)
	}
	if _, err := io.Copy(dst, src); err != nil {
		cleanup()
		return "", fmt.Errorf("copy upgrade helper: %w", err)
	}
	if err := dst.Close(); err != nil {
		_ = os.Remove(path)
		return "", fmt.Errorf("close upgrade helper: %w", err)
	}
	return path, nil
}

type windowsUpgradeHelperConfig struct {
	parentPID  int
	exePath    string
	newBinPath string
	helperPath string
	doneFile   string
	restart    []string
}

func parseWindowsUpgradeHelperArgs(args []string) (windowsUpgradeHelperConfig, error) {
	var cfg windowsUpgradeHelperConfig
	for i := 0; i < len(args); i++ {
		if args[i] == "--restart-arg" {
			if i+1 >= len(args) {
				return cfg, errors.New("--restart-arg requires a value")
			}
			cfg.restart = append(cfg.restart, args[i+1])
			i++
			continue
		}
		if i+1 >= len(args) {
			return cfg, fmt.Errorf("%s requires a value", args[i])
		}
		value := args[i+1]
		switch args[i] {
		case "--parent-pid":
			pid, err := strconv.Atoi(value)
			if err != nil || pid <= 0 {
				return cfg, fmt.Errorf("invalid --parent-pid %q", value)
			}
			cfg.parentPID = pid
		case "--exe":
			cfg.exePath = value
		case "--new":
			cfg.newBinPath = value
		case "--helper":
			cfg.helperPath = value
		case "--done-file":
			cfg.doneFile = value
		default:
			return cfg, fmt.Errorf("unknown upgrade helper argument %q", args[i])
		}
		i++
	}
	if cfg.parentPID <= 0 || strings.TrimSpace(cfg.exePath) == "" || strings.TrimSpace(cfg.newBinPath) == "" || strings.TrimSpace(cfg.helperPath) == "" {
		return cfg, errors.New("upgrade helper requires --parent-pid, --exe, --new, and --helper")
	}
	return cfg, nil
}

// RunUpgradeHelper waits for the parent agf process, replaces its executable,
// and starts the replacement. It is called only by the hidden CLI command.
func RunUpgradeHelper(args []string) error {
	cfg, err := parseWindowsUpgradeHelperArgs(args)
	if err != nil {
		return err
	}
	if strings.TrimSpace(cfg.doneFile) != "" {
		defer func() { _ = os.Remove(cfg.doneFile) }()
	}
	if err := waitForParentExit(cfg.parentPID); err != nil {
		return err
	}
	if err := swapExecutableFiles(cfg.exePath, cfg.newBinPath); err != nil {
		return err
	}
	if strings.TrimSpace(cfg.doneFile) != "" {
		_ = os.Remove(cfg.doneFile)
	}
	if len(cfg.restart) > 0 {
		cmd := exec.Command(cfg.exePath, cfg.restart...)
		procutil.HideConsoleWindow(cmd)
		if err := cmd.Start(); err != nil {
			return fmt.Errorf("restart upgraded executable: %w", err)
		}
	}
	cleanupUpgradeHelper(cfg.helperPath)
	return nil
}

func waitForParentExit(pid int) error {
	h, err := windows.OpenProcess(windows.SYNCHRONIZE, false, uint32(pid))
	if err != nil {
		// The parent can exit between CreateProcess and this OpenProcess call.
		// ERROR_INVALID_PARAMETER/ERROR_NOT_FOUND means there is no process left
		// to wait for, which is the desired state for the replacement.
		if errors.Is(err, windows.ERROR_INVALID_PARAMETER) || errors.Is(err, windows.ERROR_NOT_FOUND) {
			return nil
		}
		return fmt.Errorf("open parent process %d: %w", pid, err)
	}
	defer windows.CloseHandle(h)
	result, err := windows.WaitForSingleObject(h, windows.INFINITE)
	if err != nil {
		return fmt.Errorf("wait for parent process %d: %w", pid, err)
	}
	if result != windows.WAIT_OBJECT_0 {
		return fmt.Errorf("wait for parent process %d returned status %#x", pid, result)
	}
	return nil
}

func cleanupUpgradeHelper(path string) {
	if strings.TrimSpace(path) == "" {
		return
	}
	if err := os.Remove(path); err == nil {
		return
	}
	// Windows cannot unlink the helper image while it is running. Schedule the
	// leftover for deletion at reboot rather than treating cleanup failure as a
	// failed upgrade. A future helper launch will use a fresh temp filename.
	from, err := windows.UTF16PtrFromString(path)
	if err == nil {
		_ = windows.MoveFileEx(from, nil, windows.MOVEFILE_DELAY_UNTIL_REBOOT)
	}
}

// CleanupStaleHelpers removes leftover .agf-updater-*.exe helper images older
// than one minute from the executable directory on Windows. Non-admin runs
// cannot always schedule MOVEFILE_DELAY_UNTIL_REBOOT, so startup sweeps clean
// up prior upgrade leftovers best-effort.
func CleanupStaleHelpers(exePath string) {
	if strings.TrimSpace(exePath) == "" {
		return
	}
	dir := filepath.Dir(exePath)
	entries, err := os.ReadDir(dir)
	if err != nil {
		return
	}
	cutoff := time.Now().Add(-1 * time.Minute)
	for _, entry := range entries {
		if entry.IsDir() {
			continue
		}
		name := entry.Name()
		if !strings.HasPrefix(name, ".agf-updater-") || !strings.HasSuffix(strings.ToLower(name), ".exe") {
			continue
		}
		info, err := entry.Info()
		if err != nil || info.ModTime().After(cutoff) {
			continue
		}
		_ = os.Remove(filepath.Join(dir, name))
	}
}
