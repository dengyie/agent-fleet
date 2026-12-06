# Linux fixed-test controller handle adapter

**Status: authority adapter delivered; production qualification remains closed.**

## Purpose

`LinuxSandboxController` already owns the retained Linux resources, but its
public `observe()` method returns the keeper observation DTO and its closure
value is a Linux-specific evidence type.  The generic
`NodeSandboxQualificationProvider` requires a `SandboxControllerHandle` with a
`SandboxSlotObservation` and a retained `SandboxControllerClosure`.  This
slice supplies the narrow translation boundary without registering the
controller as a production provider.

## Delivered boundary

`tools/platform/linux_sandbox_controller_adapter.py` adds
`LinuxSandboxControllerHandleAdapter`.  Construction requires the exact typed
`LinuxSandboxController` and caller-owned `LinuxSandboxSlotAnchors`; it cannot
accept a keeper DTO, a path, a copied root identity, or a Boolean capability.
Construction performs one retained slot observation and records its full
observation digest.  Every later `observe()` repeats the controller-owned
two-pass retained snapshot and rejects any drift.

The adapter records the controller descriptor identity and exact root object.
`fileno`, observation, stop, closure, and release all use the same controller
instance.  Closure accepts only the exact `SandboxClosureEvidence` returned by
that controller and maps its process/resource evidence into the generic
closure contract.  Closure and release are serialized by an adapter lock;
release requires the adapter's retained closure and cannot recreate a
controller after a failure.  A stopped controller may be fenced by its root
accessor, so closure/release explicitly retain the same controller and use its
already-held descriptor identity while the controller performs teardown.

The adapter is deliberately not added to `_supported_controller()`,
`live_linux_observation_provider()`, Node runtime composition, or provider
availability.  It performs no NodeJournal, ArtifactStore, settlement, or
production gate mutation.  It does not prove delegated cgroup, namespace,
network, seccomp, source-tree, or physical-stop qualification on its own.

## Verification

Focused fresh verification on the development branch:

```text
tests/test_linux_sandbox_controller_adapter.py
tests/test_linux_sandbox_slot_authority.py
tests/test_workflow_node_sandbox_qualification.py

88 passed in 0.31s
```

Ruff, `py_compile`, and `git diff --check` pass for the adapter and its tests.
The fixture uses retained local descriptors and patched controller snapshots;
it is identity/lifecycle evidence only and is not live Linux qualification.

## Next required composition

Before any provider gate can be considered, a production owner must acquire a
delegated Linux controller, bind trusted node boot/host/resource anchors in
the original admission transaction, perform descriptor-relative source
materialization and captured-output validation, write the authenticated Node
terminal receipt, publish the authority-issued closure, and finish the
same-writer settlement chain.  The current four full-chain RED probes remain
required evidence.  Until those are green with a real Linux qualification,
the adapter remains an unused gate-off seam.
