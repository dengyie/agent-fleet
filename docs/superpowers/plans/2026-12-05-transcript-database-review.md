# Transcript database review implementation plan

> **For agentic workers:** Execute inline with the evidence-driven bugfix and executing-plans workflows. Preserve the existing feature worktree and review each tested change before moving on.

**Goal:** Remove repeated whole-history work from startup and retention, preserve uncertain timestamps, and bound diagnostic reads without losing event identities or creating another content store.

**Architecture:** SQLite repository initialization owns index installation and validation. A small transcript-retention module owns indexed session eligibility and bounded deletion; the existing retention coordinator commits before advancing its in-memory scan position. HTTP and application services keep existing authorization and DTOs.

**Tech Stack:** Python 3.10+, SQLite, Flask, pytest. No additional dependencies.

## Global constraints

- Work from `codex/transcript-thin-cache`; leave primary worktrees and unrelated edits untouched.
- No frontend product changes, Agent/model/OAuth calls, production database mutation, snapshot deletion or receiver-policy changes in this review.
- UTF-8 without BOM. Preserve event IDs, ingestion cursors, ACKs and native source files.
- New indexes must be installed atomically and accept previous writers; malformed or unknown declared layouts fail before dangerous writes.
- Use actual SQLite VM-step budgets and real competing connections rather than timing-only assertions.
- Existing PR188 rollout prerequisites remain unresolved; local verification is not deployment evidence.

## Task 1: Metadata-only warm initialization

**Files:** `hub/infrastructure/transcript_repository.py`, `tests/test_transcript_database_performance.py`.

**Interface:** `TranscriptRepository.init()` remains unchanged. A private initializer validates the existing `uq_redacted_stream_sequence` definition and only scans legacy rows when the index is absent.

- [x] Seed 30,000 valid events, install a 50,000-VM-step budget on a fresh connection and rerun `repo.init()`. The existing duplicate `GROUP BY` must reproduce the failure.
- [x] Use the exact persisted definition as proof that a migrated index is already installed:

  ```python
  sql = ('CREATE UNIQUE INDEX uq_redacted_stream_sequence '
         "ON redacted_events(machine_id, session_id, COALESCE(stream_id,''), sequence)")
  existing = conn.execute(
      "SELECT sql FROM sqlite_master WHERE type='index' AND name=?",
      ('uq_redacted_stream_sequence',)).fetchone()
  ```

  A matching definition skips historical duplicate grouping. A mismatched definition is rejected. Missing-index migration keeps the existing legacy-duplicate behavior inside one write transaction.
- [x] Cover legacy clean/conflicting data, wrong named index, interrupted initialization and unchanged original event/cursor rows.
- [x] Run `python3 -m pytest -q tests/test_transcript_database_performance.py tests/test_transcript_repository.py tests/test_native_delivery_receipts.py`.

## Task 2: Indexed foreign-key deletion

**Files:** `hub/infrastructure/transcript_repository.py`, `tests/test_transcript_database_performance.py`.

**Interface:** Existing delivery-receipt migration installs and validates `idx_delivery_receipts_event(session_id,event_id)`; public schema and receipt identity are unchanged.

- [x] Seed a large same-session receipt history and delete a bounded parent batch with `foreign_keys=ON` under a VM-step budget. Verify the old path exceeds the budget.
- [x] Add the index inside the existing atomic `_init_delivery_receipts` migration:

  ```sql
  CREATE INDEX idx_delivery_receipts_event
  ON delivery_receipts(session_id,event_id)
  ```

- [x] Validate its stored definition, test upgrading an existing receipt-schema version 1, rollback on installation failure and rejection of a wrong index definition.
- [x] Recheck that only matching child rows disappear and surviving event cursors/aliases are unchanged.

## Task 3: Bounded session retention with fail-closed time eligibility

**Files:** create `hub/infrastructure/transcript_retention.py`; modify `hub/infrastructure/transcript_repository.py`, `hub/infrastructure/platform_retention.py`; test in `tests/test_transcript_database_performance.py` and existing retention suites.

**Interfaces:** `initialize(conn)` installs one narrow expression index atomically. `prune_idle_sessions(conn, cutoff, tables, limit, after_session)` returns a batch containing the deletion count, next session boundary, touched sessions and whether a bounded scan can continue. It does not commit or mutate coordinator state.

- [x] Reproduce deletion of a session containing both an old valid timestamp and an invalid timestamp. Reproduce a small retention batch exceeding a VM-step budget when another session has 30,000 events.
- [x] Use a deterministic expression that excludes relative SQLite dates such as `now`:

  ```sql
  CASE WHEN upper(emitted_at) GLOB
    '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]*'
    THEN julianday(upper(emitted_at)) END
  ```

  Index `(session_id, expression)`. Use exact expression matching in eligibility queries: one indexed lookup for NULL and one for `>= cutoff`. Any unknown or recent timestamp retains the entire session. Native-cache identities retain their sessions as before.
- [x] Seek the next session with `session_id > ? ORDER BY session_id LIMIT 1`; inspect at most 64 sessions and delete at most the caller's batch limit per transaction. A partially deleted session remains the next candidate. Exhausting candidates resets the traversal boundary for a later sweep.
- [x] Delete matching raw rows and parent events in the same transaction. Receipt/cursor cascades keep their original identity semantics. Commit before advancing the coordinator's transient boundary or reporting touched sessions.
- [x] Cover concurrent new activity between batches, equal/offset/lowercase timestamps, invalid/relative timestamps, rollback, many active sessions before an expired session, native-cache protection, and old-writer compatibility. No grouped whole-history query remains in a normal retention batch.
- [x] Run `python3 -m pytest -q tests/test_transcript_database_performance.py tests/test_review_store_retention.py tests/test_data_retention_indexes.py tests/test_workflow_retention.py tests/test_transcript_storage_policy.py tests/test_native_history_cache.py`.

## Task 4: Reuse existing bounded diagnostic projections

**Files:** `hub/infrastructure/transcript_repository.py`, `hub/domain/session_ports.py`, `hub/application/session_service.py`, related repository/API/performance tests and authority docs.

- [x] Inspect existing local candidate commits `0c261c96` and `0fd6fe24`; reuse their backend-only diagnostic bounds rather than introducing another abstraction or including frontend changes.
- [x] Confirm unbounded audit/policy reads fail the existing large-history regression before applying the reviewed code.
- [x] Preserve chronological response order for the newest bounded window, enforce strict limits and expose the existing window scope in the policy DTO.
- [x] Run the repository, query API, application boundary and performance suites.

## Final verification and delivery

- [x] Record exact failures, fixed VM-step counts, index-size overhead and limits in this plan and the testing entry point.
- [x] Run related ingestion, cursor, delivery, retention, search and control regressions; run Ruff, Python 3.10 parsing, UTF-8/BOM and `git diff --check`.
- [ ] Rebase against latest public main, publish only public ancestry, update PR188 and the canonical operations note with the actual scope and rollout limits.
- [ ] Report implemented fixes separately from deferred production rollout. Do not claim a physical database-size cap or completed cloud recovery.

## Review results (2026-12-05)

Confirmed failures were reproduced before fixes: warm startup and bounded parent
or retention deletion exceeded 50,000 SQLite VM instructions; one invalid timestamp
was ignored by `MAX` and allowed a whole uncertain session to be deleted; diagnostic
readers exceeded their work budgets; unknown schema versions were overwritten.
Five invalid batch values (`0`, `-1`, `True`, `"2"`, `2.5`) either silently allowed
writes or failed after partial work. They now fail before any database job, and
positive transcript batches are capped at 1,000 parents per transaction. A real
second SQLite connection also reproduced a newer schema marker being overwritten
between initializers; compatibility is rechecked under the marker-write lock.

Local verification on the final implementation:

- Database/diagnostic/retention command in `docs/testing/README.md`: **254 passed,
  13 subtests passed** (16.39 s).
- Ingestion/history/control compatibility command below: **334 passed** (16.83 s).
- Synthetic probe: `quick_check=ok`, zero FK errors. Its 100-instruction sampling
  reports SQL VM work, not production latency or memory usage.

```sh
python3 -m pytest -q tests/test_session_ingest_api.py tests/test_transcript_cursors.py \
  tests/test_native_session_api.py tests/test_session_search.py tests/test_native_continuation.py \
  tests/test_native_transcript_detail.py tests/test_session_upload_recovery.py \
  tests/test_native_history_discovery.py tests/test_agy_native_history.py tests/test_hermes_native_history.py \
  tests/test_native_initialization_recovery.py tests/test_adoption_service.py \
  tests/test_adoption_lifecycle.py tests/test_adoption_e2e.py tests/test_exact_capture_upgrade.py \
  tests/test_session_uploader.py
```

| Synthetic case (30,020 events) | Previous VM instructions | Current VM instructions |
| --- | ---: | ---: |
| Startup duplicate scan / complete warm initialization | 630,400 | 1,600 |
| Delete 10 parents with 30,000 same-session receipts | 2,701,100 | 1,700 |
| Delete 10 expired events beside a 30,000-event active session | 331,800 | 1,600 |

New indexes occupy 1,249,280 bytes (receipt FK) and 798,720 bytes (session/time)
in this fixture: 2,048,000 bytes total. This is a deliberate space/write-cost
tradeoff to bound repeated reads and deletes, not a claim of net physical shrinkage.
The index build still scans legacy rows once and needs temporary/index space.
Missing stream indexes with legacy conflicts still require duplicate inspection.

The review changes no frontend product, deployment logic, live database, Agent
process, login state or model call. It does not perform a VACUUM, delete the sole
production recovery snapshot, complete MangoDrive backup, or satisfy receiver
snapshot admission. Only exactly recoverable sources qualify for the existing
recent-payload cache; unsupported/uncertain history remains retained. Production
restore and native-chat before-cursor retry prerequisites remain open.
