"""Remove only orphan cursor/ACK indexes proven present in a separate snapshot.

No transcript body, event, session, native file, or sqlite_sequence is deleted.
The caller retains the snapshot and supplies a private resumable state file.
"""
from __future__ import annotations

import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import time

from tools.runner_source import atomic_private_json

TABLES = {
    'redacted_event_order': ['cursor', 'session_id', 'event_id'],
    'delivery_receipts': ['session_id', 'machine_id', 'stream_id', 'sequence', 'event_id'],
}
PRIMARY_KEYS = {
    'redacted_event_order': ['cursor'],
    'delivery_receipts': ['session_id', 'sequence', 'machine_id', 'stream_id'],
    'redacted_events': ['session_id', 'event_id'],
}
TYPES = {
    'redacted_event_order': ['INTEGER', 'TEXT', 'TEXT'],
    'delivery_receipts': ['TEXT', 'TEXT', 'TEXT', 'INTEGER', 'TEXT'],
}


def _schema_markers(db, schema):
    versions = dict(db.execute(f"SELECT key,value FROM {schema}.meta "
                              "WHERE key IN ('schema_version','delivery_receipts_schema')"))
    if versions != {'schema_version': '2', 'delivery_receipts_schema': '1'}:
        raise ValueError('unsupported_repair_schema')
    return db.execute(f'PRAGMA {schema}.schema_version').fetchone()[0]


def _validate_schema(db, schema):
    version = _schema_markers(db, schema)
    for table, columns in TABLES.items():
        info = db.execute(f'PRAGMA {schema}.table_info({table})').fetchall()
        if ([r[1] for r in info] != columns or [r[2].upper() for r in info] != TYPES[table]
                or [r[3] for r in info] != ([0, 1, 1] if table == 'redacted_event_order' else [1] * 5)):
            raise ValueError('unsupported_repair_schema')
        if {tuple(r) for r in db.execute(f'PRAGMA {schema}.foreign_key_list({table})')} != {
                (0, 0, 'redacted_events', 'session_id', 'session_id', 'NO ACTION', 'CASCADE', 'NONE'),
                (0, 1, 'redacted_events', 'event_id', 'event_id', 'NO ACTION', 'CASCADE', 'NONE')}:
            raise ValueError('unsupported_repair_schema')
        if db.execute(f'SELECT 1 FROM {schema}.sqlite_master WHERE type=\'trigger\' AND tbl_name=? COLLATE NOCASE', (table,)).fetchone():
            raise ValueError('unsupported_repair_schema')
    for table, keys in PRIMARY_KEYS.items():
        info = db.execute(f'PRAGMA {schema}.table_info({table})').fetchall()
        if [r[1] for r in sorted(info, key=lambda r: r[5]) if r[5]] != keys:
            raise ValueError('unsupported_repair_schema')
    # Unexpected dependent tables could cascade-delete unique data. Inspect
    # only bounded schema metadata, never their contents.
    tables = db.execute(f'SELECT name FROM {schema}.sqlite_master WHERE type=\'table\' LIMIT 65').fetchall()
    if len(tables) > 64:
        raise ValueError('unsupported_repair_schema')
    for (name,) in tables:
        escaped = name.replace('"', '""')
        if any(row[2].lower() in TABLES for row in db.execute(f'PRAGMA {schema}.foreign_key_list("{escaped}")')):
            raise ValueError('unsupported_repair_schema')
    return version


def _snapshot_identity(path):
    for suffix in ('-wal', '-journal'):
        sidecar = path.with_name(path.name + suffix)
        if sidecar.exists() and sidecar.stat().st_size:
            raise ValueError('repair_snapshot_not_standalone')
    info = path.stat()
    return {key: getattr(info, 'st_' + key) for key in ('dev', 'ino', 'size', 'mtime_ns')}


def repair_indexes(database, backup, state_path, *, batch_size=1000, budget_s=30):
    database, backup, state_path = map(Path, (database, backup, state_path))
    if (database.is_symlink() or backup.is_symlink() or state_path.is_symlink()
            or not database.is_file() or not backup.is_file() or database.samefile(backup)
            or (state_path.exists() and
                (state_path.samefile(database) or state_path.samefile(backup)))):
        raise ValueError('invalid_repair_paths')
    database, backup = database.resolve(), backup.resolve()
    source_info = database.stat()
    identity = {'database': str(database), 'backup': str(backup),
                'database_file': [source_info.st_dev, source_info.st_ino],
                'backup_file': _snapshot_identity(backup)}
    if type(budget_s) not in (int, float) or not 0 < budget_s <= 60:
        raise ValueError('invalid_repair_budget')
    state = {'version': 1, **identity, 'order_after': 0, 'receipt_after': ['', 0, '', ''],
             'order_done': False, 'receipt_done': False, 'scanned': 0,
             'removed': {'redacted_event_order': 0, 'delivery_receipts': 0}}
    if state_path.exists():
        if state_path.stat().st_size > 16384:
            raise ValueError('invalid_repair_state')
        saved = json.loads(state_path.read_text(encoding='utf-8'))
        if (not isinstance(saved, dict) or saved.get('version') != 1
                or any(saved.get(k) != v for k, v in identity.items())
                or type(saved.get('order_after')) is not int or saved['order_after'] < 0
                or not isinstance(saved.get('receipt_after'), list) or len(saved['receipt_after']) != 4
                or any(not isinstance(saved['receipt_after'][i], str) for i in (0, 2, 3))
                or type(saved['receipt_after'][1]) is not int or saved['receipt_after'][1] < 0
                or type(saved.get('scanned')) is not int or saved['scanned'] < 0
                or not isinstance(saved.get('removed'), dict)
                or set(saved['removed']) != set(TABLES)
                or any(type(n) is not int or n < 0 for n in saved['removed'].values())
                or any(type(saved.get(k)) is not bool for k in ('order_done', 'receipt_done'))):
            raise ValueError('invalid_repair_state')
        state = saved
    batch_size = max(1, min(int(batch_size), 2000))
    start = time.monotonic()
    with closing(sqlite3.connect(database.as_uri() + '?mode=rw', uri=True, timeout=2, isolation_level=None)) as db:
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('PRAGMA cache_size=-32768')
        db.execute('ATTACH DATABASE ? AS recovery', (backup.as_uri() + '?mode=ro&immutable=1',))
        db.execute('BEGIN')
        try:
            schemas = {name: _validate_schema(db, name) for name in ('main', 'recovery')}
        finally:
            db.rollback()
        for table, done_key, after_key in (
                ('redacted_event_order', 'order_done', 'order_after'),
                ('delivery_receipts', 'receipt_done', 'receipt_after')):
            while not state[done_key] and time.monotonic() - start < budget_s:
                db.set_progress_handler(lambda: int(time.monotonic() - start >= budget_s), 10000)
                try:
                    if _snapshot_identity(backup) != identity['backup_file']:
                        raise ValueError('repair_snapshot_changed')
                    db.execute('BEGIN IMMEDIATE')
                    if any(_schema_markers(db, name) != version for name, version in schemas.items()):
                        raise ValueError('unsupported_repair_schema')
                    if table == 'redacted_event_order':
                        rows = db.execute('SELECT o.cursor,o.session_id,o.event_id,'
                            '(e.event_id IS NULL AND b.cursor IS NOT NULL) AS removable '
                            'FROM main.redacted_event_order o LEFT JOIN main.redacted_events e USING(session_id,event_id) '
                            'LEFT JOIN recovery.redacted_event_order b ON b.cursor=o.cursor '
                            'AND b.session_id=o.session_id AND b.event_id=o.event_id '
                            'WHERE o.cursor>? ORDER BY o.cursor LIMIT ?', (state[after_key], batch_size)).fetchall()
                        targets = [(r['cursor'], r['session_id'], r['event_id']) for r in rows if r['removable']]
                        db.executemany('DELETE FROM main.redacted_event_order WHERE cursor=? AND session_id=? AND event_id=? '
                            'AND NOT EXISTS(SELECT 1 FROM main.redacted_events e '
                            'WHERE e.session_id=redacted_event_order.session_id AND e.event_id=redacted_event_order.event_id)', targets)
                        next_after = rows[-1]['cursor'] if rows else state[after_key]
                    else:
                        rows = db.execute('SELECT d.session_id,d.sequence,d.machine_id,d.stream_id,d.event_id,'
                            '(e.event_id IS NULL AND b.event_id=d.event_id) AS removable '
                            'FROM main.delivery_receipts d LEFT JOIN main.redacted_events e USING(session_id,event_id) '
                            'LEFT JOIN recovery.delivery_receipts b ON b.session_id=d.session_id AND b.sequence=d.sequence '
                            'AND b.machine_id=d.machine_id AND b.stream_id=d.stream_id '
                            'WHERE (d.session_id,d.sequence,d.machine_id,d.stream_id)>(?,?,?,?) '
                            'ORDER BY d.session_id,d.sequence,d.machine_id,d.stream_id LIMIT ?',
                            (*state[after_key], batch_size)).fetchall()
                        targets = [(r['session_id'], r['sequence'], r['machine_id'], r['stream_id'], r['event_id']) for r in rows if r['removable']]
                        db.executemany('DELETE FROM main.delivery_receipts WHERE session_id=? AND sequence=? AND machine_id=? AND stream_id=? AND event_id=? '
                            'AND NOT EXISTS(SELECT 1 FROM main.redacted_events e WHERE e.session_id=delivery_receipts.session_id AND e.event_id=delivery_receipts.event_id)', targets)
                        next_after = [rows[-1][key] for key in ('session_id', 'sequence', 'machine_id', 'stream_id')] if rows else state[after_key]
                    db.commit()
                except sqlite3.OperationalError as exc:
                    db.set_progress_handler(None, 0)
                    db.rollback()
                    if time.monotonic() - start >= budget_s or 'locked' in str(exc).lower():
                        break
                    raise
                except BaseException:
                    db.set_progress_handler(None, 0)
                    db.rollback()
                    raise
                state[after_key] = next_after
                state[done_key] = len(rows) < batch_size
                state['scanned'] += len(rows)
                state['removed'][table] += len(targets)
                atomic_private_json(state_path, state)
                time.sleep(.01)  # Give normal ingestion writers a lock opportunity.
        db.set_progress_handler(None, 0)
    return {'complete': state['order_done'] and state['receipt_done'], 'scanned': state['scanned'],
            'removed': state['removed'], 'elapsed_s': round(time.monotonic() - start, 3),
            'transcript_bodies_deleted': 0, 'original_cursors_renumbered': 0}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', type=Path, required=True)
    parser.add_argument('--backup', type=Path, required=True)
    parser.add_argument('--state', type=Path, required=True)
    parser.add_argument('--apply', action='store_true', required=True)
    parser.add_argument('--budget', type=int, choices=range(1, 61), default=30)
    args = parser.parse_args(argv)
    try:
        result = repair_indexes(args.db, args.backup, args.state, budget_s=args.budget)
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError):
        print(json.dumps({'error': 'transcript_index_repair_unavailable'}))
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
