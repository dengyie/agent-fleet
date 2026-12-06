"""Pure stable physical identity rules for the future fixed-test sandbox."""
from __future__ import annotations

from dataclasses import replace

import pytest

from fleet_core.workflow.dag_fixed_test_contract import DagFixedTestResourceLimits
from fleet_core.workflow.errors import WorkflowValidationError
from fleet_core.workflow.node_sandbox_identity import (
    SandboxDirectoryIdentity,
    SandboxObjectIdentity,
    SandboxPin,
    SandboxSlotObservation,
    compare_pinned_identity,
    physical_resource_key,
    qualification_identity,
)

ANCHOR = "a" * 64
HOST = "b" * 64
NAMESPACE = "c" * 64
LAUNCHER = "d" * 64
PROFILE = "e" * 64
RUNTIME = "f" * 64
CONTROL = "1" * 64
CONTEXT = "2" * 64
COMMAND = "3" * 64


def _limits() -> DagFixedTestResourceLimits:
    return DagFixedTestResourceLimits("linux", False, 1024, 1024, 4, 30, 30)


def _root(*, path: str = "/srv/fleet/slot", root=(7, 101)) -> SandboxDirectoryIdentity:
    components = path[1:].split("/")
    lineage = tuple(SandboxObjectIdentity(7, index + 1) for index in range(len(components) + 1))
    lineage = lineage[:-1] + (SandboxObjectIdentity(*root),)
    return SandboxDirectoryIdentity("host-a", "ns-a", path, lineage)


def _observation(**changes) -> SandboxSlotObservation:
    value = SandboxSlotObservation(
        resource_anchor_digest=ANCHOR,
        host_identity_digest=HOST,
        namespace_identity_digest=NAMESPACE,
        slot_root=_root(),
        launcher_digest=LAUNCHER,
        profile_digest=PROFILE,
        runtime_digest=RUNTIME,
        control_domain_digest=CONTROL,
        resource_limits=_limits(),
    )
    return replace(value, **changes)


def _pin(observation: SandboxSlotObservation, **changes) -> SandboxPin:
    physical, slot, _ = qualification_identity(observation)
    return SandboxPin("node-a", "boot-a", physical, slot, CONTEXT, COMMAND, **changes)


def test_stable_physical_key_excludes_namespace_alias_and_current_slot_path():
    baseline = _observation()
    changed = _observation(
        namespace_identity_digest="4" * 64,
        slot_root=_root(path="/var/lib/fleet/alias"),
        launcher_digest="5" * 64,
    )
    assert physical_resource_key(baseline) == physical_resource_key(changed)


def test_namespace_and_controller_freshness_changes_keep_capacity_key_but_break_pin():
    baseline = _observation()
    current = _observation(namespace_identity_digest="4" * 64, control_domain_digest="5" * 64)
    assert physical_resource_key(baseline) != ""
    assert physical_resource_key(baseline) == physical_resource_key(current)
    with pytest.raises(WorkflowValidationError, match="sandbox_identity_changed"):
        compare_pinned_identity(_pin(baseline), current)


def test_root_replacement_does_not_create_a_new_capacity_key_and_is_rejected():
    baseline = _observation()
    current = _observation(slot_root=_root(root=(8, 202)))
    assert physical_resource_key(baseline) == physical_resource_key(current)
    with pytest.raises(WorkflowValidationError, match="sandbox_identity_changed"):
        compare_pinned_identity(_pin(baseline), current)


def test_missing_lineage_is_uncomparable():
    root = _root()
    broken = object.__new__(SandboxDirectoryIdentity)
    object.__setattr__(broken, "host_ref", root.host_ref)
    object.__setattr__(broken, "namespace_ref", root.namespace_ref)
    object.__setattr__(broken, "canonical_root", root.canonical_root)
    object.__setattr__(broken, "lineage", ())
    with pytest.raises(WorkflowValidationError, match="sandbox_identity_uncomparable"):
        physical_resource_key(_observation(slot_root=broken))


def test_pin_context_and_command_digests_are_validated_before_comparison():
    with pytest.raises(WorkflowValidationError, match="invalid_sandbox_identity_digest"):
        SandboxPin("node-a", "boot-a", "4" * 64, "5" * 64, "bad", COMMAND)
    with pytest.raises(WorkflowValidationError, match="invalid_sandbox_identity_digest"):
        SandboxPin("node-a", "boot-a", "4" * 64, "5" * 64, CONTEXT, "bad")


def test_observation_requires_the_frozen_value_type_and_stable_digests():
    with pytest.raises(WorkflowValidationError, match="sandbox_identity_uncomparable"):
        physical_resource_key([_observation()])
    with pytest.raises(WorkflowValidationError, match="invalid_sandbox_identity_digest"):
        _observation(resource_anchor_digest=True)


def test_core_object_identity_has_exact_nonnegative_shape():
    assert SandboxObjectIdentity(7, 101).device == 7
    with pytest.raises(WorkflowValidationError, match="invalid_sandbox_object_identity"):
        SandboxObjectIdentity(True, 1)


def test_forged_pin_with_missing_slot_is_typed_uncomparable():
    broken = object.__new__(SandboxPin)
    object.__setattr__(broken, "node_id", "node-a")
    object.__setattr__(broken, "node_boot_id", "boot-a")
    with pytest.raises(WorkflowValidationError, match="sandbox_identity_uncomparable"):
        compare_pinned_identity(broken, _observation())


def test_object_identity_rejects_oversized_integer():
    with pytest.raises(WorkflowValidationError, match="invalid_sandbox_object_identity"):
        SandboxObjectIdentity(2**60, 1)


def test_complete_lineage_includes_filesystem_root_and_matches_hub_contract():
    from hub.domain.workflow_isolation import (
        DirectoryObjectIdentity,
        DirectoryResourceIdentity,
    )

    values = ((7, 1), (7, 2), (7, 3), (7, 101))
    core = SandboxDirectoryIdentity("host-a", "ns-a", "/srv/fleet/slot",
        tuple(SandboxObjectIdentity(*item) for item in values))
    hub = DirectoryResourceIdentity("host-a", "ns-a", "/srv/fleet/slot",
        tuple(DirectoryObjectIdentity(*item) for item in values))
    assert core.root_object.inode == hub.lineage[-1].inode == 101
    assert core.payload()["lineage"] == [list(item) for item in values]


def test_directory_lineage_without_filesystem_root_is_rejected():
    with pytest.raises(WorkflowValidationError, match="sandbox_identity_uncomparable"):
        SandboxDirectoryIdentity("host-a", "ns-a", "/srv/fleet/slot", tuple(
            SandboxObjectIdentity(7, value) for value in (2, 3, 101)))


class _StringSubclass(str):
    pass


@pytest.mark.parametrize("field", ["host_ref", "namespace_ref"])
@pytest.mark.parametrize("value", ["host\nforged", "host\x7f", "\ud800", _StringSubclass("host-a"), "host/a"])
def test_host_and_namespace_use_exact_registry_identifiers(field, value):
    root = _root()
    with pytest.raises(WorkflowValidationError, match="invalid_sandbox_identity_identifier"):
        replace(root, **{field: value})


@pytest.mark.parametrize("field", ["os", "network_enabled", "memory_bytes", "disk_bytes",
    "process_count", "cpu_seconds", "timeout_seconds"])
def test_nested_limits_missing_slot_is_typed_uncomparable(field):
    observation = _observation()
    object.__delattr__(observation.resource_limits, field)
    with pytest.raises(WorkflowValidationError, match="sandbox_identity_uncomparable"):
        qualification_identity(observation)
