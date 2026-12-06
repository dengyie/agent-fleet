# DAG Fixed-Test Authenticated Closure Reader Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a pure Hub consumer seam that validates canonical schema-1 or authority-issued schema-2 physical-closure envelopes against the already authenticated receipt, admitted context, and terminal proof without pretending the current receipt schema persists closure bytes.

**Architecture:** The reader accepts caller-owned, bounded closure rows that were obtained from a future original receipt transaction; exactly one row is required. It revalidates the existing receipt/proof/context identity and the closure bytes/digest/size, returning an immutable observation containing the parsed closure and exact association facts. Schema 2 additionally requires the exact authority-issued envelope and a caller-owned retained authority to rebind the facts object by identity; issuer provenance and wire bytes never recover authority. It performs no SQL, writes, authentication I/O, settlement, release, or gate changes. A caller may supply prior closure digests from an authoritative future persistence surface; the pure reader rejects a matching digest as replay.

**Tech Stack:** Python frozen slots dataclasses, existing workflow codecs, SHA-256, pytest.

## Global Constraints

- Do not modify `workflow_fixed_test_receipt.py`, schemas, settlement writer, Node, Linux controller, coordinator, or gate wiring.
- The existing `platform_node_journal_receipts` schema has no safe closure bytes/digest/size columns; do not invent or write one.
- Receipt authentication remains the responsibility of `read_authenticated_fixed_test_receipt`; this seam accepts its returned receipt as an input precondition and never upgrades a DTO or Boolean into authority.
- Missing, unknown, duplicate, replayed, corrupt, noncanonical, or identity-conflicting closure input fails closed.
- No returned object contains `settlement_authorized`, `physical_stop_authority=True`, or an execution permission.
- Keep the existing settlement authority RED unchanged.
- Schema-1 closure rows remain compatible; schema-2 rows fail closed without an exact retained authority.

---

### Task 1: Pure reader input and observation

**Files:**
- Create: `hub/infrastructure/workflow_fixed_test_closure.py`
- Test: `tests/test_workflow_fixed_test_closure_reader.py`

**Interfaces:**
- Consumes: `DagFixedTestJournalReceipt`, `DagAdmittedTestContext`, `DagFixedTestTerminalProof`, and the existing closure codec.
- Produces: `FixedTestClosureSnapshot`, `AuthenticatedFixedTestClosureInput`, `FixedTestClosureAuthorityObservation`, `read_authenticated_fixed_test_closure`.

- [ ] **Step 1: Write tests for exact association and row cardinality**
- [ ] **Step 2: Implement bounded immutable input DTOs and exact identity checks**
- [ ] **Step 3: Return observation with closure, digests, and scope; omit authorization fields**
- [ ] **Step 4: Run focused reader tests**

### Task 2: Corruption/replay regression matrix

**Files:**
- Modify: `tests/test_workflow_fixed_test_closure_reader.py`

- [ ] **Step 1: Test missing/duplicate/unknown rows and prior-digest replay**
- [ ] **Step 2: Test digest, size, canonical bytes, receipt, proof, context, boot/resource/qualification, recipe, and result conflicts**
- [ ] **Step 3: Test reader has no SQL or filesystem side effects**
- [ ] **Step 4: Run reader plus closure codec/proof/settlement RED tests**

### Task 3: Record future persistence wiring

**Files:**
- Modify: `docs/superpowers/plans/2026-12-05-dag-fixed-test-closure-reader.md`

- [ ] **Step 1: Record required future source columns and original receipt transaction binding**
- [ ] **Step 2: Record that the settlement reader must call this seam only after authenticated receipt re-read**
- [ ] **Step 3: Record fresh evidence and retained settlement RED**

## Implementation evidence (2026-12-05)

- [x] `FixedTestClosureAuthorityObservation` contains only authenticated-input
  and identity-validation facts; it has no settlement or execution authorization
  field.
- [x] `_validate_input()` re-runs `__post_init__()` on the receipt, terminal
  proof, admitted context, and every closure snapshot. Frozen DTOs mutated with
  `object.__setattr__` therefore fail closed as
  `workflow_fixed_test_closure_input_invalid`.
- [x] Added `tests/test_workflow_fixed_test_closure_reader.py`, covering matching
  identity, missing/duplicate/replayed rows, corrupted and noncanonical bytes,
  digest/size conflicts, receipt/proof/context/qualification conflicts,
  terminal-state restrictions, nested DTO forgery, and no SQL/filesystem I/O.
- [x] Focused reader suite: `18 passed`.
- [x] Combined closure/proof/reader/settlement-authority suites: `144 passed,
  1 failed`; the single failure is the intentional existing RED
  `dag_fixed_test_settlement_unavailable` in
  `test_schema2_terminal_receipt_settles_zero_on_original_writer`.
- [x] `py_compile` and `git diff --check` pass.

### Future persistence wiring

The future original authenticated receipt transaction must persist closure bytes,
closure digest, closure size, and source receipt digest together. The adapter
must reject zero or multiple rows, read the authenticated receipt again, and
then construct `AuthenticatedFixedTestClosureInput` for this pure reader. The
settlement reader may consume the resulting observation only after that
transaction-bound receipt re-read. This slice deliberately adds no schema
columns and does not modify the receipt writer or settlement writer.

## Schema-2 authority-bound follow-up (2026-12-06)

- [x] Add optional `closure_authority` and `authority_issued_closure` inputs to
  `AuthenticatedFixedTestClosureInput`; keep the existing positional schema-1
  constructor compatible.
- [x] Parse schema-2 canonical bytes before reading the closure body, compare
  the caller-supplied issued object to the persisted bytes, and call
  `validate_authority_issued_closure()` with the original retained authority.
- [x] Return `closure_schema_version=2` and issuer provenance as descriptive
  observation fields only; do not add settlement or execution authorization.
- [x] Add regressions for positive retained rebind, reparsed facts, missing
  authority, issuer drift, unknown fields, pretty JSON, and duplicate keys.
- [x] Fresh schema-2 reader suite: **24 passed**. Combined closure,
  publication, reader, settlement and Node-claim selection: **243 passed**;
  the four full-chain RED probes remain real and are recorded in the delivery
  table.
