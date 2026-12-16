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
	"sync"
	"syscall"
	"text/tabwriter"
	"time"

	"github.com/dengyie/agent-fleet/internal/node/agents"
	"github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/protocol"
	"github.com/spf13/cobra"
)

func newAgyCmd() *cobra.Command {
	agyCmd := &cobra.Command{
		Use:                "agy [-0..-10] [args...]",
		Short:              "Launch native AGY TUI or manage isolated account slots 0-10",
		DisableFlagParsing: true,
		RunE: func(cmd *cobra.Command, args []string) error {
			slot, passthrough, showHelp, err := parseAGYSlotArgsAllowZero(args)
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
		newAgyAuthCmd(),
		newAgyPolicyCmd(),
		newAgyPermissionsCmd(),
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
			return runAGYLoginInteractive(cmd.Context(), slot, headless, passthrough, cmd.InOrStdin(), cmd.OutOrStdout(), cmd.ErrOrStderr())
		},
	}
}

func runAGYLoginInteractive(
	ctx context.Context,
	slot int,
	headless bool,
	passthrough []string,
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
	runErr := runInteractiveCommand(ctx, bin, launchArgs, env, stdin, stdout, stderr)
	if runErr != nil {
		return runErr
	}
	agents.SyncAGYSlotTokens(slot)
	for _, s := range agents.ListAGYSlots() {
		if s.Slot == slot && s.LoggedIn {
			if s.AccountHint != "" {
				fmt.Fprintf(stderr, "AGY slot %d authenticated (%s)\n", slot, s.AccountHint)
			} else {
				fmt.Fprintf(stderr, "AGY slot %d authenticated\n", slot)
			}
			break
		}
	}
	return nil
}

func newAgyAcpCmd() *cobra.Command {
	return &cobra.Command{
		Use:                "acp [-0..-10] [args...]",
		Short:              "Run isolated `agy acp` stdio server for slot 0-10 (t3code profile layout)",
		DisableFlagParsing: true,
		RunE: func(cmd *cobra.Command, args []string) error {
			slot, passthrough, showHelp, err := parseAGYSlotArgsAllowZero(args)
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

type agyChatCLIOpts struct {
	slot     int
	hasSlot  bool
	resumeID string
	model    string
	mode     string
	effort   string
	asJSON   bool
	prompt   string
	showHelp bool
}

func parseAGYChatArgs(args []string) (agyChatCLIOpts, error) {
	opts := agyChatCLIOpts{
		slot: 1,
		mode: "full-access",
	}
	var promptParts []string
	for i := 0; i < len(args); i++ {
		arg := args[i]
		if arg == "--" {
			promptParts = append(promptParts, args[i+1:]...)
			break
		}
		if (arg == "-h" || arg == "--help") && len(promptParts) == 0 {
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
		case arg == "--resume" || arg == "-r":
			if i+1 >= len(args) {
				return opts, fmt.Errorf("%s requires a session ID", arg)
			}
			i++
			opts.resumeID = strings.TrimSpace(args[i])
		case strings.HasPrefix(arg, "--resume="):
			opts.resumeID = strings.TrimSpace(strings.TrimPrefix(arg, "--resume="))
		case arg == "--model":
			if i+1 >= len(args) {
				return opts, errors.New("--model requires a value")
			}
			i++
			opts.model = strings.TrimSpace(args[i])
		case strings.HasPrefix(arg, "--model="):
			opts.model = strings.TrimSpace(strings.TrimPrefix(arg, "--model="))
		case arg == "--mode":
			if i+1 >= len(args) {
				return opts, errors.New("--mode requires a value")
			}
			i++
			opts.mode = strings.TrimSpace(args[i])
		case strings.HasPrefix(arg, "--mode="):
			opts.mode = strings.TrimSpace(strings.TrimPrefix(arg, "--mode="))
		case arg == "--effort":
			if i+1 >= len(args) {
				return opts, errors.New("--effort requires a value")
			}
			i++
			opts.effort = strings.TrimSpace(args[i])
		case strings.HasPrefix(arg, "--effort="):
			opts.effort = strings.TrimSpace(strings.TrimPrefix(arg, "--effort="))
		case arg == "--json":
			opts.asJSON = true
		case strings.HasPrefix(arg, "--"):
			return opts, fmt.Errorf("unknown flag %q for agy chat", arg)
		default:
			promptParts = append(promptParts, arg)
		}
	}
	opts.prompt = strings.TrimSpace(strings.Join(promptParts, " "))
	if opts.prompt == "" {
		return opts, errors.New("prompt is required (usage: agf agy chat [-0..-10] [--resume ID] [--model M] [--mode M] [--effort E] [--json] <prompt>)")
	}
	return opts, nil
}

func newAgyChatCmd() *cobra.Command {
	return &cobra.Command{
		Use:                "chat [-0..-10] [--slot N] [--resume ID] [--model M] [--mode M] [--effort E] [--json] <prompt>",
		Short:              "Send a prompt to an AGY slot via the t3code-mode ACP runtime",
		DisableFlagParsing: true,
		RunE: func(cmd *cobra.Command, args []string) error {
			opts, err := parseAGYChatArgs(args)
			if err != nil {
				return err
			}
			if opts.showHelp {
				return cmd.Help()
			}
			wd, _ := os.Getwd()
			adapter := agents.NewAGYAdapter()
			defer adapter.Close()

			var reqQuestion func(ctx context.Context, req protocol.QuestionRequestPayload) (protocol.QuestionAnswerArgs, error)
			if !opts.asJSON && isInteractiveTTY(os.Stdin, os.Stderr) {
				reqQuestion = newTerminalQuestionPrompter(cmd.InOrStdin(), cmd.ErrOrStderr())
			}

			var streamedAssistant bool
			var lastEndedWithNL bool
			ensureStderrBreak := func() {
				if streamedAssistant && !lastEndedWithNL {
					_, _ = io.WriteString(cmd.OutOrStdout(), "\n")
					lastEndedWithNL = true
				}
			}

			res, err := adapter.StartOrSend(cmd.Context(), agents.RunOptions{
				SessionID:           "cli-agy-chat",
				NativeID:            opts.resumeID,
				WorkDir:             wd,
				Prompt:              opts.prompt,
				AccountSlot:         opts.slot,
				AccountSlotExplicit: opts.hasSlot,
				Model:               opts.model,
				Mode:                opts.mode,
				Effort:              opts.effort,
				RequestQuestion:     reqQuestion,
			}, func(ev protocol.TranscriptEvent) {
				if opts.asJSON {
					return
				}
				switch ev.Kind {
				case "assistant_delta":
					var p struct {
						Text string `json:"text"`
					}
					if json.Unmarshal(ev.Payload, &p) == nil && p.Text != "" {
						streamedAssistant = true
						lastEndedWithNL = strings.HasSuffix(p.Text, "\n")
						_, _ = io.WriteString(cmd.OutOrStdout(), p.Text)
					}
				case "tool_call", "tool_result":
					var p struct {
						ToolName string `json:"tool_name"`
						Status   string `json:"status"`
						Command  string `json:"command"`
						ExitCode *int   `json:"exit_code"`
					}
					if json.Unmarshal(ev.Payload, &p) == nil {
						ensureStderrBreak()
						label := strings.TrimSpace(p.ToolName)
						if label == "" {
							label = strings.TrimSpace(p.Command)
						}
						if label == "" {
							label = "tool"
						}
						if p.ExitCode != nil {
							fmt.Fprintf(cmd.ErrOrStderr(), "[tool] %s (%s, exit=%d)\n", label, p.Status, *p.ExitCode)
						} else if p.Status != "" {
							fmt.Fprintf(cmd.ErrOrStderr(), "[tool] %s (%s)\n", label, p.Status)
						} else {
							fmt.Fprintf(cmd.ErrOrStderr(), "[tool] %s\n", label)
						}
					}
				case "plan_update":
					var p struct {
						Plan []struct {
							Content string `json:"content"`
							Status  string `json:"status"`
						} `json:"plan"`
					}
					if json.Unmarshal(ev.Payload, &p) == nil && len(p.Plan) > 0 {
						ensureStderrBreak()
						done := 0
						for _, step := range p.Plan {
							if step.Status == "completed" {
								done++
							}
						}
						fmt.Fprintf(cmd.ErrOrStderr(), "[plan] %d/%d completed\n", done, len(p.Plan))
					}
				case "error":
					var p struct {
						Code            string `json:"code"`
						Message         string `json:"message"`
						ResetAt         string `json:"reset_at"`
						VerificationURL string `json:"verification_url"`
					}
					if json.Unmarshal(ev.Payload, &p) == nil && (p.Message != "" || p.Code != "") {
						ensureStderrBreak()
						if p.Code != "" {
							fmt.Fprintf(cmd.ErrOrStderr(), "[error] (%s) %s\n", p.Code, p.Message)
						} else {
							fmt.Fprintf(cmd.ErrOrStderr(), "[error] %s\n", p.Message)
						}
						if p.ResetAt != "" {
							fmt.Fprintf(cmd.ErrOrStderr(), "[error] resets at: %s\n", p.ResetAt)
						}
						if p.VerificationURL != "" {
							fmt.Fprintf(cmd.ErrOrStderr(), "[error] verify: %s\n", p.VerificationURL)
						}
					}
				}
			})
			if err != nil {
				if opts.asJSON {
					fmt.Fprintln(cmd.ErrOrStderr(), "agf: agy chat --json has no interactive approver; permission/question requests fail closed")
				}
				return err
			}
			if opts.asJSON {
				enc := json.NewEncoder(cmd.OutOrStdout())
				enc.SetIndent("", "  ")
				return enc.Encode(res)
			}
			if streamedAssistant && !lastEndedWithNL {
				_, _ = io.WriteString(cmd.OutOrStdout(), "\n")
			}
			if res.NativeID != "" {
				if res.Model != "" {
					fmt.Fprintf(cmd.ErrOrStderr(), "[session: %s | model: %s | slot: %d]\n", res.NativeID, res.Model, res.AccountSlot)
				} else {
					fmt.Fprintf(cmd.ErrOrStderr(), "[session: %s | slot: %d]\n", res.NativeID, res.AccountSlot)
				}
			}
			return nil
		},
	}
}

type terminalQuestionPromptState struct {
	result chan terminalQuestionReadResult
	done   chan struct{}
}

type terminalQuestionReadResult struct {
	line string
	err  error
}

// newTerminalQuestionPrompter uses a single serialized reader goroutine so concurrent or
// sequential prompts never race on bufio.Reader and canceled waits never leak unbounded goroutines.
// Each read is assigned to the prompt that requested it. If cancellation happens while a
// read is in flight, its result is dropped and cannot become a later prompt's answer.
// A generic io.Reader cannot interrupt that read, so after cancellation the next line
// may finish the discarded read and must be entered again for the next question.
func newTerminalQuestionPrompter(in io.Reader, out io.Writer) func(ctx context.Context, req protocol.QuestionRequestPayload) (protocol.QuestionAnswerArgs, error) {
	var startOnce sync.Once
	// admission is a ctx-aware queue: a second concurrent prompt whose own ctx is
	// canceled never blocks behind an in-flight prompt (t3code fail-closed semantics).
	admission := make(chan struct{}, 1)
	admission <- struct{}{}
	requests := make(chan *terminalQuestionPromptState)
	readerDone := make(chan struct{})

	startReader := func() {
		startOnce.Do(func() {
			go func() {
				defer close(readerDone)
				reader := bufio.NewReader(in)
				for state := range requests {
					line, err := reader.ReadString('\n')
					if len(line) > 0 {
						line = strings.TrimSpace(line)
					}
					result := terminalQuestionReadResult{line: line, err: err}
					select {
					case state.result <- result:
					case <-state.done:
					}
					if err != nil {
						return
					}
				}
			}()
		})
	}

	return func(ctx context.Context, req protocol.QuestionRequestPayload) (protocol.QuestionAnswerArgs, error) {
		select {
		case <-admission:
			defer func() { admission <- struct{}{} }()
		case <-ctx.Done():
			return protocol.QuestionAnswerArgs{SessionID: req.SessionID, RequestID: req.RequestID, CommandID: req.CommandID, Dismissed: true}, ctx.Err()
		}
		if err := ctx.Err(); err != nil {
			return protocol.QuestionAnswerArgs{SessionID: req.SessionID, RequestID: req.RequestID, CommandID: req.CommandID, Dismissed: true}, err
		}

		current := &terminalQuestionPromptState{
			result: make(chan terminalQuestionReadResult),
			done:   make(chan struct{}),
		}
		startReader()
		defer close(current.done)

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

		select {
		case requests <- current:
		case <-ctx.Done():
			return protocol.QuestionAnswerArgs{SessionID: req.SessionID, RequestID: req.RequestID, CommandID: req.CommandID, Dismissed: true}, ctx.Err()
		case <-readerDone:
			return protocol.QuestionAnswerArgs{SessionID: req.SessionID, RequestID: req.RequestID, CommandID: req.CommandID, Dismissed: true}, io.EOF
		}

		select {
		case <-ctx.Done():
			return protocol.QuestionAnswerArgs{SessionID: req.SessionID, RequestID: req.RequestID, CommandID: req.CommandID, Dismissed: true}, ctx.Err()
		case read := <-current.result:
			if err := ctx.Err(); err != nil {
				return protocol.QuestionAnswerArgs{SessionID: req.SessionID, RequestID: req.RequestID, CommandID: req.CommandID, Dismissed: true}, err
			}
			if read.err != nil && read.line == "" {
				return protocol.QuestionAnswerArgs{SessionID: req.SessionID, RequestID: req.RequestID, CommandID: req.CommandID, Dismissed: true}, read.err
			}
			ans := read.line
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
