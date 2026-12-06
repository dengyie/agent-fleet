# DAG P1 Prior-Code Preparation Implementation Plan

> **For agentic workers:** This plan is an implementation contract for a Root-reviewed P1 slice. Root assigns file owners and reviews the internal interfaces before code changes. The plan author owns this file only. Implement in the approved feature worktree; do not stage or rewrite another worker's changes.

**Goal:** Resolve a DAG consumer's `PriorOutputReference` to an exact historical `code_revision` output by reading and validating its bounded publication envelope, then carry that immutable result through preparation, original Node input receipt validation, backup inspection, and frozen restore without authorizing checkout or execution.

**Architecture:** Select only code outputs actually consumed by the chosen historical generation. Read their immutable publication envelopes from the original `ArtifactStore` under `artifact_snapshot_barrier` and before any SQLite writer. Parse bytes with the existing pure `WorkflowExternalOutputs._source` parser and declared output `result_schema`. Bind each result to its complete historical producer generation, output key, publication artifact triple, and source-bundle triple. The original preparation writer and original `CommandRepository.record_receipt` writer re-read their database authorities and perform pure validation against those exact materials. Backup validation performs the equivalent check from the staged artifact tree. Prepared bytes and materials remain ephemeral; the existing resolved snapshot, generation edges, input refs, command/outbox, and Node receipt remain the durable authorities.

**Tech Stack:** Existing Python 3.10+, SQLite, original `WorkflowRepository` and `CommandRepository`, original `ArtifactStore`, `artifact_snapshot_barrier`, Ed25519 receive grants and Node receipts, original backup/restore implementation, pytest, and Ruff. No new dependency, endpoint, command store, ledger, scheduler, execution adapter, or preparation schema.

## Global Constraints

- Implement only on the Root-approved feature branch/worktree after checking branch, status, and worktree list. Preserve unrelated edits and staging exactly.
- Use UTF-8 without BOM for all files. Do not make an Obsidian-vault edit as part of this plan.
- Treat [the P0 Phase P plan](2026-12-03-dag-phase-p-preparation.md) and [D2d2 atomic admission contract](2026-12-03-dag-atomic-admission.md) as authority. This P1 plan extends P0's explicit unsupported boundary; it does not revise D2d2 admission or enable DAG execution.
- Do not remove `dag_code_output_preparation_unsupported` until every gate in this plan passes, including the original Node receipt and staged backup/restore paths.
- A publication envelope is metadata plus bounded JSON bytes. A validated `CodeRevisionReference` proves only the existing declared linkage. It does not prove archive contents, checkout safety, build reproducibility, provider identity, adapter qualification, or permission to execute.
- Never download, extract, inspect, or build a source bundle in Hub. The source-bundle triple must be scoped and available in the original `ArtifactStore`; normal original Node receive transports it under the existing signed grant and receipt protocol.
- The envelope is at most 65,536 bytes; all envelopes read for one consumer are at most 1,048,576 bytes. Bound counts by the existing maximum of 32 consumer refs. Reject over-limit facts before reading bytes and read at most declared size + 1.
- Artifact reads happen only outside SQLite write transactions and while holding `artifact_snapshot_barrier` from before manifest lookup through `open_verified` and envelope parsing. For initial preparation, acquire the barrier before the original platform writer and keep it through commit so a source bundle cannot be deleted between pre-read and durable `input:*` reference creation; the writer performs pure validation only and calls no ArtifactStore, filesystem, archive, or network API. This follows the established artifact-barrier → platform-writer lock order used by additive migrations. For receipt preflight, close all handles before the original writer; the Node already received bytes through the original content route, so a later deletion cannot change those bytes or grant identity. Deletion after preparation commit but before Node content delivery is an availability failure: the original content route/receipt path fails closed and the consumer stays non-ready; no new grant or silent refresh is permitted. Artifact retention/pinning beyond the original reference tables is outside P1.
- Compare full identity: owner, workspace, workflow, producer step, producer generation, output key, publication artifact ID/SHA-256/size, parsed repository/base/head/tree identity, and source-bundle artifact ID/SHA-256/size. A current output with the same step key, output key, or bytes cannot substitute for the historical generation.
- Only select consumed prior-code refs from the consumer's stored contract/context. Do not require or read unrelated code outputs elsewhere in the DAG. Reject duplicate, missing, extra, stale, ambiguous, cross-scope, or internally conflicting materials.
- Reuse the original pure parser, `result_schema`, exact `ArtifactStore`, existing signed receive command, credential/lease checks, command status transitions, durable Node journal and receipt guard. No alternate endpoint or result-signature protocol.
- Preserve schema-1 execution and receipt behavior. Keep the P0 no-dispatch/no-budget/no-capability/no-writer-lease boundary and all default-off/frozen-restore gates.
- P1 materials are ephemeral and must not be persisted. Reader 20 remains the selected marker; this slice does not change DDL, marker, indexes, or migration. If implementation evidence shows a new durable field/table is unavoidable, stop at the interface review and return a revised storage proposal to Root instead of silently changing the schema.
- Preserve idempotent preparation and terminal receipt replay. A terminal Node replay must not require publication artifacts to remain readable; it must continue to use the already-committed exact credential, result, command, and lease semantics.

## Frozen support contract

The one newly supported family is a consumer input or context reference whose declared `PriorOutputReference` points to a required `code_revision` output of a succeeded, validated historical producer generation in that consumer's complete ancestor closure. Resolution produces the `CodeRevisionReference` encoded by the envelope, including the source-bundle triple. The exact prepared generation continues to pin all transitive ancestor generations, including ancestors that provide no consumed output.

Direct code references remain under the existing P0 behavior. Artifact prior outputs remain unchanged. Unconsumed code outputs retain their existing P0 metadata and required-output checks; this plan does not parse those envelopes. Memory/live-context resolution remains unsupported unless a separate reviewed resolver already covers it. No checkout, `verify_source_stream`, source extraction, build, provider/backend qualification, dispatch, or execution gate is added.

The runtime data flow must be:

```text
original bounded current facts + exact historical preparation facts
  -> select this consumer's code PriorOutputReferences only
  -> barrier-protected ArtifactStore manifest/open_verified outside writer
  -> exact pure parse/schema/hash/history linkage
  -> same original preparation writer re-reads facts and validates materials
  -> freeze resolved code ref + full ancestor edges + input refs + original receive grant
  -> existing Node /content and /receipts endpoints
  -> receipt preflight outside writer + same CommandRepository writer re-read/guard
  -> next preparation/readiness check accepts exact original Node receipt
  -> staged backup artifact closure verifies the same linkage; restore remains frozen
```

## Verified source map

Paths are repository-relative to the `agent-fleet` root. Re-run `rg` for symbols before editing because shared work can move line numbers.

| File | Existing boundary | P1 obligation |
|---|---|---|
| `hub/domain/workflow_dag_preparation.py` | `DagGenerationRef`, `DagPreparedGenerationFacts`, `DagPreparationCandidate`, `_reject_prior_code`, `_rebuild`, and candidate/live/persisted validators retain exact generation history but reject prior code. | Add a bounded immutable envelope-material DTO whose producer is a full `DagGenerationRef`; carry selected materials on the ephemeral candidate; permit only the exact material-resolved references while preserving all existing history and zero-execution checks. |
| `hub/infrastructure/workflow_dag_preparation_reader.py` | `WorkflowDagPreparationReader.read` reads exact consumer, ancestor edges, producer rows, output triples, evidence, and footprint on the original read transaction. | Expose/use the exact historical envelope output identity and declared output spec without substituting current-generation data; keep SQL metadata-only and bounded. |
| `hub/infrastructure/workflow_dag_code_publications.py` | `DagCodePublicationMaterial` and parser already read `DagExecutionFacts` materials, use `_source`, and enforce 65,536/1,048,576-byte limits; `validated_code_publications` currently expects all code outputs in current facts. | Extend pure selection/validation for requested code-output identities, plus an exact historical-generation material path. Keep the existing current resolver compatible and ensure extraneous/unrequested materials fail. |
| `hub/infrastructure/workflow_dag_execution_adapter.py` | `resolve_execution_contract` validates supplied code materials before mapping current outputs. | Select only references in the consumer's actual input/context binding set and request only those envelope materials; preserve full fact validation and output-spec constraints. |
| `hub/infrastructure/workflow_input_resolver.py` | Resolves the original authorized inputs against current DAG facts, outside the preparation writer. | Return the historical producer-generation identity alongside selected prior-code materials and pass both to the preparation candidate. Do not use current same-step facts for a frozen historical reference. |
| `hub/infrastructure/workflow_dag_preparation_repository.py` | `freeze`, `_history`, and `mark_ready` re-fence and re-read facts in the original writer. | Accept ephemeral materials, re-read exact original history under the writer, revalidate pure material linkage before any freeze/ready mutation, and pass the exact material set through idempotent replay. No ArtifactStore access in this repository. |
| `hub/infrastructure/workflow_repository.py` | `freeze_inputs` and `mark_dag_inputs_ready` are the existing repository seam and preparation gate. | Add explicit internal parameter/port plumbing only; keep v1 methods unchanged and keep the same writer/fence/CAS. |
| `hub/application/workflow_coordinator.py` | Owns the original preparation tick and currently coordinates facts/resolution and readiness. | Ensure every selected code envelope is prefetched outside the writer, then send candidate/materials to the original repository seam. Ready checking also obtains materials outside its writer when revalidation needs them. No second coordinator. |
| `hub/application/artifact_input_service.py` | Owns original ArtifactStore metadata and content reads; preparation validates input refs before repository commit. | Own the barrier-protected code material pre-read for preparation, readiness, and receipt preflight; close the barrier before any database writer. Preserve normal source-bundle content streaming. |
| `hub/infrastructure/artifact_input_repository.py` | `_dag_command`, `authorize`, `receipt_guard`, and `node_input_receipts_ready` validate frozen scope, signed command set, Node credential, and receipt. | Add pure exact code-material/history checks at preparation and receipt writer boundaries; preserve authorization against the frozen resolved snapshot and the existing source-bundle grant/result tuple. |
| `hub/infrastructure/command_repository.py` | `record_receipt` obtains `BEGIN IMMEDIATE` before reading the command and invoking `artifact_receive_guard`. | Add an explicit internal, composition-wired artifact-receive preflight before the writer. Re-read command/status/Node identity read-only, pre-read materials outside the writer, pass only data to the existing same-writer guard, and preserve all lease, credential, expiry, terminal, and result behavior. |
| `hub/composition/workflows.py` | Wires the original `ArtifactInputService`, `ArtifactInputRepository`, and `CommandRepository.artifact_receive_guard`. | Wire one explicit internal preflight callback to the original command repository and the ArtifactInputService; do not add HTTP routes or an alternate receipt authority. |
| `hub/infrastructure/platform_backup.py` | `_validate_prepared_workflows` validates persisted semantics; `_workflow_contract` checks artifacts against the already-staged `artifacts/<id>/content` inventory before restore. | Parse selected historical publication envelopes from the staged artifact tree and verify the same consumer/producers/spec/hash/source-bundle linkage. Do not call the live ArtifactStore or bypass staged inventory checks. |
| `hub/infrastructure/workflow_schema.py`, `hub/infrastructure/workflow_preparation_schema.py` | Reader20 supports the current additive preparation metadata/index declarations and backed-up 19→20 migration. | Make no change unless required by a separately Root-approved storage amendment. Demonstrate that transient code materials need no new schema. |

Tests extend the corresponding original suites rather than introducing fake production ports: `tests/test_workflow_dag_code_publications.py`, `tests/test_workflow_dag_preparation_contract.py`, `tests/test_workflow_dag_preparation_reader.py`, `tests/test_workflow_dag_preparation_repository.py`, `tests/test_workflow_dag_preparation_coordinator.py`, `tests/test_workflow_dag_preparation_integration.py`, `tests/test_workflow_dag_preparation_receipts.py`, `tests/test_workflow_dag_preparation_backup.py`, `tests/test_workflow_dag_preparation_migration.py`, `tests/test_artifact_input.py`, `tests/test_platform_command_timing.py`, `tests/test_platform_delivery.py`, and `tests/test_platform_node_routes.py`. Also extend any additional exact existing receipt-guard suite found by `rg -n "record_receipt|artifact_receive_guard" tests`; do not invent a separate receipt endpoint test in place of it.

## Implementation tasks

### Task 1 — Freeze the historical material and selected-ref contract

**Files:** `hub/domain/workflow_dag_preparation.py`, `hub/infrastructure/workflow_dag_code_publications.py`, `hub/infrastructure/workflow_dag_preparation_reader.py`, `tests/test_workflow_dag_preparation_contract.py`, `tests/test_workflow_dag_code_publications.py`, and `tests/test_workflow_dag_preparation_reader.py`.

- [x] Add a frozen, slotted `DagPreparedCodeMaterial` (or Root-reviewed equivalent) with exactly the preparation scope, full historical producer `DagGenerationRef`, output key, publication `ArtifactReference`, bounded raw bytes, and source-bundle `ArtifactReference`. Add it to the bounded `_shape` contract; reject subclasses, missing slots, mutable payload aliases, oversized bytes, invalid scalars, and consumer bundles exceeding 32 inputs.
- [x] Add an exact selector derived from `consumer.step.contract_snapshot` input/context refs. It returns only `(producer generation, output key)` pairs whose original declared output spec is `code_revision`. Verify each selected producer is in the complete stored ancestor edge closure, succeeded, has the required output, has a valid declared `result_schema`, and retains its exact historical row/output triple.
- [x] Add a pure historical material validator. It verifies exact scope and producer generation, one material per selected ref, no extra material, publication triple equality to the historical `workflow_artifact_refs`/reader output, SHA-256 and exact size, `_source(raw, spec)` parser/schema result, source-bundle triple equality, and identity consistency against every artifact/code reference already present in the consumer's resolved snapshot and historical output/evidence facts.
- [x] Generalize current code material validation to accept an explicit requested-output set. Preserve the old exact-all behavior only for callers that explicitly request all outputs; `resolve_execution_contract` passes the actual code `PriorOutputReference` set. Unconsumed code publications are never read as a side effect of resolving one consumer.
- [x] Replace the unconditional prior-code refusal only where the supplied validated material proves exact linkage. Missing materials still raise `dag_code_output_resolution_required`; invalid, stale, conflicting, or malformed materials fail closed using the existing `dag_code_publication_invalid`, `dag_preparation_facts_invalid`, and conflict families.
- [x] Add RED tests for historical generation substitution despite identical bytes/current step, wrong output key/spec, cross-scope publication, wrong envelope hash/size, malformed/duplicate/unknown envelope fields, `result_schema` failure, wrong source-bundle triple, duplicate/missing/extra material, direct-code identity conflict, code-vs-artifact ID conflict, and irrelevant unconsumed code output not being required.

**Verification (RED then GREEN):**

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_workflow_dag_code_publications.py tests/test_workflow_dag_preparation_contract.py tests/test_workflow_dag_preparation_reader.py -q -p no:cacheprovider --tb=short
```

Expected: new focused tests fail before implementation for missing historical selection/material linkage, then all pass; existing P0 artifact/direct-code/no-input historical behavior remains unchanged.

### Task 2 — Bounded original-store material pre-read

**Files:** `hub/infrastructure/workflow_dag_code_publications.py`, `hub/application/artifact_input_service.py`, `hub/platform/artifact_lock.py` only if a reviewed helper is required, and `tests/test_workflow_dag_code_publications.py` / `tests/test_artifact_input.py`.

- [x] Implement one original-ArtifactStore reader for selected historical materials. Require the exact `ArtifactStore` implementation already supplied by composition; verify the manifest's owner/workspace/artifact ID/SHA/size/ready status; acquire `artifact_snapshot_barrier` before manifest lookup; open with `open_verified`; read only `declared_size + 1`; verify exact length/hash; parse with the existing pure output parser; verify the source-bundle manifest triple; close all handles before entering the writer. For preparation, keep the barrier held until the original writer commits the matching durable input refs. For receipt preflight, release it before the original command writer and preserve the fail-closed availability behavior in the global constraints.
- [x] Enforce 65,536 bytes per publication and 1,048,576 bytes total before any read. Preserve fixed integer arithmetic and fail closed for malformed manifests, unavailable artifact storage, short/long reads, digest mismatch, parser errors, and barrier/open errors. No archive bytes are opened.
- [x] Keep ArtifactStore reads outside all writer transactions. Add connection/transaction traps proving material preparation does not call `open_verified` or `get` while the preparation or command connection has `in_transaction` with a write transaction.
- [x] Test artifact snapshot interleavings: a publication/GC participant cannot remove or replace content while pre-read holds the barrier; preparation retains the barrier through the original writer commit, after which a deletion before Node delivery makes the existing content/receipt flow fail closed and leaves the consumer non-ready; a concurrent history update is still rejected by the later database recheck rather than accepted from stale material.
- [x] Do not change global `ArtifactStore` lock semantics unless tests establish a missing protocol. `open_verified` by itself is not the snapshot barrier.

**Verification (RED then GREEN):**

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_workflow_dag_code_publications.py tests/test_artifact_input.py -q -p no:cacheprovider --tb=short
```

Expected: byte, manifest, barrier, total-budget and no-writer-I/O regressions fail before implementation and pass afterward; artifact input v1 tests remain green.

### Task 3 — Carry exact materials through resolver and candidate preparation

**Files:** `hub/infrastructure/workflow_dag_execution_adapter.py`, `hub/infrastructure/workflow_input_resolver.py`, `hub/domain/workflow_dag_preparation.py`, `hub/application/workflow_coordinator.py`, `hub/application/artifact_input_service.py`, and `tests/test_workflow_dag_preparation_coordinator.py` / `tests/test_workflow_dag_preparation_integration.py`.

- [x] Resolve the consumer's original stored input and context references first. Derive code-envelope requests from those exact `PriorOutputReference` values and their historical producer generations, not from all `DagExecutionFacts.outputs`.
- [x] Under the artifact snapshot barrier, read only the selected materials. Construct the `DagPreparationCandidate` with its exact ephemeral material tuple and complete historical edge closure. No raw artifact ID, output name, source bundle, or producer generation is accepted from caller input independently of repository facts.
- [x] Run existing `resolve_dag_contract`/core contract normalization with the material-derived `CodeRevisionReference`. Verify the resolved canonical snapshot/digest and immutable producer pins equal the exact historical output identity. Do not add code-specific state to the durable snapshot beyond the already-resolved original `CodeRevisionReference` and full generation edges.
- [x] Preserve the existing artifact prior-reference resolver, direct code references, empty-input roots, Hub-consumed roots, node target/alias selection, wait deadlines, and original coordinator action budget. A consumer that has no prior code ref has an empty material set and incurs no code-envelope read.
- [x] Add coordinator RED tests for required code prior output ready on a prior generation; unrelated code outputs not fetched; same-step current generation cannot replace historical generation; raw bytes read before writer; candidate values cannot inject a different publication/source bundle; stale candidate is rejected after a producer or contract changes; and no executor/provider/admission call occurs.

**Verification (RED then GREEN):**

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_workflow_dag_preparation_coordinator.py tests/test_workflow_dag_preparation_integration.py tests/test_workflow_dag_execution_adapter.py tests/test_workflow_dag_code_publications.py -q -p no:cacheprovider --tb=short
```

Expected: selected prior-code preparation resolves to the exact source-bundle triple and stages only the existing original Node receive command; every P0 unsupported family and no-execution assertion remains intact.

### Task 4 — Revalidate materials in original preparation and readiness writers

**Files:** `hub/infrastructure/workflow_dag_preparation_repository.py`, `hub/infrastructure/workflow_repository.py`, `hub/infrastructure/workflow_dag_preparation_reader.py`, `hub/application/workflow_coordinator.py`, and `tests/test_workflow_dag_preparation_repository.py` / `tests/test_workflow_dag_preparation_receipts.py`.

- [x] Pass ephemeral materials through the original freeze/ready repository methods. Keep the public `WorkflowRepository` writer as the sole transaction/fence authority; use the same existing `BEGIN IMMEDIATE` connection and preparation claim/revision CAS.
- [x] In `freeze`, re-read current execution facts and exact historical preparation facts under the writer. Recompute the consumer's required code-ref set and historical output-spec mapping. Purely validate the supplied materials against those freshly read facts before inserting edges, input refs, commands/outbox, events, state changes, or revision updates.
- [x] In idempotent replay, verify the already-persisted resolved bytes/digest and complete ancestor edges still match the exact candidate and materials. Never refresh the frozen producer generation or substitute equal bytes from a newer generation.
- [x] In `mark_ready`, perform envelope ArtifactStore pre-read before entering the writer, then re-read history, resolved snapshot, command set, and exact Node receive receipts within the writer. Pass the freshly obtained material to pure validation. Do not perform artifact I/O from `_history`, the reader, `freeze`, `mark_ready`, or `node_input_receipts_ready`.
- [x] Keep all existing transaction rollback guarantees. If any material, history, pin, receipt, deadline, command, or revision check fails, the complete logical DB inventory, event sequence, frozen state and original command set remain unchanged.
- [x] Test race points between pre-read and writer acquisition: changed workflow revision, regenerated producer, changed historical output row, changed envelope reference, changed resolved digest, missing source-bundle manifest, and command/receipt mismatch all fail before write or roll the transaction back exactly.

**Verification (RED then GREEN):**

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_workflow_dag_preparation_repository.py tests/test_workflow_dag_preparation_receipts.py tests/test_workflow_dag_preparation_integration.py tests/test_workflow_dag_preparation_coordinator.py -q -p no:cacheprovider --tb=short
```

Expected: exact material-to-history comparison occurs under the original writer; no platform-writer path performs ArtifactStore or filesystem I/O; all P0 replay, CAS, deadline and rollback tests remain green.

### Task 5 — Add transaction-external preflight to the original Node receipt ingress

**Files:** `hub/infrastructure/command_repository.py`, `hub/infrastructure/artifact_input_repository.py`, `hub/application/artifact_input_service.py`, `hub/composition/workflows.py`, and the existing command-repository/service, `tests/test_artifact_input.py`, `tests/test_platform_node_routes.py`, and `tests/test_workflow_dag_preparation_receipts.py` suites.

- [x] Add one explicit internal `artifact_receive_preflight` callback to `CommandRepository`, wired only by the existing composition root. Do not change `hub/http/node_routes.py` into a new route or add an alternate receipt store.
- [x] Before `record_receipt` opens `BEGIN IMMEDIATE`, have the callback perform a short original read transaction that validates command existence, owner, target Node, current Node credential, `artifact.receive` action, workflow/generation/target/digest, and current nonterminal status. Close that read transaction before barrier-protected ArtifactStore access.
- [x] Pre-read only publication materials required to prove the exact source bundle authorized for this receipt command. Return an immutable material tuple; do not return an open handle, connection, callback, filesystem path, or authorization boolean. For v1 or terminal commands, return no materials and perform no code-envelope I/O.
- [x] After preflight, `record_receipt` enters its existing writer and re-reads the command. Preserve the same command identity, credential revocation check, worker lease, expiry settlement, terminal result replay, owner/Node checks, and status transition. Invoke the original `artifact_receive_guard` in that writer with the ephemeral materials; the guard re-reads live command/workflow facts and performs only pure exact history/material validation.
- [x] If the command becomes terminal between the external preflight and the writer, ignore unused pre-read materials and retain the original idempotent replay result/equality checks. A request observed as terminal by the preflight must never require the envelope artifacts to exist.
- [x] Validate the code envelope against the exact source-bundle `ReceiveRequest`, deterministic signed grant and command argument set; a forged Hub artifact reference, changed grant, changed source bundle, another generation's receipt, revoked credential, wrong Node, missing lease, expired lease, malformed result, or stale command remains rejected.
- [x] Guard ordering must not turn a Hub command intent into a receipt. Successful receive is committed only by the existing original authenticated Node receipt path. Existing lost-ack retries remain exact idempotent replays.
- [x] Add tests proving `BEGIN IMMEDIATE` is not active during preflight I/O; the same writer rechecks DB state after a delayed preflight; no second endpoint/store appears; terminal replay works with publication artifacts unavailable; no preflight occurs for schema-1 or unrelated receipts; credential/lease/expiry races preserve current outcomes; and real Node route receipt still returns the original shape.

**Verification (RED then GREEN):**

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_artifact_input.py tests/test_platform_node_routes.py tests/test_workflow_dag_preparation_receipts.py tests/test_platform_command_timing.py tests/test_platform_delivery.py tests/test_node_command_control.py -q -p no:cacheprovider --tb=short
```

Before fixing the original command-suite path, locate it with:

```bash
rg -n "record_receipt|artifact_receive_guard" tests
```

Expected: the selected suite includes the original `CommandRepository`/`CommandDeliveryService` regressions found by that search. Do not claim Node-path coverage from a fake guard-only unit test.

### Task 6 — Verify staged backup and frozen restore closure without a schema bump

**Files:** `hub/infrastructure/platform_backup.py`, `tests/test_workflow_dag_preparation_backup.py`, `tests/test_platform_backup.py`, `tests/test_platform_backup_encrypted.py`, and `tests/test_workflow_dag_preparation_migration.py`.

- [x] Extend `_validate_prepared_workflows` / `_workflow_contract` to derive consumed prior-code refs from the stored historical consumer contract and full ancestor generation edges.
- [x] Read envelope bytes only from the already-staged `artifacts/<artifact_id>/content` tree after the existing barrier-protected DB+artifact pair copy. Validate staged manifest owner/workspace/ID/SHA/size, byte cap/hash, existing `_source` parser and `result_schema`, exact historical producer generation/output spec, and exact resolved source-bundle triple against the staged artifact inventory.
- [x] Retain backup independence from runtime preparation/admission feature flags. Reject missing, extra/conflicting, malformed, stale-generation, wrong-source-bundle, cross-workflow, and over-limit code envelope closures with stable backup failure codes before restore succeeds.
- [x] Do not fetch from live ArtifactStore when validating a staged backup, and do not trust only DB `workflow_artifact_refs` or the signed command payload in place of envelope bytes.
- [x] Keep restore frozen. A successfully inspected P1 pair restores and remains frozen; a code envelope/linkage tamper, omitted source bundle, omitted publication, or inconsistent manifest fails inspection/restore without partially replacing the active pair.
- [x] Re-run existing reader19→20 prebackup and frozen-reader20 restore acceptance tests. Assert P1 introduces no migration, marker, DDL, catalog, index, or row changes. Preserve exact reader20 `(schema_version=1, minimum_reader_version=20)` metadata and current migration declarations.

**Verification (RED then GREEN):**

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_workflow_dag_preparation_backup.py tests/test_platform_backup.py tests/test_platform_backup_encrypted.py tests/test_workflow_dag_preparation_migration.py -q -p no:cacheprovider --tb=short
```

Expected: valid whole-pair backups pass; tampered or incomplete linkage fails from staged content; restore remains frozen; marker20 migration and prebackup behavior remain unchanged.

### Task 7 — End-to-end acceptance and P0 refusal removal gate

**Files:** only the above implementation owners' files and the above test suites. Root owns final integration review and any reciprocal documentation/index update.

- [x] Add one end-to-end test using the original repository, ArtifactStore, coordinator, `ArtifactInputService`, `CommandRepository`, `CommandDeliveryService`, and Node receipt route. Create two producer generations with the same step key and different source bundles; prove the consumer resolves and receives only the exact pinned historical generation's source bundle.
- [x] Prove an unchanged retry reuses the same generation/resolved digest/command ID/grant/arguments/signature, a regenerated producer conflicts, an envelope mutation after pre-read is caught by same-writer revalidation or immutable-store hash checks, and lost receipt acknowledgement replays the exact original result without re-reading deleted envelope material.
- [x] Add failure matrix coverage for malformed envelope, output spec violation, oversized envelope and aggregate, missing manifest, source-bundle identity mismatch, stale historical identity, changed command/Node credential/lease, preflight-to-writer database race, backup artifact omission, and restore tamper.
- [x] Assert every refusal has no unexpected dispatch, budget, capability binding/reservation, writer lease, new endpoint, executor/provider invocation, checkout, extraction, build, or source archive read.
- [x] Remove `dag_code_output_preparation_unsupported` from candidate validation only after the end-to-end, receipt preflight/writer, and staged backup gates all pass together. Preserve explicit refusals for unsupported contextual resolution and every future/unknown code publication family.
- [x] Root reviews changed files, live-vs-persisted equivalence, callback ownership, transaction boundaries, data bounds, reader20 compatibility, and original v1 command replay before accepting the P1 completion claim.

**Final focused verification:**

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
  tests/test_workflow_dag_code_publications.py \
  tests/test_workflow_dag_execution_adapter.py \
  tests/test_workflow_dag_preparation_contract.py \
  tests/test_workflow_dag_preparation_reader.py \
  tests/test_workflow_dag_preparation_repository.py \
  tests/test_workflow_dag_preparation_coordinator.py \
  tests/test_workflow_dag_preparation_integration.py \
  tests/test_workflow_dag_preparation_receipts.py \
  tests/test_workflow_dag_preparation_backup.py \
  tests/test_workflow_dag_preparation_migration.py \
  tests/test_artifact_input.py \
  tests/test_platform_node_routes.py \
  tests/test_platform_backup.py \
  tests/test_platform_backup_encrypted.py \
  tests/test_platform_command_timing.py \
  tests/test_platform_delivery.py \
  tests/test_node_command_control.py \
  -q -p no:cacheprovider --tb=short
python3 -m ruff check \
  hub/domain/workflow_dag_preparation.py \
  hub/infrastructure/workflow_dag_code_publications.py \
  hub/infrastructure/workflow_dag_preparation_reader.py \
  hub/infrastructure/workflow_dag_preparation_repository.py \
  hub/infrastructure/workflow_dag_execution_adapter.py \
  hub/infrastructure/workflow_input_resolver.py \
  hub/infrastructure/workflow_repository.py \
  hub/application/workflow_coordinator.py \
  hub/application/artifact_input_service.py \
  hub/infrastructure/artifact_input_repository.py \
  hub/infrastructure/command_repository.py \
  hub/composition/workflows.py \
  hub/infrastructure/platform_backup.py
git diff --check
```

Expected: all focused regressions and lint pass; a fresh reviewer confirms no ArtifactStore I/O under a writer and no schema change. Any failure or incomplete required suite keeps `dag_code_output_preparation_unsupported` in place.

## Reader20 compatibility decision

Reader20 already represents the reviewed P0 preparation schema and exact 19→20 migration. Historical code material is derived transiently from immutable publication artifacts and the existing history rows; P1 stores no new field and adds no queryable business table. Therefore reader20 remains sufficient and no migration or reader increment is authorized by this plan. The implementation must preserve existing reader18/19 rejection of marker20 and rerun the current migration/prebackup/frozen restore suite as an unaffected compatibility proof.

## Completion evidence register

| Gate | Required evidence | Current status |
|---|---|---|
| Exact selected-ref contract | Historical generation/output/spec selector; bounded DTO; current resolver only requests consumed code outputs | Verified in focused contract/publication/reader suites |
| Barrier-protected material read | Original ArtifactStore, per-envelope/total caps, no writer I/O, interleaving and stale-fact tests | Verified; initial preparation holds barrier through original writer |
| Preparation writer | Same-writer history/material recheck; exact resolved pin/edge set; rollback and idempotency tests | Verified in repository/coordinator/integration suites |
| Original Node receipt ingress | Explicit external preflight plus original same-writer receipt guard; v1 and terminal replay tests | Verified; receipt and Node route suites pass |
| Staged backup and restore | Exact envelope-to-source-bundle closure from staged pair; tamper/omission tests; frozen restore | Verified for plaintext/keyed staged pairs and context-only closure |
| Reader20 | Existing 19→20 prebackup and frozen restore pass without DDL/marker changes | Fresh migration/backup suites pass |
| Execution qualification | Not part of this release; DAG remains non-dispatching | Out of scope |

## Root integration evidence / 2026-12-03

The implementation remains uncommitted on branch `codex/tarobird-deep-development`; the protected `main` worktree is unchanged. Fresh verification from this worktree:

```text
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
  tests/test_workflow_dag_code_publications.py \
  tests/test_workflow_dag_execution_adapter.py \
  tests/test_workflow_dag_preparation_contract.py \
  tests/test_workflow_dag_preparation_reader.py \
  tests/test_workflow_dag_preparation_repository.py \
  tests/test_workflow_dag_preparation_coordinator.py \
  tests/test_workflow_dag_preparation_integration.py \
  tests/test_workflow_dag_prior_code_integration.py \
  tests/test_workflow_dag_preparation_receipts.py \
  tests/test_workflow_dag_preparation_backup.py \
  tests/test_workflow_dag_preparation_migration.py \
  tests/test_artifact_input.py tests/test_platform_node_routes.py \
  tests/test_platform_backup.py tests/test_platform_backup_encrypted.py \
  tests/test_platform_command_timing.py tests/test_platform_delivery.py \
  tests/test_node_command_control.py tests/test_external_agent_output_recovery.py \
  -q -p no:cacheprovider --tb=short
```

Result: **929 passed, 5 skipped** in 128.38s. The 5 skips are existing platform-specific tests. Additional fresh subsets: backup/migration **284 passed**; receipt/command/platform **183 passed, 5 skipped**; prior-code integration and preparation integration **33 passed**; external process recovery **47 passed**. `compileall -q hub tests`, `ruff check` on newly changed receipt/resolver files, and `git diff --check` pass. Remaining Ruff diagnostics in older large modules are baseline diagnostics present before this slice; the diff introduces no new diagnostics in those files.

The P1 refusal boundary remains explicit for malformed, missing, unknown, stale,
conflicting, unselected and over-limit materials. The historical consumed
publication family reaches the existing `ready`/Node receipt path only; it does
not add checkout, extraction, build, provider invocation, dispatch, execution,
schema, endpoint, or durable material storage.
