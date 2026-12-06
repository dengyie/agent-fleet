# Schema-2 Fixed-Test Node First Claim and Recovery Implementation Plan

**Goal:** Admit a schema-2 provider call only through the original Node journal claim, and preserve uncertain occupancy when recovery races that call.

**Architecture:** A one-use process-local claim binds the verified command to one explicitly configured `NodeJournal`. A stable POSIX per-command execution fence serializes provider preparation, verification, execution and result parsing against every running-to-terminal journal mutation. SQLite transactions validate durable identity and association; provider I/O runs outside those transactions.

**Tech stack:** Python, SQLite WAL, POSIX `flock`, FD-relative no-follow file operations. No new dependency.

**Status:** Implemented locally for independent review, 2026-12-05. Production Linux execution and physical release gates remain closed.

Project entry: [Agent Workbench development documentation](../../development/agent-workbench/README.md). Related contracts: [schema-2 command consumer](2026-12-04-dag-fixed-test-dispatch-consumer.md), [journal DAG association](2026-12-04-node-journal-dag-binding.md), [Linux sandbox keeper](2026-12-04-linux-fixed-test-sandbox-keeper.md).

## Scope and file ownership

| File | Responsibility |
| --- | --- |
| `tools/platform/journal.py` | Original opaque claim; immutable association recheck; strict identity singleton; bootstrap; lookup-only recovery and fenced mutations |
| `tools/platform/journal_execution_lock.py` | Canonical journal identity, durable identity anchor and per-command kernel fence |
| `tools/platform/workflow_remote_test.py` | Bind executor to original journal; consume claim and hold fence through the complete local provider call |
| `tools/platform/node_client.py` | Forward original claim, expose lookup-only manual recovery and propagate deferred occupancy |
| `tools/platform/node_runtime.py` | Construct the executor with the runtime's own initialized journal |
| `tests/test_workflow_fixed_test_node_claim.py` | Opaque claim, deterministic race, multiprocess, identity drift, permission and compatibility regressions |
| `tests/test_workflow_dag_command_consumer.py` | Bind plumbing provider tests through real journal claims |
| `tests/test_workflow_dag_node_runtime_assembly.py` | Assert runtime assembly binds the original journal |

`NodeToolExecutor.execute_claimed(command, *, claim, should_cancel=None)` is the existing integration seam in `tools/platform/node_executor.py`; this handoff does not stage or commit that separately owned file. The typed test provider remains explicitly labelled plumbing. These tests do not qualify a physical Linux sandbox.

## Global constraints

- Work only on `codex/tarobird-deep-development`; preserve unrelated work in this shared feature worktree.
- UTF-8 without BOM for every code and document file.
- Only the transaction inserting both original primary row and DAG association can mint a claim. Do not reconstruct one from a boolean, JSON, a copied object or a replacement journal.
- Generic/schema-1 commands keep their existing path.
- A local execution lock is not physical stop proof, qualification, source publication, settlement or release authority.
- Windows and POSIX environments without the required anchored file APIs expose the DAG execution fence as unavailable. Do not silently use a process-local substitute.

## Implemented contract

### Original claim and executor binding

`NodeJournal.begin()` publishes `_FixedTestFirstClaim` only after the original insertion commits. The journal retains the exact object in memory. `_consume_fixed_test_first_claim()` checks exact types and journal object identity; `NodeJournal._consume_fixed_test_claim()` revalidates the complete command digest, args hash, original running row, DAG association and stored execution identity inside `BEGIN IMMEDIATE`.

`NodeRemoteTestExecutor(..., expected_fixed_test_journal=journal)` requires that exact bound journal. A genuine claim minted by another database, another journal instance over the same path, or a replaced database cannot authorize entry. An initialized bound executor with an available plumbing provider still rejects a missing claim with `dag_fixed_test_first_claim_unavailable`, `uncertain=True`. An unbound executor reports `dag_fixed_test_execution_unavailable`, `uncertain=False`, before provider preparation.

`NodeClient.recover_fixed_test()` authenticates the original signed command and calls `NodeJournal.lookup_fixed_test()` only. Missing history returns deferred unknown occupancy without inserting any row. Terminal history returns original result bytes without executing. Expiry ends execution authority but does not erase signed historical lookup.

### Stable identity and restart behavior

Fresh bootstrap atomically creates an exact, bounded `journal_execution_identity` singleton schema. Its row records canonical path plus parent and database device/inode. An adjacent `.journal-identity-<path-sha256>.json` anchor records the same facts; exclusive `O_CREAT|O_EXCL`, no-follow open, single-link regular-file checks, owner-only permissions, file fsync and directory fsync establish the bootstrap boundary.

An existing journal without a trusted identity remains usable for legacy operations but is unavailable for schema-2 provider execution. Missing or drifted identity tables/rows, extra columns, views, unexpected indexes/triggers, malformed values, missing/corrupt/linked/unsafe anchors, database rename/copy/replacement and an orphan anchor after rollback never trigger automatic rebinding. Bootstrap only creates an anchor for a new journal; it never repairs an existing anchor.

Canonical path aliases resolve to one identity and fence namespace. The anchored directory must belong to the current user and reject group/world write permissions. Database files must be regular, single-link, owned by that user and not group/world writable. Anchor and lock files reject all group/other permissions. Permission drift fails closed without chmod or replacement.

Concurrent initialization runs additive schema migration under `BEGIN IMMEDIATE`. WAL setup occurs before that transaction because `journal_mode` is a transaction boundary. SQLite can return BUSY/LOCKED there without applying its busy handler: `_enable_wal()` retries only those numeric primary SQLite error codes, at most six attempts with bounded exponential delay. Other storage failures propagate; exhausted retries fail startup. Schema or identity setup is never skipped after contention.

### Execution fence and recovery ordering

`journal_execution_fence()` opens a stable `.journal-exec-<identity-and-command-sha256>.lock` next to the database and takes nonblocking `LOCK_EX`. It verifies current database and parent identity, trusted anchor and singleton before allowing work. Lock files deliberately remain in place: unlinking a held lock could split the exclusion domain across two inodes.

The provider path holds this fence before claim consumption and through `prepare`, admission verification, `execute` and independent result parsing. No provider I/O occurs inside a SQLite writer transaction.

DAG `begin` replay, lookup, `recover_unknown` and `finish` all use the same fence before changing a running row. Busy/unavailable identity or fence leaves the stored row running, creates no terminal receipt, grants no new claim and preserves occupancy. Returned deferred observations carry `deferred=True` and `occupancy_retained=True`; replay/lookup report unknown externally while preserving the durable running row. `NodeClient` carries deferred metadata so polling does not upload such observations as terminal receipts.

If recovery wins before claim consumption, the provider is never entered. If consume commits first, recovery still cannot invalidate the running row during the gap before provider preparation. This closes the earlier writer-transaction-only race.

## Explicit limits

The verified schema-2 result is now handed to `NodeJournal._finish_fixed_test_result()` while the original per-command execution fence is still held. The handoff requires the exact opaque claim, the issuing journal instance and a thread-local fence marker; it writes the canonical outer result and terminal state before the fence is released. The public `NodeClient.finish()` call remains an idempotent compatibility step, so a recovery reader racing that call observes the durable success rather than replacing it with `unknown`. `test_provider_result_is_durable_before_recovery_can_overwrite_it` gates the outer finish and proves the second journal reads the same terminal result without re-executing the provider.

This handoff covers only a verified provider result that reached the journal thread. Provider exceptions, invalid result parsing, process death before the handoff, or physical closure uncertainty still produce unknown occupancy and cannot be repaired by rerunning. The handoff does not attest to Linux qualification, process stop, artifact publication, settlement or release authority.

A provider exception or invalid post-execution result returns uncertain unknown. Local lock release, process death and file-lock availability do not establish that physical descendants have stopped; physical occupancy and release remain controlled by the provider/controller proof. Conversely, platform or executor unavailability before provider entry is a known no-start preflight failure. If the journal cannot safely acquire its fence, even that failure is not used to mutate a running DAG row or clear occupancy.

The Linux controller, live qualification, production provider wiring, terminal publication, settlement and physical release are outside this local authority slice. Existing positive execution RED probes remain unchanged and genuinely failing.

## Completed work and evidence

- [x] Original opaque claim, lookup-only recovery and runtime binding.
- [x] Stable multiprocess execution fence and identity anchor; fail-closed migrations and drift handling.
- [x] Deterministic consume-commit/provider-entry race and provider-return/durable-finish window tests.
- [x] Durable provider-result handoff inside the original execution fence; outer `NodeClient.finish()` remains idempotent.
- [x] Four recovery mutations tested while busy in both another journal and another process.
- [x] Dual-process bootstrap proves identical non-null identity and exactly one durable anchor.
- [x] Unavailable-fence preflight, deferred durable occupancy and legacy compatibility remain independently asserted.
- [x] WAL retry limit and non-BUSY/non-LOCKED propagation tested separately.
- [x] Database/lock permission regression first observed as 2 failed, 3 passed, then 5 passed after validation was added.

Fresh pre-fix claim-module run reproduced **4 failed, 52 passed**: two unavailable-versus-claim expectation mismatches after stricter executor readiness, one unavailable-platform preflight state mismatch, and a real dual-process WAL bootstrap lock error. The missing-claim test now binds an available executor first, preserving its original boundary assertion; unbound and unsupported-platform tests independently verify their stronger preflight behavior. The WAL fix changes initialization behavior, without relaxing schema checks.

Injecting the original single `PRAGMA journal_mode=WAL` behavior into the four deterministic WAL checks gives **3 failed, 1 passed**; the bounded implementation gives **4 passed**. This mutation is process-local and never rewrites the shared source files.

### Focused regression command

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
  tests/test_workflow_fixed_test_node_claim.py \
  tests/test_workflow_dag_command_consumer.py \
  tests/test_node_journal_dag_binding.py \
  tests/test_node_journal_command_binding.py \
  tests/test_node_journal_receipt_provenance.py \
  tests/test_platform_journal_admission.py \
  tests/test_remote_workflow_test_node.py \
  tests/test_workflow_dag_node_runtime_assembly.py \
  tests/test_workflow_dag_node_runtime_seam.py \
  -q -p no:cacheprovider --tb=short
```

The latest full command result is recorded below after final verification; the earlier run before the two permission checks was **243 passed in 18.00s**.

### Original execution RED probes

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
  tests/test_workflow_dag_fixed_test_dispatch.py::test_admitted_dag_command_first_claim_reaches_fixed_test_runner \
  tests/test_workflow_dag_fixed_test_dispatch_review.py::test_valid_schema2_command_reaches_runner_and_returns_terminal_result \
  tests/test_workflow_dag_fixed_test_dispatch_review.py::test_manual_only_recovery_must_not_rerun_when_lookup_is_missing \
  -q -p no:cacheprovider --tb=short
```

Fresh result: **3 failed in 1.51s**, with original probe files unchanged. The first retains `dag_fixed_test_execution_unavailable`; the other two retain their explicit `pytest.fail` probes. The implemented local recovery seam does not make those unwired integration probes pass.

### Static verification

Ruff checks compare current diagnostics with each file's `HEAD` baseline rather than claiming the entire repository is lint-clean. The journal, lock helper, claim tests and runtime assembly test have zero diagnostics. Client retains nine existing findings; runtime and remote executor each retain one existing finding. Consumer fixture imports remove two prior diagnostics. No new code/message diagnostic appears in any of the eight owned Python files. All eight compile and decode as UTF-8 without BOM. Final `git diff --check` and document encoding results are recorded in the handoff.


## Frozen review handoff — 2026-12-05

Fresh execution of the exact nine-module command above, after adding the final database and existing-lock permission regressions: **245 passed in 11.05s**, exit 0. The focused claim module contributes 62 checks. The command covers first claims, all four recovery mutation fences, dual-process startup and one anchor, malformed identity/anchor drift, database and lock permissions, the in-fence provider-result handoff and outer-finish race, Node runtime assembly and legacy schema-1 behavior.

The latest original positive execution probe command remains **3 failed in 1.51s**; the two original probe files have no Git diff. This is the retained production-provider/integration RED state, not a failure of the 245-check local regression selection.

Fresh static inspection includes all eight owned Python files plus associated `tools/platform/node_executor.py`: in-memory Python compilation and UTF-8/no-BOM passed for all nine. Ruff code/message comparison against HEAD found no new diagnostics: journal 0→0, lock helper 0→0, client 9→9, runtime 2→1, remote executor 2→1, claim tests 0→0, consumer tests 2→0, runtime assembly 0→0, associated Node executor 6→6. Existing diagnostics remain; this does not claim repository-wide lint cleanliness. Plan UTF-8/no-BOM and `git diff --check` pass.

Eight owned Python files, associated Node executor integration and this plan are stable for Root's independent verification. No file was staged or committed by this worker. No production Linux provider, physical qualification/release authority, Windows fence or durable success-proof guarantee across the provider-return/finish window is claimed.
