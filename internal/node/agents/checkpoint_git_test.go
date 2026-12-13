package agents

import (
	"context"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"testing"

	"github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

func initTestGitRepo(t *testing.T, dir string) {
	t.Helper()
	runGit := func(args ...string) {
		t.Helper()
		cmd := exec.Command("git", append([]string{"-C", dir}, args...)...)
		out, err := cmd.CombinedOutput()
		if err != nil {
			t.Fatalf("git %v failed: %v\n%s", args, err, string(out))
		}
	}
	runGit("init")
	runGit("config", "core.autocrlf", "false")
	runGit("config", "user.email", "test@example.com")
	runGit("config", "user.name", "Test User")
	if err := os.WriteFile(filepath.Join(dir, "a.txt"), []byte("v1\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	runGit("add", "a.txt")
	runGit("commit", "-m", "initial commit")
}

func TestCreateTurnCheckpointLeavesUserIndexAndHeadUntouched(t *testing.T) {
	nonGitDir := t.TempDir()
	noGitRes := CreateTurnCheckpoint(context.Background(), nonGitDir, "sess-nogit", "turn-1")
	if noGitRes.State != "no_git_repo" || noGitRes.Ref != "" {
		t.Fatalf("expected no_git_repo for non-git dir, got %+v", noGitRes)
	}

	repoDir := t.TempDir()
	initTestGitRepo(t, repoDir)

	headBefore, err := gitOutput(context.Background(), repoDir, "rev-parse", "HEAD")
	if err != nil {
		t.Fatal(err)
	}

	// Stage one file in user's .git/index, leave another modified unstaged, and add an untracked file.
	if err := os.WriteFile(filepath.Join(repoDir, "staged.txt"), []byte("staged\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	if _, err := gitOutput(context.Background(), repoDir, "add", "staged.txt"); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(repoDir, "a.txt"), []byte("v2-unstaged\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(repoDir, "u.txt"), []byte("untracked\n"), 0o644); err != nil {
		t.Fatal(err)
	}

	ckpt := CreateTurnCheckpoint(context.Background(), repoDir, "sess-ckpt-1234", "turn-1")
	if ckpt.State != "complete" || ckpt.Ref == "" || ckpt.Tree == "" {
		t.Fatalf("unexpected checkpoint result: %+v", ckpt)
	}

	// Verify HEAD was untouched.
	headAfter, err := gitOutput(context.Background(), repoDir, "rev-parse", "HEAD")
	if err != nil {
		t.Fatal(err)
	}
	if strings.TrimSpace(headAfter) != strings.TrimSpace(headBefore) {
		t.Fatalf("HEAD changed during checkpoint: before=%q after=%q", headBefore, headAfter)
	}

	// Verify user's .git/index still ONLY has staged.txt staged (not a.txt or u.txt).
	stagedNames, err := gitOutput(context.Background(), repoDir, "diff", "--cached", "--name-only")
	if err != nil {
		t.Fatal(err)
	}
	if strings.TrimSpace(stagedNames) != "staged.txt" {
		t.Fatalf("user .git/index was modified by checkpoint; staged=%q", stagedNames)
	}

	// Verify checkpoint tree contains staged.txt, a.txt, and u.txt.
	treeFiles, err := gitOutput(context.Background(), repoDir, "ls-tree", "-r", "--name-only", ckpt.Tree)
	if err != nil {
		t.Fatal(err)
	}
	for _, want := range []string{"a.txt", "staged.txt", "u.txt"} {
		if !strings.Contains(treeFiles, want) {
			t.Fatalf("checkpoint tree missing %q: %q", want, treeFiles)
		}
	}

	// Oversized untracked file (>25 MiB) is skipped without failing and yields partial state.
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

	partial := CreateTurnCheckpoint(context.Background(), repoDir, "sess-ckpt-1234", "turn-2")
	if partial.State != "partial" || partial.Ref == "" {
		t.Fatalf("expected partial checkpoint when >25MiB untracked file skipped, got %+v", partial)
	}
	partialTreeFiles, err := gitOutput(context.Background(), repoDir, "ls-tree", "-r", "--name-only", partial.Tree)
	if err != nil {
		t.Fatal(err)
	}
	if strings.Contains(partialTreeFiles, "huge.bin") {
		t.Fatalf("expected huge.bin excluded from partial checkpoint tree, got %q", partialTreeFiles)
	}
}

func TestCreateTurnCheckpointPrunesOlderThan50(t *testing.T) {
	repoDir := t.TempDir()
	initTestGitRepo(t, repoDir)

	sessionID := "sess-prune-checkpoints"
	var lastRef string
	for i := 1; i <= 53; i++ {
		if err := os.WriteFile(filepath.Join(repoDir, "a.txt"), []byte(fmt.Sprintf("v-%d\n", i)), 0o644); err != nil {
			t.Fatal(err)
		}
		res := CreateTurnCheckpoint(context.Background(), repoDir, sessionID, fmt.Sprintf("turn-%03d", i))
		if res.State != "complete" {
			t.Fatalf("turn %d checkpoint failed: %+v", i, res)
		}
		lastRef = res.Ref
	}

	prefix := fmt.Sprintf("refs/agf/checkpoints/%s/", shortSessionID(sessionID))
	out, err := gitOutput(context.Background(), repoDir, "for-each-ref", "--format=%(refname)", prefix)
	if err != nil {
		t.Fatal(err)
	}
	refs := splitNonEmptyLines(out)
	if len(refs) != maxTurnCheckpointsPerSession {
		t.Fatalf("expected %d retained checkpoints after pruning, got %d", maxTurnCheckpointsPerSession, len(refs))
	}
	if _, err := gitOutput(context.Background(), repoDir, "rev-parse", "--verify", lastRef); err != nil {
		t.Fatalf("latest checkpoint %q was pruned unexpectedly: %v", lastRef, err)
	}
}

func TestManagerRunTurnPopulatesCheckpointFields(t *testing.T) {
	repoDir := t.TempDir()
	initTestGitRepo(t, repoDir)

	t.Setenv("GO_WANT_HELPER_PROCESS", "1")
	t.Setenv("AGF_CLAUDE_BIN", os.Args[0])
	t.Setenv("AGF_TEST_MODE", "claude")

	mgr := NewManager(&config.NodeConfig{
		Projects: []config.ProjectConfig{{Name: "proj", Path: repoDir}},
	})
	defer mgr.Close()

	var captured *protocol.TurnDiffPayload
	_, err := mgr.RunTurn(context.Background(), RunOptions{
		SessionID: "sess-runturn-ckpt",
		Engine:    protocol.EngineClaudeCode,
		Project:   "proj",
		Prompt:    "hello",
	}, nil, func(td protocol.TurnDiffPayload) {
		cp := td
		captured = &cp
	})
	if err != nil {
		t.Fatalf("RunTurn failed: %v", err)
	}
	if captured == nil {
		t.Fatal("expected TurnDiffPayload callback")
	}
	if captured.CheckpointState != "complete" || captured.CheckpointRef == "" || captured.CheckpointTree == "" {
		t.Fatalf("expected populated checkpoint fields, got ref=%q tree=%q state=%q",
			captured.CheckpointRef, captured.CheckpointTree, captured.CheckpointState)
	}
}

func TestRevertToCheckpointWithMandatorySafetyBackupAndRestore(t *testing.T) {
	repoDir := t.TempDir()
	initTestGitRepo(t, repoDir)

	// State 1: a.txt = "v1", u.txt = "u1"
	if err := os.WriteFile(filepath.Join(repoDir, "u.txt"), []byte("u1\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	sessionID := "sess-revert-001"
	ckpt1 := CreateTurnCheckpoint(context.Background(), repoDir, sessionID, "turn-1")
	if ckpt1.State != "complete" {
		t.Fatalf("checkpoint 1 failed: %+v", ckpt1)
	}

	// State 2: mutate a.txt, mutate u.txt, create extra.txt in subdir
	if err := os.WriteFile(filepath.Join(repoDir, "a.txt"), []byte("v2\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(repoDir, "u.txt"), []byte("u2\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	if err := os.MkdirAll(filepath.Join(repoDir, "nested"), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(repoDir, "nested", "extra.txt"), []byte("extra\n"), 0o644); err != nil {
		t.Fatal(err)
	}

	cfg := &config.NodeConfig{
		Projects: []config.ProjectConfig{{Name: "proj", Path: repoDir}},
	}

	// Guards
	if _, err := RevertToCheckpoint(context.Background(), cfg, repoDir, sessionID, ckpt1.Ref, false); err == nil {
		t.Fatal("expected error when confirm=false")
	}
	if _, err := RevertToCheckpoint(context.Background(), cfg, repoDir, "other-session", ckpt1.Ref, true); err == nil {
		t.Fatal("expected error when target_ref belongs to different session")
	}
	if _, err := RevertToCheckpoint(context.Background(), cfg, repoDir, sessionID, "refs/heads/master", true); err == nil {
		t.Fatal("expected error for non-checkpoint ref")
	}
	if _, err := RevertToCheckpoint(context.Background(), cfg, repoDir, sessionID, ckpt1.Ref+"/../../heads/master", true); err == nil {
		t.Fatal("expected error for traversal ref")
	}

	// Revert to ckpt1
	revResp, err := RevertToCheckpoint(context.Background(), cfg, repoDir, sessionID, ckpt1.Ref, true)
	if err != nil {
		t.Fatalf("RevertToCheckpoint failed: %v", err)
	}
	if revResp.RevertedToRef != ckpt1.Ref || !strings.HasPrefix(revResp.SafetyBackupRef, "refs/agf/safety-backups/") || revResp.RestoredCount == 0 {
		t.Fatalf("unexpected revert response: %+v", revResp)
	}

	gotA, _ := os.ReadFile(filepath.Join(repoDir, "a.txt"))
	gotU, _ := os.ReadFile(filepath.Join(repoDir, "u.txt"))
	if string(gotA) != "v1\n" || string(gotU) != "u1\n" {
		t.Fatalf("expected restored v1/u1, got a=%q u=%q", string(gotA), string(gotU))
	}
	if _, statErr := os.Stat(filepath.Join(repoDir, "nested", "extra.txt")); !os.IsNotExist(statErr) {
		t.Fatalf("expected post-checkpoint untracked extra.txt removed, statErr=%v", statErr)
	}

	// Restore FROM the mandatory safety backup!
	restoreResp, err := RevertToCheckpoint(context.Background(), cfg, repoDir, sessionID, revResp.SafetyBackupRef, true)
	if err != nil {
		t.Fatalf("RevertToCheckpoint(safety backup) failed: %v", err)
	}
	if restoreResp.SafetyBackupRef == "" || restoreResp.SafetyBackupRef == revResp.SafetyBackupRef {
		t.Fatalf("expected distinct nested safety backup ref, got %+v", restoreResp)
	}
	gotA2, _ := os.ReadFile(filepath.Join(repoDir, "a.txt"))
	gotU2, _ := os.ReadFile(filepath.Join(repoDir, "u.txt"))
	gotExtra, err := os.ReadFile(filepath.Join(repoDir, "nested", "extra.txt"))
	if err != nil || string(gotA2) != "v2\n" || string(gotU2) != "u2\n" || string(gotExtra) != "extra\n" {
		t.Fatalf("expected backup restore v2/u2/extra, got a=%q u=%q extra=%q err=%v", string(gotA2), string(gotU2), string(gotExtra), err)
	}
}

func TestValidateContainedWorkDirAndTraversalRejection(t *testing.T) {
	projRoot := t.TempDir()
	outsideDir := t.TempDir()
	subDir := filepath.Join(projRoot, "subdir")
	if err := os.MkdirAll(subDir, 0o755); err != nil {
		t.Fatal(err)
	}
	sshDir := filepath.Join(projRoot, ".ssh")
	if err := os.MkdirAll(sshDir, 0o700); err != nil {
		t.Fatal(err)
	}

	wtRoot := t.TempDir()
	t.Setenv("AGF_WORKTREES_DIR", wtRoot)
	managedWT := filepath.Join(wtRoot, "proj-abc12345")
	if err := os.MkdirAll(managedWT, 0o755); err != nil {
		t.Fatal(err)
	}

	cfg := &config.NodeConfig{
		Projects: []config.ProjectConfig{{Name: "proj", Path: projRoot}},
	}

	// Valid project dir, subdir, and managed worktree.
	if abs, lbl, err := ValidateContainedWorkDir(cfg, projRoot); err != nil || abs == "" || lbl != "proj" {
		t.Fatalf("ValidateContainedWorkDir(projRoot) failed: abs=%q lbl=%q err=%v", abs, lbl, err)
	}
	if abs, lbl, err := ValidateContainedWorkDir(cfg, subDir); err != nil || abs == "" || lbl != "proj" {
		t.Fatalf("ValidateContainedWorkDir(subDir) failed: abs=%q lbl=%q err=%v", abs, lbl, err)
	}
	if abs, lbl, err := ValidateContainedWorkDir(cfg, managedWT); err != nil || abs == "" || lbl != "proj" {
		t.Fatalf("ValidateContainedWorkDir(managedWT) failed: abs=%q lbl=%q err=%v", abs, lbl, err)
	}

	// Empty, sensitive, and outside paths must fail WITHOUT echoing host paths.
	for _, bad := range []string{"", "   ", sshDir, outsideDir, filepath.Join(projRoot, "..", filepath.Base(outsideDir))} {
		_, _, err := ValidateContainedWorkDir(cfg, bad)
		if err == nil {
			t.Fatalf("expected error for bad workDir %q", bad)
		}
		if bad != "" && strings.TrimSpace(bad) != "" && strings.Contains(err.Error(), outsideDir) {
			t.Fatalf("error echoed raw path %q: %v", outsideDir, err)
		}
		if strings.Contains(err.Error(), projRoot) || strings.Contains(err.Error(), sshDir) {
			t.Fatalf("error echoed raw host path: %v", err)
		}
	}

	// Symlink escape test (when OS allows unprivileged symlink creation).
	if runtime.GOOS != "windows" {
		escapeLink := filepath.Join(projRoot, "escape-link")
		if err := os.Symlink(outsideDir, escapeLink); err == nil {
			if _, _, verr := ValidateContainedWorkDir(cfg, escapeLink); verr == nil {
				t.Fatal("expected symlink escape outside project root to be rejected")
			}
		}
	}

	// Empty project allowlist still rejects empty and sensitive paths, allows valid dir.
	emptyCfg := &config.NodeConfig{}
	if _, _, err := ValidateContainedWorkDir(emptyCfg, ""); err == nil {
		t.Fatal("expected empty work_dir rejected even without project allowlist")
	}
	if _, _, err := ValidateContainedWorkDir(emptyCfg, sshDir); err == nil {
		t.Fatal("expected sensitive .ssh path rejected even without project allowlist")
	}
	if abs, _, err := ValidateContainedWorkDir(emptyCfg, outsideDir); err != nil || abs == "" {
		t.Fatalf("expected valid dir allowed when no project allowlist is configured, got err=%v", err)
	}
}

func TestGitWorkbenchStatusCheckoutCommitPush(t *testing.T) {
	remoteDir := t.TempDir()
	if out, err := exec.Command("git", "init", "--bare", remoteDir).CombinedOutput(); err != nil {
		t.Fatalf("git init --bare: %v\n%s", err, string(out))
	}

	repoDir := t.TempDir()
	initTestGitRepo(t, repoDir)
	if _, err := gitOutput(context.Background(), repoDir, "remote", "add", "origin", remoteDir); err != nil {
		t.Fatal(err)
	}

	cfg := &config.NodeConfig{
		Projects: []config.ProjectConfig{{Name: "proj", Path: repoDir}},
	}

	// Non-git dir status returns IsGitRepo=false.
	nonGit := filepath.Join(repoDir, "plain-subdir")
	// Note: a subdir inside repoDir IS in the git work tree, so test with an unconfigured Config on a separate temp dir.
	outsideNonGit := t.TempDir()
	nonGitStatus, err := GitStatus(context.Background(), &config.NodeConfig{}, protocol.GitStatusRequest{WorkDir: outsideNonGit})
	if err != nil || nonGitStatus.IsGitRepo {
		t.Fatalf("expected IsGitRepo=false for non-git dir, got %+v err=%v (unused=%s)", nonGitStatus, err, nonGit)
	}

	// Create staged, unstaged, untracked changes + safety backup.
	if err := os.WriteFile(filepath.Join(repoDir, "staged.txt"), []byte("s\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	if _, err := gitOutput(context.Background(), repoDir, "add", "staged.txt"); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(repoDir, "a.txt"), []byte("v2\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(repoDir, "new.txt"), []byte("n\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	backupRef, err := CreateSafetyBackup(context.Background(), repoDir, "sess-wb-1")
	if err != nil {
		t.Fatal(err)
	}

	status, err := GitStatus(context.Background(), cfg, protocol.GitStatusRequest{
		SessionID: "sess-wb-1",
		WorkDir:   repoDir,
	})
	if err != nil {
		t.Fatalf("GitStatus failed: %v", err)
	}
	if !status.IsGitRepo || status.Branch == "" || status.HeadSHA == "" || status.Detached {
		t.Fatalf("unexpected GitStatus header: %+v", status)
	}
	if len(status.Staged) != 1 || status.Staged[0].Path != "staged.txt" {
		t.Fatalf("expected staged.txt, got %+v", status.Staged)
	}
	if len(status.Unstaged) != 1 || status.Unstaged[0].Path != "a.txt" {
		t.Fatalf("expected unstaged a.txt, got %+v", status.Unstaged)
	}
	if len(status.Untracked) != 1 || status.Untracked[0] != "new.txt" {
		t.Fatalf("expected untracked new.txt, got %+v", status.Untracked)
	}
	if len(status.RecentCommits) != 1 || status.RecentCommits[0].Subject != "initial commit" {
		t.Fatalf("unexpected RecentCommits: %+v", status.RecentCommits)
	}
	if len(status.SafetyBackups) != 1 || status.SafetyBackups[0].Ref != backupRef {
		t.Fatalf("expected SafetyBackups=[%s], got %+v", backupRef, status.SafetyBackups)
	}
	if len(status.RemoteNames) != 1 || status.RemoteNames[0] != "origin" {
		t.Fatalf("expected origin remote, got %+v", status.RemoteNames)
	}

	// GitCheckout guards + create/switch
	for _, badBranch := range []string{"", "-orphan", "--help", "feat..bad", "bad/.lock", "bad.lock", "a//b"} {
		if _, err := GitCheckout(context.Background(), cfg, protocol.GitCheckoutRequest{
			WorkDir: repoDir,
			Branch:  badBranch,
			Create:  true,
		}); err == nil {
			t.Fatalf("expected branch %q rejected", badBranch)
		}
	}
	chkResp, err := GitCheckout(context.Background(), cfg, protocol.GitCheckoutRequest{
		WorkDir: repoDir,
		Branch:  "feat/workbench",
		Create:  true,
	})
	if err != nil || chkResp.Branch != "feat/workbench" || chkResp.HeadSHA == "" {
		t.Fatalf("GitCheckout create failed: %+v err=%v", chkResp, err)
	}

	// GitCommit guards + commit explicit files
	if _, err := GitCommit(context.Background(), cfg, protocol.GitCommitRequest{
		WorkDir: repoDir,
		Message: "   ",
	}); err == nil {
		t.Fatal("expected empty commit message rejected")
	}
	if _, err := GitCommit(context.Background(), cfg, protocol.GitCommitRequest{
		WorkDir: repoDir,
		Message: "bad",
		Files:   []string{"../escape.txt"},
	}); err == nil {
		t.Fatal("expected traversal file rejected")
	}
	if _, err := GitCommit(context.Background(), cfg, protocol.GitCommitRequest{
		WorkDir: repoDir,
		Message: "bad",
		Files:   []string{".git/config"},
	}); err == nil {
		t.Fatal("expected .git file rejected")
	}

	commitResp, err := GitCommit(context.Background(), cfg, protocol.GitCommitRequest{
		WorkDir: repoDir,
		Message: "feat: commit workbench changes",
		Files:   []string{"a.txt", "new.txt"},
	})
	if err != nil || commitResp.CommitSHA == "" || commitResp.Branch != "feat/workbench" {
		t.Fatalf("GitCommit failed: %+v err=%v", commitResp, err)
	}

	// GitPush guards + push to bare remote
	if _, err := GitPush(context.Background(), cfg, protocol.GitPushRequest{
		WorkDir:        repoDir,
		Remote:         "origin",
		ExpectedBranch: "feat/workbench",
		ConfirmPush:    false,
	}); err == nil {
		t.Fatal("expected ConfirmPush=false rejected")
	}
	if _, err := GitPush(context.Background(), cfg, protocol.GitPushRequest{
		WorkDir:        repoDir,
		Remote:         "origin",
		ExpectedBranch: "wrong-branch",
		ConfirmPush:    true,
	}); err == nil {
		t.Fatal("expected mismatched ExpectedBranch rejected")
	}
	if _, err := GitPush(context.Background(), cfg, protocol.GitPushRequest{
		WorkDir:        repoDir,
		Remote:         "origin",
		Branch:         "+feat/workbench",
		ExpectedBranch: "feat/workbench",
		ConfirmPush:    true,
	}); err == nil {
		t.Fatal("expected forced refspec +branch rejected")
	}
	if _, err := GitPush(context.Background(), cfg, protocol.GitPushRequest{
		WorkDir:        repoDir,
		Remote:         "--exec=evil",
		ExpectedBranch: "feat/workbench",
		ConfirmPush:    true,
	}); err == nil {
		t.Fatal("expected flag injection in remote rejected")
	}

	pushResp, err := GitPush(context.Background(), cfg, protocol.GitPushRequest{
		WorkDir:        repoDir,
		Remote:         "origin",
		ExpectedBranch: "feat/workbench",
		ConfirmPush:    true,
	})
	if err != nil || pushResp.Remote != "origin" || pushResp.Branch != "feat/workbench" {
		t.Fatalf("GitPush failed: %+v err=%v", pushResp, err)
	}

	// Verify commit arrived in bare remote.
	remoteRef, err := gitOutput(context.Background(), remoteDir, "rev-parse", "--verify", "refs/heads/feat/workbench")
	if err != nil || strings.TrimSpace(remoteRef) != commitResp.CommitSHA {
		t.Fatalf("bare remote ref mismatch: got=%q want=%q err=%v", strings.TrimSpace(remoteRef), commitResp.CommitSHA, err)
	}
}

func TestCaptureTurnDiffWithStateCancelledContextAndUntrackedFiles(t *testing.T) {
	repoDir := t.TempDir()
	initTestGitRepo(t, repoDir)

	// (a) Cancelled context inside a valid git repo must report "unknown", never "complete" or "no_git_repo".
	cancelledCtx, cancel := context.WithCancel(context.Background())
	cancel()
	_, _, _, cancelledState := CaptureTurnDiffWithState(cancelledCtx, repoDir)
	if cancelledState != "unknown" {
		t.Fatalf("CaptureTurnDiffWithState with cancelled context = %q, want unknown", cancelledState)
	}

	// (b) Untracked-only files cleanly yield capture_state="complete" and accurate synthetic patch.
	if err := os.WriteFile(filepath.Join(repoDir, "untracked-only.txt"), []byte("line one\nline two\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	files, patch, summary, state := CaptureTurnDiffWithState(context.Background(), repoDir)
	if state != "complete" {
		t.Fatalf("CaptureTurnDiffWithState untracked-only state = %q, want complete", state)
	}
	if len(files) != 1 || files[0].Path != "untracked-only.txt" || files[0].Additions != 2 || files[0].Status != "added" {
		t.Fatalf("unexpected untracked files stat: %+v", files)
	}
	if !strings.Contains(patch, "+++ b/untracked-only.txt") || !strings.Contains(patch, "+line one\n+line two\n") {
		t.Fatalf("unexpected untracked patch:\n%s", patch)
	}
	if summary != "1 file changed (+2/-0)" {
		t.Fatalf("unexpected summary = %q", summary)
	}
}
