# Schema-2 Fixed-Test Coordinator Authority Audit

Status: **default-off coordinator seam implemented and independently reviewed; production composition remains disconnected** (2026-12-05).

This audit is a continuation of the [final integration audit](2026-12-04-dag-fixed-test-final-integration.md), the [fixed-test execution plan](2026-12-03-dag-fixed-test-execution.md), the [atomic dispatch writer](2026-12-04-dag-fixed-test-atomic-dispatch-writer.md) and the [dispatch recovery adapter](2026-12-04-dag-fixed-test-dispatch-recovery-adapter.md). It records the exact prerequisite for connecting the existing coordinator to the original admission/Command writer. It does not add a scheduler, turn a qualification DTO into authority, or certify the Linux/Node/settlement workers being developed in parallel.

## Decision and supported scope

The current `WorkflowFixedTestDispatchWriter` is suitable for proving atomic first-dispatch persistence in an explicitly fixture-authorized writer. It is not yet suitable for enabling production coordinator admission. Its admission dependency explicitly forbids production instantiation: the constructor accepts a caller-supplied immutable `NodeSandboxQualification`, with no Hub-side persistent sandbox registration or authenticated live qualification consumer.

A new coordinator boolean plus injection of that object would preserve the default configuration, but enabling the boolean would promote the fixture pin to production admission authority. An arbitrary participant/callable protocol would have the same problem. Neither is an acceptable implementation of the missing seam.

There is a second, independent dependency: generic `WorkflowRepository` dispatch methods remain v1-only. A coordinator call straight to the atomic writer would create an original Command, but would not make its subsequent inspection, cancellation or restart recovery available through `WorkflowDispatchService`. Removing the v1 guard globally would broaden unrelated execution paths without establishing schema-2 context, history and receipt authority.

The safe next implementation unit is therefore a trusted sandbox registration and authenticated qualification admission boundary, followed by a dedicated schema-2 dispatch-store adapter. The first unit can remain default-off and be tested independently of real Linux qualification. Its production enablement still requires the Linux/Node chain and a fresh original integration run.

## Original authority inventory

| Boundary | Existing implementation | What it proves | Missing coordinator contract |
|---|---|---|---|
| Scheduling and claim | `hub/application/workflow_coordinator.py`, `WorkflowRepository.claim_fair_due` | Bounded original workflow scheduling, worker/epoch/expiry claim, original revision | Consume only a registration with verified sandbox/qualification authority; no second scheduler |
| Input preparation | `RegisteredDagPreparation`, `_advance_dag`, `ArtifactInputService.prepare_dag`, `mark_dag_inputs_ready` | Real source export, signed receive Command, credential-authenticated input receipt, immutable resolved generation; stops at `ready` | An input registration alone must never admit execution |
| Registration shape | `fleet_core/workflow/dag_fixed_test_contract.py:RegisteredDagFixedTest` | Canonical immutable registration digest, exact recipe/outputs/validator/isolation/zero-provider budget | A digest-shaped `sandbox_registration_digest` does not identify a consumed trusted registry row by itself |
| Qualification shape | `NodeSandboxQualification` | Canonical boot/resource/profile/runtime/limits/evidence snapshot and validity interval | Hub must authenticate and persist the observation, its configured sandbox association and revocation; parse success is insufficient |
| Local retained provider | `tools/platform/workflow_sandbox_qualification.py:NodeSandboxQualificationProvider` | Retained lifecycle, freshness checks and one-use pin semantics in its current supported scope | `_supported_controller` still returns `False`; Node-local handles are not Hub admission authority and must not be imported into Hub |
| First admission | `hub/infrastructure/workflow_fixed_test_admission.py:WorkflowFixedTestAdmission.admit` | Original writer fences, prepared input, capability selection, budget and physical/writer occupancy; `execution_authorized=False` | Existing constructor is fixture-only; no persistent registration/qualification source is read in the writer |
| Atomic first dispatch | `WorkflowFixedTestDispatchWriter.dispatch_in_writer` | Same writer/savepoint admission + signed original Command/outbox + exact external binding with null Run/grant | Production authority source for admission; original scheduler/dispatch lifecycle integration |
| Dispatch recovery | `FixedTestDispatchRecoveryService.recover_in_writer` | Exact existing signed Command/outbox/context lookup, occupied `unknown`, no recreation on miss | An immutable recovery observation is not a `DispatchStore` implementation or a terminal runtime reader |
| Generic dispatch store | `WorkflowRepository.begin_dispatch`, `authorize_dispatch`, `bind_dispatch`, `get_dispatch`, `fail_dispatch` | Original v1 lifecycle and fences | Dedicated schema-2 authority checks and revision-safe binding reconciliation; generic methods still invoke v1 guards |
| Reader-21 and backup | `WorkflowRepository.migrate_workflow_fixed_test`, `workflow_fixed_test_reader21.py`, `platform_backup.py` | Explicit migration plus admitted-history validation and frozen restore paths now exist in source | Deployment migration and exact supported admitted-history authority remain separate from coordinator enablement |

The reader-21/migration/backup code is newer than the original 2026-12-04 final-audit blocker list. That earlier list is historical and must not be used to claim that these modules are still absent. Their presence does not certify a live production migration or the terminal history produced by the current parallel workers.

## Fresh original integration evidence

Run from the branch worktree, at base `a7291735`, while preserving the existing Node/Task worker edits:

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:tests python3 -m pytest \
  tests/test_workflow_dag_fixed_test_integration.py::test_registered_dag_test_runs_once_through_original_coordinator_and_node \
  -q -p no:cacheprovider --tb=short
```

Observed: **1 failed in 1.65s**. The failure is the original final positive assertion, not a setup failure. Input export/preparation, the original Node `artifact.receive` poll and its original authenticated receipt succeeded first. The final step was `ready`; the graph remained `running`.

```text
original_dispatch_calls             0
original_dispatch_rows              0
fixed_runner_calls                  0
actual_pytest_processes              0
fixed_test_commands                 0
fixed_test_outboxes                 0
authenticated_terminal_receipts     0
complete_report_and_junit           0
passed_current_evidence             0
settled_zero_child                  0
settled_zero_root                   0
released_capability_holds           0
released_writer_holds               0
terminal_step                       0
terminal_graph                      0
```

The fixture deliberately consumes the actual composition's existing registration surfaces. It has no synthetic dedicated registration, qualification, admitted context, dispatch row, Run or settlement. It runs the original coordinator, `WorkflowDispatchService`, NodeRuntime, signature verification and Flask receipt endpoint. Its fixture launcher provides plumbing only; it cannot qualify Linux confinement. Attaching a pure DTO to this fixture or replacing the original dispatcher with a counter-only stub would invalidate this evidence.

The fixture currently migrates DAG/routing/isolation/preparation only. A real future dedicated registration must require the explicit reader-21 migration before admission; it must not create leaf DDL during a tick or silently repair an old parent marker.

## Minimum trusted admission contract

The following checks must all precede a positive production registration. These are concrete dependencies of the integration work, not claims that these interfaces already exist.

1. **Trusted registration association.** Persist a canonical, bounded sandbox registration selected by trusted Hub composition. Associate its digest with owner, workspace, Node, sandbox catalog reference, configured physical resource anchor, permitted launcher/profile/runtime/limits and exact fixed-test registration digest. Registration creation is an explicit administration operation, never inferred from a workflow request, capability offer or `NodeSandboxQualification` payload. Disabled/replaced/revoked registrations must be visible to the admission writer.
2. **Authenticated observation provenance.** Receive qualification through the existing Node credential authority, binding the authenticated owner/Node/credential fingerprint to the configured sandbox registration and current Node boot. Persist the canonical qualification snapshot and its evidence association under bounded input limits. A node offer or caller-provided timestamp is not evidence of controller support. Evidence bytes and qualification validity must refer to the exact registered profile and resource domain.
3. **Same-writer recheck.** In the original admission connection, read the current registration and authenticated qualification record. Recheck enabled/revoked state, exact registration digest, current credential/boot, physical resource identity, complete profile/runtime/limits, qualification validity and graph/step association. No network or ArtifactStore I/O may occur inside that writer. Snapshot data used for preparation must not bypass this final check.
4. **Local execution recheck.** Hub admission permits a signed intent only. The original Node first claim must independently revalidate signature, context, command digest, current retained controller/provider pin, boot/resource/qualification and fixed recipe before execution. Qualification expiry or a lost retained lifecycle after enqueue must fail closed and retain occupancy.
5. **Explicit rollout.** Require exact boolean default-off configuration plus the exact trusted registration consumer. Invalid or missing consumers fail startup or defer before writes; they never fall through to the v1 executor. Configuration must not accept arbitrary callables, fixture snapshot constructors or public request fields as authority. Migration is an explicit backed-up operation before rollout.

The current Linux controller and Node first-claim work can satisfy portions of item 4. Neither establishes items 1–3 automatically. The architecture remains `hub -> fleet_core <- tools`; importing a tools-side retained provider into Hub would violate that boundary and still would not preserve its handles across a remote transport.

## Dedicated dispatch-store integration contract

After the trusted admission contract is implemented, use the existing `WorkflowDispatchService` with a dedicated schema-2 store/executor pair. The original workflow scheduler owns every tick. Keep v1 repository methods and v1 executor behavior unchanged.

- **First admission:** Within one caller-owned original writer/savepoint, use the verified registration/qualification to call the existing atomic dispatch writer. Preserve admission + Command/outbox + bound external/null-Run binding rollback as one unit. Return the freshly read persisted revision, not the revision from before admission.
- **First dispatch lookup:** Read the original context, current generation, resolved snapshot, token, payload hash, target, Command signature/capability envelope, outbox and exact binding under the claim fence. A matching queued binding is an execution intent; it is not a terminal runtime observation.
- **Binding reconciliation:** The atomic writer increments the workflow revision twice. A delayed original `DispatchRecord` must not use generic `bind_dispatch` to reject its own already-persisted binding or to overwrite another one. An idempotent schema-2 bind branch may accept that prior record only after re-fencing the current claim epoch/expiry and comparing the exact generation/token/payload/target/resolved/context/Command/binding to current persisted authority. New writes still require the exact current revision. No stale claim gains permission through the idempotent branch.
- **Recovered manual-only dispatch:** A matching retained Command returns only its original binding. Missing, malformed, expired or unbound history returns occupied `unknown` or deferred state. `lookup=None` must never call `create_or_lookup` for a recovered manual-only request, even though the generic dispatch service supports idempotent recreation for other executor families.
- **Runtime and terminal inspection:** Consume the original authenticated receipt and dedicated runtime/terminal authority. Never infer completion from queued/accepted/leased/running/succeeded transport status alone. Publication, settlement and physical-stop consumers must complete their own original-writer checks before resources are released.
- **Gate closed and stop paths:** Closing new admission, pause/cancel/freeze, qualification expiry and restart do not erase existing execution visibility. Continue exact lookup/inspection/cancel recovery for occupied contexts. Missing stop authority retains holds and budgets.
- **Action budget:** At most one complete bounded admission operation per selected generation/action. Existing active history is handled before new admission. Repeated ticks, two coordinators and crash-after-commit all re-read durable original authority; they do not enqueue another Command or run pytest again.

## Implementation and review order

1. Implement and independently test the trusted registration/qualification reader and provenance writer, default-off. Add tests for unknown/revoked registration, wrong owner/Node/workspace/boot/credential, stale qualification, changed physical resource/profile/runtime/limits and missing evidence. Prove all failures occur before first-dispatch occupancy/Command writes.
2. Integrate that reader into the original first-admission participant. Stop accepting a freely injected qualification as production authority. Keep an explicitly labelled development fixture path until the existing atomicity suites can use the real new provenance writer; do not relax their original-writer rollback assertions.
3. Implement the schema-2 dispatch-store adapter and dedicated executor. Exercise original `WorkflowDispatchService.dispatch`, current/recovered binding, strict manual-only miss, revision-safe exact binding, closed gate visibility, cancel and stale claim. Do not globally widen `_require_v1` or make a Command status into runtime evidence.
4. Add the strict default-off composition registration and coordinator advancement for one registered first-generation external-source step. Startup must validate the full consumed registration and installed schema. Keep the current first-admission scope until all-history/multi-child admission has independent proofs.
5. Update the original integration fixture to consume the new real registration/provenance surfaces and explicit migration, retaining pass-through observations of original dispatcher, runner, actual fixed pytest process and authenticated HTTP receipt. Require every original final count to equal one. Run it alongside the current Node/settlement/physical-stop/publication implementations; a local stubbed qualification result does not qualify a release.
6. Re-run the failure/concurrency/restart matrix from the final integration audit. Record exact Node OS/profile, controller/boot/resource identity, command/artifact/proof IDs and whole-pair backup/restore evidence. Enable production only after the complete authority chain is verified.

Steps 1–2 require a separately reviewed persistent authority design. They cannot be replaced by a constructor parameter added during coordinator wiring. The implementation adds a development-fixture-only coordinator participant and a strict original-writer adapter, but production composition rejects the enable flag before repository access. The positive execution gate remains closed.

## Root implementation review — 2026-12-05

Root independently reviewed the seven coordinator-owned files, including the
participant identity recheck, original transaction boundary, result post-check,
duplicate coordinator race, cancellation ownership and production composition
rejection. The dedicated coordinator suite passed **20 tests in 15.15s**. The
broader coordinator/preparation/budget/writer selection passed **445 tests in
125.38s**. Safety Ruff for the two new modules and all changed coordinator
files passed. The original positive integration probe was rerun and remains a
real failure (**1 failed in 1.40s**): the step stays `ready`, the graph stays
`running`, and all dispatch, runner, terminal receipt and settlement counters
remain zero. This is the expected evidence that the missing trusted
qualification, Node execution and closure/settlement chain has not been
silently replaced by the fixture seam.

The coordinator slice remains frozen for its own commit; it is intentionally
kept separate from the already committed source-reader slice (`9c49322d`) and
from the uncompleted Node, Linux qualification and settlement work.

## Regression verification

The audit uses existing tests; it adds no mirror implementation tests. Fresh commands for the existing first-dispatch/recovery boundaries and original coordinator compatibility are:

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:tests python3 -m pytest \
  tests/test_workflow_fixed_test_dispatch_writer.py \
  tests/test_workflow_fixed_test_dispatch_reader.py \
  tests/test_workflow_fixed_test_dispatch_recovery.py \
  -q -p no:cacheprovider --tb=short

PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:tests python3 -m pytest \
  tests/test_workflow_coordinator.py \
  tests/test_workflow_dag_preparation_coordinator.py \
  tests/test_workflow_dag_budget_precheck_coordinator.py \
  tests/test_workflow_dispatch.py \
  -q -p no:cacheprovider --tb=short
```

Results are recorded below after these processes finish. The selections overlap prior evidence and are not additive. These commands intentionally do not certify the parallel Node, Linux, Task or settlement changes.
