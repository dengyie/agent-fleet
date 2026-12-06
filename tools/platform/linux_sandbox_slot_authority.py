"""Bind an exact Linux controller to the pure sandbox slot identity contract.

The adapter is deliberately small.  It does not qualify a host, create a
controller, or enable the fixed-test provider.  It consumes only facts emitted
by the exact retained :class:`LinuxSandboxController` and caller-owned trusted
host/namespace/resource anchors.  A keeper proc DTO, a copied root path, or a
caller-supplied digest cannot stand in for those authorities.
"""
from __future__ import annotations

import os
import stat
from dataclasses import dataclass
from typing import Final

from fleet_core.process.linux_sandbox_controller import (
    LinuxSandboxController,
    LinuxSandboxRetainedSlotSnapshot,
    LinuxSandboxSlotFacts,
    SandboxControllerError,
)
from fleet_core.workflow.errors import WorkflowValidationError
from fleet_core.workflow.identity import validate_reference
from fleet_core.workflow.node_sandbox_identity import (
    SandboxSlotObservation,
)
from tools.platform.workflow_sandbox_qualification import RetainedSandboxRoot


_DIGEST_LENGTH: Final = 64


class LinuxSandboxSlotAuthorityError(WorkflowValidationError):
    """The retained controller or trusted anchors cannot be bound safely."""


def _fail(code: str) -> None:
    raise LinuxSandboxSlotAuthorityError(code)


def _digest(value: object, code: str = "linux_sandbox_slot_digest_invalid") -> str:
    if (type(value) is not str or len(value) != _DIGEST_LENGTH
            or any(char not in "0123456789abcdef" for char in value)):
        _fail(code)
    return value


def _reference(value: object, code: str = "linux_sandbox_slot_reference_invalid") -> str:
    try:
        return validate_reference(value)
    except (WorkflowValidationError, TypeError, ValueError) as exc:
        raise LinuxSandboxSlotAuthorityError(code) from exc


@dataclass(frozen=True, slots=True)
class LinuxSandboxSlotAnchors:
    """Caller-owned trusted identity anchors for one Node slot.

    The anchor is an input from the Node registration/qualification owner.  It
    is never derived from wire data by this module.  The namespace digest is
    compared with the controller's independent current observation; the host
    and resource digests remain administrator-owned capacity facts.
    """

    node_id: str
    node_boot_id: str
    host_ref: str
    namespace_ref: str
    resource_anchor_digest: str
    host_identity_digest: str
    namespace_identity_digest: str

    def __post_init__(self) -> None:
        _reference(self.node_id)
        _reference(self.node_boot_id)
        _reference(self.host_ref)
        _reference(self.namespace_ref)
        _digest(self.resource_anchor_digest)
        _digest(self.host_identity_digest)
        _digest(self.namespace_identity_digest)


def _fd_identity(descriptor: int) -> tuple[int, int, int, int]:
    if type(descriptor) is not int or descriptor < 0:
        _fail("linux_sandbox_slot_controller_fd_invalid")
    try:
        value = os.fstat(descriptor)
    except OSError as exc:
        raise LinuxSandboxSlotAuthorityError(
            "linux_sandbox_slot_controller_fd_unavailable"
        ) from exc
    return value.st_dev, value.st_ino, stat.S_IFMT(value.st_mode), value.st_mode & 0o7777


def _validate_facts(facts: object) -> LinuxSandboxSlotFacts:
    if type(facts) is not LinuxSandboxSlotFacts:
        _fail("linux_sandbox_slot_facts_unavailable")
    try:
        facts.__post_init__()
    except (SandboxControllerError, WorkflowValidationError, AttributeError, TypeError, ValueError) as exc:
        raise LinuxSandboxSlotAuthorityError(
            "linux_sandbox_slot_facts_invalid"
        ) from exc
    return facts


def observe_retained_linux_slot(
    controller: LinuxSandboxController,
    anchors: LinuxSandboxSlotAnchors,
) -> SandboxSlotObservation:
    """Create one slot observation from the exact retained controller.

    The controller performs two observations while its lifecycle lock holds
    the retained cgroup descriptor and root authority.  Any boot, namespace,
    descriptor, root, scope or fact drift fails closed.  This function performs no qualification
    persistence and grants no execution, closure, or settlement authority.
    """

    if type(controller) is not LinuxSandboxController:
        _fail("linux_sandbox_slot_controller_invalid")
    if type(anchors) is not LinuxSandboxSlotAnchors:
        _fail("linux_sandbox_slot_anchors_invalid")
    anchors.__post_init__()

    try:
        snapshot = controller.retained_slot_snapshot()
        if type(snapshot) is not LinuxSandboxRetainedSlotSnapshot:
            _fail("linux_sandbox_slot_snapshot_invalid")
        root = snapshot.root_authority
        if type(root) is not RetainedSandboxRoot:
            _fail("linux_sandbox_slot_root_authority_invalid")
        root.assert_current()
        descriptor_identity = snapshot.controller_fd_identity
        first = _validate_facts(snapshot.facts)
        if first.scope_id != controller.scope_id:
            _fail("linux_sandbox_slot_scope_conflict")
        if first.boot_id != anchors.node_boot_id:
            _fail("linux_sandbox_slot_boot_conflict")
        identity = root.identity
        if (identity.host_ref, identity.namespace_ref) != (
                anchors.host_ref, anchors.namespace_ref):
            _fail("linux_sandbox_slot_root_scope_conflict")
        if first.namespace_identity_digest != anchors.namespace_identity_digest:
            _fail("linux_sandbox_slot_namespace_conflict")
        root.assert_current()
        if (_fd_identity(controller.fileno()) != descriptor_identity
                or root.identity != identity
                or snapshot.root_identity != identity):
            _fail("linux_sandbox_slot_authority_changed")
        return SandboxSlotObservation(
            anchors.resource_anchor_digest,
            anchors.host_identity_digest,
            first.namespace_identity_digest,
            identity,
            first.launcher_digest,
            first.profile_digest,
            first.runtime_digest,
            first.control_domain_digest,
            first.resource_limits,
        )
    except LinuxSandboxSlotAuthorityError:
        raise
    except (SandboxControllerError, WorkflowValidationError, OSError, AttributeError,
            TypeError, ValueError) as exc:
        raise LinuxSandboxSlotAuthorityError(
            "linux_sandbox_slot_observation_unavailable"
        ) from exc


__all__ = [
    "LinuxSandboxSlotAnchors",
    "LinuxSandboxSlotAuthorityError",
    "observe_retained_linux_slot",
]
