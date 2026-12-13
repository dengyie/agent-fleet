package cli

import (
	"bytes"
	"context"
	"encoding/xml"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
	"unicode/utf16"

	"github.com/dengyie/agent-fleet/internal/node/procutil"
	"github.com/dengyie/agent-fleet/internal/node/updater"
	"github.com/spf13/cobra"
)

const (
	darwinLaunchdLabel   = "com.agentfleet.agf"
	linuxSystemdUnitName = "agf-daemon.service"
	windowsTaskName      = "AgentFleetDaemon"
	windowsLauncherName  = "daemon-launcher.vbs"
	darwinDefaultPathEnv = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
)

// ServiceCommandSpec describes one OS service manager command invocation.
type ServiceCommandSpec struct {
	Binary        string
	Args          []string
	IgnoreFailure bool
}

// String formats the command specification for human-readable dry-run output.
func (c ServiceCommandSpec) String() string {
	parts := make([]string, 0, 1+len(c.Args))
	parts = append(parts, formatCLIToken(c.Binary))
	for _, arg := range c.Args {
		parts = append(parts, formatCLIToken(arg))
	}
	return strings.Join(parts, " ")
}

// ServiceSpec holds the rendered OS user-service definition and management commands.
type ServiceSpec struct {
	TargetOS    string
	ServiceName string
	ServicePath string
	LogDir      string
	FileContent string
	Commands    []ServiceCommandSpec
}

// InstallOptions configures rendering, installation, and uninstallation of the node user service.
type InstallOptions struct {
	TargetOS   string
	ConfigPath string
	ExePath    string
	HomeDir    string
	UID        string
	DryRun     bool
}

type installDeps struct {
	runCommand func(ctx context.Context, spec ServiceCommandSpec) error
	writeFile  func(path string, data []byte, perm os.FileMode) error
	mkdirAll   func(path string, perm os.FileMode) error
	removeFile func(path string) error
}

func defaultInstallDeps() installDeps {
	return installDeps{
		runCommand: func(ctx context.Context, spec ServiceCommandSpec) error {
			if ctx == nil {
				ctx = context.Background()
			}
			cmd := exec.CommandContext(ctx, spec.Binary, spec.Args...)
			procutil.HideConsoleWindow(cmd)
			out, err := cmd.CombinedOutput()
			if err != nil {
				trimmed := strings.TrimSpace(string(out))
				if trimmed != "" {
					return fmt.Errorf("%s: %w (%s)", spec.Binary, err, trimmed)
				}
				return fmt.Errorf("%s: %w", spec.Binary, err)
			}
			return nil
		},
		writeFile: os.WriteFile,
		mkdirAll:  os.MkdirAll,
		removeFile: func(p string) error {
			err := os.Remove(p)
			if os.IsNotExist(err) {
				return nil
			}
			return err
		},
	}
}

func newNodeInstallCmd(cfgPath *string) *cobra.Command {
	var dryRun bool
	var targetOS string

	cmd := &cobra.Command{
		Use:   "install",
		Short: "Install agf daemon as an OS user service (launchd / systemd --user / Task Scheduler)",
		RunE: func(cmd *cobra.Command, _ []string) error {
			resolvedCfg := *cfgPath
			if cfgFlag := cmd.Flag("config"); cfgFlag != nil && !cfgFlag.Changed {
				if normOS, err := normalizeTargetOS(targetOS); err == nil && normOS != runtime.GOOS {
					resolvedCfg = ""
				}
			}
			return RunNodeInstall(cmd.Context(), InstallOptions{
				TargetOS:   targetOS,
				ConfigPath: resolvedCfg,
				DryRun:     dryRun,
			}, cmd.OutOrStdout())
		},
	}
	cmd.Flags().BoolVar(&dryRun, "dry-run", false, "preview rendered service definition and commands without modifying the system")
	cmd.Flags().StringVar(&targetOS, "os", runtime.GOOS, "target OS (darwin|linux|windows)")
	return cmd
}

func newNodeUninstallCmd() *cobra.Command {
	var dryRun bool
	var targetOS string

	cmd := &cobra.Command{
		Use:   "uninstall",
		Short: "Remove the agf daemon OS user service",
		RunE: func(cmd *cobra.Command, _ []string) error {
			return RunNodeUninstall(cmd.Context(), InstallOptions{
				TargetOS: targetOS,
				DryRun:   dryRun,
			}, cmd.OutOrStdout())
		},
	}
	cmd.Flags().BoolVar(&dryRun, "dry-run", false, "preview service removal commands without modifying the system")
	cmd.Flags().StringVar(&targetOS, "os", runtime.GOOS, "target OS (darwin|linux|windows)")
	return cmd
}

// RunNodeInstall renders and installs the agf daemon OS user service (or prints a preview when DryRun is true).
func RunNodeInstall(ctx context.Context, opts InstallOptions, out io.Writer) error {
	return runNodeInstallWithDeps(ctx, opts, out, defaultInstallDeps())
}

// RunNodeUninstall removes the agf daemon OS user service (or prints a preview when DryRun is true).
func RunNodeUninstall(ctx context.Context, opts InstallOptions, out io.Writer) error {
	return runNodeUninstallWithDeps(ctx, opts, out, defaultInstallDeps())
}

func runNodeInstallWithDeps(ctx context.Context, opts InstallOptions, out io.Writer, deps installDeps) error {
	spec, err := BuildInstallSpec(opts)
	if err != nil {
		return err
	}

	if opts.DryRun {
		writeServicePreview(out, "install", spec)
		return nil
	}

	if spec.LogDir != "" {
		if err := deps.mkdirAll(spec.LogDir, 0o755); err != nil {
			return fmt.Errorf("create service log directory %s: %w", spec.LogDir, err)
		}
	}
	if spec.ServicePath != "" {
		if err := deps.mkdirAll(filepath.Dir(spec.ServicePath), 0o755); err != nil {
			return fmt.Errorf("create service directory %s: %w", filepath.Dir(spec.ServicePath), err)
		}
		if err := deps.writeFile(spec.ServicePath, []byte(spec.FileContent), 0o644); err != nil {
			return fmt.Errorf("write service definition %s: %w", spec.ServicePath, err)
		}
	}

	for _, cmdSpec := range spec.Commands {
		if err := deps.runCommand(ctx, cmdSpec); err != nil && !cmdSpec.IgnoreFailure {
			return err
		}
	}

	if spec.ServicePath != "" {
		fmt.Fprintf(out, "Installed %s service %s (%s)\n", spec.TargetOS, spec.ServiceName, spec.ServicePath)
	} else {
		fmt.Fprintf(out, "Installed %s service %s\n", spec.TargetOS, spec.ServiceName)
	}
	return nil
}

func runNodeUninstallWithDeps(ctx context.Context, opts InstallOptions, out io.Writer, deps installDeps) error {
	spec, err := BuildUninstallSpec(opts)
	if err != nil {
		return err
	}

	if opts.DryRun {
		writeServicePreview(out, "uninstall", spec)
		return nil
	}

	for _, cmdSpec := range spec.Commands {
		if err := deps.runCommand(ctx, cmdSpec); err != nil && !cmdSpec.IgnoreFailure {
			return err
		}
	}
	if spec.ServicePath != "" {
		if err := deps.removeFile(spec.ServicePath); err != nil {
			return fmt.Errorf("remove service definition %s: %w", spec.ServicePath, err)
		}
	}

	if spec.ServicePath != "" {
		fmt.Fprintf(out, "Uninstalled %s service %s (%s)\n", spec.TargetOS, spec.ServiceName, spec.ServicePath)
	} else {
		fmt.Fprintf(out, "Uninstalled %s service %s\n", spec.TargetOS, spec.ServiceName)
	}
	return nil
}

// BuildInstallSpec renders the OS-specific user-service definition and install commands.
func BuildInstallSpec(opts InstallOptions) (ServiceSpec, error) {
	targetOS, err := normalizeTargetOS(opts.TargetOS)
	if err != nil {
		return ServiceSpec{}, err
	}

	homeDir, err := resolveInstallHomeDir(opts.HomeDir)
	if err != nil {
		return ServiceSpec{}, err
	}
	exePath, err := resolveExecutablePath(opts.ExePath)
	if err != nil {
		return ServiceSpec{}, err
	}
	cfgPath, err := resolveServiceConfigPath(opts.ConfigPath, homeDir, targetOS)
	if err != nil {
		return ServiceSpec{}, err
	}
	uid := resolveInstallUID(opts.UID)

	switch targetOS {
	case "darwin":
		plistPath := joinOSPath(targetOS, homeDir, "Library", "LaunchAgents", darwinLaunchdLabel+".plist")
		logDir := joinOSPath(targetOS, homeDir, "Library", "Logs", "agent-fleet")
		stdoutLog := joinOSPath(targetOS, logDir, "stdout.log")
		stderrLog := joinOSPath(targetOS, logDir, "stderr.log")
		pathEnv := joinOSPath(targetOS, homeDir, ".local", "bin") + ":" + darwinDefaultPathEnv
		content, err := renderDarwinPlist(exePath, cfgPath, stdoutLog, stderrLog, pathEnv)
		if err != nil {
			return ServiceSpec{}, err
		}
		domainTarget := "gui/" + uid
		return ServiceSpec{
			TargetOS:    targetOS,
			ServiceName: darwinLaunchdLabel,
			ServicePath: plistPath,
			LogDir:      logDir,
			FileContent: content,
			Commands: []ServiceCommandSpec{
				{Binary: "launchctl", Args: []string{"bootout", domainTarget, plistPath}, IgnoreFailure: true},
				{Binary: "launchctl", Args: []string{"bootstrap", domainTarget, plistPath}},
			},
		}, nil

	case "linux":
		unitPath := joinOSPath(targetOS, homeDir, ".config", "systemd", "user", linuxSystemdUnitName)
		content, err := renderLinuxSystemdUnit(exePath, cfgPath)
		if err != nil {
			return ServiceSpec{}, err
		}
		return ServiceSpec{
			TargetOS:    targetOS,
			ServiceName: linuxSystemdUnitName,
			ServicePath: unitPath,
			FileContent: content,
			Commands: []ServiceCommandSpec{
				{Binary: "systemctl", Args: []string{"--user", "daemon-reload"}},
				{Binary: "systemctl", Args: []string{"--user", "enable", "--now", linuxSystemdUnitName}},
			},
		}, nil

	case "windows":
		servicePath := joinOSPath(targetOS, homeDir, ".local", "share", "agent-fleet", windowsLauncherName)
		logDir := joinOSPath(targetOS, homeDir, ".local", "share", "agent-fleet", "logs")
		logPath := joinOSPath(targetOS, logDir, "daemon.log")
		launcherContent, err := renderWindowsLauncherVBS(exePath, cfgPath, logPath)
		if err != nil {
			return ServiceSpec{}, err
		}
		psScript, err := buildWindowsInstallTaskScript(servicePath)
		if err != nil {
			return ServiceSpec{}, err
		}
		return ServiceSpec{
			TargetOS:    targetOS,
			ServiceName: windowsTaskName,
			ServicePath: servicePath,
			LogDir:      logDir,
			FileContent: launcherContent,
			Commands: []ServiceCommandSpec{
				{
					Binary: "powershell",
					Args: []string{
						"-NoProfile",
						"-NonInteractive",
						"-Command",
						psScript,
					},
				},
			},
		}, nil

	default:
		return ServiceSpec{}, fmt.Errorf("unsupported target OS %q (expected darwin, linux, or windows)", opts.TargetOS)
	}
}

// BuildUninstallSpec constructs the OS-specific user-service removal commands.
func BuildUninstallSpec(opts InstallOptions) (ServiceSpec, error) {
	targetOS, err := normalizeTargetOS(opts.TargetOS)
	if err != nil {
		return ServiceSpec{}, err
	}

	homeDir, err := resolveInstallHomeDir(opts.HomeDir)
	if err != nil {
		return ServiceSpec{}, err
	}
	uid := resolveInstallUID(opts.UID)

	switch targetOS {
	case "darwin":
		plistPath := joinOSPath(targetOS, homeDir, "Library", "LaunchAgents", darwinLaunchdLabel+".plist")
		return ServiceSpec{
			TargetOS:    targetOS,
			ServiceName: darwinLaunchdLabel,
			ServicePath: plistPath,
			Commands: []ServiceCommandSpec{
				{Binary: "launchctl", Args: []string{"bootout", "gui/" + uid, plistPath}, IgnoreFailure: true},
			},
		}, nil

	case "linux":
		unitPath := joinOSPath(targetOS, homeDir, ".config", "systemd", "user", linuxSystemdUnitName)
		return ServiceSpec{
			TargetOS:    targetOS,
			ServiceName: linuxSystemdUnitName,
			ServicePath: unitPath,
			Commands: []ServiceCommandSpec{
				{Binary: "systemctl", Args: []string{"--user", "disable", "--now", linuxSystemdUnitName}, IgnoreFailure: true},
				{Binary: "systemctl", Args: []string{"--user", "daemon-reload"}, IgnoreFailure: true},
			},
		}, nil

	case "windows":
		servicePath := joinOSPath(targetOS, homeDir, ".local", "share", "agent-fleet", windowsLauncherName)
		return ServiceSpec{
			TargetOS:    targetOS,
			ServiceName: windowsTaskName,
			ServicePath: servicePath,
			Commands: []ServiceCommandSpec{
				{
					Binary: "powershell",
					Args: []string{
						"-NoProfile",
						"-NonInteractive",
						"-Command",
						buildWindowsUninstallTaskScript(),
					},
				},
			},
		}, nil

	default:
		return ServiceSpec{}, fmt.Errorf("unsupported target OS %q (expected darwin, linux, or windows)", opts.TargetOS)
	}
}

func normalizeTargetOS(raw string) (string, error) {
	osName := strings.ToLower(strings.TrimSpace(raw))
	if osName == "" {
		osName = runtime.GOOS
	}
	switch osName {
	case "darwin", "linux", "windows":
		return osName, nil
	default:
		return "", fmt.Errorf("unsupported target OS %q (expected darwin, linux, or windows)", raw)
	}
}

func resolveInstallHomeDir(override string) (string, error) {
	if trimmed := strings.TrimSpace(override); trimmed != "" {
		return trimmed, nil
	}
	home, err := os.UserHomeDir()
	if err != nil || strings.TrimSpace(home) == "" {
		return "", fmt.Errorf("resolve user home directory: %w", err)
	}
	return home, nil
}

func resolveExecutablePath(override string) (string, error) {
	if trimmed := strings.TrimSpace(override); trimmed != "" {
		return trimmed, nil
	}
	exe, err := os.Executable()
	if err != nil {
		return "", fmt.Errorf("resolve agf executable path: %w", err)
	}
	if resolved, err := filepath.EvalSymlinks(exe); err == nil && strings.TrimSpace(resolved) != "" {
		exe = resolved
	}
	return exe, nil
}

func resolveServiceConfigPath(rawCfg, homeDir, targetOS string) (string, error) {
	trimmed := strings.TrimSpace(rawCfg)
	if trimmed == "" {
		return joinOSPath(targetOS, homeDir, ".config", "agent-fleet", "node.yaml"), nil
	}
	if trimmed == "~" {
		return homeDir, nil
	}
	if strings.HasPrefix(trimmed, "~/") || strings.HasPrefix(trimmed, `~\`) {
		return joinOSPath(targetOS, homeDir, trimmed[2:]), nil
	}
	if filepath.IsAbs(trimmed) || strings.HasPrefix(trimmed, "/") || (len(trimmed) >= 3 && trimmed[1] == ':' && (trimmed[2] == '\\' || trimmed[2] == '/')) {
		return trimmed, nil
	}
	abs, err := filepath.Abs(trimmed)
	if err != nil {
		return "", fmt.Errorf("resolve config path %q: %w", rawCfg, err)
	}
	return abs, nil
}

func resolveInstallUID(override string) string {
	if trimmed := strings.TrimSpace(override); trimmed != "" {
		return trimmed
	}
	uid := os.Getuid()
	if uid < 0 {
		uid = 0
	}
	return strconv.Itoa(uid)
}

func joinOSPath(targetOS string, parts ...string) string {
	if targetOS == "windows" {
		cleaned := make([]string, 0, len(parts))
		for _, p := range parts {
			if p != "" {
				cleaned = append(cleaned, strings.ReplaceAll(p, "/", `\`))
			}
		}
		if len(cleaned) == 0 {
			return ""
		}
		out := strings.TrimRight(cleaned[0], `\`)
		for _, p := range cleaned[1:] {
			p = strings.Trim(p, `\`)
			if p != "" {
				out += `\` + p
			}
		}
		return out
	}

	cleaned := make([]string, 0, len(parts))
	for _, p := range parts {
		if p != "" {
			cleaned = append(cleaned, strings.ReplaceAll(p, `\`, "/"))
		}
	}
	return path.Join(cleaned...)
}

func renderDarwinPlist(exePath, cfgPath, stdoutLog, stderrLog, pathEnv string) (string, error) {
	if strings.ContainsAny(exePath, "\r\n\x00") || strings.ContainsAny(cfgPath, "\r\n\x00") {
		return "", fmt.Errorf("executable and config paths must not contain control characters")
	}
	if strings.TrimSpace(pathEnv) == "" {
		pathEnv = darwinDefaultPathEnv
	}
	var b strings.Builder
	b.WriteString(`<?xml version="1.0" encoding="UTF-8"?>` + "\n")
	b.WriteString(`<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">` + "\n")
	b.WriteString(`<plist version="1.0">` + "\n")
	b.WriteString(`<dict>` + "\n")
	b.WriteString("\t<key>Label</key>\n")
	b.WriteString("\t<string>" + xmlEscape(darwinLaunchdLabel) + "</string>\n")
	b.WriteString("\t<key>ProgramArguments</key>\n")
	b.WriteString("\t<array>\n")
	b.WriteString("\t\t<string>" + xmlEscape(exePath) + "</string>\n")
	b.WriteString("\t\t<string>daemon</string>\n")
	b.WriteString("\t\t<string>--config</string>\n")
	b.WriteString("\t\t<string>" + xmlEscape(cfgPath) + "</string>\n")
	b.WriteString("\t</array>\n")
	b.WriteString("\t<key>EnvironmentVariables</key>\n")
	b.WriteString("\t<dict>\n")
	b.WriteString("\t\t<key>PATH</key>\n")
	b.WriteString("\t\t<string>" + xmlEscape(pathEnv) + "</string>\n")
	b.WriteString("\t</dict>\n")
	b.WriteString("\t<key>RunAtLoad</key>\n")
	b.WriteString("\t<true/>\n")
	b.WriteString("\t<key>KeepAlive</key>\n")
	b.WriteString("\t<true/>\n")
	b.WriteString("\t<key>StandardOutPath</key>\n")
	b.WriteString("\t<string>" + xmlEscape(stdoutLog) + "</string>\n")
	b.WriteString("\t<key>StandardErrorPath</key>\n")
	b.WriteString("\t<string>" + xmlEscape(stderrLog) + "</string>\n")
	b.WriteString(`</dict>` + "\n")
	b.WriteString(`</plist>` + "\n")
	return b.String(), nil
}

func renderLinuxSystemdUnit(exePath, cfgPath string) (string, error) {
	if strings.ContainsAny(exePath, "\r\n\x00") || strings.ContainsAny(cfgPath, "\r\n\x00") {
		return "", fmt.Errorf("executable and config paths must not contain control characters")
	}
	execStart := fmt.Sprintf("%s daemon --config %s", escapeSystemdArg(exePath), escapeSystemdArg(cfgPath))
	var b strings.Builder
	b.WriteString("[Unit]\n")
	b.WriteString("Description=AgentFleet Node Daemon\n")
	b.WriteString("After=network-online.target\n")
	b.WriteString("Wants=network-online.target\n\n")
	b.WriteString("[Service]\n")
	b.WriteString("Type=simple\n")
	b.WriteString("ExecStart=" + execStart + "\n")
	b.WriteString("Restart=always\n")
	b.WriteString("RestartSec=5\n\n")
	b.WriteString("[Install]\n")
	b.WriteString("WantedBy=default.target\n")
	return b.String(), nil
}

func escapePowerShellSingleQuoted(s string) string {
	return strings.ReplaceAll(s, "'", "''")
}

func renderWindowsLauncherVBS(exePath, cfgPath, logPath string) (string, error) {
	if strings.ContainsAny(exePath, "\r\n\x00\"") || strings.ContainsAny(cfgPath, "\r\n\x00\"") || strings.ContainsAny(logPath, "\r\n\x00\"") {
		return "", fmt.Errorf("executable, config, and log paths must not contain quotes or control characters")
	}
	flagPath := updater.WindowsUpgradeFlagPath(exePath)
	if strings.ContainsAny(flagPath, "\r\n\x00\"") {
		return "", fmt.Errorf("upgrade flag path must not contain quotes or control characters")
	}
	rawCmd := fmt.Sprintf("\"%s\" daemon --config \"%s\" --log-file \"%s\"", exePath, cfgPath, logPath)
	var b strings.Builder
	b.WriteString("Option Explicit\n")
	b.WriteString("Dim shell, fso, cmd, flagPath, rc, waited\n")
	b.WriteString("Set shell = CreateObject(\"WScript.Shell\")\n")
	b.WriteString("Set fso = CreateObject(\"Scripting.FileSystemObject\")\n")
	b.WriteString(fmt.Sprintf("shell.Environment(\"Process\")(%q) = \"1\"\n", updater.WindowsSupervisedEnv))
	b.WriteString("cmd = " + vbsStringExpr(rawCmd) + "\n")
	b.WriteString("flagPath = " + vbsStringExpr(flagPath) + "\n")
	b.WriteString("Do\n")
	b.WriteString("    rc = shell.Run(cmd, 0, True)\n")
	b.WriteString(fmt.Sprintf("    If rc <> %d Then Exit Do\n", updater.WindowsSupervisedUpgradeExitCode))
	b.WriteString("    waited = 0\n")
	b.WriteString("    Do While fso.FileExists(flagPath) And waited < 30000\n")
	b.WriteString("        WScript.Sleep 200\n")
	b.WriteString("        waited = waited + 200\n")
	b.WriteString("    Loop\n")
	b.WriteString("Loop\n")
	b.WriteString("WScript.Quit rc\n")
	return b.String(), nil
}

func vbsStringExpr(s string) string {
	if s == "" {
		return `""`
	}
	var parts []string
	var asciiBuf strings.Builder
	flushASCII := func() {
		if asciiBuf.Len() == 0 {
			return
		}
		parts = append(parts, `"`+asciiBuf.String()+`"`)
		asciiBuf.Reset()
	}
	for _, r := range s {
		if r >= 32 && r <= 126 {
			if r == '"' {
				asciiBuf.WriteString(`""`)
			} else {
				asciiBuf.WriteRune(r)
			}
			continue
		}
		flushASCII()
		if r > 0xFFFF {
			r1, r2 := utf16.EncodeRune(r)
			parts = append(parts, fmt.Sprintf("ChrW(%d)", r1), fmt.Sprintf("ChrW(%d)", r2))
		} else {
			parts = append(parts, fmt.Sprintf("ChrW(%d)", r))
		}
	}
	flushASCII()
	return strings.Join(parts, " & ")
}

func buildWindowsInstallTaskScript(vbsPath string) (string, error) {
	if strings.TrimSpace(vbsPath) == "" || strings.ContainsAny(vbsPath, "\r\n\x00\"") {
		return "", fmt.Errorf("windows launcher path must not be empty or contain quotes or control characters")
	}
	return fmt.Sprintf(
		`$wscript = Join-Path $env:SystemRoot 'System32\wscript.exe'; $action = New-ScheduledTaskAction -Execute $wscript -Argument '//B //Nologo "%s"'; $trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME; $principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited; $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew; Register-ScheduledTask -TaskName '%s' -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Force | Out-Null`,
		escapePowerShellSingleQuoted(vbsPath),
		escapePowerShellSingleQuoted(windowsTaskName),
	), nil
}

func buildWindowsUninstallTaskScript() string {
	taskName := escapePowerShellSingleQuoted(windowsTaskName)
	return fmt.Sprintf(
		`Stop-ScheduledTask -TaskName '%s' -ErrorAction SilentlyContinue; Unregister-ScheduledTask -TaskName '%s' -Confirm:$false`,
		taskName,
		taskName,
	)
}

func xmlEscape(s string) string {
	var buf bytes.Buffer
	_ = xml.EscapeText(&buf, []byte(s))
	return buf.String()
}

func escapeSystemdArg(s string) string {
	needsQuoting := s == "" || strings.ContainsAny(s, " \t\"'\\$%")
	if !needsQuoting {
		return s
	}
	r := strings.NewReplacer(
		`\`, `\\`,
		`"`, `\"`,
		`%`, `%%`,
		`$`, `$$`,
	)
	return `"` + r.Replace(s) + `"`
}

func formatCLIToken(s string) string {
	if s != "" && !strings.ContainsAny(s, " \t\"\\") {
		return s
	}
	escaped := strings.ReplaceAll(s, `"`, `\"`)
	return `"` + escaped + `"`
}

func writeServicePreview(out io.Writer, action string, spec ServiceSpec) {
	fmt.Fprintf(out, "Dry-run (%s, os=%s, service=%s):\n", action, spec.TargetOS, spec.ServiceName)
	if spec.ServicePath != "" {
		fmt.Fprintf(out, "Path: %s\n", spec.ServicePath)
	}
	if spec.LogDir != "" {
		fmt.Fprintf(out, "LogDir: %s\n", spec.LogDir)
	}
	if spec.FileContent != "" {
		fmt.Fprintf(out, "---\n%s---\n", strings.TrimRight(spec.FileContent, "\n")+"\n")
	}
	if len(spec.Commands) > 0 {
		fmt.Fprintln(out, "Commands:")
		for _, c := range spec.Commands {
			suffix := ""
			if c.IgnoreFailure {
				suffix = " (ignore error if absent)"
			}
			fmt.Fprintf(out, "  %s%s\n", c.String(), suffix)
		}
	}
}
