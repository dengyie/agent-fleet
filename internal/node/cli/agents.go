package cli

import (
	"context"
	"crypto/ed25519"
	"errors"
	"fmt"
	"io"
	"os"
	"os/signal"
	"strings"
	"syscall"
	"time"

	"github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/node/daemon"
	"github.com/dengyie/agent-fleet/internal/node/updater"
	"github.com/dengyie/agent-fleet/internal/protocol"
	"github.com/spf13/cobra"
)

func newClaudeCmd() *cobra.Command {
	return newPassthroughAgentCmd(
		"claude [args...]",
		"Launch native Claude Code CLI directly",
		"AGF_CLAUDE_BIN",
		"claude",
	)
}

func newCodexCmd() *cobra.Command {
	return newPassthroughAgentCmd(
		"codex [args...]",
		"Launch native Codex CLI directly",
		"AGF_CODEX_BIN",
		"codex",
	)
}

func newZCodeCmd() *cobra.Command {
	return newPassthroughAgentCmd(
		"zcode [args...]",
		"Launch native ZCode CLI directly",
		"AGF_ZCODE_BIN",
		"zcode",
	)
}

func newHermesCmd() *cobra.Command {
	return newPassthroughAgentCmd(
		"hermes [args...]",
		"Launch native Hermes CLI directly",
		"AGF_HERMES_BIN",
		"hermes",
	)
}

func newPassthroughAgentCmd(use, short, envVar, defaultBin string) *cobra.Command {
	return &cobra.Command{
		Use:                use,
		Short:              short,
		DisableFlagParsing: true,
		RunE: func(cmd *cobra.Command, args []string) error {
			bin := resolveEnvBinary(envVar, defaultBin)
			return runInteractiveCommand(cmd.Context(), bin, args, nil, cmd.InOrStdin(), cmd.OutOrStdout(), cmd.ErrOrStderr())
		},
	}
}

func newUpgradeCmd(cfgPath, proxyMode *string, currentVersion string) *cobra.Command {
	var hubURL string
	var checkOnly bool
	var target string
	var pubKey string

	cmd := &cobra.Command{
		Use:   "upgrade",
		Short: "Check for or install a signed agf binary update from the Hub",
		RunE: func(cmd *cobra.Command, _ []string) error {
			ctx, stop := signal.NotifyContext(cmd.Context(), os.Interrupt, syscall.SIGTERM)
			defer stop()
			return runUpgrade(
				ctx,
				*cfgPath,
				DefaultAuthPath(),
				*proxyMode,
				hubURL,
				pubKey,
				target,
				currentVersion,
				checkOnly,
				cmd.OutOrStdout(),
			)
		},
	}

	cmd.Flags().StringVar(&hubURL, "hub", "", "Hub base URL (defaults to hub_url in node.yaml)")
	cmd.Flags().BoolVar(&checkOnly, "check", false, "check for an update without downloading or replacing binary")
	cmd.Flags().StringVar(&target, "target", "", "override release target (defaults to current os-arch)")
	cmd.Flags().StringVar(&pubKey, "pub-key", "", "override base64 Hub Ed25519 public key")
	return cmd
}

func runUpgrade(
	ctx context.Context,
	cfgPath string,
	authPath string,
	proxyModeFlag string,
	hubURLFlag string,
	pubKeyFlag string,
	target string,
	currentVersion string,
	checkOnly bool,
	out io.Writer,
) error {
	hubURL, hubPub, err := resolveUpgradeTarget(cfgPath, authPath, hubURLFlag, pubKeyFlag)
	if err != nil {
		return err
	}

	mode := resolveProxyMode(proxyModeFlag, cfgPath)
	tr := daemon.NewTransport(mode)
	httpClient := tr.HTTPClient()
	if strings.TrimSpace(target) == "" {
		target = updater.DefaultTarget()
	}

	if checkOnly {
		hasUpdate, manifest, err := updater.Check(ctx, httpClient, hubURL, hubPub, target, currentVersion)
		if err != nil {
			return err
		}
		if hasUpdate {
			fmt.Fprintf(out, "Update available: %s -> %s (target=%s sha256=%s)\n", currentVersion, manifest.Version, manifest.Target, manifest.SHA256)
		} else {
			fmt.Fprintf(out, "Already up to date (%s)\n", manifest.Version)
		}
		return nil
	}

	exePath, err := os.Executable()
	if err != nil {
		return fmt.Errorf("resolve executable path: %w", err)
	}
	updated, manifest, err := updater.ApplyTarget(ctx, tr.DownloadHTTPClient(5*time.Minute), hubURL, hubPub, target, currentVersion, exePath)
	if err != nil {
		return err
	}
	if !updated {
		fmt.Fprintf(out, "Already up to date (%s)\n", manifest.Version)
		return nil
	}
	fmt.Fprintf(out, "Upgraded agf to %s (target=%s sha256=%s)\n", manifest.Version, manifest.Target, manifest.SHA256)
	return nil
}

func resolveUpgradeTarget(cfgPath, authPath, hubURLFlag, pubKeyFlag string) (string, ed25519.PublicKey, error) {
	var cfg *config.NodeConfig
	if loaded, err := config.Load(cfgPath); err == nil {
		cfg = loaded
	}

	hubURL := strings.TrimRight(strings.TrimSpace(hubURLFlag), "/")
	if hubURL == "" && cfg != nil {
		hubURL = cfg.HubURL
	}
	if hubURL == "" {
		if sess, err := LoadAuth(authPath); err == nil && sess.HubURL != "" {
			hubURL = sess.HubURL
		}
	}
	if hubURL == "" {
		return "", nil, errors.New("hub URL is required (use --hub or configure hub_url in node.yaml)")
	}

	pubKeyStr := strings.TrimSpace(pubKeyFlag)
	if pubKeyStr == "" && cfg != nil {
		pubKeyStr = strings.TrimSpace(cfg.HubPublicKey)
	}
	if pubKeyStr == "" {
		return "", nil, errors.New("hub public key is required (use --pub-key or configure hub_public_key in node.yaml)")
	}

	hubPub, err := protocol.DecodePublicKey(pubKeyStr)
	if err != nil {
		return "", nil, fmt.Errorf("invalid hub public key: %w", err)
	}
	return hubURL, hubPub, nil
}
