-- 005_v64_session_archive.sql: Session archival support
ALTER TABLE sessions ADD COLUMN archived INTEGER NOT NULL DEFAULT 0;
ALTER TABLE sessions ADD COLUMN archived_at TEXT;
CREATE INDEX IF NOT EXISTS idx_sessions_archived ON sessions(archived, updated_at);
