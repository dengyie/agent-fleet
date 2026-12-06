# Node fixed-test terminal closure publication plan

**Goal:** Publish the retained controller's exact canonical physical-closure
bytes as one scoped immutable ArtifactStore artifact, while retaining unknown
occupancy whenever the publication cannot be proved complete.

## Contract

`RetainedClosurePublication` carries the exact owner/workspace scope, bounded
canonical closure bytes, an original provider authority object, a caller-owned
publication transaction guard and an explicit staging directory. The
`RetainedClosureAuthority.assert_owns_closure()` call is the provider's seam
for binding those bytes to the original retained controller, command, boot and
closure observation. The publisher does not reconstruct or authenticate that
authority from DTOs or digests.

When explicitly enabled, `TerminalClosurePublisher` uses the existing
content-addressed `ArtifactStore.put_stream()` and `mark_ready()` APIs with a
deterministic closure artifact id. It rereads the scoped artifact and checks
the exact canonical bytes, SHA-256, size, manifest scope, content type and
closure provenance. Same bytes are idempotent through the existing store;
different or corrupted bytes fail closed.

The returned `TerminalClosurePublication` contains only `published` or
`unknown`, always retains occupancy, and never contains a terminal proof or a
settlement/execution authorization field. The default-disabled publisher does
no ArtifactStore I/O.

## Failure and authority boundaries

- Missing transaction or original retained authority is unknown before store
  I/O.
- Store failures, transaction drift, manifest mismatch, byte mismatch and
  reread failure return `unknown` with `occupancy_retained=True`.
- Canonical closure parsing happens before publication. Synthetic or copied
  closure DTOs cannot become authority merely because their bytes and digest
  are structurally valid; the original authority callback must accept the
  exact bytes.
- Publication does not assemble `DagFixedTestTerminalProof`, finish the
  NodeJournal row, settle budgets, release a controller, or enable production
  execution.

## Evidence — 2026-12-05

- `tests/test_workflow_fixed_test_closure_publication.py`: **8 passed**.
  Coverage includes default-off no-I/O behavior, exact scoped reference and
  bytes, same-byte idempotency, mismatched bytes, missing authority/transaction,
  store failure with retained unknown occupancy, and forged scope/capture
  values.
- The focused implementation uses no SQL and does not touch the NodeJournal
  or schema-2 provider fence. It is ready for a future provider adapter to
  call after the retained controller has issued the closure bytes and before
  assembling a completed terminal result.

## Schema-2 retained issuance integration

The additive schema-2 contract is not accepted by the original schema-1-only
publisher. Root owns this integration; the closure contract worker owns the
shared issuer types and codec. Neither integration enables a provider or gate.

- [x] Add a failing publisher case using an authority-issued schema-2 closure,
  its exact issued object and terminal proof. The existing schema-1 constructor
  remains compatible.
- [x] Extend `RetainedClosurePublication` with optional `issued_closure` and
  `terminal_proof` fields. Schema 2 requires both exact typed values, canonical
  byte equality and terminal identity validation; schema 1 rejects these fields.
- [x] Before ArtifactStore I/O, require both byte ownership and retained facts
  ownership on the same authority. Revalidate the request, transaction and both
  ownership checks after the scoped read and before returning `published`.
- [x] Reject wire-reparsed facts, copied facts, forged issuer/proof, missing
  authority, and revocation during store I/O. Every failure retains occupancy;
  a partially written artifact never becomes a terminal result.
- [x] Independently run publication, closure, Hub reader/settlement, Node claim
  and legacy artifact regressions. Record exact counts, Ruff, syntax, encoding
  and diff evidence, then commit only the reviewed owned scope.

Evidence for this checkpoint: publisher/closure/reader/settlement/Node-claim
selection **243 passed**; the four full-chain RED probes remain intentionally
real (`4 failed`) because the concrete provider, physical Linux qualification,
lookup-only recovery consumer and same-writer settlement projector are still
not connected.
