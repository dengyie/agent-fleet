# DAG Atomic Admission: Read-only-first Rollout and Same-writer Commit Plan

> **Status (2026-12-04, readiness-audited):** this document remains the architectural
> contract for the *future* atomic-admission release. P0 Phase P and P1 prior-code
> preparation are now delivered in the current development branch: a schema-2
> workflow can be claimed by the original coordinator, prepared, receive-checked,
> and reach `ready` while retaining zero execution footprint. D2e generation
> control currently covers only the selected node and its descendants for
> `retry`/`invalidate`, and its gate is default-off. No execution admission,
> dispatch, provider/backend run, DAG budget admission or settlement, stop,
> cancellation/reconciliation, or recovery release has shipped. This plan still
> deliberately does not enable DAG execution or add an admission writer. The
> 2026-12-04 authority audit found no complete positive admission-to-terminal
> consumer chain; the proposed writer API remains a draft and must not be exposed
> as an unsupported-only method.

### Historical status boundary

The original proposal text was frozen before the P0/P1 implementation work. The
statements below use the following date boundary so that the design history stays
auditable:

* **Before 2026-12-03 P0/P1 integration:** schema-2 preparation was described as
  future work, and the scheduler/facts path was treated as schema-1-only.
* **After the 2026-12-03 P0/P1 checkpoint:** the existing queue, claim lease,
  `coordinator_snapshots` facts reader, `_advance_dag`, preparation writer,
  signed Node receive path and reader-20 backup/restore path are preparation-aware.
  They stop at `waiting_node`/`ready`; they do not grant execution.
* **D2e (2026-12-03):** schema-2 `retry`/`invalidate` regeneration is an
  independently gated history operation. The gate remains off by default and
  does not reserve capability/budget, create dispatch, launch a provider, or
  settle usage.

Whenever this plan says “future”, “v1-only”, or “unreachable”, it refers to an
execution-only caller or to the pre-P0 historical baseline. It must not be read
as saying that the P0 preparation branch cannot reach `ready`.

Authority and navigation: [DAG plan](2026-12-02-workflow-dag.md),
[execution-facts plan](2026-12-03-dag-execution-facts.md),
[isolation-registry plan](2026-12-03-dag-isolation-registry.md),
[fixed-test contract freeze](2026-12-03-dag-fixed-test-contract-freeze.md),
[fixed-test execution plan](2026-12-03-dag-fixed-test-execution.md), and the
[Agent Workbench documentation entry](../../development/agent-workbench/README.md).
These links describe future execution contracts; they do not change the
prepared-only reader or authorize DAG dispatch. Root owns evidence and status
updates as implementation slices are independently reviewed.

## Goal and support boundary

The next DAG slice must establish one honest authority boundary around admission.
The existing `WorkflowCoordinator`, the original Workflow database, the original
artifact/input receipts, the original capability repository, and the original
usage ledger remain the authorities. A graph declaration, a ready-set projection,
an execution-facts read, a capability candidate, an isolation observation, an
artifact-store metadata read, or a preflight object is a candidate only. None of
these facts grants permission to create a dispatch, reserve a budget, hold a
capability, or claim a physical writer.

The original development sequence was **read-only-first**. Its first repository
slice was explicitly non-executable; that A0 diagnostic is now historical and
has been superseded by the delivered D2d3 operator read path. The numbered
A0/A1 interface text below is retained as historical design evidence; the
current shipped boundary is recorded in the status, authority table and Stage P
evidence sections:

1. Add a bounded diagnostic/preflight to a concrete, existing by-ID read caller
   selected by Root: `WorkflowRepository.dag_snapshot(owner,id)` →
   `WorkflowDagRepository.snapshot`. It reads immutable DAG execution facts, resolves the exact
   current contract, verifies registered target and policy, and reports a typed
   decision. The first change is a fixed typed unsupported diagnostic, with no
   target/probe/qualification work. Target-dependent preflight is a later stage.
   No new caller/service is created merely to justify an unused helper.
   The pre-P0 wording that claim/queue/snapshot/release paths excluded schema 2
   is historical. P0 now routes a gated schema-2 preparation claim through the
   same coordinator, lease, facts snapshot, action budget and release path; its
   `_advance_dag` branch stops at preparation/receipt readiness. The execution
   branch still cannot reach `admit_step` or dispatch.
2. Return an explicit unsupported/denied decision for every target whose real
   executor, isolation boundary, input transport, recovery path, or control path
   has not been reviewed for schema 2. A `read_only` value in a graph is not
   sufficient. The current native registration/template path is schema-1-only and
   must not be treated as a DAG target merely because it has an adapter or policy.
3. Do not persist a DAG dispatch intent, root reservation, capability hold, writer
   lease, or outbox command from this preflight. A successful read-only preflight
   is a bounded observation for a caller that has a real fixed read-only target;
   if no such target is registered, the result is fail-closed unsupported.
4. Add positive admission only in the same release as a concrete caller and a
   schema-aware executor/recovery/control implementation. The first positive
   implementation may be a read-only executor only when it has an actual fixed
   target with enforceable read-only restrictions and tests proving that its
   dispatch path cannot write. An unused “DAG admission service”, dormant lease
   row, or persisted intent without a consumer is not a supported slice.

The final writer API described below is therefore a proposed future seam. It is
specified now so that the read-only preflight cannot accidentally become a second
scheduler or a second authority.

## Frozen baseline

The following facts are established by the preceding slices and are inputs to this
proposal.

| Authority | Current behavior | Admission consequence |
|---|---|---|
| `hub/infrastructure/workflow_repository.py` | `transaction(write=True)` opens the original platform store with `BEGIN IMMEDIATE`, foreign keys enabled, commit/rollback, and the original workflow revision/claim fence. `admit_step` is schema-1-only. | The DAG writer must participate in this transaction and re-use its fence. It must never open a second store or wrap a v1 method that silently ignores schema 2. |
| `hub/infrastructure/workflow_dag_execution_reader.py` and D2d1 facts | One original read transaction returns bounded, immutable facts. Ready steps, publications, dispatch rows and budgets are observations, never grants. | The preflight consumes facts; the writer re-reads every authority after acquiring the original writer lock. |
| `hub/infrastructure/workflow_dag_schema.py` | D2a declarations are exact. `workflow_dag_edges`, `workflow_dag_root_reservations`, and `workflow_dag_writer_leases` exist only after an explicit backed-up migration; admission is disabled. | Do not add columns/tables to these declarations in this plan. Do not write rows until a real caller and consumer are approved. |
| `hub/infrastructure/artifact_input_repository.py` | `prepare` may freeze a resolved snapshot and enqueue signed receive commands in the original transaction. The node downloads asynchronously. `node_input_receipts_ready` validates succeeded results bound to signed receive grants. | Input preparation and final admission are separate transactions. A Hub `ArtifactRef` or an enqueued command is not a completed node receipt. |
| `hub/infrastructure/capability_repository.py` | `_select` re-reads policy, offer, credentials, workspace, global held/isolated reservations, memory/disk usage and boot freshness. `admit` is v1-only and writes the original binding/hold. | A preflight binding is a candidate. Final admission must call a same-connection, schema-aware capability participant and repeat selection under `BEGIN IMMEDIATE`. |
| `hub/infrastructure/workflow_budget.py`, `usage_repository.py` | Child reservations use `settled ? charged : max(reserved, coalesce(charged,0))`. Existing runtime checks are per v1 step. Unknown and incomplete usage retain conservative occupancy. | DAG root and child envelopes must extend this original hook; a second ledger or a root charge added on top of child charges is forbidden. |
| `hub/application/workflow_coordinator.py` | P0 uses this sole coordinator for both v1 execution and gated v2 preparation. `_advance_dag` resolves/freeze/receives inputs and stops at `waiting_node`/`ready`; it does not call execution admission. | Keep one coordinator and one action-budget/fairness path. Add a DAG execution branch only with the complete admission, dispatch, settlement and recovery release. |
| `WorkflowRepository.claim_due`, `claim_fair_due`, `_refresh_owner_queue`, `coordinator_snapshots`, `_fenced`, `release_claims`; coordinator `_active`/action cost | The shared queue and lease/facts snapshot now route schema 2 when `dag_preparation_enabled` and reader 20 are present. `DagExecutionFacts` deliberately has no active dispatch step, so `_active` returns none; execution-only calls remain v1-gated. | P0 preparation is reachable without a parallel scheduler. Extending `_advance_dag` alone still cannot execute a DAG: the future release must add the complete admission/dispatch/stop/recovery/settlement chain while preserving v1 pre-limit routing and fairness. |
| `hub/composition/native_registration.py`, `workflow_templates.py`, `workflow_registration.py` | Existing native/coding registrations bind trusted schema-1 targets and configs. They do not constitute a reviewed schema-2 executor or physical isolation target. | Existing registrations cannot be promoted by a flag. A fixed DAG target, adapter/policy contract and recovery/control proof remain prerequisites for positive execution. |
| D2c isolation registry | It records exact trusted observations and compares physical resources; it does not issue a permit. Directory/native/remote live writer implementations remain unsupported. | `isolated_writer` and `serial_writer` fail closed until a real backend, recovery and global physical conflict check are delivered. |

## Internal interfaces (preparation delivered; admission interfaces future)

The proposal uses typed internal values and the original repository. Raw graph JSON,
client-supplied booleans, arbitrary callback authorities, and `TargetBinding`
objects returned by a preflight are never accepted by a writer.

### Preparation candidate

`prepare_dag_step` is a coordinator helper, not a grant. In the P0/P1 release it
is the delivered preparation seam that runs before final admission and may
perform bounded ArtifactStore reads under the existing snapshot/retention rules,
but it must not reserve a capability or budget. Its
result carries the exact scope, current step/generation, `resolved_snapshot` and
digest, all consumed artifact triples, the definition digest, exact target/adapter/
policy/catalog digests, the selected isolation mode, and a typed capability
requirement. It may also carry a proposed capability binding and proposed budget
envelope, but these are discarded and recomputed by the writer.

The candidate must be immutable, bounded, and serializable only for diagnostics.
It cannot contain a callable, a connection, an open artifact handle, a path that
claims confinement, a network session, or an `authorized`/`supported` flag.

### Same-connection final writer

The eventual repository seam is conceptually (future; not implemented by P0/P1):

```python
WorkflowRepository.admit_dag_step(
    claim: CoordinatorClaim,
    *,
    step_key: str,
    generation: int,
    expected_revision: int,
    candidate: DagAdmissionCandidate,
    now: float,
    connection: sqlite3.Connection | None = None,
) -> DagAdmission
```

The public method would validate exact types and open the original transaction when
`connection` is absent. Internal callers that already own the transaction use the
existing savepoint/same-connection seam; they do not reopen SQLite. The method is
schema-aware and must reject a schema-1 workflow, while every existing v1 method
must reject schema 2 before it performs a read, `LIMIT`, command, or mutation.

The returned `DagAdmission` is an original-store receipt containing the deterministic
dispatch token, workflow revision and generation. It is not an external delivery
receipt. Admission does not call a provider, issue a POST, read an archive, probe a
filesystem, or create a worker `Run`.

This generic signature is only an architectural placeholder. The first proposed
product is the fixed-test vertical flow in
[DAG Fixed-test Execution](2026-12-03-dag-fixed-test-execution.md): its writer
must consume the trusted registration and revalidated unadmitted context, then
persist/return the exact `DagAdmittedTestContext` associated with the original
dispatch and capability binding. The exact method name, return type, extension
association and reader marker remain owned by that execution plan's Task 4 and
Task 9 review. Do not implement or publish this placeholder as a method that
always returns `unsupported`; implement it only with its real coordinator,
dispatch, Node, terminal-proof, recovery and backup consumers.

## Two-phase input and resolved-pin contract

The asynchronous input transport is the reason preparation and final admission
must remain distinct. A single transaction cannot truthfully require a node to have
already downloaded an artifact when that node has not yet run the receive command.

### Phase P: preparation and receive-command commit

The coordinator performs the following outside the final admission transaction:

1. Read current DAG facts and resolve the exact contract from the current generation
   and current producer facts. Read publication envelopes and artifact metadata only
   through the original `ArtifactStore` APIs and the existing snapshot/retention
   protocol. The read result is a candidate.
2. Authorize fixed input references with the original scoped authorizer. An artifact
   ID/SHA/size triple proves immutable content identity only; it does not prove that
   a node has received it or that a target may execute.
3. Enter one original `BEGIN IMMEDIATE` transaction and re-fence the coordinator
   claim/revision. Recheck workflow open/cancel/pause, current generation, contract
   snapshot, predecessor state and the candidate’s resolved digest. Use a
   schema-2-specific participant at the original `freeze_inputs` seam; the
   positional v1 method cannot be called unchanged. Persist the canonical resolved
   snapshot and `resolved_digest`, plus the exact all-ancestor generation edge set
   described below, for this consumer generation. `workflow_artifact_refs` rows
   named `input:<ref_key>` are written idempotently with the exact artifact triple;
   conflicting triples fail the transaction.
4. If node input is required, set the step to `waiting_node` with the bounded wait
   deadline and enqueue one signed, deterministic `receive-<grant_id>` command per
   input through `CommandRepository.enqueue(connection=...)`. The command is a
   durable intent only. It is not a receipt and it does not reserve root budget,
   capability capacity, `max_parallel`, or a physical writer.
5. Commit the transaction and return `inputs_pending` if any receipt is absent. A
   failure rolls back the freeze, generation edges, input refs, commands, event,
   revision and state together. No artifact bytes are read while this platform
   writer is held.

The exact resolved snapshot and persisted edges together form the generation's
immutable resolution pin. A `ResolvedContract` contains concrete refs but no
producer generations; persisting its bytes alone would lose the preparation-time
generation closure after restart. A later preparation call replays identical
bytes/digest, transport target where persisted, and edge set. It may not refresh a producer generation in
place, even when that producer published identical content. A changed pin is a
conflict requiring the explicit regeneration/control path. Input refs and edges
are metadata, not an execution permit.

Phase P does not persist the full execution target/config/catalog identity: the
original resolved envelope contains adapter/policy references, not conversation,
provider configuration or workspace catalog digest. D2a edges contain only
generation/definition closure. A node transport target is pinned by the original
`workflow_steps.target_key` and signed receive commands; a Hub-consumed input may
have no target key. Therefore this slice makes no claim that Phase P freezes a
full execution target across restart. Phase A always derives a fresh trusted
composition target and current catalog/config facts, compares them to its fresh
candidate, and validates that the target may consume the frozen resolved inputs.
If a later product requirement demands a full target snapshot spanning P→A, it
needs a separately approved durable pin with a real writer/reader/backup consumer;
an ephemeral candidate cannot provide that authority. No such schema is added here.

### Asynchronous receive boundary

The receive worker leases a command and runs the existing authorization path in a
short read transaction. `ArtifactInputRepository._authorize` rechecks owner,
workspace, current generation, step state, target, input digest, grant ID, enabled
node/workspace and credential. The read transaction closes before artifact I/O.
The worker then obtains the existing download capacity slots and performs the
artifact transfer through the original store. It records a terminal result
through the original credential/command receipt guard in a separate transaction.
The command grant is signed; no new independent result-signature scheme is implied. Physical I/O, network
calls, archive reads and credential operations never occur under the workflow
writer lock.

`node_input_receipts_ready` is the only accepted readiness proof. It requires every
expected command to be succeeded and validates the signed grant plus its exact
original authenticated receipt result, owner,
workspace, target, step, generation, `input_digest`, alias, artifact ID, SHA and
size. A pending, failed, expired or unknown command keeps the generation out of
final admission. A Hub artifact row, command intent, node capability bit or local
file presence cannot substitute for this receipt.

### Phase A: final admission revalidation

After receipts exist, the future execution coordinator would create a new
candidate and start a fresh `BEGIN IMMEDIATE` transaction. P0/P1 currently stop
after the receipt-aware preparation writer has made the generation `ready`; the
following list is the unimplemented Phase A admission contract:

1. Re-fences claim, owner/workspace/workflow, expected revision, schema marker,
   admission mode and cancellation/pause state.
2. Re-reads the current generation’s `workflow_steps` row and compares the exact
   persisted `resolved_snapshot`/digest, `contract_snapshot`, target key and
   state. It re-reads the persisted preparation edge set and verifies that it
   still exactly equals the currently required ancestor generations. It validates
   all input refs and every node receipt for this same
   generation. A receipt from another generation or an old regenerated ancestor is
   rejected.
3. Re-reads the definition digest, all direct predecessors, and every transitive
   ancestor required by the DAG. Each required producer must be the exact current
   generation, have succeeded state and have passed/not-requested validation. Its
   output/evidence rows must match the immutable fact snapshot and declared specs.
4. Re-reads the trusted registered target, enabled workspace catalog digest, adapter
   and policy identities. It compares the candidate’s canonical target binding to
   the current trusted composition result. A changed catalog, target, policy,
   conversation, adapter revision or workspace enablement since this fresh
   candidate fails closed. Adapter/policy/resolved inputs and any node transport
   target additionally match their persisted Phase-P pins; no unpersisted
   Phase-P full-target identity is claimed.
5. Re-selects and qualifies capability candidates in the same connection using the
   original policy/offer/credential/boot checks. It does not accept a preflight
   binding as authority. An unsupported or stale capability snapshot fails closed.
6. Recomputes child/root budget envelopes and the live `max_parallel` count from
   SQL described below. Unknown, cancelling and unreconciled reservations remain
   occupied.
7. Confirms the frozen dependency pins, creates or verifies the once-per-workflow
   root reservation, and inserts the original dispatch intent, child reservation
   and capability hold/binding in one transaction. It appends bounded original
   event(s) and one revision update. Any failure rolls this admission write set
   back, leaving the previously committed preparation unchanged. Final admission
   may never change preparation pins to make a stale receipt appear current.

Input readiness is therefore a precondition to the future final admission, but input transfer
is not part of the final admission transaction. If artifact retention cannot
guarantee that a successfully received immutable triple remains available to the
executor, the final gate remains unsupported; it may not reopen the artifact store
under the writer lock to paper over that missing protocol.

## Generation pins and dependency closure

The existing `workflow_steps.resolved_snapshot` and `resolved_digest` pin the
resolved contract for one generation. `workflow_artifact_refs` stores the exact
`input:<ref_key>` triples and later producer `output:<key>` triples. Preparation
adds exactly one row for **every ancestor** of the consumer to the frozen D2a
`workflow_dag_edges` table, including direct dependencies and ancestors that supply
no input. Each row contains the exact consumer/producer generations and definition
digest. `DagProducerPin` values identify the typed consumed-output subset and must
match this complete generation map; output key/ref/SHA are closed by the original
resolved snapshot, declared `PriorOutputReference` and input artifact refs.

The bounded DAG has at most 32 steps, so the all-ancestor closure is bounded by 31
rows per consumer generation. Pinning all ancestors prevents a regenerated
intermediate step from making an old join appear valid. Artifact refs provide the
typed output identity; edges provide generation/control closure. The two facts are
checked together at final admission.

The edge set is resolution metadata and grants no admission. The P0 reader,
backup validator and coordinator now recognize a prepared generation with edges
but **without** dispatch, budget, capability hold or writer lease as valid
`waiting_node`/`ready` metadata. The P0/P1 checkpoint proves this preparation
boundary only. Positive admission requires the separate complete
dispatch/reservation closure. Preparation atomically freezes
edges with resolved bytes; final admission verifies the exact persisted set and
never inserts a replacement. Replay compares complete edge cardinality and values;
missing, extra, foreign-scope or conflicting rows fail closed. A root with zero
ancestors is represented by an empty set plus a non-null frozen resolved snapshot.

## Exact root and child budget semantics

The root reservation is one row per DAG workflow. Its `max_tokens` and
`max_requests` must equal the parsed root budget exactly. The `charged_tokens` and
`charged_requests` columns are an aggregate projection of authoritative completed
child usage; they are not an additional reservation balance.

For every child reservation, define the conservative occupancy expressions already
used by the original budget code:

```sql
CASE WHEN settlement='settled'
     THEN charged_tokens
     ELSE max(reserved_tokens, coalesce(charged_tokens, 0)) END

CASE WHEN settlement='settled'
     THEN charged_requests
     ELSE max(reserved_requests, coalesce(charged_requests, 0)) END
```

The final admission writer evaluates **all generations and all steps** of this
workflow, regardless of `is_current`, and includes only rows belonging to the exact
owner/workspace/workflow scope:

```sql
SELECT
  coalesce(sum(CASE WHEN settlement='settled' THEN charged_tokens
                    ELSE max(reserved_tokens, coalesce(charged_tokens, 0)) END), 0),
  coalesce(sum(CASE WHEN settlement='settled' THEN charged_requests
                    ELSE max(reserved_requests, coalesce(charged_requests, 0)) END), 0)
FROM workflow_budget_reservations
WHERE owner_id=? AND workspace_id=? AND workflow_id=?;
```

Before using the aggregate, fetch the bounded original reservation inventory by
`owner_id,workflow_id` (up to 1024 plus one sentinel), LEFT JOIN its exact historical
step and validate every workspace/generation/contract/settlement association.
Filtering the aggregate by workspace must not hide a corrupted foreign-workspace
row. A settled row requires non-null exact integer charged values; otherwise SQL
`sum` could silently omit it. Unknown charge remains nullable and is never asserted
to be zero. Python accumulation checks the safe-integer bound before a SQL sum
could overflow; malformed inventory fails without any write.

The reservation rows are projections, not the live usage ledger. In the original
implementation, `UsageRepository.settle` marks `workflow_budget_checks.active=1`
before a later budget tick refreshes `charged_*`. Final admission must not use a
stale settled row. The minimal supported policy is to deny when this all-step,
all-history query finds any dirty settled reservation:

```sql
SELECT 1
FROM workflow_budget_reservations q
JOIN workflow_budget_checks c
  USING (owner_id, workflow_id, step_key, generation)
WHERE q.owner_id=? AND q.workspace_id=? AND q.workflow_id=?
  AND q.settlement='settled' AND c.active=1
LIMIT 1;
```

This covers siblings and historical generations, unlike the existing v1
`dirty_prior` check scoped to one step. An eventual optimization may refresh all
such children through the original same-connection budget projector before
computing sums, with bounded event/revision semantics reviewed separately. It may
not clear `active` or mark settled merely to make admission fit. Every linked
child also rechecks its original run attribution, pending usage reservations,
ledger completeness and observed charge against the child envelope; an observed
overrun/incomplete terminal summary denies admission until the original projection
and reconciliation path records it. This SQL is safe only after the inventory
closure checks above, including valid check rows for linked settled children.

The proposed child reserve is added to the workflow sums exactly once. The result
must fit the root row's `max_tokens` and `max_requests`. Separately compute the
original per-step **all-generation** sum (the same query plus `AND step_key=?`)
and require that sum plus the new envelope to fit the immutable step
`max_tokens/max_model_requests`. A workflow aggregate is never compared to one
step's ceiling. The generation must also be within that step's `max_generations`.
The replay branch returns an exact existing child rather than adding it twice.

The first successful final admission inserts one root row with the exact frozen
root limits, known charge projection initially zero and `settlement='reserved'`.
This is permitted only if there are no existing child reservations or DAG
admission dispatches. Every later admission verifies that original root row;
absence after any admission is corruption. No `INSERT OR REPLACE` or reset of
`charged_*` is allowed. A root with `settlement='unknown'` blocks new positive
admission until original reconciliation completes. Reopening a settled workflow
for a new generation is out of this slice and requires the explicit D2e
regeneration/control protocol, not an admission side effect.

Never add `workflow_dag_root_reservations.charged_*` to the child sum: that would
double-charge settled children. A missing required root, mismatching root limit,
malformed nullable charge, invalid root settlement or overflow is a hard
`dag_root_budget_unavailable` failure. The root's initial known charge projection
of zero does not claim that unresolved usage is zero.

The child reserve is an envelope, not a hint. The runtime usage hook must enforce
that one child’s ledger usage plus pending requests plus the next estimate remains
within that child’s `reserved_*` envelope. The
initial positive slice reserves the whole remaining step ceiling; a smaller
operator-selected envelope is allowed only when the real executor enforces it.
Provider estimates alone do not prove a hard physical token ceiling. A child may never
borrow another child’s unused hold. An actual overrun is recorded as an incident,
retains conservative occupancy, and prevents further admission; it is never
silently clamped to the root maximum.

Root settlement is projected from child rows and the original usage ledger:

- `reserved` while any admitted child is active or has an unresolved reservation;
- `unknown` when a terminal/stop result lacks a complete authoritative usage
  summary, or any child is unknown;
- `settled` only after the workflow is authoritatively terminal with no further
  admissible current step and every relevant child reservation is settled with
  complete original ledger summaries. `charged_*` is then the exact aggregate settled
  charge and is monotonic.

An unknown child retains its conservative `max(reserved, charged)` occupancy. Later
authoritative reconciliation may move it to settled; absence of an event never
means zero. Root projection and child projection use the existing ledger and
`workflow_budget_checks` machinery, extended in place rather than creating a DAG
ledger.

In a future execution release, `UsageRepository.admit` must branch on a
schema-aware DAG reservation. It continues
to enforce the ordinary v1 policy for ordinary runs, while a DAG child check also
compares the child envelope, all sibling/history reservations, root limits and
complete usage summaries in the same original writer transaction. The existing
request identity replay behavior remains unchanged: a committed request cannot be
used to authorize a new physical attempt.

## Exact capability and `max_parallel` occupancy

The existing `_select`/`_candidates` contract qualifies **nodes**, using original
node policies, offers and credentials. A Hub-local fixed read-only executor is
not a node and cannot be qualified by fabricating a node policy, offer or
`capability_step_bindings` row. Before positive support, Root must choose either
an actual reviewed node target with the signed-input receipt path, or a trusted
Hub-local fixed-target participant with explicit capacity/identity rules using
the original reservation authority. That participant must have a concrete caller,
real target and concurrency/recovery tests; it may not be an arbitrary bypass.
Until this decision is delivered, positive admission is unsupported. The node SQL
below specifies the existing node route only; it does not advertise support for a
new Hub-local route.

Capability qualification is based on the original policy, offer, credential,
workspace and global reservation tables. The final writer reuses the original
candidate selection logic through an approved same-connection participant. It
must count every reservation with `state IN ('held','isolated')` for the exact
physical `target_key`, across all owners, workspaces, workflows and generations:

```sql
SELECT count(*) AS slots,
       coalesce(sum(b.memory_bytes), 0) AS memory_bytes,
       coalesce(sum(b.disk_bytes), 0) AS disk_bytes,
       count(b.node_id) AS known_bindings
FROM capability_reservations r
LEFT JOIN capability_step_bindings b
  USING (owner_id, workspace_id, workflow_id, step_key, generation)
WHERE r.target_key=? AND r.state IN ('held','isolated');
```

The only replay exclusion is the exact existing reservation identity
`(owner_id,workspace_id,workflow_id,step_key,generation)` after the writer has
proved that its binding and requirements are identical. Released rows are excluded;
unknown, cancelling, paused and unreconciled work remains held until the original
completion/stop proof releases it. An incomplete binding (`known_bindings !=
slots`) rejects spare-capacity assumptions. Capacity is rechecked against the
current node policy `slot_limit` and memory/disk limits before the hold is inserted.

The DAG root's `max_parallel` counts **all current and historical generations
with unresolved original execution**, including generations made historical by a
future explicit regeneration. Input-only `waiting_node` preparation with no
dispatch/hold is valid and consumes no execution slot. A dispatch or live hold is
an occupied identity; the same generation in both tables counts once.

After bounded scope/association closure validation, use this identity union with
`LIMIT max_parallel+1` (at most 5) rather than a current-step count:

```sql
SELECT live.step_key, live.generation
FROM (
  SELECT r.step_key, r.generation
  FROM capability_reservations r
  WHERE r.owner_id=? AND r.workspace_id=? AND r.workflow_id=?
    AND r.state IN ('held','isolated')
  UNION
  SELECT d.step_key, d.generation
  FROM workflow_dispatches d
  LEFT JOIN workflow_steps s
    ON s.owner_id=d.owner_id AND s.workflow_id=d.workflow_id
   AND s.step_key=d.step_key AND s.generation=d.generation
  WHERE d.owner_id=? AND d.workspace_id=? AND d.workflow_id=?
    AND (d.stage IN ('intent','sending','unknown')
         OR s.step_key IS NULL
         OR s.state NOT IN ('succeeded','failed','cancelled'))
) live
ORDER BY live.step_key, live.generation
LIMIT ?;
```

The writer adds a fresh candidate once and requires the result to fit
`max_parallel`. Replay excludes only its already-proved exact identity. Before
this query, original inventories by owner/workflow validate every dispatch/hold
workspace and referenced historical step; the `LEFT JOIN` and union do not grant
permission to ignore malformed rows or unfamiliar stages. A terminal row with a
remaining held/isolated capability stays occupied. Only authoritative original
terminal evidence and original hold release can free it. `unknown`, `cancelling`,
`paused`, `waiting_*` and `sending` therefore remain conservative across restart.
A non-current live hold cannot disappear from this count. A step in execution
state without an expected dispatch/hold is corruption; input-prepared
`waiting_node`/`ready` without a dispatch/hold is the explicit valid exception.

## Lock order and transaction boundary

The global overlapping lock order remains **Supervisor/account S → Task T →
original platform**. A caller acquires S/T before entering the platform transaction
and never acquires S/T while holding the platform writer. Artifact snapshot barriers,
physical probes, network calls and archive reads occur outside `BEGIN IMMEDIATE`.

The final admission transaction performs only bounded SQLite reads and writes:

1. inspect the complete original schema and schema-2 marker;
2. fence claim/revision and admission mode;
3. re-read definition/current generation, resolved snapshot, input receipts,
   predecessor outputs/evidence, target/catalog/policy and capability rows;
4. evaluate root/step budget and live occupancy SQL;
5. insert all rows and event/revision updates; commit.

The preparation write set is the frozen generation edges, resolved snapshot,
input refs, receive-command intents and bounded original state/event/revision.
The final admission write set is one root reservation on first admission only,
one child reservation, one original capability reservation/binding, one original
`workflow_dispatches` intent, current-step/run state and bounded original
event(s)/one revision. Generation edges are revalidated and never replaced in the
final phase. Injecting an exception between any two operations rolls back that
phase's entire write set; final-phase rollback preserves committed preparation.
Failure injection patches a test-private repository seam/SQLite trigger only;
no public arbitrary callback is added to production admission.
No `POST`, provider call, process launch, filesystem probe, `ArtifactStore` archive
read, or command execution occurs in this transaction. A savepoint is an atomic
participant boundary, not a way to call an existing method that starts a second
transaction.

## Dispatch and downstream executor gate

`workflow_dispatches` is a durable original outbox intent. Final admission may
create its deterministic v1-namespaced token only after every DAG gate above passes.
It does not create `platform_commands`, a child `Run`, an external binding, or a
provider request. The later `begin_dispatch`/executor phases must be made
schema-aware before any DAG intent can be consumed:

- `begin_dispatch`, `authorize_dispatch`, bind/reconcile, stop/control and recovery
  must verify the DAG generation pins, root/child envelope and target identity;
- the executor must understand DAG targets, read-only restrictions and the exact
  input receipt contract;
- restart/recovery must look up the same token and retain unknown occupancy rather
  than creating a second dispatch;
- control and visibility must include DAG live/history rows in the same release.

Until those paths are implemented and tested, the positive writer remains disabled.
The current P0/P1 preparation branch is intentionally allowed to reach `ready`
without any of these execution rows.
The read-only-first preflight must therefore not persist an intent that the current
schema-1 executor would accidentally consume. There is no fan-out, no second
scheduler, and no UI/live execution gate in this proposal.

## Existing caller and authority changes required before positive support

The following changes are required in one reviewed release. The file ownership is
listed so implementation agents do not create parallel authorities.

| Stage | Owner | Required work |
|---|---|---|
| Read-only ingress | Root/repository owner | **Delivered by D2d3 (2026-12-03):** the original owner-scoped operator read path consumes complete D2d1 facts and returns a bounded DAG DTO with `execution_supported=false`, disabled operations and unavailable delivery. It is a presentation/read authority only. |
| Scheduled ingress | Root/coordinator owner | **P0 delivered (2026-12-03):** `_refresh_owner_queue`, fair claim, reader-20 schema-aware fence, `coordinator_snapshots`, action cost and release route a gated preparation workflow. `_advance_dag` prepares one generation and stops at `waiting_node`/`ready`; it does not admit execution. |
| Target composition | Composition owner | Future: add a real fixed DAG target contract to the existing registration/template path. Preserve immutable owner/workspace/adapter/policy/catalog identity. Existing schema-1 native registrations and current `RunStepExecutor` remain denied for DAG until this contract exists. |
| Input preparation | Workflow repository + input owner | **P0/P1 delivered (2026-12-03):** same-connection preparation freezes all-ancestor edges and resolved/input refs, original signed receive commands/receipts, historical prior-code materials and staged backup validation. It remains preparation metadata and does not reserve execution resources. |
| Atomic writer | Workflow repository owner | Future: implement `admit_dag_step` with the exact re-read order, edge closure, root/child budget, capability and occupancy SQL. Keep D2a DDL unchanged unless a separately reviewed marker is needed. |
| Capability | Capability owner | Future: for a real node target, expose schema-aware requirements/selection reusing `_candidates`/qualification under the original connection. A Hub-local target needs a separately reviewed fixed-target capacity participant; never fake a node policy/offer/binding. |
| Usage/budget | Budget owner | Future: extend `UsageRepository.admit`, projection and checks for DAG child envelopes/root sums. P0/P1 have no DAG budget admission or settlement. Keep unknown and incomplete summaries conservative and avoid a second ledger. |
| Executor/recovery/control | Dispatch owner | Future: make begin/authorize/bind/reconcile/stop/control/visibility/recovery schema-aware and implement a concrete read-only executor before enabling any positive dispatch. D2e currently supplies only default-off `retry`/`invalidate` generation history control. |
| Isolation | Isolation owner | Future: keep physical writer modes default-off until a reviewed backend, durable physical conflict closure, recovery and crash tests exist. Do not use D2a’s dormant lease table as a permit. |
| Backup/restore | Backup owner | **P0/P1 delivered for preparation:** validate prepared-edge closure, input receipts, prior-code materials and staged artifacts; restore remains frozen for execution. Future admission must separately validate dispatch/root/child/capability closure and never revive a live executor from historical observations. |

No stage may add a duplicate coordinator, side database, second budget ledger,
graph-supplied path authority, or generic “permit” callback.

## First implementation slice: exact file map and RED/fault matrix

**The original A0 slice was a by-ID repository diagnostic, not executable DAG
delivery.** It was superseded by the consumed D2d3 read-only operator slice;
the design remains historical evidence and is not an execution qualification.
The original A0 selection was the existing `WorkflowRepository.dag_snapshot(owner,id)` →
`WorkflowDagRepository.snapshot` reader as the first consumer. Preserve the
original compact snapshot fields/return contract and every v1 HTTP/UI flow.
No new denial façade/service/endpoint is created. Root reviews the new typed field
and exact compatibility before assigning implementation files.

The proposed additive snapshot extension is a final optional/defaulted field:

```python
@dataclass(frozen=True, slots=True)
class DagExecutionDiagnostic:
    execution_support: Literal["unsupported"]
    reason_code: Literal["dag_dispatch_unsupported"]
    delivery_state: Literal["unavailable"]
    delivery_digest: None

# Original five fields remain in their original order and retain exact values.
WorkflowDagSnapshot(..., execution_diagnostic: DagExecutionDiagnostic | None = None)
```

This value is exact, immutable and contains a fixed denial reason only. It carries
no target, authorization object, graph eligibility boolean, path, raw bytes,
registration data or writer/capability decision. Existing five-argument snapshot
construction remains valid through the default. The actual original by-ID reader
sets the typed diagnostic explicitly. `dataclasses.asdict` consumers, positional
matching and serializers must be searched and reviewed because adding any field
is observable; if compatibility evidence disallows it, Root must approve the
alternative before implementation. The original compact fields remain the public
source of step metadata; this slice does not replace them with a new full-facts
DTO or silently claim stronger closure for the old compact reader.

| File | First-slice responsibility |
|---|---|
| `hub/domain/workflow_dag_records.py` | Add the exact bounded diagnostic dataclass and append the defaulted snapshot field after explicit compatibility review. Construction/parsing/comparison cannot grant execution. |
| `hub/infrastructure/workflow_dag_repository.py` | Set the exact fixed diagnostic in the existing `snapshot` read transaction. Preserve original compact workflow/definition/steps/event sequence/admission mode, original scope/error behavior and no-write semantics. No ArtifactStore reads or new transaction. |
| `hub/infrastructure/workflow_repository.py` | Review the existing `dag_snapshot` wrapper/annotation; normally no implementation edit is needed because it already returns the original reader's value. No new façade/helper. |
| `tests/test_workflow_dag_repository.py` | RED before field is present; verify original by-ID read consumes the typed diagnostic, old five-argument construction, 1/32-step graph compatibility, default-off support, exact field preservation and no mutation/I/O. |
| `tests/test_workflow_dag_protocol_boundary.py` (new only if no existing boundary suite fits) | Exact diagnostic type, malformed/missing-slot/subclass/bool values, original snapshot compatibility and serializer/call-site closure. Root chooses existing test placement before adding a file. |
| `docs/development/agent-workbench/{README,subsystems,delivery,references}.md` | Root-owned reciprocal navigation/evidence stating that the read path explains unsupported execution; this is not HTTP/UI or executable DAG support. |

| RED / fault | Evidence and required result |
|---|---|
| Existing by-ID DAG snapshot before change | It already returns a compact schema-2 snapshot but has no explicit typed execution diagnostic. The new consumed-field assertion fails on this actual reader before implementation. |
| Original compact snapshot | Original five fields remain exact for 1/32-step graphs; existing construction and reader tests remain compatible. New field is optional at construction, explicitly set by the reader. |
| Owner mismatch/unknown ID/future schema | Original opaque errors retained with no cross-owner metadata, paths, SQL or schema repair. |
| Corrupt namespace/cardinality/partial marker | Existing reader rejection remains; the diagnostic cannot convert an invalid snapshot into a successful denial response. |
| `ready_steps` in a separate pure projection or graph `read_only` | Snapshot diagnostic remains fixed unsupported/unavailable with null delivery. No target/backend/provider/capability/registration probe is performed. |
| Repeat/concurrent reads and injected diagnostic construction failure | Before/after original DB row snapshots, schema catalog, event sequence and `connection.total_changes` are unchanged; errors close the original read transaction with no claim, event, edge, root/child reserve, hold or command. |
| Serialization and shape compatibility | Audit actual `WorkflowDagSnapshot` constructors, `asdict`, pattern matches and serializers. No v1 DTO/HTTP/UI or integration/control behavior changes. |

### Next product slice: DAG read-only HTTP/UI (separate approval)

The delivered D2d3 graph view is the useful read surface before scheduled execution.
It consumes the
existing complete D2d1 facts and pure projection in the original authenticated
by-ID operator workbench path, with all 32 graph steps, bounded exact outputs/
evidence, nullable historical budget facts, disabled controls, fixed unsupported
execution and `delivery_digest=null`/unavailable delivery. This is a separate
implementation assignment; it must not arise accidentally from the small
repository diagnostic.

The concrete original transport is `GET /api/platform/v1/workflows/<workflow_id>`
→ `WorkflowOperatorService.detail` → `WorkflowOperatorRepository.detail`. Its
schema branch belongs at the owner-scoped public read boundary. The shared
`_detail` also serves `integration_detail` and `acceptance`; it must retain its v1
write-authority guard or those callers receive explicit early guards. Supporting
by-ID GET must not unlock acceptance, control, integration, list/events or a v1
eight-step query for DAG. V1 output stays exact. This future product map is
`hub/application/workflow_operator.py`,
`hub/infrastructure/workflow_operator_repository.py`,
`hub/http/workflow_routes.py`, existing workflow UI modules selected by Root,
`tests/test_workflow_http.py`, and a focused DAG workbench-read suite. DTO and UI
ownership are assigned only after Root approves the product contract.

The read path is one finite integration stage, not an execution substitute. The
future scheduled release must name a concrete enforced read-only executor,
its fixed target/contract and the complete original claim/snapshot/release/
control map. Positive admission cannot be enabled until those consumers and
concurrency/recovery/receipt/budget tests ship together. Root separately assigns
that real executor design and review.

## Schema and restore work required by the first consumer

The approved D2a DDL remains unchanged. Read-only diagnostics consume no new
schema and must not trigger a migration. P0/P1 preparation is now the first
shipped consumer of nonempty `workflow_dag_edges`, resolved input references,
signed receive receipts and historical prior-code closure. Its reader-20
validation accepts exact prepared pins without treating them as admission;
reader 19 remains assigned to D2c2 observation storage, not execution. Positive
admission is still the first future consumer of root/child reservations,
capability holds and dispatch closure. That transition requires explicit Root
review of inspector/restore compatibility and the minimum-reader marker. This
reconciliation assigns no new reader number and installs no schema shell.

If the consuming implementation needs a marker or index beyond D2a, Root assigns
its version and exact declarations only with real writer, reader, restore and
caller tests in the same slice. Follow the original artifact snapshot barrier →
platform `BEGIN IMMEDIATE` → full DB/artifact prebackup → additive DDL/marker →
complete inspection → commit sequence. Never acquire the artifact barrier after
entering the platform writer. A failed migration restores/preserves the original
whole-pair prebackup and leaves all execution gates closed.

The delivered P0/P1 backup/restore path validates frozen generation edges against
the historical steps, canonical definition and resolved input source map,
including input receipts, prior-code materials and staged artifact metadata. It
preserves those preparation facts while keeping execution disabled: a restored
`ready` generation has zero dispatch, reservation, capability-hold and provider
footprint. Future positive admission must separately verify admitted
dispatch/root/child/capability closure without probing physical paths, and must
add its own inspector/restore review before enabling the gate. Historical
observations, receipts or past target hashes never reactivate an executor.
Future physical writer support needs its own reviewed global physical
conflict/index/lease design with a real confined backend. The logical D2a writer
index by owner/workspace/ref is insufficient across aliases/owners/workspaces;
no unused physical-lease table is proposed here.

## Fail-closed error and replay rules

The exact public error text remains bounded and excludes paths, SQL, artifact bytes,
credentials and conflicting owner IDs. Relevant categories include:

- `dag_schema_unsupported` remains the bounded denial for an execution-only
  v1 caller touching a schema-2 workflow; preparation-aware v2 callers use their
  narrower preparation errors instead;
- `dag_preparation_disabled` / `dag_preparation_facts_invalid` for a disabled
  or malformed preparation path; `dag_generation_conflict` and
  `dag_resolved_conflict` remain the bounded stale-pin conflicts;
- `dag_target_unsupported` / `dag_isolation_unsupported` when a concrete executor or
  physical boundary is missing;
- `dag_input_receipt_required` for pending/failed/unknown or wrong-generation
  receive receipts;
- `dag_capability_unavailable` / `dag_capacity_conflict` for stale policy/offer,
  incomplete binding or global hold exhaustion;
- `dag_budget_exhausted` / `dag_root_budget_unavailable` for root, child or unknown
  usage occupancy;
- `dag_parallel_exhausted` for the bounded live occupancy sentinel;
- `dag_dispatch_unsupported` remains the current positive execution boundary
  until the downstream executor/recovery path is schema-aware. D2e's
  `retry`/`invalidate` replay is a default-off generation-history operation; it
  does not replay admission, dispatch or usage settlement.

Future admission replay with the same owner/workflow/step/generation and
deterministic dispatch token returns the exact prior intent only after comparing
definition, resolved digest, target, edge set, budget envelope and capability
binding. A different body under the same identity is a conflict. A stale
coordinator claim or revision cannot release, overwrite or re-use a newer
generation. D2e generation-control replay creates only the selected node and
descendants' new history generation and never grants capability, budget,
dispatch, provider or backend execution.

## Staged tests and failure injection

Each stage must land tests before enabling the next stage. Tests use the original
SQLite database/connection and bounded fixtures; they must not rely on sleeps or
network services.

### Stage A0: consumed by-ID diagnostic (historical, superseded)

The exact first-slice RED/fault matrix above records the abandoned repository
diagnostic. D2d3's delivered operator read path consumed the complete facts and
projection instead. Neither the A0 proposal nor D2d3 provides an execution
candidate, target probe or qualification result, and neither can admit a step.

### Stage A1: future target-dependent preflight

- schema-2 facts and current target resolve to a typed candidate with no database
  mutations;
- current schema-1 native registration, missing target, directory/remote target,
  unsupported executor, and any writer mode without a qualifying physical backend
  return deny; a real enforced read-only target does not require a writer registry;
- graph `read_only` alone does not bypass target/policy validation;
- two concurrent preflights do not create root rows, edges, holds, dispatches or
  commands;
- all execution-only v1 callers reject schema 2 before `LIMIT`, mutation or
  external I/O; preparation-aware coordinator, facts and receive readers accept
  only their bounded schema-2 preparation scope.

### Stage P: preparation and receipt boundary (delivered locally; gate off)

The following delivery evidence was recorded on 2026-12-03 by the P0/P1 and D2e
checkpoints; this reconciliation does not rerun those suites. The combined P0/P1
record is `929 passed, 5 skipped` in 128.38s. The D2d3 read-only operator slice
recorded 92 focused tests and 591 compatibility tests. D2e recorded 92 control/
repository/DAG regression tests and 65 preparation-repository/integration tests.
These counts are evidence for the delivered preparation/history boundaries, not
evidence that DAG execution is qualified.

- first preparation freezes one resolved snapshot, exact all-ancestor generation
  edges and input refs, then enqueues deterministic receive commands, commits `waiting_node`, and returns pending;
- repeated preparation replays the same command without duplicate rows;
- receipt with wrong generation/digest/alias/artifact/target is rejected;
- receive worker performs authorization in a read transaction, does I/O only after
  that transaction closes, and writes a terminal receipt separately;
- injected failure before/after each preparation insert rolls back all preparation
  rows and the revision/event together; restart preserves exact pins, and a
  producer regenerated to identical content cannot substitute a new generation;
- a successful receipt followed by deletion or missing retention proof remains
  unsupported rather than reopening artifact I/O under the writer.
- a prepared `ready` row has zero workflow-dispatch, root/child reservation,
  capability-hold, provider-run and usage-settlement footprint;
- deleting a retained source bundle before Node delivery fails closed, and a
  terminal receipt replay does not reopen publication artifacts;
- historical source references remain visible to the browser-GC reference scan
  and artifact-transfer dry-run candidate scan.

### Stage A-final: atomic admission (future; not shipped)

- final admission rejects stale claim/revision, changed resolved bytes, changed
  predecessor generation, missing output/evidence, changed catalog/target/policy,
  incomplete capability binding and missing receipt;
- a diamond pins all ancestors and exact consumed output triples; regeneration of an
  ancestor cannot satisfy an old join;
- final-phase failure injection after root/child reservation, capability hold,
  dispatch intent, event and revision leaves no partial admission while preserving
  committed preparation; edge insertion is failure-injected in Phase P;
- two separate connections with `max_parallel=1` admit exactly one intent;
- two workflows competing for one global target hold admit at most the policy slot
  limit, including historical unknown/isolated reservations;
- root sums include all steps and generations once, never root `charged_*` twice,
  and reject unknown/incomplete usage conservatively;
- late original usage marks a settled sibling/historical row dirty; root admission
  rejects before the next projection tick and re-evaluates after exact projection;
- one child cannot exceed its envelope or borrow a sibling’s reservation;
- same-token replay is exact; conflicting payload/edge/binding is rejected.

### Executor/recovery gate (future; not shipped)

- the current executor cannot consume a DAG intent before the schema-aware gate;
- after the gate is implemented, crash points before sending, after `sending`,
  after external creation, after binding, after publication and before settlement
  recover the same token exactly once;
- stop/cancel/reconciliation preserve unknown occupancy until authoritative proof;
- backup/restore preserves edges, root/child reservations, receipts and intents and
  keeps admission disabled until the release gate passes.

## Verification and release gates

Every implementation stage runs the focused DAG suites plus the affected original
repository, input, capability, budget, dispatch, control, backup and migration
suites. It also runs full Ruff, Python 3.10 AST parsing, UTF-8/no-BOM and
`git diff --check`. A reviewer records SQL scope/`LIMIT` behavior and verifies that
no physical I/O or network call occurs while the platform writer is held.

The release remains default-off until all of the following are true:

1. a concrete read-only executor has a real fixed target and tests proving its
   restrictions; the A0 diagnostic is not this proof;
2. preparation/receipt and final admission are separate, replay-safe transactions;
3. root/child usage enforcement and max-parallel/capability occupancy use the
   original tables and exact historical ranges;
4. the downstream executor, recovery and control paths are schema-aware;
5. concurrency, crash, stale-generation, unknown-usage, backup/restore and failure
   injection tests pass;
6. Root approves the migration/marker and file ownership for the consuming release.

Until then, a DAG execution fact or read-only declaration is a useful explanation
of what would be admissible, not an authorization to run.

## Proposal freeze evidence

At the D2d2 proposal freeze, only this Markdown file was added by the proposal
worker. No code, schema, configuration or test was part of that worker's change.
The current edit is a reconciliation addendum; it records the already delivered
P0/P1/D2d3/D2e checkpoints and does not qualify execution. The proposal was
cross-reviewed against original repository/input/usage/capability/
coordinator source. It incorporates the generation-pin persistence gap, async
receipt boundary, and the pre-P0 scheduler-ingress assumption (superseded by the
preparation-aware coordinator path), dirty late-usage projection,
all-generation occupancy and node-versus-Hub target distinctions. Root selects
implementation scopes separately.

Document-only verification: strict UTF-8 without BOM/NUL, no trailing whitespace,
balanced fenced code blocks, four existing relative document links and
`git diff --check`. No implementation tests are claimed for this proposal; the
RED/fault matrices are requirements for future approved stages.

## Root disposition / 2026-12-03

### D2d2 pure candidate checkpoint

The bounded candidate contract is now implemented in
`hub/domain/workflow_dag_admission.py` with focused tests in
`tests/test_workflow_dag_admission.py`. It validates the original workflow
scope, current generation/revision and contract/resolved/source/target/
qualification digests, requires `ready` plus `open`, and rejects duplicate or
cross-scope ancestor generation pins. Its `DagAdmissionDecision` is an
observation only and always exposes `execution_authorized == False`.

The implementation is pure and read-only: it performs no SQLite or Hub I/O and
writes no dispatch, budget, capability or lease rows. Root review added exact
scope revision binding, unique predecessor steps (excluding the consumer), and
bounded duplicate/depth-aware JSON parsing. The initial module-collection RED
was followed by behavior-level regressions; its initial focused result was
**12 passed** (historical selection). Final same-writer admission and every
positive execution/recovery gate remain future work.

### D2d4 original-writer budget observation checkpoint (2026-12-04)

The current feature worktree adds an independently default-off budget
precheck, wired through the existing coordinator and original
`WorkflowRepository`. For one eligible prepared step per coordinator tick, the
repository opens its existing `BEGIN IMMEDIATE` transaction, applies the
schema-2 claim/revision and creation-open fences, re-reads current execution
facts, validates the ready graph projection, and passes the same connection to
`WorkflowDagBudgetReader`. The reader validates bounded all-generation
root/child/dispatch/check inventory and computes conservative occupancy. The
result is a frozen scoped `DagBudgetPrecheckObservation` whose
`execution_authorized` property is always false.

This observation writes no root or child reservation, capability hold, dispatch,
command/outbox, lease, settlement, event, or ArtifactStore data. It does not
change the execution boundary: the coordinator still stops at preparation, and
the final same-writer admission API remains unimplemented. Both repository and
coordinator gates default to false and composition rejects mismatched values.

Fresh Root verification on 2026-12-04:

```text
PYTHONPATH=. /opt/homebrew/bin/python3.14 -m pytest -q \
  tests/test_workflow_dag_budget_precheck_coordinator.py \
  tests/test_workflow_dag_budget.py \
  tests/test_workflow_dag_preparation_coordinator.py \
  tests/test_workflow_dag_preparation_repository.py \
  tests/test_workflow_dag_execution_reader.py \
  tests/test_workflow_dag_execution_facts.py \
  tests/test_workflow_coordinator.py tests/test_workflow_repository.py \
  tests/test_workflow_dag_projection.py
872 passed in 48.78s
```

The selection proves the scoped precheck and its listed compatibility
regressions only; it is not a DAG execution, admission, physical-isolation, or
production release qualification. Full Ruff checks for the touched precheck
implementation files and `git diff --check` passed in the current worktree.

The readiness audit also reran the existing Node and backup boundaries on this
worktree (2026-12-04):

```text
PYTHONPATH=. /opt/homebrew/bin/python3.14 -m pytest -q \
  tests/test_node_journal_dag_binding.py \
  tests/test_workflow_dag_command_consumer.py \
  tests/test_workflow_dag_node_runtime_seam.py
105 passed in 1.28s

PYTHONPATH=. /opt/homebrew/bin/python3.14 -m pytest -q \
  tests/test_workflow_dag_preparation_backup.py \
  tests/test_workflow_dag_preparation_migration.py \
  tests/test_platform_backup.py tests/test_platform_backup_encrypted.py
284 passed in 60.50s
```

The first selection proves only immutable NodeJournal association, request
validation and the current explicit DAG execution rejection. The second proves
prepared-only migration/backup and existing platform backup behavior. Neither
selection proves positive admission, live fixed-test execution, physical
qualification, terminal proof settlement or an admitted-workflow restore.

Root accepts the architectural constraints and the cross-review findings recorded
above. The frozen worker proposal was SHA256
`cdf78e3c04a9fcaab0f04a6c7e36d4e8990aa03799bd3743daedfca212346718`
before this review record was added. This is document evidence, not code or
execution qualification.

**A0 is not selected for implementation.** Adding only a fixed unsupported field
to the compact repository snapshot does not provide enough product value for an
independent code checkpoint. Root instead assigned a bounded, consumed read-only
operator HTTP/UI slice using complete D2d1 facts/projection. Its new plan owns the
exact DTO and file map. Original v1 DTOs and integration/acceptance/control
authority remain guarded. Stage P preparation/receipt is delivered locally and
stops at `ready`; the admission, dispatch, settlement, control/recovery and
physical isolation stages above remain requirements for the following executable
release. Making a graph visible does not complete those stages.

## Admission readiness audit / 2026-12-04

This audit traced the installed writer, migration declarations, receipt validator,
Node request consumer, journal association, stop/proof types and backup validator.
It is a source/test review, not a claim that the full execution matrix was run.
The evidence does not show a complete positive admission path or an independently
useful positive admission-only code slice.

| Authority | Observed real behavior | Missing for positive DAG execution |
|---|---|---|
| Original workflow writer | `WorkflowRepository.transaction(write=True)` owns the original `BEGIN IMMEDIATE`; `_connection` verifies that a supplied transaction belongs to the same database and scopes nested work with a savepoint. Existing `admit_step` and dispatch lifecycle remain schema-1 guarded. D2d4 budget precheck shares the original writer but is observation-only. | No schema-2 writer re-reads and commits claim/revision, definition/resolved pins, frozen ancestor edges, signed input receipts, budgets, capability binding, dispatch and fixed-test context as one transaction. Do not create an unsupported-only public facade. |
| Migration and stored execution declarations | D2a optionally installs exact `workflow_dag_edges`, `workflow_dag_root_reservations` and `workflow_dag_writer_leases` declarations under the existing backed-up migration. They are dormant schema, not evidence of a writer or consumer. Preparation is at reader 20; no fixed-test execution reader/marker is installed. | A reviewed fixed-test association plus exact aggregate inspector/reader/migration is absent. Reader 20 must retain its prepared-only interpretation. |
| Input and result receipts | `node_input_receipts_ready` validates succeeded signed receive commands against the frozen step/generation and input digest. This proves input transfer only. | There is no Hub original-command terminal-proof consumer that authenticates a fixed-test result, report, Node boot/qualification and closed resource domain, then writes publication/evidence and settles original budget/holds. |
| Target and capability | Existing registration and capability admission are for schema 1. Pure `RegisteredDagFixedTest` and `NodeSandboxQualification` values exist, but no trusted DAG registration/qualification source is consumed by coordinator admission. | Need a fixed-test registration resolved by original composition, same-connection capability selection/hold, current Node/credential/offer/policy checks, boot/profile validity and global physical-slot conflict enforcement. A graph `read_only` flag, adapter, pure qualification DTO or candidate binding cannot substitute. |
| Node runtime and first claim | `_parse_dag_command` verifies a signed DAG envelope and cross-checks request/context fields. `NodeRemoteTestExecutor.execute` then raises `dag_fixed_test_execution_unavailable` for a valid DAG request. `NodeJournal` can atomically retain first-claim identity association; those digests are not qualification, a physical pin, or authorization. | No real DAG command consumer runs the fixed runner after checking a retained qualification and physical resource; no authenticated, recovery-safe terminal result/stop-proof is consumed by Hub. The existing Node journal does not close admission, replay safety or release by itself. |
| Budget, stop and recovery | D2d4 observes bounded root/child history. Pure terminal-proof contracts exist. D2e `retry`/`invalidate` are default-off generation controls. | No schema-2 budget admission/projector, fixed-test zero-usage proof consumer, end-to-end cancel/stop/reconcile, unknown occupancy release, or same-token dispatch recovery is wired. `workflow_fixed_test_usage` is currently a read-only candidate and returns no zero usage. |
| Backup and restore | The original platform backup validates preparation facts and artifacts. `_validate_prepared_workflows` deliberately rejects any DAG dispatch, budget reservation, capability hold/binding, root reservation or writer lease as `workflow_preparation_execution_unsupported`. | No admitted-workflow offline closure, candidate execution reader, migration or frozen restore contract exists. Do not weaken this guard to make a partial admission footprint back up. |

The smallest useful next implementation is therefore the planned fixed-test vertical
execution release, not an admission writer alone: continue through the owned tasks in
[DAG Fixed-test Execution](2026-12-03-dag-fixed-test-execution.md), then review the
real end-to-end evidence before enabling its target. Keep intermediate candidate,
budget, registration, Node and reader work default-off and do not represent any one
of them as supported DAG execution.

### Exact first RED and required observations

Add the first integration RED as
`tests/test_workflow_dag_fixed_test_integration.py::test_registered_dag_test_runs_once_through_original_coordinator_and_node`.
Build the fixture through the real trusted fixed-test registration and original
workflow coordinator: create a schema-2 fixed-test graph, claim it, prepare and
freeze the current generation, complete its signed Node input receive, and supply
a current qualified Node fixture. Drive the normal coordinator/dispatcher/NodeClient
path rather than calling an admission helper or synthesizing a successful binding.
The positive assertion is one original dispatch and one actual fixed `pytest`
invocation, followed by an authenticated terminal receipt, complete report/evidence,
settled original child/root budget and released original holds only after closure;
there must be no provider `Run`, message or usage row. The test must record real
failure evidence before implementation. On this audited tree, preparation currently
stops at `ready` with zero execution footprint; a valid manually presented DAG
command is explicitly rejected by the current Node consumer with
`dag_fixed_test_execution_unavailable`.

Before admission can be implemented, the execution plan's Task 1–3/7 prerequisites
must supply a trusted exact contract, unadmitted context, budget/proof participant
and actual qualified isolated Node target. Task 4 must then add the original-writer
RED and prove rollback leaves **no** partial root/child reservation, capability
hold/binding, lease, context or dispatch. Task 5/6/8/9 and the integration RED above
must prove the same dispatch reaches the actual consumer, result, stop/recovery and
backup authorities. Admission must remain unavailable if any of those assertions
is not met.

Additional negative cases for that vertical RED are: changed claim/revision after
candidate creation; changed ancestor generation or resolved digest; absent, failed
or wrong-generation signed receive receipt; changed Node credential/offer/boot or
expired qualification; root/child or global physical slot exhausted; duplicate
dispatch delivery after Node restart; cancellation with unknown stop outcome; late
terminal proof after generation retry; and backup/restore of a live or unknown
execution. Each must retain conservative occupancy and must not run pytest twice.

No positive admission slice was found in this audit. The delivered preparation,
input-receipt validation, pure contracts, journal identity association and budget
precheck are useful prerequisites, but none has an execution consumer capable of
completing the original dispatch lifecycle. All admission interfaces above remain
future design only until the actual fixed-test vertical caller and its full consumer
closure are reviewed.
