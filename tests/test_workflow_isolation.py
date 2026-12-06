from dataclasses import FrozenInstanceError, fields, replace

import pytest

from fleet_core.workflow.contract_types import CatalogRef
from fleet_core.workflow.errors import WorkflowValidationError
from hub.domain.workflow_isolation import (
    MAX_RESOURCE_COMPONENTS,
    MAX_RESOURCE_ROOT_BYTES,
    DirectoryObjectIdentity,
    DirectoryResourceIdentity,
    IsolationRegistration,
    IsolationTargetBinding,
    compare_directory_resources,
    require_distinct_directory_roots,
)


def resource(path, identities, *, host="hub-1", namespace="mounts-1"):
    return DirectoryResourceIdentity(host, namespace, path, tuple(identities))


def objects(*inodes):
    return tuple(DirectoryObjectIdentity(1, inode) for inode in inodes)


def binding(**changes):
    values = {
        "owner_id": "owner@example.test",
        "workspace_id": "workspace-one",
        "isolation_ref": CatalogRef("workspace-one", 1),
        "mode": "isolated_writer",
        "backend": "directory",
        "target_key": "native-target-one",
        "adapter_ref": CatalogRef("native", 1),
        "policy_ref": CatalogRef("policy-one", 2),
        "workspace_catalog_digest": "a" * 64,
        "target_digest": "b" * 64,
    }
    values.update(changes)
    return IsolationTargetBinding(**values)


def test_registration_is_frozen_and_digest_binds_exact_target_and_physical_snapshot():
    root = resource("/srv/workspaces/one", objects(1, 2, 3, 4))
    first = IsolationRegistration(binding(), root)
    assert first.digest == IsolationRegistration(binding(), root).digest
    assert first.resource_key == root.resource_key
    assert len(first.digest) == 64
    assert len(first.resource_key) == 64
    with pytest.raises(FrozenInstanceError):
        first.resource = root

    for changed in (
        binding(owner_id="other@example.test"),
        binding(workspace_id="workspace-two"),
        binding(isolation_ref=CatalogRef("workspace-one", 2)),
        binding(mode="serial_writer"),
        binding(target_key="native-target-two"),
        binding(adapter_ref=CatalogRef("native", 2)),
        binding(policy_ref=CatalogRef("policy-one", 3)),
        binding(workspace_catalog_digest="c" * 64),
        binding(target_digest="d" * 64),
    ):
        assert IsolationRegistration(changed, root).digest != first.digest

    moved = resource("/srv/workspaces/two", objects(1, 2, 3, 4))
    replaced_root = resource("/srv/workspaces/one", objects(1, 2, 3, 5))
    assert IsolationRegistration(binding(), moved).digest != first.digest
    assert IsolationRegistration(binding(), replaced_root).digest != first.digest


@pytest.mark.parametrize("kwargs", [
    {"device": True, "inode": 1},
    {"device": -1, "inode": 1},
    {"device": 1, "inode": 0},
    {"device": 1.0, "inode": 1},
    {"device": 1, "inode": 2**53},
])
def test_directory_identity_rejects_inexact_or_out_of_range_numbers(kwargs):
    with pytest.raises(WorkflowValidationError, match="invalid_isolation"):
        DirectoryObjectIdentity(**kwargs)


@pytest.mark.parametrize("path, identities", [
    ("relative/path", objects(1, 2)),
    ("/", objects(1)),
    ("/srv//one", objects(1, 2, 3)),
    ("/srv/../one", objects(1, 2, 3)),
    ("/srv/one/", objects(1, 2, 3)),
    ("/srv/one", objects(1, 2)),
    ("/srv/one", objects(1, 2, 2)),
])
def test_resource_requires_canonical_root_and_complete_unique_lineage(path, identities):
    with pytest.raises(WorkflowValidationError, match="invalid_isolation"):
        resource(path, identities)


def test_physical_resource_key_ignores_logical_alias_but_registration_digest_does_not():
    original = resource("/srv/workspaces/one", objects(1, 2, 3, 4))
    alias = resource("/srv/aliases/one", objects(1, 2, 8, 4))
    assert original.resource_key == alias.resource_key
    assert compare_directory_resources(original, alias) == "same_root"
    assert IsolationRegistration(binding(), original).digest != IsolationRegistration(binding(), alias).digest


def test_nested_roots_conflict_even_when_the_leaf_objects_differ():
    parent = resource("/srv/workspaces", objects(1, 2, 3))
    child = resource("/srv/workspaces/one", objects(1, 2, 5, 6))
    assert compare_directory_resources(parent, child) == "overlap"
    with pytest.raises(WorkflowValidationError, match="isolation_resource_conflict"):
        require_distinct_directory_roots((parent, child))


def test_replaced_object_at_same_path_is_overlap_not_separate_root():
    original = resource("/srv/workspaces/one", objects(1, 2, 3, 4))
    replacement = resource("/srv/workspaces/one", objects(1, 2, 3, 9))
    assert compare_directory_resources(original, replacement) == "overlap"
    with pytest.raises(WorkflowValidationError, match="isolation_resource_conflict"):
        require_distinct_directory_roots((original, replacement))


def test_unrelated_paths_in_different_namespaces_are_uncomparable():
    left = resource("/srv/workspaces/one", objects(1, 2, 3, 4))
    right = resource("/srv/workspaces/two", objects(1, 2, 3, 5), namespace="mounts-2")
    assert compare_directory_resources(left, right) == "uncomparable"
    with pytest.raises(WorkflowValidationError, match="isolation_resource_uncomparable"):
        require_distinct_directory_roots((left, right))


def test_distinct_nonoverlapping_roots_in_same_namespace_can_be_compared():
    left = resource("/srv/workspaces/one", objects(1, 2, 3, 4))
    right = resource("/srv/workspaces/two", objects(1, 2, 3, 8))
    assert compare_directory_resources(left, right) == "separate_roots"
    require_distinct_directory_roots((left, right))


def test_registration_requires_exact_nested_values_and_known_fields():
    root = resource("/srv/workspaces/one", objects(1, 2, 3, 4))
    with pytest.raises(WorkflowValidationError, match="invalid_isolation"):
        IsolationRegistration(replace(binding(), adapter_ref=object()), root)
    with pytest.raises(WorkflowValidationError, match="invalid_isolation"):
        IsolationRegistration(binding(), replace(root, lineage=[*root.lineage]))
    with pytest.raises(TypeError):
        binding(extra="not-accepted")
    with pytest.raises(WorkflowValidationError, match="invalid_isolation"):
        binding(isolation_ref=CatalogRef("workspace-one", True))
    with pytest.raises(WorkflowValidationError, match="invalid_isolation"):
        binding(mode="read_only")


@pytest.mark.parametrize("values", [(), (resource("/srv/workspaces/one", objects(1, 2, 3, 4)),) * 33])
def test_distinct_root_set_is_bounded_and_nonempty(values):
    with pytest.raises(WorkflowValidationError, match="invalid_isolation_collection"):
        require_distinct_directory_roots(values)


def test_distinct_root_set_rejects_mutable_or_subclass_collections():
    with pytest.raises(WorkflowValidationError, match="invalid_isolation_collection"):
        require_distinct_directory_roots([resource("/srv/workspaces/one", objects(1, 2, 3, 4))])


def test_owner_workspace_and_digest_values_are_exact_and_bounded():
    for changes in (
        {"owner_id": " owner@example.test"},
        {"workspace_id": "../workspace"},
        {"workspace_catalog_digest": "A" * 64},
        {"target_digest": "not-a-digest"},
        {"target_key": "/srv/project"},
        {"adapter_ref": CatalogRef("native", True)},
    ):
        with pytest.raises(WorkflowValidationError, match="invalid_isolation"):
            binding(**changes)


def test_resource_snapshot_and_digest_bind_complete_lineage_with_canonical_utf8():
    first = resource("/srv/项目/one", objects(1, 2, 3, 4))
    second = resource("/srv/项目/one", objects(1, 2, 8, 4))
    assert type(first.snapshot) is bytes
    assert "项目".encode() in first.snapshot
    assert first.snapshot.startswith(b'{"canonical_root":')
    assert len(first.digest) == 64
    assert first.resource_key == second.resource_key
    assert first.snapshot != second.snapshot
    assert first.digest != second.digest
    assert first.digest == resource("/srv/项目/one", objects(1, 2, 3, 4)).digest


@pytest.mark.parametrize("path", ["//srv/one", "/srv/./one", "/srv/\\one", "/srv/one\n", "/srv/\ud800"])
def test_resource_rejects_noncanonical_or_invalid_unicode_paths(path):
    with pytest.raises(WorkflowValidationError, match="invalid_isolation"):
        resource(path, objects(1, 2, 3))


def test_root_path_bytes_and_component_walk_have_exact_bounds():
    path = "/" + "/".join(f"p{i}" for i in range(MAX_RESOURCE_COMPONENTS))
    resource(path, objects(*range(1, MAX_RESOURCE_COMPONENTS + 2)))
    with pytest.raises(WorkflowValidationError, match="invalid_isolation"):
        resource(path + "/overflow", objects(*range(1, MAX_RESOURCE_COMPONENTS + 3)))
    maximum_path = "/" + "é" * ((MAX_RESOURCE_ROOT_BYTES - 1) // 2) + "x"
    assert len(maximum_path.encode()) == MAX_RESOURCE_ROOT_BYTES
    resource(maximum_path, objects(1, 2))
    with pytest.raises(WorkflowValidationError, match="invalid_isolation"):
        resource(maximum_path + "x", objects(1, 2))


def test_physical_ancestor_alias_conflicts_even_with_unrelated_canonical_paths():
    parent = resource("/srv/one", objects(1, 2, 3))
    child_alias = resource("/mnt/alias/child", objects(1, 8, 3, 9))
    assert compare_directory_resources(parent, child_alias) == "overlap"
    assert compare_directory_resources(child_alias, parent) == "overlap"


def test_shared_lexical_ancestor_with_conflicting_physical_identity_is_uncomparable():
    left = resource("/srv/workspaces/one", objects(1, 2, 3, 4))
    right = resource("/srv/workspaces/two", objects(1, 2, 30, 5))
    assert compare_directory_resources(left, right) == "uncomparable"
    with pytest.raises(WorkflowValidationError, match="isolation_resource_uncomparable"):
        require_distinct_directory_roots((left, right))


def test_different_host_or_namespace_never_proves_different_storage():
    first = resource("/srv/one", objects(1, 2, 3))
    for other in (
        resource("/srv/two", objects(1, 2, 4), host="hub-2"),
        resource("/srv/two", objects(1, 2, 4), namespace="mounts-2"),
    ):
        assert first.resource_key != other.resource_key
        assert compare_directory_resources(first, other) == "uncomparable"


def test_exact_nested_types_and_collections_reject_subclass_coercion():
    class IntValue(int):
        pass

    class TextValue(str):
        pass

    class TupleValue(tuple):
        pass

    class ObjectIdentity(DirectoryObjectIdentity):
        pass

    class Catalog(CatalogRef):
        pass

    for callback in (
        lambda: DirectoryObjectIdentity(IntValue(1), 2),
        lambda: resource(TextValue("/srv/one"), objects(1, 2, 3)),
        lambda: resource("/srv/one", objects(1, 2, 3), host=TextValue("hub-1")),
        lambda: DirectoryResourceIdentity("hub-1", "mounts-1", "/srv/one", TupleValue(objects(1, 2, 3))),
        lambda: DirectoryResourceIdentity("hub-1", "mounts-1", "/srv/one", (ObjectIdentity(1, 1), *objects(2, 3))),
        lambda: binding(owner_id=TextValue("owner@example.test")),
        lambda: binding(adapter_ref=Catalog("native", 1)),
    ):
        with pytest.raises(WorkflowValidationError, match="invalid_isolation"):
            callback()


def test_bounded_root_collection_checks_last_pair_and_accepts_exact_maximum():
    values = tuple(resource(f"/srv/p{i}", objects(1, 2, i + 3)) for i in range(32))
    require_distinct_directory_roots(values)
    last_alias = resource("/srv/last", objects(1, 2, 33))
    with pytest.raises(WorkflowValidationError, match="isolation_resource_conflict"):
        require_distinct_directory_roots((*values[:-1], last_alias))


@pytest.mark.parametrize("left,right", [(None, None), ({}, {}), (1, "root")])
def test_comparison_rejects_nonresources_with_private_bounded_error(left, right):
    with pytest.raises(WorkflowValidationError) as error:
        compare_directory_resources(left, right)
    assert str(error.value) == "invalid_isolation"
    assert "/srv" not in str(error.value)


def test_pure_values_expose_no_execution_registration_or_mutable_payload_api():
    first = IsolationRegistration(binding(), resource("/srv/one", objects(1, 2, 3)))
    for value in (first, first.binding, first.resource):
        assert not hasattr(value, "__dict__")
        assert not hasattr(value, "execute")
        assert not hasattr(value, "dispatch")
        assert not hasattr(value, "authorized")
        assert not hasattr(value, "supported")
        assert not hasattr(value, "from_http")


def forged(value, **changes):
    result = object.__new__(type(value))
    for field in fields(value):
        object.__setattr__(result, field.name, changes.get(field.name, getattr(value, field.name)))
    return result


@pytest.mark.parametrize("field", ["isolation_ref", "adapter_ref", "policy_ref"])
def test_registration_revalidates_forged_frozen_catalog_revision_before_boolean_equality(field):
    valid = binding()
    ref = getattr(valid, field)
    bad = forged(valid, **{field: CatalogRef(ref.id, True)})
    assert bool is not int
    with pytest.raises(WorkflowValidationError, match="invalid_isolation"):
        IsolationRegistration(bad, resource("/srv/one", objects(1, 2, 3)))


@pytest.mark.parametrize("changes", [
    {"canonical_root": "/srv/../one"},
    {"lineage": objects(1, 2)},
    {"lineage": (DirectoryObjectIdentity(1, 1), DirectoryObjectIdentity(1, 2), {"device": 1, "inode": 3})},
    {"host_ref": True},
])
def test_public_comparison_revalidates_forged_frozen_resources_with_bounded_error(changes):
    original = resource("/srv/one", objects(1, 2, 3))
    malformed = forged(original, **changes)
    for call in (
        lambda: compare_directory_resources(malformed, original),
        lambda: compare_directory_resources(original, malformed),
        lambda: require_distinct_directory_roots((malformed,)),
        lambda: IsolationRegistration(binding(), malformed),
    ):
        with pytest.raises(WorkflowValidationError) as error:
            call()
        assert str(error.value) == "invalid_isolation"


def test_public_identity_and_snapshot_revalidate_forged_nested_boolean_numbers():
    original = resource("/srv/one", objects(1, 2, 3))
    bad_object = forged(original.root_object, device=True)
    malformed = forged(original, lineage=(*original.lineage[:-1], bad_object))
    registered = IsolationRegistration(binding(), original)
    malformed_registration = forged(registered, resource=malformed)
    for call in (
        lambda: malformed.resource_key,
        lambda: malformed.snapshot,
        lambda: malformed.digest,
        lambda: malformed_registration.resource_key,
        lambda: malformed_registration.snapshot,
        lambda: malformed_registration.digest,
    ):
        with pytest.raises(WorkflowValidationError, match="invalid_isolation"):
            call()


@pytest.mark.parametrize("factory,field,consume", [
    pytest.param(lambda: resource("/srv/one", objects(1, 2, 3)), "host_ref",
        lambda value: value.resource_key, id="resource-host-key"),
    pytest.param(lambda: resource("/srv/one", objects(1, 2, 3)), "canonical_root",
        lambda value: compare_directory_resources(value, resource("/srv/two", objects(1, 2, 4))),
        id="resource-path-compare"),
    pytest.param(lambda: IsolationRegistration(binding(), resource("/srv/one", objects(1, 2, 3))), "binding",
        lambda value: value.snapshot, id="registration-binding-snapshot"),
    pytest.param(lambda: binding().adapter_ref, "id",
        lambda value: IsolationRegistration(forged(binding(), adapter_ref=value), resource("/srv/one", objects(1, 2, 3))),
        id="catalog-reference-id"),
    pytest.param(lambda: DirectoryObjectIdentity(1, 3), "inode",
        lambda value: resource("/srv/one", (*objects(1, 2), value)), id="lineage-leaf-inode"),
])
def test_missing_frozen_fields_return_only_bounded_isolation_errors(factory, field, consume):
    value = factory()
    object.__delattr__(value, field)
    with pytest.raises(WorkflowValidationError) as error:
        consume(value)
    assert str(error.value) == "invalid_isolation"
