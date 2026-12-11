package cli

import (
	"bufio"
	"fmt"
	"io"
	"os"
	"strings"

	"github.com/dengyie/agent-fleet/internal/node/agents"
	"github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/protocol"
	"github.com/spf13/cobra"
)

func isInteractiveTTY(in *os.File, out *os.File) bool {
	if in == nil || out == nil {
		return false
	}
	inInfo, err := in.Stat()
	if err != nil || (inInfo.Mode()&os.ModeCharDevice) == 0 {
		return false
	}
	outInfo, err := out.Stat()
	if err != nil || (outInfo.Mode()&os.ModeCharDevice) == 0 {
		return false
	}
	return true
}

func runInteractiveMenu(
	cmd *cobra.Command,
	in io.Reader,
	out io.Writer,
	cfgPath string,
	authPath string,
	proxyMode string,
	info BuildInfo,
) error {
	scanner := bufio.NewScanner(in)
	prompt := func(label string) (string, bool) {
		fmt.Fprint(out, label)
		if !scanner.Scan() {
			return "", false
		}
		return strings.TrimSpace(scanner.Text()), true
	}

	for {
		fmt.Fprintf(out, "\n=== Agent Fleet 控制台 (agf %s) ===\n", info.Version)
		fmt.Fprintln(out, "  1. AGY 账号与启动 (槽位 0-10 / login / logout / quota / auto)")
		fmt.Fprintln(out, "  2. 启动 Claude Code")
		fmt.Fprintln(out, "  3. 启动 Codex")
		fmt.Fprintln(out, "  4. 启动 ZCode")
		fmt.Fprintln(out, "  5. 启动 Hermes")
		fmt.Fprintln(out, "  6. 状态与诊断 (Status & Doctor)")
		fmt.Fprintln(out, "  7. 登录 Hub / 节点初始化 (Login / Node Init)")
		fmt.Fprintln(out, "  8. 检查并升级 agf (Upgrade)")
		fmt.Fprintln(out, "  0. 退出 (Exit)")

		choice, ok := prompt("请输入选项编号 [0-8]: ")
		if !ok {
			return nil
		}

		switch strings.ToLower(choice) {
		case "0", "q", "quit", "exit":
			fmt.Fprintln(out, "已退出。")
			return nil

		case "1":
			slots := agents.ListAGYSlots()
			slotByNum := make(map[int]protocol.AGYSlotSummary, len(slots))
			fmt.Fprintln(out, "\nAGY 账号槽位状态:")
			for _, s := range slots {
				slotByNum[s.Slot] = s
				state := "未登录"
				if s.LoggedIn {
					if s.AccountHint != "" {
						state = "已登录 (" + s.AccountHint + ")"
					} else {
						state = "已登录"
					}
				}
				extra := ""
				if s.RotationGroup != "" {
					extra += " [组:" + s.RotationGroup + "]"
				}
				if s.Quota != nil && (s.Quota.Gemini5h != nil || s.Quota.Claude5h != nil) {
					extra += fmt.Sprintf(" Gemini:%s Claude:%s", formatQuotaPair(s.Quota.Gemini5h, s.Quota.GeminiWeekly), formatQuotaPair(s.Quota.Claude5h, s.Quota.ClaudeWeekly))
				}
				fmt.Fprintf(out, "  [%s] %s%s\n", formatAGYSlotLabel(s.Slot), state, extra)
			}
			slotInput, ok := prompt("输入槽位 [0-10, 默认 1] 或指令 (auto / login N / logout N / refresh): ")
			if !ok {
				return nil
			}
			lower := strings.ToLower(strings.TrimSpace(slotInput))
			switch {
			case lower == "refresh":
				refreshed, err := agents.RefreshAGYQuota(cmd.Context(), 0)
				if err != nil {
					fmt.Fprintf(out, "刷新额度失败: %v\n", err)
					continue
				}
				_ = printAGYQuotas(out, refreshed, false)
				continue
			case lower == "auto":
				best, err := agents.SelectBestAGYSlot(agents.DefaultAGYRotationGroup, "")
				if err != nil {
					fmt.Fprintf(out, "自动选号失败: %v\n", err)
					continue
				}
				return launchNativeAGY(cmd.Context(), best, nil, cmd.InOrStdin(), cmd.OutOrStdout(), cmd.ErrOrStderr())
			case strings.HasPrefix(lower, "login"):
				fields := strings.Fields(lower)
				targetSlot := 1
				if len(fields) >= 2 {
					parsed, err := parseSlotNumber(fields[1])
					if err != nil {
						fmt.Fprintf(out, "错误: %v\n", err)
						continue
					}
					targetSlot = parsed
				}
				if err := runAGYLoginInteractive(cmd.Context(), targetSlot, false, nil, cmd.InOrStdin(), cmd.OutOrStdout(), cmd.ErrOrStderr()); err != nil {
					fmt.Fprintf(out, "登录失败: %v\n", err)
				}
				continue
			case strings.HasPrefix(lower, "logout"):
				fields := strings.Fields(lower)
				if len(fields) < 2 {
					fmt.Fprintln(out, "用法: logout <1-10>")
					continue
				}
				targetSlot, err := parseSlotNumber(fields[1])
				if err != nil {
					fmt.Fprintf(out, "错误: %v\n", err)
					continue
				}
				if err := agents.NewAGYLoginManager().Logout(cmd.Context(), targetSlot); err != nil {
					fmt.Fprintf(out, "登出失败: %v\n", err)
				} else {
					fmt.Fprintf(out, "已登出 AGY 槽位 %d\n", targetSlot)
				}
				continue
			}

			slot := 1
			if slotInput != "" {
				parsed, err := parseSlotNumberAllowZero(slotInput)
				if err != nil {
					fmt.Fprintf(out, "错误: %v\n", err)
					continue
				}
				slot = parsed
			}
			if slot >= 1 && !slotByNum[slot].LoggedIn {
				yn, ok := prompt(fmt.Sprintf("槽位 %d 尚未登录，是否先执行 `agy acp --login`? [Y/n]: ", slot))
				if !ok {
					return nil
				}
				if yn == "" || strings.EqualFold(yn, "y") || strings.EqualFold(yn, "yes") {
					if err := runAGYLoginInteractive(cmd.Context(), slot, false, nil, cmd.InOrStdin(), cmd.OutOrStdout(), cmd.ErrOrStderr()); err != nil {
						fmt.Fprintf(out, "登录失败: %v\n", err)
						continue
					}
				}
			}
			return launchNativeAGY(cmd.Context(), slot, nil, cmd.InOrStdin(), cmd.OutOrStdout(), cmd.ErrOrStderr())

		case "2":
			return runInteractiveCommand(cmd.Context(), resolveEnvBinary("AGF_CLAUDE_BIN", "claude"), nil, nil, cmd.InOrStdin(), cmd.OutOrStdout(), cmd.ErrOrStderr())

		case "3":
			return runInteractiveCommand(cmd.Context(), resolveEnvBinary("AGF_CODEX_BIN", "codex"), nil, nil, cmd.InOrStdin(), cmd.OutOrStdout(), cmd.ErrOrStderr())

		case "4":
			return runInteractiveCommand(cmd.Context(), resolveEnvBinary("AGF_ZCODE_BIN", "zcode"), nil, nil, cmd.InOrStdin(), cmd.OutOrStdout(), cmd.ErrOrStderr())

		case "5":
			return runInteractiveCommand(cmd.Context(), resolveEnvBinary("AGF_HERMES_BIN", "hermes"), nil, nil, cmd.InOrStdin(), cmd.OutOrStdout(), cmd.ErrOrStderr())

		case "6":
			mode := resolveProxyMode(proxyMode, cfgPath)
			if err := RunStatus(cmd.Context(), cfgPath, authPath, mode, out); err != nil {
				fmt.Fprintf(out, "状态查询失败: %v\n", err)
			}
			fmt.Fprintln(out, "\n=== Node Doctor ===")
			if err := RunDoctor(cmd.Context(), cfgPath, out); err != nil {
				fmt.Fprintf(out, "诊断结果: %v\n", err)
			}

		case "7":
			sub, ok := prompt("请选择操作: 1) 登录 Hub (login)  2) 初始化节点 (node init) [1/2]: ")
			if !ok {
				return nil
			}
			switch sub {
			case "1":
				hubURL := resolveHubURL("", cfgPath, authPath)
				if hubURL == "" {
					hubURL, ok = prompt("请输入 Hub URL (例如 https://fleet.example.com): ")
					if !ok {
						return nil
					}
				}
				if err := RunLogin(cmd.Context(), hubURL, authPath, resolveProxyMode(proxyMode, cfgPath), out); err != nil {
					fmt.Fprintf(out, "登录失败: %v\n", err)
				}
			case "2":
				hubURL := resolveHubURL("", cfgPath, authPath)
				if hubURL == "" {
					hubURL, ok = prompt("请输入 Hub URL: ")
					if !ok {
						return nil
					}
				}
				token, ok := prompt("请输入节点注册 Token: ")
				if !ok {
					return nil
				}
				name, ok := prompt("请输入节点名称 (留空使用主机名): ")
				if !ok {
					return nil
				}
				projRaw, ok := prompt("请输入允许的项目 (name=path 或 path，多个用逗号分隔，可留空): ")
				if !ok {
					return nil
				}
				var projects []config.ProjectConfig
				if projRaw != "" {
					for _, part := range strings.Split(projRaw, ",") {
						part = strings.TrimSpace(part)
						if part == "" {
							continue
						}
						p, err := ParseProjectFlag(part)
						if err != nil {
							fmt.Fprintf(out, "项目参数无效: %v\n", err)
							projects = nil
							break
						}
						projects = append(projects, p)
					}
				}
				if err := RunNodeInit(cmd.Context(), hubURL, token, name, cfgPath, projects); err != nil {
					fmt.Fprintf(out, "节点初始化失败: %v\n", err)
				}
			default:
				fmt.Fprintln(out, "已取消。")
			}

		case "8":
			if err := runUpgrade(cmd.Context(), cfgPath, authPath, proxyMode, "", "", "", info.Version, false, out); err != nil {
				fmt.Fprintf(out, "升级失败: %v\n", err)
			}

		default:
			fmt.Fprintln(out, "无效选项，请输入 0-8。")
		}
	}
}
