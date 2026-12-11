package store

import (
	"bytes"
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

// PendingSessionQuestion is the durable representation of a question waiting
// for an operator answer. QuestionJSON is already sanitized by the Hub API.
type PendingSessionQuestion struct {
	SessionID    string
	RequestID    string
	Generation   string
	QuestionJSON json.RawMessage
}

// CreateSessionAnswerCommand atomically records the answer command and removes
// its pending question. A matching-generation cleanup failure rolls back the
// command insert so callers never observe a half-accepted answer.
func (s *Store) CreateSessionAnswerCommand(ctx context.Context, command CommandRecord, requestID, generation string) (CommandRecord, bool, error) {
	if command.Action != "session.answer" || strings.TrimSpace(command.SessionID) == "" || strings.TrimSpace(requestID) == "" || strings.TrimSpace(generation) == "" {
		return CommandRecord{}, false, errors.New("session answer command identity is required")
	}
	if command.ID == "" {
		command.ID = uuid.NewString()
	}
	if command.ClientToken == "" {
		command.ClientToken = command.ID
	}
	if command.Status == "" {
		command.Status = "pending"
	}
	now := time.Now().UTC()
	if command.CreatedAt.IsZero() {
		command.CreatedAt = now
	}
	if command.UpdatedAt.IsZero() {
		command.UpdatedAt = command.CreatedAt
	}
	tx, err := s.writer.BeginTx(ctx, nil)
	if err != nil {
		return CommandRecord{}, false, fmt.Errorf("begin answer command transaction: %w", err)
	}
	defer func() { _ = tx.Rollback() }()
	res, err := tx.ExecContext(ctx, `INSERT INTO commands (
		id, client_token, node_id, session_id, action, args_json, status,
		error_code, message, output_json, created_by, created_at, updated_at, finished_at
	) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
	ON CONFLICT(client_token) DO NOTHING`, command.ID, command.ClientToken, command.NodeID,
		nullString(command.SessionID), command.Action, normalizeJSON(command.Args), command.Status,
		command.ErrorCode, command.Message, normalizeJSON(command.Output), nullString(command.CreatedBy),
		formatTime(command.CreatedAt), formatTime(command.UpdatedAt), formatNullTime(command.FinishedAt))
	if err != nil {
		return CommandRecord{}, false, fmt.Errorf("insert answer command: %w", err)
	}
	inserted, err := res.RowsAffected()
	if err != nil {
		return CommandRecord{}, false, fmt.Errorf("read answer command insert result: %w", err)
	}
	if inserted == 0 {
		existing, err := scanCommand(tx.QueryRowContext(ctx, `SELECT id, client_token, node_id, session_id, action, args_json, status,
			error_code, message, output_json, created_by, created_at, updated_at, finished_at
			FROM commands WHERE client_token=?`, command.ClientToken))
		if err != nil {
			return CommandRecord{}, false, fmt.Errorf("load existing answer command: %w", err)
		}
		if err := tx.Commit(); err != nil {
			return CommandRecord{}, false, fmt.Errorf("commit existing answer command read: %w", err)
		}
		return existing, false, nil
	}
	deleted, err := tx.ExecContext(ctx, `DELETE FROM pending_session_questions
		WHERE session_id=? AND request_id=? AND question_generation=?`, command.SessionID, requestID, generation)
	if err != nil {
		return CommandRecord{}, false, fmt.Errorf("delete answered question: %w", err)
	}
	deletedCount, err := deleted.RowsAffected()
	if err != nil {
		return CommandRecord{}, false, fmt.Errorf("read answered question delete result: %w", err)
	}
	if deletedCount != 1 {
		return CommandRecord{}, false, fmt.Errorf("pending question generation did not match answer command")
	}
	if err := tx.Commit(); err != nil {
		return CommandRecord{}, false, fmt.Errorf("commit answer command: %w", err)
	}
	return command, true, nil
}

// SavePendingSessionQuestion persists a sanitized question before it becomes
// visible through the in-memory API projection. Repeating the same request
// content preserves its generation; changed content starts a new generation.
func (s *Store) SavePendingSessionQuestion(ctx context.Context, req protocol.QuestionRequestPayload) (string, error) {
	if strings.TrimSpace(req.SessionID) == "" || strings.TrimSpace(req.RequestID) == "" {
		return "", errors.New("session_id and request_id are required")
	}
	payload, err := json.Marshal(req)
	if err != nil {
		return "", fmt.Errorf("marshal pending question: %w", err)
	}
	now := formatTime(time.Now().UTC())
	tx, err := s.writer.BeginTx(ctx, nil)
	if err != nil {
		return "", fmt.Errorf("begin pending question save: %w", err)
	}
	defer func() { _ = tx.Rollback() }()

	var generation, existingJSON string
	err = tx.QueryRowContext(ctx, `SELECT question_generation, question_json
		FROM pending_session_questions WHERE session_id=? AND request_id=?`, req.SessionID, req.RequestID).Scan(&generation, &existingJSON)
	switch {
	case err == nil && sameQuestionContent([]byte(existingJSON), payload):
		// Preserve the generation across duplicate frames and reconnects.
	case err == nil:
		generation = uuid.NewString()
		if _, err := tx.ExecContext(ctx, `UPDATE pending_session_questions
			SET question_generation=?, question_json=?, updated_at=?
			WHERE session_id=? AND request_id=?`, generation, string(payload), now, req.SessionID, req.RequestID); err != nil {
			return "", fmt.Errorf("update pending question: %w", err)
		}
	case errors.Is(err, sql.ErrNoRows):
		generation = uuid.NewString()
		if _, err := tx.ExecContext(ctx, `INSERT INTO pending_session_questions
			(session_id, request_id, question_generation, question_json, created_at, updated_at)
			VALUES (?,?,?,?,?,?)`, req.SessionID, req.RequestID, generation, string(payload), now, now); err != nil {
			return "", fmt.Errorf("insert pending question: %w", err)
		}
	default:
		return "", fmt.Errorf("load pending question: %w", err)
	}
	if err := tx.Commit(); err != nil {
		return "", fmt.Errorf("commit pending question: %w", err)
	}
	return generation, nil
}

func sameQuestionContent(existingJSON, nextJSON []byte) bool {
	var existing, next protocol.QuestionRequestPayload
	if json.Unmarshal(existingJSON, &existing) != nil || json.Unmarshal(nextJSON, &next) != nil {
		return bytes.Equal(existingJSON, nextJSON)
	}
	// CreatedAt is synthesized by the Hub when the sender omits it, so it must
	// not turn an otherwise identical retransmission into a new generation.
	existing.CreatedAt = time.Time{}
	next.CreatedAt = time.Time{}
	existingJSON, _ = json.Marshal(existing)
	nextJSON, _ = json.Marshal(next)
	return bytes.Equal(existingJSON, nextJSON)
}

// ListPendingSessionQuestions returns durable questions that have no matching
// answer command generation. This closes the crash window after answer command
// creation but before the in-memory and durable question cleanup.
func (s *Store) ListPendingSessionQuestions(ctx context.Context) ([]PendingSessionQuestion, error) {
	rows, err := s.reader.QueryContext(ctx, `SELECT p.session_id, p.request_id,
		p.question_generation, p.question_json
		FROM pending_session_questions p
		WHERE NOT EXISTS (
			SELECT 1 FROM commands c
			WHERE c.session_id=p.session_id
			  AND c.action='session.answer'
			  AND CASE WHEN json_valid(c.args_json)
			    THEN json_extract(c.args_json, '$.question_generation')
			    ELSE '' END = p.question_generation
		)
		ORDER BY p.created_at ASC, p.request_id ASC`)
	if err != nil {
		return nil, fmt.Errorf("list pending questions: %w", err)
	}
	defer rows.Close()
	var out []PendingSessionQuestion
	for rows.Next() {
		var item PendingSessionQuestion
		var raw string
		if err := rows.Scan(&item.SessionID, &item.RequestID, &item.Generation, &raw); err != nil {
			return nil, fmt.Errorf("scan pending question: %w", err)
		}
		if !json.Valid([]byte(raw)) {
			return nil, fmt.Errorf("pending question %s/%s contains invalid JSON", item.SessionID, item.RequestID)
		}
		item.QuestionJSON = json.RawMessage(raw)
		out = append(out, item)
	}
	if err := rows.Err(); err != nil {
		return nil, fmt.Errorf("iterate pending questions: %w", err)
	}
	return out, nil
}

func (s *Store) DeletePendingSessionQuestion(ctx context.Context, sessionID, requestID, generation string) error {
	if strings.TrimSpace(sessionID) == "" || strings.TrimSpace(requestID) == "" || strings.TrimSpace(generation) == "" {
		return errors.New("session_id, request_id, and generation are required")
	}
	if _, err := s.writer.ExecContext(ctx, `DELETE FROM pending_session_questions
		WHERE session_id=? AND request_id=? AND question_generation=?`, sessionID, requestID, generation); err != nil {
		return fmt.Errorf("delete pending question: %w", err)
	}
	return nil
}

func (s *Store) DeletePendingSessionQuestions(ctx context.Context, sessionID string) error {
	if strings.TrimSpace(sessionID) == "" {
		return errors.New("session_id is required")
	}
	if _, err := s.writer.ExecContext(ctx, `DELETE FROM pending_session_questions WHERE session_id=?`, sessionID); err != nil {
		return fmt.Errorf("delete pending session questions: %w", err)
	}
	return nil
}
