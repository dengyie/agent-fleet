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
	"strings"
	"time"

	"github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/node/procutil"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

const (
	maxCheckpointUntrackedBytes  = 25 * 1024 * 1024
	maxTurnCheckpointsPerSession = 50
	checkpointAddBatchSize       = 200
)

var agfCheckpointRefRE = regexp.MustCompile(`^refs/agf/(checkpoints|safety-backups)/[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$`)

// TurnCheckpointResult captures the immutable git checkpoint created for an agent turn.
type TurnCheckpointResult struct {
	Ref   string
	Tree  string
	State string
}

// CreateTurnCheckpoint creates an immutable git checkpoint ref for the current working tree
// using an isolated temporary GIT_INDEX_FILE so the user's .git/index and HEAD are never modified.
func CreateTurnCheckpoint(ctx context.Context, workDir, sessionID, turnID string) TurnCheckpointResult {
	if strings.TrimSpace(workDir) == "" {
		return TurnCheckpointResult{State: "no_git_repo"}
	}
	if ctx == nil {
		ctx = context.Background()
	}
	if _, err := gitOutputWithEnv(ctx, workDir, nil, "rev-parse", "--is-inside-work-tree"); err != nil {
		return TurnCheckpointResult{State: "no_git_repo"}
	}

	shortSess := shortSessionID(sessionID)
	safeTurn := sanitizeCheckpointRefSegment(turnID, "turn")
	if safeTurn == "" {
		safeTurn = time.Now().UTC().Format("20060102T150405Z")
	}
	ref := fmt.Sprintf("refs/agf/checkpoints/%s/%s", shortSess, safeTurn)
	msg := fmt.Sprintf("agf checkpoint %s %s", shortSess, safeTurn)

	tree, _, skippedLarge, err := snapshotWorkTreeToRef(ctx, workDir, ref, msg, false)
	if err != nil {
		return TurnCheckpointResult{Tree: tree, State: "failed"}
	}

	pruneSessionCheckpoints(ctx, workDir, shortSess, ref)

	state := "complete"
	if skippedLarge {
		state = "partial"
	}
	return TurnCheckpointResult{
		Ref:   ref,
		Tree:  tree,
		State: state,
	}
}

// CreateSafetyBackup snapshots the current working tree into an immutable safety-backup ref
// under refs/agf/safety-backups/<shortSess>/<utc-compact-ts> without modifying .git/index or HEAD.
func CreateSafetyBackup(ctx context.Context, workDir, sessionID string) (string, error) {
	if strings.TrimSpace(workDir) == "" {
		return "", errors.New("work_dir is required for safety backup")
	}
	if ctx == nil {
		ctx = context.Background()
	}
	if _, err := gitOutputWithEnv(ctx, workDir, nil, "rev-parse", "--is-inside-work-tree"); err != nil {
		return "", errors.New("work_dir is not a git repository")
	}

	shortSess := shortSessionID(sessionID)
	ts := time.Now().UTC().Format("20060102T150405Z")
	ref := fmt.Sprintf("refs/agf/safety-backups/%s/%s", shortSess, ts)
	if _, err := gitOutputWithEnv(ctx, workDir, nil, "show-ref", "--verify", "--quiet", ref); err == nil {
		// Disambiguate rapid consecutive backups within the same second.
		nano := time.Now().UTC().Nanosecond()
		for i := 0; i < 100; i++ {
			cand := fmt.Sprintf("refs/agf/safety-backups/%s/%s-%d", shortSess, ts, nano+i)
			if _, checkErr := gitOutputWithEnv(ctx, workDir, nil, "show-ref", "--verify", "--quiet", cand); checkErr != nil {
				ref = cand
				break
			}
		}
	}

	msg := fmt.Sprintf("agf safety backup %s %s", shortSess, ts)
	if _, _, _, err := snapshotWorkTreeToRef(ctx, workDir, ref, msg, true); err != nil {
		return "", fmt.Errorf("create safety backup: %w", err)
	}
	return ref, nil
}

// RevertToCheckpoint restores the working tree to targetRef^{tree} without touching HEAD,
// after creating a mandatory safety backup of the pre-revert working tree.
func RevertToCheckpoint(
	ctx context.Context,
	cfg *config.NodeConfig,
	workDir, sessionID, targetRef string,
	confirm bool,
) (protocol.GitRevertResponse, error) {
	if !confirm {
		return protocol.GitRevertResponse{}, errors.New("confirm_revert must be true")
	}
	absDir, _, err := ValidateContainedWorkDir(cfg, workDir)
	if err != nil {
		return protocol.GitRevertResponse{}, err
	}
	if strings.TrimSpace(sessionID) == "" {
		return protocol.GitRevertResponse{}, errors.New("session_id is required")
	}
	if !isValidCheckpointRefForSession(targetRef, sessionID) {
		return protocol.GitRevertResponse{}, errors.New("invalid target checkpoint ref")
	}
	if ctx == nil {
		ctx = context.Background()
	}
	if _, err := gitOutputWithEnv(ctx, absDir, nil, "rev-parse", "--is-inside-work-tree"); err != nil {
		return protocol.GitRevertResponse{}, errors.New("work_dir is not a git repository")
	}

	targetTreeOut, err := gitOutputWithEnv(ctx, absDir, nil, "rev-parse", "--verify", targetRef+"^{tree}")
	if err != nil {
		return protocol.GitRevertResponse{}, errors.New("target checkpoint ref not found")
	}
	targetTree := strings.TrimSpace(targetTreeOut)

	backupRef, err := CreateSafetyBackup(ctx, absDir, sessionID)
	if err != nil {
		return protocol.GitRevertResponse{}, err
	}

	targetFilesRaw, err := gitOutputWithEnv(ctx, absDir, nil, "ls-tree", "-r", "--name-only", "-z", targetTree)
	if err != nil {
		return protocol.GitRevertResponse{}, errors.New("failed to inspect target checkpoint tree")
	}
	targetFiles := parseNulSeparatedPaths(targetFilesRaw)
	targetSet := make(map[string]struct{}, len(targetFiles))
	for _, p := range targetFiles {
		targetSet[p] = struct{}{}
	}

	// Restore working tree using an isolated temporary GIT_INDEX_FILE so the user's
	// real staging area (.git/index) is never overwritten with checkpoint diffs.
	tmpFile, err := os.CreateTemp("", "agf-revert-idx-*")
	if err != nil {
		return protocol.GitRevertResponse{}, errors.New("failed to create temp index for revert")
	}
	tmpIdx := tmpFile.Name()
	_ = tmpFile.Close()
	defer func() {
		_ = os.Remove(tmpIdx)
	}()

	seededIdx := false
	if idxPathRaw, idxErr := gitOutputWithEnv(ctx, absDir, nil, "rev-parse", "--git-path", "index"); idxErr == nil {
		idxPath := strings.TrimSpace(idxPathRaw)
		if idxPath != "" {
			if !filepath.IsAbs(idxPath) {
				idxPath = filepath.Join(absDir, idxPath)
			}
			if rawIdx, rerr := os.ReadFile(idxPath); rerr == nil {
				if werr := os.WriteFile(tmpIdx, rawIdx, 0o600); werr == nil {
					seededIdx = true
				}
			}
		}
	}
	idxEnv := []string{"GIT_INDEX_FILE=" + tmpIdx}
	if !seededIdx {
		_ = os.Remove(tmpIdx)
		if headOut, headErr := gitOutputWithEnv(ctx, absDir, nil, "rev-parse", "--verify", "HEAD"); headErr == nil && strings.TrimSpace(headOut) != "" {
			if _, err := gitOutputWithEnv(ctx, absDir, idxEnv, "read-tree", strings.TrimSpace(headOut)); err != nil {
				return protocol.GitRevertResponse{}, errors.New("failed to seed revert index")
			}
		}
	}

	if _, err := gitOutputWithEnv(ctx, absDir, idxEnv, "read-tree", "--reset", "-u", targetTree); err != nil {
		return protocol.GitRevertResponse{}, errors.New("failed to restore working tree from checkpoint")
	}
	// Reset tmpIdx from targetTree without carrying over .git/index stat cache,
	// then force-checkout every file so same-second same-size edits are always restored.
	_ = os.Remove(tmpIdx)
	if _, err := gitOutputWithEnv(ctx, absDir, idxEnv, "read-tree", targetTree); err != nil {
		return protocol.GitRevertResponse{}, errors.New("failed to prepare working tree checkout from checkpoint")
	}
	if _, err := gitOutputWithEnv(ctx, absDir, idxEnv, "checkout-index", "--all", "--force"); err != nil {
		return protocol.GitRevertResponse{}, errors.New("failed to checkout working tree from checkpoint")
	}

	preserveLargeUntracked := strings.HasPrefix(targetRef, "refs/agf/checkpoints/")
	if !preserveLargeUntracked {
		if msgOut, msgErr := gitOutputWithEnv(ctx, absDir, nil, "log", "-1", "--format=%B", targetRef); msgErr == nil && strings.Contains(strings.ToLower(msgOut), "partial") {
			preserveLargeUntracked = true
		}
	}

	leftoverRaw, err := gitOutputWithEnv(ctx, absDir, nil, "ls-files", "--others", "--exclude-standard", "-z")
	removedCount := 0
	if err == nil {
		for _, relSlash := range parseNulSeparatedPaths(leftoverRaw) {
			if _, keep := targetSet[relSlash]; keep {
				continue
			}
			if preserveLargeUntracked {
				fullPath := filepath.Join(absDir, filepath.FromSlash(relSlash))
				if info, statErr := os.Stat(fullPath); statErr == nil && !info.IsDir() && info.Size() > maxCheckpointUntrackedBytes {
					continue
				}
			}
			if removeContainedRelativeFile(absDir, relSlash) {
				removedCount++
			}
		}
	}

	return protocol.GitRevertResponse{
		RevertedToRef:   targetRef,
		SafetyBackupRef: backupRef,
		RestoredCount:   len(targetFiles) + removedCount,
	}, nil
}

func snapshotWorkTreeToRef(
	ctx context.Context,
	workDir, ref, commitMessage string,
	includeAllUntracked bool,
) (treeSHA, commitSHA string, skippedLarge bool, err error) {
	headOut, headErr := gitOutputWithEnv(ctx, workDir, nil, "rev-parse", "--verify", "HEAD")
	headSHA := strings.TrimSpace(headOut)

	tmpFile, err := os.CreateTemp("", "agf-ckpt-idx-*")
	if err != nil {
		return "", "", false, fmt.Errorf("create temp index: %w", err)
	}
	tmpIdx := tmpFile.Name()
	_ = tmpFile.Close()
	defer func() {
		_ = os.Remove(tmpIdx)
	}()

	if headErr != nil {
		// Unborn HEAD: remove empty temp file so git creates a fresh index cleanly.
		_ = os.Remove(tmpIdx)
	}

	idxEnv := []string{"GIT_INDEX_FILE=" + tmpIdx}
	if headErr == nil && headSHA != "" {
		if _, err := gitOutputWithEnv(ctx, workDir, idxEnv, "read-tree", headSHA); err != nil {
			return "", "", false, fmt.Errorf("read-tree HEAD: %w", err)
		}
	}

	if includeAllUntracked {
		if _, err := gitOutputWithEnv(ctx, workDir, idxEnv, "add", "-A"); err != nil {
			return "", "", false, fmt.Errorf("stage working tree: %w", err)
		}
	} else {
		smallUntracked, hasLarge, lsErr := partitionUntrackedBySize(ctx, workDir, maxCheckpointUntrackedBytes)
		if lsErr != nil || hasLarge {
			skippedLarge = hasLarge
			if _, err := gitOutputWithEnv(ctx, workDir, idxEnv, "add", "-u"); err != nil {
				return "", "", skippedLarge, fmt.Errorf("stage tracked changes: %w", err)
			}
			for i := 0; i < len(smallUntracked); i += checkpointAddBatchSize {
				end := i + checkpointAddBatchSize
				if end > len(smallUntracked) {
					end = len(smallUntracked)
				}
				args := append([]string{"add", "--"}, smallUntracked[i:end]...)
				if _, err := gitOutputWithEnv(ctx, workDir, idxEnv, args...); err != nil {
					return "", "", skippedLarge, fmt.Errorf("stage untracked changes: %w", err)
				}
			}
		} else {
			if _, err := gitOutputWithEnv(ctx, workDir, idxEnv, "add", "-A"); err != nil {
				return "", "", false, fmt.Errorf("stage working tree: %w", err)
			}
		}
	}

	treeOut, err := gitOutputWithEnv(ctx, workDir, idxEnv, "write-tree")
	if err != nil {
		return "", "", skippedLarge, fmt.Errorf("write-tree: %w", err)
	}
	treeSHA = strings.TrimSpace(treeOut)

	commitArgs := []string{"commit-tree", treeSHA}
	if headErr == nil && headSHA != "" {
		commitArgs = append(commitArgs, "-p", headSHA)
	}
	commitArgs = append(commitArgs, "-m", commitMessage)

	commitEnv := append([]string{}, idxEnv...)
	commitEnv = append(commitEnv,
		"GIT_AUTHOR_NAME=Agent Fleet",
		"GIT_AUTHOR_EMAIL=checkpoint@agent-fleet.local",
		"GIT_COMMITTER_NAME=Agent Fleet",
		"GIT_COMMITTER_EMAIL=checkpoint@agent-fleet.local",
	)
	commitOut, err := gitOutputWithEnv(ctx, workDir, commitEnv, commitArgs...)
	if err != nil {
		return treeSHA, "", skippedLarge, fmt.Errorf("commit-tree: %w", err)
	}
	commitSHA = strings.TrimSpace(commitOut)

	if _, err := gitOutputWithEnv(ctx, workDir, nil, "update-ref", ref, commitSHA); err != nil {
		return treeSHA, commitSHA, skippedLarge, fmt.Errorf("update-ref: %w", err)
	}
	return treeSHA, commitSHA, skippedLarge, nil
}

func partitionUntrackedBySize(ctx context.Context, workDir string, maxBytes int64) (small []string, hasLarge bool, err error) {
	raw, err := gitOutputWithEnv(ctx, workDir, nil, "ls-files", "--others", "--exclude-standard", "-z")
	if err != nil {
		return nil, false, err
	}
	for _, relSlash := range parseNulSeparatedPaths(raw) {
		fullPath := filepath.Join(workDir, filepath.FromSlash(relSlash))
		info, statErr := os.Stat(fullPath)
		if statErr != nil || info.IsDir() {
			continue
		}
		if info.Size() > maxBytes {
			hasLarge = true
			continue
		}
		small = append(small, relSlash)
	}
	return small, hasLarge, nil
}

func pruneSessionCheckpoints(ctx context.Context, workDir, shortSess, keepRef string) {
	prefix := fmt.Sprintf("refs/agf/checkpoints/%s/", shortSess)
	out, err := gitOutputWithEnv(ctx, workDir, nil, "for-each-ref", "--sort=creatordate", "--format=%(refname)", prefix)
	if err != nil {
		return
	}
	var refs []string
	for _, line := range strings.Split(strings.ReplaceAll(out, "\r\n", "\n"), "\n") {
		r := strings.TrimSpace(line)
		if r != "" {
			refs = append(refs, r)
		}
	}
	if len(refs) <= maxTurnCheckpointsPerSession {
		return
	}
	toDelete := len(refs) - maxTurnCheckpointsPerSession
	deleted := 0
	for _, r := range refs {
		if deleted >= toDelete {
			break
		}
		if r == keepRef {
			continue
		}
		_, _ = gitOutputWithEnv(ctx, workDir, nil, "update-ref", "-d", r)
		deleted++
	}
}

func isValidCheckpointRefForSession(ref, sessionID string) bool {
	if !agfCheckpointRefRE.MatchString(ref) {
		return false
	}
	if strings.Contains(ref, "..") || strings.HasSuffix(ref, ".lock") {
		return false
	}
	parts := strings.Split(ref, "/")
	if len(parts) != 5 {
		return false
	}
	if parts[3] != shortSessionID(sessionID) {
		return false
	}
	return !strings.HasPrefix(parts[4], "-") && !strings.HasPrefix(parts[4], ".")
}

func sanitizeCheckpointRefSegment(s, fallbackPrefix string) string {
	var b strings.Builder
	for _, r := range strings.TrimSpace(s) {
		if (r >= 'A' && r <= 'Z') || (r >= 'a' && r <= 'z') || (r >= '0' && r <= '9') || r == '.' || r == '_' || r == '-' {
			b.WriteRune(r)
		} else if b.Len() > 0 {
			b.WriteByte('-')
		}
	}
	out := b.String()
	for strings.Contains(out, "..") {
		out = strings.ReplaceAll(out, "..", ".")
	}
	out = strings.Trim(out, ".-")
	out = strings.TrimSuffix(out, ".lock")
	out = strings.Trim(out, ".-")
	if len(out) > 64 {
		out = strings.Trim(out[:64], ".-")
	}
	if out == "" {
		return fallbackPrefix + "-" + shortSessionID(s)
	}
	return out
}

func parseNulSeparatedPaths(raw string) []string {
	if raw == "" {
		return nil
	}
	parts := strings.Split(raw, "\x00")
	out := make([]string, 0, len(parts))
	for _, p := range parts {
		if p == "" {
			continue
		}
		out = append(out, filepath.ToSlash(p))
	}
	return out
}

func removeContainedRelativeFile(workDir, relSlash string) bool {
	if relSlash == "" || strings.HasPrefix(relSlash, "/") || strings.HasPrefix(relSlash, `\`) {
		return false
	}
	for _, seg := range strings.Split(relSlash, "/") {
		if seg == "" || seg == "." || seg == ".." || strings.EqualFold(seg, ".git") {
			return false
		}
	}
	target := filepath.Join(workDir, filepath.FromSlash(relSlash))
	if !isSubpathOrEqual(workDir, target) || filepath.Clean(target) == filepath.Clean(workDir) {
		return false
	}
	if err := os.Remove(target); err != nil {
		return false
	}
	// Prune empty parent directories up to workDir.
	dir := filepath.Dir(target)
	cleanRoot := filepath.Clean(workDir)
	for filepath.Clean(dir) != cleanRoot && isSubpathOrEqual(cleanRoot, dir) {
		if err := os.Remove(dir); err != nil {
			break
		}
		dir = filepath.Dir(dir)
	}
	return true
}

func gitOutputWithEnv(ctx context.Context, dir string, extraEnv []string, args ...string) (string, error) {
	if ctx == nil {
		ctx = context.Background()
	}
	cmd := exec.CommandContext(ctx, "git", append([]string{"-C", dir}, args...)...)
	procutil.HideConsoleWindow(cmd)
	overrides := make(map[string]struct{}, len(extraEnv)+1)
	overrides["GIT_TERMINAL_PROMPT"] = struct{}{}
	for _, kv := range extraEnv {
		if idx := strings.IndexByte(kv, '='); idx > 0 {
			overrides[strings.ToUpper(kv[:idx])] = struct{}{}
		}
	}
	baseEnv := os.Environ()
	filtered := make([]string, 0, len(baseEnv)+len(extraEnv)+1)
	for _, kv := range baseEnv {
		if idx := strings.IndexByte(kv, '='); idx > 0 {
			if _, skip := overrides[strings.ToUpper(kv[:idx])]; skip {
				continue
			}
		}
		filtered = append(filtered, kv)
	}
	filtered = append(filtered, "GIT_TERMINAL_PROMPT=0")
	filtered = append(filtered, extraEnv...)
	cmd.Env = filtered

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

type limitedWriter struct {
	buf       bytes.Buffer
	limit     int
	truncated bool
}

func (w *limitedWriter) Write(p []byte) (int, error) {
	origLen := len(p)
	remaining := w.limit - w.buf.Len()
	if remaining <= 0 {
		w.truncated = true
		return origLen, nil
	}
	if len(p) > remaining {
		p = p[:remaining]
		w.truncated = true
	}
	_, _ = w.buf.Write(p)
	return origLen, nil
}

func gitOutputCapped(ctx context.Context, dir string, maxBytes int, args ...string) (string, bool, error) {
	if maxBytes <= 0 {
		out, err := gitOutput(ctx, dir, args...)
		return out, false, err
	}
	if ctx == nil {
		ctx = context.Background()
	}
	cmd := exec.CommandContext(ctx, "git", append([]string{"-C", dir}, args...)...)
	procutil.HideConsoleWindow(cmd)
	baseEnv := os.Environ()
	filtered := make([]string, 0, len(baseEnv)+1)
	for _, kv := range baseEnv {
		if idx := strings.IndexByte(kv, '='); idx > 0 && strings.EqualFold(kv[:idx], "GIT_TERMINAL_PROMPT") {
			continue
		}
		filtered = append(filtered, kv)
	}
	filtered = append(filtered, "GIT_TERMINAL_PROMPT=0")
	cmd.Env = filtered

	stdout := &limitedWriter{limit: maxBytes}
	var stderr bytes.Buffer
	cmd.Stdout = stdout
	cmd.Stderr = &stderr
	if err := cmd.Run(); err != nil {
		msg := strings.TrimSpace(stderr.String())
		if msg != "" {
			return "", stdout.truncated, fmt.Errorf("%w: %s", err, msg)
		}
		return "", stdout.truncated, err
	}
	return stdout.buf.String(), stdout.truncated, nil
}
