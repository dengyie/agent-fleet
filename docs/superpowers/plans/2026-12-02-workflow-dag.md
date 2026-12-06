# Workflow DAG Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use `executing-plans` to implement this plan task by task. The user has authorized delegation; the parent owns shared-file integration and reviews each delivery. Steps use checkbox (`- [ ]`) syntax for tracking. Workers do not stage or commit; the parent creates reviewed checkpoints.

**Goal:** Add bounded, immutable Workflow schema 2 DAG definitions, then durable parallel admission, recovery, and a verified fan/join UI while preserving every schema 1 byte and execution rule.

**Architecture:** Schema 2 uses a separate immutable Python type and canonical expanded snapshots. The existing Workflow database, repository, coordinator, artifact/input resolution, operation receipts, command outbox, authorization and native execution remain authoritative. New DAG modules are bounded migration/projection/transaction helpers used by that authority; they cannot open an independent DAG store or run a parallel coordinator. D1 only parses and analyzes static graphs; D2–D4 explicitly integrate schema 2 after their independent tests pass, so legacy Hub type checks continue to refuse an unintegrated DAG.

**Tech Stack:** Python 3.10+, stdlib frozen dataclasses, heapq and SQLite WAL, existing Flask/Workflow services, pytest, existing native JavaScript UI and installed Chrome. No new external dependency, live model call or production deployment.

## Global Constraints

- Source specification: [D: Workflow schema 2](../../development/agent-workbench/subsystems.md#dworkflow-schema-2-的并行分发与汇合). Current integration context: [architecture](../../development/agent-workbench/architecture.md), [delivery register](../../development/agent-workbench/delivery.md).
- Check the existing feature branch/status/worktree list before edits. Preserve unrelated edits. C3's 19 frozen frontend/test files are outside D1 ownership. All output is UTF-8 without BOM.
- Schema 1 parser, failure semantics, linear order, maximum 8 steps, canonical bytes/digests, resolved schema 1 envelopes, old receipts, dispatch tokens and same-store recovery remain unchanged.
- Workflow schema 2 supports exactly a static DAG of 1–32 uniquely named steps, at most 8 distinct direct predecessors per step, `max_parallel` 1–4, and only `failure_policy="fail_fast"`. No dynamic subgraphs, conditions, optional join or loops.
- Expanded definition fields are exact. Booleans are not integers. Registry IDs use the existing bounded ASCII `_id` grammar; revisions/budgets are exact integers within `0..9007199254740991` (revisions positive). Existing contract objective/input/output/schema limits still apply.
- JSON decode/canonical limits remain 64 KiB total, depth 32; each expanded WorkContract remains at most 16 KiB. A 32-step graph that exceeds 64 KiB is rejected before persistence.
- Register local contract references before admission and expand full WorkContracts once. Execution never consults mutable `contract_ref` definitions. Expanded wire `steps` contain `kind`, `contract` and typed isolation, never a raw path, argv, shell or model-provided capability.
- Multiple roots, multiple sinks, a singleton and isolated explicitly declared nodes are allowed: all are mandatory independent work. Dependency edges are exactly the declared `requires`; declaration order creates no implicit edge. Every sink is included in completion/acceptance.
- Missing predecessor, self-loop, duplicate edge, duplicate step or any cycle rejects the graph. Kahn traversal uses step-key lexical ordering; canonical step order and each dependency list are deterministic across input list permutations.
- Prior-output inputs must identify a required output of a transitive ancestor. Sibling/future/unrelated outputs cannot be consumed. Concrete artifact/code types and byte limits are rechecked when original AuthorizedInputs resolve the exact producer generation.
- Top-level budget is an exact `{max_tokens,max_model_requests}` frozen ceiling. The sum of all node ceilings must fit it and remain safe; a node ceiling covers its retries, rather than being multiplied by parallelism or generations.
- Isolation is a discriminated immutable value: `read_only`, `isolated_writer` with `workspace_ref: CatalogRef`, or `serial_writer` with `writer_ref: CatalogRef`. References enter canonical bytes. Registry resolution and original scoped authorization grant execution, not these declarations. Incomparable isolated writers cannot share the same registered workspace ID.
- Schema 2 remains unexecutable until D2/D3 explicit integration gates pass. A failed/unknown branch cannot release join, new downstream generation cannot consume old outputs, coordinator lease loss cannot create a new logical command.
- Default-off gates for definition admission, migration, dispatch and UI are independent and strict booleans. Existing installed schema/reader markers are validated even when new admission is off; unresolved work stays visible and recoverable.
- Database migration requires a verified whole platform database + referenced artifacts prebackup, frozen writers, explicit migration, post-transaction schema validation and tested restore. No cross-store atomicity claim.
- No stage/commit, production gate enablement, model execution, external messaging, or unapproved shared Hub/UI edits by a worker.

## Baseline findings and file ownership

At `1b951bf`, `fleet_core/workflow/contract.py` is the actual shared parser. Hub `workflow_contract.py` and `workflow_contract_types.py` are compatibility aliases. There is no fleet_core projection module: `hub/domain/workflow_projection.py` currently owns linear projection and checks exact `WorkflowDefinition` and `1..8` current steps.

`WorkflowRepository.create_or_get`, `_snapshots`, `freeze_inputs`, `admit_step`, `refresh_projection`, `apply_observation` and `ensure_stop` are existing durability seams. `WorkflowCoordinator._active` and `WorkflowProjection.eligible_step` select one step. `workflow_steps.position` is constrained to 0–7. `WorkflowControlRepository` cancellation has LIMIT 8 and unknown-cancel requires exactly one unresolved step. These limits must be explicitly versioned in D2/D3; relaxing parser limits alone cannot enable dispatch.

| Slice | Owned files | Reviewable result |
|---|---|---|
| D1 pure contract | Modify `fleet_core/workflow/contract.py`; create `fleet_core/workflow/dag.py`, `tests/test_workflow_dag.py`; this plan | Separate v2 value, exact parse, topology, input ancestry, budget/isolation checks, byte-stable v1 tests. No Hub I/O. |
| D2 durability | Parent assigns `hub/infrastructure/workflow_dag_schema.py`, `hub/infrastructure/workflow_dag_repository.py`, existing schema/repository/records/control/backup/retention seams; new `tests/test_workflow_dag_repository.py`, `tests/test_workflow_dag_migration.py` | Explicit migration, generation-scoped edges/admission/reservations/writer leases, crash-safe current/history, v1 mixed-store restore. |
| D3 projection/dispatch | Parent assigns `hub/domain/workflow_dag_projection.py`, `hub/application/workflow_dag_coordinator.py`, original coordinator/control/budget/executor/registration interfaces; new `tests/test_workflow_dag_coordinator.py`, `tests/test_workflow_dag_e2e.py` | Ready set, root budget gate, bounded concurrency, fail-fast cancellation, original-token recovery and all-dependency join. |
| D4 UI/acceptance | Parent releases original Workflow DTO/API/view and frozen C3 files only after D3 review; new `tests/test_workflow_dag_frontend.py`, `tests/fixtures/frontend/workflow_dag_browser.cjs`; documentation index/register | Schema-aware fan/join presentation with current generations, opaque refs, capability gates and real HTTP/Chrome acceptance. |

## D1: Pure schema 2 contract and deterministic topology

**Interfaces consumed:** `WorkContract`, `CatalogRef`, `WorkflowValidationError`, `canonical_json`, `_object/_id/_integer/_contract`, original schema 1 parser, and required producer output checks. No repository, clock, network, filesystem or policy resolver.

**Interfaces produced in `fleet_core/workflow/dag.py`:**

```python
@dataclass(frozen=True, slots=True)
class DagBudget:
    max_tokens: int
    max_model_requests: int

@dataclass(frozen=True, slots=True)
class ReadOnlyIsolation:
    mode: Literal["read_only"] = "read_only"

@dataclass(frozen=True, slots=True)
class IsolatedWriterIsolation:
    workspace_ref: CatalogRef
    mode: Literal["isolated_writer"] = "isolated_writer"

@dataclass(frozen=True, slots=True)
class SerialWriterIsolation:
    writer_ref: CatalogRef
    mode: Literal["serial_writer"] = "serial_writer"

DagIsolation = ReadOnlyIsolation | IsolatedWriterIsolation | SerialWriterIsolation

@dataclass(frozen=True, slots=True)
class DagStepDefinition:
    step_key: str
    kind: str
    requires: tuple[str, ...]
    contract: WorkContract
    isolation: DagIsolation

@dataclass(frozen=True, slots=True)
class WorkflowDagDefinition:
    template_id: str
    revision: int
    steps: tuple[DagStepDefinition, ...]
    acceptance_required: bool
    max_parallel: int
    failure_policy: Literal["fail_fast"]
    budget: DagBudget
    snapshot: bytes
    schema_version: Literal[2] = 2

def parse_dag_definition(raw_json: bytes) -> WorkflowDagDefinition: ...
def topological_order(steps: tuple[DagStepDefinition, ...]) -> tuple[str, ...]: ...
def dag_ancestors(definition: WorkflowDagDefinition, step_key: str) -> tuple[str, ...]: ...
def dag_descendants(definition: WorkflowDagDefinition, step_key: str) -> tuple[str, ...]: ...
```

`parse_definition` returns `WorkflowDefinition | WorkflowDagDefinition`; it dispatches only on exact integer schema 2. Its existing schema 1 function body is preserved. `_contract` already independently supports WorkContract schema 1/2; workflow schema does not silently change child contract schema.

Expanded example, with budgets showing global ceilings rather than a parallel multiplier:

```json
{
  "schema_version": 2, "template_id": "review-fan", "revision": 1,
  "acceptance_required": true, "max_parallel": 2, "failure_policy": "fail_fast",
  "budget": {"max_tokens": 4000, "max_model_requests": 8},
  "steps": [{
    "step_key": "code", "kind": "coding_task", "requires": [],
    "isolation": {"mode": "isolated_writer", "workspace_ref": {"id": "registered-code-worktree", "revision": 1}},
    "contract": {
      "schema_version": 1, "objective": "Implement the fixed source",
      "input_refs": [], "output_specs": [{"output_key":"source","kind":"artifact","required":true,"max_bytes":1024}],
      "capability_requirements": [{"id":"coding.develop","revisions":[1]}],
      "policy_ref": {"id":"workspace-safe","revision":1}, "validator_refs": [],
      "budget": {"max_tokens":1000,"max_model_requests":2,"max_active_seconds":30,"max_wait_seconds":60},
      "retry_class":"manual_only", "context_refs": []
    }
  }]
}
```

- [x] **D1.1 Capture old bytes and write failing graph tests.** Build old fixtures using `tests/test_workflow_contract.py::definition/encode`. Pin single-step snapshot digest `eb24703b5796305badd6d5c57457da052b64566fd8703a33b1491b4633487e8c` and 8-step ancestor-input digest `501d94210b3f4aa33663cfa4c65ba56ff1a10ea57a86217a81a59baf0b460c60`. Assert old bool/float versions still fail `unsupported_workflow_schema`. Add diamond, multi-root/join, disconnected mandatory node, declaration permutations, cycle/missing/self/duplicate, 32/33, 8/9 edges, parallel 1/4/0/5/bool, unknown fields, strict nested refs and budget ceiling tests before implementing v2.

```python
def test_diamond_is_order_independent():
    first = parse_definition(encode(diamond()))
    data = diamond()
    data["steps"].reverse()
    data["steps"][0]["requires"].reverse()
    second = parse_definition(encode(data))
    assert first.snapshot == second.snapshot
    assert tuple(step.step_key for step in first.steps) == ("code", "review-a", "review-b", "join")
    assert dag_descendants(first, "code") == ("review-a", "review-b", "join")
```

- [x] **D1.2 Run RED.** `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_workflow_dag.py -q -p no:cacheprovider --tb=short`. Expected missing DAG import or `unsupported_workflow_schema`, never an unrelated fixture syntax failure.
- [x] **D1.3 Implement bounded parser.** Parse exact root/step/isolation fields, use existing contract parser, validate map/cardinality/edges, deterministic heap-based Kahn order, then check ancestor outputs, total budget and incomparable isolated writer IDs. Store only frozen typed values and canonical expanded bytes; no live contract reference survives parsing.

```python
decoded = decode_snapshot(raw_json)
if type(decoded.get("schema_version")) is int and decoded["schema_version"] == 2:
    from .dag import parse_dag_definition
    return parse_dag_definition(raw_json)
# Existing schema 1 validation and canonical construction continue unchanged.
```

- [x] **D1.4 Run GREEN and compatibility suite.** `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_workflow_dag.py tests/test_workflow_contract.py tests/test_workflow_identity.py tests/test_workflow_state.py tests/test_workflow_repository.py tests/test_workflow_input_resolver.py tests/test_workflow_protocol_boundary.py tests/test_collaboration_workbench.py -q -p no:cacheprovider --tb=short`. The existing projection coverage lives in the state/repository suites. Add original contract resolver tests and prove old Hub repository rejects v2 exact type before write. The projection/repository fixtures remain schema 1.
- [x] **D1.5 Review and freeze.** Run Ruff on the three D1 Python paths, `ast.parse(..., feature_version=(3,10))`, UTF-8/no-BOM, relative link checks and `git diff --check`. Parent independently reviews the bounded graph and digest compatibility before checkpoint; do not stage/commit in this worker.

## D2: Versioned persistence, root reservation and generation edges

**Consumes:** D1 `WorkflowDagDefinition`, `DagStepDefinition`, `dag_ancestors/dag_descendants`, exact isolation union, original WorkflowRecord/CoordinatorClaim/ExecutionBinding and scoped artifact authorizer.

**Produces:** Schema 2 methods on the original `WorkflowRepository`, using parent-assigned same-transaction helpers with these explicit seams; methods use the original Workflow database transaction and return original record/receipt types plus a new immutable admission receipt:

```python
@dataclass(frozen=True, slots=True)
class DagAdmission:
    step_key: str
    generation: int
    workflow_revision: int
    dispatch_token: str

def create_dag(owner_id: str, workspace_id: str, workflow_id: str, *,
               client_token: str, definition: WorkflowDagDefinition, now: float) -> WorkflowRecord: ...
def admit_ready(claim: CoordinatorClaim, *, expected_revision: int,
                step_key: str, expected_generation: int, now: float) -> DagAdmission: ...
def regenerate_dag(owner_id: str, workflow_id: str, *, step_key: str,
                   expected_revision: int, expected_generation: int,
                   client_token: str, now: float) -> WorkflowControlReceipt: ...
```

Parent establishes the new file map before implementation; C2 delivery-owned files are not touched during D1. `create_dag` is a separate entry point so existing `create_or_get` cannot accidentally accept the new type. Admission receives only trusted registered target/input results, which are reread under the original writer transaction; DTOs and raw graph dicts never directly mutate rows.

- [x] **D2a.1 Write migration RED.** Build schema 1 platform fixtures with current and historical outputs/operations, verify exact row snapshots. Add partial marker/table mismatch/future-reader tests and restore the whole DB/artifact prebackup after injected migration failure. Schema 2 admission still fails before explicit migration and has no create/dispatch API.
- [x] **D2a.2 Implement explicit version migration.** Introduce independently inspected `workflow_dag_schema_meta` plus empty generation-edge/root-reservation/writer-lease tables. Extend `workflow_steps.position` to 0–31 through a verified replacement-table migration retaining PK/FK/CHECK/index semantics. Advance the original workflow marker so an old reader fails before DDL or reading unsupported rows. **This migration is not DAG persistence/admission.**

Required keys, scope and uniqueness:

```text
dag_edges(owner_id,workspace_id,workflow_id,consumer_step,consumer_generation,
          producer_step,producer_generation,definition_digest)
dag_root_reservations(owner_id,workspace_id,workflow_id,max_tokens,max_requests,
                      charged_tokens,charged_requests,settlement)
dag_writer_leases(owner_id,workspace_id,writer_ref_id,writer_ref_revision,
                 workflow_id,step_key,generation,dispatch_token,state)
UNIQUE per generation edge; UNIQUE one root reservation per workflow;
UNIQUE live writer lease per owner/workspace/registered writer identity.
```

The writer lease references original command identity and is not released merely because a coordinator worker claim expires. Unknown/cancelling execution holds capacity/budget/writer ownership until original authoritative completion/stop proof. Isolated workspace registrations are reread and prove separate physical worktrees/sandboxes; declarations alone are insufficient.

- [ ] **D2.3 Write atomic admission RED.** Two concurrent transactions on two roots with `max_parallel=1` must produce one dispatch intent. Two different workflows contending for the same serial writer produce one lease. Root budget is reserved once; every admitted child subreservation fits frozen ceiling including previous generations and unresolved usage. Inject failure between reservation, edge pinning and original dispatch outbox insert; all rows roll back.
- [ ] **D2.4 Implement admission/CAS.** Under `BEGIN IMMEDIATE`, reread original claim/revision/generation, authoritative predecessor current generations and successful published outputs/evidence, live execution count, root/subbudget and writer reference registration. Persist exact producer generation/digests, inputs, target, reservation and existing original command/outbox in the same store transaction. No POST occurs inside this transaction.
- [ ] **D2.5 Write regeneration RED.** In a diamond, regenerating `review-a` creates generations only for `review-a` and `join`, preserves `review-b`, marks old descendants historical and invalidates delivery/acceptance digest. Stale `review-a` completion cannot release new join; CAS/token replay cannot duplicate generation history. Test same logical token conflicting body and unknown writer occupancy.
- [ ] **D2.6 Verify durable restore and limits.** New schema 2 data, schema 1 rows and receipts coexist across restart/backup/restore; all LIMIT 8 current-step callers are schema-aware before new admission opens. Run `tests/test_workflow_dag_repository.py`, `tests/test_workflow_dag_migration.py`, original repository/control/budget/migration/backup/retention tests. Parent reviews schema fingerprints, EXPLAIN indexes and rollback evidence before checkpoint.

## D3: Ready set, bounded dispatch, fail-fast and recovery

**Consumes:** D1 topology/frozen contracts; D2 `DagAdmission` and generation-pinned atomic admission; original dispatch executor `start/lookup/cancel`, publication/evidence, authorization, deadlines and control receipts.

**Produces:** Schema-aware immutable metadata projection and coordinator result:

```python
@dataclass(frozen=True, slots=True)
class WorkflowDagProjection:
    execution_state: str
    validation_state: str
    reason_code: str | None
    ready_steps: tuple[str, ...]
    active_steps: tuple[str, ...]
    cancel_steps: tuple[str, ...]
    required_outputs_ready: bool
    step_validations: tuple[tuple[str, str], ...]
```

`ready_steps` is a proposal. D2 writer admission rechecks every fact. Each predecessor must be succeeded, have required outputs published and exact current validation passed/not_requested; every mandatory branch/sink participates in final delivery. Unknown never means failed, cancelled or successful.

- [ ] **D3.1 Write diamond/join RED.** Start code once, then independently admit both reviews up to frozen parallel ceiling. Finish branches in both orders and concurrently; join starts once only after both exact generations publish evidence. Inject crashes before join intent, after intent, after original command creation and after publication commit; recovery uses the same dispatch token and original lookup.
- [x] **D3.2 Implement pure ready-set projection (D3a only).** Align state records by `step_key`, verify exact definition digest/current generations and bounded evidence, and enumerate deterministic candidate/active sets. Pause suppresses new admission while existing work is inspected. Completed roots waiting evidence block dependents but unrelated ready branches may proceed unless fail-fast applies. This is an independently tested pure helper, not installed admission/coordinator behavior; see the D3a scope and evidence below.
- [ ] **D3.3 Implement coordinator bounded loop.** Inspect all active branches with per-tick action limit, then admit deterministic ready proposals one at a time with refreshed revision after each CAS. `max_parallel` counts sending/bound/running/waiting/paused/cancelling/unknown original dispatch occupancy. Process retries/reconciliation using original generations, not a new worker token.
- [ ] **D3.4 Write fail-fast races RED.** One branch fails while another succeeds or is being cancelled: stop undispatched nodes, request cancellation for cancellable active branches, preserve actual completion, and retain unknown branch as unresolved. Lost stop response is looked up; cancellation request is never completion proof. Also test expired per-step deadlines and budget usage incomplete/unknown across restart.
- [ ] **D3.5 Integrate all-dependency join and regeneration.** Exact pinned inputs use original artifact resolver and scoped generation edges; serial-writer/read-only modes are checked against trusted executable registry. A retry invalidates only descendants, while parent fail-fast state is recomputed from current generations. Old evidence cannot satisfy new acceptance.
- [ ] **D3.6 Verify real execution.** Run two deterministic existing worker processes under original Task/Run leases, publish immutable artifacts and join report, then restart coordinator mid-run. Count original command/outbox rows and ensure no extra start. Run DAG coordinator/e2e plus original Workflow dispatch/control/test/native/coding delivery suites. No fan UI gate before all concurrency/crash/unknown tests pass.

## D4: Schema-aware fan/join UI and release acceptance

**Consumes:** D3 projection with typed schema discriminator, canonical dependency edges, current generation refs and capability/operation recovery DTOs. Existing Workflow APIs remain the authority; browser cannot invent graph execution or path isolation.

**Produces:** Strict schema 2 DTO parse, read-only graph layout, per-step evidence/controls and manual acceptance, integrated behind default-off capability UI gate.

- [ ] **D4.1 Write DTO/permission RED.** Accept an exact schema 2 32-node graph, reject 33/malformed edge/version/boolean budget, mismatched generation and unknown fields. Schema 1 C3 snapshots still render unchanged. A role without control/accept capability has no corresponding buttons and backend refuses matching writes.
- [ ] **D4.2 Implement view after UI-kit preflight.** Use deterministic graph layers from verified edges, explicit join predecessor statuses and current generation labels. Keep steps accessible in linear DOM order on mobile; native literal DOM prevents metadata XSS. Display unknown, waiting evidence, fail-fast stop request and confirmed cancelled as separate facts.
- [ ] **D4.3 Write GET recovery/identity RED.** Drop accepted create/control response, reload exact URL and resume cached route: only original-token GET; null lookup permits explicit same-token retry. Switch accounts with an in-flight graph detail/receipt and prove old graph inputs/outputs/recovery journal disappear. No local projection clears unknown.
- [ ] **D4.4 Run production Chrome 1440/390 and real HTTP.** Direct URL/refresh/history, keyboard graph/step selection, no overflow, fixed artifacts remain reviewable after current worktree changes, binary/truncated unavailable evidence stays read-only. Confirm join revision/acceptance digest is original authority, not UI computed approval.
- [ ] **D4.5 Release gate and docs review.** Parent updates the subsystem index and delivery register with actual commits, test logs and exact boundary; verify all installed optional markers and same-store schema 1 unresolved work before any gate change. Produce rollback/restore evidence and default-off config tests. Open fan UI only after D2/D3 real race/recovery evidence, with no production deployment implied by local success.

## Review matrix and evidence register

| Requirement | D1 contract evidence | D2/D3 authority evidence | D4 presentation evidence |
|---|---|---|---|
| Static graph bounds/order | Diamond/roots/singleton/permutation/32–33/8–9/cycle tests | Indexed bounded edge/current-step read | 32-node DTO/mobile layout |
| Byte-stable schema 1 | Exact snapshots/digests and version failure semantics | Mixed-store restart/restore/legacy receipts | Frozen C3 suite |
| Fixed inputs/generations | Ancestor required output/type checks | Atomic edge/producer pinning; stale result and retry invalidation | Current inputs and history visible |
| Budget/concurrency | Root and child safe ceilings | Two writers, root reserve, unknown usage/occupied slot | Original facts; no inferred quota |
| Isolation | Exact CatalogRef union; incomparable workspace conflict | Registered worktree proof, serial writer lease fenced by command | Opaque references only |
| Fail-fast/unknown | Fixed policy, no conditional edges | Failure/stop/completion races; no unknown release | Distinct unresolved and stop labels |
| Lost response/restart | Pure deterministic bytes | Original journal/dispatch lookup; join crash matrix | GET-only recovery, identity cleanup |

D1 status is updated only after fresh commands below complete. D2/D3/D4 are assigned future slices, not completed behavior. The parent owns inbound links from the subsystem specification and delivery register; this plan already links both authority sources and will not edit their shared files during D1.


### D1 worker verification (2026-12-02)

- Initial RED: `tests/test_workflow_dag.py` failed collection with the intended missing `fleet_core.workflow.dag` module, 1 error in 0.08s. Evidence: `/tmp/agent-fleet-d1-red.log`.
- Final pure contract GREEN: 60 passed in 0.18s, including original repository rejection before database open. Evidence: `/tmp/agent-fleet-d1-green-final.log`.
- Fresh joint compatibility command in D1.4: 305 passed, 30 subtests passed in 11.75s. Evidence: `/tmp/agent-fleet-d1-compatibility.log`. This includes the final parser/import changes and all newly added tests.
- Ruff reports all checks passed on the three owned Python files. Python 3.10 AST parsing, strict UTF-8/no-BOM, all three relative documentation links and `git diff --check` pass.
- AST comparison against the pre-D1 `HEAD` proves the schema 1 validation and canonical construction after its root parse are unchanged. Both pinned schema 1 fixture digests pass the tests.
- Worker freeze covers exactly this plan, `fleet_core/workflow/contract.py`, `fleet_core/workflow/dag.py` and `tests/test_workflow_dag.py`; digest manifest: `/tmp/agent-fleet-d1-SHA256SUMS`. Parent independent review and checkpoint remain pending. D2–D4 checkboxes remain uncompleted.
- Next authorized activity is read-only D2 assessment of original schema/repository/projection/control/contract types/records/budget/coordinator. The parent confirms its minimum shared file map and explicit migration design before Hub writes; root composition/config files are reserved to the parent.

### D2a explicit migration checkpoint / 2026-12-02

- Implemented only the explicit backed-up schema migration and strict optional-schema inspector. Admission remains schema 1 only; no DAG create, edge pin, budget reserve, projection, or dispatch API is installed.
- The migration rejects unknown step triggers/indexes and unrecognized source schemas before either backup or DDL. It preserves every original declared value and physical `rowid` through a bidirectional `EXCEPT` comparison, inbox extension column, indexes, artifact bytes, operation/evidence/artifact rows and foreign keys. Both pre- and post-migration original `PlatformBackupService` backup/restore paths were exercised.
- Migration's narrow reader marker is 17. A simulated reader 16 rejects before initialization DDL. All optional objects and SQL fingerprints are inspected with admission off; partial/future/altered schema and missing objects refuse reads/backups.
- Worker specialized fresh: 38 passed in 1.42s (`/tmp/agent-fleet-d2a-green-final.log`). Worker broad fresh: 452 passed, 30 subtests passed in 19.73s (`/tmp/agent-fleet-d2a-integration-final.log`). Root independent broad fresh: 334 passed in 15.62s (`/tmp/agent-fleet-d2a-root-fresh.log`), covering DAG migration/schema, v1 DAG/parser/repository/control/retention, inbox migration, original/encrypted backup and health optional-reader compatibility.
- Root recomputed all six entries in `/tmp/agent-fleet-d2a-SHA256SUMS`. CI Ruff `E9,F63,F7,F82,F401`, Python 3.10 AST, UTF-8/no-BOM and `git diff --check` pass. Checkpoint commit is recorded in the workbench delivery register.
- Next D2 work must account for schema-2 awareness at the original `create`, `_snapshots`, projection, current-step/control limit, resolver, budget, retention and backup seams. Until those are version-aware as a unit, do not accept schema 2 into the existing coordinator.

### D3a pure projection and generation resolver / 2026-12-02

The parent authorized this narrow slice before durable DAG creation or dispatch. Its owned paths are `fleet_core/workflow/dag_resolver.py`, `hub/domain/workflow_dag_projection.py`, their two matching test modules and this plan. No installed repository, coordinator, database schema, v1 parser/resolver, shared UI, bootstrap or admission gate changes belong to D3a.

The immutable interfaces are:

```python
DagCurrentStep(step_key: str, generation: int, state: str)
DagCurrentOutput(step_key: str, generation: int, output_key: str,
                 state: str, reference: ArtifactReference | CodeRevisionReference)
DagProducerPin(ref_key: str, step_key: str, generation: int, output_key: str,
               reference: ArtifactReference | CodeRevisionReference)
DagResolvedContract(resolved: ResolvedContract, producer_pins: tuple[DagProducerPin, ...])

def resolve_dag_contract(definition: WorkflowDagDefinition,
    authorized_inputs: AuthorizedInputs, *, current_steps: tuple[DagCurrentStep, ...],
    current_outputs: tuple[DagCurrentOutput, ...],
    contract_override: WorkContract | None = None) -> DagResolvedContract: ...

def project_dag_workflow(definition: WorkflowDagDefinition,
    snapshot: WorkflowSnapshot) -> WorkflowDagProjection: ...
```

- The definition is reparsed from its canonical bytes and compared with exact nested scalar types. A manually forged frozen dataclass cannot use Python's `True == 1` equality to bypass integer/revision/budget checks. Current rows are exact, unique, bounded and matched by key; declaration/DAO row order has no scheduling authority.
- The resolver validates **all** supplied output rows against their producer's supplied current generation and state, not a self-declared `is_current` flag. Same-producer distinct output keys are supported. Duplicate output keys, conflicting artifact IDs/bytes, malformed types/hashes/sizes, unknown producers and stale generations reject the whole resolution. Used outputs must be required outputs of ancestors, published by succeeded current producers, and exactly match original scoped `InputBinding` references. Multiple input slots may deliberately consume the same exact output, with distinct `ref_key` pins.
- `DagCurrentStep` and `DagCurrentOutput` are read facts, not capabilities. The original DAO must supply them in one consistent reader snapshot and the same-store writer must recheck pins before admission. The resolver does not assert required validation, output publication completeness, node receipt readiness, policy, isolation or executable authority. It preserves the original resolved schema 1 envelope and returns producer pins separately for that writer transaction; original `resolve_contract` remains v1-only.
- `WorkflowDagProjection` adds `all_steps_succeeded`, `delivery_digest=None`, `delivery_state="unavailable"` and `delivery_required_facts=("current_output_references", "current_evidence_headers", "stored_acceptance_digest")` to the D3 fields above. `WorkflowSnapshot` has only output keys and compact validator evidence; it cannot produce the original delivery identity, full evidence report/content digest or stale-acceptance decision. No unused full delivery-facts DTO is introduced. Execution can remain `succeeded` while validation is `pending`/`failed` or outputs are incomplete; missing digest facts do not change it to `in_progress`.
- Required predecessors release only after current success, all declared required output keys and current-subject exact-validator-revision evidence pass. Cached workflow/step verdicts are ignored. Every explicit node/sink is mandatory. Unknown and unconfirmed cancellation retain occupancy and suppress new proposals. Fail-fast exposes stop **requests**, never stop proof; success already observed is preserved. Pause/drain/frozen suppress new proposals and keep active facts visible.
- `ready_steps` contains all deterministic graph-ready proposals, bounded by 32, **not** the number of available execution slots. The original writer still enforces `max_parallel`, root/subbudget and writer isolation atomically. This avoids implying that a pure snapshot or a truncated ready list grants admission.

Verification evidence (worker freeze; parent independent review remains required):

- Intended RED: the two new test modules failed collection only because `workflow_dag_projection` and `dag_resolver` did not exist, 2 errors in 0.11s (`/tmp/agent-fleet-d3a-red.log`).
- Final fresh pure suite: **110 passed in 0.44s** (`/tmp/agent-fleet-d3a-green-final.log`). Tests cover diamond/join completion orders, all explicit roots/sinks, row permutations, exact typed generation/source pins, multiple producer outputs and duplicate conflicts, forged frozen values, canonical/input-only contract overrides, output/evidence bounds, unknown/stop occupancy, pause/drain/frozen, fail-fast request semantics and unavailable delivery facts.
- Final fresh original D1.4 compatibility matrix plus both D3a suites: **415 passed, 30 subtests passed in 12.82s** (`/tmp/agent-fleet-d3a-compatibility-final.log`). Both pinned schema 1 definition digests and original resolved envelope round trips remain covered.
- CI Ruff `E9,F63,F7,F82,F401`, Python 3.10 AST parse, strict UTF-8/no-BOM, relative plan links and `git diff --check` pass. Five owned-file freeze digests are in `/tmp/agent-fleet-d3a-SHA256SUMS`; workers did not stage or commit.

D3.1 and D3.3–D3.6 remain incomplete: no real parallel execution, provider call, durable DAG creation, generation pin persistence, delivery acceptance or UI is enabled by these modules.

### D2b–D3 integration assessment and proposed minimum file map

The following is read-only assessment, not a claim that persistence/admission is implemented. The parent must authorize shared seams and sequence the complete schema-aware path before accepting schema 2 into the scheduler.

| Next slice | Original authority and minimum seam | Required invariant / evidence |
|---|---|---|
| D2b durable create and routing guard | New `hub/infrastructure/workflow_dag_repository.py` helper called only by the original `WorkflowRepository`; schema-aware `_snapshots`, `current_steps`, `claim_due`, fair owner queue and retention/backup validation | Keep `create_or_get` v1-only; new `create_dag` uses exact parsed v2, original token receipts and current/history rows in the same DB. Old coordinator claims must never pick a v2 row. Crash/replay, mixed-store and 9–32-node restart/backup tests precede enablement. |
| D2c trusted isolation registry | Original executable/composition registration plus same-store registry/schema helper, original full-platform backup and an explicit additive migration | Platform workspace `root_path`/catalog hash/native whitelist is not CatalogRef revision or proof of distinct physical worktrees. Registered local worktree resolution must bind exact revisions and trusted backend; remote proof must be authenticated. A graph DTO/path or session-specific supervisor filesystem observation cannot grant DAG global writer authority. D2a's schema SQL is exact: new registry tables need their own inspected migration. |
| D2d atomic admission and pins | DAG helper inside original `WorkflowRepository` transaction; original artifact input resolver, `ArtifactInputRepository.prepare`, `CapabilityRepository.admit`, `WorkflowBudgetRepository`, dispatch/outbox | Replace positional predecessor checks with graph ancestry/current generations. Recheck D3a projection and typed pins, trusted isolation, original capability/target selection, node input receipts, root/subreservations and occupancy under one `BEGIN IMMEDIATE`. Persist original deterministic dispatch token/outbox with edges/reservations or roll back all. No cross-store atomicity or publication-before-real-receipt claim. |
| D2e descendant regeneration/control | Original `WorkflowControlRepository` operation receipts/current-history CAS; original cancellation/reconciliation and stop paths | Implemented as a separately gated schema-2 control/history slice. Regenerates only selected node plus `dag_descendants`, preserves siblings and historical rows, clears inherited execution facts, and preserves receipt replay/conflict semantics. It does not provide dispatch, admission, provider execution, usage settlement, or writer-lease acquisition. |
| D3b original projection/inbox/coordinator integration | Schema dispatcher in original coordinator/`_project`; D3a helper; original inbox metadata projection; operator detail/delivery/readers | A second coordinator is forbidden. Inspect all live branches with bounded actions; refresh CAS after each admission. Original inbox hook executes in the same state-change transaction and currently assumes at most eight linear nodes, so it must become schema-aware **before** DAG admission can commit. Detail/acceptance/read bounds must also cover v2 before it is visible. |

### D2b detailed design: durable creation and safe read-only routing

**Status: D2b implemented and root-reviewed on `codex/agent-workbench-prompt-queue`; independent verification is recorded below. Creation and migration remain default-off.** Scope ends at a persistently readable, replayable, non-executable DAG record. It must not write readiness, reservations, graph dispatches, edges, workspace leases, acceptance or outbox commands. No coordinator is added. D2c/D2d/D2e/D3b remain separate reviewed releases. D2b's governing invariant is that after any successful create commit, every enabled reader can either return the complete typed v2 snapshot or an explicit bounded unavailable/error; no v1 projection, current-step API, claim, receipt reader, backup or retention path may silently truncate or reinterpret it.

#### Discriminator and compatibility migration

Do not infer schema repeatedly from JSON in scheduler indexes. Add a distinct namespace `workflow_routing_*` so D2a's exact `workflow_dag_*` object inspector does not interpret the new routing tables/indexes as unknown D2a SQL. Keep every frozen D2a DDL/index/rebuild string unchanged. Extend the D2a inspector only with one call to a complete next-reader routing inspector; if that inspector is missing, partial, future, corrupt or has unexpected SQL it rejects the database. D2a still owns its existing marker/schema checks.

The explicit backed-up routing migration adds `workflow_runs.workflow_definition_version INTEGER NOT NULL DEFAULT 1 CHECK(typeof(workflow_definition_version)='integer' AND workflow_definition_version IN (1,2))`, plus `workflow_routing_schema_meta(singleton=1,schema_version=1,minimum_reader_version=18)`. Migration pages all extant runs in bounded rowid/keyset order, verifies each definition snapshot parses exactly and agrees with its digest/schema before labeling it 1, then extends the original marker to reader **18** only in the same committed migration. Preserve existing run IDs, tokens, request hashes, all workflow/step rows and inbox history byte-for-byte. Preflight inspection refuses partial marker/table/index state and requires the existing full PlatformBackupService database+artifact backup under the D2a writer/artifact barrier. Migration failure rolls back, restores exact foreign key state and leaves the old supported reader/schema intact.

Installed schema-1-only indexes are `workflow_routing_v1_due(owner_id,next_poll_at,workflow_id)` and `workflow_routing_v1_available(owner_id,max(next_poll_at,coalesce(lease_expires_at,0)),workflow_id)`. Both use exactly `workflow_definition_version=1 AND` the original `SCHEDULABLE` predicate, including reconciliation-requested unknown rows. The matching routed queries explicitly use their inspected index via `INDEXED BY`; this keeps selection bounded instead of relying on SQLite choosing the partial index. Verify `EXPLAIN QUERY PLAN` selects them for common-owner and fair-owner paths with many earlier-due v2 rows. The original `workflow_coordinator_owners.ready_at` must represent the next **schema-1-eligible** due record for the existing coordinator until D3b installs a schema dispatcher. Existing pre-migration rows are all verified v1, so migration preserves original queue bytes; refresh thereafter applies the v1-only predicate after each queue-affecting mutation. For owner fairness, claims must never pick a v2 run while still progressing v1 runs owned by that same owner. A per-row correlated `NOT EXISTS(schema2)` predicate without an order-supporting partial index is insufficient evidence of bounded scanning.

Reader compatibility needs one narrow, explicit successor seam: D2a's frozen inspector currently accepts only Workflow reader marker `17`. Add a workflow-routing inspector **after** that exact check, so marker `18` is accepted only when its complete `workflow_routing_schema_meta`, exact `workflow_definition_version` declaration, all expected index declarations validate. Runtime schema inspection does not scan all history. The independent offline `validate_snapshot` additionally checks every schema-1/2 row closure in bounded keyset batches. Marker 18 with missing/partial/unknown `workflow_routing_*` objects is rejected. Reader 17 rejects a successfully migrated database before any DDL/read, preserving the old-reader fence. Do not change D2a's `workflow_dag_schema.DDL`, `INDEXES`, source rebuild or declared SQL fingerprints; the follow-on routing objects have disjoint names and independently frozen fingerprints.

#### Same-slice file ownership and API surface

All mandatory files must land in this one slice before any schema-2 create write exists:

| File | Implemented change | Why it is in the same atomic delivery |
|---|---|---|
| `hub/infrastructure/workflow_routing_schema.py` (new) | Exact inspector, additive reader-18 migration, routing discriminator/index declarations, default-off strict migration entry point and restore/rollback hooks | A persisted row needs durable exact schema identity, an old-reader fence and indexed v1 exclusion before it can enter any common table/query. It uses the full platform backup pair and never touches frozen D2a SQL. |
| `hub/infrastructure/workflow_dag_repository.py` (new) | Original-repository-owned transaction `create_dag`, validated detail/current/history snapshot builder, immutable create receipt parser, token lookup, aggregate bounds | Keep schema-specific insert/read code apart while receiving the original connection, event, queue and record authority. It may not open an alternate database/coordinator. |
| `hub/infrastructure/workflow_repository.py` | Thin public wrappers, row schema guard, v1-only claim/query routing, common snapshot dispatcher, v1 method guards, queue refresh and `_event` seam | Existing `create_or_get`, `claim_due/fair`, `snapshots`, `current_steps`, dispatch/reconciliation and public history readers must share the discriminator. No old coordinator can claim a v2 row. |
| `hub/infrastructure/workflow_inbox.py` | `_metadata` and same-transaction event hook schema-2 branch which records truthful partial/unavailable source state and **never creates/resolves v1 delivery or failure notices for D2b v2** | `_event` is called inside all original business transactions. If `_metadata` continues to impose eight linear rows, a state-changing v2 write can commit its event before/while inbox projection throws. |
| `hub/infrastructure/workflow_control_repository.py`, `hub/infrastructure/workflow_operator_repository.py`, `hub/infrastructure/workflow_delivery_repository.py`, `hub/infrastructure/capability_repository.py`, `hub/infrastructure/workflow_budget.py`, `hub/infrastructure/artifact_input_repository.py`, `hub/infrastructure/workflow_input_resolver.py`, `hub/infrastructure/workflow_run_executor.py`, `hub/infrastructure/workflow_external_repository.py` | Add early schema-1 authority guards to legacy execution/control/acceptance/detail/claim/budget/native/external entry points; use bounded current-step/digest safety helpers where unavoidable | A public/helper method bypassing coordinator could otherwise consume a v2 row or turn graph position into linear ordering. Guards must be placed before v1 parse/`LIMIT 8`/input freeze/outbox writes. Avoid touching D4's navigation/API/DTO files. |
| `hub/infrastructure/platform_backup.py`, existing `platform_retention.py` / `browser_capture_gc.py`, targeted tests | Backup adds validation; retention/GC remain unchanged and tests validate discriminator equals parsed definition schema, routing FK/index closure, create/control receipts and usage/artifact reference protections | A successful create must survive restart/backup/restore and never lose its original idempotency/output/accounting evidence to legacy cleanup. Existing Workflow rows are not automatically pruned; do not add a novel DAG garbage collector in D2b. Artifact GC discovers all direct artifact-reference tables via SQLite metadata; test v2 `workflow_artifact_refs` remains included. |
| `tests/test_workflow_dag_repository.py`, `tests/test_workflow_dag_routing.py`, `tests/test_workflow_dag_inbox.py` (new) and original affected tests | RED contracts below, migration/reader rollback, mixed-owner scans/plan, inbox no-notice, every public guard, backup/restore and v1 regression | Prove the entire writer-to-reader route is safe before any committed v2 row can be written. |

Before touching code, the worker verifies branch/status/worktree and only works on the authorized feature worktree. The implementation first writes RED tests and schema migration. Schema-2 creation stays hard-rejected until those tests, legacy guard coverage, backup/read paths and all mixed 9–32 fixtures pass. No D4 navigation, service routes, wire DTO or UX is part of this slice; root owns those files.

Implemented original-authority public/internal APIs:

```python
@dataclass(frozen=True, slots=True)
class DagCreateReceipt:
    owner_id: str
    workspace_id: str
    workflow_id: str
    client_token: str
    request_digest: str
    definition_digest: str
    created_at: float

def WorkflowRepository.migrate_workflow_routing(
    *, enabled: bool = False, artifact_root: Path | None = None,
    backup_root: Path | None = None) -> bool: ...

def WorkflowRepository.create_dag(
    owner: str, workspace: str, workflow_id: str, *, client_token: str,
    definition: WorkflowDagDefinition, now: float, conversation_id: str | None = None,
    connection: sqlite3.Connection | None = None) -> WorkflowRecord: ...

def WorkflowRepository.find_dag_create(owner: str, client_token: str) -> DagCreateReceipt | None: ...

def WorkflowRepository.dag_snapshot(owner: str, workflow_id: str) -> WorkflowDagSnapshot: ...
def WorkflowRepository.dag_steps(owner: str, workflow_id: str, *, history: bool = False,
                                after: tuple[str, int] | None = None, limit: int = 32) -> WorkflowDagStepPage: ...
```

`create_dag` checks strict `schema_version=2` definition reparsing/nested types, owner/workspace/conversation authorization and original per-owner `client_token` replay. Its request digest includes workspace, conversation and canonical definition digest with the same conflict behavior as v1. Existing-token replay returns its original workflow/receipt **without** reauthorizing revoked input artifacts or opening creation. New input refs are authorized outside the DB transaction using the existing artifact authorizer, then workspace/conversation, token absence and admission mode are rechecked under the original `BEGIN IMMEDIATE` transaction. The transaction inserts original `workflow_runs` with `workflow_definition_version=2`, all topologically ordered current generation-1 steps (positions `0..31`), declared input artifact refs and one original `workflow.created` event/receipt; it calls the original queue refresh, whose routing implementation only considers schema-1 rows. The existing `_event`/inbox hook remains in that transaction. Any event, row, inbox, FK or queue failure rolls all rows back. No dispatch or root reservation is created.

**Accepted API boundary:** `create_dag(connection=...)` retains the keyword for an explicit compatibility error, but every non-`None` external connection raises `dag_external_transaction_unsupported` before any write. The repository performs mutable artifact authorization outside its own original write transaction, then rechecks authority inside that transaction. Supporting caller-owned transactions would violate that I/O ordering and is not delivered in D2b. No alternate database or event authority is introduced.

`find_dag_create(owner, token)` is read-only recovery after a lost create response; it returns the original immutable receipt and is safe after an admission gate closes or mutable input authorization is revoked. It validates the stored request digest, parsed definition digest, version discriminator and IDs. V1 create retries continue through `create_or_get`; that method and the legacy operator `create` explicitly reject v2 before DB side effects rather than ever forwarding to `create_dag`.

`dag_snapshot` uses the original SQLite read transaction (`BEGIN`) and bounded schema-dispatched reader to return the 1–32 exact current step rows sorted by canonical topological `position`, canonical graph edge declarations from immutable definition, separate generation history cursor when requested, original event sequence and admission mode. It does **not** call `project_workflow`, calculate delivery digest, or assert dispatch/readiness. `get/list/events` remain backwards-compatible repository records but preserve discriminator; application DTOs/HTTP legacy summary/detail paths refuse v2 with an explicit typed unsupported-graph error until D4 adds an additive graph discriminator. Internal v1 `current_steps` refuses v2 explicitly; it must never return first eight nodes as if complete.

The current reader validates exact definition/contract/kind/position closure before returning either current rows or any history page. History uses `(step_key,generation)` keysets and validates only its bounded page after validating the complete current graph; it does not hydrate every retry. `history=False` deliberately returns all current rows (up to 32), so `limit`/`after` only paginate historical results. The independent step model carries compact evidence/output facts only; these facts do not authorize readiness, completion, acceptance or delivery.

#### Default-off gates and inbox truth boundary

Definition creation and routing migration are independent strict `type(value) is bool` switches, both default false. Migration-off validates all installed routing declarations but does no DDL. Create-off rejects only new v2 rows while allowing same-token original receipt reads/replay. There is no D2b dispatch/UI switch because no route to dispatch is installed.

The already installed inbox cannot receive an invented successful/failed delivery for v2. In its same-transaction `record_workflow_event_in_transaction` path, branch on the durable exact version after event-sequence advancement/state-entry recording. For v2 in D2b, update truthful state-entry history within bounded graph caps if it is schema-neutral, but mark source projection as partial/unavailable using a dedicated schema-aware metadata selector; do not call linear `project_workflow_metadata`, `workflow_delivery_digest`, `_notices` fallback, or create `_DELIVERY` rows. The operator's existing inbox observer uses the existing closed protocol values `source_status='partial', warning_code='evidence_unavailable'` (or `scan_incomplete` while a bounded scan has another page), and returns no v2 occurrence or resolution. This intentionally suppresses all v2 notifications until D3b/D4 installs a complete authoritative graph projection/delivery-facts reader. It must not swallow database corruption: malformed graph/snapshot/reader markers still abort the original business transaction. Tests seed v1 notices/acceptance and v2 state-change events in one DB and assert v1 notices remain exact, v2 yields no notice/resolution, no false delivery-entry/invalidation row, and event/inbox transaction rollback is atomic on injected projection/schema failure.

#### Discriminator guards, complete reads and bounded fairness

Use the central `_schema_version(connection, owner, workflow)` which reads the durable column, reparses the exact definition and verifies both agree. The inbox alone uses `fast_v1=True`: exact routing schema plus the durable v1 discriminator routes its existing metadata reader without hydrating a definition BLOB; graph metadata still parses and verifies its full bounded definition. This preserves the established v1 no-definition-read inbox contract. Missing/invalid/unknown values fail closed. Do not scatter ad hoc `json_extract` decisions through legacy methods. Guard at earliest public boundary (before any parse, LIMIT, projection, operation receipt, command, settlement, row mutation):

- `create_or_get`, v1 `WorkflowOperatorRepository.create`, v1 `_validate_resolved`, `freeze_inputs`, `admit_step`, begin/bind/authorize/fail dispatch, `get_dispatch`/all dispatch records, `snapshots`/`_snapshots`, `refresh_projection`, observation/reconciliation/wait/defer/stop/claim release should reject/skip schema 2 as appropriate. `release_claims` only ever receives schema1 claims, but still rereads version under write fence. `get/list/events` remain schema-discriminated read APIs; historical immutable event bytes are safe, but a payload is not interpreted as v1 state.
- `claim_due(owner)` uses the schema-1 partial due index and returns only v1. `claim_fair_due` advances the original owner fairness cursor over owners with v1-eligible ready work; it skips owners whose queue has only v2, but a v2 at the front must not starve later v1 for the same owner. `_refresh_owner_queue` computes the next v1-only due. Keyset/partial-index query plans prove upper scan bounds even with 100+ earlier due v2 rows. If owner queue readiness must also serve a future v2 dispatcher, use a separately versioned namespace/queue; D2b cannot overload old claims.
- `_snapshots` first counts/validates at most 32 workflow IDs and reads each discriminator. V1 retains exact old perworkflow caps: 8 steps, 256 evidence headers, 128 output refs, and old projection. V2 reads at most 32 current steps/workflow, 32 evidence and 16 outputs/step (aggregate 1024/512; 1024 compact evidence headers), always using each `LIMIT cap+1` as an overflow sentinel before constructing Python tuples. A v1 snapshot request for v2 raises `workflow_schema_unsupported`; the dedicated `dag_snapshot` returns a separate typed value and has no old projection call. Every query uses owner/workspace identity, deterministic position/key ordering and existing transaction isolation.
- `dag_steps(history=False)` returns all current steps (max 32); history uses opaque stable `(step_key,generation)` cursor, pages no larger than 32, validates no duplicate current generation and does not load all retries. Event pages continue using existing monotonic original `workflow_events.sequence`. `WorkflowDagSnapshot` and `WorkflowDagStepPage` are new immutable core/domain types, not `WorkflowSnapshot`, so the v1 projection cannot accept them accidentally.
- `WorkflowOperatorRepository._detail` and legacy acceptance refuse v2 before calling `_snapshots`, `_detail` or computing current delivery digest. D2b has no graph detail DTO. Existing public `get`, `list`, `events` may show v2 summary plus schema version if DTO compatibility is owned by D4/root; otherwise the existing callers may only receive records through an internal discriminated method, while the HTTP detail endpoint maps unsupported graph to an explicit safe response. Never serialize v2 as eight truncated nodes. Existing create/control token receipts remain queryable and byte-stable.
- Legacy controls (`WorkflowControlRepository.control/_apply`, `_cancel`, `_cancel_unknown`, `_regenerate`, stop requests), acceptance, capability `admit`, budget `project_due/_project`, input resolver, artifact input preparation, fixed delivery publishers, workflow run executor and external agent execution guards all reject v2 before LIMIT 8, v1 `_fenced` replay, positional ancestor checks or outbox writes. D2b operation receipt rows from original create are readable; no v2 control receipt is minted yet.

#### Backup, reference retention and restore behavior

The existing full-platform backup validator verifies the routing marker/schema, every workflow's discriminator equals `parse_definition(definition_snapshot).schema_version`, exact definition/request digests and all original FKs. It pages current+historical rows in bounded `LIMIT 128` batches, including `workflow_runs.workflow_definition_version`; it confirms complete current DAG keys, positions `0..31`, canonical contract/kind agreement, positive historical generations and existing unique/FK constraints. The installed inbox state/delivery tables receive explicit FK checks to preserve entry/event closure. Since D2b creates no `workflow_dag_edges`, root reservation or writer lease, do not invent closure for those absent rows; their later D2 slices add corresponding inspectors. Backup/restore preserves the original create token/request digest/receipt and all step generations, event bytes, artifacts and inbox metadata. Restored admission remains frozen per existing platform restore behavior, while `find_dag_create`, `dag_snapshot` and historical pages remain readable.

There is no Workflow-run deletion/history GC in current PlatformRetention. D2b must prove this remains true and that `workflow_artifact_refs` continue to protect every v2 input/output/evidence artifact from artifact GC; keep existing `workflow_budget_reservations.child_request_id` protection for every linked usage-ledger row. If the backup/inbox has permanent create receipts, preserve them until their owning workflow can be safely archived in a future explicitly designed horizon. Do not piggyback on task/command/transcript retention or add DAG deletion. Mixed v1+v2 tests run original task/usage/artifact GC and prove exact Workflow rows, tokens, output refs, node/task source receipts, dispatch/original operation receipts and artifacts survive.

#### RED scenarios required before enabling any v2 create gate

1. **Routing migration:** old schema with 0/1/8-step v1 data gets discriminator 1 without changing any original row bytes, IDs, current flags, receipts/events, inbox or artifacts. Partial routing table/index/marker, unknown columns/SQL, mismatched v2 JSON discriminator, future reader 19, backup failure and injected DDL/copy/commit failure reject; schema remains readable by prior reader or is restored from exact full-pair backup. Exact minimum-reader 17 rejects after migration while current reader 18 passes. D2a frozen SQL strings and hashes remain unchanged.
2. **Safe durable create/replay:** gate off rejects new v2 before token consumption/event; gate on accepts 1, 8, 9, 16 and 32 nodes with positions `0..n-1`, full digest/idempotency and one event. Same owner/token/same body after response loss or input-revocation returns same workflow/receipt; conflicting graph/workspace/conversation under same token rejects. Separate SQLite writers racing same owner/token produce one workflow+event; injected failure after run, after nth step, before event, in inbox hook, and during queue refresh leaves no partial graph, spent token, inbox notice or queue claim.
3. **No legacy truncation or execution:** on a DB with v2 current counts 9/32 and 100 due v2 rows before a later v1 workflow, `current_steps`, v1 snapshots, projection, `get_dispatch`, freeze/admit/observation/control/acceptance/capability/budget/input/artifact/external/run readers either refuse exact schema2 or return dedicated complete typed v2 pages; none returns `LIMIT 8`, starts dispatch, reserves capability/budget, requests a node command, creates output/evidence, or changes workflow operation rows. V1 original public methods and fixed workflows still function after long v2 prefix.
4. **Fair bounded common owner scan:** seed one owner with 200 due v2 rows followed by due v1 and another owner with v1. `claim_due` returns only v1; `claim_fair_due` services each v1 fairly without selecting v2; releasing claims restores only v1 queue entries. EXPLAIN on common/fair due query uses routing partial indexes and caps candidate rows/action work independent of v2 count. Verify `ready_at` doesn't stay stuck at v2 due time or repeatedly loop an owner with only unsupported v2 work.
5. **Inbox cannot misrepresent DAG as linear:** enable installed inbox, create v1 notice fixture and v2 records with 9/32 roots, failed branch, unknown branch and completed-without-output state. For every v2 event route, event remains durable and v1 notices untouched, while v2 projection returns no fake failure/unknown/delivery occurrence and no accept/reject/stale resolution. The shared observer protocol permits only statuses `ok`, `partial`, `unavailable`, and its warning codes are closed. Reuse `status='partial', warning='evidence_unavailable'` (or add an explicitly reviewed bounded warning enum in the inbox domain) for v2; the proposed string `schema_unsupported` must not be emitted unless added to that closed enum. Bounded schema-2 metadata rejects overflow/corruption loudly; injected `_metadata` failure rolls back original state/event transaction.
6. **Recovery/read/history:** lose the create response, revoke original input artifact, close new-create gate and call `find_dag_create`; it returns the exact original token/definition receipt with no mutation or reauthorization. Mixed pages read complete 9–32 current rows across restart; each historical generation cursor is stable and capped. Events remain exact ordered originals. Legacy detail, controls and accept are explicit unsupported and leave receipts unchanged.
7. **Backup/restore/retention:** mixed 1/8/9/32 definitions with current and historical receipt-like rows round-trip through original platform full-pair backup/restore; restore is frozen and all rows remain readable. Corrupt discriminator/digest/edge/inbox FK/unsupported marker prevents backup. Normal platform, task, usage and artifact GC keeps v2 input/output/evidence artifacts and all original linked ledgers; ordinary unrelated rows still prune in bounded batches.

Only after the verification evidence and root review are accepted may the parent separately authorize D2c/D2d. D2b keeps creation and migration default-off; this slice does not authorize any v2 execution.

#### D2b implementation evidence and remaining boundary (2026-12-03)

The implementation is restricted to the repository layer. `WorkflowRecord` and `WorkflowEventPage` append a default `workflow_definition_version=1`; dedicated immutable `workflow_dag_records.py` types carry v2 snapshots and history pages. No service bootstrap, HTTP route, frontend, dispatcher, execution loop or configuration-file switch is added. Callers must opt into both the backed-up migration and the repository creation gate explicitly.

Verification records for the reviewed implementation:

- The first missing-module RED gate failed during collection; the first mixed-store query-plan test then failed because SQLite did not choose the partial index. Exact predicate matching plus the inspected `INDEXED BY` routing made the mixed scheduler scenario pass.
- Additional corruption/direct-helper RED tests produced **17 failures** before current/history definition closure, early helper guards, original request-digest validation and inbox FK validation were installed. A separate identity RED reproduced corrupt-v2-as-v1 receipt recovery and predecessor-reader regression; both are covered by the final suite.
- The three new focused suites cover strict booleans, exact migration objects, DDL/backup failure rollback, 1/8/9/16/32-node creation, original-token recovery, two separate SQLite writers racing one token, fifth-step/event/queue rollback, reader17 fencing, mixed owner fairness and query plans with 120 earlier v2 runs, current/history corruption, per-step evidence/output overflow, original gate/admission revocation replay, and the explicit external-transaction rejection.
- Inbox fixtures exercise 9/32-node failed, unknown and succeeded-without-output graphs beside an original v1 failure notice. V1 occurrence bytes remain unchanged; v2 creates neither occurrence nor resolution/delivery entry, and an injected inbox failure rolls back state, event sequence and state-entry rows together.
- Original whole-pair backup/restore preserves the 32-node graph and immutable create receipt while restoring admission frozen. Corrupt version, definition digest, request digest or inbox event FK rejects backup. Original platform retention plus browser-capture GC preserves every Workflow row/token/history and v2 input/output/evidence artifact while collecting an unrelated expired capture. `platform_retention.py` and `browser_capture_gc.py` required no implementation changes.
- The compatibility command selects the five pre-existing DAG/domain suites, three new D2b suites and sixteen original repository/inbox/control/HTTP/budget/input/retention/backup/GC/capability/native/external/fixed-delivery suites: **770 passed**. This is targeted compatibility evidence, not a claim that every test in the repository ran.
- All six new Python files pass full Ruff. Existing touched files retain exactly **31 pre-existing Ruff diagnostics**, with **zero added diagnostics**, compared with baseline `f033aa4`. All 21 Python files parse under Python 3.10 grammar; all 22 owned files are UTF-8 without BOM; local Markdown links and `git diff --check` pass.
- The D2a module is AST-identical to baseline except its approved successor inspector. Raw source for `DDL`, `INDEXES`, `_install`, `_step_declaration` and `_step_objects` is byte-identical. SHA-256 for the frozen DDL is `f5683ca9344b52916888c258e4b1fd63259abfb6e36b005bc6a9779a5a2c6b92`; for indexes it is `f708a0b819d5286bbb1349106d5d9c5b793ff1853608751eb89275192117bee1`. Existing `workflow_schema.py` DDL is AST-identical too.

Root integration review added a call-local immutable `SchemaCatalog`: one `main.sqlite_master` inventory per aggregate inspection is shared with optional inspectors, with no cache across calls or connection-property changes. The original optional namespace selectors remain equivalent to their SQLite predicates; unknown objects and exact declaration checks remain active. The unified early future-reader fence preserves `unsupported_workflow_schema` for marker 99 before optional predecessors are inspected. D2a declarations, indexes, migration body and strict step helpers, plus the base Workflow DDL, remain AST-identical to the committed predecessor.

Fresh root expanded verification after both fixes selected 89 modules: **2616 passed, 30 subtests passed in 454.63s, zero skipped/failed**, with installed Chrome. This includes original Workflow, DAG, schema, inbox, capability, engine-health, collaboration, integration identity, browser, plain/encrypted backup, retention and GC suites. Log: `/tmp/agent-fleet-d2b-root-postfix.log`; file selection is the exact `tests/…py` list at its beginning. Root also ran the post-import static/targeted checks before the checkpoint. An earlier 2614-pass/2-failure run is superseded and is not final evidence.

Execution logs and the exact owned-file SHA manifest are provided to root under `/tmp/agent-fleet-d2b-*` for independent review; they are not production runtime dependencies. The permanent evidence is the committed tests and this implementation record. Root must independently review and authorize any next slice. D2c/D2d/D3b remain separate execution releases. D2e control/history is implemented only behind the independent `dag_control_enabled=False` default gate; there is still no graph dispatch, admission, writer lease, provider execution, usage settlement, acceptance or authoritative delivery projection. Future execution changes must extend these readers and offline validators in the same release.

#### D2b post-checkpoint exact-definition repair / 2026-12-03

After checkpoint `6b2c9c0`, root reproduced a persistence-boundary defect: ordinary dataclass equality treated a forged boolean revision as integer 1, an equivalent float budget as an integer, and a string subclass as the original step key. Missing frozen slots also escaped as raw AttributeError. Six real regression cases failed before the repair. The repository now reuses D3a's exact canonical `validated_dag_definition` and returns its parsed immutable value; malformed/missing frozen fields normalize to `invalid_dag_definition` before any database write. Each regression compares the complete original database dump before/after rejection.

Fresh root compatibility command across DAG repository/routing/inbox, parser/resolver, original repository and platform backup: **261 passed in 19.78s**, no skips/failures; full Ruff and whitespace checks passed. The earlier broad 2616/30-subtest matrix remains predecessor coverage and is not represented as a run after this local repair. Execution remains unavailable/default-off.

#### D2b compact-output namespace repair / 2026-12-03

Root reproduced two failing compact-snapshot regressions while integrating the separately reviewed [D2d1 execution facts](2026-12-03-dag-execution-facts.md). SQLite's default `LIKE 'output:%'` admitted `OUTPUT:report` and trimming seven characters made it look canonical; `case_sensitive_like=1` instead hid the corrupt row. The candidate query now selects case aliases independently of that PRAGMA and rejects any selected key that is not an exact string beginning with `output:`. No output alias is interpreted as an original publication.

The two real RED cases cover both PRAGMA settings. After the fix, root's fresh nine-module command across DAG repository/routing/inbox, D2d1 facts/reader/publications/adapter, projection and resolver produced **670 passed in 11.22s**, no skips/failures. Log: `/tmp/agent-fleet-d2d1-root-integration-20261203.log`. Full Ruff passed for the two repair files and eight new D2d1 Python files. This is focused integration evidence, not a rerun of the earlier 89-module matrix. D2d1 remains a read-only bridge and is recorded in its own checkpoint.

Concrete legacy bounds and authority gaps found in the assessment:

- `WorkflowRepository._snapshots` caps current rows at eight per workflow, evidence at 256/workflow and outputs at 128/workflow; original per-step bounds remain 32 evidence/16 outputs. A 32-node read needs explicitly versioned aggregate caps (1024/512) with overflow sentinels, not unbounded scans. `freeze_inputs` uses `position < target.position`; `_validate_resolved` replays the v1 resolver; `expire_waiting`/`_start_wait` and deferred-admission projection are linear.
- The original fair owner queue and claim readers currently select every schedulable row without a schema discriminator. Merely adding `create_dag` would let an old exact-v1 coordinator claim unsupported work. Durable-create must therefore include an explicit routing guard, and default-off dispatch must retain visibility/recovery rather than silently swallowing rows.
- `WorkflowArtifactInputResolver` reads prior positional outputs without producer generation metadata. D2d must read exact ancestor generations, concrete artifact/code references and publication/evidence in one reader snapshot, then supply the D3a types for final writer recheck. `ArtifactInputRepository.prepare` currently invokes old `freeze_inputs`; its existing signed receive-command outbox and actual node receipt boundary must be preserved.
- Existing per-step budget accounting spans generations and treats unknown usage as reserved. Root reservation is once per workflow and must aggregate those same receipts; a root/subbudget helper must never create a second usage ledger or release ownership on coordinator claim expiry. Original capability admission pins trusted policy/current node/account and cannot be bypassed with graph data.
- The original detail path reuses v1 projection and eight-group budget reads; fixed coding/review/test delivery publishers assume registered fixed adapter names. Arbitrary graph execution does not make arbitrary publication safe. Explicit registered compatible adapters and original immutable report/artifact evidence are prerequisites for D3b delivery/acceptance.
- Backup already parses definitions through schema dispatch, but D2b–e must inspect root/edge/current-generation closure and v2 receipts before backup/restore, retention and operation recovery declare the mixed store valid. Migration-only D2a evidence does not prove those data invariants.

Suggested next APIs stay on the original authority: `create_dag(...)->WorkflowRecord`, an internal schema-aware snapshot/claim dispatcher, a trusted exact-revision isolation lookup, and `admit_ready(claim, expected_revision, step_key, expected_generation, resolved: DagResolvedContract, ...)->DagAdmission`. The final signature must include original trusted target/capability selection and cannot accept graph-provided target paths. New-generation `regenerate_dag` returns the existing control receipt. D2 concurrency tests must use separate SQLite connections and deterministic failure hooks around pin/reservation/outbox writes; D3 tests must cover all branch completion/stop permutations, unknown occupancy, two-contender writer leases, stale generations, lost responses and original-token restart recovery.

### Reader19 and D2d2 successor contract / 2026-12-03

D2c2 `382f1769` now provides default-off immutable isolation-observation storage and exact reader19 migration/backup closure. Compatibility repair `d7be799c` explicitly accepts fully inspected readers18/19 in original DAG create/replay/receipt and D2d1 fact reads. Root's respective matrices are **1073 passed in 43.55s** and **679 passed in 11.94s**; they overlap and are not additive. See the [isolation integration evidence](2026-12-03-dag-isolation-registry.md#98-root-integration-review--2026-12-03). No production registration caller, physical confinement backend, admission or dispatch was delivered by these checkpoints.

The [D2d2 atomic-admission design](2026-12-03-dag-atomic-admission.md) remains the later execution contract. Phase P P0 implements original-coordinator preparation through authenticated Node input receipts and freezes all-ancestor generation edges with canonical resolved/input metadata, stopping at `ready`. The coherent release selected reader20 because old readers/backups did not reject incomplete preparation history; the exact migration and command-association index are specified in the [P0 preparation plan](2026-12-03-dag-phase-p-preparation.md). P1 now validates consumed historical publication envelopes and source bundles across the original receipt and staged backup paths, per the completed [P1 plan](2026-12-03-dag-prior-code-preparation.md). Preparation claims/fair queues/fences/snapshots/releases support schema2 under the default-off preparation gate; execution callers remain v1-only. Final admission must still revalidate fixed pins and signed asynchronous input receipts in a new original writer transaction, as well as all-step/all-generation root and child budgets, dirty late-usage projection, and the identity union of original dispatches and unreleased holds. The later execution release must connect the real executor and recovery authority without weakening those fences.

Root did not select the proposal's A0 constant-diagnostic-only extension for implementation. The immediate consumed product slice is the original authenticated operator HTTP/UI read path using complete D2d1 facts and projection: all32 steps, dependencies, bounded outputs/evidence, nullable historical usage, unsupported execution/controls and null delivery identity. It grants no writer or target qualification. The subsequent executable release requires a concrete enforced target, original local-or-node capacity authority, authoritative zero-model-use evidence when applicable, and the complete dispatch/control/backup chain; a `read_only` graph label is insufficient.

#### Root-owned read-only browser integration

Backend ownership is assigned to the contract/store worker and frozen in its dedicated operator plan. Root owns `frontend/assets/api/contracts.js`, `frontend/assets/api/platform.js`, `frontend/assets/views/assistant/workflow.js`, `tests/test_frontend_workflow_dag.py`, and `tests/fixtures/frontend/workflow_dag_browser.cjs`. The existing HTTP route remains unchanged. The parser uses the already-fetched DAG version to preserve schema-1's eight-generation event bound while accepting schema-2's bounded 32-generation tuples; no frontend dependency, graph scheduler, control API or public execution flag is added.

- [x] First reproduce the real Node parser rejecting an exact schema2 fixture. Test 1/9/32-step complete graphs and mixed v1/v2 pages, unknown/future discriminators, fixed false support flags, null delivery identity, dependencies/positions/closure, output/evidence identity, nullable historical budget, overflow and unknown fields. V1 parser/DTO shape remains unchanged.
- [x] Add an explicit discriminator branch to the existing parser. Accept only `workflow_definition_version=2` with `execution_supported=false`, `operations_supported=false` and `support_reason_code=dag_dispatch_unsupported`; old responses without those fields remain exact v1. Reuse existing bounded scalar/artifact/evidence validators. Validate full graph order, ready/active key sets and one bounded all-history budget aggregate per current step. Never coerce null usage to zero.
- [x] Display graph requirements in the existing cards: position/dependencies, declared isolation mode, unsupported execution/operations, no delivery identity, and code-publication envelope labels. `ready_steps` is a dependency observation, never a running or admission claim. Hide old controls and retained mutation retries for a schema2 selection, and guard submission itself. Preserve cached pending user work without replay.
- [x] Run actual Flask/SQLite through the parser once backend is frozen. Installed Chrome at1440/390 must prove all32 cards and a 32-step dependency chain visible, no horizontal overflow, clean console, keyboard navigation, refresh/reload restoration, null/unknown budget text, no controls/acceptance/retry and zero POSTs. Use disposable fixtures and local server; no new browser download or external account.
- [x] Run existing Workflow parser, browser/deeplink, HTTP/control/integration and DAG read matrices together. Record fresh counts, paths and actual exit codes; do not add overlapping matrices. Root reviews before staging exact owned files.

#### Root integration evidence / 2026-12-03

The D2d3 operator implementation is frozen in [its API and file-map plan](2026-12-03-dag-readonly-operator.md). Root changed the predecessor's rejection-only operator assertion to require public DAG metadata while continuing to require schema-2 control, projection refresh and budget projection refusal. The backend worker's fresh focused command returned **92 passed** for `tests/test_workflow_dag_operator.py tests/test_workflow_http.py`; its additional original-reader/facts/isolation/control/MCP compatibility run returned **591 passed**. Root's current integration command across the parser, operator, original HTTP and repository suites returned **161 passed, 1 skipped**; the single skip is the Chrome test in that environmentless command, and the same fixture was run separately with installed Chrome.

The real Flask/SQLite fixture creates a 32-step chain on reader 19, records one unknown child-budget reservation and an unknown root reservation, then serves the existing assistant and Workflow endpoints to installed Chrome. At desktop and 390px viewports, Chrome verified all 32 cards, `n00` root and `n31 → n30` dependency, no horizontal overflow, explicit unsupported state, no control/acceptance/retry action, preserved unresolved sessionStorage operation token after refresh/reload, unknown and unavailable budget wording, null delivery digest wording, no workflow POST, and no page error. Fresh browser command returned **1 passed in 3.75s**; screenshot: `/tmp/agent-fleet-dag-browser-20261203/workflow-dag-mobile.png`. The transport contract parser separately verifies v1's 8-generation event bound and explicit v2's bounded 32-generation tuple; this avoids silently widening schema-1 acceptance.

The first actual backend pass exposed one intentionally stale expectation: public `list/detail/events` had been rejecting every DAG because only the v1 DTO existed. The new operator branch consumes complete D2d1 facts in the original read transaction, whitelists code publication envelope metadata without reading artifact bytes, aggregates every historical budget reservation without `SUM` overflow or null-to-zero coercion, and leaves integration/acceptance/control paths denied. The first Chrome attempt also revealed the assistant tabs must not be opened as a modal when desktop-width; the final test follows the actual tab lifecycle and passes at both widths. These are evidence and integration corrections, not claims of DAG execution.

#### Phase P source audit / 2026-12-03

Root's source audit confirms the next useful DAG execution slice is original coordinator preparation plus the original signed receive-command/receipt round trip, stopping before dispatch admission. The D2d1 facts reader does not include D2a generation edges or `input:*` artifact refs, and current backup validation checks FK/digest closure but not semantic prepared-generation closure. Therefore `ready_steps` cannot authorize receipt acceptance or execution, and no constant snapshot marker or unconsumed preparation table will be added.

The implementation must extend the actual original scheduler consumers together: `WorkflowRepository._refresh_owner_queue`, `claim_due`/`claim_fair_due`, `_fenced`, `_snapshots`/`snapshots`, and `release_claims`; `WorkflowCoordinator.tick`, `_active`, `_cost`, `_advance` and timeout/defer accounting; the `freeze_inputs` transaction seam; and `ArtifactInputRepository.prepare`, `node_input_receipts_ready`, `_authorize` and `receipt_guard`. Existing v1 partial-index pre-LIMIT fairness and exact lease/epoch/revision CAS stay intact. A DAG snapshot must use the complete bounded reader instead of the linear eight-step DTO. A per-tick preparation may write one step then stop that workflow's turn to avoid stale revision reuse.

Within the original writer transaction, Phase P must resolve and verify immutable artifacts outside the writer, then atomically freeze the resolved bytes/digest, every transitive ancestor's current generation (including ancestors whose outputs are not consumed), exact producer pins, `input:<ref_key>` artifact triples, target/deadline metadata, revision/event and deterministic signed `receive-<grant>` outbox command. A `DagResolvedContract.producer_pins` subset is insufficient to close the full ancestor graph. The original Node receiver, credential, signature, scope, generation and result verification remain authoritative; only an exact successful receive receipt authenticated by the original Node credential and command lease can move a consumer to ready. The receive grant is signed; this phase introduces no separate receipt-signature protocol. Missing/expired command leases remain unknown; there is no requeue or second receive grant pretending it never ran.

Before Phase P, the implementation plan added a bounded prepared-generation validator shared by coordinator, receive guard, and original backup/restore inspection. It accepts prepared-without-dispatch as durable but non-executable, compares complete edge and input-ref closure to the historical immutable graph/resolved map, and rejects a regenerated identical-content ancestor from replacing the pinned generation. Reader19 is occupied by D2c2 isolation; because older readers/backups did not reject incomplete prepared history and the actual receipt-association lookup needed a bound, Root selected reader20 with one additive metadata table plus inspected partial scheduler indexes and the exact CASE-guarded command-association index. The full contract and fault tests are in the [P0 preparation plan](2026-12-03-dag-phase-p-preparation.md). P1 adds transient historical code-envelope materials without another marker/table, then validates source-bundle linkage at original receipt and staged backup boundaries; see [P1 prior-code plan](2026-12-03-dag-prior-code-preparation.md). Keep capability admission, usage/root budget, `admit_step`, dispatch tokens, provider/native execution, pause/cancel operations and writer isolation denied until the later atomic admission/recovery/control release is complete. `ArtifactReceiver.open_received`'s current hard-coded `test/source/.tar` path is not generic DAG artifact consumption and must not be cited as qualification.

The required UI-kit recommendation/inspection found `AgentStepTimeline` to be a linear chronological view that assumes Tailwind classes. The existing Fleet step cards already provide the artifact/evidence lifecycle and native CSS. Root retains them and adds the missing DAG dependency semantics; no copied timeline or new asset is needed.

Root final operator/recovery verification: **268 passed in 68.98s**, no failures/skips; full command and the actual recovery RED/GREEN are in the [readonly operator plan](2026-12-03-dag-readonly-operator.md). The [Phase P preparation plan](2026-12-03-dag-phase-p-preparation.md) records P0 original-writer preparation through `ready`; Root's P0/P1 aggregate returned **929 passed, 5 skipped**. The completed [P1 prior-code plan](2026-12-03-dag-prior-code-preparation.md) covers exact consumed historical code publication/source-bundle linkage through original Node receipt and staged backup. The current worktree is pending a feature-branch checkpoint; neither slice authorizes DAG dispatch or execution.
