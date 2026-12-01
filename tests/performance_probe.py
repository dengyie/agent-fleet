"""Synthetic SQLite/query/heap probe; never opens production or provider state.

Run: python3 tests/performance_probe.py --sessions 100000 --events 10000
Timings describe this host, not a production capacity guarantee.
"""
from __future__ import annotations

import argparse
import gc
import json
import sqlite3
import statistics
import tempfile
import time
import tracemalloc
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from hub.infrastructure.session_repository import SessionRepository
from hub.infrastructure.transcript_repository import TranscriptRepository


def _median_ms(conn, sql, params):
    samples = []
    for _ in range(21):
        start = time.perf_counter()
        conn.execute(sql, params).fetchall()
        samples.append((time.perf_counter() - start) * 1000)
    return round(statistics.median(samples), 4)


def probe(root, *, sessions, events):
    repo = SessionRepository(root / 's.db')
    repo.init()
    old = ('SELECT s.* FROM session_directory d JOIN sessions s USING(session_id) '
           'WHERE d.directory_cursor<=? {before} AND s.machine_id=? '
           'ORDER BY d.directory_cursor DESC LIMIT ?')
    new = ('SELECT s.* FROM sessions s JOIN session_directory d USING(session_id) '
           'WHERE s.directory_cursor<=? {before} AND s.machine_id=? '
           'ORDER BY s.directory_cursor DESC LIMIT ?')
    seek = ('SELECT s.* FROM sessions s JOIN session_directory d USING(session_id) '
            'WHERE s.directory_cursor<? AND s.machine_id=? '
            'ORDER BY s.directory_cursor DESC LIMIT ?')
    result = {'sessions': sessions, 'events': events, 'queries': {}}
    with sqlite3.connect(repo.db_path) as conn:
        conn.executemany('INSERT INTO sessions(session_id,machine_id,started_at) VALUES(?,?,?)',
                         ((f's{i}', 'sparse' if i < 3 else f'm{i % 10}', '2026-01-01')
                          for i in range(sessions)))
        conn.execute('INSERT INTO session_directory(session_id) SELECT session_id FROM sessions ORDER BY rowid')
        for name, machine, sql, params in [
                ('dense', 'm0', old.format(before=''), (sessions, 'm0', 101)),
                ('sparse', 'sparse', old.format(before=''), (sessions, 'sparse', 101)),
                ('deep', 'm0', old.format(before='AND d.directory_cursor<?'),
                 (sessions, min(sessions, 1000), 'm0', 101))]:
            current_sql = seek if name == 'deep' else new.format(before='')
            current_params = ((min(sessions, 1000), machine, 101) if name == 'deep'
                              else (sessions, machine, 101))
            result['queries'][name] = {
                'previous_ms': _median_ms(conn, sql, params),
                'current_ms': _median_ms(conn, current_sql, current_params),
                'plan': [r[3] for r in conn.execute('EXPLAIN QUERY PLAN ' + current_sql,
                                                    current_params)],
            }
        result['integrity'] = conn.execute('PRAGMA quick_check').fetchone()[0]
        result['foreign_key_errors'] = len(conn.execute('PRAGMA foreign_key_check').fetchall())
    transcript = TranscriptRepository(root / 't.db')
    transcript.init()
    with sqlite3.connect(transcript.db_path) as conn:
        conn.executemany(
            'INSERT INTO redacted_events(session_id,event_id,sequence,kind,capture_quality,emitted_at,redacted_json) '
            "VALUES('s',?,?,'assistant_message','structured','2026-01-01',?)",
            ((f'e{i}', i, json.dumps({'payload': {'text': 'x' * 2048, 'is_complete': True}}))
             for i in range(1, events + 1)))
    cursor = count = pages = 0
    tracemalloc.start()
    start = time.perf_counter()
    try:
        while True:
            rows = transcript.read_redacted('s', after_cursor=cursor, limit=100)
            if not rows:
                break
            count += len(rows)
            pages += 1
            cursor = rows[-1]['cursor']
            del rows
        gc.collect()
        retained, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    result['paged_reads'] = {'count': count, 'pages': pages, 'retained_bytes': retained,
                             'peak_bytes': peak, 'elapsed_s': round(time.perf_counter() - start, 3)}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sessions', type=int, default=100000)
    parser.add_argument('--events', type=int, default=10000)
    args = parser.parse_args()
    if not 10 <= args.sessions <= 1000000 or not 1 <= args.events <= 100000:
        parser.error('sessions must be 10..1000000; events must be 1..100000')
    with tempfile.TemporaryDirectory(prefix='fleet-performance-') as root:
        print(json.dumps(probe(Path(root), sessions=args.sessions, events=args.events), indent=2))


if __name__ == '__main__':
    main()
