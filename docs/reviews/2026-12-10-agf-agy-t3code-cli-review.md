# AGF / AGY CLI：Python ACP Review 与 v6 能力迁移交接

- 维护日期：2026-12-12
- 历史 Review 对象：Python AGF/AGY 基线 `a3418517f2b44c83bc52bf8463797466afa45441`；初次 Go 只读快照为 `76abd917`。
- 本次 Go 验收基线：reviewed main code baseline `2969f74b`（PR #216），包含 `3f9730eb` 合同修复、Windows SQLite core/cache 路径修复、队列/发布边界修复及 verifier 字段对齐；[CI48927528600](https://github.com/dengyie/agent-fleet/actions/runs/48927528600) 四项全绿，源码支持 core 11/cache 2。
- 生产记录：v6.7.4/`1740bbe7`，core 10/cache 2；目标 v6.7.5 尚未部署。

本文保留 Python review 和早期 Go 快照的历史证据，并以当前 Go 计划、能力账本和测试入口接续验收。历史章节中的“没有运行 Go tests”只描述 2026-12-10 的初次只读审查；当前 main 的四项根因修复及 PR #216 边界修复已合并，并由 CI48927528600 验证。候选分支 `codex/agf-agy-t3-review` 的四项边界修复及 verifier 签名字段对齐提交为 `80a953760488966b4aa882ed363ffff61b9bd3e6`，候选 CI [48926210988](https://github.com/dengyie/agent-fleet/actions/runs/48926210988) 四项全绿，已随 PR #216 合并到 `main`（合并提交 `2969f74b`），但尚未部署。真实 AGY、Google OAuth、外部模型及生产部署仍分别记录。

## 当前阅读入口（2026-12-12）

本文正文保留 2026-12-10 Python 审查和 `76abd917` Go 快照的证据，包括当时的 stream-json/no-ACP 建议；这些旧建议不再作为当前实现计划。当前合同以 [Native Session API](../native-session-api.md)、[能力账本](2026-12-10-go-v6-t3-capability-matrix.md) 和 [后端计划](../superpowers/plans/2026-12-10-v6-backend-adaptation.md) 为准。

PR214 保留 `agf agy` 原生 TUI passthrough，并通过官方 T3-style ACP 承载受管 chat。slot 0 是共享原生 profile，只有 1–10 隔离。main `2969f74b` 已包含显式 slot presence 与 daemon Hello 能力门禁、兼容旧 signature 的 URL-bound `signature_v2`、SSE 重连状态恢复和 native-history 路由，不向原生 TUI 注入新的控制层。`agy-native` 仅为历史来源标记，不等于 workspace 授权。main 合并及 schema 11 源码支持不代表已部署或真实 vendor 验收通过。

## 当前 Go 计划符合性、缺口和实机边界（2026-12-12）

| 范围 | 代码/自动化符合项 | 当前缺口或待验收项 | 证据边界 |
| --- | --- | --- | --- |
| 低侵入 CLI 与 Task 6 ACP | `agf agy` 保留原生 TUI passthrough；受管 chat 走 node-owned official ACP；slot 0 共享、1–10 隔离；exact resume 和账号 pinning 不猜测替代会话。 | 原生 TUI 不获得 Fleet live control；PR #215 已修复取消提问后的终端输入隔离，匹配主线 CI48927528600 通过。 | ACP peer/CLI fixture 不证明已安装 AGY 的 OAuth、resume 或真实模型行为。 |
| Tasks 1–3 HTTP / 授权 / 分层 | Hub 负责 operator、DTO 和 receipt；Node 负责 native state/进程；无浏览器直连 Node 或 Hub 拉起 AGY。 | 无本轮确认的新分层缺口。 | merged main CI48927528600 支持代码验收。 |
| Task 4 durable message / queue | 原子 operation/command 或 queue、冻结 options、token replay、terminal monotonicity、旧 daemon explicit-zero pre-send gate 已在 main。 | PR #215 已修复 capability rejection 后续队列饥饿；legacy `status` 必须由 `receipt_state` 解释。 | 同 session 首项拒绝、次项下发的红绿回归与 focused/race 已合并并由匹配主线 CI 验证。 |
| Tasks 5、7 history / metadata | 有界 cursor、generation/410、观测来源和 unknown 保留；`agy-native` 不授权 workspace。 | PR #215 已禁止跨 slot fallback，并要求 JSONL native ID exact stem。 | 历史读取只读 fixture；真实本机存储布局和 legacy exact resume 独立验收。 |
| T3 能力范围 | AGY adapter ledger 为 12 supported / 4 partial / 1 unsupported。 | permission/question、file broker 和 capture quality 部分；managed terminal broker 不支持。不能把状态计数直接当作功能覆盖百分比。 | 能力声明、binary probe、会话协商和真实调用是不同证据层。 |
| Tasks 8–9 平台 / 发布 | main 四项 CI 全绿，含 Linux race/vet/cross-build、Windows Go、web build 和 E2E；源码 core/cache 路径已分离。 | PR #215 已修复 legacy 下载重定向边界并通过 CI；schema-11 发布/rollback、包发布未闭环。 | macOS/Windows installed AGY、真实 self-upgrade、升级后 telemetry/operator turn 仍待直接证据。 |

详见[后端计划逐项对照](../superpowers/plans/2026-12-10-v6-backend-adaptation.md#current-plan-conformance-and-boundaries-2026-12-12)与[测试记录](../testing/README.md)。

## 历史结论速读（2026-12-10）

被审阅的 Python 基线已经形成一套边界清楚的 **native + ACP 双路径**：

- Python 基线的 `agf agy` 默认进入真实原生 AGY TUI，Fleet 只负责账号选择、容量准入、私有 profile 和旁路历史同步。
- `agf agy use/chat/resume` 进入 Fleet Task、Runner、Supervisor 和 ACP 路径，提供精确 session identity、流式文本、工具事件、native permission、取消、恢复和账号授权绑定。
- 账号所有权、session/task 绑定、client token 幂等、容量/nonce/outbox 和 continuation result 的基础设计较成熟。
- 这种低侵入方案不能让原生 TUI 同时具备 T3 的完整远程控制。原生 TUI 的实时输入、permission、active steer、工具生命周期和网页控制仍与 Fleet 控制面分离。
- Python ACP runtime 是安全的最小接入层，不是完整的 T3 provider host；文件、终端、通用 question、active steer、usage、plan/checkpoint、subagent 等能力仍缺失或只有局部实现。
- Python 基线在 Windows 上明示不支持显式账号的 native profile isolation；该结论不等同于 Go v6 的平台状态。
- 本地 fixture、Hub/SQLite、独立 ACP peer 和真实本地进程测试通过，不能替代真实 `agy acp`、Google OAuth、模型请求和双账号并发验收。

因此，对 Python review 基线的结论是：**它已有安全、可恢复、可审计的原生 + ACP 基础；尚未达到 T3 Code 绝大多数统一编排能力。** 当前 Go v6 的实际状态和迁移差距见下文独立章节。

## Review 范围和证据等级

本次沿以下调用链检查了 CLI、账号、runtime、控制面和结果存储：

```text
agf CLI
  -> tools/agf.py / tools/agf_agy.py
  -> native terminal 或 Fleet chat/use/resume
  -> provider account / private HOME
  -> agy worker / ACP transport / mailbox
  -> runner dispatch / supervisor / execution capacity
  -> Hub TaskService / SessionService / account service
  -> HTTP / SQLite / capture / native history / continuation results
```

重点文件：

- [`tools/agf.py`](https://github.com/dengyie/agent-fleet/blob/a3418517f2b44c83bc52bf8463797466afa45441/tools/agf.py)
- [`tools/agf_agy.py`](https://github.com/dengyie/agent-fleet/blob/a3418517f2b44c83bc52bf8463797466afa45441/tools/agf_agy.py)
- [`tools/agf_agy_terminal.py`](https://github.com/dengyie/agent-fleet/blob/a3418517f2b44c83bc52bf8463797466afa45441/tools/agf_agy_terminal.py)
- [`tools/agf_agy_chat.py`](https://github.com/dengyie/agent-fleet/blob/a3418517f2b44c83bc52bf8463797466afa45441/tools/agf_agy_chat.py)
- [`tools/agf_agy_slots.py`](https://github.com/dengyie/agent-fleet/blob/a3418517f2b44c83bc52bf8463797466afa45441/tools/agf_agy_slots.py)
- [`tools/providers/agy_accounts.py`](https://github.com/dengyie/agent-fleet/blob/a3418517f2b44c83bc52bf8463797466afa45441/tools/providers/agy_accounts.py)
- [`tools/providers/agy_runtime.py`](https://github.com/dengyie/agent-fleet/blob/a3418517f2b44c83bc52bf8463797466afa45441/tools/providers/agy_runtime.py)
- [`tools/providers/agy_worker.py`](https://github.com/dengyie/agent-fleet/blob/a3418517f2b44c83bc52bf8463797466afa45441/tools/providers/agy_worker.py)
- [`tools/providers/acp_transport.py`](https://github.com/dengyie/agent-fleet/blob/a3418517f2b44c83bc52bf8463797466afa45441/tools/providers/acp_transport.py)
- [`tools/providers/acp_mailbox.py`](https://github.com/dengyie/agent-fleet/blob/a3418517f2b44c83bc52bf8463797466afa45441/tools/providers/acp_mailbox.py)
- [`tools/runner_dispatch.py`](https://github.com/dengyie/agent-fleet/blob/a3418517f2b44c83bc52bf8463797466afa45441/tools/runner_dispatch.py)
- [`tools/supervisor/control_client.py`](https://github.com/dengyie/agent-fleet/blob/a3418517f2b44c83bc52bf8463797466afa45441/tools/supervisor/control_client.py)
- [`tools/supervisor/execution_capacity.py`](https://github.com/dengyie/agent-fleet/blob/a3418517f2b44c83bc52bf8463797466afa45441/tools/supervisor/execution_capacity.py)
- [`hub/application/task_service.py`](https://github.com/dengyie/agent-fleet/blob/a3418517f2b44c83bc52bf8463797466afa45441/hub/application/task_service.py)
- [`hub/application/session_service.py`](https://github.com/dengyie/agent-fleet/blob/a3418517f2b44c83bc52bf8463797466afa45441/hub/application/session_service.py)
- [`hub/domain/session_access.py`](https://github.com/dengyie/agent-fleet/blob/a3418517f2b44c83bc52bf8463797466afa45441/hub/domain/session_access.py)

证据等级按以下规则解释：

1. **代码事实**：对应固定 review commit 可直接核对的控制流、边界和错误处理。
2. **fixture / 本地集成证据**：独立 ACP 对端、Flask/SQLite、临时 Git、mock 或真实本地非 vendor 进程。
3. **真实 vendor 验收**：目标平台真实 AGY 二进制、真实 Google OAuth、真实模型和真实账号数据。

Python review 有第 1、2 类证据；第 3 类仍未完成，不能由前两类推断。Go v6 当前 AGY 代码另有只读源码证据，未执行其测试套件。

## 已确认的优点

### 账号和授权边界

`TaskService` 在任务创建时校验 task owner、machine 和 provider account；续聊和 native answer 会从原始 Runner task/attempt 重新解析账号绑定，不信任单独的 session metadata。`SessionService` 发送消息和预约问题前再次执行 personal account admission。浏览器只提交受限 DTO，不取得 profile 路径、vendor session ID、shell 参数或凭据。

这是当前实现最重要的安全边界，建议后续继续复用，而不要为 CLI 新建一套本地授权规则。

### 并发、容量和恢复

当前包含：

- 每账号独占容量；native default 使用 exclusive capacity；
- bounded runner futures；
- spawn 前后的 nonce、lease、owner 和最终 authority 检查；
- unknown spawn 保留容量，避免在无法证明旧进程已结束时启动替代进程；
- command receipt replay 和原始 outbox lease 保留；
- cancel during spawn 的 fence、回收和 bounded stop；
- drain 期间停止接收新 turn，但继续处理控制和已执行工作；
- continuation result 的 durable draft、上传重放、command/session/task/workspace 绑定。

这些机制符合“accepted 不等于 provider 已完成”的语义，也符合 T3 对 durable command、projection 和副作用分离的核心原则。

### ACP runtime 的 fail-closed 处理

[`AgyRuntime`](https://github.com/dengyie/agent-fleet/blob/a3418517f2b44c83bc52bf8463797466afa45441/tools/providers/agy_runtime.py) 已实现 initialize、authenticate、session/new、精确 session/resume、model/mode 协商、文本 delta、tool call/update、permission request、cancel 和 background settle。传输层有帧大小、UTF-8、EOF、stderr drain、pending request 和重复 response ID 边界；工具字段先脱敏，再截断，source archive 与公开 chat DTO 分离。

未知的 client request 返回 `Method not found`，而初始化明确声明 `fs.readTextFile=false`、`fs.writeTextFile=false`、`terminal=false`。这不是能力丰富的实现，但它避免了在没有授权模型时误开放文件或终端操作。

## Findings：按优先级分类

### P0：当前没有确认项

在 Python review 基线范围内，本轮没有发现已经被代码和测试同时证明的 P0 数据破坏、凭据泄漏或跨管理员越权问题。

这不等于真实部署已经安全通过；真实 vendor、OAuth、模型、跨平台进程树和部署配置仍需独立验收。

### P1：Python 基线的产品能力缺口和发布门禁

以下 P1/P2 finding 只针对 Python review commit `a3418517f2b44c83bc52bf8463797466afa45441`。Go v6 的现状另见本节之后的对照；不得把旧实现问题直接作为 Go v6 缺陷。

#### P1-1：Python ACP 还不是完整 T3 provider host

当前 runtime 没有完整实现以下 T3 核心能力：

- ACP `fs.readTextFile` / `fs.writeTextFile`；
- ACP terminal capability；
- 通用 user question / ask protocol；
- active steer 或 mid-turn steering；
- provider 原生 subagent / background command 映射；
- 完整 plan、checkpoint、item、run timeline；
- usage/token/cost 采集；
- Fleet 统一 file/terminal capability broker。

这应被当作产品能力缺口，而不是简单的错误修复。实现顺序应优先补 capability ledger、通用 question、active steer、usage 和 per-turn timeline，再决定是否开放 file/terminal capability。

#### P1-2：Python 原生 TUI 与 Fleet control plane 不是同一个实时会话

原生路径把 stdin/stdout、模型调用和 prompt 生命周期交给真实 AGY；Fleet 只做一次账号选择、local lease、私有 HOME 和只读 history sync。因此 Fleet 网页不能完整注入原生 TUI 的消息，也不能稳定回答原生 TUI 正在等待的 permission，更不能把原生正在运行的 tool/activity 映射为完整的远程 timeline。

`agy --resume` 和 Fleet `chat/resume` 的身份、控制权和恢复合同也不是同一套。这个差异是“少侵入 AGY CLI”的架构取舍，不应通过向原生 TUI 注入 stdin 来规避。高级 T3 能力应继续集中在显式 ACP controlled path。

#### P1-3：Python Windows native numbered account isolation 不支持

[`AgyAccounts.native_environment`](https://github.com/dengyie/agent-fleet/blob/a3418517f2b44c83bc52bf8463797466afa45441/tools/providers/agy_accounts.py) 在 Windows 直接返回 `provider_account_native_isolation_unsupported`，[`run_terminal`](https://github.com/dengyie/agent-fleet/blob/a3418517f2b44c83bc52bf8463797466afa45441/tools/agf_agy_terminal.py) 也在进入 profile runtime 前拒绝该路径。

因此，Python review 基线的 POSIX 和 Windows `agf agy -1` 到 `-10` 不是同等能力。Go v6 已改用 slot home 和环境隔离，但本次没有验证 Windows 构建、ACL、console 生命周期或双账号并发，不能把旧 Python 限制直接套到 Go v6。

#### P1-4：Python 实现的真实 vendor acceptance 仍为空缺

针对 Python review 基线，以下真实 vendor 证据尚未完成：

- 真实已安装 `agy acp` 的 initialize/auth/session/new/resume；
- 真实 Google OAuth callback、profile 状态和 logout；
- 真实模型流式请求、长文本、permission 和 cancel；
- 两个真实 Google profile 的同时模型调用，确认 cwd、HOME、session 和账号不串线；
- macOS/Windows 真实进程树、PTY/console、EOF、句柄和升级版本兼容性；
- native history/WAL/default account 的完整真实行为。

所有开发任务完成后，仍必须单独提交每个平台、AGY 版本和账号模式的 vendor evidence。fixture 通过不能改写为真实验收通过。

#### P1-5：per-turn 结果还不是完整 T3 artifact/checkpoint graph

Python review 基线中的 continuation result 已能绑定 command/session/task/workspace，独立收集 Git diff 和测试摘要，不覆盖启动任务 snapshot。这条边界是正确的。

剩余差距在于：每轮结果还没有和完整的 provider turn/item、plan、checkpoint、test、file change、background task 建立统一 projection。后续开发应继续追加 immutable per-turn result 和 timeline，而不是把续聊结果回写到原 task snapshot，或按时间/摘要猜测外部工作区归属。

### P2：需要补验证或运营约束

#### P2-1：`AgyNativeSync.close()` 是协作式关闭

[`AgyNativeSync.close`](https://github.com/dengyie/agent-fleet/blob/a3418517f2b44c83bc52bf8463797466afa45441/tools/interactive/agy_sync.py) 只等待 sidecar 线程 1 秒；一次 `_scoped_post()` 可能占用更长时间。如果线程仍存活，`super().close()` 不会执行。短命 CLI 会随进程退出回收，但长寿命 control client/service 可能暂时保留 scanner iterator、replay generator 或 IO slot。

建议增加 close 的 stopped/timeout 状态，并覆盖 close during HTTP call 的线程、文件句柄、artifact slot 和 iterator 断言。目前证据不足以把它定为线上泄漏。

#### P2-2：`BROWSER` 的 native 语义要按真实 AGY 版本核验

ACP profile 会注入禁止自动打开浏览器的 shell；native environment 则允许 `_SAFE_ENV` 中的 `BROWSER` 进入环境。需要分别验证 ordinary native terminal、显式 native login、ACP login 和 no-browser mode 的实际行为，不能仅凭环境变量名称下结论。

#### P2-3：source/result spool 需要长期保留和容量监控

拒绝或损坏的 Python result spool evidence 有助于诊断，但该基线没有全局 quota 或自动 pruning。Go v6 使用不同存储和执行路径，本项不应直接移植为其缺陷；应在 Go v6 的存储审查中单独核对保留与容量策略。

## 历史 Go v6 快照（`76abd917`）：T3 能力迁移对照

本节只描述本文撰写时的 Go v6 快照 `76abd917`，不是当前主线验收。当前 Go v6 以 [`Go v6.5 T3 Capability Matrix & Evidence Ledger`](2026-12-10-go-v6-t3-capability-matrix.md) 和 [`Architecture`](../ARCHITECTURE.md) 为准：生产基线为 `1740bbe7` / v6.7.4；GitHub main 当前为 `826e59ae2767e99a1547306c085887a8c66383af`，PR212 `90a7c9d9` 为历史 ACP 基础，AGY interactive path 使用 node-owned official ACP。下文的旧 `no ACP`、`stream-json` 和旧能力结论仅保留为历史迁移记录。

2026-12-10 初次记录时的 GitHub `main` 为历史快照 `76abd917a6776a5bcb1850e5e13af26475753a1f`。Python review commit 是 v6 clean-slate 迁移前的旧基线；`c61ccfa6` 转换为 Go v6 并删除了 Python AGF/AGY 和旧架构文档。以下结论按该历史快照的 README、[`docs/ARCHITECTURE.md`](https://github.com/dengyie/agent-fleet/blob/76abd917a6776a5bcb1850e5e13af26475753a1f/docs/ARCHITECTURE.md) 及 AGY 源码做只读检查。该次历史只读审查没有运行 Go tests，也没有核实线上部署版本或真实 vendor acceptance；不适用于上方 2026-12-12 验收状态。

该历史 Go v6 快照的 AGY 集成不是 ACP，但已不是只有原生终端 passthrough。当时源码显示它有受监督的 stream-json 执行和 Fleet session 控制：

- `agy` native TUI passthrough 和 slot 1-10；slot 0 用于发现/显式默认账号路径；
- 私有 HOME、`.gemini` profile、Google/Gemini 环境隔离；
- 受监督任务通过 `agy -p --output-format stream-json` 执行，采集 delta、tool、status、usage、cost 和 native session ID，并以 `--resume` 续聊；
- Web 双向控制合同包含 start/resume、prompt queue/steer、interrupt/stop 和 approval；AGY adapter 还有 approval stdin 处理；
- `agy quota --refresh`、quota cache、rotation group、`agy auto` 和 quota exhausted 后的 slot failover/context handoff；
- remote login/cancel login、SSE login events 和 Web quota matrix。

源码入口包括 `internal/node/cli/agy.go`、`internal/node/agents/agy.go`、`internal/node/agents/agy_rotation.go`、`internal/node/agents/agy_quota.go`、`internal/node/agents/agy_login.go`、`internal/hub/api/agy_handlers.go` 和 `web/src/components/agy/AGYControlMatrix.tsx`。README / architecture 明确称 AGY 为 `no ACP`。这表示它使用原生 CLI stream-json 而非 ACP；不能据此推断它没有 session resume 或双向控制。

| 产品面 | 本地 Python 基线 | `origin/main` Go v6 |
|---|---|---|
| Native slots / profiles | POSIX private profile | slots 1-10，另有 default slot 0 |
| Runtime protocol | 受管 ACP JSON-RPC | README 明确 no ACP；AGY task adapter 使用原生 stream-json CLI |
| Persistent session / resume | ACP exact native resume | native ID + `--resume`，Fleet session control |
| Streaming / tools | ACP events | stream-json delta/tool/status events |
| Approval / cancel | mailbox permission + process cleanup | AGY approval stdin handling；Hub control 支持 interrupt/stop |
| Usage / cost | 未稳定采集 | AGY stream parser 采集 token usage 和 cost |
| Model / mode | ACP advertised option | CLI model/effort/mode flags（按实际命令支持情况） |
| Quota / rotation | 无完整实现 | quota refresh、rotation group、auto selection、quota failover |
| Native profile isolation | POSIX private profile；Windows unsupported | slot home/env 隔离；Windows ACL/runtime 仍需实机验证 |
| T3 parity unknowns | 通用 question、active steer、plan/subagent、file/terminal broker 不完整 | 需要逐项验证通用 question、steer 语义、plan/subagent、file/terminal 权限和结果/checkpoint；本次未做完整矩阵审计 |

因此，该历史 Go v6 快照已经有 native stream-json、session resume 和多项双向控制能力；“no ACP”本身不是 T3 功能缺失的充分证据。后续开发应基于 Go v6 实际协议和 Hub/Node 合同逐项补齐能力账本，不要默认重建 Python ACP 路线。仍须由部署 owner 确认线上 commit、Hub 与 node 配套版本，并逐平台验收真实 AGY 行为。

## Python Review 基线的 T3 能力矩阵

| 能力 | 当前状态 | 结论 |
|---|---|---|
| Native terminal launch | 原生 TUI passthrough | 已有，低侵入 |
| POSIX multi-account profile | 私有 HOME、`.gemini`、XDG 目录 | 已有 |
| Windows native isolation | 明确拒绝 | 缺失 |
| Default account | 保留当前本机默认 AGY | 已有 |
| Persistent session identity | ACP native session ID | 已有 |
| Exact resume | `session/resume`，失败不 fallback 到 new | 已有 |
| Streaming text | ACP delta -> Fleet event | 已有 |
| Tool timeline | tool call/update/result | 已有基础 |
| Permission | mailbox + signed native answer | 已有 |
| Generic user question | 没有通用 ask/question contract | 缺失 |
| Cancel/interrupt | ACP cancel + process cleanup | 已有 |
| Active steer | turn 内追加 steer | 缺失 |
| Model/mode | 仅 advertised option | 部分 |
| Usage/token/cost | 没有稳定采集 | 缺失 |
| File capability | 显式 false | 缺失 |
| Terminal capability | 显式 false | 缺失 |
| Plan/checkpoint | 没有统一 turn/item projection | 缺失 |
| Subagent/background | 只跟踪 background pending | 部分 |
| Per-turn diff/test | continuation result 已有 | 部分 |
| Remote live control | ACP 可控，native TUI 不可控 | 部分 |
| Native history sync | SQLite/WAL 只读旁路同步 | 已有 |
| History -> controllable session import | 不自动获得 ACP authority | 缺失 |
| Cross-device/web parity | ACP 较好，native 路径不一致 | 部分 |
| Capability truthfulness | 已有 evidence 基础，需统一公开 matrix | 部分 |

## 历史交接时的低侵入约束（2026-12-10）

以下保留当时的交接建议；其中协议选择与当前 ACP 主线不同的部分已经被上方当前阅读入口替代：

1. 保留 `agf agy` 的原生 passthrough 语义，不向 vendor 原生 TUI 注入 Fleet stdin，也不把 native history 强行转换成可控受管 session。
2. 复用 Go v6 已有的受监督 native stream-json/session control path；不要因 T3 使用 ACP 就无条件把 ACP 移植/重建到 Go，也不要把 Hub authorization、浏览器 DTO 或 vendor protocol 细节塞进普通 native launcher。
3. 在维护旧 Python 基线时，复用原有 Task -> Session -> Account owner admission、command receipt、capacity、nonce、outbox 和 continuation result。Go v6 开发则沿用当前 Hub/Node session authority、signed command 和 slot ownership，不要重引 Python 控制面。
4. 新增能力必须先落到 capability/evidence contract，区分 adapter 支持、二进制安装、handshake 协商、当前 session identity、采集质量和实际可用 action。
5. 任何新结果都必须按 command/native turn identity 归属；不能覆盖启动任务 snapshot，不能凭摘要、时间或最新会话猜测工作区变化。
6. 真实 vendor 验收必须独立记录平台、AGY 版本、profile、模型、OAuth 状态和证据；fixture、mock 和独立 ACP peer 只能作为协议/边界证据。
7. 保持 Go v6 当前 Hub / Node / protocol / Web 包职责；不要把 T3 的 Effect.js、Electron、React Native 或完整 provider catalog 直接引入现有 CLI。

## 历史推荐实施路线（2026-12-10；协议选择已被当前 ACP 方案替代）

### Phase 0：冻结线上基线

- 确认线上实际运行的 commit、启动入口和 Python/Go 架构。
- 确认 Go v6 是否已经替代 Python Hub/AGF；两套代码不能长期以隐含方式并存。
- 输出按平台、AGY 版本、账号模式、native/ACP 路径划分的支持矩阵。

### Phase 1：能力账本和真实验收

- 持久化 Go v6 AGY binary/version、stream-json event coverage、native resume、approval input、model/mode、usage、file/terminal、capture quality 和平台支持的 evidence；先核对现有 evidence 字段，避免重复造账本。
- 让 UI 只展示当前证据支持的 action。
- 完成 macOS/Windows 真实 native AGY、OAuth、模型和双账号验收；仅当未来明确引入 ACP 时，才增加 ACP handshake 验收。

### Phase 2：T3 核心控制能力

对照 T3 与 Go v6 现有 stream-json / session control 合同，先确认是否缺失，再按以下顺序补齐：

1. 通用 user question 与 approval 的区分和生命周期；
2. prompt queue/steer 的并发、边界和跨平台语义；
3. usage/token/cost 的采集完整度和 UI 表示；
4. model/effort/mode 的可用选项与完整生命周期；
5. background/subagent/plan/checkpoint event；
6. terminal/file capability 和审计授权模型（验证权限前不开放）。

### Phase 3：per-turn timeline 和 artifacts 核对

- 核对 Go v6 现有 transcript/event/artifact 是否已形成稳定 turn identity；
- 对已确认的缺口，关联 command、execution、diff、test、capture state；
- 核对 plan/checkpoint/test summary 的现有承载方式和权限边界；
- 在 UI 中区分启动任务、后续 turn 和 background task；
- 保持已有不可变结果和 session identity 合同，不用猜测归属来补齐展示。

### Phase 4：Windows native account isolation 验收

Go v6 已有 slot home/env 隔离代码；若产品需要 Windows 编号账号，先验证 NTFS ACL、reparse point、keyring、console/login/logout、并发和升级行为，再决定是否需要实现补强。

### Phase 5：协议选择和主线收口

以 Go v6 为当前开发基线。只有当能力矩阵和真实 AGY 验收证明 native stream-json 无法满足某项 T3 需求时，才单独评估 ACP；评估需包含协议维护成本、跨平台支持、账号/session identity 迁移和 Hub/Node 发布兼容性。不恢复已从 v6 删除的 Python 控制面作为并行长期实现。

## 历史交接验收清单（2026-12-10）

后续开发 agent 完成后，交由验收时至少提供：

- 相关单测、集成测试、ruff、compileall、UTF-8 无 BOM 和 `git diff --check` 结果；
- 真实 Go v6 `agy -p --output-format stream-json` 的 start/resume/approval/steer/interrupt transcript 或结构化日志；若新增 ACP，再提供 `agy acp` handshake/auth/new/resume/cancel 证据；
- macOS、Windows 平台和具体 AGY 版本；
- 单账号和双账号并发时的 profile、HOME、cwd、native session、lease 和结果绑定证据；
- OAuth login/logout 和默认账号不被意外迁移或污染的证据；
- permission、generic question、active steer、usage、model/mode、file/terminal capability 的逐项状态；
- continuation 每轮的 command、turn、diff、test summary、capture gap 和上传重放证据；
- 失败、取消、EOF、进程树回收、响应丢失和重复命令恢复证据；
- 如果能力尚未实现，提供明确的 `unsupported` / `unknown` evidence，而不是从 provider family 名称推断成功。

## 历史 Python 验证记录（2026-12-10）

以下 focused tests 在 Python 基线 `a3418517f2b44c83bc52bf8463797466afa45441` 上运行；它们不是当前 Go v6 的测试证据：

```text
AGF/AGY/ACP/账号/历史专项：360 passed
CLI/恢复/交互/前端/provider actions：124 passed
并发/容量/账号控制/ACP interactions：136 passed
```

对应命令：

```sh
.venv/bin/python -m pytest -q tests/test_agf_agy.py tests/test_agf_agy_terminal.py tests/test_agf_agy_chat.py tests/test_agf_agy_sync.py tests/test_agf_chat_recovery.py tests/test_agf_chat_interactions.py tests/test_agy.py tests/test_agy_accounts.py tests/test_agy_execution_admission.py tests/test_agy_session_admission.py tests/test_agy_native_history.py
.venv/bin/python -m pytest -q tests/test_agf_cli_contract.py tests/test_agf_human_ui.py tests/test_agf_control_recovery.py tests/test_agf_frontend.py tests/test_agf_provider_actions.py
.venv/bin/python -m pytest -q tests/test_runner_parallel_dispatch.py tests/test_control_capacity.py tests/test_execution_capacity.py tests/test_provider_account_binding.py tests/test_provider_account_control.py tests/test_provider_account_e2e.py tests/test_acp_interactions.py
```

静态检查：

```text
ruff check --select E9,F63,F7,F82,F401 hub tools fleet_core：通过
python -m compileall -q tools hub fleet_core：通过
git diff --check：通过
```

上述结果只证明 Python review 基线的本地边界和 fixture 行为，不证明 Go v6 当前实现、真实 AGY、Google OAuth、模型、跨平台 vendor 版本和生产部署已经通过。

## 相关文档

- [`T3 Code 架构与 Agent 工作区源码对照`](https://github.com/dengyie/agent-fleet/blob/a3418517f2b44c83bc52bf8463797466afa45441/docs/research/t3code-architecture-reference.md)
- [`Native provider runtime contract`](https://github.com/dengyie/agent-fleet/blob/a3418517f2b44c83bc52bf8463797466afa45441/docs/native-provider-runtime.md)
- [`Native provider accounts`](https://github.com/dengyie/agent-fleet/blob/a3418517f2b44c83bc52bf8463797466afa45441/docs/native-provider-accounts.md)
- [`Native CLI API`](https://github.com/dengyie/agent-fleet/blob/a3418517f2b44c83bc52bf8463797466afa45441/docs/native-cli-api.md)
- [`AGY 并行终端与对话计划`](https://github.com/dengyie/agent-fleet/blob/a3418517f2b44c83bc52bf8463797466afa45441/docs/superpowers/plans/2026-12-05-agy-parallel-terminal-chat.md)
