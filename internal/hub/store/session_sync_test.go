package store

import (
	"context"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestUpsertDiscoveredSessionPreservesErrorAgainstStaleIdle(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	node, err := s.UpsertNode(ctx, NodeRecord{
		ID:        "node-error-sync",
		Name:      "error-sync-node",
		PublicKey: "pk-error-sync",
		Status:    "online",
	})
	if err != nil {
		t.Fatalf("UpsertNode: %v", err)
	}

	errorAt := time.Date(2026, 12, 13, 18, 0, 0, 0, time.UTC)
	sess, err := s.UpsertSession(ctx, SessionRecord{
		ID:        "sess-error-guard",
		NodeID:    node.ID,
		Source:    protocol.SourceAssistant,
		Engine:    protocol.EngineAGY,
		NativeID:  "nat-error-guard-1",
		Status:    protocol.StatusError,
		Title:     "Errored turn",
		UpdatedAt: errorAt,
	})
	if err != nil {
		t.Fatalf("UpsertSession: %v", err)
	}

	// Stale and equal-timestamp StatusIdle discoveries must NOT overwrite StatusError -> StatusIdle.
	for _, ts := range []time.Time{errorAt.Add(-2 * time.Minute), errorAt} {
		got, created, err := s.UpsertDiscoveredSession(ctx, node.ID, DiscoveredSessionInput{
			NativeID:  "nat-error-guard-1",
			Engine:    protocol.EngineAGY,
			Status:    protocol.StatusIdle,
			UpdatedAt: ts,
		})
		if err != nil || created {
			t.Fatalf("UpsertDiscoveredSession(%v): created=%v err=%v", ts, created, err)
		}
		if got.Status != protocol.StatusError {
			t.Fatalf("expected StatusError preserved for UpdatedAt=%v (existing=%v), got %q", ts, errorAt, got.Status)
		}
		if !got.UpdatedAt.Equal(sess.UpdatedAt) {
			t.Fatalf("expected UpdatedAt preserved at %v, got %v", sess.UpdatedAt, got.UpdatedAt)
		}
	}

	// Strictly newer StatusIdle discovery (UpdatedAt > existing.UpdatedAt) transitions StatusError -> StatusIdle.
	newerAt := errorAt.Add(time.Second)
	gotNewer, created, err := s.UpsertDiscoveredSession(ctx, node.ID, DiscoveredSessionInput{
		NativeID:  "nat-error-guard-1",
		Engine:    protocol.EngineAGY,
		Status:    protocol.StatusIdle,
		UpdatedAt: newerAt,
	})
	if err != nil || created {
		t.Fatalf("UpsertDiscoveredSession(newer): created=%v err=%v", created, err)
	}
	if gotNewer.Status != protocol.StatusIdle {
		t.Fatalf("expected StatusIdle for newer UpdatedAt=%v, got %q", newerAt, gotNewer.Status)
	}
	if !gotNewer.UpdatedAt.Equal(newerAt) {
		t.Fatalf("expected UpdatedAt=%v, got %v", newerAt, gotNewer.UpdatedAt)
	}

	reloaded, err := s.GetSession(ctx, sess.ID)
	if err != nil {
		t.Fatalf("GetSession: %v", err)
	}
	if reloaded.Status != protocol.StatusIdle || !reloaded.UpdatedAt.Equal(newerAt) {
		t.Fatalf("persisted session mismatch: %+v", reloaded)
	}
}
