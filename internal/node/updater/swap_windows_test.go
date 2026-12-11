//go:build windows

package updater

import (
	"encoding/base64"
	"strings"
	"testing"
	"unicode/utf16"
)

func TestWindowsSwapScriptWaitsForParentAndRollsBack(t *testing.T) {
	script := windowsSwapScript(42, `C:\Program Files\Agent Fleet\agf.exe`, `C:\Temp\agf.new`, `C:\Program Files\Agent Fleet\agf.exe.prev`)
	for _, want := range []string{
		"Get-Process -Id 42",
		"WaitForExit",
		"Move-Item -LiteralPath $exe -Destination $backup -Force",
		"Move-Item -LiteralPath $staged -Destination $exe -Force",
		"Start-Sleep -Milliseconds 250",
	} {
		if !strings.Contains(script, want) {
			t.Fatalf("helper script missing %q:\n%s", want, script)
		}
	}
	decoded, err := base64.StdEncoding.DecodeString(base64.StdEncoding.EncodeToString(utf16LE(script)))
	if err != nil {
		t.Fatalf("round-trip encoded helper script: %v", err)
	}
	if got := string(utf16.Decode([]uint16{uint16(decoded[0]) | uint16(decoded[1])<<8})); got != "$" {
		t.Fatalf("helper command must be UTF-16LE PowerShell input, first rune=%q", got)
	}
}
