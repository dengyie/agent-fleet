-- 003_phase2.sql: Phase 2 workflow, job steps, and artifact TTL additions

ALTER TABLE jobs ADD COLUMN execution_state TEXT NOT NULL DEFAULT 'pending';
ALTER TABLE jobs ADD COLUMN validation_state TEXT NOT NULL DEFAULT 'pending';
ALTER TABLE jobs ADD COLUMN acceptance_state TEXT NOT NULL DEFAULT 'pending';

ALTER TABLE job_steps ADD COLUMN step_key TEXT NOT NULL DEFAULT '';
ALTER TABLE job_steps ADD COLUMN node_id TEXT REFERENCES nodes(id) ON DELETE SET NULL;
ALTER TABLE job_steps ADD COLUMN engine TEXT NOT NULL DEFAULT '';
ALTER TABLE job_steps ADD COLUMN project TEXT NOT NULL DEFAULT '';
ALTER TABLE job_steps ADD COLUMN prompt TEXT NOT NULL DEFAULT '';
ALTER TABLE job_steps ADD COLUMN depends_on_json TEXT NOT NULL DEFAULT '[]';
ALTER TABLE job_steps ADD COLUMN artifact_ids_json TEXT NOT NULL DEFAULT '[]';

ALTER TABLE artifacts ADD COLUMN expires_at TEXT;

CREATE INDEX IF NOT EXISTS idx_job_steps_command ON job_steps(command_id);
CREATE INDEX IF NOT EXISTS idx_artifacts_sha256 ON artifacts(sha256);
CREATE INDEX IF NOT EXISTS idx_artifacts_expires ON artifacts(expires_at);
