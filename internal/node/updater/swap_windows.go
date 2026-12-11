//go:build windows

package updater

import (
	"encoding/base64"
	"encoding/binary"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"unicode/utf16"
)

// swapExecutableForUpdate stages the verified binary beside the running
// executable and delegates the rename to PowerShell. Windows keeps the image
// file open while agf is running, so the current process cannot safely rename
// itself. The detached helper waits for this process to exit, replaces the
// executable, and leaves service managers to restart agf.
func swapExecutableForUpdate(exePath, newBinPath string) error {
	if strings.TrimSpace(exePath) == "" || strings.TrimSpace(newBinPath) == "" {
		return errors.New("executable and update paths are required")
	}
	absExe, err := filepath.Abs(filepath.Clean(exePath))
	if err != nil {
		return fmt.Errorf("resolve executable path: %w", err)
	}
	absNew, err := filepath.Abs(filepath.Clean(newBinPath))
	if err != nil {
		return fmt.Errorf("resolve new binary path: %w", err)
	}
	if _, err := os.Stat(absNew); err != nil {
		return fmt.Errorf("stat new binary %s: %w", absNew, err)
	}
	if err := os.MkdirAll(filepath.Dir(absExe), 0o755); err != nil {
		return fmt.Errorf("ensure executable dir: %w", err)
	}
	staged, err := stageInDir(filepath.Dir(absExe), filepath.Base(absExe), absNew)
	if err != nil {
		return err
	}

	script := windowsSwapScript(os.Getpid(), absExe, staged, absExe+".prev")
	encoded := base64.StdEncoding.EncodeToString(utf16LE(script))
	cmd := exec.Command("powershell.exe", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-EncodedCommand", encoded)
	cmd.Stdout = nil
	cmd.Stderr = nil
	cmd.Stdin = nil
	if err := cmd.Start(); err != nil {
		_ = os.Remove(staged)
		return fmt.Errorf("start detached update helper: %w", err)
	}
	_ = cmd.Process.Release()
	return nil
}

func utf16LE(value string) []byte {
	words := utf16.Encode([]rune(value))
	out := make([]byte, len(words)*2)
	for i, word := range words {
		binary.LittleEndian.PutUint16(out[i*2:], word)
	}
	return out
}

func windowsSwapScript(parentPID int, exePath, stagedPath, backupPath string) string {
	quote := func(value string) string { return "'" + strings.ReplaceAll(value, "'", "''") + "'" }
	return fmt.Sprintf(`$ErrorActionPreference = 'Stop'
$parent = Get-Process -Id %d -ErrorAction SilentlyContinue
if ($null -ne $parent) { $parent.WaitForExit() }
$exe = %s
$staged = %s
$backup = %s
$last = $null
for ($attempt = 0; $attempt -lt 120; $attempt++) {
  try {
    if (Test-Path -LiteralPath $backup) { Remove-Item -LiteralPath $backup -Force }
    $movedOriginal = $false
    if (Test-Path -LiteralPath $exe) { Move-Item -LiteralPath $exe -Destination $backup -Force; $movedOriginal = $true }
    try {
      Move-Item -LiteralPath $staged -Destination $exe -Force
      exit 0
    } catch {
      if ($movedOriginal -and (Test-Path -LiteralPath $backup) -and -not (Test-Path -LiteralPath $exe)) {
        Move-Item -LiteralPath $backup -Destination $exe -Force
      }
      throw
    }
  } catch {
    $last = $_
    Start-Sleep -Milliseconds 250
  }
}
throw $last
`, parentPID, quote(exePath), quote(stagedPath), quote(backupPath))
}
