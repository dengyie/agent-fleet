package store

import (
	"context"
	"database/sql"
	"errors"
	"fmt"
	"strings"
	"time"
)

// UpdateSessionTitle updates a session's display title and returns the updated record.
func (s *Store) UpdateSessionTitle(ctx context.Context, id, title string) (SessionRecord, error) {
	id = strings.TrimSpace(id)
	if id == "" {
		return SessionRecord{}, ErrNotFound
	}
	res, err := s.writer.ExecContext(ctx,
		`UPDATE sessions SET title = ?, updated_at = ? WHERE id = ?`,
		title, formatTime(time.Now().UTC()), id,
	)
	if err != nil {
		return SessionRecord{}, fmt.Errorf("update session title: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return SessionRecord{}, fmt.Errorf("update session title rows: %w", err)
	}
	if n == 0 {
		return SessionRecord{}, ErrNotFound
	}
	return s.GetSession(ctx, id)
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

// SetSessionPinned marks a session as pinned or unpinned without altering updated_at.
func (s *Store) SetSessionPinned(ctx context.Context, sessionID string, pinned bool) (SessionRecord, error) {
	sessionID = strings.TrimSpace(sessionID)
	if sessionID == "" {
		return SessionRecord{}, ErrNotFound
	}

	tx, err := s.writer.BeginTx(ctx, nil)
	if err != nil {
		return SessionRecord{}, fmt.Errorf("begin set session pinned: %w", err)
	}
	defer func() {
		_ = tx.Rollback()
	}()

	pinnedInt := 0
	if pinned {
		pinnedInt = 1
	}
	res, err := tx.ExecContext(ctx,
		`UPDATE sessions SET pinned = ? WHERE id = ?`,
		pinnedInt, sessionID,
	)
	if err != nil {
		return SessionRecord{}, fmt.Errorf("update session pinned: %w", err)
	}
	n, err := res.RowsAffected()
	if err != nil {
		return SessionRecord{}, fmt.Errorf("update session pinned rows: %w", err)
	}
	if n == 0 {
		return SessionRecord{}, ErrNotFound
	}

	row := tx.QueryRowContext(ctx, `SELECT `+sessionSelectColumns+` FROM sessions WHERE id = ?`, sessionID)
	updated, err := scanSession(row)
	if err != nil {
		return SessionRecord{}, fmt.Errorf("reload pinned session: %w", err)
	}
	if err := tx.Commit(); err != nil {
		return SessionRecord{}, fmt.Errorf("commit set session pinned: %w", err)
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
