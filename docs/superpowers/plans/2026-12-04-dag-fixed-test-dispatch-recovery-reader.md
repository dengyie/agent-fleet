# Schema-2 DAG Fixed-Test Dispatch Recovery Reader Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Add a default-off, read-only observer that recovers an already-created schema-2 fixed-test Command from the original Workflow writer transaction without enqueueing, opening another connection, or allowing replay.

**Architecture:** The reader receives a caller-owned `BEGIN IMMEDIATE` connection and validates the reader-21 parent/leaf schema, one exact admitted context, registration, dispatch row, derived `remote_test_command_id`, signed schema-2 command, capability envelope, and `command_queued` outbox record in that same snapshot. A missing command returns an immutable unknown/unavailable observation with `create_allowed=False` and `occupancy_retained=True`; a matching command returns an external `ExecutionBinding` with `run_id=None`. It never changes existing v1 dispatch methods, gates, Node execution, settlement or control.

**Tech Stack:** Python 3.10+, SQLite caller-owned transactions, existing Fleet command/contract codecs, pytest, Ruff.

## Global Constraints

- Only create `hub/infrastructure/workflow_fixed_test_dispatch_reader.py`, `tests/test_workflow_fixed_test_dispatch_reader.py`, and this plan document.
- Do not modify `WorkflowDispatchService`, `WorkflowRepository`, Node consumers, command enqueue code, settlement/control readers, or any gate.
- All SQL issued by the reader is `SELECT` or non-mutating `PRAGMA`; the caller owns transaction, connection factory, row factory and commit/rollback.
- The original `dispatch_token` remains the Command idempotency identity; never derive or replace it with a new command ID.
- Missing, malformed, nonterminal or uncertain execution remains unknown and occupied; no automatic pytest rerun, Run, usage event, release, stop or settlement is inferred.
- All files use UTF-8 without BOM; do not commit or stage.

## Files

- Create: `hub/infrastructure/workflow_fixed_test_dispatch_reader.py` — bounded same-writer lookup DTO, schema/context/registration/dispatch/Command/outbox validation, and immutable miss/match observations.
- Create: `tests/test_workflow_fixed_test_dispatch_reader.py` — failure-first and focused green coverage using the existing original admission fixture; verifies no writes and no second connection.
- Create: `docs/superpowers/plans/2026-12-04-dag-fixed-test-dispatch-recovery-reader.md` — design, evidence, limitations and handoff record.

### Task 1: Freeze the read-only contract and write RED tests

**Interfaces:** Tests import `WorkflowFixedTestDispatchReaderError`, `WorkflowFixedTestDispatchObservation`, and `read_fixed_test_dispatch_in_writer(connection, *, repository, owner_id, workspace_id, workflow_id, step_key, generation, registration, command_public_key)`.

- [x] Add fixture helpers using the original migration, admission, signed `CommandRepository.enqueue`, and outbox APIs; bind only the reader seam and keep production gates off.
- [x] Add tests for a valid existing command, missing command, wrong scope/token/hash/context/registration, malformed signature, non-null `run_id`/`grant_id`, malformed command args/capability, malformed or missing outbox, and every known Command status.
- [x] Add a trace/`total_changes` test proving the reader keeps the caller transaction and factory/row factory untouched and emits only `SELECT`/`PRAGMA`.
- [x] Failure-first collection run before implementation: `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_workflow_fixed_test_dispatch_reader.py -q -p no:cacheprovider --tb=short` exited 2 with one `ModuleNotFoundError` collection error for the absent reader module.

### Task 2: Implement bounded same-writer lookup

**Interfaces:** `read_fixed_test_dispatch_in_writer(...) -> WorkflowFixedTestDispatchObservation` returns an immutable observation. Matching existing Commands expose `binding=ExecutionBinding(..., "external", command_id, None)`, `create_allowed=False`, and `occupancy_retained=True`. Missing Commands expose `binding=None`, `lookup_state="unknown"`, `reason_code="workflow_fixed_test_command_unavailable"`, `create_allowed=False`, and `occupancy_retained=True`.

- [x] Guard the supplied connection as the repository’s active writer (`in_transaction`, exact main path, foreign keys on, query-only off, no attached databases) without changing its row factory.
- [x] Require parent reader version 21 and reuse `read_contexts_in_writer` for one exact owner/workflow/step/generation context; reparse and compare registration, definition, step contract, resolved snapshot, dispatch and persisted capability binding identities.
- [x] Read the exact dispatch row through bounded projections. Missing Command is unknown and occupied; an existing Command requires `bound` + external binding with the derived command ID and null Run binding.
- [x] Read the derived Command with bounded projections, exact schema-2 request and capability envelope, idempotency token, args hash, signature and finite expiry.
- [x] Read exactly one `command_queued` outbox row with canonical payload and `pending|leased|sent` state. No repository getter, enqueue or second connection is used.
- [x] Map all known Command states to immutable observations; no state authorizes execution, release, settlement or replay.
- [x] Normalize storage/codec/contract failures to bounded `WorkflowFixedTestDispatchReaderError` codes without logging payloads or signatures.

### Task 3: Run GREEN verification and document evidence

- [x] Focused GREEN: `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_workflow_fixed_test_dispatch_reader.py -q -p no:cacheprovider --tb=short` → **69 passed in 85.99s** after tightening registration pins.
- [x] Existing fixed-test regression command ran 221 tests: **220 passed, 1 intentional existing Node execution RED** (`test_admitted_dag_command_first_claim_reaches_fixed_test_runner`, `dag_fixed_test_execution_unavailable`). Re-running the same suite with `-k 'not test_admitted_dag_command_first_claim_reaches_fixed_test_runner'` produced **220 passed, 1 deselected in 103.64s**. The reader slice does not enable the Node provider or alter that gate; all schema, reader-21 aggregate, receipt, execution-reader, dispatch and delivery cases passed.
- [x] Fresh `ruff check hub/infrastructure/workflow_fixed_test_dispatch_reader.py tests/test_workflow_fixed_test_dispatch_reader.py`, `python3 -m py_compile ...`, and `git diff --check` passed.
- [x] UTF-8/no-BOM checks passed for the three owned files. No Command is enqueued by the reader, no second connection is opened, caller transaction/factory ownership remains intact, and no production execution/settlement/control gate is enabled.

### Handoff evidence (2026-12-04)

The public API is `read_fixed_test_dispatch_in_writer(connection, *, repository, owner_id,
workspace_id, workflow_id, step_key, generation, registration, command_public_key)` and
returns frozen `WorkflowFixedTestDispatchObservation`. A matching bound Command returns an
`ExecutionBinding` with `kind="external"`, the derived `remote_test_command_id`, and
`run_id=None`. A missing Command with no outbox returns `lookup_state="unknown"`,
`reason_code="workflow_fixed_test_command_unavailable"`, `create_allowed=False`, and
`occupancy_retained=True`. Existing outbox, malformed identities, malformed signatures,
capabilities, statuses, or snapshots fail closed.
