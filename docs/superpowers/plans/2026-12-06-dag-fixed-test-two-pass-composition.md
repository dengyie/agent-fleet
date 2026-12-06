# DAG fixed-test two-pass result and closure composition

## Scope

This slice defines the pure in-memory boundary between a schema-2 fixed-test
result and its physical-closure artifact. It addresses the apparent cycle in
which a terminal proof needs a closure `ArtifactReference`, while the closure
envelope needs the result digest.

The result digest is computed from the canonical result payload before any
closure evidence exists. The closure envelope binds the command, context,
dispatch token, node boot, resource, qualification, and that digest. It does
not contain the terminal proof's `closure_evidence` list. Once the exact
closure envelope has been published, the returned artifact reference is used
to assemble the final terminal proof and `DagFixedTestResult`.

## Contract

`DagFixedTestResultFacts` is the proof-free first-pass value. It retains the
original `DagFixedTestRequest`, nested `RemoteTestResult`, command and argument
digests, and source revision digest. Its canonical payload is the same payload
used by `DagFixedTestResult.execution_result_digest`; changing result facts
changes the digest, while changing a provisional closure reference cannot.

`DagFixedTestProvisionalClosure` contains a provisional-only proof and the
schema-2 authority-issued closure. Its closure evidence is a deterministic
zero-sized `provisional-dag-fixed-test-closure-<result-digest>` marker. This
marker is never accepted as a final result artifact and is not a settlement or
execution authorization.

`compose_dag_fixed_test_result` accepts only a publication outcome with
`state="published"`, retained occupancy, a real artifact reference, the exact
closure digest, deterministic artifact id, closure digest as SHA-256, and the
canonical closure size. It rejects unknown publication, provisional references,
changed command/context/result digest, and mismatched artifacts. The returned
result passes the existing result encoder and request binding checks.

`DagFixedTestTwoPassComposer` provides a one-shot consumption guard. It marks
the publication boundary consumed before composition, so an unknown or
malformed first outcome cannot be retried through the same composer instance.

## Boundaries

This module performs no ArtifactStore I/O, provider operation, Linux process or
resource observation, NodeJournal read/write, settlement, or production gate
change. A caller remains responsible for obtaining the provisional closure from
the retained authority and for publishing its exact canonical bytes through the
existing publication boundary.

## Validation

The focused composition suite covers proof-free digest stability, changed
facts, exact retained facts identity, publication state and artifact identity,
unknown and provisional outcomes, command/context/result conflicts, canonical
result round-trip, and one-shot consumption. Existing fixed-test contract,
physical-closure, and publication suites remain compatible.
