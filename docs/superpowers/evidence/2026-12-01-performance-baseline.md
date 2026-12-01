# Performance baseline (2026-12-01)

This baseline was collected on the macOS development host from the isolated
`codex/performance-memory-architecture` worktree at `origin/main` (`08c4afc`).
No real Agent, OAuth, or external model was started.

## Commands

```sh
ruff check --select E9,F63,F7,F82,F401 hub tools connectors fleet_core
python3 -m pytest tests/test_session_repository.py tests/test_transcript_cursors.py \
  tests/test_session_spool.py tests/test_acp_transport_bounds.py \
  tests/test_agy_acp.py tests/test_native_tail_drain.py -q --durations=20
python3 -m pytest tests -q --durations=20 \
  --junitxml=/tmp/agent-fleet-baseline-20261201.xml
```

The focused baseline passed **153 tests and 3 subtests in 11.29s**. Ruff
reported `All checks passed!`. The full run completed with **9352 passed, 267 skipped, 208 subtests, 2 warnings, and 11 failures in 1739.05s**. The 11 failures were nine browser fixtures that could not resolve the local Playwright module under Node 26, plus two isolated runtime-dependency checks that could not import `websocket`; neither failure touched the performance code path. The slowest calls were the large native archive fixture (61.91s) and the 256-part artifact transfer fixture (37.33s).

## Query-plan observations

The existing event ingestion cursor already uses `idx_redacted_ingestion`
for both forward and backward pages. The session directory keyset page uses
the integer primary key for an unfiltered read, but a `machine_id` predicate
can make SQLite choose `idx_sessions_machine_attempt` and build a temporary
B-tree for ordering. The legacy `list_sessions` query also scans sessions and
sorts by `started_at`.

The first optimization target is therefore additive session directory and
started-time ordering indexes plus a forced directory-cursor access path for
filtered keyset pages. The migration will be atomic and verified with
`EXPLAIN QUERY PLAN`, `PRAGMA quick_check`, and `PRAGMA foreign_key_check`.

## Resource-bound observations

`TranscriptRepository.read_redacted` already fetches at most the public limit
plus one lookahead. `LocalSpool.read_after` skips acknowledged encrypted frames
by header and enforces both event and byte limits. `SessionService` batches
session-side writes per ingest request. Two unbounded read surfaces remain:
policy-signal and audit projections. They will receive explicit bounded read
limits while keeping the existing default call shape.

## Bounded-memory probe after optimization

A temporary SQLite Hub with 10,000 validated assistant events was ingested in
100-event batches and read back through 100-event cursor pages. The probe
reported:

```text
{'events': 10000, 'pages': 100, 'rss_delta_ingest_mb': 2.59,
 'rss_delta_paged_mb': 0.08, 'maxrss_mb': 33.8, 'elapsed_s': 15.34}
```

This is a single-process macOS fixture measurement, not a production capacity
claim. It demonstrates that page reads do not retain the full transcript in a
Python list; SQLite/WAL and interpreter allocator overhead remain included in
RSS.
