package store

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/protocol"
)

func openTestStore(t *testing.T) *Store {
	t.Helper()
	s, err := Open(t.TempDir())
	if err != nil {
		t.Fatalf("Open store: %v", err)
	}
	t.Cleanup(func() {
		if err := s.Close(); err != nil {
			t.Errorf("Close store: %v", err)
		}
	})
	return s
}

func TestPragmasAndSchema(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	for name, db := range map[string]*sql.DB{"writer": s.writer, "reader": s.reader} {
		var fk int
		if err := db.QueryRowContext(ctx, "PRAGMA foreign_keys").Scan(&fk); err != nil {
			t.Fatalf("%s PRAGMA foreign_keys: %v", name, err)
		}
		if fk != 1 {
			t.Fatalf("%s expected foreign_keys=1, got %d", name, fk)
		}

		var jm string
		if err := db.QueryRowContext(ctx, "PRAGMA journal_mode").Scan(&jm); err != nil {
			t.Fatalf("%s PRAGMA journal_mode: %v", name, err)
		}
		if strings.ToLower(jm) != "wal" {
			t.Fatalf("%s expected journal_mode=wal, got %q", name, jm)
		}

		var syncMode int
		if err := db.QueryRowContext(ctx, "PRAGMA synchronous").Scan(&syncMode); err != nil {
			t.Fatalf("%s PRAGMA synchronous: %v", name, err)
		}
		if syncMode != 1 {
			t.Fatalf("%s expected synchronous=1 (NORMAL), got %d", name, syncMode)
		}
	}

	var av int
	if err := s.cacheDB.QueryRowContext(ctx, "PRAGMA auto_vacuum").Scan(&av); err != nil {
		t.Fatalf("cache PRAGMA auto_vacuum: %v", err)
	}
	if av != 2 {
		t.Fatalf("expected cache auto_vacuum=2 (INCREMENTAL), got %d", av)
	}

	var cacheJM string
	if err := s.cacheDB.QueryRowContext(ctx, "PRAGMA journal_mode").Scan(&cacheJM); err != nil {
		t.Fatalf("cache PRAGMA journal_mode: %v", err)
	}
	if strings.ToLower(cacheJM) != "wal" {
		t.Fatalf("expected cache journal_mode=wal, got %q", cacheJM)
	}

	var cacheSyncMode int
	if err := s.cacheDB.QueryRowContext(ctx, "PRAGMA synchronous").Scan(&cacheSyncMode); err != nil {
		t.Fatalf("cache PRAGMA synchronous: %v", err)
	}
	if cacheSyncMode != 1 {
		t.Fatalf("expected cache synchronous=1 (NORMAL), got %d", cacheSyncMode)
	}

	expectedTables := []string{
		"users", "user_sessions", "cli_auth_grants", "enroll_tokens", "nodes",
		"provider_accounts", "sessions", "prompt_queue", "commands", "turn_results",
		"session_message_operations",
		"review_comments", "jobs", "job_steps", "artifacts", "assistant_messages",
		"memories", "schedules", "services", "incidents", "muse_accounts",
		"usage_ledger", "settings", "audit_log", "api_keys",
	}
	for _, tbl := range expectedTables {
		var found string
		err := s.reader.QueryRowContext(ctx,
			"SELECT name FROM sqlite_master WHERE type='table' AND name = ?", tbl,
		).Scan(&found)
		if err != nil {
			t.Fatalf("expected table %q in fleet.db: %v", tbl, err)
		}
	}

	var coreVer, cacheVer int
	if err := s.reader.QueryRowContext(ctx, "PRAGMA user_version").Scan(&coreVer); err != nil {
		t.Fatalf("core user_version: %v", err)
	}
	if err := s.cacheDB.QueryRowContext(ctx, "PRAGMA user_version").Scan(&cacheVer); err != nil {
		t.Fatalf("cache user_version: %v", err)
	}
	if coreVer != 14 || cacheVer != 3 {
		t.Fatalf("expected user_version 14/3, got %d/%d", coreVer, cacheVer)
	}

	// Reopening existing DB directory must be idempotent.
	dir := s.dataDir
	if err := s.Close(); err != nil {
		t.Fatalf("close before reopen: %v", err)
	}
	s.writer, s.reader, s.cacheDB, s.cacheReader = nil, nil, nil, nil
	reopened, err := Open(dir)
	if err != nil {
		t.Fatalf("reopen store: %v", err)
	}
	if err := reopened.Close(); err != nil {
		t.Fatalf("close reopened store: %v", err)
	}
}

func TestUsersSessionsAndCLIGrants(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	n, err := s.CountUsers(ctx)
	if err != nil || n != 0 {
		t.Fatalf("expected 0 users, got %d (%v)", n, err)
	}

	u, err := s.CreateUser(ctx, User{
		Username:     "alice",
		PasswordHash: "bcrypt$hash",
		Role:         "admin",
	})
	if err != nil {
		t.Fatalf("CreateUser: %v", err)
	}
	if _, err := s.CreateUser(ctx, User{Username: "alice", PasswordHash: "x"}); !errors.Is(err, ErrConflict) {
		t.Fatalf("expected ErrConflict for duplicate username, got %v", err)
	}

	byName, err := s.GetUserByUsername(ctx, "alice")
	if err != nil || byName.ID != u.ID {
		t.Fatalf("GetUserByUsername mismatch: %+v (%v)", byName, err)
	}
	byID, err := s.GetUserByID(ctx, u.ID)
	if err != nil || byID.Username != "alice" {
		t.Fatalf("GetUserByID mismatch: %+v (%v)", byID, err)
	}
	users, err := s.ListUsers(ctx)
	if err != nil || len(users) != 1 {
		t.Fatalf("ListUsers expected 1, got %d (%v)", len(users), err)
	}

	now := time.Now().UTC()
	activeSess, err := s.CreateUserSession(ctx, UserSession{
		UserID:     u.ID,
		TokenHash:  "tok-active",
		UserAgent:  "agf-cli/1.0",
		RemoteAddr: "127.0.0.1",
		ExpiresAt:  now.Add(time.Hour),
	})
	if err != nil {
		t.Fatalf("CreateUserSession active: %v", err)
	}
	_, err = s.CreateUserSession(ctx, UserSession{
		UserID:    u.ID,
		TokenHash: "tok-expired",
		ExpiresAt: now.Add(-time.Minute),
	})
	if err != nil {
		t.Fatalf("CreateUserSession expired: %v", err)
	}

	gotSess, err := s.GetUserSessionByTokenHash(ctx, "tok-active")
	if err != nil || gotSess.ID != activeSess.ID {
		t.Fatalf("GetUserSessionByTokenHash: %+v (%v)", gotSess, err)
	}

	deleted, err := s.DeleteExpiredUserSessions(ctx, now)
	if err != nil || deleted != 1 {
		t.Fatalf("DeleteExpiredUserSessions expected 1, got %d (%v)", deleted, err)
	}
	if _, err := s.GetUserSessionByTokenHash(ctx, "tok-expired"); !errors.Is(err, ErrNotFound) {
		t.Fatalf("expected ErrNotFound for expired session, got %v", err)
	}
	if err := s.DeleteUserSession(ctx, activeSess.ID); err != nil {
		t.Fatalf("DeleteUserSession: %v", err)
	}

	// CLI auth grant lifecycle
	grant, err := s.StartCLIGrant(ctx, CLIAuthGrant{
		SecretHash: "sec-hash-1",
		Label:      "workstation",
		ExpiresAt:  now.Add(10 * time.Minute),
	})
	if err != nil {
		t.Fatalf("StartCLIGrant: %v", err)
	}

	gotGrant, err := s.GetCLIGrantByGrant(ctx, grant.GrantID)
	if err != nil || gotGrant.Status != "pending" {
		t.Fatalf("GetCLIGrantByGrant: %+v (%v)", gotGrant, err)
	}

	encToken := []byte("encrypted-session-token")
	if err := s.ApproveCLIGrant(ctx, grant.GrantID, u.ID, encToken, now); err != nil {
		t.Fatalf("ApproveCLIGrant: %v", err)
	}
	// Second approve must fail since no longer pending.
	if err := s.ApproveCLIGrant(ctx, grant.GrantID, u.ID, encToken, now); !errors.Is(err, ErrGrantUnavailable) {
		t.Fatalf("expected ErrGrantUnavailable on second approve, got %v", err)
	}

	bySecret, err := s.GetCLIGrantBySecretHash(ctx, "sec-hash-1")
	if err != nil || bySecret.Status != "approved" || string(bySecret.ApprovedTokenEnc) != string(encToken) {
		t.Fatalf("GetCLIGrantBySecretHash: %+v (%v)", bySecret, err)
	}

	// Cancel pending grant
	grant2, err := s.StartCLIGrant(ctx, CLIAuthGrant{
		SecretHash: "sec-hash-2",
		Label:      "laptop",
		ExpiresAt:  now.Add(10 * time.Minute),
	})
	if err != nil {
		t.Fatalf("StartCLIGrant 2: %v", err)
	}
	if err := s.CancelCLIGrant(ctx, grant2.GrantID); err != nil {
		t.Fatalf("CancelCLIGrant: %v", err)
	}
	got2, err := s.GetCLIGrantByGrant(ctx, grant2.GrantID)
	if err != nil || got2.Status != "cancelled" {
		t.Fatalf("expected cancelled grant, got %+v (%v)", got2, err)
	}
}

func TestEnrollTokenAtomicityAndNodes(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()
	now := time.Now().UTC()

	// Expired token cannot be consumed
	if _, err := s.CreateEnrollToken(ctx, "expired-hash", "old", "", now.Add(-time.Second)); err != nil {
		t.Fatalf("CreateEnrollToken expired: %v", err)
	}
	if _, err := s.ConsumeEnrollToken(ctx, "expired-hash", now); !errors.Is(err, ErrEnrollTokenInvalid) {
		t.Fatalf("expected ErrEnrollTokenInvalid for expired token, got %v", err)
	}

	// Concurrent consumption of a valid single-use enroll token: exactly 1 succeeds.
	if _, err := s.CreateEnrollToken(ctx, "race-hash", "node-a", "", now.Add(time.Hour)); err != nil {
		t.Fatalf("CreateEnrollToken race: %v", err)
	}

	const goroutines = 16
	var wg sync.WaitGroup
	var wins atomic.Int32
	for i := 0; i < goroutines; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			if _, err := s.ConsumeEnrollToken(ctx, "race-hash", now); err == nil {
				wins.Add(1)
			}
		}()
	}
	wg.Wait()
	if wins.Load() != 1 {
		t.Fatalf("expected exactly 1 atomic ConsumeEnrollToken winner, got %d", wins.Load())
	}

	// Node CRUD & heartbeat
	node, err := s.UpsertNode(ctx, NodeRecord{
		ID:        "node-1",
		Name:      "gpu-box",
		PublicKey: "pub-key-b64",
		Status:    "online",
		Telemetry: protocol.NodeTelemetry{
			OS:       "linux",
			Arch:     "amd64",
			CPUCores: 16,
		},
	})
	if err != nil {
		t.Fatalf("UpsertNode: %v", err)
	}

	seen := now.Add(5 * time.Second)
	if err := s.UpdateNodeHeartbeat(ctx, node.ID, "online", protocol.NodeTelemetry{
		OS:           "linux",
		Arch:         "amd64",
		CPUCores:     16,
		MemUsedBytes: 1024,
	}, seen); err != nil {
		t.Fatalf("UpdateNodeHeartbeat: %v", err)
	}

	got, err := s.GetNodeByName(ctx, "gpu-box")
	if err != nil {
		t.Fatalf("GetNodeByName: %v", err)
	}
	if got.Telemetry.MemUsedBytes != 1024 || got.LastSeenAt == nil || !got.LastSeenAt.Equal(seen) {
		t.Fatalf("unexpected node telemetry/lastSeen: %+v", got)
	}

	if err := s.SetNodeStatus(ctx, node.ID, "offline"); err != nil {
		t.Fatalf("SetNodeStatus: %v", err)
	}
	gotByID, err := s.GetNode(ctx, node.ID)
	if err != nil || gotByID.Status != "offline" {
		t.Fatalf("GetNode status mismatch: %+v (%v)", gotByID, err)
	}

	nodes, err := s.ListNodes(ctx)
	if err != nil || len(nodes) != 1 {
		t.Fatalf("ListNodes expected 1, got %d (%v)", len(nodes), err)
	}

	if err := s.DeleteNode(ctx, node.ID); err != nil {
		t.Fatalf("DeleteNode: %v", err)
	}
	if _, err := s.GetNode(ctx, node.ID); !errors.Is(err, ErrNotFound) {
		t.Fatalf("expected ErrNotFound after DeleteNode, got %v", err)
	}
}

func TestSessionsPromptsCommandsAuditAndSnapshot(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	node, err := s.UpsertNode(ctx, NodeRecord{
		ID:        "node-1",
		Name:      "dev-node",
		PublicKey: "pk",
		Status:    "online",
	})
	if err != nil {
		t.Fatalf("UpsertNode: %v", err)
	}

	sess, err := s.UpsertSession(ctx, SessionRecord{
		ID:      "sess-1",
		NodeID:  node.ID,
		Source:  protocol.SourceNativeAgent,
		Engine:  protocol.EngineClaudeCode,
		Project: "agent-fleet",
		Title:   "Refactor store",
		Status:  protocol.StatusRunning,
		Capabilities: protocol.SessionCapabilities{
			Send: true, Queue: true, Stop: true,
		},
		UseWorktree: true,
		LastSeq:     5,
	})
	if err != nil {
		t.Fatalf("UpsertSession: %v", err)
	}

	if err := s.UpdateSessionStatus(ctx, sess.ID, protocol.StatusIdle, 12); err != nil {
		t.Fatalf("UpdateSessionStatus: %v", err)
	}
	gotSess, err := s.GetSession(ctx, sess.ID)
	if err != nil || gotSess.Status != protocol.StatusIdle || gotSess.LastSeq != 12 || !gotSess.UseWorktree {
		t.Fatalf("GetSession mismatch: %+v (%v)", gotSess, err)
	}

	filtered, err := s.ListSessions(ctx, SessionFilter{NodeID: node.ID, Engine: protocol.EngineClaudeCode, Limit: 10})
	if err != nil || len(filtered) != 1 {
		t.Fatalf("ListSessions expected 1, got %d (%v)", len(filtered), err)
	}

	// Prompt queue ordering and CRUD
	p1, err := s.EnqueuePrompt(ctx, PromptQueueItem{SessionID: sess.ID, Prompt: "first"})
	if err != nil {
		t.Fatalf("EnqueuePrompt 1: %v", err)
	}
	p2, err := s.EnqueuePrompt(ctx, PromptQueueItem{SessionID: sess.ID, Prompt: "second"})
	if err != nil {
		t.Fatalf("EnqueuePrompt 2: %v", err)
	}
	if p1.Position != 1 || p2.Position != 2 {
		t.Fatalf("expected sequential positions 1,2 got %d,%d", p1.Position, p2.Position)
	}

	if err := s.UpdatePromptQueueItem(ctx, sess.ID, p1.ID, "dispatched", "first-edited", 0); err != nil {
		t.Fatalf("UpdatePromptQueueItem: %v", err)
	}
	queue, err := s.ListPromptQueue(ctx, sess.ID)
	if err != nil || len(queue) != 2 || queue[0].Status != "dispatched" || queue[0].Prompt != "first-edited" {
		t.Fatalf("ListPromptQueue mismatch: %+v (%v)", queue, err)
	}
	if err := s.DeletePromptQueueItem(ctx, sess.ID, p2.ID); err != nil {
		t.Fatalf("DeletePromptQueueItem: %v", err)
	}

	// Command idempotency on client_token
	cmd1, created, err := s.CreateOrGetCommand(ctx, CommandRecord{
		ClientToken: "idem-token-123",
		NodeID:      node.ID,
		SessionID:   sess.ID,
		Action:      "session.send",
		Args:        json.RawMessage(`{"prompt":"hello"}`),
	})
	if err != nil || !created {
		t.Fatalf("CreateOrGetCommand 1 expected created=true, got %v (%v)", created, err)
	}
	cmd2, created2, err := s.CreateOrGetCommand(ctx, CommandRecord{
		ClientToken: "idem-token-123",
		NodeID:      node.ID,
		SessionID:   sess.ID,
		Action:      "session.send",
		Args:        json.RawMessage(`{"prompt":"hello"}`),
	})
	if err != nil || created2 || cmd2.ID != cmd1.ID {
		t.Fatalf("CreateOrGetCommand 2 expected existing command %s, got created=%v id=%s (%v)", cmd1.ID, created2, cmd2.ID, err)
	}

	fin := time.Now().UTC()
	if err := s.UpdateCommandStatus(ctx, cmd1.ID, "succeeded", "", "ok", json.RawMessage(`{"exit":0}`), &fin); err != nil {
		t.Fatalf("UpdateCommandStatus: %v", err)
	}
	gotCmd, err := s.GetCommand(ctx, cmd1.ID)
	if err != nil || gotCmd.Status != "succeeded" || gotCmd.FinishedAt == nil {
		t.Fatalf("GetCommand mismatch: %+v (%v)", gotCmd, err)
	}

	if err := s.AppendAudit(ctx, AuditEntry{
		ActorName:  "system",
		Action:     "command.send",
		TargetType: "command",
		TargetID:   cmd1.ID,
		Detail:     json.RawMessage(`{"ok":true}`),
	}); err != nil {
		t.Fatalf("AppendAudit: %v", err)
	}

	// SnapshotCoreDB
	snapPath := filepath.Join(t.TempDir(), "backups", "fleet-snap.db")
	if err := s.SnapshotCoreDB(snapPath); err != nil {
		t.Fatalf("SnapshotCoreDB: %v", err)
	}
	snapDB, err := sql.Open(sqliteDriver, buildSQLiteDSN(snapPath, ""))
	if err != nil {
		t.Fatalf("open snapshot: %v", err)
	}
	defer snapDB.Close()
	var sessCount int
	if err := snapDB.QueryRowContext(ctx, "SELECT COUNT(*) FROM sessions").Scan(&sessCount); err != nil || sessCount != 1 {
		t.Fatalf("expected 1 session in snapshot, got %d (%v)", sessCount, err)
	}
}

func TestCacheFTS5PaginationRedactionAndEviction(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()
	now := time.Now().UTC()

	events := []protocol.TranscriptEvent{
		{
			EventID:   "ev-1",
			SessionID: "s-alpha",
			Seq:       1,
			Kind:      "user_message",
			Payload:   json.RawMessage(`{"text":"deploying with sk-ant-api03-secretvalue1234567890"}`),
			EmittedAt: now.Add(-10 * time.Minute),
		},
		{
			EventID:   "ev-2",
			SessionID: "s-alpha",
			Seq:       2,
			Kind:      "assistant_message",
			Payload:   json.RawMessage(`{"text":"kubernetes rollout completed cleanly"}`),
			EmittedAt: now.Add(-9 * time.Minute),
		},
		{
			EventID:   "ev-3",
			SessionID: "s-alpha",
			Seq:       3,
			Kind:      "tool_result",
			Payload:   json.RawMessage(`{"output":"panic: nil pointer dereference in scheduler"}`),
			EmittedAt: now.Add(-8 * time.Minute),
		},
	}

	if err := s.AppendCachedEvents(ctx, events); err != nil {
		t.Fatalf("AppendCachedEvents: %v", err)
	}
	// Source event IDs and vendor sequence values are not deduplication keys.
	if err := s.AppendCachedEvents(ctx, events); err != nil {
		t.Fatalf("AppendCachedEvents idempotent: %v", err)
	}

	// Verify secret redaction
	listed, hasMore, err := s.ListCachedEvents(ctx, "s-alpha", 0, 0, 2)
	if err != nil {
		t.Fatalf("ListCachedEvents latest: %v", err)
	}
	if !hasMore || len(listed) != 2 || listed[0].Seq != 3 || listed[1].Seq != 3 {
		t.Fatalf("unexpected pagination result: hasMore=%v len=%d %+v", hasMore, len(listed), listed)
	}

	older, hasMoreOlder, err := s.ListCachedEvents(ctx, "s-alpha", 2, 0, 10)
	if err != nil || hasMoreOlder || len(older) != 2 || older[0].Seq != 1 || older[1].Seq != 1 {
		t.Fatalf("unexpected beforeSeq result: hasMore=%v %+v (%v)", hasMoreOlder, older, err)
	}
	if strings.Contains(string(older[0].Payload), "secretvalue1234567890") {
		t.Fatalf("expected secret to be redacted in cached payload, got %s", string(older[0].Payload))
	}

	after, _, err := s.ListCachedEvents(ctx, "s-alpha", 0, 1, 10)
	if err != nil || len(after) != 4 {
		t.Fatalf("unexpected afterSeq result: %+v (%v)", after, err)
	}

	// FTS5 search
	hits, err := s.SearchCachedEvents(ctx, "kubernetes rollout", 10)
	if err != nil || len(hits) != 2 || hits[0].EventID != "ev-2" {
		t.Fatalf("SearchCachedEvents expected ev-2, got %+v (%v)", hits, err)
	}
	// Special characters in query should not trigger FTS5 syntax error
	hits2, err := s.SearchCachedEvents(ctx, "panic: nil-pointer", 10)
	if err != nil || len(hits2) != 2 || hits2[0].EventID != "ev-3" {
		t.Fatalf("SearchCachedEvents special chars expected ev-3, got %+v (%v)", hits2, err)
	}

	// Test 100-per-session eviction
	var bulk []protocol.TranscriptEvent
	for i := 1; i <= 120; i++ {
		bulk = append(bulk, protocol.TranscriptEvent{
			EventID:   fmt.Sprintf("bulk-%03d", i),
			SessionID: "s-bulk",
			Seq:       int64(i),
			Kind:      "assistant_delta",
			Payload:   json.RawMessage(fmt.Sprintf(`{"text":"chunk %d"}`, i)),
			EmittedAt: now,
		})
	}
	if err := s.AppendCachedEvents(ctx, bulk); err != nil {
		t.Fatalf("AppendCachedEvents bulk: %v", err)
	}

	deleted, err := s.EvictCache(ctx, 72*time.Hour, 100, 256*1024*1024)
	if err != nil {
		t.Fatalf("EvictCache per-session: %v", err)
	}
	if deleted != 20 {
		t.Fatalf("expected 20 evicted from s-bulk, got %d", deleted)
	}

	remainingBulk, _, err := s.ListCachedEvents(ctx, "s-bulk", 0, 0, 200)
	if err != nil || len(remainingBulk) != 100 || remainingBulk[0].Seq != 21 || remainingBulk[99].Seq != 120 {
		t.Fatalf("expected seq 21..120 remaining, got len=%d first=%d last=%d (%v)",
			len(remainingBulk), remainingBulk[0].Seq, remainingBulk[len(remainingBulk)-1].Seq, err)
	}

	// Test 3-day TTL eviction and FTS5 delete trigger synchronization
	oldTS := now.Add(-73 * time.Hour).UnixMilli()
	if _, err := s.cacheDB.ExecContext(ctx,
		`UPDATE cached_events SET cached_at = ? WHERE event_id = 'ev-2'`, oldTS,
	); err != nil {
		t.Fatalf("backdate ev-2: %v", err)
	}
	deletedTTL, err := s.EvictCache(ctx, 72*time.Hour, 100, 256*1024*1024)
	if err != nil || deletedTTL != 2 {
		t.Fatalf("expected both repeated source events to be TTL-evicted, got %d (%v)", deletedTTL, err)
	}
	hitsAfterDelete, err := s.SearchCachedEvents(ctx, "kubernetes rollout", 10)
	if err != nil || len(hitsAfterDelete) != 0 {
		t.Fatalf("expected FTS5 index to drop deleted ev-2, got %+v (%v)", hitsAfterDelete, err)
	}

	// Test byte cap eviction
	statsBefore, err := s.CacheStats(ctx)
	if err != nil {
		t.Fatalf("CacheStats before byte cap: %v", err)
	}
	if statsBefore.EventCount != 104 || statsBefore.SessionCount != 2 || statsBefore.DBBytes <= 0 {
		t.Fatalf("unexpected CacheStats: %+v", statsBefore)
	}

	// Set byte cap smaller than current DBBytes so size eviction runs and drains rows cleanly
	deletedBytes, err := s.EvictCache(ctx, 72*time.Hour, 100, 4096)
	if err != nil {
		t.Fatalf("EvictCache byte cap: %v", err)
	}
	if deletedBytes != 104 {
		t.Fatalf("expected all 104 remaining events evicted under tiny byte cap, got %d", deletedBytes)
	}
	statsAfter, err := s.CacheStats(ctx)
	if err != nil {
		t.Fatalf("CacheStats after byte cap: %v", err)
	}
	if statsAfter.EventCount != 0 {
		t.Fatalf("expected 0 cached events after byte cap drain, got %d", statsAfter.EventCount)
	}
}

func TestEvictCacheTruncatesWAL(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()
	now := time.Now().UTC()
	walPath := s.cachePath + "-wal"

	assertWALTruncated := func(stage string) {
		t.Helper()
		info, err := os.Stat(walPath)
		if errors.Is(err, os.ErrNotExist) {
			return
		}
		if err != nil {
			t.Fatalf("%s stat %s: %v", stage, walPath, err)
		}
		if info.Size() != 0 {
			t.Fatalf("%s expected WAL size 0, got %d", stage, info.Size())
		}
	}

	initial := []protocol.TranscriptEvent{
		{
			EventID:   "wal-ev-1",
			SessionID: "s-wal-1",
			Seq:       1,
			Kind:      "user_message",
			Payload:   json.RawMessage(`{"text":"hello wal checkpoint"}`),
			EmittedAt: now,
		},
		{
			EventID:   "wal-ev-2",
			SessionID: "s-wal-1",
			Seq:       2,
			Kind:      "assistant_message",
			Payload:   json.RawMessage(`{"text":"checkpointing wal"}`),
			EmittedAt: now,
		},
	}
	if err := s.AppendCachedEvents(ctx, initial); err != nil {
		t.Fatalf("AppendCachedEvents initial: %v", err)
	}
	infoBefore, err := os.Stat(walPath)
	if err != nil {
		t.Fatalf("stat %s after initial append: %v", walPath, err)
	}
	if infoBefore.Size() <= 0 {
		t.Fatalf("expected WAL size > 0 after initial append, got %d", infoBefore.Size())
	}

	// Permissive thresholds -> deleted == 0, yet WAL must still be checkpointed and truncated.
	deleted, err := s.EvictCache(ctx, 72*time.Hour, 100, 256*1024*1024)
	if err != nil {
		t.Fatalf("EvictCache permissive: %v", err)
	}
	if deleted != 0 {
		t.Fatalf("expected 0 deleted on permissive eviction, got %d", deleted)
	}
	assertWALTruncated("after permissive EvictCache")

	// Insert bulk events so WAL grows > 0 again and eviction deletes rows (deleted > 0).
	bulk := make([]protocol.TranscriptEvent, 0, 120)
	for i := 1; i <= 120; i++ {
		bulk = append(bulk, protocol.TranscriptEvent{
			EventID:   fmt.Sprintf("wal-bulk-%03d", i),
			SessionID: "s-wal-bulk",
			Seq:       int64(i),
			Kind:      "assistant_delta",
			Payload:   json.RawMessage(fmt.Sprintf(`{"text":"wal bulk chunk %d"}`, i)),
			EmittedAt: now,
		})
	}
	if err := s.AppendCachedEvents(ctx, bulk); err != nil {
		t.Fatalf("AppendCachedEvents bulk: %v", err)
	}
	infoBulk, err := os.Stat(walPath)
	if err != nil {
		t.Fatalf("stat %s after bulk append: %v", walPath, err)
	}
	if infoBulk.Size() <= 0 {
		t.Fatalf("expected WAL size > 0 after bulk append, got %d", infoBulk.Size())
	}

	deletedBulk, err := s.EvictCache(ctx, 72*time.Hour, 100, 256*1024*1024)
	if err != nil {
		t.Fatalf("EvictCache bulk: %v", err)
	}
	if deletedBulk != 20 {
		t.Fatalf("expected 20 deleted on bulk eviction, got %d", deletedBulk)
	}
	assertWALTruncated("after bulk EvictCache")
}
