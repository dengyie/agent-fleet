package store

import (
	"context"
	"errors"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestSetSessionPinnedAndOrdering(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	node, err := s.UpsertNode(ctx, NodeRecord{
		ID:        "node-pin-1",
		Name:      "pin-node",
		PublicKey: "pk-pin-1",
		Status:    "online",
	})
	if err != nil {
		t.Fatalf("UpsertNode: %v", err)
	}

	older := time.Date(2027, 1, 1, 10, 0, 0, 0, time.UTC)
	newer := older.Add(2 * time.Hour)

	sOld, err := s.UpsertSession(ctx, SessionRecord{
		ID:        "sess-pin-old",
		NodeID:    node.ID,
		Source:    protocol.SourceNativeAgent,
		Engine:    protocol.EngineCodex,
		NativeID:  "nat-pin-old",
		Title:     "Older session",
		Status:    protocol.StatusIdle,
		UpdatedAt: older,
	})
	if err != nil {
		t.Fatalf("UpsertSession older: %v", err)
	}
	sNew, err := s.UpsertSession(ctx, SessionRecord{
		ID:        "sess-pin-new",
		NodeID:    node.ID,
		Source:    protocol.SourceNativeAgent,
		Engine:    protocol.EngineClaudeCode,
		NativeID:  "nat-pin-new",
		Title:     "Newer session",
		Status:    protocol.StatusIdle,
		UpdatedAt: newer,
	})
	if err != nil {
		t.Fatalf("UpsertSession newer: %v", err)
	}

	if _, err := s.SetSessionPinned(ctx, "missing-session", true); !errors.Is(err, ErrNotFound) {
		t.Fatalf("expected ErrNotFound for missing session, got %v", err)
	}

	pinned, err := s.SetSessionPinned(ctx, sOld.ID, true)
	if err != nil {
		t.Fatalf("SetSessionPinned(true): %v", err)
	}
	if !pinned.Pinned {
		t.Fatalf("expected Pinned=true, got %+v", pinned)
	}
	if !pinned.UpdatedAt.Equal(sOld.UpdatedAt) {
		t.Fatalf("expected updated_at preserved (%v), got %v", sOld.UpdatedAt, pinned.UpdatedAt)
	}

	listed, err := s.ListSessions(ctx, SessionFilter{NodeID: node.ID})
	if err != nil {
		t.Fatalf("ListSessions: %v", err)
	}
	if len(listed) != 2 || listed[0].ID != sOld.ID || listed[1].ID != sNew.ID {
		t.Fatalf("expected pinned session first (%s, %s), got %+v", sOld.ID, sNew.ID, listed)
	}

	page, err := s.ListSessionDirectoryPage(ctx, "", 0, 0, 10)
	if err != nil {
		t.Fatalf("ListSessionDirectoryPage: %v", err)
	}
	foundPinned := false
	for _, item := range page.Sessions {
		if item.ID == sOld.ID {
			foundPinned = item.Pinned
		}
	}
	if !foundPinned {
		t.Fatalf("expected directory page to carry pinned=true for %s", sOld.ID)
	}

	unpinned, err := s.SetSessionPinned(ctx, sOld.ID, false)
	if err != nil {
		t.Fatalf("SetSessionPinned(false): %v", err)
	}
	if unpinned.Pinned {
		t.Fatalf("expected Pinned=false, got %+v", unpinned)
	}

	listedAfter, err := s.ListSessions(ctx, SessionFilter{NodeID: node.ID})
	if err != nil {
		t.Fatalf("ListSessions after unpin: %v", err)
	}
	if len(listedAfter) != 2 || listedAfter[0].ID != sNew.ID || listedAfter[1].ID != sOld.ID {
		t.Fatalf("expected newer session first after unpin, got %+v", listedAfter)
	}
}
