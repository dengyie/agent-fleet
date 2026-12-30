package agents

import (
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path"
	"path/filepath"
	"sort"
	"strings"
	"time"

	"github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

const (
	defaultListDirLimit    = 150
	maxListDirLimit        = 300
	defaultSearchFileLimit = 30
	maxSearchFileLimit     = 100
	fsSearchMaxVisited     = 2500
	fsSearchDeadline       = 2 * time.Second
)

var fsSearchSkipDirs = map[string]bool{
	".git":         true,
	"node_modules": true,
	"dist":         true,
	"vendor":       true,
	"target":       true,
	".next":        true,
	"build":        true,
	"__pycache__":  true,
	".venv":        true,
	".ssh":         true,
	".gnupg":       true,
	".aws":         true,
}

// ListDir lists directory entries for the remote directory browser RPC,
// enforcing project allowlist containment when projects are configured and
// rejecting sensitive filesystem paths.
func ListDir(cfg *config.NodeConfig, req protocol.FSListDirRequest) (protocol.FSListDirResponse, error) {
	projects := cfg.GetProjects()
	roots := buildFSRoots(cfg, projects)
	hasAllowlist := len(projects) > 0

	rawPath := strings.TrimSpace(req.Path)
	if rawPath == "" {
		if len(roots) == 0 {
			return protocol.FSListDirResponse{}, errors.New("no browsable filesystem roots available")
		}
		rawPath = roots[0].Path
	} else if !hasAllowlist {
		rawPath = config.ExpandTilde(rawPath)
	}

	targetPath, err := filepath.Abs(filepath.Clean(rawPath))
	if err != nil {
		return protocol.FSListDirResponse{}, fmt.Errorf("resolve path %q: %w", req.Path, err)
	}
	if IsSensitivePath(targetPath) {
		return protocol.FSListDirResponse{}, fmt.Errorf("access to sensitive path %q is denied", req.Path)
	}
	if evalPath, evalErr := filepath.EvalSymlinks(targetPath); evalErr == nil && IsSensitivePath(evalPath) {
		return protocol.FSListDirResponse{}, fmt.Errorf("access to sensitive path %q is denied", req.Path)
	}

	if hasAllowlist && !isPathWithinRoots(targetPath, roots) {
		return protocol.FSListDirResponse{}, fmt.Errorf("%w: path %q outside allowlisted project roots", config.ErrProjectNotAllowed, req.Path)
	}

	info, err := os.Stat(targetPath)
	if err != nil {
		return protocol.FSListDirResponse{}, fmt.Errorf("stat %q: %w", targetPath, err)
	}
	if !info.IsDir() {
		return protocol.FSListDirResponse{}, fmt.Errorf("path %q is not a directory", targetPath)
	}

	dirEntries, err := os.ReadDir(targetPath)
	if err != nil {
		return protocol.FSListDirResponse{}, fmt.Errorf("read dir %q: %w", targetPath, err)
	}

	entries := make([]protocol.FSEntry, 0, len(dirEntries))
	for _, de := range dirEntries {
		name := de.Name()
		lower := strings.ToLower(name)
		entryPath := filepath.Join(targetPath, name)
		isDir := de.IsDir()
		var einfo os.FileInfo
		var ierr error
		if de.Type()&os.ModeSymlink != 0 {
			if targetInfo, serr := os.Stat(entryPath); serr == nil {
				einfo = targetInfo
				isDir = targetInfo.IsDir()
				if resolved, rerr := filepath.EvalSymlinks(entryPath); rerr == nil && IsSensitivePath(resolved) {
					continue
				}
			}
		}
		if !req.IncludeFiles {
			if !isDir {
				continue
			}
			if lower == ".git" || lower == "node_modules" {
				continue
			}
		}
		if lower == ".ssh" || lower == ".gnupg" || lower == ".aws" || lower == ".gemini" || lower == ".kube" || lower == ".docker" {
			continue
		}
		if IsSensitivePath(entryPath) {
			continue
		}

		var size int64
		var modAt time.Time
		if einfo == nil {
			einfo, ierr = de.Info()
		}
		if ierr == nil && einfo != nil {
			if !isDir {
				size = einfo.Size()
			}
			modAt = einfo.ModTime().UTC()
		}
		entries = append(entries, protocol.FSEntry{
			Name:       name,
			Path:       entryPath,
			IsDir:      isDir,
			Size:       size,
			ModifiedAt: modAt,
		})
	}

	sort.Slice(entries, func(i, j int) bool {
		if entries[i].IsDir != entries[j].IsDir {
			return entries[i].IsDir
		}
		li := strings.ToLower(entries[i].Name)
		lj := strings.ToLower(entries[j].Name)
		if li != lj {
			return li < lj
		}
		return entries[i].Name < entries[j].Name
	})

	limit := req.Limit
	if limit <= 0 {
		limit = defaultListDirLimit
	}
	if limit > maxListDirLimit {
		limit = maxListDirLimit
	}
	truncated := false
	if len(entries) > limit {
		entries = entries[:limit]
		truncated = true
	}

	var parent string
	candParent := filepath.Dir(targetPath)
	if candParent != targetPath && !IsSensitivePath(candParent) {
		if !hasAllowlist || isPathWithinRoots(candParent, roots) {
			parent = candParent
		}
	}

	if roots == nil {
		roots = []protocol.FSRoot{}
	}
	return protocol.FSListDirResponse{
		Path:      targetPath,
		Parent:    parent,
		Roots:     roots,
		Entries:   entries,
		Truncated: truncated,
	}, nil
}

// SearchFiles walks a resolved project or working directory with bounded traversal
// to match relative file paths for `@file` autocomplete RPCs.
func SearchFiles(cfg *config.NodeConfig, req protocol.FSSearchFilesRequest) (protocol.FSSearchFilesResponse, error) {
	projects := cfg.GetProjects()
	roots := buildFSRoots(cfg, projects)
	hasAllowlist := len(projects) > 0

	rawWorkDir := strings.TrimSpace(req.WorkDir)
	if rawWorkDir == "" {
		if len(roots) == 0 {
			return protocol.FSSearchFilesResponse{}, errors.New("work_dir is required")
		}
		rawWorkDir = roots[0].Path
	} else if !hasAllowlist {
		rawWorkDir = config.ExpandTilde(rawWorkDir)
	}

	workDir, err := filepath.Abs(filepath.Clean(rawWorkDir))
	if err != nil {
		return protocol.FSSearchFilesResponse{}, fmt.Errorf("resolve work_dir %q: %w", req.WorkDir, err)
	}
	if IsSensitivePath(workDir) {
		return protocol.FSSearchFilesResponse{}, fmt.Errorf("access to sensitive path %q is denied", req.WorkDir)
	}
	if evalWork, evalErr := filepath.EvalSymlinks(workDir); evalErr == nil && IsSensitivePath(evalWork) {
		return protocol.FSSearchFilesResponse{}, fmt.Errorf("access to sensitive path %q is denied", req.WorkDir)
	}

	if hasAllowlist && !isWorkDirAllowedForSearch(cfg, projects, workDir, roots) {
		return protocol.FSSearchFilesResponse{}, fmt.Errorf("%w: work_dir %q outside allowlisted project roots", config.ErrProjectNotAllowed, req.WorkDir)
	}

	info, err := os.Stat(workDir)
	if err != nil {
		return protocol.FSSearchFilesResponse{}, fmt.Errorf("stat work_dir %q: %w", workDir, err)
	}
	if !info.IsDir() {
		return protocol.FSSearchFilesResponse{}, fmt.Errorf("work_dir %q is not a directory", workDir)
	}

	limit := req.Limit
	if limit <= 0 {
		limit = defaultSearchFileLimit
	}
	if limit > maxSearchFileLimit {
		limit = maxSearchFileLimit
	}

	lowerQuery := strings.ToLower(strings.TrimSpace(req.Query))
	deadline := time.Now().Add(fsSearchDeadline)
	visited := 0
	walkTruncated := false
	var matches []string

	_ = filepath.WalkDir(workDir, func(path string, d fs.DirEntry, walkErr error) error {
		if walkErr != nil {
			return nil
		}
		if path != workDir {
			visited++
			if visited > fsSearchMaxVisited || time.Now().After(deadline) {
				walkTruncated = true
				return fs.SkipAll
			}
			if d.IsDir() {
				if fsSearchSkipDirs[strings.ToLower(d.Name())] {
					return filepath.SkipDir
				}
				return nil
			}
		} else if d.IsDir() {
			return nil
		}

		rel, relErr := filepath.Rel(workDir, path)
		if relErr != nil || rel == "." {
			return nil
		}
		slashRel := filepath.ToSlash(rel)
		if lowerQuery == "" || strings.Contains(strings.ToLower(slashRel), lowerQuery) {
			matches = append(matches, slashRel)
		}
		return nil
	})

	sort.Slice(matches, func(i, j int) bool {
		li := strings.ToLower(matches[i])
		lj := strings.ToLower(matches[j])
		if li != lj {
			return li < lj
		}
		return matches[i] < matches[j]
	})

	truncated := walkTruncated
	if len(matches) > limit {
		matches = matches[:limit]
		truncated = true
	}
	if matches == nil {
		matches = []string{}
	}

	return protocol.FSSearchFilesResponse{
		WorkDir:   workDir,
		Files:     matches,
		Truncated: truncated,
	}, nil
}

func buildFSRoots(cfg *config.NodeConfig, projects []config.ProjectConfig) []protocol.FSRoot {
	if len(projects) > 0 {
		roots := make([]protocol.FSRoot, 0, len(projects))
		for _, p := range projects {
			resolved, err := cfg.ResolveProject(p.Name)
			if err != nil {
				continue
			}
			roots = append(roots, protocol.FSRoot{
				Name: strings.TrimSpace(p.Name),
				Path: resolved,
				Kind: "project",
			})
		}
		return roots
	}

	home, err := os.UserHomeDir()
	if err == nil && strings.TrimSpace(home) != "" {
		if absHome, aerr := filepath.Abs(filepath.Clean(home)); aerr == nil {
			return []protocol.FSRoot{{
				Name: "Home",
				Path: absHome,
				Kind: "home",
			}}
		}
	}
	if wd, werr := os.Getwd(); werr == nil && strings.TrimSpace(wd) != "" {
		if absWD, aerr := filepath.Abs(filepath.Clean(wd)); aerr == nil {
			return []protocol.FSRoot{{
				Name: filepath.Base(absWD),
				Path: absWD,
				Kind: "home",
			}}
		}
	}
	return nil
}

func isPathWithinRoots(target string, roots []protocol.FSRoot) bool {
	evalTarget, evalTargetErr := filepath.EvalSymlinks(target)
	for _, r := range roots {
		if !isSubpathOrEqual(r.Path, target) {
			continue
		}
		if evalTargetErr == nil {
			if evalRoot, evalRootErr := filepath.EvalSymlinks(r.Path); evalRootErr == nil {
				if !isSubpathOrEqual(evalRoot, evalTarget) {
					continue
				}
			}
		}
		return true
	}
	return false
}

func isWorkDirAllowedForSearch(cfg *config.NodeConfig, projects []config.ProjectConfig, workDir string, roots []protocol.FSRoot) bool {
	if isPathWithinRoots(workDir, roots) {
		return true
	}
	if cfg == nil {
		return false
	}
	for _, p := range projects {
		projDir, err := cfg.ResolveProject(p.Name)
		if err != nil {
			continue
		}
		if isManagedWorktreeForProject(workDir, p.Name, projDir) {
			return true
		}
	}
	return false
}

// IsSensitivePath reports whether p targets a sensitive credential or system directory.
func IsSensitivePath(p string) bool {
	clean := path.Clean(strings.ReplaceAll(strings.ToLower(p), "\\", "/"))
	for _, seg := range strings.Split(clean, "/") {
		switch seg {
		case ".ssh", ".gnupg", ".aws", ".gemini", ".kube", ".docker":
			return true
		}
	}
	for _, sub := range []string{
		"/system32/config",
		"/etc/shadow",
		"/etc/passwd",
		"/.config/agent-fleet",
		"/.config/gcloud",
		"/appdata/roaming/agent-fleet",
		"/appdata/local/agent-fleet",
	} {
		if strings.Contains(clean, sub) || strings.HasSuffix(clean, strings.TrimPrefix(sub, "/")) {
			return true
		}
	}
	return false
}
