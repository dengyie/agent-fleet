package store

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"github.com/dengyie/agent-fleet/internal/protocol"
	"strings"
)

func persistSessionObservation(ctx context.Context, tx *sql.Tx, id string, entry DiscoveredSessionInput) error {
	if len(entry.ClientVersion) > 160 {
		return errors.New("invalid client version length")
	}
	if entry.StartedAt != nil && entry.EndedAt != nil && entry.EndedAt.Before(*entry.StartedAt) {
		return errors.New("invalid native lifecycle")
	}
	var raw string
	var existingStart, existingEnd sql.NullString
	if err := tx.QueryRowContext(ctx, `SELECT evidence_json,native_started_at,native_ended_at FROM sessions WHERE id=?`, id).Scan(&raw, &existingStart, &existingEnd); err != nil {
		return err
	}
	var prior protocol.SessionMetadataEvidence
	if err := json.Unmarshal([]byte(raw), &prior); err != nil {
		return errors.New("invalid stored observation evidence")
	}
	start, end := entry.StartedAt, entry.EndedAt
	if start == nil {
		var err error
		start, err = parseNullTime(existingStart)
		if err != nil {
			return err
		}
	}
	if end == nil {
		var err error
		end, err = parseNullTime(existingEnd)
		if err != nil {
			return err
		}
	}
	if start != nil && end != nil && end.Before(*start) {
		return errors.New("invalid merged native lifecycle")
	}
	incoming := entry.Evidence
	// Missing fields from old nodes preserve earlier observations; unknown evidence
	// never creates a runtime capability or changes session/account ownership.
	pairs := [][2]*string{{&prior.Title, &incoming.Title}, {&prior.Project, &incoming.Project}, {&prior.Model, &incoming.Model}, {&prior.Mode, &incoming.Mode}, {&prior.Effort, &incoming.Effort}, {&prior.AccountSlot, &incoming.AccountSlot}, {&prior.RotationGroup, &incoming.RotationGroup}, {&prior.ClientVersion, &incoming.ClientVersion}, {&prior.StartedAt, &incoming.StartedAt}, {&prior.EndedAt, &incoming.EndedAt}, {&prior.Capabilities, &incoming.Capabilities}, {&prior.UpdatedAt, &incoming.UpdatedAt}}
	for _, pair := range pairs {
		if *pair[1] != "" && *pair[1] != "unknown" {
			*pair[0] = *pair[1]
		}
	}
	prior = protocol.NormalizeSessionMetadataEvidence(prior)
	evidence, _ := json.Marshal(prior)
	quality := entry.CaptureQuality
	switch quality {
	case "bounded_recent", "bounded_summary", "partial", "unsupported", "unavailable", "exact":
	case "", "unknown":
		quality = ""
	default:
		quality = "partial"
	}
	_, err := tx.ExecContext(ctx, `UPDATE sessions SET client_version=COALESCE(NULLIF(?,''),client_version), native_started_at=COALESCE(?,native_started_at),native_ended_at=COALESCE(?,native_ended_at),evidence_json=?,capture_quality=COALESCE(NULLIF(?,''),capture_quality) WHERE id=?`, strings.TrimSpace(entry.ClientVersion), formatNullTime(entry.StartedAt), formatNullTime(entry.EndedAt), string(evidence), quality, id)
	return err
}
