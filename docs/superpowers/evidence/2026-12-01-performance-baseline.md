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

The first candidate forced a global directory-cursor access path. Final review
rejected that candidate: a sparse node with only three old sessions among
30,000 rows exhausted a 50,000 SQLite VM-step budget. A historical page with
two upper bounds could also scan from the snapshot down to `before`.

The final implementation uses a trigger-maintained directory-cursor projection
on sessions and `(machine_id,directory_cursor DESC)`, plus a single effective
page upper bound. `tests/test_performance_bounds.py` covers sparse, dense,
absent-machine, unfiltered and deep pages under the same VM-step budget.
Atomic migration, damaged/unknown schema rejection and old-writer rollback
compatibility are covered there as well.

## Final reproducible probe (2026-12-02)

```sh
python3 tests/performance_probe.py --sessions 100000 --events 10000
```

On this macOS host, median of 21 SQL reads (101-row lookahead; sparse has 3):

| Shape | Previous join/sort | Final projection index |
| --- | ---: | ---: |
| Dense node (about 10,000 sessions) | 4.7785 ms | 0.2051 ms |
| Sparse node (3 old sessions) | 0.0296 ms | 0.0272 ms |
| Historical page (`snapshot=100000`, `before=1000`) | 4.5288 ms | 0.2637 ms |

All final plans use `idx_sessions_machine_directory` without a temporary sort.
These are synthetic host-local timings; the prior 8.94x dense-only candidate
measurement is superseded, not a general performance guarantee.

10,000 SQLite events with 2 KiB visible payloads read in 100 pages retained
680 traced Python bytes after GC, with 526,494-byte peak and 0.140 s page-read
time. This probe bulk-seeds fixture SQL to isolate reads; the ingest/RSS probe
below separately covers validated ingestion. Permanent heap tests permit a
generous cross-version 4 MiB peak and 1 MiB retained bound, below the 20 MiB
history. Source chunking separately has a 128 KiB temporary-overhead budget
for an 8 MiB input, excluding mandatory whole-record redaction and input.

Additional reproduced regressions: three one-event upload batches triggered
11 machine quota scans merely for cursor reads; 100 inactive roots left 100
quota locks; 40 ACKed/compacted segments left 39 cache entries. These now pass
zero diagnostic scans, reclaimed lock and bounded segment-cache checks.
AGY/Hermes archive and uncertain-append recovery also avoid diagnostic scans.

Before the final deployment-scope split, the broad local command covered 29 suites (repository, HTTP, ingest,
application boundaries, spool/upload recovery, native history, ACP and
retention): **605 passed, 10 subtests passed in 30.08 s**. Ruff and diff checks
pass. Exact release SHA, three-platform CI and production results are recorded
in the delivery evidence after the final rebase.

## Resource-bound observations

`TranscriptRepository.read_redacted` already fetches at most the public limit
plus one lookahead. `LocalSpool.read_after` skips acknowledged encrypted frames
by header and enforces both event and byte limits. `SessionService` batches
session-side writes per ingest request. Two unbounded read surfaces remain:
policy-signal and audit projections. Their bounded implementations and tests are retained separately: production
requires a full transcript snapshot before changing the storage implementation,
and current disk capacity cannot accommodate that snapshot. They are not
claimed as deployed by the independent directory/capture release.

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

## Final deployment scope (2026-12-02)

The high-water and directory page now share one WAL read transaction. A real
second SQLite writer deletes a directory row between these reads; without the
transaction the regression loses the row, and with it the page retains one
consistent read view. The final focused recheck passed 138 tests / 10 subtests
in 7.05 s before staging the transcript-only read changes separately.

Production read-only preflight found main `c3c31943ca6cdf4e804333d4716fb11f185f1fc8`
on run 46701758353, no pending deployment, and 6,036,164,608 bytes free.
Transcript storage remains under the existing compatible-database policy,
which rejects changed storage implementation bytes. Audit/policy bounds are
therefore held separately pending full snapshot capacity; no receiver policy
or production configuration has been changed.

After the scope split, the same 29-suite regression command passed **603 tests
and 10 subtests in 31.63 s**. This is the final local release scope; the two
repository read-limit tests and policy-window DTO test belong to the deferred
transcript change.


## Rebase and production drift reconciliation (2026-12-02)

PR #174 moved main to `8b46db1` during final verification. After rebasing,
23 related suites passed **526 tests / 12 subtests in 25.40 s**; Ruff, diff
and UTF-8 without BOM checks passed. The first command named a nonexistent
`test_native_history.py` and collected no tests; the corrected command uses
`test_native_history_discovery.py` and the actual AGY/Hermes suites.

Main run 46724553705 passed its three platform gates and package job, but
deployment was refused before maintenance with
`unsnapshotted_database_code_changed`. Read-only comparison identified exactly
one protected-file difference: production had an out-of-band 320 MiB default
raw ceiling while GitHub still had 256 MiB. The release adopts that exact live
line rather than modifying production or disabling the snapshot gate.
The new quota boundary test first failed at the old 256 MiB rejection, then
was rerun against the adopted live ceiling. Existing encryption, per-session
accounting, retention and rejection/ACK contracts remain unchanged.

The reconciled final regression command covered 24 suites: **533 passed /
12 subtests in 25.41 s**. The quota-specific repository/ingest/performance
subset passed **70 tests / 4 subtests in 1.68 s**. These overlap and must not
be added together. All nine protected file hashes matched the captured live
production source before publishing the candidate.
