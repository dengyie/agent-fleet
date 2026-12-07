package agents

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"sync"
	"time"

	"github.com/dengyie/agent-fleet/internal/protocol"
)

const defaultSyncInterval = 10 * time.Second

// Syncer periodically polls local session discovery and AGY slot status, emitting redacted deltas.
type Syncer struct {
	manager  *Manager
	nodeID   string
	emit     func(protocol.SessionSyncPayload)
	interval time.Duration

	mu       sync.Mutex
	lastHash string
}

// NewSyncer constructs a Syncer polling every 10s by default.
func NewSyncer(manager *Manager, nodeID string, emit func(protocol.SessionSyncPayload)) *Syncer {
	return &Syncer{
		manager:  manager,
		nodeID:   nodeID,
		emit:     emit,
		interval: defaultSyncInterval,
	}
}

// SetInterval overrides the polling interval (primarily for tests); non-positive values restore 10s.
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
			sessions[i].RecentEvents[j].Payload = protocol.RedactJSON(sessions[i].RecentEvents[j].Payload)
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
	Slot        int    `json:"slot"`
	HomeDir     string `json:"home_dir"`
	LoggedIn    bool   `json:"logged_in"`
	AccountHint string `json:"account_hint"`
}

func fingerprintSyncState(nodeID string, sessions []protocol.SessionSyncEntry, slots []protocol.AGYSlotSummary) string {
	stableSlots := make([]slotFingerprint, 0, len(slots))
	for _, sl := range slots {
		stableSlots = append(stableSlots, slotFingerprint{
			Slot:        sl.Slot,
			HomeDir:     sl.HomeDir,
			LoggedIn:    sl.LoggedIn,
			AccountHint: sl.AccountHint,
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
