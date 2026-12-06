"""Stopped history survives backup without gaining current execution authority."""
import json
import sqlite3

import pytest

from hub.domain.workflow_errors import WorkflowPersistenceError
from hub.infrastructure.platform_backup import BackupError, PlatformBackupService
from hub.infrastructure import workflow_fixed_test_execution_witness_schema as witness_schema
from tests.test_workflow_fixed_test_stopped_control import stopped_control as stopped_control
from tests.test_workflow_fixed_test_coordinator_authenticated import coordinated as coordinated


@pytest.mark.parametrize("field", ["provenance", "name", "content_type", "schema_version"])
def test_stopped_preparation_rejects_closure_manifest_drift(stopped_control, field):
    value = stopped_control
    lineage = value.setup.value.runtime.journal.fixed_test_closure_lineage(value.setup.dispatch.command_id)
    path = value.setup.value.artifacts.root / lineage.artifact_id / "manifest.json"
    manifest = json.loads(path.read_bytes())
    if field == "provenance":
        manifest["provenance_ref"]["closure_digest"] = "0" * 64
    elif field == "schema_version":
        manifest[field] = 1
    else:
        manifest[field] = "unrelated"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(WorkflowPersistenceError):
        with value.settlement.prepare_stopped(**value.scope):
            pytest.fail("changed closure manifest retained settlement authority")


@pytest.mark.parametrize("encrypted", [False, True])
def test_stopped_receipt_survives_rotation_retirement_and_quarantined_restore(stopped_control, tmp_path, encrypted):
    value = stopped_control
    setup, repository = value.setup, value.repository
    setup.app.extensions["fleet"]["platform_repository"].provision_node_credential(
        value.context.owner_id, value.context.node_id, secret="r" * 40)
    with repository.transaction() as connection:
        connection.execute("UPDATE platform_fixed_test_sandbox_registrations SET lifecycle='revoked',"
            "retired_at=?,retired_actor_id='admin',retirement_reason='historical verification' "
            "WHERE registration_id=?", (setup.value.clock() + 1, setup.registered.registration_id))
        assert witness_schema.validate_snapshot(connection)
    service = PlatformBackupService(fixed_test_command_public_key=setup.public_key,
        fixed_test_source_command_public_key=repository.artifact_input_public_key)
    backup, restored = tmp_path / "stopped-backup", tmp_path / "stopped-restore"
    if encrypted:
        service.create_encrypted_backup(repository.db_path, setup.value.artifacts.root, backup, b"w" * 32, "stopped")
        service.restore_encrypted_backup(backup, restored, b"w" * 32, expected_key_id="stopped")
    else:
        service.create_backup(repository.db_path, setup.value.artifacts.root, backup)
        service.restore_backup(backup, restored)
    with sqlite3.connect(restored / "platform.db") as connection:
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("BEGIN")
        assert witness_schema.validate_snapshot(connection)
        assert connection.execute("SELECT admission_mode FROM workflow_schema_meta").fetchone() == ("frozen",)
        assert connection.execute("SELECT status,result FROM platform_commands WHERE command_id=?",
            (setup.dispatch.command_id,)).fetchone() == (
                "unknown", '{"reason":"restored_backup_requires_reconciliation"}')
        assert connection.execute("SELECT count(*) FROM workflow_artifact_refs WHERE output_key LIKE 'output:%'").fetchone() == (0,)
    assert setup.retained.events.count("execute") == 1


def test_stopped_release_history_survives_rotation_and_retirement(stopped_control):
    value = stopped_control
    setup = value.setup
    setup.value.tick()
    assert setup.value.facts().root_budget.settlement == "settled"
    setup.app.extensions["fleet"]["platform_repository"].provision_node_credential(
        value.context.owner_id, value.context.node_id, secret="r" * 40)
    with value.repository.transaction() as connection:
        connection.execute("UPDATE platform_fixed_test_sandbox_registrations SET lifecycle='revoked',"
            "retired_at=?,retired_actor_id='admin',retirement_reason='historical verification' "
            "WHERE registration_id=?", (setup.value.clock() + 1, setup.registered.registration_id))
        assert witness_schema.validate_snapshot(connection)
        value.settlement.verify_released_in_writer(connection, owner_id=value.context.owner_id,
            workflow_id=value.context.workflow_id, step_key=value.context.step_key, generation=value.context.generation)


def test_settled_stopped_backup_keeps_existing_offline_consumer_gate(stopped_control, tmp_path):
    value = stopped_control
    value.setup.value.tick()
    assert value.setup.value.facts().root_budget.settlement == "settled"
    service = PlatformBackupService(fixed_test_command_public_key=value.setup.public_key,
        fixed_test_source_command_public_key=value.repository.artifact_input_public_key)
    destination = tmp_path / "unsupported-settled-snapshot"
    with pytest.raises(BackupError, match="^workflow_fixed_test_terminal_authority_unavailable$"):
        service.create_backup(value.repository.db_path, value.setup.value.artifacts.root, destination)
    assert not destination.exists()
