package agents

import (
	"bytes"
	"context"
	"fmt"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"unicode/utf8"

	"github.com/dengyie/agent-fleet/internal/protocol"
)

const (
	// MaxDiffPatchBytes caps captured git unified diff patches at 256 KiB.
	MaxDiffPatchBytes      = 256 * 1024
	maxUntrackedPatchBytes = 64 * 1024
)

// CaptureTurnDiff inspects tracked and untracked git changes in workDir, capping patch size at 256 KiB and redacting secrets.
func CaptureTurnDiff(ctx context.Context, workDir string) ([]protocol.DiffFileStat, string, string) {
	files, patch, summary, _ := CaptureTurnDiffWithState(ctx, workDir)
	return files, patch, summary
}

// CaptureTurnDiffWithState inspects tracked and untracked git changes in workDir and reports capture_state
// ("complete", "truncated", "no_git_repo", or "unknown").
func CaptureTurnDiffWithState(ctx context.Context, workDir string) ([]protocol.DiffFileStat, string, string, string) {
	if strings.TrimSpace(workDir) == "" {
		return nil, "", "", "unknown"
	}
	if _, err := gitOutput(ctx, workDir, "rev-parse", "--is-inside-work-tree"); err != nil {
		if ctx != nil && ctx.Err() != nil {
			return nil, "", "", "unknown"
		}
		return nil, "", "", "no_git_repo"
	}

	hasHead := false
	if _, err := gitOutput(ctx, workDir, "rev-parse", "--verify", "HEAD"); err == nil {
		hasHead = true
	} else if ctx != nil && ctx.Err() != nil {
		return nil, "", "", "unknown"
	}

	diffTarget := "--cached"
	if hasHead {
		diffTarget = "HEAD"
	}

	numstatOut, err := gitOutput(ctx, workDir, "diff", "--numstat", diffTarget)
	if err != nil {
		return nil, "", "", "unknown"
	}

	var nameStatusOut, patchOut string
	truncated := false
	if strings.TrimSpace(numstatOut) != "" {
		nameStatusOut, err = gitOutput(ctx, workDir, "diff", "--name-status", diffTarget)
		if err != nil {
			return nil, "", "", "unknown"
		}
		patchOut, truncated, err = gitOutputCapped(ctx, workDir, MaxDiffPatchBytes+8192, "diff", diffTarget)
		if err != nil {
			return nil, "", "", "unknown"
		}
	}

	statusByPath := parseNameStatus(nameStatusOut)
	files := parseNumstat(numstatOut, statusByPath)

	var patchBuf strings.Builder
	if patchOut != "" {
		patchBuf.WriteString(patchOut)
	}

	untrackedOut, err := gitOutput(ctx, workDir, "ls-files", "--others", "--exclude-standard")
	if err != nil {
		return files, capUTF8(protocol.RedactText(patchBuf.String()), MaxDiffPatchBytes), formatDiffSummary(files), "unknown"
	}
	for _, rawLine := range strings.Split(strings.ReplaceAll(untrackedOut, "\r\n", "\n"), "\n") {
		relPath := strings.TrimSpace(rawLine)
		if relPath == "" {
			continue
		}
		additions, syntheticPatch, untrackedTruncated := inspectUntrackedFileWithTrunc(workDir, relPath)
		if untrackedTruncated {
			truncated = true
		}
		files = append(files, protocol.DiffFileStat{
			Path:      filepath.ToSlash(relPath),
			Additions: additions,
			Deletions: 0,
			Status:    "added",
		})
		if syntheticPatch != "" {
			if patchBuf.Len() < MaxDiffPatchBytes+8192 {
				if patchBuf.Len() > 0 && !strings.HasSuffix(patchBuf.String(), "\n") {
					patchBuf.WriteByte('\n')
				}
				patchBuf.WriteString(syntheticPatch)
			} else {
				truncated = true
			}
		}
	}

	// Cap before redacting so multi-megabyte diffs never burn regex CPU, then redact once.
	rawCombined := patchBuf.String()
	if len(rawCombined) > MaxDiffPatchBytes {
		truncated = true
	}
	redactedPatch := protocol.RedactText(capUTF8(rawCombined, MaxDiffPatchBytes+8192))
	if len(redactedPatch) > MaxDiffPatchBytes {
		truncated = true
	}
	patch := capUTF8(redactedPatch, MaxDiffPatchBytes)
	summary := formatDiffSummary(files)
	captureState := "complete"
	if truncated {
		captureState = "truncated"
	}
	return files, patch, summary, captureState
}

func parseNameStatus(raw string) map[string]string {
	out := make(map[string]string)
	for _, line := range strings.Split(strings.ReplaceAll(raw, "\r\n", "\n"), "\n") {
		line = strings.TrimSpace(line)
		if line == "" {
			continue
		}
		fields := strings.Split(line, "\t")
		if len(fields) < 2 {
			continue
		}
		code := fields[0]
		path := fields[len(fields)-1]
		switch {
		case strings.HasPrefix(code, "A"):
			out[path] = "added"
		case strings.HasPrefix(code, "D"):
			out[path] = "deleted"
		case strings.HasPrefix(code, "R"):
			out[path] = "renamed"
		default:
			out[path] = "modified"
		}
	}
	return out
}

func parseNumstat(raw string, statusByPath map[string]string) []protocol.DiffFileStat {
	var files []protocol.DiffFileStat
	for _, line := range strings.Split(strings.ReplaceAll(raw, "\r\n", "\n"), "\n") {
		line = strings.TrimRight(line, "\r")
		if strings.TrimSpace(line) == "" {
			continue
		}
		parts := strings.SplitN(line, "\t", 3)
		if len(parts) < 3 {
			continue
		}
		adds, _ := strconv.Atoi(parts[0])
		dels, _ := strconv.Atoi(parts[1])
		path := parts[2]
		status := statusByPath[path]
		if status == "" {
			status = "modified"
		}
		files = append(files, protocol.DiffFileStat{
			Path:      filepath.ToSlash(path),
			Additions: adds,
			Deletions: dels,
			Status:    status,
		})
	}
	return files
}

func inspectUntrackedFileWithTrunc(workDir, relPath string) (int, string, bool) {
	fullPath := filepath.Join(workDir, filepath.FromSlash(relPath))
	info, err := os.Stat(fullPath)
	if err != nil || info.IsDir() {
		return 0, "", false
	}
	if info.Size() > maxUntrackedPatchBytes {
		return 0, "", true
	}
	data, err := os.ReadFile(fullPath)
	if err != nil || bytes.IndexByte(data, 0) >= 0 {
		return 0, "", false
	}
	text := strings.ReplaceAll(string(data), "\r\n", "\n")
	lines := strings.Split(text, "\n")
	if len(lines) > 0 && lines[len(lines)-1] == "" {
		lines = lines[:len(lines)-1]
	}
	var b strings.Builder
	slashPath := filepath.ToSlash(relPath)
	fmt.Fprintf(&b, "diff --git a/%s b/%s\n", slashPath, slashPath)
	b.WriteString("new file mode 100644\n")
	b.WriteString("--- /dev/null\n")
	fmt.Fprintf(&b, "+++ b/%s\n", slashPath)
	fmt.Fprintf(&b, "@@ -0,0 +1,%d @@\n", len(lines))
	for _, l := range lines {
		b.WriteByte('+')
		b.WriteString(l)
		b.WriteByte('\n')
	}
	return len(lines), b.String(), false
}

func capUTF8(s string, maxBytes int) string {
	if len(s) <= maxBytes {
		return s
	}
	marker := "\n... [diff truncated at 256 KiB]\n"
	limit := maxBytes - len(marker)
	if limit < 0 {
		limit = 0
	}
	cut := limit
	for cut > 0 && !utf8.RuneStart(s[cut]) {
		cut--
	}
	return s[:cut] + marker
}

func formatDiffSummary(files []protocol.DiffFileStat) string {
	if len(files) == 0 {
		return "no file changes"
	}
	var adds, dels int
	for _, f := range files {
		adds += f.Additions
		dels += f.Deletions
	}
	noun := "files"
	if len(files) == 1 {
		noun = "file"
	}
	return fmt.Sprintf("%d %s changed (+%d/-%d)", len(files), noun, adds, dels)
}
