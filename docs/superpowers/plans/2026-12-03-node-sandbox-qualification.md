# Node Sandbox Identity and Qualification Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking. This plan is a design and implementation handoff; it does not enable the DAG execution gate.

**Goal:** Give the fixed-test Node a concrete, fail-closed runtime interface for stable sandbox identity, qualification, first-claim pinning, and terminal resource closure without treating a launcher string or a path check as physical isolation proof.

**Architecture:** Keep the existing pure schema-2 values in `fleet_core.workflow.dag_fixed_test_contract` as the wire and persistence shape. Add a core-only identity module that validates observations, computes stable physical keys, and compares pin descriptions without filesystem or network I/O. Add a Node-owned qualification provider that performs live Linux observations through a narrow protocol, creates a qualification only when the configured launcher, namespace, slot, resource limits, and evidence are all coherent, and retains opaque root/controller authority for later execution. A serializable pin description never substitutes for that retained authority. The Node runtime will consume this provider only after a future owner wires the command/context guard; qualification remains default-off until an independent Linux acceptance run proves the complete physical boundary.

**Tech Stack:** Python 3.10+, standard library (`dataclasses`, `hashlib`, `os`, `pathlib`, `sqlite3` only at the owner boundary), existing `fleet_core.workflow.identity.canonical_json`, `SandboxBackend`, `linux_launcher.py`, `CommandScope`, pytest. No new package, cloud service, SSH action, or binary download.

## Global Constraints

- Work only in the feature worktree and keep the primary `main` checkout untouched.
- This plan owns only `docs/superpowers/plans/2026-12-03-node-sandbox-qualification.md`; implementation owners must obtain explicit file ownership before editing source or shared plans.
- Do not enable the DAG execution gate, create a production registration, run SSH, access a real customer Node, or download software.
- A `NodeSandboxQualification` is a bounded historical fact. Its digest is not attestation, permission, scheduler capacity, or proof that a later process is confined.
- `node_boot_id` is Node-runtime freshness. It must not reuse Hub `NodeOffer.boot_id` or a capability report timestamp.
- `physical_resource_key` is global to the physical resource domain and excludes owner, workspace, logical alias, catalog revision, and boot ID. A reboot cannot release an unknown old occupancy.
- Namespace/controller generation is pin freshness, not a new resource identity. A changed namespace, replaced root or recreated controller cannot avoid a historical unknown occupancy by yielding a new key; if resource continuity or independent separation cannot be proven, admission remains conflicted or unavailable.
- Digests and serialized `SandboxPin` values are descriptions only. Execution and closure require the provider's retained root/controller authority; losing that authority, restarting the provider, or restoring a database cannot reconstruct execution permission from a digest.
- The graph cannot supply a launcher, argv, path, mount, network policy, resource limit, or evidence reference. Those values come from trusted Node composition and the fixed recipe.
- Existing `SandboxBackend` and `linux_launcher.py` remain usable for v1/fixed-test plumbing; their current success receipts do not become qualification proof.
- Every canonical snapshot uses UTF-8, sorted keys, compact separators, `ensure_ascii=False`, no NaN or lone surrogate, and the existing 64 KiB contract. All generated files are UTF-8 without BOM.
- Local macOS tests may verify pure validation and injected-observer plumbing. They cannot claim Linux namespace, cgroup, seccomp, or production confinement.

## Audited Current State

The audit on 2026-12-03 was read-only. The focused existing isolation/contract selection ran with `PYTHONPATH=. python3 -m pytest -q tests/test_workflow_dag_fixed_test_contract.py tests/test_workflow_isolation.py tests/test_workflow_isolation_registry.py tests/test_workflow_sandbox.py tests/test_sandbox_process_budget.py tests/test_linux_workflow_launcher.py` and returned **222 passed, 3 skipped**. The skips are environment-gated Linux launcher/process cases; they are not qualification evidence.

The current code has these concrete boundaries:

- `fleet_core.workflow.dag_fixed_test_contract.NodeSandboxQualification` already validates the schema-1 fields `node_id`, `node_boot_id`, `physical_resource_key`, host/namespace/launcher/profile/runtime digests, fixed Linux/no-network resource limits, bounded evidence references, and validity timestamps. It performs no live observation and grants no permit.
- `fleet_core.workflow.dag_fixed_test_contract.DagAdmittedTestContext` checks that the qualification snapshot, node, boot, slot key, and qualification digest agree. `DagFixedTestTerminalProof` is shaped to bind command/context/result/closure evidence but is not emitted by a Node runtime yet.
- `hub.domain.workflow_isolation` and `hub.infrastructure.workflow_isolation_registry` provide immutable directory identity observations and conservative alias/overlap checks. They are Hub-side observation storage, currently `backend='directory'`, and deliberately do not authorize execution or prove a remote Node sandbox.
- `fleet_core.backends.sandbox.SandboxBackend` requires a non-empty administrator launcher and applies local output/time/resource limits. It cannot identify the launcher profile, prove namespace separation, own a stable physical slot, or prove the complete checkout/home/tmp/JUnit/Git/descendant closure.
- `fleet_core.workflow.linux_launcher` uses bubblewrap user/pid/network namespaces, read-only runtime/source mounts, fixed writable test paths, seccomp network denial, and the registered pytest argv. Its `Path.resolve`, launcher existence, and environment hash are necessary plumbing checks, not qualification.
- `fleet_core.process.command_scope` provides cgroup-v2 ownership for direct VM commands only. `SandboxBackend` currently uses `run_bounded` process groups and does not attach fixed tests to a durable cgroup/resource controller.

### Pure identity checkpoint (2026-12-03)

`fleet_core/workflow/node_sandbox_identity.py` and its focused tests now provide a core-only identity value layer. A trusted administrator `resource_anchor_digest` plus `host_identity_digest` derives the stable `physical_resource_key`; namespace/controller/root/path/launcher/profile/runtime and resource-limit facts contribute to freshness and `slot_digest` only. `SandboxPin` is a serializable comparison description, never an execution or closure handle. Root independently verified the pure identity suite with **9 passed**; forged missing slots and out-of-range device/inode values are rejected with typed errors. Ruff and `git diff --check` passed. The layer performs no live Linux observation, process control, retained provider handle, qualification, admission or gate change.
- `tools.platform.node_runtime.NodeRuntimeConfig` accepts `sandbox_launcher`, `workflow_test_enabled`, and signed capability configuration. It has no Node boot marker, slot identity, qualification provider, pin handle, or closure reporter.
- `tools.platform.node_capabilities.NodeOffer` reports configured capabilities and a Hub-injected offer freshness marker. It must not be reused as the Node OS/runtime boot identity.

The physical boundary that cannot be replaced by a pure digest is the live resource domain containing the source checkout, source extraction directory, sandbox home/tmp, JUnit/report files, Git metadata, launcher-created namespace/cgroup and every descendant. A qualification is invalid without an independently checkable observation that this domain is isolated from the host, sibling slots, credentials and network, and that cancellation/crash recovery can close the entire domain.

## File Map and Interfaces

### Core identity values

Create `fleet_core/workflow/node_sandbox_identity.py`.

```python
@dataclass(frozen=True, slots=True)
class SandboxObjectIdentity:
    device: int
    inode: int

@dataclass(frozen=True, slots=True)
class SandboxSlotObservation:
    resource_anchor_digest: str
    host_identity_digest: str
    namespace_identity_digest: str
    slot_root: DirectoryResourceIdentity
    launcher_digest: str
    profile_digest: str
    runtime_digest: str
    control_domain_digest: str
    resource_limits: DagFixedTestResourceLimits

@dataclass(frozen=True, slots=True)
class SandboxPin:
    node_id: str
    node_boot_id: str
    physical_resource_key: str
    slot_digest: str
    context_digest: str
    command_digest: str

def physical_resource_key(observation: SandboxSlotObservation) -> str: ...
def qualification_identity(observation: SandboxSlotObservation) -> tuple[str, str, str]: ...
def compare_pinned_identity(expected: SandboxPin, current: SandboxSlotObservation) -> None: ...
```

The module may import `DirectoryResourceIdentity` and `DagFixedTestResourceLimits`, but it must not import Hub, SQLite, Node transport, `subprocess`, or a process framework. It validates exact types and digest bounds, derives the physical key from a trusted stable host/resource anchor and physical resource-domain identity, and rejects missing or incomparable lineage. `resource_anchor_digest` identifies the administrator-established physical domain across Node boots and namespace/controller replacement; it is not a caller-selected slot label. Namespace/controller generation, current root object and all launcher/profile/runtime facts participate in `slot_digest` and pin comparison. They must not create an independent capacity domain when they change. The provider must conservatively relate a replaced root/controller to its prior physical domain, or refuse comparison and retain the old occupancy. It must never derive a key from owner/workspace/alias, freshness facts alone, or only a lexical path. `compare_pinned_identity` raises typed `NodeSandboxIdentityError` codes such as `sandbox_identity_changed`, `sandbox_resource_conflict`, and `sandbox_identity_uncomparable`.

### Node qualification provider

Create `tools/platform/workflow_sandbox_qualification.py`.

```python
class SandboxObservationProvider(Protocol):
    def observe(self, *, slot_root: Path) -> SandboxSlotObservation: ...
    def retain(self, *, observation: SandboxSlotObservation) -> object: ...
    def inspect_closure(self, authority: object) -> ClosureObservation: ...

@dataclass(frozen=True, slots=True)
class ClosureObservation:
    physical_resource_key: str
    slot_digest: str
    live_process_count: int
    writable_paths: tuple[str, ...]
    namespace_digest: str
    controller_digest: str
    closed: bool

class NodeSandboxQualificationProvider:
    def qualify(self, *, node_id: str, node_boot_id: str, now: float,
                valid_for: float, evidence: tuple[ArtifactReference, ...]
                ) -> NodeSandboxQualification: ...
    def pin(self, *, qualification: NodeSandboxQualification,
            context_digest: str, command_digest: str) -> SandboxPin: ...
    def verify_pin(self, pin: SandboxPin) -> None: ...
    def close(self, pin: SandboxPin) -> ClosureObservation: ...
```

The protocol's `object` authority is an interface placeholder for a private provider-owned handle type, not a serializable value or an invitation for external callbacks. The default provider is unavailable unless an administrator supplies an explicit Linux slot root, tested launcher/profile, observer and controller. The provider must verify `node_id`/boot identity, Linux/no-network limits, fixed recipe timeout of 30 seconds, qualification validity, current slot identity, and all configured digests before it emits the pure qualification DTO. `pin` must re-observe the same physical key and namespace/controller/profile before execution and must bind context and command digests. `close` must return `closed=True` only after the controller proves no live leader or descendant remains and the exact writable domain has been checked; expiry alone is never closure.

### Retained pin authority and recovery

`SandboxPin` is the immutable comparison/receipt description. The provider keeps a private mapping from that exact description to an unforgeable local handle retaining the observed slot root, controller/resource-domain authority and provider epoch. `pin` returns a description only after acquiring that authority and rechecking the observation; `verify_pin` and `close` must resolve the exact retained handle. A freshly constructed equal DTO, unknown handle, copied digest, stale provider epoch, changed context/command, or lost root/controller handle is not sufficient to launch or confirm closure.

The live implementation should retain descriptor-relative root authority and the controller's durable identity where the platform supports them, verifying that path rebinding, symlink/mount replacement and controller recreation have not changed the retained resource domain. The controller must own every process before source extraction begins and continue to own detached descendants until the entire domain is closed. The precise descriptor/controller API must be frozen with the Node executor owner before Task 4; an `os.stat` snapshot followed by path-based execution does not meet this interface.

After a provider/Node restart, the old in-memory handle is gone. Persistent command/context/key/digest values remain reconciliation facts only. A separate trusted recovery path may reattach to the exact durable controller/root identity, establish an exclusive fresh recovery handle and prove the original domain closed. It cannot relaunch pytest, infer no-start from an absent process, or clear occupancy merely because an authority lookup fails. Missing, incomparable or partially reattached authority yields `sandbox_pin_unavailable`/unknown and leaves historical physical occupancy intact. Recovery after restore follows the same rule and cannot be inferred from historical qualification validity.

The provider may use `os.stat`, `/proc`, cgroup files, an administrator-owned launcher probe and a bounded process controller. It must not accept a callback that merely returns `True`, a command-supplied path/argv, a self-reported environment string, or a one-time `Path.resolve` as evidence. Sensitive paths, credentials, source contents and probe output stay out of canonical qualification snapshots and receipts; only bounded artifact references/digests cross the contract.

## Task 1: Freeze pure identity semantics with RED tests

**Files:**

- Create: `tests/test_workflow_node_sandbox_identity.py`
- Read: `fleet_core/workflow/node_sandbox_identity.py` (new interface above), `hub/domain/workflow_isolation.py`, `fleet_core/workflow/dag_fixed_test_contract.py`

- [ ] **Step 1: Write failing tests for stable physical identity.** Build two observations with the same trusted physical anchor/domain but different owner/workspace/ref labels and assert equal physical keys. Build alias paths with the same root object and assert equality. Change namespace/controller generation while retaining the physical domain and assert the same physical key but a pin mismatch. Replace root device/inode or change host/resource anchor without independent continuity/separation evidence and assert conflict or `sandbox_identity_uncomparable`; never treat the changed freshness facts as a free slot.
- [ ] **Step 2: Write failing tests for pin closure.** Assert a pin is rejected when context or command digest changes, when boot changes, when the current root is replaced, or when a lineage component is missing. Assert a pin cannot be created from a launcher digest alone or from a mutable/list observation.
- [ ] **Step 3: Run the RED module.** Run `PYTHONPATH=. python3 -m pytest -q tests/test_workflow_node_sandbox_identity.py`; expected result is collection/import failure until the new core module exists, followed by explicit assertion failures once fixtures are supplied.
- [ ] **Step 4: Implement the minimal pure module.** Add frozen/slotted values, bounded canonical payload helpers, typed errors, physical-key derivation, and exact comparison. Do not add filesystem access or a permit/registry.
- [ ] **Step 5: Run GREEN.** Run `PYTHONPATH=. python3 -m pytest -q tests/test_workflow_node_sandbox_identity.py tests/test_workflow_isolation.py`; expected result is all identity tests passing and the existing directory observation suite unchanged.

## Task 2: Define the live observation and qualification provider

**Files:**

- Create: `tools/platform/workflow_sandbox_qualification.py`
- Create: `tests/test_workflow_node_sandbox_qualification.py`
- Read: `fleet_core/backends/sandbox.py`, `fleet_core/workflow/linux_launcher.py`, `fleet_core/process/command_scope.py`

- [ ] **Step 1: Write RED tests with injected observations.** Cover missing launcher/profile/controller, non-Linux host, network-enabled limits, timeout greater than 30 seconds, invalid validity window, stale boot, invalid artifact evidence, incomplete root lineage, root symlink/mount replacement, and changed namespace/controller. Assert every failure is typed and no pin is returned.
- [ ] **Step 2: Write RED tests for deterministic qualification.** An identical observation and validity window must produce identical `NodeSandboxQualification.canonical_bytes` and digest. Changing any host, namespace, slot, launcher, profile, runtime, limits or evidence digest must change the qualification digest. `qualification_evidence` ordering is normalized by the existing core contract, while missing evidence remains a rejection.
- [ ] **Step 3: Implement provider validation and pin API.** The provider should accept an injected `SandboxObservationProvider` and an administrator-owned slot root/configuration. `qualify` creates the existing `NodeSandboxQualification`; `pin` validates the exact current observation, retains the private root/controller handle, and returns `SandboxPin`; `verify_pin` resolves that retained authority and rechecks the current observation; `close` uses the same authority and refuses `closed=True` without a complete closure observation. Test copied/forged DTOs, dropped handle, stale provider epoch and provider restart: none grants execution or closure. No Hub import, HTTP call, SQLite write, or command execution occurs inside the pure qualification function.
- [ ] **Step 4: Add live Linux observation behind an explicit constructor.** Read namespace inode identities from `/proc/self/ns`, cgroup/controller identity from the configured cgroup root, and complete slot-root device/inode lineage. Verify the configured launcher/profile/runtime paths and compute their digests without accepting their existence as confinement proof. If any controller or namespace fact is unavailable, return `sandbox_qualification_unavailable` and keep the execution gate closed.
- [ ] **Step 5: Run provider tests.** Run `PYTHONPATH=. python3 -m pytest -q tests/test_workflow_node_sandbox_qualification.py tests/test_workflow_node_sandbox_identity.py tests/test_workflow_sandbox.py tests/test_sandbox_process_budget.py`; macOS/Linux-unavailable cases must be explicit skips with the reason in the test output, never a pass.

## Task 3: Add Node runtime integration seams without enabling execution

**Files:**

- Modify only after Node owner approval: `tools/platform/node_runtime.py`, `tools/platform/node_executor.py`, `tools/platform/node_capabilities.py`
- Create: `tests/test_workflow_node_sandbox_runtime_contract.py`

- [ ] **Step 1: Add a boot marker seam.** Generate a fresh Node-owned `node_boot_id` at runtime startup using a bounded random/UUID value; expose it to the qualification provider and retain it for the process lifetime. Do not reuse Hub offer timestamps or capability `boot_id` fields.
- [ ] **Step 2: Add optional provider configuration.** `NodeRuntimeConfig` may accept a qualification provider only when `workflow_test_enabled` is explicitly requested, the command public key and signed receive capability are present, the fixed Linux recipe is selected, and the provider reports availability. Existing ordinary workspace/browser/artifact capabilities must construct exactly as before.
- [ ] **Step 3: Add a non-executing preflight method.** Expose `NodeRuntime.sandbox_qualification()` and `NodeRuntime.sandbox_pin_preview(context_digest, command_digest)` for owner integration tests. These methods may produce a qualification/pin only; they must not claim command admission, reserve capacity, launch pytest, or upload a receipt.
- [ ] **Step 4: Test fail-closed composition.** Assert missing provider, missing launcher, non-Linux provider, stale boot, wrong node, wrong command/context digest, and unqualified resource all remove the fixed-test capability or return a bounded `sandbox_qualification_unavailable` error. Assert ordinary Node startup and v1 remote-test behavior stay unchanged when the new provider is absent.
- [ ] **Step 5: Run the seam matrix.** Run `PYTHONPATH=. python3 -m pytest -q tests/test_workflow_node_sandbox_runtime_contract.py tests/test_platform_node_runtime.py tests/test_node_capabilities.py tests/test_node_workflow_startup.py tests/test_remote_workflow_test_node.py`; no test in this task may turn on the DAG execution gate.

## Task 4: Integrate first-claim pin and terminal closure with the future executor

**Files:**

- Modify only after Tasks 1–3 review: `tools/platform/workflow_remote_test.py`, `tools/platform/node_executor.py`, `tools/platform/journal.py`
- Create: `tests/test_workflow_node_sandbox_pin_closure.py`

- [ ] **Step 1: Require the admitted schema-2 context.** Before source extraction or pytest, parse the exact `DagAdmittedTestContext`/`DagFixedTestRequest`, verify node/boot/physical key/qualification digest and the signed command digest, then call `provider.pin`. A v1 `RemoteTestRequest`, unknown marker, non-empty provider Run, or command-supplied launcher/path must remain on the existing path or reject the new route.
- [ ] **Step 2: Bind pin and journal claim atomically at Node scope.** Extend the existing Node-local first-claim transaction so command binding, context digest, boot ID and physical resource key are recorded before source extraction. A conflict returns deferred rejection and never launches pytest. Running-to-unknown and late-finish fencing remain unchanged.
- [ ] **Step 3: Close the exact resource domain.** On success, test failure, cancellation, timeout, transport loss or process crash, call `provider.close(pin)`. Only a complete closure observation may produce `FixedTestTerminalProof`; unknown/missing closure keeps the command and physical slot occupied for reconciliation. Do not release a slot on expiry or receipt acknowledgement alone.
- [ ] **Step 4: Test crash and replay invariants.** Cover lost receipt, Node/provider restart, duplicate command, stale boot, changed slot alias, detached descendant, late closure, and closure proof mismatch. Assert no second pytest execution and no settlement/release when closure is unknown. A reconstructed serialized pin cannot launch or close; only explicit trusted reattachment to the original durable controller may create a recovery handle, and it may close or inspect but never relaunch the test.
- [ ] **Step 5: Run local plumbing only.** Run the focused Node matrix from Task 3 plus `tests/test_node_journal_command_binding.py`; record fixture results separately from physical Linux evidence.

## Task 5: Independent Linux qualification and attack matrix

**Files:**

- Create only with an explicitly authorized independent Linux fixture: `tests/test_workflow_dag_fixed_test_linux.py`
- Read: `fleet_core/workflow/linux_launcher.py`, `tests/workflow_sandbox_runtime.py`, `tests/test_workflow_sandbox.py`, `tests/test_sandbox_process_budget.py`

- [ ] **Step 1: Prepare a frozen source and bounded evidence directory.** Use an already authorized Linux Node and a frozen repository revision. Pass configuration through a private file or bounded stdin; never print credentials, source content, or raw paths into the report.
- [ ] **Step 2: Verify identity attacks.** Run the same physical root through two logical aliases, replace the root object, alter parent lineage, change mount/namespace, reuse a boot ID with a changed controller, and attempt incomplete or shared writable Git metadata. Every mismatch must refuse qualification or pin.
- [ ] **Step 3: Verify confinement attacks.** The fixed recipe probe must attempt host/sibling/parent writes, symlink/hardlink escape, host secret reads, loopback/external network, forked descendants, CPU/memory/process/disk excess, detached sessions and shared metadata writes. Capture only bounded pass/fail facts and artifact hashes.
- [ ] **Step 4: Verify stop and crash.** Exercise success, failing pytest, cancellation, timeout, launcher crash, Node restart, lost receipt and detached descendant. Require the controller to prove no live process/resource remains before `closed=True`; otherwise retain `unknown` occupancy.
- [ ] **Step 5: Record independent evidence.** Record Linux kernel, launcher/profile digest, runtime digest, limits, node/boot/slot identities, attack outcomes, closure hashes and evidence artifact references. A missing independent Linux Node leaves this task incomplete and the execution gate disabled.

## Task 6: Review, backup and release boundary

**Files:**

- Modify only through the schema/repository owner: fixed-test context/qualification persistence and backup/reader modules.
- Create/update only the owning tests for migration, backup and offline validation.

- [ ] **Step 1: Persist immutable pairs.** Store qualification snapshot/digest and command/context association as immutable historical facts. Do not create a mutable resource ledger or second scheduler. Repeated identical writes are idempotent; different bytes conflict.
- [ ] **Step 2: Validate offline history.** Backup/restore must validate canonical bytes, digests, FK/scope, evidence references and nullability without probing whether historical paths still exist. An expired qualification remains historical evidence and cannot become current authorization after restore.
- [ ] **Step 3: Keep reader and gate conservative.** Unsupported reader versions, missing qualification, unknown/expired status, unclosed proof, or contradictory usage keep the fixed-test execution gate closed. A passing local fixture or non-empty launcher never opens the gate.
- [ ] **Step 4: Run the release review.** Run the existing DAG contract/isolation suites, the Task 3 local Node matrix, and the independent Linux fixture when available. Publish separate counts for pure contracts, local plumbing, and physical Linux evidence; never combine skips with passes.

## Verification Commands

Pure/local checks that do not require a real Linux Node:

```bash
PYTHONPATH=. python3 -m pytest -q \
  tests/test_workflow_node_sandbox_identity.py \
  tests/test_workflow_node_sandbox_qualification.py \
  tests/test_workflow_node_sandbox_runtime_contract.py \
  tests/test_workflow_isolation.py \
  tests/test_workflow_isolation_registry.py \
  tests/test_workflow_sandbox.py \
  tests/test_sandbox_process_budget.py \
  tests/test_linux_workflow_launcher.py
git diff --check
ruff check fleet_core/workflow/node_sandbox_identity.py \
  tools/platform/workflow_sandbox_qualification.py \
  tests/test_workflow_node_sandbox_identity.py \
  tests/test_workflow_node_sandbox_qualification.py
```

Expected local results are zero failures; Linux-dependent cases may be explicit skips with a stated missing capability. These results do not authorize execution.

Independent Linux acceptance, only on an authorized test Node, must use the exact original Hub/Commands/NodeRuntime/Artifact path and the fixed recipe. It must report success, failed pytest, cancellation, timeout, crash/restart, lost receipt and detached-descendant closure separately. It must not be replaced by a macOS `sandbox-exec` fixture, a local fake observer, a launcher hash, or a `Path.resolve` assertion.

## Self-review and known gaps

- The existing pure `NodeSandboxQualification` contract covers shape and digest but has no runtime observation or pin/closure consumer; Tasks 1–4 fill that interface without changing the existing schema.
- The existing Hub directory registry is intentionally not widened to remote Node support. A later schema owner must store the immutable Node qualification association in the fixed-test context extension and preserve whole-pair backup/reader rules.
- Linux launcher source currently has no durable slot or cgroup identity, and `SandboxBackend` does not prove complete closure. Task 5 is therefore mandatory before any positive execution release.
- macOS can test canonical values, injected observers, and ordinary local process cleanup. It cannot satisfy Linux namespace/cgroup/seccomp acceptance and must remain a non-release platform for this fixed-test capability.
- No task in this plan downloads a launcher, changes production configuration, opens a network tunnel, or enables the feature gate.

## Document navigation

Parent execution task: [DAG fixed-test execution, Task 7](2026-12-03-dag-fixed-test-execution.md#task-7-qualify-the-physical-linux-node-sandbox-and-its-durable-resource-identity). Frozen wire/persistence boundary: [DAG fixed-test contract freeze, §3.4](2026-12-03-dag-fixed-test-contract-freeze.md#34-nodesandboxqualification). Engineering index: [Agent workbench development documentation](../../development/agent-workbench/README.md). The Root-owned index and parent plan must link back to this plan during integration; this worker does not edit their concurrently owned files.
