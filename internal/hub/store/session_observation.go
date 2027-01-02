package store

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"strings"
	"time"

	"github.com/dengyie/agent-fleet/internal/protocol"
)

type mergedSessionObservation struct {
	clientVersion  string
	startedAt      *time.Time
	endedAt        *time.Time
	evidence       protocol.SessionMetadataEvidence
	evidenceJSON   string
	captureQuality string
}

func mergeSessionObservation(existing SessionRecord, entry DiscoveredSessionInput) (mergedSessionObservation, error) {
	if len(entry.ClientVersion) > 160 {
		return mergedSessionObservation{}, errors.New("invalid client version length")
	}
	if entry.StartedAt != nil && entry.EndedAt != nil && entry.EndedAt.Before(*entry.StartedAt) {
		return mergedSessionObservation{}, errors.New("invalid native lifecycle")
	}
	start, end := entry.StartedAt, entry.EndedAt
	if start == nil {
		start = existing.StartedAt
	}
	if end == nil {
		end = existing.EndedAt
	}
	if start != nil && end != nil && end.Before(*start) {
		return mergedSessionObservation{}, errors.New("invalid merged native lifecycle")
	}
	prior := existing.Evidence
	incoming := entry.Evidence
	// Missing fields from old nodes preserve earlier observations; unknown evidence
	// never creates a runtime capability or changes session/account ownership.
	pairs := [][2]*string{
		{&prior.Title, &incoming.Title},
		{&prior.Project, &incoming.Project},
		{&prior.Model, &incoming.Model},
		{&prior.Mode, &incoming.Mode},
		{&prior.Effort, &incoming.Effort},
		{&prior.AccountSlot, &incoming.AccountSlot},
		{&prior.RotationGroup, &incoming.RotationGroup},
		{&prior.ClientVersion, &incoming.ClientVersion},
		{&prior.StartedAt, &incoming.StartedAt},
		{&prior.EndedAt, &incoming.EndedAt},
		{&prior.Capabilities, &incoming.Capabilities},
		{&prior.UpdatedAt, &incoming.UpdatedAt},
	}
	for _, pair := range pairs {
		if *pair[1] != "" && *pair[1] != "unknown" {
			*pair[0] = *pair[1]
		}
	}
	prior = protocol.NormalizeSessionMetadataEvidence(prior)
	evidenceBytes, _ := json.Marshal(prior)

	quality := entry.CaptureQuality
	switch quality {
	case "bounded_recent", "bounded_summary", "partial", "unsupported", "unavailable", "exact":
	case "", "unknown":
		quality = ""
	default:
		quality = "partial"
	}
	nextQuality := existing.CaptureQuality
	if quality != "" {
		nextQuality = quality
	}

	nextClientVersion := existing.ClientVersion
	if cv := strings.TrimSpace(entry.ClientVersion); cv != "" {
		nextClientVersion = cv
	}

	return mergedSessionObservation{
		clientVersion:  nextClientVersion,
		startedAt:      start,
		endedAt:        end,
		evidence:       prior,
		evidenceJSON:   string(evidenceBytes),
		captureQuality: nextQuality,
	}, nil
}

func persistSessionObservation(ctx context.Context, tx *sql.Tx, id string, entry DiscoveredSessionInput) error {
	if len(entry.ClientVersion) > 160 {
		return errors.New("invalid client version length")
	}
	if entry.StartedAt != nil && entry.EndedAt != nil && entry.EndedAt.Before(*entry.StartedAt) {
		return errors.New("invalid native lifecycle")
	}
	var raw string
	var existingStart, existingEnd sql.NullString
	var existingCV, existingQuality string
	if err := tx.QueryRowContext(ctx, `SELECT evidence_json,native_started_at,native_ended_at,client_version,capture_quality FROM sessions WHERE id=?`, id).Scan(&raw, &existingStart, &existingEnd, &existingCV, &existingQuality); err != nil {
		return err
	}
	var prior protocol.SessionMetadataEvidence
	if err := json.Unmarshal([]byte(raw), &prior); err != nil {
		return errors.New("invalid stored observation evidence")
	}
	start, err := parseNullTime(existingStart)
	if err != nil {
		return err
	}
	end, err := parseNullTime(existingEnd)
	if err != nil {
		return err
	}
	obs, err := mergeSessionObservation(SessionRecord{
		ClientVersion:  existingCV,
		StartedAt:      start,
		EndedAt:        end,
		Evidence:       prior,
		CaptureQuality: existingQuality,
	}, entry)
	if err != nil {
		return err
	}
	_, err = tx.ExecContext(ctx, `UPDATE sessions SET client_version=?, native_started_at=?, native_ended_at=?, evidence_json=?, capture_quality=? WHERE id=?`,
		obs.clientVersion, formatNullTime(obs.startedAt), formatNullTime(obs.endedAt), obs.evidenceJSON, obs.captureQuality, id)
	return err
}
