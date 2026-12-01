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
  requested page plus one lookahead. The directory cursor is the stable event
  identity for this catalog and is independent of timestamps.
- Session list queries are bounded to 1,000 rows and use
  `idx_sessions_started` or `idx_sessions_machine_started`.
- Event tail/before/after reads are bounded to 1,000 public rows plus one
  lookahead and use the Hub ingestion cursor. Source sequence is used only for
  deep-link translation.
- Policy-signal reads default to 100 and accept at most 1,000 rows. Audit reads
  default to the newest 200 and accept at most 1,000 rows. Both preserve
  chronological order inside the returned newest window.
- `LocalSpool.read_after` is bounded by event count and encoded byte budget and
  skips acknowledged encrypted frames by frame header.

## Write and retention budgets

Session ingest batches coalesce session metadata and stream cursor writes. Raw
transcript bytes are maintained by SQLite triggers and a per-session counter,
so each event does not scan the full raw table. Exact/structured quota failures
remain explicit; best-effort overflow emits a capture-gap marker.

Supervisor audit rows are capped by the existing repository cap. Terminal
manifests, closed runner captures, encrypted spool segments, and raw transcript
rows are cleaned only by their existing ACK/retention policies. Pending,
unacknowledged, or in-flight records are never deleted by a performance pass.

## Migration and rollback

The new session indexes are additive and installed in the existing atomic
session initialization transaction. They contain no derived data and do not
change `SCHEMA_VERSION`; an older binary can ignore them and a normal release
rollback leaves the data tables intact. Every migration check runs SQLite
`PRAGMA quick_check` and `PRAGMA foreign_key_check` in the test fixtures.

The bounded read limits are application-level contracts. A caller that needs a
larger history must use the existing cursor pagination rather than requesting
an unbounded list.

## Verification entry points

```sh
ruff check --select E9,F63,F7,F82,F401 hub tools connectors fleet_core
python3 -m pytest tests/test_session_repository.py tests/test_transcript_repository.py \
  tests/test_transcript_cursors.py tests/test_session_query_api.py \
  tests/test_session_ingest_api.py tests/test_data_retention_indexes.py -q
```

The full release command remains the CI command in `.github/workflows/ci.yml`.
The baseline and environment-dependent failures are recorded in
`docs/superpowers/evidence/2026-12-01-performance-baseline.md`.
