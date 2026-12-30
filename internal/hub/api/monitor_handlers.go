package api

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"strconv"
	"strings"
	"time"

	"github.com/dengyie/agent-fleet/internal/hub/auth"
	"github.com/dengyie/agent-fleet/internal/hub/monitor"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/google/uuid"
)

const serviceInspectRPCTimeout = 3 * time.Second

// InspectService implements monitor.ServiceInspector by querying host process state over NodeHub RPC
// when a service is configured for process/systemd inspection.
func (s *Server) InspectService(ctx context.Context, nodeID string, svc store.ServiceRecord) (string, error) {
	var meta monitor.ServiceMeta
	if len(svc.MetaJSON) > 0 {
		_ = json.Unmarshal(svc.MetaJSON, &meta)
	}

	procName := strings.TrimSpace(meta.ProcessName)
	kind := strings.ToLower(strings.TrimSpace(svc.Kind))
	if procName == "" && (kind == "process" || kind == "systemd" || kind == "service") {
		procName = strings.TrimSpace(svc.Name)
	}
	if procName == "" {
		return "", errors.New("process inspection not configured for service")
	}
	if s.nodeHub == nil || !s.nodeHub.IsOnline(nodeID) {
		return "", errors.New("node is offline")
	}

	resp, err := s.nodeHub.CallNode(ctx, nodeID, "service.inspect", map[string]any{
		"service_name": procName,
	}, serviceInspectRPCTimeout)
	if err != nil {
		return "", err
	}
	if !resp.OK {
		return "", errors.New(resp.Error)
	}
	var out struct {
		State string `json:"state"`
	}
	if err := json.Unmarshal(resp.Result, &out); err != nil {
		return "", err
	}
	if strings.TrimSpace(out.State) == "" {
		return "", errors.New("empty process state from node")
	}
	return out.State, nil
}

func (s *Server) handleListServices(w http.ResponseWriter, r *http.Request) {
	nodeID := strings.TrimSpace(r.URL.Query().Get("node_id"))
	services, err := s.store.ListServices(r.Context(), nodeID)
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to list services")
		return
	}
	if services == nil {
		services = []store.ServiceRecord{}
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"services": services,
	})
}

func (s *Server) handleCreateService(w http.ResponseWriter, r *http.Request) {
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	var req struct {
		ID     string          `json:"id"`
		NodeID string          `json:"node_id"`
		Name   string          `json:"name"`
		Kind   string          `json:"kind"`
		Target string          `json:"target"`
		Meta   json.RawMessage `json:"meta"`
	}
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}

	nodeID := strings.TrimSpace(req.NodeID)
	name := strings.TrimSpace(req.Name)
	target := strings.TrimSpace(req.Target)
	kind := strings.ToLower(strings.TrimSpace(req.Kind))
	if kind == "" {
		kind = "http"
	}
	if nodeID == "" || name == "" || target == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "node_id, name, and target are required")
		return
	}
	if _, err := s.store.GetNode(r.Context(), nodeID); err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "target node not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to verify target node")
		return
	}

	meta := req.Meta
	if len(strings.TrimSpace(string(meta))) == 0 {
		meta = json.RawMessage("{}")
	} else if !json.Valid(meta) {
		writeError(w, http.StatusBadRequest, "invalid_request", "meta must be valid JSON")
		return
	}
	allowPrivate := s.monitorAllowPrivate()
	if kind == "http" || kind == "https" {
		if _, err := monitor.ValidateConfiguredURL(target, allowPrivate); err != nil {
			writeSSRFOrInvalidURL(w, err)
			return
		}
	}
	var parsedMeta monitor.ServiceMeta
	if err := json.Unmarshal(meta, &parsedMeta); err == nil && strings.TrimSpace(parsedMeta.ExternalURL) != "" {
		if _, err := monitor.ValidateConfiguredURL(strings.TrimSpace(parsedMeta.ExternalURL), allowPrivate); err != nil {
			writeSSRFOrInvalidURL(w, err)
			return
		}
	}

	svc, err := s.store.UpsertService(r.Context(), store.ServiceRecord{
		ID:       strings.TrimSpace(req.ID),
		NodeID:   nodeID,
		Name:     name,
		Kind:     kind,
		Target:   target,
		MetaJSON: meta,
	})
	if err != nil {
		if errors.Is(err, store.ErrConflict) {
			writeError(w, http.StatusConflict, "conflict", err.Error())
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to save service")
		return
	}

	s.broker.Publish("service.updated", svc)
	s.recordAudit(r.Context(), r, &p.User, "service.upsert", "service", svc.ID, map[string]any{
		"node_id": svc.NodeID,
		"name":    svc.Name,
		"kind":    svc.Kind,
	})
	writeJSON(w, http.StatusOK, map[string]any{
		"service": svc,
	})
}

func (s *Server) handleUpdateService(w http.ResponseWriter, r *http.Request) {
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	id := strings.TrimSpace(r.PathValue("id"))
	if id == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "service id is required")
		return
	}

	existing, err := s.store.GetService(r.Context(), id)
	if err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "service not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to load service")
		return
	}

	var req struct {
		Name   *string          `json:"name"`
		Kind   *string          `json:"kind"`
		Target *string          `json:"target"`
		Meta   *json.RawMessage `json:"meta"`
	}
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}

	if req.Name != nil {
		name := strings.TrimSpace(*req.Name)
		if name == "" {
			writeError(w, http.StatusBadRequest, "invalid_request", "name must not be empty")
			return
		}
		existing.Name = name
	}
	if req.Kind != nil {
		kind := strings.ToLower(strings.TrimSpace(*req.Kind))
		if kind == "" {
			writeError(w, http.StatusBadRequest, "invalid_request", "kind must not be empty")
			return
		}
		existing.Kind = kind
	}
	if req.Target != nil {
		target := strings.TrimSpace(*req.Target)
		if target == "" {
			writeError(w, http.StatusBadRequest, "invalid_request", "target must not be empty")
			return
		}
		existing.Target = target
	}
	if req.Meta != nil {
		rawMeta := *req.Meta
		if len(strings.TrimSpace(string(rawMeta))) == 0 {
			rawMeta = json.RawMessage("{}")
		} else if !json.Valid(rawMeta) {
			writeError(w, http.StatusBadRequest, "invalid_request", "meta must be valid JSON")
			return
		}
		existing.MetaJSON = rawMeta
	}
	existing.UpdatedAt = time.Now().UTC()
	allowPrivate := s.monitorAllowPrivate()
	if existing.Kind == "http" || existing.Kind == "https" {
		if _, err := monitor.ValidateConfiguredURL(existing.Target, allowPrivate); err != nil {
			writeSSRFOrInvalidURL(w, err)
			return
		}
	}
	var parsedMeta monitor.ServiceMeta
	if err := json.Unmarshal(existing.MetaJSON, &parsedMeta); err == nil && strings.TrimSpace(parsedMeta.ExternalURL) != "" {
		if _, err := monitor.ValidateConfiguredURL(strings.TrimSpace(parsedMeta.ExternalURL), allowPrivate); err != nil {
			writeSSRFOrInvalidURL(w, err)
			return
		}
	}

	updated, err := s.store.UpsertService(r.Context(), existing)
	if err != nil {
		if errors.Is(err, store.ErrConflict) {
			writeError(w, http.StatusConflict, "conflict", err.Error())
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to update service")
		return
	}

	s.broker.Publish("service.updated", updated)
	s.recordAudit(r.Context(), r, &p.User, "service.update", "service", updated.ID, map[string]any{
		"name": updated.Name,
		"kind": updated.Kind,
	})
	writeJSON(w, http.StatusOK, map[string]any{
		"service": updated,
	})
}

func (s *Server) handleDeleteService(w http.ResponseWriter, r *http.Request) {
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	id := strings.TrimSpace(r.PathValue("id"))
	if id == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "service id is required")
		return
	}

	if err := s.store.DeleteService(r.Context(), id); err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "service not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to delete service")
		return
	}
	if s.monitor != nil {
		s.monitor.OnServiceDeleted(id)
	}

	s.broker.Publish("service.updated", map[string]any{
		"id":      id,
		"deleted": true,
	})
	s.recordAudit(r.Context(), r, &p.User, "service.delete", "service", id, nil)
	writeJSON(w, http.StatusOK, map[string]any{"ok": true})
}

func (s *Server) handleCheckService(w http.ResponseWriter, r *http.Request) {
	if s.monitor == nil {
		writeError(w, http.StatusServiceUnavailable, "monitor_unavailable", "monitor service is not configured")
		return
	}

	id := strings.TrimSpace(r.PathValue("id"))
	if id == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "service id is required")
		return
	}

	svc, err := s.monitor.CheckService(r.Context(), id)
	if err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "service not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to check service: "+err.Error())
		return
	}

	writeJSON(w, http.StatusOK, map[string]any{
		"service": svc,
	})
}

func (s *Server) handleServiceAction(w http.ResponseWriter, r *http.Request) {
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	id := strings.TrimSpace(r.PathValue("id"))
	if id == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "service id is required")
		return
	}

	svc, err := s.store.GetService(r.Context(), id)
	if err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "service not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to load service")
		return
	}

	var req struct {
		Action      string `json:"action"`
		ServiceName string `json:"service_name"`
		Scope       string `json:"scope"`
	}
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}

	action := strings.ToLower(strings.TrimSpace(req.Action))
	if action != "inspect" && action != "restart" {
		writeError(w, http.StatusBadRequest, "invalid_action", "action must be 'inspect' or 'restart'")
		return
	}
	if action == "restart" && p.User.Role != "admin" {
		writeError(w, http.StatusForbidden, "forbidden", "admin role required to restart host services")
		return
	}

	if strings.TrimSpace(svc.NodeID) == "" {
		writeError(w, http.StatusBadRequest, "invalid_service", "service has no target node_id")
		return
	}

	serviceName := strings.TrimSpace(req.ServiceName)
	if serviceName == "" {
		serviceName = svc.Name
	}

	argsMap := map[string]any{
		"service_name": serviceName,
	}
	if scope := strings.TrimSpace(req.Scope); scope != "" {
		argsMap["scope"] = scope
	}
	argsBytes, err := json.Marshal(argsMap)
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to encode service action args")
		return
	}

	cmdAction := "service." + action
	cmdRec, _, err := s.store.CreateOrGetCommand(r.Context(), store.CommandRecord{
		ClientToken: "svc-" + uuid.NewString(),
		NodeID:      svc.NodeID,
		Action:      cmdAction,
		Args:        argsBytes,
		Status:      "pending",
		CreatedBy:   p.User.ID,
	})
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to create service action command")
		return
	}

	dispatched := s.tryDispatchCommand(r, cmdRec)
	status := commandHTTPStatus(cmdRec.Status)
	if dispatched {
		status = "dispatched"
	}

	s.recordAudit(r.Context(), r, &p.User, cmdAction, "service", svc.ID, map[string]any{
		"command_id":   cmdRec.ID,
		"node_id":      svc.NodeID,
		"service_name": serviceName,
		"dispatched":   dispatched,
	})

	writeJSON(w, http.StatusOK, map[string]any{
		"command_id": cmdRec.ID,
		"status":     status,
	})
}

func (s *Server) handleListIncidents(w http.ResponseWriter, r *http.Request) {
	status := strings.TrimSpace(r.URL.Query().Get("status"))
	limit := 100
	if raw := strings.TrimSpace(r.URL.Query().Get("limit")); raw != "" {
		if n, err := strconv.Atoi(raw); err == nil && n > 0 {
			limit = n
		}
	}
	if limit > 500 {
		limit = 500
	}

	incidents, err := s.store.ListIncidents(r.Context(), status, limit)
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to list incidents")
		return
	}
	if incidents == nil {
		incidents = []store.IncidentRecord{}
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"incidents": incidents,
	})
}

func (s *Server) handleResolveIncident(w http.ResponseWriter, r *http.Request) {
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	id := strings.TrimSpace(r.PathValue("id"))
	if id == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "incident id is required")
		return
	}

	now := time.Now().UTC()
	if err := s.store.ResolveIncident(r.Context(), id, now); err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "incident not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to resolve incident")
		return
	}

	var published any = map[string]any{
		"id":          id,
		"status":      "resolved",
		"resolved_at": now,
	}
	if list, err := s.store.ListIncidents(r.Context(), "resolved", 200); err == nil {
		for _, inc := range list {
			if inc.ID == id {
				published = inc
				break
			}
		}
	}
	s.broker.Publish("incident.updated", published)
	s.recordAudit(r.Context(), r, &p.User, "incident.resolve", "incident", id, nil)

	writeJSON(w, http.StatusOK, map[string]any{"ok": true})
}

func (s *Server) handleGetNotificationSettings(w http.ResponseWriter, r *http.Request) {
	if s.keyRing == nil {
		writeError(w, http.StatusServiceUnavailable, "keyring_unavailable", "encryption keyring is not configured")
		return
	}
	cfg, err := monitor.LoadNotificationSettings(r.Context(), s.store, s.keyRing)
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to load notification settings")
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"notifications": monitor.MaskedNotificationSettings(cfg),
	})
}

func (s *Server) handlePutNotificationSettings(w http.ResponseWriter, r *http.Request) {
	if s.keyRing == nil {
		writeError(w, http.StatusServiceUnavailable, "keyring_unavailable", "encryption keyring is not configured")
		return
	}
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	var req struct {
		monitor.NotificationSettings
		ClearTelegramBotToken bool `json:"clear_telegram_bot_token"`
		ClearWebhookSecret    bool `json:"clear_webhook_secret"`
	}
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}

	existing, err := monitor.LoadNotificationSettings(r.Context(), s.store, s.keyRing)
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to load existing notification settings")
		return
	}

	cfg := req.NotificationSettings
	if req.ClearTelegramBotToken {
		cfg.TelegramBotToken = ""
	} else if isEmptyOrMaskedSecret(cfg.TelegramBotToken) {
		cfg.TelegramBotToken = existing.TelegramBotToken
	}
	if req.ClearWebhookSecret {
		cfg.WebhookURL = ""
	} else if isEmptyOrMaskedSecret(cfg.WebhookURL) {
		cfg.WebhookURL = existing.WebhookURL
	}
	if strings.TrimSpace(cfg.WebhookURL) != "" && cfg.WebhookURL != existing.WebhookURL {
		if _, err := monitor.ValidateConfiguredURL(strings.TrimSpace(cfg.WebhookURL), s.notifierAllowPrivate()); err != nil {
			writeSSRFOrInvalidURL(w, err)
			return
		}
	}

	if err := monitor.SaveNotificationSettings(r.Context(), s.store, s.keyRing, cfg); err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to save notification settings")
		return
	}

	s.recordAudit(r.Context(), r, &p.User, "settings.notifications.update", "settings", monitor.SettingsKeyNotifications, map[string]any{
		"has_telegram":           strings.TrimSpace(cfg.TelegramBotToken) != "" && strings.TrimSpace(cfg.TelegramChatID) != "",
		"has_webhook":            strings.TrimSpace(cfg.WebhookURL) != "",
		"notify_on_incident":     cfg.NotifyOnIncident,
		"notify_on_resolve":      cfg.NotifyOnResolve,
		"notify_on_node_offline": cfg.NotifyOnNodeOffline,
		"notify_on_approval":     cfg.NotifyOnApproval,
		"notify_on_workflow":     cfg.NotifyOnWorkflow,
	})
	writeJSON(w, http.StatusOK, map[string]any{
		"notifications": monitor.MaskedNotificationSettings(cfg),
	})
}

func (s *Server) handleTestNotificationSettings(w http.ResponseWriter, r *http.Request) {
	if s.keyRing == nil {
		writeError(w, http.StatusServiceUnavailable, "keyring_unavailable", "encryption keyring is not configured")
		return
	}
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	notifier := s.currentNotifier()
	if notifier == nil {
		notifier = monitor.NewNotifier(monitor.NotifierConfig{
			Store:   s.store,
			KeyRing: s.keyRing,
		})
	}
	if err := notifier.TestNotification(r.Context()); err != nil {
		if errors.Is(err, monitor.ErrSSRFBlocked) {
			writeError(w, http.StatusBadRequest, "ssrf_blocked", err.Error())
			return
		}
		if strings.Contains(err.Error(), "no notification channels configured") {
			writeError(w, http.StatusBadRequest, "invalid_request", err.Error())
			return
		}
		writeError(w, http.StatusBadGateway, "notification_failed", err.Error())
		return
	}

	s.recordAudit(r.Context(), r, &p.User, "settings.notifications.test", "settings", monitor.SettingsKeyNotifications, nil)
	writeJSON(w, http.StatusOK, map[string]any{"ok": true})
}

func (s *Server) handleGetKomariSettings(w http.ResponseWriter, r *http.Request) {
	if s.keyRing == nil {
		writeError(w, http.StatusServiceUnavailable, "keyring_unavailable", "encryption keyring is not configured")
		return
	}
	cfg, err := monitor.LoadKomariConfig(r.Context(), s.store, s.keyRing)
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to load komari settings")
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"komari": monitor.MaskedKomariConfig(cfg),
	})
}

func (s *Server) handlePutKomariSettings(w http.ResponseWriter, r *http.Request) {
	if s.keyRing == nil {
		writeError(w, http.StatusServiceUnavailable, "keyring_unavailable", "encryption keyring is not configured")
		return
	}
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	var req monitor.KomariConfig
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}

	existing, err := monitor.LoadKomariConfig(r.Context(), s.store, s.keyRing)
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to load existing komari settings")
		return
	}

	if isEmptyOrMaskedSecret(req.APIToken) {
		req.APIToken = existing.APIToken
	}
	req.BaseURL = strings.TrimRight(strings.TrimSpace(req.BaseURL), "/")
	if req.Enabled && req.BaseURL == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "base_url is required when komari is enabled")
		return
	}
	if req.BaseURL != "" {
		if _, err := monitor.ValidateConfiguredURL(req.BaseURL, s.monitorAllowPrivate()); err != nil {
			writeSSRFOrInvalidURL(w, err)
			return
		}
	}

	if err := monitor.SaveKomariConfig(r.Context(), s.store, s.keyRing, req); err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to save komari settings")
		return
	}

	s.recordAudit(r.Context(), r, &p.User, "settings.komari.update", "settings", monitor.SettingsKeyKomari, map[string]any{
		"enabled":  req.Enabled,
		"base_url": req.BaseURL,
	})
	writeJSON(w, http.StatusOK, map[string]any{
		"komari": monitor.MaskedKomariConfig(req),
	})
}

func (s *Server) handleGetKomariSummary(w http.ResponseWriter, r *http.Request) {
	if s.monitor == nil {
		writeError(w, http.StatusServiceUnavailable, "monitor_unavailable", "monitor service is not configured")
		return
	}

	summary, err := s.monitor.FetchKomariSummary(r.Context())
	if err != nil {
		if errors.Is(err, monitor.ErrSSRFBlocked) {
			writeError(w, http.StatusBadRequest, "ssrf_blocked", err.Error())
			return
		}
		writeError(w, http.StatusBadGateway, "komari_error", err.Error())
		return
	}
	if summary.Nodes == nil {
		summary.Nodes = []monitor.KomariNode{}
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"summary": summary,
	})
}

func isEmptyOrMaskedSecret(val string) bool {
	trimmed := strings.TrimSpace(val)
	return trimmed == "" || strings.HasPrefix(trimmed, "***")
}

func (s *Server) monitorAllowPrivate() bool {
	return s.monitor != nil && s.monitor.AllowPrivate()
}

func (s *Server) notifierAllowPrivate() bool {
	if notifier := s.currentNotifier(); notifier != nil && notifier.AllowPrivate() {
		return true
	}
	return s.monitorAllowPrivate()
}

func writeSSRFOrInvalidURL(w http.ResponseWriter, err error) {
	if errors.Is(err, monitor.ErrSSRFBlocked) {
		writeError(w, http.StatusBadRequest, "ssrf_blocked", err.Error())
		return
	}
	writeError(w, http.StatusBadRequest, "invalid_request", err.Error())
}
