"""W1 additive migration, stable bounded queries and rollback evidence."""
import sqlite3
from pathlib import Path

import pytest

from hub.infrastructure.platform_db import PlatformRepository, PlatformRepositoryError
from hub.infrastructure.platform_backup import PlatformBackupService

OWNER = 'owner@example.test'
OTHER = 'other@example.test'


def repository(tmp_path):
    repo = PlatformRepository(tmp_path / 'platform.db'); repo.init()
    (tmp_path / 'artifacts').mkdir()
    return repo


def migrate(repo, tmp_path):
    return repo.migrate_workbench_directory(enabled=True, artifact_root=tmp_path / 'artifacts',
                                             backup_root=tmp_path / 'backup')


def create(repo, number, owner=OWNER):
    return repo.create_conversation(owner, f'conv_{number}', title=f'Conversation {number}', workspace_id=None)


def table_names(path):
    with sqlite3.connect(path) as conn:
        return {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def test_default_init_and_disabled_migration_leave_existing_schema_untouched(tmp_path):
    repo = repository(tmp_path)
    with pytest.raises(PlatformRepositoryError) as rejected:
        repo.migrate_workbench_directory(enabled=False, artifact_root=tmp_path / 'artifacts', backup_root=tmp_path / 'backup')
    assert rejected.value.code == 'workbench_migration_disabled'
    assert 'platform_conversation_directory' not in table_names(repo.db_path)
    assert repo.schema_version() == 3 and not (tmp_path / 'backup').exists()
    with pytest.raises(PlatformRepositoryError) as unavailable:
        repo.list_workbench_conversations(OWNER)
    assert unavailable.value.code == 'workbench_directory_unavailable'


def test_migration_prebackup_deterministic_backfill_and_atomic_create(tmp_path):
    repo = repository(tmp_path)
    create(repo, 'z'); create(repo, 'a'); create(repo, 'other', OTHER)
    migrate(repo, tmp_path)
    assert repo.schema_version() == 3
    assert PlatformBackupService().inspect_backup(tmp_path / 'backup')['platform_schema_version'] == 3
    with sqlite3.connect(tmp_path / 'backup' / 'platform.db') as conn:
        assert conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0] == 3
        assert conn.execute("SELECT 1 FROM sqlite_master WHERE name='platform_conversation_directory'").fetchone() is None
    page = repo.list_workbench_conversations(OWNER, limit=1)
    assert [row['conversation_id'] for row in page['items']] == ['conv_a']
    create(repo, 'new')
    next_page = repo.list_workbench_conversations(OWNER, limit=50, snapshot_cursor=page['snapshot_cursor'], before_cursor=page['next_before_cursor'])
    assert [row['conversation_id'] for row in next_page['items']] == ['conv_z']
    assert repo.get_workbench_conversation(OTHER, 'conv_new') is None
    assert repo.get_workbench_conversation(OWNER, 'conv_new')['conversation_id'] == 'conv_new'
    # Duplicate identity must abort the conversation INSERT too.
    with sqlite3.connect(repo.db_path) as conn:
        conn.execute("INSERT INTO platform_conversation_directory(conversation_id,owner_id,created_at) VALUES('conv_duplicate',?,0)", (OWNER,))
    with pytest.raises(PlatformRepositoryError): create(repo, 'duplicate')
    with sqlite3.connect(repo.db_path) as conn:
        assert conn.execute("SELECT 1 FROM conversations WHERE conversation_id='conv_duplicate'").fetchone() is None


def test_5000_mixed_rows_reads_at_most_50_no_transcript_and_stable_creation_order(tmp_path):
    repo = repository(tmp_path)
    with sqlite3.connect(repo.db_path) as conn:
        conn.executemany('INSERT INTO conversations(conversation_id,owner_id,title) VALUES(?,?,?)',
            [(f'conv_{i}', OWNER if i % 2 else OTHER, f'row {i}') for i in range(5000)])
    migrate(repo, tmp_path)
    statements = []
    connect = repo._connect
    def traced():
        conn = connect(); conn.set_trace_callback(statements.append)
        return conn
    repo._connect = traced
    page = repo.list_workbench_conversations(OWNER, limit=50)
    first = [row['conversation_id'] for row in page['items']]
    assert len(first) == 50 and first[0] == 'conv_4999'
    assert all('messages' not in sql.lower() and 'result_text' not in sql.lower() for sql in statements)
    directory_reads = [sql for sql in statements if 'SELECT' in sql.upper() and 'FROM platform_conversation_directory' in sql and 'LIMIT' in sql.upper()]
    assert len(directory_reads) == 1 and 'LIMIT 50' in directory_reads[0]
    with sqlite3.connect(repo.db_path) as conn:
        conn.execute("UPDATE conversations SET revision=999 WHERE conversation_id='conv_1'")
        plan = conn.execute('EXPLAIN QUERY PLAN SELECT directory_cursor FROM platform_conversation_directory WHERE owner_id=? AND directory_cursor<=? ORDER BY directory_cursor DESC LIMIT 50', (OWNER, 5000)).fetchall()
    assert any('idx_workbench_platform_directory_owner_cursor' in str(row) for row in plan)
    assert [row['conversation_id'] for row in repo.list_workbench_conversations(OWNER, limit=50)['items']] == first
    seen = set(first)
    while page['has_more']:
        page = repo.list_workbench_conversations(OWNER, limit=50, snapshot_cursor=page['snapshot_cursor'], before_cursor=page['next_before_cursor'])
        ids = [row['conversation_id'] for row in page['items']]
        assert not seen.intersection(ids)
        seen.update(ids)
        assert len(seen) <= 2500
    assert len(seen) == 2500


def test_migration_failure_rolls_back_and_backup_restores(tmp_path, monkeypatch):
    repo = repository(tmp_path); create(repo, 1)
    from hub.infrastructure import platform_db_workbench
    inspect = platform_db_workbench.inspect_workbench_directory
    calls = [0]
    def interrupted(conn, **kwargs):
        calls[0] += 1
        if calls[0] >= 2: raise PlatformRepositoryError('workbench_directory_schema')
        return inspect(conn, **kwargs)
    monkeypatch.setattr(platform_db_workbench, 'inspect_workbench_directory', interrupted)
    with pytest.raises(PlatformRepositoryError): migrate(repo, tmp_path)
    assert repo.schema_version() == 3
    assert 'platform_conversation_directory' not in table_names(repo.db_path)
    restored = tmp_path / 'restored'
    PlatformBackupService().restore_backup(tmp_path / 'backup', restored)
    assert PlatformRepository(restored / 'platform.db').schema_version() == 3


@pytest.mark.parametrize('corrupt', ['unknown_schema', 'nullable_owner', 'missing_index', 'duplicate_cursor'])
def test_corrupt_schema_is_rejected_without_repair(tmp_path, corrupt):
    repo = repository(tmp_path); create(repo, 1)
    if corrupt == 'unknown_schema':
        with sqlite3.connect(repo.db_path) as conn: conn.execute("UPDATE meta SET value='99' WHERE key='schema_version'")
    else:
        migrate(repo, tmp_path)
        with sqlite3.connect(repo.db_path) as conn:
            if corrupt == 'missing_index': conn.execute('DROP INDEX idx_workbench_platform_directory_owner_cursor')
            elif corrupt == 'nullable_owner':
                conn.execute('ALTER TABLE platform_conversation_directory RENAME TO old_directory')
                conn.execute('CREATE TABLE platform_conversation_directory(directory_cursor INTEGER PRIMARY KEY AUTOINCREMENT, conversation_id TEXT NOT NULL UNIQUE, owner_id TEXT, created_at REAL NOT NULL)')
            else:
                conn.execute('ALTER TABLE platform_conversation_directory RENAME TO old_directory')
                conn.execute('CREATE TABLE platform_conversation_directory(directory_cursor INTEGER NOT NULL, conversation_id TEXT NOT NULL UNIQUE, owner_id TEXT NOT NULL, created_at REAL NOT NULL)')
    with pytest.raises(PlatformRepositoryError):
        repo.list_workbench_conversations(OWNER)


def test_failed_prebackup_does_not_start_migration(tmp_path, monkeypatch):
    repo = repository(tmp_path)
    def fail(*args): raise OSError('backup failed')
    monkeypatch.setattr(PlatformBackupService, 'create_backup', fail)
    with pytest.raises(PlatformRepositoryError): migrate(repo, tmp_path)
    assert 'platform_conversation_directory' not in table_names(repo.db_path)
    assert repo.schema_version() == 3


def test_directory_tombstones_still_consume_bounded_candidates_and_advance(tmp_path):
    repo = repository(tmp_path)
    for number in range(120): create(repo, number)
    migrate(repo, tmp_path)
    with sqlite3.connect(repo.db_path) as conn:
        conn.execute('DELETE FROM conversations WHERE rowid>60')
    first = repo.list_workbench_conversations(OWNER, limit=50)
    assert first['items'] == [] and first['has_more']
    assert first['next_before_cursor'] == 71
    second = repo.list_workbench_conversations(OWNER, limit=50,
        snapshot_cursor=first['snapshot_cursor'], before_cursor=first['next_before_cursor'])
    assert len(second['items']) == 40 and second['next_before_cursor'] == 21


def test_latest_run_activity_never_changes_directory_order_or_reads_body(tmp_path):
    repo = repository(tmp_path); create(repo, 1); create(repo, 2); migrate(repo, tmp_path)
    with sqlite3.connect(repo.db_path) as conn:
        conn.execute("INSERT INTO messages(message_id,conversation_id,owner_id,role,content_ref,content,created_at) VALUES('msg_old','conv_1',?,'user','ref','do not scan',0)", (OWNER,))
        conn.execute("INSERT INTO runs(run_id,conversation_id,owner_id,trigger_message_id,state,config_snapshot,updated_at) VALUES('run_1','conv_1',?,'msg_old','running','{}',9999999)", (OWNER,))
    result = repo.list_workbench_conversations(OWNER, limit=50)
    assert [row['conversation_id'] for row in result['items']] == ['conv_2', 'conv_1']
    assert result['items'][1]['latest_run_state'] == 'running'
    assert repo.list_conversations(OWNER)[0]['conversation_id'] == 'conv_1'
    with sqlite3.connect(repo.db_path) as conn:
        indexes = {row[1] for row in conn.execute('PRAGMA index_list(runs)')}
        assert 'idx_workbench_runs_owner_conversation_activity' in indexes


def test_vacuum_prebackup_remains_v3_and_can_be_read_after_v4(tmp_path):
    repo = repository(tmp_path); create(repo, 1)
    backup = tmp_path / 'vacuum-pre-v4.db'
    with sqlite3.connect(repo.db_path, isolation_level=None) as conn:
        conn.execute('VACUUM INTO ?', (str(backup),))
    migrate(repo, tmp_path)
    old = PlatformRepository(backup)
    assert old.schema_version() == 3
    assert old.list_conversations(OWNER)[0]['conversation_id'] == 'conv_1'
    assert 'platform_conversation_directory' not in table_names(backup)


def test_internal_workflow_summary_conversation_keeps_original_visibility_rule(tmp_path):
    repo = repository(tmp_path); create(repo, 1); create(repo, 2); migrate(repo, tmp_path)
    repo.append_turn(OWNER, 'conv_1', 'msg_summary', 'run_summary', text='internal', client_token='summary', config_snapshot={}, now=1)
    with sqlite3.connect(repo.db_path) as conn:
        conn.execute('CREATE TABLE workflow_summary_generations(owner_id TEXT,run_id TEXT,PRIMARY KEY(owner_id,run_id))')
        conn.execute('INSERT INTO workflow_summary_generations VALUES(?,?)', (OWNER, 'run_summary'))
    assert [row['conversation_id'] for row in repo.list_workbench_conversations(OWNER)['items']] == ['conv_2']
    assert [row['conversation_id'] for row in repo.list_conversations(OWNER)] == ['conv_2']


@pytest.mark.parametrize('index_definition', [
    'CREATE INDEX idx_workbench_runs_owner_conversation_activity ON runs(owner_id,conversation_id,updated_at DESC,run_id DESC) WHERE state=\'running\'',
    'CREATE UNIQUE INDEX idx_workbench_runs_owner_conversation_activity ON runs(owner_id,conversation_id,updated_at DESC,run_id DESC)',
    'CREATE INDEX idx_workbench_runs_owner_conversation_activity ON runs(owner_id,conversation_id,updated_at ASC,run_id DESC)',
])
def test_activity_index_must_cover_all_runs_with_declared_order(tmp_path, index_definition):
    repo = repository(tmp_path); create(repo, 1); migrate(repo, tmp_path)
    with sqlite3.connect(repo.db_path) as conn:
        conn.execute('DROP INDEX idx_workbench_runs_owner_conversation_activity')
        conn.execute(index_definition)
    with pytest.raises(PlatformRepositoryError, match='workbench_directory_schema'):
        repo.workbench_directory_ready()


def test_independent_directory_marker_survives_restart_with_catalog(tmp_path):
    from hub.infrastructure.mcp_catalog_schema import STATEMENTS
    repo = repository(tmp_path); create(repo, 1); migrate(repo, tmp_path)
    with sqlite3.connect(repo.db_path) as conn:
        for statement in STATEMENTS:
            conn.execute(statement)
        conn.execute("UPDATE meta SET value='4' WHERE key='schema_version'")
    PlatformRepository(repo.db_path).init()
    assert repo.schema_version() == 4
    assert repo.workbench_directory_ready()
    assert repo.list_workbench_conversations(OWNER)['items'][0]['conversation_id'] == 'conv_1'


@pytest.mark.parametrize('corruption', [
    'UPDATE workbench_schema_meta SET minimum_reader_version=2',
    'UPDATE workbench_schema_meta SET schema_version=2',
    'DELETE FROM workbench_schema_meta',
    'DROP TABLE workbench_schema_meta',
    'DROP TABLE platform_conversation_directory',
    'DROP INDEX idx_workbench_runs_owner_conversation_activity',
])
def test_restart_rejects_partial_or_future_directory_even_with_gate_off(tmp_path, corruption):
    repo = repository(tmp_path); migrate(repo, tmp_path)
    with sqlite3.connect(repo.db_path) as conn:
        conn.execute(corruption)
        before = list(conn.iterdump())
    with pytest.raises(PlatformRepositoryError, match='workbench_directory_'):
        PlatformRepository(repo.db_path).init()
    with sqlite3.connect(repo.db_path) as conn:
        assert list(conn.iterdump()) == before
