# Linux Fixed-Test Sandbox Keeper Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the first reviewed Linux-only keeper that owns a fixed-test process, its namespaces, all writable mounts, resource limits, and closure evidence, while keeping production execution disabled until independent Linux qualification passes.

**Architecture:** Extend the existing FD-relative cgroup v2 process controller with a retained namespace/mount keeper and a concrete `SandboxObservationProvider` / `SandboxControllerHandle`. The keeper uses an administrator-owned root descriptor, a fixed `coding-delivery-tests@1` mount and argv profile, the existing typed fixed-test provider protocol, and NodeJournal first-claim; it never accepts command-supplied paths, argv, or limits. The qualification provider accepts only the exact reviewed concrete controller class, and any uncertain process or resource state retains the original handles and occupancy.

**Tech Stack:** Python 3.10+, Linux namespaces, mountinfo/procfs identity, `bubblewrap` (if retained after threat review), Linux cgroup v2, pidfd where available, existing fixed-test runner and JUnit verifier, SQLite NodeJournal, pytest, Ruff.

## Global Constraints

- Work only on `codex/tarobird-deep-development`; protect the primary `main` worktree and preserve unrelated changes.
- Read [DAG fixed-test execution](2026-12-03-dag-fixed-test-execution.md), [Linux cgroup controller](2026-12-03-linux-sandbox-controller.md), [fixed-test contract freeze](2026-12-03-dag-fixed-test-contract-freeze.md), and [final integration audit](2026-12-04-dag-fixed-test-final-integration.md) before editing.
- Root owns the keeper composition and final release decision. Every sub-agent owns a disjoint file set and reports evidence; no worker stages, commits, pushes, or changes the production gate.
- UTF-8 without BOM for all new or changed files. No dependency or binary over 10 MB may be downloaded without explicit approval.
- The production gate, `_supported_controller`, and `live_linux_observation_provider()` remain unavailable until the exact reviewed controller has a live authorized Linux qualification result and Node/Hub/backup authority chain acceptance.
- macOS fixtures verify parsing, state transitions, and failure fencing only. They never count as Linux namespace, network, filesystem, resource, physical stop, or production qualification.
- Never accept a serializable boolean, caller DTO, launcher-exists result, host `/proc/self/ns`, cgroup-only state, child exit code, timeout, lease expiry, or missing receipt as physical qualification or stop proof.
- Never release a cgroup, namespace handle, writable mount, capability hold, budget reservation, or NodeJournal occupancy while execution/resource closure is unknown.
- Only the exact registered recipe may run: `sys.executable -m pytest -q --junitxml=.fleet-workflow-results.xml`; user-supplied command, path, environment override, test selection, plugin, or launcher options are rejected.
- Do not use `preexec_fn`. Namespace and cgroup control must use retained descriptors and explicit child/trampoline handshakes.

---

## Existing Interfaces and Gaps

`fleet_core/process/linux_cgroup_controller.py` currently creates a delegated cgroup v2 child and controls memory, swap, process count, CPU quota, process membership and closure. It does not own namespaces, source materialization, mounts, network isolation, or disk resources.

`tools/platform/workflow_sandbox_qualification.py` already defines `SandboxObservationProvider.acquire(root)`, `SandboxControllerHandle.fileno/observe/stop/confirm_closed/release`, `SandboxControllerClosure`, and `NodeSandboxQualificationProvider`. `_supported_controller()` always returns false and `live_linux_observation_provider()` always raises. This is the correct default until one concrete implementation passes the contract below.

`tools/platform/workflow_remote_test.py` defines `FixedTestExecutionProvider.prepare/verify_admission/execute` and checks `FixedTestExecutionAdmission` against the exact request, workspace, qualification and `SandboxPin`. NodeRuntime injects the provider but has no concrete production provider. The Node claim/recovery seam is being implemented separately; this plan must consume it and must not race-edit its files.

## Required Keeper Contract

The reviewed production controller is a concrete `SandboxControllerHandle` that retains all of the following as one resource domain:

1. The original `RetainedSandboxRoot` lineage and administrator-delegated cgroup parent/child descriptor identities.
2. The exact keeper process PID, process start time, pidfd where available, boot identity, user/mount/PID/network namespace descriptor identities, and keeper scope ID.
3. The mounted source tree and installed runtime as read-only objects; the exact writable roots for home, temp, pytest cache, JUnit and bounded report; and a machine-verifiable manifest that accounts for every writable mount/resource.
4. Network isolation, dropped capabilities, seccomp profile, cgroup memory/CPU/process limits, and the exact fixed runner profile digest.
5. Idempotent stop and independent closure evidence proving no keeper/descendant remains, all cgroup processes are gone, writable resources are detached/closed, namespace FDs are no longer retained by child processes, and the exact original resource scope has closed.

Observation must read the actual keeper's `/proc/<pid>/{stat,status,mountinfo,cgroup,ns/*}` and retained namespace descriptors, never Node `/proc/self/ns`. It must parse bounded inputs, verify PID start time before and after observation, and reject PID reuse, namespace replacement, mount movement, writable mount omissions, changed source/runtime identity, unexpected network routes/interfaces, unexpected effective capabilities, missing seccomp, and cgroup limit drift.

If the existing `bubblewrap` launcher cannot provide a stable keeper and a complete mount/resource inventory, stop at the design review checkpoint. Do not adapt its command string into authority. The fallback must be an explicit keeper process protocol, not a looser boolean observer.

## File Ownership and Dependencies

| Owner | Files | Responsibility |
|---|---|---|
| Root | New `fleet_core/process/linux_sandbox_keeper.py`; new `tests/test_linux_sandbox_keeper.py`; this plan | Exact retained keeper lifecycle, observation parser, mount manifest and closure evidence; root integration/review. |
| Node/Journal worker | `tools/platform/journal.py`, `tools/platform/node_client.py`, `tools/platform/node_executor.py`, `tools/platform/workflow_remote_test.py`, matching Node tests | First claim, command-to-provider handoff and manual-only recovery; do not overlap keeper files. |
| Isolation/provider worker (later phase) | `tools/platform/workflow_sandbox_qualification.py`, `fleet_core/workflow/node_sandbox_identity.py`, provider tests | Add only exact reviewed concrete controller to `_supported_controller`, implement `live_linux_observation_provider`, qualify and pin retained authority. Wait for keeper API freeze. |
| Backup worker | `hub/infrastructure/platform_backup.py`, schema2 history tests and plans | Frozen restore/quarantine and admitted history validation; no Node runtime dependency. |
| Docs worker | `docs/development/agent-workbench/*`, `docs/development/agent-workbench/tarobird-comparison.md` | TaroBird comparison and roadmap; avoid editing this implementation plan. |

No two workers may modify the same path at once. Root freezes keeper interfaces before provider integration. The dependency order is: history and atomic dispatch evidence → Node first-claim/recovery seam → keeper local contract → exact provider integration → live Linux qualification → receipt/publication/settlement/control/backup closure → final release audit.

## Task 1: Freeze the Linux Keeper Observation and Mount Contract

**Files:** Modify this plan only until Root review passes; then create `fleet_core/process/linux_sandbox_keeper.py` and `tests/test_linux_sandbox_keeper.py`.

- [ ] **Step 1: Audit existing process and sandbox primitives.** Read `fleet_core/process/linux_cgroup_controller.py`, `fleet_core/process/linux_cgroup_exec.py`, `fleet_core/workflow/linux_launcher.py`, `fleet_core/workflow/node_sandbox_identity.py`, `fleet_core/backends/sandbox.py`, `tools/platform/workflow_remote_test.py`, and `tools/platform/workflow_sandbox_qualification.py`.
- [ ] **Step 2: Record the exact mount manifest.** Define canonical fields for keeper scope, source root identity/digest, runtime/base/venv read-only roots, writable home/temp/cache/report roots, mount target, mount ID, device/inode, read-only flag, resource budget, network policy, seccomp profile digest and cgroup scope. Reject unlisted writable mounts and duplicate/alias targets.
- [ ] **Step 3: Define the observation value.** Use a frozen typed value with exact Linux boot ID, PID/start-time, host identity, all four namespace identities, mount namespace digest, source/runtime digests, writable-resource digest, launcher/profile digest, cgroup control-domain digest and parsed resource limits. Do not add an `is_qualified` boolean.
- [ ] **Step 4: Define acquisition and ownership.** `LinuxSandboxKeeper.acquire(root, *, limits, profile)` must require an exact original `RetainedSandboxRoot`, a caller-supplied delegated cgroup parent FD, and one built-in reviewed profile. It returns a retained controller or a typed uncertain error carrying the original controller/recovery object.
- [ ] **Step 5: Define bounded observation and closure APIs.** `observe()` returns only parsed facts; `stop()` fences new children and requests full descendant termination; `confirm_closed()` re-reads process identity, cgroup events/procs, mount resources and keeper lifetime; `release()` closes descriptors only after the original closure evidence is accepted.
- [ ] **Step 6: Review threat assumptions.** Root checks the contract against `FixedTestExecutionProvider`, NodeJournal first claim, fixed runner artifact paths, source receive trust, backup frozen restore and cgroup limitations. If the host cannot expose required identities or the launcher cannot prove ownership, keep the concrete provider unavailable and write a narrower plan.

### Task 1/2 delegated observation slice (2026-12-04)

Root delegated only this plan, `fleet_core/process/linux_sandbox_keeper.py` and
`tests/test_linux_sandbox_keeper.py` to the observation worker. This is a narrower
API than the future complete keeper and does not implement Task 3–6:

- Pure bounded `parse_proc_stat`, `parse_proc_status`, `parse_proc_cgroup`,
  `parse_mountinfo` and `parse_namespace_link` return frozen typed facts. Every
  proc text input is bytes, newline terminated, UTF-8 strict, at most 64 KiB;
  mountinfo contains at most 256 mounts and canonical paths at most 4096 bytes.
- `KeeperMountManifest` contains exact `ExpectedMount` records (mount ID,
  parent ID, device major/minor, filesystem root, target, mount/super options,
  filesystem type/source, protected role and optional writable byte budget).
  Every mount must match; writable source/runtime mounts and writable aliases
  of their underlying device/root range are rejected. A declared byte budget
  is a policy expectation, not proof of quota enforcement. Disk qualification
  remains unavailable.
- `RetainedKeeperProcObserver.open(proc_directory_fd, *, expected_pid,
  expected_start_time, mount_manifest, expected_cgroup)` receives a trusted
  keeper proc directory FD. Production requires real Linux procfs and nsfs;
  fixtures explicitly patch those private filesystem checks. The observer
  retains its duplicate proc directory and namespace directory/FDs, reads the
  keeper's exact user/mnt/pid/net namespace links, verifies FD inode identities,
  and compares with independently read Node namespaces. All four must differ.
- `observe()` rechecks retained directory/link identities, exact process PID
  and start-time before and after reading status/cgroup/mountinfo, unchanged
  namespace identities and mount manifest, plus boot ID stability. Status must
  establish no-new-privs, seccomp filter mode and zero capability sets. A
  successful snapshot describes observations only; execution, qualification,
  closure and release authority are always false.
- Any failure after retaining a descriptor carries the exact observer in
  `KeeperObservationError.retained_observer`; descriptors remain retained.
  `close_observation_handles()` closes only the observer's own duplicate FDs,
  including after failure, and has no stop/unmount/cgroup/resource-release
  effect. This does not supply resource closure proof. The actual controller
  remains responsible for retaining its own authority and reconciling the
  original resource domain. There is no process/resource control API here.

The existing launcher does not expose retained keeper/mount ownership. This
slice therefore cannot be adapted into an execution provider by treating its
snapshot as authority. Root review and the remaining lifecycle/profile/live
qualification tasks are still required.

### Observation slice verification record (2026-12-05)

- Initial TDD RED: the focused module failed collection with `ImportError:
  cannot import name 'linux_sandbox_keeper' from 'fleet_core.process'` before
  the implementation file existed. Additional stat ULONG_MAX and mount
  missing-parent/self-parent/cycle tests produced `4 failed, 54 passed` before
  their corresponding parser fixes.
- Pure parser/observer fixture checks cover PID/start-time before/after reads,
  bounded real file reads, namespace link/FD dev+inode/nsfs/kind checks, all
  four observer namespace comparisons, symlink rejection, boot/context drift,
  mount parent graph, complete mount policy, protected writable aliases,
  capability/NoNewPrivs/seccomp fields and closure-authority separation.
- Focused command: `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. /opt/homebrew/bin/python3
  -m pytest -q -p no:cacheprovider --tb=short tests/test_linux_sandbox_keeper.py`
  → **79 passed in 2.66s**. The same command with additional modules
  `tests/test_linux_cgroup_controller.py tests/test_linux_workflow_launcher.py
  tests/test_workflow_node_sandbox_identity.py
  tests/test_workflow_node_sandbox_qualification.py` → **220 passed, 3 skipped
  in 2.26s**. The skipped tests are not qualification passes.
- `ruff check` and `py_compile` on the two owned Python files, UTF-8/no-BOM
  validation and `git diff --check` on all three owned paths passed.
  This record deliberately does not complete the full Task 1 observation
  value (source/runtime content digest, network routes and cgroup control
  limits), Task 2 production profile, Task 3 lifecycle, or Tasks 4–6.
- No process, cgroup, mount, source materialization or Linux test workload was
  created. No live Linux qualification was attempted on this macOS host.
  The provider and production execution gates remain unavailable.

## Task 2: Failure-First Procfs and Mount Manifest Parser

**Files:** Create `fleet_core/process/linux_sandbox_keeper.py`; Create `tests/test_linux_sandbox_keeper.py`.

- [ ] **Step 1: Write parser RED tests.** Use bounded fixture text to cover correct proc stat parsing (including `comm` containing spaces/parentheses), PID/start-time mismatch, malformed/multiple namespace links, missing mount IDs, duplicate mount targets, escaping mount paths, unexpected writable mounts, missing expected writable resources, source/runtime writable aliases, malformed cgroup membership, missing seccomp filter and nonzero capability set.
- [ ] **Step 2: Verify the RED.** Run `PYTHONDONTWRITEBYTECODE=1 python3 -m pytest -q -p no:cacheprovider --tb=short tests/test_linux_sandbox_keeper.py`; capture the missing module or exact parser failure before implementation.
- [ ] **Step 3: Implement bounded parsers.** Bound each procfs read to 64 KiB, mount count to 256, namespace entries to the exact supported set, path bytes to 4096, and total manifest bytes to 256 KiB. Reject malformed UTF-8, duplicate/unknown fields, truncated lines, bool-as-int values, unsafe IDs and unknown mount options.
- [ ] **Step 4: Verify parser GREEN.** Rerun focused parser cases and assert canonical digest stability for identical identity snapshots and digest change for every security-relevant field.

## Task 3: Retained Namespace Keeper Lifecycle

**Files:** Modify `fleet_core/process/linux_sandbox_keeper.py`; Modify `tests/test_linux_sandbox_keeper.py`.

- [ ] **Step 1: Write lifecycle RED tests.** Cover `acquire → observe → stop → confirm_closed → release`; stale keeper PID reuse; namespace FD identity replacement; stop timeout; cgroup remains populated; child survives; mount resource fails to detach; release before closure; repeated stop/closure; partial acquisition failure retaining exact authority; and concurrent stop/observe races.
- [ ] **Step 2: Verify lifecycle RED.** Run focused tests and capture failures for every missing lifecycle contract.
- [ ] **Step 3: Implement exact ownership.** Duplicate only approved FDs with CLOEXEC rules; record `pidfd_open`/PID start-time; open namespace FDs from the keeper PID; verify namespace inode identities before/after every observation; refuse controller replacement; on stop use the original cgroup `stop()` and keeper control channel, then require both controller closure and keeper exit before release.
- [ ] **Step 4: Implement uncertain recovery.** Any partial acquisition or lost control channel returns/retains the exact controller object and all still-open descriptors. Never reconstruct authority from scope ID, serialized observation, path, PID alone or a copied closure DTO.
- [ ] **Step 5: Verify lifecycle GREEN.** Run the focused lifecycle suite, Ruff and `py_compile`; assert the original process and cgroup fixtures remain unchanged after injected failures.

## Task 4: Fixed Mount and Runner Profile

**Files:** Modify `fleet_core/process/linux_sandbox_keeper.py`; Create `tests/test_linux_sandbox_keeper_profile.py`.

- [ ] **Step 1: Write profile RED tests.** Reject caller argv/path/env; validate exact Python/pytest argv; require source/runtime read-only mount identities; require exact writable mount set; reject symlink/special-file report targets, pre-existing JUnit, target alias, hardlink escape, writable source parent, unapproved plugin, network access and missing resource bounds.
- [ ] **Step 2: Verify the RED.** Run the profile module before implementation and retain the exact failure.
- [ ] **Step 3: Implement one immutable profile.** Build the fixed recipe from trusted registered values only; mount the source and runtime read-only; mount only pre-created isolated writable destinations; deny outbound network and drop capabilities; require seccomp and cgroup policy identities to match the reviewed profile digest.
- [ ] **Step 4: Keep temporary writes recoverable.** Each write root belongs to the same keeper/cgroup domain, is bounded by the persisted disk policy, and remains attached/occupied until stop evidence proves cleanup. If an enforceable disk bound cannot be established, reject the provider profile.
- [ ] **Step 5: Verify profile GREEN.** Run parser/profile suites, existing `tests/test_workflow_runner_source.py`, `tests/test_workflow_sandbox.py`, and `tests/test_linux_cgroup_controller.py`; assert all v1 sandbox contracts remain unchanged.

## Task 5: Integrate the Exact Concrete Controller with Qualification

**Files:** Modify `tools/platform/workflow_sandbox_qualification.py`; Create/modify `tests/test_workflow_node_sandbox_qualification.py` only after keeper review.

- [ ] **Step 1: Write integration RED.** A fake subclass and arbitrary controller object remain rejected; only the exact concrete keeper class (or an explicitly versioned final wrapper type) is accepted. The provider returns all required `SandboxSlotObservation` fields from the actual keeper and uses object identity for pin, close and release.
- [ ] **Step 2: Implement the reviewed boundary.** `_supported_controller()` uses exact `type(controller) is LinuxSandboxController`; `live_linux_observation_provider()` constructs only the administrator-configured keeper factory and fails closed when Linux, cgroup delegation, namespaces, mount isolation, seccomp or disk policy is unavailable.
- [ ] **Step 3: Integrate Node provider seam.** Resolve owner/context/qualification through trusted local admitted state, not the request DTO. `prepare()` acquires and pins before source materialization; `verify_admission()` validates the exact original pin and command/context digest; `execute()` performs only the registered fixed recipe, verifies result/JUnit, closes the domain before returning, and emits a terminal proof linked to command digest and args hash.
- [ ] **Step 4: Preserve no-provider behavior.** Node claims that lack a complete trusted provider remain refused; recovered `manual_only` commands with missing/unknown journal facts never reprepare or rerun and retain occupied unknown state.
- [ ] **Step 5: Verify compatibility.** Run the Node first-claim/recovery tests, workflow sandbox identity/qualification tests, remote test v1/schema2 tests and old CommandJournal regressions. Do not mark existing RED green unless a real typed provider path reaches a correctly constrained runner.

## Task 6: Authorized Live Linux Qualification

**Files:** Create `tests/test_linux_fixed_test_sandbox_live.py`; Modify this plan and the final integration evidence.

- [ ] **Step 1: Check environment without side effects.** Record kernel, cgroup v2 controllers, user namespace availability, bubblewrap/launcher versions, seccomp support, tmpfs/quota support, delegated cgroup FD availability, and exact runtime/source fixture digest. Do not create or modify `/sys/fs/cgroup` or host mount state.
- [ ] **Step 2: Run only with delegated authority.** The live suite requires Linux, an explicit `FLEET_LIVE_FIXED_TEST_SANDBOX=1`, an externally provided delegated cgroup parent FD, and an isolated disposable fixture workspace. It launches the exact fixed runner once, observes namespaces/mounts/limits/network denial, captures a bounded JUnit artifact, stops a child with descendants, and proves cgroup and mount closure.
- [ ] **Step 3: Exercise failure recovery.** Crash the keeper at acquire, prepare, first claim, runner start, result publication and stop; verify no unknown state releases or replays the fixed recipe and every surviving descriptor/resource remains reconcilable.
- [ ] **Step 4: Record environmental limits.** Skips are recorded as unavailable evidence, never pass. No live test may use production data, a production node, a host `/sys/fs/cgroup` path, or an unreviewed privilege escalation.
- [ ] **Step 5: Decide the gate.** Root marks provider available only after independent review of live namespace, read-only source/runtime, writable resource bounds, network isolation, exact runner, child/descendant stop, complete closure and NodeJournal replay evidence. Until then `_supported_controller` remains false.

## Completion Evidence and Remaining Limits

- [ ] Parser/profile/lifecycle suites pass with all injected uncertainty cases.
- [ ] Existing cgroup, v1 sandbox, NodeJournal and command recovery regressions pass.
- [ ] Ruff, `py_compile`, UTF-8/no-BOM and `git diff --check` pass on owned paths.
- [ ] One authorized live Linux run supplies actual namespace/mount/cgroup/stop evidence; macOS fixtures are excluded.
- [ ] TaroBird/Fleet comparison and workbench delivery index this plan and current gate status.
- [ ] Root final review confirms Node consumer, authenticated terminal receipt, ArtifactStore publication, zero-provider settlement, control/recovery, reader-21 admitted-history backup and frozen restore all meet the separate release plan.

No checklist item in this plan is currently marked complete. This plan describes the next physical-authority phase only; it does not state that the keeper, Node execution, live qualification, settlement, backup, or release has been completed.
