package store

import (
	"context"
	"crypto/sha256"
	"database/sql"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/dengyie/agent-fleet/internal/protocol"
	"github.com/google/uuid"
)

const (
	SessionMessageOperationKind = "append_user_turn"
	maxSessionMessageBytes      = 256 * 1024
)

var ErrInvalidClientToken = errors.New("invalid client token")

type SessionMessageOptions struct {
	AccountSlot         int    `json:"account_slot"`
	AccountSlotExplicit bool   `json:"account_slot_explicit,omitempty"`
	RotationGroup       string `json:"rotation_group"`
	Model               string `json:"model"`
	Effort              string `json:"effort"`
	Mode                string `json:"mode"`
}

type AcceptSessionMessageInput struct {
	OperatorID  string
	SessionID   string
	ClientToken string
	Text        string
	Options     SessionMessageOptions
}

type SessionMessageOperation struct {
	OperationID       string
	TokenHash         string
	OperatorID        string
	SessionID         string
	OperationKind     string
	RequestDigest     string
	ExecutionOptions  SessionMessageOptions
	ReceiptState      string
	CommandID         string
	QueueItemID       string
	ProjectionPending bool
	ProjectionText    string
	Command           *CommandRecord
	QueueItem         *PromptQueueItem
	Created           bool
}

type sessionMessageDigest struct {
	Version int                   `json:"version"`
	Kind    string                `json:"kind"`
	Text    string                `json:"text"`
	Options SessionMessageOptions `json:"options"`
}

func AcceptSessionMessageOperation(ctx context.Context, st *Store, input AcceptSessionMessageInput) (SessionMessageOperation, error) {
	if st == nil {
		return SessionMessageOperation{}, errors.New("store is required")
	}
	if !validSessionMessageToken(input.ClientToken) {
		return SessionMessageOperation{}, ErrInvalidClientToken
	}
	if !utf8.ValidString(input.Text) || strings.TrimSpace(input.Text) == "" || len([]byte(input.Text)) > maxSessionMessageBytes {
		return SessionMessageOperation{}, fmt.Errorf("invalid session message text")
	}
	if strings.TrimSpace(input.OperatorID) == "" || strings.TrimSpace(input.SessionID) == "" || input.Options.AccountSlot < 0 || len([]rune(input.Options.RotationGroup)) > 24 {
		return SessionMessageOperation{}, fmt.Errorf("invalid session message operation")
	}
	input.Options.RotationGroup = strings.TrimSpace(input.Options.RotationGroup)
	input.Options.Model = strings.TrimSpace(input.Options.Model)
	input.Options.Effort = strings.TrimSpace(input.Options.Effort)
	input.Options.Mode = strings.TrimSpace(input.Options.Mode)
	tokenDigest := sha256.Sum256([]byte("agent-fleet/session-message-token/v1\x00" + input.ClientToken))
	tokenHash := hex.EncodeToString(tokenDigest[:])

	tx, err := st.writer.BeginTx(ctx, nil)
	if err != nil {
		return SessionMessageOperation{}, fmt.Errorf("begin session message acceptance: %w", err)
	}
	defer func() { _ = tx.Rollback() }()

	var disabled int
	if err := tx.QueryRowContext(ctx, `SELECT disabled FROM users WHERE id = ?`, input.OperatorID).Scan(&disabled); err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return SessionMessageOperation{}, ErrOperatorUnauthorized
		}
		return SessionMessageOperation{}, fmt.Errorf("recheck session message operator: %w", err)
	}
	if disabled != 0 {
		return SessionMessageOperation{}, ErrOperatorUnauthorized
	}
	sess, err := scanSession(tx.QueryRowContext(ctx, `SELECT `+sessionSelectColumns+` FROM sessions WHERE id = ?`, input.SessionID))
	if err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return SessionMessageOperation{}, ErrNotFound
		}
		return SessionMessageOperation{}, fmt.Errorf("load session for message operation: %w", err)
	}

	op, err := scanSessionMessageOperation(tx.QueryRowContext(ctx, sessionMessageOperationSelect+` WHERE token_hash = ?`, tokenHash))
	if err == nil {
		if op.OperatorID != input.OperatorID || op.SessionID != input.SessionID || op.OperationKind != SessionMessageOperationKind || !requestedOptionsMatch(input.Options, op.ExecutionOptions) || op.RequestDigest != sessionMessageRequestDigest(input.Text, op.ExecutionOptions) {
			return SessionMessageOperation{}, ErrConflict
		}
		if err := loadOperationReceiptTx(ctx, tx, &op); err != nil {
			return SessionMessageOperation{}, err
		}
		if err := tx.Commit(); err != nil {
			return SessionMessageOperation{}, fmt.Errorf("commit session message replay: %w", err)
		}
		return op, nil
	}
	if !errors.Is(err, sql.ErrNoRows) {
		return SessionMessageOperation{}, fmt.Errorf("lookup session message operation: %w", err)
	}
	legacy, legacyErr := scanCommand(tx.QueryRowContext(ctx,
		`SELECT id, client_token, node_id, session_id, action, args_json, status, error_code, message, output_json, created_by, created_at, updated_at, finished_at
		 FROM commands WHERE client_token = ?`, input.ClientToken))
	if legacyErr == nil {
		legacyItem, legacyText, legacyOptions, matches := legacySessionMessagePayload(legacy, input)
		if !matches {
			return SessionMessageOperation{}, ErrConflict
		}
		digest := sessionMessageRequestDigest(input.Text, legacyOptions)
		optionsJSON, _ := json.Marshal(legacyOptions)
		legacyState := legacyReceiptState(legacy.Status)
		operationID := uuid.NewString()
		queueItemID := ""
		commandID := legacy.ID
		if legacyItem != nil {
			queueItemID = legacyItem.ID
			commandID = ""
		}
		now := time.Now().UTC()
		if _, err := tx.ExecContext(ctx,
			`INSERT INTO session_message_operations (operation_id, token_hash, operator_id, session_id, operation_kind, request_digest, execution_options_json, receipt_state, command_id, queue_item_id, projection_pending, created_at, updated_at)
			 VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)`,
			operationID, tokenHash, input.OperatorID, input.SessionID, SessionMessageOperationKind, digest, string(optionsJSON), legacyState,
			nullString(commandID), nullString(queueItemID), formatTime(now), formatTime(now),
		); err != nil {
			return SessionMessageOperation{}, fmt.Errorf("adopt legacy session message receipt: %w", err)
		}
		if err := tx.Commit(); err != nil {
			return SessionMessageOperation{}, fmt.Errorf("commit legacy session message receipt: %w", err)
		}
		adopted := SessionMessageOperation{
			OperationID: operationID, TokenHash: tokenHash, OperatorID: input.OperatorID,
			SessionID: input.SessionID, OperationKind: SessionMessageOperationKind, RequestDigest: digest, ExecutionOptions: legacyOptions,
			ReceiptState: legacyState, CommandID: commandID, QueueItemID: queueItemID,
			ProjectionText: legacyText, Created: false,
		}
		if commandID != "" {
			adopted.Command = &legacy
		}
		adopted.QueueItem = legacyItem
		return adopted, nil
	}
	if !errors.Is(legacyErr, sql.ErrNoRows) {
		return SessionMessageOperation{}, fmt.Errorf("lookup legacy session message command: %w", legacyErr)
	}
	if sess.NodeID == "" {
		return SessionMessageOperation{}, ErrNotFound
	}

	if err := validateNativeAccountBinding(sess, input.Options.AccountSlot, input.Options.AccountSlotExplicit, input.Options.RotationGroup); err != nil {
		return SessionMessageOperation{}, err
	}
	if input.Options.AccountSlotExplicit || input.Options.AccountSlot > 0 || input.Options.RotationGroup != "" || input.Options.Model != "" || input.Options.Effort != "" || input.Options.Mode != "" {
		if input.Options.AccountSlotExplicit || input.Options.AccountSlot > 0 {
			sess.AccountSlot = input.Options.AccountSlot
			sess.AccountSlotExplicit = true
		}
		if input.Options.RotationGroup != "" {
			sess.RotationGroup = input.Options.RotationGroup
		}
		if input.Options.Model != "" {
			sess.Model = input.Options.Model
		}
		if input.Options.Effort != "" {
			sess.Effort = input.Options.Effort
		}
		if input.Options.Mode != "" {
			sess.Mode = input.Options.Mode
		}
		if _, err := tx.ExecContext(ctx,
			`UPDATE sessions SET account_slot = ?, account_slot_explicit = ?, rotation_group = ?, model = ?, effort = ?, mode = ?, updated_at = ? WHERE id = ?`,
			sess.AccountSlot, boolInt(sess.AccountSlotExplicit), sess.RotationGroup, sess.Model, sess.Effort, sess.Mode, formatTime(time.Now().UTC()), sess.ID,
		); err != nil {
			return SessionMessageOperation{}, fmt.Errorf("apply session message runtime options: %w", err)
		}
	}
	effectiveOptions := sessionMessageOptionsFromSession(sess)
	digest := sessionMessageRequestDigest(input.Text, effectiveOptions)
	optionsJSON, err := json.Marshal(effectiveOptions)
	if err != nil {
		return SessionMessageOperation{}, fmt.Errorf("marshal effective session options: %w", err)
	}

	operationID := uuid.NewString()
	now := time.Now().UTC()
	op = SessionMessageOperation{
		OperationID: operationID, TokenHash: tokenHash, OperatorID: input.OperatorID,
		SessionID: sess.ID, OperationKind: SessionMessageOperationKind, RequestDigest: digest, ExecutionOptions: effectiveOptions,
		ReceiptState: "queued", ProjectionPending: true, ProjectionText: input.Text, Created: true,
	}
	if sess.Status == protocol.StatusRunning {
		var position int
		if err := tx.QueryRowContext(ctx, `SELECT COALESCE(MAX(position), 0) + 1 FROM prompt_queue WHERE session_id = ?`, sess.ID).Scan(&position); err != nil {
			return SessionMessageOperation{}, fmt.Errorf("allocate session queue position: %w", err)
		}
		item := PromptQueueItem{ID: uuid.NewString(), SessionID: sess.ID, Position: position, Prompt: input.Text, Status: "queued", CreatedBy: input.OperatorID, CreatedAt: now, UpdatedAt: now}
		if _, err := tx.ExecContext(ctx,
			`INSERT INTO session_message_operations (operation_id, token_hash, operator_id, session_id, operation_kind, request_digest, execution_options_json, receipt_state, command_id, queue_item_id, projection_pending, created_at, updated_at)
			 VALUES (?, ?, ?, ?, ?, ?, ?, 'queued', NULL, ?, 1, ?, ?)`,
			operationID, tokenHash, input.OperatorID, sess.ID, SessionMessageOperationKind, digest, string(optionsJSON), item.ID, formatTime(now), formatTime(now),
		); err != nil {
			return SessionMessageOperation{}, fmt.Errorf("insert queued session message receipt: %w", err)
		}
		if _, err := tx.ExecContext(ctx,
			`INSERT INTO prompt_queue (id, session_id, position, prompt, status, created_by, operation_id, created_at, updated_at)
			 VALUES (?, ?, ?, ?, 'queued', ?, ?, ?, ?)`,
			item.ID, item.SessionID, item.Position, item.Prompt, nullString(item.CreatedBy), operationID, formatTime(now), formatTime(now),
		); err != nil {
			return SessionMessageOperation{}, fmt.Errorf("insert queued session message: %w", err)
		}
		op.QueueItemID, op.QueueItem = item.ID, &item
	} else {
		args, err := json.Marshal(protocol.SessionSendArgs{
			SessionID: sess.ID, NativeID: sess.NativeID, Engine: sess.Engine, Project: sess.Project,
			Text: input.Text, AccountSlot: sess.AccountSlot, AccountSlotExplicit: effectiveOptions.AccountSlotExplicit, RotationGroup: sess.RotationGroup,
			Model: sess.Model, Effort: sess.Effort, Mode: sess.Mode, WorkDir: sess.WorkDir, StartSeq: sess.LastSeq, EnableBidirectionalControl: true,
		})
		if err != nil {
			return SessionMessageOperation{}, fmt.Errorf("marshal accepted session message: %w", err)
		}
		command := CommandRecord{
			ID: uuid.NewString(), ClientToken: "session-op:" + operationID, NodeID: sess.NodeID, SessionID: sess.ID,
			Action: "session.send", Args: args, Status: "pending", CreatedBy: input.OperatorID, CreatedAt: now, UpdatedAt: now,
		}
		if _, err := tx.ExecContext(ctx,
			`INSERT INTO session_message_operations (operation_id, token_hash, operator_id, session_id, operation_kind, request_digest, execution_options_json, receipt_state, command_id, queue_item_id, projection_pending, created_at, updated_at)
			 VALUES (?, ?, ?, ?, ?, ?, ?, 'queued', ?, NULL, 1, ?, ?)`,
			operationID, tokenHash, input.OperatorID, sess.ID, SessionMessageOperationKind, digest, string(optionsJSON), command.ID, formatTime(now), formatTime(now),
		); err != nil {
			return SessionMessageOperation{}, fmt.Errorf("insert session message receipt: %w", err)
		}
		if _, err := tx.ExecContext(ctx,
			`INSERT INTO commands (id, client_token, node_id, session_id, action, args_json, status, error_code, message, output_json, created_by, created_at, updated_at, finished_at)
			 VALUES (?, ?, ?, ?, ?, ?, 'pending', '', '', '{}', ?, ?, ?, NULL)`,
			command.ID, command.ClientToken, command.NodeID, command.SessionID, command.Action, normalizeJSON(command.Args), nullString(command.CreatedBy), formatTime(now), formatTime(now),
		); err != nil {
			return SessionMessageOperation{}, fmt.Errorf("insert accepted session message command: %w", err)
		}
		op.CommandID, op.Command = command.ID, &command
	}
	if err := tx.Commit(); err != nil {
		return SessionMessageOperation{}, fmt.Errorf("commit session message operation: %w", err)
	}
	return op, nil
}

func legacySessionMessagePayload(command CommandRecord, input AcceptSessionMessageInput) (*PromptQueueItem, string, SessionMessageOptions, bool) {
	if command.CreatedBy != input.OperatorID || command.SessionID != input.SessionID {
		return nil, "", SessionMessageOptions{}, false
	}
	switch command.Action {
	case "session.send":
		var args protocol.SessionSendArgs
		if json.Unmarshal(command.Args, &args) != nil || args.Text != input.Text {
			return nil, "", SessionMessageOptions{}, false
		}
		legacyOptions := SessionMessageOptions{AccountSlot: args.AccountSlot, AccountSlotExplicit: args.AccountSlotExplicit, RotationGroup: args.RotationGroup, Model: args.Model, Effort: args.Effort, Mode: args.Mode}
		if !requestedOptionsMatch(input.Options, legacyOptions) {
			return nil, "", SessionMessageOptions{}, false
		}
		return nil, args.Text, legacyOptions, true
	case "session.queue":
		// The legacy row did not freeze execution options or link its eventual
		// command. Output JSON alone cannot establish a recoverable receipt.
		return nil, "", SessionMessageOptions{}, false
	default:
		return nil, "", SessionMessageOptions{}, false
	}
}

func sessionMessageOptionsFromSession(sess SessionRecord) SessionMessageOptions {
	return SessionMessageOptions{AccountSlot: sess.AccountSlot, AccountSlotExplicit: sess.AccountSlotExplicit || sess.AccountSlot > 0, RotationGroup: sess.RotationGroup, Model: sess.Model, Effort: sess.Effort, Mode: sess.Mode}
}

func requestedOptionsMatch(requested, effective SessionMessageOptions) bool {
	return ((!requested.AccountSlotExplicit && requested.AccountSlot == 0) ||
		(requested.AccountSlot == effective.AccountSlot && (requested.AccountSlot > 0 || effective.AccountSlotExplicit))) &&
		(requested.RotationGroup == "" || requested.RotationGroup == effective.RotationGroup) &&
		(requested.Model == "" || requested.Model == effective.Model) &&
		(requested.Effort == "" || requested.Effort == effective.Effort) &&
		(requested.Mode == "" || requested.Mode == effective.Mode)
}

func sessionMessageRequestDigest(text string, options SessionMessageOptions) string {
	requestBytes, _ := json.Marshal(sessionMessageDigest{Version: 1, Kind: SessionMessageOperationKind, Text: text, Options: options})
	digest := sha256.Sum256(append([]byte("agent-fleet/session-message-request/v1\x00"), requestBytes...))
	return hex.EncodeToString(digest[:])
}

func legacyReceiptState(status string) string {
	switch status {
	case "queued":
		return "queued"
	case "dispatched":
		return "dispatched"
	case "running":
		return "running"
	case "succeeded", "failed", "cancelled", "rejected", "timed_out":
		return status
	default:
		return "queued"
	}
}

func validSessionMessageToken(token string) bool {
	if len(token) < 1 || len(token) > 128 {
		return false
	}
	for i := 0; i < len(token); i++ {
		b := token[i]
		if !(b >= 'A' && b <= 'Z' || b >= 'a' && b <= 'z' || b >= '0' && b <= '9' || strings.ContainsRune("._:-", rune(b))) {
			return false
		}
	}
	return true
}

const sessionMessageOperationSelect = `SELECT operation_id, token_hash, operator_id, session_id, operation_kind, request_digest,
	execution_options_json, receipt_state, COALESCE(command_id, ''), COALESCE(queue_item_id, ''), projection_pending, created_at, updated_at
	FROM session_message_operations`

func scanSessionMessageOperation(row interface{ Scan(...any) error }) (SessionMessageOperation, error) {
	var op SessionMessageOperation
	var optionsJSON string
	var projectionPending int
	var createdAt, updatedAt string
	if err := row.Scan(&op.OperationID, &op.TokenHash, &op.OperatorID, &op.SessionID, &op.OperationKind, &op.RequestDigest,
		&optionsJSON, &op.ReceiptState, &op.CommandID, &op.QueueItemID, &projectionPending, &createdAt, &updatedAt); err != nil {
		return SessionMessageOperation{}, err
	}
	if err := json.Unmarshal([]byte(optionsJSON), &op.ExecutionOptions); err != nil {
		return SessionMessageOperation{}, fmt.Errorf("unmarshal session message execution options: %w", err)
	}
	op.ProjectionPending = projectionPending != 0
	if _, err := parseTime(createdAt); err != nil {
		return SessionMessageOperation{}, err
	}
	if _, err := parseTime(updatedAt); err != nil {
		return SessionMessageOperation{}, err
	}
	return op, nil
}

func loadOperationReceiptTx(ctx context.Context, tx *sql.Tx, op *SessionMessageOperation) error {
	if op.CommandID != "" {
		cmd, err := scanCommand(tx.QueryRowContext(ctx,
			`SELECT id, client_token, node_id, session_id, action, args_json, status, error_code, message, output_json, created_by, created_at, updated_at, finished_at FROM commands WHERE id = ?`, op.CommandID))
		if err == nil {
			op.Command = &cmd
			if op.ProjectionPending {
				var args protocol.SessionSendArgs
				if json.Unmarshal(cmd.Args, &args) == nil {
					op.ProjectionText = args.Text
				}
			}
		} else if !errors.Is(err, sql.ErrNoRows) {
			return fmt.Errorf("load session operation command: %w", err)
		}
	}
	if op.QueueItemID != "" {
		item, err := scanPromptQueueItem(tx.QueryRowContext(ctx,
			`SELECT id, session_id, position, prompt, status, created_by, created_at, updated_at FROM prompt_queue WHERE id = ?`, op.QueueItemID))
		if err == nil {
			op.QueueItem = &item
			if op.ProjectionPending {
				op.ProjectionText = item.Prompt
			}
		} else if !errors.Is(err, sql.ErrNoRows) {
			return fmt.Errorf("load session operation queue item: %w", err)
		}
	}
	return nil
}

func scanPromptQueueItem(row interface{ Scan(...any) error }) (PromptQueueItem, error) {
	var item PromptQueueItem
	var createdBy sql.NullString
	var createdAt, updatedAt string
	if err := row.Scan(&item.ID, &item.SessionID, &item.Position, &item.Prompt, &item.Status, &createdBy, &createdAt, &updatedAt); err != nil {
		return PromptQueueItem{}, err
	}
	item.CreatedBy = createdBy.String
	var err error
	if item.CreatedAt, err = parseTime(createdAt); err != nil {
		return PromptQueueItem{}, err
	}
	if item.UpdatedAt, err = parseTime(updatedAt); err != nil {
		return PromptQueueItem{}, err
	}
	return item, nil
}

func (s *Store) MarkSessionMessageProjectionComplete(ctx context.Context, operationID string) error {
	res, err := s.writer.ExecContext(ctx, `UPDATE session_message_operations SET projection_pending = 0, updated_at = ? WHERE operation_id = ?`, formatTime(time.Now().UTC()), operationID)
	if err != nil {
		return fmt.Errorf("mark session message projection complete: %w", err)
	}
	rows, err := res.RowsAffected()
	if err != nil {
		return fmt.Errorf("mark session message projection rows: %w", err)
	}
	if rows == 0 {
		return ErrNotFound
	}
	return nil
}

// createQueuedSessionMessageCommandTx is called by PopNextQueuedPrompt before
// the queue is claimed. Queue claim, frozen command, receipt link and lifecycle
// update commit together; a crash cannot leave a claimed row without a command.
func createQueuedSessionMessageCommandTx(ctx context.Context, tx *sql.Tx, item PromptQueueItem) (CommandRecord, error) {
	op, err := scanSessionMessageOperation(tx.QueryRowContext(ctx, sessionMessageOperationSelect+` WHERE operation_id = ? AND session_id = ? AND queue_item_id = ?`, item.OperationID, item.SessionID, item.ID))
	if err != nil {
		return CommandRecord{}, err
	}
	if op.CommandID != "" || op.ReceiptState != "queued" {
		return CommandRecord{}, ErrConflict
	}
	var disabled int
	if err := tx.QueryRowContext(ctx, `SELECT disabled FROM users WHERE id = ?`, op.OperatorID).Scan(&disabled); err != nil {
		return CommandRecord{}, err
	}
	if disabled != 0 {
		return CommandRecord{}, ErrOperatorUnauthorized
	}
	sess, err := scanSession(tx.QueryRowContext(ctx, `SELECT `+sessionSelectColumns+` FROM sessions WHERE id = ?`, item.SessionID))
	if err != nil {
		return CommandRecord{}, err
	}
	if sess.Status != protocol.StatusIdle || sess.NodeID == "" {
		return CommandRecord{}, ErrConflict
	}
	options := op.ExecutionOptions
	args, err := json.Marshal(protocol.SessionSendArgs{SessionID: sess.ID, NativeID: sess.NativeID, Engine: sess.Engine, Project: sess.Project, Text: item.Prompt,
		AccountSlot: options.AccountSlot, AccountSlotExplicit: options.AccountSlotExplicit, RotationGroup: options.RotationGroup, Model: options.Model, Effort: options.Effort, Mode: options.Mode, WorkDir: sess.WorkDir, StartSeq: sess.LastSeq, EnableBidirectionalControl: true})
	if err != nil {
		return CommandRecord{}, err
	}
	now := time.Now().UTC()
	command := CommandRecord{ID: uuid.NewString(), ClientToken: "session-op:" + op.OperationID, NodeID: sess.NodeID, SessionID: sess.ID, Action: "session.send", Args: args, Status: "pending", CreatedBy: op.OperatorID, CreatedAt: now, UpdatedAt: now}
	if _, err := tx.ExecContext(ctx, `INSERT INTO commands (id,client_token,node_id,session_id,action,args_json,status,error_code,message,output_json,created_by,created_at,updated_at,finished_at) VALUES (?,?,?,?,?,?,'pending','','','{}',?,?,?,NULL)`, command.ID, command.ClientToken, command.NodeID, command.SessionID, command.Action, string(args), command.CreatedBy, formatTime(now), formatTime(now)); err != nil {
		return CommandRecord{}, err
	}
	if _, err := tx.ExecContext(ctx, `UPDATE session_message_operations SET command_id = ?, updated_at = ? WHERE operation_id = ?`, command.ID, formatTime(now), op.OperationID); err != nil {
		return CommandRecord{}, err
	}
	if _, err := tx.ExecContext(ctx, `UPDATE sessions SET status = 'running', updated_at = ? WHERE id = ?`, formatTime(now), sess.ID); err != nil {
		return CommandRecord{}, err
	}
	return command, nil
}

func (s *Store) ListPendingSessionMessageProjections(ctx context.Context, limit int) ([]SessionMessageOperation, error) {
	if limit < 1 {
		limit = 100
	}
	if limit > 500 {
		limit = 500
	}
	rows, err := s.reader.QueryContext(ctx,
		sessionMessageOperationSelect+` WHERE projection_pending = 1 ORDER BY created_at ASC LIMIT ?`, limit)
	if err != nil {
		return nil, fmt.Errorf("list pending session message projections: %w", err)
	}
	defer rows.Close()
	var out []SessionMessageOperation
	for rows.Next() {
		op, err := scanSessionMessageOperation(rows)
		if err != nil {
			return nil, fmt.Errorf("scan pending session message projection: %w", err)
		}
		if err := loadOperationReceiptDB(ctx, s.reader, &op); err != nil {
			return nil, err
		}
		out = append(out, op)
	}
	if err := rows.Err(); err != nil {
		return nil, fmt.Errorf("iterate pending session message projections: %w", err)
	}
	return out, nil
}

// ListQueuedSessionMessageCommands returns only never-attempted durable message
// commands for a reconnecting owner node. dispatch_unknown is intentionally
// excluded because its delivery outcome cannot be recovered safely.
func (s *Store) ListQueuedSessionMessageCommands(ctx context.Context, nodeID string, limit int) ([]CommandRecord, error) {
	if strings.TrimSpace(nodeID) == "" {
		return nil, errors.New("node id is required")
	}
	if limit < 1 {
		limit = 100
	}
	if limit > 500 {
		limit = 500
	}
	rows, err := s.reader.QueryContext(ctx, `SELECT c.id,c.client_token,c.node_id,c.session_id,c.action,c.args_json,c.status,c.error_code,c.message,c.output_json,c.created_by,c.created_at,c.updated_at,c.finished_at
	 FROM commands c JOIN session_message_operations op ON op.command_id=c.id
	 WHERE c.node_id=? AND c.status='pending' AND op.receipt_state='queued' ORDER BY c.created_at ASC,c.id ASC LIMIT ?`, nodeID, limit)
	if err != nil {
		return nil, fmt.Errorf("list queued session message commands: %w", err)
	}
	defer rows.Close()
	out := make([]CommandRecord, 0, limit)
	for rows.Next() {
		cmd, err := scanCommand(rows)
		if err != nil {
			return nil, err
		}
		out = append(out, cmd)
	}
	if err := rows.Err(); err != nil {
		return nil, err
	}
	return out, nil
}

func loadOperationReceiptDB(ctx context.Context, db *sql.DB, op *SessionMessageOperation) error {
	if op.CommandID != "" {
		cmd, err := scanCommand(db.QueryRowContext(ctx,
			`SELECT id, client_token, node_id, session_id, action, args_json, status, error_code, message, output_json, created_by, created_at, updated_at, finished_at FROM commands WHERE id = ?`, op.CommandID))
		if err == nil {
			op.Command = &cmd
			var args protocol.SessionSendArgs
			if json.Unmarshal(cmd.Args, &args) == nil {
				op.ProjectionText = args.Text
			}
		} else if !errors.Is(err, sql.ErrNoRows) {
			return fmt.Errorf("load pending operation command: %w", err)
		}
	}
	if op.QueueItemID != "" {
		item, err := scanPromptQueueItem(db.QueryRowContext(ctx,
			`SELECT id, session_id, position, prompt, status, created_by, created_at, updated_at FROM prompt_queue WHERE id = ?`, op.QueueItemID))
		if err == nil {
			op.QueueItem, op.ProjectionText = &item, item.Prompt
		} else if !errors.Is(err, sql.ErrNoRows) {
			return fmt.Errorf("load pending operation queue item: %w", err)
		}
	}
	return nil
}

func (s *Store) SetSessionMessageReceiptState(ctx context.Context, operationID, state string) error {
	if strings.TrimSpace(operationID) == "" || !validSessionMessageReceiptState(state) {
		return errors.New("invalid session message receipt state")
	}
	tx, err := s.writer.BeginTx(ctx, nil)
	if err != nil {
		return fmt.Errorf("begin session message receipt update: %w", err)
	}
	defer func() { _ = tx.Rollback() }()
	op, err := scanSessionMessageOperation(tx.QueryRowContext(ctx, sessionMessageOperationSelect+` WHERE operation_id = ?`, operationID))
	if err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return ErrNotFound
		}
		return fmt.Errorf("load session message receipt: %w", err)
	}
	if !legalSessionMessageReceiptTransition(op.ReceiptState, state) {
		return tx.Commit()
	}
	if _, err := tx.ExecContext(ctx, `UPDATE session_message_operations SET receipt_state = ?, updated_at = ? WHERE operation_id = ?`, state, formatTime(time.Now().UTC()), operationID); err != nil {
		return fmt.Errorf("update session message receipt state: %w", err)
	}
	if err := tx.Commit(); err != nil {
		return fmt.Errorf("commit session message receipt state: %w", err)
	}
	return nil
}

// RejectCommandDispatch records a deterministic pre-send rejection. The command
// and its linked operation move together so clients never observe a dispatch
// uncertainty when the Hub deliberately withheld the socket write.
func (s *Store) RejectCommandDispatch(ctx context.Context, commandID, errorCode, message string) error {
	if strings.TrimSpace(commandID) == "" {
		return errors.New("command id is required")
	}
	if strings.TrimSpace(errorCode) == "" {
		return errors.New("error code is required")
	}
	tx, err := s.writer.BeginTx(ctx, nil)
	if err != nil {
		return fmt.Errorf("begin command dispatch rejection: %w", err)
	}
	defer func() { _ = tx.Rollback() }()
	now := formatTime(time.Now().UTC())
	res, err := tx.ExecContext(ctx, `UPDATE commands
		 SET status='rejected', error_code=?, message=?, finished_at=?, updated_at=?
		 WHERE id=? AND status IN ('pending','dispatch_unknown','queued')`,
		errorCode, message, now, now, commandID)
	if err != nil {
		return fmt.Errorf("reject command dispatch: %w", err)
	}
	changed, err := res.RowsAffected()
	if err != nil {
		return fmt.Errorf("read command dispatch rejection: %w", err)
	}
	if changed == 0 {
		var status string
		if err := tx.QueryRowContext(ctx, `SELECT status FROM commands WHERE id=?`, commandID).Scan(&status); err != nil {
			if errors.Is(err, sql.ErrNoRows) {
				return ErrNotFound
			}
			return fmt.Errorf("load command dispatch rejection: %w", err)
		}
		// A terminal receipt won the race; leave it intact and make the
		// operation projection converge to the same terminal state below.
		if isTerminalCommandStatus(status) {
			if err := tx.Commit(); err != nil {
				return fmt.Errorf("commit unchanged command dispatch rejection: %w", err)
			}
			return nil
		}
		return ErrConflict
	}
	if _, err := tx.ExecContext(ctx, `UPDATE session_message_operations
		 SET receipt_state='rejected', updated_at=?
		 WHERE command_id=? AND receipt_state IN ('queued','dispatch_unknown','dispatched','running')`, now, commandID); err != nil {
		return fmt.Errorf("reject linked session message receipt: %w", err)
	}
	if err := tx.Commit(); err != nil {
		return fmt.Errorf("commit command dispatch rejection: %w", err)
	}
	return nil
}

// RollbackSessionMessageDispatchClaim reopens a durable message command after
// the Hub proved that a reconnect replaced the expected socket before any
// frame could be written. The conditional updates preserve a concurrent node
// receipt or terminal transition and therefore never create a second send.
func (s *Store) RollbackSessionMessageDispatchClaim(ctx context.Context, commandID string) (bool, error) {
	if strings.TrimSpace(commandID) == "" {
		return false, errors.New("command id is required")
	}
	tx, err := s.writer.BeginTx(ctx, nil)
	if err != nil {
		return false, fmt.Errorf("begin dispatch claim rollback: %w", err)
	}
	defer func() { _ = tx.Rollback() }()
	var operationID string
	if err := tx.QueryRowContext(ctx, `SELECT operation_id FROM session_message_operations WHERE command_id=?`, commandID).Scan(&operationID); err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return false, nil
		}
		return false, fmt.Errorf("lookup dispatch claim rollback: %w", err)
	}
	now := formatTime(time.Now().UTC())
	res, err := tx.ExecContext(ctx, `UPDATE commands SET status='pending', updated_at=? WHERE id=? AND status='dispatch_unknown'`, now, commandID)
	if err != nil {
		return false, fmt.Errorf("rollback dispatch claim command: %w", err)
	}
	changed, err := res.RowsAffected()
	if err != nil {
		return false, fmt.Errorf("read dispatch claim rollback: %w", err)
	}
	if changed != 1 {
		if err := tx.Commit(); err != nil {
			return false, fmt.Errorf("commit unchanged dispatch claim rollback: %w", err)
		}
		return false, nil
	}
	res, err = tx.ExecContext(ctx, `UPDATE session_message_operations SET receipt_state='queued', updated_at=? WHERE operation_id=? AND command_id=? AND receipt_state='dispatch_unknown'`, now, operationID, commandID)
	if err != nil {
		return false, fmt.Errorf("rollback dispatch claim receipt: %w", err)
	}
	receiptChanged, err := res.RowsAffected()
	if err != nil {
		return false, fmt.Errorf("read dispatch claim receipt rollback: %w", err)
	}
	if receiptChanged != 1 {
		return false, ErrConflict
	}
	if err := tx.Commit(); err != nil {
		return false, fmt.Errorf("commit dispatch claim rollback: %w", err)
	}
	return true, nil
}

// ClaimSessionMessageDispatch is the durable at-most-once send boundary. Only
// a still-pending command may be claimed; a receipt racing ahead suppresses it.
func (s *Store) ClaimSessionMessageDispatch(ctx context.Context, commandID string) (bool, error) {
	tx, err := s.writer.BeginTx(ctx, nil)
	if err != nil {
		return false, err
	}
	defer func() { _ = tx.Rollback() }()
	var opID string
	err = tx.QueryRowContext(ctx, `SELECT operation_id FROM session_message_operations WHERE command_id = ?`, commandID).Scan(&opID)
	if errors.Is(err, sql.ErrNoRows) {
		return true, nil
	}
	if err != nil {
		return false, err
	}
	res, err := tx.ExecContext(ctx, `UPDATE commands SET status='dispatch_unknown',updated_at=? WHERE id=? AND status='pending'`, formatTime(time.Now().UTC()), commandID)
	if err != nil {
		return false, err
	}
	n, err := res.RowsAffected()
	if err != nil {
		return false, err
	}
	if n == 0 {
		return false, tx.Commit()
	}
	if _, err := tx.ExecContext(ctx, `UPDATE session_message_operations SET receipt_state='dispatch_unknown',updated_at=? WHERE operation_id=? AND receipt_state='queued'`, formatTime(time.Now().UTC()), opID); err != nil {
		return false, err
	}
	if err := tx.Commit(); err != nil {
		return false, err
	}
	return true, nil
}

// ClaimPendingSessionAnswerDispatch is the durable at-most-once send boundary
// for answers to native permission/question requests. A replay or node reconnect
// may retry only while the command remains pending; moving it to dispatch_unknown
// before writing to the socket prevents a concurrent caller from sending twice.
func (s *Store) ClaimPendingSessionAnswerDispatch(ctx context.Context, commandID string) (bool, error) {
	if strings.TrimSpace(commandID) == "" {
		return false, errors.New("command id is required")
	}
	tx, err := s.writer.BeginTx(ctx, nil)
	if err != nil {
		return false, fmt.Errorf("begin session answer dispatch claim: %w", err)
	}
	defer func() { _ = tx.Rollback() }()

	res, err := tx.ExecContext(ctx, `UPDATE commands SET status='dispatch_unknown',updated_at=? WHERE id=? AND action='session.answer' AND status='pending'`, formatTime(time.Now().UTC()), commandID)
	if err != nil {
		return false, fmt.Errorf("claim session answer dispatch: %w", err)
	}
	changed, err := res.RowsAffected()
	if err != nil {
		return false, fmt.Errorf("read session answer dispatch claim: %w", err)
	}
	if err := tx.Commit(); err != nil {
		return false, fmt.Errorf("commit session answer dispatch claim: %w", err)
	}
	return changed == 1, nil
}

// RollbackSessionAnswerDispatchClaim reopens an answer only when the Hub
// proved that a reconnect replaced the expected socket before the frame could
// be written. Ordinary write failures remain dispatch_unknown.
func (s *Store) RollbackSessionAnswerDispatchClaim(ctx context.Context, commandID string) (bool, error) {
	if strings.TrimSpace(commandID) == "" {
		return false, errors.New("command id is required")
	}
	tx, err := s.writer.BeginTx(ctx, nil)
	if err != nil {
		return false, fmt.Errorf("begin session answer claim rollback: %w", err)
	}
	defer func() { _ = tx.Rollback() }()
	res, err := tx.ExecContext(ctx, `UPDATE commands SET status='pending',updated_at=? WHERE id=? AND action='session.answer' AND status='dispatch_unknown'`, formatTime(time.Now().UTC()), commandID)
	if err != nil {
		return false, fmt.Errorf("rollback session answer claim: %w", err)
	}
	changed, err := res.RowsAffected()
	if err != nil {
		return false, fmt.Errorf("read session answer claim rollback: %w", err)
	}
	if err := tx.Commit(); err != nil {
		return false, fmt.Errorf("commit session answer claim rollback: %w", err)
	}
	return changed == 1, nil
}

// ListQueuedSessionAnswerCommands recovers accepted answer commands that were
// committed before their first dispatch attempt. Ambiguous prior attempts are
// intentionally excluded by the pending-only predicate.
func (s *Store) ListQueuedSessionAnswerCommands(ctx context.Context, nodeID string, limit int) ([]CommandRecord, error) {
	if strings.TrimSpace(nodeID) == "" {
		return nil, errors.New("node id is required")
	}
	if limit < 1 {
		limit = 100
	}
	if limit > 500 {
		limit = 500
	}
	rows, err := s.reader.QueryContext(ctx, `SELECT id,client_token,node_id,session_id,action,args_json,status,error_code,message,output_json,created_by,created_at,updated_at,finished_at
	 FROM commands WHERE node_id=? AND action='session.answer' AND status='pending' ORDER BY created_at ASC,id ASC LIMIT ?`, nodeID, limit)
	if err != nil {
		return nil, fmt.Errorf("list queued session answer commands: %w", err)
	}
	defer rows.Close()
	commands := make([]CommandRecord, 0, limit)
	for rows.Next() {
		command, err := scanCommand(rows)
		if err != nil {
			return nil, fmt.Errorf("scan queued session answer command: %w", err)
		}
		commands = append(commands, command)
	}
	if err := rows.Err(); err != nil {
		return nil, fmt.Errorf("iterate queued session answer commands: %w", err)
	}
	return commands, nil
}

func (s *Store) markCommandDispatched(ctx context.Context, id string) error {
	tx, err := s.writer.BeginTx(ctx, nil)
	if err != nil {
		return err
	}
	defer func() { _ = tx.Rollback() }()
	now := formatTime(time.Now().UTC())
	res, err := tx.ExecContext(ctx, `UPDATE commands SET status='dispatched',updated_at=? WHERE id=? AND status IN ('pending','dispatch_unknown')`, now, id)
	if err != nil {
		return err
	}
	changed, err := res.RowsAffected()
	if err != nil {
		return err
	}
	if changed == 0 {
		var exists int
		if err := tx.QueryRowContext(ctx, `SELECT 1 FROM commands WHERE id=?`, id).Scan(&exists); errors.Is(err, sql.ErrNoRows) {
			return ErrNotFound
		} else if err != nil {
			return err
		}
		return tx.Commit()
	}
	if _, err := tx.ExecContext(ctx, `UPDATE session_message_operations SET receipt_state='dispatched',updated_at=? WHERE command_id=? AND receipt_state IN ('queued','dispatch_unknown')`, now, id); err != nil {
		return err
	}
	return tx.Commit()
}

func validSessionMessageReceiptState(state string) bool {
	switch state {
	case "queued", "dispatched", "dispatch_unknown", "running", "succeeded", "failed", "cancelled", "rejected", "timed_out":
		return true
	default:
		return false
	}
}

func legalSessionMessageReceiptTransition(current, next string) bool {
	if current == next {
		return false
	}
	switch current {
	case "queued":
		return next == "dispatched" || next == "dispatch_unknown" || next == "running" || isTerminalCommandStatus(next)
	case "dispatched", "dispatch_unknown":
		return next == "running" || next == "dispatched" || next == "dispatch_unknown" || isTerminalCommandStatus(next)
	case "running":
		return isTerminalCommandStatus(next)
	default:
		return false
	}
}
