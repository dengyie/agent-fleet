# 全流程测试与质量门禁

## Transcript 数据库深度审查与性能回归

契约：[索引与保留](../native-session-api.md#indexed-transcript-initialization-and-retention)；
[审查计划与测量](../superpowers/plans/2026-12-05-transcript-database-review.md)；
[生产验收与后端交接](../superpowers/plans/2026-12-05-transcript-production-rollout.md#2026-12-07-backend-handoff)。

```sh
python3 -m pytest -q tests/test_transcript_database_performance.py tests/test_transcript_repository.py \
  tests/test_native_delivery_receipts.py tests/test_transcript_index_repair.py tests/test_native_history_cache.py \
  tests/test_transcript_storage_policy.py tests/test_transcript_storage_report.py tests/test_transcript_retention_job.py \
  tests/test_review_store_retention.py tests/test_data_retention_indexes.py tests/test_workflow_retention.py \
  tests/test_performance_bounds.py tests/test_session_query_api.py tests/test_application_boundaries.py
python3 tests/transcript_database_probe.py --events 30000
```

使用真实 SQLite 和 50,000 指令预算验证热启动、正文/回执级联删除及小批历史清理，
覆盖无效/相对时间戳、时区与边界、批间新写入、回滚后重试、活跃会话前缀与扫描回绕，
以及索引原子升级、旧 writer、错误索引/未知数据库版本拒绝。诊断窗口复用已有后端
候选实现，验证最多读取最新 1,000 条、稀疏会话、鉴权与错误脱敏。新专项进入 Windows
和 macOS CI。独立 probe 只创建合成临时库，报告 SQLite 指令量和索引大小；不连接生产、
不运行 Agent，不把本机测量当成生产容量或延迟承诺。

上线兼容性还需运行真实 Chromium/HTTP 用例（`FLEET_PLAYWRIGHT_MODULE` 指向已安装的
Playwright）：

```sh
FLEET_PLAYWRIGHT_MODULE=/path/to/playwright python3 -m pytest -q tests/test_native_chat_frontend.py \
  -k 'history-pending-retry or history-pagination or agf-history-recovery or agf-live-recovery or agf-window-recovery'
```

`history-pending-retry` 先复现冷页 503 后原翻页请求丢失，再验证连续两次 pending
自动重试同一 before cursor、继续下一页、桌面/手机无重复消息及零控制/消息写入。

## Transcript 重复存储与容量诊断

大库发布预算与回滚回归：

```sh
python3 -m pytest -q tests/test_auto_deploy.py tests/test_release_layout.py
```

用例执行真实 SQLite backup 并核对完整 integrity/FK 校验，拒绝损坏索引和外键
孤儿；验证 root 配置有限预算、非法值在宿主动作前拒绝、systemd 运行/终止等待和
容器内外启动预算。真实进程测试覆盖校验子进程在原生阻塞阶段收到父进程取消后被
终止、回收；事务测试验证超时和中断后恢复原发布与原数据。生产前仍需隔离全库快照
及迁移演练，合成小库不能代替容量验证。

契约：[会话存储](../native-session-api.md#storage-inspection-and-node-history-boundary)；
节点缓存设计：[存储精简计划](../superpowers/plans/2026-12-04-transcript-thin-cache.md)。

```sh
python3 -m pytest -q tests/test_transcript_storage_policy.py tests/test_transcript_storage_report.py \
  tests/test_transcript_repository.py tests/test_transcript_retention_job.py tests/test_data_retention_indexes.py \
  tests/test_transcript_index_repair.py
python3 -m tools.session.transcript_storage --db /path/to/transcripts --sample-rows 500 --timeout 15
```

专项使用真实 SQLite 验证 Hub 默认关闭额外 raw 写入、显式开启/关闭与旧数据受限读取、
跨会话并发共享额度、raw 统计失败不阻断公开事件、UTF-8/旧转义 JSON/孤立 surrogate
兼容、过期会话与 raw 同事务清理以及失败回滚。诊断覆盖旧库、缺失/损坏库、采样和
字节上限、内容脱敏与进程级超时；不自动迁移或整理输入数据库。
索引修复专项覆盖真实孤儿行、独立快照逐行证明、批次中断续跑、锁竞争、事务回滚、
进度写入失败、快照变更/WAL 拒绝、正文恢复后保留，以及节点缓存和原始游标不变。
未知版本、缺失外键、额外删除触发器/依赖表（含表名大小写变体）和批次间 schema
变化均须在危险删除前拒绝；数据库异常注入验证已执行删除仍能事务回滚。
这是显式运维命令；测试通过不会触发生产删除或自动 VACUUM。
新增节点取回与旧记录回填专项：

```sh
python3 -m pytest -q tests/test_native_history_cache.py tests/test_review_node_sync.py \
  tests/test_supervisor_control.py tests/test_native_delivery_receipts.py \
  tests/test_handoff.py tests/test_handoff_routes.py
```

使用真实 JSONL、Flask、SQLite、签名命令和本地节点读取器，覆盖正文淘汰/原游标恢复、
并发页面合并、HTTP 回执丢失、源丢失/变化、秘密脱敏、凭据隔离、控制优先级、
存量引用回填不重传、迁移损坏拒绝、缓存额度和取回页短时保护。Windows/macOS CI
都运行本模块；Hub POSIX 命令库测试在 Windows 跳过，签名节点文件读取在两平台执行。
不运行真实 Agent、OAuth 或模型。这些结果不能代替线上备份、恢复和节点升级验收。

## 性能与内存基线

基线命令、查询计划观察和后续阈值记录在
[2026-12-01 性能基线](../superpowers/evidence/2026-12-01-performance-baseline.md)。
运行专项回归：

```sh
python3 -m pytest tests/test_performance_bounds.py tests/test_application_boundaries.py \
  tests/test_session_repository.py tests/test_transcript_cursors.py \
  tests/test_transcript_retention_job.py tests/test_transcript_repository.py \
  tests/test_session_ingest_api.py \
  tests/test_session_spool.py tests/test_session_uploader.py tests/test_session_upload_recovery.py \
  tests/test_agy_native_history.py tests/test_hermes_native_history.py tests/test_acp_transport_bounds.py \
  tests/test_agy_acp.py tests/test_native_tail_drain.py -q --durations=20
python3 tests/performance_probe.py --sessions 100000 --events 10000
```

性能门禁采用 SQLite VM 指令预算、目录扫描次数、缓存条目数和 `tracemalloc`
（10,000 条真实 SQLite 事件分页、8 MiB 源记录分块），避免跨平台毫秒/RSS 硬阈值。
新增 suite 同时进入 Windows/macOS CI；ACP 用独立 Python stdio 对端检查重复请求后的
pending/队列清空和进程/线程回收。迁移覆盖旧库回填、旧 writer、损坏/未来版本拒绝及原子回滚。

## 本机交互 CLI `agf`

命令/回执/采集边界见 [`agf` 契约](../native-cli-api.md)，逐平台证据与未完成项见
[CLI 验收记录](../superpowers/plans/2026-11-29-agent-fleet-cli-acceptance.md)。本次测试使用
Python fixture 进程、临时加密 spool 和临时 Hub/SQLite；不启动真实 Agent、模型或 OAuth。
macOS 上可执行的 Win32 故障替身测试不能替代真实 Windows ConPTY 验收；Windows 原生
测试只在对应主机运行。2026-11-30 的真实 Windows fixture、三平台 CI 和生产验收已通过，具体数量及未覆盖的官方 Agent 边界见上述验收记录。

```sh
PYTHONPATH=. python3 -m pytest \
  tests/test_agf_cli_contract.py tests/test_agf_posix_terminal.py \
  tests/test_agf_auth.py tests/test_agf_multiuser.py tests/test_agf_inventory.py tests/test_account_cli_login.py \
  tests/test_agf_human_ui.py tests/test_agf_agy.py tests/test_agf_agy_slots.py \
  tests/test_agf_windows_terminal.py tests/test_agf_windows_launcher.py tests/test_agf_launcher.py \
  tests/test_agf_supervisor.py tests/test_agf_control_recovery.py \
  tests/test_agf_packaging.py -q
```

专项覆盖命令/参数允许列表、中文/空格/代码文本、local-only 零凭据读取、Fleet 浏览器账号点击授权、
有效 CLI session 复用、只读 `agf status` 多用户/节点账号/客户端详情及敏感字段脱敏、真实 PTY
控制终端与信号、进程树清理、ConPTY 资源失败回收、精确原生绑定、终端 source 与消息分离、
脱敏及溢出、离线/丢响应重放、原 checkpoint 事件去重、只读 doctor、跨实例停止所有权、
签名消息/问题回答拒绝回执恢复、Hub operator 鉴权、v6→v7 原子迁移/损坏回滚和发布闭包。

`test_agf_human_ui.py` 验证裸 `agf` 菜单、Fleet 保存账号编号切换与取消保全、可读检查/原生
状态/任务事件、非终端行为、会话菜单的本机来源筛选及终端转义。`test_agf_agy.py` 同时覆盖
登录菜单选择已有账号/添加新账号、数字名称和编号分离、不可用账号拒绝及取消零写入。
取消登录覆盖仅列出进行中流程、单账号仍须选择、空目录只读 no-op、四类菜单退出零写入、
选中后账号/流程变化拒绝，以及回执丢失后复制完整命令、以原 token 恢复同一个取消操作。
非终端或携带显式恢复 token 时禁止推断新的流程 ID；原生默认账号不进入取消菜单。
`--json` 保留原有机器字段；发布闭包显式包含共用 `agf_ui.py`，不引入终端 UI 依赖。
本轮取消菜单和总览统一的范围与证据见[实施计划](../superpowers/plans/2026-12-03-agf-login-cancel-menu.md)。

`test_agf_inventory.py` 使用实际 Python 替身进程验证五区块状态、本机 CLI 版本/认证、
缺失/超时/未知区分、Windows batch 检出与拒绝执行、原生 AGY 目录仅作为发现证据、
本机与目标节点的身份归属及密钥输出过滤。总览额外覆盖同一目标才显示原生 `[0]`、
其他 Hub/节点保持本机标识，以及与账号列表一致的过期/停用/等待授权文案。
`test_provider_accounts.py` 额外覆盖成功登录
超过 handoff TTL 后原命令仍为 ready、旧版本错误状态的精确恢复、后续登录不能改写旧失败。

相关现有回归：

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
```

Windows fixture 命令（必须在真实 Windows 主机执行并保存独立结果）：

```powershell
$env:PYTHONPATH = '.'
py -3 -X utf8 -m pytest --basetemp C:\Temp\agf-tests `
  tests/test_agf_cli_contract.py tests/test_agf_windows_terminal.py `
  tests/test_agf_supervisor.py tests/test_agf_windows_launcher.py `
  tests/test_agf_packaging.py tests/test_agent_command.py -q
```

`bin` 仅属于签名客户端闭包。后端 `package-release.sh`、`auto_release.MANAGED` 与 overlay
清单必须继续一致；`test_backend_receiver_rejects_client_only_bin_root` 与既有 release ownership
门禁验证这条边界。最终总计、平台跳过原因和具体执行环境由最终验证回执补录，不把单个
专项通过记为三端 CI、真实 Agent 或线上验收通过。

跨 Agent 原生历史发现审查见[审查记录](../reviews/2026-11-28-native-history-discovery.md)
与[运行时契约](../native-provider-runtime.md#native-history-discovery-and-hermes)。新增专项覆盖
两种 Agy 原生目录、中文/空格自定义根、Codex 归档移动保留原身份和游标、Hermes
可见逐条用户/回答/工具、原生压缩副本与相同文本独立消息、NUL JSON 文本块、WAL/名称
更新、有界目录/消息分页、真实配额 gap、并发首次密钥初始化、append 后崩溃与重放、
SQLite 索引空库的原子 v1 初始化及损坏/未知版本拒绝，以及关闭时回收已 ACK 尾段、
失败 ACK checkpoint 不回收、重开后序号保持，以及六类 Agent 初始化写入失败后的身份恢复、
Agy 无标题空会话、身份 checkpoint 故障后原事件去重。双平台 CI 与 SESSION-01 选择新增专项。

```sh
python3 -m pytest tests/test_native_history_discovery.py tests/test_hermes_native_history.py \
  tests/test_agy_native_history.py tests/test_native_delivery_receipts.py tests/test_native_initialization_recovery.py tests/test_control_client_cli.py tests/test_review_node_sync.py \
  tests/test_native_agent_storage.py tests/test_session_spool.py tests/test_session_upload_recovery.py -q
```

Agy 本地 SQLite/protobuf 历史采集见[运行时契约](../native-provider-runtime.md#existing-local-antigravity-cli-history)
和[实施计划](../superpowers/plans/2026-11-28-agy-native-history.md)。真实原生形状 fixture 经过
加密 spool、临时 SQLite/Flask HTTP，覆盖目录发现、原生名称、逐条对话/工具、只读校验、
有界分页、活动行快照、WAL/名称更新、丢响应、append 后崩溃、重放前收据恢复、真实配额 gap、
并发扫描、损坏/旧 schema/未来 checkpoint、停止和完整可见内容脱敏。Windows/macOS CI
与 SESSION-01 显式选择新 suite，无 Agent/模型/OAuth 调用。

```sh
python3 -m pytest tests/test_agy_native_history.py tests/test_review_node_sync.py \
  tests/test_session_spool.py tests/test_session_upload_recovery.py \
  tests/test_session_bridge.py tests/test_native_metadata_recovery.py -q
```

导入会话维持 unmanaged/read only；历史增量 token 无法从终态数据库还原，
已有终态行的追溯改写、其他 vendor schema、私有账号 profile 自动历史导入不在本次支持范围。


会话上传的有限轮次与停止恢复见[运行时契约](../native-provider-runtime.md#finite-session-upload-and-cooperative-shutdown)
及[实施计划](../superpowers/plans/2026-11-27-session-upload-pass-recovery.md)。专项使用真实
加密 spool、RunnerCapture 和临时 Hub/SQLite/HTTP，验证持续追加不会延长本轮、停止后
不发下一批、在途 ACK 持久化、丢响应后按原事件 ID 恢复、重放停止释放 writer owner，
以及后台停止后的最终 close 事件仍上传。Windows/macOS CI 显式执行新 suite。

```sh
python3 -m pytest tests/test_session_upload_recovery.py tests/test_session_uploader.py \
  tests/test_session_spool.py tests/test_session_bridge.py \
  tests/test_review_node_runner_capture.py tests/test_dispatch_capture_reliability.py -q
```

停止仍等待当前传输调用和 ACK checkpoint；任意注入传输的硬超时不在该专项证明范围。
不调用真实 Agent CLI、OAuth 或外部模型，不修改浏览器 API 或持久 schema。

VM 原生执行与流式可靠性参考[vm2api 源码对照](../research/vm2api-architecture-reference.md)及
[实施计划](../superpowers/plans/2026-11-27-vm-native-stream-reliability.md)。专项覆盖
64KiB 增量分帧、UTF-8 任意断点、1MiB 边界、合并帧、部分 EOF、写锁/管道反压截止、
派发前取消、close 唤醒、首个错误保持、回收失败/未知时不报成功且保留 owner、重启后
禁止新进程，以及Windows空Job证明释放后不被PID复用/全局快照失败推翻，以及
原生进程尚未结束时公开 Hub HTTP 已读到文本/工具的真实整链证据：

```sh
python3 -m pytest tests/test_acp_transport_bounds.py tests/test_agy_acp.py \
  tests/test_acp_lifecycle_races.py tests/test_acp_interactions.py \
  tests/test_supervisor_process.py tests/test_supervisor_attach.py \
  tests/test_review_runner_control.py tests/test_round5_windows_process.py -q
```

使用独立 stdio 进程、实际 Supervisor/加密 spool/临时 SQLite/Flask HTTP；不调用真实
Agent、外部模型或 OAuth。Windows/macOS CI 运行已有 ACP suite 和新增回收守卫；真实 VM
隔离、供应商授权与模型输出的验收仍需单列证据，不能由 fixture 推断。

AGY 多 Google 账号、临时 OAuth 密文、签名控制、不可变任务账号、节点私有 profile、
重启恢复及账号隔离见[账号 API](../native-provider-accounts.md)与
[实施计划](../superpowers/plans/2026-11-25-agy-multi-account.md)：

```sh
python3 -m pytest tests/test_agy_accounts.py tests/test_provider_accounts.py \
  tests/test_provider_account_binding.py tests/test_provider_account_control.py \
  tests/test_provider_account_e2e.py -q
```

AGY 本人交互授权专项使用真实 Flask/SQLite/签名 outbox，覆盖其他管理员的续聊、
原生审批与助手入口拒绝、默认账号原任务所有权、停用后的原普通消息回执恢复、
未知绑定 fail-closed、存储错误脱敏和管理员停止。原生审批 fixture 绑定真实任务；
不运行真实 AGY、OAuth 或模型。无新增数据库字段/迁移。
`test_agy.py` / `test_agy_acp.py` 另用真实独立子进程验证默认账号的ambient API/GCP
清理、固定`oauth-personal`握手、执行不弹浏览器/不自更新及默认目录不被创建或迁移。

```sh
python3 -m pytest tests/test_agy_session_admission.py tests/test_acp_interactions.py \
  tests/test_agy.py tests/test_agy_acp.py \
  tests/test_native_session_api.py tests/test_session_interactions.py \
  tests/test_assistant_session_capabilities.py tests/test_session_model_takeover.py -q
```

用户主动登录的[网页 / CLI SOP](../native-provider-accounts.md#用户主动登录-sop网页--fleet-cli)
使用同一组公开 HTTP API。CLI 专项在真实本地 HTTP/SQLite 上使用 Fleet 管理员登录，
仅脚本化节点回报，验证 create/list/show 不触发登录、显式 login 的原流程绑定、
中断后显式取消、原 token 找回丢失回执、鉴权撤销、隐藏输入与错误脱敏；不访问 Google、
不启动 AGY 或模型。Windows 对 Hub POSIX store 测试跳过，客户端验证与直接脚本帮助测试仍运行。

```sh
PYTHONPATH=. python3 -m pytest tests/test_provider_accounts_cli.py tests/test_provider_accounts.py \
  tests/test_provider_account_control.py tests/test_provider_account_e2e.py tests/test_cli_stdlib_imports.py -q
```

T3 的 ACP profile 启动目录契约和旧目录 fail-closed 回归单独入口：

```sh
python3 -m pytest tests/test_agy.py tests/test_agy_acp.py tests/test_agy_accounts.py \
  tests/test_provider_account_binding.py tests/test_provider_account_e2e.py -q
```

该入口检查 `--gemini-dir`、`--app-data-dir` 显式绑定于每个账号，并拒绝
profile 内遗留的 `antigravity-cli` / `antigravity` 账号数据；空目录和 T3 的
`antigravity-cli/skills` 结构允许且不扫描其内容。独立 peer 会验证
登录、探测、登出和受管 worker 的实际 argv。续聊 recipe 仍携带原 account ID，
不会退回机器默认登录。它不代表真实 Google 双账号授权或外部模型验收。

整链用独立本地子进程实现登录/ACP 对端，实际经过 Flask、SQLite、签名队列、
ControlClient、两个受管 worker，验证登录无 prompt、重试找回、账号 A 停用/退出
不影响 B、凭据清除而历史保留；不运行真实 AGY、Google 或模型。专项列入
Windows/macOS CI；真实供应商登录仍需单独验收。

AGF 人工操作与 Google 身份显示回归：

```sh
python3 -m pytest tests/test_agf_agy_identity.py tests/test_agf_human_ui.py tests/test_agf_agy.py -q
```

使用有界本地日志夹具重放当前成功认证的准确标记，并经真实 HTTP/SQLite 目录验证邮箱进入
JSON 和编号菜单。跨所有者、Hub、节点、revision、流程、PID、时间窗、链接、歧义及超限
证据均不能产生邮箱；没有凭据正文、OAuth 或模型调用。原生 `agy` 的普通终端登录与 Fleet
ACP 任务选择保持独立；账号列表明确说明该边界。

网页账号管理与任务选择使用真实 Hub/SQLite 和 Chrome，脚本化节点状态回报，
不调用真实 Google 或模型。桌面与手机均覆盖写响应丢失后刷新恢复、原 token、
授权码不落浏览器存储、账号间取消隔离、停用后禁止新任务，以及已接收任务恢复
保留原绑定。刷新节点目录及切换 Agent 后返回 AGY 不得清空所选账号；已禁用账号
在刷新后仍阻断发送，不得改用默认登录。使用现有 Playwright 和 Chrome（CI 设置 `chromium`）：

```sh
FLEET_PLAYWRIGHT_MODULE=/path/to/node_modules/playwright FLEET_BROWSER_CHANNEL=chrome \
  python3 -m pytest tests/test_provider_accounts_frontend.py -q
```

账号任务领取专项沿用上述五个 suite；[领取授权修复计划](../superpowers/plans/2026-11-26-provider-account-delivery-guard.md)
记录 main 基线的 4 个失败证据。新增真实 HTTP/SQLite 回归覆盖：禁用/退出已提交但节点
尚未执行、管理员降权/停用、账号服务缺失或存储失败时不领取；队首受阻不影响后续任务，
恢复授权后领取原任务；账号写锁持续至 task lease commit，错误后释放；精确账号/owner/
machine 匹配、1501 条授权绑定且 SQLite 参数限额为 32、并发领取唯一 lease、失败回滚，
临时授权关系不进入持久 schema。禁止访问真实 Agent 或 Google。

Hub 的 signed-command SQLite 权限守卫使用 POSIX owner，因此 Windows 对完整
Hub/签名存储用例按平台跳过；实际节点登录/NTFS ACL/worker lease/generation
取消测试仍在 Windows 执行，完整 HTTP→签名队列→节点链路在 Linux/macOS 执行。

自动部署发布事务、配置中的 SQLite 快照清单、schema rollback、receiver 与应用配置边界：

```sh
PYTHONPATH=. python3 -m pytest tests/test_auto_deploy.py \
  tests/test_review_store_auto_release_rollback.py tests/test_release_layout.py -q
```

`auto-deploy.example.json` 的回归检查要求快照清单包含默认 Supervisor outbox `var/supervisor/commands.db`。已安装宿主 receiver 使用独立的 `/etc/agent-fleet-deploy.json`，需按同一清单单独核验；更新应用包不会更新此 root 配置。

Supervisor Windows 进程树、跨实例取消与 leader 退出后的 orphan 存活判定：

```sh
PYTHONPATH=. python3 -m pytest tests/test_round5_windows_process.py \
  tests/test_review_runner_control.py tests/test_supervisor_process.py -q
```

Windows Job Object 不随 Supervisor 句柄自动持久化。恢复时如果原 leader 已退出，必须检查仍挂在其 PID 下的后代；有存活后代或无法枚举时返回 `liveness_unknown`，不能把会话投影为已结束。以上测试用受控进程表覆盖该 Windows 分支；真实 NTFS/Win32 生命周期仍由 Windows CI 执行。

该组还通过两个共享同一 `manifest_dir` 的 Supervisor 实例并发替换同一会话清单和 owner 身份记录，确保各自使用唯一同目录临时文件；原子替换失败时清单保留原内容并尽力清理临时文件，外部错误仍为 `manifest_write_failed`。这些写入回归和 Windows orphan 存活回归也显式列入 Windows、macOS CI。

Windows 同时替换目标的临时 access/share/lock 拒绝（原生错误 5/32/33）最多尝试六次，主动退避等待合计 150ms；持续拒绝仍失败，其他存储错误不重试。测试保留两个写入者真实同时替换，并覆盖短暂争用恢复、持续拒绝保留旧文件和其他错误立即失败；仅重试文件发布，不重跑 Agent 命令。

电脑 Agent 的节点启动目录、原启动请求找回、请求字段绑定与并发/取消回归见[原生任务 HTTP 契约](../native-task-api.md)。目录、启动和主助手共用应用服务；新回归 `tests/test_native_task_api.py` 在 Linux、Windows、macOS CI 执行。

原生会话的消息响应丢失恢复、事件 tail/before/after 游标、会话目录快照分页，以及原生名称、客户端/模型元数据、逐事件可见内容与 source-record 隔离见[原生会话 HTTP 契约](../native-session-api.md)。元数据专项验证两台平台实际 Agent 记录形状、Claude 版本映射、Pi 格式版本排除、ZCode/Hermes 只读 store 提取、保留会话有限 head/tail 回补、稳定事件 ID 丢响应恢复、损坏 checkpoint fail-closed、SQLite/HTTP 投影填空而不覆盖新值及内容游标不变。专项及相关现有 HTTP、SQLite、采集器、前端状态、交互回答和 Supervisor 回归：

接管目录回归（[故障与修复记录](../reviews/2026-11-28-session-takeover-directory.md)）：
超过首页的只读历史回填后，能力筛选仍可找到原可控 session，进入
原上下文且发送仍使用原签名队列；覆盖空匹配页继续分页、筛选绑定 cursor、撤销权限、
全局签发开关、有界读取及存储错误脱敏。主助手 `session.list` 共用该分页。
浏览器执行桌面与 390px 窄屏：

```sh
python3 -m pytest tests/test_native_session_api.py tests/test_session_access_consistency.py \
  tests/test_assistant_vm_sessions.py -q
FLEET_PLAYWRIGHT_MODULE=/path/to/playwright python3 -m pytest \
  'tests/test_native_chat_frontend.py::test_native_chat_browser[directory-capability-backfill]' -q
```

元数据的来源、实际复现、分层实现和覆盖边界见[元数据恢复 Review](../reviews/2026-11-25-native-session-metadata.md)及[实施计划](../superpowers/plans/2026-11-25-native-session-metadata-recovery.md)。Codex v5 的 thread-store 名称需同时核对线程 ID、cwd 和 rollout 路径；不猜测其他 `state_*.sqlite` 版本。

ZCode 桌面 idle 扫描从精确会话的只读 SQLite store 补齐已完成工具调用/结果；专项还验证运行中工具行作为安全游标屏障、桌面消息/元数据仅在 spool 持久化后确认、原子 checkpoint 发布失败保留旧状态、损坏的旧 checkpoint fail-closed、重试去重、配额与存储失败、隐藏推理过滤和数据库路径不泄漏：

```sh
python3 -m pytest tests/test_review_node_sync.py tests/test_native_agent_storage.py \
  -q
```

节点私有 JSON checkpoint 复用的 `atomic_private_json` 还要求 replace 失败时保留
旧记录并清理唯一暂存文件；此精确回归同时加入 Windows、macOS Agent adapter CI：

```sh
python3 -m pytest tests/test_workflow_runner_source.py \
  -k atomic_private_json_replace_failure -q
```

包含会话桥接、Hub API、CLI/native transcript 等相关回归的较宽范围命令：

```sh
python3 -m pytest tests/test_review_node_sync.py tests/test_native_agent_storage.py \
  tests/test_native_transcript_detail.py tests/test_zcode_session_binding.py \
  tests/test_session_bridge.py tests/test_session_query_api.py \
  tests/test_native_session_api.py -q
```

```sh
PYTHONPATH=. python3 -m pytest tests/test_session_schema.py \
  tests/test_session_bridge.py tests/test_native_chat_frontend.py \
  tests/test_native_metadata_recovery.py \
  tests/test_native_session_api.py tests/test_session_query_api.py \
  tests/test_agent_lifecycle.py \
  tests/test_session_repository.py tests/test_transcript_repository.py \
  tests/test_transcript_cursors.py \
  tests/test_session_interactions.py tests/test_adoption_control_http.py \
  tests/test_adoption_control_guard.py tests/test_supervisor_control.py \
  tests/test_zcode_session_binding.py tests/test_native_continuation.py \
  tests/test_review_node_sync.py -q
```

此专项还覆盖 Supervisor 消息操作 schema v1→v2 的原子升级、预版本化库初始化、损坏同名表拒绝、NULL token digest 存储约束、已填充表中约束探测的唯一键碰撞，以及既有消息/命令保留；`tests/test_supervisor_control.py` 另通过真实 SQLite 并发让两个不同终态回执竞争，验证只有首个提交被持久化并写入一条终态审计。审查发现、根因和边界见[后端深度 Review](../reviews/2026-11-24-backend-deep-review.md)。

受管续聊的逐轮快照、Windows NTFS ACL 所有者边界、Git 安全读取、SQLite 幂等/迁移、丢包恢复、HTTP 鉴权和原任务结果隔离：

```sh
python3 -m pytest tests/test_continuation_results.py tests/test_task_patch_bounds.py \
  tests/test_task_summary_collection.py tests/test_native_continuation.py \
  tests/test_supervisor_control.py tests/test_native_chat_frontend.py \
  tests/test_release_layout.py -q
```

Windows CI 的原生 Artifact Export probe 验证 NT 固定句柄、junction、ADS、共享写入拒绝和有限读取。`tests/test_continuation_results.py` 覆盖 Administrators/SYSTEM 所有者和 OWNER RIGHTS。真实 NTFS 上的私有结果队列创建、共享写入目录下的源码拒绝和不安全旧队列拒绝，由 Windows CI 显式执行 `tests/fixtures/workflow/windows_artifact_probe.py::test_windows_shared_cache_keeps_results_private`。Windows 上依赖 POSIX `st_uid/getuid` 的 Hub signed-command 测试按平台跳过，由 Linux 和 macOS 执行。

`test_continuation_results.py` 还覆盖 prepared/live/terminal 崩溃草稿、超过一批待恢复记录时的精确会话 fence、cwd/attempt/process-group 变更隔离、执行前磁盘失败、二进制补丁拒绝、不可变 after-tree 测试证据、32 条失败上传后的公平重试，以及 dispatch 默认值/损坏数据和分页索引定义的原子迁移拒绝。浏览器 `continuation-results` 场景通过真实 HTTP/SQLite 在桌面和手机宽度检查按需详情、20+3 分页与暂停/恢复竞态；不运行真实 Agent CLI。

agy 原生 Runner 接入、精确 ID 续聊、可见文本/工具 NDJSON、元数据和消息块身份回归：

```sh
python3 -m pytest tests/test_agy.py tests/test_native_transcript_detail.py \
  tests/test_agent_profiles.py tests/test_agent_capability_layers.py \
  tests/test_release_layout.py \
  tests/test_cross_platform_agents.py tests/test_discovery.py \
  tests/test_session_bridge.py tests/test_review_node_sync.py -q
FLEET_PLAYWRIGHT_MODULE=/path/to/existing/playwright FLEET_BROWSER_CHANNEL=chrome \
  python3 -m pytest tests/test_native_chat_frontend.py -q
```

`results` 浏览器场景经真实 Hub/SQLite HTTP 检查原任务 diff/文件/测试摘要、按需读取、
纯文本 XSS 边界、迟到响应取消及 1440/390px。新节点测试加入 Windows/macOS CI。
测试不运行真实 vendor CLI 或外部模型；安装状态与真实供应商验收单列。

Agy ACP 原生审批回路及旧交互兼容入口：

```sh
python3 -m pytest tests/test_acp_interactions.py tests/test_session_interactions.py \
  tests/test_agy_acp.py tests/test_acp_transport_bounds.py \
  tests/test_acp_lifecycle_races.py \
  tests/test_session_bridge.py tests/test_native_session_api.py \
  tests/test_supervisor_control.py tests/test_supervisor_process.py -q
```

`test_real_acp_permission_http_capture_signed_answer_and_ack` 实际启动 Supervisor
受管 worker 和独立 stdio 对端，经过 RunnerCapture 加密 spool、runner HTTP、临时
SQLite、operator 问题预约、签名 poll、独立恢复的 Supervisor、私有 mailbox 和
ACP 响应写出，再验证成功回执、单条回答事件和恢复运行态。并发和响应丢失只生成
一条命令，普通消息／旧问题回答保持原协议。另验通用 control 接口不能绕过预约、
未协商或非受管来源不能取得审批能力、owner 进程身份不符拒绝、迟到 ACK 不能
声明成功、功能门禁、权限及 SQLite 失败脱敏。以上是本地严格对端证据，不代表
真实供应商 CLI、外部模型或 Windows/macOS 实机验收。

服务动作授权与重放恢复、SQLite owner/idempotency grant 的并发 HTTP 竞争、版本 fencing 和审批消费：

```sh
PYTHONPATH=. python3 -m pytest tests/test_approval_repository.py \
  tests/test_platform_service_actions.py tests/test_platform_service_action_runtime.py \
  tests/test_platform_submit_approvals.py tests/test_platform_submit_http.py \
  tests/test_platform_submit_e2e.py -q
```

`test_concurrent_http_approval_requests_replay_one_grant` 通过真实 HTTP 与 SQLite 同步两个相同请求，验证两个响应都恢复同一待审批 grant、只持久化一条记录；并发批准、consuming 无命令重启恢复、命令已写入但 grant 尚未消费的重启恢复也使用真实临时 SQLite 覆盖。相关根因和红绿证据见[后端深度 Review](../reviews/2026-11-24-backend-deep-review.md)。

Workflow dispatch、lease fencing、源代码产物跨 Task/Workflow 双库提交恢复、review/test 回执丢失和取消/不确定执行恢复：

```sh
PYTHONPATH=. python3 -m pytest tests/test_workflow_dispatch.py \
  tests/test_workflow_coordinator.py tests/test_workflow_control.py \
  tests/test_workflow_task_recovery.py tests/test_workflow_coding_delivery.py \
  tests/test_workflow_review_execution.py tests/test_workflow_test_execution.py -q
```

该组以真实临时 SQLite、受控执行端和故障注入验证持久意图、原执行绑定、迟到回执、崩溃与取消边界；不代表所有 Provider/Runner 与生产环境已完成外部验收。深审范围和具体边界见[后端深度 Review](../reviews/2026-11-24-backend-deep-review.md)。

大文本回归覆盖三万 Unicode 字符的有界分片、工具字段预览的明确截断标记，
以及完整可见工具输出经过真实 RunnerCapture、加密 spool、HTTP 和 SQLite 后
可在 source archive 找回，而普通聊天读取继续排除这些归档行。旧 print 身份
不会因保留 ID 就获得 ACP 续聊能力；未协商 resume 的新会话可完成但不可续聊。

全 Agent 的协议、可见文本增量、工具、原生审批、模型/名称和历史质量证据见
[Agent 观测契约](../agent-observability.md)。`agent_evidence` 为只读追加 DTO，不授予
操作权限；SQLite v6 原子迁移、损坏旧库、HTTP 鉴权、并发事实合并、不可伪造重放及
JavaScript 实际解析入口：

```sh
python3 -m pytest tests/test_agent_evidence.py tests/test_session_repository.py \
  tests/test_agent_capability_layers.py tests/test_native_transcript_detail.py \
  tests/test_native_session_api.py tests/test_session_interactions.py \
  tests/test_frontend_contracts.py tests/test_session_frontend_contracts.py \
  tests/test_boundaries.py tests/test_frontend_separation.py -q
FLEET_PLAYWRIGHT_MODULE=/path/to/existing/playwright FLEET_BROWSER_CHANNEL=chrome \
  python3 -m pytest tests/test_agent_capability_frontend.py \
  tests/test_native_chat_frontend.py -q
```

首次迁移不扫描完整历史，未重放的旧会话显示未知；usage 和内部 reasoning 当前未进入
公开会话契约。专项测试只访问临时 HTTP/SQLite/Node parser，不能代填各平台真实 Agent
及模型验收。浏览器缺依赖或未配置跳过时须另跑有依赖的浏览器门禁。

官方插件及 GitHub CLI 的节点接入、设备码任务与验收边界见[官方插件文档](../platform/official-plugins.md)。

请求级模型、五项 Token、耗时、费用来源、重试与交互验收详见[请求元数据测试矩阵](request-metadata.md)。

侧栏收放归入 `UI-01`：`test_navigation_session_browser[sidebar-motion]` 在真实浏览器中暂停原生过渡，验证侧栏与主内容处于中间位置、同一个切换按钮的纵向位置和尺寸保持一致、快速反向无跳变、收起状态刷新后保留，以及 768/767px 断点、390px 抽屉焦点循环、Esc/遮罩关闭和减少动画偏好。复用现有 UiIcon，不增加动画库或后台接口。

尚未完成的真实浏览器、接管、凭据、Browserbase 与通知工作见[待确认实施决策](browser-notification-proposal.md)；该提案不是已批准规格或通过证明。

Windows / macOS 各 Agent 的安装、执行、原生续聊、模型接管与外部验收边界见[双端 Agent 验收矩阵](agent-platform-acceptance.md)。

电脑 Agent 的网页新建、会话目录、阅读与续聊交互设计见[原生 Agent 网页工作区实施计划](../superpowers/plans/2026-11-21-native-agent-web-workspace.md)。本轮前端实现、公开 API 接点、真实浏览器测试及等待后端的边界见[网页前端接入](../native-web-frontend.md)。新建目录测试使用测试 app 暴露的真实 TaskService；不能据此宣称产品 HTTP 接口或线上节点已验收。

这份文档是测试入口。可执行范围定义在 [journeys.json](journeys.json)；逐阶段断言、审查回归和证据核验见 [test-chains.md](test-chains.md)；外部验收见 [release-acceptance.md](release-acceptance.md)。测试用例、门禁和文档必须随功能一起更新。

## 为什么需要这套门禁

2026-10-03，助手把 `workspace.list` 等内部名称直接发送给 OpenAI 兼容接口。真实上游只接受 `[A-Za-z0-9_-]{1,64}`，返回 400；网关转成 502，用户没有收到回复。旧测试服务也接受带点名称，浏览器测试又直接替换了模型执行器，因此两层测试都没有验证真正失败的边界。

回归原则：测试模型服务独立校验公开协议，不能导入被测序列化器来生成期望值；至少有一条浏览器流程经过真实账号 Cookie、调度器、HTTP 适配器、工具、文件、产物和对话恢复。HTTP 202、`/healthz` 200、`configuration_ready=true` 和大量单元测试通过，都不能代替最终回复及真实产物验收。

## 测试分层

| 层级 | 验证内容 | 外部边界 |
|---|---|---|
| 单元/契约 | 类型、状态机、协议、校验、预算、签名、路径、解析 | 可控输入与故障注入 |
| 集成 | 真实 SQLite、HTTP Hub、账号会话、调度器、provider factory、工具和文件、节点 journal | 外部模型、节点及邮件按用例明确模拟 |
| 浏览器贯穿 | 真实 Chrome/Chromium → 账号登录 → 发任务 → 工具 → 回复 → 预览/下载 → 关闭/刷新恢复 → 失败可见 → 退出 | 模型 HTTP 服务为严格 loopback fixture，浏览器不替换 provider |
| 外部验收 | 每个真实模型、真实收件箱、已启用远程节点、TLS/代理/静态产物和部署回滚 | 必须在相应环境执行，CI 不可代填通过 |

全流程意味着矩阵中的每条能力都有可运行的成功、异常或边界证据，不意味着对所有外部模型的无限输入和未来故障作保证。功能 gate 关闭、外部环境缺失或未执行的项，应写 `not_run` / `blocked` 并记录原因，不能记为通过。

## 一条命令运行完整门禁

需要 Python 3.10+、Node.js 和 Playwright 浏览器。测试依赖与运行依赖分离：

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-test.txt
npm install --prefix /tmp/fleet-browser --no-audit --no-fund --package-lock=false playwright@1.63.0
/tmp/fleet-browser/node_modules/.bin/playwright install chromium
FLEET_PLAYWRIGHT_MODULE=/tmp/fleet-browser/node_modules/playwright \
FLEET_BROWSER_CHANNEL=chromium \
FLEET_SCREENSHOTS=/tmp/fleet-test-evidence/browser \
PYTHONPATH=. .venv/bin/python -m pytest tests -q \
  --require-journeys \
  --journey-report=/tmp/fleet-test-evidence/journeys.json \
  --junitxml=/tmp/fleet-test-evidence/results.xml
```

macOS 已安装 Chrome 时可用 `FLEET_BROWSER_CHANNEL=chrome`，其余参数不变。单独运行 `pytest` 可以进行快速局部开发，但缺少浏览器依赖会跳过相关测试，**不能作为发布凭据**。发布只接受带 `--require-journeys` 的完整运行。

局部调试：

```bash
PYTHONPATH=. .venv/bin/python -m pytest tests/test_full_flow.py -q
PYTHONPATH=. .venv/bin/python -m pytest tests/test_platform_provider.py tests/test_platform_provider_canary.py tests/test_provider_transport_boundaries.py tests/test_http_transport.py -q
PYTHONPATH=. .venv/bin/python -m pytest tests/test_account_smtp_transport.py tests/test_journey_gate.py -q
PYTHONPATH=. .venv/bin/python -m pytest tests/test_acceptance_flow.py tests/test_platform_acceptance_check.py tests/test_acceptance_deadline.py -q
# 浏览器测试仍需上面的 FLEET_PLAYWRIGHT_MODULE / FLEET_BROWSER_CHANNEL
PYTHONPATH=. .venv/bin/python -m pytest tests/test_full_flow_browser.py -q
```

## 产品流程目录

每行的具体测试 node ID、验收标准和模拟边界以 [可执行矩阵](journeys.json) 为准；一条测试可为多个流程提供证据，但不会因此变成多个独立执行结果。

| ID | 流程 | 层级 |
|---|---|---|
| AUTH-01 | 登录、页面守卫与退出 | browser |
| AUTH-02 | 邀请注册与邮箱验证码 | integration |
| AUTH-03 | 密码、角色和管理员管理 | integration |
| AUTH-04 | 鉴权、CSRF及限流 | integration |
| MAIL-01 | SMTP与one-mail传输 | integration |
| ASSIST-01 | 浏览器到模型与产物的完整流程 | browser |
| ASSIST-02 | 持久化、幂等和进程重建 | integration |
| MODEL-01 | 工具协议与流式响应 | contract |
| MODEL-02 | 模型异常、超时及错误证据 | integration |
| RUN-01 | 排队与运行中的取消 | integration |
| RUN-02 | 并发、租约和崩溃恢复 | integration |
| CONFIG-01 | 模型工作区选择与配置快照 | integration |
| FILES-01 | 工作区、沙箱和产物安全 | integration |
| USAGE-01 | 用量预算与异常记账 | integration |
| NODE-01 | 远程节点投递、回执和幂等 | integration |
| WINDOW-01 | 执行窗口连接及租约 | integration |
| MEMORY-01 | 记忆管理和显式注入 | integration |
| MONITOR-01 | 监控、健康证据及事件 | integration |
| ACTION-01 | 只读诊断和审批操作 | integration |
| SCHEDULE-01 | 定时任务和重复触发 | integration |
| SESSION-01 | CLI会话采集与补丁交付 | integration |
| PROMPT-QUEUE-01 | 原生会话待发队列、恢复与权限边界 | browser |
| SSE-01 | 实时重连、分页与撤销 | integration |
| ADOPT-01 | 会话接管与撤销 | integration |
| BACKUP-01 | 一致备份、加密和恢复 | integration |
| UI-01 | 控制台页面和文本渲染 | browser |
| RELEASE-01 | 发布探活与验收CLI | integration |
| BROWSER-01 | 浏览器离线网络边界 | contract |
| BROWSER-02 | 单次表单提交审批 | integration |
| WEB-AGENT-01 | Muse 本地桥接、签名命令及重复派发保护 | integration |
| MUSE-WORKSPACE | 独立登录态、原生多会话、卡片与审批 | integration |
| GATE-01 | 全流程门禁自身 | contract |

## 新增贯穿测试如何工作

- `tests/support/strict_provider.py` 是独立的 HTTP 协议对端，验证工具名、JSON Schema、历史 tool-call ID、工具结果及认证。它不导入产品 serializer 或工具定义，因而能拒绝本次事故中的错误请求。
- `tests/support/full_flow.py` 启动临时 Hub 和真正的 `start_platform_run_scheduler`。模型凭据是一次性 fixture 值。数据库、工作区、下载内容和邮件记录全部在 pytest 临时目录，未接生产。
- `tests/test_full_flow.py` 从真实 HTTP 登录开始，验证邀请、注册、密码重置、停用、跨用户404、最终回复、产物字节/哈希、重复提交、重新创建 app 后恢复、取消和故障持久化。
- `tests/test_full_flow_browser.py` 不替换模型工厂；页面关闭后释放已阻塞的模型请求，再新开页面验证后台完成。四次工具调用必须留下真实事件，下载文件必须与实际写入内容一致。502 后刷新必须仍显示错误，不能丢掉上一条成功回复。
- `tests/test_account_smtp_transport.py` 进行实际 TLS/STARTTLS、SMTP AUTH 和 MIME 投递；验证不可信证书被拒绝、SMTP DATA 失败不被当作成功或自动重试。测试 CA 只在该 fixture 内受信任。
- `tests/test_acceptance_flow.py` 串联真实账号验收入口、模型 HTTP、节点 HTTP poll/receipt、journal、最终报告与恢复；验证越权 wire 工具没有本地或节点副作用，权限覆盖不能改变冻结策略，Hub 重启后仍只允许 list，已提交响应超时后可通过对话/token 找回唯一 Run。`tests/support/loopback_node.py` 使用产品 NodeClient/Transport 和独立目录，不能代替实际远程主机验收。
- `tests/test_platform_journal_admission.py` 用共享 SQLite 与独立客户端验证崩溃重投、并发准入、迟到回执及终态不可覆盖；阻塞 executor 时另一个命令仍能执行，证明数据库事务没有跨过执行边界。`tests/test_platform_browser_results.py` 验证实际 JSON 字节预算、数值精度、非有限数、Unicode 与 PNG 类型边界；错误结果不得作为成功回执持久化。

- `tests/test_platform_schedule_recovery.py` 验证实际租约到期回收、活跃重复 tick、两实例并发回收、迟到完成不可覆盖、完成时刻与下次执行计算，以及超过目录首页的到期任务发现。全部使用临时 SQLite 和注入时钟，不发送通知或执行外部动作。

- 功能根因回归纳入 `CONFIG-01`、`NODE-01`、`SCHEDULE-01`、`FILES-01` 和 `RELEASE-01`：排队 Run 固定模型地址与凭据引用，最终工作区决定默认节点；定时任务容忍正常轮询延迟，手动触发执行过期任务；节点回执在断网、HTTP 错误、确认丢失和重启后补传，保留原 worker 且不重执行，Hub 已判定的 unknown 保持不变；连续发布和回退源树不重用版本名，跨过中间发布仍能更新；文件覆盖按替换后的实际大小检查配额。测试使用临时数据库、文件、进程回执与注入传输，不证明线上节点或部署已经升级。

- `tests/test_platform_schedule_memory_validation.py` 通过真实 Flask/SQLite 验证字段类型、布尔启用值、Unicode、数值溢出和版本前置条件；非法输入返回稳定 400，且不新增或更新记录。合法布尔值和整数版本的兼容性同时检查。

- `tests/test_task_patch_bounds.py` 将 UTF-8 patch 从认证 runner POST 贯穿至 SQLite 和 operator GET，验证 Hub 再脱敏、100 KiB 内含截断标记、历史行读取边界、非法类型/Unicode 不写入，以及重复处理稳定性。

- `tests/test_task_summary_collection.py` 和 `tests/test_task_summary_contract.py` 验证 20 KiB 文件读取与完整 JSON 存储边界、文件替换/增长时的身份检查和描述符关闭，以及真实 runner HTTP 的非法摘要拒绝。计数必须是非负且不超过 JavaScript 安全整数范围的整数；耗时必须有限且非负。失败名称最多 20 条、每条 200 字符，同时受完整 JSON 的 UTF-8 字节预算限制。缺失文件保持可选，存在但损坏的摘要返回有界错误，不静默当作无测试结果。

- `tests/test_worktree_diff_streaming.py` 用真实 Git 和临时进程验证大补丁采集的 Python 内存上界、stdout/stderr 同时排空、UTF-8 截断、非零退出码，以及管道保持打开或提前关闭时的超时终止和回收。字节限额包含截断标记；此处验证的是采集进程内存，不代表限制 Git 子进程的内部内存。

- `tests/test_workspace_output_bounds.py` 用实际文件和本地进程验证工作区 64 KiB 读取/输出限额在采集时生效，保留非零退出码、stderr、超时和截断信息，并检查无效 UTF-8 替代字符不会突破字节预算。Git、directory 和 sandbox 共用 `fleet_core/process/bounded_process.py` 的非阻塞管道读取及进程组回收；配置 launcher 的测试只是临时对端，不证明生产隔离。

## 门禁判定规则

`BROWSER-01` / `BROWSER-02` 对应 [T3.7 网络边界](../superpowers/specs/2026-10-04-t3.7-browser-navigation-network-boundary.md)和[提交审批契约](../superpowers/specs/2026-10-05-browser-submit-approval-contract.md)。提交贯穿测试使用真实 SQLite、worker、签名、Node journal 和进程内 HTTP，注入模型、DOM driver 及 socket；验证单次授权、并发消费、事务回滚、到期、撤销、跨 Run 拒绝、表单边界与秘密标记排除。TLS 测试仅访问隔离的 loopback fixture。这些证据不代表真实浏览器 adapter、进程网络隔离、审批 UI 或外部站点验收；browser/network/submit 产品开关仍默认关闭。

`tools/testing/pytest_journeys.py` 读取矩阵并检查 **实际收集和执行结果**：

1. 每个必需 selector 至少对应一个已收集的用例。删除/改名/`-k` 排除用例会造成覆盖不完整。
2. 所有参数实例的 setup、call、teardown 必须通过。skip、xfail、xpass、参数部分跳过、直接选择单个参数 node ID、`-k` / `--deselect` 排除参数、清理失败均不算通过。`--lf/--last-failed` 会在正常筛选钩子之前裁剪收集结果，因此与 `--require-journeys` 或 `--journey-report` 同用时明确拒绝；普通局部调试仍可使用它。
3. 任意测试本身失败仍使 CI 失败，即使矩阵中的条目碰巧全绿。
4. 浏览器未安装或配置错误不能悄悄换成无浏览器发布。
5. `journeys.json` 报告保存代码 revision、dirty 状态、矩阵 SHA-256、每个 selector 的收集/通过数和未通过 node ID；不保存 Cookie、验证码、提示词、provider 原始正文或数据库。
6. 报告里的外部检查永远初始化为 `not_run`，必须附加真正的发布验收证据，不能由本地绿色测试推导成功。

CI 在打包前运行门禁，测试失败或不完整时 `package` 不执行。CI 保留 JUnit、流程报告和浏览器截图 7 天。截图只拍临时 fixture 数据；默认不上传网络 trace、登录请求体或邮箱内容。

已发布版本的截图名称、视口、覆盖面及证据边界记录在
[UI 视觉证据](visual-evidence.md)；该页保留耐久 contact sheet 及逐字节核验的全分辨率原图，并标明来源 CI 与版本。

main 的 `deploy` 依赖 `test`、`launch-policy-windows` 与 `package`，通过受限入口部署同一次 CI 的前后端产物；PR 无部署权限。`tests/test_auto_deploy.py` 验证文件/数据库保留、部分失败回滚、任务竞态、归档与 SSH 协议、Nginx 恢复和 workflow 边界，属于 RELEASE-01 必需集合。部署步骤和真实检查边界见[自动部署手册](../../deploy/auto-deploy.md)。

备份 no-replace 发布、父目录 flush 不确定结果、明文/加密恢复和实际 SQLite DDL 回滚检测：

```sh
PYTHONPATH=. python3 -m pytest tests/test_platform_backup.py \
  tests/test_platform_backup_encrypted.py tests/test_review_store_backup_fsync.py \
  tests/test_auto_deploy.py tests/test_review_rollback.py \
  tests/test_deploy_pidfd.py tests/test_guardian_process_control.py \
  tests/test_guardian_startup_grace.py \
  tests/test_release_layout.py -q
```

`tests/test_guardian_startup_grace.py` 验证发布启动期间仍存活、但尚未通过 health check 的 Hub 不会被 shell guardian 提前杀掉；Linux CI 执行真实 `/proc` 进程场景，非 Linux 仅运行源契约检查。

`publish_durability_unconfirmed` 表示目标已原子出现但父目录 `fsync` 失败；先 inspect 现有目标再决定后续动作。自动部署将数据库版本/领域标记与实际 `sqlite_master` 持久对象一并比较；检测到结构变化才把失败库保留到 `failed-databases/` 并恢复部署前快照。该回滚实现位于独立预装 receiver，应用包不会自动升级宿主 receiver。

交付时按[证据核验步骤](test-chains.md#核验-ci-证据)对照最新提交、CI checkout revision、矩阵摘要和 JUnit；Linux CI 要求零跳过。macOS 的 `/proc`/stop-resume 平台跳过须记录原因，由 Linux CI 补齐，不能据此放宽其他用例。

## 故障定位与修复要求

先定位失败层，保留最小证据，再修改：

| 症状 | 首查证据 | 禁止的处理 |
|---|---|---|
| 页面无法登录/退回登录 | `/api/operator/session`、账号接口状态、Cookie/Origin 配置 | 用假 token 或 DEV_OPERATOR 跳过实际账号 |
| 页面显示就绪但没有回复 | Run state、events、provider 请求次数、HTTP status | 把 202 当完成；只看进程健康 |
| 上游 400/502 | 严格对端捕获的请求协议、网关 request ID | 只添加重试掩盖非法 payload |
| 工具已执行但没有最终回复 | 第二轮模型请求、tool-call ID、工具结果、最终消息 | 只验证首轮请求 |
| 刷新后丢失/重复消息 | 持久化 messages/runs/events、游标与幂等键 | 从页面内存推断持久化成功 |
| unknown / 网络超时 | 原 Run/command 的证据与副作用边界 | 自动重放未知结果 |
| 邮件未到 | 发送记录、投递返回和真实收件箱 | 把 provider 接收等同于邮箱收到 |

新缺陷必须变成可复现的测试：先用坏输入或临时移除修复使该用例失败，再恢复修复重新验证。只检查源码包含某个字符串的测试适合约束发布结构，不能作为用户功能的唯一证据。

## 维护矩阵

新增/删除功能时同时更新矩阵、用例、本文或外部验收文档。不要为了让门禁变绿删除失败 selector 或降低预期。改变协议时同步审查独立对端的规范依据；模型 fixture 是协议验证器，不是模型能力评测。外部服务失败必须保留具体失败项和 Run ID；它不应被误归为本地自动化已经验证。


### 集中设置流程 SETTINGS-01

`/settings` 的桌面／手机浏览器流程验证模型源URL与Key保存、刷新读回、旧版本冲突、VM节点与目录工作区登记、默认值选择、返回缓存助手后的目录刷新和需要重启的系统参数。后端补验实际Worker/readiness共用Key解析、Key轮换后旧快照恢复、owner隔离、并发写入和平台未启用时的配置入口。过程使用临时数据库、文件及浏览器，无外部模型调用、云VM生命周期操作或生产配置修改。具体selector见 [journeys.json](journeys.json) 的 SETTINGS-01。

`test_settings_overlay_motion` 在真实 Chrome 中暂停入场动画，验证桌面／手机快速关闭时透明度与位置连续；新分类和缓存分类切换不重播浮层／遮罩入场。另验缓存浮层重新打开、深色遮罩、减少动态效果和退出途中导航不会被旧定时器带回助手页。原有保存流程验证关闭按钮和 Esc 退场后返回缓存助手。

`test_settings_overlay_interactions` 覆盖桌面／手机点击遮罩退场、内容和边缘点击不关闭、跨边缘拖选／往返拖动／右键／取消手势不误关、草稿保留与原入口焦点恢复（移动端隐藏入口回退到导航按钮）。分类切换保留键盘焦点，搜索支持清空、Esc优先清查询、Enter进入首个结果、方向键及Home/End，并忽略输入法组合按键。另验滚动区域隔离、44px手机点击目标、原生焦点约束、深色／减少动态效果和直达设置页关闭；最近会话操作菜单只展开一个，外点／焦点移出／Esc／Tab收起，键盘可操作且Esc优先关闭菜单而不是抽屉。

本轮变更范围、失败证据与验证状态见[设置交互优化计划](../superpowers/plans/2026-11-20-settings-interactions.md)。

MCP 与 Fleet 身份登记浏览器场景同时验证嵌套弹窗操作；MCP 夹具明确检查填写表单、Esc 取消和子窗口关闭后外层设置仍打开。超出设置边界的子弹窗点击不得被当作外层遮罩点击。

设置异步生命周期回归使用真实 Flask/SQLite，并由浏览器暂扣已经提交的响应：节点接入文件在切换分类、关闭设置、替换编辑器、切换配置所属账号以及设置页／助手工作面板缓存淘汰后仍交付一次，退出账号并销毁身份后不得交付。下载文件再经真实 Node 安装器加载，检查新凭据可认证且旧凭据已撤销；不重复生成凭据。系统参数与 hosts 分别覆盖保存成功／失败的迟到响应，验证新草稿和当前提示不被覆盖，并继续保存读回。集成页验证显式重试、重新进入分类、加载中多次切换和后台完成后恢复，健康子面板不得重复挂载。修复范围与证据见[设置生命周期修复计划](../superpowers/plans/2026-11-19-settings-lifecycle-fixes.md)。

`agf` 的 Linux 发布证据门禁精确排除 11 项 Windows native ConPTY/cmd.exe 用例（选择器见 `.github/workflows/ci.yml`）；同一 workflow 的 Windows job 必须实际执行这些用例。Linux 仍运行相同模块的跨平台故障测试，并要求 JUnit 零跳过及全部 journey 完整。完整证据与追加审查见 [CLI 验收记录](../superpowers/plans/2026-11-29-agent-fleet-cli-acceptance.md#2026-11-30-追加深度审查与发布门禁修复)。

## AGF 统一登录与使用

权威契约：[CLI](../native-cli-api.md)、[账号 API](../native-provider-accounts.md)。

```sh
python3 -m pytest tests/test_agf_provider_actions.py tests/test_agf_agy.py tests/test_agf_cli_contract.py tests/test_provider_accounts_cli.py -q
```

原生认证测试只启动独立 Python fixture；Agy 使用真实临时 HTTP/SQLite 和脚本化节点回执，
覆盖并发同名账号、丢创建/登录/提交回执恢复、原账号保留、绑定账号执行任务与游标事件展示。
账号菜单另覆盖中文状态列表/`--json`、数字名称与重名账号按编号绑定、错误编号重试、不可用
账号阻止提交、空目录、非交互调用、取消不写入及终端控制字符转义。实现与交付记录见
[账号菜单计划](../superpowers/plans/2026-12-02-agf-account-picker.md)。
不触发真实 Google/OAuth/模型。Mac/Windows 专项 CI 均包含新入口测试。


## Fleet CLI 持久登录与网页设备授权

契约：[Fleet 登录](../native-cli-api.md#fleet-登录先登录一次)。

```sh
python3 -m pytest tests/test_account_cli_login.py tests/test_agf_auth.py tests/test_agf_agy.py tests/test_provider_accounts_cli.py tests/test_account_http.py tests/test_agf_packaging.py -q
FLEET_PLAYWRIGHT_MODULE=/path/to/node_modules/playwright python3 -m pytest tests/test_agf_auth.py::test_fleet_cli_browser_approval -q
```

真实 HTTP/SQLite 测试覆盖密码登录跨进程复用、一次浏览器批准一个 session、并发批准、
确认身份切换、回执丢失/Ctrl-C 恢复、过期/未知/取消、grant GC 后撤销、权限撤销、
原网页 session 保持、Origin/节点凭据隔离、限流、SQL 故障脱敏、旧库原子迁移及损坏/未来版本拒绝。
所有测试设置隔离 AGF_AUTH_DIR，不读写操作者实际登录态。Windows/macOS CI 均执行
`test_agf_auth.py` 的原生文件权限、硬链接/符号链接拒绝、并发锁与原子替换测试；
真实浏览器用例由 Linux 带 Playwright 的全量发布门禁执行，Windows/macOS 未设置浏览器时跳过。
测试不会运行原生 Agent、真实 Google OAuth 或模型任务。

`test_agf_multiuser.py` 通过真实临时 HTTP/SQLite/私有凭据文件验证双用户保留、切换、单个/全部登出、撤销隔离、v1→v2 原子迁移与失败保存、损坏记录拒绝及节点在线状态语义；Windows/macOS CI 均执行。

原生会话待发队列专项（[PROMPT-QUEUE-01](./journeys.json)）验证队列能力门控、单一原生会话编辑器、不可变提交 token、只读回执找回、版本冲突、队列 lane、节点回执与回合完成边界、SQLite 加密/分页/并发、失权清理、令牌操作员没有 `account.id` 时的页面内存回退与刷新丢失提示、账号隔离、原生账号不可用时 owner 仍可取消，以及切换到平台主助手后不带入队列写操作。浏览器入口使用现有 Chrome runtime；专项入口包含所有后端队列模块：

```sh
FLEET_PLAYWRIGHT_MODULE=/path/to/node_modules/playwright FLEET_BROWSER_CHANNEL=chrome \
PYTHONPATH=. python3 -m pytest \
  tests/test_prompt_queue_contract.py tests/test_prompt_queue_dispatcher.py \
  tests/test_prompt_queue_service.py tests/test_prompt_queue_http.py \
  tests/test_prompt_queue_authority.py \
  tests/test_prompt_queue_integration.py tests/test_prompt_queue_node.py \
  tests/test_prompt_queue_lane.py tests/test_prompt_queue_repository.py \
  tests/test_prompt_queue_telemetry.py \
  tests/test_prompt_queue_frontend.py -q
```

发布仍使用上方“一条命令运行完整门禁”，它要求整个矩阵通过；专项运行本身不代表完整发布证据。矩阵中的 `.py` 条目是精确模块 selector，journey gate 会收集该模块的每个测试及参数实例；只运行函数/类子集、未展开的同模块测试类、跳过参数、`xfail` 或 `skip` 都不能生成完整通过证据。`test_queue_token_operator_real_http_memory_scope_and_access_restoration` 使用真实 `/api/operator/session` 的无账号 DTO 响应，禁止把 token、邮箱或页面文本当作持久身份键。
