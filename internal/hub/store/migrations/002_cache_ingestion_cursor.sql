-- Rebuild the bounded transcript projection around a Hub-owned append cursor.
DROP TRIGGER IF EXISTS cached_events_ai;
DROP TRIGGER IF EXISTS cached_events_ad;
DROP TRIGGER IF EXISTS cached_events_au;
DROP TABLE IF EXISTS cached_events_fts;
DROP INDEX IF EXISTS idx_cached_session_seq;
DROP INDEX IF EXISTS idx_cached_at;
ALTER TABLE cached_events RENAME TO cached_events_v1;

CREATE TABLE cached_events (
    hub_cursor INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT NOT NULL DEFAULT '',
    session_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    kind TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    text_preview TEXT NOT NULL DEFAULT '',
    emitted_at TEXT NOT NULL,
    cached_at INTEGER NOT NULL,
    capture_class TEXT NOT NULL DEFAULT 'live' CHECK (capture_class IN ('live', 'tail_seed', 'history')),
    ingestion_key TEXT
);

INSERT INTO cached_events(event_id, session_id, seq, kind, payload_json, text_preview, emitted_at, cached_at, capture_class)
SELECT event_id, session_id, seq, kind, payload_json, text_preview, emitted_at, cached_at, 'live'
FROM cached_events_v1
ORDER BY cached_at ASC, session_id ASC, seq ASC, event_id ASC;
DROP TABLE cached_events_v1;

CREATE INDEX idx_cached_session_hub_cursor ON cached_events(session_id, hub_cursor DESC);
CREATE INDEX idx_cached_session_class_cursor ON cached_events(session_id, capture_class, hub_cursor DESC);
CREATE INDEX idx_cached_at ON cached_events(cached_at);
CREATE UNIQUE INDEX idx_cached_ingestion_key ON cached_events(session_id, ingestion_key) WHERE ingestion_key IS NOT NULL;

CREATE VIRTUAL TABLE cached_events_fts USING fts5(
    session_id UNINDEXED,
    event_id UNINDEXED,
    text_preview,
    content='cached_events',
    content_rowid='hub_cursor'
);
CREATE TRIGGER cached_events_ai AFTER INSERT ON cached_events BEGIN
    INSERT INTO cached_events_fts(rowid, session_id, event_id, text_preview)
    VALUES (new.hub_cursor, new.session_id, new.event_id, new.text_preview);
END;
CREATE TRIGGER cached_events_ad AFTER DELETE ON cached_events BEGIN
    INSERT INTO cached_events_fts(cached_events_fts, rowid, session_id, event_id, text_preview)
    VALUES ('delete', old.hub_cursor, old.session_id, old.event_id, old.text_preview);
END;
CREATE TRIGGER cached_events_au AFTER UPDATE ON cached_events BEGIN
    INSERT INTO cached_events_fts(cached_events_fts, rowid, session_id, event_id, text_preview)
    VALUES ('delete', old.hub_cursor, old.session_id, old.event_id, old.text_preview);
    INSERT INTO cached_events_fts(rowid, session_id, event_id, text_preview)
    VALUES (new.hub_cursor, new.session_id, new.event_id, new.text_preview);
END;
INSERT INTO cached_events_fts(cached_events_fts) VALUES ('rebuild');

CREATE TABLE cache_metadata (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    cursor_generation TEXT NOT NULL
);
INSERT INTO cache_metadata(id, cursor_generation) VALUES (1, 'cache-v2-initial');
