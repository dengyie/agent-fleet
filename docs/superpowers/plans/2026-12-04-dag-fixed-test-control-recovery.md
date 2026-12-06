# Schema-2 Fixed-Test Control and Recovery Consumer

Status: **read-only authority seam plus RED control consumer; execution gate remains closed** (2026-12-04).

The existing `WorkflowControlRepository` has a schema-2 control gate and the
original coordinator can request cancellation for Run-bound dispatches. The new
settlement authority reader can observe fixed-test control facts, but no
authenticated no-start or physical-stop consumer is enabled. A
fixed-test DAG context has `run_id=None` and a physical resource domain, so it
must not be routed through the v1 stop/release helpers until a dedicated
consumer authenticates the same authorities.

## Required same-writer contract

`WorkflowFixedTestControl.control_in_writer()` accepts a caller-owned
`BEGIN IMMEDIATE` transaction and must reread, in one snapshot:

- exact owner/workspace/workflow/step/generation, admission context digest and
dispatch token;
- original `tool.workflow.test` Command, canonical arguments, signature,
lease/outbox state and terminal result;
- NodeJournal first-claim/boot/physical-resource/qualification identity;
- no-start proof or complete physical stop proof covering the whole process
and resource domain;
- child/root budget, capability reservation, writer lease, and retained
unknown/dirty history.

The request is an intent. A typed request, an operator cancel, queue expiry,
lease expiry, accepted transport state or missing receipt does not prove a
stop and cannot release occupancy.

## State and recovery rules

- An admitted intent with no command/outbox/send fact may release only after an
authenticated no-start proof.
- Queued, leased, accepted, running, crashed or missing receipt remains
`unknown`/occupied until the original Command/NodeJournal authority resolves
it.
- Once a Node sandbox starts, release requires a physical stop proof for all
descendants and resources plus terminal/publication evidence.
- `manual_only` recovery performs lookup before any create and never reruns the
fixed pytest command when lookup is absent or uncertain.
- A late authenticated receipt is applied idempotently to the original
command/context/generation. It cannot overwrite a newer generation or settle a
different context.
- Every writer failure rolls back the child/root/capability/lease/context/event
unit while preserving caller transaction ownership and prior caller writes.

## Current RED/GREEN matrix

The new `tests/test_workflow_fixed_test_control_authority.py` contains strict
request-shape checks (green) and a real RED for authenticated stop/no-start
release: the current placeholder raises `dag_fixed_test_control_unavailable`
even when the caller opens the original writer. It intentionally uses no
`xfail` and performs no SQL or external I/O.

Before enabling any gate, add GREEN coverage for no-start release, queued and
accepted unknown retention, process-domain stop proof, expiry/missing receipt,
manual-only recovery, late receipt, duplicate replay, concurrent writers and
every injected write failure. Existing v1 control tests must remain unchanged.
