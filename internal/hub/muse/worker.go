package muse

import (
	"context"
	"encoding/json"
	"log/slog"
	"strings"
	"time"

	"github.com/dengyie/agent-fleet/internal/hub/store"
)

const defaultAutoApproveInterval = 5 * time.Second

// RunAutoApprovalWorker polls active Muse accounts with auto_approve enabled on interval
// (defaulting to 5s), approves pending approvals, records audit entries, and emits muse.updated SSE events.
func (s *Service) RunAutoApprovalWorker(ctx context.Context, interval time.Duration) {
	if s == nil || s.store == nil {
		return
	}
	if interval <= 0 {
		interval = defaultAutoApproveInterval
	}

	if ctx.Err() == nil {
		s.autoApproveTick(ctx)
	}

	ticker := time.NewTicker(interval)
	defer ticker.Stop()

	for {
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
			s.autoApproveTick(ctx)
		}
	}
}

func (s *Service) autoApproveTick(ctx context.Context) {
	accounts, err := s.store.ListMuseAccounts(ctx)
	if err != nil {
		if ctx.Err() == nil {
			slog.Warn("muse auto-approval list accounts failed", "err", err)
		}
		return
	}

	for _, rec := range accounts {
		if ctx.Err() != nil {
			return
		}
		if rec.Status != "active" {
			continue
		}
		cfg := parseAccountConfig(rec.ConfigJSON)
		if !cfg.AutoApprove {
			continue
		}
		s.autoApproveAccount(ctx, rec)
	}
}

func (s *Service) autoApproveAccount(ctx context.Context, rec store.MuseAccountRecord) {
	approvals, err := s.ListApprovals(ctx, rec.ID)
	if err != nil {
		if ctx.Err() == nil {
			slog.Warn("muse auto-approval list approvals failed", "account_id", rec.ID, "err", err)
		}
		return
	}

	for _, ap := range approvals {
		if ctx.Err() != nil {
			return
		}
		if ap.ApprovalID == "" {
			continue
		}
		if ap.Status != "" && !strings.EqualFold(ap.Status, "pending") {
			continue
		}

		if err := s.DecideApproval(ctx, rec.ID, ap.ApprovalID, true); err != nil {
			if ctx.Err() == nil {
				slog.Warn("muse auto-approval decide failed", "account_id", rec.ID, "approval_id", ap.ApprovalID, "err", err)
			}
			continue
		}

		detailRaw, _ := json.Marshal(map[string]any{
			"account_id":       rec.ID,
			"account_name":     rec.Name,
			"session_id":       ap.SessionID,
			"approval_id":      ap.ApprovalID,
			"message_revision": ap.MessageRevision,
			"decision":         "allow_once",
		})
		if auditErr := s.store.AppendAudit(ctx, store.AuditEntry{
			ActorName:  "muse-auto-approval",
			Action:     "muse.auto_approve",
			TargetType: "muse_approval",
			TargetID:   ap.ApprovalID,
			Detail:     detailRaw,
		}); auditErr != nil && ctx.Err() == nil {
			slog.Warn("muse auto-approval audit failed", "account_id", rec.ID, "approval_id", ap.ApprovalID, "err", auditErr)
		}

		if s.broker != nil {
			s.broker.Publish("muse.updated", map[string]any{
				"account_id":  rec.ID,
				"action":      "auto_approve",
				"approval_id": ap.ApprovalID,
				"session_id":  ap.SessionID,
				"approved":    true,
			})
		}
	}
}
