"""Persisted contracts remain artifact roots before preparation and in history."""
from __future__ import annotations

import json

import pytest

from hub.domain.workflow_contract_types import (
    ArtifactReference,
    CodeRevisionReference,
    NamedReference,
)
from hub.domain.workflow_control import WorkflowControlRequest
from hub.domain.workflow_identity import canonical_json
from hub.infrastructure.browser_capture_gc import BrowserCaptureGcRepository
from hub.infrastructure.platform_backup import BackupError, PlatformBackupService
from hub.infrastructure.workflow_control_repository import WorkflowControlRepository
from hub.infrastructure.workflow_inputs import WorkflowArtifactInputAuthorizer
from tests.test_workflow_dag_preparation_integration import make_original_slice
from tests.test_workflow_repository import OWNER, WORKSPACE


def _unprepared_rebound(tmp_path, *, family, historical):
    fixture = make_original_slice(tmp_path / "fixture", family=family)
    fixture.workflows.dag_control_enabled = True
    workflow_id = fixture.fixture.claim.workflow_id

    def invalidate(generation):
        path = tmp_path / f"replacement-{generation}.bin"
        path.write_bytes(f"contract-only generation {generation + 1}".encode())
        manifest = fixture.artifacts.put_file(OWNER, WORKSPACE, path)
        artifact = ArtifactReference(manifest["artifact_id"], manifest["sha256"], manifest["size"])
        reference = (CodeRevisionReference("fixture-repository", "a" * 40, str(generation + 3) * 40,
                                          "c" * 40, artifact) if family == "direct_code" else artifact)
        request = WorkflowControlRequest(
            OWNER, workflow_id, "invalidate", fixture.workflows.get(OWNER, workflow_id).revision,
            f"contract-only-{generation}", "root", generation, "operator_revision",
            (NamedReference("source", reference),),
        )
        authorized = WorkflowArtifactInputAuthorizer(fixture.workflows, fixture.artifacts)._authorize(request)
        receipt = WorkflowControlRepository(fixture.workflows).control(
            request, authorized_inputs=authorized, now=fixture.clock() + generation,
        )
        assert receipt.generations == (("root", generation + 1),)
        return artifact

    artifact = invalidate(1)
    if historical:
        # A distinct replacement prevents the current pin from hiding a gap in
        # the historical contract reference scan.
        assert invalidate(2).artifact_id != artifact.artifact_id
    with fixture.workflows.transaction() as connection:
        row = connection.execute(
            "SELECT resolved_snapshot,is_current FROM workflow_steps "
            "WHERE workflow_id=? AND step_key='root' AND generation=2", (workflow_id,),
        ).fetchone()
        assert row["resolved_snapshot"] is None
        assert bool(row["is_current"]) is not historical
        connection.execute(
            "DELETE FROM workflow_artifact_refs WHERE workflow_id=? AND step_key='root' "
            "AND generation=2 AND output_key='input:source'", (workflow_id,),
        )
    return fixture, artifact


@pytest.mark.parametrize("family", ["direct_artifact", "direct_code"])
@pytest.mark.parametrize("historical", [False, True], ids=["current", "historical"])
def test_gc_retains_unprepared_contract_only_input(tmp_path, family, historical):
    fixture, artifact = _unprepared_rebound(tmp_path, family=family, historical=historical)
    gc = BrowserCaptureGcRepository(fixture.workflows.db_path, fixture.artifacts.root)
    connection = gc._connect()
    try:
        connection.execute("CREATE TEMP TABLE contract_ids(artifact_id TEXT PRIMARY KEY) WITHOUT ROWID")
        connection.execute("INSERT INTO temp.contract_ids VALUES(?)", (artifact.artifact_id,))
        referenced = gc._referenced(connection, gc._reference_surfaces(connection), "contract_ids")
    finally:
        connection.close()
    assert artifact.artifact_id in referenced


@pytest.mark.parametrize("family", ["direct_artifact", "direct_code"])
@pytest.mark.parametrize("historical", [False, True], ids=["current", "historical"])
def test_backup_rejects_missing_unprepared_contract_only_input(tmp_path, family, historical):
    fixture, artifact = _unprepared_rebound(tmp_path, family=family, historical=historical)
    (fixture.artifacts.root / artifact.artifact_id).rename(tmp_path / "moved-contract-artifact")
    target = tmp_path / "backup"
    with pytest.raises(BackupError) as error:
        PlatformBackupService().create_backup(fixture.workflows.db_path, fixture.artifacts.root, target)
    assert error.value.code == "workflow_artifact_missing"
    assert not target.exists()


@pytest.mark.parametrize("family", ["direct_artifact", "direct_code"])
@pytest.mark.parametrize("historical", [False, True], ids=["current", "historical"])
def test_backup_preserves_valid_unprepared_contract_only_input(tmp_path, family, historical):
    fixture, artifact = _unprepared_rebound(tmp_path, family=family, historical=historical)
    expected = (fixture.artifacts.root / artifact.artifact_id / "content").read_bytes()
    service = PlatformBackupService()
    service.create_backup(fixture.workflows.db_path, fixture.artifacts.root, tmp_path / "backup")
    service.inspect_backup(tmp_path / "backup")
    service.restore_backup(tmp_path / "backup", tmp_path / "restored")
    assert (tmp_path / "restored" / "artifacts" / artifact.artifact_id / "content").read_bytes() == expected


@pytest.mark.parametrize("family", ["direct_artifact", "direct_code"])
@pytest.mark.parametrize("conflict", ["scope", "sha256", "size"])
def test_backup_checks_contract_only_input_identity(tmp_path, family, conflict):
    fixture, artifact = _unprepared_rebound(tmp_path, family=family, historical=True)
    if conflict == "scope":
        path = fixture.artifacts.root / artifact.artifact_id / "manifest.json"
        manifest = json.loads(path.read_text(encoding="utf-8"))
        manifest["workspace_id"] = "another-workspace"
        path.write_text(json.dumps(manifest), encoding="utf-8")
    else:
        with fixture.workflows.transaction() as connection:
            row = connection.execute(
                "SELECT contract_snapshot FROM workflow_steps WHERE workflow_id=? "
                "AND step_key='root' AND generation=2", (fixture.fixture.claim.workflow_id,),
            ).fetchone()
            contract = json.loads(bytes(row[0]))
            reference = contract["input_refs"][0]
            if family == "direct_code":
                reference = reference["source_bundle"]
            reference[conflict] = "f" * 64 if conflict == "sha256" else artifact.size + 1
            connection.execute(
                "UPDATE workflow_steps SET contract_snapshot=? WHERE workflow_id=? "
                "AND step_key='root' AND generation=2",
                (canonical_json(contract), fixture.fixture.claim.workflow_id),
            )
    with pytest.raises(BackupError) as error:
        PlatformBackupService().create_backup(
            fixture.workflows.db_path, fixture.artifacts.root, tmp_path / "backup",
        )
    assert error.value.code == "workflow_artifact_conflict"


@pytest.mark.parametrize("family", ["direct_artifact", "direct_code"])
def test_backup_rejects_noncanonical_historical_contract(tmp_path, family):
    fixture, _artifact = _unprepared_rebound(tmp_path, family=family, historical=True)
    with fixture.workflows.transaction() as connection:
        row = connection.execute(
            "SELECT contract_snapshot FROM workflow_steps WHERE workflow_id=? "
            "AND step_key='root' AND generation=2", (fixture.fixture.claim.workflow_id,),
        ).fetchone()
        noncanonical = json.dumps(json.loads(bytes(row[0])), indent=2).encode("utf-8")
        connection.execute(
            "UPDATE workflow_steps SET contract_snapshot=? WHERE workflow_id=? "
            "AND step_key='root' AND generation=2", (noncanonical, fixture.fixture.claim.workflow_id),
        )
    with pytest.raises(BackupError) as error:
        PlatformBackupService().create_backup(
            fixture.workflows.db_path, fixture.artifacts.root, tmp_path / "backup",
        )
    assert error.value.code == "workflow_dag_step_closure"
