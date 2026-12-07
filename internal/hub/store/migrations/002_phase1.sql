-- 002_phase1.sql: Phase 1 schema additions

ALTER TABLE sessions ADD COLUMN work_dir TEXT NOT NULL DEFAULT '';
CREATE UNIQUE INDEX IF NOT EXISTS idx_sessions_node_engine_native ON sessions(node_id, engine, native_id) WHERE native_id != '';
ALTER TABLE turn_results ADD COLUMN diff_patch TEXT NOT NULL DEFAULT '';
ALTER TABLE review_comments ADD COLUMN sent_queue_id TEXT NOT NULL DEFAULT '';
