"""Bounded, resumable legacy locator backfill. Local index contains no text."""
from __future__ import annotations

import json
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from tools.runner_source import atomic_private_json
from tools.session.capture.native_jsonl import tailer
from tools.session.native_history import references

MAX_INDEX_BYTES = 64 << 20
MAX_NODE_INDEX_BYTES = 128 << 20


def backfill(capture, family, path, source, send, *, budget_s=1):
    """One scan slice, then bounded Hub digest pages; never rewind capture ack."""
    record = json.loads(capture.record.read_text(encoding='utf-8'))
    if record.get('native_history_indexed') is True or source is None:
        return
    deadline = time.monotonic() + budget_s
    index_path = capture.root / (capture.session_id + '.history-index.db')
    if index_path.is_symlink():
        raise ValueError('native_history_index_unavailable')
    other_bytes = sum(candidate.stat().st_size for candidate in capture.root.glob('*.history-index.db')
                      if candidate != index_path and not candidate.is_symlink())
    allowance = min(MAX_INDEX_BYTES, MAX_NODE_INDEX_BYTES - other_bytes)
    if allowance < 4096 or (index_path.exists() and index_path.stat().st_size > allowance):
        raise ValueError('native_history_index_budget')
    with closing(sqlite3.connect(index_path, timeout=1)) as db, db:
        os.chmod(index_path, 0o600)
        db.execute('PRAGMA journal_mode=DELETE')
        db.execute('PRAGMA cache_size=-1024')
        page_size = db.execute('PRAGMA page_size').fetchone()[0]
        db.execute('PRAGMA max_page_count=' + str(allowance // page_size))
        db.execute('CREATE TABLE IF NOT EXISTS refs(digest TEXT PRIMARY KEY,ref TEXT NOT NULL) WITHOUT ROWID')
        db.execute('CREATE TABLE IF NOT EXISTS progress(key TEXT PRIMARY KEY,value TEXT NOT NULL)')
        state = dict(db.execute('SELECT key,value FROM progress'))
        offset = int(state.get('offset', '0'))
        scan = tailer(str(path), max_line_bytes=16 << 20)
        scan.offset = offset
        if path.stat().st_size < offset:
            raise ValueError('native_source_changed')
        entries = scan.read_entries()
        if scan.last_error not in {None, 'nlj_oversized_line'}:
            raise ValueError('native_history_unavailable')
        for (raw, end), (start, length) in zip(entries, scan.entry_ranges):
            refs = references(raw, family, source, start, length)
            db.executemany('INSERT OR IGNORE INTO refs VALUES(?,?)',
                [(key, json.dumps(ref, separators=(',', ':'))) for key, ref in refs.items()])
            offset = end
            if time.monotonic() >= deadline:
                break
        else:
            offset = scan.offset
        db.execute("INSERT OR REPLACE INTO progress VALUES('offset',?)", (str(offset),))
        db.commit()
        # Bound index growth as well as individual file reads. Hitting the cap
        # keeps legacy Hub content intact; it never implies a successful scan.
        if db.execute('PRAGMA page_count').fetchone()[0] * db.execute('PRAGMA page_size').fetchone()[0] > MAX_INDEX_BYTES:
            raise ValueError('native_history_index_budget')
        if offset < path.stat().st_size:
            return
        cursor = int(state.get('hub_cursor', '0'))
        pending = json.loads(state.get('pending', '[]'))
        while time.monotonic() < deadline:
            status, page = send(capture.cfg, '/api/runner-native-history/index', {
                'session_id': capture.session_id, 'after_cursor': cursor, 'matches': pending})
            if status != 200 or not isinstance(page, dict) or not isinstance(page.get('items'), list):
                return
            next_cursor = int(page['next_cursor'])
            if next_cursor < cursor or len(page['items']) > 64:
                raise ValueError('native_history_index_unavailable')
            matches = []
            for item in page['items']:
                row = db.execute('SELECT ref FROM refs WHERE digest=?', (item['payload_hash'],)).fetchone()
                if row:
                    matches.append({'event_id': item['event_id'], 'ref': json.loads(row[0])})
            cursor, pending = next_cursor, matches
            # The match batch is persisted BEFORE the page checkpoint, in the
            # same transaction. Response loss simply replays exact bindings.
            db.executemany('INSERT OR REPLACE INTO progress VALUES(?,?)',
                           [('hub_cursor', str(cursor)), ('pending', json.dumps(pending))])
            db.commit()
            if not page['has_more'] and not pending:
                record = json.loads(capture.record.read_text(encoding='utf-8'))
                record['native_history_indexed'] = True
                atomic_private_json(capture.record, record)
                break
    if record.get('native_history_indexed') is True:
        # This exact private file contains only regenerable locator hashes;
        # source files, spool/ack state and Hub payloads are not removed.
        index_path.unlink()


def pending(record_path):
    try:
        data = json.loads(Path(record_path).read_text(encoding='utf-8'))
        return data.get('native_history') is not None and data.get('native_history_indexed') is not True
    except (OSError, ValueError):
        return True
