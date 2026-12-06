# DAG Control Input Rebinding Implementation Plan

> **For agentic workers:** Use this plan as the implementation contract for the bounded D2e repair. Root owns review and integration; do not stage or commit this task.

**Goal:** Allow schema-2 DAG generation control to persist an explicitly authorized input-reference rebind without the original event and history readers rejecting that canonical contract snapshot.

**Architecture:** Preserve the immutable workflow definition as the declaration and validate each retained step contract by parsing its canonical bytes and applying the existing `rebind_contract` rules. Require the rebinding result to reproduce the exact stored bytes. Keep the existing per-generation `input:*` artifact rows, workspace checks, control transaction, schema-1 behavior, and all workflow/backup integrity checks intact.

**Tech Stack:** Python 3.10+, SQLite, original Workflow repositories and event inbox, pytest, Ruff.

## Global Constraints

- Work only in the existing isolated branch `codex/tarobird-deep-development`.
- Owned implementation files: `hub/infrastructure/workflow_dag_repository.py`, `tests/test_workflow_dag_control.py`, and this plan.
- Do not change domain validators, backup, GC, transfer, schema, or other shared files without Root approval.
- Preserve byte-exact canonical contract snapshots and existing `rebind_contract` constraints: same input keys and reference types, unchanged prior-output identities, and unchanged code repository identity.
- Preserve all historical `input:*` references; never drop contract-closure checks.
- Do not stage or commit. Root reviews and integrates.

---

## Context and evidence

The observed symptom is that an authorized `invalidate` request with `input_refs` reaches the generation writer, creates the replacement row and input artifact pins, then raises `workflow_dag_step_closure` while writing the generation event. The transaction rolls back.

The reader currently requires every `workflow_steps.contract_snapshot` to equal the immutable definition template bytes. The D2e writer stores a canonical `rebind_contract(template, authorized_inputs)` snapshot for the new generation. The event writer re-reads the current DAG using `WorkflowDagRepository._current_steps`, which calls the stricter check and rejects the authorized row. The backup and full history inspectors share this same validator, so the reader fix must continue to enforce exact canonical serialization and template-preserving rebinding for current and historical rows.

Initial deterministic probe before the regression test was committed to the test module:

```text
WorkflowControlRepository.control(... action='invalidate', input_refs=<authorized CodeRevisionReference>)
  -> workflow_dag_step_closure
```

The original probe also revealed that the regression should build on `make_original_slice(..., family='direct_code')`, use a real artifact published in the same owner/workspace, call `WorkflowArtifactInputAuthorizer._authorize`, and then issue the control request against the pending root.

## File ownership and interfaces

| File | Responsibility in this repair |
|---|---|
| `tests/test_workflow_dag_control.py` | Reproduce authorized direct-code input rebind through the original schema-2 writer; assert exact replacement contract, input pin, history, and rollback/invalid-contract boundaries. |
| `hub/infrastructure/workflow_dag_repository.py` | Validate each canonical retained contract as the exact output of `rebind_contract` from its definition template; retain generation, key, position, kind, and current-step closure checks. |
| `docs/superpowers/plans/2026-12-03-dag-control-input-rebinding.md` | Record the RED/GREEN implementation and verification evidence for Root review. |

No domain-validator change is planned. `hub/domain/workflow_dag_execution_facts.py` already demonstrates the required canonical rebind comparison, while this fix addresses the shared structural reader used by history pages, inbox writes, and backup.

## Task 1: Lock the real authorized RED case

**Files:** `tests/test_workflow_dag_control.py`

- [x] Construct the original direct-code fixture and publish a second source bundle under the fixture owner/workspace.
- [x] Form a `CodeRevisionReference` for the same repository with a different head commit and exact new bundle triple.
- [x] Obtain `AuthorizedInputRevision` through the original `WorkflowArtifactInputAuthorizer._authorize` path, then submit a pending root `invalidate` with those authorized inputs.
- [x] Assert the control operation succeeds with `root` generation 2, preserves generation 1 as historical, writes exact canonical rebound contract bytes to generation 2, and writes matching `input:source` artifact triple.
- [x] Run only this regression test and capture the expected pre-fix `workflow_dag_step_closure` failure before implementation.

Exact fixture imports should reuse the existing integration fixture, not hand-assemble a parallel schema:

```python
from tests.test_workflow_dag_preparation_integration import make_original_slice
from hub.infrastructure.workflow_inputs import WorkflowArtifactInputAuthorizer
```

## Task 2: Apply the narrow structural reader fix

**Files:** `hub/infrastructure/workflow_dag_repository.py`

- [x] Import the existing `parse_contract` and `rebind_contract` helpers from `fleet_core.workflow.contract`.
- [x] In `WorkflowDagRepository._validate_steps`, retain the existing definition membership, generation type/range, position, kind, and stored-bytes type checks.
- [x] Parse each stored contract snapshot and require both canonical parser round-trip bytes and equality with `rebind_contract(expected_template.contract, parsed_contract.input_refs)`.
- [x] Translate `WorkflowValidationError`, `TypeError`, and `ValueError` into the existing bounded `WorkflowRepositoryError('workflow_dag_step_closure')` surface.
- [x] Do not accept arbitrary contract changes, extra/missing input slots, reference type changes, changed prior-output pins, or changed code repository IDs. Do not loosen current step-set closure.

The intended comparison is equivalent to:

```python
contract = parse_contract(bytes(contract_snapshot))
if contract.snapshot != bytes(contract_snapshot):
    reject()
if rebind_contract(expected_template.contract, contract.input_refs) != contract:
    reject()
```

The test must prove the exact materialized input pin remains in `workflow_artifact_refs`, while the old row and its historical refs remain untouched.

## Task 3: Verify historical, schema-1, inbox, and backup behavior

**Files:** `tests/test_workflow_dag_control.py` only for any added focused assertions.

- [x] Add or extend a history assertion proving the canonical rebind stays readable on the historical page after a later generation is created. The test creates generation 3 after the rebind in generation 2, then reads history and verifies pins for all three generations.
- [x] Add focused negative assertions: changed code repository identity is rejected by control without writes, and direct contract objective tampering is rejected by the DAG reader with `workflow_dag_step_closure`.
- [x] Run the new regression plus the complete `tests/test_workflow_dag_control.py`, the workflow DAG repository/inbox tests, and P/P1 backup preparation tests that use the shared history validator.
- [x] Confirm the schema-1 control tests and reader18/19/20 backup compatibility cases remain unchanged and green.
- [x] Run Ruff for owned Python files, `git diff --check`, and inspect the final diff. Report commands and exact counts to Root; do not commit.

## Out of scope

- Changing `workflow_dag_execution_facts.py` or any domain validator.
- Changing backup, artifact GC, transfer retention, artifact manifests, reader marker, migrations, or schema declarations.
- Enabling DAG dispatch/admission, provider/executor work, usage settlement, or production feature gates.
- Deleting or rewriting historical workflow rows or pins.

## Unprepared override reference audit

The requested GC/backup boundary was probed using a real authorized root `invalidate`, producing generation 2 with a rebound code input and `resolved_snapshot IS NULL` (not yet prepared). With the corresponding `input:source` row present, the GC reference scan found the bundle; after deleting that pin in the temporary fixture, the scan no longer found it. After also moving that fixture bundle out of the artifact inventory, backup create, inspect, and restore all accepted the database, and the restored artifact remained absent. The reproduction used only a temporary fixture and made no repository changes outside this plan.

Source basis: `browser_capture_gc.py` lists `workflow_runs.definition_snapshot` and `workflow_steps.resolved_snapshot` as JSON surfaces (lines 20–26), while `_reference_surfaces` discovers direct `artifact_id` columns such as `workflow_artifact_refs` (lines 238–263). `platform_backup.py` parses `contract_snapshot` only for schema compatibility (lines 715–717), validates references in resolved snapshots (lines 719–731), then checks present artifact-reference rows (lines 733–736). An unprepared override present only in `contract_snapshot` is therefore not a durable GC/backup reference when its `input:*` pin is missing. The corresponding hardening is outside this task's owned files and remains for Root to scope separately.

## Completion record

| Gate | Evidence |
|---|---|
| RED regression | Reproduced before the fix by the authorized direct-code control test; `_event` failed in `_validate_steps` with `workflow_dag_step_closure`. |
| Root cause | Structural history reader compared authorized rebind bytes directly to immutable template bytes |
| Minimal fix | `_validate_steps` now parses canonical bytes and accepts only `rebind_contract(template, stored.input_refs)` equality; all existing closure checks remain. |
| Fresh focused regression | The authorized rebind remains readable after generation 3 makes it historical; objective tampering and changed repository identity are rejected. |
| Control/repository/inbox/backup matrix | 421 passed across control, repository, routing, inbox, P/P1 backup, migration, and encrypted backup suites. |
| Ruff and diff check | Ruff passed for owned files; `git diff --check` passed. |
