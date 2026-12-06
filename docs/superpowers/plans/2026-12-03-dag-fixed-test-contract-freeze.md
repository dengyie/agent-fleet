# DAG Fixed-test Contract Freeze Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking. Root assigns one owner per shared file and reviews cross-layer contracts before integration.

**Goal:** 在现有 Workflow/Capability/Commands/Node/ArtifactStore/Usage 权威内冻结 DAG 固定测试的最小合同、版本及证据边界，并选出一个可以先独立验收的 v1 预算切片。

**Architecture:** 原 `WorkflowCoordinator`、`WorkflowRepository`、`WorkflowDispatchService`、Commands 和 NodeJournal 继续分别拥有调度、事务、dispatch、命令及首次执行权威。DAG 新增的 context、qualification 和 terminal proof 只补足原记录的关联，不建立另一套调度、租约、队列或账本。DAG command 是精确 schema-2 分支，使用 `run_id=None`，保留现有 v1 Run path；本计划本身不启用执行。

**Tech Stack:** Python 3.10+、标准库 sqlite3/dataclasses/hashlib/json、原 Ed25519 command/receive、原 fixed pytest/JUnit、Linux 管理员配置 launcher、原 reader/migration/whole-pair backup。无新增软件包、云服务或模型调用。

## Global Constraints

- 审计基线为分支 `codex/tarobird-deep-development` 的 `a7e68699877035bb5da1c3e2a58b4da0edcbbc34`；该分支存在 Root 和其他 worker 的未提交改动。本文作者仅新增本文件，不 stage/commit 或修改共享源码。
- 本文 **现状** 以真实源码为准；**冻结提案** 是未来接口，不是已经实现或获得执行许可的 API。所有实施待办保持未完成。
- 上游执行计划：[DAG Fixed-test Execution](2026-12-03-dag-fixed-test-execution.md)。已有权威：[Agent Workbench](../../development/agent-workbench/README.md)、[Atomic Admission](2026-12-03-dag-atomic-admission.md)、[Preparation](2026-12-03-dag-phase-p-preparation.md)、[Prior-code](2026-12-03-dag-prior-code-preparation.md)、[Isolation Registry](2026-12-03-dag-isolation-registry.md)、[Execution Facts](2026-12-03-dag-execution-facts.md)。Root 在集成时维护这些入口的反向链接，本文不越权修改其文件。
- 保护 main/master 主 worktree；worker 只修改自己获分配的文件。所有文档和代码使用 UTF-8 without BOM。
- 只支持 `coding.test` 的 `coding-delivery-tests@1`，command action 为 `tool.workflow.test`、retry class 为 `manual_only`。固定 argv 是 `(sys.executable, '-m', 'pytest', '-q', '--junitxml=.fleet-workflow-results.xml')`；图不能提供 argv、launcher、路径或 provider 配置。
- 固定 pytest 写 checkout、JUnit、缓存、sandbox home/tmp，物理上是 writer。首批仅允许管理员明确 qualification 的 Linux `isolated_writer`；这指 DAG isolation mode，不是对 capability 的 `risk` 字段作字符串替换。
- 原 DAG 上限保持 `32` steps、`8` direct dependencies、`max_parallel <= 4`；实际 capacity 还受已 qualification 的物理 slot 限制。
- Provider/Node/artifact I/O、source 解压、live probe/launcher 不在平台 `BEGIN IMMEDIATE` 内执行；原 writer 只重读并验证有界元数据和写原记录/关联。
- 不用缺 usage event、缺回执、unknown、timeout、lease expiry、Hub/Node 重启或 restore 证明零用量/停止。未闭合的历史代次占位保留。
- DAG execution gate 默认关闭；contract/helper/admission fixture、prepared `ready`、v1 修复或 plumbing launcher 通过不能打开它。

---

## 当前 checkpoint（2026-12-04）

Pure request/result/context/qualification/proof 合同已由 `73710d89` 冻结；forged proof 缺字段的 typed-error 修复为 `04382b50`。本地六模块选择为 `560 passed, 3 skipped in 32.81s`，精确命令见 [fixed-test 证据](../../development/agent-workbench/references.md#v1-fixed-test-provider-admission-denial-2026-12-03)。这些是合同、codec 和注入式 qualification 检查，不是物理 Linux 资格或执行证据。

Node 的签名 schema-2 拒绝 consumer 已有 `ef3607e8`；合法 DAG request 也仅返回 `dag_fixed_test_execution_unavailable`。原 NodeJournal 首次 claim 与 `command_dag_bindings` 身份关联同事务写入已由 `94e0fa3e` 交付，后续 outbox 完整性与真实 capability 路由仍在独立收口。关联不构成 physical pin、Hub admission、terminal proof 认证、预算结算或执行授权。下方审计表记录冻结前基线；当前实现以本段和对应实施计划为准。

## 1. 真实消费者审计与必须修订的缺口

| 真实来源 | 当前事实 | 对执行计划的具体修订 |
| --- | --- | --- |
| [`CapabilityExecutionContext.bind`](../../../fleet_core/capability_execution.py) | 只接受非空 string `run_id`，随后 `identifier(run_id)`。 | dedicated DAG command 不能只把参数改为 `None`。增加精确 DAG bind 入口，旧 `bind()` 语义保留。 |
| [`NodeCapabilityService.prepare`](../../../tools/platform/node_capabilities.py) | 从 `_fleet_capability` 解析 context 后直接验证 `run_id` 为 identifier。 | Node 在旧 Run guard 前识别精确 DAG 分支；Hub 放行而 Node 未改属于未闭合 release。 |
| [`RemoteTestRequest/RemoteTestResult`](../../../fleet_core/remote_workflow_test.py) | request schema 1 字段固定；result 没 graph step、producer generation、Node boot、物理 slot 或 qualification。result 已预留完整 Node envelope 的 64 KiB 校验。 | 新 DAG protocol 用独立 schema 2；不能给 v1 parser 偷塞字段或取消 whole-envelope 上限。 |
| [`NodeRemoteTestExecutor`](../../../tools/platform/workflow_remote_test.py) | 校验签名、固定 capability/manual-only/receive；command Run 必须是 `wf-run-<token>`。 | 新 DAG 分支使用 `run_id=None`，不伪造 Run/conversation/message；仍调用原 runner。 |
| [`pinned_dispatch/_parse_dispatch`](../../../hub/infrastructure/capability_dispatch.py) | `pinned_dispatch` 本身无显式 `_require_v1`；`_parse_dispatch` 用线性 `parse_definition`，并假定 `binding_run_id == child_request_id`。 | 不得把所有 parser 笼统称 v1 guard；需按真实 schema discriminator 分支，DAG 的 command binding 与 `child_request_id=None` 精确验证。 |
| [`WorkflowDeliveryRepository`](../../../hub/infrastructure/workflow_delivery_repository.py) | Run lease、`test/source`、固定 predecessor/current `develop` 贯穿 target/request/publication。 | 新路径必须消费 admitted consumer identity 和 retained producer pins，不能用当前头替代历史代次。 |
| [`NodeJournal`](../../../tools/platform/journal.py) | `command_id` 决定 first claim；running redelivery 变 unknown；terminal 不重跑；未存原 command/args/context digest。 | 增加 Node-local 不可变 command binding 元数据。相同 ID/不同内容必须冲突，不能只返回旧成功。 |
| [`CapabilityRepository`](../../../hub/infrastructure/capability_repository.py) / [`NodeOffer`](../../../fleet_core/capability.py) | offer 的 `boot_id` 是 Hub capability repository 的 startup freshness marker，由 Hub 注入。 | 它不是 Node OS/runtime boot identity；qualification 必须显式新增 Node 自己生成/报告/验证的 identity。 |
| [`FixedTestRunner/_environment`](../../../fleet_core/workflow/validators.py) / [`SandboxBackend`](../../../fleet_core/backends/sandbox.py) | environment 有 launcher argv hash、recipe argv hash；launcher 存在不证明 confinement；正常成功结果不含完整 sandbox closure proof。 | hash 是环境描述，不能充当资格或终止证明。物理 pin/closure 是单独 Node 责任。 |
| [`bounded_process`](../../../fleet_core/process/bounded_process.py) | 有 POSIX process-group/Windows job stop 路径，取消或 cleanup 不确认会报 `ProcessStopUnconfirmed`。 | 可复用停止实现，但要证明其覆盖 qualification 的完整资源域；不得推断所有成功回执已带可离线验证的 slot closure。 |
| [`WorkflowBudgetRepository._project`](../../../hub/infrastructure/workflow_budget.py) | `ledger_usage` 缺 event 返回 `None`；terminal 缺完整 usage 为 unknown；`child_request_id=None` 直接返回不投影。 | DAG no-provider 要显式 proof 分支。可先做精确 v1 accounting 修复，但不能全局把缺 usage 当 0。 |
| [`run_worker_service`](../../../hub/application/run_worker_service.py) | v1 `workflow_test` 分支在 provider/native 路径前 return，发 `workflow_test_finished`，`_finish()` 写显式零计数。event 当前只有 run/state/passed/report_hash。 | 这是平台 provider-broker 零调用的候选证据；当前 event 没 command/context/architecture/stop closure，不得称完整 proof。 |
| [`DagPreparationFootprint`](../../../hub/domain/workflow_dag_preparation.py) / [`_validate_prepared_workflows`](../../../hub/infrastructure/platform_backup.py) | prepared validator 要求 execution footprint 全零；backup 拒绝 root、dispatch、child、hold/binding、writer lease 和非法 command 关联。 | 保留 prepared-only 严格语义；新增 admitted reader 路径，不删除零校验或忽略已有 root。 |

现有 [`test_remote_workflow_test_execution.py`](../../../tests/test_remote_workflow_test_execution.py) 明确将 fixture launcher 限定为 plumbing；其签名、receipt、真实 pytest、幂等 publication 证据不能替代 Linux 隔离验收。

## 2. 冻结合同的共同标量、规范编码与大小界限

下表为新增合同的严格边界，不改变原 v1 wire。

| 值 | 冻结规则 |
| --- | --- |
| reference | 复用 `validate_reference`，非空、无 NUL、UTF-8 <=128 B；Node/capability 标识额外复用 `identifier` 拒绝控制字符。step/output/ref key 复用原 contract `_id` 的规范。 |
| digest | `[0-9a-f]{64}`；每个 digest 对应明确的 canonical bytes，禁止 `str(dict)`、pickle 或本地 JSON 替代。 |
| integer | `type(value) is int`，`0..9007199254740991`；generation/revision >=1；bool 不作为 int。 |
| timestamp | 有限 int/float，`0..253402300799`；wire 中只在 qualification validity 使用，持久化 current time 不参与旧 context 的重算。 |
| canonical snapshot | `fleet_core.workflow.identity.canonical_json`：sorted keys、compact separators、UTF-8、`ensure_ascii=False`、无 NaN/孤立 surrogate、depth <=32、总计 <=65536 B；parse 后要求 re-encode bytes 完全相等。 |
| command signing | 保留 `platform_command.args_hash` 与 `canonical_command_bytes` 的 `ensure_ascii=True` 编码，不拿 workflow canonical bytes 替换现有签名算法。两个编码各自有测试、各自检查 64 KiB 边界。 |
| request | 移除/加入 `_fleet_capability` 前后都受 existing capability JSON 上限；整个 canonical signed command bytes 另限制 <=65536 B。不得只测裸业务 request。 |
| result | raw report <=8192 B、JUnit <=32768 B、environment <=4096 B，均非空并验证 canonical base64；recipe argv 1..32 项、单项 <=4096 characters，保持现有限制。 |
| outer receipt | 最长 command ID 的 `{command_id,state,result}` 按 Node/Commands 实际 `ensure_ascii=True` JSON 序列化后 <=65536 B；包含 proof 与所有嵌套 identity。各字段独立最大值不保证可同时装入，超限整体拒绝，不能截断 identity/proof/report。 |
| bounded collections | `producer_pins` <=32；祖先 closure <=31；source/input binding <=32；registration step keys <=32、capability refs <=32、validator refs <=32；qualification evidence refs <=16、terminal evidence refs <=16。 |
| ordering | pins 按 `(ref_key,step_key,generation,output_key)` 排序；bindings/grants 按 `ref_key`；catalog refs 按 `(id,revision)`；禁止重复键或同 artifact/repository identity 不同 hash。 |

`DagFixedTestContractError` 是新增 `WorkflowValidationError` 子类；codec 的公开入口拟定为 `parse_dag_fixed_test_request(raw: bytes) -> DagFixedTestRequest`、`encode_dag_fixed_test_request(value: DagFixedTestRequest) -> bytes`、result 对应同名 `parse_/encode_dag_fixed_test_result`。DTO 是 frozen/slots dataclass；构造与 parser 都做 exact types 验证，防止绕过构造后持久化坏值。

## 3. Registration 与纯上下文（均为新增提案）

### 3.1 `RegisteredDagFixedTest`

纯 registration value 保存以下完整字段；Root trusted composition 提供，不接受 graph 中的“supported=true”。

| 字段 | 类型/约束 |
| --- | --- |
| `registration_id`, `owner_id`, `workspace_id` | reference |
| `definition_digest`, `sandbox_registration_digest` | digest |
| `step_keys` | sorted unique tuple[str]；1..32；每项存在于该 definition，kind 必须为 `validation` |
| `source_alias` | 原合法 ref key；每个被注册 step 恰有一个对应 `CodeRevisionReference` input；第一版不接受其他输入或 context refs |
| `adapter_ref`, `policy_ref`, `recipe_ref` | 原 `CatalogRef`；recipe 精确为 `coding-delivery-tests@1` |
| `capability_refs` | tuple[CatalogRef]，恰一个 `coding.test` 的已审查 revision；定义 digest 被原 TargetBinding pin 住 |
| `validator_refs` | tuple[CatalogRef]，来自同一 contract；report validator 精确为 `test-report@1` |
| `output_keys` | 固定有序 tuple `('test_report','junit')`；spec 都是 required artifact，size 上限匹配原 report/JUnit validator |
| `isolation_mode` | literal `isolated_writer`；不修改 `CapabilityDefinition.risk` 或已有 policy.allowed_risks |
| `required_os` | literal `linux` |
| `reserve_tokens`, `reserve_requests` | exact int `0`；该 fixed-test contract 的 max_tokens/max_model_requests 也必须为 `0` |

其 `snapshot` 是上述 exact field set 的 canonical bytes，catalog 用原 `{id,revision}` shape，tuple 编码成 list；`registration_digest = sha256(snapshot)` 为派生属性，不在自身 payload 内。原选择器仍从 `SelectionRequirements` 读取 policy/offer/capacity/memory/disk/max_active_seconds，registration 不另建第二套 selection。

### 3.2 输入/历史 pin 的精确形状

复用原 `DagProducerPin(ref_key, step_key, generation, output_key, reference)`，不引入没有消费点的 producer 身份格式。reference 用原 `reference_values((NamedReference(ref_key, reference),))[0]` 编码，包含既有 `ref_key`、`kind` 及 artifact/code fields；不能写成裸 `CodeRevisionReference.__dict__`。

新增 `DagFixedTestInput` 字段是 `(ref_key, reference, receive_receipt)`：`ref_key` 是 registration.source_alias；`reference` 必须是 `CodeRevisionReference`；`receive_receipt` 保留原精确五字段 `{grant_id,artifact_id,sha256,size,input_alias}`，并且只描述 source bundle。Hub 还要重读原 signed receive grant、原 authenticated command result/credential 与 reference 的 owner/workspace/workflow/generation/input digest 关联；五字段字典自身不是认证证明。

`DagUnadmittedTestContext` 的 canonical payload exact keys：

```text
schema_version=1, owner_id, workspace_id, workflow_id, workflow_revision,
definition_digest, step_key, generation, registration_digest,
resolved_digest, producer_pins, source_input, source_subject_digest,
qualification_digest
```

`producer_pins` 是原 resolver 保存的历史输入 pins；`source_input` 是上面定义的唯一 `DagFixedTestInput`；`source_subject_digest` 来自原 publication/preparation 权威，不重新把 producer current head 当成 subject。此 context 不含 dispatch/child/hold/lease，不能执行。

### 3.3 `DagAdmittedTestContext`

immutable admission payload exact keys 是 unadmitted payload 全部字段，加：

```text
admission_revision, dispatch_token, dispatch_payload_hash, binding_digest,
node_id, node_boot_id, physical_resource_key, qualification_snapshot,
architecture_revision
```

`qualification_snapshot` 按 3.4 编码，其 hash 必须等于原 `qualification_digest`；`architecture_revision` 是 trusted composition 选择的精确 `CatalogRef('dag-fixed-test-no-provider',1)`。`context_digest = sha256(canonical payload)` 为派生属性/数据库伴随列，**不在自己被 hash 的 payload 内**。`admission_revision` 是 admission 成功返回的 workflow revision；后续 workflow revision 增长不改变这份历史 context。

context 不包含 command 的 `args_hash` 或 result/proof digest，从而避免 context→arguments→context 循环。command ID 根据 admitted dispatch token 用原 `remote_test_command_id(token)` 派生；child identity 仍为原 `(owner,workspace,workflow,step,generation)`，`child_request_id=None` 如实表示没有 provider Run。

### 3.4 `NodeSandboxQualification`

canonical payload exact keys：

```text
schema_version=1, node_id, node_boot_id, physical_resource_key,
host_identity_digest, namespace_identity_digest, launcher_digest,
profile_digest, runtime_digest, resource_limits, qualification_evidence,
qualified_at, valid_until
```

- `node_id/node_boot_id` 是 reference；Node runtime 在启动时生成、报告、验证自己的 boot marker。它不能由 Hub offer freshness marker 替代，也不能单凭此 marker 宣称识别 OS reboot。
- `physical_resource_key` 为 digest，标识管理员定义的全局稳定物理资源域；不能只 hash `(owner,workspace,alias)`，不同 tenant/alias 指向同资源也必须冲突。runtime boot 更新不能使旧 unknown 资源域从全局比较中消失。
- `resource_limits` exact fields 为 `os='linux'`、`network_enabled=false`、`memory_bytes`、`disk_bytes`、`process_count`、`cpu_seconds`、`timeout_seconds`；全为 exact positive int（两个 literal 除外），memory/disk <=`1<<50`、process_count <=4096、cpu/timeout <=300，且必须满足原 policy/recipe 更严格的值。第一版 recipe timeout 仍是 30 秒，不能以 qualification 扩大它。
- `qualification_evidence` 是 <=16 个原 `ArtifactReference`；保存可离线检查的 host/namespace/slot/profile/limit 测试结果，source of authority 由原管理员配置/Node registration 确定。它不是 callback 或随意字符串。
- `qualified_at <= valid_until`；admission/create 要 live 验证有效期及 profile/boot/namespace，offline backup 只验证历史 snapshot/hash，不把过期历史转换成当前资格。
- `Path.resolve`、一次 stat、launcher 存在、report launcher hash 不能单独 qualification。物理域需覆盖 checkout、source unpack、home/tmp、JUnit、Git metadata、namespace/cgroup/descendants；没有这份证据则该资格不产生正向 permit。

## 4. Wire envelope 与真正消费点

### 4.1 DAG request exact keys

`DagFixedTestRequest` payload：

```text
schema_version=2, protocol='dag-fixed-test', recipe_id='coding-delivery-tests',
recipe_revision=1, workflow_id, step_key, generation, dispatch_token,
payload_hash, context_digest, registration_digest, binding_digest,
source_alias, source_revision, subject_digest, producer_pins_digest,
receive_receipt, node_id, node_boot_id, physical_resource_key, qualification_digest,
architecture_revision
```

`_REQUEST_FIELDS` 的 exact wire set 明确包含 `node_id`；它是显式 Node identity，不能用 `node_boot_id`、executor digest 或 physical slot 替代。`source_revision` 按原 `reference_values((NamedReference(source_alias, source_revision),))[0]` 编码；`producer_pins_digest` hash admitted context 内 canonical pins。wire 不重复整个历史 graph。Hub 从原 context 重算字段；Node 验签并校验 exact request、自己的配置/slot/boot/receipt，不能声称仅凭 opaque context digest 重建 Hub 的全部历史权威。显式 `node_id` 仍不代表 Node authorization、admission、receipt authentication 或 execution wiring 已交付。

保持现有隐私约定：outer `owner_id` 是 Hub-local routing metadata，不属于 signed Node wire；DAG request 不新增明文 owner_id。workspace 通过原 signed `resource_id`，`workflow_id` 与 input receipt 用原 scope 校验。Node 不需要也不能伪造 Hub owner database 关系。

outer command：`command_id=remote_test_command_id(token)`、`target_node=node_id`、`action='tool.workflow.test'`、`resource_id=workspace_id`、`retry_class='manual_only'`、`run_id=None`、`grant_id=None`、bounded expiry；arguments exact DAG request + `_fleet_capability`。签名在 capability binding 注入和重新计算 args_hash 后生成。

Hub 新 `bind_dag_fixed_test(command, admitted_context)` 必须验证 exact command identity；旧 `CapabilityExecutionContext.bind()` 不放宽。Node `NodeCapabilityService.prepare()` 与 `NodeRemoteTestExecutor.execute()` 同时按 schema/protocol 精确路由；unknown marker、v1 Run 与 v2 marker 混用、v2 的非空 Run 全部拒绝。

### 4.2 DAG result exact keys

`DagFixedTestResult` payload：

```text
schema_version=2, protocol='dag-fixed-test', command_id, context_digest,
workflow_id, step_key, generation, dispatch_token, binding_digest,
node_id, node_boot_id, physical_resource_key, qualification_digest,
producer_pins_digest, source_revision_digest, subject_digest,
architecture_revision, test_result, terminal_proof
```

`test_result` 严格嵌套原 schema-1 `RemoteTestResult.payload()`，包含原 recipe、executor、passed/exit/timed_out、raw report/JUnit/environment/base64/argv；继续使用原 codec 重建 `TestValidation`、检查 report 内 source/subject/environment/JUnit。嵌套 v1 只是固定 report format，不能让 outer v1 parser接受 DAG。

`execution_result_digest` 定义为 **上述 DAG result 去掉 terminal_proof 字段后** 的 canonical hash；terminal proof 绑定它，避免 result↔proof hash 循环。outer Node receipt 仍为 `{command_id,state,result}`，超过任何实际编码界限整体拒绝。pytest failure 可以有合法 completed result 和失败 evidence；transport success 不是测试通过。

### 4.3 `FixedTestTerminalProof`

canonical payload exact keys：

```text
proof_version=1, command_id, command_digest, args_hash, context_digest, dispatch_token,
node_id, node_boot_id, physical_resource_key, qualification_digest,
execution_result_digest, terminal_reason, closure_evidence,
provider_architecture_revision, provider_tokens=0, provider_requests=0
```

- `terminal_reason` 精确枚举 `completed | cancelled | timed_out`；`completed` 既可 test pass 也可 test fail。cancel/timeout 无合法完整 test_result 时只消费停止 proof，不能构造成功 DAG result/publication。
- `closure_evidence` 是 <=16 个 `ArtifactReference`，引用原 Node resource controller 对 exact physical domain 的 closed observation，含 qualification policy 要求的进程/namespace/写入域 closure；必须有可验证内容和 scope，不能只给 `closed=true`。
- `provider_architecture_revision` 精确为 trusted no-provider contract revision；零值是 **平台 provider-broker accounting** 声明，不是任意 source code 不会尝试外网请求的普遍证明，后者依靠物理 network confinement。
- `command_digest = sha256(canonical_command_bytes(original_command))`，绑定完整 signed wire fields；`args_hash` 继续绑定原 arguments，两者不能混为一种 canonical encoding。签名字符串本身不在 command digest 内。
- receipt 来自原 authenticated Node credential、原 Commands timing/worker/result 关联；没有新增 Node cryptographic attestation。pure digest 本身不可信，也不能把“hash 相等”称作不可伪造硬件证明。
- Hub verifier 消费 original command/context/result、qualification snapshot、closure evidence、platform usage absence/contradiction check；只有闭合后才能让原 projector/lease release 消费。unknown/expired/missing proof 继续占位。

## 5. NodeJournal 与依赖层级冻结

NodeJournal 保留 command_id first-claim gate。已交付的通用 journal 安全切片在原 `command_journal` 上以 additive nullable columns 保存 `command_digest` 与 `args_hash`；首次 claim 与摘要写入同一 Node-local transaction，原始 command bytes/参数不落盘。它绑定完整 canonical wire identity，冲突时不执行、不上传 receipt，并保留旧 v1 行可读但不猜测 binding 的兼容边界。该切片不保存 DAG context、boot、physical resource 或 qualification 关联。

未来 DAG fixed-test release 仍需要一个 Node-local `command_bindings` side table（不要把它叫调度表）或等价的受审扩展：`command_id` primary key，`command_digest`、`args_hash`、`context_digest`、`node_boot_id`、`physical_resource_key` 都是不可变非空列，且能与原 `command_journal` 精确关联。首次 DAG claim 与 context binding 必须同一 Node-local transaction、body 开始前完成；任何 context/boot/resource/qualification 不一致报 `journal_command_binding_conflict`，不执行、不覆盖原结果。实现该未来表时不得削弱已交付的 wire digest 约束，也不能把本段当作当前 DAG execution 已实现。

Node 重启发现 running→unknown 仍不 rerun；late finish 不能覆盖 unknown。pending terminal receipts 重传原 bytes；lost receipt 只能查 journal/原 command，不能新建 token 或重新 pytest。Node binding migration 必须能读取旧 v1 journal；旧行不自动补一个猜测的 DAG binding。

| 层 | 放置责任 | 依赖约束与真实消费者 |
| --- | --- | --- |
| `fleet_core/workflow/dag_fixed_test_contract.py`（新） | registration/context/qualification/proof 的纯值、bounds、canonical shapes | 仅 core + stdlib；Hub writer/verifier、Node 使用；不 import Hub facts 或 SQLite。 |
| `fleet_core/workflow/dag_fixed_test_codec.py`（新） | request/result exact parser/codec，复用原 remote codec | Hub command prepare/result reader、Node executor；不 import `tools.platform` 或 Hub。 |
| Hub 原 authority + focused fixed-test repository/verifier | original same-connection admission/command/delivery/stop/usage/reader 关联 | 可 import core；不得 import Node runtime。shared parser 参照原 `fleet_core.remote_workflow_test`。 |
| `tools.platform` | journal、真实 runtime qualification/physical pin、fixed runner wiring、terminal receipt | 可 import core 和 tools siblings；不得 import Hub repository/application。 |

现有 `hub.domain.workflow_dag_preparation` 含 Hub record DTO，不能从 core import 它来省事。需要 pure 共享值时仅复用现有 `fleet_core.workflow.dag_resolver.DagProducerPin`，其余 canonical 共享值定义在新 core 文件。

## 6. 最小存储与 reader/migration 协调方案

### 6.1 Storage 冻结选择

**优先一张 extension association table** `workflow_fixed_test_contexts` 加 meta，而非新增四张保存重复 mutable 状态的表。原 dispatch/capability/logical writer lease/budget/command/output/evidence 仍为权威。extension exact columns：

```text
owner_id, workspace_id, workflow_id, step_key, generation, dispatch_token,
context_snapshot, context_digest, command_id, physical_resource_key,
qualification_snapshot, qualification_digest,
terminal_proof_snapshot, terminal_proof_digest
```

context/qualification 两对 snapshot/digest 必填且 immutable；command_id admission 时根据 token 派生，不等于“已发 command”。proof 对列初始同为 NULL，闭合后一次性写入，同 bytes 幂等、不同 bytes 冲突。无需单独复制 command state、lease state、settlement、charged counters、queue 或 revision。proof 审计时间用原 workflow event；不加入改变 proof digest 的重试时间。

exact keys/FKs：原 step scope PK；dispatch_token unique FK 至 `workflow_dispatches(token)`，应用 verifier 同时比较 composite scope；不能用跨平台 DB 的 command FK（Node journal 另库），Hub command 存在性/association 则由原 Commands 和 offline closure 验证。`physical_resource_key` 有非唯一查找索引；全局冲突 join 原 `workflow_dag_writer_leases` 的 `held/isolated` 状态，无重复 mutable occupancy。无 extension 的 live DAG lease 或不可比较资源必须 fail closed。

`context_snapshot`/`qualification_snapshot` <=65536 B，`terminal_proof_snapshot` <=8192 B；全部 digest/type/FK/pair-nullability 用 exact DDL 检查，unknown columns/indexes/triggers 拒绝。即使 qualification 单独有上限，包含它的 context 仍需满足 outer 64 KiB，超限整体拒绝。

### 6.2 Candidate reader 21 的完整影响面

**21 是待 Root 接受的候选 execution reader，不是当前实现。** 不修改现有 component meta 的历史 reader值：DAG `(1,1,1)`、routing 18、isolation 19、preparation 20 继续描述各自已有 declaration。新增 fixed meta `(1,1,21)`；aggregate global marker 21 只有在整个 fixed extension 与原依赖完整时有效。

必须协调下列真实消费点，不能只给新 leaf 增加 21：

- `workflow_schema.READER_VERSION=20`、aggregate `(18,19,20)`、`==20` dependency 分支。
- `workflow_dag_schema.inspect_optional_schema` 的 global marker 集合 `(17,18,19,20)` 和 routing dependency。
- `workflow_routing_schema` 的 `(18,19,20)`、`workflow_isolation_schema` 的 `>20`/`(19,20)`/preparation dependency。
- `workflow_preparation_schema` 当前 `marker ==20`；其自身 meta/DDL 仍为 reader20，明确增加“global21 且完整 fixed schema”的可读分支，不能改旧 DDL 的 CHECK 以掩盖不兼容。
- DAG repository、execution/preparation readers 中的 `(18,19,20)`；新 admitted path 不再把 admitted rows送入 `DagPreparationFootprint` 零校验。
- `_validate_prepared_workflows`、aggregate `_workflow_contract`、明文/加密 backup/restore、read-only operator DTO 对支持 reader 的限制。

同一 global21 store 可同时有 prepared 和 admitted workflows：逐 workflow 按 original footprint+完整 fixed context 精确分类，不能“有任意 root 就跳过全库 preparation”。prepared 分支保留原严格零检查；admitted 分支验证全图全历史的 dispatch、child/root、hold/binding/lease、context、command/receipt、proof、publication/evidence、artifact closure。

migration 仅显式调用；original artifact barrier → original writer → exact source inspection → 原 DB/artifact whole-pair prebackup 及验证 → 安装 exact extension/index/meta → global marker21 → 完整 offline inspection → commit。任一点失败回滚 DB，保留已验证 prebackup 和 artifact pair；构造 repository、只读 inspector 或 restore 不自动 migration。

reader20 继续拒绝任何 admitted DAG footprint。restore 默认 frozen，不要求旧物理路径在新机器 live 存在，也不把历史 qualification 当新环境授权。rollback 不能把有新 footprint 的库强行交给 reader20；保留 prebackup 或使用支持21的 reader 做保守恢复。

## 7. 当前 v1 no-provider 证据与不能证明的边界

当前真实 consumer 链：`LocalRunWorkerService.run_once` → `RemoteWorkflowTestExecutionService.execute` → 原 command/receipt → `decode_test_result` → 原 delivery `record_test`/`workflow_operations`/artifact/evidence → worker `workflow_test_finished` → `_finish` zero Run counters。原 `WorkflowBudgetService.tick` 通过 `WorkflowBudgetRepository.project_due/_project` 轮转；`ledger_usage` 没 event 仍返回 `None`，因此 terminal child 仍可能 unknown。

这些事实证明代码结构中的 fixed-test branch 不调用平台 provider factory；测试 fixture 的 provider factory 也明确遇到调用就 fail。它们 **尚未组合成** 同 command/context、trusted architecture revision、资源域停止的完整 proof：

- `workflow_test_finished` 当前没有 command_id/args_hash/context_digest/architecture revision，不能按字符串 event 名就信零用量。
- command 可能 unknown、result 坏、publication 未提交、late cancel；`_finish` 零 usage 本身无法区分这些路径。
- report 有 launcher hash 不表示真实 network/filesystem confinement；`returncode=0` 也不是可离线验证的完整 Node resource closure。
- usage absence 只能作为“没有矛盾”检查；generic/native/model 的缺 usage 继续 unknown。若已有 provider event/reservation，不能覆盖为0或删除原 ledger。

因此把两类证明拆开消费：**v1 accounting-only proof** 最多解决原平台 provider-broker 的 budget projection；**DAG execution terminal proof** 还需 Node physical closure、无 Run 身份和 candidate reader21 才可释放/推进整个执行闭环。前者不能被新 DAG verifier 接受。

## 8. 下一安全切片：默认关闭的 v1 fixed-test 零用量 projector

本切片可独立工作、review、拒绝，不要求先做 schema21 或 DAG admission。它不属于“DAG fixed-test release 已完成”。

### Task 1: 用原真实消费者先固定 RED

**Files:** Modify `tests/test_remote_workflow_test_execution.py`, `tests/test_workflow_budget.py`。

**Interfaces:** 消费现有 `RemoteExecutionFixture`、`WorkflowBudgetService.tick`、original dispatch/Run/command/evidence；产生 opt-in accounting-only 的确切失败证据。新增配置拟为 `WorkflowBudgetRepository(repository, *, v1_fixed_test_zero_usage: bool=False)`；只在下一 task 实现。

- [ ] **Step 1: 在 remote execution test 加入完整用例。** 以下 test 使用真实 SQLite/签名 receipt/固定 pytest/publication；结果是 provider accounting，不验证物理 confinement。

```python
@pytest.mark.parametrize("passed", [True, False])
def test_v1_fixed_test_zero_usage_requires_original_terminal_closure(tmp_path: Path, passed: bool) -> None:
    from hub.application.workflow_budget import WorkflowBudgetService
    from hub.infrastructure.workflow_budget import WorkflowBudgetRepository

    fixture = RemoteExecutionFixture(tmp_path, content=f"def test_result():\n    assert {passed}\n")
    observation = fixture.dispatch()
    assert fixture.worker().run_once(OWNER)["state"] == "succeeded"
    record = fixture.repository.get_dispatch(OWNER, "workflow-a", "test", 1)
    fixture.repository.apply_observation(
        fixture.claim, record,
        ExecutionObservation(observation.binding, "succeeded"), now=fixture.now,
    )
    service = WorkflowBudgetService(
        WorkflowBudgetRepository(fixture.repository, v1_fixed_test_zero_usage=True),
        clock=fixture.clock,
    )
    asyncio.run(service.tick(limit=32))
    with fixture.repository.transaction(write=False) as connection:
        row = connection.execute(
            "SELECT settlement,charged_tokens,charged_requests FROM workflow_budget_reservations "
            "WHERE owner_id=? AND workflow_id=? AND step_key=? AND generation=?",
            (OWNER, "workflow-a", "test", 1),
        ).fetchone()
        assert tuple(row) == ("settled", 0, 0)
    assert fixture.executions == 1
    asyncio.run(service.tick(limit=32))
    assert fixture.executions == 1
```

- [ ] **Step 2: 运行并记录真实 RED。** `python3 -m pytest tests/test_remote_workflow_test_execution.py -k zero_usage -q`。当前预期先因构造器不接受新 opt-in 参数失败；加入参数但不接 verifier 后必须再看到 `unknown != settled`，避免仅配置 plumbing 被误认为行为修复。
- [ ] **Step 3: 保留普通 ledger baseline。** 原 `test_missing_usage_is_unknown_instead_of_zero_cost` 与 `test_missing_provider_usage_keeps_reservation_even_if_ledger_normalizes_zero` 必须不改断言。

### Task 2: 在原 projector 中消费精确 v1 accounting proof

**Files:** Modify `hub/infrastructure/workflow_budget.py`, `hub/application/run_worker_service.py`；Create `hub/infrastructure/workflow_fixed_test_usage.py`；Root 仅按需要修改 `hub/composition/workflows.py` 的显式 opt-in 配置。不要修改 `UsageRepository` 的原计费语义或平台 schema marker。

**Interfaces:** 新 `verified_v1_fixed_test_usage(connection, *, owner_id: str, workflow_id: str, step_key: str, generation: int) -> WorkflowUsage | None` 只读同一 original connection。返回 `WorkflowUsage(0,0,True)` 表示 accounting-only proof；`None` 表示不能证明；结构损坏保留 cause 抛原 persistence error。

- [ ] **Step 1: 默认 False 参数先接线，不先改变行为。** exact bool 检查；`project_due -> _project` 是真实 consumer，不能只加未调用 helper。保持未 opt-in 默认 unknown，并记录第二轮行为 RED。
- [ ] **Step 2: 保存最小明确 completion marker。** 原 fixed-test branch 成功获得 delivery receipt 后，在现有 `workflow_test_finished` event payload 加入 `accounting_revision=1`、`accounting_kind='v1-fixed-test-no-provider'`、`provider_tokens=0`、`provider_requests=0`；remote 分支再保存原 deterministic command id。这些是新增字段，旧 event 不自动 backfill/信任。helper 必须和原固定 config/dispatch/receipt/evidence 一起验证 marker，不能接受普通用户提供的 event payload。
- [ ] **Step 3: 精确闭合 verifier。** `_require_v1`；唯一 registered `test`、exact fixed recipe/config、原 dispatch binding_run==child_request_id==Run、terminal Run/step、唯一 completion marker、exact report_hash/subject、原 `workflow_operations` test receipt、两份输出及对应 evidence 元数据一致。remote 必须原 authenticated succeeded command、exact deterministic ID/Run/action/manual_only、原 capability binding/args/result 相互匹配；缺任何关联返回 `None` 或 corruption error，不构造0。
- [ ] **Step 4: 不冒充物理停止 proof。** verifier 不写 capability/lease/root/command，不授予重跑，不调用 live Node/ArtifactStore。其 proof 限于已审查 v1 fixed worker 的平台 provider-broker usage；不注册为 DAG `FixedTestTerminalProof`。
- [ ] **Step 5: 不覆盖真正 ledger。** 原 `ledger_usage` 与 active usage reservations 先检查；存在任何 provider event/reservation，不采用 no-provider0，继续真实 ledger/unknown 语义。已有 charged>0、late event 或 marker 冲突不得减计数。用原 UsageRepository 的 dirty wake 路径和回归测试验证 late charge，而非停止监视后永远信0。
- [ ] **Step 6: 复用原 projection 写入。** helper 只返回 value；原 `_project` 更新原 reservation/revision/event/check row，幂等 tick 不新增事件/不重跑测试。`WorkflowBudgetService.tick` 实测消费；默认关闭及 v1-only 拒绝 DAG。

### Task 3: 负向/恢复矩阵与独立交付验收

**Files:** 上述测试；Root 更新原 workbench canonical 验收记录，本文不代写成功数字。

**Interfaces:** 消费 Task2 精确 verifier 与原 UsageRepository dirty wake；产生最小可交付的 accounting 改进及其局限。

- [ ] **Step 1: 加负向测试。** 保持 default-off unknown；旧 completion event（无 accounting marker）、错 recipe bool revision、错 Run/generation/command、unknown command、坏 nested result/report、缺 operation/evidence/output、provider pending、provider complete event、wrong owner/workspace 都不能零结算。schema-2 row 必须在 `_require_v1` 拒绝，不偷偷启用 DAG。
- [ ] **Step 2: 加幂等/晚到测试。** 两次 `WorkflowBudgetService.tick` 仅首次更新；原 remote pytest 调用计数始终1；删除一个真实证明字段再 tick 不能制造新证明。真实 late provider charge 通过原 dirty wake 被投影，保留或提升原 counters，不吞账、不写第二份 usage ledger。
- [ ] **Step 3: focused GREEN。** 运行 `python3 -m pytest tests/test_remote_workflow_test_execution.py tests/test_workflow_budget.py tests/test_workflow_test_execution.py -q`；记录实际 counts/skips。新失败逐项修复，不能靠放宽旧 missing-usage 断言通过。
- [ ] **Step 4: static review。** `git diff --check`；检查 default-off、唯一真实消费点、同 connection、无 provider/Node/artifact I/O、无 schema21/新 DAG positive target、编码无 BOM、未覆盖其他 worker diff。
- [ ] **Step 5: Root 决定集成。** 这个切片若 verifier 无法从原事实完成闭合，就保持 opt-in关闭并具体记录缺哪个字段；不要以普通 missing usage→0 的捷径交付。通过只表示 v1 accounting 可用，DAG release、Node physical qualification 和 reader21 仍未完成。

## 9. DAG 后续可验收顺序与退出门槛

按上游执行计划继续，先以本合同修订 shared fields，再由 Root 分配文件 owner：

1. Core owner 交付 pure exact codecs/context/proof 测试；Hub/Node/schema owners review 同一 field set，特别是 run_id=None 双端 guard、source alias 与 historical pins。
2. Original writer owner 交付同连接 admission 和单 extension association；保留 prepared-only 路径、全图全历史预算/occupancy；failure injection 不留 root/child/hold/dispatch 半成品。
3. Hub/Node owners 在原 `WorkflowDispatchService` → 原 command/outbox → NodeClient/first-claim/journal → 原固定 runner 上闭合 command binding、result、历史 source/publication。manual_only recovered missing command 为 unknown，不重发。
4. Physical owner 用独立已授权 Linux Node 完成资格、host/sibling/credential/network/limits/descendants 攻击测试、cancel/timeout/crash 的真实 closure；fixture launcher 仅标 plumbing。
5. Reader owner 同步 candidate21、exact extension、prepared/admitted 分类、whole-pair migration、明文/加密 backup、frozen restore；scope/history/hash/unknown 行为完整离线验证。
6. Root 从原 coordinator 跑单节点/双 independent ready nodes/历史 pin/pass/fail/cancel/lost receipt/crash/late generation/backup restore，确认唯一 pytest、无 provider Run/message、准确报告/evidence/proof、保守未知占位及幂等结算。缺任一项保持 gate关闭。

本次交付只新增此合同冻结文件并验证文档编码、链接、fences 和 whitespace。没有运行新 DAG executor、改 schema 或证明物理隔离；实施勾选框与 release gate 均保持未完成/关闭。

## 10. 上游 Task 1 纯合同实施证据（2026-12-03）

本节记录上游执行计划 Task 1 的纯合同切片，不是第 8 节 v1 projector Task 1 的验收。实施文件为 `fleet_core/workflow/dag_fixed_test_contract.py` 与 `tests/test_workflow_dag_fixed_test_contract.py`；codec 的最终字段、whole-envelope 与 Hub/Node 消费校验由 Root 单独审查。

- 真实 RED：新增测试最初因新 core 模块不存在而收集失败；随后逐字段测试暴露过 registration 非冻结嵌套形状、无效 fixture 资格关联、alias 异常类型与 timeout 边界问题。针对 parser 归一化曾运行 `python3 -m pytest tests/test_workflow_dag_fixed_test_contract.py -k parser_rejects -q`，得到 `4 failed, 90 deselected`；修正后同一 focused selector 现为 **7 passed, 92 deselected**，覆盖逆序 step/pin/evidence、整数 timestamp、额外 kind 与 context/input canonical round-trip。
- 历史 GREEN：早期最后一轮 `python3 -m pytest tests/test_workflow_dag_fixed_test_contract.py tests/test_remote_workflow_test_contract.py tests/test_remote_workflow_test_execution.py tests/test_remote_workflow_test_node.py -q` 得到 **184 passed in 14.70s**；本合同当时独立总数为 **99 passed**。这些数字只保留为历史范围，不能替代下方 2026-12-04 fresh 选择。
- 合同核对：registration 仅含第 3.1 节冻结平面字段，不含额外 `kind`、`requirements` 或预算嵌套对象；source input 使用 `reference`，历史 pin 使用包含 `ref_key` 的原 named-reference shape 并拒绝未知字段；unadmitted/admitted exact payload 不额外存派生 `producer_pins_digest`。admitted qualification hash、node/boot/physical key 与 snapshot 闭合，dispatch payload hash 必须等于 resolved digest。
- 负例质量：不使用递归 `dataclasses.asdict()` 重建 typed DTO；每组先用未改动的浅字段副本成功构造，再只修改目标字段，断言专用 `DagFixedTestContractError` 类型和确切 code。Node identifiers 复用原 `identifier` 控制字符 guard；超大 int timestamp、bool-as-int、NaN/Inf、非法 source receipt、重复/冲突 pins 均保守拒绝。
- Canonical 闭合：构造器可以归一化排序与 int timestamp；bytes parser 构造后必须重新编码并与原 bytes 完全相同，拒绝“合法 JSON 但归一化后身份不同”的快照。纯 frozen/slotted DTO 保留不可变嵌套值，未导入 Hub、SQLite 或 Node runtime。
- 未完成边界：没有注册正向 DAG target、写 admission/schema21、绑定真实 command、启动 runner、生成 Linux confinement 或 physical closure 证据。此切片不证明执行授权、物理隔离、terminal release 或 provider accounting；candidate reader21 与 DAG execution gate 保持未启用。本 worker 未 stage、commit 或 push。

### Root codec review repair — 2026-12-03

Independent review found four concrete contract gaps and Root added regression-first repairs:

- request construction and parsing now require `receive_receipt.input_alias == source_alias`;
- public result encode/parse requires the exact originating `DagFixedTestRequest`, so an otherwise self-consistent result cannot be consumed without request binding;
- malicious report source revisions are normalized to `DagFixedTestContractError` at the public boundary;
- the public result encoder is exercised against the real outer result-size limit, in addition to the private helper boundary.

The earlier review repair reported **103 passed** for the focused contract module and **188 passed in 13.52s** for the combined contract/remote execution/node selection. Those counts are historical and are superseded by the fresh scoped results below; the fixes remain pure contract work. The future Node `command_bindings` context/boot/physical association and the Hub receipt/Usage consumers remain unimplemented.

### Root review boundary follow-up — 2026-12-04

- `node_id` is now an explicit member of the schema-2 request `_REQUEST_FIELDS` exact key set. Request/result/executor/proof pure contracts associate it with the request identity; this does not authorize a Node, perform admission, authenticate a receipt, or wire DAG execution.
- Fresh scoped verification: `tests/test_workflow_dag_fixed_test_contract.py` plus `tests/test_fixed_test_result_codec.py` → **298 passed, 3 skipped**. The focused codec module contributes **81 passed**; the focused terminal proof module contributes **98 passed** in its own exact run. These matrices overlap where they exercise shared contract boundaries and must not be added together.
- The real outer 64 KiB envelope is covered: a legal payload at or below `65536` bytes encodes and parses, while a legal payload above `65536` bytes is rejected by both encode and parse. Missing outer request/result/context slots and a forged request supplied to result parsing remain regression-covered.
- These are pure codec/contract/verifier tests. No original authenticated command receipt writer, NodeJournal, `WorkflowBudgetRepository`, Usage settlement/projector, DAG admission/dispatch/execution, or live Node qualification consumes them. The v1 usage reader remains `None`-only, including marker-injected evidence; it cannot produce zero settlement.
- The Linux cgroup v2 controller plan is a process-domain slice only. It covers cgroup control/trampoline and claim/kill/closure foundations; it is not namespace, network, source-tree, disk, or full sandbox qualification, and it does not enable a gate. No fresh budget/cgroup all-green claim is made here.
