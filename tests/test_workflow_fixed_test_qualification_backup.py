"""Qualification integration uses the original artifact and quarantine owners."""
from __future__ import annotations

import sqlite3
from dataclasses import replace
from types import SimpleNamespace

import pytest

from fleet_core.workflow.contract_types import ArtifactReference
from hub.infrastructure import workflow_fixed_test_qualification_schema as qualification_schema
from hub.infrastructure.platform_backup import BackupError, PlatformBackupService
from hub.infrastructure.platform_db import PlatformRepository
from hub.infrastructure.workflow_fixed_test_qualification_repository import (
    WorkflowFixedTestQualificationRepository,
    WorkflowFixedTestQualificationRepositoryError,
)
from hub.infrastructure.workflow_repository import WorkflowRepository
from hub.platform.artifacts import ArtifactStore
from tests.test_workflow_dag_fixed_test_contract import qualification, registration
from tests.test_workflow_fixed_test_qualification_integration import migrate, reader22
from tests.test_workflow_repository import OWNER, WORKSPACE

pytest_plugins = ("test_workflow_fixed_test_reader21_backup_authority",)


@pytest.fixture
def populated(tmp_path):
    workflows, artifacts, _manifest = reader22(tmp_path)
    platform = PlatformRepository(workflows.db_path)
    enrollment = platform.enroll_node(OWNER, {"node_id": "node-a", "label": "qualification-node"})
    authenticated = platform.authenticate_node_credential("node-a", enrollment["credential"].split(":", 1)[1])
    assert authenticated is not None
    evidence_path = tmp_path / "qualification-evidence.json"
    evidence_path.write_bytes(b'{"fixture":"qualification-observation"}')
    evidence = ArtifactStore(artifacts).put_file(OWNER, WORKSPACE, evidence_path)
    policy = replace(qualification(), qualification_evidence=(ArtifactReference(
        evidence["artifact_id"], evidence["sha256"], evidence["size"]),))
    registered = replace(registration(), owner_id=OWNER, workspace_id=WORKSPACE)
    migrate(workflows, artifacts, tmp_path / "pre-qualification")
    store = WorkflowFixedTestQualificationRepository(workflows)
    store.register_admin_policy(registered, qualification_policy=policy,
                                expected_issuer="controller-a", actor_id="admin-a", now=11)
    with workflows.transaction() as connection:
        store.record_node_observation(connection, registration_id=registered.registration_id,
            issuer_id="controller-a", owner_id=OWNER, workspace_id=WORKSPACE,
            node_id=policy.node_id, node_boot_id=policy.node_boot_id, qualification=policy,
            credential_fingerprint=authenticated["credential_fingerprint"], now=12)
    return SimpleNamespace(workflows=workflows, artifacts=artifacts, platform=platform,
                           store=store, policy=policy, registered=registered,
                           fingerprint=authenticated["credential_fingerprint"])


@pytest.mark.parametrize("encrypted", [False, True])
def test_populated_qualification_history_round_trips_without_restoring_authority(populated, tmp_path, encrypted):
    value = populated
    service = PlatformBackupService()
    backup, restored = tmp_path / "history-backup", tmp_path / "history-restore"
    if encrypted:
        key = b"h" * 32
        service.create_encrypted_backup(value.workflows.db_path, value.artifacts, backup, key, "history")
        service.restore_encrypted_backup(backup, restored, key, expected_key_id="history")
    else:
        service.create_backup(value.workflows.db_path, value.artifacts, backup)
        service.restore_backup(backup, restored)
    restored_workflows = WorkflowRepository(restored / "platform.db")
    restored_store = WorkflowFixedTestQualificationRepository(restored_workflows)
    with restored_workflows.transaction() as connection:
        assert qualification_schema.validate_snapshot(connection)
        assert tuple(connection.execute(
            "SELECT registration_snapshot,qualification_policy_snapshot,lifecycle "
            "FROM platform_fixed_test_sandbox_registrations"
        ).fetchone()) == (value.registered.canonical_bytes, value.policy.canonical_bytes, "active")
        assert tuple(connection.execute(
            "SELECT qualification_snapshot,credential_fingerprint,observation_sequence "
            "FROM platform_fixed_test_qualification_observations"
        ).fetchone()) == (value.policy.canonical_bytes, value.fingerprint, 1)
        with pytest.raises(WorkflowFixedTestQualificationRepositoryError):
            restored_store.read_current_in_writer(connection, registration=value.registered,
                expected_issuer="controller-a", owner_id=OWNER, workspace_id=WORKSPACE,
                node_id=value.policy.node_id, node_boot_id=value.policy.node_boot_id,
                credential_fingerprint=value.fingerprint, source_alias="source", now=13)
    service.inspect_backup(restored)


def test_expired_revoked_and_rotated_qualification_remains_valid_backup_history(populated, tmp_path):
    value = populated
    value.platform.provision_node_credential(OWNER, value.policy.node_id)
    value.store.revoke(value.registered.registration_id, actor_id="admin-b", reason="rotation", now=25)
    service = PlatformBackupService()
    backup = tmp_path / "retired-history"
    service.create_backup(value.workflows.db_path, value.artifacts, backup)
    service.inspect_backup(backup)
    with sqlite3.connect(backup / "platform.db") as connection:
        assert connection.execute(
            "SELECT lifecycle,retired_at FROM platform_fixed_test_sandbox_registrations"
        ).fetchone() == ("revoked", 25)
        assert connection.execute(
            "SELECT credential_fingerprint FROM platform_fixed_test_qualification_observations"
        ).fetchone() == (value.fingerprint,)


@pytest.mark.parametrize("mutation", ["issuer", "boot", "policy_digest", "sequence", "observed_at", "registered_at", "oversized"])
def test_populated_backup_rejects_qualification_lineage_corruption(populated, tmp_path, mutation):
    value = populated
    statements = {
        "issuer": ("UPDATE platform_fixed_test_qualification_observations SET issuer_id=?", "other-issuer"),
        "boot": ("UPDATE platform_fixed_test_qualification_observations SET node_boot_id=?", "other-boot"),
        "policy_digest": ("UPDATE platform_fixed_test_qualification_observations SET qualification_digest=?", "0" * 64),
        "sequence": ("UPDATE platform_fixed_test_qualification_observations SET observation_sequence=?", 2),
        "observed_at": ("UPDATE platform_fixed_test_qualification_observations SET observed_at=?", 9.0),
        "registered_at": ("UPDATE platform_fixed_test_sandbox_registrations SET created_at=?", 13.0),
        "oversized": ("UPDATE platform_fixed_test_qualification_observations SET qualification_snapshot=?", b"x" * 65537),
    }
    with value.workflows.transaction() as connection:
        connection.execute("PRAGMA ignore_check_constraints=ON")
        statement, argument = statements[mutation]
        connection.execute(statement, (argument,))
    expected = "database_integrity_failed" if mutation == "oversized" else "qualification"
    with pytest.raises(BackupError, match=expected):
        PlatformBackupService().create_backup(value.workflows.db_path, value.artifacts, tmp_path / "corrupt-history")


@pytest.mark.parametrize("mutation", ["missing", "digest", "size", "scope"])
def test_consistent_qualification_rows_cannot_bypass_original_artifact_ownership(populated, tmp_path, mutation):
    value = populated
    artifact = value.policy.qualification_evidence[0]
    if mutation == "missing":
        artifact = replace(artifact, artifact_id="missing-qualified-artifact")
    elif mutation == "digest":
        artifact = replace(artifact, sha256="0" * 64)
    elif mutation == "size":
        artifact = replace(artifact, size=artifact.size + 1)
    else:
        other_path = tmp_path / "another-owner-evidence.json"
        other_path.write_bytes(b'{"fixture":"different-owner"}')
        other = ArtifactStore(value.artifacts).put_file("other@example.test", WORKSPACE, other_path)
        artifact = ArtifactReference(other["artifact_id"], other["sha256"], other["size"])
    policy = replace(value.policy, qualification_evidence=(artifact,))
    # Corrupt both stored copies consistently, including their hashes. The
    # original manifest owner/hash/size must still be an independent check.
    with value.workflows.transaction() as connection:
        connection.execute(
            "UPDATE platform_fixed_test_sandbox_registrations SET "
            "qualification_policy_snapshot=?,qualification_policy_digest=?",
            (policy.canonical_bytes, policy.qualification_digest),
        )
        connection.execute(
            "UPDATE platform_fixed_test_qualification_observations SET "
            "qualification_snapshot=?,qualification_digest=?",
            (policy.canonical_bytes, policy.qualification_digest),
        )
        assert qualification_schema.validate_snapshot(connection)
    with pytest.raises(BackupError, match="workflow_artifact_(missing|conflict)"):
        PlatformBackupService().create_backup(value.workflows.db_path, value.artifacts, tmp_path / "wrong-evidence")


@pytest.mark.parametrize("mutation", [None, "missing", "digest", "size", "scope"])
def test_qualification_evidence_uses_original_artifact_manifest_validator(tmp_path, monkeypatch, mutation):
    """Exercise the backup adapter independently of the registration writer.

    The iterator is the injected seam; manifests, payloads, the whole-database
    backup and offline validator are real. Populated authority tests separately
    establish that the registration writer produces the correct references.
    """
    repository, artifacts, manifest = reader22(tmp_path)
    migrate(repository, artifacts, tmp_path / "pre-qualification")
    artifact = ArtifactReference(manifest["artifact_id"], manifest["sha256"], manifest["size"])
    owner = OWNER
    if mutation == "missing":
        artifact = replace(artifact, artifact_id="missing-qualification-evidence")
    elif mutation == "digest":
        artifact = replace(artifact, sha256="0" * 64)
    elif mutation == "size":
        artifact = replace(artifact, size=artifact.size + 1)
    elif mutation == "scope":
        owner = "another-owner"
    monkeypatch.setattr(qualification_schema, "iter_artifact_references",
                        lambda _connection: iter(((owner, WORKSPACE, artifact),)))
    service = PlatformBackupService()
    backup = tmp_path / "with-evidence"
    if mutation is not None:
        with pytest.raises(BackupError, match="workflow_artifact_(missing|conflict)"):
            service.create_backup(repository.db_path, artifacts, backup)
    else:
        result = service.create_backup(repository.db_path, artifacts, backup)
        assert result["workflow"]["minimum_reader_version"] == 23
        service.inspect_backup(backup)


@pytest.mark.parametrize("encrypted", [False, True])
def test_reader23_preserves_original_authenticated_command_and_frozen_restore(tmp_path, admitted_backup, encrypted):
    from test_workflow_fixed_test_backup_offline_validator import (
        _closure_row,
        _publish_admitted_reader22_receipt,
    )
    from hub.infrastructure.workflow_fixed_test_history_reader import read_fixed_test_history

    prepared = _publish_admitted_reader22_receipt(tmp_path, admitted_backup, issuer_envelope=True)
    value, _dispatched, public, service = admitted_backup
    before = _closure_row(value.workflows.db_path, prepared.command_id)
    assert value.workflows.migrate_workflow_fixed_test_qualification(
        enabled=True, artifact_root=value.artifacts.root,
        backup_root=tmp_path / "pre-qualified-command",
        fixed_test_command_public_key=public,
        fixed_test_source_command_public_key=value.workflows.artifact_input_public_key,
    )
    assert _closure_row(value.workflows.db_path, prepared.command_id) == before
    with value.workflows.transaction() as connection:
        context = prepared.dispatched.context
        revision = connection.execute(
            "SELECT revision FROM workflow_runs WHERE workflow_id=?", (context.workflow_id,),
        ).fetchone()[0]
        trace = []
        changes, factory = connection.total_changes, connection.row_factory
        connection.set_trace_callback(trace.append)
        history = read_fixed_test_history(connection, repository=value.workflows,
            owner_id=context.owner_id, workspace_id=context.workspace_id,
            workflow_id=context.workflow_id, expected_revision=revision)
        connection.set_trace_callback(None)
        assert history.execution_authorized is False
        assert history.release_authorized is False
        assert history.settlement_authorized is False
        assert history.generations[0].occupied is True
        assert connection.total_changes == changes and connection.in_transaction
        assert connection.row_factory is factory
        assert trace and all(sql.lstrip().upper().startswith(("SELECT", "PRAGMA")) for sql in trace)
    backup, restored = tmp_path / "qualified-command-backup", tmp_path / "qualified-command-restore"
    if encrypted:
        key = b"q" * 32
        service.create_encrypted_backup(value.workflows.db_path, value.artifacts.root, backup, key, "qualified")
        service.restore_encrypted_backup(backup, restored, key, expected_key_id="qualified")
    else:
        service.create_backup(value.workflows.db_path, value.artifacts.root, backup)
        service.restore_backup(backup, restored)
    with sqlite3.connect(restored / "platform.db") as connection:
        assert connection.execute(
            "SELECT minimum_reader_version,admission_mode FROM workflow_schema_meta"
        ).fetchone() == (23, "frozen")
        assert connection.execute(
            "SELECT status,result,lease_owner,lease_until FROM platform_commands WHERE command_id=?",
            (prepared.command_id,),
        ).fetchone() == ("unknown", '{"reason":"restored_backup_requires_reconciliation"}', None, None)
        assert connection.execute(
            "SELECT state,lease_owner,lease_until FROM platform_command_outbox WHERE command_id=?",
            (prepared.command_id,),
        ).fetchone() == ("quarantined", None, None)
        assert connection.execute(
            "SELECT settlement,charged_tokens,charged_requests FROM workflow_budget_reservations"
        ).fetchone() == ("unknown", None, None)
        assert connection.execute(
            "SELECT settlement,charged_tokens,charged_requests FROM workflow_dag_root_reservations"
        ).fetchone() == ("unknown", 0, 0)
        assert connection.execute("SELECT state FROM capability_reservations").fetchone() == ("held",)
        assert connection.execute("SELECT state FROM workflow_dag_writer_leases").fetchone() == ("held",)
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
    assert _closure_row(restored / "platform.db", prepared.command_id) == before
    service.inspect_backup(restored)
