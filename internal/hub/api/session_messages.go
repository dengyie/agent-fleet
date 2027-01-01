package api

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"strconv"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/dengyie/agent-fleet/internal/hub/auth"
	"github.com/dengyie/agent-fleet/internal/hub/realtime"
	hubsession "github.com/dengyie/agent-fleet/internal/hub/session"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
	"github.com/google/uuid"
)

type sendMessageResponse struct {
	Status       string                 `json:"status"`
	OperationID  string                 `json:"operation_id,omitempty"`
	ReceiptState string                 `json:"receipt_state,omitempty"`
	CommandID    string                 `json:"command_id,omitempty"`
	QueueItemID  string                 `json:"queue_item_id,omitempty"`
	QueuedItem   *store.PromptQueueItem `json:"queued_item,omitempty"`
}

type expectedNodeConnContextKey struct{}

func withExpectedNodeConn(ctx context.Context, nc *realtime.NodeConn) context.Context {
	return context.WithValue(ctx, expectedNodeConnContextKey{}, nc)
}

func expectedNodeConn(ctx context.Context) *realtime.NodeConn {
	nc, _ := ctx.Value(expectedNodeConnContextKey{}).(*realtime.NodeConn)
	return nc
}

func (s *Server) handleGetSessionEvents(w http.ResponseWriter, r *http.Request) {
	principal, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}
	id := strings.TrimSpace(r.PathValue("id"))
	q := r.URL.Query()
	for _, key := range []string{"before_cursor", "after_cursor", "before_seq", "after_seq", "limit"} {
		if values, ok := q[key]; ok && len(values) != 1 {
			code := "invalid_cursor"
			message := "cursor parameter must be supplied once"
			if key == "limit" {
				code, message = "invalid_limit", "limit must be supplied once"
			}
			writeError(w, http.StatusBadRequest, code, message)
			return
		}
	}
	beforeCursor := strings.TrimSpace(q.Get("before_cursor"))
	afterCursor := strings.TrimSpace(q.Get("after_cursor"))
	_, hasBeforeSeq := q["before_seq"]
	_, hasAfterSeq := q["after_seq"]
	if (hasBeforeSeq || hasAfterSeq) && (q.Has("before_cursor") || q.Has("after_cursor")) {
		writeError(w, http.StatusBadRequest, "invalid_cursor", "opaque cursors cannot be mixed with legacy sequence cursors")
		return
	}
	_, hasBeforeCursor := q["before_cursor"]
	_, hasAfterCursor := q["after_cursor"]
	if hasBeforeCursor && beforeCursor == "" || hasAfterCursor && afterCursor == "" {
		writeError(w, http.StatusBadRequest, "invalid_cursor", "cursor must not be empty")
		return
	}
	if beforeCursor != "" && afterCursor != "" {
		writeError(w, http.StatusBadRequest, "invalid_cursor", "before_cursor and after_cursor cannot be combined")
		return
	}
	if beforeCursor != "" || afterCursor != "" || !hasBeforeSeq && !hasAfterSeq {
		limit := 100
		if _, ok := q["limit"]; ok {
			n, err := strconv.Atoi(strings.TrimSpace(q.Get("limit")))
			if err != nil || n < 1 || n > 200 {
				writeError(w, http.StatusBadRequest, "invalid_limit", "limit must be between 1 and 200")
				return
			}
			limit = n
		}
		page, err := s.sessions.CursorEvents(r.Context(), principal, strings.TrimSpace(r.PathValue("id")), hubsession.EventQuery{BeforeCursor: beforeCursor, AfterCursor: afterCursor, CursorMode: true, Limit: limit})
		if err != nil {
			writeSessionCursorError(w, err, "failed to query session events")
			return
		}
		events := page.Events
		if events == nil {
			events = []protocol.TranscriptEvent{}
		}
		response := map[string]any{"events": events, "has_more": page.HasMore, "before_cursor": page.BeforeCursor, "next_after_cursor": page.NextAfterCursor, "live_cursor": page.AfterCursor, "history_gap": page.HistoryGap}
		if page.EarliestCursor != "" {
			response["earliest_cursor"] = page.EarliestCursor
		}
		if page.ColdSource != "" {
			response["cold_source"] = page.ColdSource
		}
		writeJSON(w, http.StatusOK, response)
		return
	}
	limit := 100
	if raw := strings.TrimSpace(q.Get("limit")); raw != "" {
		n, err := strconv.Atoi(raw)
		if err != nil || n < 1 || n > 200 {
			writeError(w, http.StatusBadRequest, "invalid_limit", "limit must be between 1 and 200")
			return
		}
		limit = n
	}
	if hasBeforeSeq && strings.TrimSpace(q.Get("before_seq")) == "" || hasAfterSeq && strings.TrimSpace(q.Get("after_seq")) == "" || hasBeforeSeq && hasAfterSeq {
		writeError(w, http.StatusBadRequest, "invalid_cursor", "provide one non-empty legacy sequence cursor")
		return
	}

	var beforeSeq, afterSeq int64
	if raw := strings.TrimSpace(q.Get("before_seq")); raw != "" {
		parsed, err := strconv.ParseInt(raw, 10, 64)
		if err != nil || parsed < 0 {
			writeError(w, http.StatusBadRequest, "invalid_cursor", "before_seq must be a non-negative integer")
			return
		}
		beforeSeq = parsed
	}
	if raw := strings.TrimSpace(q.Get("after_seq")); raw != "" {
		parsed, err := strconv.ParseInt(raw, 10, 64)
		if err != nil || parsed < 0 {
			writeError(w, http.StatusBadRequest, "invalid_cursor", "after_seq must be a non-negative integer")
			return
		}
		afterSeq = parsed
	}

	page, err := s.sessions.Events(r.Context(), principal, id, hubsession.EventQuery{
		BeforeSeq: beforeSeq, AfterSeq: afterSeq, Limit: limit,
	})
	if err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "session not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to query session events")
		return
	}
	events := page.Events
	if events == nil {
		events = []protocol.TranscriptEvent{}
	}
	resp := map[string]any{
		"events":      events,
		"has_more":    page.HasMore,
		"history_gap": page.HistoryGap,
	}
	if page.ColdSource != "" {
		resp["cold_source"] = page.ColdSource
	}
	writeJSON(w, http.StatusOK, resp)
}

func writeSessionCursorError(w http.ResponseWriter, err error, fallback string) {
	switch {
	case errors.Is(err, hubsession.ErrInvalidCursor), errors.Is(err, hubsession.ErrInvalid):
		writeError(w, http.StatusBadRequest, "invalid_cursor", "invalid session cursor")
	case errors.Is(err, hubsession.ErrCursorExpired), errors.Is(err, store.ErrCursorExpired):
		body := map[string]any{"error": "cursor_expired", "message": "session cursor expired; restart from the latest page", "history_gap": true}
		var expired *hubsession.ExpiredCursorError
		if errors.As(err, &expired) && expired.EarliestCursor != "" {
			body["earliest_cursor"] = expired.EarliestCursor
		}
		writeJSON(w, http.StatusGone, body)
	case errors.Is(err, store.ErrNotFound):
		writeError(w, http.StatusNotFound, "not_found", "session not found")
	case errors.Is(err, hubsession.ErrUnauthorized), errors.Is(err, store.ErrOperatorUnauthorized):
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
	default:
		writeError(w, http.StatusInternalServerError, "internal_error", fallback)
	}
}

func (s *Server) handleSendSessionMessage(w http.ResponseWriter, r *http.Request) {
	principal, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	var req struct {
		Text          string `json:"text"`
		ClientToken   string `json:"client_token"`
		AccountSlot   *int   `json:"account_slot"`
		RotationGroup string `json:"rotation_group"`
		Model         string `json:"model"`
		Effort        string `json:"effort"`
		Mode          string `json:"mode"`
	}
	if err := decodeSessionMessageJSON(w, r, &req); err != nil {
		if errors.Is(err, errSessionMessagePayloadTooLarge) {
			writeError(w, http.StatusRequestEntityTooLarge, "payload_too_large", "session message request exceeds the allowed size")
		} else {
			writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		}
		return
	}
	if len([]byte(req.Text)) > 256*1024 {
		writeError(w, http.StatusRequestEntityTooLarge, "payload_too_large", "session message text exceeds 256 KiB")
		return
	}
	if !utf8.ValidString(req.Text) {
		writeError(w, http.StatusBadRequest, "invalid_request", "text must be valid UTF-8")
		return
	}
	if strings.TrimSpace(req.Text) == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "text is required")
		return
	}
	req.RotationGroup = strings.TrimSpace(req.RotationGroup)
	req.Model = strings.TrimSpace(req.Model)
	req.Effort = strings.TrimSpace(req.Effort)
	req.Mode = strings.TrimSpace(req.Mode)
	accountSlot := 0
	accountSlotExplicit := req.AccountSlot != nil
	if req.AccountSlot != nil {
		accountSlot = *req.AccountSlot
	}
	if accountSlot < 0 {
		writeError(w, http.StatusBadRequest, "invalid_request", "account_slot must be non-negative")
		return
	}
	if len([]rune(req.RotationGroup)) > 24 {
		writeError(w, http.StatusBadRequest, "invalid_request", "rotation_group must be at most 24 characters")
		return
	}

	receipt, err := s.sessions.Append(r.Context(), principal, strings.TrimSpace(r.PathValue("id")), hubsession.AppendRequest{
		Text: req.Text, ClientToken: req.ClientToken, AccountSlot: accountSlot, AccountSlotExplicit: accountSlotExplicit,
		RotationGroup: req.RotationGroup, Model: req.Model, Effort: req.Effort, Mode: req.Mode,
	})
	if err != nil {
		switch {
		case errors.Is(err, store.ErrNativeAccountPinned):
			writeError(w, http.StatusConflict, "session_account_pinned", "native session account cannot be changed")
		case errors.Is(err, store.ErrInvalidClientToken):
			writeError(w, http.StatusBadRequest, "invalid_client_token", "client_token must be 1-128 ASCII characters from [A-Za-z0-9._:-]")
		case errors.Is(err, store.ErrConflict):
			writeError(w, http.StatusConflict, "idempotency_conflict", "client_token is already bound to a different session message")
		case errors.Is(err, hubsession.ErrUnauthorized):
			writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		case errors.Is(err, store.ErrNotFound):
			writeError(w, http.StatusNotFound, "not_found", "session not found")
		case errors.Is(err, hubsession.ErrInvalid):
			writeError(w, http.StatusBadRequest, "invalid_request", "invalid session message request")
		default:
			s.logger.Warn("session message operation failed", "session_id", r.PathValue("id"), "err", err)
			writeError(w, http.StatusInternalServerError, "internal_error", "failed to accept session message")
		}
		return
	}
	writeJSON(w, http.StatusOK, sendMessageResponse{
		Status: receipt.Status, OperationID: receipt.OperationID, ReceiptState: receipt.ReceiptState,
		CommandID: receipt.CommandID, QueueItemID: receipt.QueueItemID, QueuedItem: receipt.QueuedItem,
	})
}

var errSessionMessagePayloadTooLarge = errors.New("session message payload too large")

func decodeSessionMessageJSON(w http.ResponseWriter, r *http.Request, dst any) error {
	if r.Body == nil {
		return errors.New("empty request body")
	}
	const maxBodyBytes = 320 * 1024
	r.Body = http.MaxBytesReader(w, r.Body, maxBodyBytes)
	raw, err := io.ReadAll(r.Body)
	if err != nil {
		var tooLarge *http.MaxBytesError
		if errors.As(err, &tooLarge) {
			return errSessionMessagePayloadTooLarge
		}
		return err
	}
	if len(raw) > maxBodyBytes {
		return errSessionMessagePayloadTooLarge
	}
	if !utf8.Valid(raw) {
		return errors.New("request JSON is not valid UTF-8")
	}
	if err := json.Unmarshal(raw, dst); err != nil {
		return err
	}
	return nil
}

func commandHTTPStatus(dbStatus string) string {
	switch dbStatus {
	case "pending", "queued":
		return "queued"
	default:
		return "dispatched"
	}
}

func (s *Server) tryDispatchCommand(r *http.Request, cmdRec store.CommandRecord) bool {
	return s.tryDispatchCommandCtx(r.Context(), cmdRec)
}

func (s *Server) tryDispatchCommandWithArgs(r *http.Request, cmdRec store.CommandRecord, wireArgs json.RawMessage) bool {
	dispatched, _ := s.tryDispatchCommandDetailedWithArgs(r.Context(), cmdRec, wireArgs)
	return dispatched
}

func (s *Server) tryDispatchCommandCtx(ctx context.Context, cmdRec store.CommandRecord) bool {
	dispatched, _ := s.tryDispatchCommandDetailed(ctx, cmdRec)
	return dispatched
}

func (s *Server) tryDispatchCommandDetailed(ctx context.Context, cmdRec store.CommandRecord) (bool, error) {
	return s.tryDispatchCommandDetailedWithArgs(ctx, cmdRec, nil)
}

func (s *Server) tryDispatchCommandDetailedWithArgs(ctx context.Context, cmdRec store.CommandRecord, wireArgs json.RawMessage) (bool, error) {
	if cmdRec.NodeID == "" || !s.nodeHub.IsOnline(cmdRec.NodeID) {
		s.broker.Publish("command.updated", map[string]any{
			"command_id": cmdRec.ID,
			"session_id": cmdRec.SessionID,
			"node_id":    cmdRec.NodeID,
			"status":     cmdRec.Status,
		})
		return false, nil
	}
	claimed, err := s.store.ClaimSessionMessageDispatch(ctx, cmdRec.ID)
	if err != nil || !claimed {
		return false, err
	}
	nonce, err := randomHex(16)
	if err != nil {
		return false, err
	}
	now := time.Now().UTC()
	payloadArgs := cmdRec.Args
	if len(wireArgs) > 0 {
		payloadArgs = wireArgs
	}
	payload := protocol.CommandPayload{
		CommandID: cmdRec.ID,
		NodeID:    cmdRec.NodeID,
		SessionID: cmdRec.SessionID,
		Action:    cmdRec.Action,
		Args:      payloadArgs,
		Nonce:     nonce,
		IssuedAt:  now,
		ExpiresAt: now.Add(5 * time.Minute),
	}
	signedCmd, err := protocol.SignCommand(s.hubPrivKey, payload)
	if err != nil {
		s.logger.Warn("failed to sign command", "command_id", cmdRec.ID, "err", err)
		return false, err
	}
	var sendErr error
	if expected := expectedNodeConn(ctx); expected != nil {
		sendErr = s.nodeHub.SendCommandOnConnection(ctx, cmdRec.NodeID, expected, signedCmd)
	} else {
		sendErr = s.nodeHub.SendCommand(ctx, cmdRec.NodeID, signedCmd)
	}
	if err := sendErr; err != nil {
		s.logger.Warn("failed to send command to node", "command_id", cmdRec.ID, "node_id", cmdRec.NodeID, "err", err)
		if errors.Is(err, realtime.ErrNodeConnectionReplaced) {
			rollback := s.store.RollbackSessionMessageDispatchClaim
			if cmdRec.Action == "session.answer" {
				rollback = s.store.RollbackSessionAnswerDispatchClaim
			}
			if rolledBack, rollbackErr := rollback(context.WithoutCancel(ctx), cmdRec.ID); rollbackErr != nil {
				return false, rollbackErr
			} else if rolledBack {
				return false, err
			}
		}
		if errors.Is(err, realtime.ErrProtocolCapabilityRequired) {
			message := "node must support " + protocol.CapabilitySessionAccountSlotPresence + " for explicit AGY account_slot 0"
			if rejectErr := s.store.RejectCommandDispatch(context.WithoutCancel(ctx), cmdRec.ID, "node_capability_required", message); rejectErr != nil {
				return false, rejectErr
			}
			if current, getErr := s.store.GetCommand(context.WithoutCancel(ctx), cmdRec.ID); getErr == nil {
				s.broker.Publish("command.updated", map[string]any{
					"command_id": current.ID, "session_id": current.SessionID, "node_id": current.NodeID,
					"status": current.Status, "error_code": current.ErrorCode, "message": current.Message,
				})
			}
		}
		return false, err
	}
	if err := s.store.UpdateCommandStatus(context.WithoutCancel(ctx), cmdRec.ID, "dispatched", "", "", nil, nil); err != nil {
		return false, err
	}
	current, err := s.store.GetCommand(context.WithoutCancel(ctx), cmdRec.ID)
	if err != nil {
		return false, err
	}
	s.broker.Publish("command.updated", map[string]any{
		"command_id": cmdRec.ID,
		"session_id": cmdRec.SessionID,
		"node_id":    cmdRec.NodeID,
		"status":     current.Status,
	})
	return true, nil
}

func (s *Server) appendUserMessageEvent(ctx context.Context, sessID, text string) (int64, error) {
	return s.sessions.AppendUserMessageEvent(ctx, sessID, text)
}

func (s *Server) handleStopSession(w http.ResponseWriter, r *http.Request) {
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	id := strings.TrimSpace(r.PathValue("id"))
	sess, err := s.store.GetSession(r.Context(), id)
	if err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "session not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to load session")
		return
	}

	s.clearPendingApprovals(sess.ID)
	s.clearPendingQuestions(sess.ID)
	if sess.NodeID == "" {
		_ = s.store.UpdateSessionStatus(r.Context(), sess.ID, protocol.StatusIdle, sess.LastSeq)
		writeJSON(w, http.StatusOK, map[string]any{"ok": true})
		return
	}

	argsBytes, _ := json.Marshal(map[string]any{
		"session_id": sess.ID,
		"native_id":  sess.NativeID,
		"engine":     sess.Engine,
	})
	cmdRec, _, err := s.store.CreateOrGetCommand(r.Context(), store.CommandRecord{
		ClientToken: uuid.NewString(),
		NodeID:      sess.NodeID,
		SessionID:   sess.ID,
		Action:      "session.stop",
		Args:        argsBytes,
		Status:      "pending",
		CreatedBy:   p.User.ID,
	})
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to create stop command")
		return
	}

	s.tryDispatchCommand(r, cmdRec)
	s.recordAudit(r.Context(), r, &p.User, "session.stop", "session", sess.ID, map[string]string{
		"command_id": cmdRec.ID,
	})

	writeJSON(w, http.StatusOK, map[string]any{
		"ok":         true,
		"command_id": cmdRec.ID,
	})
}

func (s *Server) handleSteerSession(w http.ResponseWriter, r *http.Request) {
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	id := strings.TrimSpace(r.PathValue("id"))
	sess, err := s.store.GetSession(r.Context(), id)
	if err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "session not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to load session")
		return
	}
	if sess.NodeID == "" {
		writeError(w, http.StatusBadRequest, "missing_node", "session has no target node")
		return
	}

	var req struct {
		Text        string `json:"text"`
		ClientToken string `json:"client_token"`
		Mode        string `json:"mode"`
	}
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}
	req.Text = strings.TrimSpace(req.Text)
	req.ClientToken = strings.TrimSpace(req.ClientToken)
	req.Mode = strings.ToLower(strings.TrimSpace(req.Mode))
	if req.Text == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "text is required")
		return
	}
	if req.Mode == "" {
		req.Mode = "auto"
	}
	switch req.Mode {
	case "auto", "live_stdin", "queue_fallback":
	default:
		writeError(w, http.StatusBadRequest, "invalid_request", "mode must be 'auto', 'live_stdin', or 'queue_fallback'")
		return
	}

	if sess.Status != protocol.StatusRunning {
		writeError(w, http.StatusConflict, "session_not_running", "session is not currently running")
		return
	}

	clientToken := req.ClientToken
	if clientToken == "" {
		clientToken = uuid.NewString()
	}

	cmdID := uuid.NewString()
	argsBytes, err := json.Marshal(protocol.SessionSteerArgs{
		SessionID: sess.ID,
		CommandID: cmdID,
		Text:      req.Text,
		Mode:      req.Mode,
	})
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to encode steer command args")
		return
	}

	cmdRec, created, err := s.store.CreateOrGetCommand(r.Context(), store.CommandRecord{
		ID:          cmdID,
		ClientToken: clientToken,
		NodeID:      sess.NodeID,
		SessionID:   sess.ID,
		Action:      "session.steer",
		Args:        argsBytes,
		Status:      "pending",
		CreatedBy:   p.User.ID,
	})
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to create steer command")
		return
	}
	if !created {
		if cmdRec.Status == "queued" && len(cmdRec.Output) > 0 {
			var existingItem store.PromptQueueItem
			if json.Unmarshal(cmdRec.Output, &existingItem) == nil && existingItem.ID != "" {
				writeJSON(w, http.StatusOK, map[string]any{
					"status":      "queued_priority",
					"command_id":  cmdRec.ID,
					"queued_item": existingItem,
				})
				return
			}
		}
		writeJSON(w, http.StatusOK, map[string]any{
			"status":     "dispatched",
			"command_id": cmdRec.ID,
		})
		return
	}

	enqueueFallback := func() {
		item, enqErr := s.store.EnqueuePrompt(r.Context(), store.PromptQueueItem{
			SessionID: sess.ID,
			Position:  1,
			Prompt:    req.Text,
			Status:    "queued",
			CreatedBy: p.User.ID,
		})
		if enqErr != nil {
			writeError(w, http.StatusInternalServerError, "internal_error", "failed to enqueue priority steer prompt")
			return
		}
		itemBytes, _ := json.Marshal(item)
		_ = s.store.UpdateCommandStatus(r.Context(), cmdRec.ID, "queued", "", "", itemBytes, nil)
		s.broker.Publish("queue.updated", map[string]any{
			"session_id": sess.ID,
			"item":       item,
		})
		s.recordAudit(r.Context(), r, &p.User, "session.steer", "session", sess.ID, map[string]any{
			"command_id":    cmdRec.ID,
			"mode":          req.Mode,
			"status":        "queued_priority",
			"queue_item_id": item.ID,
		})
		writeJSON(w, http.StatusOK, map[string]any{
			"status":      "queued_priority",
			"command_id":  cmdRec.ID,
			"queued_item": item,
		})
	}

	if req.Mode == "queue_fallback" || !s.nodeHub.IsOnline(sess.NodeID) {
		enqueueFallback()
		return
	}

	if !s.tryDispatchCommand(r, cmdRec) {
		enqueueFallback()
		return
	}

	s.recordAudit(r.Context(), r, &p.User, "session.steer", "session", sess.ID, map[string]any{
		"command_id": cmdRec.ID,
		"mode":       req.Mode,
		"status":     "dispatched",
	})
	writeJSON(w, http.StatusOK, map[string]any{
		"status":     "dispatched",
		"command_id": cmdRec.ID,
	})
}
