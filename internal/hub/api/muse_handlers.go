package api

import (
	"encoding/json"
	"errors"
	"net/http"
	"strconv"
	"strings"

	"github.com/dengyie/agent-fleet/internal/hub/auth"
	"github.com/dengyie/agent-fleet/internal/hub/muse"
	"github.com/dengyie/agent-fleet/internal/hub/store"
)

func (s *Server) handleListMuseAccounts(w http.ResponseWriter, r *http.Request) {
	if s.muse == nil {
		writeError(w, http.StatusServiceUnavailable, "muse_unavailable", "muse service is not configured")
		return
	}
	accounts, err := s.muse.ListAccounts(r.Context())
	if err != nil {
		writeMuseError(w, err, "failed to list muse accounts")
		return
	}
	if accounts == nil {
		accounts = []muse.AccountDTO{}
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"accounts": accounts,
	})
}

func (s *Server) handleUpsertMuseAccount(w http.ResponseWriter, r *http.Request) {
	if s.muse == nil {
		writeError(w, http.StatusServiceUnavailable, "muse_unavailable", "muse service is not configured")
		return
	}
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	var req struct {
		Name        string `json:"name"`
		Provider    string `json:"provider"`
		Cookie      string `json:"cookie"`
		AutoApprove bool   `json:"auto_approve"`
		BaseURL     string `json:"base_url"`
	}
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}

	account, err := s.muse.AddOrUpdateAccount(
		r.Context(),
		req.Name,
		req.Provider,
		req.Cookie,
		muse.AccountConfig{
			AutoApprove: req.AutoApprove,
			BaseURL:     req.BaseURL,
		},
	)
	if err != nil {
		writeMuseError(w, err, "failed to save muse account")
		return
	}

	s.recordAudit(r.Context(), r, &p.User, "muse.account.upsert", "muse_account", account.ID, map[string]any{
		"name":         account.Name,
		"provider":     account.Provider,
		"auto_approve": account.AutoApprove,
	})
	writeJSON(w, http.StatusOK, map[string]any{
		"account": account,
	})
}

func (s *Server) handleUpdateMuseAccount(w http.ResponseWriter, r *http.Request) {
	if s.muse == nil {
		writeError(w, http.StatusServiceUnavailable, "muse_unavailable", "muse service is not configured")
		return
	}
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	id := strings.TrimSpace(r.PathValue("id"))
	if id == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "account id is required")
		return
	}

	var req struct {
		AutoApprove *bool   `json:"auto_approve"`
		BaseURL     *string `json:"base_url"`
		Status      *string `json:"status"`
	}
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}

	existing, err := s.store.GetMuseAccount(r.Context(), id)
	if err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "muse account not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to load muse account")
		return
	}

	cfg := muse.AccountConfig{BaseURL: muse.DefaultBaseURL}
	if len(existing.ConfigJSON) > 0 {
		_ = json.Unmarshal(existing.ConfigJSON, &cfg)
	}
	if req.AutoApprove != nil {
		cfg.AutoApprove = *req.AutoApprove
	}
	if req.BaseURL != nil {
		cfg.BaseURL = strings.TrimSpace(*req.BaseURL)
	}

	status := ""
	if req.Status != nil {
		status = strings.ToLower(strings.TrimSpace(*req.Status))
		if status != "" && status != "active" && status != "disabled" {
			writeError(w, http.StatusBadRequest, "invalid_status", "status must be 'active' or 'disabled'")
			return
		}
	}

	if err := s.muse.UpdateAccountConfig(r.Context(), id, cfg, status); err != nil {
		writeMuseError(w, err, "failed to update muse account")
		return
	}

	s.recordAudit(r.Context(), r, &p.User, "muse.account.update", "muse_account", id, map[string]any{
		"auto_approve": cfg.AutoApprove,
		"status":       status,
	})
	writeJSON(w, http.StatusOK, map[string]any{"ok": true})
}

func (s *Server) handleDeleteMuseAccount(w http.ResponseWriter, r *http.Request) {
	if s.muse == nil {
		writeError(w, http.StatusServiceUnavailable, "muse_unavailable", "muse service is not configured")
		return
	}
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	id := strings.TrimSpace(r.PathValue("id"))
	if id == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "account id is required")
		return
	}

	if err := s.muse.DeleteAccount(r.Context(), id); err != nil {
		writeMuseError(w, err, "failed to delete muse account")
		return
	}

	s.recordAudit(r.Context(), r, &p.User, "muse.account.delete", "muse_account", id, nil)
	writeJSON(w, http.StatusOK, map[string]any{"ok": true})
}

func (s *Server) handleListMuseSessions(w http.ResponseWriter, r *http.Request) {
	if s.muse == nil {
		writeError(w, http.StatusServiceUnavailable, "muse_unavailable", "muse service is not configured")
		return
	}
	id := strings.TrimSpace(r.PathValue("id"))
	sessions, err := s.muse.ListSessions(r.Context(), id)
	if err != nil {
		writeMuseError(w, err, "failed to list muse sessions")
		return
	}
	if sessions == nil {
		sessions = []muse.MuseSession{}
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"sessions": sessions,
	})
}

func (s *Server) handleGetMuseSessionMessages(w http.ResponseWriter, r *http.Request) {
	if s.muse == nil {
		writeError(w, http.StatusServiceUnavailable, "muse_unavailable", "muse service is not configured")
		return
	}
	id := strings.TrimSpace(r.PathValue("id"))
	sid := strings.TrimSpace(r.PathValue("sid"))

	q := r.URL.Query()
	var beforeSeq int64
	if rawBefore := strings.TrimSpace(q.Get("before_seq")); rawBefore != "" {
		if parsed, err := strconv.ParseInt(rawBefore, 10, 64); err == nil && parsed > 0 {
			beforeSeq = parsed
		}
	}
	var limit int
	if rawLimit := strings.TrimSpace(q.Get("limit")); rawLimit != "" {
		if parsed, err := strconv.Atoi(rawLimit); err == nil && parsed > 0 {
			limit = parsed
		}
	}

	page, err := s.muse.GetSessionHistory(r.Context(), id, sid, beforeSeq, limit)
	if err != nil {
		writeMuseError(w, err, "failed to load muse session history")
		return
	}
	if page.Messages == nil {
		page.Messages = []muse.MuseHistoryMessage{}
	}
	writeJSON(w, http.StatusOK, page)
}

func (s *Server) handleSendMuseMessage(w http.ResponseWriter, r *http.Request) {
	if s.muse == nil {
		writeError(w, http.StatusServiceUnavailable, "muse_unavailable", "muse service is not configured")
		return
	}
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	id := strings.TrimSpace(r.PathValue("id"))
	sid := strings.TrimSpace(r.PathValue("sid"))

	var req struct {
		Text        string `json:"text"`
		Message     string `json:"message"`
		ClientToken string `json:"client_token"`
	}
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}
	text := req.Text
	if strings.TrimSpace(text) == "" {
		text = req.Message
	}

	res, err := s.muse.SendMessage(r.Context(), id, sid, text, req.ClientToken)
	if err != nil {
		writeMuseError(w, err, "failed to send muse message")
		return
	}

	s.recordAudit(r.Context(), r, &p.User, "muse.session.send", "muse_session", sid, map[string]any{
		"account_id": id,
	})
	writeJSON(w, http.StatusOK, map[string]any{
		"result": res,
	})
}

func (s *Server) handleStopMuseSession(w http.ResponseWriter, r *http.Request) {
	if s.muse == nil {
		writeError(w, http.StatusServiceUnavailable, "muse_unavailable", "muse service is not configured")
		return
	}
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	id := strings.TrimSpace(r.PathValue("id"))
	sid := strings.TrimSpace(r.PathValue("sid"))

	if err := s.muse.StopSession(r.Context(), id, sid); err != nil {
		writeMuseError(w, err, "failed to stop muse session")
		return
	}

	s.recordAudit(r.Context(), r, &p.User, "muse.session.stop", "muse_session", sid, map[string]any{
		"account_id": id,
	})
	writeJSON(w, http.StatusOK, map[string]any{"ok": true})
}

func (s *Server) handleListMuseApprovals(w http.ResponseWriter, r *http.Request) {
	if s.muse == nil {
		writeError(w, http.StatusServiceUnavailable, "muse_unavailable", "muse service is not configured")
		return
	}
	id := strings.TrimSpace(r.PathValue("id"))
	approvals, err := s.muse.ListApprovals(r.Context(), id)
	if err != nil {
		writeMuseError(w, err, "failed to list muse approvals")
		return
	}
	if approvals == nil {
		approvals = []muse.MuseApproval{}
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"approvals": approvals,
	})
}

func (s *Server) handleDecideMuseApproval(w http.ResponseWriter, r *http.Request) {
	if s.muse == nil {
		writeError(w, http.StatusServiceUnavailable, "muse_unavailable", "muse service is not configured")
		return
	}
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	id := strings.TrimSpace(r.PathValue("id"))
	aid := strings.TrimSpace(r.PathValue("aid"))

	var req struct {
		Approved bool `json:"approved"`
	}
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}

	if err := s.muse.DecideApproval(r.Context(), id, aid, req.Approved); err != nil {
		writeMuseError(w, err, "failed to decide muse approval")
		return
	}

	s.recordAudit(r.Context(), r, &p.User, "muse.approval.decide", "muse_approval", aid, map[string]any{
		"account_id": id,
		"approved":   req.Approved,
	})
	writeJSON(w, http.StatusOK, map[string]any{"ok": true})
}

func (s *Server) handleGetMuseScreenshot(w http.ResponseWriter, r *http.Request) {
	if s.muse == nil {
		writeError(w, http.StatusServiceUnavailable, "muse_unavailable", "muse service is not configured")
		return
	}
	id := strings.TrimSpace(r.PathValue("id"))
	data, contentType, err := s.muse.FetchScreenshot(r.Context(), id)
	if err != nil {
		writeMuseError(w, err, "failed to fetch muse screenshot")
		return
	}
	if strings.TrimSpace(contentType) == "" {
		contentType = http.DetectContentType(data)
	}
	w.Header().Set("Content-Type", contentType)
	w.Header().Set("Cache-Control", "no-store")
	w.WriteHeader(http.StatusOK)
	_, _ = w.Write(data)
}

func writeMuseError(w http.ResponseWriter, err error, fallbackMsg string) {
	switch {
	case errors.Is(err, store.ErrNotFound):
		writeError(w, http.StatusNotFound, "not_found", "muse account not found")
	case errors.Is(err, store.ErrConflict):
		writeError(w, http.StatusConflict, "conflict", err.Error())
	case errors.Is(err, muse.ErrIdempotencyConflict):
		writeError(w, http.StatusConflict, "idempotency_conflict", err.Error())
	case errors.Is(err, muse.ErrAccountDisabled):
		writeError(w, http.StatusConflict, "account_disabled", err.Error())
	case errors.Is(err, muse.ErrInvalidInput),
		errors.Is(err, muse.ErrInvalidConfig),
		errors.Is(err, muse.ErrInvalidCookie):
		writeError(w, http.StatusBadRequest, "invalid_request", err.Error())
	case errors.Is(err, muse.ErrResponseTooLarge):
		writeError(w, http.StatusBadGateway, "response_too_large", err.Error())
	default:
		var me *muse.MuseError
		if errors.As(err, &me) {
			status := me.Status
			if status < 400 || status > 599 {
				status = http.StatusBadGateway
			}
			code := me.Code
			if code == "" {
				code = "muse_error"
			}
			writeError(w, status, code, me.Error())
			return
		}
		writeError(w, http.StatusBadGateway, "muse_error", fallbackMsg+": "+err.Error())
	}
}
