"""Immutable internal physical-resource facts for future Workflow isolation.

These values validate shape and derive deterministic identities only. Their
construction performs no filesystem/network observation and grants no execution
or admission authority. A trusted composition and backend must supply facts
they obtained from their own reviewed source.
"""
from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass

from fleet_core.workflow.contract import _id
from fleet_core.workflow.contract import _integer as _workflow_integer
from fleet_core.workflow.contract_types import CatalogRef
from fleet_core.workflow.errors import WorkflowValidationError
from fleet_core.workflow.identity import canonical_json, validate_reference

MAX_RESOURCE_ROOT_BYTES = 4096
MAX_RESOURCE_COMPONENTS = 64
MAX_RESOURCE_REGISTRATIONS = 32
_DIGEST = re.compile(r"[a-f0-9]{64}\Z")


def _error(code: str = "invalid_isolation") -> None:
    raise WorkflowValidationError(code)


def _reference(value: object) -> str:
    try:
        return _id(value)
    except WorkflowValidationError:
        _error()


def _digest(value: object) -> str:
    if type(value) is not str or _DIGEST.fullmatch(value) is None:
        _error()
    return value


def _integer(value: object, *, minimum: int = 0) -> int:
    try:
        return _workflow_integer(value, minimum=minimum)
    except WorkflowValidationError:
        _error()


def _owner(value: object) -> str:
    if (type(value) is not str or len(value) > 128 or value != value.strip()
            or any(unicodedata.category(char) in {"Cc", "Cs"} for char in value)):
        _error()
    try:
        return validate_reference(value)
    except WorkflowValidationError:
        _error()


def _require_fields(value: object, *names: str) -> None:
    """A frozen snapshot can have bypassed construction or lost a slot."""
    try:
        for name in names:
            getattr(value, name)
    except AttributeError:
        _error()


def _catalog_ref(value: object) -> CatalogRef:
    if type(value) is not CatalogRef:
        _error()
    _require_fields(value, "id", "revision")
    _reference(value.id)
    _integer(value.revision, minimum=1)
    return value


def _canonical_bytes(value: object) -> bytes:
    try:
        return canonical_json(value)
    except WorkflowValidationError:
        _error()


def _sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _validated_resource(value: object) -> DirectoryResourceIdentity:
    if type(value) is not DirectoryResourceIdentity:
        _error()
    DirectoryResourceIdentity.__post_init__(value)
    return value


def _validated_registration(value: object) -> IsolationRegistration:
    if type(value) is not IsolationRegistration:
        _error()
    IsolationRegistration.__post_init__(value)
    return value


@dataclass(frozen=True, slots=True)
class DirectoryObjectIdentity:
    """Exact POSIX-style filesystem object identity from a trusted probe."""

    device: int
    inode: int

    def __post_init__(self) -> None:
        _require_fields(self, "device", "inode")
        _integer(self.device)
        _integer(self.inode, minimum=1)

    def _snapshot(self) -> list[int]:
        DirectoryObjectIdentity.__post_init__(self)
        return [self.device, self.inode]


@dataclass(frozen=True, slots=True)
class DirectoryResourceIdentity:
    """Canonical absolute POSIX root and its complete physical parent lineage."""

    host_ref: str
    namespace_ref: str
    canonical_root: str
    lineage: tuple[DirectoryObjectIdentity, ...]

    def __post_init__(self) -> None:
        _require_fields(self, "host_ref", "namespace_ref", "canonical_root", "lineage")
        _reference(self.host_ref)
        _reference(self.namespace_ref)
        path = self.canonical_root
        if type(path) is not str or len(path) > MAX_RESOURCE_ROOT_BYTES or not path.startswith("/"):
            _error()
        try:
            if len(path.encode("utf-8", errors="strict")) > MAX_RESOURCE_ROOT_BYTES:
                _error()
        except UnicodeError:
            _error()
        if path == "/" or path.endswith("/") or "\\" in path or "\x00" in path:
            _error()
        components = path[1:].split("/")
        if (not components or len(components) > MAX_RESOURCE_COMPONENTS
                or any(not component or component in {".", ".."} for component in components)):
            _error()
        if any(unicodedata.category(char) in {"Cc", "Cs"} for char in path):
            _error()
        if type(self.lineage) is not tuple or len(self.lineage) != len(components) + 1:
            _error()
        for item in self.lineage:
            if type(item) is not DirectoryObjectIdentity:
                _error()
            DirectoryObjectIdentity.__post_init__(item)
        identities = tuple((item.device, item.inode) for item in self.lineage)
        if len(set(identities)) != len(identities):
            _error()

    @property
    def root_object(self) -> DirectoryObjectIdentity:
        _validated_resource(self)
        return self.lineage[-1]

    @property
    def resource_key(self) -> str:
        # The key intentionally excludes path, owner and catalog names. The
        # full registration digest separately binds those facts.
        _validated_resource(self)
        return _sha256(_canonical_bytes([
            "workflow-directory-resource-v1", self.host_ref, self.namespace_ref,
            self.root_object.device, self.root_object.inode,
        ]))

    def _snapshot(self) -> dict[str, object]:
        _validated_resource(self)
        return {
            "host_ref": self.host_ref,
            "namespace_ref": self.namespace_ref,
            "canonical_root": self.canonical_root,
            "lineage": [item._snapshot() for item in self.lineage],
        }

    @property
    def snapshot(self) -> bytes:
        return _canonical_bytes(self._snapshot())

    @property
    def digest(self) -> str:
        return _sha256(self.snapshot)


@dataclass(frozen=True, slots=True)
class IsolationTargetBinding:
    """Exact current catalog/target fields supplied by trusted composition."""

    owner_id: str
    workspace_id: str
    isolation_ref: CatalogRef
    mode: str
    backend: str
    target_key: str
    adapter_ref: CatalogRef
    policy_ref: CatalogRef
    workspace_catalog_digest: str
    target_digest: str

    def __post_init__(self) -> None:
        _require_fields(self, "owner_id", "workspace_id", "isolation_ref", "mode", "backend",
            "target_key", "adapter_ref", "policy_ref", "workspace_catalog_digest", "target_digest")
        _owner(self.owner_id)
        _reference(self.workspace_id)
        _catalog_ref(self.isolation_ref)
        if type(self.mode) is not str or self.mode not in {"isolated_writer", "serial_writer"}:
            _error()
        if type(self.backend) is not str or self.backend != "directory":
            _error()
        _reference(self.target_key)
        _catalog_ref(self.adapter_ref)
        _catalog_ref(self.policy_ref)
        _digest(self.workspace_catalog_digest)
        _digest(self.target_digest)

    def _snapshot(self) -> dict[str, object]:
        if type(self) is not IsolationTargetBinding:
            _error()
        IsolationTargetBinding.__post_init__(self)
        return {
            "owner_id": self.owner_id,
            "workspace_id": self.workspace_id,
            "isolation_ref": [self.isolation_ref.id, self.isolation_ref.revision],
            "mode": self.mode,
            "backend": self.backend,
            "target_key": self.target_key,
            "adapter_ref": [self.adapter_ref.id, self.adapter_ref.revision],
            "policy_ref": [self.policy_ref.id, self.policy_ref.revision],
            "workspace_catalog_digest": self.workspace_catalog_digest,
            "target_digest": self.target_digest,
        }


@dataclass(frozen=True, slots=True)
class IsolationRegistration:
    """An immutable pairing of trusted target facts and physical observation."""

    binding: IsolationTargetBinding
    resource: DirectoryResourceIdentity

    def __post_init__(self) -> None:
        _require_fields(self, "binding", "resource")
        if type(self.binding) is not IsolationTargetBinding or type(self.resource) is not DirectoryResourceIdentity:
            _error()
        IsolationTargetBinding.__post_init__(self.binding)
        _validated_resource(self.resource)

    @property
    def resource_key(self) -> str:
        _validated_registration(self)
        return self.resource.resource_key

    @property
    def snapshot(self) -> bytes:
        _validated_registration(self)
        return _canonical_bytes({
            "schema_version": 1,
            "binding": self.binding._snapshot(),
            "resource": self.resource._snapshot(),
            "resource_key": self.resource.resource_key,
        })

    @property
    def digest(self) -> str:
        return _sha256(self.snapshot)


def _is_ancestor(parent: str, child: str) -> bool:
    return child.startswith(parent.rstrip("/") + "/")


def compare_directory_resources(left: DirectoryResourceIdentity, right: DirectoryResourceIdentity) -> str:
    """Classify observed roots conservatively; never authorize execution."""
    _validated_resource(left)
    _validated_resource(right)
    same_scope = (left.host_ref, left.namespace_ref) == (right.host_ref, right.namespace_ref)
    if not same_scope:
        return "uncomparable"
    same_object = (left.root_object.device, left.root_object.inode) == (
        right.root_object.device, right.root_object.inode)
    if same_object:
        return "same_root"
    if (left.canonical_root == right.canonical_root
            or _is_ancestor(left.canonical_root, right.canonical_root)
            or _is_ancestor(right.canonical_root, left.canonical_root)):
        return "overlap"
    left_objects = {(item.device, item.inode) for item in left.lineage}
    right_objects = {(item.device, item.inode) for item in right.lineage}
    left_root = (left.root_object.device, left.root_object.inode)
    right_root = (right.root_object.device, right.root_object.inode)
    if left_root in right_objects or right_root in left_objects:
        return "overlap"
    shared_components = 0
    for left_part, right_part in zip(left.canonical_root[1:].split("/"), right.canonical_root[1:].split("/")):
        if left_part != right_part:
            break
        shared_components += 1
    if left.lineage[:shared_components + 1] != right.lineage[:shared_components + 1]:
        return "uncomparable"
    return "separate_roots"


def require_distinct_directory_roots(resources: tuple[DirectoryResourceIdentity, ...]) -> None:
    """Reject aliases and uncomparable roots among a bounded resource set.

    Success says only that the supplied observations have no recognized root
    conflict. It is not a scheduler, permission decision or isolation permit.
    """
    if (type(resources) is not tuple or not 1 <= len(resources) <= MAX_RESOURCE_REGISTRATIONS
            or any(type(item) is not DirectoryResourceIdentity for item in resources)):
        _error("invalid_isolation_collection")
    for item in resources:
        _validated_resource(item)
    for index, left in enumerate(resources):
        for right in resources[index + 1:]:
            relation = compare_directory_resources(left, right)
            if relation in {"same_root", "overlap"}:
                _error("isolation_resource_conflict")
            if relation == "uncomparable":
                _error("isolation_resource_uncomparable")


__all__ = [
    "MAX_RESOURCE_COMPONENTS",
    "MAX_RESOURCE_REGISTRATIONS",
    "MAX_RESOURCE_ROOT_BYTES",
    "DirectoryObjectIdentity",
    "DirectoryResourceIdentity",
    "IsolationRegistration",
    "IsolationTargetBinding",
    "compare_directory_resources",
    "require_distinct_directory_roots",
]
