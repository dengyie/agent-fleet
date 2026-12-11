package cli

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"os/signal"
	"strconv"
	"strings"
	"syscall"
	"text/tabwriter"

	"github.com/dengyie/agent-fleet/internal/node/agents"
	"github.com/dengyie/agent-fleet/internal/protocol"
	"github.com/spf13/cobra"
)

func newAgyCmd() *cobra.Command {
	agyCmd := &cobra.Command{
		Use:                "agy [-1..-10] [args...]",
		Short:              "Launch native AGY TUI or manage isolated account slots 1-10",
		DisableFlagParsing: true,
		RunE: func(cmd *cobra.Command, args []string) error {
			slot, passthrough, showHelp, err := parseAGYSlotArgs(args)
			if err != nil {
				return err
			}
			if showHelp {
				return cmd.Help()
			}
			return launchNativeAGY(cmd.Context(), slot, passthrough, cmd.InOrStdin(), cmd.OutOrStdout(), cmd.ErrOrStderr())
		},
	}

	agyCmd.AddCommand(
		newAgyLoginCmd(),
		newAgyLogoutCmd(),
		newAgyAcpCmd(),
		newAgyChatCmd(),
		newAgyAccountsCmd(),
		newAgyQuotaCmd(),
		newAgyGroupsCmd(),
		newAgyGroupCmd(),
		newAgyAutoCmd(),
	)
	return agyCmd
}

func newAgyLoginCmd() *cobra.Command {
	return &cobra.Command{
		Use:                "login [-1..-10] [--headless] [args...]",
		Short:              "Authenticate an isolated AGY account slot (1-10) via official `agy acp --login`",
		DisableFlagParsing: true,
		RunE: func(cmd *cobra.Command, args []string) error {
			slot, rawPassthrough, showHelp, err := parseAGYSlotArgs(args)
			if err != nil {
				return err
			}
			if showHelp {
				return cmd.Help()
			}
			headless := false
			passthrough := make([]string, 0, len(rawPassthrough))
			for _, a := range rawPassthrough {
				if a == "--headless" {
					headless = true
					continue
				}
				passthrough = append(passthrough, a)
			}
			profile, env, err := agents.PrepareAGYInteractiveEnv(slot)
			if err != nil {
				return err
			}
			if headless {
				filtered := make([]string, 0, len(env))
				for _, kv := range env {
					k, _, _ := strings.Cut(kv, "=")
					if strings.EqualFold(k, "DISPLAY") || strings.EqualFold(k, "WAYLAND_DISPLAY") {
						continue
					}
					filtered = append(filtered, kv)
				}
				env = filtered
			}
			launchArgs := append(agents.BuildAGYACPSpawnArgs(profile.GeminiHome, ""), "--login")
			launchArgs = append(launchArgs, passthrough...)
			bin := agents.ResolveAGYBinary()
			runErr := runInteractiveCommand(cmd.Context(), bin, launchArgs, env, cmd.InOrStdin(), cmd.OutOrStdout(), cmd.ErrOrStderr())
			agents.SyncAGYSlotTokens(slot)
			return runErr
		},
	}
}

func newAgyAcpCmd() *cobra.Command {
	return &cobra.Command{
		Use:                "acp [-1..-10] [args...]",
		Short:              "Run isolated `agy acp` stdio server for slot 1-10 (t3code profile layout)",
		DisableFlagParsing: true,
		RunE: func(cmd *cobra.Command, args []string) error {
			slot, passthrough, showHelp, err := parseAGYSlotArgs(args)
			if err != nil {
				return err
			}
			if showHelp {
				return cmd.Help()
			}
			profile, env, err := agents.PrepareAGYProfile(slot)
			if err != nil {
				return err
			}
			launchArgs := append(agents.BuildAGYACPSpawnArgs(profile.GeminiHome, ""), passthrough...)
			bin := agents.ResolveAGYBinary()
			return runInteractiveCommand(cmd.Context(), bin, launchArgs, env, cmd.InOrStdin(), cmd.OutOrStdout(), cmd.ErrOrStderr())
		},
	}
}

func newAgyChatCmd() *cobra.Command {
	var slot int
	var resumeID string
	var model string
	var mode string
	var effort string
	var asJSON bool

	cmd := &cobra.Command{
		Use:   "chat [--slot N] [--resume ID] [--model M] [--mode M] [--effort E] [--json] <prompt>",
		Short: "Send a prompt to an isolated AGY slot via the t3code-mode ACP runtime",
		Args:  cobra.MinimumNArgs(1),
		RunE: func(cmd *cobra.Command, args []string) error {
			if slot < 0 || slot > 10 {
				return fmt.Errorf("agy account slot %d out of range [0, 10]", slot)
			}
			wd, _ := os.Getwd()
			prompt := strings.Join(args, " ")
			adapter := agents.NewAGYAdapter()
			defer adapter.Close()

			var reqQuestion func(ctx context.Context, req protocol.QuestionRequestPayload) (protocol.QuestionAnswerArgs, error)
			if !asJSON && isInteractiveTTY(os.Stdin, os.Stderr) {
				reqQuestion = promptTerminalQuestion(cmd.InOrStdin(), cmd.ErrOrStderr())
			}

			res, err := adapter.StartOrSend(cmd.Context(), agents.RunOptions{
				SessionID:           "cli-agy-chat",
				NativeID:            strings.TrimSpace(resumeID),
				WorkDir:             wd,
				Prompt:              prompt,
				AccountSlot:         slot,
				AccountSlotExplicit: cmd.Flags().Changed("slot"),
				Model:               strings.TrimSpace(model),
				Mode:                strings.TrimSpace(mode),
				Effort:              strings.TrimSpace(effort),
				RequestQuestion:     reqQuestion,
			}, func(ev protocol.TranscriptEvent) {
				if asJSON {
					return
				}
				if ev.Kind == "assistant_delta" {
					var p struct {
						Text string `json:"text"`
					}
					if json.Unmarshal(ev.Payload, &p) == nil && p.Text != "" {
						_, _ = io.WriteString(cmd.OutOrStdout(), p.Text)
					}
				}
			})
			if err != nil {
				return err
			}
			if asJSON {
				enc := json.NewEncoder(cmd.OutOrStdout())
				enc.SetIndent("", "  ")
				return enc.Encode(res)
			}
			if res.Summary != "" && !strings.HasSuffix(res.Summary, "\n") {
				_, _ = io.WriteString(cmd.OutOrStdout(), "\n")
			}
			return nil
		},
	}
	cmd.Flags().IntVar(&slot, "slot", 1, "isolated AGY account slot (0=default, 1-10=isolated)")
	cmd.Flags().StringVar(&resumeID, "resume", "", "exact native AGY session ID to resume")
	cmd.Flags().StringVar(&model, "model", "", "model ID to select")
	cmd.Flags().StringVar(&mode, "mode", "approval-required", "permission mode (approval-required|auto-accept-edits|auto|full-access|plan)")
	cmd.Flags().StringVar(&effort, "effort", "", "reasoning effort / thought_level")
	cmd.Flags().BoolVar(&asJSON, "json", false, "output structured RunResult JSON")
	return cmd
}

func promptTerminalQuestion(in io.Reader, out io.Writer) func(ctx context.Context, req protocol.QuestionRequestPayload) (protocol.QuestionAnswerArgs, error) {
	reader := bufio.NewReader(in)
	return func(ctx context.Context, req protocol.QuestionRequestPayload) (protocol.QuestionAnswerArgs, error) {
		fmt.Fprintf(out, "\n[%s] %s\n", req.Header, req.Prompt)
		for i, opt := range req.Options {
			if opt.Description != "" {
				fmt.Fprintf(out, "  %d) %s — %s\n", i+1, opt.Label, opt.Description)
			} else {
				fmt.Fprintf(out, "  %d) %s\n", i+1, opt.Label)
			}
		}
		if req.AllowFreeform {
			fmt.Fprint(out, "Choose option number or type custom answer (empty to cancel): ")
		} else {
			fmt.Fprint(out, "Choose option number (empty to cancel): ")
		}
		lineCh := make(chan string, 1)
		go func() {
			line, _ := reader.ReadString('\n')
			lineCh <- strings.TrimSpace(line)
		}()
		select {
		case <-ctx.Done():
			return protocol.QuestionAnswerArgs{SessionID: req.SessionID, RequestID: req.RequestID, CommandID: req.CommandID, Dismissed: true}, ctx.Err()
		case ans := <-lineCh:
			if ans == "" {
				return protocol.QuestionAnswerArgs{SessionID: req.SessionID, RequestID: req.RequestID, CommandID: req.CommandID, Dismissed: true}, nil
			}
			if idx, err := strconv.Atoi(ans); err == nil && idx >= 1 && idx <= len(req.Options) {
				chosen := req.Options[idx-1]
				return protocol.QuestionAnswerArgs{
					SessionID:         req.SessionID,
					RequestID:         req.RequestID,
					CommandID:         req.CommandID,
					SelectedOptionIDs: []string{chosen.ID},
					Answer:            chosen.Label,
				}, nil
			}
			if req.AllowFreeform {
				return protocol.QuestionAnswerArgs{
					SessionID: req.SessionID,
					RequestID: req.RequestID,
					CommandID: req.CommandID,
					Answer:    ans,
				}, nil
			}
			return protocol.QuestionAnswerArgs{SessionID: req.SessionID, RequestID: req.RequestID, CommandID: req.CommandID, Dismissed: true}, nil
		}
	}
}

func newAgyLogoutCmd() *cobra.Command {
	return &cobra.Command{
		Use:                "logout [-1..-10]",
		Short:              "Sign out an isolated AGY account slot (1-10) via ACP logout",
		DisableFlagParsing: true,
		RunE: func(cmd *cobra.Command, args []string) error {
			slot, _, showHelp, err := parseAGYSlotArgs(args)
			if err != nil {
				return err
			}
			if showHelp {
				return cmd.Help()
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
		Short: "List isolated AGY account slots (1-10) and login status",
		RunE: func(cmd *cobra.Command, _ []string) error {
			slots := agents.ListAGYSlots()
			return printAGYSlots(cmd.OutOrStdout(), slots, asJSON)
		},
	}
	cmd.Flags().BoolVar(&asJSON, "json", false, "output AGY slot status as JSON")
	return cmd
}

func newAgyQuotaCmd() *cobra.Command {
	var refresh bool
	var slot int
	var asJSON bool

	cmd := &cobra.Command{
		Use:   "quota [--refresh] [--slot N] [--json]",
		Short: "Show or refresh quota for isolated AGY account slots",
		RunE: func(cmd *cobra.Command, _ []string) error {
			if slot != 0 && (slot < 1 || slot > 10) {
				return fmt.Errorf("agy account slot %d out of range [1, 10]", slot)
			}
			var slots []protocol.AGYSlotSummary
			if refresh {
				refreshed, err := agents.RefreshAGYQuota(cmd.Context(), slot)
				if err != nil {
					return err
				}
				slots = refreshed
			} else {
				slots = agents.ListAGYSlots()
			}

			if slot > 0 {
				filtered := make([]protocol.AGYSlotSummary, 0, 1)
				for _, s := range slots {
					if s.Slot == slot {
						filtered = append(filtered, s)
					}
				}
				slots = filtered
			}
			return printAGYQuotas(cmd.OutOrStdout(), slots, asJSON)
		},
	}
	cmd.Flags().BoolVar(&refresh, "refresh", false, "probe live quota via agy usage --json")
	cmd.Flags().IntVar(&slot, "slot", 0, "target specific slot (1-10)")
	cmd.Flags().BoolVar(&asJSON, "json", false, "output AGY slot quotas as JSON")
	return cmd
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
	slot = 1
	for i := 0; i < len(args); i++ {
		arg := args[i]
		if arg == "--" {
			passthrough = append(passthrough, args[i+1:]...)
			break
		}
		if (arg == "-h" || arg == "--help") && len(passthrough) == 0 {
			return slot, nil, true, nil
		}
		if parsed, ok, ferr := parseNumericSlotFlag(arg); ferr != nil {
			return 0, nil, false, ferr
		} else if ok {
			slot = parsed
			continue
		}
		if arg == "--slot" {
			if i+1 >= len(args) {
				return 0, nil, false, errors.New("--slot requires a value in [1, 10]")
			}
			i++
			parsed, cerr := parseSlotNumber(args[i])
			if cerr != nil {
				return 0, nil, false, cerr
			}
			slot = parsed
			continue
		}
		if strings.HasPrefix(arg, "--slot=") {
			parsed, cerr := parseSlotNumber(strings.TrimPrefix(arg, "--slot="))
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
	if len(arg) < 2 || arg[0] != '-' || arg[1] == '-' {
		return 0, false, nil
	}
	rest := arg[1:]
	for i := 0; i < len(rest); i++ {
		if rest[i] < '0' || rest[i] > '9' {
			return 0, false, nil
		}
	}
	n, err := parseSlotNumber(rest)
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

func hasGeminiDirArg(args []string) bool {
	for _, a := range args {
		if a == "--gemini_dir" || strings.HasPrefix(a, "--gemini_dir=") {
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

	launchArgs := args
	if !hasGeminiDirArg(args) {
		launchArgs = make([]string, 0, len(args)+2)
		launchArgs = append(launchArgs, "--gemini_dir", profile.GeminiHome)
		launchArgs = append(launchArgs, args...)
	}

	bin := agents.ResolveAGYBinary()
	runErr := runInteractiveCommand(parentCtx, bin, launchArgs, env, stdin, stdout, stderr)
	agents.SyncAGYSlotTokens(slot)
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
	if parentCtx == nil {
		parentCtx = context.Background()
	}
	ctx, stop := signal.NotifyContext(parentCtx, os.Interrupt, syscall.SIGTERM)
	defer stop()

	cmd := exec.CommandContext(ctx, bin, args...)
	cmd.Stdin = stdin
	cmd.Stdout = stdout
	cmd.Stderr = stderr
	if len(env) > 0 {
		cmd.Env = env
	}
	if wd, err := os.Getwd(); err == nil && wd != "" {
		cmd.Dir = wd
	}
	return cmd.Run()
}
