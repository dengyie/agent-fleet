package store

import (
	"context"
	"errors"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestV64MigrationAndSessionArchiveLifecycle(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	var userVersion int
	if err := s.reader.QueryRowContext(ctx, "PRAGMA user_version").Scan(&userVersion); err != nil {
		t.Fatalf("PRAGMA user_version: %v", err)
	}
	if userVersion != 11 {
		t.Fatalf("expected user_version=11, got %d", userVersion)
	}

	node, err := s.UpsertNode(ctx, NodeRecord{
		ID:        "node-v64",
		Name:      "v64-node",
		PublicKey: "pk-v64",
		Status:    "online",
	})
	if err != nil {
		t.Fatalf("UpsertNode: %v", err)
	}

	now := time.Date(2026, 12, 7, 15, 0, 0, 0, time.UTC)
	s1, err := s.UpsertSession(ctx, SessionRecord{
		ID:        "sess-arch-1",
		NodeID:    node.ID,
		Source:    protocol.SourceNativeAgent,
		Engine:    protocol.EngineClaudeCode,
		NativeID:  "nat-arch-1",
		Title:     "Archive me",
		Status:    protocol.StatusIdle,
		UpdatedAt: now.Add(-48 * time.Hour),
	})
	if err != nil {
		t.Fatalf("UpsertSession s1: %v", err)
	}
	s2, err := s.UpsertSession(ctx, SessionRecord{
		ID:        "sess-active-2",
		NodeID:    node.ID,
		Source:    protocol.SourceNativeAgent,
		Engine:    protocol.EngineCodex,
		NativeID:  "nat-active-2",
		Title:     "Stay active",
		Status:    protocol.StatusIdle,
		UpdatedAt: now,
	})
	if err != nil {
		t.Fatalf("UpsertSession s2: %v", err)
	}

	// SetSessionArchived on missing ID returns ErrNotFound.
	if _, err := s.SetSessionArchived(ctx, "does-not-exist", true); !errors.Is(err, ErrNotFound) {
		t.Fatalf("expected ErrNotFound for missing session, got %v", err)
	}

	// Archive s1.
	archivedRec, err := s.SetSessionArchived(ctx, s1.ID, true)
	if err != nil {
		t.Fatalf("SetSessionArchived(true): %v", err)
	}
	if !archivedRec.Archived || archivedRec.ArchivedAt == nil {
		t.Fatalf("expected archived=true and archived_at set, got %+v", archivedRec)
	}

	gotS1, err := s.GetSession(ctx, s1.ID)
	if err != nil || !gotS1.Archived || gotS1.ArchivedAt == nil {
		t.Fatalf("GetSession archived mismatch: %+v (%v)", gotS1, err)
	}

	// ListSessions hides archived sessions by default.
	defaultList, err := s.ListSessions(ctx, SessionFilter{NodeID: node.ID})
	if err != nil {
		t.Fatalf("ListSessions: %v", err)
	}
	if len(defaultList) != 1 || defaultList[0].ID != s2.ID {
		t.Fatalf("expected only non-archived session s2, got %+v", defaultList)
	}

	// ListSessionsWithOptions(false) returns non-archived + archivedCount=1.
	activeOnly, archCount, err := s.ListSessionsWithOptions(ctx, SessionFilter{NodeID: node.ID}, false)
	if err != nil {
		t.Fatalf("ListSessionsWithOptions(false): %v", err)
	}
	if len(activeOnly) != 1 || activeOnly[0].ID != s2.ID || archCount != 1 {
		t.Fatalf("ListSessionsWithOptions(false) mismatch: len=%d archCount=%d", len(activeOnly), archCount)
	}

	// ListSessionsWithOptions(true) returns both + archivedCount=1.
	withArchived, archCount2, err := s.ListSessionsWithOptions(ctx, SessionFilter{NodeID: node.ID}, true)
	if err != nil {
		t.Fatalf("ListSessionsWithOptions(true): %v", err)
	}
	if len(withArchived) != 2 || archCount2 != 1 {
		t.Fatalf("ListSessionsWithOptions(true) mismatch: len=%d archCount=%d", len(withArchived), archCount2)
	}

	// CRITICAL: UpsertDiscoveredSession MUST preserve archived=1 and archived_at on sync!
	synced, created, err := s.UpsertDiscoveredSession(ctx, node.ID, DiscoveredSessionInput{
		NativeID:  "nat-arch-1",
		Engine:    protocol.EngineClaudeCode,
		Title:     "Discovered sync",
		Status:    protocol.StatusStopped,
		UpdatedAt: now.Add(-1 * time.Hour),
	})
	if err != nil || created {
		t.Fatalf("UpsertDiscoveredSession: created=%v err=%v", created, err)
	}
	if !synced.Archived || synced.ArchivedAt == nil {
		t.Fatalf("UpsertDiscoveredSession reset archived state: %+v", synced)
	}
	reloaded, err := s.GetSession(ctx, s1.ID)
	if err != nil || !reloaded.Archived || reloaded.ArchivedAt == nil {
		t.Fatalf("expected archived=1 preserved in DB after sync, got %+v (%v)", reloaded, err)
	}

	// Unarchive s1.
	unarchivedRec, err := s.SetSessionArchived(ctx, s1.ID, false)
	if err != nil {
		t.Fatalf("SetSessionArchived(false): %v", err)
	}
	if unarchivedRec.Archived || unarchivedRec.ArchivedAt != nil {
		t.Fatalf("expected archived=false and archived_at=nil, got %+v", unarchivedRec)
	}
	_, archCount3, err := s.ListSessionsWithOptions(ctx, SessionFilter{}, false)
	if err != nil || archCount3 != 0 {
		t.Fatalf("expected archivedCount=0 after unarchive, got %d (%v)", archCount3, err)
	}
}

func TestV64BatchArchiveSessions(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	// Validation: neither sessionIDs nor olderThan returns an error.
	if _, err := s.BatchArchiveSessions(ctx, []string{" ", ""}, nil, "", "", true); err == nil {
		t.Fatal("expected error when neither sessionIDs nor olderThan provided")
	}

	node, err := s.UpsertNode(ctx, NodeRecord{
		ID:        "node-batch",
		Name:      "batch-node",
		PublicKey: "pk-batch",
		Status:    "online",
	})
	if err != nil {
		t.Fatalf("UpsertNode: %v", err)
	}

	now := time.Date(2026, 12, 7, 16, 0, 0, 0, time.UTC)
	oldTime := now.Add(-10 * 24 * time.Hour)
	cutoff := now.Add(-7 * 24 * time.Hour)

	createSess := func(id string, engine protocol.Engine, status protocol.SessionStatus, updated time.Time) {
		t.Helper()
		if _, err := s.UpsertSession(ctx, SessionRecord{
			ID:        id,
			NodeID:    node.ID,
			Source:    protocol.SourceNativeAgent,
			Engine:    engine,
			NativeID:  "nat-" + id,
			Title:     id,
			Status:    status,
			UpdatedAt: updated,
		}); err != nil {
			t.Fatalf("UpsertSession %s: %v", id, err)
		}
	}

	createSess("old-idle-codex", protocol.EngineCodex, protocol.StatusIdle, oldTime)
	createSess("old-stopped-claude", protocol.EngineClaudeCode, protocol.StatusStopped, oldTime)
	createSess("old-running-codex", protocol.EngineCodex, protocol.StatusRunning, oldTime)
	createSess("old-approval-codex", protocol.EngineCodex, protocol.StatusWaitingApproval, oldTime)
	createSess("recent-idle-codex", protocol.EngineCodex, protocol.StatusIdle, now)

	// 1. Batch archive by olderThan + engine filter skips running and waiting_approval.
	affected, err := s.BatchArchiveSessions(ctx, nil, &cutoff, string(protocol.EngineCodex), "", true)
	if err != nil {
		t.Fatalf("BatchArchiveSessions(olderThan, codex): %v", err)
	}
	if affected != 1 {
		t.Fatalf("expected 1 archived session (old-idle-codex), got %d", affected)
	}

	checkArchived := func(id string, want bool) {
		t.Helper()
		rec, err := s.GetSession(ctx, id)
		if err != nil {
			t.Fatalf("GetSession(%s): %v", id, err)
		}
		if rec.Archived != want {
			t.Fatalf("session %s archived=%v, want %v", id, rec.Archived, want)
		}
	}

	checkArchived("old-idle-codex", true)
	checkArchived("old-stopped-claude", false)
	checkArchived("old-running-codex", false)
	checkArchived("old-approval-codex", false)
	checkArchived("recent-idle-codex", false)

	// 2. Batch archive by explicit sessionIDs (trimmed, ignoring blanks).
	affectedIDs, err := s.BatchArchiveSessions(ctx, []string{"  old-stopped-claude ", "", "recent-idle-codex"}, nil, "", "", true)
	if err != nil {
		t.Fatalf("BatchArchiveSessions(ids): %v", err)
	}
	if affectedIDs != 2 {
		t.Fatalf("expected 2 archived by ID, got %d", affectedIDs)
	}
	checkArchived("old-stopped-claude", true)
	checkArchived("recent-idle-codex", true)

	// 3. Batch unarchive by IDs.
	unarchivedIDs, err := s.BatchArchiveSessions(ctx, []string{"old-idle-codex", "recent-idle-codex"}, nil, "", "", false)
	if err != nil {
		t.Fatalf("BatchArchiveSessions(unarchive ids): %v", err)
	}
	if unarchivedIDs != 2 {
		t.Fatalf("expected 2 unarchived by ID, got %d", unarchivedIDs)
	}
	checkArchived("old-idle-codex", false)
	checkArchived("recent-idle-codex", false)
}
