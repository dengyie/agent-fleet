# Agent Delegations Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking. The current user already authorized inline work and delegated subtasks; do not ask again. The root integrator owns commits and shared-file writes.

**Goal:** 在现有 Task、Agent 工具注册、Q/N 输入通道和 Artifact 权威上交付有向授权、有限预算、可恢复的 Agent 委派，并提供仅聚合元数据的 trace。

**Architecture:** G1 只解析不可信请求和验证由 source-owned reader 注入的可信上下文，不创建任务、不投递命令、不连接数据库。G2 在原 Task 数据库的一次 `BEGIN IMMEDIATE` 中冻结 grant、预留父预算、累计 trace 子节点并创建原 Task；G3 对 native 目标复用原 Q/N 执行槽和 Supervisor writer，以原 token 恢复跨库提交。G4 工具、HTTP 与 trace 仍调用原权威服务，不引入第二调度器或执行状态机。

**Tech Stack:** Python 3.10+、现有 SQLite Task/Supervisor stores、Flask、现有显式 tool registry、`fleet_core.workflow.contract_types.ArtifactReference`、pytest。所有新内容为 Fleet 原创；tarobird directed grant 只作为行为参考。

## Global Constraints

- 本计划实现 [G 子系统规格](../../development/agent-workbench/subsystems.md#g受控-agent-委派与统一-trace)，关联 [架构](../../development/agent-workbench/architecture.md)、[交付矩阵](../../development/agent-workbench/delivery.md) 与 [文档入口](../../development/agent-workbench/README.md)。仓库是工程合同的唯一维护源。
- 工作区为隔离分支 `codex/agent-workbench-prompt-queue`；受保护主 worktree 不修改。UTF-8 无 BOM；不 stage/commit 其他工作包内容。
- grant 是 `owner + source_agent_ref + target_agent_ref + workspace_scope + allowed_operation + revision + expires_at` 的有向边；同 owner、可读会话、网络成员均不是 grant。
- 模型的 `source_ref` 仅为待比对字段；`TrustedDelegationContext` 只能由 authenticated tool execution / source-owned reader 构造。Python 构造器不构成认证，HTTP/tool body 无可信上下文 parser，不得 `TrustedDelegationContext(**body)`。
- 根深度为 0；最多 3 条委派边。一个 trace 累计最多 16 个子任务，终止、取消或释放预算不归还此计数。当前路径出现同一 Agent 两次即拒绝。
- 预算使用非负、精确、安全整数 `max_tokens/max_model_requests/max_active_seconds`；模型 body 的 bool、float、字符串数字、负数、超过 `2**53-1` 均拒绝。请求 active seconds 必须大于 0；超过父剩余预算直接拒绝，不静默放大或截断。
- 请求 instruction 最多 2000 Unicode 字符和 8000 UTF-8 字节，匹配原 Task instruction 边界；最多 16 个 ArtifactRef。Artifact 使用原 typed id/SHA/size，另绑定 owner/workspace；不接受路径、任意 URL 或命令字段。
- 第一次创建冻结完整 grant 值及 revision、source/target authority revision、有效预算和请求 digest；派发前复验当前撤销、有效期、grant identity/revision 和父取消。新 grant revision 不自动替代旧授权。
- parent reply 是 original child → original parent 的专用操作，目标由持久原关系推导；不能修改 target，也不产生反向 delegation grant。
- trace 仅含 `trace_id,parent_ref,operation_ref,session_ref,command_id,artifact_refs`；无 instruction、token、path、凭据、transcript 或隐藏推理，也不决定执行或终止状态。
- 所有 gate 默认关闭；G1 不注册 route/tool、不新建 store、不迁移、不执行 Agent。只有纯合同验收不能称为完整 G 交付。

## Verified Existing Seams

| 原权威 / 文件 | 已核对行为 | G 的接法 |
|---|---|---|
| `hub/application/agent_session_service.py` | `available_tools` 按授权和已装配服务显式登记；`execute` 每次复验；不是任意 tool proxy | G4 增加独立 `agent.delegate`、`agent.reply_parent`，仅注入有效 trusted tool context 时可见；旧 session tools 原样保留 |
| `hub/platform/tool_broker.py`、`session_tools.py`、`hub/application/run_worker_service.py` | tool定义白名单和broker派发再次过滤；现有session调用只传owner/command，不含可信source Agent identity | G4必须从已claim原Run/Task注入source-bound context provider，不得从args或owner推断source；tool定义、broker和worker一起gate |
| `hub/infrastructure/task_repository.py:create_task(..., connection=...)` | 验证 caller-owned、same-main-database、foreign_keys、row_factory 和已开启 transaction；savepoint 不提前 commit | G2 预算预留、原 Task 创建、冻结关系在同一个原 Task DB writer transaction；不调用自拥有事务版本来伪造原子性 |
| `hub/application/task_service.py:create` | 原 machine/project/account 准入、idempotency 与审计 | G2 新服务复用该验证/注册来源，在同库创建前重复账户与目标策略；不允许模型给 machine/command/account |
| Task 当前存储 | 没有可直接复用的每父任务 token/request/active-seconds 委派账本 | G2 在原 Task DB 增加有限预算账户与 reservation；无 trusted finite root account 时 fail closed，不能当无限预算 |
| `hub/application/prompt_queue_service.py:submit/issue` | submit 冻结原队列请求，issue 在原 Supervisor writer 内复验 owner/account/target digest并发 `append_user_turn` | G3 native 委派只映射到原 prompt queue；原 Q dispatcher 负责推进和 completion；G 不直接调 supervisor/native protocol |
| `hub/infrastructure/prompt_queue_repository.py:_submit_in_transaction` | 只接受原受保护 writer；普通提交与 runtime_input_lanes 互斥；原非空 `pqi_ri_*` ID 隐式绕过lane | G3a1先改为私有typed exact rejected-N permit；普通非空ID不能豁免lane，保留原受保护writer |
| `hub/application/runner_service.py:94-98`、`hub/application/workbench_profile_service.py:198-212` | 原Runner lease和AGY Profile launch均在Task writer之前持有Supervisor/account writer | G3统一S→T，Task metadata reader复用Task fence的同一handle，不另开Task connection或协商WAL |
| `hub/infrastructure/runtime_input_repository.py` | Q/N 在原 Supervisor commands DB 共用 writer fence；与 Task DB 是两个文件 | 不宣称 native enqueue 与 Task 预算跨库原子；用原 token、持久 intent 和 receipt recovery，unknown 保留预算 |

## File Ownership and Delivery Phases

| 阶段 | 新文件 / 精确责任 | 共享改动（必须由 root 分配） |
|---|---|---|
| G1 | `fleet_core/delegation.py` strict requests/grant/budget/artifact/trace；`hub/domain/agent_delegation.py` trusted context、admission、dispatch revalidation、parent reply；`tests/test_agent_delegation.py`；本计划 | 无 |
| G2 | `hub/application/agent_delegation_service.py`；`hub/infrastructure/agent_delegation_repository.py`；`hub/infrastructure/agent_delegation_schema.py`；`tests/test_agent_delegation_repository.py`、`tests/test_agent_delegation_service.py` | 原 Task repository/schema startup validation、backup fingerprint；仅在 root 明确分配后修改。G2a 仅获准修改原 Task startup strict inspection 与 lease writer dispatch fence；不改 platform backup、Task 列或状态 |
| G2b | `hub/application/agent_delegation_service.py`；`hub/infrastructure/agent_delegation_runner_source.py`；`tests/test_agent_delegation_service.py`；本计划；G repository 的必要原connection参与/runner source seam | root在G2a提交 `1ef4268` 后授权。只做内部call-scoped runner adapter；不改auth、route、tool、composition、原Task/schema/G2a tests，不公开或启用委派执行能力 |
| G3 | `hub/application/agent_delegation_native.py`；`hub/infrastructure/agent_delegation_native_reader.py`；`tests/test_agent_delegation_native.py` | 原 Q dispatcher/service 的 source guard、typed association 和 receipt-only lookup；不新建 Q/N lane |
| G4 | `hub/http/agent_delegation_routes.py`；`hub/composition/agent_delegations.py`；`tests/test_agent_delegation_http.py`、`tests/test_agent_delegation_tools.py`、`tests/test_agent_delegation_trace.py` | config、routes、`agent_session_service.py`/`session_tools.py`/`tool_broker.py`/`run_worker_service.py` source-bound显式工具登记、metadata-only inbox/trace adapter |

## G1: Strict Pure Contract and Trusted Admission

**Public Interfaces:**

```python
# fleet_core/delegation.py
DelegationBudget(max_tokens: int, max_model_requests: int, max_active_seconds: int)
ScopedArtifactReference(owner_id: str, workspace_id: str, reference: ArtifactReference)
DelegationGrant(grant_id: str, owner_id: str, source_agent_ref: str,
    target_agent_ref: str, workspace_scope: str, allowed_operation: str,
    revision: int, expires_at: int)
parse_delegation_request(raw: object) -> DelegationRequest
parse_parent_reply(raw: object) -> ParentReplyRequest
parse_trace_link(raw: object) -> DelegationTraceLink

# hub/domain/agent_delegation.py
authorize_delegation(request: DelegationRequest, *, context: TrustedDelegationContext,
    target: RegisteredDelegationTarget, grant: DelegationGrant,
    revoked: bool, now: int) -> DelegationAdmission
revalidate_delegation(admission: DelegationAdmission, *,
    context: TrustedDelegationContext, target: RegisteredDelegationTarget,
    current_grant: DelegationGrant, revoked: bool, now: int) -> None
authorize_parent_reply(request: ParentReplyRequest, *,
    context: TrustedDelegationContext, binding: ParentReplyBinding) -> ParentReplyDestination
```

`DelegationRequest` 仅包含 `client_token,source_ref,target_ref,parent_task_ref,instruction,artifact_refs,max_budget`。`ParentReplyRequest` 仅包含 `client_token,delegation_ref,text,artifact_refs`；目标不在 body。`TrustedDelegationContext` 保存 authenticated owner/source/workspace/parent/trace/path、source authority revision、trace累计子数、父取消、当前预算和 source_authorized。`RegisteredDelegationTarget` 来源于可信 profile/注册实体，只暴露 registered agent ref、owner/workspace、kind、authority revision；不携带任意启动命令。

- [x] **Step 1: Write failing tests before the new modules.** 用固定 root/source/target/grant，先测试有效 admission；注入 `owner_id/source_authorized/grant/path/command` 到模型 body 必须拒绝。核心断言：

```python
assert admission.effective_budget == request.max_budget
assert admission.grant.revision == 7
assert admission.delivery_channel == "prompt_queue"
with pytest.raises(DelegationError, match="delegation_forbidden"):
    authorize_delegation(reverse_request, context=reverse_context,
        target=source_target, grant=forward_grant, revoked=False, now=100)
```

- [x] **Step 2: Run the new suite and retain the RED output.**

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_agent_delegation.py -q -p no:cacheprovider --tb=short
```

Expected: collection fails for absent `fleet_core.delegation` / `hub.domain.agent_delegation`, before any implementation.

- [x] **Step 3: Implement strict core values and pure Hub policy.** Exact `type(x) is int/bool/str/list/dict` 验证，body 字段集合完全相同，原 typed ArtifactRef parser 校验 SHA/id/size；constructor 同样校验以拒绝绕过 parser 的 malformed dataclass。trusted context 没有 public parser。grant expiry 为 epoch秒整数且 `now < expires_at`；dispatch 必须与首次冻结 grant 完全相等，不仅比较 revision。`delivery_channel` 只能是 `task` 或 `prompt_queue`，不能请求 direct steer/control。
- [x] **Step 4: Exercise the complete negative matrix and original Q/N regression.** 双向权限、owner/source/target/workspace/op、expired/revoked/revision漂移、source/target authority revision、父取消、16/17子、3/4深度、路径循环、预算各维度、bool/float/超大整数、artifact path/SHA/scope/重复、reply不能改target、trace不能当authority；freeze request digest 不随字典键序变化。
- [x] **Step 5: Root checkpoint only after fresh evidence and SHA freeze.** G1 worker不得stage/commit。root审核这四个文件后单独checkpoint；G1不宣称G2–G4可用。

## G2: Original Task-DB Grants, Budget and Child Creation

**Data:** 在原 Task DB 增加 `agent_delegation_grants`（完整方向键、revision/expiry/revoked）；`agent_delegations`（owner/source/parent/token唯一、request_digest、grant_snapshot、target/source revision、parent/child/trace、effective_budget、原Task/queue refs）；`agent_delegation_budget_accounts`（finite limit、spent、held）；`agent_delegation_reservations`（operation唯一、每维预留/结算、original evidence ref）；`agent_delegation_trace_totals`（trace累计children，0..16）。instruction复用原Task正文或原Q加密正文，不在trace复制。

**Migration:** `task_repository_meta` 独立 `agent_delegation_schema=1`、`agent_delegation_min_reader=1`；显式migration gate与整Task DB快照；关闭route不绕过未知/残缺schema reader检查。失败rollback同一transaction；不分配新全局DB版本，不删除既有Task。

**Service contract:**

G2b 实际内部接口如下；G4未来的tool/HTTP入口必须等待真正的source绑定和执行准入，不能把下列adapter公开为普通owner API。

```python
# Fixed internal adapter: original runner credential is extracted per call.
TaskRunnerDelegationAdapter(service)
    .submit(raw_request, *, attempt_ref, nonce)  # (original receipt, created)
    .find_original(client_token, *, attempt_ref, nonce)  # receipt | None

# These are private writer participants, not caller authentication interfaces.
AgentDelegationService(repository, task_repository)
    ._submit_in_transaction(request, *, source, connection)
    ._find_in_transaction(client_token, *, source, connection)

# Only repository-owned, live, same-main-Task writer connections participate.
AgentDelegationRepository.submit_task(request, *, source, task_repository, connection=None)
AgentDelegationRepository.find_original_token(client_token, *, source, connection=None)
```

adapter不接收owner/machine/source/context，也不发行可跨request保存的认证handle；只有方法调用内复用原 `hub.auth.extract_runner_identity()`。transport的attempt/nonce独立于模型body；source由同一原Task writer查回owner/agent/scope。初次与提交前再次检查原Task当前attempt/machine/state/Task expiry、原lease nonce/expiry；child还必须匹配真正的 `dispatched_attempt_ref`，root必须已有可信初始化scope。无request/普通operator/平台Run claim/DTO均unsupported。原source取消或lease过期后此runner通道读取同样拒绝；内部G2a receipt恢复方法的语义不因此改写。

`find_original_token` 在原owner/source/parent/token作用域只读receipt，既不带整body也不做grant重新admission/reserve/派发；完整body重复提交保留digest冲突检测。参与接口验证原repo事务所有权、same main file、无ATTACH、active writer、foreign_keys、Row/autocommit；私有token只表示事务所有权，不构成Python安全隔离。参与失败rollback自己的savepoint，不提交/关闭外层writer，原Task创建observer继续受原 `_task_insertion` authorizer保护。锁顺序是原credential验证 → 单Task writer → 无其他库；不在Task writer内调用自有事务服务或网络/Artifact/account操作。

G2b不增加root初始化HTTP/tool接口，内部 `register_agent/initialize_root` 仍只能由可信注册路径调用；不能从原owner或caller DTO创建root。父回复、trace聚合、profile/account准入、节点实际硬预算与exact usage settlement仍未交付。

- [x] **Step 1: RED transactional tests.** 两个SQLite连接同时争抢父预算/第16个trace名额；一个预算余额只能产生一个child；强制 `create_task`、grant冻结或reservation插入异常，所有新rows和原Task一起rollback。另覆盖同token竞态、未知结果保留、startup partial/future拒绝、整库备份回滚。
- [x] **Step 2: Implement one same-DB transaction.** G2a 已实现 `BEGIN IMMEDIATE` → receipt-first source/parent/token → 从原TaskDB重读scope、有限预算、grant、当前注册source/target和取消 → `authorize_delegation` → conditional预算预留与trace累计 → `tasks.create_task(...,connection=conn)` → 冻结admission/child关系/receipt/reservation → commit。任何原准入失败不写预算；无root预算账户fail closed。Artifact refs 因尚无原 Artifact ownership/bytes adapter 而明确拒绝；native kind 明确不支持。

```sql
UPDATE agent_delegation_budget_accounts
SET held_tokens=held_tokens+:tokens, held_requests=held_requests+:requests,
    held_seconds=held_seconds+:seconds
WHERE parent_task_ref=:parent AND owner_id=:owner
  AND limit_tokens-spent_tokens-held_tokens>=:tokens
  AND limit_requests-spent_requests-held_requests>=:requests
  AND limit_seconds-spent_seconds-held_seconds>=:seconds;
```

每个整数必须先经G1精确值验证；rowcount不为1则整个transaction拒绝。Trace累计计数同样condition `<16`，不依据客户端children值；G1快照只是事务内重读后使用的pure判定。

- [ ] **Step 3: Add current revoke/expiry/cancel fence at dispatch.** G2a 已将当前grant/revision/expiry/source/target/parent/trace/path/reservation复验接入原 `lease_task` 同一 `BEGIN IMMEDIATE`，并记录唯一原 `dispatched_attempt_ref`。未安装G保留原 `ORDER BY created_at LIMIT 1`；已安装G按 `(created_at,task_id)` keyset轮转，每machine在原 `task_repository_meta` 的 `task_lease_scan_v1:<sha256(machine)>` 保存调度游标，每poll最多32个候选及32次G fence，最多wrap一次且同poll不重复。游标在领取成功和全被拒返回None时均随原writer提交；坏游标重置，不能产生授权。固定有限队列的连续被拒页每poll推进32，普通Task最终可达；中间成功领取会提前结束本poll但仍推进游标，不承诺普通Task首次poll就越过任意多坏child，也不承诺持续无限插入下的固定延迟。候选SQL的原gate/account过滤和同timestamp排序仍可能读取更多索引行，32上限约束候选数与昂贵G授权复验次数，不等同于整个SQLite查询恒定工作量。撤销与领取由Task writer线性化：领取先提交即视为已开始，后续撤销不回写既成事实。剩余G2工作：service admission、原取消fanout和更高层派发/恢复语义。
- [ ] **Step 4: Settle with original evidence once.** exact原Task terminal usage完成才把held转spent并归还未使用额度；proved-unstarted可全额释放；unknown/仅accepted/网络超时不能释放。每operation唯一settlement receipt，重复终止不增减账本。
- [ ] **Step 5: Run G2 and old Task suite.** `tests/test_agent_delegation_repository.py`、`test_agent_delegation_service.py`、原`test_task_store.py`/`test_task_api.py`/`test_task_schema_migration.py`、provider account与profile launch回归；fresh证据记录后root checkpoint。

## G3: Native Delivery Through Original Q/N Lane

Task DB 与 Supervisor commands DB 是不同文件，禁止宣称跨文件原子事务或通过ATTACH伪造same-main-DB参与。

G3a分步执行见 [Delegation Queue Foundation Implementation Plan](2026-12-03-delegation-queue-foundation.md)。G3a1只交付原N fallback permit隔离、Task same-handle metadata reader和原Q transaction resource lifetime；不启用native delegation、不新增未消费G association/schema、不修改G2c预算。G3a2再实现typed association、immutable G正文和metadata-only receipt lookup。

- [ ] **Step 1: RED original-lane and revoke race tests.** native已有steer/interrupt/unknown lane时委派不得创建第二writer；Q已有pending时仍遵守队头。grant在intent后、queue提交前、promotion前撤销必须不产生原command。崩溃点覆盖Q提交成功/Task receipt未写和command签名成功/返回丢失。
- [ ] **Step 2: Persist intent and budget first.** G2在原Task DB提交finite reservation与stable native delivery token，目标固定注册session。随后仅调用原Q受保护的delegation association接口，正文经过原Q加密/配额/互斥检查；不直接insert queue rows，不调用`SessionService.control`绕开Q。
- [ ] **Step 3: Add source guard to original Q dispatcher, retaining its authority.** 原Q writer先取得Supervisor commands DB writer S；仅对实际队头的持久delegation association，再取得Task grant fence T。统一锁序为 **原Supervisor writer S → Task DB grant fence T**，与既有Runner lease和AGY Profile launch一致，禁止T→S。source-owned reader在同一T handle内复验frozen admission、target、当前时间、grant/parent/cancel状态；T持续到S已commit或rollback并close后才释放。原Q issue在fence内签原command；撤销先取得T则issue读到新状态而阻止签名，issue先取得T则撤销等到S transaction结束。S已commit后的resource释放异常必须返回明确committed/unknown状态，不能伪称rollback。普通Q无association时不取T，Q/N现有路径不改，不为G建新dispatcher。若seam未闭环，native delegation保持unsupported，不能用一次提交前read代替撤销竞态证据。
- [ ] **Step 4: Recover only original token.** Q提交成功但Task关联receipt丢失，读取原Q operation证明并补元数据；不能再submit新token、换节点或重发运行。command unknown保持原预算/trace关系，不自动steer或fallback。Q/N既有fallback继续需要用户明确操作和原状态证明。
- [ ] **Step 5: Recheck revoke at command issuance, not merely queue save.** 已排队但尚未签command的child可因撤销/父取消被阻止，使用原Q取消动作；签command后发生撤销只请求原command cancellation并保留实际终止证据。不同phase的线性化点和已开始副作用在API中明确返回。
- [ ] **Step 6: Fresh original Q/N suite and native fixture.** 原`test_prompt_queue_lane`、`test_prompt_queue_authority`、`test_prompt_queue_repository`、`test_runtime_input_*`、`test_native_input_control`全部回归；真实family/OS未验收的目标仍unsupported。root单独checkpointG3，不扩展未知引擎能力。

## G4: Explicit Tools, HTTP, Reply and Metadata Trace

- [ ] **Step 1: RED registration and forbidden body tests.** gate关闭时无route/tool/store；普通owner身份不获得native权限；工具body伪造source/owner/target命令字段在调用repository前拒绝；没有source-owned trusted tool context不提供`agent.delegate`。
- [ ] **Step 2: Explicit registry only.** `AgentSessionService.available_tools` 仅在delegation服务和可信source context factory均就绪时登记`agent.delegate`/`agent.reply_parent`；`execute`重读原source权限。`session_tools.py`和`ToolBroker`同步固定工具白名单，`run_worker_service.py`从已claim的原Run/Task构造source-bound provider；现有owner/command字段不足以认证source，缺provider时不提供委派工具。HTTP `POST /api/agent-delegations`调用相同service；客户端不得提交trusted fields。精确字段集合使用G1 parser，不做任意tool名称转发。
- [ ] **Step 3: Owner/source-scoped lookup.** `GET /api/agent-delegations/operations?client_token=...`带原parent/source authenticated scope，只回原receipt和opaque refs，绝不补发。token冲突409，跨owner/trace未授权404，partial source明确partial。
- [ ] **Step 4: Parent reply.** POST专用`reply_parent`只收`client_token,delegation_ref,text,artifact_refs`。从原child关系取得parent，`authorize_parent_reply`检查当前child身份/owner/workspace/parent取消；回复走parent原输入通道。回复成功不写新grant，也不允许reverse `agent.delegate`。
- [ ] **Step 5: Trace aggregation.** `GET /api/agent-traces/<opaque>`每页最多32个metadata links；逐source授权，不扫描正文；source不可读时隐藏该link/标partial。trace不推断Task/Session/Command成功，link点击复验原source。任意trace DTO回传给tool不能形成认证上下文。
- [ ] **Step 6: Failure/recovery/UI evidence.** 丢响应只GET原receipt；父取消fanout有界16并调用原各source取消；混合Task/native失败不伪造整体原子完成。所有gate独立回滚，关闭G保留原children状态与账本、Q/N继续能读原receipt。

## Required Verification and Evidence Boundaries

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_agent_delegation.py -q -p no:cacheprovider --tb=short
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_agent_delegation.py tests/test_prompt_queue_contract.py tests/test_prompt_queue_lane.py tests/test_native_input_control.py tests/test_workflow_contract.py -q -p no:cacheprovider --tb=short
ruff check fleet_core/delegation.py hub/domain/agent_delegation.py tests/test_agent_delegation.py
git diff --check -- fleet_core/delegation.py hub/domain/agent_delegation.py tests/test_agent_delegation.py docs/superpowers/plans/2026-12-02-agent-delegations.md
```

G1还须用`ast.parse(...,feature_version=(3,10))`检查三个Python文件并验证UTF-8/BOM。后续G2–G4命令必须对应实际新增文件，不能把本pure suite计数称为跨节点恢复/真实运行验收。

## Self-Review and Current Delivery Boundary

- 有向grant、固定请求、可信source、注册target、原typed artifact、预算/深度/trace计数/路径循环、专用parent reply、metadata-only trace均映射到G1合同和负测。
- 同库预算原子性、trace累计数、撤销与终止结算属于G2；source上下文类型不能取代原库重读。
- native Q/N互斥、跨库intent/receipt恢复和late revoke持锁顺序属于G3；未通过之前G1/G2不得公开native delegation。
- tool/HTTP gate、source授权与trace分页属于G4；没有显式装配不注册工具。
- 本次worker只交付G1和本计划。root负责将此计划挂载回仓库文档入口/交付登记；知识库现有工作台入口已指向仓库唯一维护源，本worker不修改vault或其他工作包索引。

## G1 root checkpoint evidence / 2026-12-02

- Root reviewed the pure request/grant/artifact/trace contract and trusted admission/revalidation boundary; no route, tool, database or execution is registered by G1.
- Fresh root command from Required Verification returned **360 passed in 2.47s** across G1, original Q/N lane and Workflow contracts. The broader C/D/G/O root regression returned **592 passed in 22.11s**; overlapping test counts are not additive.
- Ruff CI rules plus UP (retaining Python 3.10-compatible timezone APIs), Python 3.10 AST and UTF-8/no-BOM checks passed. Root independently computed the four-file freeze hashes before this evidence update.
- G2–G4 remain incomplete; pure admission does not reserve budget, authenticate tool input, create a child or dispatch a native command.

## G2a original Task-DB foundation evidence / 2026-12-02

- G2a is a bounded storage foundation only. No HTTP/tool/service composition, profile admission, native Q/N writer, original Artifact store adapter, actual usage settlement, or second scheduler is delivered.
- The optional schema has its own strict `agent_delegation_schema` and `agent_delegation_min_reader` markers and full sqlite object SQL fingerprint. Task startup checks it before base DDL even when delegation is disabled. Explicit migration takes an integrity- and FK-checked whole `fleet.db` backup with SHA-256 manifest first; interrupted DDL rolls back while retaining the backup. Existing Task columns/state are untouched.
- A trusted internal registration/root initializer binds finite immutable budget to an existing original Task attempt. Submission reloads source lease, parent/ancestor cancellation, source and target revisions/registration, directional grant/revocation/expiry, budget, depth/cycle and trace count from the original Task DB under one writer transaction. It reserves budget and the cumulative child slot, creates the original Task through `create_task(connection=conn)`, and stores the frozen relationship/receipt in that same commit. No finite account fails closed; duplicate receipt lookup precedes mutable admission; request digest changes conflict.
- Original `lease_task` revalidates frozen authority in its own Task writer and records the exact claimed attempt. Installed G uses a per-machine persisted keyset cursor with at most 32 candidates/fence checks per poll, one non-repeating wrap, and advancement even when every checked child is blocked. This bounds the expensive G checks while preserving finite-queue fairness for ordinary work; it does not promise an immediate bypass of arbitrarily many blocked children or constant total SQL cost. Uninstalled G keeps the original `LIMIT 1`. Grant revoke and lease acquisition are serialized by this original writer. The receipt's `child_attempt_ref` is the initial queued snapshot; runtime source credentials must use the original current Task/lease and actual `dispatched_attempt_ref`, which rotates at lease acquisition. Unknown/leased/terminal tasks retain the reservation. Release is allowed once only when the original Task proves cancelled-before-any-lease/result and the child has no held/spent descendants; the trace child count never decreases.
- Root review found the first G2a dispatch loop could perform unbounded G checks under the original Task writer. New RED evidence reproduced 71/35/40 checks for queues larger than 32 and the missing old-store `LIMIT 1`; the bounded cursor fix then passed real revoked-child, same-timestamp, restart, machine-isolation, wrap, newly inserted ordinary-work, malformed-hint and concurrent unique-lease cases. The cursor is a scheduling hint with bounded decoding, not source authentication or an authority cache.
- Fresh focused delegation repository suite after the bounded-scan correction: **78 passed in 1.78s**. Combined delegation/G1, original Task store/schema/init/cancellation, handoff, provider accounts, Agent Profile, original Q/N and Workflow contracts: **1011 passed in 9.98s**. CI Ruff safety/unused-import rules plus UP, Python 3.10 AST, UTF-8/no-BOM, whitespace and `git diff --check` passed. Root review remains the G2a integration checkpoint.

### G2a root integration verification

Root independently recomputed all five frozen SHA256 values, reviewed the same-writer child insertion and bounded original lease scan, and ran the following fresh command:

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_agent_delegation_repository.py tests/test_agent_delegation.py tests/test_task_store.py tests/test_task_schema_migration.py tests/test_task_database_initialization.py tests/test_task_cancel_races.py tests/test_task_cancel_supervisor.py tests/test_handoff.py tests/test_provider_account_binding.py tests/test_agent_profile_repository.py tests/test_agent_profile_admission.py tests/test_agent_profiles.py tests/test_prompt_queue_contract.py tests/test_prompt_queue_lane.py tests/test_prompt_queue_authority.py tests/test_native_input_control.py tests/test_runtime_input_contract.py tests/test_runtime_input_lane.py tests/test_runtime_input_service.py tests/test_runtime_input_repository.py tests/test_workflow_contract.py -q -p no:cacheprovider --tb=short
```

**1011 passed in 9.83s**; `/tmp/agent-fleet-g2a-root-final.log`. CI Ruff plus UP, Python3.10 AST, UTF-8/no BOM and diff checks passed. This remains an internal storage checkpoint; authenticated runner service, runtime hard budgets, actual usage settlement, public tools and native delivery are not enabled.

## G2b internal runner source evidence / 2026-12-02

- RED: the new `tests/test_agent_delegation_service.py` failed collection with `ModuleNotFoundError: hub.application.agent_delegation_service` before implementation. The first source-adapter implementation passed 42 cases, then coverage expanded to 61 cases, including per-call original credentials, original `require_runner` compatibility, operator/forged Flask identity rejection, source machine/attempt/nonce/state/Task and lease expiry, trusted root scope, delegated-child actual dispatched attempt and final dispatch binding recheck, source/owner/parent token lookup isolation, credential rotation, final source recheck rollback and cancellation serialization.
- The fixed call-scoped adapter owns no authentication registry, route, tool or process. It derives source only after original credentials and an original Task writer are held. Source checks run before work and immediately before commit, so wall-clock expiry or an unexpected in-transaction binding change rolls back new child/trace/reservation together. No platform Run-to-Task link exists; the main assistant still cannot acquire a source from owner/workspace/command/config fields.
- Repository connection participation uses the same original Task file/writer and the original Task creation savepoint/observer guard. Tests reject raw, foreign-repository, closed, read-only, attached and configuration-changed handles; an observed second Task connection fails the test. A caught participant failure preserves outer work while rolling back the participant's child/trace/held changes. Concurrent same-token calls return one original receipt, and original Task cancellation waits for this writer before blocking later runner calls.
- Fresh expanded G matrix: **1072 passed in 12.03s**. The original G2a/G1, Task store/schema/init/cancellation, handoff, provider accounts, Agent Profile, Q/N and Workflow command now adds the 61-case internal source suite:

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_agent_delegation_service.py tests/test_agent_delegation_repository.py tests/test_agent_delegation.py tests/test_task_store.py tests/test_task_schema_migration.py tests/test_task_database_initialization.py tests/test_task_cancel_races.py tests/test_task_cancel_supervisor.py tests/test_handoff.py tests/test_provider_account_binding.py tests/test_agent_profile_repository.py tests/test_agent_profile_admission.py tests/test_agent_profiles.py tests/test_prompt_queue_contract.py tests/test_prompt_queue_lane.py tests/test_prompt_queue_authority.py tests/test_native_input_control.py tests/test_runtime_input_contract.py tests/test_runtime_input_lane.py tests/test_runtime_input_service.py tests/test_runtime_input_repository.py tests/test_workflow_contract.py -q -p no:cacheprovider --tb=short
```

- Original credential/Run/source regression: `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_auth_matrix.py tests/test_platform_run_worker.py tests/test_workflow_runner_source.py -q -p no:cacheprovider --tb=short` returned **78 passed in 11.26s**. CI Ruff `E9,F63,F7,F82,F401,UP`, Python 3.10 AST, UTF-8/no-BOM, trailing whitespace and `git diff --check` passed for this slice.

- This remains an internal source/transaction checkpoint. `agent-runner` currently has a process timeout but no authoritative per-delegation token/request enforcement. Native runtime token checks occur after the provider response, and its provider retry loop can issue multiple physical requests per logical step; there is no durable original Task usage association. Finite reservation is not execution hard enforcement or actual spend. No route/tool/composition is registered, and no production runner gateway calls this adapter until real profile/account and hard-budget admission exist.

### G2b root integration verification

Root independently matched all five frozen SHA256 values and reviewed call-scoped original runner authentication, source derivation/final recheck, original writer participation and participant savepoint rollback. Running the expanded G command above together with `tests/test_auth_matrix.py tests/test_platform_run_worker.py tests/test_workflow_runner_source.py` returned **1150 passed in21.79s**, log `/tmp/agent-fleet-g2b-root-final.log`. CI Ruff plus UP, Python3.10 AST, UTF-8/no-BOM and exact-file diff checks passed. This does not prove runtime hard budgets, actual usage settlement, public delegation tools or native delivery.
