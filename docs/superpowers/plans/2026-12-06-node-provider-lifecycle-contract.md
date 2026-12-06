# Node Fixed-Test Provider Lifecycle Contract Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Define and verify the default-off, retained-authority lifecycle that a future schema-2 Node fixed-test provider must complete before it can assemble a terminal result.

**Architecture:** Keep the lifecycle as a pure in-memory state machine owned by the provider caller. The state machine records the exact identity of the original authority, admission, materialization handle, validated result, and closure/publication values; it performs no filesystem, Linux, NodeJournal, ArtifactStore, provider, or settlement I/O. A real provider will call each transition only after its corresponding authority-bound operation succeeds.

**Tech Stack:** Python 3, frozen dataclasses, exact object identity checks, pytest, Ruff.

## Global Constraints

- The provider gate remains default-off until real Linux qualification and terminal receipt evidence exist.
- Copied DTOs, signed wire data, process exit, pidfd exit, NodeJournal state, canonical JSON, and ArtifactStore rows cannot establish physical authority.
- Unknown closure or publication outcomes retain occupancy and cannot assemble a terminal result.
- The existing four schema-2 RED probes remain real failures and must not be changed to `skip` or `xfail`.
- All files use UTF-8 without BOM.

---

### Task 1: Add the pure lifecycle state machine

**Files:**
- Create: `fleet_core/workflow/dag_fixed_test_provider_lifecycle.py`
- Test: `tests/test_dag_fixed_test_provider_lifecycle.py`

**Interfaces:**
- Consumes: caller-owned opaque `authority`, `admission`, `materialization`, `result`, `closure`, and publication objects.
- Produces: `DagFixedTestProviderLifecycle`, `DagFixedTestProviderLifecycleOutcome`, `DagFixedTestProviderLifecycleError`, and `LifecyclePhase`.

- [x] **Step 1: Define phase and error contracts.**

  Use the exact phases `created`, `prepared`, `admission_verified`, `materialized`, `sealed_reobserved`, `executed`, `captured_validated`, `closed`, `closure_issued`, `published`, `completed`, and `unknown`. Errors carry a bounded `code` and an `uncertain` flag.

- [x] **Step 2: Enforce exact retained identity.**

  `prepare()` stores the original authority and admission. Every later authority check uses `is`; materialization and result checks use the same identity rule. A value-equal copy must fail with an authority, admission, materialization, or result identity conflict.

- [x] **Step 3: Enforce operation ordering.**

  Expose these transitions with the stated prerequisites:

  ```text
  prepare
  -> verify_admission
  -> open_materialize
  -> seal_reobserve
  -> execute_once
  -> validate_captured
  -> close
  -> issue_closure
  -> publish
  -> assemble
  ```

  A rejected transition must not mutate the current phase. A duplicate terminal or out-of-order call raises a bounded lifecycle error.

- [x] **Step 4: Preserve unknown occupancy.**

  `mark_unknown()` and unknown publication move the lifecycle to `unknown`, return an outcome with `occupancy_retained=True`, and permanently block assembly/retry through that lifecycle instance. `completed` includes the exact final result and also retains occupancy; release and settlement remain outside this contract.

- [x] **Step 5: Run focused verification.**

  Run:

  ```bash
  python3 -m pytest tests/test_dag_fixed_test_provider_lifecycle.py -q
  ruff check fleet_core/workflow/dag_fixed_test_provider_lifecycle.py tests/test_dag_fixed_test_provider_lifecycle.py
  python3 -m py_compile fleet_core/workflow/dag_fixed_test_provider_lifecycle.py tests/test_dag_fixed_test_provider_lifecycle.py
  git diff --check
  ```

  Expected: `6 passed`, Ruff clean, compile exit 0, and no diff whitespace errors.

- [x] **Step 6: Commit the contract slice.**

  ```bash
  git add fleet_core/workflow/dag_fixed_test_provider_lifecycle.py tests/test_dag_fixed_test_provider_lifecycle.py docs/superpowers/plans/2026-12-06-node-provider-lifecycle-contract.md
  git commit -m "feat: add retained fixed-test provider lifecycle contract"
  ```

### Task 2: Attach the contract to a real provider only after authority prerequisites

#### Pure authority binding checkpoint — `72e409a3`

The new `DagFixedTestProviderAuthorityBinding` contract binds the original
opaque admission, source receive receipt, retained materialization handle and
provider lifecycle by exact object identity. It records source entries only
after the caller's descriptor-relative extraction returns, requires the
materialization handle to be closed before seal/re-observe, and delegates the
remaining transitions to the existing lifecycle contract. Unknown source,
closure or publication outcomes retain occupancy and permanently block retry
through the binding instance. The focused contract selection is **6 passed**;
Ruff, `py_compile` and `git diff --check` are clean.

This checkpoint performs no source, controller, NodeJournal, ArtifactStore,
provider, terminal receipt, settlement or release I/O. It does not connect the
binding to `NodeRemoteTestExecutor`, change `_provider_available()`, enable
`_supported_controller()`, or alter the four retained full-chain RED probes.

#### Caller-owned consumer guard checkpoint — `2386a7d5`

The Node consumer now requires a provider-owned `FixedTestProviderAuthority`
callback between admission validation and provider execution. The callback is
responsible for exact identity checks against the admission, qualification and
pin retained by `prepare()`; a missing callback, copied value-equal admission,
or non-`None` callback return fails closed with an uncertain result before
source materialization or runner invocation. The focused command-consumer
selection is **57 passed**. This is still a prerequisite seam, not a concrete
provider: `_provider_available()` remains unchanged and no Linux, NodeJournal,
ArtifactStore, terminal-receipt or settlement authority is created.

**Files:**
- Modify: `tools/platform/workflow_remote_test.py`
- Modify: `tools/platform/linux_sandbox_controller_adapter.py`
- Modify: `tools/platform/workflow_fixed_test_closure.py`
- Test: `tests/test_workflow_dag_fixed_test_dispatch_review.py`
- Test: `tests/test_linux_sandbox_controller_adapter.py`

**Interfaces:**
- Consumes: the lifecycle contract from Task 1 and caller-owned original admission, Linux controller, source materialization, closure authority, and publication transaction.
- Produces: a production provider only when the retained Linux controller supplies current boot, slot observation, source materialization, physical closure, and authenticated publication provenance.

- [x] **Step 1: Add a failing integration test that requires original authority identity.**

  The test must pass a copied admission or copied closure authority and assert a fail-closed identity error without opening a source or invoking the runner.

- [x] **Step 2: Add the caller-owned provider composition.**

  Wire each lifecycle transition to an existing authority-bound seam. Do not reconstruct admission from wire data, and do not use the lifecycle object as evidence of Linux qualification.

  The current checkpoint wires only the admission identity prerequisite:
  `FixedTestProviderAuthority.assert_retained_authority(...)` runs after
  `_check_provider_admission()` and before `execute()`. The remaining
  lifecycle transitions stay with the future concrete provider and are not
  represented by this callback.

- [ ] **Step 3: Keep the provider unavailable when any authority prerequisite is absent.**

  `_provider_available()` must remain false if the journal fence, current Node boot, controller qualification, source receipt, retained closure, or publication transaction is absent or uncertain.

  The 2026-12-06 settlement audit confirms that the next missing authority is
  durable closure publication in the authenticated receipt transaction. The
  required record must bind canonical closure bytes (or their verified digest
  and size), source-receipt digest, original command/context and retained
  physical-stop/provider-zero lineage. An empty usage table, NodeJournal
  `succeeded` state, process exit or a typed closure DTO cannot satisfy this
  prerequisite.

- [ ] **Step 4: Run the focused integration and retained RED matrix.**

  ```bash
  python3 -m pytest tests/test_workflow_dag_fixed_test_dispatch.py tests/test_workflow_dag_fixed_test_dispatch_review.py tests/test_linux_sandbox_controller_adapter.py -q
  ```

  Expected: the intentionally retained RED probes still fail with their existing blocker codes; no fixture is promoted to provider availability.

### Task 3: Enable production execution only after live evidence

**Files:**
- Modify: `tools/platform/workflow_sandbox_qualification.py`
- Modify: `tools/platform/workflow_remote_test.py`
- Modify: `docs/development/agent-workbench/references.md`
- Modify: `docs/development/agent-workbench/delivery.md`

**Interfaces:**
- Consumes: a real Linux qualification record, exact retained controller closure, authenticated source receipt, validated capture, publication reread, NodeJournal terminal receipt, Hub reader binding, and settlement evidence.
- Produces: an explicitly reviewed provider gate and a documented production release checkpoint.

- [ ] **Step 1: Record live evidence with controller, namespace, mount/proc, network/seccomp, cgroup, source, capture, closure, publication, receipt, and Hub binding facts.**

- [ ] **Step 2: Re-run all four RED probes plus crash/replay/concurrency and backup/restore cases.**

- [ ] **Step 3: Only after all evidence is fresh, enable the reviewed gate and update delivery status.**

- [ ] **Step 4: Record the exact commands, commit, evidence counts, and remaining operational limits.**

## Root concrete-provider checkpoint (2026-12-05)

The historical date in this filename is retained for navigation. This checkpoint
adds `RetainedLinuxFixedTestProvider` in the feature branch. It consumes the exact
first NodeJournal claim and kernel fence, trusted admission/source receipt,
retained controller and slot, descriptor-relative materialization, fixed recipe,
captured validation, confirmed closure, original publisher, durable lineage and
two-pass result composition. Cancellation attempts controller stop; uncertainty
retains occupancy. This provider never releases a resource or settles usage.

Journal handoff and terminal replay now parse the full schema-2 result and bind
its command/context/workflow/step/generation/dispatch/node/resource/qualification
to the durable association. The proof-free execution digest binds the publication
lineage; the complete result envelope remains the terminal receipt digest.
Schema-2 accepts the retained-controller report backend, while the legacy report
decoder keeps its existing allowed backends by default.

Root review added a regression for a malformed successful result when no lineage
row exists. Before the correction it failed with `DID NOT RAISE JournalError`;
success validation now runs regardless of whether an optional lineage row is
present. Rejected handoff preserves the running row, claim and empty receipt
outbox. Optional lineage compatibility does not grant settlement authority.

Root independent verification:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:tests python3 -m pytest -q -p no:cacheprovider \
  tests/test_workflow_fixed_test_provider.py \
  tests/test_workflow_fixed_test_node_claim.py \
  tests/test_workflow_fixed_test_receipt_provenance.py --tb=short
# 142 passed in 74.06s

PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:tests python3 -m pytest -q -p no:cacheprovider \
  tests/test_workflow_dag_fixed_test_contract.py \
  tests/test_remote_workflow_test_contract.py \
  tests/test_remote_workflow_test_node.py --tb=short
# 298 passed, 3 skipped in 13.27s
```

The provider suite runs one actual fixed-recipe pytest subprocess and checks
stdout/JUnit propagation through the provider and Journal. Controller operations
remain explicitly instrumented local fixture ports; this proves L2 plumbing, not
Linux confinement. Root's wider receipt selection includes an envelope repair
being reviewed separately. Production provider registration, original NodeRuntime
end-to-end integration, qualification authority, physical-stop/provider-zero
provenance, atomic settlement and L3/L4 release remain open. No gate is enabled.
