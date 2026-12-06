# DAG Fixed-Test Settlement Closure Consumer

Status: **pure candidate observation only; settlement and execution gates remain closed** (2026-12-05).

## Purpose

This slice adds the smallest settlement-facing seam after the authenticated
closure reader. `observe_fixed_test_settlement_closure()` consumes the caller's
already authenticated receipt, admitted context, terminal proof, and one
closure snapshot through `read_authenticated_fixed_test_closure()`. It returns
an immutable candidate observation for a future same-writer projector.

The function performs no SQL, filesystem access, provider request, artifact
lookup, budget update, capability release, lease release, workflow event, or
Run creation. A structurally valid closure is not treated as physical-stop
authority or settlement authority. Missing, duplicate, replayed, terminal-state,
and identity-conflicting inputs fail closed. `settlement_authorized`,
`execution_authorized`, and `physical_stop_authority` are always literal
`False`; occupancy remains literal `True`.

## Authority boundary

The future adapter must read the original receipt and closure persistence rows
inside the original Workflow transaction before constructing
`AuthenticatedFixedTestClosureInput`. This slice does not add receipt schema
columns and does not read SQL or ArtifactStore files. The future projector
still must independently authenticate command receipt, publication, physical
stop proof, provider-usage absence, and whole-history child/root projection in
one caller-owned writer transaction. At the historical checkpoint for this pure
consumer slice (superseded by the current root stage summary), those
authorities did not exist and `WorkflowFixedTestSettlement.settle_in_writer()`
continued to raise `dag_fixed_test_settlement_unavailable`.

## Implementation evidence

- [x] Added `FixedTestSettlementClosureObservation` and
  `observe_fixed_test_settlement_closure()` in
  `hub/infrastructure/workflow_fixed_test_settlement.py`.
- [x] Revalidated `DagFixedTestUsageEvidence`, admitted context, receipt,
  terminal proof, and closure snapshot through the pure closure reader.
- [x] Bound the request scope/command/context and required the evidence proof
  digest to match the authenticated closure input proof.
- [x] Added missing/duplicate/replay/identity/unknown-terminal/no-I/O tests in
  `tests/test_workflow_fixed_test_settlement_closure.py`.
- [x] Focused suite: `7 passed`.
- [ ] Same-writer settlement projector: this pure slice intentionally recorded
  it as unavailable; the current integrated AF-3 reader-24 settlement matrix is
  tracked separately (**109 passed** across the five-file selection).

## Required next work

1. Persist closure bytes/digest/size/source receipt digest in an original
   authenticated receipt transaction, with exact one-row cardinality and
   replay fencing.
2. Add physical stop and publication verification from the retained Linux
   authority and ArtifactStore, preserving unknown occupancy on any failure.
3. Implement the child/root reader-21 projector with savepoint rollback,
   duplicate/late replay, concurrent writer, dirty sibling, and crash-point
   coverage. Only then consider an explicit development gate; production stays
   disabled until real Linux qualification and the full matrix pass.
