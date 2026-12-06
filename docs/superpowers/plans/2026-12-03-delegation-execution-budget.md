# Delegation Execution Budget Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement approved tasks one at a time. Root authorized Task A's three new files and subsequently the exact Task B fixed-deny file map below. Root owns interface approval, integration review and commits. Do not spawn, stage or commit. Future shared seams are not write authorization.

**Goal:** Prevent a delegated child from executing without a trusted implemented hard budget boundary, then settle its original reservation once from exact attempt-bound usage and termination evidence while preserving cancelled Task state and old receipts.

**Architecture:** Keep original Task leasing, Task cancellation and Task result authority. No supported production execution adapter exists in the reviewed tree: a finite reservation alone must not make a G child leaseable. A future trusted registration must resolve to a concrete reviewed adapter that controls every physical provider request, bounds total tokens before dispatch, enforces active time, and supplies original complete evidence. Execution evidence and settlement belong to the original Task DB transaction; native Q association remains outside this plan.

**Tech Stack:** Existing Python 3.10+, SQLite Task DB, original runner credentials/attempt nonces, existing provider/process boundaries and pytest. No new dependency, public delegation tool, native intent, native queue association or second Task scheduler.

## Global Constraints

- Use the existing isolated `codex/agent-workbench-prompt-queue` branch; leave protected main and unrelated work packages untouched.
- All documents and code produced or modified by the agent must use UTF-8 encoding without a BOM.
- Write only the files explicitly authorized for each task. Root separately authorized Task D's strict v2 cancellation-intent slice on `codex/tarobird-deep-development`; positive execution support and Task C settlement remain unapproved.
- A snapshot, dataclass constructor, node feature bit, adapter name, engine version, logical runtime limit or finite root allowance is not execution authority.
- Ordinary Task delivery remains compatible. Every G child without trusted current registration and a real qualifying implementation remains queued/skipped with its reservation held; no lease, subprocess, provider request or fallback adapter is created.
- Do not grant production support to a fixture, fake transport, source-only contract or a registration whose implementation is missing.
- Preserve G2a stored relationships, original token receipts and existing released/held reservations. Do not retroactively invent usage, an execution attempt or provider termination proof.
- Missing usage, interrupted streams, timeout, cancellation request, process exit, accepted receipt and closed transport are not proof of zero provider spend or remote provider termination.
- Unknown execution keeps the reservation held. Finite values cannot be inferred from estimates, model text, CLI stdout, missing usage normalized to zero or elapsed wall time alone.
- S→T is the established overlapping lock order. Parent cancellation commits T before entering the original Supervisor/control path. Never hold T while requesting S.
- A late exact-attempt evidence append may settle known spend; it never changes an already-cancelled Task back to running/succeeded/failed.
- Child budget includes its own measured execution plus descendant spend; unsettled descendants prevent final reservation release. Trace child count never decreases.
- New evidence is append-only; one operation has at most one final settlement. Replays return the original receipt and apply zero additional ledger delta.

## 1. Verified Pre-Guard Baseline and Support Scope

| Source | Verified current behavior | Required consequence |
|---|---|---|
| `tools/adapters/base.py:22-27,58-105` | CLI subprocess result contains exit code/log/timed_out/aborted. The wrapper cannot count or cap the vendor's internal provider calls or token use. | All current vendor CLI adapters are unsupported for finite G execution. A subprocess timeout does not supply the missing token/request boundary. |
| `tools/agent-runner.py:274-287,593-617` | Managed CLI launch uses original Supervisor process handling. Result serialization drops even timed_out/aborted and supplies duration only. | Do not settle delegated usage from current result bodies or duration_s. Preserve ordinary result shape unless the approved execution association exists. |
| `hub/platform/runtime/native.py:113-150,170-171` | Logical-step admission occurs before provider.complete; total-token rejection occurs after the response. | Existing RuntimeLimits is not a hard total-token cap. |
| `hub/platform/providers/openai_compatible.py:656,697-740` | Provider defaults to three retries, emits a physical-request observation per retry and sends no total input/output token cap. | Logical provider_requests undercounts physical attempts; display observations are not durable enforcement. |
| `hub/platform/providers/observation.py:60-99` | Request observation emits callbacks and normalizes missing usage. | Never use display events or normalized zero as authoritative G usage evidence. |
| `hub/infrastructure/task_repository.py:738-855` | Original BEGIN IMMEDIATE selects bounded G candidates, calls task_dispatch_allowed, rotates actual attempt and inserts original lease. | This is the only Task execution admission point. Guard unsupported G here before any lease or attempt mutation. |
| `hub/infrastructure/agent_delegation_repository.py:784-842` | Current dispatch fence rechecks authority/reservation but no real hard-budget implementation. release_unstarted requires cancelled + no lease/result/descendants and releases once. | Add execution support to the original fence after approval; preserve the precise existing never-started proof and old receipts. |
| `hub/infrastructure/task_repository.py:971-1057` | Current attempt + nonce + machine fences complete_task in T. Cancelled tasks reject late normal completion. Leases/results remain retained. | Use original attempt authority for accepted results; use a distinct evidence-only late path for retained old attempts. |
| `hub/application/task_service.py:416-442` | Parent Task cancellation commits before cancel_router enters Supervisor. | Preserve ordering for descendant fanout and retain partial control outcomes. |
| `hub/application/control_router.py:104-119,126-195` | Original cancel_attempt bridge owns control issuance; its tracking dictionaries are in memory. | Reuse the original issuer, but do not present its in-memory tracking as a durable fanout or usage ledger. |

### Executable support table

| Implementation | Three-axis G execution support | Original evidence support | Initial admission |
|---|---|---|---|
| Current BaseAdapter/vendor CLI and managed CLI wrapper | No physical-request or total-token enforcement | Exit/log/time only | Unsupported; hold and skip G child |
| Current NativeAssistantRuntime + OpenAICompatibleProvider | Logical-step admission and post-response token check | Incomplete per-attempt durable evidence | Unsupported; hold and skip G child |
| Existing Q native continuation | No finite runtime/provider envelope; current wait may be infinite | Existing native completion is not full token/request evidence | Unsupported; no G association |
| Fake provider/fixture implementation used by contract tests | Test boundary only | Deterministic synthetic evidence | Never registered as production support |

The initial trusted production implementation catalog is empty. This is an explicit safe operational state, not an invitation for a node to advertise a capability. A finite trusted root allowance permits reservation decisions; it does not qualify an execution adapter or prove actual spend.

A root without an authoritative finite allowance and its original policy/account provenance cannot reserve a child. Do not derive a root's remaining balance from a CLI estimate, absent parent usage, model arguments or RuntimeLimits. The initializer must distinguish a trusted delegation-only allowance from a full parent-execution envelope; it cannot silently treat an unmeasured ordinary parent run as a metered execution with zero spend.

## 2. File Map and Ownership

| Status | File | Responsibility |
|---|---|---|
| Authorized new | `hub/domain/delegation_execution.py` | Pure exact binding/evidence/settlement decisions; no I/O, schema, node parser, capability registry, execution permit or Task mutation. |
| Authorized new | `tests/test_delegation_execution.py` | RED/GREEN for original-attempt binding, unknown evidence, exact arithmetic, descendant holds, overrun preservation and zero-delta settlement replay. |
| Authorized new | `docs/superpowers/plans/2026-12-03-delegation-execution-budget.md` | This review contract and staged execution plan. |
| Future positive-support design only; not part of guard slice | `hub/infrastructure/delegation_execution_registry.py` | A future fixed Hub-owned mapping must resolve to a real qualifying implementation. No registry, descriptor shell, plugin name import, request callback or node self-registration is created by Task B. |
| Proposed; root approval required | `hub/infrastructure/agent_delegation_execution_schema.py` | Strict original-TaskDB execution association, append-only evidence, settlement and cancel-intent declarations; explicit version/min-reader upgrade and whole-DB backup. |
| Proposed; root approval required | `hub/infrastructure/agent_delegation_execution_repository.py` | Same-T participants for actual attempt association, trusted evidence aggregation, once-only settlement and retained-attempt append. |
| Authorized Task B; implemented pending root review | `hub/infrastructure/agent_delegation_repository.py` | Preserve original task_dispatch_allowed signature and all original authority checks; return fixed False for a linked G child after those checks because there is no qualifying Hub implementation. |
| Authorized Task B; implemented pending root review | `tests/test_agent_delegation_repository.py`, `tests/test_agent_delegation_service.py` | Adapt old executable-child assumptions to explicit legacy dispatched-data fixtures; retain original source-auth, rollback, receipts, ancestry, budget and bounded-scan coverage. No fixture bypass grants execution. |
| Authorized Task B new; implemented pending root review | `tests/test_delegation_execution_admission.py` | Original real-writer fixed-denial/queue/ledger/legacy evidence tests and a clearly labeled historical original-lease fixture. No fixture execution registration or permit. |
| Future positive-support/evidence shared seam; no current edit | `hub/infrastructure/task_repository.py` | No Task B production edit is expected: its existing call already precedes attempt/state/lease mutation. A later approved slice may add original association, complete/late-evidence settlement and bounded cancellation metadata. |
| Proposed shared seam; no current edit | `hub/application/runner_service.py` | Authenticated evidence ingress; no source/body authority; preserve ordinary results. |
| Proposed shared seam; no current edit | `hub/application/task_service.py` | Commit parent cancellation first, then bounded original child Task/control cancellation; return partial fanout metadata. |
| Proposed shared seam; no current edit | `hub/application/control_router.py` | Exact durable idempotency-key support for the existing cancel_attempt issuer if needed by fanout recovery. |
| Future test files; not created in this slice | `tests/test_delegation_execution_repository.py`, `tests/test_delegation_cancel_fanout.py` | Real SQLite writers, old-data migration, retained-attempt evidence, original complete/cancel integration and crash/replay tests. |

No new runner wire route, production adapter implementation or provider API change is authorized by this map. A real adapter requires a separate reviewed implementation slice and authoritative provider/OS acceptance evidence before its registration can become executable.

## 3. Pure Domain API for This Slice

All inputs below are internal snapshots from future original-store readers. Construction does not authenticate the caller. There is deliberately no `from_node`, JSON capability parser, `execute`, `dispatch` or `permit` method.

```python
ExecutionBinding(operation_ref, owner_id, workspace_id, parent_task_ref,
    source_attempt_ref, child_task_ref, attempt_ref, machine_id, adapter_ref,
    adapter_revision, implementation_digest)

ExecutionEvidence(binding, evidence_ref, tokens, physical_requests,
    active_milliseconds, local_state, provider_state)

ExecutionSettlement(binding, reserved, spent, released,
    evidence_ref, evidence_digest)

decide_settlement(binding, reserved, evidence, *, child_held=ZERO_USAGE,
    child_spent=ZERO_USAGE, existing=None) -> SettlementPlan
```

- Every reference is bounded; owner uses the existing principal validator. Revision and all present counters are exact safe integers: bool, float, negative, overflow and coercion reject.
- Every consumption boundary recursively revalidates the exact snapshot fields, even if a frozen dataclass constructor ran earlier. decide_settlement validates its binding, evidence/nested binding, budgets and existing receipt's complete balanced closure before comparison, arithmetic or replay. Direct SettlementPlan construction and all three delta readers validate outcome/reason/receipt recursively; evidence digest and settlement reference readers also revalidate. Missing frozen slots return a bounded DelegationError, not AttributeError or raw TypeError.
- `tokens`, `physical_requests` and `active_milliseconds` independently preserve `None` as unknown. Actual seconds are `ceil(active_milliseconds / 1000)` with integer arithmetic, never duration_s rounding or a wall-clock subtraction.
- local_state is exactly `not_started`, `stopped` or `unknown`; provider_state is exactly `none_started`, `terminal` or `unknown`. Local process-tree stop alone does not prove provider termination.
- `none_started` requires exact zero requests and tokens. `not_started` also requires exact zero active time and no provider start. A provider terminal observation may still have missing token usage and therefore cannot release budget.
- In this pure execution API, not_started describes an existing trusted execution association whose adapter proves no local/provider execution began. A G2a Task that was cancelled before any lease continues to use its original Task-only release_unstarted proof/receipt; do not fabricate an adapter or ExecutionBinding for that old path.
- Evidence is matched to every frozen binding field, including actual dispatched attempt and concrete adapter revision/digest. Source attempt and child actual attempt are separate fields.
- A future source reader sets provider_state=terminal only after all original per-request start records have authoritative terminal disposition and final usage coverage; it never trusts a runner-supplied summary flag directly.
- `SettlementPlan.outcome` is `hold`, `apply` or `replay`. A hold has no receipt and zero deltas. Apply reduces held by the original reservation, increments spent by exact local + settled descendant use, and releases the remainder. Replay returns the original receipt and zero deltas.
- Missing evidence/usage/termination, nonzero child_held and known usage exceeding the reservation all retain the hold with a bounded reason. Overrun evidence must be retained by the original repository as an incident; it is not clipped into a valid-looking spend.
- ExecutionSettlement validates `spent + released == reserved` on every dimension. Its operation-stable reference is metadata, not an authentication credential.
- A pure replay decision is not database once-only proof. The future repository must combine its unique operation settlement row and conditional ledger updates in one original T transaction.
- The pure API has no Task-state output. It cannot revive a cancelled Task.

## 4. Proposed Shared APIs Requiring Root Approval

### 4.1 Original lease guard; positive support is a later design

The immediate guard proposal keeps the existing API exactly:

```python
AgentDelegationRepository.task_dispatch_allowed(connection, task, *, now) -> bool
```

Within its original T transaction, the existing method first distinguishes an ordinary Task from a linked G child and runs the unchanged _dispatch_admission authority/grant/reservation checks. For a linked child whose checks succeed, replace its final True with a fixed False and a short explanation that no qualifying Hub implementation exists. Keep its existing fail-closed exception handling. This fixed denial is the entire production Task B change; do not create a registry, schema, descriptor shell, node capability parser, callback permit or new parameter.

The existing original lease writer already calls this method before changing Task state/attempt, recording dispatch or creating a lease. No TaskRepository edit is needed for this proposal. Every linked G child remains unleased with its current reserve held; original non-G Task behavior and reserved-namespace orphan denial remain unchanged. An already-dispatched/unknown child stays ineligible after expiry or requeue under the original authority fence as well as this guard. Bounded scan cursor hints may advance; they are delivery hints, not Task execution or budget authority.

Only a separate root-approved positive-support implementation could replace this denial. Its future API would need an actual reviewed transport/process owner and original-writer association; the following design is not Task B implementation authorization:

```python
ExecutionBudgetRegistry.resolve(connection, *, task, delegation, now)
    -> RegisteredExecutionImplementation | None

AgentDelegationExecutionRepository.record_dispatch(connection, *,
    operation_ref, task, actual_attempt_ref, lease_nonce_digest,
    implementation) -> ExecutionBinding
```

Registry input is injected by trusted composition, not accepted by RunnerService.next or lease HTTP JSON. Resolution must read current Hub-owned machine/profile/account registration in T and match a fixed concrete implementation entry already present in the trusted catalog. A node-advertised adapter/version/capability is only observation. Arbitrary dynamic imports, test adapters and generic callback-returned booleans cannot qualify. A registration revision or matching digest alone is not remote attestation: the deployment registration and existing trusted-runner integrity assumption must be stated, and unsupported nodes cannot self-upgrade that trust boundary.

The descriptor must prove the actual implementation owns (a) every physical transport attempt including retries, (b) a provider-specific conservative total input/output token bound before each attempt, (c) monotonic active-time deadline and process-tree stop, (d) durable attempt evidence and final provider usage/termination reconciliation. Merely forwarding max_tokens to an arbitrary compatible endpoint is not proof of total-token semantics or compliance. Until a concrete endpoint/adapter can meet these guarantees, resolve returns None.

The original lease writer checks authority plus resolve before changing Task state/attempt or creating a lease. A G child with `dispatched_attempt_ref` already set but no settled/proved-unstarted execution cannot silently obtain another attempt after lease expiry. Unknown attempt recovery retains the original association; it does not create a second execution. Original non-G Task retry/lease behavior remains unchanged.

After a positive trusted support decision, the same original T transaction allocates actual lease attempt/nonce and records its exact execution association. Failure rolls back association and lease together. No runner-chosen execution_ref or adapter identity is authoritative.

### 4.2 Physical-provider boundary; no current executable adapter

A real implementation must durably reserve one request unit and a conservative total-token maximum immediately before each physical transport dispatch, including each retry. The provider must enforce the remaining completion allowance, with exact input accounting or a safe proven upper bound; input tokens, hidden reasoning tokens and failed/partial attempts cannot disappear from the budget. Unknown prior request usage consumes its unresolved reservation and must prevent another request whose worst-case bound could exceed the remaining total.

The request ceiling counts original physical dispatch admissions, not logical model steps or successful HTTP responses. A crash between committed admission and network I/O is not proof that the request was unsent: keep that unit and its possible token spend unresolved. Final settlement requires the original ledger and trusted no-send/final-provider evidence to account for every admission; an absent provider request ID is not a refund proof.

Local execution admissions and descendant reservations must draw from the same child envelope in the original account. Local held/spent units reduce what a child may delegate, and descendant held/spent units reduce the parent's remaining local execution allowance. Charging local usage only at final settlement would allow the parent and its child to spend the same reserve concurrently; a real adapter cannot qualify until it prevents that double allocation before egress. The integer-second charging convention is conservative: each execution contributes ceil(active_milliseconds/1000), and admission must reserve the corresponding whole-second units rather than discovering rounding overrun after execution.

The local deadline uses monotonic time inside the actual adapter; restart cannot reset its allowance. Timeout/abort must stop the original process tree and prevent any future egress. HTTP close and wrapper death do not prove that an already-dispatched remote provider stopped. Without an authoritative terminal provider disposition/final usage, the related reserve remains unknown/held even after the local process is gone.

The present CLI subprocess and native provider do not implement this boundary. Do not add a registration for them in the guard-only or evidence-only slice. Fixture transport calls can establish software behavior but cannot establish vendor/OS/endpoint support.

### 4.3 Original evidence and once-only settlement

```python
AgentDelegationExecutionRepository.append_evidence(connection, *, binding,
    evidence_ref, canonical_payload, original_source) -> EvidenceAppendReceipt

AgentDelegationExecutionRepository.settle(connection, *, operation_ref)
    -> ExecutionSettlement | HeldExecutionObservation | LegacyReleaseReceipt

SqliteTaskRepository.complete_task(*, attempt_id, nonce, exit_code,
    log_summary, diff_stat, duration_s, now=None, files=None, diff_patch=None,
    test_summary=None, machine=None, delegation_evidence=None)

SqliteTaskRepository.record_delegation_execution_evidence(*, machine,
    attempt_id, nonce, evidence) -> EvidenceAppendReceipt
```

The last method owns a T transaction and reuses the same internal append/settle participants. Existing original runner authentication runs before it. It queries the retained original lease nonce and execution association, binds machine/Task/actual attempt, and selects adapter implementation from the stored association; the evidence body cannot choose one. Normal complete_task uses its existing live attempt/nonce/machine/current-state fence and passes its current T handle to the participants. No nested Task connection or Supervisor call occurs.

Proposed shared result values have these fixed responsibilities and fields; none is a model/node body parser or an execution permit:

| Value | Exact proposed fields and authority |
|---|---|
| RegisteredExecutionImplementation | `adapter_ref: str`, `registration_revision: int`, `implementation_digest: str`, `provider_policy_ref: str`, plus the actual fixed in-process catalog entry/implementation identity. The registry owns the entry; serialized fields cannot reconstruct executable support. |
| OriginalExecutionEvidenceSource | `machine_id: str`, `task_ref: str`, `actual_attempt_ref: str`, `execution_ref: str`, `adapter_ref: str`, `registration_revision: int`, `implementation_digest: str`; produced only after original auth + retained lease nonce + stored execution association verification. No raw nonce is retained in this value. |
| HeldExecutionObservation | `operation_ref: str`, `execution_ref: str`, `attempt_ref: str`, `reason_code: str`; bounded reasons from the pure contract and original schema/source failures. |
| LegacyReleaseReceipt | `operation_ref: str`, `parent_task_ref: str`, `child_task_ref: str`, `child_attempt_ref: str`, `evidence_ref: str`; preserves an existing released G2a row without inventing an adapter, actual execution attempt or spend measurement. |
| EvidenceAppendReceipt | `operation_ref: str`, `execution_ref: str`, `attempt_ref: str`, `evidence_ref: str`, `evidence_digest: str`, `replayed: bool`, `settlement: ExecutionSettlement or HeldExecutionObservation or LegacyReleaseReceipt`; no prompt/log/body/credential payload. |

The late evidence-only path accepts an exact retained old attempt after cancel or a changed current attempt, but only for its original execution association. It appends evidence and may settle its original reservation. It does not write tasks.state, leases, results, current attempt or completion events. A late `exit_code=0` is not a normal Task result and cannot alter the cancelled-state 409 contract.

Evidence rows use unique `(execution_ref, evidence_ref)` and a canonical digest. Repeating identical evidence returns the original append receipt; changing payload under the same reference conflicts. New references append facts; existing rows are never updated to replace unknown with zero. Aggregation reconciles the fixed attempt's complete physical-request ledger and exact terminal proof before producing the pure domain snapshot.

Settlement uses one unique operation_ref row plus conditional parent account updates in the same T transaction. Held is reduced by the reservation once; exact spent is added once; unused remainder is implicitly available again. Nonzero descendant holds block final settlement. Descendant settled spend is added to local spend without charging it twice to the same account. Unknown/overrun evidence commits to the evidence ledger with a held/incident result, rather than rolling back the only observation.

New reservation state `settled` must have its own exact settlement reference; `released` preserves its existing proved-unstarted meaning. This requires a reviewed schema evolution, not ad hoc acceptance of weakened CHECK declarations. Existing G2a released rows keep their exact original evidence_ref and receipt semantics. Readers return a LegacyReleaseReceipt for such rows without inventing adapter/usage evidence; both the old released marker and new unique settlement record prevent any second ledger reduction. Existing held/dispatched rows without execution evidence remain held and unsupported.

### 4.4 Parent cancellation and bounded fanout

```python
AgentDelegationExecutionRepository.record_parent_cancel(connection, *,
    parent_task_ref, owner_id, actor, now) -> tuple[CancelIntent, ...]

SqliteTaskRepository.pending_delegation_cancels(*, machine=None, limit=16)
    -> tuple[CancelIntent, ...]

TaskService._drain_delegation_cancels(intents) -> FanoutObservation
```

The original parent cancellation transaction records source-owned cancel intents for its existing Task descendants, with exact owner/workspace/trace/path and original actual attempt. Read at most 17 links to detect a corrupt >16 trace, not to silently truncate a larger graph and report completion. No body-supplied child list or guessed session is allowed. A parent already cancelled can still return/retry its pending original intents; changed=False must not lose fanout recovery.

After T commits, drain at most 16 intents through original child Task cancellation and the original cancel_attempt issuer. Each child cancellation remains authoritative in its Task state machine. A queued never-leased child may release only after the original no-lease/no-result/no-descendant evidence; a leased/running/unknown child retains the reservation until exact termination and usage settle. Cancelling parent/child never means the provider spend is zero.

Persist per-child intent/outcome so a crash or failed command enqueue can resume. Command delivery uses a stable original idempotency key such as `delegation-cancel:<operation_ref>:<actual_attempt_ref>` in the existing Supervisor outbox; no synthetic successful control result is written. A bounded post-transaction drain may attach to existing machine poll/heartbeat and repeated cancel use cases after root review. It must not run under T or introduce a second Task scheduler. Current ControlRouter dictionaries alone are insufficient restart evidence.

CancelIntent fields are `operation_ref: str`, `owner_id: str`, `parent_task_ref: str`, `child_task_ref: str`, `machine_id: str`, `actual_attempt_ref: str or None`, `control_token: str`; the token is a stable outbox key, not caller authority. CancelChildObservation fields are `operation_ref: str`, `child_task_ref: str`, `actual_attempt_ref: str or None`, `state: str`, `command_ref: str or None`. FanoutObservation fields are `parent_task_ref: str`, `parent_cancelled: bool`, `child_results: tuple[CancelChildObservation, ...]`, `partial: bool`. State is one of child_cancelled/control_pending/control_failed/unsupported_control/termination_unknown; missing a required original source is a partial failure, never an inferred success.

Fanout responses distinguish parent_cancelled, child_cancelled, control_pending, control_failed, unsupported_control and termination_unknown. A partial fanout cannot revert parent cancellation, release an unknown reserve, or claim an all-or-nothing distributed cancellation.

## 5. Staged Tasks and Review Gates

### Task A: Pure original-attempt evidence and settlement contract — authorized

**Files:** Create only `hub/domain/delegation_execution.py` and `tests/test_delegation_execution.py`.

- [x] Write RED for missing imports, exact safe integers, every binding dimension, unknown usage/termination, zero-vs-missing, never-started consistency, integer-ceiling time, descendant hold/spend, overrun and original zero-delta replay.
- [x] Run `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_delegation_execution.py -q -p no:cacheprovider --tb=short`; retain the missing-module collection failure.
- [x] Implement only the values and decide_settlement API in section 3, with no runtime/DB/registry import or side effect.
- [x] Run the new suite plus existing pure G1 contracts. Run CI Ruff rules plus UP, Python 3.10 AST, UTF-8/no-BOM and exact-file diff checks.
- [x] Send root the owned-file SHA256 manifest, exact fresh commands/output, and unchanged shared-seam status. Root reviews and commits; this worker does not stage or commit.
- [x] Root found a forged-frozen bool execution gap during independent review; reproduce it and missing-slot/raw-error failures, then recursively revalidate all consumed pure snapshots and rerun the full matrix. This review repair supersedes Task A's initial source/test freeze.

### Task B: Fixed-deny original lease guard — approved, implemented pending root integration review

**Exact file map:** Change only the post-_dispatch_admission return in `hub/infrastructure/agent_delegation_repository.py`; add `tests/test_delegation_execution_admission.py`; adapt the specific tests below in `tests/test_agent_delegation_repository.py` and `tests/test_agent_delegation_service.py`; update this plan. No production TaskRepository, schema, registry, provider, runner or composition change.

**Produces:** Unsupported current G children have no lease/state/attempt mutation and retain all held budget; ordinary Task selection still progresses within the existing bounded G scan.

- [x] Root reviews this exact file map and fixture/test proposal before any existing file is edited.
- [x] RED new admission test: create a valid original G2a child, independently observe unchanged _dispatch_admission succeed under T, then poll the real original lease writer and require None. Compare original child Task, all leases/results, delegation dispatched_attempt_ref, reservations/accounts, trace total and receipt before/after; allow only the established scan hint to change.
- [x] New admission tests: node capability/adapter/version fields or extra dynamic attributes cannot alter fixed denial; no callback or registry argument is added. Keep the existing signature, original authority validator and original same-T requirements.
- [x] New admission tests: 70 valid but unsupported children still allow ordinary work within three bounded 32-candidate polls, including repository restart; wrapping and machine-scoped scan hints retain their existing limits. Concurrent polls lease ordinary Tasks uniquely while creating zero G leases.
- [x] Preserve existing no-G-schema single-candidate LIMIT 1 behavior and original profile/account/gate authority suites. Explicitly retain reserved-namespace orphan denial and ordinary non-G Task dispatch.
- [x] New/retained evidence tests: seed clearly labeled historical dispatched records using exact original Task/lease/delegation fields in a test transaction, never by monkeypatching task_dispatch_allowed True. Expired, cancelled, terminal-without-usage and requeued unknown attempts retain original dispatched_attempt_ref and held reserve; no second lease. Released rows retain their exact original evidence_ref and receipts.
- [x] Adapt `test_original_task_successful_dispatch_records_original_attempt` to valid-but-unsupported no-mutation behavior. Adapt `test_concurrent_bounded_polls_keep_original_unique_leases` to two ordinary Tasks behind unsupported G children. Keep the complete preexisting bounded-scan tests, adding the valid-but-unsupported case rather than weakening revoked-source coverage.
- [x] Adapt `test_unknown_or_terminal_without_original_usage_never_releases_budget`, `test_retried_or_requeued_child_cannot_run_a_second_attempt`, `test_persistent_path_cycle_depth_and_ancestor_cancel_are_current_original_facts` and `test_tampered_persisted_ancestor_path_fails_closed_before_new_reservation` to explicit historical dispatched fixtures. These continue testing old persisted source/ancestry/unknown behavior, not current adapter support.
- [x] Adapt `test_dispatch_and_revoke_are_serialized_by_original_task_writer`: wrap and call the original _dispatch_admission under the same T writer, block only after it succeeds, and prove a concurrent revoke cannot commit until the original writer finishes. Final child result is unsupported/queued with no lease; the wrapper never returns an execution permit.
- [x] Adapt exactly three service tests, `test_nonce_mismatch_and_initial_receipt_attempt_cannot_authenticate_child`, `test_child_source_requires_original_dispatched_attempt` and `test_final_child_source_check_rejects_changed_original_dispatch`, to explicit historical child attempt+lease records. Preserve real original runner credential/nonce/machine authentication and rollback; no production registration or synthetic dispatch capability.
- [x] Implement only the fixed post-authority denial from section 4.1, then run the focused new/old G suites and original Task/account/profile/auth regression matrix. Re-read production diff and verify no TaskRepository/schema/registry/provider/runner change.
- [ ] Root checkpoint decides whether guard-only operation is safe to integrate before any evidence schema exists.

### Task C: Exact original evidence and durable once-only settlement — separate root approval

**Files:** Proposed execution schema/repository, original Task complete/late-evidence seam and `tests/test_delegation_execution_repository.py`.

**Consumes:** Approved pure contract, original actual attempt association and fixed trusted evidence source. **Produces:** Original T atomic settlement and append-only retained-attempt evidence without native association or public delegation launch.

- [ ] RED migration tests for all G2a held/released/task receipts, prebackup integrity/FK/SHA256, rollback on DDL failure, partial/future/extra objects, normal startup with gates off and no silent downgrade.
- [ ] RED real-writer tests: two concurrent settlements apply one parent delta; duplicate evidence replay is exact; same reference/different payload conflicts; missing usage/unknown remote termination/active descendants stay held; known overrun commits evidence and preserves hold.
- [ ] RED exact attempt/machine/nonce/implementation tests. Normal cancelled completion keeps its existing rejection; a separate late evidence append records original usage and leaves Task.state/attempt/results unchanged.
- [ ] Install only consumed strict tables under explicit migration and original TaskDB whole-backup. Add participants to the original T owner after root approves exact DDL and old-data handling.
- [ ] Verify child + descendant accounting with real commits, crash after evidence commit, crash before/after settlement commit, late conflict after a frozen receipt, and zero-delta retry.
- [ ] Root checkpoint independently reruns migration/concurrency/old-receipt matrices before committing.

### Task D: Original parent cancel fanout and recovery — root accepted 2026-12-05

**Files:** Proposed cancel-intent tables/participants, original TaskService/ControlRouter seams and `tests/test_delegation_cancel_fanout.py`.

**Produces:** Durable bounded intent fanout after original parent T commit, with partial/unknown outcomes and no false budget release.

- [x] RED source-owned child discovery, exact frozen relationship validation, 16-child cap and corrupt 17th link fail-closed behavior.
- [x] RED cancel-versus-lease writer race, old actual attempt retention, child Task cancellation before post-T control, and independent T writer proving no T→S overlap.
- [x] RED crash/recovery after parent commit, before/after child event acknowledgement, after original stop command commit/response loss and repeated parent cancel with changed=False.
- [x] Implement strict explicit v1→v2 whole-TaskDB-backed migration, original T cancellation participant, existing issuer reuse with durable idempotency key, and bounded post-transaction drain; preserve no-G ordinary response shape.
- [x] Verify terminal/unknown children retain held reservations, exact original proved-unstarted release, paused-before-dispatch handling, terminal stale-attempt refusal, and lifetime retry fence for a child with a durable ancestor-cancel intent.
- [x] Independent review and Root checkpoint: reviewed original writers, transaction/concurrency/schema tests and reran the G/Task/cancel selection (**719 passed in 11.15s**) plus adjacent profile/account/auth/schema selection (**286 passed, 1 skipped in 19.34s**). The browser-prerequisite skip is not browser acceptance.

Task D's permanent child retry fence is a product-lifecycle rule, not just an implementation workaround: once an ancestor's durable cancellation intent exists, the old delegated Task cannot be directly retried (`changed=False`); new work requires a new original delegation operation. Root Tasks can still be retried. An independently cancelled child without a parent-cancel intent retains the preexisting retry behavior. See the implementation evidence, failure record, and operational limits in [Task D plan](2026-12-05-delegation-parent-cancel-fanout.md).

### Task E: Real adapter qualification — no implementation authorized

This plan deliberately registers no adapter. Before any later implementation is approved, its proposal must identify the concrete transport/process owner, supported provider token semantics, hidden/reasoning-token treatment, retry admission, conservative input bound, durable evidence format, remote cancellation/final-usage mechanism, monotonic restart policy and exact family/OS/endpoint acceptance matrix. If any required dimension lacks a hard boundary, it remains unsupported. A weaker soft-limit mode must have a distinct contract and cannot satisfy finite G execution admission.

## 6. Failure Matrix and Ledger Result

| Observation | Task-state treatment | Reservation treatment |
|---|---|---|
| No trusted implemented adapter | Original child stays unleased; ordinary work may progress | Held |
| Original cancelled child, never any lease/result/descendant | Preserve cancelled | Release once using original unstarted proof |
| CLI exited 0; no exact provider evidence | Original normal result policy only | Held |
| Local tree stopped; remote request terminal state unknown | Preserve existing Task state | Held |
| All remote requests terminal; final usage missing | Preserve existing Task state | Held |
| Exact local evidence complete; descendant hold nonzero | Preserve existing Task state | Held |
| Exact scope/usage/termination complete and all descendants settled | Normal completion or unchanged cancelled state for late evidence | Original reserve becomes spent + unused release once |
| Known usage exceeds reserved | Preserve original state; append incident | Held; never clamp/fabricate a balanced ledger |
| Identical evidence/settlement retry | Return original receipt | Zero delta |
| New contradictory evidence after final receipt | Append incident; original receipt immutable | No second automatic ledger delta |
| Hub/runner restart before remote final proof | No replacement attempt or provider dispatch | Held/unknown |

## 7. Verification Commands and Evidence Limits

Authorized slice:

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_delegation_execution.py tests/test_agent_delegation.py -q -p no:cacheprovider --tb=short
ruff check --select E9,F63,F7,F82,F401,UP --target-version py310 hub/domain/delegation_execution.py tests/test_delegation_execution.py
git diff --check -- hub/domain/delegation_execution.py tests/test_delegation_execution.py docs/superpowers/plans/2026-12-03-delegation-execution-budget.md
```

After shared interfaces are approved, extend focused commands with the specific newly created admission/repository/fanout modules and the existing `tests/test_agent_delegation_repository.py`, `tests/test_agent_delegation_service.py`, `tests/test_task_store.py`, `tests/test_task_api.py`, `tests/test_task_schema_migration.py`, `tests/test_task_database_initialization.py`, `tests/test_task_cancel_races.py`, `tests/test_task_cancel_supervisor.py`, `tests/test_runner.py`, `tests/test_runner_conversation.py`, `tests/test_provider_account_binding.py`, `tests/test_agent_profile_admission.py`, original Q/N and original auth tests. Root selects and independently runs the final broad matrix.

Pure-domain GREEN proves bounded decisions and arithmetic only. It does not prove source authentication, original-store atomicity, a durable per-request ledger, a provider hard cap, remote termination, real adapter support, cancellation fanout, native delivery or production acceptance.

### Authorized pure-slice worker evidence / 2026-12-03

- RED: the newly written test module failed collection with `ImportError: cannot import name 'delegation_execution' from 'hub.domain'` before the module existed; **one collection error in 0.09s**.
- Fresh GREEN: **577 passed in 4.23s** across the 210-case new execution contract, original pure G1, G2a repository, G2b runner source and G3a1 foundation suites:

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_delegation_execution.py tests/test_agent_delegation.py tests/test_agent_delegation_repository.py tests/test_agent_delegation_service.py tests/test_delegation_queue_foundation.py -q -p no:cacheprovider --tb=short
```

- CI Ruff `E9,F63,F7,F82,F401,UP` with target py310 passed. Both new Python files parse with `ast.parse(feature_version=(3, 10))`; all three new files are UTF-8/no-BOM with clean trailing whitespace and final LF.
- At the initial Task A freeze, no existing Task/G schema, service, repository, runner, provider, registry, public composition or native association file was modified. The initial source/test digests stayed unchanged across Task B; the subsequently approved root-review closure repair below supersedes that freeze.

### Approved guard-only worker evidence / 2026-12-03

- RED before the production edit: `test_valid_original_authority_still_cannot_lease_without_implemented_budget_boundary` first proved the original _dispatch_admission succeeded under the original writer, then failed because real lease_task returned a child Task dictionary instead of None: **one failure in 0.20s**. This was the original missing execution boundary, not a synthetic exception or mocked provider result.
- Production diff is only the original post-_dispatch_admission True becoming False plus two explanatory comment lines. TaskRepository, schema, original source adapter, application delegation service, runner, provider, public composition and Q are unchanged.
- The new admission module contains **25 cases**. Focused original/new G suites passed **602 tests in 4.84s** before final ledger-comparison assertion strengthening; the fresh expanded command below reran all of those cases afterward.
- Fresh expanded GREEN: **988 passed, one skipped in 36.67s**. The skipped original `tests/test_agf_auth.py:216` requires FLEET_PLAYWRIGHT_MODULE for browser acceptance; it was not reported as verified browser behavior.

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_delegation_execution_admission.py tests/test_delegation_execution.py tests/test_agent_delegation.py tests/test_agent_delegation_repository.py tests/test_agent_delegation_service.py tests/test_delegation_queue_foundation.py tests/test_task_store.py tests/test_task_api.py tests/test_task_schema_migration.py tests/test_task_database_initialization.py tests/test_task_cancel_races.py tests/test_task_cancel_supervisor.py tests/test_runner.py tests/test_runner_conversation.py tests/test_provider_account_binding.py tests/test_agent_profile_admission.py tests/test_agent_profile_account_revision.py tests/test_auth_matrix.py tests/test_platform_auth.py tests/test_agf_auth.py -q -rs -p no:cacheprovider --tb=short
ruff check --select E9,F63,F7,F82,F401,UP --target-version py310 hub/domain/delegation_execution.py tests/test_delegation_execution.py tests/test_delegation_execution_admission.py hub/infrastructure/agent_delegation_repository.py tests/test_agent_delegation_repository.py tests/test_agent_delegation_service.py
```

- The historical fixture seeds the original queued creation attempt, independent actual attempt/nonce, original lease, dispatch association and audit in one foreign-key-checked transaction. It asserts no existing lease/result, never calls or patches a current execution permit, and exists only in test code. Legacy source-auth tests still use original runner credentials/nonce/machine fences.
- Whole-store snapshots permit only existing scan cursor hint changes when unsupported work is polled. Seventy valid children cross three original bounded polls with restart; concurrent polls produce only unique ordinary leases. G account/reservation/trace/receipt rows remain identical, including after ordinary work progresses. Historical expired/requeued/cancelled/succeeded/failed work stays held without usage, and original proved-unstarted release remains once-only with its exact old evidence_ref.
- CI Ruff passed. Python 3.10 AST, UTF-8/no-BOM, final LF and trailing whitespace checks passed for all seven owned files. Exact existing-file diff checks passed; the original TaskRepository and other forbidden shared seams are clean. No staging, commit, new schema, registry shell or production adapter support was added by this worker.
- The initial Task A source/test freeze stayed unchanged through Task B. Root's subsequent independent forged-frozen review reproduced a pure consumption gap, so the explicitly approved repair below replaces those source/test digests. Task B's production/test digests stay unchanged by that repair.
- This guard proves safe refusal and ordinary queue compatibility. It does not implement a metered adapter, execution evidence storage, settlement transaction, parent cancel fanout, native association or production end-to-end delegated execution. Those later tasks remain separately gated.

### Root-review recursive exact-validation repair / 2026-12-03

- Root independently bypassed the frozen evidence constructor with `object.__setattr__(observation, 'tokens', True)`; the original pure consumer returned apply with one spent token. Exact dataclass type alone had not revalidated its nested field closure.
- RED before repair: **10 failed in 0.14s**, including the root bool reproducer, direct apply/replay SettlementPlan accepting a forged unbalanced receipt, and missing frozen slots leaking AttributeError or passing unchecked. Command:

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest tests/test_delegation_execution.py::test_forged_frozen_boolean_usage_never_becomes_one_spent_token tests/test_delegation_execution.py::test_direct_plan_construction_revalidates_nested_receipt tests/test_delegation_execution.py::test_missing_frozen_fields_raise_only_bounded_domain_errors -q -p no:cacheprovider --tb=short
```

- Repair changes only this new pure domain module, its new tests and this plan. Exact binding/evidence/budget/receipt/plan validators run on every consuming entry point. They reject forged bool/float/overflow/counter/state/reference/binding/receipt values, enforce spent+released=reserved on every dimension before replay, and convert missing fields to finite DelegationError codes. No I/O, registry, schema, production permit or additional Task B edit was introduced.
- **173 additional cases**, for **383 pure tests passed in 1.16s**. Cases cover every binding dimension at argument/evidence/existing-receipt positions; all three budget dimensions in reserved/descendant/receipt budgets; forged evidence even during replay; exact direct plan fields and nested receipts at construction and delta access; missing fields at decision/digest/reference/delta boundaries; and valid late evidence still returning the original unchanged zero-delta receipt.
- Fresh full command from the approved guard evidence section, rerun after repair: **1161 passed, one skipped in 38.35s**. The single original browser acceptance skip remains the explicit FLEET_PLAYWRIGHT_MODULE prerequisite. CI Ruff and UTF-8/no-BOM/Python 3.10/whitespace checks passed. Root receives new source/test/plan hashes separately; the previous source freeze must not be used for integration.

### Root integration verification / 2026-12-03

Root reviewed the production diff: the only guard behavior change is a fixed false result after the unchanged original `_dispatch_admission` checks; ordinary Task selection and historical dispatch records remain covered. Root reran the full 20-module guard/Task/profile/account/auth/runner matrix above with the installed Chrome environment: **1162 passed in 37.00s, zero skipped/failed**, after import normalization. Log: `/tmp/agent-fleet-g2c-root-final.log`. The extra pass replaces the worker's browser skip and proves that local browser fixture only. Full Ruff passes for all three new Python files; six owned Python files parse under Python 3.10 grammar and all seven owned files are UTF-8 without BOM. Root accepts Task A and fixed-deny Task B for a separate checkpoint. No execution adapter, durable evidence writer, atomic settlement or public/native delivery is claimed.

### Legacy proved-unstarted release recovery / 2026-12-03

The current feature branch adds a compatibility-only recovery path for the
older G2a `released` meaning. `LegacyReleaseReceipt` is immutable and proves
only that the child was cancelled before any lease, result, or delegated
descendant and that the parent reservation was released. The retained runner
path authenticates the exact original source attempt, persisted lease
owner/machine, and nonce inside the original Task writer before rechecking the
immutable parent/child path. Replays return the same receipt; the old boolean
`release_unstarted()` API returns `True` only for the first mutation and
`False` on replay. It does not create an execution attempt, usage evidence,
settlement row, provider stop proof, or public/native tool.

Fresh parent verification: the delegation repository/service/execution/admission
union passed **552 tests in 4.11s**; adjacent delegation request and queue
foundation regression passed **359 tests in 1.26s**. CI Ruff safety selection,
compile checks, and `git diff --check` passed. This remains an L1/L2 legacy
receipt boundary; G hard-budget execution, durable usage settlement, parent
cancel fanout, public tools, and native delivery remain open.

## 8. Review Checklist

- [x] Root approves the fixed-deny guard file map before any existing-file edit; future positive-support registry/lease changes require separate approval.
- [x] Existing node capability claims cannot turn an unsupported implementation into executable authority.
- [x] Empty production implementation catalog means every existing G child is held at original lease.
- [x] Old original token receipts and released/held G2a data remain available without fabricated execution evidence.
- [ ] Physical retries, failed/partial requests, unknown provider usage and monotonic active time have explicit semantics.
- [ ] Exact source/child attempts and trusted adapter registration are frozen separately.
- [ ] Source cancellation and remote stop are not treated as zero spend.
- [ ] Late evidence is append-only and cannot mutate cancelled Task state.
- [ ] Unique settlement and conditional ledger updates commit in one original T transaction.
- [ ] Descendant holds/spend cannot leak budget or be charged twice.
- [ ] Parent fanout is durable, bounded, original-authority-owned and strictly T-then-S without overlapping T→S.
- [ ] No native intent/schema shell, Q association, route/tool exposure or executable adapter is smuggled into this slice.

## 9. C1 and E Read-Only Feasibility Review / 2026-12-03

**Scope and disposition:** Root authorized source/test-fixture research and this existing plan only. This section does not authorize schema, production code, a new HTTP route, account access or provider calls. Task A and fixed-deny Task B were integrated by root as `0034e37e`. The implementation catalog remains empty. C1 below is a concrete proposal for separate review; no positive execution admission is ready to implement from the current native/compatible stack.

### 9.1 Verified physical boundary and accounting gaps

| Source inspected | Exact observed boundary | Consequence for finite G execution |
|---|---|---|
| `fleet_core/http_transport.py:_Deadline`, `open_http`, `DeadlineResponse` | A monotonic deadline covers DNS waiting, connection/TLS and response reads; its timer interrupts the currently owned socket. `_ReturnStatus` bypasses redirect/error replay. DNS work abandoned at deadline can only resolve DNS. | This is useful local single-HTTP-attempt ownership. Closing or timing out that socket still supplies no authoritative remote-generation stop or final usage. Multiple resolved socket addresses may be tried before one HTTP dispatch; count provider dispatch admissions, not DNS/address probes. |
| `hub/platform/providers/openai_compatible.py:UrllibTransport`, `_request`, `complete` | `_request` makes one transport call, but `complete` owns a separate retry loop. Constructor default is zero retries; `from_profile` supplies three when config omits the setting. Retry backoff and each HTTP timeout are independent of a G execution deadline. | One logical completion can make four physical dispatches. A safe dedicated G path must own admission before each physical request; wrapping `complete` once is insufficient. Ordinary compatible-provider retry behavior must not be silently changed for this work. |
| `hub/platform/providers/openai_compatible.py:complete` | Request JSON contains model/messages/tools/stream, optional parallel-tool and stream-usage options, and no completion or total-token allowance. Byte-size validation is not token admission. | `RuntimeLimits.max_tokens` does not reach the provider. Adding a completion option alone would still need concrete provider/model semantics for input, output, cache and hidden reasoning, with a conservative bound before dispatch. |
| `hub/platform/providers/openai_compatible.py:_parse_sse` | A stream can return after a finish reason even without `[DONE]`; final usage is optional. An error after earlier chunks may retry; the successful result carries only that final attempt's usage. | Finish reason, text completion and successful parse cannot certify all-attempt terminal usage. Failed/partial attempt evidence needs its own durable append and reconciliation, including usage received before a later parse/network error. |
| `hub/platform/runtime/native.py:NativeAssistantRuntime.run`, `_settle_unknown` | Usage admission is once per logical step. Successful `complete` increments `provider_requests` once; token checking occurs after response/accounting. `provider_pending` recovery returns unknown rather than resending. Cancellation checks run at explicit observations/tool boundaries. | Preserve its no-blind-replay recovery, but neither logical counters nor cancellation callbacks are a physical hard limit or a whole-execution monotonic/process-tree stop owner. |
| `hub/infrastructure/usage_repository.py:normalize_usage`, `admit`, `settle` | Missing usage normalizes to zero. Unknown settlement with `None` writes a zero-token unknown event, increments logical request usage and deletes the platform reservation in a separate platform transaction. | This is not a conservative G reserve ledger. Do not import those display/account totals as exact zero, refund unknown G spend, or claim atomicity across platform DB and original Task DB. |
| `hub/application/run_worker_service.py:LocalRunWorkerService`, `hub/platform/assistant_worker.py:PersistentAssistantWorker` | Native execution is owned by the existing platform Run lease/event/checkpoint path. Current original Task delivery goes through `tools/agent-runner.py` and the CLI/process adapter path instead. | A qualified native provider is not automatically an original G Task adapter. The original actual Task lease, trusted runner deployment and process/egress owner must be connected explicitly in a later reviewed slice; no Q/native association is implied here. |
| `tools/agent-runner.py`, `tools/adapters/base.py` | Existing Supervisor/process and lease-loss/time limits can stop local CLI work. Vendor-internal provider requests and their final billing/termination are not owned by this wrapper. | Reuse original process control where appropriate, but do not qualify a current vendor CLI by adding descriptor fields or shortening its timeout. |

Existing `fleet_core/request_metadata.py:token_count` preserves absent/invalid raw fields as `None`; that useful parsing property is lost if downstream `normalize_usage` is treated as source evidence. Neither representation authenticates a provider or proves endpoint compliance. No provider-specific final-usage retrieval or remote-stop reconciliation owner was found in the inspected compatible provider.

Two source-only experiments ran with the existing `tests.test_platform_provider.FakeTransport`, an injected fixture broker, `.invalid` endpoint and no network or account access. No file was written by the experiments:

1. Three fixture HTTP 503 responses followed by a success, using profile defaults, made **four transport calls** while native reported **one logical provider request**. Native configured with `max_tokens=1` consumed reported total 5 and only then returned failed. The captured request keys were exactly `messages`, `model`, `stream`, `tools`.
2. A fixture SSE stream with `finish_reason=stop`, no `[DONE]` and no usage returned `usage=None`. A separate successful nonstream response without usage became native display total **0** and state succeeded. This demonstrates missing evidence; it is not proof that either request cost zero.

### 9.2 Smallest C1 persistence contract for review

C1 must not ship unused tables or a positive guard before an actual producer/consumer is reviewed. First review exact DDL and contracts together with E's ledger; only then approve consumed migration/integration files. The initial three execution/evidence/settlement tables alone cannot enforce physical hard budgets.

| Proposed file; not currently authorized | Minimum responsibility |
|---|---|
| New `hub/infrastructure/agent_delegation_execution_schema.py` | Exact v2 execution association, append-only original facts, per-physical-request admissions/dispositions, and one settlement per operation. No cancel-intent tables in C1; D owns those later. Validate complete original Task/G closure with no alternate DB. |
| New `hub/infrastructure/agent_delegation_execution_repository.py` | Same-original-T participants only: freeze actual attempt/implementation, durably reserve each physical request and conservative token/time envelope, append source-owned facts, derive aggregate evidence, and apply a unique balanced settlement. No self-opened writer or platform-store transaction. |
| Existing `hub/infrastructure/agent_delegation_schema.py` | Explicit delegation version/min-reader 2 and exact old/new declarations; preserve v1 refusal of v2. Evolve reservations' CHECK to exactly held/released/settled with a distinct settlement reference. Inspect the entire reserved namespace, including every new index/trigger/table; do not whitelist an unchecked prefix. |
| Existing `hub/infrastructure/agent_delegation_repository.py` | Preserve fixed denial until all E gates pass. Later read settled local/descendant spend without changing old proved-unstarted released evidence or issuing duplicate parent deltas. |
| Existing `hub/infrastructure/task_repository.py` | Keep the only original lease/complete transaction owner. A later positive lease writes actual attempt, retained nonce/lease and execution association atomically; an evidence-only method owns a separate original T transaction without changing Task/result state. |
| Existing `hub/application/runner_service.py` and original runner source adapter | Reuse original authenticated runner, exact retained lease nonce/machine and stored execution association. Wire ingress changes need their own exact route/file approval; no model/node body selects the original source or implementation. |
| New `tests/test_delegation_execution_repository.py`, plus exact existing Task/G regression tests | Real SQLite migration, retained-source, physical admission, crash, concurrent writers, original result/cancel and descendant-account conservation tests. No monkeypatched positive permit. |

Required row concepts are: (a) one execution per original delegation operation with full frozen pure binding and actual lease FK; (b) immutable canonical fact bytes/digests unique by execution/evidence reference; (c) durable physical admission identity/ordinal, exact source association and independently unresolved/final request disposition, with no absent-usage-as-zero rewrite; (d) one immutable exact balanced settlement per operation. Request admission and final disposition facts must preserve history rather than UPDATE away an unknown original observation. Avoid a second event scheduler or executable adapter catalog in this schema.

The original reservation evolution preserves every v1 `released` receipt and evidence reference exactly; it does not synthesize an execution/usage/adapter for them. Legacy held/dispatched rows remain held and unsupported. Unique settlement identity and the original reservation transition protect the same parent reduction; an old release and a new settlement can never both reduce it. Migration requires an integrity/FK/SHA-verified whole original TaskDB prebackup before any DDL, explicit v2 markers, transaction rollback on failure, exact row/reference closure, and a supported restore rather than automatic downgrade.

Proposed internal signatures, subject to joint C/E review:

```python
record_dispatch(connection, *, original_task, actual_attempt_ref,
    qualified_implementation) -> ExecutionBinding

admit_physical_request(connection, *, stored_execution_ref,
    original_source, request_ref, conservative_total_tokens,
    active_milliseconds) -> OriginalPhysicalAdmission

append_original_fact(connection, *, stored_execution_ref,
    original_source, canonical_fact) -> EvidenceAppendReceipt

settle(connection, *, operation_ref) -> ExecutionSettlement | HeldExecutionObservation | LegacyReleaseReceipt
```

`settle` takes no externally aggregated `ExecutionEvidence`, `terminal=True`, usage summary or provider-support boolean. It derives the pure input from exact original admissions/start/no-send/terminal/usage facts and descendant accounts. The trusted producer and retained attempt are resolved from original authentication plus stored association, never reconstructed from the body. Registered revision/digest are frozen identity, not an attestation protocol.

Every participant requires the intended original on-disk `main`, `PRAGMA foreign_keys=1`, an existing original T transaction and exact schema/current source closure; reject unexpected ATTACH and TEMP shadowing before unqualified SQL. A caller-provided connection, dataclass or flag cannot authenticate a caller. Trusted composition remains responsible for entry-point ownership. No nested Task connection, S call, separate writer, callback permit or filesystem probe occurs while T is held.

Local egress holds and descendant reservations debit the same child envelope before either can act. Local held/spent reduces delegable capacity; descendant held/spent reduces local egress capacity. Final parent settlement adds local and descendant spend once. Whole-second admission must cover `ceil(active_milliseconds/1000)` rather than discover rounding overrun at the end. Exact allocation/rounding across successive intervals must be reviewed against one execution-total counter, preventing both per-interval undercharge and repeated charging of the same elapsed interval.

### 9.3 E implementation sequence and remaining qualification gate

**Feasible software slice E1, still requiring approval:** implement and test one internal physical-dispatch owner with a durable original-admission port, no automatic transport replay, exact local monotonic deadline, immutable request identity and conservative unresolved-token retention. The smallest candidate file map is new `fleet_core/delegation_request_boundary.py` plus `tests/test_delegation_request_boundary.py`, using the existing no-replay `fleet_core/http_transport.py` without altering ordinary provider behavior. C's original-T participant is its production admission/evidence sink; fixture tests use deterministic in-memory ports and never register support. A fixture port or injected callable cannot return production authority. Exact types and the relation between admission, dispatch acknowledgement and final facts must be reviewed before code.

E1 is independently useful for proving software ordering but is **not a qualifying executable adapter**: no original Task delivery, vendor token semantics, trusted deployment or remote terminal reconciliation is supplied by that component. Do not add a production registry entry or replace fixed denial after E1.

**E2 requires a concrete provider/deployment and original Task process owner:** select one exact provider API/model family/endpoint and supported OS, record an authoritative conservative total-input/output/hidden-reasoning bound and terminal/final-usage mechanism, and specify its retry/idempotency/retrieve semantics. A local tokenizer or response token estimate alone is insufficient. If terminal/final usage cannot be retrieved after response loss, keep that admission unknown/held and do not automatically retry into an allowance it might already consume. If no provider contract bounds total usage before dispatch, this three-axis contract remains unsupported even if local software is correct.

The original Task runner/process seam must then be explicit: proposed files are `tools/agent-runner.py`, a dedicated new `tools/adapters/delegation_metered.py`, the E1 owner and C's original source/ledger ingress. Reuse the original Supervisor stop owner; review any actual `fleet_core/process` change separately after proving the existing implementation is insufficient. New ingress/route files must be enumerated at that later approval. Do not reroute a G child through `LocalRunWorkerService`, its platform usage store or Q as a shortcut. If the chosen owner instead needs a native-to-Task bridge, that is a different shared design requiring new approval, not an adapter descriptor.

Each physical request must use `min(remaining_execution_time, concrete_request_limit)` on the same monotonic owner; backoff, tool work and process shutdown must consume that execution allowance. A restart must not mint a fresh allowance or new dispatch: prior unproved admissions remain held, and resume needs original durable interval/source proof or stays unknown. Local process-tree termination and future-egress prevention are separate from remote provider termination. OS/process escape assumptions and any gateway/account-level enforcement must be stated and tested for the precise supported deployment before registering it.

**Activation order:** approve C1/E exact contracts and provider evidence → implement E1 fixture-only owner → implement consumed C v2 ledger with fixed denial retained → integrate one concrete original Task adapter and authenticated sink → root independently verifies provider/OS/endpoint acceptance → only then approve positive trusted resolution. Cancellation fanout D, native/Q delivery and public delegation tools remain outside that sequence unless separately approved.

### 9.4 Required RED/failure matrix for C1/E

| Case to prove before activation | Required observation/result |
|---|---|
| Physical retry after failure or interrupted SSE | Each dispatch requires a distinct committed admission; unknown earlier token allowance remains held. No logical-step counter substitution. |
| Crash before admission commit | No dispatch; ordinary T rollback; original child reserve unchanged. |
| Crash after admission commit and before/while sending | Admission remains unresolved, with no no-send inference from missing response/request ID. Restart cannot resend or refund it. |
| Trusted owner proves transport never entered send | Append original no-send disposition; replay preserves its exact identity and refunds only the proven unspent request/token allocation. Other uncertain admissions stay held. |
| Failure after receiving partial text/usage; HTTP 200 error; missing `[DONE]`; missing usage; response lost | Retain original facts, treat final billing/termination as unknown until authoritative reconciliation. No successful parser/display event turns unknown into zero. |
| Deadline expires during DNS/TLS/write/read/backoff/tool/shutdown | No future local egress or deadline reset; tree stop is recorded independently; already-sent remote work remains held until terminal/final-usage proof. |
| Zero remaining request/token/time; bool/float/overflow; bad implementation/source/nonce/machine/attempt; foreign/TEMP/ATTACH connection | Bounded refusal before admission or egress; no Task/lease/account mutation and no generic callback grants support. |
| Concurrent local egress versus child/grandchild reservation | Original T serializes both; local plus descendant holds/spend never exceed the same envelope, and final parent settlement never double-charges descendant spend. |
| Normal completion after original cancellation; evidence after changed current attempt | Normal complete retains original 409 fence. Only exact retained-lease evidence append can proceed; Task state/current attempt/leases/results/events remain unchanged. |
| Duplicate admission/fact/settlement; same reference with changed bytes | Exact original replay has zero delta; conflict fails with bounded reason. Contradictory late evidence is retained as incident without a second settlement. |
| Known overrun or corrupt descendant balance | Commit the unique original observation/incident, hold the reserve and surface bounded failure; never clamp, silently roll back the only evidence or forge balanced usage. |
| v1 held/released stores; partial/future/extra v2 objects; DDL failure; old reader; disabled startup | Exact prebackup and preserved old receipts; atomic migration or no mutation; old reader rejects v2, new disabled startup still validates installed closure. |

E1 tests need fake monotonic clocks and a strict counting fixture transport with a deliberately replaying/injectable implementation rejected at the trusted boundary; request payload tests must show no allowance can bypass the owner. Use local fixture HTTP/SSE servers only if necessary to establish socket close/deadline behavior. Those tests prove implementation behavior and do not establish a vendor guarantee, actual account policy, OS confinement or successful production delegated execution.

### 9.5 Review evidence and next decision

Only source inspection, the two no-network fixture experiments and this plan changed during this review. No production source, tests, schema, registry, credentials or provider account were changed. The actionable next review is the joint C1/E1 contract and exact original Task producer/consumer map; activating generic native/compatible execution is rejected by the observed gaps. Root receives this plan's digest and a fresh exact-file diff/encoding/link check separately before assigning another implementation slice.

**Root disposition / 2026-12-03:** The source findings and ordering above are accepted as the basis for the joint C1/E1 contract. Root independently checked `from_profile`'s default three retries, the per-attempt loop, request payload, native post-response token check and missing-usage normalization in the current source. This is a design checkpoint only. Before implementation, specify exact admission/disposition types, original Task source ownership and the concrete consumer of each durable row; review the schema and physical owner together. The fixed-denial behavior from `0034e37e` remains in force. No positive support, provider call or new production gate is authorized by this document checkpoint.

## 10. Joint C1/E1 Exact Contract Proposal / 2026-12-03

**Disposition:** This section is a proposal for root review, not implementation or migration authorization. Root accepted the single, non-extendable local-active allocation described in §10.5 as the design direction. The first independently reviewable implementation candidate is **E1a: two new files, exact internal types and a fixture-only single-dispatch owner**. C1's concrete ledger and original producer/consumer contract are specified with it so that E1a cannot accidentally assume a durable authority which the current tree does not contain. No production provider, new HTTP route, fixture registration, positive lease decision or OS capability is created by approving E1a alone.

The implementation catalog stays empty and `AgentDelegationRepository.task_dispatch_allowed` keeps its fixed `False` for a linked G child. Canonical workbench documents belong to root integration; this proposal changes only this existing plan. Earlier sections describe historical checkpoints or broader candidate seams; where the next proposed contracts differ, this section is the narrower review target.

### 10.1 Smallest slice and verified original seams

| Current source | Concrete seam and design consequence |
|---|---|
| `hub/infrastructure/task_repository.py:SqliteTaskRepository.lease_task` | Owns the original `BEGIN IMMEDIATE`, current Task attempt rotation, `record_task_dispatch`, lease insert and audit. Its plain SQLite connection can contain the original `task_delivery_accounts` and `task_delivery_profile_accounts` TEMP tables. Do not impersonate the delegation repository's `_OwnedConnection` or reject ordinary delivery merely because its known TEMP tables exist. |
| `hub/infrastructure/agent_delegation_repository.py:_runner_source`, `_runner_transaction` | Require this repository's live owned writer, current attempt, live Task/lease TTL and current source/grant closure, then recheck before commit. Reuse these checks for **new physical admissions**, not for late evidence. The current methods do not authorize evidence from cancelled or retained old attempts. |
| `hub/infrastructure/agent_delegation_repository.py:_submit_task_in_transaction`, `_account` | Child reserve uses a conditional update of the parent's original `limit - held - spent`. Local request/time holds must enter those same held columns before either local work or descendant submission can proceed. No separate local allowance may escape that update. |
| `hub/infrastructure/agent_delegation_repository.py:release_unstarted` | Existing no-lease/no-result/no-descendant/cancelled proof and exact `task_cancelled_unstarted:...` receipt remain unchanged. Legacy rows never receive a fabricated execution binding, provider fact or zero-spend settlement. |
| `hub/infrastructure/task_repository.py:complete_task`, `cancel_task`, `retry_task` | Normal completion is current-attempt fenced and cancellation retains leases/results. Delegated retries are already refused by `_require_independent_task`. Evidence-only append must retain these semantics and must not call normal completion, heartbeat, retry or Task-state mutation. |
| `hub/infrastructure/agent_delegation_runner_source.py:TaskRunnerDelegationAdapter` | Every entry calls original `extract_runner_identity`; caller JSON/`g.runner_machine`/operator identity are not source authority. Extend this internal adapter only in a separately approved consumed C1 slice; it currently has no registered route. |
| `fleet_core/http_transport.py:open_http`, `_Deadline` | The transport has no redirect/error replay, but accepts a **relative** timeout and creates its own monotonic origin inside the call. There is no public pre-header cancellation handle or absolute-deadline parameter. E1a must not pretend that dividing an absolute remaining value into `timeout_s` proves exact shared-deadline enforcement. |
| `hub/platform/providers/openai_compatible.py:complete`, `hub/application/runner_service.py:RunnerService.result` | The former still owns independent retries; the latter only persists ordinary result data. Neither is the E1 dispatch owner, exact provider-final producer or C1 evidence ingress. Their ordinary behavior is untouched by E1a. |

**E1a owns exactly:** new `fleet_core/delegation_request_boundary.py` and new `tests/test_delegation_request_boundary.py`. It imports only `fleet_core`, Python standard library and typing utilities; `fleet_core` must not import `hub.domain.delegation_execution`. The Hub-side C1 bridge later projects the existing exact `ExecutionBinding` into the core value below field for field, after original-store verification. This projection is transport-neutral identity metadata, not a second execution or source authority.

**C1 is not a schema-first follow-on.** A root-approved actual association/source producer and its concrete owner port must be reviewed with its consumers before v2 can be installed. Current fixed denial means there is no legitimate new production G execution to enroll. Historical seed fixtures remain clearly labelled historical tests; they cannot be promoted into a production association initializer. The first implementation candidate therefore has no DDL, no migration and no dead production registry.

### 10.2 E1a exact internal values and port signatures

All following values are proposed **frozen slotted dataclasses**, with keyword-only construction. Every consuming method revalidates exact types and every required slot, including nested values; constructor history is not trusted. `type(x) is int/str/bytes/tuple` is required where specified. `bool`, float, subclasses, custom equality objects, missing frozen slots, invalid UTF-8, surplus payload fields and coercion reject with a finite `DelegationError.code`. No error includes payload bytes, credential, endpoint, nonce or raw provider text.

Identifiers use existing `opaque_reference` (ASCII, at most128 characters, no `..`); owners use `principal_reference`; digests are exactly64 lowercase hex characters. All persisted accounting integers and cumulative durations check `0..MAX_SAFE_INTEGER` **before** multiplication/addition, without converting arbitrary integers to float. Process-local absolute monotonic clock samples/deadlines instead require exact `int` in `0..2**63-1`; check the cap addition before fixing the deadline. They are never persisted, compared across machines or reconstructed from epoch time. All immutable identity/payload digests include `schema_version=1`, exact named fields and canonical UTF-8 JSON bytes. Request body bytes are represented by SHA-256 and byte length in that JSON, never by `repr`, decoded lossy text or dataclass equality alone.

The initial software bounds are explicit and conservative: body and returned response bytes each at most65,536; physical ordinal `1..4096`; one dispatch-intent and at most one owner outcome per request, one execution-close fact, one pending unacknowledged fact and one in-flight request per execution. `1 <= local_active_cap_ms <= 86_400_000` and `1 <= request_limit_ms <= local_active_cap_ms`. These are proposed component limits, not a change to existing G model-facing budgets; an unsupported larger execution stays denied rather than silently clipping its allowance. C1 authentic late contradictions are distinct bounded incident facts and are never discarded to fit an owner-outcome cardinality limit; exact canonical replay does not append a new row. C1 review must include an explicit database-capacity/retention policy before installation; this proposal does not invent a lossy incident ring buffer.

```python
RequestOwnerBinding(
    execution_ref: str, operation_ref: str, owner_id: str, workspace_id: str,
    parent_task_ref: str, source_attempt_ref: str, child_task_ref: str,
    attempt_ref: str, machine_id: str, adapter_ref: str, adapter_revision: int,
    implementation_digest: str, owner_instance_ref: str,
)  # machine_id uses the existing bounded machine grammar; revision >= 1

CommittedExecutionStart(
    binding: RequestOwnerBinding, binding_digest: str,
    local_active_cap_ms: int, time_hold_seconds: int,
    time_reservation_ref: str, start_receipt_digest: str,
)  # time_hold_seconds == (local_active_cap_ms + 999) // 1000

PhysicalRequestSpec(
    target_ref: str, body: bytes,
    conservative_total_tokens: int, request_limit_ms: int,
)  # tokens are 1..MAX_SAFE_INTEGER; target_ref is not an arbitrary URL

PhysicalRequestIntent(
    binding_digest: str, owner_instance_ref: str, request_ref: str,
    ordinal: int, target_ref: str, body_sha256: str, body_size: int,
    conservative_total_tokens: int, request_limit_ms: int, intent_digest: str,
)

CommittedPhysicalAdmission(
    execution_ref: str, binding_digest: str, owner_instance_ref: str,
    request_ref: str, ordinal: int, intent_digest: str,
    conservative_total_tokens: int, request_count: int,
    time_reservation_ref: str, admission_ref: str, admission_digest: str,
)  # request_count is exactly 1; no new per-request seconds allocation

CommittedDispatchIntent(
    execution_ref: str, request_ref: str, admission_digest: str,
    dispatch_fact_ref: str, dispatch_fact_digest: str,
    disposition: Literal['claimed','replay'],
)

BoundaryFact(
    execution_ref: str, binding_digest: str, owner_instance_ref: str,
    fact_ref: str, request_ref: str | None, admission_digest: str | None,
    kind: str, cumulative_active_ns: int,
    observation_digest: str | None, code: str | None,
)

FactAppendReceipt(
    execution_ref: str, fact_ref: str, fact_digest: str,
    disposition: str, incident_ref: str | None,
)  # disposition is exactly appended/replay/incident; never an execution permit

TransportObservation(
    end_reason: str, status_code: int | None, body: bytes,
)  # response_closed/io_error/deadline/cancelled/body_limit; status 100..599

BoundaryResult(
    request_ref: str, disposition: str,
    observation: TransportObservation | None,
    persisted_fact_ref: str | None,
)  # not_entered/commit_unknown/send_unknown/response_closed/evidence_unacknowledged
```

`RequestOwnerBinding` carries all11 fields of the original `ExecutionBinding` without changing their meaning, plus the original execution reference and a single live owner-instance reference. `binding_digest` closes all13 fields. `owner_instance_ref` is a new unpredictable value minted once by the trusted original execution owner; its reuse across a restart is forbidden. It is an identity fence, not remote attestation. E1a additionally captures `os.getpid()` at construction and rejects calls after fork before reading a port or transport. Python object isolation cannot prove confinement against arbitrary code in the same trusted process.

E1a accepts these ports **only as internal fixture composition**. Structural Protocol compatibility, an exact receipt object, a digest, a generic callback or a fabricated `CommittedExecutionStart` does not authenticate or qualify a production adapter. There is deliberately no production factory, Hub registration, arbitrary transport plugin loader, environment switch or exported `supported=True` value.

```python
class PhysicalLedgerPort(Protocol):
    def reserve(self, intent: PhysicalRequestIntent) -> CommittedPhysicalAdmission: ...
    def claim_dispatch(self, admission: CommittedPhysicalAdmission) -> CommittedDispatchIntent: ...
    def append(self, fact: BoundaryFact) -> FactAppendReceipt: ...

class SinglePhysicalTransport(Protocol):
    def send_once(self, spec: PhysicalRequestSpec, intent: PhysicalRequestIntent, *,
                  absolute_deadline_ns: int,
                  cancel_event: threading.Event) -> TransportObservation: ...

class PhysicalRequestBoundary:
    def __init__(self, *, start: CommittedExecutionStart,
                 ledger: PhysicalLedgerPort, transport: SinglePhysicalTransport,
                 clock_ns: Callable[[], int] = time.monotonic_ns): ...
    def dispatch(self, spec: PhysicalRequestSpec) -> BoundaryResult: ...
    def request_cancel(self) -> None: ...
    def flush_pending_fact(self) -> FactAppendReceipt | None: ...
    def close(self) -> FactAppendReceipt | None: ...
```

`dispatch` creates `request_ref = 'dpr_' + uuid.uuid4().hex` itself, assigns the next ordinal and freezes the intent before any port call. The caller does not select request identity, ordinal or an admission. `reserve` returns only after its original T commit is acknowledged; an exception, timeout or malformed receipt permits **zero** transport calls. `claim_dispatch` atomically appends one unique dispatch-intent fact before entry into `send_once`; it is not a provider acknowledgement. Both returned values must match the complete pending intent/start, including token count, original time reservation and canonical digest. A cross-execution/reference/digest/ordinal response fences this owner immediately.

`BoundaryResult` distinguishes facts about this live owner: `not_entered` means no transport call occurred and any committed admission received an acknowledged same-owner no-send fact; `commit_unknown` means reserve/claim acknowledgement or receipt validation failed, transport calls remain0 and durable hold/claim state is unknown; `send_unknown` means transport was entered exactly once and its outcome cannot establish even a complete closed observation; `response_closed` means one exact observation was appended with acknowledged receipt; `evidence_unacknowledged` means the owner retains one immutable append for explicit evidence-only replay. In the last case `observation` may contain the valid closed observation but is never a provider-final fact. Input/type/lifecycle refusal before reservation raises bounded `DelegationError`; it does not create a result with a fabricated request reference. `CommittedDispatchIntent.disposition='replay'` is an accounting observation only: the owner returns `commit_unknown`, fences and performs zero transport calls. Only `'claimed'` can precede the one live transport entry; its canonical dispatch-fact digest excludes `disposition`, so exact replay remains byte-identical.

The owner passes its one exact `threading.Event` to `send_once`. Transport may read/wait on it and must never clear/set it; only `request_cancel`/`close` set it. This Event is shared with E1b's HTTP owner, with no callback that can mint another deadline. E1a validates ports by their fixture contract; it cannot confine a malicious transport which mutates the Event or sends twice.

The `...` above are interface declarations, not implementation bodies or a promise of an already available transport. Tests implement the two exact ports locally. A real production port/transport, source verifier and token contract require later root approval; E1a is complete only at the software ordering/fixture level.

### 10.3 E1a state machine, crash semantics and facts

The owner has one lock, one cancellation Event, one monotonic origin and no worker queue. `dispatch` acquires the lock non-blocking; concurrent/reentrant dispatch refuses before minting an ordinal or calling `reserve`. It samples/validates the clock at every boundary; clock regression or invalid samples fence future egress. A request is never retried inside any owner method.

| Owner state / transition | Required operation and durable relationship | Result on uncertainty |
|---|---|---|
| `active → reserving` | Validate exact spec/start/current process, no pending fact, cancellation clear and time remaining. Freeze body SHA/size, owner request reference and next ordinal. | Invalid inputs cause no port/transport action. A previously cancelled, closed or fenced owner cannot reopen. |
| `reserving → admitted` | `ledger.reserve(intent)` commits one original physical hold; validate the exact returned receipt. Compute remaining execution time again after the call. | Lost admission acknowledgement returns `commit_unknown` and fences the owner. No send and no refund inference; an admission might already exist. No automatic reserve retry. |
| `admitted → no-send` | If the **same live owner** sees cancellation or deadline before entering transport, append `no_send` with its original identity and cumulative clock value. | Only an acknowledged no-send resolution can return request/token allowance. Missing/failed append keeps the durable hold. |
| `admitted → dispatch-claimed` | `ledger.claim_dispatch(admission)` commits unique `dispatch_intent` fact. Check cancellation/deadline again after acknowledgement. A returned `disposition='replay'` is never a send ticket. | A lost claim acknowledgement or replay returns `commit_unknown` and fences without calling transport; restart still cannot prove no-send or reuse the admission. |
| `dispatch-claimed → entered` | In the same locked call, set `transport_entered=True` **immediately before** exactly one `send_once` call; pass `min(execution_deadline_ns, now_ns + request_limit_ms * 1_000_000)`. | Any exception after this local transition is potentially sent, including DNS/TLS/error before headers. No no-send inference from exception class, status, missing ID or zero response bytes. |
| `entered → response-closed` | Port returns one exact bounded observation only after its owned response is closed; append `response_closed` with digest of status/end reason/body SHA/size. | This proves only the port observation. It is not provider terminal/final usage and releases no tokens. 3xx/4xx/5xx cause no redirect/retry. |
| `entered → unknown` | Exception, invalid/oversized observation, deadline/cancelled/body-limit, or clock violation appends `transport_unknown` with an allowlisted code; fence future dispatch and return `send_unknown` after its append acknowledgement. | All potentially spent token/request allocation remains held pending source-owned reconciliation. A close failure cannot become a successful terminal fact. |
| `any append → evidence-unacknowledged` | Retain the exact one pending fact in memory, fence egress and return `evidence_unacknowledged`; no new provider request occurs. | `flush_pending_fact()` may explicitly resend **only that immutable fact**. Original append replay must be zero delta. Process loss keeps the stored request unresolved; memory is not durable recovery proof. |
| `active/unknown → locally-closed` | `request_cancel` sets the Event and fences future starts; `close` waits for the in-flight locked call to return, then appends `local_egress_closed` once. It never resets the clock or sends. | This fact means no further calls through this owner, not process-tree stop, remote stop, final usage or global endpoint confinement. A stuck port cannot manufacture a close acknowledgement. |

The owner does not parse provider JSON/SSE, supply a hidden provider retry, return an open response iterator, refresh auth, or let a transport choose a new target. `SinglePhysicalTransport` must own one physical request and response through close; E1a's counting fixture proves this **fixture contract**, not the integrity of an arbitrary injected implementation. A fixture that makes two physical sends violates the port contract and is excluded from trusted composition; a returned boolean or class name cannot repair that violation.

E1a's `claim_dispatch` port produces the `dispatch_intent` fact and exact `CommittedDispatchIntent`; its canonical digest covers schema version and the execution/request/admission/dispatch-fact references. The owner appends only four `BoundaryFact.kind` values: `no_send`, `response_closed`, `transport_unknown`, `local_egress_closed`. For a request kind, `request_ref` and `admission_digest` are required and must match its admission. For `local_egress_closed` both are `None`. `no_send` is allowed only while this exact owner's `transport_entered` is false; it has `observation_digest=None` and an exact `cancelled_before_transport` or `deadline_before_transport` code. `response_closed` requires an observation digest and no error code. `transport_unknown` requires one of `transport_error`, `deadline`, `cancelled`, `body_limit`, `invalid_transport_observation`, `clock_invalid`; provider exception text is never stored. The close fact has neither observation digest nor code. Facts are canonical, immutable and at most16KiB each when encoded. A clock-invalid outcome cannot claim a new trustworthy cumulative duration: it repeats the last valid cumulative sample and records `clock_invalid`; C1 never interprets that fact as a complete active-time final.

An admission identity is durable idempotency metadata, **not a reusable send ticket**. `claim_dispatch` returns the original identity on exact replay for accounting recovery, but E1a never interprets replay as permission to send. It has no `resume`, `dispatch_existing`, `load_admission` or constructor that restarts an old owner clock. After process loss or uncertain commit, follow-up is read-only inspection/evidence reconciliation. Closing a socket or reading a final-looking response never changes this rule.

### 10.4 C1 original Task producers, consumers and exact transaction APIs

The following names are a concrete **later review contract**. They are not added by E1a. C1 methods are participants; only original Task/delegation transaction owners open/commit/rollback connections. No callback runs under T except fixed trusted repository code; no S acquisition, network, provider call, filesystem probe, caller transport or nested Task writer occurs inside T. Every mutating participant uses its own savepoint so that a caller catching a bounded exception cannot commit half a local hold, fact or descendant settlement.

```python
# hub/infrastructure/agent_delegation_execution_repository.py
class AgentDelegationExecutionRepository:
    def record_dispatch(self, connection, *, operation_ref: str,
                        actual_attempt_ref: str, lease_nonce_digest: str,
                        binding: ExecutionBinding, owner_instance_ref: str,
                        local_active_cap_ms: int) -> CommittedExecutionStart: ...
    def reserve_physical(self, connection, *, source: CurrentExecutionSource,
                         intent: PhysicalRequestIntent) -> CommittedPhysicalAdmission: ...
    def claim_physical_dispatch(self, connection, *, source: CurrentExecutionSource,
                               admission: CommittedPhysicalAdmission) -> CommittedDispatchIntent: ...
    def append_owner_fact(self, connection, *, source: RetainedExecutionSource,
                          fact: BoundaryFact) -> FactAppendReceipt: ...
    def append_provider_final(self, connection, *, source: ReconcilerExecutionSource,
                              fact: ProviderFinalFact) -> FactAppendReceipt: ...
    def append_execution_final(self, connection, *, source: RetainedExecutionSource,
                               fact: ExecutionFinalFact) -> FactAppendReceipt: ...
    def settle_from_original(self, connection, *, operation_ref: str
                             ) -> SettlementPlan | LegacyReleasedObservation: ...
```

`CurrentExecutionSource`, `RetainedExecutionSource` and `ReconcilerExecutionSource` are private, exact reader results from `hub/infrastructure/agent_delegation_execution_repository.py`; each carries `execution_ref`, full original `ExecutionBinding`, its digest, stored `owner_instance_ref`, stored nonce digest and an internal scope-lifetime identity. They have no public JSON parser, user constructor, boolean bypass or serializable authorization token. Every participant re-resolves their full original closure in the **same** T before mutation; exact class identity alone is insufficient.

`ProviderFinalFact` is an exact immutable canonical value containing `execution_ref`, `request_ref`, `admission_digest`, `fact_ref`, `provider_request_ref`, `provider_contract_digest`, `producer_ref`, `final_total_tokens: int` and `provider_disposition='terminal_final'`. It requires a reviewed provider-specific reconciler source; E1a and an arbitrary runner observation cannot create that authority. `ExecutionFinalFact` contains `execution_ref`, `binding_digest`, `owner_instance_ref`, `fact_ref`, `active_nanoseconds: int`, `local_state='stopped'` and a concrete `stop_proof_digest`. Its source must own the whole reviewed execution/process stop and complete cumulative active clock, not merely E1a transport close. Those source implementations do not yet exist; until separately reviewed, these append entry points are unavailable. No summary flag can substitute for them. A future qualified implementation must freeze `producer_ref` and `provider_contract_digest` as exact fields in its trusted adapter manifest; the original stored binding's adapter ref/revision/implementation digest must resolve that fixed manifest. This proposal installs no provider-manifest row or dynamic registration facility. An absent/mismatched manifest resolves no reconciler; its exact trusted composition file remains an E2 review prerequisite.

`LegacyReleasedObservation` contains only the original `operation_ref` and unchanged existing release `evidence_ref`; it has no synthetic execution binding, spend or settlement. `SettlementPlan` and all balanced receipt arithmetic remain the existing `hub.domain.delegation_execution` values. A C1 repository must not widen their semantics.

| Durable producer → concrete consumer | Transaction owner and exact closure |
|---|---|
| Future qualified original `SqliteTaskRepository.lease_task` branch → `record_dispatch` → execution row/time hold | Only after a separately approved concrete E2 implementation passes original account/profile/grant admission; after actual lease insert and before that **same T commit**. Verify operation child, original source attempt, actual dispatched attempt, lease task/machine/nonce and full binding; freeze owner instance/time allocation once. Any failure rolls back Task attempt, dispatch field, lease, audit and local hold together. Fixed denial means this branch is currently unreachable and not authorized by this proposal. |
| Future `TaskRunnerDelegationAdapter.reserve_physical` → existing `AgentDelegationRepository._runner_transaction` → `reserve_physical` | Call original `_authenticated_machine()` for each request; derive current source inside the original owned writer. Recheck live child Task/lease TTL, exact nonce, stored execution, original immutable scope/registration/account binding and current delegation ancestry before and after reserve. New reserve is forbidden after Task cancel, lease loss, owner close, owner-instance change, settled operation or current auth/grant failure. Commit before returning the admission to an owner. |
| Future `TaskRunnerDelegationAdapter.claim_physical_dispatch` → current-source transaction → `claim_physical_dispatch` | Recheck the same current source; admission must already be stored under it. Insert exactly one immutable `dispatch_intent`, without a new request/time hold. Return only after commit. A cancel between reserve and claim prevents claim; a cancel after claim cannot retract possible network activity and requires the trusted owner to fence itself. No distributed transaction is claimed. |
| Future `TaskRunnerDelegationAdapter.append_execution_fact` → new original `_retained_execution_transaction` → owner/final append and `settle_from_original` | Calls original runner credential verifier afresh, then opens one original T. Joins retained `leases.attempt_id` to stored execution/operation/child/scope/owner/machine and compares nonce using `hmac.compare_digest`. Stored actual attempt and complete retained nonce association must match even if Task state/current attempt/TTL changed. It never calls `_runner_source` or active grant admission to reinterpret a cancelled source as live. It authorizes only bounded facts for the stored attempt and identity, not new dispatch, delegation, Task result or control. |
| Future exact provider-specific reconciliation owner → `append_provider_final` → immutable request resolution | Original authenticated runner transport identity plus a separately reviewed Hub-owned producer/contract association must resolve `ReconcilerExecutionSource`. Request IDs/token counts from generic model output, existing display usage or current compatible parser are refused. There is no registered source today. |
| Accepted `no_send`/provider-final fact → private `_resolve_physical` → original child account | Re-read every original admission/dispatch/disposition fact. Insert one unique resolution; reduce its conservative local token/request hold once, add exact known local spend once. Missing/future/contradictory facts do not produce a resolution. `no_send` can resolve only from the same live owner before transport entry, never from a retained process restart. |
| Accepted execution-final/request resolutions/immediate-child settlements → `settle_from_original` → existing pure decision → settlement row/reservation CAS | Derive `ExecutionEvidence` from original rows only. Require all physical admissions resolved, trusted complete local stop/time, zero unsettled descendant holds and no incident. Same T transitions one original incoming reservation from held to settled and updates only its immediate parent's ledger once. No Task/result/event/control mutation. |

Proposed adapter signatures are exact internal methods `reserve_physical(intent, *, attempt_ref, nonce)`, `claim_physical_dispatch(admission, *, attempt_ref, nonce)` and `append_execution_fact(fact, *, attempt_ref, nonce)`. `intent`, `admission` and `fact` are the exact declared classes, not permissive dictionaries. They add no HTTP blueprint, runner capability or model tool. A future wire route/agent-runner integration must enumerate and review its own parser, payload limits, credentials, redaction, deadlines and original control owner first.

**Retained closure and cancellation:** credential revocation still prevents all ingress. Retained evidence may be accepted after grant revocation, cancellation or lease expiry because it cannot spend, delegate or restart; the stored original source and immutable operation remain its scope. Missing retained lease, nonce mismatch, changed task owner/machine, association conflict or orphan chain refuses. It does not silently fall back to a current attempt or new owner. Normal `RunnerService.result`/`complete_task` retain their original409 behavior after cancel; settlement evidence never rewrites Task state, current attempt, TTL, lease row, result row, audit or UI completion events. A once-settled operation accepts an authentic contradictory fact only as an incident and keeps the original immutable settlement/zero ledger delta.

**Connection ownership:** current-source/retained-source transactions use the original delegation `_OwnedConnection` owner token and main-path check. Future lease/complete participants are private fixed calls from the original Task writer and use its same-database transaction check, rather than forging `_delegation_owner`. In both cases require on-disk intended `main`, `foreign_keys=1`, exact row factory, live transaction, no ATTACH and strict installed schema/data closure. Execution SQL always qualifies `main.`. A clean execution-owned connection must have no TEMP objects; a lease-owned connection may have only the two exact original delivery TEMP tables with their original DDL and no views/triggers/other objects. Inspect TEMP only when `PRAGMA database_list` already contains it, avoiding lazy initialization. These checks validate storage participation, not caller authentication; original trusted call ownership remains required.

### 10.5 One original account: time, local requests and descendants

**Root-agreed time choice:** one execution reserves `L = ceil(local_active_cap_ms / 1000)` seconds **once at `record_dispatch`**, in the child's existing budget account. It cannot extend, renew, split into overlapping windows or reset after restart. The one local owner samples `origin_ns = monotonic_ns()` before its first admitted local work and fixes `execution_deadline_ns = origin_ns + cap_ms * 1_000_000`. The original adapter must eventually ensure that this origin covers **all** local execution/tool/parse/cleanup work; E1a alone covers only its own lifetime and is not that adapter. All reserve/claim waits, later sequential HTTP attempts, response reads/parse/close and shutdown consume the same allowance. No wall-clock or Hub receipt timestamp is subtracted to infer active time.

Local time hold continuously reduces the child's delegable balance, including during a provider wait and after cancellation with unknown stop. A descendant's requested seconds reserve similarly reduces that same balance before any child can act. Thus local time plus descendant time cannot be independently promised from the same seconds. A failed stop or unknown final interval retains the full original local time hold. The exact final clock is cumulative nanoseconds; convert **once** to milliseconds with `(active_ns + 999_999) // 1_000_000`, then use the existing pure settlement's `(ms + 999) // 1000`. This equals `ceil(active_ns / 1_000_000_000)` and does not charge each request/interval a separate rounded second. A genuine observed overrun is retained as an incident, never clamped back to the admission cap.

For every account `A` and dimension `d`:

```text
available[A,d] = limit[A,d] - held[A,d] - spent[A,d] >= 0
held[A,d] = local_unresolved[A,d] + sum(immediate outgoing held reservation[d])
spent[A,d] = local_known[A,d] + sum(immediate outgoing settled receipt.spent[d])
```

For tokens/requests, `local_unresolved` is the sum of all unresolved physical admissions' conservative token bounds and one request each. A final resolution exchanges that request's hold for its exact known usage, releasing only the proven remainder; no-send exchanges it for0/0. For seconds, `local_unresolved` is `L` until trusted execution final and final settlement; `local_known_seconds` is0 before that transition and the single cumulative ceil afterward. An unresolved request has no guessed local-known tokens. The incoming child reservation in its parent is the full original envelope until the child settles, regardless of the child's internal released capacity.

Both physical reserve and existing `_submit_task_in_transaction` must execute conditional account updates under the same original T and require sufficient availability on all affected dimensions. `record_dispatch` CASes local seconds before execution starts. A request admission CASes only tokens and requests, **not** an additional seconds slice. They cannot race into oversubscription. All row counts must be exactly1; arithmetic validates safe ranges before SQL. Under that same writer T, a new ordinal must equal `COALESCE(MAX(ordinal),0)+1` for its execution; the unique `(execution_ref,ordinal)` index bounds the read to at most4096 immutable requests. Exact replay validates the existing row before the next-ordinal rule; ordinal4096 has no successor. There is no mutable execution cursor, gap adoption or restart allowance.

Request resolution updates the child's account, not every ancestor. Final settlement converts/relinquishes the child's own local time hold, requires every outgoing reservation terminal, derives the child's total `spent`, then atomically reduces the immediate parent's full incoming held amount `R`, increments that parent's spent by the child's **total local+descendant** spend `S` and releases `R-S`. Ancestor final settlements subsequently fold their immediate children's totals once. Never add a grandchild again by recursively scanning all descendants into the same receipt. Trace child count is monotonic and is never decremented by release/settlement.

For a delegation-only root allowance, root-account limit is still the trusted delegation-only amount from the original initializer; ordinary parent execution is not smuggled into it as0 local spend. A full metered-root execution would need its own approved original association and envelope contract. C1 does not fabricate one.

### 10.6 Concrete C1 v2 ledger declarations and migration gate

This is the exact proposed row set for joint review: **five new tables**, the existing reservation table's v2 declaration, explicit canonical object/index/trigger enumeration and `agent_delegation_schema=2` / `agent_delegation_min_reader=2`. No cancel-intent table, scheduler cursor, second usage account or capability registry is installed. All columns named `_json` are canonical UTF-8 text without BOM, at most16KiB; all digest columns require64 lowercase hex. Metadata JSON contains only the exact declared facts/binding/receipt fields and hashes, never instruction, raw nonce, auth header, endpoint secret or response body.

The following SQL is the intended complete base-table declaration for review. Every integer column spells out its exact INTEGER/typeof/range CHECK. `created_at` is Hub exact epoch seconds for audit only and never an elapsed-time measurement. Primary/unique constraints create their ordinary SQLite autoindexes; those are also inspected through their table declarations. Every TEXT column requires exact Python `str`/canonical validation on write and installed read; these SQL declarations additionally enforce the stated digest/size/kind constraints. All foreign keys are immediate/default NO ACTION; no cascade deletes or `INSERT OR REPLACE` are permitted.

```sql
CREATE TABLE agent_delegation_executions (
  execution_ref TEXT PRIMARY KEY,
  operation_ref TEXT NOT NULL UNIQUE REFERENCES agent_delegations(operation_ref),
  child_task_ref TEXT NOT NULL UNIQUE REFERENCES tasks(task_id),
  attempt_ref TEXT NOT NULL UNIQUE REFERENCES leases(attempt_id),
  owner_id TEXT NOT NULL,
  owner_instance_ref TEXT NOT NULL,
  lease_nonce_digest TEXT NOT NULL CHECK(length(lease_nonce_digest)=64 AND lease_nonce_digest NOT GLOB '*[^0-9a-f]*'),
  binding_json TEXT NOT NULL CHECK(length(CAST(binding_json AS BLOB)) BETWEEN 1 AND 16384),
  binding_digest TEXT NOT NULL CHECK(length(binding_digest)=64 AND binding_digest NOT GLOB '*[^0-9a-f]*'),
  local_active_cap_ms INTEGER NOT NULL CHECK(typeof(local_active_cap_ms)='integer' AND local_active_cap_ms BETWEEN 1 AND 86400000),
  time_hold_seconds INTEGER NOT NULL CHECK(typeof(time_hold_seconds)='integer' AND time_hold_seconds=(local_active_cap_ms+999)/1000),
  time_reservation_ref TEXT NOT NULL UNIQUE,
  start_receipt_digest TEXT NOT NULL CHECK(length(start_receipt_digest)=64 AND start_receipt_digest NOT GLOB '*[^0-9a-f]*'),
  created_at INTEGER NOT NULL CHECK(typeof(created_at)='integer' AND created_at BETWEEN 0 AND 9007199254740991)
);
CREATE TABLE agent_delegation_physical_requests (
  execution_ref TEXT NOT NULL REFERENCES agent_delegation_executions(execution_ref),
  request_ref TEXT NOT NULL,
  ordinal INTEGER NOT NULL CHECK(typeof(ordinal)='integer' AND ordinal BETWEEN 1 AND 4096),
  intent_json TEXT NOT NULL CHECK(length(CAST(intent_json AS BLOB)) BETWEEN 1 AND 16384),
  intent_digest TEXT NOT NULL CHECK(length(intent_digest)=64 AND intent_digest NOT GLOB '*[^0-9a-f]*'),
  conservative_tokens INTEGER NOT NULL CHECK(typeof(conservative_tokens)='integer' AND conservative_tokens BETWEEN 1 AND 9007199254740991),
  request_limit_ms INTEGER NOT NULL CHECK(typeof(request_limit_ms)='integer' AND request_limit_ms BETWEEN 1 AND 86400000),
  admission_ref TEXT NOT NULL UNIQUE,
  admission_digest TEXT NOT NULL CHECK(length(admission_digest)=64 AND admission_digest NOT GLOB '*[^0-9a-f]*'),
  created_at INTEGER NOT NULL CHECK(typeof(created_at)='integer' AND created_at BETWEEN 0 AND 9007199254740991),
  PRIMARY KEY(execution_ref,request_ref), UNIQUE(execution_ref,ordinal)
);
CREATE TABLE agent_delegation_execution_facts (
  execution_ref TEXT NOT NULL REFERENCES agent_delegation_executions(execution_ref),
  fact_ref TEXT NOT NULL, request_ref TEXT,
  kind TEXT NOT NULL CHECK(kind IN ('dispatch_intent','no_send','response_closed','transport_unknown','local_egress_closed','provider_final','execution_final','incident')),
  source_ref TEXT NOT NULL,
  payload_json TEXT NOT NULL CHECK(length(CAST(payload_json AS BLOB)) BETWEEN 1 AND 16384),
  payload_digest TEXT NOT NULL CHECK(length(payload_digest)=64 AND payload_digest NOT GLOB '*[^0-9a-f]*'),
  created_at INTEGER NOT NULL CHECK(typeof(created_at)='integer' AND created_at BETWEEN 0 AND 9007199254740991),
  PRIMARY KEY(execution_ref,fact_ref),
  FOREIGN KEY(execution_ref,request_ref) REFERENCES agent_delegation_physical_requests(execution_ref,request_ref)
);
CREATE UNIQUE INDEX idx_agent_delegation_dispatch_once
  ON agent_delegation_execution_facts(execution_ref,request_ref) WHERE kind='dispatch_intent';
CREATE TABLE agent_delegation_request_resolutions (
  execution_ref TEXT NOT NULL, request_ref TEXT NOT NULL,
  resolution_ref TEXT NOT NULL UNIQUE,
  disposition TEXT NOT NULL CHECK(disposition IN ('no_send','provider_final')),
  tokens INTEGER NOT NULL CHECK(typeof(tokens)='integer' AND tokens BETWEEN 0 AND 9007199254740991),
  requests INTEGER NOT NULL CHECK(typeof(requests)='integer' AND requests BETWEEN 0 AND 1),
  evidence_fact_ref TEXT NOT NULL,
  closure_digest TEXT NOT NULL CHECK(length(closure_digest)=64 AND closure_digest NOT GLOB '*[^0-9a-f]*'),
  CHECK((disposition='no_send' AND tokens=0 AND requests=0) OR (disposition='provider_final' AND requests=1)),
  PRIMARY KEY(execution_ref,request_ref),
  FOREIGN KEY(execution_ref,request_ref) REFERENCES agent_delegation_physical_requests(execution_ref,request_ref),
  FOREIGN KEY(execution_ref,evidence_fact_ref) REFERENCES agent_delegation_execution_facts(execution_ref,fact_ref)
);
CREATE TABLE agent_delegation_execution_settlements (
  operation_ref TEXT PRIMARY KEY REFERENCES agent_delegations(operation_ref),
  execution_ref TEXT NOT NULL UNIQUE REFERENCES agent_delegation_executions(execution_ref),
  settlement_ref TEXT NOT NULL UNIQUE,
  evidence_ref TEXT NOT NULL,
  evidence_digest TEXT NOT NULL CHECK(length(evidence_digest)=64 AND evidence_digest NOT GLOB '*[^0-9a-f]*'),
  receipt_json TEXT NOT NULL CHECK(length(CAST(receipt_json AS BLOB)) BETWEEN 1 AND 16384),
  receipt_digest TEXT NOT NULL CHECK(length(receipt_digest)=64 AND receipt_digest NOT GLOB '*[^0-9a-f]*'),
  created_at INTEGER NOT NULL CHECK(typeof(created_at)='integer' AND created_at BETWEEN 0 AND 9007199254740991)
);
CREATE TABLE agent_delegation_reservations (
  operation_ref TEXT PRIMARY KEY REFERENCES agent_delegations(operation_ref),
  parent_task_ref TEXT NOT NULL REFERENCES agent_delegation_budget_accounts(task_ref),
  tokens INTEGER NOT NULL CHECK(typeof(tokens)='integer' AND tokens BETWEEN 0 AND 9007199254740991),
  requests INTEGER NOT NULL CHECK(typeof(requests)='integer' AND requests BETWEEN 0 AND 9007199254740991),
  seconds INTEGER NOT NULL CHECK(typeof(seconds)='integer' AND seconds BETWEEN 0 AND 9007199254740991),
  state TEXT NOT NULL CHECK(state IN ('held','released','settled')),
  evidence_ref TEXT,
  settlement_ref TEXT UNIQUE REFERENCES agent_delegation_execution_settlements(settlement_ref),
  CHECK((state='held' AND evidence_ref IS NULL AND settlement_ref IS NULL)
     OR (state='released' AND evidence_ref IS NOT NULL AND settlement_ref IS NULL)
     OR (state='settled' AND evidence_ref IS NOT NULL AND settlement_ref IS NOT NULL))
);
```

Migration order is exact: create the five new tables and explicit index above; create `agent_delegation_reservations_v2` with the displayed reservation declaration and only its table name changed; copy the exact eight v1 columns plus `NULL AS settlement_ref`; validate the complete copied rowset; drop only the original reservations table; rename the replacement to `agent_delegation_reservations`; create all ten triggers below; update the two markers; verify canonical schema/data and `foreign_key_check` before commit. Foreign keys remain ON throughout, the referenced original operation/account tables are never renamed, and no v1 table has an incoming FK to reservations. The settlement FK target therefore already exists at copy time; there is no circular FK. Use trusted individual `execute` statements in one original T, never `executescript`/implicit commit or `writable_schema`. Exact sequencing and the old-row copy must be covered by a real populated v1 fixture, not an empty schema test.

Each of the five new tables is immutable through these ten exact declarations, enumerated individually with the explicit index in the schema constants/inspector:

```sql
CREATE TRIGGER agent_delegation_executions_no_update BEFORE UPDATE ON agent_delegation_executions BEGIN SELECT RAISE(ABORT,'delegation_execution_immutable'); END;
CREATE TRIGGER agent_delegation_executions_no_delete BEFORE DELETE ON agent_delegation_executions BEGIN SELECT RAISE(ABORT,'delegation_execution_immutable'); END;
CREATE TRIGGER agent_delegation_physical_requests_no_update BEFORE UPDATE ON agent_delegation_physical_requests BEGIN SELECT RAISE(ABORT,'delegation_execution_immutable'); END;
CREATE TRIGGER agent_delegation_physical_requests_no_delete BEFORE DELETE ON agent_delegation_physical_requests BEGIN SELECT RAISE(ABORT,'delegation_execution_immutable'); END;
CREATE TRIGGER agent_delegation_execution_facts_no_update BEFORE UPDATE ON agent_delegation_execution_facts BEGIN SELECT RAISE(ABORT,'delegation_execution_immutable'); END;
CREATE TRIGGER agent_delegation_execution_facts_no_delete BEFORE DELETE ON agent_delegation_execution_facts BEGIN SELECT RAISE(ABORT,'delegation_execution_immutable'); END;
CREATE TRIGGER agent_delegation_request_resolutions_no_update BEFORE UPDATE ON agent_delegation_request_resolutions BEGIN SELECT RAISE(ABORT,'delegation_execution_immutable'); END;
CREATE TRIGGER agent_delegation_request_resolutions_no_delete BEFORE DELETE ON agent_delegation_request_resolutions BEGIN SELECT RAISE(ABORT,'delegation_execution_immutable'); END;
CREATE TRIGGER agent_delegation_execution_settlements_no_update BEFORE UPDATE ON agent_delegation_execution_settlements BEGIN SELECT RAISE(ABORT,'delegation_execution_immutable'); END;
CREATE TRIGGER agent_delegation_execution_settlements_no_delete BEFORE DELETE ON agent_delegation_execution_settlements BEGIN SELECT RAISE(ABORT,'delegation_execution_immutable'); END;
```

Existing accounts and original reservation state are the only mutable ledger projections. Inspector validates their derived closure; it must not accept a malicious trigger merely because its table name is allowed.

SQL CHECK/FK enforcement is necessary but insufficient: SQLite affinity can store a bool/float-looking caller value as an integer and cross-row facts require stronger invariants. Exact Python validation precedes every write; installed reader checks canonical JSON bytes/digests, source/operation/full binding, retained lease nonce digest, owner/trace/path/account, ordinal continuity, per-kind cardinality, fact reference closure, request timeout within execution cap, resolution usage within its conservative bound and every original account equation. A missing/extra reserved-prefix object/index/trigger, duplicate semantic final, unknown payload key or changed canonical scalar invalidates the execution store. No broad `agent_delegation_*` whitelist or automatic repair is allowed.

For deterministic identities, use `'adx_' + sha256(canonical(owner_id,operation_ref))` for execution, `'adp_' + sha256(canonical(execution_ref,request_ref))` for admission and the existing operation-stable `ExecutionSettlement.settlement_ref` for final settlement. Identical row references with identical canonical bytes replay with zero delta; changed bytes under the same reference return a bounded conflict. Distinct authentic conflicting evidence is appended as a separate incident fact before returning an incident receipt; it cannot disappear through an exception that rolls back the only evidence. Known overrun similarly appends the immutable original fact and incident, leaves resolution absent/holds intact and returns an incident receipt. Quarantine/alerting is a later consumer, not a second budget ledger.

**Producer/consumer coverage for every new table:** execution/start is written by original lease participant and read by all original source readers/E1 port; requests are written by `reserve_physical`, consumed by `claim_physical_dispatch`, append validation and `_resolve_physical`; facts are produced by claim/owner/provider/final append and consumed by resolution/aggregate derivation; resolutions are produced only by `_resolve_physical` and consumed by account-closure inspection/settlement; settlements are produced only by `settle_from_original` and consumed by parent-account closure, replay and original release exclusion. Do not install any subset as an independently claimed C1 milestone.

Migration has a separate explicit `migrate_execution(enabled=False, backup_root=None)` on the original delegation repository. Disabled validates any already-installed v1/v2 store without mutation; it never silently installs or downgrades. Enabled is eligible only for an exact complete initialized Task+G v1 store, and only in the root-approved consumed C1 delivery. Under original `BEGIN IMMEDIATE`, verify integrity/FK/current canonical row closure, take the same whole-TaskDB SHA/fsync/integrity/FK verified prebackup before the first DDL, copy every original reservation byte-for-byte with new `settlement_ref=NULL`, install all consumed objects, set both markers2, verify full closure, then commit. Preserve v1 released evidence and old held/dispatched rows exactly; no automatic adoption into execution rows. Any fault rolls back all DDL/data/markers and retains the verified backup. New Task startup accepts exact v1 or exact v2 even with gates off; old v1 readers continue rejecting v2. Restore is the verified prebackup, never marker editing or an automatic downgrade. This schema remains optional relative to the global Task schema version.

### 10.7 Exact file map and phased root review

| Review unit | Exact file map | Deliverable / approval boundary |
|---|---|---|
| **E1a candidate; two owned new files only** | Create `fleet_core/delegation_request_boundary.py`; create `tests/test_delegation_request_boundary.py` | All §10.2 values/ports, §10.3 owner state machine and deterministic no-network tests. No modification of `http_transport.py`, compatible/native provider, Task/G repository, schema, auth, routes, tools or composition. Root reviews this proposal before implementation authorization. |
| **E1b real shared HTTP seam; separate owner/review** | Modify only `fleet_core/http_transport.py` and `tests/test_provider_transport_boundaries.py`; own exact task plan `docs/superpowers/plans/2026-12-03-http-absolute-deadline.md` | Candidate signature `open_http_absolute(request: Request, *, absolute_deadline_ns: int, cancel_event: threading.Event \| None = None, use_proxy: bool = True, address_policy: AddressPolicy \| None = None) -> DeadlineResponse`. Preserve `open_http` callers. One absolute monotonic deadline covers resolver queue/DNS/connect/TLS/headers/body; the same cancellation Event interrupts the currently owned socket before or after headers. Cancellation/deadline cleanup owns timer/observer/socket through response close. Exact implementation details and real loopback/fake-socket RED matrix belong to that task plan; no provider/Hub glue or production qualification. |
| C1 candidate; not authorized | Create `hub/infrastructure/agent_delegation_execution_schema.py`, `hub/infrastructure/agent_delegation_execution_repository.py`, `tests/test_delegation_execution_repository.py`, `tests/test_delegation_execution_schema.py`; modify `hub/infrastructure/agent_delegation_schema.py`, `hub/infrastructure/agent_delegation_repository.py`, `hub/application/agent_delegation_service.py`, `hub/infrastructure/agent_delegation_runner_source.py`, `hub/infrastructure/task_repository.py`; extend `tests/test_agent_delegation_repository.py`, `tests/test_agent_delegation_service.py`, `tests/test_delegation_execution_admission.py`, `tests/test_task_database_initialization.py`, `tests/test_task_schema_migration.py` | One jointly consumed original-T ledger, authenticated current/retained entry points, all original account writers/readers and migration tests. Requires root's separate approval of actual production association/source producer and its fixed-call connection authority; no schema-only implementation or fixture positive lease bypass. |
| E2 concrete transport/provider/Task adapter; not authorized | Exact future shared candidates: `fleet_core/http_transport.py`, `tools/agent-runner.py`, new `tools/adapters/delegation_metered.py`; additional provider-specific reconciler/route/composition files require their own enumerated review | Prove absolute deadline/cancel/socket ownership, total input+output+hidden-token bound, authenticated final usage/terminal reconciliation, original Task process stop and deployed OS/endpoint assumptions. The current relative timeout is insufficient evidence. No exact supported provider/OS has been selected or verified. |

Root review sequence is deliberately staged:

1. **Design gate:** review exact values, commit-before-send order, fixed-deny boundary, no-send provenance and the one local-time hold. Approve or reject E1a's two files. This proposal run itself adds no implementation.
2. **E1a worker gate:** write the named RED tests first; run and preserve actual failure output, implement only the two files, then freeze exact bytes with test/Ruff/AST/encoding evidence. Root independently reads state transitions and reruns the bounded matrix. Fixture success remains fixture success.
3. **C1 producer/consumer gate:** root approves or defers the concrete original lease/source producer with its consumed ledger and original writer compatibility. If it is still unavailable, continue fixed denial and **do not install v2**. Agree the full C1 file map, migration manifest and fault hooks before any code.
4. **C1 integration gate:** verify populated v1 migration/backup/restore, two-connection conservation, append/settlement crash recovery, retained-source authentication and unchanged normal Task/cancel/result behavior. Commit ledger with all consumers as one reviewed delivery; no table-only checkpoint.
5. **E2 qualification gate:** independently verify selected real provider/OS/endpoint/process and original Task adapter evidence. Only a separate explicit root decision can add a trusted production implementation and replace fixed denial. Cancellation fanout, public tools, Q/native association and release remain separate scope.

### 10.8 Required RED tests and deterministic fault matrix

These are **planned failing cases**, not tests claimed to have been executed during this documentation task. Record exact observed RED output before any implementation; an import error alone proves only the initially missing module, not correctness of each ordering regression. Once the skeleton exists, each behavior test must fail for its intended assertion before its fix, then pass unchanged. Fixtures use no network/account/provider and never mutate the production implementation catalog.

E1a's exact test groups in `tests/test_delegation_request_boundary.py`:

| Planned test name / parametrization | Required failing observation before implementation and required final assertion |
|---|---|
| `test_reserve_and_claim_commit_before_one_transport_entry` | Fixture event trace must be exactly reserve-begin/commit, claim-begin/commit, send-once, close, append/commit; a premature send or two send calls fails. |
| `test_ambiguous_reserve_or_claim_ack_never_sends` (reserve/claim; before/after fixture commit) | Inject failure at each boundary; transport count stays0, committed rows/holds reflect actual fixture commit, owner fences and cannot dispatch/replay. |
| `test_receipt_mismatch_fences_before_send` (every identity/digest/count/time reference) | An exact class with changed nested binding field or count is still refused; no send and no receipt reconstruction from caller values. |
| `test_exact_values_revalidated_at_consumption` (bool/float/str+int subclasses/missing nested frozen slot/huge integer/custom equality) | Bounded `DelegationError`, no raw AttributeError/OverflowError/RecursionError, no port or transport side effect. |
| `test_cancel_or_deadline_before_transport_appends_no_send` (after reserve/after claim) | Same live owner with no transport entry records one no-send fact; append loss retains hold and cannot turn into a silent refund. |
| `test_every_entered_failure_is_unknown_and_never_retried` (DNS-like/TLS-like/write/read/status/EOF/malformed/oversize) | Exactly1 send, no second transport call, no no-send or terminal/zero-usage fact; redirect/status observations never loop. |
| `test_one_absolute_deadline_covers_ports_and_sequential_requests` | Fake clock advances during reserve/claim/send/close; each passed absolute deadline is at most the unchanged execution deadline. Dispatch after expiry has0 additional sends. |
| `test_one_cumulative_time_and_no_restart_allowance` | Millisecond/second boundaries0,1ns,999999999ns,1000000000ns,1000000001ns and multiple requests keep one origin; fork/clock regression/closed owner reject before reserve. No resume API exists. |
| `test_concurrent_and_reentrant_dispatch_refuse_before_reserve` | Barrier fixture blocks one call; contender/reentrant callback sees finite refusal, no new ordinal/reservation/physical call. |
| `test_unacknowledged_fact_only_allows_exact_fact_replay` | After send and failed append, new dispatch is fenced; explicit flush reuses the same fact ref/canonical bytes and makes0 provider calls. Changed replay bytes are conflict. |
| `test_close_only_fences_this_egress_owner` | Close waits for the owned call, is idempotent and never emits provider-final/execution-final/whole-process stop. Cancellation and close do not mint a new deadline. |
| `test_port_substitution_never_becomes_production_support` | No production registry/factory/capability flag exists; a deliberately replaying fixture is visibly nonconforming, not silently marked supported by matching receipt types. No dynamic import path is accepted. |

Suggested first executable tests must inspect event order and actual counts, rather than mirror private implementation methods:

```python
def test_reserve_and_claim_commit_before_one_transport_entry():
    boundary, ledger, transport, clock = fixture_boundary(cap_ms=1001)
    result = boundary.dispatch(fixture_spec(tokens=7, request_limit_ms=1000))
    assert ledger.events[:4] == [
        'reserve.begin', 'reserve.commit', 'claim.begin', 'claim.commit']
    assert transport.entry_count == 1
    assert transport.closed_count == 1
    assert result.disposition == 'response_closed'
    assert ledger.has_provider_final is False
    assert ledger.time_hold_seconds == 2

def test_ambiguous_claim_ack_never_sends():
    boundary, ledger, transport, clock = fixture_boundary(cap_ms=1001)
    ledger.fail_after_claim_commit = True
    result = boundary.dispatch(fixture_spec(tokens=7, request_limit_ms=1000))
  assert result.disposition == 'commit_unknown'
    assert transport.entry_count == 0
    assert ledger.unresolved_tokens == 7
    assert ledger.unresolved_requests == 1
    assert ledger.time_hold_seconds == 2
    assert boundary_is_fenced(boundary)
```

The helper names above are test-local fixture helpers, defined in the same test file; they create exact start/spec values, a fake monotonic clock, counting transport and in-memory port ledger with explicit before/after-commit hooks. No helper patches `task_dispatch_allowed` or supplies positive production capability. The second result's `commit_unknown` means the durable send intent may exist while local transport entry count remains0.

C1's future fault matrix must use real original SQLite Task/G stores and separate connections:

| Fault / race | Required durable assertion |
|---|---|
| Original lease after attempt rotation / dispatch field / lease insert / association / time CAS, each before commit | Every injected failure restores the complete original Task/lease/audit/G/account dump; no orphan execution/time hold. Test data may faithfully seed historical original rows, but never install a positive fixture permit. |
| Admission before/after request insert and account CAS; same intent retry; changed bytes under same ref | One atomic row/hold or none, exact replay0 delta, conflict no additional charge. Driver error after COMMIT is treated as unknown until read-only original receipt inspection. |
| Local physical request versus child/grandchild submit from another connection | The original account admits at most what fits including held local seconds; exact account equations hold after both orders. Root→child→grandchild final settlement never double-counts the grandchild. |
| Owner-local time cap1001ms; three successive request waits; descendant reserve contender | Local hold remains2 seconds throughout; no per-request second holds/refunds; final cumulative time ceil once; unknown final keeps2 held. |
| `response_closed` / missing raw usage / 200 error / missing DONE / cancelled transport / retained lease expiry | No provider-final resolution or0-token inference; original conservative hold remains. A current-only source cannot be forged from retained facts to dispatch. |
| Trusted exact no-send resolution / exact provider-final usage / overrun / contradictory final | Valid resolution has one conditional held→spent delta; unknown retains hold; overrun/conflict original fact+incident commit, no clamp/no resolution. Replays make0 delta. |
| Provider-final before dispatch intent; no-send from another owner/restarted process; missing retained lease; swapped machine/nonce/attempt | Bounded refusal or incident as applicable, never refund, no fallback to current Task or operator source. |
| Cancel before/after admission commit; cancel after claim; late exact final after Task cancelled/current attempt changes | Cancelled Task/attempt/lease/result/audit remain byte-for-byte unchanged by evidence append; ordinary completion stays409. Late authenticated retained evidence may settle known spend but never enable egress. |
| Final settlement before/after child local-time conversion / receipt insert / reservation CAS / parent account delta | One original T gives all-or-nothing balanced closure, unique receipt and exact replay. Authentic later contradiction appends incident without changing original settlement or a second delta. |
| v1 released/held/dispatched fixture, future/partial/extra object, invalid canonical scalar/trigger, disabled startup | Preserve legacy bytes/receipts, fail closed, no adopted association. Fresh old v1 code rejects installed marker2; new code validates complete installed closure even gate off. |
| Prebackup missing/full disk/SHA mismatch/FK failure; DDL at each statement; commit failure; restored backup | No DDL before verified whole TaskDB backup; every in-transaction failure preserves exact v1 DB, verified backup retained; restore independently opens/inspects original receipts and data. No downgrade by marker. |
| ATTACH, memory main, TEMP shadow or extra view/trigger, clean TEMP topology, caller-caught participant error | No unsafe SQL/write or implicit commit; exact legitimate lease TEMP schema remains compatible; clean connections keep database_list unchanged. Savepoint rollback leaves no partial state while caller retains outer transaction ownership. |

### 10.9 Verification commands and definition of this proposal's completion

After root approves **E1a only**, the worker first runs the focused command and captures actual RED output, then implements within the two-file map and runs the complete commands below. No counts are prescribed or claimed in advance. Use a fresh `--basetemp` for each independent root run; never overwrite unique RED evidence.

```bash
python3 -m pytest tests/test_delegation_request_boundary.py -q --tb=short
python3 -m pytest \
  tests/test_delegation_request_boundary.py \
  tests/test_delegation_execution.py \
  tests/test_delegation_execution_admission.py \
  tests/test_agent_delegation.py \
  tests/test_agent_delegation_repository.py \
  tests/test_agent_delegation_service.py \
  tests/test_task_store.py \
  tests/test_task_cancel_races.py \
  tests/test_task_schema_migration.py \
  tests/test_task_database_initialization.py \
  tests/test_provider_transport_boundaries.py \
  tests/test_provider_body_retries.py \
  tests/test_platform_provider.py \
  -q --tb=short
ruff check fleet_core/delegation_request_boundary.py tests/test_delegation_request_boundary.py
git diff --check -- fleet_core/delegation_request_boundary.py tests/test_delegation_request_boundary.py
```

AST parsing with `feature_version=(3, 10)`, UTF-8/no-BOM/final newline checks and exact two-file SHA freeze supplement those commands; they do not prove an actual Python3.10/Windows CI run. E1a no-network fixtures do not prove provider behavior, account policy, HTTP socket confinement, process-tree stop, OS scheduling deadlines or successful delegated execution. The future absolute HTTP deadline seam needs its own real transport tests and root approval; E1a cannot silently substitute the existing relative timeout and claim that gap closed.

This documentation task completes when §10's contract/type/state/file-map/row-consumer/RED coverage has been self-reviewed, this **one file's** scoped diff/encoding/local links are checked and its SHA is frozen for root. Production code, schema, tools, canonical four documents, credentials and provider/OS state remain untouched. Implementation starts only after root accepts this proposal and names the authorized slice.

### 10.10 E1a implementation evidence / 2026-12-03

Root approved the E1a two-file slice after reviewing §10.1–10.3. The implementation stayed within the exact map: `fleet_core/delegation_request_boundary.py` and `tests/test_delegation_request_boundary.py`; no production registry, Hub import, HTTP transport, provider, schema, route, auth or capability flag was added. `CommittedDispatchIntent.disposition` is now required and exact: `claimed` authorizes the single live transport entry; `replay` is an accounting observation that returns `commit_unknown`, permanently fences the owner and performs zero transport calls. Its canonical dispatch-fact digest excludes `disposition`, so exact replay bytes remain stable. The owner passes one `threading.Event` to the fixture transport, captures PID and one monotonic origin, checks process-local clock samples as non-negative int64, rejects regression/overflow, checks the nested start and spec at consumption, and retains failed append bytes for evidence-only flush. `close()` sets the same Event, waits for the in-flight owner lock, appends one local egress close fact and is idempotent after acknowledgement. The fixture has no resume/load-admission/production-support surface.

The first focused RED run was executed after the exact test file existed but before the owner state machine: `python3 -m pytest tests/test_delegation_request_boundary.py -q --tb=short` returned `96 failed, 1 passed in 4.90s`, with the intended `NotImplementedError('fixture_owner_not_implemented')` at the owner methods and malformed-input assertions exercising the value constructors. After the two-file implementation, the same command returned `100 passed in 0.19s`; `ruff check fleet_core/delegation_request_boundary.py tests/test_delegation_request_boundary.py` returned `All checks passed!`; `git diff --check -- fleet_core/delegation_request_boundary.py tests/test_delegation_request_boundary.py docs/superpowers/plans/2026-12-03-delegation-execution-budget.md` returned no output and exit0. The 100 tests include fixed-UUID claim replay/no-second-send, reserve/claim acknowledgement loss with zero sends and `commit_unknown`, every entered transport exception as `send_unknown`, same Event cancel/close, PID/fork fencing, monotonic regression/overflow, immutable pending bytes and close-ack replay, concurrent/reentrant refusal and no production factory/support flag. These are fixture results only and do not qualify `open_http`, a provider, a process tree or an OS scheduler.

Fresh UTF-8/no-BOM/final-newline/AST checks and SHA evidence after this implementation are recorded by root from the exact working tree. This section is evidence of the authorized E1a implementation only; C1 migration and E1b real HTTP transport remain separately owned and gated.

### 10.11 E1a independent-review repairs / 2026-12-03

Root authorized two bounded repairs after independent read-only review: control-class exceptions could leave an uncertain owner reusable, and cancellation could occur between the final Event check and the transport-entry marker. This repair changes only `fleet_core/delegation_request_boundary.py`, `tests/test_delegation_request_boundary.py` and this appended evidence section. Earlier sections remain historical records. The `evidence-driven-bugfix` workflow and its required symptom, failing-evidence, root-cause, minimal-fix, fresh-verification and truthful-completion references were read before implementation.

The parameterized regression matrix injects the exact original `KeyboardInterrupt` or `SystemExit` object before/after reserve, claim, transport, ordinary fact append, close append and pending flush (24 cases), and schedules both cancel-first/entry-first orders for both `request_cancel` and `close` (4 cases). Before implementation, the focused selection `python3 -m pytest tests/test_delegation_request_boundary.py -q --tb=short -k 'control_exception or one_linearization_order'` returned **24 failed, 4 passed, 100 deselected in 0.27s**. Reserve/claim/transport cases failed at the missing permanent fence; append/close cases failed because no pending fact survived; cancel-first cases observed `response_closed` instead of `not_entered`. The four existing flush cases already preserved their pending object. The retained actual failure log is `/tmp/agent-fleet-e1a-control-red2-20261203-queue-frontend.log`; an earlier run of the same new matrix is retained separately in `/tmp/agent-fleet-e1a-control-red-20261203-queue-frontend.log`.

The minimal owner repair fences on any escaping control exception and on any unexpected exception after the first port side effect begins, then propagates the original exception. Normal malformed pre-reservation input keeps its previous refusal semantics. Before invoking an append, the owner retains that exact immutable fact and canonical payload; ordinary append failure still returns the original unacknowledged result, while control exceptions propagate unchanged with the same pending evidence intact. Close and flush preserve that behavior, and successful close-flush remains idempotent. No `KeyboardInterrupt` or `SystemExit` is normalized into a successful result, silently swallowed or used to authorize another request.

A separate short `_entry_gate` coordinates `request_cancel`/`close` setting the original Event and permanent fence with dispatch's final cancellation check and `_entered` marker. Cancel-first records an acknowledged `no_send` without calling transport; entry-first releases the gate before calling transport and passes the exact same Event, which may already be set. No ledger, clock callback or transport call runs while this gate is held. The original dispatch lock, PID guard, concurrent/reentrant refusal and finite reentrant-close behavior remain. A control exit after transport entry fences the owner without fabricating a no-send, provider final or remote-stop fact; it is still not proof of transport closure, provider termination, process-tree stop or durable recovery.

Fresh verification after both repairs: the focused E1a command with `--basetemp=/tmp/agent-fleet-e1a-control-final-focused-20261203-queue-frontend` returned **128 passed in 0.18s**. The complete 13-module regression command from §10.9 with a separate fresh `--basetemp=/tmp/agent-fleet-e1a-control-broad-green-20261203-queue-frontend` returned **1040 passed in 24.87s**, zero failures/skips; its output is retained in the correspondingly named `.log`. `ruff check fleet_core/delegation_request_boundary.py tests/test_delegation_request_boundary.py` returned `All checks passed!`; both files decode as strict UTF-8 without BOM, end in a newline and parse with Python 3.10 grammar. These remain fixture/software tests, not a native Python 3.10 or Windows run, production registration, provider qualification or C1 settlement acceptance. HTTP transport and all production adapters remain outside this repair's file ownership.

The two Python files are frozen for root review at SHA-256 `928607b1974b1fb988fc73f51b34a64ddfd44bd789eb999358b119d3c09550fe` (`fleet_core/delegation_request_boundary.py`) and `48f98cce11e8338a5090dbdbe3fee1fc0729d1b9ddf694726204dffa6f50988e` (`tests/test_delegation_request_boundary.py`). No staging, commit, push, production capability change or canonical workbench-document edit was performed by this worker.

### 10.12 E1a owner-lock reentrant-close repair / 2026-12-03

Independent read-only review found one additional P2: `_dispatch_thread` fenced reentrant `close()` only during `dispatch`, but a ledger callback during `close` or `flush_pending_fact`, or the clock callback during `close`, could call `close()` on the same thread while `_lock` was already held. The nested close then waited forever on the non-reentrant primitive lock, preventing the outer close or pending evidence flush from completing. Root authorized a repair limited to the two E1a Python files and this appended evidence section. The `evidence-driven-bugfix` and `verification-before-completion` workflows and the required symptom, failing-evidence, minimal-fix, fresh-verification and truthful-completion references were read.

Three real regression tests cover close → append → close, close → clock → close, and pending flush → append → close/flush. Each invokes the actual callback through the owner in a daemon thread, waits at most350 ms for the original call, and reports a failed bounded wait. On the pre-fix primitive-lock implementation only, the test helper releases that one fixture lock and performs a second bounded join to clean up the blocked probe before asserting failure; it never leaves the expected deadlock hanging the test process. The first run against the unchanged §10.11 implementation returned **3 failed, 128 deselected in 1.19s**. After strengthening the final regression assertions, a read-only in-memory reconstruction of the exact §10.11 source (SHA-256 verified as `928607b1974b1fb988fc73f51b34a64ddfd44bd789eb999358b119d3c09550fe`, with no disk rollback) returned **3 failed, 128 deselected in 1.60s**, each explicitly at `reentrant callback exceeded the bounded owner wait`. All probe threads were joined after cleanup.

The minimal fix records `_lock_owner_thread` for every successful `_lock` acquisition, checks that identity before either nonblocking or blocking acquisition, and clears it through one release helper. Same-thread reentrant close/flush now raises `DelegationError('delegation_request_busy')` finitely; ordinary concurrent close still sets the original cancellation Event and waits for the owner, while dispatch/flush keep their existing nonblocking refusal. The existing `_dispatch_thread`, short entry gate, PID checks, control-exception fence/propagation, original clock and pending immutable evidence remain intact. The regressions also verify one acknowledged idempotent close, no extra transport call, and the identical pending object/canonical bytes across the explicit flush. The primitive lock was not changed to an `RLock`.

Fresh verification on the final two-file version:

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest -q -p no:cacheprovider \
  tests/test_delegation_request_boundary.py --tb=short
# 131 passed in 0.25s
PYTHONDONTWRITEBYTECODE=1 python3 -m pytest \
  tests/test_delegation_request_boundary.py \
  tests/test_delegation_execution.py \
  tests/test_delegation_execution_admission.py \
  tests/test_agent_delegation.py \
  tests/test_agent_delegation_repository.py \
  tests/test_agent_delegation_service.py \
  tests/test_task_store.py \
  tests/test_task_cancel_races.py \
  tests/test_task_schema_migration.py \
  tests/test_task_database_initialization.py \
  tests/test_provider_transport_boundaries.py \
  tests/test_provider_body_retries.py \
  tests/test_platform_provider.py \
  -q --tb=short -p no:cacheprovider \
  --basetemp=/tmp/agent-fleet-e1a-reentrant-final-green-20261203-queue-node
# 1043 passed in 24.15s; zero failures/skips
ruff check fleet_core/delegation_request_boundary.py tests/test_delegation_request_boundary.py
# All checks passed!
git diff --check -- fleet_core/delegation_request_boundary.py \
  tests/test_delegation_request_boundary.py \
  docs/superpowers/plans/2026-12-03-delegation-execution-budget.md
```

Both Python files pass `ast.parse(..., feature_version=(3, 10))` and strict UTF-8/no-BOM/final-newline checks. The appended plan has the same encoding/newline checks; the scoped diff check returns exit0 without output. Final SHA-256 values are `202b42204851c02667a30e191521e8d938e1f7ae500018bf68c8399eb77014d4` (`fleet_core/delegation_request_boundary.py`) and `7b8c37d975ddb5630795190d4441c12e00c03e3e41cac70e19f693fe9930c6ec` (`tests/test_delegation_request_boundary.py`). This is a fixture/software reliability repair; it creates no production composition, provider qualification, C1 settlement acceptance, native Python3.10/Windows result or capability registration. No staging, commit or push was performed.

### 10.13 Read-only authority observation seam / 2026-12-04

Root authorized a narrow G follow-up that keeps the implementation catalog empty and
leaves `AgentDelegationRepository.task_dispatch_allowed` fixed-deny. The owned files
are `hub/infrastructure/agent_delegation_repository.py` and
`tests/test_delegation_execution_admission.py`. The new frozen
`DispatchAuthorityObservation` is a bounded internal read DTO; it cannot represent
`execution_supported=True` or `dispatch_allowed=True`. `observe_task_dispatch_authority`
accepts only a caller-owned transaction on the original Task DB with exact main-path
binding, `foreign_keys=ON`, `query_only=ON`, no attached databases, an empty TEMP
catalog, autocommit isolation and a `sqlite3.Row` factory. It never commits, rolls
back, closes, changes pragmas, installs an authorizer, writes a lease/attempt/usage
row, or creates an execution association.

The reader re-reads the persisted Task row before interpreting the caller snapshot,
rejects forged or incomplete ordinary snapshots with `delegation_task_snapshot_changed`
or bounded validation errors, and checks stale owner/workspace scope, grant,
reservation, path, revision and child account through the existing
`_dispatch_admission`. Valid current G authority returns
`delegation_execution_unsupported`, `authority_valid=True`,
`execution_supported=False`, `dispatch_allowed=False` and retains the held reserve.
Historical dispatched attempts remain fixed-deny with their original attempt and
`dispatched_attempt_ref` visible; unknown terminal state is never converted to zero
usage or a release. Ordinary non-delegated Tasks remain denied by the observation
itself and cannot be promoted by a forged `delegation_` token.

The RED regression added a real connection with pre-transaction TEMP shadows for
`tasks` and `agent_delegations`; the reader initially reached the schema inspector
through the shadow and failed with `delegation_task_schema_required`. The minimal
repair rejects any nonempty TEMP catalog before schema inspection. The same test
records SQLite trace statements and verifies that only `SELECT`/`PRAGMA` statements
run, while the full persistent Task/G snapshot remains byte-for-byte unchanged.
Additional regressions cover caller transaction ownership, writable/foreign DB
handles, disabled foreign keys/query-only, attached databases, changed Task
snapshots, stale owner/workspace scope, historical dispatched-held rows, exact clock
validation, immutable DTO replay and no provider/lease/attempt/usage writes.

Fresh verification after the repair:

```text
python3 -m pytest tests/test_delegation_execution_admission.py \
  tests/test_agent_delegation_repository.py \
  tests/test_agent_delegation_service.py \
  tests/test_delegation_execution.py -q --tb=short
578 passed in 4.71s

ruff check --ignore I001 hub/infrastructure/agent_delegation_repository.py \
  tests/test_delegation_execution_admission.py
All checks passed!

python3 -m py_compile hub/infrastructure/agent_delegation_repository.py \
  tests/test_delegation_execution_admission.py
git diff --check
```

The two owned Python files and this plan section decode as strict UTF-8 without BOM,
end with a newline and do not add a provider registry, execution schema, positive
permit, scheduler, settlement writer, fake usage or production execution path. The
existing repository-wide import-order diagnostic in `agent_delegation_repository.py`
remains outside this seam; the scoped Ruff command above ignores only that preexisting
`I001` while checking all other diagnostics. No staging, commit, merge, push or
production deployment was performed.

### 10.14 Snapshot-mismatch reservation observation repair / 2026-12-04

The original mismatch path returned `reservation_held=False` unconditionally after
finding a linked `agent_delegations` row. That hid a persisted `held` reservation for
stale or forged delegated Task snapshots, even though the same observation preserved
the current stored attempt and dispatched-attempt references. Ordinary non-delegated
snapshot mismatches continue to report no operation and no reservation.

The minimal repair performs one read-only reservation-state lookup when a linked
delegation exists and reports `reservation_held=True` exactly when the persisted state
is `held`. It does not call a writer, release or charge the reservation, alter the
fixed-deny execution result, or change the ordinary Task branch. A regression now
covers stale-attempt and forged-token delegated snapshots, persisted `held` state,
attempt identity preservation, SELECT/PRAGMA-only trace and byte-for-byte no-write
behavior.

Fresh RED/GREEN verification for the focused regression:

```text
Before repair: 3 failed, 50 deselected; every delegated mismatch reported
reservation_held=False despite a persisted held reservation.
After repair: 3 passed, 50 deselected in 0.12s.
```

Full four-module delegation regression after repair:

```text
python3 -m pytest tests/test_delegation_execution_admission.py \
  tests/test_agent_delegation_repository.py \
  tests/test_agent_delegation_service.py \
  tests/test_delegation_execution.py -q --tb=short
580 passed in 4.34s
```

The scoped Ruff, `py_compile`, diff-check and strict UTF-8/no-BOM/final-newline
checks also pass after the repair. No staging, commit, merge, push or production
deployment was performed.

### 10.15 Original parent-cancel fanout and lifetime retry fence — 2026-12-05

The separately authorized Task D implementation, exact product lifecycle rule,
original T / Supervisor boundary, rollback and recovery limits, frozen file map,
RED evidence, fresh verification commands, and root-review checkpoint are recorded
in [2026-12-05-delegation-parent-cancel-fanout.md](2026-12-05-delegation-parent-cancel-fanout.md).
The final worker run passed 719 original G/Task/cancel cases and 286 adjacent
profile/account/auth/schema cases, with one preexisting browser-prerequisite skip.
Root independently accepted the implementation after reviewing the diff and rerunning
the two selections (719 passed in 11.15s; 286 passed, 1 skipped in 19.34s). This does not add Task C usage
settlement, provider termination evidence or a production adapter.
