# Linux cgroup Sandbox Controller Implementation Plan

> **For agentic workers:** This slice is intentionally limited to a broker/keeper-ready Linux cgroup controller. It must not enable the production workflow gate or replace the existing qualification provider.

**Goal:** Add a fail-closed, FD-relative Linux cgroup v2 controller and exec trampoline that can later be adapted by the Node sandbox keeper without `preexec_fn`, while preserving uncertain ownership until closure is proven.

**Architecture:** `LinuxCgroupController` receives an administrator-delegated parent cgroup directory FD. It validates the parent as a directory with the required cgroup v2 control files and no processes, creates one child using `mkdirat`/`openat` semantics, writes and reads back only bounded resource controls, and retains the child and parent descriptors. `linux_cgroup_exec.py` receives the inherited child FD, claims its own PID through `cgroup.procs`, verifies the claim, and calls `execvpe`; the parent never runs a command before the claim succeeds. Stop writes `cgroup.kill`, waits for `populated 0`, emits structured closure evidence, then removes the child by parent FD and closes descriptors. Any uncertain step keeps the exact controller object and descriptors available for reconciliation.

**Tech Stack:** Python 3.10+, Linux cgroup v2, `os.open`/`os.mkdir` with `dir_fd`, `subprocess.Popen(pass_fds=...)`, no `preexec_fn`, pytest, ruff.

## Implementation and verification record

- Initial process-domain controller/trampoline implementation: `157dbe4c`.
- Recovery hardening for failed limit initialization: `b010eae9` (`fix(sandbox): fence failed cgroup recovery`). The recovery authority now retains the original controller and keeps execution fenced/uncertain if recovery cannot validate and reapply limits.
- Root fresh local-fixture command: `PYTHONPATH=. python3 -m pytest -q tests/test_linux_cgroup_controller.py` → **34 passed, 1 skipped in 0.18s**. The skip is not a live qualification result.
- Root also verified Ruff CLI, `py_compile`, and `git diff --check` successfully. `python3 -m ruff` was unavailable in that environment; this was a module invocation issue, while the installed Ruff CLI passed.
- No authorized delegated parent FD was supplied for a live Linux run. Namespace, network, source-tree/Git, disk, Node keeper, receipt, journal, Usage settlement, and DAG execution qualification remain outside this delivered slice; production gates remain closed.

## Global Constraints

- Do not modify `tools/platform/workflow_sandbox_qualification.py`, Node runtime, Node executor, journal, consumer code, or root development documents.
- Do not enable any production capability or gate; this controller is only an adapter seam for later keeper integration.
- Do not claim macOS fixtures as Linux qualification evidence.
- Parent cgroup must be an administrator-delegated empty cgroup directory FD; path strings are never used for control operations.
- Every directory and control-file open uses `O_NOFOLLOW`, `O_CLOEXEC`, exact FD identity checks, and bounded reads/writes.
- `preexec_fn` is prohibited; process entry uses the separate inherited-FD trampoline.
- A failed stop, populated check, evidence check, or directory removal leaves the controller uncertain and retains its original descriptors.
- All created files use UTF-8 without BOM; no commit is made by this worker.

### Task 1: Freeze controller and broker interface with RED tests

**Files:**
- Create: `fleet_core/process/linux_cgroup_controller.py`
- Create: `fleet_core/process/linux_cgroup_exec.py`
- Create: `tests/test_linux_cgroup_controller.py`

**Interfaces:**
- `LinuxCgroupLimits(memory_bytes: int, process_count: int, cpu_quota_us: int, cpu_period_us: int)`
- `LinuxCgroupController.open(parent_fd: int, *, name: str, limits: LinuxCgroupLimits, closure_timeout_s: float = 2.0) -> LinuxCgroupController`
- `controller.fileno() -> int`, `controller.scope_id -> str`, `controller.spawn(argv, *, cwd, env=None) -> subprocess.Popen[bytes]`
- `controller.stop() -> None`, `controller.confirm_closed() -> CgroupClosureEvidence`, `controller.release() -> None`, `controller.close() -> CgroupClosureEvidence`
- `controller.uncertain: bool`, `controller.closed: bool`
- `linux_cgroup_exec.claim_self(cgroup_fd: int, *, pid: int, expected_parent_pid: int) -> None`
- `linux_cgroup_exec.main(argv: list[str] | None = None) -> int`

- [x] **Step 1: Write local-fixture tests.** Limits, identifier, parent/control validation, recovery identity, bounded parsing, fail-closed writes, trampoline claim and lifecycle races are covered by temporary-directory fixtures. These are local fixture tests, not Linux qualification.
- [x] **Step 2: Write opt-in Linux tests.** The live test requires Linux, `FLEET_LIVE_CGROUP_TESTS=1`, and an externally supplied delegated parent FD; it covers a spawned descendant, cgroup membership, kill, `populated 0`, and closure. No test creates or changes `/sys/fs/cgroup`.
- [ ] **Step 3: Preserve initial RED evidence.** The initial controller import-failure output was not retained, so this historical planning step is not claimed as verified. The later recovery fence had its own four failing regressions before `b010eae9`; final local results are recorded above.

### Task 2: Implement FD-relative validation and controls

**Files:** `fleet_core/process/linux_cgroup_controller.py`

- [x] **Step 1: Validate parent FD.** Duplicate and validate the delegated FD, require an empty process list, and read required controls by descriptor. Reject unsupported, non-cgroup-v2, symlinked, replaced, or unreadable resources.
- [x] **Step 2: Create the child.** Use validated bounded names and FD-relative directory operations; retain parent/child identity and reject replacement before controlling resources.
- [x] **Step 3: Write and read back limits.** Apply bounded `memory.max`, `memory.swap.max=0`, `pids.max`, and `cpu.max` values, then require normalized readback. Failed initialization retains its recovery authority and fences execution; no disk limit is claimed.
- [x] **Step 4: Implement closure state.** Stop, closure evidence, release, and descriptor retention follow the fail-closed lifecycle; uncertain or failed recovery preserves ownership and blocks spawn.

### Task 3: Implement the inherited-FD trampoline

**Files:** `fleet_core/process/linux_cgroup_exec.py`, `fleet_core/process/linux_cgroup_controller.py`

- [x] **Step 1: Implement claim.** The trampoline validates an inherited directory FD, checks parent identity around the PID claim, confirms membership, and rejects malformed or raced claims.
- [x] **Step 2: Implement spawn.** Spawn uses an isolated trampoline process, inherited descriptors, bounded argv, and a readiness handshake before the user command may run; it does not use `preexec_fn` and the target does not retain the cgroup authority.
- [x] **Step 3: Add local trampoline tests.** Temporary fake cgroup directories and monkeypatched process identities cover claim success, parent race, membership, symlink/type rejection, and bounded input; no live command is used by those unit tests.

### Task 4: Verify and hand off to keeper

- [x] **Step 1: Run local matrix.** Root fresh `tests/test_linux_cgroup_controller.py` result is `34 passed, 1 skipped in 0.18s`; Ruff CLI, `py_compile`, and `git diff --check` passed.
- [ ] **Step 2: Run existing process regression.** `PYTHONPATH=. python3 -m pytest -q tests/test_vm_command_scope.py tests/test_workflow_process_cancellation.py` and confirm no changes to existing `CommandScope` behavior.
- [ ] **Step 3: Run live Linux only when Root supplies an authorized delegated parent FD and sets `FLEET_LIVE_CGROUP_TESTS=1`.** Record live pass/skip separately; a skip is not a pass and does not enable production.
- [ ] **Step 4: Report broker/keeper handoff.** The future adapter must acquire this controller before source extraction, bind its `scope_id`/child identity into the retained provider, ensure all writable roots and namespace FDs are owned by the same controller, use the trampoline for every process, call `stop`/`confirm_closed`, and call `release` only after complete evidence. No controller method alone proves namespace, network, disk, or source-tree confinement.

## Gaps intentionally left for the keeper

- No namespace creation or namespace FD lifecycle is implemented here.
- No source materialization, Git metadata ownership, network isolation, seccomp, disk quota, or memory/process attack qualification is implemented here.
- No Node runtime, journal first-claim, schema-2 admission, terminal proof, or production capability wiring is changed.
- An authorized Linux fixture is required for real cgroup behavior; macOS local fixtures remain non-qualification tests.
