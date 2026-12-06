# Schema-2 Fixed-Test Historical Delivery Consumer

Status: **fail-closed schema-2 delivery consumer and authority reader; publication gate remains closed** (2026-12-04).

The existing `WorkflowDeliveryRepository` is intentionally v1-only: it requires
an ordinary `Run` lease and calls `_require_v1`. A fixed-test DAG publication
must use a dedicated context and retain the original `run_id=None` command
identity. This slice adds a typed, default-off boundary, an explicit
`prepare()`/`publish_in_writer()` seam, and a dedicated reader that rechecks
reader-21 context, the signed command, authenticated NodeJournal provenance,
historical source pins and ArtifactStore publication facts. It does not bypass
the v1 guard or synthesize a Run. The consumer remains fail-closed until the
complete original CommandRepository receipt path and publication projector are
available in production composition.

## Authority contract

A future `publish_in_writer()` must consume a caller-owned `BEGIN IMMEDIATE`
transaction and re-read all authority links before writing anything:

- exact owner/workspace/workflow/step/generation and reader-21 admitted context digest;
- the original fixed-test dispatch token, `tool.workflow.test` Command signature,
  canonical arguments, `run_id=None`, and authenticated terminal Node result;
- retained historical source revision, producer generation/output key, source
  bundle and publication envelope, subject digest, artifact owner/scope/hash/size;
- fixed-test report and JUnit outputs with immutable ArtifactStore manifests;
- result/evidence recipe, validator and terminal reason, including failed-test
  evidence without converting failure into success;
- idempotency by the original token/context/source/result digest. A duplicate
  same-byte receipt returns the original receipt; a different result or source
  generation is a conflict.

No missing, expired, unknown, cancelled, timed-out, malformed or unsigned
terminal state may publish. It leaves the admitted occupancy for reconciliation.
A late authenticated terminal receipt may be retried in a later writer attempt;
publication retry must never invoke pytest again.

## Transaction and I/O boundaries

ArtifactStore reads/writes, source extraction and report validation occur
outside the SQLite writer. The writer then rechecks immutable metadata and
performs the output/evidence/operation receipt projection atomically. It must
not open a nested connection, install DDL, attach databases, create TEMP
objects, call provider usage, or insert a synthetic Run/message/usage event.
Any failed output/evidence/event write rolls back the full caller transaction,
including caller prior writes only when the caller itself rolls back; the
consumer never commits or rolls back its caller.

## Required RED/GREEN matrix

Fresh focused command:

```sh
python3 -m pytest tests/test_workflow_fixed_test_delivery_authority.py -q --tb=short
```

Fresh result: `15 passed`. The suite covers the dedicated schema-2 delivery
authority, reader-21 context, signed `tool.workflow.test` command, authenticated
NodeJournal provenance, historical source/generation pins, ArtifactStore
barrier, HMAC prepared publication, duplicate replay, writer verification and
savepoint rollback. The old v1 delivery service still rejects schema-2 with
`workflow_schema_unsupported`; this is an intentional compatibility fence. No
positive execution or settlement claim is made while the production
receipt-writer/projector composition and physical stop authority remain absent.
Before enabling the gate, add
GREEN coverage for historical producer pin versus current head, malformed or
missing source publication, wrong artifact owner/hash/size, command/result/
boot/physical digest mismatch, failed test report, publication loss and
idempotent retry, duplicate different result, receipt loss/crash at every write,
concurrent writers, and unknown terminal occupancy. Existing v1 delivery tests
must stay unchanged and continue to reject schema-2 through `workflow_schema_unsupported`.
