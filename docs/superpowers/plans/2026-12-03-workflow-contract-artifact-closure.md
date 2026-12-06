# Workflow contract artifact closure

**Goal:** Retain and validate every direct artifact and code source bundle referenced by a canonical persisted step contract, including unprepared replacement generations and historical generations whose `input:*` materialization is absent.

**Branch:** `codex/tarobird-deep-development` (existing isolated worktree).

**Owned files:** `hub/infrastructure/browser_capture_gc.py`, `hub/infrastructure/platform_backup.py`, `tests/test_workflow_contract_artifact_closure.py`, and this plan. Do not stage or commit. Do not change schema, gates, prior GC/backup tests, or other agents' files.

## Evidence and design

A real authorized D2e root invalidation produces an unprepared generation with a rebound contract and no resolved snapshot. If its input pin is absent, the GC scanner omits the contract-only reference. With the corresponding bundle moved outside the artifact root, backup create, inspect, and restore still succeed. Definition and resolved snapshots cannot substitute for this per-generation closure.

The minimum repair adds `workflow_steps.contract_snapshot` to GC JSON reference surfaces while retaining resolved snapshot scanning. Backup must parse each contract canonically, enforce its existing reader gate, and feed its direct artifact inputs and code `source_bundle` references into the existing manifest scope/hash/size closure check. Existing historical fixtures need not acquire input pins.

## Task 1: Capture RED tests

- [x] Build fixtures through `make_original_slice` and the real input authorizer/control path for generic artifacts and code bundles.
- [x] Exercise both unprepared generation 2 and generation 2 after a second invalidate makes it historical.
- [x] Remove only temporary fixture pins, retain a distinct generation-3 input when needed, and assert the production GC reference scanner still finds generation 2's contract-only artifact.
- [x] Move the temporary bundle directory outside the artifact root and require backup rejection with `workflow_artifact_missing` and no published destination.
- [x] Run the new test module before implementation: 8 failed, 4 passed in 5.60s.

## Task 2: Apply the minimum repair

- [x] Scan contract and resolved snapshots independently through the existing bounded GC reference scanner.
- [x] Stream owner/workspace/canonical contract snapshots during backup and check direct artifact/code bundle input triples.
- [x] Preserve the current compatibility gates and all existing integrity checks.

## Task 3: Verify and report

- [x] Run the new module and targeted GC/backup suites.
- [x] Verify valid contract-only artifacts still complete backup create/inspect/restore.
- [x] Cover scope/hash/size conflicts and canonical snapshot rejection without requiring missing pins to be restored.
- [x] Run Ruff on the new test; existing baseline lint findings remain in the large legacy infrastructure files, and `git diff --check` passes.
- [x] Send exact commands, counts, and residual boundaries to Root; leave changes unstaged.

## Completion record

RED: new module before implementation produced 8 failed, 4 passed in 5.60s: all four GC current/history and artifact/code cases omitted the contract-only ID; all four missing-bundle backup cases were accepted.

GREEN: new module plus existing GC/backup/preparation/control suites produced 242 passed in 57.55s. The new module has 20 passing tests. Ruff passes for the new test file; `git diff --check` passes. Comparing `ruff check --stdin-filename ... --output-format json -` for HEAD versus current source confirms no new infrastructure findings: GC remains 3/3 and backup remains 5/5.

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:tests python3 -m pytest -q -p no:cacheprovider --tb=short \
  tests/test_workflow_contract_artifact_closure.py tests/test_browser_capture_gc.py \
  tests/test_platform_backup.py tests/test_platform_backup_encrypted.py \
  tests/test_workflow_dag_preparation_backup.py tests/test_workflow_dag_control.py
ruff check tests/test_workflow_contract_artifact_closure.py
git diff --check
```
