"""Pure, fail-closed identity values for a fixed-test sandbox slot.

This module intentionally performs no filesystem, process, network, Hub, or
SQLite I/O.  The values are observations supplied by a trusted Node provider;
they describe a resource and never grant execution or closure authority.
"""
from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass

from fleet_core.workflow.contract import _id
from fleet_core.workflow.dag_fixed_test_contract import DagFixedTestResourceLimits
from fleet_core.workflow.errors import WorkflowValidationError
from fleet_core.workflow.identity import canonical_json

_MAX_ROOT_BYTES = 4096
_MAX_COMPONENTS = 64
_MAX_SAFE_INTEGER = 9007199254740991
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")


class NodeSandboxIdentityError(WorkflowValidationError):
    """A malformed or incomparable trusted sandbox observation."""


def _fail(code: str) -> None:
    raise NodeSandboxIdentityError(code)


def _digest(value: object) -> str:
    if type(value) is not str or _DIGEST.fullmatch(value) is None:
        _fail("invalid_sandbox_identity_digest")
    return value


def _identifier(value: object) -> str:
    try:
        return _id(value)
    except WorkflowValidationError as exc:
        raise NodeSandboxIdentityError("invalid_sandbox_identity_identifier") from exc


def _integer(value: object, *, minimum: int = 0) -> int:
    if type(value) is not int or not minimum <= value <= _MAX_SAFE_INTEGER:
        _fail("invalid_sandbox_object_identity")
    return value


def _require(value: object, *fields: str) -> None:
    try:
        for field in fields:
            getattr(value, field)
    except AttributeError as exc:
        raise NodeSandboxIdentityError("sandbox_identity_uncomparable") from exc


def _reference_slots(value: object, expected_type: type, *names: str) -> None:
    if type(value) is not expected_type:
        _fail("sandbox_identity_uncomparable")
    _require(value, *names)


@dataclass(frozen=True, slots=True)
class SandboxObjectIdentity:
    """Device/inode identity read from a trusted filesystem observation."""

    device: int
    inode: int

    def __post_init__(self) -> None:
        _reference_slots(self, SandboxObjectIdentity, "device", "inode")
        _integer(self.device)
        _integer(self.inode, minimum=1)

    def payload(self) -> list[int]:
        SandboxObjectIdentity.__post_init__(self)
        return [self.device, self.inode]


@dataclass(frozen=True, slots=True)
class SandboxDirectoryIdentity:
    """Canonical root path plus complete parent object lineage.

    The path is descriptive only.  Physical identity is derived from the
    stable administrator anchor and host domain; root/namespace changes are
    freshness facts checked by ``compare_pinned_identity``.
    """

    host_ref: str
    namespace_ref: str
    canonical_root: str
    lineage: tuple[SandboxObjectIdentity, ...]

    def __post_init__(self) -> None:
        _reference_slots(self, SandboxDirectoryIdentity, "host_ref", "namespace_ref", "canonical_root", "lineage")
        _identifier(self.host_ref)
        _identifier(self.namespace_ref)
        path = self.canonical_root
        if type(path) is not str or not path.startswith("/") or path == "/":
            _fail("sandbox_identity_uncomparable")
        if (len(path) > _MAX_ROOT_BYTES or path.endswith("/") or "\\" in path
                or "\x00" in path):
            _fail("sandbox_identity_uncomparable")
        try:
            if len(path.encode("utf-8")) > _MAX_ROOT_BYTES:
                _fail("sandbox_identity_uncomparable")
        except UnicodeError as exc:
            raise NodeSandboxIdentityError("sandbox_identity_uncomparable") from exc
        components = path[1:].split("/")
        if (not components or len(components) > _MAX_COMPONENTS
                or any(not component or component in {".", ".."} for component in components)
                or any(unicodedata.category(char) in {"Cc", "Cs"} for char in path)):
            _fail("sandbox_identity_uncomparable")
        # Include the filesystem root before each component, matching the Hub
        # directory contract. A path with n components has n + 1 objects.
        if type(self.lineage) is not tuple or len(self.lineage) != len(components) + 1:
            _fail("sandbox_identity_uncomparable")
        objects: list[tuple[int, int]] = []
        for item in self.lineage:
            if type(item) is not SandboxObjectIdentity:
                _fail("sandbox_identity_uncomparable")
            item.__post_init__()
            objects.append((item.device, item.inode))
        if len(set(objects)) != len(objects):
            _fail("sandbox_identity_uncomparable")

    @property
    def root_object(self) -> SandboxObjectIdentity:
        self.__post_init__()
        return self.lineage[-1]

    def payload(self) -> dict[str, object]:
        self.__post_init__()
        return {
            "host_ref": self.host_ref,
            "namespace_ref": self.namespace_ref,
            "canonical_root": self.canonical_root,
            "lineage": [item.payload() for item in self.lineage],
        }


@dataclass(frozen=True, slots=True)
class SandboxSlotObservation:
    """Trusted current slot facts used for identity and freshness comparison."""

    resource_anchor_digest: str
    host_identity_digest: str
    namespace_identity_digest: str
    slot_root: SandboxDirectoryIdentity
    launcher_digest: str
    profile_digest: str
    runtime_digest: str
    control_domain_digest: str
    resource_limits: DagFixedTestResourceLimits

    def __post_init__(self) -> None:
        _reference_slots(self, SandboxSlotObservation,
                 "resource_anchor_digest", "host_identity_digest", "namespace_identity_digest",
                 "slot_root", "launcher_digest", "profile_digest", "runtime_digest",
                 "control_domain_digest", "resource_limits")
        for value in (
            self.resource_anchor_digest, self.host_identity_digest,
            self.namespace_identity_digest, self.launcher_digest,
            self.profile_digest, self.runtime_digest, self.control_domain_digest,
        ):
            _digest(value)
        if type(self.slot_root) is not SandboxDirectoryIdentity:
            _fail("sandbox_identity_uncomparable")
        self.slot_root.__post_init__()
        if type(self.resource_limits) is not DagFixedTestResourceLimits:
            _fail("sandbox_identity_uncomparable")
        try:
            self.resource_limits.__post_init__()
        except (WorkflowValidationError, AttributeError) as exc:
            raise NodeSandboxIdentityError("sandbox_identity_uncomparable") from exc

    def payload(self) -> dict[str, object]:
        self.__post_init__()
        return {
            "resource_anchor_digest": self.resource_anchor_digest,
            "host_identity_digest": self.host_identity_digest,
            "namespace_identity_digest": self.namespace_identity_digest,
            "slot_root": self.slot_root.payload(),
            "launcher_digest": self.launcher_digest,
            "profile_digest": self.profile_digest,
            "runtime_digest": self.runtime_digest,
            "control_domain_digest": self.control_domain_digest,
            "resource_limits": self.resource_limits.payload(),
        }


@dataclass(frozen=True, slots=True)
class SandboxPin:
    """Serializable pin description; it is not the provider's retained handle."""

    node_id: str
    node_boot_id: str
    physical_resource_key: str
    slot_digest: str
    context_digest: str
    command_digest: str

    def __post_init__(self) -> None:
        _reference_slots(self, SandboxPin, "node_id", "node_boot_id", "physical_resource_key",
                         "slot_digest", "context_digest", "command_digest")
        _identifier(self.node_id)
        _identifier(self.node_boot_id)
        for value in (
            self.physical_resource_key, self.slot_digest,
            self.context_digest, self.command_digest,
        ):
            _digest(value)


def _hash_payload(payload: object) -> str:
    try:
        return hashlib.sha256(canonical_json(payload)).hexdigest()
    except WorkflowValidationError as exc:
        raise NodeSandboxIdentityError("sandbox_identity_uncomparable") from exc


def physical_resource_key(observation: SandboxSlotObservation) -> str:
    """Derive one capacity-domain key that survives slot aliases and reboot facts."""
    if type(observation) is not SandboxSlotObservation:
        _fail("sandbox_identity_uncomparable")
    observation.__post_init__()
    # The administrator's anchor identifies the durable physical domain.  Host
    # identity prevents the same anchor accidentally spanning independent hosts;
    # namespace, path, root object, and boot/controller freshness are excluded.
    return _hash_payload([
        "workflow-sandbox-physical-v1",
        observation.resource_anchor_digest,
        observation.host_identity_digest,
    ])


def qualification_identity(observation: SandboxSlotObservation) -> tuple[str, str, str]:
    """Return physical key, freshness slot digest, and full observation digest."""
    if type(observation) is not SandboxSlotObservation:
        _fail("sandbox_identity_uncomparable")
    observation.__post_init__()
    physical = physical_resource_key(observation)
    slot = _hash_payload(["workflow-sandbox-slot-v1", observation.payload()])
    return physical, slot, _hash_payload(["workflow-sandbox-observation-v1", observation.payload()])


def compare_pinned_identity(expected: SandboxPin, current: SandboxSlotObservation) -> None:
    """Compare physical identity/freshness only, without granting pin authority.

    Node/boot/context/command binding and the exact retained pin object belong
    to the live provider. Equal serialized values cannot recover that authority.
    """
    if type(expected) is not SandboxPin:
        _fail("sandbox_identity_uncomparable")
    expected.__post_init__()
    physical, slot, _ = qualification_identity(current)
    if physical != expected.physical_resource_key or slot != expected.slot_digest:
        _fail("sandbox_identity_changed")


# Kept as a local compatibility name for plan prose; importing Hub's similarly
# named value would violate the fleet_core package dependency boundary.
DirectoryResourceIdentity = SandboxDirectoryIdentity


__all__ = [
    "DirectoryResourceIdentity", "NodeSandboxIdentityError", "SandboxDirectoryIdentity",
    "SandboxObjectIdentity", "SandboxPin", "SandboxSlotObservation",
    "compare_pinned_identity", "physical_resource_key", "qualification_identity",
]
