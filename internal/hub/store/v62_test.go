package store

import (
	"context"
	"encoding/json"
	"errors"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestV62SessionRuntimeMetaAndDiscoveredPreservation(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	node, err := s.UpsertNode(ctx, NodeRecord{
		ID:        "node-v62",
		Name:      "v62-node",
		PublicKey: "pk-v62",
		Status:    "online",
	})
	if err != nil {
		t.Fatalf("UpsertNode: %v", err)
	}

	// UpsertSession + GetSession + ListSessions wire rotation_group, model, effort, mode.
	sess, err := s.UpsertSession(ctx, SessionRecord{
		ID:            "sess-meta-1",
		NodeID:        node.ID,
		Source:        protocol.SourceNativeAgent,
		Engine:        protocol.EngineClaudeCode,
		Project:       "fleet",
		NativeID:      "nat-meta-1",
		WorkDir:       "/repo/fleet",
		AccountSlot:   2,
		RotationGroup: "team-a",
		Model:         "claude-sonnet-4",
		Effort:        "high",
		Mode:          "plan",
		Title:         "Meta session",
		Status:        protocol.StatusWaitingApproval,
		Capabilities:  protocol.SessionCapabilities{Send: true, Stop: true, Approve: true},
	})
	if err != nil {
		t.Fatalf("UpsertSession: %v", err)
	}
	if sess.RotationGroup != "team-a" || sess.Model != "claude-sonnet-4" {
		t.Fatalf("unexpected UpsertSession result: %+v", sess)
	}

	got, err := s.GetSession(ctx, sess.ID)
	if err != nil {
		t.Fatalf("GetSession: %v", err)
	}
	if got.RotationGroup != "team-a" || got.Model != "claude-sonnet-4" || got.Effort != "high" || got.Mode != "plan" {
		t.Fatalf("GetSession runtime meta mismatch: %+v", got)
	}

	listed, err := s.ListSessions(ctx, SessionFilter{NodeID: node.ID})
	if err != nil || len(listed) != 1 || listed[0].Model != "claude-sonnet-4" || listed[0].Effort != "high" {
		t.Fatalf("ListSessions runtime meta mismatch: %+v (%v)", listed, err)
	}

	// UpdateSessionRuntimeMeta updates non-empty/positive fields while preserving others.
	if err := s.UpdateSessionRuntimeMeta(ctx, sess.ID, 0, "", "claude-opus-4", "", "auto"); err != nil {
		t.Fatalf("UpdateSessionRuntimeMeta: %v", err)
	}
	got, err = s.GetSession(ctx, sess.ID)
	if err != nil {
		t.Fatalf("GetSession after UpdateSessionRuntimeMeta: %v", err)
	}
	if got.AccountSlot != 2 || got.RotationGroup != "team-a" || got.Model != "claude-opus-4" || got.Effort != "high" || got.Mode != "auto" {
		t.Fatalf("unexpected metadata after partial update: %+v", got)
	}

	if err := s.UpdateSessionSlot(ctx, sess.ID, 4); err != nil {
		t.Fatalf("UpdateSessionSlot: %v", err)
	}
	got, _ = s.GetSession(ctx, sess.ID)
	if got.AccountSlot != 4 {
		t.Fatalf("expected AccountSlot=4, got %d", got.AccountSlot)
	}
	if err := s.UpdateSessionRuntimeMeta(ctx, "missing", 1, "g", "m", "e", "md"); !errors.Is(err, ErrNotFound) {
		t.Fatalf("expected ErrNotFound for UpdateSessionRuntimeMeta, got %v", err)
	}
	if err := s.UpdateSessionSlot(ctx, "missing", 1); !errors.Is(err, ErrNotFound) {
		t.Fatalf("expected ErrNotFound for UpdateSessionSlot, got %v", err)
	}

	// UpsertDiscoveredSession MUST NOT overwrite waiting_approval/running status or non-empty metadata/richer capabilities.
	disc, created, err := s.UpsertDiscoveredSession(ctx, node.ID, DiscoveredSessionInput{
		NativeID:     "nat-meta-1",
		Engine:       protocol.EngineClaudeCode,
		Project:      "other",
		Title:        "Clobber attempt",
		Status:       protocol.StatusIdle,
		AccountSlot:  1,
		WorkDir:      "/tmp/other",
		Capabilities: protocol.SessionCapabilities{ReadOnly: true},
	})
	if err != nil || created {
		t.Fatalf("UpsertDiscoveredSession: created=%v err=%v", created, err)
	}
	if disc.Status != protocol.StatusWaitingApproval {
		t.Fatalf("expected waiting_approval preserved, got %q", disc.Status)
	}
	if disc.Title != "Meta session" || disc.WorkDir != "/repo/fleet" || disc.Project != "fleet" || disc.AccountSlot != 4 ||
		disc.RotationGroup != "team-a" || disc.Model != "claude-opus-4" || disc.Effort != "high" || disc.Mode != "auto" {
		t.Fatalf("expected non-empty metadata preserved, got %+v", disc)
	}
	if !disc.Capabilities.Send || !disc.Capabilities.Approve || disc.Capabilities.ReadOnly {
		t.Fatalf("expected richer capabilities preserved without ReadOnly override, got %+v", disc.Capabilities)
	}

	// When current status is idle and fields are empty, UpsertDiscoveredSession fills them and updates status.
	idleSess, _, err := s.UpsertDiscoveredSession(ctx, node.ID, DiscoveredSessionInput{
		NativeID:  "nat-empty-1",
		Engine:    protocol.EngineCodex,
		Status:    protocol.StatusIdle,
		UpdatedAt: time.Now().UTC().Add(-time.Minute),
	})
	if err != nil {
		t.Fatalf("UpsertDiscoveredSession idle insert: %v", err)
	}
	filled, _, err := s.UpsertDiscoveredSession(ctx, node.ID, DiscoveredSessionInput{
		NativeID:      "nat-empty-1",
		Engine:        protocol.EngineCodex,
		Project:       "proj-x",
		Title:         "Filled title",
		Status:        protocol.StatusRunning,
		AccountSlot:   3,
		RotationGroup: "grp-x",
		Model:         "gpt-5",
		Effort:        "high",
		Mode:          "auto",
		WorkDir:       "/work/x",
		Capabilities:  protocol.SessionCapabilities{Send: true},
	})
	if err != nil {
		t.Fatalf("UpsertDiscoveredSession fill: %v", err)
	}
	if filled.ID != idleSess.ID || filled.Status != protocol.StatusRunning || filled.Title != "Filled title" ||
		filled.WorkDir != "/work/x" || filled.Project != "proj-x" || filled.AccountSlot != 3 ||
		filled.RotationGroup != "grp-x" || filled.Model != "gpt-5" || !filled.Capabilities.Send {
		t.Fatalf("expected empty fields filled and idle->running updated: %+v", filled)
	}
}

func TestV62QueueIDORReorderAndCommentIDOR(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	s1, err := s.UpsertSession(ctx, SessionRecord{ID: "sess-a", Source: protocol.SourceAssistant, Engine: protocol.EngineCodex, Title: "A"})
	if err != nil {
		t.Fatalf("UpsertSession A: %v", err)
	}
	s2, err := s.UpsertSession(ctx, SessionRecord{ID: "sess-b", Source: protocol.SourceAssistant, Engine: protocol.EngineCodex, Title: "B"})
	if err != nil {
		t.Fatalf("UpsertSession B: %v", err)
	}

	q1, _ := s.EnqueuePrompt(ctx, PromptQueueItem{SessionID: s1.ID, Prompt: "one"})
	q2, _ := s.EnqueuePrompt(ctx, PromptQueueItem{SessionID: s1.ID, Prompt: "two"})
	q3, _ := s.EnqueuePrompt(ctx, PromptQueueItem{SessionID: s1.ID, Prompt: "three"})

	// IDOR: cannot update or delete s1's queue item via s2.ID
	if err := s.UpdatePromptQueueItem(ctx, s2.ID, q1.ID, "", "hacked", 0); !errors.Is(err, ErrNotFound) {
		t.Fatalf("expected ErrNotFound on cross-session UpdatePromptQueueItem, got %v", err)
	}
	if err := s.DeletePromptQueueItem(ctx, s2.ID, q1.ID); !errors.Is(err, ErrNotFound) {
		t.Fatalf("expected ErrNotFound on cross-session DeletePromptQueueItem, got %v", err)
	}

	// Move q3 (pos 3) -> pos 1 => order becomes q3(1), q1(2), q2(3)
	if err := s.UpdatePromptQueueItem(ctx, s1.ID, q3.ID, "", "", 1); err != nil {
		t.Fatalf("move q3->1: %v", err)
	}
	list, err := s.ListPromptQueue(ctx, s1.ID)
	if err != nil || len(list) != 3 {
		t.Fatalf("ListPromptQueue: %+v (%v)", list, err)
	}
	if list[0].ID != q3.ID || list[0].Position != 1 || list[1].ID != q1.ID || list[1].Position != 2 || list[2].ID != q2.ID || list[2].Position != 3 {
		t.Fatalf("unexpected order after move 3->1: %+v", list)
	}

	// Move q3 (pos 1) -> pos 2 => order becomes q1(1), q3(2), q2(3)
	if err := s.UpdatePromptQueueItem(ctx, s1.ID, q3.ID, "", "", 2); err != nil {
		t.Fatalf("move q3->2: %v", err)
	}
	list, _ = s.ListPromptQueue(ctx, s1.ID)
	if list[0].ID != q1.ID || list[0].Position != 1 || list[1].ID != q3.ID || list[1].Position != 2 || list[2].ID != q2.ID || list[2].Position != 3 {
		t.Fatalf("unexpected order after move 1->2: %+v", list)
	}

	// Comment IDOR
	c1, err := s.CreateReviewComment(ctx, ReviewCommentRecord{
		SessionID: s1.ID,
		FilePath:  "main.go",
		Body:      "Check error",
	})
	if err != nil {
		t.Fatalf("CreateReviewComment: %v", err)
	}
	if err := s.UpdateReviewCommentStatus(ctx, s2.ID, c1.ID, "resolved"); !errors.Is(err, ErrNotFound) {
		t.Fatalf("expected ErrNotFound on cross-session UpdateReviewCommentStatus, got %v", err)
	}
	if err := s.UpdateReviewCommentStatus(ctx, s1.ID, c1.ID, "resolved"); err != nil {
		t.Fatalf("UpdateReviewCommentStatus same session: %v", err)
	}
}

func TestV62ReplaceSessionEventsAndAssistantToolCalls(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	now := time.Now().UTC()
	if err := s.AppendCachedEvents(ctx, []protocol.TranscriptEvent{
		{EventID: "a1", SessionID: "s-1", Seq: 1, Kind: "user_message", Payload: json.RawMessage(`{"text":"stale event"}`), EmittedAt: now},
		{EventID: "b1", SessionID: "s-other", Seq: 1, Kind: "user_message", Payload: json.RawMessage(`{"text":"keep me"}`), EmittedAt: now},
	}); err != nil {
		t.Fatalf("AppendCachedEvents: %v", err)
	}

	if err := s.ReplaceSessionEvents(ctx, "s-1", []protocol.TranscriptEvent{
		{EventID: "a2", Seq: 1, Kind: "assistant_message", Payload: json.RawMessage(`{"text":"authoritative reply"}`), EmittedAt: now},
	}); err != nil {
		t.Fatalf("ReplaceSessionEvents: %v", err)
	}

	evs, _, err := s.ListCachedEvents(ctx, "s-1", 0, 0, 10)
	if err != nil || len(evs) != 1 || evs[0].EventID != "a2" || evs[0].SessionID != "s-1" {
		t.Fatalf("unexpected replaced events for s-1: %+v (%v)", evs, err)
	}
	otherEvs, _, err := s.ListCachedEvents(ctx, "s-other", 0, 0, 10)
	if err != nil || len(otherEvs) != 1 || otherEvs[0].EventID != "b1" {
		t.Fatalf("expected s-other untouched: %+v (%v)", otherEvs, err)
	}
	staleHits, err := s.SearchCachedEvents(ctx, "stale event", 10)
	if err != nil || len(staleHits) != 0 {
		t.Fatalf("expected stale event removed from FTS, got %+v (%v)", staleHits, err)
	}
	newHits, err := s.SearchCachedEvents(ctx, "authoritative reply", 10)
	if err != nil || len(newHits) != 1 || newHits[0].EventID != "a2" {
		t.Fatalf("expected authoritative reply in FTS, got %+v (%v)", newHits, err)
	}

	// AssistantMessageRecord ToolCalls
	sess, _ := s.UpsertSession(ctx, SessionRecord{ID: "asst-tc", Source: protocol.SourceAssistant, Engine: protocol.EngineGeneric, Title: "Asst"})
	toolCalls := json.RawMessage(`[{"id":"tc-1","name":"list_nodes","output":"ok"}]`)
	if _, err := s.AppendAssistantMessage(ctx, AssistantMessageRecord{
		SessionID: sess.ID,
		Role:      "assistant",
		Content:   "Done",
		ToolCalls: toolCalls,
	}); err != nil {
		t.Fatalf("AppendAssistantMessage: %v", err)
	}
	msgs, err := s.ListAssistantMessages(ctx, sess.ID, 10)
	if err != nil || len(msgs) != 1 || string(msgs[0].ToolCalls) != string(toolCalls) {
		t.Fatalf("ListAssistantMessages tool_calls mismatch: %+v (%v)", msgs, err)
	}
}

func TestV62UsersDisplayNameAndAPIKeys(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	u1, err := s.CreateUser(ctx, User{
		Username:     "alice",
		DisplayName:  "Alice Wonderland",
		PasswordHash: "hash-a",
		Role:         "operator",
	})
	if err != nil {
		t.Fatalf("CreateUser u1: %v", err)
	}
	u2, err := s.CreateUser(ctx, User{
		Username:     "bob",
		DisplayName:  "Bob Builder",
		PasswordHash: "hash-b",
		Role:         "admin",
	})
	if err != nil {
		t.Fatalf("CreateUser u2: %v", err)
	}

	got1, err := s.GetUserByID(ctx, u1.ID)
	if err != nil || got1.DisplayName != "Alice Wonderland" {
		t.Fatalf("GetUserByID display_name mismatch: %+v (%v)", got1, err)
	}
	gotByName, err := s.GetUserByUsername(ctx, "bob")
	if err != nil || gotByName.DisplayName != "Bob Builder" {
		t.Fatalf("GetUserByUsername display_name mismatch: %+v (%v)", gotByName, err)
	}
	allUsers, err := s.ListUsers(ctx)
	if err != nil || len(allUsers) != 2 || allUsers[0].DisplayName != "Alice Wonderland" {
		t.Fatalf("ListUsers display_name mismatch: %+v (%v)", allUsers, err)
	}

	key1, raw1, err := s.CreateAPIKey(ctx, u1.ID, "mcp-local", []string{"mcp", "read"})
	if err != nil {
		t.Fatalf("CreateAPIKey: %v", err)
	}
	if key1.Prefix == "" || raw1 == "" || key1.KeyHash == "" {
		t.Fatalf("expected populated prefix/token/hash: %+v", key1)
	}

	authKey, authUser, err := s.AuthenticateAPIKey(ctx, raw1)
	if err != nil || authKey.ID != key1.ID || authUser.ID != u1.ID || authUser.DisplayName != "Alice Wonderland" {
		t.Fatalf("AuthenticateAPIKey mismatch: key=%+v user=%+v err=%v", authKey, authUser, err)
	}
	if authKey.LastUsedAt == nil {
		t.Fatal("expected LastUsedAt updated on AuthenticateAPIKey")
	}

	keys, err := s.ListAPIKeys(ctx, u1.ID)
	if err != nil || len(keys) != 1 || keys[0].LastUsedAt == nil {
		t.Fatalf("ListAPIKeys mismatch: %+v (%v)", keys, err)
	}

	// Non-admin cannot revoke another user's key
	if err := s.RevokeAPIKey(ctx, key1.ID, u2.ID, false); !errors.Is(err, ErrNotFound) {
		t.Fatalf("expected ErrNotFound when non-admin revokes another user's key, got %v", err)
	}
	// Owner can revoke their own key
	if err := s.RevokeAPIKey(ctx, key1.ID, u1.ID, false); err != nil {
		t.Fatalf("RevokeAPIKey owner: %v", err)
	}
	if _, _, err := s.AuthenticateAPIKey(ctx, raw1); !errors.Is(err, ErrNotFound) {
		t.Fatalf("expected ErrNotFound for revoked key, got %v", err)
	}

	// Admin can revoke any user's key
	key2, _, err := s.CreateAPIKey(ctx, u1.ID, "mcp-ci", nil)
	if err != nil {
		t.Fatalf("CreateAPIKey 2: %v", err)
	}
	if err := s.RevokeAPIKey(ctx, key2.ID, u2.ID, true); err != nil {
		t.Fatalf("RevokeAPIKey admin: %v", err)
	}
}

func TestV62PruneCoreTables(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	now := time.Date(2026, 12, 7, 12, 0, 0, 0, time.UTC)
	node, _ := s.UpsertNode(ctx, NodeRecord{ID: "node-p", Name: "prune-node", PublicKey: "pk-p", Status: "online"})
	sess, _ := s.UpsertSession(ctx, SessionRecord{ID: "sess-p", NodeID: node.ID, Source: protocol.SourceNativeAgent, Engine: protocol.EngineCodex, Title: "Prune"})

	old40d := now.Add(-40 * 24 * time.Hour)
	old100d := now.Add(-100 * 24 * time.Hour)
	old10d := now.Add(-10 * 24 * time.Hour)
	old2d := now.Add(-48 * time.Hour)

	// 1. Commands: old terminal deleted, old running kept, recent terminal kept
	if _, _, err := s.CreateOrGetCommand(ctx, CommandRecord{
		ID: "cmd-old-done", ClientToken: "t1", NodeID: node.ID, SessionID: sess.ID, Action: "ping",
		Status: "succeeded", CreatedAt: old40d, UpdatedAt: old40d, FinishedAt: &old40d,
	}); err != nil {
		t.Fatalf("cmd-old-done: %v", err)
	}
	if _, _, err := s.CreateOrGetCommand(ctx, CommandRecord{
		ID: "cmd-old-running", ClientToken: "t2", NodeID: node.ID, SessionID: sess.ID, Action: "ping",
		Status: "running", CreatedAt: old40d, UpdatedAt: old40d,
	}); err != nil {
		t.Fatalf("cmd-old-running: %v", err)
	}
	if _, _, err := s.CreateOrGetCommand(ctx, CommandRecord{
		ID: "cmd-recent-done", ClientToken: "t3", NodeID: node.ID, SessionID: sess.ID, Action: "ping",
		Status: "failed", CreatedAt: old10d, UpdatedAt: old10d, FinishedAt: &old10d,
	}); err != nil {
		t.Fatalf("cmd-recent-done: %v", err)
	}

	// 2. Audit log: 100d deleted, 10d kept
	_ = s.AppendAudit(ctx, AuditEntry{Action: "old.audit", CreatedAt: old100d})
	_ = s.AppendAudit(ctx, AuditEntry{Action: "new.audit", CreatedAt: old10d})

	// 3. Turn results: 40d diff_patch cleared (metadata kept), 10d diff_patch kept
	trOld, _ := s.SaveTurnResult(ctx, TurnResultRecord{ID: "tr-old", SessionID: sess.ID, Summary: "old summary", DiffPatch: "big patch", CreatedAt: old40d})
	trNew, _ := s.SaveTurnResult(ctx, TurnResultRecord{ID: "tr-new", SessionID: sess.ID, Summary: "new summary", DiffPatch: "keep patch", CreatedAt: old10d})

	// 4. CLI auth grants: expired > 24h deleted, fresh kept
	_, _ = s.StartCLIGrant(ctx, CLIAuthGrant{GrantID: "g-old", SecretHash: "sh-1", ExpiresAt: old2d})
	_, _ = s.StartCLIGrant(ctx, CLIAuthGrant{GrantID: "g-new", SecretHash: "sh-2", ExpiresAt: now.Add(time.Hour)})

	// 5. Enroll tokens: expired/consumed > 7d deleted, recent kept
	_, _ = s.CreateEnrollToken(ctx, "et-old-exp", "old", "", old10d)
	_, _ = s.CreateEnrollToken(ctx, "et-old-cons", "cons", "", now.Add(time.Hour))
	_, _ = s.writer.ExecContext(ctx, `UPDATE enroll_tokens SET consumed_at = ? WHERE token_hash = 'et-old-cons'`, formatTime(old10d))
	_, _ = s.CreateEnrollToken(ctx, "et-recent", "recent", "", old2d)

	affected, err := s.PruneCoreTables(ctx, now)
	if err != nil {
		t.Fatalf("PruneCoreTables: %v", err)
	}
	// Expected: 1 cmd + 1 audit + 1 turn_result + 1 cli_grant + 2 enroll_tokens = 6
	if affected != 6 {
		t.Fatalf("expected 6 affected rows, got %d", affected)
	}

	if _, err := s.GetCommand(ctx, "cmd-old-done"); !errors.Is(err, ErrNotFound) {
		t.Fatalf("expected cmd-old-done pruned, got %v", err)
	}
	if _, err := s.GetCommand(ctx, "cmd-old-running"); err != nil {
		t.Fatalf("expected cmd-old-running preserved, got %v", err)
	}
	if _, err := s.GetCommand(ctx, "cmd-recent-done"); err != nil {
		t.Fatalf("expected cmd-recent-done preserved, got %v", err)
	}

	var auditCount int
	_ = s.reader.QueryRowContext(ctx, `SELECT COUNT(*) FROM audit_log`).Scan(&auditCount)
	if auditCount != 1 {
		t.Fatalf("expected 1 audit_log row remaining, got %d", auditCount)
	}

	gotOldTurn, err := s.GetTurnResult(ctx, trOld.ID)
	if err != nil || gotOldTurn.DiffPatch != "" || gotOldTurn.Summary != "old summary" {
		t.Fatalf("expected trOld diff_patch cleared & metadata preserved, got %+v (%v)", gotOldTurn, err)
	}
	gotNewTurn, err := s.GetTurnResult(ctx, trNew.ID)
	if err != nil || gotNewTurn.DiffPatch != "keep patch" {
		t.Fatalf("expected trNew diff_patch preserved, got %+v (%v)", gotNewTurn, err)
	}

	if _, err := s.GetCLIGrantByGrant(ctx, "g-old"); !errors.Is(err, ErrNotFound) {
		t.Fatalf("expected g-old pruned, got %v", err)
	}
	if _, err := s.GetCLIGrantByGrant(ctx, "g-new"); err != nil {
		t.Fatalf("expected g-new preserved, got %v", err)
	}

	var enrollCount int
	_ = s.reader.QueryRowContext(ctx, `SELECT COUNT(*) FROM enroll_tokens`).Scan(&enrollCount)
	if enrollCount != 1 {
		t.Fatalf("expected 1 enroll_token remaining, got %d", enrollCount)
	}
}
