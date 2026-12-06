# Node journal command binding implementation plan

> **For agentic workers:** Execute this plan task-by-task with failing evidence before implementation. Keep changes inside the approved ownership list.

**Goal:** A Node-local `command_id` receipt and execution can only be reused for the exact canonical PlatformCommand wire envelope first admitted by that journal.

**Architecture:** `NodeClient.handle` validates the existing signature, target, expiry, and arguments digest, then passes the original decoded wire mapping to `NodeJournal.begin`. The journal atomically stores the SHA-256 digest of `canonical_command_bytes` and `args_hash` with first admission. It deliberately does not persist the canonical bytes or raw arguments, which may contain sensitive form bodies or URLs. A conflicting or legacy unbound terminal row is refused without execution or receipt, while a matching running duplicate still transitions to `unknown` and blocks late finish.

**Tech Stack:** Python, SQLite, `fleet_core.platform_command.canonical_command_bytes`, pytest, Ruff.

## Global Constraints

- Work on `codex/tarobird-deep-development`; do not stage, commit, or push.
- Owned files: `tools/platform/journal.py`, `tools/platform/node_client.py`, `tests/test_node_journal_command_binding.py`, `tests/test_platform_journal_admission.py`, this plan, and the duplicate-command fixture in `tests/test_platform_node_http_e2e.py`.
- Do not change Node/Hub shared schemas, Run guards, feature gates, or enable DAG positive routes.
- Keep old v1 journal rows readable. Never infer a binding for them.
- Preserve existing signature validation, running-to-unknown recovery, terminal immutability, and ordinary v1 read-only/receipt behavior.
- Do not include signing keys or signatures in the command digest. Bind the exact bytes from `canonical_command_bytes`; do not normalize expiry or other original wire values.

---

## Audited call path

`NodeRuntime.poll_once` delegates to `NodeClient.poll_once`, which receives one command and calls `NodeClient.handle`. `handle` first performs `_signature_ok` (signature, configured target, future expiry, and `args_hash`), then calls `NodeJournal.begin`, executes only when `claimed` is true, and writes a terminal result through `finish`. Current `begin` receives only command ID and optional attribution, so the durable outcome is not bound to the command envelope.

`canonical_command_bytes` covers `command_id`, `target_node`, `action`, `resource_id`, `arguments`, `retry_class`, `expires_at`, `args_hash`, `run_id`, and `grant_id`. It preserves decoded JSON numeric forms: an expiry encoded as `1000` differs from `1000.0`. The signature is verified independently and excluded from the command digest.

## Task 1: Lock mismatch and legacy behavior with RED tests

**Files:** `tests/test_node_journal_command_binding.py` (new)

- [x] Deliver a valid command, then redeliver the same `command_id` with each identity field changed; assert local rejection is deferred, no new execution occurs, and the old successful result is not returned.
- [x] Assert exact same canonical bytes reuse the existing result without a second execution.
- [x] Assert a legacy terminal row remains readable but is not bound, returned as success, or executed for a new envelope.
- [x] Assert a legacy `running` row still transitions to `unknown` with its prior interrupted-executor reason and cannot be completed late.
- [x] Run this module before implementation: `11 failed, 1 passed in 0.26s`. All nine changed-field variants returned the old `succeeded` receipt; the legacy terminal row also returned success; and the schema had no canonical bytes/digest columns. The running-to-unknown/late-finish test passed unchanged.

## Task 2: Add atomic journal binding

**Files:** `tools/platform/journal.py`

- [x] Add nullable `command_digest` and `args_hash` columns additively so old rows remain readable as unbound. Do not store canonical bytes or raw arguments in SQLite.
- [x] Extend `begin(..., command: Mapping | None = None)`; validate and compute canonical bytes/digest/hash before insertion, and atomically persist their binding with a first claim.
- [x] On a matching bound row, preserve existing `running` recovery and terminal idempotency.
- [x] On a mismatching or partial/corrupt bound row, raise a typed `JournalError` without changing state, result, or receipt flags.
- [x] On an unbound legacy running row, keep the existing `unknown` transition; on an unbound legacy terminal row, refuse with a typed unavailable-binding error without granting execution or replaying the saved outcome.

## Task 3: Enforce binding at the client admission point

**Files:** `tools/platform/node_client.py`

- [x] Pass the original command mapping to `journal.begin` only after `_signature_ok` succeeds.
- [x] Convert binding conflict/unavailable errors to a bounded local rejection with `deferred=True`; this skips receipt upload and executor dispatch.
- [x] Leave signature checks and special artifact receive/export paths unchanged.

## Task 4: Verify

- [x] Run the new test module and `tests/test_platform_journal_admission.py`.
- [x] Run focused Node and Hub/Node delivery regressions, including HTTP duplicate delivery, runtime, and remote-test Node behavior.
- [x] Confirm old schema migration, pending receipt retry, and late-finish behavior remain unchanged.
- [x] Run Ruff on the new journal test and implementation, plus syntax/error rules across all owned Python files; run `git diff --check`. A full legacy Ruff run still reports pre-existing findings documented below.

## Completion record

RED: before the journal binding implementation, the new regression module reported **11 failed, 1 passed**: all nine changed identity-field variants replayed the old success, the legacy terminal row replayed success, and the binding columns were absent. The legacy running-to-unknown and late-finish fence already passed.

GREEN: after implementation, `PYTHONPATH=. python3 -m pytest -q tests/test_node_journal_command_binding.py tests/test_platform_journal_admission.py` reported **27 passed**. The exact Hub-issued dynamic envelope replay regression reported **1 passed**. The final focused Node/runtime/workflow-startup/remote-test selection (`tests/test_platform_node_http_e2e.py`, `tests/test_platform_node_runtime.py`, `tests/test_platform_journal_admission.py`, `tests/test_node_journal_command_binding.py`, `tests/test_node_workflow_startup.py`, `tests/test_remote_workflow_test_node.py`, `tests/test_node_capabilities.py`, and `tests/test_node_poll_credentials.py`) reported **215 passed, 1 skipped**.

The broader delivery, command timing, Node HTTP/runtime, journal, browser policy, approvals, plugin, reconciliation, and boundary selection reported **268 passed, 1 failed** in the worker run. Root rechecked the failure: the source is the tracked baseline file `hub/infrastructure/agent_delegation_runner_source.py` at HEAD, and its SHA-1 is unchanged in this worktree; it imports Flask from an infrastructure-layer module and fails the existing Flask-independence boundary. The earlier report named the wrong directory and called this an unowned concurrent edit; that attribution was inaccurate. Root's fresh Node/runtime/startup/remote-test matrix without the independently failing boundary case reported **215 passed, 1 skipped**. The baseline boundary issue is outside this Node journal slice; no owned Node binding test failed.

Canonical bytes are hashed in memory and discarded; SQLite persists only the digest and the existing argument digest. This preserves exact decoded-wire identity, including integer-versus-float expiry spelling, without persisting command arguments. The HTTP E2E duplicate fixture now reuses the first Hub poll response's exact command mapping because Hub expiry is generated dynamically; production binding remains strict.

`ruff check tests/test_node_journal_command_binding.py tools/platform/journal.py` and `ruff check --select E9,F63,F7,F82 tests/test_node_journal_command_binding.py tests/test_platform_journal_admission.py tests/test_platform_node_http_e2e.py tools/platform/journal.py tools/platform/node_client.py` both report **All checks passed!**. The full Ruff run on all five owned Python files reports 14 existing style/unused-local/exception-type findings in legacy portions of `tests/test_platform_node_http_e2e.py` and `tools/platform/node_client.py`; none points to the new journal-binding test or journal implementation. `git diff --check` exits 0. No files were staged, committed, or pushed.
