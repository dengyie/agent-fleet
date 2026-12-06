# Linux retained slot authority adapter

## Status

Implemented as a fail closed observation seam on 2026-12-06. This slice does
not enable the fixed-test provider, qualify a host, or claim a live Linux run.

## Contract

`LinuxSandboxController.slot_facts()` is the only source for boot, namespace,
launcher, profile, runtime and control-domain facts. It re-observes the
controller-owned cgroup, keeper, mount, source and runtime descriptors before
returning. The controller also exposes its exact retained root object for an
identity comparison; callers cannot replace that authority with a path or a
serialized root DTO.

`observe_retained_linux_slot()` accepts only an exact
`LinuxSandboxController` and caller-owned `LinuxSandboxSlotAnchors`. The
controller's `retained_slot_snapshot()` holds its lifecycle lock across root,
descriptor and two consecutive fact observations, so release cannot create an
ABA window between public calls. The controller rejects closed, fenced,
uncertain and partially initialized states before observation. Any mismatch,
copied/forged fact DTO, stale anchor or descriptor drift raises a bounded
error. The result is the existing pure `SandboxSlotObservation`; it grants no
execution, closure, publication or settlement authority.

The resource anchor and host identity remain administrator-owned inputs. This
adapter does not derive them from a wire request, keeper proc observation or a
path. It therefore remains a prerequisite seam for a future provider rather
than a qualification implementation.

## Files

- `fleet_core/process/linux_sandbox_controller.py`
  - `LinuxSandboxSlotFacts`
  - `LinuxSandboxRetainedSlotSnapshot`
  - `LinuxSandboxController.slot_facts()`
  - `LinuxSandboxController.retained_slot_snapshot()`
  - exact retained `root_authority` accessor
- `tools/platform/linux_sandbox_slot_authority.py`
  - `LinuxSandboxSlotAnchors`
  - `observe_retained_linux_slot()`
- `tests/test_linux_sandbox_slot_authority.py`
  - exact controller/root binding
  - lookalike controller rejection
  - boot, namespace and root-scope drift
  - two-observation authority drift
  - forged facts and missing facts
  - fenced/uncertain/closed lifecycle rejection

## Evidence and boundaries

Focused controller plus adapter selection: **72 passed**. Compilation and
`git diff --check` passed. The tests use retained file-descriptor fixtures for
authority identity; they are not Linux namespace, cgroup, network, seccomp,
physical-stop, NodeJournal, Hub receipt or production qualification evidence.

The adapter intentionally does not turn `KeeperProcObservation` into
`SandboxSlotObservation`, does not infer resource capacity from a digest, and
does not expose a public gate. A real provider still needs concrete Linux
qualification, source materialization, captured execution, authenticated
closure provenance, terminal receipt and recovery integration.
