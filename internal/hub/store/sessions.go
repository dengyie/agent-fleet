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

var ErrCommandOwnershipOrState = errors.New("command ownership or terminal state mismatch")

type SessionRecord struct {
	ClientVersion  string                           `json:"client_version,omitempty"`
	StartedAt      *time.Time                       `json:"started_at,omitempty"`
	EndedAt        *time.Time                       `json:"ended_at,omitempty"`
	Evidence       protocol.SessionMetadataEvidence `json:"evidence"`
	CaptureQuality string                           `json:"capture_quality"`

	ID                  string                       `json:"id"`
	NodeID              string                       `json:"node_id,omitempty"`
	Source              protocol.SessionSource       `json:"source"`
	Engine              protocol.Engine              `json:"engine"`
	Project             string                       `json:"project,omitempty"`
	NativeID            string                       `json:"native_id,omitempty"`
	WorkDir             string                       `json:"work_dir,omitempty"`
	AccountSlot         int                          `json:"account_slot,omitempty"`
	AccountSlotExplicit bool                         `json:"account_slot_explicit,omitempty"`
	RotationGroup       string                       `json:"rotation_group,omitempty"`
	Model               string                       `json:"model,omitempty"`
	Effort              string                       `json:"effort,omitempty"`
	Mode                string                       `json:"mode,omitempty"`
	Title               string                       `json:"title"`
	Status              protocol.SessionStatus       `json:"status"`
	Capabilities        protocol.SessionCapabilities `json:"capabilities"`
	UseWorktree         bool                         `json:"use_worktree,omitempty"`
	LastSeq             int64                        `json:"last_seq"`
	Archived            bool                         `json:"archived,omitempty"`
	ArchivedAt          *time.Time                   `json:"archived_at,omitempty"`
	CreatedAt           time.Time                    `json:"created_at"`
	UpdatedAt           time.Time                    `json:"updated_at"`
}

type DiscoveredSessionInput struct {
	ClientVersion  string                           `json:"client_version,omitempty"`
	StartedAt      *time.Time                       `json:"started_at,omitempty"`
	EndedAt        *time.Time                       `json:"ended_at,omitempty"`
	Evidence       protocol.SessionMetadataEvidence `json:"evidence"`
	CaptureQuality string                           `json:"capture_quality"`

	NativeID      string                       `json:"native_id"`
	Engine        protocol.Engine              `json:"engine"`
	Project       string                       `json:"project,omitempty"`
	Title         string                       `json:"title"`
	Status        protocol.SessionStatus       `json:"status"`
	AccountSlot   int                          `json:"account_slot,omitempty"`
	RotationGroup string                       `json:"rotation_group,omitempty"`
	Model         string                       `json:"model,omitempty"`
	Effort        string                       `json:"effort,omitempty"`
	Mode          string                       `json:"mode,omitempty"`
	WorkDir       string                       `json:"work_dir,omitempty"`
	Capabilities  protocol.SessionCapabilities `json:"capabilities"`
	UpdatedAt     time.Time                    `json:"updated_at"`
}

type SessionFilter struct {
	NodeID          string
	Source          protocol.SessionSource
	Engine          protocol.Engine
	Status          protocol.SessionStatus
	IncludeArchived bool
	Limit           int
}

type SessionDirectoryPage struct {
	Sessions    []SessionRecord
	Generation  string
	SnapshotSeq int64
	LastSeq     int64
	HasMore     bool
}

// ListSessionDirectoryPage reads a bounded immutable-membership page. Session
// fields remain current, while directory sequence and snapshot ceiling do not
// move when a row is updated or a new session is inserted.
func (s *Store) ListSessionDirectoryPage(ctx context.Context, generation string, snapshotSeq, lastSeq int64, limit int) (SessionDirectoryPage, error) {
	if limit < 1 {
		limit = 50
	}
	if limit > 200 {
		limit = 200
	}
	tx, err := s.reader.BeginTx(ctx, nil)
	if err != nil {
		return SessionDirectoryPage{}, err
	}
	defer func() { _ = tx.Rollback() }()
	page := SessionDirectoryPage{}
	if err := tx.QueryRowContext(ctx, `SELECT cursor_generation FROM directory_metadata WHERE id=1`).Scan(&page.Generation); err != nil {
		return page, err
	}
	var highWater int64
	// sqlite_sequence retains the allocation high-water mark even if the newest
	// session is later deleted, so a valid snapshot cursor never looks future.
	if err := tx.QueryRowContext(ctx, `SELECT COALESCE((SELECT seq FROM sqlite_sequence WHERE name='session_directory'),0)`).Scan(&highWater); err != nil {
		return page, err
	}
	if generation != "" && generation != page.Generation {
		return page, ErrCursorExpired
	}
	if generation == "" {
		snapshotSeq = highWater
	}
	if snapshotSeq < 0 || snapshotSeq > highWater || lastSeq < 0 || lastSeq > snapshotSeq {
		return page, ErrNotFound
	}
	page.SnapshotSeq = snapshotSeq
	const prefixedSessionColumns = `s.id, s.node_id, s.source, s.engine, s.project, s.native_id, s.work_dir, s.account_slot, s.account_slot_explicit,
		s.rotation_group, s.model, s.effort, s.mode, s.title,
		s.status, s.capabilities_json, s.use_worktree, s.last_seq, s.archived, s.archived_at, s.created_at, s.updated_at, s.client_version, s.native_started_at, s.native_ended_at, s.evidence_json, s.capture_quality`
	query := `SELECT d.seq, ` + prefixedSessionColumns + `
		FROM session_directory d
		JOIN sessions s ON s.id = d.session_id
		WHERE d.seq <= ?`
	args := []any{snapshotSeq}
	if lastSeq > 0 {
		query += ` AND d.seq < ?`
		args = append(args, lastSeq)
	}
	query += ` ORDER BY d.seq DESC LIMIT ?`
	args = append(args, limit+1)
	rows, err := tx.QueryContext(ctx, query, args...)
	if err != nil {
		return page, err
	}
	type dirSessionRow struct {
		seq  int64
		sess SessionRecord
	}
	var joined []dirSessionRow
	for rows.Next() {
		var (
			seq             int64
			sess            SessionRecord
			nodeID          sql.NullString
			source          string
			engine          string
			status          string
			capsJSON        string
			evidenceJSON    string
			createdAt       string
			updatedAt       string
			archived        int
			archivedAt      sql.NullString
			useWorktree     int
			accountSlotExp  int
			clientVersion   sql.NullString
			nativeStartedAt sql.NullString
			nativeEndedAt   sql.NullString
		)
		if err := rows.Scan(
			&seq,
			&sess.ID, &nodeID, &source, &engine, &sess.Project, &sess.NativeID, &sess.WorkDir,
			&sess.AccountSlot, &accountSlotExp, &sess.RotationGroup, &sess.Model, &sess.Effort, &sess.Mode, &sess.Title,
			&status, &capsJSON, &useWorktree, &sess.LastSeq, &archived, &archivedAt, &createdAt, &updatedAt,
			&clientVersion, &nativeStartedAt, &nativeEndedAt, &evidenceJSON, &sess.CaptureQuality,
		); err != nil {
			_ = rows.Close()
			return page, err
		}
		sess.NodeID = nodeID.String
		sess.Source = protocol.SessionSource(source)
		sess.Engine = protocol.Engine(engine)
		sess.Status = protocol.SessionStatus(status)
		sess.ClientVersion = clientVersion.String
		sess.UseWorktree = useWorktree != 0
		sess.AccountSlotExplicit = accountSlotExp != 0
		sess.Archived = archived != 0
		if capsJSON != "" {
			if err := json.Unmarshal([]byte(capsJSON), &sess.Capabilities); err != nil {
				_ = rows.Close()
				return page, fmt.Errorf("unmarshal session capabilities: %w", err)
			}
		}
		if evidenceJSON != "" {
			if err := json.Unmarshal([]byte(evidenceJSON), &sess.Evidence); err != nil {
				_ = rows.Close()
				return page, fmt.Errorf("invalid session evidence")
			}
		}
		sess.Evidence = protocol.NormalizeSessionMetadataEvidence(sess.Evidence)
		if sess.ArchivedAt, err = parseNullTime(archivedAt); err != nil {
			_ = rows.Close()
			return page, err
		}
		if sess.StartedAt, err = parseNullTime(nativeStartedAt); err != nil {
			_ = rows.Close()
			return page, err
		}
		if sess.EndedAt, err = parseNullTime(nativeEndedAt); err != nil {
			_ = rows.Close()
			return page, err
		}
		sess.CreatedAt, err = parseTime(createdAt)
		if err != nil {
			_ = rows.Close()
			return page, err
		}
		sess.UpdatedAt, err = parseTime(updatedAt)
		if err != nil {
			_ = rows.Close()
			return page, err
		}
		joined = append(joined, dirSessionRow{seq: seq, sess: sess})
	}
	if err := rows.Err(); err != nil {
		_ = rows.Close()
		return page, err
	}
	_ = rows.Close()
	if len(joined) > limit {
		page.HasMore = true
		joined = joined[:limit]
	}
	page.Sessions = make([]SessionRecord, 0, len(joined))
	for _, item := range joined {
		page.Sessions = append(page.Sessions, item.sess)
		page.LastSeq = item.seq
	}
	if err := tx.Commit(); err != nil {
		return SessionDirectoryPage{}, err
	}
	return page, nil
}

const sessionSelectColumns = `id, node_id, source, engine, project, native_id, work_dir, account_slot, account_slot_explicit,
	rotation_group, model, effort, mode, title,
	status, capabilities_json, use_worktree, last_seq, archived, archived_at, created_at, updated_at, client_version, native_started_at, native_ended_at, evidence_json, capture_quality`

type PromptQueueItem struct {
	ID          string         `json:"id"`
	SessionID   string         `json:"session_id"`
	OperationID string         `json:"-"`
	Command     *CommandRecord `json:"-"`
	Position    int            `json:"position"`
	Prompt      string         `json:"prompt"`
	Status      string         `json:"status"`
	CreatedBy   string         `json:"created_by,omitempty"`
	CreatedAt   time.Time      `json:"created_at"`
	UpdatedAt   time.Time      `json:"updated_at"`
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
	sess.AccountSlotExplicit = sess.AccountSlotExplicit || sess.AccountSlot > 0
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
	archived := 0
	if sess.Archived {
		archived = 1
	}

	_, err = s.writer.ExecContext(ctx,
		`INSERT INTO sessions (
		     id, node_id, source, engine, project, native_id, work_dir, account_slot, account_slot_explicit,
		     rotation_group, model, effort, mode, title,
		     status, capabilities_json, use_worktree, last_seq, archived, archived_at, created_at, updated_at
		 ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
		 ON CONFLICT(id) DO UPDATE SET
		     node_id = excluded.node_id,
		     source = excluded.source,
		     engine = excluded.engine,
		     project = excluded.project,
		     native_id = excluded.native_id,
		     work_dir = excluded.work_dir,
		     account_slot = excluded.account_slot,
		     account_slot_explicit = excluded.account_slot_explicit,
		     rotation_group = excluded.rotation_group,
		     model = excluded.model,
		     effort = excluded.effort,
		     mode = excluded.mode,
		     title = excluded.title,
		     status = excluded.status,
		     capabilities_json = excluded.capabilities_json,
		     use_worktree = excluded.use_worktree,
		     last_seq = MAX(sessions.last_seq, excluded.last_seq),
		     archived = excluded.archived,
		     archived_at = excluded.archived_at,
		     updated_at = excluded.updated_at`,
		sess.ID, nullString(sess.NodeID), string(sess.Source), string(sess.Engine),
		sess.Project, sess.NativeID, sess.WorkDir, sess.AccountSlot, boolInt(sess.AccountSlotExplicit),
		sess.RotationGroup, sess.Model, sess.Effort, sess.Mode, sess.Title,
		string(sess.Status), string(capsBytes), useWorktree, sess.LastSeq,
		archived, formatNullTime(sess.ArchivedAt),
		formatTime(sess.CreatedAt), formatTime(sess.UpdatedAt),
	)
	if err != nil {
		if isUniqueConstraintErr(err) {
			return SessionRecord{}, fmt.Errorf("%w: duplicate session", ErrConflict)
		}
		return SessionRecord{}, fmt.Errorf("upsert session: %w", err)
	}
	return sess, nil
}

// UpsertDiscoveredSession deduplicates a node-discovered native session by (node_id, engine, native_id),
// updating mutable discovery fields if present or inserting a new native_agent session otherwise.
func isActiveSessionStatus(status protocol.SessionStatus) bool {
	return status == protocol.StatusRunning ||
		status == protocol.StatusWaitingApproval ||
		status == protocol.StatusWaitingInput
}

func (s *Store) UpsertDiscoveredSession(ctx context.Context, nodeID string, entry DiscoveredSessionInput) (SessionRecord, bool, error) {
	if strings.TrimSpace(nodeID) == "" {
		return SessionRecord{}, false, errors.New("nodeID must not be empty")
	}
	if strings.TrimSpace(entry.NativeID) == "" {
		return SessionRecord{}, false, errors.New("native_id must not be empty")
	}
	if entry.Engine == "" {
		return SessionRecord{}, false, errors.New("engine must not be empty")
	}

	now := time.Now().UTC()
	status := entry.Status
	if status == "" {
		status = protocol.StatusIdle
	}
	updatedAt := entry.UpdatedAt.UTC()
	if updatedAt.IsZero() {
		updatedAt = now
	}
	capsBytes, err := json.Marshal(entry.Capabilities)
	if err != nil {
		return SessionRecord{}, false, fmt.Errorf("marshal session capabilities: %w", err)
	}

	tx, err := s.writer.BeginTx(ctx, nil)
	if err != nil {
		return SessionRecord{}, false, fmt.Errorf("begin upsert discovered session: %w", err)
	}
	defer func() {
		_ = tx.Rollback()
	}()

	row := tx.QueryRowContext(ctx,
		`SELECT `+sessionSelectColumns+`
		 FROM sessions
		 WHERE node_id = ? AND engine = ? AND native_id = ?`,
		nodeID, string(entry.Engine), entry.NativeID,
	)
	existing, scanErr := scanSession(row)
	if errors.Is(scanErr, sql.ErrNoRows) && strings.TrimSpace(entry.WorkDir) != "" {
		existing, scanErr = scanSession(tx.QueryRowContext(ctx,
			`SELECT `+sessionSelectColumns+`
			 FROM sessions
			 WHERE node_id = ? AND engine = ? AND native_id = '' AND work_dir = ?
			   AND status IN ('running', 'waiting_approval', 'waiting_input')
			 ORDER BY updated_at DESC
			 LIMIT 1`,
			nodeID, string(entry.Engine), entry.WorkDir,
		))
	}
	if scanErr == nil {
		nextStatus := existing.Status
		if !isActiveSessionStatus(existing.Status) {
			if status != "" {
				if existing.Status == protocol.StatusError && status == protocol.StatusIdle {
					if updatedAt.After(existing.UpdatedAt) {
						nextStatus = status
					}
				} else if !isActiveSessionStatus(status) || updatedAt.After(existing.UpdatedAt) {
					nextStatus = status
				}
			}
		} else if entry.Engine == protocol.EngineAGY {
			canTransition := (existing.Status == protocol.StatusRunning && (status == protocol.StatusIdle || status == protocol.StatusWaitingInput)) ||
				(existing.Status == protocol.StatusWaitingInput && (status == protocol.StatusIdle || status == protocol.StatusRunning))
			if canTransition {
				var hasActiveCommand int
				if err := tx.QueryRowContext(ctx,
					`SELECT EXISTS(SELECT 1 FROM commands WHERE session_id = ? AND status IN ('pending', 'dispatched', 'running'))`,
					existing.ID,
				).Scan(&hasActiveCommand); err != nil {
					return SessionRecord{}, false, fmt.Errorf("check active commands for agy discovery: %w", err)
				}
				var hasPendingQuestion int
				if existing.Status == protocol.StatusWaitingInput {
					if err := tx.QueryRowContext(ctx,
						`SELECT EXISTS(SELECT 1 FROM pending_session_questions WHERE session_id = ?)`,
						existing.ID,
					).Scan(&hasPendingQuestion); err != nil {
						return SessionRecord{}, false, fmt.Errorf("check pending questions for agy discovery: %w", err)
					}
				}
				if hasActiveCommand == 0 && hasPendingQuestion == 0 && (updatedAt.After(existing.UpdatedAt) || existing.UpdatedAt.Before(now.Add(-30*time.Second))) {
					nextStatus = status
				}
			}
		} else if existing.Status == protocol.StatusRunning && status == protocol.StatusIdle && existing.UpdatedAt.Before(now.Add(-10*time.Minute)) {
			nextStatus = protocol.StatusIdle
		}
		nextUpdatedAt := existing.UpdatedAt
		if updatedAt.After(nextUpdatedAt) {
			nextUpdatedAt = updatedAt
		}
		nextNativeID := firstNonEmpty(existing.NativeID, entry.NativeID)
		nextTitle := firstNonEmpty(existing.Title, entry.Title)
		nextWorkDir := firstNonEmpty(existing.WorkDir, entry.WorkDir)
		nextProject := firstNonEmpty(existing.Project, entry.Project)
		nextSlot := existing.AccountSlot
		nextSlotExplicit := existing.AccountSlotExplicit
		if !nextSlotExplicit && nextSlot == 0 && entry.AccountSlot > 0 {
			nextSlot = entry.AccountSlot
			nextSlotExplicit = true
		}
		nextRotGroup := firstNonEmpty(existing.RotationGroup, entry.RotationGroup)
		incomingModel := strings.TrimSpace(entry.Model)
		nextModel := existing.Model
		if incomingModel != "" {
			nextModel = incomingModel
		}
		nextEffort := firstNonEmpty(existing.Effort, entry.Effort)
		incomingMode := strings.TrimSpace(entry.Mode)
		nextMode := existing.Mode
		if incomingMode != "" {
			nextMode = incomingMode
		}
		mergedCaps := mergeSessionCapabilities(existing.Capabilities, entry.Capabilities)
		mergedCapsBytes, err := json.Marshal(mergedCaps)
		if err != nil {
			return SessionRecord{}, false, fmt.Errorf("marshal merged capabilities: %w", err)
		}

		if _, err := tx.ExecContext(ctx,
			`UPDATE sessions
			 SET native_id = ?,
			     title = ?,
			     status = ?,
			     project = ?,
			     work_dir = ?,
			     account_slot = ?,
			     account_slot_explicit = ?,
			     rotation_group = ?,
			     model = COALESCE(NULLIF(?, ''), model),
			     effort = ?,
			     mode = COALESCE(NULLIF(?, ''), mode),
			     capabilities_json = ?,
			     updated_at = ?
			 WHERE id = ?`,
			nextNativeID, nextTitle, string(nextStatus), nextProject, nextWorkDir, nextSlot, boolInt(nextSlotExplicit),
			nextRotGroup, incomingModel, nextEffort, incomingMode,
			string(mergedCapsBytes), formatTime(nextUpdatedAt), existing.ID,
		); err != nil {
			return SessionRecord{}, false, fmt.Errorf("update discovered session: %w", err)
		}
		if err := persistSessionObservation(ctx, tx, existing.ID, entry); err != nil {
			return SessionRecord{}, false, err
		}
		observed, err := scanSession(tx.QueryRowContext(ctx, `SELECT `+sessionSelectColumns+` FROM sessions WHERE id=?`, existing.ID))
		if err != nil {
			return SessionRecord{}, false, err
		}
		if err := tx.Commit(); err != nil {
			return SessionRecord{}, false, fmt.Errorf("commit discovered session update: %w", err)
		}
		existing.Title = nextTitle
		existing.Status = nextStatus
		existing.Project = nextProject
		existing.WorkDir = nextWorkDir
		existing.AccountSlot = nextSlot
		existing.AccountSlotExplicit = nextSlotExplicit
		existing.RotationGroup = nextRotGroup
		existing.Model = nextModel
		existing.Effort = nextEffort
		existing.Mode = nextMode
		existing.Capabilities = mergedCaps
		existing.UpdatedAt = nextUpdatedAt
		return observed, false, nil
	}
	if !errors.Is(scanErr, sql.ErrNoRows) {
		return SessionRecord{}, false, fmt.Errorf("lookup discovered session: %w", scanErr)
	}

	rec := SessionRecord{
		ID:                  uuid.NewString(),
		NodeID:              nodeID,
		Source:              protocol.SourceNativeAgent,
		Engine:              entry.Engine,
		Project:             entry.Project,
		NativeID:            entry.NativeID,
		WorkDir:             entry.WorkDir,
		AccountSlot:         entry.AccountSlot,
		AccountSlotExplicit: entry.AccountSlot > 0,
		RotationGroup:       entry.RotationGroup,
		Model:               strings.TrimSpace(entry.Model),
		Effort:              entry.Effort,
		Mode:                strings.TrimSpace(entry.Mode),
		Title:               entry.Title,
		Status:              status,
		Capabilities:        entry.Capabilities,
		CreatedAt:           now,
		UpdatedAt:           updatedAt,
	}
	if _, err := tx.ExecContext(ctx,
		`INSERT INTO sessions (
		     id, node_id, source, engine, project, native_id, work_dir, account_slot, account_slot_explicit,
		     rotation_group, model, effort, mode, title,
		     status, capabilities_json, use_worktree, last_seq, archived, archived_at, created_at, updated_at
		 ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, 0, NULL, ?, ?)`,
		rec.ID, rec.NodeID, string(rec.Source), string(rec.Engine), rec.Project,
		rec.NativeID, rec.WorkDir, rec.AccountSlot, boolInt(rec.AccountSlotExplicit || rec.AccountSlot > 0),
		rec.RotationGroup, rec.Model, rec.Effort, rec.Mode, rec.Title, string(rec.Status),
		string(capsBytes), formatTime(rec.CreatedAt), formatTime(rec.UpdatedAt),
	); err != nil {
		return SessionRecord{}, false, fmt.Errorf("insert discovered session: %w", err)
	}
	if err := persistSessionObservation(ctx, tx, rec.ID, entry); err != nil {
		return SessionRecord{}, false, err
	}
	observed, err := scanSession(tx.QueryRowContext(ctx, `SELECT `+sessionSelectColumns+` FROM sessions WHERE id=?`, rec.ID))
	if err != nil {
		return SessionRecord{}, false, err
	}
	if err := tx.Commit(); err != nil {
		return SessionRecord{}, false, fmt.Errorf("commit discovered session insert: %w", err)
	}
	return observed, true, nil
}

func firstNonEmpty(existing, incoming string) string {
	if existing != "" {
		return existing
	}
	return incoming
}

func mergeSessionCapabilities(existing, incoming protocol.SessionCapabilities) protocol.SessionCapabilities {
	var empty protocol.SessionCapabilities
	if existing == empty {
		return incoming
	}
	merged := protocol.SessionCapabilities{
		Send:            existing.Send || incoming.Send,
		Queue:           existing.Queue || incoming.Queue,
		Steer:           existing.Steer || incoming.Steer,
		Stop:            existing.Stop || incoming.Stop,
		Approve:         existing.Approve || incoming.Approve,
		DiffReview:      existing.DiffReview || incoming.DiffReview,
		Question:        existing.Question || incoming.Question,
		Plan:            existing.Plan || incoming.Plan,
		BackgroundTasks: existing.BackgroundTasks || incoming.BackgroundTasks,
	}
	hasWritable := merged.Send || merged.Queue || merged.Steer || merged.Stop || merged.Approve || merged.DiffReview || merged.Question
	merged.ReadOnly = existing.ReadOnly && !hasWritable
	return merged
}

func scanSession(row interface{ Scan(...any) error }) (SessionRecord, error) {
	var (
		s                                 SessionRecord
		nodeID                            sql.NullString
		source                            string
		engine                            string
		status                            string
		capsJSON                          string
		useWorktree                       int
		accountSlotExplicit               int
		archived                          int
		archivedAt                        sql.NullString
		createdAt                         string
		updatedAt                         string
		clientVersion, startedAt, endedAt sql.NullString
		evidenceJSON                      string
	)
	if err := row.Scan(
		&s.ID, &nodeID, &source, &engine, &s.Project, &s.NativeID, &s.WorkDir, &s.AccountSlot, &accountSlotExplicit,
		&s.RotationGroup, &s.Model, &s.Effort, &s.Mode, &s.Title,
		&status, &capsJSON, &useWorktree, &s.LastSeq, &archived, &archivedAt, &createdAt, &updatedAt, &clientVersion, &startedAt, &endedAt, &evidenceJSON, &s.CaptureQuality,
	); err != nil {
		return SessionRecord{}, err
	}
	s.ClientVersion = clientVersion.String
	if err := json.Unmarshal([]byte(evidenceJSON), &s.Evidence); err != nil {
		return SessionRecord{}, fmt.Errorf("invalid session evidence")
	}
	s.Evidence = protocol.NormalizeSessionMetadataEvidence(s.Evidence)
	var observationErr error
	if s.StartedAt, observationErr = parseNullTime(startedAt); observationErr != nil {
		return SessionRecord{}, observationErr
	}
	if s.EndedAt, observationErr = parseNullTime(endedAt); observationErr != nil {
		return SessionRecord{}, observationErr
	}
	s.NodeID = nodeID.String
	s.Source = protocol.SessionSource(source)
	s.Engine = protocol.Engine(engine)
	s.Status = protocol.SessionStatus(status)
	s.UseWorktree = useWorktree != 0
	s.AccountSlotExplicit = accountSlotExplicit != 0
	s.Archived = archived != 0
	if capsJSON != "" {
		if err := json.Unmarshal([]byte(capsJSON), &s.Capabilities); err != nil {
			return SessionRecord{}, fmt.Errorf("unmarshal session capabilities: %w", err)
		}
	}
	var err error
	if s.ArchivedAt, err = parseNullTime(archivedAt); err != nil {
		return SessionRecord{}, err
	}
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
		`SELECT `+sessionSelectColumns+`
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

// GetSessionForNode returns a session only to the authenticated node that owns it.
func (s *Store) GetSessionForNode(ctx context.Context, id, nodeID string) (SessionRecord, error) {
	row := s.reader.QueryRowContext(ctx,
		`SELECT `+sessionSelectColumns+` FROM sessions WHERE id = ? AND node_id = ?`, id, nodeID,
	)
	sess, err := scanSession(row)
	if err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return SessionRecord{}, ErrNotFound
		}
		return SessionRecord{}, fmt.Errorf("get node-owned session: %w", err)
	}
	return sess, nil
}

func (s *Store) ListSessions(ctx context.Context, filter SessionFilter) ([]SessionRecord, error) {
	sessions, _, err := s.ListSessionsWithOptions(ctx, filter, filter.IncludeArchived)
	return sessions, err
}

// ListSessionsWithOptions lists sessions matching filter (optionally including archived sessions)
// and always returns the total count of archived sessions across the sessions table.
func (s *Store) ListSessionsWithOptions(ctx context.Context, filter SessionFilter, includeArchived bool) ([]SessionRecord, int, error) {
	var clauses []string
	var args []any

	if !includeArchived && !filter.IncludeArchived {
		clauses = append(clauses, "archived = 0")
	}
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

	query := `SELECT ` + sessionSelectColumns + ` FROM sessions`
	if len(clauses) > 0 {
		query += " WHERE " + strings.Join(clauses, " AND ")
	}
	query += " ORDER BY updated_at DESC"
	if filter.Limit > 0 {
		query += " LIMIT ?"
		args = append(args, filter.Limit)
	}

	tx, err := s.reader.BeginTx(ctx, &sql.TxOptions{ReadOnly: true})
	if err != nil {
		return nil, 0, fmt.Errorf("begin list sessions read tx: %w", err)
	}
	defer func() {
		_ = tx.Rollback()
	}()

	var archivedCount int
	if err := tx.QueryRowContext(ctx, `SELECT COUNT(*) FROM sessions WHERE archived = 1`).Scan(&archivedCount); err != nil {
		return nil, 0, fmt.Errorf("count archived sessions: %w", err)
	}

	rows, err := tx.QueryContext(ctx, query, args...)
	if err != nil {
		return nil, 0, fmt.Errorf("list sessions: %w", err)
	}
	defer rows.Close()

	var out []SessionRecord
	for rows.Next() {
		sess, err := scanSession(rows)
		if err != nil {
			return nil, 0, fmt.Errorf("scan session: %w", err)
		}
		out = append(out, sess)
	}
	if err := rows.Err(); err != nil {
		return nil, 0, fmt.Errorf("iterate sessions: %w", err)
	}
	return out, archivedCount, nil
}

// SetSessionArchived marks a session as archived or unarchived and returns the updated record.
func (s *Store) SetSessionArchived(ctx context.Context, sessionID string, archived bool) (SessionRecord, error) {
	sessionID = strings.TrimSpace(sessionID)
	if sessionID == "" {
		return SessionRecord{}, ErrNotFound
	}

	tx, err := s.writer.BeginTx(ctx, nil)
	if err != nil {
		return SessionRecord{}, fmt.Errorf("begin set session archived: %w", err)
	}
	defer func() {
		_ = tx.Rollback()
	}()

	var res sql.Result
	if archived {
		nowStr := formatTime(time.Now().UTC())
		res, err = tx.ExecContext(ctx,
			`UPDATE sessions
			 SET archived = 1,
			     archived_at = COALESCE(archived_at, ?)
			 WHERE id = ?`,
			nowStr, sessionID,
		)
	} else {
		res, err = tx.ExecContext(ctx,
			`UPDATE sessions
			 SET archived = 0,
			     archived_at = NULL
			 WHERE id = ?`,
			sessionID,
		)
	}
	if err != nil {
		return SessionRecord{}, fmt.Errorf("update session archived: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return SessionRecord{}, fmt.Errorf("update session archived rows: %w", err)
	}
	if n == 0 {
		return SessionRecord{}, ErrNotFound
	}

	row := tx.QueryRowContext(ctx, `SELECT `+sessionSelectColumns+` FROM sessions WHERE id = ?`, sessionID)
	updated, err := scanSession(row)
	if err != nil {
		return SessionRecord{}, fmt.Errorf("reload archived session: %w", err)
	}
	if err := tx.Commit(); err != nil {
		return SessionRecord{}, fmt.Errorf("commit set session archived: %w", err)
	}
	return updated, nil
}

// BatchArchiveSessions archives or unarchives either an explicit list of session IDs
// or sessions older than olderThan (never auto-archiving running or waiting_approval sessions).
func (s *Store) BatchArchiveSessions(ctx context.Context, sessionIDs []string, olderThan *time.Time, engine string, status string, archived bool) (int64, error) {
	affected, _, err := s.BatchArchiveSessionsReturningWorktrees(ctx, sessionIDs, olderThan, engine, status, archived)
	return affected, err
}

// BatchArchiveSessionsReturningWorktrees archives matching sessions in a single
// transaction and, when archived is true, returns the non-running managed
// worktree sessions that were newly archived so callers can attempt safe cleanup.
func (s *Store) BatchArchiveSessionsReturningWorktrees(ctx context.Context, sessionIDs []string, olderThan *time.Time, engine string, status string, archived bool) (int64, []SessionRecord, error) {
	cleanIDs := normalizeNonEmptyUnique(sessionIDs)
	if len(cleanIDs) == 0 && (olderThan == nil || olderThan.IsZero()) {
		return 0, nil, errors.New("either session_ids or older_than must be provided")
	}

	archivedInt := 0
	var archivedAt sql.NullString
	if archived {
		archivedInt = 1
		archivedAt = sql.NullString{String: formatTime(time.Now().UTC()), Valid: true}
	}

	tx, err := s.writer.BeginTx(ctx, nil)
	if err != nil {
		return 0, nil, fmt.Errorf("begin batch archive sessions: %w", err)
	}
	defer func() {
		_ = tx.Rollback()
	}()

	var (
		totalAffected      int64
		worktreeCandidates []SessionRecord
	)
	scanCandidates := func(query string, args ...any) error {
		rows, qerr := tx.QueryContext(ctx, query, args...)
		if qerr != nil {
			return qerr
		}
		defer rows.Close()
		for rows.Next() {
			var rec SessionRecord
			var useWorktree int
			if serr := rows.Scan(&rec.ID, &rec.NodeID, &rec.Project, &rec.WorkDir, &rec.Status, &useWorktree); serr != nil {
				return serr
			}
			rec.UseWorktree = useWorktree != 0
			worktreeCandidates = append(worktreeCandidates, rec)
		}
		return rows.Err()
	}

	if len(cleanIDs) > 0 {
		const chunkSize = 500
		for start := 0; start < len(cleanIDs); start += chunkSize {
			end := start + chunkSize
			if end > len(cleanIDs) {
				end = len(cleanIDs)
			}
			chunk := cleanIDs[start:end]
			placeholders := strings.Repeat("?,", len(chunk)-1) + "?"

			if archived {
				selectArgs := make([]any, 0, len(chunk)+1)
				for _, id := range chunk {
					selectArgs = append(selectArgs, id)
				}
				selectArgs = append(selectArgs, archivedInt)
				selectQuery := fmt.Sprintf(
					`SELECT id, COALESCE(node_id, ''), project, work_dir, status, use_worktree FROM sessions WHERE id IN (%s) AND archived != ? AND use_worktree = 1 AND status != 'running' AND TRIM(COALESCE(node_id, '')) != ''`,
					placeholders,
				)
				if err := scanCandidates(selectQuery, selectArgs...); err != nil {
					return 0, nil, fmt.Errorf("select batch archive worktree candidates by id: %w", err)
				}
			}

			args := make([]any, 0, 3+len(chunk))
			args = append(args, archivedInt, archivedAt)
			for _, id := range chunk {
				args = append(args, id)
			}
			args = append(args, archivedInt)

			query := fmt.Sprintf(
				`UPDATE sessions SET archived = ?, archived_at = ? WHERE id IN (%s) AND archived != ?`,
				placeholders,
			)
			res, err := tx.ExecContext(ctx, query, args...)
			if err != nil {
				return 0, nil, fmt.Errorf("batch archive sessions by id: %w", err)
			}
			n, err := res.RowsAffected()
			if err != nil {
				return 0, nil, fmt.Errorf("batch archive sessions by id rows: %w", err)
			}
			totalAffected += n
		}
	} else {
		clauses := []string{"updated_at < ?", "archived != ?"}
		filterArgs := []any{formatTime(olderThan.UTC()), archivedInt}
		if archived {
			clauses = append(clauses, "status NOT IN ('running', 'waiting_approval')")
		}
		if eng := strings.TrimSpace(engine); eng != "" {
			clauses = append(clauses, "engine = ?")
			filterArgs = append(filterArgs, eng)
		}
		if st := strings.TrimSpace(status); st != "" {
			clauses = append(clauses, "status = ?")
			filterArgs = append(filterArgs, st)
		}

		if archived {
			selectClauses := append(append([]string(nil), clauses...), "use_worktree = 1", "status != 'running'", "TRIM(COALESCE(node_id, '')) != ''")
			selectQuery := `SELECT id, COALESCE(node_id, ''), project, work_dir, status, use_worktree FROM sessions WHERE ` + strings.Join(selectClauses, " AND ")
			if err := scanCandidates(selectQuery, filterArgs...); err != nil {
				return 0, nil, fmt.Errorf("select batch archive worktree candidates by age: %w", err)
			}
		}

		args := append([]any{archivedInt, archivedAt}, filterArgs...)
		query := `UPDATE sessions SET archived = ?, archived_at = ? WHERE ` + strings.Join(clauses, " AND ")
		res, err := tx.ExecContext(ctx, query, args...)
		if err != nil {
			return 0, nil, fmt.Errorf("batch archive sessions by age: %w", err)
		}
		n, err := res.RowsAffected()
		if err != nil {
			return 0, nil, fmt.Errorf("batch archive sessions by age rows: %w", err)
		}
		totalAffected = n
	}

	if err := tx.Commit(); err != nil {
		return 0, nil, fmt.Errorf("commit batch archive sessions: %w", err)
	}
	return totalAffected, worktreeCandidates, nil
}

func normalizeNonEmptyUnique(items []string) []string {
	if len(items) == 0 {
		return nil
	}
	seen := make(map[string]struct{}, len(items))
	out := make([]string, 0, len(items))
	for _, raw := range items {
		trimmed := strings.TrimSpace(raw)
		if trimmed == "" {
			continue
		}
		if _, ok := seen[trimmed]; ok {
			continue
		}
		seen[trimmed] = struct{}{}
		out = append(out, trimmed)
	}
	return out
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

// AdvanceSessionSequence never overwrites a concurrently received lifecycle status.
func (s *Store) AdvanceSessionSequence(ctx context.Context, id string, seq int64) error {
	_, err := s.writer.ExecContext(ctx, `UPDATE sessions SET last_seq = MAX(last_seq, ?) WHERE id = ?`, seq, id)
	return err
}

// UpdateSessionStatusForNode applies a node status only while nodeID still owns the session.
func (s *Store) UpdateSessionStatusForNode(ctx context.Context, id, nodeID string, status protocol.SessionStatus, lastSeq int64) error {
	now := formatTime(time.Now().UTC())
	res, err := s.writer.ExecContext(ctx,
		`UPDATE sessions
		 SET status = ?,
		     last_seq = CASE WHEN ? > last_seq THEN ? ELSE last_seq END,
		     updated_at = ?
		 WHERE id = ? AND node_id = ?`,
		string(status), lastSeq, lastSeq, now, id, nodeID,
	)
	if err != nil {
		return fmt.Errorf("update node-owned session status: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return fmt.Errorf("update node-owned session status rows: %w", err)
	}
	if n == 0 {
		return ErrNotFound
	}
	return nil
}

// MarkSessionRunningForCommand reflects an accepted dispatch only while the
// same node-owned command is still active. A fast terminal Node receipt may
// arrive before the dispatching goroutine resumes; the conditional write keeps
// that receipt's session status from being overwritten with running. Native
// approval/input waits are more specific than dispatch and remain unchanged.
func (s *Store) MarkSessionRunningForCommand(ctx context.Context, id, nodeID, commandID string) (bool, error) {
	now := formatTime(time.Now().UTC())
	res, err := s.writer.ExecContext(ctx,
		`UPDATE sessions
		 SET status = ?, updated_at = ?
		 WHERE id = ? AND node_id = ? AND status IN ('idle', 'error', 'stopped')
		   AND EXISTS (
		       SELECT 1 FROM commands c
		       WHERE c.id = ? AND c.session_id = sessions.id AND c.node_id = sessions.node_id
		         AND c.status IN ('pending', 'dispatch_unknown', 'dispatched', 'running')
	   )`,
		string(protocol.StatusRunning), now, id, nodeID, commandID,
	)
	if err != nil {
		return false, fmt.Errorf("mark session running for active command: %w", err)
	}
	changed, err := res.RowsAffected()
	if err != nil {
		return false, fmt.Errorf("mark session running rows: %w", err)
	}
	return changed > 0, nil
}

// ReconcileStaleCommands transitions stale non-terminal commands older than cutoff
// to failed/stale_timeout and updates linked session_message_operations receipts.
func (s *Store) ReconcileStaleCommands(ctx context.Context, cutoff time.Time) (int64, error) {
	ids, err := s.ReconcileStaleCommandsReturningIDs(ctx, cutoff)
	return int64(len(ids)), err
}

// ReconcileStaleCommandsReturningIDs performs the same reconciliation as
// ReconcileStaleCommands and returns the reconciled command IDs so callers can
// cascade terminal transitions to workflows.
func (s *Store) ReconcileStaleCommandsReturningIDs(ctx context.Context, cutoff time.Time) ([]string, error) {
	tx, err := s.writer.BeginTx(ctx, nil)
	if err != nil {
		return nil, fmt.Errorf("begin reconcile stale commands: %w", err)
	}
	defer func() {
		_ = tx.Rollback()
	}()

	cutoffStr := formatTime(cutoff.UTC())
	rows, err := tx.QueryContext(ctx,
		`SELECT id FROM commands
		 WHERE status IN ('pending', 'dispatched', 'dispatch_unknown', 'running')
		   AND updated_at < ?
		   AND finished_at IS NULL`,
		cutoffStr,
	)
	if err != nil {
		return nil, fmt.Errorf("select stale commands: %w", err)
	}
	var staleIDs []string
	for rows.Next() {
		var id string
		if err := rows.Scan(&id); err != nil {
			_ = rows.Close()
			return nil, fmt.Errorf("scan stale command id: %w", err)
		}
		staleIDs = append(staleIDs, id)
	}
	if err := rows.Err(); err != nil {
		_ = rows.Close()
		return nil, fmt.Errorf("iterate stale command ids: %w", err)
	}
	if err := rows.Close(); err != nil {
		return nil, fmt.Errorf("close stale command rows: %w", err)
	}
	if len(staleIDs) == 0 {
		return nil, nil
	}

	nowStr := formatTime(time.Now().UTC())
	const staleMessage = "command timed out without terminal result from node"
	reconciled := make([]string, 0, len(staleIDs))
	const chunkSize = 500
	for start := 0; start < len(staleIDs); start += chunkSize {
		end := start + chunkSize
		if end > len(staleIDs) {
			end = len(staleIDs)
		}
		chunk := staleIDs[start:end]
		placeholders := strings.Repeat("?,", len(chunk)-1) + "?"

		cmdArgs := make([]any, 0, 3+len(chunk))
		cmdArgs = append(cmdArgs, staleMessage, nowStr, nowStr)
		for _, id := range chunk {
			cmdArgs = append(cmdArgs, id)
		}
		cmdQuery := fmt.Sprintf(
			`UPDATE commands
			 SET status = 'failed',
			     error_code = 'stale_timeout',
			     message = ?,
			     updated_at = ?,
			     finished_at = ?
			 WHERE id IN (%s)
			   AND status IN ('pending', 'dispatched', 'dispatch_unknown', 'running')
			   AND finished_at IS NULL`,
			placeholders,
		)
		res, err := tx.ExecContext(ctx, cmdQuery, cmdArgs...)
		if err != nil {
			return nil, fmt.Errorf("update stale commands: %w", err)
		}
		if n, err := res.RowsAffected(); err == nil && n > 0 {
			reconciled = append(reconciled, chunk...)
		}

		opArgs := make([]any, 0, 1+len(chunk))
		opArgs = append(opArgs, nowStr)
		for _, id := range chunk {
			opArgs = append(opArgs, id)
		}
		opQuery := fmt.Sprintf(
			`UPDATE session_message_operations
			 SET receipt_state = 'failed', updated_at = ?
			 WHERE command_id IN (%s)
			   AND receipt_state IN ('queued', 'dispatched', 'dispatch_unknown', 'running')`,
			placeholders,
		)
		if _, err := tx.ExecContext(ctx, opQuery, opArgs...); err != nil {
			return nil, fmt.Errorf("update stale command session message operations: %w", err)
		}
	}

	if err := tx.Commit(); err != nil {
		return nil, fmt.Errorf("commit reconcile stale commands: %w", err)
	}
	return reconciled, nil
}

// ReconcileStaleRunningSessions transitions stale running sessions (and stale AGY
// waiting_input sessions without pending questions) that have no active commands back to idle.
func (s *Store) ReconcileStaleRunningSessions(ctx context.Context, cutoff time.Time) (int64, error) {
	now := time.Now().UTC()
	res, err := s.writer.ExecContext(ctx,
		`UPDATE sessions
		 SET status = ?, updated_at = ?
		 WHERE (
		     status = ?
		     OR (
		         engine = ?
		         AND status = ?
		         AND NOT EXISTS (
		             SELECT 1 FROM pending_session_questions pq
		             WHERE pq.session_id = sessions.id
		         )
		     )
		 )
		   AND updated_at < ?
		   AND NOT EXISTS (
		     SELECT 1 FROM commands c
		     WHERE c.session_id = sessions.id
		       AND c.status IN ('pending', 'dispatched', 'running')
		   )`,
		string(protocol.StatusIdle),
		formatTime(now),
		string(protocol.StatusRunning),
		string(protocol.EngineAGY),
		string(protocol.StatusWaitingInput),
		formatTime(cutoff.UTC()),
	)
	if err != nil {
		return 0, fmt.Errorf("reconcile stale running sessions: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return 0, fmt.Errorf("reconcile stale running sessions rows: %w", err)
	}
	return n, nil
}

// UpdateSessionNativeRef updates non-empty native_id and work_dir fields on an existing session.
func (s *Store) UpdateSessionNativeRef(ctx context.Context, id, nativeID, workDir string) error {
	return s.updateSessionNativeRefTx(ctx, id, "", false, nativeID, workDir)
}

// UpdateSessionNativeRefForNode changes native references only for their owning node.
func (s *Store) UpdateSessionNativeRefForNode(ctx context.Context, id, nodeID, nativeID, workDir string) error {
	return s.updateSessionNativeRefTx(ctx, id, nodeID, true, nativeID, workDir)
}

func (s *Store) updateSessionNativeRefTx(ctx context.Context, id, nodeID string, requireNode bool, nativeID, workDir string) error {
	tx, err := s.writer.BeginTx(ctx, nil)
	if err != nil {
		return fmt.Errorf("begin update session native ref: %w", err)
	}
	defer func() {
		_ = tx.Rollback()
	}()

	var row *sql.Row
	if requireNode {
		row = tx.QueryRowContext(ctx, `SELECT `+sessionSelectColumns+` FROM sessions WHERE id = ? AND node_id = ?`, id, nodeID)
	} else {
		row = tx.QueryRowContext(ctx, `SELECT `+sessionSelectColumns+` FROM sessions WHERE id = ?`, id)
	}
	target, err := scanSession(row)
	if err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return ErrNotFound
		}
		return fmt.Errorf("load session native ref target: %w", err)
	}

	now := formatTime(time.Now().UTC())
	var absorbedDupID string

	if nativeID != "" && target.NodeID != "" {
		dup, dupErr := scanSession(tx.QueryRowContext(ctx,
			`SELECT `+sessionSelectColumns+`
			 FROM sessions
			 WHERE node_id = ? AND engine = ? AND native_id = ? AND id != ?`,
			target.NodeID, string(target.Engine), nativeID, target.ID,
		))
		if dupErr == nil {
			absorbable, checkErr := isAbsorbableDiscoveredDuplicateTx(ctx, tx, dup)
			if checkErr != nil {
				return checkErr
			}
			if !absorbable {
				if workDir != "" {
					if _, uerr := tx.ExecContext(ctx,
						`UPDATE sessions SET work_dir = ?, updated_at = ? WHERE id = ?`,
						workDir, now, target.ID,
					); uerr != nil {
						return fmt.Errorf("update session work_dir on native_id conflict: %w", uerr)
					}
					if cerr := tx.Commit(); cerr != nil {
						return fmt.Errorf("commit session work_dir on native_id conflict: %w", cerr)
					}
				}
				return fmt.Errorf("%w: duplicate native_id", ErrConflict)
			}
			if _, derr := tx.ExecContext(ctx, `DELETE FROM sessions WHERE id = ?`, dup.ID); derr != nil {
				return fmt.Errorf("delete absorbable duplicate session %s: %w", dup.ID, derr)
			}
			absorbedDupID = dup.ID
		} else if !errors.Is(dupErr, sql.ErrNoRows) {
			return fmt.Errorf("lookup conflicting native_id session: %w", dupErr)
		}
	}

	var sets []string
	var args []any
	if nativeID != "" {
		sets = append(sets, "native_id = ?")
		args = append(args, nativeID)
	}
	if workDir != "" {
		sets = append(sets, "work_dir = ?")
		args = append(args, workDir)
	}
	sets = append(sets, "updated_at = ?")
	args = append(args, now, target.ID)

	if _, err := tx.ExecContext(ctx, "UPDATE sessions SET "+strings.Join(sets, ", ")+" WHERE id = ?", args...); err != nil {
		if isUniqueConstraintErr(err) {
			return fmt.Errorf("%w: duplicate native_id", ErrConflict)
		}
		return fmt.Errorf("update session native ref: %w", err)
	}

	if err := tx.Commit(); err != nil {
		return fmt.Errorf("commit session native ref: %w", err)
	}

	if absorbedDupID != "" && s.cacheDB != nil {
		_, _ = s.cacheDB.ExecContext(ctx, `DELETE FROM cached_events WHERE session_id = ?`, absorbedDupID)
	}
	return nil
}

func isAbsorbableDiscoveredDuplicateTx(ctx context.Context, tx *sql.Tx, dup SessionRecord) (bool, error) {
	if dup.Source != protocol.SourceNativeAgent || dup.UseWorktree {
		return false, nil
	}
	referencingTables := []string{
		"commands",
		"turn_results",
		"review_comments",
		"prompt_queue",
		"jobs",
		"artifacts",
		"assistant_messages",
		"usage_ledger",
		"session_message_operations",
		"pending_session_questions",
	}
	for _, table := range referencingTables {
		var exists int
		err := tx.QueryRowContext(ctx, "SELECT 1 FROM "+table+" WHERE session_id = ? LIMIT 1", dup.ID).Scan(&exists)
		if err == nil {
			return false, nil
		}
		if !errors.Is(err, sql.ErrNoRows) {
			return false, fmt.Errorf("check %s references for duplicate session %s: %w", table, dup.ID, err)
		}
	}
	return true, nil
}

// UpdateSessionRuntimeMeta updates non-empty runtime metadata fields on an existing session.
func (s *Store) UpdateSessionRuntimeMeta(ctx context.Context, sessionID string, accountSlot int, rotationGroup, model, effort, mode string) error {
	return s.UpdateSessionRuntimeMetaWithPresence(ctx, sessionID, accountSlot, false, rotationGroup, model, effort, mode)
}

// UpdateSessionRuntimeMetaWithPresence updates runtime metadata while preserving
// whether account_slot was explicitly present. This is required because slot 0
// is a real AGY default profile, while an omitted slot means "leave unchanged".
func (s *Store) UpdateSessionRuntimeMetaWithPresence(ctx context.Context, sessionID string, accountSlot int, accountSlotExplicit bool, rotationGroup, model, effort, mode string) error {
	tx, err := s.writer.BeginTx(ctx, nil)
	if err != nil {
		return err
	}
	defer tx.Rollback()
	sess, err := scanSession(tx.QueryRowContext(ctx, `SELECT `+sessionSelectColumns+` FROM sessions WHERE id=?`, sessionID))
	if errors.Is(err, sql.ErrNoRows) {
		return ErrNotFound
	}
	if err != nil {
		return err
	}
	if err := validateNativeAccountBinding(sess, accountSlot, accountSlotExplicit, rotationGroup); err != nil {
		return err
	}

	var sets []string
	var args []any

	if accountSlotExplicit || accountSlot > 0 {
		sets = append(sets, "account_slot = ?")
		args = append(args, accountSlot)
		sets = append(sets, "account_slot_explicit = ?")
		args = append(args, boolInt(accountSlotExplicit || accountSlot > 0))
	}
	if rotationGroup != "" {
		sets = append(sets, "rotation_group = ?")
		args = append(args, rotationGroup)
	}
	if model != "" {
		sets = append(sets, "model = ?")
		args = append(args, model)
	}
	if effort != "" {
		sets = append(sets, "effort = ?")
		args = append(args, effort)
	}
	if mode != "" {
		sets = append(sets, "mode = ?")
		args = append(args, mode)
	}
	sets = append(sets, "updated_at = ?")
	args = append(args, formatTime(time.Now().UTC()), sessionID)

	query := "UPDATE sessions SET " + strings.Join(sets, ", ") + " WHERE id = ?"
	res, err := tx.ExecContext(ctx, query, args...)
	if err != nil {
		return fmt.Errorf("update session runtime meta: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return fmt.Errorf("update session runtime meta rows: %w", err)
	}
	if n == 0 {
		return ErrNotFound
	}
	return tx.Commit()
}

// SessionRuntimePatch applies partial updates to a session's runtime metadata.
// Nil pointer fields are left unchanged, while non-nil string pointers (including
// "") explicitly overwrite or clear the corresponding column.
type SessionRuntimePatch struct {
	AccountSlot         *int
	AccountSlotExplicit bool
	RotationGroup       *string
	Model               *string
	Effort              *string
	Mode                *string
}

// PatchSessionRuntimeMeta updates runtime metadata fields specified in patch,
// allowing explicit clearing of string fields back to default ("").
func (s *Store) PatchSessionRuntimeMeta(ctx context.Context, sessionID string, patch SessionRuntimePatch) error {
	tx, err := s.writer.BeginTx(ctx, nil)
	if err != nil {
		return err
	}
	defer tx.Rollback()
	sess, err := scanSession(tx.QueryRowContext(ctx, `SELECT `+sessionSelectColumns+` FROM sessions WHERE id=?`, sessionID))
	if errors.Is(err, sql.ErrNoRows) {
		return ErrNotFound
	}
	if err != nil {
		return err
	}

	if patch.AccountSlot != nil || patch.RotationGroup != nil {
		slot := sess.AccountSlot
		slotExplicit := false
		if patch.AccountSlot != nil {
			slot = *patch.AccountSlot
			slotExplicit = patch.AccountSlotExplicit || slot > 0
		}
		rotGroup := sess.RotationGroup
		if patch.RotationGroup != nil {
			rotGroup = strings.TrimSpace(*patch.RotationGroup)
		}
		if err := validateNativeAccountBinding(sess, slot, slotExplicit, rotGroup); err != nil {
			return err
		}
	}

	var sets []string
	var args []any
	if patch.AccountSlot != nil {
		slot := *patch.AccountSlot
		sets = append(sets, "account_slot = ?", "account_slot_explicit = ?")
		args = append(args, slot, boolInt(patch.AccountSlotExplicit || slot > 0))
	}
	if patch.RotationGroup != nil {
		sets = append(sets, "rotation_group = ?")
		args = append(args, strings.TrimSpace(*patch.RotationGroup))
	}
	if patch.Model != nil {
		sets = append(sets, "model = ?")
		args = append(args, strings.TrimSpace(*patch.Model))
	}
	if patch.Effort != nil {
		sets = append(sets, "effort = ?")
		args = append(args, strings.TrimSpace(*patch.Effort))
	}
	if patch.Mode != nil {
		sets = append(sets, "mode = ?")
		args = append(args, strings.TrimSpace(*patch.Mode))
	}
	sets = append(sets, "updated_at = ?")
	args = append(args, formatTime(time.Now().UTC()), sessionID)

	query := "UPDATE sessions SET " + strings.Join(sets, ", ") + " WHERE id = ?"
	res, err := tx.ExecContext(ctx, query, args...)
	if err != nil {
		return fmt.Errorf("patch session runtime meta: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return fmt.Errorf("patch session runtime meta rows: %w", err)
	}
	if n == 0 {
		return ErrNotFound
	}
	return tx.Commit()
}

// UpdateSessionSlot updates the account_slot on an existing session.
func (s *Store) UpdateSessionSlot(ctx context.Context, sessionID string, slot int) error {
	res, err := s.writer.ExecContext(ctx,
		`UPDATE sessions SET account_slot = ?, account_slot_explicit = 1, updated_at = ? WHERE id = ?`,
		slot, formatTime(time.Now().UTC()), sessionID,
	)
	if err != nil {
		return fmt.Errorf("update session slot: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return fmt.Errorf("update session slot rows: %w", err)
	}
	if n == 0 {
		return ErrNotFound
	}
	return nil
}

// UpdateSessionSlotForNode updates the selected slot only while nodeID still owns the session.
func (s *Store) UpdateSessionSlotForNode(ctx context.Context, sessionID, nodeID string, slot int) error {
	res, err := s.writer.ExecContext(ctx,
		`UPDATE sessions SET account_slot = ?, account_slot_explicit = 1, updated_at = ? WHERE id = ? AND node_id = ?`,
		slot, formatTime(time.Now().UTC()), sessionID, nodeID,
	)
	if err != nil {
		return fmt.Errorf("update node-owned session slot: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return fmt.Errorf("update node-owned session slot rows: %w", err)
	}
	if n == 0 {
		return ErrNotFound
	}
	return nil
}

func boolInt(v bool) int {
	if v {
		return 1
	}
	return 0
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

var ErrNativeAccountPinned = errors.New("native session account is pinned")

func validateNativeAccountBinding(sess SessionRecord, slot int, slotExplicit bool, group string) error {
	if sess.Engine == protocol.EngineAGY && sess.NativeID != "" && ((slotExplicit && slot != sess.AccountSlot) || (slot > 0 && slot != sess.AccountSlot) || (group != "" && group != sess.RotationGroup)) {
		return ErrNativeAccountPinned
	}
	return nil
}
