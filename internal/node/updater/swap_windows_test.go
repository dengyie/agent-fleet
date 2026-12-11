//go:build windows

package updater

import (
	"reflect"
	"testing"
)

func TestWindowsUpgradeHelperArgsContract(t *testing.T) {
	got := windowsUpgradeHelperArgs(42, `C:\Agent Fleet\agf.exe`, `C:\Temp\agf.new`, `C:\Agent Fleet\agf.exe`, []string{"daemon", "--config", `C:\Users\alice\node.yaml`})
	want := []string{"__upgrade-helper", "--parent-pid", "42", "--exe", `C:\Agent Fleet\agf.exe`, "--new", `C:\Temp\agf.new`, "--helper", `C:\Agent Fleet\agf.exe`, "--restart-arg", "daemon", "--restart-arg", "--config", "--restart-arg", `C:\Users\alice\node.yaml`}
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("helper args = %#v, want %#v", got, want)
	}
	cfg, err := parseWindowsUpgradeHelperArgs(got[1:])
	if err != nil {
		t.Fatalf("parse helper args: %v", err)
	}
	if cfg.parentPID != 42 || cfg.exePath != `C:\Agent Fleet\agf.exe` || cfg.newBinPath != `C:\Temp\agf.new` || !reflect.DeepEqual(cfg.restart, []string{"daemon", "--config", `C:\Users\alice\node.yaml`}) {
		t.Fatalf("parsed helper config = %+v", cfg)
	}
}

func TestParseWindowsUpgradeHelperArgsRejectsIncompleteInput(t *testing.T) {
	if _, err := parseWindowsUpgradeHelperArgs([]string{"--parent-pid", "42"}); err == nil {
		t.Fatal("expected missing helper arguments to fail")
	}
	if _, err := parseWindowsUpgradeHelperArgs([]string{"--parent-pid", "42", "--exe", "x", "--new", "y", "--helper", "h", "--restart-arg"}); err == nil {
		t.Fatal("expected missing restart argument value to fail")
	}
}
