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

type SessionRecord struct {
	ID           string                       `json:"id"`
	NodeID       string                       `json:"node_id,omitempty"`
	Source       protocol.SessionSource       `json:"source"`
	Engine       protocol.Engine              `json:"engine"`
	Project      string                       `json:"project,omitempty"`
	NativeID     string                       `json:"native_id,omitempty"`
	AccountSlot  int                          `json:"account_slot,omitempty"`
	Title        string                       `json:"title"`
	Status       protocol.SessionStatus       `json:"status"`
	Capabilities protocol.SessionCapabilities `json:"capabilities"`
	UseWorktree  bool                         `json:"use_worktree,omitempty"`
	LastSeq      int64                        `json:"last_seq"`
	CreatedAt    time.Time                    `json:"created_at"`
	UpdatedAt    time.Time                    `json:"updated_at"`
}

type SessionFilter struct {
	NodeID string
	Source protocol.SessionSource
	Engine protocol.Engine
	Status protocol.SessionStatus
	Limit  int
}

type PromptQueueItem struct {
	ID        string    `json:"id"`
	SessionID string    `json:"session_id"`
	Position  int       `json:"position"`
	Prompt    string    `json:"prompt"`
	Status    string    `json:"status"`
	CreatedBy string    `json:"created_by,omitempty"`
	CreatedAt time.Time `json:"created_at"`
	UpdatedAt time.Time `json:"updated_at"`
}

type CommandRecord struct {
	ID          string          `json:"id"`
	ClientToken string          `json:"client_token"`
	NodeID      string          `json:"node_id"`
	SessionID   string          `json:"session_id,omitempty"`
	Action      string          `json:"action"`
	Args        json.RawMessage `json:"args,omitempty"`
	Status      string          `json:"status"`
	ErrorCode   string          `json:"error_code,omitempty"`
	Message     string          `json:"message,omitempty"`
	Output      json.RawMessage `json:"output,omitempty"`
	CreatedBy   string          `json:"created_by,omitempty"`
	CreatedAt   time.Time       `json:"created_at"`
	UpdatedAt   time.Time       `json:"updated_at"`
	FinishedAt  *time.Time      `json:"finished_at,omitempty"`
}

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

func (s *Store) UpsertSession(ctx context.Context, sess SessionRecord) (SessionRecord, error) {
	now := time.Now().UTC()
	if sess.ID == "" {
		sess.ID = uuid.NewString()
	}
	if sess.Status == "" {
		sess.Status = protocol.StatusIdle
	}
	if sess.CreatedAt.IsZero() {
		sess.CreatedAt = now
	}
	if sess.UpdatedAt.IsZero() {
		sess.UpdatedAt = now
	}

	capsBytes, err := json.Marshal(sess.Capabilities)
	if err != nil {
		return SessionRecord{}, fmt.Errorf("marshal session capabilities: %w", err)
	}
	useWorktree := 0
	if sess.UseWorktree {
		useWorktree = 1
	}

	_, err = s.writer.ExecContext(ctx,
		`INSERT INTO sessions (
		     id, node_id, source, engine, project, native_id, account_slot, title,
		     status, capabilities_json, use_worktree, last_seq, created_at, updated_at
		 ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
		 ON CONFLICT(id) DO UPDATE SET
		     node_id = excluded.node_id,
		     source = excluded.source,
		     engine = excluded.engine,
		     project = excluded.project,
		     native_id = excluded.native_id,
		     account_slot = excluded.account_slot,
		     title = excluded.title,
		     status = excluded.status,
		     capabilities_json = excluded.capabilities_json,
		     use_worktree = excluded.use_worktree,
		     last_seq = MAX(sessions.last_seq, excluded.last_seq),
		     updated_at = excluded.updated_at`,
		sess.ID, nullString(sess.NodeID), string(sess.Source), string(sess.Engine),
		sess.Project, sess.NativeID, sess.AccountSlot, sess.Title,
		string(sess.Status), string(capsBytes), useWorktree, sess.LastSeq,
		formatTime(sess.CreatedAt), formatTime(sess.UpdatedAt),
	)
	if err != nil {
		return SessionRecord{}, fmt.Errorf("upsert session: %w", err)
	}
	return sess, nil
}

func scanSession(row interface{ Scan(...any) error }) (SessionRecord, error) {
	var (
		s           SessionRecord
		nodeID      sql.NullString
		source      string
		engine      string
		status      string
		capsJSON    string
		useWorktree int
		createdAt   string
		updatedAt   string
	)
	if err := row.Scan(
		&s.ID, &nodeID, &source, &engine, &s.Project, &s.NativeID, &s.AccountSlot,
		&s.Title, &status, &capsJSON, &useWorktree, &s.LastSeq, &createdAt, &updatedAt,
	); err != nil {
		return SessionRecord{}, err
	}
	s.NodeID = nodeID.String
	s.Source = protocol.SessionSource(source)
	s.Engine = protocol.Engine(engine)
	s.Status = protocol.SessionStatus(status)
	s.UseWorktree = useWorktree != 0
	if capsJSON != "" {
		if err := json.Unmarshal([]byte(capsJSON), &s.Capabilities); err != nil {
			return SessionRecord{}, fmt.Errorf("unmarshal session capabilities: %w", err)
		}
	}
	var err error
	if s.CreatedAt, err = parseTime(createdAt); err != nil {
		return SessionRecord{}, err
	}
	if s.UpdatedAt, err = parseTime(updatedAt); err != nil {
		return SessionRecord{}, err
	}
	return s, nil
}

func (s *Store) GetSession(ctx context.Context, id string) (SessionRecord, error) {
	row := s.reader.QueryRowContext(ctx,
		`SELECT id, node_id, source, engine, project, native_id, account_slot, title,
		        status, capabilities_json, use_worktree, last_seq, created_at, updated_at
		 FROM sessions WHERE id = ?`, id,
	)
	sess, err := scanSession(row)
	if err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return SessionRecord{}, ErrNotFound
		}
		return SessionRecord{}, fmt.Errorf("get session: %w", err)
	}
	return sess, nil
}

func (s *Store) ListSessions(ctx context.Context, filter SessionFilter) ([]SessionRecord, error) {
	var clauses []string
	var args []any

	if filter.NodeID != "" {
		clauses = append(clauses, "node_id = ?")
		args = append(args, filter.NodeID)
	}
	if filter.Source != "" {
		clauses = append(clauses, "source = ?")
		args = append(args, string(filter.Source))
	}
	if filter.Engine != "" {
		clauses = append(clauses, "engine = ?")
		args = append(args, string(filter.Engine))
	}
	if filter.Status != "" {
		clauses = append(clauses, "status = ?")
		args = append(args, string(filter.Status))
	}

	query := `SELECT id, node_id, source, engine, project, native_id, account_slot, title,
	                 status, capabilities_json, use_worktree, last_seq, created_at, updated_at
	          FROM sessions`
	if len(clauses) > 0 {
		query += " WHERE " + strings.Join(clauses, " AND ")
	}
	query += " ORDER BY updated_at DESC"
	if filter.Limit > 0 {
		query += " LIMIT ?"
		args = append(args, filter.Limit)
	}

	rows, err := s.reader.QueryContext(ctx, query, args...)
	if err != nil {
		return nil, fmt.Errorf("list sessions: %w", err)
	}
	defer rows.Close()

	var out []SessionRecord
	for rows.Next() {
		sess, err := scanSession(rows)
		if err != nil {
			return nil, fmt.Errorf("scan session: %w", err)
		}
		out = append(out, sess)
	}
	if err := rows.Err(); err != nil {
		return nil, fmt.Errorf("iterate sessions: %w", err)
	}
	return out, nil
}

func (s *Store) UpdateSessionStatus(ctx context.Context, id string, status protocol.SessionStatus, lastSeq int64) error {
	now := formatTime(time.Now().UTC())
	res, err := s.writer.ExecContext(ctx,
		`UPDATE sessions
		 SET status = ?,
		     last_seq = CASE WHEN ? > last_seq THEN ? ELSE last_seq END,
		     updated_at = ?
		 WHERE id = ?`,
		string(status), lastSeq, lastSeq, now, id,
	)
	if err != nil {
		return fmt.Errorf("update session status: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return fmt.Errorf("update session status rows: %w", err)
	}
	if n == 0 {
		return ErrNotFound
	}
	return nil
}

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

func (s *Store) UpdatePromptQueueItem(ctx context.Context, id, status, prompt string, position int) error {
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
	args = append(args, formatTime(time.Now().UTC()), id)

	query := "UPDATE prompt_queue SET " + strings.Join(sets, ", ") + " WHERE id = ?"
	res, err := s.writer.ExecContext(ctx, query, args...)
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
	return nil
}

func (s *Store) DeletePromptQueueItem(ctx context.Context, id string) error {
	res, err := s.writer.ExecContext(ctx, `DELETE FROM prompt_queue WHERE id = ?`, id)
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
	return nil
}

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

func (s *Store) UpdateCommandStatus(ctx context.Context, id, status, errorCode, message string, output json.RawMessage, finishedAt *time.Time) error {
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
