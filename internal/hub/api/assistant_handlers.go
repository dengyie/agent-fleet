package api

import (
	"encoding/json"
	"errors"
	"net/http"
	"strconv"
	"strings"
	"time"

	"github.com/dengyie/agent-fleet/internal/hub/assistant"
	"github.com/dengyie/agent-fleet/internal/hub/auth"
	"github.com/dengyie/agent-fleet/internal/hub/monitor"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
	"github.com/google/uuid"
)

func (s *Server) handleListAssistantSessions(w http.ResponseWriter, r *http.Request) {
	limit := 100
	if raw := strings.TrimSpace(r.URL.Query().Get("limit")); raw != "" {
		if n, err := strconv.Atoi(raw); err == nil && n > 0 {
			limit = n
		}
	}
	if limit > 500 {
		limit = 500
	}

	sessions, err := s.store.ListAssistantSessions(r.Context(), limit)
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to list assistant sessions")
		return
	}
	dtos := make([]SessionDTO, 0, len(sessions))
	for _, sess := range sessions {
		dtos = append(dtos, toSessionDTO(sess))
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"sessions": dtos,
	})
}

func (s *Server) handleCreateAssistantSession(w http.ResponseWriter, r *http.Request) {
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	var req struct {
		Title string `json:"title"`
	}
	if err := decodeOptionalJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}

	title := strings.TrimSpace(req.Title)
	if title == "" {
		title = "Hub Assistant"
	}

	now := time.Now().UTC()
	sess, err := s.store.UpsertSession(r.Context(), store.SessionRecord{
		ID:     uuid.NewString(),
		Source: protocol.SourceAssistant,
		Engine: protocol.EngineGeneric,
		Title:  title,
		Status: protocol.StatusIdle,
		Capabilities: protocol.SessionCapabilities{
			Send: true,
		},
		CreatedAt: now,
		UpdatedAt: now,
	})
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to create assistant session")
		return
	}

	s.broker.Publish("session.updated", toSessionDTO(sess))
	s.recordAudit(r.Context(), r, &p.User, "assistant.session.create", "session", sess.ID, map[string]string{
		"title": sess.Title,
	})

	writeJSON(w, http.StatusOK, map[string]any{
		"session": toSessionDTO(sess),
	})
}

func (s *Server) handleListAssistantMessages(w http.ResponseWriter, r *http.Request) {
	id := strings.TrimSpace(r.PathValue("id"))
	if _, err := s.store.GetSession(r.Context(), id); err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "assistant session not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to load assistant session")
		return
	}

	limit := 100
	if raw := strings.TrimSpace(r.URL.Query().Get("limit")); raw != "" {
		if n, err := strconv.Atoi(raw); err == nil && n > 0 {
			limit = n
		}
	}
	if limit > 1000 {
		limit = 1000
	}

	msgs, err := s.store.ListAssistantMessages(r.Context(), id, limit)
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to list assistant messages")
		return
	}
	if msgs == nil {
		msgs = []store.AssistantMessageRecord{}
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"messages": msgs,
	})
}

func (s *Server) handleSendAssistantMessage(w http.ResponseWriter, r *http.Request) {
	if s.assistant == nil {
		writeError(w, http.StatusServiceUnavailable, "assistant_unavailable", "assistant service is not configured")
		return
	}

	sessionID := strings.TrimSpace(r.PathValue("id"))
	if sessionID == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "session id is required")
		return
	}
	sess, err := s.store.GetSession(r.Context(), sessionID)
	if err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "assistant session not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to load assistant session")
		return
	}
	if sess.Source != protocol.SourceAssistant {
		writeError(w, http.StatusBadRequest, "invalid_session_source", "target session is not an assistant session")
		return
	}

	var req struct {
		Text    string `json:"text"`
		Prompt  string `json:"prompt"`
		ModelID string `json:"model_id"`
	}
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}

	text := strings.TrimSpace(req.Text)
	if text == "" {
		text = strings.TrimSpace(req.Prompt)
	}
	if text == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "text is required")
		return
	}

	res, err := s.assistant.Chat(r.Context(), assistant.ChatRequest{
		SessionID: sessionID,
		Prompt:    text,
		ModelID:   strings.TrimSpace(req.ModelID),
	}, func(ev protocol.TranscriptEvent) {
		s.broker.Publish("assistant.event", map[string]any{
			"session_id": sessionID,
			"event":      ev,
		})
	})
	if err != nil {
		msg := err.Error()
		if strings.Contains(msg, "no LLM model") || strings.Contains(msg, "not found") || strings.Contains(msg, "must not be empty") {
			writeError(w, http.StatusBadRequest, "assistant_bad_request", msg)
			return
		}
		writeError(w, http.StatusBadGateway, "assistant_error", msg)
		return
	}

	userMsg := store.AssistantMessageRecord{
		SessionID: sessionID,
		Role:      "user",
		Content:   text,
	}
	if recent, listErr := s.store.ListAssistantMessages(r.Context(), sessionID, 20); listErr == nil {
		for i := len(recent) - 1; i >= 0; i-- {
			if recent[i].Role == "user" && recent[i].Content == text && recent[i].ID != res.Message.ID {
				userMsg = recent[i]
				break
			}
		}
	}

	writeJSON(w, http.StatusOK, map[string]any{
		"user_message":      userMsg,
		"assistant_message": res.Message,
		"usage": map[string]any{
			"tokens_in":  res.TokensIn,
			"tokens_out": res.TokensOut,
			"tool_calls": res.ToolCalls,
		},
	})
}

func (s *Server) handleListMemories(w http.ResponseWriter, r *http.Request) {
	q := strings.TrimSpace(r.URL.Query().Get("q"))
	if q == "" {
		q = strings.TrimSpace(r.URL.Query().Get("query"))
	}
	scope := strings.TrimSpace(r.URL.Query().Get("scope"))
	scopeID := strings.TrimSpace(r.URL.Query().Get("scope_id"))

	memories, err := s.store.ListMemories(r.Context(), scope, scopeID, q)
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to list memories")
		return
	}
	if memories == nil {
		memories = []store.MemoryRecord{}
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"memories": memories,
	})
}

func (s *Server) handleUpsertMemory(w http.ResponseWriter, r *http.Request) {
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	var req struct {
		Scope   string   `json:"scope"`
		ScopeID string   `json:"scope_id"`
		Key     string   `json:"key"`
		Content string   `json:"content"`
		Tags    []string `json:"tags"`
	}
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}

	key := strings.TrimSpace(req.Key)
	content := strings.TrimSpace(req.Content)
	if key == "" || content == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "key and content are required")
		return
	}
	scope := strings.TrimSpace(req.Scope)
	if scope == "" {
		scope = "global"
	}

	mem, err := s.store.UpsertMemory(r.Context(), store.MemoryRecord{
		Scope:   scope,
		ScopeID: strings.TrimSpace(req.ScopeID),
		Key:     key,
		Content: content,
		Tags:    req.Tags,
	})
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to save memory")
		return
	}

	s.recordAudit(r.Context(), r, &p.User, "memory.upsert", "memory", mem.ID, map[string]string{
		"scope": mem.Scope,
		"key":   mem.Key,
	})
	writeJSON(w, http.StatusOK, map[string]any{
		"memory": mem,
	})
}

func (s *Server) handleUpdateMemory(w http.ResponseWriter, r *http.Request) {
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	id := strings.TrimSpace(r.PathValue("id"))
	if id == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "memory id is required")
		return
	}

	var req struct {
		Scope   *string   `json:"scope"`
		ScopeID *string   `json:"scope_id"`
		Key     *string   `json:"key"`
		Content string    `json:"content"`
		Tags    *[]string `json:"tags"`
	}
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}

	content := strings.TrimSpace(req.Content)
	if content == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "content is required")
		return
	}

	all, err := s.store.ListMemories(r.Context(), "", "", "")
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to load memories")
		return
	}

	var existing *store.MemoryRecord
	for i := range all {
		if all[i].ID == id {
			existing = &all[i]
			break
		}
	}
	if existing == nil {
		writeError(w, http.StatusNotFound, "not_found", "memory not found")
		return
	}

	newScope := existing.Scope
	if req.Scope != nil && strings.TrimSpace(*req.Scope) != "" {
		newScope = strings.TrimSpace(*req.Scope)
	}
	newScopeID := existing.ScopeID
	if req.ScopeID != nil {
		newScopeID = strings.TrimSpace(*req.ScopeID)
	}
	newKey := existing.Key
	if req.Key != nil {
		trimmedKey := strings.TrimSpace(*req.Key)
		if trimmedKey == "" {
			writeError(w, http.StatusBadRequest, "invalid_request", "key must not be empty")
			return
		}
		newKey = trimmedKey
	}
	newTags := existing.Tags
	if req.Tags != nil {
		newTags = *req.Tags
	}

	updated, err := s.store.UpdateMemory(r.Context(), existing.ID, store.MemoryRecord{
		Scope:     newScope,
		ScopeID:   newScopeID,
		Key:       newKey,
		Content:   content,
		Tags:      newTags,
		UpdatedAt: time.Now().UTC(),
	})
	if err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "memory not found")
			return
		}
		if errors.Is(err, store.ErrConflict) {
			writeError(w, http.StatusConflict, "conflict", "memory with same scope, scope_id, and key already exists")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to update memory")
		return
	}

	s.recordAudit(r.Context(), r, &p.User, "memory.update", "memory", updated.ID, map[string]string{
		"scope": updated.Scope,
		"key":   updated.Key,
	})
	writeJSON(w, http.StatusOK, map[string]any{
		"memory": updated,
	})
}

func (s *Server) handleDeleteMemory(w http.ResponseWriter, r *http.Request) {
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	id := strings.TrimSpace(r.PathValue("id"))
	if err := s.store.DeleteMemory(r.Context(), id); err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "memory not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to delete memory")
		return
	}

	s.recordAudit(r.Context(), r, &p.User, "memory.delete", "memory", id, nil)
	writeJSON(w, http.StatusOK, map[string]any{"ok": true})
}

func (s *Server) handleListSchedules(w http.ResponseWriter, r *http.Request) {
	schedules, err := s.store.ListSchedules(r.Context())
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to list schedules")
		return
	}
	if schedules == nil {
		schedules = []store.ScheduleRecord{}
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"schedules": schedules,
	})
}

func (s *Server) handleCreateSchedule(w http.ResponseWriter, r *http.Request) {
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	var req struct {
		Name     string          `json:"name"`
		CronExpr string          `json:"cron_expr"`
		Action   string          `json:"action"`
		Payload  json.RawMessage `json:"payload"`
		NodeID   string          `json:"node_id"`
		Enabled  *bool           `json:"enabled"`
	}
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}

	name := strings.TrimSpace(req.Name)
	cronStr := strings.TrimSpace(req.CronExpr)
	action := strings.ToLower(strings.TrimSpace(req.Action))
	if name == "" || cronStr == "" || action == "" {
		writeError(w, http.StatusBadRequest, "invalid_request", "name, cron_expr, and action are required")
		return
	}
	if !isValidScheduleAction(action) {
		writeError(w, http.StatusBadRequest, "invalid_action", "action must be assistant_prompt, workflow, or node_command")
		return
	}
	if action == "node_command" && p.User.Role != "admin" {
		writeError(w, http.StatusForbidden, "forbidden", "admin role required for node_command schedules")
		return
	}

	cronExpr, err := assistant.ParseCron(cronStr)
	if err != nil {
		writeError(w, http.StatusBadRequest, "invalid_cron", err.Error())
		return
	}
	nextRun, err := cronExpr.NextRun(time.Now().UTC())
	if err != nil {
		writeError(w, http.StatusBadRequest, "invalid_cron", err.Error())
		return
	}

	enabled := true
	if req.Enabled != nil {
		enabled = *req.Enabled
	}

	sch, err := s.store.CreateSchedule(r.Context(), store.ScheduleRecord{
		Name:      name,
		CronExpr:  cronStr,
		Action:    action,
		Payload:   req.Payload,
		NodeID:    strings.TrimSpace(req.NodeID),
		Enabled:   enabled,
		NextRunAt: &nextRun,
	})
	if err != nil {
		if errors.Is(err, store.ErrConflict) {
			writeError(w, http.StatusConflict, "conflict", err.Error())
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to create schedule")
		return
	}

	s.recordAudit(r.Context(), r, &p.User, "schedule.create", "schedule", sch.ID, map[string]string{
		"name": sch.Name,
		"cron": sch.CronExpr,
	})
	writeJSON(w, http.StatusOK, map[string]any{
		"schedule": sch,
	})
}

func (s *Server) handleUpdateSchedule(w http.ResponseWriter, r *http.Request) {
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	id := strings.TrimSpace(r.PathValue("id"))
	existingSch, err := s.store.GetSchedule(r.Context(), id)
	if err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "schedule not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to load schedule")
		return
	}

	var patch store.SchedulePatch
	if err := decodeJSON(r, &patch); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}

	if patch.Name != nil {
		trimmed := strings.TrimSpace(*patch.Name)
		if trimmed == "" {
			writeError(w, http.StatusBadRequest, "invalid_request", "name must not be empty")
			return
		}
		patch.Name = &trimmed
	}
	if patch.Action != nil {
		act := strings.ToLower(strings.TrimSpace(*patch.Action))
		if !isValidScheduleAction(act) {
			writeError(w, http.StatusBadRequest, "invalid_action", "action must be assistant_prompt, workflow, or node_command")
			return
		}
		patch.Action = &act
	}
	if p.User.Role != "admin" && (existingSch.Action == "node_command" || (patch.Action != nil && *patch.Action == "node_command")) {
		writeError(w, http.StatusForbidden, "forbidden", "admin role required to modify node_command schedules")
		return
	}
	if patch.CronExpr != nil {
		cronStr := strings.TrimSpace(*patch.CronExpr)
		cronExpr, err := assistant.ParseCron(cronStr)
		if err != nil {
			writeError(w, http.StatusBadRequest, "invalid_cron", err.Error())
			return
		}
		nextRun, err := cronExpr.NextRun(time.Now().UTC())
		if err != nil {
			writeError(w, http.StatusBadRequest, "invalid_cron", err.Error())
			return
		}
		patch.CronExpr = &cronStr
		patch.NextRunAt = &nextRun
	}
	if patch.NodeID != nil {
		trimmed := strings.TrimSpace(*patch.NodeID)
		patch.NodeID = &trimmed
	}

	if err := s.store.UpdateSchedule(r.Context(), id, patch); err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "schedule not found")
			return
		}
		if errors.Is(err, store.ErrConflict) {
			writeError(w, http.StatusConflict, "conflict", err.Error())
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to update schedule")
		return
	}

	updated, err := s.store.GetSchedule(r.Context(), id)
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to reload updated schedule")
		return
	}

	s.recordAudit(r.Context(), r, &p.User, "schedule.update", "schedule", updated.ID, nil)
	writeJSON(w, http.StatusOK, map[string]any{
		"schedule": updated,
	})
}

func (s *Server) handleDeleteSchedule(w http.ResponseWriter, r *http.Request) {
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}

	id := strings.TrimSpace(r.PathValue("id"))
	if err := s.store.DeleteSchedule(r.Context(), id); err != nil {
		if errors.Is(err, store.ErrNotFound) {
			writeError(w, http.StatusNotFound, "not_found", "schedule not found")
			return
		}
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to delete schedule")
		return
	}

	s.recordAudit(r.Context(), r, &p.User, "schedule.delete", "schedule", id, nil)
	writeJSON(w, http.StatusOK, map[string]any{"ok": true})
}

func (s *Server) handleGetModelSettings(w http.ResponseWriter, r *http.Request) {
	models, err := assistant.LoadModels(r.Context(), s.store, s.keyRing)
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to load model settings")
		return
	}
	masked := assistant.MaskedModels(models)
	if masked == nil {
		masked = []assistant.ModelProfile{}
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"models": masked,
	})
}

func (s *Server) handlePutModelSettings(w http.ResponseWriter, r *http.Request) {
	p, ok := auth.PrincipalFromContext(r.Context())
	if !ok {
		writeError(w, http.StatusUnauthorized, "unauthorized", "authentication required")
		return
	}
	if s.keyRing == nil {
		writeError(w, http.StatusServiceUnavailable, "keyring_unavailable", "keyring is not configured")
		return
	}

	var req struct {
		Models []assistant.ModelProfile `json:"models"`
	}
	if err := decodeJSON(r, &req); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid JSON request body")
		return
	}

	existing, err := assistant.LoadModels(r.Context(), s.store, s.keyRing)
	if err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to load existing model settings")
		return
	}
	existingKeys := make(map[string]string, len(existing))
	for _, m := range existing {
		if m.ID != "" {
			existingKeys[m.ID] = m.APIKey
		}
	}

	normalized := make([]assistant.ModelProfile, 0, len(req.Models))
	for _, m := range req.Models {
		m.ID = strings.TrimSpace(m.ID)
		m.Provider = strings.ToLower(strings.TrimSpace(m.Provider))
		m.Model = strings.TrimSpace(m.Model)
		m.Name = strings.TrimSpace(m.Name)
		m.BaseURL = strings.TrimRight(strings.TrimSpace(m.BaseURL), "/")
		m.APIKey = strings.TrimSpace(m.APIKey)

		if m.Provider != assistant.ProviderOpenAI && m.Provider != assistant.ProviderAnthropic {
			writeError(w, http.StatusBadRequest, "invalid_provider", "provider must be openai or anthropic")
			return
		}
		if m.Model == "" {
			writeError(w, http.StatusBadRequest, "invalid_request", "model is required for every profile")
			return
		}
		if err := assistant.ValidateModelBaseURL(m.BaseURL); err != nil {
			if errors.Is(err, monitor.ErrSSRFBlocked) {
				writeError(w, http.StatusBadRequest, "ssrf_blocked", err.Error())
				return
			}
			writeError(w, http.StatusBadRequest, "invalid_request", err.Error())
			return
		}
		if m.Name == "" {
			m.Name = m.Model
		}
		if m.ID == "" {
			m.ID = uuid.NewString()
		} else if m.APIKey == "" || strings.HasPrefix(m.APIKey, "***") {
			if prevKey, exists := existingKeys[m.ID]; exists {
				m.APIKey = prevKey
			}
		}
		normalized = append(normalized, m)
	}

	if err := assistant.SaveModels(r.Context(), s.store, s.keyRing, normalized); err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to save model settings")
		return
	}

	masked := assistant.MaskedModels(normalized)
	if masked == nil {
		masked = []assistant.ModelProfile{}
	}
	s.recordAudit(r.Context(), r, &p.User, "settings.models.update", "settings", assistant.SettingsKeyModels, map[string]int{
		"count": len(masked),
	})
	writeJSON(w, http.StatusOK, map[string]any{
		"models": masked,
	})
}

func isValidScheduleAction(action string) bool {
	switch action {
	case "assistant_prompt", "workflow", "node_command":
		return true
	default:
		return false
	}
}
