-- Observed native lifecycle is separate from Hub first-observation timestamps.
ALTER TABLE sessions ADD COLUMN client_version TEXT;
ALTER TABLE sessions ADD COLUMN native_started_at TEXT;
ALTER TABLE sessions ADD COLUMN native_ended_at TEXT;
ALTER TABLE sessions ADD COLUMN evidence_json TEXT NOT NULL DEFAULT '{}' CHECK(length(evidence_json) <= 4096);
ALTER TABLE sessions ADD COLUMN capture_quality TEXT NOT NULL DEFAULT 'unknown' CHECK(length(capture_quality) <= 32);
