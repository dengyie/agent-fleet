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

type TurnResultRecord struct {
	ID              string          `json:"id"`
	SessionID       string          `json:"session_id"`
	CommandID       string          `json:"command_id,omitempty"`
	TurnIndex       int             `json:"turn_index"`
	Status          string          `json:"status"`
	Summary         string          `json:"summary"`
	DiffStatJSON    json.RawMessage `json:"diff_stat,omitempty"`
	DiffPatch       string          `json:"diff_patch,omitempty"`
	TokensIn        int64           `json:"tokens_in"`
	TokensOut       int64           `json:"tokens_out"`
	CostUSD         float64         `json:"cost_usd"`
	NativeTurnID    string          `json:"native_turn_id,omitempty"`
	Model           string          `json:"model,omitempty"`
	AccountSlot     int             `json:"account_slot,omitempty"`
	CaptureState    string          `json:"capture_state,omitempty"`
	PlanJSON        json.RawMessage `json:"plan_json,omitempty"`
	TestSummaryJSON json.RawMessage `json:"test_summary_json,omitempty"`
	SubagentsJSON   json.RawMessage `json:"subagents_json,omitempty"`
	CreatedAt       time.Time       `json:"created_at"`
}

const turnResultSelectColumns = `id, session_id, command_id, turn_index, status, summary,
	diff_stat_json, diff_patch, tokens_in, tokens_out, cost_usd,
	native_turn_id, model, account_slot, capture_state,
	plan_json, test_summary_json, subagents_json, created_at`

func normalizeJSONWithDefault(raw json.RawMessage, fallback string) json.RawMessage {
	trimmed := strings.TrimSpace(string(raw))
	if trimmed == "" {
		return json.RawMessage(fallback)
	}
	return json.RawMessage(trimmed)
}

type ReviewCommentRecord struct {
	ID          string    `json:"id"`
	SessionID   string    `json:"session_id"`
	TurnID      string    `json:"turn_id,omitempty"`
	FilePath    string    `json:"file_path"`
	LineStart   int       `json:"line_start"`
	LineEnd     int       `json:"line_end"`
	Body        string    `json:"body"`
	Status      string    `json:"status"`
	SentQueueID string    `json:"sent_queue_id,omitempty"`
	CreatedBy   string    `json:"created_by,omitempty"`
	CreatedAt   time.Time `json:"created_at"`
	UpdatedAt   time.Time `json:"updated_at"`
}

// SaveTurnResult persists a turn result, assigning a UUID and sequential turn_index when unset.
// When command_id is non-empty, SaveTurnResult enforces per-(session_id, command_id) immutability:
// if a turn result already exists for that pair, it returns the existing record unchanged.
func (s *Store) SaveTurnResult(ctx context.Context, rec TurnResultRecord) (TurnResultRecord, error) {
	if strings.TrimSpace(rec.SessionID) == "" {
		return TurnResultRecord{}, errors.New("session_id must not be empty")
	}
	rec.CommandID = strings.TrimSpace(rec.CommandID)
	if rec.ID == "" {
		rec.ID = uuid.NewString()
	}
	if rec.Status == "" {
		rec.Status = "completed"
	}
	if strings.TrimSpace(rec.CaptureState) == "" {
		rec.CaptureState = "unknown"
	}
	rec.PlanJSON = normalizeJSONWithDefault(rec.PlanJSON, "[]")
	rec.TestSummaryJSON = normalizeJSONWithDefault(rec.TestSummaryJSON, "{}")
	rec.SubagentsJSON = normalizeJSONWithDefault(rec.SubagentsJSON, "[]")
	if rec.CreatedAt.IsZero() {
		rec.CreatedAt = time.Now().UTC()
	}

	tx, err := s.writer.BeginTx(ctx, nil)
	if err != nil {
		return TurnResultRecord{}, fmt.Errorf("begin save turn result: %w", err)
	}
	defer func() {
		_ = tx.Rollback()
	}()

	if rec.CommandID != "" {
		row := tx.QueryRowContext(ctx,
			`SELECT `+turnResultSelectColumns+`
			 FROM turn_results
			 WHERE session_id = ? AND command_id = ?
			 LIMIT 1`,
			rec.SessionID, rec.CommandID,
		)
		existing, lookupErr := scanTurnResult(row)
		if lookupErr == nil {
			if commitErr := tx.Commit(); commitErr != nil {
				return TurnResultRecord{}, fmt.Errorf("commit save turn result lookup: %w", commitErr)
			}
			return existing, nil
		}
		if !errors.Is(lookupErr, sql.ErrNoRows) {
			return TurnResultRecord{}, fmt.Errorf("lookup existing turn result: %w", lookupErr)
		}
	}

	if rec.TurnIndex <= 0 {
		if err := tx.QueryRowContext(ctx,
			`SELECT COALESCE(MAX(turn_index), 0) + 1 FROM turn_results WHERE session_id = ?`,
			rec.SessionID,
		).Scan(&rec.TurnIndex); err != nil {
			return TurnResultRecord{}, fmt.Errorf("compute turn index: %w", err)
		}
	}

	_, err = tx.ExecContext(ctx,
		`INSERT INTO turn_results (
		     id, session_id, command_id, turn_index, status, summary,
		     diff_stat_json, diff_patch, tokens_in, tokens_out, cost_usd,
		     native_turn_id, model, account_slot, capture_state,
		     plan_json, test_summary_json, subagents_json, created_at
		 ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
		rec.ID, rec.SessionID, nullString(rec.CommandID), rec.TurnIndex, rec.Status, rec.Summary,
		normalizeJSON(rec.DiffStatJSON), rec.DiffPatch, rec.TokensIn, rec.TokensOut, rec.CostUSD,
		rec.NativeTurnID, rec.Model, rec.AccountSlot, rec.CaptureState,
		string(rec.PlanJSON), string(rec.TestSummaryJSON), string(rec.SubagentsJSON),
		formatTime(rec.CreatedAt),
	)
	if err != nil {
		if rec.CommandID != "" && isUniqueConstraintErr(err) {
			_ = tx.Rollback()
			existing, getErr := s.getTurnResultBySessionCommand(ctx, rec.SessionID, rec.CommandID)
			if getErr == nil {
				return existing, nil
			}
		}
		return TurnResultRecord{}, fmt.Errorf("insert turn result: %w", err)
	}

	if err := tx.Commit(); err != nil {
		return TurnResultRecord{}, fmt.Errorf("commit save turn result: %w", err)
	}
	return rec, nil
}

func (s *Store) getTurnResultBySessionCommand(ctx context.Context, sessionID, commandID string) (TurnResultRecord, error) {
	row := s.reader.QueryRowContext(ctx,
		`SELECT `+turnResultSelectColumns+`
		 FROM turn_results
		 WHERE session_id = ? AND command_id = ?
		 LIMIT 1`,
		sessionID, commandID,
	)
	rec, err := scanTurnResult(row)
	if err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return TurnResultRecord{}, ErrNotFound
		}
		return TurnResultRecord{}, err
	}
	return rec, nil
}

func scanTurnResult(row interface{ Scan(...any) error }) (TurnResultRecord, error) {
	var (
		rec             TurnResultRecord
		commandID       sql.NullString
		diffStatJSON    string
		planJSON        string
		testSummaryJSON string
		subagentsJSON   string
		createdAt       string
	)
	if err := row.Scan(
		&rec.ID, &rec.SessionID, &commandID, &rec.TurnIndex, &rec.Status, &rec.Summary,
		&diffStatJSON, &rec.DiffPatch, &rec.TokensIn, &rec.TokensOut, &rec.CostUSD,
		&rec.NativeTurnID, &rec.Model, &rec.AccountSlot, &rec.CaptureState,
		&planJSON, &testSummaryJSON, &subagentsJSON, &createdAt,
	); err != nil {
		return TurnResultRecord{}, err
	}
	rec.CommandID = commandID.String
	if diffStatJSON != "" {
		rec.DiffStatJSON = json.RawMessage(diffStatJSON)
	}
	if strings.TrimSpace(rec.CaptureState) == "" {
		rec.CaptureState = "unknown"
	}
	rec.PlanJSON = normalizeJSONWithDefault(json.RawMessage(planJSON), "[]")
	rec.TestSummaryJSON = normalizeJSONWithDefault(json.RawMessage(testSummaryJSON), "{}")
	rec.SubagentsJSON = normalizeJSONWithDefault(json.RawMessage(subagentsJSON), "[]")
	var err error
	if rec.CreatedAt, err = parseTime(createdAt); err != nil {
		return TurnResultRecord{}, err
	}
	return rec, nil
}

// ListTurnResults lists turn results for sessionID ordered newest-first.
func (s *Store) ListTurnResults(ctx context.Context, sessionID string, limit int) ([]TurnResultRecord, error) {
	query := `SELECT ` + turnResultSelectColumns + `
	          FROM turn_results
	          WHERE session_id = ?
	          ORDER BY turn_index DESC, created_at DESC`
	args := []any{sessionID}
	if limit > 0 {
		query += " LIMIT ?"
		args = append(args, limit)
	}

	rows, err := s.reader.QueryContext(ctx, query, args...)
	if err != nil {
		return nil, fmt.Errorf("list turn results: %w", err)
	}
	defer rows.Close()

	var out []TurnResultRecord
	for rows.Next() {
		rec, err := scanTurnResult(rows)
		if err != nil {
			return nil, fmt.Errorf("scan turn result: %w", err)
		}
		out = append(out, rec)
	}
	if err := rows.Err(); err != nil {
		return nil, fmt.Errorf("iterate turn results: %w", err)
	}
	return out, nil
}

// GetTurnResult retrieves a single turn result by ID.
func (s *Store) GetTurnResult(ctx context.Context, id string) (TurnResultRecord, error) {
	row := s.reader.QueryRowContext(ctx,
		`SELECT `+turnResultSelectColumns+`
		 FROM turn_results WHERE id = ?`, id,
	)
	rec, err := scanTurnResult(row)
	if err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return TurnResultRecord{}, ErrNotFound
		}
		return TurnResultRecord{}, fmt.Errorf("get turn result: %w", err)
	}
	return rec, nil
}

// CreateReviewComment inserts a new diff review comment.
func (s *Store) CreateReviewComment(ctx context.Context, rec ReviewCommentRecord) (ReviewCommentRecord, error) {
	if strings.TrimSpace(rec.SessionID) == "" {
		return ReviewCommentRecord{}, errors.New("session_id must not be empty")
	}
	now := time.Now().UTC()
	if rec.ID == "" {
		rec.ID = uuid.NewString()
	}
	if rec.Status == "" {
		rec.Status = "open"
	}
	if rec.CreatedAt.IsZero() {
		rec.CreatedAt = now
	}
	if rec.UpdatedAt.IsZero() {
		rec.UpdatedAt = rec.CreatedAt
	}

	_, err := s.writer.ExecContext(ctx,
		`INSERT INTO review_comments (
		     id, session_id, turn_id, file_path, line_start, line_end,
		     body, status, sent_queue_id, created_by, created_at, updated_at
		 ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
		rec.ID, rec.SessionID, nullString(rec.TurnID), rec.FilePath, rec.LineStart, rec.LineEnd,
		rec.Body, rec.Status, rec.SentQueueID, nullString(rec.CreatedBy),
		formatTime(rec.CreatedAt), formatTime(rec.UpdatedAt),
	)
	if err != nil {
		return ReviewCommentRecord{}, fmt.Errorf("create review comment: %w", err)
	}
	return rec, nil
}

func scanReviewComment(row interface{ Scan(...any) error }) (ReviewCommentRecord, error) {
	var (
		rec       ReviewCommentRecord
		turnID    sql.NullString
		createdBy sql.NullString
		createdAt string
		updatedAt string
	)
	if err := row.Scan(
		&rec.ID, &rec.SessionID, &turnID, &rec.FilePath, &rec.LineStart, &rec.LineEnd,
		&rec.Body, &rec.Status, &rec.SentQueueID, &createdBy, &createdAt, &updatedAt,
	); err != nil {
		return ReviewCommentRecord{}, err
	}
	rec.TurnID = turnID.String
	rec.CreatedBy = createdBy.String
	var err error
	if rec.CreatedAt, err = parseTime(createdAt); err != nil {
		return ReviewCommentRecord{}, err
	}
	if rec.UpdatedAt, err = parseTime(updatedAt); err != nil {
		return ReviewCommentRecord{}, err
	}
	return rec, nil
}

// ListReviewComments lists review comments optionally filtered by sessionID and status.
func (s *Store) ListReviewComments(ctx context.Context, sessionID, status string) ([]ReviewCommentRecord, error) {
	var clauses []string
	var args []any

	if sessionID != "" {
		clauses = append(clauses, "session_id = ?")
		args = append(args, sessionID)
	}
	if status != "" {
		clauses = append(clauses, "status = ?")
		args = append(args, status)
	}

	query := `SELECT id, session_id, turn_id, file_path, line_start, line_end,
	                 body, status, sent_queue_id, created_by, created_at, updated_at
	          FROM review_comments`
	if len(clauses) > 0 {
		query += " WHERE " + strings.Join(clauses, " AND ")
	}
	query += " ORDER BY created_at ASC"

	rows, err := s.reader.QueryContext(ctx, query, args...)
	if err != nil {
		return nil, fmt.Errorf("list review comments: %w", err)
	}
	defer rows.Close()

	var out []ReviewCommentRecord
	for rows.Next() {
		rec, err := scanReviewComment(rows)
		if err != nil {
			return nil, fmt.Errorf("scan review comment: %w", err)
		}
		out = append(out, rec)
	}
	if err := rows.Err(); err != nil {
		return nil, fmt.Errorf("iterate review comments: %w", err)
	}
	return out, nil
}

// UpdateReviewCommentStatus updates the status of a review comment scoped to sessionID.
func (s *Store) UpdateReviewCommentStatus(ctx context.Context, sessionID, id, status string) error {
	res, err := s.writer.ExecContext(ctx,
		`UPDATE review_comments SET status = ?, updated_at = ? WHERE id = ? AND session_id = ?`,
		status, formatTime(time.Now().UTC()), id, sessionID,
	)
	if err != nil {
		return fmt.Errorf("update review comment status: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return fmt.Errorf("update review comment status rows: %w", err)
	}
	if n == 0 {
		return ErrNotFound
	}
	return nil
}

// MarkCommentsSentToQueue links review comments to the prompt_queue item created from them
// and transitions their status to "sent".
func (s *Store) MarkCommentsSentToQueue(ctx context.Context, ids []string, queueID string) error {
	if len(ids) == 0 {
		return nil
	}
	placeholders := make([]string, len(ids))
	args := make([]any, 0, len(ids)+3)
	args = append(args, "sent", queueID, formatTime(time.Now().UTC()))
	for i, id := range ids {
		placeholders[i] = "?"
		args = append(args, id)
	}

	query := "UPDATE review_comments SET status = ?, sent_queue_id = ?, updated_at = ? WHERE id IN (" + strings.Join(placeholders, ", ") + ")"
	res, err := s.writer.ExecContext(ctx, query, args...)
	if err != nil {
		return fmt.Errorf("mark comments sent to queue: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return fmt.Errorf("mark comments sent to queue rows: %w", err)
	}
	if n == 0 {
		return ErrNotFound
	}
	return nil
}
