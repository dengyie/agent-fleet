package store

import (
	"context"
	"database/sql"
	"errors"
	"fmt"
	"strings"
	"time"

	"github.com/dengyie/agent-fleet/internal/protocol"
)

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
		"pending_approvals",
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

var ErrNativeAccountPinned = errors.New("native session account is pinned")

func validateNativeAccountBinding(sess SessionRecord, slot int, slotExplicit bool, group string) error {
	if sess.Engine == protocol.EngineAGY && sess.NativeID != "" && ((slotExplicit && slot != sess.AccountSlot) || (slot > 0 && slot != sess.AccountSlot) || (group != "" && group != sess.RotationGroup)) {
		return ErrNativeAccountPinned
	}
	return nil
}
