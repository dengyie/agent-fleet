"""Reader-19 isolation storage is explicit, exact and whole-pair backed up."""
from __future__ import annotations

import sqlite3

import pytest

from hub.infrastructure import (
    workflow_dag_schema,
    workflow_routing_schema,
    workflow_schema,
)
from hub.infrastructure import workflow_isolation_schema as isolation
from hub.infrastructure.platform_backup import BackupError, PlatformBackupService
from hub.infrastructure.workflow_repository import WorkflowRepositoryError
from hub.infrastructure.workflow_schema import inspect_schema
from tests.test_workflow_dag_migration import declarations, inventory, source_store
from tests.test_workflow_dag_routing import routed


def installed(tmp_path):
    repo, artifacts, artifact = routed(tmp_path)
    assert repo.migrate_workflow_isolation(enabled=True, artifact_root=artifacts,
        backup_root=tmp_path / "pre-isolation")
    return repo, artifacts, artifact


def test_reader18_is_not_silently_migrated(tmp_path):
    repo, _, _ = routed(tmp_path)
    before = inventory(repo.db_path), declarations(repo.db_path)
    with repo.transaction(write=False) as connection:
        assert isolation.inspect_optional_schema(connection) is False
    assert repo.migrate_workflow_isolation() is False
    assert (inventory(repo.db_path), declarations(repo.db_path)) == before


@pytest.mark.parametrize("value", [None, 0, 1, "true", [], {}])
def test_migration_gate_requires_exact_bool_and_changes_nothing(tmp_path, value):
    repo, artifacts, _ = routed(tmp_path)
    before = inventory(repo.db_path), declarations(repo.db_path)
    with pytest.raises(WorkflowRepositoryError, match="invalid_workflow_isolation_gate"):
        repo.migrate_workflow_isolation(enabled=value, artifact_root=artifacts,
            backup_root=tmp_path / "pre-isolation")
    assert (inventory(repo.db_path), declarations(repo.db_path)) == before
    assert not (tmp_path / "pre-isolation").exists()


def test_reader17_is_not_skipped_by_isolation_migration(tmp_path):
    repo, artifacts, _ = source_store(tmp_path)
    repo.migrate_dag(enabled=True, artifact_root=artifacts, backup_root=tmp_path / "pre-dag")
    before = inventory(repo.db_path), declarations(repo.db_path)
    with pytest.raises(WorkflowRepositoryError, match="workflow_isolation_predecessor_required"):
        repo.migrate_workflow_isolation(enabled=True, artifact_root=artifacts,
            backup_root=tmp_path / "pre-isolation")
    assert (inventory(repo.db_path), declarations(repo.db_path)) == before
    assert not (tmp_path / "pre-isolation").exists()


def test_reader18_and_old_reader19_compatibility(tmp_path, monkeypatch):
    repo, artifacts, _ = routed(tmp_path)
    with repo.transaction(write=False) as connection:
        assert inspect_schema(connection)["minimum_reader_version"] == 18
    repo.migrate_workflow_isolation(enabled=True, artifact_root=artifacts,
        backup_root=tmp_path / "pre-isolation")
    before = inventory(repo.db_path), declarations(repo.db_path)
    monkeypatch.setattr(workflow_schema, "READER_VERSION", 18)
    with repo.transaction(write=False) as connection, pytest.raises(workflow_schema.WorkflowSchemaError,
            match="unsupported_workflow_schema"):
        inspect_schema(connection)
    with pytest.raises(WorkflowRepositoryError, match="unsupported_workflow_schema"):
        repo.init()
    assert (inventory(repo.db_path), declarations(repo.db_path)) == before


def test_each_marker19_inspector_requires_full_successor_closure(tmp_path):
    repo, artifacts, _ = routed(tmp_path)
    repo.migrate_workflow_isolation(enabled=True, artifact_root=artifacts,
        backup_root=tmp_path / "pre-isolation")
    with repo.transaction(write=False) as connection:
        assert isolation.inspect_optional_schema(connection)
        assert workflow_dag_schema.inspect_optional_schema(connection)
        assert workflow_routing_schema.inspect_optional_schema(connection)
        assert inspect_schema(connection)["minimum_reader_version"] == 19


@pytest.mark.parametrize("phase", ["meta_table", "table", "index", "meta", "reader"])
def test_migration_faults_rollback_every_reader19_object(tmp_path, monkeypatch, phase):
    repo, artifacts, _ = routed(tmp_path)
    before = inventory(repo.db_path), declarations(repo.db_path)
    original = isolation._execute

    def fail(connection, sql, parameters=()):
        result = original(connection, sql, parameters)
        if ((phase == "meta_table" and sql.startswith("CREATE TABLE workflow_isolation_schema_meta"))
                or (phase == "table" and sql.startswith("CREATE TABLE workflow_isolation_registrations"))
                or (phase == "index" and sql.startswith("CREATE INDEX"))
                or (phase == "meta" and sql.startswith("INSERT INTO workflow_isolation_schema_meta"))
                or (phase == "reader" and sql.startswith("UPDATE workflow_schema_meta"))):
            raise sqlite3.OperationalError("injected")
        return result

    monkeypatch.setattr(isolation, "_execute", fail)
    with pytest.raises(WorkflowRepositoryError, match="workflow_isolation_migration_failed"):
        repo.migrate_workflow_isolation(enabled=True, artifact_root=artifacts,
            backup_root=tmp_path / "pre-isolation")
    assert (inventory(repo.db_path), declarations(repo.db_path)) == before
    assert inventory(tmp_path / "pre-isolation" / "platform.db") == before[0]


def test_backup_failure_leaves_reader18_untouched(tmp_path, monkeypatch):
    repo, artifacts, _ = routed(tmp_path)
    before = inventory(repo.db_path), declarations(repo.db_path)

    def fail(*_args, **_kwargs):
        raise BackupError("injected")

    monkeypatch.setattr(PlatformBackupService, "_create_backup_under_barrier", fail)
    with pytest.raises(WorkflowRepositoryError, match="workflow_isolation_backup_failed"):
        repo.migrate_workflow_isolation(enabled=True, artifact_root=artifacts,
            backup_root=tmp_path / "pre-isolation")
    assert (inventory(repo.db_path), declarations(repo.db_path)) == before


@pytest.mark.parametrize("corrupt", ["table", "index", "marker", "unknown"])
def test_reader19_corruption_rejects_inspection_and_backup(tmp_path, corrupt):
    repo, _, _ = installed(tmp_path)
    with repo.transaction() as connection:
        if corrupt == "table":
            connection.execute("DROP TABLE workflow_isolation_registrations")
        elif corrupt == "index":
            connection.execute("DROP INDEX workflow_isolation_resource")
        elif corrupt == "marker":
            connection.execute("PRAGMA ignore_check_constraints=ON")
            connection.execute("UPDATE workflow_isolation_schema_meta SET minimum_reader_version=18")
        else:
            connection.execute("CREATE TABLE workflow_isolation_extra(x)")
    with repo.transaction(write=False) as connection, pytest.raises(workflow_schema.WorkflowSchemaError):
        inspect_schema(connection)
    with pytest.raises(BackupError):
        PlatformBackupService().create_backup(repo.db_path, tmp_path / "artifacts", tmp_path / "bad-backup")


def test_pre_and_post_migration_backup_restore_keep_their_reader_contract(tmp_path):
    repo, artifacts, _ = routed(tmp_path)
    pre = tmp_path / "pre-isolation"
    repo.migrate_workflow_isolation(enabled=True, artifact_root=artifacts, backup_root=pre)
    service = PlatformBackupService()
    pre_restore = tmp_path / "pre-restore"
    service.restore_backup(pre, pre_restore)
    with sqlite3.connect(pre_restore / "platform.db") as connection:
        assert inspect_schema(connection)["minimum_reader_version"] == 18
        assert not isolation.inspect_optional_schema(connection)
    post = tmp_path / "post-isolation"
    service.create_backup(repo.db_path, artifacts, post)
    post_restore = tmp_path / "post-restore"
    service.restore_backup(post, post_restore)
    with sqlite3.connect(post_restore / "platform.db") as connection:
        assert inspect_schema(connection)["minimum_reader_version"] == 19
        assert isolation.validate_snapshot(connection)
    assert inventory(pre_restore / "platform.db")["workflow_schema_meta"][0][2] == 18
    assert inventory(post_restore / "platform.db")["workflow_schema_meta"][0][2] == 19


def test_explicit_migration_preserves_original_rows_and_full_prebackup(tmp_path):
    repo, artifacts, _ = routed(tmp_path)
    before, ddl = inventory(repo.db_path), declarations(repo.db_path)
    assert repo.migrate_workflow_isolation(enabled=True, artifact_root=artifacts,
        backup_root=tmp_path / "pre-isolation")
    after = inventory(repo.db_path)
    for table, rows in before.items():
        assert after[table] == ([(1, 1, 19, "open")] if table == "workflow_schema_meta" else rows)
    assert all(item in declarations(repo.db_path) for item in ddl)
    assert inventory(tmp_path / "pre-isolation" / "platform.db") == before
    with repo.transaction(write=False) as connection:
        assert inspect_schema(connection)["minimum_reader_version"] == 19
        assert isolation.validate_snapshot(connection)
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
    assert repo.migrate_workflow_isolation() is False


@pytest.mark.parametrize("phase", ["before_backup", "after_backup", "verification", "postinspect", "before_commit", "after_commit"])
def test_failure_boundaries_preserve_reader18_or_exact_committed19(tmp_path, monkeypatch, phase):
    repo, artifacts, _ = routed(tmp_path)
    before, ddl = inventory(repo.db_path), declarations(repo.db_path)
    create = PlatformBackupService._create_backup_under_barrier
    verify = PlatformBackupService.inspect_backup
    execute = isolation._execute
    validate = isolation.validate_snapshot

    def create_fault(self, *args):
        if phase == "before_backup":
            raise BackupError("injected")
        result = create(self, *args)
        if phase == "after_backup":
            raise BackupError("injected")
        return result

    def verify_fault(self, *args):
        if phase == "verification":
            raise BackupError("injected")
        return verify(self, *args)

    def execute_fault(connection, sql, parameters=()):
        if phase == "before_commit" and sql == "COMMIT":
            raise sqlite3.OperationalError("injected")
        result = execute(connection, sql, parameters)
        if phase == "after_commit" and sql == "COMMIT":
            raise sqlite3.OperationalError("injected")
        return result

    def validate_fault(connection):
        result = validate(connection)
        if phase == "postinspect" and result:
            raise isolation.WorkflowIsolationSchemaError("injected")
        return result

    with monkeypatch.context() as patch:
        patch.setattr(PlatformBackupService, "_create_backup_under_barrier", create_fault)
        patch.setattr(PlatformBackupService, "inspect_backup", verify_fault)
        patch.setattr(isolation, "_execute", execute_fault)
        patch.setattr(isolation, "validate_snapshot", validate_fault)
        with pytest.raises(WorkflowRepositoryError):
            repo.migrate_workflow_isolation(enabled=True, artifact_root=artifacts,
                backup_root=tmp_path / "pre-isolation")
    if phase == "after_commit":
        with repo.transaction(write=False) as connection:
            assert inspect_schema(connection)["minimum_reader_version"] == 19
            assert isolation.validate_snapshot(connection)
        assert repo.migrate_workflow_isolation(enabled=True) is False
    else:
        assert inventory(repo.db_path) == before
        assert declarations(repo.db_path) == ddl
    if phase != "before_backup":
        assert inventory(tmp_path / "pre-isolation" / "platform.db") == before
        assert PlatformBackupService().inspect_backup(tmp_path / "pre-isolation")["artifact_count"] == 1


@pytest.mark.parametrize("entry", ["aggregate", "dag", "routing", "leaf"])
@pytest.mark.parametrize("marker", [18, 20])
def test_installed_isolation_rejects_changed_original_reader_from_each_entry(tmp_path, entry, marker):
    repo, _, _ = installed(tmp_path)
    with repo.transaction() as connection:
        connection.execute("UPDATE workflow_schema_meta SET minimum_reader_version=?", (marker,))
    inspectors = {"aggregate": inspect_schema, "dag": workflow_dag_schema.inspect_optional_schema,
        "routing": workflow_routing_schema.inspect_optional_schema, "leaf": isolation.inspect_optional_schema}
    errors = (workflow_schema.WorkflowSchemaError, workflow_dag_schema.WorkflowDagSchemaError,
        workflow_routing_schema.WorkflowRoutingSchemaError, isolation.WorkflowIsolationSchemaError)
    with repo.transaction(write=False) as connection, pytest.raises(errors):
        inspectors[entry](connection)


def test_disabled_migration_and_init_still_validate_installed_rows(tmp_path):
    repo, _, _ = installed(tmp_path)
    with repo.transaction() as connection:
        connection.execute("DROP INDEX workflow_isolation_resource")
    before, ddl = inventory(repo.db_path), declarations(repo.db_path)
    with pytest.raises(WorkflowRepositoryError):
        repo.migrate_workflow_isolation(enabled=False)
    with pytest.raises(WorkflowRepositoryError):
        repo.init()
    assert (inventory(repo.db_path), declarations(repo.db_path)) == (before, ddl)


def test_migration_respects_exact_approved_ddl_and_prior_declarations(tmp_path):
    import re
    from pathlib import Path

    plan = Path("docs/superpowers/plans/2026-12-03-dag-isolation-registry.md").read_text(encoding="utf-8")
    block = plan.split("```sql\n", 1)[1].split("```", 1)[0]
    declarations_in_plan = re.findall(r"(CREATE (?:TABLE|INDEX) ([a-z_]+).*?);", block, re.DOTALL)
    assert {name: isolation._normalise(sql) for sql, name in declarations_in_plan} == {
        name: isolation._normalise(sql) for name, sql in {**isolation.DDL, **isolation.INDEXES}.items()}


@pytest.mark.parametrize("marker", [18, 19])
def test_all_original_optional_inspectors_keep_their_own_contracts(tmp_path, marker):
    from hub.infrastructure import (
        capability_schema,
        engine_health_schema,
        integration_identity_schema,
        workflow_external_schema,
        workflow_summary_schema,
    )

    repo, artifacts, _ = routed(tmp_path)
    if marker == 19:
        repo.migrate_workflow_isolation(enabled=True, artifact_root=artifacts,
            backup_root=tmp_path / "pre-isolation")
    inspectors = (capability_schema.inspect_capability_schema,
        engine_health_schema.inspect_optional_schema, integration_identity_schema.inspect_integration_schema,
        workflow_external_schema.inspect_external_schema, workflow_summary_schema.inspect_summary_schema)
    with repo.transaction() as connection:
        for inspect in inspectors:
            assert not inspect(connection)
        for module in (capability_schema, integration_identity_schema, workflow_external_schema, workflow_summary_schema):
            for statement in module.STATEMENTS:
                connection.execute(statement)
        engine_health_schema.install(connection)
        for inspect in inspectors:
            assert inspect(connection)
        assert inspect_schema(connection)["minimum_reader_version"] == marker
        connection.execute("UPDATE capability_schema_meta SET schema_version=2")
        from hub.domain.capability import CapabilityStoreError
        with pytest.raises(CapabilityStoreError, match="unsupported_capability_schema"):
            capability_schema.inspect_capability_schema(connection)


def test_schema_catalog_is_fresh_once_per_aggregate_call(tmp_path, monkeypatch):
    from hub.infrastructure import workflow_schema_catalog

    repo, _, _ = installed(tmp_path)
    original = workflow_schema_catalog.read_schema_catalog
    count = []

    def counted(connection):
        count.append(1)
        return original(connection)

    monkeypatch.setattr(workflow_schema_catalog, "read_schema_catalog", counted)
    with repo.transaction() as connection:
        assert inspect_schema(connection)["minimum_reader_version"] == 19
        assert len(count) == 1
        connection.execute("CREATE TABLE workflow_isolation_unrecognized(x)")
        with pytest.raises(workflow_schema.WorkflowSchemaError):
            inspect_schema(connection)
        assert len(count) == 2


@pytest.mark.parametrize("corrupt", ["view", "trigger", "extra_column", "weakened_check", "extra_index", "foreign_key"])
def test_unknown_namespace_and_altered_physical_declarations_fail_closed(tmp_path, corrupt):
    repo, _, _ = installed(tmp_path)
    with repo.transaction() as connection:
        if corrupt == "view":
            connection.execute("CREATE VIEW workflow_isolation_odd AS SELECT 1")
        elif corrupt == "trigger":
            connection.execute("CREATE TRIGGER unexpected AFTER INSERT ON workflow_isolation_registrations BEGIN SELECT 1; END")
        elif corrupt == "extra_column":
            connection.execute("ALTER TABLE workflow_isolation_registrations ADD COLUMN hidden_extra TEXT")
        elif corrupt == "extra_index":
            connection.execute("CREATE INDEX extra_index ON workflow_isolation_registrations(mode)")
        else:
            connection.execute("PRAGMA writable_schema=ON")
            if corrupt == "weakened_check":
                connection.execute("UPDATE sqlite_master SET sql=replace(sql, 'BETWEEN 1 AND 16384', 'BETWEEN 0 AND 16384') "
                    "WHERE name='workflow_isolation_registrations'")
            else:
                connection.execute("UPDATE sqlite_master SET sql=replace(sql, 'REFERENCES workspaces(owner_id,workspace_id)', "
                    "'REFERENCES workspaces(workspace_id,owner_id)') WHERE name='workflow_isolation_registrations'")
    with repo.transaction(write=False) as connection, pytest.raises(workflow_schema.WorkflowSchemaError):
        inspect_schema(connection)
