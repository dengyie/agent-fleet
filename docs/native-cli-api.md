# `agf` 本机 Agent CLI

开发与发布证据：[AGY 多账号并行终端对话](superpowers/plans/2026-12-05-agy-parallel-terminal-chat.md)。本分支新增的持续对话需要 Hub 与签名客户端一同升级；发布状态以该计划记录为准。
（2026-12-05，开发中、尚未发布；计划新增 `chat`、直接 `-N`、恢复菜单及有界并发，当前功能以下文为准）。

`agf` 将本机 Agent 接到用户当前终端，复用 Runner 配置、Supervisor 进程所有权、
RunnerCapture、SessionBridge 和加密 spool。浏览器通过[原生会话 HTTP API](native-session-api.md)
读取和控制已验证会话；Hub 不执行本地 CLI，节点凭据不替代 operator 授权。
架构见 [Agent 能力分层](agent-capability-architecture.md)，验证状态见
[CLI 验收记录](superpowers/plans/2026-11-29-agent-fleet-cli-acceptance.md)。

当前 Claude Code、Codex、Pi、ZCode、Hermes 仍提供本机终端启动。新增统一的登录、状态和版本
动作；Agy 的 `agf agy` / `agf agy use` 使用现有公开 HTTP API → Runner → ACP 原生任务链，
账号、历史、审批与网页共用。它不会将 ACP JSON-RPC 服务直接当作 TTY，也不会触碰本机默认 Agy 账号。
实现与验证计划见 [统一 CLI 实施记录](superpowers/plans/2026-11-30-agf-auth-use.md)。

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
| `agf claude login` | 在当前终端运行官方 `claude auth login` |
| `agf codex login` | 在当前终端运行官方 `codex login`；可加 `--device-auth` |
| `agf claude status` / `agf codex status` | 有界调用原生认证状态，输出 authenticated / configured / signed_out / unknown；configured 表示新版 Codex 仅确认 API Key 已配置，前两种退出 0，后两种分别退出 1 / 69；不输出凭据或邮箱 |
| `agf claude info` / `agf codex info` / `agf agy info` | 检查本机可执行文件和版本，不发起授权 |
| `agf claude` / `agf codex` | 原有本机受管交互；`use` 是显式别名，仍要求已注册项目 |
| `agf agy login` | 按编号选择已有独立账号，或选“添加新的独立账号”后输入新名称 |
| `agf agy login -1` / `agf agy login -2` | 直接重新登录目录中第 1 / 第 2 个 Fleet 独立账号，跳过编号菜单；可用账号也会重新授权 |
| `agf agy login --profile second` | 创建或选择网页同名独立账号，再由节点执行原生 ACP Google 登录 |
| `agf agy accounts` / `agf agy status` | 编号列表优先展示有本机认证证据的 Google 邮箱，名称作为备注，并显示中文状态；`--json` 保留结构化目录 |
| `agf agy status --profile second` | 查看指定独立账号真实状态；目录存在不等于 ready |
| `agf agy cancel-login` | 在终端按编号选择进行中的 Fleet 独立账号登录，并取消该原流程；没有进行中的登录时只读返回 |
| `agf agy use --profile second -- "检查测试"` | 提交绑定该账号的原生任务；默认等待并向 stderr 显示可读消息/工具进度；`--json` 保留有游标的事件 JSON |
| `agf agy use --profile second --detach -- "检查测试"` | 任务受理后返回 task_id，后续在网页跟进 |
| `agf agy` / `agf agy chat` | 交互终端选择账号后持续对话；首次明确输入才创建任务和独立 worktree |
| `agf agy -1` / `agf agy -2` | 以当次目录中第 1 / 第 2 个独立账号进入持续对话；不同终端可选不同账号 |
| `agf agy chat --native-default` | 使用本机原生默认 profile，作为独立容量键参与并发限制 |
| `agf agy resume` | 按编号选择当前 Hub/Fleet 用户的本地恢复记录，重新核验原 task/session/account 绑定 |
| `agf agy resume --session-id chat_<32位十六进制>` | 恢复退出时显示的本地记录 ID；它与 Hub 的 `runner_...` 会话 ID 不同 |
| `agf agy use` | 沿用一次任务接口，选择账号后输入一条任务并等待结果 |

Mac / Windows 使用相同参数。`info`、`status`、`login` 均可加 `--json`；stdout 只保留最终
JSON 回执，认证交互和任务事件写 stderr。所有错误都不回显原始 argv、HTTP 错误正文或配置。
Claude/Codex 使用当前本机原生登录，保留各自的 `CLAUDE_CONFIG_DIR` / `CODEX_HOME` 选择；
其 `login` 可能改变该原生账号。本版本只对 Agy 提供多个独立账号，不对其它家族承诺多账号隔离。
Pi/ZCode/Hermes 可用 `agf run <family>` 和 `agf run <family> info`，未验证的原生登录命令明确拒绝。

### 添加第二个 Agy 账号

在已经安装 Fleet 客户端的本机终端执行：

```sh
agf login
agf agy login --profile second
agf agy status --profile second
# 在已注册项目目录中使用；也可显式传 --project <注册项目名>
agf agy use --profile second -- "检查当前项目的测试，并说明结果"
```

Hub 地址和目标节点默认从本机 `~/.config/agent-fleet/runner.yaml` 的 `hub`、`machine` 读取；
只读有界路由元数据，不打开该文件引用的节点凭据或 agent env_file。可用 `--hub`、`--machine`
覆盖；Fleet 身份来自先前的 `agf login`。原生 Google
授权链接由用户手动打开，选择第二个 Google 账号，再把本次授权结果粘贴回终端隐藏输入。
不自动打开浏览器、授权、导入默认凭据或调用模型；`use` 提交任务，持续对话在用户首次输入后提交。

### 两个账号同时对话

先升级 Hub、runner 和 control-client，再在本机 `runner.yaml` 显式启用：

```yaml
execution:
  max_parallel_turns: 2
```

配置缺省为 1，允许整数 1–8；未协商新 Hub 协议时仍串行。首轮、终端续聊和网页续聊共用
跨进程容量，每个 AGY profile 同时最多一轮。一个账号忙时其它账号可继续领取；审批/取消
不消耗模型槽位。账号目录在本机有容量记录时显示“空闲”或“占用中，新任务等待”；它是
保守的容量快照，未知进程占用会保留，不能据此推断 Google 当前配额或认证有效性。

```sh
# 终端 A，在已登记项目目录中
agf agy -1
# 终端 B，同一项目也可以；各会话有不同的 worktree
agf agy -2
```

界面显示账号、项目、Hub 会话 ID、实际独立工作目录、正文/工具进度和原生审批选项。
成功结束一轮且原生支持 resume 后，可继续输入。每条最多 2000 字；错误编号、过长输入
或上一轮未完成会提示处理方法，不退出对话。不会自动更换账号、重登或重新发送模型输入。
每个会话的更改位于自己的 worktree，互不自动合并。Hub、runner、control-client 都须在线。

- `/status` 查看当前状态；`/help` 查看操作。
- `/exit` 或 Ctrl-D 退出观察；活动轮次可能仍在后台运行，复制显示的恢复命令继续。
- Ctrl-C 请求取消当前轮次，收到签名控制回执后才显示已确认；取消后需要同账号新建会话。
- 写请求响应丢失时保留原操作 token/摘要；消息须重新输入完全相同的原文，审批/取消使用
  `/recover`。已有 command_id 时只查询原回执，不重复提交。未知执行结果不会自动重试。

持续对话要求 stdin/stdout 都为终端，不接受 `--json`、`--detach` 或 `--` 后任务正文。
旧 `use`、裸命令的 `--json`/`--detach`/`-- "任务"` 一次任务路径保持兼容。
本地恢复文件按 Hub/operator 隔离，最多 100 条、64 KiB，只存引用、游标及操作摘要/token，
不存完整正文或 Google 凭据；未确认操作不得裁剪。旧客户端创建、未记录实际 worktree
绑定的会话无法直接纳入新终端恢复，请沿用网页入口或新建对话。

`--profile` 是网页账号标签，不是本地目录。它在当前管理员、Hub 和节点范围内匹配；重名时返回
`profile_ambiguous_use_account_id`，改用 `--account pa_...` 精确选择。未指定 profile 的登录会提示
输入名称；`use` 在仅有一个独立账号且未发现本机原生默认目录时选它，否则提示输入列表编号。编号直接绑定该次列表中的
account ID，可选择重名账号；名称为数字也不会与编号混淆，`--profile 2` 始终按名称匹配。
重新登录可直接用 `agf agy login -1`（第 1 个）、`-2`（第 2 个），编号与当前 `agf agy accounts`
列表一致，范围为 1–200；原生默认账号 `[0]` 不属于独立账号重登。快捷编号不能与 `--profile`、
`--account`、`--native-default` 或恢复用的 `--client-token` 混用。目录会变化；响应丢失时复制命令打印的“恢复登录请求”，
它已固定原账号 ID 和 client token，避免重新按编号误选别的账号。
未登录、已过期或停用的账号显示原因，不能提交任务；输入错误编号可重试。账号目录为空时
且未发现原生目录时提示先登录。取消选择返回 130，不提交任务、不修改默认账号。非交互调用用 `--profile`、
`--account` 或 `--native-default` 明确选择账号，并在 `--` 后传入任务。不会隐式回退到原生默认账号。
已有 ready 账号的普通 `login` 只显示状态；需要重试/重新授权时显式指定新 `--client-token`。

### 使用本机已经登录的 AGY 账号

`agf agy accounts` 在本机配置的 Hub/节点与目标相符、发现原生目录时，显示
`[0] 本机原生默认账号`；独立账号仍从 `[1]` 编号。执行 `agf agy` 可选择 `0` 使用它。
也可显式执行：

```sh
agf agy use --native-default -- "检查当前项目的测试"
```

它复用目标节点 AGY 自己的默认 home/keyring，不复制令牌、不创建 Fleet 独立账号。
请求省略 `provider_account_id`，回执与重试也必须保持默认绑定。`--native-default` 与
`--profile` / `--account` 互斥，只用于任务；指定远程 `--machine` 时使用的是远程节点的默认登录。
本机发现信息不会显示在其他 Hub/节点的账号菜单中；本机 shell 与节点进程的环境可能不同。

JSON `accounts` 仍仅包含 Hub 独立账号，本机发现信息单独放在 `native_default`。
目录存在只说明发现配置，`state` 保持 `unknown`；不启动 AGY/OAuth 来探测。若已知的
`antigravity-cli/cli.log` 中有唯一邮箱的严格原生认证成功记录，则附加 `google_identity` 并标注
“上次 Google 认证”；仅接受普通固定日志，或指向本目录 `log/cli-YYYYMMDD_HHMMSS.log` 的单层原生轮转链接。
缺失、歧义、过大、非法编码或越界/多层符号链接均不展示邮箱。只读取有界、当前用户
所有的固定日志，不读取 keyring/令牌、会话正文或任意日志，也不缓存身份。

### Google 身份与原生 agy 终端的边界

`name` / `--profile` 是自定义备注；`pa_...` 是 Fleet 账号 ID，均不是 Google 身份。
本机目录只在 Hub、节点、Fleet 所有者、账号 revision 与当前成功登录流程完全匹配时，
从该流程的原生成功日志提取 Google 邮箱，并标注“上次 Google 认证”。这不是实时 Google
身份验证。缺失、已过期、远程节点或证据不匹配时显示“Google 身份未确认”，不猜测邮箱，
不读取凭据正文、不重新登录、不建立另一份身份缓存。JSON 仅在有证据时附加
`google_identity={email, source: native_login_log, state: last_authenticated}`。

`agf agy` 的编号选择、`--native-default` 或 `--profile` / `--account` 绑定本次 Fleet ACP 任务及后续会话；它没有修改
原生 `agy` 的默认账号。比如 `agf agy use --profile 2 -- "检查当前项目的测试"` 使用备注
为 `2` 的 Fleet 独立账号。直接运行 `agy` 则仍走原生终端自己的默认登录。本机核验的
`agy` 1.5.18 只在 `acp` 子命令公开 `--gemini-dir` / `--app-data-dir`，普通终端入口没有
公开的多账号选择参数；不能把 ACP 账号目录参数当作普通 TUI 的切换方法。当前没有
`agf agy switch` 或更改全局 Google 默认账号的承诺。

并发创建同名 profile 使用稳定的创建 token，复用现有 SQLite 幂等记录，只创建一个账号。命令在
写操作前打印 `client_token`，结果未知时用相同管理员、参数和 token 重试。登录和任务不会隐式
重排队；Google 回执仍绑定原 `login_command_id`，终态失败不会自动新开登录。主动取消示例：

```sh
agf agy cancel-login                 # 按编号选择正在登录的独立账号
# 脚本或回执丢失后的恢复使用原账号、原流程 ID 和原 token：
agf agy cancel-login --profile second --login-command-id cmd_<原流程ID> --client-token cancel-second-001
```

菜单只列出带合法流程 ID 的 `starting` / `waiting` / `verifying` 独立账号，不提供原生默认账号。
即使只有一个待取消流程，也须选择编号；`q`、回车、Ctrl-C 或 EOF 在提交前返回 130，不发出写请求。
没有待取消流程时不询问输入，人类输出说明无需取消；JSON 返回
`{"ok":true,"cancelled":false,"reason":"no_active_login"}`。
选中后重新读取同一账号并核对原流程和进行中状态；若已结束或替换，返回
`provider_login_changed`，不取消新的流程。Hub 原有的账号归属、流程匹配和事务幂等守卫保持有效。
请求前输出 `client_token` 及包含 Hub、节点、Fleet 身份、账号 ID、流程 ID 和 token 的恢复命令。
显式恢复允许读取已受理的原取消回执，不要求当前账号仍处于登录中，也不会重复派发。
非交互输入或显式提供恢复 `--client-token` 时，必须同时明确原 `--login-command-id`，不能重新推断当前流程。
取消受理仍与节点最终状态分开显示；运行 `agf agy status` 查看结果。中断登录等待和进行中账号列表均提示此菜单入口。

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

默认错误显示中文原因和下一步操作；`--json` 的启动前错误使用 `{"ok":false,"error":"固定错误码"}`。该模式 stdout 只有最终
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
