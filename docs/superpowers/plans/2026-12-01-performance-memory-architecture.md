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
- [x] Merge performance PR #170 (`6e061aa`) and release-gate reconciliation
  PR #177 (`51bbda5`). PR #177's exact-head Linux, Windows and macOS checks
  passed.
- [x] Verify main CI `46790144658`: Linux, Windows, macOS, package and deploy
  jobs all succeeded. The production receipt is `deployed/succeeded` for
  `51bbda55d930e5f8e37be4ea2d076f197d081519`; 1,460 backend files and 117
  public frontend resources matched same-run artifacts. All six production
  SQLite databases passed `quick_check` and `foreign_key_check`; health was 200,
  anonymous operator access 401, and unsigned supervisor poll 403. The rollback
  anchor is `/var/lib/agent-fleet-deploy/46790144658-nkfu160g`.
- [x] Verify both personal nodes on signed client `51bbda55d930-s51`, sequence
  51: 228 files matched the signed closure, runner and control-client remained
  alive, s50 was retained as previous release, settings and credential hashes
  matched the immediate pre-update baseline, and installed ACP fixture checks
  passed without real Agent, OAuth, or model calls.
- [x] Record the remaining full-transcript-snapshot capacity boundary and
  rollback anchor in the release evidence. Audit/policy read optimization stays
  deferred; the deployed retention changes leave redacted events and cursors
  unchanged.

## Final scope adjustment

The initial production preflight on 2026-12-02 found about 5.6 GiB free, insufficient
for the required full transcript deployment snapshot. Audit/policy repository
read bounds, their protocol/DTO documentation and tests are retained in a
separate PR. The independent directory/capture changes preserve the running production
bytes for every file in `TRANSCRIPT_STORAGE_FILES`; PR #177 reconciles the
already-deployed 320 MiB raw quota, raw-only overflow ACK and pressure retention
found during the read-only drift check. A raw-budget overflow still commits the
validated redacted event and preserves contiguous acknowledgement; it omits only
the optional encrypted raw copy.
Release checks must verify this byte identity.
The snapshot requirement and deployment implementation remain unchanged.

## Transcript retention acceptance follow-up (2026-12-02)

This follow-up changes tests and documentation only. The merged release-gate
change in PR #177 reconciles the complete running transcript storage bytes, including
raw-only overflow ACK and pressure retention. It does not provision a full
transcript snapshot or release the deferred audit/policy read changes.

**Files:** `tests/test_transcript_retention_job.py`, `docs/native-session-api.md`,
`docs/testing/README.md`, and this plan.

**Interfaces:** Exercise `start_background_jobs` through its existing injected
transcript repository, `TranscriptRepository.ingest`, `purge_expired_raw`, and
the SQLite raw-byte counters. Keep the actual purge transaction, encrypted and
redacted records, audit rows, and integrity checks real; inject storage telemetry
to select the already-running retention policy.

- [x] Seed encrypted SQLite events with raw ages of 1, 3, and 20 days; verify
  normal telemetry deletes only the 20-day raw row, and pressure telemetry
  deletes the 3-day and 20-day raw rows without changing redacted identities.
- [x] Verify filesystem pressure and reusable-page pressure separately, raw-byte
  accounting after deletion, one content-free aggregate audit, and a configured
  retention shorter than two days without extending its expiry.
- [x] Verify unavailable telemetry retains the normal expiry horizon.
- [x] Document durable redacted ACK versus optional raw storage, existing pressure
  thresholds and retention, and the focused test command in the authoritative
  session API and test index.
- [x] Run `python3 -m pytest tests/test_transcript_retention_job.py
  tests/test_transcript_repository.py tests/test_session_ingest_api.py
  tests/test_performance_bounds.py -q`; result: 104 passed, 4 subtests in 12.13s.
  Diff, UTF-8 without BOM, and focused test lint checks passed.
- [x] Apply only this follow-up onto the latest main (`51bbda5`) before
  publishing; no release-gate implementation commits are replayed.

## Deferred diagnostic window completion (PR #175, 2026-12-02)

**Goal:** Finish the previously staged read bounds as a minimal candidate based
on current main, retaining the full-snapshot release prerequisite.

**Files:** `hub/infrastructure/transcript_repository.py` owns bounded SQL reads;
`hub/domain/session_ports.py` declares the optional repository limit;
`hub/application/session_service.py` publishes the window metadata.
`tests/test_transcript_repository.py`, `tests/test_application_boundaries.py`,
`tests/test_session_query_api.py`, and `tests/test_performance_bounds.py` cover
the implementation and public contract. `docs/native-session-api.md` and
`docs/testing/README.md` document the behavior and test entry points.

**Interfaces:** `read_audit(*, limit=1000)` and
`read_policy_signals(session_id, *, limit=1000)` accept strict integers 1–1000.
They select the newest limited rows in SQL and return the selected window in
ascending audit ID or `(emitted_at, insertion order)` respectively. Public
policy responses preserve `signals` and add `scope="latest", limit=1000`.
There are no schema, retention, ordinary-message, native-control, frontend,
AGY login, or deployment implementation changes.

- [x] Reconcile PR ancestry against main `b532003`: the sole unique change was
  `f721bc4`; replay only that commit, preserving all later main fixes.
- [x] Prove three regressions against main's reader: no keyword limit, 1,005
  audit rows rather than 1,000, and 1,010 policy rows rather than 1,000. Restore
  the candidate and rerun successfully.
- [x] Assert latest windows using real 30,000-row SQLite histories under a
  50,000 VM-instruction budget; confirm reads preserve all stored rows,
  `quick_check=ok`, and no foreign-key failures. Reject invalid limits before
  any connection; lock the public response metadata through Flask.
- [ ] Pass exact-head Linux, Windows, and macOS CI after updating draft #175
  to current main and confirming its diff excludes the already-merged work.
- [ ] Prove that existing storage can hold the complete transcript snapshot,
  isolated restore drill, WAL growth, and the existing rollback set. The user
  rejected additional disks and cloud cost; cold archives use existing
  MangoDrive. Do not delete business data or retained rollbacks.
- [ ] Create a complete consistent SQLite backup, verify integrity/FKs/hash,
  restore into an isolated location, and confirm old/current readers can read
  that copy without changing online data. Record timing against receiver's
  existing 600-second transaction budget before permitting deployment.
- [ ] Move transcript from the host receiver's compatibility list to its full
  snapshot list using the existing SOP; preserve and verify the installed
  receiver source. Merge only after snapshot and recovery gates are satisfied,
  then follow the existing main CI/package/deploy path and read-only acceptance.

The production read-only preflight at `2026-12-02T12:11:52Z` found one 60-GiB
root volume, filesystem available bytes `14564528128`, and transcript file bytes
`19314077696`. SQLite reports 4,715,351 pages of 4,096 bytes, including 312,191
reusable pages; free pages are already part of the database and are not space
for a separate backup. The receiver's full-snapshot list has seven databases;
transcript remains its sole compatibility database. There is no pending
deployment and last success remains `b532003` / run `46867327579`.

The earlier paid 80-GB Lightsail disk proposal is superseded by the user's
existing-storage constraint. No new resource or cloud cost is authorized.
Maintenance archived 32 immutable items to existing MangoDrive with complete
remote readback and retained the current and two prior rollback anchors locally.
At its acceptance point, available space was 21,127,561,216 bytes. A subsequent
normal release consumed part of that headroom; the fresh 2026-12-03 preflight
found 20,001,746,944 available bytes and the same 19,314,077,696-byte transcript.
These measurements do not establish room for the transcript snapshot, the
seven other snapshots, an isolated restore, and growth. Cloud archives are cold
recovery objects, not live SQLite destinations. Keep the unchanged receiver's
600-second transaction budget and full-snapshot requirement for this candidate.

## Diagnostic candidate verification refresh (2026-12-03)

- Rebase the candidate onto main `83e2c02`; preserve the existing three-file
  application/domain/repository implementation and all newer main changes.
- The previous automatic PR run `46887376205` had one browser history-recovery
  failure; separate exact-head dispatch `46887419988` passed. Keep both outcomes
  in the evidence. The recovery fixture must observe the actual failed and
  recovered `before_cursor` responses before comparing their cursors; an error
  notice from a concurrent live read is not that historical response boundary.
- Re-run diagnostic SQL budgets, strict limits, public DTOs, authentication,
  database failures, and adjacent session/control/retention tests. No frontend
  product, schema, deletion, Agent/OAuth/model, or receiver change is included.
- Keep PR175 draft until fresh CI and the full production capacity/recovery
  prerequisites pass. Rebase again if main advances before any eventual merge.
