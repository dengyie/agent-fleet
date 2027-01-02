package api

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"sort"
	"strconv"
	"strings"
	"time"

	"github.com/dengyie/agent-fleet/internal/hub/auth"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
	"github.com/google/uuid"
)

func (s *Server) handleListTurns(w http.ResponseWriter, r *http.Request) {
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
	publicTurns := make([]map[string]any, 0, len(turns))
	for _, turn := range turns {
		publicTurns = append(publicTurns, publicTurnResult(sess, turn))
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"turns": publicTurns,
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

func (s *Server) restorePendingApprovals(ctx context.Context) error {
	rows, err := s.store.ListPendingApprovals(ctx)
	if err != nil {
		return err
	}
	s.approvalsMu.Lock()
	defer s.approvalsMu.Unlock()
	for _, req := range rows {
		if req.SessionID == "" || req.RequestID == "" {
			continue
		}
		byReq, ok := s.pendingApprovals[req.SessionID]
		if !ok {
			byReq = make(map[string]protocol.ApprovalRequestPayload)
			s.pendingApprovals[req.SessionID] = byReq
		}
		byReq[req.RequestID] = req
	}
	return nil
}

func (s *Server) addPendingApproval(req protocol.ApprovalRequestPayload) {
	if req.SessionID == "" || req.RequestID == "" {
		return
	}
	s.approvalsMu.Lock()
	defer s.approvalsMu.Unlock()
	if s.store != nil {
		ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		err := s.store.SavePendingApproval(ctx, req)
		cancel()
		if err != nil {
			s.logger.Warn("failed to persist pending approval", "session_id", req.SessionID, "request_id", req.RequestID, "err", err)
			return
		}
	}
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
	if s.store != nil {
		ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		if err := s.store.DeletePendingApproval(ctx, sessionID, requestID); err != nil {
			s.logger.Warn("failed to delete pending approval", "session_id", sessionID, "request_id", requestID, "err", err)
		}
		cancel()
	}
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
	defer s.approvalsMu.Unlock()
	if s.pendingApprovalsHydrated && len(s.pendingApprovals[sessionID]) == 0 {
		return
	}
	if s.store != nil {
		ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		if err := s.store.ClearPendingApprovals(ctx, sessionID); err != nil {
			s.logger.Warn("failed to clear pending approvals", "session_id", sessionID, "err", err)
		}
		cancel()
	}
	delete(s.pendingApprovals, sessionID)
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

type pendingQuestion struct {
	Request    protocol.QuestionRequestPayload
	Generation string
}

func (s *Server) addPendingQuestion(req protocol.QuestionRequestPayload, generation string) {
	if req.SessionID == "" || req.RequestID == "" {
		return
	}
	if generation == "" {
		generation = uuid.NewString()
	}
	s.questionsMu.Lock()
	defer s.questionsMu.Unlock()
	if s.pendingQuestions == nil {
		s.pendingQuestions = make(map[string]map[string]pendingQuestion)
	}
	byReq, ok := s.pendingQuestions[req.SessionID]
	if !ok {
		byReq = make(map[string]pendingQuestion)
		s.pendingQuestions[req.SessionID] = byReq
	}
	byReq[req.RequestID] = pendingQuestion{Request: req, Generation: generation}
}

func (s *Server) savePendingQuestion(ctx context.Context, req protocol.QuestionRequestPayload) (string, error) {
	if req.SessionID == "" || req.RequestID == "" {
		return "", errors.New("session_id and request_id are required")
	}
	// Keep durable and in-memory state ordered against answer claims and session
	// cleanup, which use this same lock.
	s.questionsMu.Lock()
	defer s.questionsMu.Unlock()
	generation, err := s.store.SavePendingSessionQuestion(ctx, req)
	if err != nil {
		return "", err
	}
	if s.pendingQuestions == nil {
		s.pendingQuestions = make(map[string]map[string]pendingQuestion)
	}
	byReq := s.pendingQuestions[req.SessionID]
	if byReq == nil {
		byReq = make(map[string]pendingQuestion)
		s.pendingQuestions[req.SessionID] = byReq
	}
	byReq[req.RequestID] = pendingQuestion{Request: req, Generation: generation}
	return generation, nil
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
	defer s.questionsMu.Unlock()
	if s.pendingQuestionsHydrated && len(s.pendingQuestions[sessionID]) == 0 {
		return
	}
	if err := s.store.DeletePendingSessionQuestions(context.Background(), sessionID); err != nil {
		s.logger.Warn("failed to clear durable pending questions", "session_id", sessionID, "err", err)
		return
	}
	delete(s.pendingQuestions, sessionID)
}

func (s *Server) listPendingQuestions(sessionID string) []protocol.QuestionRequestPayload {
	s.questionsMu.RLock()
	byReq := s.pendingQuestions[sessionID]
	if len(byReq) == 0 {
		s.questionsMu.RUnlock()
		return []protocol.QuestionRequestPayload{}
	}
	out := make([]protocol.QuestionRequestPayload, 0, len(byReq))
	for _, pending := range byReq {
		out = append(out, pending.Request)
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

func equalQuestionOptionIDs(a, b []string) bool {
	if len(a) != len(b) {
		return false
	}
	for i := range a {
		if a[i] != b[i] {
			return false
		}
	}
	return true
}

func questionAnswerArgsMatchRequest(stored, requested protocol.QuestionAnswerArgs) bool {
	return stored.SessionID == requested.SessionID &&
		stored.RequestID == requested.RequestID &&
		stored.Answer == requested.Answer &&
		stored.Dismissed == requested.Dismissed &&
		equalQuestionOptionIDs(stored.SelectedOptionIDs, requested.SelectedOptionIDs)
}

type questionAnswerCommandArgs struct {
	protocol.QuestionAnswerArgs
	QuestionGeneration string `json:"question_generation,omitempty"`
}

func (s *Server) getQuestionAnswerReplay(ctx context.Context, sess store.SessionRecord, userID, clientToken string, requested protocol.QuestionAnswerArgs) (store.CommandRecord, bool, error) {
	command, err := s.store.GetCommandBySessionActionClientToken(ctx, sess.ID, "session.answer", clientToken, userID)
	if err != nil {
		if errors.Is(err, store.ErrNotFound) {
			return store.CommandRecord{}, false, nil
		}
		return store.CommandRecord{}, false, err
	}
	var stored questionAnswerCommandArgs
	if json.Unmarshal(command.Args, &stored) != nil || !questionAnswerArgsMatchRequest(stored.QuestionAnswerArgs, requested) {
		return store.CommandRecord{}, false, nil
	}
	if stored.CommandID != "" {
		origin, originErr := s.store.GetCommandForNode(ctx, stored.CommandID, sess.NodeID)
		if originErr != nil || origin.SessionID != sess.ID || (origin.Action != "session.start" && origin.Action != "session.send") {
			return store.CommandRecord{}, false, nil
		}
	}
	return command, true, nil
}

func (s *Server) dispatchPendingQuestionAnswer(ctx context.Context, command store.CommandRecord) bool {
	if !s.nodeHub.IsOnline(command.NodeID) {
		return false
	}
	claimed, err := s.store.ClaimPendingSessionAnswerDispatch(ctx, command.ID)
	if err != nil {
		s.logger.Warn("failed to claim session answer dispatch", "command_id", command.ID, "err", err)
		return false
	}
	if !claimed {
		return false
	}
	command.Status = "dispatch_unknown"
	if _, err := s.tryDispatchCommandDetailed(ctx, command); err != nil {
		s.logger.Warn("session answer dispatch outcome is unknown", "command_id", command.ID, "err", err)
	}
	return true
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

	clientTokenProvided := req.ClientToken != ""
	clientToken := req.ClientToken
	if clientToken == "" {
		clientToken = uuid.NewString()
	}
	requestedArgs := protocol.QuestionAnswerArgs{
		SessionID:         sess.ID,
		RequestID:         req.RequestID,
		Answer:            req.Answer,
		SelectedOptionIDs: selectedIDs,
		Dismissed:         req.Dismissed,
	}

	// Serialize checking, command creation, and pending removal for a question.
	// This makes the in-memory pending request the single-use claim while the
	// store's unique client_token constraint remains the durable idempotency key.
	s.questionsMu.Lock()
	byRequest := s.pendingQuestions[sess.ID]
	pending, pendingExists := byRequest[req.RequestID]
	if !pendingExists {
		s.questionsMu.Unlock()
		if clientTokenProvided {
			if existing, matched, lookupErr := s.getQuestionAnswerReplay(r.Context(), sess, p.User.ID, clientToken, requestedArgs); lookupErr != nil {
				s.logger.Warn("failed to load question answer replay receipt", "session_id", sess.ID, "err", lookupErr)
				writeError(w, http.StatusInternalServerError, "internal_error", "failed to validate question answer")
				return
			} else if matched {
				if existing.Status == "pending" {
					if s.dispatchPendingQuestionAnswer(r.Context(), existing) {
						existing.Status = "dispatch_unknown"
					}
				}
				writeJSON(w, http.StatusOK, map[string]any{
					"ok": true, "command_id": existing.ID, "status": commandHTTPStatus(existing.Status),
				})
				return
			}
		}
		writeError(w, http.StatusConflict, "question_not_pending", "question is no longer pending")
		return
	}
	if pending.Request.Delivery == "native_permission" {
		if pending.Request.CommandID == "" {
			s.questionsMu.Unlock()
			writeError(w, http.StatusConflict, "question_not_pending", "question is no longer pending")
			return
		}
		origin, originErr := s.store.GetCommandForNode(r.Context(), pending.Request.CommandID, sess.NodeID)
		if originErr != nil || origin.SessionID != sess.ID || (origin.Action != "session.start" && origin.Action != "session.send") {
			s.questionsMu.Unlock()
			writeError(w, http.StatusConflict, "question_not_pending", "question is no longer pending")
			return
		}
		requestedArgs.CommandID = pending.Request.CommandID
	}
	requestedEnvelope := questionAnswerCommandArgs{QuestionAnswerArgs: requestedArgs, QuestionGeneration: pending.Generation}
	argsBytes, err := json.Marshal(requestedEnvelope)
	if err != nil {
		s.questionsMu.Unlock()
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to encode question answer args")
		return
	}
	cmdRec, created, err := s.store.CreateSessionAnswerCommand(r.Context(), store.CommandRecord{
		ClientToken: clientToken,
		NodeID:      sess.NodeID,
		SessionID:   sess.ID,
		Action:      "session.answer",
		Args:        argsBytes,
		Status:      "pending",
		CreatedBy:   p.User.ID,
	}, req.RequestID, pending.Generation)
	if err != nil {
		s.questionsMu.Unlock()
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to create question answer command")
		return
	}
	if !created {
		var stored questionAnswerCommandArgs
		if cmdRec.SessionID != sess.ID || cmdRec.Action != "session.answer" || cmdRec.CreatedBy != p.User.ID ||
			json.Unmarshal(cmdRec.Args, &stored) != nil || stored.CommandID != requestedArgs.CommandID ||
			!questionAnswerArgsMatchRequest(stored.QuestionAnswerArgs, requestedArgs) ||
			stored.QuestionGeneration == "" || stored.QuestionGeneration != requestedEnvelope.QuestionGeneration {
			s.questionsMu.Unlock()
			writeError(w, http.StatusConflict, "idempotency_conflict", "client_token is already bound to another request")
			return
		}
	}
	delete(byRequest, req.RequestID)
	if len(byRequest) == 0 {
		delete(s.pendingQuestions, sess.ID)
	}
	s.questionsMu.Unlock()
	if !created {
		if err := s.store.DeletePendingSessionQuestion(r.Context(), sess.ID, req.RequestID, pending.Generation); err != nil {
			s.logger.Warn("failed to clear durable replayed question", "session_id", sess.ID, "request_id", req.RequestID, "err", err)
		}
	}
	if !created {
		// A durable receipt can outlive the request that originally created it.
		// Retry only a never-attempted answer; the store claim makes concurrent
		// replays at-most-once and leaves ambiguous sends unreplayed.
		s.dispatchPendingQuestionAnswer(r.Context(), cmdRec)
		writeJSON(w, http.StatusOK, map[string]any{
			"ok": true, "command_id": cmdRec.ID, "status": commandHTTPStatus(cmdRec.Status),
		})
		return
	}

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

	s.dispatchPendingQuestionAnswer(r.Context(), cmdRec)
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

	var credEnc []byte
	aad := fmt.Sprintf("provider_account:%s:%d", req.Provider, req.Slot)
	if len(req.Credentials) == 0 {
		var existing *store.ProviderAccountRecord
		if req.ID != "" {
			if rec, getErr := s.store.GetProviderAccount(r.Context(), req.ID); getErr == nil {
				existing = &rec
			} else if !errors.Is(getErr, store.ErrNotFound) {
				writeError(w, http.StatusInternalServerError, "internal_error", "failed to load existing provider account")
				return
			}
		} else if list, listErr := s.store.ListProviderAccounts(r.Context(), req.Provider); listErr == nil {
			for i := range list {
				if list[i].Slot == req.Slot {
					existing = &list[i]
					break
				}
			}
		}
		if existing != nil && len(existing.CredentialsEnc) > 0 {
			if existing.Provider == req.Provider && existing.Slot == req.Slot {
				credEnc = existing.CredentialsEnc
			} else {
				oldAAD := fmt.Sprintf("provider_account:%s:%d", existing.Provider, existing.Slot)
				plain, decErr := s.keyRing.Decrypt(existing.CredentialsEnc, oldAAD)
				if decErr != nil {
					writeError(w, http.StatusInternalServerError, "internal_error", "failed to re-encrypt existing credentials")
					return
				}
				reEnc, encErr := s.keyRing.Encrypt(plain, aad)
				if encErr != nil {
					writeError(w, http.StatusInternalServerError, "internal_error", "failed to encrypt credentials")
					return
				}
				credEnc = reEnc
			}
		}
	}
	if credEnc == nil {
		credsMap := req.Credentials
		if credsMap == nil {
			credsMap = map[string]any{}
		}
		credPlain, err := json.Marshal(credsMap)
		if err != nil {
			writeError(w, http.StatusBadRequest, "invalid_request", "invalid credentials payload")
			return
		}
		var errEnc error
		credEnc, errEnc = s.keyRing.Encrypt(credPlain, aad)
		if errEnc != nil {
			writeError(w, http.StatusInternalServerError, "internal_error", "failed to encrypt credentials")
			return
		}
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
