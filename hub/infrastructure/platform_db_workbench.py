"""Explicit directory domain migration and bounded metadata-only reads.

PlatformRepository.init() validates an existing domain but never creates it.
Opting out constructs no new store or schema. The directory can remain inert.
"""
from __future__ import annotations

import sqlite3
import time
from pathlib import Path

from hub.infrastructure.platform_db_base import PlatformRepositoryError
from platform_schema import validate_id, validate_owner_id

WORKBENCH_DIRECTORY_SCHEMA_VERSION = 1
_TABLE = 'platform_conversation_directory'
_INDEX = 'idx_workbench_platform_directory_owner_cursor'
_MAX_CURSOR = (1 << 63) - 1
_META_TABLE = 'workbench_schema_meta'


def inspect_workbench_directory(conn, *, allow_missing=False):
    version_row = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    try: version = int(version_row[0]) if version_row else 0
    except (ValueError, TypeError): raise PlatformRepositoryError('invalid_schema_version') from None
    if version not in (3, 4, 5): raise PlatformRepositoryError('unsupported_schema_version')
    marker = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (_META_TABLE,)).fetchone()
    if marker is not None:
        columns = {r['name'] for r in conn.execute(f'PRAGMA table_info({_META_TABLE})')}
        values = conn.execute(f'SELECT singleton,schema_version,minimum_reader_version FROM {_META_TABLE}').fetchall()
        if columns != {'singleton', 'schema_version', 'minimum_reader_version'} or len(values) != 1 or tuple(values[0]) != (1, 1, 1):
            raise PlatformRepositoryError('workbench_directory_schema')
    row = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (_TABLE,)).fetchone()
    if row is None:
        if allow_missing and version in (3, 4, 5) and marker is None: return False
        raise PlatformRepositoryError('workbench_directory_unavailable')
    if marker is None:
        raise PlatformRepositoryError('workbench_directory_schema')
    expected = {'directory_cursor': ('INTEGER', 0, 1), 'conversation_id': ('TEXT', 1, 0),
                'owner_id': ('TEXT', 1, 0), 'created_at': ('REAL', 1, 0)}
    columns = {r['name']: (r['type'].upper(), r['notnull'], r['pk']) for r in conn.execute(f'PRAGMA table_info({_TABLE})')}
    if columns != expected or 'AUTOINCREMENT' not in row['sql'].upper():
        raise PlatformRepositoryError('workbench_directory_schema')
    indexes = list(conn.execute(f'PRAGMA index_list({_TABLE})'))
    if not any(r['name'] == _INDEX and not r['unique'] and not r['partial'] for r in indexes):
        raise PlatformRepositoryError('workbench_directory_schema')
    if [r['name'] for r in conn.execute(f'PRAGMA index_info({_INDEX})')] != ['owner_id', 'directory_cursor']:
        raise PlatformRepositoryError('workbench_directory_schema')
    if not any(r['unique'] and not r['partial'] and
               [v['name'] for v in conn.execute('PRAGMA index_info("' + r['name'].replace('"', '""') + '")')] == ['conversation_id']
               for r in indexes):
        raise PlatformRepositoryError('workbench_directory_schema')
    activity_index = 'idx_workbench_runs_owner_conversation_activity'
    run_indexes = list(conn.execute('PRAGMA index_list(runs)'))
    if not any(r['name'] == activity_index and not r['unique'] and not r['partial'] for r in run_indexes):
        raise PlatformRepositoryError('workbench_directory_schema')
    activity_columns = [(r['name'], r['desc'], r['coll']) for r in conn.execute(f'PRAGMA index_xinfo({activity_index})') if r['key']]
    if activity_columns != [('owner_id', 0, 'BINARY'), ('conversation_id', 0, 'BINARY'), ('updated_at', 1, 'BINARY'), ('run_id', 1, 'BINARY')]:
        raise PlatformRepositoryError('workbench_directory_schema')
    return True


class PlatformWorkbenchMixin:
    def migrate_workbench_directory(self, *, enabled=False, artifact_root: Path, backup_root: Path):
        """Explicit migration, preceded by the existing DB+artifact backup unit.

        Deployment must freeze platform writers for the prebackup/migration
        window, as with restoring this backup for schema downgrade. SQLite's
        BEGIN IMMEDIATE makes the schema/backfill transaction itself atomic.
        """
        if enabled is not True: raise PlatformRepositoryError('workbench_migration_disabled')
        conn = None
        try:
            conn = self._connect()
            if inspect_workbench_directory(conn, allow_missing=True):
                return {'migration': 'platform_workbench_directory_v1', 'applied': False}
        except PlatformRepositoryError: raise
        except sqlite3.Error: raise PlatformRepositoryError('workbench_directory_schema') from None
        finally:
            if conn is not None: conn.close()
        from hub.infrastructure.platform_backup import PlatformBackupService
        try:
            PlatformBackupService().create_backup(self.db_path, artifact_root, backup_root)
        except Exception:
            raise PlatformRepositoryError('workbench_backup_failed') from None
        conn = None
        try:
            conn = self._connect(); conn.execute('BEGIN IMMEDIATE')
            # Another startup may already have completed the same migration.
            if inspect_workbench_directory(conn, allow_missing=True):
                conn.execute('ROLLBACK')
                return {'migration': 'platform_workbench_directory_v1', 'applied': False}
            conn.execute('CREATE TABLE platform_conversation_directory ('
                'directory_cursor INTEGER PRIMARY KEY AUTOINCREMENT,'
                'conversation_id TEXT NOT NULL UNIQUE, owner_id TEXT NOT NULL, created_at REAL NOT NULL)')
            conn.execute('CREATE INDEX idx_workbench_platform_directory_owner_cursor '
                         'ON platform_conversation_directory(owner_id,directory_cursor)')
            conn.execute('CREATE INDEX idx_workbench_runs_owner_conversation_activity '
                         'ON runs(owner_id,conversation_id,updated_at DESC,run_id DESC)')
            conn.execute('CREATE TABLE workbench_schema_meta ('
                         'singleton INTEGER PRIMARY KEY CHECK(singleton=1), '
                         'schema_version INTEGER NOT NULL, minimum_reader_version INTEGER NOT NULL)')
            conn.execute('INSERT INTO workbench_schema_meta VALUES(1,1,1)')
            conn.execute('INSERT INTO platform_conversation_directory(conversation_id,owner_id,created_at) '
                         'SELECT conversation_id,owner_id,? FROM conversations ORDER BY rowid,conversation_id', (time.time(),))
            inspect_workbench_directory(conn)
            conn.execute('COMMIT')
            return {'migration': 'platform_workbench_directory_v1', 'applied': True}
        except PlatformRepositoryError:
            if conn is not None and conn.in_transaction: conn.execute('ROLLBACK')
            raise
        except (sqlite3.Error, OSError):
            if conn is not None and conn.in_transaction: conn.execute('ROLLBACK')
            raise PlatformRepositoryError('workbench_directory_schema') from None
        finally:
            if conn is not None: conn.close()

    def workbench_directory_ready(self):
        conn = None
        try:
            conn = self._connect()
            return inspect_workbench_directory(conn)
        finally:
            if conn is not None: conn.close()

    def list_workbench_conversations(self, owner_id, *, limit=50, snapshot_cursor=None, before_cursor=None):
        owner_id = validate_owner_id(owner_id)
        if type(limit) is not int or not 1 <= limit <= 100: raise PlatformRepositoryError('invalid_limit')
        for value in (snapshot_cursor, before_cursor):
            if value is not None and (type(value) is not int or not 0 <= value <= _MAX_CURSOR):
                raise PlatformRepositoryError('invalid_cursor')
        if before_cursor is not None and (before_cursor < 1 or snapshot_cursor is None or before_cursor > snapshot_cursor):
            raise PlatformRepositoryError('invalid_cursor')
        conn = None
        try:
            conn = self._connect(); conn.execute('BEGIN')
            inspect_workbench_directory(conn)
            high_water = conn.execute('SELECT COALESCE(MAX(directory_cursor),0) FROM platform_conversation_directory WHERE owner_id=?', (owner_id,)).fetchone()[0]
            snapshot = high_water if snapshot_cursor is None else snapshot_cursor
            if snapshot > high_water: raise PlatformRepositoryError('invalid_cursor')
            # Exactly limit candidate rows, no limit+1 sentinel. On a full last
            # page one extra empty continuation is valid and then terminates.
            # The owner/cursor index bounds the directory; no message table or
            # result text is read for a card or its display-only activity.
            generation_filter = ''
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='workflow_summary_generations'").fetchone():
                # Match the existing platform list's source-specific visibility
                # rule without adding workflow authorization to the workbench.
                generation_filter = (' AND NOT EXISTS (SELECT 1 FROM runs sr '
                    'JOIN workflow_summary_generations sg ON sg.owner_id=sr.owner_id AND sg.run_id=sr.run_id '
                    'WHERE sr.owner_id=c.owner_id AND sr.conversation_id=c.conversation_id)')
            rows = conn.execute(
                'WITH directory_page AS MATERIALIZED ('
                'SELECT directory_cursor,conversation_id,owner_id FROM platform_conversation_directory '
                'INDEXED BY idx_workbench_platform_directory_owner_cursor '
                'WHERE owner_id=? AND directory_cursor<=? AND (? IS NULL OR directory_cursor<?) '
                'ORDER BY directory_cursor DESC LIMIT ?) '
                'SELECT d.directory_cursor,c.conversation_id,substr(c.title,1,120) AS title,c.workspace_id,c.archived_at,'
                '(SELECT state FROM runs r WHERE r.owner_id=c.owner_id AND r.conversation_id=c.conversation_id ORDER BY r.updated_at DESC,r.run_id DESC LIMIT 1) AS latest_run_state,'
                '(SELECT updated_at FROM runs r WHERE r.owner_id=c.owner_id AND r.conversation_id=c.conversation_id ORDER BY r.updated_at DESC,r.run_id DESC LIMIT 1) AS latest_run_at '
                'FROM directory_page d LEFT JOIN conversations c '
                'ON c.conversation_id=d.conversation_id AND c.owner_id=d.owner_id ' + generation_filter +
                ' ORDER BY d.directory_cursor DESC', (owner_id, snapshot, before_cursor, before_cursor, limit)).fetchall()
            # Retained directory tombstones may be skipped, but may never
            # cause an unbounded scan beyond this 50/100-candidate page.
            items = [dict(row) for row in rows if row['conversation_id'] is not None]
            has_more = len(rows) == limit and bool(rows) and rows[-1]['directory_cursor'] > 1
            return {'items': items, 'snapshot_cursor': snapshot, 'has_more': has_more,
                    'next_before_cursor': rows[-1]['directory_cursor'] if has_more else None}
        except PlatformRepositoryError: raise
        except sqlite3.Error: raise PlatformRepositoryError('workbench_directory_unavailable') from None
        finally:
            if conn is not None: conn.close()

    def get_workbench_conversation(self, owner_id, conversation_id):
        owner_id = validate_owner_id(owner_id); conversation_id = validate_id(conversation_id, 'conversation_id')
        conn = None
        try:
            conn = self._connect()
            row = conn.execute('SELECT conversation_id FROM conversations WHERE owner_id=? AND conversation_id=?', (owner_id, conversation_id)).fetchone()
            return dict(row) if row else None
        except sqlite3.Error: raise PlatformRepositoryError('workbench_directory_unavailable') from None
        finally:
            if conn is not None: conn.close()
