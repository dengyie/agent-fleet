"""Transactional payload cache index; original event/cursor/ack rows stay intact."""
from __future__ import annotations

import json
import time

from fleet_core.session.native_history import ERRORS, KINDS, payload_digest, locator
from hub.domain.session_ports import TranscriptError

CACHE_DAYS = 7
CACHE_EVENTS = 500
SESSION_BYTES = 8 << 20
TOTAL_BYTES = 2 << 30
FETCH_TTL_S = 300
BATCH = 200
_VERSION = '1'


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode('utf-8', 'backslashreplace').decode('utf-8')


def initialize(conn):
    """Add empty indexes atomically. Legacy payloads are deliberately not seeded."""
    conn.execute('BEGIN IMMEDIATE')
    try:
        version = conn.execute("SELECT value FROM meta WHERE key='native_cache_schema'").fetchone()
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE name IN ('native_cache','native_cache_totals') AND type='table'")}
        if (version is None and tables) or (version is not None and (version[0] != _VERSION or len(tables) != 2)):
            raise ValueError('native_cache_schema')
        conn.execute('CREATE TABLE IF NOT EXISTS native_cache ('
            'session_id TEXT NOT NULL,event_id TEXT NOT NULL,cursor INTEGER NOT NULL,cached_until REAL NOT NULL,pinned_until REAL NOT NULL DEFAULT 0,'
            'cached_bytes INTEGER NOT NULL CHECK(cached_bytes>=0),error TEXT NOT NULL DEFAULT \'\','
            'PRIMARY KEY(session_id,event_id),FOREIGN KEY(session_id,event_id) '
            'REFERENCES redacted_events(session_id,event_id) ON DELETE CASCADE) WITHOUT ROWID')
        conn.execute('CREATE TABLE IF NOT EXISTS native_cache_totals ('
            'session_id TEXT NOT NULL PRIMARY KEY,bytes INTEGER NOT NULL CHECK(bytes>=0),'
            'count INTEGER NOT NULL CHECK(count>=0))')
        schema = conn.execute('PRAGMA table_info(native_cache)').fetchall()
        if ([r[1] for r in schema] != ['session_id', 'event_id', 'cursor', 'cached_until', 'pinned_until', 'cached_bytes', 'error']
                or [r[2].upper() for r in schema] != ['TEXT', 'TEXT', 'INTEGER', 'REAL', 'REAL', 'INTEGER', 'TEXT']
                or [r[3] for r in schema] != [1, 1, 1, 1, 1, 1, 1]
                or [r[5] for r in schema] != [1, 2, 0, 0, 0, 0, 0]
                or {tuple(r) for r in conn.execute('PRAGMA foreign_key_list(native_cache)')} != {
                    (0, 0, 'redacted_events', 'session_id', 'session_id', 'NO ACTION', 'CASCADE', 'NONE'),
                    (0, 1, 'redacted_events', 'event_id', 'event_id', 'NO ACTION', 'CASCADE', 'NONE')}):
            raise ValueError('native_cache_schema')
        schema = conn.execute('PRAGMA table_info(native_cache_totals)').fetchall()
        if ([r[1] for r in schema] != ['session_id', 'bytes', 'count']
                or [r[2].upper() for r in schema] != ['TEXT', 'INTEGER', 'INTEGER']
                or [r[3] for r in schema] != [1, 1, 1]
                or [r[5] for r in schema] != [1, 0, 0]):
            raise ValueError('native_cache_schema')
        global_total = conn.execute("SELECT bytes,count FROM native_cache_totals WHERE session_id=''").fetchone()
        session_total = conn.execute("SELECT COALESCE(SUM(bytes),0),COALESCE(SUM(count),0) FROM native_cache_totals WHERE session_id<>''").fetchone()
        if global_total is not None and tuple(global_total) != tuple(session_total):
            raise ValueError('native_cache_counter')
        if global_total is None and conn.execute('SELECT 1 FROM native_cache LIMIT 1').fetchone():
            raise ValueError('native_cache_counter')
        for name, columns in (('idx_native_cache_expiry', 'cached_until,session_id,event_id'),
                              ('idx_native_cache_session', 'session_id,cursor'),
                              ('idx_native_cache_cursor', 'cursor')):
            sql = f'CREATE INDEX {name} ON native_cache({columns}) WHERE cached_bytes>0'
            existing = conn.execute('SELECT sql FROM sqlite_master WHERE type=\'index\' AND name=?', (name,)).fetchone()
            if existing is None:
                if version is not None:
                    raise ValueError('native_cache_schema')
                conn.execute(sql)
            elif existing[0] != sql:
                raise ValueError('native_cache_schema')
        for operation, old, new in (('insert', False, True), ('delete', True, False), ('update', True, True)):
            body = ''
            if old:
                body += 'UPDATE native_cache_totals SET bytes=bytes-OLD.cached_bytes,count=count-(OLD.cached_bytes>0) WHERE session_id IN (OLD.session_id,\'\');'
            if new:
                body += 'INSERT OR IGNORE INTO native_cache_totals VALUES(NEW.session_id,0,0); INSERT OR IGNORE INTO native_cache_totals VALUES(\'\',0,0);'
                body += 'UPDATE native_cache_totals SET bytes=bytes+NEW.cached_bytes,count=count+(NEW.cached_bytes>0) WHERE session_id IN (NEW.session_id,\'\');'
            sql = f'CREATE TRIGGER native_cache_{operation} AFTER {operation.upper()} ON native_cache BEGIN {body} END'
            previous = conn.execute('SELECT sql FROM sqlite_master WHERE type=\'trigger\' AND name=?', ('native_cache_' + operation,)).fetchone()
            if previous is None:
                if version is not None:
                    raise ValueError('native_cache_schema')
                conn.execute(sql)
            elif previous[0] != sql:
                raise ValueError('native_cache_schema')
        if version is None:
            conn.execute("INSERT INTO meta VALUES('native_cache_schema',?)", (_VERSION,))
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


def record(conn, event):
    ref = event.get('native_ref')
    if ref is None:
        return
    ref = locator(ref)
    if event['kind'] not in KINDS or payload_digest(event['kind'], event.get('payload', {})) != ref['payload_hash']:
        # A second redaction layer or state-dependent projection may differ.
        # Such content stays in the Hub rather than acquiring a false locator.
        return
    size = len(_json(event.get('payload', {})).encode('utf-8'))
    cursor = conn.execute('SELECT cursor FROM redacted_event_order WHERE session_id=? AND event_id=?',
                          (event['session_id'], event['event_id'])).fetchone()[0]
    conn.execute('INSERT INTO native_cache(session_id,event_id,cursor,cached_until,cached_bytes) VALUES(?,?,?,?,?)',
                 (event['session_id'], event['event_id'], cursor, time.time() + CACHE_DAYS * 86400, size))


def evict(conn, *, now=None, keep_events=CACHE_EVENTS, session_bytes=SESSION_BYTES, total_bytes=TOTAL_BYTES, limit=BATCH):
    """One bounded transaction. No payload/content scan, VACUUM, or cursor delete."""
    now = time.time() if now is None else now
    limit = max(1, min(int(limit), BATCH))
    conn.execute('BEGIN IMMEDIATE')
    try:
        targets = [(r[0], r[1]) for r in conn.execute('SELECT session_id,event_id FROM native_cache WHERE cached_bytes>0 AND error=\'\' AND cached_until<? ORDER BY cached_until LIMIT ?', (now, limit))]
        if len(targets) < limit:
            total = conn.execute("SELECT bytes FROM native_cache_totals WHERE session_id=''").fetchone()
            if total and total[0] > total_bytes:
                targets.extend((r[0], r[1]) for r in conn.execute('SELECT session_id,event_id FROM native_cache WHERE cached_bytes>0 AND error=\'\' AND pinned_until<=? ORDER BY cursor LIMIT ?', (now, limit)))
            else:
                # The counter table is proportional to sessions, never blobs.
                sessions = conn.execute("SELECT session_id, count FROM native_cache_totals WHERE session_id<>'' AND (count>? OR bytes>?) LIMIT 16", (keep_events, session_bytes)).fetchall()
                for session in sessions:
                    targets.extend((r[0], r[1]) for r in conn.execute('SELECT session_id,event_id FROM native_cache WHERE session_id=? AND cached_bytes>0 AND error=\'\' AND pinned_until<=? ORDER BY cursor LIMIT ?', (session[0], now, min(limit, max(1, session[1] - keep_events)))))
                    if len(targets) >= limit:
                        break
        count = 0
        for sid, eid in list(dict.fromkeys(targets))[:limit]:
            row = conn.execute('SELECT redacted_json FROM redacted_events WHERE session_id=? AND event_id=?', (sid, eid)).fetchone()
            event = json.loads(row[0])
            reference = locator(event['native_ref'])
            if payload_digest(event['kind'], event.get('payload', {})) != reference['payload_hash']:
                raise ValueError('native_cache_corrupt')
            event.pop('payload', None)
            event['content_state'] = 'on_node'
            conn.execute('UPDATE redacted_events SET redacted_json=? WHERE session_id=? AND event_id=?', (_json(event), sid, eid))
            conn.execute('UPDATE native_cache SET cached_bytes=0,error=\'\' WHERE session_id=? AND event_id=?', (sid, eid))
            conn.execute('DELETE FROM raw_events WHERE session_id=? AND event_id=?', (sid, eid))
            count += 1
        conn.commit()
        return count
    except BaseException:
        conn.rollback()
        raise


def restore(conn, session_id, items):
    from fleet_core.session.native_history import MAX_ITEMS, MAX_REPLY_BYTES
    if not isinstance(items, list) or len(items) > MAX_ITEMS or len(_json(items).encode()) > MAX_REPLY_BYTES:
        raise TranscriptError('invalid_history_report')
    conn.execute('BEGIN IMMEDIATE')
    try:
        count, seen = 0, set()
        for item in items:
            if not isinstance(item, dict) or set(item) not in ({'event_id', 'error'}, {'event_id', 'kind', 'payload'}):
                raise TranscriptError('invalid_history_report')
            eid = item['event_id']
            if not isinstance(eid, str) or eid in seen:
                raise TranscriptError('invalid_history_report')
            seen.add(eid)
            row = conn.execute('SELECT e.redacted_json FROM native_cache n JOIN redacted_events e USING(session_id,event_id) WHERE n.session_id=? AND n.event_id=?', (session_id, eid)).fetchone()
            if row is None:
                raise TranscriptError('invalid_history_report')
            event = json.loads(row[0])
            if 'error' in item:
                if not isinstance(item['error'], str) or item['error'] not in ERRORS:
                    raise TranscriptError('invalid_history_report')
                conn.execute('UPDATE native_cache SET error=? WHERE session_id=? AND event_id=?', (item['error'], session_id, eid))
                continue
            if item['kind'] != event['kind'] or payload_digest(item['kind'], item['payload']) != event['native_ref']['payload_hash']:
                raise TranscriptError('history_content_mismatch')
            event['payload'] = item['payload']
            event.pop('content_state', None)
            conn.execute('UPDATE redacted_events SET redacted_json=? WHERE session_id=? AND event_id=?', (_json(event), session_id, eid))
            conn.execute('UPDATE native_cache SET cached_until=?,pinned_until=?,cached_bytes=?,error=\'\' WHERE session_id=? AND event_id=?',
                         (time.time() + FETCH_TTL_S, time.time() + FETCH_TTL_S, len(_json(item['payload']).encode()), session_id, eid))
            count += 1
        conn.commit()
        return count
    except BaseException:
        conn.rollback()
        raise


def backfill_page(conn, session_id, after_cursor, matches):
    """Bind legacy payloads by exact digest, without merging identities.

    At most 64 ingestion rows are examined per request, including already
    indexed rows and metadata. A sparse/empty result still advances the scan.
    """
    if type(after_cursor) is not int or not 0 <= after_cursor < 2**63 or not isinstance(matches, list) or len(matches) > 64:
        raise TranscriptError('invalid_history_index')
    conn.execute('BEGIN IMMEDIATE')
    try:
        for item in matches:
            if not isinstance(item, dict) or set(item) != {'event_id', 'ref'} or not isinstance(item['event_id'], str) or not 1 <= len(item['event_id']) <= 256:
                raise TranscriptError('invalid_history_index')
            try:
                ref = locator(item['ref'])
            except ValueError:
                raise TranscriptError('invalid_history_index') from None
            row = conn.execute('SELECT redacted_json FROM redacted_events WHERE session_id=? AND event_id=?', (session_id, item['event_id'])).fetchone()
            if row is None:
                continue  # ordinary retention may have removed it meanwhile
            existing = conn.execute('SELECT 1 FROM native_cache WHERE session_id=? AND event_id=?', (session_id, item['event_id'])).fetchone()
            if existing:
                continue
            event = json.loads(row[0])
            if event['kind'] not in KINDS or payload_digest(event['kind'], event.get('payload', {})) != ref['payload_hash']:
                raise TranscriptError('history_content_mismatch')
            event['native_ref'] = ref
            conn.execute('UPDATE redacted_events SET redacted_json=? WHERE session_id=? AND event_id=?', (_json(event), session_id, item['event_id']))
            record(conn, event)
        rows = conn.execute('SELECT o.cursor,e.event_id,e.kind,e.redacted_json,n.event_id AS indexed '
            'FROM redacted_event_order o JOIN redacted_events e USING(session_id,event_id) '
            'LEFT JOIN native_cache n ON n.session_id=e.session_id AND n.event_id=e.event_id '
            'WHERE o.session_id=? AND o.cursor>? ORDER BY o.cursor LIMIT 65', (session_id, after_cursor)).fetchall()
        selected, result = rows[:64], []
        for row in selected:
            if row['indexed'] is not None or row['kind'] not in KINDS:
                continue
            event = json.loads(row['redacted_json'])
            if 'payload' not in event:
                continue
            result.append({'event_id': row['event_id'], 'payload_hash': payload_digest(row['kind'], event['payload'])})
        conn.commit()
        return {'items': result, 'next_cursor': str(selected[-1]['cursor'] if selected else after_cursor),
                'has_more': len(rows) > 64}
    except BaseException:
        conn.rollback()
        raise
