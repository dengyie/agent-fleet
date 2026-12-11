package store

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"path/filepath"
	"sync"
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

func TestCurrentHubPreservesAdditiveObjectsAndRejectsUnsupportedSchema(t *testing.T) {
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
	if _, err := db.ExecContext(ctx, `PRAGMA user_version = 11`); err != nil {
		_ = db.Close()
		t.Fatalf("advance to next schema version: %v", err)
	}
	if err := db.Close(); err != nil {
		t.Fatalf("close future schema: %v", err)
	}

	rollback, err := Open(dataDir)
	if err != nil {
		t.Fatalf("rollback Hub rejected additive schema 11: %v", err)
	}
	var version int
	if err := rollback.reader.QueryRowContext(ctx, `PRAGMA user_version`).Scan(&version); err != nil || version != 11 {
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
	if _, err := db.ExecContext(ctx, `PRAGMA user_version = 12`); err != nil {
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

func TestV65PriorBinaryCanOpenNextAdditiveSchema(t *testing.T) {
	ctx := context.Background()
	dir := t.TempDir()
	path := filepath.Join(dir, "fleet.db")
	db, err := sql.Open(sqliteDriver, buildSQLiteDSN(path, "_pragma=journal_mode(WAL)&_pragma=busy_timeout(5000)&_pragma=foreign_keys(ON)"))
	if err != nil {
		t.Fatalf("open test db: %v", err)
	}
	defer db.Close()

	if err := applyMigrations(ctx, db, coreMigrations[:9], false); err != nil {
		t.Fatalf("apply rollback target schema: %v", err)
	}
	nextMigration, err := migrationsFS.ReadFile(coreMigrations[9].file)
	if err != nil {
		t.Fatalf("read next migration: %v", err)
	}
	if err := executeMigrationSQL(ctx, db, coreMigrations[9].version, string(nextMigration)); err != nil {
		t.Fatalf("apply next additive migration: %v", err)
	}

	if err := applyMigrationsWithVersionCeiling(ctx, db, coreMigrations[:9], false, 10); err != nil {
		t.Fatalf("rollback target rejected additive schema version 10: %v", err)
	}
	if err := requireSQLiteColumns(ctx, db, "sessions", []string{"id", "node_id", "native_id", "work_dir", "evidence_json"}); err != nil {
		t.Fatalf("schema 9 rollback target required columns: %v", err)
	}
	var version int
	if err := db.QueryRowContext(ctx, `PRAGMA user_version`).Scan(&version); err != nil || version != 10 {
		t.Fatalf("rollback target changed schema version: got %d, err=%v", version, err)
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

func TestV65SaveTurnResultWithCreatedSerializesDuplicateReceipts(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()
	if _, err := s.UpsertNode(ctx, NodeRecord{ID: "node-turn-race", Name: "turn-race", PublicKey: "pk-race", Status: "online"}); err != nil {
		t.Fatalf("UpsertNode: %v", err)
	}
	if _, err := s.UpsertSession(ctx, SessionRecord{ID: "sess-turn-race", NodeID: "node-turn-race", Source: protocol.SourceAssistant, Engine: protocol.EngineClaudeCode}); err != nil {
		t.Fatalf("UpsertSession: %v", err)
	}
	if _, _, err := s.CreateOrGetCommand(ctx, CommandRecord{ID: "cmd-turn-race", ClientToken: "tok-turn-race", NodeID: "node-turn-race", SessionID: "sess-turn-race", Action: "session.send"}); err != nil {
		t.Fatalf("CreateOrGetCommand: %v", err)
	}

	const workers = 12
	type result struct {
		record  TurnResultRecord
		created bool
		err     error
	}
	results := make(chan result, workers)
	var wg sync.WaitGroup
	for i := 0; i < workers; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			record, created, err := s.SaveTurnResultWithCreated(ctx, TurnResultRecord{
				SessionID: "sess-turn-race", CommandID: "cmd-turn-race", Status: "completed", Summary: "same command receipt",
			})
			results <- result{record: record, created: created, err: err}
		}()
	}
	wg.Wait()
	close(results)

	createdCount := 0
	var canonicalID string
	for result := range results {
		if result.err != nil {
			t.Fatalf("SaveTurnResultWithCreated: %v", result.err)
		}
		if result.created {
			createdCount++
		}
		if canonicalID == "" {
			canonicalID = result.record.ID
		} else if result.record.ID != canonicalID {
			t.Fatalf("duplicate call returned a different record: got=%s want=%s", result.record.ID, canonicalID)
		}
	}
	if createdCount != 1 {
		t.Fatalf("expected one caller to create the turn, got %d", createdCount)
	}
	turns, err := s.ListTurnResults(ctx, "sess-turn-race", 10)
	if err != nil || len(turns) != 1 {
		t.Fatalf("expected one stored turn, got %d (%v)", len(turns), err)
	}
}

func TestV65CommandlessTurnResultUsesTurnIDForIdempotency(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()
	if _, err := s.UpsertNode(ctx, NodeRecord{ID: "node-turn-idempotency", Name: "turn-idempotency", PublicKey: "pk-turn-idempotency", Status: "online"}); err != nil {
		t.Fatalf("UpsertNode: %v", err)
	}
	if _, err := s.UpsertSession(ctx, SessionRecord{ID: "sess-turn-idempotency", NodeID: "node-turn-idempotency", Source: protocol.SourceAssistant, Engine: protocol.EngineClaudeCode}); err != nil {
		t.Fatalf("UpsertSession: %v", err)
	}

	first, created, err := s.SaveTurnResultWithCreated(ctx, TurnResultRecord{
		ID: "native-turn-stable-id", SessionID: "sess-turn-idempotency", Summary: "first receipt", TokensIn: 11,
	})
	if err != nil || !created {
		t.Fatalf("first receipt: created=%v err=%v", created, err)
	}
	duplicate, created, err := s.SaveTurnResultWithCreated(ctx, TurnResultRecord{
		ID: "native-turn-stable-id", SessionID: "sess-turn-idempotency", Summary: "replayed receipt", TokensIn: 999,
	})
	if err != nil {
		t.Fatalf("duplicate receipt: %v", err)
	}
	if created || duplicate.ID != first.ID || duplicate.Summary != first.Summary || duplicate.TokensIn != first.TokensIn {
		t.Fatalf("expected immutable duplicate result (created=false), got created=%v duplicate=%+v first=%+v", created, duplicate, first)
	}

	turns, err := s.ListTurnResults(ctx, "sess-turn-idempotency", 10)
	if err != nil || len(turns) != 1 {
		t.Fatalf("expected one stored turn, got %d (%v)", len(turns), err)
	}

	if _, err := s.UpsertSession(ctx, SessionRecord{ID: "sess-turn-idempotency-other", NodeID: "node-turn-idempotency", Source: protocol.SourceAssistant, Engine: protocol.EngineClaudeCode}); err != nil {
		t.Fatalf("UpsertSession other: %v", err)
	}
	if _, created, err := s.SaveTurnResultWithCreated(ctx, TurnResultRecord{
		ID: "native-turn-stable-id", SessionID: "sess-turn-idempotency-other", Summary: "cross-session collision",
	}); !errors.Is(err, ErrConflict) || created {
		t.Fatalf("expected cross-session turn ID conflict, got created=%v err=%v", created, err)
	}
}

func TestV65CommandlessTurnResultRequiresStableTurnID(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()
	if _, err := s.UpsertNode(ctx, NodeRecord{ID: "node-turn-no-id", Name: "turn-no-id", PublicKey: "pk-turn-no-id", Status: "online"}); err != nil {
		t.Fatalf("UpsertNode: %v", err)
	}
	if _, err := s.UpsertSession(ctx, SessionRecord{ID: "sess-turn-no-id", NodeID: "node-turn-no-id", Source: protocol.SourceAssistant, Engine: protocol.EngineClaudeCode}); err != nil {
		t.Fatalf("UpsertSession: %v", err)
	}
	if _, created, err := s.SaveTurnResultWithCreated(ctx, TurnResultRecord{SessionID: "sess-turn-no-id", Summary: "unidentifiable receipt"}); err == nil || created {
		t.Fatalf("expected commandless receipt without turn ID to be rejected, got created=%v err=%v", created, err)
	}
	turns, err := s.ListTurnResults(ctx, "sess-turn-no-id", 10)
	if err != nil || len(turns) != 0 {
		t.Fatalf("expected no turn for rejected receipt, got %d (%v)", len(turns), err)
	}
}

func TestV65CommandBackedTurnReceiptMayOmitTurnID(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()
	if _, err := s.UpsertNode(ctx, NodeRecord{ID: "node-command-turn-no-id", Name: "command-turn-no-id", PublicKey: "pk-command-turn-no-id", Status: "online"}); err != nil {
		t.Fatalf("UpsertNode: %v", err)
	}
	if _, err := s.UpsertSession(ctx, SessionRecord{ID: "sess-command-turn-no-id", NodeID: "node-command-turn-no-id", Source: protocol.SourceAssistant, Engine: protocol.EngineClaudeCode}); err != nil {
		t.Fatalf("UpsertSession: %v", err)
	}
	cmd, _, err := s.CreateOrGetCommand(ctx, CommandRecord{
		ID: "cmd-command-turn-no-id", ClientToken: "tok-command-turn-no-id", NodeID: "node-command-turn-no-id",
		SessionID: "sess-command-turn-no-id", Action: "session.send",
	})
	if err != nil {
		t.Fatalf("CreateOrGetCommand: %v", err)
	}

	first, created, err := s.PersistTurnReceipt(ctx, TurnResultRecord{
		SessionID: "sess-command-turn-no-id", CommandID: cmd.ID, Summary: "legacy command receipt", TokensIn: 4,
	}, "node-command-turn-no-id", nil)
	if err != nil || !created || first.ID == "" {
		t.Fatalf("command receipt without turn ID should get a generated stable ID: record=%+v created=%v err=%v", first, created, err)
	}
	second, created, err := s.PersistTurnReceipt(ctx, TurnResultRecord{
		SessionID: "sess-command-turn-no-id", CommandID: cmd.ID, Summary: "replayed command receipt",
	}, "node-command-turn-no-id", nil)
	if err != nil || created || second.ID != first.ID || second.Summary != first.Summary {
		t.Fatalf("command_id should deduplicate receipt without turn ID: first=%+v second=%+v created=%v err=%v", first, second, created, err)
	}
}

func TestV65TurnReceiptEffectsRecoverAfterRestart(t *testing.T) {
	dataDir := t.TempDir()
	s, err := Open(dataDir)
	if err != nil {
		t.Fatalf("Open store: %v", err)
	}
	t.Cleanup(func() { _ = s.Close() })
	ctx := context.Background()
	if _, err := s.UpsertNode(ctx, NodeRecord{ID: "node-turn-recovery", Name: "turn-recovery", PublicKey: "pk-turn-recovery", Status: "online"}); err != nil {
		t.Fatalf("UpsertNode: %v", err)
	}
	if _, err := s.UpsertSession(ctx, SessionRecord{ID: "sess-turn-recovery", NodeID: "node-turn-recovery", Source: protocol.SourceAssistant, Engine: protocol.EngineClaudeCode}); err != nil {
		t.Fatalf("UpsertSession: %v", err)
	}
	turn := TurnResultRecord{
		ID: "recoverable-turn", SessionID: "sess-turn-recovery", Summary: "committed before publish",
		TokensIn: 25, TokensOut: 10, CostUSD: 0.05, AccountSlot: 3, Model: "claude-sonnet-4",
	}
	usage := &UsageRecord{
		SessionID: turn.SessionID, NodeID: "node-turn-recovery", Provider: "claude_code", Model: turn.Model,
		TokensIn: turn.TokensIn, TokensOut: turn.TokensOut, CostUSD: turn.CostUSD,
	}
	if _, created, err := s.PersistTurnReceipt(ctx, turn, "node-turn-recovery", usage); err != nil || !created {
		t.Fatalf("PersistTurnReceipt: created=%v err=%v", created, err)
	}
	if err := s.Close(); err != nil {
		t.Fatalf("close store before simulated restart: %v", err)
	}
	s, err = Open(dataDir)
	if err != nil {
		t.Fatalf("reopen store after simulated restart: %v", err)
	}

	pending, err := s.ListTurnResultsPendingEvent(ctx, 10)
	if err != nil || len(pending) != 1 || pending[0].ID != turn.ID {
		t.Fatalf("expected one durable pending event after restart, got %+v err=%v", pending, err)
	}
	claimed, ok, err := s.ClaimTurnResultEvent(ctx, turn.ID, time.Minute)
	if err != nil || !ok || claimed.ID != turn.ID {
		t.Fatalf("claim pending turn event: ok=%v event=%+v err=%v", ok, claimed, err)
	}
	if _, ok, err := s.ClaimTurnResultEvent(ctx, turn.ID, time.Minute); err != nil || ok {
		t.Fatalf("expected fresh claim to exclude concurrent recovery, ok=%v err=%v", ok, err)
	}
	if err := s.MarkTurnResultEventPublished(ctx, turn.ID); err != nil {
		t.Fatalf("mark turn event published: %v", err)
	}
	if pending, err := s.ListTurnResultsPendingEvent(ctx, 10); err != nil || len(pending) != 0 {
		t.Fatalf("expected published turn removed from recovery queue, got %+v err=%v", pending, err)
	}

	var usageCount int
	if err := s.reader.QueryRowContext(ctx, `SELECT COUNT(*) FROM usage_ledger WHERE turn_id = ?`, turn.ID).Scan(&usageCount); err != nil || usageCount != 1 {
		t.Fatalf("expected exactly one usage row keyed by turn ID, got %d (%v)", usageCount, err)
	}
	session, err := s.GetSession(ctx, turn.SessionID)
	if err != nil || session.AccountSlot != 3 {
		t.Fatalf("expected slot update committed with turn, session=%+v err=%v", session, err)
	}

	if _, created, err := s.PersistTurnReceipt(ctx, turn, "node-turn-recovery", usage); err != nil || created {
		t.Fatalf("replayed receipt must be a no-op: created=%v err=%v", created, err)
	}
	if err := s.reader.QueryRowContext(ctx, `SELECT COUNT(*) FROM usage_ledger WHERE turn_id = ?`, turn.ID).Scan(&usageCount); err != nil || usageCount != 1 {
		t.Fatalf("replay duplicated usage row, got %d (%v)", usageCount, err)
	}
}

func TestV65GetCommandBySessionActionClientTokenScope(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()
	if _, err := s.CreateUser(ctx, User{ID: "operator-a", Username: "operator-a", PasswordHash: "test-hash"}); err != nil {
		t.Fatalf("CreateUser operator-a: %v", err)
	}
	if _, err := s.CreateUser(ctx, User{ID: "operator-b", Username: "operator-b", PasswordHash: "test-hash"}); err != nil {
		t.Fatalf("CreateUser operator-b: %v", err)
	}
	if _, err := s.UpsertNode(ctx, NodeRecord{ID: "node-answer-replay", Name: "answer-replay", PublicKey: "pk-answer", Status: "online"}); err != nil {
		t.Fatalf("UpsertNode: %v", err)
	}
	if _, err := s.UpsertSession(ctx, SessionRecord{ID: "sess-answer-replay", NodeID: "node-answer-replay", Source: protocol.SourceAssistant, Engine: protocol.EngineClaudeCode}); err != nil {
		t.Fatalf("UpsertSession: %v", err)
	}
	command, _, err := s.CreateOrGetCommand(ctx, CommandRecord{
		ID: "cmd-answer-replay", ClientToken: "answer-replay-token", NodeID: "node-answer-replay",
		SessionID: "sess-answer-replay", Action: "session.answer", CreatedBy: "operator-a",
		Args: json.RawMessage(`{"request_id":"question-1"}`), Status: "pending",
	})
	if err != nil {
		t.Fatalf("CreateOrGetCommand: %v", err)
	}

	got, err := s.GetCommandBySessionActionClientToken(ctx, "sess-answer-replay", "session.answer", "answer-replay-token", "operator-a")
	if err != nil || got.ID != command.ID {
		t.Fatalf("scoped receipt lookup got %+v (%v), want command %s", got, err, command.ID)
	}
	for _, scope := range []struct{ session, action, token, creator string }{
		{"other-session", "session.answer", "answer-replay-token", "operator-a"},
		{"sess-answer-replay", "session.send", "answer-replay-token", "operator-a"},
		{"sess-answer-replay", "session.answer", "answer-replay-token", "operator-b"},
		{"sess-answer-replay", "session.answer", "unknown-token", "operator-a"},
	} {
		if _, err := s.GetCommandBySessionActionClientToken(ctx, scope.session, scope.action, scope.token, scope.creator); !errors.Is(err, ErrNotFound) {
			t.Fatalf("lookup leaked mismatched command for %+v: %v", scope, err)
		}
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
