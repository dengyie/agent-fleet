"""Original platform isolation registrations are immutable observations only."""
from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest

from fleet_core.workflow.contract_types import CatalogRef
from hub.domain.workflow_isolation import (
    DirectoryObjectIdentity,
    DirectoryResourceIdentity,
    IsolationRegistration,
    IsolationTargetBinding,
)
from hub.infrastructure import workflow_isolation_schema
from hub.infrastructure.platform_db_catalog import PlatformCatalogMixin, catalog_digest
from hub.infrastructure.workflow_isolation_registry import (
    WorkflowIsolationRegistry,
    WorkflowIsolationRegistryError,
)
from tests.test_workflow_dag_migration import declarations, inventory
from tests.test_workflow_dag_routing import routed


@pytest.mark.parametrize("value", [None, 0, 1, "true", [], {}])
def test_registration_gate_is_exact_bool(tmp_path, value):
    repo, _, _ = routed(tmp_path)
    with pytest.raises(WorkflowIsolationRegistryError, match="invalid_workflow_isolation_gate"):
        WorkflowIsolationRegistry(repo, registration_enabled=value)


def test_default_registration_gate_never_initializes_or_writes(tmp_path):
    repo, _, _ = routed(tmp_path)
    with pytest.raises(WorkflowIsolationRegistryError, match="workflow_isolation_registration_disabled"):
        WorkflowIsolationRegistry(repo).register(None)


def resource(path="/srv/workspaces/one", leaves=(1, 2, 3, 4)):
    return DirectoryResourceIdentity("hub-1", "mounts-1", path,
        tuple(DirectoryObjectIdentity(1, inode) for inode in leaves))


def target_binding(repo, *, ref="isolation-one", revision=1, **changes):
    with repo.transaction(write=False) as connection:
        workspace = connection.execute("SELECT * FROM workspaces WHERE owner_id=?", ("owner@example.test",)).fetchone()
        digest = catalog_digest(PlatformCatalogMixin._row_workspace(workspace))
    values = {
        "owner_id": "owner@example.test", "workspace_id": "workspace-a",
        "isolation_ref": CatalogRef(ref, revision), "mode": "isolated_writer", "backend": "directory",
        "target_key": "native-target-one", "adapter_ref": CatalogRef("native", 1),
        "policy_ref": CatalogRef("policy-one", 2), "workspace_catalog_digest": digest,
        "target_digest": "b" * 64,
    }
    values.update(changes)
    return IsolationTargetBinding(**values)


def registered(repo, *, ref="isolation-one", revision=1, path="/srv/workspaces/one", leaves=(1, 2, 3, 4)):
    return IsolationRegistration(target_binding(repo, ref=ref, revision=revision), resource(path, leaves))


def installed(repo, artifacts, tmp_path):
    repo.migrate_workflow_isolation(enabled=True, artifact_root=artifacts,
        backup_root=tmp_path / "pre-isolation")
    return WorkflowIsolationRegistry(repo, registration_enabled=True)


def test_registration_is_exactly_replayable_and_resolves_without_writing(tmp_path):
    repo, artifacts, _ = routed(tmp_path)
    registry = installed(repo, artifacts, tmp_path)
    value = registered(repo)
    assert registry.register(value) == value
    before = inventory(repo.db_path), declarations(repo.db_path)
    with repo.transaction(write=False) as connection:
        resolved = registry.resolve(connection, binding=value.binding)
        assert resolved == value
        assert registry.register(value) == value
    assert (inventory(repo.db_path), declarations(repo.db_path)) == before


def test_same_revision_changed_observation_conflicts_without_update(tmp_path):
    repo, artifacts, _ = routed(tmp_path)
    registry = installed(repo, artifacts, tmp_path)
    original = registered(repo)
    registry.register(original)
    before = inventory(repo.db_path)
    changed = replace(original, resource=resource("/srv/workspaces/replaced", (1, 2, 3, 9)))
    with pytest.raises(WorkflowIsolationRegistryError, match="workflow_isolation_registration_conflict"):
        registry.register(changed)
    assert inventory(repo.db_path) == before


def test_current_workspace_catalog_change_makes_registration_unresolvable_but_history_valid(tmp_path):
    repo, artifacts, _ = routed(tmp_path)
    registry = installed(repo, artifacts, tmp_path)
    value = registered(repo)
    registry.register(value)
    with repo.transaction() as connection:
        connection.execute("UPDATE workspaces SET root_path='/changed' WHERE owner_id=? AND workspace_id=?",
            (value.binding.owner_id, value.binding.workspace_id))
    with repo.transaction(write=False) as connection:
        assert registry.resolve(connection, binding=value.binding) is None
        assert workflow_isolation_schema.validate_snapshot(connection)


def test_distinct_rejects_physical_alias_even_across_logical_revisions(tmp_path):
    repo, artifacts, _ = routed(tmp_path)
    registry = installed(repo, artifacts, tmp_path)
    first = registered(repo, ref="isolation-one", path="/srv/workspaces/one")
    second = registered(repo, ref="isolation-two", revision=2,
        path="/srv/aliases/one", leaves=(1, 2, 8, 4))
    registry.register(first)
    registry.register(second)
    with repo.transaction(write=False) as connection, pytest.raises(
            WorkflowIsolationRegistryError, match="isolation_resource_conflict"):
        registry.resolve_distinct(connection, bindings=(first.binding, second.binding))


def test_distinct_collection_is_bounded_before_database_reads(tmp_path):
    repo, artifacts, _ = routed(tmp_path)
    registry = installed(repo, artifacts, tmp_path)
    binding = target_binding(repo)
    with repo.transaction(write=False) as connection, pytest.raises(
            WorkflowIsolationRegistryError, match="invalid_isolation_collection"):
        registry.resolve_distinct(connection, bindings=(binding,) * 33)


@pytest.mark.parametrize("shadow", ["attached", "temp"])
def test_resolve_rejects_nonoriginal_or_shadowing_connection_without_mutation(tmp_path, shadow):
    repo, artifacts, _ = routed(tmp_path)
    registry = installed(repo, artifacts, tmp_path)
    value = registered(repo)
    registry.register(value)
    other = tmp_path / "other.db"
    with repo.transaction(write=False) as connection:
        if shadow == "attached":
            connection.execute("ATTACH DATABASE ? AS other", (str(other),))
        else:
            connection.execute("CREATE TEMP TABLE workflow_isolation_registrations(x)")
        with pytest.raises(WorkflowIsolationRegistryError, match="invalid_workflow_isolation_transaction"):
            registry.resolve(connection, binding=value.binding)


@pytest.mark.parametrize("corrupt", ["snapshot", "digest", "extra"])
def test_offline_validator_rejects_corrupt_registered_history(tmp_path, corrupt):
    repo, artifacts, _ = routed(tmp_path)
    registry = installed(repo, artifacts, tmp_path)
    value = registered(repo)
    registry.register(value)
    with repo.transaction() as connection:
        if corrupt == "snapshot":
            connection.execute("UPDATE workflow_isolation_registrations SET resource_snapshot=?",
                (b'{"wrong":true}',))
        elif corrupt == "digest":
            connection.execute("UPDATE workflow_isolation_registrations SET registration_digest=?", ("0" * 64,))
        else:
            connection.execute("CREATE TABLE workflow_isolation_extra(x)")
    with repo.transaction(write=False) as connection, pytest.raises(workflow_isolation_schema.WorkflowIsolationSchemaError):
        workflow_isolation_schema.validate_snapshot(connection)


def test_registration_replay_is_serialized_by_original_platform_writer(tmp_path):
    repo, artifacts, _ = routed(tmp_path)
    registry = installed(repo, artifacts, tmp_path)
    value = registered(repo)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = tuple(pool.map(registry.register, (value, value)))
    assert results == (value, value)
    with repo.transaction(write=False) as connection:
        assert connection.execute("SELECT count(*) FROM workflow_isolation_registrations").fetchone()[0] == 1


@pytest.mark.parametrize("change", ["owner_id", "workspace_id", "isolation_ref", "mode", "backend", "target_key",
    "adapter_ref", "policy_ref", "workspace_catalog_digest", "target_digest"])
def test_resolve_requires_each_exact_trusted_binding_field(tmp_path, change):
    repo, artifacts, _ = routed(tmp_path)
    registry = installed(repo, artifacts, tmp_path)
    value = registered(repo)
    registry.register(value)
    changed = {"owner_id": "other@example.test", "workspace_id": "other-ws", "isolation_ref": CatalogRef("other-isolation", 2),
        "mode": "serial_writer", "backend": "directory", "target_key": "other-target",
        "adapter_ref": CatalogRef("native", 2), "policy_ref": CatalogRef("policy-one", 3),
        "workspace_catalog_digest": "a" * 64, "target_digest": "c" * 64}[change]
    if change == "backend":
        # No second backend is valid in this observation contract.
        changed_binding = replace(value.binding)
        object.__setattr__(changed_binding, "backend", "other")
        with repo.transaction(write=False) as connection, pytest.raises(WorkflowIsolationRegistryError, match="invalid_isolation"):
            registry.resolve(connection, binding=changed_binding)
    else:
        with repo.transaction(write=False) as connection:
            assert registry.resolve(connection, binding=replace(value.binding, **{change: changed})) is None


@pytest.mark.parametrize("mutate", ["binding", "resource", "leaf", "missing_binding", "missing_resource"])
def test_forged_frozen_registration_is_revalidated_before_writer(tmp_path, mutate):
    repo, artifacts, _ = routed(tmp_path)
    registry = installed(repo, artifacts, tmp_path)
    value = registered(repo)
    if mutate == "binding":
        object.__setattr__(value.binding.isolation_ref, "revision", True)
    elif mutate == "resource":
        object.__setattr__(value.resource, "canonical_root", "/../wrong")
    elif mutate == "leaf":
        object.__setattr__(value.resource.lineage[-1], "inode", True)
    elif mutate == "missing_binding":
        object.__delattr__(value.binding, "target_digest")
    else:
        object.__delattr__(value, "resource")
    before = inventory(repo.db_path)
    with pytest.raises(WorkflowIsolationRegistryError, match="invalid_isolation"):
        registry.register(value)
    assert inventory(repo.db_path) == before


@pytest.mark.parametrize("mode", ["clean", "foreign", "notransaction", "foreign_keys_off"])
def test_resolve_reads_same_original_connection_without_temp_or_property_changes(tmp_path, mode):
    repo, artifacts, _ = routed(tmp_path)
    registry = installed(repo, artifacts, tmp_path)
    value = registered(repo)
    registry.register(value)
    db = repo.db_path if mode != "foreign" else tmp_path / "foreign.db"
    connection = sqlite3.connect(db, isolation_level=None)
    try:
        connection.execute("PRAGMA foreign_keys=" + ("OFF" if mode == "foreign_keys_off" else "ON"))
        if mode != "notransaction":
            connection.execute("BEGIN")
        before = connection.in_transaction, connection.total_changes, connection.row_factory, connection.execute("PRAGMA database_list").fetchall()
        if mode == "clean":
            connection.execute("PRAGMA query_only=ON")
            assert registry.resolve(connection, binding=value.binding) == value
        else:
            with pytest.raises(WorkflowIsolationRegistryError, match="invalid_workflow_isolation_transaction"):
                registry.resolve(connection, binding=value.binding)
        after = connection.in_transaction, connection.total_changes, connection.row_factory, connection.execute("PRAGMA database_list").fetchall()
        assert before == after
    finally:
        connection.close()


@pytest.mark.parametrize("kind", ["plain", "encrypted"])
def test_historical_observations_restore_offline_without_recorded_paths_or_current_catalog(tmp_path, kind):
    from hub.infrastructure.platform_backup import PlatformBackupService

    repo, artifacts, _ = routed(tmp_path)
    registry = installed(repo, artifacts, tmp_path)
    value = registered(repo, path="/absent-historical/never-created/workspace")
    registry.register(value)
    with repo.transaction() as connection:
        connection.execute("UPDATE workspaces SET root_path='/changed-current',enabled=0")
    service = PlatformBackupService()
    backup, restore = tmp_path / "historical-backup", tmp_path / "historical-restore"
    if kind == "plain":
        service.create_backup(repo.db_path, artifacts, backup)
        service.restore_backup(backup, restore)
    else:
        key = b"\x01" * 32
        service.create_encrypted_backup(repo.db_path, artifacts, backup, key, "fixture-key")
        service.restore_encrypted_backup(backup, restore, key, expected_key_id="fixture-key")
    with sqlite3.connect(restore / "platform.db") as connection:
        assert workflow_isolation_schema.validate_snapshot(connection)
        row = connection.execute("SELECT " + ",".join(workflow_isolation_schema.ROW_COLUMNS) +
            " FROM workflow_isolation_registrations").fetchone()
        assert workflow_isolation_schema.registration_from_row(row) == value
    assert not (tmp_path / "absent-historical").exists()


@pytest.mark.parametrize("mutation", ["whitespace", "duplicate", "extra", "bool_version", "trailing", "blobtype",
    "indexed_owner", "indexed_revision", "indexed_mode", "resource_key", "resource_digest", "registration_digest"])
def test_canonical_row_closure_rejects_each_duplicate_or_malformed_original_fact(tmp_path, mutation):
    import json

    repo, artifacts, _ = routed(tmp_path)
    registry = installed(repo, artifacts, tmp_path)
    value = registered(repo)
    registry.register(value)
    with repo.transaction() as connection:
        row = connection.execute("SELECT " + ",".join(workflow_isolation_schema.ROW_COLUMNS) +
            " FROM workflow_isolation_registrations").fetchone()
    values = list(row)
    if mutation in {"whitespace", "duplicate", "extra", "bool_version", "trailing"}:
        payload = json.loads(value.snapshot)
        if mutation == "whitespace":
            snapshot = b" " + value.snapshot
        elif mutation == "duplicate":
            snapshot = value.snapshot.replace(b'"schema_version":1', b'"schema_version":1,"schema_version":1')
        elif mutation == "extra":
            payload["extra"] = 1
            snapshot = json.dumps(payload, separators=(",", ":")).encode()
        elif mutation == "bool_version":
            snapshot = value.snapshot.replace(b'"schema_version":1', b'"schema_version":true')
        else:
            snapshot = value.snapshot + b"{}"
        values[16] = snapshot
    else:
        index, replacement = {"blobtype": (14, value.resource.snapshot.decode()), "indexed_owner": (0, "other@example.test"),
            "indexed_revision": (3, True), "indexed_mode": (4, "serial_writer"), "resource_key": (13, "0" * 64),
            "resource_digest": (15, "0" * 64), "registration_digest": (17, "0" * 64)}[mutation]
        values[index] = replacement
    with pytest.raises(workflow_isolation_schema.WorkflowIsolationSchemaError):
        workflow_isolation_schema.registration_from_row(values)


def test_maximum_distinct_selection_and_keyset_paged_history(tmp_path, monkeypatch):
    repo, artifacts, _ = routed(tmp_path)
    registry = installed(repo, artifacts, tmp_path)
    original = registered(repo)
    values = []
    # This is an offline real-row fixture, not a production registration bypass
    # or a permit. It crosses two keyset pages and preserves original sparse IDs.
    with repo.transaction() as connection:
        for index in range(130):
            value = replace(original, binding=replace(original.binding, isolation_ref=CatalogRef(f"isolation-{index:03}", 1)),
                resource=resource(f"/srv/workspaces/root-{index:03}", (1, 2, 3, 100 + index)))
            columns = workflow_isolation_schema.registration_columns(value)
            connection.execute("INSERT INTO workflow_isolation_registrations(rowid," +
                ",".join(workflow_isolation_schema.ROW_COLUMNS) + ") VALUES(" + ",".join("?" for _ in range(len(columns) + 1)) + ")",
                (index * 2 - 10, *columns))
            values.append(value)
    with repo.transaction(write=False) as connection:
        assert workflow_isolation_schema.validate_snapshot(connection)
        from hub.infrastructure import workflow_schema_catalog
        read_catalog = workflow_schema_catalog.read_schema_catalog
        count = []

        def counted(connection):
            count.append(1)
            return read_catalog(connection)

        monkeypatch.setattr(workflow_schema_catalog, "read_schema_catalog", counted)
        assert registry.resolve_distinct(connection, bindings=tuple(item.binding for item in values[:32])) == tuple(values[:32])
        assert len(count) == 1  # One call-local aggregate inventory, independent of 32 bindings.
    with repo.transaction() as connection:
        connection.execute("UPDATE workflow_isolation_registrations SET registration_digest=? WHERE isolation_ref_id=?",
            ("0" * 64, "isolation-129"))
    with repo.transaction(write=False) as connection, pytest.raises(workflow_isolation_schema.WorkflowIsolationSchemaError):
        workflow_isolation_schema.validate_snapshot(connection)


@pytest.mark.parametrize("relation", ["overlap", "uncomparable", "other_owner", "missing"])
def test_distinct_uses_physical_facts_across_scope_and_never_falls_back(tmp_path, relation):
    repo, artifacts, _ = routed(tmp_path)
    registry = installed(repo, artifacts, tmp_path)
    first = registered(repo)
    second = replace(first, binding=replace(first.binding, isolation_ref=CatalogRef("second", 1)),
        resource=resource("/srv/workspaces/one/nested", (1, 2, 3, 4, 5)))
    reason = "isolation_resource_conflict"
    if relation == "uncomparable":
        second = replace(second, resource=replace(resource("/srv/workspaces/two", (1, 2, 3, 5)), namespace_ref="other-namespace"))
        reason = "isolation_resource_uncomparable"
    elif relation == "other_owner":
        second = replace(second, binding=replace(second.binding, owner_id="other@example.test"), resource=first.resource)
    elif relation == "missing":
        reason = "workflow_isolation_registration_missing"
    registry.register(first)
    if relation != "missing":
        registry.register(second)
    with repo.transaction(write=False) as connection, pytest.raises(WorkflowIsolationRegistryError, match=reason):
        registry.resolve_distinct(connection, bindings=(first.binding, second.binding))


def test_corrupt_history_prevents_new_backup_and_rehashed_restore_publication(tmp_path):
    import hashlib
    import json

    from hub.infrastructure.platform_backup import BackupError, PlatformBackupService

    repo, artifacts, _ = routed(tmp_path)
    registry = installed(repo, artifacts, tmp_path)
    registry.register(registered(repo))
    service = PlatformBackupService()
    backup = tmp_path / "post-isolation"
    service.create_backup(repo.db_path, artifacts, backup)
    with repo.transaction() as connection:
        connection.execute("UPDATE workflow_isolation_registrations SET resource_key=?", ("0" * 64,))
    with pytest.raises(BackupError):
        service.create_backup(repo.db_path, artifacts, tmp_path / "bad-live-backup")
    assert not (tmp_path / "bad-live-backup").exists()
    database = backup / "platform.db"
    with sqlite3.connect(database) as connection:
        connection.execute("UPDATE workflow_isolation_registrations SET resource_key=?", ("0" * 64,))
    # The outer file digest is deliberately repaired: inner row closure must
    # still block restore before its destination is published.
    manifest = backup / "backup.json"
    document = json.loads(manifest.read_text(encoding="utf-8"))
    document["database"]["size"] = database.stat().st_size
    document["database"]["sha256"] = hashlib.sha256(database.read_bytes()).hexdigest()
    manifest.write_text(json.dumps(document, sort_keys=True, separators=(",", ":")), encoding="utf-8")
    with pytest.raises(BackupError):
        service.restore_backup(backup, tmp_path / "bad-restore")
    assert not (tmp_path / "bad-restore").exists()


@pytest.mark.parametrize("field", ["resource_snapshot", "registration_snapshot"])
def test_blob_size_type_and_sqlite_constraints_are_enforced(tmp_path, field):
    repo, artifacts, _ = routed(tmp_path)
    registry = installed(repo, artifacts, tmp_path)
    value = registered(repo)
    registry.register(value)
    with repo.transaction() as connection:
        for payload in ("not-a-blob", b"", b"x" * 32769):
            with pytest.raises(sqlite3.IntegrityError):
                connection.execute(f"UPDATE workflow_isolation_registrations SET {field}=?", (payload,))
    with repo.transaction(write=False) as connection:
        assert workflow_isolation_schema.validate_snapshot(connection)
