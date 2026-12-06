# DAG Execution Facts Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking. Root reviews the new APIs and fresh failure evidence before any shared integration.

**Goal:** 从原 Workflow 同一个 SQLite 事务读取完整、有界、不可变的 schema-2 执行事实，显式转换为既有 D3a 投影与 producer-pin 解析器的精确输入。

**Architecture:** 新 reader 包装原 `WorkflowRepository`，共享其数据库及自有只读事务；接受外部连接时只使用该连接。新纯适配器校验完整事实后构造精确 `WorkflowSnapshot` / `DagCurrentStep` / `DagCurrentOutput`，调用原 D3a。Code publication envelope 只能由原 ArtifactStore 在 writer 外按已存引用预读；它与代码 source bundle 是不同身份。

**Tech Stack:** Python 3.10+、标准库 sqlite3 / dataclasses / hashlib、既有 Workflow 合同与 ArtifactStore、pytest。无新依赖。

## Global Constraints

- 权威规格：[Agent 工作台入口](../../development/agent-workbench/README.md)、[DAG 总计划](2026-12-02-workflow-dag.md)，本文件仅细化 D2d1。Root 负责将本计划反向挂入共享索引；本切片不修改这些现有文件。
- 只创建下列新文件；不修改现有 v1、D2a、D2b、D3a、装配、迁移、HTTP、UI、coordinator 或 frozen O 文件。
- 不写 ready、dispatch、outbox、edges、budget/capability/workspace reservation、acceptance、inbox、lease、ledger 或 operation receipt；不执行 admission。
- 不新增数据库、store、调度器、事件日志或预算权威。读出的事实与 `AuthorizedInputs` 均不能替代原 publication、input receipt、capability、policy、isolation 或同事务 admission。
- 一次成功读取必须完整；任何上限、未知版本/枚举、错误 association、重复 identity、非精确标量类型均 fail closed，不截断、不补零、不补 v1 缺省事实。
- 最多 32 current steps、每步 16 outputs / 32 evidence、全图 512 outputs / 1024 evidence、32 current dispatches、1024 包含历史的 budget reservations；每个集合查询使用 `limit + 1` sentinel。
- 预算读取覆盖整个 workflow 的所有 reservation 历史；超过 1024 即拒绝整份快照。成功时 current reservations 因包含在全集中而不会被历史挤出。历史 unknown 保持 unknown，nullable charge 保持 None。缺 root reservation 保持 None。
- 单个 code envelope 最多 65536 B，总预读原文最多 1048576 B；仅按事实中保存的 exact immutable publication ref 读取，不读取 source archive 内容、不解压、不运行验证器。
- 外部 connection 必须为原 db_path 的 main、已在事务中、foreign_keys=1；只 SELECT/只读 PRAGMA，不 BEGIN/SAVEPOINT/commit/rollback，不更改 connection 属性。所有新建 cursor 由 reader 在 finally 关闭，包括原 schema inspector 经 reader facade 创建的 cursor。
- UTF-8 without BOM。仅本地隔离测试；不声称生产部署、真实引擎验证或 DAG 可执行。

## File Map and Exact APIs

| 新文件 | 单一责任 |
|---|---|
| `hub/domain/workflow_dag_execution_facts.py` | 冻结事实类型、精确类型/身份/集合闭合、转换为原 `WorkflowSnapshot`、调用原纯投影 |
| `hub/infrastructure/workflow_dag_execution_reader.py` | 原 repository 的只读同连接元数据查询、完整 schema inspector、原始 SQLite 标量校验、current/history association 闭合 |
| `hub/infrastructure/workflow_dag_code_publications.py` | writer 外原 ArtifactStore 精确预读、有界 typed material、复用原 `_source` parser 并统一新边界异常 |
| `hub/infrastructure/workflow_dag_execution_adapter.py` | 无 IO，校验 typed material / scope / hash / spec，构造 D3a 原输入并返回原 `DagResolvedContract` |
| `tests/test_workflow_dag_execution_facts.py` | 纯事实与投影、篡改/缺失/重复/标量/闭合失败 |
| `tests/test_workflow_dag_execution_reader.py` | 原迁移库读取、同连接可见性、只读/游标寿命、所有 bounded 查询及 schema/association 失败 |
| `tests/test_workflow_dag_code_publications.py` | 原 ArtifactStore envelope/bundle 身份、有界读取、parser 异常和 scope 篡改 |
| `tests/test_workflow_dag_execution_adapter.py` | 真正的 D3a bridge、artifact / code pins、陈旧 generation/材料与任意对象拒绝 |

核心接口固定如下；类型定义及构造字段由 Task 1 的新模块导出，不改变原类型：

```python
class WorkflowDagExecutionReader:
    def __init__(self, repository: WorkflowRepository) -> None: ...
    def read(self, owner_id: str, workflow_id: str, *,
             connection: sqlite3.Connection | None = None) -> DagExecutionFacts: ...

def to_projection_snapshot(facts: DagExecutionFacts) -> WorkflowSnapshot: ...
def project_execution_facts(facts: DagExecutionFacts) -> WorkflowDagProjection: ...

def prepare_code_publications(
    facts: DagExecutionFacts, artifacts: ArtifactStore,
) -> tuple[DagCodePublicationMaterial, ...]: ...

def resolve_execution_contract(
    facts: DagExecutionFacts, authorized_inputs: AuthorizedInputs, *,
    code_publications: tuple[DagCodePublicationMaterial, ...] = (),
) -> DagResolvedContract: ...
```

### Facts Model

`DagExecutionScope` 保存 `owner_id, workspace_id, workflow_id, definition_digest, workflow_revision`。`DagExecutionFacts` 保存 `scope, workflow: WorkflowRecord, definition: WorkflowDagDefinition, steps: tuple[WorkflowStepRecord, ...], evidence_headers, outputs, dispatches, root_budget, step_budgets, event_sequence, admission_mode`。Tuple 顺序遵循 definition 的规范拓扑顺序，关联集合使用 `(step_key, generation, output_key/evidence_key)` 稳定排序。

- `DagEvidenceFact(step_key, generation, evidence: ValidationEvidence, source, report: ArtifactReference, content_digest)`：保留原 report identity 和 content digest。原 current evidence 必须闭合到当前 subject 和精确 validator revision；错误 current evidence 拒绝整份快照，不把 stale proof 计为通过。
- `DagArtifactOutputFact(step_key, generation, output_key, state, artifact)`：只适用于声明 `artifact/structured`；artifact max_bytes 与 structured 既有有界结果限制分别检查。结构化 JSON 的内容验证不由本元数据切片伪造。
- `DagCodePublicationOutputFact(step_key, generation, output_key, state, publication_artifact)`：只保存 envelope 的原 artifact triple，绝不把该 triple 转为 `CodeRevisionReference`。
- `DagDispatchFact(step_key, generation, token, payload_hash, stage, target_key, binding: ExecutionBinding | None)`：token 必须为原 `dispatch_token`，payload 必须为当前 resolved_digest，target 必须匹配 step；binding scope/digest/target 必须匹配，同代重复拒绝。
- `DagRootBudgetFact(max_tokens, max_requests, charged_tokens, charged_requests, settlement)`：缺失用 None 表达，存在时 limits 必须等于 definition 的 root budget，保留实际 charge，不能合成可用额度。
- `DagStepBudgetFact(step_key, generation, is_current, reserved_tokens, reserved_requests, settlement, charged_tokens, charged_requests, child_request_id)`：保留所有历史 reservation 及其确切 current 标记，历史 generation 不得超过当前 generation / max_generations，unknown 不释放，不把 None charge 转成 0。
- `DagCodePublicationMaterial(scope, step_key, generation, output_key, publication_artifact, raw: bytes, source_bundle: ArtifactReference)`：只表达预读材料；不是 publication 授权、输入授权或 source archive 验证证明。

### Read Transaction Contract

没有外部连接时只调用一次原 `repository.transaction(write=False)`。传入连接时验证 main 的 resolved path、事务状态与 FK，然后在该连接内执行完整 schema inspector 和全部事实查询。使用只暴露只读 execute 的 facade 让原 inspector 也走自有 cursor，最终关闭所有 cursor；保持原 row_factory、isolation_level、total_changes 与事务寿命。每个自有 cursor 可用自己的 sqlite3.Row factory，不改变连接属性。

读取 run 的原始 INTEGER flags 必须精确为 0/1 再转 bool；schema discriminator 必须精确为 2；definition 原文、canonical bytes、digest 和 parsed exact type 必须一致。不得使用 `_run` 的 bool coercion 来替代数据验证。

Current step 查询保留 `position, resolved_snapshot, subject_digest, target_key, contract_snapshot, deadlines`。Evidence/output/dispatch 查询保留原 owner/workspace/workflow/step/generation scope，不能因为 JOIN 使用全部 scope 而悄悄丢掉错误 workspace row；用 step identity 关联后显式比较 workspace。未知 step、孤儿 association、同代重复都拒绝。历史预算查询使用 LEFT JOIN 保留错误 association 并验证，不可用 inner JOIN 隐藏坏行。

### Projection / Resolver Contract

`to_projection_snapshot` 从实际读到的完整 `WorkflowStepRecord` 构造精确 `WorkflowSnapshot`，不得把 compact D2b snapshot、任意 dict、subclass 或字段缺失对象转成看似可用的 v1 值。先校验 evidence/output/dispatch headers 与 record 的 summaries 一一闭合，再交原 `project_dag_workflow` 校验原合同与 canonical resolved envelope。返回的 ready_steps 永远只是纯建议；delivery 继续为原 D3a 的 `None / unavailable`。

`resolve_execution_contract` 只接受精确 `AuthorizedInputs`，其 owner/workspace 必须为事实 scope；step 必须存在。目标 `contract_override` 来自实际 current step 的 canonical contract_snapshot。生成全图完整 `DagCurrentStep` 与 output facts，调用原 `resolve_dag_contract`；返回其原 `DagResolvedContract` 与 `DagProducerPin`，不另外定义 producer-pin 语义。

对于 code output，必须有一份恰好匹配 facts scope、current producer generation、output key、原 publication artifact 的 typed material；缺材料报 `dag_code_output_resolution_required`。每份 raw bytes 再验大小及 SHA；调用原 `WorkflowExternalOutputs._source(raw, spec)`，复用 schema_version、executor_id、CodeRevisionReference、source bundle size、result_schema 检查；其返回的 source_bundle 必须与预读材料的原 store metadata triple 精确一致。拒绝多余/重复材料，禁止凭 client CodeRevisionReference 或 tuple 合成原 publication 授权。

### Existing Parser Boundary and Error Taxonomy

既有 `_source` 不做 owner/workspace/run/step/generation/output/ref/hash 绑定，而且 `MAX_RESULT_BYTES` 与新 64KiB envelope 上限不同；因此不能直接当成完整 DAG publication 验证器。新边界先验证所有 scope、exact reference、raw/hash/size、总量，再调用它。它可能抛 `WorkflowExternalOutputsError`、`WorkflowValidationError`、jsonschema 的 `SchemaError` / 引用解析错误；新边界将这些数据错误转换为 `WorkflowValidationError("dag_code_publication_invalid")`，将原 ArtifactStore 的读/manifest 错误转换为 `WorkflowRepositoryError("dag_code_publication_unavailable")`，保留 cause，不吞编程错误或 BaseException。原 parser 不修改。

错误集合：`dag_execution_facts_invalid`（类型/closure）、`dag_execution_fact_limit`（sentinel）、`dag_execution_transaction_invalid`（外部连接）、原 inspected schema 的明确 failure code、`dag_execution_store`（sqlite）、`dag_code_output_resolution_required`（缺材料）、`dag_code_publication_invalid`（材料/原解析失败）、`dag_code_publication_unavailable`（原 store 不可读）、`dag_code_publication_limit`（预读 byte 集合超界）。D3a 自身解析错误保留原 failure code。

## Task 1: Typed Facts and Exact Projection Bridge

**Files:** Create `hub/domain/workflow_dag_execution_facts.py`, `tests/test_workflow_dag_execution_facts.py`。

**Consumes:** 原 `WorkflowRecord/WorkflowStepRecord/WorkflowSnapshot`、`ValidationEvidence`、`WorkflowDagDefinition`、`project_dag_workflow`、canonical 合同解析函数。

**Produces:** 上述所有 frozen facts 类型、`to_projection_snapshot`、`project_execution_facts`；常量 `MAX_CURRENT_STEPS=32, MAX_OUTPUTS=512, MAX_EVIDENCE=1024, MAX_BUDGET_RESERVATIONS=1024`。

- [x] 写 failing test：用原 D3a fixture 构造 schema2 facts，断言 `type(to_projection_snapshot(facts)) is WorkflowSnapshot`，32 节点不截断，缺 subject/evidence/output headers 不允许释放后继。
- [x] 运行 `python3 -m pytest tests/test_workflow_dag_execution_facts.py -q`，确认因新模块缺失失败；RED 证据为 4 个新模块导入错误。
- [x] 实现 frozen 类型和精确 validator：所有 nested dataclass/tuple/scalar exact type，canonical definition/contract/resolved bytes 闭合，scope 与当前全图集合一一匹配，header 摘要等于 record，dispatch payload/target/token/binding 闭合，预算枚举/范围保留。
- [x] 实现纯 bridge，检查原投影仍返回 delivery unavailable，unknown/cancelling 仍占用，cached verdict 不授予 authority。
- [x] 重跑单文件；增加 bool/int alias、未知 state、当前 generation 超 budget、重复 evidence/output/dispatch、错 scope/ref、root None 和 unknown charge None 参数化断言。

## Task 2: Bounded Original-Connection Reader

**Files:** Create `hub/infrastructure/workflow_dag_execution_reader.py`, `tests/test_workflow_dag_execution_reader.py`。

**Consumes:** Task 1 精确类型、原 `WorkflowRepository.transaction`、原 `workflow_schema.inspect_schema`、已迁移 D2b 测试库。

**Produces:** `WorkflowDagExecutionReader.read`，不提供任何写方法或装配 wrapper。

- [x] 写 failing test：用 `tests.test_workflow_dag_routing.routed` 创建 reader-18 store，原 `create_dag` 创建 1/9/32 节点，读取完整 facts；原建图后所有 root reservations 仍是 None、dispatch/budget 仍为空。
- [x] 运行 `python3 -m pytest tests/test_workflow_dag_execution_reader.py -q`，确认新模块导入失败。
- [x] 实现只读 cursor facade 与单次 transaction 路径；外部事务插入尚未提交的原 metadata，reader 必须看见它且不能打开新连接，返回后该事务继续有效。
- [x] 实现所有 sentinel 查询和原始字段验证，关闭所有自有 cursor。传 tuple / sqlite3.Row 的连接不改变 row_factory；事务 callback 记录只允许 SELECT/只读 PRAGMA。
- [x] 加入失败矩阵：错误路径/无事务/FK off、未来或缺失 schema、schema1 run、缺 step、错 workspace/position/contract、孤儿或超界 facts、1024/1025 reservation、current 超 cap 不产生局部结果；读取前后原库 inventory、total_changes、event/queue/inbox 不变；另以 TEMP shadow 和 attached 数据库 RED/GREEN 证明连接边界。
- [x] 重跑单文件与 Task 1，确认新 reader 未启用原 v1 snapshots、dispatch 或 projection writer。

## Task 3: Exact Code Publication Pre-read

**Files:** Create `hub/infrastructure/workflow_dag_code_publications.py`, `tests/test_workflow_dag_code_publications.py`。

**Consumes:** Task 1 facts、原 `ArtifactStore.get/open_verified`、原 `WorkflowExternalOutputs._source`。

**Produces:** `DagCodePublicationMaterial`、`prepare_code_publications`，只按 facts 中 code envelope refs 读取，无 ref 参数、无数据库/写事务参数。

- [x] 写 failing test：原 ArtifactStore 发布 source bundle 与合法 JSON envelope，以两个不同 artifact triple 构造 metadata，预读结果保留 publication_artifact 且解析得到的 source_bundle 是另一个 triple。
- [x] 运行 `python3 -m pytest tests/test_workflow_dag_code_publications.py -q`，确认新模块缺失。
- [x] 实现每份 exact manifest scope / ready / id / SHA / size 比较，`open_verified` 的最多 expected_size+1 bytes 读取、长度/hash 复核、总 bytes cap 和 typed material；不读 archive 原文。
- [x] 在纯 material validator 中复用 `_source`，按上文 taxonomy 映射数据异常；不得修改原 parser。若没有 code output，返回精确空 tuple。
- [x] 验证缺 artifact、错误 owner/workspace、manifest bool size、hash/size 错误、65537B、总量超界、错误 schema/version/executor/source type/result_schema、伪造 bundle metadata、重复材料与 scope/generation/output/ref 篡改均失败。

## Task 4: Exact D3a Resolution Bridge and Integration Evidence

**Files:** Create `hub/infrastructure/workflow_dag_execution_adapter.py`, `tests/test_workflow_dag_execution_adapter.py`。

**Consumes:** Task 1 facts、Task 3 material validator、原 `AuthorizedInputs` 与 `resolve_dag_contract`。

**Produces:** `resolve_execution_contract` 返回原 `DagResolvedContract`，无 IO。

- [x] 写 failing test：D2b 原库的 diamond producer 成功，精确 AuthorizedInputs 引用其已存 artifact，reader→projection→adapter 返回原 producer generation pin；code case 缺材料报指定错误，合法原 store 材料产生真正 CodeRevisionReference pin。
- [x] 运行 `python3 -m pytest tests/test_workflow_dag_execution_adapter.py -q`，确认新模块缺失。
- [x] 实现全图 current step/output 转换和精确 scope、材料消费集合检查，目标 canonical contract 从事实读取，再委派原 D3a resolver。
- [x] 验证陈旧 generation、历史输出、非祖先/optional output、伪造 AuthorizedInputs scope、dict/subclass、code envelope triple 冒充 bundle、材料重复/多余/错 key、原 store 原文变化均 fail closed；接收 facts 不产生原输入/发布授权。
- [x] 运行下面联合命令；记录实际计数与日志路径，不以预期数字代替结果：

```bash
python3 -m pytest \
  tests/test_workflow_dag_execution_facts.py \
  tests/test_workflow_dag_execution_reader.py \
  tests/test_workflow_dag_code_publications.py \
  tests/test_workflow_dag_execution_adapter.py \
  tests/test_workflow_dag_projection.py \
  tests/test_workflow_dag_resolver.py \
  tests/test_workflow_dag_repository.py -q
git diff --check
```

## Review Gate and Downstream Boundary

- [x] Root 核查以上 8 个新文件与 failure evidence，确认本切片没有 existing/shared seam diff；compact snapshot 的独立缺陷在单独 repair checkpoint 修复。
- [x] 验证新文档/代码均无 BOM、无未定义占位内容，所有本地相对链接存在。
- [x] Root 维护 DAG 总计划的反向链接与测试事实；工作台四份索引由专属文档 agent 在收到实际 checkpoint 后更新。本 agent 不在共享 dirty 工作区自行 commit/stage。

D2d1 完成只表示“可信原存储的有界读模型可送入原纯函数”。后续 D2d2 必须在原 writer 内重新读同代 producer pins、原 node input receipts、catalog/capability/target/policy、可信 isolation、root/subbudget 与 occupancy，并同事务写原 token/outbox/edges/leases；D2e/D3b 另行评审。此计划不把预读 material 或 ready proposal 升格为这些权威。

## Review Fixes and Verification — 2026-12-03

Root 与交叉审查复现了输出名大小写别名、外部连接 TEMP 拓扑变化、缺失 frozen slot、schema 引用递归、超大整数时间戳及纯材料身份冲突。本轮仅修改本计划和上述 8 个新 Python 文件；原 parser、D3a、repository、schema、composition 均未修改。

- **输出命名空间：** SQLite 的 `LIKE 'output:%'` 会选入 `OUTPUT:source`，随后截掉前缀造成合法 `source` 假象；打开 `case_sensitive_like` 又会把坏行隐藏。现以不依赖该 PRAGMA 的候选查询保留大小写别名及非 TEXT 键，消费前要求精确 `str` 与 `startswith('output:')`，然后检查声明的 output spec。大小写别名、空键、NUL 后缀和 BLOB 均拒绝整份事实，不以过滤代替损坏检查。
- **连接状态：** 只有进入 reader 时 `PRAGMA database_list` 已列出 `temp`，才检查 `temp.sqlite_master`；干净连接不会因读取创建 TEMP schema。现有任何 TEMP object 及附加数据库仍被拒绝；回归测试精确比较读取前后的 `database_list`，并继续验证 row_factory、total_changes、事务及 cursor 寿命。
- **Current flag：** current-step 候选及关联查询保留非零 `is_current`，再强校验原始 INTEGER 1；损坏的 `is_current=2` 不再被当成历史而漏掉。
- **完整字段与类型：** 在读取已知 slotted dataclass 字段前逐一检查完整性；以已解析、有界 canonical definition 为基准做精确结构比较，缺失的深层字段返回有限校验错误。未增加任意对象图遍历或 broad exception catch。直接 facts、两个 projection 入口、material、AuthorizedInputs/adapter/binding/reference/source、dispatch/binding 都有缺槽测试；字符串 subclass 不能冒充 digest 或 binding kind。
- **数据异常：** 时间先做精确类型/数值范围比较，避免巨大整数触发 float 转换。只在既有 `_source` schema 求值边界额外映射已知 `RecursionError` 为 `dag_code_publication_invalid`；自引用本地 schema 不会泄露运行时递归异常。
- **纯材料身份：** 当前 reports、artifact outputs、publication envelopes 与所有解析到的 source bundles 共用 artifact-id 身份闭合；同一 ID 的 SHA/size 冲突即拒绝，不能因 Store 预读会拒绝而允许纯 validator 接受冲突。该检查仍不构成 Store 或 publication 授权。

真实 RED：新增完整回归第一次产生 **380 failed, 85 passed**，测试目录为 `/tmp/agent-fleet-d2d1-p1-red-20261203-v1`；单独 envelope/bundle alias 回归产生 **1 failed**，目录为 `/tmp/agent-fleet-d2d1-alias-red-20261203-v1`。修复及扩充精确标量、dispatch/binding、nested input、report/output alias 回归后，以下 fresh 联合矩阵为 **644 passed in 8.16s**，无 warning：

```bash
python3 -m pytest \
  tests/test_workflow_dag_execution_facts.py \
  tests/test_workflow_dag_execution_reader.py \
  tests/test_workflow_dag_code_publications.py \
  tests/test_workflow_dag_execution_adapter.py \
  tests/test_workflow_dag_projection.py \
  tests/test_workflow_dag_resolver.py \
  tests/test_workflow_dag_repository.py \
  -q --tb=short --basetemp=/tmp/agent-fleet-d2d1-p1-reviewed-20261203-v1
```

原 **240 passed** 矩阵全部保留。对上述 8 个 Python 文件执行 repository 完整默认 `ruff check`，结果 **All checks passed**；不使用缩减 select。最终 AST Python 3.10、UTF-8/no-BOM、相对链接、diff 与文件 SHA 清单在冻结交审时重新生成。Root 独立审查仍为后续集成门槛；本轮不启用 DAG 执行。

### Root Integration Review / 2026-12-03

Root 与独立交叉审查均核对冻结文件 SHA；八个 Python 文件与 worker 冻结清单完全相符。独立七套矩阵分别为 **644 passed in 8.37s**（root）和 **644 passed in 8.32s**（交叉审查）。Root 随后按本计划联合 DAG routing/inbox 重跑九套，结果 **670 passed in 11.22s**、零 skip/failure，日志 `/tmp/agent-fleet-d2d1-root-integration-20261203.log`。八个 Python 文件完整 Ruff 全通过。

连接权威、cursor 生命周期、查询 sentinel、历史关联、缺槽与材料身份闭合已逐项核查；该 checkpoint 只交付同事务只读事实和原 D3a 纯 bridge。在此 checkpoint 时 reader 只接受经完整 inspector 验证的 reader18；后继 reader19 需要显式兼容修复，不接收任意未来 marker。D2d2 尚未实施，不写 admission、pins、root reserve、outbox 或 lease，不启用执行 gate。

### Reader19 successor and admission design / 2026-12-03

后续 `d7be799c` 在真实 **7 failed, 2 passed** 后将原 DAG create/replay/receipt 与本 reader 显式扩展至完整 inspector 验证的 `{18,19}`。十模块总控复验为 **679 passed in 11.94s**，九项后继兼容回归包含其中。随后 D2c2 `382f1769` 的21模块独立复验为 **1073 passed in 43.55s**；两组存在交集，不累计。精确范围见[隔离注册总控证据](2026-12-03-dag-isolation-registry.md#98-root-integration-review--2026-12-03)。这些结果补充而不替换上面的历史 checkpoint 证据。

[D2d2 原子准入方案](2026-12-03-dag-atomic-admission.md) 对准备期 producer-generation edges、异步 node receipt、最终原 writer 重验、全图及历史预算、dirty usage projection 和全局 occupancy 给出后续合同。原 claim/queue/fence/snapshot/release 目前仍排除 DAG；不能仅增加 `_advance` 分支或从 ready proposal 直接执行。总控先将本完整 facts/projection 接入现有 authenticated operator 只读视图；它不写 admission 或启用执行。
