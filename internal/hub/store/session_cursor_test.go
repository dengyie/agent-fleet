package store

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"path/filepath"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestCacheV1MigrationPreservesRowsFTSAndRollsBackAtomically(t *testing.T) {
	ctx := context.Background()
	path := filepath.Join(t.TempDir(), "cache-v1.db")
	db, err := sql.Open(sqliteDriver, buildSQLiteDSN(path, "_pragma=busy_timeout(5000)"))
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	if err := applyMigrations(ctx, db, cacheMigrations[:1], true); err != nil {
		t.Fatal(err)
	}
	if _, err := db.ExecContext(ctx, `INSERT INTO cached_events(event_id,session_id,seq,kind,payload_json,text_preview,emitted_at,cached_at) VALUES ('same-source','s1',7,'assistant_message','{"text":"migration sentinel"}','migration sentinel','2026-01-01T00:00:00Z',1)`); err != nil {
		t.Fatal(err)
	}
	if err := applyMigrations(ctx, db, cacheMigrations, true); err != nil {
		t.Fatalf("migrate v1 cache: %v", err)
	}
	var count int
	var cursor int64
	if err := db.QueryRowContext(ctx, `SELECT COUNT(*),MIN(hub_cursor) FROM cached_events`).Scan(&count, &cursor); err != nil {
		t.Fatal(err)
	}
	if count != 1 || cursor <= 0 {
		t.Fatalf("migration rows=%d cursor=%d", count, cursor)
	}
	if err := db.QueryRowContext(ctx, `SELECT COUNT(*) FROM cached_events_fts WHERE cached_events_fts MATCH 'sentinel'`).Scan(&count); err != nil || count != 1 {
		t.Fatalf("FTS rebuild count=%d err=%v", count, err)
	}
	var integrity string
	if err := db.QueryRowContext(ctx, `PRAGMA integrity_check`).Scan(&integrity); err != nil || integrity != "ok" {
		t.Fatalf("integrity=%q err=%v", integrity, err)
	}

	brokenPath := filepath.Join(t.TempDir(), "cache-rollback.db")
	broken, err := sql.Open(sqliteDriver, buildSQLiteDSN(brokenPath, "_pragma=busy_timeout(5000)"))
	if err != nil {
		t.Fatal(err)
	}
	defer broken.Close()
	if err := applyMigrations(ctx, broken, cacheMigrations[:1], true); err != nil {
		t.Fatal(err)
	}
	if _, err := broken.ExecContext(ctx, `CREATE TABLE cache_metadata(id INTEGER)`); err != nil {
		t.Fatal(err)
	}
	if err := applyMigrations(ctx, broken, cacheMigrations, true); err == nil {
		t.Fatal("expected migration to fail on pre-existing metadata schema")
	}
	var version int
	if err := broken.QueryRowContext(ctx, `PRAGMA user_version`).Scan(&version); err != nil {
		t.Fatal(err)
	}
	if version != 1 {
		t.Fatalf("failed migration advanced version to %d", version)
	}
	if err := broken.QueryRowContext(ctx, `SELECT COUNT(*) FROM pragma_table_info('cached_events') WHERE name='hub_cursor'`).Scan(&count); err != nil || count != 0 {
		t.Fatalf("failed migration changed old table count=%d err=%v", count, err)
	}
}

func TestHubCursorTailBeforeAfterAndRepeatedSourceIdentity(t *testing.T) {
	st := openTestStore(t)
	ctx := context.Background()
	const sid = "hub-cursor-session"
	classes := []string{"history", "tail_seed", "live", "tail_seed", "live"}
	batch := make([]protocol.TranscriptEvent, len(classes))
	for i, class := range classes {
		batch[i] = protocol.TranscriptEvent{EventID: "repeated-source-id", SessionID: sid, Seq: int64(i + 1), Kind: "assistant_message", Payload: json.RawMessage(`{"text":"same text"}`), EmittedAt: time.Now().UTC(), CaptureClass: class}
	}
	for i, class := range classes {
		if err := st.AppendCachedEventsWithClass(ctx, []protocol.TranscriptEvent{batch[i]}, class); err != nil {
			t.Fatal(err)
		}
	}
	tail, err := st.ListCachedEventTail(ctx, sid, 2)
	if err != nil {
		t.Fatal(err)
	}
	if len(tail.Events) != 2 || tail.Events[0].Seq != 4 || tail.Events[1].Seq != 5 || tail.LiveCursor != tail.Events[1].HubCursor {
		t.Fatalf("tail=%+v live=%d", tail.Events, tail.LiveCursor)
	}
	if tail.Events[0].HubCursor <= 0 || tail.Events[0].HubCursor == tail.Events[1].HubCursor {
		t.Fatalf("events lack unique hub identity: %+v", tail.Events)
	}
	before, err := st.ListCachedEventsBeforeCursor(ctx, sid, tail.Events[0].HubCursor, 10)
	if err != nil {
		t.Fatal(err)
	}
	if len(before.Events) != 2 || before.Events[0].Seq != 2 || before.Events[1].Seq != 3 {
		t.Fatalf("before page included history or missed live rows: %+v", before.Events)
	}
	if err := st.AppendCachedEventsWithClass(ctx, []protocol.TranscriptEvent{{EventID: "repeated-source-id", SessionID: sid, Seq: 6, Kind: "assistant_delta", Payload: json.RawMessage(`{"text":"new"}`)}}, "live"); err != nil {
		t.Fatal(err)
	}
	after, err := st.ListCachedLiveEventsAfterCursor(ctx, sid, tail.LiveCursor, 10)
	if err != nil {
		t.Fatal(err)
	}
	if len(after.Events) != 1 || after.Events[0].Seq != 6 || after.Events[0].CaptureClass != "live" {
		t.Fatalf("after page=%+v", after.Events)
	}
	all, _, err := st.ListCachedEvents(ctx, sid, 0, 0, 20)
	if err != nil {
		t.Fatal(err)
	}
	if len(all) != 6 {
		t.Fatalf("same event_id/seq/text collapsed rows: %d", len(all))
	}
}

func TestHubCursorDoesNotDeduplicateIdenticalVendorSequenceAndText(t *testing.T) {
	st := openTestStore(t)
	ctx := context.Background()
	first := protocol.TranscriptEvent{EventID: "same", SessionID: "identical-source", Seq: 7, Kind: "assistant_message", Payload: json.RawMessage(`{"text":"identical"}`)}
	second := first
	for _, event := range []protocol.TranscriptEvent{first, second} {
		if err := st.AppendCachedEvents(ctx, []protocol.TranscriptEvent{event}); err != nil {
			t.Fatal(err)
		}
	}
	page, err := st.ListCachedEventTail(ctx, "identical-source", 10)
	if err != nil {
		t.Fatal(err)
	}
	if len(page.Events) != 2 || page.Events[0].HubCursor == page.Events[1].HubCursor {
		t.Fatalf("identical source rows collapsed or share identity: %+v", page.Events)
	}
}

func TestSessionDirectorySnapshotDoesNotShiftOnInsertOrUpdate(t *testing.T) {
	st := openTestStore(t)
	seedMessageOperation(t, st)
	ctx := context.Background()
	fixed := time.Date(2026, 12, 10, 0, 0, 0, 0, time.UTC)
	for _, id := range []string{"dir-a", "dir-b", "dir-c", "dir-d"} {
		if _, err := st.UpsertSession(ctx, SessionRecord{ID: id, NodeID: "node-operations", Source: protocol.SourceNativeAgent, Engine: protocol.EngineClaudeCode, Title: id, Status: protocol.StatusIdle, CreatedAt: fixed, UpdatedAt: fixed}); err != nil {
			t.Fatal(err)
		}
	}
	first, err := st.ListSessionDirectoryPage(ctx, "", 0, 0, 2)
	if err != nil {
		t.Fatal(err)
	}
	if !first.HasMore || len(first.Sessions) != 2 || first.Sessions[0].ID != "dir-d" || first.Sessions[1].ID != "dir-c" {
		t.Fatalf("first stable page=%+v", first)
	}
	if err := st.UpdateSessionStatus(ctx, "dir-a", protocol.StatusRunning, 0); err != nil {
		t.Fatal(err)
	}
	if _, err := st.UpsertSession(ctx, SessionRecord{ID: "000-new-session", NodeID: "node-operations", Source: protocol.SourceNativeAgent, Engine: protocol.EngineClaudeCode, Title: "new", Status: protocol.StatusIdle, CreatedAt: fixed, UpdatedAt: fixed}); err != nil {
		t.Fatal(err)
	}
	second, err := st.ListSessionDirectoryPage(ctx, first.Generation, first.SnapshotSeq, first.LastSeq, 2)
	if err != nil {
		t.Fatal(err)
	}
	if !second.HasMore || len(second.Sessions) != 2 || second.Sessions[0].ID != "dir-b" || second.Sessions[1].ID != "dir-a" {
		t.Fatalf("continued stable page=%+v", second)
	}
	third, err := st.ListSessionDirectoryPage(ctx, first.Generation, first.SnapshotSeq, second.LastSeq, 2)
	if err != nil || !third.HasMore || len(third.Sessions) != 2 || third.Sessions[0].ID == "000-new-session" || third.Sessions[1].ID == "000-new-session" {
		t.Fatalf("final snapshot page=%+v err=%v", third, err)
	}
	fourth, err := st.ListSessionDirectoryPage(ctx, first.Generation, first.SnapshotSeq, third.LastSeq, 2)
	if err != nil || fourth.HasMore || len(fourth.Sessions) != 1 || fourth.Sessions[0].ID == "000-new-session" {
		t.Fatalf("old snapshot tail=%+v err=%v", fourth, err)
	}
	if _, err := st.ListSessionDirectoryPage(ctx, "wrong-generation", first.SnapshotSeq, first.LastSeq, 2); !errors.Is(err, ErrCursorExpired) {
		t.Fatalf("generation mismatch=%v", err)
	}
	if _, err := st.ListSessionDirectoryPage(ctx, first.Generation, first.SnapshotSeq+100, first.LastSeq, 2); !errors.Is(err, ErrNotFound) {
		t.Fatalf("beyond high-water=%v", err)
	}
}

func TestCursorGenerationsRemainStableOnReopenAndRotateAfterRestore(t *testing.T) {
	dir := t.TempDir()
	st, err := Open(dir)
	if err != nil {
		t.Fatal(err)
	}
	cacheA, directoryA, err := st.CursorGenerations(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	if err := st.Close(); err != nil {
		t.Fatal(err)
	}
	st, err = Open(dir)
	if err != nil {
		t.Fatal(err)
	}
	defer st.Close()
	cacheB, directoryB, err := st.CursorGenerations(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	if cacheA != cacheB || directoryA != directoryB {
		t.Fatalf("ordinary restart invalidated cursor generations: cache %q/%q directory %q/%q", cacheA, cacheB, directoryA, directoryB)
	}
	if err := st.InvalidateCursorsAfterRestore(context.Background()); err != nil {
		t.Fatal(err)
	}
	cacheC, directoryC, err := st.CursorGenerations(context.Background())
	if err != nil {
		t.Fatal(err)
	}
	if cacheB == cacheC || directoryB == directoryC {
		t.Fatalf("restore invalidation did not rotate generations: cache %q/%q directory %q/%q", cacheB, cacheC, directoryB, directoryC)
	}
}

func TestSessionDirectorySnapshotSurvivesDeletionOfHighestSequence(t *testing.T) {
	st := openTestStore(t)
	ctx := context.Background()
	seedMessageOperation(t, st)
	for _, id := range []string{"snapshot-a", "snapshot-b", "snapshot-c"} {
		if _, err := st.UpsertSession(ctx, SessionRecord{ID: id, NodeID: "node-operations", Source: protocol.SourceNativeAgent, Engine: protocol.EngineClaudeCode, Title: id, Status: protocol.StatusIdle}); err != nil {
			t.Fatal(err)
		}
	}
	first, err := st.ListSessionDirectoryPage(ctx, "", 0, 0, 1)
	if err != nil || !first.HasMore {
		t.Fatalf("first page=%+v err=%v", first, err)
	}
	if _, err := st.writer.ExecContext(ctx, `DELETE FROM sessions WHERE id='snapshot-c'`); err != nil {
		t.Fatal(err)
	}
	second, err := st.ListSessionDirectoryPage(ctx, first.Generation, first.SnapshotSeq, first.LastSeq, 2)
	if err != nil {
		t.Fatalf("valid snapshot rejected after deleting highest sequence: %v", err)
	}
	if len(second.Sessions) != 2 || second.Sessions[0].ID != "snapshot-b" || second.Sessions[1].ID != "snapshot-a" {
		t.Fatalf("continued page=%+v, want remaining older rows", second)
	}
}

func TestOpenRejectsDamagedCurrentCoreAndCacheWithoutResettingThem(t *testing.T) {
	ctx := context.Background()
	coreDir := t.TempDir()
	coreStore, err := Open(coreDir)
	if err != nil {
		t.Fatal(err)
	}
	seedMessageOperation(t, coreStore)
	if err := coreStore.Close(); err != nil {
		t.Fatal(err)
	}
	db, err := sql.Open(sqliteDriver, buildSQLiteDSN(filepath.Join(coreDir, "fleet.db"), "_pragma=busy_timeout(5000)"))
	if err != nil {
		t.Fatal(err)
	}
	if _, err := db.ExecContext(ctx, `DROP TABLE session_message_operations`); err != nil {
		t.Fatal(err)
	}
	if err := db.Close(); err != nil {
		t.Fatal(err)
	}
	if _, err := Open(coreDir); err == nil {
		t.Fatal("damaged current core schema was silently accepted")
	}
	db, err = sql.Open(sqliteDriver, buildSQLiteDSN(filepath.Join(coreDir, "fleet.db"), "_pragma=busy_timeout(5000)"))
	if err != nil {
		t.Fatal(err)
	}
	var preserved int
	if err := db.QueryRowContext(ctx, `SELECT COUNT(*) FROM sessions WHERE id='session-a'`).Scan(&preserved); err != nil || preserved != 1 {
		t.Fatalf("core data was changed after rejection: count=%d err=%v", preserved, err)
	}
	_ = db.Close()

	cacheDir := t.TempDir()
	cacheStore, err := Open(cacheDir)
	if err != nil {
		t.Fatal(err)
	}
	if err := cacheStore.AppendCachedEvents(ctx, []protocol.TranscriptEvent{{EventID: "preserve-cache-row", SessionID: "cache-session", Seq: 1, Kind: "assistant_message", Payload: json.RawMessage(`{"text":"preserve"}`)}}); err != nil {
		t.Fatal(err)
	}
	if err := cacheStore.Close(); err != nil {
		t.Fatal(err)
	}
	db, err = sql.Open(sqliteDriver, buildSQLiteDSN(filepath.Join(cacheDir, "transcript_cache.db"), "_pragma=busy_timeout(5000)"))
	if err != nil {
		t.Fatal(err)
	}
	if _, err := db.ExecContext(ctx, `DROP TABLE cached_events_fts`); err != nil {
		t.Fatal(err)
	}
	if err := db.Close(); err != nil {
		t.Fatal(err)
	}
	if _, err := Open(cacheDir); err == nil {
		t.Fatal("damaged current cache schema was silently accepted")
	}
	db, err = sql.Open(sqliteDriver, buildSQLiteDSN(filepath.Join(cacheDir, "transcript_cache.db"), "_pragma=busy_timeout(5000)"))
	if err != nil {
		t.Fatal(err)
	}
	var eventRows int
	if err := db.QueryRowContext(ctx, `SELECT COUNT(*) FROM cached_events WHERE event_id='preserve-cache-row'`).Scan(&eventRows); err != nil || eventRows != 1 {
		t.Fatalf("cache data was changed after rejection: count=%d err=%v", eventRows, err)
	}
	_ = db.Close()
}
