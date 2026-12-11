package store

import (
	"context"
	"crypto/ed25519"
	"crypto/rand"
	"database/sql"
	"encoding/json"
	"errors"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/protocol"
)

func seedMessageOperation(t *testing.T, st *Store) {
	t.Helper()
	ctx := context.Background()
	for _, id := range []string{"operator-a", "operator-b"} {
		if _, err := st.CreateUser(ctx, User{ID: id, Username: id, PasswordHash: "test-hash"}); err != nil {
			t.Fatalf("create user %s: %v", id, err)
		}
	}
	publicKey, _, err := ed25519.GenerateKey(rand.Reader)
	if err != nil {
		t.Fatalf("generate node key: %v", err)
	}
	if _, err := st.UpsertNode(ctx, NodeRecord{ID: "node-operations", Name: "node-operations", PublicKey: protocol.EncodePublicKey(publicKey), Status: "offline"}); err != nil {
		t.Fatalf("create node: %v", err)
	}
	for _, id := range []string{"session-a", "session-b", "session-running"} {
		status := protocol.StatusIdle
		if id == "session-running" {
			status = protocol.StatusRunning
		}
		if _, err := st.UpsertSession(ctx, SessionRecord{
			ID: id, NodeID: "node-operations", Source: protocol.SourceNativeAgent, Engine: protocol.EngineClaudeCode,
			NativeID: "native-" + id, Status: status, Title: id,
			Model: func() string {
				if id == "session-a" {
					return "claude-sonnet-4"
				}
				return ""
			}(),
			Capabilities: protocol.SessionCapabilities{Send: true, Queue: true},
		}); err != nil {
			t.Fatalf("create session %s: %v", id, err)
		}
	}
}

func TestMarkSessionRunningForCommandDoesNotReopenTerminalSession(t *testing.T) {
	ctx := context.Background()
	st := openTestStore(t)
	seedMessageOperation(t, st)
	command, _, err := st.CreateOrGetCommand(ctx, CommandRecord{
		ClientToken: "late-terminal-command", NodeID: "node-operations", SessionID: "session-a",
		Action: "session.send", Status: "pending",
	})
	if err != nil {
		t.Fatalf("create command: %v", err)
	}
	if _, _, err := st.ApplyNodeCommandStatus(ctx, "node-operations", command.ID, "session-a", "succeeded", "", "", nil, nil); err != nil {
		t.Fatalf("apply fast terminal receipt: %v", err)
	}
	if err := st.UpdateSessionStatusForNode(ctx, "session-a", "node-operations", protocol.StatusIdle, 0); err != nil {
		t.Fatalf("apply terminal session status: %v", err)
	}

	changed, err := st.MarkSessionRunningForCommand(ctx, "session-a", "node-operations", command.ID)
	if err != nil {
		t.Fatalf("mark running after dispatch: %v", err)
	}
	if changed {
		t.Fatal("terminal command reopened its session")
	}
	sess, err := st.GetSession(ctx, "session-a")
	if err != nil {
		t.Fatalf("get session: %v", err)
	}
	if sess.Status != protocol.StatusIdle {
		t.Fatalf("terminal session status=%q, want idle", sess.Status)
	}

	active, _, err := st.CreateOrGetCommand(ctx, CommandRecord{
		ClientToken: "active-dispatch-command", NodeID: "node-operations", SessionID: "session-a",
		Action: "session.send", Status: "pending",
	})
	if err != nil {
		t.Fatalf("create active command: %v", err)
	}
	changed, err = st.MarkSessionRunningForCommand(ctx, "session-a", "node-operations", active.ID)
	if err != nil {
		t.Fatalf("mark active command session running: %v", err)
	}
	if !changed {
		t.Fatal("active command did not update session status")
	}
	sess, err = st.GetSession(ctx, "session-a")
	if err != nil {
		t.Fatalf("get active session: %v", err)
	}
	if sess.Status != protocol.StatusRunning {
		t.Fatalf("active session status=%q, want running", sess.Status)
	}
}

func TestRejectCommandDispatchConvergesCommandAndReceipt(t *testing.T) {
	ctx := context.Background()
	st := openTestStore(t)
	seedMessageOperation(t, st)
	op, err := AcceptSessionMessageOperation(ctx, st, AcceptSessionMessageInput{
		OperatorID: "operator-a", SessionID: "session-a", ClientToken: "capability-rejection-token", Text: "explicit default",
		Options: SessionMessageOptions{AccountSlot: 0, AccountSlotExplicit: true},
	})
	if err != nil {
		t.Fatalf("accept session message: %v", err)
	}
	if op.CommandID == "" {
		t.Fatal("accepted idle operation did not create a command")
	}
	claimed, err := st.ClaimSessionMessageDispatch(ctx, op.CommandID)
	if err != nil || !claimed {
		t.Fatalf("claim dispatch: claimed=%t err=%v", claimed, err)
	}
	if err := st.RejectCommandDispatch(ctx, op.CommandID, "node_capability_required", "missing session_account_slot_presence"); err != nil {
		t.Fatalf("reject dispatch: %v", err)
	}
	command, err := st.GetCommand(ctx, op.CommandID)
	if err != nil {
		t.Fatalf("get rejected command: %v", err)
	}
	if command.Status != "rejected" || command.ErrorCode != "node_capability_required" || command.Message == "" || command.FinishedAt == nil {
		t.Fatalf("rejected command did not persist terminal metadata: %+v", command)
	}
	replay, err := AcceptSessionMessageOperation(ctx, st, AcceptSessionMessageInput{
		OperatorID: "operator-a", SessionID: "session-a", ClientToken: "capability-rejection-token", Text: "explicit default",
		Options: SessionMessageOptions{AccountSlot: 0, AccountSlotExplicit: true},
	})
	if err != nil {
		t.Fatalf("replay rejected operation: %v", err)
	}
	if replay.ReceiptState != "rejected" || replay.CommandID != op.CommandID {
		t.Fatalf("replay did not preserve rejected receipt: %+v", replay)
	}
}

func TestMarkSessionRunningForCommandPreservesNativeInteractionWaits(t *testing.T) {
	ctx := context.Background()
	st := openTestStore(t)
	seedMessageOperation(t, st)
	command, _, err := st.CreateOrGetCommand(ctx, CommandRecord{
		ClientToken: "interaction-before-dispatch-return", NodeID: "node-operations", SessionID: "session-a",
		Action: "session.send", Status: "running",
	})
	if err != nil {
		t.Fatalf("create command: %v", err)
	}
	for _, status := range []protocol.SessionStatus{protocol.StatusWaitingApproval, protocol.StatusWaitingInput} {
		t.Run(string(status), func(t *testing.T) {
			if err := st.UpdateSessionStatusForNode(ctx, "session-a", "node-operations", status, 0); err != nil {
				t.Fatalf("apply fast native interaction: %v", err)
			}
			changed, err := st.MarkSessionRunningForCommand(ctx, "session-a", "node-operations", command.ID)
			if err != nil {
				t.Fatalf("mark session running: %v", err)
			}
			sess, err := st.GetSession(ctx, "session-a")
			if err != nil {
				t.Fatalf("get session: %v", err)
			}
			if changed || sess.Status != status {
				t.Fatalf("dispatch return overwrote native wait: changed=%t status=%q want=%q", changed, sess.Status, status)
			}
		})
	}
}

func TestAcceptSessionMessageOperationIsAtomicAndConcurrentIdempotent(t *testing.T) {
	st := openTestStore(t)
	seedMessageOperation(t, st)
	input := AcceptSessionMessageInput{
		OperatorID: "operator-a", SessionID: "session-a", ClientToken: "same-token-1", Text: "same body",
		Options: SessionMessageOptions{Model: "claude-sonnet-4"},
	}
	const attempts = 24
	receipts := make([]SessionMessageOperation, attempts)
	errorsByIndex := make([]error, attempts)
	var wg sync.WaitGroup
	for i := range attempts {
		wg.Add(1)
		go func(i int) {
			defer wg.Done()
			receipts[i], errorsByIndex[i] = AcceptSessionMessageOperation(context.Background(), st, input)
		}(i)
	}
	wg.Wait()
	var operationID, commandID string
	createdCount := 0
	for i, err := range errorsByIndex {
		if err != nil {
			t.Fatalf("concurrent accept %d: %v", i, err)
		}
		if receipts[i].Created {
			createdCount++
		}
		if operationID == "" {
			operationID, commandID = receipts[i].OperationID, receipts[i].CommandID
		}
		if receipts[i].OperationID != operationID || receipts[i].CommandID != commandID || receipts[i].Command == nil || receipts[i].Command.ID != commandID {
			t.Fatalf("concurrent retry returned a different receipt: %+v", receipts[i])
		}
	}
	if createdCount != 1 || operationID == "" || commandID == "" {
		t.Fatalf("created=%d operation=%q command=%q", createdCount, operationID, commandID)
	}
	var operations, commands, queueRows int
	if err := st.reader.QueryRowContext(context.Background(), `SELECT COUNT(*) FROM session_message_operations`).Scan(&operations); err != nil {
		t.Fatal(err)
	}
	if err := st.reader.QueryRowContext(context.Background(), `SELECT COUNT(*) FROM commands WHERE action = 'session.send'`).Scan(&commands); err != nil {
		t.Fatal(err)
	}
	if err := st.reader.QueryRowContext(context.Background(), `SELECT COUNT(*) FROM prompt_queue WHERE operation_id IS NOT NULL`).Scan(&queueRows); err != nil {
		t.Fatal(err)
	}
	if operations != 1 || commands != 1 || queueRows != 0 {
		t.Fatalf("operation transaction counts: operations=%d commands=%d queue=%d", operations, commands, queueRows)
	}

	if err := st.SetSessionMessageReceiptState(context.Background(), operationID, "dispatched"); err != nil {
		t.Fatalf("set dispatched receipt: %v", err)
	}
	if _, _, err := st.ApplyNodeCommandStatus(context.Background(), "node-operations", commandID, "session-a", "succeeded", "", "", nil, nil); err != nil {
		t.Fatalf("apply command completion: %v", err)
	}
	terminalReplay, err := AcceptSessionMessageOperation(context.Background(), st, input)
	if err != nil || terminalReplay.ReceiptState != "succeeded" || terminalReplay.CommandID != commandID {
		t.Fatalf("terminal replay=%+v err=%v", terminalReplay, err)
	}
}

func TestSessionMessageTokenConflictsAndQueueReceiptBindings(t *testing.T) {
	st := openTestStore(t)
	seedMessageOperation(t, st)
	base := AcceptSessionMessageInput{OperatorID: "operator-a", SessionID: "session-a", ClientToken: "binding-token", Text: "secret original prompt"}
	first, err := AcceptSessionMessageOperation(context.Background(), st, base)
	if err != nil {
		t.Fatalf("accept base operation: %v", err)
	}
	if first.Command == nil || first.Command.ID == "" {
		t.Fatalf("expected one direct command: %+v", first)
	}
	for _, changed := range []AcceptSessionMessageInput{
		{OperatorID: "operator-a", SessionID: "session-a", ClientToken: base.ClientToken, Text: "changed prompt"},
		{OperatorID: "operator-a", SessionID: "session-b", ClientToken: base.ClientToken, Text: base.Text},
		{OperatorID: "operator-b", SessionID: "session-a", ClientToken: base.ClientToken, Text: base.Text},
		{OperatorID: "operator-a", SessionID: "session-a", ClientToken: base.ClientToken, Text: base.Text, Options: SessionMessageOptions{Model: "different-model"}},
		{OperatorID: "operator-a", SessionID: "session-a", ClientToken: base.ClientToken, Text: base.Text, Options: SessionMessageOptions{Mode: "plan"}},
	} {
		if _, err := AcceptSessionMessageOperation(context.Background(), st, changed); !errors.Is(err, ErrConflict) {
			t.Fatalf("token binding mismatch error=%v, want ErrConflict", err)
		}
	}
	semanticallyEquivalent, err := AcceptSessionMessageOperation(context.Background(), st, AcceptSessionMessageInput{
		OperatorID: "operator-a", SessionID: "session-a", ClientToken: base.ClientToken, Text: base.Text,
		Options: SessionMessageOptions{Model: "claude-sonnet-4"},
	})
	if err != nil || semanticallyEquivalent.OperationID != first.OperationID {
		t.Fatalf("explicit current default did not replay same effective operation: receipt=%+v err=%v", semanticallyEquivalent, err)
	}

	queuedInput := AcceptSessionMessageInput{OperatorID: "operator-a", SessionID: "session-running", ClientToken: "queue-token", Text: "queued prompt"}
	queued, err := AcceptSessionMessageOperation(context.Background(), st, queuedInput)
	if err != nil {
		t.Fatalf("accept queue operation: %v", err)
	}
	if queued.CommandID != "" || queued.QueueItemID == "" || queued.QueueItem == nil || queued.QueueItem.Prompt != queuedInput.Text {
		t.Fatalf("unexpected queue receipt: %+v", queued)
	}
	queuedReplay, err := AcceptSessionMessageOperation(context.Background(), st, queuedInput)
	if err != nil || queuedReplay.OperationID != queued.OperationID || queuedReplay.QueueItemID != queued.QueueItemID || queuedReplay.CommandID != "" {
		t.Fatalf("queue replay=%+v err=%v", queuedReplay, err)
	}
	var operationCount, queueCount, queueCommandCount int
	_ = st.reader.QueryRowContext(context.Background(), `SELECT COUNT(*) FROM session_message_operations WHERE session_id = 'session-running'`).Scan(&operationCount)
	_ = st.reader.QueryRowContext(context.Background(), `SELECT COUNT(*) FROM prompt_queue WHERE session_id = 'session-running' AND operation_id IS NOT NULL`).Scan(&queueCount)
	_ = st.reader.QueryRowContext(context.Background(), `SELECT COUNT(*) FROM commands WHERE session_id = 'session-running' AND action = 'session.queue'`).Scan(&queueCommandCount)
	if operationCount != 1 || queueCount != 1 || queueCommandCount != 0 {
		t.Fatalf("queue transaction counts: operations=%d queue=%d unused queue commands=%d", operationCount, queueCount, queueCommandCount)
	}
}

func TestSessionMessageOperationRejectsInvalidRevokedAndOversizedRequests(t *testing.T) {
	st := openTestStore(t)
	seedMessageOperation(t, st)
	invalid := AcceptSessionMessageInput{OperatorID: "operator-a", SessionID: "session-a", ClientToken: "bad token", Text: "hello"}
	if _, err := AcceptSessionMessageOperation(context.Background(), st, invalid); !errors.Is(err, ErrInvalidClientToken) {
		t.Fatalf("invalid token error=%v", err)
	}
	invalid.ClientToken = "valid-token"
	invalid.Text = strings.Repeat("x", maxSessionMessageBytes+1)
	if _, err := AcceptSessionMessageOperation(context.Background(), st, invalid); err == nil {
		t.Fatal("oversized body was accepted")
	}
	if err := st.SetUserDisabled(context.Background(), "operator-a", true); err != nil {
		t.Fatalf("disable operator: %v", err)
	}
	invalid.Text = "hello"
	if _, err := AcceptSessionMessageOperation(context.Background(), st, invalid); !errors.Is(err, ErrOperatorUnauthorized) {
		t.Fatalf("disabled operator error=%v", err)
	}
	var operationCount, commandCount, queueCount int
	_ = st.reader.QueryRowContext(context.Background(), `SELECT COUNT(*) FROM session_message_operations`).Scan(&operationCount)
	_ = st.reader.QueryRowContext(context.Background(), `SELECT COUNT(*) FROM commands`).Scan(&commandCount)
	_ = st.reader.QueryRowContext(context.Background(), `SELECT COUNT(*) FROM prompt_queue`).Scan(&queueCount)
	if operationCount != 0 || commandCount != 0 || queueCount != 0 {
		t.Fatalf("rejected requests wrote data: operations=%d commands=%d queue=%d", operationCount, commandCount, queueCount)
	}
}

func TestApplyMigrationsRejectsFutureAndDamagedUnversionedDatabase(t *testing.T) {
	ctx := context.Background()
	futureDB, err := sql.Open(sqliteDriver, buildSQLiteDSN(filepath.Join(t.TempDir(), "future.db"), "_pragma=busy_timeout(5000)"))
	if err != nil {
		t.Fatal(err)
	}
	defer futureDB.Close()
	if _, err := futureDB.ExecContext(ctx, `PRAGMA user_version = 99`); err != nil {
		t.Fatal(err)
	}
	if err := applyMigrations(ctx, futureDB, coreMigrations, false); err == nil {
		t.Fatal("future schema version was silently accepted")
	}

	damagedDB, err := sql.Open(sqliteDriver, buildSQLiteDSN(filepath.Join(t.TempDir(), "damaged.db"), "_pragma=busy_timeout(5000)"))
	if err != nil {
		t.Fatal(err)
	}
	defer damagedDB.Close()
	if _, err := damagedDB.ExecContext(ctx, `CREATE TABLE partial_schema_marker (id INTEGER)`); err != nil {
		t.Fatal(err)
	}
	if err := applyMigrations(ctx, damagedDB, coreMigrations, false); err == nil {
		t.Fatal("damaged unversioned database was mistaken for a fresh database")
	}
}

func TestSessionMessageMigrationSevenFromVersionFivePreservesRows(t *testing.T) {
	ctx := context.Background()
	dbPath := filepath.Join(t.TempDir(), "legacy-v5.db")
	db, err := sql.Open(sqliteDriver, buildSQLiteDSN(dbPath, "_pragma=busy_timeout(5000)"))
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	if err := applyMigrations(ctx, db, coreMigrations[:5], false); err != nil {
		t.Fatalf("apply core migrations 1-5: %v", err)
	}
	if _, err := db.ExecContext(ctx, `INSERT INTO users(id, username, password_hash, role, disabled, created_at, updated_at) VALUES ('legacy-user','legacy','x','admin',0,'2026-01-01T00:00:00Z','2026-01-01T00:00:00Z')`); err != nil {
		t.Fatal(err)
	}
	if _, err := db.ExecContext(ctx, `PRAGMA user_version = 5`); err != nil {
		t.Fatal(err)
	}
	if err := applyMigrations(ctx, db, coreMigrations, false); err != nil {
		t.Fatalf("apply migration 6: %v", err)
	}
	var version int
	var username string
	if err := db.QueryRowContext(ctx, `PRAGMA user_version`).Scan(&version); err != nil {
		t.Fatal(err)
	}
	if err := db.QueryRowContext(ctx, `SELECT username FROM users WHERE id = 'legacy-user'`).Scan(&username); err != nil {
		t.Fatal(err)
	}
	if version != maxMigrationVersion(coreMigrations) || username != "legacy" {
		t.Fatalf("migration result version=%d username=%q", version, username)
	}
	var columnCount int
	if err := db.QueryRowContext(ctx, `SELECT COUNT(*) FROM pragma_table_info('prompt_queue') WHERE name = 'operation_id'`).Scan(&columnCount); err != nil {
		t.Fatal(err)
	}
	if columnCount != 1 {
		t.Fatal("migration 6 did not add prompt_queue.operation_id")
	}
}

func TestSessionMessageOperationRollsBackReceiptWhenCommandInsertFails(t *testing.T) {
	st := openTestStore(t)
	seedMessageOperation(t, st)
	if _, err := st.writer.ExecContext(context.Background(), `CREATE TRIGGER reject_session_message_command BEFORE INSERT ON commands BEGIN SELECT RAISE(ABORT, 'injected command failure'); END`); err != nil {
		t.Fatalf("create failure trigger: %v", err)
	}
	_, err := AcceptSessionMessageOperation(context.Background(), st, AcceptSessionMessageInput{
		OperatorID: "operator-a", SessionID: "session-a", ClientToken: "atomic-failure-token", Text: "must roll back",
	})
	if err == nil {
		t.Fatal("expected injected command failure")
	}
	var operationCount, commandCount int
	if err := st.reader.QueryRowContext(context.Background(), `SELECT COUNT(*) FROM session_message_operations`).Scan(&operationCount); err != nil {
		t.Fatal(err)
	}
	if err := st.reader.QueryRowContext(context.Background(), `SELECT COUNT(*) FROM commands`).Scan(&commandCount); err != nil {
		t.Fatal(err)
	}
	if operationCount != 0 || commandCount != 0 {
		t.Fatalf("failed transaction left rows: operations=%d commands=%d", operationCount, commandCount)
	}
}

func TestAcceptSessionMessageAdoptsExactLegacyCommandWithoutRedispatch(t *testing.T) {
	st := openTestStore(t)
	seedMessageOperation(t, st)
	legacyCommand, created, err := st.CreateOrGetCommand(context.Background(), CommandRecord{
		ClientToken: "legacy-browser-token", NodeID: "node-operations", SessionID: "session-a",
		Action: "session.send", Args: json.RawMessage(`{"session_id":"session-a","native_id":"native-session-a","engine":"claude_code","text":"legacy body"}`),
		Status: "dispatched", CreatedBy: "operator-a",
	})
	if err != nil || !created {
		t.Fatalf("create legacy command: created=%t err=%v", created, err)
	}
	operation, err := AcceptSessionMessageOperation(context.Background(), st, AcceptSessionMessageInput{
		OperatorID: "operator-a", SessionID: "session-a", ClientToken: "legacy-browser-token", Text: "legacy body",
	})
	if err != nil {
		t.Fatalf("adopt exact legacy command: %v", err)
	}
	if operation.Created || operation.OperationID == "" || operation.CommandID != legacyCommand.ID || operation.ReceiptState != "dispatched" || operation.ProjectionPending {
		t.Fatalf("legacy adoption returned unexpected operation: %+v", operation)
	}
	changed, err := AcceptSessionMessageOperation(context.Background(), st, AcceptSessionMessageInput{
		OperatorID: "operator-a", SessionID: "session-a", ClientToken: "legacy-browser-token", Text: "different legacy body",
	})
	if !errors.Is(err, ErrConflict) || changed.OperationID != "" {
		t.Fatalf("changed legacy replay=%+v err=%v, want generic conflict", changed, err)
	}
	var commandCount int
	if err := st.reader.QueryRowContext(context.Background(), `SELECT COUNT(*) FROM commands WHERE action = 'session.send'`).Scan(&commandCount); err != nil {
		t.Fatal(err)
	}
	if commandCount != 1 {
		t.Fatalf("legacy adoption created another command: count=%d", commandCount)
	}
}

func TestApplyMigrationsFailureRollsBackDDLAndVersion(t *testing.T) {
	ctx := context.Background()
	db, err := sql.Open(sqliteDriver, buildSQLiteDSN(filepath.Join(t.TempDir(), "rollback.db"), "_pragma=busy_timeout(5000)"))
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	if err := applyMigrations(ctx, db, coreMigrations[:6], false); err != nil {
		t.Fatalf("apply schema through v5: %v", err)
	}
	if _, err := db.ExecContext(ctx, `ALTER TABLE prompt_queue ADD COLUMN operation_id TEXT`); err != nil {
		t.Fatalf("inject partially applied v6 column: %v", err)
	}
	if err := applyMigrations(ctx, db, coreMigrations, false); err == nil {
		t.Fatal("expected duplicate-column migration failure")
	}
	var version int
	if err := db.QueryRowContext(ctx, `PRAGMA user_version`).Scan(&version); err != nil {
		t.Fatal(err)
	}
	if version != 6 {
		t.Fatalf("failed migration changed user_version to %d", version)
	}
	var operationTableCount int
	if err := db.QueryRowContext(ctx, `SELECT COUNT(*) FROM sqlite_master WHERE type = 'table' AND name = 'session_message_operations'`).Scan(&operationTableCount); err != nil {
		t.Fatal(err)
	}
	if operationTableCount != 0 {
		t.Fatalf("failed migration retained operation table DDL: %d", operationTableCount)
	}
}

func TestDurableQueuePopAtomicallyCreatesFrozenCommand(t *testing.T) {
	st := openTestStore(t)
	seedMessageOperation(t, st)
	ctx := context.Background()
	input := AcceptSessionMessageInput{OperatorID: "operator-a", SessionID: "session-running", ClientToken: "frozen-queue", Text: "frozen prompt", Options: SessionMessageOptions{Model: "original-model", AccountSlot: 0, AccountSlotExplicit: true}}
	op, err := AcceptSessionMessageOperation(ctx, st, input)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := st.writer.ExecContext(ctx, `UPDATE sessions SET model = 'new-model', account_slot = 3, status = 'idle' WHERE id = ?`, input.SessionID); err != nil {
		t.Fatal(err)
	}
	item, ok, err := st.PopNextQueuedPrompt(ctx, input.SessionID)
	if err != nil || !ok {
		t.Fatalf("pop=%+v ok=%v err=%v", item, ok, err)
	}
	replay, err := AcceptSessionMessageOperation(ctx, st, input)
	if err != nil {
		t.Fatal(err)
	}
	if replay.Command == nil || replay.CommandID == "" || replay.QueueItemID != op.QueueItemID {
		t.Fatalf("pop committed without linked command: %+v", replay)
	}
	var args protocol.SessionSendArgs
	if err := json.Unmarshal(replay.Command.Args, &args); err != nil {
		t.Fatal(err)
	}
	if args.Model != "original-model" || args.AccountSlot != 0 || !args.AccountSlotExplicit || args.Text != input.Text {
		t.Fatalf("queue changed frozen execution: %+v", args)
	}
	if err := st.DeletePromptQueueItem(ctx, input.SessionID, op.QueueItemID); !errors.Is(err, ErrConflict) {
		t.Fatalf("deleting dispatched queue = %v, want conflict", err)
	}
	afterDelete, err := AcceptSessionMessageOperation(ctx, st, input)
	if err != nil || afterDelete.ReceiptState == "cancelled" || afterDelete.CommandID != replay.CommandID {
		t.Fatalf("deleting dispatched queue cancelled execution: %+v err=%v", afterDelete, err)
	}
}

func TestUnprovableLegacyQueueTokenConflicts(t *testing.T) {
	st := openTestStore(t)
	seedMessageOperation(t, st)
	ctx := context.Background()
	item := PromptQueueItem{ID: "missing-queue", SessionID: "session-a", Prompt: "legacy body"}
	output, _ := json.Marshal(item)
	_, _, err := st.CreateOrGetCommand(ctx, CommandRecord{ClientToken: "old-queue-token", NodeID: "node-operations", SessionID: "session-a", Action: "session.queue", Args: json.RawMessage(`{"text":"legacy body"}`), Output: output, Status: "succeeded", CreatedBy: "operator-a"})
	if err != nil {
		t.Fatal(err)
	}
	op, err := AcceptSessionMessageOperation(ctx, st, AcceptSessionMessageInput{OperatorID: "operator-a", SessionID: "session-a", ClientToken: "old-queue-token", Text: "legacy body"})
	if !errors.Is(err, ErrConflict) || op.OperationID != "" {
		t.Fatalf("unproven legacy queue adopted: %+v err=%v", op, err)
	}
}

func TestCommandPruningPreservesPendingProjection(t *testing.T) {
	st := openTestStore(t)
	seedMessageOperation(t, st)
	ctx := context.Background()
	input := AcceptSessionMessageInput{OperatorID: "operator-a", SessionID: "session-a", ClientToken: "pending-prune", Text: "only remaining projection source"}
	op, err := AcceptSessionMessageOperation(ctx, st, input)
	if err != nil {
		t.Fatal(err)
	}
	if _, _, err := st.ApplyNodeCommandStatus(ctx, "node-operations", op.CommandID, input.SessionID, "succeeded", "", "", nil, nil); err != nil {
		t.Fatal(err)
	}
	if _, err := st.PruneCoreTables(ctx, time.Now().Add(40*24*time.Hour)); err != nil {
		t.Fatal(err)
	}
	replay, err := AcceptSessionMessageOperation(ctx, st, input)
	if err != nil || replay.Command == nil || replay.ProjectionText != input.Text {
		t.Fatalf("pruning lost pending projection: %+v err=%v", replay, err)
	}
	if err := st.MarkSessionMessageProjectionComplete(ctx, op.OperationID); err != nil {
		t.Fatal(err)
	}
	if _, err := st.PruneCoreTables(ctx, time.Now().Add(40*24*time.Hour)); err != nil {
		t.Fatal(err)
	}
	replay, err = AcceptSessionMessageOperation(ctx, st, input)
	if err != nil || replay.Command != nil || replay.CommandID != op.CommandID || replay.ReceiptState != "succeeded" || replay.Created {
		t.Fatalf("pruned command lost tombstone: %+v err=%v", replay, err)
	}
}

func TestDispatchStatusNeverRegressesNodeReceipt(t *testing.T) {
	st := openTestStore(t)
	seedMessageOperation(t, st)
	ctx := context.Background()
	op, err := AcceptSessionMessageOperation(ctx, st, AcceptSessionMessageInput{OperatorID: "operator-a", SessionID: "session-a", ClientToken: "ack-before-send-return", Text: "hello"})
	if err != nil {
		t.Fatal(err)
	}
	if _, _, err := st.ApplyNodeCommandStatus(ctx, "node-operations", op.CommandID, "session-a", "succeeded", "", "", nil, nil); err != nil {
		t.Fatal(err)
	}
	if err := st.UpdateCommandStatus(ctx, op.CommandID, "dispatched", "", "", nil, nil); err != nil {
		t.Fatal(err)
	}
	current, err := st.GetCommand(ctx, op.CommandID)
	if err != nil || current.Status != "succeeded" {
		t.Fatalf("dispatch overwrote node receipt: %+v err=%v", current, err)
	}
}

func TestQueuedSessionMessageReconnectSelectionExcludesUnknown(t *testing.T) {
	st := openTestStore(t)
	seedMessageOperation(t, st)
	ctx := context.Background()
	input := AcceptSessionMessageInput{OperatorID: "operator-a", SessionID: "session-a", ClientToken: "reconnect-first", Text: "queued until node reconnects"}
	op, err := AcceptSessionMessageOperation(ctx, st, input)
	if err != nil {
		t.Fatal(err)
	}
	queued, err := st.ListQueuedSessionMessageCommands(ctx, "node-operations", 10)
	if err != nil || len(queued) != 1 || queued[0].ID != op.CommandID {
		t.Fatalf("queued commands=%+v err=%v", queued, err)
	}
	claimed, err := st.ClaimSessionMessageDispatch(ctx, op.CommandID)
	if err != nil || !claimed {
		t.Fatalf("claim=%v err=%v", claimed, err)
	}
	queued, err = st.ListQueuedSessionMessageCommands(ctx, "node-operations", 10)
	if err != nil || len(queued) != 0 {
		t.Fatalf("ambiguous command became retryable: %+v err=%v", queued, err)
	}
	claimed, err = st.ClaimSessionMessageDispatch(ctx, op.CommandID)
	if err != nil || claimed {
		t.Fatalf("duplicate send claim=%v err=%v", claimed, err)
	}
}

func TestRollbackSessionMessageDispatchClaimOnlyReopensReplacement(t *testing.T) {
	st := openTestStore(t)
	seedMessageOperation(t, st)
	ctx := context.Background()
	op, err := AcceptSessionMessageOperation(ctx, st, AcceptSessionMessageInput{
		OperatorID: "operator-a", SessionID: "session-a", ClientToken: "replacement-rollback", Text: "retry after reconnect",
	})
	if err != nil {
		t.Fatal(err)
	}
	claimed, err := st.ClaimSessionMessageDispatch(ctx, op.CommandID)
	if err != nil || !claimed {
		t.Fatalf("claim=%v err=%v", claimed, err)
	}
	rolledBack, err := st.RollbackSessionMessageDispatchClaim(ctx, op.CommandID)
	if err != nil || !rolledBack {
		t.Fatalf("rollback=%v err=%v", rolledBack, err)
	}
	command, err := st.GetCommand(ctx, op.CommandID)
	if err != nil || command.Status != "pending" {
		t.Fatalf("command after rollback=%+v err=%v", command, err)
	}
	queued, err := st.ListQueuedSessionMessageCommands(ctx, "node-operations", 10)
	if err != nil || len(queued) != 1 || queued[0].ID != op.CommandID {
		t.Fatalf("rollback did not restore retry selection: %+v err=%v", queued, err)
	}
	if _, _, err := st.ApplyNodeCommandStatus(ctx, "node-operations", op.CommandID, "session-a", "succeeded", "", "late", nil, nil); err != nil {
		t.Fatalf("late receipt unexpectedly failed: %v", err)
	}
	rolledBack, err = st.RollbackSessionMessageDispatchClaim(ctx, op.CommandID)
	if err != nil || rolledBack {
		t.Fatalf("terminal command was reopened: rollback=%v err=%v", rolledBack, err)
	}
}

func TestRollbackSessionAnswerDispatchClaimOnlyReopensReplacement(t *testing.T) {
	st := openTestStore(t)
	seedMessageOperation(t, st)
	ctx := context.Background()
	command, _, err := st.CreateOrGetCommand(ctx, CommandRecord{
		ClientToken: "answer-replacement-rollback", NodeID: "node-operations", SessionID: "session-a",
		Action: "session.answer", Status: "pending",
	})
	if err != nil {
		t.Fatal(err)
	}
	claimed, err := st.ClaimPendingSessionAnswerDispatch(ctx, command.ID)
	if err != nil || !claimed {
		t.Fatalf("claim=%v err=%v", claimed, err)
	}
	rolledBack, err := st.RollbackSessionAnswerDispatchClaim(ctx, command.ID)
	if err != nil || !rolledBack {
		t.Fatalf("rollback=%v err=%v", rolledBack, err)
	}
	current, err := st.GetCommand(ctx, command.ID)
	if err != nil || current.Status != "pending" {
		t.Fatalf("answer after rollback=%+v err=%v", current, err)
	}
	if _, _, err := st.ApplyNodeCommandStatus(ctx, "node-operations", command.ID, "session-a", "succeeded", "", "late", nil, nil); err != nil {
		t.Fatalf("late answer receipt unexpectedly failed: %v", err)
	}
	rolledBack, err = st.RollbackSessionAnswerDispatchClaim(ctx, command.ID)
	if err != nil || rolledBack {
		t.Fatalf("terminal answer was reopened: rollback=%v err=%v", rolledBack, err)
	}
}

func TestAcceptedQueueCancellationRetainsProjectionSource(t *testing.T) {
	st := openTestStore(t)
	seedMessageOperation(t, st)
	ctx := context.Background()
	input := AcceptSessionMessageInput{OperatorID: "operator-a", SessionID: "session-running", ClientToken: "cancel-queue-before-drain", Text: "retained for projection"}
	op, err := AcceptSessionMessageOperation(ctx, st, input)
	if err != nil {
		t.Fatal(err)
	}
	if err := st.UpdatePromptQueueItem(ctx, input.SessionID, op.QueueItemID, "", "changed body", 0); !errors.Is(err, ErrConflict) {
		t.Fatalf("edit accepted body=%v", err)
	}
	if err := st.DeletePromptQueueItem(ctx, input.SessionID, op.QueueItemID); err != nil {
		t.Fatal(err)
	}
	replay, err := AcceptSessionMessageOperation(ctx, st, input)
	if err != nil || replay.ReceiptState != "cancelled" || replay.ProjectionText != input.Text || !replay.ProjectionPending {
		t.Fatalf("cancelled receipt lost pending projection: %+v err=%v", replay, err)
	}
	if err := st.MarkSessionMessageProjectionComplete(ctx, op.OperationID); err != nil {
		t.Fatal(err)
	}
	if err := st.DeletePromptQueueItem(ctx, input.SessionID, op.QueueItemID); err != nil {
		t.Fatal(err)
	}
}

func TestNativeAGYAccountCannotBeReboundByAppendOrRuntimeUpdate(t *testing.T) {
	st := openTestStore(t)
	seedMessageOperation(t, st)
	ctx := context.Background()
	sess, err := st.UpsertSession(ctx, SessionRecord{ID: "agy-pinned", NodeID: "node-operations", Engine: protocol.EngineAGY, Source: protocol.SourceNativeAgent, NativeID: "native-pinned", AccountSlot: 2, Status: protocol.StatusIdle, Capabilities: protocol.SessionCapabilities{Send: true}})
	if err != nil {
		t.Fatal(err)
	}
	for _, change := range []SessionMessageOptions{{AccountSlot: 3}, {RotationGroup: "other"}} {
		_, err := AcceptSessionMessageOperation(ctx, st, AcceptSessionMessageInput{OperatorID: "operator-a", SessionID: sess.ID, ClientToken: "rebind", Text: "hello", Options: change})
		if err == nil {
			t.Fatal("native append changed account binding")
		}
		if err := st.UpdateSessionRuntimeMeta(ctx, sess.ID, change.AccountSlot, change.RotationGroup, "", "", ""); err == nil {
			t.Fatal("runtime update changed native account")
		}
	}
	got, err := st.GetSession(ctx, sess.ID)
	if err != nil || got.AccountSlot != 2 || got.RotationGroup != "" {
		t.Fatalf("binding mutated: %+v %v", got, err)
	}
	var n int
	if err := st.writer.QueryRow(`SELECT COUNT(*) FROM session_message_operations WHERE session_id=?`, sess.ID).Scan(&n); err != nil || n != 0 {
		t.Fatalf("rejected rebind left operation: %d %v", n, err)
	}
	receipt, err := AcceptSessionMessageOperation(ctx, st, AcceptSessionMessageInput{OperatorID: "operator-a", SessionID: sess.ID, ClientToken: "rebind", Text: "hello", Options: SessionMessageOptions{AccountSlot: 2}})
	if err != nil || receipt.CommandID == "" {
		t.Fatalf("correct binding could not use unconsumed token: %+v %v", receipt, err)
	}
}
