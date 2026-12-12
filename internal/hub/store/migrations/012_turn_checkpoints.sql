ALTER TABLE turn_results ADD COLUMN checkpoint_ref TEXT NOT NULL DEFAULT '';
ALTER TABLE turn_results ADD COLUMN checkpoint_tree TEXT NOT NULL DEFAULT '';
ALTER TABLE turn_results ADD COLUMN checkpoint_state TEXT NOT NULL DEFAULT '';
