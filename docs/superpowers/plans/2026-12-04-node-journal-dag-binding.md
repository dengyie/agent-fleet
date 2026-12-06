# NodeJournal DAG command association

> Status: local identity association and follow-up snapshot hardening are committed on `codex/tarobird-deep-development` (`94e0fa3e`, `1bd608e9`). This plan describes a Node-local durable association slice only. It does not authorize DAG execution, validate live sandbox qualification, or authenticate a Hub receipt.

## Goal

Bind an exact schema-2 DAG fixed-test command to the identity facts carried in its signed request at the same SQLite transaction that claims the original `command_journal` row. A replay with a changed command, context, node boot, physical resource, or qualification identity must never reuse a prior result or reach execution. Existing schema-1 fixed tests and ordinary platform commands retain their current journal behavior.

## Architecture and boundaries

- `command_journal` remains the only command claim and terminal-state authority.
- A Node-local `command_dag_bindings` association row stores bounded immutable identity digests and descriptive fields; it is not a queue, lease, scheduler, trusted qualification provider, or second command state machine.
- The association is inserted only with the first `command_journal` claim, in the same `BEGIN IMMEDIATE` transaction. An insert failure rolls back both rows.
- The existing signed wire digest and `args_hash` remain authoritative for the received envelope. The side row additionally records the request context digest, capability-context digest, target binding digest, Node ID, Node boot ID, physical resource key, qualification digest, workflow/step/generation/dispatch identity, and request digest.
- Request values and their digests are data. This slice has no trusted retained qualification store, no actual boot/physical-resource provider comparison, no cgroup/source materialization, no terminal proof, no Usage settlement, and no Hub receipt integration.
- Schema-1 commands with a Run ID stay on the existing path. A `tool.workflow.test` command with `run_id=None` is treated as a DAG candidate and must parse as the exact known schema 2; explicit DAG context markers remain candidates even if the outer action is malformed. Unknown or malformed candidates fail before claim.
- An existing command row without a matching DAG association is unavailable for DAG replay; the journal never guesses a side association for legacy rows. Existing running-to-unknown recovery and late-finish fencing remain in force for matching bindings.

## Implementation ownership

| File | Responsibility |
|---|---|
| `tools/platform/journal.py` | Additive association schema, bounded schema-2 parse and cross-check, atomic first-claim insert, immutable replay check, fail-closed legacy behavior |
| `tests/test_node_journal_dag_binding.py` | RED/GREEN storage, conflict, rollback, malformed marker, restart and scope regression cases |
| `docs/superpowers/plans/2026-12-04-node-journal-dag-binding.md` | This plan and implementation evidence |

No Hub writer, capability repository, executor, cgroup, result projector, usage ledger, gate, or production configuration is changed by this slice.

## Frozen invariants

1. Verify command signature and target in `NodeClient` before passing the original mapping to `NodeJournal.begin`; the journal binds received bytes but does not replace signature authentication.
2. Validate argument digest against original arguments. Parse the exact schema-2 codec after removing `_fleet_capability`; do not normalize command-signing JSON and workflow canonical JSON into one encoding.
3. Cross-check `tool.workflow.test`, `manual_only`, `run_id=None`, `grant_id=None`, derived command ID, request target, capability ID `coding.test`, capability target binding, request payload hash, binding digest, finite live expiry, and argument hash.
4. Persist no raw command body or raw request arguments in the new table. Keep the row bounded and linked to the existing command row.
5. First claim and association are one transaction. A uniqueness/FK/SQLite failure leaves neither a running row nor an association.
6. Matching redelivery is not a second claim. A running duplicate follows original interrupted-executor handling to `unknown`; it never reruns tests. Terminal results remain immutable.
7. Changed wire or association facts reject without modifying stored facts or returning the old result. Partial/corrupt/missing legacy associations fail closed.
8. Ordinary commands and schema-1 fixed tests remain readable and retain their existing path.
9. This association alone cannot authorize execution. The executor must continue to refuse until trusted Node boot/physical slot qualification, the retained cgroup controller, materialization, result proof, stop/recovery, original receipt and budget reader/projector are integrated and verified.

## Failure matrix

| Scenario | Required result |
|---|---|
| First valid DAG claim | One running command row and one associated identity row |
| Same valid signed envelope redelivered | Existing first-claim behavior; never claimed twice |
| Running duplicate after restart | `unknown` with interruption reason and pending receipt; late finish cannot overwrite |
| Altered context/boot/slot/qualification/request or command bytes | Typed conflict; no row mutation, no old result replay, no execution |
| Unknown protocol, wrong/boolean schema version, missing capability context, invalid expiry or wrong outer identity | Typed bounded invalid-command rejection before claim |
| Existing v1/legacy row without association presented as DAG | Unavailable binding; no inferred side row |
| Side-row insert fault during first claim | Entire transaction rolls back |
| Schema-1 fixed test with nonempty Run ID | Existing parser and journal behavior remain intact; no DAG side row |
| Ordinary command with a generic `protocol` argument | Existing behavior; no DAG association unless it carries the exact DAG discriminator/context fields |

## Verification

Focused tests:

```sh
PYTHONPATH=. python3 -m pytest -q tests/test_node_journal_dag_binding.py \
  tests/test_node_journal_command_binding.py tests/test_platform_journal_admission.py \
  tests/test_remote_workflow_test_node.py tests/test_workflow_dag_command_consumer.py
```

Also run the Node runtime/HTTP/workflow-startup compatibility matrix, Ruff on owned files, `py_compile`, `git diff --check`, and UTF-8/no-BOM checks. Record fresh output and skips; a macOS unit fixture is not Linux sandbox qualification.

## Current checkpoint

The regression module was first run against the original journal: **16 failed, 1 passed**. The failures showed no side table, no schema-2 malformed-command rejection, and no legacy missing-association fence. It now covers atomic first claim, command/context/boot/physical/qualification conflicts, wrong outer identity, unknown protocol/version markers, ordinary protocol argument compatibility, adapter identity, legacy association absence, recovery-to-unknown, and injected association rollback.

The first implementation checkpoint is committed as `94e0fa3e` (`feat(node): bind DAG identity in journal claim`). A subsequent hardening checkpoint is committed as `1bd608e9` (`fix(node): snapshot DAG journal reads`). It adds explicit read transactions so the primary journal row and side association are checked in one snapshot, and migrates legacy side rows that lack the primary-row marker to an `unverified` marker that remains unavailable even if the side row is later deleted.

Fresh verification after the follow-up edits:

```text
tests/test_node_journal_dag_binding.py
tests/test_node_journal_command_binding.py
tests/test_platform_journal_admission.py
tests/test_workflow_dag_command_consumer.py
tests/test_remote_workflow_test_node.py
→ 112 passed in 5.02s
```

The broader Node/runtime/HTTP/startup matrix before the snapshot hardening (`test_platform_node_http_e2e.py`, `test_platform_node_runtime.py`, `test_platform_journal_admission.py`, `test_node_journal_command_binding.py`, `test_node_journal_dag_binding.py`, `test_node_workflow_startup.py`, `test_remote_workflow_test_node.py`, `test_node_capabilities.py`, `test_node_poll_credentials.py`) reported **235 passed, 1 skipped in 16.76s**. The later six-module focused journal/delivery matrix ran on the committed hardening and reported **109 passed in 2.69s**. Ruff, `py_compile`, scoped `git diff --check`, and UTF-8/no-BOM checks passed for the respective changes. The focused executor/contract compatibility matrix separately reported **344 passed, 3 skipped in 9.00s**.

This local journal association is not Linux qualification. The capability/runtime schema-2 routing seam now reaches the exact consumer refusal path (`211ef19a`), and a valid schema-2 request still returns `dag_fixed_test_execution_unavailable` while the physical executor is absent. This slice does not provide retained sandbox pin authority, test execution, terminal proof, an authenticated Hub result receipt or Usage settlement. Release gates remain disabled and no production deployment is performed by this slice.
