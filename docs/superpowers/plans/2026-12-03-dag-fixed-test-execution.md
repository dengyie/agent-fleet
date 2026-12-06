# DAG Fixed-test Execution Release Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking. Root assigns file ownership, reviews shared contracts and failure evidence, integrates the original authorities, and owns release qualification.

**Goal:** 在原 Workflow、Capability、Commands、ArtifactStore 和 Usage 权威内交付一个完整的 schema-2 固定 Linux Node 测试执行闭环：原 coordinator 准备输入并原子 admission，真实 Node 在受约束的独立写入环境执行固定 pytest，原凭据回执驱动发布、预算结算、停止和恢复。仅在整个闭环通过验收后启用精确注册的测试目标。

**Architecture:** 保留唯一 `WorkflowCoordinator` 和原平台 SQLite writer。新增精确的固定测试执行上下文，由原 `WorkflowDispatchService` 消费 dedicated Node `StepExecutor`；它通过原 `CommandRepository` / `CommandDeliveryService`、`NodeClient` / `NodeJournal` / `NodeToolExecutor` 调用真实 `NodeRemoteTestExecutor`、`FixedTestRunner` 和 `SandboxBackend`。新增上下文、沙盒关联和终止证明只是原执行记录的闭合扩展，不构成另一套调度、租约或用量权威。schema-2 原子 admission、command binding、历史输入、物理沙盒、结算、cancel/recovery、reader 和 backup 必须作为一个执行 release 验收。

**Tech Stack:** 现有 Python 3.10+、标准库 sqlite3 / dataclasses / hashlib、原 Ed25519 Commands 和 artifact receive、原 pytest / JUnit 验证器、原平台备份及 Linux 管理员配置的隔离 launcher。无新增云服务、数据库、模型调用或软件包下载。

## Global Constraints

- 当前审计基线为开发分支 `codex/tarobird-deep-development` 的 `a7e68699877035bb5da1c3e2a58b4da0edcbbc34`。本文所有待办均为**未来实施和验收项**，不表示已经实现。Root 并行修改的工作不作为本文完成证据。
- 保护主 worktree；实施前检查 branch、status、worktree list。共享文件只有表中 owner 可改；Root 合并单一责任切片，worker 不 stage、commit 或覆盖其他 agent 的改动。文档和代码使用 UTF-8 without BOM。
- 权威入口：[Agent Workbench](../../development/agent-workbench/README.md)、[合同冻结与版本协调](2026-12-03-dag-fixed-test-contract-freeze.md)、[DAG 总计划](2026-12-02-workflow-dag.md)、[Atomic Admission](2026-12-03-dag-atomic-admission.md)、[Phase P](2026-12-03-dag-phase-p-preparation.md)、[Prior-code Preparation](2026-12-03-dag-prior-code-preparation.md)、[Generation Control](2026-12-03-dag-generation-control.md)、[Isolation Registry](2026-12-03-dag-isolation-registry.md)、[Execution Facts](2026-12-03-dag-execution-facts.md)。当前 task 级代码切片不得改变 prepared-only reader 或打开正向执行 gate。
- P0/P1 已能通过原 coordinator、claim 和 signed receive 达到 schema-2 `waiting_node` / `ready`，保持零执行 footprint。D2e 仅交付默认关闭的 `retry` / `invalidate` 历史控制。这些事实均不授予执行能力。
- 当前分支已实现纯 `RegisteredDagFixedTest`、`DagUnadmittedTestContext`、`DagAdmittedTestContext`、`NodeSandboxQualification`、`DagFixedTestTerminalProof` 与 schema-2 request/result codec；request 包含显式 `node_id`。这些 core DTO/codec 尚无 Hub admission、Command receipt、NodeJournal、Usage projector 或 execution consumer。D2d4 预算预检只是 default-off、same-writer、无写入的观察接口，详见 [Atomic Admission 的 D2d4 记录](2026-12-03-dag-atomic-admission.md#d2d4-original-writer-budget-observation-checkpoint-2026-12-04)。
- 当前分支另有 FD-relative Linux cgroup v2 process-domain controller 与 inherited-FD exec trampoline。本机 fixture 测试不提供 live Linux delegation、namespace/network/source-tree confinement 或 release qualification。
- 现有 reader 20 的 prepared-only validator 和 backup 继续拒绝 schema-2 execution footprint；不得把 `DagPreparationFootprint` 的零校验删除或改成忽略已有 root。未来执行 workflow 中的后续准备必须走另一个显式、精确的上下文。
- 仅固定 `coding.test` 的 `coding-delivery-tests@1` recipe。现有实际 argv 为 `sys.executable -m pytest -q --junitxml=.fleet-workflow-results.xml`；使用临时 checkout，写入报告、缓存及 sandbox home/tmp。它是 writer；`workspace_read` 风险标签和图上的 `read_only` 不能证明物理只读或隔离。
- 初次支持只允许注册的 `isolated_writer` Node sandbox 目标；`read_only`、`serial_writer`、native/model、任意 shell/argv、graph path 和未经审查的 capability/adapter 均拒绝。保留 DAG 原声明的 `max_parallel <= 4`，实际可用容量还受已验收的物理 slot 数量限制。
- Provider/Node/ArtifactStore I/O、source 解压、物理 probe 和 launcher 都不能在平台 `BEGIN IMMEDIATE` 内执行。原事务中只重读权威元数据、验证精确候选身份、写原记录及扩展关联。
- 不以 unknown、缺回执、缺 usage event、超时、lease expiry、claim 丢失或 snapshot restore 证明停止/零用量。保留全部历史 occupancy；任何不完整或坏关联都 fail closed，禁止截断、补零或用当前 generation 替换历史 pin。
- 中间切片可以交付纯函数、同连接 participant 和测试，但不能注册正向执行目标、启动 DAG executor 或发布“已支持 admission”。执行开关默认关闭；整个 release 的真实 consumer 和恢复闭环通过 Task 10 后才可启用。
- 软件/二进制单文件超过 10 MB 的下载必须遵循用户下载规则。物理沙盒验收优先使用已安装工具及已授权的测试 Node；可用 launcher 缺失时保留 gate 关闭，记录环境事实，不把 plumbing fixture 算作替代验收。

---

## 1. Existing Authority and Evidence Boundary

| 已审计来源 | 基线事实 | 本 release 必须补齐的消费点 |
|---|---|---|
| `hub/infrastructure/workflow_repository.py` | 原 `transaction(write=True)` 使用 `BEGIN IMMEDIATE`；`_connection` 验证原 DB、活动事务和 FK，再用 savepoint。`admit_step`、dispatch record、observation、stop/reconciliation 等执行路径仍为 v1；`_project` 使用线性投影。 | 在原 writer 内提供独立的 schema-2 admission 分支，并对 dispatch/bind/observation/stop/recovery 做精确版本路由，保留 v1 语义和 DAG 投影。 |
| `capability_repository.py` / `capability_workflow.py` / `capability_routing.py` | `_candidates` / `_select` 可同连接读取真实 policy、credential、offer、global held/isolated、memory/disk；`admit` 和 `RegisteredCapabilityRoute.requirements` 仍要求 v1，remote test 识别固定 v1 `test`。 | 固定 DAG 注册和 requirements，不把现有 v1 registration 改成接受任意 DAG。复用原选择、hold 和 binding 表。 |
| `workflow_budget.py` / `usage_repository.py` | 原 child occupancy 为 settled charged，否则 `max(reserved, charged or 0)`；runtime hook 和 projector 仍为 v1，历史 dirty check 仅同一步。`ledger_usage` 没 event 返回 `None`。 | 全图全历史 root/child 检查、原 usage hook 的版本路由、晚到事件重投影、严格 no-provider terminal proof。 |
| `hub/application/workflow_dispatch.py` | 已有 `StepExecutor`、`DispatchStore` 和 `WorkflowDispatchService`。原流程为 begin → authorize → create/lookup → bind → inspect；recovered sending 先 lookup，非幂等 executor 不能再次 create。 | 直接消费原 service；dedicated Node executor 必须声明真实 capabilities，手动重试类的测试 command 不获得重跑权限。 |
| `workflow_run_executor.py` / `capability_dispatch.py` | 当前真实 remote test 从原 Run/config/message/lease 发出；`_context` 要求 Run，`_remote_test_context` 硬编码当前 succeeded `develop`。`pinned_dispatch` 的解析本身没有显式 v1 guard。 | 新 DAG command context 分支验证原 dispatch 和历史 source，不能伪造 Run/conversation，也不能笼统称所有 pinned parser 都 v1-only。 |
| `workflow_delivery_repository.py` | `DeliveryRunLease`、`target_for_run`、`remote_test_request`、`_current` 和 predecessor 查询仍绑定线性模板、固定 `test` / `source`。 | 在原 delivery authority 下增加 generation/token 精确路径，保留旧 Run lease API。 |
| `tools/platform/workflow_remote_test.py` | `NodeRemoteTestExecutor.execute` 验证 signature、capability、Linux、manual-only、receipt；command `run_id` 当前固定 `wf-run-<token>`，实际调用固定 runner。 | 增加明确版本化的 DAG envelope；旧 command 不变，新 command 必须由真实 NodeRuntime 配置接收。 |
| `tools/platform/journal.py` / `command_repository.py` | `NodeJournal.begin` 才决定首次执行；running redelivery 变 unknown，terminal 不重跑。原 Commands 有同连接 enqueue、outbox、凭据 receipt 和 timing/control。 | 新上下文绑定 command ID、args hash、boot/slot、worker 和结果；保留 journal 不重跑原则，补物理停止和完整结果恢复。 |
| `workflow_dag_preparation.py` / reader / `platform_backup.py` | prepared facts 校验每项 execution footprint 为零；backup `_validate_prepared_workflows` 拒绝 root、dispatch、child budget、hold/binding、writer lease。 | 保留 prepared-only 分支；新增 admitted execution 的完整离线闭合 validator 和显式 reader/migration。 |
| `workflow_isolation.py` / registry / `SandboxBackend` | 现有 `IsolationTargetBinding` 仅接受 directory backend；目录身份比较不能证明 live confinement。launcher 存在只是可用性检查，`SandboxBackend` 自身不会证明 launcher 配置正确。 | 单独 Node sandbox identity/qualification；physical alias、namespace、辅助写入、资源限额、stop/recovery 的真实证明。 |

历史 P0/P1 记录的 `929 passed, 5 skipped`、D2d3 的 focused/compatibility 检查以及 D2e 控制检查只支持其相应切片；本文不将它们列为 DAG 正向执行证据。现有 `tests/test_remote_workflow_test_execution.py` 明确注明 fixture launcher 只证明 plumbing，不能证明 Linux confinement。

可独立交付的两个 v1 修复应由 Root 分别验收：首次 definite dispatch rejection 仅释放确实未使用的 hold/budget；固定 remote test 在完整 no-provider terminal proof 下结算零用量。它们能改善现有正向链，但不会使 schema-2 可执行。前者的独立计划见 [Rejected Dispatch Release](2026-12-03-workflow-rejected-dispatch-release.md)；Root 已观察到新回归测试 RED，本文不代替 Root 记录或复跑该证据。

## 2. Fixed Product and Actual Consumer Contract

### 2.1 Supported graph shape

第一轮正向 fixture 是具有一个明确外部授权 `CodeRevisionReference` 的单测试节点 schema-2 graph；第二轮是同一 immutable source 的两个独立固定测试节点，以验证 ready-set、公平性和 `max_parallel`。prior-code fixture 使用已由原 publication/preparation 权威保存的历史 producer 结果；本 release 不顺带宣称支持 DAG native/model producer。

测试节点必须是 `kind='validation'`、精确 adapter/policy/recipe/capability revision、固定 source input 和固定 report/evidence 规范。step key 可由注册映射为合法 graph key，不能靠字符串 `'test'` 识别权威；source alias 由原 input registration 给出，不能默认所有 graph 都有 `'source'`。图的 isolation workspace reference 必须解析到已审查的内部 Node sandbox registration。

“测试完成”与“测试通过”分开：可信回执证明固定测试运行并产生完整报告；只有验证通过的 evidence 才允许后继。测试失败仍发布 bounded 失败报告并进入 graph 的 fail-fast 停止路径。缺 JUnit、错 subject、结果截断、transport success 但无合法报告均不能构造成功 verdict。

### 2.2 Existing pure contracts; execution consumers not wired

下列 pure frozen/slotted DTO 与 bounded codec 已在当前工作分支提供。它们只校验、规范编码和关联纯值；不读 Hub 数据库、不认证原 Command receipt、不建立 admission 或授权执行。Hub/Node/Commands/Usage/backup 的 consuming integration 仍按本计划待办。

| 提案 | 最小身份和职责 | 真实消费者 |
|---|---|---|
| `RegisteredDagFixedTest` | Pure registration value 已有 exact canonical fields/revision/recipe/resource bounds；可信 Hub composition 和 persistent registration authority 尚未接入。 | 待接原 coordinator fixed-test branch 与 capability same-connection participant。 |
| `DagUnadmittedTestContext` | Pure context value 含 workflow revision/generation、canonical resolved/registration/source digests 与 producer pins；自身没有 writer/lease/dispatch 权限。原 signed receive grants/results 的 Hub 重验尚未集成。 | 待由最终 original writer 重验；不能调用 executor。 |
| `DagAdmittedTestContext` | Pure admitted-context value含 dispatch/Node/boot/qualification identity fields；没有原 hold/binding 查询或持久 context association 消费者。 | 待接 `DagFixedTestStepExecutor`、原 Commands guard 与 stop/recovery writer。 |
| `NodeSandboxQualification` | Pure qualification DTO 与 digest parser 已有；live provider 默认不可用，当前没有可信 production controller 或 admission consumer。 | 待接原 capability selection、Node first-claim pin 与物理恢复。 |
| `DagFixedTestTerminalProof` | Pure proof DTO 已有；v1 zero-usage verifier 独立存在，但不能认证原 receipt 或自行观测 closure。 | 待接原 Command receipt、NodeJournal、child/root projector、hold/lease release 与 backup validator。 |
| `DagFixedTestStepExecutor` | 尚未实现。 | 未来消费 **现有** `WorkflowDispatchService`，不新增 scheduler。 |

选择 dedicated command binding：使用现有 `ExecutionBinding(kind='external', execution_id=remote_test_command_id(token), run_id=None)`。原 child reservation 的身份仍是 workflow/step/generation；`child_request_id=None` 如实表示不存在 provider Run。command 使用 `run_id=None` 的新 DAG protocol 分支；不能通过创建空 Run、虚假 conversation/message 或填入不存在的 `wf-run-*` 来绕过旧 guard。

纯 schema-2 request/result exact fields、canonical encoding、proof DTO 与 64 KiB 外层结果边界已在 shared core codec 中实现并通过局部回归；request exact key 含 `node_id`。Task 1 剩余工作是核准 trusted Hub composition、future storage declaration/reader marker、真实 consumer map 与签名/receipt 两侧集成，不可据 pure codec 通过宣称整个 Task 1 完成。recipe 保持 `coding-delivery-tests@1`，command action 保持 `tool.workflow.test`，retry class 保持 `manual_only`。旧 schema-1 wire/Run path 原样保留。任何新增运行时 field/enum 必须同时在 Hub、shared codec、Node、Commands guard、backup 和 tests 中闭合。

### 2.3 End-to-end path and transaction boundaries

```mermaid
sequenceDiagram
    participant C as Original WorkflowCoordinator
    participant W as Original Workflow SQLite writer
    participant D as Original WorkflowDispatchService
    participant Q as Original Commands and delivery
    participant N as NodeClient and NodeJournal
    participant S as NodeRemoteTestExecutor and Sandbox
    participant A as Original ArtifactStore
    C->>W: Phase P resolve/freeze/receipt-ready
    C->>W: Fixed-test admission, same connection recheck
    W-->>C: Original dispatch token + admitted context
    C->>D: Dispatch exact step/generation/token
    D->>W: Begin/authorize original dispatch
    D->>Q: Same-store fixed context + command/outbox bind
    Q->>N: Signed fixed command
    N->>N: Original journal first-claim gate
    N->>S: Pin qualified slot, materialize source, fixed pytest
    S-->>N: Bounded result + terminal resource proof
    N->>Q: Original authenticated receipt, durable retry
    D->>Q: Inspect original command/result; never rerun
    D->>A: Validate and publish immutable report outside writer
    D->>W: Generation-pinned publication/evidence/observation
    W->>W: Original child/root settlement + proven release
```

admission 与 command creation 是两个短事务。第二个事务仍使用原平台 writer：重验 dispatch/context → 在未提交事务内绑定原 dispatch → 原 `CommandRepository.enqueue(..., connection=...)` 和 prepare/sign/guard → commit。guard 因此验证 bound context，无需为可执行 command 放宽成接受 unbound/sending。先于 commit Node 无法 claim，失败时 command/outbox/binding 全部 rollback。

原 `WorkflowDispatchService` 随后的 `bind_dispatch` 必须是同一精确 binding 的只读幂等确认。现有 v1 实现在查 binding 前先验证 `record.revision`，不能直接重用这一顺序：第二事务已递增 revision 时它会拒绝自己刚完成的绑定。新的 DAG 分支先验证当前 claim owner/epoch/expiry、同一 current generation/token/payload/target/resolved/context 及已提交 binding 的逐字段相等；全部匹配才返回当前 record，不再次 mutation，不要求旧 record revision 等于绑定后的 revision。未绑定的新写入仍要求 exact expected revision；错 binding、失效 claim、历史 generation 一律拒绝。该幂等分支不得改变 v1 原行为。Task 5 必须实测该 stale-record 交界和并发 poll，而不是只把事务顺序写进文档。

`lookup` 只能返回已存在且完整关联的原 command/binding；不存在的 recovered sending 对 manual-only test 必须 unknown，不能重新发送。只有仍被 original writer 证明为首次、未开始、未入队的 intent 才可创建唯一 command。terminal receipt 重试和 artifact publication 重试都不得重新运行 pytest。

## 3. Storage, Validation, Budget and Recovery Invariants

### 3.1 Original transaction and schema closure

最终 admission 在原 `WorkflowRepository.transaction(write=True)` / `_connection` 下完成：

1. 精确 reader、schema discriminator、definition bytes/hash 和 current registration。
2. owner/workspace/workflow、claim owner/epoch/expiry、expected revision、open/cancel/pause/deadline。
3. current step/generation、canonical contract/resolved bytes、required predecessors、所有 frozen historical producer pins、input grants 与 authenticated succeeded receive results。
4. 原 capability same-connection selection：policy、credential、workspace enabled、capability/adapter/offer revision、boot freshness、global slots/memory/disk、known-binding 完整性。
5. 已 qualification 的 Node sandbox registration 和全局 physical conflicts；任何 unknown 或不可比较的资源拒绝。
6. bounded 全图全历史 budget inventory 和 `max_parallel`；不是先查 candidate 后无条件写入。
7. 同事务写原 dispatch、child reservation、capability hold/binding、DAG edge closure、root、原 logical writer lease、fixed context/resource association、step/workflow state/revision/event/queue。

任何一步失败回滚所有上述 footprint，包括 root 首建。可接受外部 connection，但必须为原 DB main、活动 writer transaction、FK=1；不能另开 connection、附加数据库冒充 main、TEMP shadow 或在 participant 内 commit/改变 caller 生命周期。

扩展采用[合同冻结第 6 节](2026-12-03-dag-fixed-test-contract-freeze.md#6-最小存储与-readermigration-协调方案)的最小方案：`workflow_fixed_test_schema_meta` 与一张 `workflow_fixed_test_contexts` association 表。context、qualification、terminal proof 的 snapshot/digest 对不可变或只写一次；原 dispatch、capability、budget、logical writer lease、Commands 及 publication 仍为权威。全局 physical occupancy 从 extension 与原 `held/isolated` writer lease 导出，不另建 mutable resources/settlement 表。原 root/edge/writer 表已有 D2a 声明，禁止改为宽松 schema 来容纳不完整数据。此处取代早期四表提案；实际 DDL 与 candidate reader21 均尚未安装。

`workflow_dag_schema.inspect_optional_schema` 按 namespace 精确枚举，当前接受 reader 17/18/19/20；扩展不能悄悄使用未知 `workflow_dag_*` 名称，不能只在新 inspector 加一个版本而漏掉 routing/isolation/preparation/backup。**reader 21 是 Task 1 的候选值，不是已批准或已实现版本**。Root 在 Task 1 核对所有 marker 占用后冻结一个具体的 execution reader；选择和 exact declaration 集合必须写入代码常量、fixture、迁移及本计划验收记录，再实施 production migration。

### 3.2 Prepared-only versus executing-workflow preparation

保留 reader20 的原 `DagPreparedGenerationFacts` / `DagPreparationFootprint` 语义：workflow 不得有 root，consumer 不得有 dispatch、child budget、hold/binding 或 writer lease。新增 `DagUnadmittedTestContext` / admitted execution validator 处理 execution reader 下的 workflow：

- 尚未 admitted 的 consumer 仍必须无该代执行 footprint；workflow 的其他 generation 可有完整、合法的 root/执行事实。
- 读取并校验整个 execution inventory 后，才能允许 sibling 或后继继续 preparation；root 缺失/多余、partial child association、外 workspace 坏行必须拒绝。
- admitted consumer 的输入及 producer pins 永久冻结；不能再调用纯 preparation writer 改 resolved snapshot、替换 Node、重新授权 artifact 或读取当前 producer 代来“修复”历史。
- 新 preparing-context consumer 由原 coordinator 明确选择；不能在原 validator 内 `if root: ignore`。backup 也按 exact installed reader 和 footprint 做同样版本分支。

### 3.3 Budget calculation and settlement

inventory 先按 owner/workflow 读全量、`1024 + 1` sentinel，再验证 workspace/history/contract/generation/child/dispatch association，不能用精确 workspace JOIN 隐藏坏行。整数为 exact int，范围不超过 `9007199254740991`；在 Python 安全累加并逐步校验，不用 SQLite `sum` 绕过 overflow。settled child 必须有 non-null exact charged counters；unknown counter 保持 nullable。

对每个 step 的**全部 generation**及全图的**全部 child reservation**：

```text
occupancy(child, dimension) =
    charged                                      if settlement == settled
    max(reserved, charged if present else 0)      otherwise

root_used = sum(occupancy of all steps, all generations)
step_used = sum(occupancy of this step, all generations)
new child allowed only if:
    root_used + new envelope <= immutable DAG root limit
    step_used + new envelope <= immutable step limit
    generation <= immutable max_generations
    no dirty settled child anywhere in workflow history
    no unknown/incomplete/overrun authority required for this admission
```

root 是 envelope 和 aggregate projection，不能再把 root charged 加到 child sum 造成双扣。first root 只能在 prior root/child/dispatch 都不存在时建立为 `reserved(0,0)`，limits 来自 immutable definition；有 child 无 root 是损坏，不得补建。existing root limits/digests、workspace 和 settlement 必须闭合；全图任一 settled child 的 active budget check 都阻止新 admission，先由原 projector 重算。

固定 test child reserve `(0,0)`；这仅描述固定 adapter 没有 provider 通道，不证明测试已经完成。原 no-provider verifier 在 original authenticated terminal command、exact recipe/context、完整 resource stop proof 和禁止 provider hooks 的 architecture revision 全部闭合后，才把 child settled 为 exact `(0,0)`。普通 Run 缺 usage event 继续 unknown。不得伪造 usage event 或 request count 来触发旧 `ledger_usage`，也不得把 test command ID 填进不存在的 Run。

原 `check_request_budget` 在 existing v1 逻辑前识别已存 fixed-test command execution identity，任何尝试把它当 provider request 的调用均拒绝；其它 Run 继续原模型窗口/owner policy。future model DAG target 仍不在本 release 支持范围；纯 root 算法的 nonzero tests 只是验证上界，不授权模型执行。

当前观察边界（2026-12-04）：`project_dag_budget()` 与
`WorkflowDagBudgetReader.precheck()` 已实现有界全历史 occupancy 计算及同连接只读读取。原 coordinator/repository 可每个 tick 产生至多一个 default-off、revision-fenced observation；其 DTO 恒为
`execution_authorized=False`，不写 root/child reservation、dispatch、lease、command、event 或 settlement。Root fresh 运行精确九模块预算预检／准备／facts／coordinator／repository 选择：**872 passed in 48.78s**，见 [D2d4 checkpoint](2026-12-03-dag-atomic-admission.md#d2d4-original-writer-budget-observation-checkpoint-2026-12-04)。本节要求的 same-writer admission 仍未实现；将来必须在同一 writer 内联合重读预算、capability、物理资源与输入回执权威后才能写 execution footprint。

root 在 live/unresolved child 存在时保持 reserved；terminal graph 但任何 child 无完整 settlement 时为 unknown；只有 terminal graph、全部历史 child 有完整权威 settlement、无 pending/dirty checks 时 settled，charged 为精确 child sum。晚到 usage/proof 与重复 receipt 要幂等、单调，原 dirty check/revision/event 通道驱动重投影；settled charge 回退或超 envelope 进入明确异常/unknown，禁止释放后继续 admission。

### 3.4 `max_parallel` and physical occupancy

按 `(step_key,generation)` 去重合并所有 current/history 原 capability held/isolated 与 active/unknown dispatch、nonterminal admitted step。查询 `max_parallel + 1` sentinel，当前最多 5 条用于超界判断；先验证 workflow inventory 的身份闭合。只有 ready/waiting_node 且无 execution footprint 的 preparation 不消耗 slot。历史 unknown、cancelling、live hold/lease 始终占位；不能仅数 current 或 dispatch 表。精确 replay 必须在 binding/requirements/hold/context 全字段相等后才排除自己。

物理冲突另行全局校验，不能使用现有 `idx_workflow_dag_live_writer(owner,workspace,writer_ref_id)` 充当全局排它。stable resource key 不包含 owner/workspace、catalog revision、任意 slot label 或 boot ID；同一物理 root/namespace 不能通过 alias/re-registration/重启获得第二份 live permit。boot/launcher/profile freshness 是 execution binding 字段，重启不能释放旧 resource occupancy。

### 3.5 Cancel, stop, unknown and restore

| 原持久化边界 | 控制行为 | 可释放条件 |
|---|---|---|
| 已 admitted 的首次 intent，尚无执行开始或 command 入队事实 | 原 writer 关闭 creation，重验无 command/outbox、external send 或绑定；未签发/交付 command 因而无合法 Node 执行。 | 原 no-start proof；child 零结算和 hold/lease release 同事务。 |
| command/outbox 已提交但未证明 Node 未开始 | cancel 原 command，停止新 create；查原 journal/control/proof。 | authenticated never-started proof；queue expiry 自身不够。 |
| Node sandbox 已开始 | original stop request/control、deadline；Node 终止整个资源域及 descendants，提交 exact terminal proof。 | proved exited + no live process/resource + settlement；transport accepted 不够。 |
| sending/bound/Node running 在 crash 后未知 | original coordinator lookup/inspect/reconcile；保留 budget/capability/physical occupancy。 | 后续权威 terminal/no-start proof；manual-only 不能重跑。 |
| terminal report 已在 Node journal，Hub 尚未发布 | journal receipt retry，Hub 校验同一 command 和 artifact publication idempotency。 | 原报告完整提交后正常结算；不得再次 pytest。 |
| backup restore | 原 frozen destination；保存历史 root、hold、lease、unknown、command/proof、source refs。 | 独立 operator/trusted runtime 重新绑定 live physical authority并完成原 reconciliation；restore 不启动执行。 |

原 claim lease 仅控制 coordinator writer。pause/freeze 立即关闭新 admission/create，允许已有 command 的 inspect、receipt、stop 和保守结算。fail-fast 对所有 live admitted sibling 发出原 stop 请求，unknown 保持 unknown；`retry` / `invalidate` 必须在全部受影响 generation 的已开始执行停止/结算闭合后才能推进；无权用新的 generation 删除旧 occupancy。

## 4. File Ownership and Dependency Order

文件路径为 repository-relative 实施清单。`Create` 文件均为未来新增；本计划没有声称这些文件已经存在。多个 task 涉及同一原文件时，只有表中的单一 owner 写入，其他 worker 提交精确 contract、测试/证据，由 owner 集成。

| Owner | 独占写入文件 | 责任 |
|---|---|---|
| Root | Modify `hub/application/workflow_coordinator.py`, `hub/infrastructure/workflow_repository.py`, `hub/infrastructure/workflow_control_repository.py`, `hub/infrastructure/workflow_dag_repository.py`, `hub/infrastructure/workflow_dag_preparation_repository.py`, `hub/infrastructure/workflow_dag_preparation_reader.py`, `hub/domain/workflow_dag_preparation.py`, `hub/composition/native_registration.py`; shared test `tests/test_workflow_coordinator.py`, `tests/test_workflow_dispatch.py`, `tests/test_workflow_repository.py`；权威索引 | 原执行/准备版本路由、fence、dispatch/stop/recovery、最终 integration 和 release gate。 |
| Contract worker | Create `fleet_core/workflow/dag_fixed_test_contract.py`, `fleet_core/workflow/dag_fixed_test_codec.py`, `tests/test_workflow_dag_fixed_test_contract.py`; later `hub/domain/workflow_fixed_test.py`, `tests/test_workflow_dag_fixed_test_context.py` | core 承担 Hub/Node 共享的纯 registration、上下文、qualification 和 wire/proof；Hub admitted/prepared record validator 后置，不能让 core import Hub DTO。 |
| Budget worker | Modify `hub/infrastructure/workflow_budget.py`, `hub/infrastructure/usage_repository.py`; Create `hub/domain/workflow_dag_budget.py`, `tests/test_workflow_dag_budget.py`, `tests/test_workflow_fixed_test_zero_usage.py`; Modify `tests/test_workflow_budget.py` | 原 root/child algorithm、same-connection budget participant、runtime deny、terminal proof projector。 |
| Capability worker | Modify `hub/infrastructure/capability_repository.py`, `hub/domain/capability_routing.py`, `hub/infrastructure/capability_workflow.py`, `hub/infrastructure/capability_dispatch.py`; Create `tests/test_workflow_dag_fixed_test_admission.py` | exact DAG fixed registration/requirements、原选择/hold/binding、command guards、max_parallel/全局冲突 participant。 |
| Node/dispatch worker | Create `hub/infrastructure/workflow_fixed_test_executor.py`, `tests/test_workflow_dag_fixed_test_dispatch.py`; Modify `fleet_core/remote_workflow_test.py`, `tools/platform/workflow_remote_test.py`, `tools/platform/node_runtime.py`, `tools/platform/node_executor.py`, `tools/platform/journal.py` | 原 StepExecutor consumer、versioned command、NodeRuntime wiring、journal/resource identity和 terminal proof。 |
| Delivery worker | Modify `hub/infrastructure/workflow_delivery_repository.py`; Create `hub/infrastructure/workflow_fixed_test_delivery.py`, `tests/test_workflow_dag_fixed_test_delivery.py` | 复用原 delivery authority 的历史 source、artifact/result/evidence publication 和 idempotency。 |
| Isolation worker | Create `fleet_core/workflow/node_sandbox_identity.py`, `tools/platform/workflow_sandbox_qualification.py`, `tests/test_workflow_node_sandbox_identity.py`, `tests/test_workflow_node_sandbox_qualification.py`; Modify `fleet_core/backends/sandbox.py`, `hub/infrastructure/workflow_isolation_registry.py` | 可信 qualification、物理 alias/slot/pin、实机资源/停止证明；通过 Node owner 集成其 runtime 接口。 |
| Schema/backup worker | Create `hub/infrastructure/workflow_fixed_test_schema.py`, `tests/test_workflow_fixed_test_schema.py`, `tests/test_workflow_dag_fixed_test_backup.py`, `tests/test_workflow_dag_fixed_test_migration.py`; Modify `hub/infrastructure/workflow_schema.py`, `hub/infrastructure/workflow_dag_schema.py`, `hub/infrastructure/workflow_routing_schema.py`, `hub/infrastructure/workflow_isolation_schema.py`, `hub/infrastructure/platform_backup.py` | exact marker/declarations、原 whole-pair migration、admitted offline closure/plaintext/keyed/frozen restore。 |
| Root integration tests | Create `tests/test_workflow_dag_fixed_test_control.py`, `tests/test_workflow_dag_fixed_test_integration.py`, `tests/test_workflow_dag_fixed_test_linux.py`; Modify `tests/test_workflow_dag_control.py` | crash/concurrency/fairness/cancel/history/real Node qualification 闭环。 |

并发 slot 有限时 Root 分批激活 worker，不让同一原文件出现两个 writer。worker 可先只读审计和写自有新 tests；shared method/signature 的决定在 Task 1 后由原文件 owner实施。

| Task | 前置条件 | 可并行工作 | 必须交给 Root 的 review artifact |
|---|---|---|---|
| 1 Contract freeze | 当前源码双审计 | Owner 提交接口约束 | exact product/wire/storage/reader/owner 合同；真实 consumer 图。 |
| 2 Context split | 1 | 3 的纯 budget、7 的物理 audit | reader20 不退化 RED、future execution context GREEN。 |
| 3 Budget | 1、2 类型 | 4 的独立 capability audit、7 | 全历史预算/zero proof/late usage RED/GREEN。 |
| 4 Atomic admission | 2、3；1 的 exact fixture DDL | 5 的协议/consumer测试 | 全 footprint rollback/concurrency、max_parallel proof。 |
| 5 Dispatch/Node | 1、2、4、7A 的 qualification/pin contract | 6 delivery | command/binding 原事务、manual-only recovery、Node实际调用。 |
| 6 Historical delivery | 1、2、5 | 7 实机验收、8 控制测试 | 同 token/source/result 的原 ArtifactStore publication。 |
| 7 Physical qualification | 7A 在1后；7B在5、6后 | 7A与2/3/4的纯实现并行 | 独立 Linux evidence；fixture和实机证据分别记录。 |
| 8 Control/recovery | 3、4、5、6、7 | 9 离线 closure | original stop/cancel/reconcile、历史 occupancy/retry proof。 |
| 9 Reader/backup/migration | 1 exact schema；2–8 closure | 10 环境准备 | complete inspector、whole-pair prebackup、restore frozen。 |
| 10 Root release | 1–9 全通过 | 无正向 gate 抢跑 | 实际一次全链 run、crash/control/backup、gate决策与日志。 |

Task 4/5 的 isolated SQLite tests 使用 Task 1 冻结的 exact future DDL fixture；只能测试显式 fixture installation，不在 application init 自动安装。Task 9 之前 production schema/migration 和 execution registration 均保持关闭。所有 checkboxes 留空，直到实际证据达到该步要求。

Task 7 分为同一 owner 的两个连续 review checkpoint：**7A** 完成 stable identity、qualification/pin/proof 合同与本地受控 launcher 验证，可供 Task 4/5 的 fixture 和 runtime 集成；**7B** 在 Task 5/6 真实 consumer 接通后执行独立 Linux confinement、stop/crash 和全链证据。7A 不等于物理执行 release 通过；Task 8/10 的正向 release 验收必须等待 7B，避免把 Task 5 与 Task 7 的接口依赖误写成循环。

## Task 1: Freeze the Fixed Target, Consuming Context and Release Protocol

**Files:** Create contract/codec/test files in Contract worker map；本计划及 shared interface integration 由 Root 负责。

**Interfaces — Consumes:** 原 `WorkflowDagDefinition`、`DagResolvedContract`、`RegisteredDagPreparation`、`SelectionRequirements`、`ExecutionBinding`、`StepExecutor`、原 `PlatformCommand` / receive/result codec。

**Interfaces — Produces:** 第 2 节 proposed contracts 的 exact fields/validation；专用 DAG wire version；fixed-test extension DDL field/FK/index manifest；Root 冻结的具体 execution reader、gate/config 名称和 registered target 清单。不是已有签名。

- [ ] **Step 1: Audit and freeze before shared edits.** Owner 对照原 transaction、Run/capability guard、delivery、NodeRuntime/journal、schema inspector/backup，确认 dedicated external command binding 可被原 consumer 消费。Root 记录 command `run_id=None`、child `None`、new codec branch、原 bound transaction、物理 slot和 no-provider proof 的共同契约。
- [ ] **Step 2: Write RED.** 新 contract test 创建合法固定 schema-2 node registration；拒绝 bool/int aliases、非 canonical bytes、未知字段/版本/adapter/recipe、model/native target、read-only isolation、graph argv/path、错 owner/step/source/receipt/qualification。测试必须调用预期具体 type/parser，不能仅检查 fixture 字符串。
- [ ] **Step 3: Run RED and record exact failure.** 执行 `python3 -m pytest tests/test_workflow_dag_fixed_test_contract.py -q`；在新增模块/接口未实现时应 collection/import failure 或明确 contract rejection。记录实际失败及 traceback，不能填预期通过数。
- [ ] **Step 4: Implement GREEN exact values.** frozen/slotted 类型、bounded canonical encoding、完整 wire identity 和 digest、precise error taxonomy；旧 RemoteTestRequest/Result round-trip不变。验证 ephemeral candidate 与 admitted store receipt 的类型不能互换。
- [ ] **Step 5: Verify and review.** 执行下列命令；新 contract tests 和现有 remote contract tests 应通过。Root 逐字段审查 storage/marker/consumer 后才允许其他 owner 改 shared seam。

```bash
python3 -m pytest tests/test_workflow_dag_fixed_test_contract.py tests/test_remote_workflow_test_contract.py -q
git diff --check
```

## Task 2: Separate Zero-footprint Preparation from Admitted Execution Validation

**Files:** Contract worker Create `tests/test_workflow_dag_fixed_test_context.py`；Root Modify 第 4 节 preparation/coordinator 原文件；Contract worker 修改自有 `hub/domain/workflow_fixed_test.py`。

**Interfaces — Consumes:** 原 `DagPreparedGenerationFacts` / footprint、preparation reader、`DagExecutionFacts` / execution reader、Phase P signed input receipts 和 producer pins。

**Interfaces — Produces:** proposed unadmitted/admitted validators；原 coordinator 的 exact reader/schema-aware preparing context 选择。保留旧 prepared-only API 和全部零 footprint 约束。

- [ ] **Step 1: Write RED for the real incompatibility.** 原 reader20 fixture 准备 sibling A 后，以 exact future fixture admitted A/root，再准备 B；旧 validator 应拒绝该 footprint。新 reader/context 分支应能验证 A 完整执行闭合并仅准备 B；不得宽松修改旧 validator 来让这个测试变绿。
- [ ] **Step 2: Run RED.** `python3 -m pytest tests/test_workflow_dag_fixed_test_context.py -q`；记录缺新 validator/路由或旧 footprint rejection 的实际失败。
- [ ] **Step 3: Implement explicit split.** 原 reader20 路径原样验证零；execution reader 下先验证全部 root/child/dispatch/hold/binding/lease/context/history，再允许无 footprint consumer 的 preparation。admitted resolved/pin不可变；输入授权/材料读取仍在原相应边界。
- [ ] **Step 4: Add closure failures.** 缺 root、有 root无 child、不完整关联、wrong workspace、历史 input 被 current head替换、admitted consumer 重准备、陈旧 generation/claim/revision、extra receipt、1025 inventory均失败；整个 writer rollback。
- [ ] **Step 5: GREEN and Root review.** 执行下列命令；保留 Phase P contract/reader/integration 全部检查。Root 确认没有执行开关被 preparation flag 间接打开。

```bash
python3 -m pytest tests/test_workflow_dag_fixed_test_context.py tests/test_workflow_dag_preparation_contract.py tests/test_workflow_dag_preparation_reader.py tests/test_workflow_dag_preparation_integration.py -q
git diff --check
```

## Task 3: Extend the Original Budget Hook and Prove Fixed-test Zero Usage

**Files:** Budget worker 文件；Root 接入原 admission/observation 的同连接调用。no-provider contract/proof 字段由 Contract worker owner提供，不平行修改。

**Interfaces — Consumes:** 原 reservation/check/usage events、`ledger_usage`、`check_request_budget`、原 terminal observation、fixed-test context/proof、immutable root/step budgets。

**Interfaces — Produces:** pure bounded DAG budget result；原 same-connection root/child check及 projector；exact fixed command provider-deny；no-provider proof settlement，无第二 ledger。

- [ ] **Step 1: Write RED.** 全图 sibling和历史 generation占位超 root、同一步超上限、dirty settled sibling、unknown nullable charge、1024/1025 sentinel、safe integer overflow、root double-charge、partial FK/workspace inventory；fixed terminal 无 proof仍 unknown，有完整 no-provider proof才 settled `(0,0)`。
- [ ] **Step 2: Run RED.** `python3 -m pytest tests/test_workflow_dag_budget.py tests/test_workflow_fixed_test_zero_usage.py -q`；记录原 v1 guard/缺root算法/缺proof projector的真实失败，不改已有 missing usage expectations。
- [ ] **Step 3: Implement bounded pure check and original participant.** 验证整个 inventory再计算；first root和child同事务；精确回放不重复 reserve。runtime provider hook识别 fixed command并拒绝，原普通 owner/model usage规则不变。
- [ ] **Step 4: Implement terminal proof projector.** 仅原 authenticated command result + exact no-provider architecture +物理停止 proof可以零结算；terminal graph全历史闭合才settled root。zero request不写 fake event；unknown/late usage/late proof/重复 proof经原dirty check与revision/event幂等重投影。
- [ ] **Step 5: Race and regression evidence.** 两 writer同时读旧 root后尝试最后额度，只一方成功；晚到 usage在新 admission前active check阻挡；charge回退、overrun、不完整usage不释放hold。existing v1 no-event仍unknown。
- [ ] **Step 6: GREEN and Root review.** 执行下列命令；预算worker交给Root pure input/output例子、原数据库差异和 rollback证据。尚无sandbox proof的fixtures不得冒充terminal零结算的集成证据。

```bash
python3 -m pytest tests/test_workflow_dag_budget.py tests/test_workflow_fixed_test_zero_usage.py tests/test_workflow_budget.py tests/test_platform_usage.py tests/test_platform_usage_summary.py -q
git diff --check
```

## Task 4: Commit Fixed-test DAG Admission Atomically in the Original Writer

**Files:** Capability worker 文件；Root独占 `workflow_repository.py` admission/fence/version分支；Create `tests/test_workflow_dag_fixed_test_admission.py`。

**Interfaces — Consumes:** Task 1注册、Task 2 unadmitted context、Task 3预算participant、原 `_select` / requirements / receipt authority、Task 7资格合同、原claim/revision/savepoint。

**Interfaces — Produces:** 原同连接 schema-2 admission，返回原 dispatch identity和exact admitted context；原表 root/child/hold/binding/edge/lease/context原子提交。API最终签名由Root冻结，不以旧 v1 `admit_step`取消guard实现。

- [ ] **Step 1: RED the consumed repository operation.** 通过原coordinator注册的固定测试路径准备合法source并完成signed receive，调用真实same-writer admission；断言正向提交完整关联，且没有 Run/messages/provider usage/Node执行。未实现时原v1 guard或缺专用方法必须失败。
- [ ] **Step 2: Run RED.** `python3 -m pytest tests/test_workflow_dag_fixed_test_admission.py -q`；保存实际失败后再实现。
- [ ] **Step 3: Reuse original selection and fence.** 按第3.1节顺序writer内重读；精确requirements来自trusted fixed registration；变更credential/offer/boot/policy/workspace、receipt、producer pin或qualification均拒绝。catalog引用和能力风险不能升级为sandbox资格。
- [ ] **Step 4: Atomic commit and replay.** 写原dispatch、budget、hold/binding、edges、logical lease及extension association，再state/revision/event/queue；exact replay返回原token，任一变更conflict。每个写点注入异常，检查root和所有footprint为原值；外部connection caller rollback能撤回全部写入。
- [ ] **Step 5: Capacity/concurrency closure.** 测ready无占位、同代dedupe、历史unknown/cancelling占位、跨owner/workspace同Node held和memory/disk、same physical alias、max_parallel 1/4以及sentinel。两个真实SQLite writer抢最后slot只能一方提交。
- [ ] **Step 6: GREEN and review the original writer diff.** 命令如下；Root审查所有shared写法和v1 guard顺序。gate仍关闭，不能以这个成功测试宣称支持DAG执行。

```bash
python3 -m pytest tests/test_workflow_dag_fixed_test_admission.py tests/test_capability_router.py tests/test_workflow_capability_inputs.py tests/test_workflow_repository.py -q
git diff --check
```

## Task 5: Connect Original Dispatch to the Actual Node Command Consumer

**Files:** Node/dispatch worker文件；Capability owner接入 `capability_dispatch.py` exact context分支；Root接入原dispatch/bind以及coordinator dispatcher registration。

**Interfaces — Consumes:** **现有** `StepExecutor` / `WorkflowDispatchService`，Task4 admitted context，原 `CommandRepository.enqueue` external connection、原 Commands delivery/auth/timing，原 NodeRuntime/NodeClient/NodeJournal/NodeToolExecutor。

**Interfaces — Produces:** proposed `DagFixedTestStepExecutor`；command/context/binding原子关联；版本化DAG Node执行分支及terminal/resource proof。不会创建空Run或新的remote scheduler。

- [ ] **Step 1: Write RED through the actual service.** 原WorkflowDispatchService调用新executor；合法admission创建唯一signed command/outbox/binding，经真实NodeClient first-claim调用NodeRemoteTestExecutor并固定runner。测试必须计数真实调用，不能只stub返回ExecutionBinding。
- [ ] **Step 2: Run RED.** `python3 -m pytest tests/test_workflow_dag_fixed_test_dispatch.py -q`；期望缺新consumer/现有Run guard拒绝，记录真实失败。
- [ ] **Step 3: Same-platform command transaction.** executor持有原writer重验sending/current/context/open，在同一未提交事务绑定原dispatch，再original enqueue同connection prepare/sign/guard，最后commit。Node并发poll在commit前不得看到command；原service持有旧record revision的后续bind按2.3节exact-replay规则幂等确认。binding后enqueue/sign/guard/event异常回滚command/outbox/binding/context linkage；陈旧claim和不同binding不能走幂等返回。
- [ ] **Step 4: Implement exact capability and Node guards.** 专用DAG context按token查original历史binding/source/pins和资格；新wire有step/source/slot identity，run_id=None；旧Run context仍查Run/config/message/lease。Node verify signature、credential/config/boot、manual-only、bounded expiry、received bytes及physical pin后才能首次执行。
- [ ] **Step 5: Recovery truthfulness.** fresh intent可create；recovered sending缺command必须unknown/manual-only禁止再create；bound或terminal直接lookup/inspect。重复poll/terminalreceipt、丢Hub receipt、journal running重启、late finish不得重跑或把unknown覆写成功。executor capabilities的idempotent/lookup/cancel按实证声明，不能靠布尔值让service重试测试。
- [ ] **Step 6: Preserve creation closure.** cancel/pause/frozen/expired在第二writer关闭creation；已有commandinspect/stop继续。definite rejection仅在original durable no-start evidence下释放；enqueue后任何异常都保留unknown/occupancy。
- [ ] **Step 7: GREEN with original compatibility.** 命令如下。fixture launcher结果只标记Hub/Node plumbing；Task7 physical tests另列。

```bash
python3 -m pytest tests/test_workflow_dag_fixed_test_dispatch.py tests/test_workflow_dispatch.py tests/test_remote_workflow_test_execution.py tests/test_remote_workflow_test_node.py tests/test_capability_dispatch.py tests/test_platform_command_reconciliation.py -q
git diff --check
```

## Task 6: Consume Pinned Historical Source and Publish the Original Result

**Files:** Delivery worker文件；Root原observation/evidence writer集成；Contract owner维护结果合同，Node owner产出原command result。

**Interfaces — Consumes:** 原ArtifactStore、publication/preparation历史pin、source bundle/subject、原receive grant/receipt、admittedcommand/Node result、原delivery/evidence/output repository。

**Interfaces — Produces:** proposed fixed-test delivery上下文和generation-pinned publication路径；原report/JUnit/environment artifacts、evidence、operation receipt和observation。旧DeliveryRunLease/v1入口不变。

- [ ] **Step 1: Write RED for the hardcoded current-head gap.** producer generation1已发布并被consumer冻结，producer current推进后consumer仍读取generation1；任意合法consumer step key/source alias来自注册。旧`develop is_current=1`或`test/source`假设不能成为新authority。
- [ ] **Step 2: Run RED.** `python3 -m pytest tests/test_workflow_dag_fixed_test_delivery.py -q`；记录缺新historical路径或旧Run lease拒绝。
- [ ] **Step 3: Resolve exact original source context.** writer外只按admitted历史publication/bundle refs通过原ArtifactStore验证metadata/bytes；writer内重验consumer/token/generation和frozenpins。原授权scope、manifest、size/hash、signedreceive receipt一一匹配，publication envelope不能冒充source bundle。
- [ ] **Step 4: Validate complete result before publication.** 使用原fixedcodec/validator检查recipe argv、source revision/subject、node executor/environment、report hash、JUnit和boundedwhole-envelope；错owner/command/boot/slot/receipt、截断、schema变更、无report均拒绝。bad test verdict发布失败evidence，不构造成功external_outputs。
- [ ] **Step 5: Publish with original idempotency.** report/artifact I/O在writer外，metadata/output/evidence/operation receipt/observation同原writer闭合。publication完成后crash重启只查原receipt，重复same bytes幂等；同token不同result冲突。publisher故障不丢terminalNode结果，不 rerun。
- [ ] **Step 6: GREEN and authority review.** 命令如下；Root核查历史retention、artifact snapshot barrier、失败证据和后继投影，不把transport success当validation success。

```bash
python3 -m pytest tests/test_workflow_dag_fixed_test_delivery.py tests/test_workflow_dag_prior_code_integration.py tests/test_workflow_dag_code_publications.py tests/test_workflow_dag_projection.py tests/test_workflow_coding_delivery.py tests/test_workflow_test_execution.py -q
git diff --check
```

## Task 7: Qualify the Physical Linux Node Sandbox and Its Durable Resource Identity

**Files:** Isolation worker文件；Node owner将qualification/pin/proof接口接入runtime/journal/test executor；Schema owner在原fixedresources extension保存offline可验证关联。

**Interfaces — Consumes:** 管理员配置launcher、可信Node host/namespace/slot、原capability offer/boot、原SandboxBackend/process cancellation、originalcommand/journal identity；现有directory registry仅作已审计基线。

**Interfaces — Produces:** proposed Node sandbox identity/qualification verifier、live pin和terminalresource proof；原capability/physicalhold关联。当前directory-only binding不得被隐式拓宽为remote支持。

- [ ] **Step 1: Audit and declare exact physical strategy.** 使用管理员配置的独立slot root和isolating launcher；在Node启动/qualification阶段获取真实host/namespace及已打开root/slot authority。execution在同一authority下创建每dispatch private checkout/home/tmp/JUnit，环境只给固定runtime依赖。graph不能控制路径、launcher、mount、network、resource limits。
- [ ] **Step 2: RED the identity and pin boundary.** 同物理root不同owner/workspace/ref revision/alias/boot仍冲突；root rename/symlink/mount replacement、namespace change、不完整lineage、sharedwritableGit元数据、不可比较资源均拒绝。仅存在launcher、Path.resolve或一次stat不能通过资格。
- [ ] **Step 3: Run RED.** `python3 -m pytest tests/test_workflow_node_sandbox_identity.py tests/test_workflow_node_sandbox_qualification.py -q`；记录精确失败。非Linux环境的实机项只能explicit skip并写原因，不能用skip结果打开gate。
- [ ] **Step 4: Implement physically enforced write boundary.** launcher/profile必须隔离host/sibling/credential、限制network、固定可写tree、CPU/memory/disk/process budgets和子进程域；全局stable resourcekey闭合，Nodefirst-claim且pin成功后运行。profile/config/boot变化关闭新create并保留旧resourceunknown。
- [ ] **Step 5: Execute adversarial tests on an independent Linux Node.** 使用受控source包含写host/sibling/parent、symlink/hardlink、读取host secret、network连接、fork descendants、耗CPU/memory/disk、逃离processgroup、写共享Git元数据的用例。记录每项blocked/limited/confirmed stopped和host/sibling的前后artifacthash；不对用户生产数据做试验。
- [ ] **Step 6: Prove bounded stop and crash recovery.** activepytest及descendants都在exactslot资源域；cancel/timeout终止整个域，proof绑定command/context/boot/slot和originaljournal。controller/Nodecrash或失联不能凭expiry释放；recoveredproof查同域不重跑。terminalproof须能离线验scope/hash，liveproof须重新核对真实环境。
- [ ] **Step 7: GREEN and qualification record.** 下列本地命令验证pure/plumbing；独立Linux test命令由Task10新增fixture固定。Root记录实际Linuxkernel/launcher/profile/runtimehash、资源阈值、启动/取消/crash输出和证据refs；无可用独立Node时本task保持未完成、execution gate关闭。

```bash
python3 -m pytest tests/test_workflow_node_sandbox_identity.py tests/test_workflow_node_sandbox_qualification.py tests/test_workflow_sandbox.py tests/test_sandbox_process_budget.py tests/test_workflow_isolation_registry.py -q
git diff --check
```

## Task 8: Extend Original Stop, Cancel, Reconciliation and Generation Control

**Files:** Root原Workflow/coordinator/control路径；Create `tests/test_workflow_dag_fixed_test_control.py`；Modify `tests/test_workflow_dag_control.py`。其他owner通过其独占文件实现必要participant。

**Interfaces — Consumes:** 原stop request/deadline、originalCommandscontrol、DagFixedTestStepExecutor lookup/inspect/request_cancel、qualifiedterminalproof、budget/projector、D2egenerationhistory。

**Interfaces — Produces:** 原schema-awarecontrol/stop/reconciliation、全图livegeneration处理、provenrelease及DAGprojection。无平行cancel队列/租约权威。

- [ ] **Step 1: RED every persisted boundary.** Task3.5各阶段cancel/pause/freeze/fail-fast；sibling running/unknown/history含livehold；过期claim不能写，新的claim可inspect/stop同token；原v1-onlystop/reconcile必须先失败。
- [ ] **Step 2: Run RED.** `python3 -m pytest tests/test_workflow_dag_fixed_test_control.py -q`；记录真实guard/缺controlconsumer失败。
- [ ] **Step 3: Route the original control path by exact schema/context.** 原ensure_stop/apply_stop_observation/reconciliation回到同代admittedcontext和physicalslot；pause/freeze拒绝newcreation却保留receipt/stop。多live节点按原actionbudget和fairness有界处理，不仅处理一个线性active step。
- [ ] **Step 4: Release only original proof.** pristine未started释放与stoppedterminal释放分别验证；command已提交后仅收到拒绝/leaseexpiry不释放。release capability、logical/physicallease、child/root和revision/event原事务；每写点failureinjection全rollback。
- [ ] **Step 5: Close retry/invalidate history.** affecteddescendants旧generation的live/unknownoccupancy必须保留且先控制；无法证明停止不生新正向执行。historyoutput/edge/proof不可重绑current，lateoldreceipt不发布到新generation。幂等controloperation和generationreceipts不重复占预算/slot。
- [ ] **Step 6: GREEN with original stop/control suites.** 执行下列命令；Root独立reviewwriter、unknown及恢复，无沙盒停止proof的测试不能缩小保守占位。

```bash
python3 -m pytest tests/test_workflow_dag_fixed_test_control.py tests/test_workflow_dag_control.py tests/test_workflow_stop_confirmation.py tests/test_workflow_coordinator.py tests/test_platform_command_reconciliation.py -q
git diff --check
```

## Task 9: Add the Exact Execution Reader, Whole-pair Migration and Backup Closure

**Files:** Schema/backupworker文件；Root协调reader/coordinator版本分支；contractowner提供offline上下文/proof validator。

**Interfaces — Consumes:** Task1冻结reader/declarations，Task2prepared/execution分支，Task3–8原root/child/dispatch/capability/lease/command/receipt/publication/proof/history；原artifact snapshotbarrier/platformbackup。

**Interfaces — Produces:** explicit/default-offexecutionmigration、completeoptionalinspector、offlineadmittedclosure、plaintext/keyedbackup及frozenrestore。不会自动修复旧库或让restore激活executor。

- [ ] **Step 1: RED a complete admitted store.** 合法futurefixture有root、child、dispatch、hold/binding、logical/physicallease、fixedcontext、command/outbox/receipt、historyinputs/evidence/artifacts；当前reader20 `_validate_prepared_workflows`必须拒绝。新executioninspector/backup分支缺失时新test失败；原reader20继续拒绝同fixture。
- [ ] **Step 2: Run RED.** `python3 -m pytest tests/test_workflow_fixed_test_schema.py tests/test_workflow_dag_fixed_test_backup.py tests/test_workflow_dag_fixed_test_migration.py -q`；保存真实unsupportedreader/preparationfootprint失败。
- [ ] **Step 3: Implement exact complete inspection.** 同步所有optionalinspector和原minimumreader，拒绝partialinstall/未知columns/index/triggers、TEMPshadow/FKoff、badtypes/digests/association。offlineclosure验证全部scope/generation/definition/resolved/source/pins、root/child/proof/settlement、physicallease、command/args/signature/result、originalartifacts和operationreceipts；保留unknown为unknown。
- [ ] **Step 4: Migrate in the original whole-pair protocol.** artifactbarrier → 原writer → inspectsource → 原DB+artifactprebackup及验证 → 安装exactextension/index/marker → fullinspect → commit。每DDL/marker/prebackup/inspect点注入失败，库与artifactpair保持可恢复原版；不自动拓宽D2a声明、丢未知schema或探测remote资源。
- [ ] **Step 5: Plaintext/keyed backup and frozen restore.** 两种backupround-trip完整保留reserved/unknown/settled历史、retainedsource/report、livehold/proof，restore默认frozen。损坏context/FK/hash、缺artifact、partialroot、fakezeroproof、wrongworkspace、dirtysettledchild均拒绝整个destination。restore不要求旧路径在新机器存在，也不重新解释qualification为当前授权。
- [ ] **Step 6: GREEN and compatibility review.** 执行下列命令；Root审查reader20保持旧prepared-only语义、v1snapshot恢复和migration无自动执行。记录actualreader/declarationhash/prebackup恢复验证日志。

```bash
python3 -m pytest tests/test_workflow_fixed_test_schema.py tests/test_workflow_dag_fixed_test_backup.py tests/test_workflow_dag_fixed_test_migration.py tests/test_workflow_dag_preparation_backup.py tests/test_workflow_dag_preparation_migration.py tests/test_platform_backup.py tests/test_platform_backup_encrypted.py -q
git diff --check
```

## Task 10: Root Integration, Independent Linux Evidence and Release Decision

**Files:** RootCreate `tests/test_workflow_dag_fixed_test_integration.py`, `tests/test_workflow_dag_fixed_test_linux.py`；Root修改原composition/coordinator及权威文档的真实验证记录。各owner修复自有文件后Root重跑受影响闭环。

**Interfaces — Consumes:** Tasks1–9全部真实consumer、originalstore、registeredqualifiedNode、migration/backup/gates；原coordinatorfairness/actionbudget。

**Interfaces — Produces:** 可review的完整fixed-testexecutionrelease；明确supportedtargets、requiredreader、fixedrecipe/profile和default-offgate、failed/unknown/control/restore运维步骤及实际证据。

- [ ] **Step 1: Confirm RED before wiring.** 新integrationtest从原registeredcoordinator开始，经真实SQLite/签名command/NodeClient/fixedrunner/artifactresult达到terminalgraph。integration未接入时必须失败，不能直接调用admissionhelper后把stub状态记作成功。
- [ ] **Step 2: Wire one original composition.** 原claim/queue/coordinatorfacts/actionbudget版本分支，fixedregistration、same-writeradmission、originaldispatcher、delivery、stop/usageprojector、exactreader启用检查共同接入。gate缺失或false、unknownreader、unqualifiedNode都在正向副作用前拒绝；v1route在limit/fairness前保留。
- [ ] **Step 3: Run isolated end-to-end GREEN.** 单node、两个independentreadytests、历史producerpin、测试失败、input未到、policy/offer/boot变化、root/max_parallel、pause/freeze/cancel/fail-fast、retry/invalidate。断言唯一command、真实pytest调用次数、完整evidence/output/proof、child/rootsettlement及无providerRun/messages/events。
- [ ] **Step 4: Crash and concurrency matrix.** admission每写点、sending前后、enqueue/bindcommit、Nodejournalstart、sandboxmaterialize/test、journalterminal、receipt丢失、artifactpublish前后、observation/settlement/release中间、backuprestore。逐项验证不重复pytest、不丢history、不释放unknown、无unbound可执行command、lateproof不污染current。并发两个coordinator/Nodeworker/usagewriter覆盖slot/budget/proof竞态。
- [ ] **Step 5: Independent Linux qualification.** 新 `tests/test_workflow_dag_fixed_test_linux.py` 建立显式opt-in fixture；配置通过privatefile或boundedstdin交给已授权独立Node，日志只输出hash/环境事实不输出凭据。它实际经过原Hub/Commands/NodeRuntime/sandbox完成成功、failedtest、cancel和lostreceipt恢复；逐项覆盖Task7攻击/资源/stop。macOS或Linux未配置时explicitskip仅表示未验收。
- [ ] **Step 6: Run the bounded final matrix.** 执行下列focused命令和原项目规定检查；通过后不重复全量检查，只有新增diff/failure/未决风险才扩大范围。记录exactcommands/counts/duration/logrefs、实际Linux检查和skip原因；未执行的检查保持明确未验收。

```bash
python3 -m pytest tests/test_workflow_dag_fixed_test_contract.py tests/test_workflow_dag_fixed_test_context.py tests/test_workflow_dag_budget.py tests/test_workflow_fixed_test_zero_usage.py tests/test_workflow_dag_fixed_test_admission.py tests/test_workflow_dag_fixed_test_dispatch.py tests/test_workflow_dag_fixed_test_delivery.py tests/test_workflow_node_sandbox_identity.py tests/test_workflow_node_sandbox_qualification.py tests/test_workflow_dag_fixed_test_control.py tests/test_workflow_fixed_test_schema.py tests/test_workflow_dag_fixed_test_backup.py tests/test_workflow_dag_fixed_test_migration.py tests/test_workflow_dag_fixed_test_integration.py -q
python3 -m pytest tests/test_workflow_dag_fixed_test_linux.py -q -rs
python3 -m pytest tests/test_workflow_coordinator.py tests/test_workflow_repository.py tests/test_workflow_dispatch.py tests/test_workflow_budget.py tests/test_workflow_stop_confirmation.py tests/test_workflow_dag_preparation_integration.py tests/test_workflow_dag_control.py tests/test_remote_workflow_test_execution.py tests/test_capability_dispatch.py tests/test_platform_backup.py tests/test_platform_backup_encrypted.py -q
git diff --check
```

- [ ] **Step 7: Inspect and document the release.** Rootreviewfinaldiff、所有API真实caller、newtables完整consumer、fault/unknown/physicalproof、UTF-8/noBOM、链接/authorityindexes。deploymentrunbook写清：先inspect/prebackup/migrate、注册qualifiedNode、显式gate、运行fixedsmoke；关闭gate保留inspect/stop/reconcile；保留prebackup及新reader读取当前store，不能把有executionfootprint的库直接交给reader20。
- [ ] **Step 8: Make the supported-scope decision from evidence.** 只有1–9全部review通过、Task10真实独立Linux闭环及physicalstop完成、备份恢复验证通过时，Root才将指定qualifiedtarget标为支持，并按已有授权启用选定环境gate。缺任何一项就保持default-off并记录具体未通过项；不能发布admission-only、无consumer intent或plumbing-only沙盒支持。

## Execution Checkpoint — 2026-12-04 (fresh recheck)

Current implementation branch is `codex/tarobird-deep-development`; the protected primary worktree remains on `main`. Root rechecked the active RED probes in this worktree:

| Probe | Fresh result | What it establishes |
|---|---|---|
| `tests/test_workflow_dag_fixed_test_dispatch.py` | 1 failed after Node first claim with `dag_fixed_test_execution_unavailable`; `FixedTestRunner` was not reached. | The signed schema-2 Node envelope and original journal path still have no positive fixed-test consumer. |
| `tests/test_workflow_dag_fixed_test_integration.py` | 1 failed; the original coordinator path reached `ready` with zero fixed-test dispatches, commands, runner calls, reports, receipts, or settlement. | The registered coordinator has no complete schema-2 admission-to-terminal execution wiring. |
| `tests/test_workflow_dag_fixed_test_delivery.py` + `tests/test_workflow_fixed_test_delivery_authority.py` | **15 passed**. The legacy v1 path still characterizes schema-2 as `workflow_schema_unsupported`; the dedicated authority path passes its fail-closed and replay/rollback checks. | The v1 behavior remains closed; the dedicated schema-2 delivery seam now rechecks reader-21 context, command/receipt provenance, historical source pins and ArtifactStore facts, but publication and execution gates remain closed. |
| `tests/test_workflow_fixed_test_schema.py` + execution/aggregate review | 180 passed. | Candidate leaf schema inspection and aggregate observation remain read-only; they do not install DDL, advance the reader marker, authenticate terminal execution, settle usage, or grant execution. |
| `tests/test_workflow_dag_fixed_test_context.py` + preparation contract/execution facts | 519 passed. | A pure structural history/candidate seam preserves the existing prepared-only validator. Caller-provided authority-link values are not authenticated database, receipt, hold, lease, or source evidence, and cannot be used by a writer. |
| `tests/test_workflow_fixed_test_settlement.py` | 15 passed; combined with `tests/test_fixed_test_terminal_proof.py`, `tests/test_v1_fixed_test_zero_usage.py`, and `tests/test_workflow_fixed_test_usage.py`: 230 passed. | A pure observation requires caller-supplied complete receipt/report/resource and provider-zero facts, returns `execution_authorized=False`, and performs no persistence or projection. This does not prove zero settlement; original projector remains v1-only and incomplete DAG usage remains unresolved. |
| `tests/test_workflow_fixed_test_admission_review.py` + atomic/candidate slices | 84 passed; admission review + atomic subset `60 passed in 47.31s`. | Same-writer first admission is covered as a candidate-only occupancy participant. Trusted input alias/suffix binding, global occupancy audits, rollback and no-external-effects are green; no Command, Run, Node execution or provider settlement is created. |
| `tests/test_workflow_fixed_test_settlement_authority.py` | 1 failed with `dag_fixed_test_settlement_unavailable`. | Genuine RED for the future original Command/NodeJournal/ArtifactStore/reader-21 settlement projector. Complete caller-supplied proof/evidence is deliberately insufficient and does not become zero usage. |
| `tests/test_workflow_fixed_test_dispatch_review.py` | 2 failed with `dag_fixed_test_execution_unavailable`. | Valid schema-2 command and recovered `manual_only` path do not reach or rerun `FixedTestRunner`; the dedicated Node/Command consumer is still unavailable. |
| `tests/test_workflow_fixed_test_delivery_authority.py` | **15 passed** with the dedicated delivery matrix. | Reader-21 context, signed Command, authenticated NodeJournal provenance, historical source pins, ArtifactStore barrier, prepared publication, replay and rollback are covered; production publication and settlement remain gated. |
| `tests/test_workflow_fixed_test_reader21_backup_authority.py` | Characterization passes inside `256 passed` backup/schema matrix. | Leaf inspection remains distinct from parent reader-21 support, migration and whole-pair backup/restore; parent marker 21 continues to fail closed. |
| `tests/test_workflow_fixed_test_control_authority.py` | 7 passed, 1 failed with `dag_fixed_test_control_unavailable`. | Strict control request and unknown-retention boundaries are green; authenticated no-start/physical-stop release remains a genuine RED until original Command/NodeJournal authority is wired. |
| Combined non-RED slice matrix | Root fresh selections: candidate/admission/review `84 passed`; schema/aggregate observer `180 passed`; budget/provider-deny/pure settlement `279 passed`. | These selections overlap and must not be added. They exclude the intentionally failing dispatch, integration, delivery and settlement-authority RED probes. |
| `tests/test_workflow_dag_fixed_test_admission.py` | 1 passed against the existing real prepared coordinator/source receipt path. | Existing `CapabilityRepository.admit` still refuses the schema-2 claim with `workflow_schema_unsupported` and leaves execution footprint, revision, event sequence, and step state unchanged. This is a fail-closed characterization, not the dedicated admission API or positive Task 4 completion. |

The schema inspector, structural preparation seam, first-admission participant, receipt provenance, dedicated delivery reader, pure settlement observation, settlement contract and RED probes are checkpointed on this feature branch; release work remains in progress. No global workflow reader marker, migration, coordinator gate, or production execution permission has changed. These focused tests are slice-level evidence, not release acceptance. The current host is macOS; no independent Linux qualification or physical stop evidence was run in this checkpoint. Delivery now has a read-only same-writer authority seam, while the settlement placeholder still has no original Command/NodeJournal/ArtifactStore/reader-21 Usage projector consumer.

## Release Acceptance and Current Plan Verification

完成标准是原coordinator在显式executionreader/qualifiedtarget下把真实schema-2fixedtest送到独立LinuxNode，固定pytest运行一次，原authenticatedreceipt与retainedsource闭合，原ArtifactStore发布完整报告，originalwriter生成正确DAGevidence/projection、零用量terminalproof及hold/lease/root结算；cancel/crash/lateproof/backuprestore保持保守occupancy和manual-only不重跑。模型/nativeproducer、任意工具、未qualifiedwriter和跨执行环境的自动resume不在本release支持范围。

本文件自身只交付未来任务、接口和验收合同。所有implementationcheckboxes保持未完成；不以写好计划、已有preparationready、v1修复通过或历史pytest数量宣称执行release完成。本文作者只验证文档编码、Markdownfences、链接、占位内容和diffwhitespace；真实implementation/Node/backup证据由上述owner在执行后补充到Root维护的验收记录。
