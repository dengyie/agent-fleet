"""Additive session read indexes and the directory-cursor projection.

The authoritative position remains session_directory.directory_cursor. SQL
triggers maintain its nullable projection on sessions, including writes by a
rolled-back binary. Public DTOs never expose the projection column.
"""
from __future__ import annotations

import sqlite3


_INDEXES = {
    'idx_sessions_started': ('sessions', (('started_at', 1), ('session_id', 0))),
    'idx_sessions_machine_started': ('sessions', (('machine_id', 0), ('started_at', 1), ('session_id', 0))),
    'idx_sessions_machine_directory': ('sessions', (('machine_id', 0), ('directory_cursor', 1))),
}
_TRIGGERS = {
    'trg_session_directory_projection_insert':
        'AFTER INSERT ON session_directory BEGIN '
        'UPDATE sessions SET directory_cursor=NEW.directory_cursor WHERE session_id=NEW.session_id; END',
    'trg_session_directory_projection_update':
        'AFTER UPDATE ON session_directory BEGIN '
        'UPDATE sessions SET directory_cursor=NULL WHERE session_id=OLD.session_id; '
        'UPDATE sessions SET directory_cursor=NEW.directory_cursor WHERE session_id=NEW.session_id; END',
    'trg_session_directory_projection_delete':
        'AFTER DELETE ON session_directory BEGIN '
        'UPDATE sessions SET directory_cursor=NULL WHERE session_id=OLD.session_id; END',
}


def migrate_session_queries(conn, *, directory_created=False):
    """Run inside the caller's BEGIN IMMEDIATE; never commit independently."""
    marker = conn.execute("SELECT value FROM meta WHERE key='session_query_schema'").fetchone()
    if marker is not None and marker[0] != '1':
        raise sqlite3.DatabaseError('unsupported session query schema')
    columns = {row['name']: row for row in conn.execute('PRAGMA table_info(sessions)')}
    column = columns.get('directory_cursor')
    if column is None:
        if marker is not None:
            raise sqlite3.DatabaseError('missing session directory projection')
        conn.execute('ALTER TABLE sessions ADD COLUMN directory_cursor INTEGER')
    elif (column['type'].upper() != 'INTEGER' or column['notnull'] or column['pk']
          or column['dflt_value'] is not None):
        raise sqlite3.DatabaseError('invalid session directory projection')
    for name, body in _TRIGGERS.items():
        sql = f'CREATE TRIGGER {name} {body}'
        stored = conn.execute('SELECT sql FROM sqlite_master WHERE name=?', (name,)).fetchone()
        if stored is not None and stored[0] != sql:
            raise sqlite3.DatabaseError('invalid session directory trigger')
        if stored is None:
            conn.execute(sql)
    if marker is None or directory_created:
        # Earlier degraded/read-only operation may have left metadata without
        # a directory row. Repair once during adoption of this query schema;
        # already allocated immutable cursors must never be reassigned.
        conn.execute("INSERT OR IGNORE INTO session_directory(session_id) "
                     "SELECT session_id FROM sessions "
                     "ORDER BY COALESCE(updated_at,started_at,''),session_id")
        conn.execute('UPDATE sessions SET directory_cursor=(SELECT d.directory_cursor '
                     'FROM session_directory d WHERE d.session_id=sessions.session_id)')
    for name, (table, keys) in _INDEXES.items():
        order = ','.join(key + (' DESC' if desc else '') for key, desc in keys)
        conn.execute(f'CREATE INDEX IF NOT EXISTS {name} ON {table}({order})')
        actual = [(row['name'], row['desc']) for row in conn.execute(f'PRAGMA index_xinfo({name})')
                  if row['key']]
        metadata = next((row for row in conn.execute(f'PRAGMA index_list({table})')
                         if row['name'] == name), None)
        if actual != list(keys) or metadata is None or metadata['unique'] or metadata['partial']:
            raise sqlite3.DatabaseError('invalid session query index')
    conn.execute("INSERT OR IGNORE INTO meta(key,value) VALUES('session_query_schema','1')")
