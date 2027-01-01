package cli

import (
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"strings"
	"text/tabwriter"
	"time"

	"github.com/dengyie/agent-fleet/internal/node/agents"
	"github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/protocol"
	"github.com/spf13/cobra"
)

type agyAuthView struct {
	Slot            int       `json:"slot"`
	AuthMethod      string    `json:"auth_method"`
	HasAPIKey       bool      `json:"has_api_key"`
	APIKeyMasked    string    `json:"api_key_masked,omitempty"`
	GCPProject      string    `json:"gcp_project,omitempty"`
	GCPLocation     string    `json:"gcp_location,omitempty"`
	ProxyConfigured bool      `json:"proxy_configured"`
	ProxyRedacted   string    `json:"proxy_redacted,omitempty"`
	UpdatedAt       time.Time `json:"updated_at,omitempty"`
}

func buildAGYAuthView(slot int, cfg agents.AGYSlotConfig) agyAuthView {
	method := cfg.AuthMethod
	if method == "" {
		method = string(agents.AGYAuthOAuthPersonal)
	}
	return agyAuthView{
		Slot:            slot,
		AuthMethod:      method,
		HasAPIKey:       cfg.APIKey != "",
		APIKeyMasked:    agents.MaskAPIKey(cfg.APIKey),
		GCPProject:      cfg.GCPProject,
		GCPLocation:     cfg.GCPLocation,
		ProxyConfigured: cfg.ProxyURL != "",
		ProxyRedacted:   agents.RedactProxyURL(cfg.ProxyURL),
		UpdatedAt:       cfg.UpdatedAt,
	}
}

func printAGYAuthViews(out io.Writer, views []agyAuthView) error {
	tw := tabwriter.NewWriter(out, 0, 4, 2, ' ', 0)
	fmt.Fprintln(tw, "SLOT\tMETHOD\tAPI_KEY\tGCP_PROJECT\tGCP_LOCATION\tPROXY")
	for _, v := range views {
		apiKey := "-"
		if v.APIKeyMasked != "" {
			apiKey = v.APIKeyMasked
		}
		proj := "-"
		if v.GCPProject != "" {
			proj = v.GCPProject
		}
		loc := "-"
		if v.GCPLocation != "" {
			loc = v.GCPLocation
		}
		proxy := "-"
		if v.ProxyRedacted != "" {
			proxy = v.ProxyRedacted
		}
		fmt.Fprintf(tw, "%s\t%s\t%s\t%s\t%s\t%s\n", formatAGYSlotLabel(v.Slot), v.AuthMethod, apiKey, proj, loc, proxy)
	}
	return tw.Flush()
}

func newAgyAuthCmd() *cobra.Command {
	authCmd := &cobra.Command{
		Use:   "auth",
		Short: "Inspect or configure per-slot AGY auth mode and proxy settings",
	}

	var showJSON bool
	showCmd := &cobra.Command{
		Use:   "show [slot]",
		Short: "Show redacted per-slot auth and proxy settings",
		Args:  cobra.MaximumNArgs(1),
		RunE: func(cmd *cobra.Command, args []string) error {
			if len(args) == 1 {
				slot, err := parseSlotNumberAllowZero(args[0])
				if err != nil {
					return err
				}
				view := buildAGYAuthView(slot, agents.GetAGYSlotConfig(slot))
				if showJSON {
					enc := json.NewEncoder(cmd.OutOrStdout())
					enc.SetIndent("", "  ")
					return enc.Encode(view)
				}
				return printAGYAuthViews(cmd.OutOrStdout(), []agyAuthView{view})
			}

			cfgs := agents.LoadAGYSlotConfigs()
			views := make([]agyAuthView, 0, 10)
			for slot := 1; slot <= 10; slot++ {
				cfg := cfgs[slot]
				views = append(views, buildAGYAuthView(slot, cfg))
			}
			if showJSON {
				enc := json.NewEncoder(cmd.OutOrStdout())
				enc.SetIndent("", "  ")
				return enc.Encode(views)
			}
			return printAGYAuthViews(cmd.OutOrStdout(), views)
		},
	}
	showCmd.Flags().BoolVar(&showJSON, "json", false, "output auth settings as JSON")

	var (
		method      string
		apiKey      string
		apiKeyEnv   string
		clearAPIKey bool
		gcpProject  string
		gcpLocation string
		proxyURL    string
		clearProxy  bool
		setJSON     bool
	)
	setCmd := &cobra.Command{
		Use:   "set <slot>",
		Short: "Configure auth method, API key, GCP Vertex settings, or proxy for an AGY slot (1-10)",
		Args:  cobra.ExactArgs(1),
		RunE: func(cmd *cobra.Command, args []string) error {
			slot, err := parseSlotNumber(args[0])
			if err != nil {
				return err
			}
			flags := cmd.Flags()
			if !flags.Changed("method") &&
				!flags.Changed("api-key") &&
				!flags.Changed("api-key-env") &&
				!flags.Changed("clear-api-key") &&
				!flags.Changed("gcp-project") &&
				!flags.Changed("gcp-location") &&
				!flags.Changed("proxy") &&
				!flags.Changed("clear-proxy") {
				return errors.New("at least one setting flag is required (--method, --api-key, --api-key-env, --clear-api-key, --gcp-project, --gcp-location, --proxy, or --clear-proxy)")
			}
			if clearAPIKey && (flags.Changed("api-key") || flags.Changed("api-key-env")) {
				return errors.New("--clear-api-key cannot be combined with --api-key or --api-key-env")
			}
			if flags.Changed("api-key") && flags.Changed("api-key-env") {
				return errors.New("specify at most one of --api-key or --api-key-env")
			}
			if clearProxy && flags.Changed("proxy") {
				return errors.New("--clear-proxy cannot be combined with --proxy")
			}

			resolvedKey := apiKey
			if flags.Changed("api-key-env") {
				envName := strings.TrimSpace(apiKeyEnv)
				if envName == "" {
					return errors.New("--api-key-env requires a non-empty environment variable name")
				}
				resolvedKey = strings.TrimSpace(os.Getenv(envName))
				if resolvedKey == "" {
					return fmt.Errorf("environment variable %q is not set or empty", envName)
				}
			}

			applyArgs := protocol.AGYSetSlotConfigArgs{
				Slot:        slot,
				AuthMethod:  method,
				APIKey:      resolvedKey,
				ClearAPIKey: clearAPIKey,
				GCPProject:  gcpProject,
				GCPLocation: gcpLocation,
				ProxyURL:    proxyURL,
				ClearProxy:  clearProxy,
			}
			if err := agents.ApplyAGYSlotConfig(applyArgs); err != nil {
				return err
			}
			view := buildAGYAuthView(slot, agents.GetAGYSlotConfig(slot))
			if setJSON {
				enc := json.NewEncoder(cmd.OutOrStdout())
				enc.SetIndent("", "  ")
				return enc.Encode(view)
			}
			return printAGYAuthViews(cmd.OutOrStdout(), []agyAuthView{view})
		},
	}
	setCmd.Flags().StringVar(&method, "method", "", "auth method (oauth-personal|oauth-business|gemini-api-key|agent-platform)")
	setCmd.Flags().StringVar(&apiKey, "api-key", "", "API key value for gemini-api-key or agent-platform")
	setCmd.Flags().StringVar(&apiKeyEnv, "api-key-env", "", "environment variable name containing the API key")
	setCmd.Flags().BoolVar(&clearAPIKey, "clear-api-key", false, "clear stored API key")
	setCmd.Flags().StringVar(&gcpProject, "gcp-project", "", "GCP project ID for Vertex/agent-platform")
	setCmd.Flags().StringVar(&gcpLocation, "gcp-location", "", "GCP location/region for Vertex/agent-platform")
	setCmd.Flags().StringVar(&proxyURL, "proxy", "", "slot-scoped proxy URL (http|https|socks5|socks5h)")
	setCmd.Flags().BoolVar(&clearProxy, "clear-proxy", false, "clear stored proxy URL")
	setCmd.Flags().BoolVar(&setJSON, "json", false, "output updated auth settings as JSON")

	authCmd.AddCommand(showCmd, setCmd)
	return authCmd
}

func resolveCLIConfigPath(cmd *cobra.Command) string {
	if cmd != nil {
		if f := cmd.Flags().Lookup("config"); f != nil {
			if v := strings.TrimSpace(f.Value.String()); v != "" {
				return v
			}
		}
	}
	return config.DefaultConfigPath()
}

func printAGYPolicy(out io.Writer, policy protocol.AGYPolicySummary, asJSON bool) error {
	if asJSON {
		enc := json.NewEncoder(out)
		enc.SetIndent("", "  ")
		return enc.Encode(policy)
	}
	tw := tabwriter.NewWriter(out, 0, 4, 2, ' ', 0)
	fmt.Fprintf(tw, "auto_quota_probe:\t%v\n", policy.AutoQuotaProbe)
	fmt.Fprintf(tw, "quota_probe_interval_minutes:\t%d\n", policy.QuotaProbeIntervalMinutes)
	fmt.Fprintf(tw, "quota_probe_jitter_seconds:\t%d\n", policy.QuotaProbeJitterSeconds)
	fmt.Fprintf(tw, "max_concurrent_active_slots:\t%d\n", policy.MaxConcurrentActiveSlots)
	return tw.Flush()
}

func newAgyPolicyCmd() *cobra.Command {
	policyCmd := &cobra.Command{
		Use:   "policy",
		Short: "Inspect or update AGY quota probing and concurrency policy in node.yaml",
	}

	var showJSON bool
	showCmd := &cobra.Command{
		Use:   "show",
		Short: "Show effective AGY quota and concurrency policy",
		Args:  cobra.NoArgs,
		RunE: func(cmd *cobra.Command, _ []string) error {
			cfgPath := resolveCLIConfigPath(cmd)
			cfg, err := config.Load(cfgPath)
			var policy protocol.AGYPolicySummary
			if err != nil {
				if !errors.Is(err, os.ErrNotExist) {
					return err
				}
				var nilCfg *config.NodeConfig
				policy = nilCfg.GetAGYPolicy()
			} else {
				policy = cfg.GetAGYPolicy()
			}
			return printAGYPolicy(cmd.OutOrStdout(), policy, showJSON)
		},
	}
	showCmd.Flags().BoolVar(&showJSON, "json", false, "output AGY policy as JSON")

	var (
		autoProbe           bool
		maxConcurrentSlots  int
		probeIntervalMinute int
		probeJitterSeconds  int
		setJSON             bool
	)
	setCmd := &cobra.Command{
		Use:   "set",
		Short: "Update AGY quota and concurrency policy in node.yaml",
		Args:  cobra.NoArgs,
		RunE: func(cmd *cobra.Command, _ []string) error {
			flags := cmd.Flags()
			if !flags.Changed("auto-probe") &&
				!flags.Changed("max-concurrent-slots") &&
				!flags.Changed("probe-interval") &&
				!flags.Changed("probe-jitter") {
				return errors.New("at least one policy flag is required (--auto-probe, --max-concurrent-slots, --probe-interval, or --probe-jitter)")
			}

			var args protocol.AGYSetPolicyArgs
			if flags.Changed("auto-probe") {
				v := autoProbe
				args.AutoQuotaProbe = &v
			}
			if flags.Changed("max-concurrent-slots") {
				v := maxConcurrentSlots
				args.MaxConcurrentActiveSlots = &v
			}
			if flags.Changed("probe-interval") {
				v := probeIntervalMinute
				args.QuotaProbeIntervalMinutes = &v
			}
			if flags.Changed("probe-jitter") {
				v := probeJitterSeconds
				args.QuotaProbeJitterSeconds = &v
			}

			cfgPath := resolveCLIConfigPath(cmd)
			cfg, err := config.Load(cfgPath)
			if err != nil {
				if !errors.Is(err, os.ErrNotExist) {
					return err
				}
				cfg = &config.NodeConfig{}
				cfg.ApplyDefaults()
			}
			if err := cfg.SetAGYPolicy(args); err != nil {
				return err
			}
			if err := config.Save(cfgPath, cfg); err != nil {
				return err
			}
			return printAGYPolicy(cmd.OutOrStdout(), cfg.GetAGYPolicy(), setJSON)
		},
	}
	setCmd.Flags().BoolVar(&autoProbe, "auto-probe", true, "enable or disable background periodic AGY quota probing")
	setCmd.Flags().IntVar(&maxConcurrentSlots, "max-concurrent-slots", config.DefaultMaxConcurrentActiveSlots, "maximum distinct active AGY slots allowed concurrently (1-10)")
	setCmd.Flags().IntVar(&probeIntervalMinute, "probe-interval", config.DefaultQuotaProbeIntervalMinutes, "periodic quota probe interval in minutes (1-1440)")
	setCmd.Flags().IntVar(&probeJitterSeconds, "probe-jitter", config.DefaultQuotaProbeJitterSeconds, "inter-slot quota probe jitter upper bound in seconds (0-120)")
	setCmd.Flags().BoolVar(&setJSON, "json", false, "output updated AGY policy as JSON")

	policyCmd.AddCommand(showCmd, setCmd)
	return policyCmd
}

func printAGYSlotPermissions(out io.Writer, statuses []agents.AGYSlotPermissionsStatus) error {
	tw := tabwriter.NewWriter(out, 0, 4, 2, ' ', 0)
	fmt.Fprintln(tw, "SLOT\tEXISTS\tFULL_PERMS\tINPUT_OK\tALT_SCREEN\tAGENT_MODE\tTOOL_PERM\tREVIEW_POLICY\tNON_WS\tALLOW_RULES\tSETTINGS_PATH")
	dash := func(v string) string {
		if strings.TrimSpace(v) == "" {
			return "-"
		}
		return v
	}
	for _, s := range statuses {
		fmt.Fprintf(
			tw,
			"%s\t%v\t%v\t%v\t%s\t%s\t%s\t%s\t%v\t%d\t%s\n",
			formatAGYSlotLabel(s.Slot),
			s.Exists,
			s.FullPermissions,
			s.InputConfigured,
			dash(s.AltScreenMode),
			dash(s.AgentMode),
			dash(s.ToolPermission),
			dash(s.ArtifactReviewPolicy),
			s.AllowNonWorkspaceAccess,
			len(s.AllowRules),
			s.SettingsPath,
		)
	}
	return tw.Flush()
}

func newAgyPermissionsCmd() *cobra.Command {
	permsCmd := &cobra.Command{
		Use:   "permissions",
		Short: "Inspect or apply default full-access permissions and unified input mode for AGY slots",
	}

	var showJSON bool
	showCmd := &cobra.Command{
		Use:   "show [slot]",
		Short: "Show antigravity-cli settings.json and keybindings.json permission/input status for slot 0..10 (or all slots)",
		Args:  cobra.MaximumNArgs(1),
		RunE: func(cmd *cobra.Command, args []string) error {
			if len(args) == 1 {
				slot, err := parseSlotNumberAllowZero(args[0])
				if err != nil {
					return err
				}
				status, err := agents.InspectAGYSlotPermissions(slot)
				if err != nil {
					return err
				}
				if showJSON {
					enc := json.NewEncoder(cmd.OutOrStdout())
					enc.SetIndent("", "  ")
					return enc.Encode(status)
				}
				return printAGYSlotPermissions(cmd.OutOrStdout(), []agents.AGYSlotPermissionsStatus{status})
			}

			statuses := make([]agents.AGYSlotPermissionsStatus, 0, 11)
			for slot := 0; slot <= 10; slot++ {
				status, err := agents.InspectAGYSlotPermissions(slot)
				if err != nil {
					return err
				}
				statuses = append(statuses, status)
			}
			if showJSON {
				enc := json.NewEncoder(cmd.OutOrStdout())
				enc.SetIndent("", "  ")
				return enc.Encode(statuses)
			}
			return printAGYSlotPermissions(cmd.OutOrStdout(), statuses)
		},
	}
	showCmd.Flags().BoolVar(&showJSON, "json", false, "output AGY slot permissions as JSON")

	var applyJSON bool
	applyCmd := &cobra.Command{
		Use:   "apply [slot|all]",
		Short: "Apply full-access CLI permissions and unified input mode to a slot (0..10) or all isolated slots (1..10)",
		Args:  cobra.MaximumNArgs(1),
		RunE: func(cmd *cobra.Command, args []string) error {
			if len(args) == 0 || strings.EqualFold(strings.TrimSpace(args[0]), "all") {
				statuses := make([]agents.AGYSlotPermissionsStatus, 0, 10)
				for slot := 1; slot <= 10; slot++ {
					status, err := agents.ApplyAGYSlotFullPermissions(slot)
					if err != nil {
						return err
					}
					statuses = append(statuses, status)
				}
				if applyJSON {
					enc := json.NewEncoder(cmd.OutOrStdout())
					enc.SetIndent("", "  ")
					return enc.Encode(statuses)
				}
				return printAGYSlotPermissions(cmd.OutOrStdout(), statuses)
			}

			slot, err := parseSlotNumberAllowZero(args[0])
			if err != nil {
				return err
			}
			status, err := agents.ApplyAGYSlotFullPermissions(slot)
			if err != nil {
				return err
			}
			if applyJSON {
				enc := json.NewEncoder(cmd.OutOrStdout())
				enc.SetIndent("", "  ")
				return enc.Encode(status)
			}
			return printAGYSlotPermissions(cmd.OutOrStdout(), []agents.AGYSlotPermissionsStatus{status})
		},
	}
	applyCmd.Flags().BoolVar(&applyJSON, "json", false, "output updated AGY slot permissions as JSON")

	permsCmd.AddCommand(showCmd, applyCmd)
	return permsCmd
}
