package store

import (
	"context"
	"errors"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestReconcileStaleCommandsReturningIDsIncludesDispatchUnknown(t *testing.T) {
	st := openTestStore(t)
	ctx := context.Background()
	seedMessageOperation(t, st)

	now := time.Now().UTC().Truncate(time.Millisecond)
	staleTime := now.Add(-3 * time.Hour)
	cutoff := now.Add(-2 * time.Hour)

	cmd, _, err := st.CreateOrGetCommand(ctx, CommandRecord{
		ID:          "cmd-stale-dispatch-unknown",
		ClientToken: "tok-stale-dispatch-unknown",
		NodeID:      "node-operations",
		SessionID:   "session-a",
		Action:      "session.send",
		Status:      "dispatch_unknown",
		UpdatedAt:   staleTime,
	})
	if err != nil {
		t.Fatalf("CreateOrGetCommand: %v", err)
	}

	ids, err := st.ReconcileStaleCommandsReturningIDs(ctx, cutoff)
	if err != nil {
		t.Fatalf("ReconcileStaleCommandsReturningIDs: %v", err)
	}
	if len(ids) != 1 || ids[0] != cmd.ID {
		t.Fatalf("reconciled IDs = %v, want [%s]", ids, cmd.ID)
	}

	got, err := st.GetCommand(ctx, cmd.ID)
	if err != nil {
		t.Fatalf("GetCommand: %v", err)
	}
	if got.Status != "failed" || got.ErrorCode != "stale_timeout" || got.FinishedAt == nil {
		t.Fatalf("unexpected reconciled command: %+v", got)
	}
}

func TestUpdateMemoryConflictPreservesOriginalRow(t *testing.T) {
	st := openTestStore(t)
	ctx := context.Background()

	m1, err := st.UpsertMemory(ctx, MemoryRecord{
		Scope:   "global",
		Key:     "alpha",
		Content: "original alpha",
		Tags:    []string{"v1"},
	})
	if err != nil {
		t.Fatalf("UpsertMemory m1: %v", err)
	}
	m2, err := st.UpsertMemory(ctx, MemoryRecord{
		Scope:   "global",
		Key:     "beta",
		Content: "original beta",
		Tags:    []string{"v1"},
	})
	if err != nil {
		t.Fatalf("UpsertMemory m2: %v", err)
	}

	_, err = st.UpdateMemory(ctx, m1.ID, MemoryRecord{
		Scope:   "global",
		Key:     m2.Key,
		Content: "colliding update",
	})
	if !errors.Is(err, ErrConflict) {
		t.Fatalf("expected ErrConflict, got %v", err)
	}

	memories, err := st.ListMemories(ctx, "global", "", "")
	if err != nil {
		t.Fatalf("ListMemories: %v", err)
	}
	if len(memories) != 2 {
		t.Fatalf("expected both memories preserved, got %d: %+v", len(memories), memories)
	}
	byID := make(map[string]MemoryRecord, len(memories))
	for _, m := range memories {
		byID[m.ID] = m
	}
	if byID[m1.ID].Key != "alpha" || byID[m1.ID].Content != "original alpha" {
		t.Fatalf("m1 was corrupted on conflict: %+v", byID[m1.ID])
	}
	if byID[m2.ID].Key != "beta" || byID[m2.ID].Content != "original beta" {
		t.Fatalf("m2 was corrupted on conflict: %+v", byID[m2.ID])
	}
}

func TestListSessionDirectoryPageSingleJoinPagination(t *testing.T) {
	st := openTestStore(t)
	ctx := context.Background()
	if _, err := st.UpsertNode(ctx, NodeRecord{ID: "node-dir-join", Name: "dir-join", PublicKey: "pk", Status: "online"}); err != nil {
		t.Fatal(err)
	}
	for i := 0; i < 5; i++ {
		if _, err := st.UpsertSession(ctx, SessionRecord{
			ID:        "sess-join-" + string(rune('a'+i)),
			NodeID:    "node-dir-join",
			Source:    protocol.SourceNativeAgent,
			Engine:    protocol.EngineCodex,
			Title:     "Join Session",
			Status:    protocol.StatusIdle,
			UpdatedAt: time.Now().UTC().Add(time.Duration(i) * time.Second),
		}); err != nil {
			t.Fatal(err)
		}
	}

	page1, err := st.ListSessionDirectoryPage(ctx, "", 0, 0, 3)
	if err != nil {
		t.Fatalf("page1: %v", err)
	}
	if len(page1.Sessions) != 3 || !page1.HasMore {
		t.Fatalf("unexpected page1: len=%d hasMore=%v", len(page1.Sessions), page1.HasMore)
	}
	page2, err := st.ListSessionDirectoryPage(ctx, page1.Generation, page1.SnapshotSeq, page1.LastSeq, 3)
	if err != nil {
		t.Fatalf("page2: %v", err)
	}
	if len(page2.Sessions) != 2 || page2.HasMore {
		t.Fatalf("unexpected page2: len=%d hasMore=%v", len(page2.Sessions), page2.HasMore)
	}
}

func TestInsertCachedEventsKeyedHubCursor(t *testing.T) {
	st := openTestStore(t)
	ctx := context.Background()
	ev := protocol.TranscriptEvent{
		EventID:      "ev-keyed-1",
		SessionID:    "sess-keyed",
		Seq:          1,
		Kind:         "assistant_message",
		IngestionKey: "ing-key-1",
		Payload:      []byte(`{"text":"hello"}`),
		EmittedAt:    time.Now().UTC(),
	}

	batch1 := []protocol.TranscriptEvent{ev}
	if err := st.AppendCachedEventsWithClass(ctx, batch1, "live"); err != nil {
		t.Fatalf("first AppendCachedEventsWithClass: %v", err)
	}
	if batch1[0].HubCursor <= 0 {
		t.Fatalf("expected non-zero HubCursor on fresh keyed insert, got %+v", batch1[0])
	}

	batch2 := []protocol.TranscriptEvent{ev}
	if err := st.AppendCachedEventsWithClass(ctx, batch2, "live"); err != nil {
		t.Fatalf("duplicate AppendCachedEventsWithClass: %v", err)
	}
	if batch2[0].HubCursor != batch1[0].HubCursor {
		t.Fatalf("expected canonical HubCursor %d on duplicate keyed insert, got %+v", batch1[0].HubCursor, batch2[0])
	}
}

func TestPruneCoreTablesRemovesDispatchUnknownRejectedAndResolvedIncidents(t *testing.T) {
	st := openTestStore(t)
	ctx := context.Background()
	seedMessageOperation(t, st)

	now := time.Now().UTC()
	old35d := now.Add(-35 * 24 * time.Hour)
	old100d := now.Add(-100 * 24 * time.Hour)

	for _, pair := range []struct {
		id     string
		status string
	}{
		{"cmd-old-rejected", "rejected"},
		{"cmd-old-unknown", "dispatch_unknown"},
	} {
		if _, _, err := st.CreateOrGetCommand(ctx, CommandRecord{
			ID:          pair.id,
			ClientToken: pair.id,
			NodeID:      "node-operations",
			SessionID:   "session-a",
			Action:      "session.send",
			Status:      pair.status,
			UpdatedAt:   old35d,
			CreatedAt:   old35d,
		}); err != nil {
			t.Fatal(err)
		}
	}

	if _, err := st.writer.ExecContext(ctx,
		`INSERT INTO incidents (id, node_id, severity, title, summary, status, opened_at, resolved_at) VALUES (?, ?, 'warning', 'old', '', 'resolved', ?, ?)`,
		"inc-old-resolved", "node-operations", formatTime(old100d), formatTime(old100d),
	); err != nil {
		t.Fatal(err)
	}

	affected, err := st.PruneCoreTables(ctx, now)
	if err != nil {
		t.Fatalf("PruneCoreTables: %v", err)
	}
	if affected < 3 {
		t.Fatalf("expected at least 3 rows pruned, got %d", affected)
	}
	for _, id := range []string{"cmd-old-rejected", "cmd-old-unknown"} {
		if _, err := st.GetCommand(ctx, id); !errors.Is(err, ErrNotFound) {
			t.Fatalf("expected %s pruned, got err=%v", id, err)
		}
	}
}
