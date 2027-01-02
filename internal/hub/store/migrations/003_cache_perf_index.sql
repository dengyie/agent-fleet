CREATE INDEX IF NOT EXISTS idx_cached_session_seq ON cached_events(session_id, seq DESC);
