"""Reader-21 parent compatibility and explicit migration characterization."""
from __future__ import annotations

import base64
import hashlib
import json
import sqlite3
from dataclasses import replace

import pytest
from test_workflow_fixed_test_schema import _context, _install
from test_workflow_repository import prepare_database

from hub.infrastructure.platform_backup import BackupError
from hub.infrastructure.workflow_fixed_test_schema import (
    inspect_closure_catalog_schema,
    inspect_optional_schema,
)
from hub.infrastructure.workflow_schema import inspect_schema


def _reader20(tmp_path):
    # Reuse the complete predecessor chain so this test exercises the real
    # reader-20 backup contract rather than a marker-only fixture.
    from test_workflow_dag_preparation_migration import installed
    return installed(tmp_path)


def _readonly(repository):
    connection = __import__("sqlite3").connect(
        repository.db_path.as_uri() + "?mode=ro", uri=True, isolation_level=None
    )
    connection.execute("PRAGMA foreign_keys=ON")
    connection.execute("BEGIN")
    connection.execute("PRAGMA query_only=ON")
    return connection


def test_complete_leaf_does_not_yet_prove_parent_reader21_acceptance(tmp_path) -> None:
    repository = prepare_database(tmp_path / "platform.db")
    context = _context(repository)
    with repository.transaction() as connection:
        _install(connection, context)
        connection.execute(
            "UPDATE workflow_schema_meta SET minimum_reader_version=21 WHERE singleton=1"
        )

    connection = sqlite3.connect(
        repository.db_path.as_uri() + "?mode=ro", uri=True, isolation_level=None
    )
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys=ON")
    connection.execute("BEGIN")
    connection.execute("PRAGMA query_only=ON")
    try:
        assert inspect_optional_schema(connection, repository=repository) is True
        with pytest.raises(Exception, match="unsupported_workflow_schema|incomplete_dag_schema"):
            inspect_schema(connection)
    finally:
        connection.close()


def test_reader21_migration_is_explicit_backed_up_and_idempotent(tmp_path) -> None:
    repository, artifacts, _artifact = _reader20(tmp_path)
    before = tmp_path / "pre-reader21"
    assert repository.migrate_workflow_fixed_test(
        enabled=False, artifact_root=artifacts, backup_root=before
    ) is False
    assert not before.exists()
    assert repository.migrate_workflow_fixed_test(
        enabled=True, artifact_root=artifacts, backup_root=before
    ) is True
    with repository.transaction(write=False) as connection:
        assert inspect_schema(connection)["minimum_reader_version"] == 21
    connection = _readonly(repository)
    try:
        assert inspect_optional_schema(connection, repository=repository) is True
    finally:
        connection.close()
    # The prebackup remains a reader-20 pair and a repeat is a no-op.
    with __import__("sqlite3").connect(before / "platform.db") as backup:
        assert backup.execute(
            "SELECT minimum_reader_version FROM workflow_schema_meta WHERE singleton=1"
        ).fetchone()[0] == 20
    assert repository.migrate_workflow_fixed_test(
        enabled=True, artifact_root=artifacts, backup_root=before
    ) is False


def test_reader21_migration_prebackup_failure_rolls_back_catalog(tmp_path, monkeypatch) -> None:
    repository, artifacts, _artifact = _reader20(tmp_path)
    from hub.infrastructure.platform_backup import PlatformBackupService

    def fail(*_args, **_kwargs):
        raise BackupError("injected")

    monkeypatch.setattr(PlatformBackupService, "_create_backup_under_barrier", fail)
    with pytest.raises(Exception, match="workflow_fixed_test_backup_failed"):
        repository.migrate_workflow_fixed_test(
            enabled=True, artifact_root=artifacts, backup_root=tmp_path / "failed"
        )
    with repository.transaction(write=False) as connection:
        assert inspect_schema(connection)["minimum_reader_version"] == 20
    connection = _readonly(repository)
    try:
        assert inspect_optional_schema(connection, repository=repository) is False
    finally:
        connection.close()


def test_reader22_closure_migration_is_additive_backed_up_and_fenced(tmp_path, admitted_backup, monkeypatch) -> None:
    value, _dispatched, public, _service = admitted_backup
    before = tmp_path / "pre-reader22"
    assert value.workflows.migrate_workflow_fixed_test_closure(
        enabled=True,
        artifact_root=value.artifacts.root,
        backup_root=before,
        fixed_test_command_public_key=public,
        fixed_test_source_command_public_key=value.workflows.artifact_input_public_key,
    ) is True

    with sqlite3.connect(before / "platform.db") as backup:
        assert backup.execute(
            "SELECT minimum_reader_version FROM workflow_schema_meta WHERE singleton=1"
        ).fetchone()[0] == 21
        assert backup.execute(
            "SELECT name FROM sqlite_master WHERE name='platform_fixed_test_closure_publications'"
        ).fetchone() is None

    with value.workflows.transaction(write=False) as connection:
        assert inspect_schema(connection)["minimum_reader_version"] == 22
        assert tuple(connection.execute(
            "SELECT singleton,schema_version,minimum_reader_version "
            "FROM workflow_fixed_test_closure_schema_meta"
        ).fetchone()) == (1, 1, 22)
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
    connection = _readonly(value.workflows)
    try:
        assert inspect_closure_catalog_schema(connection) is True
        # An actual reader-21 aggregate implementation rejects marker 22
        # before interpreting the successor authority table.
        from hub.infrastructure import workflow_schema
        with monkeypatch.context() as patch:
            patch.setattr(workflow_schema, "READER_VERSION", 21)
            with pytest.raises(Exception, match="unsupported_workflow_schema"):
                inspect_schema(connection)
    finally:
        connection.close()

    assert value.workflows.migrate_workflow_fixed_test_closure(
        enabled=True,
        artifact_root=value.artifacts.root,
        backup_root=before,
        fixed_test_command_public_key=public,
        fixed_test_source_command_public_key=value.workflows.artifact_input_public_key,
    ) is False


def test_reader22_closure_migration_backup_failure_leaves_reader21_untouched(
        tmp_path, admitted_backup, monkeypatch) -> None:
    from hub.infrastructure.platform_backup import PlatformBackupService

    value, _dispatched, public, _service = admitted_backup

    def fail(*_args, **_kwargs):
        raise BackupError("injected")

    monkeypatch.setattr(PlatformBackupService, "_create_backup_under_barrier", fail)
    with pytest.raises(Exception, match="workflow_fixed_test_backup_failed"):
        value.workflows.migrate_workflow_fixed_test_closure(
            enabled=True,
            artifact_root=value.artifacts.root,
            backup_root=tmp_path / "reader22-failed",
            fixed_test_command_public_key=public,
            fixed_test_source_command_public_key=value.workflows.artifact_input_public_key,
        )
    with value.workflows.transaction(write=False) as connection:
        assert inspect_schema(connection)["minimum_reader_version"] == 21
        assert connection.execute(
            "SELECT name FROM sqlite_master WHERE name='platform_fixed_test_closure_publications'"
        ).fetchone() is None
        assert connection.execute(
            "SELECT name FROM sqlite_master WHERE name='workflow_fixed_test_closure_schema_meta'"
        ).fetchone() is None


def test_reader22_closure_migration_ddl_failure_rolls_back_all_schema_changes(
        tmp_path, admitted_backup, monkeypatch) -> None:
    from hub.infrastructure import workflow_fixed_test_schema

    value, _dispatched, public, _service = admitted_backup
    original = workflow_fixed_test_schema._execute

    def fail_closure_table(connection, sql, parameters=()):
        if "CREATE TABLE platform_fixed_test_closure_publications" in sql:
            raise sqlite3.OperationalError("injected closure DDL failure")
        return original(connection, sql, parameters)

    monkeypatch.setattr(workflow_fixed_test_schema, "_execute", fail_closure_table)
    with pytest.raises(Exception, match="workflow_fixed_test_migration_failed"):
        value.workflows.migrate_workflow_fixed_test_closure(
            enabled=True,
            artifact_root=value.artifacts.root,
            backup_root=tmp_path / "reader22-ddl-failed",
            fixed_test_command_public_key=public,
            fixed_test_source_command_public_key=value.workflows.artifact_input_public_key,
        )
    with value.workflows.transaction(write=False) as connection:
        assert inspect_schema(connection)["minimum_reader_version"] == 21
        for table in ("workflow_fixed_test_closure_schema_meta", "platform_fixed_test_closure_publications"):
            assert connection.execute(
                "SELECT name FROM sqlite_master WHERE name=?", (table,)
            ).fetchone() is None


def test_reader22_closure_migration_requires_complete_reader21_predecessor(tmp_path) -> None:
    repository, artifacts, _artifact = _reader20(tmp_path)
    with pytest.raises(Exception, match="workflow_fixed_test_predecessor_required"):
        repository.migrate_workflow_fixed_test_closure(
            enabled=True,
            artifact_root=artifacts,
            backup_root=tmp_path / "wrong-predecessor",
        )


@pytest.fixture
def admitted_backup(tmp_path):
    from test_workflow_fixed_test_dispatch_writer import _dispatch, _fixture

    from hub.infrastructure.platform_backup import PlatformBackupService

    setup, writer, _private, public = _fixture(tmp_path)
    value = setup[0]
    try:
        with value.workflows.transaction() as connection:
            dispatched = _dispatch(setup, writer, connection)
        service = PlatformBackupService(fixed_test_command_public_key=public,
            fixed_test_source_command_public_key=value.workflows.artifact_input_public_key)
        yield value, dispatched, public, service
    finally:
        value.runtime.close_all()


def _digest_tree(root):
    return {str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in root.rglob("*") if path.is_file()}


def _database_rows(path):
    with sqlite3.connect(path) as connection:
        return tuple(connection.iterdump())


def _create_backup(fixture, target):
    value, _dispatched, _public, service = fixture
    return service.create_backup(value.workflows.db_path, value.artifacts.root, target)


def _rewrite_database_digest(root):
    envelope_path = root / "backup.json"
    envelope = json.loads(envelope_path.read_text(encoding="utf-8"))
    raw = (root / "platform.db").read_bytes()
    envelope["database"].update(size=len(raw), sha256=hashlib.sha256(raw).hexdigest())
    envelope_path.write_text(json.dumps(envelope, sort_keys=True, separators=(",", ":")), encoding="utf-8")


@pytest.mark.parametrize("encrypted", [False, True])
@pytest.mark.parametrize("delivery", ["pending", "leased", "sent"])
def test_admitted_fixed_test_backup_restores_in_frozen_quarantine(tmp_path, admitted_backup, encrypted, delivery):
    from hub.infrastructure.command_repository import CommandRepository

    value, dispatched, _public, service = admitted_backup
    command_id = dispatched.binding.execution_id
    with value.workflows.transaction() as connection:
        connection.execute("UPDATE platform_command_outbox SET state=?,lease_owner=?,lease_until=? WHERE command_id=?",
            (delivery, "old-dispatcher" if delivery == "leased" else None,
             value.clock() + 60 if delivery == "leased" else None, command_id))
        if delivery != "pending":
            connection.execute("UPDATE platform_commands SET status='leased',lease_owner='old-node',lease_until=? WHERE command_id=?",
                (value.clock() + 60, command_id))
    source_rows = _database_rows(value.workflows.db_path)
    source_artifacts = _digest_tree(value.artifacts.root)
    backup, restore = tmp_path / "backup", tmp_path / "restore"
    key = b"b" * 32
    if encrypted:
        result = service.create_encrypted_backup(value.workflows.db_path, value.artifacts.root, backup, key, "backup-key")
        assert result["source"]["workflow"]["minimum_reader_version"] == 21
        before = _digest_tree(backup)
        service.restore_encrypted_backup(backup, restore, key, expected_key_id="backup-key")
    else:
        result = _create_backup(admitted_backup, backup)
        assert result["workflow"]["minimum_reader_version"] == 21
        before = _digest_tree(backup)
        service.restore_backup(backup, restore)
    assert _digest_tree(backup) == before
    assert _database_rows(value.workflows.db_path) == source_rows
    assert _digest_tree(value.artifacts.root) == source_artifacts
    with sqlite3.connect(restore / "platform.db") as connection:
        assert connection.execute("SELECT admission_mode FROM workflow_schema_meta WHERE singleton=1").fetchone()[0] == "frozen"
        assert connection.execute("SELECT count(*) FROM workflow_fixed_test_contexts").fetchone()[0] == 1
        assert connection.execute("SELECT count(*) FROM platform_commands WHERE action='tool.workflow.test'").fetchone()[0] == 1
        assert connection.execute("SELECT count(*) FROM platform_command_outbox").fetchone()[0] == 2
        assert connection.execute("SELECT status,result,lease_owner,lease_until FROM platform_commands WHERE command_id=?", (command_id,)).fetchone() == (
            "unknown", '{"reason":"restored_backup_requires_reconciliation"}', None, None)
        assert connection.execute("SELECT state,lease_owner,lease_until FROM platform_command_outbox WHERE command_id=?", (command_id,)).fetchone() == (
            "quarantined", None, None)
        assert connection.execute("SELECT settlement,charged_tokens,charged_requests FROM workflow_budget_reservations").fetchone() == ("unknown", None, None)
        assert connection.execute("SELECT settlement,charged_tokens,charged_requests FROM workflow_dag_root_reservations").fetchone() == ("unknown", 0, 0)
        assert connection.execute("SELECT state FROM capability_reservations").fetchone()[0] == "held"
        assert connection.execute("SELECT state FROM workflow_dag_writer_leases").fetchone()[0] == "held"
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
    service.inspect_backup(restore)
    commands = CommandRepository(restore / "platform.db", clock=value.clock)
    assert commands.claim_for_node(dispatched.context.node_id, "restored-node", owner_id=dispatched.context.owner_id) == []
    assert all(item["command_id"] != command_id for item in commands.claim_outbox("restored-dispatcher"))
    assert _digest_tree(backup) == before


@pytest.mark.parametrize("trust", ["missing-both", "missing-fixed", "missing-source", "wrong-fixed", "wrong-source"])
def test_admitted_backup_requires_both_external_trusted_signing_keys(tmp_path, admitted_backup, trust):
    from fleet_core.control import generate_ed25519_keypair
    from hub.infrastructure.platform_backup import PlatformBackupService

    value, _dispatched, public, _service = admitted_backup
    backup = tmp_path / "backup"
    _create_backup(admitted_backup, backup)
    options = {"fixed_test_command_public_key": public,
        "fixed_test_source_command_public_key": value.workflows.artifact_input_public_key}
    if trust == "missing-both":
        options = {}
    elif trust.startswith("missing"):
        options.pop("fixed_test_command_public_key" if trust == "missing-fixed" else "fixed_test_source_command_public_key")
    else:
        _private, wrong = generate_ed25519_keypair()
        options["fixed_test_command_public_key" if trust == "wrong-fixed" else "fixed_test_source_command_public_key"] = wrong
    service = PlatformBackupService(**options)
    expected = "authority_unavailable" if trust.startswith("missing") else "signature_invalid"
    with pytest.raises(BackupError, match=expected):
        service.inspect_backup(backup)
    with pytest.raises(BackupError, match=expected):
        service.restore_backup(backup, tmp_path / "refused-restore")
    assert not (tmp_path / "refused-restore").exists()


@pytest.mark.parametrize("action", ["tool.workflow.test", "artifact.receive"])
def test_rehashed_backup_rejects_valid_shape_corrupted_signature(tmp_path, admitted_backup, action):
    _value, _dispatched, _public, service = admitted_backup
    backup = tmp_path / "backup"
    _create_backup(admitted_backup, backup)
    with sqlite3.connect(backup / "platform.db") as connection:
        signature, = connection.execute("SELECT signature FROM platform_commands WHERE action=?", (action,)).fetchone()
        raw = bytearray(base64.b64decode(signature, validate=True))
        raw[0] ^= 1
        connection.execute("UPDATE platform_commands SET signature=? WHERE action=?", (base64.b64encode(raw).decode("ascii"), action))
    _rewrite_database_digest(backup)
    with pytest.raises(BackupError, match="signature_invalid"):
        service.inspect_backup(backup)


@pytest.mark.parametrize("mutation", ["owner", "hash", "size"])
def test_rehashed_source_artifact_cannot_drift_from_admitted_subject(tmp_path, admitted_backup, mutation):
    _value, dispatched, _public, service = admitted_backup
    backup = tmp_path / "backup"
    _create_backup(admitted_backup, backup)
    source = dispatched.context.source_input.reference.source_bundle
    directory = backup / "artifacts" / source.artifact_id
    manifest_path = directory / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if mutation == "owner":
        manifest["owner_id"] = "other@example.test"
    else:
        content_path = directory / "content"
        raw = content_path.read_bytes()
        raw = bytes([raw[0] ^ 1]) + raw[1:] if mutation == "hash" else raw + b"drift"
        content_path.write_bytes(raw)
        manifest.update(sha256=hashlib.sha256(raw).hexdigest(), size=len(raw))
    raw_manifest = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("utf-8")
    manifest_path.write_bytes(raw_manifest)
    envelope_path = backup / "backup.json"
    envelope = json.loads(envelope_path.read_text(encoding="utf-8"))
    artifact, = [item for item in envelope["artifacts"] if item["artifact_id"] == source.artifact_id]
    artifact.update(size=manifest["size"], sha256=manifest["sha256"], manifest_sha256=hashlib.sha256(raw_manifest).hexdigest())
    envelope_path.write_text(json.dumps(envelope, sort_keys=True, separators=(",", ":")), encoding="utf-8")
    with pytest.raises(BackupError, match="workflow_artifact_conflict"):
        service.inspect_backup(backup)


@pytest.mark.parametrize("status", ["succeeded", "failed", "expired", "unknown"])
def test_terminal_status_never_becomes_backup_authority(tmp_path, admitted_backup, status):
    _value, dispatched, _public, service = admitted_backup
    backup = tmp_path / "backup"
    _create_backup(admitted_backup, backup)
    with sqlite3.connect(backup / "platform.db") as connection:
        connection.execute("UPDATE platform_commands SET status=?,result='{}' WHERE command_id=?", (status, dispatched.binding.execution_id))
        connection.execute("UPDATE workflow_budget_reservations SET settlement='unknown'")
        connection.execute("UPDATE workflow_dag_root_reservations SET settlement='unknown'")
    _rewrite_database_digest(backup)
    with pytest.raises(BackupError, match="terminal_authority_unavailable"):
        service.inspect_backup(backup)


@pytest.mark.parametrize("missing", ["frozen", "outbox", "child-unknown", "root-unknown", "lease-clear"])
def test_restore_marker_alone_does_not_authorize_unknown_snapshot(tmp_path, admitted_backup, missing):
    _value, dispatched, _public, service = admitted_backup
    backup = tmp_path / "backup"
    _create_backup(admitted_backup, backup)
    with sqlite3.connect(backup / "platform.db") as connection:
        connection.execute("UPDATE platform_commands SET status='unknown',result=? WHERE command_id=?",
            ('{"reason":"restored_backup_requires_reconciliation"}', dispatched.binding.execution_id))
        if missing != "frozen":
            connection.execute("UPDATE workflow_schema_meta SET admission_mode='frozen'")
        if missing != "outbox":
            connection.execute("UPDATE platform_command_outbox SET state='quarantined' WHERE command_id=?", (dispatched.binding.execution_id,))
        if missing != "child-unknown":
            connection.execute("UPDATE workflow_budget_reservations SET settlement='unknown'")
        if missing != "root-unknown":
            connection.execute("UPDATE workflow_dag_root_reservations SET settlement='unknown'")
        if missing == "lease-clear":
            connection.execute("UPDATE platform_commands SET lease_owner='old-node',lease_until=200 WHERE command_id=?", (dispatched.binding.execution_id,))
    _rewrite_database_digest(backup)
    with pytest.raises(BackupError, match="terminal_authority_unavailable"):
        service.inspect_backup(backup)


@pytest.mark.parametrize("mutation", ["generation", "output", "evidence", "released-capability", "released-lease", "settled-child", "settled-root"])
def test_first_writer_slice_rejects_unsupported_retained_history(tmp_path, admitted_backup, mutation):
    from test_workflow_fixed_test_history_reader import _clone, _history

    value, dispatched, _public, service = admitted_backup
    with value.workflows.transaction() as connection:
        if mutation == "generation":
            _history(connection, dispatched.context)
        elif mutation == "output":
            _clone(connection, "workflow_artifact_refs", changes={"output_key": "output:test_report"})
        elif mutation == "evidence":
            source = dispatched.context.source_input.reference.source_bundle
            connection.execute("INSERT INTO workflow_evidence VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (dispatched.context.owner_id, dispatched.context.workspace_id, dispatched.context.workflow_id,
                 dispatched.context.step_key, 1, "report", "test-report", "a" * 64, "node", "passed",
                 source.artifact_id, source.sha256, source.size, "b" * 64, 1, value.clock()))
        elif mutation == "released-capability":
            connection.execute("UPDATE capability_reservations SET state='released',release_evidence_digest=?", ("a" * 64,))
        elif mutation == "released-lease":
            connection.execute("UPDATE workflow_dag_writer_leases SET state='released'")
        else:
            table = "workflow_budget_reservations" if mutation == "settled-child" else "workflow_dag_root_reservations"
            connection.execute(f"UPDATE {table} SET settlement='settled'")
    with pytest.raises(BackupError, match="workflow_fixed_test_"):
        service.create_backup(value.workflows.db_path, value.artifacts.root, tmp_path / "backup")
    assert not (tmp_path / "backup").exists()


def test_shape_gate_rejects_siblings_and_prior_publication_before_skip(tmp_path, admitted_backup):
    from fleet_core.workflow.dag_resolver import DagProducerPin
    from hub.infrastructure.platform_backup import _validate_admitted_fixed_test_shape
    from hub.infrastructure.workflow_fixed_test_history_reader import (
        read_fixed_test_history,
    )

    value, dispatched, _public, _service = admitted_backup
    context = dispatched.context
    with value.workflows.transaction(write=False) as connection:
        history = read_fixed_test_history(connection, repository=value.workflows,
            owner_id=context.owner_id, workspace_id=context.workspace_id,
            workflow_id=context.workflow_id, expected_revision=dispatched.workflow_revision)
        fact, = history.generations
        sibling = replace(history, generations=(fact, fact))
        source = context.source_input.reference.source_bundle
        pinned = replace(context, producer_pins=(DagProducerPin("prior", "producer", 1, "code", source),))
        prior = replace(history, generations=(replace(fact, context=replace(fact.context, context=pinned)),))
        for unsupported in (sibling, prior):
            with pytest.raises(BackupError, match="history_unsupported"):
                _validate_admitted_fixed_test_shape(connection, unsupported, check=lambda *_args: None,
                    source_command_public_key=value.workflows.artifact_input_public_key)


@pytest.mark.parametrize("mutation", ["idempotency", "fixed-outbox-payload", "fixed-outbox-extra", "fixed-outbox-state", "source-outbox", "source-owner", "source-result", "extra-command"])
def test_rehashed_command_routing_and_source_associations_fail_closed(tmp_path, admitted_backup, mutation):
    _value, dispatched, _public, service = admitted_backup
    backup = tmp_path / "backup"
    _create_backup(admitted_backup, backup)
    command_id = dispatched.binding.execution_id
    with sqlite3.connect(backup / "platform.db") as connection:
        if mutation == "idempotency":
            connection.execute("UPDATE platform_commands SET idempotency_key=? WHERE command_id=?", ("0" * 64, command_id))
        elif mutation == "fixed-outbox-payload":
            connection.execute("UPDATE platform_command_outbox SET payload='{}' WHERE command_id=?", (command_id,))
        elif mutation == "fixed-outbox-extra":
            connection.execute("INSERT INTO platform_command_outbox(command_id,event_type,payload,created_at,updated_at) VALUES(?,'other','{}',100,100)", (command_id,))
        elif mutation == "fixed-outbox-state":
            connection.execute("UPDATE platform_command_outbox SET state='unexpected' WHERE command_id=?", (command_id,))
        elif mutation == "source-outbox":
            connection.execute("UPDATE platform_command_outbox SET payload='{}' WHERE command_id LIKE 'receive-%'")
        elif mutation == "source-owner":
            connection.execute("UPDATE platform_commands SET owner_id='other@example.test' WHERE action='artifact.receive'")
        elif mutation == "source-result":
            connection.execute("UPDATE platform_commands SET result='{}' WHERE action='artifact.receive'")
        else:
            cursor = connection.execute("SELECT * FROM platform_commands WHERE command_id=?", (command_id,))
            row = dict(zip((column[0] for column in cursor.description), cursor.fetchone()))
            row.update(command_id="orphan-workflow-command", idempotency_key="orphan-workflow-command")
            connection.execute('INSERT INTO platform_commands (' + ','.join('"' + name + '"' for name in row) + ') VALUES (' + ','.join('?' for _ in row) + ')', tuple(row.values()))
    _rewrite_database_digest(backup)
    with pytest.raises(BackupError, match="workflow_(fixed_test|preparation)_"):
        service.inspect_backup(backup)
