package agents

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"unicode/utf8"

	"github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/node/procutil"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

const (
	maxGitCommitMessageRunes = 2000
	maxGitRecentCommits      = 15
	maxGitPushOutputBytes    = 8192
)

var (
	gitBranchNameRE  = regexp.MustCompile(`^[A-Za-z0-9._/-]{1,100}$`)
	gitRemoteNameRE  = regexp.MustCompile(`^[A-Za-z0-9._-]{1,64}$`)
	gitURLUserinfoRE = regexp.MustCompile(`(?i)\b((?:https?|ssh|git)://)[^/\s@]+@`)
)

// ValidateContainedWorkDir resolves rawWorkDir, rejects sensitive paths and symlink escapes,
// and enforces project allowlist / managed worktree containment when projects are configured.
// It never echoes raw host paths in returned error strings.
func ValidateContainedWorkDir(cfg *config.NodeConfig, rawWorkDir string) (string, string, error) {
	raw := strings.TrimSpace(rawWorkDir)
	if raw == "" {
		return "", "", errors.New("work_dir is required")
	}

	projects := cfg.GetProjects()
	hasAllowlist := len(projects) > 0
	if !hasAllowlist {
		raw = config.ExpandTilde(raw)
	}

	absDir, err := filepath.Abs(filepath.Clean(raw))
	if err != nil {
		return "", "", errors.New("invalid work_dir")
	}
	if IsSensitivePath(absDir) {
		return "", "", errors.New("access to sensitive path is denied")
	}

	info, statErr := os.Stat(absDir)
	if statErr != nil || !info.IsDir() {
		return "", "", errors.New("work_dir is not an existing directory")
	}

	evalDir, evalErr := filepath.EvalSymlinks(absDir)
	if evalErr != nil {
		return "", "", errors.New("unable to resolve work_dir")
	}
	canonicalDir, err := filepath.Abs(filepath.Clean(evalDir))
	if err != nil {
		return "", "", errors.New("invalid work_dir")
	}
	if IsSensitivePath(canonicalDir) {
		return "", "", errors.New("access to sensitive path is denied")
	}

	if !hasAllowlist {
		return canonicalDir, filepath.Base(canonicalDir), nil
	}

	for _, p := range projects {
		projDir, perr := cfg.ResolveProject(p.Name)
		if perr != nil {
			continue
		}
		if _, werr := ResolveWorkspaceWithinRoot(projDir, canonicalDir); werr == nil {
			return canonicalDir, strings.TrimSpace(p.Name), nil
		}
		if isManagedWorktreeForProject(canonicalDir, p.Name, projDir) {
			return canonicalDir, strings.TrimSpace(p.Name), nil
		}
	}

	return "", "", fmt.Errorf("%w: work_dir outside allowlisted project roots", config.ErrProjectNotAllowed)
}

// GitStatus inspects the repository state, changes, recent commits, branches, remotes,
// and safety-backup refs for a validated workspace directory.
func GitStatus(ctx context.Context, cfg *config.NodeConfig, req protocol.GitStatusRequest) (protocol.GitStatusResponse, error) {
	absDir, _, err := ValidateContainedWorkDir(cfg, req.WorkDir)
	if err != nil {
		return protocol.GitStatusResponse{}, err
	}
	if ctx == nil {
		ctx = context.Background()
	}

	if _, err := gitOutputWithEnv(ctx, absDir, nil, "rev-parse", "--is-inside-work-tree"); err != nil {
		return protocol.GitStatusResponse{IsGitRepo: false}, nil
	}

	resp := protocol.GitStatusResponse{
		IsGitRepo: true,
	}

	if headOut, err := gitOutputWithEnv(ctx, absDir, nil, "rev-parse", "--verify", "HEAD"); err == nil {
		resp.HeadSHA = strings.TrimSpace(headOut)
	}

	if branchOut, err := gitOutputWithEnv(ctx, absDir, nil, "symbolic-ref", "--short", "HEAD"); err == nil {
		resp.Branch = strings.TrimSpace(branchOut)
	} else if resp.HeadSHA != "" {
		resp.Detached = true
	}

	if !resp.Detached && resp.HeadSHA != "" {
		if abOut, err := gitOutputWithEnv(ctx, absDir, nil, "rev-list", "--left-right", "--count", "@{upstream}...HEAD"); err == nil {
			fields := strings.Fields(strings.TrimSpace(abOut))
			if len(fields) == 2 {
				resp.Behind, _ = strconv.Atoi(fields[0])
				resp.Ahead, _ = strconv.Atoi(fields[1])
			}
		}
	}

	if porcelainOut, err := gitOutputWithEnv(ctx, absDir, nil, "status", "--porcelain=v1", "-z"); err == nil {
		resp.Staged, resp.Unstaged, resp.Untracked = parseGitPorcelainZ(porcelainOut)
	}

	if resp.HeadSHA != "" {
		if logOut, err := gitOutputWithEnv(ctx, absDir, nil, "log", fmt.Sprintf("-n%d", maxGitRecentCommits), "--format=%H%x1f%h%x1f%s%x1f%an%x1f%aI%x1e"); err == nil {
			resp.RecentCommits = parseGitLogRecords(logOut, absDir)
		}
	}

	backupPrefix := "refs/agf/safety-backups/"
	if strings.TrimSpace(req.SessionID) != "" {
		backupPrefix = fmt.Sprintf("refs/agf/safety-backups/%s/", shortSessionID(req.SessionID))
	}
	if backupOut, err := gitOutputWithEnv(ctx, absDir, nil, "for-each-ref", "--sort=-creatordate", "--format=%(refname)\t%(objectname:short)\t%(creatordate:iso-strict)", backupPrefix); err == nil {
		resp.SafetyBackups = parseGitBackupRefs(backupOut)
	}

	if branchesOut, err := gitOutputWithEnv(ctx, absDir, nil, "for-each-ref", "--format=%(refname:short)", "refs/heads/"); err == nil {
		resp.Branches = splitNonEmptyLines(branchesOut)
	}

	if remotesOut, err := gitOutputWithEnv(ctx, absDir, nil, "remote"); err == nil {
		resp.RemoteNames = splitNonEmptyLines(remotesOut)
	}

	return resp, nil
}

// GitCheckout switches to (or creates) a strictly validated local branch in a contained workspace.
func GitCheckout(ctx context.Context, cfg *config.NodeConfig, req protocol.GitCheckoutRequest) (protocol.GitCheckoutResponse, error) {
	absDir, _, err := ValidateContainedWorkDir(cfg, req.WorkDir)
	if err != nil {
		return protocol.GitCheckoutResponse{}, err
	}
	branch, err := validateGitBranchName(req.Branch)
	if err != nil {
		return protocol.GitCheckoutResponse{}, err
	}
	if ctx == nil {
		ctx = context.Background()
	}
	if _, err := gitOutputWithEnv(ctx, absDir, nil, "rev-parse", "--is-inside-work-tree"); err != nil {
		return protocol.GitCheckoutResponse{}, errors.New("work_dir is not a git repository")
	}

	args := []string{"switch"}
	if req.Create {
		args = append(args, "-c")
	}
	args = append(args, branch)

	if _, err := gitOutputWithEnv(ctx, absDir, nil, args...); err != nil {
		return protocol.GitCheckoutResponse{}, fmt.Errorf("git checkout failed: %s", redactGitOutput(err.Error(), absDir))
	}

	headSHA := ""
	if headOut, err := gitOutputWithEnv(ctx, absDir, nil, "rev-parse", "--verify", "HEAD"); err == nil {
		headSHA = strings.TrimSpace(headOut)
	}
	activeBranch := branch
	if bOut, err := gitOutputWithEnv(ctx, absDir, nil, "symbolic-ref", "--short", "HEAD"); err == nil && strings.TrimSpace(bOut) != "" {
		activeBranch = strings.TrimSpace(bOut)
	}

	return protocol.GitCheckoutResponse{
		Branch:  activeBranch,
		HeadSHA: headSHA,
	}, nil
}

// GitCommit stages validated relative files (or all working tree changes when Files is empty)
// and creates a commit in a contained workspace.
func GitCommit(ctx context.Context, cfg *config.NodeConfig, req protocol.GitCommitRequest) (protocol.GitCommitResponse, error) {
	absDir, _, err := ValidateContainedWorkDir(cfg, req.WorkDir)
	if err != nil {
		return protocol.GitCommitResponse{}, err
	}
	msg, err := validateGitCommitMessage(req.Message)
	if err != nil {
		return protocol.GitCommitResponse{}, err
	}
	validatedFiles, err := validateGitCommitFiles(req.Files)
	if err != nil {
		return protocol.GitCommitResponse{}, err
	}
	if ctx == nil {
		ctx = context.Background()
	}
	if _, err := gitOutputWithEnv(ctx, absDir, nil, "rev-parse", "--is-inside-work-tree"); err != nil {
		return protocol.GitCommitResponse{}, errors.New("work_dir is not a git repository")
	}

	if len(validatedFiles) > 0 {
		for i := 0; i < len(validatedFiles); i += checkpointAddBatchSize {
			end := i + checkpointAddBatchSize
			if end > len(validatedFiles) {
				end = len(validatedFiles)
			}
			args := append([]string{"add", "--"}, validatedFiles[i:end]...)
			if _, err := gitOutputWithEnv(ctx, absDir, nil, args...); err != nil {
				return protocol.GitCommitResponse{}, fmt.Errorf("git add failed: %s", redactGitOutput(err.Error(), absDir))
			}
		}
	} else {
		if _, err := gitOutputWithEnv(ctx, absDir, nil, "add", "-A"); err != nil {
			return protocol.GitCommitResponse{}, fmt.Errorf("git add failed: %s", redactGitOutput(err.Error(), absDir))
		}
	}

	if _, err := gitOutputWithEnv(ctx, absDir, nil, "commit", "-m", msg); err != nil {
		return protocol.GitCommitResponse{}, fmt.Errorf("git commit failed: %s", redactGitOutput(err.Error(), absDir))
	}

	commitSHA := ""
	if shaOut, err := gitOutputWithEnv(ctx, absDir, nil, "rev-parse", "--verify", "HEAD"); err == nil {
		commitSHA = strings.TrimSpace(shaOut)
	}
	shortSHA := ""
	if shortOut, err := gitOutputWithEnv(ctx, absDir, nil, "rev-parse", "--short", "HEAD"); err == nil {
		shortSHA = strings.TrimSpace(shortOut)
	}
	branch := ""
	if bOut, err := gitOutputWithEnv(ctx, absDir, nil, "symbolic-ref", "--short", "HEAD"); err == nil {
		branch = strings.TrimSpace(bOut)
	}

	return protocol.GitCommitResponse{
		CommitSHA: commitSHA,
		ShortSHA:  shortSHA,
		Branch:    branch,
		Message:   msg,
	}, nil
}

// GitPush pushes the checked-out branch to a remote without force flags, enforcing explicit
// confirmation and ExpectedBranch verification.
func GitPush(ctx context.Context, cfg *config.NodeConfig, req protocol.GitPushRequest) (protocol.GitPushResponse, error) {
	if !req.ConfirmPush {
		return protocol.GitPushResponse{}, errors.New("confirm_push must be true")
	}
	absDir, _, err := ValidateContainedWorkDir(cfg, req.WorkDir)
	if err != nil {
		return protocol.GitPushResponse{}, err
	}
	expectedBranch := strings.TrimSpace(req.ExpectedBranch)
	if expectedBranch == "" {
		return protocol.GitPushResponse{}, errors.New("expected_branch is required")
	}
	if ctx == nil {
		ctx = context.Background()
	}
	if _, err := gitOutputWithEnv(ctx, absDir, nil, "rev-parse", "--is-inside-work-tree"); err != nil {
		return protocol.GitPushResponse{}, errors.New("work_dir is not a git repository")
	}

	currentOut, err := gitOutputWithEnv(ctx, absDir, nil, "symbolic-ref", "--short", "HEAD")
	if err != nil {
		return protocol.GitPushResponse{}, errors.New("cannot push from detached HEAD")
	}
	currentBranch := strings.TrimSpace(currentOut)
	if currentBranch != expectedBranch {
		return protocol.GitPushResponse{}, fmt.Errorf("expected_branch %q does not match current branch %q", expectedBranch, currentBranch)
	}

	remote := strings.TrimSpace(req.Remote)
	if remote == "" {
		remote = "origin"
	}
	remote, err = validateGitRemoteName(remote)
	if err != nil {
		return protocol.GitPushResponse{}, err
	}

	targetBranch := strings.TrimSpace(req.Branch)
	if targetBranch == "" {
		targetBranch = currentBranch
	} else if targetBranch != expectedBranch {
		return protocol.GitPushResponse{}, fmt.Errorf("branch %q must match expected_branch %q", targetBranch, expectedBranch)
	}
	targetBranch, err = validateGitBranchName(targetBranch)
	if err != nil {
		return protocol.GitPushResponse{}, err
	}

	combinedOut, pushErr := gitCombinedOutput(ctx, absDir, "push", remote, targetBranch)
	redacted := redactGitOutput(combinedOut, absDir)
	if pushErr != nil {
		if redacted == "" {
			redacted = redactGitOutput(pushErr.Error(), absDir)
		}
		return protocol.GitPushResponse{}, fmt.Errorf("git push failed: %s", redacted)
	}

	return protocol.GitPushResponse{
		Remote: remote,
		Branch: targetBranch,
		Output: redacted,
	}, nil
}

func validateGitBranchName(raw string) (string, error) {
	b := strings.TrimSpace(raw)
	if !gitBranchNameRE.MatchString(b) {
		return "", errors.New("invalid branch name")
	}
	if strings.HasPrefix(b, "-") ||
		strings.HasPrefix(b, "/") ||
		strings.HasSuffix(b, "/") ||
		strings.HasSuffix(b, ".") ||
		strings.HasSuffix(b, ".lock") ||
		strings.Contains(b, "..") ||
		strings.Contains(b, "//") ||
		hasControlChar(b) {
		return "", errors.New("invalid branch name")
	}
	return b, nil
}

func validateGitRemoteName(raw string) (string, error) {
	r := strings.TrimSpace(raw)
	if !gitRemoteNameRE.MatchString(r) {
		return "", errors.New("invalid remote name")
	}
	if strings.HasPrefix(r, "-") || strings.Contains(r, "..") || hasControlChar(r) {
		return "", errors.New("invalid remote name")
	}
	return r, nil
}

func validateGitCommitMessage(raw string) (string, error) {
	if strings.ContainsRune(raw, 0) {
		return "", errors.New("invalid commit message")
	}
	trimmed := strings.TrimSpace(raw)
	if trimmed == "" {
		return "", errors.New("commit message is required")
	}
	if utf8.RuneCountInString(trimmed) > maxGitCommitMessageRunes {
		return "", fmt.Errorf("commit message exceeds %d characters", maxGitCommitMessageRunes)
	}
	return trimmed, nil
}

func validateGitCommitFiles(files []string) ([]string, error) {
	if len(files) == 0 {
		return nil, nil
	}
	out := make([]string, 0, len(files))
	for _, raw := range files {
		if raw == "" || strings.TrimSpace(raw) == "" || hasControlChar(raw) {
			return nil, errors.New("invalid file path in commit request")
		}
		if strings.HasPrefix(raw, "/") || strings.HasPrefix(raw, `\`) || filepath.IsAbs(raw) {
			return nil, errors.New("commit file paths must be relative")
		}
		if len(raw) >= 2 && ((raw[0] >= 'A' && raw[0] <= 'Z') || (raw[0] >= 'a' && raw[0] <= 'z')) && raw[1] == ':' {
			return nil, errors.New("commit file paths must be relative")
		}
		slash := strings.ReplaceAll(raw, `\`, "/")
		for _, seg := range strings.Split(slash, "/") {
			if seg == "" || seg == "." || seg == ".." || strings.EqualFold(seg, ".git") {
				return nil, errors.New("invalid file path segment in commit request")
			}
		}
		cleaned := filepath.ToSlash(filepath.Clean(filepath.FromSlash(slash)))
		if cleaned == "." || cleaned == ".." || strings.HasPrefix(cleaned, "../") {
			return nil, errors.New("invalid file path in commit request")
		}
		out = append(out, cleaned)
	}
	return out, nil
}

func hasControlChar(s string) bool {
	for _, r := range s {
		if r < 0x20 || r == 0x7f {
			return true
		}
	}
	return false
}

func parseGitPorcelainZ(raw string) (staged []protocol.GitFileChange, unstaged []protocol.GitFileChange, untracked []string) {
	if raw == "" {
		return nil, nil, nil
	}
	tokens := strings.Split(raw, "\x00")
	for i := 0; i < len(tokens); i++ {
		entry := tokens[i]
		if len(entry) < 4 || entry[2] != ' ' {
			continue
		}
		x := entry[0]
		y := entry[1]
		path := filepath.ToSlash(entry[3:])
		// Rename/copy porcelain v1 -z entries emit an extra NUL-separated source path token.
		if x == 'R' || x == 'C' || y == 'R' || y == 'C' {
			if i+1 < len(tokens) {
				i++
			}
		}
		if x == '?' && y == '?' {
			untracked = append(untracked, path)
			continue
		}
		if x != ' ' && x != '?' {
			staged = append(staged, protocol.GitFileChange{
				Path:   path,
				Status: mapGitPorcelainStatus(x),
			})
		}
		if y != ' ' && y != '?' {
			unstaged = append(unstaged, protocol.GitFileChange{
				Path:   path,
				Status: mapGitPorcelainStatus(y),
			})
		}
	}
	return staged, unstaged, untracked
}

func mapGitPorcelainStatus(code byte) string {
	switch code {
	case 'M':
		return "modified"
	case 'A':
		return "added"
	case 'D':
		return "deleted"
	case 'R':
		return "renamed"
	case 'C':
		return "copied"
	case 'U':
		return "unmerged"
	default:
		return "modified"
	}
}

func parseGitLogRecords(raw, absDir string) []protocol.GitCommitInfo {
	records := strings.Split(raw, "\x1e")
	out := make([]protocol.GitCommitInfo, 0, len(records))
	for _, rec := range records {
		rec = strings.TrimSpace(rec)
		if rec == "" {
			continue
		}
		parts := strings.SplitN(rec, "\x1f", 5)
		if len(parts) < 3 {
			continue
		}
		info := protocol.GitCommitInfo{
			SHA:      strings.TrimSpace(parts[0]),
			ShortSHA: strings.TrimSpace(parts[1]),
			Subject:  redactGitOutput(strings.TrimSpace(parts[2]), absDir),
		}
		if len(parts) > 3 {
			info.Author = protocol.RedactText(strings.TrimSpace(parts[3]))
		}
		if len(parts) > 4 {
			info.CommittedAt = strings.TrimSpace(parts[4])
		}
		out = append(out, info)
	}
	return out
}

func parseGitBackupRefs(raw string) []protocol.GitBackupRef {
	lines := splitNonEmptyLines(raw)
	out := make([]protocol.GitBackupRef, 0, len(lines))
	for _, line := range lines {
		parts := strings.SplitN(line, "\t", 3)
		if len(parts) < 2 {
			continue
		}
		ref := protocol.GitBackupRef{
			Ref:         strings.TrimSpace(parts[0]),
			ShortCommit: strings.TrimSpace(parts[1]),
		}
		if len(parts) > 2 {
			ref.CreatedAt = strings.TrimSpace(parts[2])
		}
		out = append(out, ref)
	}
	return out
}

func splitNonEmptyLines(raw string) []string {
	var out []string
	for _, line := range strings.Split(strings.ReplaceAll(raw, "\r\n", "\n"), "\n") {
		trimmed := strings.TrimSpace(line)
		if trimmed != "" {
			out = append(out, trimmed)
		}
	}
	return out
}

func gitCombinedOutput(ctx context.Context, dir string, args ...string) (string, error) {
	if ctx == nil {
		ctx = context.Background()
	}
	cmd := exec.CommandContext(ctx, "git", append([]string{"-C", dir}, args...)...)
	procutil.HideConsoleWindow(cmd)
	cmd.Env = append(os.Environ(), "GIT_TERMINAL_PROMPT=0")
	var buf bytes.Buffer
	cmd.Stdout = &buf
	cmd.Stderr = &buf
	err := cmd.Run()
	return buf.String(), err
}

func redactGitOutput(raw, absDir string) string {
	out := strings.TrimSpace(raw)
	if out == "" {
		return ""
	}
	out = gitURLUserinfoRE.ReplaceAllString(out, "${1}[REDACTED]@")
	if absDir != "" {
		out = strings.ReplaceAll(out, absDir, ".")
		slashDir := filepath.ToSlash(absDir)
		if slashDir != absDir {
			out = strings.ReplaceAll(out, slashDir, ".")
		}
	}
	out = protocol.RedactText(out)
	if len(out) > maxGitPushOutputBytes {
		cut := maxGitPushOutputBytes
		for cut > 0 && !utf8.RuneStart(out[cut]) {
			cut--
		}
		out = strings.TrimSpace(out[:cut])
	}
	return out
}
