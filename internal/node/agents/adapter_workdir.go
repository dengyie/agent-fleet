package agents

import (
	"context"
	"fmt"
	"os"
	"path/filepath"
	"runtime"
	"sort"
	"strings"
	"time"

	"github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

func (m *Manager) registerActiveWorkDir(sessionID string, engine protocol.Engine, workDir string) {
	cleaned := normalizeActiveWorkDir(workDir)
	if m == nil || sessionID == "" || cleaned == "" {
		return
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	if m.activeWorkDirs == nil {
		m.activeWorkDirs = make(map[string]activeWorkDirEntry)
	}
	entry := m.activeWorkDirs[sessionID]
	entry.engine = engine
	entry.workDir = cleaned
	entry.refs++
	m.activeWorkDirs[sessionID] = entry
}

func (m *Manager) unregisterActiveWorkDir(sessionID string) {
	if m == nil || sessionID == "" {
		return
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	entry, ok := m.activeWorkDirs[sessionID]
	if !ok {
		return
	}
	entry.refs--
	if entry.refs <= 0 {
		delete(m.activeWorkDirs, sessionID)
		now := time.Now()
		if m.recentTurnEnded == nil {
			m.recentTurnEnded = make(map[activeWorkDirKey]time.Time)
		}
		if m.recentTurnEndedSeq == nil {
			m.recentTurnEndedSeq = make(map[activeWorkDirKey]uint64)
		}
		cutoff := now.Add(-recentTurnEndedTTL)
		for k, endedAt := range m.recentTurnEnded {
			if endedAt.Before(cutoff) {
				delete(m.recentTurnEnded, k)
				delete(m.recentTurnEndedSeq, k)
			}
		}
		if entry.workDir != "" {
			keyDir := entry.workDir
			if runtime.GOOS == "windows" {
				keyDir = strings.ToLower(keyDir)
			}
			key := activeWorkDirKey{
				engine:  entry.engine,
				workDir: keyDir,
			}
			m.turnEndSeq++
			m.recentTurnEnded[key] = now
			m.recentTurnEndedSeq[key] = m.turnEndSeq
		}
		return
	}
	m.activeWorkDirs[sessionID] = entry
}

// IsActiveTurnWorkDir reports whether any currently executing turn on engine uses workDir.
func (m *Manager) IsActiveTurnWorkDir(engine protocol.Engine, workDir string) bool {
	return m.wasWorkDirActive(engine, workDir, time.Time{}, false, 0, false)
}

// WasWorkDirActiveSince reports whether engine currently has an active turn on workDir
// or finished one at or after since within the recent-turn retention window.
func (m *Manager) WasWorkDirActiveSince(engine protocol.Engine, workDir string, since time.Time) bool {
	return m.wasWorkDirActive(engine, workDir, since, true, 0, false)
}

func (m *Manager) beginSyncScan() (time.Time, uint64) {
	if m == nil {
		return time.Now(), 0
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	return time.Now(), m.turnEndSeq
}

func (m *Manager) wasWorkDirActiveSinceScan(engine protocol.Engine, workDir string, since time.Time, scanSeq uint64) bool {
	return m.wasWorkDirActive(engine, workDir, since, true, scanSeq, true)
}

func (m *Manager) wasWorkDirActive(engine protocol.Engine, workDir string, since time.Time, includeRecent bool, scanSeq uint64, useScanSeq bool) bool {
	if m == nil || strings.TrimSpace(workDir) == "" {
		return false
	}
	m.mu.Lock()
	candidates := make([]string, 0, len(m.activeWorkDirs))
	for _, entry := range m.activeWorkDirs {
		if entry.engine == engine && entry.workDir != "" {
			candidates = append(candidates, entry.workDir)
		}
	}
	if includeRecent {
		for key, endedAt := range m.recentTurnEnded {
			if key.engine != engine || key.workDir == "" || endedAt.IsZero() {
				continue
			}
			if useScanSeq {
				if seq, hasSeq := m.recentTurnEndedSeq[key]; hasSeq {
					if seq <= scanSeq {
						continue
					}
				} else if endedAt.Before(since) {
					continue
				}
			} else if endedAt.Before(since) {
				continue
			}
			candidates = append(candidates, key.workDir)
		}
	}
	m.mu.Unlock()

	for _, activeDir := range candidates {
		if sameActiveWorkDir(activeDir, workDir) {
			return true
		}
	}
	return false
}

func normalizeActiveWorkDir(workDir string) string {
	trimmed := strings.TrimSpace(workDir)
	if trimmed == "" {
		return ""
	}
	cleaned := filepath.Clean(trimmed)
	if abs, err := filepath.Abs(cleaned); err == nil {
		cleaned = abs
	}
	return cleaned
}

func sameActiveWorkDir(a, b string) bool {
	ca := normalizeActiveWorkDir(a)
	cb := normalizeActiveWorkDir(b)
	if ca == "" || cb == "" {
		return false
	}
	if equalCleanPath(ca, cb) {
		return true
	}
	if ra, errA := filepath.EvalSymlinks(ca); errA == nil {
		if rb, errB := filepath.EvalSymlinks(cb); errB == nil {
			return equalCleanPath(filepath.Clean(ra), filepath.Clean(rb))
		}
	}
	return false
}

func equalCleanPath(a, b string) bool {
	if runtime.GOOS == "windows" {
		return strings.EqualFold(a, b)
	}
	return a == b
}

func (m *Manager) acquireSessionLock(sessionID string) *sessionLockEntry {
	m.mu.Lock()
	defer m.mu.Unlock()
	entry, ok := m.sessionLocks[sessionID]
	if !ok {
		entry = &sessionLockEntry{}
		m.sessionLocks[sessionID] = entry
	}
	entry.refs++
	return entry
}

func (m *Manager) releaseSessionLock(sessionID string, entry *sessionLockEntry) {
	m.mu.Lock()
	defer m.mu.Unlock()
	entry.refs--
	if entry.refs <= 0 && m.sessionLocks[sessionID] == entry {
		delete(m.sessionLocks, sessionID)
	}
	if tc, ok := m.turnCounts[sessionID]; ok {
		tc.lastUsed = time.Now()
		m.turnCounts[sessionID] = tc
	}
	m.evictIdleTurnCountsLocked(maxTurnCountEntries)
}

func (m *Manager) evictIdleTurnCountsLocked(limit int) {
	if limit <= 0 || len(m.turnCounts) <= limit {
		return
	}
	type idleTurn struct {
		id       string
		lastUsed time.Time
	}
	var idle []idleTurn
	for id, tc := range m.turnCounts {
		if _, active := m.sessionLocks[id]; active {
			continue
		}
		idle = append(idle, idleTurn{id: id, lastUsed: tc.lastUsed})
	}
	if len(idle) == 0 {
		return
	}
	sort.Slice(idle, func(i, j int) bool {
		if idle[i].lastUsed.Equal(idle[j].lastUsed) {
			return idle[i].id < idle[j].id
		}
		return idle[i].lastUsed.Before(idle[j].lastUsed)
	})
	excess := len(m.turnCounts) - limit
	if excess > len(idle) {
		excess = len(idle)
	}
	for i := 0; i < excess; i++ {
		delete(m.turnCounts, idle[i].id)
	}
}

func (m *Manager) resolveRunWorkDir(ctx context.Context, opts RunOptions) (RunOptions, error) {
	isAGYNativeResume := opts.Engine == protocol.EngineAGY && strings.TrimSpace(opts.NativeID) != ""
	projTrimmed := strings.TrimSpace(opts.Project)
	isDefaultOrNativeProj := projTrimmed == "" || projTrimmed == "agy-native"

	if strings.TrimSpace(opts.WorkDir) != "" {
		absWork, err := filepath.Abs(filepath.Clean(opts.WorkDir))
		if err != nil {
			return opts, fmt.Errorf("resolve workdir %q: %w", opts.WorkDir, err)
		}

		if projTrimmed != "" && !(isAGYNativeResume && projTrimmed == "agy-native") {
			projDir, err := m.cfg.ResolveProject(opts.Project)
			if err != nil {
				return opts, err
			}
			canonicalProj, canonicalErr := CanonicalExistingDirectory(projDir)
			if canonicalErr != nil {
				return opts, fmt.Errorf("%w: project root is not a resolvable directory", config.ErrProjectNotAllowed)
			}
			resolvedWork, resolveErr := ResolveWorkspaceWithinRoot(canonicalProj, absWork)
			managed := isManagedWorktreeForProject(absWork, opts.Project, projDir)
			if resolveErr != nil && !managed {
				return opts, fmt.Errorf("%w: workdir %q outside allowlisted project %q", config.ErrProjectNotAllowed, opts.WorkDir, opts.Project)
			}
			if managed {
				resolvedWork, resolveErr = CanonicalExistingDirectory(absWork)
				if resolveErr != nil {
					return opts, fmt.Errorf("%w: invalid managed worktree %q", config.ErrProjectNotAllowed, opts.WorkDir)
				}
			}
			opts.ProjectDir = canonicalProj
			opts.WorkDir = resolvedWork
			return opts, nil
		}

		for _, p := range m.cfg.GetProjects() {
			projDir, err := m.cfg.ResolveProject(p.Name)
			if err != nil {
				continue
			}
			canonicalProj, canonicalErr := CanonicalExistingDirectory(projDir)
			if canonicalErr != nil {
				continue
			}
			resolvedWork, resolveErr := ResolveWorkspaceWithinRoot(canonicalProj, absWork)
			managed := isManagedWorktreeForProject(absWork, p.Name, projDir)
			if resolveErr == nil || managed {
				if managed {
					resolvedWork, resolveErr = CanonicalExistingDirectory(absWork)
				}
				if resolveErr != nil {
					continue
				}
				opts.Project = p.Name
				opts.ProjectDir = canonicalProj
				opts.WorkDir = resolvedWork
				return opts, nil
			}
		}

		if isAGYNativeResume && isDefaultOrNativeProj {
			if resolvedWork, resolveErr := CanonicalExistingDirectory(absWork); resolveErr == nil {
				opts.ProjectDir = resolvedWork
				opts.WorkDir = resolvedWork
				return opts, nil
			}
		}

		return opts, fmt.Errorf("%w: workdir %q does not match any allowlisted project", config.ErrProjectNotAllowed, opts.WorkDir)
	}

	if isAGYNativeResume && isDefaultOrNativeProj {
		projects := m.cfg.GetProjects()
		if len(projects) > 0 {
			for _, p := range projects {
				if projDir, rerr := m.cfg.ResolveProject(p.Name); rerr == nil {
					opts.Project = p.Name
					opts.ProjectDir = projDir
					opts.WorkDir = projDir
					return opts, nil
				}
			}
		}
		if home := agyDefaultUserHome(); home != "" {
			opts.ProjectDir = home
			opts.WorkDir = home
			return opts, nil
		}
		if wd, werr := os.Getwd(); werr == nil && wd != "" {
			opts.ProjectDir = wd
			opts.WorkDir = wd
			return opts, nil
		}
	}

	projDir, err := m.cfg.ResolveProject(opts.Project)
	if err != nil {
		return opts, err
	}
	opts.ProjectDir = projDir
	opts.WorkDir = projDir

	if opts.UseWorktree {
		wtDir, err := EnsureWorktree(ctx, projDir, opts.SessionID)
		if err != nil {
			return opts, err
		}
		opts.WorkDir = wtDir
	}

	return opts, nil
}

// DiscoverSessions collects and redacts native session metadata across all registered adapters.
