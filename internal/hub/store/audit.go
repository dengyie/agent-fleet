package store

import (
	"context"
	"database/sql"
	"encoding/json"
	"fmt"
	"strings"
	"time"
)

type AuditEntry struct {
	ID         int64           `json:"id"`
	ActorID    string          `json:"actor_id,omitempty"`
	ActorName  string          `json:"actor_name,omitempty"`
	Action     string          `json:"action"`
	TargetType string          `json:"target_type,omitempty"`
	TargetID   string          `json:"target_id,omitempty"`
	Detail     json.RawMessage `json:"detail,omitempty"`
	RemoteAddr string          `json:"remote_addr,omitempty"`
	CreatedAt  time.Time       `json:"created_at"`
}

type AuditLogFilter struct {
	Action     string
	ActorName  string
	TargetType string
	TargetID   string
	Query      string
	Limit      int
	Offset     int
}

func escapeLikePattern(s string) string {
	r := strings.NewReplacer(`\`, `\\`, `%`, `\%`, `_`, `\_`)
	return r.Replace(s)
}

func (s *Store) AppendAudit(ctx context.Context, entry AuditEntry) error {
	if entry.CreatedAt.IsZero() {
		entry.CreatedAt = time.Now().UTC()
	}
	_, err := s.writer.ExecContext(ctx,
		`INSERT INTO audit_log (actor_id, actor_name, action, target_type, target_id, detail_json, remote_addr, created_at)
		 VALUES (?, ?, ?, ?, ?, ?, ?, ?)`,
		nullString(entry.ActorID), entry.ActorName, entry.Action, entry.TargetType,
		entry.TargetID, normalizeJSON(entry.Detail), entry.RemoteAddr, formatTime(entry.CreatedAt),
	)
	if err != nil {
		return fmt.Errorf("append audit log: %w", err)
	}
	s.auditFacetsMu.Lock()
	s.auditFacetsAt = time.Time{}
	s.auditFacetsMu.Unlock()
	return nil
}

func (s *Store) ListAuditLogs(ctx context.Context, filter AuditLogFilter) ([]AuditEntry, int, error) {
	limit := filter.Limit
	if limit <= 0 {
		limit = 50
	}
	if limit > 200 {
		limit = 200
	}
	offset := filter.Offset
	if offset < 0 {
		offset = 0
	}

	var clauses []string
	var args []any

	if action := strings.TrimSpace(filter.Action); action != "" {
		if strings.HasSuffix(action, "*") {
			prefix := strings.TrimSuffix(action, "*")
			clauses = append(clauses, `action LIKE ? ESCAPE '\'`)
			args = append(args, escapeLikePattern(prefix)+"%")
		} else {
			clauses = append(clauses, `action = ?`)
			args = append(args, action)
		}
	}
	if actor := strings.TrimSpace(filter.ActorName); actor != "" {
		clauses = append(clauses, `actor_name = ?`)
		args = append(args, actor)
	}
	if targetType := strings.TrimSpace(filter.TargetType); targetType != "" {
		clauses = append(clauses, `target_type = ?`)
		args = append(args, targetType)
	}
	if targetID := strings.TrimSpace(filter.TargetID); targetID != "" {
		clauses = append(clauses, `target_id = ?`)
		args = append(args, targetID)
	}
	if q := strings.TrimSpace(filter.Query); q != "" {
		pat := "%" + strings.ToLower(escapeLikePattern(q)) + "%"
		clauses = append(clauses, `(LOWER(action) LIKE ? ESCAPE '\' OR LOWER(actor_name) LIKE ? ESCAPE '\' OR LOWER(target_type) LIKE ? ESCAPE '\' OR LOWER(target_id) LIKE ? ESCAPE '\' OR LOWER(detail_json) LIKE ? ESCAPE '\')`)
		args = append(args, pat, pat, pat, pat, pat)
	}

	whereSQL := ""
	if len(clauses) > 0 {
		whereSQL = " WHERE " + strings.Join(clauses, " AND ")
	}

	var total int
	if err := s.reader.QueryRowContext(ctx, `SELECT COUNT(*) FROM audit_log`+whereSQL, args...).Scan(&total); err != nil {
		return nil, 0, fmt.Errorf("count audit logs: %w", err)
	}

	queryArgs := append(append([]any{}, args...), limit, offset)
	rows, err := s.reader.QueryContext(ctx,
		`SELECT id, actor_id, actor_name, action, target_type, target_id, detail_json, remote_addr, created_at
		 FROM audit_log`+whereSQL+` ORDER BY id DESC LIMIT ? OFFSET ?`,
		queryArgs...,
	)
	if err != nil {
		return nil, 0, fmt.Errorf("list audit logs: %w", err)
	}
	defer func() { _ = rows.Close() }()

	entries := make([]AuditEntry, 0)
	for rows.Next() {
		var (
			e         AuditEntry
			actorID   sql.NullString
			detailRaw string
			createdAt string
		)
		if err := rows.Scan(
			&e.ID, &actorID, &e.ActorName, &e.Action, &e.TargetType,
			&e.TargetID, &detailRaw, &e.RemoteAddr, &createdAt,
		); err != nil {
			return nil, 0, fmt.Errorf("scan audit log: %w", err)
		}
		e.ActorID = actorID.String
		if detailRaw != "" {
			e.Detail = json.RawMessage(detailRaw)
		} else {
			e.Detail = json.RawMessage("{}")
		}
		parsedAt, err := parseTime(createdAt)
		if err != nil {
			return nil, 0, fmt.Errorf("parse audit log created_at: %w", err)
		}
		e.CreatedAt = parsedAt
		entries = append(entries, e)
	}
	if err := rows.Err(); err != nil {
		return nil, 0, fmt.Errorf("iterate audit logs: %w", err)
	}
	return entries, total, nil
}

type AuditFacets struct {
	Actions     []string `json:"actions"`
	TargetTypes []string `json:"target_types"`
	Actors      []string `json:"actors"`
}

func (s *Store) distinctAuditColumn(ctx context.Context, column string) ([]string, error) {
	switch column {
	case "action", "target_type", "actor_name":
	default:
		return nil, fmt.Errorf("unsupported audit facet column: %q", column)
	}
	query := fmt.Sprintf(
		`SELECT DISTINCT %s FROM audit_log WHERE %s != '' ORDER BY %s ASC LIMIT 100`,
		column, column, column,
	)
	rows, err := s.reader.QueryContext(ctx, query)
	if err != nil {
		return nil, fmt.Errorf("list audit facets (%s): %w", column, err)
	}
	defer func() { _ = rows.Close() }()

	values := make([]string, 0)
	for rows.Next() {
		var v string
		if err := rows.Scan(&v); err != nil {
			return nil, fmt.Errorf("scan audit facet (%s): %w", column, err)
		}
		if v != "" {
			values = append(values, v)
		}
	}
	if err := rows.Err(); err != nil {
		return nil, fmt.Errorf("iterate audit facets (%s): %w", column, err)
	}
	return values, nil
}

const auditFacetsCacheTTL = 30 * time.Second

func cloneAuditFacets(f AuditFacets) AuditFacets {
	return AuditFacets{
		Actions:     append([]string(nil), f.Actions...),
		TargetTypes: append([]string(nil), f.TargetTypes...),
		Actors:      append([]string(nil), f.Actors...),
	}
}

func (s *Store) ListAuditFacets(ctx context.Context) (AuditFacets, error) {
	now := time.Now()
	s.auditFacetsMu.RLock()
	if !s.auditFacetsAt.IsZero() && now.Sub(s.auditFacetsAt) < auditFacetsCacheTTL {
		cached := cloneAuditFacets(s.auditFacets)
		s.auditFacetsMu.RUnlock()
		return cached, nil
	}
	s.auditFacetsMu.RUnlock()

	actions, err := s.distinctAuditColumn(ctx, "action")
	if err != nil {
		return AuditFacets{}, err
	}
	targetTypes, err := s.distinctAuditColumn(ctx, "target_type")
	if err != nil {
		return AuditFacets{}, err
	}
	actors, err := s.distinctAuditColumn(ctx, "actor_name")
	if err != nil {
		return AuditFacets{}, err
	}
	res := AuditFacets{
		Actions:     actions,
		TargetTypes: targetTypes,
		Actors:      actors,
	}
	s.auditFacetsMu.Lock()
	s.auditFacets = cloneAuditFacets(res)
	s.auditFacetsAt = time.Now()
	s.auditFacetsMu.Unlock()
	return res, nil
}
