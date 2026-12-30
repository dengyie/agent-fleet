package store

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"time"

	"github.com/dengyie/agent-fleet/internal/protocol"
)

// SavePendingApproval persists a sanitized pending tool approval request so it
// survives Hub restarts.
func (s *Store) SavePendingApproval(ctx context.Context, req protocol.ApprovalRequestPayload) error {
	if strings.TrimSpace(req.SessionID) == "" || strings.TrimSpace(req.RequestID) == "" {
		return errors.New("session_id and request_id are required")
	}
	if req.CreatedAt.IsZero() {
		req.CreatedAt = time.Now().UTC()
	}
	payload, err := json.Marshal(req)
	if err != nil {
		return fmt.Errorf("marshal pending approval: %w", err)
	}
	now := formatTime(time.Now().UTC())
	createdAt := formatTime(req.CreatedAt.UTC())
	_, err = s.writer.ExecContext(ctx,
		`INSERT INTO pending_approvals (session_id, request_id, approval_json, created_at, updated_at)
		 VALUES (?, ?, ?, ?, ?)
		 ON CONFLICT(session_id, request_id) DO UPDATE SET
		     approval_json = excluded.approval_json,
		     updated_at = excluded.updated_at`,
		req.SessionID, req.RequestID, string(payload), createdAt, now,
	)
	if err != nil {
		return fmt.Errorf("save pending approval: %w", err)
	}
	return nil
}

// ListPendingApprovals returns all persisted pending approval requests ordered
// by creation time and request ID.
func (s *Store) ListPendingApprovals(ctx context.Context) ([]protocol.ApprovalRequestPayload, error) {
	rows, err := s.reader.QueryContext(ctx,
		`SELECT session_id, request_id, approval_json
		 FROM pending_approvals
		 ORDER BY created_at ASC, request_id ASC`,
	)
	if err != nil {
		return nil, fmt.Errorf("list pending approvals: %w", err)
	}
	defer rows.Close()

	var out []protocol.ApprovalRequestPayload
	for rows.Next() {
		var (
			sessionID string
			requestID string
			rawJSON   string
		)
		if err := rows.Scan(&sessionID, &requestID, &rawJSON); err != nil {
			return nil, fmt.Errorf("scan pending approval: %w", err)
		}
		var req protocol.ApprovalRequestPayload
		if err := json.Unmarshal([]byte(rawJSON), &req); err != nil {
			return nil, fmt.Errorf("decode pending approval %s/%s: %w", sessionID, requestID, err)
		}
		if req.SessionID == "" {
			req.SessionID = sessionID
		}
		if req.RequestID == "" {
			req.RequestID = requestID
		}
		out = append(out, req)
	}
	if err := rows.Err(); err != nil {
		return nil, fmt.Errorf("iterate pending approvals: %w", err)
	}
	return out, nil
}

// DeletePendingApproval deletes a single persisted approval request.
func (s *Store) DeletePendingApproval(ctx context.Context, sessionID, requestID string) error {
	if strings.TrimSpace(sessionID) == "" || strings.TrimSpace(requestID) == "" {
		return errors.New("session_id and request_id are required")
	}
	if _, err := s.writer.ExecContext(ctx,
		`DELETE FROM pending_approvals WHERE session_id = ? AND request_id = ?`,
		sessionID, requestID,
	); err != nil {
		return fmt.Errorf("delete pending approval: %w", err)
	}
	return nil
}

// ClearPendingApprovals deletes all persisted approval requests for sessionID.
func (s *Store) ClearPendingApprovals(ctx context.Context, sessionID string) error {
	if strings.TrimSpace(sessionID) == "" {
		return errors.New("session_id is required")
	}
	if _, err := s.writer.ExecContext(ctx,
		`DELETE FROM pending_approvals WHERE session_id = ?`,
		sessionID,
	); err != nil {
		return fmt.Errorf("clear pending approvals: %w", err)
	}
	return nil
}
