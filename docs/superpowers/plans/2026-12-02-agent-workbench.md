# Agent Workbench W1–W5 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在 Fleet 现有权限、会话、任务、Workflow 与 Muse 边界上，交付一个可恢复的 typed session workbench：先提供稳定目录，再提供 native-only profile 启动、持久收件箱、四窗格前端恢复，最后以独立 gate 接入 Muse；每个工作包都能单独上线、验证和回滚。

**Architecture:** 工作台是 source adapter 和只读投影层，不成为新的会话、任务、Workflow 或 Muse 权威状态机。每个 adapter 先验证当前 actor、owner、source revision 和原服务能力，再返回带 opaque typed ref 的有界 DTO；写操作仍回到原服务，跨 SQLite 文件只做最终一致投影。W1–W3 先落 Hub 合同和持久层，W4 复用既有前端 reader/identity 生命周期做浏览器恢复，W5 用 owner/account/revision 绑定的 Muse ref 独立接入。

**Tech Stack:** Python 3.10+、Flask、SQLite WAL、现有 Hub repositories/services、模块化静态 JavaScript、浏览器 IndexedDB、pytest、现有 Playwright/Node fixture。tarobird 只作为行为和边界参考；不复制 AGPL-3.0-only 源码，Fleet 的实现继续保持 MIT 许可边界。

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
| `task_db` (`root/state/fleet.db`) | `task_repository_meta` currently tracks provider account schema | `taskdb_workbench_profiles_v1` and `taskdb_workbench_snapshots_v1`; keys `agent_profile_schema=1`, `task_profile_snapshot_schema=1` | `agent_profiles`, `agent_profile_mutations`, `task_profile_snapshots` and owner/revision indexes | add these tables to fleet DB backup inventory; restore fleet DB before schema downgrade; leave inert rows when route is disabled |
| `platform.db` | existing global version retained | `platform_workbench_muse_catalog_v1`; independent catalog reader metadata, applied only with W5 migration gate | bounded `workbench_muse_catalog`, `workbench_muse_refresh_state`, invalidation index | same platform backup unit; disabling W5 leaves catalog inert and does not alter original Muse tables |
| browser local storage | none | IndexedDB `fleet-workbench-v1` | `drafts`, `pending_operations`, `pane_layouts`, `read_positions` | browser-local cache, not server backup or cross-device sync; logout clears active memory and sensitive view, stable account scopes remain isolated |

The plan must not add a second global DB, change old schema meanings, or claim cross-database atomicity. W1 platform directory creation is inserted in the same platform DB transaction as new conversation creation; deterministic backfill for old conversations uses `(rowid, conversation_id)` only once. W2 profile row and task snapshot are inserted in the same `BEGIN IMMEDIATE` task DB transaction as the task. W3/W5 projections are eventually consistent and record source revision/status explicitly.

Existing optional domain metadata and required tables/indexes are validated at ordinary startup even with the corresponding feature gate off. Missing, partial or future-reader metadata fails before baseline DDL; disabling a route cannot make an incompatible database readable. Deployment fingerprints include domain metadata rows so a reader-only version bump still requires restoring the pre-change backup on rollback.

---

## Task W1: Typed source adapters and stable directory aggregation

W1 只交付 typed source adapters、stable directory 和受限首屏查询；它不是完整的 W 工作台，不包含 AgentProfile、inbox、草稿、窗格恢复或 Muse。W2–W5 分别交付这些能力并保持独立 gate。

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
- Modify: `hub/accounts/http.py` to allow the `workbench` blueprint for ordinary users only when the service has returned an owner-scoped platform/Muse surface; do not add native/workflow permissions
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
- [ ] **Step 3: Implement pure typed refs, cursor encoding and strict DTO serialization.** Use a versioned URL-safe opaque encoding containing only `actor_scope`, `kind`, `filter_digest`, `snapshot`, `before`, and schema version; reject tampered, cross-kind, cross-actor, expired-schema and non-canonical cursors with `invalid_cursor` (HTTP 400). Serialize only the fields in `WorkbenchSessionSummary` and map unknown source facts to `None`/`unknown`.
- [ ] **Step 4: Add the platform directory migration and repository query.** Under `platform_workbench_directory_v1`, create:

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
- [ ] **Step 5: Adapt native and platform repositories without changing old list semantics.** Native calls `SessionService.list_session_page(machine=None, limit<=50, active=None, cursor, capability=None)` and reuses `session_directory.directory_cursor`; platform calls the new directory table and joins only bounded conversation/run summary columns. Keep old platform list ordering by recent activity and old `/api/sessions` ordering untouched. Do not scan transcript messages for directory cards.
- [ ] **Step 6: Implement source-specific partial handling.** Each adapter returns `ok`, `partial`, or `unavailable` with a bounded reason. A repository error, incomplete upstream scan, stale source watermark, or failed cross-query snapshot produces `partial`/`unavailable` and a non-authoritative page marker; it never becomes an empty successful page. The service merges only requested kinds and keeps `partial_sources` explicit.
- [ ] **Step 7: Register the route behind explicit gates.** Add `workbench_enabled` and `workbench_migrations_enabled` defaults of `False`. The composition factory must not construct a repository or run a migration when the workbench gate is off. When enabled, register `/api/workbench` and authorize platform by actor owner while retaining existing operator/admin rules for native. Add a workbench page entry only when the backend returns allowed source kinds; do not add native/workflow to `USER_BLUEPRINTS`.
- [ ] **Step 8: Add the 5000-row bounded acceptance fixture.** Seed 5000 mixed platform/native directory rows with changing activity timestamps. Assert that the first `list_sessions(kind=platform, cursor=None)` returns at most 50 items, executes one indexed directory query with a `LIMIT <= 50`, does not read transcript bodies, and continuation has no duplicate/no loop. Assert that changing activity never changes creation-directory order.
- [ ] **Step 9: Add migration, rollback and old API tests.** Test unknown schema, duplicate cursor, malformed nullable columns, missing owner index, transaction interruption, and restore from a `VACUUM INTO` pre-migration backup. Run the existing platform/session/account tests and assert their response bodies and ordering remain unchanged. Gate-off startup must leave no new workbench table in a fresh temporary DB.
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

**Files:**
- Create: `hub/application/workbench_profile_service.py`
- Create: `hub/infrastructure/workbench_profile_repository.py`
- Create: `tests/test_workbench_profiles.py`
- Modify: `hub/domain/workbench.py`, `hub/domain/task.py`
- Modify: `hub/infrastructure/task_repository.py`
- Modify: `hub/application/task_service.py`
- Modify: `hub/http/workbench_routes.py`, `hub/composition/workbench.py`, `hub/config.py`
- Extend: existing task DB backup inventory and migration tests (do not create a new DB)

**Interfaces:**

```python
@dataclass(frozen=True)
class AgentProfile:
    profile_id: str
    owner_id: str
    revision: int
    display_name: str
    machine_id: str
    registered_project_id: str
    registered_project_name: str
    family: str
    model_profile_id: str | None
    provider_account_id: str | None
    enabled: bool
    created_at: str
    updated_at: str

@dataclass(frozen=True)
class ProfileLaunch:
    profile_id: str
    expected_profile_revision: int
    instruction: str
    client_token: str
    model_profile_id: str | None

class WorkbenchProfileService(Protocol):
    def list(self, actor: str) -> tuple[AgentProfile, ...]: ...
    def create(self, actor: str, payload: Mapping[str, object], client_token: str) -> AgentProfile: ...
    def mutate(self, actor: str, profile_id: str, request_id: str,
               expected_revision: int, patch: Mapping[str, object]) -> AgentProfile: ...
    def launch(self, actor: str, request: ProfileLaunch) -> Mapping[str, object]: ...
```

Routes are `GET /api/workbench/agent-profiles`, `POST /api/workbench/agent-profiles`, `POST /api/workbench/agent-profiles/<profile_id>/mutations`, and `POST /api/workbench/agent-profiles/<profile_id>/launch`. Profile payloads contain registered machine/project/family/account references only; no path, command, env, endpoint or secret. `model_profile_id` may be stored as a reference for future policy, but a native launch with non-null `model_profile_id` must return fixed `profile_model_unsupported` (HTTP 409) before task insertion.

**Implementation steps:**

- [ ] **Step 1: Define profile validation and failure tests.** Test strict fields, owner isolation, registered machine/project lookup, AGY account owner/revision readiness, disabled/missing profile, CAS revision mismatch, duplicate create token with same/different payload, and explicit rejection of non-null `model_profile_id`.
- [ ] **Step 2: Run the focused profile tests to establish failure.** Run `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_workbench_profiles.py -q -p no:cacheprovider`; expected result is missing profile service/repository symbols. Keep the old `/api/tasks` tests green as a separate baseline.
- [ ] **Step 3: Add task DB migration `taskdb_workbench_profiles_v1`.** In `task_repository_meta`, reject unknown `agent_profile_schema` values; create `agent_profiles` with owner/profile primary key, integer revision, strict enabled flag, registered IDs, nullable `model_profile_id`/`provider_account_id`, timestamps and unique `(owner_id, display_name)`. Create `agent_profile_mutations` keyed by `(owner_id, profile_id, request_id)` with request digest, resulting revision and receipt JSON. Add owner/revision indexes and validate existing table shape before accepting the schema.
- [ ] **Step 4: Add `taskdb_workbench_snapshots_v1` and task linkage.** Create `task_profile_snapshots(task_id PRIMARY KEY REFERENCES tasks(task_id), owner_id, profile_id, profile_revision, machine_id, project_id, family, provider_account_id, model_profile_id, snapshot_json, created_at)` with an index on `(owner_id, profile_id, profile_revision)`. Snapshot fields are immutable and contain validated references, not mutable profile display data or secrets.
- [ ] **Step 5: Implement profile reads/create/mutate with `BEGIN IMMEDIATE`.** Validate actor ownership and registry references before writing. A repeated create token with identical canonical payload returns the original profile; a different digest returns `profile_submission_conflict`. A mutation requires exact integer `expected_revision`, stores one receipt, increments revision once, and repeated `request_id` returns the stored receipt without applying the patch twice.
- [ ] **Step 6: Implement atomic native launch.** In one task DB transaction, acquire the existing provider-account lease/admission in its documented lock order, re-read the profile and expected revision, reject disabled/wrong machine/project/account, reject non-null `model_profile_id`, insert the existing task row using the same account/idempotency semantics, and insert the frozen `task_profile_snapshots` row. A failure after either insert must rollback both. Do not modify the existing `/api/tasks` payload or infer a profile from it.
- [ ] **Step 7: Keep ordinary-user and workflow boundaries unchanged.** Profile routes authorize only the actor’s profiles. Launch still invokes existing task/session admission and native capability checks; a profile does not grant native or workflow permission. Do not add native/workflow to `USER_BLUEPRINTS`, and do not allow profile fields to override task owner, account, adoption, or project policy.
- [ ] **Step 8: Add persistence and backup regression tests.** Restart the repository and verify profile revisions/snapshots remain stable; mutate a profile after launch and assert the task snapshot is unchanged. Corrupt/partial migration tests must preserve the pre-migration fingerprint. Add a backup inventory assertion that the fleet DB backup includes the three new tables.
- [ ] **Step 9: Verify old task behavior and profile API.** Run:

  ```sh
  PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
    tests/test_workbench_profiles.py tests/test_task_service.py tests/test_task_repository.py \
    tests/test_task_routes.py tests/test_provider_accounts.py tests/test_accounts.py -q -p no:cacheprovider
  ```

  Expected result: profile tests and existing task/account tests pass; `POST /api/tasks` response and schema remain compatible. Checkpoint as `feat(workbench): add native profile snapshots` only in the execution branch.

**W2 rollback:** Set profile launch gate false and leave profile/snapshot rows inert. Existing task routes continue to operate. If task DB schema downgrade is required, freeze profile launch, restore the fleet DB backup containing the pre-migration schema, and verify task/provider-account integrity before reopening old task routes.

## Task W3: Persistent inbox projection and read markers

**Files:**
- Create: `hub/domain/workbench_inbox.py`
- Create: `hub/application/workbench_inbox_service.py`
- Create: `hub/infrastructure/workbench_inbox_repository.py`
- Create: `tests/test_workbench_inbox.py`
- Extend: `tests/test_workbench_http.py`
- Modify: `hub/infrastructure/platform_db.py`, `hub/composition/workbench.py`, `hub/http/workbench_routes.py`
- Modify: bounded source adapters in session repository, platform run repository, prompt queue observation, and workflow operator; source state machines remain authoritative

**Interfaces:**

```python
NoticeClass = Literal[
    "native_pending_question", "native_failed", "native_unknown",
    "platform_failed", "platform_unknown", "platform_waiting_approval",
    "queue_unknown", "workflow_failed", "workflow_unknown",
    "workflow_waiting_acceptance",
]

@dataclass(frozen=True)
class InboxItem:
    item_id: str
    owner_id: str
    source_kind: Literal["platform", "native", "queue", "workflow"]
    source_ref: str
    source_revision: str
    notice_class: NoticeClass
    summary: str
    deep_link: str
    state: Literal["unread", "read"]
    resolved: bool
    occurred_at: str
    read_at: str | None
    resolved_at: str | None
    source_status: Literal["ok", "partial", "unavailable"]

class WorkbenchInboxService(Protocol):
    def page(self, actor: str, limit: int, cursor: str | None) -> tuple[tuple[InboxItem, ...], str | None, str]: ...
    def mark_read(self, actor: str, item_id: str, request_id: str) -> InboxItem: ...
```

Routes are `GET /api/workbench/inbox?limit=1..100&cursor=<opaque>` and `POST /api/workbench/inbox/<item_id>/read` with `{request_id}`. Read is not resolve; the endpoint cannot answer, accept, retry, cancel or clear an unknown operation.

**Implementation steps:**

- [ ] **Step 1: Write occurrence and state-machine tests.** Use the unique occurrence key `(owner_id, source_kind, source_id, source_revision, notice_class)`. Assert repeated observation is one item, a new source revision creates a new occurrence, read does not resolve, source unavailable/partial never resolves, and a removed/unauthorized source is hidden without leaking its summary.
- [ ] **Step 2: Run the inbox tests and capture missing-symbol failures.** Run `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_workbench_inbox.py -q -p no:cacheprovider`; expected result is missing domain/repository/service symbols.
- [ ] **Step 3: Add `platform_workbench_inbox_v1` migration.** Keep the global platform version unchanged and add independent inbox schema/reader metadata, validated even when its gate is off. Create `workbench_inbox_items` with opaque `item_id`, owner/source fields, source revision, notice class check, bounded summary/deep link, `read_at`, `resolved_at`, status and timestamps; enforce the occurrence unique index and owner/state/cursor indexes. Include its metadata rows in deployment fingerprints. Store no native body, token, path, cookie or command payload.
- [ ] **Step 4: Build bounded source observers.** Add adapters that query only indexed failure/unknown/waiting rows from native sessions, platform runs, prompt queue, and Workflow. Reuse Workflow `delivery_digest` and acceptance invalidation. Every observation carries a true source sequence/attempt/result digest and `source_status`; a failed source query yields a projection warning and never bulk-resolves prior items.
- [ ] **Step 5: Implement idempotent projection reconciliation.** Reconcile each source page in a bounded transaction, upsert by occurrence key, update summary/status only for the same revision, and mark an item resolved only when the source authority explicitly reports terminal resolution. Do not claim a transaction spans session DB, task DB, platform DB and Workflow DB.
- [ ] **Step 6: Implement read marker CAS.** Verify actor ownership and item revision, insert one request receipt or enforce a unique request key, set `read_at` once, and return the current item on duplicate request. A click/deep link must invoke the original service’s fresh authorization before displaying or mutating anything.
- [ ] **Step 7: Register gate and route without changing workflow access.** Keep workflow/native admin/operator checks in the observer and source detail routes. Ordinary users can see only source kinds allowed by their current actor. Route registration must be absent with `workbench_enabled=false`; migration is explicit and backup-gated.
- [ ] **Step 8: Test pagination, failure, security and migration rollback.** Assert stable inbox cursor/no duplicate/no loop, 100-item query bound, cross-owner isolation, unknown does not disappear on partial source, workflow acceptance invalidation, native pending question answer/expiry, queue unknown command identity, GET/read/click never executes a business operation, and platform backup restore.
- [ ] **Step 9: Verify W3 and W1 regressions.** Run:

  ```sh
  PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
    tests/test_workbench_inbox.py tests/test_workbench_service.py tests/test_workbench_http.py \
    tests/test_workflow_http.py tests/test_workflow_coordinator.py \
    tests/test_prompt_queue_service.py tests/test_platform_conversation.py -q -p no:cacheprovider
  ```

  Expected result: inbox behavior passes and existing Workflow/platform/queue behavior is unchanged. Checkpoint as `feat(workbench): persist bounded inbox projection` in the execution branch.

**W3 rollback:** Disable inbox projection and read routes while leaving source state machines active. Retain rows for audit/replay. If schema restore is needed, restore the pre-inbox platform backup; do not delete read markers or resolve source items as part of rollback.

## Task W4: Typed refs, drafts, panes, read positions and recovery UI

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

**Files:**
- Create: `hub/domain/workbench_muse.py`
- Create: `hub/application/workbench_muse_service.py`
- Create: `hub/infrastructure/workbench_muse_repository.py`
- Create: `frontend/assets/views/workbench/muse-pane.js`
- Create: `tests/test_workbench_muse.py`
- Extend: `tests/fixtures/frontend/workbench_browser.cjs`, `tests/test_workbench_frontend.py`
- Modify: `hub/infrastructure/platform_db.py`, `hub/application/muse_service.py`, `hub/http/workbench_routes.py`, `hub/composition/workbench.py`
- Modify: W4 Muse adapter only; do not replace existing Muse pane/approval/send/cancel state machines

**Interfaces:**

```python
@dataclass(frozen=True)
class MuseSessionBinding:
    ref: WorkbenchSessionRef       # kind is "muse", id is opaque server token
    owner_id: str
    account_id: str
    connection_revision: int
    upstream_session_id: str       # server-only; never serialized to browser
    binding_revision: str

@dataclass(frozen=True)
class MuseCatalogPage:
    items: tuple[WorkbenchSessionSummary, ...]
    next_cursor: str | None
    source_status: Literal["ok", "partial", "unavailable"]

class WorkbenchMuseService(Protocol):
    def page(self, actor: str, account_id: str, connection_revision: int,
             limit: int, cursor: str | None) -> MuseCatalogPage: ...
    def bind(self, actor: str, account_id: str, connection_revision: int,
             upstream_session_id: str) -> MuseSessionBinding: ...
    def send(self, actor: str, binding_ref: str, request_id: str, text: str) -> Mapping[str, object]: ...
```

The typed ref must bind `owner + Muse account_id + connection_revision + upstream session_id`; it must not expose raw upstream IDs as a cross-account key. Routes accept `account_id` and `connection_revision` as required existing Muse fields, then return an opaque workbench ref. W5 has its own gate and must not be implicitly enabled by W1 or W4.

**Implementation steps:**

- [ ] **Step 1: Write binding and isolation tests.** Use the same upstream session id under two accounts and two connection revisions; assert distinct opaque refs, owner/account/revision mismatch rejection, disconnect/reimport invalidation, no cookie/raw ID in DTO/logs, and no direct browser construction of an upstream session ref.
- [ ] **Step 2: Run the Muse tests before implementation.** Run `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_workbench_muse.py -q -p no:cacheprovider`; expected result is missing Muse workbench symbols. Run existing Muse tests separately to confirm the baseline.
- [ ] **Step 3: Add `platform_workbench_muse_catalog_v1` migration.** Increase platform schema to 6 only when W5 migration is explicitly enabled. Create bounded `workbench_muse_catalog` rows keyed by owner/account/binding revision and opaque local ref, plus `workbench_muse_refresh_state` with cursor, refreshed_at, state and error code. Add owner/account/revision indexes and a retention bound; never copy transcript body, cookie or secret.
- [ ] **Step 4: Implement bounded refresh.** `MuseService.sessions(...)` may fetch only a bounded upstream page per refresh. Persist `ok`, `partial`, `unavailable`, upstream cursor and refresh revision. A timeout, account lease failure, disconnect or incomplete upstream response marks the page partial/unavailable and does not turn it into an empty catalog. W1 first-page queries must never perform an unbounded Muse scan.
- [ ] **Step 5: Implement opaque bind and write revalidation.** `bind` verifies actor ownership, account existence, current connection revision and upstream session before storing a typed binding. Every send/approval/cancel call reacquires the existing Muse account lease and checks revision; reimport/disconnect invalidates old binding refs. Reuse existing Muse approval/send/cancel fences and return source status instead of inventing a second approval state machine.
- [ ] **Step 6: Add late-response and browser tests.** Extend the W4 fixture for Muse pane open/send/approval/cancel, account switch, stale response generation, disconnect/reimport, unavailable upstream, bounded catalog and no raw identifier leakage. Closing the Muse pane must not cancel a session.
- [ ] **Step 7: Verify W5 and original Muse contracts.** Run:

  ```sh
  PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
    tests/test_workbench_muse.py tests/test_workbench_frontend.py \
    tests/test_muse_service.py tests/test_muse_routes.py -q -p no:cacheprovider
  ```

  Run the existing Muse browser fixture if configured. Expected result: W5 tests pass, original Muse routes retain their account/revision/approval behavior, and W5 remains unavailable when its gate is off. Checkpoint as `feat(workbench): add revision-bound Muse catalog` in the execution branch.

**W5 rollback:** Disable only the Muse adapter/catalog gate; original Muse routes and panes remain active. Existing opaque bindings become unavailable after revision validation and are not silently mapped to a new account. Restore the pre-catalog platform backup only when a domain schema downgrade is required.

## Cross-gate verification and release order

- [ ] Run the static contract scan after each gate: a regex scan for the writing-plans red-flag placeholder phrases against `docs/superpowers/plans/2026-12-02-agent-workbench.md` and require no matches. The scan is a plan-quality check; it does not replace tests.
- [ ] Run interface consistency checks: verify that `WorkbenchSessionRef`, `WorkbenchPage`, `AgentProfile`, `ProfileLaunch`, `InboxItem`, `MuseSessionBinding`, `listWorkbenchSessions`, `recoverPendingOperation`, and all route paths appear with the same spelling and field types in every task that consumes them.
- [ ] Run the source coverage review: map every W requirement in `subsystems.md` to W1–W5 (typed refs, two source cards, 5000/50 bound, native-only profile, frozen snapshot, inbox occurrence/read semantics, four panes, IndexedDB limits, no replay, Muse gate/binding). A missing mapping blocks the gate.
- [ ] Run the relevant existing regression commands from `docs/development/agent-workbench/delivery.md` after the focused suite. Do not claim real native/Muse support from fixtures or PR169 UI evidence.
- [ ] Roll out in this order: backup and apply additive schema migrations with all workbench gates off; run migration/schema probes; enable W1 reads; enable W2 profile writes only after task DB snapshot tests; enable W3 projection/read markers; enable W4 route for a test account; enable W5 Muse for one owner/account/revision; expand only after source-specific evidence.
- [ ] Rollback in reverse order: freeze W5 writes and disable W5, disable W4 route, disable W3 projection/read, disable W2 profile launch, disable W1 adapters, then restore only the affected store from its documented backup if schema downgrade is required. Preserve unknown/read/projection rows for audit and never auto-replay pending business operations during recovery.

## Execution handoff

This plan intentionally creates no implementation files and no commit in the plan-writing turn. The main agent should dispatch one implementation worker per W gate, review its diff and focused evidence, then rebase the next gate onto the accepted branch. Each worker must stop at its gate’s rollback and compatibility checks before the next gate is enabled.
