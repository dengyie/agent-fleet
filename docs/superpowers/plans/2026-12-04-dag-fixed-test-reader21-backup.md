# DAG fixed-test reader-21, migration and whole-pair backup plan

Status: **bounded reader-21 aggregate-observer checkpoint; no execution or
release gate is enabled** (2026-12-04).

The fixed-test leaf inspector currently validates the optional
`workflow_fixed_test_schema_meta`, `workflow_fixed_test_contexts` and physical
index declarations. It intentionally does not approve the parent workflow
reader, aggregate execution inventory, migration, or backup. A valid leaf can
therefore coexist with a parent marker that still rejects reader 21.

## Current reader-21 checkpoint

`read_reader21_aggregate()` is a read-only **first-admission intent observer**.
It consumes the caller-owned workflow SQLite connection and an already-open
transaction. Its supported envelope is deliberately narrow:

- the parent reader marker is 21 and the complete reader-21 leaf catalog is
  present;
- one workflow contains exactly one validation step, generation 1, with an
  external code-revision source, no DAG predecessors and no producer pins;
- the step and workflow are still at the first-admission revision, the step is
  `dispatching`, the dispatch is still `intent`, the fixed-test command is
  absent, and no fixed-test terminal proof or receipt provenance exists;
- root and child budgets remain reserved with zero charges, the capability
  reservation remains held, and the isolated-writer lease remains held;
- the supplied `RegisteredNodeInputs` value is rebuilt and structurally
  checked in the same caller transaction. Its owner, workspace, node, sole
  source alias and `.tar` suffix must agree with the immutable context and the
  supplied DTO. This checks the caller value's shape and scope; it does not
  authenticate the earlier `artifact.receive` command, outbox row, signature,
  or result.

The receive receipt embedded in the source DTO is treated as context data, not
as authenticated receive authority. A later command/receive/terminal consumer
must validate the complete original command and receipt chain. Likewise, the
registration DTO is checked for canonical form and its digest is associated
with the context, but `sandbox_registration_digest` is not backed by a
persistent registration authority in this checkpoint. A qualification digest
is retained as a context link; this observer does not qualify Linux or prove
physical resource identity. Do not describe this checkpoint as a full
execution reader, receipt consumer, migration gate, or release gate.

## Authority boundaries

Any later execution or terminal consumer must read the original database in
one bounded snapshot and validate all of the following before returning an
execution-capable aggregate view:

1. The parent workflow marker, every optional DAG/routing/isolation/preparation
   declaration, and the exact fixed-test leaf catalog are present and mutually
   compatible.
2. Every workflow generation, root/child budget, dispatch, capability hold and
   writer lease is in the same owner/workspace/definition scope. Missing or
   extra associations, malformed rows, unknown settlement and over-limit
   inventory fail closed.
3. Each fixed-test context has canonical snapshots and matching digests, an
   exact dispatch token and command identity, qualification/physical-resource
   links, source publication links, a complete authenticated source receive,
   and (when terminal) a complete authenticated proof. A caller DTO, a signed
   input receive, or a leaf row alone is not terminal authority.
4. Reader-21 remains read-only. It must not install DDL, advance the parent
   marker, release a hold, synthesize a zero event, or authorize Node execution.

## Migration contract

Migration is an explicit, separately gated operation. Before any DDL it must
freeze publication, obtain an original writer lock, recheck the complete
catalog, create a whole database plus ArtifactStore backup pair, and verify the
backup. It may install the exact reader-21 declarations only after that
prebackup succeeds. Any DDL, index, marker, foreign-key, backup or concurrent
writer failure rolls back the entire migration and leaves the pre-migration
catalog and marker unchanged. A false gate performs inspection only and does
not create tables.

## Whole-pair backup and restore contract

The backup envelope must include the database and every referenced artifact
publication. Validation covers schema marker, reader-21 leaf rows, all original
workflow associations, artifact hashes/sizes, and command/outbox/publication
links. Partial leaf rows, fake terminal proof, missing source bundle, unknown
settlement, corrupt digest, symlink/path escape, or a database/artifact pair
from different snapshots must be rejected before publishing a backup.

Restore stages and validates the complete pair, then publishes atomically. The
restored workflow is frozen; it retains live/unknown occupancy and terminal
history, and does not resume a command, Node process, lease or provider. Any
validation or publish failure leaves the destination absent and the source
backup unchanged.

## Current characterization and required GREEN matrix

`tests/test_workflow_fixed_test_reader21_aggregate.py` exercises the bounded
first-admission observer and its rejected scope/drift cases.
`tests/test_workflow_fixed_test_reader21_candidate.py` checks the real
migration and first-admission seam; `tests/test_workflow_fixed_test_reader21_backup_authority.py`
checks parent/leaf marker compatibility and whole-pair prebackup behavior.
These focused tests characterize only the listed boundaries. They do not prove
the later complete execution/receipt consumer, Linux qualification, physical
stop, migration release acceptance, or production backup/restore gate. Do not
weaken the parent reader or treat this checkpoint as a release gate.

Verification checkpoint (2026-12-04):

```sh
PYTHONPATH=.:tests python3 -m pytest \
  tests/test_workflow_fixed_test_reader21_aggregate.py \
  tests/test_workflow_fixed_test_reader21_candidate.py \
  tests/test_workflow_fixed_test_reader21_backup_authority.py -q --tb=short
```

Result: **26 passed**. The aggregate module contributes 20 cases, including
rejection of extra input aliases and malformed caller-supplied input DTOs.
`ruff check` and `python3 -m py_compile` passed for the aggregate reader and its
test module; all three checkpoint files were verified as UTF-8 without a BOM.
These checks cover the first-admission observer boundary above, not the future
GREEN requirements below.

Before any gate can open, add GREEN coverage for:

- complete reader-21 catalog and aggregate history closure;
- missing/extra/unknown/partial leaf declarations;
- migration false-gate, prebackup failure, DDL/index/FK failure and concurrent
  writer recheck with byte-for-byte rollback;
- backup rejection for corrupt context/proof/publication, fake zero, missing
  artifact, mismatched pair and unsafe paths;
- frozen restore, idempotent inspection, retained unknown occupancy and no
  automatic command/provider/Node restart.

The current macOS fixture proves only local SQLite validation. It is not
independent Linux qualification, physical stop evidence, or production release
acceptance.
