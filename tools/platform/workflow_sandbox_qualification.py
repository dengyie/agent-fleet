"""Retained Node sandbox authority, separate from serializable identity values.

An administrator-supplied controller must own the complete sandbox domain,
including source materialization, writable roots, namespaces and descendants.
The existing path-based CommandScope and launcher do not meet that contract.
There is deliberately no default production controller: local fixture tests of
this module are not Linux confinement evidence and cannot enable execution.
"""
from __future__ import annotations

import math
import os
import sys
import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from fleet_core.workflow.contract import _id
from fleet_core.workflow.contract_types import ArtifactReference
from fleet_core.workflow.dag_fixed_test_contract import NodeSandboxQualification
from fleet_core.workflow.errors import WorkflowValidationError
from fleet_core.workflow.node_sandbox_identity import (
    SandboxDirectoryIdentity,
    SandboxObjectIdentity,
    SandboxPin,
    SandboxSlotObservation,
    compare_pinned_identity,
    qualification_identity,
)


class SandboxQualificationUnavailable(WorkflowValidationError):
    """No current qualification is available; no test may be launched."""

    def __init__(self, *, retained_provider: NodeSandboxQualificationProvider | None = None) -> None:
        # Construction may fail after a controller has allocated namespaces,
        # cgroups or other resources. Its owner must retain this exact provider
        # for closure/reconciliation; losing qualification is not no-start proof.
        self.retained_provider = retained_provider
        self.uncertain = retained_provider is not None
        super().__init__("sandbox_qualification_unavailable")


class SandboxPinUnavailable(WorkflowValidationError):
    """The exact retained authority cannot be used for this command binding."""

    def __init__(self) -> None:
        super().__init__("sandbox_pin_unavailable")


class SandboxClosureUnconfirmed(WorkflowValidationError):
    """The original resource domain remains occupied for reconciliation."""

    uncertain = True

    def __init__(self) -> None:
        super().__init__("sandbox_closure_unconfirmed")


def _linux_runtime() -> bool:
    return os.name == "posix" and sys.platform.startswith("linux")


def _mount_id(descriptor: int) -> int | None:
    """Linux mount identity supplements device/inode for bind-mount replacement."""
    if not sys.platform.startswith("linux"):
        return None
    # Read only this process's retained descriptor, never a command-supplied
    # proc path. Missing or ambiguous fdinfo cannot establish freshness.
    with open(f"/proc/self/fdinfo/{descriptor}", encoding="ascii") as stream:
        lines = stream.read(4097)
    if len(lines) > 4096:
        raise SandboxQualificationUnavailable()
    values = [line.split(":", 1)[1].strip() for line in lines.splitlines() if line.startswith("mnt_id:")]
    if len(values) != 1 or not values[0].isascii() or not values[0].isdecimal():
        raise SandboxQualificationUnavailable()
    return int(values[0])


def _fd_identity(descriptor: int) -> tuple[int, int, int | None]:
    if type(descriptor) is not int or descriptor < 0:
        raise SandboxQualificationUnavailable()
    observed = os.fstat(descriptor)
    return observed.st_dev, observed.st_ino, _mount_id(descriptor)


class RetainedSandboxRoot:
    """Descriptor-relative directory authority retained until domain closure.

    Controller implementations may use ``fileno()`` as their trusted root
    capability. They must not replace it with a path lookup when launching or
    materializing source. The provider owns this object and all its descriptors.
    """

    def __init__(self, path: Path, *, host_ref: str, namespace_ref: str) -> None:
        self._fds: list[int] = []
        self._identities: tuple[tuple[int, int, int | None], ...] = ()
        self._path = str(path)
        self._host_ref, self._namespace_ref = host_ref, namespace_ref
        # Validate the exact canonical path and identifier shapes before I/O.
        count = len(self._path[1:].split("/"))
        if count > 64:
            raise SandboxQualificationUnavailable()
        SandboxDirectoryIdentity(host_ref, namespace_ref, self._path,
            tuple(SandboxObjectIdentity(0, index + 1) for index in range(count + 1)))
        try:
            self._fds = self._open_lineage()
            self._identities = tuple(_fd_identity(fd) for fd in self._fds)
            _ = self.identity  # Validate observed device/inode bounds and lineage.
        except Exception:
            self._close()
            raise

    def _open_lineage(self) -> list[int]:
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
        result: list[int] = []
        try:
            result.append(os.open("/", flags))
            for component in self._path[1:].split("/"):
                result.append(os.open(component, flags, dir_fd=result[-1]))
            return result
        except Exception:
            for descriptor in reversed(result):
                os.close(descriptor)
            raise

    @property
    def identity(self) -> SandboxDirectoryIdentity:
        return SandboxDirectoryIdentity(self._host_ref, self._namespace_ref, self._path,
            tuple(SandboxObjectIdentity(device, inode) for device, inode, _ in self._identities))

    def fileno(self) -> int:
        if not self._fds:
            raise SandboxQualificationUnavailable()
        return self._fds[-1]

    def assert_current(self) -> None:
        if not self._fds or tuple(_fd_identity(fd) for fd in self._fds) != self._identities:
            raise SandboxQualificationUnavailable()
        current = self._open_lineage()
        try:
            if tuple(_fd_identity(fd) for fd in current) != self._identities:
                raise SandboxQualificationUnavailable()
        finally:
            for descriptor in reversed(current):
                os.close(descriptor)

    def _close(self) -> None:
        for descriptor in reversed(self._fds):
            os.close(descriptor)
        self._fds = []


@dataclass(frozen=True, slots=True)
class SandboxControllerClosure:
    """Bounded closure facts; only the original retained object is authority."""

    scope_id: str
    control_domain_digest: str
    observation_digest: str
    process_close_digest: str
    resource_close_digest: str

    def __post_init__(self) -> None:
        _id(self.scope_id)
        for digest in (self.control_domain_digest, self.observation_digest,
                self.process_close_digest, self.resource_close_digest):
            if type(digest) is not str or len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
                raise SandboxClosureUnconfirmed()

    def _snapshot(self) -> tuple[str, str, str, str, str]:
        self.__post_init__()
        return (self.scope_id, self.control_domain_digest, self.observation_digest,
            self.process_close_digest, self.resource_close_digest)


class SandboxControllerHandle(ABC):
    """Trusted controller authority, never a JSON observation or closure flag.

    Implementations must retain a real controller descriptor for the complete
    owned domain. ``fileno`` is durable controller identity (for example its
    cgroup directory), never a namespace FD whose duplicated retention would
    itself keep an owned namespace alive. The controller releases its namespace
    FDs as part of real teardown before confirming complete resource closure.
    ``observe`` reads the actual sandbox namespace/controller,
    not the Node observer's /proc/self/ns. ``confirm_closed`` must independently
    confirm all owned processes and resources are closed after ``stop``; exit
    status, absence of a PID, a copied DTO or a Boolean callback is insufficient.
    Only the exact retained Linux adapter is accepted by the production
    boundary; abstract implementations remain unavailable.
    """

    def __init__(self, *, scope_id: str) -> None:
        self._scope_id = _id(scope_id)
        self._closure: SandboxControllerClosure | None = None
        self._closure_snapshot: tuple[str, str, str, str, str] | None = None

    @property
    def scope_id(self) -> str:
        return self._scope_id

    def _record_closed(self, *, control_domain_digest: str, observation_digest: str,
                       process_close_digest: str, resource_close_digest: str) -> SandboxControllerClosure:
        """Concrete controllers call this only after real complete closure.

        A returned value is insufficient by itself. The provider also requires
        the same original evidence object retained by this controller instance.
        Calling this method is not a production qualification capability.
        """
        result = SandboxControllerClosure(self._scope_id, control_domain_digest,
            observation_digest, process_close_digest, resource_close_digest)
        self._closure, self._closure_snapshot = result, result._snapshot()
        return result

    def _accept_closure(self, evidence: SandboxControllerClosure, *, control_domain_digest: str,
                        observation_digest: str) -> None:
        if (type(evidence) is not SandboxControllerClosure or evidence is not self._closure
                or evidence._snapshot() != self._closure_snapshot
                or (evidence.scope_id, evidence.control_domain_digest, evidence.observation_digest) != (
                    self._scope_id, control_domain_digest, observation_digest)):
            raise SandboxClosureUnconfirmed()

    @abstractmethod
    def fileno(self) -> int: ...

    @abstractmethod
    def observe(self) -> SandboxSlotObservation: ...

    @abstractmethod
    def stop(self) -> None: ...

    @abstractmethod
    def confirm_closed(self) -> SandboxControllerClosure: ...

    @abstractmethod
    def release(self) -> None:
        """Release controller handles only after closure has been confirmed."""


class SandboxObservationProvider(ABC):
    """Administrator-owned composition that acquires actual controller handles.

    Acquisition must not start source materialization or a test. It may allocate
    an active controller/resource domain, so a returned handle still requires
    proven closure before release. If acquire itself raises before returning a
    handle, this adapter must retain/reconcile any partial domain it allocated.
    """

    @abstractmethod
    def acquire(self, root: RetainedSandboxRoot) -> SandboxControllerHandle: ...


@dataclass(slots=True)
class _RetainedPin:
    pin: SandboxPin
    binding: tuple[str, str, str, str]
    snapshot: tuple[str, str, str, str, str, str]
    unknown: bool = False
    closed: bool = False
    closure: SandboxControllerClosure | None = None


@dataclass(slots=True)
class _RetainedTeardown:
    controller: SandboxControllerHandle
    scope_id: str
    control_domain_digest: str | None
    observation_digest: str | None
    original_identity_current: bool


def _pin_snapshot(pin: SandboxPin) -> tuple[str, str, str, str, str, str]:
    SandboxPin.__post_init__(pin)
    return (pin.node_id, pin.node_boot_id, pin.physical_resource_key,
        pin.slot_digest, pin.context_digest, pin.command_digest)


def _supported_controller(controller: SandboxControllerHandle) -> bool:
    """Accept only the exact retained Linux adapter with current kernel facts."""
    from tools.platform.linux_sandbox_controller_adapter import LinuxSandboxControllerHandleAdapter

    if not _linux_runtime() or type(controller) is not LinuxSandboxControllerHandleAdapter:
        return False
    try:
        LinuxSandboxControllerHandleAdapter.observe(controller)
        return True
    except (WorkflowValidationError, OSError, ValueError, AttributeError, TypeError):
        return False


class NodeSandboxQualificationProvider:
    """One retained sandbox/controller lifecycle, with no execution admission.

    A successful ``pin`` consumes this provider's single retained lifecycle.
    Failed verification or closure cannot authorize a relaunch. After successful
    closure a new controller/provider must be independently composed; physical
    capacity identity stays stable through the configured administrator anchor.
    Persistence, first-claim admission and terminal proof remain consumer duties.
    """

    def __init__(self, *, node_id: str, node_boot_id: str, slot_root: Path,
                 host_ref: str, namespace_ref: str,
                 observation_provider: SandboxObservationProvider | None = None,
                 clock: Callable[[], float] = time.time) -> None:
        self._root: RetainedSandboxRoot | None = None
        self._controller: SandboxControllerHandle | None = None
        self._controller_fd: int | None = None
        self._controller_identity: tuple[int, int, int | None] | None = None
        self._controller_scope_id: str | None = None
        self._baseline: SandboxSlotObservation | None = None
        self._baseline_digest: str | None = None
        self._qualification_bytes: bytes | None = None
        self._qualification: NodeSandboxQualification | None = None
        self._active: _RetainedPin | None = None
        self._teardown: _RetainedTeardown | None = None
        self._closed_evidence: SandboxControllerClosure | None = None
        self._closed_evidence_snapshot: tuple[str, str, str, str, str] | None = None
        self._retired = False
        self._lock = threading.RLock()
        try:
            self.node_id, self.node_boot_id = _id(node_id), _id(node_boot_id)
            if not _linux_runtime() or not isinstance(observation_provider, SandboxObservationProvider) or not callable(clock):
                raise SandboxQualificationUnavailable()
            self._clock = clock
            self._root = RetainedSandboxRoot(slot_root, host_ref=host_ref, namespace_ref=namespace_ref)
            self._controller = observation_provider.acquire(self._root)
            if not isinstance(self._controller, SandboxControllerHandle) or not _supported_controller(self._controller):
                raise SandboxQualificationUnavailable()
            self._controller_scope_id = _id(self._controller.scope_id)
            descriptor = self._controller.fileno()
            self._controller_identity = _fd_identity(descriptor)
            self._controller_fd = os.dup(descriptor)
            self._baseline = self._observe()
            self._baseline_digest = qualification_identity(self._baseline)[2]
        except Exception as exc:
            self._retired = True
            if isinstance(self._controller, SandboxControllerHandle):
                # A failed constructor must not silently discard an acquired
                # domain. Even unsupported/incomparable handles remain retained
                # for trusted recovery; they never become execution authority.
                raise SandboxQualificationUnavailable(retained_provider=self) from exc
            try:
                self._release_handles()
            except Exception as cleanup_error:
                raise SandboxQualificationUnavailable() from cleanup_error
            raise SandboxQualificationUnavailable() from exc

    @property
    def active_pin(self) -> SandboxPin | None:
        with self._lock:
            return self._active.pin if self._active is not None and not self._active.closed else None

    @property
    def available(self) -> bool:
        with self._lock:
            try:
                self._fresh_observation()
                return not self._retired and not (self._active is not None and self._active.unknown)
            except (WorkflowValidationError, OSError, ValueError, AttributeError, TypeError):
                return False

    def _observe(self) -> SandboxSlotObservation:
        if self._root is None or self._controller is None or self._controller_fd is None:
            raise SandboxQualificationUnavailable()
        self._root.assert_current()
        from tools.platform.linux_sandbox_controller_adapter import LinuxSandboxControllerHandleAdapter
        if type(self._controller) is LinuxSandboxControllerHandleAdapter:
            self._controller.assert_qualification_binding(
                root=self._root, node_id=self.node_id, node_boot_id=self.node_boot_id)
        if (self._controller.scope_id != self._controller_scope_id
                or _fd_identity(self._controller.fileno()) != self._controller_identity
                or _fd_identity(self._controller_fd) != self._controller_identity):
            raise SandboxQualificationUnavailable()
        observation = self._controller.observe()
        if type(observation) is not SandboxSlotObservation:
            raise SandboxQualificationUnavailable()
        observation.__post_init__()
        if observation.slot_root != self._root.identity:
            raise SandboxQualificationUnavailable()
        # Recheck after the controller's observation to fence path/controller
        # replacement during the probe itself. Execution must still use handles.
        self._root.assert_current()
        if _fd_identity(self._controller.fileno()) != self._controller_identity:
            raise SandboxQualificationUnavailable()
        return observation

    def _fresh_observation(self) -> SandboxSlotObservation:
        if self._retired:
            raise SandboxQualificationUnavailable()
        observed = self._observe()
        if qualification_identity(observed)[2] != self._baseline_digest:
            raise SandboxQualificationUnavailable()
        return observed

    def _now(self) -> float:
        value = self._clock()
        if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= 253402300799:
            raise SandboxQualificationUnavailable()
        return float(value)

    def qualify(self, *, qualified_at: float, valid_until: float,
                evidence: tuple[ArtifactReference, ...]) -> NodeSandboxQualification:
        with self._lock:
            try:
                if self._active is not None:
                    raise SandboxQualificationUnavailable()
                observed = self._fresh_observation()
                physical, _, _ = qualification_identity(observed)
                result = NodeSandboxQualification(self.node_id, self.node_boot_id, physical,
                    observed.host_identity_digest, observed.namespace_identity_digest,
                    observed.launcher_digest, observed.profile_digest, observed.runtime_digest,
                    observed.resource_limits, evidence, qualified_at, valid_until)
                if not result.qualified_at <= self._now() < result.valid_until:
                    raise SandboxQualificationUnavailable()
                self._qualification_bytes = result.canonical_bytes
                # Retain an independent parsed snapshot: mutating a returned
                # frozen DTO through object.__setattr__ cannot extend authority.
                self._qualification = NodeSandboxQualification.parse(self._qualification_bytes)
                return result
            except Exception as exc:
                raise SandboxQualificationUnavailable() from exc

    def _binding(self, *, node_id: str, node_boot_id: str, context_digest: str,
                 command_digest: str) -> tuple[str, str, str, str]:
        # Reuse the exact pure pin validators, without admitting a command.
        SandboxPin(node_id, node_boot_id, "0" * 64, "0" * 64, context_digest, command_digest)
        if (node_id, node_boot_id) != (self.node_id, self.node_boot_id):
            raise SandboxPinUnavailable()
        return node_id, node_boot_id, context_digest, command_digest

    def pin(self, *, qualification: NodeSandboxQualification, node_id: str,
            node_boot_id: str, context_digest: str, command_digest: str) -> SandboxPin:
        with self._lock:
            try:
                bound = self._binding(node_id=node_id, node_boot_id=node_boot_id,
                    context_digest=context_digest, command_digest=command_digest)
                if self._active is not None:
                    raise SandboxPinUnavailable()
                observed = self._fresh_observation()
                if (type(qualification) is not NodeSandboxQualification or self._qualification is None
                        or qualification.canonical_bytes != self._qualification_bytes
                        or not self._qualification.qualified_at <= self._now() < self._qualification.valid_until):
                    raise SandboxQualificationUnavailable()
                physical, slot, _ = qualification_identity(observed)
                result = SandboxPin(node_id, node_boot_id, physical, slot, context_digest, command_digest)
                self._active = _RetainedPin(result, bound, _pin_snapshot(result))
                return result
            except (SandboxPinUnavailable, SandboxQualificationUnavailable):
                raise
            except Exception as exc:
                raise SandboxQualificationUnavailable() from exc

    def _resolve(self, pin: SandboxPin, *, node_id: str, node_boot_id: str,
                 context_digest: str, command_digest: str) -> _RetainedPin:
        try:
            bound = self._binding(node_id=node_id, node_boot_id=node_boot_id,
                context_digest=context_digest, command_digest=command_digest)
            retained = self._active
            # Object identity is essential. Dataclass equality/hash keys would
            # let a deserialized or copied pin recover lost in-memory authority.
            if (retained is None or pin is not retained.pin or type(pin) is not SandboxPin
                    or bound != retained.binding or _pin_snapshot(pin) != retained.snapshot):
                raise SandboxPinUnavailable()
            return retained
        except Exception as exc:
            raise SandboxPinUnavailable() from exc

    def verify_pin(self, pin: SandboxPin, *, node_id: str, node_boot_id: str,
                   context_digest: str, command_digest: str) -> None:
        with self._lock:
            retained = self._resolve(pin, node_id=node_id, node_boot_id=node_boot_id,
                context_digest=context_digest, command_digest=command_digest)
            if retained.closed or retained.unknown:
                raise SandboxPinUnavailable()
            try:
                if (self._qualification is None
                        or not self._qualification.qualified_at <= self._now() < self._qualification.valid_until):
                    raise SandboxPinUnavailable()
                compare_pinned_identity(pin, self._fresh_observation())
            except Exception as exc:
                retained.unknown = True
                raise SandboxPinUnavailable() from exc

    def close(self, pin: SandboxPin, *, node_id: str, node_boot_id: str,
              context_digest: str, command_digest: str) -> SandboxControllerClosure:
        with self._lock:
            retained = self._resolve(pin, node_id=node_id, node_boot_id=node_boot_id,
                context_digest=context_digest, command_digest=command_digest)
            if retained.closed:
                evidence = self._historical_closure()
                if retained.closure is not evidence:
                    raise SandboxClosureUnconfirmed()
                return evidence
            try:
                evidence = self._close_domain()
                retained.closure = evidence
                retained.closed = True
                return evidence
            except Exception as exc:
                retained.unknown = True
                raise SandboxClosureUnconfirmed() from exc

    def shutdown(self) -> None:
        with self._lock:
            if self._active is not None and not self._active.closed:
                raise SandboxClosureUnconfirmed()
            try:
                self._close_domain()
                self._release_handles()
            except Exception as exc:
                raise SandboxClosureUnconfirmed() from exc

    def _historical_closure(self) -> SandboxControllerClosure:
        evidence = self._closed_evidence
        if evidence is None or evidence._snapshot() != self._closed_evidence_snapshot:
            raise SandboxClosureUnconfirmed()
        return evidence

    def _assert_controller_authority(self) -> SandboxControllerHandle:
        controller = self._controller
        if (controller is None or self._controller_fd is None
                or self._controller_scope_id is None or self._controller_identity is None
                or controller.scope_id != self._controller_scope_id
                or _fd_identity(controller.fileno()) != self._controller_identity
                or _fd_identity(self._controller_fd) != self._controller_identity):
            raise SandboxClosureUnconfirmed()
        return controller

    def _close_domain(self) -> SandboxControllerClosure:
        # Beginning teardown permanently fences new qualification and execution,
        # including a failed shutdown before the first pin has been created.
        self._retired = True
        if self._closed_evidence is not None:
            return self._historical_closure()
        if self._teardown is None:
            controller = self._assert_controller_authority()
            identity_current = False
            try:
                observed = self._observe()
                observed_digest = qualification_identity(observed)[2]
                if self._baseline is None:
                    # An initial observation failure may be retried solely for
                    # cleanup while the exact acquired root/controller survives.
                    self._baseline, self._baseline_digest = observed, observed_digest
                identity_current = observed_digest == self._baseline_digest
            except Exception as exc:
                # Still stop the original controller when root freshness has
                # failed, but no later result may settle that ambiguous domain.
                if not isinstance(exc, (WorkflowValidationError, OSError, ValueError, AttributeError, TypeError)):
                    raise
            self._assert_controller_authority()
            self._teardown = _RetainedTeardown(controller, controller.scope_id,
                self._baseline.control_domain_digest if self._baseline is not None else None,
                self._baseline_digest, identity_current)
        retained = self._teardown
        controller = self._controller
        if (controller is not retained.controller or controller.scope_id != retained.scope_id):
            raise SandboxClosureUnconfirmed()
        # A stop may destroy namespace/controller FDs. Retry only on the exact
        # retained instance, using the identity snapshot checked before teardown;
        # requiring the destroyed live domain again would make closure impossible.
        controller.stop()
        evidence = controller.confirm_closed()
        if (self._controller is not retained.controller or controller.scope_id != retained.scope_id
                or not retained.original_identity_current or retained.control_domain_digest is None
                or retained.observation_digest is None):
            raise SandboxClosureUnconfirmed()
        SandboxControllerHandle._accept_closure(controller, evidence,
            control_domain_digest=retained.control_domain_digest,
            observation_digest=retained.observation_digest)
        self._closed_evidence, self._closed_evidence_snapshot = evidence, evidence._snapshot()
        return evidence

    def _release_handles(self) -> None:
        """Dispose local descriptors; callers must already establish closure."""
        if isinstance(self._controller, SandboxControllerHandle):
            # Release can fail after partial teardown. Keep the exact controller
            # and supporting descriptors until its idempotent release succeeds,
            # so shutdown can retry without recreating resource authority.
            self._controller.release()
        self._controller = None
        if self._controller_fd is not None:
            os.close(self._controller_fd)
            self._controller_fd = None
        if self._root is not None:
            self._root._close()
            self._root = None


def live_linux_observation_provider() -> SandboxObservationProvider:
    """Keep unavailable until one reviewed controller owns the complete domain.

    CommandScope's cgroup and /proc/self/ns from the Node process do not prove
    sandbox namespaces, all writable resources, or independent qualification.
    This explicit boundary never degrades to launcher-exists or boolean probes.
    """
    raise SandboxQualificationUnavailable()


__all__ = [
    "NodeSandboxQualificationProvider", "RetainedSandboxRoot", "SandboxClosureUnconfirmed",
    "SandboxControllerClosure", "SandboxControllerHandle", "SandboxObservationProvider", "SandboxPinUnavailable",
    "SandboxQualificationUnavailable", "live_linux_observation_provider",
]
