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

var ErrCommandOwnershipOrState = errors.New("command ownership or terminal state mismatch")

func normalizeJSON(raw json.RawMessage) string {
	if len(raw) == 0 {
		return "{}"
	}
	return string(raw)
}

func scanCommand(row interface{ Scan(...any) error }) (CommandRecord, error) {
	var (
		c          CommandRecord
		sessionID  sql.NullString
		argsJSON   string
		outputJSON string
		createdBy  sql.NullString
		createdAt  string
		updatedAt  string
		finishedAt sql.NullString
	)
	if err := row.Scan(
		&c.ID, &c.ClientToken, &c.NodeID, &sessionID, &c.Action, &argsJSON,
		&c.Status, &c.ErrorCode, &c.Message, &outputJSON, &createdBy,
		&createdAt, &updatedAt, &finishedAt,
	); err != nil {
		return CommandRecord{}, err
	}
	c.SessionID = sessionID.String
	c.CreatedBy = createdBy.String
	if argsJSON != "" {
		c.Args = json.RawMessage(argsJSON)
	}
	if outputJSON != "" {
		c.Output = json.RawMessage(outputJSON)
	}
	var err error
	if c.CreatedAt, err = parseTime(createdAt); err != nil {
		return CommandRecord{}, err
	}
	if c.UpdatedAt, err = parseTime(updatedAt); err != nil {
		return CommandRecord{}, err
	}
	if c.FinishedAt, err = parseNullTime(finishedAt); err != nil {
		return CommandRecord{}, err
	}
	return c, nil
}

func (s *Store) CreateOrGetCommand(ctx context.Context, cmd CommandRecord) (CommandRecord, bool, error) {
	now := time.Now().UTC()
	if cmd.ID == "" {
		cmd.ID = uuid.NewString()
	}
	if cmd.ClientToken == "" {
		cmd.ClientToken = cmd.ID
	}
	if cmd.Status == "" {
		cmd.Status = "pending"
	}
	if cmd.CreatedAt.IsZero() {
		cmd.CreatedAt = now
	}
	if cmd.UpdatedAt.IsZero() {
		cmd.UpdatedAt = cmd.CreatedAt
	}

	res, err := s.writer.ExecContext(ctx,
		`INSERT INTO commands (
		     id, client_token, node_id, session_id, action, args_json, status,
		     error_code, message, output_json, created_by, created_at, updated_at, finished_at
		 ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
		 ON CONFLICT(client_token) DO NOTHING`,
		cmd.ID, cmd.ClientToken, cmd.NodeID, nullString(cmd.SessionID), cmd.Action,
		normalizeJSON(cmd.Args), cmd.Status, cmd.ErrorCode, cmd.Message, normalizeJSON(cmd.Output),
		nullString(cmd.CreatedBy), formatTime(cmd.CreatedAt), formatTime(cmd.UpdatedAt), formatNullTime(cmd.FinishedAt),
	)
	if err != nil {
		return CommandRecord{}, false, fmt.Errorf("create command: %w", err)
	}
	affected, err := res.RowsAffected()
	if err != nil {
		return CommandRecord{}, false, fmt.Errorf("create command rows: %w", err)
	}
	if affected > 0 {
		return cmd, true, nil
	}

	row := s.writer.QueryRowContext(ctx,
		`SELECT id, client_token, node_id, session_id, action, args_json, status,
		        error_code, message, output_json, created_by, created_at, updated_at, finished_at
		 FROM commands WHERE client_token = ?`,
		cmd.ClientToken,
	)
	existing, err := scanCommand(row)
	if err != nil {
		return CommandRecord{}, false, fmt.Errorf("fetch existing command: %w", err)
	}
	return existing, false, nil
}

func isNonTerminalCommandStatus(status string) bool {
	switch strings.ToLower(strings.TrimSpace(status)) {
	case "accepted", "running", "dispatched", "pending", "queued":
		return true
	default:
		return false
	}
}

// UpdateCommandStatusForNode updates command status on behalf of nodeID while enforcing
// node ownership and rejecting late non-terminal updates once a command has reached a terminal state.
func (s *Store) UpdateCommandStatusForNode(ctx context.Context, nodeID, id, status, errorCode, message string, output json.RawMessage, finishedAt *time.Time) error {
	nodeID = strings.TrimSpace(nodeID)
	id = strings.TrimSpace(id)
	if nodeID == "" || id == "" {
		return errors.New("nodeID and id must not be empty")
	}

	tx, err := s.writer.BeginTx(ctx, nil)
	if err != nil {
		return fmt.Errorf("begin update command status for node: %w", err)
	}
	defer func() {
		_ = tx.Rollback()
	}()

	var existingNodeID, existingStatus string
	if err := tx.QueryRowContext(ctx,
		`SELECT node_id, status FROM commands WHERE id = ?`, id,
	).Scan(&existingNodeID, &existingStatus); err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return ErrNotFound
		}
		return fmt.Errorf("lookup command for node update: %w", err)
	}

	if existingNodeID != nodeID {
		return fmt.Errorf("%w: command belongs to different node", ErrCommandOwnershipOrState)
	}
	nonTerminalTarget := isNonTerminalCommandStatus(status)
	if nonTerminalTarget && isTerminalCommandStatus(existingStatus) {
		return fmt.Errorf("%w: cannot transition terminal command back to non-terminal state", ErrCommandOwnershipOrState)
	}

	now := formatTime(time.Now().UTC())
	query := `UPDATE commands
		 SET status = ?,
		     error_code = ?,
		     message = ?,
		     output_json = CASE WHEN ? != '' THEN ? ELSE output_json END,
		     finished_at = COALESCE(?, finished_at),
		     updated_at = ?
		 WHERE id = ? AND node_id = ?`
	if nonTerminalTarget {
		query += ` AND status NOT IN ('succeeded', 'failed', 'cancelled', 'rejected')`
	}

	res, err := tx.ExecContext(ctx, query,
		status, errorCode, message, string(output), normalizeJSON(output), formatNullTime(finishedAt), now, id, nodeID,
	)
	if err != nil {
		return fmt.Errorf("update command status for node: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return fmt.Errorf("update command status for node rows: %w", err)
	}
	if n == 0 {
		return fmt.Errorf("%w: command ownership or terminal state mismatch", ErrCommandOwnershipOrState)
	}

	if err := tx.Commit(); err != nil {
		return fmt.Errorf("commit update command status for node: %w", err)
	}
	return nil
}

func (s *Store) UpdateCommandStatus(ctx context.Context, id, status, errorCode, message string, output json.RawMessage, finishedAt *time.Time) error {
	if status == "dispatched" {
		return s.markCommandDispatched(ctx, id)
	}
	now := formatTime(time.Now().UTC())
	res, err := s.writer.ExecContext(ctx,
		`UPDATE commands
		 SET status = ?,
		     error_code = ?,
		     message = ?,
		     output_json = CASE WHEN ? != '' THEN ? ELSE output_json END,
		     finished_at = COALESCE(?, finished_at),
		     updated_at = ?
		 WHERE id = ?`,
		status, errorCode, message, string(output), normalizeJSON(output), formatNullTime(finishedAt), now, id,
	)
	if err != nil {
		return fmt.Errorf("update command status: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return fmt.Errorf("update command status rows: %w", err)
	}
	if n == 0 {
		return ErrNotFound
	}
	return nil
}

// ApplyNodeCommandStatus applies a receipt only when the authenticated node owns the
// command and the supplied session matches the command's bound session. Node receipts
// are monotonic: terminal commands cannot be reopened by a delayed acknowledgement.
func (s *Store) ApplyNodeCommandStatus(ctx context.Context, nodeID, commandID, sessionID, status, errorCode, message string, output json.RawMessage, finishedAt *time.Time) (CommandRecord, bool, error) {
	if strings.TrimSpace(nodeID) == "" || strings.TrimSpace(commandID) == "" {
		return CommandRecord{}, false, ErrNotFound
	}
	if !validNodeCommandReceiptStatus(status) {
		return CommandRecord{}, false, fmt.Errorf("invalid node command receipt status")
	}

	tx, err := s.writer.BeginTx(ctx, nil)
	if err != nil {
		return CommandRecord{}, false, fmt.Errorf("begin node command receipt: %w", err)
	}
	defer func() { _ = tx.Rollback() }()

	cmd, err := scanCommand(tx.QueryRowContext(ctx,
		`SELECT id, client_token, node_id, session_id, action, args_json, status,
		        error_code, message, output_json, created_by, created_at, updated_at, finished_at
		 FROM commands WHERE id = ? AND node_id = ?`, commandID, nodeID,
	))
	if err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return CommandRecord{}, false, ErrNotFound
		}
		return CommandRecord{}, false, fmt.Errorf("load node-owned command: %w", err)
	}
	if sessionID != "" && sessionID != cmd.SessionID {
		return CommandRecord{}, false, ErrNotFound
	}
	if cmd.SessionID != "" {
		var owner sql.NullString
		if err := tx.QueryRowContext(ctx, `SELECT node_id FROM sessions WHERE id = ?`, cmd.SessionID).Scan(&owner); err != nil {
			if errors.Is(err, sql.ErrNoRows) {
				return CommandRecord{}, false, ErrNotFound
			}
			return CommandRecord{}, false, fmt.Errorf("load command session owner: %w", err)
		}
		if owner.String != nodeID {
			return CommandRecord{}, false, ErrNotFound
		}
	}
	if isTerminalCommandStatus(cmd.Status) {
		return cmd, false, nil
	}
	if cmd.Status == status {
		return cmd, false, nil
	}
	if !legalNodeCommandTransition(cmd.Status, status) {
		return CommandRecord{}, false, fmt.Errorf("illegal node command status transition")
	}

	now := formatTime(time.Now().UTC())
	res, err := tx.ExecContext(ctx,
		`UPDATE commands
		 SET status = ?, error_code = ?, message = ?,
		     output_json = CASE WHEN ? != '' THEN ? ELSE output_json END,
		     finished_at = COALESCE(?, finished_at), updated_at = ?
		 WHERE id = ? AND node_id = ? AND status = ?`,
		status, errorCode, message, string(output), normalizeJSON(output), formatNullTime(finishedAt), now,
		commandID, nodeID, cmd.Status,
	)
	if err != nil {
		return CommandRecord{}, false, fmt.Errorf("apply node command receipt: %w", err)
	}
	changed, err := res.RowsAffected()
	if err != nil {
		return CommandRecord{}, false, fmt.Errorf("node command receipt rows: %w", err)
	}
	if changed == 0 {
		return CommandRecord{}, false, nil
	}
	if _, err := tx.ExecContext(ctx,
		`UPDATE session_message_operations
		 SET receipt_state = ?, updated_at = ?
		 WHERE command_id = ? AND receipt_state IN ('queued', 'dispatched', 'dispatch_unknown', 'running')`,
		status, now, commandID,
	); err != nil {
		return CommandRecord{}, false, fmt.Errorf("update linked session message receipt: %w", err)
	}
	cmd, err = scanCommand(tx.QueryRowContext(ctx,
		`SELECT id, client_token, node_id, session_id, action, args_json, status,
		        error_code, message, output_json, created_by, created_at, updated_at, finished_at
		 FROM commands WHERE id = ? AND node_id = ?`, commandID, nodeID,
	))
	if err != nil {
		return CommandRecord{}, false, fmt.Errorf("reload node command receipt: %w", err)
	}
	if err := tx.Commit(); err != nil {
		return CommandRecord{}, false, fmt.Errorf("commit node command receipt: %w", err)
	}
	return cmd, true, nil
}

func validNodeCommandReceiptStatus(status string) bool {
	switch status {
	case "running", "succeeded", "failed", "cancelled", "rejected", "timed_out":
		return true
	default:
		return false
	}
}

// IsNodeCommandReceiptStatus reports whether status is accepted from a node receipt.
func IsNodeCommandReceiptStatus(status string) bool {
	return validNodeCommandReceiptStatus(status)
}

func isTerminalCommandStatus(status string) bool {
	switch status {
	case "succeeded", "failed", "cancelled", "rejected", "timed_out":
		return true
	default:
		return false
	}
}

func legalNodeCommandTransition(current, next string) bool {
	if next == "running" {
		return current == "pending" || current == "queued" || current == "dispatched" || current == "running" || current == "dispatch_unknown"
	}
	return current == "pending" || current == "queued" || current == "dispatched" || current == "running" || current == "dispatch_unknown"
}

func (s *Store) GetCommand(ctx context.Context, id string) (CommandRecord, error) {
	row := s.reader.QueryRowContext(ctx,
		`SELECT id, client_token, node_id, session_id, action, args_json, status,
		        error_code, message, output_json, created_by, created_at, updated_at, finished_at
		 FROM commands WHERE id = ?`, id,
	)
	cmd, err := scanCommand(row)
	if err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return CommandRecord{}, ErrNotFound
		}
		return CommandRecord{}, fmt.Errorf("get command: %w", err)
	}
	return cmd, nil
}

// GetCommandForNode returns a command only when it belongs to nodeID.
func (s *Store) GetCommandForNode(ctx context.Context, id, nodeID string) (CommandRecord, error) {
	row := s.reader.QueryRowContext(ctx,
		`SELECT id, client_token, node_id, session_id, action, args_json, status,
		        error_code, message, output_json, created_by, created_at, updated_at, finished_at
		 FROM commands WHERE id = ? AND node_id = ?`, id, nodeID,
	)
	cmd, err := scanCommand(row)
	if err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return CommandRecord{}, ErrNotFound
		}
		return CommandRecord{}, fmt.Errorf("get node-owned command: %w", err)
	}
	return cmd, nil
}

// GetCommandBySessionActionClientToken resolves only a command owned by the
// supplied session, action, token, and creator. It is used for durable replay
// receipts where a client token is globally unique and must not reveal a
// command from another scope.
func (s *Store) GetCommandBySessionActionClientToken(ctx context.Context, sessionID, action, clientToken, createdBy string) (CommandRecord, error) {
	row := s.reader.QueryRowContext(ctx,
		`SELECT id, client_token, node_id, session_id, action, args_json, status,
		        error_code, message, output_json, created_by, created_at, updated_at, finished_at
		 FROM commands
		 WHERE session_id = ? AND action = ? AND client_token = ? AND created_by = ?`,
		sessionID, action, clientToken, createdBy,
	)
	cmd, err := scanCommand(row)
	if err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return CommandRecord{}, ErrNotFound
		}
		return CommandRecord{}, fmt.Errorf("get command replay receipt: %w", err)
	}
	return cmd, nil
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
	return nil
}
