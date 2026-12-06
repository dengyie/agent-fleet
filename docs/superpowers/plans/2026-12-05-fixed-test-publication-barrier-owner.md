# Fixed-Test Publication Barrier Owner Implementation Plan

> **For agentic workers:** Use `executing-plans` task by task. Root owns this slice, the independent review, and its verification; other workers must preserve these files.

**Goal:** Prevent a prepared fixed-test delivery from crossing the thread/process that owns its ArtifactStore snapshot barrier.

**Architecture:** The private preparation lease records the actual `threading.Thread` object and process ID while entering the barrier. Both publication and publication verification check that exact owner before querying the caller's writer. The origin context therefore cannot release the barrier concurrently with a different thread's use of the prepared facts. Existing context lifetime, HMAC, original Command/NodeJournal, generation pin, and ArtifactStore checks continue to apply.

**Tech Stack:** Python standard library, existing Workflow repository and ArtifactStore, pytest.

## Constraints and file map

- Work in the existing isolated `codex/tarobird-deep-development` branch.
- Modify only `hub/infrastructure/workflow_fixed_test_delivery.py`, a new `tests/test_workflow_fixed_test_delivery_barrier_owner.py`, and this plan.
- No gate changes, settlement, capability release, physical stop inference, new dependency, or external I/O in writer verification.
- All new text is UTF-8 without BOM.

## Task 1: Reproduce cross-thread use

- [x] Add parametrized tests that hold a real prepared publication on the origin thread and open the original Workflow writer on a worker thread. Both `publish_in_writer` and `verify_published_in_writer` must refuse with `dag_fixed_test_delivery_barrier_required` before SQL and preserve the publication snapshot.
- [x] Run `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_workflow_fixed_test_delivery_barrier_owner.py -q -p no:cacheprovider --tb=short`; record the observed RED.

## Task 2: Bind the retained lease to its owner

- [x] Record `threading.current_thread()` and `os.getpid()` on the private lease. Check exact thread object identity and process identity before any writer lookup. A copied Thread ID or fork-inherited lease does not inherit its owner's authority.
- [x] Re-run the original failing test. Add a deterministic process-identity mismatch probe without forking a live runtime fixture; this verifies the guard and is not a real process/fork acceptance test.
- [x] Run the new tests with `tests/test_workflow_fixed_test_delivery_authority.py`, `tests/test_workflow_dag_fixed_test_delivery.py`, and `tests/test_workflow_fixed_test_receipt_provenance.py`. Verify unchanged same-thread replay and savepoint rollback.

## Task 3: Review and record

- [x] Run scoped Ruff, compilation, UTF-8/no-BOM, and `git diff --check`.
- [x] Record exact fresh results and the limited guarantee here. This slice provides no Linux qualification, terminal settlement, or production release evidence.

## Root verification — 2026-12-05

The original two thread-transfer probes failed with `DID NOT RAISE` on both
publication and verification: **2 failed in 7.63s**. Root then added owner checks
before repository connection verification and before any SQL in the shared
verification path. The four-module fresh regression command from Task 2 passed:
**54 passed in 55.58s**, including the two original failures, both deterministic
process-owner mismatch probes, same-thread replay and rollback coverage.

Scoped `ruff check --select E9,F63,F7,F82,F401`, `py_compile`, UTF-8/no-BOM and
`git diff --check` passed. This proves the preparation owner boundary on the local
host; it does not claim live fork qualification, Linux sandbox qualification,
settlement, production projection or release. All execution gates remain closed.
