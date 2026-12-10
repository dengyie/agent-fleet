-- Durable idempotency bindings for ordinary native session user turns.
-- The request body is deliberately not duplicated here; it remains on the
-- already accepted command or prompt_queue row.
CREATE TABLE IF NOT EXISTS session_message_operations (
    operation_id TEXT PRIMARY KEY,
    token_hash TEXT NOT NULL UNIQUE,
    operator_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    operation_kind TEXT NOT NULL,
    request_digest TEXT NOT NULL,
    execution_options_json TEXT NOT NULL DEFAULT '{}',
    receipt_state TEXT NOT NULL,
    command_id TEXT,
    queue_item_id TEXT,
    projection_pending INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_session_message_operations_session_created
    ON session_message_operations(session_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_session_message_operations_pending_projection
    ON session_message_operations(created_at, operation_id) WHERE projection_pending = 1;
CREATE UNIQUE INDEX IF NOT EXISTS idx_session_message_operations_command
    ON session_message_operations(command_id) WHERE command_id IS NOT NULL;

ALTER TABLE prompt_queue ADD COLUMN operation_id TEXT;
CREATE UNIQUE INDEX IF NOT EXISTS idx_prompt_queue_operation
    ON prompt_queue(operation_id) WHERE operation_id IS NOT NULL;
