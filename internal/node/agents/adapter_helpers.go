package agents

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"sort"
	"strconv"
	"strings"
	"time"

	"github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/protocol"
	"github.com/google/uuid"
)

func (m *Manager) DiscoverSessions(ctx context.Context) []protocol.SessionSyncEntry {
	projects := m.cfg.GetProjects()
	var all []protocol.SessionSyncEntry
	for _, adapter := range m.adapters {
		if ctx.Err() != nil {
			break
		}
		entries, err := adapter.DiscoverSessions(ctx, projects)
		if err != nil {
			continue
		}
		for i := range entries {
			if !entries[i].Sanitized {
				entries[i].Title = protocol.RedactText(entries[i].Title)
				for j := range entries[i].RecentEvents {
					entries[i].RecentEvents[j].Payload = protocol.RedactJSON(entries[i].RecentEvents[j].Payload)
				}
			}
			all = append(all, entries[i])
		}
	}

	sort.Slice(all, func(i, j int) bool {
		if all[i].UpdatedAt.Equal(all[j].UpdatedAt) {
			if all[i].Engine == all[j].Engine {
				return all[i].NativeID < all[j].NativeID
			}
			return all[i].Engine < all[j].Engine
		}
		return all[i].UpdatedAt.After(all[j].UpdatedAt)
	})
	return all
}

// ReadHistory delegates cold session history pagination to the requested engine adapter and redacts payloads.
func (m *Manager) ReadHistory(ctx context.Context, req protocol.ReadHistoryRequest) (protocol.ReadHistoryResponse, error) {
	adapter, ok := m.adapters[req.Engine]
	if !ok {
		return protocol.ReadHistoryResponse{}, fmt.Errorf("unsupported engine %q", req.Engine)
	}

	if req.Limit <= 0 {
		req.Limit = defaultHistoryLimit
	}
	if req.Limit > maxHistoryLimit {
		req.Limit = maxHistoryLimit
	}

	var projectDir string
	project := strings.TrimSpace(req.Project)
	isAGYNativeHistory := req.Engine == protocol.EngineAGY && strings.TrimSpace(req.NativeID) != "" && (project == "" || project == "agy-native")
	if isAGYNativeHistory {
		// AGY history is resolved by native identity inside node-owned storage,
		// never from a workspace path. The discovery marker is not an allowlist
		// project, and an old workspace may have moved or no longer exist.
		req.Project = ""
		req.WorkDir = ""
	} else if project != "" {
		resolved, err := m.cfg.ResolveProject(req.Project)
		if err != nil {
			return protocol.ReadHistoryResponse{}, err
		}
		canonical, err := CanonicalExistingDirectory(resolved)
		if err != nil {
			return protocol.ReadHistoryResponse{}, fmt.Errorf("%w: project root is not a resolvable directory", config.ErrProjectNotAllowed)
		}
		projectDir = canonical
	} else if strings.TrimSpace(req.WorkDir) != "" {
		absWork, err := filepath.Abs(filepath.Clean(req.WorkDir))
		if err == nil {
			projects := m.cfg.GetProjects()
			for _, p := range projects {
				projDir, rerr := m.cfg.ResolveProject(p.Name)
				if rerr == nil {
					resolvedWork, resolveErr := ResolveWorkspaceWithinRoot(projDir, absWork)
					if resolveErr != nil && !isManagedWorktreeForProject(absWork, p.Name, projDir) {
						continue
					}
					if resolveErr != nil {
						resolvedWork, resolveErr = CanonicalExistingDirectory(absWork)
						if resolveErr != nil {
							continue
						}
					}
					canonicalRoot, rootErr := CanonicalExistingDirectory(projDir)
					if rootErr != nil {
						continue
					}
					projectDir = canonicalRoot
					req.WorkDir = resolvedWork
					break
				}
			}
			if projectDir == "" && len(projects) > 0 {
				return protocol.ReadHistoryResponse{}, fmt.Errorf("%w: workdir %q does not match any allowlisted project", config.ErrProjectNotAllowed, req.WorkDir)
			}
			if projectDir == "" {
				projectDir = absWork
			}
		}
	}

	resp, err := adapter.ReadHistory(ctx, req, projectDir)
	if err != nil {
		return resp, err
	}
	if resp.SessionID == "" {
		resp.SessionID = req.SessionID
	}
	for i := range resp.Events {
		resp.Events[i].Payload = protocol.RedactJSON(resp.Events[i].Payload)
	}
	return resp, nil
}

// --- Shared cross-adapter helpers ---

func resolveBinary(envVar, defaultName string) string {
	if v := strings.TrimSpace(os.Getenv(envVar)); v != "" {
		return v
	}
	return defaultName
}

func commandAvailable(bin string) bool {
	if strings.TrimSpace(bin) == "" {
		return false
	}
	_, err := exec.LookPath(bin)
	return err == nil
}

func resolveHomeDir(envVar string, defaultSubdirs ...string) string {
	if v := strings.TrimSpace(os.Getenv(envVar)); v != "" {
		return filepath.Clean(v)
	}
	home, err := os.UserHomeDir()
	if err != nil || strings.TrimSpace(home) == "" {
		home = os.TempDir()
	}
	parts := append([]string{home}, defaultSubdirs...)
	return filepath.Join(parts...)
}

func isSubpathOrEqual(base, target string) bool {
	absBase, err1 := filepath.Abs(filepath.Clean(base))
	absTarget, err2 := filepath.Abs(filepath.Clean(target))
	if err1 != nil || err2 != nil {
		return false
	}
	if runtime.GOOS == "windows" {
		absBase = strings.ToLower(absBase)
		absTarget = strings.ToLower(absTarget)
	}
	rel, err := filepath.Rel(absBase, absTarget)
	if err != nil {
		return false
	}
	if rel == "." {
		return true
	}
	return rel != ".." && !strings.HasPrefix(rel, ".."+string(filepath.Separator)) && !filepath.IsAbs(rel)
}

func isManagedWorktreeForProject(workDir, projectName, projDir string) bool {
	root := WorktreesRoot()
	canonicalRoot, rootErr := CanonicalExistingDirectory(root)
	canonicalWork, workErr := CanonicalExistingDirectory(workDir)
	if rootErr != nil || workErr != nil || !isSubpathOrEqual(canonicalRoot, canonicalWork) {
		return false
	}
	if filepath.Clean(canonicalWork) == filepath.Clean(canonicalRoot) {
		return false
	}
	base := filepath.Base(canonicalWork)
	for _, candidate := range []string{sanitizeSlug(projectName), sanitizeSlug(filepath.Base(projDir))} {
		if candidate != "" && strings.HasPrefix(strings.ToLower(base), strings.ToLower(candidate)+"-") {
			return true
		}
	}
	return false
}

func newTranscriptEvent(sessionID string, seq int64, kind string, payload any, emittedAt time.Time) protocol.TranscriptEvent {
	raw, err := json.Marshal(payload)
	if err != nil {
		raw = json.RawMessage(`{}`)
	}
	if emittedAt.IsZero() {
		emittedAt = time.Now().UTC()
	}
	return protocol.TranscriptEvent{
		EventID:   uuid.NewString(),
		SessionID: sessionID,
		Seq:       seq,
		Kind:      kind,
		Payload:   protocol.RedactJSON(raw),
		EmittedAt: emittedAt.UTC(),
	}
}

func newHistoricalEvent(sessionID string, seq int64, kind string, payload any, emittedAt time.Time) protocol.TranscriptEvent {
	raw, err := json.Marshal(payload)
	if err != nil {
		raw = json.RawMessage(`{}`)
	}
	var ts time.Time
	if !emittedAt.IsZero() {
		ts = emittedAt.UTC()
	}
	return protocol.TranscriptEvent{
		EventID:   deterministicEventID(sessionID, strconv.FormatInt(seq, 10), kind),
		SessionID: sessionID,
		Seq:       seq,
		Kind:      kind,
		Payload:   protocol.RedactJSON(raw),
		EmittedAt: ts,
	}
}

func deterministicEventID(parts ...string) string {
	h := sha256.New()
	for _, p := range parts {
		_, _ = h.Write([]byte(p))
		_, _ = h.Write([]byte{0})
	}
	return "evt_" + hex.EncodeToString(h.Sum(nil))[:32]
}

func paginateEvents(sessionID string, events []protocol.TranscriptEvent, beforeSeq int64, limit int) protocol.ReadHistoryResponse {
	if limit <= 0 {
		limit = defaultHistoryLimit
	}
	if limit > maxHistoryLimit {
		limit = maxHistoryLimit
	}

	normalized := make([]protocol.TranscriptEvent, 0, len(events))
	for i, ev := range events {
		if ev.Seq <= 0 {
			ev.Seq = int64(i + 1)
		}
		if ev.SessionID == "" {
			ev.SessionID = sessionID
		}
		if ev.EventID == "" {
			ev.EventID = deterministicEventID(sessionID, strconv.FormatInt(ev.Seq, 10), ev.Kind)
		}
		ev.Payload = protocol.RedactJSON(ev.Payload)
		if beforeSeq > 0 && ev.Seq >= beforeSeq {
			continue
		}
		normalized = append(normalized, ev)
	}

	hasMore := false
	if len(normalized) > limit {
		hasMore = true
		normalized = normalized[len(normalized)-limit:]
	}
	if normalized == nil {
		normalized = []protocol.TranscriptEvent{}
	}
	return protocol.ReadHistoryResponse{
		SessionID: sessionID,
		Events:    normalized,
		HasMore:   hasMore,
	}
}

func matchProjectForWorkDir(workDir string, projects []config.ProjectConfig) string {
	if strings.TrimSpace(workDir) == "" {
		return ""
	}
	for _, p := range projects {
		if strings.TrimSpace(p.Path) == "" {
			continue
		}
		cfg := &config.NodeConfig{Projects: []config.ProjectConfig{p}}
		projDir, err := cfg.ResolveProject(p.Name)
		if err != nil {
			continue
		}
		if isSubpathOrEqual(projDir, workDir) || isManagedWorktreeForProject(workDir, p.Name, projDir) {
			return p.Name
		}
	}
	return ""
}

func discoveryMaxAge() time.Duration {
	if raw := strings.TrimSpace(os.Getenv("AGF_DISCOVERY_MAX_AGE_DAYS")); raw != "" {
		if days, err := strconv.Atoi(raw); err == nil && days > 0 {
			return time.Duration(days) * 24 * time.Hour
		}
	}
	return defaultDiscoveryMaxAge
}

func collectRecentFiles(
	ctx context.Context,
	root string,
	exts []string,
	skipDirs map[string]bool,
	maxFiles int,
	maxAge time.Duration,
) []string {
	if strings.TrimSpace(root) == "" {
		return nil
	}
	if _, err := os.Stat(root); err != nil {
		return nil
	}

	extSet := make(map[string]bool, len(exts))
	for _, ext := range exts {
		extSet[strings.ToLower(ext)] = true
	}

	type candidate struct {
		path    string
		modTime time.Time
	}

	now := time.Now()
	cleanRoot := filepath.Clean(root)
	var candidates []candidate

	_ = filepath.WalkDir(cleanRoot, func(path string, d fs.DirEntry, err error) error {
		if ctx != nil && ctx.Err() != nil {
			return fs.SkipAll
		}
		if err != nil {
			return nil
		}
		if d.IsDir() {
			if path != cleanRoot {
				base := strings.ToLower(d.Name())
				if base == ".git" || base == "node_modules" || skipDirs[base] {
					return filepath.SkipDir
				}
			}
			return nil
		}
		if len(extSet) > 0 && !extSet[strings.ToLower(filepath.Ext(d.Name()))] {
			return nil
		}
		info, ierr := d.Info()
		if ierr != nil || info.IsDir() {
			return nil
		}
		modTime := info.ModTime()
		if maxAge > 0 && now.Sub(modTime) > maxAge {
			return nil
		}
		candidates = append(candidates, candidate{path: path, modTime: modTime})
		return nil
	})

	sort.Slice(candidates, func(i, j int) bool {
		if candidates[i].modTime.Equal(candidates[j].modTime) {
			return candidates[i].path < candidates[j].path
		}
		return candidates[i].modTime.After(candidates[j].modTime)
	})

	if maxFiles > 0 && len(candidates) > maxFiles {
		candidates = candidates[:maxFiles]
	}

	out := make([]string, len(candidates))
	for i, c := range candidates {
		out[i] = c.path
	}
	return out
}
