# AGY 原生终端与账号同步实施计划

> **For agentic workers:** Use the existing three explicitly authorized subagents for launcher, sync and capability review. Root owns integration, real-binary verification and local deployment. Execute in this feature worktree; preserve the primary checkout.

**Goal:** `agf agy -N` 选定账号后进入普通原生 `agy`，原生程序拥有全部终端交互和模型请求，Fleet 仅准备环境和同步历史。

**Architecture:** 默认入口从 Fleet chat 改为原生 PTY/ConPTY 启动器，保留显式旧 chat/use/resume 命令。账号使用本机受管 profile 下的 private HOME、owner 与 generation lease；原生目录隔离必须由真实二进制证明。原生登录由普通 AGY 自己完成，ACP 登录保持显式 `--acp`。会话采用只读原生存储扫描与持久同步登记，上传故障不能中断终端。当前无已证明的原生 TUI live-send API，网页侧只显示已验证能力。

**Tech Stack:** Python 3.10+、现有 PosixTerminalSession/WindowsTerminalSession、AgyAccounts、RunnerConfig、原生 SQLite archive projection、pytest。

## Global Constraints

- 交互和模型请求都应由原生 `agy` 完成，`agf` 负责账号选择、启动环境和会话同步。
- 默认保留 10 个稳定账号位；不改写默认账号凭据，不复制 Google token。
- 普通入口保留调用者 cwd；不要求注册项目，不自动建 worktree，不产生 Fleet task 或 chat loop。
- 原生目录、环境、CLI 参数必须实测；ACP 的 `--gemini-dir` / `--app-data-dir` 已由真实普通 agy 证伪。
- owner、machine、profile、generation、历史源绑定一致；不同账号的同步源不可混用。
- 只读 archive 不冒充 managed ACP，不伪造网页注入、审批或 resume 控制身份。
- 同步 bounded、异步、持久重试；原生退出码、终端恢复与进程清理优先。
- UTF-8 无 BOM；保留签名 s57 与本机已知运行时差异，部署采用独立 immutable preview + 可回退入口。

## Task 1: 原生入口、账号环境与生命周期（native_launcher）

**Files:** `tools/agf.py`, `tools/agf_agy.py`, `tools/agf_agy_terminal.py`, `agent_profiles.py`, `tools/agent_command.py`, `tools/providers/agy_accounts.py`, `tests/test_agf_agy_terminal.py`。

- [x] 先用失败测试证明裸编号入口走旧 chat/project/task 路径；修正默认路由。
- [x] 真实 help 与运行核验普通 agy 拒绝 ACP 目录参数，禁止复用 ACP launch_spec。
- [x] private HOME + SSH 文件认证由 AGY 1.5.24 两个临时编号真实启动证明：unsigned TUI、明确 file-based storage 日志、不同数据目录、默认配置/日志摘要不变。
- [ ] 两个真实 Google 账号完成原生授权和模型请求验收；临时 unsigned 探针不等于完整认证隔离验收。
- [x] 原生参数校验：`--continue/-c` 无参；`--conversation/--resume/-r` 需要 ID；原生 TUI 使用已审查选项。
- [x] 加 fixture 验证原始字节转发、cwd、子进程退出码、租约撤销只终止本进程、sync 异常不影响 native。
- [x] 运行 `python3 -m pytest tests/test_agf_agy_terminal.py tests/test_agf_agy.py tests/test_agy_accounts.py -q`。

## Task 2: 只读原生历史同步（native_sync）

**Files:** `tools/interactive/agy_sync.py`, `tools/session/agy_archive.py`, `tools/session/sync.py`, `tools/session/interactive_binding.py`, `tests/test_agf_agy_sync.py`。

**Interface:** `AgyNativeSync(cfg, *, profile: Path, account_id: str | None, owner_id: str | None, app_data_dir: str, send=None).start()` 返回可 `.close()` 的观察器。

- [x] 只扫描已验证的选中账号原生 history root，以现有 native_identity 为上传身份。
- [x] 私有源登记包含 Hub、machine、owner、account 与路径绑定；升级后的 control-client 恢复扫描，不将有限 linger 当作持久性。
- [x] 实际 SQLite fixture 验证新消息、断网重试、重复 scanner、账号隔离和有界退出；不读取认证文件。
- [x] 运行 `python3 -m pytest tests/test_agf_agy_sync.py tests/test_agy_native_history.py -q`。

## Task 3: 网页能力边界（native_injection）

**Files:** 现有 `hub/domain/session_access.py`, `tools/session/agy_archive.py` 与专门回归测试。

- [x] 检查 native resume、supervisor 和 T3 ACP 路径，尚无原生 TUI live-send 证据。
- [x] 回归证明默认/编号 × 活跃/已结束原生 SQLite archive 到 project_session_access 不包含 append_user_turn / answer_native_request/native_resume（4 cases）。
- [x] 独立检查 launcher/sync 不冒充 ACP/managed，不通过 stdin 注入或替代原生交互。

## Task 4: 集成、验证与本机交付（root）

- [x] 检查所有 agent diff，统一同步接口，复核异常生命周期与不支持的平台。
- [x] 原生二进制未登录验收：真实 TUI、正确隔离目录、保留 cwd；真实 Google 认证及模型请求单独记录，不能用未登录探针替代。
- [x] 执行相关完整回归、client source closure、lint 与 UTF-8/语法检查；记录真实结果。
- [x] 代码和证据稳定后提交功能分支，创建可回退本机 preview。
- [x] 实际安装入口验收。
- [x] 修正文档中“Google 403 即账号本身不可用”的过度归因；明确旧 ACP 失败和原生验证结果。
- [x] 更新现有 PR 与交付状态；未验证的注入能力继续列为缺口，不声称整体完全交付。
- [ ] 正式签名版本与服务器发布；本轮本机预览安装不代表该步骤完成。

## Reference evidence

- T3 pinned `be521199aace1a0b446f4db4a1181ef994aaa1e2`，缓存 `~/.cache/agent-fleet/research/t3code-20261206-native-cli/manifest.json`。
- 真实二进制证据 `~/.cache/agent-fleet/verification/agy-native-terminal-20261206/`。
- 旧第三账号 403 来自 `agy acp`，不能推出普通原生 TUI 同样失败。

## 集成复核记录

- Root 最终启动/账号/参数/打包回归：338 passed、1 平台跳过；最终同步/能力/恢复/状态回归：210 passed。另通用 CLI/打包/参数等回归 163 passed、1 平台跳过；这些测试组有重叠，不累计。
- 配置的完整 Ruff 门禁、`git diff --check`、27 个变更文件的 UTF-8 无 BOM 与 Python AST 检查通过。新增状态/启动/同步/能力文件加入 macOS 与 Windows 显式 CI 列表，Linux 全量自动收集。
- 独立扫描器已有真实 SIGTERM/重启锁释放回归；专属 spool 在源库移走、登记行丢失、HTTP 回执丢失后仍按归属恢复，旧版通用 replay 看不到这些编号缓存。
- 安装脚本审查发现“变更完成前无回滚凭证”和“未核验 scanner 确已停止”两处缺口，交付前补齐失败恢复及幂等回滚验证。
- 最终环境构造真实探针：`final-private-native-probe.json`；两次普通 `agy` 启动退出 0，均有明确 SSH file-based storage 日志、unsigned TUI、独立目录和成功进程清理，未发模型输入、未完成 Google OAuth。
- 本机目录只读核验：三个原账号编号 1/2/3 保留，ACP ready，原生 profile 均未初始化；不会把这三个 ACP ready 宣称原生 ready。
- 集成发现旧 s57 replay 不认识新账号 scope，因此编号原生历史必须使用独立 `agy-native/archive-cache`。本机预览使用单独的 registered-only 扫描服务，保留现有 runner/control-client 代码、进程和配置；升级后的 control-client 可复用相同源/锁/游标。
- 修复 native signed_out 账号 logout 不推进 generation 的生命周期缺口，并在 spawn 前拒绝已撤销 lease；新 revision fence 与同 revision 幂等语义分开验收。
- 暂无 Fleet 第三方原生 live-send；官方 Remote Control 允许原生 TUI 与官方网页双向同步，不能据此宣称 Fleet 网页注入完成。

## 本机交付记录（2026-12-06）

- 开发提交 `a8039e2ed9871b751f9a38063481bc08fd2fa595`；经公开仓库复制为 `9d2e1d5094885fac9225c74ca74eb0f4c1a761b7`，更新 [PR191](https://github.com/dengyie/agent-fleet/pull/191)。三平台 [CI47581681554](https://github.com/dengyie/agent-fleet/actions/runs/47581681554) 已触发，不能用前一 head 的成功代替。
- 本机实际入口已原子切换至 `~/.local/share/agent-fleet/cli-previews/native-a8039e2ed987/`；安装树、验证源码与公开 PR 的客户端闭包逐项一致。这是固定版本的本机预览，不是正式签名发布，也不会自动跟随旧受管入口。
- 新增独立 `com.mango.agent-fleet-agy-native-sync` LaunchAgent，按 15 秒间隔扫描登记账号；新服务运行约 4 分钟时空闲瞬时 RSS 15,632 KiB、CPU 0%，stdout/stderr 为空。这是空闲观察，不是负载压测结果。
- 安装前后核验签名 current/previous 链接、旧运行时文件树、原配置/凭据/账号状态摘要和 runner/control-client PID 保持。旧运行时的本机差异及全部旧发布保留。
- 安装及回退脚本通过 10 个模拟故障场景：入口切换前即持久化 intent 和原入口，安装失败记录阶段；回退独立确认扫描服务已卸载后才移动 plist，重复回退幂等。
- 验证、安装与回退证据位于 `~/.cache/agent-fleet/verification/agy-native-terminal-20261206/`：`final-verification.json`、`native-preview-install.json`、`native-preview-before.json` / `native-preview-after.json`、`scanner-running-observation.json`。
- 回退：`python3 ~/.cache/agent-fleet/verification/agy-native-terminal-20261206/restore_local_native_preview.py`。它验证入口摘要、停止本次扫描服务并恢复前一 CLI；保留账号目录、历史、预览和证据。
- 两个真实 Google 账号的原生授权、真实模型请求及完整并发验收仍待用户在原生界面完成。Fleet 网页实时注入仍未实现。


### 实际安装入口验收

`installed-native-cli-acceptance.json` 记录真实 `~/.local/bin/agf`：账号编号仍为 1/2/3，十槽人类菜单和 JSON兼容；从独立未注册目录运行 `agf agy -3` 后进入普通 AGY 未登录界面，cwd/private HOME/XDG/文件认证均核验。旧项目菜单和 Fleet 对话提示均未出现；只发送 Ctrl-C，退出 0、原生进程组清理完成，CLI 6 次 GET、0 写尝试，没有选择登录或提交模型输入。原默认配置/日志和 ACP state 摘要不变，scope登记及独立scanner PID保持通过。验收脚本保持 Homebrew 原 sitecustomize 初始化后再加入只读 guard；真实服务环境的加密与同步依赖也已独立导入验证。

公开代码 head 的 macOS CI 已成功；Windows/Linux 当次状态仍在执行。上述本机与 fixture 证据不替代两个真实 Google 账号的完整授权、并发模型响应或 Fleet网页注入验收。
