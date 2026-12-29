package agents

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestMaybeHandleStreamQuestionNilCallbackDoesNotPanic(t *testing.T) {
	var stdin bytes.Buffer
	handled := maybeHandleStreamQuestion(context.Background(), RunOptions{
		SessionID: "sess-q-nil",
		CommandID: "cmd-q-nil",
		Engine:    protocol.EngineCodex,
	}, &stdin, map[string]any{
		"type":       "question_request",
		"request_id": "req-1",
		"prompt":     "Proceed?",
	})
	if !handled {
		t.Fatal("expected question_request to be handled")
	}
	out := stdin.String()
	if !strings.Contains(out, `"type":"question_answer"`) || !strings.Contains(out, `"dismissed":true`) {
		t.Fatalf("expected dismissed question_answer written to stdin, got %q", out)
	}
}

func TestACPConnLateResponseAfterCallTimeoutDoesNotPoisonConn(t *testing.T) {
	input, peerOut := io.Pipe()
	peerIn, output := io.Pipe()
	conn := newACPConn(input, output, nil, acpConnOptions{})
	defer conn.Close()

	firstWritten := make(chan struct{})
	secondReplyDone := make(chan struct{})
	keepOpen := make(chan struct{})
	defer close(keepOpen)
	go func() {
		defer peerOut.Close()
		defer peerIn.Close()
		dec := json.NewDecoder(peerIn)

		// Frame 1: timed-out request.
		var req1 map[string]any
		if err := dec.Decode(&req1); err != nil {
			return
		}
		close(firstWritten)

		// Frame 2: subsequent healthy request. Wait briefly so the timed-out
		// call has recorded req1["id"] in canceledIDs before we emit the late reply.
		var req2 map[string]any
		if err := dec.Decode(&req2); err != nil {
			return
		}
		raw1, _ := json.Marshal(req1["id"])
		raw2, _ := json.Marshal(req2["id"])
		_, _ = io.WriteString(peerOut, `{"jsonrpc":"2.0","id":`+string(raw1)+`,"result":{"stale":true}}`+"\n")
		_, _ = io.WriteString(peerOut, `{"jsonrpc":"2.0","id":`+string(raw2)+`,"result":{"ok":true}}`+"\n")
		close(secondReplyDone)
		<-keepOpen
	}()

	shortCtx, cancel := context.WithTimeout(context.Background(), 30*time.Millisecond)
	defer cancel()
	if _, err := conn.Call(shortCtx, "slow/op", map[string]any{}); err == nil {
		t.Fatal("expected first call to time out")
	}
	<-firstWritten

	ctx2, cancel2 := context.WithTimeout(context.Background(), 2*time.Second)
	defer cancel2()
	res, err := conn.Call(ctx2, "healthy/op", map[string]any{})
	if err != nil {
		t.Fatalf("second call after late canceled response failed: %v", err)
	}
	if !strings.Contains(string(res), `"ok":true`) {
		t.Fatalf("unexpected second call result: %s", string(res))
	}
	<-secondReplyDone
}

func TestAGYRuntimePoolAcquireVsIdleEvictRace(t *testing.T) {
	pool := newAGYRuntimePool()
	pool.idleTTL = 1 * time.Millisecond

	input, peerOut := io.Pipe()
	peerIn, output := io.Pipe()
	defer peerOut.Close()
	defer peerIn.Close()
	conn := newACPConn(input, output, nil, acpConnOptions{})
	rt := &agySessionRuntime{
		nativeID: "native-pool-race",
		slot:     1,
		conn:     conn,
	}
	pool.Put("sess-pool-race", 1, rt)

	var wg sync.WaitGroup
	for i := 0; i < 8; i++ {
		wg.Add(1)
		go func(id int) {
			defer wg.Done()
			for j := 0; j < 20; j++ {
				if id%2 == 0 {
					if acquired := pool.Acquire("sess-pool-race", 1, nil); acquired != nil {
						acquired.mu.Lock()
						acquired.inUse = false
						acquired.mu.Unlock()
						acquired.resetIdleTimer(time.Millisecond, func() {
							pool.EvictIfIdle("sess-pool-race", 1, acquired)
						})
					}
				} else {
					pool.EvictIfIdle("sess-pool-race", 1, rt)
				}
				time.Sleep(time.Millisecond)
			}
		}(i)
	}
	wg.Wait()
	pool.Evict("sess-pool-race", 1)
}

func TestAGYLoginChunkedOAuthURLNotTruncated(t *testing.T) {
	part1 := "Visit: https://accounts.google.com/o/oauth2/auth?client_id=123"
	part2 := "&redirect_uri=http://localhost:9999/cb\n"

	if got := extractCompleteGoogleOAuthURL(part1, false); got != "" {
		t.Fatalf("expected incomplete chunk without delimiter to wait, got %q", got)
	}
	got := extractCompleteGoogleOAuthURL(part1+part2, false)
	want := "https://accounts.google.com/o/oauth2/auth?client_id=123&redirect_uri=http://localhost:9999/cb"
	if got != want {
		t.Fatalf("complete OAuth URL = %q, want %q", got, want)
	}
	if gotEOF := extractCompleteGoogleOAuthURL(part1, true); gotEOF != "https://accounts.google.com/o/oauth2/auth?client_id=123" {
		t.Fatalf("expected EOF to flush buffered OAuth URL, got %q", gotEOF)
	}
}

func TestHermesDiscoverAndReadHistoryFromManagedHome(t *testing.T) {
	realHome := t.TempDir()
	managedHome := t.TempDir()
	t.Setenv("AGF_HERMES_HOME", realHome)
	t.Setenv("AGF_HERMES_MANAGED_HOME", managedHome)

	sessionsDir := filepath.Join(managedHome, "sessions")
	if err := os.MkdirAll(sessionsDir, 0o755); err != nil {
		t.Fatal(err)
	}
	workDir := filepath.Join(t.TempDir(), "proj")
	if err := os.MkdirAll(workDir, 0o755); err != nil {
		t.Fatal(err)
	}

	jsonl := strings.Join([]string{
		`{"session_id":"hermes-managed-1","cwd":` + v692MustJSONString(t, workDir) + `,"title":"Managed Hermes Session","role":"user","text":"hello managed","timestamp":"2026-12-29T10:00:00Z"}`,
		`{"session_id":"hermes-managed-1","role":"assistant","text":"hi from managed home","timestamp":"2026-12-29T10:00:05Z"}`,
	}, "\n") + "\n"
	if err := os.WriteFile(filepath.Join(sessionsDir, "hermes-managed-1.jsonl"), []byte(jsonl), 0o644); err != nil {
		t.Fatal(err)
	}

	adapter := NewHermesAdapter()
	projects := []config.ProjectConfig{{Name: "proj", Path: workDir}}
	entries, err := adapter.DiscoverSessions(context.Background(), projects)
	if err != nil {
		t.Fatalf("DiscoverSessions: %v", err)
	}
	if len(entries) != 1 || entries[0].NativeID != "hermes-managed-1" {
		t.Fatalf("expected managed Hermes session discovered, got %+v", entries)
	}

	hist, err := adapter.ReadHistory(context.Background(), protocol.ReadHistoryRequest{
		SessionID: "sess-h1",
		NativeID:  "hermes-managed-1",
	}, workDir)
	if err != nil {
		t.Fatalf("ReadHistory: %v", err)
	}
	if len(hist.Events) == 0 {
		t.Fatalf("expected transcript events from managed Hermes history, got %+v", hist)
	}
}

func v692MustJSONString(t *testing.T, s string) string {
	t.Helper()
	b, err := json.Marshal(s)
	if err != nil {
		t.Fatal(err)
	}
	return string(b)
}

func TestRevertToCheckpointPreservesGitIndexAndLargePartialUntracked(t *testing.T) {
	repoDir := t.TempDir()
	initTestGitRepo(t, repoDir)

	// Stage staged.txt in user's real .git/index.
	if err := os.WriteFile(filepath.Join(repoDir, "staged.txt"), []byte("staged-content\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	if _, err := gitOutput(context.Background(), repoDir, "add", "staged.txt"); err != nil {
		t.Fatal(err)
	}

	// Create >25 MiB untracked file so checkpoint is partial.
	hugePath := filepath.Join(repoDir, "huge.bin")
	hugeFile, err := os.Create(hugePath)
	if err != nil {
		t.Fatal(err)
	}
	if err := hugeFile.Truncate(26 * 1024 * 1024); err != nil {
		_ = hugeFile.Close()
		t.Fatal(err)
	}
	_ = hugeFile.Close()

	sessionID := "sess-idx-partial"
	ckpt := CreateTurnCheckpoint(context.Background(), repoDir, sessionID, "turn-1")
	if ckpt.State != "partial" || ckpt.Ref == "" {
		t.Fatalf("expected partial checkpoint, got %+v", ckpt)
	}

	// Mutate tracked a.txt after checkpoint, then revert.
	if err := os.WriteFile(filepath.Join(repoDir, "a.txt"), []byte("v2\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	cfg := &config.NodeConfig{Projects: []config.ProjectConfig{{Name: "proj", Path: repoDir}}}
	if _, err := RevertToCheckpoint(context.Background(), cfg, repoDir, sessionID, ckpt.Ref, true); err != nil {
		t.Fatalf("RevertToCheckpoint: %v", err)
	}

	// Working tree a.txt must revert to v1.
	gotA, err := os.ReadFile(filepath.Join(repoDir, "a.txt"))
	if err != nil || string(gotA) != "v1\n" {
		t.Fatalf("expected a.txt reverted to v1, got %q err=%v", string(gotA), err)
	}
	// Real .git/index staged.txt must remain untouched (not wiped or replaced).
	stagedNames, err := gitOutput(context.Background(), repoDir, "diff", "--cached", "--name-only")
	if err != nil {
		t.Fatal(err)
	}
	if strings.TrimSpace(stagedNames) != "staged.txt" {
		t.Fatalf("expected real .git/index preserved with staged.txt, got %q", stagedNames)
	}
	// >25 MiB untracked file must not be deleted on revert of partial checkpoint.
	if info, err := os.Stat(hugePath); err != nil || info.Size() != 26*1024*1024 {
		t.Fatalf("expected huge.bin preserved after partial checkpoint revert, info=%v err=%v", info, err)
	}
}

func TestIsSensitivePathBlocksAgentAndCloudDirs(t *testing.T) {
	cases := []string{
		"/home/user/.config/agent-fleet/node.key",
		"/home/user/.gemini/antigravity/token",
		"/home/user/.kube/config",
		"/home/user/.docker/config.json",
		"/home/user/.config/gcloud/credentials.db",
		"/etc/passwd",
		`C:\Users\mango\AppData\Roaming\agent-fleet\node.key`,
	}
	for _, p := range cases {
		if !IsSensitivePath(p) {
			t.Errorf("expected IsSensitivePath(%q) = true", p)
		}
	}
	if IsSensitivePath("/home/user/projects/agent-fleet/README.md") {
		t.Error("expected normal project path not flagged as sensitive")
	}
}

func TestGitPushRejectsBranchMismatch(t *testing.T) {
	repoDir := t.TempDir()
	initTestGitRepo(t, repoDir)
	cfg := &config.NodeConfig{Projects: []config.ProjectConfig{{Name: "proj", Path: repoDir}}}

	currentBranch, err := gitOutput(context.Background(), repoDir, "symbolic-ref", "--short", "HEAD")
	if err != nil {
		t.Fatal(err)
	}
	currentBranch = strings.TrimSpace(currentBranch)

	_, err = GitPush(context.Background(), cfg, protocol.GitPushRequest{
		WorkDir:        repoDir,
		Remote:         "origin",
		Branch:         "other-branch",
		ExpectedBranch: currentBranch,
		ConfirmPush:    true,
	})
	if err == nil || !strings.Contains(err.Error(), "must match expected_branch") {
		t.Fatalf("expected branch mismatch error, got %v", err)
	}
}
