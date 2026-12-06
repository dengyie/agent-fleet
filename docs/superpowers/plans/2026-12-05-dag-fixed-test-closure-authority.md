# DAG Fixed-Test Authority-Issued Closure Contract

> Status: pure contract checkpoint, 2026-12-05. This slice freezes a
> schema-2 authority boundary; it does not enable a Node provider, Linux
> qualification, terminal receipt, ArtifactStore publication, settlement, or
> physical release.

## Goal

Make the physical closure envelope carry issuer provenance and require the
exact retained controller authority at the producer and consumer boundary.
Serialized facts, matching SHA-256 values, a terminal proof, an ArtifactStore
row, or a copied controller DTO must not be sufficient to create or consume a
schema-2 closure.

## Delivered contract

`fleet_core.workflow.dag_fixed_test_closure` now provides:

- `DagFixedTestClosureIssuerProvenance`, a bounded versioned issuer identity;
- `RetainedFixedTestClosureAuthority`, a caller-owned protocol that issues
  closure facts and authenticates the exact facts object by identity;
- `DagFixedTestAuthorityIssuedClosure`, a schema-2 wrapper around the existing
  command/context/dispatch/Node boot/physical resource/qualification/result
  closure fields;
- `from_retained_authority()`, which obtains facts from the retained authority
  and immediately asks that same authority to authenticate the returned object;
- `validate_authority_issued_closure()`, which requires the original retained
  authority again before a parsed wire value can cross the consumer boundary.

The schema-1 `DagFixedTestPhysicalClosure` and codec remain available for the
existing pure characterization matrix. The schema-2 codec is canonical and
bounded, but parsing it only reconstructs values; parsing alone never restores
controller authority.

## Required invariants

1. The provider must call the original retained controller after it has
   independently confirmed physical closure.
2. The authority must retain the exact `DagFixedTestPhysicalClosureFacts`
   object it returns. A shallow copy, reparsed payload, equal DTO, changed boot,
   changed resource identity, or changed closure must be rejected.
3. The issuer provenance must match the authority currently consuming the
   closure. Issuer digest fields are identifiers and do not become authority
   merely because they are valid hex strings.
4. The schema-2 value remains a claim. It does not itself authenticate a
   NodeJournal receipt, source publication, Linux namespace, process stop,
   provider usage, budget, or settlement.
5. All existing Node execution REDs remain real. No provider gate or
   `_supported_controller()` path may be enabled by this contract.

## Verification

Focused verification:

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
  tests/test_dag_fixed_test_physical_closure.py \
  -q -p no:cacheprovider --tb=short
```

Result for this checkpoint: **32 passed**. `py_compile` and `git diff --check`
also pass. These are pure in-memory contract tests and are not Linux
qualification evidence.

## Next composition gate

The next Node slice must supply a real retained controller implementation that
can produce `SandboxSlotObservation`, preserve the issuer/facts object through
execution and publication, and bind the resulting schema-2 envelope to the
authenticated NodeJournal receipt. At this dated pure-contract checkpoint,
closure publication and same-writer settlement remained unavailable and
occupancy stayed held on unknown outcomes. The current integrated AF-3
reader-24 settlement/control matrix is recorded in the root stage summary
(**109 passed**); real Linux physical-stop/no-start authority and production
release remain open.
