---
title: Agent Fleet Q/W/N/R/C/D/G/S/O 本地架构与生产缺口盘点
updated: 2026-12-06
doc_type: research
authority: supporting
lifecycle: active
tags:
  - agent-fleet
  - architecture
  - development
---

# Agent Fleet 本地架构与生产缺口盘点

## 速读（当前有效 · 维护于 2026-12-06，Asia/Singapore）

- 当前以 [总控阶段总结](../references.md#2026-12-06-root-stage-summary) 为准：功能分支 `codex/tarobird-deep-development`、HEAD `52220824`，阶段增量已提交但未推送、未合并、未发布。可信准入、Node 固定 pytest/authenticated receipt、coordinator 正向终态、report/JUnit publication、reader-24 settlement 和 release 已有 L2 证据。
- terminal authority 当前 **9 项通过**，覆盖 stale claim、artifact retry/replay、inbox state_changes/dispatch observation、同一 ArtifactStore、registration digest 与 failed-pytest 终态检查；完整 8 文件核心回归为 **158 passed in 368.99s**。AF-3 fresh 五文件复验为 **109 passed in 266.27s**（含 reader-24 settlement 35 项），已验证 terminal proof snapshot/digest 持久化、`verify_released_in_writer()` 历史验证、相同/不同物理资源下一 workflow 准入和篡改拒绝；lifecycle 选择为 **7 passed**。完整 failure/recovery matrix、真实 Linux physical-stop/no-start、L3/L4 仍未完成。
- Provider-None 与 reconstructed nonempty-provider restart replay 均已验证，从 durable Journal 精确重传而不再执行 pytest。本轮子 agent 跨包/browser/static-release 16 文件为 **402 passed, 2 subtests passed in 123.56s**，精确命令见总控入口；各选择不累计。九包都有本地实现，但本地 fixture 不能替代真实引擎/账号/OS、Linux physical-stop、Push/mobile 或本分支同版本发布/回滚。
- 当前出口依次为扩大 terminal authority/observation 故障矩阵、P1 stop/no-start authority、真实 Linux 与多步 DAG、N/G 真实执行及各包 L3/L4。没有本分支同版本完整 snapshot/restore/release/rollback 证据；历史磁盘记录不代表当前容量。

### 初始审计快照（历史保留）

以下条目及正文保留初始审计结果和当时建议；“无 trusted authority”“closure_noncanonical 待修”“5 个失败仍保留”等不代表当前状态。后续通过证据和未闭合缺口以上方摘要及总控入口为准。

- **初始审计抽样：270 passed；核心 reader22/NodeJournal/authority 选择曾为 134 passed、7 setup errors；正向执行链选择：5 failed。** reader-22 的 fixture 接线随后已完成并随 `5cd94abe` 提交，当前登记的 persistence selection 为 **100 passed**。但最新源码审查发现 schema-2 issuer envelope → closure SQL reader 仍有 `workflow_fixed_test_closure_noncanonical` 接线缺口；因此 100 项只证明已接线的 persistence/backup 选择，不证明 issuer envelope 端到端路径已闭合。AF-2/AF-4/AF-5 的独立历史结果见 [references](../references.md#2026-12-07-af-2af-4af-5-continuation)；各选择不相加，也不等价于全量回归。正向链的 5 个失败仍是保留的执行缺口探针。
- 历史阶段联合选择为 **80 passed, 1 failed in 211.97s**（provider、qualification observation、settlement lineage）；当时失败是 `journal_fixed_test_lineage_result_conflict`。后续 provider 修复已提交，envelope/SQL/backup 修复已有总控七模块 **163 passed**，准入/派发/恢复另有 **299 passed**。这些选择有交集且范围不同，不累计；qualification observation 和 settlement lineage 仍不单独授予生产执行或结算。
- 推荐下一批五个切片：可信 qualification 注册读写、retained Node provider 装配、物理 stop/provider-zero 到结算的来源链、N 原账号 binding reader、G 取消意图恢复 worker。前三项可独立完成接口与失败验证，但正向执行必须按依赖顺序集成。

本报告回链：[工程规格入口](../README.md)、[交付登记](../delivery.md)、[固定源码/历史验证](../references.md)、[子系统合同](../subsystems.md)、[TaroBird 对照与路线图](../tarobird-comparison.md)。本报告是本地研究记录；生产运行事实由 Obsidian 中的 `Note/Infra/agent-fleet 部署与运维.md`维护。

## 1. 审计基线与证据等级

审计在 `<feature-worktree>` 进行，分支 `codex/tarobird-deep-development`，起始 HEAD `1643ca6b`（`test: define fixed-test closure persistence contract`）。主 checkout `<primary-worktree>` 当时位于 `main`；本次未编辑它。开始前已检查 branch、status、worktree list。

共享开发工作区当时已有 25 个 tracked 文件修改和两个 untracked 测试，主要覆盖 reader22 schema、receipt、closure SQL reader、backup、settlement reader 与 HTTP 兼容；本报告不修改这些文件，不提交，不启 gate，不访问模型或生产服务。测试运行期间其它工作可能继续发生，因此测试结果描述的是各次命令执行的观察，不宣称工作区被冻结。

`git rev-parse --is-shallow-repository` 为 `true`；可见历史 282 commits，日期 2026-11-24 至 2026-12-05。以下历史热点只代表可见历史，不能据此推断整个项目年龄或完整团队贡献：

| 历史观察 | 可见结果 | 审计含义 |
| --- | --- | --- |
| 文档热点 | `README.md`、`references.md`各33次，`delivery.md`31次 | 开发状态更新频繁，引用“设计/未实现”时必须核对具体源码和最新工作区 |
| 代码/流程热点 | `frontend/assets/api/client.js`18次，`.github/workflows/ci.yml`18次 | HTTP契约与发布流程是跨切片共享接点 |
| bug commit 热点 | `tools/platform/journal.py`9次，`tools/session/sync.py`8次 | 重放、生命周期与身份关联值得优先核查 |
| 可见贡献 | 非merge `dengyie`222、`mango`27；两者近三个月均活跃 | 不能用此 shallow 数据判定完整 bus factor |
| 月度提交 | 11月95、12月187 | 窗口短且12月未结束，不做同比趋势结论 |
| rollback 关键词 | 3个 deploy guard commit | 为部署兼容护栏，不等同于发生过3次生产事故 |

本次使用 `doc-lookup agent-fleet` 确认工程规格唯一维护源为本仓库工作台 README；生产部署与存储现状另有 canonical 入口。路由中的磁盘和发布数字不是本次远端 fresh 观测，本报告不据此推定当前可发布容量。README 已包含 12月6日增量，plan 文件已包含 12月7日 persistence 计划；这些日期均不作为生产上线证据。

证据等级采用现有 `delivery.md:155` 起的定义：L0为文档/源码，L1为纯合同，L2为本地集成/浏览器 fixture，L3为真实 family/OS，L4为生产发布与回滚。本次新增验证只落在 L1/L2；未补充 L3/L4。

## 2. Q/W/N/R/C/D/G/S/O 模块地图

下表源码引用为仓库相对路径与本次读取时的一基行号；共享工作区继续修改后行号可能漂移。历史 test 数只见交付登记，本次 fresh 命令另见第5节。

| 主线 | 当前模块与已落地事实 | 可定位证据 | 真实生产缺口 |
| --- | --- | --- | --- |
| Q 持久消息队列 | 原 Supervisor DB 内 queue、幂等submit、状态reconcile、default-off bounded dispatcher；N rejected fallback 的精确permit及source fence寿命已实现 | `hub/infrastructure/prompt_queue_repository.py:64,437,785`；`hub/application/prompt_queue_dispatcher.py:21,22,56`；`delivery.md:177` | 真实启用、原生会话/账号/节点兼容与发布回滚；Q基础不自动授予G投递权限 |
| W 会话工作台 | platform/native typed目录、registered profiles、四源inbox、scope journal、最多4窗格、GET-only receipt恢复；Muse source独立binding/catalog与迁移 | `hub/application/workbench_service.py:44,87,138,162`；`workbench_profile_service.py:183`；`subsystems.md:32,38,48,50`；`delivery.md:178`至186 | 真实source/账号和设备恢复验收；Muse上游分页仍无证据，catalog保持partial；rich payload或无稳定账号的恢复仍unsupported |
| N 原生运行中输入 | mailbox、generation、lane、Codex app-server codec/owned pipe、arrival-order proof、原Node observation publisher、显式rejected→queue UI | `hub/application/runtime_input_service.py:61`；`hub/composition/runtime_input.py:68`固定Codex版本0.160.0；`delivery.md:187`至192 | composition未安装原account/workspace attestation reader；launcher与真实family/OS证据未闭合，公开live input仍unsupported |
| R 不可变结果与批注 | 保存结果parser、可信hunk坐标、AEAD批注、原Supervisor DB与queue association原子回送、strict UI journal恢复 | `hub/application/review_comment_service.py:94,109,145`；`frontend/assets/views/agent-chat/result-review.js`；`delivery.md:193` | 当前slice已有UI，缺真实模型/生产验收；不能读当前节点工作区补造历史结果，也不能把批注清零当Workflow接受 |
| C 线性协作 | 3个固定模板、facade、原Run/Task delivery、可信root注册、原Workflow HTTP/UI | `hub/application/collaboration_workbench.py:27`；`hub/composition/collaboration.py:13`；`subsystems.md:132`至140；`delivery.md:194` | 真实独立审查/固定测试执行与模型语义质量；schema1仍最多8步，不能把C UI视为D并行执行 |
| D DAG与固定测试 | schema2建图/路由/隔离registry、generation control、bounded budget observation、Phase P/P1历史输入准备至ready；当前已接通可信 fixed-test dispatch、Node authenticated receipt、coordinator terminal handoff、reader-24 settlement 与 release | `hub/domain/workflow_dag_projection.py:113`；`hub/infrastructure/workflow_dag_repository.py:31`；`hub/infrastructure/workflow_fixed_test_terminal.py`；`tools/platform/journal.py:553,671,711` | 真实 Linux qualification、physical stop/no-start、生产 provider、完整多步 DAG fork/join 与 L3/L4 仍未闭合；本地 8 文件回归 158 passed、AF-3 五文件 109 passed 不能替代真实环境 |
| G 委派与trace | 有向grant、原TaskDB预算/child预留、runner lease来源；纯预算结算decision与固定拒执行；父取消意图/child lifetime fence与default-off bounded recovery worker已实现 | `hub/infrastructure/agent_delegation_repository.py:818,1021,1150,1215`；`hub/domain/delegation_execution.py:243`；`hub/application/task_service.py:450`；`delivery.md:210` | 真正硬预算执行、持久用量/原子settlement、公开工具与native投递；原 cancel intent 已有 default-off bounded recovery worker；它只恢复事件与 Supervisor control，不授予 G 执行或结算权限 |
| S 健康/额度/选机 | 被动Node metadata、quota/health存储、原policy/routing中的只读解释UI与注册requirements | `hub/application/engine_health_routing.py:74,143`；`hub/composition/engine_health.py:20,62`；`tools/platform/node_engine_health.py`；`delivery.md:211` | 实际runtime occupancy、原账号额度与Windows/NTFS和OS证据；unknown/容量0不能授予执行，解释不替代writer admission |
| O 通知与移动恢复 | inbox投影、加密subscription/outbox、owner/lease/send ledger、bounded worker、SW通用文案、browser journal、显式设置和启动schema preflight | `hub/application/notification_worker.py:20,65,113`；`hub/composition/notifications.py:16,120`；`frontend/workbench-notification-sw.js`；`delivery.md:212` | 真实PushSubscription/provider/手机后台到达、凭据配置及完整生产备份/发布；provider accepted只能证明provider接受 |

新功能默认关闭可直接定位 `hub/config.py:133`至137（C/S）、154（Q）、162至171（W）、182至184（O）。N composition 在 `hub/composition/runtime_input.py:1`至5 明示来源reader缺失，API启用也不能产生native写入权威。

## 3. fixed-test / DAG / NodeJournal / backup / settlement / runner 链路

### 3.1 当前链路分段

```mermaid
flowchart LR
  A[历史输入准备 ready] --> B[原子 admission + Command/outbox 构件]
  B --> C[Node first claim + journal fence]
  C --> D[retained Linux controller/provider]
  D --> E[固定 runner + capture + closure]
  E --> F[Artifact publication + Node lineage]
  F --> H[Hub receipt + reader22 closure]
  H --> I[physical stop/provider-zero + settlement]
  I --> J[coordinator terminal + release]
```

这是一条目标依赖链。上方当前总控摘要记录了本地 L2 已接通的 coordinator terminal handoff、reader-24 settlement 与 release；真实 Linux physical-stop/no-start、production provider、多步 DAG 汇合和 L3/L4 仍未闭合。backup 须对历史与 receipt/closure 做独立 offline 验证，不能沿此图自动 resume 或释放。

| 接点 | 实际已落地 | 尚缺或固定拒绝 | 源码证据 |
| --- | --- | --- | --- |
| Hub admission/dispatch | 一个outer savepoint内提交candidate/context、signed Command/outbox和external/null-Run binding，保留原事务与revision护栏 | admission参数仍是composition注入的qualification fixture；生产装配开关直接拒绝 | `workflow_fixed_test_admission.py:73`至80；`workflow_fixed_test_dispatch_writer.py:121,292`；`hub/composition/workflows.py:91`至102 |
| NodeJournal | 精确schema2 binding与主记录关联，读取使用同SQLite snapshot；legacy不可信side标unverified；opaque first claim、execution fence、durable result、closure lineage重放关联 | journal/succeeded或lineage不能独立证明物理stop或provider-zero | `tools/platform/journal.py:414,452,553,629,671,711,801,879` |
| Node runtime/provider | NodeRuntime接受受限provider protocol并传入executor；executor在prepare后再次核对原authority/identity，再执行、codec校验 | 没有任意launcher可推导的物理qualification；未提供可用provider时合法command明确拒绝 | `tools/platform/node_runtime.py:111,150,326`；`workflow_remote_test.py:271`至300、309至350 |
| Linux controller | retained cgroup/root/runtime slot observation、controller adapter、固定recipe与关闭/释放contracts | `_supported_controller()`直接return False；真实namespace/network/seccomp/source/cgroup/stop qualification尚未闭合 | `workflow_sandbox_qualification.py:281`至289、323至329；`linux_sandbox_controller_adapter.py:73`；`delivery.md:209` |
| result/closure publication | 纯two-pass result composer、retained authority-issued closure publisher、Node lineage已实现；copied DTO/wire不能成为caller authority | 发布字节与物理stop的本地retained authority尚无production consumer整链 | `tools/platform/workflow_fixed_test_closure.py:233`至276；`hub/infrastructure/workflow_fixed_test_closure.py:287`至296 |
| Hub reader22 persistence（已提交，envelope 接线待修） | additive closure schema/meta；bounded canonical bytes/source receipt/hash/size；receipt、provenance、journal、closure同原writer保存；已接线的 SQL reader/backup 选择保留 association | `5cd94abe` 已提交；persistence selection **100 passed**；base reader21仍21、successor独立22；源码审查定位 issuer envelope → inner closure canonical comparison 的 `workflow_fixed_test_closure_noncanonical`，不能把 100 项概括为严格 envelope 端到端完成 | `workflow_fixed_test_schema.py:33,34,127,135,440`；`workflow_fixed_test_receipt.py:194,225-231,322,378,383,390`；`workflow_fixed_test_closure.py:186,193,352` |
| backup/offline restore（已接线并记录，待同路径复核） | reader21 admitted history/source signature/Command验证已存在；reader22 closure审计与unknown occupancy检查、plain/encrypted quarantine已接线 | 旧 `134 passed, 7 setup errors` 只记录 fixture 缺口；接入 fixture 后 persistence selection 为 **100 passed**。issuer envelope → SQL reader 的 canonical comparison 缺口修复后，需沿同一 backup path 重跑；这仍不能证明物理 stop/provider-zero 或 settlement | `platform_backup.py:594,662,740,840,864,892`；`workflow_fixed_test_receipt.py:225-231`；`tests/test_workflow_fixed_test_backup_offline_validator.py:191,255` |
| settlement | same-writer authority读取、receipt/proof/scope复核，closed事实只形成non-authoritative observation | persisted closure仍带`persisted_closure_not_stop_authority`；empty usage仍`provider_usage_unverified`；writer终点固定抛unavailable | `workflow_fixed_test_settlement_reader.py:239`至308；`workflow_fixed_test_settlement.py:293,333`至336 |
| 原runner兼容 | 原Task runner poll、heartbeat、result/source保留；source cache含attempt identity、pending receipt与生命周期检查 | 不能把普通runner lease或generic Run恢复移植为schema2权限；DAG fixed-test仍无provider Run，不得合成Run/zero event | `hub/application/runner_service.py:73,113,138,182`；`tools/runner_source.py:115,169,232`；`tarobird-comparison.md:264,267` |

### 3.2 可复验的真实失败（历史审计快照；已被当前总控摘要 supersede）

1. `tests/test_workflow_dag_fixed_test_dispatch.py:91`的first-claim探针已可走原Command claim/NodeClient/receipt路径，但终态为failed，嵌套result的错误码是`dag_fixed_test_execution_unavailable`；不能把这个测试失败归因于尚无任何Node claim实现。
2. `tests/test_workflow_dag_fixed_test_dispatch_review.py:16,36`分别显式要求runner终态与manual-only missing lookup恢复；目前runner调用为0，均保留`pytest.fail`。它们证明缺少dedicated consumer，不是正常拒绝回归失败。
3. `tests/test_workflow_dag_fixed_test_integration.py:242,347`是原coordinator/dispatcher/runtime/actual pytest/receipt的pass-through观察。fresh结果为`step=ready`、`graph=running`，15项指标全部0：dispatch calls/rows、runner、pytest process、Command/outbox、authenticated terminal receipt、report/JUnit、passed evidence、child/root settlement、capability/writer release、step/graph terminal。故没有端到端成功证据。
4. `tests/test_workflow_fixed_test_settlement_authority.py:41,56`要求原writer零结算。当前先被reader21 authority条件拒绝，再映射成`dag_fixed_test_settlement_unavailable`；writer末尾本身也固定拒绝，即使补齐catalog仍不能当成已实现settlement。

这四类对应本次选择的5项FAILED。未选择control/no-start整矩阵，因此不把历史“6个RED”数量当作本次fresh结论。

## 4. 下一批建议切片（五项）

> 历史状态更新（已被当前总控摘要 supersede）：W metadata reader 修复已随 `be9c1de7` 提交；AF-2、AF-4、AF-5 的保守切片代码归属按当时工作树记录；AF-3 当时只有 record-only lineage 合同。当前 AF-3 五文件已 fresh 109 passed，并接通 reader-24 settlement、released-history validation 与资源复用准入；以下建议保留为后续深化方向。

### AF-1：可信 qualification 注册、撤销与原writer reader

**价值：** 解决原coordinator在production composition层就无资格authority的根因。原子dispatch构件已存在，不需要再实现第二个dispatcher。

- Owner：Hub既有Node/registration/credential store；先完成持久authority设计，再接`WorkflowFixedTestAdmission`。接口输出绑定owner、workspace、Node、boot、credential fingerprint、physical resource/profile/runtime/limits、source alias以及资格有效期的不可变snapshot。
- 复用：`workflow_fixed_test_admission.py:73`至80与`2026-12-05-dag-fixed-test-coordinator-authority-audit.md:94`至101的缺口定义；slot observation与existing registered inputs。
- 独立验收：显式备份/迁移；同writer snapshot复核；撤销、boot变更、expiry、资源/profile/runtime漂移全部在占用/Command写前拒绝；两coordinator竞态/rollback证明至多一个admission。默认关闭，不能因fixture输入而接受production flag。
- 依赖/边界：L1/L2可独立实现；真实正向资格需AF-2的L3，不能只新增constructor boolean清除`dag_fixed_test_production_authority_unavailable`。

### AF-2：retained Node provider与固定runner的一次性装配（record-only caller 已完成，concrete provider 正在集成）

**价值：** 从“contracts/handle都存在”进入实际provider caller，复用当前first claim与生命周期，解决runner尚未到达的问题。

- Owner：`NodeRuntime`及`workflow_remote_test.py` provider边界；将原admission resolver、trusted source reader、controller handle、seal/reobserve、固定recipe、capture validation、two-pass closure/publication、NodeJournal lineage串入同一retained lifecycle。
- 复用：`2026-12-06-node-provider-lifecycle-contract.md`、`2026-12-05-node-fixed-test-controller-assembly.md`和当前`NodeRuntimeConfig.fixed_test_execution_provider`。
- 独立验收：copied authority/admission/materialization/closure拒绝；journal fence丢失、boot/resource变化、capture失败、publication unknown后保持占用且不可rerun；相同Command只执行一次；manual-only missing lookup只unknown/deferred。禁止开放任意命令。
- 当前证据：provider/qualification/lineage root 联合选择 **80 passed, 1 failed**；失败为 `journal_fixed_test_lineage_result_conflict` → `dag_fixed_test_first_claim_unavailable`，需先由 AF-1 收口 Journal result digest handoff，再由 AF-2 重跑一次真实接线。
- 依赖/边界：L1/L2装配可以独立提交；真实L3需delegated cgroup、namespace/mount/proc、网络/seccomp、source/runtime与physical stop证据；未取得时`_supported_controller`及provider availability仍保持关闭。

### AF-3：物理stop/provider-zero来源链与原子settlement

**价值：** reader22把closure字节存下后，下一步应建立可信来源链而非清除writer尾部拒绝。

- Owner：原Hub receipt/Workflow writer；新增受审查的command→physical closure→provider-zero lineage reader/record，再由same-writer settlement统一消费。
- 复用：当前reader22工作区增量、`workflow_fixed_test_settlement_reader.py:281`至308、`2026-12-05-dag-fixed-test-settlement-writer.md`。禁止以empty usage table、typed DTO、NodeJournal状态、退出码、lease expiry替代证据。
- 独立验收：精确command/context/generation/source receipt/result/closure身份；完整祖先/child/root预算；receipt/evidence/settlement/capability与writer lease释放在一个原writer事务内提交；重复replay不二次charge/release；变更/unknown/missing lineage保留全部held；每个写入点注入fault证明rollback。
- 当前接线缺口：`workflow_fixed_test_receipt.py:225-231` 在解析 issuer envelope 后取 inner `.closure`，随后与完整 outer envelope 做 canonical bytes 比较，触发 `workflow_fixed_test_closure_noncanonical`；characterization 已记录在 `tests/test_workflow_fixed_test_settlement_lineage.py:444`。AF-3 应修复 receipt envelope → SQL reader → backup 的同一原路径，并保留 schema-1 兼容与 unknown occupancy。
- 依赖/边界：reader22 persistence 已提交并有 **100 passed** 记录；正向物理stop来源依赖正在集成的 AF-2 provider。当前只能交付 schema/reader/拒绝或 record-only 测试，整个正向矩阵转绿前不接生产coordinator或release gate。

### AF-4：N 原账号/workspace binding reader（Codex read-only adapter 已完成，真实 launcher 仍缺）

**价值：** N1–N9已投入较多实现，composition仍缺最前置的original attestation reader；补此reader比拓展更多family UI更接近闭环。

- Owner：原session/account/attachment authority；通过`RuntimeInputService`现有binding_reader port提供精确account revision、workspace、owner Node、runtime generation/turn、引擎版本与writer attachment身份。
- 复用：`hub/composition/runtime_input.py:1`至5、68至72；`runtime_input_service.py:62`；`native-control-acceptance.md`。
- 独立验收：只读、不触发audit/maintenance/lease；账号撤销/版本变化、wrong owner/workspace、stale generation、attachment失效全部在写前拒绝；queue与steer共用lane/fence；只在显式操作时取得permit。真实launcher/family/OS留作后续L3，不把reader存在当live input支持。
- 依赖/边界：与D/settlement独立；先限已固定版本的Codex，Claude/Pi/ACP继续按各自unsupported合同处理。

### AF-5：G 父取消意图的有界恢复worker（default-off worker 已完成，后续只做生产 owner 接入）

**价值：** 当前父cancel后持久intent已有，但事件发布后崩溃恢复依赖再次调用父cancel；补后台恢复能提升可靠性且无需解锁G执行。

- Owner：原TaskService/TaskRepository及Supervisor幂等outbox；复用`task_service.py:450`至498的原drain语义，不另建任务状态机或调度器。
- 复用：`agent_delegation_repository.py:215,249,264`；`subsystems.md:193`至195；`2026-12-05-delegation-parent-cancel-fanout.md`。
- 独立验收：bounded/keyset intent扫描、owner/actual attempt/CAS与当前child lifetime fence复核；commit后处理；重启/重复worker/崩溃于publish与ack之间只重复幂等控制或事件；unknown与已派发held不释放；不复活旧child；gate-off不启动worker。
- 依赖/边界：与AF-1至4独立，风险面小；G硬预算执行、native投递和provider结算保持关闭。

建议并行边界是AF-1的authority存储、AF-2的Node caller合同、AF-4的N reader、AF-5的取消恢复各自owner；AF-3需冻结reader22接口后实施。集成次序为AF-1/2→可信receipt/stop/zero来源→AF-3→原coordinator正向矩阵；不要同时在五个包中扩大公共gate。

Q/W/R/C/S/O的下一阶段主要是真实账号/设备/OS与L4验收；它们不是空白模块。O真实手机后台到达、N真实engine版本和D真实Linux资格分别记证据，不能彼此代证。完整snapshot/release/rollback容量需当前canonical运维证据核验，本次未执行该验证。

## 5. 本次fresh测试命令与结果

执行目录为仓库根。统一禁用bytecode与pytest cache；测试使用本地临时fixture，没有真实账号/模型调用或生产写入。

### T1：reader22、NodeJournal、provider authority与coordinator抽样

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:tests python3 -m pytest -q -p no:cacheprovider \
  tests/test_workflow_fixed_test_closure_sql_reader.py \
  tests/test_workflow_fixed_test_receipt_provenance.py \
  tests/test_workflow_reader22_api_compatibility.py \
  tests/test_workflow_fixed_test_backup_offline_validator.py \
  tests/test_workflow_fixed_test_settlement_writer.py \
  tests/test_node_journal_dag_binding.py \
  tests/test_dag_fixed_test_lineage.py \
  tests/test_dag_fixed_test_provider_authority_binding.py \
  tests/test_workflow_fixed_test_coordinator.py
```

观察：**134 passed, 7 errors in 94.70s，exit 1**。7项均为`fixture 'admitted_backup' not found`：plain/encrypted reader22 restore两个case及missing/bytes/digest/size/source_digest tamper五个case；定义位置`test_workflow_fixed_test_backup_offline_validator.py:191,255`。这是测试接线缺口，未执行到offline validator，所以不能据其推断生产validator已失败或完整restore已通过。共享工作区修复后应由owner重跑并另记结果，本报告不改测试。

### T2：保留的正向Node/coordinator/settlement探针

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:tests python3 -m pytest -q -p no:cacheprovider \
  tests/test_workflow_dag_fixed_test_dispatch.py \
  tests/test_workflow_dag_fixed_test_dispatch_review.py \
  tests/test_workflow_dag_fixed_test_integration.py \
  tests/test_workflow_fixed_test_settlement_authority.py
```

观察：**5 failed in 13.34s，exit 1**（root 最新运行；旧 **2.17s** 只保留为历史时间）。具体断点见3.2。没有skip/xfail替换，这些失败保留为当前正向行为要求。

### T3：Q/W/N/R/C/S/O与runner服务抽样

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:tests python3 -m pytest -q -p no:cacheprovider \
  tests/test_workbench_service.py \
  tests/test_review_comments.py \
  tests/test_collaboration_workbench.py \
  tests/test_engine_health_routing.py \
  tests/test_prompt_queue_dispatcher.py \
  tests/test_notification_bootstrap_schema.py \
  tests/test_native_control_http.py \
  tests/test_runner_config.py
```

观察：root 最新运行 **270 passed in 29.09s，exit 0**（旧 **8.29s** 只保留为历史时间）。这只证明所选模块本地合同与服务兼容；未运行完整frontend/browser、全量Task/Run矩阵、所有backup/recovery、真实Linux或L3/L4。另有 coordinator recovery **17 passed in 145.28s**、W 八模块独立 fresh **305 passed in 8.58s**，以及 W metadata reader 定向 **22 passed, 50 deselected**；这些是补充证据，详见 [最新集成状态](../references.md#2026-12-05-final-development-state)。

## 6. 文档与现状需要同步的具体位置

本次只写审计文件，以下是给文档owner的后续维护项，不改历史证据内容：

| 原文字位置 | 滞后/分歧 | 建议维护动作 |
| --- | --- | --- |
| `architecture.md:3` | “其余子系统仍为设计”与已checkpoint的W/N/R/C等不符 | 保留架构日期，状态摘要指向最新delivery并说明哪些已有本地实现 |
| `subsystems.md:108,114` | R写“待实施/R3 UI仍在实施”，delivery:193已有R3 UI与恢复 | 更新当前状态，历史阶段命令继续保留 |
| `tarobird-comparison.md:263` | FT-3仍“未实现”，当前reader21 admitted validator和reader22增量已存在 | 分开登记reader21已交付、reader22工作区验证中与未取得production restore |
| `tarobird-comparison.md:266` | FT-6仍写未接receipt consumer，reader22原HTTP/receipt接点已增加 | 描述authenticated持久association与仍缺retained stop authority，不合并两种权威 |
| `workflow_fixed_test_settlement.py:333`源码注释 | “reader21无persisted closure”不再完整描述reader22工作区 | 后续代码owner更新解释；固定拒绝仍合理，因为provider-zero/physical-stop链未完成 |
| `README.md`/plans日期 | 12月6–7日计划与12月5日现场并存 | 以commit/worktree状态和fresh命令登记实施，不将文件日期当发布日期 |

本报告与现有交付表共同构成研究入口；若挂载为长期开发导航，应由文档owner在README或delivery登记回链，并按既有Obsidian项目索引维护规则接入，避免新增孤立权威入口。
