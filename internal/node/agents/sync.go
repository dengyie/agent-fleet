package agents

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"os"
	"sort"
	"strings"
	"sync"
	"time"
	"unicode/utf8"

	"github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

const (
	defaultSyncInterval      = 60 * time.Second
	maxSessionParseEntries   = 16384
	maxSyncEventPayloadBytes = 8 * 1024
	syncPayloadPreviewBytes  = 512
)

type sessionParseCacheKey struct {
	path string
	slot int
}

type sessionParseCacheValue struct {
	size        int64
	modTimeNano int64
	projectsSig string
	entry       protocol.SessionSyncEntry
	ok          bool
	lastAccess  int64
}

var (
	sessionParseMu        sync.Mutex
	sessionParseAccessSeq int64
	sessionParseCache     = make(map[sessionParseCacheKey]sessionParseCacheValue)
)

func projectsSignature(projects []config.ProjectConfig) string {
	if len(projects) == 0 {
		return ""
	}
	var b strings.Builder
	for i, p := range projects {
		if i > 0 {
			b.WriteByte('|')
		}
		b.WriteString(p.Name)
		b.WriteByte('=')
		b.WriteString(p.Path)
	}
	return b.String()
}

func cloneSyncEntry(e protocol.SessionSyncEntry) protocol.SessionSyncEntry {
	if len(e.RecentEvents) > 0 {
		eventsCopy := make([]protocol.TranscriptEvent, len(e.RecentEvents))
		copy(eventsCopy, e.RecentEvents)
		e.RecentEvents = eventsCopy
	}
	return e
}

// cachedSessionParse avoids re-reading and re-parsing unchanged .jsonl and .db files
// across periodic DiscoverSessions ticks by keying on path, slot, file size, modTimeUnixNano,
// and the configured projects allowlist.
func cachedSessionParse(
	path string,
	slot int,
	projects []config.ProjectConfig,
	parseFn func() (protocol.SessionSyncEntry, bool),
) (protocol.SessionSyncEntry, bool) {
	info, err := os.Stat(path)
	if err != nil {
		return protocol.SessionSyncEntry{}, false
	}
	size := info.Size()
	modNano := info.ModTime().UnixNano()
	pSig := projectsSignature(projects)
	key := sessionParseCacheKey{path: path, slot: slot}

	sessionParseMu.Lock()
	if cached, found := sessionParseCache[key]; found &&
		cached.size == size &&
		cached.modTimeNano == modNano &&
		cached.projectsSig == pSig {
		sessionParseAccessSeq++
		cached.lastAccess = sessionParseAccessSeq
		sessionParseCache[key] = cached
		sessionParseMu.Unlock()
		if !cached.ok {
			return protocol.SessionSyncEntry{}, false
		}
		return cloneSyncEntry(cached.entry), true
	}
	sessionParseMu.Unlock()

	entry, ok := parseFn()

	sessionParseMu.Lock()
	if len(sessionParseCache) >= maxSessionParseEntries {
		evictOldestCacheEntriesLocked()
	}
	stored := entry
	if ok {
		stored = cloneSyncEntry(entry)
	}
	sessionParseAccessSeq++
	sessionParseCache[key] = sessionParseCacheValue{
		size:        size,
		modTimeNano: modNano,
		projectsSig: pSig,
		entry:       stored,
		ok:          ok,
		lastAccess:  sessionParseAccessSeq,
	}
	sessionParseMu.Unlock()

	return entry, ok
}

func evictOldestCacheEntriesLocked() {
	if len(sessionParseCache) == 0 {
		return
	}
	type cacheAccess struct {
		key        sessionParseCacheKey
		lastAccess int64
	}
	items := make([]cacheAccess, 0, len(sessionParseCache))
	for k, v := range sessionParseCache {
		items = append(items, cacheAccess{key: k, lastAccess: v.lastAccess})
	}
	sort.Slice(items, func(i, j int) bool {
		return items[i].lastAccess < items[j].lastAccess
	})
	evictCount := len(items) / 4
	if evictCount < 1 {
		evictCount = 1
	}
	for i := 0; i < evictCount; i++ {
		delete(sessionParseCache, items[i].key)
	}
}

// Syncer periodically polls local session discovery and AGY slot status, emitting redacted deltas.
type Syncer struct {
	manager  *Manager
	nodeID   string
	emit     func(protocol.SessionSyncPayload)
	interval time.Duration

	mu       sync.Mutex
	lastHash string
}

// NewSyncer constructs a Syncer polling every 30s by default.
func NewSyncer(manager *Manager, nodeID string, emit func(protocol.SessionSyncPayload)) *Syncer {
	return &Syncer{
		manager:  manager,
		nodeID:   nodeID,
		emit:     emit,
		interval: defaultSyncInterval,
	}
}

// SetInterval overrides the polling interval (primarily for tests); non-positive values restore 30s.
func (s *Syncer) SetInterval(d time.Duration) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if d <= 0 {
		s.interval = defaultSyncInterval
		return
	}
	s.interval = d
}

// Run polls immediately at start and then at the configured interval until ctx is cancelled.
func (s *Syncer) Run(ctx context.Context) error {
	s.SyncOnce(ctx)

	s.mu.Lock()
	interval := s.interval
	s.mu.Unlock()
	if interval <= 0 {
		interval = defaultSyncInterval
	}

	ticker := time.NewTicker(interval)
	defer ticker.Stop()

	for {
		select {
		case <-ctx.Done():
			return nil
		case <-ticker.C:
			s.SyncOnce(ctx)
		}
	}
}

// SyncOnce discovers sessions and AGY slots, emitting a redacted SessionSyncPayload if state changed.
func (s *Syncer) SyncOnce(ctx context.Context) bool {
	if s.manager == nil || s.emit == nil || ctx.Err() != nil {
		return false
	}

	sessions := s.manager.DiscoverSessions(ctx)
	slots := ListAGYSlots()

	for i := range sessions {
		sessions[i].Title = protocol.RedactText(sessions[i].Title)
		sessions[i].WorkDir = protocol.RedactText(sessions[i].WorkDir)
		for j := range sessions[i].RecentEvents {
			sessions[i].RecentEvents[j].Payload = truncateSyncEventPayload(sessions[i].RecentEvents[j].Payload)
		}
	}
	for i := range slots {
		slots[i].AccountHint = protocol.RedactText(slots[i].AccountHint)
	}

	fp := fingerprintSyncState(s.nodeID, sessions, slots)

	s.mu.Lock()
	if fp == s.lastHash {
		s.mu.Unlock()
		return false
	}
	s.lastHash = fp
	s.mu.Unlock()

	s.emit(protocol.SessionSyncPayload{
		NodeID:   s.nodeID,
		Sessions: sessions,
		AGYSlots: slots,
	})
	return true
}

type slotFingerprint struct {
	Slot          int                    `json:"slot"`
	HomeDir       string                 `json:"home_dir"`
	GeminiDir     string                 `json:"gemini_dir,omitempty"`
	RotationGroup string                 `json:"rotation_group,omitempty"`
	LoggedIn      bool                   `json:"logged_in"`
	AccountHint   string                 `json:"account_hint"`
	Quota         *protocol.AGYSlotQuota `json:"quota,omitempty"`
}

func fingerprintSyncState(nodeID string, sessions []protocol.SessionSyncEntry, slots []protocol.AGYSlotSummary) string {
	stableSlots := make([]slotFingerprint, 0, len(slots))
	for _, sl := range slots {
		stableSlots = append(stableSlots, slotFingerprint{
			Slot:          sl.Slot,
			HomeDir:       sl.HomeDir,
			GeminiDir:     sl.GeminiDir,
			RotationGroup: sl.RotationGroup,
			LoggedIn:      sl.LoggedIn,
			AccountHint:   sl.AccountHint,
			Quota:         sl.Quota,
		})
	}
	blob, _ := json.Marshal(struct {
		NodeID   string                      `json:"node_id"`
		Sessions []protocol.SessionSyncEntry `json:"sessions"`
		Slots    []slotFingerprint           `json:"slots"`
	}{
		NodeID:   nodeID,
		Sessions: sessions,
		Slots:    stableSlots,
	})
	sum := sha256.Sum256(blob)
	return hex.EncodeToString(sum[:])
}

func truncateSyncEventPayload(raw json.RawMessage) json.RawMessage {
	redacted := protocol.RedactJSON(raw)
	if len(redacted) <= maxSyncEventPayloadBytes {
		return redacted
	}
	preview := truncateUTF8(string(redacted), syncPayloadPreviewBytes)
	preview = protocol.RedactText(preview)
	summary, err := json.Marshal(struct {
		Truncated bool   `json:"truncated"`
		Preview   string `json:"preview"`
	}{
		Truncated: true,
		Preview:   preview,
	})
	if err != nil {
		return json.RawMessage(`{"truncated":true,"preview":""}`)
	}
	return summary
}

func truncateUTF8(s string, maxBytes int) string {
	if maxBytes <= 0 || len(s) <= maxBytes {
		return s
	}
	cut := maxBytes
	for cut > 0 && !utf8.RuneStart(s[cut]) {
		cut--
	}
	return s[:cut]
}
