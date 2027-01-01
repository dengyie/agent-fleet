package store

import (
	"context"
	"errors"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestUpdateSessionTitle(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	node, err := s.UpsertNode(ctx, NodeRecord{
		ID:        "node-w8-rename",
		Name:      "wave8-rename-node",
		PublicKey: "pk-w8-rename",
		Status:    "online",
	})
	if err != nil {
		t.Fatalf("UpsertNode: %v", err)
	}

	orig, err := s.UpsertSession(ctx, SessionRecord{
		ID:      "sess-w8-rename-1",
		NodeID:  node.ID,
		Source:  protocol.SourceNativeAgent,
		Engine:  protocol.EngineCodex,
		Project: "agent-fleet",
		Title:   "Original Title",
		Status:  protocol.StatusIdle,
	})
	if err != nil {
		t.Fatalf("UpsertSession: %v", err)
	}

	time.Sleep(5 * time.Millisecond)

	updated, err := s.UpdateSessionTitle(ctx, orig.ID, "Renamed Title")
	if err != nil {
		t.Fatalf("UpdateSessionTitle: %v", err)
	}
	if updated.Title != "Renamed Title" {
		t.Fatalf("expected Title=%q, got %q", "Renamed Title", updated.Title)
	}
	if updated.UpdatedAt.Before(orig.UpdatedAt) {
		t.Fatalf("expected UpdatedAt %v >= %v", updated.UpdatedAt, orig.UpdatedAt)
	}
	if updated.Project != orig.Project || updated.Engine != orig.Engine || updated.Status != orig.Status {
		t.Fatalf("expected non-title metadata preserved: got %+v vs orig %+v", updated, orig)
	}

	persisted, err := s.GetSession(ctx, orig.ID)
	if err != nil {
		t.Fatalf("GetSession: %v", err)
	}
	if persisted.Title != "Renamed Title" {
		t.Fatalf("expected persisted Title=%q, got %q", "Renamed Title", persisted.Title)
	}

	if _, err := s.UpdateSessionTitle(ctx, "non-existent-session", "Nope"); !errors.Is(err, ErrNotFound) {
		t.Fatalf("expected ErrNotFound for missing session, got %v", err)
	}
	if _, err := s.UpdateSessionTitle(ctx, "   ", "Nope"); !errors.Is(err, ErrNotFound) {
		t.Fatalf("expected ErrNotFound for blank session ID, got %v", err)
	}
}
