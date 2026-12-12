package agents

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"unicode"

	"github.com/dengyie/agent-fleet/internal/node/procutil"
)

// WorktreesRoot returns the managed root directory for isolated session git worktrees.
func WorktreesRoot() string {
	if v := strings.TrimSpace(os.Getenv("AGF_WORKTREES_DIR")); v != "" {
		return filepath.Clean(v)
	}
	home, err := os.UserHomeDir()
	if err != nil || strings.TrimSpace(home) == "" {
		return filepath.Join(os.TempDir(), "agent-fleet-worktrees")
	}
	return filepath.Join(home, ".local", "share", "agent-fleet", "worktrees")
}

// EnsureWorktree creates or reuses an isolated git worktree for sessionID outside repoDir.
func EnsureWorktree(ctx context.Context, repoDir, sessionID string) (string, error) {
	if strings.TrimSpace(repoDir) == "" {
		return "", errors.New("repoDir is required for worktree")
	}
	if strings.TrimSpace(sessionID) == "" {
		return "", errors.New("sessionID is required for worktree")
	}

	absRepo, err := filepath.Abs(filepath.Clean(repoDir))
	if err != nil {
		return "", fmt.Errorf("resolve repoDir %q: %w", repoDir, err)
	}
	topOut, err := gitOutput(ctx, absRepo, "rev-parse", "--show-toplevel")
	if err != nil {
		return "", fmt.Errorf("repo %q is not a git repository: %w", absRepo, err)
	}
	repoTop := filepath.Clean(strings.TrimSpace(topOut))

	project := sanitizeSlug(filepath.Base(repoTop))
	if project == "" {
		project = "project"
	}
	shortID := shortSessionID(sessionID)

	root := WorktreesRoot()
	if err := os.MkdirAll(root, 0o755); err != nil {
		return "", fmt.Errorf("create worktrees root %q: %w", root, err)
	}

	wtDir := filepath.Join(root, project+"-"+shortID)
	if info, statErr := os.Stat(wtDir); statErr == nil && info.IsDir() {
		if _, checkErr := gitOutput(ctx, wtDir, "rev-parse", "--is-inside-work-tree"); checkErr == nil {
			return wtDir, nil
		}
		return "", fmt.Errorf("worktree path %q exists but is not a valid git worktree", wtDir)
	}

	_, _ = gitOutput(ctx, repoTop, "worktree", "prune")

	branch := "agf/" + shortID
	if _, err := gitOutput(ctx, repoTop, "show-ref", "--verify", "--quiet", "refs/heads/"+branch); err == nil {
		if _, addErr := gitOutput(ctx, repoTop, "worktree", "add", wtDir, branch); addErr != nil {
			return "", fmt.Errorf("attach worktree %q to branch %s: %w", wtDir, branch, addErr)
		}
		return wtDir, nil
	}

	if _, addErr := gitOutput(ctx, repoTop, "worktree", "add", "-b", branch, wtDir, "HEAD"); addErr != nil {
		if _, detachErr := gitOutput(ctx, repoTop, "worktree", "add", "--detach", wtDir, "HEAD"); detachErr != nil {
			return "", fmt.Errorf("create worktree %q: %w", wtDir, addErr)
		}
	}
	return wtDir, nil
}

func sanitizeSlug(s string) string {
	var b strings.Builder
	prevDash := false
	for _, r := range strings.TrimSpace(s) {
		switch {
		case unicode.IsLetter(r) || unicode.IsDigit(r) || r == '_' || r == '.':
			b.WriteRune(r)
			prevDash = false
		case !prevDash && b.Len() > 0:
			b.WriteByte('-')
			prevDash = true
		}
	}
	out := strings.Trim(b.String(), "-.")
	if len(out) > 32 {
		out = out[:32]
	}
	return out
}

func shortSessionID(sessionID string) string {
	cleaned := sanitizeSlug(sessionID)
	if len(cleaned) >= 8 {
		if len(cleaned) > 12 {
			return cleaned[:12]
		}
		return cleaned
	}
	sum := sha256.Sum256([]byte(sessionID))
	return hex.EncodeToString(sum[:])[:12]
}

func gitOutput(ctx context.Context, dir string, args ...string) (string, error) {
	cmd := exec.CommandContext(ctx, "git", append([]string{"-C", dir}, args...)...)
	procutil.HideConsoleWindow(cmd)
	var stdout, stderr bytes.Buffer
	cmd.Stdout = &stdout
	cmd.Stderr = &stderr
	if err := cmd.Run(); err != nil {
		msg := strings.TrimSpace(stderr.String())
		if msg != "" {
			return "", fmt.Errorf("%w: %s", err, msg)
		}
		return "", err
	}
	return stdout.String(), nil
}
