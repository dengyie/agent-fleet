"""Back up original retained closure artifacts without treating them as transfers.

The shared authenticated fixture runs the original provider and HTTP writer.
Its controlled Linux ports remain L2 evidence, not live confinement authority.
"""
from __future__ import annotations

import json
import sqlite3
from copy import deepcopy

import pytest

from hub.infrastructure.platform_backup import BackupError, PlatformBackupService
from test_workflow_fixed_test_authenticated_node import authenticated as authenticated
from test_workflow_fixed_test_execution_witness_http import _capture, _post


def _service(setup):
    return PlatformBackupService(
        fixed_test_command_public_key=setup.public_key,
        fixed_test_source_command_public_key=setup.value.workflows.artifact_input_public_key,
    )


def _accepted_closure(setup, monkeypatch):
    original = _capture(setup, monkeypatch)
    body = deepcopy(original.body)
    body.pop("execution_witness", None)
    response = _post(original, body)
    assert response.status_code == 200, response.get_json()
    lineage = setup.value.runtime.journal.fixed_test_closure_lineage(setup.dispatch.command_id)
    path = setup.value.artifacts.root / lineage.artifact_id
    manifest = json.loads((path / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["schema_version"] == 2
    assert manifest["provenance_ref"]["type"] == "dag-fixed-test-physical-closure"
    with setup.value.workflows.transaction(write=False) as connection:
        assert connection.execute("SELECT count(*) FROM artifact_transfers").fetchone()[0] == 0
        assert connection.execute(
            "SELECT count(*) FROM platform_fixed_test_closure_publications WHERE command_id=?",
            (setup.dispatch.command_id,),
        ).fetchone()[0] == 1
    return path, manifest


@pytest.mark.parametrize("encrypted", [False, True])
def test_original_published_closure_backup_restores_exact_artifact(
        authenticated, tmp_path, monkeypatch, encrypted):
    setup = authenticated
    path, manifest = _accepted_closure(setup, monkeypatch)
    service = _service(setup)
    backup, restored = tmp_path / "closure-backup", tmp_path / "closure-restore"
    if encrypted:
        result = service.create_encrypted_backup(
            setup.value.workflows.db_path, setup.value.artifacts.root,
            backup, b"b" * 32, "closure-key",
        )
        assert result["source"]["workflow"]["minimum_reader_version"] == 23
        service.restore_encrypted_backup(backup, restored, b"b" * 32, expected_key_id="closure-key")
    else:
        result = service.create_backup(setup.value.workflows.db_path, setup.value.artifacts.root, backup)
        assert result["workflow"]["minimum_reader_version"] == 23
        service.restore_backup(backup, restored)
    restored_path = restored / "artifacts" / manifest["artifact_id"]
    assert (restored_path / "manifest.json").read_bytes() == (path / "manifest.json").read_bytes()
    assert (restored_path / "content").read_bytes() == (path / "content").read_bytes()
    assert service.inspect_backup(restored)["workflow"]["minimum_reader_version"] == 23
    with sqlite3.connect(restored / "platform.db") as connection:
        assert connection.execute("SELECT count(*) FROM artifact_transfers").fetchone() == (0,)
        assert connection.execute(
            "SELECT status,result FROM platform_commands WHERE command_id=?",
            (setup.dispatch.command_id,),
        ).fetchone() == ("unknown", '{"reason":"restored_backup_requires_reconciliation"}')


@pytest.mark.parametrize("field", [
    "provenance-owner", "provenance-digest", "provenance-type", "name", "content_type",
])
def test_published_closure_backup_rejects_manifest_binding_drift(
        authenticated, tmp_path, monkeypatch, field):
    setup = authenticated
    path, manifest = _accepted_closure(setup, monkeypatch)
    if field == "provenance-owner":
        manifest["provenance_ref"]["owner_id"] = "different-owner"
    elif field == "provenance-digest":
        manifest["provenance_ref"]["closure_digest"] = "0" * 64
    elif field == "provenance-type":
        manifest["provenance_ref"]["type"] = "artifact-transfer"
    elif field == "name":
        manifest["name"] = "unrelated.json"
    else:
        manifest["content_type"] = "application/octet-stream"
    (path / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    destination = tmp_path / "invalid-closure-backup"
    with pytest.raises(BackupError, match="^workflow_fixed_test_closure_artifact_invalid$"):
        _service(setup).create_backup(setup.value.workflows.db_path, setup.value.artifacts.root, destination)
    assert not destination.exists()


def test_pending_original_closure_artifact_cannot_bypass_reference_closure(
        authenticated, tmp_path, monkeypatch):
    setup = authenticated
    _capture(setup, monkeypatch)
    lineage = setup.value.runtime.journal.fixed_test_closure_lineage(setup.dispatch.command_id)
    assert (setup.value.artifacts.root / lineage.artifact_id / "content").is_file()
    with setup.value.workflows.transaction(write=False) as connection:
        assert connection.execute("SELECT count(*) FROM platform_fixed_test_closure_publications").fetchone()[0] == 0
    destination = tmp_path / "orphan-closure-backup"
    with pytest.raises(BackupError, match="^artifact_transfer_reference_invalid$"):
        _service(setup).create_backup(setup.value.workflows.db_path, setup.value.artifacts.root, destination)
    assert not destination.exists()
