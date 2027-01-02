package agents

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"sync"
	"unicode"

	"github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

// ErrWorktreeDirty indicates a managed session worktree has uncommitted changes.
var ErrWorktreeDirty = errors.New("worktree has uncommitted changes")

type worktreeLockEntry struct {
	mu   sync.Mutex
	refs int
}

var (
	worktreeOpMu  sync.Mutex
	worktreeLocks = make(map[string]*worktreeLockEntry)
)

func lockWorktreeKeys(keys ...string) func() {
	unique := make([]string, 0, len(keys))
	seen := make(map[string]struct{}, len(keys))
	for _, k := range keys {
		clean := strings.TrimSpace(k)
		if clean == "" {
			continue
		}
		norm := strings.ToLower(canonicalPathForCheck(clean))
		if _, ok := seen[norm]; ok {
			continue
		}
		seen[norm] = struct{}{}
		unique = append(unique, norm)
	}
	sort.Strings(unique)
	acquired := make([]*worktreeLockEntry, 0, len(unique))
	worktreeOpMu.Lock()
	for _, norm := range unique {
		entry, ok := worktreeLocks[norm]
		if !ok {
			entry = &worktreeLockEntry{}
			worktreeLocks[norm] = entry
		}
		entry.refs++
		acquired = append(acquired, entry)
	}
	worktreeOpMu.Unlock()
	for _, entry := range acquired {
		entry.mu.Lock()
	}
	return func() {
		for i := len(acquired) - 1; i >= 0; i-- {
			acquired[i].mu.Unlock()
		}
		worktreeOpMu.Lock()
		for _, norm := range unique {
			if entry, ok := worktreeLocks[norm]; ok {
				entry.refs--
				if entry.refs <= 0 {
					delete(worktreeLocks, norm)
				}
			}
		}
		worktreeOpMu.Unlock()
	}
}

func canonicalPathForCheck(p string) string {
	cleaned := filepath.Clean(p)
	if abs, err := filepath.Abs(cleaned); err == nil {
		cleaned = abs
	}
	if resolved, err := filepath.EvalSymlinks(cleaned); err == nil {
		return filepath.Clean(resolved)
	}
	// Walk upward to resolve symlinks on the longest existing ancestor (e.g. macOS /var -> /private/var).
	cur := cleaned
	var tail []string
	for {
		parent := filepath.Dir(cur)
		if parent == cur {
			return cleaned
		}
		tail = append([]string{filepath.Base(cur)}, tail...)
		cur = parent
		if resolved, err := filepath.EvalSymlinks(cur); err == nil {
			parts := append([]string{filepath.Clean(resolved)}, tail...)
			return filepath.Clean(filepath.Join(parts...))
		}
	}
}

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
	unlock := lockWorktreeKeys(repoTop, wtDir)
	defer unlock()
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
	return gitOutputWithEnv(ctx, dir, nil, args...)
}

// RemoveWorktree safely removes an isolated session git worktree located under WorktreesRoot.
// When Force is false and uncommitted changes exist, it returns Dirty=true without deleting files.
func RemoveWorktree(ctx context.Context, cfg *config.NodeConfig, req protocol.WorktreeCleanupRequest) (protocol.WorktreeCleanupResponse, error) {
	sessionID := strings.TrimSpace(req.SessionID)
	if sessionID == "" {
		return protocol.WorktreeCleanupResponse{}, errors.New("session_id is required")
	}
	if ctx == nil {
		ctx = context.Background()
	}

	shortID := shortSessionID(sessionID)
	absRoot := canonicalPathForCheck(WorktreesRoot())

	var wtDir, repoTop string
	findProjectDir := func(project string) string {
		cleanProj := strings.TrimSpace(project)
		if cfg == nil || cleanProj == "" {
			return ""
		}
		for _, p := range cfg.GetProjects() {
			name := strings.TrimSpace(p.Name)
			path := strings.TrimSpace(p.Path)
			if path == "" {
				continue
			}
			if name == cleanProj || filepath.Base(path) == cleanProj {
				return path
			}
		}
		return ""
	}

	rawWorkDir := strings.TrimSpace(req.WorkDir)
	if rawWorkDir != "" {
		absWorkDir := canonicalPathForCheck(rawWorkDir)
		if isSubpathOrEqual(absRoot, absWorkDir) && absWorkDir != absRoot {
			if !strings.HasSuffix(filepath.Base(absWorkDir), "-"+shortID) {
				return protocol.WorktreeCleanupResponse{}, errors.New("worktree path does not belong to session")
			}
			wtDir = absWorkDir
			if info, statErr := os.Stat(wtDir); statErr == nil && info.IsDir() {
				if commonOut, cErr := gitOutput(ctx, wtDir, "rev-parse", "--git-common-dir"); cErr == nil {
					common := strings.TrimSpace(commonOut)
					if common != "" {
						if !filepath.IsAbs(common) {
							common = filepath.Join(wtDir, common)
						}
						if absCommon, aErr := filepath.Abs(filepath.Clean(common)); aErr == nil && strings.EqualFold(filepath.Base(absCommon), ".git") {
							repoTop = filepath.Dir(absCommon)
						}
					}
				}
			}
			if repoTop == "" {
				if projPath := findProjectDir(req.Project); projPath != "" {
					if topOut, topErr := gitOutput(ctx, projPath, "rev-parse", "--show-toplevel"); topErr == nil {
						repoTop = filepath.Clean(strings.TrimSpace(topOut))
					}
				}
			}
		} else {
			repoDir, _, valErr := ValidateContainedWorkDir(cfg, rawWorkDir)
			if valErr != nil {
				return protocol.WorktreeCleanupResponse{}, valErr
			}
			topOut, topErr := gitOutput(ctx, repoDir, "rev-parse", "--show-toplevel")
			if topErr != nil {
				return protocol.WorktreeCleanupResponse{}, fmt.Errorf("resolve repository root: %w", topErr)
			}
			repoTop = filepath.Clean(strings.TrimSpace(topOut))
			project := sanitizeSlug(filepath.Base(repoTop))
			if project == "" {
				project = "project"
			}
			wtDir = filepath.Join(absRoot, project+"-"+shortID)
		}
	} else {
		projPath := findProjectDir(req.Project)
		if projPath == "" {
			return protocol.WorktreeCleanupResponse{}, errors.New("cannot resolve repository for session worktree")
		}
		topOut, topErr := gitOutput(ctx, projPath, "rev-parse", "--show-toplevel")
		if topErr != nil {
			return protocol.WorktreeCleanupResponse{}, fmt.Errorf("resolve repository root: %w", topErr)
		}
		repoTop = filepath.Clean(strings.TrimSpace(topOut))
		project := sanitizeSlug(filepath.Base(repoTop))
		if project == "" {
			project = "project"
		}
		wtDir = filepath.Join(absRoot, project+"-"+shortID)
	}

	absWt := canonicalPathForCheck(wtDir)
	if !isSubpathOrEqual(absRoot, absWt) || absWt == absRoot {
		return protocol.WorktreeCleanupResponse{}, errors.New("refusing to remove path outside worktrees root")
	}
	if !strings.HasSuffix(filepath.Base(absWt), "-"+shortID) {
		return protocol.WorktreeCleanupResponse{}, errors.New("worktree path does not match session id")
	}
	if repoTop != "" && strings.EqualFold(absWt, canonicalPathForCheck(repoTop)) {
		return protocol.WorktreeCleanupResponse{}, errors.New("refusing to remove repository root")
	}
	unlock := lockWorktreeKeys(repoTop, absWt)
	defer unlock()

	if _, statErr := os.Stat(absWt); os.IsNotExist(statErr) {
		if repoTop != "" {
			_, _ = gitOutput(ctx, repoTop, "worktree", "prune")
		}
		return protocol.WorktreeCleanupResponse{
			Removed:     false,
			AlreadyGone: true,
			Message:     "worktree already removed",
		}, nil
	} else if statErr != nil {
		return protocol.WorktreeCleanupResponse{}, fmt.Errorf("stat worktree: %w", statErr)
	}

	if !req.Force {
		statusOut, statusErr := gitOutput(ctx, absWt, "status", "--porcelain")
		if statusErr != nil {
			return protocol.WorktreeCleanupResponse{}, fmt.Errorf("check worktree cleanliness: %w", statusErr)
		}
		if strings.TrimSpace(statusOut) != "" {
			return protocol.WorktreeCleanupResponse{
				Removed: false,
				Dirty:   true,
				Message: "worktree has uncommitted changes; pass force=true to discard",
			}, nil
		}
		if repoTop == "" {
			return protocol.WorktreeCleanupResponse{}, errors.New("cannot safely remove worktree without git repository metadata; pass force=true to remove directory")
		}
	}

	var rmErr error
	if repoTop != "" {
		rmArgs := []string{"worktree", "remove"}
		if req.Force {
			rmArgs = append(rmArgs, "--force")
		}
		rmArgs = append(rmArgs, absWt)
		_, rmErr = gitOutput(ctx, repoTop, rmArgs...)
	}

	if _, stillErr := os.Stat(absWt); stillErr == nil {
		if req.Force {
			if isSubpathOrEqual(absRoot, absWt) && absWt != absRoot && strings.HasSuffix(filepath.Base(absWt), "-"+shortID) {
				if osErr := os.RemoveAll(absWt); osErr != nil {
					return protocol.WorktreeCleanupResponse{}, fmt.Errorf("remove worktree dir: %w", osErr)
				}
			}
		} else if rmErr != nil {
			return protocol.WorktreeCleanupResponse{}, fmt.Errorf("remove worktree: %w", rmErr)
		}
	}

	branchDeleted := false
	if repoTop != "" {
		branch := "agf/" + shortID
		if _, refErr := gitOutput(ctx, repoTop, "show-ref", "--verify", "--quiet", "refs/heads/"+branch); refErr == nil {
			flag := "-d"
			if req.Force {
				flag = "-D"
			}
			if _, bErr := gitOutput(ctx, repoTop, "branch", flag, branch); bErr == nil {
				branchDeleted = true
			}
		}
		_, _ = gitOutput(ctx, repoTop, "worktree", "prune")
	}

	return protocol.WorktreeCleanupResponse{
		Removed:       true,
		BranchDeleted: branchDeleted,
		Message:       "worktree removed",
	}, nil
}
