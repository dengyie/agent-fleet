package cli

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"strconv"
	"strings"
	"sync"

	"github.com/dengyie/agent-fleet/internal/node/agents"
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
