# Performance and memory boundaries

The fleet keeps the public data plane deliberately layered:

```text
Flask HTTP
    -> application service (authorization + bounded use case)
        -> repository read/write method (SQLite keyset query)
            -> durable session/event/outbox store
node capture -> encrypted spool -> bounded upload batch -> Hub repository
```

The Hub never runs a local Agent CLI. Operator authorization is checked before
an expensive DTO projection or supervisor dispatch. Repositories own SQL,
transactions, indexes, cursor validation, and migration checks; application
services own public DTOs and error mapping. The node owns process lifecycle,
ACP framing, capture, spool quota, and upload retry.

## Read budgets

- Session directory pages are keyset pages over the immutable
  `session_directory.directory_cursor`; the repository reads at most the
  requested page plus one lookahead. The directory cursor is the stable row
  identity for this catalog and is independent of timestamps. A nullable,
  trigger-maintained `sessions.directory_cursor` projection enables the
  `(machine_id, directory_cursor DESC)` index. Both dense and sparse nodes can
  seek directly without scanning unrelated machines. A historical page uses
  one effective upper bound (`before`, already validated against snapshot),
  preventing SQLite from filtering from the snapshot down to a deep page.
  The high-water lookup and page query share one SQLite read transaction, so
  concurrent directory changes cannot mix two database views within a page.
- Session list queries are bounded to 1,000 rows and use
  `idx_sessions_started` or `idx_sessions_machine_started`.
- Event tail/before/after reads are bounded to 1,000 public rows plus one
  lookahead and use the Hub ingestion cursor. Source sequence is used only for
  deep-link translation.
- Policy-signal and audit read bounds are prepared separately and are **not
  part of this release**. Their storage implementation is protected by the
  production receiver's full-transcript-snapshot requirement. This release
  preserves the current diagnostic response and transcript storage bytes.
- `LocalSpool.read_after` is bounded by event count and encoded byte budget and
  skips acknowledged encrypted frames by frame header.

## Write and retention budgets

Session ingest batches coalesce session metadata and stream cursor writes. Raw
transcript bytes are maintained by SQLite triggers and a per-session counter,
so each event does not scan the full raw table. The encrypted raw ceiling is
320 MiB per session. When that optional raw budget is exhausted, the repository
still commits the redacted event and returns `raw_quota_exceeded` with
`raw_written=false`. Only persisted redacted sequences advance the contiguous
ACK; genuine missing sequences still wait for their missing event. This
reconciles the production hotfix without growing raw storage past its cap.
The raw retention default remains 14 days. The already-running pressure valve
uses the two-day window when filesystem free space is below 4 GiB or SQLite
reusable space is below 512 MiB, and purges at most 200 batches of 1,000 raw
rows per cycle. It never deletes redacted events. This policy is reconciled
byte-for-byte from production; it is not a substitute for provisioning full
deployment snapshot capacity.

Supervisor audit rows are capped by the existing repository cap. Terminal
manifests, closed runner captures, encrypted spool segments, and raw transcript
rows are cleaned only by their existing ACK/retention policies. Pending,
unacknowledged, or in-flight records receive no new deletion policy in this
performance pass. Existing closed-capture retention expiry remains unchanged.

Cursor reads (`last_sequence`, `next_sequence`, `ack_sequence`) are cheap and
must use the same ownership/guard as writes. `status()` deliberately remains a
full diagnostic: quota admission still scans actual disk state so concurrent
sessions cannot bypass machine quota through a stale cache. Uploads and native
AGY/Hermes receipt recovery use cursor reads, not diagnostic scans. The quota
lock registry keeps weak values while each holder/waiter owns a strong lock
reference; inactive roots do not accumulate. Sealed-segment read caches are
bounded by existing segment names and evicted after ACK compaction.

Source-record chunk generation retains one 4,000-codepoint slice at a time.
Whole-record secret redaction still requires the source string, protecting
secrets crossing chunk boundaries; this is not constant-memory input parsing.
ACP retains its existing 1 MiB frame, 128 pending requests, one outgoing frame
and 16 client-request slots. Fixture peers verify repeated request cleanup and
owned process/thread reap without running a real provider.

## Migration and rollback

`session_query_schema.py` owns read-projection migration and index validation;
the repository owns its enclosing `BEGIN IMMEDIATE` transaction. Migration adds
the nullable INTEGER projection, three SQL triggers and three read indexes,
backfills once, and records `meta.session_query_schema=1`. Reinitialization
does not re-sort/backfill the whole directory. Authoritative directory rows
and public DTOs remain unchanged. Invalid column/default/index/trigger shapes,
unknown query versions and missing declared columns fail closed. Injected
migration failure rolls back the column, indexes, triggers and marker together.

The main session `SCHEMA_VERSION` remains 7: older binaries ignore the additive
column and marker, and their explicit-column directory inserts still run the
SQL triggers, maintaining the projection for a subsequent upgrade. Rollback
does not drop data or require a destructive down migration. Migration fixtures
run `PRAGMA quick_check` and `PRAGMA foreign_key_check` and test an old writer.

The bounded read limits are application-level contracts. A caller that needs a
larger history must use the existing cursor pagination rather than requesting
an unbounded list.

## Production scope and pending capacity

On 2026-12-02 the production root filesystem had about 5.6 GiB available;
the transcript database requires substantially more space for its full
deployment snapshot. The audit/policy change is retained in a separate PR
until a full snapshot and recovery plan can be exercised with enough capacity.
No production data, rollback snapshots, receiver policy, or storage dependency
checks are removed to release the independent directory/capture optimizations.

A second production read-only comparison found additional out-of-band fixes
in `transcript_repository.py` and `bootstrap.py`, beyond the original 320 MiB
quota line. This release adopts their complete live bytes, including the
redacted-event ACK behavior and bounded raw-pressure retention worker. It also
removes the application service's old special case that treated a persisted
sequence gap accompanied by raw overflow as an unstored event. Regressions
cover raw-byte caps, persisted ordered/late events, duplicate replay, pressure
retention bounds and purge failure propagation. All nine protected storage
dependencies must still match live production before the receiver accepts a
release without a full transcript snapshot. This does not release the deferred
audit/policy reads or relax receiver policy.

## Verification entry points

```sh
ruff check --select E9,F63,F7,F82,F401 hub tools connectors fleet_core
python3 -m pytest tests/test_session_repository.py tests/test_transcript_repository.py \
  tests/test_transcript_cursors.py tests/test_session_query_api.py \
  tests/test_session_ingest_api.py tests/test_data_retention_indexes.py \
  tests/test_performance_bounds.py tests/test_application_boundaries.py -q
python3 tests/performance_probe.py --sessions 100000 --events 10000
```

The full release command remains the CI command in `.github/workflows/ci.yml`.
The baseline and environment-dependent failures are recorded in
`docs/superpowers/evidence/2026-12-01-performance-baseline.md`.
