package cli

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"strconv"
	"strings"
	"text/tabwriter"

	"github.com/dengyie/agent-fleet/internal/node/agents"
	"github.com/dengyie/agent-fleet/internal/protocol"
	"github.com/spf13/cobra"
)

func newAgyLogoutCmd() *cobra.Command {
	return &cobra.Command{
		Use:                "logout [-1..-10]",
		Short:              "Sign out an isolated AGY account slot (1-10) via ACP logout",
		DisableFlagParsing: true,
		RunE: func(cmd *cobra.Command, args []string) error {
			slot, passthrough, showHelp, err := parseAGYSlotArgs(args)
			if err != nil {
				return err
			}
			if showHelp {
				return cmd.Help()
			}
			if len(passthrough) > 0 {
				return fmt.Errorf("unexpected arguments for agy logout: %s", strings.Join(passthrough, " "))
			}
			mgr := agents.NewAGYLoginManager()
			if err := mgr.Logout(cmd.Context(), slot); err != nil {
				return err
			}
			fmt.Fprintf(cmd.OutOrStdout(), "Signed out AGY slot %d\n", slot)
			return nil
		},
	}
}

func newAgyAccountsCmd() *cobra.Command {
	var asJSON bool
	cmd := &cobra.Command{
		Use:   "accounts",
		Short: "List isolated AGY account slots (0-10) and login status",
		RunE: func(cmd *cobra.Command, _ []string) error {
			slots := agents.ListAGYSlots()
			return printAGYSlots(cmd.OutOrStdout(), slots, asJSON)
		},
	}
	cmd.Flags().BoolVar(&asJSON, "json", false, "output AGY slot status as JSON")
	return cmd
}

type agyQuotaCLIOpts struct {
	refresh  bool
	slot     int
	hasSlot  bool
	asJSON   bool
	showHelp bool
}

func parseAGYQuotaArgs(args []string) (agyQuotaCLIOpts, error) {
	var opts agyQuotaCLIOpts
	for i := 0; i < len(args); i++ {
		arg := args[i]
		if arg == "-h" || arg == "--help" {
			opts.showHelp = true
			return opts, nil
		}
		if parsed, ok, ferr := parseNumericSlotFlagAllowZero(arg); ferr != nil {
			return opts, ferr
		} else if ok {
			opts.slot = parsed
			opts.hasSlot = true
			continue
		}
		switch {
		case arg == "--refresh":
			opts.refresh = true
		case arg == "--json":
			opts.asJSON = true
		case arg == "--slot":
			if i+1 >= len(args) {
				return opts, errors.New("--slot requires a value in [0, 10]")
			}
			i++
			n, err := parseSlotNumberAllowZero(args[i])
			if err != nil {
				return opts, err
			}
			opts.slot = n
			opts.hasSlot = true
		case strings.HasPrefix(arg, "--slot="):
			n, err := parseSlotNumberAllowZero(strings.TrimPrefix(arg, "--slot="))
			if err != nil {
				return opts, err
			}
			opts.slot = n
			opts.hasSlot = true
		default:
			return opts, fmt.Errorf("unknown argument %q for agy quota", arg)
		}
	}
	return opts, nil
}

func newAgyQuotaCmd() *cobra.Command {
	return &cobra.Command{
		Use:                "quota [-0..-10] [--refresh] [--slot N] [--json]",
		Short:              "Show or refresh quota for AGY account slots",
		DisableFlagParsing: true,
		RunE: func(cmd *cobra.Command, args []string) error {
			opts, err := parseAGYQuotaArgs(args)
			if err != nil {
				return err
			}
			if opts.showHelp {
				return cmd.Help()
			}
			var slots []protocol.AGYSlotSummary
			if opts.refresh {
				var (
					refreshed []protocol.AGYSlotSummary
					err       error
				)
				if opts.hasSlot {
					refreshed, err = agents.RefreshAGYQuotaSlot(cmd.Context(), opts.slot)
				} else {
					refreshed, err = agents.RefreshAGYQuotaAuto(cmd.Context(), agents.GetAGYQuotaProbeJitterSeconds())
				}
				if err != nil {
					return err
				}
				slots = refreshed
			} else {
				slots = agents.ListAGYSlots()
			}

			if opts.hasSlot {
				filtered := make([]protocol.AGYSlotSummary, 0, 1)
				for _, s := range slots {
					if s.Slot == opts.slot {
						filtered = append(filtered, s)
					}
				}
				slots = filtered
			}
			return printAGYQuotas(cmd.OutOrStdout(), slots, opts.asJSON)
		},
	}
}

func newAgyGroupsCmd() *cobra.Command {
	var asJSON bool
	cmd := &cobra.Command{
		Use:   "groups [--json]",
		Short: "List AGY rotation group assignments",
		RunE: func(cmd *cobra.Command, _ []string) error {
			slots := agents.ListAGYSlots()
			grouped := make([]protocol.AGYSlotSummary, 0)
			for _, s := range slots {
				if s.RotationGroup != "" {
					grouped = append(grouped, s)
				}
			}
			return printAGYGroups(cmd.OutOrStdout(), grouped, asJSON)
		},
	}
	cmd.Flags().BoolVar(&asJSON, "json", false, "output rotation groups as JSON")
	return cmd
}

func newAgyGroupCmd() *cobra.Command {
	groupCmd := &cobra.Command{
		Use:   "group",
		Short: "Manage AGY slot rotation group assignments",
	}

	setCmd := &cobra.Command{
		Use:   "set <slot> <group>",
		Short: "Assign an AGY slot (1-10) to a rotation group",
		Args:  cobra.ExactArgs(2),
		RunE: func(cmd *cobra.Command, args []string) error {
			slot, err := parseSlotNumber(args[0])
			if err != nil {
				return err
			}
			if err := agents.SetSlotRotationGroup(slot, args[1]); err != nil {
				return err
			}
			fmt.Fprintf(cmd.OutOrStdout(), "Slot %d assigned to rotation group %q\n", slot, strings.TrimSpace(args[1]))
			return nil
		},
	}

	clearCmd := &cobra.Command{
		Use:   "clear <slot>",
		Short: "Clear the rotation group assignment from an AGY slot (1-10)",
		Args:  cobra.ExactArgs(1),
		RunE: func(cmd *cobra.Command, args []string) error {
			slot, err := parseSlotNumber(args[0])
			if err != nil {
				return err
			}
			if err := agents.ClearSlotRotationGroup(slot); err != nil {
				return err
			}
			fmt.Fprintf(cmd.OutOrStdout(), "Cleared rotation group for slot %d\n", slot)
			return nil
		},
	}

	groupCmd.AddCommand(setCmd, clearCmd)
	return groupCmd
}

func newAgyAutoCmd() *cobra.Command {
	return &cobra.Command{
		Use:                "auto [--group <name>] [--model <model>] [args...]",
		Short:              "Select healthiest slot in a rotation group (default: \"default\") and launch native agy",
		DisableFlagParsing: true,
		RunE: func(cmd *cobra.Command, args []string) error {
			group, model, passthrough, showHelp, err := parseAGYAutoArgs(args)
			if err != nil {
				return err
			}
			if showHelp {
				return cmd.Help()
			}
			if strings.TrimSpace(group) == "" {
				group = agents.DefaultAGYRotationGroup
			}
			slot, err := agents.SelectBestAGYSlot(group, model)
			if err != nil {
				return err
			}
			return launchNativeAGY(cmd.Context(), slot, passthrough, cmd.InOrStdin(), cmd.OutOrStdout(), cmd.ErrOrStderr())
		},
	}
}

func parseAGYAutoArgs(args []string) (group, model string, passthrough []string, showHelp bool, err error) {
	for i := 0; i < len(args); i++ {
		arg := args[i]
		if arg == "--" {
			passthrough = append(passthrough, args[i+1:]...)
			break
		}
		if (arg == "-h" || arg == "--help") && len(passthrough) == 0 && group == "" && model == "" {
			return "", "", nil, true, nil
		}
		if arg == "--group" {
			if i+1 >= len(args) {
				return "", "", nil, false, errors.New("--group requires a value")
			}
			i++
			group = args[i]
			continue
		}
		if strings.HasPrefix(arg, "--group=") {
			group = strings.TrimPrefix(arg, "--group=")
			continue
		}
		if arg == "--model" {
			if i+1 >= len(args) {
				return "", "", nil, false, errors.New("--model requires a value")
			}
			i++
			model = args[i]
			passthrough = append(passthrough, arg, model)
			continue
		}
		if strings.HasPrefix(arg, "--model=") {
			model = strings.TrimPrefix(arg, "--model=")
			passthrough = append(passthrough, arg)
			continue
		}
		passthrough = append(passthrough, arg)
	}
	return group, model, passthrough, false, nil
}

func parseAGYSlotArgs(args []string) (slot int, passthrough []string, showHelp bool, err error) {
	return parseAGYSlotArgsMode(args, false)
}

func parseAGYSlotArgsAllowZero(args []string) (slot int, passthrough []string, showHelp bool, err error) {
	return parseAGYSlotArgsMode(args, true)
}

func parseAGYSlotArgsMode(args []string, allowZero bool) (slot int, passthrough []string, showHelp bool, err error) {
	slot = 1
	parseNum := parseSlotNumber
	parseFlag := parseNumericSlotFlag
	rangeHint := "[1, 10]"
	if allowZero {
		parseNum = parseSlotNumberAllowZero
		parseFlag = parseNumericSlotFlagAllowZero
		rangeHint = "[0, 10]"
	}
	for i := 0; i < len(args); i++ {
		arg := args[i]
		if arg == "--" {
			passthrough = append(passthrough, args[i+1:]...)
			break
		}
		if (arg == "-h" || arg == "--help") && len(passthrough) == 0 {
			return slot, nil, true, nil
		}
		if parsed, ok, ferr := parseFlag(arg); ferr != nil {
			return 0, nil, false, ferr
		} else if ok {
			slot = parsed
			continue
		}
		if arg == "--slot" {
			if i+1 >= len(args) {
				return 0, nil, false, fmt.Errorf("--slot requires a value in %s", rangeHint)
			}
			i++
			parsed, cerr := parseNum(args[i])
			if cerr != nil {
				return 0, nil, false, cerr
			}
			slot = parsed
			continue
		}
		if strings.HasPrefix(arg, "--slot=") {
			parsed, cerr := parseNum(strings.TrimPrefix(arg, "--slot="))
			if cerr != nil {
				return 0, nil, false, cerr
			}
			slot = parsed
			continue
		}
		passthrough = append(passthrough, arg)
	}
	return slot, passthrough, false, nil
}

func parseNumericSlotFlag(arg string) (int, bool, error) {
	return parseNumericSlotFlagMode(arg, false)
}

func parseNumericSlotFlagAllowZero(arg string) (int, bool, error) {
	return parseNumericSlotFlagMode(arg, true)
}

func parseNumericSlotFlagMode(arg string, allowZero bool) (int, bool, error) {
	if len(arg) < 2 || arg[0] != '-' || arg[1] == '-' {
		return 0, false, nil
	}
	rest := arg[1:]
	for i := 0; i < len(rest); i++ {
		if rest[i] < '0' || rest[i] > '9' {
			return 0, false, nil
		}
	}
	var (
		n   int
		err error
	)
	if allowZero {
		n, err = parseSlotNumberAllowZero(rest)
	} else {
		n, err = parseSlotNumber(rest)
	}
	if err != nil {
		return 0, false, err
	}
	return n, true, nil
}

func parseSlotNumber(raw string) (int, error) {
	n, err := strconv.Atoi(strings.TrimSpace(raw))
	if err != nil || n < 1 || n > 10 {
		return 0, fmt.Errorf("agy account slot %q out of range [1, 10]", raw)
	}
	return n, nil
}

func parseSlotNumberAllowZero(raw string) (int, error) {
	n, err := strconv.Atoi(strings.TrimSpace(raw))
	if err != nil || n < 0 || n > 10 {
		return 0, fmt.Errorf("agy account slot %q out of range [0, 10]", raw)
	}
	return n, nil
}

func hasGeminiDirArg(args []string) bool {
	for _, a := range args {
		if a == "--gemini_dir" || strings.HasPrefix(a, "--gemini_dir=") ||
			a == "--gemini-dir" || strings.HasPrefix(a, "--gemini-dir=") {
			return true
		}
	}
	return false
}

func launchNativeAGY(
	parentCtx context.Context,
	slot int,
	args []string,
	stdin io.Reader,
	stdout io.Writer,
	stderr io.Writer,
) error {
	profile, env, err := agents.PrepareAGYInteractiveEnv(slot)
	if err != nil {
		return err
	}
	if slot >= 1 && slot <= 10 {
		if wd, wdErr := os.Getwd(); wdErr == nil && strings.TrimSpace(wd) != "" {
			_ = agents.EnsureAGYTrustedWorkspace(slot, wd)
		}
	}

	launchArgs := args
	if !hasGeminiDirArg(args) {
		launchArgs = make([]string, 0, len(args)+2)
		launchArgs = append(launchArgs, "--gemini_dir", profile.GeminiHome)
		launchArgs = append(launchArgs, args...)
	}

	bin := agents.ResolveAGYBinary()
	runErr := runInteractiveCommand(parentCtx, bin, launchArgs, env, stdin, stdout, stderr)
	if slot > 0 {
		agents.SyncAGYSlotTokens(slot)
	}
	return runErr
}

func formatAGYSlotLabel(slot int) string {
	if slot == 0 {
		return "0 (default)"
	}
	return strconv.Itoa(slot)
}

func printAGYSlots(out io.Writer, slots []protocol.AGYSlotSummary, asJSON bool) error {
	if asJSON {
		enc := json.NewEncoder(out)
		enc.SetIndent("", "  ")
		return enc.Encode(slots)
	}

	tw := tabwriter.NewWriter(out, 0, 4, 2, ' ', 0)
	fmt.Fprintln(tw, "SLOT\tLOGGED_IN\tACCOUNT\tGROUP\tHOME_DIR")
	for _, s := range slots {
		account := s.AccountHint
		if account == "" {
			account = "-"
		}
		group := s.RotationGroup
		if group == "" {
			group = "-"
		}
		fmt.Fprintf(tw, "%s\t%v\t%s\t%s\t%s\n", formatAGYSlotLabel(s.Slot), s.LoggedIn, account, group, s.HomeDir)
	}
	return tw.Flush()
}

func printAGYQuotas(out io.Writer, slots []protocol.AGYSlotSummary, asJSON bool) error {
	if asJSON {
		enc := json.NewEncoder(out)
		enc.SetIndent("", "  ")
		return enc.Encode(slots)
	}

	tw := tabwriter.NewWriter(out, 0, 4, 2, ' ', 0)
	fmt.Fprintln(tw, "SLOT\tACCOUNT\tGROUP\tGEMINI 5h/Wk\tCLAUDE 5h/Wk\tSTATUS")
	for _, s := range slots {
		account := s.AccountHint
		if account == "" {
			account = "-"
		}
		group := s.RotationGroup
		if group == "" {
			group = "-"
		}
		geminiStr := "-"
		claudeStr := "-"
		status := "not_logged_in"
		if s.LoggedIn {
			status = "unprobed"
		}
		if s.Quota != nil {
			geminiStr = formatQuotaPair(s.Quota.Gemini5h, s.Quota.GeminiWeekly)
			claudeStr = formatQuotaPair(s.Quota.Claude5h, s.Quota.ClaudeWeekly)
			if s.Quota.Status != "" {
				status = s.Quota.Status
			}
		}
		fmt.Fprintf(tw, "%s\t%s\t%s\t%s\t%s\t%s\n", formatAGYSlotLabel(s.Slot), account, group, geminiStr, claudeStr, status)
	}
	return tw.Flush()
}

func formatQuotaPair(b5h, bWeekly *protocol.AGYQuotaBucket) string {
	if b5h == nil && bWeekly == nil {
		return "-"
	}
	s5h := "-"
	if b5h != nil {
		s5h = fmt.Sprintf("%d%%", b5h.Pct)
	}
	sWk := "-"
	if bWeekly != nil {
		sWk = fmt.Sprintf("%d%%", bWeekly.Pct)
	}
	return s5h + "/" + sWk
}

func printAGYGroups(out io.Writer, slots []protocol.AGYSlotSummary, asJSON bool) error {
	if asJSON {
		enc := json.NewEncoder(out)
		enc.SetIndent("", "  ")
		return enc.Encode(slots)
	}
	if len(slots) == 0 {
		fmt.Fprintln(out, "No AGY rotation groups configured.")
		return nil
	}
	tw := tabwriter.NewWriter(out, 0, 4, 2, ' ', 0)
	fmt.Fprintln(tw, "SLOT\tGROUP\tLOGGED_IN\tACCOUNT")
	for _, s := range slots {
		account := s.AccountHint
		if account == "" {
			account = "-"
		}
		fmt.Fprintf(tw, "%d\t%s\t%v\t%s\n", s.Slot, s.RotationGroup, s.LoggedIn, account)
	}
	return tw.Flush()
}

func resolveEnvBinary(envVar, defaultName string) string {
	if v := strings.TrimSpace(os.Getenv(envVar)); v != "" {
		return v
	}
	return defaultName
}

func runInteractiveCommand(
	parentCtx context.Context,
	bin string,
	args []string,
	env []string,
	stdin io.Reader,
	stdout io.Writer,
	stderr io.Writer,
) error {
	return runInteractiveProcess(parentCtx, bin, args, env, stdin, stdout, stderr)
}
