package store

import (
	"context"
	"errors"
	"fmt"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestCreateFirstAdminUserAtomic(t *testing.T) {
	st, err := Open(t.TempDir())
	if err != nil {
		t.Fatalf("Open: %v", err)
	}
	t.Cleanup(func() { _ = st.Close() })

	ctx := context.Background()
	const workers = 8
	var (
		wg        sync.WaitGroup
		succeeded atomic.Int64
		conflicts atomic.Int64
		otherErr  atomic.Int64
	)

	start := make(chan struct{})
	for i := 0; i < workers; i++ {
		wg.Add(1)
		go func(idx int) {
			defer wg.Done()
			<-start
			_, err := st.CreateFirstAdminUser(ctx, User{
				Username:     fmt.Sprintf("admin-%d", idx),
				PasswordHash: "hashed-pw",
				Role:         "admin",
			})
			switch {
			case err == nil:
				succeeded.Add(1)
			case errors.Is(err, ErrConflict):
				conflicts.Add(1)
			default:
				t.Errorf("worker %d unexpected error: %v", idx, err)
				otherErr.Add(1)
			}
		}(i)
	}
	close(start)
	wg.Wait()

	if succeeded.Load() != 1 || conflicts.Load() != workers-1 || otherErr.Load() != 0 {
		t.Fatalf("expected 1 success / %d conflicts / 0 other errors, got %d / %d / %d",
			workers-1, succeeded.Load(), conflicts.Load(), otherErr.Load())
	}
	count, err := st.CountUsers(ctx)
	if err != nil {
		t.Fatalf("CountUsers: %v", err)
	}
	if count != 1 {
		t.Fatalf("expected CountUsers == 1, got %d", count)
	}
}

func TestPendingApprovalsCRUDAndCascade(t *testing.T) {
	st, err := Open(t.TempDir())
	if err != nil {
		t.Fatalf("Open: %v", err)
	}
	t.Cleanup(func() { _ = st.Close() })

	ctx := context.Background()
	sess1, err := st.UpsertSession(ctx, SessionRecord{
		ID:     "sess-pa-1",
		Source: protocol.SourceNativeAgent,
		Engine: protocol.EngineClaudeCode,
		Title:  "PA 1",
		Status: protocol.StatusWaitingApproval,
	})
	if err != nil {
		t.Fatalf("UpsertSession sess1: %v", err)
	}
	sess2, err := st.UpsertSession(ctx, SessionRecord{
		ID:     "sess-pa-2",
		Source: protocol.SourceNativeAgent,
		Engine: protocol.EngineClaudeCode,
		Title:  "PA 2",
		Status: protocol.StatusWaitingApproval,
	})
	if err != nil {
		t.Fatalf("UpsertSession sess2: %v", err)
	}

	t0 := time.Now().UTC().Truncate(time.Second)
	if err := st.SavePendingApproval(ctx, protocol.ApprovalRequestPayload{
		SessionID: sess1.ID,
		RequestID: "req-1",
		ToolName:  "bash",
		Summary:   "initial",
		CreatedAt: t0,
	}); err != nil {
		t.Fatalf("SavePendingApproval: %v", err)
	}
	// Overwrite via ON CONFLICT.
	if err := st.SavePendingApproval(ctx, protocol.ApprovalRequestPayload{
		SessionID: sess1.ID,
		RequestID: "req-1",
		ToolName:  "bash",
		Summary:   "updated",
		CreatedAt: t0,
	}); err != nil {
		t.Fatalf("SavePendingApproval update: %v", err)
	}
	if err := st.SavePendingApproval(ctx, protocol.ApprovalRequestPayload{
		SessionID: sess1.ID,
		RequestID: "req-2",
		ToolName:  "write",
		Summary:   "second",
		CreatedAt: t0.Add(time.Second),
	}); err != nil {
		t.Fatalf("SavePendingApproval req-2: %v", err)
	}
	if err := st.SavePendingApproval(ctx, protocol.ApprovalRequestPayload{
		SessionID: sess2.ID,
		RequestID: "req-3",
		ToolName:  "bash",
		Summary:   "cascade target",
		CreatedAt: t0.Add(2 * time.Second),
	}); err != nil {
		t.Fatalf("SavePendingApproval req-3: %v", err)
	}

	list, err := st.ListPendingApprovals(ctx)
	if err != nil {
		t.Fatalf("ListPendingApprovals: %v", err)
	}
	if len(list) != 3 {
		t.Fatalf("expected 3 pending approvals, got %d", len(list))
	}
	if list[0].Summary != "updated" {
		t.Fatalf("expected overwritten summary 'updated', got %q", list[0].Summary)
	}

	if err := st.DeletePendingApproval(ctx, sess1.ID, "req-1"); err != nil {
		t.Fatalf("DeletePendingApproval: %v", err)
	}
	list, err = st.ListPendingApprovals(ctx)
	if err != nil {
		t.Fatalf("ListPendingApprovals after delete: %v", err)
	}
	if len(list) != 2 {
		t.Fatalf("expected 2 pending approvals after delete, got %d", len(list))
	}

	if err := st.ClearPendingApprovals(ctx, sess1.ID); err != nil {
		t.Fatalf("ClearPendingApprovals: %v", err)
	}
	list, err = st.ListPendingApprovals(ctx)
	if err != nil {
		t.Fatalf("ListPendingApprovals after clear: %v", err)
	}
	if len(list) != 1 || list[0].SessionID != sess2.ID {
		t.Fatalf("expected only sess2 approval remaining, got %+v", list)
	}

	// Verify ON DELETE CASCADE from sessions table.
	if _, err := st.writer.ExecContext(ctx, `DELETE FROM sessions WHERE id = ?`, sess2.ID); err != nil {
		t.Fatalf("delete session for cascade: %v", err)
	}
	list, err = st.ListPendingApprovals(ctx)
	if err != nil {
		t.Fatalf("ListPendingApprovals after cascade: %v", err)
	}
	if len(list) != 0 {
		t.Fatalf("expected 0 pending approvals after session delete cascade, got %+v", list)
	}
}
