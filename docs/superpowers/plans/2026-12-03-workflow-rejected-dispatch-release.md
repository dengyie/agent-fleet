# Workflow Rejected Dispatch Release Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Release the original v1 budget and capability reservation only when a first dispatch is definitively rejected before any execution footprint exists.

**Architecture:** `WorkflowDispatchService` already distinguishes a first definitive executor rejection from recovered, bound or uncertain failures. The original `WorkflowRepository.fail_dispatch` must repeat that distinction and verify durable footprints under its writer before calling the existing control release helper. The original Run creator must reject a failed step even if its historical dispatch still has stage `sending`.

**Tech Stack:** Python 3.10+, original SQLite platform database, pytest; no dependencies or schema changes.

## Global Constraints

- Work only in `codex/tarobird-deep-development`; primary worktrees stay protected.
- UTF-8 without BOM.
- Schema 2 execution remains unsupported and all existing gates retain their defaults.
- No artifact, network, filesystem, provider or executor I/O inside the writer.
- Unknown, recovered, bound, isolated, or durably started execution retains budget and capability occupancy.
- Missing provider usage is never interpreted as zero usage.
- No new receipt authority, scheduler, budget ledger, schema marker or production deployment.

---

## Task 1: Prove and close the first-rejection leak

**Owner:** Root.

**Files:**
- Modify: `hub/infrastructure/workflow_repository.py` (`fail_dispatch`).
- Modify: `hub/infrastructure/workflow_run_executor.py` (`_create`).
- Test: `tests/test_workflow_dispatch.py`.

**Interfaces:** Consume the existing `DispatchRecord`, original claim/revision fence, `WorkflowDispatchError.uncertain`, and `WorkflowControlRepository._release_not_started(connection, owner, workflow, step, generation, now)`. Preserve all public signatures and returned errors. Produce a terminal failed step with `not_started=true`, original budget `settled(0,0)`, and capability `released` with the original deterministic release proof, only after the durable no-start check.

- [x] **Step 1: Add and run the actual RED.**

```python
class RejectBeforeCreate(RunStepExecutor):
    async def create_or_lookup(self, token, payload_hash, resolved):
        raise WorkflowDispatchError('target_unavailable', uncertain=False)

with pytest.raises(WorkflowDispatchError, match='target_unavailable'):
    setup.dispatch(RejectBeforeCreate(setup.repository, setup.target, clock=setup.clock))
with setup.repository.transaction(write=False) as connection:
    assert tuple(connection.execute(
        'SELECT settlement,charged_tokens,charged_requests FROM workflow_budget_reservations'
    ).fetchone()) == ('settled', 0, 0)
```

Run: `<primary-worktree>/.venv/bin/python -m pytest tests/test_workflow_dispatch.py::test_definite_first_dispatch_rejection_releases_only_unused_reservations -q`

Observed RED: `1 failed`, actual budget `('reserved', None, None)`; no Run exists. The first bare pytest attempts failed during environment/collection and do not constitute product evidence.

- [x] **Step 2: Add safety and atomicity regressions.** The original Run creator covers unbound and bound Runs, and recovered records remain unknown. Additional cases cover unknown or partially charged/settled budget snapshots, original fixed-test command presence, post-rejection old-token creation, and a post-release owner-queue failure that verifies dispatch, budget and capability writes roll back together. The rollback injection runs after `_event` and `_release_not_started`, immediately before the transaction exits.

- [x] **Step 3: Verify no-start under the original writer.** The original writer requires a first non-recovered `sending`/`dispatching` record, no binding or child request, exact target match, pristine reserved budget, held capability without release proof, no deterministic original Run, no platform command with the original run/remote-test command identity, and no external binding with send/task facts. Otherwise it promotes the outcome to unknown and retains occupancy. The proven branch calls the existing release helper in the same transaction as the observation, step state, event and revision.

```python
if not uncertain:
    uncertain = not self._dispatch_not_started(connection, claim, record, current)
state = 'unknown' if uncertain else 'failed'
# Write original dispatch/step/workflow facts and event.
if not uncertain:
    from .workflow_control_repository import WorkflowControlRepository
    WorkflowControlRepository._release_not_started(
        connection, claim.owner_id, claim.workflow_id, record.step_key, record.generation, now,
    )
```

`_dispatch_not_started` is a private, consumed same-transaction check; it does not grant permission to execute. Its exact implementation belongs with `fail_dispatch` and queries original tables only.

- [x] **Step 4: Reject failed-step creation before inserts.** `_create` now includes `s.state AS step_state` in the original intent query and requires `intent['step_state'] == 'dispatching'` in its existing `admission_closed` guard. Existing execution lookup stays before that guard so a committed Run can still be inspected and recovered.

```python
if (intent['stage'] != 'sending' or intent['step_state'] != 'dispatching'
        or intent['is_current'] != 1 or intent['admission_mode'] != 'open'
        or intent['cancel_requested'] or intent['pause_requested']):
    raise WorkflowDispatchError('admission_closed', uncertain=False)
```

- [x] **Step 5: Run focused GREEN and original regressions.**

Run: `<primary-worktree>/.venv/bin/python -m pytest tests/test_workflow_dispatch.py tests/test_workflow_coordinator.py tests/test_workflow_control.py tests/test_workflow_budget.py tests/test_external_agent_workflow.py -q`

The original dispatch/coordinator/control/budget/external regression matrix passed `190 passed in 14.93s`. The selected remote-test, schema/refusal and preparation backup cross-regression matrix passed `264 passed in 91.52s`. The focused new rejection/retention/rollback selection passed `10 passed`; see Root integration evidence in the workbench references. These checks do not enable schema-2 execution.

- [x] **Step 6: Verify and checkpoint.** CI Ruff safety selection passed for the three changed Python modules and two test files. Python AST `feature_version=(3, 10)`, UTF-8/no-BOM, and `git diff --check` passed. The isolated worktree's changes remain uncommitted; no push, merge, gate change or deployment occurred.

## Root integration verification — 2026-12-03

| Gate | Fresh evidence |
|---|---|
| First-dispatch rejection, occupancy safety, retry fence, and rollback | `<primary-worktree>/.venv/bin/python -m pytest tests/test_workflow_dispatch.py tests/test_workflow_coordinator.py tests/test_workflow_control.py tests/test_workflow_budget.py tests/test_external_agent_workflow.py -q` → `190 passed in 14.93s`; selected focused cases → `10 passed, 25 deselected`. |
| Remote fixed-test, Node, schema refusal, and preparation backup regression | `<primary-worktree>/.venv/bin/python -m pytest tests/test_remote_workflow_test_contract.py tests/test_remote_workflow_test_execution.py tests/test_remote_workflow_test_node.py tests/test_remote_workflow_test_target.py tests/test_workflow_dag_preparation_backup.py tests/test_workflow_schema_catalog.py -q` → `264 passed in 91.52s`. |
| Static checks | Ruff CI safety selection passed for changed Python files; Python AST `feature_version=(3, 10)` passed; `git diff --check` and UTF-8 without BOM passed. A venv `python -m ruff` attempt found Ruff absent there; the installed `ruff` executable then passed the same selection. |
| Boundary | This fixes only a v1 definite first-dispatch rejection with original-writer no-start evidence. It does not settle a completed fixed test or enable schema-2 DAG execution. |

## Root-cause and scope record

The original first rejection already writes `not_started=true` but omits the release performed by unsent cancellation and wait expiry. That omission leaves a permanently held slot and prevents an authorized retry. A blind release on the boolean would be unsafe because the repository also accepts direct callers and a Run may be durably created before its final binding. This plan combines the original negative executor result with original durable footprint checks and a creator terminal-state guard. It does not settle a completed fixed test or enable DAG execution.
