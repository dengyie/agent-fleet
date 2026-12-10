package api

import (
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"sort"
	"strconv"
	"strings"

	"github.com/dengyie/agent-fleet/internal/hub/auth"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
	"github.com/google/uuid"
)

func (s *Server) handleListTurns(w http.ResponseWriter, r *http.Request) {
	id := strings.TrimSpace(r.PathValue("id"))
	if _, err := s.store.GetSession(r.Context(), id); err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "session not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to load session")
		return
	}

	limit := 50
	if raw := strings.TrimSpace(r.URL.Query().Get("limit")); raw != "" {
		if n, err := strconv.Atoi(raw); err == nil && n > 0 {
			limit = n
		}
	}
	if limit > 500 {
		limit = 500
	}

	turns, err := s.store.ListTurnResults(r.Context(), id, limit)
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to list turn results")
		return
	}
	if turns == nil {
		turns = []store.TurnResultRecord{}
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"turns": turns,
	})
}

func (s *Server) handleListComments(w http.ResponseWriter, r *http.Request) {
	id := strings.TrimSpace(r.PathValue("id"))
	if _, err := s.store.GetSession(r.Context(), id); err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "session not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to load session")
		return
	}

	status := strings.TrimSpace(r.URL.Query().Get("status"))
	comments, err := s.store.ListReviewComments(r.Context(), id, status)
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to list review comments")
		return
	}
	if comments == nil {
		comments = []store.ReviewCommentRecord{}
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"comments": comments,
	})
}

func (s *Server) handleCreateComment(w http.ResponseWriter, r *http.Request) {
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
		TurnID    string `json:"turn_id"`
		FilePath  string `json:"file_path"`
		LineStart int    `json:"line_start"`
		LineEnd   int    `json:"line_end"`
		Body      string `json:"body"`
	}
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}

	req.TurnID = strings.TrimSpace(req.TurnID)
	req.FilePath = strings.TrimSpace(req.FilePath)
	req.Body = strings.TrimSpace(req.Body)
	if req.FilePath == "" || req.Body == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "file_path and body are required")
		return
	}
	if req.LineStart < 0 || req.LineEnd < 0 {
		writeError(w, http.StatusBadRequest, "invalid_request", "line numbers must be non-negative")
		return
	}
	if req.LineEnd == 0 && req.LineStart > 0 {
		req.LineEnd = req.LineStart
	}

	if req.TurnID != "" {
		turn, err := s.store.GetTurnResult(r.Context(), req.TurnID)
		if err != nil {
			if errors.Is(err, store.ErrNotFound) {
				writeError(w, http.StatusNotFound, "not_found", "turn_id not found")
				return
			}
			writeError(w, http.StatusInternalServerError, "internal_error", "failed to load turn result")
			return
		}
		if turn.SessionID != id {
			writeError(w, http.StatusBadRequest, "invalid_request", "turn_id does not belong to session")
			return
		}
	}

	rec, err := s.store.CreateReviewComment(r.Context(), store.ReviewCommentRecord{
		SessionID: id,
		TurnID:    req.TurnID,
		FilePath:  req.FilePath,
		LineStart: req.LineStart,
		LineEnd:   req.LineEnd,
		Body:      req.Body,
		Status:    "open",
		CreatedBy: p.User.ID,
	})
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to create review comment")
		return
	}

	s.broker.Publish("comment.updated", map[string]any{
		"session_id": id,
		"comment":    rec,
	})

	writeJSON(w, http.StatusOK, map[string]any{
		"comment": rec,
	})
}

func (s *Server) handleUpdateComment(w http.ResponseWriter, r *http.Request) {
	sessionID := strings.TrimSpace(r.PathValue("id"))
	commentID := strings.TrimSpace(r.PathValue("commentId"))
	if _, err := s.store.GetSession(r.Context(), sessionID); err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "session not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to load session")
		return
	}

	var req struct {
		Status string `json:"status"`
	}
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}
	status := strings.TrimSpace(req.Status)
	if status != "open" && status != "resolved" {
		writeError(w, http.StatusBadRequest, "invalid_request", "status must be 'open' or 'resolved'")
		return
	}

	if err := s.store.UpdateReviewCommentStatus(r.Context(), sessionID, commentID, status); err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "review comment not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to update review comment")
		return
	}

	var updatedComment any = map[string]any{
		"id":         commentID,
		"session_id": sessionID,
		"status":     status,
	}
	if list, listErr := s.store.ListReviewComments(r.Context(), sessionID, ""); listErr == nil {
		for _, c := range list {
			if c.ID == commentID {
				updatedComment = c
				break
			}
		}
	}
	s.broker.Publish("comment.updated", map[string]any{
		"session_id": sessionID,
		"comment":    updatedComment,
	})

	writeJSON(w, http.StatusOK, map[string]any{"ok": true})
}

func (s *Server) handleSendCommentsToQueue(w http.ResponseWriter, r *http.Request) {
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
		CommentIDs []string `json:"comment_ids"`
	}
	if err := decodeOptionalJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}

	var selected []store.ReviewCommentRecord
	if len(req.CommentIDs) > 0 {
		allComments, err := s.store.ListReviewComments(r.Context(), id, "")
		if err != nil {
			writeError(w, http.StatusInternalServerError, "internal_error", "failed to list review comments")
			return
		}
		wanted := make(map[string]bool, len(req.CommentIDs))
		for _, cid := range req.CommentIDs {
			cid = strings.TrimSpace(cid)
			if cid != "" {
				wanted[cid] = true
			}
		}
		for _, c := range allComments {
			if wanted[c.ID] {
				selected = append(selected, c)
			}
		}
	} else {
		openComments, err := s.store.ListReviewComments(r.Context(), id, "open")
		if err != nil {
			writeError(w, http.StatusInternalServerError, "internal_error", "failed to list open review comments")
			return
		}
		selected = openComments
	}

	if len(selected) == 0 {
		writeError(w, http.StatusBadRequest, "no_comments", "no matching review comments to send")
		return
	}

	prompt := formatReviewPrompt(selected)
	item, err := s.store.EnqueuePrompt(r.Context(), store.PromptQueueItem{
		SessionID: id,
		Prompt:    prompt,
		Status:    "queued",
		CreatedBy: p.User.ID,
	})
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to enqueue review prompt")
		return
	}

	commentIDs := make([]string, len(selected))
	for i, c := range selected {
		commentIDs[i] = c.ID
	}
	if err := s.store.MarkCommentsSentToQueue(r.Context(), commentIDs, item.ID); err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to mark comments as sent")
		return
	}

	s.broker.Publish("queue.updated", map[string]any{
		"session_id": id,
		"item":       item,
	})

	status := "queued"
	if dispatchedID, dispatched := s.drainPromptQueueOnce(r.Context(), id); dispatched && dispatchedID == item.ID {
		status = "dispatched"
		item.Status = "dispatched"
	}

	writeJSON(w, http.StatusOK, map[string]any{
		"status": status,
		"item":   item,
		"prompt": prompt,
	})
}

func formatReviewPrompt(comments []store.ReviewCommentRecord) string {
	var b strings.Builder
	b.WriteString("Please address the following code review comments:\n")
	for i, c := range comments {
		loc := c.FilePath
		if c.LineStart > 0 {
			if c.LineEnd > c.LineStart {
				loc = fmt.Sprintf("%s:%d-%d", c.FilePath, c.LineStart, c.LineEnd)
			} else {
				loc = fmt.Sprintf("%s:%d", c.FilePath, c.LineStart)
			}
		}
		fmt.Fprintf(&b, "\n%d. [%s]\n%s\n", i+1, loc, strings.TrimSpace(c.Body))
	}
	return b.String()
}

func (s *Server) addPendingApproval(req protocol.ApprovalRequestPayload) {
	if req.SessionID == "" || req.RequestID == "" {
		return
	}
	s.approvalsMu.Lock()
	defer s.approvalsMu.Unlock()
	if s.pendingApprovals == nil {
		s.pendingApprovals = make(map[string]map[string]protocol.ApprovalRequestPayload)
	}
	byReq, ok := s.pendingApprovals[req.SessionID]
	if !ok {
		byReq = make(map[string]protocol.ApprovalRequestPayload)
		s.pendingApprovals[req.SessionID] = byReq
	}
	byReq[req.RequestID] = req
}

func (s *Server) removePendingApproval(sessionID, requestID string) int {
	if sessionID == "" || requestID == "" {
		return 0
	}
	s.approvalsMu.Lock()
	defer s.approvalsMu.Unlock()
	byReq := s.pendingApprovals[sessionID]
	if byReq == nil {
		return 0
	}
	delete(byReq, requestID)
	if len(byReq) == 0 {
		delete(s.pendingApprovals, sessionID)
		return 0
	}
	return len(byReq)
}

func (s *Server) clearPendingApprovals(sessionID string) {
	if sessionID == "" {
		return
	}
	s.approvalsMu.Lock()
	delete(s.pendingApprovals, sessionID)
	s.approvalsMu.Unlock()
}

func (s *Server) listPendingApprovals(sessionID string) []protocol.ApprovalRequestPayload {
	s.approvalsMu.RLock()
	byReq := s.pendingApprovals[sessionID]
	if len(byReq) == 0 {
		s.approvalsMu.RUnlock()
		return []protocol.ApprovalRequestPayload{}
	}
	out := make([]protocol.ApprovalRequestPayload, 0, len(byReq))
	for _, req := range byReq {
		out = append(out, req)
	}
	s.approvalsMu.RUnlock()

	sort.Slice(out, func(i, j int) bool {
		if !out[i].CreatedAt.Equal(out[j].CreatedAt) {
			return out[i].CreatedAt.Before(out[j].CreatedAt)
		}
		return out[i].RequestID < out[j].RequestID
	})
	return out
}

func resolveApprovalDecision(approvedPtr *bool, decision string) (bool, string, error) {
	d := strings.ToLower(strings.TrimSpace(decision))
	if approvedPtr != nil {
		approved := *approvedPtr
		if d != "" {
			return approved, d, nil
		}
		if approved {
			return true, "approve", nil
		}
		return false, "deny", nil
	}
	switch d {
	case "approve", "approved", "allow", "allow_once", "yes":
		return true, d, nil
	case "deny", "denied", "reject", "rejected", "no":
		return false, d, nil
	case "":
		return false, "deny", nil
	default:
		return false, "", fmt.Errorf("unsupported approval decision %q", decision)
	}
}

func (s *Server) handleListSessionApprovals(w http.ResponseWriter, r *http.Request) {
	id := strings.TrimSpace(r.PathValue("id"))
	if _, err := s.store.GetSession(r.Context(), id); err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "session not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to load session")
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"approvals": s.listPendingApprovals(id),
	})
}

func (s *Server) handleApproveSession(w http.ResponseWriter, r *http.Request) {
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
		RequestID string `json:"request_id"`
		Approved  *bool  `json:"approved"`
		Decision  string `json:"decision"`
		Reason    string `json:"reason"`
	}
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}
	req.RequestID = strings.TrimSpace(req.RequestID)
	req.Reason = strings.TrimSpace(req.Reason)
	if req.RequestID == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "request_id is required")
		return
	}
	approved, decisionStr, err := resolveApprovalDecision(req.Approved, req.Decision)
	if err != nil {
		writeError(w, http.StatusBadRequest, "invalid_request", err.Error())
		return
	}

	argsBytes, _ := json.Marshal(protocol.ApprovalDecisionArgs{
		SessionID: sess.ID,
		RequestID: req.RequestID,
		Approved:  approved,
		Reason:    req.Reason,
	})
	cmdRec, _, err := s.store.CreateOrGetCommand(r.Context(), store.CommandRecord{
		ClientToken: uuid.NewString(),
		NodeID:      sess.NodeID,
		SessionID:   sess.ID,
		Action:      "session.approve",
		Args:        argsBytes,
		Status:      "pending",
		CreatedBy:   p.User.ID,
	})
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to create approval command")
		return
	}

	remaining := s.removePendingApproval(sess.ID, req.RequestID)
	s.broker.Publish("approval.decided", map[string]any{
		"session_id": sess.ID,
		"request_id": req.RequestID,
		"decision":   decisionStr,
		"approved":   approved,
	})
	if approved && remaining == 0 {
		if err := s.store.UpdateSessionStatus(r.Context(), sess.ID, protocol.StatusRunning, sess.LastSeq); err == nil {
			if updated, getErr := s.store.GetSession(r.Context(), sess.ID); getErr == nil {
				s.broker.Publish("session.updated", toSessionDTO(updated))
			}
		}
	}

	s.tryDispatchCommand(r, cmdRec)
	s.recordAudit(r.Context(), r, &p.User, "session.approve", "session", sess.ID, map[string]any{
		"command_id": cmdRec.ID,
		"request_id": req.RequestID,
		"approved":   approved,
		"decision":   decisionStr,
	})

	writeJSON(w, http.StatusOK, map[string]any{
		"ok":         true,
		"command_id": cmdRec.ID,
	})
}

func (s *Server) addPendingQuestion(req protocol.QuestionRequestPayload) {
	if req.SessionID == "" || req.RequestID == "" {
		return
	}
	s.questionsMu.Lock()
	defer s.questionsMu.Unlock()
	if s.pendingQuestions == nil {
		s.pendingQuestions = make(map[string]map[string]protocol.QuestionRequestPayload)
	}
	byReq, ok := s.pendingQuestions[req.SessionID]
	if !ok {
		byReq = make(map[string]protocol.QuestionRequestPayload)
		s.pendingQuestions[req.SessionID] = byReq
	}
	byReq[req.RequestID] = req
}

func (s *Server) removePendingQuestion(sessionID, requestID string) int {
	if sessionID == "" || requestID == "" {
		return 0
	}
	s.questionsMu.Lock()
	defer s.questionsMu.Unlock()
	byReq := s.pendingQuestions[sessionID]
	if byReq == nil {
		return 0
	}
	delete(byReq, requestID)
	if len(byReq) == 0 {
		delete(s.pendingQuestions, sessionID)
		return 0
	}
	return len(byReq)
}

func (s *Server) clearPendingQuestions(sessionID string) {
	if sessionID == "" {
		return
	}
	s.questionsMu.Lock()
	delete(s.pendingQuestions, sessionID)
	s.questionsMu.Unlock()
}

func (s *Server) listPendingQuestions(sessionID string) []protocol.QuestionRequestPayload {
	s.questionsMu.RLock()
	byReq := s.pendingQuestions[sessionID]
	if len(byReq) == 0 {
		s.questionsMu.RUnlock()
		return []protocol.QuestionRequestPayload{}
	}
	out := make([]protocol.QuestionRequestPayload, 0, len(byReq))
	for _, req := range byReq {
		out = append(out, req)
	}
	s.questionsMu.RUnlock()

	sort.Slice(out, func(i, j int) bool {
		if !out[i].CreatedAt.Equal(out[j].CreatedAt) {
			return out[i].CreatedAt.Before(out[j].CreatedAt)
		}
		return out[i].RequestID < out[j].RequestID
	})
	return out
}

func (s *Server) handleListSessionQuestions(w http.ResponseWriter, r *http.Request) {
	id := strings.TrimSpace(r.PathValue("id"))
	if _, err := s.store.GetSession(r.Context(), id); err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "session not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to load session")
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"questions": s.listPendingQuestions(id),
	})
}

func (s *Server) handleAnswerSessionQuestion(w http.ResponseWriter, r *http.Request) {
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
		RequestID         string   `json:"request_id"`
		ClientToken       string   `json:"client_token"`
		Answer            string   `json:"answer"`
		SelectedOptionIDs []string `json:"selected_option_ids"`
		Dismissed         bool     `json:"dismissed"`
	}
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}
	req.RequestID = strings.TrimSpace(req.RequestID)
	req.ClientToken = strings.TrimSpace(req.ClientToken)
	req.Answer = strings.TrimSpace(req.Answer)
	selectedIDs := make([]string, 0, len(req.SelectedOptionIDs))
	for _, optID := range req.SelectedOptionIDs {
		if trimmed := strings.TrimSpace(optID); trimmed != "" {
			selectedIDs = append(selectedIDs, trimmed)
		}
	}
	if req.RequestID == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "request_id is required")
		return
	}
	if !req.Dismissed && req.Answer == "" && len(selectedIDs) == 0 {
		writeError(w, http.StatusBadRequest, "invalid_request", "answer, selected_option_ids, or dismissed=true is required")
		return
	}

	clientToken := req.ClientToken
	if clientToken == "" {
		clientToken = uuid.NewString()
	}

	originatingCommand := ""
	for _, pending := range s.listPendingQuestions(sess.ID) {
		if pending.RequestID == req.RequestID && pending.Delivery == "native_permission" {
			originatingCommand = pending.CommandID
			break
		}
	}
	argsBytes, err := json.Marshal(protocol.QuestionAnswerArgs{
		CommandID:         originatingCommand,
		SessionID:         sess.ID,
		RequestID:         req.RequestID,
		Answer:            req.Answer,
		SelectedOptionIDs: selectedIDs,
		Dismissed:         req.Dismissed,
	})
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to encode question answer args")
		return
	}

	cmdRec, created, err := s.store.CreateOrGetCommand(r.Context(), store.CommandRecord{
		ClientToken: clientToken,
		NodeID:      sess.NodeID,
		SessionID:   sess.ID,
		Action:      "session.answer",
		Args:        argsBytes,
		Status:      "pending",
		CreatedBy:   p.User.ID,
	})
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to create question answer command")
		return
	}
	if !created {
		writeJSON(w, http.StatusOK, map[string]any{
			"ok":         true,
			"command_id": cmdRec.ID,
			"status":     commandHTTPStatus(cmdRec.Status),
		})
		return
	}

	s.removePendingQuestion(sess.ID, req.RequestID)
	s.broker.Publish("question.answered", map[string]any{
		"session_id": sess.ID,
		"request_id": req.RequestID,
		"dismissed":  req.Dismissed,
	})
	if sess.Status == protocol.StatusWaitingInput &&
		len(s.listPendingQuestions(sess.ID)) == 0 &&
		len(s.listPendingApprovals(sess.ID)) == 0 {
		if err := s.store.UpdateSessionStatus(r.Context(), sess.ID, protocol.StatusRunning, sess.LastSeq); err == nil {
			if updated, getErr := s.store.GetSession(r.Context(), sess.ID); getErr == nil {
				s.broker.Publish("session.updated", toSessionDTO(updated))
			}
		}
	}

	s.tryDispatchCommand(r, cmdRec)
	s.recordAudit(r.Context(), r, &p.User, "session.answer", "session", sess.ID, map[string]any{
		"command_id":          cmdRec.ID,
		"request_id":          req.RequestID,
		"dismissed":           req.Dismissed,
		"selected_option_ids": selectedIDs,
	})

	writeJSON(w, http.StatusOK, map[string]any{
		"ok":         true,
		"command_id": cmdRec.ID,
	})
}

func (s *Server) handleListProviderAccounts(w http.ResponseWriter, r *http.Request) {
	provider := strings.TrimSpace(r.URL.Query().Get("provider"))
	accounts, err := s.store.ListProviderAccounts(r.Context(), provider)
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to list provider accounts")
		return
	}
	if accounts == nil {
		accounts = []store.ProviderAccountRecord{}
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"accounts": accounts,
	})
}

func (s *Server) handleUpsertProviderAccount(w http.ResponseWriter, r *http.Request) {
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	var req struct {
		ID          string          `json:"id"`
		Provider    string          `json:"provider"`
		Label       string          `json:"label"`
		Slot        int             `json:"slot"`
		Credentials map[string]any  `json:"credentials"`
		Metadata    json.RawMessage `json:"metadata"`
		Status      string          `json:"status"`
	}
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}

	req.ID = strings.TrimSpace(req.ID)
	req.Provider = strings.TrimSpace(req.Provider)
	req.Label = strings.TrimSpace(req.Label)
	req.Status = strings.TrimSpace(req.Status)
	if req.Provider == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "provider is required")
		return
	}
	if req.Slot < 0 {
		writeError(w, http.StatusBadRequest, "invalid_request", "slot must be non-negative")
		return
	}
	if s.keyRing == nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "encryption keyring is not configured")
		return
	}

	credsMap := req.Credentials
	if credsMap == nil {
		credsMap = map[string]any{}
	}
	credPlain, err := json.Marshal(credsMap)
	if err != nil {
		writeError(w, http.StatusBadRequest, "invalid_request", "invalid credentials payload")
		return
	}
	aad := fmt.Sprintf("provider_account:%s:%d", req.Provider, req.Slot)
	credEnc, err := s.keyRing.Encrypt(credPlain, aad)
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to encrypt credentials")
		return
	}

	saved, err := s.store.UpsertProviderAccount(r.Context(), store.ProviderAccountRecord{
		ID:             req.ID,
		Provider:       req.Provider,
		Label:          req.Label,
		Slot:           req.Slot,
		CredentialsEnc: credEnc,
		MetadataJSON:   req.Metadata,
		Status:         req.Status,
	})
	if err != nil {
		if errors.Is(err, store.ErrConflict) {
			writeError(w, http.StatusConflict, "conflict", err.Error())
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to save provider account")
		return
	}

	s.recordAudit(r.Context(), r, &p.User, "provider_account.upsert", "provider_account", saved.ID, map[string]any{
		"provider": saved.Provider,
		"slot":     saved.Slot,
	})

	writeJSON(w, http.StatusOK, map[string]any{
		"account": saved,
	})
}

func (s *Server) handleDeleteProviderAccount(w http.ResponseWriter, r *http.Request) {
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	id := strings.TrimSpace(r.PathValue("id"))
	if id == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "provider account id is required")
		return
	}
	if err := s.store.DeleteProviderAccount(r.Context(), id); err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "provider account not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to delete provider account")
		return
	}

	s.recordAudit(r.Context(), r, &p.User, "provider_account.delete", "provider_account", id, nil)
	writeJSON(w, http.StatusOK, map[string]any{"ok": true})
}
