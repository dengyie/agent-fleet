package api

import (
	"encoding/json"
	"errors"
	"net/http"
	"net/url"
	"strings"

	"github.com/dengyie/agent-fleet/internal/hub/auth"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
	"github.com/google/uuid"
)

func (s *Server) handleRefreshNodeAGYQuota(w http.ResponseWriter, r *http.Request) {
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	node, ok := s.loadNodeForAGY(w, r)
	if !ok {
		return
	}

	var req struct {
		Slot *int `json:"slot"`
	}
	if err := decodeOptionalJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}

	args := protocol.AGYRefreshQuotaArgs{}
	auditDetail := map[string]any{
		"slot":          0,
		"slot_explicit": false,
	}
	extraResp := map[string]any{
		"slot":          0,
		"slot_explicit": false,
	}
	if req.Slot != nil {
		if *req.Slot < 0 || *req.Slot > 10 {
			writeError(w, http.StatusBadRequest, "invalid_request", "slot must be between 0 and 10")
			return
		}
		args.Slot = *req.Slot
		args.SlotExplicit = true
		auditDetail["slot"] = *req.Slot
		auditDetail["slot_explicit"] = true
		extraResp["slot"] = *req.Slot
		extraResp["slot_explicit"] = true
	}

	s.dispatchNodeAGYCommandWithExtra(w, r, p, node, "agy.refresh_quota", args, auditDetail, extraResp)
}

func (s *Server) handleSetNodeAGYGroup(w http.ResponseWriter, r *http.Request) {
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	node, ok := s.loadNodeForAGY(w, r)
	if !ok {
		return
	}

	var req struct {
		Slot  int    `json:"slot"`
		Group string `json:"group"`
	}
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}
	if req.Slot < 1 || req.Slot > 10 {
		writeError(w, http.StatusBadRequest, "invalid_request", "slot must be between 1 and 10")
		return
	}
	group := strings.TrimSpace(req.Group)
	if len([]rune(group)) > 24 {
		writeError(w, http.StatusBadRequest, "invalid_request", "group must be at most 24 characters")
		return
	}

	s.dispatchNodeAGYCommand(w, r, p, node, "agy.set_group", protocol.AGYSetGroupArgs{
		Slot:  req.Slot,
		Group: group,
	}, map[string]any{
		"slot":  req.Slot,
		"group": group,
	})
}

func (s *Server) handleStartNodeAGYLogin(w http.ResponseWriter, r *http.Request) {
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	node, ok := s.loadNodeForAGY(w, r)
	if !ok {
		return
	}

	var req struct {
		Slot int `json:"slot"`
	}
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}
	if req.Slot < 1 || req.Slot > 10 {
		writeError(w, http.StatusBadRequest, "invalid_request", "slot must be between 1 and 10")
		return
	}

	sessionToken := uuid.NewString()
	s.dispatchNodeAGYCommandWithExtra(w, r, p, node, "agy.login.start", protocol.AGYLoginStartArgs{
		Slot:         req.Slot,
		SessionToken: sessionToken,
	}, map[string]any{
		"slot":          req.Slot,
		"session_token": sessionToken,
	}, map[string]any{
		"session_token": sessionToken,
	})
}

func (s *Server) handleRespondNodeAGYLogin(w http.ResponseWriter, r *http.Request) {
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	node, ok := s.loadNodeForAGY(w, r)
	if !ok {
		return
	}

	var req struct {
		Slot         int    `json:"slot"`
		SessionToken string `json:"session_token"`
		Response     string `json:"response"`
	}
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}
	if req.Slot < 1 || req.Slot > 10 {
		writeError(w, http.StatusBadRequest, "invalid_request", "slot must be between 1 and 10")
		return
	}
	sessionToken := strings.TrimSpace(req.SessionToken)
	if sessionToken == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "session_token is required")
		return
	}
	responseVal := strings.TrimSpace(req.Response)
	if responseVal == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "response is required")
		return
	}

	s.dispatchNodeAGYCommandWithExtra(w, r, p, node, "agy.login.respond", protocol.AGYLoginRespondArgs{
		Slot:         req.Slot,
		SessionToken: sessionToken,
		Response:     responseVal,
	}, map[string]any{
		"slot":          req.Slot,
		"session_token": sessionToken,
	}, map[string]any{
		"session_token": sessionToken,
	})
}

func (s *Server) handleCancelNodeAGYLogin(w http.ResponseWriter, r *http.Request) {
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	node, ok := s.loadNodeForAGY(w, r)
	if !ok {
		return
	}

	var req struct {
		Slot         int    `json:"slot"`
		SessionToken string `json:"session_token"`
	}
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}
	if req.Slot < 1 || req.Slot > 10 {
		writeError(w, http.StatusBadRequest, "invalid_request", "slot must be between 1 and 10")
		return
	}
	sessionToken := strings.TrimSpace(req.SessionToken)
	if sessionToken == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "session_token is required")
		return
	}

	s.dispatchNodeAGYCommandWithExtra(w, r, p, node, "agy.login.cancel", protocol.AGYLoginCancelArgs{
		Slot:         req.Slot,
		SessionToken: sessionToken,
	}, map[string]any{
		"slot":          req.Slot,
		"session_token": sessionToken,
	}, map[string]any{
		"session_token": sessionToken,
	})
}

func (s *Server) handleLogoutNodeAGY(w http.ResponseWriter, r *http.Request) {
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	node, ok := s.loadNodeForAGY(w, r)
	if !ok {
		return
	}

	var req struct {
		Slot int `json:"slot"`
	}
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}
	if req.Slot < 1 || req.Slot > 10 {
		writeError(w, http.StatusBadRequest, "invalid_request", "slot must be between 1 and 10")
		return
	}

	s.dispatchNodeAGYCommand(w, r, p, node, "agy.logout", protocol.AGYLogoutArgs{
		Slot: req.Slot,
	}, map[string]any{
		"slot": req.Slot,
	})
}

func (s *Server) handleSetNodeAGYSlotConfig(w http.ResponseWriter, r *http.Request) {
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	node, ok := s.loadNodeForAGY(w, r)
	if !ok {
		return
	}

	var req protocol.AGYSetSlotConfigArgs
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}
	if req.Slot < 1 || req.Slot > 10 {
		writeError(w, http.StatusBadRequest, "invalid_request", "slot must be between 1 and 10")
		return
	}

	authMethod := strings.TrimSpace(req.AuthMethod)
	if authMethod != "" {
		switch authMethod {
		case "oauth-personal", "oauth-business", "gemini-api-key", "agent-platform":
		default:
			writeError(w, http.StatusBadRequest, "invalid_request", "unsupported auth_method")
			return
		}
	}

	if strings.ContainsAny(req.APIKey, "\r\n\x00") ||
		strings.ContainsAny(req.GCPProject, "\r\n\x00") ||
		strings.ContainsAny(req.GCPLocation, "\r\n\x00") ||
		strings.ContainsAny(req.ProxyURL, "\r\n\x00") {
		writeError(w, http.StatusBadRequest, "invalid_request", "slot config fields must not contain control characters")
		return
	}

	proxyURL := strings.TrimSpace(req.ProxyURL)
	if proxyURL != "" {
		parsed, err := url.Parse(proxyURL)
		if err != nil {
			writeError(w, http.StatusBadRequest, "invalid_request", "invalid proxy_url")
			return
		}
		switch strings.ToLower(parsed.Scheme) {
		case "http", "https", "socks5", "socks5h":
		default:
			writeError(w, http.StatusBadRequest, "invalid_request", "unsupported proxy_url scheme (expected http, https, socks5, or socks5h)")
			return
		}
		if strings.TrimSpace(parsed.Host) == "" || strings.TrimSpace(parsed.Hostname()) == "" {
			writeError(w, http.StatusBadRequest, "invalid_request", "proxy_url must include a non-empty host")
			return
		}
	}

	apiKey := strings.TrimSpace(req.APIKey)
	gcpProject := strings.TrimSpace(req.GCPProject)
	gcpLocation := strings.TrimSpace(req.GCPLocation)

	args := protocol.AGYSetSlotConfigArgs{
		Slot:        req.Slot,
		AuthMethod:  authMethod,
		APIKey:      apiKey,
		ClearAPIKey: req.ClearAPIKey,
		GCPProject:  gcpProject,
		GCPLocation: gcpLocation,
		ProxyURL:    proxyURL,
		ClearProxy:  req.ClearProxy,
	}

	auditDetail := map[string]any{
		"slot":             args.Slot,
		"auth_method":      args.AuthMethod,
		"has_api_key":      args.APIKey != "" && !args.ClearAPIKey,
		"gcp_project":      args.GCPProject,
		"gcp_location":     args.GCPLocation,
		"proxy_configured": args.ProxyURL != "" && !args.ClearProxy,
	}
	persistedArgs := args
	if persistedArgs.APIKey != "" {
		persistedArgs.APIKey = "[REDACTED]"
	}
	if persistedArgs.ProxyURL != "" {
		persistedArgs.ProxyURL = protocol.RedactText(persistedArgs.ProxyURL)
	}
	s.dispatchNodeAGYCommandWithWireArgs(w, r, p, node, "agy.set_slot_config", persistedArgs, args, auditDetail, nil)
}

func (s *Server) handleSetNodeAGYPolicy(w http.ResponseWriter, r *http.Request) {
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	node, ok := s.loadNodeForAGY(w, r)
	if !ok {
		return
	}

	var req protocol.AGYSetPolicyArgs
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}
	if req.AutoQuotaProbe == nil &&
		req.QuotaProbeIntervalMinutes == nil &&
		req.QuotaProbeJitterSeconds == nil &&
		req.MaxConcurrentActiveSlots == nil {
		writeError(w, http.StatusBadRequest, "invalid_request", "at least one policy field is required")
		return
	}
	if req.MaxConcurrentActiveSlots != nil && (*req.MaxConcurrentActiveSlots < 1 || *req.MaxConcurrentActiveSlots > 10) {
		writeError(w, http.StatusBadRequest, "invalid_request", "max_concurrent_active_slots must be between 1 and 10")
		return
	}
	if req.QuotaProbeIntervalMinutes != nil && (*req.QuotaProbeIntervalMinutes < 1 || *req.QuotaProbeIntervalMinutes > 1440) {
		writeError(w, http.StatusBadRequest, "invalid_request", "quota_probe_interval_minutes must be between 1 and 1440")
		return
	}
	if req.QuotaProbeJitterSeconds != nil && (*req.QuotaProbeJitterSeconds < 0 || *req.QuotaProbeJitterSeconds > 120) {
		writeError(w, http.StatusBadRequest, "invalid_request", "quota_probe_jitter_seconds must be between 0 and 120")
		return
	}

	auditDetail := map[string]any{}
	if req.AutoQuotaProbe != nil {
		auditDetail["auto_quota_probe"] = *req.AutoQuotaProbe
	}
	if req.QuotaProbeIntervalMinutes != nil {
		auditDetail["quota_probe_interval_minutes"] = *req.QuotaProbeIntervalMinutes
	}
	if req.QuotaProbeJitterSeconds != nil {
		auditDetail["quota_probe_jitter_seconds"] = *req.QuotaProbeJitterSeconds
	}
	if req.MaxConcurrentActiveSlots != nil {
		auditDetail["max_concurrent_active_slots"] = *req.MaxConcurrentActiveSlots
	}

	s.dispatchNodeAGYCommand(w, r, p, node, "agy.set_policy", req, auditDetail)
}

func (s *Server) loadNodeForAGY(w http.ResponseWriter, r *http.Request) (store.NodeRecord, bool) {
	nodeID := strings.TrimSpace(r.PathValue("id"))
	if nodeID == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "node id is required")
		return store.NodeRecord{}, false
	}
	node, err := s.store.GetNode(r.Context(), nodeID)
	if err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "node not found")
			return store.NodeRecord{}, false
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to load node")
		return store.NodeRecord{}, false
	}
	return node, true
}

func (s *Server) dispatchNodeAGYCommand(
	w http.ResponseWriter,
	r *http.Request,
	p auth.Principal,
	node store.NodeRecord,
	action string,
	args any,
	auditDetail map[string]any,
) {
	s.dispatchNodeAGYCommandWithExtra(w, r, p, node, action, args, auditDetail, nil)
}

func (s *Server) dispatchNodeAGYCommandWithExtra(
	w http.ResponseWriter,
	r *http.Request,
	p auth.Principal,
	node store.NodeRecord,
	action string,
	args any,
	auditDetail map[string]any,
	extraResp map[string]any,
) {
	s.dispatchNodeAGYCommandWithWireArgs(w, r, p, node, action, args, nil, auditDetail, extraResp)
}

func (s *Server) dispatchNodeAGYCommandWithWireArgs(
	w http.ResponseWriter,
	r *http.Request,
	p auth.Principal,
	node store.NodeRecord,
	action string,
	persistedArgs any,
	wireArgs any,
	auditDetail map[string]any,
	extraResp map[string]any,
) {
	persistedBytes, err := json.Marshal(persistedArgs)
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to encode command args")
		return
	}
	wireBytes := persistedBytes
	if wireArgs != nil {
		wireBytes, err = json.Marshal(wireArgs)
		if err != nil {
			writeError(w, http.StatusInternalServerError, "internal_error", "failed to encode command wire args")
			return
		}
	}

	cmdRec, _, err := s.store.CreateOrGetCommand(r.Context(), store.CommandRecord{
		ClientToken: "agy-" + uuid.NewString(),
		NodeID:      node.ID,
		Action:      action,
		Args:        persistedBytes,
		Status:      "pending",
		CreatedBy:   p.User.ID,
	})
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to create agy command")
		return
	}

	dispatched := s.tryDispatchCommandWithArgs(r, cmdRec, wireBytes)
	status := commandHTTPStatus(cmdRec.Status)
	if dispatched {
		status = "dispatched"
	}

	audit := map[string]any{
		"command_id": cmdRec.ID,
		"dispatched": dispatched,
	}
	for k, v := range auditDetail {
		audit[k] = v
	}
	s.recordAudit(r.Context(), r, &p.User, action, "node", node.ID, audit)

	resp := map[string]any{
		"command_id": cmdRec.ID,
		"status":     status,
	}
	for k, v := range extraResp {
		resp[k] = v
	}
	writeJSON(w, http.StatusOK, resp)
}
