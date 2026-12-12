package store

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"path/filepath"
	"testing"

	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestAccountSlotPresencePersistsAcrossRestartAndQueueDrain(t *testing.T) {
	ctx := context.Background()
	dir := t.TempDir()
	st, err := Open(dir)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = st.Close() }()
	seedMessageOperation(t, st)
	if _, err := st.UpsertSession(ctx, SessionRecord{
		ID: "slot-zero", NodeID: "node-operations", Engine: protocol.EngineAGY,
		Source: protocol.SourceNativeAgent, AccountSlotExplicit: true,
		Status: protocol.StatusIdle, Capabilities: protocol.SessionCapabilities{Send: true, Queue: true},
	}); err != nil {
		t.Fatal(err)
	}
	if err := st.Close(); err != nil {
		t.Fatal(err)
	}
	st, err = Open(dir)
	if err != nil {
		t.Fatal(err)
	}
	sess, err := st.GetSession(ctx, "slot-zero")
	if err != nil || !sess.AccountSlotExplicit || sess.AccountSlot != 0 {
		t.Fatalf("stored default profile lost after restart: %+v err=%v", sess, err)
	}
	input := AcceptSessionMessageInput{OperatorID: "operator-a", SessionID: sess.ID, ClientToken: "omitted-direct", Text: "first turn"}
	direct, err := AcceptSessionMessageOperation(ctx, st, input)
	if err != nil || direct.Command == nil {
		t.Fatalf("direct receipt=%+v err=%v", direct, err)
	}
	assertDefaultProfileCommand(t, direct.Command.Args)
	if err := st.UpdateSessionStatus(ctx, sess.ID, protocol.StatusRunning, 0); err != nil {
		t.Fatal(err)
	}
	input.ClientToken, input.Text = "omitted-queued", "second turn"
	queued, err := AcceptSessionMessageOperation(ctx, st, input)
	if err != nil || queued.QueueItemID == "" {
		t.Fatalf("queue receipt=%+v err=%v", queued, err)
	}
	if err := st.Close(); err != nil {
		t.Fatal(err)
	}
	st, err = Open(dir)
	if err != nil {
		t.Fatal(err)
	}
	if err := st.UpdateSessionStatus(ctx, sess.ID, protocol.StatusIdle, 0); err != nil {
		t.Fatal(err)
	}
	item, ok, err := st.PopNextQueuedPrompt(ctx, sess.ID)
	if err != nil || !ok || item.Command == nil {
		t.Fatalf("queue drain=%+v ok=%v err=%v", item, ok, err)
	}
	assertDefaultProfileCommand(t, item.Command.Args)
	replay, err := AcceptSessionMessageOperation(ctx, st, input)
	if err != nil || replay.Created || replay.CommandID != item.Command.ID {
		t.Fatalf("queue replay=%+v err=%v", replay, err)
	}
	assertDefaultProfileCommand(t, replay.Command.Args)
}

func assertDefaultProfileCommand(t *testing.T, raw json.RawMessage) {
	t.Helper()
	var args protocol.SessionSendArgs
	if err := json.Unmarshal(raw, &args); err != nil || args.AccountSlot != 0 || !args.AccountSlotExplicit || !args.EnableBidirectionalControl {
		t.Fatalf("default profile command lost runtime fields: %+v err=%v raw=%s", args, err, raw)
	}
}

func TestSessionMessageReplayRejectsNewExplicitDefaultSlot(t *testing.T) {
	st := openTestStore(t)
	seedMessageOperation(t, st)
	ctx := context.Background()
	input := AcceptSessionMessageInput{OperatorID: "operator-a", SessionID: "session-a", ClientToken: "presence-replay", Text: "same text"}
	first, err := AcceptSessionMessageOperation(ctx, st, input)
	if err != nil {
		t.Fatal(err)
	}
	input.Options.AccountSlotExplicit = true
	if _, err := AcceptSessionMessageOperation(ctx, st, input); !errors.Is(err, ErrConflict) {
		t.Fatalf("implicit default replay changed to explicit slot zero: %v", err)
	}
	input.Options.AccountSlotExplicit = false
	if replay, err := AcceptSessionMessageOperation(ctx, st, input); err != nil || replay.Created || replay.CommandID != first.CommandID {
		t.Fatalf("unchanged implicit replay failed: %+v err=%v", replay, err)
	}
	input.ClientToken = "explicit-replay"
	input.Options.AccountSlotExplicit = true
	explicit, err := AcceptSessionMessageOperation(ctx, st, input)
	if err != nil {
		t.Fatal(err)
	}
	input.Options.AccountSlotExplicit = false
	if replay, err := AcceptSessionMessageOperation(ctx, st, input); err != nil || replay.Created || replay.CommandID != explicit.CommandID {
		t.Fatalf("omitted replay must retain frozen explicit options: %+v err=%v", replay, err)
	}
}

func TestRuntimeSlotZeroAndDiscoveryPreserveBinding(t *testing.T) {
	st := openTestStore(t)
	seedMessageOperation(t, st)
	ctx := context.Background()
	sess, err := st.UpsertSession(ctx, SessionRecord{ID: "patch-zero", NodeID: "node-operations", Source: protocol.SourceNativeAgent, Engine: protocol.EngineAGY, AccountSlot: 2})
	if err != nil {
		t.Fatal(err)
	}
	if err := st.UpdateSessionRuntimeMetaWithPresence(ctx, sess.ID, 0, true, "", "", "", ""); err != nil {
		t.Fatal(err)
	}
	input := AcceptSessionMessageInput{OperatorID: "operator-a", SessionID: sess.ID, ClientToken: "after-zero-patch", Text: "use updated profile"}
	op, err := AcceptSessionMessageOperation(ctx, st, input)
	if err != nil || op.Command == nil {
		t.Fatalf("message after runtime patch: %+v err=%v", op, err)
	}
	assertDefaultProfileCommand(t, op.Command.Args)
	if err := st.UpdateSessionNativeRef(ctx, sess.ID, "default-native", ""); err != nil {
		t.Fatal(err)
	}
	observed, created, err := st.UpsertDiscoveredSession(ctx, sess.NodeID, DiscoveredSessionInput{NativeID: "default-native", Engine: protocol.EngineAGY, AccountSlot: 3})
	if err != nil || created || observed.AccountSlot != 0 || !observed.AccountSlotExplicit {
		t.Fatalf("discovery replaced explicit default binding: %+v created=%v err=%v", observed, created, err)
	}
}

func TestSlotPresenceMigrationBackfillsOnlyNonzeroAndDefinesRollbackBoundary(t *testing.T) {
	ctx := context.Background()
	db, err := sql.Open(sqliteDriver, buildSQLiteDSN(filepath.Join(t.TempDir(), "migration.db"), "_pragma=foreign_keys(ON)"))
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	if err := applyMigrations(ctx, db, coreMigrations[:10], false); err != nil {
		t.Fatal(err)
	}
	for _, row := range []struct {
		id   string
		slot int
	}{{"implicit", 0}, {"selected", 3}} {
		if _, err := db.ExecContext(ctx, `INSERT INTO sessions(id, source, engine, account_slot, created_at, updated_at) VALUES (?, 'native_agent', 'agy', ?, '2026-12-12T00:00:00Z', '2026-12-12T00:00:00Z')`, row.id, row.slot); err != nil {
			t.Fatal(err)
		}
	}
	if err := applyMigrations(ctx, db, coreMigrations[:11], false); err != nil {
		t.Fatal(err)
	}
	for _, row := range []struct {
		id       string
		explicit int
	}{{"implicit", 0}, {"selected", 1}} {
		var explicit int
		if err := db.QueryRowContext(ctx, `SELECT account_slot_explicit FROM sessions WHERE id=?`, row.id).Scan(&explicit); err != nil || explicit != row.explicit {
			t.Fatalf("migration presence %s=%d want=%d err=%v", row.id, explicit, row.explicit, err)
		}
	}
	var integrity string
	if err := db.QueryRowContext(ctx, `PRAGMA integrity_check`).Scan(&integrity); err != nil || integrity != "ok" {
		t.Fatalf("schema-11 integrity_check=%q err=%v", integrity, err)
	}
	rows, err := db.QueryContext(ctx, `PRAGMA foreign_key_check`)
	if err != nil {
		t.Fatalf("schema-11 foreign_key_check: %v", err)
	}
	defer rows.Close()
	if rows.Next() {
		var table, rowID, parent, fk any
		if err := rows.Scan(&table, &rowID, &parent, &fk); err != nil {
			t.Fatalf("scan schema-11 foreign_key_check: %v", err)
		}
		t.Fatalf("schema-11 foreign-key violation: table=%v row=%v parent=%v fk=%v", table, rowID, parent, fk)
	}
	if err := rows.Err(); err != nil {
		t.Fatalf("iterate schema-11 foreign_key_check: %v", err)
	}
	// The schema-10 release deliberately rejects 11. A rollback must restore
	// the pre-upgrade snapshot; silently lowering user_version is unsafe.
	if err := applyMigrationsWithVersionCeiling(ctx, db, coreMigrations[:10], false, 10); err == nil {
		t.Fatal("schema-10 binary unexpectedly accepts schema 11")
	}
	if version, err := schemaVersion(ctx, db); err != nil || version != 11 {
		t.Fatalf("rejected rollback mutated schema version: %d err=%v", version, err)
	}
}
