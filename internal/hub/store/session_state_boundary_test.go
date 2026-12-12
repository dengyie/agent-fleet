package store

import (
	"context"
	"errors"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestUpsertDiscoveredSessionPreservesWaitingInput(t *testing.T) {
	st := openTestStore(t)
	ctx := context.Background()
	if _, err := st.UpsertNode(ctx, NodeRecord{ID: "node-waiting-input", Name: "node-waiting-input", Status: "online"}); err != nil {
		t.Fatal(err)
	}
	if _, err := st.UpsertSession(ctx, SessionRecord{
		ID: "waiting-input-session", NodeID: "node-waiting-input", Engine: protocol.EngineClaudeCode,
		Source: protocol.SourceNativeAgent, NativeID: "native-waiting-input", Status: protocol.StatusWaitingInput,
		Title: "waiting", Capabilities: protocol.SessionCapabilities{Question: true},
	}); err != nil {
		t.Fatal(err)
	}

	observed, created, err := st.UpsertDiscoveredSession(ctx, "node-waiting-input", DiscoveredSessionInput{
		NativeID: "native-waiting-input", Engine: protocol.EngineClaudeCode, Status: protocol.StatusIdle,
		Title: "discovered", UpdatedAt: time.Now().UTC(),
	})
	if err != nil {
		t.Fatal(err)
	}
	if created {
		t.Fatal("existing session was treated as a new discovery")
	}
	if observed.Status != protocol.StatusWaitingInput {
		t.Fatalf("discovery changed waiting_input to %q", observed.Status)
	}
}

func TestPopNextQueuedPromptRejectsDisabledHeadAndDrainsNext(t *testing.T) {
	st := openTestStore(t)
	seedMessageOperation(t, st)
	ctx := context.Background()
	first, err := AcceptSessionMessageOperation(ctx, st, AcceptSessionMessageInput{
		OperatorID: "operator-a", SessionID: "session-running", ClientToken: "disabled-head-1", Text: "first",
		Options: SessionMessageOptions{AccountSlot: 2, AccountSlotExplicit: true},
	})
	if err != nil {
		t.Fatal(err)
	}
	second, err := AcceptSessionMessageOperation(ctx, st, AcceptSessionMessageInput{
		OperatorID: "operator-b", SessionID: "session-running", ClientToken: "disabled-head-2", Text: "second",
		Options: SessionMessageOptions{AccountSlot: 2, AccountSlotExplicit: true},
	})
	if err != nil {
		t.Fatal(err)
	}
	if first.QueueItemID == "" || second.QueueItemID == "" {
		t.Fatalf("expected queued operations: %+v %+v", first, second)
	}
	if err := st.SetUserDisabled(ctx, "operator-a", true); err != nil {
		t.Fatal(err)
	}
	if err := st.UpdateSessionStatus(ctx, "session-running", protocol.StatusIdle, 0); err != nil {
		t.Fatal(err)
	}

	item, ok, rejected, err := st.PopNextQueuedPromptWithRejected(ctx, "session-running")
	if err != nil || !ok {
		t.Fatalf("pop after disabled head = item=%+v ok=%v err=%v", item, ok, err)
	}
	if len(rejected) != 1 || rejected[0].ID != first.QueueItemID || rejected[0].Status != "rejected" || rejected[0].UpdatedAt.IsZero() {
		t.Fatalf("disabled head rejection=%+v, want one terminal item with updated_at", rejected)
	}
	if item.ID != second.QueueItemID || item.Prompt != "second" {
		t.Fatalf("disabled head blocked later queue item: %+v", item)
	}
	_, err = AcceptSessionMessageOperation(ctx, st, AcceptSessionMessageInput{
		OperatorID: "operator-a", SessionID: "session-running", ClientToken: "disabled-head-1", Text: "first",
		Options: SessionMessageOptions{AccountSlot: 2, AccountSlotExplicit: true},
	})
	// A disabled operator cannot recover receipt details through the public
	// operation path; inspect the durable rows below instead.
	if !errors.Is(err, ErrOperatorUnauthorized) {
		t.Fatalf("disabled replay err=%v", err)
	}
	op, err := loadOperationForTest(st, ctx, first.OperationID)
	if err != nil {
		t.Fatal(err)
	}
	if op.ReceiptState != "rejected" {
		t.Fatalf("disabled head receipt state=%q, want rejected", op.ReceiptState)
	}
	queued, err := st.ListPromptQueue(ctx, "session-running")
	if err != nil {
		t.Fatal(err)
	}
	for _, q := range queued {
		if q.ID == first.QueueItemID && q.Status == "queued" {
			t.Fatalf("disabled head remained queued: %+v", queued)
		}
	}
}

func loadOperationForTest(st *Store, ctx context.Context, operationID string) (SessionMessageOperation, error) {
	op, err := scanSessionMessageOperation(st.reader.QueryRowContext(ctx, sessionMessageOperationSelect+` WHERE operation_id = ?`, operationID))
	if err != nil {
		return SessionMessageOperation{}, err
	}
	if err := loadOperationReceiptDB(ctx, st.reader, &op); err != nil {
		return SessionMessageOperation{}, err
	}
	return op, nil
}
