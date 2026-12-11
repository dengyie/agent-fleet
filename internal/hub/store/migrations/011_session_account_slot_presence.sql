-- Preserve whether account_slot was supplied by the caller.  Slot zero is a
-- valid AGY profile, so the value alone cannot distinguish an omitted field.
ALTER TABLE sessions ADD COLUMN account_slot_explicit INTEGER NOT NULL DEFAULT 0;

-- Existing non-zero values were always concrete profile selections in the
-- pre-presence schema.  Slot zero remains the legacy omitted/default state.
UPDATE sessions SET account_slot_explicit = 1 WHERE account_slot > 0;
