# Schema-2 DAG Fixed-Test Final Integration Audit

Status: **audit plan and dependency freeze only; execution gate remains closed** (2026-12-04).

Continuation: the [2026-12-05 coordinator authority audit](2026-12-05-dag-fixed-test-coordinator-authority-audit.md) reproduces the original integration RED, inventories the current writer/lease/Command authorities, corrects the historical reader-21/backup absence statement below, and specifies the minimum trusted registration/qualification and dedicated dispatch-store contracts required before production coordinator wiring.

This document is the Task 10 integration checklist for the complete fixed-test
release. It joins the existing admission, Node/Command, historical delivery,
settlement, control/recovery, reader-21/backup and Linux qualification plans
without creating a second scheduler or authority. A green unit or a typed DTO
is never evidence that the next authority has accepted the operation.

## End-to-end authority graph

The only supported future path is the following ordered chain. Every arrow is a
real persisted contract that must be re-read by the next authority:

```text
WorkflowCoordinator
  -> prepared schema-2 generation and authenticated input receipt
  -> same-writer WorkflowFixedTestAdmission
       (claim/revision/definition/RegisteredNodeInputs/capability/budget/lease)
  -> original dispatch row + signed tool.workflow.test Command/outbox
       (run_id=None, grant_id=None, manual_only, external binding)
  -> WorkflowDispatchService recovery/lookup
  -> NodeJournal first claim
       (command digest, args hash, context, boot, physical resource, qualification)
  -> independently qualified Linux sandbox + fixed recipe
  -> FixedTestRunner exactly once per command generation
  -> Node terminal result and physical stop proof
  -> authenticated Hub terminal receipt
  -> ArtifactStore source/report/JUnit publication, generation-pinned
  -> same-writer delivery/evidence projection
  -> child zero settlement and root projection
  -> control/recovery release only after no-start or complete physical stop proof
  -> reader-21 aggregate and whole-pair backup/restore
```

The coordinator may prepare inputs and reach `ready` while this chain is
unavailable. Admission may persist occupancy/context while returning
`execution_authorized=False`; that state is not a command grant. A signed
Command is an intent, an accepted transport state is not a terminal receipt,
and a typed terminal proof supplied by a caller is not NodeJournal or
ArtifactStore authority.

## Integration fixtures and acceptance cases

The first integration fixture is one fixed validation step with one external
`CodeRevisionReference`. The second fixture uses the same immutable source and
two independent ready validation steps. It must prove all of the following:

1. A single SQLite writer admits only one complete footprint and writes no
   Command, Run, provider usage or Node side effect before the dedicated
   dispatch consumer is enabled.
2. With `max_parallel=1`, one admitted/running child consumes the slot; a
   second ready child remains prepared or is rejected with the exact capacity
   reason. A released, authenticated terminal child frees the slot only after
   child/root settlement and resource stop are complete. `unknown`, `running`,
   `cancelling`, held and isolated history continue to occupy it.
3. With `max_parallel=2`, two independent children may be admitted only when
   both capability bindings, physical resources and full-history budget checks
   succeed. A third child is rejected atomically, with no partial dispatch,
   binding, lease, context or event rows.
4. A prior-code consumer pins the producer generation, output key, source
   bundle and publication subject. Advancing the producer current head,
   publishing equal bytes under another generation, or changing the source
   suffix must not change the admitted consumer input.
5. A failing pytest result still produces bounded report/JUnit evidence and a
   terminal outcome according to the fixed recipe; it never becomes a provider
   usage event or a successful child merely because the process exited.

## Required failure and recovery matrix

| Boundary | Injected failure | Required durable result |
|---|---|---|
| coordinator/preparation | stale claim, revision change, missing input, expired wait | no admission writes; prepared history remains inspectable |
| admission | capability conflict, budget overrun, max_parallel, physical alias conflict | caller transaction rolls back every occupancy row and prior admission intent |
| Command/outbox | signature/args/context mismatch, denied write, enqueue loss | no executable unbound command; original intent/unknown retained according to write point |
| Node first claim | boot/resource/qualification mismatch, duplicate token | claim rejected or original terminal replayed; runner call count remains one |
| runner/sandbox | launcher failure, timeout, test failure, process crash | terminal state is failure/unknown with bounded evidence; no automatic rerun; occupancy retained |
| terminal receipt | accepted/leased/queued only, missing/late/duplicate receipt | no settlement or release; late exact receipt is idempotent on original generation |
| ArtifactStore publication | report/JUnit missing, hash/size mismatch, publication loss | command result remains recoverable; retry uses same bytes and IDs; pytest is not rerun |
| settlement | provider event present, unknown usage, dirty sibling, root overrun | fixed child is not treated as zero; root remains reserved/unknown and occupancy stays held |
| control/recovery | cancel, pause/freeze, lease expiry, stop timeout, lost Node | no release without authenticated no-start or complete physical stop proof |
| migration/backup | partial DDL, marker mismatch, corrupt pair, restore crash | migration/restore rolls back; destination stays frozen and never auto-starts execution |
| concurrency | two coordinators, two Node workers, two usage writers | SQLite serialization yields one admission/claim/settlement; loser re-reads exact history |

Every row above requires an injected write failure at each write boundary and a
caller-owned rollback assertion. Tests must check Command/Run/provider event
counts, runner invocation count, root/child/capability/lease/context rows,
workflow revision/event sequence, and unknown occupancy after restart.

## Historical evidence and blockers — 2026-12-04 (superseded)

The current root evidence is recorded in [the 2026-12-06 stage summary](../../development/agent-workbench/references.md#2026-12-06-root-stage-summary). The RED list below is retained as the 2026-12-04 audit record; it does not describe the present coordinator terminal handoff.

The 2026-12-04 branch had green candidate/admission/review, schema/aggregate and
budget/pure-settlement slices, but the end-to-end chain is still blocked by
the real RED probes in the linked plans:

- Node dispatch and recovered `manual_only` lookup remain unavailable;
- historical delivery now has a dedicated fail-closed schema-2 authority reader and
  15 passing focused checks; the existing v1 route still rejects schema-2 and
  no production publication projector is enabled;
- settlement has no reader-21 aggregate/Usage projector consumer; the authority
  reader is read-only and settlement writer remains unavailable;
- control/recovery has no authenticated no-start or physical stop consumer;
- parent reader-21, migration and whole-pair backup are not installed;
- independent Linux namespace/network/source-tree/resource/stop qualification
  is not available on the current macOS host.

These were release blockers at that checkpoint, not reasons to weaken the RED tests. No `xfail`,
synthetic Run, fake zero usage event, lease-expiry release or fixture launcher
may be used to make Task 10 green.

Current root evidence supersedes the old RED list: positive coordinator terminal
handoff is L2; the core terminal/settlement/control regression is **158 passed in
368.99s**, and the independent AF-3 five-file selection is **109 passed in
266.27s**. Inbox state_changes/dispatch observation, same ArtifactStore and
registration-digest binding, full failure/recovery coverage, real Linux
qualification, and L3/L4 release evidence remain open.

## Gate decision procedure

Task 10 may only be marked complete after all of Tasks 1–9 have fresh evidence
in one run: same-writer admission, original Command/Node consumer, fixed runner,
authenticated terminal receipt, generation-pinned ArtifactStore publication,
zero-provider settlement, stop/recovery, reader-21 migration, whole-pair
backup/restore and independent Linux qualification. The final review must list
the exact supported Node/OS/profile, command IDs, artifact IDs, proof digests,
test counts, crash/concurrency results and rollback evidence.

Until then the registered target and every positive execution gate remain
default-off. The existing coordinator may continue to prepare and show `ready`,
and the fail-closed RED probes remain the authoritative statement of missing
integration.
