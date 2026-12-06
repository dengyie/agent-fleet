"""Bridge a retained Linux controller into the generic qualification handle.

This module is an authority adapter only.  It does not acquire a controller,
qualify a host, enable the provider, or persist a receipt.  The adapter keeps
the exact ``LinuxSandboxController`` and caller-owned slot anchors together,
then translates controller-owned observations and closure facts into the
narrow ``SandboxControllerHandle`` contract. Qualification accepts only this
exact adapter while its original controller still supplies current facts. No
default factory, execution provider or host qualification is enabled here.
"""
from __future__ import annotations

import os
import stat
import threading
import weakref
from typing import Final

from fleet_core.process.linux_sandbox_controller import (
    FixedTestControllerProfile,
    LinuxSandboxController,
    SandboxClosureEvidence,
    SandboxControllerError,
)
from fleet_core.workflow.errors import WorkflowValidationError
from fleet_core.workflow.validators import CODING_DELIVERY_TEST_RECIPE
from fleet_core.workflow.node_sandbox_identity import (
    SandboxSlotObservation,
    qualification_identity,
)
from tools.platform.linux_sandbox_slot_authority import (
    LinuxSandboxSlotAnchors,
    LinuxSandboxSlotAuthorityError,
    observe_retained_linux_slot,
)
from tools.platform.workflow_sandbox_qualification import (
    SandboxControllerClosure,
    SandboxControllerHandle,
)


class LinuxSandboxControllerAdapterError(WorkflowValidationError):
    """The exact Linux controller cannot satisfy the handle boundary."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def _fail(code: str) -> None:
    raise LinuxSandboxControllerAdapterError(code)


def _fd_identity(descriptor: object) -> tuple[int, int, int, int]:
    if type(descriptor) is not int or descriptor < 0:
        _fail("linux_sandbox_adapter_controller_fd_invalid")
    try:
        value = os.fstat(descriptor)
    except OSError as exc:
        raise LinuxSandboxControllerAdapterError(
            "linux_sandbox_adapter_controller_fd_unavailable"
        ) from exc
    return value.st_dev, value.st_ino, stat.S_IFMT(value.st_mode), value.st_mode & 0o7777


_AUTHORITIES: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()
_AUTHORITY_LOCK = threading.RLock()


class LinuxSandboxControllerHandleAdapter(SandboxControllerHandle):
    """Adapt one exact retained Linux controller without creating authority.

    ``controller`` and ``anchors`` are intentionally required as live typed
    objects.  Wire observations, copied DTOs, a controller path, or a boolean
    availability value cannot construct this adapter.  ``observe`` delegates
    to the retained-slot adapter, which performs the controller's atomic
    two-observation and root/descriptor checks.  Closure is translated only
    after the original controller returns its exact retained evidence object.

    The qualification boundary rechecks these facts. Copies, subclasses and a
    replacement controller cannot inherit the original adapter's authority.
    """

    def __init__(self, controller: LinuxSandboxController, anchors: LinuxSandboxSlotAnchors) -> None:
        if type(controller) is not LinuxSandboxController:
            _fail("linux_sandbox_adapter_controller_invalid")
        if type(anchors) is not LinuxSandboxSlotAnchors:
            _fail("linux_sandbox_adapter_anchors_invalid")
        try:
            anchors.__post_init__()
            scope_id = controller.scope_id
            if controller.root_authority is None:
                _fail("linux_sandbox_adapter_root_authority_missing")
            descriptor_identity = _fd_identity(controller.fileno())
        except LinuxSandboxControllerAdapterError:
            raise
        except (SandboxControllerError, WorkflowValidationError, AttributeError, OSError, TypeError, ValueError) as exc:
            raise LinuxSandboxControllerAdapterError(
                "linux_sandbox_adapter_authority_unavailable"
            ) from exc
        super().__init__(scope_id=scope_id)
        self._controller: LinuxSandboxController | None = controller
        self._anchors = anchors
        self._anchor_snapshot = tuple(getattr(anchors, name) for name in anchors.__dataclass_fields__)
        self._controller_identity = descriptor_identity
        self._root = controller.root_authority
        self._profile = controller.profile
        self._profile_digest = controller.profile.digest
        self._qualification_unknown = False
        try:
            baseline = observe_retained_linux_slot(controller, anchors)
        except (LinuxSandboxSlotAuthorityError, SandboxControllerError, OSError, AttributeError, TypeError, ValueError) as exc:
            raise LinuxSandboxControllerAdapterError(
                "linux_sandbox_adapter_observation_unavailable"
            ) from exc
        self._baseline = baseline
        self._validate_profile(baseline)
        self._baseline_digest = qualification_identity(baseline)[2]
        self._baseline_control_domain_digest = baseline.control_domain_digest
        self._linux_closure: SandboxClosureEvidence | None = None
        self._linux_closure_snapshot: tuple[str, ...] | None = None
        self._released = False
        self._state_lock = threading.RLock()
        with _AUTHORITY_LOCK:
            _AUTHORITIES[self] = (controller, anchors, self._root, self._profile)

    def _validate_profile(self, observation: SandboxSlotObservation) -> None:
        profile = self._profile
        if type(profile) is not FixedTestControllerProfile:
            _fail("linux_sandbox_adapter_profile_invalid")
        profile.__post_init__()
        if (self._controller.profile is not profile
                or profile.digest != self._profile_digest
                or profile.argv != CODING_DELIVERY_TEST_RECIPE.argv
                or profile.recipe != f"{CODING_DELIVERY_TEST_RECIPE.recipe_id}@{CODING_DELIVERY_TEST_RECIPE.revision}"
                or observation.profile_digest != profile.digest
                or observation.resource_limits != profile.limits):
            _fail("linux_sandbox_adapter_profile_conflict")

    def assert_qualification_binding(self, *, root, node_id: str, node_boot_id: str) -> None:
        """Bind the qualifier's exact root and Node identity to this authority."""
        with self._state_lock:
            self._current_controller()
            if (root is not self._root or (node_id, node_boot_id) != (
                    self._anchors.node_id, self._anchors.node_boot_id)):
                self._qualification_unknown = True
                _fail("linux_sandbox_adapter_qualification_scope_conflict")

    def _current_controller(self, *, allow_fenced: bool = False) -> LinuxSandboxController:
        controller = self._controller
        if self._released or controller is None:
            _fail("linux_sandbox_adapter_released")
        try:
            with _AUTHORITY_LOCK:
                authority = _AUTHORITIES.get(self)
            if (authority is None or any(before is not after for before, after in zip(
                    authority, (controller, self._anchors, self._root, self._profile)))):
                _fail("linux_sandbox_adapter_authority_changed")
            self._anchors.__post_init__()
            if tuple(getattr(self._anchors, name) for name in self._anchors.__dataclass_fields__) != self._anchor_snapshot:
                _fail("linux_sandbox_adapter_authority_changed")
            if not allow_fenced and self._qualification_unknown:
                _fail("linux_sandbox_adapter_qualification_fenced")
            if (controller.scope_id != self.scope_id
                    or getattr(controller, "_root", None) is not self._root
                    or _fd_identity(controller.fileno()) != self._controller_identity):
                _fail("linux_sandbox_adapter_authority_changed")
            # The Linux controller intentionally fences its root accessor as
            # soon as stop() begins.  Closure/release still operate on the
            # same retained controller and descriptor, so they may validate
            # exact object ownership without reopening the fenced root.
            if not allow_fenced and controller.root_authority is not self._root:
                _fail("linux_sandbox_adapter_authority_changed")
        except LinuxSandboxControllerAdapterError:
            self._qualification_unknown = True
            raise
        except (SandboxControllerError, AttributeError, OSError, TypeError, ValueError) as exc:
            self._qualification_unknown = True
            raise LinuxSandboxControllerAdapterError(
                "linux_sandbox_adapter_authority_unavailable"
            ) from exc
        return controller

    def fileno(self) -> int:
        with self._state_lock:
            # This descriptor names the retained cgroup, not a namespace. It
            # remains the teardown identity after the controller is fenced.
            return self._current_controller(allow_fenced=True).fileno()

    def observe(self) -> SandboxSlotObservation:
        with self._state_lock:
            controller = self._current_controller()
            try:
                observation = observe_retained_linux_slot(controller, self._anchors)
                self._validate_profile(observation)
                if qualification_identity(observation)[2] != self._baseline_digest:
                    _fail("linux_sandbox_adapter_observation_changed")
                return observation
            except (WorkflowValidationError, SandboxControllerError, OSError, AttributeError, TypeError, ValueError) as exc:
                self._qualification_unknown = True
                raise LinuxSandboxControllerAdapterError(
                    "linux_sandbox_adapter_observation_unavailable"
                ) from exc

    def stop(self) -> None:
        with self._state_lock:
            controller = self._current_controller(allow_fenced=True)
            try:
                controller.stop()
            except (SandboxControllerError, OSError, AttributeError, TypeError, ValueError) as exc:
                raise LinuxSandboxControllerAdapterError(
                    "linux_sandbox_adapter_stop_unconfirmed"
                ) from exc

    def confirm_closed(self) -> SandboxControllerClosure:
        with self._state_lock:
            controller = self._current_controller(allow_fenced=True)
            try:
                evidence = controller.confirm_closed()
            except (SandboxControllerError, OSError, AttributeError, TypeError, ValueError) as exc:
                raise LinuxSandboxControllerAdapterError(
                    "linux_sandbox_adapter_closure_unconfirmed"
                ) from exc
            if type(evidence) is not SandboxClosureEvidence:
                _fail("linux_sandbox_adapter_closure_invalid")
            evidence.__post_init__()
            snapshot = tuple(getattr(evidence, name) for name in evidence.__dataclass_fields__)
            if (evidence.scope_id != self.scope_id
                    or (self._linux_closure is not None and (evidence is not self._linux_closure
                        or snapshot != self._linux_closure_snapshot))):
                _fail("linux_sandbox_adapter_closure_identity_changed")
            if self._linux_closure is None:
                self._linux_closure = evidence
                self._linux_closure_snapshot = snapshot
                return self._record_closed(
                    control_domain_digest=self._baseline_control_domain_digest,
                    observation_digest=self._baseline_digest,
                    process_close_digest=evidence.process_digest,
                    resource_close_digest=evidence.resource_digest,
                )
            return self._closure  # type: ignore[return-value]

    def release(self) -> None:
        with self._state_lock:
            if self._released:
                return
            controller = self._current_controller(allow_fenced=True)
            if self._closure is None:
                _fail("linux_sandbox_adapter_closure_required")
            try:
                controller.release()
            except (SandboxControllerError, OSError, AttributeError, TypeError, ValueError) as exc:
                raise LinuxSandboxControllerAdapterError(
                    "linux_sandbox_adapter_release_unconfirmed"
                ) from exc
            self._released = True
            self._controller = None


__all__: Final = ["LinuxSandboxControllerAdapterError", "LinuxSandboxControllerHandleAdapter"]
