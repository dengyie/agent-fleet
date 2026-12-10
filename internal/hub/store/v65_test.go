package store

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"path/filepath"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestV65MigrationFreshAndFromV5(t *testing.T) {
	// 1. Fresh DB migrates cleanly to user_version = 6 with all turn_results columns.
	s := openTestStore(t)
	ctx := context.Background()

	var userVersion int
	if err := s.reader.QueryRowContext(ctx, "PRAGMA user_version").Scan(&userVersion); err != nil {
		t.Fatalf("PRAGMA user_version: %v", err)
	}
	if userVersion < 6 {
		t.Fatalf("expected user_version=6, got %d", userVersion)
	}

	cols := make(map[string]bool)
	rows, err := s.reader.QueryContext(ctx, "PRAGMA table_info(turn_results)")
	if err != nil {
		t.Fatalf("PRAGMA table_info(turn_results): %v", err)
	}
	for rows.Next() {
		var cid int
		var name, ctype string
		var notnull int
		var dflt sql.NullString
		var pk int
		if err := rows.Scan(&cid, &name, &ctype, &notnull, &dflt, &pk); err != nil {
			_ = rows.Close()
			t.Fatalf("scan table_info: %v", err)
		}
		cols[name] = true
	}
	_ = rows.Close()

	for _, wantCol := range []string{
		"native_turn_id",
		"model",
		"account_slot",
		"capture_state",
		"plan_json",
		"test_summary_json",
		"subagents_json",
	} {
		if !cols[wantCol] {
			t.Fatalf("expected column %q on turn_results after v6 migration", wantCol)
		}
	}

	var idxName string
	if err := s.reader.QueryRowContext(ctx,
		`SELECT name FROM sqlite_master WHERE type='index' AND name='idx_turn_results_session_command'`,
	).Scan(&idxName); err != nil {
		t.Fatalf("expected idx_turn_results_session_command index: %v", err)
	}

	// 2. Existing v5 DB with rows in turn_results upgrades cleanly to v6.
	v5Dir := t.TempDir()
	corePath := filepath.Join(v5Dir, "fleet.db")
	coreDSN := buildSQLiteDSN(corePath, "_pragma=journal_mode(WAL)&_pragma=busy_timeout(5000)&_pragma=foreign_keys(ON)")
	rawDB, err := sql.Open(sqliteDriver, coreDSN)
	if err != nil {
		t.Fatalf("open v5 db: %v", err)
	}
	if err := applyMigrations(ctx, rawDB, coreMigrations[:5], false); err != nil {
		_ = rawDB.Close()
		t.Fatalf("apply v1..v5 migrations: %v", err)
	}
	nowStr := formatTime(time.Date(2026, 12, 9, 10, 0, 0, 0, time.UTC))
	if _, err := rawDB.ExecContext(ctx,
		`INSERT INTO sessions (id, source, engine, title, status, capabilities_json, created_at, updated_at)
		 VALUES ('sess-v5', 'assistant', 'codex', 'v5 session', 'idle', '{}', ?, ?)`,
		nowStr, nowStr,
	); err != nil {
		_ = rawDB.Close()
		t.Fatalf("seed v5 session: %v", err)
	}
	if _, err := rawDB.ExecContext(ctx,
		`INSERT INTO turn_results (id, session_id, turn_index, status, summary, diff_stat_json, tokens_in, tokens_out, cost_usd, created_at)
		 VALUES ('turn-v5', 'sess-v5', 1, 'completed', 'from v5', '{}', 10, 5, 0.001, ?)`,
		nowStr,
	); err != nil {
		_ = rawDB.Close()
		t.Fatalf("seed v5 turn_result: %v", err)
	}
	var preVer int
	if err := rawDB.QueryRowContext(ctx, "PRAGMA user_version").Scan(&preVer); err != nil || preVer != 5 {
		_ = rawDB.Close()
		t.Fatalf("expected pre-upgrade user_version=5, got %d (%v)", preVer, err)
	}
	if err := rawDB.Close(); err != nil {
		t.Fatalf("close v5 db: %v", err)
	}

	upgraded, err := Open(v5Dir)
	if err != nil {
		t.Fatalf("Open upgraded v5->v6 store: %v", err)
	}
	defer func() {
		_ = upgraded.Close()
	}()

	var postVer int
	if err := upgraded.reader.QueryRowContext(ctx, "PRAGMA user_version").Scan(&postVer); err != nil {
		t.Fatalf("read upgraded user_version: %v", err)
	}
	if postVer < 6 {
		t.Fatalf("expected upgraded user_version=6, got %d", postVer)
	}

	gotTurn, err := upgraded.GetTurnResult(ctx, "turn-v5")
	if err != nil {
		t.Fatalf("GetTurnResult on upgraded v5 row: %v", err)
	}
	if gotTurn.CaptureState != "unknown" ||
		string(gotTurn.PlanJSON) != "[]" ||
		string(gotTurn.TestSummaryJSON) != "{}" ||
		string(gotTurn.SubagentsJSON) != "[]" {
		t.Fatalf("unexpected default v6 fields on migrated row: %+v", gotTurn)
	}
}

func TestV65RollbackHubOpensNextAdditiveCoreSchema(t *testing.T) {
	ctx := context.Background()
	dataDir := t.TempDir()

	current, err := Open(dataDir)
	if err != nil {
		t.Fatalf("open current schema: %v", err)
	}
	if err := current.Close(); err != nil {
		t.Fatalf("close current schema: %v", err)
	}

	db, err := sql.Open(sqliteDriver, buildSQLiteDSN(filepath.Join(dataDir, "fleet.db"), "_pragma=journal_mode(WAL)&_pragma=busy_timeout(5000)&_pragma=foreign_keys(ON)"))
	if err != nil {
		t.Fatalf("open current database: %v", err)
	}
	if _, err := db.ExecContext(ctx, `CREATE TABLE future_additive_feature (id TEXT PRIMARY KEY)`); err != nil {
		_ = db.Close()
		t.Fatalf("add next-version additive table: %v", err)
	}
	if _, err := db.ExecContext(ctx, `PRAGMA user_version = 10`); err != nil {
		_ = db.Close()
		t.Fatalf("advance to next schema version: %v", err)
	}
	if err := db.Close(); err != nil {
		t.Fatalf("close future schema: %v", err)
	}

	rollback, err := Open(dataDir)
	if err != nil {
		t.Fatalf("rollback Hub rejected additive schema 10: %v", err)
	}
	var version int
	if err := rollback.reader.QueryRowContext(ctx, `PRAGMA user_version`).Scan(&version); err != nil || version != 10 {
		t.Fatalf("rollback Hub changed future schema version: got %d, err=%v", version, err)
	}
	var tableCount int
	if err := rollback.reader.QueryRowContext(ctx,
		`SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='future_additive_feature'`).Scan(&tableCount); err != nil || tableCount != 1 {
		t.Fatalf("rollback Hub changed additive table: count=%d, err=%v", tableCount, err)
	}
	if err := rollback.Close(); err != nil {
		t.Fatalf("close rollback Hub: %v", err)
	}

	db, err = sql.Open(sqliteDriver, buildSQLiteDSN(filepath.Join(dataDir, "fleet.db"), "_pragma=journal_mode(WAL)&_pragma=busy_timeout(5000)&_pragma=foreign_keys(ON)"))
	if err != nil {
		t.Fatalf("reopen future schema: %v", err)
	}
	if _, err := db.ExecContext(ctx, `PRAGMA user_version = 11`); err != nil {
		_ = db.Close()
		t.Fatalf("advance beyond compatibility ceiling: %v", err)
	}
	if err := db.Close(); err != nil {
		t.Fatalf("close schema beyond compatibility ceiling: %v", err)
	}
	if unexpected, err := Open(dataDir); err == nil {
		_ = unexpected.Close()
		t.Fatal("rollback Hub accepted schema version above its compatibility ceiling")
	}
}

func TestV65SaveTurnResultImmutabilityByCommandID(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	node, err := s.UpsertNode(ctx, NodeRecord{
		ID:        "node-turn-v65",
		Name:      "turn-node",
		PublicKey: "pk-turn",
		Status:    "online",
	})
	if err != nil {
		t.Fatalf("UpsertNode: %v", err)
	}
	sess, err := s.UpsertSession(ctx, SessionRecord{
		ID:     "sess-turn-v65",
		NodeID: node.ID,
		Source: protocol.SourceAssistant,
		Engine: protocol.EngineClaudeCode,
		Title:  "Turn timeline",
	})
	if err != nil {
		t.Fatalf("UpsertSession: %v", err)
	}
	cmd1, _, err := s.CreateOrGetCommand(ctx, CommandRecord{
		ID:          "cmd-turn-1",
		ClientToken: "tok-turn-1",
		NodeID:      node.ID,
		SessionID:   sess.ID,
		Action:      "session.send",
	})
	if err != nil {
		t.Fatalf("CreateOrGetCommand 1: %v", err)
	}
	cmd2, _, err := s.CreateOrGetCommand(ctx, CommandRecord{
		ID:          "cmd-turn-2",
		ClientToken: "tok-turn-2",
		NodeID:      node.ID,
		SessionID:   sess.ID,
		Action:      "session.send",
	})
	if err != nil {
		t.Fatalf("CreateOrGetCommand 2: %v", err)
	}

	createdAt := time.Date(2026, 12, 9, 12, 0, 0, 0, time.UTC)
	first, err := s.SaveTurnResult(ctx, TurnResultRecord{
		SessionID:       sess.ID,
		CommandID:       cmd1.ID,
		Status:          "succeeded",
		Summary:         "Original immutable summary",
		NativeTurnID:    "nat-turn-1",
		Model:           "claude-sonnet-4",
		AccountSlot:     2,
		CaptureState:    "complete",
		PlanJSON:        json.RawMessage(`[{"id":"p1","label":"Edit","status":"completed"}]`),
		TestSummaryJSON: json.RawMessage(`{"passed":5,"failed":0,"skipped":0,"status":"passed"}`),
		SubagentsJSON:   json.RawMessage(`[{"id":"sub-1","name":"tester","status":"completed"}]`),
		TokensIn:        400,
		TokensOut:       150,
		CostUSD:         0.02,
		CreatedAt:       createdAt,
	})
	if err != nil {
		t.Fatalf("SaveTurnResult first: %v", err)
	}
	if first.TurnIndex != 1 {
		t.Fatalf("expected TurnIndex=1, got %d", first.TurnIndex)
	}

	// Second save with same (session_id, command_id) must return the first record unchanged
	// without overwriting any fields or incrementing turn_index.
	second, err := s.SaveTurnResult(ctx, TurnResultRecord{
		ID:              "different-id-ignored",
		SessionID:       sess.ID,
		CommandID:       cmd1.ID,
		Status:          "failed",
		Summary:         "Mutated summary should be ignored",
		NativeTurnID:    "nat-turn-mutated",
		Model:           "other-model",
		AccountSlot:     9,
		CaptureState:    "partial",
		PlanJSON:        json.RawMessage(`[]`),
		TestSummaryJSON: json.RawMessage(`{}`),
		SubagentsJSON:   json.RawMessage(`[]`),
		TokensIn:        9999,
	})
	if err != nil {
		t.Fatalf("SaveTurnResult duplicate command_id: %v", err)
	}
	if second.ID != first.ID ||
		second.TurnIndex != 1 ||
		second.Status != "succeeded" ||
		second.Summary != "Original immutable summary" ||
		second.NativeTurnID != "nat-turn-1" ||
		second.Model != "claude-sonnet-4" ||
		second.AccountSlot != 2 ||
		second.CaptureState != "complete" ||
		second.TokensIn != 400 {
		t.Fatalf("expected first immutable record returned unchanged, got %+v (want %+v)", second, first)
	}

	// Next distinct command gets TurnIndex=2 (duplicate save did not bump turn_index).
	nextTurn, err := s.SaveTurnResult(ctx, TurnResultRecord{
		SessionID: sess.ID,
		CommandID: cmd2.ID,
		Status:    "completed",
		Summary:   "Second turn defaults",
	})
	if err != nil {
		t.Fatalf("SaveTurnResult nextTurn: %v", err)
	}
	if nextTurn.TurnIndex != 2 ||
		nextTurn.CaptureState != "unknown" ||
		string(nextTurn.PlanJSON) != "[]" ||
		string(nextTurn.TestSummaryJSON) != "{}" ||
		string(nextTurn.SubagentsJSON) != "[]" {
		t.Fatalf("unexpected second turn record: %+v", nextTurn)
	}

	// Verify DB row count for session is exactly 2.
	listed, err := s.ListTurnResults(ctx, sess.ID, 10)
	if err != nil || len(listed) != 2 {
		t.Fatalf("expected 2 turn results, got %d (%v)", len(listed), err)
	}
}

func TestV65UpdateCommandStatusForNodeOwnershipAndTerminalGuards(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	for _, n := range []NodeRecord{
		{ID: "node-owner", Name: "owner-node", PublicKey: "pk-owner", Status: "online"},
		{ID: "node-other", Name: "other-node", PublicKey: "pk-other", Status: "online"},
	} {
		if _, err := s.UpsertNode(ctx, n); err != nil {
			t.Fatalf("UpsertNode %s: %v", n.ID, err)
		}
	}

	// Unknown command ID -> ErrNotFound.
	if err := s.UpdateCommandStatusForNode(ctx, "node-owner", "missing-cmd", "running", "", "", nil, nil); !errors.Is(err, ErrNotFound) {
		t.Fatalf("expected ErrNotFound for unknown command, got %v", err)
	}

	// Empty nodeID or ID -> error.
	if err := s.UpdateCommandStatusForNode(ctx, "", "cmd-1", "running", "", "", nil, nil); err == nil {
		t.Fatal("expected error for empty nodeID")
	}

	terminalCases := []string{"succeeded", "failed", "cancelled", "rejected"}
	for _, termStatus := range terminalCases {
		cmdID := "cmd-" + termStatus
		if _, _, err := s.CreateOrGetCommand(ctx, CommandRecord{
			ID:          cmdID,
			ClientToken: "tok-" + cmdID,
			NodeID:      "node-owner",
			Action:      "session.send",
			Status:      "pending",
		}); err != nil {
			t.Fatalf("CreateOrGetCommand %s: %v", cmdID, err)
		}

		// Cross-node non-terminal ACK rejected.
		if err := s.UpdateCommandStatusForNode(ctx, "node-other", cmdID, "accepted", "", "spoof", nil, nil); !errors.Is(err, ErrCommandOwnershipOrState) {
			t.Fatalf("expected ErrCommandOwnershipOrState for cross-node update on %s, got %v", cmdID, err)
		}

		// Owning node can transition pending -> accepted -> running -> terminal.
		if err := s.UpdateCommandStatusForNode(ctx, "node-owner", cmdID, "accepted", "", "accepted", nil, nil); err != nil {
			t.Fatalf("pending->accepted %s: %v", cmdID, err)
		}
		if err := s.UpdateCommandStatusForNode(ctx, "node-owner", cmdID, "running", "", "running", nil, nil); err != nil {
			t.Fatalf("accepted->running %s: %v", cmdID, err)
		}
		fin := time.Now().UTC().Truncate(time.Millisecond)
		termOutput := json.RawMessage(`{"final":true}`)
		if err := s.UpdateCommandStatusForNode(ctx, "node-owner", cmdID, termStatus, "", "done-"+termStatus, termOutput, &fin); err != nil {
			t.Fatalf("running->%s: %v", termStatus, err)
		}

		// Late non-terminal updates must be rejected without modifying DB.
		for _, lateStatus := range []string{"accepted", "running", "dispatched", "pending", "queued"} {
			err := s.UpdateCommandStatusForNode(ctx, "node-owner", cmdID, lateStatus, "LATE", "late-"+lateStatus, json.RawMessage(`{"stale":true}`), nil)
			if !errors.Is(err, ErrCommandOwnershipOrState) {
				t.Fatalf("expected ErrCommandOwnershipOrState for %s -> %s, got %v", termStatus, lateStatus, err)
			}
		}

		got, err := s.GetCommand(ctx, cmdID)
		if err != nil {
			t.Fatalf("GetCommand %s: %v", cmdID, err)
		}
		if got.Status != termStatus || got.Message != "done-"+termStatus || string(got.Output) != string(termOutput) {
			t.Fatalf("terminal command %s mutated by rejected updates: %+v", cmdID, got)
		}
	}
}

func TestV65UpsertDiscoveredSessionPersistsModelAndMode(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	node, err := s.UpsertNode(ctx, NodeRecord{
		ID:        "node-disc-v65",
		Name:      "disc-v65",
		PublicKey: "pk-disc-v65",
		Status:    "online",
	})
	if err != nil {
		t.Fatalf("UpsertNode: %v", err)
	}

	now := time.Date(2026, 12, 9, 14, 0, 0, 0, time.UTC)

	// 1. Insert persists Model and Mode.
	createdSess, created, err := s.UpsertDiscoveredSession(ctx, node.ID, DiscoveredSessionInput{
		NativeID:  "nat-mm-1",
		Engine:    protocol.EngineCodex,
		Title:     "Model/Mode test",
		Status:    protocol.StatusIdle,
		Model:     "gpt-5",
		Mode:      "plan",
		UpdatedAt: now,
	})
	if err != nil || !created {
		t.Fatalf("UpsertDiscoveredSession insert: created=%v err=%v", created, err)
	}
	if createdSess.Model != "gpt-5" || createdSess.Mode != "plan" {
		t.Fatalf("expected inserted model=gpt-5 mode=plan, got %+v", createdSess)
	}

	// 2. Sync with empty Model/Mode preserves existing values without clobbering.
	preservedSess, created2, err := s.UpsertDiscoveredSession(ctx, node.ID, DiscoveredSessionInput{
		NativeID:  "nat-mm-1",
		Engine:    protocol.EngineCodex,
		Status:    protocol.StatusIdle,
		Model:     "",
		Mode:      "   ",
		UpdatedAt: now.Add(time.Minute),
	})
	if err != nil || created2 {
		t.Fatalf("UpsertDiscoveredSession empty sync: created=%v err=%v", created2, err)
	}
	if preservedSess.Model != "gpt-5" || preservedSess.Mode != "plan" {
		t.Fatalf("expected empty sync to preserve model=gpt-5 mode=plan, got %+v", preservedSess)
	}
	reloaded, err := s.GetSession(ctx, createdSess.ID)
	if err != nil || reloaded.Model != "gpt-5" || reloaded.Mode != "plan" {
		t.Fatalf("expected DB to preserve model=gpt-5 mode=plan, got %+v (%v)", reloaded, err)
	}

	// 3. Sync with non-empty Model/Mode updates them in DB and returned struct.
	updatedSess, created3, err := s.UpsertDiscoveredSession(ctx, node.ID, DiscoveredSessionInput{
		NativeID:  "nat-mm-1",
		Engine:    protocol.EngineCodex,
		Status:    protocol.StatusIdle,
		Model:     "gpt-5.2-codex",
		Mode:      "auto",
		UpdatedAt: now.Add(2 * time.Minute),
	})
	if err != nil || created3 {
		t.Fatalf("UpsertDiscoveredSession non-empty update: created=%v err=%v", created3, err)
	}
	if updatedSess.Model != "gpt-5.2-codex" || updatedSess.Mode != "auto" {
		t.Fatalf("expected updated model=gpt-5.2-codex mode=auto, got %+v", updatedSess)
	}
	reloaded2, err := s.GetSession(ctx, createdSess.ID)
	if err != nil || reloaded2.Model != "gpt-5.2-codex" || reloaded2.Mode != "auto" {
		t.Fatalf("expected DB updated model=gpt-5.2-codex mode=auto, got %+v (%v)", reloaded2, err)
	}
}
