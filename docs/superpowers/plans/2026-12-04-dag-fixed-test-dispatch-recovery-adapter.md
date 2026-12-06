# Schema-2 Fixed-Test Same-Writer Recovery Adapter Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Reuse an existing schema-2 fixed-test external Command binding, or return an occupied deferred/unknown result, through the caller's original Workflow writer.

**Architecture:** A dedicated recovery service calls the existing dispatch reader exactly once with the caller-owned connection, repository, scope, trusted registration and command public key. Available Command statuses yield an immutable external binding and only an `ExecutionObservation(state="unknown", evidence_source="unknown")`; `unknown`/`expired` status, reader miss, or bounded reader error returns deferred/unknown with no binding. No result grants creation, release, execution or settlement authority.

**Tech Stack:** Python 3.10+, existing SQLite Workflow writer and dispatch reader, immutable execution DTOs, pytest, Ruff.

## Global Constraints

- Create only `hub/infrastructure/workflow_fixed_test_dispatch_recovery.py`, `tests/test_workflow_fixed_test_dispatch_recovery.py`, and this plan.
- Consume only `read_fixed_test_dispatch_in_writer`; do not query or mutate storage in the adapter.
- Accept the caller-owned original transaction; never open a connection, transaction or savepoint, and never commit, roll back or change factories.
- Never call `authorize_dispatch`, `create_or_lookup`, `enqueue`, `CommandRepository.get`, release, settlement or terminal receipt readers.
- Do not modify `WorkflowDispatchService`, `WorkflowRepository` v1 methods, coordinator composition, Node consumers or gates.
- Reuse only a matching external binding with `run_id=None`; no replacement token, Command or Run is synthesized.
- Command status and outbox delivery state do not establish runtime or terminal state. Queued/leased/accepted/running/succeeded/failed preserve an external binding but expose runtime unknown; unknown/expired status defers without a reusable binding. Every result retains occupancy and denies creation, execution, release and settlement.
- All files use UTF-8 without a BOM. Do not stage, commit, merge or push.

## File Responsibilities

- `hub/infrastructure/workflow_fixed_test_dispatch_recovery.py`: immutable recovery result, a same-writer service, and a public functional entry point.
- `tests/test_workflow_fixed_test_dispatch_recovery.py`: original migration/admission/Command/outbox fixtures, missing/conflicting/malformed cases, same-writer/factory/trace assertions, and v1 isolation.
- This plan: contract, task checklist, fresh verification evidence and limitations. The [dispatch reader plan](2026-12-04-dag-fixed-test-dispatch-recovery-reader.md) owns the underlying lookup validation; the [consumer plan](2026-12-04-dag-fixed-test-dispatch-consumer.md) owns future execution integration.

### Task 1: Freeze and test the recovery contract

**Interfaces:** `FixedTestDispatchRecoveryService(repository).recover_in_writer(connection, *, owner_id, workspace_id, workflow_id, step_key, generation, registration, command_public_key)` and `recover_fixed_test_dispatch_in_writer(connection, *, repository, owner_id, workspace_id, workflow_id, step_key, generation, registration, command_public_key)` return frozen `FixedTestDispatchRecoveryObservation`.

- [x] Add tests for a present external binding and immutable unknown runtime observation; queued/leased/accepted/running/succeeded/failed remain runtime unknown while `unknown`/`expired` defer without a reusable binding.
- [x] Cover a missing Command/outbox pair at `intent`, `sending`, `unknown` and `bound`; cover missing/orphan outbox, invalid Command, registration/context/dispatch conflicts, invalid requests, DTO mutations and all bounded reader errors.
- [x] Cover caller prior writes, tuple/Row/dict factories, read-only SQL trace, unchanged snapshots/`total_changes`, no alternate connection or repository methods, unexpected reader failures, and unchanged v1 dispatch storage.
- [x] Initial focused implementation runs exposed fixture issues: the injected reader shell used an invalid repository/forged registration, the trace assertion included reader-owned schema SQL, and an invalid-request test helper duplicated a keyword. These were corrected without weakening production boundaries.

### Task 2: Implement the dedicated adapter

- [x] Call the existing reader exactly once with the original objects and scope. No transaction ownership or storage logic is added.
- [x] Validate the returned immutable lookup shape before exposing a binding. A present result must match the requested scope, dispatch token, derived Command ID, bounded statuses/outbox state, complete digests and external binding with null Run ID.
- [x] Produce `ExecutionObservation(binding, "unknown", reason_code="workflow_fixed_test_runtime_unverified", evidence_source="unknown")` for available statuses. Do not read receipts or infer terminal state; `unknown`/`expired` use `workflow_fixed_test_command_state_unverified` and no binding.
- [x] Map missing/unknown lookup to deferred/unknown occupied; normalize only the reader's bounded error type to `workflow_fixed_test_dispatch_recovery_unavailable`. Unexpected exceptions and forbidden spies remain visible.
- [x] Return immutable false authority flags for create, execute, release and settlement, and an immutable true occupancy-retained flag on every path.

### Task 3: Verify and hand off without integration

- [x] Fresh final focused recovery: `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_workflow_fixed_test_dispatch_recovery.py -q -p no:cacheprovider --tb=short` → **99 passed in 39.05s**.
- [x] Fresh combined recovery/reader/v1 regression before the final invalid-input-only tests: `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_workflow_fixed_test_dispatch_recovery.py tests/test_workflow_fixed_test_dispatch_reader.py tests/test_workflow_dispatch.py tests/test_remote_workflow_test_execution.py -q -p no:cacheprovider --tb=short` → **217 passed in 105.50s**. The root coordinator independently repeated the same four-module regression → **217 passed in 106.23s**.
- [x] Final `ruff check hub/infrastructure/workflow_fixed_test_dispatch_recovery.py tests/test_workflow_fixed_test_dispatch_recovery.py`, `python3 -m py_compile` on those files, `git diff --check`, and UTF-8/no-BOM checks on all three owned files passed.
- [x] No files were staged, committed, merged or pushed; unrelated worktree changes remain untouched. This adapter is not wired into coordinator composition and does not resolve the independent Node consumer RED.

## Limits

This slice installs no coordinator route and grants no execution or terminal authority. Atomic first dispatch/Command/outbox/bind, Node first-claim execution, trusted Linux qualification, authenticated terminal delivery, physical stop and settlement remain separate consumers under the existing closed gates.

## Original coordinator recovery integration (2026-12-05 continuation)

The next step consumes this completed reader from the existing scheduler. It
keeps the production admission refusal and adds no state machine or execution
provider. Files: `hub/infrastructure/workflow_fixed_test_coordinator.py`,
`hub/application/workflow_fixed_test_dispatch.py`,
`hub/application/workflow_coordinator.py`, and
`tests/test_workflow_fixed_test_coordinator_recovery.py`. The existing
`hub/infrastructure/workflow_fixed_test_dispatch_reader.py` also needs to accept
occupied `unknown`/`cancelling` steps for lookup; it still grants no execution
or settlement permission.

- [x] Reproduce the missing coordinator consumer with a real admitted Command,
  then disable new admission and restart the coordinator. Require one original
  writer lookup and an unknown `ExecutionObservation` on the tick summary.
- [x] Add `recover_existing(claim, *, registration, step_key, generation,
  expected_revision, now)` to the existing coordinator store. Revalidate retained
  configuration, current claim/revision and exact current generation before
  invoking `FixedTestDispatchRecoveryService.recover_in_writer` on that connection.
- [x] Forward recovery through the existing participant with `run_owned_io`.
  Missing/conflicting lookup raises its bounded reason after transaction exit;
  it never calls admission, Command enqueue, a runner or settlement.
- [x] Prioritize already-dispatched current DAG steps before preparation/new
  dispatch flags in `_advance_dag`. Add a default-empty tuple of recovered
  `ExecutionObservation` values to `TickSummary`; no transport status is terminal.
- [x] Verify missing command/outbox, signature mismatch, changed registration,
  stale revision/claim, pause/cancel/drain, two ticks and cancellation ownership.
  Check Command/outbox counts and all budget/capability/writer holds unchanged.
- [x] Run focused recovery/coordinator, adjacent reader/preparation/budget/v1
  dispatch regression, safety Ruff, compile and UTF-8/diff checks. Record actual
  evidence in this plan and link it from the long-term plan.

### Integration evidence and review findings

- Original missing-consumer RED: the restarted coordinator returned no recovery
  field (`AttributeError: TickSummary has no dag_dispatch_recoveries`). The first
  recovery/coordinator selection then passed 21 tests, followed by 17 recovery
  cases covering closed gates, missing/corrupt commands, claim and revision
  fences, and one original read-only writer lookup.
- Additional cancellation, duplicate-coordinator and missing-registration cases
  passed **3 tests in 4.32s**. Cancellation waits for the owned writer to exit
  before releasing its claim; the command, outbox and occupancy rows are stable.
- The first broad selection exposed **403 passed, 3 failed**: ordinary native
  DAG siblings were incorrectly routed to fixed-test recovery. The consumer now
  selects only an explicit fixed-test registration or its original derived
  external Command binding. The three original budget-observation regressions
  then passed in **1.37s** without changing their assertions.
- A new occupied-unknown test exposed the reader's old step-state restriction.
  Lookup now accepts `unknown` and `cancelling`; explicit unknown reconciliation
  remains governed by the original scheduler. The result remains runtime unknown.
- Six malformed/cross-scope result cases failed before handoff validation was
  added. The participant now checks exact request/target identity, denies all
  authority flags, and rejects terminal/output evidence and malformed returns.
  Their final results are included in the broad verification below.

Final root verification (29 dedicated coordinator-recovery cases are included):

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:tests python3 -m pytest -q -p no:cacheprovider \
  tests/test_workflow_fixed_test_coordinator_recovery.py \
  tests/test_workflow_fixed_test_coordinator.py \
  tests/test_workflow_fixed_test_dispatch_recovery.py \
  tests/test_workflow_fixed_test_dispatch_reader.py \
  tests/test_workflow_coordinator.py \
  tests/test_workflow_dag_preparation_coordinator.py \
  tests/test_workflow_dag_budget_precheck_coordinator.py \
  tests/test_workflow_dispatch.py tests/test_remote_workflow_test_execution.py --tb=short
```

Result: **415 passed in 408.16s**, exit 0. Scoped Ruff (`E9,F63,F7,F82,F401`),
in-memory compilation, UTF-8/no-BOM and `git diff --check` passed. Tests used local
fixtures; the command does not establish the provider/receipt workers' separately
changing files or the original full-chain positive execution probes.

All these tests use the real local repository and original transaction with
fixture qualification. They do not establish a live Linux execution or terminal
settlement. Test selections overlap and must not be added together.

The historical Node-side manual-only RED is not replaced by this Hub consumer:
NodeJournal restart/first-claim execution and actual provider recovery still need
their own positive evidence. Frozen storage continues to reject the original
writer fence; it cannot grant recovery mutation or release.
