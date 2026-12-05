"""Indexed, bounded transcript retention within the caller's transaction."""
from __future__ import annotations

from dataclasses import dataclass

# Exclude relative dates such as 'now': they must neither become old data nor
# make SQLite reject an expression index as non-deterministic. Explicit legacy
# dates and RFC3339 offsets still use the existing julianday interpretation.
TIMESTAMP = ("CASE WHEN upper(emitted_at) GLOB "
             "'[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]*' "
             "THEN julianday(upper(emitted_at)) END")
INDEX_NAME = 'idx_redacted_retention_time'
INDEX_SQL = f'CREATE INDEX {INDEX_NAME} ON redacted_events(session_id,{TIMESTAMP})'
SESSION_BATCH = 64


def initialize(conn):
    """One atomic, additive index upgrade; existing writers remain compatible."""
    conn.execute('BEGIN IMMEDIATE')
    try:
        previous = conn.execute('SELECT sql FROM sqlite_master WHERE name=?', (INDEX_NAME,)).fetchone()
        if previous is None:
            conn.execute(INDEX_SQL)
        elif previous[0] != INDEX_SQL:
            raise ValueError('transcript_retention_index_schema')
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


@dataclass(frozen=True)
class TranscriptRetentionBatch:
    deleted: int
    after_session: str | None
    touched_sessions: tuple[str, ...]
    has_more: bool


def prune_idle_sessions(conn, cutoff, tables, limit, after_session=None):
    """Seek at most 64 sessions and delete at most ``limit`` parent events.

    Eligibility and deletion share the caller's write lock. The result's scan
    boundary is usable only after commit; it is a scheduling hint, never an
    authorization to delete a session without checking its current activity.
    """
    if type(limit) is not int or limit < 1:
        raise ValueError('invalid_retention_limit')
    if not conn.in_transaction or not conn.execute('PRAGMA foreign_keys').fetchone()[0]:
        raise ValueError('transcript_retention_transaction')
    definition = conn.execute('SELECT sql FROM sqlite_master WHERE name=?', (INDEX_NAME,)).fetchone()
    if definition is None or definition[0] != INDEX_SQL:
        raise ValueError('transcript_retention_index_schema')
    limit = min(limit, 1000)
    cutoff_jd = cutoff / 86400.0 + 2440587.5
    deleted, touched = 0, []
    after = after_session
    for _ in range(SESSION_BATCH):
        row = conn.execute(
            'SELECT session_id FROM redacted_events '
            + ('WHERE session_id>? ' if after is not None else '')
            + 'ORDER BY session_id LIMIT 1', (after,) if after is not None else ()).fetchone()
        if row is None:
            return TranscriptRetentionBatch(deleted, None, tuple(touched), False)
        sid = row[0]
        if ('native_cache' in tables and conn.execute(
                'SELECT 1 FROM native_cache WHERE session_id=? LIMIT 1', (sid,)).fetchone()):
            after = sid
            continue
        # A single unknown timestamp protects the whole session. MAX would
        # silently ignore that row and could delete uncertain history.
        unknown = conn.execute(
            f'SELECT 1 FROM redacted_events INDEXED BY {INDEX_NAME} '
            f'WHERE session_id=? AND ({TIMESTAMP}) IS NULL LIMIT 1', (sid,)).fetchone()
        recent = conn.execute(
            f'SELECT 1 FROM redacted_events INDEXED BY {INDEX_NAME} '
            f'WHERE session_id=? AND ({TIMESTAMP})>=? LIMIT 1', (sid, cutoff_jd)).fetchone()
        if unknown or recent:
            after = sid
            continue
        remaining = limit - deleted
        events = conn.execute(
            'SELECT event_id FROM redacted_events WHERE session_id=? '
            'ORDER BY event_id LIMIT ?', (sid, remaining + 1)).fetchall()
        targets = [(sid, item[0]) for item in events[:remaining]]
        if 'raw_events' in tables:
            conn.executemany('DELETE FROM raw_events WHERE session_id=? AND event_id=?', targets)
        conn.executemany('DELETE FROM redacted_events WHERE session_id=? AND event_id=?', targets)
        deleted += len(targets)
        if targets:
            touched.append(sid)
        if len(events) <= remaining:
            after = sid
        # Otherwise retain the preceding boundary, so the partially deleted
        # session is rechecked first in the next transaction.
        if deleted >= limit:
            return TranscriptRetentionBatch(deleted, after, tuple(touched), True)
    return TranscriptRetentionBatch(deleted, after, tuple(touched), True)
