package agents

import (
	"context"
	"os"
	"os/exec"
	"path/filepath"
	"testing"

	"github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestRemoveWorktreeFailsClosedWhenGitStatusFails(t *testing.T) {
	tmp := t.TempDir()
	worktreesRoot := filepath.Join(tmp, "worktrees")
	t.Setenv("AGF_WORKTREES_DIR", worktreesRoot)

	repoDir := filepath.Join(tmp, "repo")
	if err := os.MkdirAll(repoDir, 0o755); err != nil {
		t.Fatal(err)
	}
	runGit := func(args ...string) {
		cmd := exec.Command("git", args...)
		cmd.Dir = repoDir
		if out, err := cmd.CombinedOutput(); err != nil {
			t.Fatalf("git %v failed: %v\n%s", args, err, out)
		}
	}
	runGit("init")
	runGit("config", "user.email", "test@example.com")
	runGit("config", "user.name", "Test User")
	if err := os.WriteFile(filepath.Join(repoDir, "README.md"), []byte("hi\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	runGit("add", "README.md")
	runGit("commit", "-m", "init")

	sessionID := "wt-failclosed-1"
	wtDir, err := EnsureWorktree(context.Background(), repoDir, sessionID)
	if err != nil {
		t.Fatalf("EnsureWorktree: %v", err)
	}
	// Place a precious file and break the .git pointer so `git status` fails.
	precious := filepath.Join(wtDir, "uncommitted.txt")
	if err := os.WriteFile(precious, []byte("keep-me\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(wtDir, ".git"), []byte("gitdir: /does/not/exist/anywhere\n"), 0o644); err != nil {
		t.Fatal(err)
	}

	cfg := &config.NodeConfig{}
	_, err = RemoveWorktree(context.Background(), cfg, protocol.WorktreeCleanupRequest{
		SessionID: sessionID,
		WorkDir:   wtDir,
		Force:     false,
	})
	if err == nil {
		t.Fatal("expected RemoveWorktree(Force=false) to fail closed when git status fails")
	}
	if _, statErr := os.Stat(precious); statErr != nil {
		t.Fatalf("expected uncommitted file to remain intact, stat err=%v", statErr)
	}

	res, err := RemoveWorktree(context.Background(), cfg, protocol.WorktreeCleanupRequest{
		SessionID: sessionID,
		WorkDir:   wtDir,
		Force:     true,
	})
	if err != nil || !res.Removed {
		t.Fatalf("expected RemoveWorktree(Force=true) to succeed, res=%+v err=%v", res, err)
	}
	if _, statErr := os.Stat(wtDir); !os.IsNotExist(statErr) {
		t.Fatalf("expected worktree dir removed on force=true, stat err=%v", statErr)
	}
}

func TestCanonicalPathForCheckHandlesMissingTail(t *testing.T) {
	base := t.TempDir()
	missing := filepath.Join(base, "sub", "leaf")
	got := canonicalPathForCheck(missing)
	if got == "" {
		t.Fatal("expected non-empty canonical path")
	}
	if filepath.Base(got) != "leaf" {
		t.Fatalf("expected trailing component preserved, got %q", got)
	}
}
