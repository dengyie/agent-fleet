# Agent Workbench W1–W5 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在 Fleet 现有权限、会话、任务、Workflow 与 Muse 边界上，交付一个可恢复的 typed session workbench：先提供稳定目录，再提供 native-only profile 启动、持久收件箱、四窗格前端恢复，最后以独立 gate 接入 Muse；每个工作包都能单独上线、验证和回滚。

**Architecture:** 工作台是 source adapter 和只读投影层，不成为新的会话、任务、Workflow 或 Muse 权威状态机。每个 adapter 先验证当前 actor、owner、source revision 和原服务能力，再返回带 opaque typed ref 的有界 DTO；写操作仍回到原服务，跨 SQLite 文件只做最终一致投影。W1–W3 先落 Hub 合同和持久层，W4 复用既有前端 reader/identity 生命周期做浏览器恢复，W5 用 owner/account/revision 绑定的 Muse ref 独立接入。

**Tech Stack:** Python 3.10+、Flask、SQLite WAL、现有 Hub repositories/services、模块化静态 JavaScript、浏览器 IndexedDB、pytest、现有 Playwright/Node fixture。tarobird 只作为行为和边界参考；不复制 AGPL-3.0-only 源码，Fleet 的实现继续保持 MIT 许可边界。

## Execution status / 2026-12-02

本计划保留目标合同；checkpoint、未提交集成和未实施范围按下表区分。历史测试记录不代表当前共享工作树 fresh 全绿，发布状态见 [交付登记表](../../development/agent-workbench/delivery.md#交付登记表)。所有新 gate 默认关闭，完整生产 snapshot 的空间阻塞未解除，未生产部署。

| 范围 | 实际状态 | 证据／剩余边界 |
|---|---|---|
| W1 | `0bdfc3d` 已 checkpoint | platform/native typed bounded directory；无 Muse |
| W2 后端 | `a6a9449` 已 checkpoint | 以 [精细 W2 计划](2026-12-02-agent-profiles.md) 的真实路径、锁顺序、receipt 和迁移为准，取代本计划早期示意 file map |
| W2 前端 | `454954b` 已 checkpoint | profile 页面、严格 DTO、操作 journal 和启动恢复；总控 frontend integration fresh 236 passed、2 subtests、0 failed |
| W3 后端 | `efbbb72` 已 checkpoint | 四源 metadata-only inbox；历史 W3+authority 613 passed／1 skipped／3 subtests，命令见 [实现证据](../../development/agent-workbench/references.md#实现阶段证据与限制2026-12-02) |
| W3 前端 | `454954b` 已 checkpoint | fresh frontend integration 236 passed、2 subtests、0 failed；inbox shell union 47 passed，gate-off 0 inbox requests |
| W4a | `04aa071` 已 checkpoint | scoped journal／CAS／配额／pending／无重放恢复原语 |
| W4c 后端 | `1a63a27` 已 checkpoint | 四协议 source-owned GET receipt、所有 SQLite mode=ro authority 护栏；fresh backend focused 726 passed、1 skipped、3 subtests，readonly authority 13 passed |
| W4b+c 前端与 Workflow 深链 | `454954b` 已 checkpoint | 四窗格、reader 上限、四协议 source-owned GET proof；正式 composition 丢响应恢复已测；fresh frontend integration 236 passed、2 subtests、0 failed |
| W5 | M1–M6 本地集成；精确文件 checkpoint 正在登记 | fresh W5 core 319 passed、frontend/Chrome/compatibility 253 passed/2 subtests；partial upstream catalog、source-owned RO receipt、四窗格、独立 gate。真实账号/生产未验收 |

N1/N2/N3 完成合同／原语／codec 与 default-off shared writer seam/owned attachment（`aa72757`/`fbbab82`），尚不提供完整 bootstrap、原生 account probe 或公开 live-input runtime；R/C/D/G/S/O 未实现。Workflow 深链仅打开现有权威页面，不等于 C 的协作产品化。

## Global Constraints

- 计划基线为当前 `origin/main=c3c31943ca6cdf4e804333d4716fb11f185f1fc8`；每个执行任务开始前重新核对 main、已合入 PR169/171/172 状态和对应文件接点。
- 只在功能分支或独立 worktree 执行；主工作树受保护。所有文件 UTF-8、无 BOM。
- W1–W5 是五个独立 gate；默认 `workbench_enabled=false`、`workbench_migrations_enabled=false`，关闭时不注册新 route、不启动 worker、不打开新 store，也不改变旧 API。
- 不创建第二个全局数据库：W1 使用现有 `platform.db` 与 `session_db`，W2 使用现有 `task_db`（默认 `root/state/fleet.db`），W3 使用现有 `platform.db`，W4 只使用浏览器 IndexedDB，W5 使用现有 `platform.db` 的 Muse projection 与现有 `MuseService`。
- 观测、安装、profile、网络可达性和目录可见性不授予控制权；每个 source adapter 必须复用现有 source-specific authorization。普通用户不因 workbench owner 字段获得 native/workflow 权限。
- 公开 DTO 只返回 opaque refs、显示名、状态和 capability；不返回 native 路径、命令、token、cookie、环境变量、凭据、原始上游 session id、transcript body 或隐藏推理。
- 目录使用不可变 `creation-directory order` cursor；最近活动只作为显示字段，不能参与目录排序。cursor 必须绑定 actor scope、kind、filters、snapshot watermark 和 schema version。
- source 不可用、扫描不完整或跨库无法形成原子快照时必须显式返回 `partial`/`unavailable`；空数组不代表全局快照，也不能把 partial 标为成功。
- 所有读取有硬上限；所有写入具有 idempotency token 或 CAS；所有跨身份请求都用 generation/identity lifetime 丢弃迟到结果。
- pending operation 只恢复原操作的 lookup；刷新、恢复、点击和离线回收都不能自动 POST 业务操作。没有稳定 authenticated account id 的 token/edge 模式只能 memory-only。
- W1 首屏验收使用 5000 条 mixed directory fixture，单次首屏最多读取/返回 50 条，不扫描 transcript；W4 单窗最多保留 500 条 visible events、最多 4 窗格。
- 每个 gate 必须提供 feature-off 回归、迁移失败回滚、权限隔离、性能边界和可执行 rollback；没有真实引擎/真实浏览器设备证据的能力保持 `unsupported`。
- PR169 已合入当前 main（`70095cd` 及后续 `e0b8da3`、`c3c3194`）；它只改善已经载入 rows 的 session overview/chip 样式，不能声称提供 typed backend aggregation、profile、inbox、draft 或 pane persistence。W1/W4 只能整合现有 loaded-row 统计，不重复实现或称为全局统计。

## 参考结论与边界

本计划承接 [Agent 工作台总体架构](../../development/agent-workbench/architecture.md)、[W 子系统规格](../../development/agent-workbench/subsystems.md)、[交付路线](../../development/agent-workbench/delivery.md) 和 [源码证据与 tarobird 对照](../../development/agent-workbench/references.md)。tarobird 的 prompt queue、cache/cursor/draft/outbox、多窗格、dispatch planner 和 directed grant 用于提炼行为不变量；Fleet 仍复用自己的 `SessionService`、`PlatformRepository`、`SqliteTaskRepository`、`WorkflowOperator`、`MuseService` 和 `session_access`，不移植上游代码。

### Source authority table

| source kind | canonical owner | adapter may read | adapter may write | required authorization |
|---|---|---|---|---|
| `platform` | `PlatformRepository` / `conversation_service.py` | owner-scoped conversation/run summary, creation directory, bounded event metadata | existing platform conversation/run APIs only | current actor owns conversation; existing platform account rules |
| `native` | session repository + node runtime + `project_session_access` | session directory row, capability projection, activity/waiting summary | existing session/task/supervisor APIs only | existing operator/admin/native adoption and capability rules; no ordinary-user expansion |
| `workflow` | `WorkflowOperator` and workflow repository | owner-scoped failure/unknown/waiting-acceptance projection | existing workflow routes only | existing admin/operator boundary and acceptance invalidation |
| `muse` | `MuseService` + owner/account lease | bounded local catalog and current account-bound session metadata | existing Muse send/cancel/approval APIs only | owner + `account_id` + current `connection_revision`; revalidate lease before every write |
| `profile` | new profile tables in task DB | owner-scoped registered references and revision | profile mutation CAS and task launch transaction | current actor owns profile; referenced machine/project/account is validated by existing registries |
| `inbox` | workbench projection in platform DB | bounded notice summary/read marker | read marker only | current actor owns occurrence; click always rechecks original source |

### Compatibility table

| existing surface | W1–W5 behavior | compatibility test |
|---|---|---|
| `GET /api/sessions` and existing session routes | retain `@require_operator`, old ordering/DTO and direct-message busy semantics | `tests/test_session_query_api.py`, `tests/test_session_access_consistency.py` |
| platform conversation list/get/turn | retain owner-scoped recent-activity list and current limit/DTO; new directory adapter uses a separate stable query | `tests/test_platform_conversation.py`, `tests/test_platform_conversation_history.py` |
| `POST /api/tasks` | unchanged payload, idempotency, account admission and task states; profile launch is a new route | existing task HTTP/service/repository regression suite |
| workflow routes | unchanged admin/operator boundary, acceptance invalidation and `delivery_digest` | `tests/test_workflow_http.py`, `tests/test_workflow_coordinator.py` |
| Muse routes | unchanged `account_id` + `connection_revision` contract and approval/send/cancel fences | existing Muse route/service tests plus W5 regression |
| frontend identity/reader lifecycle | reuse `app.js` `identityLifetime`, abort generation, single reader and route suspend/resume | `tests/test_frontend_contracts.py` and W4 browser fixture |
| PR169 overview | reuse the merged loaded-row overview/chips when available; never treat it as global aggregation | PR169 integration assertion in W4 fixture |

## Persistent storage and migration plan

The migration runner must execute only under an explicit migration command/config with a pre-change backup. `workbench_enabled` may remain false while a reviewed migration is applied. A migration failure must rollback its own transaction and leave the pre-migration file, schema version and backup restorable.

| store | current state | migration name/version | objects | backup/rollback |
|---|---|---|---|---|
| `platform.db` | `PlatformRepository.SCHEMA_VERSION=3`, `MAX_READER_VERSION=5`; global 4/5 already have other meanings | `platform_workbench_directory_v1`; independent `workbench_schema_meta(singleton,schema_version,minimum_reader_version)=(1,1,1)`; retain existing global version | `platform_conversation_directory` and owner/cursor + activity indexes | existing `platform_backup.py` unit covers `platform.db` + artifacts; restore that unit before domain schema downgrade |
| `platform.db` | existing global version retained | `platform_workbench_inbox_v1`; separate inbox domain reader metadata, never allocate a global version | `workbench_inbox_items`, occurrence/read indexes | same platform backup unit; projection can be disabled without deleting rows |
| `task_db` (`root/state/fleet.db`) | `task_repository_meta` currently tracks provider account schema | `taskdb_workbench_profiles_v1`; keys `agent_profile_schema=1`, `task_profile_snapshot_schema=1`, `agent_profile_minimum_reader=1` | `agent_profiles`, `agent_profile_mutations`, `task_profile_snapshots` and owner/revision indexes | existing fleet DB deployment backup is whole-file; restore fleet DB before schema downgrade; leave inert rows when route is disabled |
| `platform.db` | existing global version retained | `platform_workbench_muse_catalog_v1`; independent catalog reader metadata, applied only with W5 migration gate | bounded `workbench_muse_catalog`, `workbench_muse_refresh_state`, invalidation index | same platform backup unit; disabling W5 leaves catalog inert and does not alter original Muse tables |
| browser local storage | none | IndexedDB `fleet-workbench-v1` | `drafts`, `pending_operations`, `pane_layouts`, `read_positions` | browser-local cache, not server backup or cross-device sync; logout clears active memory and sensitive view, stable account scopes remain isolated |

The plan must not add a second global DB, change old schema meanings, or claim cross-database atomicity. W1 platform directory creation is inserted in the same platform DB transaction as new conversation creation; deterministic backfill for old conversations uses `(rowid, conversation_id)` only once. W2 profile row and task snapshot are inserted in the same `BEGIN IMMEDIATE` task DB transaction as the task. W3/W5 projections are eventually consistent and record source revision/status explicitly.

Existing optional domain metadata and required tables/indexes are validated at ordinary startup even with the corresponding feature gate off. Missing, partial or future-reader metadata fails before baseline DDL; disabling a route cannot make an incompatible database readable. Deployment fingerprints include domain metadata rows so a reader-only version bump still requires restoring the pre-change backup on rollback.

---

## Task W1: Typed source adapters and stable directory aggregation

W1 只交付 typed source adapters、stable directory 和受限首屏查询；它不是完整的 W 工作台，不包含 AgentProfile、inbox、草稿、窗格恢复或 Muse。W2–W5 分别交付这些能力并保持独立 gate。

**Checkpoint:** `0bdfc3d`。下列未勾选的 red／exact command 步骤表示本次状态更新没有该条原始执行输出，不表示已提交模块不存在；已有目录、HTTP、owner/source 和浏览器历史验证见 [交付登记](../../development/agent-workbench/delivery.md#交付登记表)。

**Files:**
- Create: `hub/domain/workbench.py`
- Create: `hub/application/workbench_service.py`
- Create: `hub/http/workbench_routes.py` (blueprint name `workbench`)
- Create: `hub/composition/workbench.py`
- Create: `tests/test_workbench_service.py`
- Create: `tests/test_workbench_http.py`
- Create: `tests/test_workbench_repository.py`
- Modify: `hub/infrastructure/platform_db.py`
- Modify: `hub/infrastructure/platform_db_conversations.py`
- Modify: `hub/infrastructure/session_repository.py` only if the existing `session_directory` query needs a typed adapter
- Modify: `hub/application/session_service.py` only to expose the existing stable page through the adapter
- Modify: `hub/composition/routes.py`, `hub/composition/extensions.py`, `hub/composition/app_config.py`, `hub/config.py`
- Modify: `hub/accounts/http.py` to allow only the exact W1 capability/directory/open endpoints for ordinary users after owner-scoped platform authorization; do not add the whole `workbench` blueprint or native/workflow permissions. Muse remains W5.
- Modify: `frontend/assets/api/client.js`, `frontend/assets/api/contracts.js`, `frontend/assets/app.js`, `frontend/assets/shell/navigation.js`, `hub/http/pages.py`
- Modify: `frontend/assets/views/sessions.js` only if W1/W4 needs additional integration with the merged loaded-row overview; do not duplicate the existing chips

**Interfaces:**

```python
# hub/domain/workbench.py
from dataclasses import dataclass
from typing import Literal, Mapping

SourceKind = Literal["platform", "native", "muse"]
DirectoryKind = Literal["platform", "native"]
SourceStatus = Literal["ok", "partial", "unavailable"]

@dataclass(frozen=True)
class WorkbenchSessionRef:
    kind: SourceKind
    id: str                         # server-issued opaque id

@dataclass(frozen=True)
class WorkbenchCursor:
    actor_scope: str
    kind: DirectoryKind
    filter_digest: str
    snapshot: str
    before: int | None
    schema_version: int

@dataclass(frozen=True)
class WorkbenchSessionSummary:
    ref: WorkbenchSessionRef
    display_name: str
    project_ref: str | None
    agent_family: str | None
    node_ref: str | None
    node_display_name: str | None
    activity_at: str | None
    activity_state: Literal["running", "idle", "unknown"]
    capabilities: Mapping[str, bool]
    waiting_reason: str | None
    deep_link: str
    source_status: SourceStatus

@dataclass(frozen=True)
class WorkbenchPage:
    items: tuple[WorkbenchSessionSummary, ...]
    next_cursor: str | None
    source_status: SourceStatus
    partial_sources: tuple[SourceKind, ...]

class WorkbenchSourceAdapter(Protocol):
    def page(self, *, actor: str, limit: int, cursor: WorkbenchCursor | None) -> WorkbenchPage: ...
```

`WorkbenchService.list_sessions(actor, kind: DirectoryKind, limit, cursor)` 必须返回 `WorkbenchPage`；`WorkbenchHttp` 只负责解析 query、调用 service 和序列化 DTO。`GET /api/workbench/sessions?kind=platform|native&limit=1..100&cursor=<opaque>` 的无 cursor 默认 limit 为 50，首屏硬上限为 50；显式 continuation 可请求至 100，但每次 DB query 仍有上限。平台 ref 包装 owner-scoped conversation id，native ref 包装现有 opaque session id；服务端每次解析 ref 都重新做授权。W5 复用同一个 `WorkbenchSessionRef` 类型并使用 `kind="muse"`，但不把 Muse 加入 W1 的目录 query。

**Implementation steps:**

- [ ] **Step 1: Write domain and authorization contract tests first.** Add tests for both kinds, unknown activity, `source_status`, cursor filter binding, no transcript/body/path/token fields, ordinary-user native denial, operator native success, and platform owner isolation. Use fixed actor IDs and opaque fixture IDs; assert that a raw native path or raw Muse-like session token is rejected before any repository call.
- [ ] **Step 2: Run the focused tests and record the expected failure.** Run `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_workbench_service.py -q -p no:cacheprovider`; expected result is collection failure for missing `hub.domain.workbench` and missing service symbols. Do not weaken the tests to match the current implementation.
- [x] **Step 3: Implement pure typed refs, cursor encoding and strict DTO serialization.** Use a versioned URL-safe opaque encoding containing only `actor_scope`, `kind`, `filter_digest`, `snapshot`, `before`, and schema version; reject tampered, cross-kind, cross-actor, expired-schema and non-canonical cursors with `invalid_cursor` (HTTP 400). Serialize only the fields in `WorkbenchSessionSummary` and map unknown source facts to `None`/`unknown`.
- [x] **Step 4: Add the platform directory migration and repository query.** Under `platform_workbench_directory_v1`, create:

  ```sql
  CREATE TABLE platform_conversation_directory (
      directory_cursor INTEGER PRIMARY KEY AUTOINCREMENT,
      conversation_id TEXT NOT NULL UNIQUE,
      owner_id TEXT NOT NULL,
      created_at REAL NOT NULL
  );
  CREATE INDEX idx_workbench_platform_directory_owner_cursor
      ON platform_conversation_directory(owner_id, directory_cursor);
  ```

  Backfill existing rows in deterministic `(rowid, conversation_id)` order inside the migration transaction. Modify new conversation creation to insert the directory row in the same transaction. A duplicate directory row must abort the transaction rather than silently creating a second cursor.
- [x] **Step 5: Adapt native and platform repositories without changing old list semantics.** Native calls `SessionService.list_session_page(machine=None, limit<=50, active=None, cursor, capability=None)` and reuses `session_directory.directory_cursor`; platform calls the new directory table and joins only bounded conversation/run summary columns. Keep old platform list ordering by recent activity and old `/api/sessions` ordering untouched. Do not scan transcript messages for directory cards.
- [x] **Step 6: Implement source-specific partial handling.** Each adapter returns `ok`, `partial`, or `unavailable` with a bounded reason. A repository error, incomplete upstream scan, stale source watermark, or failed cross-query snapshot produces `partial`/`unavailable` and a non-authoritative page marker; it never becomes an empty successful page. The service merges only requested kinds and keeps `partial_sources` explicit.
- [x] **Step 7: Register the route behind explicit gates.** Add `workbench_enabled` and `workbench_migrations_enabled` defaults of `False`. The composition factory must not construct a repository or run a migration when the workbench gate is off. When enabled, register `/api/workbench` and authorize platform by actor owner while retaining existing operator/admin rules for native. Add a workbench page entry only when the backend returns allowed source kinds; do not add native/workflow to `USER_BLUEPRINTS`.
- [x] **Step 8: Add the 5000-row bounded acceptance fixture.** Seed 5000 mixed platform/native directory rows with changing activity timestamps. Assert that the first `list_sessions(kind=platform, cursor=None)` returns at most 50 items, executes one indexed directory query with a `LIMIT <= 50`, does not read transcript bodies, and continuation has no duplicate/no loop. Assert that changing activity never changes creation-directory order.
- [x] **Step 9: Add migration, rollback and old API tests.** Test unknown schema, duplicate cursor, malformed nullable columns, missing owner index, transaction interruption, and restore from a `VACUUM INTO` pre-migration backup. Run the existing platform/session/account tests and assert their response bodies and ordering remain unchanged. Gate-off startup must leave no new workbench table in a fresh temporary DB.
- [ ] **Step 10: Verify and checkpoint.** Run:

  ```sh
  PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
    tests/test_workbench_service.py tests/test_workbench_http.py tests/test_workbench_repository.py \
    tests/test_session_query_api.py tests/test_session_access_consistency.py \
    tests/test_platform_conversation.py tests/test_platform_conversation_history.py \
    tests/test_accounts.py -q -p no:cacheprovider
  ```

  Expected result: all focused tests pass and no old API assertion changes. The execution agent may checkpoint this gate as `feat(workbench): add typed bounded session directory`; this plan-writing turn does not create a commit.

**W1 rollback:** Set `workbench_enabled=false`, stop constructing adapters, and leave old session/platform routes active. Retain additive directory rows for audit; if a domain schema downgrade is required, restore the pre-directory platform backup using the existing platform backup/restore unit after freezing writes. Never delete directory rows as an ad-hoc rollback.

## Task W2: Native-only AgentProfile and frozen task snapshot

**Checkpoint:** `a6a9449`. The authoritative detailed file map, schema, public DTOs, failure matrix and rollout contract are maintained in [Native Agent Profiles Implementation Plan](2026-12-02-agent-profiles.md), which supersedes this plan's earlier illustrative profile paths and table shapes.

Actual modules are `hub/domain/agent_profiles.py`, `hub/infrastructure/agent_profile_repository.py`, `hub/application/native_target_registry.py`, `hub/application/workbench_profile_service.py`, `hub/http/workbench_profile_routes.py` and `hub/composition/workbench_profiles.py`. Profiles, operation receipts, immutable task snapshots and existing tasks share `state/fleet.db`; metadata uses independent task-domain keys and a verified pre-change whole-task-DB backup. No second global database is created.

- [x] Strict owner-scoped native-only profile fields, integer revision bounds, registered target references and rejection of model override implemented.
- [x] Create/mutate receipt-first idempotency, CAS, owner/name limits and bounded list implemented.
- [x] New launch uses exact native installation/current authority; AGY provider account admission is acquired **before** task DB `BEGIN IMMEDIATE`. Frozen account revision is preserved through delivery and node validation without fallback.
- [x] Existing `SqliteTaskRepository.create_task(connection=...)` participates in the caller transaction using a savepoint; new task/audit, snapshot and launch receipt commit once or roll back together. Old ordinary task admission/receipt behavior is preserved.
- [x] Independent default-off profile routes, explicit migration/whole-file backup, schema-reader validation, retention exclusion and release fingerprint/restore tests checkpointed.
- [ ] Frontend profile UI final combined acceptance, parent review and checkpoint complete; current UI is local integration work.
- [ ] Production full snapshot, release/rollback and true engine acceptance recorded; production snapshot space is still blocked.

Public routes remain separate from the W1 directory: registered targets and profile capabilities, profile GET/POST, mutation/launch POST, and authorized original launch-receipt GET. Account mode is admin-only; profiles never grant native/workflow authority. Launch remains `native_only` with `model_profile_id=null`. Frontend recovery never automatically resubmits the launch POST.

**W2 rollback:** Disable only `workbench_profiles_enabled`, retain rows and original task routes. If task-domain schema downgrade is needed, freeze writes and restore its own verified task DB backup; a platform/artifact backup cannot replace the task DB restore point. Evidence boundaries are in the [delivery register](../../development/agent-workbench/delivery.md#交付登记表).

## Task W3: Persistent inbox projection and read markers

W3 backend is checkpointed in `efbbb72`; its independent route/composition are `hub/http/workbench_inbox_routes.py` and `hub/composition/workbench_inbox.py`. Four source adapters are `native_session_inbox.py`, `platform_run_inbox.py`, `prompt_queue_inbox.py`, and `workflow_inbox.py` under `hub/infrastructure/`. The frontend and shell wiring passed the parent fresh integration run and are checkpointed in `454954b`. W3 is a read-only, bounded projection over existing source authorities: it stores occurrence summaries and read markers only, never execution, approval, answer, acceptance, retry, cancellation, or unknown-reconciliation authority. It does not provide push notifications or promise durable capture of transient states; those require the separate O outbox work.

**Files and ownership boundaries:**

- Create `hub/domain/workbench_inbox.py` for strict occurrence, resolution, stored-item and public-page DTOs; cursor and notice-class validation; allowlisted public serialization.
- Create `hub/infrastructure/workbench_inbox_repository.py` for explicit platform inbox migration, schema inspection, bounded occurrence upsert/reconciliation, immutable-cursor reads, and idempotent read receipts. Extend `hub/infrastructure/platform_db.py` only to validate this independent domain marker before baseline DDL and expose explicit migration wiring.
- Create `hub/application/workbench_inbox_service.py` to coordinate source-specific fresh authorization, bounded source pages, projection reconciliation, actor-scoped pagination, `mark_read`, and `open` lookup. It must not call business mutation methods.
- Extend `hub/http/workbench_routes.py` and `tests/test_workbench_http.py` with inbox page, mark-read and open endpoints. Extend `hub/composition/workbench.py` with independent default-off inbox and inbox-migration gates.
- Add source-local metadata-only observer/query methods in `hub/infrastructure/session_repository.py` and `hub/application/session_service.py`; `hub/infrastructure/platform_db_runs.py` and `hub/infrastructure/platform_db_legacy_tasks.py`; `hub/infrastructure/prompt_queue_repository.py` and `hub/application/prompt_queue_service.py`; and `hub/infrastructure/workflow_repository.py`, `hub/infrastructure/workflow_control_repository.py`, `hub/infrastructure/workflow_operator_repository.py` / `hub/application/workflow_operator.py`. Original source writers persist entry/resolution evidence in their own existing transactions; observers never write source state. Do not implement any observer by scraping public detail DTOs or calling a mutating snapshot/reconciliation method.
- Add exact ordinary-account endpoint authorization in `hub/accounts/http.py`; source kinds that are not currently authorized are omitted. Add independent inbox domain metadata to `deploy/auto_release.py`'s platform schema fingerprint. Update the source backup/restore tests for every database actually migrated.
- Create `tests/test_workbench_inbox.py`; extend source-specific repository/service tests for native interactions, platform run transitions, queue unknowns and workflow delivery projections. Keep source implementations in their owned store and never write a cross-database transaction abstraction.

**Notice classes:**

```python
NoticeClass = Literal[
    "native_pending_question", "native_failed", "native_unknown",
    "platform_failed", "platform_unknown", "platform_waiting_approval",
    "queue_unknown", "workflow_failed", "workflow_unknown",
    "workflow_waiting_acceptance",
]
SourceStatus = Literal["ok", "partial", "unavailable"]
```

**Occurrence and source-revision contract:**

The internal uniqueness key is `(owner_id, source_kind, source_id, occurrence_revision, notice_class)`. `occurrence_revision` identifies one user-visible occurrence and does not change when unrelated source metadata changes. `source_revision` records the current authority revision observed while building or opening that occurrence; it is used for fresh inspection and evidence checks, not as a substitute occurrence key. Both are canonical bounded strings, with source-specific validation before persistence. `source_id` is internal only.

```python
@dataclass(frozen=True)
class InboxOccurrence:
    owner_id: str                         # internal owner scope
    source_kind: Literal["platform", "native", "queue", "workflow"]
    source_id: str                        # internal canonical source identity
    occurrence_revision: str              # stable identity of this notice occurrence
    source_revision: str                  # current source version seen by observer
    notice_class: NoticeClass
    occurred_at: str
    summary_code: str                     # fixed allowlist; no source body/title
    evidence_digest: str | None

@dataclass(frozen=True)
class InboxResolution:
    source_kind: str
    source_id: str
    occurrence_revision: str
    notice_class: NoticeClass
    evidence_kind: str                    # fixed source-specific allowlist
    evidence_revision: str
    evidence_digest: str | None

@dataclass(frozen=True)
class InboxObservationPage:
    occurrences: tuple[InboxOccurrence, ...]
    resolutions: tuple[InboxResolution, ...]
    next_scan_cursor: str | None
    snapshot_watermark: str
    source_status: SourceStatus
    warning_code: str | None

@dataclass(frozen=True)
class InboxItem:
    item_id: str                          # server-issued opaque ID
    source_kind: str
    source_ref: str                       # actor- and kind-bound opaque ref
    occurrence_revision: str              # opaque public version, never raw identity tuple
    source_revision: str                  # opaque public authority version
    notice_class: NoticeClass
    summary: str                          # generated only from summary_code
    deep_link: str                        # same-origin route with opaque ref
    state: Literal["unread", "read"]
    resolved: bool
    occurred_at: str
    read_at: str | None
    resolved_at: str | None
    source_status: SourceStatus

@dataclass(frozen=True)
class InboxPage:
    items: tuple[InboxItem, ...]
    next_cursor: str | None
    source_status: SourceStatus
    partial_sources: tuple[str, ...]
    warning_codes: tuple[str, ...]

class InboxObserver(Protocol):
    def observe(self, actor: str, *, after_cursor: str | None, limit: int) -> InboxObservationPage: ...
    def authorize_item(self, actor: str, occurrence: InboxOccurrence) -> bool: ...
    def inspect_occurrence(self, actor: str, occurrence: InboxOccurrence) -> InboxObservationPage: ...

class WorkbenchInboxService(Protocol):
    def page(self, actor: str, *, limit: int = 50, cursor: str | None = None) -> InboxPage: ...
    def mark_read(self, actor: str, item_id: str, request_id: str) -> InboxItem: ...
    def open_item(self, actor: str, item_id: str) -> dict[str, str]: ...
```

Public serialization is an explicit allowlist. It excludes `owner_id`, source database keys, native paths, command/request IDs, token/cookie/credentials, question text, queue body, workflow definitions, transcript/event bodies and model/tool output. Internal occurrence tuples are canonically hashed or sealed; public `occurrence_revision`/`source_revision` are actor- and purpose-bound opaque versions, never concatenated IDs. `summary_code` maps to bounded generic localized text; unknown codes fail closed. `source_ref` and cursor are authenticated opaque envelopes; neither is client-selected authority. The `open` result contains only a same-origin deep link, and its source lookup rechecks authorization immediately before returning it. `authorize_item` checks the internal occurrence; denial hides the item and a checker/storage failure raises a bounded unavailable error rather than authorizing from cached data.

**Source authority and exact evidence rules:**

| notice class | indexed bounded source and authority | occurrence identity | explicit resolution evidence |
|---|---|---|---|
| `native_pending_question` | `SessionRepository.interaction_requests` metadata, under current native operator/admin authorization | `(session_id, request_id, sequence)` | Add resolution kind/sequence written only by a stored real `interaction_response` or an ordered session-close expiry. `finish_interaction()` setting `status='answered'` after a command is merely queued is **not** proof that the native engine answered. Never select `payload` or `answer`. |
| `native_failed`, `native_unknown` | `sessions` state projection with current native admin/operator and session access checks | `(session_id, attempt_id, state_entry_sequence)`; this new source-local sequence advances only when accepted state actually changes | A newer accepted, source-authorized state sequence for the same attempt that leaves failed/unknown, or an explicit terminal replacement with sequence evidence. `state_sequence=0`, default `unknown`, PTY best-effort and absent session rows produce no occurrence. |
| `platform_failed`, `platform_unknown` | owner-scoped `runs.state` query in `PlatformRepository` | `(run_id, attempt, state_transition_sequence)` | A later state transition sequence for the same run/attempt that leaves the notice state, or an explicit terminal resolution. Do not infer sequence from `updated_at` or `MAX(run_events.sequence)`: `set_run_state()` can change state without an event and unrelated events also advance. |
| `platform_waiting_approval` | owner-scoped run state under the existing platform conversation authorization | `(run_id, attempt, state_transition_sequence)` | A later state transition sequence leaving `waiting_approval`, or an explicit terminal state. Browser submit grants are permissions already issued and are not requests awaiting approval. |
| `queue_unknown` | metadata-only query of `prompt_queue_items`/`prompt_queue_events`; reuse fresh `PromptQueueService.read_context()`/queue scope and account admission | `(item_id, command_id, attempt_id, target_digest, event_id)` for the transition into unknown | A newer exact reconciliation for the same command, attempt and target digest. A successful `appended` receipt, elapsed TTL, new command, or read marker does not resolve it. Never use queue `snapshot()`: it can expire items, purge bodies and decrypt queue text. |
| `workflow_failed`, `workflow_unknown` | owner-scoped indexed `workflow_runs` candidates plus bounded current-step evidence from `WorkflowOperatorRepository` | `(workflow_id, step_key, generation, state_entry_event_sequence)`; write the exact state-entry event sequence into the step in its transition transaction | New authoritative projection/event for the same step generation that leaves the unresolved state; a new generation alone does not prove the old dispatch outcome. |
| `workflow_waiting_acceptance` | Reuse the same current delivery projection as `_detail()` and `acceptance()`, including evidence validation, required outputs and `delivery_digest` | `delivery_digest` is the occurrence revision; current workflow `revision` is source revision | Acceptance/rejection for the same delivery digest, or digest invalidation by source change. Extract a shared pure digest/projection helper; do not fork `_detail()` logic or trust cached `acceptance_state='pending'`. |

The existing native indexes are machine/attempt/directory indexes, not notice-state indexes. Native observation needs dedicated `(status,session_id,request_id)` on interaction requests and `(current_state,session_id)` / `(status,session_id)` on session metadata, with a hard per-state candidate budget and metadata-only columns. Platform already has `idx_runs_owner_state_created(owner_id,state,created_at)`; queue has `idx_prompt_queue_owner(operator_id,state,item_id)`. Their continuation predicates must match their indexes and stable tie-breakers. Workflow's `workflow_due(owner_id,execution_state,...)` can narrow execution states, but a waiting-acceptance query needs a reviewed owner/state/acceptance-required/workflow-id index. An event lookup by queue item needs `(item_id,event_id DESC)`, not an unbounded filter over the session's full history. `EXPLAIN QUERY PLAN` plus SQL trace/candidate counts must verify every chosen predicate; a `LIMIT` after a full scan is insufficient. Existing metadata without a global change cursor is traversed in bounded keyset sweeps, reports incomplete coverage explicitly, then starts a new sweep; W3 does not invent a durable event guarantee from polling.

Where a source cannot provide its required monotonic transition evidence, its adapter returns `partial`/`unavailable` and does not create or resolve an occurrence from timestamps, missing values, or absence in a later page. A same-state observation, reason update or unrelated workflow event updates only `source_revision`; it does not restart the occurrence. Preserve the original entry sequence in bounded source metadata, or return partial when it cannot be proven without scanning history. Failure notifications have no generic success rule: a new successful task does not resolve an earlier failed task. Only an explicit source-specific supersession relation or authoritative resolution evidence can do that. Source query failure, truncation, revoked authorization, missing rows, partial scans or cross-store inconsistency never bulk-resolve prior items. Revoked items are hidden without returning their summary; revocation is not resolution.

**Migrations and SQLite boundary:**

- Add a W3-specific `workbench_inbox_schema_meta(singleton,schema_version,minimum_reader_version)=(1,1,1)` in the existing `platform.db`. Do not allocate or reinterpret global platform schema versions and do not create another global database. Ordinary startup validates the independent marker, complete tables/indexes and reader version even when inbox gates are off; it permits a fully absent optional schema but rejects partial/future schema before base DDL. Revalidate after `BEGIN IMMEDIATE` and before any schema write, preserving the database on rejection.
- `platform_workbench_inbox_v1` creates `workbench_inbox_items`, `workbench_inbox_read_receipts`, and `workbench_inbox_projection_state`. Use an autoincrement immutable `inbox_cursor`; a unique opaque `item_id`; bounded summary/evidence metadata; read/resolved timestamps; and source status. Add unique `(owner_id,source_kind,source_id,occurrence_revision,notice_class)`, `(owner_id,inbox_cursor)`, and the exact owner/read/resolved pagination indexes. Receipt uniqueness is `(owner_id,request_id_digest)` and stores the canonical item/request digest so same-request replay is idempotent and token reuse for a different item conflicts. Projection state is independently keyed by `(owner_id,source_kind)` and stores scan cursor, watermark, last successful poll and bounded warning code.
- The platform run `state_transition_sequence` advances transactionally only when `runs.state` actually changes; audit every writer in `platform_db_runs.py` and `platform_db_legacy_tasks.py`, including claim/requeue, cancellation, finish, legacy wait and recovery. Add `platform_workbench_run_state_meta(singleton,schema_version,minimum_reader_version)=(1,1,1)` and owner/state/sequence index. Legacy rows without reliable sequence are not assigned fabricated history; they remain partial until a new authoritative transition. The platform DB and its artifacts are one `PlatformBackupService` backup/restore unit. Take one pre-change backup before either platform migration, freeze platform writers across backup and both migrations, and fingerprint the inbox and run-transition domain reader markers for rollback detection; keep W1's separate existing directory marker unchanged.
- Native interaction resolution and native-state entry evidence live in the existing session metadata DB. Add `session_workbench_inbox_meta(1,1,1)`, `resolution_kind/resolution_sequence` for interactions, and `state_entry_sequence` for sessions. `state_entry_sequence` changes only when a trusted accepted state changes; same-state refresh must not replace the entry identity. Update the original event writer transaction to persist actual interaction response/close evidence; never set resolution merely because the answer command was queued. Back up and migrate the session DB independently; the platform backup does not cover it. The explicit W3 migration validates the existing session schema and adds only these columns/indexes under its own transaction; ordinary session startup validates an installed marker but never applies this extension implicitly.
- The queue observer uses the existing supervisor command DB and adds only `supervisor_workbench_inbox_meta(1,1,1)` plus the minimum item/event index if inspection proves one is required. Back up that DB independently. Workflow's step-entry evidence lives in `platform.db`: add a bounded `state_entry_event_sequence` to each current step, and set it to the exact workflow event sequence in the same transaction as the corresponding state transition. Keep event payloads private and use `workflow_due` plus a dedicated bounded owner/state/acceptance index. Workflow tables share the platform backup, but workflow remains their authority. If queue storage needs an extension, its explicit migration validates and applies only within the command DB's own writer transaction; ordinary queue startup validates an installed marker and does not migrate implicitly.
- Each SQLite store has its own migration transaction and restore point. There is no transaction, snapshot or backup claim spanning platform, session, supervisor-command and transcript stores. The W3 projection reconciles each successful source batch in the inbox DB transaction after the source page has been read; durable cross-store delivery belongs to O's outbox contract.

**Pagination, scan budgets and read idempotency:**

- Source polling uses a durable per-owner/per-source scan cursor and fixed page limit. Each source query uses its supporting index and a hard `LIMIT`; cap each source observation at 32 candidates and total candidates per request at 128. Workflow recomputation is further capped at 8 workflows and 8 current steps per workflow. Never fill a page by an unbounded loop.
- Public inbox `limit` is strict integer 1–100, default 50. Its separate opaque cursor binds `actor_scope`, source/filter digest, independent inbox schema version, immutable `snapshot_cursor`, and `before_cursor`. The SQL seek uses `(owner_id,inbox_cursor)`; ordering never uses mutable `updated_at`. Cursor validation precedes any repository query and rejects actor/filter/schema mismatch.
- Projection scan cursors and public page cursors are different protocols. An empty page or one full page does not imply a complete source snapshot. Return `partial_sources` and warning codes when any observer is partial/unavailable; continue showing already persisted occurrences as unresolved. The public snapshot freezes occurrence insertion range only, not cross-database source state, read markers or resolutions.
- `mark_read` verifies the current actor, source authorization and item ownership; hashes a validated `request_id`; inserts the unique receipt and sets `read_at` only once in a short `BEGIN IMMEDIATE` transaction. Repeated same request/item returns current state without a second side effect; same request with another item returns `idempotency_conflict`. It never changes `resolved_at` or source state. Click/open performs a fresh source lookup and authorization; GET, read and open never dispatch or approve a business operation.

**HTTP and access contract:**

```text
GET  /api/workbench/inbox?limit=1..100&cursor=<opaque>
POST /api/workbench/inbox/<opaque-item-id>/read
     {"request_id":"..."}
GET  /api/workbench/inbox/<opaque-item-id>/open
```

`workbench_inbox_enabled` and `workbench_inbox_migrations_enabled` default to false and are independent of W1 directory migration. With inbox disabled, the routes/service are absent; with migration enabled but inbox disabled, only the reviewed explicit migration runs. Ordinary account authorization is an endpoint allowlist for the three inbox routes only, and only platform occurrences are visible to an ordinary account after current owner checks. Do not add the `workbench` blueprint to `USER_BLUEPRINTS`. Native, queue and workflow records retain their existing admin/operator, session access, account binding and workflow authorization; every list, mark-read and open operation rechecks the current actor/source grant. Revoke/read races must fail closed and return no cached summary.

**Reviewable implementation steps:**

- [ ] **Step 1 — Pin the domain and DTO contract.** Create `tests/test_workbench_inbox.py` pure-domain cases for occurrence-key stability versus source-revision changes, notice-class allowlist, opaque public refs, forbidden body/path/command fields, cursor tamper/cross-actor/cross-filter/schema rejection, and `read != resolved`. Add `hub/domain/workbench_inbox.py` with the DTOs above and canonical validation only. Run `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_workbench_inbox.py -q -p no:cacheprovider`; new cases must first fail for missing symbols and then pass without touching a source database.
- [x] **Step 2 — Specify and test inbox schema inspection.** Add migration tests for absent schema, supported schema, malformed column/index, partial object set, future reader, duplicate occurrence key and migration interruption. Define exact DDL/index declarations in `hub/infrastructure/workbench_inbox_repository.py`; make ordinary inspection read-only and ensure unsupported state raises before any DDL.
- [x] **Step 3 — Implement explicit inbox migration and backup.** Wire only `platform_workbench_inbox_v1` behind `workbench_inbox_migrations_enabled`; take `PlatformBackupService` DB+artifacts backup before opening the writer transaction; execute DDL/backfill atomically and validate before commit. Keep global platform schema version unchanged, add the independent reader marker to `deploy/auto_release.py`, and test backup restore plus failure rollback. No startup or `workbench_enabled` path may silently migrate.
- [x] **Step 4 — Add immutable bounded inbox repository operations.** Test and implement `reconcile_page(actor, source_kind, page: InboxObservationPage)`, `page(actor, limit, snapshot_cursor, before_cursor)`, and `mark_read(actor, item_id, request_id, now)`. Retain the source page's status, watermark and scan cursor as one envelope; reject resolutions on partial/unavailable envelopes. Upsert on the exact occurrence key, mutate a row only for that same occurrence, apply `InboxResolution` only with `source_status='ok'` and matching evidence identity, preserve stable `inbox_cursor`, and make receipts idempotent under concurrency.
- [x] **Step 5 — Implement native metadata observation and resolution evidence.** Add native source tests before repository code. Add indexed bounded `observe_inbox(actor, after_cursor, limit)` in the session authority path: pending questions select only request identity/sequence/status metadata; failed/unknown require nonzero trusted `state_entry_sequence` and same-attempt identity. Add `resolution_kind/resolution_sequence` only advances from stored `interaction_response` or ordered close expiry; queued answer dispatch does not resolve. Test pending→queued-answer remains unresolved, real response/close resolves, same-state refresh keeps occurrence identity, unknown sequence 0 is ignored, access revocation hides summaries, and query plans use the new indexes. Take a session DB backup and run its migration independently.
- [x] **Step 6 — Implement platform state-transition evidence.** Add `platform_workbench_run_state_meta` and a run transition sequence advanced transactionally by every state-changing writer in `platform_db_runs.py` and `platform_db_legacy_tasks.py`, plus indexed owner/state/sequence reads returning bounded metadata. Never infer it from `updated_at` or `run_events`; legacy rows lacking sequence return partial until a valid new transition. Query owner-scoped `browser_submit_approvals` only if needed to explain their own explicit state; do not label an already granted approval as waiting. Test repeated waiting_approval on one attempt produces distinct occurrences and unrelated run events do not change occurrence identity. Back up the platform DB+artifacts once before either platform schema change, freeze platform writers across both explicit migrations, and test restoring that backup.
- [x] **Step 7 — Add a metadata-only queue unknown observer.** In `PromptQueueRepository`, query only owner-scoped `unknown` item columns and the exact `prompt_queue_events.event_id` transition. Reuse `PromptQueueService.read_context` for live queue scope and account binding. Do not call `snapshot`, `_expire`, `_purge_terminal_bodies`, decrypt, `_reconcile`, `promote` or supervisor dispatch. Test owner isolation, exact command/attempt/target identity, resolution only by a later exact reconciliation, and unavailable command DB returns partial without resolving old records. Add an item/event index only when `EXPLAIN QUERY PLAN` proves the existing indexes insufficient; back up the supervisor-command DB separately before any migration.
- [x] **Step 8 — Add workflow candidate projection without duplicating policy.** Extract a pure shared delivery digest/projection helper from `WorkflowOperatorRepository._detail()` and use it from both detail/acceptance and the new bounded observer. Add `state_entry_event_sequence` to workflow steps, recording the exact event sequence in each existing state-transition transaction; same-state projections do not create a new occurrence. Query at most 8 owner-scoped failed/unknown/waiting candidates using reviewed indexes; load at most 8 current steps and bounded evidence per workflow; never call acceptance or controls. Key waiting acceptance by `delivery_digest`, keep workflow revision separately, and resolve only same-digest acceptance/rejection or digest invalidation. Test same-digest revision noise, new digest, invalidated prior decision, unknown step generation and per-workflow bounds.
- [x] **Step 9 — Implement source orchestration and authorization.** Add `WorkbenchInboxService` with per-source fixed scan budget, independent durable scan state, authenticated opaque public cursor, bounded warning aggregation and explicit partial semantics. Recheck current actor for page, mark-read and open. Add route registration behind independent default-off inbox gate; allow ordinary accounts only the exact inbox GET/read/open endpoints and only owner-authorized platform items. Native/queue/workflow require their existing operator/admin/source rules. Test role revocation between every operation and ensure no cached text/ref survives denial.
- [x] **Step 10 — Add HTTP security, pagination and cross-source failure tests.** Strictly validate one query value, JSON shape and request id; apply no-store headers and existing origin checks on POST. Assert snapshot pagination has no duplicate/loop, per-query SQL limits, 128 total source candidates maximum, max 8 workflow candidates, read receipt replay/conflict, no business operations on GET/read/open, partial/error source never resolves, deleted/revoked objects are hidden, and no raw source ID or body appears in responses.
- [x] **Step 11 — Validate every migration/backup boundary.** Test supported, partial and future inbox markers fail before base DDL, including a two-connection writer race with schema mutation after preflight. Test independent backup/restore and rollback for platform DB+artifacts, session metadata DB, and supervisor command DB if it was migrated. Prove no cross-store atomicity claim and no restore of an unrelated DB when one source migration fails.
- [x] **Step 12 — Run W3 and authority regressions（历史 checkpoint 证据）.** 总控在 `efbbb72` 执行 [实现证据中的完整 22 文件命令](../../development/agent-workbench/references.md#实现阶段证据与限制2026-12-02)，结果 `613 passed, 1 skipped, 3 subtests passed in 22.81s`。下列早期 command 是开发入口示例，不能替代该次实际记录：

  ```sh
  PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
    tests/test_workbench_inbox.py tests/test_workbench_service.py tests/test_workbench_http.py \
    tests/test_session_query_api.py tests/test_session_access_consistency.py tests/test_session_interactions.py \
    tests/test_workflow_http.py tests/test_workflow_coordinator.py \
    tests/test_prompt_queue_service.py tests/test_prompt_queue_repository.py \
    tests/test_platform_conversation.py tests/test_platform_conversation_history.py \
    tests/test_platform_backup.py tests/test_auto_deploy.py -q -p no:cacheprovider
  ```

  Checkpointed as `efbbb72 feat(workbench): persist bounded source-authorized inbox evidence`; the recorded regression covers inbox/query limits, source authority and backup/restore boundaries. The original red run in Step 1 remains unchecked because this update has no captured red output. Later receipt/frontend changes require their own fresh joint verification; the historical W3 result does not cover them.

**W3 rollback:** Disable `workbench_inbox_enabled`, stop inbox polling/routes, and retain projection/read rows as inert audit data. Keep all source state machines active. If restoring schema is necessary, restore the pre-W3 platform DB+artifacts, session DB, or supervisor-command DB only from that store's own verified backup. Never delete read markers, infer resolution from rollback, or restore one SQLite store from another store's backup.

### W3 frontend integration contract / local work

- Existing `GET /api/workbench/capabilities` gains optional strict boolean `inbox_enabled`, derived from the actually composed `workbench_inbox` service and served `no-store`. Missing field on an older Hub is false. W1 fresh capability discovery must succeed before enabling W3 UI; discovery failure closes it, and route resume disables first before rediscovery.
- Canonical internal locator is `/workbench?inbox=wbi_<32lowerhex>`. Reject duplicate or extra query values, fragments, noncanonical encoding and malformed opaque item IDs before lookup; no raw source ID becomes a route key.
- `frontend/assets/api/workbench-inbox-contracts.js` owns strict inbox DTO parsing; `views/workbench/inbox.js` re-exports for existing unit interfaces. Only client API wrappers issue HTTP and parse the response. No generic source-action dispatch is added.
- Local UI/Workflow-deeplink/inbox-HTTP worker evidence is separate from the parent integration run. Parent wiring is complete locally; fresh frontend integration is 236 passed, 2 subtests, 0 failed in 102.24s (session 6578), and inbox shell union is 47 passed in 12.68s. Each viewport recorded 27 requests, 1 read-marker POST, 1 open GET and 0 errors; gate-off recorded 0 inbox requests. Exact frontend files are checkpointed in `454954b`. Gate-off and old-Hub capability behavior fail closed.

## Task W4: Typed refs, drafts, panes, read positions and recovery UI

### W4 execution audit / staged delivery (2026-12-02)

- W4a checkpoint is `04aa071`; W4c original-authority receipt backend and readonly fences are checkpointed in `1a63a27`. W4b+c frontend and the original Workflow deep link are checkpointed in `454954b`; fresh frontend integration is 236 passed, 2 subtests, 0 failed in 102.24s (session 6578), and readonly authority is 13 passed in 1.01s. The detailed local browser evidence and limits are recorded in [implementation evidence](../../development/agent-workbench/references.md#实现阶段证据与限制2026-12-02), not promoted to release acceptance.
- W1 already supplies `views/workbench.js`, `views/workbench/directory.js`, `api/workbench-contracts.js`, the directory API wrappers, `test_workbench_frontend.py`, and `workbench_browser.cjs`; extend these files instead of creating parallel implementations. W2 profile APIs/journals remain their own authority and are not migrated into the Workbench database.
- Stage W4a freezes the persistence boundary first: add `workbench/{refs,scope,journal,pending-operations}.js`, `tests/test_workbench_journal.py`, and `tests/fixtures/frontend/workbench_journal_browser.cjs`. Do not change shell routing, old chat pages, shared styles, or source business APIs in this stage. `createWorkbenchScope({apiOrigin,accountId,ref})` uses canonical HTTP(S) origin plus API base pathname, stable authenticated account ID, and strict opaque typed ref. `createWorkbenchJournal({scope,...})` owns the four stores below; `clearWorkbenchJournalAccount({apiOrigin,accountId,...})` is an explicit shell integration boundary for the next stage.
- Store only opaque typed refs as source identity, never resolved native paths/source IDs or authentication tokens. Draft and layout/read-position writes use revision compare-and-set; conflict preserves the attempted text in memory for an explicit user resolution. Draft quota is 100 nonempty records and 2 MiB of UTF-8 text per account/API base. Quota failure never evicts an unconfirmed operation. Pending identity and payload are immutable; confirmations retain a local receipt so a late lookup 404 cannot recreate a completed request.
- Account revocation writes a durable lifetime/tombstone before asynchronous IndexedDB cleanup, immediately clears subscribed memory in every tab, and fences old readers/writers by lifetime. Failed/blocked cleanup remains closed across reload; an old cleanup cannot delete or authorize a newer account lifetime. Normal route disposal/reload preserves durable recovery and only detaches memory/listeners.
- W4a originally left protocols without source-owned GET receipts `unknown_unsupported`. Local W4c now adds `GET /api/workbench/sessions/<opaque-ref>/receipt?kind=&protocol=&token_digest=` and strict adapters for platform turns, native messages, queue submission and queue mutation. It never calls the queue's legacy read-only POST lookup during recovery. Public URLs carry only digests and opaque identity; each protocol derives its own payload proof independently. Platform proof requires `text_and_token_v1`, so richer platform payloads remain unsupported; mutation proof requires a stable authenticated account. Profile create/mutate remain their own journal/recovery boundary. Receipt routes are not business dispatch. Fresh combined fixture verification passed; backend is checkpointed in `1a63a27` and frontend in `454954b`. Release acceptance remains open.
- Stage W4b must give Workbench one route-cache owner (current kind/ref route keys otherwise multiply four-pane workspaces), wire account/API base and shell logout cleanup, and add lightweight source adapters. Reuse native reader/state/render primitives rather than mounting a complete old chat page. Maximum four panes, one transcript scheduler per pane, hard state/DOM/byte budgets, and separate transport/history/read cursors remain required; older-history reads must not grow the existing native/platform buffers without bound. W3 inbox and W5 Muse remain independently gated dependencies.
- Stage W4a acceptance uses real Chrome IndexedDB and separate pages for CAS/revocation, blocked cleanup followed by reload, account/base-path isolation, draft quota, immutable pending and late-404 confirmation races, and records zero business POSTs during recovery. W4b local four-pane/mobile/fake-clock ten-minute evidence, fresh joint verification and checkpoint `454954b` are recorded below.

**Evidence-backed staged checklist:**

- [x] W4a: account/API-base/typed-ref scope, draft CAS/quota and immutable pending stores checkpointed in `04aa071`.
- [x] W4a: durable revocation lifetime, blocked cleanup, late-404 receipt preservation and zero-POST recovery fixture delivered.
- [x] W4b local fixture: 1440/390px four-pane layout, per-pane event/byte bounds and fake-clock ten-minute stream observed; this is not walltime or real-model load.
- [x] W4c local fixture: original platform POST committed then response dropped; production `create_app` composition GET proof recovered it after remount with one POST per viewport.
- [x] W4c backend: source-owned receipts and strict read-only authority checkpointed in `1a63a27`.
- [x] W4b+c: parent fresh frontend integration passed with 236 passed, 2 subtests and 0 failed in 102.24s (session 6578); readonly authority 13 passed in 1.01s.
- [x] W4b+c frontend: exact integration files checkpointed in `454954b` (46 files, 4480 additions).
- [x] W3 inbox frontend integration locally complete; inbox shell union 47 passed in 12.68s, independent gate-off has no inbox requests.
- [x] W3 frontend exact files checkpointed in `454954b`; final inbox shell plus XSS fresh run is 8 passed in 7.20s.
- [ ] W5 Muse separately implemented and accepted under its independent gate.

**Files:**
- Create: `frontend/assets/views/workbench/refs.js`
- Create: `frontend/assets/views/workbench/directory.js`
- Create: `frontend/assets/views/workbench/drafts.js`
- Create: `frontend/assets/views/workbench/pending-operations.js`
- Create: `frontend/assets/views/workbench/panes.js`
- Create: `frontend/assets/views/workbench/read-positions.js`
- Create: `frontend/assets/views/workbench/inbox.js`
- Create: `frontend/assets/views/workbench/index.js`
- Create: `tests/fixtures/frontend/workbench_browser.cjs`
- Create: `tests/test_workbench_frontend.py`
- Modify: `frontend/assets/api/client.js`, `frontend/assets/api/contracts.js`, `frontend/assets/app.js`, `frontend/assets/shell/navigation.js`, `frontend/assets/routes.js`, `frontend/assets/views/conversation-target.js`, `hub/http/pages.py`
- Modify: `frontend/assets/views/sessions.js` only to integrate the merged PR169 loaded-row overview without duplicating global stats

**Interfaces:**

```javascript
// frontend/assets/views/workbench/refs.js
export function parseWorkbenchRef(raw) {
  // returns {kind: 'platform'|'native'|'muse', id: opaqueString}
  // throws ContractError on extra fields, empty id, path-like id, or unknown kind
}

// frontend/assets/views/workbench/panes.js
export function createWorkbenchPaneController({ref, client, reader, draftStore, positionStore, identityLifetime}) {
  return {mount, suspend, resume, dispose, focus, close};
}

// frontend/assets/views/workbench/pending-operations.js
export async function recoverPendingOperation({accountScope, operation, client}) {
  // may issue only the original protocol's GET/lookup; never POST
}
```

IndexedDB database is `fleet-workbench-v1` with stores `drafts`, `pending_operations`, `pane_layouts`, and `read_positions`. Keys include canonical API origin, authenticated account id and typed source ref. Drafts are capped at 100/account and 2 MiB/account; max panes is 4, mobile has one active pane, and each pane retains at most 500 visible events. A pending record stores immutable operation payload, client token/request id, protocol name, typed ref, creation time and recovery state; it is not a generic POST queue.

**Implementation steps:**

- [ ] **Step 1: Write contract/parser tests before view code.** Test typed refs, source-specific deep links, missing/unknown capability, malformed cursor/revision, account/origin scope, no raw native path/token in DOM or IndexedDB, and the rule that a failed workbench endpoint never falls back to `/messages`.
- [ ] **Step 2: Run parser and browser fixture tests to observe failure.** Run `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_workbench_frontend.py -q -p no:cacheprovider`; expected result is missing module/controller symbols. Keep `tests/test_native_chat_frontend.py` as the old behavior baseline.
- [ ] **Step 3: Add one API boundary and strict response parsing.** Extend `client.js` with `listWorkbenchSessions`, `listWorkbenchInbox`, `markWorkbenchRead`, `listAgentProfiles`, `mutateAgentProfile`, and `launchAgentProfile`. Parse every response through `contracts.js`; reject unknown fields where the contract is strict and map `source_status`/capabilities without guessing. View modules must not call `fetch` directly.
- [ ] **Step 4: Implement scoped IndexedDB stores.** Use a canonical scope key `{origin, authenticatedAccountId, typedRef}`. Store drafts before any POST, preserve unconfirmed pending operations across refresh, enforce 100/2 MiB limits, keep over-quota text in memory with a visible user action, and never silently drop an unconfirmed operation. Token/edge mode without stable account id uses memory only.
- [ ] **Step 5: Implement recovery without replay.** On route resume, recover a pending record by calling only its protocol lookup/GET with the original token/request id. If lookup says unknown, display unknown and require explicit user action; do not issue the original business POST. On logout/account switch, abort active readers, clear sensitive view memory, and prevent old generation responses from writing into the new account scope.
- [ ] **Step 6: Implement four independent panes.** Each pane owns its typed ref, draft, transport cursor, read position, event buffer and focus. The active pane uses the existing live reader rate; background panes use summary/slow wake. Closing a pane only removes its layout entry and never calls cancel/stop. Mobile uses one active pane while preserving layout refs for return.
- [ ] **Step 7: Bound event and scroll state.** Keep transport cursor separate from user read position; cap visible events at 500 per pane; load older history only from the source cursor with bounded pages. Reuse `app.js` suspend/resume, `identityLifetime`, and abort generation. Persist scroll/read positions by typed ref and account scope; never merge histories by display name.
- [ ] **Step 8: Apply the UI component gate and accessibility checks.** Before custom markup, run the awesome-ui-kit lookup required by the UI skill and record the selected existing ChatPromptInput/pane/timeline primitives in the implementation PR. The fixture must cover keyboard navigation, focus restoration, screen-reader labels, 1440px and 390px layouts, and no horizontal overflow. This is a lookup/reuse requirement, not permission to copy tarobird code.
- [ ] **Step 9: Add end-to-end browser fixture.** `tests/fixtures/frontend/workbench_browser.cjs` must simulate platform/native cards, four panes, independent input/drafts/scroll, refresh/navigation/back, offline draft recovery, account switch, stale response, close-without-cancel, draft quota, pending lookup with zero POST count, a ten-minute four-pane stream with bounded DOM/event memory, and integration with the already-merged PR169 overview assets.
- [ ] **Step 10: Verify frontend and old navigation.** Run:

  ```sh
  PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
    tests/test_workbench_frontend.py tests/test_frontend_contracts.py \
    tests/test_native_chat_frontend.py tests/test_navigation_sessions.py \
    tests/test_package_frontend_release.py -q -p no:cacheprovider
  ```

  Run the fixture with the repository’s configured Playwright module/channel and retain screenshots plus request counts for 1440px and 390px. Expected result: all workbench fixture assertions pass, old routes remain usable, and no automatic business POST occurs during recovery. Checkpoint as `feat(workbench): add typed multi-pane recovery UI` in the execution branch.

**W4 rollback:** Hide/remove the workbench route through the gate and leave old routes active. IndexedDB stores may remain inert local cache; no server operation is triggered by their presence. A user logout still clears active sensitive memory even while the route is disabled.

## Task W5: Muse typed binding and bounded catalog

**Detailed execution plan:** [Workbench Muse W5](2026-12-02-workbench-muse.md) is the implementation authority for M1–M6, file ownership, versioned public DTOs, immutable account/revision/source bindings, byte/query limits, explicit platform/Muse schema+backup boundaries and source-owned read-only receipts. M1–M6 are integrated on the current feature branch; fresh validation and checkpoint SHA are recorded in [delivery](../../development/agent-workbench/delivery.md#交付登记表). The preceding W1–W4 contracts do not enable W5; its source and migration gates remain independent and default off.

**Frozen source constraints:**

- The audited upstream list has no established pagination. Explicit refresh makes one bounded list request; the local catalog remains `partial`, including a short/empty successful list. HTTP pagination only reads the bounded local insertion snapshot. No invented upstream `limit`/`cursor`, recursive scan or fake completeness.
- Public routes use opaque `account_ref` and session refs under the separate `/api/workbench/muse` blueprint. Raw `account_id`, `connection_revision`, upstream session/approval IDs and credentials remain server-only. Every operation rechecks the immutable binding, current owner/account/revision and original Muse authority.
- New platform storage is implemented in `hub/infrastructure/platform_db_workbench_muse.py`; new domain `MuseWorkbenchTokenCodec` inherits existing binding refs and owns four purpose-separated Muse tokens. Shared W1 codec remains unchanged. Refresh claim and completion use separate short transactions around source I/O.
- Original `MuseService.status → audit` and account lease can write the private store. Strict receipt recovery uses dedicated local `mode=ro` / `query_only` readers and never calls status/audit/maintenance/lease/upstream. Live history/approval reads retain the original lease and are not described as zero-write SQLite paths.
- Original send/cancel/decision fingerprints and receipt namespace remain authority. W5 proof participates in the same private Muse claim transaction; retained proof with missing source evidence cannot restart an operation. Approval tokens can fan into the same original decision receipt.
- W5 has separate default-off source/migration gates. Platform catalog and private Muse proof schema use independent markers, verified backup units and restore points; no cross-database atomicity or implied credential backup.

**Implementation sequence:**

- [ ] M1: Strict identities, safe versioned DTOs and isolated Muse token subclass; parent freezes parser/service contracts.
- [ ] M2: Immutable bindings, bounded platform catalog, two-phase explicit refresh receipts, migration/backup and read-only query tests.
- [ ] M3: One-request/byte-bounded catalog, single-page history and exact-scope approvals using original Muse lease.
- [ ] M4: Original source claim plus immutable proof, owner fence and strict all-local read-only receipt recovery; no replay on unknown/missing evidence.
- [ ] M5: Separate typed Muse source adapter in the existing four-pane scheduler, scoped journal and real Chrome lost-response recovery.
- [ ] M6: Exact owner endpoint allowlist, independent composition gates, optional-schema fingerprints, release packaging and complete fixture/rollback evidence.

Each task's detailed file list, exact red/green commands, DTOs and acceptance WM-01–WM-10 are maintained only in the [W5 plan](2026-12-02-workbench-muse.md#ownership-and-task-sequence). Do not substitute the earlier illustrative Muse paths or fictitious `test_muse_service.py`/`test_muse_routes.py` test names for the audited source and existing test suites.

**W5 rollback:** Freeze new refresh/mutation intake and disable only W5; original `/muse` page and source authority remain active. Preserve in-flight/unknown receipts and proof rows; never repoint a binding after account revision change or replay a persisted draft. Schema downgrade requires that store's verified backup and retained post-backup dispatch evidence. See [rollout and rollback](2026-12-02-workbench-muse.md#rollout-and-rollback).
## Cross-gate verification and release order

- [ ] Run the static contract scan after each gate: a regex scan for the writing-plans red-flag placeholder phrases against `docs/superpowers/plans/2026-12-02-agent-workbench.md` and require no matches. The scan is a plan-quality check; it does not replace tests.
- [ ] Run interface consistency checks: verify that `WorkbenchSessionRef`, `WorkbenchPage`, `AgentProfile`, `ProfileLaunch`, `InboxItem`, `MuseWorkbenchBinding`, `listWorkbenchSessions`, `recoverPendingOperation`, and all route paths appear with the same spelling and field types in every task that consumes them.
- [ ] Run the source coverage review: map every W requirement in `subsystems.md` to W1–W5 (typed refs, two source cards, 5000/50 bound, native-only profile, frozen snapshot, inbox occurrence/read semantics, four panes, IndexedDB limits, no replay, Muse gate/binding). A missing mapping blocks the gate.
- [ ] Run the relevant existing regression commands from `docs/development/agent-workbench/delivery.md` after the focused suite. Do not claim real native/Muse support from fixtures or PR169 UI evidence.
- [ ] Roll out in this order: backup and apply additive schema migrations with all workbench gates off; run migration/schema probes; enable W1 reads; enable W2 profile writes only after task DB snapshot tests; enable W3 projection/read markers; enable W4 route for a test account; enable W5 Muse for one owner/account/revision; expand only after source-specific evidence.
- [ ] Rollback in reverse order: freeze W5 writes and disable W5, disable W4 route, disable W3 projection/read, disable W2 profile launch, disable W1 adapters, then restore only the affected store from its documented backup if schema downgrade is required. Preserve unknown/read/projection rows for audit and never auto-replay pending business operations during recovery.

## Execution handoff

The original plan-writing turn created no implementation files; subsequent execution is tracked in the status table above and the source-specific plans. The parent owns integration, exact-file checkpoints and fresh regression evidence. Each worker must stop at its gate’s rollback and compatibility checks before the next gate is enabled; uncommitted UI, fixture evidence and production release remain distinct states.
