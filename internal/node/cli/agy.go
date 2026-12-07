package cli

import (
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
		newAgyAccountsCmd(),
	)
	return agyCmd
}

func newAgyLoginCmd() *cobra.Command {
	return &cobra.Command{
		Use:                "login [-1..-10] [args...]",
		Short:              "Authenticate an isolated AGY account slot (1-10) via native agy login",
		DisableFlagParsing: true,
		RunE: func(cmd *cobra.Command, args []string) error {
			slot, passthrough, showHelp, err := parseAGYSlotArgs(args)
			if err != nil {
				return err
			}
			if showHelp {
				return cmd.Help()
			}
			fullArgs := append([]string{"login"}, passthrough...)
			return launchNativeAGY(cmd.Context(), slot, fullArgs, cmd.InOrStdin(), cmd.OutOrStdout(), cmd.ErrOrStderr())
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

func launchNativeAGY(
	parentCtx context.Context,
	slot int,
	args []string,
	stdin io.Reader,
	stdout io.Writer,
	stderr io.Writer,
) error {
	env, _, err := agents.BuildAGYSlotEnv(slot)
	if err != nil {
		return err
	}
	bin := resolveEnvBinary("AGF_AGY_BIN", "agy")
	return runInteractiveCommand(parentCtx, bin, args, env, stdin, stdout, stderr)
}

func printAGYSlots(out io.Writer, slots []protocol.AGYSlotSummary, asJSON bool) error {
	if asJSON {
		enc := json.NewEncoder(out)
		enc.SetIndent("", "  ")
		return enc.Encode(slots)
	}

	tw := tabwriter.NewWriter(out, 0, 4, 2, ' ', 0)
	fmt.Fprintln(tw, "SLOT\tLOGGED_IN\tACCOUNT\tHOME_DIR")
	for _, s := range slots {
		account := s.AccountHint
		if account == "" {
			account = "-"
		}
		fmt.Fprintf(tw, "%d\t%v\t%s\t%s\n", s.Slot, s.LoggedIn, account, s.HomeDir)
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
