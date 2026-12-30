package daemon

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"regexp"
	"runtime"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/dengyie/agent-fleet/internal/node/procutil"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

const (
	ghProbeTimeout        = 3 * time.Second
	serviceActionTimeout  = 15 * time.Second
	maxServiceOutputBytes = 4096
)

var (
	serviceNamePattern   = regexp.MustCompile(`^[a-zA-Z0-9][a-zA-Z0-9_@.-]{0,63}$`)
	ghLoggedInLineRe     = regexp.MustCompile(`(?i)\blogged in to\s+(\S+)\s+(?:account|as)\s+([^\s(]+)`)
	ghLoggedInHostOnlyRe = regexp.MustCompile(`(?i)\blogged in to\s+(\S+)`)
	systemdActiveRe      = regexp.MustCompile(`(?im)^\s*Active:\s*([a-zA-Z0-9_-]+)`)
	windowsSCStateRe     = regexp.MustCompile(`(?im)^\s*STATE\s*:\s*\d+\s+([A-Z_]+)`)
	launchctlStateRe     = regexp.MustCompile(`(?im)^\s*state\s*=\s*([^\r\n]+)`)
)

// ServiceActionArgs describes a node host service inspect or restart request.
type ServiceActionArgs struct {
	ServiceName string `json:"service_name"`
	Scope       string `json:"scope,omitempty"`
}

type serviceActionSummary struct {
	ServiceName string `json:"service_name"`
	Action      string `json:"action"`
	State       string `json:"state"`
	Output      string `json:"output"`
}

// ProbeGHAuthStatus checks whether GitHub CLI (`gh`) is installed and authenticated.
// It never prompts interactively and redacts any accidental token strings.
func ProbeGHAuthStatus(ctx context.Context) *protocol.GHAuthStatus {
	checkedAt := time.Now().UTC()

	ghBin := strings.TrimSpace(os.Getenv("AGF_GH_BIN"))
	if ghBin == "" {
		ghBin = "gh"
	}

	resolvedBin, err := exec.LookPath(ghBin)
	if err != nil {
		return &protocol.GHAuthStatus{
			Installed: false,
			LoggedIn:  false,
			CheckedAt: checkedAt,
		}
	}

	if ctx == nil {
		ctx = context.Background()
	}
	probeCtx, cancel := context.WithTimeout(ctx, ghProbeTimeout)
	defer cancel()

	cmd := exec.CommandContext(probeCtx, resolvedBin, "auth", "status")
	procutil.HideConsoleWindow(cmd)
	cmd.Env = append(os.Environ(), "GH_PROMPT_DISABLED=1")

	outBytes, runErr := cmd.CombinedOutput()
	redactedOut := protocol.RedactText(string(outBytes))

	status := parseGHAuthOutput(redactedOut)
	status.Installed = true
	status.CheckedAt = time.Now().UTC()

	if runErr != nil && !status.LoggedIn {
		status.Error = summarizeGHError(probeCtx, runErr, redactedOut)
	}

	return status
}

func parseGHAuthOutput(redactedOut string) *protocol.GHAuthStatus {
	status := &protocol.GHAuthStatus{}
	var firstHost, firstUser string
	var lastHost, lastUser string
	var activeHost, activeUser string

	for _, rawLine := range strings.Split(redactedOut, "\n") {
		line := strings.TrimSpace(rawLine)
		if line == "" {
			continue
		}
		lower := strings.ToLower(line)
		if strings.Contains(lower, "not logged in") {
			continue
		}

		if m := ghLoggedInLineRe.FindStringSubmatch(line); len(m) == 3 {
			lastHost = protocol.RedactText(strings.TrimSpace(m[1]))
			lastUser = protocol.RedactText(strings.TrimSpace(m[2]))
			if firstHost == "" {
				firstHost = lastHost
				firstUser = lastUser
			}
			continue
		}

		if m := ghLoggedInHostOnlyRe.FindStringSubmatch(line); len(m) == 2 {
			lastHost = protocol.RedactText(strings.TrimSpace(m[1]))
			lastUser = ""
			if firstHost == "" {
				firstHost = lastHost
			}
			continue
		}

		if strings.Contains(lower, "active account: true") && lastHost != "" {
			activeHost = lastHost
			activeUser = lastUser
		}
	}

	if activeHost != "" {
		status.LoggedIn = true
		status.Host = activeHost
		status.Username = activeUser
	} else if firstHost != "" {
		status.LoggedIn = true
		status.Host = firstHost
		status.Username = firstUser
	}

	return status
}

func summarizeGHError(ctx context.Context, runErr error, redactedOut string) string {
	if ctx != nil && ctx.Err() != nil {
		return protocol.RedactText(ctx.Err().Error())
	}
	trimmed := strings.TrimSpace(redactedOut)
	if trimmed != "" {
		return capServiceOutput(trimmed, 512)
	}
	if runErr != nil {
		return protocol.RedactText(runErr.Error())
	}
	return ""
}

// InspectService inspects the status of a configured host service without shell interpolation.
func InspectService(ctx context.Context, args ServiceActionArgs) (json.RawMessage, error) {
	return runServiceAction(ctx, runtime.GOOS, "inspect", args)
}

// RestartService restarts (or safely queries on Windows) a configured host service without shell interpolation.
func RestartService(ctx context.Context, args ServiceActionArgs) (json.RawMessage, error) {
	return runServiceAction(ctx, runtime.GOOS, "restart", args)
}

func validateServiceActionArgs(goos string, args ServiceActionArgs) (string, string, error) {
	name := args.ServiceName
	if name == "" {
		return "", "", errors.New("service_name is required")
	}
	if !serviceNamePattern.MatchString(name) || name == "." || name == ".." || strings.Contains(name, "..") {
		return "", "", fmt.Errorf("invalid service_name %q: must match ^[a-zA-Z0-9_@.-]{1,64}$", name)
	}

	scope := strings.ToLower(strings.TrimSpace(args.Scope))
	if scope == "" {
		if goos == "linux" && os.Geteuid() == 0 {
			scope = "system"
		} else {
			scope = "user"
		}
	}
	if scope != "user" && scope != "system" {
		return "", "", fmt.Errorf("invalid scope %q: must be \"user\" or \"system\"", args.Scope)
	}

	return name, scope, nil
}

func buildServiceCommand(goos, action, serviceName, scope string) (binName, envOverrideVar string, cmdArgs, extraEnv []string, err error) {
	switch goos {
	case "linux":
		subcmd := "status"
		if action == "restart" {
			subcmd = "restart"
		}
		if scope == "user" {
			cmdArgs = []string{"--user", subcmd, serviceName}
		} else {
			cmdArgs = []string{subcmd, serviceName}
		}
		return "systemctl", "AGF_SYSTEMCTL_BIN", cmdArgs, []string{"SYSTEMD_PAGER="}, nil
	case "darwin":
		target := fmt.Sprintf("gui/%d/%s", os.Getuid(), serviceName)
		if scope == "system" {
			target = "system/" + serviceName
		}
		if action == "restart" {
			cmdArgs = []string{"kickstart", "-k", target}
		} else {
			cmdArgs = []string{"print", target}
		}
		return "launchctl", "AGF_LAUNCHCTL_BIN", cmdArgs, nil, nil
	case "windows":
		// Windows `sc.exe` has no atomic restart subcommand; run `sc query` as a safe status check.
		return "sc", "AGF_SC_BIN", []string{"query", serviceName}, nil, nil
	default:
		return "", "", nil, nil, fmt.Errorf("unsupported operating system %q for service actions", goos)
	}
}

func runServiceAction(ctx context.Context, goos, action string, args ServiceActionArgs) (json.RawMessage, error) {
	serviceName, scope, err := validateServiceActionArgs(goos, args)
	if err != nil {
		return nil, err
	}

	binName, envOverrideVar, cmdArgs, extraEnv, err := buildServiceCommand(goos, action, serviceName, scope)
	if err != nil {
		return nil, err
	}

	binCandidate := strings.TrimSpace(os.Getenv(envOverrideVar))
	if binCandidate == "" {
		binCandidate = binName
	}
	resolvedBin, err := exec.LookPath(binCandidate)
	if err != nil {
		return nil, fmt.Errorf("service tool %q not available: %w", binCandidate, err)
	}

	if ctx == nil {
		ctx = context.Background()
	}
	actionCtx, cancel := context.WithTimeout(ctx, serviceActionTimeout)
	defer cancel()

	cmd := exec.CommandContext(actionCtx, resolvedBin, cmdArgs...)
	procutil.HideConsoleWindow(cmd)
	if len(extraEnv) > 0 {
		cmd.Env = append(os.Environ(), extraEnv...)
	}

	outBytes, runErr := cmd.CombinedOutput()
	redacted := protocol.RedactText(strings.TrimSpace(string(outBytes)))
	capped := capServiceOutput(redacted, maxServiceOutputBytes)

	if actionCtx.Err() != nil {
		return nil, fmt.Errorf("service %s %s failed: %w", serviceName, action, actionCtx.Err())
	}

	if runErr != nil && !isAcceptableServiceExit(goos, action, runErr) {
		if capped != "" {
			return nil, fmt.Errorf("service %s %s failed: %w: %s", serviceName, action, runErr, capped)
		}
		return nil, fmt.Errorf("service %s %s failed: %w", serviceName, action, runErr)
	}

	summary := serviceActionSummary{
		ServiceName: serviceName,
		Action:      action,
		State:       parseServiceState(goos, action, redacted, runErr),
		Output:      capped,
	}
	raw, err := json.Marshal(summary)
	if err != nil {
		return nil, fmt.Errorf("marshal service summary: %w", err)
	}
	return raw, nil
}

func isAcceptableServiceExit(goos, action string, runErr error) bool {
	if goos == "linux" && action == "inspect" {
		var exitErr *exec.ExitError
		// `systemctl status` exits with code 3 when a unit is inactive/stopped.
		if errors.As(runErr, &exitErr) && exitErr.ExitCode() == 3 {
			return true
		}
	}
	return false
}

func parseServiceState(goos, action, output string, runErr error) string {
	switch goos {
	case "linux":
		if m := systemdActiveRe.FindStringSubmatch(output); len(m) == 2 {
			return strings.ToLower(strings.TrimSpace(m[1]))
		}
	case "darwin":
		if m := launchctlStateRe.FindStringSubmatch(output); len(m) == 2 {
			return strings.ToLower(strings.TrimSpace(m[1]))
		}
	case "windows":
		if m := windowsSCStateRe.FindStringSubmatch(output); len(m) == 2 {
			return strings.ToLower(strings.TrimSpace(m[1]))
		}
	}

	if runErr == nil {
		if action == "restart" {
			return "restarted"
		}
		return "ok"
	}
	return "unknown"
}

func capServiceOutput(input string, maxBytes int) string {
	if maxBytes <= 0 || len(input) <= maxBytes {
		return input
	}
	cut := maxBytes
	for cut > 0 && !utf8.RuneStart(input[cut]) {
		cut--
	}
	return strings.TrimSpace(input[:cut]) + "\n...[truncated]"
}
