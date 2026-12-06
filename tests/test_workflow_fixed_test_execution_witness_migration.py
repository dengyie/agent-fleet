"""Reader-24 migration retains the original whole-pair backup boundary."""
from __future__ import annotations

import sqlite3

import pytest

from hub.infrastructure import workflow_fixed_test_execution_witness_schema as witness
from hub.infrastructure import workflow_schema
from hub.infrastructure.platform_backup import BackupError, PlatformBackupService
from hub.infrastructure.workflow_repository import WorkflowRepositoryError
from hub.infrastructure.workflow_schema import WorkflowSchemaError, inspect_schema
from tests.test_workflow_fixed_test_qualification_integration import reader22
from tests.test_workflow_dag_migration import inventory, declarations


def reader23(tmp_path):
    repository, artifacts, artifact = reader22(tmp_path)
    assert repository.migrate_workflow_fixed_test_qualification(
        enabled=True, artifact_root=artifacts, backup_root=tmp_path / 'before-reader23')
    return repository, artifacts, artifact


def migrate(repository, artifacts, destination, *, enabled=True):
    return repository.migrate_workflow_fixed_test_execution_witness(
        enabled=enabled, artifact_root=artifacts, backup_root=destination)


def test_reader24_migration_preserves_predecessor_and_requires_explicit_gate(tmp_path):
    repo, artifacts, _artifact = reader23(tmp_path)
    before, ddl = inventory(repo.db_path), declarations(repo.db_path)
    backup = tmp_path / 'before-reader24'
    assert migrate(repo, artifacts, backup, enabled=False) is False
    assert not backup.exists()
    assert migrate(repo, artifacts, backup) is True
    after = inventory(repo.db_path)
    for table, rows in before.items():
        assert after[table] == ([(1, 1, 24, 'open')] if table == 'workflow_schema_meta' else rows)
    assert after[witness.WITNESS_TABLE] == []
    assert set(after) - set(before) == {witness.META_TABLE, witness.WITNESS_TABLE}
    assert all(row in declarations(repo.db_path) for row in ddl)
    assert inventory(backup / 'platform.db') == before
    assert PlatformBackupService().inspect_backup(backup)['workflow']['minimum_reader_version'] == 23
    with repo.transaction(write=False) as connection:
        assert inspect_schema(connection)['minimum_reader_version'] == 24
        assert witness.inspect_optional_schema(connection)
        assert connection.execute('PRAGMA foreign_key_check').fetchall() == []
    assert migrate(repo, artifacts, backup) is False


@pytest.mark.parametrize('point', ['backup-create', 'backup-inspect', 'leaf-installed', 'marker-advanced'])
def test_reader24_each_failed_migration_keeps_reader23(tmp_path, monkeypatch, point):
    repo, artifacts, _artifact = reader23(tmp_path)
    before = inventory(repo.db_path), declarations(repo.db_path)
    backup = tmp_path / 'failed-reader24'
    original_install = witness._install_in_writer

    def fail(*args, **kwargs):
        raise BackupError('injected')

    def fail_install(connection):
        original_install(connection)
        raise sqlite3.OperationalError('injected')

    def fail_marker(connection):
        assert inspect_schema(connection)['minimum_reader_version'] == 24
        raise sqlite3.OperationalError('injected')

    if point == 'backup-create':
        monkeypatch.setattr(PlatformBackupService, '_create_backup_under_barrier', fail)
    elif point == 'backup-inspect':
        monkeypatch.setattr(PlatformBackupService, 'inspect_backup', fail)
    elif point == 'leaf-installed':
        monkeypatch.setattr(witness, '_install_in_writer', fail_install)
    else:
        monkeypatch.setattr(witness, 'validate_snapshot', fail_marker)
    with pytest.raises(WorkflowRepositoryError, match='(backup|migration)_failed'):
        migrate(repo, artifacts, backup)
    assert (inventory(repo.db_path), declarations(repo.db_path)) == before


@pytest.mark.parametrize('mutation', ['extra-index', 'trigger', 'missing-index', 'missing-table', 'marker25', 'marker23'])
def test_exact_catalog_and_future_markers_reject(tmp_path, mutation):
    repo, artifacts, _artifact = reader23(tmp_path)
    assert migrate(repo, artifacts, tmp_path / 'before-reader24')
    with repo.transaction() as connection:
        if mutation == 'extra-index':
            connection.execute(f'CREATE INDEX unexpected_witness_index ON {witness.WITNESS_TABLE}(command_id)')
        elif mutation == 'trigger':
            connection.execute(f'CREATE TRIGGER unexpected_trigger AFTER INSERT ON {witness.WITNESS_TABLE} BEGIN SELECT 1; END')
        elif mutation == 'missing-index':
            connection.execute(f'DROP INDEX {witness.WITNESS_INDEX}')
        elif mutation == 'missing-table':
            connection.execute(f'DROP TABLE {witness.WITNESS_TABLE}')
        else:
            connection.execute('UPDATE workflow_schema_meta SET minimum_reader_version=?',
                               (25 if mutation == 'marker25' else 23,))
        with pytest.raises(WorkflowSchemaError):
            inspect_schema(connection)
        connection.rollback()


def test_reader24_aggregate_inspection_keeps_nontransactional_read_contract(tmp_path):
    repo, artifacts, _artifact = reader23(tmp_path)
    assert migrate(repo, artifacts, tmp_path / 'before-reader24')
    with sqlite3.connect(repo.db_path) as connection:
        connection.execute('PRAGMA foreign_keys=ON')
        assert not connection.in_transaction
        assert inspect_schema(connection)['minimum_reader_version'] == 24
        assert not connection.in_transaction


@pytest.mark.parametrize('reader', [21, 22, 23])
def test_old_readers_cannot_open_reader24(tmp_path, monkeypatch, reader):
    repo, artifacts, _artifact = reader23(tmp_path)
    assert migrate(repo, artifacts, tmp_path / 'before-reader24')
    with repo.transaction(write=False) as connection:
        monkeypatch.setattr(workflow_schema, 'READER_VERSION', reader)
        with pytest.raises(WorkflowSchemaError, match='unsupported_workflow_schema'):
            inspect_schema(connection)


@pytest.mark.parametrize('encrypted', [False, True])
def test_reader24_whole_pair_restore_frozen(tmp_path, encrypted):
    repo, artifacts, _artifact = reader23(tmp_path)
    assert migrate(repo, artifacts, tmp_path / 'before-reader24')
    service = PlatformBackupService()
    backup, restored = tmp_path / 'reader24-backup', tmp_path / 'reader24-restore'
    if encrypted:
        service.create_encrypted_backup(repo.db_path, artifacts, backup, b'w' * 32, 'witness')
        service.restore_encrypted_backup(backup, restored, b'w' * 32, expected_key_id='witness')
    else:
        service.create_backup(repo.db_path, artifacts, backup)
        service.restore_backup(backup, restored)
    with sqlite3.connect(restored / 'platform.db') as connection:
        connection.execute('PRAGMA foreign_keys=ON')
        connection.execute('BEGIN')
        assert inspect_schema(connection)['minimum_reader_version'] == 24
        assert connection.execute('SELECT admission_mode FROM workflow_schema_meta').fetchone() == ('frozen',)
        assert connection.execute(f'SELECT count(*) FROM {witness.WITNESS_TABLE}').fetchone() == (0,)
    service.inspect_backup(restored)


@pytest.mark.parametrize('operation', ['inspect-writer', 'read', 'validate'])
def test_witness_data_operations_require_callers_transaction(tmp_path, operation):
    repo, artifacts, _artifact = reader23(tmp_path)
    assert migrate(repo, artifacts, tmp_path / 'before-reader24')
    with sqlite3.connect(repo.db_path) as connection:
        connection.execute('PRAGMA foreign_keys=ON')
        with pytest.raises(witness.WorkflowFixedTestExecutionWitnessSchemaError,
                           match='invalid_workflow_fixed_test_execution_witness_transaction'):
            if operation == 'inspect-writer':
                witness.inspect_optional_schema_in_writer(connection)
            elif operation == 'read':
                witness.read_execution_witness_in_writer(connection, command_id='missing')
            else:
                witness.validate_snapshot(connection)
        assert not connection.in_transaction


def test_witness_inspector_rejects_unknown_leaf_namespace_objects(tmp_path):
    repo, artifacts, _artifact = reader23(tmp_path)
    assert migrate(repo, artifacts, tmp_path / 'before-reader24')
    with repo.transaction() as connection:
        connection.execute('CREATE TABLE platform_fixed_test_execution_witness_shadow(value TEXT)')
        with pytest.raises(WorkflowSchemaError):
            inspect_schema(connection)


@pytest.mark.parametrize('column,value', [
    ('owner_id', 'x' * 100000), ('workspace_id', b'invalid-blob'),
    ('registration_id', ''), ('observation_sequence', 1.5),
    ('credential_digest', b'0' * 64), ('witness_digest', b'0' * 64),
], ids=['oversize-owner', 'blob-workspace', 'empty-registration', 'real-sequence', 'blob-credential', 'blob-digest'])
def test_witness_row_reader_bounds_corrupt_fields_before_materialization(tmp_path, column, value):
    import hashlib
    repo, artifacts, _artifact = reader23(tmp_path)
    assert migrate(repo, artifacts, tmp_path / 'before-reader24')
    # Corrupt an offline copy to test the reader, not the insert constraints.
    with sqlite3.connect(repo.db_path) as connection:
        connection.execute('PRAGMA foreign_keys=OFF')
        connection.execute('PRAGMA ignore_check_constraints=ON')
        values = ['probe', '0' * 64, b'{}', hashlib.sha256(b'{}').hexdigest(), 2,
                  'owner', 'workspace', 'registration', 1, '0' * 64, '0' * 64]
        values[witness.COLUMNS.index(column)] = value
        connection.execute(f'INSERT INTO {witness.WITNESS_TABLE} VALUES({",".join("?" for _ in values)})', values)
    with repo.transaction() as connection:
        with pytest.raises(witness.WorkflowFixedTestExecutionWitnessSchemaError,
                           match='workflow_fixed_test_execution_witness_conflict'):
            witness.read_execution_witness_in_writer(connection, command_id='probe')
