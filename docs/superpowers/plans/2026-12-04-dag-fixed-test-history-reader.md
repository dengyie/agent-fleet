# DAG Fixed-Test History Reader Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Add a bounded, immutable, same-connection observation of all retained fixed-test generations without granting execution, release, or settlement authority.

**Architecture:** The new reader validates the caller-owned original Workflow transaction, parent/leaf schema, exact workflow definition digest and revision, then inventories every generation and every associated dispatch, budget, capability, lease, and fixed-test context row. It uses bounded `SELECT`/`PRAGMA` reads only, audits scope/orphans/cross-workflow rows, and returns deterministic facts with unknown occupancy retained. Existing reader-21 admission and backup guards remain unchanged.

**Tech Stack:** Python 3, SQLite, frozen dataclasses, existing Fleet workflow validators, pytest, Ruff.

## Global Constraints

- Create only `hub/infrastructure/workflow_fixed_test_history_reader.py`, `tests/test_workflow_fixed_test_history_reader.py`, and this plan.
- Use the caller's original transaction; never open a second connection, write, commit, rollback, install schema, release, settle, or authorize execution.
- Bound every inventory query and stored text/blob/JSON read; reject overflow, malformed values, duplicate keys, non-contiguous generations, multiple current rows, orphan rows, and cross-scope rows.
- Preserve unknown settlement/dispatch/terminal footprints as occupied and return all authority flags false.

### Task 1: Define the immutable history inventory and guarded read boundary

**Files:** Create `hub/infrastructure/workflow_fixed_test_history_reader.py`; Test `tests/test_workflow_fixed_test_history_reader.py`.

- [x] Write tests for a valid current generation, caller transaction preservation, trace restricted to `SELECT`/`PRAGMA`, and all authority flags false.
- [ ] Run the focused tests and capture the missing-module failure.
- [x] Implement `WorkflowFixedTestHistoryError`, frozen `FixedTestGenerationFact`, frozen `WorkflowFixedTestHistoryObservation`, `_Reads`, bounded query helpers, strict scope/reference/integer/blob/text decoders, parent/leaf schema guards, and a public `read_fixed_test_history(...)` function.
- [x] Run the focused tests and verify the valid inventory is deterministic and write-free.

### Task 2: Add generation, association, and adversarial history audits

**Files:** Modify only `hub/infrastructure/workflow_fixed_test_history_reader.py`; Test `tests/test_workflow_fixed_test_history_reader.py`.

- [x] Add adversarial tests for two retained generations, non-contiguous generations, duplicate current rows, cross-workflow scope, orphan footprint rows, unknown budget/dispatch state, malformed bounded payloads, and over-limit rows.
- [x] Implement exact workflow revision/definition validation, one-current-per-step and contiguous generation checks, deterministic dispatch/budget/context joins, and audits for every fixed-test footprint table.
- [x] Re-run focused tests and confirm malformed or incomplete history fails closed while unknown rows remain occupied.

### Structural closure details

The history reader closes fixed-test capability rows against the canonical workflow definition, fixed-test invariants, and parsed qualification: template/revision, role, adapter, OS, empty architecture/software constraints, source alias, private residency, resource requirements, active timeout, result bound, exact `coding.test@1` binding, and the retained capability definition digest. Binding and requirement memory/disk values must agree with the persisted qualification resource limits; the requested active timeout must fit within qualification timeout. Recomputing context and snapshot digests does not bypass these comparisons.

For each resolved generation, retained edge producer names must exactly equal the transitive ancestors in the workflow definition, with only one edge per producer and a valid retained generation. Fixed-test producer pins must agree with the resolved source reference and its edge generation. These checks establish structural history closure, not source-bundle byte verification or result authority.

Context parsing uses the history reader's guarded query facade so its identity and command-association reads consume the same `MAX_HISTORY_QUERIES` budget. That facade only permits `SELECT` and read-only `PRAGMA`; all cursors close when the observation ends.

### Task 3: Document limits and run fresh verification

**Files:** Modify only `docs/superpowers/plans/2026-12-04-dag-fixed-test-history-reader.md`.

- [x] Record the delivered API, authority boundaries, validation limits, and explicit terminal-receipt/backup limitations.
- [x] Run the focused pytest module, Ruff, `py_compile`, `git diff --check`, and UTF-8/no-BOM checks.
- [x] Record exact fresh results and leave all changes unstaged and uncommitted.

History is observation-only. Terminal receipts are not authenticated, physical stop/release is not proven, and unknown/released/settled labels do not authorize reuse. Backup admission/restore integration remains a separate follow-up; the reader does not claim backup closure.

Fresh focused verification: `python3 -m pytest -q tests/test_workflow_fixed_test_history_reader.py` — 61 passed. `ruff check hub/infrastructure/workflow_fixed_test_history_reader.py tests/test_workflow_fixed_test_history_reader.py`, `python3 -m py_compile ...`, `git diff --check`, and UTF-8 without BOM checks passed. Changes remain unstaged and uncommitted.
