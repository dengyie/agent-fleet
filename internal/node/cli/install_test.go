package cli

import (
	"bytes"
	"context"
	"encoding/xml"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestBuildInstallAndUninstallSpecsAllOS(t *testing.T) {
	t.Run("darwin", func(t *testing.T) {
		spec, err := BuildInstallSpec(InstallOptions{
			TargetOS:   "darwin",
			HomeDir:    "/Users/alice",
			ExePath:    "/usr/local/bin/agf",
			ConfigPath: "/Users/alice/.config/agent-fleet/node.yaml",
			UID:        "501",
		})
		if err != nil {
			t.Fatalf("BuildInstallSpec(darwin): %v", err)
		}
		if spec.ServicePath != "/Users/alice/Library/LaunchAgents/com.agentfleet.agf.plist" {
			t.Fatalf("unexpected plist path: %q", spec.ServicePath)
		}
		if spec.LogDir != "/Users/alice/Library/Logs/agent-fleet" {
			t.Fatalf("unexpected log dir: %q", spec.LogDir)
		}
		for _, want := range []string{
			"<key>Label</key>",
			"<string>com.agentfleet.agf</string>",
			"<string>/usr/local/bin/agf</string>",
			"<string>daemon</string>",
			"<string>--config</string>",
			"<string>/Users/alice/.config/agent-fleet/node.yaml</string>",
			"<key>EnvironmentVariables</key>",
			"<key>PATH</key>",
			"<string>/Users/alice/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>",
			"<key>RunAtLoad</key>",
			"<key>KeepAlive</key>",
			"<true/>",
			"/Users/alice/Library/Logs/agent-fleet/stdout.log",
			"/Users/alice/Library/Logs/agent-fleet/stderr.log",
		} {
			if !strings.Contains(spec.FileContent, want) {
				t.Fatalf("plist missing %q:\n%s", want, spec.FileContent)
			}
		}
		// Ensure plist is well-formed XML.
		var doc any
		if err := xml.Unmarshal([]byte(spec.FileContent), &doc); err != nil {
			t.Fatalf("rendered plist is not valid XML: %v\n%s", err, spec.FileContent)
		}
		if len(spec.Commands) != 2 ||
			spec.Commands[0].String() != "launchctl bootout gui/501 /Users/alice/Library/LaunchAgents/com.agentfleet.agf.plist" ||
			spec.Commands[1].String() != "launchctl bootstrap gui/501 /Users/alice/Library/LaunchAgents/com.agentfleet.agf.plist" {
			t.Fatalf("unexpected darwin install commands: %+v", spec.Commands)
		}

		unSpec, err := BuildUninstallSpec(InstallOptions{
			TargetOS: "darwin",
			HomeDir:  "/Users/alice",
			UID:      "501",
		})
		if err != nil {
			t.Fatalf("BuildUninstallSpec(darwin): %v", err)
		}
		if unSpec.ServicePath != spec.ServicePath {
			t.Fatalf("uninstall plist path = %q, want %q", unSpec.ServicePath, spec.ServicePath)
		}
		if len(unSpec.Commands) != 1 || unSpec.Commands[0].String() != "launchctl bootout gui/501 /Users/alice/Library/LaunchAgents/com.agentfleet.agf.plist" {
			t.Fatalf("unexpected darwin uninstall commands: %+v", unSpec.Commands)
		}
	})

	t.Run("linux", func(t *testing.T) {
		spec, err := BuildInstallSpec(InstallOptions{
			TargetOS:   "linux",
			HomeDir:    "/home/alice",
			ExePath:    "/usr/local/bin/agf",
			ConfigPath: "/home/alice/.config/agent-fleet/node.yaml",
		})
		if err != nil {
			t.Fatalf("BuildInstallSpec(linux): %v", err)
		}
		if spec.ServicePath != "/home/alice/.config/systemd/user/agf-daemon.service" {
			t.Fatalf("unexpected systemd unit path: %q", spec.ServicePath)
		}
		for _, want := range []string{
			"ExecStart=/usr/local/bin/agf daemon --config /home/alice/.config/agent-fleet/node.yaml",
			"Restart=always",
			"RestartSec=5",
			"WantedBy=default.target",
		} {
			if !strings.Contains(spec.FileContent, want) {
				t.Fatalf("systemd unit missing %q:\n%s", want, spec.FileContent)
			}
		}
		if len(spec.Commands) != 2 ||
			spec.Commands[0].String() != "systemctl --user daemon-reload" ||
			spec.Commands[1].String() != "systemctl --user enable --now agf-daemon.service" {
			t.Fatalf("unexpected linux install commands: %+v", spec.Commands)
		}

		unSpec, err := BuildUninstallSpec(InstallOptions{
			TargetOS: "linux",
			HomeDir:  "/home/alice",
		})
		if err != nil {
			t.Fatalf("BuildUninstallSpec(linux): %v", err)
		}
		if len(unSpec.Commands) != 2 ||
			unSpec.Commands[0].String() != "systemctl --user disable --now agf-daemon.service" ||
			unSpec.Commands[1].String() != "systemctl --user daemon-reload" {
			t.Fatalf("unexpected linux uninstall commands: %+v", unSpec.Commands)
		}
	})

	t.Run("windows", func(t *testing.T) {
		spec, err := BuildInstallSpec(InstallOptions{
			TargetOS:   "windows",
			HomeDir:    `C:\Users\alice`,
			ExePath:    `C:\Program Files\AgentFleet\agf.exe`,
			ConfigPath: `C:\Users\alice\.config\agent-fleet\node.yaml`,
		})
		if err != nil {
			t.Fatalf("BuildInstallSpec(windows): %v", err)
		}
		wantLogDir := `C:\Users\alice\.local\share\agent-fleet\logs`
		if spec.LogDir != wantLogDir {
			t.Fatalf("windows spec.LogDir = %q, want %q", spec.LogDir, wantLogDir)
		}
		if len(spec.Commands) != 1 {
			t.Fatalf("expected 1 windows install command, got %d", len(spec.Commands))
		}
		gotCmd := spec.Commands[0].String()
		wantCmd := `powershell -NoProfile -NonInteractive -Command "$action = New-ScheduledTaskAction -Execute 'C:\Program Files\AgentFleet\agf.exe' -Argument 'daemon --config \"C:\Users\alice\.config\agent-fleet\node.yaml\" --log-file \"C:\Users\alice\.local\share\agent-fleet\logs\daemon.log\"'; $trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME; $principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited; $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew; Register-ScheduledTask -TaskName 'AgentFleetDaemon' -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Force | Out-Null"`
		if gotCmd != wantCmd {
			t.Fatalf("windows scheduled task command =\n  %s\nwant:\n  %s", gotCmd, wantCmd)
		}
		rawScript := spec.Commands[0].Args[3]
		for _, want := range []string{
			"--log-file",
			`daemon.log`,
			"-ExecutionTimeLimit ([TimeSpan]::Zero)",
			"-RestartCount 999",
			"-RestartInterval (New-TimeSpan -Minutes 1)",
			"-AllowStartIfOnBatteries",
			"-DontStopIfGoingOnBatteries",
			"-StartWhenAvailable",
			"-MultipleInstances IgnoreNew",
			"-Settings $settings",
		} {
			if !strings.Contains(rawScript, want) {
				t.Fatalf("windows scheduled task script missing %q:\n%s", want, rawScript)
			}
		}

		unSpec, err := BuildUninstallSpec(InstallOptions{
			TargetOS: "windows",
			HomeDir:  `C:\Users\alice`,
		})
		if err != nil {
			t.Fatalf("BuildUninstallSpec(windows): %v", err)
		}
		wantUnCmd := `powershell -NoProfile -NonInteractive -Command "Unregister-ScheduledTask -TaskName 'AgentFleetDaemon' -Confirm:$false"`
		if len(unSpec.Commands) != 1 || unSpec.Commands[0].String() != wantUnCmd {
			t.Fatalf("unexpected windows uninstall commands: %+v", unSpec.Commands)
		}
	})
}

func TestInstallEscapingAndValidation(t *testing.T) {
	// XML escaping for macOS launchd plist.
	darwinSpec, err := BuildInstallSpec(InstallOptions{
		TargetOS:   "darwin",
		HomeDir:    "/Users/a&b",
		ExePath:    "/opt/Agent <Fleet>/agf & tool",
		ConfigPath: "/Users/a&b/.config/agent-fleet/node's.yaml",
		UID:        "502",
	})
	if err != nil {
		t.Fatalf("darwin escaping spec: %v", err)
	}
	var parsed any
	if err := xml.Unmarshal([]byte(darwinSpec.FileContent), &parsed); err != nil {
		t.Fatalf("escaped plist failed XML parse: %v\n%s", err, darwinSpec.FileContent)
	}
	if !strings.Contains(darwinSpec.FileContent, "&amp;") || !strings.Contains(darwinSpec.FileContent, "&lt;Fleet&gt;") {
		t.Fatalf("expected XML entities in plist:\n%s", darwinSpec.FileContent)
	}

	// Systemd ExecStart escaping for spaces, %, $, \, and quotes.
	linuxSpec, err := BuildInstallSpec(InstallOptions{
		TargetOS:   "linux",
		HomeDir:    "/home/alice",
		ExePath:    `/opt/agent fleet/bin\agf`,
		ConfigPath: `/home/alice/100% $HOME "cfg"/node.yaml`,
	})
	if err != nil {
		t.Fatalf("linux escaping spec: %v", err)
	}
	wantExecStart := `ExecStart="/opt/agent fleet/bin\\agf" daemon --config "/home/alice/100%% $$HOME \"cfg\"/node.yaml"`
	if !strings.Contains(linuxSpec.FileContent, wantExecStart) {
		t.Fatalf("systemd ExecStart escaping mismatch:\ngot:\n%s\nwant line: %s", linuxSpec.FileContent, wantExecStart)
	}

	// Windows PowerShell single-quote escaping and rejection of embedded double quotes / control chars.
	winSpec, err := BuildInstallSpec(InstallOptions{
		TargetOS:   "windows",
		HomeDir:    `C:\Users\O'Brien`,
		ExePath:    `C:\Apps\O'Brien\agf.exe`,
		ConfigPath: `C:\Users\O'Brien\.config\node.yaml`,
	})
	if err != nil {
		t.Fatalf("windows single-quote escaping spec: %v", err)
	}
	if len(winSpec.Commands) != 1 || !strings.Contains(winSpec.Commands[0].Args[3], `'C:\Apps\O''Brien\agf.exe'`) || !strings.Contains(winSpec.Commands[0].Args[3], `"C:\Users\O''Brien\.config\node.yaml"`) || !strings.Contains(winSpec.Commands[0].Args[3], `"C:\Users\O''Brien\.local\share\agent-fleet\logs\daemon.log"`) {
		t.Fatalf("expected PowerShell single-quote doubling in Windows command: %+v", winSpec.Commands)
	}
	if _, err := BuildInstallSpec(InstallOptions{
		TargetOS:   "windows",
		HomeDir:    `C:\Users\alice`,
		ExePath:    `C:\bad"path\agf.exe`,
		ConfigPath: `C:\Users\alice\node.yaml`,
	}); err == nil {
		t.Fatal("expected error for embedded double quote in Windows exePath")
	}
	if _, err := BuildInstallSpec(InstallOptions{
		TargetOS:   "windows",
		HomeDir:    `C:\Users\bad"home`,
		ExePath:    `C:\Apps\agf.exe`,
		ConfigPath: `C:\Users\alice\node.yaml`,
	}); err == nil {
		t.Fatal("expected error for embedded double quote in Windows logPath")
	}

	// Unsupported OS rejected.
	if _, err := BuildInstallSpec(InstallOptions{TargetOS: "plan9", HomeDir: "/home/alice", ExePath: "/bin/agf"}); err == nil {
		t.Fatal("expected error for unsupported OS")
	}
}

func TestRunNodeInstallAndUninstallWithInjectedDeps(t *testing.T) {
	tmpHome := t.TempDir()
	var ran []string
	deps := installDeps{
		runCommand: func(_ context.Context, spec ServiceCommandSpec) error {
			ran = append(ran, spec.String())
			return nil
		},
		writeFile:  os.WriteFile,
		mkdirAll:   os.MkdirAll,
		removeFile: os.Remove,
	}

	var out bytes.Buffer
	err := runNodeInstallWithDeps(context.Background(), InstallOptions{
		TargetOS:   "linux",
		HomeDir:    tmpHome,
		ExePath:    "/usr/local/bin/agf",
		ConfigPath: filepath.Join(tmpHome, ".config", "agent-fleet", "node.yaml"),
	}, &out, deps)
	if err != nil {
		t.Fatalf("runNodeInstallWithDeps: %v", err)
	}

	unitPath := filepath.Join(tmpHome, ".config", "systemd", "user", "agf-daemon.service")
	data, err := os.ReadFile(unitPath)
	if err != nil {
		t.Fatalf("expected systemd unit file at %s: %v", unitPath, err)
	}
	if !strings.Contains(string(data), "Restart=always") {
		t.Fatalf("unexpected unit content:\n%s", string(data))
	}
	if len(ran) != 2 || ran[0] != "systemctl --user daemon-reload" || ran[1] != "systemctl --user enable --now agf-daemon.service" {
		t.Fatalf("unexpected commands run: %v", ran)
	}

	ran = nil
	out.Reset()
	err = runNodeUninstallWithDeps(context.Background(), InstallOptions{
		TargetOS: "linux",
		HomeDir:  tmpHome,
	}, &out, deps)
	if err != nil {
		t.Fatalf("runNodeUninstallWithDeps: %v", err)
	}
	if _, err := os.Stat(unitPath); !os.IsNotExist(err) {
		t.Fatalf("expected unit file %s to be removed, stat err=%v", unitPath, err)
	}
	if len(ran) != 2 || ran[0] != "systemctl --user disable --now agf-daemon.service" || ran[1] != "systemctl --user daemon-reload" {
		t.Fatalf("unexpected uninstall commands run: %v", ran)
	}
}

func TestNodeInstallAndUninstallDryRunCLI(t *testing.T) {
	cfgDir := t.TempDir()
	cfgPath := filepath.Join(cfgDir, "custom-node.yaml")

	for _, tc := range []struct {
		osName string
		wants  []string
	}{
		{
			osName: "darwin",
			wants: []string{
				"Dry-run (install, os=darwin, service=com.agentfleet.agf):",
				"com.agentfleet.agf.plist",
				"<key>EnvironmentVariables</key>",
				"launchctl bootstrap gui/",
				cfgPath,
			},
		},
		{
			osName: "linux",
			wants: []string{
				"Dry-run (install, os=linux, service=agf-daemon.service):",
				"agf-daemon.service",
				"Restart=always",
				"systemctl --user enable --now agf-daemon.service",
				escapeSystemdArg(cfgPath),
			},
		},
		{
			osName: "windows",
			wants: []string{
				"Dry-run (install, os=windows, service=AgentFleetDaemon):",
				"LogDir:",
				"powershell -NoProfile -NonInteractive -Command",
				"--log-file",
				"-RestartCount 999",
				"-Settings $settings",
				"Register-ScheduledTask -TaskName 'AgentFleetDaemon'",
				"-LogonType Interactive -RunLevel Limited",
				cfgPath,
			},
		},
	} {
		t.Run("install-"+tc.osName, func(t *testing.T) {
			var stdout bytes.Buffer
			root := newRootCmd(BuildInfo{Version: "test"})
			root.SetOut(&stdout)
			root.SetErr(&stdout)
			root.SetArgs([]string{"node", "install", "--config", cfgPath, "--dry-run", "--os", tc.osName})
			if err := root.Execute(); err != nil {
				t.Fatalf("node install --dry-run --os %s: %v", tc.osName, err)
			}
			got := stdout.String()
			for _, want := range tc.wants {
				if !strings.Contains(got, want) {
					t.Fatalf("dry-run output for %s missing %q:\n%s", tc.osName, want, got)
				}
			}
		})

		t.Run("uninstall-"+tc.osName, func(t *testing.T) {
			var stdout bytes.Buffer
			root := newRootCmd(BuildInfo{Version: "test"})
			root.SetOut(&stdout)
			root.SetErr(&stdout)
			root.SetArgs([]string{"node", "uninstall", "--dry-run", "--os", tc.osName})
			if err := root.Execute(); err != nil {
				t.Fatalf("node uninstall --dry-run --os %s: %v", tc.osName, err)
			}
			if !strings.Contains(stdout.String(), "Dry-run (uninstall, os="+tc.osName) {
				t.Fatalf("unexpected uninstall dry-run output:\n%s", stdout.String())
			}
		})
	}
}
