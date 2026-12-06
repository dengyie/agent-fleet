# DAG Fixed-Test Backup Offline Validator Implementation Plan

> **For agentic workers:** Use the repository's established TDD workflow. Keep every step bounded to the files listed below and preserve all existing execution RED tests.

**Goal:** Validate the implemented generation-1 single-root fixed-test dispatch in staged backup snapshots, reject unsupported retained history, and restore accepted snapshots frozen with unresolved occupancy retained.

**Architecture:** Keep prepared-only validation unchanged for reader-18/19/20 and pristine reader-21 workflows. For reader-21 workflows with fixed-test contexts, consume the new same-connection all-generation history reader, validate exact signed-command envelope, idempotency, outbox, artifact closure and terminal occupancy, and never create execution authority. On restore, preserve all workflow and command history while quarantining queued fixed-test work and marking unresolved occupancy unknown.

**Tech Stack:** Python, SQLite read transactions, existing workflow history reader, pytest, Ruff.

## Global Constraints

- Preserve the reader-18/19/20 prepared-only zero-footprint contract.
- Enumerate every schema-2 workflow and reject orphan, cross-scope, incomplete or unsupported execution footprints.
- Never infer terminal receipt authentication, physical stop, artifact publication, release, zero usage or settlement from status labels.
- Restore schema-2 coordination frozen and quarantine pending delivery without deleting history or re-enqueueing work.
- Keep all authored files UTF-8 without BOM and do not modify Node consumer or settlement runtime.

## File Map

- Modify `hub/infrastructure/platform_backup.py` for staged admitted-history validation and restore quarantine.
- Modify `hub/infrastructure/workflow_fixed_test_schema.py` only to accept the exact frozen restore-quarantine snapshot while leaving every authority flag unavailable.
- Test `tests/test_workflow_fixed_test_reader21_backup_authority.py` with actual writer-created admitted history and corruption cases.
- Add focused tests to `tests/test_platform_backup.py` only if existing helper coverage is needed for frozen outbox behavior.

### Task 1: Prove the current backup rejection

- [x] Build a real reader-21 migration + first dispatch fixture through existing APIs.
- [x] Run the characterization test and observe `workflow_preparation_execution_unsupported` from `_validate_prepared_workflows`.

### Task 2: Validate admitted schema-2 history offline

- [x] Branch on exact parent reader-21 marker and context-backed admitted history; keep the prepared-only validator intact for all other workflows.
- [x] Run `read_fixed_test_history` on the staged database connection and validate all contexts, generations, DAG edges, budget/capability/lease footprints, scope and artifact references.
- [x] Validate each retained Command's exact schema-2 request, external canonical-envelope signatures, dispatch-token idempotency key, unique command/outbox association and exact outbox payload.
- [x] Reject succeeded/failed/expired or ordinary unknown terminal history without authoritative consumers. Only exact frozen restore quarantine may retain unknown budget/root occupancy; never synthesize zero settlement.
- [x] Add malformed Command, outbox, orphan/scope and settled-terminal regression cases.

### Task 3: Restore in frozen quarantine

- [x] Set foreign keys before schema inspection on the restore copy.
- [x] Freeze workflow admission and quarantine pending/leased/sent schema-2 command outbox work while retaining command and context rows.
- [x] Preserve active/unknown budget occupancy; do not resume, release, settle or enqueue.
- [x] Test plain and encrypted restore through existing paths, and assert the source backup remains unchanged.

### Task 4: Verify and record limits

- [x] Run focused fixed-test backup/restore, reader-21, and prepared backup suites.
- [x] Run Ruff, `py_compile`, UTF-8/no-BOM and `git diff --check`.
- [x] Record actual results and remaining authority gaps here; do not claim Node execution or terminal settlement support.

---

## Implementation Evidence

- Initial failing reproduction: `tests/test_workflow_fixed_test_reader21_backup_authority.py::test_admitted_fixed_test_backup_is_currently_rejected_by_prepared_guard` fails at `_validate_prepared_workflows` with `workflow_preparation_execution_unsupported`.
- Restore RED: the actual trusted writer-created snapshot backed up successfully, then restore failed with `workflow_fixed_test_terminal_authority_unavailable` after quarantine. The leaf validator now accepts only the exact frozen/quarantined reconciliation projection; the same restore test is GREEN.
- Fresh five-suite verification (2026-12-05): `326 passed in 301.22s` for `test_workflow_fixed_test_reader21_backup_authority.py`, `test_workflow_fixed_test_schema.py`, `test_workflow_dag_preparation_backup.py`, `test_platform_backup.py`, and `test_platform_backup_encrypted.py`.
- Additional routing/source-association matrix after the five-suite run: `8 passed in 42.90s` (implementation unchanged).
- Root independently reran the complete five-suite selection after reviewing both external keys through plain/encrypted create, inspect and restore: **334 passed in 105.02s** on 2026-12-05. This includes all 44 authority cases and the additional eight association cases. Compilation, UTF-8/no-BOM and diff checks pass; Ruff reports the same five existing `platform_backup.py` diagnostics and no new diagnostics in this slice.
- The reader-21 authority file contains 44 passing cases including the three predecessor migration/characterization cases. The new matrix covers missing/wrong external keys, valid-shape signature corruption, rehashed owner/hash/size source-artifact drift, idempotency/outbox/source-association corruption, pending/leased/sent outbox restore in plain and encrypted forms, original source/backup immutability, actual repository claim rejection, terminal/marker gate rejection, and unsupported generation/output/evidence/release/settlement footprints.
- Static verification: `git diff --check`, `py_compile`, and UTF-8/no-BOM checks pass. Ruff has five unchanged baseline diagnostics (`SIM102`, `SIM113`, `RUF022`) in existing `platform_backup.py` retention/transfer/encrypted-manifest/export code; the HEAD baseline had those five plus one import diagnostic. Changed schema and tests have no Ruff diagnostics. No packages were downloaded.
- Current status: Root independently reviewed and verified the precise bounded consumer below. The checkpoint does not authorize runtime execution or production publication.


## Supported Offline Consumer and Trust

The all-generation structural reader runs first on the same staged SQLite read transaction. Acceptance is then restricted to exactly one current generation-1 root with one source input and fixed-test dispatch binding, no producer pins, no published outputs or evidence, held capability/writer lease, and uncharged reserved/unknown child/root occupancy. Later generations, siblings, prior CodePublication pins, terminal proof/report/JUnit publication, released occupancy, and settled budgets are rejected. This prevents the admitted branch from skipping the predecessor's CodePublication-material validation.

`PlatformBackupService` accepts two independent keyword-only external trust anchors:

```python
service = PlatformBackupService(
    fixed_test_command_public_key=trusted_fixed_test_hub_signer,
    fixed_test_source_command_public_key=trusted_receive_hub_signer,
)
```

Both values are exactly 32-byte Ed25519 public keys. The defaults are `None`, and an admitted snapshot is rejected if either trusted key is unavailable. There is no key inference, snapshot-provided trust, fallback key or enablement flag. A caller using the same Hub signer for both commands explicitly passes the same key twice. This configuration flows through plain and encrypted create, inspect-with-decryption and restore. Public encrypted metadata inspection without a decryption key continues to report `verified=False` and does not claim plaintext authority.

Both original canonical wire envelopes are cryptographically verified. Hub-local owner metadata is checked separately because it is outside the wire signature. Source manifests and staged content must match the retained owner/workspace/artifact id/hash/size. The original receive result must exactly match the retained source receipt, but the Node receive receipt itself is an untrusted runtime observation in this offline consumer: this code does not authenticate credential/NodeJournal receipt provenance.

## Restore Projection and Remaining Authority

Only the restored copy is modified. Workflow admission is `frozen`; each retained fixed-test command becomes `unknown` with the canonical result `{"reason":"restored_backup_requires_reconciliation"}`, command/outbox leases are cleared, its existing outbox row becomes `quarantined`, and child/root settlement becomes `unknown`. Command and context rows are retained. Capability reservations and writer leases remain `held`. Child usage remains NULL, and root's existing uncharged counters remain 0 without granting settlement authority.

The snapshot leaf permits this unknown projection only when the exact marker, frozen mode, quarantined outbox, cleared leases, and unknown child/root occupancy are all present. An ordinary unknown label or marker alone is rejected. The normal command claimer finds no queued fixed-test command, and the normal outbox claimer cannot reset a quarantined row through lease expiry. Existing succeeded receive commands are history and do not authorize another fixed-test dispatch.

This slice never creates execution, receipt authentication, terminal publication, physical-stop, release or settlement authority. It cannot support successful/failed/expired fixed-test backup history until a future authoritative offline consumer closes those facts. All existing runtime end-to-end execution RED tests remain outside this acceptance claim.
