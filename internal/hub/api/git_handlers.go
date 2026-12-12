package api

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"strings"
	"time"

	"github.com/dengyie/agent-fleet/internal/hub/auth"
	"github.com/dengyie/agent-fleet/internal/hub/realtime"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

func (s *Server) loadSessionForGitRPC(w http.ResponseWriter, r *http.Request) (store.SessionRecord, bool) {
	id := strings.TrimSpace(r.PathValue("id"))
	if id == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "session id is required")
		return store.SessionRecord{}, false
	}
	sess, err := s.store.GetSession(r.Context(), id)
	if err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "session not found")
			return store.SessionRecord{}, false
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to load session")
		return store.SessionRecord{}, false
	}
	if strings.TrimSpace(sess.NodeID) == "" {
		writeError(w, http.StatusBadRequest, "missing_node", "session has no target node")
		return store.SessionRecord{}, false
	}
	if strings.TrimSpace(sess.WorkDir) == "" {
		writeError(w, http.StatusBadRequest, "missing_work_dir", "session has no workspace directory")
		return store.SessionRecord{}, false
	}
	return sess, true
}

func callSessionGitRPC[Resp any](
	s *Server,
	w http.ResponseWriter,
	r *http.Request,
	sess store.SessionRecord,
	method string,
	params any,
	timeout time.Duration,
) (Resp, bool) {
	var zero Resp
	if !s.nodeHub.IsOnline(sess.NodeID) {
		writeError(w, http.StatusConflict, "node_offline", "target node is offline")
		return zero, false
	}
	resp, err := s.nodeHub.CallNode(r.Context(), sess.NodeID, method, params, timeout)
	if err != nil {
		switch {
		case errors.Is(err, realtime.ErrNodeOffline), errors.Is(err, realtime.ErrNodeClosed):
			writeError(w, http.StatusConflict, "node_offline", "target node is offline")
		case errors.Is(err, realtime.ErrRPCTimeout), errors.Is(err, context.DeadlineExceeded):
			writeError(w, http.StatusGatewayTimeout, "rpc_timeout", "node rpc timed out")
		default:
			msg := sanitizePublicText(err.Error(), sess.WorkDir)
			if msg == "" {
				msg = "git rpc failed"
			}
			writeError(w, http.StatusBadGateway, "rpc_error", msg)
		}
		return zero, false
	}
	if !resp.OK {
		msg := sanitizePublicText(strings.TrimSpace(resp.Error), sess.WorkDir)
		if msg == "" {
			msg = "git operation failed"
		}
		writeError(w, http.StatusBadRequest, "git_error", msg)
		return zero, false
	}
	var out Resp
	if len(resp.Result) > 0 {
		if err := json.Unmarshal(resp.Result, &out); err != nil {
			writeError(w, http.StatusBadGateway, "rpc_error", "invalid git response from node")
			return zero, false
		}
	}
	return out, true
}

func (s *Server) handleSessionGitStatus(w http.ResponseWriter, r *http.Request) {
	sess, ok := s.loadSessionForGitRPC(w, r)
	if !ok {
		return
	}

	res, ok := callSessionGitRPC[protocol.GitStatusResponse](s, w, r, sess, "git.status", protocol.GitStatusRequest{
		SessionID: sess.ID,
		WorkDir:   sess.WorkDir,
	}, 10*time.Second)
	if !ok {
		return
	}

	for i := range res.RecentCommits {
		res.RecentCommits[i].Subject = sanitizePublicText(res.RecentCommits[i].Subject, sess.WorkDir)
		res.RecentCommits[i].Author = sanitizePublicText(res.RecentCommits[i].Author, sess.WorkDir)
	}
	writeJSON(w, http.StatusOK, res)
}

func (s *Server) handleSessionGitCheckout(w http.ResponseWriter, r *http.Request) {
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}
	sess, ok := s.loadSessionForGitRPC(w, r)
	if !ok {
		return
	}

	var req struct {
		Branch string `json:"branch"`
		Create bool   `json:"create"`
	}
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}
	req.Branch = strings.TrimSpace(req.Branch)
	if req.Branch == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "branch is required")
		return
	}

	res, ok := callSessionGitRPC[protocol.GitCheckoutResponse](s, w, r, sess, "git.checkout", protocol.GitCheckoutRequest{
		SessionID: sess.ID,
		WorkDir:   sess.WorkDir,
		Branch:    req.Branch,
		Create:    req.Create,
	}, 15*time.Second)
	if !ok {
		return
	}

	s.recordAudit(r.Context(), r, &p.User, "git.checkout", "session", sess.ID, map[string]any{
		"branch":   res.Branch,
		"create":   req.Create,
		"head_sha": res.HeadSHA,
	})
	writeJSON(w, http.StatusOK, res)
}

func (s *Server) handleSessionGitCommit(w http.ResponseWriter, r *http.Request) {
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}
	sess, ok := s.loadSessionForGitRPC(w, r)
	if !ok {
		return
	}

	var req struct {
		Message string   `json:"message"`
		Files   []string `json:"files"`
	}
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}
	if strings.TrimSpace(req.Message) == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "message is required")
		return
	}

	res, ok := callSessionGitRPC[protocol.GitCommitResponse](s, w, r, sess, "git.commit", protocol.GitCommitRequest{
		SessionID: sess.ID,
		WorkDir:   sess.WorkDir,
		Message:   req.Message,
		Files:     req.Files,
	}, 15*time.Second)
	if !ok {
		return
	}

	res.Message = sanitizePublicText(res.Message, sess.WorkDir)
	s.recordAudit(r.Context(), r, &p.User, "git.commit", "session", sess.ID, map[string]any{
		"commit_sha": res.CommitSHA,
		"short_sha":  res.ShortSHA,
		"branch":     res.Branch,
		"file_count": len(req.Files),
	})
	writeJSON(w, http.StatusOK, res)
}

func (s *Server) handleSessionGitPush(w http.ResponseWriter, r *http.Request) {
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}
	sess, ok := s.loadSessionForGitRPC(w, r)
	if !ok {
		return
	}

	var req struct {
		Remote         string `json:"remote"`
		Branch         string `json:"branch"`
		ExpectedBranch string `json:"expected_branch"`
		ConfirmPush    bool   `json:"confirm_push"`
	}
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}
	if !req.ConfirmPush {
		writeError(w, http.StatusBadRequest, "invalid_request", "confirm_push must be true")
		return
	}
	req.ExpectedBranch = strings.TrimSpace(req.ExpectedBranch)
	if req.ExpectedBranch == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "expected_branch is required")
		return
	}

	res, ok := callSessionGitRPC[protocol.GitPushResponse](s, w, r, sess, "git.push", protocol.GitPushRequest{
		SessionID:      sess.ID,
		WorkDir:        sess.WorkDir,
		Remote:         strings.TrimSpace(req.Remote),
		Branch:         strings.TrimSpace(req.Branch),
		ExpectedBranch: req.ExpectedBranch,
		ConfirmPush:    true,
	}, 30*time.Second)
	if !ok {
		return
	}

	res.Output = sanitizePublicText(res.Output, sess.WorkDir)
	s.recordAudit(r.Context(), r, &p.User, "git.push", "session", sess.ID, map[string]any{
		"remote":          res.Remote,
		"branch":          res.Branch,
		"expected_branch": req.ExpectedBranch,
	})
	writeJSON(w, http.StatusOK, res)
}

func (s *Server) handleRevertSessionTurn(w http.ResponseWriter, r *http.Request) {
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}
	sess, ok := s.loadSessionForGitRPC(w, r)
	if !ok {
		return
	}

	turnID := strings.TrimSpace(r.PathValue("turnId"))
	if turnID == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "turn id is required")
		return
	}
	turn, err := s.store.GetTurnResult(r.Context(), turnID)
	if err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "turn not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to load turn result")
		return
	}
	if turn.SessionID != sess.ID {
		writeError(w, http.StatusBadRequest, "invalid_request", "turn does not belong to session")
		return
	}
	if strings.TrimSpace(turn.CheckpointRef) == "" {
		writeError(w, http.StatusBadRequest, "no_checkpoint", "turn does not have a revertible checkpoint")
		return
	}

	var req struct {
		ConfirmRevert bool `json:"confirm_revert"`
	}
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}
	if !req.ConfirmRevert {
		writeError(w, http.StatusBadRequest, "invalid_request", "confirm_revert must be true")
		return
	}

	res, ok := callSessionGitRPC[protocol.GitRevertResponse](s, w, r, sess, "git.revert_checkpoint", protocol.GitRevertRequest{
		SessionID:     sess.ID,
		WorkDir:       sess.WorkDir,
		TargetRef:     turn.CheckpointRef,
		ConfirmRevert: true,
	}, 15*time.Second)
	if !ok {
		return
	}

	s.recordAudit(r.Context(), r, &p.User, "git.revert_checkpoint", "session", sess.ID, map[string]any{
		"turn_id":           turn.ID,
		"target_ref":        res.RevertedToRef,
		"safety_backup_ref": res.SafetyBackupRef,
		"restored_count":    res.RestoredCount,
	})
	writeJSON(w, http.StatusOK, res)
}

func (s *Server) handleSessionGitRevertRef(w http.ResponseWriter, r *http.Request) {
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}
	sess, ok := s.loadSessionForGitRPC(w, r)
	if !ok {
		return
	}

	var req struct {
		TargetRef     string `json:"target_ref"`
		ConfirmRevert bool   `json:"confirm_revert"`
	}
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}
	req.TargetRef = strings.TrimSpace(req.TargetRef)
	if req.TargetRef == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "target_ref is required")
		return
	}
	if !req.ConfirmRevert {
		writeError(w, http.StatusBadRequest, "invalid_request", "confirm_revert must be true")
		return
	}

	res, ok := callSessionGitRPC[protocol.GitRevertResponse](s, w, r, sess, "git.revert_checkpoint", protocol.GitRevertRequest{
		SessionID:     sess.ID,
		WorkDir:       sess.WorkDir,
		TargetRef:     req.TargetRef,
		ConfirmRevert: true,
	}, 15*time.Second)
	if !ok {
		return
	}

	s.recordAudit(r.Context(), r, &p.User, "git.revert_checkpoint", "session", sess.ID, map[string]any{
		"target_ref":        res.RevertedToRef,
		"safety_backup_ref": res.SafetyBackupRef,
		"restored_count":    res.RestoredCount,
	})
	writeJSON(w, http.StatusOK, res)
}
