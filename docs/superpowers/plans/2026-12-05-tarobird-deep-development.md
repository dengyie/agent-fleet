# TaroBird 对照后的 Agent Fleet 深度开发计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在保持所有生产 gate 默认关闭的前提下，沿 TaroBird 的 durable authority、方向授权、分层并发和 fail-closed recovery 原则，逐步把 agent-fleet 的 Q/W/N/R/C/D/G/S/O 从本地合同推进到可审查的原事务、节点和恢复实现。

**Architecture:** Fleet 继续由原 Task/Run、Workflow、Command、NodeJournal、ArtifactStore 和 Supervisor 分别拥有自己的生命周期。TaroBird 只提供可验证的架构参照：Hub durable queue/outbox、Host-local execution core、接收方方向授权、uncertain execution 保留占用、headless run 重启失败和 backup external-state 标记。每个 AF slice 只修改一个 authority owner，所有 unknown 保留占用，不建立第二 scheduler、第二 Task 状态机或第二 settlement ledger。

**Tech Stack:** Python 3.10+, Flask, SQLite WAL, pytest, existing `hub → fleet_core ← tools` modules, NodeJournal, ArtifactStore, Linux controller contracts.

## Current status — 2026-12-06

当前以 [总控阶段复核](../../development/agent-workbench/references.md#2026-12-06-root-stage-summary) 为准。HEAD `52220824`；原 coordinator 持久 authority 装配、Node 认证回执、terminal handoff 与 reader-24 settlement 已接通。完整 8 文件核心回归 **158 passed in 368.99s**，AF-3 settlement/control/receipt/authenticated-Node 五文件复验 **109 passed in 266.27s**，lifecycle 选择 **7 passed**。本阶段另完成 DAG join 专项 **17 passed**、Linux live-probe wrapper **11 passed**。真实 Linux、停止/no-start release、多步 DAG 实际汇合、N/G 与 L3/L4 未闭合；新 gate 默认关闭。阶段增量已提交于 `52220824`，未推送、未合并、未发布。下方 dated checkpoint 保留历史，不替代本节。

## Global Constraints

### Coordinator integration follow-up (2026-12-06)

The authenticated reader-24 fixture initially demonstrated an assembly failure:
`create_app()` refuses every fixed-test dispatcher with
`dag_fixed_test_production_authority_unavailable`, including an explicitly
injected original writer backed by durable registration and Node observation.
That failure has been repaired in the current worktree. Root owns the
composition/coordinator changes and the authenticated fixture.

- [x] Replace the unconditional assembly refusal with exact original-repository,
  credential-qualified admission, signer, reader-24 and opt-in checks. Reject
  fixture-only qualification before dispatch; keep defaults disabled.
- [x] Exercise preparation, original coordinator dispatch, Node execution and
  authenticated receipt in one L2 test using the retained controller fixture.
- [x] Connect a verified terminal receipt to the original writer's settlement
  and output projection only when the AF-3 witness consumer proves all required
  facts. The coordinator now keeps report/JUnit artifact preparation under the
  ArtifactStore barrier and projects schema-2 DAG terminal state before reader-24
  settlement in the original writer lifecycle.
- [x] Verify duplicate ticks, missing/corrupt witness and closure, stale
  evidence/restart replay and exact replay without a second execution. The
  terminal authority/lifecycle selections also cover registration replacement,
  revocation, publication failure, claim expiry and generation/revision drift.
  This is local L2 evidence; live Linux and control-release authority remain open.

AF-3 owns settlement/control/lineage and atomic budget/hold updates; root owns
coordinator and output/evidence projection. The reader-24 agent owns offline
validation. These L2 changes do not establish live Linux qualification or enable
any deployed gate.

- 工作目录为当前 `codex/tarobird-deep-development` 分支；保护 `<primary-worktree>` 主 worktree。
- 所有文件使用 UTF-8 无 BOM；不 push、merge、deploy 或开启生产 gate。
- 不用 DTO、HTTP ACK、进程退出、lease expiry、empty usage 或模型自述证明 physical stop、provider-zero 或 settlement。
- 任何新 schema/marker 必须 additive、显式 migration、整库备份、`foreign_key_check` 和 reader compatibility fence。
- 任何写入必须由原 authority 的 caller-owned transaction 完成；不在 writer transaction 内进行网络、provider、ArtifactStore 或第二数据库 I/O。
- `unknown`、missing、conflict、stale identity、publication failure 都保持 occupancy；不得 retry、release、settle 或创建第二 Command。
- 每项任务先写行为 RED，再写最小实现，再运行 focused 与相邻回归；测试计数有交集时不得相加。

## Historical checkpoint before AF work

This section records the pre-integration snapshot; current status and fresh results are in the [root stage summary](../../development/agent-workbench/references.md#2026-12-05-root-stage-summary) and the task updates below.

Reader-22 closure persistence 已随 `5cd94abe` 提交。`workflow_fixed_test_closure_schema_meta` 和 `platform_fixed_test_closure_publications` 记录 bounded canonical closure bytes/digest/size/source receipt；receipt provenance、NodeJournal receipt、closure publication 和 terminal command 在同一 caller-owned writer transaction 中提交；persistence/backup 选择已有 **100 passed** 记录。此前 134 passed/7 setup errors 是 fixture 接线缺口的历史结果。后续源码审查定位 schema-2 issuer envelope → SQL reader 的 `workflow_fixed_test_closure_noncanonical` 接线缺口，AF-3 正在修复并需沿 backup 原路径复验。AF-1 当前已有 observation/record-only qualification contract，可信 registration/credential authority 进入实现设计；root 最新 provider/qualification/lineage 联合选择为 **80 passed, 1 failed**，失败 `journal_fixed_test_lineage_result_conflict` → `dag_fixed_test_first_claim_unavailable`，AF-1 正在修 Journal 摘要链。settlement positive RED、真实 qualification、live Linux qualification、physical-stop/provider-zero authority、production caller、release 和 gate 继续保持未完成。完整证据见 [最新集成状态](../../development/agent-workbench/references.md#2026-12-05-final-development-state)、[本地缺口审计](../../development/agent-workbench/research/agent-fleet-gap-audit.md) 和 [reader-22 计划](2026-12-07-fixed-test-closure-persistence.md)。

## Parallel ownership map

| Agent slice | Primary owner | Files allowed to change | Depends on | Must not touch |
|---|---|---|---|---|
| AF-1 qualification authority | Hub Workflow/Node registration | `hub/infrastructure/workflow_fixed_test_qualification_schema.py`, `hub/infrastructure/workflow_fixed_test_qualification_repository.py`, `hub/infrastructure/workflow_fixed_test_qualification_reader.py`, focused tests | reader-22 context and existing registered Node/resource facts | provider caller, settlement writer, production composition gate |
| AF-2 retained provider caller | Node runtime | `tools/platform/workflow_fixed_test_provider.py`, `tools/platform/node_runtime.py`, focused provider/runner tests | AF-1 read-only qualification snapshot, existing retained controller/materialization/lifecycle contracts | qualification schema, settlement ledger, gate enablement |
| AF-3 stop/provider-zero settlement lineage | original Workflow writer | `hub/infrastructure/workflow_fixed_test_settlement_lineage.py`, `hub/infrastructure/workflow_fixed_test_settlement_reader.py`, `hub/infrastructure/workflow_fixed_test_settlement.py`, focused tests | reader-22 closure row and AF-2 producer contract | fake Run, synthetic usage, lease-expiry release, provider implementation |
| AF-4 native account/workspace binding | N runtime input composition | `hub/infrastructure/runtime_input_binding_repository.py`, `hub/application/runtime_input_service.py`, `hub/composition/runtime_input.py`, focused tests | existing Codex versioned protocol and owner process | DAG/settlement/provider gate |
| AF-5 bounded parent-cancel recovery | original Task/G cancel authority | `hub/application/task_cancel_recovery_worker.py`, `hub/composition/task_recovery.py`, focused tests | existing cancellation intent table and Supervisor outbox | G execution, usage settlement, second scheduler |

Agents must stop and report if a requested change crosses the owned file boundary or requires a new authority. The root agent reviews every diff, runs the listed commands, and decides whether to continue, split, or reject the slice.

### Task AF-1: Trusted qualification registration and same-writer reader

**Status (2026-12-06 root update, HEAD `52220824`):** Reader-23 schema/migration/backup and original writer admission/dispatch revalidation are committed in `d9abdc64`. Admin registration/replacement/revoke and current-credential Node HTTP observation plus app/config/routes are committed in `dbbda732`; the phase checkpoint `52220824` adds the integrated coordinator, terminal, settlement, join-contract, Linux-probe and documentation slices. The current worktree also composes the schema-2 capability guard and original credential-qualified coordinator. The earlier four authenticated Node failures have been superseded by the **158 passed** core selection. Reader-24 migration, historical credential validation, frozen restore and backup have a separate agent-reported **65 passed in 89.00s** checkpoint. Current admission still validates live credentials and registration validity; historical proof cannot authorize new execution. Real Linux qualification and production execution remain unavailable. Exact scope and evidence are in the [root stage summary](../../development/agent-workbench/references.md#2026-12-06-root-stage-summary).

**Acceptance:** A qualification snapshot is immutable and bound to owner, workspace, node, boot, credential fingerprint, physical resource, profile, runtime, source alias and validity. Missing, expired, revoked, boot/resource/profile drift and duplicate registration fail before command/admission writes. Migration is backup-gated and default-off. Two concurrent writers admit at most one exact snapshot.

- [ ] Write RED tests for schema inspection, migration rollback, duplicate registration, expiry/revocation, boot/resource/profile drift, owner/workspace mismatch, and same-writer read purity.
- [x] Implement additive schema and repository methods using the existing backup barrier and caller-owned transaction.
- [x] Implement immutable reader returning an observation with `execution_authorized=False` until a trusted caller consumes it.
- [ ] Run `PYTHONPATH=.:tests python3 -m pytest -q -p no:cacheprovider <AF-1 focused files> --tb=short`, `compileall`, Ruff, UTF-8/no-BOM and `git diff --check`.
- [x] Record scoped results; original composition now accepts explicitly qualified local authority while deployed gates remain disabled by default.

### Task AF-2: Retained Node provider and fixed runner caller

**Status (2026-12-06 root update):** Concrete retained provider, Journal result binding and schema-2 controller-report decoding are committed in `bc756809`. The current worktree connects NodeRuntime, original admission/dispatch/capability and authenticated Flask poll/receipt. A real fixed-recipe pytest process runs inside the retained controller fixture; report/JUnit publication, terminal projection and reader-24 settlement follow on the original writer. Restart tests cover both an absent provider and a reconstructed provider, retransmitting the exact NodeJournal receipt without executing pytest again. These paths are included in the **158 passed** core selection. The retained controller is still a local fixture, so real Linux isolation and physical-stop qualification remain open; see [Node provider integration plan](2026-12-05-fixed-test-node-provider-integration.md).

**Acceptance:** Only the exact admitted command, retained qualification object, source receipt, controller handle and lifecycle binding can reach the fixed runner. The runner accepts a fixed executable/argv and frozen source bundle; it writes verified result inside the execution fence and publishes one closure. Copied identities, handle closure races, journal fence loss, capture mismatch and unknown publication return `unknown` with occupancy retained.

- [x] Write RED tests proving `_provider_available()` and production composition stay false without a concrete provider, and proving copied authority/admission/receipt/handle cannot execute.
- [x] Implement the conservative record-only caller adapter around the existing lifecycle and authority contracts; it does not compose a concrete provider, runner, filesystem, or NodeJournal writer.
- [x] Concrete provider uses the retained controller's fixed recipe; the controller accepts no arbitrary execution argv. Source and admission checks precede execution.
- [x] Run focused provider/NodeJournal/runner tests and the existing RED probes. The historical caller/adjacent selection was **239 passed**; original Node/coordinator positive probes now pass in the core integration selection. No live Linux claim is allowed from macOS fixtures.

### Task AF-3: Physical-stop/provider-zero lineage and atomic settlement

**Historical status (2026-12-05; superseded by current root evidence):** The issuer-envelope/SQL reader/backup repair was committed in `d9abdc64`, while the integrated settlement path was still unwired and the positive probe failed with `dag_fixed_test_settlement_unavailable`. Current AF-3 evidence supersedes that checkpoint: the five-file selection is **109 passed in 266.27s**, including reader-24 settlement, terminal proof persistence, released-history validation and same/different-resource next-workflow admission. Physical-stop/no-start authority, real Linux qualification and production release remain open.

**Acceptance:** Same-writer settlement consumes exact command/context/generation/source receipt/result/closure identity plus authenticated physical-stop and provider-zero lineage. Complete child/root budget, capability and writer lease facts are re-read in the original transaction. Exact replay has zero delta; conflict, missing, unknown or late evidence leaves every hold retained.

- [ ] Write RED tests for missing physical stop, provider-zero, wrong boot/resource, closure digest drift, duplicate settlement, concurrent settlement, crash before/after each ledger update, and late contradictory evidence.
- [x] Add a durable lineage reader/record with explicit issuer, source receipt, result digest, controller closure and provider-zero facts; never infer them from journal status, process exit, empty usage or lease expiry. This is implemented and authenticated in L2; the live Linux producer still needs qualification.
- [x] Extend the original settlement writer for authenticated L2 lineage and exact replay; update budget/capability/lease/output in one transaction. Persist terminal proof and validate released history before later admissions.
- [x] Run the scoped settlement/closure/backup/recovery selections; AF-3 five-file result is **109 passed in 266.27s**, and the migration/validator/backup/reader-24 checkpoint is **65 passed in 89.00s**. Selections overlap and must not be added.
- [ ] Obtain authenticated no-start and in-flight physical-stop authority from a qualified live Linux producer before supporting cancellation release or enabling production execution.

### Task AF-4: N original account/workspace binding reader

**Status (2026-12-07):** Codex-only caller-owned read-only binding adapter is complete; the original launcher and real family/OS evidence remain open.

**Acceptance:** Codex native input is admitted only when the original account revision, workspace, owner Node, runtime generation, turn identity, engine version and writer attachment match. Revoke, stale generation, wrong owner/workspace and attachment loss fail before any write; queue and steer share the existing lane/fence.

- [x] Write RED tests for missing binding reader, stale account revision, wrong workspace/owner, runtime generation drift, attachment loss and gate-off no-I/O.
- [x] Implement the reader port against an explicitly injected caller-owned source and wire it only for the fixed Codex version; Claude/Pi/ACP remain explicitly unsupported.
- [x] Run native input, supervisor, queue-lane and account-binding regressions; **173 passed**. Do not claim live input without a real launcher and family/OS evidence.

### Task AF-5: Bounded parent-cancel recovery worker

**Status (2026-12-07):** Default-off bounded keyset recovery is complete; production Task/Supervisor deployment and any execution/settlement authority remain outside this slice.

**Acceptance:** A bounded keyset worker scans persisted cancellation intents, revalidates owner/actual attempt/current child lifetime and CAS fences, then performs idempotent event/control recovery after commit. Crash between publish and ack repeats only the same event/control; unknown/dispatched holds remain held and cancelled children never revive. Gate-off means no worker starts.

- [x] Write RED tests for bounded scan, duplicate workers, owner/attempt drift, crash after publish/before ack, control lookup failure, unknown occupancy and disabled lifecycle.
- [x] Implement a worker that reuses `pending_cancel_intents`, `finish_cancel_intent`, the existing Task writer and Supervisor outbox; it does not create a second scheduler or hold a Task writer during external control. Ephemeral `durable=false` events remain pending.
- [x] Wire lifecycle construction behind an explicit default-off config and expose only bounded metrics/observations.
- [x] Run the existing 719-case cancel matrix plus the new worker tests: **43 worker passed; 719 matrix passed**. Provider termination and usage settlement remain outside this task.

## Integration order and release gate

1. AF-1, AF-4 and AF-5 may proceed independently because they are read/authority or recovery slices.
2. AF-2 consumes AF-1's immutable qualification observation and must land before any positive Node probe can be expected to turn green.
3. AF-3 consumes AF-2's authenticated physical-stop/provider-zero lineage. The local reader-24 settlement path now passes its authenticated L2 matrix, while real Linux physical-stop/no-start and production release remain fail closed.
4. The initial AF-1 through AF-3 batch has reached original coordinator integration in L2. Continue with join-specific negative contracts and the Linux live-probe boundary. Real multi-step fork/join execution remains open because preparation rejects an existing root reservation and active dispatch recovery currently precedes further admission.

### Join boundary checkpoint (2026-12-06)

`tests/test_workflow_dag_join_coordinator.py` now exercises the existing
`WorkflowDagExecutionReader`, `WorkflowCoordinator`,
`WorkflowDagPreparationReader` and preparation writer without adding a DTO or
changing production gates. The focused selection is **17 passed in 4.17s**;
the join plus preparation/coordinator/repository/budget selection is **142
passed in 31.43s**. It proves diamond ancestor/evidence/output pinning,
held sibling states, registration and policy drift, lease/ancestor/root-budget
races, replay stability and writer rollback. A populated root reservation is
still rejected by the preparation contract, and active dispatch recovery still
precedes new sibling admission, so these tests are negative/contract evidence
for the multi-step boundary rather than multi-step execution evidence.

### Linux live-probe boundary checkpoint (2026-12-06)

The operator wrapper and its runbook now have a focused **11 passed in 0.10s**
selection. The wrapper accepts only fixed probe names, removes host pytest and
Python injection variables, requires a real cgroup v2 delegated directory with
the required controller intersection and writable `cgroup.kill`, and writes
reports only as owner-only no-follow files directly under the evidence
directory. It fails closed when bubblewrap, libseccomp or pytest is unavailable
and can be invoked without `PYTHONPATH`. These are prerequisite and wrapper
contracts; the current development host still lacks a delegated cgroup,
bubblewrap and the reviewed portable runtime, so no Linux L3 or production
qualification decision is made.

5. A production gate requires L3 family/OS qualification, current L4 snapshot/release/rollback evidence, node version compatibility and an explicit user-approved rollout. This plan alone never enables a gate.

## Root review checklist

### Reader-23 qualification integration (root ownership, 2026-12-05)

AF-1's trusted registration and credential-authenticated observation tables
require an explicit successor reader before any admission consumer can use them.
The root owns the leaf schema, existing aggregate schema, predecessor compatibility
readers, original repository migration entry point and backup integration; the
qualification agent owns the repository and its authority tests. This split
does not authorize a production gate.

- [x] Exercise the real reader-20 → 21 → 22 predecessor migrations, then require
  an explicit, backed-up reader-23 migration. Disabled and repeated migrations
  must be no-ops; backup failure must leave the old catalog intact.
- [ ] Accept exactly the implemented successor in aggregate and predecessor
  readers. Reader 22 must reject a reader-23 database; future markers, orphan
  qualification objects, partial catalogs and downgraded markers must reject.
- [ ] Reuse original ArtifactStore snapshot barrier and PlatformBackupService.
  Validate registration/observation lineage during backup and restore; restored
  databases remain frozen with existing fixed-test Commands quarantined and
  all unknown occupancies retained. A restored qualification cannot resume work.
- [ ] Verify installed schema with gates off. Add real plain/encrypted backup
  round trips and rollback tests; run predecessor, history, receipt and schema
  regressions before committing. UTF-8/no-BOM, scoped Ruff and diff checks apply.

Root verification checkpoint: the full migration and populated backup selection is
**31 passed in 18.45s** (10 migration and 21 backup cases). It includes real
registration/credential observations, plaintext/encrypted frozen restores,
historical revoked/expired/rotated credentials, corrupt issuer/boot/policy/sequence/
time/oversized values, original ArtifactStore ownership/hash/size checks, and
rollback after both leaf DDL and reader marker update. The two admitted schema-2
envelope cases now use the original authenticated receipt and real ArtifactStore
publication, preserve quarantine/unknown/held state, and verify reader-23 history
through a guarded SELECT/PRAGMA-only connection. Root independently reran the
qualification repository authority suite: **23 passed in 7.55s**. The predecessor
migration, fixed-test schema, reader21 backup and history selection completed with
**325 passed in 299.63s**. These selections overlap and are not a unique total.

The original frozen-restore current-authority defect was reproduced and fixed
with the aggregate admission-mode guard. Full envelope artifact-binding/offline
validation remains under AF-3 review; admin/Node HTTP and original admission
consumers remain separate implementation work. These results do not establish
production qualification or settlement authority.

Owned integration files: `hub/infrastructure/workflow_schema.py`, original
`workflow_*` reader-version consumers, `workflow_repository.py`,
`platform_backup.py` (after the envelope repair is frozen), and
`tests/test_workflow_fixed_test_qualification_integration.py`. Qualification
authority producer/reader APIs must be reviewed before the separate admission,
HTTP or settlement integration is enabled.

- [x] Verify each agent's branch/worktree and file boundary before accepting the shared changes.
- [x] Review the diffs for new authority, hidden I/O, broad exception swallowing, or accidental gate changes; the known Ruff diagnostics in legacy files are unchanged baselines.
- [x] Run focused tests, adjacent regression, compileall, Ruff safety checks, UTF-8/no-BOM, and `git diff --check` after each accepted slice.
- [x] Re-run the intentional settlement/control/Node RED probes and record their exact error codes.
- [x] Update `README.md`, `delivery.md`, `references.md`, `tarobird-comparison.md`, and the research reports with actual evidence only.
- [ ] Do not claim the long-term goal complete while AF-1 through AF-3, L3/L4 and release evidence remain open.
