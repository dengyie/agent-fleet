package api

import (
	"errors"
	"io"
	"net/http"
	"strconv"
	"strings"

	"github.com/dengyie/agent-fleet/internal/hub/auth"
	"github.com/dengyie/agent-fleet/internal/hub/mcp"
	"github.com/dengyie/agent-fleet/internal/hub/store"
)

func (s *Server) handleGetUsageSummary(w http.ResponseWriter, r *http.Request) {
	days := 30
	if raw := strings.TrimSpace(r.URL.Query().Get("days")); raw != "" {
		n, err := strconv.Atoi(raw)
		if err != nil || n <= 0 {
			writeError(w, http.StatusBadRequest, "invalid_request", "days must be a positive integer")
			return
		}
		if n > 3650 {
			n = 3650
		}
		days = n
	}

	summary, err := s.store.GetUsageSummary(r.Context(), days)
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to query usage summary")
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"summary": summary,
	})
}

func (s *Server) handleListMCPConnectors(w http.ResponseWriter, r *http.Request) {
	if s.mcp == nil {
		writeError(w, http.StatusServiceUnavailable, "mcp_unavailable", "mcp service is not configured")
		return
	}
	connectors, err := s.mcp.ListConnectors(r.Context(), true)
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to list mcp connectors")
		return
	}
	if connectors == nil {
		connectors = []mcp.ConnectorConfig{}
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"connectors": connectors,
	})
}

func (s *Server) handleUpsertMCPConnector(w http.ResponseWriter, r *http.Request) {
	if s.mcp == nil {
		writeError(w, http.StatusServiceUnavailable, "mcp_unavailable", "mcp service is not configured")
		return
	}
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	var req mcp.ConnectorConfig
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}

	saved, err := s.mcp.UpsertConnector(r.Context(), req)
	if err != nil {
		writeError(w, http.StatusBadRequest, "invalid_request", err.Error())
		return
	}

	masked := mcp.MaskConnector(saved)
	s.recordAudit(r.Context(), r, &p.User, "mcp.connector.upsert", "mcp_connector", masked.ID, map[string]any{
		"name":    masked.Name,
		"url":     masked.URL,
		"enabled": masked.Enabled,
	})
	writeJSON(w, http.StatusOK, map[string]any{
		"connector": masked,
	})
}

func (s *Server) handleDeleteMCPConnector(w http.ResponseWriter, r *http.Request) {
	if s.mcp == nil {
		writeError(w, http.StatusServiceUnavailable, "mcp_unavailable", "mcp service is not configured")
		return
	}
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	id := strings.TrimSpace(r.PathValue("id"))
	if id == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "connector id is required")
		return
	}

	if err := s.mcp.DeleteConnector(r.Context(), id); err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "mcp connector not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to delete mcp connector")
		return
	}

	s.recordAudit(r.Context(), r, &p.User, "mcp.connector.delete", "mcp_connector", id, nil)
	writeJSON(w, http.StatusOK, map[string]any{"ok": true})
}

func (s *Server) handleProbeMCPConnector(w http.ResponseWriter, r *http.Request) {
	if s.mcp == nil {
		writeError(w, http.StatusServiceUnavailable, "mcp_unavailable", "mcp service is not configured")
		return
	}
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	id := strings.TrimSpace(r.PathValue("id"))
	if id == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "connector id is required")
		return
	}

	cfg, probeErr := s.mcp.ProbeConnector(r.Context(), id)
	if errors.Is(probeErr, store.ErrNotFound) {
		writeError(w, http.StatusNotFound, "not_found", "mcp connector not found")
		return
	}
	if cfg.ID == "" && probeErr != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to probe mcp connector: "+probeErr.Error())
		return
	}

	masked := mcp.MaskConnector(cfg)
	s.recordAudit(r.Context(), r, &p.User, "mcp.connector.probe", "mcp_connector", id, map[string]any{
		"last_status":      masked.LastStatus,
		"last_tools_count": masked.LastToolsCount,
	})
	resp := map[string]any{
		"connector": masked,
	}
	if probeErr != nil {
		resp["probe_error"] = probeErr.Error()
	}
	writeJSON(w, http.StatusOK, resp)
}

func (s *Server) handleMCPJSONRPC(w http.ResponseWriter, r *http.Request) {
	if s.mcp == nil {
		writeError(w, http.StatusServiceUnavailable, "mcp_unavailable", "mcp service is not configured")
		return
	}
	if r.Body == nil {
		writeError(w, http.StatusBadRequest, "invalid_request", "request body is required")
		return
	}
	body, err := io.ReadAll(io.LimitReader(r.Body, maxJSONBodyBytes))
	if err != nil {
		writeError(w, http.StatusBadRequest, "invalid_request", "failed to read request body")
		return
	}

	status, payload := s.mcp.HandleJSONRPC(r.Context(), body)
	if status == http.StatusNoContent || payload == nil {
		w.WriteHeader(http.StatusNoContent)
		return
	}
	writeJSON(w, status, payload)
}

func (s *Server) handleListAPIKeys(w http.ResponseWriter, r *http.Request) {
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	userID := p.User.ID
	if p.User.Role == "admin" {
		userID = ""
	}
	keys, err := s.store.ListAPIKeys(r.Context(), userID)
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to list api keys")
		return
	}
	if keys == nil {
		keys = []store.APIKeyRecord{}
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"api_keys": keys,
	})
}

func (s *Server) handleCreateAPIKey(w http.ResponseWriter, r *http.Request) {
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	var req struct {
		Name   string   `json:"name"`
		Scopes []string `json:"scopes"`
	}
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}
	name := strings.TrimSpace(req.Name)
	if name == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "name is required")
		return
	}
	var scopes []string
	seen := make(map[string]struct{})
	for _, sc := range req.Scopes {
		trimmed := strings.ToLower(strings.TrimSpace(sc))
		if trimmed == "" {
			continue
		}
		if _, dup := seen[trimmed]; !dup {
			seen[trimmed] = struct{}{}
			scopes = append(scopes, trimmed)
		}
	}
	if len(scopes) == 0 {
		scopes = []string{"mcp"}
	}

	rec, rawToken, err := s.store.CreateAPIKey(r.Context(), p.User.ID, name, scopes)
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to create api key")
		return
	}

	s.recordAudit(r.Context(), r, &p.User, "api_key.create", "api_key", rec.ID, map[string]any{
		"name":   rec.Name,
		"prefix": rec.Prefix,
		"scopes": rec.Scopes,
	})
	writeJSON(w, http.StatusOK, map[string]any{
		"api_key": rec,
		"key":     rawToken,
	})
}

func (s *Server) handleDeleteAPIKey(w http.ResponseWriter, r *http.Request) {
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	id := strings.TrimSpace(r.PathValue("id"))
	if id == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "api key id is required")
		return
	}
	if err := s.store.RevokeAPIKey(r.Context(), id, p.User.ID, p.User.Role == "admin"); err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "api key not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to revoke api key")
		return
	}

	s.recordAudit(r.Context(), r, &p.User, "api_key.revoke", "api_key", id, nil)
	writeJSON(w, http.StatusOK, map[string]any{"ok": true})
}
