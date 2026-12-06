# `agf` 本机 Agent CLI

AGY 原生入口的实现与验收见 [原生终端计划](superpowers/plans/2026-12-06-agy-native-terminal.md)。
本节描述原生入口的当前实现；本机预览安装、正式签名发布和真实账号验收分别记录，以该计划的交付记录为准。

`agf` 将本机 Agent 接到用户当前终端。AGY 的普通入口启动原生 `agy`，由 AGY 处理输入、
输出、快捷键、模型选择、工具审批和模型请求；AGF 在启动前选择账号和设置环境，并在旁路读取原生历史。
普通入口保留当前工作目录，无需登记项目，也不自动创建 worktree。
显式 `chat`、`resume` 和 `use` 保留旧 Fleet ACP 工作流；它们的账号认证和会话与原生终端分开。
其它 Agent 的受管入口仍复用 Supervisor、RunnerCapture、SessionBridge 和加密 spool。
架构见 [Agent 能力分层](agent-capability-architecture.md)。

直接在终端运行 `agf`，显示中文编号操作菜单：使用 AGY/Claude Code/Codex、查看状态、
登录或切换 Fleet 账号、查看 AGY 账号、本机会话和配置检查。输入编号执行；`q`、回车或
Ctrl-C 取消。非交互输入时只显示帮助，不启动任何操作。默认状态、登录、检查、会话及任务
回执均为可读文本；脚本请显式加 `--json` 保留原结构化回执。

## Fleet 登录（先登录一次）

```sh
agf login                         # 已登录则复用；否则打开 Fleet 网页授权
agf login --add                   # 添加另一个 Fleet 用户，保留已有登录
agf login --select                # 按编号切换已保存账号，先向 Hub 复核身份
agf login --user user@example.com # 切换本机已保存账号，不打开浏览器
agf login --method password       # 改用 Fleet 用户名/邮箱与隐藏密码
agf login --method password --operator mango
agf login --no-browser            # SSH/无桌面时显示地址，在另一台设备打开
agf status                        # Fleet 多用户、节点账号与本机客户端详情
agf status --json                 # 稳定机器可读 DTO
agf status --user user@example.com # 查看已保存账号，不改变当前登录
agf whoami                        # 向 Hub 验证当前身份
agf logout                        # 仅退出当前 CLI 账号，其余保留
agf logout --all                  # 退出当前 Hub 所有已保存的 CLI 账号
```

以上命令均支持 `--hub https://fleet.example.com`、`--config PATH`、`--json`。
省略 Hub 时读取 runner.yaml 的 hub。浏览器方式打开一次 Fleet 授权页，5 分钟有效；在 Fleet
网页登录后，授权页显示当前浏览器实际登录账号的头像、昵称和邮箱，点击目标账号即可完成授权，不要求输入确认码。
网页登录和密码登录都使用现有 Fleet account/operator 身份；普通用户可登录，但 Agy 管理仍需管理员。

本机登录态按规范化 Hub origin 隔离，默认目录为 `~/.config/agent-fleet/cli-auth/`，可用
`AGF_AUTH_DIR` 显式选择另一个私有目录。只保存可撤销的 CLI 会话凭据及未完成授权秘密，
不保存密码。POSIX 目录/文件要求 0700/0600；Windows 使用私有 NTFS DACL，拒绝重解析点、
硬链接和非私有凭据文件。损坏或不支持的记录版本返回有界错误，不会悄悄覆盖。

Agy 的 accounts/status/login/use 命令复用此登录态，命令结束不会退出 Fleet。未登录或
会话失效时返回 `fleet_login_required`，提示 `agf login`，不会再次询问 Fleet 密码。
Agy 的 `--operator` 仅校验当前 Fleet 邮箱或 user ID；用户名选择请放在 `agf login --method password`。
`agf claude login`、`agf codex login`、`agf agy login` 仍分别处理原生提供商登录。

浏览器授权前会原子保存 pending secret。Ctrl-C 或网络回执丢失后，重跑 `agf login` 恢复
原请求；授权已完成时恢复同一个 session，不重复创建。过期/撤销返回
`fleet_login_expired_run_again`，重新执行命令开启新流程。`agf logout` 同时取消 pending 授权，
撤销已激活会话；网络结果未知时保留本地记录以便重试。添加或切换不同账号时保留其他 CLI 会话；同一用户重新登录成功后撤销其旧 CLI 会话。
若旧会话撤销结果未知，明确提示去网页账号设置处理。账号停用、改密、网页撤销对 CLI 同样生效。


本机每个 Hub 最多保存 16 个独立 Fleet 用户。添加账号使用 `agf login --add`，在浏览器登录
目标用户后点击其头像；管理员不能用用户目录代替别人的登录。已有账号使用
`agf login --user 邮箱或ID` 切换，先复核会话，再原子保存选择，不创建新 session。
账号已撤销或网络不可用时保留原选择，错误不会触发浏览器。
`agf logout` 退出当前账号且不自动切换为另一个用户；`--all` 逐个撤销，响应未知的凭据保留供重试。

CLI 私有记录 v2 保存多个 `{token,user}` 与当前 `token`，仍按 Hub origin 隔离，文件最多 32 KiB。
v1 单账号首次成功登录/切换时原子升级，保留原 token；只读 status/whoami 不升级。
损坏/未来版本、重复账号或 token、当前 token 无对应账号时拒绝且不覆盖；迁移写入失败保留旧文件。
旧版 CLI 无法读 v2；如回退客户端，保留此文件并重新升级到支持 v2 的客户端，勿删除登录记录。

### Fleet CLI 授权 HTTP 契约

所有 POST 使用配置的精确 `Origin` 和 JSON；HTTPS 生产入口、loopback HTTP 测试入口。
runner/node/ingest/supervisor 凭据不接受为账号身份。页面和 API 均 `Cache-Control: no-store`。

| 接口 | 请求 | 响应 |
|---|---|---|
| `GET /api/accounts/cli/authorize?grant=<opaque-grant>` | 无 | 独立授权 HTML；严格 CSP、禁止嵌入、无引用来源 |
| `POST /api/accounts/cli/start` | `{"device_secret":"<32随机字节的43位base64url>"}` | `{"ok":true,"expires_in":300,"interval":2,"verification_uri":"https://fleet.example.com/api/accounts/cli/authorize?grant=<opaque-grant>"}` |
| `GET /api/accounts/cli/options?grant=<opaque-grant>` | 已登录网页 Cookie | `{"ok":true,"accounts":[{"id":"acct_...","email":"user@example.com","name":"User","role":"user"}]}` |
| `POST /api/accounts/cli/poll` | 同一 device_secret | `{"ok":true,"state":"pending"}` / `authorized`（附公开 user）/ `expired` / `revoked` |
| `POST /api/accounts/cli/approve` | 已登录网页 Cookie + `{"grant":"<opaque-grant>","user_id":"<页面点击的身份>"}` | `{"ok":true,"state":"authorized"}` |
| `POST /api/accounts/cli/cancel` | 同一 device_secret | `{"ok":true,"state":"revoked"}`；取消 pending 并撤销该 CLI session |

客户端在 start 前生成并私密保存随机 secret；服务端只存 SHA256。pending secret 不可认证；
approve 在同一 SQLite 写事务内复核网页 session、active user 和 user_id，再激活该 secret
对应的标准 account session。poll 不生成/返回新 bearer token；authorized 时客户端使用
已持有 secret 作为已有 Fleet session Cookie。这样 start/approve/poll 丢失回执均可恢复，
重复批准不会复活已撤销的会话。浏览器 session 与 CLI session 独立。

start 的同 secret 重放保留原 grant 和期限；未知 poll、过期 grant 返回 expired；
取消或会话已撤销返回 revoked。格式错误 400，未登录/混用节点凭据 401，Origin 错误 403，
网页账号改变或已结束授权 409，无效/过期授权链接 410，非 JSON 415，限流 429。
错误不包含原 secret、凭据或数据库异常。start 每来源 10 次/15 分钟，approve 30 次/15 分钟，
poll/cancel 各 600 次/15 分钟；最多保存 1000 条未过期 grant，新 start 清理过期记录。
CLI 每 2 秒轮询，截止时间有界，临时网络错误可在期限内重试。

数据库仅新增 accounts.db 的 `cli_auth_schema`（版本 1）和 `cli_auth_grants` 及索引，
迁移在现有 BEGIN IMMEDIATE 中原子完成；旧账号、密码和 sessions 结构保留。
未来版本/错误列结构拒绝启动且回滚该次迁移。旧后端回滚可继续识别已授权标准 session，
但不提供新 CLI 授权 API。实施记录见 [Fleet 登录计划](superpowers/plans/2026-11-30-agf-login.md)。

## 登录、账号和使用

| 命令 | 行为 |
|---|---|
| `agf claude login` / `agf codex login` | 运行官方登录；Codex 可加 `--device-auth` |
| `agf claude status` / `agf codex status` | 有界检查原生认证状态，不输出凭据 |
| `agf claude info` / `agf codex info` / `agf agy info` | 查看本机可执行文件和版本 |
| `agf agy` | 按编号选择账号，然后进入原生 AGY 终端 |
| `agf agy -1` … `agf agy -10` | 使用固定编号对应的独立原生目录启动 AGY |
| `agf agy --native-default` | 直接使用当前 shell 的默认 AGY 环境 |
| `agf agy login -1` … `agf agy login -10` | 空位先登记账号，再打开该编号的原生 AGY；Google 登录由 AGY 自己处理 |
| `agf agy login --profile second` | 按备注创建或选择账号，再进入其原生 AGY |
| `agf agy accounts` / `agf agy status` | 显示编号、原生身份观察结果和旧 ACP 状态；加 `--json` 查看结构化目录 |
| `agf agy -1 -- --continue` | 由原生 AGY 继续该编号目录中的最近会话 |
| `agf agy -1 -- --resume <原生会话ID>` | 由原生 AGY 恢复指定原生会话 |
| `agf agy -1 -- --model <模型>` | 向原生 AGY 传入模型参数 |
| `agf agy -1 -- --remote-control` | 启用 AGY 官方 Remote Control；由原生界面提供官方网页入口 |
| `agf agy login -1 --acp` | 显式使用旧 Fleet ACP 登录流程 |
| `agf agy chat` / `agf agy resume` | 显式进入旧 Fleet ACP 聊天或恢复流程 |
| `agf agy use --profile second -- "检查测试"` | 提交旧 Fleet ACP 一次任务；脚本可加 `--json` 或 `--detach` |

### 首次设置与同时使用两个账号

```sh
agf login
agf agy login -1
# 在原生 AGY 内完成第一个 Google 账号的授权，然后退出
agf agy login -2
# 在原生 AGY 内完成第二个 Google 账号的授权，然后退出
agf agy accounts

# 终端 A：在你希望 AGY 操作的目录中
agf agy -1
# 终端 B：在另一个工作目录中
agf agy -2
```

首次启动使用空的独立原生目录，需要完成一次原生 Google 授权。之前的 Fleet ACP 登录不会自动
变成原生登录，也不会复制默认账号令牌。已经登录的原生目录由 AGY 自己复用；要换掉该编号中
保存的 Google 身份，在原生界面执行官方 `/logout`，再按原生界面重新登录。`agf agy login -N`
不会自动退出已登录的 Google 账号，也不通过模拟键盘发送 `/logout`。

原生 AGY 直接连接模型服务；启动后的对话不向 Fleet 提交每轮任务。AGF 终端层只转发原始字节、
窗口大小和信号，保留 AGY 退出码。Ctrl-C、输入编辑、审批及会话操作遵循 AGY 本身的行为。
两个不同编号使用不同的原生目录；工作目录按各自终端的 cwd 保留。在同一源码目录同时修改文件
仍可能发生冲突，需要隔离源码时由用户选择不同目录或已有 worktree。

普通原生入口不受旧 Fleet `execution.max_parallel_turns` 限制；该配置仍只控制 Fleet 受管任务。
启动前仍需核验 Fleet 账号和本机账号归属，不能宣称完全离线启动。原生目录和运行租约会核对
owner、账号 ID 与 generation；账号被停用或 generation 变化时，只终止对应启动实例。

### 原生目录、身份与兼容边界

独立账号的原生目录位于节点私有账号 profile 下的 `native-home/.gemini/antigravity-cli`。
启动时仅修改子进程的 `HOME`、`USERPROFILE` 和 XDG 路径，以 SSH 文件认证模式避免共享系统 keyring。
默认账号 `[0]` 保持当前 shell 环境。普通 AGY 1.5.24 的真实运行证明：只设置 `GEMINI_HOME`
不能隔离普通 TUI，ACP 的 `--gemini-dir` / `--app-data-dir` 也不适用于普通 TUI。
private HOME 方案已验证数据落点和未登录启动；完整双账号认证及模型请求仍须按验收记录核实。
Windows 编号账号的原生隔离尚未验证，当前明确拒绝；默认环境及旧 ACP 接口的支持分别核验。

独立 HOME 也意味着用户级配置、技能、插件与原生历史各自独立；不自动复制默认 HOME 的内容。
当前目录中的项目文件仍由 AGY 原生规则处理。更新 AGY 后应重新检查其目录与认证行为。

`name` 是备注，`pa_...` 是 Fleet ID，均不是 Google 身份。菜单优先显示该编号原生认证日志中
可验证的历史邮箱；只有 ACP 认证证据时明确标为 ACP 身份。没有证据时显示待登录或身份未确认。
原生日志只能证明“上次认证”，不能保证当前令牌、配额或模型访问资格。JSON 保留旧 `state` /
`google_identity` 的 ACP 语义，并以 `native_profile_state` / `native_google_identity` 表示原生观察结果。
只读查询不触发 OAuth，不读令牌、keyring 或会话正文来猜邮箱。

10 个固定编号按 Hub、Fleet 用户和机器隔离，保存在 CLI 私有 `agy-slots/`，新增账号不改变旧编号。
可直接新增第 10 位，不必补齐中间空位。创建回执未知时重跑原 `login -N`，复用已保存的创建 token。
`--profile 2` 始终按备注匹配，不等于编号 2；重名用 `--account pa_...` 精确选择。
不要删除编号记录后假定编号仍相同。已有超过 10 个账号的目录保留访问能力，CLI 默认新增上限为 10。

### 会话同步与网页能力

编号原生账号的历史由旁路读取准确目录中的 SQLite 会话文件，经过有界投影、脱敏、加密 spool 和
确认游标上传。AGF 不截获每次输入来驱动模型，也不上传 Google 凭据。上传故障不打断原生终端。
同步源登记绑定 Hub、机器、Fleet owner 和账号目录，重放前重新核验归属，禁止将旧缓存发往另一 Hub。
只有运行新版后台 control-client 或专用账号历史扫描进程，终端退出后才会持续扫描这些登记目录。
编号原生历史使用独立 archive-cache，旧客户端不会重放这份缓存；只替换 CLI 而未启动后台扫描的安装不能宣称持久补传已生效。默认 `[0]` 沿用既有原生历史发现，未加独立账号标记。

原生归档在 Fleet 网页提供历史查看。当前没有已验证的第三方原生 live-send API，Fleet 不把它标为
可追加输入、可回答原生审批或可恢复的 ACP 会话。官方 Remote Control 可以从官方网页继续同一
原生终端；这项能力不等于 Fleet 网页回注已经实现。

### 旧 Fleet ACP 工作流

需要旧任务/网页续聊时显式使用 `use`、`chat`、`resume`，并用 `login --acp` 完成该账号的 ACP 认证。
裸 `agf agy --json` / `--detach` 不再隐式创建任务；脚本需迁移为 `agf agy use ...`。
原生 `login` 需要交互终端，不接受 JSON 回执；`accounts`、`status`、`info` 保留 `--json`。

旧 ACP 任务仍要求注册项目；显式 `chat` 可在未匹配目录中选择已登记项目，任务由 Runner 创建独立
worktree。一次任务提示最多 2000 字，`--detach` 返回 task_id；`--json` 保留事件和最终回执。
旧会话恢复使用 `chat_...` 记录 ID，与原生 `--resume` 的会话 ID 不同。
旧 ACP 登录响应未知时，按打印的原账号 ID 和 client_token 恢复；`cancel-login` 只取消这类有
login_command_id 的 Fleet 登录流程，不操作当前原生 TUI。

此前第三账号出现的 `403 VALIDATION_REQUIRED` 来自 ACP 请求。它不能证明该账号在普通原生 AGY
也需要验证。两种运行路径的认证和实际模型结果应分别验收；参照 T3 的设计也不能保证账号永不受限。

## 命令与参数

```text
agf claude [Fleet options] [--] [Claude options]
agf codex  [Fleet options] [--] [Codex options]
agf agy    [Fleet options] [--] [AGY options]
agf run <family> [Fleet options] [--] [provider options]
agf doctor [--config PATH] [--json]
agf status [--hub URL] [--config PATH] [--machine NAME] [--user ID_OR_EMAIL] [--json]
agf session list [--config PATH] [--json]
agf session show [session-id] [--config PATH] [--json]
agf session stop [session-id] [--config PATH] [--json]
```

`claude` 规范化为 `claude_code`。Fleet 参数必须写在第一个 `--` 前：

`session list` 只列出本机、`launch_origin=agf` 的有效 manifest，不代表实时进程存活探测。
`show`/`stop` 省略 ID 时显示编号菜单；选择后重新读取并核对会话所有权，取消不执行控制操作。
该菜单不修改当前会话身份，停止操作仍通过原 Supervisor 精确进程所有权检查。

| 参数 | 契约 |
|---|---|
| `--config PATH` | 节点 Runner 配置；默认 `~/.config/agent-fleet/runner.yaml` |
| `--mode managed\|local-only` | 默认 managed；local-only 必须显式选择 |
| `--project NAME` | 选择已注册项目，当前目录仍须位于该项目内 |
| `--json` | 最终回执单独写 stdout；Agent 终端输出和启动回执写 stderr |
| `--no-capture` | local-only 的别名；与显式 managed 冲突时退出 64 |
| `--session-id ID` | 预留本机恢复入口；本版本拒绝执行，返回 `native_session_unbound` |

除上述 AGY 原生入口外，默认 managed 要求 `supervisor.enabled` 和 manifest 目录已配置，cwd 必须位于一个已注册
项目内。零个匹配返回 `project_unregistered`；多个匹配须用 `--project` 消除歧义。
缺少 managed 配置返回 `managed_config_unavailable`，不会静默降级。
local-only 不读取 Runner/Hub 凭据，不创建 Fleet 会话、spool 或原生绑定；同时传
`--config`、`--project` 或 `--session-id` 会被拒绝。

provider 参数按 `agent_profiles.py` 的明确允许列表验证，最多 128 项、每项 4096
字符、合计 32768 UTF-8 字节。当前允许模型及少量原生权限/终端选项；未知选项、
短参数拼接绕过、配置/home/profile/credential 覆盖均返回
`invalid_provider_option`。AGY 原生入口单独允许 `--continue` 与带 ID 的 `--resume` / `--conversation` / `-r`。不回显原参数。中文、空格、换行及代码中的 shell 符号保持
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

默认错误显示中文原因和下一步操作；`--json` 的启动前错误使用 `{"ok":false,"error":"固定错误码"}`。该模式 stdout 只有最终
JSON 结果，不混入 Agent 终端输出。回执不含原始 argv、凭据或原生文件路径。

## 原生身份、采集和网页续聊

| 本次 `agf` 新启动 | 精确原生绑定 | 网页后续消息 |
|---|---|---|
| Claude Code | 预留 UUID；验证同 ID、cwd 的原生 JSONL | 终端结束且身份、捕获及 Supervisor 权限均满足时可精确续聊 |
| Pi | 预留精确 JSONL 路径；验证原生 session header/cwd | 同上；沿用原生 provider/model |
| Codex | 新终端没有可靠的原生 ID 握手，保持 unbound | 只读，不以最新文件猜测；既有 Runner 精确续聊不受影响 |
| ZCode / Hermes | 本版本没有交互终端身份绑定适配器 | 只读；既有 Runner/桌面桥能力沿原独立路径 |
| AGY 普通入口 | 独立 HOME 原生 TUI；只读原生 SQLite 历史 | Fleet 网页只读；官方 Remote Control 由 AGY 自己提供 |
| AGY 显式 `use` / `chat` | 公开 HTTP 任务 → Runner → ACP；显式账号绑定 | 原有 ACP 审批与续聊 |

此处“只读”指消息投递能力。AGY 普通入口由当前启动器持有进程和账号租约，原生归档不伪装成 Supervisor 受管会话；其它已纳管入口沿用 Supervisor 生命周期管理。
活动交互终端不接受网页 stdin 注入，消息操作返回 `session_busy`；未绑定身份返回
`native_session_unbound`。本机 `--session-id` 当前拒绝启动，不能将它视为网页精确续聊
的替代入口。网页普通消息的 `client_token` 幂等恢复、ACP 的独立
`request_id/client_token` 回答协议均保留。

以下终端文本采集针对其它受管入口；AGY 普通入口只转发字节并读取原生 SQLite，不上传终端认证画面。受管入口的 PTY/ConPTY 字节经增量 UTF-8 解码后，以最多 **16 Ki 字符**的完整逻辑行脱敏。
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

`agf status` 只读输出五个固定区块：登录态、AGF 版本、AGF 本身信息、AGF 管控的 Agent
客户端/CLI、以及各 CLI 的账号登录态。它不会打开浏览器、提示密码、创建 Agent 任务/会话、
读取节点凭据或发起 provider login。JSON 保留 `fleet`、`client`、`runtime`、`provider_accounts`
等旧字段，并新增 `login`、`agf`、`agent_clients`、`agent_accounts`，便于旧脚本平滑迁移。
每个保存账号通过 `/api/operator/session` 复核；`--user` 按邮箱/ID 查看该保存账号，且不改变
当前登录。Provider 目录属于选中账号（默认当前账号），`provider_accounts_user_id` 明确其归属。
普通用户受到原 HTTP 权限限制；账号目录读取失败返回 `provider_accounts_state=unavailable`。
节点 `reachable` 来自 `/api/machines/<name>` 的上报；账号目录 200 不作为节点存活证据。
本地 runtime `state=recorded` 仅证明启动回执存在；不会伪装成进程存活探测。

`agent_clients` 的 `installed`/`version` 来自本机各注册 CLI 的有界 `--version` 探测；各家族
版本与认证共享六秒预算，并发采集。PATH 没有 ZCode shim 时，仅允许使用 runner.yaml 已登记的
`node <绝对路径>/resources/glm/zcode.cjs` 原生版本命令，不执行任意任务包装器。Claude
Code 与 Codex 的 `login_state` 分别来自官方只读认证状态命令，可能为 `authenticated`、
`signed_out` 或 `unknown`；新版 Codex 的 `API key configured` 显示 `configured`，不声称服务已验证。
未找到可执行文件显示 `not_installed`。Claude Code 返回的邮箱、
认证方式、订阅类型只作为本机账号信息白名单；Codex 通常只返回 ChatGPT/API key 认证方式，
不会猜测邮箱。独立的 `agf claude status` / `agf codex status` 仍维持原脱敏回执。
Pi、ZCode、Hermes 没有统一的官方登录状态接口，显示
`unsupported`，不会根据目录或历史运行记录猜测登录。AGY 的 `agent_accounts.agy` 只显示
当前 Fleet 用户在目标节点的 provider account 目录，每个账号保留 `name`、`state`、`enabled`
及更新时间和允许的错误码；`ready` 表示节点曾完成认证与 session/new 校验，当前还需 enabled
且节点在线才可执行任务。目录存在或 `enabled` 不代表已登录。

本机 CLI 与登录态标记 `scope=local_native`；AGY 受管目录标记 `scope=target_node`，有明确
`machine`。`--machine` 仅更改 HTTP 节点观察及受管账号目录，不远程执行原生 CLI；`--user`
只选择 Fleet 账号目录，不切换本机 Claude/Codex 原生身份。检测到本机 AGY 默认目录时，
`native_default` 显示 `discovered=true,state=unknown`；它与 Fleet 受管 profile 独立，目录
与标签都不能证明 Google 身份。未提供标准认证状态接口时，不为默认账号编造已登录结论。
总览的 `agent_accounts.agy.native_default.matches_target` 表示本机配置的 Hub/节点是否与观察目标匹配。
只有匹配且发现原生目录时才显示 `[0] 本机原生默认账号`，与 `agf agy accounts` 的编号一致；
观察其他 Hub/节点时，本机默认账号单独展示，不标成目标菜单的选项 0。独立账号继续按 `[1..n]` 编号。
过期、停用、等待授权等中文状态复用账号菜单的文案，提供登录和取消登录的操作入口。
人类输出隐藏 runtime 启动回执；诊断证据仍留在 JSON，不再挤占默认详情。

```text
1. 登录态
   Fleet: 已登录
2. AGF 版本
   <当前签名客户端版本>
3. AGF 信息
   Hub: https://fleet.example.com · 节点: mac-local
4. AGF 管控的 Agent 客户端 / CLI（本机）
   Claude Code: 已安装 · 2.1.318 (Claude Code)
5. CLI 账号登录态
   AGY 账号（mac-local）: 已读取节点账号
      [0] 本机原生默认账号 · Google 身份未确认 · 登录态未核验
      Fleet 独立账号：
      [1] user@example.test（上次 Google 认证） · 名称：work · 可用
   Claude Code（本机原生环境）: 已登录（CLI 确认） · "user@example.com"
   Codex（本机原生环境）: 已登录（CLI 确认） · "chatgpt"
```

`fleet.state` 为 `authenticated`、`signed_out`、`unavailable` 或 `unconfigured`；
各 `fleet.users[]` 状态为 `authenticated`、`revoked` 或 `unavailable`，`current` 标记当前选择。
未登录、离线或缺少部分状态时仍输出已有详情；顶层 `ok` 表示成功生成报告，不表示节点健康。
损坏配置/凭据文件、未知 `--user` 返回有界错误和退出码 69；报告正常生成退出 0。
所有远端读取共享 15 秒预算、最多 16 个登录；只读命令不修改登录文件或迁移版本。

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
