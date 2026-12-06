# Linux Fixed-Test Controller Implementation Plan

## Root environment inventory (2026-12-05)

A read-only SSH probe of the existing `authorized-linux-node` verification host confirmed
Linux `6.12.107+deb13-cloud-amd64`, Python `3.13.5`, cgroup v2 with
`cpuset cpu io memory hugetlb pids rdma misc`, and `libseccomp.so.2`. The queried
interpreter does not have pytest installed. This probe read kernel, interpreter
and cgroup metadata only; it did not create a cgroup, run the sandbox controller,
modify a service, install packages or qualify an execution environment.

The next live test must prepare a task-owned runtime and an isolated delegated
cgroup, retain the exact source snapshot and raw results, then exercise actual
controller acquisition, fixed pytest, confinement, stop and closure. Access to
the host or a writable cgroup root is not itself qualification evidence.

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans. Root owns integration and production qualification. This worker owns only the files listed below and does not stage or commit.

**Goal:** Implement a concrete Linux resource domain that owns one namespace keeper, a single fixed pytest invocation, read-only source/runtime mounts, bounded writable tmpfs resources, cgroup descendants, and independently checked teardown.

**Architecture:** The existing cgroup trampoline claims the helper before it can create namespaces or fork. An isolated Python helper creates a new user/mount/network/PID namespace, maps only the current host uid/gid, creates a private bounded tmpfs root, mounts only retained source/runtime descriptors read-only, pivots into that root, drops every capability, installs no-new-privs plus a fixed seccomp deny policy, and becomes PID 1. A private inherited sequenced socket accepts the fixed `execute` operation at most once; the parent retains the original process, pidfd, proc/ns descriptors, cgroup and filesystem identities. Stop fences execution and kills the entire cgroup; closure additionally requires keeper pidfd exit, reaped broker, empty cgroup, closure of retained mount/root/namespace descriptors and unchanged original source/runtime identities before cgroup release.

**Tech Stack:** Python 3.10+, libc unshare/mount/pivot_root/prctl, libseccomp, Linux cgroup v2, pidfd, descriptor-relative filesystem operations, pytest fixtures and opt-in live Linux tests. No new package or binary downloads.

## Global Constraints

- Work on `codex/tarobird-deep-development`; preserve all unrelated uncommitted work and the primary `main` worktree.
- Owned files: `fleet_core/process/linux_sandbox_controller.py`, `fleet_core/process/linux_sandbox_keeper_exec.py`, `tests/test_linux_sandbox_controller.py`, this plan. Existing proc observer/cgroup modifications require prior interface notice to Root.
- No changes to tools/platform qualification/provider gates, Hub consumers or existing integration RED tests. Local tests do not enable `_supported_controller`.
- All new text uses UTF-8 without BOM; no stage, commit, push or release.
- No arbitrary argv, environment, launcher, runtime path or test selection is accepted. The sole runner is the current registered interpreter with `-m pytest -q --junitxml=.fleet-workflow-results.xml` and a fixed minimal environment.
- Every process belongs to the original cgroup before namespace setup. No `preexec_fn`; no user workload runs before the parent independently observes the actual keeper.
- Proc reads and protocol messages are bounded to 64 KiB, mount count to 256, paths to 4096 bytes. Runtime/source inventory traversal is bounded by explicit entry/byte ceilings and checks identity before and after reading.
- Writable resources are separate tmpfs domains with exact byte/inode bounds: home, temporary files, pytest cache and the JUnit file. The root tmpfs is remounted read-only. Runtime/source are read-only descriptor binds; the source must contain empty reserved pytest/JUnit mount stubs.
- A timeout, child exit, DTO, missing receipt, pidfd exit or cgroup-empty fact alone cannot prove full resource closure. Unknown failures retain the exact original controller and descriptors.
- Live tests require Linux, `FLEET_LIVE_FIXED_TEST_SANDBOX=1`, an administrator-supplied delegated cgroup FD, and a disposable source fixture. macOS skips are unavailable evidence.

## File and API Map

| File | Responsibility |
| --- | --- |
| `fleet_core/process/linux_sandbox_controller.py` | Fixed profile, descriptor inventory, helper launch/protocol, retained proc/pidfd/cgroup domain, independent observations, fixed-once execution, stop/closure/release. |
| `fleet_core/process/linux_sandbox_keeper_exec.py` | Trusted internal helper only: user/ns mapping, fixed FD mounts, tmpfs limits, pivot, capability drop/seccomp, PID-1 child/reap loop, bounded result protocol. |
| `tests/test_linux_sandbox_controller.py` | Failure-first fixture lifecycle/profile tests and a distinct opt-in real Linux test. |
| This plan | Exact architecture, evidence, live limits and integration handoff. |

The composition API is `LinuxSandboxController.acquire(root, *, delegated_parent_fd, limits)` where `root` is the exact retained root object supplied by trusted composition, and `limits` is the frozen fixed controller profile. `execute()` accepts no argv/path/env; `observe()`, `stop()`, `confirm_closed()` and `release()` act on the same retained instance. A failure after acquisition carries `retained_controller` or the original cgroup recovery authority. Frozen results describe bounded output/JUnit and never claim production qualification.

### Deferred materialization seam (2026-12-05)

`acquire(..., defer_materialization=True)` is a development seam for the
required two-phase lifecycle. It allocates the same retained cgroup/helper,
runtime descriptors and namespace with only the controller-owned empty
`.pytest_cache` directory and zero-length JUnit file in the source root. The
legacy default remains source-ready and still requires those objects before
acquisition.

After the trusted admission owner has independently completed qualification and
pinning, it may call `open_source_materialization()` once. The returned
`SourceMaterializationHandle` exposes only a duplicate descriptor for the
retained source root; it contains no path, argv, environment or execution
permission. Authenticated extraction must remain inside that descriptor-scoped
window. Closing the handle is required before `seal_source()`; sealing hashes
the populated tree, updates the controller digest and re-observes the same
keeper/domain. A second materialization window, an open handle, an empty
materialized tree, a changed retained identity, or a mutation after sealing
fails closed. `execute()` requires a successful seal.

This seam does not itself implement admission, pinning, source receipt
authentication or production qualification. It remains unavailable on the
default path and does not change `_supported_controller()` or the live provider
gate. The Node owner must still bind the exact provider pin and receipt to this
same controller before using the seam; the local tests exercise descriptor and
state transitions only and are not Linux confinement evidence.

Fresh fixture evidence for this addition is `53 passed` in
`tests/test_linux_sandbox_controller.py`. The opt-in Linux qualification test
remains separately skipped when delegated cgroup authority is absent.

### Retained-authority observation audit (2026-12-05)

The deferred handle now has an independent controller-side authority record:
the controller retains the exact issued handle object, duplicate descriptor and
`(device, inode, mode, permissions)` identity. `fileno()` and `close()` verify
all three against that record. A shallow copy, a fabricated handle with copied
fields, an `object.__setattr__` descriptor swap, a replaced controller source
FD, or a close-after-FD-reuse attempt cannot borrow or reopen the materialization
window. Close remains idempotent for the exact original handle, while the
single-use materialization fence prevents a second window. `seal_source()`
rechecks the original source FD identity and post-materialization observation;
an observation failure rolls the source back to unsealed and fences the
retained domain as uncertain.

The local regression matrix covers identity continuity before and after seal,
pre-seal execution refusal, forged/copy handles, replacement source FDs,
concurrent close, and no second materialization. Fresh controller evidence is
`57 passed`; keeper/cgroup adjacent evidence remains `175 passed, 1 skipped`.
These are descriptor/state contract tests and do not establish Linux namespace
qualification.

The handle authority registry is a weak-key registry keyed by the exact handle
object, protected by its own lock. It does not use `id(handle)` or a global
integer identity that could be reused after garbage collection. The controller
also retains the exact live handle, descriptor and descriptor identity, so a
copied handle or mutated private field cannot pass by matching stale values;
registry cleanup occurs before the original descriptor is considered closed.

### Closure issuance binding remains a deliberate RED

`SandboxClosureEvidence` currently binds only the retained controller scope,
cgroup, observation, process-close and resource-close digests. It has no
command ID, command digest, context/dispatch binding, Node boot identity,
physical resource key, qualification digest, execution-result digest or
issuer provenance. Serializing or copying this five-field value cannot produce
the shared DAG fixed-test physical closure envelope and must not authorize
publication or settlement. The Node/closure owner must add a separate
authority-issued binding after the original admitted pin and captured result
are available; this controller slice intentionally leaves that integration RED
and does not open any gate.

## Task 1: Freeze Composition and Write Lifecycle/Profile RED

- [ ] Read the cgroup controller/trampoline, proc observer, launcher, sandbox identity values and qualification ABC. Resolve core/tools dependency ownership with Root before adding an import across that boundary.
- [ ] Notify Root of the minimal proposed cgroup spawn extension: an optional validated `pass_fds: tuple[int, ...] = ()`, preserved through the existing trampoline to the trusted helper. Keep the cgroup FD closed before helper execution.
- [ ] Write tests importing the new controller and exercising invalid scalar/profile, single execution, pre-observation denial, partial launch retention, PID/ns/mount/cgroup drift, stop timeout, populated cgroup, keeper survival, descriptor close failure, release-before-closure and copied/mutated evidence.
- [ ] Run `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. /opt/homebrew/bin/python3 -m pytest -q -p no:cacheprovider --tb=short tests/test_linux_sandbox_controller.py`; preserve the missing-module RED.

## Task 2: Implement the Fixed Namespace Helper

- [ ] Accept only inherited numeric FD/scalar configuration from the original parent. Reject duplicate/missing descriptors, bool-like scalars, oversized messages, unsupported operation names and malformed canonical payloads.
- [ ] Unshare user namespace, write `setgroups=deny` and one uid/gid mapping, then unshare mount/network/IPC/UTS and create the PID namespace. Set recursive mount propagation private before mounting anything.
- [ ] Mount the dedicated tmpfs root, source and runtime FD binds, fixed home/temp/cache tmpfs and bounded JUnit-file tmpfs. Require source mount stubs to be original empty regular/directory objects, never symlinks or hardlinks. Pivot root and detach the old host root.
- [ ] Close all inherited host/cgroup/source/runtime/root descriptors before accepting a runner. Drop capability sets and bounding set, set no-new-privs, and install the reviewed libseccomp rules blocking networking, namespace/mount escape, ptrace/process memory/FD stealing, bpf/perf/io_uring and other privileged mechanisms.
- [ ] Send a ready message from the actual keeper only after setup. Accept `execute` once, close control FD in the runner, start only the fixed recipe, bound captured output/JUnit and reap children. On control loss exit and let the original cgroup owner stop the full domain.

## Task 3: Implement Retained Controller and Independent Observations

- [ ] Retain the original root, cgroup child, helper process, pidfd and actual `/proc/<keeper-pid>` directory; require exact PID/start-time, real procfs/nsfs and distinct user/mnt/pid/net identities via the existing observer.
- [ ] Independently inventory all mounted targets. Match source/runtime dev+inode with retained source/runtime descriptors, readonly flags, exact writable targets and tmpfs capacities; reject any unlisted mount, extra writable alias or propagated mount. Record original immutable content/inode snapshots and read back cgroup limits on every observation.
- [ ] Independently check keeper network interfaces/routes and its status capabilities/no-new-privs/seccomp before permitting `execute()`. Verify the helper's fixed profile digest; no helper-provided boolean or serialized observation grants permission.
- [ ] Atomically fence the sole execution under the controller lock before sending the command. A lost response stays occupied and never reruns. Return bounded stdout/stderr/JUnit with exact digests only after the sole runner response is validated.

## Task 4: Implement Stop, Closure and Recovery

- [ ] Fence execute first, use original cgroup `stop()` and pidfd/process identity checks, and wait for the original helper/broker to reap. Stop failure retains the same controller and all remaining descriptors.
- [ ] `confirm_closed()` independently requires cgroup-empty evidence, pidfd exit, original process reaping and unchanged source/runtime objects. Close only controller-owned proc/root/ns/mount handles after no cgroup process remains; failure keeps recovery state and prevents release.
- [ ] Record one original frozen closure object plus its private immutable snapshot. Repeated closure is idempotent; copied/mutated evidence cannot authorize release. `release()` rereads cgroup emptiness and removes only the exact original scratch directory before original cgroup release.
- [ ] Exercise acquisition failure at every resource boundary and stop/observe/execute races with fixtures. No failure silently rebuilds authority from paths/PIDs or releases unknown occupancy.

### Root lifecycle review follow-up (2026-12-05)

The independent review found and reproduced a P1 race in the first draft: two
`confirm_closed()` calls could both read the same retained descriptor while the
cleanup lock was released, so the second close could hit an unrelated file
descriptor after numeric FD reuse. The controller now has a dedicated
`_lifecycle_lock` covering descriptor use and ownership transitions in
`observe()`, `execute()`, `confirm_closed()`, and `release()`. The result socket
lock remains separate. `stop()` still fences state and invokes the original
cgroup authority before touching the result socket, so a blocked runner cannot
prevent physical stop.

The regression `test_concurrent_confirm_closed_cannot_close_reused_fd` failed
against the old implementation and passes after the fix. A concurrent release
regression also proves that `_release_kernel()` runs once and the second caller
waits for the closed state. Fresh local controller/keeper/cgroup evidence is
`171 passed, 1 skipped in 1.22s`; the skip is the opt-in live Linux qualification and
does not prove namespace, cgroup, network or physical-stop behavior on macOS.

### Root recovery ownership review (2026-12-05)

After the lifecycle fix, Root reproduced a separate race between `stop()` and a second `stop()` or `confirm_closed()` following partial acquisition. Both callers could read the same single-use cgroup recovery object before the first caller installed its recovered controller. The second caller then consumed an already-transferred authority and reported `sandbox_stop_unconfirmed` or `sandbox_closure_unconfirmed`. The two parameterized regressions failed against the unchanged implementation (**2 failed, 49 deselected**).

`_recover_cgroup()` now serializes the complete ownership transfer under the common state lock. The second caller uses the original recovered controller rather than consuming the recovery object again. This lock does not wait on the result socket or execution lifecycle. Fresh controller/keeper/cgroup validation is **173 passed, 1 skipped in 1.88s**. Scoped safety Ruff, in-memory compilation and UTF-8/no-BOM checks passed. The skipped opt-in Linux case still requires actual delegated resources; these concurrency fixtures do not provide physical qualification.

## Task 5: Validate and Hand Off

- [ ] Focused fixture tests pass; run observer/cgroup/launcher/qualification regressions and `ruff check`, `py_compile`, UTF-8/no-BOM and owned-path diff checks.
- [ ] Opt-in Linux test creates only a disposable fixture under explicit delegated authority, runs the fixed pytest once, checks ro source/runtime, bounded tmpfs, denied network, descendant stop and full closure. Record skip separately from pass.
- [ ] Root reviews the concrete implementation and exact evidence before any provider integration. Report remaining kernel/environment limitations precisely; keep production qualification unavailable until real Linux and the whole Node/Hub chain pass.

### Runtime root symlink boundary follow-up (2026-12-05)

The first remote Linux inventory was refused with `sandbox_symlink_escape` while
hashing the ordinary usr-merged runtime layout (`/lib`, `/lib64`, and `/usr`
aliases). This was a valid fail-closed result: the old inventory retained only
one lexical target per descriptor, so an absolute loader link could resolve to a
runtime directory that was not present in the allowed-root tuple.

The controller now treats a runtime directory's lexical path and its canonical
`realpath` as two explicit mount aliases, while opening the descriptor only
from the canonical directory with `O_DIRECTORY|O_NOFOLLOW`. It compares the
canonical path with `/proc/self/fd/<descriptor>` immediately after opening;
parent rebinding or a changed descriptor target returns
`sandbox_runtime_target_changed`. Absolute, empty, dot, parent, `/fleet/*`,
root, NUL-containing and non-absolute targets are rejected before resolution.
The canonical and lexical aliases are still deduplicated by device/inode and
subject to the existing nested-root, descriptor identity, digest and mount
manifest checks. Runtime symlinks are allowed only when their resolved lexical
target is contained by one of these retained aliases; source links and links
outside the retained runtime boundary remain rejected by `_tree_digest()`.

Focused controller evidence after this change is **60 passed**. The added cases
cover usr-merge alias preservation, isolated/parent target rejection and
post-open `/proc/self/fd` target mismatch. This is a packaging and inventory
boundary fix only. It does not qualify the Linux namespace, cgroup, network,
seccomp, process/resource closure or Node/Hub receipt chain; the live Linux
qualification remains separately opt-in and all production gates remain off.

### Root usr-merge runtime alias repair (2026-12-05)

The current committed controller was replayed on `authorized-linux-node` with a verified
247,511-byte core source archive (SHA-256
`7c5a16f9693b26534141de3251ceff3409a42b77abc36a67c94485a2a2f3f2ca`).
The inventory-only probe created no cgroup or namespace and reproduced
`sandbox_symlink_escape`: `/lib/bfd-plugins/liblto_plugin.so` points to
`../../libexec/gcc/x86_64-linux-gnu/14/liblto_plugin.so`. On the host `/lib` is a
symlink to `/usr/lib`, so the actual target is `/usr/libexec/...`; independently
binding `/lib` as a directory changes that target to `/libexec/...` inside the
sandbox. The previous dual-bind alias repair does not preserve this semantic.

Root owns this follow-up in `linux_sandbox_controller.py`,
`linux_sandbox_keeper_exec.py` and `tests/test_linux_sandbox_runtime_aliases.py`.
Keep the existing inventory/containment limits; mount canonical retained runtime
roots once and reconstruct only bounded, validated aliases as symlinks within
the private root before it becomes read-only. Alias destinations must be within
a retained canonical runtime mount; alias paths cannot overlap mounts, each
other, or `/fleet`/`/.old-root`. Include aliases in runtime provenance and the
trusted keeper configuration. This is necessary runtime packaging work, not
production qualification or execution authorization.

- [ ] Reproduce the same relative-link semantics with a local filesystem test.
- [ ] Validate canonical mounts plus bounded acyclic aliases in controller/helper.
- [ ] Prove source confinement/invalid aliases remain rejected and original
  controller/keeper/adapter regressions pass.
- [ ] Repeat the remote inventory probe, retain raw results, and address any
  next failure before claiming a usable Linux execution environment.

Root stage-summary checkpoint (2026-12-05, HEAD `d9abdc64` plus uncommitted
runtime changes): the controller now collects lexical/canonical aliases before
opening and hashing the retained canonical roots. The keeper recreates only
validated symlinks, and the runtime digest includes the alias mapping. The local
alias/controller/keeper/adapter selection completed with **161 passed in 3.54s**:

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:tests python3 -m pytest -q -p no:cacheprovider \
  tests/test_linux_sandbox_runtime_aliases.py tests/test_linux_sandbox_controller.py \
  tests/test_linux_sandbox_keeper.py tests/test_linux_sandbox_controller_adapter.py --tb=short
```

The previously observed remote inventory failures remain unresolved by fresh
remote evidence: this stage-summary pass did not rerun SSH inventory or acquire
a live sandbox. The remote inventory, actual delegated cgroup/namespace tests,
physical-stop qualification and production availability remain open. Local
filesystem/descriptor fixtures establish only the stated packaging contracts.

Raw evidence is retained at remote
`/var/tmp/agent-fleet-linux-qualification-rtiw7nt5` and local
`/var/folders/6k/ywx2jbq15glcz4g_qr_wrmcc0000gn/T/agent-fleet-linux-qualification-rmh8d2j9`.

### Bounded portable runtime and exact ELF mounts (2026-12-05 continuation)

The fresh archive `b0872e16b7fa834dc46e96d20fb98b9f848595aeeee9b2c6822d59ebb9c9a234`
(251,501 bytes) was verified on the existing acceptance host. With system
Python 3.13, aliases now resolve correctly, then inventory refuses
`/usr/bin/awk -> /etc/alternatives/awk`. With the already installed portable
Python 3.11.18, the unwanted whole `/usr/lib` mount instead fails at the GCC
plugin link into `/usr/libexec`. Hashing only the portable Python prefix
succeeds: 5,380 entries, digest
`9bfe4cab22a1321358916f998194a8c45267297e3df4cd3cb0e8ec9e93bd05a8`.
This is inventory evidence only. Raw files are retained in remote
`/var/tmp/agent-fleet-linux-qualification-ngcrkkth` and local
`/var/folders/6k/ywx2jbq15glcz4g_qr_wrmcc0000gn/T/agent-fleet-linux-qualification-7wop2bs4`.

The fix must remove broad host-tree retention, not expand allowed roots into
`/etc` or ignore escaping links. A supported Node runtime is a bounded portable
Python installation with pytest available in that installation. The fixed
interpreter/argv remains the running Node's registered interpreter; callers
cannot supply an executable, argv, arbitrary library search path or environment.

**File ownership:** the inventory worker owns
`fleet_core/process/linux_runtime_inventory.py` and
`tests/test_linux_runtime_inventory.py`. Root owns the controller/keeper
integration, `tests/test_linux_sandbox_runtime_files.py`, existing alias tests
and this plan. Node/provider and settlement workers do not modify these paths.

**Inventory interface:**

```python
def discover_runtime_dependencies(*, executable: str, prefix: str) -> tuple[tuple[str, str], ...]:
    """Return bounded lexical/canonical native library and loader paths."""
```

The implementation reads bounded ELF64 little-endian x86_64/aarch64 headers,
program segments and dynamic strings for the interpreter and extension modules.
It resolves `DT_NEEDED` recursively within the prefix and fixed system library
locations, with bounded `$ORIGIN` handling. It executes no `ldd`, loader or
other external command. Missing dependencies, unsupported formats, unbounded
graphs and unsafe paths are explicit errors. It does not mount anything or
grant execution permission.

- [ ] Write inventory REDs for valid direct/transitive dependencies, loader
  aliases, malformed offsets/strings, missing libraries, forbidden search roots,
  excessive entries and unsupported architecture; implement the bounded reader.
- [ ] Add Root REDs proving `_runtime_content_digest()` hashes regular files
  repeatedly without trusting file offsets, detects changes, rejects hardlinks
  and special files, and retains directory hashing behavior.
- [ ] Extend keeper runtime FD validation to exact regular files or directories.
  For a file mount, create only its private-root parent chain and an exclusive
  empty target; bind/remount read-only. Reject overlapping targets, source or
  old-root aliases and unexpected descriptor types before namespace setup.
- [ ] Have `_open_runtime_roots()` retain only portable prefix roots and the
  inventory's exact native dependencies. Open with `O_NOFOLLOW`, confirm procfs
  descriptor targets, hash files/directories and bind lexical aliases into the
  same provenance. Broad `/usr`, `/usr/local`, `/lib` trees are unsupported.
- [ ] Re-observe the correct file/directory type, retained device/inode and
  content before execution and closure; verify private-root symlink aliases.
- [ ] Run focused fixtures, then repeat the same remote inventory with a fresh
  archive/manifest. Only after inventory succeeds prepare the task-owned pytest
  runtime and delegated live sandbox, preserving raw results and closure evidence.

Root fixture command:

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:tests python3 -m pytest -q -p no:cacheprovider \
  tests/test_linux_sandbox_runtime_files.py tests/test_linux_sandbox_runtime_aliases.py \
  tests/test_linux_sandbox_controller.py tests/test_linux_sandbox_keeper.py \
  tests/test_linux_sandbox_controller_adapter.py --tb=short
```
