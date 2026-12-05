"""Bounded, content-free inspection of an existing transcript SQLite file.

No repository initialization, migrations, checkpoints, deletions or VACUUM.
CLI inspection runs in a child process so the wall-time budget also bounds
SQLite virtual-table/filesystem work that a SQL progress handler cannot stop.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import time

KINDS = frozenset({
    'source_record', 'user_message', 'assistant_message', 'thinking',
    'reasoning', 'tool_call', 'tool_result', 'session_metadata', 'session_start',
    'session_end', 'agent_state_changed', 'capture_gap', 'capture_quality_changed',
    'interaction_request', 'interaction_response', 'capabilities',
})
MAX_SAMPLE_BYTES = 4 * 1024 * 1024
MAX_RECORD_BYTES = 64 * 1024


def inspect_storage(db_path, *, sample_rows=500, timeout_s=10):
    """Return approximate sample metrics, never private IDs or content."""
    if type(sample_rows) is not int or not 1 <= sample_rows <= 1000:
        raise ValueError('invalid_sample_rows')
    path = Path(db_path).resolve(strict=True)
    if not path.is_file():
        raise ValueError('invalid_database')
    deadline = time.monotonic() + timeout_s
    conn = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=1)
    try:
        conn.execute('PRAGMA query_only=ON')
        conn.execute('PRAGMA cache_size=-2048')
        conn.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
        page_size = conn.execute('PRAGMA page_size').fetchone()[0]
        pages = conn.execute('PRAGMA page_count').fetchone()[0]
        free_pages = conn.execute('PRAGMA freelist_count').fetchone()[0]
        report = {
            'schema_version': 1, 'read_only': True,
            'db_bytes': path.stat().st_size, 'logical_bytes': pages * page_size,
            'reusable_bytes': free_pages * page_size,
            'auto_vacuum': conn.execute('PRAGMA auto_vacuum').fetchone()[0],
            'sidecar_bytes': {}, 'raw_payload_bytes': None,
            'sample': {'rows': 0, 'bytes': 0, 'complete': False, 'kinds': {},
                       'utf8_compact_bytes': 0, 'reencoded_rows': 0,
                       'reencoded_original_bytes': 0},
        }
        for suffix in ('-wal', '-shm'):
            try:
                report['sidecar_bytes'][suffix[1:]] = Path(str(path) + suffix).stat().st_size
            except FileNotFoundError:
                report['sidecar_bytes'][suffix[1:]] = 0
        tables = {row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' LIMIT 100")}
        if 'redacted_events' not in tables:
            raise ValueError('unsupported_database')
        if 'raw_bytes' in tables:
            report['raw_payload_bytes'] = conn.execute(
                'SELECT COALESCE(SUM(total),0) FROM raw_bytes').fetchone()[0]
        # Separate MIN/MAX queries use the rowid extremum optimization. A
        # combined MIN(rowid), MAX(rowid) aggregate scans the entire table.
        first = conn.execute('SELECT rowid FROM redacted_events ORDER BY rowid LIMIT 1').fetchone()
        last = conn.execute('SELECT rowid FROM redacted_events ORDER BY rowid DESC LIMIT 1').fetchone()
        if first is None:
            report['sample']['complete'] = True
            return report
        anchors = sorted({first[0] + (last[0] - first[0]) * i // 4 for i in range(5)})
        seen = set()
        sample = report['sample']
        per_anchor = max(1, sample_rows // len(anchors))
        for anchor in anchors:
            if time.monotonic() >= deadline:
                break
            rows = conn.execute(
                'SELECT rowid,kind,substr(CAST(redacted_json AS BLOB),1,?) '
                'FROM redacted_events WHERE rowid>=? ORDER BY rowid LIMIT ?',
                (MAX_RECORD_BYTES + 1, anchor, per_anchor))
            for rowid, kind, data in rows:
                if rowid in seen:
                    continue
                if sample['rows'] == sample_rows:
                    sample['complete'] = True
                    return report
                if sample['bytes'] + len(data) > MAX_SAMPLE_BYTES or time.monotonic() >= deadline:
                    return report
                seen.add(rowid)
                sample['rows'] += 1
                sample['bytes'] += len(data)
                kind = kind if kind in KINDS else 'other'
                stats = sample['kinds'].setdefault(kind, {'rows': 0, 'bytes': 0, 'clipped_rows': 0})
                stats['rows'] += 1
                stats['bytes'] += len(data)
                if len(data) > MAX_RECORD_BYTES:
                    stats['clipped_rows'] += 1
                    continue
                try:
                    value = json.loads(data)
                    encoded = json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode(
                        'utf-8', 'backslashreplace')
                except (ValueError, UnicodeError, RecursionError):
                    continue
                sample['utf8_compact_bytes'] += len(encoded)
                sample['reencoded_rows'] += 1
                sample['reencoded_original_bytes'] += len(data)
        else:
            sample['complete'] = True
        return report
    finally:
        conn.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', required=True, type=Path)
    parser.add_argument('--sample-rows', type=int, default=500, choices=range(1, 1001), metavar='1..1000')
    parser.add_argument('--timeout', type=int, default=15, choices=range(1, 61), metavar='1..60')
    parser.add_argument('--worker', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.worker:
        try:
            result = inspect_storage(args.db, sample_rows=args.sample_rows, timeout_s=args.timeout)
        except (OSError, ValueError, sqlite3.Error):
            print(json.dumps({'error': 'storage_report_unavailable', 'read_only': True}))
            return 1
        print(json.dumps(result, sort_keys=True))
        return 0
    try:
        from fleet_core.process.local_process import run
        child = run(
            [sys.executable, str(Path(__file__).resolve()), '--worker', '--db', str(args.db),
             '--sample-rows', str(args.sample_rows), '--timeout', str(args.timeout)],
            capture_output=True, timeout=args.timeout, check=False)
    except subprocess.TimeoutExpired:
        print(json.dumps({'error': 'storage_report_timeout', 'read_only': True}))
        return 1
    except OSError:
        print(json.dumps({'error': 'storage_report_unavailable', 'read_only': True}))
        return 1
    # Never forward child stderr or unexpected output containing host paths.
    if child.returncode not in (0, 1) or not child.stdout or len(child.stdout) > 16384:
        print(json.dumps({'error': 'storage_report_unavailable', 'read_only': True}))
        return 1
    print(child.stdout.decode('utf-8').strip())
    return child.returncode


if __name__ == '__main__':
    raise SystemExit(main())
