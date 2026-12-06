# Schema-2 DAG Fixed-Test Command/Node Consumer

Status: **contract and RED only; execution gate remains closed** (2026-12-04).

This plan covers the next vertical slice after same-writer admission. The
current Node path authenticates and journals a schema-2 envelope, then refuses
with `dag_fixed_test_execution_unavailable`. That refusal is intentional while
physical qualification, retained resource ownership, terminal proof and Hub
receipt consumers are absent. The RED probes in
`tests/test_workflow_dag_fixed_test_dispatch.py` and
`tests/test_workflow_dag_fixed_test_dispatch_review.py` must remain real failures
until the complete consumer is implemented.

The [Node controller assembly contract and exact source-reader slice](2026-12-05-node-fixed-test-controller-assembly.md)
records the remaining concrete Linux/qualification, runner-capture and durable
closure-evidence seams. Its signed step/ref reader is independently usable; it
does not open this execution gate.

## Frozen command contract

The dedicated command keeps the existing platform command authority and uses
an external execution binding:

- `action="tool.workflow.test"`, `retry_class="manual_only"`, `run_id=None`,
  `grant_id=None`, and `resource_id=workspace_id`;
- `command_id=remote_test_command_id(dispatch_token)` and the exact signed
  `args_hash` after `_fleet_capability` injection;
- schema-2 request fields are parsed by
  `parse_dag_fixed_test_request`, not by the legacy Run-bound
  `RemoteTestRequest` parser;
- Node must bind command, context digest, capability binding, boot identity,
  physical resource key, qualification digest and source receipt before any
  checkout, process, network or pytest call.

A non-null Run, a legacy `wf-run-*` ID, a second protocol marker, an arbitrary
argv/path, or a command whose request and capability binding disagree is a
bounded rejection. A signed command is still only an intent; signature
validity does not qualify a sandbox or prove terminal execution.

## Node first-claim and journal invariants

The NodeClient continues to use the existing NodeJournal first-claim fence.
The schema-2 association must be created in the same local transaction as the
claim and must include the complete command digest, args hash, context digest,
node boot ID, physical resource key, qualification digest, workflow identity,
and dispatch token. Any conflicting replay is rejected. A `running` row found
after restart becomes `unknown`; it is never rerun. A terminal row is replayed
as the original receipt without invoking `FixedTestRunner` again.

The future consumer must also keep the original Command lease and outbox
semantics: `queued`/`leased`/`accepted` are not terminal evidence. A terminal
receipt must contain the exact schema-2 result and closure proof. Transport
acceptance, command acknowledgement, or a process exit alone cannot settle a
Workflow child.

## Recovered/manual-only behavior

The Hub side must consume the existing `WorkflowDispatchService` recovery
shape. When a dispatch is recovered or already bound, it must perform an
idempotent lookup using the original token and payload hash before considering
creation. `manual_only` forbids an automatic second pytest run when lookup is
missing or uncertain. The recovery result is one of:

- the original binding and an inspectable terminal/unknown observation;
- a bounded lookup-unavailable/unknown state with reservation and physical
  occupancy retained;
- an authenticated no-start proof that allows the original writer to release
  only the unused admission footprint.

No path may synthesize a Run, conversation, message, provider usage event, or
new dispatch token to make recovery appear successful.

## Fixed runner boundary

Only the registered fixed recipe may reach `FixedTestRunner`. Before the call,
the consumer must verify live qualification against the retained registration
and Node boot, materialize the already-authenticated source receipt, and acquire
the complete physical resource domain. The runner is called exactly once for a
command generation. Its report is a candidate result until the Node journal,
Command terminal receipt, ArtifactStore publication and Hub result verifier all
bind it to the same context.

The configured launcher and the macOS fixture are plumbing only. Positive
execution evidence requires an independently qualified Linux Node with
namespace/network/source-tree/write-domain, resource-limit and process-domain
stop proofs. Missing qualification keeps the command unavailable and leaves
its admission occupancy intact.

## Required RED/GREEN matrix

The current RED suite intentionally fails with
`dag_fixed_test_execution_unavailable`. Before opening any gate, add GREEN
coverage for:

- valid first claim reaches the registered runner once and produces a bounded
  schema-2 result;
- malformed or conflicting command/capability/context/boot/resource identity
  is rejected before source or runner I/O;
- non-null Run, legacy parser markers, wrong retry class and changed args hash
  are rejected;
- recovered `manual_only` dispatch performs lookup before any create and never
  reruns when lookup is absent, unknown or terminal;
- a `running` journal row recovers to `unknown`; late completion cannot
  overwrite it; a terminal receipt is replayed idempotently;
- accepted/leased/queued transport states never count as terminal proof;
- cancellation, timeout, launcher failure and process stop uncertainty retain
  occupancy and produce unknown until authenticated stop evidence exists;
- receipt upload loss retries the same bytes and command ID; publication loss
  retries idempotently without rerunning pytest;
- every journal/command/outbox/result write failure rolls back caller prior
  writes and never leaves an executable unbound command.

Each RED/GREEN case must run against the original NodeJournal and Command
repository paths. No `xfail` may hide a missing consumer.

## Implementation order and gate

1. Add a dedicated Node-side result consumer that keeps the existing v1
   parser and NodeToolExecutor routing unchanged for Run-bound commands.
2. Add physical qualification/resource-domain and retained input checks before
   runner invocation; use the existing sandbox backend only behind a trusted
   Linux qualification provider.
3. Extend Hub dispatch/delivery with `run_id=None` external binding and
   manual-only recovery lookup, preserving the original writer and command
   outbox.
4. Add authenticated terminal result, ArtifactStore publication and proof
   verification; then connect the same-writer settlement projector.
5. Add crash/concurrency/receipt-loss and independent Linux qualification
   evidence. Only after these pass may a precise registration gate be enabled.

Until all five steps have fresh evidence, the schema-2 consumer remains
unavailable by design and the DAG execution gate stays default-off.
