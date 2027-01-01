package api

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"strings"

	"github.com/dengyie/agent-fleet/internal/hub/auth"
	"github.com/dengyie/agent-fleet/internal/hub/realtime"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
	"github.com/google/uuid"
)

func (s *Server) drainPromptQueue(ctx context.Context, sessionID string) {
	_, _ = s.drainPromptQueueOnce(ctx, sessionID)
}

func (s *Server) drainPromptQueueOnce(ctx context.Context, sessionID string) (string, bool) {
	unlock := s.drainLocks.lock(sessionID)
	defer unlock()

	sess, err := s.store.GetSession(ctx, sessionID)
	if err != nil {
		return "", false
	}
	if sess.Status != protocol.StatusIdle || sess.NodeID == "" || !s.nodeHub.IsOnline(sess.NodeID) {
		return "", false
	}

	item, ok, rejected, err := s.store.PopNextQueuedPromptWithRejected(ctx, sessionID)
	if err != nil {
		return "", false
	}
	for _, rejectedItem := range rejected {
		s.broker.Publish("queue.updated", map[string]any{
			"session_id": sessionID,
			"item":       rejectedItem,
		})
	}
	if !ok {
		return "", false
	}
	if item.OperationID == "" && sess.Engine == protocol.EngineAGY && sess.AccountSlot == 0 && sess.AccountSlotExplicit &&
		!s.nodeHub.SupportsProtocolCapability(sess.NodeID, protocol.CapabilitySessionAccountSlotPresence) {
		// Legacy queue rows do not carry frozen execution options. Restore the
		// row after popping it so an old daemon never receives an ambiguous
		// explicit slot-zero command. Durable session-message rows are gated by
		// their command's frozen options in the dispatch path below.
		if restoreErr := s.store.UpdatePromptQueueItem(context.WithoutCancel(ctx), sess.ID, item.ID, "queued", "", 0); restoreErr != nil {
			s.logger.Warn("failed to restore legacy queue item after capability gate", "queue_item_id", item.ID, "err", restoreErr)
		}
		return "", false
	}

	if item.OperationID == "" {
		if lastSeq, appendErr := s.appendUserMessageEvent(ctx, sess.ID, item.Prompt); appendErr == nil {
			sess.LastSeq = lastSeq
		} else {
			s.logger.Warn("failed to append queued user message event", "session_id", sess.ID, "err", appendErr)
		}
	}

	argsBytes, _ := json.Marshal(protocol.SessionSendArgs{
		SessionID:                  sess.ID,
		NativeID:                   sess.NativeID,
		Engine:                     sess.Engine,
		Project:                    sess.Project,
		Text:                       item.Prompt,
		AccountSlot:                sess.AccountSlot,
		AccountSlotExplicit:        sess.AccountSlotExplicit,
		RotationGroup:              sess.RotationGroup,
		Model:                      sess.Model,
		Effort:                     sess.Effort,
		Mode:                       sess.Mode,
		WorkDir:                    sess.WorkDir,
		StartSeq:                   sess.LastSeq,
		EnableBidirectionalControl: true,
	})
	clientToken := "queue-" + item.ID
	if item.OperationID != "" {
		clientToken = "session-op:" + item.OperationID
	}
	command := store.CommandRecord{
		ID:          uuid.NewString(),
		ClientToken: clientToken,
		NodeID:      sess.NodeID,
		SessionID:   sess.ID,
		Action:      "session.send",
		Args:        argsBytes,
		Status:      "pending",
		CreatedBy:   item.CreatedBy,
	}
	var cmdRec store.CommandRecord
	if item.OperationID != "" {
		if item.Command == nil {
			return "", false
		}
		cmdRec = *item.Command
	} else {
		cmdRec, _, err = s.store.CreateOrGetCommand(ctx, command)
	}
	if err != nil {
		s.logger.Warn("failed to create queued session.send command", "session_id", sess.ID, "queue_item_id", item.ID, "err", err)
		_ = s.store.UpdatePromptQueueItem(ctx, sess.ID, item.ID, "queued", "", 0)
		return "", false
	}

	if item.OperationID == "" {
		if err := s.store.UpdateSessionStatus(ctx, sess.ID, protocol.StatusRunning, sess.LastSeq); err != nil {
			s.logger.Warn("failed to update session running during legacy queue drain", "session_id", sess.ID, "err", err)
			_ = s.store.UpdatePromptQueueItem(ctx, sess.ID, item.ID, "queued", "", 0)
			return "", false
		}
	}
	if updated, err := s.store.GetSession(ctx, sess.ID); err == nil {
		s.broker.Publish("session.updated", toSessionDTO(updated))
	}

	dispatched, dispatchErr := s.tryDispatchCommandDetailed(ctx, cmdRec)
	if dispatchErr != nil {
		if errors.Is(dispatchErr, realtime.ErrProtocolCapabilityRequired) {
			if item.OperationID == "" {
				if err := s.store.UpdatePromptQueueItem(context.WithoutCancel(ctx), sess.ID, item.ID, "failed", "", 0); err != nil {
					s.logger.Warn("failed to preserve rejected legacy queue prompt", "queue_item_id", item.ID, "err", err)
				}
			}
			idleCtx := context.WithoutCancel(ctx)
			if err := s.store.UpdateSessionStatus(idleCtx, sess.ID, protocol.StatusIdle, sess.LastSeq); err != nil {
				s.logger.Warn("failed to restore idle session after capability rejection", "session_id", sess.ID, "err", err)
			} else if updated, getErr := s.store.GetSession(idleCtx, sess.ID); getErr == nil {
				s.broker.Publish("session.updated", toSessionDTO(updated))
			}
			// The rejected command was deliberately never written to the node, so
			// no command_result or stream-idle event will trigger the next drain.
			// Start another drain after this invocation releases its per-session
			// lock so later durable queue entries cannot starve behind this one.
			go s.drainPromptQueue(idleCtx, sess.ID)
			return "", false
		}
		if item.OperationID != "" {
			if err := s.store.SetSessionMessageReceiptState(context.WithoutCancel(ctx), item.OperationID, "dispatch_unknown"); err != nil {
				s.logger.Warn("failed to preserve ambiguous operation receipt", "operation_id", item.OperationID, "err", err)
			}
		} else if err := s.store.UpdatePromptQueueItem(context.WithoutCancel(ctx), sess.ID, item.ID, "dispatch_unknown", "", 0); err != nil {
			s.logger.Warn("failed to preserve ambiguous legacy queue status", "queue_item_id", item.ID, "err", err)
		}
		return "", false
	}
	if !dispatched {
		if currentCmd, getErr := s.store.GetCommand(ctx, cmdRec.ID); getErr == nil && currentCmd.Status != "pending" {
			// Another caller (e.g. reconnect replay) already claimed or progressed this command.
			// Do not clobber the active session back to idle.
			return item.ID, true
		}
		if err := s.store.UpdateSessionStatus(ctx, sess.ID, protocol.StatusIdle, sess.LastSeq); err != nil {
			s.logger.Warn("failed to restore idle session after confirmed pre-send failure", "session_id", sess.ID, "err", err)
		}
		if err := s.store.UpdatePromptQueueItem(ctx, sess.ID, item.ID, "queued", "", 0); err != nil {
			s.logger.Warn("failed to restore queued prompt after confirmed pre-send failure", "queue_item_id", item.ID, "err", err)
		}
		return "", false
	}

	s.broker.Publish("queue.updated", map[string]any{
		"session_id": sess.ID,
		"item":       item,
	})
	return item.ID, true
}

func (s *Server) handleListQueue(w http.ResponseWriter, r *http.Request) {
	id := strings.TrimSpace(r.PathValue("id"))
	if _, err := s.store.GetSession(r.Context(), id); err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "session not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to load session")
		return
	}

	items, err := s.store.ListPromptQueue(r.Context(), id)
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to list prompt queue")
		return
	}
	if items == nil {
		items = []store.PromptQueueItem{}
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"items": items,
	})
}

func (s *Server) handleEnqueuePrompt(w http.ResponseWriter, r *http.Request) {
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	id := strings.TrimSpace(r.PathValue("id"))
	if _, err := s.store.GetSession(r.Context(), id); err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "session not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to load session")
		return
	}

	var req struct {
		Prompt   string `json:"prompt"`
		Position int    `json:"position"`
	}
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}
	if strings.TrimSpace(req.Prompt) == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "prompt is required")
		return
	}

	item, err := s.store.EnqueuePrompt(r.Context(), store.PromptQueueItem{
		SessionID: id,
		Position:  req.Position,
		Prompt:    req.Prompt,
		Status:    "queued",
		CreatedBy: p.User.ID,
	})
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to enqueue prompt")
		return
	}

	s.broker.Publish("queue.updated", map[string]any{
		"session_id": id,
		"item":       item,
	})
	writeJSON(w, http.StatusOK, map[string]any{
		"item": item,
	})
}

func (s *Server) handleUpdateQueueItem(w http.ResponseWriter, r *http.Request) {
	sessionID := strings.TrimSpace(r.PathValue("id"))
	itemID := strings.TrimSpace(r.PathValue("itemId"))
	if _, err := s.store.GetSession(r.Context(), sessionID); err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "session not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to load session")
		return
	}

	var req struct {
		Status   string `json:"status"`
		Prompt   string `json:"prompt"`
		Position int    `json:"position"`
	}
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}

	if err := s.store.UpdatePromptQueueItem(r.Context(), sessionID, itemID, strings.TrimSpace(req.Status), req.Prompt, req.Position); err != nil {
		if errors.Is(err, store.ErrConflict) {
			writeError(w, http.StatusConflict, "queue_item_conflict", "accepted message cannot be modified or requeued")
			return
		}
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "queue item not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to update queue item")
		return
	}

	s.broker.Publish("queue.updated", map[string]any{
		"session_id": sessionID,
		"item_id":    itemID,
	})
	writeJSON(w, http.StatusOK, map[string]any{"ok": true})
}

func (s *Server) handleDeleteQueueItem(w http.ResponseWriter, r *http.Request) {
	sessionID := strings.TrimSpace(r.PathValue("id"))
	itemID := strings.TrimSpace(r.PathValue("itemId"))
	if _, err := s.store.GetSession(r.Context(), sessionID); err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "session not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to load session")
		return
	}

	if err := s.store.DeletePromptQueueItem(r.Context(), sessionID, itemID); err != nil {
		if errors.Is(err, store.ErrConflict) {
			writeError(w, http.StatusConflict, "queue_item_conflict", "accepted message can no longer be cancelled")
			return
		}
		if errors.Is(err, store.ErrConflict) {
			writeError(w, http.StatusConflict, "queue_item_conflict", "accepted message cannot be modified or requeued")
			return
		}
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "queue item not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to delete queue item")
		return
	}

	s.broker.Publish("queue.updated", map[string]any{
		"session_id": sessionID,
		"item_id":    itemID,
		"deleted":    true,
	})
	writeJSON(w, http.StatusOK, map[string]any{"ok": true})
}
