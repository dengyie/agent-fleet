# Schema-2 Fixed-Test Atomic Settlement Consumer

Status: **contract and RED only; execution gate remains closed** (2026-12-04).

This plan defines the next safe vertical slice after first admission.  The
current branch has a pure zero-usage observation, a candidate-only aggregate
observer and a read-only settlement authority reader, but no authenticated
schema-2 terminal settlement projector.  The placeholder
`WorkflowFixedTestSettlement.settle_in_writer()` intentionally returns
`dag_fixed_test_settlement_unavailable` and performs no SQL.  The RED probe in
`tests/test_workflow_fixed_test_settlement_authority.py` must stay failing until
all authority links below are implemented.

## Authority contract

The consumer accepts a caller-owned `BEGIN IMMEDIATE` transaction on the
original Workflow database.  It must verify, in that one snapshot:

1. owner/workspace/workflow/step/generation and expected context digest;
2. reader-21 exact schema marker and complete fixed-test context row;
3. the original `tool.workflow.test` Command row, canonical arguments,
   signature, lease/terminal state, and authenticated terminal result;
4. the result's report and JUnit publication IDs, hashes, sizes, and immutable
   ArtifactStore receipt; the publication must be idempotent and bound to the
   same command/context;
5. NodeJournal terminal receipt, boot/physical-resource/qualification digests,
   and a physical stop proof covering the complete process/resource domain;
6. no provider usage event or reservation for the fixed-test command, and no
   synthetic `Run`, message, or provider request;
7. child budget `(reserved=0,0)` transitioning exactly once to
   `settled, charged=0,0`, followed by root projection from every historical
   child.  Root remains `reserved` while any child is live, and `unknown` when
   terminal history lacks complete authority; it becomes `settled` only when
   every historical child has exact settlement and no active dirty check.

A missing, malformed, expired, unknown, cancelled, timed-out, or otherwise
incomplete receipt is **not** zero usage.  It leaves the child/root occupancy
unchanged and keeps the existing dirty check active.  A late valid receipt is
processed idempotently in a later same-writer attempt; a duplicate receipt
cannot decrement a settled charge or release a different generation.

## Transaction and rollback invariants

- The caller connection is the only writer; no nested connection, implicit
  commit, DDL, ATTACH, TEMP namespace, or provider ledger write is allowed.
- Every child, root, capability hold, writer lease, context proof and workflow
  event update is one atomic unit.  Any denied write, FK error, digest mismatch,
  publication failure, or projector exception rolls the entire unit back while
  preserving caller prior writes.
- Settlement never releases a capability/physical lease until terminal stop and
  publication evidence are authenticated.  Lease expiry, queue expiry, missing
  receipt, and crash uncertainty retain occupancy.
- Fixed-test settlement does not call `UsageRepository.settle`, insert a fake
  zero `platform_usage_events` row, or create a `Run`.  Existing v1 provider
  behavior and missing-event `unknown` semantics remain unchanged.

## Implementation order

1. Add a same-connection Command/NodeJournal/publication reader with bounded
   canonical parsing and exact context binding; keep it read-only.
2. Add an original Workflow writer projector that settles one child only after
   the reader returns authenticated terminal/stop evidence.  Recompute root
   from all generations and retain unknown/dirty occupancy.
3. Add duplicate/late receipt replay and crash-point tests for every write,
   including caller rollback and concurrent writer serialization.
4. Add ArtifactStore whole-publication checks and reader-21 migration/backup
   coverage.  Restore defaults to frozen and never reinterprets a persisted
   qualification as live authority.
5. Wire the consumer behind an explicit default-off gate only after the full
   same-writer matrix and independent Linux physical qualification pass.

## Required RED/GREEN matrix

The RED test currently calls the future API with complete DTO facts and expects
exact zero child settlement.  It must remain a genuine failure while the
consumer is unavailable.  Before enabling the gate, add GREEN coverage for:

- missing/unknown/expired terminal receipt;
- bad command signature/args/context/boot/physical digest;
- fake proof stored in the leaf context;
- failed test with complete report (terminal settlement policy, still no
  provider usage);
- publication loss and idempotent retry;
- late receipt after a new admission (old generation remains pinned);
- dirty settled child, root overrun, sibling unknown and concurrent writers;
- denied provider admission and absence of fake zero usage events;
- every injected write failure and caller rollback.

Fresh baseline for the current pure seam remains:

```text
python3 -m pytest tests/test_workflow_fixed_test_settlement.py -q --tb=short
15 passed
```

The new authority test is intentionally RED until the above implementation is
complete.  This document does not authorize production composition or open the
DAG execution gate.
