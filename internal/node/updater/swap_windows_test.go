//go:build windows

package updater

import (
	"bytes"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"testing"
)

func TestWindowsUpgradeHelperArgsContract(t *testing.T) {
	got := windowsUpgradeHelperArgs(42, `C:\Agent Fleet\agf.exe`, `C:\Temp\agf.new`, `C:\Agent Fleet\.agf-updater.exe`, "", []string{"daemon", "--config", `C:\Users\alice\node.yaml`})
	want := []string{"__upgrade-helper", "--parent-pid", "42", "--exe", `C:\Agent Fleet\agf.exe`, "--new", `C:\Temp\agf.new`, "--helper", `C:\Agent Fleet\.agf-updater.exe`, "--restart-arg", "daemon", "--restart-arg", "--config", "--restart-arg", `C:\Users\alice\node.yaml`}
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("helper args = %#v, want %#v", got, want)
	}
	cfg, err := parseWindowsUpgradeHelperArgs(got[1:])
	if err != nil {
		t.Fatalf("parse helper args: %v", err)
	}
	if cfg.parentPID != 42 || cfg.exePath != `C:\Agent Fleet\agf.exe` || cfg.newBinPath != `C:\Temp\agf.new` || cfg.doneFile != "" || !reflect.DeepEqual(cfg.restart, []string{"daemon", "--config", `C:\Users\alice\node.yaml`}) {
		t.Fatalf("parsed helper config = %+v", cfg)
	}

	gotSupervised := windowsUpgradeHelperArgs(42, `C:\Agent Fleet\agf.exe`, `C:\Temp\agf.new`, `C:\Agent Fleet\.agf-updater.exe`, `C:\Agent Fleet\agf.exe.upgrading`, nil)
	wantSupervised := []string{"__upgrade-helper", "--parent-pid", "42", "--exe", `C:\Agent Fleet\agf.exe`, "--new", `C:\Temp\agf.new`, "--helper", `C:\Agent Fleet\.agf-updater.exe`, "--done-file", `C:\Agent Fleet\agf.exe.upgrading`}
	if !reflect.DeepEqual(gotSupervised, wantSupervised) {
		t.Fatalf("supervised helper args = %#v, want %#v", gotSupervised, wantSupervised)
	}
	cfgSupervised, err := parseWindowsUpgradeHelperArgs(gotSupervised[1:])
	if err != nil {
		t.Fatalf("parse supervised helper args: %v", err)
	}
	if cfgSupervised.doneFile != `C:\Agent Fleet\agf.exe.upgrading` || len(cfgSupervised.restart) != 0 {
		t.Fatalf("parsed supervised helper config = %+v", cfgSupervised)
	}
}

func TestParseWindowsUpgradeHelperArgsRejectsIncompleteInput(t *testing.T) {
	if _, err := parseWindowsUpgradeHelperArgs([]string{"--parent-pid", "42"}); err == nil {
		t.Fatal("expected missing helper arguments to fail")
	}
	if _, err := parseWindowsUpgradeHelperArgs([]string{"--parent-pid", "42", "--exe", "x", "--new", "y", "--helper", "h", "--restart-arg"}); err == nil {
		t.Fatal("expected missing restart argument value to fail")
	}
	if _, err := parseWindowsUpgradeHelperArgs([]string{"--parent-pid", "42", "--exe", "x", "--new", "y", "--helper", "h", "--done-file"}); err == nil {
		t.Fatal("expected missing done-file value to fail")
	}
}

func TestResolveWindowsUpgradeRestart(t *testing.T) {
	exe := `C:\Apps\agf.exe`
	daemonArgs := []string{"daemon", "--config", `C:\Users\alice\node.yaml`}

	doneFile, restart := resolveWindowsUpgradeRestart(exe, daemonArgs, "1")
	if doneFile != `C:\Apps\agf.exe.upgrading` || len(restart) != 0 {
		t.Fatalf("supervised daemon = (%q, %#v), want (%q, nil)", doneFile, restart, `C:\Apps\agf.exe.upgrading`)
	}

	doneFile, restart = resolveWindowsUpgradeRestart(exe, daemonArgs, "")
	if doneFile != "" || !reflect.DeepEqual(restart, daemonArgs) {
		t.Fatalf("unsupervised daemon = (%q, %#v), want (\"\", %#v)", doneFile, restart, daemonArgs)
	}

	doneFile, restart = resolveWindowsUpgradeRestart(exe, []string{"upgrade"}, "1")
	if doneFile != "" || len(restart) != 0 {
		t.Fatalf("one-shot upgrade with supervised env = (%q, %#v), want (\"\", nil)", doneFile, restart)
	}
}

func TestRunUpgradeHelperRemovesDoneFileOnSuccessAndFailure(t *testing.T) {
	// Spawn and wait on a trivial no-op test binary execution to get a guaranteed exited PID.
	probe := exec.Command(os.Args[0], "-test.run=^$")
	if err := probe.Run(); err != nil {
		t.Fatalf("run probe process: %v", err)
	}
	deadPID := probe.Process.Pid

	t.Run("success removes done file and swaps binary", func(t *testing.T) {
		dir := t.TempDir()
		exePath := filepath.Join(dir, "agf.exe")
		newPath := filepath.Join(dir, "agf.new")
		helperPath := filepath.Join(dir, ".agf-updater-test.exe")
		doneFile := WindowsUpgradeFlagPath(exePath)

		oldBytes := []byte("old-win-binary")
		newBytes := []byte("new-win-binary")
		if err := os.WriteFile(exePath, oldBytes, 0o600); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(newPath, newBytes, 0o600); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(helperPath, []byte("helper"), 0o600); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(doneFile, []byte("upgrading\n"), 0o600); err != nil {
			t.Fatal(err)
		}

		args := windowsUpgradeHelperArgs(deadPID, exePath, newPath, helperPath, doneFile, nil)
		if err := RunUpgradeHelper(args[1:]); err != nil {
			t.Fatalf("RunUpgradeHelper: %v", err)
		}
		if _, err := os.Stat(doneFile); !os.IsNotExist(err) {
			t.Fatalf("expected doneFile %s to be removed, stat err=%v", doneFile, err)
		}
		if _, err := os.Stat(helperPath); !os.IsNotExist(err) {
			t.Fatalf("expected helperPath %s to be removed, stat err=%v", helperPath, err)
		}
		gotExe, err := os.ReadFile(exePath)
		if err != nil {
			t.Fatal(err)
		}
		if !bytes.Equal(gotExe, newBytes) {
			t.Fatalf("exe bytes = %q, want %q", gotExe, newBytes)
		}
		gotPrev, err := os.ReadFile(exePath + ".prev")
		if err != nil {
			t.Fatal(err)
		}
		if !bytes.Equal(gotPrev, oldBytes) {
			t.Fatalf(".prev bytes = %q, want %q", gotPrev, oldBytes)
		}
	})

	t.Run("failure still removes done file via defer", func(t *testing.T) {
		dir := t.TempDir()
		exePath := filepath.Join(dir, "agf.exe")
		missingNewPath := filepath.Join(dir, "missing.new")
		helperPath := filepath.Join(dir, ".agf-updater-test.exe")
		doneFile := WindowsUpgradeFlagPath(exePath)

		if err := os.WriteFile(doneFile, []byte("upgrading\n"), 0o600); err != nil {
			t.Fatal(err)
		}
		args := windowsUpgradeHelperArgs(deadPID, exePath, missingNewPath, helperPath, doneFile, nil)
		if err := RunUpgradeHelper(args[1:]); err == nil {
			t.Fatal("expected RunUpgradeHelper to fail on missing new binary")
		}
		if _, err := os.Stat(doneFile); !os.IsNotExist(err) {
			t.Fatalf("expected doneFile %s to be removed on failure, stat err=%v", doneFile, err)
		}
	})
}

func TestRestartArgsForProcessOnlyRestartsDaemon(t *testing.T) {
	for _, tc := range []struct {
		name string
		args []string
		want []string
	}{
		{name: "upgrade", args: []string{"upgrade", "--hub", "https://fleet.example"}},
		{name: "upgrade config value daemon", args: []string{"--config", "daemon", "upgrade"}},
		{name: "daemon", args: []string{"daemon", "--config", `C:\Users\mango\node.yaml`}, want: []string{"daemon", "--config", `C:\Users\mango\node.yaml`}},
		{name: "global flags before daemon", args: []string{"--config", `C:\Users\mango\node.yaml`, "daemon"}, want: []string{"--config", `C:\Users\mango\node.yaml`, "daemon"}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			got := restartArgsForProcess(tc.args)
			if !reflect.DeepEqual(got, tc.want) {
				t.Fatalf("restart args = %#v, want %#v", got, tc.want)
			}
		})
	}
}
