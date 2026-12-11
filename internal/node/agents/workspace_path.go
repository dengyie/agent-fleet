package agents

import (
	"fmt"
	"os"
	"path/filepath"
	"strings"
)

// CanonicalExistingDirectory resolves an existing directory through every
// symlink/reparse component. Callers use the returned path for process cwd and
// workspace roots so lexical containment cannot be bypassed by an in-tree link.
func CanonicalExistingDirectory(path string) (string, error) {
	trimmed := strings.TrimSpace(path)
	if trimmed == "" {
		return "", fmt.Errorf("workspace path is empty")
	}
	abs, err := filepath.Abs(filepath.Clean(trimmed))
	if err != nil {
		return "", fmt.Errorf("resolve workspace path: %w", err)
	}
	info, err := os.Stat(abs)
	if err != nil {
		return "", fmt.Errorf("stat workspace path: %w", err)
	}
	if !info.IsDir() {
		return "", fmt.Errorf("workspace path is not a directory")
	}
	realPath, err := filepath.EvalSymlinks(abs)
	if err != nil {
		return "", fmt.Errorf("resolve workspace symlinks: %w", err)
	}
	realPath, err = filepath.Abs(filepath.Clean(realPath))
	if err != nil {
		return "", fmt.Errorf("resolve canonical workspace path: %w", err)
	}
	return realPath, nil
}

// ResolveWorkspaceWithinRoot canonicalizes both an allowlisted root and an
// existing requested directory before checking containment. It rejects broken
// links and symlink escapes and returns the canonical requested path.
func ResolveWorkspaceWithinRoot(root, requested string) (string, error) {
	realRoot, err := CanonicalExistingDirectory(root)
	if err != nil {
		return "", err
	}
	realRequested, err := CanonicalExistingDirectory(requested)
	if err != nil {
		return "", err
	}
	if !isSubpathOrEqual(realRoot, realRequested) {
		return "", fmt.Errorf("workspace path escapes allowlisted root")
	}
	return realRequested, nil
}
