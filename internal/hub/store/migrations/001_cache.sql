-- 001_cache.sql: Disposable transcript_cache.db schema

CREATE TABLE IF NOT EXISTS cached_events (
    event_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    kind TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    text_preview TEXT NOT NULL DEFAULT '',
    emitted_at TEXT NOT NULL,
    cached_at INTEGER NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_cached_session_seq ON cached_events(session_id, seq);
CREATE INDEX IF NOT EXISTS idx_cached_at ON cached_events(cached_at);

CREATE VIRTUAL TABLE IF NOT EXISTS cached_events_fts USING fts5(
    session_id UNINDEXED,
    event_id UNINDEXED,
    text_preview,
    content='cached_events',
    content_rowid='rowid'
);

CREATE TRIGGER IF NOT EXISTS cached_events_ai AFTER INSERT ON cached_events BEGIN
    INSERT INTO cached_events_fts(rowid, session_id, event_id, text_preview)
    VALUES (new.rowid, new.session_id, new.event_id, new.text_preview);
END;

CREATE TRIGGER IF NOT EXISTS cached_events_ad AFTER DELETE ON cached_events BEGIN
    INSERT INTO cached_events_fts(cached_events_fts, rowid, session_id, event_id, text_preview)
    VALUES ('delete', old.rowid, old.session_id, old.event_id, old.text_preview);
END;

CREATE TRIGGER IF NOT EXISTS cached_events_au AFTER UPDATE ON cached_events BEGIN
    INSERT INTO cached_events_fts(cached_events_fts, rowid, session_id, event_id, text_preview)
    VALUES ('delete', old.rowid, old.session_id, old.event_id, old.text_preview);
    INSERT INTO cached_events_fts(rowid, session_id, event_id, text_preview)
    VALUES (new.rowid, new.session_id, new.event_id, new.text_preview);
END;
