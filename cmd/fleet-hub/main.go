package main

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"os"
	"os/signal"
	"strings"
	"syscall"

	"github.com/dengyie/agent-fleet/internal/hub"
	"github.com/dengyie/agent-fleet/internal/hub/api"
	"github.com/dengyie/agent-fleet/internal/hub/auth"
	"github.com/dengyie/agent-fleet/internal/hub/config"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/spf13/cobra"
)

var (
	Version   = "dev"
	Commit    = "none"
	BuildDate = "unknown"
)

func main() {
	if err := newRootCmd().Execute(); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}

func newRootCmd() *cobra.Command {
	var configPath string

	rootCmd := &cobra.Command{
		Use:           "fleet-hub",
		Short:         "Agent Fleet v6 control-plane Hub",
		SilenceUsage:  true,
		SilenceErrors: true,
	}
	rootCmd.PersistentFlags().StringVar(&configPath, "config", "config.yaml", "path to hub config YAML")

	rootCmd.AddCommand(
		newServeCmd(&configPath),
		newInitAdminCmd(&configPath),
		newSnapshotCmd(&configPath),
		newVersionCmd(),
	)
	return rootCmd
}

func loadHubConfig(cmd *cobra.Command, configPath string) (*config.Config, error) {
	if cmd.Flags().Changed("config") {
		return config.Load(configPath)
	}
	return config.LoadOptional(configPath)
}

func newServeCmd(configPath *string) *cobra.Command {
	var (
		listen    string
		dataDir   string
		webDir    string
		publicURL string
	)

	cmd := &cobra.Command{
		Use:   "serve",
		Short: "Start the fleet-hub HTTP/WebSocket server",
		RunE: func(cmd *cobra.Command, _ []string) error {
			cfg, err := loadHubConfig(cmd, *configPath)
			if err != nil {
				return err
			}
			if cmd.Flags().Changed("listen") {
				cfg.Listen = listen
			}
			if cmd.Flags().Changed("data-dir") {
				cfg.DataDir = dataDir
			}
			if cmd.Flags().Changed("web-dir") {
				cfg.WebDir = webDir
			}
			if cmd.Flags().Changed("public-url") {
				cfg.PublicURL = publicURL
			}
			cfg.ApplyDefaults()
			if err := cfg.Validate(); err != nil {
				return err
			}

			logger := slog.New(slog.NewTextHandler(os.Stdout, &slog.HandlerOptions{Level: slog.LevelInfo}))
			app, err := hub.NewApp(cfg, api.BuildInfo{
				Version:   Version,
				Commit:    Commit,
				BuildDate: BuildDate,
			}, logger)
			if err != nil {
				return err
			}

			ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
			defer stop()
			return app.Run(ctx)
		},
	}

	cmd.Flags().StringVar(&listen, "listen", "", "HTTP listen address (overrides config)")
	cmd.Flags().StringVar(&dataDir, "data-dir", "", "persistent data directory (overrides config)")
	cmd.Flags().StringVar(&webDir, "web-dir", "", "frontend static dist directory (overrides config)")
	cmd.Flags().StringVar(&publicURL, "public-url", "", "external public base URL (overrides config)")
	return cmd
}

func newInitAdminCmd(configPath *string) *cobra.Command {
	var (
		username string
		password string
		dataDir  string
	)

	cmd := &cobra.Command{
		Use:   "init-admin",
		Short: "Create an initial admin account in fleet.db",
		RunE: func(cmd *cobra.Command, _ []string) error {
			cfg, err := loadHubConfig(cmd, *configPath)
			if err != nil {
				return err
			}
			if cmd.Flags().Changed("data-dir") {
				cfg.DataDir = dataDir
			}
			cfg.ApplyDefaults()

			username = strings.TrimSpace(username)
			if username == "" {
				return errors.New("--username is required")
			}
			if password == "" {
				return errors.New("--password is required")
			}

			hash, err := auth.HashPassword(password)
			if err != nil {
				return err
			}

			st, err := store.Open(cfg.DataDir)
			if err != nil {
				return err
			}
			defer st.Close()

			user, err := st.CreateUser(cmd.Context(), store.User{
				Username:     username,
				PasswordHash: hash,
				Role:         "admin",
			})
			if err != nil {
				return err
			}
			fmt.Fprintf(cmd.OutOrStdout(), "Created admin user %q (%s)\n", user.Username, user.ID)
			return nil
		},
	}

	cmd.Flags().StringVar(&username, "username", "", "admin username")
	cmd.Flags().StringVar(&password, "password", "", "admin password")
	cmd.Flags().StringVar(&dataDir, "data-dir", "", "persistent data directory (overrides config)")
	return cmd
}

func newSnapshotCmd(configPath *string) *cobra.Command {
	var (
		outPath string
		dataDir string
	)

	cmd := &cobra.Command{
		Use:   "snapshot",
		Short: "Create a consistent verified backup snapshot of fleet.db",
		RunE: func(cmd *cobra.Command, _ []string) error {
			cfg, err := loadHubConfig(cmd, *configPath)
			if err != nil {
				return err
			}
			if cmd.Flags().Changed("data-dir") {
				cfg.DataDir = dataDir
			}
			cfg.ApplyDefaults()

			outPath = strings.TrimSpace(outPath)
			if outPath == "" {
				return errors.New("--out is required")
			}

			st, err := store.Open(cfg.DataDir)
			if err != nil {
				return err
			}
			defer st.Close()

			if err := st.SnapshotCoreDB(outPath); err != nil {
				return err
			}
			fmt.Fprintf(cmd.OutOrStdout(), "Snapshot saved and verified at %s\n", outPath)
			return nil
		},
	}

	cmd.Flags().StringVar(&outPath, "out", "", "output snapshot file path")
	cmd.Flags().StringVar(&dataDir, "data-dir", "", "persistent data directory (overrides config)")
	return cmd
}

func newVersionCmd() *cobra.Command {
	return &cobra.Command{
		Use:   "version",
		Short: "Print fleet-hub version information",
		Run: func(cmd *cobra.Command, _ []string) {
			fmt.Fprintf(cmd.OutOrStdout(), "fleet-hub %s (commit %s, built %s)\n", Version, Commit, BuildDate)
		},
	}
}
