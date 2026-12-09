-- 006_v65_t3_turn_timeline.sql: v6.5 immutable per-turn timeline fields and command idempotency index

ALTER TABLE turn_results ADD COLUMN native_turn_id TEXT NOT NULL DEFAULT '';
ALTER TABLE turn_results ADD COLUMN model TEXT NOT NULL DEFAULT '';
ALTER TABLE turn_results ADD COLUMN account_slot INTEGER NOT NULL DEFAULT 0;
ALTER TABLE turn_results ADD COLUMN capture_state TEXT NOT NULL DEFAULT 'unknown';
ALTER TABLE turn_results ADD COLUMN plan_json TEXT NOT NULL DEFAULT '[]';
ALTER TABLE turn_results ADD COLUMN test_summary_json TEXT NOT NULL DEFAULT '{}';
ALTER TABLE turn_results ADD COLUMN subagents_json TEXT NOT NULL DEFAULT '[]';

CREATE UNIQUE INDEX IF NOT EXISTS idx_turn_results_session_command
    ON turn_results(session_id, command_id)
    WHERE command_id IS NOT NULL AND command_id != '';
