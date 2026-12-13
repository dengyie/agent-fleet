package store

import (
	"context"
	"encoding/json"
	"errors"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestPhase1MigrationColumnsAndSessionDiscovery(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	// Verify v2+ migration version and new columns exist.
	var ver int
	if err := s.reader.QueryRowContext(ctx, "PRAGMA user_version").Scan(&ver); err != nil {
		t.Fatalf("read user_version: %v", err)
	}
	if ver < 2 {
		t.Fatalf("expected core user_version >= 2, got %d", ver)
	}

	node, err := s.UpsertNode(ctx, NodeRecord{
		ID:        "node-disc",
		Name:      "disc-box",
		PublicKey: "pk-disc",
		Status:    "online",
	})
	if err != nil {
		t.Fatalf("UpsertNode: %v", err)
	}

	// Multiple sessions with empty native_id are allowed by partial unique index.
	if _, err := s.UpsertSession(ctx, SessionRecord{
		ID:      "empty-native-1",
		NodeID:  node.ID,
		Source:  protocol.SourceAssistant,
		Engine:  protocol.EngineClaudeCode,
		WorkDir: "/repo/one",
		Title:   "One",
	}); err != nil {
		t.Fatalf("UpsertSession empty native 1: %v", err)
	}
	if _, err := s.UpsertSession(ctx, SessionRecord{
		ID:      "empty-native-2",
		NodeID:  node.ID,
		Source:  protocol.SourceAssistant,
		Engine:  protocol.EngineClaudeCode,
		WorkDir: "/repo/two",
		Title:   "Two",
	}); err != nil {
		t.Fatalf("UpsertSession empty native 2: %v", err)
	}

	got1, err := s.GetSession(ctx, "empty-native-1")
	if err != nil || got1.WorkDir != "/repo/one" {
		t.Fatalf("expected WorkDir /repo/one, got %+v (%v)", got1, err)
	}

	// UpdateSessionNativeRef updates only non-empty fields and returns ErrNotFound when missing.
	if err := s.UpdateSessionNativeRef(ctx, "empty-native-1", "nat-100", ""); err != nil {
		t.Fatalf("UpdateSessionNativeRef: %v", err)
	}
	got1, err = s.GetSession(ctx, "empty-native-1")
	if err != nil || got1.NativeID != "nat-100" || got1.WorkDir != "/repo/one" {
		t.Fatalf("expected native_id=nat-100 and preserved work_dir=/repo/one, got %+v (%v)", got1, err)
	}
	if err := s.UpdateSessionNativeRef(ctx, "empty-native-1", "", "/repo/one-updated"); err != nil {
		t.Fatalf("UpdateSessionNativeRef workdir only: %v", err)
	}
	got1, err = s.GetSession(ctx, "empty-native-1")
	if err != nil || got1.NativeID != "nat-100" || got1.WorkDir != "/repo/one-updated" {
		t.Fatalf("expected preserved native_id and updated work_dir, got %+v (%v)", got1, err)
	}
	if err := s.UpdateSessionNativeRef(ctx, "missing-id", "nat-x", "/x"); !errors.Is(err, ErrNotFound) {
		t.Fatalf("expected ErrNotFound for missing session, got %v", err)
	}

	// UpsertDiscoveredSession inserts new native_agent session on first sight.
	t1 := time.Date(2026, 5, 1, 10, 0, 0, 0, time.UTC)
	disc1, created, err := s.UpsertDiscoveredSession(ctx, node.ID, DiscoveredSessionInput{
		NativeID:    "codex-thread-42",
		Engine:      protocol.EngineCodex,
		Project:     "fleet",
		Title:       "Initial discovery",
		Status:      protocol.StatusRunning,
		AccountSlot: 1,
		WorkDir:     "/workspace/fleet",
		Capabilities: protocol.SessionCapabilities{
			Send: true, Stop: true, DiffReview: true,
		},
		UpdatedAt: t1,
	})
	if err != nil || !created {
		t.Fatalf("UpsertDiscoveredSession create failed: created=%v err=%v", created, err)
	}
	if disc1.Source != protocol.SourceNativeAgent || disc1.WorkDir != "/workspace/fleet" {
		t.Fatalf("unexpected discovered session: %+v", disc1)
	}

	// Second discovery with same (node_id, engine, native_id) preserves running status,
	// preserves existing non-empty metadata, and merges richer capabilities.
	t2 := t1.Add(2 * time.Minute)
	disc2, created2, err := s.UpsertDiscoveredSession(ctx, node.ID, DiscoveredSessionInput{
		NativeID:    "codex-thread-42",
		Engine:      protocol.EngineCodex,
		Project:     "other-project",
		Title:       "Updated title",
		Status:      protocol.StatusIdle,
		AccountSlot: 2,
		WorkDir:     "/workspace/fleet-wt",
		Capabilities: protocol.SessionCapabilities{
			Send: true, Queue: true, DiffReview: true,
		},
		UpdatedAt: t2,
	})
	if err != nil || created2 {
		t.Fatalf("UpsertDiscoveredSession update failed: created=%v err=%v", created2, err)
	}
	if disc2.ID != disc1.ID || disc2.Source != disc1.Source || !disc2.CreatedAt.Equal(disc1.CreatedAt) {
		t.Fatalf("expected id/source/created_at preserved: first=%+v second=%+v", disc1, disc2)
	}
	if disc2.Title != "Initial discovery" || disc2.Status != protocol.StatusRunning || disc2.AccountSlot != 1 || disc2.WorkDir != "/workspace/fleet" || disc2.Project != "fleet" {
		t.Fatalf("expected existing status and non-empty metadata preserved on discovered session: %+v", disc2)
	}
	if !disc2.Capabilities.Stop || !disc2.Capabilities.Queue {
		t.Fatalf("expected merged capabilities (stop + queue), got %+v", disc2.Capabilities)
	}
}

func TestPopNextQueuedPrompt(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	sess, err := s.UpsertSession(ctx, SessionRecord{
		ID:     "sess-q",
		Source: protocol.SourceAssistant,
		Engine: protocol.EngineClaudeCode,
		Title:  "Queue test",
	})
	if err != nil {
		t.Fatalf("UpsertSession: %v", err)
	}

	// Empty queue returns ok=false.
	if _, ok, err := s.PopNextQueuedPrompt(ctx, sess.ID); err != nil || ok {
		t.Fatalf("expected empty queue ok=false, got ok=%v err=%v", ok, err)
	}

	base := time.Date(2026, 5, 1, 12, 0, 0, 0, time.UTC)
	// Insert items with explicit positions and a tie-break on position=2.
	pPos2Later, err := s.EnqueuePrompt(ctx, PromptQueueItem{
		SessionID: sess.ID, Position: 2, Prompt: "pos2-later", CreatedAt: base.Add(2 * time.Second),
	})
	if err != nil {
		t.Fatalf("EnqueuePrompt 1: %v", err)
	}
	pPos2Earlier, err := s.EnqueuePrompt(ctx, PromptQueueItem{
		SessionID: sess.ID, Position: 2, Prompt: "pos2-earlier", CreatedAt: base.Add(1 * time.Second),
	})
	if err != nil {
		t.Fatalf("EnqueuePrompt 2: %v", err)
	}
	pPos1Dispatched, err := s.EnqueuePrompt(ctx, PromptQueueItem{
		SessionID: sess.ID, Position: 1, Prompt: "already-dispatched", Status: "dispatched", CreatedAt: base,
	})
	if err != nil {
		t.Fatalf("EnqueuePrompt 3: %v", err)
	}
	_ = pPos1Dispatched

	pop1, ok1, err := s.PopNextQueuedPrompt(ctx, sess.ID)
	if err != nil || !ok1 || pop1.ID != pPos2Earlier.ID || pop1.Status != "dispatched" {
		t.Fatalf("expected pos2-earlier dispatched, got ok=%v item=%+v err=%v", ok1, pop1, err)
	}

	pop2, ok2, err := s.PopNextQueuedPrompt(ctx, sess.ID)
	if err != nil || !ok2 || pop2.ID != pPos2Later.ID || pop2.Status != "dispatched" {
		t.Fatalf("expected pos2-later dispatched, got ok=%v item=%+v err=%v", ok2, pop2, err)
	}

	if _, ok3, err := s.PopNextQueuedPrompt(ctx, sess.ID); err != nil || ok3 {
		t.Fatalf("expected queue exhausted ok=false, got ok=%v err=%v", ok3, err)
	}
}

func TestTurnResultsAndReviewComments(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	sess, err := s.UpsertSession(ctx, SessionRecord{
		ID:     "sess-turn",
		Source: protocol.SourceAssistant,
		Engine: protocol.EngineCodex,
		Title:  "Turn test",
	})
	if err != nil {
		t.Fatalf("UpsertSession: %v", err)
	}

	tr1, err := s.SaveTurnResult(ctx, TurnResultRecord{
		SessionID:    sess.ID,
		Summary:      "Added config fields",
		DiffStatJSON: json.RawMessage(`{"files":1,"insertions":12}`),
		DiffPatch:    "--- a/config.go\n+++ b/config.go\n+ReleasesDir string\n",
		TokensIn:     1000,
		TokensOut:    250,
		CostUSD:      0.015,
	})
	if err != nil {
		t.Fatalf("SaveTurnResult 1: %v", err)
	}
	if tr1.ID == "" || tr1.TurnIndex != 1 {
		t.Fatalf("expected auto ID and TurnIndex=1, got %+v", tr1)
	}

	tr2, err := s.SaveTurnResult(ctx, TurnResultRecord{
		SessionID: sess.ID,
		Summary:   "Added tests",
		DiffPatch: "--- a/config_test.go\n+++ b/config_test.go\n",
	})
	if err != nil {
		t.Fatalf("SaveTurnResult 2: %v", err)
	}
	if tr2.TurnIndex != 2 {
		t.Fatalf("expected auto TurnIndex=2, got %d", tr2.TurnIndex)
	}

	gotTurn, err := s.GetTurnResult(ctx, tr1.ID)
	if err != nil || gotTurn.DiffPatch != tr1.DiffPatch || gotTurn.CostUSD != 0.015 {
		t.Fatalf("GetTurnResult mismatch: %+v (%v)", gotTurn, err)
	}
	if _, err := s.GetTurnResult(ctx, "nonexistent"); !errors.Is(err, ErrNotFound) {
		t.Fatalf("expected ErrNotFound for missing turn result, got %v", err)
	}

	turns, err := s.ListTurnResults(ctx, sess.ID, 10)
	if err != nil || len(turns) != 2 || turns[0].TurnIndex != 2 || turns[1].TurnIndex != 1 {
		t.Fatalf("ListTurnResults mismatch: %+v (%v)", turns, err)
	}
	limited, err := s.ListTurnResults(ctx, sess.ID, 1)
	if err != nil || len(limited) != 1 || limited[0].TurnIndex != 2 {
		t.Fatalf("ListTurnResults limit=1 mismatch: %+v (%v)", limited, err)
	}

	// Review comments lifecycle
	c1, err := s.CreateReviewComment(ctx, ReviewCommentRecord{
		SessionID: sess.ID,
		TurnID:    tr1.ID,
		FilePath:  "config.go",
		LineStart: 10,
		LineEnd:   12,
		Body:      "Validate path is clean",
	})
	if err != nil {
		t.Fatalf("CreateReviewComment 1: %v", err)
	}
	c2, err := s.CreateReviewComment(ctx, ReviewCommentRecord{
		SessionID: sess.ID,
		TurnID:    tr1.ID,
		FilePath:  "config.go",
		LineStart: 20,
		LineEnd:   20,
		Body:      "Add doc comment",
	})
	if err != nil {
		t.Fatalf("CreateReviewComment 2: %v", err)
	}

	openComments, err := s.ListReviewComments(ctx, sess.ID, "open")
	if err != nil || len(openComments) != 2 {
		t.Fatalf("ListReviewComments open expected 2, got %d (%v)", len(openComments), err)
	}

	if err := s.UpdateReviewCommentStatus(ctx, sess.ID, c2.ID, "resolved"); err != nil {
		t.Fatalf("UpdateReviewCommentStatus: %v", err)
	}
	if err := s.UpdateReviewCommentStatus(ctx, sess.ID, "missing-comment", "resolved"); !errors.Is(err, ErrNotFound) {
		t.Fatalf("expected ErrNotFound for missing comment, got %v", err)
	}

	qItem, err := s.EnqueuePrompt(ctx, PromptQueueItem{SessionID: sess.ID, Prompt: "Fix review comment"})
	if err != nil {
		t.Fatalf("EnqueuePrompt: %v", err)
	}
	if err := s.MarkCommentsSentToQueue(ctx, []string{c1.ID}, qItem.ID); err != nil {
		t.Fatalf("MarkCommentsSentToQueue: %v", err)
	}

	sentComments, err := s.ListReviewComments(ctx, sess.ID, "sent")
	if err != nil || len(sentComments) != 1 || sentComments[0].ID != c1.ID || sentComments[0].SentQueueID != qItem.ID {
		t.Fatalf("expected sent comment linked to queue %s, got %+v (%v)", qItem.ID, sentComments, err)
	}
}

func TestProviderAccountsCRUD(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	acc1, err := s.UpsertProviderAccount(ctx, ProviderAccountRecord{
		Provider:       "anthropic",
		Label:          "Primary Claude",
		Slot:           1,
		CredentialsEnc: []byte("enc-secret-1"),
		MetadataJSON:   json.RawMessage(`{"tier":"max"}`),
	})
	if err != nil {
		t.Fatalf("UpsertProviderAccount 1: %v", err)
	}
	if acc1.ID == "" || acc1.Status != "active" {
		t.Fatalf("unexpected provider account 1: %+v", acc1)
	}

	acc2, err := s.UpsertProviderAccount(ctx, ProviderAccountRecord{
		Provider:       "openai",
		Label:          "Codex Slot 1",
		Slot:           1,
		CredentialsEnc: []byte("enc-secret-2"),
	})
	if err != nil {
		t.Fatalf("UpsertProviderAccount 2: %v", err)
	}

	// Upsert by (provider, slot) when ID omitted updates existing record.
	updated, err := s.UpsertProviderAccount(ctx, ProviderAccountRecord{
		Provider:       "anthropic",
		Label:          "Primary Claude Updated",
		Slot:           1,
		CredentialsEnc: []byte("enc-secret-1b"),
		Status:         "rate_limited",
	})
	if err != nil {
		t.Fatalf("UpsertProviderAccount update by slot: %v", err)
	}
	if updated.ID != acc1.ID || updated.Label != "Primary Claude Updated" {
		t.Fatalf("expected existing ID %s updated, got %+v", acc1.ID, updated)
	}

	got, err := s.GetProviderAccount(ctx, acc1.ID)
	if err != nil || got.Status != "rate_limited" || string(got.CredentialsEnc) != "enc-secret-1b" {
		t.Fatalf("GetProviderAccount mismatch: %+v (%v)", got, err)
	}

	anthList, err := s.ListProviderAccounts(ctx, "anthropic")
	if err != nil || len(anthList) != 1 {
		t.Fatalf("ListProviderAccounts anthropic expected 1, got %d (%v)", len(anthList), err)
	}
	allList, err := s.ListProviderAccounts(ctx, "")
	if err != nil || len(allList) != 2 {
		t.Fatalf("ListProviderAccounts all expected 2, got %d (%v)", len(allList), err)
	}

	if err := s.DeleteProviderAccount(ctx, acc2.ID); err != nil {
		t.Fatalf("DeleteProviderAccount: %v", err)
	}
	if _, err := s.GetProviderAccount(ctx, acc2.ID); !errors.Is(err, ErrNotFound) {
		t.Fatalf("expected ErrNotFound after delete, got %v", err)
	}
	if err := s.DeleteProviderAccount(ctx, acc2.ID); !errors.Is(err, ErrNotFound) {
		t.Fatalf("expected ErrNotFound on second delete, got %v", err)
	}
}

func TestUpdateSessionNativeRefDuplicateAbsorptionAndConflictWorkDir(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	node, err := s.UpsertNode(ctx, NodeRecord{
		ID:        "node-ref-race",
		Name:      "race-box",
		PublicKey: "pk-race",
		Status:    "online",
	})
	if err != nil {
		t.Fatalf("UpsertNode: %v", err)
	}

	// (a) Target web-created session races with an unowned session_sync duplicate (SourceNativeAgent, !UseWorktree, 0 refs).
	target, err := s.UpsertSession(ctx, SessionRecord{
		ID:          "sess-target-absorb",
		NodeID:      node.ID,
		Source:      protocol.SourceAssistant,
		Engine:      protocol.EngineCodex,
		Project:     "fleet",
		UseWorktree: true,
		Status:      protocol.StatusRunning,
		Title:       "Web turn",
	})
	if err != nil {
		t.Fatalf("UpsertSession target: %v", err)
	}

	dup, created, err := s.UpsertDiscoveredSession(ctx, node.ID, DiscoveredSessionInput{
		NativeID: "codex-dup-1",
		Engine:   protocol.EngineCodex,
		Project:  "fleet",
		Title:    "Discovered duplicate",
		Status:   protocol.StatusIdle,
		WorkDir:  "/repo/fleet",
	})
	if err != nil || !created {
		t.Fatalf("UpsertDiscoveredSession dup: created=%v err=%v", created, err)
	}

	// Seed cached_events on dup to confirm post-commit cache cleanup.
	if err := s.AppendCachedEventsWithClass(ctx, []protocol.TranscriptEvent{{
		EventID:   "evt-dup-1",
		SessionID: dup.ID,
		Seq:       1,
		Kind:      "assistant_message",
		Payload:   json.RawMessage(`{"text":"cached from sync"}`),
		EmittedAt: time.Now().UTC(),
	}}, "tail_seed"); err != nil {
		t.Fatalf("AppendCachedEventsWithClass: %v", err)
	}

	if err := s.UpdateSessionNativeRefForNode(ctx, target.ID, node.ID, "codex-dup-1", "/worktrees/sess-target-absorb"); err != nil {
		t.Fatalf("UpdateSessionNativeRefForNode absorb failed: %v", err)
	}

	gotTarget, err := s.GetSession(ctx, target.ID)
	if err != nil {
		t.Fatalf("GetSession target: %v", err)
	}
	if gotTarget.NativeID != "codex-dup-1" || gotTarget.WorkDir != "/worktrees/sess-target-absorb" {
		t.Fatalf("expected target native_id and work_dir preserved after absorption, got %+v", gotTarget)
	}
	if _, err := s.GetSession(ctx, dup.ID); !errors.Is(err, ErrNotFound) {
		t.Fatalf("expected absorbed duplicate session deleted, got %v", err)
	}
	if cached, _, err := s.ListCachedEvents(ctx, dup.ID, 0, 0, 10); err != nil || len(cached) != 0 {
		t.Fatalf("expected duplicate cached_events deleted, got len=%d err=%v", len(cached), err)
	}
	var dirCount int
	if err := s.reader.QueryRowContext(ctx, `SELECT COUNT(*) FROM session_directory WHERE session_id = ?`, dup.ID).Scan(&dirCount); err != nil || dirCount != 0 {
		t.Fatalf("expected session_directory trigger cleanup for absorbed duplicate, got count=%d err=%v", dirCount, err)
	}

	// (b) Non-absorbable conflict (duplicate owns a command) must still persist work_dir on target while returning ErrConflict.
	ownedDup, err := s.UpsertSession(ctx, SessionRecord{
		ID:       "sess-owned-dup",
		NodeID:   node.ID,
		Source:   protocol.SourceNativeAgent,
		Engine:   protocol.EngineCodex,
		NativeID: "codex-owned-2",
		Status:   protocol.StatusIdle,
		Title:    "Owned duplicate",
	})
	if err != nil {
		t.Fatalf("UpsertSession ownedDup: %v", err)
	}
	if _, _, err := s.CreateOrGetCommand(ctx, CommandRecord{
		ID:          "cmd-owned-dup",
		ClientToken: "tok-owned-dup",
		NodeID:      node.ID,
		SessionID:   ownedDup.ID,
		Action:      "session.send",
		Status:      "succeeded",
	}); err != nil {
		t.Fatalf("CreateOrGetCommand: %v", err)
	}

	targetConflict, err := s.UpsertSession(ctx, SessionRecord{
		ID:      "sess-target-conflict",
		NodeID:  node.ID,
		Source:  protocol.SourceAssistant,
		Engine:  protocol.EngineCodex,
		Status:  protocol.StatusRunning,
		WorkDir: "/repo/initial",
		Title:   "Conflict target",
	})
	if err != nil {
		t.Fatalf("UpsertSession targetConflict: %v", err)
	}

	err = s.UpdateSessionNativeRefForNode(ctx, targetConflict.ID, node.ID, "codex-owned-2", "/worktrees/preserved-dir")
	if !errors.Is(err, ErrConflict) {
		t.Fatalf("expected ErrConflict for owned duplicate, got %v", err)
	}
	gotConflict, err := s.GetSession(ctx, targetConflict.ID)
	if err != nil {
		t.Fatalf("GetSession targetConflict: %v", err)
	}
	if gotConflict.WorkDir != "/worktrees/preserved-dir" || gotConflict.NativeID != "" {
		t.Fatalf("expected work_dir updated despite ErrConflict and native_id untouched, got %+v", gotConflict)
	}
	if _, err := s.GetSession(ctx, ownedDup.ID); err != nil {
		t.Fatalf("expected owned duplicate preserved, got %v", err)
	}
}

func TestUpsertDiscoveredSessionBindsActiveEmptyNativeSessionByWorkDir(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	node, err := s.UpsertNode(ctx, NodeRecord{
		ID:        "node-bind",
		Name:      "bind-box",
		PublicKey: "pk-bind",
		Status:    "online",
	})
	if err != nil {
		t.Fatalf("UpsertNode: %v", err)
	}

	t0 := time.Now().UTC().Add(-1 * time.Minute)
	activeSess, err := s.UpsertSession(ctx, SessionRecord{
		ID:                  "sess-inflight-1",
		NodeID:              node.ID,
		Source:              protocol.SourceAssistant,
		Engine:              protocol.EngineClaudeCode,
		Project:             "pinned-proj",
		WorkDir:             "/workspace/project-x",
		AccountSlot:         2,
		AccountSlotExplicit: true,
		UseWorktree:         true,
		Title:               "User prompt title",
		Status:              protocol.StatusRunning,
		CreatedAt:           t0,
		UpdatedAt:           t0,
	})
	if err != nil {
		t.Fatalf("UpsertSession active: %v", err)
	}

	bound, created, err := s.UpsertDiscoveredSession(ctx, node.ID, DiscoveredSessionInput{
		NativeID:    "claude-native-bound-99",
		Engine:      protocol.EngineClaudeCode,
		Project:     "discovered-other",
		Title:       "Discovered title",
		Status:      protocol.StatusIdle,
		AccountSlot: 5,
		Model:       "claude-sonnet-4-5",
		WorkDir:     "/workspace/project-x",
		Capabilities: protocol.SessionCapabilities{
			Send: true, DiffReview: true,
		},
		UpdatedAt: time.Now().UTC(),
	})
	if err != nil {
		t.Fatalf("UpsertDiscoveredSession bind: %v", err)
	}
	if created {
		t.Fatal("expected created=false when binding onto active empty-native_id session")
	}
	if bound.ID != activeSess.ID {
		t.Fatalf("expected bound session ID %s, got %s", activeSess.ID, bound.ID)
	}
	if bound.NativeID != "claude-native-bound-99" {
		t.Fatalf("expected native_id bound, got %q", bound.NativeID)
	}
	if bound.Source != protocol.SourceAssistant || !bound.UseWorktree || bound.WorkDir != "/workspace/project-x" ||
		bound.Project != "pinned-proj" || bound.Title != "User prompt title" || bound.AccountSlot != 2 || bound.Status != protocol.StatusRunning {
		t.Fatalf("expected existing ownership/metadata preserved on bind, got %+v", bound)
	}
	if bound.Model != "claude-sonnet-4-5" || !bound.Capabilities.DiffReview {
		t.Fatalf("expected mutable discovery fields merged on bind, got %+v", bound)
	}
}
