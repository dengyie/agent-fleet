package agents

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"math/rand/v2"
	"os"
	"reflect"
	"sort"
	"strings"
	"sync"
	"time"
	"unicode/utf8"

	"github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

const (
	defaultSyncInterval        = 60 * time.Second
	defaultFullSyncInterval    = 15 * time.Minute
	defaultAGYQuotaInterval    = 15 * time.Minute
	defaultAGYPostTurnDebounce = 30 * time.Second
	maxSessionParseEntries     = 16384
	maxSyncEventPayloadBytes   = 8 * 1024
	syncPayloadPreviewBytes    = 512
)

// ErrSyncerAlreadyRunning reports an attempt to start a second polling loop on
// the same Syncer. A Syncer owns one post-turn refresh admission gate and wait
// group, so concurrent Run calls cannot safely share that lifecycle.
var ErrSyncerAlreadyRunning = errors.New("syncer already running")

type sessionParseCacheKey struct {
	path string
	slot int
}

type sessionParseCacheValue struct {
	size           int64
	modTimeNano    int64
	walSize        int64
	walModTimeNano int64
	projectsSig    string
	entry          protocol.SessionSyncEntry
	ok             bool
	lastAccess     int64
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
	if e.StartedAt != nil {
		value := *e.StartedAt
		e.StartedAt = &value
	}
	if e.EndedAt != nil {
		value := *e.EndedAt
		e.EndedAt = &value
	}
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
	var walSize, walModNano int64
	if strings.HasSuffix(strings.ToLower(path), ".db") {
		if walInfo, werr := os.Stat(path + "-wal"); werr == nil {
			walSize = walInfo.Size()
			walModNano = walInfo.ModTime().UnixNano()
		}
	}
	pSig := projectsSignature(projects)
	key := sessionParseCacheKey{path: path, slot: slot}

	sessionParseMu.Lock()
	if cached, found := sessionParseCache[key]; found &&
		cached.size == size &&
		cached.modTimeNano == modNano &&
		cached.walSize == walSize &&
		cached.walModTimeNano == walModNano &&
		cached.projectsSig == pSig &&
		(!cached.ok || (cached.entry.Status != protocol.StatusRunning && cached.entry.Status != protocol.StatusWaitingInput)) {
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
	if ok {
		entry = sanitizeAndHashSyncEntry(entry)
	}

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
		size:           size,
		modTimeNano:    modNano,
		walSize:        walSize,
		walModTimeNano: walModNano,
		projectsSig:    pSig,
		entry:          stored,
		ok:             ok,
		lastAccess:     sessionParseAccessSeq,
	}
	sessionParseMu.Unlock()

	return entry, ok
}

func sanitizeAndHashSyncEntry(entry protocol.SessionSyncEntry) protocol.SessionSyncEntry {
	entry.Title = protocol.RedactText(entry.Title)
	entry.WorkDir = protocol.RedactText(entry.WorkDir)
	for j := range entry.RecentEvents {
		entry.RecentEvents[j].Payload = truncateSyncEventPayload(entry.RecentEvents[j].Payload)
	}
	entry.CachedHash = fingerprintSyncEntry(entry)
	entry.Sanitized = true
	return entry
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
	emitErr  func(protocol.SessionSyncPayload) error
	interval time.Duration

	syncOpMu          sync.Mutex
	mu                sync.Mutex
	lastSessionHashes map[string]string
	lastSlotsHash     string
	lastFullSyncAt    time.Time
	fullSyncInterval  time.Duration
	nowFn             func() time.Time
	runCtx            context.Context
	quotaInterval     time.Duration
	postTurnDebounce  time.Duration
	postTurnLastAt    map[int]time.Time
	postTurnInFlight  map[int]bool
	postTurnClosed    bool
	postTurnWG        sync.WaitGroup
	runMu             sync.Mutex
	running           bool
	periodicInFlight  bool

	agyAvailableFn            func() bool
	refreshAGYQuotaFn         func(context.Context, int) ([]protocol.AGYSlotSummary, error)
	refreshPeriodicAGYQuotaFn func(context.Context) ([]protocol.AGYSlotSummary, error)
	defaultPeriodicQuotaFn    func(context.Context) ([]protocol.AGYSlotSummary, error)
}

// NewSyncer constructs a Syncer polling every 60s by default and refreshing AGY quotas every 15m.
func NewSyncer(manager *Manager, nodeID string, emit func(protocol.SessionSyncPayload)) *Syncer {
	s := &Syncer{
		manager:           manager,
		nodeID:            nodeID,
		emit:              emit,
		interval:          defaultSyncInterval,
		lastSessionHashes: make(map[string]string),
		fullSyncInterval:  defaultFullSyncInterval,
		nowFn:             time.Now,
		quotaInterval:     defaultAGYQuotaInterval,
		postTurnDebounce:  defaultAGYPostTurnDebounce,
		postTurnLastAt:    make(map[int]time.Time),
		postTurnInFlight:  make(map[int]bool),
		agyAvailableFn: func() bool {
			return commandAvailable(ResolveAGYBinary())
		},
	}
	s.defaultPeriodicQuotaFn = func(ctx context.Context) ([]protocol.AGYSlotSummary, error) {
		return RefreshAGYQuotaAutoWithCooldown(ctx, GetAGYQuotaProbeJitterSeconds(), s.periodicAGYQuotaCooldown())
	}
	s.refreshPeriodicAGYQuotaFn = s.defaultPeriodicQuotaFn
	return s
}

// SetInterval overrides the polling interval (primarily for tests); non-positive values restore 60s.
func (s *Syncer) SetInterval(d time.Duration) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if d <= 0 {
		s.interval = defaultSyncInterval
		return
	}
	s.interval = d
}

// SetEmitFunc sets an error-returning emit callback used by SyncOnce so state is
// committed only when emission succeeds.
func (s *Syncer) SetEmitFunc(emit func(protocol.SessionSyncPayload) error) {
	if s == nil {
		return
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	s.emitErr = emit
}

// Run polls immediately at start and then at the configured interval until ctx is cancelled,
// while refreshing logged-in AGY slot quotas every 15 minutes when agy is available.
func (s *Syncer) Run(ctx context.Context) error {
	s.runMu.Lock()
	if s.running {
		s.runMu.Unlock()
		return ErrSyncerAlreadyRunning
	}
	s.running = true
	s.runMu.Unlock()

	s.mu.Lock()
	s.runCtx = ctx
	s.postTurnClosed = false
	interval := s.interval
	qInterval := s.quotaInterval
	s.mu.Unlock()

	s.syncOpMu.Lock()
	s.mu.Lock()
	s.lastSlotsHash = ""
	s.mu.Unlock()
	s.syncOpMu.Unlock()

	defer func() {
		s.mu.Lock()
		if s.runCtx == ctx {
			s.runCtx = nil
			s.postTurnClosed = true
		}
		s.mu.Unlock()
		s.postTurnWG.Wait()
		s.runMu.Lock()
		s.running = false
		s.runMu.Unlock()
	}()

	s.SyncOnce(ctx)

	if interval <= 0 {
		interval = defaultSyncInterval
	}
	if qInterval <= 0 {
		qInterval = defaultAGYQuotaInterval
	}

	var quotaWG sync.WaitGroup
	quotaWG.Add(1)
	go func() {
		defer quotaWG.Done()
		s.agyQuotaLoop(ctx, qInterval)
	}()
	defer quotaWG.Wait()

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

func (s *Syncer) agyPolicy() protocol.AGYPolicySummary {
	if s != nil && s.manager != nil && s.manager.cfg != nil {
		return s.manager.cfg.GetAGYPolicy()
	}
	var nilCfg *config.NodeConfig
	return nilCfg.GetAGYPolicy()
}

var initialAGYQuotaDelayFn = initialAGYQuotaDelay

func initialAGYQuotaDelay() time.Duration {
	// Jitter initial delay between 60s and 120s (90s +/- 30s) to avoid synchronized startup probes.
	return 60*time.Second + time.Duration(rand.IntN(61))*time.Second
}

func jitteredAGYQuotaInterval(base time.Duration) time.Duration {
	if base <= 0 {
		base = defaultAGYQuotaInterval
	}
	// Uniform +/-20% jitter: multiplier in [0.80, 1.20).
	factor := 0.8 + rand.Float64()*0.4
	d := time.Duration(float64(base) * factor)
	if d < time.Millisecond {
		return base
	}
	return d
}

func (s *Syncer) agyQuotaLoop(ctx context.Context, customInterval time.Duration) {
	delay := initialAGYQuotaDelayFn()
	if customInterval > 0 && customInterval < time.Minute {
		delay = customInterval
	}

	timer := time.NewTimer(delay)
	defer timer.Stop()

	for {
		select {
		case <-ctx.Done():
			return
		case <-timer.C:
			policy := s.agyPolicy()
			if policy.AutoQuotaProbe {
				s.refreshPeriodicAGYQuotas(ctx)
			}
			base := time.Duration(policy.QuotaProbeIntervalMinutes) * time.Minute
			if base <= 0 {
				base = defaultAGYQuotaInterval
			}
			if customInterval > 0 && customInterval < time.Minute {
				base = customInterval
			}
			timer.Reset(jitteredAGYQuotaInterval(base))
		}
	}
}

func (s *Syncer) periodicAGYQuotaCooldown() time.Duration {
	var customInterval time.Duration
	if s != nil {
		s.mu.Lock()
		customInterval = s.quotaInterval
		s.mu.Unlock()
	}
	if customInterval > 0 && customInterval < time.Minute {
		return 0
	}
	policy := s.agyPolicy()
	base := time.Duration(policy.QuotaProbeIntervalMinutes) * time.Minute
	if base <= 0 {
		base = defaultAGYQuotaInterval
	}
	return (base * 4) / 5
}

func (s *Syncer) refreshPeriodicAGYQuotas(ctx context.Context) {
	if ctx != nil && ctx.Err() != nil {
		return
	}
	policy := s.agyPolicy()
	if !policy.AutoQuotaProbe {
		return
	}
	if s != nil && s.manager != nil && s.manager.cfg != nil && s.manager.cfg.HasExplicitAGYPolicy() {
		SetAGYQuotaProbeJitterSeconds(policy.QuotaProbeJitterSeconds)
		SetAGYMaxConcurrentActiveSlots(policy.MaxConcurrentActiveSlots)
	}

	s.mu.Lock()
	if s.periodicInFlight {
		s.mu.Unlock()
		return
	}
	availFn := s.agyAvailableFn
	refreshFn := s.refreshAGYQuotaFn
	periodicFn := s.refreshPeriodicAGYQuotaFn
	defaultPeriodicFn := s.defaultPeriodicQuotaFn
	s.periodicInFlight = true
	s.mu.Unlock()

	defer func() {
		s.mu.Lock()
		s.periodicInFlight = false
		s.mu.Unlock()
	}()

	if availFn == nil || !availFn() || (refreshFn == nil && periodicFn == nil) {
		return
	}
	isDefaultPeriodic := refreshFn == nil && periodicFn != nil && defaultPeriodicFn != nil &&
		reflect.ValueOf(periodicFn).Pointer() == reflect.ValueOf(defaultPeriodicFn).Pointer()
	var cooldown time.Duration
	var now time.Time
	if isDefaultPeriodic {
		cooldown = s.periodicAGYQuotaCooldown()
		if cooldown > 0 {
			now = agyQuotaNowFn().UTC()
		}
	}
	hasProbeable := false
	for _, sl := range ListAGYSlots() {
		if !sl.LoggedIn || isAGYQuotaAutoProbePaused(sl.Quota) {
			continue
		}
		if isDefaultPeriodic && sl.Slot > 0 && sl.AuthMethod != "" &&
			sl.AuthMethod != string(AGYAuthOAuthPersonal) &&
			sl.AuthMethod != string(AGYAuthOAuthBusiness) {
			continue
		}
		if cooldown > 0 && isAGYQuotaFresh(sl.Quota, now, cooldown) {
			continue
		}
		hasProbeable = true
		break
	}
	if !hasProbeable {
		return
	}

	baseCtx := ctx
	if baseCtx == nil {
		baseCtx = context.Background()
	}
	rctx, cancel := context.WithTimeout(baseCtx, 5*time.Minute)
	defer cancel()
	var err error
	if refreshFn != nil {
		_, err = refreshFn(rctx, 0)
	} else {
		_, err = periodicFn(rctx)
	}
	if err == nil {
		s.SyncOnce(baseCtx)
	}
}

// TriggerPostTurnAGYQuotaRefresh triggers a debounced (min 30s interval) background
// quota refresh for the given AGY slot after a turn completes, then emits a sync update.
func (s *Syncer) TriggerPostTurnAGYQuotaRefresh(slot int) {
	if slot < 0 || slot > agyMaxSlot {
		return
	}
	if cached := LoadQuotaCache()[slot]; isAGYQuotaAutoProbePaused(cached) {
		return
	}

	now := time.Now()
	s.mu.Lock()
	availFn := s.agyAvailableFn
	refreshFn := s.refreshAGYQuotaFn
	if refreshFn == nil {
		refreshFn = RefreshAGYQuota
	}
	debounce := s.postTurnDebounce
	if debounce <= 0 {
		debounce = defaultAGYPostTurnDebounce
	}
	if s.postTurnLastAt == nil {
		s.postTurnLastAt = make(map[int]time.Time)
	}
	if s.postTurnInFlight == nil {
		s.postTurnInFlight = make(map[int]bool)
	}
	if s.postTurnInFlight[slot] {
		s.mu.Unlock()
		return
	}
	if s.postTurnClosed {
		s.mu.Unlock()
		return
	}
	if last, ok := s.postTurnLastAt[slot]; ok && now.Sub(last) < debounce {
		s.mu.Unlock()
		return
	}
	if availFn == nil || !availFn() || refreshFn == nil {
		s.mu.Unlock()
		return
	}
	s.postTurnLastAt[slot] = now
	s.postTurnInFlight[slot] = true
	s.postTurnWG.Add(1)
	baseCtx := s.runCtx
	s.mu.Unlock()

	if baseCtx == nil {
		baseCtx = context.Background()
	}

	go func() {
		defer s.postTurnWG.Done()
		defer func() {
			s.mu.Lock()
			delete(s.postTurnInFlight, slot)
			s.mu.Unlock()
		}()
		if baseCtx.Err() != nil {
			return
		}
		rctx, cancel := context.WithTimeout(baseCtx, 25*time.Second)
		defer cancel()
		_, _ = refreshFn(rctx, slot)
		if baseCtx.Err() == nil {
			s.SyncOnce(baseCtx)
		}
	}()
}

// SyncOnce discovers sessions and AGY slots, emitting a redacted SessionSyncPayload if state changed.
// Full/delta tracking state is committed only after emit succeeds.
func (s *Syncer) SyncOnce(ctx context.Context) bool {
	if s == nil {
		return false
	}
	s.mu.Lock()
	mgr := s.manager
	emitFn := s.emit
	emitErrFn := s.emitErr
	s.mu.Unlock()
	if mgr == nil || (emitFn == nil && emitErrFn == nil) || (ctx != nil && ctx.Err() != nil) {
		return false
	}

	s.syncOpMu.Lock()
	defer s.syncOpMu.Unlock()

	if ctx != nil && ctx.Err() != nil {
		return false
	}

	scanStartedAt, scanSeq := mgr.beginSyncScan()
	discovered := mgr.DiscoverSessions(ctx)
	var sessions []protocol.SessionSyncEntry
	for _, entry := range discovered {
		if strings.TrimSpace(entry.WorkDir) != "" && mgr.wasWorkDirActiveSinceScan(entry.Engine, entry.WorkDir, scanStartedAt, scanSeq) {
			continue
		}
		sessions = append(sessions, entry)
	}
	slots := ListAGYSlots()

	for i := range sessions {
		if !sessions[i].Sanitized {
			sessions[i] = sanitizeAndHashSyncEntry(sessions[i])
		}
	}
	for i := range slots {
		slots[i].AccountHint = protocol.RedactText(slots[i].AccountHint)
	}

	slotsHash := fingerprintAGYSlots(slots)
	currentHashes := make(map[string]string, len(sessions))
	entryHashes := make([]string, len(sessions))
	for i, entry := range sessions {
		entryHash := entry.CachedHash
		if entryHash == "" {
			entryHash = fingerprintSyncEntry(entry)
		}
		entryHashes[i] = entryHash
		currentHashes[syncSessionKey(entry)] = entryHash
	}

	s.mu.Lock()
	emitFn = s.emit
	emitErrFn = s.emitErr
	if (emitFn == nil && emitErrFn == nil) || (ctx != nil && ctx.Err() != nil) {
		s.mu.Unlock()
		return false
	}
	nowFn := s.nowFn
	if nowFn == nil {
		nowFn = time.Now
	}
	now := nowFn()
	fullInterval := s.fullSyncInterval
	if fullInterval <= 0 {
		fullInterval = defaultFullSyncInterval
	}

	isInitialFullSync := s.lastFullSyncAt.IsZero()
	isFullSync := isInitialFullSync || now.Sub(s.lastFullSyncAt) >= fullInterval
	var emitSessions []protocol.SessionSyncEntry
	var emitSlots []protocol.AGYSlotSummary
	var slotsChanged bool

	if isFullSync {
		if isInitialFullSync {
			emitSessions = sessions
		} else {
			// On periodic full-sync heartbeats, omit RecentEvents for unchanged sessions
			// so we neither burn WAN bandwidth nor re-send tail_seed events unnecessarily.
			emitSessions = make([]protocol.SessionSyncEntry, len(sessions))
			for i, entry := range sessions {
				if s.lastSessionHashes[syncSessionKey(entry)] == entryHashes[i] && len(entry.RecentEvents) > 0 {
					entry.RecentEvents = nil
				}
				emitSessions[i] = entry
			}
		}
		emitSlots = slots
	} else {
		for i, entry := range sessions {
			if s.lastSessionHashes[syncSessionKey(entry)] != entryHashes[i] {
				emitSessions = append(emitSessions, entry)
			}
		}
		slotsChanged = slotsHash != s.lastSlotsHash
		if slotsChanged {
			emitSlots = slots
		}
		if len(emitSessions) == 0 && !slotsChanged {
			s.lastSessionHashes = currentHashes
			s.mu.Unlock()
			return false
		}
	}
	s.mu.Unlock()

	payload := protocol.SessionSyncPayload{
		NodeID:   s.nodeID,
		Sessions: emitSessions,
		AGYSlots: emitSlots,
	}
	if emitErrFn != nil {
		if err := emitErrFn(payload); err != nil {
			return false
		}
	} else {
		emitFn(payload)
	}

	s.mu.Lock()
	s.lastSessionHashes = currentHashes
	s.lastSlotsHash = slotsHash
	if isFullSync {
		s.lastFullSyncAt = now
	}
	s.mu.Unlock()
	return true
}

func syncSessionKey(entry protocol.SessionSyncEntry) string {
	return string(entry.Engine) + "\x00" + entry.NativeID
}

func fingerprintSyncEntry(entry protocol.SessionSyncEntry) string {
	blob, _ := json.Marshal(entry)
	sum := sha256.Sum256(blob)
	return hex.EncodeToString(sum[:])
}

func fingerprintAGYSlots(slots []protocol.AGYSlotSummary) string {
	stableSlots := make([]slotFingerprint, 0, len(slots))
	for _, sl := range slots {
		stableSlots = append(stableSlots, slotFingerprint{
			Slot:            sl.Slot,
			HomeDir:         sl.HomeDir,
			GeminiDir:       sl.GeminiDir,
			RotationGroup:   sl.RotationGroup,
			LoggedIn:        sl.LoggedIn,
			AccountHint:     sl.AccountHint,
			AuthMethod:      sl.AuthMethod,
			HasAPIKey:       sl.HasAPIKey,
			GCPProject:      sl.GCPProject,
			GCPLocation:     sl.GCPLocation,
			ProxyConfigured: sl.ProxyConfigured,
			ProxyRedacted:   sl.ProxyRedacted,
			Quota:           sl.Quota,
		})
	}
	blob, _ := json.Marshal(stableSlots)
	sum := sha256.Sum256(blob)
	return hex.EncodeToString(sum[:])
}

type slotFingerprint struct {
	Slot            int                    `json:"slot"`
	HomeDir         string                 `json:"home_dir"`
	GeminiDir       string                 `json:"gemini_dir,omitempty"`
	RotationGroup   string                 `json:"rotation_group,omitempty"`
	LoggedIn        bool                   `json:"logged_in"`
	AccountHint     string                 `json:"account_hint"`
	AuthMethod      string                 `json:"auth_method,omitempty"`
	HasAPIKey       bool                   `json:"has_api_key,omitempty"`
	GCPProject      string                 `json:"gcp_project,omitempty"`
	GCPLocation     string                 `json:"gcp_location,omitempty"`
	ProxyConfigured bool                   `json:"proxy_configured,omitempty"`
	ProxyRedacted   string                 `json:"proxy_redacted,omitempty"`
	Quota           *protocol.AGYSlotQuota `json:"quota,omitempty"`
}

func fingerprintSyncState(nodeID string, sessions []protocol.SessionSyncEntry, slots []protocol.AGYSlotSummary) string {
	stableSlots := make([]slotFingerprint, 0, len(slots))
	for _, sl := range slots {
		stableSlots = append(stableSlots, slotFingerprint{
			Slot:            sl.Slot,
			HomeDir:         sl.HomeDir,
			GeminiDir:       sl.GeminiDir,
			RotationGroup:   sl.RotationGroup,
			LoggedIn:        sl.LoggedIn,
			AccountHint:     sl.AccountHint,
			AuthMethod:      sl.AuthMethod,
			HasAPIKey:       sl.HasAPIKey,
			GCPProject:      sl.GCPProject,
			GCPLocation:     sl.GCPLocation,
			ProxyConfigured: sl.ProxyConfigured,
			ProxyRedacted:   sl.ProxyRedacted,
			Quota:           sl.Quota,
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
