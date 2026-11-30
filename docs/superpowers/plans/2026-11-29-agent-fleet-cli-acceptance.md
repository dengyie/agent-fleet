# Agent Fleet CLI 验收记录与剩余边界

状态日期：2026-11-30。关联[实施计划](2026-11-29-agent-fleet-cli.md)、
[`agf` 命令契约](../../native-cli-api.md)、[平台矩阵](../../testing/agent-platform-acceptance.md)
和[测试入口](../../testing/README.md#本机交互-cli-agf)。

本记录区分 fixture 行为证据、真实平台运行、官方 Agent 接入和生产验收。
PR #155/#156 已合入 main，2026-11-30 已完成生产部署、Mac/Windows 签名客户端 s45
升级及真实 PTY/ConPTY fixture 到生产 HTTP 的验证。**最终结果以下方
[最终发布与生产验收](#2026-11-30-最终发布与生产验收)为准**；中间失败保留为历史证据。
官方 Agent TUI、真实模型和 OAuth 没有在本轮运行。

## 范围与能力

| 项目 | 实现/证据范围 | 尚未证明的边界 |
|---|---|---|
| CLI 与配置 | 别名、managed/local-only、注册 cwd、参数允许列表、错误脱敏、只读 doctor、show/stop | 不允许任意可执行文件或本机 session 重绑 |
| POSIX 终端 | Python fixture 的真实 controlling PTY、UTF-8、输入、resize、Ctrl-C、终端恢复、后代进程清理 | 官方 CLI 的完整 TUI/版本兼容仍待实机验收 |
| Windows 终端 | ConPTY/Job 实现；Win32 故障替身；实际 Windows 最终专项 70 通过、2 POSIX 跳过；main Windows 1470 通过、143 跳过 | 官方 Agent TUI 仍待操作者验收 |
| 原生绑定 | Claude UUID 与精确 transcript、Pi 精确路径；校验 ID/header/cwd | Codex 新交互会话没有确定 ID；ZCode/Hermes 没有交互绑定 adapter |
| Agy | 命令入口在启动前有界拒绝，保留既有 ACP/账号系统 | 尚无 `agf agy` 终端前端；不自动登录 |
| 采集 | 原生 JSONL、加密 spool、Hub HTTP/SQLite、ACK/离线重放、source-byte row 去重 | 不重建源端未暴露的历史 token 或隐藏推理 |
| 控制 | operator 拒绝、活动终端 busy、未绑定拒绝、签名拒绝回执重放、已有精确续聊 | 网页不注入任意 stdin；本机 `--session-id` 暂不执行 |
| 持久化 | session schema 7，旧库迁移、损坏回滚、未来版本拒绝 | 生产 schema 7 与迁移前副本逐列保全已验证 |
| 发布 | 签名客户端包含 wrapper/interactive 模块，后端包排除 bin，状态读取不修改 PATH | 双端 s45 安装入口验证通过；旧 s44 保留，未执行破坏性的生产回滚演练 |

“只读会话”在本记录中指无法投递新的对话消息，不否认已验证 Supervisor 所有权下的
生命周期停止能力。既有 Runner 精确续聊、Agy 原生权限回答和 ZCode 桌面桥保持原协议。

## 关键断言

1. managed 会话 ID 为 `runner_<machine-hash16>_cli_<hex32>`。启动必须先持久化受管
   记录与采集准备；无法持久化时不创建真实进程。同 ID 的未知启动不能自动重复执行。
2. 回执分 `started` 与 `finished`，包含 `agent_exit_code` 和最终 `exit_code`。最终错误
   或非零码不能出现 `ok:true`。Agent 0 但上传未确认/采集失败为 74；Agent 非零保留。
3. local-only 不读 Runner 凭据、不创建 Fleet 会话或 spool、不获得远程控制能力。
4. 终端文本进入 `source_record` 并标为 best-effort。增量 UTF-8 解码后，完整逻辑行
   最多 16 Ki 字符；超界整行丢弃并报告 `source_overflow`，不输出秘密的尾部片段。
5. 原生 JSONL 单行最大 16 MiB，每轮 4 MiB 读取预算；完整行读取可跨过轮次边界。
   每行以稳定源字节位置确定事件身份，checkpoint 失败重读与 HTTP 丢响应均由原事件 ID
   和 Hub receipt 去重，浏览器继续以 ingestion cursor 识别事件。
6. 采集上传与结束 flush 使用 3 秒预算和现有加密离线重放。在途调用/ACK 需要结束，
   自定义不服从 deadline 的传输不构成硬实时保证。重放事件不能重新执行 Agent。
7. Claude/Pi 验证成功后，原生扫描与交互采集归入同一 Fleet 会话。无确定身份的 Codex
   新终端、ZCode/Hermes 交互会话保持消息只读，不以最新文件、标题、文本或时间猜测绑定。
   已绑定会话的网页后续轮次仅由原生 transcript 产生规范化 user/assistant/tool 事件；
   worker stdout 为 source-only，也不插入合成用户消息。连续相同的两次提问和回答必须
   原样保留为两轮，归档延迟和 checkpoint 重放只按稳定源事件身份恢复。
8. Windows Ctrl-C 写入 owned ConPTY 的 ETX，不广播控制事件；关闭必须释放 ConPTY、
   管道、线程和 Job，并保留无法确认清理的失败结果。
9. `bin` 只进入签名客户端。后端包、auto-release 接收器和 overlay 的既有闭包一致；
   user PATH 配置由用户显式进行。状态/help 不能发起安装、登录、模型调用或启动 Agent。
10. Windows 无 `current` 链接时使用 `releases/<selected-version>/tools/agf.py` 或
    同版本 `bin/agf.cmd`。版本 bin 的 PATH 固定该版本；稳定 `client/bin` wrapper
    仅适用于存在 `current` 的布局，不声称已自动安装可随升级切换的入口。

## 历史执行证据（失败保留，最终结果见后文）

- macOS 最近一轮相关组合报告 **961 passed, 11 skipped, 1 failed**。失败是架构文件
  允许列表断言，代码已修正；该历史运行仍是失败结果，最终冻结树组合测试待重跑并补录。
- 实际 Windows 主机 `mesh-home` 使用隔离源码目录
  `C:\Users\mango\AppData\Local\Temp\agf-verify-20261130-a1`，解释器
  `E:\code\conda\python.exe`。初轮报告 `windows-agf-results.xml` 共 135 项，
  含 9 failures、3 errors、11 skipped，不能当作验收通过。
- CLI 专项修正了 Windows 环境 PATH 干扰和超长 pytest 参数 ID。相同实际 Windows
  环境的 `windows-agf-cli-results.xml` 记录 **53 passed in 1.10s**。执行入口为
  `E:\code\conda\python.exe -X utf8 -`，脚本设置工作目录、`sys.path` 和
  `PYTHONPATH` 后调用下列 `pytest.main`；仅此 CLI 子集已验证：

```python
pytest.main([
    'tests/test_agf_cli_contract.py', '-q',
    '--basetemp=C:\\Users\\mango\\AppData\\Local\\Temp\\agf-verify-20261130-a1\\cli-only-temp',
    '--junitxml=C:\\Users\\mango\\AppData\\Local\\Temp\\agf-verify-20261130-a1\\windows-agf-cli-results.xml',
])
```

- 同次修正后，macOS 执行
  `PYTHONPATH=. python3 -m pytest tests/test_agf_cli_contract.py tests/test_agent_command.py -q`，
  记录 **61 passed in 0.24s**。这些专项结果不替代最终组合、官方 CLI 或生产验收。

## 可复现测试命令

macOS/POSIX 全部新增专项；其中 Windows native 项在非 Windows 主机应明确跳过：

```sh
PYTHONPATH=. python3 -m pytest \
  tests/test_agf_cli_contract.py tests/test_agf_posix_terminal.py \
  tests/test_agf_windows_terminal.py tests/test_agf_windows_launcher.py \
  tests/test_agf_launcher.py \
  tests/test_agf_supervisor.py tests/test_agf_control_recovery.py \
  tests/test_agf_packaging.py -q
```

相关 Runner、持久化、鉴权与发布回归：

```sh
PYTHONPATH=. python3 -m pytest \
  tests/test_agent_profiles.py tests/test_agent_command.py tests/test_runner.py \
  tests/test_direct_run.py tests/test_native_continuation.py \
  tests/test_native_session_api.py tests/test_session_access_consistency.py \
  tests/test_session_repository.py tests/test_session_bridge.py \
  tests/test_session_upload_recovery.py tests/test_session_spool.py \
  tests/test_round7_client_release.py tests/test_round7_installer.py \
  tests/test_provider_accounts_cli.py tests/test_review_store_release_ownership.py \
  tests/test_boundaries.py -q
git diff --check
```

Windows 原生回归命令如下；短 basetemp 用于兼容未开启长路径的环境：

```powershell
$env:PYTHONPATH = '.'
py -3 -X utf8 -m pytest --basetemp C:\Temp\agf-tests `
  tests/test_agf_cli_contract.py tests/test_agf_windows_terminal.py `
  tests/test_agf_windows_launcher.py `
  tests/test_agf_supervisor.py `
  tests/test_agf_packaging.py tests/test_agent_command.py -q
py -3 -X utf8 tools/agf.py --help
```

POSIX-only 的 launcher/PTY 测试不能用于替代 Windows native 测试。Windows-only wrapper
与 ConPTY fixture 若被跳过，报告中必须保留原因，不将跳过计为通过。所有新增/修改文件
需要 UTF-8 无 BOM 校验；Python 模块需按最低支持的 Python 3.10 语法解析。

## 实机与生产验收项目（执行状态见最终结果）

- 记录主机 OS/版本、架构、Python、Agent 版本和签名客户端版本/sequence。
- 在单独注册的 fixture 项目检查安装入口、显式 PATH、中文/空格路径、doctor 和本机
  status；缺配置、缺命令、缺 ConPTY 需得到预期有界错误，不能自动安装或登录。
  Windows 若由 release-selected 启动器选择版本且没有 `current`，按
  [`releases/<selected-version>` SOP](../../native-cli-api.md#节点配置与启动-sop) 验证；
  发布后单独确认 wrapper 的真实安装位置和版本切换，不凭源码存在推断已安装。
- 对已安装官方 CLI，分别验收输入/输出、resize、Ctrl-C、退出、子进程清理及终端恢复。
  真实模型操作由操作者明确执行，不能使用 fixture 输出代填。
- 对 Claude/Pi 核对同一原生会话名、可见消息和工具、cwd，以及终端结束后网页精确续聊；
  对 Codex/ZCode/Hermes 核对本次交互消息只读且既有 Runner 会话不回退。
  已绑定网页续聊还需核对两轮相同提问/回答都保留，stdout 未另建规范化事件，晚到的
  原生归档与 checkpoint 重放没有重复；对应 fixture 为
  `test_native_bound_web_turns_use_one_message_source_with_late_archive_replay`。
- 断网/丢响应后确认 `capture_pending`、保存事件重放与无重复 Hub 游标记录；不重复执行
  原生请求。权限撤销、活动终端追加及不相符本机停止请求均保持拒绝。
- Agy 验收本次入口仅限启动前拒绝；已有账号登录必须由用户按独立 SOP 发起。
- 发布后独立核对 Hub 版本、client sequence、原生 Windows 回执和线上会话 API。
  在没有对应证据前保持“生产待验收”，不以健康接口或旧版本 CI 替代。
- 回滚前结束本次交互进程，保留链接或 release-selected 布局所需版本、manifest、spool、密钥与原生
  历史，沿用既有签名客户端恢复流程；不能通过删除独有证据宣称回滚完成。

## 结果记录要求

最终交付补录实际执行命令、主机/解释器、通过/失败/跳过数量及原因，并单列未执行的
真实 Agent、Windows、模型/OAuth、合并和部署步骤。失败必须保留原始证据并修复后重新运行
相关门禁。原实施计划的完成状态由主任务维护，此记录不自动勾选计划步骤。

## 2026-11-30 macOS 集中回归

- 38 个相关文件：`963 passed, 11 skipped, 3 subtests passed`，54.62 秒。涵盖新增 CLI、PTY、网页续聊、原生历史、账号/ACP、SQLite 与客户端发布。11 项为 Windows 专用测试，在 macOS 上跳过。
- 分层/发布闭包/安装器/Runner/spool/鉴权/schema：`363 passed, 47 subtests passed`，19.18 秒。
- 续聊定向回归：`161 passed`，11.62 秒。上述范围交叉，不累加为总测试数。
- 纯规则架构检查已允许用于身份校验的 Python `re` 模块，保留禁止 I/O 和编排依赖的边界；此前 1 项失败已在集中回归中转绿。
- Windows 控制面的签名 Hub 存储测试在 POSIX CI 执行；Windows 实机使用 ConPTY launcher 专项验证节点侧，不把 POSIX launcher 跳过当作通过。

## 2026-11-30 追加深度审查与发布门禁修复

- 复现超长 JSONL 的内部丢弃分块以 CR 结尾时，把同一坏行的 JSON 尾段误发为新事件。新增 `test_oversized_inner_drain_cr_does_not_emit_discarded_suffix` 先红后绿，仅把内部边界统一为 LF；保留 byte-offset 与丢弃恢复协议。
- 复现 Windows Job 关闭/console 恢复失败后，第二次 `close()` 错误返回成功。增加重复关闭断言，持久保留失败结果，避免上层误发成功关闭；成功清理仍幂等且不重复释放句柄。三项复现测试均先失败，修复后相关组合为 **111 passed, 5 skipped**（macOS 跳过 Windows native）。
- PR #155 的 CI `46303326756`：Windows 和 macOS job 通过；Linux 功能测试无失败/错误，JUnit 有 9472 testcase（9461 成功、11 Windows 平台跳过），48/48 journeys 通过；严格发布证据门禁因 skipped 拒绝。这次运行仍记为失败。
- Linux CI 精确 deselect 这 11 项 Windows 原生用例，Windows job 保留执行。逐项对照原始 `windows-results.xml` 确认 11 项全通过；本机用同一选择器验证 **41 passed, 11 deselected**。不修改证据、不放宽 `release_evidence`，模块内跨平台故障/契约测试继续纳入 Linux 发布门禁。
- 实际 Windows 最终隔离 fixture 报告为 **173 passed, 13 skipped**，路径 `C:\Users\mango\AppData\Local\Temp\agf-verify-20261130-a1\windows-agf-final2.xml`，SHA-256 `2228f2947e0ee4d4d18448fb76214c58c10a25c6dc3e87a253cb5f102383de50`。跳过为 POSIX 平台范围，非官方 Agent 验收。
- 最新修复的 CI、main 合并、生产部署与签名客户端发布在获得真实回执前保持待验收。

### 部署闭包审查补充

发现原先只在完整 checkout 打包的测试漏掉真实 Hub 来源：后端包排除顶层 `bin`，Hub 自签名客户端因而缺少 wrapper。端到端回归先复现缺少 `bin/agf`/`bin/agf.cmd`，现把唯一包装器源移至后端既有 `tools/client_bin/`，仅在客户端打包时映射为 `bin`，保持部署接收器和顶层闭包不变。回归从实际后端受管目录构建 Hub 发布服务，校验签名、解包后的完整文件哈希和真实 `agf --help`；源树、部署树、客户端安装树必须同一闭包。

额外 Windows 实机重跑 `windows-agf-final3.xml` 的 1 项失败是测试目录重复嵌套导致 Win32 MAX_PATH，已保留原报告。最终重跑使用用户私有临时目录下的短 basetemp，不能将此失败计作成功。

### Windows 实机解释器选择

实机发现 `py -3` 指向未安装 PyYAML 的 Python，`agf.cmd doctor --json` 实际返回 69/`launch_failed`。包装器现支持本地显式 `AGF_PYTHON` 可执行路径，允许复用已经运行 Fleet 的解释器，避免新装或替换全局 Python。原生 Windows 回归放置一个返回 91 的环境 `py.cmd`，确认设置 `AGF_PYTHON` 后正确绕过它且中文/空格/参数无损；测试先红后绿。配置仅影响本机入口，不改变 Hub、Agent 配置或登录态。

## 2026-11-30 最终发布与生产验收

- 实现与五项深度审查修复已通过 [PR #155](https://github.com/dengyie/agent-fleet/pull/155)、[PR #156](https://github.com/dengyie/agent-fleet/pull/156) 合入 main `5d9f142542901f3120b30b60c9769faf5e69aa2a`。追加第五项真实缺陷是直接执行 `tools/agf.py` 时 `tools/platform` 遮蔽标准库 `platform`，导致受管启动在 spawn 前失败；外部 cwd 的真实子进程回归先红后绿。此前四项为 JSONL 超长行 CR 边界、Windows 清理失败被二次 close 吞掉、部署闭包缺 wrapper，以及 Windows Python 选择错误。
- [main CI 46325555184](https://github.com/dengyie/agent-fleet/actions/runs/46325555184) 最终全部成功：Linux **9465 passed、0 skipped、208 subtests、48/48 journeys**；macOS **1204 passed、13 平台跳过、107 subtests**；Windows **1470 passed、143 平台跳过、4 subtests**。JUnit testcase 与 subtest 计数单列，不累加重叠本机专项。真实 Windows 最终入口专项 **70 passed、2 POSIX skipped**；Mac 对应专项 **107 passed、1 Windows skipped**。
- 首次 deploy 等待在 20 分钟上限被 GitHub 自动取消，原因是完整约 15.3 GB transcript 快照的索引完整性检查耗时。宿主 systemd 事务独立完成，逐库 integrity/FK 未跳过；仅本次临时运行预算延长，最终 `deployed/succeeded`。随后一次回执重试撞上快照去重锁，正确拒绝 `deployment_busy`；待锁释放后的重试成功。超时、拒绝及最终成功证据分别保留，不将前两次记作通过。部署接收器源码和 workflow 超时设置未修改。
- 生产 **1428 后端文件、114 公网资源** 与同 run 制品逐项一致，唯一 Hub/guardian、六个核心库 quick/FK、session schema **7**、生产目录 inode 与 hosts/gates 保持均通过。迁移前真实库副本 **3505 行**的原始列摘要一致，旧字段不丢失。完整回滚快照保留；恢复原有 guarded-code 快照策略后只对逐字节相同的静态 Muse 快照共享存储，所有恢复路径保留。
- Mac/Windows 签名客户端 **`5d9f14254290-s45` / sequence 45**，**222 文件**签名/哈希与源码闭包一致；实际 wrapper `--help`/`doctor`、Runner/ControlClient 进程身份、旧 s44 与启动配置备份均已核对。定时 probe 结束后没有常驻 PID 属正常现象，不将其误报为后台服务死亡。
- 升级前、Hub 上线后和双端升级后均验证公网 **132 请求、13 条原会话、43 页事件**；每台机器连续 3 页共 150 条目录无重叠，cursor 重放稳定。tail/before/after、非法/重复/越界 cursor、匿名拒绝与登出撤销通过。原有 allowed_actions、managed/native_resume 与此前存在的元数据保持；**9 条原生历史、13 项设置**和验收工作区哈希保持。
- 真实已安装客户端在 Mac PTY 和 Windows ConPTY 各启动一次惰性 Python fixture，生产分别记录 **21/22 个唯一事件**，包含正文、tool_call/tool_result、terminal source、start/exit/close。已提交的 HTTP 响应被主动丢弃后，原 spool 重放恢复原 ACK 和游标；各只创建一个进程，没有重复事件。终端文本仅为 source，未重复成为 assistant 正文；自定义 fixture 不获得真实 Agent 续聊权限。
- Mac 首轮验收脚本误用了缺 CA bundle 的另一套 Python，上传保留为 pending；改用节点既有 Homebrew Python 和客户端请求头后从原 spool 恢复，无需重启 fixture。Windows 使用 `AGF_PYTHON` 显式选择既有 Fleet 解释器。没有关闭 TLS 校验或修改 Agent 登录态。
- 改动范围 **56 文件、0 frontend 产品文件**；UTF-8 无 BOM、44 Python 模块的 3.10 语法解析、Ruff 和 `git diff --check` 通过。上述 fixture 未调用官方 Agent、外部模型或 OAuth。

### 验收入口与未覆盖边界

源码命令使用本文“可复现测试命令”和 workflow 的正式选择器。私有生产验收脚本依次为
`verify_publication.py`、`fetch_signed_client.py`、`update_mac.py`、`update_windows.py`、
`configure_interactive.py`、`verify_nodes.py`、`verify_entrypoints.py`、`preserve_state.py after`、
`public_api_probe.py after`、`installed_fixture.py`、`recover_mac_fixture.py`、
`verify_live_fixtures.py`；它们读取节点既有凭据，不随公开仓库分发。原始 JUnit、GitHub
制品摘要、全部生产与双端回执保存在操作者本机 `verification/agf-cli-20261130` 证据目录。

Agy 终端前端、本机 `--session-id` 启动、Codex 新终端精确身份握手以及 ZCode/Hermes
交互身份绑定仍是明确延期范围；既有 ACP/Runner/桌面路径独立保留。官方 CLI 全版本
TUI、真实模型/Google OAuth、真实模型续聊与完整生产回滚演练未执行。大库完整校验移出
维护窗口和发布容量规划属于后续部署专项，不能将本次临时预算处理当作发布逻辑已经优化。
