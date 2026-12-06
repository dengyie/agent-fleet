"""Installed DAG schema is strictly inspected even with admission gates off."""
from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest

from hub.infrastructure import workflow_dag_schema as dag
from hub.infrastructure import workflow_schema
from hub.infrastructure.platform_backup import BackupError, PlatformBackupService
from hub.infrastructure.workflow_repository import WorkflowRepositoryError
from hub.infrastructure.workflow_schema import WorkflowSchemaError, inspect_schema
from tests.test_workflow_dag_migration import (
    declarations,
    inventory,
    migrate,
    source_store,
)


def test_absent_dag_inspection_is_readonly(tmp_path):
    repo, _, _ = source_store(tmp_path)
    before, ddl = inventory(repo.db_path), declarations(repo.db_path)
    for row_factory in (None, sqlite3.Row):
        with closing(sqlite3.connect(repo.db_path.as_uri()+'?mode=ro', uri=True)) as conn:
            conn.row_factory = row_factory
            conn.execute('PRAGMA query_only=ON')
            assert dag.inspect_optional_schema(conn) is False
            assert inspect_schema(conn)['minimum_reader_version'] < 17
    assert inventory(repo.db_path) == before and declarations(repo.db_path) == ddl


def test_old_reader_ceiling_refuses_migrated_database_before_init_ddl(tmp_path, monkeypatch):
    repo, artifacts, _ = source_store(tmp_path)
    migrate(repo, tmp_path, artifacts)
    before, ddl = inventory(repo.db_path), declarations(repo.db_path)
    monkeypatch.setattr(workflow_schema, 'READER_VERSION', 16)
    with pytest.raises(WorkflowRepositoryError, match='unsupported_workflow_schema'):
        repo.init()
    assert inventory(repo.db_path) == before and declarations(repo.db_path) == ddl


@pytest.mark.parametrize('change', ['future', 'reader', 'main_reader', 'partial', 'index', 'trigger', 'constraint', 'step_check'])
def test_gateoff_readers_reject_future_partial_mismatched_or_altered_schema(tmp_path, change):
    repo, artifacts, _ = source_store(tmp_path)
    migrate(repo, tmp_path, artifacts)
    with closing(sqlite3.connect(repo.db_path)) as conn:
        if change == 'future':
            conn.execute('UPDATE workflow_dag_schema_meta SET schema_version=2')
        elif change == 'reader':
            conn.execute('UPDATE workflow_dag_schema_meta SET minimum_reader_version=2')
        elif change == 'main_reader':
            conn.execute('UPDATE workflow_schema_meta SET minimum_reader_version=16')
        elif change == 'partial':
            conn.execute('DROP TABLE workflow_dag_edges')
        elif change == 'index':
            conn.execute('DROP INDEX idx_workflow_dag_producer')
        elif change == 'trigger':
            conn.execute('CREATE TRIGGER unexpected_dag AFTER INSERT ON workflow_dag_edges BEGIN SELECT 1; END')
        else:
            conn.execute('PRAGMA writable_schema=ON')
            name, old, new = ('workflow_dag_edges', 'BETWEEN 1 AND 9007199254740991', 'BETWEEN 0 AND 9007199254740991') if change == 'constraint' else ('workflow_steps', 'BETWEEN 0 AND 31', 'BETWEEN 0 AND 63')
            conn.execute('UPDATE sqlite_master SET sql=replace(sql,?,?) WHERE name=?', (old, new, name))
        conn.commit()
    before, ddl = inventory(repo.db_path), declarations(repo.db_path)
    with repo.transaction(write=False) as conn, pytest.raises(WorkflowSchemaError):
        inspect_schema(conn)
    with pytest.raises(WorkflowRepositoryError):
        repo.migrate_dag(enabled=False)
    with pytest.raises(WorkflowRepositoryError):
        repo.init()
    with pytest.raises(BackupError):
        PlatformBackupService().create_backup(repo.db_path, artifacts, tmp_path/'bad-backup')
    assert inventory(repo.db_path) == before and declarations(repo.db_path) == ddl


@pytest.mark.parametrize('change', ['marker_only', 'table_only', 'wide_without_marker', 'unknown_step_column', 'unknown_index', 'unknown_trigger', 'temp_table'])
def test_migration_rejects_unrecognized_source_without_ddl_or_backup(tmp_path, change, monkeypatch):
    repo, artifacts, _ = source_store(tmp_path)
    with closing(sqlite3.connect(repo.db_path)) as conn:
        if change == 'marker_only':
            conn.execute('UPDATE workflow_schema_meta SET minimum_reader_version=17')
        elif change == 'table_only':
            conn.execute('CREATE TABLE workflow_dag_edges(fake TEXT)')
        elif change == 'wide_without_marker':
            conn.execute('PRAGMA writable_schema=ON')
            conn.execute("UPDATE sqlite_master SET sql=replace(sql,'BETWEEN 0 AND 7','BETWEEN 0 AND 31') WHERE name='workflow_steps'")
        elif change == 'unknown_step_column':
            conn.execute('ALTER TABLE workflow_steps ADD COLUMN unrecognized TEXT')
        elif change == 'unknown_index':
            conn.execute('CREATE INDEX unexpected_step_index ON workflow_steps(state)')
        elif change == 'unknown_trigger':
            conn.execute('CREATE TRIGGER unexpected_step_trigger AFTER INSERT ON workflow_steps BEGIN SELECT 1; END')
        else:
            conn.execute('CREATE TABLE workflow_dag_steps_migration(fake TEXT)')
        conn.commit()
    before, ddl = inventory(repo.db_path), declarations(repo.db_path)
    def forbidden(*args, **kwargs):
        pytest.fail('unrecognized schema reached backup or migration DDL')
    monkeypatch.setattr(PlatformBackupService, '_create_backup_under_barrier', forbidden)
    monkeypatch.setattr(dag, '_execute', forbidden)
    with pytest.raises(WorkflowRepositoryError):
        migrate(repo, tmp_path, artifacts)
    assert inventory(repo.db_path) == before and declarations(repo.db_path) == ddl
    assert not (tmp_path/'pre-dag').exists()


def test_migrated_table_admits_position31_and_enforces_original_foreign_keys(tmp_path):
    repo, artifacts, _ = source_store(tmp_path)
    migrate(repo, tmp_path, artifacts)
    before = inventory(repo.db_path)
    with repo.transaction() as conn:
        conn.execute('SAVEPOINT probe')
        row = dict(conn.execute("SELECT * FROM workflow_steps WHERE generation=2").fetchone())
        row.update(step_key='last-step', position=31)
        names = ','.join(row)
        marks = ','.join('?' for _ in row)
        conn.execute(f'INSERT INTO workflow_steps({names}) VALUES({marks})', tuple(row.values()))
        assert conn.execute("SELECT position FROM workflow_steps WHERE step_key='last-step'").fetchone()[0] == 31
        row.update(step_key='overflow-step', position=32)
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(f'INSERT INTO workflow_steps({names}) VALUES({marks})', tuple(row.values()))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute('INSERT INTO workflow_dag_edges VALUES(?,?,?,?,?,?,?,?)',
                ('missing-owner', 'missing-ws', 'missing-run', 'left', 1, 'right', 1, 'a'*64))
        conn.execute('ROLLBACK TO probe')
        conn.execute('RELEASE probe')
    repo.init()
    assert inventory(repo.db_path) == before
