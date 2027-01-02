package agents

import (
	"context"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestReadJSONLHeadTailSkipsLargeMiddle(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "huge.jsonl")
	f, err := os.Create(path)
	if err != nil {
		t.Fatal(err)
	}
	_, _ = f.WriteString(mustJSONLine(map[string]any{"sessionId": "huge-1", "cwd": "/repo", "marker": "head"}) + "\n")
	pad := strings.Repeat("x", 4096)
	for i := 0; i < 800; i++ { // > 3.2 MiB middle
		_, _ = f.WriteString(mustJSONLine(map[string]any{"marker": fmt.Sprintf("mid-%d", i), "text": pad}) + "\n")
	}
	_, _ = f.WriteString(mustJSONLine(map[string]any{"marker": "tail-final", "text": "done"}) + "\n")
	if err := f.Close(); err != nil {
		t.Fatal(err)
	}

	var sawHead, sawTail, sawMid bool
	lastIdx := -1
	if err := readJSONLHeadTail(path, discoveryHeadBytes, discoveryTailBytes, func(idx int, obj map[string]any) {
		if idx <= lastIdx {
			t.Fatalf("expected strictly monotonic idx, got %d after %d", idx, lastIdx)
		}
		lastIdx = idx
		switch extractString(obj, "marker") {
		case "head":
			sawHead = true
		case "tail-final":
			sawTail = true
		case "mid-400":
			sawMid = true
		}
	}); err != nil {
		t.Fatalf("readJSONLHeadTail: %v", err)
	}
	if !sawHead || !sawTail || sawMid {
		t.Fatalf("unexpected markers: head=%v tail=%v mid=%v", sawHead, sawTail, sawMid)
	}
}

func TestCollectEngineUsageSummariesPerFileCache(t *testing.T) {
	codexHome := t.TempDir()
	claudeHome := t.TempDir()
	t.Setenv("AGF_CODEX_HOME", codexHome)
	t.Setenv("AGF_CLAUDE_HOME", claudeHome)
	t.Setenv("AGF_AGY_SLOTS_DIR", t.TempDir())
	t.Setenv("AGF_AGY_DEFAULT_HOME", t.TempDir())
	InvalidateEngineUsageCache()
	t.Cleanup(InvalidateEngineUsageCache)

	codexDir := filepath.Join(codexHome, "sessions")
	if err := os.MkdirAll(codexDir, 0o755); err != nil {
		t.Fatal(err)
	}
	nowStr := time.Now().UTC().Format(time.RFC3339)
	codexFile := filepath.Join(codexDir, "rollout-1.jsonl")
	line := mustJSONLine(map[string]any{
		"timestamp": nowStr,
		"type":      "event_msg",
		"payload": map[string]any{
			"type": "token_count",
			"info": map[string]any{
				"total_token_usage": map[string]any{"input_tokens": 100, "output_tokens": 50},
				"last_token_usage":  map[string]any{"input_tokens": 100, "output_tokens": 50},
			},
		},
	}) + "\n"
	if err := os.WriteFile(codexFile, []byte(line), 0o644); err != nil {
		t.Fatal(err)
	}

	s1 := CollectEngineUsageSummaries(context.Background())
	if s1[protocol.EngineCodex].Tokens24h != 150 {
		t.Fatalf("expected 150 tokens on cold scan, got %d", s1[protocol.EngineCodex].Tokens24h)
	}

	// Expire ONLY the aggregate cache while leaving per-file cache populated.
	engineUsageCacheMu.Lock()
	engineUsageCache.cachedAt = time.Time{}
	engineUsageCacheMu.Unlock()

	s2 := CollectEngineUsageSummaries(context.Background())
	if s2[protocol.EngineCodex].Tokens24h != 150 {
		t.Fatalf("expected 150 tokens from per-file cache, got %d", s2[protocol.EngineCodex].Tokens24h)
	}
	engineUsageCacheMu.Lock()
	cachedEntries := len(codexFileCache)
	engineUsageCacheMu.Unlock()
	if cachedEntries != 1 {
		t.Fatalf("expected 1 cached codex file entry, got %d", cachedEntries)
	}
}

func TestCaptureTurnDiffLargeFileCapped(t *testing.T) {
	if _, err := exec.LookPath("git"); err != nil {
		t.Skip("git not available")
	}
	repoDir := t.TempDir()
	run := func(args ...string) {
		t.Helper()
		cmd := exec.Command("git", append([]string{"-C", repoDir}, args...)...)
		if out, err := cmd.CombinedOutput(); err != nil {
			t.Fatalf("git %v: %v (%s)", args, err, string(out))
		}
	}
	run("init")
	run("config", "user.email", "test@example.com")
	run("config", "user.name", "Test")
	target := filepath.Join(repoDir, "big.txt")
	if err := os.WriteFile(target, []byte("initial\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	run("add", "big.txt")
	run("commit", "-m", "init")

	// Modify file with >512 KiB content.
	var sb strings.Builder
	for i := 0; i < 6000; i++ {
		sb.WriteString("line ")
		sb.WriteString(strings.Repeat("a", 95))
		sb.WriteByte('\n')
	}
	if err := os.WriteFile(target, []byte(sb.String()), 0o644); err != nil {
		t.Fatal(err)
	}

	_, patch, _, state := CaptureTurnDiffWithState(context.Background(), repoDir)
	if state != "truncated" {
		t.Fatalf("expected capture_state=truncated, got %q", state)
	}
	if len(patch) > MaxDiffPatchBytes {
		t.Fatalf("expected patch <= %d bytes, got %d", MaxDiffPatchBytes, len(patch))
	}
}

func TestWorktreeLocksDeletedAfterUnlock(t *testing.T) {
	unlock := lockWorktreeKeys(filepath.Join(t.TempDir(), "wt-a"), filepath.Join(t.TempDir(), "wt-b"))
	worktreeOpMu.Lock()
	during := len(worktreeLocks)
	worktreeOpMu.Unlock()
	if during == 0 {
		t.Fatal("expected lock entries while held")
	}
	unlock()
	worktreeOpMu.Lock()
	after := len(worktreeLocks)
	worktreeOpMu.Unlock()
	if after != 0 {
		t.Fatalf("expected 0 lock entries after unlock, got %d", after)
	}
}

func BenchmarkSyncOnceUnchanged200Sessions(b *testing.B) {
	claudeHome := b.TempDir()
	b.Setenv("AGF_CLAUDE_HOME", claudeHome)
	b.Setenv("AGF_CODEX_HOME", b.TempDir())
	b.Setenv("AGF_HERMES_HOME", b.TempDir())
	b.Setenv("AGF_AGY_NATIVE_HOME", b.TempDir())
	b.Setenv("AGF_AGY_SLOTS_DIR", b.TempDir())
	b.Setenv("AGF_AGY_DEFAULT_HOME", b.TempDir())
	b.Setenv("AGF_ZCODE_HOME", b.TempDir())

	projDir := filepath.Join(claudeHome, "projects", "bench-proj")
	if err := os.MkdirAll(projDir, 0o755); err != nil {
		b.Fatal(err)
	}
	for i := 0; i < 60; i++ {
		p := filepath.Join(projDir, fmt.Sprintf("sess-%03d.jsonl", i))
		content := mustJSONLine(map[string]any{
			"sessionId": fmt.Sprintf("bench-sess-%03d", i),
			"cwd":       projDir,
			"timestamp": "2026-12-17T08:00:00Z",
			"type":      "user",
			"message":   map[string]any{"role": "user", "content": fmt.Sprintf("hello %d", i)},
		}) + "\n"
		if err := os.WriteFile(p, []byte(content), 0o644); err != nil {
			b.Fatal(err)
		}
	}

	mgr := NewManager(&config.NodeConfig{})
	syncer := NewSyncer(mgr, "node-bench", nil)
	syncer.SetEmitFunc(func(_ protocol.SessionSyncPayload) error { return nil })
	// Warm sessionParseCache and initial full sync.
	_ = syncer.SyncOnce(context.Background())

	b.ReportAllocs()
	b.ResetTimer()
	for i := 0; i < b.N; i++ {
		_ = syncer.SyncOnce(context.Background())
	}
}
