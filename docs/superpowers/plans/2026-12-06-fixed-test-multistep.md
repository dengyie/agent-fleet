# Reader24 sequential fixed-test DAG Implementation Plan

> **For agentic workers:** Use executing-plans to implement this plan task-by-task in the existing feature worktree. Parent owns commits and integration.

**Goal:** Execute sequential two-step and diamond fixed-test DAGs through the original coordinator, signed Node command, authenticated terminal receipt, publication and settlement.

**Architecture:** Extend the original reader24 path only. The existing all-generation history observation remains structural; a same-transaction helper additionally verifies every preceding occupied generation using `WorkflowFixedTestSettlement.verify_released_in_writer`. Preparation keeps the selected generation free of execution footprints and accepts an existing root only after that authenticated historical proof. Admission preserves root accounting and admits at most one unsettled generation.

**Tech Stack:** Python, SQLite, Flask, pytest, existing retained Linux fixed-test controller/provider.

## Global Constraints

- UTF-8 without BOM; branch `codex/tarobird-deep-development`; no primary-worktree edits.
- No production gate activation; no new scheduler, ledger, parallel DTO or synthetic Run.
- Reader21/23 retain single-step behavior. Unknown, incomplete, foreign or unauthenticated history remains occupied.
- Direct source fixed-test validation steps, generation one, zero-provider recipe only; code/review producers and real parallel slots remain separate work.
- macOS retained-controller ports are L2 fixtures; actual pytest and authenticated HTTP/receipt/publication/settlement must execute, but do not claim Linux confinement.

## Task 1: First reader24 admission in a multi-step graph

Files: `tests/test_workflow_dag_fixed_test_integration.py`, `tests/test_workflow_fixed_test_authenticated_node.py`, new `tests/test_workflow_fixed_test_multistep.py`, `hub/infrastructure/workflow_fixed_test_reader21.py`.

- [x] Extend `_original_slice(..., step_dependencies=None)` to construct immutable declared steps before creation, each with original preparation registration.
- [x] Forward the shape through `_authenticated_ready`; registration includes all graph step keys.
- [x] Add a positive two-step test asserting one original dispatch, successful Node poll, and first step settlement while workflow stays running. Run `python3 -m pytest tests/test_workflow_fixed_test_multistep.py -x -q`; capture the pre-change reader21 graph rejection.
- [x] In reader24 only, select the sole pending admission context, inspect all-generation structural history, verify all other occupied contexts' original settlement proof in the same transaction, then reuse `_read_admission_association` and return the original observation containing only the selected intent. Reject multiple live contexts.

## Task 2: Authenticated settled history enables the next preparation and admission

Files: `hub/infrastructure/workflow_fixed_test_history_reader.py`, `hub/domain/workflow_dag_preparation.py`, `hub/infrastructure/workflow_dag_preparation_reader.py`, `hub/infrastructure/workflow_dag_preparation_repository.py`, `hub/infrastructure/artifact_input_repository.py`, `hub/application/workflow_coordinator.py`, `hub/infrastructure/workflow_fixed_test_candidate.py`, `hub/infrastructure/workflow_fixed_test_admission.py`, `hub/infrastructure/workflow_fixed_test_dispatch_reader.py`.

- [x] Add `verify_sequential_history_in_writer(connection, repository, owner_id, workspace_id, workflow_id, expected_revision, selected=None)` returning the existing history observation. It checks reader24, all footprints, at most selected active context, and authenticated release for every other occupied generation. Root labels alone never authorize.
- [x] Add explicit structural `allow_root_budget=False` keyword to preparation validators. Original infrastructure verifies history before passing true; selected footprints always remain zero.
- [x] Permit non-first root admission only after the authenticated history guard. Preserve all maxima/counters and update settlement to reserved in the original admission transaction. No unconditional root insert or counters reset.
- [x] Allow dependencies in dispatch snapshot validation only on reader24; compare frozen ancestor edges/current generations through original readers. Keep generation-one external source restrictions.
- [x] Use a fresh retained controller/provider for the second command; run actual pytest and settle through the original coordinator. Assert two distinct dispatch tokens, complete outputs/evidence, preserved root accounting, released resources, no replay execution.

## Task 3: Diamond and rejection evidence

Files: `tests/test_workflow_fixed_test_multistep.py` and original authenticated fixture helpers.

The unique active qualification policy remains one per owner/workspace/node.
A single registration covers all declared step keys. The trusted admission
composition supplies a complete immutable tuple of `(step_key, CatalogRef)`
sandbox refs; candidate and admission compare the selected ref to the immutable
graph and write its lease in the original table. Independent sibling refs remain
distinct; physical capacity is still serialized by original authenticated
release. Readers 21/23 reject the optional mapping.

- [x] Execute root, both sibling validations, and join sequentially; siblings use distinct declared sandbox refs. Join must freeze complete transitive ancestor edges.
- [x] Add proof/root/lease/generation/edge tampering, interrupted/unknown history, credential/qualification drift and replay checks. Assertions require unchanged command/dispatch/reservation counts on rejection.
- [x] Run focused new tests, original reader21/23 admission/dispatch suites, original preparation/receive and settlement/coordinator suites; inspect `git diff --check` and compile touched Python.
- [x] Recompose the original Hub after the first step and finish the second from retained authority. Verify sandbox mapping completeness/immutability and preserve caller transaction/row factories during released-history reads.
- [ ] Parent integration review, commit and final acceptance classification remain open.


## Implementation evidence (2026-12-06)

The positive two-step test first failed with
`workflow_fixed_test_reader21_graph_unavailable`; after first-admission support,
next preparation failed with `dag_preparation_facts_invalid`. Reader24 now
consumes original authenticated settlement history before preparation and
admission. A further real-history failure (`dag_resolved_conflict`) revealed that
the preparation reader omitted ancestors' retained dispatch stages; its bounded
ancestor read now includes those stages instead of weakening row comparison.

The original app/coordinator, source exporter, artifact receive, signed command,
NodeRuntime, actual pytest subprocess, credential-bound receipt, publication and
settlement owners execute in both positive DAG tests. Each step gets a fresh
retained controller/provider. The Linux controller syscall ports remain explicit
L2 fixtures; these tests do not prove Linux confinement or production release.

- Final command: `python3 -m pytest tests/test_workflow_fixed_test_multistep.py tests/test_workflow_fixed_test_delivery_authority.py tests/test_workflow_fixed_test_delivery_barrier_owner.py tests/test_workflow_fixed_test_history_reader.py -q`:
  **101 passed in 284.05s**. Includes all 23 multistep cases, two-step and diamond,
  Hub recomposition, reader23 rejection, tampered historical proof/release/root/
  command/witness/evidence/budget, credential/qualification/registration/map drift,
  atomic rollback, exact sandbox map validation and caller factory preservation.
  Local log: `/tmp/af-multistep-delivery-final.log`.
- The new source-pin reader regression was added after that command's collection:
  `python3 -m pytest tests/test_workflow_fixed_test_delivery_authority.py -k historical_source_rows -q`:
  **2 passed in 0.34s**. It verifies pinned historical generation selection and
  caller transaction/factory preservation; it does not prove producer execution.
- The factory boundary initially failed with a tuple indexing error in the
  original delivery publication reader. `_published`, `_step_and_source` and
  `_source_rows` now use cursor-local `sqlite3.Row`, preserving the original
  connection factory. Fresh sandbox map/factory boundary: **7 passed in 19.78s**.
- Earlier 16-case multistep matrix passed in 367.56s; multistep + original
  coordinator/authenticated-Node union passed **32 cases in 326.51s** before the
  final seven map/factory additions. These are historical checkpoints.
- `python3 -m pytest tests/test_workflow_fixed_test_multistep.py tests/test_workflow_fixed_test_coordinator_authenticated.py tests/test_workflow_dag_preparation_repository.py tests/test_workflow_dag_preparation_coordinator.py -q`:
  preceding 94-case checkpoint passed; it preceded the expanded negative matrix.
- Legacy reader21/candidate/admission/dispatch/recovery/history matrix: 335 passed
  and 3 failures initially. One failure exposed an unwrapped preparation history
  exception; two exposed the pre-existing raw schema inspection's incompatibility
  with a caller dict row factory. Both issues were fixed. Fresh preparation reader
  + reader21 candidate: 92 passed in 47.92s. Fresh factory/recovery + two-step E2E:
  10 passed in 35.51s.
- Preparation contract/reader/receipt/backup/query-budget and artifact-input matrix:
  455 passed and the same one preparation exception mismatch. The fresh 92-case
  reader regression above passed after the bounded error conversion fix.
- Atomic/qualification admission + reader24 settlement + join matrix: 116 passed
  with one preparation race reporting a new error code instead of its original
  bounded error. Restored `dag_preparation_facts_invalid`; fresh original join
  suite: **17 passed in 4.68s**, `/tmp/af-join-final.log`.
- `git diff --check`, compileall and Ruff `E9,F63,F7,F82,F401` for the changed
  Python files passed. UTF-8 decoding and absence of BOM are checked before handoff.

Counts overlap and must not be summed as a deduplicated full-repository result.

## Remaining acceptance boundaries

- This slice implements sequential fixed-test validation, direct authorized
  source, generation one. Real simultaneous branch slots, code/review producers,
  generation invalidation/retry and user-facing DAG creation are separate work.
- Default production gates remain off. Real Linux resource isolation/stop proof
  is tracked by the Linux owner, not asserted by the L2 ports here.
- `platform_backup._validate_admitted_fixed_test_shape` still explicitly accepts
  only one nonterminal generation with no terminal proof. Completed multi-step
  backup/restore needs its original offline consumer extended and independently
  verified; this slice does not bypass that guard.
- Parent must integrate concurrent stopped-result changes and run the agreed
  release/backup/restore/real-node acceptance before any production claim.

## Integration handoff

No commit, push, merge or production gate change was performed by this subtask.
Parent owns integration on `codex/tarobird-deep-development` after `06924dc2`.

Production files: `hub/application/workflow_coordinator.py`,
`hub/domain/workflow_dag_preparation.py`, and these `hub/infrastructure/` modules:
`artifact_input_repository.py`, `workflow_dag_preparation_reader.py`,
`workflow_dag_preparation_repository.py`, `workflow_fixed_test_admission.py`,
`workflow_fixed_test_candidate.py`, `workflow_fixed_test_dispatch_reader.py`,
`workflow_fixed_test_history_reader.py`, `workflow_fixed_test_reader21.py`,
`workflow_fixed_test_delivery.py`. The last module is a coordinated narrow
row-reader repair; AF-3 owns the other terminal/stopped/settlement changes.

Tests: `test_workflow_dag_fixed_test_integration.py`,
`test_workflow_fixed_test_authenticated_node.py`, new
`test_workflow_fixed_test_multistep.py`, and two additional historical-source
factory cases in `test_workflow_fixed_test_delivery_authority.py`.
Documentation: this plan, one navigation link in the workbench README, and a
bounded DAG progress update in the existing Obsidian project-design note.

Navigation: [Agent workbench development](../../development/agent-workbench/README.md),
[original fixed-test execution plan](2026-12-03-dag-fixed-test-execution.md).
