# V1 Remote Fixed-test Zero-usage Proof Implementation Plan

> **For agentic workers:** Use subagent-driven development for the ownership slices below or execute them in order with review checkpoints. Root owns the original Workflow/Usage/Command authorities and release decision; do not stage or commit this plan's implementation work without Root review.

**Goal:** Settle the original v1 Workflow budget to exact zero provider tokens and requests only when its original fixed-test command carries a complete, authenticated, resource-closed terminal proof; all missing, conflicting, or uncertain evidence remains reserved or unknown.

**Architecture:** Keep `platform_usage_events` as the only provider usage ledger and keep `platform_commands.result` as the original authenticated Node receipt authority. Add a versioned typed terminal proof to the existing fixed-test result, have the original Hub receipt path validate and persist it, and let the original `WorkflowBudgetRepository` derive `WorkflowUsage(0, 0, complete=True)` only from the exact command/run/dispatch/capability/source closure. Do not create provider events, a second ledger, an alternate scheduler, or a shortcut based on Run counters.

**Tech Stack:** Python 3.10+, existing canonical JSON/codec contracts, Hub and Node SQLite repositories, signed Platform Commands and Node credentials, Linux Node sandbox launcher, pytest.

## Current implementation status — 2026-12-04

The positive settlement architecture below remains a target design, not the current runtime behavior. The pure proof DTO/verifier and schema-2 result adapter are present as isolated core building blocks; neither is consumed by the original authenticated receipt writer, `WorkflowBudgetRepository`, NodeJournal, or an execution registration. The read-only candidate in `hub/infrastructure/workflow_fixed_test_usage.py` returns `None` for every evidence shape, including rows containing its illustrative future marker. No marker can produce `WorkflowUsage(0, 0, complete=True)` today. Ordinary missing usage remains unknown, and the fixed-test provider-admission denial described later is a separate safety boundary, not zero settlement.

The DAG request/result contracts were frozen in `73710d89`; their exact schema-2 request includes `node_id`. A signed request refusal consumer (`ef3607e8`) and atomic NodeJournal identity association (`94e0fa3e`) now exist, while no DAG admission, positive Node execution, authenticated result/proof writer, or budget projector consumes them. Identity association does not supply physical sandbox authority. The Linux cgroup controller plan is a process-domain implementation slice only: it does not supply namespace, network, source-tree, or full-resource qualification and does not enable a gate.

The latest recorded production release blocker remains based on a read-only AWS inspection, not a current capacity measurement. The exact observed values and rollback-preservation constraints are recorded in [delivery](../../development/agent-workbench/delivery.md#6-发布回滚与运维交接) and [references](../../development/agent-workbench/references.md#2026-12-04-只读发布与沙箱边界). No release or rollback bypass is authorized by this plan.

## Global Constraints

- Implement only on `codex/tarobird-deep-development`; preserve the protected main worktree and unrelated dirty files.
- All code, tests, and documents use UTF-8 without BOM.
- Missing usage events, Run counters containing zero, a terminal Run/Command string, a report, a timeout, an expired lease, or a successful HTTP receipt are not zero-usage or stop proofs by themselves.
- `settled(0,0)` describes Fleet provider token/request counters only; it does not describe CPU, wall time, storage, bandwidth, third-party APIs, or other financial costs.
- “No provider” means no invocation of Fleet's configured model-provider path. Source-controlled pytest code could still attempt arbitrary network access unless the registered Linux sandbox physically denies it; the proof must pin and verify that sandbox policy before claiming that broader boundary.
- The current `SandboxPolicy.network_enabled=False` default is not enforcement: `SandboxBackend.execute` does not consume it. Do not use that field as evidence of network isolation.
- Unknown, conflicting, incomplete, restored-without-reconciliation, or late contradictory evidence fails closed and retains budget/capability occupancy. Do not replay a manual-only test command to manufacture proof.
- Keep the original `WorkflowDispatchService`, `CommandRepository`, `CommandDeliveryService`, `NodeJournal`, `Run` lease, cancellation, budget, and backup authorities. No unused type-only slice may be called a delivered feature.
- Do not download software or binary packages. This plan requires a real Linux qualification run; if the approved Node/launcher is unavailable, keep the positive proof consumer disabled and record the blocker rather than substituting a fixture.

## Audited Source Facts and Baseline

| Source | Current fact | Consequence |
|---|---|---|
| `hub/infrastructure/workflow_budget.py::ledger_usage` | Returns `None` when there are no `platform_usage_events`; `_project` maps a terminal child with no complete usage to `unknown`. | This conservative behavior is correct for ordinary provider Runs and must remain the fallback. |
| `hub/application/run_worker_service.py` fixed-test branch | Calls the fixed-test service and passes zero counters to `_finish`; the resulting `runs.usage_*` values are not Usage ledger events. | These Run columns cannot be consumed as proof by the Workflow budget projector. |
| `hub/application/remote_workflow_test_execution.py::execute` | Enqueues one `manual_only` command, waits for the receipt, strictly decodes the fixed report, then publishes it; after enqueue, errors are uncertain. | Existing exact command identity and terminal receipt are available, but the decoded report has no provider or resource-stop proof. |
| `tools/platform/workflow_remote_test.py::NodeRemoteTestExecutor` | Verifies the signed fixed action, capability, target Node, recipe, input/binding digests, received source and report; returns the encoded report. | The result closes report/source identity, not process-scope cleanup or physical network confinement. |
| `fleet_core/workflow/remote_test_codec.py::RemoteTestResult` | Strict result fields include recipe, executor, exit status, report/JUnit/environment bytes and hashes. No terminal proof is represented. | Extend this codec with one bounded, versioned proof field; reject unknown/malformed proof shapes. |
| `fleet_core/workflow/validators.py::FixedTestRunner` and `fleet_core/backends/sandbox.py::SandboxBackend` | The fixed recipe is pinned; environment records OS/runtime/backend/recipe and launcher digests. `run_bounded` reaps the owned group, but successful return does not persist a proof that all descendants/resources are gone. The sandbox `network_enabled` option is not consumed. | A successful test report cannot prove scope closure or network denial; these require a trusted Node sandbox qualification and a terminal resource receipt. |
| `tools/platform/journal.py::NodeJournal` | Persists command id, state, result, update time, `receipt_pending`, and worker id. Redelivery of `running` becomes `unknown`; terminal receipt replay does not execute the test again. | Persist the proof inside the same journaled result, and preserve the no-replay rule. The schema-2 side association now pins boot/context/resource/qualification identity (`94e0fa3e`), but does not prove physical pin or terminal closure; its receipt-outbox integrity is being hardened separately. |
| `hub/infrastructure/command_repository.py::record_receipt` | Validates terminal command transition, current lease, owner/Node scope, and Node credential at the original writer, then persists `platform_commands.result`; terminal state is immutable. | Validate proof-command equivalence under this writer before accepting it; never trust a proof detached from the original authenticated receipt. |
| `hub/infrastructure/capability_dispatch.py::pinned_dispatch` and `_run_configuration` | Re-read the original workflow dispatch, Run, fixed action, current capability binding, requirements, input identity, and registered target. `TargetBinding` pins offer/policy/input/requirements digests but not an explicit Node boot id. | Reuse original pinned capability/run checks; add any boot/qualification identity needed to the original durable binding rather than treating a present-day Node offer as historical proof. |
| `hub/infrastructure/platform_db_runs.py::_workflow_test_completed` | Validates a persisted, scoped test operation for a late Run-cancel race; it is not a Usage or resource-stop proof. | Do not reuse its boolean as terminal no-provider proof. |
| `hub/infrastructure/platform_backup.py::_workflow_contract` | Validates existing command, workflow, artifact and prepared-only closures; it does not understand a future v1 terminal proof. | Extend backup inspection to reject malformed/dangling proofs and preserve exact command/run/dispatch/source closure before settlement can be trusted after restore. |
| `hub/infrastructure/workflow_fixed_test_usage.py::verified_v1_fixed_test_usage` | Read-only candidate validates a narrowly shaped v1 completion path but intentionally returns `None` even when that path is structurally eligible. | It is not a future-marker-to-zero reader. Keep the original budget unknown until an authenticated proof consumer is wired into the original receipt writer/projector and qualified. |

A local integration probe on the current branch completed one fixed remote test and observed: Run `succeeded` with `usage_total_tokens=0` and `usage_provider_requests=0`; remote command `succeeded`; zero usage events; fixed-test budget `('unknown', None, None)`; and result fields limited to report/JUnit/environment/recipe fields with no terminal proof. Focused existing regression command:

```sh
<primary-worktree>/.venv/bin/python -m pytest \
  tests/test_workflow_budget.py::test_missing_usage_is_unknown_instead_of_zero_cost \
  tests/test_workflow_budget.py::test_missing_provider_usage_keeps_reservation_even_if_ledger_normalizes_zero \
  tests/test_remote_workflow_test_execution.py::test_remote_report_uses_original_received_revision_and_hub_publication \
  tests/test_remote_workflow_test_execution.py::test_unconfirmed_remote_execution_preserves_unknown_reservation \
  tests/test_remote_workflow_test_execution.py::test_terminal_command_receipt_is_recovered_without_replaying_node -q
```

Observed output: `10 passed in 5.86s`. This confirms the existing unknown/no-replay boundary; it does not validate the proposed positive proof.

## Proof Contract to Freeze in Task 1

The proof is an authenticated Node claim about a completed registered sandbox invocation. It is not cryptographic remote attestation. Hub accepts it only from the current authenticated Node command receipt and only when every value matches original durable Hub facts plus a trusted, previously qualified Linux sandbox profile.

Use one exact nested object in `RemoteTestResult` named `terminal_proof`:

```json
{
  "schema_version": 1,
  "proof_type": "fixed_test_terminal_no_provider",
  "command_id": "workflow-test-0000000000000000000000000000000000000000000000000000000000000000",
  "args_hash": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "workflow_id": "workflow-a",
  "step_key": "test",
  "generation": 1,
  "dispatch_token": "0000000000000000000000000000000000000000000000000000000000000000",
  "run_id": "wf-run-0000000000000000000000000000000000000000000000000000000000000000",
  "node_id": "node-a",
  "node_boot_id": "boot-a",
  "worker_id": "node-worker",
  "input_digest": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
  "binding_digest": "cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc",
  "source_revision_digest": "dddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddd",
  "subject_digest": "eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee",
  "recipe_id": "coding-delivery-tests",
  "recipe_revision": 1,
  "report_hash": "ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff",
  "junit_sha256": "1111111111111111111111111111111111111111111111111111111111111111",
  "sandbox_profile_digest": "2222222222222222222222222222222222222222222222222222222222222222",
  "sandbox_scope_id": "fixed-test-scope-0001",
  "sandbox_terminal_digest": "3333333333333333333333333333333333333333333333333333333333333333",
  "network_policy_digest": "4444444444444444444444444444444444444444444444444444444444444444"
}
```

The JSON is a shape example; the repeated hashes are illustrative canonical lowercase digests and must be recomputed from the actual pinned facts in tests and runtime.

The contract rules are:

- All ids, generation, token, hashes, recipe and source fields must equal the exact command, pinned Run configuration, `pinned_dispatch`, `RemoteTestRequest`, decoded `RemoteTestResult`, receive receipt, and registered recipe. The proof cannot choose its own expected subject.
- `args_hash` is the original `platform_commands.args_hash` for the signed command including Hub-prepared capability context. The Node computes it from the received command; Hub independently compares it with the stored command row.
- `node_boot_id` is pinned by the original capability admission/command binding and compared with the authenticated Node terminal receipt. The current `TargetBinding` has no explicit boot id; add a durable same-authority pin or versioned capability binding field before accepting this proof. A present-day offer is not a substitute for the admission-time boot.
- The sandbox runtime issues `sandbox_terminal_digest` only after the fixed runner exits, its full process/resource scope is empty and closed, and the registered launcher confirms required resource cleanup. A `succeeded` state, leader exit code, timeout/cancel request, or Node-authored `scope_closed=true` without a trusted runtime-generated closure digest is insufficient.
- The `network_policy_digest` must resolve to a qualified profile that denies test-originated network access and strips provider credentials from the sandbox. The Hub derives that this exact registered action has no Fleet provider adapter; the Node must not supply zero counters as authority.
- Provider proof is derived as `WorkflowUsage(tokens=0, requests=0, complete=True)` only after the above checks and after confirming no Usage reservations/events exist for the exact child Run. If any event or pending provider reservation exists, zero proof conflicts and must not settle zero; preserve evidence and require reconciliation.
- A malformed, absent, stale, cross-owner, cross-workflow, cross-run, cross-token, different command args hash, wrong source, wrong Node/boot, report mismatch, incomplete JUnit, truncation, unknown result, nonterminal command, unqualified profile, live resource, missing or invalid backup closure never proves zero.

The result remains inside the existing `platform_commands.result` and NodeJournal result; no second proof ledger/table is planned. The original Hub receipt writer validates/persists it, the original Usage-backed Workflow projector consumes it, and the backup reader independently validates the same command closure. Any later schema marker or original binding extension must be additive and explicit, with exact reader compatibility tests.

## File Ownership and Dependency Order

| Owner | Files | Responsibility |
|---|---|---|
| Root | `hub/infrastructure/workflow_budget.py`, `hub/application/workflow_budget.py`, `hub/infrastructure/command_repository.py`, `hub/infrastructure/platform_backup.py`, `hub/infrastructure/workflow_schema.py` or a separately versioned additive capability schema, `tests/test_workflow_budget.py`, `tests/test_remote_workflow_test_execution.py`, `tests/test_platform_backup.py`, authoritative workbench evidence/index | Original command proof acceptance, atomic budget projection, contradiction behavior, explicit reader/backup closure, migration/rollback and release gate. |
| Protocol worker | `fleet_core/remote_workflow_test.py`, `fleet_core/workflow/remote_test_codec.py`, new `fleet_core/workflow/fixed_test_terminal_proof.py`, `tests/test_remote_workflow_test_contract.py` | Immutable strict proof DTO, exact fields, canonical limits, malformed/unknown-field rejection and codec compatibility. No persistence or authorization. |
| Node worker | `tools/platform/workflow_remote_test.py`, `tools/platform/node_executor.py`, `tools/platform/journal.py`, Node composition in `tools/platform/node_runtime.py`, `fleet_core/backends/sandbox.py`, new `tools/platform/workflow_sandbox_qualification.py`, Node tests | Obtain pinned qualification, execute exact recipe in qualified scope, close and verify full resource scope, persist proof in the original NodeJournal terminal result, replay the same proof without rerunning. |
| Delivery/identity worker | `hub/application/remote_workflow_test_execution.py`, `hub/infrastructure/capability_dispatch.py`, relevant capability schema/repository files, `hub/domain/capability.py`, `hub/infrastructure/platform_db_runs.py`, tests for receipt identity/late cancel | Bind the admission-time Node boot and qualification digests, pass strict terminal proof through the existing remote-test decode path, preserve Run cancel behavior without turning its boolean into Usage authority. |
| Root integration | `tests/test_remote_workflow_test_execution.py`, `tests/test_workflow_budget.py`, `tests/test_platform_backup.py`, `tests/test_workflow_schema_migration.py`, new real Linux qualification test | Exercise one exact original Run→Command→NodeJournal→receipt→report→proof→budget→backup chain and all uncertain boundaries. |

The immediate safety slice evaluated at the end of this plan can deny original provider admission for fixed-test Runs without settling any budget. Positive zero settlement follows sequential dependencies: Task 1 freezes the contract and exact schema/version route; Task 2 adds RED tests and typed codec; Task 3 obtains trusted resource closure and profile pin on Node; Task 4 consumes authenticated receipts in the original Hub and Usage projector; Task 5 closes reader/backup/restore; Task 6 performs the real Linux release qualification. Do not implement the positive budget consumer before Tasks 1–3 provide a proof no caller can fabricate from report fields alone.

## Task 1: Freeze Existing Authority and Proof Identity

**Files:** this plan; Root reviews all exact wire/schema decisions before shared source changes.

- [ ] Confirm exact v1 step key and recipe/action/command/run identity from `RegisteredRunTarget`, `RemoteTestRequest`, `remote_test_command_id`, `remote_test_executor_id`, `PlatformCommand`, `pinned_dispatch`, and `workflow_operations` for each allowed workflow template. Do not hardcode `step_key='test'` until the route's immutable declaration proves it.
- [ ] Freeze whether the explicit Node boot/qualification digest belongs in a versioned capability binding snapshot or an additive Node execution qualification record. It must be captured during original admission and retained with the command/run; `TargetBinding` alone currently contains only offer/policy/input/requirements digests.
- [ ] Add contract tests for exact canonical proof serialization, maximum result size, all field types/ranges, no bool-as-int, lowercase digest syntax, no unknown or missing fields, and `RemoteTestResult` schema compatibility.
- [ ] Re-run the five-command baseline above after the contract tests are added. Record the failing positive assertion as the expected RED: current complete remote test still projects `('unknown', None, None)` and its result has no `terminal_proof`.
- [ ] Record the independent network boundary: prove the actual launcher uses a network-denying namespace and strips secrets, or keep the proof capability unavailable. Do not infer enforcement from `SandboxPolicy.network_enabled`.

## Task 2: Add Regression Matrix and Strict Typed Codec

**Files:** `fleet_core/remote_workflow_test.py`, `fleet_core/workflow/remote_test_codec.py`, `fleet_core/workflow/fixed_test_terminal_proof.py`, `tests/test_remote_workflow_test_contract.py`.

- [ ] Add the immutable `FixedTestTerminalProof` DTO with exactly the fields frozen above; enforce canonical integer/string/hash bounds and the existing command-result size limit.
- [ ] Extend `RemoteTestResult` encoding/decoding with a new result schema version 2 containing the required proof for newly qualified remote execution. Retain exact schema version 1 decoding through an explicit legacy reader path which yields `terminal_proof=None`; do not silently add fields to version 1 or promote its receipts to zero settlement. Advertise version 2 only through a separately registered capability/output-schema revision whose Node implementation has passed qualification.
- [ ] Add parameterized rejection tests for proof schema version, command id, args hash, token, generation, Run, Node, boot id, input/binding digest, source revision, subject, recipe, report/JUnit digest, launcher profile, network policy and terminal digest mismatch.
- [ ] Add tests proving a valid test report and `passed=true` with missing proof cannot be treated as provider-free terminal evidence; report status and test verdict are independent from budget proof.
- [ ] Run `pytest tests/test_remote_workflow_test_contract.py tests/test_remote_workflow_test_execution.py -q`; before Task 3 supplies a real closure proof, positive runtime integration stays expected-red and no execution registration is enabled.

## Task 3: Qualify and Prove the Node Resource Scope

**Files:** `tools/platform/workflow_remote_test.py`, `tools/platform/node_executor.py`, `tools/platform/journal.py`, `tools/platform/node_runtime.py`, `fleet_core/backends/sandbox.py`, `tools/platform/workflow_sandbox_qualification.py`, new Node sandbox tests.

- [ ] Pin an administrator-managed Linux sandbox profile digest and network-deny policy to the original Node/capability admission. Reject missing profile, non-Linux Node, fixture launcher, stale boot identity, and profile changes before enqueue/claim.
- [ ] Give each command one unique process/resource scope. The sandbox adapter—not the pytest process or caller—must report process-group/container exit, descendant count zero, scope destruction and network policy identity after cleanup. Require bounded cleanup deadline; inability to confirm cleanup returns `unknown` and emits no zero-proof object.
- [ ] Ensure all environment passed to pytest is an allowlist without model/provider secrets; validate the launcher itself and deny network at the kernel namespace/firewall boundary. `network_enabled=False` alone is not acceptable evidence.
- [ ] Create `FixedTestTerminalProof` only after successful terminal report validation and the original resource-scope close callback. Include the exact Hub-prepared command `args_hash`, admission-time boot/profile pins and report hashes. The fixed test executor has no provider API; the Hub derives this route fact instead of trusting a Node counter.
- [ ] Persist the entire proof inside `NodeJournal.result` atomically with terminal state. Test crash before `finish`, crash after `finish` before receipt ack, duplicate receipt, worker restart, Node boot change, and late executor completion after a journal transition to unknown. Never re-run the manual-only command to recreate proof.
- [ ] Add Linux tests using the actual qualified launcher to attempt a child process, a detached descendant, a network socket, a credential/environment read and a cancellation race. A fixture launcher proves plumbing only. If no approved physical Node is available, keep positive proof production disabled and this task incomplete.

## Task 4: Validate the Original Authenticated Receipt and Project the Original Budget

**Files:** `hub/infrastructure/command_repository.py`, `hub/application/remote_workflow_test_execution.py`, `hub/infrastructure/workflow_budget.py`, `hub/application/workflow_budget.py`, `hub/infrastructure/capability_dispatch.py`, `tests/test_remote_workflow_test_execution.py`, `tests/test_workflow_budget.py`.

- [ ] In `CommandRepository.record_receipt`, validate the proof against the current leased Node worker, owner, node id and credential; stored command id/action/retry class/run/target/args hash; pinned capability binding; exact workflow dispatch/generation/source; and the complete result digest. Perform this within the original receipt transaction before setting the terminal command status.
- [ ] Preserve strict outer `remote_test_execution.py` result validation and return a typed proof through the existing `WorkflowTestResult` path. The command row remains the idempotent authority; report publication retries never repeat Node execution.
- [ ] In the original `WorkflowBudgetRepository._project` transaction, accept zero only when the exact child is a registered remote fixed-test Run; original command is terminal `succeeded`; stored authenticated proof passes the same bounded validator; Node resource scope and profile are closed and pinned; proof and full report/source identities agree; and there are no provider Usage events or pending reservations for that Run.
- [ ] Derive `(tokens, requests)=(0,0)` in Hub code. Do not write synthetic `platform_usage_events`; do not trust Run usage counters; do not consume a Node-supplied numeric usage field.
- [ ] If a provider event, pending provider reservation, partial/malformed proof, conflicting second receipt, unexpected provider/model configuration, report truncation or contradictory late evidence exists, preserve original evidence and refuse zero settlement. Tests must assert `unknown`/held state or a bounded conflict error with transaction rollback.
- [ ] Keep ordinary provider-backed Runs unchanged: missing/incomplete ledger events continue to produce unknown and retain usage reservations.
- [ ] Run the complete focused matrix: `tests/test_workflow_budget.py tests/test_remote_workflow_test_execution.py tests/test_workflow_dispatch.py tests/test_workflow_coordinator.py tests/test_capability_router.py tests/test_command_repository.py -q`.

## Task 5: Close Schema Reader, Backup, Restore and Recovery

**Files:** `hub/infrastructure/workflow_schema.py` or a separately named additive execution-proof schema module; `hub/infrastructure/platform_backup.py`; command/workflow/capability snapshot validators; migration/backup tests.

- [ ] Choose a version discriminator that does not collide with reader20 preparation, reader21 DAG execution plans, or capability schema1. Document the exact marker and safe older-reader behavior before migration. A future reader that does not understand the proof must conservatively leave budget unknown; it must never reinterpret proof bytes as ordinary report data.
- [ ] Validate every persisted proof against its exact command/run/dispatch/capability/source/report closure during backup inspection; reject duplicate or dangling proof, bad profile digest, mismatched child identity, missing source bundle or nonterminal/mismatched command.
- [ ] Preserve full proof, Node terminal result, command row, run, capability pin, source ArtifactStore item, report/JUnit artifacts, usage events/reservations and historical budget rows in the same tested backup closure.
- [ ] Restore remains frozen and never starts or repeats the test. Reconcile against the original terminal receipt and a currently valid administrative sandbox registration before releasing any live capability/resource occupancy.
- [ ] Test old prepared-only reader20 snapshots; older v1 databases with legacy no-proof test receipts; valid proof backups; missing proof; malformed proof; command deleted; source artifact missing; run/dispatch mismatch; frozen restore; encrypted and plaintext backup pairs. Existing reader20 prepared-only invariants must remain intact.
- [ ] Run relevant schema, migration, capability, backup, artifact-retention and workflow restore tests. Record any command/result retention dependency so `platform_retention.py` cannot prune a command still needed by a proof, active reservation or recovery.

## Task 6: Root Integrated Release Qualification

**Files:** integration tests and this plan's evidence section.

- [ ] Re-run the full original-authority red/green matrix on a fresh database and one actual approved Linux Node using the qualified, network-denying launcher; include both passing and failing pytest reports. Both report outcomes may still prove provider token/request usage of exact zero.
- [ ] Demonstrate complete chain: original workflow admit/binding → source Artifact receive → one manual-only Command → one NodeJournal execution → verified full resource closure → authenticated receipt → report publication → proof-aware original budget projector → offline backup inspect/restore.
- [ ] Demonstrate unknown branches: no receipt, unknown journal, running redelivery, lease/credential loss, report truncation, cleanup timeout, surviving descendant, stale boot/profile, network policy mismatch, provider Usage event, pending Usage reservation, malformed receipt, and post-restore missing binding. Each preserves occupancy and never becomes zero by inference.
- [ ] Verify exact one execution across response loss and restart; publication retry may repeat only the Hub transaction, never pytest.
- [ ] Run full CI Ruff safety selection, Python 3.10 AST parse, UTF-8/no-BOM, schema migration/backup regressions, and `git diff --check`. AST compatibility does not substitute for actual CI Python 3.10 or the physical Linux qualification.
- [ ] Only after all Tasks 1–6 pass may Root decide whether the independent gate may be enabled for the exact qualified fixed-test registration. This plan does not itself authorize production enablement or deployment.

## Acceptance Matrix

| Scenario | Required budget/result | Required command/resource behavior |
|---|---|---|
| Passing fixed tests with matching proof and closed qualified scope | `settled,0,0` | One terminal command; proof/report/source/binding all match; no provider Usage rows. |
| Failing test assertions with complete JUnit and matching terminal proof | `settled,0,0`; test verdict failed | Command/report terminal is proven; no provider call; workflow validation remains failed. |
| Complete report but missing proof or old Node version | `unknown,NULL,NULL` | Preserve receipt and occupancy; never synthesize proof from report or Run counters. |
| Command state succeeded but child/scope cleanup is not confirmed | `unknown,NULL,NULL` | Keep hold/resource occupancy; terminal string alone is not physical stop evidence. |
| Timeout, cancellation, detached descendant, process-group survivor, namespace teardown failure | `unknown,NULL,NULL` | No replay; command and resource scope require reconciliation. |
| Source pytest attempts provider/network access | No positive proof unless qualified profile proves network and secret denial | Reject unqualified Node profile; external API/network costs are outside Fleet token/request counters. |
| Exact proof with any provider Usage event/reservation | No zero settlement; bounded conflict/unknown | Keep the original ledger evidence and investigate contradiction. |
| Wrong owner/workflow/run/token/args hash/Node boot/source/report/profile | `unknown,NULL,NULL` | Original receipt writer rejects atomically; no publication or budget release. |
| Missing provider usage on an ordinary model Run | `unknown` per current behavior | No semantic change to `ledger_usage` fallback. |
| Lost Hub ack after Node journal terminal commit | No rerun | Retry the same journal result/proof; accept only same original command receipt. |
| Backup restore without valid current resource reconciliation | Preserve original settled facts but do not reacquire/release live physical occupancy | Restore frozen; no dispatch, no pytest, no replacement proof. |

## Completion Record

Core contract checkpoint: `73710d89`; typed forged-terminal-proof fix: `04382b50`. Root recorded a fresh six-module selection (`test_fixed_test_terminal_proof.py`, `test_fixed_test_result_codec.py`, `test_workflow_dag_fixed_test_contract.py`, `test_workflow_fixed_test_usage.py`, `test_workflow_node_sandbox_identity.py`, `test_workflow_node_sandbox_qualification.py`) of **560 passed, 3 skipped in 32.81s**. The selections below overlap and must not be added together. The qualification cases are local fixtures, not live Linux evidence.

| Gate | Evidence |
|---|---|
| Source audit | Current fields and consumer boundaries recorded above; no process-scope closure/network-denial proof exists in the current remote result. |
| Baseline regression | Focused current budget, remote receipt, unknown, and no-replay suite: `10 passed in 5.86s`; this preserves current behavior, not positive zero settlement. |
| Positive proof implementation | Pure, non-authorizing proof/verifier slice exists in `fleet_core/workflow/fixed_test_terminal_proof.py`. Fresh focused run on 2026-12-04: `tests/test_fixed_test_terminal_proof.py` → **98 passed**. It is not connected to the Hub receipt writer or Usage projector, so positive settlement remains unimplemented. Tasks 1–6 remain open. |
| Immediate provider-admission safety slice | Implemented on the current feature branch: fixed-test Workflow origins are denied Fleet provider admission before reservation/event replay; ordinary standalone and non-test model Workflow admission/replay remain compatible. This is not zero-usage settlement. |
| Safety-slice verification | Historical Root run on 2026-12-03 after marker-edge regressions: `python3 -m pytest tests/test_v1_fixed_test_zero_usage.py tests/test_workflow_budget.py tests/test_platform_usage.py tests/test_workflow_test_execution.py tests/test_remote_workflow_test_execution.py tests/test_workflow_dispatch.py -q --tb=short` → **186 passed in 53.06s**. Root subsequently re-ran that exact six-module safety selection for `c22973bf`: **186 passed in 51.64s**. This proves provider-admission denial and compatibility only, not full-budget settlement or Linux qualification. A prior focused run reported 50 passed; earlier `44 passed` / `170 passed, 1 skipped` figures are superseded historical evidence. |
| Release | Not enabled; no physical Linux qualification or production deployment is recorded. |

The safety slice establishes only that a fixed-test source cannot obtain a Fleet provider reservation through the original Usage admission path, including its idempotent replay branches. Ordinary provider-backed Workflow admission remains compatible. It does **not** establish exact-zero Usage settlement, prove that a Node process or its descendants stopped, prove sandbox/network permissions, or enable the schema-2 DAG execution gate. Fixed-test Workflow budget therefore remains `unknown` until a separate complete proof consumer is implemented and qualified.

The pure proof contract is an additional reviewable building block, not a release claim. `FixedTestTerminalProof` enforces its exact 24-field canonical payload (22 evidence fields plus `schema_version` and `proof_type`) and bounded encoding; `verify_fixed_test_zero_usage` returns a `ZeroUsageVerdict(0,0,complete=True)` only when the caller supplies matching succeeded-command/report/resource-closure evidence and four authoritative provider facts that are all explicitly zero. That verdict is a pure function result; no production consumer currently supplies those facts or consumes the verdict. Every public boundary revalidates frozen/slotted values. Missing or conflicting facts fail closed. The module performs no persistence, Node attestation, sandbox observation, receipt authentication, or Usage projection, so it cannot by itself change the current `unknown` budget behavior.

An explicit schema-2 adapter is also available in `fleet_core/workflow/fixed_test_result_codec.py`. It keeps the existing `RemoteTestResult` schema-1 parser strict and unchanged, and exposes separate encode/parse functions that require a terminal proof and check report/JUnit/recipe/executor identity. It revalidates forged legacy result objects, applies bounded duplicate/depth-aware parsing, and accounts for the ensure-ascii outer command receipt size. Fresh focused runs on 2026-12-04: `tests/test_fixed_test_result_codec.py` → **81 passed**; with the DAG pure contract suite, **298 passed, 3 skipped** across exactly `tests/test_workflow_dag_fixed_test_contract.py` and `tests/test_fixed_test_result_codec.py`. This adapter remains pure codec code: no Hub receipt writer, Node journal, Usage projector, or execution registration consumes it.

A read-only candidate is recorded in `hub/infrastructure/workflow_fixed_test_usage.py`, but it is deliberately non-positive: the function returns `None` for every path, including structurally eligible evidence with test-injected marker fields. A marker is data only; it cannot create a zero verdict, settle a reservation, or change the original projector. Fresh 2026-12-04 runs: `tests/test_workflow_fixed_test_usage.py` → **67 passed**; the reader plus safety, budget, and DAG pure-contract regression selection → **334 passed, 3 skipped** across the exact three test files `tests/test_workflow_fixed_test_usage.py`, `tests/test_v1_fixed_test_zero_usage.py`, and `tests/test_workflow_dag_fixed_test_contract.py`. It performs no write, settlement, marker creation, ArtifactStore read, or Node/provider call.

Historical `43/46/8/54` proof/codec/reader counts and `103/188/115` earlier contract/compatibility counts refer to narrower earlier test selections and are superseded by the explicitly scoped 2026-12-04 results above where the same modules were rerun. The Python 3.10 pytest attempt could not start because that environment lacked Flask (`ModuleNotFoundError: No module named 'flask'`); syntax AST checks are not a substitute for a Python 3.10 runtime run. The reader remains `None`-only, and no current full budget/cgroup matrix is claimed here.

Workbench evidence and delivery index: [references](../../development/agent-workbench/references.md#v1-fixed-test-provider-admission-denial-2026-12-03) · [delivery registry](../../development/agent-workbench/delivery.md#交付登记表).

## Immediate Safety Slice Assessment: Deny Fleet Provider Admission

**Decision:** Feasible now, independently of Tasks 1–6. Root may implement this denial in the existing Usage writer before the future no-provider settlement work. It strengthens an actual provider boundary without authorizing exact-zero settlement, capability release, or a physical sandbox claim.

**Owner:** Root. No shared code was changed during this audit.

**Files:** `hub/infrastructure/usage_repository.py::UsageRepository.admit`, `hub/infrastructure/workflow_budget.py`, original Run/configuration validators if a shared extraction is necessary, `tests/test_workflow_budget.py`, `tests/test_remote_workflow_test_execution.py`, and `tests/test_platform_usage.py`.

### Confirmed RED Against the Original Authorities

A direct integration probe used unmodified `RemoteExecutionFixture.dispatch()` and `ExecutionFixture.dispatch()` against separate fresh SQLite databases. Both paths created the Run through the original `RunStepExecutor` and a `RegisteredRunTarget` for `fixed-tests@1`, with fixed recipe `coding-delivery-tests@1`. No Workflow definition, contract budget, configuration, marker, dispatch, or binding was altered.

The immutable `coding-delivery@1` test contract legitimately has a positive generic budget: `max_tokens=200000`, `max_model_requests=50`, `max_active_seconds=3600`, `max_wait_seconds=7200`, and normalized `max_generations=3`. Therefore, current numeric budget checks cannot establish the categorical no-provider boundary.

Observed for both the local and remote original Run:

```text
UsageRepository.admit(owner, "model", run_id, 1, 1, estimated_tokens=1)
  first_provider_reservation_admitted = true
same pending key replay
  pending_replay_same_reservation = true
settle that reservation with input_tokens=1 and output_tokens=1
same settled key replay
  event_replay_already_settled = true
persisted event / pending counts = (1, 0)
```

The probe called only the Usage API and its ledger settlement, not a provider client. These are synthetic provider ledger values used to expose admission behavior, not evidence that a real provider was contacted. The remote fixture also passed existing `validate_remote_test_config`, `pinned_dispatch`, and `CapabilityDispatchRepository._run_configuration` checks before the admission call. Evidence databases were retained under `/private/tmp/af-zero-admit-ogrh9cz7` for Root inspection; this temporary path is a local audit artifact, not a required product dependency.

`UsageRepository.admit` currently opens `BEGIN IMMEDIATE`, returns an existing matching Usage event, then returns an existing pending reservation, and only afterward calls `check_request_budget`. Consequently, placing the new deny solely at the existing `check_request_budget` call site would reject first admissions but preserve both replay escapes. The authoritative deny must be consumed inside that same transaction **before either replay return**. Preserve conflicting-owner/model error behavior where it matters; no existing event or reservation is modified or deleted by the denial.

### Reuse the Original Exact Run Identity

Use the existing original facts and validators rather than treating the mere presence of a marker as positive proof of registration:

| Existing source | Reusable exact identity |
|---|---|
| `RegisteredRunTarget.__post_init__` | A registered test target permits only `coding-delivery-tests@1`, forbids a legacy task/provider config, and restricts base config keys. Local base config is owner/workspace only; remote adds the exact target `execution_node_id`. |
| `RunStepExecutor._request` | Adds `workflow_test={recipe_id,revision}`; remote additionally adds `workflow_remote_test={revision:1}` and `workflow_capability={binding_digest}`; writes `workflow_dispatch={payload_hash,config_digest}` with owner/workspace and exact target/adapter/conversation facts. Creation adds the original token. |
| `RunStepExecutor._validate` | Checks the parsed resolved contract, owner/workspace, adapter/policy registration and exact fixed test contract via `validate_coding_test_contract`, or the existing immutable `fixed_collaboration_step(resolved,"implementation-test","test")` alternative. |
| `RunStepExecutor._existing` | Compares the exact expected original config, Run owner/conversation, original trigger message content/client token/owner, and absence of a legacy task link. Extract this bounded check if needed; do not construct a new runtime target from untrusted marker values and call that registration evidence. |
| `validate_remote_test_config` | Enforces exact remote top-level keys; integer revision 1, exact recipe, remote Node id, canonical dispatch and capability digests; can compare Node and binding digest with original pinned facts. |
| `pinned_dispatch` / `CapabilityDispatchRepository._run_configuration` | Re-read original dispatch→Run→resolved/binding/definition/budget identity, exact Run config digest and original trigger message inside the same SQLite transaction. Historical identity checks do not require a fresh offer or new dispatch. |

For a well-formed local test Run, the complete config keys are exactly `owner_id`, `workspace_id`, `workflow_dispatch`, and `workflow_test`. For a well-formed remote test Run, add exactly `execution_node_id`, `workflow_remote_test`, and `workflow_capability`.

The existing remote parser is strict shape/identity validation; it alone does not establish the original dispatch or trusted registration. Likewise, the generic `test` step name or a positive contract budget is insufficient. Validate the original v1 dispatch binding, resolved fixed contract and exact stored Run configuration with the existing original-authority chain, and return a denial for that classified fixed-test child.

Candidate detection must also examine the original owner-scoped `workflow_dispatches.binding_run_id` / budget child identity, not only the current JSON markers. If the markers indicate fixed tests **or** the original dispatch identifies a fixed-test child but one part of its context is missing, malformed, conflicting, wrong-owner, or stripped, fail closed. Do not let parser failure, removed markers, absent capability state, a missing Run row behind an original fixed-test child, or a dangling dispatch become ordinary-provider fallback. This stricter refusal is a denial policy, never positive zero evidence. Keep valid ordinary model Runs and non-test Workflow steps on their existing budget and replay paths.

### Implementation and Acceptance Checklist

- [ ] First add a real `UsageRepository.admit` RED using both unmodified fixtures above, and assert the new behavior is `UsageLimitExceeded` with `dimension == "usage"`, no new Usage row and unchanged Workflow/capability reservation state. Root may use a private bounded classifier beside `check_request_budget`, consumed by the original writer; the exact helper name is not a public contract.
- [ ] Place the classifier/deny within the existing `BEGIN IMMEDIATE`, before matching event/reservation replay returns. Extract and reuse original config validation where practical; avoid copying a weaker marker-only parser into a second authority.
- [ ] Test existing pending reservation and settled event replay: retain the original row and refuse provider admission instead of returning an executable reservation. Test owner/model conflicts without granting access or changing historical evidence.
- [ ] Test local and remote exact registrations, malformed recipe/revision (including bool-as-int), extra provider configuration, missing marker, altered original message, token/config/payload/binding digest mismatch, missing or duplicate original dispatch, and a malformed or stripped fixed context. All fixed-test origin corruption refuses admission with a bounded existing Usage error and no ledger mutation.
- [ ] Test an ordinary standalone model Run and a non-test model Workflow child through the same writer. Valid first admission, idempotent pending replay, settled event replay, configured numeric limits and unknown-usage fallback remain unchanged. Merely having a step called `test` must not deny an unrelated provider route.
- [ ] Run the real fixed-test worker path after the change; its existing `provider_factory=pytest.fail` branch must still execute and publish once without calling `UsageRepository.admit` or a model. A rejected direct Usage call must not break fixed-test execution or release its Workflow/capability occupancy.
- [ ] Run `tests/test_workflow_budget.py tests/test_remote_workflow_test_execution.py tests/test_workflow_test_execution.py tests/test_platform_usage.py tests/test_platform_usage_summary.py -q` with the available repository Python. Record fresh RED then GREEN evidence, Python 3.10 compatibility, UTF-8/no-BOM and `git diff --check` before claiming this slice complete.
- [ ] Keep `WorkflowBudgetRepository._project`, provider Usage ledger meaning, NodeJournal/Command receipt schema, zero proof production and release gates unchanged in this slice. A denied admission does not demonstrate resource stop, prior absence of provider use, network denial or exact-zero settlement.

The original audit and RED observation are complete. The provider-admission deny is implemented as the bounded safety slice described in the Completion Record, and the current marker-edge regressions are covered by Root's fresh 186-test matrix. The positive proof, settlement, backup, and release tasks above remain unimplemented. The safety-slice acceptance checklist records its implementation scope; the earlier matrices remain historical and are not added to the current count.
