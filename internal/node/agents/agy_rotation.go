package agents

import (
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"unicode/utf8"

	"github.com/dengyie/agent-fleet/internal/protocol"
)

const (
	// DefaultAGYRotationGroup is the default rotation group assigned to isolated AGY slots 1..10
	// unless explicitly reassigned or opted out.
	DefaultAGYRotationGroup = "default"

	agyRotationGroupsFileName = "rotation-groups.json"
	agyMaxRotationGroupRunes  = 24
)

var agyRotationMu sync.Mutex

func agyRotationGroupsPath() string {
	return filepath.Join(AGYSlotsRoot(), agyRotationGroupsFileName)
}

// LoadRotationGroups loads the effective slot-to-group assignments from disk,
// defaulting unconfigured isolated slots (1..10) to DefaultAGYRotationGroup
// while respecting explicit opt-outs ("").
func LoadRotationGroups() map[int]string {
	agyRotationMu.Lock()
	defer agyRotationMu.Unlock()
	return loadRotationGroupsLocked()
}

func loadRawRotationGroupsLocked() map[int]string {
	rawOut := make(map[int]string)
	data, err := os.ReadFile(agyRotationGroupsPath())
	if err != nil {
		return rawOut
	}
	var raw map[string]string
	if err := json.Unmarshal(data, &raw); err != nil {
		return rawOut
	}
	for k, v := range raw {
		slot, err := strconv.Atoi(strings.TrimSpace(k))
		if err != nil || slot < agyMinSlot || slot > agyMaxSlot {
			continue
		}
		rawOut[slot] = strings.TrimSpace(v)
	}
	return rawOut
}

func saveRawRotationGroupsLocked(raw map[int]string) error {
	serializable := make(map[string]string, len(raw))
	for slot, group := range raw {
		if slot >= agyMinSlot && slot <= agyMaxSlot {
			serializable[strconv.Itoa(slot)] = strings.TrimSpace(group)
		}
	}
	data, err := json.MarshalIndent(serializable, "", "  ")
	if err != nil {
		return fmt.Errorf("marshal rotation groups: %w", err)
	}
	data = append(data, '\n')
	return writePrivateAtomicFile(agyRotationGroupsPath(), data)
}

func loadRotationGroupsLocked() map[int]string {
	raw := loadRawRotationGroupsLocked()
	out := make(map[int]string, agyMaxSlot)
	for slot := agyMinSlot; slot <= agyMaxSlot; slot++ {
		if val, exists := raw[slot]; exists {
			if val != "" {
				out[slot] = val
			}
		} else {
			out[slot] = DefaultAGYRotationGroup
		}
	}
	return out
}

// SetSlotRotationGroup assigns an AGY slot (1..10) to a rotation group name (max 24 runes).
func SetSlotRotationGroup(slot int, group string) error {
	if slot < agyMinSlot || slot > agyMaxSlot {
		return fmt.Errorf("agy account slot %d out of range [%d, %d]", slot, agyMinSlot, agyMaxSlot)
	}
	trimmed := strings.TrimSpace(group)
	if trimmed == "" {
		return errors.New("rotation group name must not be empty")
	}
	if strings.ContainsAny(trimmed, "\r\n\x00") {
		return errors.New("rotation group name must not contain control characters")
	}
	if utf8.RuneCountInString(trimmed) > agyMaxRotationGroupRunes {
		return fmt.Errorf("rotation group name %q exceeds %d characters", trimmed, agyMaxRotationGroupRunes)
	}

	agyRotationMu.Lock()
	defer agyRotationMu.Unlock()

	raw := loadRawRotationGroupsLocked()
	raw[slot] = trimmed
	return saveRawRotationGroupsLocked(raw)
}

// ClearSlotRotationGroup marks the given AGY slot (1..10) as explicitly opted out of rotation.
func ClearSlotRotationGroup(slot int) error {
	if slot < agyMinSlot || slot > agyMaxSlot {
		return fmt.Errorf("agy account slot %d out of range [%d, %d]", slot, agyMinSlot, agyMaxSlot)
	}

	agyRotationMu.Lock()
	defer agyRotationMu.Unlock()

	raw := loadRawRotationGroupsLocked()
	raw[slot] = ""
	return saveRawRotationGroupsLocked(raw)
}

func targetAGYModelFamily(model string) string {
	lower := strings.ToLower(strings.TrimSpace(model))
	if strings.Contains(lower, "claude") ||
		strings.Contains(lower, "opus") ||
		strings.Contains(lower, "sonnet") ||
		strings.Contains(lower, "gpt") {
		return "claude"
	}
	return "gemini"
}

type agySlotCandidate struct {
	slot      int
	minPct    int
	pct5h     int
	pctWeekly int
}

// SelectBestAGYSlot selects the healthiest logged-in AGY slot belonging to `group`
// (or any logged-in slot if `group` is empty) for `model`, excluding any slot in `exclude`.
func SelectBestAGYSlot(group string, model string, exclude ...int) (int, error) {
	trimmedGroup := strings.TrimSpace(group)
	family := targetAGYModelFamily(model)

	excluded := make(map[int]bool, len(exclude))
	for _, s := range exclude {
		excluded[s] = true
	}

	slots := ListAGYSlots()
	var healthy []agySlotCandidate
	var unprobed []int

	for _, s := range slots {
		if s.Slot < agyMinSlot || !s.LoggedIn || excluded[s.Slot] {
			continue
		}
		if trimmedGroup != "" && s.RotationGroup != trimmedGroup {
			continue
		}

		if s.Quota == nil {
			unprobed = append(unprobed, s.Slot)
			continue
		}

		switch s.Quota.Status {
		case "ineligible", "unsupported_region", "auth_failed":
			continue
		case "ok":
			minPct, pct5h, pctWeekly, hasFamilyBucket := scoreAGYQuotaForFamily(s.Quota, family)
			if !hasFamilyBucket {
				unprobed = append(unprobed, s.Slot)
				continue
			}
			if minPct <= 0 {
				continue
			}
			healthy = append(healthy, agySlotCandidate{
				slot:      s.Slot,
				minPct:    minPct,
				pct5h:     pct5h,
				pctWeekly: pctWeekly,
			})
		default:
			// Transient probe errors ("error", etc.) are skipped in favor of healthy or unprobed slots.
			continue
		}
	}

	if len(healthy) > 0 {
		best := healthy[0]
		for _, c := range healthy[1:] {
			if c.minPct > best.minPct ||
				(c.minPct == best.minPct && c.pct5h > best.pct5h) ||
				(c.minPct == best.minPct && c.pct5h == best.pct5h && c.pctWeekly > best.pctWeekly) ||
				(c.minPct == best.minPct && c.pct5h == best.pct5h && c.pctWeekly == best.pctWeekly && c.slot < best.slot) {
				best = c
			}
		}
		return best.slot, nil
	}

	if len(unprobed) > 0 {
		return unprobed[0], nil
	}

	if trimmedGroup != "" {
		return 0, fmt.Errorf("no healthy logged-in AGY slot available in group %q", trimmedGroup)
	}
	return 0, errors.New("no healthy logged-in AGY slot available")
}

func scoreAGYQuotaForFamily(q *protocol.AGYSlotQuota, family string) (minPct, pct5h, pctWeekly int, ok bool) {
	var b5h, bWeekly *protocol.AGYQuotaBucket
	if family == "claude" {
		b5h = q.Claude5h
		bWeekly = q.ClaudeWeekly
	} else {
		b5h = q.Gemini5h
		bWeekly = q.GeminiWeekly
	}

	if b5h == nil && bWeekly == nil {
		return 0, 0, 0, false
	}
	if b5h != nil && bWeekly != nil {
		min := b5h.Pct
		if bWeekly.Pct < min {
			min = bWeekly.Pct
		}
		return min, b5h.Pct, bWeekly.Pct, true
	}
	if b5h != nil {
		return b5h.Pct, b5h.Pct, b5h.Pct, true
	}
	return bWeekly.Pct, bWeekly.Pct, bWeekly.Pct, true
}
