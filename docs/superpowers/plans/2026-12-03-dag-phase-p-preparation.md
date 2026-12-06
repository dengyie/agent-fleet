# DAG Phase P Preparation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use `superpowers:executing-plans` to implement Root-approved tasks one at a time. Steps use checkbox (`- [ ]`) syntax for tracking. The user authorized subagents and Root coordination; Root assigns each file owner, reviews interfaces and evidence, and owns staging/checkpoints. This document is an implementation contract for review, not permission to enable DAG execution. The plan author owns only this new file and must not edit another plan, production file, index, or vault note.

**Goal:** Connect schema-2 workflows to the original coordinator's bounded preparation lifecycle, atomically freeze complete ancestor-generation and input metadata, obtain original Node receive receipts, and stop at `ready` without admitting or executing a DAG step.

**Architecture:** Resolve scoped candidate inputs outside the platform writer, then re-read original facts and freeze one generation in the original `BEGIN IMMEDIATE` transaction. Store complete transitive ancestor edges, canonical resolved bytes, exact input refs and deterministic signed receive commands/outbox together. Reuse the original Node receiver, credential/lease receipt guard and next coordinator tick to verify readiness. A bounded history DTO validates persisted generations independently of current-state projection; a separate live validator fences current generations and mutable workflow state.

**Tech Stack:** Existing Python 3.10+, SQLite, original `WorkflowRepository`/`CommandRepository`, Ed25519 command grants, `ArtifactStore`, original Node receiver/journal, pytest and Ruff. No new dependency, scheduler, queue, execution permit, budget ledger or preparation table.

## Global Constraints

- Use the isolated `codex/tarobird-deep-development` worktree; leave protected `main` and unrelated work packages untouched. Before edits, inspect branch, status and worktree list.
- All documents and code produced or modified by the agent must use UTF-8 encoding without a BOM.
- Root approves the exact production file map before implementation. Never reset, clean, overwrite or stage another agent's work.
- The slice stops at `ready`. It does not call `admit_step`, `CapabilityRepository.admit`, dispatch services, provider/native/external executors or physical writer backends.
- Do not write `workflow_dispatches`, child/root budget reservations, capability reservations/bindings, or `workflow_dag_writer_leases` in this slice.
- `ready_steps`, graph labels, node feature bits, a registered preparation target, file presence and artifact metadata are observations; none qualifies an execution adapter.
- Preserve schema-1 behavior, old receipts, indexes and all existing revisions. Do not weaken `_require_v1` globally to make a shared execution caller accept DAG.
- Use the original coordinator, owner fairness queue, claim lease/epoch, action budget, revision CAS and finally release. No parallel DAG scheduler.
- Prepare or reconcile at most one DAG step per workflow per tick. After a write, stop that workflow for the tick; never continue on the old revision.
- The original signed **receive grant** and original credential/lease-authenticated **receipt** are distinct. No new independent receipt-signature protocol is introduced.
- Physical artifact reads, network calls, filesystem probes and provider/process operations occur outside the platform writer. Same-connection helpers may use a savepoint; they may not open a second DB connection.
- Freeze all transitive ancestor generations, including ancestors that provide no consumed output. A `DagResolvedContract.producer_pins` subset is insufficient.
- A producer regenerated to identical content cannot replace a frozen generation. Pin changes require a later explicit regeneration/control slice.
- Missing, queued, leased, accepted/running, failed, expired and unknown receive commands are not readiness proof. Unknown never requeues itself or creates a second grant.
- Command replay preserves the original ID, grant, arguments, args hash, expiry and signature exactly; advancing the clock never renews an existing grant.
- Preparation/registration/composition remain default-off. Restore remains frozen. There is no deployment or public API/UI gate change in this plan.
- Reader 19 belongs to isolation observation storage. Root selected reader 20 for the coherent P0 preparation release; exact metadata, due/available indexes, signed-command association index, migration and inspector contract are recorded in Section 14. Reader20 is a compatibility boundary, not execution authorization.

---

## 1. Authority, frozen P0 scope and review boundary

This plan refines [the DAG plan](2026-12-02-workflow-dag.md), [D2d1 execution facts](2026-12-03-dag-execution-facts.md), and [the D2d2 two-phase admission contract](2026-12-03-dag-atomic-admission.md#two-phase-input-and-resolved-pin-contract). The engineering entry is [the Agent Workbench index](../../development/agent-workbench/README.md); status belongs to [the delivery register](../../development/agent-workbench/delivery.md). Those existing files are Root-owned and are not writes authorized to the plan author.

Root froze the following P0 selection on 2026-12-03:

| Input family | P0 preparation support | Exact consequence |
|---|---|---|
| `PriorOutputReference` to an artifact output | Supported after exact ancestor-generation, succeeded/output/evidence and scope checks | Resolve original immutable artifact triple and freeze the complete ancestor closure |
| Direct `ArtifactReference` | Supported through original scoped artifact authorization | Freeze exact `input:<ref_key>` triple; Node transport needs a registered alias |
| Direct `CodeRevisionReference` | Supported as an already explicit immutable reference | Authorize/freeze its `source_bundle`; do not claim the code was checked out or executed |
| No-input root | Supported | Freeze canonical non-null resolved bytes and empty ancestor/ref sets; transition to `ready`; no receive command |
| Hub-consumed root with explicit fixed input location | Supported for preparation only | Keep `target_key=None` when transport does not need a Node; freeze input refs; no execution qualification |
| `PriorOutputReference` to a code publication | Unsupported in the original P0 slice; P1 now supports exact consumed historical publication materials | The original refusal remains for missing, stale, malformed, unselected, conflicting or over-limit materials; see the completed P1 plan |
| Memory/summary or another context that requires live contextual resolution | Unsupported unless already covered by an explicitly reviewed original scoped resolver | Raise original `context_resolution_required` before preparation writes; do not materialize an invented context |

An ancestor may declare a required code output which the consumer does not consume. P0 checks that output's declared envelope artifact metadata and required-output presence, but does not claim envelope-to-source linkage. P1 now supports a consumer that consumes a prior code output only when the exact historical publication and source bundle are validated at preparation, receipt, and staged-backup boundaries. Direct code references retain their separate original immutable source-bundle behavior.

The original P0 prior-code refusal was deliberate: `workflow_artifact_refs` stores a code output's publication-envelope triple, whereas resolved code inputs contain a `CodeRevisionReference` and source-bundle triple. P1 closes that gap for exact consumed historical materials with a bounded ArtifactStore pre-read, original receipt-writer revalidation, and staged-pair verification. Invalid or unsupported material remains refused. See the completed P1 plan and Section 12 implementation record.

### Completion gate for P0

The vertical slice is complete only when the original production call chain is consumed end to end:

```text
original owner fair queue / claim
  -> original coordinator bounded DAG branch
  -> current DAG facts + scoped resolver outside writer
  -> original writer re-fence and full ancestor check
  -> original freeze seam + complete edges + input refs
  -> signed receive command + original outbox (when Node artifacts exist)
  -> original Node poll / receiver / durable local journal
  -> original credential/lease receipt guard and command result
  -> next original coordinator tick / same fence / exact receipt verification
  -> ready
```

No-input and Hub-consumed roots take the same freeze seam and go directly to `ready`; a zero-command path is not permission to skip preparation. `ArtifactInputService.prepare` currently returns `None` when `artifact_inputs(resolved)` is empty, so the coordinator must explicitly call the repository freeze path in that case.

## 2. Verified source map

Line numbers below were read from HEAD `a4327017` plus the frozen worktree on 2026-12-03. Search the named symbol after another checkpoint moves lines; do not blindly apply line-offset edits.

| File and source range | Verified behavior | Change owner / obligation |
|---|---|---|
| `hub/application/workflow_coordinator.py:125-159` | Store protocol exposes linear snapshots/freeze/admission | Scheduler owner adds discriminated coordinator snapshots and preparation-only port |
| `hub/application/workflow_coordinator.py:208-242` | One claim/snapshot/action-budget loop; `finally` releases claims | Preserve this loop; no second scheduler |
| `hub/application/workflow_coordinator.py:255-270` | `_active`/`_cost` assume `WorkflowSnapshot` | Branch on exact snapshot type before legacy traversal |
| `hub/application/workflow_coordinator.py:272-404` | `_advance` invokes linear expire/project/eligible/admit paths | DAG branch returns before all linear paths |
| `hub/application/workflow_coordinator.py:486-491` | Shielded original claim release | Keep shared release and stale-epoch protection |
| `hub/infrastructure/workflow_repository.py:189-224` | Schema discriminator inspection; `_require_v1` rejects DAG | Retain default v1 guard; add explicit preparation-only fence parameter/entry |
| `hub/infrastructure/workflow_repository.py:340-370` | Owner due projection uses v1 partial index | Extend original owner queue with gate-aware bounded DAG candidate; preserve fairness |
| `hub/infrastructure/workflow_repository.py:452-479` | `_input_artifacts` idempotently writes triples | Reuse for resolved inputs/context artifact inputs; exact conflicts fail |
| `hub/infrastructure/workflow_repository.py:522-589` | Both claim methods filter schema 1 before `LIMIT` | Extend query chain together; verify index and examined-row bounds |
| `hub/infrastructure/workflow_repository.py:590-607` | `_fenced` owns owner/workspace/epoch/lease/revision CAS | Keep as sole fence authority; every execution caller remains v1 by default |
| `hub/infrastructure/workflow_repository.py:609-679` | `freeze_inputs` uses positional predecessor check and v1 resolved validation | Add exact schema-2 dispatch to a same-connection preparation participant |
| `hub/infrastructure/workflow_repository.py:771-797` | Release checks original claim but calls `_require_v1` | Admit only claims issued by original scheduler; recheck schema/fence without execution authority |
| `hub/infrastructure/workflow_repository.py:839-845` | `_creation_open` calls `_require_v1` | Preserve v1 default and add only explicit preparation-version selection |
| `hub/infrastructure/workflow_repository.py:995-1078` | `_snapshots` validates v1 and has 8-step bounds | Leave legacy reader intact; new coordinator snapshot method delegates exact DAG reads |
| `hub/infrastructure/workflow_repository.py:1348-1424` | Wait/defer inspect the first linear unfinished step | DAG uses per-generation preparation wait/defer participant; never calls these unchanged |
| `hub/infrastructure/artifact_input_repository.py:29-82` | Original expected-command readiness loop validates signed grant/results | Add DAG prepared/live checks while preserving all original exact receipt bindings |
| `hub/infrastructure/artifact_input_repository.py:96-142` | Prepare freezes and enqueues under one connection | Extend as a coherent DAG branch; preserve exact replay and transaction rollback |
| `hub/infrastructure/artifact_input_repository.py:144-197` | Authorize/receipt guard are v1-only and check credential/lease/scope | Extend together; do not remove only one schema guard |
| `hub/application/artifact_input_service.py:37-83` | Metadata preflight and streaming content use original stores | Reuse outside writer; zero-artifact return is handled explicitly |
| `hub/infrastructure/command_repository.py:181-250` | `enqueue(connection=...)` writes command/outbox; existing replay compares only a subset of envelope fields | DAG caller prevalidates complete stored envelope, including expiry/signature/grant; no broad command behavior change |
| `hub/infrastructure/command_repository.py:258-306` | Original Node claim expires old work, fences credentials and issues lease | Reuse unchanged |
| `hub/infrastructure/command_repository.py:390-497` | Receipt guard runs under writer; queued expiry is expired; active expiry is unknown | Reuse unchanged for P0; no artifact pre-read inside guard and no automatic retry |
| `tools/platform/node_client.py:315-390` | Recover/pending receipt retry precede fresh poll/execute/upload | Use real original classes in aggregate tests |
| `tools/platform/node_executor.py:154-162` | Real `artifact.receive` action calls `ArtifactReceiver.receive` | No new DAG Node executor |
| `tools/platform/artifact_transfer.py:316-406` | Stream, verify, publish, durable ready journal, recover/pending/ack | Test original recovery rather than emulating successful receipts |
| `tools/platform/artifact_transfer.py:409-459` | `open_received` hard-codes `test`/`source`/`.tar` | Not generic DAG consumption or execution qualification |
| `hub/infrastructure/workflow_dag_execution_reader.py:91-254` | Original same-connection bounded current read; no edges or `input:*` refs | History reader is separate; coordinator uses complete current facts plus explicit preparation reads |
| `hub/domain/workflow_dag_execution_facts.py:48-136,180-442` | Exact current DTO, output/evidence/current budget checks and pure projection | Do not relabel it as history or add optional absent closure that silently authorizes preparation |
| `hub/infrastructure/workflow_dag_execution_adapter.py:34-91` | Pure bridge returns original `DagResolvedContract`; pins consumed subset | Reuse artifact resolver; add complete ancestor set outside subset |
| `hub/infrastructure/workflow_dag_code_publications.py:28-153` | Original pre-read code material and pure content parse | P0 refuses consumed prior code before this becomes required under writer |
| `hub/infrastructure/workflow_dag_schema.py:36-83,139-152` | Existing edge table and FK/digest-only validator | Existing storage is sufficient; add semantic offline validator without new business columns |
| `hub/infrastructure/workflow_routing_schema.py:16-41,111-131` | Reader18 v1 indexes and paged DAG history | Preserve exact v1 indexes; Root reviews any new scheduler index/marker |
| `hub/infrastructure/workflow_schema.py:7,194-279` | Runtime reader19 ceiling and complete inspector | Marker decision must update all exact reader acceptance points together |
| `hub/infrastructure/platform_backup.py:337-455` | Offline snapshot closure checks original schema/FK/resolved/artifact metadata | Add paged persisted preparation/command semantics, independent of runtime gates |
| `hub/infrastructure/platform_backup.py:1096-1192` | Whole-pair create/inspect/restore and frozen restore | Reuse; no secondary backup format |
| `hub/composition/workflows.py:186-195,238-245` | Original coordinator and input service wired once | Root alone wires preparation dependencies, default false |

## 3. File ownership and dependency order

All paths in task blocks are repository-relative to `<feature-worktree>`. Each worker must check the current branch/status before writing. Shared-file edits are sequential, not concurrent patches with a final conflict gamble.

| Owner / task | Exclusive files while active | Dependency / concurrency rule |
|---|---|---|
| Domain owner, Task 1 | New `hub/domain/workflow_dag_preparation.py`, new `tests/test_workflow_dag_preparation_contract.py` | Freeze DTO/signatures first; no infrastructure imports |
| History reader owner, Task 2 | New `hub/infrastructure/workflow_dag_preparation_reader.py`, new `tests/test_workflow_dag_preparation_reader.py` | After Task 1 interface review; no scheduler or backup edits |
| Receive owner, Task 3 | `hub/infrastructure/artifact_input_repository.py`, `hub/application/artifact_input_service.py`, `tests/test_artifact_input.py`, `tests/test_artifact_receive.py`; new `tests/test_workflow_dag_preparation_receipts.py` | After Tasks 1–2; coordinates the freeze call signature with Root, does not edit repository |
| Root/repository owner, Task 4 | `hub/infrastructure/workflow_repository.py`; new `hub/infrastructure/workflow_dag_preparation_repository.py`; new `tests/test_workflow_dag_preparation_repository.py`; `tests/test_workflow_dag_repository.py` | Only owner of all fence/freeze/scheduler shared seams; Task 4 and Task 5 run sequentially |
| Root/scheduler owner, Task 5 | Same `workflow_repository.py`; `hub/application/workflow_coordinator.py`, `hub/infrastructure/workflow_input_resolver.py`, `hub/composition/workflows.py`; new `tests/test_workflow_dag_preparation_coordinator.py`; `tests/test_workflow_coordinator.py`, `tests/test_workflow_input_resolver.py`, `tests/test_workflow_dag_routing.py` | After atomic writer/receive interfaces freeze; never delegate repository concurrently |
| Backup owner, Task 6 | `hub/infrastructure/platform_backup.py`, `hub/infrastructure/workflow_dag_schema.py`; new `tests/test_workflow_dag_preparation_backup.py`; `tests/test_platform_backup.py`, `tests/test_platform_backup_encrypted.py` | May work concurrently with Task 5 after Tasks 1–4 freeze, but no marker changes without Root |
| Root/acceptance owner, Task 7 | New `tests/test_workflow_dag_preparation_integration.py`; this plan's execution evidence section after implementation | Aggregate production-chain/fault/race evidence; independently rerun worker claims |
| Root only, conditional schema decision | `hub/infrastructure/workflow_schema.py`, `hub/infrastructure/workflow_routing_schema.py`, `hub/infrastructure/workflow_isolation_schema.py`, `hub/infrastructure/workflow_dag_repository.py`, `hub/infrastructure/workflow_dag_execution_reader.py`; conditional new `hub/infrastructure/workflow_preparation_schema.py`, conditional new `tests/test_workflow_dag_preparation_migration.py` | Not assigned by this plan; Section 10 selection gate applies before positive writes ship |

`hub/domain/workflow_dag_execution_facts.py` and its tests remain unchanged unless Task 1 review proves an unavoidable shared type extraction. Prefer importing its existing exact types; do not enlarge current facts with default-empty historical closure. The new history reader composes with the existing current reader rather than replacing or weakening it.

Root owns inbound links and status updates in the existing DAG plan, workbench index/subsystems/delivery/references and Obsidian navigation. After plan review, Root links this file from the DAG plan and the workbench index. This plan links those authorities back. The author does not expand its one-file authorization to satisfy documentation governance.

## Task 1: Freeze exact history DTO and persistent/live validation APIs

**Files:**
- Create: `hub/domain/workflow_dag_preparation.py`
- Create/Test: `tests/test_workflow_dag_preparation_contract.py`
- Read only: `fleet_core/workflow/dag.py`, `fleet_core/workflow/dag_resolver.py`, `fleet_core/workflow/contract.py`, `hub/domain/workflow_evidence.py`, `hub/domain/workflow_dag_execution_facts.py`, `tests/test_workflow_dag.py`, `tests/test_workflow_dag_execution_facts.py`

**Interfaces consumed:** Original `WorkflowRecord`, `WorkflowStepRecord`, `DagExecutionFacts`, `ValidationEvidence`, `ArtifactReference`, `CodeRevisionReference`, `DagResolvedContract`, `dag_ancestors`, `resolve_dag_contract`, canonical parsers and original `artifact_inputs`.

**Interfaces produced:** The following exact frozen types and APIs. Field order is part of the review contract. Tuple order is lexicographic by full generation identity and local key; no dict or sqlite proxy crosses the boundary.

```python
from dataclasses import dataclass
from typing import Literal

from fleet_core.workflow.contract_types import ArtifactReference, ResolvedContract
from fleet_core.workflow.dag_resolver import DagResolvedContract
from hub.domain.workflow_dag_execution_facts import DagExecutionFacts
from hub.domain.workflow_evidence import ValidationEvidence
from hub.domain.workflow_records import WorkflowRecord, WorkflowStepRecord

MAX_PREPARED_ANCESTORS = 31
MAX_PREPARED_OUTPUTS = 31 * 16
MAX_PREPARED_EVIDENCE = 31 * 32
MAX_PREPARED_INPUTS = 32

@dataclass(frozen=True, slots=True)
class DagPreparationScope:
    owner_id: str
    workspace_id: str
    workflow_id: str
    definition_digest: str
    workflow_revision: int

@dataclass(frozen=True, slots=True)
class DagGenerationRef:
    owner_id: str
    workspace_id: str
    workflow_id: str
    step_key: str
    generation: int

@dataclass(frozen=True, slots=True)
class DagGenerationRow:
    identity: DagGenerationRef
    position: int
    is_current: bool
    step: WorkflowStepRecord

@dataclass(frozen=True, slots=True)
class DagAncestorEdge:
    consumer: DagGenerationRef
    producer: DagGenerationRef
    definition_digest: str

@dataclass(frozen=True, slots=True)
class DagGenerationOutput:
    producer: DagGenerationRef
    output_key: str
    artifact: ArtifactReference

@dataclass(frozen=True, slots=True)
class DagGenerationEvidence:
    producer: DagGenerationRef
    evidence: ValidationEvidence
    source: str
    report: ArtifactReference
    content_digest: str
    is_current: bool

@dataclass(frozen=True, slots=True)
class DagInputArtifact:
    consumer: DagGenerationRef
    ref_key: str
    artifact: ArtifactReference

@dataclass(frozen=True, slots=True)
class DagPreparationFootprint:
    dispatches: int
    child_budgets: int
    capability_reservations: int
    capability_bindings: int
    writer_leases: int
    root_budgets: int

@dataclass(frozen=True, slots=True)
class DagPreparedGenerationFacts:
    scope: DagPreparationScope
    workflow: WorkflowRecord
    consumer: DagGenerationRow
    edges: tuple[DagAncestorEdge, ...]
    producers: tuple[DagGenerationRow, ...]
    producer_outputs: tuple[DagGenerationOutput, ...]
    producer_evidence: tuple[DagGenerationEvidence, ...]
    input_artifacts: tuple[DagInputArtifact, ...]
    footprint: DagPreparationFootprint

@dataclass(frozen=True, slots=True)
class DagPreparationCandidate:
    workflow_revision: int
    definition_digest: str
    consumer: DagGenerationRef
    resolution: DagResolvedContract
    ancestors: tuple[DagGenerationRef, ...]
    input_target: str | None

@dataclass(frozen=True, slots=True)
class DagPreparationResult:
    consumer: DagGenerationRef
    workflow_revision: int
    resolved_digest: str
    state: Literal["waiting_node", "ready"]
    changed: bool

def validate_persisted_preparation(
    facts: DagPreparedGenerationFacts,
) -> DagPreparedGenerationFacts:
    """Check stored P0 history semantics; no currentness/time/permit claim."""
    return _validate_persisted_preparation(facts)

def validate_live_preparation(
    facts: DagPreparedGenerationFacts, current: DagExecutionFacts, *, now: float,
) -> DagPreparedGenerationFacts:
    """Add current generation, open/cancel/pause and unexpired live checks."""
    return _validate_live_preparation(facts, current, now=now)

def build_preparation_candidate(
    current: DagExecutionFacts, *, step_key: str,
    resolution: DagResolvedContract, input_target: str | None,
) -> DagPreparationCandidate:
    """Validate a P0 candidate; fixed references remain a proposal to writer."""
    return _build_preparation_candidate(current, step_key=step_key,
                                        resolution=resolution, input_target=input_target)

def validate_preparation_candidate(
    candidate: DagPreparationCandidate, current: DagExecutionFacts,
) -> DagPreparationCandidate:
    """Recompute scope, current generations, consumed pins and P0 shape."""
    return _validate_preparation_candidate(candidate, current)
```

The private implementations named above are required implementations in this same file, not missing dependencies. Do not return an object named `permit`, `authorized`, `admitted` or `executable`. Validation returns the original exact frozen value after checking it again; constructors do not prove authority. `ResolvedContract` remains accessible through `facts.consumer.step.resolved_snapshot` and the original parser, not a second reconstructed contract field that can disagree with the row.

### Persistent rules

`validate_persisted_preparation` checks, in this order:

1. Require exact frozen types and every slot before reading it; reject bool/int aliases, subclasses, missing slots, mutable collections, oversized bytes/tuples, nonfinite/giant times and malformed identifiers/digests with `WorkflowValidationError("dag_preparation_facts_invalid")`.
2. Parse/canonical-compare schema-2 definition bytes and definition digest from `workflow`; require schema discriminator 2, exact `DagPreparationScope` agreement with the workflow's owner/workspace/workflow/digest/revision, and that same owner/workspace/workflow scope on every identity. The scope revision identifies this read snapshot; it is not a historical preparation timestamp. Consumer generation is a bounded positive integer within its declared `max_generations`; `position`, `kind`, generation and step identity agree with definition and row.
3. Parse the consumer's historical `contract_snapshot`. Require exact canonical bytes and the original `rebind_contract(declared.contract, stored.input_refs)` shape. Parse canonical resolved bytes; require non-null exact digest, owner/workspace/step/template identity, valid original adapter catalog shape, unchanged policy fields and exact contract resolution. The historical adapter ref is retained metadata, not proof of current trusted registration or adapter qualification. Both resolved fields are null only for an unprepared row, which this validator refuses.
4. Compute `dag_ancestors(definition, consumer.step_key)`. The edges contain exactly one entry for each of those names, no others, with the exact consumer generation and workflow definition digest. Their producer identities map bijectively to `producers`. Root has empty edges/producers and a non-null resolved snapshot. Per consumer the maximum is 31, not a workflow-history total.
5. Verify all referenced historical producer rows by exact identity, declaration position/kind/canonical contract and generation bound. Their `is_current` may be false; persistent validation does not substitute a newer row. Require retained producer state `succeeded`. Historical `WorkflowStepRecord.output_keys` and `.evidence` are reconstructed from exactly these generations by the history reader, not borrowed from current facts.
6. Require output records sorted/unique by `(producer.step_key, producer.generation, output_key)`, no undeclared/mis-scoped records, artifact types/digests/sizes within spec, all declared required outputs present, and exact row `output_keys` agreement. For code specs, `artifact` is the publication-envelope triple and obeys the original 65536-byte envelope bound; it is not a source-bundle identity.
7. Require evidence sorted/unique by generation/evidence key, original valid headers/source/report/content digest, bounded 32 per producer and 65536-byte reports. Recompute required validator verdict against the historical producer's exact `subject_digest` using original `validation_state`; require passed/not_requested. Retained historical evidence may have `is_current=False`; its subject/header association still has to match. No current-generation filter hides historical proof or an extra malformed row.
8. Refuse a consumer whose historical contract contains a prior code-output reference with `dag_code_output_preparation_unsupported`. Reconstruct exact `AuthorizedInputs`/`InputBinding` values from the resolved concrete refs and each original stored reference's source. Use original `_binding_map`, `_resolve`, `_contract` and `_contract_dict` normalization: resolve the stored contract's input/context refs against the definition's declared output-spec map; rebuild the resolved contract with `dataclasses.replace`; compare the exact canonical rebuilt contract to `parse_resolved(...).contract`. For every artifact prior input, additionally find its producer through the complete stored edge map and require the resolved concrete triple to equal that producer generation's declared required output. Verify canonical resolved envelope scope/template/adapter shape and digest separately with original `parse_resolved` and canonical identity helpers. This derives consumed pins from actual historical edges/outputs; it does not invent a separately persisted pin list. Do **not** call `resolve_dag_contract` here: it requires a complete current-step map, whereas this DTO intentionally contains only the consumer and its historical ancestor closure. Never create placeholder unrelated/current steps to satisfy that API. The complete edge map additionally closes ancestors outside consumed pins.
9. Derive expected input triples from original `artifact_inputs(parse_resolved(...))`, including code-reference source bundles. The current canonical context parser accepts only memory/summary identities, so this slice adds no artifact-context syntax; those fixed identities are compared exactly by pure validation, and production context resolution remains refused until its original scoped reader is connected. Require exact sorted/bijective `input_artifacts`: same consumer, key, artifact ID, SHA and size; no extra/missing/case-aliased `input:*` row. Existing direct refs written at DAG creation must match; they are not a prepared-root marker by themselves.
10. Check all artifact-ID identities consistently across inputs, outputs and evidence. Require each consumer footprint count and the workflow-wide `root_budgets` count to be exact integer zero in this P0 prepared-only validator. `root_budgets` counts the exact owner/workspace/workflow's `workflow_dag_root_reservations`; its workflow-level key must not hide behind a generation-local count. A later admitted-generation validator is separate; do not accept dispatched execution using a prepared-state exception.
11. Accept durable consumer states `waiting_node`, `ready`, `waiting_approval`, `paused`, `failed` and `cancelled` when resolved/pins remain exact. Nonterminal pending/dispatching/running/waiting_external/cancelling/unknown execution without its separate closure is invalid. Do not infer successful execution from `ready` or change a terminal row.

Producer validation is local to the exact referenced generation and declared required output/evidence. It does not recursively load every producer's prepared ancestors; whole-backup iteration independently visits every prepared generation. This avoids exponential history expansion while all stored prepared generations receive their own full closure check.

### Live rules

`validate_live_preparation` first performs the persistent rules, then validates the original complete `DagExecutionFacts` using `validate_execution_facts`. The complete current-step resolver may be used only on this real current snapshot or for candidate construction, never to implement historical validation:

- Same workflow scope, canonical definition bytes/digest and current workflow revision as the read snapshot; `admission_mode == "open"`, no cancel or pause request.
- Consumer `is_current=True`, same current generation, canonical contract/resolved bytes/digest, target and wait deadline. Live preparation/receipt/ready state is `waiting_node` or `ready`; receive authorization separately requires `waiting_node`.
- Consumer wait deadline is finite, present and greater than `now`. Persistent backup validation does not fail merely because a retained deadline is in the past.
- Every frozen producer generation equals the current producer generation; compare complete state/subject/contract, current output triples and current evidence headers/report/content identities. Require each producer still succeeded with recomputed passed/not_requested verdict and required outputs.
- The evidence records used for live currentness must correspond to D2d1's current evidence set; history `is_current=False` cannot be reused as live proof. Flags do not refresh any stored generation.
- An identical artifact with a newer producer generation fails `dag_generation_conflict`; changed fixed metadata fails `dag_resolved_conflict`. No DB mutation occurs.

The original command guard still owns enabled Node/workspace/credential/lease checks. These are not fields a pure DTO constructor can self-certify. `validate_live_preparation` never opens storage or checks physical files.

### Candidate rules

`build_preparation_candidate` validates the original complete current facts, locates the exact consumer and derives its `DagGenerationRef` plus every `dag_ancestors` generation from those current rows. It fills `workflow_revision`/`definition_digest` from current scope, preserves the exact supplied `DagResolvedContract` and fixed `input_target`, then calls `validate_preparation_candidate`. This builder never accepts a caller-supplied ancestor subset.

`validate_preparation_candidate` requires exact dataclass/slot/scalar/tuple types; exact workflow scope/revision/definition and current consumer identity; canonical resolved metadata with the original adapter catalog shape and stored contract override; and one sorted unique identity for every transitive ancestor, including non-consumed ancestors. The consumer must have no dispatch, child budget or other execution indicator in the current projection. For a first freeze it is pending/unresolved or an unresolved waiting_node generation after defer. Both resolved fields and target must still be null; an existing finite wait deadline is retained and checked for expiry by the writer, never extended. Replay may be waiting_node/ready with already-identical resolved bytes/target. The writer additionally reads Task 2's complete original footprint because current-only facts deliberately do not contain capability or writer-lease closure. A non-null current workflow root budget is already an execution indicator and candidate validation refuses it.

Every ancestor must still be succeeded with its declared required outputs and recomputed passed/not_requested evidence. Refuse consumed prior-code references before resolving. Reconstruct `AuthorizedInputs` from candidate concrete refs and original contract sources, and call original `resolve_dag_contract` with the real complete `DagCurrentStep` tuple and exact artifact outputs needed by consumed artifact refs; unrelated code publication envelopes are not converted into source bundles. Compare the full returned `DagResolvedContract`, including sorted consumed producer pins, to the candidate using exact typed comparison. P0 direct code refs retain their original immutable source-bundle identity and do not become prior code outputs. Metadata scope authorization and trusted preparation registration remain original service/coordinator checks, repeated under the writer's metadata fence where applicable.

Require current admission mode open and no pause/cancel request. Candidate APIs have no clock argument and make no deadline freshness claim; the writer/receive path supplies `now` and checks its original claim/deadline. Malformed structural values raise `dag_preparation_facts_invalid`; changed revision or frozen generation raises `dag_generation_conflict`; changed canonical resolved metadata/target or consumed pin value raises `dag_resolved_conflict`; consumed prior-code raises `dag_code_output_preparation_unsupported`. No candidate or validator grants admission.

- [x] **Step 1.1: Add exact fixtures and the first RED tests.** Build fixtures from `tests.test_workflow_dag.{definition,diamond,parse,prior,step}`, `tests.test_workflow_dag_execution_facts.facts`, `tests.test_workflow_dag_projection.success`, and original `resolve_execution_contract`. In the new test module define `_prepared_fixture(*, historical: bool=False, consumer_generation: int=1) -> tuple[DagPreparedGenerationFacts, DagExecutionFacts]`; all fixture producer outputs/evidence belong to their specified generation and the fixture freezes `join` consuming only artifact `code/source` while edges also pin `review-a` and `review-b`. `_prepared_root_fixture() -> DagPreparedGenerationFacts` constructs the exact no-input root from `definition([step("root")])`, with non-null original canonical resolved bytes and a real wait deadline. `_regenerate_current_with_identical_output(current, step_key) -> DagExecutionFacts` changes the selected current row and every associated output/evidence generation together while preserving their payload triples; it leaves frozen facts untouched. Every helper sets the exact new scope DTO and schema-2 discriminator.

```python
def test_empty_ancestor_root_requires_real_resolved_freeze():
    frozen = _prepared_root_fixture()
    assert frozen.edges == frozen.producers == frozen.input_artifacts == ()
    assert frozen.consumer.step.resolved_snapshot is not None
    assert validate_persisted_preparation(frozen) is frozen

def test_history_closure_accepts_retained_exact_producer_generation():
    frozen, current = _prepared_fixture(historical=True)
    assert not frozen.consumer.is_current
    assert validate_persisted_preparation(frozen) is frozen
    with pytest.raises(WorkflowValidationError, match="dag_generation_conflict"):
        validate_live_preparation(frozen, current, now=110)

def test_live_same_content_new_generation_is_not_pin_replay():
    frozen, current = _prepared_fixture()
    changed = _regenerate_current_with_identical_output(current, "review-a")
    with pytest.raises(WorkflowValidationError, match="dag_generation_conflict"):
        validate_live_preparation(frozen, changed, now=110)
```

Those three local test helpers are implemented in the new test file from the complete DTO contract above. They must not call production writer APIs to manufacture success. Required expected behavior is in each assertion; no fake receipt is involved. The historical fixture includes an unrelated current node which is absent from historical facts, proving that the persistent validator does not depend on a fabricated complete current graph.

- [x] **Step 1.2: Run RED.** Run `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_workflow_dag_preparation_contract.py -q -p no:cacheprovider --tb=short`. Expected: import failure for the new module/API before implementation. Save the actual log; a syntax/fixture error is not the intended RED.
- [x] **Step 1.3: Implement the bounded DTO and validators.** Use the exact types/rules above. Do not pass an artificial current graph into a persistent validator. Keep history refs explicit and compare scalar types as well as values. P0 rejects prior-code consumption before resolution, including already-resolved stored snapshots; direct code references compare the original contract identity and source-bundle triple.
- [x] **Step 1.4: Add the negative matrix.** Parametrize missing/extra/duplicate/foreign edge, wrong digest/generation, missing historical producer, producer bool current flag, wrong position/contract, missing required output/evidence, wrong subject/validator, extra input ref/case alias, same artifact ID/different triple, footprint 1, expired live deadline, open/drain/frozen, pause/cancel and every deleted slotted field. Test exact limits 31/32 ancestors, 496/497 outputs, 992/993 evidence and 32/33 input refs. Expected: bounded validation errors; no incidental `AttributeError`, `OverflowError` or `KeyError`.
- [x] **Step 1.5: Verify/freeze the contract.** Run the new test module plus `tests/test_workflow_dag_resolver.py tests/test_workflow_dag_execution_facts.py tests/test_workflow_dag_execution_adapter.py tests/test_workflow_dag_projection.py`. Expected: all pass, no existing exact canonical schema-1 digest changes. Root reviews these APIs before Task 2 starts. Worker supplies diff/log/hash manifest; no stage/commit.

## Task 2: Read exact prepared history on the original connection

**Files:**
- Create: `hub/infrastructure/workflow_dag_preparation_reader.py`
- Create/Test: `tests/test_workflow_dag_preparation_reader.py`
- Read only: `hub/infrastructure/workflow_dag_execution_reader.py`, `hub/infrastructure/workflow_dag_repository.py`, `hub/infrastructure/workflow_schema_catalog.py`, `tests/test_workflow_dag_execution_reader.py`, `tests/test_workflow_dag_migration.py`

**Consumes:** Task 1 DTO/validators; original repository connection and inspectors. No module-level `sqlite3.connect`, no second repository, no I/O helper.

**Produces:**

```python
class WorkflowDagPreparationReader:
    def __init__(self, repository: WorkflowRepository) -> None:
        self.repository = repository

    def read(
        self, owner_id: str, workflow_id: str, *, step_key: str, generation: int,
        connection: sqlite3.Connection | None = None,
    ) -> DagPreparedGenerationFacts:
        """Read one exact current or historical frozen generation."""
        return self._read_bound(owner_id, workflow_id, step_key=step_key,
                                generation=generation, connection=connection)

    def page_prepared(
        self, owner_id: str, workflow_id: str, *,
        after: tuple[str, int] | None = None, limit: int = 32,
        connection: sqlite3.Connection,
    ) -> tuple[DagGenerationRef, ...]:
        """List bounded frozen identities; caller owns page cursor/transaction."""
        return self._page_bound(owner_id, workflow_id, after=after,
                                limit=limit, connection=connection)
```

`_read_bound` and `_page_bound` are implemented private methods of this new reader. `page_prepared` returns at most `limit` identities in `(step_key,generation)` order; the caller uses the last identity as `after` and stops on an empty page. It validates `1 <= limit <= 32`; it does not load an entire workflow history. `read` independently rejects an unprepared consumer and will not invent empty resolved bytes. A history page may contain any total number of generations; memory is bounded per page/per selected generation, not by a false workflow-wide 32-generation cap.

- [x] **Step 2.1: Write RED for history and transaction identity.** Reuse `tests.test_workflow_dag_routing.routed` and `tests.test_workflow_dag_execution_reader._custom`; create retained producer generations with equal output bytes but different identities. Read the old consumer generation explicitly; assert returned producer identity stays old. Also test a missing producer, orphan edge and foreign workspace inserted with FKs disabled in a fixture.

```python
def test_history_read_never_substitutes_current_producer(tmp_path):
    fixture = _stored_prepared_history(tmp_path)
    value = fixture.reader.read(fixture.owner, fixture.workflow,
        step_key="join", generation=1)
    assert next(row.identity.generation for row in value.producers
                if row.identity.step_key == "review-a") == 1
    assert fixture.current_generation("review-a") == 2
    assert validate_persisted_preparation(value) is value
```

`_stored_prepared_history` is a local fixture assembled from real original schema/table rows and the approved DTO semantics; its `current_generation` reads the original `workflow_steps` current row. It has no production mutation authority.

- [x] **Step 2.2: Run RED.** Run `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_workflow_dag_preparation_reader.py -q -p no:cacheprovider --tb=short`. Expected: new reader import/API missing; save log.
- [x] **Step 2.3: Implement bounded identity reads.** Reuse the original reader's connection/path/FK/temp-schema validation and cursor ownership behavior. A supplied connection must be in a transaction for this exact repository, have FK enabled, no foreign attachment or occupied temp schema, and keep its caller row factory unchanged. Load workflow/consumer by owner+workflow+step+generation, inspect installed schema, parse canonical definition, then load edges by consumer immutable identity with sentinel 32. Read each referenced producer from its *stored generation*, never `is_current=1`. At most 31 producer keys may be queried as one bounded OR/VALUES batch; batch limits stay under SQLite parameter bounds.
- [x] **Step 2.4: Read outputs/evidence/refs without hidden corruption.** Outer-join by immutable owner/workflow/step/generation identity, then explicitly compare workspace. Load at most 497 producer output rows and 993 producer evidence rows, reconstruct local row headers and check the sentinel before returning. Select candidate `output:`/`input:` aliases using case-independent prefix detection, then reject anything except exact lowercase prefix, so `PRAGMA case_sensitive_like` cannot hide corrupt aliases. Input refs read the consumer exact generation with sentinel 33. Consumer footprint checks use exact identity in original `workflow_dispatches`, `workflow_budget_reservations`, `capability_reservations`, optional `capability_step_bindings` and `workflow_dag_writer_leases`, with a `LIMIT 1` existence probe/count capped at 1; malformed foreign associations are errors, not empty counts. Absent optional binding table means zero only after the original capability inspector confirms a valid uninstalled extension; a partial installed extension is corruption.
- [x] **Step 2.5: Verify read-only and page behavior.** Capture original `inventory`/schema declarations, connection `total_changes`, caller `row_factory`, `in_transaction` and SQL trace before/after reads. Expected: only `SELECT`/read-only `PRAGMA`, no new connection for supplied-connection call, original connection still active, no writes or side effects. Test tuple and `sqlite3.Row` factories, wrong-file/FK-off/no-transaction/temp/attached connections, 32+ historical pages, exact sentinels, historical evidence with `is_current=0` and a newer current producer with identical bytes.
- [x] **Step 2.6: Run focused compatibility and freeze.** Run `tests/test_workflow_dag_preparation_contract.py tests/test_workflow_dag_preparation_reader.py tests/test_workflow_dag_execution_reader.py tests/test_workflow_dag_repository.py tests/test_workflow_dag_routing.py` with the common pytest command in Section 11. Expected: all pass and original current facts still return all 32 current steps. No reader marker or new table in this task.

## Task 3: Exact signed grant replay and authenticated receive readiness

**Files:**
- Modify: `hub/infrastructure/artifact_input_repository.py:29-197`
- Modify: `hub/application/artifact_input_service.py:37-83`
- Modify/Test: `tests/test_artifact_input.py`, `tests/test_artifact_receive.py`
- Create/Test: `tests/test_workflow_dag_preparation_receipts.py`
- Read only: `hub/infrastructure/command_repository.py`, `fleet_core/artifact_receive.py`, `fleet_core/platform_command.py`, `tools/platform/artifact_transfer.py`, `tools/platform/node_client.py`

**Consumes:** Task 1 persistent/live checks; Task 2 exact history reader; original `ReceiveRequest.parse`, `validate_receipt`, `receive_grant_id`, `PlatformCommand` and `CommandRepository.enqueue(connection=...)`. Task 4 owns the shared freeze implementation; agree on its exact candidate parameter before touching this caller.

**Produces:** Preserve the existing v1 `prepare(...) -> bool`, service shape and readiness return type. Extend the original readiness function with a final optional keyword; schema-1 callers keep their existing behavior, while schema-2 callers must supply exact validated `now` for the live deadline check:

```python
def node_input_receipts_ready(
    connection: sqlite3.Connection, *, owner: str, workflow: str,
    generation: int, resolved: ResolvedContract, target: str,
    public_key: bytes | None = None, now: float | None = None,
) -> bool:
    return _node_input_receipts_ready_versioned(connection, owner=owner,
        workflow=workflow, generation=generation, resolved=resolved,
        target=target, public_key=public_key, now=now)
```

The private implementation remains in `artifact_input_repository.py`. Omitted/invalid `now` fails closed for schema 2; it must not use an ambient wall clock or `now=0` as a live deadline bypass. The existing `ReceiveRequest.parse(..., now=0, allow_expired=True)` used to verify a retained signed envelope remains distinct from this real live time. Task 4 `mark_ready` and Task 3 first prepare/replay pass their already-fenced `now`. Add only these explicit P0 methods:

```python
def prepare_dag(
    self, claim: CoordinatorClaim, *, expected_revision: int,
    candidate: DagPreparationCandidate, target: RegisteredNodeInputs, now: float,
    connection: sqlite3.Connection | None = None,
) -> DagPreparationResult:
    return self._prepare_dag_bound(claim, expected_revision=expected_revision,
        candidate=candidate, target=target, now=now, connection=connection)

def prepare_dag(
    self, claim: CoordinatorClaim, *, expected_revision: int,
    candidate: DagPreparationCandidate,
) -> DagPreparationResult:
    return self._prepare_dag_service(claim, expected_revision=expected_revision,
                                     candidate=candidate)
```

The first method belongs to `ArtifactInputRepository`; the second belongs to `ArtifactInputService`. Their private implementations are in those same respective classes. The service selects the registered Node input target from `candidate.input_target`, validates artifact metadata outside writer, then invokes repository. A missing target/alias fails before freeze, not after commit. Root/Hub-consumed no-Node paths call Task 4 repository directly and do not manufacture a `RegisteredNodeInputs` value.

### Exact grant replay rule

On first preparation, calculate expiry once as `min(now + 1800, frozen_wait_deadline)`, create the deterministic grant ID from original `receive_grant_id`, and sign the original envelope. On a prepared replay, query all deterministic expected command IDs first. For each existing row:

1. Parse the original stored arguments and envelope; require deterministic command/grant, owner/workspace/target/action/retry/run binding and canonical args hash.
2. Validate its signature with the configured original public key using `ReceiveRequest.parse(..., allow_expired=True)`; compare every expected argument, alias and suffix to frozen resolved refs and trusted alias registration.
3. Keep original expiry, signature and canonical arguments. Do not calculate a replacement signature/expiry and rely on `enqueue`'s weaker general replay subset check. `enqueue` returning an existing row does not certify these extra fields.
4. Expired/unknown/failed rows stay in their original terminal state and prevent ready; no delete/reinsert, changed grant ID, next-attempt suffix or new outbox event.
5. Prepared Node generations require the exact expected command set already persisted. A missing command/outbox or extra command that associates to the same generation is corruption, not an opportunity to repair missing work in a later transaction. First prepare writes the complete set atomically with freeze.

No-artifact Node-target preparation has an empty expected command set. It still freezes the explicit transport target and resolved bytes in the original repository; it can become ready without a fictional receipt. P0 never treats that as Node executor qualification.

- [x] **Step 3.1: Add RED for original-envelope replay.** In the new receipts module build a real artifact store, routed DAG, original command DB, Ed25519 keypair, enabled Node/workspace, provisioned original credential and registered alias. Store all first-command fields before advancing the fake clock.

```python
def test_preparation_replay_preserves_original_grant_envelope(dag_inputs):
    first = dag_inputs.prepare()
    saved = dag_inputs.command_row()
    dag_inputs.clock.value += 5
    second = dag_inputs.prepare_current_claim()
    again = dag_inputs.command_row()
    assert first.resolved_digest == second.resolved_digest
    for key in ("command_id", "grant_id", "arguments", "args_hash", "expires_at", "signature"):
        assert again[key] == saved[key]
    assert dag_inputs.count("platform_command_outbox") == 1
```

`dag_inputs` is a local fixture using the original `ArtifactInputService`/repository/commands and fake clock, with `prepare_current_claim` reading the new run revision from the original store; it is not a fake command service.

- [x] **Step 3.2: Run RED.** Run `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_workflow_dag_preparation_receipts.py -q -p no:cacheprovider --tb=short`. Expected: missing `prepare_dag` API or current v1 schema refusal, not a fixture syntax failure.
- [x] **Step 3.3: Implement first prepare and exact replay.** Call Task 4 `freeze_inputs(..., dag_candidate=candidate, connection=connection)` under original fence and same transaction, then enqueue deterministic original signed grants/outbox. Do not enqueue before unsupported prior-code/source/alias/candidate checks. Validate stored complete command envelope on replay. If first prepare has any input but no signed command/public key/Node target, fail closed and roll back.
- [x] **Step 3.4: Extend all three receive boundaries together.** Branch on inspected exact workflow schema in `node_input_receipts_ready`, `_authorize` and `receipt_guard`. For schema 2 read exact prepared facts using the already-owned connection and current facts with original reader, call live validator, then preserve original Node/workspace enabled, credential, command lease owner/expiry and grant checks. Require original `waiting_node` state for active transfer; terminal receipt replay may return identical stored status/result after persistent shape checks and credential check without re-opening an expired live transfer. It must not change a terminal command or promote a step. A new active receipt with stale generation/deadline/pins is refused.
- [x] **Step 3.5: Verify the receive state/security matrix.** Parametrize queued/leased/accepted/running/succeeded/failed/expired/unknown/missing; only succeeded exact grants/receipts return true. Corrupt owner/workspace/target/consumer generation/resolved digest/ref key/alias/suffix/artifact id/SHA/size/action/retry class/grant/args hash/signature, revoke credential, disable Node/workspace, expire deadline and regenerate an unused ancestor. Expected: authorization/readiness deny before artifact bytes or ready mutation. With a valid unchanged terminal result, original receipt replay is zero-delta idempotent.
- [x] **Step 3.6: Verify real receiver recovery.** Use original `ArtifactReceiver.receive/recover/pending_receipts/acknowledge`, restart its independent journal, and simulate lost Hub acknowledgement. Expected: same command/grant/result is retried; Hub terminal replay remains immutable; no second command/outbox. Keep `open_received` uncalled. Run original `tests/test_artifact_input.py tests/test_artifact_receive.py` with new receipts tests. No production Node/command repository changes in P0.

## Task 4: Atomically freeze P0 generations at the original repository seam

**Files:**
- Modify: `hub/infrastructure/workflow_repository.py:590-679,839-845`
- Create: `hub/infrastructure/workflow_dag_preparation_repository.py`
- Create/Test: `tests/test_workflow_dag_preparation_repository.py`
- Modify/Test only when affected: `tests/test_workflow_dag_repository.py`
- Read only: Task 1/2 modules, `hub/infrastructure/artifact_input_repository.py`, `hub/infrastructure/workflow_inbox.py`, `hub/infrastructure/command_repository.py`

**Consumes:** Exact `DagPreparationCandidate`, persistent/live validator, prepared history reader and original claim fence/event/ref writer. Receive owner calls only the approved extended freeze seam.

**Produces:** Extend existing `freeze_inputs` with one final optional parameter while retaining every original v1 parameter/default:

```python
def freeze_inputs(
    self, claim: CoordinatorClaim, *, step_key: str, generation: int,
    resolved: ResolvedContract, expected_revision: int, now: float,
    connection: sqlite3.Connection | None = None,
    input_target: str | None = None, inputs_pending: bool = False,
    dag_candidate: DagPreparationCandidate | None = None,
) -> WorkflowRecord:
    return self._freeze_inputs_versioned(claim, step_key=step_key,
        generation=generation, resolved=resolved, expected_revision=expected_revision,
        now=now, connection=connection, input_target=input_target,
        inputs_pending=inputs_pending, dag_candidate=dag_candidate)
```

`_freeze_inputs_versioned` is implemented in the existing repository and immediately selects the original unchanged v1 body or the new same-connection participant. Passing a DAG candidate to a v1 workflow or omitting one for a DAG freeze fails. The new participant is an internal `WorkflowDagPreparationRepository(repository)` and exposes these methods:

```python
def freeze(
    self, connection: sqlite3.Connection, claim: CoordinatorClaim, *,
    candidate: DagPreparationCandidate, expected_revision: int,
    now: float, inputs_pending: bool,
) -> WorkflowRecord:
    return self._freeze_in_transaction(connection, claim, candidate=candidate,
        expected_revision=expected_revision, now=now, inputs_pending=inputs_pending)

def mark_ready(
    self, claim: CoordinatorClaim, *, step_key: str, generation: int,
    expected_revision: int, now: float,
) -> DagPreparationResult:
    return self._ready_in_original_transaction(claim, step_key=step_key,
        generation=generation, expected_revision=expected_revision, now=now)

def defer(
    self, claim: CoordinatorClaim, *, step_key: str, generation: int,
    expected_revision: int, reason_code: str, now: float,
) -> WorkflowRecord:
    return self._defer_in_original_transaction(claim, step_key=step_key,
        generation=generation, expected_revision=expected_revision,
        reason_code=reason_code, now=now)

def expire_waiting(
    self, claim: CoordinatorClaim, *, step_key: str, generation: int,
    expected_revision: int, now: float,
) -> bool:
    return self._expire_in_original_transaction(claim, step_key=step_key,
        generation=generation, expected_revision=expected_revision, now=now)
```

These private implementations belong to this one new participant. It is not a scheduler, alternate writer connection or second source of claims. `freeze` only participates in the passed original writer. The other three methods enter `repository.transaction` once and call original `_fenced` with explicit preparation schema 2. Root may expose short forwarding methods from `WorkflowRepository` for coordinator protocol typing; names are `mark_dag_inputs_ready`, `defer_dag_preparation`, and `expire_dag_preparation_wait` with the same keyword parameters/results as above.

Keep `_fenced` and `_creation_open` default v1 checks intact. A narrow exact keyword `workflow_schema_version: int = 1` may be added to each original helper; only internal P0 participant/receive methods pass exact integer 2. Reject all other types/values. Underlying claim/revision/mode SQL remains the sole shared authority. Do not change execution methods to pass 2. Run all existing `capability_repository`, `capability_workflow`, engine-health and dispatch refusal tests after this seam change.

- [x] **Step 4.1: Add first-commit RED.** Build an artifact-only chain/diamond with real scoped artifacts and required producer evidence. Prepare `join` with consumed `code/source` and assert every ancestor edge, including both review nodes, is frozen.

```python
def test_phase_p_commits_all_metadata_but_no_execution(dag_preparation):
    result = dag_preparation.prepare_join()
    assert result.state == "waiting_node"
    assert dag_preparation.edge_keys() == ("code", "review-a", "review-b")
    assert dag_preparation.input_keys() == ("input:source",)
    assert dag_preparation.command_count() == dag_preparation.outbox_count() == 1
    for table in ("workflow_dispatches", "workflow_budget_reservations",
                  "workflow_dag_root_reservations", "capability_reservations",
                  "workflow_dag_writer_leases"):
        assert dag_preparation.count(table) == 0
```

`dag_preparation` is a new local fixture assembled from original routed DB, original input/command repositories and `ArtifactStore`; its convenience methods only inspect original tables or call actual P0 APIs.

- [x] **Step 4.2: Run RED.** Run `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_workflow_dag_preparation_repository.py -q -p no:cacheprovider --tb=short`. Expected: original v1 refusal/missing candidate support.
- [x] **Step 4.3: Implement exact transaction ordering.** Validate candidate scalar/type/P0 support before writes. In the original connection inspect schema/fence/open/cancel/pause, read complete current facts and validate candidate against current generations/evidence/output metadata; require no consumer execution footprint. If unresolved, insert full edges, freeze resolved bytes/digest/transport target/wait deadline once, write exact input triples, update step to waiting_node or ready and run revision once, append original event. Receive `prepare_dag` remains in that outer transaction until all command/outbox rows are written. No command may escape a later freeze/event failure.
- [x] **Step 4.4: Implement exact replay and ready transition.** If resolved is already frozen, read Task 2 persisted facts, validate persistent/live closure and compare candidate resolved/ancestors/target exactly. Identical replay changes no edge/ref/deadline/event/revision; conflicting inputs or generation pins fail. `mark_ready` re-fences, re-reads persisted/live facts and original receipt readiness in the same transaction, changes only waiting_node to ready, updates run revision once and emits one `step.inputs_received`; repeated ready check is zero-delta. It never calls `admit_step`.
- [x] **Step 4.5: Implement per-generation wait/defer semantics.** Defer only an identified eligible pending/waiting_node/ready generation with bounded existing reason codes and a non-extending `wait_deadline`; no positional predecessor query. An unprepared defer does not insert edges/resolved/commands. At an expired deadline, fence exact generation, preserve immutable prepared pins/commands, set undispatched consumer failed with `wait_deadline_exceeded`, update original run aggregate with pure DAG projection and append one event/revision. It does not cancel/expire/requeue a command outside original command authority, release execution rows or call linear `_project`. The live ready/receive path refuses expired waits. P0 implements no general pause/cancel/retry control.
- [x] **Step 4.6: Add CAS and rollback evidence.** Test stale revision, worker/epoch/workspace mismatch, expired lease, cancel/pause/open/drain/frozen, noncurrent consumer, regenerated consumed/unconsumed ancestor, missing outputs/evidence, exact replay and prior-code refusal. For edge/ref/command/outbox/step/run/event failure points use private monkeypatch seam or SQLite trigger; raise before/after each write. Compare `iterdump`, all table row counts, schema declarations, run revision, event sequence and owner queue before/after failure. Expected: byte-for-byte unchanged logical inventory, no orphan command/outbox or partial pin.
- [x] **Step 4.7: Verify no writer I/O and freeze.** Monkeypatch artifact byte APIs/network/provider/process operations and `sqlite3.connect` after entering the supplied writer; expected none invoked. Run new repository tests with Task 1–3 tests and `tests/test_workflow_repository.py tests/test_workflow_dag_repository.py tests/test_workflow_dag_inbox.py tests/test_artifact_input.py`. Root independently inspects the new helper and all original execution gates before Task 5.

## Task 5: Consume Phase P through the original fair coordinator

**Files:**
- Modify: `hub/infrastructure/workflow_repository.py:90-99,315-370,522-607,771-797,1051-1078`
- Modify: `hub/application/workflow_coordinator.py:105-159,168-404,486-491`
- Modify: `hub/infrastructure/workflow_input_resolver.py`
- Modify: `hub/composition/workflows.py:186-195,238-245`
- Create/Test: `tests/test_workflow_dag_preparation_coordinator.py`
- Modify/Test: `tests/test_workflow_coordinator.py`, `tests/test_workflow_input_resolver.py`, `tests/test_workflow_dag_routing.py`

**Consumes:** Tasks 1–4 exact types/readers/freeze/receive/ready APIs. Root owns all shared files for this task and must not overlap another agent's repository edits.

**Produces:** Add a preparation-only trusted registration, separate from `RegisteredWorkflowStep`, `RegisteredWorkflowPlan` and capability routes. It has no executor, budget, capacity or physical isolation grant:

```python
@dataclass(frozen=True, slots=True)
class RegisteredDagPreparation:
    owner_id: str
    workspace_id: str
    definition_digest: str
    step_key: str
    adapter_ref: CatalogRef
    policy_ref: CatalogRef
    input_target: str | None

CoordinatorSnapshot = WorkflowSnapshot | DagExecutionFacts

def coordinator_snapshots(
    self, claims: tuple[CoordinatorClaim, ...], *, now: float,
) -> tuple[CoordinatorSnapshot, ...]:
    return self._coordinator_snapshots_versioned(claims, now=now)

async def resolve_dag(
    self, facts: DagExecutionFacts, step_key: str, adapter_ref: CatalogRef,
) -> DagResolvedContract:
    return await run_owned_io(self._resolve_dag, facts, step_key, adapter_ref)
```

`RegisteredDagPreparation` belongs to `workflow_coordinator.py`; `coordinator_snapshots` belongs to `WorkflowRepository` and its protocol; `resolve_dag` belongs to the original `WorkflowArtifactInputResolver`. Their private implementations are required in those same modules. Preserve `snapshots(...)` and its v1 contract unchanged for existing callers/tests. `coordinator_snapshots` checks all claim scopes/epochs/leases once in the original read transaction, delegates schema 1 groups to `_snapshots`, schema 2 IDs to `WorkflowDagExecutionReader.read(connection=...)`, and returns exactly one bounded value per original claim. No truncation/default-empty graph is allowed.

Repository and coordinator each receive an exact bool constructor dependency `dag_preparation_enabled: bool = False`; coordinator also receives `dag_preparations: tuple[RegisteredDagPreparation, ...] = ()`. Root composition wires the same false-default dependency key `workflow_dag_preparation_enabled` and `workflow_dag_preparations`; neither is exposed as an environment/config/public operator switch in P0. Enabling one side alone does not enable execution and must fail composition validation before start. Original `dispatch_enabled` does not enable DAG preparation or dispatch.

### Scheduling query contract

Do not change `_v1_predicate` to return a permissive predicate. Keep original v1 indexed candidate query and add one explicit gate-aware DAG candidate query within the **same** original queue/claim operation. Select the earlier `(available_at, workflow_id)` candidate; schema preference must not starve either version. Each selected workflow updates the original lease/epoch and original owner service sequence once.

`_refresh_owner_queue` is currently static and has no runtime gate. Root may convert it into an instance helper after checking all actual callers; the source audit found instance calls in original repository, DAG create, control and delivery repositories. Preserve its upsert/last-served semantics. When gate is false, only v1 contributes owner readiness. When gate is explicitly enabled during original `init`, refresh existing owners in bounded owner pages so previously created DAG-only owners become discoverable; do not scan all workflow history on each tick. Gate disable causes bounded stale queue entries to be refreshed away, without mutating DAG pins.

Use the original `workflow_control_due`/existing available index only if EXPLAIN plus execution-count tests prove candidate work is bounded with large mixed v1/v2 histories. If a dedicated partial DAG due/available index is necessary, stop positive writer enablement at Section 10, have Root select the compatible version/declarations, and ship migration/reader/backup/tests together. Do not issue opportunistic `CREATE INDEX` during a tick or ignore v1 rows after `LIMIT`.

- [x] **Step 5.1: Write scheduler RED.** Create mixed owners with schema-1 rows and at least 120 earlier DAG rows, gate off and on; add 32-node DAG-only owner. Assert original fair owner rotation, bounded claim count, complete discriminated snapshot and fresh epoch. Gate-off existing v1 test keeps its original expected set; gate-on new test adds DAG through explicit dependency only.

```python
def test_original_tick_prepares_only_one_dag_step_and_never_dispatches(dag_tick):
    first = asyncio.run(dag_tick.coordinator.tick(dag_tick.clock()))
    assert first.claimed == first.examined == 1
    assert first.failures == ()
    assert dag_tick.frozen_step_keys() == ("left",)
    assert dag_tick.executor_calls == []
    assert dag_tick.count("workflow_dispatches") == 0
    dag_tick.clock.value += 1
    asyncio.run(dag_tick.coordinator.tick(dag_tick.clock()))
    assert dag_tick.frozen_step_keys() == ("left", "right")
```

`dag_tick` uses the original coordinator/repository with trusted P0 registrations and two no-input roots; a trap executor records any accidental call and then raises. Ready roots must not monopolize the next selection: deterministic order skips already-ready generations with no pending transport.

- [x] **Step 5.2: Run RED.** Run `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_workflow_dag_preparation_coordinator.py -q -p no:cacheprovider --tb=short`. Expected: original scheduler excludes DAG or missing discriminated API, not a fake-worker pass.
- [x] **Step 5.3: Implement explicit snapshot routing and fair claims.** Apply the query contract above. Extend release to exact inspected claim schema without calling execution paths; stale epoch/worker/lease remains zero-change false. `finally` always runs, including resolution failure/cancellation. Gate-off DAG never reaches a claim. A failed batch read releases already-issued claims safely.
- [x] **Step 5.4: Resolve artifact P0 candidates outside writer.** Add `_resolve_dag` to the original resolver. Validate current facts, consumer contract and registration policy. Refuse prior-code consumption before calling code publication byte helpers. For artifact prior refs read the exact generation's triple from facts; authorize every fixed artifact/source bundle with original scoped ArtifactStore metadata, build exact original `AuthorizedInputs`, and call `resolve_execution_contract(..., code_publications=())` only when its complete-output code material requirement is not triggered. If unrelated code outputs in facts would make that bridge demand irrelevant materials, call original `resolve_dag_contract` with the bounded exact typed current artifact outputs relevant to consumed artifact refs plus complete current-step map; do not silently filter away a consumed code output. The live writer repeats candidate binding and all-ancestor validation. No artifact I/O happens after entering writer.
- [x] **Step 5.5: Add one bounded DAG branch.** In original `_advance`, dispatch on exact `DagExecutionFacts` before linear reason/expire/project logic. Validate canonical definition. If gate closed, do no preparation. If paused/cancelled/non-open, do no new preparation and preserve metadata. Inspect deterministic waiting_node prepared candidates first for receipt/expiry, otherwise choose the first graph-ready unprepared candidate from original pure projection. At most one mutation/check action is attempted per workflow, then return. `ready` without a pending transport is skipped. Never call linear `_inspect`, `_reconcile`, `admit_step`, budget service admission or capability admission for DAG.
- [x] **Step 5.6: Preserve action and failure semantics.** DAG action cost is one bounded preparation/receipt operation, reserved before executing it; metadata preflight does not make action limit unbounded. Existing v1 budget tick remains its original separate cost, and no DAG budget API is invoked. Unavailable registration/context/alias/Node uses per-step P0 defer, which emits only on an actual change and preserves deadline. Stale CAS/lease raises bounded failure in original `TickSummary`; finally release cannot overwrite a newer claim. Expiry uses Task 4 per-generation method, not linear expire. Do not loop after defer/write on an old revision.
- [x] **Step 5.7: Verify real concurrency and default-off composition.** Run two real process coordinators contending for one workflow; expected one preparation write set and one deterministic command. Kill/reclaim the older coordinator lease; its write/release cannot mutate new claim. Verify action_limit 1 and workflow_limit bounds, cancellation during preflight, mixed-schema fairness and no history-linear query work. Build original app composition with no dependencies and assert both gates false; explicit P0 wiring still has no DAG executor registration/admission. Run new coordinator tests plus original coordinator/resolver/routing suites. Root reviews before aggregate chain tests.

## Task 6: Validate prepared state through whole-platform backup and restore

**Files:**
- Modify: `hub/infrastructure/platform_backup.py:337-455`
- Modify: `hub/infrastructure/workflow_dag_schema.py:139-152`
- Create/Test: `tests/test_workflow_dag_preparation_backup.py`
- Modify/Test when needed: `tests/test_platform_backup.py`, `tests/test_platform_backup_encrypted.py`
- Read only: Tasks 1–4; `hub/infrastructure/workflow_routing_schema.py`, original artifact inventory/backup code and command schema

**Consumes:** Task 1 persistent validator and Task 2 history reader. Offline backup has no runtime `dag_preparation_enabled`, no current credential permission grant and no model/physical execution authority.

**Produces:** A same-connection offline semantic inspector in `workflow_dag_preparation_reader.py` owned by Task 2's owner after a sequential handoff, or called entirely from backup owner without editing that shared file. Exact API if placed in reader:

```python
def validate_prepared_snapshot(
    repository: WorkflowRepository, connection: sqlite3.Connection,
) -> None:
    """Page original DAG runs and each frozen generation; metadata only."""
    _validate_prepared_snapshot_bound(repository, connection)
```

The private implementation lives beside the function. It pages runs at 128 and prepared identities at 32, validates each exact history DTO and original command metadata. It never constructs a second connection or changes an expired historical row. Backup currently owns a raw read-only sqlite connection without an explicit transaction/FK-on context; before calling the strict reader, adapt this original connection by setting FK ON **before** `BEGIN`, then hold one read transaction for the full snapshot contract and close it normally. Do not call a runtime reader which silently reopens the same file. Existing standalone inspector call patterns remain valid for schema-only checks.

### Offline command checks and cryptographic scope

Backup must validate metadata binding, expected command/outbox cardinality, deterministic IDs/grants, owner/workspace/target/ref/generation/input digest, argument shape/hash, retained original expiry/signature fields and exact succeeded result shape. It rejects missing/extra/foreign commands or conflicting input triples. Bounded candidate query detects commands claiming the workflow/generation by arguments as well as expected IDs, so an extra unexpected `receive-...` row is not ignored.

The backup format does not currently carry a trusted command verification public key. Do not claim offline cryptographic re-verification from a nonempty signature string or invent a key from the command itself. Preserve signed envelope bytes/fields exactly. Runtime readiness after restore still requires configured trusted key plus original credential/lease guards and remains disabled by frozen admission. A future release may add a reviewed trusted key manifest; it is not part of this plan. Tests distinguish offline semantic rejection from runtime signature rejection.

- [x] **Step 6.1: Add backup RED.** Prepare a real waiting_node DAG with full pins/command/outbox but zero dispatch/holds; use original `PlatformBackupService` to create/inspect/restore. Test both old and current consumer generations and expired historical command/deadline.

```python
def test_prepared_without_dispatch_round_trips_frozen(dag_backup):
    dag_backup.prepare()
    before = dag_backup.preparation_inventory()
    dag_backup.service.create_backup(dag_backup.db, dag_backup.artifacts, dag_backup.backup)
    dag_backup.service.inspect_backup(dag_backup.backup)
    dag_backup.service.restore_backup(dag_backup.backup, dag_backup.restored)
    assert dag_backup.restored_preparation_inventory() == before
    assert dag_backup.restored_admission_mode() == "frozen"
    assert dag_backup.restored_dispatches() == ()
```

`dag_backup` uses original backup service/store directories with real immutable input/output/evidence artifacts. Its inventory omits expected frozen-admission metadata changes but includes every pin/ref/command/outbox/result byte.

- [x] **Step 6.2: Run RED.** Run `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_workflow_dag_preparation_backup.py -q -p no:cacheprovider --tb=short`. Corrupt closure cases must initially demonstrate the old validator's missing semantic rejection, not merely valid backup success.
- [x] **Step 6.3: Integrate persisted semantic checks.** Call the shared bounded history validator from original `_workflow_contract` after original schema/routing/isolation/FK checks. Prepared generation scope is determined by non-null resolved snapshot/digest, not state alone or edge existence; roots have no edges. Validate incomplete resolved pairs, unprepared consumer with edges, missing/extra input refs/commands/outbox, prior-code P0 unsupported data, and nonzero consumer execution footprint. Do not require history `is_current=1` or present-day deadline/node enablement.
- [x] **Step 6.4: Add corruption and compatibility matrix.** Corrupt one edge/input/command binding at a time, including unused transitive ancestor, missing/extra/foreign/workspace/definition/generation and regenerated-identical-content substitution. Expected: bounded backup error before publishing restore target; source and original backup remain intact. Preserve v1, reader18 and reader19 stores and original artifact inventories. A correct historical old pin plus a newer current generation remains a valid backup; it fails only the live validator.
- [x] **Step 6.5: Verify restore never runs work.** Restore waiting_node/ready states while admission frozen. Construct original coordinator with gate false then true against frozen store; expected no claim/receive authorization/executor call. Original Node journal pending receipts remain local historical evidence and do not unfreeze Hub. Run new backup tests with original plaintext/encrypted backup, DAG migration/routing/isolation compatibility suites. No new schema marker without Section 10 review.

## Task 7: Prove the consumed vertical slice and update evidence

**Files:**
- Create/Test: `tests/test_workflow_dag_preparation_integration.py`
- Update only after implementation evidence: `docs/superpowers/plans/2026-12-03-dag-phase-p-preparation.md`
- Root separately updates authority index/status files; no implementation worker edits them.

**Consumes:** All earlier production interfaces. Test convenience fixtures are local and may wrap original methods; they must not replace coordinator, command store, receiver, artifact store or ready commit with a fake success implementation.

**Produces:** Deterministic original-class integration evidence, with loopback in-process HTTP/WSGI test transport only as the wire carrier. The original application routes, Node credentials, command signatures, leases, content authorization and receipt guard execute. No real provider/account or external network is required.

- [x] **Step 7.1: Write original-chain RED before final wiring.** Assemble the existing platform app/DB/artifact stores, original WorkflowCoordinator, NodeClient, NodeExecutor, ArtifactReceiver and durable Node journal. Use actual original poll/content/receipt handlers. Root's first tick must produce waiting_node; one real `NodeClient.poll_once()` must transfer verified bytes and commit exact command receipt; next coordinator tick must produce ready.

```python
def test_original_coordinator_node_receive_round_trip_stops_at_ready(full_p0):
    first = asyncio.run(full_p0.coordinator.tick(full_p0.clock()))
    assert first.failures == ()
    assert full_p0.step().state == "waiting_node"
    assert full_p0.node.poll_once(limit=1)["receipts"] == 1
    assert full_p0.command()["status"] == "succeeded"
    full_p0.advance_poll()
    second = asyncio.run(full_p0.coordinator.tick(full_p0.clock()))
    assert second.failures == ()
    assert full_p0.step().state == "ready"
    assert full_p0.received_bytes() == full_p0.source_bytes
    assert full_p0.execution_inventory() == {
        "workflow_dispatches": 0, "workflow_budget_reservations": 0,
        "workflow_dag_root_reservations": 0, "capability_reservations": 0,
        "workflow_dag_writer_leases": 0,
    }
```

`full_p0` is a new local aggregate fixture using the original production classes and handlers listed above. `advance_poll` advances only the deterministic test clock; it does not update a workflow or command row.

- [x] **Step 7.2: Run RED and complete actual wiring.** Run the aggregate module before final composition; expected missing P0 wiring/guard prevents round trip. Complete only already-reviewed wiring defects in the owning task's files with a sequential owner handoff. Re-run same test; expected original-chain success with no execution rows.
- [x] **Step 7.3: Verify recovery and adversarial races.** Restart coordinator after prepared commit; same pins and command survive. Lose Node receipt acknowledgement after Hub commit, restart receiver and poll; exact receipt retry is accepted zero-delta. Expire active command lease to unknown; subsequent ticks never create a second command/grant or mark ready. Race two coordinators and a producer-generation change; only original fence winner can prepare, stale consumer never becomes ready. Regenerate unused ancestor with same output bytes; live receipt/ready path refuses old pins while historical backup remains valid.
- [x] **Step 7.4: Verify the original P0 refusal and zero-command families.** At the P0 checkpoint, parameterize artifact prior output, direct artifact, direct code reference source bundle, no-input root and explicit Hub-consumed root. Assert no-input/Hub paths still freeze resolved bytes/edges/refs exactly with no receive command. Consumed prior-code publication is refused before P1, with complete logical DB inventory/event sequence/revision unchanged. The completed P1 extension removes that refusal only for exact validated historical materials; malformed or unsupported materials remain refused. Provider/executor/capability/budget/admit calls remain unused in both phases.
- [x] **Step 7.5: Run the complete focused matrix and static checks.** Use Section 11 commands; retain exit code and count for each bounded batch. Root independently reviews diffs, same-connection boundary, complete edge closure, no execution writes, command exact replay and default-off composition before marking any task complete. The same focused tests passing do not certify full platform CI, physical Windows acceptance or DAG execution.
- [x] **Step 7.6: Record reviewable evidence and handoff.** Append actual RED/GREEN commands, dated results, exact scope, unresolved failures and original-chain test names under Section 13. Do not invent counts/commits or add checks merely to claim activity. Workers provide owned file list and SHA-256 manifest; Root alone stages/checkpoints and updates inbound authority links. No user confirmation is required for the already-authorized development scope.

## 10. Reader20 selection and compatibility conditions

Root made this decision before enabling a build that writes P0 preparation metadata. Existing columns and D2a edge storage are sufficient, but reader compatibility includes persisted semantics, scheduler indexes and receive-command lookup bounds, not just columns.

1. Inspect old reader18/19 behavior on nonempty prepared edges, resolved refs and receive commands. If an older runtime/backup can silently accept incomplete or corrupted prepared closure instead of refusing unsupported semantics, preserving its marker is unsafe even if it cannot dispatch DAG. Select a new minimum-reader contract with the real P0 writer/readers/backup/restore/scheduler in one reviewed release.
2. Check the current repository marker allocation at that time. Reader 19 is occupied. Reader 20 is only a candidate if still unallocated; this document does not reserve it or introduce a `READER_VERSION=20` constant.
3. If original indexes do not bound mixed-schema DAG candidate work, approve exact partial due/available declarations and inspector fingerprints before creating them. Preserve the existing v1 partial indexes and v1-before-LIMIT behavior. Readiness and signed-receipt verification must also avoid scanning every command owned by a tenant: the reader20 command association index and predicate must match exactly, including malformed-JSON safety.
4. Reader20 is consumed by the original runtime inspector, DAG schema/routing/isolation inspectors, create/replay readers, current facts/history readers, scheduler, signed receive/readiness checks, original backup/restore and tests together. No empty marker/table/diagnostic-only shell.
5. Execute original artifact snapshot barrier → platform writer → full DB/artifact prebackup → additive DDL/marker → complete inspection → commit. Never acquire the artifact barrier after entering writer. Inject failure before/after each marker/index step; original pair/prebackup remains recoverable and all preparation/execution gates closed.
6. The approved exact reader20 file map includes `hub/infrastructure/workflow_preparation_schema.py`, `tests/test_workflow_dag_preparation_migration.py`, `tests/test_workflow_dag_preparation_query_budget.py`, `hub/infrastructure/artifact_input_repository.py`, and `hub/infrastructure/platform_backup.py`, plus Root-owned acceptance points listed in Section 3. The additive command index is `workflow_preparation_command_assoc` on `platform_commands(owner_id, CASE-guarded workflow_id, step_key, generation)`; migration requires the original command table before backup, and its inspector verifies exact expression shape. Runtime and staged-backup prepared-command queries use matching CASE expressions. This contract adds no business table and does not alter the original command lifecycle.

The selected marker/index contract must be verified with old-reader refusal/compatibility tests and EXPLAIN/count evidence. “No new columns” alone is not that proof. Section 11 commands run with the actual installed contracts, not a manually spoofed inspector bypass.

## 11. Verification commands and expected results

Run commands from the repository worktree. No install/download is needed for these tests. Every expected PASS below is an acceptance target, not a claim that unimplemented P0 code already passes.

### Per-task RED/GREEN

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_workflow_dag_preparation_contract.py -q -p no:cacheprovider --tb=short
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_workflow_dag_preparation_reader.py -q -p no:cacheprovider --tb=short
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_workflow_dag_preparation_receipts.py -q -p no:cacheprovider --tb=short
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_workflow_dag_preparation_repository.py -q -p no:cacheprovider --tb=short
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_workflow_dag_preparation_coordinator.py -q -p no:cacheprovider --tb=short
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_workflow_dag_preparation_backup.py -q -p no:cacheprovider --tb=short
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_workflow_dag_preparation_integration.py -q -p no:cacheprovider --tb=short
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_workflow_dag_preparation_migration.py tests/test_workflow_dag_preparation_query_budget.py -q -p no:cacheprovider --tb=short
```

For each new API, capture an intended failing assertion/import/schema refusal before implementation, then require the same test to pass after the change. Exact counts are recorded only from completed fresh runs. A fixture syntax failure is repaired before counting RED.

### Current-domain compatibility

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_workflow_dag.py tests/test_workflow_dag_resolver.py tests/test_workflow_dag_projection.py tests/test_workflow_dag_execution_facts.py tests/test_workflow_dag_execution_reader.py tests/test_workflow_dag_execution_adapter.py tests/test_workflow_dag_code_publications.py tests/test_workflow_contract.py tests/test_workflow_identity.py -q -p no:cacheprovider --tb=short
```

Expected: all pass; schema-1 canonical bytes/digests unchanged; current facts continue complete bounded 32-step behavior; no historical substitution.

### Original storage/coordination/receive compatibility

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_workflow_repository.py tests/test_workflow_coordinator.py tests/test_workflow_input_resolver.py tests/test_workflow_dag_repository.py tests/test_workflow_dag_inbox.py tests/test_workflow_dag_routing.py tests/test_artifact_input.py tests/test_artifact_receive.py tests/test_platform_node_runtime.py tests/test_platform_node_http_e2e.py tests/test_node_poll_credentials.py tests/test_node_command_control.py tests/test_platform_command_timing.py tests/test_platform_command_reconciliation.py -q -p no:cacheprovider --tb=short
```

These exact existing paths were verified on 2026-12-03. Original NodeClient durable-receipt retry coverage is in `tests/test_platform_node_http_e2e.py`; no standalone `test_node_client.py` is assumed. Aggregate tests additionally execute the actual NodeClient/receiver classes and original command ingress.

Expected: all selected existing tests pass; gate-off v1 fairness unchanged; exact stored receipt replay retained. Run the following exact existing execution-refusal/health suites before fence integration is accepted:

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_workflow_dispatch.py tests/test_workflow_control.py tests/test_workflow_budget.py tests/test_capability_workflow_lifecycle.py tests/test_capability_reservations.py tests/test_capability_dispatch.py tests/test_capability_coordinator.py tests/test_engine_health.py tests/test_engine_health_accounts.py tests/test_engine_health_composition.py tests/test_engine_health_repository.py tests/test_engine_health_root.py tests/test_engine_health_routing.py tests/test_engine_health_workflow.py tests/test_engine_health_workflow_schema.py tests/test_engine_health_http.py tests/test_node_engine_health.py -q -p no:cacheprovider --tb=short
```

Expected: original schema-2 dispatch/capability/control/budget paths keep refusing execution; engine-health and Node trust behavior remain unchanged. The frontend health browser tests are outside this backend preparation-only slice; Root runs them if shared UI wiring is later changed.

### Backup/schema compatibility

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_platform_backup.py tests/test_platform_backup_encrypted.py tests/test_workflow_dag_schema.py tests/test_workflow_dag_migration.py tests/test_workflow_dag_routing.py tests/test_workflow_dag_isolation_compatibility.py tests/test_workflow_schema_catalog.py -q -p no:cacheprovider --tb=short
```

Expected: all pass; prepared-without-dispatch restores frozen; reader18/19 reject reader20 before unsupported row reads; the explicit 19→20 migration installs and inspects the exact scheduler and command-association indexes under the whole-pair backup barrier; query-budget evidence proves tenant command volume does not drive per-generation receipt lookup. Old empty DAG/v1 stores remain readable under their inspected markers, and future/malformed markers fail before unsupported reads/writes.

### Static and ownership checks

```bash
python3 -m ruff check hub/domain/workflow_dag_preparation.py hub/infrastructure/workflow_dag_preparation_reader.py hub/infrastructure/workflow_dag_preparation_repository.py hub/infrastructure/workflow_repository.py hub/infrastructure/workflow_preparation_schema.py hub/infrastructure/artifact_input_repository.py hub/application/artifact_input_service.py hub/application/workflow_coordinator.py hub/infrastructure/workflow_input_resolver.py hub/infrastructure/platform_backup.py hub/infrastructure/workflow_dag_schema.py hub/composition/workflows.py tests/test_workflow_dag_preparation_contract.py tests/test_workflow_dag_preparation_reader.py tests/test_workflow_dag_preparation_receipts.py tests/test_workflow_dag_preparation_repository.py tests/test_workflow_dag_preparation_coordinator.py tests/test_workflow_dag_preparation_backup.py tests/test_workflow_dag_preparation_integration.py tests/test_workflow_dag_preparation_migration.py tests/test_workflow_dag_preparation_query_budget.py
git diff --check
git status --short --branch
```

Also parse each owned Python file with `ast.parse(source, feature_version=(3, 10))`; strict-decode all owned sources/docs as UTF-8 and reject BOM. Validate every local Markdown link in this plan resolves. Expected: no syntax/lint/encoding/link/diff-whitespace error and no unauthorized file edit. Existing unrelated working-tree changes are reported, not repaired or staged.

## 12. P1 prior-code publication upgrade boundary and implementation record

The P0 plan originally froze prior-code publication as an unsupported boundary.
The companion [P1 prior-code preparation plan](2026-12-03-dag-prior-code-preparation.md)
has now implemented that complete extension on the isolated development branch.
This section remains the contract boundary: it records what P1 had to prove and
does not grant checkout, build, provider execution, or DAG dispatch authority.

Required grouped file map:

- `hub/domain/workflow_dag_preparation.py`: exact historical code material DTO bound to full `DagGenerationRef`, output key, publication-envelope triple, raw bounded bytes and source-bundle triple; persistent pure parser/hash binding reuses original code publication parser/spec validation. No arbitrary code/path supplied by DTO.
- `hub/infrastructure/workflow_dag_preparation_reader.py`: read exact historical envelope metadata; identity-scoped material input never substituted by current output.
- `hub/infrastructure/workflow_dag_code_publications.py`: pre-read historical selected envelope bytes outside platform writer using original ArtifactStore and retention/snapshot protocol; per-envelope 65536 and bounded total bytes; pure revalidation under original writer compares pre-read material identity to freshly re-read DB metadata.
- `hub/infrastructure/workflow_input_resolver.py`, `hub/infrastructure/workflow_dag_preparation_repository.py`, `hub/infrastructure/artifact_input_repository.py`, `hub/application/artifact_input_service.py`: resolve/read-authorize/prepare/ready paths all carry exact pre-read materials and reject stale metadata.
- `hub/infrastructure/command_repository.py`: original receipt ingress needs a reviewed transaction-external preflight before its writer and a same-writer metadata recheck. The present `artifact_receive_guard` callback runs inside writer and cannot itself do I/O. Preserve all old command/credential/lease/terminal replay behavior; do not create a second receipt store.
- Original HTTP Node receipt/content service or transport owner located at implementation time: only the existing ingress gains material preflight; no parallel receipt endpoint. Root first runs `rg -n 'record_receipt\(|artifact_inputs.*content|nodes/receipts' hub` and freezes its exact production file map before authorization.
- `hub/infrastructure/platform_backup.py`: pre-read bounded historical envelope bytes from the original already-staged backup artifact tree, then apply exact pure history/material linkage. Offline semantic versus cryptographic key trust remains explicit.
- Tests: extend `tests/test_workflow_dag_preparation_contract.py`, `tests/test_workflow_dag_preparation_reader.py`, `tests/test_workflow_dag_preparation_receipts.py`, `tests/test_workflow_dag_preparation_repository.py`, `tests/test_workflow_dag_preparation_backup.py`, `tests/test_workflow_dag_preparation_integration.py`, `tests/test_workflow_dag_code_publications.py` and the original command/Node route suites. Add raw-envelope hash/spec/source tamper, stale historical/current material, no writer I/O, preflight-to-writer race, lost receipt ack and backup restore cases before widening P0 refusal.

P1 removed `dag_code_output_preparation_unsupported` only for the exact consumed
historical publication family after the complete entry/preflight/writer/receive/
backup chain was exercised. Missing, stale, conflicting, malformed, unselected or
over-limit materials still fail closed with the existing error families. P1 does
not grant checkout/build/provider execution; final Phase A and qualified executor
remain separate releases.

## 13. Execution evidence and Root review register

This document was authored from source inspection on 2026-12-03. Implementation evidence below records completed fresh checks for the current isolated branch.

| Gate | Required permanent evidence | Current status |
|---|---|---|
| Interface review | Exact history DTO, persistent/live API, bounds and P0 family selection | Root reviewed; six-field footprint and unresolved defer amendment frozen |
| Task 1 | New pure contract tests with intended RED/GREEN and strict slots | 94 focused tests; Root fresh five-module matrix 597 passed in 3.19s; review fix recorded below |
| Task 2 | Original-connection/history/sentinel/readonly tests | Implemented and covered by the final focused aggregate |
| Task 3 | Exact original envelope replay, credential/lease receipt security and receiver recovery | Implemented and covered by the final focused aggregate |
| Task 4 | Atomic full write set, replay/CAS/fault rollback, no execution writes/I/O | Implemented and covered by the final focused aggregate |
| Task 5 | Original fair coordinator/default-off/one-step/action/race evidence | Implemented and covered by the final focused aggregate |
| Task 6 | Historical semantic closure and frozen whole-pair restore | Implemented and covered by the final focused aggregate |
| Task 7 | Real original-class Node round trip, recovery and full focused matrix | Integration test frozen; root fresh aggregate and query-budget gate verified |
| Marker decision | Root-approved semantic/index compatibility proof and actual version choice | Reader20 selected; command-association query-budget hardening verified |
| Documentation closure | Root inbound DAG/workbench index links and actual delivery status | Root-owned and updated for this checkpoint |

Before a completion claim, Root reads the current diff and independently runs the relevant fresh verification commands. Passing P0 proves durable preparation and authentic original receive readiness only. It does not prove DAG dispatch, hard budgets, parallel execution, physical isolation, code checkout or production deployment.

## 14. Root execution decisions and evidence / 2026-12-03

### Reader20 and bounded candidate index selection

Root selects minimum reader **20** for the coherent P0 preparation release.
Source search confirms 20 is unallocated. Independent actual reader18/19 whole
backup probes accepted non-ancestor prepared edges, and reader19 accepted a
resolved-digest-only pair. Old runtime execution refusal does not repair that
backup semantic gap. Separate DAG filtering through `workflow_control_due` also
scanned a 120-row v1 prefix (628 VM operations versus 20 for the unfiltered first
item). Therefore old-reader marker preservation is rejected.

The approved additive declarations are a single metadata table
`workflow_preparation_schema_meta(singleton,schema_version,minimum_reader_version)`
with exact integer row `(1,1,20)`, plus exact partial indexes
`workflow_preparation_v2_due` on `(owner_id,next_poll_at,workflow_id)` and
`workflow_preparation_v2_available` on
`(owner_id,max(next_poll_at,coalesce(lease_expires_at,0)),workflow_id)`, both with
`workflow_definition_version=2 AND` the original exact `SCHEDULABLE` predicate.
It also includes `workflow_preparation_command_assoc` on `platform_commands` with
four ordered keys: `owner_id`, then exact CASE-guarded JSON expressions for
`workflow_id`, `step_key` and `generation`. This non-partial expression index
keeps malformed JSON safe and lets receipt/readiness association lookups seek the
complete tenant/workflow/step/generation tuple. Original runtime and staged
backup prepared-command queries use the matching three CASE predicates and
retain the deterministic command-ID primary-key branch. The real fixture review
measured 50,417 VM steps at 2,048 same-tenant unrelated commands without the
index; the candidate index/predicate used 84. The index adds write/storage cost
to command rows; Root acceptance records the bounded lookup evidence and exact
schema inspection. There is no preparation business table or extra queue.
Preserve both original v1 partial indexes. The new optional inspector is a
schema leaf, not a recursive history-reader call.

The explicit backed-up migration is reader19→20 only, default disabled, with
artifact snapshot barrier before the original platform writer, whole-pair
prebackup, additive meta/index installation and marker CAS in one transaction.
Reader18/19 source must reject marker20 before unsupported row reads. Root owns
all repository/coordinator wiring. Migration/runtime/backup consumer acceptance
ships together; an unfinished writer must require both its private default-false
gate and fully inspected reader20. No public environment switch or execution
qualification is introduced.

Contract amendments frozen before Task2: `root_budgets:int` is the sixth mandatory
footprint field; it counts workflow-wide root reservation rows and must be zero.
First freeze permits unresolved pending/waiting_node after defer with an existing
finite deadline; candidate has no clock, writer checks expiry and never extends
that deadline. Ready is exact resolved replay only. Public history pages perform
whole-workflow orphan/scope auditing; those offline absence proofs may be linear
in historical rows, while per-generation closure and page memory remain bounded.
Private same-transaction helpers may skip an explicitly completed audit; public
methods cannot skip it.

### Task 1 pure contract checkpoint

The new pure domain module retains exact generation identities, transitive
ancestor closure, immutable input triples and the six-field zero-execution
footprint. Persistent validation preserves historical rows; live validation adds
current generations, open gates and the real wait deadline. Candidate validation
uses the complete current facts and original core resolver. Prior code outputs
remain explicitly unsupported in P0.

Independent review found a persistent/live asymmetry: two direct code references
with the same repository/base/head/tree identity could retain different source
bundles even though candidate resolution rejected them. The focused regression
first reproduced that acceptance. The fix reuses the core identity registry in
the historical contract rebuild, without manufacturing a current graph or
resolving historical rows against newer generations. Both conflicting and legal
same-bundle cases are covered.

Root fresh verification after the fix:

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_workflow_dag_preparation_contract.py tests/test_workflow_dag_resolver.py tests/test_workflow_dag_execution_facts.py tests/test_workflow_dag_execution_adapter.py tests/test_workflow_dag_projection.py -q -p no:cacheprovider --tb=short
```

Result: **597 passed in 3.19s**, with no failure or skip. Another Root-selected
matrix including the original execution reader and code publication tests passed
571 tests in 5.90s; the sets overlap and are not additive. The earlier pre-fix
595-test run is superseded. Domain checkpoint files have SHA-256
`7c3c5c168c630fc9a740082a9b3a995bd7bd3cf987e1876aff86f79bb997c330`
(module) and
`50752465a27c51d6c9e139e0ab2c0a6667c416fbcbb55d4fd7ecf3b366717254`
(tests). No writer, scheduler, command delivery, dispatch or physical execution
completion is claimed by this checkpoint.

### Root integrated P0/P1 checkpoint — 2026-12-03

The isolated branch now contains the complete preparation and prior-code
publication slice. Root independently reviewed the changed production call
chain; the delegated production review reported **no P0/P1/P2 findings**.
The final focused command covered code publications, preparation contracts,
reader/repository/coordinator/integration, original Node receipts and artifact
input, staged backup/migration, platform delivery and external-output recovery.

Fresh result: **929 passed, 5 skipped in 128.38s**. The five skips are existing
platform-specific cases. `python3 -m compileall -q hub tests` and `git diff --check`
also passed. Focused Ruff/baseline comparison found no new diagnostics; remaining
diagnostics are pre-existing findings in older large modules. The P1 plan's
end-to-end suite now covers two producer generations with different publication
and source-bundle triples; that follow-up idea is covered.

This checkpoint proves local L1/L2 preparation, authentic original Node receive,
and staged backup/restore behavior. It does not claim production deployment,
real provider execution, checkout/build, DAG dispatch, parallel admission,
physical isolation, or an enabled gate. The branch remains uncommitted and the
protected `main` worktree is unchanged.
