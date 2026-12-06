"""Explicit original-store DAG migration, prebackup and lossless rollback."""
from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest

from hub.infrastructure import workflow_dag_schema as dag
from hub.infrastructure.platform_backup import BackupError, PlatformBackupService
from hub.infrastructure.workflow_inbox import (
    apply_workflow_inbox_schema,
    inspect_workflow_inbox_schema,
)
from hub.infrastructure.workflow_repository import WorkflowRepositoryError
from hub.infrastructure.workflow_schema import inspect_schema
from hub.platform.artifacts import ArtifactStore
from tests.test_workflow_repository import (
    OWNER,
    WORKSPACE,
    prepare_database,
    registered,
)


def source_store(tmp_path, *, inbox=True):
    repo = prepare_database(tmp_path / 'platform.db')
    artifacts = tmp_path / 'artifacts'
    source = tmp_path / 'source.txt'
    source.write_bytes('历史产物\x00\ufffd'.encode())
    artifact = ArtifactStore(artifacts).put_file(OWNER, WORKSPACE, source)
    definition = registered(source={key: artifact[key] for key in ('artifact_id', 'sha256', 'size')})
    repo.create_or_get(OWNER, WORKSPACE, 'workflow-a', client_token='create-a', definition=definition, now=100)
    with repo.transaction() as conn:
        if inbox:
            apply_workflow_inbox_schema(conn)
        row = dict(conn.execute('SELECT * FROM workflow_steps').fetchone())
        conn.execute("UPDATE workflow_steps SET is_current=0,state='succeeded'")
        row.update(generation=2, created_at=101, updated_at=101)
        columns = ','.join(row)
        marks = ','.join('?' for _ in row)
        conn.execute(f'INSERT INTO workflow_steps({columns}) VALUES({marks})', tuple(row.values()))
        # Preserve sparse physical row IDs as well as all declared columns.
        conn.execute('UPDATE workflow_steps SET rowid=rowid+100')
        for generation in (1, 2):
            conn.execute('INSERT INTO workflow_artifact_refs VALUES(?,?,?,?,?,?,?,?,?)',
                (OWNER, WORKSPACE, 'workflow-a', 'develop', generation, 'output:report',
                 artifact['artifact_id'], artifact['sha256'], artifact['size']))
        conn.execute('INSERT INTO workflow_evidence VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
            (OWNER, WORKSPACE, 'workflow-a', 'develop', 1, 'history-proof', 'fixture@1',
             'b'*64, 'fixture', 'passed', artifact['artifact_id'], artifact['sha256'],
             artifact['size'], 'c'*64, 0, 100))
        conn.execute('INSERT INTO workflow_operations VALUES(?,?,?,?,?,?,?)',
            (OWNER, WORKSPACE, 'workflow-a', 'control-token', 'a'*64,
             b'{"action":"invalidate","revision":2,"execution_state":"running","generations":[["develop",2]]}', 101))
    return repo, artifacts, artifact


def inventory(path):
    with closing(sqlite3.connect(path)) as conn:
        tables = [row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        return {name: conn.execute(f'SELECT * FROM "{name}" ORDER BY rowid').fetchall() for name in tables}


def declarations(path):
    with closing(sqlite3.connect(path)) as conn:
        return conn.execute('SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY name').fetchall()


def migrate(repo, tmp_path, artifacts, **kwargs):
    return repo.migrate_dag(enabled=True, artifact_root=artifacts, backup_root=tmp_path/'pre-dag', **kwargs)


@pytest.mark.parametrize('inbox', [False, True])
def test_original_rows_history_receipts_inbox_column_and_artifacts_survive(tmp_path, inbox):
    repo, artifacts, artifact = source_store(tmp_path, inbox=inbox)
    before, ddl = inventory(repo.db_path), declarations(repo.db_path)
    with repo.transaction(write=False) as conn:
        physical_before = [tuple(row) for row in conn.execute('SELECT rowid,* FROM workflow_steps ORDER BY rowid')]
    assert migrate(repo, tmp_path, artifacts) is True
    after = inventory(repo.db_path)
    for table, rows in before.items():
        if table == 'workflow_schema_meta':
            assert after[table] == [(1, 1, 17, 'open')]
        else:
            assert after[table] == rows, table
    with repo.transaction(write=False) as conn:
        assert inspect_schema(conn)['minimum_reader_version'] == 17
        assert dag.inspect_optional_schema(conn) is True
        assert conn.execute('PRAGMA foreign_key_check').fetchall() == []
        assert conn.execute('PRAGMA foreign_keys').fetchone()[0] == 1
        assert [tuple(row) for row in conn.execute('SELECT rowid,* FROM workflow_steps ORDER BY rowid')] == physical_before
        assert not conn.execute("SELECT 1 FROM sqlite_master WHERE sql LIKE '%workflow_dag_steps_migration%'").fetchone()
        assert all('workflow_dag_steps_migration' not in row[2] for row in conn.execute(
            "SELECT * FROM pragma_foreign_key_list('workflow_dag_edges')"))
        assert all('workflow_dag_steps_migration' not in row[2] for table in dag.DDL
                   if table != 'workflow_dag_schema_meta'
                   for row in conn.execute(f"SELECT * FROM pragma_foreign_key_list('{table}')"))
        if inbox:
            assert inspect_workflow_inbox_schema(conn)
        sql = conn.execute("SELECT sql FROM sqlite_master WHERE name='workflow_steps'").fetchone()[0]
        assert 'BETWEEN 0 AND 31' in sql
    old_indexes = [row for row in ddl if row[0] in ('index', 'trigger') and row[3] is not None]
    assert all(row in declarations(repo.db_path) for row in old_indexes)
    assert migrate(repo, tmp_path, artifacts) is False
    summary = PlatformBackupService().inspect_backup(tmp_path/'pre-dag')
    assert summary['artifact_count'] == 1
    assert inventory(tmp_path/'pre-dag'/'platform.db') == before
    restored = tmp_path/'restored'
    PlatformBackupService().restore_backup(tmp_path/'pre-dag', restored)
    assert ArtifactStore(restored/'artifacts').read(OWNER, WORKSPACE, artifact['artifact_id']) == '历史产物\x00\ufffd'.encode()
    restored_rows = inventory(restored/'platform.db')
    for table in ('workflow_steps', 'workflow_operations', 'workflow_artifact_refs'):
        assert restored_rows[table] == before[table]
    assert restored_rows['workflow_schema_meta'][0][2] < 17
    with closing(sqlite3.connect(restored/'platform.db')) as conn:
        assert dag.inspect_optional_schema(conn) is False
    # A postmigration whole-pair backup/restore also remains readable.
    PlatformBackupService().create_backup(repo.db_path, artifacts, tmp_path/'post-dag')
    PlatformBackupService().restore_backup(tmp_path/'post-dag', tmp_path/'post-restore')
    with closing(sqlite3.connect(tmp_path/'post-restore'/'platform.db')) as conn:
        assert inspect_schema(conn)['minimum_reader_version'] == 17


@pytest.mark.parametrize('value', [None, 0, 1, 'true', [], {}])
def test_gate_requires_exact_bool_without_creating_backup_or_changing_rows(tmp_path, value):
    repo, artifacts, _ = source_store(tmp_path)
    before, ddl = inventory(repo.db_path), declarations(repo.db_path)
    with pytest.raises(WorkflowRepositoryError, match='invalid_dag_migration_gate'):
        repo.migrate_dag(enabled=value, artifact_root=artifacts, backup_root=tmp_path/'pre-dag')
    assert inventory(repo.db_path) == before and declarations(repo.db_path) == ddl
    assert not (tmp_path/'pre-dag').exists()


def test_gate_false_and_normal_init_do_not_migrate(tmp_path):
    repo, _artifacts, _ = source_store(tmp_path)
    before, ddl = inventory(repo.db_path), declarations(repo.db_path)
    assert repo.migrate_dag() is False
    repo.init()
    assert inventory(repo.db_path) == before and declarations(repo.db_path) == ddl
    assert not (tmp_path/'pre-dag').exists()


@pytest.mark.parametrize('missing', ['backup_root', 'artifact_root'])
def test_missing_prebackup_inputs_reject_before_ddl(tmp_path, missing):
    repo, artifacts, _ = source_store(tmp_path)
    before, ddl = inventory(repo.db_path), declarations(repo.db_path)
    args = {'enabled': True, 'artifact_root': artifacts, 'backup_root': tmp_path/'pre-dag'}
    args.pop(missing)
    with pytest.raises(WorkflowRepositoryError, match='dag_backup_required'):
        repo.migrate_dag(**args)
    assert inventory(repo.db_path) == before and declarations(repo.db_path) == ddl


def test_backup_failure_has_no_ddl_or_original_value_changes(tmp_path, monkeypatch):
    repo, artifacts, _ = source_store(tmp_path)
    before, ddl = inventory(repo.db_path), declarations(repo.db_path)
    def fail(*args, **kwargs):
        raise BackupError('database_backup_failed')
    monkeypatch.setattr(PlatformBackupService, '_create_backup_under_barrier', fail)
    with pytest.raises(WorkflowRepositoryError, match='dag_backup_failed'):
        migrate(repo, tmp_path, artifacts)
    assert inventory(repo.db_path) == before and declarations(repo.db_path) == ddl


def test_missing_referenced_artifact_rejects_before_ddl(tmp_path):
    repo, artifacts, artifact = source_store(tmp_path)
    content = artifacts / artifact['artifact_id'] / 'content'
    content.write_bytes(b'wrong bytes')
    before, ddl = inventory(repo.db_path), declarations(repo.db_path)
    with pytest.raises(WorkflowRepositoryError, match='dag_backup_failed'):
        migrate(repo, tmp_path, artifacts)
    assert inventory(repo.db_path) == before and declarations(repo.db_path) == ddl
    assert not (tmp_path/'pre-dag').exists()


def test_existing_backup_destination_is_preserved_and_blocks_migration(tmp_path):
    repo, artifacts, _ = source_store(tmp_path)
    target = tmp_path/'pre-dag'
    target.mkdir()
    (target/'keep.txt').write_bytes(b'unique existing evidence')
    before, ddl = inventory(repo.db_path), declarations(repo.db_path)
    with pytest.raises(WorkflowRepositoryError, match='dag_backup_failed'):
        migrate(repo, tmp_path, artifacts)
    assert inventory(repo.db_path) == before and declarations(repo.db_path) == ddl
    assert (target/'keep.txt').read_bytes() == b'unique existing evidence'


@pytest.mark.parametrize('phase', ['copy', 'after_rebuild', 'after_tables', 'after_marker'])
def test_ddl_fault_rolls_back_original_sql_and_all_values_and_keeps_prebackup(tmp_path, monkeypatch, phase):
    repo, artifacts, _ = source_store(tmp_path)
    before, ddl = inventory(repo.db_path), declarations(repo.db_path)
    original = dag._execute
    def fail(conn, sql, parameters=()):
        result = original(conn, sql, parameters)
        matches = {'copy': sql.startswith('INSERT INTO workflow_dag_steps_migration'),
                   'after_rebuild': sql.startswith('ALTER TABLE workflow_dag_steps_migration'),
                   'after_tables': sql.startswith('INSERT INTO workflow_dag_schema_meta'),
                   'after_marker': sql.startswith('UPDATE workflow_schema_meta')}
        if matches[phase]:
            raise sqlite3.OperationalError('injected migration crash')
        return result
    monkeypatch.setattr(dag, '_execute', fail)
    with pytest.raises(WorkflowRepositoryError, match='dag_migration_failed'):
        migrate(repo, tmp_path, artifacts)
    assert inventory(repo.db_path) == before and declarations(repo.db_path) == ddl
    assert inventory(tmp_path/'pre-dag'/'platform.db') == before
    assert PlatformBackupService().inspect_backup(tmp_path/'pre-dag')['artifact_count'] == 1


def test_backup_runs_before_any_ddl_and_holds_same_database_writer(tmp_path, monkeypatch):
    repo, artifacts, _ = source_store(tmp_path)
    original = PlatformBackupService._create_backup_under_barrier
    called = []
    def checked(self, database, *args):
        assert database == repo.db_path
        with closing(sqlite3.connect(database, timeout=0)) as other:
            assert dag.inspect_optional_schema(other) is False
            with pytest.raises(sqlite3.OperationalError, match='locked'):
                other.execute('BEGIN IMMEDIATE')
        called.append(True)
        return original(self, database, *args)
    monkeypatch.setattr(PlatformBackupService, '_create_backup_under_barrier', checked)
    assert migrate(repo, tmp_path, artifacts)
    assert called == [True]


def test_schema2_still_refused_before_and_after_migration(tmp_path):
    from tests.test_workflow_dag import diamond, parse
    repo, artifacts, _ = source_store(tmp_path)
    for migrated in (False, True):
        if migrated:
            migrate(repo, tmp_path, artifacts)
        before = inventory(repo.db_path)
        with pytest.raises(WorkflowRepositoryError, match='invalid_definition_snapshot'):
            repo.create_or_get(OWNER, WORKSPACE, 'dag-a', client_token='dag-create', definition=parse(diamond()), now=102)
        assert inventory(repo.db_path) == before
