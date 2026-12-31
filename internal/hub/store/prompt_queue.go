package store

import (
	"context"
	"database/sql"
	"errors"
	"fmt"
	"strings"
	"time"

	"github.com/google/uuid"
)

func (s *Store) EnqueuePrompt(ctx context.Context, item PromptQueueItem) (PromptQueueItem, error) {
	now := time.Now().UTC()
	if item.ID == "" {
		item.ID = uuid.NewString()
	}
	if item.Status == "" {
		item.Status = "queued"
	}
	if item.CreatedAt.IsZero() {
		item.CreatedAt = now
	}
	if item.UpdatedAt.IsZero() {
		item.UpdatedAt = item.CreatedAt
	}

	tx, err := s.writer.BeginTx(ctx, nil)
	if err != nil {
		return PromptQueueItem{}, fmt.Errorf("begin enqueue prompt: %w", err)
	}
	defer func() {
		_ = tx.Rollback()
	}()

	if item.Position <= 0 {
		if err := tx.QueryRowContext(ctx,
			`SELECT COALESCE(MAX(position), 0) + 1 FROM prompt_queue WHERE session_id = ?`,
			item.SessionID,
		).Scan(&item.Position); err != nil {
			return PromptQueueItem{}, fmt.Errorf("compute prompt position: %w", err)
		}
	}

	_, err = tx.ExecContext(ctx,
		`INSERT INTO prompt_queue (id, session_id, position, prompt, status, created_by, created_at, updated_at)
		 VALUES (?, ?, ?, ?, ?, ?, ?, ?)`,
		item.ID, item.SessionID, item.Position, item.Prompt, item.Status,
		nullString(item.CreatedBy), formatTime(item.CreatedAt), formatTime(item.UpdatedAt),
	)
	if err != nil {
		return PromptQueueItem{}, fmt.Errorf("insert prompt queue item: %w", err)
	}

	if err := tx.Commit(); err != nil {
		return PromptQueueItem{}, fmt.Errorf("commit enqueue prompt: %w", err)
	}
	return item, nil
}

func (s *Store) ListPromptQueue(ctx context.Context, sessionID string) ([]PromptQueueItem, error) {
	rows, err := s.reader.QueryContext(ctx,
		`SELECT id, session_id, position, prompt, status, created_by, created_at, updated_at
		 FROM prompt_queue WHERE session_id = ? ORDER BY position ASC, created_at ASC`,
		sessionID,
	)
	if err != nil {
		return nil, fmt.Errorf("list prompt queue: %w", err)
	}
	defer rows.Close()

	var out []PromptQueueItem
	for rows.Next() {
		var (
			item      PromptQueueItem
			createdBy sql.NullString
			createdAt string
			updatedAt string
		)
		if err := rows.Scan(
			&item.ID, &item.SessionID, &item.Position, &item.Prompt, &item.Status,
			&createdBy, &createdAt, &updatedAt,
		); err != nil {
			return nil, fmt.Errorf("scan prompt queue item: %w", err)
		}
		item.CreatedBy = createdBy.String
		if item.CreatedAt, err = parseTime(createdAt); err != nil {
			return nil, err
		}
		if item.UpdatedAt, err = parseTime(updatedAt); err != nil {
			return nil, err
		}
		out = append(out, item)
	}
	if err := rows.Err(); err != nil {
		return nil, fmt.Errorf("iterate prompt queue: %w", err)
	}
	return out, nil
}

func (s *Store) UpdatePromptQueueItem(ctx context.Context, sessionID, id, status, prompt string, position int) error {
	now := formatTime(time.Now().UTC())
	tx, err := s.writer.BeginTx(ctx, nil)
	if err != nil {
		return fmt.Errorf("begin update prompt queue item: %w", err)
	}
	defer func() {
		_ = tx.Rollback()
	}()

	var oldPos int
	var oldPrompt, operationID, oldStatus, operationCommandID string
	if err := tx.QueryRowContext(ctx,
		`SELECT q.position, q.prompt, COALESCE(q.operation_id, ''), q.status, COALESCE(op.command_id, '') FROM prompt_queue q LEFT JOIN session_message_operations op ON op.operation_id = q.operation_id WHERE q.id = ? AND q.session_id = ?`,
		id, sessionID,
	).Scan(&oldPos, &oldPrompt, &operationID, &oldStatus, &operationCommandID); err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return ErrNotFound
		}
		return fmt.Errorf("lookup prompt queue item: %w", err)
	}
	if operationID != "" {
		if operationCommandID != "" || (prompt != "" && prompt != oldPrompt) || (status != "" && status != oldStatus && status != "cancelled" && status != "canceled") {
			return ErrConflict
		}
	}

	if position > 0 && position != oldPos {
		if position < oldPos {
			if _, err := tx.ExecContext(ctx,
				`UPDATE prompt_queue
				 SET position = position + 1, updated_at = ?
				 WHERE session_id = ? AND position >= ? AND position < ? AND id != ?`,
				now, sessionID, position, oldPos, id,
			); err != nil {
				return fmt.Errorf("shift prompt queue items down: %w", err)
			}
		} else {
			if _, err := tx.ExecContext(ctx,
				`UPDATE prompt_queue
				 SET position = position - 1, updated_at = ?
				 WHERE session_id = ? AND position > ? AND position <= ? AND id != ?`,
				now, sessionID, oldPos, position, id,
			); err != nil {
				return fmt.Errorf("shift prompt queue items up: %w", err)
			}
		}
	}

	var sets []string
	var args []any

	if status != "" {
		sets = append(sets, "status = ?")
		args = append(args, status)
	}
	if prompt != "" {
		sets = append(sets, "prompt = ?")
		args = append(args, prompt)
	}
	if position > 0 {
		sets = append(sets, "position = ?")
		args = append(args, position)
	}
	sets = append(sets, "updated_at = ?")
	args = append(args, now, id, sessionID)

	query := "UPDATE prompt_queue SET " + strings.Join(sets, ", ") + " WHERE id = ? AND session_id = ?"
	res, err := tx.ExecContext(ctx, query, args...)
	if err != nil {
		return fmt.Errorf("update prompt queue item: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return fmt.Errorf("update prompt queue item rows: %w", err)
	}
	if n == 0 {
		return ErrNotFound
	}
	if operationID != "" && (status == "cancelled" || status == "canceled") {
		if _, err := tx.ExecContext(ctx,
			`UPDATE session_message_operations SET receipt_state = 'cancelled', updated_at = ? WHERE operation_id = ? AND command_id IS NULL AND receipt_state = 'queued'`,
			now, operationID,
		); err != nil {
			return fmt.Errorf("cancel linked session message operation: %w", err)
		}
	}
	if err := tx.Commit(); err != nil {
		return fmt.Errorf("commit update prompt queue item: %w", err)
	}
	return nil
}

func (s *Store) DeletePromptQueueItem(ctx context.Context, sessionID, id string) error {
	tx, err := s.writer.BeginTx(ctx, nil)
	if err != nil {
		return fmt.Errorf("begin delete prompt queue item: %w", err)
	}
	defer func() { _ = tx.Rollback() }()
	var operationID, commandID string
	if err := tx.QueryRowContext(ctx, `SELECT COALESCE(q.operation_id, ''), COALESCE(op.command_id, '') FROM prompt_queue q LEFT JOIN session_message_operations op ON op.operation_id = q.operation_id WHERE q.id = ? AND q.session_id = ?`, id, sessionID).Scan(&operationID, &commandID); err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return ErrNotFound
		}
		return fmt.Errorf("lookup prompt queue item for deletion: %w", err)
	}
	if operationID != "" {
		if commandID != "" {
			return ErrConflict
		}
		if _, err := tx.ExecContext(ctx, `UPDATE session_message_operations SET receipt_state = 'cancelled', updated_at = ? WHERE operation_id = ? AND command_id IS NULL AND receipt_state = 'queued'`, formatTime(time.Now().UTC()), operationID); err != nil {
			return fmt.Errorf("cancel linked session message receipt: %w", err)
		}
	}

	if operationID != "" {
		var pending int
		if err := tx.QueryRowContext(ctx, `SELECT projection_pending FROM session_message_operations WHERE operation_id = ?`, operationID).Scan(&pending); err != nil {
			return err
		}
		if pending != 0 {
			if _, err := tx.ExecContext(ctx, `UPDATE prompt_queue SET status = 'cancelled', updated_at = ? WHERE id = ? AND session_id = ?`, formatTime(time.Now().UTC()), id, sessionID); err != nil {
				return err
			}
			return tx.Commit()
		}
	}
	res, err := tx.ExecContext(ctx, `DELETE FROM prompt_queue WHERE id = ? AND session_id = ?`, id, sessionID)
	if err != nil {
		return fmt.Errorf("delete prompt queue item: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return fmt.Errorf("delete prompt queue item rows: %w", err)
	}
	if n == 0 {
		return ErrNotFound
	}
	if err := tx.Commit(); err != nil {
		return fmt.Errorf("commit delete prompt queue item: %w", err)
	}
	return nil
}

// PopNextQueuedPrompt atomically selects the earliest queued prompt for sessionID, marks it dispatched,
// and returns it. Returns (PromptQueueItem{}, false, nil) when no queued prompts exist.
func (s *Store) PopNextQueuedPrompt(ctx context.Context, sessionID string) (PromptQueueItem, bool, error) {
	item, ok, _, err := s.PopNextQueuedPromptWithRejected(ctx, sessionID)
	return item, ok, err
}

// PopNextQueuedPromptWithRejected is PopNextQueuedPrompt with the durable queue
// items rejected while skipping undispatchable heads. Callers that publish queue
// state changes must use this variant so a rejected head is not left stale in
// browser snapshots.
func (s *Store) PopNextQueuedPromptWithRejected(ctx context.Context, sessionID string) (PromptQueueItem, bool, []PromptQueueItem, error) {
	var rejected []PromptQueueItem
	for {
		item, ok, err := s.popNextQueuedPromptOnce(ctx, sessionID)
		if err != nil {
			return PromptQueueItem{}, false, rejected, err
		}
		if ok {
			return item, true, rejected, nil
		}
		if item.Status == "rejected" {
			rejected = append(rejected, item)
			continue
		}
		return PromptQueueItem{}, false, rejected, nil
	}
}

func (s *Store) popNextQueuedPromptOnce(ctx context.Context, sessionID string) (PromptQueueItem, bool, error) {
	tx, err := s.writer.BeginTx(ctx, nil)
	if err != nil {
		return PromptQueueItem{}, false, fmt.Errorf("begin pop next queued prompt: %w", err)
	}
	defer func() {
		_ = tx.Rollback()
	}()

	var (
		item      PromptQueueItem
		createdBy sql.NullString
		createdAt string
		updatedAt string
	)
	err = tx.QueryRowContext(ctx,
		`SELECT id, session_id, position, prompt, status, created_by, created_at, updated_at, COALESCE(operation_id, '')
		 FROM prompt_queue
		 WHERE session_id = ? AND status = 'queued'
		 ORDER BY position ASC, created_at ASC
		 LIMIT 1`,
		sessionID,
	).Scan(
		&item.ID, &item.SessionID, &item.Position, &item.Prompt, &item.Status,
		&createdBy, &createdAt, &updatedAt, &item.OperationID,
	)
	if err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return PromptQueueItem{}, false, nil
		}
		return PromptQueueItem{}, false, fmt.Errorf("select next queued prompt: %w", err)
	}
	item.CreatedBy = createdBy.String
	if item.CreatedAt, err = parseTime(createdAt); err != nil {
		return PromptQueueItem{}, false, err
	}

	if item.OperationID != "" {
		var commandID, receiptState string
		lookupErr := tx.QueryRowContext(ctx, `SELECT COALESCE(command_id,''),receipt_state FROM session_message_operations WHERE operation_id=?`, item.OperationID).Scan(&commandID, &receiptState)
		if lookupErr != nil {
			return PromptQueueItem{}, false, lookupErr
		}
		if commandID != "" {
			if receiptState != "queued" {
				return PromptQueueItem{}, false, ErrConflict
			}
			command, err := scanCommand(tx.QueryRowContext(ctx, `SELECT id,client_token,node_id,session_id,action,args_json,status,error_code,message,output_json,created_by,created_at,updated_at,finished_at FROM commands WHERE id=? AND status='pending'`, commandID))
			if err != nil {
				return PromptQueueItem{}, false, ErrConflict
			}
			item.Command = &command
		} else {
			command, err := createQueuedSessionMessageCommandTx(ctx, tx, item)
			if errors.Is(err, ErrOperatorUnauthorized) {
				// The operation was accepted while the operator was enabled, but
				// became undispatchable before its queued turn reached the node.
				// Resolve this head item before selecting the next one so a disabled
				// operator cannot permanently starve later queued operations.
				now := time.Now().UTC()
				if _, updateErr := tx.ExecContext(ctx, `UPDATE session_message_operations SET receipt_state='rejected', updated_at=? WHERE operation_id=? AND receipt_state='queued'`, formatTime(now), item.OperationID); updateErr != nil {
					return PromptQueueItem{}, false, fmt.Errorf("reject disabled queued operation: %w", updateErr)
				}
				if _, updateErr := tx.ExecContext(ctx, `UPDATE prompt_queue SET status='rejected', updated_at=? WHERE id=? AND status='queued'`, formatTime(now), item.ID); updateErr != nil {
					return PromptQueueItem{}, false, fmt.Errorf("mark disabled queued prompt rejected: %w", updateErr)
				}
				if commitErr := tx.Commit(); commitErr != nil {
					return PromptQueueItem{}, false, fmt.Errorf("commit disabled queued prompt rejection: %w", commitErr)
				}
				item.Status = "rejected"
				item.UpdatedAt = now
				return item, false, nil
			}
			if err != nil {
				return PromptQueueItem{}, false, fmt.Errorf("create durable queued command: %w", err)
			}
			item.Command = &command
		}
	}

	now := time.Now().UTC()
	if _, err := tx.ExecContext(ctx,
		`UPDATE prompt_queue SET status = 'dispatched', updated_at = ? WHERE id = ?`,
		formatTime(now), item.ID,
	); err != nil {
		return PromptQueueItem{}, false, fmt.Errorf("mark queued prompt dispatched: %w", err)
	}
	if err := tx.Commit(); err != nil {
		return PromptQueueItem{}, false, fmt.Errorf("commit pop next queued prompt: %w", err)
	}
	item.Status = "dispatched"
	item.UpdatedAt = now
	return item, true, nil
}
