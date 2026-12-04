# Transcript storage reduction implementation plan

> **For agentic workers:** Execute this plan inline, with evidence and tests at each checkpoint.

**Goal:** Reduce duplicate Hub transcript storage and measure existing waste, and implement recent payload caching with node-backed native JSONL recovery.

**Architecture:** Keep Flask/application/repository boundaries and existing event IDs, ingestion cursors, acknowledgement and control receipts. Stop the optional encrypted duplicate at Hub composition by default, retain key-based reads of existing raw records, and enforce a database-wide quota when diagnostic raw capture is explicitly enabled. A standalone read-only SQLite report must not initialize or migrate its input database.

**Tech Stack:** Python, SQLite, Flask, pytest. No new dependencies.

## Global constraints

- No frontend product changes, provider processes, model calls or OAuth.
- UTF-8 without BOM; preserve existing native source files and checkpoints.
- No production content deletion before an exact recovery path exists.
- Only an additive, atomically validated cache-index migration at startup; no automatic VACUUM.
- A local test is not production deployment evidence.

## Evidence and decision

The December 4 read-only production check found 12,196,290,560 database bytes,
2,355,946 redacted events, 632,681 raw events, 4,335,774 ordering rows and
394,596 delivery aliases. Raw counters totalled 1,808,878,970 bytes. These are
observations at different instants, not one atomic full-database snapshot.
The old 19.31 GB / 16.86 GB-free capacity numbers no longer describe production.
The later bounded report measured 12,261,654,528 bytes, zero reusable pages,
1,826,757,819 raw payload bytes and a 401-row sample: source records were 84.6%
of sampled bytes; compact UTF-8 reduced the same decoded sample by 24.8%.
Full dbstat measured approximately 7.49 GB for redacted rows, 2.14 GB for raw
rows and 1.28 GB for the ordering table plus its indexes. These are not all
reclaimable bytes. The raw and delivery orphan checks found 667 and 2,675 rows
respectively; the exact ordering orphan count exceeded its query budget.

The native synchronizer imports all discovered history. Capture emits original
source JSON as well as normalized messages/tools, and Hub can encrypt another
copy. The raw quota is currently per session. Transcript retention waits until
the entire session has been inactive for 30 days; an active long session never
expires its older events. SQLite uses auto_vacuum=NONE.

## Task 1: Bound optional duplicate storage

Files: `hub/config.py`, `hub/web.py`, `hub/composition/sessions.py`,
`hub/infrastructure/transcript_repository.py`, `tests/test_transcript_storage_policy.py`.

- [x] Add failing tests: a default composed Hub with a key writes public events
  and cursors but no raw copy; explicit opt-in writes raw; disabling writes
  preserves old restricted reads; two sessions racing share one raw quota.
- [x] Add `session_raw_capture_enabled=False` to configuration and
  `AGENT_FLEET_SESSION_RAW_CAPTURE_ENABLED` to the existing gate resolver.
- [x] Preserve standalone repository constructor compatibility with
  `raw_capture_enabled=True`; Hub explicitly sets the configured switch.
- [x] Add `max_total_raw_bytes=128*1024*1024`; check the trigger-maintained
  `raw_bytes` totals under the existing `BEGIN IMMEDIATE` admission transaction.
  Quota exhaustion skips only raw and still acknowledges the public event.
- [x] Serialize persisted JSON as UTF-8 rather than ASCII Unicode escapes;
  public decoding, identity comparison and old rows remain compatible.
- [x] Run `python3 -m pytest -q tests/test_transcript_storage_policy.py tests/test_transcript_repository.py tests/test_transcript_retention_job.py`.

## Task 2: Reusable bounded read-only report

Files: `tools/session/transcript_storage.py`, `tests/test_transcript_storage_report.py`.

- [x] Test non-mutating reads, missing/corrupt/old databases, sample byte counts,
  bounded output and no transcript, event IDs, session IDs or paths in reports.
- [x] Report file/WAL/SHM bytes, freelist bytes, auto-vacuum mode and raw counters.
- [x] Sample up to 1000 records at distributed rowid anchors, with a byte cap;
  identify source-record overhead and UTF-8 encoding savings without returning
  any content. Label samples as samples, never extrapolate exact totals.
- [x] Avoid dbstat, whole-database integrity scans and checkpoint PRAGMAs in the
  default report; these can consume minutes of I/O on the production machine.
- [x] Run `python3 -m pytest -q tests/test_transcript_storage_report.py` and run
  the report against production using a bounded SSH process.

## Task 3: Document cache semantics and verified limits

Files: `docs/native-session-api.md`, `docs/testing/README.md`.

- [x] Document raw write opt-in and existing-row read compatibility.
- [x] Record the target recent-cache design and the exact missing node-history
  prerequisites. A retention purge cannot be presented as on-demand history.
- [x] Verify focused regressions, boundary checks, Ruff, diff and UTF-8.

## Implemented cache boundary

The follow-up retains original Hub event IDs, order cursors and sequence/ACK
records, replacing only proven recoverable payloads with private references.
The defaults are 7 days, 500 recoverable events / 8 MiB per session and 2 GiB
of recoverable payloads globally. A bounded maintenance pass converges toward
those budgets; fetched pages are pinned for 5 minutes. This is not a total
SQLite-file bound. Unsupported SQLite/desktop providers (AGY/Hermes), unmatched
legacy rows and metadata remain retained. Source bytes are never deleted.

The existing event page initiates a signed read and returns bounded 503 with
Retry-After until complete. It never returns missing text in a successful page.
Legacy JSONL rows gain locators through a bounded digest-only backfill, without
reimporting content or changing original cursors. The previous MangoDrive
archive branch remains separate; no archive module is imported here.

## Verification and delivery status

## Follow-up: preserve Hub identity while paging from native files

Execute inline. The first recoverable format is the existing JSONL capture
path (Codex, Claude Code, Pi and ZCode CLI). SQLite/desktop sources and legacy
events without a proven locator retain their existing payloads. Do not claim
those sources have been evicted or recovered through this path.

- [x] Add `fleet_core/session/native_history.py`: a strict, path-free JSONL
  locator, bounded read command, canonical payload digest and fixed errors.
- [x] Add `tools/session/native_history.py`: register an exact local source in
  the private capture record; read only the byte range named by a signed Hub
  request; validate source and projected payload digests before returning it.
  Reuse SessionBridge projection and redaction with a bounded memory sink.
- [x] Connect located JSONL rows to SessionBridge. Attach a locator only when
  a stateless re-projection produces exactly the payload being uploaded.
  Leave state-dependent or unsupported projections fully cached.
- [x] Add an atomic, validated cache-index migration in
  `hub/infrastructure/transcript_cache.py`. Eviction replaces only the payload
  of proven recoverable rows, keeping event IDs, ingestion cursors, sequence
  acknowledgements and delivery receipts. Retain recent payloads; restore
  older pages temporarily after digest verification.
- [x] Reuse the supervisor signed command queue for `read_native_history`.
  The node reads registered files without process adoption or Agent execution.
  `GET .../events` returns bounded 503 pending/unavailable errors until a
  complete page with original cursors is ready. Repeating the same page coalesces the request. A supervisor-only
  report endpoint restores matching payloads, never creates transcript events.
- [x] Test real JSONL/SQLite/Flask behavior: eviction and exact restoration,
  cursor/ack stability, concurrency, secret redaction, revoked operator,
  wrong node/command, changed/missing source, unsupported old records,
  migration rollback/corruption, and source checkpoint stability.
- [x] Run focused regressions, review the actual diff, update the API and test
  documents. Production snapshot/restore and rollout conditions remain under
  separate verification below.

- Focused storage, ingress, query, bridge, native API, retention, cursor, search
  and boundary regression: **320 passed, 12 subtests passed**.
- The initial policy regression had four expected failures. Expired-session raw
  cleanup and aggregate-accounting isolation each had a failing test before the
  corresponding fix. Atomic cleanup rollback is covered.
- Ruff E9/F63/F7/F82, compileall, Python 3.10 syntax, UTF-8 without BOM and
  `git diff --check` passed. No schema migration is introduced.
- Production inspection was read-only. No production history was deleted, no
  configuration switched, and no deployment performed. These initial results predate the node-backed follow-up below.

### Follow-up evidence (in progress)

- Initial native cache tests failed for missing reader/table. JSONL capture,
  payload replacement, restoration, old-record backfill and signed HTTP delivery
  now execute against real temporary files and SQLite.
- The 26-module regression passed **581 tests / 12 subtests**, with one native
  Windows-only packaging case skipped on macOS. Additional cache pinning and
  delivery alias regressions were added after that run and require final rerun.
- PR188's initial full CI exposed four earlier raw-default/quota/launch-policy
  failures. Raw-specific fixtures now explicitly opt in, the per-session quota
  test separately configures a larger global diagnostic budget, and the storage
  report subprocess uses the common cross-platform launch policy.
- Production preflight: 12,701,061,120 transcript bytes and 23,303,503,872 free
  bytes. The live online backup exceeded its 300-second budget and left a
  verified empty generated file. Under the existing idle/maintenance hooks,
  a consistent 12,808,028,160-byte snapshot completed in 195.47 seconds; the
  original `7d874156` service was restored and verified. Snapshot integrity,
  off-host recovery and candidate rollout remain separate pending steps.

- Final follow-up regression: **838 passed, 3 platform skips, 57 subtests**
  across 34 modules in 39.48 seconds. Covers all newly added cache tests plus
  ingestion, control, source capture, handoff, search, spool, schema and storage
  boundaries. CI includes the new node/cache module on Windows and macOS.
- Final storage/control recheck after review fixes: **282 passed / 4 subtests**
  in 21.02 seconds; Ruff and diff checks passed. Source readers close their
  SQLite index before cleanup on Windows; cache counters fail closed if damaged.
- Snapshot-only foreign-key validation with a 180-second process limit and
  128 MiB SQLite cache completed in 57.53 seconds: **1,979,828 orphan ordering
  rows and 2,675 orphan delivery aliases**. These are exact snapshot counts.
  Full integrity validation at the default SQLite cache exceeded its time
  budget and was stopped; no successful integrity/restore claim is made.
  The live database and receiver configuration have not been changed.

### Bounded orphan-index repair

The immutable snapshot is the failing evidence: 1,979,828 ordering rows and
2,675 delivery aliases have no parent event. An explicit maintenance command
now scans indexed keyset windows, requires an exact snapshot copy of every
deleted child, and rechecks the missing parent in the deletion transaction.
It preserves all bodies, native files, cache references and cursor high-water
marks. It does not migrate storage or vacuum the database. Snapshot identity,
WAL/journal rejection and resumable private progress prevent accidental reuse
of a changed/incomplete recovery source. The existing deploy lock and external
process deadline are required for production execution.

### Repair review and rollout boundary (December 5)

- Production repair completed: 1,979,828 orphan ordering rows and 2,675 orphan
  receipt rows removed; no transcript bodies deleted or cursors renumbered.
  Live FK validation returned zero errors; 462,467,072 bytes became reusable
  SQLite pages. This is not a physical file reduction or cache deployment.
- Review reproduced destructive DELETE triggers and dependent foreign keys in
  real SQLite fixtures. The maintenance tool now rejects unsupported version
  markers, child definitions, foreign keys, triggers and dependent tables.
  SQLite case-insensitive identifiers and schema changes between batches are
  covered; checks run before deletion under the same transaction lock.
- CI for `6d855e77` passed on Linux (9,844 tests), Windows (1,682 tests) and
  macOS (1,484 tests; an existing ACP timing fixture passed on rerun). Those
  results do not substitute for checks on subsequent commits.
- A separate host cleanup removed the archive staging directory during upload.
  The original standalone snapshot survived through its second hard link and
  was moved, without copying bytes, into the dedicated recovery directory.
  The partial cloud upload is not a verified backup; the sole local recovery
  snapshot must be preserved. Receiver snapshot guards remain unchanged.
- Existing successful event DTOs and request cursors are compatible. The
  frontend currently clears the older-page request on any error, so it must
  preserve and retry the same `before_cursor` page after `native_history_pending`
  before transparent old-history eviction can be enabled. No frontend product
  code was edited. PR188 remains a candidate, not a production release.
