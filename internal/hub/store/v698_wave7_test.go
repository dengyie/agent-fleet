package store

import (
	"context"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestBatchArchiveSessionsReturningWorktrees(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	node, err := s.UpsertNode(ctx, NodeRecord{
		ID:        "node-w7-batch",
		Name:      "wave7-batch-node",
		PublicKey: "pk-w7-batch",
		Status:    "online",
	})
	if err != nil {
		t.Fatalf("UpsertNode: %v", err)
	}

	oldTime := time.Now().UTC().Add(-10 * 24 * time.Hour)
	seed := []struct {
		id          string
		engine      protocol.Engine
		status      protocol.SessionStatus
		useWorktree bool
		nodeID      string
		archived    bool
	}{
		{"w7-id-wt-clean", protocol.EngineCodex, protocol.StatusIdle, true, node.ID, false},
		{"w7-id-wt-run", protocol.EngineCodex, protocol.StatusRunning, true, node.ID, false},
		{"w7-id-plain", protocol.EngineCodex, protocol.StatusIdle, false, node.ID, false},
		{"w7-id-already", protocol.EngineCodex, protocol.StatusIdle, true, node.ID, true},
		{"w7-age-wt-codex", protocol.EngineCodex, protocol.StatusIdle, true, node.ID, false},
		{"w7-age-wt-claude", protocol.EngineClaudeCode, protocol.StatusIdle, true, node.ID, false},
		{"w7-age-plain-codex", protocol.EngineCodex, protocol.StatusIdle, false, node.ID, false},
		{"w7-age-wt-running", protocol.EngineCodex, protocol.StatusRunning, true, node.ID, false},
	}
	for _, tc := range seed {
		_, err := s.UpsertSession(ctx, SessionRecord{
			ID:          tc.id,
			NodeID:      tc.nodeID,
			Source:      protocol.SourceNativeAgent,
			Engine:      tc.engine,
			Project:     "demo",
			WorkDir:     "/tmp/wt/" + tc.id,
			Title:       tc.id,
			Status:      tc.status,
			UseWorktree: tc.useWorktree,
			Archived:    tc.archived,
		})
		if err != nil {
			t.Fatalf("UpsertSession %s: %v", tc.id, err)
		}
		if _, err := s.writer.ExecContext(ctx, `UPDATE sessions SET updated_at = ? WHERE id = ?`, formatTime(oldTime), tc.id); err != nil {
			t.Fatalf("set updated_at %s: %v", tc.id, err)
		}
	}

	// 1. session_ids mode: archives 3 unarchived sessions, returns only non-running worktree candidate.
	affected, cands, err := s.BatchArchiveSessionsReturningWorktrees(
		ctx,
		[]string{"w7-id-wt-clean", "w7-id-wt-run", "w7-id-plain", "w7-id-already"},
		nil,
		"",
		"",
		true,
	)
	if err != nil {
		t.Fatalf("BatchArchiveSessionsReturningWorktrees by ID: %v", err)
	}
	if affected != 3 {
		t.Fatalf("expected affected=3, got %d", affected)
	}
	if len(cands) != 1 || cands[0].ID != "w7-id-wt-clean" || !cands[0].UseWorktree {
		t.Fatalf("unexpected candidates by ID: %+v", cands)
	}

	// 2. older_than + engine mode: skips running & wrong engine, returns only w7-age-wt-codex.
	cutoff := time.Now().UTC().Add(-7 * 24 * time.Hour)
	affected, cands, err = s.BatchArchiveSessionsReturningWorktrees(
		ctx,
		nil,
		&cutoff,
		string(protocol.EngineCodex),
		"",
		true,
	)
	if err != nil {
		t.Fatalf("BatchArchiveSessionsReturningWorktrees by age: %v", err)
	}
	if affected != 2 {
		t.Fatalf("expected affected=2 (w7-age-wt-codex + w7-age-plain-codex), got %d", affected)
	}
	if len(cands) != 1 || cands[0].ID != "w7-age-wt-codex" {
		t.Fatalf("unexpected candidates by age: %+v", cands)
	}
}
