# DAG Read-only Operator HTTP Implementation Plan

> **For agentic workers:** use the approved executing-plans workflow task by task.
> Root owns API review, frontend, canonical navigation, integration and commits.
> This worker owns only the five implementation paths listed below and this plan;
> do not stage, commit, spawn or modify another worker's files.

**Goal:** Let the existing authenticated Workflow operator GET/list/events show a
complete schema-2 DAG and its original immutable evidence/history metadata while
all DAG execution, control, integration and acceptance remain unsupported.

**Architecture:** Branch at the existing owner-scoped public detail/list read
boundary, use the original database connection and complete D2d1 facts reader,
then use the existing pure projection and a dedicated whitelisted DAG DTO. Keep
schema-1 DTO bytes/shape and write authority unchanged. No new scheduler, store,
registration, migration, backend probe, artifact-content read or dispatch path.

**Tech Stack:** Python 3.10+, existing TypedDicts/Flask/SQLite/pytest/Ruff. No new
runtime or development dependency. UTF-8 without BOM.

## Scope and sources

This plan supersedes only the next-step choice in the frozen
[atomic-admission proposal](2026-12-03-dag-atomic-admission.md): the low-value A0
constant snapshot diagnostic is **not implemented**. Its design remains frozen.
This slice supplies a real HTTP consumer; it does not deliver DAG execution.
The [execution-facts plan](2026-12-03-dag-execution-facts.md) remains the immutable
read/closure contract. Root updates canonical navigation separately.

The concrete call chains are unchanged:

- `GET /api/platform/v1/workflows/<id>` → `WorkflowOperatorService.detail` →
  `WorkflowOperatorRepository.detail` → schema branch.
- `GET /api/platform/v1/workflows` → original owner/cursor/list limit.
- `GET /api/platform/v1/workflows/<id>/events` → original bounded event repository.

Root confirmed implementation after API freeze, with no second approval wait.
Frontend files, D2d1 facts/reader, schemas, control repository, config, composition,
canonical docs and the earlier frozen proposal are outside worker ownership.

## Exact file map

| Owned path | Responsibility |
|---|---|
| `hub/application/workflow_operator.py` | Add independent DAG TypedDicts and detail/list return unions; original v1 DTO and integration return types unchanged. No new service. |
| `hub/infrastructure/workflow_operator_repository.py` | Owner-scoped schema-aware public detail/list; explicit v1 guards in integration/acceptance; DAG events read/redaction branch. Preserve original `_detail` and v1 serialization. |
| `hub/infrastructure/workflow_dag_operator.py` (new) | Scoped original-connection facts read, pure whitelisted projection/DTO mapping and Python all-history budget aggregation. No ArtifactStore dependency or write. |
| `tests/test_workflow_dag_operator.py` (new) | Real Flask/SQLite/auth/mixed-list/detail/events/read-only/negative authority tests and meaningful fault/limit/unknown/overflow cases. |
| `docs/superpowers/plans/2026-12-03-dag-readonly-operator.md` | This API, test contract and RED/GREEN evidence. |

The existing route naturally serializes the service return. Route edits are not
required. If an unexpected transport issue requires them, notify Root before
expanding ownership. Root owns JS/UI and canonical doc updates.

## Frozen public API

All fields below are always present on a DAG object, with explicit `null` where
specified. V1 receives **no added discriminator or flag**. HTTP envelopes, owner
identity, query validation and cursors remain original. The discriminant is exact
integer `workflow_definition_version == 2`; bool/string/unknown values reject.

### DAG summary (`WorkflowDagSummaryDTO`)

Contains the original summary fields:

```text
workflow_id:str, workspace_id:str, template_id:str, template_revision:int,
execution_state:str, validation_state:str, acceptance_state:str, revision:int,
reason_code:str|null, created_at:UTC-ISO-str, updated_at:UTC-ISO-str
```

And exactly these DAG-only fields:

```text
workflow_definition_version: 2
execution_supported: false
operations_supported: false
support_reason_code: "dag_dispatch_unsupported"
```

List summaries use stored states after complete schema/definition/digest routing
verification. They do not claim full-facts projection or read every step. The
mixed list has `workflows: list[WorkflowSummaryDTO | WorkflowDagSummaryDTO]` with
the original `next_cursor:str|null`. Owner, sort order (`workflow_id DESC`),
`before` and `LIMIT 1..100` are applied once, without filtering either version or
silently dropping a row. Every selected row is validated; a corrupt row fails the
page, not a partial response. No cross-owner definition is read.

### DAG detail (`WorkflowDagDetailDTO`)

Contains the summary fields above. `execution_state`, `validation_state` and
`reason_code` use the existing pure `project_execution_facts`; stored
`acceptance_state` is metadata, never an acceptance grant. Additional fields:

```text
delivery_state: "unavailable"
delivery_digest: null
steps: WorkflowDagStepDTO[]            # every current step, 1..32 canonical order
budget: WorkflowDagBudgetDTO[]         # one per current step, all history included
root_budget: WorkflowDagRootBudgetDTO|null
cancel_requested: bool
pause_requested: bool
admission_mode: "open"|"drain"|"frozen"
max_parallel: int                      # declared 1..4, not a live permit
failure_policy: "fail_fast"
event_sequence: int
ready_steps: str[]                     # pure proposals, not admitted/supported
active_steps: str[]                    # pure current occupancy observation
required_outputs_ready: bool
all_steps_succeeded: bool
```

No `cancel_steps` is exposed while operations are unsupported. `ready_steps` is
explicitly a projection proposal; UI must display unsupported execution and disabled
controls. Delivery remains unavailable/null even for succeeded steps with outputs.

### DAG step (`WorkflowDagStepDTO`)

```text
step_key:str, generation:int, kind:str,
execution_state:str, validation_state:str, subject_digest:str|null,
reason_code:str|null,
outputs: WorkflowDagOutputDTO[], evidence: WorkflowEvidenceDTO[],
position:int, requires:str[],
isolation_mode: "read_only"|"isolated_writer"|"serial_writer"
```

Validation uses the pure projection's per-step verdict. Isolation is a declared
mode only; workspace/writer refs, paths, registration facts and target/config are
not public. `requires` is the declared direct predecessor list in canonical order.
Evidence uses the original whitelist (`evidence_key`, `validator_ref`,
`subject_digest`, `source`, `result`, report artifact ID/SHA/size/content_digest).

`WorkflowDagOutputDTO` is exactly:

```text
output_key:str, artifact_id:str, sha256:str, size:int,
kind: "artifact"|"structured"|"code_publication"
```

An output declared `code_revision` is presented as `kind="code_publication"` with
the stored **publication envelope artifact** triple. It is never represented as a
`CodeRevisionReference`, source revision or source bundle. This GET does not read
its JSON envelope or any artifact bytes. Artifact/structured kinds retain their
declared kind and stored immutable artifact triple.

### Historical budget (`WorkflowDagBudgetDTO`)

```text
step_key: str
generation_count: int
reserved_tokens: int|decimal-string|null
reserved_requests: int|decimal-string|null
charged_tokens: int|decimal-string|null
charged_requests: int|decimal-string|null
settlement: "unavailable"|"reserved"|"unknown"|"settled"
cost: null
cost_state: "unknown"
```

Aggregate every validated `DagStepBudgetFact` across **all generations**, up to
1024 total rows. Return one item in current canonical step order, even when there
are no reservations. Empty group: `generation_count=0`, all four count fields
`null`, `settlement="unavailable"`. For nonempty groups, reserved values are exact
Python sums. Each charged dimension is `null` if any contributing value is null;
otherwise sum it exactly. `settlement` is unknown if any row is unknown, reserved
if any row is reserved, otherwise settled. Nullable charge stays unknown even if
some other historical row has a known charge. Do not use SQL `SUM` (64-bit
overflow/truncation) or `coalesce` unknown values to zero.

JSON counters up to `9007199254740991` remain integers; exact larger aggregate
sums become canonical decimal strings using the established original `_count`
convention. Source rows are individually bounded by the original facts validator.
No live usage projection, zero-cost conclusion, physical budget guarantee or
read repair is performed. `generation_count` counts reservation rows, not maximum
generation and not all historical step records.

`WorkflowDagRootBudgetDTO` is exactly the real original row:

```text
max_tokens:int, max_requests:int, charged_tokens:int, charged_requests:int,
settlement:"reserved"|"unknown"|"settled"
```

When no root row exists, `root_budget=null`. No root reservation, root limit DTO,
zero charge or settled state is fabricated from the definition. Root values are
not added to child sums and the GET does not settle the ledger.

### Events and error boundary

V1 event serialization remains unchanged. DAG events use the original 0..safe-int
`after`, 1..100 limit, owner scope and `next_cursor`. First inspect the actual
version through the original repository. For schema 2, validate bounded event
headers and map payload through an exact, typed allowlist: safe IDs/enums/digests/
bounded ID-generation lists and numeric charges only. Never pass an arbitrary
nested value merely because its top-level key is allowed. Omit non-allowlisted or
ill-typed payload values; malformed root JSON/header fails closed with bounded
`dag_operator_events_invalid`. No dispatch tokens, provider/attempt details,
paths, raw definitions/resolved config, content bytes or isolation registrations.

Unknown/cross-owner workflow retains original opaque HTTP 404 `not_found`.
Invalid query/identity retains original HTTP 400/401. Invalid/partial/future
schema, wrong association, closure/sentinel failure and invalid facts retain
original bounded repository errors (HTTP 503 via existing operator wrapper),
without SQL/path details. No corrupt DAG falls back to v1. New helper errors are
bounded `dag_operator_events_invalid` only; no unsupported execution operation is
added. Integration/acceptance/control retain `workflow_schema_unsupported` before
any command, operation receipt, generation, acceptance, event or row mutation.

## Authority, same-connection and compatibility gates

- Public detail determines the version through `_schema_version` in its original
  read transaction. Schema 1 calls the unchanged original `_detail`. Schema 2
  reads complete D2d1 facts on that same connection and projects pure metadata.
- Public list validates selected schema versions then maps original v1 summary or
  explicit DAG summary. It must not call `_require_v1` on each candidate.
- `integration_detail` explicitly `_require_v1` before entering shared detail and
  retains original active integration scope checks. Do not route it through public
  schema-aware detail. `acceptance` explicitly `_require_v1` before shared detail,
  prior receipt lookup or mutation. Original controls remain untouched and denied.
- GET may issue bounded SELECT/inspection PRAGMAs only. It must not instantiate a
  backend, resolve input/store content, inspect filesystem paths, acquire writer
  claims, invoke registry hooks, or create commands/reservations/edges/leases.
- No schema/data migration, gate change or D2d1 reader modification is needed.
  Reader 18 and complete reader 19 are both supported; malformed/future markers
  fail through original inspectors.

## Implementation tasks and tests

### Task 1: actual HTTP RED and mixed-list contract

- [x] Reuse real Flask setup and original platform SQLite fixture with schema-1
  workflow; explicitly migrate D2a+routing and create 1/9/32-step DAGs through the
  existing create API. Parametrize exact reader 18/19 migration.
- [x] Assert actual GET succeeds with the frozen independent DAG DTO and output/
  evidence/projection metadata. Current `_detail._require_v1` must produce the
  initial meaningful RED (HTTP 503 instead of 200).
- [x] Assert mixed owner list with both versions/pagination returns every selected
  row once, exact v1 shape and strict DAG flags; original v1-only candidate guard
  supplies a second actual RED.
- [x] Run RED and retain command/output before implementation.

### Task 2: exact DTO mapping and bounded history

- [x] Add independent TypedDicts/return unions, pure whitelist mapper and original
  connection facts reader. Preserve v1 fields and `_detail` body.
- [x] Add tests for direct requires/isolation modes, pure proposals, unavailable
  delivery, output kinds (especially publication envelope), evidence whitelist and
  no internal config/token/path leakage.
- [x] Create real historical step+budget rows: no rows, mixed reserved/unknown/
  settled/null charges, 1024 success/1025 sentinel failure, and individually safe
  values whose aggregate exceeds JS-safe/SQLite sum bounds. Check decimal strings,
  unknown preservation and root missing/present exactness.

### Task 3: write-authority rejection, event redaction, faults

- [x] Test real Flask operator/machine credential/cross-owner scope and malformed
  query behavior. GET/list/events must not elevate integration or acceptance.
- [x] Explicitly guard integration/acceptance with v1 before shared detail;
  test original active identity plus schema2 and all original control actions deny
  without operation/command/event/state writes.
- [x] Support bounded DAG events with deep typed redaction; inject secret-like
  paths/tokens in forbidden keys and nested allowed keys. Test malformed JSON,
  wrong headers and owner scope.
- [x] Compare original database full `iterdump`/inventory/schema/row counts before
  and after repeat/concurrent reads and injected projection/DTO errors. Assert no
  ArtifactStore open/get/content, backend, dispatch, command or writer acquisition.
- [x] Test corruption and reader18/19/future/partial schema errors preserve no-write
  behavior and never produce a truncated/partial graph.

### Task 4: fresh focused and compatibility verification

- [x] Run new suite plus original HTTP, DAG facts/reader/projection/repository/
  isolation compatibility, control/integration/budget tests relevant to changed
  boundaries. Expand only for new failures or unresolved concerns.
- [x] Run full default Ruff on changed Python files, Python 3.10 AST, UTF-8/no-BOM,
  links/whitespace and `git diff --check`.
- [x] Freeze exact owned-file hashes, return RED/GREEN evidence and no-live-
  execution limitation to Root. No stage/commit or canonical navigation edits.

## API freeze and implementation evidence

Root approved this DTO direction and implementation in the current task, including
`support_reason_code="dag_dispatch_unsupported"`, strict version 2, fixed false
flags, no public `cancel_steps`, unknown-preserving budget and publication-envelope
output distinction. API is frozen by this plan before code. Actual RED/GREEN and
review evidence is appended after tests, never inferred from document completion.

### Verification evidence (2026-12-03)

- Meaningful RED before implementation: `python3 -m pytest tests/test_workflow_dag_operator.py -q --tb=short --basetemp=/tmp/agent-fleet-dag-operator-red-20261203-v2` → **8 failed, 1 passed**. The failing cases all exercised real schema-2 HTTP detail/list/events and received the original `workflow_schema_unsupported` 503; the v1 shape/control denial case passed.
- Focused GREEN: `python3 -m pytest tests/test_workflow_dag_operator.py tests/test_workflow_http.py -q --tb=short --basetemp=/tmp/agent-fleet-dag-operator-green-20261203-v2` → **92 passed in 7.88s**.
- Compatibility GREEN: `python3 -m pytest tests/test_workflow_dag_operator.py tests/test_workflow_http.py tests/test_workflow_dag_execution_reader.py tests/test_workflow_dag_execution_facts.py tests/test_workflow_dag_isolation_compatibility.py tests/test_workflow_control.py tests/test_fleet_mcp_boundary.py -q --tb=short --basetemp=/tmp/agent-fleet-dag-operator-full-20261203-v1` → **591 passed in 16.79s**.
- Additional projection/repository/routing/migration verification: **161 passed, 1 intentional legacy assertion**. `tests/test_workflow_dag_repository.py::test_operator_and_controls_reject_before_old_dto_or_receipt` still expects schema-2 list/detail/events to reject; those three reads are now the explicitly supported product surface. Controls, refresh projection and budget projection remain rejection paths and were covered by the same test.
- Static checks: `ruff check` on all four owned Python files, `git diff --check`, UTF-8 without BOM and Python 3.10 AST parse all pass. `ruff format --check` is not used as a gate because the pre-existing application/repository files contain unrelated formatting drift that would create a large non-feature diff.

### Root integrated review / 2026-12-03

Root reviewed the original owner-scoped read branches, whitelisted DTO mapping,
historical budget arithmetic, schema-1 guards and the strict browser parsers.
The obsolete repository assertion was narrowed to retain rejection of writes,
projection and budget authority while accepting the three newly supported GET
surfaces. This change does not permit a DAG control or execution operation.

Fresh integrated command (installed Playwright and Chrome; no download):

```sh
FLEET_PLAYWRIGHT_MODULE=<playwright-runtime> \
FLEET_BROWSER_CHANNEL=chrome PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
  tests/test_frontend_workflow_dag.py tests/test_frontend_workflow_contracts.py \
  tests/test_workflow_browser.py tests/test_workflow_deeplink.py \
  tests/test_workflow_dag_operator.py tests/test_workflow_http.py \
  tests/test_workflow_control.py tests/test_workflow_dag_repository.py \
  tests/test_artifact_input.py tests/test_artifact_receive.py -q -p no:cacheprovider
```

Result: **268 passed in 68.19s**, no failures or skips. The DAG fixture runs the
actual 32-step reader-19 HTTP response at 1440/390px, checks every step and safe
literal metadata, disables mutations and preserves pending operation recovery;
the same command verifies the original Workflow browser and deep-link behavior.
Two earlier attempts did not run tests (missing optional runtime path, then an
incorrect test filename); neither is counted as passing evidence.

Full default Ruff passed for the application/repository/mapper, both new test
modules and the narrowed original repository test. Node syntax checks passed for
the three changed JS modules and browser fixture. All six Python files parse
under AST feature version 3.10 and decode as UTF-8 without BOM; this is syntax
evidence, not a Windows or Python-3.10 runtime result. `git diff --check` passed.

Scope-specific D4 evidence is complete for a read-only operator: exact graph DTO,
dependencies/isolation declarations, original GET recovery and mobile/browser
presentation. D4's execution controls, invalidation, accepted delivery, full fan
execution and release criteria stay unchecked in the parent plan.

Root's second independent backend matrix includes the operator, original HTTP,
D2d1 execution reader/facts, isolation compatibility, controls, MCP boundary,
pure projection, durable DAG repository and original routing:

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
  tests/test_workflow_dag_operator.py tests/test_workflow_http.py \
  tests/test_workflow_dag_execution_reader.py tests/test_workflow_dag_execution_facts.py \
  tests/test_workflow_dag_isolation_compatibility.py tests/test_workflow_control.py \
  tests/test_fleet_mcp_boundary.py tests/test_workflow_dag_projection.py \
  tests/test_workflow_dag_repository.py tests/test_workflow_dag_routing.py \
  -q -p no:cacheprovider
```

Result: **733 passed in 22.51s**, no failures or skips. This overlaps the 268-test
matrix above and the worker's earlier compatibility commands; counts are not
added together. The earlier intentional-obsolete-assertion report is superseded
by the real narrowed repository test passing in both root matrices.

### Independent browser-recovery review and repair / 2026-12-03

Independent review found one P2 regression: selecting a DAG hid every retry
button, including an unrelated schema-1 creation whose response was lost. With
only a DAG in the list, the pending create blocked the create button and its own
recovery entry. Root added a real Chrome regression to the existing original-HTTP
fixture: all GET data comes from production routes and strict parsers; only the
list is narrowed to its one legitimate DAG and the create request is dropped.
The initial regression run failed at the intended assertion: **0 retry buttons != 1**,
`1 failed in 3.28s`. This first result alone did not distinguish the implementation
defect from a render timing issue. The request token remained in the scoped
session journal. Root then made the browser wait for the actual recovery button
and temporarily restored only the old selected-workflow condition. That intended
RED failed with `Timeout 12000ms exceeded` at the recovery button, **1 failed in
15.55s**. The production fix was restored in a `finally` block before GREEN.

The fix checks the pending operation's workflow identity rather than the selected
workflow. Known DAG controls stay hidden/denied, while an unrelated create retains
its explicit same-token retry. The regression also reloads, verifies zero automatic
POST replay, checks the identical pending payload and exercises the explicit retry
with the original full request/token.

The earlier `34 passed in 54.49s` browser report did not establish the new
recovery regression and is not post-fix evidence for it. Root's fresh final
command uses the installed browser environment above and:

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
  tests/test_frontend_workflow_dag.py tests/test_frontend_workflow_contracts.py \
  tests/test_workflow_browser.py tests/test_workflow_deeplink.py \
  tests/test_workflow_dag_operator.py tests/test_workflow_http.py \
  tests/test_workflow_control.py tests/test_workflow_dag_repository.py \
  tests/test_artifact_input.py tests/test_artifact_receive.py \
  -q -p no:cacheprovider --tb=short
```

Result: **268 passed in 68.98s**, no failures or skips, including the revised
recovery fixture with explicit render waits. A command accidentally run
without `FLEET_PLAYWRIGHT_MODULE` reported one skip; it is excluded from passing
evidence. The independently reviewed backend has no additional confirmed P0–P2
issue. Backend production code did not change after the 733-test matrix.
