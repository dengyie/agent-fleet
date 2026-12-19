package agents

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

func isolateSyncAckTestEnv(t *testing.T) string {
	t.Helper()
	claudeHome := t.TempDir()
	t.Setenv("AGF_CLAUDE_HOME", claudeHome)
	t.Setenv("AGF_CODEX_HOME", t.TempDir())
	t.Setenv("AGF_HERMES_HOME", t.TempDir())
	t.Setenv("AGF_AGY_NATIVE_HOME", t.TempDir())
	t.Setenv("AGF_AGY_SLOTS_DIR", t.TempDir())
	t.Setenv("AGF_AGY_DEFAULT_HOME", t.TempDir())
	t.Setenv("AGF_ZCODE_HOME", t.TempDir())
	t.Setenv("AGF_ZCODE_BRIDGE_FILE", filepath.Join(t.TempDir(), "no-bridge.json"))
	return claudeHome
}

func marshalJSONLine(t *testing.T, v any) string {
	t.Helper()
	b, err := json.Marshal(v)
	if err != nil {
		t.Fatalf("json.Marshal: %v", err)
	}
	return string(b) + "\n"
}

func TestSyncerFailedFullSyncRetriesAsFullSync(t *testing.T) {
	claudeHome := isolateSyncAckTestEnv(t)
	projDir := filepath.Join(claudeHome, "projects", "ack-full")
	if err := os.MkdirAll(projDir, 0o755); err != nil {
		t.Fatal(err)
	}
	s1Path := filepath.Join(projDir, "ack-full-1.jsonl")
	s2Path := filepath.Join(projDir, "ack-full-2.jsonl")
	if err := os.WriteFile(s1Path, []byte(marshalJSONLine(t, map[string]any{
		"sessionId": "ack-full-1",
		"cwd":       projDir,
		"timestamp": "2026-12-17T08:00:00Z",
		"type":      "user",
		"message":   map[string]any{"role": "user", "content": "one"},
	})), 0o644); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(s2Path, []byte(marshalJSONLine(t, map[string]any{
		"sessionId": "ack-full-2",
		"cwd":       projDir,
		"timestamp": "2026-12-17T08:00:00Z",
		"type":      "user",
		"message":   map[string]any{"role": "user", "content": "two"},
	})), 0o644); err != nil {
		t.Fatal(err)
	}

	curNow := time.Date(2026, 12, 17, 9, 0, 0, 0, time.UTC)
	mgr := NewManager(&config.NodeConfig{})
	var shouldFail atomic.Bool
	shouldFail.Store(true)
	var mu sync.Mutex
	var emitted []protocol.SessionSyncPayload

	syncer := NewSyncer(mgr, "node-ack-full", nil)
	syncer.nowFn = func() time.Time { return curNow }
	syncer.SetEmitFunc(func(p protocol.SessionSyncPayload) error {
		if shouldFail.Load() {
			return errors.New("hub disconnected")
		}
		mu.Lock()
		emitted = append(emitted, p)
		mu.Unlock()
		return nil
	})

	// 1. Failed initial full sync must return false and must NOT commit lastFullSyncAt or hashes.
	if syncer.SyncOnce(context.Background()) {
		t.Fatal("expected SyncOnce to return false when emit fails")
	}
	syncer.mu.Lock()
	fullSyncZero := syncer.lastFullSyncAt.IsZero()
	hashCount := len(syncer.lastSessionHashes)
	slotsHash := syncer.lastSlotsHash
	syncer.mu.Unlock()
	if !fullSyncZero || hashCount != 0 || slotsHash != "" {
		t.Fatalf("failed full sync mutated state: fullSyncZero=%v hashes=%d slotsHash=%q", fullSyncZero, hashCount, slotsHash)
	}

	// 2. Once emit succeeds, next SyncOnce retries as a full sync with all sessions + AGYSlots.
	shouldFail.Store(false)
	curNow = curNow.Add(10 * time.Second)
	if !syncer.SyncOnce(context.Background()) {
		t.Fatal("expected retry SyncOnce to return true once emit succeeds")
	}
	mu.Lock()
	gotCount := len(emitted)
	var first protocol.SessionSyncPayload
	if gotCount > 0 {
		first = emitted[0]
	}
	mu.Unlock()
	if gotCount != 1 || len(first.Sessions) != 2 || len(first.AGYSlots) != 11 {
		t.Fatalf("expected 1 full sync payload with 2 sessions and 11 slots, got count=%d payload=%+v", gotCount, first)
	}

	// 3. Subsequent unchanged SyncOnce returns false and emits nothing.
	curNow = curNow.Add(10 * time.Second)
	if syncer.SyncOnce(context.Background()) {
		t.Fatal("expected third unchanged SyncOnce to return false")
	}
	mu.Lock()
	finalCount := len(emitted)
	mu.Unlock()
	if finalCount != 1 {
		t.Fatalf("expected no duplicate emit after successful full sync, got %d", finalCount)
	}
}

func TestSyncerFailedDeltaSyncRetriesAndDoesNotCommitHashes(t *testing.T) {
	claudeHome := isolateSyncAckTestEnv(t)
	projDir := filepath.Join(claudeHome, "projects", "ack-delta")
	if err := os.MkdirAll(projDir, 0o755); err != nil {
		t.Fatal(err)
	}
	s1Path := filepath.Join(projDir, "ack-delta-1.jsonl")
	s2Path := filepath.Join(projDir, "ack-delta-2.jsonl")
	s1Line1 := marshalJSONLine(t, map[string]any{
		"sessionId": "ack-delta-1",
		"cwd":       projDir,
		"timestamp": "2026-12-17T08:00:00Z",
		"type":      "user",
		"message":   map[string]any{"role": "user", "content": "alpha"},
	})
	s2Line1 := marshalJSONLine(t, map[string]any{
		"sessionId": "ack-delta-2",
		"cwd":       projDir,
		"timestamp": "2026-12-17T08:00:00Z",
		"type":      "user",
		"message":   map[string]any{"role": "user", "content": "beta"},
	})
	if err := os.WriteFile(s1Path, []byte(s1Line1), 0o644); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(s2Path, []byte(s2Line1), 0o644); err != nil {
		t.Fatal(err)
	}

	curNow := time.Date(2026, 12, 17, 9, 0, 0, 0, time.UTC)
	mgr := NewManager(&config.NodeConfig{})
	var shouldFail atomic.Bool
	var mu sync.Mutex
	var emitted []protocol.SessionSyncPayload

	syncer := NewSyncer(mgr, "node-ack-delta", nil)
	syncer.nowFn = func() time.Time { return curNow }
	syncer.SetEmitFunc(func(p protocol.SessionSyncPayload) error {
		if shouldFail.Load() {
			return errors.New("send failed")
		}
		mu.Lock()
		emitted = append(emitted, p)
		mu.Unlock()
		return nil
	})

	// Initial full sync succeeds.
	if !syncer.SyncOnce(context.Background()) {
		t.Fatal("expected initial full sync to succeed")
	}

	syncer.mu.Lock()
	baselineS1Hash := syncer.lastSessionHashes[string(protocol.EngineClaudeCode)+"\x00ack-delta-1"]
	baselineSlotsHash := syncer.lastSlotsHash
	syncer.mu.Unlock()

	// Mutate session ack-delta-1 and AGY slot 1 while emit fails.
	s1Line2 := marshalJSONLine(t, map[string]any{
		"sessionId": "ack-delta-1",
		"cwd":       projDir,
		"timestamp": "2026-12-17T08:05:00Z",
		"type":      "assistant",
		"message":   map[string]any{"role": "assistant", "content": "alpha-reply"},
	})
	if err := os.WriteFile(s1Path, []byte(s1Line1+s1Line2), 0o644); err != nil {
		t.Fatal(err)
	}
	cliDir1, err := AGYSlotCLIDir(1)
	if err != nil {
		t.Fatal(err)
	}
	if err := os.MkdirAll(cliDir1, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(cliDir1, "antigravity-oauth-token"), []byte(`{"id_token_email":"slot1@example.com"}`), 0o600); err != nil {
		t.Fatal(err)
	}

	shouldFail.Store(true)
	curNow = curNow.Add(time.Minute)
	if syncer.SyncOnce(context.Background()) {
		t.Fatal("expected failed delta SyncOnce to return false")
	}

	// Verify neither session hash nor slots hash changed after failed emit.
	syncer.mu.Lock()
	afterFailS1Hash := syncer.lastSessionHashes[string(protocol.EngineClaudeCode)+"\x00ack-delta-1"]
	afterFailSlotsHash := syncer.lastSlotsHash
	syncer.mu.Unlock()
	if afterFailS1Hash != baselineS1Hash || afterFailSlotsHash != baselineSlotsHash {
		t.Fatalf("failed delta sync mutated hashes: s1 %q->%q, slots %q->%q", baselineS1Hash, afterFailS1Hash, baselineSlotsHash, afterFailSlotsHash)
	}

	// Second attempt succeeds -> emits ONLY ack-delta-1 + updated AGYSlots.
	shouldFail.Store(false)
	curNow = curNow.Add(time.Minute)
	if !syncer.SyncOnce(context.Background()) {
		t.Fatal("expected retry delta SyncOnce to return true")
	}
	mu.Lock()
	emitLen := len(emitted)
	var delta protocol.SessionSyncPayload
	if emitLen >= 2 {
		delta = emitted[1]
	}
	mu.Unlock()
	if emitLen != 2 || len(delta.Sessions) != 1 || delta.Sessions[0].NativeID != "ack-delta-1" || len(delta.AGYSlots) != 11 {
		t.Fatalf("expected delta retry to emit ack-delta-1 and 11 slots, got len=%d delta=%+v", emitLen, delta)
	}

	// Third attempt with no changes -> returns false (no duplicate emit).
	curNow = curNow.Add(time.Minute)
	if syncer.SyncOnce(context.Background()) {
		t.Fatal("expected third unchanged SyncOnce to return false")
	}
	mu.Lock()
	finalLen := len(emitted)
	mu.Unlock()
	if finalLen != 2 {
		t.Fatalf("expected 2 total emits without duplicates, got %d", finalLen)
	}
}
