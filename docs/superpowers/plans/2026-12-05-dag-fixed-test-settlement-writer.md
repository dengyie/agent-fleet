# DAG Fixed-Test Settlement Writer Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a same-connection settlement writer that can project an authenticated, completed, zero-provider-usage fixed-test receipt into the original child and root budget rows while failing closed and retaining occupancy for every incomplete or conflicting authority.

**Historical status correction (2026-12-05; superseded by the 2026-12-06 root stage summary):** The original receipt/closure persistence exists in `5cd94abe`; issuer-envelope/SQL/backup compatibility and durable qualification/admission were then committed in `d9abdc64`. At that checkpoint the settlement implementation was unavailable and the positive probe failed with `dag_fixed_test_settlement_reader21_required` → `dag_fixed_test_settlement_unavailable`; the existing negative/transaction tests did not prove positive settlement. The earlier proposal to let a `test-fixture-v1` marker authorize production settlement was withdrawn: fixtures must exercise the original authenticated provenance writers and cannot install authority by directly setting a boolean or marker. Current root evidence now covers authenticated reader-24 settlement, terminal proof persistence, released-history validation and same-resource next-workflow admission; the AF-3 five-file selection is **109 passed in 266.27s**. The full physical-stop/L3/L4 and production release gates remain unproven.

**Architecture:** The writer receives the caller-owned original SQLite transaction and never opens a connection, filesystem handle, provider client, or artifact store. It composes `FixedTestSettlementAuthorityReader` with the closure reader, validates durable receipt-bound closure and issuer provenance, rechecks exact child/root budget projections and zero-usage lineage, and then performs one idempotent child/root projection plus occupancy release inside the caller's transaction. An authenticated Node observation must be associated with an explicitly trusted sandbox registration, retained-controller issuer, credential generation and exact result. Provider-zero evidence must come from the original usage authority. Both provenance chains require real producers and durable replay identities before settlement can succeed.

**Tech Stack:** Python 3, SQLite transactions, frozen dataclasses, pytest.

## Global Constraints

- Consume only the original caller-owned writer transaction; never create a second SQLite connection or transaction.
- Do not enable production gates or modify Linux controller, Node runtime, coordinator, Hub gate, or existing intentional RED tests.
- Do not infer physical stop from process exit, terminal booleans, artifact existence, parser success, empty usage rows, or stored terminal proof artifacts.
- Missing, unknown, failed, replayed, conflicting, unpublished, usage-ambiguous, budget-drifting, or transaction-failed evidence must fail closed and preserve occupancy.
- Child and root settlement must write exact zero tokens and zero requests only after the full original authority chain is proven.
- All source, tests, and documentation are UTF-8 without BOM.

## File Map

- Create: `docs/superpowers/plans/2026-12-05-dag-fixed-test-settlement-writer.md` — this implementation contract and execution checklist.
- Modify: `hub/infrastructure/workflow_fixed_test_settlement.py` — same-writer authority composition and atomic projector.
- Create: `tests/test_workflow_fixed_test_settlement_writer.py` — RED/GREEN tests for authority, projection, idempotency, rollback, and occupancy retention.
- Related prerequisite owners: `hub/infrastructure/workflow_fixed_test_settlement_reader.py`, authenticated Node receipt, qualification registration and explicit backup-gated lineage migration. Review their durable provenance contract before extending this writer; the writer remains unavailable while that authority is absent.

## Authority Contract

The writer accepts `FixedTestSettlementRequest` and a caller-owned `sqlite3.Connection` in an active transaction. It must first validate the request and connection, then call `FixedTestSettlementAuthorityReader.read_in_writer`. The reader's authenticated receipt, context, budget, capability, lease, dispatch, root, run, and provider-row observations are the only database facts eligible for projection. `request.evidence` is a consistency claim and must never replace a database read.

The writer may proceed only when all of the following are true:

1. The reader returns a `succeeded` authenticated `DagFixedTestJournalReceipt` for the exact request command/context.
2. A unique closure publication row exists in the original schema-2 writer database. The row contains complete canonical issuer-envelope bytes, digest, size, source receipt digest and command/context identity. Recomputed bytes/digests must match the authenticated terminal result's closure artifact. The original provenance writer must also bind the issuer to the trusted sandbox registration and authenticated Node credential generation. A parsed envelope or marker alone never proves physical stop or publication.
3. Closure identity, proof digest, receipt digest, context digest, node boot, physical resource, qualification, and dispatch token match the authenticated context and receipt. The stored terminal proof remains supporting lineage; it does not itself prove physical stop.
4. The exact child reservation is `reserved`, has reserved tokens/requests equal to zero, has no child request id, and has null charged counters. The exact root reservation is `reserved`, has zero charged counters, and its aggregate limits match the graph projection. Any existing settled row is accepted only as a replay of the same already-applied zero projection.
5. Capability and writer lease are held for the exact node/resource and dispatch token. Provider usage tables exist, contain no contradictory event or pending reservation for the fixed-test command lineage, and an immutable zero-usage record issued by the original usage authority is bound to the same command/result/receipt. Empty tables alone are insufficient.
6. No Run, provider usage, duplicate closure, prior closure digest, or other child execution footprint exists.

On success, the writer updates child and root budget settlement/charged fields to `settled/0/0`, records the bounded settlement lineage marker, and releases capability and writer lease with the closure digest as release evidence in the same transaction. It returns `FixedTestSettlementResult(child_settlement="settled", child_tokens=0, child_requests=0, root_settlement="settled", execution_authorized=False)`. A repeated identical call returns the same result without increasing revision or creating duplicate lineage. Any non-identical replay, missing authority, SQL error, or injected write failure raises a bounded settlement error; the caller's transaction remains usable and all occupancy remains held after rollback.

### Task 1: Write the RED contract suite

**Files:**

- Create: `tests/test_workflow_fixed_test_settlement_writer.py`

**Interfaces:**

- Consumes: existing `_receipt_candidate`, schema migration fixtures, and `FixedTestSettlementWriter` public API selected in Task 2.
- Produces: executable tests defining the only accepted success fixture and all fail-closed cases.

- [ ] **Step 1: Build the fixture through original authenticated authority operations.**

  Use explicit migrated schema, original administrator registration, Node credential authentication, original dispatch/first claim, retained-controller result/closure publication and usage-authority lineage producers. Receive and persist the evidence through the original transaction. No test-only table, authority marker, synthetic Run or direct positive authority flag is permitted. Local controller fixtures prove plumbing only; real Linux qualification remains a separate L3 requirement.

- [ ] **Step 2: Add the success assertion.**

  Start `BEGIN IMMEDIATE`, call `settle_in_writer`, assert the exact result, query child/root rows for `('settled',0,0)`, verify capability and writer lease release evidence equals the closure digest, and commit only after all assertions.

- [ ] **Step 3: Add fail-closed parameterized mutations.**

  Cover missing/unknown/failed receipt, missing/duplicate/mismatched closure, unverified publication, absent physical-stop marker, nonzero or unknown usage, existing Run/usage row, child/root budget drift, held-state drift, and context/proof/receipt identity conflicts. Each case must assert a bounded error and verify child/root/capability/lease occupancy is unchanged.

- [ ] **Step 4: Add idempotency and rollback tests.**

  Call the same settled request twice and assert no duplicate marker and stable rows. Inject a failure during the writer mutation, roll back the caller transaction, and assert all occupancy is retained. Verify the writer rejects a connection without an active transaction, a read-only transaction, an attached database, and a connection bound to another database.

- [ ] **Step 5: Run the focused suite and record the expected RED.**

  Run:

  ```sh
  PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:tests python3 -m pytest -q -p no:cacheprovider --tb=short tests/test_workflow_fixed_test_settlement_writer.py
  ```

  Expected before implementation: the success test fails with the bounded unavailable error; all fail-closed tests remain meaningful and must not be xfailed.

### Task 2: Implement the same-writer projector

**Files:**

- Modify: `hub/infrastructure/workflow_fixed_test_settlement.py`

**Interfaces:**

- Consumes: `FixedTestSettlementAuthorityReader.read_in_writer`, `read_authenticated_fixed_test_closure`, and immutable closure/stop/zero lineage persisted by their original authenticated provenance writers.
- Produces: `WorkflowFixedTestSettlement.settle_in_writer(connection, request, now) -> FixedTestSettlementResult`.

- [ ] **Step 1: Validate input and transaction identity.**

  Require exact DTO types, finite bounded `now`, active transaction, `PRAGMA foreign_keys=1`, `PRAGMA query_only=0`, only `main`, and repository path equality. Reject `enabled=False` with the existing configuration error. Never call `repository.transaction`.

- [ ] **Step 2: Re-read and validate all immutable authority facts.**

  Invoke the authority reader in the same connection. Validate evidence against the returned receipt and context, then read exactly one closure publication and the authenticated stop/zero lineage by command id and receipt digest. Recompute full-envelope digest/size and verify exact issuer, credential, registration and original result identity. Reject duplicates, missing rows, stale receipt digests, revoked or contradictory provenance, and any absent authority with a bounded code.

- [ ] **Step 3: Validate exact budget projection and occupancy.**

  Require child and root rows in `reserved` state with zero reservation/charge values and exact graph limits. Treat an already settled zero child/root with matching release evidence and lineage as an idempotent replay. Reject all partial or drifting states before any mutation.

- [ ] **Step 4: Apply one atomic projection.**

  Insert the unique settlement lineage row, update child/root settlement and charged fields, set the budget check inactive, release capability and writer lease with the closure digest, and append the existing workflow event only when a state transition occurred. Every mutation must be scoped by the complete owner/workspace/workflow/step/generation key and guarded by expected prior values.

- [ ] **Step 5: Convert SQLite failures to bounded errors without swallowing rollback.**

  Raise `WorkflowFixedTestSettlementError("dag_fixed_test_settlement_store")` for SQL failures. Do not commit or rollback the caller transaction. Let the caller's transaction context roll back the entire projection, preserving occupancy.

- [ ] **Step 6: Run the focused suite and the existing settlement suites.**

  Run the commands in the verification section below. Fix only implementation defects exposed by the tests; preserve existing observation-only tests and their intentional non-authorizing assertions.

### Task 3: Review and commit the slice

**Files:**

- Review: `hub/infrastructure/workflow_fixed_test_settlement.py`
- Review: `tests/test_workflow_fixed_test_settlement_writer.py`
- Review: `docs/superpowers/plans/2026-12-05-dag-fixed-test-settlement-writer.md`

- [ ] **Step 1: Check the plan against the contract.**

  Confirm every failure condition preserves occupancy, no external I/O occurs, no production gate changes, and no existing intentional RED is modified.

- [ ] **Step 2: Run final verification.**

  ```sh
  PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:tests python3 -m pytest -q -p no:cacheprovider --tb=short tests/test_workflow_fixed_test_settlement_writer.py
  PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:tests python3 -m pytest -q -p no:cacheprovider --tb=short tests/test_workflow_fixed_test_settlement.py tests/test_workflow_fixed_test_settlement_authority.py tests/test_workflow_fixed_test_settlement_reader.py tests/test_workflow_fixed_test_settlement_closure.py tests/test_workflow_fixed_test_closure_reader.py
  python3 -m py_compile hub/infrastructure/workflow_fixed_test_settlement.py tests/test_workflow_fixed_test_settlement_writer.py
  git diff --check
  git status --short --branch
  ```

- [ ] **Step 3: Commit only this slice.**

  ```sh
  git add hub/infrastructure/workflow_fixed_test_settlement.py tests/test_workflow_fixed_test_settlement_writer.py docs/superpowers/plans/2026-12-05-dag-fixed-test-settlement-writer.md
  git commit -m "feat: add fixed-test settlement writer"
  ```
