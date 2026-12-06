# Engine Health Explanation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 为 S 子系统建立严格的引擎健康合同、确定性候选解释、原 platform DB 中的认证观测与原子 admission，并分阶段接入独立生产账号 authority、认证上报 HTTP 和只读注册解释。

**Architecture:** `fleet_core/engine_health.py` 只处理受限事实和纯函数排序。S1 checkpoint `7aa756f` 完成严格合同；S2 `bcacd9d` 完成原 DB 健康存储和原 writer admission adapter；S3 `1b951bf` 接入原 AGY 账号 ready/revision/fence，并让原 Workflow reader 识别已安装 health schema。S4 新增独立 HTTP blueprint 与 wire helper，由总控负责 shared config/routes/workflows 接线。现有 owner/workspace/template/residency/capability/freshness 判断仍是权威，新增健康层只能收紧候选。

**Tech Stack:** Python 3.10+ 标准库、frozen dataclasses、精确 `Fraction` 比较、pytest；无新增依赖。

## Global Constraints

- 规格入口：[S：原生引擎健康、账号额度与可解释选机](../../development/agent-workbench/subsystems.md#s原生引擎健康账号额度与可解释选机)；工作台入口：[文档索引](../../development/agent-workbench/README.md)。本文件逐阶段登记 S1–S4 合同、接点与证据，解释页、真实账户/节点采集和端到端部署仍须独立验收，不能当作整项 S 已实现。
- 只在 `codex/agent-workbench-prompt-queue` 隔离分支开发；所有代码、测试、文档为 UTF-8 无 BOM；由总控 review 后精确提交。
- 节点健康事实不能授予 owner、workspace、template、residency、capability 或 account 权限。不同 owner 的解释隐藏 node/account ID。
- 不读取真实账号、文件凭证、原始账单、OAuth 状态或任意探测 URL；不发网络请求、模型请求或 OAuth。纯 core 不 import `tools`、Flask、数据库或系统时钟；S2 storage adapter 仅操作原 platform/Workflow DB。
- quota 仅 `ok|warning|blocked|unknown`；`unknown` 不是无限额度。blocked 始终排除；unknown 默认拒绝自动候选，仅精确人工目标且明确确认未知时作提案。
- `reset_at` 仅供显示；即使本地时间越过该时间，blocked/unknown 也不能自行变成可用。
- 所有选择都是 proposal。S1 不 reserve、不派发、不改变既有会话账号，不宣称读快照与未来写事务原子。
- S1/S2 保持原自动路由与 HTTP；S3 增加原账号 fence adapter；S4 才授权独立 HTTP/composition helper，总控单独修改 shared bootstrap/config/routes。四 gate 默认 false，不互相开启。

## S1 File Ownership (Historical Checkpoint)

| 文件 | 本阶段责任 |
|---|---|
| `fleet_core/engine_health.py` | 纯 v1 观测解析、可信内部 DTO、固定原因码、确定性候选解释 |
| `tests/test_engine_health.py` | 严格字段、旧节点、账号/boot/freshness、quota、排序、隐私与有界输入 |
| `docs/superpowers/plans/2026-12-02-engine-health.md` | 本执行计划、接口与阶段边界 |
| `hub/application/capability_router.py` | 仅只读参考；本阶段不修改 |
| `hub/infrastructure/capability_repository.py` | 仅只读参考；未来原子 reserve 的原权威，不修改 |
| `hub/infrastructure/provider_account_repository.py` | 仅只读参考；原账号 ready/fence 的权威，不修改 |
| 工作台索引、`subsystems.md`、`delivery.md`、`references.md` | 总控在集成 checkpoint 时挂接本计划及验证证据，避免多个 agent 并写 |

## Existing Authority Recon

- `capability_router._authority/_implementation/_evaluate` 按原授权、能力、资源与 Hub 接收时间检查候选；`select_target` 只返回提案，foreign owner 的 exclusion 已隐藏节点 ID。
- `CapabilityRepository._select` 在 owner-scoped SQL 中构造 `AuthorizedNode`，held/isolated reservations 属原物理资源；`admit` 在原 Workflow 事务内重选、复验并 reserve。S1 不另建 reservation 或旁路 `_select`。
- `ProviderAccountRepository.assert_ready_readonly` 只读核对精确 actor/machine/account；`task_admission` 在 writer fence 下复验 revision、enabled、ready。健康上报中的 auth_state 不替代它们。该原 provider store 主要服务 AGY，不能从新增通用 DTO 推导其他 family 已具备账号权威 adapter。
- 旧节点无健康字段时继续使用既有 offer 合同。未来解释 adapter 显示 `engine_health_missing`；不能把缺字段的旧节点回填为 quota ok，也不能在 S1 改变旧路由行为。

## Wire and Internal Interfaces

节点 wire 是一个严格 dict，必填 `schema_version:1, family, account_ref, observed_at, boot_id, auth_state, health_state, quota_state, active_slots, capacity`，仅 `reset_at` 可省略。额外字段（包括 owner、priority、token、email、URL、余额、revision）拒绝。

- family 必须是当前 `agent_profiles.EXECUTABLE_AGENT_TYPES` 的 canonical 名称，不接受 alias 或未知 family。
- account_ref 是 1–128 字符不透明 ASCII 引用，只接受字母、数字、`_`、`-`；不接受邮箱、路径或 URL。引用的签发与反查仍由可信账号 adapter 完成，词法校验不证明所有权。
- boot_id 是 1–128 字符的受限 ASCII 标识；不接受 URL/路径。
- observed_at/reset_at 是真实有效的 UTC `YYYY-MM-DDTHH:MM:SS[.ffffff]Z` 字符串；reset_at 若出现必须非 null。
- auth 为 `ready|signed_out|expired|unknown`；health 为 `healthy|degraded|unhealthy|unknown`；quota 为上述四态。不能归一化未知状态为 ready/healthy/ok。
- active_slots/capacity 为严格 int 0–1024，bool 不接受。允许 active_slots 超过 capacity 以表达过载；解释时排除。
- Hub 可信接收元数据 `revision` 为 canonical positive decimal string、小于 `2**53`；`received_s` 是有限非负 epoch 秒。两者不接受节点 wire 注入。

公开 Python 合同：

```python
parse_engine_account_health(raw: object) -> EngineAccountHealthV1

EngineAccountHealthV1(
    family, account_ref, observed_at, boot_id, auth_state, health_state,
    quota_state, active_slots, capacity, reset_at=None,
)
# .payload() -> strict wire dict; .digest -> canonical SHA-256

EngineHealthObservation(health, revision, received_s)
# .digest binds the exact health payload plus trusted revision/received_s

EngineHealthCandidate(
    owner_id, node_id, family, account_ref, current_boot_id, policy_priority,
    held_slots, capacity_limit, account_ready, observation, base_reason_code='',
)
# Trusted in-process DTO only; never parse this shape from an HTTP/node body.

explain_engine_candidates(
    owner_id, family, candidates, *, now, freshness_seconds=120,
    manual_target=None, acknowledge_unknown_quota=False,
) -> EngineHealthExplanation
# manual_target is exactly (node_id, account_ref), never a wildcard.
# Result: ordered .proposals, sorted .exclusions, .selected first proposal or None.
```

`base_reason_code` 必须是原 capability router 的固定 exclusion code 或空字符串；非空原拒绝原因直接保留。调用方必须先取得原准入，不可将健康检查结果反过来授权候选。`account_ready` 是可信 adapter 对精确当前账号的独立布尔结论，不能直接复制 health.auth_state。

每个 proposal 固定携带 node/account/family、观测 revision/digest、priority、held_slots、effective capacity、Hub received_s、quota_state 和未知额度确认布尔值；无正文、任意 message 或 credentials。每个 exclusion 仅携带可见 node/account 及固定 reason_code；foreign owner 的两个引用均为 null。

## Deterministic Explanation Rules

1. foreign owner 优先隐藏并返回 `owner_forbidden`；之后保留原 base exclusion，再检查所需 family、精确 manual target 和可信 account_ready。
2. 缺少观测为 `engine_health_missing`；观测 family/account 不匹配为固定 mismatch；报告 boot 不同于可信 current_boot_id 为 `engine_health_boot_mismatch`。
3. 只用 `0 <= now-received_s <= freshness_seconds` 判断新鲜度，默认 120 秒、允许范围 `(0,3600]`。节点 observed_at 不能延长有效期；未来 Hub received_s 也视为 stale。
4. auth 非 ready、health 非 healthy、quota blocked、未明确确认的 unknown 分别排除；越过 reset_at 不改变该决策。
5. effective capacity 为 `min(original capacity_limit, health.capacity)`；`original held_slots + reported active_slots >= effective capacity` 则容量耗尽。S2 纠正 S1 的 max 假设：没有同批 watermark 时不能证明重叠，故保守相加；可能暂时少用容量，但不会隐去新增、尚未反映在节点报告中的 reservation。
6. 合格候选按 `(policy_priority, quota ok/warning/人工unknown, Fraction(held_slots, effective_capacity), -received_s, node_id, account_ref)` 排序。Fraction 避免浮点比例误排；账号引用只用于同节点多个账号的稳定最终兜底。
7. 候选上限 256；输入必须 tuple；重复 owner/node/family/account 拒绝；输出排序对输入排列不敏感。每候选仅一个固定排除原因，无异常原文或用户可控原因文本。

## Task 1: Strict Observation Contract

**Files:** Create `fleet_core/engine_health.py`; create `tests/test_engine_health.py`.

**Consumes:** `agent_profiles.EXECUTABLE_AGENT_TYPES`；S 规格。

**Produces:** `EngineAccountHealthV1`、`parse_engine_account_health`、trusted `EngineHealthObservation`。

- [x] 添加严格往返测试，固定如下合法例子；对 extra/missing、schema bool/future、未知状态/family、邮箱/URL/path、时区偏移、无效日期、bool/浮点 slots、越界容量、null reset 分别断言固定解析错误。

  ```python
  raw = {'schema_version': 1, 'family': 'codex', 'account_ref': 'account_a',
         'observed_at': '2026-12-02T00:00:00Z', 'boot_id': 'boot_a',
         'auth_state': 'ready', 'health_state': 'healthy', 'quota_state': 'ok',
         'active_slots': 0, 'capacity': 2}
  assert parse_engine_account_health(raw).payload() == raw
  ```

- [x] RED：执行 `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_engine_health.py -q -p no:cacheprovider --tb=short`，确认新模块/API 尚不存在时失败。
- [x] 用 frozen dataclasses、strict type/field allowlist、UTC calendar validation 和 canonical JSON SHA-256 实现上述合同；不添加数据库/网络/时钟依赖。
- [x] GREEN：重跑同一命令；revision/received_s 的边界和 digest 变化均有断言。
- [ ] 总控独立 review 后精确 checkpoint；子 agent 不 stage/commit。

## Task 2: Pure Explanation and Stable Ranking

**Files:** Update `fleet_core/engine_health.py`; update `tests/test_engine_health.py`.

**Consumes:** Task 1 DTO；可信原准入/base reason、精确账号 ready 和当前 boot/capacity/held slots。

**Produces:** `EngineHealthCandidate`、proposal/exclusion/result DTO 和 `explain_engine_candidates`。

- [x] 先写缺观测、原拒绝不可翻转、foreign owner 引用全隐藏、账号 nonready/auth expired、boot 切换、Hub freshness 的失败断言。
- [x] 添加 blocked 过 reset 仍拒绝、unknown 自动拒绝、manual exact+ack 才提案、manual 指定其他账号不生效；S2 将原 `max(active,held)` 用例替换为 `active+held` 保守容量断言。
- [x] 添加 priority/quota/比例/freshness/node/account 每层排序用例；同一组候选倒序/乱序得到相同结果；输入超过 256、重复候选、非法 bool、非法人工目标拒绝。
- [x] 实现上述 7 条确定规则，仅返回固定代码。正常候选结果示例：`result.selected.node_id == 'node_a'`；缺观测结果示例：`result.exclusions[0].reason_code == 'engine_health_missing'`。
- [x] GREEN：运行新测试与原 authority 回归，确认没有更改旧路由行为。

  ```sh
  PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
    tests/test_engine_health.py tests/test_capability_router.py \
    tests/test_capability_reservations.py tests/test_provider_account_binding.py \
    -q -p no:cacheprovider --tb=short
  ```

- [x] 对三个新文件检查 AST、Ruff、UTF-8/BOM、`git diff --check`；报告精确命令、计数和未接线边界后冻结，交总控复验/提交。

## S1 Local Verification Evidence

- RED：上述新测试命令初次 collection 报 `ModuleNotFoundError: No module named 'fleet_core.engine_health'`，没有用既有成功断言冒充负例。
- Fresh 单文件和原 authority 联合结果由最终 compatibility 修复后的命令在本节下方登记；只证明本地合同、原路由/并发容量/账号绑定回归，没有执行真实账号或模型。
- `ruff check fleet_core/engine_health.py tests/test_engine_health.py` → `All checks passed!`；三个新文件 UTF-8 无 BOM、两个 Python 文件 AST parse、`git diff --check` 已通过。
- 时间解析负例实际暴露本机 Python 对 `24:00:00` 的次日归一化；实现额外限制 hour 0–23，未放宽 UTC wire。纯函数测试禁止 `open`、socket connect、SQLite connect 和 `time.time` 后仍可解释候选。
- 总控复查要求保持 Python 3.10：额外测试用不接受 trailing `Z` 的 parser 替身先复现 RED，`_utc` 显式转为 `+00:00` 后再验 observed/reset 两种字段，避免本机 Python 3.14 的扩展掩盖旧运行时问题。该测试为 API compatibility fixture，不冒充真实 Python 3.10 CI 执行。
- S1 交总控独立复验和 checkpoint；本阶段没有修改 shared router/schema/config，也没有启用自动路由。

## Subsequent Checkpoint Boundaries

以下为 S1 时记录的后续边界；S2 已实现其中存储和原子 reserve 接点，外部接线仍按下表独立验收：

| 后续切片 | 必须保持的合同 |
|---|---|
| S2 节点事实 adapter | 来源认证、当前 boot、Hub receipt/revision、bounded payload、旧节点缺字段 unknown；仅本地可证明事实，无偷偷 OAuth/模型调用 |
| S3 只读解释 reader/service/page | 原 owner/workspace/template/residency/capability 过滤先执行；账号适配器复验精确 binding；GET mode=ro/query_only，公开 refs 用原 actor/purpose 机制，独立 default-off gate |
| S4 原子 reserve | 原 persistence writer 同事务复验观测 revision/digest、原策略、account fence 和容量；冲突重选；command 派发后不换机；不建立第二 reservation/outbox |
| S5 验收 | 并发 reserve、重启 boot、stale reports、跨 owner 隐藏、真实账号 adapter 支持声明、1440/390 解释页及 gate-off 零请求；L3 真实账号授权单独取得 |

未安装这些接点时，S1 只能声明严格合同和本地 fixture 解释，不声明健康接收、账号额度读取、自动路由、持久 reserve 或生产就绪。总控需把本计划和最终 fresh 验证登记回原工作台索引/交付表；知识库沿既有 Agent 工作台 canonical 入口更新，不新增平行事实源。

## S2 Authorized Implementation Slice

S1 checkpoint `7aa756f` 后，总控授权下一切片。以下替换 S1 对 active/held 重叠的假设：**没有同批证明时两者相加**，可能少用容量，但不能用 max 隐去刚新增、尚未反映在节点报告中的 reservation。原 held/isolated 一律保留，unknown 不释放容量。

| 文件 | S2 操作与责任 |
|---|---|
| `fleet_core/engine_health.py` | 修正保守占用判定；增加可信精确账号 binding 值和必要固定原因码 |
| `hub/application/capability_router.py` | 最小公开 qualification API，复用原 `_evaluate`，不复制或放宽 authority |
| `hub/infrastructure/capability_repository.py` | 提取原候选读取端口；原 `admit` 接受受限 expected binding/capacity，writer 内重选复验；不增加 outbox |
| `hub/infrastructure/engine_health_schema.py` | 原 platform/Workflow DB 独立 marker、严格 optional inspector、有限 latest observation/boot retirement/原 dispatch binding 表 |
| `hub/infrastructure/engine_health_repository.py` | 显式备份迁移、认证 report 合并、owner/node/boot/credential/revision 绑定、mode=ro 解释和同事务 pin |
| `hub/application/engine_health_routing.py` | 原候选过滤后只读 proposal；外层精确 account fence → 原 Workflow writer → 复验 report/policy/capacity → 原 reserve/outbox/pin |
| `tests/test_engine_health_repository.py` | 原库 migration、strict schema、报告幂等/单调/重启、只读有界与当前 credential |
| `tests/test_engine_health_routing.py` | 原 authority、account fence、并发容量、原子回滚、已派发原意图恢复 |

### S2 Execution Order

- [x] RED：新 repository/routing 测试先复现未实现 API；新增 active=1/held=1/capacity=2 拒绝用例。
- [x] 原 capability qualification 返回每候选原 binding 或固定 exclusion。原 `_select` 保持排序和行为，新增 API 只复用同一检查。
- [x] 原 `CapabilityRepository.admit` 仅允许新的 `expected_binding` 与减小后的 `capacity_limit`；先同事务重选精确 eligible node，再比较完整原 binding，不把外部 DTO 当作授权。
- [x] 新 schema 放在原 DB、独立 `engine_health_schema_meta=1`。迁移必须显式 enabled 和原 platform DB/artifacts 备份；只读 inspector 不创建/修复，future/partial/extra trigger fail closed。
- [x] 报告通过原 current credential 检查；存储绑定 owner/node/family/account、node boot、credential fingerprint、Hub boot、单调 Hub revision。相同报告精确重试不刷新 receipt/revision；同 boot observed_at 回退或同时间不同内容拒绝。新 boot 退休旧 boot，退休 boot 永不重新成为 current。
- [x] 只读解释连接使用 mode=ro/query_only；原 owner/workspace/template/residency/capability 先过滤，只有通过者才询问精确账号 ready。最多 256 候选、每节点最多 64 账号；超限报 unavailable，不把截断页当完整选择集。
- [x] `accounts.read_ready(owner,node,family,account_ref)` 只返回可信精确 `EngineAccountBinding` 或 None；`accounts.admission(binding)` 持 fence 并 yield 可重复调用的 current-binding reader。无 adapter 一律不可 admission；本阶段只提供 fixture，不制造真实 OAuth/model 权限。
- [x] routing adapter 在外层持 account fence 后进入原 writer，先后核对 current binding；writer 内重读 report revision/digest/current boot/current credential、原 policy/offer 和 held/isolated，调用原 `admit` 并同事务保存 FK pin。冲突只在派发前重选；原 dispatch 已存在时仅恢复原 binding/intent，不重选或换账号。
- [x] 注入 pin/account/提前 COMMIT 与 ROLLBACK，证明原 reservation/budget/outbox/workflow revision/event 全回滚；两个进程争最后可用槽只准一个。blocked/unknown、reset 到点、boot/credential/policy/account revision 更换均不能沿旧 proposal reserve。
- [x] Fresh 测试与 Ruff；AST/UTF-8/diffcheck 冻结后交总控。S2 无 config/composition/HTTP/frontend 改动，自动 gate 仍关闭；只读页与实际生产上报接线继续单独验收。
- [ ] 总控独立 review、重新执行测试并 checkpoint；子 agent 不 stage/commit。

### S2 Integration Ports

```python
repository = EngineHealthRepository(original_capability_repository, boot_id=trusted_hub_boot_id)
repository.migrate(enabled=True, backup_root=backup_path, artifact_root=original_artifact_root)
# Explicit install only. migrate() / enabled=False perform no I/O.
repository.validate_read()  # installed schema must already be complete
repository.record(owner, node, parsed_health, credential_fingerprint=current_authenticated_fingerprint, now=hub_received_s)

binding = EngineAccountBinding(owner, node, family, account_ref, revision_decimal_string, binding_digest)
# Trusted accounts port; a node report never constructs this value:
accounts.read_ready(owner, node, family, account_ref)  # exact binding | None
with accounts.admission(binding) as current_binding:
    current_binding()  # repeatable independent exact current binding | None

router = EngineHealthRoutingAdapter(repository, accounts=accounts)
explained = router.explain(requirements, family, now=hub_now)
proposal = explained.selected  # EngineHealthRoute | None
# proposal.health, .account, .capability, .admission_capacity
admission = router.admit(claim, step_key=step_key, generation=generation,
    expected_revision=revision, requirements=requirements, family=family,
    reserve_tokens=tokens, reserve_requests=requests, now=hub_now,
    expected_proposal=proposal)
# Original CapabilityAdmission, original DispatchIntent and all original budgets.
```

- `expected_proposal` 在 read 和 writer 内完整比较；报告 revision/digest、账号 revision/digest、原 policy/offer/requirements binding、容量和占用变化均拒绝旧 proposal。自动模式允许最多 3 次派发前重选，dispatch/pin 存在后只恢复原意图。
- account fence 必须在进入原 SQLite writer 前取得；其 `read_ready/current_binding` 必须支持在该 fence 内重复读取，不隐式开启网络/OAuth。生产 adapter 尚不存在，必须单独证明与实际 provider 权威映射后才能使用。
- 原 writer 仍唯一写入 `workflow_dispatches`、`workflow_budget_reservations`、`capability_reservations`、`capability_step_bindings`；新增 `engine_health_step_bindings` 只存精确 provenance，不调度、不持第二个容量和 outbox。
- `admission_capacity = min(original policy/offer slots, health.capacity) - reported active_slots`；原 writer 再计算全节点原 held/isolated。未证明 overlap 时可能重复计数而少用槽，不能调成 max。不同账号仍保守共享节点原物理 held 数。
- 显式迁移固定锁序：只读声明预检 → 外层 `artifact_snapshot_barrier` → 原 `BEGIN IMMEDIATE` writer → `_create_backup_under_barrier` → DDL install。不能在 DB writer 后调用会再取得 artifact barrier 的 `create_backup`。备份看到 writer 之前的已提交快照，writer 防止备份与 DDL 之间插入其他写入；失败不删除已发布的恢复备份。
- 原 `CapabilityRepository.init/_transaction` 已 strict 检查已安装健康 schema；原 `validate_snapshot` 也验证所有健康报告与 pin。**WorkflowSchema 全局 bootstrap 尚未接线**：root 后续必须在 default-off 启动检查调用 optional inspector / `validate_read`，不能把当前 adapter 局部检查声明为全局启动已完成。
- 上限：wire snapshot 4096 bytes；每节点 64 account、1024 boot tombstone；全库 65536 current observation、100000 boot、10000 pin；解释 256 facts。上限均 fail closed，无截断当完整候选。没有隐式 GC/迁移/降级修复。
- legacy 原 capability dispatch 没有 health pin 时返回 `engine_health_binding_missing`，不能伪造历史健康来源。既有 health dispatch 后节点 disabled、未知派发状态或账号 ready 变化都不重选、不自动换账号；恢复仍经过原 claim/requirements/dispatch fence。

### S2 Local Verification Evidence

- 首次 RED：新 repository/routing 测试分别因缺失 `EngineAccountBinding` 和 `hub.application.engine_health_routing` collection 报错。原备份漏健康事实负例先得到 `DID NOT RAISE EngineHealthStoreError`，接入原 `CapabilityRepository.validate_snapshot` 后 GREEN。
- 总控复查发现首版迁移 DB writer → artifact barrier 存在反向锁序。新增锁序测试实际先 RED（进入 writer 时 `state['barrier'] is False`），调整为上述 artifact → writer → held-barrier backup 后 GREEN。另两项验证 backup 失败和 install 中途失败，原库 `iterdump` 与迁移前完全一致；install 失败仍保留 pre-DDL `platform.db` 完整备份。三项 fresh **3 passed in 0.39s**。
- 最终扩大 fresh 命令：

  ```sh
  PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
    tests/test_engine_health.py tests/test_engine_health_repository.py \
    tests/test_engine_health_routing.py tests/test_capability_router.py \
    tests/test_capability_reservations.py tests/test_provider_account_binding.py \
    tests/test_workflow_repository.py tests/test_capability_coordinator.py \
    tests/test_capability_dispatch.py tests/test_capability_http.py \
    tests/test_platform_backup.py tests/test_platform_backup_encrypted.py \
    -q -p no:cacheprovider --tb=short
  ```

  → 锁序修复后 fresh **476 passed in 58.85s**（此前 473 passed in 46.54s）。包括实际 multiprocessing spawn 争最后槽、原 offer/strategy 回归、明文/加密平台备份、迁移锁序和失败恢复；不包括真实账号、模型、HTTP 新接线或 UI 验收。
- `ruff check` 对 S2 九个 Python 文件 → `All checks passed!`。Python 3.10 日期兼容行为继续由既有 parser 替身负例覆盖；未宣称本机 Python 3.14 即真实 3.10 CI。
- 所有证据仅证明本地原库/原 writer/fixture account adapter 合同。上报 HTTP、节点 account 事实采集、公开引用 actor/purpose 机制、解释页、全局 default-off bootstrap 和实际账号 adapter 都需要后续独立实现与验收。

## S3 Original Provider Authority Checkpoint

S3 checkpoint `1b951bf` 包含 [原账号适配器](../../../hub/application/engine_health_accounts.py)、[真实账号测试](../../../tests/test_engine_health_accounts.py)、[Workflow 默认关闭 inspector 测试](../../../tests/test_engine_health_workflow_schema.py) 和原 `workflow_schema.py` 的最小只读接点。S2 段落中的“生产 adapter 尚不存在 / WorkflowSchema 尚未接线”为当时边界，现由本节替代。

- `EngineProviderAccountMapping(owner_id,node_id,family,machine_id,account_id)` 是 immutable 显式可信登记。只允许 `family='agy'`；platform node 不自动等于 runner machine，report `account_ref` 必须精确匹配实际 `pa_*` account ID。无 mapping、service、callable authorize 或当前支持信息时不可 ready。
- `EngineProviderAccountAuthority.read_ready(owner,node,family,account_ref)` 先调用原 `ProviderAccountService.assert_ready_readonly`，再用 `mode=ro` / `query_only=ON` 的限字段查询补真实 revision；不调用 `get/_expire`，不读授权 URL、secret 或 login payload。
- `admission(binding)` 在原 `ProviderAccountService.task_admission` 中持 commands.db writer fence，随后调用者才可进入原 platform writer；`current()` 在 fence 期间重复检查原 authorize/support，退出后返回 None。下游 SQLite/业务异常和取消原样保留；任何账号 revision 或 binding digest 变化都拒绝旧 grant。
- `WorkflowSchema.inspect_schema` 不论 runtime gate 是否打开，都识别 strict optional health declarations；future/partial/index/trigger 或缺原 capability authority fail closed，不改 metadata/version、不隐式迁移。
- fresh **645 passed in 33.34s**；最后 current() 支持读取失败 fail-closed 小补充后 accounts+routing **66 passed in 1.88s**。总控独立复验后提交；未读取任何真实账号或发起 OAuth/模型请求。

## S4 Authenticated HTTP and Independent Assembly

### Owned Files and Shared Root Boundary

| 文件 | 责任 |
|---|---|
| [engine_health_routes.py](../../../hub/http/engine_health_routes.py) | 独立 blueprint；node facts ingress 与 operator readonly registered explanation |
| [composition/engine_health.py](../../../hub/composition/engine_health.py) | 仅从原注入 authority 构造 repo/accounts/router；原 workflow_steps 注册键约束解释 |
| [test_engine_health_http.py](../../../tests/test_engine_health_http.py) | 真实 Flask + SQLite 认证域、严格输入、轮换、幂等与 GET 零写入 |
| [test_engine_health_composition.py](../../../tests/test_engine_health_composition.py) | 四独立 gate、依赖、显式迁移备份、原 authority identity、AGY ready/fence |
| shared config/app_config/web/env/routes/extensions/workflows/bootstrap | 总控独占；本切片不编辑，最终接入证据由总控补充 |

### Four Independent Strict Gates

全部字段必须是 strict bool，缺字段按 False；`None/0/1/'true'/'false'/[]/{}` 均拒绝，不作 bool coercion。

| 配置字段 | 启用含义 | 不隐式打开的行为 |
|---|---|---|
| `platform_engine_health_reporting_enabled` | 节点可提交受限事实；依赖原 platform/workflow 与已注入 capability repo | 不建表、不迁移、不选机；无 schema 明确 503 |
| `platform_engine_health_migration_enabled` | 原 repo 显式 backup 后 migration；还依赖原 capability gate | 不开放 report/explain/routing |
| `platform_engine_health_routing_enabled` | 发布独立 accounts-fenced 原 admission adapter；依赖原 capability gate、完整 health schema | 不开放报告或解释 HTTP；无 mapping 仍无 ready |
| `platform_engine_health_explain_enabled` | 发布只读注册解释；依赖原 capability gate、完整 health schema | 不 admission、不派发、不打开 routing gate |

迁移还需要 `platform_engine_health_backup_root: Path|None`、现有 `platform_artifact_root`。helper 不创建 backup 目录替代有效配置；显式 gate 开启时复用 S2 原备份/锁序。routing/explain 在启动 `validate_read()`，不隐式 DDL。default-off helper 不 I/O、不发布服务、不注册路由、不启动线程。

### Shared Root Integration Contract

```python
wire_engine_health(app, config, dependencies)
# Call after original workflows/capabilities have been assembled.
# Root owns app.register_blueprint(hub.http.engine_health_routes.bp).
```

原 authority 仅从 `app.extensions['fleet']` 读取：`repositories.capabilities` 必须是原 `CapabilityRepository`，且 `.workflows is repositories.workflows`；`services.provider_accounts` 必须是真实原 ProviderAccountService/Repository（或 None，fail closed）。不能用请求上传 DTO 替代这些对象。

`dependencies` 仅使用以下可信注入：

| key | 精确类型/来源 |
|---|---|
| `engine_health` | 可选原 `EngineHealthRepository`；其 `.capabilities` 必须与上述对象 identity 相同 |
| `workflow_clock` | callable Hub clock；缺省沿用 fleet capability_clock / time.time |
| `engine_health_account_mappings` | tuple[`EngineProviderAccountMapping`]；无显式 mapping 不授予 ready |
| `workflow_steps` | 现有 trusted tuple workflow registrations；仅 exact RegisteredCapabilityRoute 进入只读 spec 集 |
| `engine_health_route_families` | tuple[(owner_id,workspace_id,definition_digest,step_key,'agy')]；四元键必须匹配上述原 route，否则该查询 404 |

helper 发布 `repositories.engine_health`、`fleet.engine_health_clock`；仅 routing gate 发布 `services.engine_health_routing`，仅 explain gate 发布 `services.engine_health_explain`。shared root 的 workflow admission glue 必须继续先 provider fence 后原 platform writer；不能从旧 writer 内回调外层 provider lock。

### HTTP Contract

- `POST /api/platform/v1/nodes/engine-health`：复用 `@require_platform_node`；owner/node/credential_fingerprint 只能来自 Flask g。JSON body 最大 **4096 bytes**，stream 最多读 4097 bytes；只接受严格 S1 report dict，禁止 query、额外身份/revision/receipt/secret/candidate 字段、duplicate JSON key、BOM、非有限数、无效 Unicode、非 object、bool-as-int。repository 在原 writer 再次检查当前 credential，轮换/禁用竞态 409。
- 响应仅 `ok` 与 scoped receipt：node_id/family/account_ref/decimal revision/Hub received_at。相同 authenticated retry 不刷新 revision/receipt；不返回 fingerprint、secret、snapshot、账户状态正文或 storage paths。
- `GET /api/platform/v1/engine-health/explain`：复用 operator identity；任何 node/runner/supervisor/ingest/Bearer header（包括混用 operator header）401。query 只能包含单值 `workspace_id, definition_digest, step_key`；不接受 body、family、owner、candidates、SelectionRequirements、quota acknowledgment 或任意授权输入。
- explain service 从 authenticated owner + query 四元键取原 `RegisteredCapabilityRoute.selection` 与显式 trusted family。无原 spec/family 404；不从客户端造候选。原能力/owner/workspace/template/residency 等过滤先执行，之后独立账号 ready 和健康事实只能收紧。
- GET 只返回 selected/proposals/exclusions 的有限事实与固定 reason_code，不返回 EngineAccountBinding 或 capability binding、credential fingerprint、machine ID。响应 `Cache-Control: no-store`。无账号 mapping 或支持时给 `engine_account_not_ready`，不把 report.auth_state 当 grant。

### S4 Verification and Remaining Scope

- [x] RED：两个新测试文件先因缺 `hub.composition.engine_health` collection error；补实现后首轮 **87 passed in 2.69s**。
- [x] 真实 SQLite mapping + provider ready/revision=7 正向解释和原 admission；GET monkeypatch 禁两个 writer，并比较原库 `iterdump` 无变化；有 service 无 mapping 仍被排除。
- [x] 真实 Flask default-off、foreign auth/header 混用、strict 4096/4097、重复键/类型/身份字段、rotation-after-auth、exact retry 不刷新、registered spec/scope/duplicate query 矩阵。
- [x] 原 schema 缺失时 report 503 且没有 DDL；readers gate 开启不隐式 migrate；迁移独立有 pre-DDL backup；provider/capability/workflow authority identity 验证。
- [x] 最终 fresh Ruff、AST Python 3.10、UTF-8 无 BOM、relative links、`git diff --check` 后冻结给总控；本切片不 stage/commit。
- [x] 总控 shared config/env/routes/bootstrap 接线与独立 fresh checkpoint；自动 Workflow admission glue仍属S5。
- [ ] 节点当前事实采集、operator解释页与 1440/390/gate-off 浏览器验收；真实账号/额度/部署必须单独取得授权。当前本地测试使用 fixture account DB，未触碰真实 OAuth、模型或网络。

扩大回归命令（fixture only）：

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
  tests/test_engine_health_http.py tests/test_engine_health_composition.py \
  tests/test_engine_health.py tests/test_engine_health_accounts.py \
  tests/test_engine_health_workflow_schema.py tests/test_engine_health_repository.py \
  tests/test_engine_health_routing.py tests/test_agent_profile_admission.py \
  tests/test_provider_accounts.py tests/test_provider_account_binding.py \
  tests/test_provider_account_control.py tests/test_workflow_repository.py \
  tests/test_capability_router.py tests/test_capability_reservations.py \
  tests/test_capability_coordinator.py tests/test_capability_dispatch.py \
  tests/test_capability_http.py tests/test_platform_backup.py \
  tests/test_platform_backup_encrypted.py -q -p no:cacheprovider --tb=short
```

首轮扩大 fresh **746 passed in 36.40s**。最后增加 BOM 负例并保留 Python 3.10 `timezone.utc` 兼容后，最终 fresh 结果由下方冻结记录更新。

### S4 root integration evidence / 2026-12-02

四strict default-off gate与backup-root现已接入FleetConfig/web env/app config/bootstrap/routes。root进一步要求任何health gate开启都先启用原capability gate，避免reporting依赖不存在的原authority。全部gate的严格类型与依赖在prepare/store I/O前验证。`tests/test_engine_health_root.py`覆盖34项from_root/replace/config/default-off/真实迁移备份与node POST；最初164passed/1failed是测试未创建原artifactroot，补fixture目录后原生产校验保留。

总控 C3/S4/旧前端/release fresh联合 **457 passed, 2 subtests passed in64.63s**，日志 `/tmp/agent-fleet-c3-s4-checkpoint-fresh.log`。此前通知/C3/S4联合249passed4.70s仅为补充。S4 agent冻结回归747passed39.32s只作其切片证据。S1/S2/S3 checkpoint分别为 `7aa756f`、`bcacd9d`、`1b951bf`；S3总控独立286passed14.93s。

S4 当时只发布 routing adapter。后续 S5a 的原 Workflow 接线与证据见下节；节点当前事实 publisher、operator 解释 UI 与 1440/390 验收仍待完成。不读取真实 OAuth/额度，也未启用生产。

## S5a original Workflow admission integration / 2026-12-02

原 `CapabilityWorkflowAdmission` 的注册快照、kind、claim、revision 与输入检查抽为共享 `_context`，健康适配器只缩小其候选集合。routing gate 开启时，composition 把同一个包装器安装到原 service 与原 coordinator；缺少可信 family 注册或精确 ready account 时拒绝，没有普通 capability 选机回退。生产账号 authority 仍只支持显式映射的 AGY；测试中的 Codex account port 是 fixture。

- [x] 账号 fence 先于原 platform writer；事务内重读原注册、目标、健康与 ready binding。输入 receive 复用原 `_prepare`，在同一 writer 中冻结精确目标、写原 command；没有第二输入 outbox。
- [x] input target 固定后不换节点；派发成功后账号变化不改写既成事实，原 dispatch/Run lookup 继续使用原身份。未知、未确认的执行不因新健康报告而重放。
- [x] 原 pause/cancel/drain/dispatch-off 仍阻止新输入和新执行；缺 family、ready account 或已注册 executor 无 command。健康 pin 写入后的故障会回滚原 intent、预算、槽位、capability binding 与 health binding。
- [x] 正式 composition 安装测试、原 coordinator/input/dispatch fixture 与健康 schema gate-off/future-reader 回归；独立审查了 account → platform writer 锁顺序与最终复验。

Fresh root verification：

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
  tests/test_engine_health_workflow.py tests/test_engine_health.py \
  tests/test_engine_health_repository.py tests/test_engine_health_routing.py \
  tests/test_engine_health_accounts.py tests/test_engine_health_composition.py \
  tests/test_engine_health_http.py tests/test_engine_health_root.py \
  tests/test_engine_health_workflow_schema.py tests/test_capability_coordinator.py \
  tests/test_capability_reservations.py tests/test_artifact_input.py \
  tests/test_provider_account_binding.py -q -p no:cacheprovider --tb=short
```

结果 **413 passed in 13.40s**，日志 `/tmp/agent-fleet-s5-root-final.log`。七个 Python 文件通过 CI Ruff `E9,F63,F7,F82,F401`、Python 3.10 AST、UTF-8/no-BOM 与 diff 检查；新增文件的 UP 检查通过。扩大 UP 检查只报告原 coordinator 已有的 `typing.Callable` 导入，没有做无关风格修改。最初故障注入使用未知 trigger，已被原 strict inspector 在入事务前拒绝；最终测试在真实 `_pin` 写入后抛错，直接检验原事务回滚。

S5b 仍需节点 source-owned 当前事实上报及只读解释界面。所有 gate 保持默认关闭，本节仅证明 L1/L2，本地 fake account 不代表真实 family/OS 或生产启用。

### Python 3.10 test compatibility correction

总控扫描发现 `tests/test_engine_health_repository.py` 仍使用 Python 3.11 的 `datetime.UTC`。用 Python 3.10 datetime API 名称集执行导入检查，先复现 `ImportError: cannot import name 'UTC'`，随后改为 `timezone.utc`；相同检查转绿，健康 repository/routing/accounts/Workflow 联合 **98 passed in 4.70s**。这是测试 fixture 的兼容修复，不冒充真实 Python 3.10 CI 运行。

## S5b node-local observation and bounded publisher plan / 2026-12-02

This slice uses the original node credential and report route. It adds no account authority, OAuth or quota probe. Only explicit AGY account registrations may be collected; no discovery of credential directories. Quota remains `unknown` because the current managed account metadata has no authoritative quota measurement. That keeps automatic health admission closed under the existing S rules.

| File | Responsibility |
|---|---|
| `tools/providers/agy_accounts.py` | Add a static existing-state reader that opens only the registered hashed account metadata with read-only handles. No constructor/mkdir/chmod/admission/runtime lease or cleanup. Reuse strict metadata validation. |
| `tools/platform/node_engine_health.py` | Explicit AGY registration; node-local auth observation; bounded metadata-only reporter to the original `/api/platform/v1/nodes/engine-health`; strict receipt parsing, one deadline and bounded response. |
| `tools/platform/node_runtime.py` | Optional explicit reporter on the existing poll path, disabled by absence; retain old execution and capability reporting when health transport fails. |
| `tests/test_node_engine_health.py` | Read-only/no-network collection, missing/unsafe metadata, strict identity/types, unknown quota, fake transport/deadline/cancel, receipt scope, disabled runtime and original HTTP route integration. |
| `tests/test_platform_node_runtime.py` | Existing runtime compatibility; test new poll wiring through original client fixture. |

The first implementation reports conservative `health_state=unknown`, `active_slots=0`, `capacity=0`: metadata proves login state, not provider liveness or execution capacity. No runtime lease directory scan or lock acquisition can be mislabeled a passive observation. A later original managed-runtime observer may supply provable liveness/occupancy; until then zero capacity and unknown health cannot authorize an execution. Account references, boot identity and provider account/owner digest mapping are supplied only by trusted local registration; wire reports omit owner digest, local paths, metadata revision and secrets.

- [x] RED: new suite initially failed collection with `ModuleNotFoundError: No module named 'tools.platform.node_engine_health'`. Tests now assert absent store remains absent, existing mode/bytes unchanged and forbidden `AgyAccounts.__init__`, `_directory`, lock/scan/mkdir/chmod/subprocess/socket helpers are never called.
- [x] Implement static metadata read using existing pinned Windows source handles and POSIX no-follow relative handles; bound bytes to 8192 and require exact source identity/owner/revision/generation/state fields. Invalid or changed metadata fails with a fixed code.
- [x] Implement strict registration and a reporter restricted to 1..32 explicitly registered accounts, advancing the account cursor after every attempted candidate. One report call sends one account, at most 4096 request bytes and 4096 response bytes under a 15s total deadline; no retry or provider call. A transport timeout preserves no executable authority and the next poll may report the next account.
- [x] Wire only optional config into the existing NodeRuntime and reuse its node credential/transport/stop signal. Poll diagnostics are fixed codes; original command polling continues. Tests prove gate-off no health filesystem or network and failed report does not suppress original execution.
- [x] Run focused new/old node capability/runtime/AGY and Hub HTTP suites, lint safety+UP, Python 3.10 AST and UTF-8/no-BOM. Exact command/results and boundary are recorded below; the existing workbench S navigation already links this plan, and root owns any navigation update.
- [x] Root independent review and fresh verification. S5b files were frozen and SHA-256 matched before the exact six-file checkpoint; S5c is a separate slice.

### S5b implementation contract

`read_agy_state_readonly(root, account_id, should_cancel=...)` is a module-level passive reader. It does not construct `AgyAccounts`, invoke its legacy mutating path helpers, enumerate a directory, acquire admission/runtime leases, repair permissions or open a provider profile. It reads only `sha256(explicit pa_<32hex> account id)/state.json`. The strict bounded metadata decoder is shared with the existing account `read()`; bool schema/generation, duplicate JSON keys, invalid owner/revision/last-revision/state, non-UTF-8 and oversized documents fail closed. Observation requires the exact trusted account ID, owner digest, revision and process generation. `ready` requires `logged_in=True`; signed-out maps to `signed_out`, and disabled/intermediate/failed states map to `unknown`. Inconsistent login facts are rejected.

On POSIX, every configured path component stays pinned in a no-follow directory descriptor until collection closes. The store/account directories must be current-UID owned and private. The leaf is opened read-only with `O_NOFOLLOW|O_NONBLOCK`, then verified as current-UID owned, private, regular, single-link and no larger than 8192 bytes; its descriptor metadata and private parents are checked again after the bounded read. The reader rejects a FIFO before it can block on reading. Cancellation/deadline checks run between component opens and bounded reads.

On Windows, the reader reuses `artifact_windows.root_handle` and `source_handle`, keeping root/account handles pinned while the source is open, then checks source identity again. The original NTFS ownership/reparse/single-link checks are retained, with an additional read-ACL check for root/account/file: any allow ACE for a principal outside the current user/SYSTEM/Administrators/verified owner-rights boundary is rejected. These tests run with fake WinAPI ports on macOS; they validate branch/ACL logic only and do **not** certify Windows/NTFS OS behavior. Native Windows owner/ACL/reparse and shutdown acceptance remains a separate gate.

`NodeEngineHealthConfig(root, registrations, boot_id)` freezes an explicit absolute root and 1..32 unique `NodeEngineHealthRegistration(account_ref, account_id, owner_digest, revision, generation, boot_id)` values; duplicate references/accounts or mixed boot IDs are invalid. Registration is trusted local input, not HTTP input. `NodeEngineHealthReporter.report_next()` sends only strict `EngineAccountHealthV1` wire fields to `/api/platform/v1/nodes/engine-health` with the existing `X-Platform-Node-Credential`, a strict Hub origin, bounded request/response, one 15-second monotonic window and no retry. Receipt node/family/account scope, canonical positive decimal Hub revision and real UTC date syntax are rechecked. Local metadata revision is not sent or compared with the independent Hub receipt revision.

`NodeRuntimeConfig.engine_health_config` defaults to `None`. With an explicit config, the existing poll path reports at most one configured account before the original command poll, using the same transport and stop signal. Missing/changed metadata, rejected receipt, timeout and cancellation produce fixed diagnostics (`engine_health_observation`, `engine_health_transport`, `engine_health_rejected`, `invalid_engine_health_receipt`, `engine_health_deadline`, `node_stopped`); raw provider data or exception text is not returned. A failed report can delay one poll only within its bounded attempt; it does not suppress original signed command execution. A stop request prevents subsequent command polling. Quota/liveness/capacity remain unproved (`unknown/unknown/0`), so these facts cannot make the existing admission layer accept execution.

### S5b fresh verification / 2026-12-02

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
  tests/test_node_engine_health.py tests/test_platform_node_runtime.py \
  tests/test_node_capabilities.py tests/test_agy_accounts.py \
  tests/test_agy_session_admission.py tests/test_engine_health.py \
  tests/test_engine_health_repository.py tests/test_engine_health_routing.py \
  tests/test_engine_health_accounts.py tests/test_engine_health_composition.py \
  tests/test_engine_health_http.py tests/test_engine_health_root.py \
  tests/test_engine_health_workflow.py tests/test_engine_health_workflow_schema.py \
  -q -p no:cacheprovider --tb=short
```

Result: **571 passed in 21.60s** on the local macOS/Python 3.14 host. New cases cover readonly/no-initialization, UID/private permissions, symlink/hardlink/FIFO/directory leaves, read races, strict registration, conservative quota/capacity, cursor advancement on local and transport errors, request/response scope, collection/request/receipt stop and deadline windows, original authenticated Hub route roundtrip, runtime default-off, signed command completion after failed health upload and stop-before-poll. The Hub roundtrip proves local metadata revision 4 and Hub report revision 1 are independent, and an exact retry does not refresh the receipt. No provider, OAuth or production network was contacted.

`ruff check --select E9,F63,F7,F82,F401,UP tools/providers/agy_accounts.py tools/platform/node_engine_health.py tools/platform/node_runtime.py tests/test_node_engine_health.py tests/test_platform_node_runtime.py` → `All checks passed!`. The same five Python files parse with `ast.parse(..., feature_version=(3, 10))`; UTF-8/no-BOM and `git diff --check` pass. `timezone.utc` and explicit `+00:00` parsing are intentionally retained for Python 3.10 compatibility. AST compatibility is not a claim that a Python 3.10 interpreter or native Windows test ran.

Root independently reviewed the shared strict decoder, pinned read handles, cancellation/deadline and original poll composition. The exact command above was rerun on **2026-12-03: 571 passed in 26.12s**; independent exact-file CI Ruff+UP, Python 3.10 AST, UTF-8/no-BOM and diff checks also passed. The earlier root run was 571 passed in 21.52s. Native Windows/NTFS acceptance and a source-owned runtime occupancy/liveness observer remain outside this conservative metadata slice.
