package agents

import (
	"context"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

func initWave4GitRepo(t *testing.T, dir string) {
	t.Helper()
	ctx := context.Background()
	if _, err := gitOutput(ctx, dir, "init"); err != nil {
		t.Fatalf("git init: %v", err)
	}
	_, _ = gitOutput(ctx, dir, "config", "user.name", "Wave4 Test")
	_, _ = gitOutput(ctx, dir, "config", "user.email", "wave4@example.test")
	readme := filepath.Join(dir, "README.md")
	if err := os.WriteFile(readme, []byte("hello wave4\n"), 0o644); err != nil {
		t.Fatalf("write README: %v", err)
	}
	if _, err := gitOutput(ctx, dir, "add", "README.md"); err != nil {
		t.Fatalf("git add: %v", err)
	}
	if _, err := gitOutput(ctx, dir, "commit", "-m", "init"); err != nil {
		t.Fatalf("git commit: %v", err)
	}
}

func TestRemoveWorktreeCleanDirtyAndForce(t *testing.T) {
	ctx := context.Background()
	repoDir := t.TempDir()
	wtRoot := t.TempDir()
	t.Setenv("AGF_WORKTREES_DIR", wtRoot)
	initWave4GitRepo(t, repoDir)

	cfg := &config.NodeConfig{
		Projects: []config.ProjectConfig{
			{Name: "demo", Path: repoDir},
		},
	}

	// 1. Create worktree, dirty it with an untracked file -> non-force must refuse.
	sessID := "session-w4-clean-01"
	wtDir, err := EnsureWorktree(ctx, repoDir, sessID)
	if err != nil {
		t.Fatalf("EnsureWorktree: %v", err)
	}
	dirtyFile := filepath.Join(wtDir, "uncommitted.txt")
	if err := os.WriteFile(dirtyFile, []byte("keep me"), 0o644); err != nil {
		t.Fatalf("write dirty file: %v", err)
	}

	res, err := RemoveWorktree(ctx, cfg, protocol.WorktreeCleanupRequest{
		SessionID: sessID,
		Project:   "demo",
		WorkDir:   wtDir,
		Force:     false,
	})
	if err != nil {
		t.Fatalf("RemoveWorktree(dirty, force=false) returned err: %v", err)
	}
	if !res.Dirty || res.Removed {
		t.Fatalf("expected Dirty=true Removed=false, got %+v", res)
	}
	if _, err := os.Stat(dirtyFile); err != nil {
		t.Fatalf("expected dirty file to remain intact, stat err=%v", err)
	}

	// 2. Remove dirty file -> clean non-force removal removes worktree & branch.
	if err := os.Remove(dirtyFile); err != nil {
		t.Fatalf("remove dirty file: %v", err)
	}
	res, err = RemoveWorktree(ctx, cfg, protocol.WorktreeCleanupRequest{
		SessionID: sessID,
		Project:   "demo",
		WorkDir:   wtDir,
		Force:     false,
	})
	if err != nil {
		t.Fatalf("RemoveWorktree(clean): %v", err)
	}
	if !res.Removed || !res.BranchDeleted {
		t.Fatalf("expected Removed=true BranchDeleted=true, got %+v", res)
	}
	if _, err := os.Stat(wtDir); !os.IsNotExist(err) {
		t.Fatalf("expected worktree dir removed, stat err=%v", err)
	}

	// 3. Idempotent second call returns AlreadyGone=true.
	res, err = RemoveWorktree(ctx, cfg, protocol.WorktreeCleanupRequest{
		SessionID: sessID,
		Project:   "demo",
		WorkDir:   wtDir,
		Force:     false,
	})
	if err != nil || !res.AlreadyGone || res.Removed {
		t.Fatalf("expected AlreadyGone=true Removed=false, got %+v (err=%v)", res, err)
	}

	// 4. Dirty worktree with Force=true removes cleanly.
	sessID2 := "session-w4-force-02"
	wtDir2, err := EnsureWorktree(ctx, repoDir, sessID2)
	if err != nil {
		t.Fatalf("EnsureWorktree 2: %v", err)
	}
	if err := os.WriteFile(filepath.Join(wtDir2, "temp.txt"), []byte("discard me"), 0o644); err != nil {
		t.Fatalf("write dirty file 2: %v", err)
	}
	res, err = RemoveWorktree(ctx, cfg, protocol.WorktreeCleanupRequest{
		SessionID: sessID2,
		Project:   "demo",
		WorkDir:   wtDir2,
		Force:     true,
	})
	if err != nil || !res.Removed {
		t.Fatalf("expected forced removal to succeed, got %+v (err=%v)", res, err)
	}
	if _, err := os.Stat(wtDir2); !os.IsNotExist(err) {
		t.Fatalf("expected forced worktree dir removed, stat err=%v", err)
	}

	// 5. Worktree path belonging to a different session ID must be rejected.
	otherSessDir := filepath.Join(wtRoot, "demo-other123456")
	if err := os.MkdirAll(otherSessDir, 0o755); err != nil {
		t.Fatalf("mkdir otherSessDir: %v", err)
	}
	if _, err := RemoveWorktree(ctx, cfg, protocol.WorktreeCleanupRequest{
		SessionID: "session-w4-different",
		Project:   "demo",
		WorkDir:   otherSessDir,
		Force:     true,
	}); err == nil || !strings.Contains(strings.ToLower(err.Error()), "session") {
		t.Fatalf("expected mismatch session rejection, got err=%v", err)
	}
	if _, err := os.Stat(otherSessDir); err != nil {
		t.Fatalf("expected mismatched dir to remain untouched, stat err=%v", err)
	}
}
