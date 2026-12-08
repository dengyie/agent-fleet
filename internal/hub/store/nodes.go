package store

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"time"

	"github.com/dengyie/agent-fleet/internal/protocol"
	"github.com/google/uuid"
)

type EnrollTokenRecord struct {
	ID         string     `json:"id"`
	TokenHash  string     `json:"-"`
	Label      string     `json:"label"`
	CreatedBy  string     `json:"created_by,omitempty"`
	ExpiresAt  time.Time  `json:"expires_at"`
	ConsumedAt *time.Time `json:"consumed_at,omitempty"`
	CreatedAt  time.Time  `json:"created_at"`
}

type NodeRecord struct {
	ID         string                 `json:"id"`
	Name       string                 `json:"name"`
	PublicKey  string                 `json:"public_key"`
	Status     string                 `json:"status"`
	Telemetry  protocol.NodeTelemetry `json:"telemetry"`
	LastSeenAt *time.Time             `json:"last_seen_at,omitempty"`
	CreatedAt  time.Time              `json:"created_at"`
	UpdatedAt  time.Time              `json:"updated_at"`
}

func (s *Store) CreateEnrollToken(ctx context.Context, tokenHash, label, createdBy string, expiresAt time.Time) (EnrollTokenRecord, error) {
	now := time.Now().UTC()
	rec := EnrollTokenRecord{
		ID:        uuid.NewString(),
		TokenHash: tokenHash,
		Label:     label,
		CreatedBy: createdBy,
		ExpiresAt: expiresAt.UTC(),
		CreatedAt: now,
	}

	_, err := s.writer.ExecContext(ctx,
		`INSERT INTO enroll_tokens (id, token_hash, label, created_by, expires_at, consumed_at, created_at)
		 VALUES (?, ?, ?, ?, ?, NULL, ?)`,
		rec.ID, rec.TokenHash, rec.Label, nullString(rec.CreatedBy), formatTime(rec.ExpiresAt), formatTime(rec.CreatedAt),
	)
	if err != nil {
		if isUniqueConstraintErr(err) {
			return EnrollTokenRecord{}, fmt.Errorf("%w: duplicate enroll token", ErrConflict)
		}
		return EnrollTokenRecord{}, fmt.Errorf("create enroll token: %w", err)
	}
	return rec, nil
}

func (s *Store) ConsumeEnrollToken(ctx context.Context, tokenHash string, now time.Time) (EnrollTokenRecord, error) {
	ts := formatTime(now)
	var (
		rec        EnrollTokenRecord
		createdBy  sql.NullString
		expiresAt  string
		consumedAt sql.NullString
		createdAt  string
	)
	err := s.writer.QueryRowContext(ctx,
		`UPDATE enroll_tokens
		 SET consumed_at = ?
		 WHERE token_hash = ? AND consumed_at IS NULL AND expires_at > ?
		 RETURNING id, token_hash, label, created_by, expires_at, consumed_at, created_at`,
		ts, tokenHash, ts,
	).Scan(&rec.ID, &rec.TokenHash, &rec.Label, &createdBy, &expiresAt, &consumedAt, &createdAt)
	if err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return EnrollTokenRecord{}, ErrEnrollTokenInvalid
		}
		return EnrollTokenRecord{}, fmt.Errorf("consume enroll token: %w", err)
	}
	rec.CreatedBy = createdBy.String
	if rec.ExpiresAt, err = parseTime(expiresAt); err != nil {
		return EnrollTokenRecord{}, err
	}
	if rec.ConsumedAt, err = parseNullTime(consumedAt); err != nil {
		return EnrollTokenRecord{}, err
	}
	if rec.CreatedAt, err = parseTime(createdAt); err != nil {
		return EnrollTokenRecord{}, err
	}
	return rec, nil
}

func (s *Store) UpsertNode(ctx context.Context, node NodeRecord) (NodeRecord, error) {
	now := time.Now().UTC()
	if node.ID == "" {
		node.ID = uuid.NewString()
	}
	if node.Status == "" {
		node.Status = "offline"
	}
	if node.CreatedAt.IsZero() {
		node.CreatedAt = now
	}
	if node.UpdatedAt.IsZero() {
		node.UpdatedAt = now
	}

	telemetryBytes, err := json.Marshal(node.Telemetry)
	if err != nil {
		return NodeRecord{}, fmt.Errorf("marshal node telemetry: %w", err)
	}

	_, err = s.writer.ExecContext(ctx,
		`INSERT INTO nodes (id, name, public_key, status, telemetry_json, last_seen_at, created_at, updated_at)
		 VALUES (?, ?, ?, ?, ?, ?, ?, ?)
		 ON CONFLICT(id) DO UPDATE SET
		     name = excluded.name,
		     public_key = excluded.public_key,
		     status = excluded.status,
		     telemetry_json = excluded.telemetry_json,
		     last_seen_at = COALESCE(excluded.last_seen_at, nodes.last_seen_at),
		     updated_at = excluded.updated_at`,
		node.ID, node.Name, node.PublicKey, node.Status, string(telemetryBytes),
		formatNullTime(node.LastSeenAt), formatTime(node.CreatedAt), formatTime(node.UpdatedAt),
	)
	if err != nil {
		if isUniqueConstraintErr(err) {
			return NodeRecord{}, fmt.Errorf("%w: node name %q already exists", ErrConflict, node.Name)
		}
		return NodeRecord{}, fmt.Errorf("upsert node: %w", err)
	}
	return node, nil
}

func scanNode(row interface{ Scan(...any) error }) (NodeRecord, error) {
	var (
		n             NodeRecord
		telemetryJSON string
		lastSeenAt    sql.NullString
		createdAt     string
		updatedAt     string
	)
	if err := row.Scan(&n.ID, &n.Name, &n.PublicKey, &n.Status, &telemetryJSON, &lastSeenAt, &createdAt, &updatedAt); err != nil {
		return NodeRecord{}, err
	}
	if telemetryJSON != "" {
		if err := json.Unmarshal([]byte(telemetryJSON), &n.Telemetry); err != nil {
			return NodeRecord{}, fmt.Errorf("unmarshal node telemetry: %w", err)
		}
	}
	var err error
	if n.LastSeenAt, err = parseNullTime(lastSeenAt); err != nil {
		return NodeRecord{}, err
	}
	if n.CreatedAt, err = parseTime(createdAt); err != nil {
		return NodeRecord{}, err
	}
	if n.UpdatedAt, err = parseTime(updatedAt); err != nil {
		return NodeRecord{}, err
	}
	return n, nil
}

func (s *Store) GetNode(ctx context.Context, id string) (NodeRecord, error) {
	row := s.reader.QueryRowContext(ctx,
		`SELECT id, name, public_key, status, telemetry_json, last_seen_at, created_at, updated_at
		 FROM nodes WHERE id = ?`, id,
	)
	n, err := scanNode(row)
	if err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return NodeRecord{}, ErrNotFound
		}
		return NodeRecord{}, fmt.Errorf("get node: %w", err)
	}
	return n, nil
}

func (s *Store) GetNodeByName(ctx context.Context, name string) (NodeRecord, error) {
	row := s.reader.QueryRowContext(ctx,
		`SELECT id, name, public_key, status, telemetry_json, last_seen_at, created_at, updated_at
		 FROM nodes WHERE name = ?`, name,
	)
	n, err := scanNode(row)
	if err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return NodeRecord{}, ErrNotFound
		}
		return NodeRecord{}, fmt.Errorf("get node by name: %w", err)
	}
	return n, nil
}

func (s *Store) ListNodes(ctx context.Context) ([]NodeRecord, error) {
	rows, err := s.reader.QueryContext(ctx,
		`SELECT id, name, public_key, status, telemetry_json, last_seen_at, created_at, updated_at
		 FROM nodes ORDER BY name ASC`,
	)
	if err != nil {
		return nil, fmt.Errorf("list nodes: %w", err)
	}
	defer rows.Close()

	var out []NodeRecord
	for rows.Next() {
		n, err := scanNode(rows)
		if err != nil {
			return nil, fmt.Errorf("scan node: %w", err)
		}
		out = append(out, n)
	}
	if err := rows.Err(); err != nil {
		return nil, fmt.Errorf("iterate nodes: %w", err)
	}
	return out, nil
}

func (s *Store) DeleteNode(ctx context.Context, id string) error {
	res, err := s.writer.ExecContext(ctx, `DELETE FROM nodes WHERE id = ?`, id)
	if err != nil {
		return fmt.Errorf("delete node: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return fmt.Errorf("delete node rows: %w", err)
	}
	if n == 0 {
		return ErrNotFound
	}
	return nil
}

func (s *Store) UpdateNodeHeartbeat(ctx context.Context, id, status string, telemetry protocol.NodeTelemetry, seenAt time.Time) error {
	if status == "" {
		status = "online"
	}
	if seenAt.IsZero() {
		seenAt = time.Now().UTC()
	}
	telemetryBytes, err := json.Marshal(telemetry)
	if err != nil {
		return fmt.Errorf("marshal telemetry: %w", err)
	}
	ts := formatTime(seenAt)
	res, err := s.writer.ExecContext(ctx,
		`UPDATE nodes SET status = ?, telemetry_json = ?, last_seen_at = ?, updated_at = ? WHERE id = ?`,
		status, string(telemetryBytes), ts, ts, id,
	)
	if err != nil {
		return fmt.Errorf("update node heartbeat: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return fmt.Errorf("update node heartbeat rows: %w", err)
	}
	if n == 0 {
		return ErrNotFound
	}
	return nil
}

func (s *Store) SetNodeStatus(ctx context.Context, id, status string) error {
	now := formatTime(time.Now().UTC())
	res, err := s.writer.ExecContext(ctx,
		`UPDATE nodes SET status = ?, updated_at = ? WHERE id = ?`,
		status, now, id,
	)
	if err != nil {
		return fmt.Errorf("set node status: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return fmt.Errorf("set node status rows: %w", err)
	}
	if n == 0 {
		return ErrNotFound
	}
	return nil
}

// MarkStaleNodesOffline transitions online nodes that are neither in activeNodeIDs nor seen
// since cutoff to offline, returning each transitioned record with its pre-update LastSeenAt.
func (s *Store) MarkStaleNodesOffline(ctx context.Context, activeNodeIDs []string, cutoff time.Time) ([]NodeRecord, error) {
	cutoff = cutoff.UTC()
	activeSet := make(map[string]bool, len(activeNodeIDs))
	for _, id := range activeNodeIDs {
		if id != "" {
			activeSet[id] = true
		}
	}

	tx, err := s.writer.BeginTx(ctx, nil)
	if err != nil {
		return nil, fmt.Errorf("begin mark stale nodes offline: %w", err)
	}
	defer func() {
		_ = tx.Rollback()
	}()

	rows, err := tx.QueryContext(ctx,
		`SELECT id, name, public_key, status, telemetry_json, last_seen_at, created_at, updated_at
		 FROM nodes WHERE status = 'online'`,
	)
	if err != nil {
		return nil, fmt.Errorf("query online nodes: %w", err)
	}

	var candidates []NodeRecord
	for rows.Next() {
		n, err := scanNode(rows)
		if err != nil {
			_ = rows.Close()
			return nil, fmt.Errorf("scan online node: %w", err)
		}
		if activeSet[n.ID] {
			continue
		}
		if n.LastSeenAt == nil || n.LastSeenAt.Before(cutoff) {
			candidates = append(candidates, n)
		}
	}
	if err := rows.Err(); err != nil {
		_ = rows.Close()
		return nil, fmt.Errorf("iterate online nodes: %w", err)
	}
	if err := rows.Close(); err != nil {
		return nil, fmt.Errorf("close online nodes rows: %w", err)
	}

	now := time.Now().UTC()
	nowStr := formatTime(now)
	transitioned := make([]NodeRecord, 0, len(candidates))
	for _, n := range candidates {
		res, err := tx.ExecContext(ctx,
			`UPDATE nodes SET status = 'offline', updated_at = ? WHERE id = ? AND status = 'online'`,
			nowStr, n.ID,
		)
		if err != nil {
			return nil, fmt.Errorf("mark node %s offline: %w", n.ID, err)
		}
		affected, err := res.RowsAffected()
		if err != nil {
			return nil, fmt.Errorf("mark node %s offline rows: %w", n.ID, err)
		}
		if affected > 0 {
			n.Status = "offline"
			n.UpdatedAt = now
			transitioned = append(transitioned, n)
		}
	}

	if err := tx.Commit(); err != nil {
		return nil, fmt.Errorf("commit mark stale nodes offline: %w", err)
	}
	return transitioned, nil
}
