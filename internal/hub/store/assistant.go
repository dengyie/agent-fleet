package store

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"time"

	"github.com/dengyie/agent-fleet/internal/protocol"
	"github.com/google/uuid"
)

// AssistantMessageRecord represents a message in an assistant conversation session.
type AssistantMessageRecord struct {
	ID           string          `json:"id"`
	SessionID    string          `json:"session_id"`
	Role         string          `json:"role"`
	Content      string          `json:"content"`
	MetadataJSON json.RawMessage `json:"metadata,omitempty"`
	ToolCalls    json.RawMessage `json:"tool_calls,omitempty"`
	CreatedAt    time.Time       `json:"created_at"`
}

// MemoryRecord represents a scoped key-value memory entry for the assistant or workflows.
type MemoryRecord struct {
	ID        string    `json:"id"`
	Scope     string    `json:"scope"`
	ScopeID   string    `json:"scope_id,omitempty"`
	Key       string    `json:"key"`
	Content   string    `json:"content"`
	Tags      []string  `json:"tags,omitempty"`
	CreatedAt time.Time `json:"created_at"`
	UpdatedAt time.Time `json:"updated_at"`
}

// ScheduleRecord represents a recurring cron schedule row in schedules.
type ScheduleRecord struct {
	ID        string          `json:"id"`
	Name      string          `json:"name"`
	CronExpr  string          `json:"cron_expr"`
	Action    string          `json:"action"`
	Payload   json.RawMessage `json:"payload,omitempty"`
	NodeID    string          `json:"node_id,omitempty"`
	Enabled   bool            `json:"enabled"`
	LastRunAt *time.Time      `json:"last_run_at,omitempty"`
	NextRunAt *time.Time      `json:"next_run_at,omitempty"`
	CreatedAt time.Time       `json:"created_at"`
	UpdatedAt time.Time       `json:"updated_at"`
}

// SchedulePatch specifies optional fields to update on a schedule.
type SchedulePatch struct {
	Name      *string          `json:"name,omitempty"`
	CronExpr  *string          `json:"cron_expr,omitempty"`
	Action    *string          `json:"action,omitempty"`
	Payload   *json.RawMessage `json:"payload,omitempty"`
	NodeID    *string          `json:"node_id,omitempty"`
	Enabled   *bool            `json:"enabled,omitempty"`
	NextRunAt *time.Time       `json:"next_run_at,omitempty"`
}

// SettingRecord represents a hub setting entry in settings.
type SettingRecord struct {
	Key       string          `json:"key"`
	ValueJSON json.RawMessage `json:"value"`
	Encrypted bool            `json:"encrypted"`
	UpdatedAt time.Time       `json:"updated_at"`
}

// UsageRecord represents an LLM/token usage event in usage_ledger.
type UsageRecord struct {
	ID         string    `json:"id"`
	SessionID  string    `json:"session_id,omitempty"`
	NodeID     string    `json:"node_id,omitempty"`
	Provider   string    `json:"provider"`
	Model      string    `json:"model"`
	TokensIn   int64     `json:"tokens_in"`
	TokensOut  int64     `json:"tokens_out"`
	CostUSD    float64   `json:"cost_usd"`
	RecordedAt time.Time `json:"recorded_at"`
	TurnID     string    `json:"turn_id,omitempty"`
}

// AppendAssistantMessage appends a message to assistant_messages and touches the session's updated_at.
func (s *Store) AppendAssistantMessage(ctx context.Context, msg AssistantMessageRecord) (AssistantMessageRecord, error) {
	if strings.TrimSpace(msg.SessionID) == "" {
		return AssistantMessageRecord{}, errors.New("session_id must not be empty")
	}
	if strings.TrimSpace(msg.Role) == "" {
		return AssistantMessageRecord{}, errors.New("role must not be empty")
	}
	if msg.ID == "" {
		msg.ID = uuid.NewString()
	}
	if msg.CreatedAt.IsZero() {
		msg.CreatedAt = time.Now().UTC()
	} else {
		msg.CreatedAt = msg.CreatedAt.UTC()
	}

	tx, err := s.writer.BeginTx(ctx, nil)
	if err != nil {
		return AssistantMessageRecord{}, fmt.Errorf("begin append assistant message: %w", err)
	}
	defer func() {
		_ = tx.Rollback()
	}()

	ts := formatTime(msg.CreatedAt)
	if _, err := tx.ExecContext(ctx,
		`INSERT INTO assistant_messages (id, session_id, role, content, metadata_json, tool_calls_json, created_at)
		 VALUES (?, ?, ?, ?, ?, ?, ?)`,
		msg.ID, msg.SessionID, msg.Role, msg.Content, normalizeJSON(msg.MetadataJSON), normalizeJSONArray(msg.ToolCalls), ts,
	); err != nil {
		return AssistantMessageRecord{}, fmt.Errorf("insert assistant message: %w", err)
	}

	if _, err := tx.ExecContext(ctx,
		`UPDATE sessions SET updated_at = ? WHERE id = ? AND updated_at < ?`,
		ts, msg.SessionID, ts,
	); err != nil {
		return AssistantMessageRecord{}, fmt.Errorf("touch assistant session: %w", err)
	}

	if err := tx.Commit(); err != nil {
		return AssistantMessageRecord{}, fmt.Errorf("commit append assistant message: %w", err)
	}
	return msg, nil
}

// ListAssistantMessages returns up to limit most recent messages for sessionID in chronological order.
func (s *Store) ListAssistantMessages(ctx context.Context, sessionID string, limit int) ([]AssistantMessageRecord, error) {
	var (
		rows *sql.Rows
		err  error
	)
	if limit > 0 {
		rows, err = s.reader.QueryContext(ctx,
			`SELECT id, session_id, role, content, metadata_json, tool_calls_json, created_at
			 FROM (
			     SELECT rowid, id, session_id, role, content, metadata_json, tool_calls_json, created_at
			     FROM assistant_messages
			     WHERE session_id = ?
			     ORDER BY created_at DESC, rowid DESC
			     LIMIT ?
			 )
			 ORDER BY created_at ASC, rowid ASC`,
			sessionID, limit,
		)
	} else {
		rows, err = s.reader.QueryContext(ctx,
			`SELECT id, session_id, role, content, metadata_json, tool_calls_json, created_at
			 FROM assistant_messages
			 WHERE session_id = ?
			 ORDER BY created_at ASC, rowid ASC`,
			sessionID,
		)
	}
	if err != nil {
		return nil, fmt.Errorf("list assistant messages: %w", err)
	}
	defer rows.Close()

	var out []AssistantMessageRecord
	for rows.Next() {
		var (
			rec           AssistantMessageRecord
			metaJSON      string
			toolCallsJSON string
			createdAt     string
		)
		if err := rows.Scan(&rec.ID, &rec.SessionID, &rec.Role, &rec.Content, &metaJSON, &toolCallsJSON, &createdAt); err != nil {
			return nil, fmt.Errorf("scan assistant message: %w", err)
		}
		if metaJSON != "" {
			rec.MetadataJSON = json.RawMessage(metaJSON)
		}
		if toolCallsJSON != "" && toolCallsJSON != "[]" {
			rec.ToolCalls = json.RawMessage(toolCallsJSON)
		}
		rec.CreatedAt, err = parseTime(createdAt)
		if err != nil {
			return nil, err
		}
		out = append(out, rec)
	}
	if err := rows.Err(); err != nil {
		return nil, fmt.Errorf("iterate assistant messages: %w", err)
	}
	return out, nil
}

func normalizeJSONArray(raw json.RawMessage) string {
	if len(raw) == 0 {
		return "[]"
	}
	return string(raw)
}

// ListAssistantSessions lists sessions with source='assistant' ordered most-recently-updated first.
func (s *Store) ListAssistantSessions(ctx context.Context, limit int) ([]SessionRecord, error) {
	return s.ListSessions(ctx, SessionFilter{
		Source: protocol.SourceAssistant,
		Limit:  limit,
	})
}

// UpsertMemory inserts or updates a memory entry keyed by (scope, scope_id, key).
func (s *Store) UpsertMemory(ctx context.Context, mem MemoryRecord) (MemoryRecord, error) {
	if strings.TrimSpace(mem.Key) == "" {
		return MemoryRecord{}, errors.New("memory key must not be empty")
	}
	now := time.Now().UTC()
	if mem.ID == "" {
		mem.ID = uuid.NewString()
	}
	if mem.Scope == "" {
		mem.Scope = "global"
	}
	if mem.CreatedAt.IsZero() {
		mem.CreatedAt = now
	} else {
		mem.CreatedAt = mem.CreatedAt.UTC()
	}
	if mem.UpdatedAt.IsZero() {
		mem.UpdatedAt = now
	} else {
		mem.UpdatedAt = mem.UpdatedAt.UTC()
	}

	tagsJSON, err := marshalStringSlice(mem.Tags)
	if err != nil {
		return MemoryRecord{}, fmt.Errorf("marshal memory tags: %w", err)
	}

	var createdAtStr string
	err = s.writer.QueryRowContext(ctx,
		`INSERT INTO memories (id, scope, scope_id, key, content, tags_json, created_at, updated_at)
		 VALUES (?, ?, ?, ?, ?, ?, ?, ?)
		 ON CONFLICT(scope, scope_id, key) DO UPDATE SET
		     content = excluded.content,
		     tags_json = excluded.tags_json,
		     updated_at = excluded.updated_at
		 RETURNING id, created_at`,
		mem.ID, mem.Scope, mem.ScopeID, mem.Key, mem.Content, tagsJSON,
		formatTime(mem.CreatedAt), formatTime(mem.UpdatedAt),
	).Scan(&mem.ID, &createdAtStr)
	if err != nil {
		return MemoryRecord{}, fmt.Errorf("upsert memory: %w", err)
	}
	if mem.CreatedAt, err = parseTime(createdAtStr); err != nil {
		return MemoryRecord{}, err
	}
	return mem, nil
}

// ListMemories returns memories filtered optionally by scope, scopeID, and a substring query.
func (s *Store) ListMemories(ctx context.Context, scope, scopeID, query string) ([]MemoryRecord, error) {
	var clauses []string
	var args []any

	if scope != "" {
		clauses = append(clauses, "scope = ?")
		args = append(args, scope)
	}
	if scopeID != "" {
		clauses = append(clauses, "scope_id = ?")
		args = append(args, scopeID)
	}
	if q := strings.TrimSpace(query); q != "" {
		pat := "%" + escapeLike(strings.ToLower(q)) + "%"
		clauses = append(clauses, `(LOWER(key) LIKE ? ESCAPE '\' OR LOWER(content) LIKE ? ESCAPE '\' OR LOWER(tags_json) LIKE ? ESCAPE '\')`)
		args = append(args, pat, pat, pat)
	}

	sqlQuery := `SELECT id, scope, scope_id, key, content, tags_json, created_at, updated_at FROM memories`
	if len(clauses) > 0 {
		sqlQuery += " WHERE " + strings.Join(clauses, " AND ")
	}
	sqlQuery += " ORDER BY updated_at DESC, key ASC"

	rows, err := s.reader.QueryContext(ctx, sqlQuery, args...)
	if err != nil {
		return nil, fmt.Errorf("list memories: %w", err)
	}
	defer rows.Close()

	var out []MemoryRecord
	for rows.Next() {
		var (
			mem       MemoryRecord
			tagsJSON  string
			createdAt string
			updatedAt string
		)
		if err := rows.Scan(&mem.ID, &mem.Scope, &mem.ScopeID, &mem.Key, &mem.Content, &tagsJSON, &createdAt, &updatedAt); err != nil {
			return nil, fmt.Errorf("scan memory: %w", err)
		}
		if mem.Tags, err = unmarshalStringSlice(tagsJSON); err != nil {
			return nil, fmt.Errorf("unmarshal memory tags: %w", err)
		}
		if mem.CreatedAt, err = parseTime(createdAt); err != nil {
			return nil, err
		}
		if mem.UpdatedAt, err = parseTime(updatedAt); err != nil {
			return nil, err
		}
		out = append(out, mem)
	}
	if err := rows.Err(); err != nil {
		return nil, fmt.Errorf("iterate memories: %w", err)
	}
	return out, nil
}

// UpdateMemory atomically updates an existing memory row by ID, preserving the
// original row if the target (scope, scope_id, key) conflicts with another entry.
func (s *Store) UpdateMemory(ctx context.Context, id string, mem MemoryRecord) (MemoryRecord, error) {
	if strings.TrimSpace(id) == "" {
		return MemoryRecord{}, ErrNotFound
	}
	if strings.TrimSpace(mem.Key) == "" {
		return MemoryRecord{}, errors.New("memory key must not be empty")
	}
	if mem.Scope == "" {
		mem.Scope = "global"
	}
	now := time.Now().UTC()
	if mem.UpdatedAt.IsZero() {
		mem.UpdatedAt = now
	} else {
		mem.UpdatedAt = mem.UpdatedAt.UTC()
	}

	tagsJSON, err := marshalStringSlice(mem.Tags)
	if err != nil {
		return MemoryRecord{}, fmt.Errorf("marshal memory tags: %w", err)
	}

	tx, err := s.writer.BeginTx(ctx, nil)
	if err != nil {
		return MemoryRecord{}, fmt.Errorf("begin update memory: %w", err)
	}
	defer func() {
		_ = tx.Rollback()
	}()

	var createdAtStr string
	if err := tx.QueryRowContext(ctx, `SELECT created_at FROM memories WHERE id = ?`, id).Scan(&createdAtStr); err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return MemoryRecord{}, ErrNotFound
		}
		return MemoryRecord{}, fmt.Errorf("lookup memory: %w", err)
	}

	var conflictID string
	dupErr := tx.QueryRowContext(ctx,
		`SELECT id FROM memories WHERE scope = ? AND scope_id = ? AND key = ? AND id <> ?`,
		mem.Scope, mem.ScopeID, mem.Key, id,
	).Scan(&conflictID)
	if dupErr == nil {
		return MemoryRecord{}, fmt.Errorf("%w: memory with same scope, scope_id, and key already exists", ErrConflict)
	} else if !errors.Is(dupErr, sql.ErrNoRows) {
		return MemoryRecord{}, fmt.Errorf("check memory uniqueness: %w", dupErr)
	}

	if _, err := tx.ExecContext(ctx,
		`UPDATE memories
		 SET scope = ?, scope_id = ?, key = ?, content = ?, tags_json = ?, updated_at = ?
		 WHERE id = ?`,
		mem.Scope, mem.ScopeID, mem.Key, mem.Content, tagsJSON, formatTime(mem.UpdatedAt), id,
	); err != nil {
		if isUniqueConstraintErr(err) {
			return MemoryRecord{}, fmt.Errorf("%w: memory with same scope, scope_id, and key already exists", ErrConflict)
		}
		return MemoryRecord{}, fmt.Errorf("update memory: %w", err)
	}

	if err := tx.Commit(); err != nil {
		return MemoryRecord{}, fmt.Errorf("commit update memory: %w", err)
	}

	mem.ID = id
	if parsed, parseErr := parseTime(createdAtStr); parseErr == nil {
		mem.CreatedAt = parsed
	}
	return mem, nil
}

// DeleteMemory deletes a memory entry by ID.
func (s *Store) DeleteMemory(ctx context.Context, id string) error {
	res, err := s.writer.ExecContext(ctx, `DELETE FROM memories WHERE id = ?`, id)
	if err != nil {
		return fmt.Errorf("delete memory: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return fmt.Errorf("delete memory rows: %w", err)
	}
	if n == 0 {
		return ErrNotFound
	}
	return nil
}

// CreateSchedule inserts a new recurring schedule record.
func (s *Store) CreateSchedule(ctx context.Context, sch ScheduleRecord) (ScheduleRecord, error) {
	if strings.TrimSpace(sch.Name) == "" {
		return ScheduleRecord{}, errors.New("schedule name must not be empty")
	}
	if strings.TrimSpace(sch.CronExpr) == "" {
		return ScheduleRecord{}, errors.New("schedule cron_expr must not be empty")
	}
	if strings.TrimSpace(sch.Action) == "" {
		return ScheduleRecord{}, errors.New("schedule action must not be empty")
	}

	now := time.Now().UTC()
	if sch.ID == "" {
		sch.ID = uuid.NewString()
	}
	if sch.CreatedAt.IsZero() {
		sch.CreatedAt = now
	} else {
		sch.CreatedAt = sch.CreatedAt.UTC()
	}
	if sch.UpdatedAt.IsZero() {
		sch.UpdatedAt = sch.CreatedAt
	} else {
		sch.UpdatedAt = sch.UpdatedAt.UTC()
	}

	enabled := 0
	if sch.Enabled {
		enabled = 1
	}

	_, err := s.writer.ExecContext(ctx,
		`INSERT INTO schedules (
		     id, name, cron_expr, action, payload_json, node_id, enabled, last_run_at, next_run_at, created_at, updated_at
		 ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
		sch.ID, sch.Name, sch.CronExpr, sch.Action, normalizeJSON(sch.Payload),
		nullString(sch.NodeID), enabled, formatNullTime(sch.LastRunAt), formatNullTime(sch.NextRunAt),
		formatTime(sch.CreatedAt), formatTime(sch.UpdatedAt),
	)
	if err != nil {
		if isUniqueConstraintErr(err) {
			return ScheduleRecord{}, fmt.Errorf("%w: schedule name %q already exists", ErrConflict, sch.Name)
		}
		return ScheduleRecord{}, fmt.Errorf("create schedule: %w", err)
	}
	return sch, nil
}

// ListSchedules returns all schedules ordered by created_at ascending.
func (s *Store) ListSchedules(ctx context.Context) ([]ScheduleRecord, error) {
	rows, err := s.reader.QueryContext(ctx,
		`SELECT id, name, cron_expr, action, payload_json, node_id, enabled, last_run_at, next_run_at, created_at, updated_at
		 FROM schedules
		 ORDER BY created_at ASC, name ASC`,
	)
	if err != nil {
		return nil, fmt.Errorf("list schedules: %w", err)
	}
	defer rows.Close()

	var out []ScheduleRecord
	for rows.Next() {
		sch, err := scanSchedule(rows)
		if err != nil {
			return nil, fmt.Errorf("scan schedule: %w", err)
		}
		out = append(out, sch)
	}
	if err := rows.Err(); err != nil {
		return nil, fmt.Errorf("iterate schedules: %w", err)
	}
	return out, nil
}

// GetSchedule fetches a schedule by ID.
func (s *Store) GetSchedule(ctx context.Context, id string) (ScheduleRecord, error) {
	row := s.reader.QueryRowContext(ctx,
		`SELECT id, name, cron_expr, action, payload_json, node_id, enabled, last_run_at, next_run_at, created_at, updated_at
		 FROM schedules WHERE id = ?`, id,
	)
	sch, err := scanSchedule(row)
	if err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return ScheduleRecord{}, ErrNotFound
		}
		return ScheduleRecord{}, fmt.Errorf("get schedule: %w", err)
	}
	return sch, nil
}

// UpdateSchedule applies non-nil patch fields to an existing schedule.
func (s *Store) UpdateSchedule(ctx context.Context, id string, patch SchedulePatch) error {
	var sets []string
	var args []any

	if patch.Name != nil {
		sets = append(sets, "name = ?")
		args = append(args, *patch.Name)
	}
	if patch.CronExpr != nil {
		sets = append(sets, "cron_expr = ?")
		args = append(args, *patch.CronExpr)
	}
	if patch.Action != nil {
		sets = append(sets, "action = ?")
		args = append(args, *patch.Action)
	}
	if patch.Payload != nil {
		sets = append(sets, "payload_json = ?")
		args = append(args, normalizeJSON(*patch.Payload))
	}
	if patch.NodeID != nil {
		sets = append(sets, "node_id = ?")
		args = append(args, nullString(*patch.NodeID))
	}
	if patch.Enabled != nil {
		enabled := 0
		if *patch.Enabled {
			enabled = 1
		}
		sets = append(sets, "enabled = ?")
		args = append(args, enabled)
	}
	if patch.NextRunAt != nil {
		sets = append(sets, "next_run_at = ?")
		args = append(args, formatNullTime(patch.NextRunAt))
	}

	sets = append(sets, "updated_at = ?")
	args = append(args, formatTime(time.Now().UTC()), id)

	query := "UPDATE schedules SET " + strings.Join(sets, ", ") + " WHERE id = ?"
	res, err := s.writer.ExecContext(ctx, query, args...)
	if err != nil {
		if isUniqueConstraintErr(err) {
			return fmt.Errorf("%w: duplicate schedule name", ErrConflict)
		}
		return fmt.Errorf("update schedule: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return fmt.Errorf("update schedule rows: %w", err)
	}
	if n == 0 {
		return ErrNotFound
	}
	return nil
}

// DeleteSchedule deletes a schedule by ID.
func (s *Store) DeleteSchedule(ctx context.Context, id string) error {
	res, err := s.writer.ExecContext(ctx, `DELETE FROM schedules WHERE id = ?`, id)
	if err != nil {
		return fmt.Errorf("delete schedule: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return fmt.Errorf("delete schedule rows: %w", err)
	}
	if n == 0 {
		return ErrNotFound
	}
	return nil
}

// ListDueSchedules returns enabled schedules whose next_run_at is at or before now.
func (s *Store) ListDueSchedules(ctx context.Context, now time.Time) ([]ScheduleRecord, error) {
	rows, err := s.reader.QueryContext(ctx,
		`SELECT id, name, cron_expr, action, payload_json, node_id, enabled, last_run_at, next_run_at, created_at, updated_at
		 FROM schedules
		 WHERE enabled = 1 AND next_run_at IS NOT NULL AND next_run_at != '' AND next_run_at <= ?
		 ORDER BY next_run_at ASC`,
		formatTime(now),
	)
	if err != nil {
		return nil, fmt.Errorf("list due schedules: %w", err)
	}
	defer rows.Close()

	var out []ScheduleRecord
	for rows.Next() {
		sch, err := scanSchedule(rows)
		if err != nil {
			return nil, fmt.Errorf("scan due schedule: %w", err)
		}
		out = append(out, sch)
	}
	if err := rows.Err(); err != nil {
		return nil, fmt.Errorf("iterate due schedules: %w", err)
	}
	return out, nil
}

// MarkScheduleRun updates last_run_at and next_run_at after a schedule executes.
func (s *Store) MarkScheduleRun(ctx context.Context, id string, lastRun time.Time, nextRun *time.Time) error {
	now := formatTime(time.Now().UTC())
	res, err := s.writer.ExecContext(ctx,
		`UPDATE schedules
		 SET last_run_at = ?,
		     next_run_at = ?,
		     updated_at = ?
		 WHERE id = ?`,
		formatTime(lastRun), formatNullTime(nextRun), now, id,
	)
	if err != nil {
		return fmt.Errorf("mark schedule run: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return fmt.Errorf("mark schedule run rows: %w", err)
	}
	if n == 0 {
		return ErrNotFound
	}
	return nil
}

// SetSetting inserts or updates a setting record by key.
func (s *Store) SetSetting(ctx context.Context, key string, valueJSON json.RawMessage, encrypted bool) error {
	if strings.TrimSpace(key) == "" {
		return errors.New("setting key must not be empty")
	}
	enc := 0
	if encrypted {
		enc = 1
	}
	_, err := s.writer.ExecContext(ctx,
		`INSERT INTO settings (key, value_json, encrypted, updated_at)
		 VALUES (?, ?, ?, ?)
		 ON CONFLICT(key) DO UPDATE SET
		     value_json = excluded.value_json,
		     encrypted = excluded.encrypted,
		     updated_at = excluded.updated_at`,
		key, normalizeJSON(valueJSON), enc, formatTime(time.Now().UTC()),
	)
	if err != nil {
		return fmt.Errorf("set setting: %w", err)
	}
	return nil
}

// GetSetting fetches a setting record by key.
func (s *Store) GetSetting(ctx context.Context, key string) (SettingRecord, error) {
	var (
		rec       SettingRecord
		valueJSON string
		encrypted int
		updatedAt string
	)
	err := s.reader.QueryRowContext(ctx,
		`SELECT key, value_json, encrypted, updated_at FROM settings WHERE key = ?`, key,
	).Scan(&rec.Key, &valueJSON, &encrypted, &updatedAt)
	if err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return SettingRecord{}, ErrNotFound
		}
		return SettingRecord{}, fmt.Errorf("get setting: %w", err)
	}
	rec.Encrypted = encrypted != 0
	if valueJSON != "" {
		rec.ValueJSON = json.RawMessage(valueJSON)
	}
	if rec.UpdatedAt, err = parseTime(updatedAt); err != nil {
		return SettingRecord{}, err
	}
	return rec, nil
}

// RecordUsage appends a token and cost record to usage_ledger.
func (s *Store) RecordUsage(ctx context.Context, rec UsageRecord) error {
	if rec.ID == "" {
		rec.ID = uuid.NewString()
	}
	if rec.RecordedAt.IsZero() {
		rec.RecordedAt = time.Now().UTC()
	} else {
		rec.RecordedAt = rec.RecordedAt.UTC()
	}

	_, err := s.writer.ExecContext(ctx,
		`INSERT INTO usage_ledger (
		     id, session_id, node_id, provider, model, tokens_in, tokens_out, cost_usd, recorded_at, turn_id
		 ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
		rec.ID, nullString(rec.SessionID), nullString(rec.NodeID),
		rec.Provider, rec.Model, rec.TokensIn, rec.TokensOut, rec.CostUSD, formatTime(rec.RecordedAt), nullString(rec.TurnID),
	)
	if err != nil {
		return fmt.Errorf("record usage: %w", err)
	}
	return nil
}

func scanSchedule(row interface{ Scan(...any) error }) (ScheduleRecord, error) {
	var (
		sch         ScheduleRecord
		payloadJSON string
		nodeID      sql.NullString
		enabled     int
		lastRunAt   sql.NullString
		nextRunAt   sql.NullString
		createdAt   string
		updatedAt   string
	)
	if err := row.Scan(
		&sch.ID, &sch.Name, &sch.CronExpr, &sch.Action, &payloadJSON, &nodeID,
		&enabled, &lastRunAt, &nextRunAt, &createdAt, &updatedAt,
	); err != nil {
		return ScheduleRecord{}, err
	}
	sch.NodeID = nodeID.String
	sch.Enabled = enabled != 0
	if payloadJSON != "" {
		sch.Payload = json.RawMessage(payloadJSON)
	}
	var err error
	if sch.LastRunAt, err = parseNullTime(lastRunAt); err != nil {
		return ScheduleRecord{}, err
	}
	if sch.NextRunAt, err = parseNullTime(nextRunAt); err != nil {
		return ScheduleRecord{}, err
	}
	if sch.CreatedAt, err = parseTime(createdAt); err != nil {
		return ScheduleRecord{}, err
	}
	if sch.UpdatedAt, err = parseTime(updatedAt); err != nil {
		return ScheduleRecord{}, err
	}
	return sch, nil
}

func escapeLike(s string) string {
	s = strings.ReplaceAll(s, `\`, `\\`)
	s = strings.ReplaceAll(s, `%`, `\%`)
	s = strings.ReplaceAll(s, `_`, `\_`)
	return s
}
