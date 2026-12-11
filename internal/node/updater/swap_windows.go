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
	"syscall"
)

const createNoWindow = 0x08000000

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
	args := windowsUpgradeHelperArgs(os.Getpid(), absExe, absNew, helperPath, os.Args[1:])
	cmd := exec.Command(helperPath, args...)
	cmd.SysProcAttr = &syscall.SysProcAttr{HideWindow: true, CreationFlags: createNoWindow}
	if err := cmd.Start(); err != nil {
		_ = os.Remove(helperPath)
		return fmt.Errorf("start upgrade helper: %w", err)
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
	parent, err := os.FindProcess(cfg.parentPID)
	if err != nil {
		return fmt.Errorf("open parent process %d: %w", cfg.parentPID, err)
	}
	if _, err := parent.Wait(); err != nil {
		return fmt.Errorf("wait for parent process %d: %w", cfg.parentPID, err)
	}
	if err := swapExecutableFiles(cfg.exePath, cfg.newBinPath); err != nil {
		return err
	}
	cmd := exec.Command(cfg.exePath, cfg.restart...)
	cmd.SysProcAttr = &syscall.SysProcAttr{HideWindow: true}
	if err := cmd.Start(); err != nil {
		return fmt.Errorf("restart upgraded executable: %w", err)
	}
	_ = os.Remove(cfg.helperPath)
	return nil
}
