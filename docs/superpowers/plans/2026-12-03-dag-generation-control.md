# DAG Generation Control Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task by task. The parent owns shared-file integration, review, staging, commits, and release evidence. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add schema-2 DAG retry/invalidate control to the original transactional Workflow authority, creating only the selected node and its real DAG descendants while preserving unrelated branches and historical generations.

**Architecture:** `WorkflowControlRepository` remains the only writer for control operations and receipts. Schema-2 control reads the canonical `WorkflowDagDefinition`, computes descendants with the existing bounded DAG helper, rechecks current generation/state/isolation facts inside the existing SQLite transaction, and writes operation receipt, historical/current step rows, input pins, run revision, and event atomically. Schema 1 keeps its current `generation_plan` behavior and byte-level semantics. This plan stops before dispatch, admission, provider invocation, budget settlement, or writer-lease acquisition.

**Tech Stack:** Python 3.10+, frozen dataclasses and existing workflow domain types, SQLite WAL transactions, pytest, existing Flask/control service, no new dependencies.

## Global Constraints

- Work only on the feature branch `codex/tarobird-deep-development`; preserve primary `main` worktree and unrelated shared changes.
- All files are UTF-8 without BOM; no broad cleanup or deletion.
- Schema 1 control behavior, receipts, operation idempotency, `generation_plan`, `LIMIT 8` semantics, and error codes remain unchanged.
- Schema 2 control is default-off unless the existing explicit DAG control gate and validated reader/schema markers permit it; unsupported or incomplete markers fail closed.
- A DAG retry is allowed only for a failed selected node; invalidate may target a terminal selected node permitted by the existing control contract, but active, unknown, held, isolated, cancelling, or unresolved execution must reject before mutation.
- A selected schema-2 generation affects exactly the selected step and `dag_descendants(definition, selected_step)`, including joins, and never affects siblings or unrelated disconnected mandatory nodes.
- Every new generation preserves immutable historical rows and exact producer-generation/input/output references; it starts without old resolved snapshots, evidence, dispatch tokens, receipts, or delivery/acceptance state.
- Old operation tokens replay the exact frozen receipt; the same token with a different body returns `idempotency_conflict`; stale revision/generation returns a conflict without partial writes.
- No dispatch/admission/provider/process/network I/O is introduced by this plan. A successful control receipt means only generation state changed.

## File Map

| File | Responsibility |
|---|---|
| `hub/infrastructure/workflow_control_repository.py` | Version gate, schema-2 control transaction, descendant generation plan, immutable row/event/receipt writes; preserve schema-1 path. |
| `hub/domain/workflow_control.py` | Add a small typed helper only if the repository needs a schema-2 generation plan result; do not alter schema-1 `generation_plan` semantics. |
| `tests/test_workflow_dag_control.py` | New RED/GREEN diamond, sibling, stale completion, idempotency, fail-closed, rollback, and history tests. |
| `tests/test_workflow_control.py` | Existing schema-1 regression coverage; add only compatibility assertions if a shared guard changes. |
| `tests/test_workflow_dag_repository.py` | Existing schema-2 marker/definition fixture helpers and current-generation persistence assertions where needed. |
| `docs/superpowers/plans/2026-12-03-dag-generation-control.md` | Track evidence and exact boundaries. |
| `docs/development/agent-workbench/delivery.md` and `README.md` | Parent updates only after independent verification; do not claim DAG execution. |

## Task 1: Freeze the schema-2 control contract with RED tests

**Files:** Create `tests/test_workflow_dag_control.py`; inspect `hub/domain/workflow_control.py`, `hub/infrastructure/workflow_control_repository.py`, and existing DAG repository fixtures.

**Interfaces:** Consume `WorkflowControlRequest`, `WorkflowControlRepository.control`, `parse_definition`, `dag_descendants`, and the existing `make_setup`/DAG fixture helpers. Produce failing tests that define exact result/error behavior without changing production code.

- [x] **Step 1: Build a canonical diamond fixture.** Use four steps `code`, `review-a`, `review-b`, `join` with `review-a` and `review-b` requiring `code`, and `join` requiring both reviews. Persist it through the existing schema-2 workflow creation fixture so the repository uses the canonical expanded definition.
- [x] **Step 2: Add descendant-only invalidation test.** `test_dag_invalidate_preserves_additional_unrelated_root` submits a dedicated `invalidate` request, checks that the receipt contains only `review-a` and `join`, and proves an extra mandatory root remains current at generation 1. The retry closure test separately proves `review-b` stays at generation 1.
- [x] **Step 3: Add retry-state tests.** Coverage proves failed selection plus running/unknown/cancelling refusal. The descendant blocker matrix covers held/isolated reservations and waiting_external/waiting_node/paused states; `logical_state` snapshots all control-owned workflow tables before and after refusal to prove zero durable delta.
- [x] **Step 4: Add history and stale-completion tests.** The first and second diamond generation tests retain historical rows and preserve the sibling generation. `test_original_observation_path_cannot_apply_completion_to_old_dag_generation` calls the original `apply_observation` entry after regeneration and verifies schema-2 fail-closed refusal with zero durable delta. This proves the current unsupported execution boundary; it does not claim an executable schema-2 observation/recovery path.
- [x] **Step 5: Add idempotency and atomic rollback tests.** Same-token replay returns the original receipt. Parameterized conflicts cover action, expected_revision, step_key, expected_generation, reason, and input_refs; the input_refs conflict uses a valid reference tuple and is detected before new authorization/rebinding. Mid-write failures injected after input-pin handling and after the generations event roll back all snapshotted workflow tables. Changing action from invalidate to retry also clears reason so the new request remains contract-valid; client_token is the idempotency key and is not a digest field.
- [x] **Step 6: Run RED.** Run `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_workflow_dag_control.py -q -p no:cacheprovider --tb=short`. The initial run failed six tests at the existing `workflow_schema_unsupported` boundary before implementation.

## Task 2: Implement the bounded schema-2 generation plan

**Files:** Modify `hub/infrastructure/workflow_control_repository.py`; create or modify `hub/domain/workflow_control.py` only if a typed helper is required.

**Interfaces:** Consume canonical `WorkflowDagDefinition`, `dag_descendants`, current `workflow_steps`, `workflow_evidence`, `workflow_input_artifacts`, and the existing transaction/receipt helpers. Produce an internal immutable tuple of `(step_key, previous_generation, new_generation)` ordered by canonical topological order, plus the existing `WorkflowControlReceipt`.

- [x] **Step 1: Add an exact schema discriminator guard.** Read the validated workflow definition/schema marker inside the transaction. Route schema 1 to the existing `_regenerate` unchanged. Route schema 2 only when the explicit DAG control marker is enabled and the reader/schema metadata is complete; otherwise raise the existing unsupported/fail-closed repository error before any write.
- [x] **Step 2: Compute selected plus descendants.** Parse the canonical definition once, verify the requested step exists and its current generation equals `expected_generation`, call `dag_descendants(definition, request.step_key)`, and order the selected set by canonical topological order. Do not use declaration-order tails, `LIMIT 8`, or `generation_plan` for schema 2.
- [x] **Step 3: Recheck control safety for every affected node.** Read current rows and capability/isolation state under the same writer transaction. Reject unknown, active, held, isolated, cancelling, unresolved, stale, or missing rows with the existing typed error. A sibling or disconnected node must not block or mutate the operation unless it is itself in the selected descendant closure.
- [x] **Step 4: Create immutable generations.** For each affected node, mark the old row and its evidence/dispatch/output/receipt projections historical, insert a new current row at `previous_generation + 1`, copy only the canonical contract template with any authorized selected input override, and create fresh input-artifact pins. Do not copy resolved snapshots, output evidence, command IDs, dispatch tokens, or delivery/acceptance digest.
- [x] **Step 5: Reset run-level control state atomically.** Increment the workflow revision once, set execution/validation/acceptance state to the existing pending/running values, clear delivery digest and reason, clear worker lease, and emit one `workflow.generations_created` event containing action and the exact affected generation pairs. Keep old events and operation rows immutable.
- [x] **Step 6: Preserve receipt replay.** Store the canonical request digest and receipt in `workflow_operations` in the same transaction. On replay, return the stored receipt before reading or mutating new state; conflicting body returns `idempotency_conflict`.
- [x] **Step 7: Run focused GREEN tests.** Run `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_workflow_dag_control.py tests/test_workflow_control.py tests/test_workflow_dag_repository.py -q -p no:cacheprovider --tb=short`; Root observed 92 passed in 6.89s.

## Task 3: Verify rollback, concurrency, and stale-authority fences

**Files:** Modify `tests/test_workflow_dag_control.py` only unless a production defect is proven.

- [x] **Step 1: Add concurrent CAS test.** `test_two_os_process_dag_controls_share_one_cas_revision` starts two spawned OS processes against the same SQLite database and expected revision. It verifies one revision-2 receipt, one `revision_conflict`, one operation/event, and exactly one two-node generation set.
- [x] **Step 2: Add stale completion test through the original observation path.** The original `apply_observation` entry rejects the old-generation completion with `workflow_schema_unsupported`; all snapshotted current/history, reservation, writer, event, artifact, and receipt rows remain unchanged. Execution-level generation-aware completion recovery remains outside this control/history slice.
- [x] **Step 3: Add diamond sibling test.** `test_second_diamond_generation_advances_only_selected_branch_and_join` advances `review-a` and `join` through generations 2 and 3, retains generations 1/2 as historical, and keeps `code` and `review-b` current at generation 1. This is a generation-state proof; it does not claim output/evidence publication or successor admission.
- [x] **Step 4: Run all D control verification.** Root ran the fresh P0/P1/D2e matrix with 936 passed and 5 existing platform skips, plus the preparation/control subsets recorded below; no new skip or failure was introduced.

## Task 4: Review, document, and checkpoint

**Files:** Parent-owned docs and reviewed implementation/tests.

- [x] **Step 1: Run static checks.** `/opt/homebrew/bin/ruff` CI safety selection, `compileall`, UTF-8/no-BOM, `node --check`, and `git diff --check` passed for the changed slice.
- [x] **Step 2: Inspect transaction evidence.** The schema-2 path performs only SQLite reads/writes inside the writer, preserves schema-1 routing, and leaves `dag_control_enabled` default false; no provider/process/network or filesystem call was added.
- [x] **Step 3: Update delivery docs.** README, delivery, subsystem, references, DAG plan, and this plan record only local L1/L2 control/history evidence and retain closed dispatch/admission/execution gates.
- [x] **Step 4: Parent review and commit.** Root completed the integrated review and focused feature-branch checkpoint after fresh verification. Worker changes remain reviewable; workers did not stage or commit. No push or deployment is included.

## Acceptance Matrix

| Case | Expected result |
|---|---|
| Diamond invalidate `review-a` | New generations for `review-a` and `join`; `review-b` unchanged. |
| Retry active/unknown/held/isolated/cancelling | Fail closed with no mutation. |
| Old generation completion after control | Cannot release or mutate the new generation. |
| Same token, same body | Exact stored receipt; zero delta. |
| Same token, changed body | `idempotency_conflict`; zero delta. |
| Stale revision/generation | Conflict; zero delta. |
| Injected writer failure | All generation/event/operation/receipt rows roll back. |
| Schema 1 control | Existing tests and receipts unchanged. |
| No dispatch/admission | No command/outbox/provider/process side effects. |

## Root historical verification record — 2026-12-03

The implementation is present in the shared feature worktree and remains
uncommitted. Fresh verification completed by the parent was:

```text
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
  tests/test_workflow_dag_control.py \
  tests/test_workflow_control.py \
  tests/test_workflow_dag_repository.py \
  -q -p no:cacheprovider --tb=short
92 passed in 6.89s

PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
  tests/test_workflow_dag_preparation_repository.py \
  tests/test_workflow_dag_preparation_integration.py \
  tests/test_workflow_dag_control.py \
  -q -p no:cacheprovider --tb=short
65 passed in 17.81s
```

The parent also ran the broader P0/P1/D2e matrix with **936 passed, 5
skipped** in 136.62 seconds, the delegation regression with **550 passed**,
and the workbench/result-review Python contracts with **19 passed, 7 skipped**.
`node --check` passed for the three changed frontend modules. CI-equivalent
Ruff safety selection passed for changed Python files; `compileall`, UTF-8/no
BOM checks, and `git diff --check` passed.

These parent runs predate the worker hardening cases below. They are retained
as historical matrix evidence and must not be presented as a fresh run of the
expanded 23-case dedicated suite or added to its counts.

## Worker follow-up verification record — 2026-12-03

The worker expanded `tests/test_workflow_dag_control.py` to 23 cases and ran:

```text
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
  tests/test_workflow_dag_control.py \
  -q -p no:cacheprovider --tb=short
23 passed in 1.87s

PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
  tests/test_workflow_dag_control.py \
  tests/test_workflow_control.py \
  tests/test_workflow_dag_repository.py \
  -q -p no:cacheprovider --tb=short
109 passed in 7.21s

/opt/homebrew/bin/ruff check tests/test_workflow_dag_control.py
All checks passed!

python3 -m compileall -q tests/test_workflow_dag_control.py
git diff --check
Both completed successfully with no diagnostics.
```

The 23 dedicated cases directly cover default-off refusal, retry/invalidate
descendant closure, unrelated-root and sibling preservation, historical
generations through the second diamond retry, same-token receipt replay,
field-by-field request digest conflicts, unresolved selected/descendant
refusal, original observation-entry fail-closed refusal, two mid-write
rollback seams, and process-level CAS. The 109-case union includes the dedicated
suite and schema-1/control/repository regressions; the two counts overlap and
must not be summed. The full Root P0/P1 matrix has not been rerun by this worker
after these hardening additions.

This remains local L1/L2 control/history evidence. No dispatch, admission,
provider, writer-lease, usage-settlement, or production gate changed, and no
execution-level schema-2 completion/recovery support is claimed.

## Root follow-up hardening — 2026-12-03

The coordinator preparation follow-up added two regression cases for material
pre-reads that cross a waiting deadline or the coordinator claim lease. The
waiting branch now re-reads the clock after the await, uses the original expiry
writer when `wait_deadline <= ready_now`, and otherwise passes the fresh value to
the existing lease/revision fence. This changes no execution gate or receipt
authority. The two regressions pass alongside the 48-case coordinator suite.
