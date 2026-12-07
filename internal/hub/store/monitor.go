package store

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"time"

	"github.com/google/uuid"
)

// ServiceRecord represents a monitored service endpoint attached to a node.
type ServiceRecord struct {
	ID            string          `json:"id"`
	NodeID        string          `json:"node_id"`
	Name          string          `json:"name"`
	Kind          string          `json:"kind"`
	Target        string          `json:"target"`
	Status        string          `json:"status"`
	MetaJSON      json.RawMessage `json:"meta,omitempty"`
	LastCheckedAt *time.Time      `json:"last_checked_at,omitempty"`
	CreatedAt     time.Time       `json:"created_at"`
	UpdatedAt     time.Time       `json:"updated_at"`
}

// IncidentRecord represents a monitoring incident opened or resolved for a service/node.
type IncidentRecord struct {
	ID         string     `json:"id"`
	ServiceID  string     `json:"service_id,omitempty"`
	NodeID     string     `json:"node_id,omitempty"`
	Severity   string     `json:"severity"`
	Title      string     `json:"title"`
	Summary    string     `json:"summary,omitempty"`
	Status     string     `json:"status"`
	OpenedAt   time.Time  `json:"opened_at"`
	ResolvedAt *time.Time `json:"resolved_at,omitempty"`
}

// UpsertService inserts or updates a monitored service keyed by ID (or by (node_id, name) when ID is empty).
func (s *Store) UpsertService(ctx context.Context, rec ServiceRecord) (ServiceRecord, error) {
	if strings.TrimSpace(rec.NodeID) == "" {
		return ServiceRecord{}, errors.New("service node_id must not be empty")
	}
	if strings.TrimSpace(rec.Name) == "" {
		return ServiceRecord{}, errors.New("service name must not be empty")
	}
	if strings.TrimSpace(rec.Target) == "" {
		return ServiceRecord{}, errors.New("service target must not be empty")
	}

	now := time.Now().UTC()
	if rec.Kind == "" {
		rec.Kind = "http"
	}
	if rec.Status == "" {
		rec.Status = "unknown"
	}
	if rec.CreatedAt.IsZero() {
		rec.CreatedAt = now
	} else {
		rec.CreatedAt = rec.CreatedAt.UTC()
	}
	if rec.UpdatedAt.IsZero() {
		rec.UpdatedAt = now
	} else {
		rec.UpdatedAt = rec.UpdatedAt.UTC()
	}

	tx, err := s.writer.BeginTx(ctx, nil)
	if err != nil {
		return ServiceRecord{}, fmt.Errorf("begin upsert service: %w", err)
	}
	defer func() {
		_ = tx.Rollback()
	}()

	if rec.ID == "" {
		var existingID, existingCreated string
		lookupErr := tx.QueryRowContext(ctx,
			`SELECT id, created_at FROM services WHERE node_id = ? AND name = ?`,
			rec.NodeID, rec.Name,
		).Scan(&existingID, &existingCreated)
		if lookupErr == nil {
			rec.ID = existingID
			if parsed, parseErr := parseTime(existingCreated); parseErr == nil {
				rec.CreatedAt = parsed
			}
		} else if !errors.Is(lookupErr, sql.ErrNoRows) {
			return ServiceRecord{}, fmt.Errorf("lookup service by node and name: %w", lookupErr)
		} else {
			rec.ID = uuid.NewString()
		}
	}

	var persistedCreated string
	err = tx.QueryRowContext(ctx,
		`INSERT INTO services (
		     id, node_id, name, kind, target, status, meta_json, last_checked_at, created_at, updated_at
		 ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
		 ON CONFLICT(id) DO UPDATE SET
		     node_id = excluded.node_id,
		     name = excluded.name,
		     kind = excluded.kind,
		     target = excluded.target,
		     status = excluded.status,
		     meta_json = excluded.meta_json,
		     last_checked_at = COALESCE(excluded.last_checked_at, services.last_checked_at),
		     updated_at = excluded.updated_at
		 RETURNING created_at`,
		rec.ID, rec.NodeID, rec.Name, rec.Kind, rec.Target, rec.Status,
		normalizeJSON(rec.MetaJSON), formatNullTime(rec.LastCheckedAt),
		formatTime(rec.CreatedAt), formatTime(rec.UpdatedAt),
	).Scan(&persistedCreated)
	if err != nil {
		if isUniqueConstraintErr(err) {
			return ServiceRecord{}, fmt.Errorf("%w: service %q already exists on node %q", ErrConflict, rec.Name, rec.NodeID)
		}
		return ServiceRecord{}, fmt.Errorf("upsert service: %w", err)
	}
	if rec.CreatedAt, err = parseTime(persistedCreated); err != nil {
		return ServiceRecord{}, err
	}
	if len(rec.MetaJSON) == 0 {
		rec.MetaJSON = json.RawMessage("{}")
	}

	if err := tx.Commit(); err != nil {
		return ServiceRecord{}, fmt.Errorf("commit upsert service: %w", err)
	}
	return rec, nil
}

// ListServices returns monitored services optionally filtered by nodeID.
func (s *Store) ListServices(ctx context.Context, nodeID string) ([]ServiceRecord, error) {
	query := `SELECT id, node_id, name, kind, target, status, meta_json, last_checked_at, created_at, updated_at
	          FROM services`
	var args []any
	if nodeID != "" {
		query += " WHERE node_id = ?"
		args = append(args, nodeID)
	}
	query += " ORDER BY node_id ASC, name ASC"

	rows, err := s.reader.QueryContext(ctx, query, args...)
	if err != nil {
		return nil, fmt.Errorf("list services: %w", err)
	}
	defer rows.Close()

	out := []ServiceRecord{}
	for rows.Next() {
		rec, err := scanService(rows)
		if err != nil {
			return nil, fmt.Errorf("scan service: %w", err)
		}
		out = append(out, rec)
	}
	if err := rows.Err(); err != nil {
		return nil, fmt.Errorf("iterate services: %w", err)
	}
	return out, nil
}

// GetService fetches a monitored service by ID.
func (s *Store) GetService(ctx context.Context, id string) (ServiceRecord, error) {
	row := s.reader.QueryRowContext(ctx,
		`SELECT id, node_id, name, kind, target, status, meta_json, last_checked_at, created_at, updated_at
		 FROM services WHERE id = ?`, id,
	)
	rec, err := scanService(row)
	if err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return ServiceRecord{}, ErrNotFound
		}
		return ServiceRecord{}, fmt.Errorf("get service: %w", err)
	}
	return rec, nil
}

// UpdateServiceHealth updates the health status, optional metadata, and last_checked_at timestamp of a service.
func (s *Store) UpdateServiceHealth(ctx context.Context, id, status string, metaJSON json.RawMessage, checkedAt time.Time) error {
	if strings.TrimSpace(status) == "" {
		return errors.New("service status must not be empty")
	}
	if checkedAt.IsZero() {
		checkedAt = time.Now().UTC()
	} else {
		checkedAt = checkedAt.UTC()
	}

	metaStr := string(metaJSON)
	checkedStr := formatTime(checkedAt)
	nowStr := formatTime(time.Now().UTC())

	res, err := s.writer.ExecContext(ctx,
		`UPDATE services
		 SET status = ?,
		     meta_json = CASE WHEN ? != '' THEN ? ELSE meta_json END,
		     last_checked_at = ?,
		     updated_at = ?
		 WHERE id = ?`,
		status, metaStr, metaStr, checkedStr, nowStr, id,
	)
	if err != nil {
		return fmt.Errorf("update service health: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return fmt.Errorf("update service health rows: %w", err)
	}
	if n == 0 {
		return ErrNotFound
	}
	return nil
}

// DeleteService deletes a monitored service by ID.
func (s *Store) DeleteService(ctx context.Context, id string) error {
	res, err := s.writer.ExecContext(ctx, `DELETE FROM services WHERE id = ?`, id)
	if err != nil {
		return fmt.Errorf("delete service: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return fmt.Errorf("delete service rows: %w", err)
	}
	if n == 0 {
		return ErrNotFound
	}
	return nil
}

// CreateIncident inserts a new monitoring incident record.
func (s *Store) CreateIncident(ctx context.Context, rec IncidentRecord) (IncidentRecord, error) {
	if strings.TrimSpace(rec.Title) == "" {
		return IncidentRecord{}, errors.New("incident title must not be empty")
	}
	if rec.ID == "" {
		rec.ID = uuid.NewString()
	}
	if rec.Severity == "" {
		rec.Severity = "warning"
	}
	if rec.Status == "" {
		rec.Status = "open"
	}
	if rec.OpenedAt.IsZero() {
		rec.OpenedAt = time.Now().UTC()
	} else {
		rec.OpenedAt = rec.OpenedAt.UTC()
	}

	_, err := s.writer.ExecContext(ctx,
		`INSERT INTO incidents (
		     id, service_id, node_id, severity, title, summary, status, opened_at, resolved_at
		 ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)`,
		rec.ID, nullString(rec.ServiceID), nullString(rec.NodeID),
		rec.Severity, rec.Title, rec.Summary, rec.Status,
		formatTime(rec.OpenedAt), formatNullTime(rec.ResolvedAt),
	)
	if err != nil {
		return IncidentRecord{}, fmt.Errorf("create incident: %w", err)
	}
	return rec, nil
}

// FindOpenIncidentByService returns the latest open incident for serviceID, or ErrNotFound if none is open.
func (s *Store) FindOpenIncidentByService(ctx context.Context, serviceID string) (IncidentRecord, error) {
	row := s.reader.QueryRowContext(ctx,
		`SELECT id, service_id, node_id, severity, title, summary, status, opened_at, resolved_at
		 FROM incidents
		 WHERE service_id = ? AND status = 'open'
		 ORDER BY opened_at DESC, rowid DESC
		 LIMIT 1`,
		serviceID,
	)
	rec, err := scanIncident(row)
	if err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return IncidentRecord{}, ErrNotFound
		}
		return IncidentRecord{}, fmt.Errorf("find open incident by service: %w", err)
	}
	return rec, nil
}

// ListIncidents returns incidents optionally filtered by status, ordered most recently opened first.
func (s *Store) ListIncidents(ctx context.Context, status string, limit int) ([]IncidentRecord, error) {
	query := `SELECT id, service_id, node_id, severity, title, summary, status, opened_at, resolved_at
	          FROM incidents`
	var args []any
	if status != "" {
		query += " WHERE status = ?"
		args = append(args, status)
	}
	query += " ORDER BY opened_at DESC, rowid DESC"
	if limit > 0 {
		query += " LIMIT ?"
		args = append(args, limit)
	}

	rows, err := s.reader.QueryContext(ctx, query, args...)
	if err != nil {
		return nil, fmt.Errorf("list incidents: %w", err)
	}
	defer rows.Close()

	out := []IncidentRecord{}
	for rows.Next() {
		rec, err := scanIncident(rows)
		if err != nil {
			return nil, fmt.Errorf("scan incident: %w", err)
		}
		out = append(out, rec)
	}
	if err := rows.Err(); err != nil {
		return nil, fmt.Errorf("iterate incidents: %w", err)
	}
	return out, nil
}

// ResolveIncident marks an incident as resolved with the provided resolvedAt timestamp.
func (s *Store) ResolveIncident(ctx context.Context, id string, resolvedAt time.Time) error {
	if resolvedAt.IsZero() {
		resolvedAt = time.Now().UTC()
	} else {
		resolvedAt = resolvedAt.UTC()
	}
	res, err := s.writer.ExecContext(ctx,
		`UPDATE incidents
		 SET status = 'resolved',
		     resolved_at = ?
		 WHERE id = ?`,
		formatTime(resolvedAt), id,
	)
	if err != nil {
		return fmt.Errorf("resolve incident: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return fmt.Errorf("resolve incident rows: %w", err)
	}
	if n == 0 {
		return ErrNotFound
	}
	return nil
}

func scanService(row interface{ Scan(...any) error }) (ServiceRecord, error) {
	var (
		rec           ServiceRecord
		metaJSON      string
		lastCheckedAt sql.NullString
		createdAt     string
		updatedAt     string
	)
	if err := row.Scan(
		&rec.ID, &rec.NodeID, &rec.Name, &rec.Kind, &rec.Target,
		&rec.Status, &metaJSON, &lastCheckedAt, &createdAt, &updatedAt,
	); err != nil {
		return ServiceRecord{}, err
	}
	if metaJSON != "" {
		rec.MetaJSON = json.RawMessage(metaJSON)
	}
	var err error
	if rec.LastCheckedAt, err = parseNullTime(lastCheckedAt); err != nil {
		return ServiceRecord{}, err
	}
	if rec.CreatedAt, err = parseTime(createdAt); err != nil {
		return ServiceRecord{}, err
	}
	if rec.UpdatedAt, err = parseTime(updatedAt); err != nil {
		return ServiceRecord{}, err
	}
	return rec, nil
}

func scanIncident(row interface{ Scan(...any) error }) (IncidentRecord, error) {
	var (
		rec        IncidentRecord
		serviceID  sql.NullString
		nodeID     sql.NullString
		openedAt   string
		resolvedAt sql.NullString
	)
	if err := row.Scan(
		&rec.ID, &serviceID, &nodeID, &rec.Severity, &rec.Title,
		&rec.Summary, &rec.Status, &openedAt, &resolvedAt,
	); err != nil {
		return IncidentRecord{}, err
	}
	rec.ServiceID = serviceID.String
	rec.NodeID = nodeID.String
	var err error
	if rec.OpenedAt, err = parseTime(openedAt); err != nil {
		return IncidentRecord{}, err
	}
	if rec.ResolvedAt, err = parseNullTime(resolvedAt); err != nil {
		return IncidentRecord{}, err
	}
	return rec, nil
}
