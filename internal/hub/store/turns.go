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
	CheckpointRef   string          `json:"checkpoint_ref,omitempty"`
	CheckpointTree  string          `json:"checkpoint_tree,omitempty"`
	CheckpointState string          `json:"checkpoint_state,omitempty"`
	CreatedAt       time.Time       `json:"created_at"`
	EventState      string          `json:"-"`
	EventClaimedAt  *time.Time      `json:"-"`
}

const turnResultSelectColumns = `id, session_id, command_id, turn_index, status, summary,
	diff_stat_json, diff_patch, tokens_in, tokens_out, cost_usd,
	native_turn_id, model, account_slot, capture_state,
	plan_json, test_summary_json, subagents_json,
	checkpoint_ref, checkpoint_tree, checkpoint_state,
	created_at, event_state, event_claimed_at`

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

// SaveTurnResult preserves the legacy non-outbox behavior, assigning an ID and
// sequential turn_index when unset. Hub node receipts should use
// PersistTurnReceipt so usage, slot changes, and event state commit atomically.
func (s *Store) SaveTurnResult(ctx context.Context, rec TurnResultRecord) (TurnResultRecord, error) {
	// Keep the original helper's auto-ID behavior for non-receipt callers. New
	// receipt paths should use SaveTurnResultWithCreated with a stable ID.
	if strings.TrimSpace(rec.ID) == "" {
		rec.ID = uuid.NewString()
	}
	saved, _, err := s.SaveTurnResultWithCreated(ctx, rec)
	return saved, err
}

// SaveTurnResultWithCreated persists a turn result and reports whether this call
// inserted the row. The lookup and insert occur in one transaction, so concurrent
// duplicate receipts can safely gate all downstream side effects on created=true.
func (s *Store) SaveTurnResultWithCreated(ctx context.Context, rec TurnResultRecord) (TurnResultRecord, bool, error) {
	if strings.TrimSpace(rec.SessionID) == "" {
		return TurnResultRecord{}, false, errors.New("session_id must not be empty")
	}
	rec.CommandID = strings.TrimSpace(rec.CommandID)
	rec.ID = strings.TrimSpace(rec.ID)
	// This receipt API must be able to recognize a replay. Preserve the legacy
	// SaveTurnResult behavior for callers that rely on generated IDs, while
	// requiring a stable ID whenever the caller asks for created semantics.
	if rec.CommandID == "" && rec.ID == "" {
		return TurnResultRecord{}, false, errors.New("turn_id must not be empty when command_id is empty")
	}
	if rec.ID == "" {
		rec.ID = uuid.NewString()
	}
	rec.EventState = "published"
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
		return TurnResultRecord{}, false, fmt.Errorf("begin save turn result: %w", err)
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
				return TurnResultRecord{}, false, fmt.Errorf("commit save turn result lookup: %w", commitErr)
			}
			return existing, false, nil
		}
		if !errors.Is(lookupErr, sql.ErrNoRows) {
			return TurnResultRecord{}, false, fmt.Errorf("lookup existing turn result: %w", lookupErr)
		}
	}
	if rec.CommandID == "" {
		row := tx.QueryRowContext(ctx,
			`SELECT `+turnResultSelectColumns+`
			 FROM turn_results WHERE id = ? LIMIT 1`, rec.ID,
		)
		existing, lookupErr := scanTurnResult(row)
		if lookupErr == nil {
			if existing.SessionID != rec.SessionID {
				return TurnResultRecord{}, false, fmt.Errorf("turn_id belongs to another session: %w", ErrConflict)
			}
			if commitErr := tx.Commit(); commitErr != nil {
				return TurnResultRecord{}, false, fmt.Errorf("commit save turn result id lookup: %w", commitErr)
			}
			return existing, false, nil
		}
		if !errors.Is(lookupErr, sql.ErrNoRows) {
			return TurnResultRecord{}, false, fmt.Errorf("lookup existing turn result by id: %w", lookupErr)
		}
	}
	if rec.TurnIndex <= 0 {
		if err := tx.QueryRowContext(ctx,
			`SELECT COALESCE(MAX(turn_index), 0) + 1 FROM turn_results WHERE session_id = ?`,
			rec.SessionID,
		).Scan(&rec.TurnIndex); err != nil {
			return TurnResultRecord{}, false, fmt.Errorf("compute turn index: %w", err)
		}
	}

	_, err = tx.ExecContext(ctx,
		`INSERT INTO turn_results (
		     id, session_id, command_id, turn_index, status, summary,
		     diff_stat_json, diff_patch, tokens_in, tokens_out, cost_usd,
		     native_turn_id, model, account_slot, capture_state,
		     plan_json, test_summary_json, subagents_json,
		     checkpoint_ref, checkpoint_tree, checkpoint_state, created_at
		 ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
		rec.ID, rec.SessionID, nullString(rec.CommandID), rec.TurnIndex, rec.Status, rec.Summary,
		normalizeJSON(rec.DiffStatJSON), rec.DiffPatch, rec.TokensIn, rec.TokensOut, rec.CostUSD,
		rec.NativeTurnID, rec.Model, rec.AccountSlot, rec.CaptureState,
		string(rec.PlanJSON), string(rec.TestSummaryJSON), string(rec.SubagentsJSON),
		rec.CheckpointRef, rec.CheckpointTree, rec.CheckpointState,
		formatTime(rec.CreatedAt),
	)
	if err != nil {
		if rec.CommandID != "" && isUniqueConstraintErr(err) {
			_ = tx.Rollback()
			existing, getErr := s.getTurnResultBySessionCommand(ctx, rec.SessionID, rec.CommandID)
			if getErr == nil {
				return existing, false, nil
			}
		}
		return TurnResultRecord{}, false, fmt.Errorf("insert turn result: %w", err)
	}

	if err := tx.Commit(); err != nil {
		return TurnResultRecord{}, false, fmt.Errorf("commit save turn result: %w", err)
	}
	return rec, true, nil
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
		eventClaimedAt  sql.NullString
	)
	if err := row.Scan(
		&rec.ID, &rec.SessionID, &commandID, &rec.TurnIndex, &rec.Status, &rec.Summary,
		&diffStatJSON, &rec.DiffPatch, &rec.TokensIn, &rec.TokensOut, &rec.CostUSD,
		&rec.NativeTurnID, &rec.Model, &rec.AccountSlot, &rec.CaptureState,
		&planJSON, &testSummaryJSON, &subagentsJSON,
		&rec.CheckpointRef, &rec.CheckpointTree, &rec.CheckpointState,
		&createdAt, &rec.EventState, &eventClaimedAt,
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
	if eventClaimedAt.Valid && eventClaimedAt.String != "" {
		claimedAt, parseErr := parseTime(eventClaimedAt.String)
		if parseErr != nil {
			return TurnResultRecord{}, parseErr
		}
		rec.EventClaimedAt = &claimedAt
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

// PersistTurnReceipt atomically stores a Hub turn receipt, its usage row, the
// owning session's selected slot, and a durable turn.completed outbox marker.
// Duplicate receipts are immutable no-ops, including all derived effects.
func (s *Store) PersistTurnReceipt(ctx context.Context, rec TurnResultRecord, nodeID string, usage *UsageRecord) (TurnResultRecord, bool, error) {
	if strings.TrimSpace(rec.SessionID) == "" || strings.TrimSpace(nodeID) == "" {
		return TurnResultRecord{}, false, errors.New("session_id and node_id must not be empty")
	}
	rec.ID = strings.TrimSpace(rec.ID)
	rec.CommandID = strings.TrimSpace(rec.CommandID)
	if rec.ID == "" {
		if rec.CommandID == "" {
			return TurnResultRecord{}, false, errors.New("turn_id must not be empty when command_id is empty")
		}
		// Legacy command-backed receipts use command_id as their stable
		// idempotency key, so they may omit turn_id.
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
	rec.EventState = "pending"

	tx, err := s.writer.BeginTx(ctx, nil)
	if err != nil {
		return TurnResultRecord{}, false, fmt.Errorf("begin persist turn receipt: %w", err)
	}
	defer func() { _ = tx.Rollback() }()
	var owned int
	if err := tx.QueryRowContext(ctx, `SELECT 1 FROM sessions WHERE id=? AND node_id=?`, rec.SessionID, nodeID).Scan(&owned); err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return TurnResultRecord{}, false, ErrNotFound
		}
		return TurnResultRecord{}, false, fmt.Errorf("validate turn session ownership: %w", err)
	}
	if rec.CommandID != "" {
		if err := tx.QueryRowContext(ctx, `SELECT 1 FROM commands WHERE id=? AND session_id=? AND node_id=?`, rec.CommandID, rec.SessionID, nodeID).Scan(&owned); err != nil {
			if errors.Is(err, sql.ErrNoRows) {
				return TurnResultRecord{}, false, ErrNotFound
			}
			return TurnResultRecord{}, false, fmt.Errorf("validate turn command ownership: %w", err)
		}
	}

	if rec.CommandID != "" {
		existing, lookupErr := scanTurnResult(tx.QueryRowContext(ctx,
			`SELECT `+turnResultSelectColumns+` FROM turn_results WHERE session_id=? AND command_id=? LIMIT 1`,
			rec.SessionID, rec.CommandID,
		))
		if lookupErr == nil {
			if err := tx.Commit(); err != nil {
				return TurnResultRecord{}, false, fmt.Errorf("commit duplicate turn receipt lookup: %w", err)
			}
			return existing, false, nil
		}
		if !errors.Is(lookupErr, sql.ErrNoRows) {
			return TurnResultRecord{}, false, fmt.Errorf("lookup duplicate turn receipt: %w", lookupErr)
		}
	}
	if rec.ID != "" {
		existing, lookupErr := scanTurnResult(tx.QueryRowContext(ctx,
			`SELECT `+turnResultSelectColumns+` FROM turn_results WHERE id=? LIMIT 1`, rec.ID,
		))
		if lookupErr == nil {
			if existing.SessionID != rec.SessionID {
				return TurnResultRecord{}, false, fmt.Errorf("turn_id belongs to another session: %w", ErrConflict)
			}
			if err := tx.Commit(); err != nil {
				return TurnResultRecord{}, false, fmt.Errorf("commit duplicate turn ID lookup: %w", err)
			}
			return existing, false, nil
		}
		if !errors.Is(lookupErr, sql.ErrNoRows) {
			return TurnResultRecord{}, false, fmt.Errorf("lookup duplicate turn ID: %w", lookupErr)
		}
	}
	if rec.TurnIndex <= 0 {
		if err := tx.QueryRowContext(ctx, `SELECT COALESCE(MAX(turn_index),0)+1 FROM turn_results WHERE session_id=?`, rec.SessionID).Scan(&rec.TurnIndex); err != nil {
			return TurnResultRecord{}, false, fmt.Errorf("compute turn index: %w", err)
		}
	}
	_, err = tx.ExecContext(ctx,
		`INSERT INTO turn_results (
		     id,session_id,command_id,turn_index,status,summary,diff_stat_json,diff_patch,tokens_in,tokens_out,cost_usd,
		     native_turn_id,model,account_slot,capture_state,plan_json,test_summary_json,subagents_json,
		     checkpoint_ref,checkpoint_tree,checkpoint_state,created_at,event_state,event_claimed_at
		 ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'pending',NULL)`,
		rec.ID, rec.SessionID, nullString(rec.CommandID), rec.TurnIndex, rec.Status, rec.Summary,
		normalizeJSON(rec.DiffStatJSON), rec.DiffPatch, rec.TokensIn, rec.TokensOut, rec.CostUSD,
		rec.NativeTurnID, rec.Model, rec.AccountSlot, rec.CaptureState, string(rec.PlanJSON),
		string(rec.TestSummaryJSON), string(rec.SubagentsJSON),
		rec.CheckpointRef, rec.CheckpointTree, rec.CheckpointState, formatTime(rec.CreatedAt),
	)
	if err != nil {
		if isUniqueConstraintErr(err) && rec.CommandID != "" {
			existing, lookupErr := scanTurnResult(tx.QueryRowContext(ctx,
				`SELECT `+turnResultSelectColumns+` FROM turn_results WHERE session_id=? AND command_id=? LIMIT 1`, rec.SessionID, rec.CommandID))
			if lookupErr == nil {
				if commitErr := tx.Commit(); commitErr == nil {
					return existing, false, nil
				}
			}
		}
		return TurnResultRecord{}, false, fmt.Errorf("insert pending turn receipt: %w", err)
	}
	if usage != nil && (usage.TokensIn > 0 || usage.TokensOut > 0 || usage.CostUSD > 0) {
		u := *usage
		if u.ID == "" {
			u.ID = uuid.NewString()
		}
		// The Hub has already resolved and ownership-checked this session/node.
		// Do not let caller-supplied accounting metadata escape that boundary.
		u.SessionID = rec.SessionID
		u.NodeID = nodeID
		if u.RecordedAt.IsZero() {
			u.RecordedAt = rec.CreatedAt
		}
		u.TurnID = rec.ID
		if _, err := tx.ExecContext(ctx,
			`INSERT INTO usage_ledger(id,session_id,node_id,provider,model,tokens_in,tokens_out,cost_usd,recorded_at,turn_id)
			 VALUES(?,?,?,?,?,?,?,?,?,?)`,
			u.ID, nullString(u.SessionID), nullString(u.NodeID), u.Provider, u.Model, u.TokensIn, u.TokensOut, u.CostUSD,
			formatTime(u.RecordedAt.UTC()), rec.ID,
		); err != nil {
			return TurnResultRecord{}, false, fmt.Errorf("insert turn usage: %w", err)
		}
	}
	if rec.AccountSlot > 0 {
		res, err := tx.ExecContext(ctx,
			`UPDATE sessions SET account_slot=?, account_slot_explicit=1, updated_at=? WHERE id=? AND node_id=?`,
			rec.AccountSlot, formatTime(time.Now().UTC()), rec.SessionID, nodeID,
		)
		if err != nil {
			return TurnResultRecord{}, false, fmt.Errorf("update owning session slot: %w", err)
		}
		affected, err := res.RowsAffected()
		if err != nil {
			return TurnResultRecord{}, false, fmt.Errorf("check owning session slot update: %w", err)
		}
		if affected != 1 {
			return TurnResultRecord{}, false, ErrNotFound
		}
	}
	if err := tx.Commit(); err != nil {
		return TurnResultRecord{}, false, fmt.Errorf("commit turn receipt effects: %w", err)
	}
	return rec, true, nil
}

const listPendingTurnResultsQuery = `SELECT %s FROM turn_results
	WHERE event_state != 'published'
	  AND (event_state='pending' OR (event_state='publishing' AND event_claimed_at < ?))
	ORDER BY created_at ASC, id ASC`

// ListTurnResultsPendingEvent returns unpublished receipts and claims whose
// lease expired, allowing startup recovery after a Hub restart.
func (s *Store) ListTurnResultsPendingEvent(ctx context.Context, limit int) ([]TurnResultRecord, error) {
	leaseExpired := formatTime(time.Now().UTC().Add(-time.Minute))
	query := fmt.Sprintf(listPendingTurnResultsQuery, turnResultSelectColumns)
	args := []any{leaseExpired}
	if limit > 0 {
		query += ` LIMIT ?`
		args = append(args, limit)
	}
	rows, err := s.reader.QueryContext(ctx, query, args...)
	if err != nil {
		return nil, fmt.Errorf("list pending turn events: %w", err)
	}
	defer rows.Close()
	var events []TurnResultRecord
	for rows.Next() {
		rec, err := scanTurnResult(rows)
		if err != nil {
			return nil, fmt.Errorf("scan pending turn event: %w", err)
		}
		events = append(events, rec)
	}
	return events, rows.Err()
}

// ClaimTurnResultEvent leases one pending turn event to avoid concurrent
// maintenance workers publishing the same receipt at the same time.
func (s *Store) ClaimTurnResultEvent(ctx context.Context, id string, lease time.Duration) (TurnResultRecord, bool, error) {
	if lease <= 0 {
		lease = time.Minute
	}
	now := time.Now().UTC()
	tx, err := s.writer.BeginTx(ctx, nil)
	if err != nil {
		return TurnResultRecord{}, false, err
	}
	defer func() { _ = tx.Rollback() }()
	res, err := tx.ExecContext(ctx,
		`UPDATE turn_results SET event_state='publishing',event_claimed_at=?
		 WHERE id=? AND (event_state='pending' OR (event_state='publishing' AND event_claimed_at < ?))`,
		formatTime(now), id, formatTime(now.Add(-lease)),
	)
	if err != nil {
		return TurnResultRecord{}, false, fmt.Errorf("claim turn event: %w", err)
	}
	count, err := res.RowsAffected()
	if err != nil {
		return TurnResultRecord{}, false, err
	}
	if count != 1 {
		if err := tx.Commit(); err != nil {
			return TurnResultRecord{}, false, err
		}
		return TurnResultRecord{}, false, nil
	}
	rec, err := scanTurnResult(tx.QueryRowContext(ctx, `SELECT `+turnResultSelectColumns+` FROM turn_results WHERE id=?`, id))
	if err != nil {
		return TurnResultRecord{}, false, err
	}
	if err := tx.Commit(); err != nil {
		return TurnResultRecord{}, false, err
	}
	return rec, true, nil
}

func (s *Store) MarkTurnResultEventPublished(ctx context.Context, id string) error {
	res, err := s.writer.ExecContext(ctx,
		`UPDATE turn_results SET event_state='published',event_claimed_at=NULL WHERE id=? AND event_state='publishing'`, id,
	)
	if err != nil {
		return fmt.Errorf("mark turn event published: %w", err)
	}
	if count, _ := res.RowsAffected(); count == 0 {
		return ErrNotFound
	}
	return nil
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
