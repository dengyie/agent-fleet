# Performance, Memory, and Architecture Optimization Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Reduce avoidable SQLite work, bound event/transcript memory and local spool growth, and clarify read/write lifecycle boundaries without changing public session, AGY ACP, operator authorization, or deployment contracts.

**Architecture:** Preserve the existing `hub -> application/domain/repository` direction and Flask API. Add bounded read/query primitives at repository boundaries, keep mutations and projections in application services, and enforce resource budgets in the node capture/transport layers. Every optimization is incremental, uses existing DTOs and cursor identities, and remains reversible through additive indexes/configuration and normal release rollback.

**Tech Stack:** Python 3.10+, Flask, SQLite WAL, pytest, ruff, existing encrypted spool/ACP transport, GitHub CI and automated deployment.

## Global Constraints

- Do not modify `frontend/` product code, invoke real Agent CLIs, OAuth, or external models.
- Preserve AGY official ACP, personal-account authorization, account binding, signed supervisor outbox, and node outbound poll behavior.
- Do not add a generic message broker, compatibility layer, or unrelated refactor.
- Database changes require atomic migration, old-database compatibility tests, `quick_check`, `foreign_key_check`, and rollback notes.
- All source and docs remain UTF-8 without BOM; primary worktree remains protected.
- Public DTOs, cursor contracts, error format, and existing API status semantics remain compatible.

### Task 1: Capture reproducible performance baseline

**Files:**
- Create: `docs/superpowers/evidence/2026-12-01-performance-baseline.md`
- Modify: `docs/testing/README.md`
- Test: existing suites selected by the baseline document

**Interfaces:**
- Consumes: current `pytest`, `ruff`, SQLite repositories, and bounded session fixtures.
- Produces: repeatable commands and recorded wall time, slow tests, query plans, RSS sample, and known limits.

- [x] Run `ruff check --select E9,F63,F7,F82,F401 hub tools connectors fleet_core` and record the result; baseline and final runs passed.
- [x] Run focused session/spool/ACP/provider regression suites with `--durations=20`; baseline was 153 passed/3 subtests in 11.29s and final focused set was 344 passed/10 subtests in 20.08s.
- [x] Run the full `pytest tests -q --durations=20` baseline; 9352 passed, 267 skipped, 208 subtests, 2 warnings, 11 environment-dependent failures in 1739.05s.
- [x] Capture SQLite query plans for session directory and event cursor pages; event pages use `idx_redacted_ingestion`, and filtered directory pages now avoid a temp B-tree.
- [x] Run a temporary 10,000-event fixture and record RSS/page evidence in the baseline file.
- [x] Add baseline commands and testing entry point to `docs/testing/README.md`.

### Task 2: SQLite query and pagination optimization

**Files:**
- Modify: `hub/infrastructure/session_repository.py`
- Modify: `hub/infrastructure/transcript_repository.py`
- Modify: `hub/infrastructure/sqlite.py` or the existing schema initializer used by these repositories
- Modify: `tests/test_session_repository.py`
- Modify: `tests/test_transcript_cursors.py`
- Create: `tests/test_performance_bounds.py`

**Interfaces:**
- Consumes: existing session directory cursors and Hub ingestion cursors.
- Produces: additive indexes and bounded SQL reads whose query plans use indexes for filter/order predicates.

- [x] Add query-plan regression coverage for filtered directory pages; existing cursor tests cover forward/backward event behavior and the baseline confirms the ingestion index is used.
- [x] Add additive session directory/list indexes in the existing atomic initialization transaction.
- [x] Confirm session/event page methods use bounded SQL `LIMIT` before projection; attempt lookup chunks parameters and rejects more than 5,000 IDs.
- [x] Add migration test assertions for `quick_check`, `foreign_key_check`, and atomic rollback of added indexes.
- [x] Run session repository, transcript repository, pagination, migration, and query-plan suites successfully.

### Task 3: Bounded event/transcript projection memory

**Files:**
- Modify: `hub/application/session_service.py`
- Modify: `hub/infrastructure/transcript_repository.py`
- Modify: `tools/session/bridge.py`
- Modify: `tools/session/runner_capture.py`
- Create: `tests/test_performance_bounds.py`

**Interfaces:**
- Consumes: existing event batches, cursor APIs, encrypted spool, and public DTO projections.
- Produces: byte/event budgets enforced at each boundary, chunked projection, and no whole-history retention in a live capture.

- [x] Add a permanent 10,000-event SQLite page heap-budget test and a reproducible 100,000-session query/heap probe; both passed.
- [x] Change source-record chunk generation to stream one 4 KiB chunk at a time while preserving order and completion markers.
- [x] Re-run existing structured/exact quota rejection and best-effort capture-gap tests in spool/transcript suites; admission still scans real disk usage.
- [x] Verify six real stdio peer lifecycles / 120 requests with empty pending/outgoing queues and reaped owned threads/processes. Use deterministic resource checks and traced heap bounds instead of a flaky cross-platform RSS threshold; the host-local RSS probe remains separate.
- [x] Run session, spool, bridge, ACP, and page-memory probe verification.

### Task 4: Supervisor, outbox, and spool lifecycle controls

**Files:**
- Modify: `hub/infrastructure/supervisor_command_repository.py`
- Modify: `hub/infrastructure/command_repository.py`
- Modify: `tools/session/spool.py`
- Modify: `tools/supervisor/supervisor.py`
- Modify: `docs/native-provider-runtime.md`
- Create: `tests/test_retention_lifecycle.py`

**Interfaces:**
- Consumes: signed command/receipt states and existing ACK checkpoints.
- Produces: bounded cleanup policies with explicit retention windows, no deletion of pending or unacknowledged data, and restart-safe cleanup.

- [x] Review existing ACK/expiry/retention contracts: `test_review_node_runner_capture`, `test_review_runner_control`, `test_review_store_retention`, `test_session_upload_recovery` already cover pending/terminal/expired/restart states; rerun these rather than introduce another cleanup policy.
- [x] Reproduce and fix uploader/native-archive cursor reads triggering full quota scans; expose cheap cursor properties and retain actual disk scans for admission.
- [x] Reproduce and fix inactive quota-lock registry retention and stale sealed-segment cache entries; verify waiting threads still share a live lock.
- [x] Preserve lost-response recovery, ACK fsync and finite upload snapshots; existing closed-capture expiry remains unchanged. No command/idempotency rows receive a new deletion policy.
- [x] Document cursor ownership, cache eviction, existing retention, and rollback behavior; run lifecycle/recovery suites.

### Task 5: Application read/write boundary cleanup

**Files:**
- Modify: `hub/application/session_service.py`
- Modify: `hub/application/task_service.py`
- Modify: `hub/infrastructure/session_search_repository.py`
- Create: `tests/test_application_boundaries.py`

**Interfaces:**
- Consumes: repository query objects and existing public DTO helpers.
- Produces: one bounded authorization/query/projection path per request, without duplicate JSON encode/decode or N+1 capability reads.

- [x] Add list/page capability-call-count tests: one bounded batch query and no per-row query. Review TaskService targets: it already composes bounded existing repositories; no duplicate implementation.
- [x] Review existing `_live_session`/`project_session_access` abstraction and retain it; isolate SQL read-projection schema work in `session_query_schema.py`, owned by the repository transaction.
- [x] Preserve route authorization before service reads and DTO allowlists; reproduce and fix capability-store exceptions escaping detail as raw errors. The policy latest-window implementation is retained separately pending production full-snapshot capacity; this release preserves the existing response.
- [x] Run application/API regression suites, including the new `test_application_boundaries.py`.

### Task 6: Cross-platform node process and provider memory review

**Files:**
- Modify only if a measured defect exists: `tools/providers/acp_transport.py`, `tools/providers/agy_worker.py`, `tools/interactive/windows_terminal.py`, `tools/session/native_jsonl.py`
- Modify corresponding existing platform tests.
- Create: `tests/test_node_resource_bounds.py` only for a reproduced defect.

**Interfaces:**
- Consumes: bounded process/ACP/session contracts.
- Produces: verified thread/process/queue cleanup on macOS and Windows without changing AGY login or ACP semantics.

- [x] Inspect existing bounded transport/launch/terminal implementations and verify pending/outgoing queues plus worker-thread/process reap under repeated fixture turns; no provider process change was justified.
- [x] Fix only reproduced spool registry/cache and diagnostic-read overhead; preserve process signals, ConPTY, AGY official ACP and native login contracts.
- [x] Run cross-platform fixture suites locally on macOS and include the new resource/application suites in Windows/macOS CI. Linux and native Windows release verification remain required below.

### Task 7: Architecture and test documentation

**Files:**
- Modify: `docs/native-provider-runtime.md`
- Modify: `docs/testing/README.md`
- Create: `docs/architecture/performance-and-memory-boundaries.md`

**Interfaces:**
- Consumes: implemented repository, capture, cleanup, and node lifecycle contracts.
- Produces: canonical ownership/budget diagram, operational thresholds, and test entry points.

- [x] Document authorization, query, projection, capture, spool, and cleanup ownership.
- [x] Document released read limits, cursor identity, index migration checks, failure boundaries, and the deferred audit/policy scope.
- [x] Add focused/full/platform CI command entry points.

### Task 8: Final verification, rebase, merge, and production deployment

**Files:**
- Modify: release evidence and deployment records only through existing automation.

**Interfaces:**
- Consumes: all tested commits and current `origin/main`.
- Produces: rebased branch, GitHub main commit, CI receipts, production deployment receipt, rollback anchor, and post-deploy read-only checks.

- [x] Run diff/BOM/ruff/focused suite/query/RSS checks; full local pytest baseline has 11 known environment-dependent failures recorded above.
- [x] Rebase onto latest `origin/main` before push and rerun impacted focused tests.
- [ ] Push final changes to PR #170 after rebasing current main; wait for exact-SHA Linux, Windows and macOS gates before merge.
- [ ] Verify CI, deployment receipt, service health, schema checks, and client version without real Agent/OAuth/model calls.
- [ ] Record unresolved boundaries and rollback anchor in the final report.

## Final scope adjustment

Production preflight on 2026-12-02 confirms about 5.6 GiB free, insufficient
for the required full transcript deployment snapshot. Audit/policy repository
read bounds, their protocol/DTO documentation and tests are retained in a
separate PR. The independent directory/capture changes preserve the running production
bytes for every file in `TRANSCRIPT_STORAGE_FILES`; this includes adopting
the already-deployed 320 MiB raw quota line found during the read-only drift
check. The new boundary regression rejects over-budget events without writes.
Release checks must verify this byte identity.
The snapshot requirement and deployment implementation remain unchanged.
