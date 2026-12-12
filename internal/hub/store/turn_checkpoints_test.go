package store

import (
	"context"
	"database/sql"
	"path/filepath"
	"testing"
	"time"
)

func TestSchema12TurnCheckpointsMigrationAndPersistence(t *testing.T) {
	ctx := context.Background()
	dir := t.TempDir()
	dbPath := filepath.Join(dir, "fleet.db")
	db, err := sql.Open(sqliteDriver, buildSQLiteDSN(dbPath, "_pragma=journal_mode(WAL)&_pragma=busy_timeout(5000)&_pragma=foreign_keys(ON)"))
	if err != nil {
		t.Fatalf("open pre-12 db: %v", err)
	}
	if err := applyMigrations(ctx, db, coreMigrations[:11], false); err != nil {
		_ = db.Close()
		t.Fatalf("apply schema 11: %v", err)
	}
	const now = "2026-12-12T00:00:00.000000000Z"
	if _, err := db.ExecContext(ctx, `INSERT INTO nodes(id, name, public_key, created_at, updated_at) VALUES ('node-cp', 'cp-node', 'pk-cp', ?, ?)`, now, now); err != nil {
		_ = db.Close()
		t.Fatalf("seed node: %v", err)
	}
	if _, err := db.ExecContext(ctx, `INSERT INTO sessions(id, node_id, source, engine, created_at, updated_at) VALUES ('sess-cp', 'node-cp', 'native_agent', 'claude_code', ?, ?)`, now, now); err != nil {
		_ = db.Close()
		t.Fatalf("seed session: %v", err)
	}
	if _, err := db.ExecContext(ctx, `INSERT INTO commands(id, client_token, node_id, session_id, action, args_json, status, created_at, updated_at) VALUES ('cmd-cp', 'tok-cp', 'node-cp', 'sess-cp', 'session.send', '{}', 'dispatched', ?, ?)`, now, now); err != nil {
		_ = db.Close()
		t.Fatalf("seed command: %v", err)
	}
	if _, err := db.ExecContext(ctx, `INSERT INTO turn_results(id, session_id, turn_index, status, summary, created_at) VALUES ('turn-pre12', 'sess-cp', 1, 'completed', 'before 12', ?)`, now); err != nil {
		_ = db.Close()
		t.Fatalf("seed pre-12 turn_result: %v", err)
	}
	if err := db.Close(); err != nil {
		t.Fatalf("close pre-12 db: %v", err)
	}

	// Open upgrades 11 -> 12 and validates checkpoint columns.
	st, err := Open(dir)
	if err != nil {
		t.Fatalf("open upgraded store: %v", err)
	}
	ver, err := schemaVersion(ctx, st.reader)
	if err != nil || ver != 12 {
		_ = st.Close()
		t.Fatalf("expected user_version=12, got %d err=%v", ver, err)
	}
	if err := requireSQLiteColumns(ctx, st.reader, "turn_results", []string{"checkpoint_ref", "checkpoint_tree", "checkpoint_state"}); err != nil {
		_ = st.Close()
		t.Fatalf("missing checkpoint columns: %v", err)
	}

	pre, err := st.GetTurnResult(ctx, "turn-pre12")
	if err != nil {
		_ = st.Close()
		t.Fatalf("GetTurnResult pre-12: %v", err)
	}
	if pre.CheckpointRef != "" || pre.CheckpointTree != "" || pre.CheckpointState != "" {
		_ = st.Close()
		t.Fatalf("expected empty default checkpoint fields on upgraded row, got %+v", pre)
	}

	// PersistTurnReceipt stores checkpoint fields and duplicate replays remain idempotent.
	rec, created, err := st.PersistTurnReceipt(ctx, TurnResultRecord{
		ID:              "turn-cp-1",
		SessionID:       "sess-cp",
		CommandID:       "cmd-cp",
		Status:          "completed",
		Summary:         "with checkpoint",
		CheckpointRef:   "refs/fleet/checkpoints/turn-cp-1",
		CheckpointTree:  "4b825dc642cb6eb9a060e54bf8d69288fbee4904",
		CheckpointState: "captured",
		CreatedAt:       time.Date(2026, 12, 12, 18, 0, 0, 0, time.UTC),
	}, "node-cp", nil)
	if err != nil || !created {
		_ = st.Close()
		t.Fatalf("PersistTurnReceipt: created=%v err=%v", created, err)
	}
	if rec.CheckpointRef != "refs/fleet/checkpoints/turn-cp-1" || rec.CheckpointTree != "4b825dc642cb6eb9a060e54bf8d69288fbee4904" || rec.CheckpointState != "captured" {
		_ = st.Close()
		t.Fatalf("unexpected persisted checkpoint fields: %+v", rec)
	}

	replay, created, err := st.PersistTurnReceipt(ctx, TurnResultRecord{
		ID:              "turn-cp-1",
		SessionID:       "sess-cp",
		CommandID:       "cmd-cp",
		Status:          "completed",
		Summary:         "mutated",
		CheckpointRef:   "refs/other",
		CheckpointTree:  "deadbeef",
		CheckpointState: "failed",
	}, "node-cp", nil)
	if err != nil || created {
		_ = st.Close()
		t.Fatalf("replay PersistTurnReceipt: created=%v err=%v", created, err)
	}
	if replay.CheckpointRef != rec.CheckpointRef || replay.CheckpointTree != rec.CheckpointTree || replay.CheckpointState != rec.CheckpointState {
		_ = st.Close()
		t.Fatalf("replay mutated checkpoint fields: %+v", replay)
	}

	// SaveTurnResultWithCreated persists checkpoint fields too.
	saved, created, err := st.SaveTurnResultWithCreated(ctx, TurnResultRecord{
		ID:              "turn-cp-2",
		SessionID:       "sess-cp",
		Status:          "completed",
		Summary:         "saved checkpoint",
		CheckpointRef:   "refs/fleet/checkpoints/turn-cp-2",
		CheckpointTree:  "abcdef1234567890",
		CheckpointState: "clean",
	})
	if err != nil || !created || saved.CheckpointRef != "refs/fleet/checkpoints/turn-cp-2" {
		_ = st.Close()
		t.Fatalf("SaveTurnResultWithCreated: saved=%+v created=%v err=%v", saved, created, err)
	}

	listed, err := st.ListTurnResults(ctx, "sess-cp", 10)
	if err != nil || len(listed) != 3 {
		_ = st.Close()
		t.Fatalf("ListTurnResults: len=%d err=%v", len(listed), err)
	}
	if err := st.Close(); err != nil {
		t.Fatalf("close store: %v", err)
	}

	// Reopening migrated schema 12 DB is idempotent.
	reopened, err := Open(dir)
	if err != nil {
		t.Fatalf("reopen schema 12 store: %v", err)
	}
	defer func() { _ = reopened.Close() }()
	got, err := reopened.GetTurnResult(ctx, "turn-cp-1")
	if err != nil || got.CheckpointRef != "refs/fleet/checkpoints/turn-cp-1" || got.CheckpointTree != "4b825dc642cb6eb9a060e54bf8d69288fbee4904" || got.CheckpointState != "captured" {
		t.Fatalf("GetTurnResult after reopen: %+v err=%v", got, err)
	}
}
