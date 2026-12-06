# TaroBird 对照与后续开发路线

> 维护日期：2026-12-05。入口：[开发文档](README.md)。本文是版本化的架构对照、差距清单与实施约束，不是上线记录。当前上游固定证据详见 [TaroBird 架构研究](research/tarobird-architecture.md)；本地状态与 fresh 验证详见 [缺口审计](research/agent-fleet-gap-audit.md) 和 [交付登记表](delivery.md#交付登记表)。所有新 gate 默认关闭，未生产部署。

> **当前开发状态：** 2026-12-06、HEAD `52220824`，跨模块生命周期集成中。可信派发、Node 执行、认证回执与 coordinator 正向 terminal handoff 已获 L2 证据；stale-claim 两项、artifact retry/replay 三项以及 registration/store/observation 与失败测试路径均已通过，完整 8 文件核心回归为 **158 passed in 368.99s**，AF-3 settlement/control/receipt/authenticated-Node 五文件复验为 **109 passed in 266.27s**。真实 Linux、N/G 与 L3/L4 未闭合，未发布；以 [总控阶段总结](references.md#2026-12-06-root-stage-summary) 为准。下方历史描述不替代当前验收。

## 1. 基线、证据与适用范围

- 参考项目：[cloveric/tarobird](https://github.com/cloveric/tarobird)，固定研究版本为 [`516fea92dcda2930f8271ab8b03a65c98b900728`](https://github.com/cloveric/tarobird/tree/516fea92dcda2930f8271ab8b03a65c98b900728)。引用均固定到该版本，不将当前 README 或后来发布自动视作本次研究事实。
- Fleet 固定研究基线为 `a5011274f98e5ae149867c5dcf57113b15a96ee7`。这用于解释原始差距；后续功能分支已取得的 Q/W/N/R/C/D/G/S/O 进展单独登记，不把研究基线当成当前实现版本。
- “上游事实”指下列固定源码或文档直接支持的结论；“Fleet 已有”指本仓合同及已登记实现；“后续任务”是由对照推导的独立设计。三者不能互相代替。
- 未运行 TaroBird 全套依赖、真实模型、移动客户端或生产 relay；源码存在、协议 fixture、本地浏览器、真实 family/OS、生产发布分别属于不同证据级别。
- 上游 [package.json](https://github.com/cloveric/tarobird/blob/516fea92dcda2930f8271ab8b03a65c98b900728/package.json) 标注 AGPL-3.0-only，Fleet 使用 [MIT](../../../LICENSE)。本文件仅记录架构事实与独立方案；源码移植必须另行解决许可兼容，不能把“参考”当作复制授权。
- 2026-12-04 再核对 TaroBird `main` 的 HEAD 为 [`b7d75766e4e65a7e81adbbe38344c0cc64a016ac`](https://github.com/cloveric/tarobird/commit/b7d75766e4e65a7e81adbbe38344c0cc64a016ac)。仓库 API 报告约 219453 KB；本轮没有 clone 全仓，只读目录索引并读取小型 README、架构、协议、状态与备份源文件。本文第 9 节记录此次 refresh；第 2 节原有 516fea92 链接保留作为当时证据，不自动代表最新上游状态。
- 2026-12-05 冻结了 TaroBird `main` 的更新研究快照 [`3b9a62a04b87b6ea011a4563467da6dbad3e8b4b`](https://github.com/cloveric/tarobird/commit/3b9a62a04b87b6ea011a4563467da6dbad3e8b4b)。79 个源码文件逐一匹配 Git blob，研究覆盖 Team work headless runner、Legacy Bus 边界、并发层次、方向授权、dispatch uncertain state、backup/restore 与 restart 语义；完整证据见 [研究报告](research/tarobird-architecture.md)。本文历史链接保留，不能把上游 Team work 或源码声明当作 Fleet 已完成能力。

阅读顺序：本文 → [总体架构](architecture.md) → [P0 队列合同](prompt-queue.md) → [子系统规格](subsystems.md) → 对应实施计划。既有逐条来源及历史研究限制见 [源码证据](references.md)。本文不替代这些原合同，也不增加 schema、endpoint 或配置开关。

## 2. TaroBird 值得参考的架构事实

### 2.1 Host 是数据与运行资源边界

上游把 Hub、Bot Gateway 和引擎 CLI 放在明确的运行 Host 内；客户端可连接多个 Host，但各 Host 的历史、工作区和会话不因此合并。引擎使用执行 Host 的账号与文件；远程控制设备不因连接而拥有引擎。依据：[Host 架构与数据归属](https://github.com/cloveric/tarobird/blob/516fea92dcda2930f8271ab8b03a65c98b900728/docs/details.md#architecture)。

**Fleet 对应决策：** 保留 [AW-001](architecture.md#7-架构决策记录) 的中心 Hub 与节点出站连接。借鉴的是“执行位置与资源归属明确”，不是把每个 Fleet Node 改成独立 Hub。Hub 负责现有权限与命令；Node 负责目标进程、原生账号、文件和执行证据。工作台显示统一列表时仍保留 typed ref 和真实执行节点。

### 2.2 共享执行核心，接入层不复制生命周期

上游 `engine-factory` 统一装配 Bridge、SessionManager 与引擎 adapter；共享 Core/Runtime/State 承担队列、取消、审批及逐轮交付。这可归纳为 single execution core 原则，不意味着所有引擎能力相同。依据：[模块所有权](https://github.com/cloveric/tarobird/blob/516fea92dcda2930f8271ab8b03a65c98b900728/docs/standalone-core.md#module-ownership)、[engine-factory.ts](https://github.com/cloveric/tarobird/blob/516fea92dcda2930f8271ab8b03a65c98b900728/src/core/engine-factory.ts)。

**Fleet 对应决策：** 围绕原 Task/Run、Supervisor、session binding 和节点 writer lane 收敛装配；不另建一个名为 Core 的调度器。adapter 仅实现协议差异、实际能力与来源明确的结果；Hub 控制权、command 创建、任务终态和预算仍由原 authority 决定。

### 2.3 durable queue/outbox 把派发和恢复变成持久事实

上游 Hub 队列只拥有尚未交给 Gateway 的输入，claim 与编辑共享写事务；已经开始或投递不确定的输入不能重新变成可编辑。Gateway outbound 调用与 receipt 也有持久恢复路径。依据：[prompt-queue.ts](https://github.com/cloveric/tarobird/blob/516fea92dcda2930f8271ab8b03a65c98b900728/src/hub/prompt-queue.ts)、[客户端交付与恢复](https://github.com/cloveric/tarobird/blob/516fea92dcda2930f8271ab8b03a65c98b900728/docs/client/architecture.md#delivery-and-recovery)。

**Fleet 对应决策：** Q 的 item→原 signed Command/outbox 同库提交继续是唯一冻结点。网络重试查回原 token、command 和 receipt；unknown 不自动清除，不换节点、换账号或创建第二个 command。跨 SQLite 的投影不能声称与原命令天然原子。

### 2.4 native adapter 的能力来自实际引擎合同

上游工厂显式选择 Codex app-server、Claude stream、Pi RPC、AGY 等原生 adapter，并在各 adapter 内处理差异。由一个 family 的实现不能推导其他 family 已支持；Fleet 的 ZCode 路径也不能写成上游工厂已证明的能力。依据：[原生 adapter 装配](https://github.com/cloveric/tarobird/blob/516fea92dcda2930f8271ab8b03a65c98b900728/src/core/engine-factory.ts)。

**Fleet 对应决策：** 保留 N 的逐 family/版本/OS 验收。账号登录观测、可执行文件存在、原生 RPC 成功和精确 turn 完成是不同证据。没有可信 original-account binding、owner process 和完成证明时，能力继续 unsupported。

### 2.5 方向授权与网络成员资格分离

上游跨 Host 消息 grant 固定 source Host、source Bot 和本 Host target Bot，并有 revision；接收 Host 批准一个方向。协议明确网络成员 eligibility 不等于网络可达性。依据：[bot-message-grants.ts](https://github.com/cloveric/tarobird/blob/516fea92dcda2930f8271ab8b03a65c98b900728/src/client-protocol/bot-message-grants.ts)。

**Fleet 对应决策：** 网络相通、同 owner、可读会话、profile 或一次成功收据不授予执行权。每次接受、派发和回执仍复验当前 actor、workspace、目标、grant/account revision、凭据和 lease；来源从原 runner/工具认证上下文推导，不接收模型自报身份。

### 2.6 relay 传输与跨 Host 执行不是同一层

上游多条 relay 路由转发至同一 Host；更换传输路径不创建新的 Bot/session 或副本数据库。普通跨 Host Bot message handoff 进入目标 Host 的 durable queue；另有明确的 **Superagent remote dispatch** 路径，使用独立的 cross-host dispatch protocol、远端目标与操作状态。依据：[relay 架构](https://github.com/cloveric/tarobird/blob/516fea92dcda2930f8271ab8b03a65c98b900728/docs/client/architecture.md#one-hub-with-multiple-vps-relays)、[Bot message grant](https://github.com/cloveric/tarobird/blob/516fea92dcda2930f8271ab8b03a65c98b900728/src/client-protocol/bot-message-grants.ts)、[dispatch protocol](https://github.com/cloveric/tarobird/blob/516fea92dcda2930f8271ab8b03a65c98b900728/src/client-protocol/dispatch.ts)、[Superagent dispatch](https://github.com/cloveric/tarobird/blob/516fea92dcda2930f8271ab8b03a65c98b900728/src/hub/dispatch.ts)。

**Fleet 对应决策：** 继续使用现有 Hub→Node 命令传输、节点出站 poll 和原产物通道。未来增加 relay 只改变经过认证的传输，不迁移 Task/session ownership，不因为链路断开重派执行。跨节点 Artifact handoff 仍验证原 owner/workspace、SHA、大小、grant 和 receipt。

### 2.7 Agent Bus 有明确边界

上游 Agent Bus 定义 `ask/fan/chain/verify/crew`，配置和运行 snapshot 严格验证，worker capability 版本不足不会收到对应输入。实现注明 owner-defined、same-host，成员要求本 Host 管理的 Bot；执行复用既有 delegation/crew 和 Bus transport。本地 Bot message grant 与 Agent Bus 是不同合同。依据：[Agent Bus 协议](https://github.com/cloveric/tarobird/blob/516fea92dcda2930f8271ab8b03a65c98b900728/src/client-protocol/agent-bus.ts)、[Agent Bus 实现](https://github.com/cloveric/tarobird/blob/516fea92dcda2930f8271ab8b03a65c98b900728/src/hub/agent-bus.ts)。

**Fleet 对应决策：** “Agent Bus”只作为受控协作模式的参考：固定步骤走 C/D，定向请求与回复走 G，文件走 Artifact。它不成为任意执行授权、隐式调度器、通用消息中间件或另一套 Task/Run 权威。阶段通知和 trace 只投影原证据，不用 Agent 自述替代校验与接受。

2026-12-04 的上游 README 已把旧 Agent Bus 描述为过渡入口，并将跨主机可视化协作定位到 Team work。不能把旧本机 Bus 的 HTTP 协议、同机 Bot 约束，直接套到新版跨 Host Team work；跨主机消息权限、流程图和普通同机 Bus 需按各自合同审阅。下文第 9 节列出本次直接读到的最新来源。

## 3. Fleet 能力映射与差距

下表的“已有程度”以本地源码和 [交付表](delivery.md#交付登记表) 为界。正在开发的切片必须经总控 fresh 回归与审查后才能提升状态；不累计有交集的历史测试数量。

| 参考关注点 | Fleet 当前对应物 | 已有程度 | 仍需完成的差距 | 合同与证据入口 |
|---|---|---|---|---|
| Host-local runtime | 中心 Hub、Node runtime、原账号与注册 workspace | 已有分布式底座；不是每节点自治 Hub | 明确所有启动入口的进程 owner、执行位置和重启责任；验证真实 Node 边界 | [总体架构](architecture.md)、[原生控制验收](native-control-acceptance.md) |
| 共享执行核心 | Task/Run、Supervisor、runtime binding/lane/mailbox | N 原语和部分装配已有 checkpoint | production binding reader、launcher、真实进程回执与各 adapter 的统一接线仍有限 | [N 规格](subsystems.md)、[N 计划](../../superpowers/plans/2026-12-02-native-control.md) |
| 持久队列与 outbox | Q item、原 command/outbox、completion reader | P0 已有本地 L1/L2 实现 | 真实 family/OS 的结束边界、重启、unknown 与旧节点兼容证据 | [Q 合同](prompt-queue.md)、[P0 验收](../../testing/prompt-queue-acceptance.md) |
| native adapters | Codex/Claude/Pi/AGY 等分 family codec、owner seam、steer 合同 | 能力分层，部分显式 unsupported | 独立账号证明、精确 turn、launch/capture、真实 family/OS 验收 | [N 边界](native-control-acceptance.md)、[来源证据](references.md) |
| 连续工作台 | W1–W5 目录、profile、inbox、草稿、恢复、四窗格 | 已有本地分阶段切片 | 真实外部 source、容量与账号切换证据；缓存不能变成 source authority | [W 规格](subsystems.md)、[W5 计划](../../superpowers/plans/2026-12-02-workbench-muse.md) |
| 协作与 DAG | C 原线性 Workflow；D schema2、generation、producer pins、只读执行事实 | C、D 持久建图/事实与 Phase P/P1 准备链已完成本地 L1/L2 验证；并行原子准入仍独立 | 真实节点/OS、生产迁移与 rollback/L3/L4；执行 admission/dispatch、provider、usage settlement 仍待后续包 | [D 规格](subsystems.md)、[Phase P](../../superpowers/plans/2026-12-03-dag-phase-p-preparation.md)、[P1 prior-code](../../superpowers/plans/2026-12-03-dag-prior-code-preparation.md) |
| Fixed-test/DAG schema-2 contract | Pure request/result/proof DTO、NodeJournal lineage、reader-22 closure persistence、authenticated coordinator terminal/settlement lifecycle | request 显式含 `node_id`；reader-22 persistence/backup 与 current terminal lifecycle 已有本地 L2 证据；核心回归 **158 passed**，AF-3 五文件 **109 passed** | 本地 settlement/release 证据仍不等于真实 Linux physical stop/provider-zero；多步 DAG、生产 provider、L3/L4 与 gate 仍未完成，unknown 保持占用 | [最新集成证据](references.md#2026-12-06-root-stage-summary)、[reader-22 plan](../../superpowers/plans/2026-12-07-fixed-test-closure-persistence.md)、[研究证据](research/tarobird-architecture.md)、[本地缺口审计](research/agent-fleet-gap-audit.md) |
| schema-2 历史与首派发 | same-writer all-generation history reader；原事务 candidate admission + signed Command/outbox + external/null-Run binding | 2026-12-04 本地已实现并通过总控验证：reader `61 passed`，dispatch writer `50 passed`；总控 fresh 联合 `111 passed in 146.61s`，相邻 10 模块 `321 passed in 297.44s`，7 模块 command/capability/delivery `214 passed in 17.94s` | 需完成 backup/restore admitted-history validator；NodeJournal 专用 first claim/recovery；Linux 真实 qualification；authenticated terminal receipt、ArtifactStore publication、settlement 与 physical-stop/recovery 原 writer | [history reader plan](../../superpowers/plans/2026-12-04-dag-fixed-test-history-reader.md)、[atomic dispatch writer plan](../../superpowers/plans/2026-12-04-dag-fixed-test-atomic-dispatch-writer.md)、[latest evidence](references.md#2026-12-04-dag-fixed-test-implementation-checkpoint) |
| 定向委派/Agent Bus | G grant、原 Task child 预算/trace、固定拒绝执行护栏 | 已有合同与 held 路径 | 硬预算执行、持久用量结算、公开工具和 native 投递未完成 | [G 规格](subsystems.md)、[执行预算计划](../../superpowers/plans/2026-12-03-delegation-execution-budget.md) |
| 健康与选机 | S 原账号 fence、被动观测、显式解释 UI | 已有保守观测和解释 | metadata 不证明 quota/liveness/capacity；真实准入、容量和用量需各自证据 | [S 规格](subsystems.md)、[S 计划](../../superpowers/plans/2026-12-02-engine-health.md) |
| 跨 Host 传递 | signed command、原 Node receipt、Artifact receive、transport | 现有通道可复用 | 真实断连、凭据轮换、丢 ack、同 ID 恢复、端点身份及跨 OS 证据 | [Workflow 平台](../../platform/workflow-platform/README.md)、[Artifact 合同](../../superpowers/specs/2026-10-20-artifact-capability-integration-contract.md) |
| 通知与跨设备 | O inbox、outbox、浏览器恢复、显式通知设置 | 已有设计和局部本地集成 | 真实设备后台到达、provider 配置、生产发布/回滚未验收 | [O 规格](subsystems.md)、[O5b 计划](../../superpowers/plans/2026-12-03-workbench-notification-ui.md) |

### 已有能力应直接复用

1. **队列与原命令事务。** 沿用 Q item、token/revision、lane、signed command 和 completion evidence，不为协作单独排第二份输入队列。
2. **provider/session 的分层合同。** 保留 native identity、managed/adopted/captured 边界及默认 unsupported；发现会话不等于取得控制。
3. **权限、凭据与 writer fencing。** 复用原 actor、account revision、节点凭据、Task/Run lease 和 Supervisor lane，不能只由 UI 隐藏按钮保证。
4. **Workflow 历史与准备。** 沿用 schema2、完整 ancestor generation、不可变 resolved contract、producer pins 和现有接收准备链；ready 不是执行许可。
5. **原 Node receipt 与 durable delivery。** Hub 创建意图、节点领取、原生接受、实际结束、产物校验分别留在原 authority，不能合成一个“成功”。
6. **备份/恢复闭包。** 复用现有平台数据库与 staged Artifact pair 检查；schema 兼容、密钥引用、frozen restore 与回滚证据仍是独立门槛。

## 4. 固定边界与不变量

| 边界 | 必须保持的不变量 | 禁止的捷径 |
|---|---|---|
| 用户与账号 | actor、owner/workspace、原生账号与 revision 精确绑定；派发前复验 | 同 owner 自动 grant、静默换账号、把 auth observation 当账号证明 |
| 操作身份 | 一个原操作只对应原 token/request、command 和 grant；目标与正文冻结 | 网络失败后生成新 command；把 unknown 当未执行 |
| 生命周期 | Task、Run、native session、Command、Workflow 各保留自己的 authority | adapter、relay、trace 或工作台另存一套可写终态 |
| 并发 | 复用原事务、writer lane、lease 与固定锁序 | 在网络/文件读取期间持 SQLite writer；新增平行调度器 |
| 历史材料 | pin 完整历史 generation、output key、artifact ID/SHA/size 与 source-bundle triple | 用当前同名输出或相同字节替换历史来源 |
| 回执 | 只有原认证 Node receipt 路径可提交接收事实；引擎完成须有 command/turn 证据 | Hub intent、自述文本、RPC `{}` 或进程退出直接记为任务完成 |
| 隔离 | 注册 workspace、物理身份观测、live confinement 和执行 backend 资格分别证明 | 不同目录、worktree 名称、profile 或 metadata 等同沙盒 |
| 恢复与通知 | 恢复先查原 receipt；通知只定位和读取原业务对象 | mount/GET/点击推送自动 approve/retry/accept 或业务 POST 重放 |
| relay | 传输与执行身份分离；换路由保留原操作身份和 receipt | 链路重连迁移 session、重新 dispatch 或缓存另一份可写 Hub 状态 |
| gate 与发布 | 每包独立默认关闭、旧行为回归、对应 L3/L4 与回滚证据 | 文档完成、fixture 全绿或本地 checkpoint 自动开启生产 gate |

本对照不授权复制上游源码、引入消息中间件、新增 schema/endpoint、开启 provider 调用、启动生产 relay、DAG dispatch/execution 或 G child execution。若后续实现确需扩展这些边界，先更新对应原合同和实施计划并完成评审，不能仅修改本文绕开门槛。

## 5. 文件责任与并行开发约束

以下是现有接点，供任务拆分时核对，不是要求一次修改全部文件。源码事实变化时先更新对应实施计划；每个可评审任务应写清文件 owner、输入/输出接口、RED/GREEN 命令、默认关闭边界和独立验收。

| 责任 | 原接点 | 后续修改规则 |
|---|---|---|
| Q 领域与事务 | `fleet_core/prompt_queue.py`、`hub/domain/prompt_queue.py`、`hub/infrastructure/prompt_queue_repository.py` | 保留 item→Command 同库事务和旧入口共用 lane |
| Q 编排与节点 | `hub/application/prompt_queue_dispatcher.py`、`tools/supervisor/control_client.py`、`tools/adapters/native_resume.py` | dispatcher 有界；节点再次复验身份、writer 与 command-bound 结束 |
| 原生执行 owner | `tools/providers/runtime_input.py`、`tools/providers/runtime_input_mailbox.py`、`tools/providers/codex_app_server_worker.py` | registry/lane/mailbox 留在原 owner process；跨进程需另审认证 IPC |
| 引擎差异 | `tools/providers/codex_app_server_codec.py`、`tools/providers/claude_stream.py`、`tools/providers/pi_rpc.py`、`tools/providers/agy_runtime_input.py` | capability 只反映本 adapter 实证，不扩大其他 family |
| Workflow 准备与历史 | `hub/domain/workflow_dag_preparation.py`、`hub/infrastructure/workflow_dag_preparation_reader.py`、`hub/infrastructure/workflow_dag_preparation_repository.py` | 原 reader/原 writer 复验历史；不由只读 ready 提案触发执行 |
| 准备链协调与材料 | `hub/application/workflow_coordinator.py`、`hub/infrastructure/workflow_input_resolver.py`、`hub/application/artifact_input_service.py` | Artifact 预读和原 writer 验证分离；遵守 barrier→writer 锁序 |
| Node 接收与 receipt | `hub/infrastructure/artifact_input_repository.py`、`hub/infrastructure/command_repository.py`、`hub/composition/workflows.py` | 复用原 route、签名、凭据、lease、终态重放与同 writer guard |
| 备份/恢复 | `hub/infrastructure/platform_backup.py`、`hub/infrastructure/workflow_schema.py` | 验证 staged pair；P1 不自动增加 reader marker 或 DDL |
| Linux cgroup controller | [cgroup v2 计划](../../superpowers/plans/2026-12-03-linux-sandbox-controller.md) | 初始 process-domain controller/inherited-FD trampoline `157dbe4c`，限额初始化恢复 fence 修复 `b010eae9`；Root fresh 本地 fixture `34 passed, 1 skipped in 0.18s`。不等于 namespace/network/source-tree/disk/full sandbox qualification，无 live Linux qualification，也不接 Node runtime/receipt/journal/DAG execution |
| G 授权与预算 | `fleet_core/delegation.py`、`hub/domain/agent_delegation.py`、`hub/application/agent_delegation_service.py`、`hub/domain/delegation_execution.py` | 原 Task 原子预算与来源验证；未具备实现时保持固定拒绝 |
| S 观测与选机 | `fleet_core/engine_health.py`、`tools/platform/node_engine_health.py` | 被动 metadata 与可执行资格分开，unknown 不改成 unlimited |
| 传输 | `tools/transport.py`、`tools/platform/node_client.py`、`tools/platform/artifact_transfer.py` | 复用有界 deadline、认证、重定向与内容校验，不新增远程 shell 入口 |
| O 通知 | `hub/application/notification_worker.py`、`hub/infrastructure/notification_repository.py` | 原 source 发送前复验；无真实设备证据不提升到 L3/L4 |

总控持有跨包接口和合并责任。共享 domain/repository/backup 文件同一时刻只交给一个 writer；其他 agent 提交接口建议或测试证据，不直接覆盖其工作。每个交付保留具体文件 diff 和命令输出；不同 worker 的通过数量不相加。以当前隔离功能分支为集成位置，主 worktree 的无关改动保持原状。

## 6. 分阶段开发路线

阶段表示依赖和验收顺序，不表示新增 gate。优先完成已经冻结的 Q/N、Phase P/P1 与 G 合同；不以对照研究为由另开一套通用框架。

### Phase A：固定事实、authority 和可验证合同

**范围：** 本对照、原 source map、基线、能力矩阵、证据等级和实施计划。逐项标注 actual/unsupported/partial/unknown，明确原 authority、文件 owner 和接口。

**任务：** A1 固定上游 SHA/来源与许可范围；A2 逐项映射 Q/W/N/C/D/G/S/O；A3 在相应计划中登记每个缺口的原 writer/receipt/backup 接点；A4 保存精确验证命令与证据边界。

**不引入：** 代码重构、schema、运行时开关或“全部功能已支持”声明。

**验收：** TB-A01 来源可定位且区分事实/推论；TB-A02 所有新文档有双向仓库索引、本地链接有效、UTF-8 无 BOM；TB-A03 交付表与当前真实 gate 状态一致。文档完成仅为 L0，不能把后续阶段标为完成。

### Phase B：收敛 single execution core 与 Host runtime 装配

**范围：** 原 Supervisor、Task/Run owner、N registry/lane/mailbox、原 launch/capture 和 command completion。

**任务：** B1 列出直接追加、Q promotion、N steer/interrupt、Workflow 与 G native 投递的原准入路径；B2 用同一精确绑定与原执行槽连接各入口；B3 完成可信 original-account reader 和 launcher/capture 接口；B4 验证当前 owner process、worker epoch、boot、重启及取消寿命。

**不引入：** 第二 dispatcher、Task/Run/session 终态表、跨进程传递 owner-bound 对象，或未审 IPC。

**验收：** TB-B01 多入口竞争只产生一个原执行槽；TB-B02 凭据/账号/boot/worker generation 改变拒绝旧请求；TB-B03 已发无完成证据保留 unknown 和原 writer；TB-B04 gate off 无新增运行时 I/O。先取得本地 L1/L2，真实 family/OS 另按 Phase F 证明；公开 live-input 支持不能提前开启。

### Phase C：按 family 统一 native adapter 接入

**范围：** N 的 codec、bootstrap、turn 身份、accepted/rejected/unknown、completion proof 和只读能力投影。

**任务：** C1 按 Codex、Claude、Pi、AGY 等逐个冻结真实版本合同；C2 每个 adapter 明确 queue/steer/interrupt/approval 的精确语义；C3 接原账号与 owner process，不从调用者 expected digest 推导独立身份；C4 验证原 token/command 恢复和停止后不得继续派发。

**不引入：** 通用“全部引擎支持”布尔值、任意 RPC method、自动 queue fallback、隐式换账号或模型回合探测。

**验收：** TB-C01 错 turn、重复请求与重排响应不误归属；TB-C02 RPC 接受和真实完成分开；TB-C03 unsupported family 零 native 写入；TB-C04 旧节点/旧能力保持原行为。所需真实 family/OS 记录见 [N 验收边界](native-control-acceptance.md)；fixture 不解锁对应 L3。

### Phase D：贯通 durable delivery、历史准备和跨 Host 回执

**范围：** 原 command/outbox、Node receipt、Artifact receive、D Phase P/P1、staged backup 与已有跨节点 transport。

**任务：** D1 完成当前 Phase P 准备链的原 writer、完整 ancestor generation 与准备 deadline；D2 只读取消费者实际消费的历史 code publication，验证 envelope 与 source-bundle 完整身份；D3 贯通原 Node receive、receipt writer 复验和 terminal replay；D4 用 staged pair 验证相同历史闭包并保持 frozen restore；D5 在原通道演练断连、丢 ack 和恢复，区分传输换路与执行重派。

**不引入：** 新 command/receipt authority、新 schema、跨 Host session 迁移、Hub checkout/build/source archive 读取，或 DAG dispatch/execution。

**验收：** TB-D01 准备重放保留原 generation/digest/command/grant；TB-D02 当前同名输出不能替换历史 generation；TB-D03 Artifact 读取不在 SQLite writer 内，准备 barrier 持续至原事务提交；TB-D04 原认证 Node route 提交精确 receipt，终态重放不依赖重新读取已完成材料；TB-D05 缺 publication/source bundle、篡改 staged 内容或 schema 不兼容均 fail closed。P1 的 unsupported refusal 只在 [P1 计划](../../superpowers/plans/2026-12-03-dag-prior-code-preparation.md) 全部门槛联合通过后移除；到 ready 仍不授权执行。

准备链后的正向执行另见 [DAG 固定测试执行计划](../../superpowers/plans/2026-12-03-dag-fixed-test-execution.md)。该计划覆盖原 admission、历史输入 pin、固定 Node 测试、物理沙箱、预算与终止证明、恢复及 reader/backup 的完整闭环验收。2026-12-04 后续工作已落地 FT-1 全代际结构 history reader 和 FT-2 首派发原子写入的 gate-off 构件；其余 Node 执行、终端回执、settlement、物理 stop/recovery、admitted-history backup 与 coordinator 全链路仍待完成，精确状态见第 9 节。它们不属于 Phase D 准备链已交付范围，也不放宽 reader20 的零执行 footprint 校验。原 v1 的派发拒绝与固定测试零用量修复须独立验证，不能据此宣称 schema-2 已支持执行。

2026-12-04 的后续工作已增加 all-generation history reader 和首派发原子 writer 两个独立 gate-off 构件：前者在同一原始事务中清点历史 generation/执行足迹，所有 authority flag 为 false；后者以一个 savepoint 原子提交 admission、schema-2 signed Command/outbox 及 `external/run_id=NULL` binding，step 保留 `dispatching`，返回 `execution_authorized=false`。总控在当前分支独立 fresh 验证：reader 专项 `61 passed in 71.52s`、writer 专项 `50 passed in 61.62s`、联合 `111 passed in 146.61s`；相邻 admission/recovery/reader21/delivery/v1 remote 选择 `321 passed in 297.44s`，command/capability/delivery 选择 `214 passed in 17.94s`。Ruff CLI、`py_compile`、UTF-8/no-BOM 与 `git diff --check` 均通过。切片已纳入本地 history/atomic-dispatch checkpoint；未连 coordinator/Node，也没有 production caller；它们只缩小后续 Node/backup 工作的接口缺口，不改变 reader20、Node claim 或 platform backup 对 schema-2 execution footprint 的原有拒绝。此前固定测试完整聚合保留的六个真实 RED 仍是 control/no-start release、settlement writer、Node first-claim/valid dispatch/manual-only recovery 与 coordinator integration；新切片没有证明这些正向路径。

Phase P/P1 的准备链基线已包含于提交 `a7e68699`；当前功能分支后续修改可能仍未提交。该基线及其本地 L1/L2 证据只证明历史材料、原 Node receipt、备份/恢复与协调准备达到 `ready`，不代表真实 Node qualification、DAG dispatch/execution、usage settlement 或生产发布。

### Phase E：收紧 Agent Bus 最小范围与权限证明

**范围：** C 固定模式、D 静态 DAG、G 定向 grant/child/trace、Q/N 原输入通道。

**任务：** E1 将固定串行模式映射到原 C contract，依赖汇合映射到原 D definition；E2 把定向委派来源绑定原工具上下文与 runner lease；E3 在原 Task writer 原子预留预算、记录 child/trace 并复验撤销；E4 只有具备已审硬预算与持久结算实现时才继续执行接线；E5 native target 经原 Q/N 通道，结果回复不得取得反向 grant。

**不引入：** 任意 topic publish/subscribe、模型自报 source、通用 message broker、隐式 workflow planner 或第二状态机。

**验收：** TB-E01 反向 grant、循环、过深、超 child 数和预算竞争拒绝；TB-E02 父取消与 revoke 竞态保留真实执行/unknown 占用；TB-E03 缺硬预算实现的 child 仍 held，不能领取 lease 或调用 provider；TB-E04 trace/阶段文本不替代原 execution/validation/acceptance。G、D 和 N 的独立门槛均需满足，不因协作 UI 可见而启用执行。

### Phase F：真实 Node、OS、发布与回滚验收

**范围：** 经批准的确切引擎版本、账号配置、Node/OS、原生产发布流程和回滚。

**任务：** F1 每个 family/OS 记录版本、身份来源与实际操作；F2 在独立测试数据上演练进程重启、断连、凭据撤销及丢响应；F3 证明完整生产 snapshot、密钥安全引用、同 run 制品与 reader 兼容；F4 先 Hub gate off、再目标节点版本、再小范围 API/dispatch，逐包验收后决定是否启用；F5 冻结接收/派发并验证可执行回滚，保留原 ledger 和 unknown。

**不引入：** 为取得通过而跳过不支持平台、把请求取消当已停、绕过 CI/receiver 或把 relay 可达性当任务完成。

**验收：** TB-F01 取得指定 family/OS 的 L3，清楚列出未覆盖平台；TB-F02 对每个拟开启 gate 取得当前同 run L4 与回滚证据；TB-F03 真实设备通知另记 OS/浏览器/后台限制。最近只读 AWS 观察记录 free 约 16.45 GiB、使用率约 74%、transcript 约 19.3 GB 且 rollback-compatible、7 个完整 DB snapshots、Muse 约 1.06 GB；9 项 code 约束有 5 项会触发 `unsnapshotted_database_code_changed`。这些是历史只读值，不代表当前 release capacity，也不证明完整 production snapshot/release/rollback 已完成。不得绕过 receiver 或删除 rollback 所需快照；完整证据阻塞未解除前不开始生产启用。

## 7. 跨阶段故障与验收矩阵

下列 ID 是后续验收追踪项，不是已运行测试名。实施 PR 必须把它们映射到精确测试函数或人工记录；已有测试入口可复用，不得用只检查符号存在的静态断言替代行为测试。

| ID | 注入场景 | 必须观察到的持久事实 | 现有测试入口 |
|---|---|---|---|
| TB-Q01 | 同 token 并发、promotion 提交后丢响应 | 原 item/command 唯一，查回原操作 | `tests/test_prompt_queue_repository.py`、`tests/test_prompt_queue_integration.py` |
| TB-Q02 | Q/direct/N 竞争及 accepted 但未完成 | 共用原 lane；无可信完成不派发下一条 | `tests/test_prompt_queue_lane.py`、`tests/test_runtime_input_supervisor.py` |
| TB-N01 | 账号、boot、worker generation、turn 改变 | 旧请求拒绝，无错会话/错回合写入 | `tests/test_runtime_input_contract.py`、`tests/test_codex_app_server_runtime.py` |
| TB-D06 | 历史 producer 更代、同 step/output 同字节 | 不替换 frozen generation，旧事实仍可核验 | `tests/test_workflow_dag_preparation_reader.py`、`tests/test_workflow_dag_preparation_contract.py` |
| TB-D07 | 预读后历史/命令变化、writer 中异常 | 原 writer 重验并全部回滚，无半个 grant/outbox | `tests/test_workflow_dag_preparation_repository.py`、`tests/test_workflow_dag_preparation_coordinator.py` |
| TB-D08 | Node receipt 丢 ack、凭据/lease 轮换 | 精确重放原 receipt；失权或错 lease 不提交 | `tests/test_workflow_dag_preparation_receipts.py`、`tests/test_platform_node_routes.py` |
| TB-D09 | envelope/source bundle 缺失、staged 篡改 | inspected backup 拒绝，restore 不部分替换且保持 frozen | `tests/test_workflow_dag_preparation_backup.py`、`tests/test_platform_backup.py` |
| TB-T01 | 断连、重定向、重试、传输超时 | 原目标/凭据不泄露，未知执行不创建第二命令 | `tests/test_review_node_transport.py`、`tests/test_prompt_queue_node.py` |
| TB-G01 | 伪来源、反向 grant、预算不足、未知用量 | 原拒绝/held/占用保留，provider 调用为零 | [G 执行预算矩阵](../../superpowers/plans/2026-12-03-delegation-execution-budget.md) |
| TB-O01 | 失权、已读、旧 binding 发送失败、重复通知 | 不泄露正文、不撤销新绑定、不执行业务动作 | [O 验收矩阵](../../superpowers/plans/2026-12-02-durable-notifications.md) |

## 8. 验证方式与交付记录

当前文档包只执行 L0 检查；后续代码任务按 [L0–L4 分级](delivery.md#5-验证命令与证据分级) 和所属实施计划运行，不为本文安装引擎或下载浏览器。可复用的最小静态命令：

```sh
git diff --check -- docs/development/agent-workbench
python3 - <<'PY'
from pathlib import Path
root = Path('docs/development/agent-workbench')
for name in ('README.md', 'delivery.md', 'subsystems.md', 'tarobird-comparison.md'):
    path = root / name
    data = path.read_bytes()
    assert not data.startswith(b'\xef\xbb\xbf'), path
    data.decode('utf-8', errors='strict')
print('4 documents: UTF-8 without BOM')
PY
```

实施时至少保留：功能分支/工作树、实现 SHA 或未提交状态、修改文件、完整 argv、环境/版本、通过/失败/skip、fixture/真实范围、gate 当前值、剩余阻塞、备份和回滚结果。临时 `/tmp` 产物不得冒充持久 release artifact。

关联证据：[总体架构](architecture.md) · [P0 队列合同](prompt-queue.md) · [子系统规格](subsystems.md) · [交付与验收](delivery.md) · [源码证据](references.md) · [N 验收边界](native-control-acceptance.md) · [Phase P 准备链](../../superpowers/plans/2026-12-03-dag-phase-p-preparation.md) · [P1 prior-code 准备](../../superpowers/plans/2026-12-03-dag-prior-code-preparation.md)。

## 9. 2026-12-04 最新上游 refresh 与 Fleet 实施路线

### 本次直接核对的 TaroBird 现状

本节只描述固定 HEAD `b7d75766e4e65a7e81adbbe38344c0cc64a016ac` 中直接查看的源文件。README 的产品说明是上游功能声明，代码/架构文档才支持对应实现边界；没有独立运行其产品或做安全审计。

| TaroBird 当前可观察事实 | Fleet 的架构决策 | 可借鉴点与不可推导事项 |
|---|---|---|
| [架构说明](https://github.com/cloveric/tarobird/blob/b7d75766e4e65a7e81adbbe38344c0cc64a016ac/docs/architecture-notes.md)将 Desktop/Mobile、Hub、Gateway、Bridge、adapter、state 分层；多入口最终进入一个 `Bridge.handleAuthorizedMessage()` 执行核心。 | 保留 Hub/Node/Task/Run/Supervisor 原有唯一执行 authority；C/D/G 等上层功能通过原入口加入，不新建第二 scheduler。 | 借鉴窄 core 与 adapter 边界；不照搬上游 TS 模块，也不把不同引擎能力压成通用 boolean。 |
| [客户端架构](https://github.com/cloveric/tarobird/blob/b7d75766e4e65a7e81adbbe38344c0cc64a016ac/docs/client/architecture.md)描述单一 Hub state、durable event/message/outbox receipts、序列游标恢复、分块附件 hash、传输路由切换保留原 message id；不确定的 engine side effect 要求显式重试。 | Q 的原 item/command/outbox、Node receipt、Artifact SHA、原 operation token 是 Fleet 唯一重试/恢复身份；transport failover 不创建第二次执行。 | 借鉴每层持久化和 unknown 恢复规则；其消息级回执与 Fleet 的 DAG execution/terminal receipt、物理停止和预算结算证据粒度不同。 |
| [当前 Bus 协议](https://github.com/cloveric/tarobird/blob/b7d75766e4e65a7e81adbbe38344c0cc64a016ac/docs/bus-protocol.md)为 loopback HTTP v1，结构化错误、retryable flag、深度限制和显式兼容；[server](https://github.com/cloveric/tarobird/blob/b7d75766e4e65a7e81adbbe38344c0cc64a016ac/src/bus/bus-server.ts)校验 bearer secret/peer allowlist、256 KiB 请求和 8 个并发。断开未完成 response 会 abort handler，但文档注明 native side effect 不能由取消撤销。 | G 是带源上下文、grant、父子预算、撤销和原 Task trace 的定向 delegation；不得降为任意 bus POST，也不得从取消/HTTP 断开推断物理停止。 | 可借鉴版本化协议、稳定错误 code、请求体/并发界限和取消语义；本地 Bus 凭据模型不能替代 Fleet actor/account/capability/lease proof。 |
| [当前 README](https://github.com/cloveric/tarobird/blob/b7d75766e4e65a7e81adbbe38344c0cc64a016ac/README.zh-CN.md)把跨主机 Team work、按 Host/Bot 方向授权、跨主机群组和旧 Agent Bus 过渡入口分开描述；消息和文件在接收方 Host 落地，不合并 workspace。 | Fleet 继续把 transport、execution host、workspace/resource owner 和协作合同分离；Hub 网络可达性不授予 Node 执行权。 | 借鉴接收方显式批准和来源可见；README 的跨主机产品演示不是 Fleet 的跨节点真实验收或权限实现证明。 |
| [dispatch 模块](https://github.com/cloveric/tarobird/blob/b7d75766e4e65a7e81adbbe38344c0cc64a016ac/src/hub/dispatch.ts)保留 ticket、attempt、远端不确定 start、pause/cancel intent、retry identity 和状态事件；它是产品级任务调度。 | Fleet DAG 仍属于 schema-2 workflow + 原 Task/Command/NodeJournal authority；本次新 writer 是一次性持久化首派发，不是调度器或 dispatch runtime。 | 可以检查其 uncertain remote start 合并意图的测试设计；不移植状态机，不让多个 workflow/task 状态互相覆盖。 |
| [Hub state backup](https://github.com/cloveric/tarobird/blob/b7d75766e4e65a7e81adbbe38344c0cc64a016ac/src/hub/state-backup.ts)提供锁定、SQLite 一致性快照、逐文件 hash manifest 与原路径 restore，并明确引擎状态可能外置。 | Fleet schema-2 backup 必须同时验证 DB staged snapshot、所有历史 generation/command/outbox/binding/budget/capability/lease、ArtifactStore 内容与 terminal authority；restore 后冻结，不因恢复自动派发或结算。 | 借鉴一致快照、完整 manifest 与外部依赖显式标注；不能把通用文件 hash 视为 fixed-test result/physical-stop authority。 |
| TaroBird 的 Host/Bridge/Relay 分层把传输和执行边界分开；Fleet 的 retained controller 现在把源码写入能力也限定在 exact directory descriptor 内。 | `extract_source_stream_to_fd()` 只接受 caller-owned retained fd，按 descriptor-relative `O_NOFOLLOW`/`O_EXCL` 写入并失败清理；`28e6ba4e` 还收紧异常 fd 清理、最终取消和精确 mode；打开写句柄时 controller 不允许 stop/close/release。 | 该切片只建立安全 materialization seam。它没有证明 Linux namespace/cgroup/mount/network qualification、provider execution、terminal receipt、settlement 或 release；不得把目录写入成功当作物理停止或执行授权。 |
| TaroBird 将消息传输回执与 Host 执行边界分开；Fleet 的 `72e409a3` 进一步把 source receipt 和 retained materialization handle 纳入同一 provider caller lifecycle。 | `DagFixedTestProviderAuthorityBinding` 用 exact identity 和显式 `materialization_open → materialized → materialization_closed → sealed_reobserved` 顺序连接 source reader 与 controller handle，再交给既有 closure/publication lifecycle。 | 这是纯顺序/身份合同，不能证明 receipt 真被读取、Linux domain 真被 seal/stop、ArtifactStore 真发布或 settlement 真完成；生产 caller 仍必须提供原始 authority evidence。 |

本次 TaroBird 元数据 API 报告仓库约 219453 KB。考虑到仓库大小超过 10 MB，本次只使用只读 GitHub tree/raw 小文本，不下载全仓或运行产品；结论因此是架构/协议对照，不是 code quality、性能、威胁模型或兼容性认证。

### Fleet schema-2 fixed-test 当前任务队列

| 顺序 | 工作包与文件责任 | 完成条件 | 当前状态 / 禁止项 |
|---|---|---|---|
| FT-1 历史 inventory | `workflow_fixed_test_history_reader.py`、专属测试、计划 | caller-owned 原事务，限量 `SELECT/PRAGMA`，枚举所有 generation/dispatch/budget/capability/lease/context，校验 DAG ancestor pins 与 scope/orphan，unknown 保持 occupied | 本地专属 `61 passed`；只做结构清点，不认证 terminal receipt，不授权 execute/release/settlement/backup。 |
| FT-2 原子首派发 | `workflow_fixed_test_dispatch_writer.py`、scoped `CommandRepository.enqueue` seam、专属测试、计划 | 一个 outer savepoint 完成原 admission、签名 schema-2 Command/outbox、external/null-Run binding、revision/event/queue refresh；rollback 全原子 | 本地专属 `50 passed`；未连 coordinator/Node，step 仍 `dispatching`，execution false；总控相邻回归 `321 passed`、Command/capability/delivery `214 passed`，选择有交集不相加。 |
| FT-3 staged backup/restore | `platform_backup.py`、`workflow_fixed_test_schema.py`、reader-22 closure validator | reader-21 admitted history 与 reader-22 authenticated closure 已纳入 staged DB 审计；plain/encrypted round-trip 保留 closure bytes/digest/size/source receipt，恢复 frozen/quarantined | 仍不证明真实 NodeJournal terminal receipt、Linux physical stop、provider-zero 或 settlement；跨 provider/真实 ArtifactStore 生产闭包未验收。严禁自动 enqueue/resume/release/settle。 |
| FT-4 Node claim/recovery | Node consumer、NodeJournal/command assembly 与真实 runner integration tests | 专用 `run_id=None` schema-2 first claim 原子写 NodeJournal 身份；合法 command 只执行一次；manual-only missing/unknown journal lookup 不重跑；旧普通 claim path 继续拒绝不匹配命令 | 真实 RED 保留；不得复用 generic Run lease、合成 Run 或通过 lease expiry 释放。 |
| FT-5 固定 runner 与物理资格 | Node fixed-test runner、Linux cgroup/namespace/network/disk/source pin 集成、资格测试 | runner 只接受精确固定 pytest executable/argv、冻结历史 source bundle 与已登记节点；一次运行有界、可杀进程树、能证明 resource/pid/source identity | 当前已有 retained slot authority 与 fail-closed `SandboxControllerHandle` adapter；仍只有本地 process-domain/controller fixtures，无 live Linux qualification；不接受 macOS 代证 Linux，不运行用户任意命令，不启 gate。 |
| FT-6 authenticated result/publication | 原 Node result writer、ArtifactStore/source-bundle publication 与 Hub receipt route | reader-22 Hub route/receipt writer 能保留 authenticated NodeJournal receipt 绑定的 canonical closure bytes/digest/size/source receipt；NodeJournal lineage 与 strict envelope 已有 | 当前没有 production Node closure producer/ArtifactStore consumer 将真实 Linux physical-stop 证据接入；closure observation 不是 physical stop、terminal receipt 或 settlement authority。Command queued、provider response、自述文本或退出码单独都不是完成回执。 |
| FT-7 settlement/control/recovery | 原 Workflow budget/capability/lease writer、authenticated stop/no-start proof 与 recovery | 同一原 writer 验证全部祖先预算、usage evidence 和 root/child charge，幂等 settlement；取消必须证实 no-start 或物理进程域已停止；未知保持占用 | 真实 RED 包括 stop/release、settlement、dispatch/recovery、coordinator integration；不能造 fake Run/provider/zero event 或拿 expiry 当 stop proof。 |
| FT-8 Coordinator integration | 原 workflow coordinator + Command/Node/Artifact/Usage 接点及 full vertical regression | 在原 DAG tick 中推进精确 leaf/代次，max_parallel 和共享预算竞态正确，真实 original receipt→publication→settlement，恢复不重派；全链 rollback/replay 可证 | 未连 production caller；至少在 FT-3–7 全部可验证后再接线。各正向 gate 仍默认关闭。 |
| FT-9 Linux / release gate | 独立 Linux Node、权限/部署、backup snapshot、CI 与 rollback handoff | 拟支持的具体 OS/family/node build 分别有 L3 qualification；每个 gate 有当前同 run L4、完整 snapshot、灰度与 rollback 证据 | 未达到；不得以本文件、fixture、桌面验收或文档完成作为发布授权。 |

依赖方向：

```mermaid
flowchart LR
  H[FT-1 历史 inventory] --> W[FT-2 原子首派发]
  H --> B[FT-3 staged backup/restore]
  W --> N[FT-4 Node claim/recovery]
  N --> R[FT-5 固定 runner / Linux qualification]
  R --> P[FT-6 authenticated receipt / publication]
  P --> S[FT-7 settlement / stop / recovery]
  B --> C[FT-8 Coordinator integration]
  S --> C
  C --> G[FT-9 L3/L4 gate 与 release]
```

执行规则：每个工作包用 failure-first 行为测试复现真实缺口；只改一个 authority owner；通过 focused 和既有回归后由总控复查 diff/新副作用/默认 gate，再更新本节及交付表。跨模块测试数量有交集不得相加。被记录为 intentional RED 的用例必须在 owner chain 实现时真实转绿；不得改为 `xfail`、扩大 fixture 假设或删去断言来消除失败。FT-1/FT-2 已完成专属与相邻范围的总控 fresh 验证；仍需在后续 Node/receipt/settlement/stop 实现后运行包含六个 RED 的完整聚合，并以实际输出更新其结果，不得把 `111 + 321 + 214` 相加或称为 full-chain green。

### Fleet 项目内开发文档入口

本文档集中说明架构对照和后续 fixed-test 任务；详细开发合同继续使用 [总体架构](architecture.md)、[P0 队列合同](prompt-queue.md)、[子系统规格](subsystems.md)、[交付表](delivery.md) 与 [来源/验证记录](references.md)。代码职责及精确测试命令按对应实施计划维护，不在 roadmap 中另写第二套产品状态。
