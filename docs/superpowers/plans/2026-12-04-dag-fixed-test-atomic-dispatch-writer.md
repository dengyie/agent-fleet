# Schema-2 Fixed-Test Atomic Dispatch Writer Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Persist first admission, a signed schema-2 fixed-test Command, its original outbox row, and the external dispatch binding in the caller's original Workflow writer transaction.

**Architecture:** A default-off `WorkflowFixedTestDispatchWriter` wraps the existing first-admission participant and `CommandRepository.enqueue(connection=...)` in one outer savepoint. A call-scoped authority guard validates the unsigned request before preparation and the exact signed capability envelope afterward. The step remains `dispatching`; a bound queued Command supplies no runtime, stop, release, publication or settlement authority.

**Tech Stack:** Python, SQLite savepoints, original Workflow/Capability/Command repositories, Fleet schema-2 codecs and Ed25519 signatures, pytest, Ruff.

## Global Constraints

- Work only on `codex/tarobird-deep-development`; preserve other agents' uncommitted changes.
- Own only the new writer, its new tests, this plan, and the scoped enqueue extension in `hub/infrastructure/command_repository.py`.
- Do not modify coordinator/composition/Node/gates/DDL, generic v1 Workflow methods, or the six existing execution REDs.
- Require the caller-owned original SQLite connection, active transaction, `sqlite3.Row`/`str` factories, foreign keys on, query-only off and only `main` namespace.
- Retain admission's current first-generation, single external-source step scope; do not broaden retained-history/replay support.
- Do not open another connection, call Command getters, mutate the global capability guard, run pytest/Node/provider execution, release occupancy, settle usage or claim physical Linux qualification.
- All files are UTF-8 without BOM. Do not stage or commit.

## Files and Interfaces

- Create `hub/infrastructure/workflow_fixed_test_dispatch_writer.py`: default-off atomic participant and frozen result.
- Modify only `CommandRepository.enqueue` in `hub/infrastructure/command_repository.py`: optional call-scoped guard; generic path unchanged.
- Create `tests/test_workflow_fixed_test_dispatch_writer.py`: original preparation/migration/admission fixtures, real enqueue/outbox/bind and rollback/authority probes.
- Create this plan. The parent workbench delivery/reference documents remain the integration index maintained by the parent agent.

```python
class WorkflowFixedTestDispatchWriter:
    def __init__(self, admission, commands, *, signing_key: bytes, enabled: bool = False): ...

    def dispatch_in_writer(
        self, connection, claim, *, step_key: str, generation: int,
        expected_revision: int, now: float,
    ) -> FixedTestDispatchResult: ...

# New optional enqueue keyword. The final bool distinguishes the unsigned
# request from the prepared signed envelope; it is not execution permission.
fixed_test_authority_guard: Callable[[sqlite3.Connection, dict[str, Any], float, bool], None] | None = None
```

### Task 1: Failure-first atomic writer and scoped authority tests

- [x] Build a fixture with `_prepared(..., leaf=False)`, the real reader21 migration, the original `_service(setup)` admission and a trusted test Ed25519 key pair. Keep the existing generic capability guard installed.
- [x] Add the initial absent-module RED test for actual persisted signed Command/outbox/binding:

```python
result = writer.dispatch_in_writer(connection, claim, step_key=STEP, generation=1,
    expected_revision=facts.scope.workflow_revision, now=value.clock())
assert result.binding.kind == "external" and result.binding.run_id is None
assert result.execution_authorized is False
assert connection.execute("SELECT state FROM workflow_steps WHERE workflow_id=?",
    (WORKFLOW,)).fetchone()[0] == "dispatching"
assert read_fixed_test_dispatch_in_writer(connection, repository=value.workflows,
    owner_id=OWNER, workspace_id=WORKSPACE, workflow_id=WORKFLOW, step_key=STEP,
    generation=1, registration=registration, command_public_key=public).binding == result.binding
```

- [x] Probe every admission insert/update plus Command insert, outbox insert and final dispatch bind with SQLite authorizer failures. Compare the complete before/after operation snapshot while keeping a caller prior write and the transaction open.
- [x] Cover disabled/default gate, foreign database/repository, missing transaction, row/text factories, namespaces, source receipt/qualification drift, revision/claim conflict, replay, signature/capability/request/expiry drift and post-command bookkeeping failures.
- [x] Cover scoped enqueue rejection for malformed v1/generic/non-callable/standalone/missing-signature/Run/grant and prior-idempotency cases. Confirm no global guard still denies unscoped fixed-test enqueue and original Node claim remains refused.

Run: `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:tests python3 -m pytest tests/test_workflow_fixed_test_dispatch_writer.py -q -p no:cacheprovider --tb=short`.

Expected initial result: collection fails because the new writer module does not exist.

### Task 2: Implement the enqueue extension and atomic participant

- [x] Extend enqueue with the optional scoped guard, validating exact typed schema-2 request/action/manual-only/null Run/null grant and caller-owned same-connection signature-required scope. Invoke scope and caller guard before idempotency lookup; reject existing commands on this first-dispatch path. Recheck the exact original envelope after preparation and before inserts. The scoped path skips only the disabled-command precheck; generic `capability_guard` and `_capability_lease_allowed` remain unchanged.
- [x] Validate writer configuration and same-database repositories; derive the public key from the trusted signing key. Reject a closed gate before SQL and guard the caller writer before creating an outer savepoint.
- [x] Call original admission with `connection=connection`; use `read_reader21_aggregate` to close the exact uncommitted intent/context/registration/budget/binding/lease snapshot. Recheck original receive signature, node credential, qualification and source identity in that same transaction before and after command preparation.
- [x] Build `DagFixedTestRequest.from_context(context)`, a `manual_only` Command with null Run/grant, and expiry exactly bounded by persisted active deadline and trusted qualification validity. Preparation injects the persisted `CapabilityExecutionContext`, recomputes arguments hash and signs the final envelope.
- [x] The scoped guard rechecks the original connection, claim/revision/admission-open fence, context/registration/qualification/binding identity and exact request/expiry. Its prepared phase verifies the exact capability payload, arguments hash and signature with the trusted public key.
- [x] Use original `commands.enqueue(..., idempotency_key=context.dispatch_token, require_signature=True, prepare=prepare, fixed_test_authority_guard=guard, connection=connection)`. CAS only the exact intent row to `bound/external/derived command ID/NULL Run`; keep the step `dispatching`.
- [x] Use original DAG `_touch`, `step.bound` event and owner queue refresh without claiming runtime. Re-read Command/outbox/binding through `read_fixed_test_dispatch_in_writer` and construct the invariant-checked frozen result before releasing the outer savepoint.
- [x] On exceptions, roll back and release only the outer savepoint; leave the caller transaction open and preserve unexpected exceptions.

### Task 3: Fresh verification and delivery evidence

- [x] Re-run final focused writer tests and reader/admission/recovery regressions after the final DTO/replay assertions.
- [x] Run original v1 command/capability/dispatch regressions without modifying execution REDs.
- [x] Run `ruff check hub/infrastructure/workflow_fixed_test_dispatch_writer.py hub/infrastructure/command_repository.py tests/test_workflow_fixed_test_dispatch_writer.py`.
- [x] Run `python3 -m py_compile` on the three Python files, UTF-8/no-BOM checks on all four owned files and scoped `git diff --check`.
- [x] Report owned paths and test evidence to the parent without committing.

## Evidence and Limits (2026-12-04)

This slice establishes database atomicity for the first fixture-authorized dispatch. The existing admission's qualification is a trusted fixture snapshot, with no persistent sandbox registration or live confinement provider. Production composition remains disconnected; queued Command and external binding are not proof of a running process or terminal result. Backup admission-history acceptance remains a separate closure.

Intermediate verification (2026-12-04): writer suite 48 passed; combined admission, reader, recovery, reader21, v1 workflow/capability, delivery and remote workflow test regression selection 405 passed; Ruff passed. Final writer rerun below includes replay, source drift, factory/namespace, result-invariant and later-bookkeeping rollback cases.

Root independent final verification (2026-12-04): writer focused **50 passed in 61.62s**; history reader focused **61 passed in 71.52s**; joint writer/history selection **111 passed in 146.61s**. The admission/recovery/reader21/delivery/v1 remote selection was **321 passed in 297.44s** and the Command/capability/delivery selection was **214 passed in 17.94s**. These selections overlap and are not additive. Ruff CLI, `py_compile`, UTF-8/no-BOM and `git diff --check` passed. `python3 -m ruff` was unavailable; the installed Ruff CLI completed successfully. No execution integration RED was altered by this slice.

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest -q -p no:cacheprovider --tb=short \
  tests/test_workflow_fixed_test_atomic_admission.py \
  tests/test_workflow_dag_fixed_test_admission.py \
  tests/test_workflow_fixed_test_admission_review.py \
  tests/test_workflow_fixed_test_dispatch_reader.py \
  tests/test_workflow_fixed_test_dispatch_recovery.py \
  tests/test_workflow_fixed_test_reader21_aggregate.py \
  tests/test_workflow_fixed_test_reader21_candidate.py \
  tests/test_workflow_fixed_test_delivery_authority.py \
  tests/test_workflow_dispatch.py tests/test_remote_workflow_test_execution.py
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest -q -p no:cacheprovider --tb=short \
  tests/test_capability_dispatch.py tests/test_platform_delivery.py \
  tests/test_platform_remote_delivery.py tests/test_platform_command_timing.py \
  tests/test_platform_command_reconciliation.py tests/test_capability_coordinator.py \
  tests/test_capability_workflow_lifecycle.py
```
