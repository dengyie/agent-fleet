package api

import (
	"errors"
	"io"
	"net/http"
	"net/url"
	"strconv"
	"strings"
	"time"

	"github.com/dengyie/agent-fleet/internal/hub/auth"
	"github.com/dengyie/agent-fleet/internal/hub/mcp"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

type nodeAGYSlotQuotaDTO struct {
	Slot            int                    `json:"slot"`
	RotationGroup   string                 `json:"rotation_group,omitempty"`
	LoggedIn        bool                   `json:"logged_in"`
	AccountHint     string                 `json:"account_hint,omitempty"`
	AuthMethod      string                 `json:"auth_method,omitempty"`
	HasAPIKey       bool                   `json:"has_api_key,omitempty"`
	GCPProject      string                 `json:"gcp_project,omitempty"`
	GCPLocation     string                 `json:"gcp_location,omitempty"`
	ProxyConfigured bool                   `json:"proxy_configured,omitempty"`
	ProxyRedacted   string                 `json:"proxy_redacted,omitempty"`
	Quota           *protocol.AGYSlotQuota `json:"quota,omitempty"`
	LastCheckedAt   time.Time              `json:"last_checked_at"`
}

type nodeEngineQuotaDTO struct {
	NodeID       string                                          `json:"node_id"`
	NodeName     string                                          `json:"node_name"`
	Status       string                                          `json:"status"`
	EngineQuotas map[protocol.Engine]protocol.EngineQuotaSummary `json:"engine_quotas,omitempty"`
	AGYSlots     []nodeAGYSlotQuotaDTO                           `json:"agy_slots,omitempty"`
}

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
	nodes, err := s.store.ListNodes(r.Context())
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to query node engine quotas")
		return
	}
	nodeQuotas := make([]nodeEngineQuotaDTO, 0, len(nodes))
	for _, n := range nodes {
		nodeQuotas = append(nodeQuotas, buildNodeEngineQuotaDTO(n, s.nodeHub.IsOnline(n.ID)))
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"summary":            summary,
		"node_engine_quotas": nodeQuotas,
	})
}

func buildNodeEngineQuotaDTO(n store.NodeRecord, online bool) nodeEngineQuotaDTO {
	status := n.Status
	if online {
		status = "online"
	} else if status == "" {
		status = "offline"
	}

	var quotas map[protocol.Engine]protocol.EngineQuotaSummary
	if len(n.Telemetry.EngineQuotas) > 0 {
		quotas = make(map[protocol.Engine]protocol.EngineQuotaSummary, len(n.Telemetry.EngineQuotas))
		for eng, q := range n.Telemetry.EngineQuotas {
			q.AccountHint = sanitizePublicText(q.AccountHint, "")
			q.Message = sanitizePublicText(q.Message, "")
			quotas[eng] = q
		}
	}

	var slots []nodeAGYSlotQuotaDTO
	if len(n.Telemetry.AGYSlots) > 0 {
		slots = make([]nodeAGYSlotQuotaDTO, 0, len(n.Telemetry.AGYSlots))
		for _, sl := range n.Telemetry.AGYSlots {
			var quotaCopy *protocol.AGYSlotQuota
			if sl.Quota != nil {
				qc := *sl.Quota
				qc.Message = sanitizePublicText(qc.Message, "")
				quotaCopy = &qc
			}
			slots = append(slots, nodeAGYSlotQuotaDTO{
				Slot:            sl.Slot,
				RotationGroup:   sl.RotationGroup,
				LoggedIn:        sl.LoggedIn,
				AccountHint:     sanitizePublicText(sl.AccountHint, ""),
				AuthMethod:      sl.AuthMethod,
				HasAPIKey:       sl.HasAPIKey,
				GCPProject:      sl.GCPProject,
				GCPLocation:     sl.GCPLocation,
				ProxyConfigured: sl.ProxyConfigured,
				ProxyRedacted:   sanitizeProxyDisplay(sl.ProxyRedacted),
				Quota:           quotaCopy,
				LastCheckedAt:   sl.LastCheckedAt,
			})
		}
	}

	return nodeEngineQuotaDTO{
		NodeID:       n.ID,
		NodeName:     n.Name,
		Status:       status,
		EngineQuotas: quotas,
		AGYSlots:     slots,
	}
}

func sanitizeProxyDisplay(raw string) string {
	trimmed := strings.TrimSpace(raw)
	if trimmed == "" {
		return ""
	}
	if u, err := url.Parse(trimmed); err == nil && u.User != nil {
		if _, hasPass := u.User.Password(); hasPass {
			user := u.User.Username()
			u.User = nil
			base := u.String()
			prefix := "***@"
			if user != "" {
				prefix = user + ":***@"
			}
			if idx := strings.Index(base, "://"); idx >= 0 {
				return base[:idx+3] + prefix + base[idx+3:]
			}
			return prefix + base
		}
	}
	return sanitizePublicText(trimmed, "")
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
