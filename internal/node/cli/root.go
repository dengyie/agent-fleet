package cli

import (
	"encoding/json"
	"fmt"
	"io"
	"log/slog"
	"os"
	"os/signal"
	"path/filepath"
	"strings"
	"syscall"
	"time"

	"github.com/dengyie/agent-fleet/internal/node/agents"
	"github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/node/daemon"
	"github.com/dengyie/agent-fleet/internal/node/updater"
	"github.com/spf13/cobra"
)

// BuildInfo captures version metadata injected at link time.
type BuildInfo struct {
	Version   string
	Commit    string
	BuildDate string
}

// Execute runs the root agf CLI command.
func Execute(info BuildInfo) error {
	restoreConsole := initCLIConsole()
	defer restoreConsole()
	return newRootCmd(info).Execute()
}

func newRootCmd(info BuildInfo) *cobra.Command {
	var cfgPath string
	var authPath string
	var proxyMode string

	rootCmd := &cobra.Command{
		Use:           "agf",
		Short:         "Agent Fleet unified node daemon and CLI",
		SilenceUsage:  true,
		SilenceErrors: true,
		Args:          cobra.NoArgs,
		RunE: func(cmd *cobra.Command, args []string) error {
			if len(args) == 0 && isInteractiveTTY(os.Stdin, os.Stdout) {
				return runInteractiveMenu(cmd, os.Stdin, os.Stdout, cfgPath, authPath, proxyMode, info)
			}
			return cmd.Help()
		},
	}

	rootCmd.PersistentFlags().StringVar(&cfgPath, "config", config.DefaultConfigPath(), "path to node.yaml")
	rootCmd.PersistentFlags().StringVar(&authPath, "auth-file", DefaultAuthPath(), "path to cli-auth.json")
	rootCmd.PersistentFlags().StringVar(&proxyMode, "proxy-mode", "", "override proxy mode (auto|direct|system)")

	rootCmd.AddCommand(
		newDaemonCmd(&cfgPath, &proxyMode, info.Version),
		newHeartbeatCmd(&cfgPath, &proxyMode, info.Version),
		newLoginCmd(&cfgPath, &authPath, &proxyMode),
		newLogoutCmd(&authPath, &proxyMode),
		newWhoamiCmd(&cfgPath, &authPath, &proxyMode),
		newStatusCmd(&cfgPath, &authPath, &proxyMode),
		newNodeCmd(&cfgPath),
		newDoctorCmd(&cfgPath),
		newAgyCmd(),
		newClaudeCmd(),
		newCodexCmd(),
		newZCodeCmd(),
		newHermesCmd(),
		newUpgradeCmd(&cfgPath, &proxyMode, info.Version),
		newVersionCmd(info),
		newAgyBrowserHelperCmd(),
		newUpgradeHelperCmd(),
	)

	return rootCmd
}

// newUpgradeHelperCmd is launched by the Windows updater as a detached copy
// of agf. It waits for the parent process, swaps the staged binary, and starts
// the replacement before exiting.
func newUpgradeHelperCmd() *cobra.Command {
	return &cobra.Command{
		Use:                "__upgrade-helper",
		Hidden:             true,
		DisableFlagParsing: true,
		SilenceUsage:       true,
		SilenceErrors:      true,
		RunE: func(_ *cobra.Command, args []string) error {
			return updater.RunUpgradeHelper(args)
		},
	}
}

// newAgyBrowserHelperCmd is invoked via BROWSER="<agf> __agy-browser-helper %s" to suppress
// surprise host browser popups during `agy acp` and report the URL cleanly on stderr (t3code pattern).
func newAgyBrowserHelperCmd() *cobra.Command {
	return &cobra.Command{
		Use:                "__agy-browser-helper [url]",
		Hidden:             true,
		DisableFlagParsing: true,
		SilenceUsage:       true,
		SilenceErrors:      true,
		RunE: func(_ *cobra.Command, args []string) error {
			target := ""
			if len(args) > 0 {
				target = args[0]
			}
			encoded, err := json.Marshal(target)
			if err != nil {
				return nil
			}
			_, _ = fmt.Fprintf(os.Stderr, "%s%s\n", agents.AntigravityAuthBrowserMarker, string(encoded))
			return nil
		},
	}
}

const daemonLogMaxBytes int64 = 10 << 20

func newDaemonCmd(cfgPath, proxyMode *string, version string) *cobra.Command {
	var logFile string
	cmd := &cobra.Command{
		Use:   "daemon",
		Short: "Run the persistent outbound node daemon",
		RunE: func(cmd *cobra.Command, _ []string) error {
			if strings.TrimSpace(logFile) != "" {
				f, err := openDaemonLogFile(logFile)
				if err != nil {
					return err
				}
				defer f.Close()
				prevLogger := slog.Default()
				defer slog.SetDefault(prevLogger)
				slog.SetDefault(slog.New(slog.NewTextHandler(io.MultiWriter(os.Stderr, f), nil)))
			}
			releaseLock, err := acquireDaemonInstanceLock(*cfgPath)
			if err != nil {
				return err
			}
			defer releaseLock()
			cfg, err := loadConfigWithProxy(*cfgPath, *proxyMode)
			if err != nil {
				return err
			}
			d, err := daemon.New(cfg, version)
			if err != nil {
				return err
			}
			d.SetConfigPath(*cfgPath)
			ctx, stop := signal.NotifyContext(cmd.Context(), os.Interrupt, syscall.SIGTERM)
			defer stop()
			return d.Run(ctx)
		},
	}
	cmd.Flags().StringVar(&logFile, "log-file", "", "path to daemon log file (rotates at 10 MiB)")
	return cmd
}

func openDaemonLogFile(rawPath string) (*os.File, error) {
	logPath := filepath.Clean(strings.TrimSpace(rawPath))
	if logPath == "" || logPath == "." {
		return nil, fmt.Errorf("log file path must not be empty")
	}
	if err := os.MkdirAll(filepath.Dir(logPath), 0o755); err != nil {
		return nil, fmt.Errorf("create daemon log directory %s: %w", filepath.Dir(logPath), err)
	}
	if info, err := os.Stat(logPath); err == nil && info.Size() > daemonLogMaxBytes {
		backupPath := logPath + ".1"
		_ = os.Remove(backupPath)
		if err := os.Rename(logPath, backupPath); err != nil {
			return nil, fmt.Errorf("rotate daemon log %s: %w", logPath, err)
		}
	}
	f, err := os.OpenFile(logPath, os.O_CREATE|os.O_WRONLY|os.O_APPEND, 0o644)
	if err != nil {
		return nil, fmt.Errorf("open daemon log file %s: %w", logPath, err)
	}
	return f, nil
}

func newHeartbeatCmd(cfgPath, proxyMode *string, version string) *cobra.Command {
	var once bool
	cmd := &cobra.Command{
		Use:   "heartbeat",
		Short: "Send signed node telemetry heartbeats to the Hub",
		RunE: func(cmd *cobra.Command, _ []string) error {
			cfg, err := loadConfigWithProxy(*cfgPath, *proxyMode)
			if err != nil {
				return err
			}
			d, err := daemon.New(cfg, version)
			if err != nil {
				return err
			}
			d.SetConfigPath(*cfgPath)
			ctx, stop := signal.NotifyContext(cmd.Context(), os.Interrupt, syscall.SIGTERM)
			defer stop()

			if once {
				return d.RunOnceHeartbeat(ctx)
			}

			if err := d.RunOnceHeartbeat(ctx); err != nil {
				return err
			}
			ticker := time.NewTicker(30 * time.Second)
			defer ticker.Stop()
			for {
				select {
				case <-ctx.Done():
					return nil
				case <-ticker.C:
					if err := d.RunOnceHeartbeat(ctx); err != nil {
						return err
					}
				}
			}
		},
	}
	cmd.Flags().BoolVar(&once, "once", false, "send a single heartbeat and exit")
	return cmd
}

func newLoginCmd(cfgPath, authPath, proxyMode *string) *cobra.Command {
	var hubURL string
	cmd := &cobra.Command{
		Use:   "login",
		Short: "Authenticate CLI with an Agent Fleet Hub",
		RunE: func(cmd *cobra.Command, _ []string) error {
			resolvedHub := resolveHubURL(hubURL, *cfgPath, *authPath)
			mode := resolveProxyMode(*proxyMode, *cfgPath)
			ctx, stop := signal.NotifyContext(cmd.Context(), os.Interrupt, syscall.SIGTERM)
			defer stop()
			return RunLogin(ctx, resolvedHub, *authPath, mode, cmd.OutOrStdout())
		},
	}
	cmd.Flags().StringVar(&hubURL, "hub", "", "Hub base URL (e.g. https://fleet.example.com)")
	return cmd
}

func newLogoutCmd(authPath, proxyMode *string) *cobra.Command {
	return &cobra.Command{
		Use:   "logout",
		Short: "Revoke the local CLI session",
		RunE: func(cmd *cobra.Command, _ []string) error {
			mode := *proxyMode
			if mode == "" {
				mode = config.ProxyModeAuto
			}
			return RunLogout(cmd.Context(), *authPath, mode, cmd.OutOrStdout())
		},
	}
}

func newWhoamiCmd(cfgPath, authPath, proxyMode *string) *cobra.Command {
	var hubURL string
	cmd := &cobra.Command{
		Use:   "whoami",
		Short: "Show the currently authenticated Hub user",
		RunE: func(cmd *cobra.Command, _ []string) error {
			mode := resolveProxyMode(*proxyMode, *cfgPath)
			return RunWhoami(cmd.Context(), *authPath, hubURL, mode, cmd.OutOrStdout())
		},
	}
	cmd.Flags().StringVar(&hubURL, "hub", "", "override Hub base URL")
	return cmd
}

func newStatusCmd(cfgPath, authPath, proxyMode *string) *cobra.Command {
	return &cobra.Command{
		Use:   "status",
		Short: "Show CLI auth and node configuration status",
		RunE: func(cmd *cobra.Command, _ []string) error {
			mode := resolveProxyMode(*proxyMode, *cfgPath)
			return RunStatus(cmd.Context(), *cfgPath, *authPath, mode, cmd.OutOrStdout())
		},
	}
}

func newNodeCmd(cfgPath *string) *cobra.Command {
	nodeCmd := &cobra.Command{
		Use:   "node",
		Short: "Manage local node enrollment and configuration",
	}

	var hubURL string
	var token string
	var name string
	var rawProjects []string

	initCmd := &cobra.Command{
		Use:   "init",
		Short: "Enroll this machine as a fleet node and write node.yaml",
		RunE: func(cmd *cobra.Command, _ []string) error {
			projects := make([]config.ProjectConfig, 0, len(rawProjects))
			for _, raw := range rawProjects {
				p, err := ParseProjectFlag(raw)
				if err != nil {
					return err
				}
				projects = append(projects, p)
			}
			ctx, stop := signal.NotifyContext(cmd.Context(), os.Interrupt, syscall.SIGTERM)
			defer stop()
			return RunNodeInit(ctx, hubURL, token, name, *cfgPath, projects)
		},
	}
	initCmd.Flags().StringVar(&hubURL, "hub", "", "Hub base URL")
	initCmd.Flags().StringVar(&token, "token", "", "Hub node enrollment token")
	initCmd.Flags().StringVar(&name, "name", "", "Node display name (defaults to hostname)")
	initCmd.Flags().StringArrayVar(&rawProjects, "project", nil, "Allowlisted project in name=path or path form (repeatable)")

	nodeCmd.AddCommand(
		initCmd,
		newNodeInstallCmd(cfgPath),
		newNodeUninstallCmd(),
	)
	return nodeCmd
}

func newDoctorCmd(cfgPath *string) *cobra.Command {
	return &cobra.Command{
		Use:   "doctor",
		Short: "Verify node config, keys, allowlisted projects, engines, and Hub reachability",
		RunE: func(cmd *cobra.Command, _ []string) error {
			return RunDoctor(cmd.Context(), *cfgPath, cmd.OutOrStdout())
		},
	}
}

func newVersionCmd(info BuildInfo) *cobra.Command {
	return &cobra.Command{
		Use:   "version",
		Short: "Print agf version information",
		Run: func(cmd *cobra.Command, _ []string) {
			fmt.Fprintf(cmd.OutOrStdout(), "agf %s (commit=%s build_date=%s)\n", info.Version, info.Commit, info.BuildDate)
		},
	}
}

func loadConfigWithProxy(cfgPath, proxyOverride string) (*config.NodeConfig, error) {
	cfg, err := config.Load(cfgPath)
	if err != nil {
		return nil, err
	}
	if proxyOverride != "" {
		cfg.ProxyMode = proxyOverride
		cfg.ApplyDefaults()
		if err := cfg.Validate(); err != nil {
			return nil, err
		}
	}
	return cfg, nil
}

func resolveHubURL(flagVal, cfgPath, authPath string) string {
	if flagVal != "" {
		return flagVal
	}
	if cfg, err := config.Load(cfgPath); err == nil && cfg.HubURL != "" {
		return cfg.HubURL
	}
	if sess, err := LoadAuth(authPath); err == nil && sess.HubURL != "" {
		return sess.HubURL
	}
	return ""
}

func resolveProxyMode(flagVal, cfgPath string) string {
	if flagVal != "" {
		return flagVal
	}
	if cfg, err := config.Load(cfgPath); err == nil && cfg.ProxyMode != "" {
		return cfg.ProxyMode
	}
	return config.ProxyModeAuto
}
