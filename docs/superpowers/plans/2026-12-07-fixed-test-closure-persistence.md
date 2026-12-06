# Fixed Test Closure Persistence Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Persist a canonical schema-2 fixed-test physical closure in the original Hub receipt transaction, expose it through a same-writer reader, and preserve the evidence through reader-22 migration and offline backup/restore validation without enabling settlement or execution.

**Architecture:** Add one additive `platform_fixed_test_closure_publications` table whose primary key is the authenticated NodeJournal command id and whose foreign key chain terminates at `platform_commands`. The receipt writer validates bounded canonical closure bytes, source receipt digest, digest and size before inserting provenance, journal receipt, closure row, and terminal command state in one caller-owned `BEGIN IMMEDIATE` transaction. Reader-21 remains an exact legacy reader and rejects the new authority-bearing marker/table; reader-22 migration installs the table atomically and updates the parent marker. The SQL reader returns only an authenticated closure observation; physical-stop, provider-zero, settlement, release, Linux qualification, and production gates remain closed.

**Tech Stack:** Python 3, SQLite, pytest, existing `WorkflowRepository`/`CommandRepository`, `DagFixedTestClosureSnapshot`, `platform_backup` validators, UTF-8 JSON canonical codecs.

## Global Constraints

- Work only on `codex/tarobird-deep-development`; keep `<primary-worktree>` protected.
- Use UTF-8 without BOM for every file.
- Do not open a second SQLite connection, commit, rollback, access ArtifactStore, or perform network/filesystem I/O inside `record_authenticated_fixed_test_receipt()`.
- Preserve exact first receipt/closure bytes and timestamp on replay; any changed bytes, digest, size, source digest, scope, credential, or publication state fails closed.
- `unknown` publication retains occupancy and never authorizes settlement, release, retry, or a second command.
- Reader-21 and legacy v1 behavior remain compatible; no new authority-bearing table is silently accepted by reader-21.
- Keep the existing intentional settlement RED and the real Node/runner REDs.
- No push, merge, deployment, provider calls, or production gate changes.

---

### Task 1: Freeze the reader-22 persistence contract with RED tests

**Files:**
- Modify: `tests/test_workflow_fixed_test_receipt_provenance.py`
- Create: `tests/test_workflow_fixed_test_closure_sql_reader.py`
- Modify: `tests/test_workflow_fixed_test_schema.py`
- Modify: `docs/development/agent-workbench/delivery.md`

**Interfaces:**
- Consumes: existing `_receipt_candidate()` fixture, `record_receipt()`, `FixedTestClosureSnapshot` DTO, reader-21 schema fixtures.
- Produces: failing tests that define `closure_bytes`, `closure_digest`, `closure_size`, `source_receipt_digest`, exact replay, rollback, unknown occupancy, and reader-21 rejection semantics.

- [ ] **Step 1: Write failing same-writer persistence tests.** Add tests that pass a bounded `closure_bytes` candidate to `record_receipt()` and assert four rows (`platform_commands`, provenance, journal, closure) commit together; inject a closure insert failure and assert all four rows roll back; mutate digest, size, source receipt digest, canonical bytes, command scope, node, worker and credential and assert no closure row.

- [ ] **Step 2: Write failing replay and occupancy tests.** Assert exact replay leaves `received_at`, `result`, and closure bytes unchanged; changed closure fields raise `workflow_fixed_test_closure_conflict`; missing closure on an existing provenance row cannot be backfilled; `publication_state='unknown'` retains occupancy and cannot settle.

- [ ] **Step 3: Write failing reader-22 SQL tests.** Use a caller-owned writer transaction and assert the reader returns the exact persisted bytes/digest/size/source digest with only bounded `SELECT`/`PRAGMA`; corrupt bytes/digest/size/FK and assert fail-closed; assert copied DTOs and ArtifactStore/NodeJournal state alone do not authorize.

- [ ] **Step 4: Write the reader-21 fence test.** Install an additive closure table or reader-22 marker in a schema-21 fixture and assert `inspect_optional_schema()` rejects it before any closure row is interpreted.

- [ ] **Step 5: Run the RED slice and record exact failures.**

  ```bash
  PYTHONPATH=.:tests python3 -m pytest -q -p no:cacheprovider \
    tests/test_workflow_fixed_test_receipt_provenance.py \
    tests/test_workflow_fixed_test_closure_sql_reader.py \
    tests/test_workflow_fixed_test_schema.py --tb=short
  ```

  Expected: existing receipt/schema tests pass; each new persistence test fails with a missing closure argument/table/reader-22 error. Do not weaken assertions or mark them skipped.

- [ ] **Step 6: Commit the characterization tests.**

  ```bash
  git add tests/test_workflow_fixed_test_receipt_provenance.py \
    tests/test_workflow_fixed_test_closure_sql_reader.py \
    tests/test_workflow_fixed_test_schema.py docs/development/agent-workbench/delivery.md
  git commit -m "test: define fixed-test closure persistence contract"
  ```

### Task 2: Install the additive reader-22 schema and migration

**Files:**
- Modify: `hub/infrastructure/workflow_fixed_test_schema.py`
- Modify: `hub/infrastructure/workflow_schema.py`
- Modify: `hub/infrastructure/workflow_repository.py`
- Modify: `tests/test_workflow_fixed_test_schema.py`
- Modify: `tests/test_workflow_fixed_test_reader21_backup_authority.py`

**Interfaces:**
- Consumes: reader-21 DDL/catalog validation and explicit backup barrier.
- Produces: `READER_VERSION = 22`, `CLOSURE_PUBLICATION_DDL`, exact catalog checks, `migrate_workflow_fixed_test_closure()` (or equivalent repository entry point), and atomic marker migration.

- [ ] **Step 1: Add the exact DDL and catalog constants.** Create `platform_fixed_test_closure_publications` with `command_id` primary key/FK to `platform_node_journal_receipts`, `source_receipt_digest`, bounded `closure_bytes`, `closure_digest`, `closure_size`, and `publication_state` constrained to `published|unknown`; validate exact columns, index, FK chain, trigger absence, byte limits, lowercase hex digests, and `closure_size = length(closure_bytes)`.

- [ ] **Step 2: Add reader-version discrimination.** Keep the reader-21 exact object set unchanged. Make the new inspector require parent marker 22 and the complete additive table; an incomplete marker/table or reader-21 + new table fails closed.

- [ ] **Step 3: Add atomic migration.** Require a whole-platform backup and artifact snapshot barrier before `BEGIN IMMEDIATE`; install the closure table and update the fixed-test and parent workflow markers in one transaction; run catalog, snapshot, and `PRAGMA foreign_key_check` validation before commit; rollback every DDL/marker change on fault.

- [ ] **Step 4: Add migration/fence tests.** Cover missing backup, predecessor marker mismatch, partial DDL, injected DDL failure, reader-21 rejection, successful reader-22 migration, and FK/index/catalog drift.

- [ ] **Step 5: Run focused schema verification.**

  ```bash
  PYTHONPATH=.:tests python3 -m pytest -q -p no:cacheprovider \
    tests/test_workflow_fixed_test_schema.py \
    tests/test_workflow_fixed_test_reader21_backup_authority.py --tb=short
  ```

- [ ] **Step 6: Commit the schema slice.**

  ```bash
  git add hub/infrastructure/workflow_fixed_test_schema.py \
    hub/infrastructure/workflow_schema.py hub/infrastructure/workflow_repository.py \
    tests/test_workflow_fixed_test_schema.py tests/test_workflow_fixed_test_reader21_backup_authority.py
  git commit -m "feat: add reader-22 fixed-test closure schema"
  ```

### Task 3: Extend the original receipt writer and SQL reader

**Files:**
- Modify: `hub/infrastructure/workflow_fixed_test_receipt.py`
- Modify: `hub/infrastructure/command_repository.py`
- Modify: `hub/infrastructure/workflow_fixed_test_closure.py`
- Modify: `hub/infrastructure/workflow_fixed_test_settlement_reader.py`
- Modify: `tests/test_workflow_fixed_test_receipt_provenance.py`
- Modify: `tests/test_workflow_fixed_test_closure_sql_reader.py`
- Keep unchanged: `hub/infrastructure/workflow_fixed_test_settlement.py`

**Interfaces:**
- Consumes: reader-22 schema, `FixedTestClosureSnapshot`, authenticated `DagFixedTestJournalReceipt`, terminal proof/result, and caller-owned connection.
- Produces: `record_authenticated_fixed_test_receipt(..., closure_bytes, closure_digest, closure_size, publication_state='published')` and `read_authenticated_fixed_test_closure_in_writer(connection, command_id, context)`.

- [ ] **Step 1: Validate the closure candidate before any insert.** Enforce exact `bytes`, 1–16384 byte bound, canonical closure parse, SHA-256 digest, size, source receipt digest equality, command/context/proof identity, publication-state enum, and schema-22 availability. Perform all checks before the first write.

- [ ] **Step 2: Insert the four durable facts in order.** Within the caller transaction, insert provenance, journal receipt, closure row, and command terminal state. Do not call `BEGIN`, `COMMIT`, `ROLLBACK`, `_connect()`, ArtifactStore, NodeJournal, or network code from the helper.

- [ ] **Step 3: Implement exact replay fencing.** On an existing terminal command, read and compare the original provenance/journal/closure rows. Exact canonical replay returns the original row without updating timestamps or bytes; any difference or missing historical closure raises a specific fail-closed error and never repairs the row.

- [ ] **Step 4: Implement the bounded SQL reader.** Read from the caller-owned transaction, re-compute digest and size, compare source receipt digest and command identity, parse canonical closure bytes, and return `FixedTestClosureSnapshot` only when exactly one matching row exists. A missing, duplicate, corrupt, unknown, or out-of-scope row returns unknown/fail-closed and preserves occupancy.

- [ ] **Step 5: Add settlement-reader observation only.** Let `workflow_fixed_test_settlement_reader.py` consume the SQL closure observation as evidence while continuing to report `physical_stop_authority=False`, `provider_zero_lineage=False`, `publication_verified=False` unless the already-retained issuer/provider contracts are present. Do not change `workflow_fixed_test_settlement.py` positive behavior.

- [ ] **Step 6: Run writer/reader tests.**

  ```bash
  PYTHONPATH=.:tests python3 -m pytest -q -p no:cacheprovider \
    tests/test_workflow_fixed_test_receipt_provenance.py \
    tests/test_workflow_fixed_test_closure_sql_reader.py \
    tests/test_workflow_fixed_test_settlement_writer.py \
    tests/test_workflow_fixed_test_settlement_authority.py --tb=short
  ```

  Historical expectation for this persistence slice: persistence and SQL-reader
  tests pass while the settlement positive test remains the intentional
  `dag_fixed_test_settlement_reader21_required`/`dag_fixed_test_settlement_unavailable`
  RED. This is superseded by the current AF-3 five-file reader-24 settlement
  selection (**109 passed**); real Linux physical-stop/no-start and production
  release remain outside this plan.

- [ ] **Step 7: Commit the writer/reader slice.**

  ```bash
  git add hub/infrastructure/workflow_fixed_test_receipt.py \
    hub/infrastructure/command_repository.py hub/infrastructure/workflow_fixed_test_closure.py \
    hub/infrastructure/workflow_fixed_test_settlement_reader.py \
    tests/test_workflow_fixed_test_receipt_provenance.py \
    tests/test_workflow_fixed_test_closure_sql_reader.py
  git commit -m "feat: persist authenticated fixed-test closures atomically"
  ```

### Task 4: Preserve closure evidence in backup, restore, and documentation

**Files:**
- Modify: `hub/infrastructure/platform_backup.py`
- Modify: `hub/infrastructure/workflow_fixed_test_schema.py`
- Modify: `tests/test_workflow_fixed_test_reader21_backup_authority.py`
- Modify: `tests/test_workflow_fixed_test_backup_offline_validator.py`
- Modify: `docs/development/agent-workbench/README.md`
- Modify: `docs/development/agent-workbench/references.md`
- Modify: `docs/development/agent-workbench/delivery.md`

**Interfaces:**
- Consumes: reader-22 closure table and existing plain/encrypted backup/restore freeze/quarantine path.
- Produces: bounded closure row validation and restoration with bytes/digest/size/FK/source-receipt preservation; no resume/release/settlement.

- [ ] **Step 1: Extend offline validators.** Validate every closure row against its journal/provenance/command parent, canonical bytes, digest, size, publication state, and bounded row count; reject orphan, duplicate, unknown-scope, and tampered rows.

- [ ] **Step 2: Extend restore quarantine.** Preserve closure bytes/digest/size and source receipt digest exactly; when restored, keep command/run/budget/capability/writer occupancy frozen or unknown and never convert closure evidence into terminal execution or settlement authority.

- [ ] **Step 3: Add plain/encrypted backup tests.** Cover round-trip equality, tampered closure bytes/digest/size, missing FK parent, reader-21 rejection, and restored unknown occupancy.

- [ ] **Step 4: Update development docs.** Record the new reader-22 table, transaction order, replay/unknown semantics, fresh verification counts, and the unchanged settlement/Node/Linux/release REDs. Include the TaroBird comparison rationale: durable receipts/outbox and relay boundaries are persisted only at owned authority boundaries; UI/DTO/process exit remains non-authoritative.

- [ ] **Step 5: Run the verification gate.**

  ```bash
  PYTHONPATH=.:tests python3 -m pytest -q -p no:cacheprovider \
    tests/test_workflow_fixed_test_receipt_provenance.py \
    tests/test_workflow_fixed_test_closure_sql_reader.py \
    tests/test_workflow_fixed_test_schema.py \
    tests/test_workflow_fixed_test_reader21_backup_authority.py \
    tests/test_workflow_fixed_test_backup_offline_validator.py \
    tests/test_workflow_fixed_test_settlement_writer.py \
    tests/test_workflow_fixed_test_settlement_authority.py --tb=short
  python3 -m compileall -q hub fleet_core tools tests
  git diff --check
  ```

- [ ] **Step 6: Commit the docs/backup slice.**

  ```bash
  git add hub/infrastructure/platform_backup.py hub/infrastructure/workflow_fixed_test_schema.py \
    tests/test_workflow_fixed_test_reader21_backup_authority.py \
    tests/test_workflow_fixed_test_backup_offline_validator.py \
    docs/development/agent-workbench/README.md \
    docs/development/agent-workbench/references.md \
    docs/development/agent-workbench/delivery.md
  git commit -m "docs: record reader-22 closure persistence evidence"
  ```

## Self-review checklist

- Spec coverage: same-writer atomic persistence, bounded canonical closure, exact replay, unknown occupancy, reader-21 fence, reader-22 migration, SQL reader, backup/restore, and documentation each have a task.
- No production settlement positive path is added; the intentional RED remains required.
- No task relies on a DTO, ArtifactStore row, NodeJournal success, process exit, or UI state as physical-stop authority.
- Every task has exact files, interfaces, tests, commands, and a commit boundary.
