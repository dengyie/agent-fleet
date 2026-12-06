# Node closure publication lineage handoff

## Scope

This slice adds a durable, fail-closed association between one schema-2
fixed-test first claim and one closure publication outcome. It is deliberately
separate from the terminal receipt schema so existing receipt readers remain
compatible while the real provider caller is still unavailable.

The lineage binds the original command and DAG association to the execution
result digest and, when publication succeeds, the exact artifact id, SHA-256
and size. An unknown publication records an explicit replay fence with
occupancy retained. A source receipt digest can be attached when the future
provider has a trusted source handoff.

## Authority and transaction boundary

`NodeJournal.record_fixed_test_closure_lineage()` accepts only:

- the exact opaque `_FixedTestFirstClaim` minted by the same `NodeJournal`;
- a consumed claim whose command is still active in that journal;
- the current command execution fence held by the caller thread;
- a durable `running` command row with a valid schema-2 DAG side association;
- a canonical `DagFixedTestClosurePublicationLineage` whose command, context,
  binding, node boot, physical resource and qualification fields match that
  original side association.

The method inserts at most one row per command. An identical retry returns the
stored canonical value. Any changed field, malformed row, digest mismatch or
association drift fails closed. The read method is descriptive and rechecks
the same association; it does not create claims or authorize execution.

When a provider later calls `_finish_fixed_test_result()` with a successful
outcome, the journal re-parses the stored lineage and compares its
`execution_result_digest` with the exact verified result payload. A published
lineage cannot therefore be paired with a different result; an unknown
publication cannot be promoted to success through the handoff.

## Explicit non-authority

The lineage proves only durable publication association. It is not physical
stop evidence, a retained controller handle, a release capability, a usage
receipt, a zero-usage marker, a terminal proof, or a settlement authorization.
It does not enable the provider, Linux qualification, `_supported_controller`,
the Hub settlement projector, recovery replay, or any production gate. The
provider must still publish the exact authority-issued closure and then hand
the verified result to `_finish_fixed_test_result()` while the original fence
is held.

## Validation

Focused NodeJournal coverage verifies the pre-consumption/fence guard,
same-journal identity, one-shot replay and conflict rejection, canonical
readback, unknown publication occupancy, and the unchanged lookup-only
recovery behavior. The four full-chain RED probes remain required until a
real Linux provider, authenticated terminal receipt, Hub reader, settlement
and physical release path are connected.
