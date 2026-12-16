package store

import (
	"context"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestReconcileStaleCommandsAndSessionRecovery(t *testing.T) {
	st := openTestStore(t)
	ctx := context.Background()
	seedMessageOperation(t, st)

	now := time.Now().UTC().Truncate(time.Millisecond)
	staleTime := now.Add(-3 * time.Hour)
	freshTime := now.Add(-15 * time.Minute)
	finishedPast := now.Add(-4 * time.Hour)
	cutoff := now.Add(-2 * time.Hour)

	// Create linked session_message_operations via AcceptSessionMessageOperation while session-a is idle
	// so commands are created directly (not queued in prompt_queue).
	opPending, err := AcceptSessionMessageOperation(ctx, st, AcceptSessionMessageInput{
		OperatorID:  "operator-a",
		SessionID:   "session-a",
		ClientToken: "stale-op-pending",
		Text:        "stale pending turn",
	})
	if err != nil {
		t.Fatalf("accept opPending: %v", err)
	}
	opDispatched, err := AcceptSessionMessageOperation(ctx, st, AcceptSessionMessageInput{
		OperatorID:  "operator-a",
		SessionID:   "session-a",
		ClientToken: "stale-op-dispatched",
		Text:        "stale dispatched turn",
	})
	if err != nil {
		t.Fatalf("accept opDispatched: %v", err)
	}
	opRunning, err := AcceptSessionMessageOperation(ctx, st, AcceptSessionMessageInput{
		OperatorID:  "operator-a",
		SessionID:   "session-a",
		ClientToken: "stale-op-running",
		Text:        "stale running turn",
	})
	if err != nil {
		t.Fatalf("accept opRunning: %v", err)
	}
	opDispatchUnknownState, err := AcceptSessionMessageOperation(ctx, st, AcceptSessionMessageInput{
		OperatorID:  "operator-a",
		SessionID:   "session-a",
		ClientToken: "stale-op-dispatch-unknown-receipt",
		Text:        "stale dispatch_unknown receipt turn",
	})
	if err != nil {
		t.Fatalf("accept opDispatchUnknownState: %v", err)
	}
	opFresh, err := AcceptSessionMessageOperation(ctx, st, AcceptSessionMessageInput{
		OperatorID:  "operator-a",
		SessionID:   "session-b",
		ClientToken: "fresh-op-running",
		Text:        "fresh running turn",
	})
	if err != nil {
		t.Fatalf("accept opFresh: %v", err)
	}
	for _, op := range []SessionMessageOperation{opPending, opDispatched, opRunning, opDispatchUnknownState, opFresh} {
		if op.CommandID == "" {
			t.Fatalf("expected non-empty CommandID for operation %s", op.OperationID)
		}
	}

	// Mark session-a as stale running so we can verify ReconcileStaleCommands unblocks ReconcileStaleRunningSessions.
	if _, err := st.UpsertSession(ctx, SessionRecord{
		ID:        "session-a",
		NodeID:    "node-operations",
		Source:    protocol.SourceNativeAgent,
		Engine:    protocol.EngineClaudeCode,
		NativeID:  "native-session-a",
		Title:     "session-a",
		Status:    protocol.StatusRunning,
		UpdatedAt: staleTime,
	}); err != nil {
		t.Fatalf("UpsertSession session-a: %v", err)
	}

	// Age stale commands and adjust statuses/receipt_states explicitly.
	staleTimeStr := formatTime(staleTime)
	freshTimeStr := formatTime(freshTime)

	if _, err := st.writer.ExecContext(ctx, `UPDATE commands SET status = 'pending', updated_at = ? WHERE id = ?`, staleTimeStr, opPending.CommandID); err != nil {
		t.Fatal(err)
	}
	if _, err := st.writer.ExecContext(ctx, `UPDATE commands SET status = 'dispatched', updated_at = ? WHERE id = ?`, staleTimeStr, opDispatched.CommandID); err != nil {
		t.Fatal(err)
	}
	if _, err := st.writer.ExecContext(ctx, `UPDATE session_message_operations SET receipt_state = 'dispatched', updated_at = ? WHERE operation_id = ?`, staleTimeStr, opDispatched.OperationID); err != nil {
		t.Fatal(err)
	}
	if _, err := st.writer.ExecContext(ctx, `UPDATE commands SET status = 'running', updated_at = ? WHERE id = ?`, staleTimeStr, opRunning.CommandID); err != nil {
		t.Fatal(err)
	}
	if _, err := st.writer.ExecContext(ctx, `UPDATE session_message_operations SET receipt_state = 'running', updated_at = ? WHERE operation_id = ?`, staleTimeStr, opRunning.OperationID); err != nil {
		t.Fatal(err)
	}
	if _, err := st.writer.ExecContext(ctx, `UPDATE commands SET status = 'dispatched', updated_at = ? WHERE id = ?`, staleTimeStr, opDispatchUnknownState.CommandID); err != nil {
		t.Fatal(err)
	}
	if _, err := st.writer.ExecContext(ctx, `UPDATE session_message_operations SET receipt_state = 'dispatch_unknown', updated_at = ? WHERE operation_id = ?`, staleTimeStr, opDispatchUnknownState.OperationID); err != nil {
		t.Fatal(err)
	}
	if _, err := st.writer.ExecContext(ctx, `UPDATE commands SET status = 'running', updated_at = ? WHERE id = ?`, freshTimeStr, opFresh.CommandID); err != nil {
		t.Fatal(err)
	}
	if _, err := st.writer.ExecContext(ctx, `UPDATE session_message_operations SET receipt_state = 'running', updated_at = ? WHERE operation_id = ?`, freshTimeStr, opFresh.OperationID); err != nil {
		t.Fatal(err)
	}

	// Additional commands: stale terminal command and stale command with non-nil finished_at must remain untouched.
	cmdTerminal, _, err := st.CreateOrGetCommand(ctx, CommandRecord{
		ID:          "cmd-stale-succeeded",
		ClientToken: "tok-stale-succeeded",
		NodeID:      "node-operations",
		SessionID:   "session-a",
		Action:      "session.send",
		Status:      "succeeded",
		UpdatedAt:   staleTime,
		FinishedAt:  &finishedPast,
	})
	if err != nil {
		t.Fatal(err)
	}
	cmdFinishedNonNull, _, err := st.CreateOrGetCommand(ctx, CommandRecord{
		ID:          "cmd-stale-with-finished",
		ClientToken: "tok-stale-with-finished",
		NodeID:      "node-operations",
		SessionID:   "session-b",
		Action:      "session.send",
		Status:      "running",
		UpdatedAt:   staleTime,
		FinishedAt:  &finishedPast,
	})
	if err != nil {
		t.Fatal(err)
	}

	// Before ReconcileStaleCommands, ReconcileStaleRunningSessions cannot recover session-a because stale commands are still active.
	blockedAffected, err := st.ReconcileStaleRunningSessions(ctx, now.Add(-30*time.Minute))
	if err != nil {
		t.Fatalf("ReconcileStaleRunningSessions before command reconcile: %v", err)
	}
	if blockedAffected != 0 {
		t.Fatalf("expected 0 reconciled sessions while stale commands are active, got %d", blockedAffected)
	}

	// Run ReconcileStaleCommands: 4 stale active commands (with finished_at IS NULL) must transition.
	cmdAffected, err := st.ReconcileStaleCommands(ctx, cutoff)
	if err != nil {
		t.Fatalf("ReconcileStaleCommands: %v", err)
	}
	if cmdAffected != 4 {
		t.Fatalf("ReconcileStaleCommands affected = %d, want 4", cmdAffected)
	}

	for _, id := range []string{opPending.CommandID, opDispatched.CommandID, opRunning.CommandID, opDispatchUnknownState.CommandID} {
		cmd, err := st.GetCommand(ctx, id)
		if err != nil {
			t.Fatalf("GetCommand(%s): %v", id, err)
		}
		if cmd.Status != "failed" || cmd.ErrorCode != "stale_timeout" || cmd.Message != "command timed out without terminal result from node" || cmd.FinishedAt == nil {
			t.Fatalf("stale command %s not reconciled as expected: %+v", id, cmd)
		}
	}

	for _, opID := range []string{opPending.OperationID, opDispatched.OperationID, opRunning.OperationID, opDispatchUnknownState.OperationID} {
		var receiptState string
		if err := st.reader.QueryRowContext(ctx, `SELECT receipt_state FROM session_message_operations WHERE operation_id = ?`, opID).Scan(&receiptState); err != nil {
			t.Fatalf("query receipt_state(%s): %v", opID, err)
		}
		if receiptState != "failed" {
			t.Fatalf("operation %s receipt_state = %q, want failed", opID, receiptState)
		}
	}

	// Fresh active command and linked operation must remain untouched.
	freshCmd, err := st.GetCommand(ctx, opFresh.CommandID)
	if err != nil {
		t.Fatalf("GetCommand fresh: %v", err)
	}
	if freshCmd.Status != "running" || freshCmd.ErrorCode != "" || freshCmd.FinishedAt != nil {
		t.Fatalf("fresh command unexpectedly modified: %+v", freshCmd)
	}
	var freshReceipt string
	if err := st.reader.QueryRowContext(ctx, `SELECT receipt_state FROM session_message_operations WHERE operation_id = ?`, opFresh.OperationID).Scan(&freshReceipt); err != nil {
		t.Fatal(err)
	}
	if freshReceipt != "running" {
		t.Fatalf("fresh operation receipt_state = %q, want running", freshReceipt)
	}

	// Terminal command and command with non-nil finished_at must remain untouched.
	gotTerm, err := st.GetCommand(ctx, cmdTerminal.ID)
	if err != nil {
		t.Fatal(err)
	}
	if gotTerm.Status != "succeeded" || gotTerm.ErrorCode != "" {
		t.Fatalf("terminal command unexpectedly modified: %+v", gotTerm)
	}
	gotFin, err := st.GetCommand(ctx, cmdFinishedNonNull.ID)
	if err != nil {
		t.Fatal(err)
	}
	if gotFin.Status != "running" || gotFin.ErrorCode != "" {
		t.Fatalf("command with finished_at unexpectedly modified: %+v", gotFin)
	}

	// Subsequent ReconcileStaleRunningSessions now recovers session-a to idle.
	sessAffected, err := st.ReconcileStaleRunningSessions(ctx, now.Add(-30*time.Minute))
	if err != nil {
		t.Fatalf("ReconcileStaleRunningSessions after command reconcile: %v", err)
	}
	if sessAffected != 1 {
		t.Fatalf("expected 1 reconciled session after stale commands cleared, got %d", sessAffected)
	}
	sessA, err := st.GetSession(ctx, "session-a")
	if err != nil {
		t.Fatal(err)
	}
	if sessA.Status != protocol.StatusIdle {
		t.Fatalf("session-a status = %q, want idle", sessA.Status)
	}

	// Running ReconcileStaleCommands again is idempotent (0 rows affected).
	secondAffected, err := st.ReconcileStaleCommands(ctx, cutoff)
	if err != nil {
		t.Fatalf("second ReconcileStaleCommands: %v", err)
	}
	if secondAffected != 0 {
		t.Fatalf("second ReconcileStaleCommands affected = %d, want 0", secondAffected)
	}
}
