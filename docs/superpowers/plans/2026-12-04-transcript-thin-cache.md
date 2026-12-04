# Transcript storage reduction implementation plan

> **For agentic workers:** Execute this plan inline, with evidence and tests at each checkpoint.

**Goal:** Reduce duplicate Hub transcript storage and measure existing waste, while defining the transition to a recent-context cache backed by node history.

**Architecture:** Keep Flask/application/repository boundaries and existing event IDs, ingestion cursors, acknowledgement and control receipts. Stop the optional encrypted duplicate at Hub composition by default, retain key-based reads of existing raw records, and enforce a database-wide quota when diagnostic raw capture is explicitly enabled. A standalone read-only SQLite report must not initialize or migrate its input database.

**Tech Stack:** Python, SQLite, Flask, pytest. No new dependencies.

## Global constraints

- No frontend product changes, provider processes, model calls or OAuth.
- UTF-8 without BOM; preserve existing native source files and checkpoints.
- No production content deletion before an exact recovery path exists.
- No schema migration or automatic VACUUM during application startup.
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

## Node-backed cache design (not enabled by this change)

The desired policy is a short event-age horizon plus per-session and total byte
limits, rather than whole-session inactivity. Candidate defaults for validation:
7 days, 500 recent display events / 8 MiB per session, 2 GiB total Hub payload.
These numbers are targets, not existing effective limits. Raw diagnostics are
off by default; source-only records need a much shorter optional horizon.

Before evicting original Hub display events, capture must persist stable native
source references alongside their original Hub ingestion identities. Existing
random source IDs and byte checkpoints are insufficient to recreate old Hub
cursors from a full native replay. A read-only, signed, operator-authorized page
request must resolve a fixed registered source on its owning node, redact before
upload, return a bounded page, and avoid changing capture/ack/control state.
Node offline, native source missing, unsupported provider layout and history
expiry must be distinct unavailable states; no empty-success fallback and no
automatic Agent execution. Hot and fetched pages need one identity mapping,
concurrent-request coalescing, a bounded temporary cache and resumable pagination.

Until that path is implemented and exercised on macOS and Windows, keep display
history and node files. MangoDrive remains optional backup for irreplaceable
sources; it is not a prerequisite for every cache eviction. The prior cold
archive implementation remains on its own branch / Draft PR #185.

## Verification and delivery status

- Focused storage, ingress, query, bridge, native API, retention, cursor, search
  and boundary regression: **320 passed, 12 subtests passed**.
- The initial policy regression had four expected failures. Expired-session raw
  cleanup and aggregate-accounting isolation each had a failing test before the
  corresponding fix. Atomic cleanup rollback is covered.
- Ruff E9/F63/F7/F82, compileall, Python 3.10 syntax, UTF-8 without BOM and
  `git diff --check` passed. No schema migration is introduced.
- Production inspection was read-only. No production history was deleted, no
  configuration switched, and no deployment performed. The node-backed history
  reader and bounded hot-window eviction remain unimplemented, as specified above.
