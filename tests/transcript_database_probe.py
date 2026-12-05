"""Synthetic transcript SQL work probe; never opens production/provider state.

Run: python3 tests/transcript_database_probe.py --events 30000
VM work is reported in 100-instruction increments, not production latency.
"""
from __future__ import annotations

import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from hub.infrastructure.transcript_repository import TranscriptRepository
from hub.infrastructure.transcript_retention import prune_idle_sessions
from tests.test_transcript_database_performance import NOW, RECENT, seed


def counter(conn, work):
    def progress():
        work[0] += 100
        return 0
    conn.set_progress_handler(progress, 100)


def measure(conn, callback):
    work = [0]
    counter(conn, work)
    try:
        callback()
    finally:
        conn.set_progress_handler(None, 0)
    return work[0]


def probe(root, events):
    repo = TranscriptRepository(root / 'synthetic.db')
    repo.init()
    seed(repo.db_path, 'active', events, RECENT, receipts=True)
    seed(repo.db_path, 'expired', 20)
    result = {'fixture_events': events + 20, 'vm_step_granularity': 100}
    with closing(repo._connect()) as conn:
        result['startup_previous_duplicate_scan'] = measure(conn, lambda: conn.execute(
            "SELECT 1 FROM redacted_events GROUP BY machine_id,session_id,COALESCE(stream_id,''),sequence "
            'HAVING COUNT(*)>1 LIMIT 1').fetchall())
    connect = repo._connect
    work = [0]

    def measured_connect():
        conn = connect()
        counter(conn, work)
        return conn

    repo._connect = measured_connect
    try:
        repo.init()
    finally:
        repo._connect = connect
    result['startup_current_complete_init'] = work[0]

    with closing(repo._connect()) as conn:
        def delete_batch():
            conn.execute('BEGIN IMMEDIATE')
            try:
                conn.executemany('DELETE FROM redacted_events WHERE session_id=? AND event_id=?',
                                 [('active', f'event_{i:08}') for i in range(10)])
            finally:
                conn.rollback()

        conn.execute('DROP INDEX idx_delivery_receipts_event')
        result['parent_delete_previous'] = measure(conn, delete_batch)
        repo._init_delivery_receipts(conn)
        result['parent_delete_current'] = measure(conn, delete_batch)
        cutoff = NOW - 30 * 86400

        def previous_retention():
            conn.execute('BEGIN IMMEDIATE')
            try:
                rows = conn.execute('SELECT rowid,session_id,event_id FROM redacted_events WHERE session_id IN ('
                    'SELECT session_id FROM redacted_events GROUP BY session_id '
                    'HAVING MAX(julianday(upper(emitted_at)))<?) '
                    'AND NOT EXISTS(SELECT 1 FROM native_cache n WHERE n.session_id=redacted_events.session_id) LIMIT 10',
                    (cutoff / 86400 + 2440587.5,)).fetchall()
                conn.executemany('DELETE FROM raw_events WHERE session_id=? AND event_id=?',
                                 [(row[1], row[2]) for row in rows])
                conn.executemany('DELETE FROM redacted_events WHERE rowid=?', [(row[0],) for row in rows])
            finally:
                conn.rollback()

        def current_retention():
            conn.execute('BEGIN IMMEDIATE')
            try:
                batch = prune_idle_sessions(conn, cutoff, {'native_cache', 'raw_events'}, 10)
                assert batch.deleted == 10
            finally:
                conn.rollback()

        result['retention_previous_batch'] = measure(conn, previous_retention)
        result['retention_current_batch'] = measure(conn, current_retention)
        try:
            result['new_index_bytes'] = dict(conn.execute(
                "SELECT name,SUM(pgsize) FROM dbstat WHERE name IN "
                "('idx_redacted_retention_time','idx_delivery_receipts_event') GROUP BY name"))
        except sqlite3.OperationalError:
            result['new_index_bytes'] = 'dbstat_unavailable'
        result['quick_check'] = conn.execute('PRAGMA quick_check').fetchone()[0]
        result['foreign_key_errors'] = len(conn.execute('PRAGMA foreign_key_check').fetchall())
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--events', type=int, default=30000)
    args = parser.parse_args()
    if not 1000 <= args.events <= 100000:
        parser.error('events must be 1000..100000')
    with tempfile.TemporaryDirectory(prefix='fleet-transcript-probe-') as root:
        print(json.dumps(probe(Path(root), args.events), indent=2))


if __name__ == '__main__':
    main()
