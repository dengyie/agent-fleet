package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"os"
	"os/signal"
	"path/filepath"
	"strings"
	"syscall"
	"time"

	"github.com/dengyie/agent-fleet/internal/hub"
	"github.com/dengyie/agent-fleet/internal/hub/api"
	"github.com/dengyie/agent-fleet/internal/hub/assistant"
	"github.com/dengyie/agent-fleet/internal/hub/auth"
	"github.com/dengyie/agent-fleet/internal/hub/config"
	hubcrypto "github.com/dengyie/agent-fleet/internal/hub/crypto"
	"github.com/dengyie/agent-fleet/internal/hub/migrate"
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
		newEnrollTokenCmd(&configPath),
		newSetModelKeysCmd(&configPath),
		newSnapshotCmd(&configPath),
		newMigrateV5Cmd(&configPath),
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
			configureAutoMemoryLimit(logger)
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

func newMigrateV5Cmd(configPath *string) *cobra.Command {
	var (
		v5Dir   string
		dataDir string
		dryRun  bool
		jsonOut bool
	)

	cmd := &cobra.Command{
		Use:   "migrate-v5",
		Short: "Migrate AgentFleet v5 databases into v6 fleet.db",
		RunE: func(cmd *cobra.Command, _ []string) error {
			v5Dir = strings.TrimSpace(v5Dir)
			if v5Dir == "" {
				return errors.New("--v5-dir is required")
			}

			cfg, err := loadHubConfig(cmd, *configPath)
			if err != nil {
				return err
			}
			if cmd.Flags().Changed("data-dir") {
				cfg.DataDir = dataDir
			}
			cfg.ApplyDefaults()

			report, err := migrate.RunV5Migration(cmd.Context(), migrate.V5Options{
				V5Dir:   v5Dir,
				DataDir: cfg.DataDir,
				DryRun:  dryRun,
			})
			if err != nil {
				return err
			}

			if jsonOut {
				enc := json.NewEncoder(cmd.OutOrStdout())
				enc.SetIndent("", "  ")
				return enc.Encode(report)
			}
			fmt.Fprint(cmd.OutOrStdout(), migrate.FormatV5Report(report))
			return nil
		},
	}

	cmd.Flags().StringVar(&v5Dir, "v5-dir", "", "path to legacy AgentFleet v5 directory or volume")
	cmd.Flags().StringVar(&dataDir, "data-dir", "", "persistent v6 data directory (overrides config)")
	cmd.Flags().BoolVar(&dryRun, "dry-run", false, "validate and count v5 records without modifying data-dir")
	cmd.Flags().BoolVar(&jsonOut, "json", false, "output migration report as JSON")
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

func resolveHubConfig(cmd *cobra.Command, configPath, dataDir string) (*config.Config, error) {
	cfg, err := loadHubConfig(cmd, configPath)
	if err != nil {
		return nil, err
	}
	if cmd.Flags().Changed("data-dir") {
		cfg.DataDir = dataDir
	}
	cfg.ApplyDefaults()
	return cfg, nil
}

func commandContext(cmd *cobra.Command) context.Context {
	if ctx := cmd.Context(); ctx != nil {
		return ctx
	}
	return context.Background()
}

func newEnrollTokenCmd(configPath *string) *cobra.Command {
	var (
		dataDir string
		label   string
		ttl     time.Duration
		jsonOut bool
	)

	cmd := &cobra.Command{
		Use:   "enroll-token",
		Short: "Create a one-time node enrollment token in fleet.db",
		RunE: func(cmd *cobra.Command, _ []string) error {
			if ttl <= 0 {
				return errors.New("--ttl must be positive")
			}
			cfg, err := resolveHubConfig(cmd, *configPath, dataDir)
			if err != nil {
				return err
			}

			rawToken, err := auth.GenerateToken(32)
			if err != nil {
				return err
			}

			st, err := store.Open(cfg.DataDir)
			if err != nil {
				return err
			}
			defer st.Close()

			expiresAt := time.Now().UTC().Add(ttl)
			if _, err := st.CreateEnrollToken(
				commandContext(cmd),
				auth.HashToken(rawToken),
				strings.TrimSpace(label),
				"",
				expiresAt,
			); err != nil {
				return err
			}

			if jsonOut {
				enc := json.NewEncoder(cmd.OutOrStdout())
				enc.SetIndent("", "  ")
				return enc.Encode(map[string]any{
					"token":      rawToken,
					"expires_at": expiresAt,
				})
			}
			fmt.Fprintln(cmd.OutOrStdout(), rawToken)
			return nil
		},
	}

	cmd.Flags().StringVar(&dataDir, "data-dir", "", "persistent data directory (overrides config)")
	cmd.Flags().StringVar(&label, "label", "", "optional label for the enrollment token")
	cmd.Flags().DurationVar(&ttl, "ttl", time.Hour, "time-to-live for the enrollment token")
	cmd.Flags().BoolVar(&jsonOut, "json", false, "output token and expiration as JSON")
	return cmd
}

func newSetModelKeysCmd(configPath *string) *cobra.Command {
	var (
		dataDir   string
		apiKeyEnv string
		provider  string
		overwrite bool
	)

	cmd := &cobra.Command{
		Use:   "set-model-keys",
		Short: "Populate encrypted LLM model profile API keys from an environment variable",
		RunE: func(cmd *cobra.Command, _ []string) error {
			apiKeyEnv = strings.TrimSpace(apiKeyEnv)
			if apiKeyEnv == "" {
				return errors.New("--api-key-env is required")
			}
			targetProvider := strings.ToLower(strings.TrimSpace(provider))
			if targetProvider == "" {
				targetProvider = "all"
			}
			switch targetProvider {
			case "all", assistant.ProviderOpenAI, assistant.ProviderAnthropic:
			default:
				return fmt.Errorf("unsupported --provider %q (must be all, openai, or anthropic)", provider)
			}

			apiKey := strings.TrimSpace(os.Getenv(apiKeyEnv))
			if apiKey == "" {
				return fmt.Errorf("environment variable %q is empty or unset", apiKeyEnv)
			}

			cfg, err := resolveHubConfig(cmd, *configPath, dataDir)
			if err != nil {
				return err
			}

			st, err := store.Open(cfg.DataDir)
			if err != nil {
				return err
			}
			defer st.Close()

			kr, err := hubcrypto.LoadOrCreateKeyRing(filepath.Join(cfg.DataDir, "hub_aead.key"))
			if err != nil {
				return err
			}

			ctx := commandContext(cmd)
			models, err := assistant.LoadModels(ctx, st, kr)
			if err != nil {
				return err
			}

			updated := 0
			for i := range models {
				mProvider := strings.ToLower(strings.TrimSpace(models[i].Provider))
				if targetProvider != "all" && mProvider != targetProvider {
					continue
				}
				if !overwrite && strings.TrimSpace(models[i].APIKey) != "" {
					continue
				}
				models[i].APIKey = apiKey
				updated++
			}

			if updated > 0 {
				if err := assistant.SaveModels(ctx, st, kr, models); err != nil {
					return err
				}
			}

			fmt.Fprintf(cmd.OutOrStdout(), "Updated %d model(s)\n", updated)
			return nil
		},
	}

	cmd.Flags().StringVar(&dataDir, "data-dir", "", "persistent data directory (overrides config)")
	cmd.Flags().StringVar(&apiKeyEnv, "api-key-env", "", "environment variable name containing the API key")
	cmd.Flags().StringVar(&provider, "provider", "all", "target provider filter (all, openai, anthropic)")
	cmd.Flags().BoolVar(&overwrite, "overwrite", false, "overwrite existing non-empty API keys")
	return cmd
}
