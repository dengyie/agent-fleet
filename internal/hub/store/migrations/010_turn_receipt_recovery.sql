-- Durable turn receipt effects and at-least-once turn.completed delivery.
ALTER TABLE usage_ledger ADD COLUMN turn_id TEXT;
CREATE UNIQUE INDEX IF NOT EXISTS idx_usage_ledger_turn
    ON usage_ledger(turn_id) WHERE turn_id IS NOT NULL AND turn_id != '';

ALTER TABLE turn_results ADD COLUMN event_state TEXT NOT NULL DEFAULT 'published';
ALTER TABLE turn_results ADD COLUMN event_claimed_at TEXT;
CREATE INDEX IF NOT EXISTS idx_turn_results_pending_event
    ON turn_results(event_state, event_claimed_at) WHERE event_state != 'published';

CREATE TABLE IF NOT EXISTS pending_session_questions (
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    request_id TEXT NOT NULL,
    question_generation TEXT NOT NULL,
    question_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (session_id, request_id)
);
CREATE INDEX IF NOT EXISTS idx_pending_session_questions_session
    ON pending_session_questions(session_id, created_at, request_id);
