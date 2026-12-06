# Collaboration Workbench Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Productize the existing schema-1 linear Workflow as a collaboration workbench with three immutable presets, truthful execution readiness, and a detail projection that always derives status and acceptance from the original Workflow authority.

**Architecture:** Add a pure domain package for fixed preset definitions, trusted runtime registrations, and safe projections. A thin application adapter delegates create/list/detail/events/control/acceptance to `WorkflowOperatorService`; a bounded read-only SQLite reader adds only execution context omitted from its DTO. Routes and the shell UI consume the existing Workflow routes and a separately gated workbench capability; no parallel workflow store, command path, or lifecycle is introduced.

**Tech Stack:** Python 3.10+, frozen dataclasses, `fleet_core.workflow` schema-1 parser, existing Hub Workflow operator/control services, SQLite URI `mode=ro`, pytest, Ruff.

## Global Constraints

- Preserve schema 1: at most 8 steps, exact predecessor dependencies, immutable contract and definition snapshots.
- Fixed presets are `coding-delivery@1`, `investigation-plan@1`, and `implementation-test@1`; requests cannot supply shell, command, RPC method, executor, validator, capability, or policy values.
- Create, list, detail, events, pause/resume/cancel/retry/invalidate/reconcile, and acceptance remain owned by the existing `WorkflowOperatorService`, `WorkflowControlService`, and Workflow repositories.
- `unknown` remains unresolved until original Workflow reconciliation evidence changes it; no client state or text can imply success.
- Acceptance uses the original current `revision` and `delivery_digest`; retry keeps the original generation guard and all operations keep the original idempotency journal.
- A preset without a complete, exact owner/workspace/snapshot/policy/executor registration reports `execution_ready: false` and `registration_required`; it cannot be presented as startable.
- Reader connections are read-only, set `PRAGMA query_only=ON`, re-check owner/workspace on every lookup, cap a page at 50 workflows, at 8 steps per workflow, at 100 events per read, and at 128 outputs/256 evidence records.
- Never return dispatch token, payload hash, command body, `resolved_snapshot`, raw executor command, credentials, secret references, process handles, or private account data.
- Workbench UI controls are projections and links to the existing Workflow APIs. Keep the current inspector and deep links working.
- New gates default off. Browser acceptance uses isolated fixtures at 1440 px and 390 px; no production account, model, deployment, or live execution is claimed.
- All produced documents and code are UTF-8 without BOM. Preserve unrelated worktree modifications. The integration owner creates the final checkpoint after review.

## File Map

| File | Responsibility |
|---|---|
| `hub/domain/collaboration_workbench.py` | Preset IDs and immutable definitions; exact runtime registration validation; safe immutable DTOs; projection of operator detail plus reader facts without new state transitions. |
| `hub/application/collaboration_workbench.py` | Thin adapter exposing preset list, create, list, detail, events, controls, and acceptance; checks trusted registration then delegates to original Workflow services. |
| `hub/infrastructure/collaboration_workbench_reader.py` | Bounded, read-only Workflow SQLite metadata lookup scoped by owner/workspace; returns opaque target/session references and input artifact versions. |
| `tests/test_collaboration_workbench.py` | Domain, readiness, adapter delegation, snapshot integrity, owner isolation, reader read-only guarantees, and original Workflow authority regression tests. |
| `docs/superpowers/plans/2026-12-02-collaboration-workbench.md` | This executable plan, including known execution gaps, integration contract, and acceptance evidence. |
| `hub/composition/*`, `hub/http/*`, `frontend/assets/*`, `docs/development/agent-workbench/*` | Integration owner's next slice: default-off route/capability registration, shell entry, browser acceptance, and delivery evidence update. |

## Public Integration Contract

The domain exports:

```python
PRESET_IDS: tuple[tuple[str, int], ...]
fixed_workflow_definitions() -> tuple[WorkflowDefinition, ...]
CollaborationStepBinding(step_key, executor_ref, capability_ref, policy_ref,
                         target_ref, node_label)
CollaborationTemplateRegistration(owner_id, workspace_id, template_id, revision,
                                  definition_digest, step_bindings,
                                  definition_snapshot=None)
CollaborationTemplateStatus(template_id, revision, workspace_id, steps,
                            definition_digest, execution_ready, readiness_code)
CollaborationStepContext(step_key, generation, kind, target_ref, node_label=None,
                         source_session_ref=None, input_refs=(), inputs_resolved=False)
WorkflowContext(owner_id, workflow_id, workspace_id, revision, definition_digest,
                definition_snapshot, source_session_ref, input_refs, steps)
project_workflow_detail(detail, context, *, registration=None,
                        execution_ready=False, readiness_code="registration_required") -> dict
```

The reader exports:

```python
CollaborationWorkflowReader(db_path)
read_workflow(owner_id: str, workspace_id: str, workflow_id: str) -> WorkflowContext
list_workflows(owner_id: str, *, workspace_id: str | None = None,
               limit: int = 50, before: str | None = None) -> dict
```

The application service exports:

```python
CollaborationWorkbenchService(operator, reader, *, registrations=(), coordinator=None)
templates(owner_id: str, workspace_id: str | None = None) -> dict
async create(request: WorkflowCreateRequest, *, integration=None) -> WorkflowSummaryDTO
async list(owner_id: str, *, workspace_id: str | None = None,
           limit: int = 50, cursor: str | None = None) -> dict
async detail(owner_id: str, workflow_id: str) -> dict
async events(owner_id: str, workflow_id: str, *, after: int = 0,
             limit: int = 100) -> WorkflowEventsDTO
async control(request: WorkflowControlRequest) -> WorkflowOperationDTO
async acceptance(request: WorkflowAcceptanceRequest) -> WorkflowAcceptanceDTO
```

`create` checks exact owner/workspace/template/snapshot readiness, then delegates to `WorkflowOperatorService`. `control` and `acceptance` delegate directly so a removed runtime registration cannot prevent recovery or acceptance of an existing workflow. `detail` first gets the authoritative operator detail, then loads separately scoped safe metadata; it never reconstructs old definitions from the live preset catalog. Revision and per-step generation/kind must agree across those two reads or the projection fails closed. Existing HTTP routes remain the mutation transport until the integration owner adds a separately gated workbench route. The dictionary pages use `templates`, `workflows`, and `next_cursor` keys; no independent page/status class or store is introduced.

## Fixed Schema-1 Presets

| ID | Ordered steps | Fixed input/output contract | Acceptance |
|---|---|---|---|
| `coding-delivery@1` | `develop` → `review` → `test` | Exact snapshot returned by existing `coding_delivery_definition()`; review and test inputs bind to the immutable `develop` code revision. | Human acceptance through original Workflow API. |
| `investigation-plan@1` | `investigate` (`native_run`) → `plan` (`native_run`) | Root `brief` is a scoped artifact ref; `investigate` emits a required findings artifact; `plan` consumes that exact prior output and emits a required plan artifact. Both contracts pin `collaboration-investigation@1`, capabilities `collaboration.investigate@1` / `collaboration.plan@1`, and validators `findings@1` / `plan@1` respectively. | Confirmation through original Workflow acceptance API. |
| `implementation-test@1` | `develop` (`coding_task`) → `test` (`validation`) | Root `source` is an immutable `code_revision`; `develop` emits a required code revision and source bundle; `test` consumes exactly `develop/source` and emits a required test report plus JUnit artifact. Contracts pin `coding-delivery@1`, `coding.develop@1`, `coding.test@1`, and `test-report@1`. | Human acceptance through original Workflow API. |

Each definition is generated from fixed source constants and parsed by `parse_definition`; the returned canonical `snapshot` is the authority. Preset IDs/revisions, step order, kinds, capabilities, policies, validators, retry class, budgets, and output types cannot be changed by request data.

## Known Execution Gap and Readiness Rule

Current execution is not a generic template engine. `RunStepExecutor` has coding-delivery-specific behavior, `WorkflowDeliveryRepository` validates `coding-delivery@1` and `coding-delivery-tests@1`, and composition registers coding-delivery/native templates. Merely adding a definition to `WorkflowTemplateCatalog` does not make it executable.

Until a trusted composition explicitly provides a `CollaborationTemplateRegistration` whose owner, workspace, template ID/revision, immutable definition digest, ordered step set, step kinds, capability refs, executor refs, policy refs, and public target refs exactly match the fixed preset, the preset is listed as `registration_required` and create is rejected. The facade also inspects the actual original coordinator: dispatch must be enabled; each exact definition/step plan, dispatcher, input resolver, idempotent lookup executor, policy and target must exist; a static resolved registration must match the fixed contract. New adapters must explicitly support the exact immutable definition and step, while the existing Run adapter is only recognized for its implemented coding modes. These checks are repeated per discovery/create/detail read. Unit-test readiness executors deliberately refuse execution and establish no runtime acceptance evidence. The first implementation must not mutate coordinator/schema or bypass delivery validation to make a preset appear runnable.

## Workflow and UI Entry Contract

- Workbench discovery may expose `GET /api/platform/v1/collaboration/templates` and `GET /api/platform/v1/collaboration/workflows`, each behind a dedicated default-off capability. The adapter can also be integrated behind the existing `/workflow-templates` and `/workflows` routes without adding endpoints.
- Creation uses the original `WorkflowCreateRequest` and operator template catalog; detail/events use the original owner-scoped operator reads.
- Pause/resume/cancel/retry/invalidate/reconcile use the original `WorkflowControlRequest`; acceptance uses the original `WorkflowAcceptanceRequest`.
- The workbench page presents current execution state, validation state, acceptance state, reason code, immutable definition digest, per-step generation/kind/state, input artifact identity/version, output hashes, validator evidence, executor/node label where registered, and original session reference where present.
- `unknown` has a persistent unresolved state and offers only original reconcile/cancel controls allowed by the source API. It never renders as passed, complete, or accepted.
- Acceptance controls are shown only to the current authorized operator and remain disabled unless the original detail is `awaiting_acceptance`; the POST still rechecks current revision and digest.
- Existing `frontend/assets/views/assistant/workflow.js` inspector and deep links stay usable. Add an independently discoverable shell route using the current router, typed parsers, and existing API client boundary.

## Task 1: Fixed Presets and Registration Domain

**Files:** Create `hub/domain/collaboration_workbench.py`; test `tests/test_collaboration_workbench.py`.

- [x] Write failing tests for exact preset IDs/revisions/order, schema version 1, canonical immutable snapshots, exact coding-delivery snapshot reuse, and root/prior-output contracts for the other two presets.
- [x] Run the focused command before implementation; collection failed with `ModuleNotFoundError: hub.application.collaboration_workbench`.
- [x] Implement frozen preset builders using fixed dictionaries, `canonical_json`, and `parse_definition`; expose immutable registration and readiness DTOs with strict owner/workspace, digest, step-order, kind, capability, policy, and target-ref checks.
- [x] Add tests proving tampered definition digests, reordered/missing bindings, stale policy revisions, duplicate bindings, foreign owner/workspace registrations, and unsupported template IDs are rejected.
- [x] Re-run the focused test file; domain coverage passes.

## Task 2: Safe Projection and Bounded Read-Only Reader

**Files:** Create `hub/infrastructure/collaboration_workbench_reader.py`; update `hub/domain/collaboration_workbench.py`; test `tests/test_collaboration_workbench.py`.

- [x] Write reader tests using the existing Workflow fixture for owner/workspace mismatch, unknown workflow, summary pages over 50, extra current steps, query-only connection, symlink/missing DB failure, and no filesystem reads beyond the configured SQLite file; event limits are tested at the facade/original operator boundary.
- [x] Write projection tests for executor/node/session metadata, root artifact versions, per-step generation, execution/wait reason, outputs/evidence/acceptance, plus the status set `running`, `waiting_node`, `waiting_external`, `waiting_approval`, `failed`, `unknown`, and `succeeded`.
- [x] Confirm initial missing-module collection failure before implementation; additional corruption and leakage guards were added during hardening.
- [x] Implement `mode=ro`, `PRAGMA query_only=ON`, one read transaction per request, exact owner/workspace predicates on every query, 50/8/100/128/256 hard bounds, immutable-snapshot parsing, and stable opaque refs derived from scoped identifiers. Treat bad schema, malformed snapshots, excessive cardinality, or SQLite errors as unavailable; never fall back to live templates.
- [x] Project only allowlisted safe fields. Tests deny SQLite reads of token, payload hash, request digest, command and config columns, and deny artifact/workspace file reads.
- [x] Re-run focused reader/projection tests; coverage passes.

## Task 3: Original Workflow Application Adapter

**Files:** Create `hub/application/collaboration_workbench.py`; update `tests/test_collaboration_workbench.py`.

- [x] Write adapter tests using a real `WorkflowOperatorService`: create rejects absent/stale runtime registration; repeated exact create retains the original idempotent journal and creates zero dispatches; detail preserves owner scope; controls and acceptance reach the original services.
- [x] Confirm initial missing-module collection failure before implementation. Later static-contract/revision tests produced three actual assertion failures before their fixes.
- [x] Implement the thin service adapter. It does not write workflow tables, create commands, change state, infer success from event prose, or keep an independent status cache. It uses `asyncio.to_thread` only for the synchronous read-only reader and calls existing async operator methods directly.
- [x] Verify acceptance reaches the original repository with the exact current `delivery_digest`/revision, input invalidation clears prior evidence/acceptance while preserving history, and unknown retry/reconcile retain original guards and journal semantics.
- [x] Re-run focused tests and the original HTTP/control/coordinator/inbox/contract suites, then record fresh results below.

## Task 4: Integration and Browser Acceptance

**Files:** Integration owner modifies `hub/config.py`, `hub/composition/app_config.py`, `hub/composition/routes.py`, `hub/bootstrap.py`, `hub/http/*`, `frontend/assets/api/*`, `frontend/assets/views/*`, shell navigation, and `tests/test_collaboration_workbench.py` browser fixtures.

- [x] Add a dedicated strict boolean gate defaulting false; gate-off discovery returns not-found and the shell permits only capability discovery, with zero child collaboration API requests.
- [x] Register only exact owner/workspace/catalog bindings from trusted composition; do not claim non-coding presets executable until their executors and delivery policies are actually installed.
- [x] Add strict response parsers and a page reachable by direct URL and shell navigation while retaining the inspector and old deep links.
- [x] At 1440 px and 390 px, verify template discovery, readiness messaging, workflow steps/evidence, wait reasons, acceptance, and refresh persistence using an isolated fixture. Inject `unknown` and verify the UI retains unknown and offers the original reconcile action only.
- [x] Mutate the input artifact revision after a validation result and verify the original Workflow projection invalidates validation/acceptance. Hide acceptance when unauthorized and verify backend refusal through the source API.
- [x] Record exact test/browser commands, fixture boundaries, gate state, and screenshots/JSON evidence; update `docs/development/agent-workbench/subsystems.md`, `delivery.md`, and `references.md` after integration.

## Verification Commands

Focused implementation:

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_collaboration_workbench.py -q -p no:cacheprovider --tb=short
```

Original authority regression:

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
  tests/test_workflow_http.py tests/test_workflow_control.py \
  tests/test_workflow_coordinator.py tests/test_workflow_inbox.py \
  tests/test_workflow_contract.py -q -p no:cacheprovider --tb=short
```

Static checks on changed Python files:

```sh
ruff check --select E9,F63,F7,F82,F401 hub/domain/collaboration_workbench.py \
  hub/application/collaboration_workbench.py \
  hub/infrastructure/collaboration_workbench_reader.py tests/test_collaboration_workbench.py
git diff --check
```

## Rollback and Completion Boundary

The backend adapter and reader are additive and do not change persisted schemas or original workflow state. Rollback removes only the new registration, adapter, reader, tests, and dedicated UI gate after confirming no workflow definition depends on a new executor. Leave already-created workflow snapshots and evidence intact; they are owned by the original Workflow system. Keep all new UI/API gates off until the exact template executor registration and 1440/390 browser acceptance pass. No command queue is drained or deleted by rollback. This plan and local fixture evidence do not authorize or claim production deployment.

## C1 Checkpoint Evidence and C2 Boundary

- C1 is the additive domain/facade/read-only projection slice in the five owned files above. It is not the completed C subsystem.
- Initial RED: focused pytest collection failed because the application module did not exist. The 2026-12-02 hardening RED ran 54 cases: 3 failed / 51 passed, exposing missing source-bundle declaration, static-contract readiness mismatch, and revision-ambiguous template-input projection.
- Fresh GREEN on 2026-12-02: `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_collaboration_workbench.py tests/test_workflow_http.py tests/test_workflow_control.py tests/test_workflow_coordinator.py tests/test_workflow_inbox.py tests/test_workflow_contract.py -q -p no:cacheprovider --tb=short` returned **310 passed in 9.72s**, including 54 workbench cases. Ruff `E9,F63,F7,F82,F401`, AST parsing, UTF-8/no-BOM and trailing-whitespace checks on the four Python files plus this plan, and `git diff --check` passed.
- A test-only registration executor refuses `create_or_lookup`; SQL fixture publications test original invalidation/acceptance behavior, not model execution or production delivery.
- C2 still requires a real executor/output-publication path for `investigation-plan@1` and `implementation-test@1`, including prior-output handoff and fixed validator evidence. The current Run adapter, worker terminal guards, and delivery repository contain coding-specific contracts. A newly named catalog entry or `supports_workflow` method is insufficient.
- C3 still requires trusted composition/default-off HTTP discovery and browser UI acceptance at 1440/390. C1 adds no config, routes, worker hook, schema migration, or frontend page.
- Fresh verification results and file hashes are reported to the integration owner at freeze; the integration owner owns the final commit and integration delivery record.

## Plan Self-Review

- Spec coverage: fixed three presets, schema-1 linear snapshots, step/session/artifact/evidence projection, original API controls, immutable code revision review, unknown preservation, dedicated discovery, direct refresh, default-off gates, and 1440/390 acceptance are assigned to Tasks 1–4.
- Execution gap: called out explicitly; template registration alone cannot bypass the coding-specific executor and delivery repository. Readiness is false until exact trusted bindings exist.
- Placeholder scan: implementation gaps have explicit owners, constraints and acceptance steps.
- Interface consistency: domain builders feed the exact `definition_digest` consumed by registration; reader context feeds `project_workflow_detail`; adapter receives the same `WorkflowCreateRequest`, `WorkflowControlRequest`, and `WorkflowAcceptanceRequest` types used by existing services.

## C3 integration checkpoint / 2026-12-02

- 严格 default-off `platform_collaboration_enabled` 接入 FleetConfig/from_root/web env/bootstrap，依赖原 platform + workflows，依赖失败在任何新存储 I/O 前拒绝。独立 `/collaboration` 与 `/collaboration/<id>` 页面继续保留原 inspector/deep links；无开关时只 capability discovery，不能从旧 journal 触发恢复子请求。
- HTTP 只新增 capability/template/list/detail/create 与 metadata-only GET token lookup；原 controls/events/artifact/acceptance 继续使用原 Workflow API。原 control token 曾按 workflow 分域，owner 内重复 token 返回409，不猜选回执。旧索引不能按 owner/token 完整定位，lookup另有250000 SQLite VM opcode硬预算，超限503，不偷偷迁移原 schema。预算负测先复现200，再修为有界503，原库字节不变。
- journal 在 POST 前持久化原请求，写 journal 失败不 POST/lookup；timeout/reload/suspend仅 GET 原 token；只有用户明确重试才提交原 body/token。账号切换清除 DOM/旧 journal 并拒绝晚到旧响应；非 create receipt还必须匹配 workflow/type/token。预算 parser采用原 safe-int或规范大整数串规则，不把对象／数组／bool转成计数。
- 总控独立 fresh 前后端+S4联合 **457 passed, 2 subtests passed in64.63s**，日志 `/tmp/agent-fleet-c3-s4-checkpoint-fresh.log`。之后lookup预算补丁的 `tests/test_collaboration_http.py tests/test_collaboration_workbench.py` fresh **84 passed in1.58s**，日志 `/tmp/agent-fleet-c3-lookup-budget-green.log`。前端agent独立完整联合238passed/2subtests仅为补充，计数不可相加。
- Chrome使用已安装runtime：`FLEET_PLAYWRIGHT_MODULE=<playwright-runtime> FLEET_BROWSER_CHANNEL=chrome`。真实 `create_app`/index shell 的1440/390截图 `/tmp/collaboration-shell-1440.png` 与 `/tmp/collaboration-shell-390.png`已由总控查看，无水平溢出；浏览器Workflow响应是确定性fixture，真实交付执行另由C2验收。
- C2 executor files已经实现并冻结，但尚待总控独立审查、正式composition和checkpoint；不能凭本次C3 UI声称全部C执行能力或真实模型验收完成。生产gate仍off。

## C2 fixed execution checkpoint / 2026-12-02

- `register_collaboration_execution`由可信Python composition接受完整definition与exact `RegisteredRunTarget`，返回原template/plans/executors与workbench registration。两个新增preset的Run/Task身份、lookup、lease、outbox、输出／evidence／acceptance全部沿原authority；`coding-delivery`路径仍兼容。当前factory是可装配原语，下一片接正式root自动扩展，不接受HTTP自报executor或任意命令。
- investigation真实原Runworker两次执行，findings发布为immutable artifact，plan冻结消费精确findings；结构validator只证明UTF8、非空、无NUL与8192/32768字节上限，不证明方案语义正确。implementation真实Tasklease→source/source_bundle→resolver→原fixedtestworker实际pytest→test_report/junit，最终validation passed且acceptance pending；DirectoryBackend只证明进程与证据，不能当sandbox安全验收。
- 真实RED后修复：artifact读取后／commit前Run结果漂移，在原writer同事务重读result hash+bytes并比对output；factory错误adapter被误接受，现要求exactcapability adapter。3次publication retry只重试交付，不重跑模型；lost response先找原receipt再artifact I/O。cancel/TTL/generation/config/message/payload/scope/hash/权限漂移阻断新交付；超限findings落failed evidence阻断plan。unknown只能显式reconcile原receipt，缺receipt不重跑。
- 总控独立 fresh：`PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_collaboration_execution.py tests/test_collaboration_workbench.py tests/test_workflow_coding_delivery.py tests/test_workflow_task_recovery.py tests/test_workflow_test_execution.py tests/test_workflow_coordinator.py tests/test_workflow_native_memory.py tests/test_workflow_input_resolver.py tests/test_workflow_review_execution.py tests/test_workflow_control.py -q -p no:cacheprovider --tb=short`，**380 passed in60.84s**，日志 `/tmp/agent-fleet-c2-root-fresh.log`。9文件冻结SHA逐一核对，Ruff CI/AST3.10/UTF8noBOM/diff通过。
- 原delivery commit仅增加兼容可选keyword `expected_native_result_sha256`，旧调用不变；native fixedpublication必须提供并在writer复验。生产gateoff，无真实模型/OAuth或发布。

## C2 trusted root registration checkpoint / 2026-12-02

- Root composition accepts only explicit `CollaborationPresetTargets` registrations through trusted Python injection. It expands the fixed template, plan and executor registrations before the existing Workflow catalog/coordinator are built; caller request data cannot provide a target, executor, command or arbitrary definition. Supplying presets while the collaboration gate is off fails before Workflow setup.
- The registration uses the original repository, Run worker, Task lease, artifact store, delivery service and Workflow journal. It creates no parallel coordinator, store, table or background thread. Duplicate owner/workspace/preset registrations fail closed.
- A deterministic root test covers app assembly, template readiness, original worker execution, exact published output/evidence, validation passed with acceptance still pending, and repeated POST idempotency. The test injects the same fixture clock into the worker and its Run event service so original lease checks share one time source.
- Fresh focused test: `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_collaboration_composition.py -q -p no:cacheprovider --tb=short` returned **3 passed in 1.28s**. Fresh joint regression: `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_collaboration_composition.py tests/test_collaboration_execution.py tests/test_collaboration_http.py tests/test_workflow_coordinator.py tests/test_workflow_http.py tests/test_workflow_repository.py tests/test_workflow_dag.py tests/test_agent_delegation.py tests/test_web_push.py -q -p no:cacheprovider --tb=short` returned **592 passed in 22.11s**.
- This checkpoint proves fixture-backed trusted registration and original execution wiring, not semantic model quality, OAuth, production sandbox isolation or deployment. Collaboration gates remain off unless explicitly configured.
