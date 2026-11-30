# `agf` 本机 Agent CLI

`agf` 将本机 Agent 接到用户当前终端，复用 Runner 配置、Supervisor 进程所有权、
RunnerCapture、SessionBridge 和加密 spool。浏览器通过[原生会话 HTTP API](native-session-api.md)
读取和控制已验证会话；Hub 不执行本地 CLI，节点凭据不替代 operator 授权。
架构见 [Agent 能力分层](agent-capability-architecture.md)，验证状态见
[CLI 验收记录](superpowers/plans/2026-11-29-agent-fleet-cli-acceptance.md)。

当前 Claude Code、Codex、Pi、ZCode、Hermes 仍提供本机终端启动。新增统一的登录、状态和版本
动作；Agy 的 `agf agy` / `agf agy use` 使用现有公开 HTTP API → Runner → ACP 原生任务链，
账号、历史、审批与网页共用。它不会将 ACP JSON-RPC 服务直接当作 TTY，也不会触碰本机默认 Agy 账号。
实现与验证计划见 [统一 CLI 实施记录](superpowers/plans/2026-11-30-agf-auth-use.md)。

## 登录、账号和使用

| 命令 | 行为 |
|---|---|
| `agf claude login` | 在当前终端运行官方 `claude auth login` |
| `agf codex login` | 在当前终端运行官方 `codex login`；可加 `--device-auth` |
| `agf claude status` / `agf codex status` | 有界调用原生认证状态，输出 authenticated / signed_out / unknown，退出码分别为 0 / 1 / 69；不输出凭据或邮箱 |
| `agf claude info` / `agf codex info` / `agf agy info` | 检查本机可执行文件和版本，不发起授权 |
| `agf claude` / `agf codex` | 原有本机受管交互；`use` 是显式别名，仍要求已注册项目 |
| `agf agy login --profile second` | 创建或选择网页同名独立账号，再由节点执行原生 ACP Google 登录 |
| `agf agy accounts` / `agf agy status` | 查看当前管理员在目标节点的账号目录 |
| `agf agy status --profile second` | 查看指定独立账号真实状态；目录存在不等于 ready |
| `agf agy use --profile second -- "检查测试"` | 提交绑定该账号的原生任务；默认等待并向 stderr 输出有游标的事件 JSON |
| `agf agy use --profile second --detach -- "检查测试"` | 任务受理后返回 task_id，后续在网页跟进 |

Mac / Windows 使用相同参数。`info`、`status`、`login` 均可加 `--json`；stdout 只保留最终
JSON 回执，认证交互和任务事件写 stderr。所有错误都不回显原始 argv、HTTP 错误正文或配置。
Claude/Codex 使用当前本机原生登录，保留各自的 `CLAUDE_CONFIG_DIR` / `CODEX_HOME` 选择；
其 `login` 可能改变该原生账号。本版本只对 Agy 提供多个独立账号，不对其它家族承诺多账号隔离。
Pi/ZCode/Hermes 可用 `agf run <family>` 和 `agf run <family> info`，未验证的原生登录命令明确拒绝。

### 添加第二个 Agy 账号

在已经安装 Fleet 客户端的本机终端执行：

```sh
agf agy login --profile second
agf agy status --profile second
# 在已注册项目目录中使用；也可显式传 --project <注册项目名>
agf agy use --profile second -- "检查当前项目的测试，并说明结果"
```

Hub 地址和目标节点默认从本机 `~/.config/agent-fleet/runner.yaml` 的 `hub`、`machine` 读取；
只读有界路由元数据，不打开该文件引用的节点凭据或 agent env_file。可用 `--hub`、`--machine`
覆盖；`--operator` 是 Fleet 管理员邮箱，省略时交互输入，Fleet 密码始终隐藏输入。原生 Google
授权链接由用户手动打开，选择第二个 Google 账号，再把本次授权结果粘贴回终端隐藏输入。
不自动打开浏览器、授权、导入默认凭据或调用模型；只有 `use` 显式执行任务。

`--profile` 是网页账号标签，不是本地目录。它在当前管理员、Hub 和节点范围内匹配；重名时返回
`profile_ambiguous_use_account_id`，改用 `--account pa_...` 精确选择。未指定 profile 的登录会提示
输入名称；`use` 在仅有一个显式账号时选它，否则提示选择。任何情况下都不回退到原生默认账号。
已有 ready 账号的普通 `login` 只显示状态；需要重试/重新授权时显式指定新 `--client-token`。

并发创建同名 profile 使用稳定的创建 token，复用现有 SQLite 幂等记录，只创建一个账号。命令在
写操作前打印 `client_token`，结果未知时用相同管理员、参数和 token 重试。登录和任务不会隐式
重排队；Google 回执仍绑定原 `login_command_id`，终态失败不会自动新开登录。主动取消示例：

```sh
agf agy cancel-login --profile second --login-command-id cmd_<原流程ID> --client-token cancel-second-001
```

`use` 每次创建一个原生任务，提示最多 2000 字。当前目录匹配唯一注册项目，或使用 `--project`。
默认等待上限 30 分钟；Ctrl-C 退出 130，仅结束本机等待，已接受的任务仍在节点运行。需要审批时
按终端提示到网页处理；本版本不提供 Agy 原生 TUI 或在终端回答权限问题。完成任务后可以在网页
继续同一原生会话。CLI 事件按 Hub ingestion cursor 顺序展示，保留相同文本的不同事件；任务终态
只证明任务结果，不能保证随后到达的所有历史已全部上传。回执 `capture=retained_events_at_read_time`
明确这一边界。重新执行原参数及 token 可恢复任务，并重新显示保留历史。

`status`/`accounts` 和正常 ready 检查不启动 Google 登录；登录、更新、帮助、版本测试不调用模型。
真实双账号 Google 授权和真实模型结果需用户主动验收。CLI/网页复用
[原账号 API、安全隔离与状态语义](native-provider-accounts.md)。

## 命令与参数

```text
agf claude [Fleet options] [--] [Claude options]
agf codex  [Fleet options] [--] [Codex options]
agf agy    [Fleet options] [--] [AGY options]
agf run <family> [Fleet options] [--] [provider options]
agf doctor [--config PATH] [--json]
agf session show <session-id> [--config PATH] [--json]
agf session stop <session-id> [--config PATH] [--json]
```

`claude` 规范化为 `claude_code`。Fleet 参数必须写在第一个 `--` 前：

| 参数 | 契约 |
|---|---|
| `--config PATH` | 节点 Runner 配置；默认 `~/.config/agent-fleet/runner.yaml` |
| `--mode managed\|local-only` | 默认 managed；local-only 必须显式选择 |
| `--project NAME` | 选择已注册项目，当前目录仍须位于该项目内 |
| `--json` | 最终回执单独写 stdout；Agent 终端输出和启动回执写 stderr |
| `--no-capture` | local-only 的别名；与显式 managed 冲突时退出 64 |
| `--session-id ID` | 预留本机恢复入口；本版本拒绝执行，返回 `native_session_unbound` |

默认 managed 要求 `supervisor.enabled` 和 manifest 目录已配置，cwd 必须位于一个已注册
项目内。零个匹配返回 `project_unregistered`；多个匹配须用 `--project` 消除歧义。
缺少 managed 配置返回 `managed_config_unavailable`，不会静默降级。
local-only 不读取 Runner/Hub 凭据，不创建 Fleet 会话、spool 或原生绑定；同时传
`--config`、`--project` 或 `--session-id` 会被拒绝。

provider 参数按 `agent_profiles.py` 的明确允许列表验证，最多 128 项、每项 4096
字符、合计 32768 UTF-8 字节。当前允许模型及少量原生权限/终端选项；未知选项、
短参数拼接绕过、配置/home/profile/credential 覆盖和自由 resume/session 选择均返回
`invalid_provider_option`。不回显原参数。中文、空格、换行及代码中的 shell 符号保持
原始 argv；执行使用 `shell=False`。若提示文本本身以 `-` 开头或等于原生子命令，需加
第二个 provider 级 `--`，例如 `agf codex -- -- "--explain this flag"`。

## 节点配置与启动 SOP

交互命令与 Runner 的 batch/print 命令分开。注册表原始默认 batch 命令可映射到明确的
交互入口；自定义 batch wrapper 必须另外配置 `interactive_command`，否则返回
`interactive_command_required`。显式 `command: null` 不回退到默认执行器；
`interactive_command: null` 禁用交互入口。示例中的路径由节点管理员配置：

```yaml
agents:
  claude_code:
    command: ["claude", "-p", "--verbose", "--output-format", "stream-json", "{instruction}"]
    interactive_command: ["claude"]
```

`bin/agf`、`bin/agf.cmd` 和 `tools/interactive/` 属于**签名客户端**发布闭包。
包装器唯一源码位于 `tools/client_bin/`，随既有后端 `tools` 目录部署；Hub 生成签名客户端时将这两项映射为 `bin/agf` 和 `bin/agf.cmd`，不增加后端顶层目录。源树、部署树和安装后客户端的文件哈希闭包相同；也不自动修改系统或用户 PATH。

macOS/Linux 已安装客户端可直接从 current 运行：

```sh
python3 "$HOME/.local/share/agent-fleet/client/current/tools/agf.py" doctor --json
cd /path/to/registered/project
"$HOME/.local/share/agent-fleet/client/current/bin/agf" claude
```

需要稳定 `agf` 命令时，用户可将当前签名版本中的 wrapper 复制到客户端的 `bin`，再把
该目录加入用户 PATH。位于 `client/bin` 的 wrapper 跟随 `current/tools/agf.py`；位于
某个 `release/bin` 的 wrapper 固定使用该 release。它们不会按当前工作目录搜索代码。

Windows 先核对现有客户端安装布局。具有 `current` 的安装可在 PowerShell 中显式运行：

```powershell
$FleetClient = Join-Path $HOME '.local\share\agent-fleet\client'
py -3 -X utf8 "$FleetClient\current\tools\agf.py" doctor --json
Set-Location 'C:\path\to\registered\project'
& "$FleetClient\current\bin\agf.cmd" claude
```

Windows 也存在由现有启动器直接选择 release、没有 `current` 链接的安装布局。
此时将 `<selected-version>` 替换为节点已验证的签名客户端版本，显式运行该版本：

```powershell
$FleetClient = Join-Path $HOME '.local\share\agent-fleet\client'
$FleetRelease = Join-Path $FleetClient 'releases\<selected-version>'
py -3 -X utf8 "$FleetRelease\tools\agf.py" doctor --json
Set-Location 'C:\path\to\registered\project'
& "$FleetRelease\bin\agf.cmd" claude
```

把 `$FleetRelease\bin` 加入 PATH 会固定使用该版本；升级或回滚后需要显式调整。
只有存在 `current` 的布局，复制到 `client/bin` 的 wrapper 才能通过 `current` 跟随版本。
本次不声称安装器已自动安装可随升级切换的 wrapper；签名客户端发布后须验证实际安装入口。

`agf.cmd` 默认使用 `py -3 -X utf8`，解释器必须已装 Fleet 依赖。若节点现有 Fleet 服务
使用独立 Python（例如 Conda），先在 PowerShell 设置 `$env:AGF_PYTHON = 'C:\path\to\python.exe'`，
包装器便直接调用这个解释器；值仅为可执行文件路径，不包含额外参数。可用
`[Environment]::SetEnvironmentVariable('AGF_PYTHON', $env:AGF_PYTHON, 'User')` 保存到用户环境，
再打开新终端。配置不会启动 Agent 或登录。包装器支持带空格/中文的安装目录；批处理入口仍受调用方
`cmd.exe` 语法影响。需要程序化传递任意文本时，直接用 Python 入口和参数数组。
实际 Agent 启动禁止 `.cmd/.bat`；Windows 已知 Codex/Claude/Pi npm 布局解析成原生 exe
或 `node.exe + 固定包内 JS`。其他自定义安装须配置原生执行器或 Node 脚本。

POSIX 使用独立的受管 PTY 前台进程组并恢复终端状态。Windows 使用 ConPTY 和 owned
Job Object；Ctrl-C 通过 ConPTY 输入流写入 ETX (`0x03`)，不向无关控制台广播信号。
终端不支持、前台条件不满足或清理无法确认时返回有界失败。

## 回执与退出码

启动回执表示本次启动已受理，`phase="started"`，尚无退出结果。managed ID 为
`runner_<machine-hash16>_cli_<hex32>`，机器散列与现有 Runner 命名空间一致。
启动回执在终端接管前写 stderr：

```json
{"ok":true,"phase":"started","session_id":"runner_0123456789abcdef_cli_0123456789abcdef0123456789abcdef","agent_family":"claude_code","mode":"managed","capture":"pending_native_identity","agent_exit_code":null,"exit_code":null,"cwd_project":"agent-fleet"}
```

最终回执 `phase="finished"`。`agent_exit_code` 保留原始 Agent 结果，`exit_code` 是
agf 的有效退出结果。只有最终无错误且退出码为 0 时 `ok=true`。例如原生 Agent 成功，
上传响应尚未确认：

```json
{"ok":false,"phase":"finished","session_id":"runner_0123456789abcdef_cli_0123456789abcdef0123456789abcdef","agent_family":"claude_code","mode":"managed","capture":"pending_upload","agent_exit_code":0,"exit_code":74,"reason":"capture_pending","cwd_project":"agent-fleet"}
```

| 结果 | 进程退出码与含义 |
|---|---|
| 正常结束且采集无错误 | 0；capture 可为 `native_bound`、`pending_native_identity`，local-only 为 `disabled` |
| Agent 非零退出 | 保留 Agent 的非零结果，即使上传同时未确认；负信号码映射为 shell 的 `128 + signal` |
| Agent 成功但采集失败/待确认 | 74；`capture_failed`/`capture_pending`，不把未确认上传描述成成功 |
| 参数/选项错误 | 64；固定错误码，不含原参数 |
| managed 配置/项目准入失败 | 65 |
| 不支持、无法启动或控制 | 69；如 `provider_executable_missing`、`native_session_unbound` |

启动前错误使用 `{"ok":false,"error":"固定错误码"}`。`--json` 模式 stdout 只有最终
JSON 结果，不混入 Agent 终端输出。回执不含原始 argv、凭据或原生文件路径。

## 原生身份、采集和网页续聊

| 本次 `agf` 新启动 | 精确原生绑定 | 网页后续消息 |
|---|---|---|
| Claude Code | 预留 UUID；验证同 ID、cwd 的原生 JSONL | 终端结束且身份、捕获及 Supervisor 权限均满足时可精确续聊 |
| Pi | 预留精确 JSONL 路径；验证原生 session header/cwd | 同上；沿用原生 provider/model |
| Codex | 新终端没有可靠的原生 ID 握手，保持 unbound | 只读，不以最新文件猜测；既有 Runner 精确续聊不受影响 |
| ZCode / Hermes | 本版本没有交互终端身份绑定适配器 | 只读；既有 Runner/桌面桥能力沿原独立路径 |
| Agy | 公开 HTTP 原生任务 → Runner → ACP；显式账号绑定 | 与网页原生任务相同；审批和后续轮次在网页处理 |

此处“只读”指消息投递能力；可确认所有权的进程仍受本机 Supervisor 生命周期管理。
活动交互终端不接受网页 stdin 注入，消息操作返回 `session_busy`；未绑定身份返回
`native_session_unbound`。本机 `--session-id` 当前拒绝启动，不能将它视为网页精确续聊
的替代入口。网页普通消息的 `client_token` 幂等恢复、ACP 的独立
`request_id/client_token` 回答协议均保留。

PTY/ConPTY 字节经增量 UTF-8 解码后，以最多 **16 Ki 字符**的完整逻辑行脱敏。
超界整行丢弃直到换行，写 `policy_signal`/`source_overflow` 并标记采集失败；不会把
可能包含凭据的剩余片段作为正常内容上传。终端文本进入 `source_record`，标记
`capture_quality=best_effort`，不伪装为 `assistant_message`，不从终端画面重建隐藏推理。

Claude/Pi 已绑定的原生 JSONL 复用现有 tailer：单行上限 16 MiB，每轮读取预算 4 MiB；
开始读取的完整行可越过该轮预算边界。稳定 source-byte row 身份生成原生事件 ID，
checkpoint 写入失败后重读仍由原事件 ID 与 Hub receipt 去重。超界行跨轮次时，恢复读取先验证换行边界并继续有界丢弃，直到下一条完整记录；不会把超界行尾部解释为新消息。源文件发生不可信变化时
保留明确失败，不猜测另一份历史。常驻原生扫描通过私有绑定记录汇入同一 Fleet 会话，
避免交互采集与历史扫描各建一条会话。公开事件身份仍是 Hub ingestion cursor。

对已绑定原生身份的 `agf` 会话，网页后续每一轮也以该原生 transcript 作为唯一的
规范化 user/assistant/tool 来源。续聊 worker 的 stdout 仅写 source record，不再生成
第二份规范化消息，也不预先插入一条合成的用户消息。因此原生归档延迟到达或 checkpoint
重放仍保持同一事件身份。连续发送两次相同正文、得到两次相同回答，属于两轮有效对话，
必须保留两组消息和各自工具事件；不能用文本相等、时间戳或 vendor sequence 去掉其中一轮。
尚未读到的原生内容保持待同步状态，不以 stdout 的文本猜测替代。

上传复用 RunnerCapture 的加密 spool、有限轮次 ACK 和离线重放；交互传输设 3 秒预算，
结束时有 3 秒的最终 flush 预算。预算阻止无限开启新批次，仍需完成在途调用与 ACK
持久化；自定义传输若不遵守 deadline，不属于硬实时保证。响应丢失留下
`pending_upload`，后续现有 replay 仅上传保存事件，不重新启动 Agent。

## 诊断、停止与恢复

`agf doctor` 只读检查配置、cwd 注册、命令是否可解析、终端能力、原生目录、spool key
权限和客户端回执文件。回执文件“存在”不代表进程存活；诊断不启动 Agent、不登录、
不发送 Hub 命令。`fleet-client --json status` 的 `agf` 对象分别报告固定
`bin` wrapper、`current/bin` wrapper 和 `current/tools/agf.py` 是否存在。
这几个字段检查固定布局中的文件存在性；没有 `current` 的 Windows 安装应另外检查
所选 release 的入口，不能由这些字段为 false 推断该 release 没有安装 `agf`。

`agf session show` 有界读取原 manifest，只返回允许字段；`stop` 在核对本机、会话 ID
与 `launch_origin=agf` 后委托现有 Supervisor。网页停止仍须 operator 授权和签名队列。
失去回执或状态未知时先读取现有记录，不以相同会话 ID 再次启动进程。

回滚沿用签名客户端既有机制：具有链接布局的节点使用 `current/previous`；Windows
直接选择 release 的节点按原有启动器切回保留版本。先结束交互进程并保留 manifest、spool、
原生 transcript 和所需旧 release，再执行既有客户端回滚 SOP。不得用删除历史或密钥
代替恢复。测试入口、未覆盖边界和平台验收步骤见[验收记录](superpowers/plans/2026-11-29-agent-fleet-cli-acceptance.md)。
